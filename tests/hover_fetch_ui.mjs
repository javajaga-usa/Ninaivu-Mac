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

const last = tiles.at(-1);
await p.mouse.move(last.x, last.y);
await p.waitForTimeout(900);
ok('resting on a tile fetches that photograph', files.includes(last.id), files.join(' '));
ok('and no other', files.every((id) => id === last.id), files.join(' '));
ok('no page errors', errs.length === 0, errs.join(' | '));
await done(b);
