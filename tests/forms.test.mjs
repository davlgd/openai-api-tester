// Run the actual form handlers with controlled DOM, storage and fetch doubles.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const read = file => readFileSync(new URL('../src/static/js/' + file, import.meta.url), 'utf8');
const source = read('config.js').replaceAll('export const', 'const') + '\n' +
  read('main.js').replace(/^import .*config\.js.*$/m, '');

function element(attrs = {}) {
  const handlers = {};
  const classes = new Set();
  return {
    classList: {
      add: token => classes.add(token),
      remove: token => classes.delete(token),
      contains: token => classes.has(token),
    },
    value: '', checked: false, disabled: false, style: {}, dataset: {}, isConnected: true,
    addEventListener(type, cb) { (handlers[type] ??= []).push(cb); },
    emit(type, event) { for (const cb of handlers[type] || []) cb(event); },
    getAttribute(key) { return attrs[key]; },
    querySelector() { return element(); },
  };
}

function fixture({ local = false, blocked = false, faults = {}, initial = {} } = {}) {
  const store = new Map(Object.entries(initial));
  const buttons = [
    ['/v1/chat/completions', 'POST'], ['/v1/embeddings', 'POST'],
    ['/v1/responses/{response_id}', 'GET'], ['/v1/responses/{response_id}', 'DELETE'],
    ['/v1/responses', 'POST'],
  ].map(([route, method]) => element({ 'data-endpoint': route, 'data-method': method }));
  const inputs = {};
  const field = id => (inputs[id] ??= Object.assign(element(), { id }));
  let area = null;
  let currentHTML = '';
  Object.defineProperty(field('main-form'), 'innerHTML', {
    get() { return currentHTML; },
    set(html) {
      currentHTML = html;
      if (area) area.isConnected = false;
      area = html === 'POST' ? element() : null;
    },
  });
  const doc = Object.assign(element(), {
    body: { dataset: { session: local ? 'local' : 'ordinary' } },
    getElementById: field,
    querySelector(selector) {
      if (selector.includes('textarea')) return area;
      if (selector.includes('.btn-copy')) return field('copy');
      if (selector.includes('data-endpoint="/v1/responses"')) return buttons[4];
      if (selector.includes('active')) return buttons.find(b => b.classList.contains('active'));
      if (selector.includes('chat/completions')) return buttons[0];
      return null;
    },
    querySelectorAll(selector) {
      if (selector.includes('textarea')) return area ? [area] : [];
      if (selector.includes('server-config')) return ['host', 'tls', 'port', 'token'].map(field);
      return buttons;
    },
  });
  const loads = [];
  const window = {
    get localStorage() {
      if (blocked) throw new Error('Storage disabled');
      return {
        get length() { return store.size; },
        key: i => [...store.keys()][i] ?? null,
        getItem: key => store.get(key) ?? null,
        setItem(key, value) {
          if (faults.write) throw new Error('Storage full');
          store.set(key, String(value));
        },
        removeItem(key) {
          if (faults.remove) throw new Error('Removal failed');
          if (store.delete(key) && faults.reorder) {
            const remaining = [...store].reverse();
            store.clear();
            for (const [k, v] of remaining) store.set(k, v);
          }
        },
      };
    },
  };
  const ctx = vm.createContext({
    AbortController, URL, document: doc, window, setTimeout,
    fetch() {
      // Deliberately ignore abort. A stale completion must still be harmless.
      return new Promise(resolve => loads.push(html => resolve({ ok: true, text: async () => html })));
    },
  });
  const code = local
    ? source.replace("import('./capture.js')", "Promise.resolve({ bindCapture() {} })")
    : source;
  vm.runInContext(code, ctx);
  doc.emit('DOMContentLoaded');
  return {
    field, buttons, store, area: () => area,
    async finish(index, html = 'POST') {
      loads[index](html);
      await new Promise(resolve => setImmediate(resolve));
    },
  };
}

test('a late GET cannot replace DELETE or send while a form is loading', async () => {
  const { field, buttons, finish } = fixture();
  await finish(0);
  buttons[2].emit('click');
  buttons[3].emit('click');
  field('response_id').value = 'a/b?';
  field('response_id').emit('input');
  assert.equal(field('send_btn').disabled, true);
  await finish(2, 'DELETE');
  await finish(1, 'GET');
  assert.equal(field('main-form').innerHTML, 'DELETE');
  assert.equal(field('send_btn').disabled, false);
  const body = new Map();
  field('send_btn').emit('htmx:config:request', { detail: { ctx: { request: { body } } } });
  assert.equal(body.get('method'), 'DELETE');
  assert.match(body.get('base_url'), /\/responses\/a%2Fb%3F$/);
});

test('clearing two drafts survives blur, an outstanding load and reload', async () => {
  const { field, buttons, finish, area, store } = fixture({ initial: {
    '/v1/chat/completions-model': 'private', '/v1/embeddings-model': 'second',
    host: 'saved.invalid', unrelated: 'keep',
  } });
  await finish(0);
  assert.notEqual(area().value, 'private');
  field('host').value = 'uncommitted.invalid';
  field('token').value = 'secret';
  field('token').emit('change');
  assert.equal([...store.values()].includes('secret'), false);
  assert.equal(store.get('host'), 'saved.invalid');
  field('host').emit('change');
  assert.equal(store.get('host'), 'uncommitted.invalid');
  area().emit('input');
  const old = area();
  buttons[1].emit('click');
  field('token').value = 'secret';
  field('response_id').value = 'response';
  field('clear_forms').emit('click');
  assert.equal(field('token').value, '');
  assert.equal(field('response_id').value, '');
  old.emit('input');
  old.emit('blur');
  await finish(1);
  assert.deepEqual([...store], [['unrelated', 'keep']]);
  assert.notEqual(area().value, 'second');
  const reload = fixture({ initial: Object.fromEntries(store) });
  await reload.finish(0);
  assert.notEqual(reload.area().value, 'private');
});

test('a disabled storage API leaves the form usable', async () => {
  const { field, finish, area } = fixture({ blocked: true });
  await finish(0);
  assert.ok(area().value);
  change(field, 'token', 'secret');
  change(field, 'response_id', 'response');
  field('response').textContent = 'sensitive';
  field('storage_status').textContent = '';
  field('clear_forms').emit('click');
  for (const id of ['token', 'token_field', 'response_id']) assert.equal(field(id).value, '');
  assert.equal(field('response').textContent, '');
  assert.match(field('storage_status').textContent, /unavailable/);
  assert.equal(field('send_btn').disabled, false);
});

test('an active request owns its form until the response arrives', async () => {
  const { field, buttons, finish, area, store } = fixture({ initial: { host: 'saved.invalid' } });
  await finish(0);
  area().value = 'in use';
  const locked = ['host', 'base_path', 'port', 'tls', 'token', 'response_id'];
  field('send_btn').emit('htmx:before:request');
  for (const id of locked) assert.equal(field(id).disabled, true, id);
  field('clear_forms').emit('click');
  buttons[1].emit('click');
  assert.equal(area().value, 'in use');
  assert.equal(store.get('host'), 'saved.invalid');
  assert.equal(buttons[0].classList.contains('active'), true);
  field('send_btn').emit('htmx:finally:request');
  for (const id of locked) assert.equal(field(id).disabled, false, id);
  field('clear_forms').emit('click');
  assert.equal(store.has('host'), false);
});

function change(field, id, value) {
  const box = field(id);
  if (typeof value === 'boolean') box.checked = value;
  else box.value = value;
  box.emit('input');
  box.emit('change');
}

function draftKeys(store) {
  return [...store.keys()].filter(key => key.startsWith('oat:v1:draft:'));
}

test('saving requires consent scoped to the normalized destination and method', async () => {
  const { field, buttons, finish, area, store } = fixture();
  await finish(0);
  const old = area();
  old.value = 'first';
  old.emit('input');
  old.emit('blur');
  assert.equal(draftKeys(store).length, 0);
  change(field, 'remember_body', true);
  assert.equal(draftKeys(store).length, 1);
  old.value = 'first edited';
  old.emit('input');
  assert.equal(store.get(draftKeys(store)[0]), 'first edited');
  change(field, 'host', 'EXAMPLE.COM');
  assert.equal(area().value, 'first edited');
  change(field, 'token', 'secret');
  change(field, 'host', 'second.invalid');
  assert.equal(field('token').value, '');
  assert.notEqual(area().value, 'first edited');
  assert.equal(field('remember_body').checked, false);
  area().value = 'second';
  change(field, 'remember_body', true);
  change(field, 'base_path', '/a/');
  assert.notEqual(area().value, 'second');
  area().value = 'at path';
  change(field, 'remember_body', true);
  change(field, 'base_path', '/b');
  assert.notEqual(area().value, 'at path');
  change(field, 'base_path', '/a');
  assert.equal(area().value, 'at path');
  assert.equal(field('actual_url').value, 'http://second.invalid:11434/a/v1/chat/completions');
  change(field, 'tls', true);
  assert.notEqual(area().value, 'at path');
  change(field, 'tls', false);
  assert.equal(area().value, 'at path');
  area().emit('input');
  assert.match(field('storage_status').textContent, /Draft saved/);
  buttons[1].emit('click');
  old.emit('input');
  await finish(1);
  assert.equal(field('storage_status').textContent, '');
  assert.notEqual(area().value, 'at path');
  assert.equal(draftKeys(store).length, 3);
  assert.equal([...store.values()].includes('secret'), false);
  field('clear_forms').emit('click');
  assert.equal(store.size, 0);
});

test('default ports normalize, but alternate ports and schemes do not', async () => {
  const { field, finish, area } = fixture();
  await finish(0);
  change(field, 'port', '80');
  area().value = 'port 80';
  change(field, 'remember_body', true);
  change(field, 'port', '');
  assert.equal(area().value, 'port 80');
  change(field, 'port', '81');
  assert.notEqual(area().value, 'port 80');
  change(field, 'port', '080');
  assert.equal(area().value, 'port 80');
  change(field, 'tls', true);
  assert.notEqual(area().value, 'port 80');
});

test('opt-out survives blur, an outstanding load and a reload', async () => {
  const { field, buttons, finish, area, store } = fixture();
  await finish(0);
  const old = area();
  old.value = 'never restore';
  change(field, 'remember_body', true);
  change(field, 'remember_body', false);
  assert.equal(old.value, 'never restore');
  old.emit('input');
  old.emit('blur');
  buttons[0].emit('click');
  change(field, 'host', 'other.invalid');
  old.emit('input');
  await finish(1);
  assert.notEqual(area().value, 'never restore');
  assert.equal(draftKeys(store).length, 0);
  const reload = fixture({ initial: Object.fromEntries(store) });
  await reload.finish(0);
  change(reload.field, 'host', 'example.com');
  assert.notEqual(reload.area().value, 'never restore');
  assert.equal(reload.field('remember_body').checked, false);
});

test('a late template uses the latest destination and a silent change blocks submission', async () => {
  const { field, buttons, finish, area } = fixture();
  await finish(0);
  area().value = 'private';
  change(field, 'remember_body', true);
  buttons[0].emit('click');
  change(field, 'host', 'different.invalid');
  await finish(1);
  assert.notEqual(area().value, 'private');
  change(field, 'host', 'example.com');
  assert.equal(area().value, 'private');
  field('host').value = 'silent.invalid';
  let rejected = false;
  field('send_btn').emit('htmx:config:request', { preventDefault() { rejected = true; } });
  assert.equal(rejected, true);
  assert.notEqual(area().value, 'private');
});

test('legacy drafts can only be reviewed as text or removed', async () => {
  const legacy = '/v1/chat/completions-model';
  const { field, finish, area, store } = fixture({ initial: { [legacy]: '<b>private</b>' } });
  await finish(0);
  const before = area().value;
  assert.doesNotMatch(before, /private/);
  assert.equal(field('legacy_warning').hidden, false);
  assert.equal(field('legacy_content').textContent, '');
  field('review_legacy').emit('click');
  assert.match(field('legacy_content').textContent, /<b>private<\/b>/);
  field('delete_legacy').emit('click');
  assert.equal(field('legacy_warning').hidden, true);
  assert.equal(field('legacy_content').textContent, '');
  assert.equal(area().value, before);
  assert.equal(store.has(legacy), false);
});

test('invalid destinations disable sending and never become storage keys', async () => {
  const { field, finish, store } = fixture();
  await finish(0);
  for (const [id, value] of [['host', 'secret@host'], ['host', 'host?secret'],
    ['port', '99999'], ['base_path', '/?secret'], ['base_path', '/../private']]) {
    const old = field(id).value;
    change(field, id, value);
    assert.equal(field('send_btn').disabled, true);
    assert.equal(field('remember_body').disabled, true);
    assert.equal(field('actual_url').value, '');
    assert.equal([...store.values()].includes(value), false);
    change(field, id, old);
    assert.equal(field('send_btn').disabled, false);
  }
  assert.equal(draftKeys(store).length, 0);
});

test('dot segments never become IDs for GET or DELETE', async () => {
  const { field, buttons, finish } = fixture();
  await finish(0);
  for (const [i, method] of [[2, 'GET'], [3, 'DELETE']]) {
    buttons[i].emit('click');
    await finish(i - 1, method);
    for (const id of ['.', ' .. ']) {
      change(field, 'response_id', id);
      assert.equal(field('send_btn').disabled, true);
      assert.match(field('actual_url').value, /\{response_id\}$/);
      let blocked = false;
      field('send_btn').emit('htmx:config:request', { preventDefault() { blocked = true; } });
      assert.equal(blocked, true);
    }
    change(field, 'response_id', 'response.1');
    assert.equal(field('send_btn').disabled, false);
  }
});

test('changing destination and clearing settings both discard prior responses', async () => {
  const { field, finish } = fixture();
  await finish(0);
  for (const clear of [() => change(field, 'host', 'other.invalid'), () => field('clear_forms').emit('click')]) {
    field('response').textContent = 'private output';
    field('copy').classList.add('visible');
    clear();
    assert.equal(field('response').textContent, '');
    assert.equal(field('copy').classList.contains('visible'), false);
  }
});

test('unsaved text survives operation switches within the current destination only', async () => {
  const { field, area, store, buttons, finish } = fixture();
  await finish(0);
  area().value = 'for this tab';
  area().emit('input');
  buttons[2].emit('click');
  await finish(1, 'GET');
  buttons[0].emit('click');
  await finish(2);
  assert.equal(area().value, 'for this tab');
  assert.equal(draftKeys(store).length, 0);
  change(field, 'remember_body', true);
  change(field, 'remember_body', false);
  buttons[0].emit('click');
  await finish(3);
  assert.equal(area().value, 'for this tab');
  assert.equal(draftKeys(store).length, 0);
  change(field, 'host', 'other.invalid');
  change(field, 'host', 'example.com');
  assert.notEqual(area().value, 'for this tab');
});

test('a failed replacement or removal keeps the saved copy visible and removable', async () => {
  const faults = {};
  const { field, area, store, finish } = fixture({ faults });
  await finish(0);
  area().value = 'small';
  change(field, 'remember_body', true);
  faults.write = true;
  area().value = 'large';
  area().emit('input');
  assert.equal(field('remember_body').checked, true);
  assert.match(field('storage_status').textContent, /unavailable/);
  assert.equal(store.get(draftKeys(store)[0]), 'small');
  faults.remove = true;
  change(field, 'remember_body', false);
  assert.equal(field('remember_body').checked, false);
  assert.equal(field('forget_copy').hidden, false);
  faults.remove = false;
  field('forget_copy').emit('click');
  assert.equal(field('remember_body').checked, false);
  assert.equal(draftKeys(store).length, 0);
  change(field, 'remember_body', true);
  assert.equal(field('remember_body').checked, false);
  assert.equal(area().value, 'large');
});

test('changing the checkbox cannot silently replace or delete an unseen draft', async () => {
  const { field, area, store, finish } = fixture();
  await finish(0);
  area().value = 'local';
  change(field, 'remember_body', true);
  const [key] = draftKeys(store);
  change(field, 'remember_body', false);
  store.set(key, 'other');
  change(field, 'remember_body', true);
  assert.equal(store.get(key), 'other');
  assert.match(field('storage_status').textContent, /differs/);
  assert.equal(field('remember_body').checked, false);
  change(field, 'remember_body', true);
  assert.equal(store.get(key), 'local');
  store.set(key, 'newer');
  change(field, 'remember_body', false);
  assert.equal(store.get(key), 'newer');
  assert.equal(field('forget_copy').hidden, false);
  store.set(key, 'latest');
  field('forget_copy').emit('click');
  assert.equal(store.get(key), 'latest');
  field('forget_copy').emit('click');
  assert.equal(store.has(key), false);
});

test('clearing snapshots all keys before storage can reorder them', async () => {
  const { field, store, finish } = fixture({ faults: { reorder: true } });
  await finish(0);
  for (let i = 0; i < 6; i++) store.set('oat:v1:draft:' + i, 'value');
  store.set('unrelated', 'keep');
  field('clear_forms').emit('click');
  assert.deepEqual([...store], [['unrelated', 'keep']]);
});

test('a different saved copy never opts this tab in automatically', async () => {
  const { field, area, store, buttons, finish } = fixture();
  await finish(0);
  area().value = 'first';
  change(field, 'remember_body', true);
  const [key] = draftKeys(store);
  change(field, 'remember_body', false);
  area().value = 'only in this tab';
  area().emit('input');
  buttons[1].emit('click');
  await finish(1);
  store.set(key, 'saved elsewhere');
  buttons[0].emit('click');
  await finish(2);
  assert.equal(area().value, 'only in this tab');
  assert.equal(field('remember_body').checked, false);
  assert.match(field('storage_status').textContent, /differs/);
  area().emit('input');
  assert.equal(store.get(key), 'saved elsewhere');
  assert.equal(field('forget_copy').hidden, false);
  field('forget_copy').emit('click');
  assert.equal(store.has(key), false);
  assert.equal(field('forget_copy').hidden, true);
  change(field, 'remember_body', true);
  store.set(key, 'another edit');
  area().emit('input');
  assert.equal(store.get(key), 'another edit');
  assert.equal(field('remember_body').checked, false);
  change(field, 'remember_body', true);
  assert.equal(store.get(key), 'only in this tab');
  store.delete(key);
  area().emit('input');
  assert.equal(draftKeys(store).length, 0);
  assert.equal(field('remember_body').checked, false);
});

test('a destination change invalidates the response ID for a pending DELETE', async () => {
  const { field, buttons, finish } = fixture();
  await finish(0);
  buttons[3].emit('click');
  await finish(1, 'DELETE');
  change(field, 'response_id', 'old');
  assert.equal(field('send_btn').disabled, false);
  change(field, 'host', 'other.invalid');
  assert.equal(field('response_id').value, '');
  assert.equal(field('send_btn').disabled, true);
});

test('local capture ignores all saved settings and clears the in-memory session', async () => {
  const saved = { host: 'stored.invalid', '/v1/responses-model': 'private' };
  const { field, area, store, buttons, finish } = fixture({ local: true, initial: saved });
  await finish(0);
  assert.equal(field('host').value, 'example.com');
  assert.equal(field('start_capture').disabled, false);
  assert.equal(JSON.parse(area().value).store, false);
  assert.deepEqual(JSON.parse(area().value).tools, []);
  change(field, 'host', 'new.invalid');
  change(field, 'token', 'secret');
  area().value = 'for this session';
  area().emit('input');
  buttons[0].emit('click');
  await finish(1);
  assert.equal(field('start_capture').disabled, true);
  field('clear_session').emit('click');
  assert.equal(field('token').value, '');
  buttons[4].emit('click');
  await finish(2);
  assert.equal(field('host').value, 'example.com');
  assert.notEqual(area().value, 'for this session');
  area().value = 'private draft at default destination';
  area().emit('input');
  buttons[0].emit('click');
  await finish(3);
  field('clear_session').emit('click');
  buttons[4].emit('click');
  await finish(4);
  assert.equal(field('host').value, 'example.com');
  assert.notEqual(area().value, 'private draft at default destination');
  assert.equal(JSON.parse(area().value).store, false);
  assert.deepEqual(Object.fromEntries(store), saved);
});

test('forgetting another copy never opts in on a failed removal', async () => {
  const faults = {};
  const { field, area, store, finish } = fixture({ faults });
  await finish(0);
  area().value = 'visible';
  change(field, 'remember_body', true);
  const [key] = draftKeys(store);
  store.set(key, 'other');
  area().emit('input');
  faults.remove = true;
  field('forget_copy').emit('click');
  assert.equal(field('remember_body').checked, false);
  assert.equal(field('forget_copy').hidden, false);
  faults.remove = false;
  area().value = 'private';
  area().emit('input');
  assert.equal(store.get(key), 'other');
  field('forget_copy').emit('click');
  assert.equal(store.has(key), false);
});

test('explicit save accepts an identical copy and a copy removed elsewhere', async () => {
  const { field, area, store, finish } = fixture();
  await finish(0);
  area().value = 'new';
  change(field, 'remember_body', true);
  const [key] = draftKeys(store);
  change(field, 'remember_body', false);
  store.set(key, 'new');
  change(field, 'remember_body', true);
  assert.equal(field('remember_body').checked, true);
  store.set(key, 'other');
  area().emit('input');
  store.delete(key);
  change(field, 'remember_body', true);
  assert.equal(field('remember_body').checked, true);
  assert.equal(store.get(key), 'new');
});

test('a reload restores a draft only at its full saved destination', async () => {
  const first = fixture();
  await first.finish(0);
  change(first.field, 'tls', true);
  change(first.field, 'base_path', '/gateway');
  first.area().value = 'saved at this path';
  change(first.field, 'remember_body', true);
  const second = fixture({ initial: Object.fromEntries(first.store) });
  await second.finish(0);
  assert.equal(second.field('actual_url').value, 'https://example.com:11434/gateway/v1/chat/completions');
  assert.equal(second.area().value, 'saved at this path');
  assert.equal(second.field('remember_body').checked, true);
});

test('a failed clear keeps an untouched saved draft out of the editor', async () => {
  const faults = {};
  const { field, area, store, buttons, finish } = fixture({ faults });
  await finish(0);
  area().value = 'old';
  change(field, 'remember_body', true);
  const [key] = draftKeys(store);
  faults.remove = true;
  field('clear_forms').emit('click');
  faults.remove = false;
  buttons[1].emit('click');
  await finish(1);
  buttons[0].emit('click');
  await finish(2);
  assert.equal(store.get(key), 'old');
  assert.notEqual(area().value, 'old');
  assert.equal(field('remember_body').checked, false);
  assert.equal(field('forget_copy').hidden, false);
  assert.match(field('storage_status').textContent, /Saved draft still present/);
});

test('failed clear and failed opt-out keep saving off across operation changes', async () => {
  for (const all of [true, false]) {
    const faults = {};
    const { field, area, store, buttons, finish } = fixture({ faults });
    await finish(0);
    area().value = 'old';
    change(field, 'remember_body', true);
    const [key] = draftKeys(store);
    faults.remove = true;
    if (all) field('clear_forms').emit('click');
    else change(field, 'remember_body', false);
    faults.remove = false;
    assert.equal(field('remember_body').checked, false);
    area().value = 'private';
    area().emit('input');
    assert.equal(store.get(key), 'old');
    buttons[1].emit('click');
    await finish(1);
    buttons[0].emit('click');
    await finish(2);
    assert.equal(field('remember_body').checked, false);
    assert.equal(field('forget_copy').hidden, false);
    area().emit('input');
    assert.equal(store.get(key), 'old');
    change(field, 'remember_body', true);
    assert.equal(store.get(key), 'private');
    assert.equal(field('remember_body').checked, true);
    buttons[0].emit('click');
    await finish(3);
    assert.equal(field('remember_body').checked, true);
  }
});
