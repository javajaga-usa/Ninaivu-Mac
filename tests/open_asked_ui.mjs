/**
 * What the Mac opens the family app at: a photograph (a Spotlight result, a
 * desktop widget) at /#photo-12, a search (Siri, Shortcuts) at /#search-…
 */
import { launch, ok, done, HOME, signInAtHome } from './harness.mjs';

const browser = await launch();
const context = await browser.newContext({ viewport: { width: 1280, height: 800 } });
const page = await context.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(e.message));

await signInAtHome(page);
await page.waitForFunction(() => document.querySelectorAll('#grid .cell').length > 1, { timeout: 15000 });
const id = await page.evaluate(async () => {
  const cell = document.querySelectorAll('#grid .cell')[1];
  return Number(cell.dataset.id);
});
ok('the grid has a photograph to ask for', id > 0, String(id));

const shown = () => page.waitForSelector('#viewer:not([hidden])', { timeout: 10000 }).then(() => true, () => false);

await page.goto('about:blank');
await page.goto(`${HOME}/#photo-${id}`, { waitUntil: 'networkidle' });
ok('/#photo-N opens that photograph', await shown());
ok('and the address forgets it', !page.url().includes('#photo'), page.url());
await page.keyboard.press('Escape');
await page.waitForSelector('#viewer', { state: 'hidden', timeout: 5000 });

await page.evaluate((n) => { location.hash = `#photo-${n}`; }, id);
ok('in a page already open too', await shown());
await page.keyboard.press('Escape');
await page.waitForSelector('#viewer', { state: 'hidden', timeout: 5000 });

const asked = page.waitForRequest((r) => decodeURIComponent(r.url().replace(/\+/g, ' ')).includes('red car'),
  { timeout: 10000 }).then(() => true, () => false);
await page.evaluate(() => { location.hash = '#search-red%20car'; });
ok('/#search-words fills the search box', (await page.inputValue('#search')) === 'red car');
ok('and searches', await asked);

await page.evaluate(() => { location.hash = '#photo-abc'; });
await page.waitForTimeout(300);
ok('anything else opens nothing', await page.locator('#viewer').isHidden());

ok('no script errors', errors.length === 0, errors.join(' | '));
await done(browser);
