// @fixture year
/**
 * Scan old prints with the iPhone, in a browser on the Mac: "Use my iPhone"
 * is there only when the server offers it, the page waits while the Mac's own
 * window is open, shows the prints in what came back, says so when nothing
 * did, and closes the window when the page is closed.
 *
 * The server's side is stood in for (page.route): the window, and who may
 * open it, are tests/test_print_camera.py.
 */
import { launch, ok, done, signInAtHome } from './harness.mjs';

const browser = await launch();
const errors = [];
const THUMB = 'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7';
const caps = (iphone) => ({
  restore: false, upscale: false, year_guess: false, needs_review: false,
  max_photos: 10, max_photo_mb: 60, folder: 'Scanned prints', iphone,
});

const context = await browser.newContext({ serviceWorkers: 'block', viewport: { width: 1280, height: 800 } });
const page = await context.newPage();
page.on('pageerror', (e) => errors.push(e.message));
await signInAtHome(page);

const state = { iphone: false, now: 'open', opened: 0, closed: 0, taken: 0 };
const json = (route, body, status = 200) => route.fulfill({
  status, contentType: 'application/json', body: JSON.stringify(body),
});
await page.route(/\/api\/prints\/capabilities$/, (route) => json(route, caps(state.iphone)));
await page.route(/\/api\/prints\/camera$/, (route) => {
  state.opened += 1;
  return json(route, { id: 'b'.repeat(32) }, 202);
});
await page.route(/\/api\/prints\/camera\/b+$/, (route) => {
  if (route.request().method() === 'DELETE') { state.closed += 1; return json(route, { ok: true }); }
  return json(route, { state: state.now });
});
await page.route(/\/api\/prints\/camera\/b+\/take$/, (route) => {
  state.taken += 1;
  return json(route, {
    session: 'a'.repeat(32), guess: null, capabilities: caps(true),
    photos: [{ name: 'iPhone 01.heic', prints: [0, 1].map((index) => ({ index, whole: false, width: 160, height: 120, thumb: THUMB })) }],
  });
});

const open = async () => {
  await page.evaluate(() => document.getElementById('prints-btn').click());
  await page.waitForSelector('#prints-modal:not([hidden])');
};
const status = () => page.locator('#prints-status').textContent();

await open();
await page.waitForTimeout(400);
ok('not offered away from the Mac', await page.locator('#prints-iphone').isHidden());
await page.locator('#prints-close').click();

state.iphone = true;
await open();
await page.waitForSelector('#prints-iphone:not([hidden])');
await page.locator('#prints-iphone').click();
await page.waitForFunction(() => document.querySelector('#prints-status').textContent.includes('window on this Mac.'));
ok('the page says where to take them', state.opened === 1, await status());
if (process.env.NINAIVU_SHOTS) await page.screenshot({ path: `${process.env.NINAIVU_SHOTS}/print-camera.png` });
state.now = 'done';
await page.waitForSelector('#prints-review:not([hidden])', { timeout: 10000 });
ok('what the iPhone took is shown as prints', state.taken === 1
  && (await page.locator('#prints-grid .prints-tile').count()) === 2);
ok('and can be saved', await page.locator('#prints-save').isVisible());

state.now = 'open';
await page.locator('#prints-again').click();
await page.locator('#prints-iphone').click();
await page.waitForFunction(() => document.querySelector('#prints-status').textContent.includes('window on this Mac.'));
state.now = 'cancelled';
await page.waitForFunction(() => document.querySelector('#prints-status').textContent === 'No photos were taken.', null, { timeout: 10000 });
ok('nothing taken is said', true);

state.now = 'open';
const before = state.closed;
await page.locator('#prints-iphone').click();
await page.waitForFunction(() => document.querySelector('#prints-status').textContent.includes('window on this Mac.'));
await page.locator('#prints-close').click();
await page.waitForTimeout(500);
ok('closing the page closes the window', state.closed === before + 1 && await page.locator('#prints-modal').isHidden());

ok('no page errors', errors.length === 0, errors.join(' | '));
await browser.close();
done();
