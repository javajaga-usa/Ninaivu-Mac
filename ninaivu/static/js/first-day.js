/* The first day: what a new library needs, step by step, right after the
   administrator is made. Opens once (Config.first_day_done) and never again.

   This edition is for one computer: a Mac Studio keeps everything — the
   library, the backups and the photographs. There is no second computer to
   pair with, so the walk-through has the one library's own steps.

   Nothing here is new machinery. Each step calls the route the page behind it
   calls — the folder picker, People, the AI switches, the Server page's
   addresses — so finishing the walk-through leaves the console exactly as if
   the person had visited those pages themselves. Every step can be skipped. */

import * as i18n from './i18n.js';

const $ = (sel) => document.querySelector(sel);

function el(tag, cls, text) {
  const node = document.createElement(tag);
  if (cls) node.className = cls;
  if (text != null) node.textContent = text;
  return node;
}

const STEPS = ['start', 'library', 'people', 'ai', 'backup', 'phones'];

const STEP_LABEL = {
  start: () => i18n.t('New or imported'),
  library: () => i18n.t('Library'),
  people: () => i18n.t('Household'),
  ai: () => 'AI',
  backup: () => i18n.t('Backup'),
  phones: () => i18n.t('Phones'),
};

export class FirstDay {
  constructor({ json, toast, pickFolder, openPage, refresh }) {
    this.json = json;
    this.toast = toast;
    this.pickFolder = pickFolder;
    this.openPage = openPage;
    this.refresh = refresh;
    this.state = null;
    this.step = 0;
    this.added = [];                       // people added during this walk-through
    this.wired = false;
    // A new index built here, or one brought from another computer
    // (render_start). Asked before the library folder, because choosing the
    // folder starts the indexing.
    this.beginning = 'new';
    i18n.onChange(() => {
      const box = $('#first-day');
      if (this.state && box && !box.hidden) this.render();
    });
  }

  /* Open if it has not been finished. Called once the console has signed in. */
  async maybeOpen() {
    try {
      this.state = await this.json('/api/admin/first-day');
    } catch { return; }
    if (this.state.done) return;
    // An established library — a folder and a household already — has had
    // its first day. Say so and stay out of the way.
    if (this.state.library.chosen && this.state.people > 0) {
      try { await this.json('/api/admin/first-day', { method: 'POST', body: {} }); } catch { /* next time */ }
      return;
    }
    this.wire();
    this.step = 0;
    $('#first-day').hidden = false;
    this.render();
  }

  steps() {
    return STEPS;
  }

  wire() {
    if (this.wired) return;
    this.wired = true;
    $('#fd-next').onclick = () => this.next();
    $('#fd-back').onclick = () => { if (this.step > 0) { this.step -= 1; this.render(); } };
    $('#fd-skip-all').onclick = () => this.finish(true);
  }

  async reload() {
    try { this.state = await this.json('/api/admin/first-day'); } catch { /* keep what we have */ }
  }

  async next() {
    if (this.steps()[this.step] === 'start' && this.beginning === 'import') {
      this.goImport();
      return;
    }
    if (this.step >= this.steps().length - 1) { await this.finish(false); return; }
    this.step += 1;
    await this.reload();
    this.render();
  }

  async finish(skipped) {
    try { await this.json('/api/admin/first-day', { method: 'POST', body: {} }); } catch { /* it will ask again */ }
    $('#first-day').hidden = true;
    this.toast(skipped ? i18n.t('You can do all of this from the pages on the left, any time.')
      : i18n.t('That is the first day done. The Overview says what needs you next.'));
    this.refresh?.();
  }

  render() {
    const steps = this.steps();
    this.step = Math.min(this.step, steps.length - 1);
    const name = steps[this.step];
    const list = $('#fd-steps');
    list.replaceChildren(...steps.map((step, i) => {
      const li = el('li', null, STEP_LABEL[step]());
      li.dataset.step = step;
      li.classList.toggle('current', i === this.step);
      li.classList.toggle('done', i < this.step);
      return li;
    }));
    $('#fd-back').hidden = this.step === 0;
    $('#fd-next').textContent = this.step === steps.length - 1
      ? i18n.t('Open the console')
      : (name === 'start' && this.beginning === 'import' ? i18n.t('Go to Import') : i18n.t('Next'));
    $('#fd-note').textContent = '';
    const body = $('#fd-body');
    body.replaceChildren();
    this[`render_${name}`](body);
  }

  /* -- 0b. a new index, or the one from another computer --------------- */

  /* Asked before the library folder, because choosing the folder starts
     indexing it. An index brought from another computer has the faces,
     names, albums and thumbnails already; indexing first only to replace it
     is hours of work thrown away, and an import done while that indexing
     runs is the mix-up the import is most likely to meet. */
  render_start(body) {
    $('#fd-title').textContent = i18n.t('Start a new library, or bring one from another computer?');
    body.append(el('p', 'lede',
      i18n.t('Ninaivu keeps an index of your photographs: the faces, names, albums and thumbnails. Choose how this computer gets it.')));
    const choices = [
      ['new', i18n.t('Start a new library'),
        i18n.t('Ninaivu reads your photographs and builds the index on this computer. On a large library that takes hours.')],
      ['import', i18n.t('Bring the index from another computer'),
        i18n.t('Ninaivu already runs on another computer. Its faces, names, albums and thumbnails come across, and nothing is read again.')],
    ];
    const group = el('div', 'fd-choices');
    group.setAttribute('role', 'radiogroup');
    for (const [value, label, hint] of choices) {
      const row = el('label', 'fd-choice');
      const box = el('input'); box.type = 'radio'; box.name = 'fd-beginning'; box.value = value;
      box.checked = this.beginning === value;
      box.onchange = () => { this.beginning = value; this.render(); };
      const words = el('span');
      words.append(el('strong', null, label), el('span', 'hint', hint));
      row.append(box, words);
      group.append(row);
    }
    body.append(group);
    if (this.beginning !== 'import') return;

    const how = el('ol', 'fd-how');
    how.append(el('li', null, i18n.t('On the other computer: Move to another computer → Export the whole index. Copy the file it writes to this computer, or to a drive plugged into it.')));
    const here = el('li');
    here.append(el('span', null, i18n.t('Here: choose where the photographs are on this computer. Nothing is indexed; the index you bring is pointed at them.')));
    here.append(el('div', 'fd-chosen', this.state.library.chosen
      ? this.state.library.root : i18n.t('No folder chosen yet')));
    const pick = el('button', 'btn', this.state.library.chosen
      ? i18n.t('Choose a different folder') : i18n.t('Choose the photographs folder'));
    pick.type = 'button';
    pick.onclick = () => this.pickFolder({
      title: i18n.t('Choose the folder that holds the photographs'),
      cta: i18n.t('Use this folder'),
      pick: async (path) => {
        try {
          // scan: false — the imported index is about to describe it.
          await this.json('/api/library/root', { method: 'POST', body: { path, scan: false } });
          await this.reload();
          this.render();
        } catch (exc) {
          this.toast(exc.message, true);
        }
      },
    });
    here.append(pick);
    how.append(here);
    how.append(el('li', null, i18n.t('Import the file. Ninaivu checks every file in it, restarts and puts it in place. A large library takes a while: leave it, and do not start Ninaivu again meanwhile; it opens by itself.')));
    body.append(how);
    $('#fd-note').textContent = i18n.t('Go to Import opens the page where the export is checked and imported.');
  }

  /* The import itself is the Move to another computer page's: the check
     of every file, the restart and the wait are all there. The first day is
     not marked done, so it is offered again if no import happens. */
  goImport() {
    $('#first-day').hidden = true;
    this.openPage?.('migration');
    setTimeout(() => {
      const block = document.getElementById('ix-block');
      block?.scrollIntoView({ block: 'start' });
      document.getElementById('ix-path')?.focus();
    }, 50);
  }

  /* -- 1. the library folder -------------------------------------------- */

  render_library(body) {
    $('#fd-title').textContent = i18n.t('Where are the photographs?');
    body.append(el('p', 'lede',
      i18n.t('Choose the folder that holds them. Ninaivu only ever reads it; nothing in it is moved, renamed or changed. You can add more folders later on Library settings.')));
    const chosen = el('div', 'fd-chosen', this.state.library.chosen
      ? this.state.library.root : i18n.t('No folder chosen yet'));
    body.append(chosen);
    const row = el('div', 'row');
    const pick = el('button', 'btn primary', this.state.library.chosen
      ? i18n.t('Choose a different folder') : i18n.t('Choose a folder'));
    pick.type = 'button';
    pick.onclick = () => this.pickFolder({
      title: i18n.t('Choose the folder that holds the photographs'),
      cta: i18n.t('Use this folder'),
      pick: async (path) => {
        try {
          await this.json('/api/library/root', { method: 'POST', body: { path } });
          this.toast(i18n.t('Indexing the library…'));
          await this.reload();
          this.render();
        } catch (exc) {
          this.toast(exc.message, true);
        }
      },
    });
    row.append(pick);
    body.append(row);
    if (!this.state.library.chosen) {
      $('#fd-note').textContent = i18n.t('Skipping leaves the library empty until a folder is chosen.');
    }
  }

  /* -- 2. the household ------------------------------------------------- */

  render_people(body) {
    $('#fd-title').textContent = i18n.t('Who is in the household?');
    body.append(el('p', 'lede',
      i18n.t('A family member taps their name and enters a PIN. A guest signs in with a password and sees only what you make public. Add the people you know of now; the rest can come later on People.')));
    const list = el('ul', 'fd-people');
    for (const person of this.added) {
      const li = el('li');
      li.append(el('strong', null, person.name), el('span', 'hint', person.role === 'guest'
        ? i18n.t('guest · password') : i18n.t('family · PIN {pin}', { pin: person.pin })));
      list.append(li);
    }
    if (!this.added.length && this.state.people) {
      list.append(el('li', 'hint', i18n.t('{count} already added.', { count: this.state.people })));
    }
    body.append(list);
    const form = el('form', 'row');
    const name = el('input', 'input'); name.placeholder = i18n.t('Name'); name.required = true; name.maxLength = 60;
    const role = el('select', 'input');
    for (const [v, t] of [['family', i18n.t('Family member')], ['guest', i18n.t('Guest')]]) {
      const o = el('option', null, t); o.value = v; role.append(o);
    }
    const secret = el('input', 'input'); secret.placeholder = i18n.t('PIN (4–8 digits)'); secret.inputMode = 'numeric';
    role.onchange = () => {
      secret.placeholder = role.value === 'guest' ? i18n.t('Password') : i18n.t('PIN (4–8 digits)');
      secret.type = role.value === 'guest' ? 'password' : 'text';
    };
    const add = el('button', 'btn', i18n.t('Add')); add.type = 'submit';
    form.append(name, role, secret, add);
    form.onsubmit = async (event) => {
      event.preventDefault();
      const username = name.value.trim().toLowerCase().replace(/[^a-z0-9]+/g, '') || `person${Date.now() % 10000}`;
      const body = { name: name.value.trim(), username, role: role.value };
      if (role.value === 'guest') body.password = secret.value; else body.pin = secret.value;
      add.disabled = true;
      try {
        await this.json('/api/people', { method: 'POST', body });
        this.added.push({ name: body.name, role: role.value, pin: body.pin });
        name.value = ''; secret.value = '';
        this.render();
      } catch (exc) {
        this.toast(exc.message, true);
      } finally {
        add.disabled = false;
      }
    };
    body.append(form);
    body.append(el('p', 'hint',
      i18n.t('A family member without a PIN can be opened from any phone or computer on your home network. Give a PIN to anyone whose photographs should stay theirs.')));
  }

  /* -- 3. what the scan does with AI ----------------------------------- */

  render_ai(body) {
    $('#fd-title').textContent = i18n.t('What should Ninaivu work out by itself?');
    body.append(el('p', 'lede',
      i18n.t('Everything here runs on this computer; no photograph leaves it. Each pass takes time on a large library and can be turned off part-way. You can change your mind on AI models.')));
    const switches = [
      ['faces_enabled', i18n.t('Find the people in photographs'), this.state.faces_model
        ? i18n.t('needs a 37 MB model — installed')
        : i18n.t('needs a 37 MB model, downloaded when you turn this on')],
      ['place_names', i18n.t('Name the places photographs were taken'), i18n.t('an 11 MB list of places, downloaded once')],
      ['ocr_enabled', i18n.t('Read the words in photographs'), i18n.t('needs the text reader from Extras; slow on a processor')],
    ];
    for (const [key, label, hint] of switches) {
      const row = el('label', 'toggle');
      const box = el('input'); box.type = 'checkbox'; box.checked = !!this.state.ai[key];
      box.onchange = async () => {
        try {
          await this.json('/api/admin/settings', { method: 'POST', body: { [key]: box.checked } });
          if (key === 'faces_enabled' && box.checked && !this.state.faces_model) {
            await this.json('/api/admin/ai-models/faces/download', { method: 'POST', body: {} });
            this.toast(i18n.t('Downloading the faces model in the background.'));
          }
        } catch (exc) {
          box.checked = !box.checked;
          this.toast(exc.message, true);
        }
      };
      row.append(box, el('span', null, label));
      body.append(row, el('p', 'hint', hint));
    }

    // The image model is not here at the first start: it is a large download,
    // so it is offered here, sized, and fetched only on a press.
    const image = this.state.image_model || {};
    const box = el('div', 'fd-image-model');
    box.append(el('strong', null, i18n.t('Search by description')),
      el('p', 'hint', image.present
        ? i18n.t('Installed. Photographs are tagged and can be found by what is in them.')
        : image.model
        ? i18n.t('Find “the beach at sunset” without anybody tagging it, and get tags and descriptions. The model is a 1.5 GB download.')
        : i18n.t('Find “the beach at sunset” without anybody tagging it, and get tags and descriptions. About 2 GB, then the model itself at the next start. Worth it on a computer with 8 GB of memory or a graphics card; smaller ones keep the light search.')));
    if (!image.present) {
      const add = el('button', 'btn', image.installing ? i18n.t('Installing…') : i18n.t('Add search by description'));
      add.type = 'button';
      add.disabled = !!image.installing;
      add.onclick = async () => {
        add.disabled = true;
        try {
          await this.json(image.model ? `/api/admin/ai-models/${image.model}/download`
            : '/api/admin/components/image-model/install', { method: 'POST', body: {} });
          add.textContent = i18n.t('Installing…');
          this.toast(image.model
            ? i18n.t('Downloading in the background. Restart Ninaivu when the AI models page says it is done.')
            : i18n.t('Installing in the background. Restart Ninaivu when Home & extensions → Extras says it is done.'));
        } catch (exc) {
          add.disabled = false;
          this.toast(exc.message, true);
        }
      };
      box.append(add);
    }
    body.append(box);
  }

  /* -- 4. backup -------------------------------------------------------- */

  render_backup(body) {
    $('#fd-title').textContent = i18n.t('A copy outside the house');
    body.append(el('p', 'lede',
      i18n.t('A fire, a theft or a failing disk would take every photograph. Cloud backup keeps an encrypted copy on Google Drive and checks once a week that it restores. It needs a Google account, which takes a few minutes on the Cloud backup page — the Overview will remind you until it is done.')));
    body.append(el('p', 'hint', this.state.backup.enabled
      ? i18n.t('Cloud backup is on.') : i18n.t('Nothing is backed up yet.')));
    const row = el('div', 'row');
    const go = el('button', 'btn', i18n.t('Set up Cloud backup now')); go.type = 'button';
    go.onclick = () => { this.finish(true); this.openPage('cloud'); };
    row.append(go);
    body.append(row);
  }

  /* -- 5. phones -------------------------------------------------------- */

  async render_phones(body) {
    $('#fd-title').textContent = i18n.t('On the household’s phones');
    body.append(el('p', 'lede',
      i18n.t('Open this address on a phone on the home Wi-Fi, then add it to the home screen: it opens like an app, and photographs the phone takes can back themselves up here.')));
    const box = el('div', 'fd-addresses');
    box.append(el('p', 'hint', i18n.t('Reading the addresses…')));
    body.append(box);
    try {
      const state = await this.json('/api/admin/server');
      // A phone cannot use this computer's own "localhost"; only an address
      // on the home network counts here.
      const urls = (state.endpoints?.family_urls || []).filter((u) => !/\/\/(localhost|127\.0\.0\.1|\[::1\])[:/]/.test(u));
      box.replaceChildren();
      if (!urls.length) {
        box.append(el('p', 'hint', i18n.t('Ninaivu is on this computer only. Turn on Network access on the Server page (and restart) to reach it from a phone.')));
      }
      for (const href of urls) {
        const a = el('a', null, href); a.href = href; a.target = '_blank'; a.rel = 'noopener';
        box.append(a);
      }
    } catch {
      box.replaceChildren(el('p', 'hint', i18n.t('The addresses are on the Server page.')));
    }
  }
}
