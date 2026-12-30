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

function fixture({ blocked = false, initial = {} } = {}) {
  const store = new Map(Object.entries(initial));
  const buttons = [
    ['/v1/chat/completions', 'POST'], ['/v1/embeddings', 'POST'],
    ['/v1/responses/{response_id}', 'GET'], ['/v1/responses/{response_id}', 'DELETE'],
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
    getElementById: field,
    querySelector(selector) {
      if (selector.includes('textarea')) return area;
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
        getItem: key => store.get(key) ?? null,
        setItem: (key, value) => store.set(key, String(value)),
        removeItem: key => store.delete(key),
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
  vm.runInContext(source, ctx);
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
  assert.equal(area().value, 'private');
  field('token').value = 'secret';
  field('token').emit('change');
  assert.equal([...store.values()].includes('secret'), false);
  area().emit('input');
  buttons[1].emit('click');
  field('clear_forms').emit('click');
  area().emit('blur');
  await finish(1);
  assert.deepEqual([...store], [['unrelated', 'keep']]);
  assert.notEqual(area().value, 'second');
  const reload = fixture({ initial: Object.fromEntries(store) });
  await reload.finish(0);
  assert.notEqual(reload.area().value, 'private');
});

test('only an edited body is saved, under the operation that owned the field', async () => {
  const { field, buttons, finish, area, store } = fixture();
  await finish(0);
  field('clear_forms').emit('click');
  area().emit('blur');
  assert.equal(store.size, 0);
  area().value = 'a chat draft';
  area().emit('input');
  buttons[1].emit('click');
  area().emit('blur');
  assert.deepEqual([...store], [['/v1/chat/completions-model', 'a chat draft']]);
  assert.equal(field('storage_status').textContent, '');
  await finish(1);
  assert.notEqual(area().value, 'a chat draft');
});

test('a disabled storage API leaves the form usable', async () => {
  const { field, finish, area } = fixture({ blocked: true });
  await finish(0);
  assert.ok(area().value);
  field('storage_status').textContent = '';
  field('clear_forms').emit('click');
  assert.match(field('storage_status').textContent, /unavailable/);
  assert.equal(field('send_btn').disabled, false);
});

test('an active request owns its form until the response arrives', async () => {
  const { field, buttons, finish, area, store } = fixture({ initial: { host: 'saved.invalid' } });
  await finish(0);
  area().value = 'in use';
  field('send_btn').emit('htmx:before:request');
  field('clear_forms').emit('click');
  buttons[1].emit('click');
  assert.equal(area().value, 'in use');
  assert.equal(store.get('host'), 'saved.invalid');
  assert.equal(buttons[0].classList.contains('active'), true);
  field('send_btn').emit('htmx:finally:request');
  field('clear_forms').emit('click');
  assert.equal(store.has('host'), false);
});
