/**
 * A picture of the moment while the seek bar is dragged.
 *
 * The bar is the browser's own, which says only that the video is seeking and
 * where to. The pictures come on one sheet (/api/scrub/<id>), asked for once
 * the video plays, so that they never hold up its start; the one for the
 * moment shows at once, however long the video itself takes to get there.
 */

/** Videos shorter than this have no sheet (media/scrub_sheet.py). */
const MIN_SECONDS = 10;
/** How long the picture stays once the video has caught up (ms). */
const LINGER_MS = 450;
/** After the video starts, before the sheet is asked for (ms). */
const AFTER_START_MS = 700;

/** Which picture of *count* shows second *at* of *duration*. */
export function pictureAt(at, duration, count) {
  if (!(duration > 0) || !(count > 0)) return 0;
  return Math.max(0, Math.min(count - 1, Math.floor((at / duration) * count)));
}

export function clock(seconds) {
  const s = Math.max(0, Math.floor(seconds));
  const two = (n) => String(n).padStart(2, '0');
  const hours = Math.floor(s / 3600);
  const minutes = Math.floor(s / 60) % 60;
  return hours ? `${hours}:${two(minutes)}:${two(s % 60)}` : `${minutes}:${two(s % 60)}`;
}

async function loadSheet(id, signal) {
  const response = await fetch(`/api/scrub/${id}`, { signal });
  if (response.status !== 200) return null;
  const count = Number(response.headers.get('X-Scrub-Frames'));
  const columns = Number(response.headers.get('X-Scrub-Columns'));
  if (!count || !columns) return null;
  const address = URL.createObjectURL(await response.blob());
  const image = new Image();
  image.src = address;
  try {
    await image.decode();
  } catch {
    URL.revokeObjectURL(address);
    return null;
  }
  if (signal.aborted) { URL.revokeObjectURL(address); return null; }
  signal.addEventListener('abort', () => URL.revokeObjectURL(address), { once: true });
  return {
    address, count, columns,
    width: image.naturalWidth / columns,
    height: image.naturalHeight / Math.ceil(count / columns),
  };
}

/** Show the moments of *video* in *stage* while it is sought through, until
 *  *signal* says the stage has moved on. */
export function scrubPreview({ video, item, stage, signal }) {
  if (!(item.duration >= MIN_SECONDS) || navigator.connection?.saveData) return;
  let sheet = null;
  let bubble = null;
  let hiding = 0;

  const show = () => {
    if (!sheet || !video.isConnected) return;
    clearTimeout(hiding);
    const duration = Number.isFinite(video.duration) ? video.duration : item.duration;
    const at = video.currentTime;
    if (!bubble?.isConnected) {
      bubble = document.createElement('div');
      bubble.className = 'scrub-preview';
      bubble.setAttribute('aria-hidden', 'true');       // the bar says the time
      const picture = document.createElement('div');
      picture.style.width = `${sheet.width}px`;
      picture.style.height = `${sheet.height}px`;
      picture.style.backgroundImage = `url("${sheet.address}")`;
      bubble.append(picture, document.createElement('span'));
      stage.appendChild(bubble);
    }
    const n = pictureAt(at, duration, sheet.count);
    bubble.firstChild.style.backgroundPosition =
      `${-(n % sheet.columns) * sheet.width}px ${-Math.floor(n / sheet.columns) * sheet.height}px`;
    bubble.lastChild.textContent = clock(at);
    // Over the bar, near where the finger is: along the picture as it is
    // drawn, which the video's own box is wider or taller than.
    const box = video.getBoundingClientRect();
    const outer = stage.getBoundingClientRect();
    const scale = Math.min(box.width / (video.videoWidth || box.width),
      box.height / (video.videoHeight || box.height));
    const wide = (video.videoWidth || box.width) * scale;
    const tall = (video.videoHeight || box.height) * scale;
    const left = box.left - outer.left + (box.width - wide) / 2 + wide * (at / duration);
    const half = bubble.offsetWidth / 2 + 8;
    bubble.style.left = `${Math.max(half, Math.min(outer.width - half, left))}px`;
    bubble.style.bottom = `${outer.bottom - box.bottom + (box.height - tall) / 2 + 64}px`;
    bubble.classList.add('on');
  };
  const hide = () => {
    clearTimeout(hiding);
    hiding = setTimeout(() => bubble?.classList.remove('on'), LINGER_MS);
  };
  const ask = () => setTimeout(async () => {
    if (signal.aborted || !video.isConnected) return;
    try { sheet = await loadSheet(item.id, signal); } catch { /* no pictures, then */ }
    if (sheet && video.seeking) show();
  }, AFTER_START_MS);

  video.addEventListener('seeking', show, { signal });
  video.addEventListener('seeked', hide, { signal });
  if (!video.paused && video.readyState >= 3) ask();
  else video.addEventListener('playing', ask, { once: true, signal });
}
