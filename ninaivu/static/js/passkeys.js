/**
 * Signing in with Touch ID, Face ID or the device's own screen lock.
 *
 * The browser asks the device; the device recognises its owner and signs the
 * server's question. Nothing about the finger or the face reaches this page.
 * The password or PIN always works too. See ninaivu/server/passkeys.py.
 *
 *   passkeyButton     the button on the sign-in card and the lock screen
 *   passkeySection    "this device" on the profile sheet
 */

import { reportUnauthorized } from './api.js';
import * as i18n from './i18n.js';

const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};

/* The browser's own fetch, as lock.js uses: signing in and unlocking are
   asked while the page behind them is covered. */
async function call(url, { method = 'GET', body } = {}) {
  const response = await fetch(url, {
    method,
    headers: { Accept: 'application/json', 'X-Requested-With': 'fetch',
      ...(body === undefined ? {} : { 'Content-Type': 'application/json' }) },
    body: body === undefined ? undefined : JSON.stringify(body),
    credentials: 'same-origin',
  });
  let data = null;
  try { data = await response.json(); } catch { /* not JSON */ }
  if (!response.ok) {
    if (response.status === 401) reportUnauthorized(url);
    throw Object.assign(new Error(i18n.fromServer(data, response.statusText)), { status: response.status });
  }
  return data;
}

const toBytes = (text) => Uint8Array.from(
  atob(text.replace(/-/g, '+').replace(/_/g, '/')), (c) => c.charCodeAt(0));
const toText = (buffer) => {
  let raw = '';
  for (const byte of new Uint8Array(buffer)) raw += String.fromCharCode(byte);
  return btoa(raw).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
};
const withBytes = (list) => (list || []).map((c) => ({ ...c, id: toBytes(c.id) }));

/** Can this page use a passkey at all? Not over plain HTTP, and not in the
 *  Mac viewer app, whose window shows Ninaivu under an address of its own. */
export function supported() {
  return window.isSecureContext && typeof window.PublicKeyCredential === 'function'
    && Boolean(navigator.credentials?.get)
    && !navigator.userAgent.includes('NinaivuViewer');
}

/** What this device calls it. */
export function sensorName() {
  const agent = navigator.userAgent;
  if (/iPhone|iPod/.test(agent)) return i18n.t('Face ID or Touch ID');
  // An iPad asks for desktop pages, and calls itself a Mac.
  if (/iPad/.test(agent) || (/Macintosh/.test(agent) && navigator.maxTouchPoints > 1)) {
    return i18n.t('Face ID or Touch ID');
  }
  if (/Macintosh/.test(agent)) return i18n.t('Touch ID');
  return i18n.t('this device’s screen lock');
}

/** Ask the device to answer, and send its answer to *path*. */
async function answer(path, unlock) {
  const asked = await call('/api/auth/passkey/options', { method: 'POST', body: unlock ? { unlock: true } : {} });
  const credential = await navigator.credentials.get({
    publicKey: { ...asked, challenge: toBytes(asked.challenge),
      allowCredentials: withBytes(asked.allowCredentials) },
  });
  const { response } = credential;
  return call(path, { method: 'POST', body: {
    id: toText(credential.rawId),
    clientDataJSON: toText(response.clientDataJSON),
    authenticatorData: toText(response.authenticatorData),
    signature: toText(response.signature),
    userHandle: response.userHandle ? toText(response.userHandle) : '',
  } });
}

export const signIn = () => answer('/api/auth/passkey/login', false);
export const unlock = () => answer('/api/auth/passkey/unlock', true);

/** The device's refusals say "NotAllowedError"; people are told what to do. */
function words(exc) {
  if (exc?.name === 'NotAllowedError' || exc?.name === 'AbortError') {
    return i18n.t('Nothing was recognised. Try again, or use your password or PIN.');
  }
  if (exc?.name === 'InvalidStateError') return i18n.t('This device is set up already.');
  if (exc?.name === 'SecurityError') {
    return i18n.t('This browser does not allow it at this address.');
  }
  return exc?.message || i18n.t('Cannot reach Ninaivu right now.');
}

/**
 * The button. *run* is signIn or unlock, *done* gets its answer, and *say*
 * shows a line in the card's own error place ('' clears it).
 */
export function passkeyButton(run, done, say) {
  const button = el('button', 'btn passkey-button',
    i18n.t('Use {sensor}', { sensor: sensorName() }));
  button.type = 'button';
  button.onclick = async () => {
    button.disabled = true;
    say('');
    try {
      done(await run());
    } catch (exc) {
      say(words(exc));
    } finally {
      button.disabled = false;
    }
  };
  return button;
}

/** Tell the lock screen (lock.js) whether to offer the button. */
function announce(data) {
  document.dispatchEvent(new CustomEvent('ninaivu:passkeys', {
    detail: data.passkeys.some((p) => p.address === data.here),
  }));
}

async function add(secret) {
  const asked = await call('/api/me/passkeys/options', { method: 'POST', body: { secret } });
  const credential = await navigator.credentials.create({
    publicKey: { ...asked, challenge: toBytes(asked.challenge),
      user: { ...asked.user, id: toBytes(asked.user.id) },
      excludeCredentials: withBytes(asked.excludeCredentials) },
  });
  const { response } = credential;
  return call('/api/me/passkeys', { method: 'POST', body: {
    id: toText(credential.rawId),
    handle: asked.user.id,
    clientDataJSON: toText(response.clientDataJSON),
    authenticatorData: toText(response.getAuthenticatorData()),
    publicKey: toText(response.getPublicKey()),
    algorithm: response.getPublicKeyAlgorithm(),
  } });
}

/**
 * "Touch ID and Face ID" on the profile sheet: add this device, and the list
 * of those already added. *askSecret* is the app's own password dialog.
 */
export function passkeySection({ toast, askSecret }) {
  const section = el('div', 'sheet-section passkeys');
  section.hidden = true;

  const draw = (data) => {
    section.innerHTML = '';
    // A profile that opens with a tap has nothing to unlock.
    section.hidden = data.asks === 'none' && !data.passkeys.length;
    section.appendChild(el('h3', null, i18n.t('Touch ID and Face ID')));

    if (!supported() || !data.name_ok) {
      section.appendChild(el('p', 'hint', data.address && data.address !== window.location.origin
        ? i18n.t('To sign in with Touch ID or Face ID, open Ninaivu at {address} and come back here.',
          { address: data.address })
        : i18n.t('This works only over HTTPS, at Ninaivu’s name, in a browser that has it. An administrator can turn HTTPS on from the console’s Server page.')));
    } else if (data.asks !== 'none') {
      section.appendChild(el('p', 'hint', i18n.t(
        'Sign in and unlock with {sensor} on this device. Your password or PIN keeps working.',
        { sensor: sensorName() })));
      const button = el('button', 'btn', i18n.t('Set up {sensor}', { sensor: sensorName() }));
      button.type = 'button';
      button.onclick = async () => {
        const pin = data.asks === 'pin';
        const secret = await askSecret({
          title: i18n.t('Is it you?'),
          hint: pin ? i18n.t('Enter your PIN to add this device.')
            : i18n.t('Enter your password to add this device.'),
          confirm: i18n.t('Continue'),
          pin,
        });
        if (!secret) return;
        button.disabled = true;
        try {
          const fresh = await add(secret);
          announce(fresh);
          draw(fresh);
          toast(i18n.t('Done. Next time, sign in with {sensor}.', { sensor: sensorName() }));
        } catch (exc) {
          toast(words(exc), true);
          button.disabled = false;
        }
      };
      section.appendChild(button);
    }

    for (const passkey of data.passkeys) {
      const row = el('div', 'passkey-row');
      const about = el('div');
      about.appendChild(el('strong', null, passkey.name));
      const day = (seconds) => new Date(seconds * 1000)
        .toLocaleDateString(i18n.locale(), { dateStyle: 'medium' });
      about.appendChild(el('div', 'hint', passkey.used_at
        ? i18n.t('{address}, last used {date}', { address: passkey.address, date: day(passkey.used_at) })
        : i18n.t('{address}, added {date}', { address: passkey.address, date: day(passkey.created_at) })));
      const remove = el('button', 'btn small ghost', i18n.t('Remove'));
      remove.type = 'button';
      remove.setAttribute('aria-label', i18n.t('Remove {name}', { name: passkey.name }));
      remove.onclick = async () => {
        remove.disabled = true;
        try {
          const fresh = await call(`/api/me/passkeys/${passkey.id}`, { method: 'DELETE' });
          announce(fresh);
          draw(fresh);
          toast(i18n.t('Removed. That device now asks for your password or PIN.'));
        } catch (exc) {
          toast(words(exc), true);
          remove.disabled = false;
        }
      };
      row.append(about, remove);
      section.appendChild(row);
    }
  };

  call('/api/me/passkeys').then(draw).catch(() => { /* an older server: nothing to offer */ });
  return section;
}
