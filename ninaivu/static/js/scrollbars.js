/**
 * Scroll bars that stay out of sight unless they are in use.
 *
 * Every scrolling box, in both apps and on the pages behind a shared link,
 * keeps its bar clear (premium.css, "Scroll bars") until it is marked
 * `bars-on`. Two things mark it: scrolling, until the box has rested for a
 * moment, and the pointer being on the bar itself, so it can be found and
 * dragged. A pointer resting anywhere else in the box does not.
 *
 * One listener of each kind for the whole page. Scrolls are heard on the
 * capture side, since they do not bubble, and passively, so none is held up.
 */
const REST_MS = 900;

/** Whether the pointer is on `box`'s own bar: past its content, inside its border. */
function onBar(event, box, root) {
  if (box === root) return event.clientX >= box.clientWidth || event.clientY >= box.clientHeight;
  // A bar that takes no room (a phone's, a trackpad's) is the system's to show.
  if (box.offsetWidth - box.clientWidth < 4 && box.offsetHeight - box.clientHeight < 4) return false;
  const style = getComputedStyle(box);
  if (!/auto|scroll/.test(style.overflowX + style.overflowY)) return false;
  const edge = box.getBoundingClientRect();
  return (box.scrollHeight > box.clientHeight && event.clientX >= edge.left + box.clientLeft + box.clientWidth)
    || (box.scrollWidth > box.clientWidth && event.clientY >= edge.top + box.clientTop + box.clientHeight);
}

export function hideScrollBarsUntilUsed(doc = document) {
  const root = doc.documentElement;
  const resting = new WeakMap();
  let held = null;

  const rest = (box) => {
    clearTimeout(resting.get(box));
    resting.set(box, setTimeout(() => {
      if (box !== held) box.classList.remove('bars-on');
    }, REST_MS));
  };
  const show = (box) => {
    if (!box.classList.contains('bars-on')) box.classList.add('bars-on');
  };
  const hold = (box) => {
    if (box === held) return;
    const before = held;
    held = box;
    if (before) rest(before);
    if (box) show(box);
  };

  doc.addEventListener('scroll', (event) => {
    const box = event.target === doc ? root : event.target;
    if (!box?.classList) return;
    show(box);
    rest(box);
  }, { capture: true, passive: true });

  // On its bar, the box itself is what the pointer is over, never its content.
  doc.addEventListener('pointermove', (event) => {
    if (event.pointerType === 'touch' || event.buttons) return;
    const box = event.target;
    hold(box?.classList && onBar(event, box, root) ? box : null);
  }, { capture: true, passive: true });
  root.addEventListener('pointerleave', () => hold(null), { passive: true });
}
