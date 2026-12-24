/**
 * Touch ID and Face ID, from the profile sheet to the lock screen.
 *
 * Chromium's own virtual authenticator stands in for the sensor: a real
 * browser asks it exactly as it asks a Mac's Touch ID, and Ninaivu checks a
 * real signature. The page is opened at "localhost" rather than 127.0.0.1,
 * because a browser allows no passkey at a bare address, and the test looks
 * at what the page says there too.
 *
 *   node tests/passkeys_ui.mjs
 * @fixture several
 */
import fs from 'node:fs';
import path from 'node:path';
import { launch, ok, done, HOME, ADMIN, ADMIN_USER, ADMIN_PASS, ENGINE } from './harness.mjs';

const SHOTS = path.join(process.env.NINAIVU_SHOTS || 'shots', 'passkeys');
fs.mkdirSync(SHOTS, { recursive: true });
const named = (url) => url.replace('127.0.0.1', 'localhost');

const browser = await launch();
if (ENGINE !== 'chromium') {
  ok('skipped: only Chromium has a stand-in sensor', true);
  await done(browser);
}
const context = await browser.newContext({ viewport: { width: 1200, height: 900 }, deviceScaleFactor: 2 });
const errors = [];

async function open(url) {
  const page = await context.newPage();
  page.setDefaultTimeout(8000);
  page.on('pageerror', (e) => errors.push(e.message));
  const session = await context.newCDPSession(page);
  await session.send('WebAuthn.enable');
  const { authenticatorId } = await session.send('WebAuthn.addVirtualAuthenticator', { options: {
    protocol: 'ctap2', transport: 'internal', hasResidentKey: true,
    hasUserVerification: true, isUserVerified: true, automaticPresenceSimulation: true } });
  await page.goto(url, { waitUntil: 'load' });
  return { page, session, authenticatorId };
}
const shoot = (page, name) => page.screenshot({ path: path.join(SHOTS, `${name}.png`) });

const openProfile = async (p) => { await p.click('#profile-btn'); await p.click('#profile-open'); };

const { page, session, authenticatorId } = await open(named(HOME));
await page.waitForSelector('#gate:not([hidden]) .gate-card');
ok('nobody has set it up, so it is not offered', !(await page.$('.passkey-button')));

const signInWithPassword = async (p) => {
  const byName = await p.$('.picker-foot .gate-skip');
  if (byName) await byName.click();
  await p.fill('#gate input[name="username"]', ADMIN_USER);
  await p.fill('#gate input[name="password"]', ADMIN_PASS);
  await p.click('#gate .gate-submit');
  await p.waitForSelector('#gate', { state: 'hidden' });
};
await signInWithPassword(page);

// -- adding this device ------------------------------------------------------
await openProfile(page);
await page.waitForSelector('.passkeys:not([hidden]) > .btn');
await page.locator('.passkeys').scrollIntoViewIfNeeded();
await shoot(page, 'profile-before');
await page.click('.passkeys > .btn');
await page.fill('#secret-input', 'not the password');
await page.click('#secret-modal .btn.primary');
await page.waitForFunction(() => document.body.innerText.includes("That password isn't right."));
ok('a wrong password adds nothing', !(await page.$('.passkey-row')));

await page.click('.passkeys > .btn');
await page.fill('#secret-input', ADMIN_PASS);
await page.click('#secret-modal .btn.primary');
await page.waitForSelector('.passkey-row');
await page.locator('.passkey-row').scrollIntoViewIfNeeded();
ok('the device is on the list', (await page.textContent('.passkey-row')).includes('localhost'));
await shoot(page, 'profile-after');

// -- the lock screen, in the page that set it up -------------------------------
await page.click('#profile-sheet .sheet-head .icon-btn');
await page.evaluate(() => fetch('/api/auth/lock', {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' })
  .then(() => fetch('/api/assets?limit=1')));
await page.waitForSelector('.lock-screen[open] .passkey-button');
await shoot(page, 'locked');
await page.click('.lock-screen .passkey-button');
await page.waitForSelector('.lock-screen', { state: 'detached' });
ok('it opens the lock screen', await page.evaluate(async () =>
  (await fetch('/api/assets?limit=1')).ok));

// -- signing in ----------------------------------------------------------------
const signOut = (p) => p.evaluate(() => fetch('/api/auth/logout', {
  method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' }));
await signOut(page);
await page.reload({ waitUntil: 'load' });
await page.waitForSelector('#gate .passkey-button');
await shoot(page, 'picker');

await session.send('WebAuthn.setUserVerified', { authenticatorId, isUserVerified: false });
await page.click('#gate .passkey-button');
await page.waitForSelector('#gate .gate-error:not([hidden])');
ok('an unknown finger is told what to do instead',
   (await page.textContent('#gate .gate-error:not([hidden])')).includes('use your password or PIN'));
await session.send('WebAuthn.setUserVerified', { authenticatorId, isUserVerified: true });

await page.click('#gate .passkey-button');
await page.waitForSelector('#gate', { state: 'hidden' });
ok('and the right one signs in', await page.evaluate(async (name) =>
  (await (await fetch('/api/me')).json()).username === name, ADMIN_USER));

// -- the console, with the same key ----------------------------------------------
const { credentials } = await session.send('WebAuthn.getCredentials', { authenticatorId });
const console_ = await open(named(ADMIN));
await console_.session.send('WebAuthn.addCredential', {
  authenticatorId: console_.authenticatorId, credential: credentials[0] });
await console_.page.waitForSelector('#gate .passkey-button');
await shoot(console_.page, 'console');
await console_.page.click('#gate .passkey-button');
await console_.page.waitForSelector('#gate', { state: 'hidden' });
ok('the console opens with it too', await console_.page.evaluate(async () =>
  (await fetch('/api/people')).ok));

// -- taking it away -------------------------------------------------------------
await openProfile(page);
await page.click('.passkey-row .btn');
await page.waitForFunction(() => !document.querySelector('.passkey-row'));
await signOut(page);
await page.reload({ waitUntil: 'load' });
await page.waitForSelector('#gate .gate-card');
ok('removed, it is not offered', !(await page.$('#gate .passkey-button')));

// -- at a bare address --------------------------------------------------------------
const bare = await open(HOME);
await bare.page.waitForSelector('#gate .gate-card');
await signInWithPassword(bare.page);
await openProfile(bare.page);
await bare.page.waitForSelector('.passkeys:not([hidden]) .hint');
ok('a bare address says why instead of offering a button that fails',
   !(await bare.page.$('.passkeys > .btn')));

ok('no page errors', errors.length === 0, errors.join(' | '));
await done(browser);
