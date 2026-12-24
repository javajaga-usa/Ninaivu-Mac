/**
 * Copies of videos this browser cannot open as they are: which copy to ask
 * for, and moving from the conversion being watched to the finished copy.
 */

const CODECS = {
  hevc: 'hvc1.1.6.L120.90',
  vp9: 'vp09.00.40.08',
  av1: 'av01.0.08M.08',
};

/** The codecs besides H.264 this browser says it plays inside an MP4. */
export function playsInMp4(probe = document.createElement('video')) {
  return Object.keys(CODECS)
    .filter((name) => probe.canPlayType(`video/mp4; codecs="${CODECS[name]}"`) !== '');
}

/**
 * What to ask the server for: HEVC where this browser plays it (half the size
 * of H.264 for the same picture) when the video has to be encoded, and
 * everything it plays, since a video already in one of those only needs
 * moving into an MP4, a moment's work at its full quality.
 */
export function copyQuery(item, probe) {
  if (item.kind !== 'video') return '';
  const plays = playsInMp4(probe);
  const query = new URLSearchParams();
  if (plays.includes('hevc')) query.set('codec', 'hevc');
  if (plays.length) query.set('plays', plays.join(','));
  // The copy is turned as it is sent: another address, or the browser plays
  // the one it kept from before the turn.
  if (item.rotation) query.set('t', item.rotation);
  const text = query.toString();
  return text ? `?${text}` : '';
}

/** How far ahead of the one being watched the finished copy waits (s). */
const LEAD = 1.5;

/**
 * Put *next* (the finished copy) in the place of *now* (the conversion being
 * watched) at the same moment of the video, without a gap: it is loaded and
 * moved a little ahead out of sight, and takes over when *now* gets there.
 * Resolves to whether it did; *now* plays on when it did not.
 */
export function handOver(now, next, { wanted = () => true, patience = 20000 } = {}) {
  return new Promise((resolve) => {
    let target = 0;
    let ready = false;
    let timer = 0;
    const settle = (done) => {
      clearInterval(timer);
      next.removeEventListener('error', failed);
      next.removeEventListener('seeked', arrived);
      next.removeEventListener('loadedmetadata', aim);
      resolve(done);
    };
    const failed = () => settle(false);
    const aim = () => {
      ready = false;
      target = now.currentTime + (now.paused || now.ended ? 0 : LEAD);
      if (Number.isFinite(next.duration)) target = Math.min(target, next.duration);
      next.currentTime = target;
      // Already there: nothing is sought, so nothing says it has arrived.
      if (!next.seeking) ready = true;
    };
    const arrived = () => { ready = true; };
    const began = Date.now();
    next.addEventListener('error', failed);
    next.addEventListener('seeked', arrived);
    if (next.readyState >= 1) aim();
    else next.addEventListener('loadedmetadata', aim, { once: true });
    timer = setInterval(() => {
      if (!wanted() || Date.now() - began > patience) { settle(false); return; }
      if (!ready || next.readyState < 3) return;
      const ahead = target - now.currentTime;
      if (now.paused || now.ended) {
        // Paused where it is: the copy takes over exactly there.
        if (Math.abs(ahead) > 0.05 && !now.ended) { aim(); return; }
      } else if (ahead > 0.02) {
        return;
      } else if (ahead < -0.5) {
        aim();                       // it took too long to load: further on
        return;
      }
      next.volume = now.volume;
      next.muted = now.muted;
      next.playbackRate = now.playbackRate;
      if (now.paused || now.ended) { settle(true); return; }
      clearInterval(timer);
      Promise.resolve(next.play()).then(() => settle(true), () => settle(false));
    }, 20);
  });
}

/** Seconds of the conversion held ready ahead of where it is being watched,
 *  and kept behind it. */
const HOLD_AHEAD = 60;
const HOLD_BEHIND = 20;

/** `video/mp4; codecs="…"` for the start of a stream, read from its own
 *  description of its H.264 (the avcC box) and whether it has sound; null
 *  while that has not arrived. */
export function streamType(bytes) {
  const find = (name) => {
    const [a, b, c, d] = [...name].map((letter) => letter.charCodeAt(0));
    for (let i = 0; i + 8 <= bytes.length; i += 1) {
      if (bytes[i] === a && bytes[i + 1] === b && bytes[i + 2] === c && bytes[i + 3] === d) return i;
    }
    return -1;
  };
  if (find('moof') < 0 && find('mdat') < 0) return null;
  const at = find('avcC');
  if (at < 0) return null;
  const hex = [...bytes.subarray(at + 5, at + 8)].map((n) => n.toString(16).padStart(2, '0')).join('');
  return `video/mp4; codecs="avc1.${hex}${find('mp4a') >= 0 ? ',mp4a.40.2' : ''}"`;
}

/**
 * Play a video that has no end yet at *url* in *video*.
 *
 * Chrome is simply given the address. Safari only opens a file it can ask for
 * in parts, so there the bytes are fetched here and handed to it as they come.
 * Fails as any video does, with an `error` event on *video*.
 */
export function playStream(video, url, signal) {
  const Source = globalThis.ManagedMediaSource || globalThis.MediaSource;
  if (!('webkitShowPlaybackTargetPicker' in video) || !Source) {
    video.src = url;
    return;
  }
  const media = new Source();
  // Safari opens a ManagedMediaSource only on a video AirPlay is off for.
  video.disableRemotePlayback = true;
  const address = URL.createObjectURL(media);
  video.src = address;
  const stopped = new AbortController();
  const stop = () => stopped.abort();
  signal?.addEventListener('abort', stop, { once: true });
  video.addEventListener('emptied', stop, { once: true });
  media.addEventListener('sourceopen', () => {
    URL.revokeObjectURL(address);
    pour(video, media, url, stopped.signal).catch(() => {
      if (!stopped.signal.aborted) video.dispatchEvent(new Event('error'));
    });
  }, { once: true });
}

async function pour(video, media, url, signal) {
  const response = await fetch(url, { signal });
  if (!response.ok || !response.body) throw new Error(`no stream (${response.status})`);
  const reader = response.body.getReader();
  let start = new Uint8Array(0);
  let buffer = null;
  const done = (action) => new Promise((resolve, reject) => {
    buffer.addEventListener('updateend', resolve, { once: true });
    buffer.addEventListener('error', () => reject(new Error('the stream was refused')), { once: true });
    action();
  });
  for (;;) {
    const { value, done: ended } = await reader.read();
    if (signal.aborted) return;
    if (ended) break;
    let piece = value;
    if (!buffer) {
      const joined = new Uint8Array(start.length + value.length);
      joined.set(start);
      joined.set(value, start.length);
      start = joined;
      const type = streamType(start);
      if (!type) {
        if (start.length > 4_000_000) throw new Error('not a stream this can play');
        continue;
      }
      buffer = media.addSourceBuffer(type);
      piece = start;
    }
    await done(() => buffer.appendBuffer(piece));
    // Not read further than is worth holding: the conversion waits with it.
    while (!signal.aborted && buffer.buffered.length
        && buffer.buffered.end(buffer.buffered.length - 1) - video.currentTime > HOLD_AHEAD) {
      await new Promise((resolve) => { setTimeout(resolve, 500); });
    }
    if (signal.aborted) return;
    if (buffer.buffered.length && video.currentTime - buffer.buffered.start(0) > HOLD_BEHIND * 2) {
      await done(() => buffer.remove(0, video.currentTime - HOLD_BEHIND));
    }
  }
  if (!buffer) throw new Error('an empty stream');
  if (media.readyState === 'open') media.endOfStream();
}
