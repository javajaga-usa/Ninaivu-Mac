/* Straighten, both of them: the editor's slider and the console's review page.
 * Standalone: drawn pictures and made-up answers, no running app. */
import http from 'node:http';
import fs from 'node:fs/promises';
import path from 'node:path';
import assert from 'node:assert/strict';
import { launch } from './harness.mjs';

const root = path.resolve('ninaivu/static');
const EDITOR = (w, h) => `<link rel="stylesheet" href="/css/style.css"><link rel="stylesheet" href="/css/editor.css"><script type="module">
  import { PhotoEditor } from '/js/editor.js';
  const c = document.createElement('canvas'); c.width = ${w}; c.height = ${h}; const x = c.getContext('2d');
  x.fillStyle = '#7a9'; x.fillRect(0, 0, ${w}, ${h}); x.fillStyle = '#135'; x.fillRect(0, ${h / 2}, ${w}, ${h / 2});
  x.fillStyle = '#e00'; x.beginPath(); x.arc(${w * 0.75}, ${h * 0.25}, ${w / 60}, 0, 7); x.fill();
  window.editor = new PhotoEditor({ id: 1, src: c.toDataURL(), rotation: 0 }, () => {}); editor.open();
</script>`;
const svg = (w, h) => `data:image/svg+xml,${encodeURIComponent(`<svg xmlns="http://www.w3.org/2000/svg" width="${w}" height="${h}"><rect width="100%" height="100%" fill="red"/></svg>`)}#`;
const PAGE = `<!doctype html><link rel="stylesheet" href="/css/style.css"><link rel="stylesheet" href="/css/admin.css">
  <div id="st-status"></div><button id="st-go"></button><div id="st-review"><span id="st-count"></span><button id="st-apply"></button>
  <div id="st-grid" class="st-grid" style="width:800px"></div></div><script type="module">
  import { StraightenPanel } from '/js/straighten.js';
  window.said = []; window.panel = new StraightenPanel({ toast: (t) => said.push(t) }); panel.wire(); panel.show();
</script>`;

let items = [[1, 144, 256, 180, 90], [2, 256, 144, 270, 270], [3, 144, 256, 90, 90]]
  .map(([id, w, h, rotation, turn]) => ({ id, rotation, turn, confidence: 0.95, filename: `${id}.jpg`, thumb: svg(w, h), thumb_v: 1 }));
let progress = { kind: 'surveying', status: 'done', started_at: 1, ended_at: 2, errors: 0, running: false };
let failing = false, reads = 0;
const server = http.createServer(async (req, res) => {
  const send = (body, type = 'application/json') => { res.setHeader('Content-Type', type); res.end(typeof body === 'string' || Buffer.isBuffer(body) ? body : JSON.stringify(body)); };
  const url = new URL(req.url, 'http://x');
  if (url.pathname === '/editor') return send(EDITOR(+url.searchParams.get('w'), +url.searchParams.get('h')), 'text/html');
  if (url.pathname === '/page') return send(PAGE, 'text/html');
  if (url.pathname === '/api/straighten/status') {
    if (failing) { res.writeHead(500); return res.end('{}'); }
    return send({ model: { ready: true, present: true, opencv: { available: true } }, counts: { pending: items.length }, progress });
  }
  if (url.pathname === '/api/straighten/proposals') { reads += 1; return send({ items, total: items.length, snapshot: 's' }); }
  if (url.pathname === '/api/straighten/apply') {
    // Over before the page can ask how it is going.
    items = items.filter((i) => i.id === 3);
    progress = { ...progress, kind: 'applying', started_at: 3, ended_at: 4, errors: 1 };
    return send({ ok: true });
  }
  try { return send(await fs.readFile(path.join(root, path.normalize(url.pathname))), url.pathname.endsWith('.css') ? 'text/css' : 'text/javascript'); }
  catch { res.writeHead(404); return res.end(); }
});
await new Promise((done) => server.listen(0, '127.0.0.1', done));
const base = `http://127.0.0.1:${server.address().port}`;
let browser;
try {
  browser = await launch();
  const page = await browser.newPage({ viewport: { width: 1300, height: 850 } });
  const errors = []; page.on('pageerror', (e) => errors.push(e.message));

  for (const [w, h] of [[800, 600], [600, 800], [1600, 900], [500, 500]]) {
    await page.goto(`${base}/editor?w=${w}&h=${h}`);
    await page.waitForFunction(() => window.editor?.ready);
    for (const angle of [10, -15, 0.5]) {
      const blank = await page.evaluate((a) => {
        editor.geometry.straighten = a; editor.buildStage();
        const d = editor.stage.getContext('2d').getImageData(0, 0, editor.stage.width, editor.stage.height).data;
        let n = 0; for (let i = 3; i < d.length; i += 4) if (d[i] < 250) n += 1;
        return n;
      }, angle);
      assert.equal(blank, 0, `no blank corner at ${angle}° on ${w}x${h}`);
    }
  }

  // The picture turns while the slider is dragged, and is saved as it was shown.
  await page.goto(`${base}/editor?w=2400&h=1600`);
  await page.waitForFunction(() => window.editor?.ready);
  const drag = await page.evaluate(async () => {
    const slider = document.querySelector('#pe-straighten');
    const settled = async () => { await new Promise((r) => requestAnimationFrame(() => requestAnimationFrame(r))); while (editor.rendering) await new Promise((r) => setTimeout(r, 5)); };
    const shot = () => editor.photo.getContext('2d').getImageData(0, 0, editor.photo.width, editor.photo.height).data;
    const apart = (a, b) => { let n = 0; for (let i = 0; i < a.length; i += 4) if (Math.abs(a[i] - b[i]) > 40) n += 1; return n / (a.length / 4); };
    await settled(); const before = shot(), stage = editor.stage;
    slider.value = 4; slider.dispatchEvent(new Event('input')); slider.value = 8; slider.dispatchEvent(new Event('input'));
    await settled(); const during = shot(), untouched = editor.stage === stage;
    slider.dispatchEvent(new Event('change')); await settled(); const after = shot();
    return { moved: apart(before, during), settledBy: apart(during, after), untouched, steps: editor.history.length, blank: after.some((v, i) => i % 4 === 3 && v < 250) };
  });
  assert.ok(drag.moved > 0.02, `turned while dragging (${drag.moved})`);
  assert.ok(drag.settledBy < 0.005, `what is kept is what was shown (${drag.settledBy})`);
  assert.ok(drag.untouched, 'the full-size picture is made once, on letting go');
  assert.equal(drag.steps, 1, 'one drag is one step to undo');
  assert.equal(drag.blank, false);

  // A spot healed before straightening stays on its blemish.
  await page.goto(`${base}/editor?w=1200&h=800`);
  await page.waitForFunction(() => window.editor?.ready);
  const red = await page.evaluate(() => {
    const count = () => { const d = editor.stage.getContext('2d').getImageData(0, 0, editor.stage.width, editor.stage.height).data; let n = 0; for (let i = 0; i < d.length; i += 4) if (d[i] > 180 && d[i + 1] < 80) n += 1; return n; };
    const before = count();
    document.querySelector('#pe-spot').value = document.querySelector('#pe-spot').max; editor.retouchMode = 'redeye';
    editor.retouchAt({ x: editor.preview.width * 0.75, y: editor.preview.height * 0.25 });
    const healed = count(); editor.geometry.straighten = 12; editor.geometry.quarter = 90; editor.buildStage();
    return { before, healed, turned: count() };
  });
  assert.ok(red.before > 500 && red.healed === 0 && red.turned === 0, `the spot follows the photograph (${JSON.stringify(red)})`);

  // The review page.
  await page.goto(`${base}/page`);
  await page.waitForFunction(() => document.querySelectorAll('.st-card').length === 3);
  const cards = await page.evaluate(() => [...document.querySelectorAll('.st-shot')].map((s) => {
    const a = s.getBoundingClientRect(), i = s.firstChild.getBoundingClientRect();
    return { fits: i.width <= a.width + 1 && i.height <= a.height + 1, contain: getComputedStyle(s.firstChild).objectFit, turn: s.firstChild.style.transform };
  }));
  assert.ok(cards.every((c) => c.fits && c.contain === 'contain'), `whole pictures: ${JSON.stringify(cards)}`);
  assert.deepEqual(cards.map((c) => c.turn), ['rotate(90deg)', 'rotate(270deg)', 'rotate(90deg)'], 'turned from the way it is shown now');

  await page.evaluate(() => { window.card = document.querySelector('[data-id="3"]'); card.click(); return panel.refresh(); });
  assert.ok(await page.evaluate(() => card.isConnected && !card.classList.contains('chosen')), 'a refresh with nothing new leaves the cards alone');
  assert.equal(reads, 1);
  await page.click('#st-apply');
  await page.waitForFunction(() => document.querySelectorAll('.st-card').length === 1);
  assert.ok(await page.evaluate(() => !document.querySelector('.st-card').classList.contains('chosen')), 'still skipped');
  assert.match(await page.textContent('#st-status'), /1 could not be read/);

  failing = true;
  await page.evaluate(async () => { said.length = 0; await panel.refresh(); await panel.refresh(); });
  assert.deepEqual(await page.evaluate(() => [said.length, panel.timer != null]), [1, true], 'said once, and still asking');
  assert.deepEqual(errors, []);
  console.log('straighten: all passed');
} finally { await browser?.close(); server.close(); }
