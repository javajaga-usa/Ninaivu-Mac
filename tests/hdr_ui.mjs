/**
 * The viewer's HDR button: one photograph with its bright highlights, and back.
 *
 * The library here has no iPhone photograph, and no headless browser has an
 * HDR screen, so the page is told both: the photograph's details name an HDR
 * copy, that address answers with a picture of its own, and the screen says it
 * is a bright one. What the server makes is tested in test_true_colours.py.
 *
 *   node tests/hdr_ui.mjs
 */
import { launch, ok, done, HOME, ADMIN_USER, ADMIN_PASS } from './harness.mjs';

const b = await launch();

async function open({ bright, hasHighlights }) {
  const page = await b.newPage({ viewport: { width: 1440, height: 900 }, serviceWorkers: 'block' });
  page.setDefaultTimeout(12000);
  await page.addInitScript((high) => {
    const real = window.matchMedia.bind(window);
    window.matchMedia = (query) => (query.includes('dynamic-range')
      ? { matches: high, addEventListener() {}, removeEventListener() {} } : real(query));
  }, bright);
  await page.route(/\/api\/asset\/\d+(\?|$)/, async (route) => {
    const answer = await route.fetch();
    const item = await answer.json();
    if (item.kind === 'picture') item.hdr = `/api/preview/${item.id}?hdr=1`;
    await route.fulfill({ response: answer, json: item });
  });
  await page.route(/\/api\/preview\/\d+\?hdr=1/, async (route) => {
    const answer = await route.fetch({ url: route.request().url().replace('?hdr=1', '') });
    await route.fulfill({
      response: answer,
      headers: { ...answer.headers(), 'x-ninaivu-hdr': hasHighlights ? '1' : '0' },
    });
  });
  await page.goto(HOME, { waitUntil: 'networkidle' });
  await page.evaluate(([username, password]) => fetch('/api/auth/login', {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ username, password }),
  }), [ADMIN_USER, ADMIN_PASS]);
  await page.reload({ waitUntil: 'networkidle' });
  const id = await page.evaluate(async () => (await (await fetch('/api/assets?limit=200')).json())
    .items.find((i) => i.kind === 'picture')?.id);
  await page.waitForSelector(`.cell[data-id="${id}"]`);
  await page.click(`.cell[data-id="${id}"]`);
  await page.waitForFunction(() => {
    const img = document.querySelector('#viewer-stage img:not(.placeholder)');
    return img?.complete && img.naturalWidth > 0;
  });
  await page.waitForTimeout(300);
  return page;
}
const shown = (page) => page.$eval('#viewer-stage img:not(.placeholder)',
  (img) => img.getAttribute('src'));
const press = async (page) => {
  // The bar hides while the mouse rests.
  await page.mouse.move(600, 300);
  await page.mouse.move(640, 340);
  if (!await page.isVisible('#v-hdr')) await page.click('#v-more');
  await page.click('#v-hdr');
  await page.waitForFunction(() => !document.querySelector('#v-hdr').disabled);
};

{
  const page = await open({ bright: true, hasHighlights: true });
  const before = await shown(page);
  await press(page);
  ok('pressing it shows the HDR copy', /hdr=1/.test(await shown(page)), await shown(page));
  ok('and the button says it is on',
    await page.getAttribute('#v-hdr', 'aria-pressed') === 'true');
  await press(page);
  ok('pressing it again brings the ordinary one back', await shown(page) === before);
  await page.close();
}
{
  const page = await open({ bright: true, hasHighlights: false });
  const before = await shown(page);
  await press(page);
  ok('a photograph without highlights stays as it was', await shown(page) === before);
  ok('and the button stays off', await page.getAttribute('#v-hdr', 'aria-pressed') === 'false');
  await page.close();
}
{
  const page = await open({ bright: false, hasHighlights: true });
  ok('an ordinary screen is not offered it', await page.$eval('#v-hdr', (n) => n.hidden));
  await page.close();
}
await done(b);
