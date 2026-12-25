/**
 * A photograph is fetched as the mouse comes to rest on its tile.
 *
 * An iPhone's HEIC is made into a picture the browser can show the first time
 * it is opened, half a second for a large one, and all of it was waited for
 * after the click. Resting the mouse on a tile starts that. The mouse merely
 * crossing the gallery fetches nothing, and neither does a finger, whose own
 * press still does.
 *
 * @fixture busy
 */
import { launch, ok, done, signInAtHome } from './harness.mjs';

const b = await launch();
const ctx = await b.newContext({ viewport: { width: 1280, height: 860 }, serviceWorkers: 'block' });
const p = await ctx.newPage();
const errs = [];
p.on('pageerror', (e) => errs.push(e.message));
await signInAtHome(p);
await p.waitForFunction(() => document.querySelectorAll('#grid .cell').length > 20, null, { timeout: 30000 });
await p.waitForTimeout(1000);

// Only done close by, and a busy test machine answers like a far one.
const nearby = () => p.evaluate(async () => {
  const link = await import('/static/js/preload-policy.js');
  link.forgetThumbWaits();
  for (let i = 0; i < 24; i++) link.noteThumbWait(20);
});
await nearby();

let files = [];
p.on('request', (r) => { const m = r.url().match(/\/api\/file\/(\d+)/); if (m) files.push(m[1]); });
const tiles = await p.locator('#grid .cell').evaluateAll((cells) => cells.map((c) => {
  const r = c.getBoundingClientRect();
  return { id: c.dataset.id, x: r.x + r.width / 2, y: r.y + r.height / 2 };
}).filter((t) => t.id && t.y > 160 && t.y < 760).slice(0, 8));

for (const t of tiles) { await p.mouse.move(t.x, t.y); await p.waitForTimeout(30); }
await p.mouse.move(2, 2);
await p.waitForTimeout(500);
ok('the mouse crossing the gallery fetches nothing', tiles.length > 3 && files.length === 0,
  `${tiles.length} tiles, fetched ${files.join(' ')}`);

await nearby();
const last = tiles.at(-1);
await p.mouse.move(last.x, last.y);
await p.waitForTimeout(900);
ok('resting on a tile fetches that photograph', files.includes(last.id), files.join(' '));
ok('and no other', files.every((id) => id === last.id), files.join(' '));
// A sign-in screen, a dialog or the viewer closes, and a tile is where the
// mouse already was. Nobody pointed at that photograph.
const first = tiles[0];
await p.evaluate(() => {
  const cover = document.createElement('div');
  cover.id = 'test-cover';
  cover.style.cssText = 'position:fixed;inset:0;z-index:2147483647';
  document.body.append(cover);
});
await p.mouse.move(first.x, first.y);
await p.waitForTimeout(300);
files = [];
await nearby();
await p.evaluate(() => document.getElementById('test-cover').remove());
await p.waitForTimeout(900);
ok('a tile uncovered under a still mouse is not fetched', files.length === 0, files.join(' '));
await nearby();
await p.mouse.move(first.x + 3, first.y + 3);
await p.waitForTimeout(900);
ok('until the mouse moves on it', files.includes(first.id), files.join(' '));

// The person changes while an answer is on its way: it was the last one's.
const late = tiles[1];
let release;
await ctx.route(`**/api/asset/${late.id}`, async (route) => {
  const answer = await route.fetch();
  await new Promise((resolve) => { release = resolve; });
  await route.fulfill({ response: answer });
});
await p.evaluate(() => window.__mv.viewer.forget());
await nearby();
await p.mouse.move(late.x, late.y);
for (let i = 0; i < 40 && !release; i++) await p.waitForTimeout(50);
await p.evaluate(() => window.__mv.viewer.forget());
release?.();
await p.waitForTimeout(500);
ok('an answer that arrives after the person changed is not kept',
  !!release && await p.evaluate(() => window.__mv.viewer.cache.size) === 0);
ok('no page errors', errs.length === 0, errs.join(' | '));
await done(b);
