/**
 * Scrolling the gallery: pictures are there before they are looked at, and
 * nothing moves inside a tile while it goes past.
 *
 * Two things made a scroll look artificial. A pointer resting on the grid
 * hovered every tile that slid under it, and the hover zooms the picture in its
 * frame, so each one swelled and shrank again as it passed. And pictures were
 * fetched ahead only in the direction last scrolled, so turning round met a
 * screen of tiles fading in one by one. What is checked for that is that the
 * pictures were asked for before the scroll arrived at them, which does not
 * depend on how fast this machine serves them.
 *
 * Then flicker (1.10.7). The hover look came back the moment a scroll stopped,
 * so between the notches of a mouse wheel the tile under the pointer lit up and
 * dropped it again; it now waits for the mouse to move. And the look-ahead held
 * connections the tiles coming on screen were waiting for, so they arrived
 * late and faded in; it now starts only once every tile made has its picture.
 *
 *   node tests/smooth_scroll_ui.mjs   (wants the family app up with a library
 *                                      of a few thousand photographs)
 * @fixture busy
 */
import { launch, ok, done, signInAtHome } from './harness.mjs';

const b = await launch();
// No service worker: its fetches would go round the slow network set below.
// A Retina screen, so a tile drawn at 200 px wants the 640 px picture and
// takes the 256 px one flying past.
const context = await b.newContext({
  viewport: { width: 1200, height: 800 }, deviceScaleFactor: 2, serviceWorkers: 'block',
});
const page = await context.newPage();
// Note every look-ahead fetch (grid.js makes them with a low-priority fetch();
// the base grid's own with `new Image()` at low priority; the sharp picture fetched on the side for a tile is the same
// element at a higher one) and whether a tile was still waiting for its
// picture when it started.
// Keep hold of the grid, to have it forget what it fetched ahead (below).
await page.addInitScript(() => {
  const add = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function addEventListener(...rest) {
    if (!window.__grid && this && this.layout && this.mounted instanceof Map) window.__grid = this;
    return add.apply(this, rest);
  };
});
await page.addInitScript(() => {
  // A loaded runner lets the grid's own settle timer run out between wheel
  // notches dispatched from here: the grid stops 140 ms after the last one,
  // however the test meant it, and the checks below read a stop mid-scroll.
  // So the gallery is driven from inside the page instead — one notch per
  // animation frame — and the grid's state is what the test reads, not a
  // wall clock. Same trick as far_scroll's __coast, which never stalled.
  window.__drive = { running: false };
  window.__driveScroll = (px) => {
    if (window.__drive.running) return;
    window.__drive.running = true;
    const scroller = document.querySelector('#scroller');
    const step = () => {
      if (!window.__drive.running) { window.__drive.running = false; return; }
      scroller.scrollTop += px;
      requestAnimationFrame(step);
    };
    requestAnimationFrame(step);
  };
  window.__driveStop = () => { window.__drive.running = false; };
  const Native = window.Image;
  window.__aheadWhileLoading = 0;
  window.__ahead = 0;
  window.__sideLoaded = new Set();            // what those fetches have brought in
  window.Image = function Image(...args) {
    const image = new Native(...args);
    image.addEventListener('load', () => window.__sideLoaded.add(image.getAttribute('src')));
    const set = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src').set;
    Object.defineProperty(image, 'src', {
      configurable: true,
      get() { return image.getAttribute('src') || ''; },
      set(value) {
        if (String(value).includes('/api/thumb/') && image.fetchPriority === 'low') {
          window.__ahead++;
          const waiting = [...document.querySelectorAll('#grid .cell > img')]
            .some((img) => !img.hidden && img.getAttribute('src') && !img.complete);
          if (waiting) window.__aheadWhileLoading++;
        }
        set.call(image, value);
      },
    });
    return image;
  };
  window.Image.prototype = Native.prototype;
  const nativeFetch = window.fetch.bind(window);
  window.fetch = (input, init = {}) => {
    const url = String(input && input.url ? input.url : input);
    if (url.includes('/api/thumb/') && init.priority === 'low') {
      window.__ahead++;
      const waiting = [...document.querySelectorAll('#grid .cell > img')]
        .some((img) => !img.hidden && img.getAttribute('src') && !img.complete);
      if (waiting) window.__aheadWhileLoading++;
    }
    return nativeFetch(input, init);
  };
});
const errs = [];
page.on('pageerror', (e) => errs.push(e.message));

await signInAtHome(page);

// The library is scanned and its thumbnails made after the server starts;
// wait until the grid is tall enough to scroll through.
const tallEnough = async () => {
  for (let i = 0; i < 90; i++) {
    const height = await page.evaluate(() => {
      const grid = document.querySelector('#grid');
      const thumbed = document.querySelectorAll('#grid .cell img[src]').length;
      return thumbed ? grid.offsetHeight : 0;
    });
    if (height > 12000) return height;
    await page.waitForTimeout(2000);
    await page.reload({ waitUntil: 'networkidle' });
  }
  return 0;
};
const height = await tallEnough();
ok('the gallery holds enough photographs to scroll through', height > 12000, `height=${height}`);

/* -- no hover while scrolling ---------------------------------------- */

await page.mouse.move(600, 420);
await page.waitForTimeout(500);
const hoveredBefore = await page.evaluate(() => document.querySelectorAll('#grid .cell:hover').length);
ok('a resting pointer hovers the tile under it', hoveredBefore === 1, `hovered=${hoveredBefore}`);

// Keep the gallery genuinely scrolling while this looks at it: the drive
// above scrolls it every frame, so the grid's settle timer never runs out.
await page.evaluate(() => window.__driveScroll(12));
await page.waitForFunction(() => document.querySelector('#grid').classList.contains('scrolling'),
  null, { timeout: 15000, polling: 50 });
// The tile under the pointer mid-scroll: hovered, as far as the browser is
// concerned, but showing none of it.
const hoverLook = () => page.evaluate(() => {
  const grid = document.querySelector('#grid');
  const cell = document.elementFromPoint(600, 420)?.closest('.cell');
  const img = cell?.querySelector('img');
  return {
    scrolling: grid.classList.contains('scrolling'),
    noHover: grid.classList.contains('no-hover'),
    hovered: !!cell?.matches(':hover'),
    zoom: img ? getComputedStyle(img).transform : '',
    pointer: cell ? getComputedStyle(cell).pointerEvents : '',
  };
});
const during = await hoverLook();
ok('the grid says it is scrolling', during.scrolling);
ok('tiles show no hover while the grid scrolls', during.zoom === 'none', JSON.stringify(during));
ok('but still take the pointer', during.pointer !== 'none', JSON.stringify(during));

// Stopped, with the mouse where it was: still no hover look. Brought back at
// the stop, it lit up between every notch of a wheel and dropped again.
await page.evaluate(() => window.__driveStop());
await page.waitForFunction(() => !document.querySelector('#grid').classList.contains('scrolling'),
  null, { timeout: 15000, polling: 50 }).catch(() => {});
await page.waitForTimeout(300);
const stopped = await hoverLook();
ok('the scroll stopping alone does not bring the hover back',
  !stopped.scrolling && stopped.zoom === 'none', JSON.stringify(stopped));
let flashes = 0;
for (let i = 0; i < 4; i++) {
  await page.mouse.wheel(0, 120);
  await page.waitForTimeout(260);           // longer than a scroll takes to settle
  const look = await hoverLook();            // a header may be under the point: no zoom to read
  if (look.zoom && look.zoom !== 'none') flashes++;
}
ok('no flash of hover between the notches of a wheel', flashes === 0, `${flashes} of 4`);

// The hover look comes back on a pointer move that lands while the grid is
// at rest: hoverBack takes no move mid-scroll, and on a loaded runner the
// wheel notches above can still be generating scroll events when the test
// moves — the move is taken for nothing, no-hover stays, and the look never
// comes (CI, 19 Dec: {"noHover":true,"zoom":"none"}). So wait for the rest
// by state, move, and read the look; if the move landed mid-scroll after
// all, move again. The state, not the clock.
let after = null;
for (let i = 0; i < 5; i++) {
  await page.waitForFunction(() => !document.querySelector('#grid').classList.contains('scrolling'),
    null, { timeout: 15000, polling: 50 }).catch(() => {});
  await page.mouse.move(602, 422 + i * 2);   // each move 2 px or more clear of the last
  after = await hoverLook();
  if (!after.noHover) break;
}
ok('the hover comes back once the scroll stops',
  !after.scrolling && after.hovered && after.zoom !== 'none',
  JSON.stringify(after));

/* -- a click straight after a scroll --------------------------------- */

// A trackpad goes on scrolling for a moment after the fingers lift, and the
// click that comes in that moment is meant for the tile under it. The drive
// keeps the gallery scrolling through all three clicks, so each one lands
// mid-scroll however slow the runner is; a wall-clock wait here is what let
// the grid settle out from under the click on a loaded machine.
await page.evaluate(() => window.__driveScroll(12));
let opened = 0;
for (let i = 0; i < 3; i++) {
  await page.waitForFunction(() => document.querySelector('#grid').classList.contains('scrolling'),
    null, { timeout: 15000, polling: 50 });
  await page.mouse.click(600, 420);
  // Wait for the viewer by state: on a loaded runner it can take longer
  // than a fixed pause to open, and longer to close again.
  const open = await page.waitForFunction(() => !document.querySelector('#viewer').hidden,
    null, { timeout: 4000, polling: 50 }).then(() => true).catch(() => false);
  if (open) opened++;
  if (open) {
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => document.querySelector('#viewer').hidden,
      null, { timeout: 4000, polling: 50 }).catch(() => {});
  }
}
await page.evaluate(() => window.__driveStop());
ok('a click mid-scroll opens the photograph under it', opened === 3, `${opened} of 3`);

/* -- pictures fetched ahead in both directions ------------------------ */

// Every thumbnail the page asks for, and when it first asked.
const asked = new Map();
page.on('request', (request) => {
  const url = new URL(request.url());
  if (!url.pathname.startsWith('/api/thumb/')) return;
  const key = url.pathname + url.search;
  if (!asked.has(key)) asked.set(key, Date.now());
});

const view = await page.evaluate(() => document.querySelector('#scroller').clientHeight);
const scrollTo = (top) => page.evaluate((y) => { document.querySelector('#scroller').scrollTop = y; }, top);

/** Of the tiles on screen with a picture, how many had it asked for before
 *  `since` — that is, before the scroll brought them here. */
const askedBefore = async (since) => {
  const srcs = await page.evaluate(() => {
    const box = document.querySelector('#scroller').getBoundingClientRect();
    const out = [];
    for (const cell of document.querySelectorAll('#grid .cell')) {
      const r = cell.getBoundingClientRect();
      if (r.bottom <= box.top || r.top >= box.bottom) continue;
      const img = cell.querySelector('img');
      if (img && !img.hidden && img.getAttribute('src')) out.push(img.getAttribute('src'));
    }
    return out;
  });
  const early = srcs.filter((src) => asked.has(src) && asked.get(src) < since).length;
  return { total: srcs.length, early };
};

/** Wait until the look-ahead has gone quiet: no new picture asked for in a
 *  second (at most ten). A fixed wait was too short on a slow runner. */
const lookAheadDone = async () => {
  const until = Date.now() + 10000;
  await page.waitForTimeout(1000);
  while (Date.now() < until) {
    const last = Math.max(0, ...asked.values());
    if (Date.now() - last >= 1000) return;
    await page.waitForTimeout(200);
  }
};

// Straight to a third of the way down, and stop there. Nothing near it has
// been looked at yet, so whatever is ready around it the look-ahead fetched.
const middle = Math.round(height / 3);
await scrollTo(middle);
await lookAheadDone();

// Back up two screens: past the tiles kept made above the screen, into what
// only a look-ahead behind the scroll would have fetched.
let jumped = Date.now();
await scrollTo(middle - view * 2);
await page.waitForTimeout(150);
const back = await askedBefore(jumped);
ok('going back up finds the pictures already asked for',
  back.total > 0 && back.early / back.total >= 0.8, JSON.stringify(back));

// Somewhere new further down, stop, then carry on down two screens.
const further = middle + view * 12;
await scrollTo(further);
await lookAheadDone();
jumped = Date.now();
await scrollTo(further + view * 2);
await page.waitForTimeout(150);
const ahead = await askedBefore(jumped);
ok('carrying on down finds the pictures already asked for',
  ahead.total > 0 && ahead.early / ahead.total >= 0.8, JSON.stringify(ahead));

/* -- small pictures while scrolling, sharpened at the stop ---------------- */

// Scroll on at a reading pace: every tile made meanwhile takes the sharp
// picture, so none is seen soft first. In a fling they take the small one (a
// quarter of the bytes). Stop, and watch the tiles sharpen: each must change its
// picture only to one the browser already holds, or Safari blanks the tile
// until the sharp one arrives.
await page.evaluate(() => {
  window.__swaps = [];
  new MutationObserver((muts) => {
    for (const m of muts) {
      const img = m.target;
      if (m.attributeName !== 'src' || !m.oldValue || !img.classList.contains('ready')) continue;
      const to = img.getAttribute('src');
      const asset = (url) => url.split('?')[0];
      // The same photograph at another size (a recycled tile given a different
      // photograph is the ordinary mount, not a swap). Brought in on the side
      // already, in the browser's memory (complete at once), or being fetched
      // by this very change of address?
      if (asset(to) !== asset(m.oldValue)) continue;
      const had = window.__sideLoaded.has(to) || (img.complete && img.naturalWidth > 0);
      window.__swaps.push({ to, from: m.oldValue, had });
    }
  }).observe(document.querySelector('#grid'), {
    subtree: true, attributes: true, attributeOldValue: true, attributeFilter: ['src'],
  });
});
const sizesOnScreen = () => page.evaluate(() => {
  const box = document.querySelector('#scroller').getBoundingClientRect();
  const sizes = { small: 0, sharp: 0 };
  for (const cell of document.querySelectorAll('#grid .cell')) {
    const r = cell.getBoundingClientRect();
    if (r.bottom <= box.top || r.top >= box.bottom) continue;
    const src = cell.querySelector('img')?.getAttribute('src') || '';
    if (src.includes('s=256')) sizes.small++;
    else if (src.includes('s=640')) sizes.sharp++;
  }
  return sizes;
});
// A busy runner can stall longer than the grid's settle time (140 ms) between
// two notches; the grid then rightly takes that for a stop and sharpens what
// is on screen, mid-scroll as far as this test knows (CI, 19 Oct 2026:
// {"small":16,"sharp":4}). Such a scroll is no test of a scroll that never
// stopped, so it is noticed and scrolled again, from further down, up to
// three times.
const scrollOn = async (pace) => {
  await page.evaluate(() => {
    window.__stops = 0;
    window.__stopWatch = new MutationObserver((muts) => {
      for (const m of muts) {
        if ((m.oldValue || '').split(/\s+/).includes('scrolling')
          && !m.target.classList.contains('scrolling')) window.__stops++;
      }
    });
    window.__stopWatch.observe(document.querySelector('#grid'), {
      attributes: true, attributeOldValue: true, attributeFilter: ['class'],
    });
  });
  // Driven from inside the page, one notch per animation frame: a wall clock
  // between notches dispatched over CDP is what a loaded runner turns into a
  // scroll that stops, and a stop sharpens what is on screen mid-scroll.
  const [start, view] = await page.evaluate(() => {
    const scroller = document.querySelector('#scroller');
    return [scroller.scrollTop, scroller.clientHeight];
  });
  await page.evaluate((px) => window.__driveScroll(px), pace);
  // Wait by distance, not by the clock: three screens of grid have gone past
  // by the time the test reads, so every tile on screen is one the drive
  // made. A fixed wait reads whatever was still on screen from before the
  // scroll — the sharp pictures the rest had mounted as look-ahead (the rest
  // band reaches view + max(OVERSCAN, view) past the start, about two
  // screens) — on a machine whose frames come slower than the load leaves
  // them (CI, 18 Dec: {"small":12,"sharp":4,"stops":0}: four such tiles).
  await page.waitForFunction(
    ([start, view]) => document.querySelector('#scroller').scrollTop >= start + view * 3,
    [start, view], { timeout: 60000, polling: 50 });
  const sizes = await sizesOnScreen();
  const stops = await page.evaluate(() => { window.__stopWatch.disconnect(); return window.__stops; });
  await page.evaluate(() => window.__driveStop());
  return { ...sizes, stops };
};
await page.mouse.move(640, 400);
const scrollUnstopped = async (pace) => {
  let seen = await scrollOn(pace);
  for (let tries = 1; seen.stops > 0 && tries < 3; tries++) {
    await page.waitForTimeout(500);
    seen = await scrollOn(pace);
  }
  return seen;
};
const reading = await scrollUnstopped(25);
ok('tiles made at a reading pace take the sharp picture at once',
  reading.sharp > 0 && reading.small === 0, JSON.stringify(reading));
await page.waitForTimeout(500);
// Nothing fetched ahead: a tile whose sharp picture is already here takes that,
// even in a fling, and this small library is soon all here.
await page.evaluate(() => {
  const { prefetcher, scroller } = window.__grid;
  prefetcher.want = () => {};
  prefetcher.queue = [];
  prefetcher.done.clear();
  window.__grid.pool.length = 0;
  window.__grid.parked.clear();
  scroller.scrollTop = 0;
});
await page.waitForTimeout(500);
const flung = await scrollUnstopped(160);
ok('tiles made in a fling take the small one', flung.small > 0, JSON.stringify(flung));
await page.waitForTimeout(3500);
const atRest = await sizesOnScreen();
ok('and are sharpened once the scroll stops',
  atRest.sharp > 0 && atRest.small === 0, JSON.stringify(atRest));
const swaps = await page.evaluate(() => window.__swaps);
ok('the sharpening changed the tiles\' pictures in place', swaps.length > 0, `${swaps.length} swaps`);
const early = swaps.filter((swap) => !swap.had);
ok('a tile only ever changes to a picture the browser already holds',
  early.length === 0, `${early.length} of ${swaps.length} early: ${JSON.stringify(early.slice(0, 3))}`);

/* -- no layer per tile ----------------------------------------------- */

const layering = await page.evaluate(() => {
  const cell = document.querySelector('#grid .cell');
  const style = getComputedStyle(cell);
  return { willChange: style.willChange, transform: style.transform.slice(0, 7) };
});
ok('a tile is not promoted to a layer of its own',
  layering.willChange === 'auto' && layering.transform === 'matrix(', JSON.stringify(layering));

const counts = await page.evaluate(() => ({ ahead: window.__ahead, early: window.__aheadWhileLoading }));
ok('the look-ahead fetched something', counts.ahead > 0, JSON.stringify(counts));
ok('the look-ahead never started while a tile was waiting for its picture',
  counts.early === 0, JSON.stringify(counts));

ok('no page errors', errs.length === 0, errs.join('; '));

await done(b);
