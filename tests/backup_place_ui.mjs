/**
 * The Health page's Copies of the index: said to be at risk while they are on
 * the index's own disk, with each other connected disk one press away
 * (ninaivu/storage/backup.py places, use_folder).
 *
 * The disks are made up: a run on a real Mac must never write to one of its own.
 *
 *   node tests/backup_place_ui.mjs   (wants the console up)
 * @fixture several
 */
import { mkdtempSync, readdirSync, rmSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { launch, ok, done, signInAtConsole } from './harness.mjs';

const disk = mkdtempSync(join(tmpdir(), 'ninaivu-disk-'));
const folder = join(disk, 'Ninaivu index copies');
const b = await launch();
const errs = [];
const context = await b.newContext({ viewport: { width: 1280, height: 900 }, serviceWorkers: 'block' });
const page = await context.newPage();
page.on('pageerror', (e) => errs.push(e.message));
await page.route('**/api/admin/backups/places', (route) => route.fulfill({
  json: { places: [{ label: 'Family Disk', folder, free: 900 * 1024 ** 3, holds_library: false }] } }));
await signInAtConsole(page);

await page.click('#tab-groups button[data-group="backup"]').catch(() => {});
await page.click('#tabs button[data-tab="health"]');
const offer = page.locator('#backup-places button', { hasText: 'Family Disk' });
await offer.waitFor({ timeout: 15000 });
const warning = await page.textContent('#backup-drive-warning');
ok('says what one failing disk would take', warning.includes('voice stories') && await page.isVisible('#backup-drive-warning'), warning);
ok('any folder can be chosen too', await page.locator('#backup-places button', { hasText: 'Choose a folder' }).count() === 1);
if (process.env.SHOT) {
  await page.locator('.block', { has: page.locator('#backup-places') }).screenshot({ path: `${process.env.SHOT}.png` });
}

await offer.click();
await page.locator('#backup-places button', { hasText: 'Keep them on this computer' }).waitFor({ timeout: 15000 });
const began = Date.now();
let kept = [];
while (!kept.length && Date.now() - began < 30000) {
  try { kept = readdirSync(folder).filter((name) => /^ninaivu_backup_.*\.tar\.gz$/.test(name)); } catch { /* not yet */ }
  if (!kept.length) await page.waitForTimeout(250);
}
ok('the first copy is made there at once', kept.length === 1, String(kept));

await page.waitForFunction(() => !document.querySelector('#backup-now').disabled);
await page.locator('#backup-places button', { hasText: 'Keep them on this computer' }).click();
await page.waitForFunction(async () => (await (await fetch('/api/admin/backups')).json()).chosen === '', null, { timeout: 15000 });
ok('and it can be put back', readdirSync(folder).includes(kept[0]), 'the copy made there was removed');

ok('no script errors', errs.length === 0, errs.join('\n'));
rmSync(disk, { recursive: true, force: true });
await done(b);
