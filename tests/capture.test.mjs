// Exercise the real handlers with a minimal text-only document and controlled network.
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import vm from 'node:vm';

const script = readFileSync(new URL('../src/static/js/capture.js', import.meta.url), 'utf8')
  .replace('export function bindCapture', 'function bindCapture');
const secret = '<img src="local"> & private';

function fixture() {
  let focused;
  const make = tag => {
    const handlers = {};
    return {
      tag, children: [], value: '', textContent: '', open: false,
      set innerHTML(_) { throw Error('HTML injection'); },
      setAttribute(name, value) { this[name] = value; },
      append(...children) {
        this.children.push(...children);
        for (const child of children) child.parent = this;
      },
      replaceChildren(...children) { this.children = []; this.append(...children); },
      remove() {
        if (this.parent) this.parent.children = this.parent.children.filter(c => c !== this);
        this.parent = null;
      },
      addEventListener(name, fn) { handlers[name] = fn; },
      click() { return handlers.click?.(); },
      emit(event) { return handlers[event]?.(); },
      focus() { focused = this; },
      showModal() { this.open = true; },
      close() { this.open = false; handlers.close(); },
    };
  };
  const fields = {};
  const root = fields.timeline = make('div');
  function walk(node) { return [node, ...node.children.flatMap(walk)]; }
  const id = name => walk(root).find(item => item.id === name) || (fields[name] ??= make('button'));
  const document = { getElementById: id, createElement: make, querySelector: () => id('textarea') };
  const requests = [];
  const states = [];
  const setup = {
    canSend: () => true, eligible: () => true, updateRequestUrl() {},
    setSending: value => states.push(value), clear() { id('token').value = ''; },
  };
  const downloads = [];
  const window = make('window');
  const context = vm.createContext({
    setup, document, AbortController, window, Blob,
    URL: { createObjectURL(blob) { downloads.push(blob); return 'blob:demo'; }, revokeObjectURL() {} },
    setTimeout(fn) { fn(); },
    fetch: (url, opts) => new Promise((resolve, reject) => requests.push({ url, opts, resolve, reject })),
  });
  vm.runInContext(script + '\nbindCapture(setup);', context);
  return { id, requests, states, window, downloads, focus: () => focused, view: () => walk(root) };
}

function result(example = null) {
  const events = Array.from({ length: 40 }, (_, i) => ({
    event: i + 1, start: i * 10, end: i * 10 + 10, type: 'sample',
    item: secret, evidence: 'fields ' + secret, index: '0', fragment: secret, opening: i === 36 ? 2 : null,
  }));
  return { ok: true, json: async () => ({
    events, calls: [{ function: secret, item: secret, assembled: secret, fragments: 1, event: 2 }],
    report: { outcome: 'fail', capture: { point: 'client-input' }, events: 40, bytes: 400, gaps: [],
      finding: { rule: 'index.collision', previous: { event: 2 }, at: { event: 37 } } },
    share: { markdown: 'public', case: example, reason: example ? null : 'insufficient evidence' },
  }) };
}

test('the example uses no form data and keyboard jumps cross page boundaries', async () => {
  const { id, requests, view, focus, states } = fixture();
  id('token').value = secret;
  const pending = id('demo_capture').click();
  assert.equal(requests[0].url, '/capture');
  assert.deepEqual(JSON.parse(requests[0].opts.body), { example: 'collision' });
  requests[0].resolve(result());
  await pending;
  const find = label => view().find(n => n.textContent === label);
  assert.ok(find(secret));
  assert.ok(find('fields ' + secret));
  assert.ok(find('Private event fields'));
  assert.equal(view().filter(n => n.tag === 'li').length, 30);
  find('First conflict #37').click();
  assert.equal(focus().id, 'event-37');
  find('Call opening #2').click();
  assert.equal(focus().id, 'event-2');
  assert.ok(find('Summary only · insufficient evidence'));
  assert.equal(find('Download case.json'), undefined);
  id('close_capture').click();
  assert.equal(focus(), id('demo_capture'));
  assert.equal(view().length, 1);
  assert.deepEqual(states, [true, false]);
});

test('cancellation aborts the request and a late result cannot repopulate the dialog', async () => {
  const { id, requests, view } = fixture();
  id('textarea').value = secret;
  const pending = id('start_capture').click();
  assert.equal(JSON.parse(requests[0].opts.body).body, secret);
  id('close_capture').click();
  assert.ok(requests[0].opts.signal.aborted);
  requests[0].resolve(result());
  await pending;
  assert.equal(view().length, 1);
  assert.equal(id('capture_status').textContent, '');
});

test('the two downloads match the previews exactly and page exit forgets them', async () => {
  const { id, requests, view, window, downloads } = fixture();
  id('token').value = secret;
  const pending = id('demo_capture').click();
  const example = { schema: 'oat.case/1', events: [] };
  requests[0].resolve(result(example));
  await pending;
  for (const [file, text] of [['case.json', JSON.stringify(example, null, 2) + '\n'], ['report.md', 'public']]) {
    const find = label => view().find(n => n.textContent === label);
    assert.ok(find(text));
    find('Download ' + file).click();
    assert.equal(await downloads.at(-1).text(), text);
  }
  window.emit('pagehide');
  assert.equal(id('token').value, '');
  assert.equal(view().length, 1);
});

test('server errors are shown as text without opening a timeline', async () => {
  const { id, requests, view } = fixture();
  const pending = id('start_capture').click();
  requests[0].resolve({ ok: false, json: async () => ({ error: secret }) });
  await pending;
  assert.equal(id('capture_status').textContent, secret);
  assert.equal(view().length, 1);
});

test('event pages, additional calls and capture gaps remain reachable', async () => {
  const { id, requests, view, focus } = fixture();
  const request = id('demo_capture').click();
  const data = await result().json();
  data.report.gaps = ['sequence_gap'];
  data.calls = Array.from({ length: 31 }, () => data.calls[0]);
  requests[0].resolve({ ok: true, json: async () => data });
  await request;
  const find = label => view().find(n => n.textContent === label);
  assert.ok(find('Evidence limits · sequence gap'));
  find('Next').click();
  assert.equal(focus().id, 'event-31');
  find('Previous').click();
  assert.equal(focus().id, 'event-1');
  find('Show more calls').click();
  assert.equal(find('Show more calls'), undefined);
  assert.equal(view().filter(n => n.textContent === 'Opening #2').length, 31);
});

test('a failed fetch shows a warning without exposing the underlying error', async () => {
  const { id, requests, view } = fixture();
  const request = id('start_capture').click();
  requests[0].reject(new Error(secret));
  await request;
  assert.match(id('capture_status').textContent, /Check before retrying/);
  assert.equal(view().length, 1);
});
