/**
 * Nothing in the gallery is ever shown blurred while it loads (grid.js,
 * viewer.js).
 *
 * Thumbnails are held back here as a phone far from home gets them, each one a
 * second late, and the grid is flung through stretches it has never shown. A
 * tile waiting for its picture shows the photograph's own colour and nothing
 * else: no sketch of it, stretched and soft. What this viewer may see is still
 * asked a few hundred to a request, not one request a tile. Then a photograph
 * is opened with its file held back: the stage shows its
 * colour, never a thumbnail stretched over the screen, until it is here.
 *
 *   node tests/scroll_previews_ui.mjs   (wants the family app up with a library
 *                                        of a few thousand photographs)
 * @fixture busy
 */
import { launch, ok, done, signInAtHome } from './harness.mjs';

const b = await launch();
// No service worker: its fetches would go round the slow thumbnails set below.
const context = await b.newContext({
  viewport: { width: 1200, height: 800 }, deviceScaleFactor: 2, serviceWorkers: 'block',
});
const page = await context.newPage();
const errs = [];
page.on('pageerror', (e) => errs.push(e.message));
// Keep hold of the grid: the app's own scroll listener is the first thing to touch it.
await page.addInitScript(() => {
  const add = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function addEventListener(...rest) {
    if (!window.__grid && this && this.layout && this.mounted instanceof Map) window.__grid = this;
    return add.apply(this, rest);
  };
});

await signInAtHome(page);
const tallEnough = async () => {
  for (let i = 0; i < 90; i++) {
    const height = await page.evaluate(() => (window.__grid?.layout.cells.length > 1500
      ? document.querySelector('#grid').offsetHeight : 0));
    if (height > 30000) return height;
    await page.waitForTimeout(2000);
    await page.reload({ waitUntil: 'networkidle' });
  }
  return 0;
};
const height = await tallEnough();
ok('the gallery holds enough photographs to fling through', height > 30000, `height=${height}`);

// From here, every thumbnail is a second late.
let slow = true;
const previewRequests = [];
await page.route('**/api/thumb/**', async (route) => {
  if (slow) await new Promise((resolve) => setTimeout(resolve, 1000));
  route.continue().catch(() => {});
});
page.on('request', (request) => {
  const url = request.url();
  if (url.includes('/api/placeholders')) {
    previewRequests.push(new URL(url).searchParams.get('ids').split(',').length);
  }
});

/** What the tiles on screen show, by area. */
await page.evaluate(() => {
  window.__sample = () => {
    const grid = window.__grid;
    const top = grid.scroller.scrollTop;
    const bottom = top + grid.scroller.clientHeight;
    const counts = { photo: 0, colour: 0, sketch: 0, empty: 0 };
    for (const cell of grid.layout.cells) {
      if (cell.y > bottom) break;
      if (cell.y + cell.h <= top || (cell.flags & 2) === 0) continue;
      const area = cell.w * (Math.min(bottom, cell.y + cell.h) - Math.max(top, cell.y));
      const node = grid.mounted.get(cell.n);
      const img = node && node.firstElementChild;
      if (node && getComputedStyle(node).backgroundImage !== 'none') counts.sketch += area;
      else if (img && img.classList.contains('ready') && img.complete && img.naturalWidth > 0) counts.photo += area;
      else if (node && node.style.backgroundColor) counts.colour += area;
      else counts.empty += area;
    }
    return counts;
  };
});

/* -- a fling with the photographs held back ---------------------------- */

await page.evaluate(() => { window.__grid.scroller.scrollTop = 9000; });
await page.waitForTimeout(150);
const afterJump = await page.evaluate(() => window.__sample());
ok('a jump far away shows every tile in its own colour, not a blur',
  afterJump.sketch === 0 && afterJump.empty === 0 && afterJump.colour > 0, JSON.stringify(afterJump));

const fling = await page.evaluate(() => new Promise((resolve) => {
  const scroller = window.__grid.scroller;
  const totals = { photo: 0, colour: 0, sketch: 0, empty: 0 };
  let start = 0;
  let last = 0;
  const step = (at) => {
    if (!start) { start = at; last = at; }
    // 8 px a millisecond: a hard flick, through tiles never shown before.
    scroller.scrollTop += 8 * Math.min(50, at - last);
    last = at;
    requestAnimationFrame(() => {
      const c = window.__sample();
      for (const kind of Object.keys(totals)) totals[kind] += c[kind];
      if (at - start < 2500) step(performance.now());
      else resolve(totals);
    });
  };
  requestAnimationFrame(step);
}));
const area = fling.photo + fling.colour + fling.sketch + fling.empty;
ok('a fling through new stretches shows no blur', fling.sketch === 0, JSON.stringify(fling));
ok('…and no tile without at least its colour', fling.empty / area < 0.01, JSON.stringify(fling));

ok('what may be seen is asked a few hundred to a request',
  previewRequests.length > 0 && previewRequests.every((n) => n <= 256)
    && previewRequests.reduce((a, n) => a + n, 0) / previewRequests.length > 20,
  JSON.stringify(previewRequests));

slow = false;
await page.waitForTimeout(400);       // the scroll settles
const landed = await page.waitForFunction(() => {
  const c = window.__sample();
  return c.empty === 0 && c.colour === 0 && c.photo > 0;
}, null, { timeout: 15000, polling: 100 }).then(() => true).catch(() => false);
ok('the photographs land once they arrive', landed,
  JSON.stringify(await page.evaluate(() => window.__sample())));

/* -- opening one -------------------------------------------------------- */

/** Open the middle tile of the screen and note, on every frame until its
 *  picture is here, any thumbnail drawn on the stage or in flight. */
const openHeldBack = async (delay) => {
  await page.unrouteAll({ behavior: 'ignoreErrors' });
  await page.route(/\/api\/(file|preview)\//, async (route) => {
    if (delay) await new Promise((resolve) => setTimeout(resolve, delay));
    route.continue().catch(() => {});
  });
  const at = await page.evaluate(() => {
    const box = window.__grid.scroller.getBoundingClientRect();
    const tile = [...document.querySelectorAll('#grid .cell[data-kind="picture"]')]
      .map((n) => n.getBoundingClientRect())
      .find((r) => r.top > box.top + 80 && r.bottom < box.bottom - 80);
    window.__soft = 0; window.__colour = 0; window.__watching = true; window.__shownAt = 0;
    const from = performance.now();
    const look = () => {
      if (!window.__watching) return;
      const viewer = document.querySelector('#viewer');
      if (!viewer.hidden) {
        for (const img of viewer.querySelectorAll('.viewer-stage > img, .flying-picture')) {
          if (img.src.includes('/api/thumb/')) window.__soft += 1;
          if (img.matches('.placeholder') && img.src.startsWith('data:image/svg')) window.__colour += 1;
          if (!img.matches('.placeholder, .arriving, .flying-picture') && img.naturalWidth && !window.__shownAt) {
            window.__shownAt = performance.now() - from;
          }
        }
      }
      requestAnimationFrame(look);
    };
    look();
    return { x: tile.left + tile.width / 2, y: tile.top + tile.height / 2 };
  });
  await page.mouse.click(at.x, at.y);
  await page.waitForFunction(() => window.__shownAt, null, { timeout: 10000 }).catch(() => {});
  await page.waitForTimeout(500);
  const seen = await page.evaluate(() => {
    window.__watching = false;
    const stage = document.querySelector('#viewer-stage');
    return { soft: window.__soft, colour: window.__colour, shownAt: Math.round(window.__shownAt),
      left: stage.querySelectorAll('.placeholder, .arriving').length };
  });
  await page.keyboard.press('Escape');
  await page.waitForTimeout(500);
  return seen;
};
const held = await openHeldBack(1200);
ok('a photograph slow to come is its own colour until it is here, never a blur',
  held.soft === 0 && held.colour > 0 && held.shownAt > 1000 && held.left === 0, JSON.stringify(held));
await page.evaluate(() => { window.__grid.scroller.scrollTop += 3000; });
await page.waitForTimeout(1000);
const quick = await openHeldBack(0);
ok('one quick to come opens sharp', quick.soft === 0 && quick.shownAt > 0 && quick.left === 0, JSON.stringify(quick));

ok('no page errors', errs.length === 0, errs.join(' | '));
await done(b);
