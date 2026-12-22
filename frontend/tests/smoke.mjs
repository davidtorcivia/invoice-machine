/**
 * End-to-end smoke test: drives a running instance with headless Chromium.
 *
 * A passing `svelte-check` and `vite build` only prove the compiler accepted the
 * source. They cannot see a component that renders nothing, a reactive value
 * that stops updating, or a Content Security Policy that blocks the app from
 * booting at all. That last one actually happened: the build was green while
 * every non-Cloudflare deployment served a blank page.
 *
 * Deliberately dependency-free. It speaks the Chrome DevTools Protocol over a
 * WebSocket using only Node built-ins, so it adds nothing to the install and
 * runs against any Chromium already on the machine.
 *
 * Usage:
 *   npm run test:smoke                     # against http://localhost:8080
 *   BASE=http://localhost:18097 npm run test:smoke
 *   CHROME=/path/to/chrome npm run test:smoke
 *
 * The target instance must be running and must have no user yet, or have the
 * credentials below. It creates its own account and data, so point it at a
 * throwaway instance, never at production.
 */
import { spawn } from 'node:child_process';
import { existsSync, readdirSync } from 'node:fs';
import { setTimeout as sleep } from 'node:timers/promises';

const BASE = process.env.BASE || 'http://localhost:8080';
const USERNAME = process.env.SMOKE_USER || 'smoketest';
const PASSWORD = process.env.SMOKE_PASSWORD || 'Str0ngPass1';
const DEBUG_PORT = Number(process.env.CDP_PORT || 9223);

const CHROME_CANDIDATES = [
  process.env.CHROME,
  process.env.CHROME_PATH,
  '/usr/bin/google-chrome',
  '/usr/bin/google-chrome-stable',
  '/usr/bin/chromium',
  '/usr/bin/chromium-browser',
  // Playwright's cached download, if the machine happens to have one.
  ...playwrightChromiums(),
].filter(Boolean);

function playwrightChromiums() {
  const root = `${process.env.HOME || ''}/.cache/ms-playwright`;
  try {
    return readdirSync(root)
      .filter((entry) => entry.startsWith('chromium-'))
      .sort()
      .reverse()
      .map((entry) => `${root}/${entry}/chrome-linux64/chrome`);
  } catch {
    return [];
  }
}

const chromePath = CHROME_CANDIDATES.find((p) => existsSync(p));
if (!chromePath) {
  console.error('No Chromium binary found. Set CHROME=/path/to/chrome.');
  console.error('Tried:\n  ' + CHROME_CANDIDATES.join('\n  '));
  process.exit(2);
}

// ---------------------------------------------------------------- seed data

async function api(method, path, body, cookies) {
  const res = await fetch(BASE + path, {
    method,
    headers: {
      'Content-Type': 'application/json',
      ...(cookies ? { Cookie: cookies.header, 'X-CSRF-Token': cookies.csrf } : {}),
    },
    body: body === undefined ? undefined : JSON.stringify(body),
    redirect: 'manual',
  });
  const setCookie = res.headers.getSetCookie?.() || [];
  const text = await res.text();
  let json = null;
  try {
    json = text ? JSON.parse(text) : null;
  } catch {
    /* non-JSON bodies are fine here */
  }
  return { status: res.status, json, setCookie };
}

function parseCookies(setCookie, previous) {
  const jar = { ...(previous?.jar || {}) };
  for (const line of setCookie) {
    const [pair] = line.split(';');
    const idx = pair.indexOf('=');
    jar[pair.slice(0, idx).trim()] = pair.slice(idx + 1).trim();
  }
  return {
    jar,
    header: Object.entries(jar)
      .map(([k, v]) => `${k}=${v}`)
      .join('; '),
    csrf: jar.csrf_token,
  };
}

async function seed() {
  let cookies = parseCookies([]);
  const setup = await api('POST', '/api/auth/setup', {
    username: USERNAME,
    password: PASSWORD,
  });
  cookies = parseCookies(setup.setCookie, cookies);

  if (setup.status !== 200) {
    const login = await api('POST', '/api/auth/login', {
      username: USERNAME,
      password: PASSWORD,
    });
    if (login.status !== 200) {
      throw new Error(
        `cannot authenticate against ${BASE}: setup ${setup.status}, login ${login.status}`,
      );
    }
    cookies = parseCookies(login.setCookie, cookies);
  }

  const client = await api(
    'POST',
    '/api/clients',
    { name: 'Smoke Client', email: 'smoke@example.test', city: 'Portland' },
    cookies,
  );
  const clientId = client.json?.id;

  const invoice = await api(
    'POST',
    '/api/invoices',
    {
      client_id: clientId,
      items: [
        { description: 'Consulting', quantity: 10, unit_price: 150 },
        { description: 'Hosting', quantity: 1, unit_price: 250 },
      ],
    },
    cookies,
  );
  const invoiceId = invoice.json?.id;

  await api('PUT', `/api/invoices/${invoiceId}`, { status: 'sent' }, cookies);
  // A partial payment gives the UI a derived balance to render, which is the
  // most sensitive thing to a reactivity regression.
  await api(
    'POST',
    `/api/invoices/${invoiceId}/payments`,
    { amount: 800, method: 'bank_transfer', reference: 'TX-77' },
    cookies,
  );
  const quote = await api(
    'POST',
    '/api/invoices',
    {
      client_id: clientId,
      document_type: 'quote',
      items: [{ description: 'Design', quantity: 1, unit_price: 900 }],
    },
    cookies,
  );

  await api('PUT', `/api/invoices/${quote.json?.id}`, { status: 'sent' }, cookies);
  // Links are only made for an address clients could open; the page itself does not care.
  await api('PUT', '/api/profile', { app_base_url: 'https://invoices.example.test' }, cookies);
  const link = await api('POST', `/api/invoices/${quote.json?.id}/client-link`, {}, cookies);
  const clientPage = new URL(link.json?.url).pathname;

  // Enable SMTP so the recurring modal's auto-email option becomes reachable.
  await api(
    'PUT',
    '/api/settings/smtp',
    {
      smtp_enabled: true,
      smtp_host: 'smtp.example.test',
      smtp_from_email: 'billing@example.test',
    },
    cookies,
  );

  // A second invoice for a second client, to move between.
  const other = await api(
    'POST',
    '/api/clients',
    { name: 'Second Client', email: 'second@example.test' },
    cookies,
  );
  const otherClientId = other.json?.id;
  const otherInvoice = await api(
    'POST',
    '/api/invoices',
    { client_id: otherClientId, items: [{ description: 'Editing', quantity: 1, unit_price: 420 }] },
    cookies,
  );
  const otherInvoiceId = otherInvoice.json?.id;
  await api('PUT', `/api/invoices/${otherInvoiceId}`, { status: 'sent' }, cookies);

  return { invoiceId, clientId, clientPage, otherClientId, otherInvoiceId };
}

// ------------------------------------------------------------------- driver

const chrome = spawn(
  chromePath,
  [
    '--headless=new',
    `--remote-debugging-port=${DEBUG_PORT}`,
    '--no-sandbox',
    '--disable-gpu',
    '--disable-dev-shm-usage',
    `--user-data-dir=/tmp/invoice-machine-smoke-${process.pid}`,
    'about:blank',
  ],
  { stdio: ['ignore', 'ignore', 'pipe'] },
);
let chromeStderr = '';
chrome.stderr.on('data', (chunk) => (chromeStderr += chunk));
let chromeExit = null;
chrome.on('exit', (code, signal) => (chromeExit = { code, signal }));
process.on('exit', () => chrome.kill());

// Cold CI runners can take well over ten seconds to start Chromium.
async function connect() {
  for (let i = 0; i < 120; i++) {
    if (chromeExit) {
      throw new Error(
        `Chromium exited (${JSON.stringify(chromeExit)}) before exposing a port:\n${chromeStderr}`,
      );
    }
    try {
      const res = await fetch(`http://localhost:${DEBUG_PORT}/json/version`);
      return (await res.json()).webSocketDebuggerUrl;
    } catch {
      await sleep(250);
    }
  }
  throw new Error(`Chromium did not expose a debugging port in 30s:\n${chromeStderr}`);
}

const ws = new WebSocket(await connect());
await new Promise((resolve, reject) => {
  ws.onopen = resolve;
  ws.onerror = reject;
});

let messageId = 0;
const pending = new Map();
const events = [];
ws.onmessage = (m) => {
  const msg = JSON.parse(m.data);
  if (msg.id && pending.has(msg.id)) {
    pending.get(msg.id)(msg.result);
    pending.delete(msg.id);
  } else if (msg.method) {
    events.push(msg);
  }
};
const send = (method, params = {}, sessionId) =>
  new Promise((resolve) => {
    const id = ++messageId;
    pending.set(id, resolve);
    ws.send(JSON.stringify({ id, method, params, sessionId }));
  });

const { targetId } = await send('Target.createTarget', { url: 'about:blank' });
const { sessionId } = await send('Target.attachToTarget', { targetId, flatten: true });
await send('Runtime.enable', {}, sessionId);
await send('Log.enable', {}, sessionId);
await send('Page.enable', {}, sessionId);

const problems = [];
function drainEvents() {
  for (const event of events.splice(0)) {
    if (event.method === 'Runtime.exceptionThrown') {
      const details = event.params.exceptionDetails;
      problems.push(`exception: ${details.exception?.description || details.text}`);
    }
    if (event.method === 'Log.entryAdded' && event.params.entry.level === 'error') {
      const text = event.params.entry.text;
      const expected =
        // The auth probe runs before login.
        /401|Failed to load resource/.test(text) ||
        // The unsaved-changes guard works correctly; Chrome refuses to show its
        // confirm() because a scripted navigation carries no user gesture.
        /beforeunload|unsaved changes/i.test(text);
      if (!expected) problems.push(`console: ${text}`);
    }
  }
}

const evaluate = async (expression) =>
  (await send('Runtime.evaluate', { expression, returnByValue: true, awaitPromise: true }, sessionId))
    ?.result?.value;

async function goto(path) {
  await send('Page.navigate', { url: BASE + path }, sessionId);
  await sleep(1800);
  drainEvents();
}

const results = [];
function check(label, ok, detail = '') {
  results.push({ label, ok });
  console.log(`  ${ok ? 'ok  ' : 'FAIL'}  ${label}${detail ? ` -> ${detail}` : ''}`);
}

// ------------------------------------------------------------------- checks

const { invoiceId, clientId, clientPage, otherClientId, otherInvoiceId } = await seed();
console.log(`\nDriving ${BASE} with ${chromePath}\n`);

await goto('/login');
check('login page renders', (await evaluate('document.querySelectorAll("input").length')) >= 2);

// Typing through the real setters exercises bind:value the way a user would.
await evaluate(`(() => {
  const set = (el, value) => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value')
      .set.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  };
  const [user, pass] = document.querySelectorAll('input');
  set(user, ${JSON.stringify(USERNAME)});
  set(pass, ${JSON.stringify(PASSWORD)});
  document.querySelector('form').requestSubmit();
})()`);
await sleep(2500);
drainEvents();
check(
  'login leaves /login',
  !(await evaluate('location.pathname')).includes('login'),
  await evaluate('location.pathname'),
);

for (const [path, label, probe] of [
  ['/dashboard', 'dashboard', 'document.body.innerText.length > 200'],
  ['/invoices', 'invoice list', 'document.body.innerText.includes("Smoke Client")'],
  [`/invoices/${invoiceId}`, 'invoice detail', 'document.body.innerText.includes("Balance due")'],
  ['/clients', 'client list', 'document.body.innerText.includes("Smoke Client")'],
  ['/recurring', 'recurring', 'document.body.innerText.length > 100'],
  ['/reports', 'reports', 'document.body.innerText.includes("Export")'],
  ['/settings', 'settings', 'document.body.innerText.includes("Business")'],
  ['/help', 'help', 'document.body.innerText.includes("Recording Payments")'],
  ['/trash', 'trash', 'document.body.innerText.length > 100'],
]) {
  await goto(path);
  check(`${label} renders`, (await evaluate(probe)) === true);
}

// Derived state: 1750 invoiced minus an 800 payment must render as 950 due.
await goto(`/invoices/${invoiceId}`);
const balance = await evaluate(
  `(document.body.innerText.match(/Balance due[\\s\\S]{0,40}/) || [''])[0].replace(/\\s+/g,' ')`,
);
check('derived balance is correct', /950/.test(balance), balance.trim());

// Opening a modal exercises component events and conditional rendering.
const clicked = await evaluate(`(() => {
  const btn = [...document.querySelectorAll('button')]
    .find((b) => /record payment/i.test(b.textContent));
  if (!btn) return false;
  btn.click();
  return true;
})()`);
await sleep(900);
drainEvents();
check(
  'record-payment modal opens',
  clicked === true && (await evaluate('!!document.querySelector("[role=dialog]")')) === true,
);

await goto('/settings');
const controls = await evaluate('document.querySelectorAll("button, summary").length');
check('settings renders its sections', controls > 5, `${controls} controls`);

// Two-way binding round trip. The settings page binds every field into a child
// section component, so this proves the child's edits reach the parent, the
// parent saves them, and they survive a reload. Rendering checks cannot see a
// broken binding: the input still updates on screen while the parent keeps
// stale values and silently saves the wrong thing.
const marker = `Smoke ${Date.now()}`;
const typed = await evaluate(`(async () => {
  // Sections are collapsed by default and render no content until opened, so
  // the toggle itself is part of what is being exercised here.
  const header = [...document.querySelectorAll('button')]
    .find((el) => /business information/i.test(el.textContent));
  if (!header) return 'no Business Information section header';
  if (header.getAttribute('aria-expanded') !== 'true') {
    header.click();
    await new Promise((r) => setTimeout(r, 500));
  }

  const field = document.querySelector('#business-name');
  if (!field) return 'section did not expand (its open binding is broken)';

  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), 'value')
    .set.call(field, ${JSON.stringify(marker)});
  field.dispatchEvent(new Event('input', { bubbles: true }));
  await new Promise((r) => setTimeout(r, 300));

  const save = [...document.querySelectorAll('button')]
    .find((b) => /save/i.test(b.textContent) && !b.disabled);
  if (!save) return 'no enabled save button (parent never saw the edit)';
  save.click();
  return 'saved';
})()`);
await sleep(2200);
drainEvents();
check('settings edit reaches the parent and saves', typed === 'saved', String(typed));

const persisted = await evaluate(
  `fetch('/api/profile').then((r) => r.json()).then((p) => p.business_name)`,
);
check('edited value round-tripped to the server', persisted === marker, String(persisted));

// API keys are created, listed, and revoked entirely inside the settings
// section, which loads them itself. A broken load or create renders an empty
// section that still compiles.
const keyFlow = await evaluate(`(async () => {
  const header = [...document.querySelectorAll('button')]
    .find((el) => /mcp integration/i.test(el.textContent));
  if (!header) return 'no MCP Integration section header';
  if (header.getAttribute('aria-expanded') !== 'true') {
    header.click();
    await new Promise((r) => setTimeout(r, 500));
  }

  const field = [...document.querySelectorAll('input')]
    .find((el) => /key name/i.test(el.placeholder || ''));
  if (!field) return 'no new-key input';
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(field), 'value')
    .set.call(field, 'Smoke key');
  field.dispatchEvent(new Event('input', { bubbles: true }));

  const create = [...document.querySelectorAll('button')].find((b) => /new key/i.test(b.textContent));
  if (!create) return 'no create button';
  create.click();
  await new Promise((r) => setTimeout(r, 1200));

  const shown = [...document.querySelectorAll('input')].some((el) => (el.value || '').startsWith('im_mcp_'));
  const listed = document.body.innerText.includes('Smoke key');
  return shown && listed ? 'created' : \`shown=\${shown} listed=\${listed}\`;
})()`);
await sleep(400);
drainEvents();
check('api key is created and listed', keyFlow === 'created', String(keyFlow));

// Parent-to-child prop flow on the busiest form: the tax settings live in one
// card and the running total that consumes them lives in another, so a broken
// prop shows up as a total that never picks up the rate.
await goto('/invoices/new');
const taxPreview = await evaluate(`(async () => {
  const set = (el, value) => {
    Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value').set.call(el, value);
    el.dispatchEvent(new Event('input', { bubbles: true }));
  };

  const desc = document.querySelector('#item-desc-0');
  const price = document.querySelector('#item-price-0');
  if (!desc || !price) return 'no line item inputs';
  set(desc, 'Smoke line');
  set(price, '200');
  await new Promise((r) => setTimeout(r, 400));

  const taxToggle = [...document.querySelectorAll('input[type=checkbox]')]
    .find((c) => /apply tax|enable tax/i.test(c.closest('label')?.textContent || ''));
  if (!taxToggle) return 'no tax toggle';
  if (!taxToggle.checked) taxToggle.click();
  await new Promise((r) => setTimeout(r, 400));

  const rate = [...document.querySelectorAll('input')]
    .find((i) => /tax-rate|taxRate/.test(i.id || ''));
  if (!rate) return 'no tax rate field after enabling tax';
  set(rate, '10');
  await new Promise((r) => setTimeout(r, 500));

  const totals = (document.body.innerText.match(/Subtotal[\\s\\S]{0,160}/) || [''])[0];
  return totals.replace(/\\s+/g, ' ').trim();
})()`);
drainEvents();
// 200 subtotal at 10% must render a 20.00 tax line and a 220.00 total.
check(
  'tax rate reaches the totals card',
  typeof taxPreview === 'string' &&
    taxPreview.includes('20.00') &&
    taxPreview.includes('220.00'),
  String(taxPreview).slice(0, 120),
);

// Option values are numbers, so a string id preselects nothing and the
// required select renders blank.
await goto(`/invoices/new?client=${clientId}`);
const preselected = await evaluate(`document.querySelector('#client')?.value`);
check('?client= preselects the client', preselected === String(clientId), String(preselected));

// A plain Set in $state is not reactive; mutating one left the bulk bar hidden.
await goto('/invoices');
const bulkBar = await evaluate(`(async () => {
  const box = document.querySelector('tbody input[type=checkbox]');
  if (!box) return 'no row checkbox';
  box.click();
  await new Promise((r) => setTimeout(r, 600));
  return document.body.innerText.includes('1 selected') ? 'shown' : 'bulk bar did not appear';
})()`);
drainEvents();
check('selecting a row shows the bulk action bar', bulkBar === 'shown', String(bulkBar));

// Component callbacks. svelte-check proves a callback prop is wired to a
// declared prop; only clicking proves the child actually invokes it. A missed
// call is a button that does nothing, with no error anywhere.
await goto('/invoices');
const navigated = await evaluate(`(async () => {
  const row = document.querySelector('tbody tr, .invoice-card');
  if (!row) return 'no invoice rows';
  const before = location.pathname;
  row.click();
  await new Promise((r) => setTimeout(r, 1200));
  return location.pathname === before ? 'did not navigate' : location.pathname;
})()`);
drainEvents();
check(
  'invoice row callback navigates to the detail page',
  typeof navigated === 'string' &&
    navigated.startsWith('/invoices/') &&
    /^\d+$/.test(navigated.slice('/invoices/'.length)),
  String(navigated),
);

// Options gated on another endpoint's state. The auto-email toggle reads SMTP
// status, which `GET /api/profile` does not return; sourcing it from there left
// the option permanently hidden however SMTP was configured, with nothing to
// show for it in the UI or the logs.
await goto('/recurring');
const autoEmail = await evaluate(`(async () => {
  const btn = [...document.querySelectorAll('button')]
    .find((b) => /new schedule/i.test(b.textContent));
  if (!btn) return 'no New Schedule button';
  btn.click();
  await new Promise((r) => setTimeout(r, 1200));
  if (!document.querySelector('[role=dialog]')) return 'modal did not open';
  const visible = document.body.innerText.includes('Automatically email invoice');
  const close = [...document.querySelectorAll('[role=dialog] button')]
    .find((b) => /cancel|close/i.test(b.textContent + (b.getAttribute('aria-label') || '')));
  close?.click();
  await new Promise((r) => setTimeout(r, 500));
  return visible ? 'offered' : 'hidden despite SMTP being enabled';
})()`);
drainEvents();
check('auto-email option appears once SMTP is configured', autoEmail === 'offered', String(autoEmail));

// ------------------------------------------------------------------- dialogs

/**
 * A real mouse click at the element's position. element.click() skips hit testing,
 * so it cannot see that something else is painted on top.
 */
async function clickAt(selector) {
  const point = await evaluate(`(() => {
    const el = document.querySelector(${JSON.stringify(selector)});
    if (!el) return null;
    el.scrollIntoView({ block: 'center' });
    const box = el.getBoundingClientRect();
    return { x: box.x + box.width / 2, y: box.y + box.height / 2 };
  })()`);
  if (!point) return false;
  for (const type of ['mousePressed', 'mouseReleased']) {
    await send('Input.dispatchMouseEvent', { type, ...point, button: 'left', clickCount: 1 }, sessionId);
  }
  await sleep(400);
  return true;
}

async function pressKey(key, keyCode) {
  for (const type of ['keyDown', 'keyUp']) {
    await send('Input.dispatchKeyEvent', { type, key, code: key, windowsVirtualKeyCode: keyCode }, sessionId);
  }
  await sleep(600);
}

const clickButton = (label, scope = 'document') => `[...${scope}.querySelectorAll('button')]
  .find((b) => b.textContent.trim().startsWith(${JSON.stringify(label)}))?.click()`;
const setField = `(selector, value) => {
  const el = document.querySelector(selector);
  Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value').set.call(el, value);
  el.dispatchEvent(new Event(el.tagName === 'SELECT' ? 'change' : 'input', { bubbles: true }));
}`;

// The backdrop once painted over the dialog, so clicking a field closed it. Only a
// hard load shows it: a style leaked by /invoices/new hid the bug after a visit there.
await goto('/recurring');
await evaluate(clickButton('New Schedule'));
await sleep(700);
await clickAt('[role=dialog] #name');
const scheduleClick = await evaluate(`document.querySelector('[role=dialog]')
  ? document.activeElement.id : 'the dialog closed'`);
check('clicking a schedule field keeps its dialog open', scheduleClick === 'name', String(scheduleClick));

// The dialog takes Escape before anything inside it, so closing the list lost the form.
await evaluate(`document.querySelector('#item-desc-0').focus()`);
await pressKey('ArrowDown', 40);
const expanded = `document.querySelector('#item-desc-0')?.getAttribute('aria-expanded')`;
const pastLines = await evaluate(expanded);
await pressKey('Escape', 27);
const afterEscape = await evaluate(expanded);
check(
  'Escape closes the past line items, not the dialog around them',
  pastLines === 'true' && afterEscape === 'false',
  `${pastLines}, then ${afterEscape}`,
);
await evaluate(`(${setField})('#name', 'Empty schedule')`);
await evaluate(`(${setField})('#client', '${clientId}')`);
await evaluate(clickButton('Create Schedule'));
await sleep(600);
drainEvents();
check(
  'a schedule without line items is not saved',
  await evaluate(`!!document.querySelector('[role=dialog]') && document.querySelector('.toast')?.innerText.includes('line item')`),
);

await goto(`/invoices/${invoiceId}`);
await evaluate(clickButton('Record payment'));
await sleep(700);
const overlay = await evaluate(`(() => {
  const dialog = document.querySelector('[role=dialog]');
  if (!dialog) return 'not open';
  const box = dialog.getBoundingClientRect();
  const visible = box.top >= 0 && box.bottom <= innerHeight;
  return getComputedStyle(dialog.parentElement).position + (visible ? '' : ', outside the window');
})()`);
check('the record-payment dialog is an overlay', overlay === 'fixed', String(overlay));
// A dialog that disables its focused button drops focus to <body>.
await evaluate('document.activeElement.blur()');
await pressKey('Escape', 27);
check('Escape closes a dialog that lost focus', (await evaluate(`!document.querySelector('[role=dialog]')`)) === true);

// Arrow keys change a focused select at once, so passing over Paid recorded a payment.
await evaluate(`document.querySelector('.status-select').focus()`);
await pressKey('ArrowDown', 40);
const picked = await evaluate(`(async () => {
  const saved = await fetch('/api/invoices/${invoiceId}').then((r) => r.json());
  return saved.status + (document.querySelector('[role=dialog]') ? ', asks first' : ', no dialog');
})()`);
drainEvents();
check('an arrow key on the status asks before marking paid', picked === 'sent, asks first', String(picked));

// The invoice used to save without the unfinished line, and nobody was told.
await goto(`/invoices/new?client=${clientId}`);
const halfFilled = await evaluate(`(async () => {
  const set = ${setField};
  set('#item-desc-0', 'Design work');
  set('#item-price-0', '100');
  ${clickButton('Add Item')};
  await new Promise((r) => setTimeout(r, 300));
  set('#item-desc-1', 'Forgot the price');
  document.querySelector('form').requestSubmit();
  await new Promise((r) => setTimeout(r, 1500));
  return [location.pathname, document.activeElement.id, document.querySelector('.toast')?.innerText].join(' | ');
})()`);
drainEvents();
check(
  'a half-filled line item blocks saving',
  /^\/invoices\/new \| item-price-1 \| .*Line 2/s.test(halfFilled),
  String(halfFilled).replace(/\s+/g, ' '),
);

// A copy starts as a clean form: the client's defaults must not replace what was
// copied, and nothing may exist until the form is submitted.
await goto(`/invoices/${invoiceId}`);
await evaluate(`[...document.querySelectorAll('.page-actions a')].find((a) => a.textContent.trim() === 'Duplicate')?.click()`);
await sleep(1500);
const copied = await evaluate(`(() => {
  const value = (selector) => document.querySelector(selector)?.value;
  return [location.search, value('#client'), value('#item-desc-1'), value('#item-price-1'), value('#invoice-number')].join(' | ');
})()`);
check(
  'Duplicate opens a prefilled new invoice',
  copied === `?from=${invoiceId} | ${clientId} | Hosting | 250.00 | `,
  String(copied),
);

// Enter picks the highlighted past line; it must not submit the form around it.
await evaluate(clickButton('Add Item'));
await sleep(200);
await evaluate(`document.querySelector('#item-desc-2').focus()`);
await send('Input.insertText', { text: 'consult' }, sessionId);
await sleep(1000);
await press('ArrowDown', 'ArrowDown', 40);
await press('Enter', 'Enter', 13);
const reused = await evaluate(`[
  location.pathname,
  document.activeElement.id,
  document.querySelector('#item-desc-2').value,
  document.querySelector('#item-price-2').value,
  document.querySelector('#item-desc-2').getAttribute('aria-expanded'),
].join(' | ')`);
drainEvents();
check(
  'choosing a past line item fills in its price',
  reused === '/invoices/new | item-desc-2 | Consulting | 150.00 | false',
  String(reused),
);

await evaluate(`document.querySelector('form').requestSubmit()`);
await sleep(1500);
const duplicate = await evaluate(`(async () => {
  const saved = await fetch('/api' + location.pathname).then((r) => r.json());
  return [saved.id !== ${invoiceId}, saved.status, saved.items?.length, saved.total, saved.amount_paid].join(' | ');
})()`);
drainEvents();
check('saving the copy creates a separate draft', duplicate === 'true | draft | 3 | 1900.00 | 0', String(duplicate));

// The cards are buttons, which do not inherit the theme's text colour by default.
await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: 'dark' }] }, sessionId);
await send(
  'Emulation.setDeviceMetricsOverride',
  { width: 390, height: 844, deviceScaleFactor: 1, mobile: true },
  sessionId,
);
await goto('/invoices');
const darkText = await evaluate(`(() => {
  const card = document.querySelector('.invoice-card');
  if (!card?.offsetParent) return 'no visible invoice card';
  const texts = [card, ...card.querySelectorAll('*')].filter((el) =>
    [...el.childNodes].some((node) => node.nodeType === 3 && node.textContent.trim()));
  const dark = texts.filter((el) =>
    Math.max(...getComputedStyle(el).color.match(/\\d+/g).slice(0, 3).map(Number)) < 60);
  return dark.length ? 'near-black: ' + dark.map((el) => el.textContent.trim()).join(', ') : 'readable';
})()`);
check('dark mobile invoice cards have readable text', darkText === 'readable', String(darkText).slice(0, 120));
await send('Emulation.clearDeviceMetricsOverride', {}, sessionId);
await send('Emulation.setEmulatedMedia', { features: [] }, sessionId);

// ConfirmModal backs every destructive action, so its cancel path is worth a check.
await goto('/recurring');
const modal = await evaluate(`(async () => {
  const del = [...document.querySelectorAll('button')]
    .find((b) => /delete/i.test(b.title || b.getAttribute('aria-label') || ''));
  if (!del) return 'no schedules to exercise';
  del.click();
  await new Promise((r) => setTimeout(r, 700));
  if (!document.querySelector('[role=dialog]')) return 'delete callback never opened the modal';

  const cancel = [...document.querySelectorAll('[role=dialog] button')]
    .find((b) => /cancel/i.test(b.textContent));
  if (!cancel) return 'modal has no cancel button';
  cancel.click();
  await new Promise((r) => setTimeout(r, 700));
  return document.querySelector('[role=dialog]') ? 'cancel callback did not close it' : 'ok';
})()`);
drainEvents();
check(
  'confirm-modal open and cancel callbacks fire',
  modal === 'ok' || modal === 'no schedules to exercise',
  String(modal),
);

// ------------------------------------------------- needs attention and activity

await goto('/dashboard');
check(
  'an account with nothing to do says so',
  await evaluate(`document.body.innerText.includes('Nothing needs attention')`),
);

// SMTP is off for this, so the reminder fails at once instead of waiting for a mail server.
const attention = await evaluate(`(async () => {
  const csrf = document.cookie.match(/csrf_token=([^;]+)/)[1];
  const call = (method, path, body) => fetch(path, {
    method,
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': decodeURIComponent(csrf) },
    body: JSON.stringify(body),
  }).then((r) => r.json());
  await call('PUT', '/api/settings/smtp', { smtp_enabled: false });
  const late = await call('POST', '/api/invoices', {
    client_id: ${clientId}, issue_date: '2025-01-05', payment_terms_days: 10,
    items: [{ description: 'Late work', quantity: 1, unit_price: 75 }],
  });
  await call('PUT', '/api/invoices/' + late.id, { status: 'sent' });
  return late.id;
})()`);
await goto('/dashboard');
await evaluate(`document.querySelector('button.action').focus()`);
await press('Enter', 'Enter', 13);
const reminder = await evaluate(`document.querySelector('#confirm-modal-message')?.innerText`);
check('a reminder names its recipient before it goes', /smoke@example\.test/.test(reminder), String(reminder));
await press('Enter', 'Enter', 13);
await sleep(1500);
drainEvents();
const afterFailure = await evaluate(
  `document.querySelector('.action').textContent.trim() + ' ' + document.activeElement.dataset.invoice`,
);
check('a failed reminder becomes a retry and keeps the focus', afterFailure === `Retry ${attention}`, String(afterFailure));
await goto(`/invoices/${attention}`);
check(
  'the failure is in the invoice activity',
  await evaluate(`document.querySelector('#activity-list').innerText.includes('Reminder failed: SMTP is not enabled')`),
);

// ------------------------------------------------------- lists and navigation

/** Real key events: a synthetic one does not activate the focused control. */
async function press(key, code, keyCode) {
  const event = { key, code, windowsVirtualKeyCode: keyCode, text: key === 'Enter' ? '\r' : undefined };
  await send('Input.dispatchKeyEvent', { type: 'keyDown', ...event }, sessionId);
  await send('Input.dispatchKeyEvent', { type: 'keyUp', ...event }, sessionId);
  await sleep(500);
}

const pickStatus = `(value) => {
  const select = document.querySelector('#status-filter');
  select.value = value;
  select.dispatchEvent(new Event('change', { bubbles: true }));
}`;

// A slow response to an earlier filter must not replace the newer one's rows.
await goto('/invoices');
const staleList = await evaluate(`(async () => {
  const realFetch = window.fetch;
  window.fetch = async (url, init) => {
    if (String(url).includes('status=sent')) await new Promise((r) => setTimeout(r, 1200));
    return realFetch(url, init);
  };
  const pick = ${pickStatus};
  pick('sent');
  await new Promise((r) => setTimeout(r, 100));
  pick('cancelled');
  await new Promise((r) => setTimeout(r, 2200));
  return location.search + ' ' + document.querySelectorAll('tbody tr').length + ' rows';
})()`);
drainEvents();
check('a slow earlier filter is ignored', staleList === '?status=cancelled 0 rows', String(staleList));

const cleared = await evaluate(`(async () => {
  document.querySelector('.sidebar a[href="/invoices"]').click();
  await new Promise((r) => setTimeout(r, 1200));
  return document.querySelector('#status-filter').value + location.search;
})()`);
drainEvents();
check('the sidebar link clears the filters', cleared === '', String(cleared));

const failedLoad = await evaluate(`(async () => {
  window.fetch = async () => new Response('{"detail":"boom"}', {
    status: 500, headers: { 'Content-Type': 'application/json' },
  });
  (${pickStatus})('draft');
  await new Promise((r) => setTimeout(r, 800));
  return document.querySelector('.page-content').innerText;
})()`);
drainEvents();
check(
  'a failed load offers a retry, not an empty account',
  /Retry/.test(failedLoad) && !/Create your first|No invoices/.test(failedLoad),
);

// Enter on a card's Delete button used to bubble and open the client instead.
await goto('/clients');
await evaluate(`document.querySelector('.client-card button[title="Delete"]').focus()`);
await press('Enter', 'Enter', 13);
drainEvents();
check(
  'Enter on a client card Delete button asks to confirm',
  (await evaluate(`location.pathname + !!document.querySelector('[role=dialog]')`)) === '/clientstrue',
);

// Unstyled buttons must take the theme's text colour, not the browser's black.
await send('Emulation.setEmulatedMedia', { features: [{ name: 'prefers-color-scheme', value: 'dark' }] }, sessionId);
const buttonColor = await evaluate(`(() => {
  const button = document.body.appendChild(document.createElement('button'));
  const same = getComputedStyle(button).color === getComputedStyle(document.body).color;
  button.remove();
  return same;
})()`);
check('buttons follow the dark theme text colour', buttonColor === true);
await send('Emulation.setEmulatedMedia', { features: [] }, sessionId);

// 768px is still the full-screen menu.
await send(
  'Emulation.setDeviceMetricsOverride',
  { width: 768, height: 1024, deviceScaleFactor: 1, mobile: false },
  sessionId,
);
await goto('/dashboard');
const menuOpen = `document.querySelector('.sidebar').classList.contains('open')`;
const openMenu = `document.querySelector('.mobile-menu').click()`;
check(
  'closed mobile menu takes no tab stops',
  (await evaluate(`getComputedStyle(document.querySelector('.sidebar')).visibility`)) === 'hidden',
);
await evaluate(openMenu);
await sleep(500);
check('opening the menu moves focus into it', await evaluate(`${menuOpen} && document.querySelector('.sidebar').contains(document.activeElement)`));
await press('Escape', 'Escape', 27);
check('Escape closes the mobile menu', (await evaluate(menuOpen)) === false);
await evaluate(openMenu);
await evaluate(`document.querySelector('.sidebar a[href="/clients"]').click()`);
await sleep(1200);
drainEvents();
check(
  'choosing a page closes the mobile menu',
  (await evaluate(`location.pathname + ${menuOpen}`)) === '/clientsfalse',
);
await send('Emulation.clearDeviceMetricsOverride', {}, sessionId);

// ------------------------------------------- one page, one invoice or client

const callApi = `(method, path, body) => fetch(path, {
  method,
  headers: {
    'Content-Type': 'application/json',
    'X-CSRF-Token': decodeURIComponent(document.cookie.match(/csrf_token=([^;]+)/)[1]),
  },
  body: JSON.stringify(body),
}).then((r) => r.json())`;

/** Follow a link inside the app. goto() reloads it, which hides state that outlives a page. */
async function follow(path, wait = 1200) {
  await evaluate(`(() => {
    const link = document.createElement('a');
    link.href = ${JSON.stringify(path)};
    document.querySelector('.page-content').append(link);
    link.click();
  })()`);
  await sleep(wait);
}

/** Hold back the responses to one address until the next reload. */
const slowDown = (path, ms) => evaluate(`(() => {
  const next = window.fetch;
  window.fetch = async (url, init) => {
    const response = await next(url, init);
    if (String(url) === ${JSON.stringify(path)}) await new Promise((r) => setTimeout(r, ${ms}));
    return response;
  };
})()`);

const dialogText = `document.querySelector('[role=dialog]')?.innerText`;

// SvelteKit keeps the page component from one invoice to the next. The dialog stayed open
// over the other invoice, and Send mailed that one to this one's client.
for (const label of ['Send Email', 'Record payment', 'Delete']) {
  await goto(`/invoices/${invoiceId}`);
  await follow(`/invoices/${otherInvoiceId}`);
  await evaluate(clickButton(label));
  await sleep(800);
  const opened = await evaluate(dialogText);
  await evaluate('history.back()');
  await sleep(1200);
  drainEvents();
  const left = await evaluate(`[location.pathname, ${dialogText}].join(' ')`);
  check(
    `the ${label} dialog closes when Back changes the invoice`,
    !!opened && left === `/invoices/${invoiceId} `,
    opened ? String(left).replace(/\s+/g, ' ').slice(0, 120) : 'the dialog never opened',
  );
}
await evaluate(clickButton('Record payment'));
await sleep(500);
check(
  'a dialog opened after Back is about the invoice on screen',
  (await evaluate(`document.querySelector('#payment-amount')?.value`)) === '950.00',
);

await goto(`/clients/${clientId}`);
await follow(`/clients/${otherClientId}`);
await evaluate(clickButton('Delete Client'));
await sleep(500);
await evaluate('history.back()');
await sleep(1200);
check(
  'the delete dialog closes when Back changes the client',
  (await evaluate(`[location.pathname, ${dialogText}].join(' ')`)) === `/clients/${clientId} `,
);

// A slow answer for the invoice just left was shown under the next one's address.
await goto('/invoices');
await slowDown(`/api/invoices/${invoiceId}`, 1500);
await follow(`/invoices/${invoiceId}`, 200);
await follow(`/invoices/${otherInvoiceId}`, 2200);
const lateLoad = await evaluate(`(async () => {
  const saved = await fetch('/api' + location.pathname).then((r) => r.json());
  return document.querySelector('.page-header h1')?.innerText.includes(saved.invoice_number);
})()`);
drainEvents();
check('a late response does not show another invoice', lateLoad === true);

await goto(`/invoices/${attention}`);
await slowDown(`/api/invoices/${attention}/email-preview`, 1500);
await evaluate(clickButton('Send reminder'));
await follow(`/invoices/${invoiceId}`, 2500);
const lateReminder = await evaluate(dialogText);
check('a late reminder dialog does not open on another invoice', lateReminder === undefined, lateReminder);

// A save that finishes after the user left took them back to the invoice they had left.
await goto(`/invoices/${otherInvoiceId}`);
await follow(`/invoices/${invoiceId}/edit`);
await slowDown(`/api/invoices/${invoiceId}`, 1500);
await evaluate(clickButton('Save Changes'));
await sleep(200);
await evaluate('history.back()');
await sleep(2500);
const afterSave = await evaluate('location.pathname');
drainEvents();
check('a late save does not leave the page the user is on', afterSave === `/invoices/${otherInvoiceId}`, afterSave);

// The panel is given two quotes to follow up, because neither can be made a week old here,
// and a payment for a trashed invoice, which has no page to open.
await goto('/invoices');
await slowDown(`/api/invoices/${invoiceId}/email-preview`, 1500);
await evaluate(`(() => {
  const real = window.fetch;
  const json = (body) => new Response(JSON.stringify(body), { headers: { 'Content-Type': 'application/json' } });
  const waiting = (id) => ({
    invoice_id: id, invoice_number: 'Q-' + id, document_type: 'quote', client_name: 'Client ' + id,
    amount: '10.00', currency_code: 'USD', kind: 'quote_no_response', action: 'follow_up', reason: 'Sent 9 days ago',
  });
  const refused = { recipient: 'second@example.test', refused: ['ap@example.test'] };
  window.fetch = async (url, init) => {
    if (String(url).endsWith('/analytics/attention')) {
      return json({
        total: 3,
        items: [
          waiting(${invoiceId}),
          waiting(${otherInvoiceId}),
          { ...waiting(0), kind: 'payment_unrecorded', action: 'open', in_trash: true },
        ],
      });
    }
    if (String(url).endsWith('/send-email')) {
      window.sent = url + ' to ' + JSON.parse(init.body).recipient_email;
      return json({ success: true, ...refused });
    }
    if (window.sent && String(url).endsWith('/events')) {
      return json([{ id: 1, type: 'emailed', detail: refused, created_at: '2026-01-02T10:00:00' }]);
    }
    return real(url, init);
  };
})()`);
await follow('/dashboard');
const trashed = await evaluate(`(() => {
  const row = document.querySelector('.action[data-invoice="0"]').closest('li');
  return [...row.querySelectorAll('a')].map((a) => a.getAttribute('href')).join(' ');
})()`);
check('a payment for a trashed invoice leads to the trash', trashed === '/trash /trash', trashed);
const followUp = (id) => evaluate(`document.querySelector('.action[data-invoice="${id}"]').click()`);
await followUp(invoiceId);
await sleep(300);
await pressKey('Escape', 27);
await followUp(otherInvoiceId);
await sleep(2200);
await evaluate(clickButton('Send Email', `document.querySelector('[role=dialog]')`));
await sleep(500);
const target = await evaluate('window.sent');
check(
  'a late preview does not change who an open email goes to',
  target === `/api/invoices/${otherInvoiceId}/send-email to second@example.test`,
  String(target),
);
const refusal = /Emailed to second@example\.test, but the mail server refused ap@example\.test/;
const refusedToast = await evaluate(`document.querySelector('.toast')?.innerText`);
check('a refused address is named after sending', refusal.test(refusedToast), String(refusedToast));
await follow(`/invoices/${otherInvoiceId}`);
check(
  'a refused address is named in the activity',
  refusal.test(await evaluate(`document.querySelector('#activity-list')?.innerText`)),
);
await evaluate(clickButton('Send Email'));
await sleep(700);
drainEvents();
const refusedNotice = await evaluate(`document.querySelector('.already-sent')?.innerText`);
check(
  'a refused address is named before sending again',
  /Already sent to second@example\.test .*refused ap@example\.test/s.test(refusedNotice),
  String(refusedNotice).trim(),
);

// ----------------------------------------------------------- settings and notes

// The rates convert into the old currency, so the server drops them. The page kept them
// and saved them again as rates into the new one.
await goto('/settings');
await evaluate(`(${callApi})('PUT', '/api/settings/fx-rates', { rates: { EUR: '1.08' } })`);
await evaluate(`(${callApi})('PUT', '/api/profile', { default_notes: 'Thank you.' })`);
await goto('/settings');
const rates = await evaluate(`(async () => {
  const wait = (ms) => new Promise((r) => setTimeout(r, ms));
  const open = async (title) => {
    const header = [...document.querySelectorAll('button')].find((el) => el.textContent.includes(title));
    if (header.getAttribute('aria-expanded') !== 'true') header.click();
    await wait(400);
  };
  const save = async () => {
    [...document.querySelectorAll('button')].find((b) => /^save/i.test(b.textContent.trim()) && !b.disabled).click();
    await wait(1500);
  };
  const set = ${setField};
  await open('Invoice Defaults');
  await open('Exchange rates');
  set('#default-currency', 'GBP');
  await wait(200);
  await save();
  set('#fx-currency', 'CAD');
  set('#fx-rate', '0.57');
  await wait(200);
  ${clickButton('Add')};
  await wait(200);
  await save();
  return JSON.stringify(await fetch('/api/settings/fx-rates').then((r) => r.json()));
})()`);
drainEvents();
check(
  'a new default currency does not keep the old rates',
  rates === '{"base_currency_code":"GBP","rates":{"CAD":"0.57"}}',
  String(rates),
);

// Leaving the notes out makes the PDF and the client page print the default ones.
await goto(`/invoices/new?client=${otherClientId}`);
const removedNotes = await evaluate(`(async () => {
  const set = ${setField};
  set('#item-desc-0', 'No notes');
  set('#item-price-0', '10');
  document.querySelector('.default-notes-header button').click();
  await new Promise((r) => setTimeout(r, 300));
  document.querySelector('form').requestSubmit();
  await new Promise((r) => setTimeout(r, 1500));
  return JSON.stringify((await fetch('/api' + location.pathname).then((r) => r.json())).notes);
})()`);
check('removed default notes are saved as removed', removedNotes === '""', String(removedNotes));
await goto(`/invoices/${invoiceId}/edit`);
check(
  'the edit form shows the default notes an invoice without its own prints',
  await evaluate(`document.querySelector('.default-notes-content')?.innerText.includes('Thank you.')`),
);
// Settings may arrive after the form. They replaced what had been typed by then.
await goto('/invoices');
await slowDown('/api/profile', 1500);
await follow(`/invoices/${invoiceId}/edit`, 800);
await evaluate(`(${setField})('textarea[aria-label=Notes]', 'Typed early')`);
await sleep(1800);
const typedNotes = await evaluate(`document.querySelector('textarea[aria-label=Notes]')?.value`);
drainEvents();
check('late default notes do not replace typed ones', typedNotes === 'Typed early', String(typedNotes));

// Phones: one long word must not make the page scroll sideways.
await send(
  'Emulation.setDeviceMetricsOverride',
  { width: 390, height: 844, deviceScaleFactor: 1, mobile: false },
  sessionId,
);
const tooWide = 'document.documentElement.scrollWidth - innerWidth';
await evaluate(`(${callApi})('PUT', '/api/invoices/${otherInvoiceId}', { notes: 'https://example.test/' + 'x'.repeat(90) })`);
await goto(`/invoices/${otherInvoiceId}`);
const wideNotes = await evaluate(tooWide);
check('a long link in the notes fits a phone', wideNotes <= 0, `${wideNotes}px too wide`);
await evaluate(`(() => {
  const real = window.fetch;
  window.fetch = async (url, init) => String(url).endsWith('/email-preview')
    ? new Response(JSON.stringify({ subject: 'Invoice', body: 'https://example.test/pay/' + 'x'.repeat(90) }), {
        headers: { 'Content-Type': 'application/json' },
      })
    : real(url, init);
})()`);
await follow('/settings/email-templates', 2500);
drainEvents();
const widePreview = await evaluate(`document.querySelector('.preview-body') ? ${tooWide} : 'no preview'`);
check('a long link in the email preview fits a phone', widePreview <= 0, `${widePreview}px too wide`);
await send('Emulation.clearDeviceMetricsOverride', {}, sessionId);

// The client page has its own, stricter Content Security Policy, which could block its form.
await goto(clientPage);
await evaluate(`document.querySelector('#name').value = 'Smoke Client'`);
await evaluate(`document.querySelector('form[action$="/accept"] button').click()`);
await sleep(1000);
const accepted = await evaluate(`document.querySelector('.status')?.textContent`);
check('a client can accept a quote on its page', accepted?.includes('Accepted by Smoke Client'), accepted);

drainEvents();
console.log('');
if (problems.length) {
  console.log(`${problems.length} console error(s) or exception(s):`);
  for (const problem of [...new Set(problems)].slice(0, 15)) {
    console.log('  ' + problem.slice(0, 240));
  }
} else {
  console.log('No console errors or uncaught exceptions.');
}

const failed = results.filter((r) => !r.ok).length;
console.log(`\n${results.length - failed}/${results.length} checks passed\n`);
chrome.kill();
process.exit(failed === 0 && problems.length === 0 ? 0 : 1);
