"""Which way of searching by description finds the right photograph, here.

Takes a sample of the library's own photographs that already have a written
description, has each search engine look at their previews, then searches for
each photograph by its description and counts how high it comes:

    python tools/compare_search.py
    python tools/compare_search.py --count 1000

The index is opened for reading only and nothing is written. Only totals are
printed, never a name, a path or a description. The descriptions were written
by neither engine, so neither is marking its own work.
"""
from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

BATCH = 32


def _sample(cfg, count: int) -> list[tuple[Path, str]]:
    """Previews and descriptions, spread evenly over the library."""
    ext = "webp" if str(cfg.thumb_format).upper() == "WEBP" else "jpg"
    conn = sqlite3.connect(f"{Path(cfg.db_path).as_uri()}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT a.thumb, d.text FROM descriptions d JOIN assets a ON a.id = d.asset_id "
            "WHERE a.kind='picture' AND a.trashed=0 AND a.visibility<2 AND a.thumb IS NOT NULL "
            "AND d.text<>'' ORDER BY a.id").fetchall()
    finally:
        conn.close()
    step = max(1, len(rows) // max(1, count))
    found = [(Path(cfg.thumbs_dir) / f"{thumb}_{max(cfg.thumb_sizes)}.{ext}", str(text))
             for thumb, text in rows[::step]]
    return [(path, text) for path, text in found if path.is_file()][:count]


def _measure(name: str, engine, sample: list[tuple[Path, str]], line: float | None) -> None:
    import numpy as np

    engine.analyse([path for path, _ in sample[:BATCH]])           # warmed up, not timed
    started = time.perf_counter()
    looked = []
    for at in range(0, len(sample), BATCH):
        looked += engine.analyse([path for path, _ in sample[at:at + BATCH]])
    took = time.perf_counter() - started
    width = next(len(r["embedding"]) // 4 for r in looked if r.get("embedding"))
    vectors = np.stack([np.frombuffer(r["embedding"], dtype="float32") if r.get("embedding")
                        else np.zeros(width, dtype="float32") for r in looked])
    print(f"\n{name} ({engine.model_id}, {getattr(engine, 'device', 'Neural Engine')})")
    print(f"  photographs a second: {len(sample) / took:.0f}")
    for label, words in (("whole description", None), ("its first 6 words", 6)):
        ranks, seconds = [], 0.0
        for row, (_, text) in enumerate(sample):
            query = " ".join(text.split()[:words]) if words else text
            began = time.perf_counter()
            vector = engine.encode_text(query)
            seconds += time.perf_counter() - began
            if vector is None:
                ranks.append(len(sample))
                continue
            scores = vectors @ np.asarray(vector, dtype="float32")
            ranks.append(int((scores > scores[row]).sum()) + 1)
        got = np.asarray(ranks)
        print(f"  by the {label}: first {np.mean(got == 1):.1%}, in the top 10 "
              f"{np.mean(got <= 10):.1%}, middle place {int(np.median(got))} of {len(sample)}, "
              f"{1000 * seconds / len(sample):.0f} ms a search")
    if line is not None:
        flagged = sum((r.get("nsfw_score") or 0) >= line for r in looked)
        print(f"  the explicit check would flag {flagged} of {len(sample)}")


def main(argv: list[str] | None = None) -> int:
    from ninaivu import ai
    from ninaivu.media import model_catalog
    from ninaivu.server.config import Config

    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--count", type=int, default=600, help="photographs in the sample")
    args = parser.parse_args(argv)
    cfg = Config.load()
    model_catalog.configure(getattr(cfg, "ai_models_dir", ""))
    sample = _sample(cfg, args.count)
    if len(sample) < 50:
        print(f"Only {len(sample)} photographs have a description yet: too few to compare.")
        return 1
    print(f"{len(sample)} photographs with a description")
    if ai.apple_search_ready():
        _measure("Apple's labels", ai.AppleSearchEngine(), sample, None)
    else:
        print("\nApple's labels: not available here")
    if ai.siglip2_ready(cfg):
        engine = ai.ClipEngine(*ai.clip_choice(cfg), gpu=bool(cfg.ai_gpu))
        _measure("SigLIP 2", ai.bind(engine, cfg), sample, ai.explicit_line(cfg, engine))
    else:
        print("\nSigLIP 2: not downloaded, or its packages are missing")
    return 0


if __name__ == "__main__":
    sys.exit(main())
