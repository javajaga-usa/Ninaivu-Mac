/**
 * The TV album in a TV's web browser (ninaivu/server/tv_page.py): opened with
 * nobody signed in, it shows the chosen album's photographs one after another,
 * and a remote's keys move, pause and carry on.
 *
 *   node tests/tv_page_ui.mjs   (wants both apps up, admin dad / correcthorse1)
 */
import { launch, ok, done, HOME, ADMIN } from './harness.mjs';

const b = await launch();
const shots = process.env.NINAIVU_SHOTS || '';

const con = await b.newPage({ viewport: { width: 1400, height: 1000 } });
await con.goto(ADMIN, { waitUntil: 'networkidle' });
await con.fill('#gate input[type="text"]', 'dad');
await con.fill('#gate input[type="password"]', 'correcthorse1');
await con.click('#gate .btn.primary');
await con.waitForSelector('.admin-person', { state: 'attached', timeout: 20000 });
const send = (method, url, body) => con.evaluate(async (a) => {
  const r = await fetch(a.url, {
    method: a.method, headers: { 'Content-Type': 'application/json' },
    body: a.body && JSON.stringify(a.body),
  });
  return r.json();
}, { method, url, body });

const tvPage = async () => {
  const context = await b.newContext({ viewport: { width: 1920, height: 1080 } });
  const page = await context.newPage();
  page.errs = [];
  page.on('pageerror', (e) => page.errs.push(e.message));
  await page.goto(`${HOME}/tv`);
  return page;
};
const shown = (page) => page.evaluate(() => document.querySelector('.photo.shown')?.getAttribute('src') || '');

await send('PUT', '/api/admin/tv-album', { album_id: 0 });
const empty = await tvPage();
await empty.waitForFunction(() => /choose an album/.test(document.querySelector('#message').textContent));
ok('with no TV album the page says where to choose one', true);
await empty.context().close();

const found = await send('GET', '/api/assets?limit=60');
const ids = found.items.filter((i) => i.kind === 'picture').slice(0, 3).map((i) => i.id);
ok('test fixture: at least two photographs', ids.length >= 2, String(ids));
const album = await send('POST', '/api/albums', { name: `TV page ${Date.now()}` });
await send('POST', `/api/albums/${album.id}/items`, { ids });
await send('PUT', '/api/admin/tv-album', { album_id: album.id });

const tv = await tvPage();
await tv.waitForSelector('.photo.shown', { timeout: 20000 });
const seen = [await shown(tv)];
for (let n = 0; n < ids.length - 1; n += 1) {
  await tv.keyboard.press('ArrowRight');
  await tv.waitForFunction((was) => {
    const now = document.querySelector('.photo.shown')?.getAttribute('src');
    return now && now !== was;
  }, seen[n], { timeout: 10000 });
  seen.push(await shown(tv));
}
ok('Right shows each photograph of the album once',
   seen.map((s) => Number(s.match(/(\d+)\.jpg/)[1])).sort((x, y) => x - y).join()
   === [...ids].sort((x, y) => x - y).join(), seen.join(' '));
await tv.keyboard.press('ArrowLeft');
await tv.waitForFunction((want) => document.querySelector('.photo.shown')?.getAttribute('src') === want, seen[seen.length - 2], { timeout: 10000 });
ok('Left goes back', true);
ok('the clock is shown', /^\d+:\d\d$/.test(await tv.textContent('#clock')));
if (shots) { await tv.waitForTimeout(1800); await tv.screenshot({ path: `${shots}/tv-page.png` }); }
await tv.keyboard.press('Enter');
await tv.waitForTimeout(500);
await tv.keyboard.press('Enter');
ok('OK pauses once it is full screen', /Paused/.test(await tv.textContent('#hint')), await tv.textContent('#hint'));
ok('the video that keeps a TV awake is playing', await tv.$eval('#awake', (v) => !v.paused));
ok('no errors on the page', tv.errs.length === 0, tv.errs.join('; '));

await send('PUT', '/api/admin/tv-album', { album_id: 0 });
await done(b);
