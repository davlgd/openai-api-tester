// Private content stays in text nodes. Only the server's structural preview can be downloaded.
const field = id => document.getElementById(id);
const PAGE = 30;

function node(tag, label = '', name = '') {
  const part = document.createElement(tag);
  part.textContent = label;
  if (name) part.className = name;
  return part;
}

function action(label, handle) {
  const button = node('button', label, 'secondary-button');
  button.type = 'button';
  button.addEventListener('click', handle);
  return button;
}

function preview(title, filename, content) {
  const section = node('details');
  const save = action('Download ' + filename, () => {
    const url = URL.createObjectURL(new Blob([content], { type: 'application/octet-stream' }));
    const link = node('a');
    link.download = filename;
    link.href = url;
    link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  });
  section.append(node('summary', title), node('pre', content), save);
  return section;
}

function eventView(event, report, jump) {
  const element = node('li');
  element.tabIndex = -1;
  element.id = 'event-' + event.event;
  const finding = report.finding;
  if (event.event === finding?.at.event) element.className = 'conflict';
  if (event.event === finding?.previous.event) element.className = 'earlier';
  const position = '#' + event.event + ' · bytes [' + event.start + ', ' + event.end + ')';
  element.append(node('small', position), node('h4', event.type || 'Unknown event'));
  const detail = [];
  if (event.index !== '') detail.push('Index ' + event.index);
  if (event.item) detail.push('Item ' + event.item);
  if (event.function) detail.push('Function ' + event.function);
  if (detail.length) element.append(node('p', detail.join(' · ')));
  if (event.fragment) element.append(node('pre', event.fragment));
  if (event.evidence) {
    const fields = node('details');
    fields.open = Boolean(element.className);
    fields.append(node('summary', 'Private event fields'), node('pre', event.evidence));
    element.append(fields);
  }
  if (event.opening) element.append(jump(event.opening, 'Call opening'));
  return element;
}

function showTimeline({ report, events, calls, share }) {
  const root = field('timeline');
  const ledger = node('ol');
  const pages = node('nav');
  pages.setAttribute('aria-label', 'Event pages');
  function page(first, focus = null) {
    const end = Math.min(first + PAGE, events.length);
    ledger.replaceChildren(...events.slice(first, end).map(event => eventView(event, report, jump)));
    pages.replaceChildren();
    if (first) pages.append(action('Previous', () => page(first - PAGE, first - PAGE + 1)));
    if (end) pages.append(node('span', (first + 1) + '–' + end + ' of ' + events.length));
    if (end < events.length) pages.append(action('Next', () => page(end, end + 1)));
    if (focus !== null) field('event-' + focus).focus();
  }
  function jump(number, label) {
    return action(label + ' #' + number, () => page(Math.floor((number - 1) / PAGE) * PAGE, number));
  }

  const context = report.capture;
  root.append(node('p', [context.point, 'start ' + context.start, 'end ' + context.end,
    report.bytes + ' bytes'].join(' · ')));
  if (report.finding) {
    const finding = report.finding;
    const block = node('section', '', 'capture-finding');
    const actions = node('div', '', 'capture-actions');
    actions.append(jump(finding.previous.event, 'Earlier evidence'), jump(finding.at.event, 'First conflict'));
    block.append(node('h3', finding.rule), node('p', finding.observed), node('p', finding.next_check), actions);
    root.append(block);
  }
  if (report.gaps.length) {
    root.append(node('p', 'Evidence limits · ' + report.gaps.map(v => v.replaceAll('_', ' ')).join(', ')));
  }

  const assembled = node('details');
  assembled.append(node('summary', 'Calls grouped by first opening (' + calls.length + ')'));
  // Bound initial rendering even on a recording with thousands of calls.
  let count = 0;
  const more = action('Show more calls', appendCalls);
  function appendCalls() {
    more.remove();
    for (const call of calls.slice(count, count + PAGE)) {
      const row = node('section');
      row.append(node('h4', call.function || 'Unnamed function'), node('p',
        'Response ' + call.attempt + ' · Index ' + call.index + ' · Item ' + call.item +
        ' · ' + call.fragments + ' fragments'), node('pre', call.assembled),
        jump(call.event, 'Opening'));
      assembled.append(row);
      count++;
    }
    if (count < calls.length) assembled.append(more);
  }
  appendCalls();
  if (calls.length) root.append(assembled);

  const sharePanel = node('section', '', 'capture-share');
  sharePanel.append(node('h3', 'Review before sharing'),
    node('p', 'Only the files below are prepared for export. The timeline contains private data.'),
    preview('Markdown report', 'report.md', share.markdown));
  if (share.case) {
    sharePanel.append(preview('Synthetic case', 'case.json', JSON.stringify(share.case, null, 2) + '\n'));
  } else {
    sharePanel.append(node('p', 'Summary only · ' + share.reason));
  }
  root.append(sharePanel, node('h3', 'Events in arrival order'), pages, ledger);
  page(0);
}

export function bindCapture({ canSend, eligible, updateRequestUrl, setSending, clear }) {
  const dialog = field('capture_dialog');
  const close = field('close_capture');
  const status = field('capture_status');
  let active = null;
  let opener = null;
  function discard() {
    active?.abort();
    active = null;
    field('timeline').replaceChildren();
    status.textContent = '';
    setSending(false);
  }
  dialog.addEventListener('close', () => {
    discard();
    opener?.focus();
    opener = null;
  });
  close.addEventListener('click', () => dialog.close());
  window.addEventListener('pagehide', () => {
    if (dialog.open) dialog.close();
    discard();
    clear();
  });

  async function begin(demo) {
    if (active || (!demo && (!canSend() || !eligible()))) return;
    updateRequestUrl();
    const payload = demo ? { example: 'collision' } : {
      url: field('actual_url').value, token: field('token').value,
      body: document.querySelector('#main-form textarea[name="body"]').value,
    };
    const controller = new AbortController();
    active = controller;
    opener = field(demo ? 'demo_capture' : 'start_capture');
    setSending(true);
    status.textContent = demo ? 'Loading the synthetic example…' : 'Waiting for the event stream…';
    close.textContent = 'Cancel capture';
    dialog.showModal();
    try {
      const reply = await fetch('/capture', {
        method: 'POST', signal: controller.signal, cache: 'no-store', redirect: 'error',
        headers: { 'Content-Type': 'application/json', 'HX-Request': 'true' },
        body: JSON.stringify(payload),
      });
      const result = await reply.json();
      if (active !== controller || !dialog.open) return;
      if (!reply.ok) {
        status.textContent = result.error || 'Capture failed.';
        return;
      }
      status.textContent = (demo ? 'Synthetic example · ' : '') +
        result.report.outcome + ' · ' + result.report.events + ' events';
      showTimeline(result);
    } catch {
      if (active === controller) status.textContent = 'Capture interrupted. Check before retrying.';
    } finally {
      if (active === controller) close.textContent = 'Close and discard';
    }
  }
  field('demo_capture').addEventListener('click', () => begin(true));
  field('start_capture').addEventListener('click', () => begin(false));
}
