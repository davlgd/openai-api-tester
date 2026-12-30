import { DEFAULT_BODIES, DEFAULT_CONFIG } from "./config.js";

const ID_PLACEHOLDER = '{response_id}';

// A selection is only usable once its template has landed. Every click bumps
// selectionSeq, so a template response that arrives after a newer selection is
// discarded instead of overwriting the form.
let selectionSeq = 0;
let pendingLoad = null;
let templateReady = false;
let sending = false;

function buildBaseUrl() {
  const host = document.getElementById('host').value || DEFAULT_CONFIG.host;
  const port = document.getElementById('port').value;
  const tls = document.getElementById('tls').checked || DEFAULT_CONFIG.tls;
  return `${tls ? 'https' : 'http'}://${host}${port ? ':' + port : ''}`;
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

function canSend() {
  if (!templateReady || sending) return false;
  if (needsResponseId(currentEndpoint()) && !responseIdValue()) return false;
  return true;
}

function refreshSendState() {
  const sendBtn = document.getElementById('send_btn');
  if (sendBtn) sendBtn.disabled = !canSend();
}

function setTemplateReady(ready) {
  templateReady = ready;
  refreshSendState();
}

function setSending(active) {
  sending = active;
  document.getElementById('clear_forms').disabled = active;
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
    ? endpoint.replace(ID_PLACEHOLDER, id ? encodeURIComponent(id) : ID_PLACEHOLDER)
    : endpoint;

  document.getElementById('display_url').value = baseUrl + resolvedEndpoint;
  document.getElementById('actual_url').value = baseUrl + resolvedEndpoint;
  document.getElementById('method_field').value = currentMethod();
  document.getElementById('token_field').value = document.getElementById('token').value;

  refreshSendState();
}

function storageStatus(text) {
  document.getElementById('storage_status').textContent = text;
}

function saved(action, fallback = null) {
  try {
    return action(window.localStorage);
  } catch {
    storageStatus('Browser storage is unavailable. Changes may not be saved or cleared.');
    return fallback;
  }
}

function saveSettings() {
  saved(store => {
    for (const id of ['host', 'port']) store.setItem(id, document.getElementById(id).value);
    store.setItem('tls', document.getElementById('tls').checked);
    storageStatus('');
  });
}

function loadSettings() {
  const read = key => saved(store => store.getItem(key));
  document.getElementById('host').value = read('host') || DEFAULT_CONFIG.host;
  document.getElementById('port').value = read('port') ?? DEFAULT_CONFIG.port;
  document.getElementById('tls').checked = read('tls') === 'true' || DEFAULT_CONFIG.tls;
}

function restoreBody() {
  const area = document.querySelector('#main-form textarea[name="body"]');
  if (!area) return;
  const endpoint = currentEndpoint();
  const draft = saved(store => store.getItem(endpoint + '-model'));
  area.value = draft ?? JSON.stringify(DEFAULT_BODIES[endpoint] || {}, null, 2);
  area.dataset.edited = 'false';
}

function clearForms() {
  if (sending) return;
  const cleared = saved(store => {
    for (const key of ['host', 'port', 'tls']) store.removeItem(key);
    for (const endpoint of Object.keys(DEFAULT_BODIES)) store.removeItem(endpoint + '-model');
    return true;
  });
  if (!cleared) return;
  document.getElementById('token').value = '';
  document.getElementById('response_id').value = '';
  loadSettings();
  restoreBody();
  updateRequestUrl();
  storageStatus('Saved forms cleared.');
}

function bindTemplateInputs() {
  document.querySelectorAll('#main-form textarea[name="body"]').forEach(textarea => {
    const key = currentEndpoint() + '-model';
    textarea.addEventListener('input', () => { textarea.dataset.edited = 'true'; });
    textarea.addEventListener('blur', () => {
      if (textarea.dataset.edited === 'true' && textarea.isConnected) {
        saved(store => {
          store.setItem(key, textarea.value);
          textarea.dataset.edited = 'false';
          storageStatus('');
        });
      }
    });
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
    mainForm.innerHTML = `<div class="error">Unable to load the request template (${err.message}).</div>`;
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

  document.querySelectorAll('.endpoint-btn').forEach(b => b.classList.remove('active'));
  btn.classList.add('active');

  const idInput = document.getElementById('response_id');
  if (idInput) idInput.value = '';

  // Block Send and realign the URL synchronously: no window in which the
  // displayed request and the submitted one can disagree.
  setTemplateReady(false);
  updateRequestUrl();

  const loaded = await loadTemplate(btn.getAttribute('data-template'), seq);
  if (seq !== selectionSeq) return;

  if (loaded) {
    restoreBody();
    bindTemplateInputs();
    setTemplateReady(true);
  }
  updateRequestUrl();
}

document.addEventListener('DOMContentLoaded', () => {
  document.getElementById('host').value = DEFAULT_CONFIG.host;
  document.getElementById('port').value = DEFAULT_CONFIG.port;
  document.getElementById('tls').checked = DEFAULT_CONFIG.tls;
  loadSettings();
  document.getElementById('clear_forms').addEventListener('click', clearForms);

  const idInput = document.getElementById('response_id');
  if (idInput) idInput.addEventListener('input', updateRequestUrl);

  document.querySelectorAll('.endpoint-btn').forEach(btn => {
    btn.addEventListener('click', () => selectEndpoint(btn));
  });

  document.querySelectorAll('#server-config input').forEach(input => {
    input.addEventListener('change', () => {
      updateRequestUrl();
      if (input.id !== 'token') saveSettings();
    });
  });

  const sendBtn = document.getElementById('send_btn');

  // Re-derive the fields htmx has just collected, then refuse the request
  // outright if the selection is not in a sendable state.
  sendBtn.addEventListener('htmx:config:request', evt => {
    if (!canSend()) {
      evt.preventDefault();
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
  if (initialBtn) selectEndpoint(initialBtn);
});
