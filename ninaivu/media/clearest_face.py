"""Each named person's clearest face, chosen by Apple's Vision.

The portrait on People and in the sidebar was the face that scored highest
for size, confidence and sharpness, which says nothing of shut eyes, poor
light or a turned head. Vision's face capture quality does. It is asked here,
for the best few faces of each named person only, on the originals and at the
boxes the index already holds: whichever model found the faces, none is
looked for again and nobody is regrouped.

The answer goes in ``faces.portrait`` and decides the portrait alone.
``faces.quality``, which says how far a face is trusted for recognising
somebody, is left as it was.
"""
from __future__ import annotations

import logging
import sqlite3
import time
from itertools import groupby
from pathlib import Path
from typing import Any, Callable

from .best_shot import BATCH, BestShot

log = logging.getLogger(__name__)

#: Bump when the judging changes.
VERSION = 1
#: How many of a person's faces are judged, the best by their own quality.
PER_PERSON = 24
#: The longest side of the picture Vision is shown, in pixels.
LONGEST = 2400

#: One photograph's faces are together, so each is opened once.
_OWED = f"""
FROM (SELECT f.id, f.asset_id, f.person_id, f.bbox, f.quality, f.portrait_version,
             a.root, a.rel_path, a.rotation,
             ROW_NUMBER() OVER (PARTITION BY f.person_id ORDER BY f.quality DESC, f.id) AS place
      FROM faces f JOIN assets a ON a.id = f.asset_id
      WHERE f.person_id IS NOT NULL AND a.trashed = 0 AND a.visibility < 2)
WHERE place <= {PER_PERSON} AND portrait_version < ?
"""


def available() -> bool:
    from ..runtime import apple                               # noqa: PLC0415
    return apple.wanted() and apple.can("portraits")


def owed(conn: sqlite3.Connection, limit: int = BATCH) -> list[dict[str, Any]]:
    from ..storage import db                                  # noqa: PLC0415
    rows = conn.execute("SELECT id, asset_id, person_id, bbox, quality, root, rel_path, rotation "
                        f"{_OWED} ORDER BY asset_id DESC, id LIMIT ?", (VERSION, limit))
    names = [column[0] for column in rows.description]
    return [{**row, "bbox": db._box_of(row["bbox"])}           # noqa: SLF001
            for row in (dict(zip(names, values)) for values in rows.fetchall())]


def count_owed(conn: sqlite3.Connection) -> int:
    return int(conn.execute(f"SELECT COUNT(*) {_OWED}", (VERSION,)).fetchone()[0])


def look(path: Path, rotation: int, boxes: list[Any]) -> list[float | None] | None:
    """Vision's score for each of *boxes* in the photograph at *path*, in the
    pixels of the picture as shown; None when it could not be asked."""
    import io                                                 # noqa: PLC0415
    from PIL import Image                                     # noqa: PLC0415
    from ..models.faces.engine import load_image_for_faces    # noqa: PLC0415
    from ..runtime import apple                               # noqa: PLC0415
    pixels = load_image_for_faces(path, rotation)
    if pixels is None:
        return None
    picture = Image.fromarray(pixels[:, :, ::-1])
    scale = min(1.0, LONGEST / max(picture.size))
    if scale < 1.0:
        picture = picture.resize((max(1, round(picture.width * scale)),
                                  max(1, round(picture.height * scale))))
    buffer = io.BytesIO()
    picture.save(buffer, "JPEG", quality=95)
    return apple.portraits(buffer.getvalue(),
                           [[float(value) * scale for value in box] for box in boxes])


class ClearestFace(BestShot):
    """Keeps the best faces of every named person judged while Vision is here."""

    JOB = "ninaivu-clearest-face"

    def __init__(self, cfg: Any, connect_db: Callable[[], sqlite3.Connection], *,
                 judge: Callable[[Path, int, list[Any]], list[float | None] | None] | None = None,
                 **kwargs: Any) -> None:
        super().__init__(cfg, connect_db, **kwargs)
        self._judge_faces = judge

    def _look(self) -> None:
        from ..utils import qos                               # noqa: PLC0415
        qos.background_work()
        if self._judge_faces is not None or available():
            self.run()

    def run(self) -> dict[str, Any]:
        """Judge every face owed, then give each person it touched the
        portrait that won. Returns the state at its end."""
        from ..models.faces.engine import apple_face_quality  # noqa: PLC0415
        from ..storage import db                              # noqa: PLC0415
        judge = self._judge_faces or look
        conn = self._connect()
        with self._lock:
            self._state.update(running=True, done=0, owed=count_owed(conn))
        judged = 0
        try:
            while self._waiting():
                rows = owed(conn)
                if not rows:
                    break
                marks: list[tuple[float | None, int, int]] = []
                people: set[int] = set()
                for _, group in groupby(rows, key=lambda row: row["asset_id"]):
                    if self._stop.is_set():
                        break
                    faces = list(group)
                    if not Path(faces[0]["root"]).is_dir():
                        # The library's drive is away: asked again next time.
                        return self.status()
                    boxed = [face for face in faces if face["bbox"] is not None]
                    scores = judge(Path(faces[0]["root"]) / faces[0]["rel_path"],
                                   int(faces[0]["rotation"] or 0),
                                   [face["bbox"] for face in boxed]) if boxed else None
                    found = dict(zip((face["id"] for face in boxed), scores or ()))
                    for face in faces:
                        score = found.get(face["id"])
                        # A face Vision gave no answer for is marked looked
                        # at, or every pass would ask again for good.
                        marks.append((None if score is None else
                                      apple_face_quality(float(face["quality"] or 0), score),
                                      VERSION, int(face["id"])))
                        people.add(int(face["person_id"]))
                with db._write_lock:                           # noqa: SLF001
                    conn.executemany(
                        "UPDATE faces SET portrait = ?, portrait_version = ? WHERE id = ?", marks)
                    conn.commit()
                for person_id in people:
                    db.choose_cover(conn, person_id)
                judged += len(marks)
                with self._lock:
                    self._state["done"] = judged
        finally:
            with self._lock:
                self._state.update(running=False, finished_at=time.time(),
                                   owed=count_owed(conn))
        return self.status()
