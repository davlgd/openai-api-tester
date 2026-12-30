import { DEFAULT_BODIES, DEFAULT_CONFIG } from "./config.js";

const ID_PLACEHOLDER = '{response_id}';

// A selection is only usable once its template has landed. Every click bumps
// selectionSeq, so a template response that arrives after a newer selection is
// discarded instead of overwriting the form.
let selectionSeq = 0;
let pendingLoad = null;
let templateReady = false;
let sending = false;

const localSession = document.body?.dataset.session === 'local';
let captureReady = false;
const DRAFT_PREFIX = 'oat:v1:draft:';
const CONFIG_FIELDS = ['host', 'port', 'base_path', 'tls'];
const byId = id => document.getElementById(id);
let loadedBase = null;
// Keep edits while switching operations. A destination change ends this scope.
const tabDrafts = new Map();
let storedDraft = null;
// A failed storage operation can leave old text behind. Keep the consent
// decision separate from the presence of that text for this tab's lifetime.
const draftChoices = new Map();
let freshConsentRequired = false;

function buildBaseUrl() {
  const host = byId('host').value.trim();
  const port = byId('port').value.trim();
  const path = byId('base_path').value.trim().replace(/\/+$/, '');
  const scheme = byId('tls').checked ? 'https' : 'http';
  // Reject userinfo, queries and ambiguous paths before constructing a storage key.
  if (!/^(?:[a-z0-9._-]+|\[[0-9a-f:.]+\])$/i.test(host)) return '';
  if (port && (!/^\d{1,5}$/.test(port) || Number(port) < 1)) return '';
  if (!/^(\/[a-zA-Z0-9._~-]+)*$/.test(path) || path.split('/').some(s => s === '.' || s === '..')) return '';
  try {
    const base = new URL(scheme + '://' + host + (port ? ':' + port : '') + path);
    return base.origin + path;
  } catch {
    return '';
  }
}

function draftKey() {
  const base = buildBaseUrl();
  if (!base || base !== loadedBase || !Object.hasOwn(DEFAULT_BODIES, currentEndpoint())) return null;
  return DRAFT_PREFIX + JSON.stringify([base, currentMethod(), currentEndpoint()]);
}

function activeButton() {
  return document.querySelector('.endpoint-btn.active');
}

function currentEndpoint() {
  return activeButton()?.getAttribute('data-endpoint') || '/v1/chat/completions';
}

function currentMethod() {
  return activeButton()?.getAttribute('data-method') || 'POST';
}

function needsResponseId(endpoint) {
  return Boolean(endpoint) && endpoint.includes(ID_PLACEHOLDER);
}

function responseIdValue() {
  const idInput = document.getElementById('response_id');
  return idInput ? idInput.value.trim() : '';
}

function validResponseId(id) {
  return Boolean(id) && id !== '.' && id !== '..';
}

function canSend() {
  if (!templateReady || sending || !loadedBase || loadedBase !== buildBaseUrl()) return false;
  if (needsResponseId(currentEndpoint()) && !validResponseId(responseIdValue())) return false;
  return true;
}

function eligible() {
  return currentMethod() === 'POST' && currentEndpoint() === '/v1/responses';
}

function refreshSendState() {
  if (localSession) {
    byId('start_capture').disabled = !captureReady || !eligible() || !canSend();
    byId('demo_capture').disabled = !captureReady || sending;
    byId('clear_session').disabled = sending;
  }
  const sendBtn = document.getElementById('send_btn');
  if (sendBtn) sendBtn.disabled = !canSend();
}

function setTemplateReady(ready) {
  templateReady = ready;
  refreshSendState();
}

function setSending(active) {
  sending = active;
  byId('clear_forms').disabled = active;
  for (const id of [...CONFIG_FIELDS, 'token', 'response_id']) byId(id).disabled = active;
  const sendBtn = document.getElementById('send_btn');
  if (sendBtn) {
    sendBtn.querySelector('.btn-text').style.display = active ? 'none' : 'block';
    sendBtn.querySelector('.spinner').style.display = active ? 'block' : 'none';
  }
  document.querySelectorAll('.endpoint-btn').forEach(btn => { btn.disabled = active; });
  refreshSendState();
}

// Single source of truth: URL and method are both derived from the active
// button, so they can never describe two different endpoints.
function updateRequestUrl() {
  const baseUrl = buildBaseUrl();
  const endpoint = currentEndpoint();
  const hasId = needsResponseId(endpoint);

  const idInput = document.getElementById('response_id');
  if (idInput) idInput.style.display = hasId ? 'block' : 'none';

  const id = responseIdValue();
  const resolvedEndpoint = hasId
    ? endpoint.replace(ID_PLACEHOLDER, validResponseId(id) ? encodeURIComponent(id) : ID_PLACEHOLDER)
    : endpoint;

  document.getElementById('display_url').value = baseUrl ? baseUrl + resolvedEndpoint : '';
  document.getElementById('actual_url').value = baseUrl ? baseUrl + resolvedEndpoint : '';
  document.getElementById('method_field').value = currentMethod();
  document.getElementById('token_field').value = document.getElementById('token').value;

  refreshSendState();
}

function storageStatus(text) {
  document.getElementById('storage_status').textContent = text;
}

function saved(action, fallback = null) {
  if (localSession) return fallback;
  try {
    return action(window.localStorage);
  } catch {
    storageStatus('Browser storage is unavailable. Changes may not be saved or cleared.');
    return fallback;
  }
}

function saveSettings() {
  if (!buildBaseUrl()) return;
  saved(store => {
    for (const id of CONFIG_FIELDS) {
      store.setItem(id, id === 'tls' ? byId(id).checked : byId(id).value.trim());
    }
    if (byId('storage_status').textContent === 'Saved forms cleared.') storageStatus('');
  });
}

function loadSettings() {
  const read = key => saved(store => store.getItem(key));
  byId('host').value = read('host') || DEFAULT_CONFIG.host;
  byId('port').value = read('port') ?? DEFAULT_CONFIG.port;
  byId('tls').checked = read('tls') === 'true' || DEFAULT_CONFIG.tls;
  byId('base_path').value = read('base_path') ?? '';
  loadedBase = buildBaseUrl();
  byId('destination_error').hidden = Boolean(loadedBase);
}

function showLegacy(review = false) {
  const old = saved(store => Object.keys(DEFAULT_BODIES)
    .map(endpoint => [endpoint, store.getItem(endpoint + '-model')])
    .filter(([, value]) => value !== null), []);
  byId('legacy_warning').hidden = !old.length;
  byId('legacy_content').textContent = review
    ? old.map(([endpoint, value]) => endpoint + '\n' + value).join('\n\n')
    : '';
  byId('legacy_content').hidden = !review || !old.length;
  byId('review_legacy').textContent = review ? 'Hide old drafts' : 'Review old drafts';
}

function removeLegacy(store) {
  for (const endpoint of Object.keys(DEFAULT_BODIES)) store.removeItem(endpoint + '-model');
}

function splitDraft(box) {
  box.checked = false;
  byId('forget_copy').hidden = false;
  storageStatus('Draft differs from the saved copy. Check Save to replace it, or forget the saved copy.');
}

function restoreBody() {
  const area = document.querySelector('#main-form textarea[name="body"]');
  const box = byId('remember_body');
  const key = draftKey();
  const draft = area && key ? saved(store => store.getItem(key)) : null;
  box.disabled = !area || !key;
  storedDraft = draft;
  const permitted = draftChoices.get(key) ?? !freshConsentRequired;
  box.checked = draft !== null && permitted;
  byId('forget_copy').hidden = true;
  if (draft !== null && tabDrafts.has(key) && tabDrafts.get(key) !== draft) {
    splitDraft(box);
  } else if (draft !== null && !permitted) {
    byId('forget_copy').hidden = false;
    storageStatus('Saved draft still present. Saving is off. Check Save to replace it or forget the saved copy.');
  }
  if (area) {
    let example = DEFAULT_BODIES[currentEndpoint()] || {};
    if (localSession && eligible()) {
      example = { ...example, tools: [], store: false };
    }
    area.value = tabDrafts.get(key) ?? (permitted ? draft : null) ?? JSON.stringify(example, null, 2);
  }
}

function persistBody(explicit) {
  const box = byId('remember_body');
  const area = document.querySelector('#main-form textarea[name="body"]');
  const key = draftKey();
  if (!area || !key || !templateReady || !area.isConnected) return;
  tabDrafts.set(key, area.value);
  if (!explicit && !box.checked) return;
  if (explicit && !box.checked) draftChoices.set(key, false);
  const ok = saved(store => {
    const current = store.getItem(key);
    const safeSave = box.checked && (current === area.value || (explicit && current === null));
    if (current !== storedDraft && !safeSave) {
      storedDraft = current;
      if (current !== null) {
        splitDraft(box);
        return true;
      }
      box.checked = false;
      storageStatus('Draft removed in another tab.');
    } else if (!box.checked) {
      store.removeItem(key);
      storedDraft = null;
      storageStatus('Saved draft removed. The current text stays in this tab.');
    } else {
      store.setItem(key, area.value);
      draftChoices.set(key, true);
      storedDraft = area.value;
      storageStatus('Draft saved on this browser for this destination and operation.');
    }
    byId('forget_copy').hidden = true;
    return true;
  });
  if (!ok) {
    // A previous copy may survive a quota failure or a denied removal.
    storedDraft = saved(store => store.getItem(key), storedDraft);
    // A failed deletion must never grant permission for subsequent writes.
    box.checked = !explicit && box.checked && storedDraft !== null;
    if (!box.checked) draftChoices.set(key, false);
    byId('forget_copy').hidden = storedDraft === null;
  }
}

function clearResponse() {
  const panel = byId('response');
  if (panel) panel.textContent = '';
  document.querySelector('#main-form .btn-copy')?.classList.remove('visible');
}

function updateDestination() {
  const base = buildBaseUrl();
  byId('destination_error').hidden = Boolean(base);
  if (loadedBase !== base) {
    loadedBase = base;
    tabDrafts.clear();
    clearResponse();
    byId('token').value = '';
    byId('response_id').value = '';
    storageStatus('');
    if (templateReady) restoreBody();
  }
  updateRequestUrl();
}

function clearLocalSession() {
  if (sending) return;
  tabDrafts.clear();
  byId('token').value = '';
  byId('response_id').value = '';
  loadSettings();
  clearResponse();
  if (templateReady) restoreBody();
  updateRequestUrl();
}

function clearForms() {
  if (sending) return;
  const cleared = saved(store => {
    for (const key of CONFIG_FIELDS) store.removeItem(key);
    removeLegacy(store);
    const keys = Array.from({ length: store.length }, (_, i) => store.key(i));
    for (const key of keys) {
      if (key?.startsWith(DRAFT_PREFIX)) store.removeItem(key);
    }
    return true;
  });
  clearResponse();
  tabDrafts.clear();
  byId('token').value = '';
  byId('response_id').value = '';
  byId('legacy_content').textContent = '';
  updateRequestUrl();
  draftChoices.clear();
  freshConsentRequired = !cleared;
  if (!cleared) {
    byId('remember_body').checked = false;
    byId('forget_copy').hidden = storedDraft === null;
    const area = document.querySelector('#main-form textarea[name="body"]');
    if (area) area.value = JSON.stringify(DEFAULT_BODIES[currentEndpoint()] || {}, null, 2);
    return;
  }
  loadSettings();
  showLegacy();
  if (templateReady) restoreBody();
  updateRequestUrl();
  storageStatus('Saved forms cleared.');
}

function bindTemplateInputs() {
  const seq = selectionSeq;
  const area = document.querySelector('#main-form textarea[name="body"]');
  area?.addEventListener('input', () => {
    if (seq === selectionSeq) persistBody(false);
  });

  const copyBtn = document.querySelector('#main-form .btn-copy');
  if (copyBtn) {
    copyBtn.addEventListener('click', async () => {
      const responseArea = document.getElementById('response');
      if (!responseArea) return;
      try {
        await navigator.clipboard.writeText(responseArea.innerText);
      } catch {
        return;  // clipboard denied: leave the icon alone rather than lie
      }
      copyBtn.classList.add('copied');
      setTimeout(() => copyBtn.classList.remove('copied'), 2000);
    });
  }
}

async function loadTemplate(path, seq) {
  const mainForm = document.getElementById('main-form');

  if (pendingLoad) pendingLoad.abort();
  const controller = new AbortController();
  pendingLoad = controller;

  try {
    const response = await fetch(path, { signal: controller.signal });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const html = await response.text();
    if (seq !== selectionSeq) return false;  // a newer selection won; drop this one
    mainForm.innerHTML = html;
    if (window.htmx) htmx.process(mainForm);
    return true;
  } catch (err) {
    if (err.name === 'AbortError' || seq !== selectionSeq) return false;
    mainForm.textContent = 'Unable to load the request template. Select an operation to retry.';
    return false;
  } finally {
    if (pendingLoad === controller) pendingLoad = null;
  }
}

async function selectEndpoint(btn) {
  // An in-flight call owns the current #response node. Swapping the template
  // would detach it, and htmx would write the answer into a node nobody sees.
  // Guarded here as well as through `disabled`, which a programmatic click
  // would bypass.
  if (sending) return;

  const seq = ++selectionSeq;
  const message = byId('storage_status').textContent;
  if (message?.startsWith('Draft ') || message?.startsWith('Saved draft ')) storageStatus('');

  document.querySelectorAll('.endpoint-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');

  const idInput = document.getElementById('response_id');
  if (idInput) idInput.value = '';

  // Block Send and realign the URL synchronously: no window in which the
  // displayed request and the submitted one can disagree.
  setTemplateReady(false);
  byId('main-form').innerHTML = '';
  storedDraft = null;
  byId('forget_copy').hidden = true;
  byId('remember_body').disabled = true;
  byId('remember_body').checked = false;
  updateDestination();

  const loaded = await loadTemplate(btn.getAttribute('data-template'), seq);
  if (seq !== selectionSeq) return;

  if (loaded) {
    updateDestination();
    restoreBody();
    bindTemplateInputs();
    setTemplateReady(true);
  }
  updateRequestUrl();
}

document.addEventListener('DOMContentLoaded', () => {
  loadSettings();
  showLegacy();
  byId('server-config').addEventListener('submit', event => event.preventDefault());
  byId('clear_forms').addEventListener('click', clearForms);
  byId('remember_body').addEventListener('change', () => persistBody(true));
  byId('forget_copy').addEventListener('click', () => {
    byId('remember_body').checked = false;
    persistBody(true);
  });
  byId('review_legacy').addEventListener('click', () => showLegacy(byId('legacy_content').hidden));
  byId('delete_legacy').addEventListener('click', () => {
    saved(removeLegacy);
    showLegacy();
  });

  const idInput = document.getElementById('response_id');
  if (idInput) idInput.addEventListener('input', updateRequestUrl);

  document.querySelectorAll('.endpoint-btn').forEach(btn => {
    btn.addEventListener('click', () => selectEndpoint(btn));
  });

  for (const id of CONFIG_FIELDS) {
    byId(id).addEventListener('input', updateDestination);
    byId(id).addEventListener('change', () => {
      updateDestination();
      saveSettings();
    });
  }
  byId('token').addEventListener('input', updateRequestUrl);
  byId('token').addEventListener('change', updateRequestUrl);

  const sendBtn = document.getElementById('send_btn');

  // Re-derive the fields htmx has just collected, then refuse the request
  // outright if the selection is not in a sendable state.
  sendBtn.addEventListener('htmx:config:request', evt => {
    if (!canSend()) {
      evt.preventDefault();
      updateDestination();
      return;
    }
    updateRequestUrl();
    const body = evt.detail.ctx.request.body;
    body.set('method', document.getElementById('method_field').value);
    body.set('base_url', document.getElementById('actual_url').value);
    body.set('token', document.getElementById('token_field').value);
  });
  sendBtn.addEventListener('htmx:before:request', evt => {
    if (!canSend()) {
      evt.preventDefault();
      updateDestination();
      return;
    }
    setSending(true);
  });
  // A response arrived, so there is something worth copying. Deliberately not
  // in finally:request, which also runs when the fetch itself failed and
  // #response was never filled.
  sendBtn.addEventListener('htmx:after:request', () => {
    const copyBtn = document.querySelector('.btn-copy');
    if (copyBtn) copyBtn.classList.add('visible');
  });
  // Releasing the UI does belong in finally:request: after:request is skipped
  // when the fetch throws, which would leave the button spinning for good.
  sendBtn.addEventListener('htmx:finally:request', () => setSending(false));

  const initialBtn = document.querySelector('.endpoint-btn[data-endpoint="/v1/chat/completions"]');
  if (localSession) {
    const responses = document.querySelector('.endpoint-btn[data-endpoint="/v1/responses"]');
    byId('clear_session').addEventListener('click', clearLocalSession);
    selectEndpoint(responses);
    import('./capture.js').then(({ bindCapture }) => {
      bindCapture({ canSend, eligible, updateRequestUrl, setSending, clear: clearLocalSession });
      captureReady = true;
      refreshSendState();
    }).catch(() => {
      byId('start_capture').disabled = true;
      byId('demo_capture').textContent = 'Reload to enable capture';
      byId('demo_capture').disabled = true;
    });
  } else if (initialBtn) {
    selectEndpoint(initialBtn);
  }
});
