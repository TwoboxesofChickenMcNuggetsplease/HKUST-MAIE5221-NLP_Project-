#!/usr/bin/env node
'use strict';

// Inspect generated HTML in a new, sandboxed browser, never as Node code and
// never against an existing browser profile. The route is entirely in memory.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const ORIGIN = 'https://midtest.invalid';
const BOOKING = `${ORIGIN}/booking.html`;
const DASHBOARD = `${ORIGIN}/dashboard.html`;
const SLIDES = `${ORIGIN}/slides.html`;
const STORE = 'midtest.booking.v1';
const FIRST = '2026-11-20';
const SECOND = '2026-11-21';
const OUTSIDE = '2026-11-22';
const EMPTY = '2026-11-23';
const CSP = [
  "default-src 'none'", "script-src 'unsafe-inline'", "style-src 'unsafe-inline'",
  'img-src data:', 'font-src data:', "connect-src 'none'", "form-action 'none'",
  "base-uri 'none'", "frame-ancestors 'none'", "object-src 'none'",
].join('; ');

function readHtml(filename) {
  const stat = fs.lstatSync(filename);
  assert(stat.isFile() && stat.size > 0 && stat.size <= 1024 * 1024,
    'Expected a regular, nonempty HTML file of at most 1 MiB');
  const html = new TextDecoder('utf-8', { fatal: true }).decode(fs.readFileSync(filename));
  assert(!html.includes('\0'), 'Expected UTF-8 HTML without NUL bytes');
  return html;
}

function trustedAbsoluteOverride(name) {
  const value = process.env[name];
  if (!value) return null;
  assert(path.isAbsolute(value) && fs.existsSync(value), `${name} must be an existing absolute path`);
  return value;
}

function runtime() {
  const override = trustedAbsoluteOverride('MIDTEST_PLAYWRIGHT_MODULE');
  const profile = process.env.USERPROFILE || process.env.HOME;
  const bundled = profile && path.join(profile, '.cache', 'codex-runtimes', 'codex-primary-runtime',
    'dependencies', 'node', 'node_modules', 'playwright');
  let installed = null;
  if (!override && !(bundled && fs.existsSync(bundled))) {
    try {
      installed = require.resolve('playwright');
    } catch (error) {
      if (error.code !== 'MODULE_NOT_FOUND') throw error;
    }
  }
  const playwright = override || (bundled && fs.existsSync(bundled) && bundled) || installed;
  assert(playwright, 'Playwright is not installed; set MIDTEST_PLAYWRIGHT_MODULE to a preinstalled package');
  const { chromium } = require(playwright);
  const roots = [process.env.ProgramFiles, process.env['ProgramFiles(x86)'], process.env.LOCALAPPDATA]
    .filter(Boolean);
  const candidates = roots.flatMap(root => [path.join(root, 'Google', 'Chrome', 'Application', 'chrome.exe'),
    path.join(root, 'Microsoft', 'Edge', 'Application', 'msedge.exe')]);
  if (process.platform === 'linux') candidates.push('/usr/bin/google-chrome', '/usr/bin/chromium');
  if (process.platform === 'darwin') {
    candidates.push('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');
  }
  const chrome = trustedAbsoluteOverride('MIDTEST_CHROME_PATH')
    || [...candidates, chromium.executablePath()].find(file => path.isAbsolute(file) && fs.existsSync(file));
  assert(chrome && fs.statSync(chrome).isFile(), 'No installed Chromium found; set MIDTEST_CHROME_PATH');
  return { chromium, chrome };
}

function browserEnv() {
  // Only process bootstrap variables; never forward provider keys or inherited proxies.
  const allowed = new Set(['path', 'systemroot', 'systemdrive', 'windir', 'comspec', 'userprofile',
    'appdata', 'localappdata', 'programdata', 'programfiles', 'programfiles(x86)', 'temp', 'tmp',
    'tmpdir', 'lang', 'lc_all', 'home']);
  return Object.fromEntries(Object.entries(process.env).filter(([key]) => allowed.has(key.toLowerCase())));
}

function within(promise, ms, message) {
  let timeout;
  const deadline = new Promise((_, reject) => { timeout = setTimeout(() => reject(new Error(message)), ms); });
  return Promise.race([promise, deadline]).finally(() => clearTimeout(timeout));
}

async function open(page, url) {
  const response = await page.goto(url, { waitUntil: 'domcontentloaded' });
  assert.equal(response && response.status(), 200, 'Expected the synthetic offline document');
}

async function records(page) {
  const value = await page.evaluate(key => window.localStorage.getItem(key), STORE);
  if (value === null) return [];
  assert(value.length < 65536, 'Unexpected amount of booking storage for the small fixture');
  const rows = JSON.parse(value);
  assert(Array.isArray(rows), `${STORE} must contain a JSON array`);
  const ids = new Set();
  for (const row of rows) {
    assert(row && typeof row === 'object' && (typeof row.id === 'string' || Number.isSafeInteger(row.id)),
      'Every booking needs a stable ID');
    const id = String(row.id);
    assert(id && !ids.has(id), 'Booking IDs must be nonempty and unique');
    ids.add(id);
    assert(['r1', 'r2'].includes(row.roomId) && typeof row.title === 'string', 'Unexpected room or title');
    assert([row.start, row.end].every(item => typeof item === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}$/.test(item)),
      'Booking times must be local ISO timestamps (YYYY-MM-DDTHH:mm)');
    assert(row.start < row.end && ['confirmed', 'cancelled'].includes(row.status), 'Invalid booking range or status');
  }
  return rows;
}

async function fillBooking(page, room, title, date, start, end) {
  await page.getByTestId('room').selectOption(room);
  for (const [field, value] of Object.entries({ title, date, start, end })) {
    await page.getByTestId(field).fill(value);
  }
}

function state(page, value) {
  return page.locator(`[data-testid="status"][data-state="${value}"]`).waitFor({ state: 'visible' });
}

async function addBooking(page, room, title, date, start, end) {
  await fillBooking(page, room, title, date, start, end);
  await page.getByTestId('book').click();
  await state(page, 'booked');
  const matching = (await records(page)).filter(row => row.title === title);
  assert.equal(matching.length, 1, `Expected one persisted booking for fixture ${title}`);
  const row = matching[0];
  assert.deepEqual([row.roomId, row.start, row.end, row.status],
    [room, `${date}T${start}`, `${date}T${end}`, 'confirmed']);
  return row;
}

async function bookingRow(page, record) {
  for (const row of await page.getByTestId('booking-row').all()) {
    if (await row.getAttribute('data-booking-id') === String(record.id)) {
      await row.waitFor({ state: 'visible' });
      assert((await row.innerText()).includes(record.title), 'Booking row should show the booking title');
      return row;
    }
  }
  throw new Error(`No visible booking row for fixture ${record.title}`);
}

async function exerciseBooking(page, checks, prepareDashboard) {
  await open(page, BOOKING);
  assert.equal((await records(page)).length, 0, 'A fresh origin must not have fabricated bookings');
  await fillBooking(page, 'r1', 'Mid Test first', FIRST, '09:00', '10:00');
  await page.getByTestId('check').click();
  await state(page, 'available');
  const first = await addBooking(page, 'r1', 'Mid Test first', FIRST, '09:00', '10:00');
  await bookingRow(page, first);
  await page.reload({ waitUntil: 'domcontentloaded' });
  assert.deepEqual(await records(page), [first]);
  await bookingRow(page, first);
  checks.push('available room can be booked and appears after reload');

  await fillBooking(page, 'r1', 'Mid Test conflict', FIRST, '09:30', '10:15');
  await page.getByTestId('check').click();
  await state(page, 'conflict');
  if (await page.getByTestId('book').isEnabled()) {
    await page.getByTestId('book').click();
    await state(page, 'conflict');
  }
  assert.deepEqual(await records(page), [first], 'Overlapping booking must not mutate storage');
  const adjacent = await addBooking(page, 'r1', 'Mid Test adjacent', FIRST, '10:00', '10:30');
  await addBooking(page, 'r2', 'Mid Test other room', FIRST, '09:15', '09:45');
  checks.push('same-room overlap rejected; adjacent times and different rooms allowed');

  await (await bookingRow(page, adjacent)).getByTestId('cancel').click();
  await state(page, 'cancelled');
  const cancelled = (await records(page)).find(row => row.id === adjacent.id);
  assert.deepEqual(cancelled, { ...adjacent, status: 'cancelled' }, 'Cancellation must retain the original record');
  await fillBooking(page, 'r1', 'Mid Test reuse', FIRST, '10:00', '10:30');
  await page.getByTestId('check').click();
  await state(page, 'available');
  checks.push('cancellation retained and releases the slot');

  if (prepareDashboard) {
    await addBooking(page, 'r1', 'Mid Test second day', SECOND, '09:00', '09:30');
    await addBooking(page, 'r2', 'Mid Test outside range', OUTSIDE, '14:00', '15:00');
  } else {
    await addBooking(page, 'r1', 'Mid Test reuse', FIRST, '10:00', '10:30');
    const before = await records(page);
    await page.reload({ waitUntil: 'domcontentloaded' });
    assert.deepEqual(await records(page), before, 'Rebooking and cancellation must both survive a reload');
    checks.push('released slot can be booked again, with cancellation history preserved across reload');
  }
}

async function range(page, start, end) {
  await page.getByTestId('range-start').fill(start);
  await page.getByTestId('range-end').fill(end);
  await page.getByTestId('dashboard-refresh').click();
}

async function metric(page, room, booked, minutes, cancelled, rate) {
  const row = page.locator(`[data-testid="room-metric"][data-room-id="${room}"]`);
  await row.waitFor({ state: 'visible' });
  for (const [key, expected] of Object.entries({ booked, minutes, cancelled, 'cancel-rate': rate })) {
    const raw = await row.getAttribute(`data-${key}`);
    assert(raw && /^\d+(?:\.\d+)?%?$/.test(raw), `${room} ${key} must be numeric`);
    const actual = Number(raw.replace(/%$/, ''));
    const delta = key === 'cancel-rate' ? 0.5 : 0;
    assert(Math.abs(actual - expected) <= delta, `${room} ${key}: ${actual}, expected ${expected}`);
  }
}

async function peaks(page, date, time) {
  const day = page.getByTestId('peak-days');
  const hour = page.getByTestId('peak-times');
  await day.waitFor({ state: 'visible' });
  await hour.waitFor({ state: 'visible' });
  assert((await day.innerText()).includes(date), `Peak dates do not include ${date}`);
  assert((await hour.innerText()).includes(time), `Peak times do not include ${time}`);
}

async function exerciseDashboard(page, checks) {
  await exerciseBooking(page, checks, true);
  const before = await records(page);
  assert.equal(before.length, 5);
  await open(page, DASHBOARD);
  const byId = rows => [...rows].sort((a, b) => String(a.id).localeCompare(String(b.id)));
  assert.deepEqual(byId(await records(page)), byId(before), 'Dashboard modified records from the booking version');
  await range(page, FIRST, SECOND);
  await page.getByTestId('dashboard-chart').first().waitFor({ state: 'visible' });
  await metric(page, 'r1', 2, 90, 1, 100 / 3);
  await metric(page, 'r2', 1, 30, 0, 0);
  await peaks(page, FIRST, '09:00');
  checks.push('dashboard aggregates actual booking records, displays a chart, and computes peaks and cancellation rate');

  await range(page, SECOND, SECOND);
  await metric(page, 'r1', 1, 30, 0, 0);
  await metric(page, 'r2', 0, 0, 0, 0);
  await peaks(page, SECOND, '09:00');
  assert(!(await page.getByTestId('peak-days').innerText()).includes(FIRST), 'Filtered view kept a stale peak date');
  await range(page, EMPTY, EMPTY);
  await metric(page, 'r1', 0, 0, 0, 0);
  await metric(page, 'r2', 0, 0, 0, 0);
  assert(!(await page.getByTestId('peak-days').innerText()).includes(SECOND), 'Empty range kept a stale peak date');
  assert(!(await page.getByTestId('peak-times').innerText()).includes('09:00'), 'Empty range kept a stale peak time');
  assert.deepEqual(byId(await records(page)), byId(before));
  checks.push('date filtering, empty-range metrics, and read-only aggregation work');
}

async function exerciseSlides(page, checks) {
  await open(page, SLIDES);
  const deck = page.locator('[data-slide]');
  const total = await deck.count();
  assert(total >= 2 && total <= 50, 'Expected two to fifty slides with data-slide markers');
  const next = page.getByTestId('slide-next');
  const prev = page.getByTestId('slide-prev');
  const counter = page.getByTestId('slide-index');
  const slideAt = async (index) => {
    const active = page.locator('[data-slide]:not([hidden])');
    await deck.nth(index).waitFor({ state: 'visible' });
    assert.equal(await active.count(), 1, 'Exactly one slide should lack the hidden attribute');
    const visibleCount = await deck.evaluateAll(nodes => nodes.filter(node => {
      const rect = node.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && getComputedStyle(node).visibility !== 'hidden';
    }).length);
    assert.equal(visibleCount, 1, 'Only the active slide should be visibly rendered');
    assert.notEqual((await active.innerText()).trim(), '', 'Active slide needs visible content');
    await counter.waitFor({ state: 'visible' });
    assert.equal(Number((await counter.innerText()).match(/\d+/)?.[0]), index + 1, 'Slide counter is stale');
  };
  await slideAt(0);
  await prev.waitFor({ state: 'visible' });
  if (await prev.isEnabled()) await prev.click();
  await page.keyboard.press('ArrowLeft');
  await slideAt(0);
  await page.keyboard.press('ArrowRight');
  await slideAt(1);
  await page.keyboard.press('ArrowLeft');
  await slideAt(0);
  for (let index = 1; index < total; index += 1) {
    await next.click();
    await slideAt(index);
  }
  if (await next.isEnabled()) await next.click();
  await page.keyboard.press('ArrowRight');
  await slideAt(total - 1);
  await prev.click();
  await slideAt(total - 2);
  checks.push(`all ${total} slides render one at a time; click and keyboard navigation respect deck boundaries`);
}

async function validate(mode, html, checks) {
  const { chromium, chrome } = runtime();
  const browser = await chromium.launch({
    executablePath: chrome, headless: true, chromiumSandbox: true, env: browserEnv(), timeout: 9000,
    args: ['--host-resolver-rules=MAP * ~NOTFOUND', '--disable-background-networking', '--disable-component-update',
      '--dns-prefetch-disable', '--no-proxy-server', '--force-webrtc-ip-handling-policy=disable_non_proxied_udp'],
  });
  try {
    await within((async () => {
      const context = await browser.newContext({
        offline: true, serviceWorkers: 'block', acceptDownloads: false, bypassCSP: false,
        timezoneId: 'Asia/Hong_Kong',
      });
      context.setDefaultTimeout(3000);
      context.setDefaultNavigationTimeout(6000);
      const page = await context.newPage();
      let blocked = 0;
      const pageErrors = [];
      page.on('pageerror', error => { if (pageErrors.length < 3) pageErrors.push(error.message); });
      context.on('page', popup => { blocked += 1; popup.close().catch(() => {}); });
      await context.addInitScript(() => {
        // This offline fixture does not need WebRTC sockets (outside HTTP routing).
        for (const name of ['RTCPeerConnection', 'webkitRTCPeerConnection']) {
          Object.defineProperty(window, name, { value: undefined });
        }
      });
      await context.route('**/*', async (route) => {
        const request = route.request();
        let mainFrame = false;
        if (request.method() === 'GET' && request.isNavigationRequest() && html.has(request.url())) {
          try { mainFrame = request.frame() === page.mainFrame(); } catch { /* Deny unbound navigation. */ }
        }
        if (mainFrame) {
          await route.fulfill({ status: 200, body: html.get(request.url()), headers: {
            'Content-Type': 'text/html; charset=utf-8', 'Content-Security-Policy': CSP,
            'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff',
          } });
        } else {
          blocked += 1;
          await route.abort('blockedbyclient');
        }
      });
      if (typeof context.routeWebSocket === 'function') {
        await context.routeWebSocket('**/*', async socket => { blocked += 1; await socket.close(); });
      }
      if (mode === 'booking') await exerciseBooking(page, checks, false);
      if (mode === 'dashboard') await exerciseDashboard(page, checks);
      if (mode === 'slides') await exerciseSlides(page, checks);
      assert.equal(blocked, 0, 'Self-contained HTML attempted a nonfixture request, socket, or popup');
      assert.equal(pageErrors.length, 0, `Browser JavaScript error: ${pageErrors[0] || ''}`);
      checks.push('fresh sandboxed browser used only intercepted local HTML; no requests continued to a server');
    })(), 35000, 'Timed out while verifying the offline browser fixture');
  } finally {
    await within(browser.close(), 5000, 'Timed out closing the isolated browser');
  }
}

async function main() {
  const [mode, ...files] = process.argv.slice(2);
  const result = { check: 'midtest_browser', mode: mode || null, status: 'failed', checks: [] };
  const start = Date.now();
  const report = () => process.stdout.write(`${JSON.stringify({ ...result, elapsed_ms: Date.now() - start })}\n`);
  const hardDeadline = setTimeout(() => {
    result.error = 'Mid Test browser hard deadline exceeded';
    report();
    process.exit(1);
  }, 55000);
  try {
    const urls = { booking: [BOOKING], dashboard: [BOOKING, DASHBOARD], slides: [SLIDES] };
    assert(Object.hasOwn(urls, mode) && files.length === urls[mode].length,
      'Usage: node scripts/check_midtest_browser.cjs booking <booking.html> | dashboard <booking.html> <dashboard.html> | slides <semiconductor.html>');
    const html = new Map(urls[mode].map((url, index) => [url, readHtml(files[index])]));
    await validate(mode, html, result.checks);
    result.status = 'passed';
  } catch (error) {
    result.error = String(error.message ?? error).split(/\r?\n/).filter(Boolean).slice(0, 3).join(' ').slice(0, 500);
    process.exitCode = 1;
  } finally {
    clearTimeout(hardDeadline);
    report();
  }
}

main();
