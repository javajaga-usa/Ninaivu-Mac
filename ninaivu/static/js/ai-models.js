/**
 * The AI models tab — every AI feature, whether it is ready here, and one
 * press for its model and the software that runs it. The models and that
 * software one by one are folded below.
 *
 * Self-contained like the other panels: the console hands it a toast function
 * and it owns everything under `[data-panel="ai-models"]`. It polls only while
 * it is on screen and a download is running.
 */

import { reportUnauthorized } from './api.js';
import { ComponentsPanel } from './components.js';
import * as i18n from './i18n.js';

const $ = (sel) => document.querySelector(sel);

const el = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
};

async function json(url, options = {}) {
  const response = await fetch(url, { headers: { Accept: 'application/json' }, ...options });
  const text = await response.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = null; }
  if (!response.ok) {
    if (response.status === 401) reportUnauthorized(url);
    throw new Error(i18n.fromServer(data, response.statusText));
  }
  return data;
}

const size = (bytes) => (bytes >= 1e9
  ? `${(bytes / 1e9).toLocaleString(undefined, { maximumFractionDigits: 1 })} GB`
  : `${Math.max(1, Math.round(bytes / 1e6)).toLocaleString()} MB`);

export class AIModelsPanel {
  constructor({ toast }) {
    this.toast = toast || (() => {});
    this.timer = null;
    this.visible = false;
    this.wasDownloading = new Set();
    this.data = null;
    this.software = new ComponentsPanel({ toast, forModels: true });
    this.wasWorking = new Set();
    i18n.onChange(() => {
      if (this.visible && this.data) { clearTimeout(this.timer); this.render(this.data); }
    });
  }

  async show() {
    this.visible = true;
    const each = $('#am-each');
    if (each && !each.dataset.wired) {
      each.dataset.wired = '1';
      each.addEventListener('toggle', () => (each.open && this.visible
        ? this.software.show() : this.software.hide()));
    }
    if (each?.open) this.software.show();
    await this.refresh();
  }

  hide() {
    this.visible = false;
    this.software.hide();
    clearTimeout(this.timer);
    this.timer = null;
  }

  async refresh() {
    clearTimeout(this.timer);
    try {
      this.render(await json('/api/admin/ai-models'));
    } catch (error) {
      this.toast(i18n.t('Could not load the AI models: {reason}', { reason: error.message }), true);
    }
  }

  // One call for all three things somebody can ask for: a model they have
  // not got, a newer version of one they have, and the same one again when
  // the file on disk is the right size and the wrong bytes.
  async download(model, { force = false } = {}) {
    const much = size(model.bytes);
    const asking = force
      ? `${i18n.t('Download {name} again ({size})?', { name: i18n.t(model.label), size: much })}\n\n${i18n.t('The files on disk will be replaced.')}`
      : model.update_available
        ? i18n.t('Update {name} to version {version} ({size}) from {source}?', {
          name: i18n.t(model.label), version: model.version, size: much, source: model.source })
        : `${i18n.t('Download {name} ({size}) from {source}?', { name: i18n.t(model.label), size: much, source: model.source })}`
          + `\n\n${i18n.t('Licence: {licence}', { licence: model.licence })}`;
    if (!window.confirm(asking)) return;
    try {
      this.render(await json(`/api/admin/ai-models/${encodeURIComponent(model.id)}/download`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ force }),
      }));
      this.toast(i18n.t('Downloading {name}…', { name: i18n.t(model.label) }));
    } catch (error) {
      this.toast(error.message, true);
    }
  }

  // Everything the features that are on need, models and software, in one go.
  async downloadNeeded() {
    const needed = this.data?.needed;
    const extras = needed?.extras || { ids: [], labels: {} };
    if (!needed?.ids.length && !extras.ids.length) return;
    const names = [
      ...needed.ids.map((id) => i18n.t(this.data.models.find((m) => m.id === id)?.label || id)),
      ...extras.ids.map((id) => i18n.t(extras.labels[id] || id)),
    ].map((name) => `• ${name}`).join('\n');
    const asking = i18n.t('Download everything needed, about {size} in all?', {
      size: size(needed.total_bytes) });
    if (!window.confirm(`${asking}\n\n${names}`)) return;
    await this.post('/api/admin/ai-models/download-needed',
      i18n.t('Downloading everything needed…'));
  }

  // One feature: its model and what runs it.
  async get(feature) {
    const asking = i18n.t('Get {name}, about {size}?', {
      name: i18n.t(feature.label), size: size(feature.bytes) });
    const from = feature.owed_models.map((id) => this.data.models.find((m) => m.id === id))
      .filter(Boolean)
      .map((m) => `• ${i18n.t(m.label)} — ${i18n.t('Licence: {licence}', { licence: m.licence })}`);
    const software = feature.software.map((s) => `• ${i18n.t(s.label)}`);
    if (!window.confirm(`${asking}\n\n${[...from, ...software].join('\n')}`)) return;
    await this.post(`/api/admin/ai-models/features/${encodeURIComponent(feature.id)}/get`,
      i18n.t('Getting {name}…', { name: i18n.t(feature.label) }));
  }

  async post(url, said) {
    try {
      this.render(await json(url, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: '{}',
      }));
      this.toast(said);
    } catch (error) {
      this.toast(error.message, true);
    }
  }

  // Deleting a model leaves everything else as it was: the feature it served
  // says it is not installed until it is downloaded again.
  async remove(model, { waiting = false } = {}) {
    const asking = `${i18n.t('Delete {name} from this computer ({size})?', {
      name: i18n.t(model.label), size: size(model.on_disk_bytes || model.bytes) })}\n\n${
      model.essential
        ? i18n.t('The gallery keeps working; this one feature stops until the model is downloaded again.')
        : i18n.t('Everything else keeps working; this feature stops until the model is downloaded again.')}`;
    // Taking a model out of the queue deletes nothing worth asking about.
    if (!waiting && !window.confirm(asking)) return;
    try {
      this.render(await json(`/api/admin/ai-models/${encodeURIComponent(model.id)}`, {
        method: 'DELETE',
        headers: { 'Content-Type': 'application/json' },
      }));
      this.toast(waiting
        ? i18n.t('{name} will not be downloaded.', { name: i18n.t(model.label) })
        : i18n.t('{name} was deleted.', { name: i18n.t(model.label) }));
    } catch (error) {
      this.toast(error.message, true);
      this.refresh();
    }
  }

  renderNeeded(data) {
    const box = $('#am-needed');
    if (!box) return;
    const needed = data.needed || { ids: [], extras: { ids: [] }, total_bytes: 0 };
    const owed = needed.ids.length + needed.extras.ids.length;
    const working = data.features.some((f) => f.state === 'working');
    box.hidden = !owed && !working;
    const button = $('#am-needed-go');
    button.hidden = !owed;
    button.onclick = () => this.downloadNeeded();
    $('#am-needed-hint').textContent = owed
      ? i18n.t('About {size} in all: every missing model, and the software that runs it.', {
        size: size(needed.total_bytes) })
      : i18n.t('Downloading. This page can be closed; it carries on.');
  }

  renderFeatures(data) {
    const list = $('#am-features');
    if (!list) return;
    list.replaceChildren();
    const words = {
      built_in: i18n.t('Ready, built into macOS'),
      ready: i18n.t('Ready'),
      restart: i18n.t('Ready after a restart'),
      cannot: i18n.t('Not on this computer'),
    };
    for (const feature of data.features) {
      const name = i18n.t(feature.label);
      if (this.wasWorking.has(feature.id) && feature.state !== 'working') {
        this.wasWorking.delete(feature.id);
        if (feature.state === 'ready') this.toast(i18n.t('{name} is ready.', { name }));
        if (feature.state === 'failed') {
          this.toast(i18n.t('{name} could not be downloaded: {reason}', { name, reason: i18n.t(feature.error) }), true);
        }
      }
      if (feature.state === 'working') this.wasWorking.add(feature.id);
      const row = el('div', 'am-model');
      row.dataset.feature = feature.id;
      row.dataset.state = feature.state;
      const what = el('div', 'what');
      what.append(el('strong', null, name), el('div', 'hint subtle', i18n.t(feature.what)));
      const side = el('div', 'am-status');
      const ready = ['built_in', 'ready', 'restart'].includes(feature.state);
      if (ready) side.classList.add('good');
      if (words[feature.state]) {
        side.append(el('div', null, words[feature.state]));
        if (ready && !feature.on) side.append(el('div', 'hint', i18n.t('Turned off in the settings')));
      } else if (feature.state === 'working') {
        const bar = el('progress');
        bar.setAttribute('aria-label', name);
        if (feature.total_bytes) {
          bar.max = feature.total_bytes;
          bar.value = feature.done_bytes;
        }
        side.append(bar, el('div', null, feature.total_bytes
          ? i18n.t('{done} of {total}', { done: size(feature.done_bytes), total: size(feature.total_bytes) })
          : i18n.t('Installing its software…')));
      } else {
        const button = el('button', 'btn small', i18n.t('Get · {size}', { size: size(feature.bytes) }));
        button.setAttribute('aria-label', i18n.t('Get {name}, {size}', { name, size: size(feature.bytes) }));
        button.onclick = () => this.get(feature);
        side.append(button);
      }
      row.append(what, side);
      if (feature.state === 'cannot') row.append(el('div', 'meta', i18n.t(feature.cannot)));
      if (feature.state === 'failed') {
        row.append(el('div', 'meta bad', i18n.t('The last download failed: {reason}', { reason: i18n.t(feature.error) })));
      }
      list.append(row);
    }
    const count = data.features.filter((f) => ['built_in', 'ready', 'restart'].includes(f.state)).length;
    $('#am-summary').textContent = i18n.t('{ready} of {total} ready', {
      ready: count, total: data.features.length });
  }

  render(data) {
    this.data = data;
    const list = $('#am-models');
    list.replaceChildren();
    let downloading = false;
    for (const model of data.models) {
      const state = model.download || {};
      const busy = state.status === 'downloading';
      downloading ||= busy;
      if (this.wasDownloading.has(model.id) && !busy) {
        this.wasDownloading.delete(model.id);
        if (state.status === 'installed') this.toast(i18n.t('{name} is installed.', { name: i18n.t(model.label) }));
        if (state.status === 'failed') this.toast(i18n.t('{name} could not be downloaded: {reason}', { name: i18n.t(model.label), reason: state.error }), true);
      }
      if (busy) this.wasDownloading.add(model.id);

      const row = el('div', 'am-model');
      row.dataset.modelId = model.id;           // so a switch above can point here
      const what = el('div', 'what');
      const name = el('strong', null, i18n.t(model.label));
      if (model.essential) {
        // What the gallery's own features need — faces, straightening — as
        // opposed to the Playground's editing models. A household that never
        // opens the editor still wants these.
        name.append(el('span', 'am-essential', i18n.t('Needed by the gallery')));
      }
      what.append(name, el('div', 'hint subtle', i18n.t(model.used_for)));
      const side = el('div', 'am-status');
      const queued = state.status === 'queued';
      const deleteButton = () => {
        const button = el('button', 'btn small ghost danger', i18n.t('Delete'));
        button.onclick = () => this.remove(model);
        return button;
      };
      if (model.update_available && !busy) {
        const actions = el('div', 'am-actions');
        const button = el('button', 'btn small primary',
          i18n.t('Update to version {version}', { version: model.version }));
        button.onclick = () => this.download(model);
        actions.append(button, deleteButton());
        side.append(actions);
      } else if (model.installed && !busy) {
        side.classList.add('good');
        side.append(el('div', null, i18n.t('Installed')));
        // Quiet, because it is rarely the answer — but it is the only way out
        // of a model whose file is the right length and the wrong bytes.
        const actions = el('div', 'am-actions');
        const again = el('button', 'btn small ghost', i18n.t('Download again'));
        again.onclick = () => this.download(model, { force: true });
        actions.append(again, deleteButton());
        side.append(actions);
      } else if (queued) {
        side.append(el('div', null, i18n.t('Waiting to download')));
        const cancel = el('button', 'btn small ghost', i18n.t('Cancel'));
        cancel.onclick = () => this.remove(model, { waiting: true });
        side.append(cancel);
      } else if (busy) {
        const bar = el('progress');
        bar.max = state.total_bytes || model.bytes;
        bar.value = state.done_bytes || 0;
        side.append(bar, el('div', null, i18n.t('{done} of {total}', { done: size(state.done_bytes || 0), total: size(bar.max) })));
      } else {
        const actions = el('div', 'am-actions');
        const button = el('button', 'btn small', i18n.t('Download · {size}', { size: size(model.bytes) }));
        button.onclick = () => this.download(model);
        actions.append(button);
        // Part of it on disk (a download stopped half way): that can go too.
        if (model.on_disk_bytes > 0) actions.append(deleteButton());
        side.append(actions);
      }
      row.append(what, side);
      const meta = i18n.t('Licence: {licence}. Source: {source}. Runs on: {runs_on}.', {
        licence: model.licence, source: model.source, runs_on: i18n.t(model.runs_on) });
      row.append(el('div', 'meta', model.installed && model.installed_version
        ? `${meta} ${i18n.t('Version {version} installed.', { version: model.installed_version })}` : meta));
      if (state.status === 'failed' && !model.installed) {
        row.append(el('div', 'meta bad', i18n.t('The last download failed: {reason}', { reason: state.error })));
      }
      if (model.missing_packages.length) {
        row.append(el('div', 'meta bad', i18n.t('The software it runs on is not installed yet.')));
      }
      list.append(row);
    }
    $('#am-folder').textContent = i18n.t('Models are kept in {folder}.', { folder: data.folder });
    $('#am-restart').hidden = !data.restart_for_search;
    this.renderFeatures(data);
    this.renderNeeded(data);
    const working = downloading || (data.queued || []).length
      || data.features.some((feature) => feature.state === 'working');
    if (working && this.visible) this.timer = setTimeout(() => this.refresh(), 1500);
  }
}
