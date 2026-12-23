/**
 * What the gallery may show ahead of a scroll, asked a few hundred tiles at a
 * time (/api/placeholders).
 *
 * The answer is a few kilobytes and says which of the photographs asked about
 * this viewer may see. The service worker can then show their thumbnails from
 * the browser's own copy without asking the server about each one again
 * (grid.js confirmThumbs), which on a slow link was a round trip per tile.
 *
 * The answer also carries a tiny blurred sketch of each photograph. The tiles
 * used to show those while their pictures came, and a scroll went by as a
 * blur; a tile now keeps its photograph's own plain colour until the picture
 * itself is here, so the sketches are passed over.
 */

/** Ids asked for in one request. */
export const BLOCK = 256;
/** Requests on their way at once: they share the six connections the
 *  thumbnails use, which must not wait behind them. */
const IN_FLIGHT = 2;
/** Answers remembered. The rest are asked for again, cheaply, if the scroll
 *  comes back to them. */
export const KEEP = 6000;

/** For each id asked about, in order: whether the answer has anything for it
 *  (one byte of length, then that many bytes). */
export function readAnswer(ids, buffer) {
  const bytes = new Uint8Array(buffer);
  let at = 0;
  return ids.map(() => {
    if (at >= bytes.length) return false;
    const length = bytes[at];
    at += 1 + length;
    return length > 0;
  });
}

export class Placeholders {
  /** *onConfirmed(ids)* is told which ids the server has just said this
   *  viewer may see. */
  constructor({ onConfirmed = () => {} } = {}) {
    this.onConfirmed = onConfirmed;
    this.seen = new Map();          // id -> whether there was anything for it
    this.pending = new Set();       // ids on their way
    this.queue = [];
    this.active = 0;
    this.failures = 0;
    this.restUntil = 0;
  }

  /** Whether *id* has been answered for. */
  has(id) {
    return this.seen.has(id);
  }

  /**
   * The ids wanted next, nearest first. Replaces what was queued: a scroll
   * that turns round wants the other way first. What is on its way lands.
   */
  want(ids) {
    if (this.restUntil && performance.now() < this.restUntil) return;
    this.queue = [];
    for (const id of ids) {
      if (!this.seen.has(id) && !this.pending.has(id)) this.queue.push(id);
    }
    this.pump();
  }

  pump() {
    while (this.active < IN_FLIGHT && this.queue.length) {
      const ids = [];
      while (ids.length < BLOCK && this.queue.length) {
        const id = this.queue.shift();
        if (this.seen.has(id) || this.pending.has(id)) continue;
        ids.push(id);
      }
      if (!ids.length) return;
      ids.forEach((id) => this.pending.add(id));
      this.active += 1;
      this.request(ids);
    }
  }

  request(ids) {
    fetch(`/api/placeholders?ids=${ids.join(',')}`, { credentials: 'same-origin', priority: 'high' })
      .then((answer) => {
        if (!answer.ok) throw new Error(String(answer.status));
        return answer.arrayBuffer();
      })
      .then((buffer) => this.land(ids, readAnswer(ids, buffer)), () => this.land(ids, null));
  }

  land(ids, found) {
    this.active -= 1;
    ids.forEach((id) => this.pending.delete(id));
    if (!found) {
      // Not answered (offline, signed out, an older server without the
      // route): nothing more is asked for a little while rather than on
      // every frame.
      this.failures += 1;
      if (this.failures >= 3) {
        this.restUntil = performance.now() + 30000;
        this.queue = [];
        this.failures = 0;
      }
      this.pump();
      return;
    }
    this.failures = 0;
    ids.forEach((id, i) => {
      this.seen.delete(id);
      this.seen.set(id, found[i]);
    });
    if (this.seen.size > KEEP) {
      let extra = this.seen.size - KEEP;
      for (const id of this.seen.keys()) {
        if (extra-- <= 0) break;
        this.seen.delete(id);
      }
    }
    const confirmed = ids.filter((id, i) => found[i]);
    if (confirmed.length) this.onConfirmed(confirmed);
    this.pump();
  }

  /** Everything forgotten: a different viewer, a new library. */
  reset() {
    this.seen.clear();
    this.queue = [];
    this.failures = 0;
    this.restUntil = 0;
  }

  destroy() {
    this.queue = [];
  }
}
