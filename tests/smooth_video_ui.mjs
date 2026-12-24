// @fixture playback
/**
 * Videos start at once and pass from one to the next without a wait.
 *
 * An MKV holding a picture the browser plays is repackaged, not encoded; one
 * that has to be encoded is watched from the conversion while the copy is
 * made, and the copy takes over at the same moment; an MP4 or MOV the browser
 * cannot open after all gets a copy too, where it used to stay black; and a
 * video paged past is let go of.
 *
 * The Chromium that Playwright brings has no H.264, so what needs it (every
 * encoded copy) is checked only in a browser that has it: --engine webkit, or
 * PLAYWRIGHT_BROWSER pointing at Google Chrome.
 */
import { launch, ok, done, signInAtHome } from './harness.mjs';

const browser = await launch({ args: ['--autoplay-policy=no-user-gesture-required'] });
const context = await browser.newContext({ viewport: { width: 1280, height: 860 }, serviceWorkers: 'block' });
const page = await context.newPage();
const errors = [];
page.on('pageerror', (e) => errors.push(e.message));
const asked = [];
page.on('request', (r) => asked.push(r.url()));
await signInAtHome(page);
await page.waitForFunction(() => document.querySelectorAll('#grid .cell').length > 0, null, { timeout: 30000 });
const items = await page.evaluate(async () => (await (await fetch('/api/assets?kinds=video&limit=20')).json()).items);
const idOf = (name) => items.find((i) => i.name === name)?.id;
const h264 = await page.evaluate(() => document.createElement('video')
  .canPlayType('video/mp4; codecs="avc1.4d401f"') !== '');
const vp9 = await page.evaluate(() => document.createElement('video')
  .canPlayType('video/mp4; codecs="vp09.00.40.08"') !== '');
console.log(`  h264 ${h264}, vp9 ${vp9}`);

const tile = (name) => page.locator(`#grid .cell[data-id="${idOf(name)}"]`).first();
const state = () => page.evaluate(() => {
  const v = document.querySelector('.viewer-stage video:not([style*="hidden"])');
  return v && { src: v.currentSrc, time: v.currentTime, paused: v.paused, width: v.videoWidth,
    poster: v.poster, count: document.querySelectorAll('.viewer-stage video').length };
});
const playing = (part, timeout = 15000) => page.waitForFunction((wanted) => {
  const v = document.querySelector('.viewer-stage video:not([style*="hidden"])');
  return v && v.currentSrc.includes(wanted) && v.videoWidth > 0 && v.currentTime > 0.2;
}, part, { timeout }).then(() => true, () => false);
const close = () => page.keyboard.press('Escape');

// Every poster a video is given, from the moment it is on the page.
await page.evaluate(() => {
  window.__posters = [];
  new MutationObserver(() => {
    for (const v of document.querySelectorAll('.viewer-stage video')) {
      const poster = v.getAttribute('poster');
      if (poster && !window.__posters.includes(poster)) window.__posters.push(poster);
    }
  }).observe(document.querySelector('#viewer-stage'), { childList: true, subtree: true, attributes: true });
});

// One that plays as it is.
await tile('plays.mp4').click();
ok('a video that plays as it is does', await playing('/api/file/'));
const posters = await page.evaluate(() => window.__posters);
ok('it shows its own colour while it loads, not a stretched thumbnail',
  posters.length > 0 && posters.every((p) => p.startsWith('data:image/svg+xml')), JSON.stringify(posters));
ok('…which its first frame replaces', !(await state()).poster);

// The next one is got ready while this one is watched.
await page.waitForTimeout(2500);
const order = await page.evaluate(() => [...document.querySelectorAll('#grid .cell')].map((c) => Number(c.dataset.id)));
const after = items.find((i) => i.id === order[order.indexOf(idOf('plays.mp4')) + 1]);
console.log(`  next is ${after?.name}`);
ok('the video after it is got ready', after?.name !== 'repackage.mkv'
  || asked.some((u) => u.includes(`/api/proxy/${after.id}`) && u.includes('warm=1')));
await close();

// One that only needs repackaging.
if (vp9) {
  const began = Date.now();
  await tile('repackage.mkv').click();
  ok('an MKV the browser plays inside is repackaged', await playing('/api/proxy/'));
  console.log(`  playing after ${Date.now() - began} ms`);
  const seen = await state();
  ok('at its own size', seen.width === 640, seen.width);
  ok('without the live conversion', !asked.some((u) => u.includes(`/api/stream/${idOf('repackage.mkv')}`)));
  // As a drag along the bar does it: one moment after another.
  await page.waitForFunction(() => performance.getEntriesByType('resource')
    .some((e) => e.name.includes('/api/scrub/')), null, { timeout: 15000 });
  await page.waitForTimeout(500);
  const dragged = await page.evaluate(async () => {
    const v = document.querySelector('.viewer-stage video');
    const seen = [];
    for (const at of [4.5, 9.5, 15]) {
      v.currentTime = at;
      await new Promise((r) => { setTimeout(r, 120); });
      const b = document.querySelector('.scrub-preview.on');
      seen.push(b && [b.lastChild.textContent, b.firstChild.style.backgroundPosition, parseFloat(b.style.left)]);
    }
    return seen;
  });
  ok('dragging shows the moment and its time', dragged.map((d) => d?.[0]).join() === '0:04,0:09,0:15', JSON.stringify(dragged));
  ok('a different picture for each, further along', dragged.every(Boolean)
    && new Set(dragged.map((d) => d[1])).size === 3 && dragged[0][2] < dragged[2][2]);
  if (process.env.NINAIVU_SHOTS) await page.screenshot({ path: `${process.env.NINAIVU_SHOTS}/scrub-${process.env.PLAYWRIGHT_ENGINE || 'chromium'}.png` });
  await page.waitForFunction(() => !document.querySelector('.scrub-preview.on'), null, { timeout: 5000 })
    .then(() => ok('and goes afterwards', true), () => ok('and goes afterwards', false));
  await page.waitForFunction(() => document.querySelector('.viewer-stage video').currentTime > 15.2, null, { timeout: 8000 })
    .then(() => ok('it can be skipped through', true), () => ok('it can be skipped through', false));
  await close();
}

// One lying on its side is turned with the button, stays turned, and its
// controls stay the right way up: the video itself comes turned.
for (const name of ['plays.mp4', ...(vp9 ? ['repackage.mkv'] : [])]) {
  const upright = (width, height) => page.waitForFunction(([w, h]) => {
    const v = document.querySelector('.viewer-stage video:not([style*="hidden"])');
    return v && v.videoWidth === w && v.videoHeight === h && v.currentTime > 0.2;
  }, [width, height], { timeout: 15000 }).then(() => true, () => false);
  await tile(name).click();
  ok(`${name} plays as it was filmed`, await upright(640, 480));
  await page.evaluate(() => { document.querySelector('.viewer-stage video').currentTime = 2.5; });
  await page.click('#v-rotate');
  ok(`${name} is turned in the player`, await upright(480, 640), JSON.stringify(await state()));
  ok('…from the moment it was at', (await state()).time > 2, (await state()).time);
  ok('…and not by turning its controls', await page.evaluate(() => {
    for (let e = document.querySelector('.viewer-stage video'); e && e.id !== 'viewer'; e = e.parentElement) {
      const { transform } = getComputedStyle(e);
      if (transform !== 'none' && Math.abs(new DOMMatrix(transform).b) > 0.01) return false;
    }
    return true;
  }));
  await close();
  await tile(name).click();
  ok(`${name} is still turned when it is opened again`, await upright(480, 640));
  for (let n = 0; n < 3; n += 1) await page.click('#v-rotate');     // quicker than each is saved
  ok('three quick presses bring it back round', await upright(640, 480));
  await page.waitForFunction(async (id) => (await (await fetch(`/api/asset/${id}`)).json()).rotation === 0, idOf(name), { timeout: 5000 }).catch(() => {});
  const saved = await page.evaluate(async (id) => (await (await fetch(`/api/asset/${id}`)).json()).rotation, idOf(name));
  ok('…and that is what is saved', saved === 0, saved);
  await close();
}

// One whose picture the browser will not open, in a container it does.
await tile('inside.mov').click();
// Safari's engine does play MPEG-4 in a MOV, as it is.
if (await playing('/api/', 15000)) {
  ok('a MOV with an old picture inside plays', true, (await state()).src);
} else {
  ok('a MOV with an old picture inside plays, or gets a copy', !h264
    && asked.some((u) => u.includes(`/api/proxy/${idOf('inside.mov')}`)));
}
await close();

// One that has to be encoded, with the copy held back so there is a wait.
if (h264) {
  let held = true;
  const id = idOf('encode.avi');
  await page.route(new RegExp(`/api/proxy/${id}`), (route) => (held
    ? route.fulfill({ status: 202, contentType: 'application/json',
      body: JSON.stringify({ state: 'building', percent: 30, message: '' }) })
    : route.continue()));
  await tile('encode.avi').click();
  // Safari is handed the stream's bytes, so its address is a blob's.
  const streamed = await page.waitForFunction(() => {
    const v = document.querySelector('.viewer-stage video');
    return v && !v.currentSrc.includes('/api/proxy/') && v.currentTime > 0.5;
  }, null, { timeout: 12000 }).then(() => true, () => false);
  ok('it is watched while it is converted', streamed);
  ok('the progress panel is out of the way', !(await page.locator('.viewer-stage .proxy-bar').isVisible()));
  const before = await state();
  // Every moment shown, to see the hand-over neither jumps nor stops.
  await page.evaluate(() => {
    window.moments = [];
    const look = () => {
      const v = document.querySelector('.viewer-stage video:not([style*="hidden"])');
      if (v) window.moments.push([performance.now(), v.currentTime, v.currentSrc.includes('/api/proxy/') === false]);
      window.looking = requestAnimationFrame(look);
    };
    look();
  });
  held = false;
  ok('the finished copy takes over', await playing('/api/proxy/', 20000));
  await page.waitForTimeout(1000);
  const moments = await page.evaluate(() => { cancelAnimationFrame(window.looking); return window.moments; });
  if (streamed) {
    const swap = moments.findIndex((m, i) => i && moments[i - 1][2] && !m[2]);
    const jump = swap > 0 ? moments[swap][1] - moments[swap - 1][1] : NaN;
    ok('at the same moment of the video', Math.abs(jump) < 0.25, jump);
    ok('only one video is left', (await state()).count === 1);
    ok('and it did not start again', (await state()).time > before.time);
  }
  await close();
}
ok('closing lets the video go', await page.evaluate(() => !document.querySelector('.viewer-stage video')));
ok('no page errors', errors.length === 0, errors.join(' | '));
await done(browser);
