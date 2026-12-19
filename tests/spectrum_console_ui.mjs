/**
 * The Spectrum edition's console, at the widths it is used at.
 *
 * spectrum.css is loaded last, so its rules win. One meant for the narrow
 * window's bar made the sidebar sticky at every width: from 1100 px up the
 * sidebar went back into the page's flow and pushed every panel below the
 * length of the navigation, so the console opened on an empty screen, in
 * light and dark alike. This opens the console wide and narrow, in both
 * looks, and checks the page is where a person would look for it.
 *
 *   node tests/spectrum_console_ui.mjs   (wants the console up)
 */
import { launch, ok, done, signInAtConsole } from './harness.mjs';

const b = await launch();
const errs = [];

for (const scheme of ['light', 'dark']) {
  const wide = await b.newContext({ viewport: { width: 1440, height: 900 }, colorScheme: scheme,
                                    serviceWorkers: 'block' });
  const page = await wide.newPage();
  page.on('pageerror', (e) => errs.push(e.message));
  await signInAtConsole(page);
  await page.waitForSelector('.panel.active', { timeout: 20000 });
  const at = await page.evaluate(() => {
    const box = (s) => document.querySelector(s)?.getBoundingClientRect();
    return {
      bar: getComputedStyle(document.querySelector('.admin-bar')).position,
      main: box('main')?.top,
      panel: box('.panel.active')?.top,
      sideRight: box('.admin-bar')?.right,
      panelLeft: box('.panel.active')?.left,
      primary: getComputedStyle(document.querySelector('.btn.primary:not(.danger)') || document.body).boxShadow,
    };
  });
  ok(`${scheme}, wide: the sidebar is fixed at the side`, at.bar === 'fixed', at.bar);
  ok(`${scheme}, wide: the page starts at the top, beside the sidebar`,
    at.main < 50 && at.panel < 400 && at.panelLeft >= at.sideRight, JSON.stringify(at));
  // A thin inset highlight is the finish; a glow or a drop shadow outside the button is not.
  const outside = at.primary === 'none' ? [] : at.primary.split(/,(?![^(]*\))/).filter((s) => !s.includes('inset'));
  ok(`${scheme}, wide: the main buttons sit flat`, outside.length === 0, at.primary);
  await wide.close();

  const narrow = await b.newContext({ viewport: { width: 900, height: 800 }, colorScheme: scheme,
                                      serviceWorkers: 'block' });
  const small = await narrow.newPage();
  small.on('pageerror', (e) => errs.push(e.message));
  await signInAtConsole(small);
  await small.waitForSelector('.panel.active', { timeout: 20000 });
  await small.evaluate(() => window.scrollTo(0, 600));
  const bar = await small.evaluate(() => ({
    position: getComputedStyle(document.querySelector('.admin-bar')).position,
    top: document.querySelector('.admin-bar').getBoundingClientRect().top,
  }));
  ok(`${scheme}, narrow: the bar across the top stays in view as the page scrolls`,
    bar.position === 'sticky' && Math.abs(bar.top) < 2, JSON.stringify(bar));
  await narrow.close();
}

ok('no page errors', errs.length === 0, errs.join(' | '));
await done(b);
