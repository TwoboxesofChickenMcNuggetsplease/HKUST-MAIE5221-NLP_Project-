#!/usr/bin/env node
'use strict';

// Browser -> independent workbench HTTP server -> harness -> test-only transport.
// This check can only start its own fixture, never point at a live workbench.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { createHash } = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');

const ROOT = path.resolve(__dirname, '..');
const FIXTURE = path.join(ROOT, 'tests', 'macp', 'unit', 'live_generic_browser_fixture.py');
const QUESTION = 'Write a tactile wayfinding guide for a community library.\r\n' +
  'Use both Braille and raised lettering; cover the entrance, service desk, and accessible restroom. Deliver one HTML file.';
const PLANNER_TEXT = 'Acceptance checklist: use Braille and raised lettering at the entrance, ' +
  'service desk, and accessible restroom. Deliver one HTML file.';
const HTML_NOTICE = 'This reply contains HTML. The workbench does not preview it. Only the final candidate is downloadable.';
const ROLES = ['Planner', 'Producer', 'Reviewer', 'Integrator'];
const FINAL_NAME = 'tactile-library.html';

function browserRuntime() {
  const bundled = path.join(os.homedir(), '.cache', 'codex-runtimes', 'codex-primary-runtime',
    'dependencies', 'node', 'node_modules', 'playwright');
  const modulePath = process.env.MIDTEST_PLAYWRIGHT_MODULE || (fs.existsSync(bundled) ? bundled : 'playwright');
  const { chromium } = require(modulePath);
  const candidates = [process.env.ProgramFiles, process.env['ProgramFiles(x86)'], process.env.LOCALAPPDATA]
    .filter(Boolean)
    .flatMap(root => [path.join(root, 'Google', 'Chrome', 'Application', 'chrome.exe'),
      path.join(root, 'Microsoft', 'Edge', 'Application', 'msedge.exe')]);
  candidates.push('/usr/bin/google-chrome', '/usr/bin/chromium', chromium.executablePath());
  const executablePath = process.env.MIDTEST_CHROME_PATH || candidates.find(file => fs.existsSync(file));
  assert(executablePath && fs.statSync(executablePath).isFile(), 'Set MIDTEST_CHROME_PATH to a Chromium executable');
  return { chromium, executablePath };
}

function fixtureEnvironment() {
  const allowed = new Set(['path', 'systemroot', 'systemdrive', 'windir', 'comspec', 'userprofile',
    'appdata', 'localappdata', 'temp', 'tmp', 'tmpdir', 'lang', 'lc_all', 'home', 'ld_library_path']);
  const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => allowed.has(key.toLowerCase())));
  return { ...env, PYTHONPATH: path.join(ROOT, 'src'), PYTHONIOENCODING: 'utf-8', PYTHONDONTWRITEBYTECODE: '1' };
}

function startFixture() {
  const child = spawn(process.env.MIDTEST_PYTHON || 'python', ['-u', FIXTURE], {
    cwd: ROOT, env: fixtureEnvironment(), windowsHide: true, stdio: ['pipe', 'pipe', 'pipe'],
  });
  // Drain stderr, but don't print arbitrary child-process output.
  child.stderr.resume();
  const ready = new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Offline fixture did not announce its loopback port')), 12000);
    child.once('error', error => { clearTimeout(timer); reject(error); });
    child.once('close', code => { clearTimeout(timer); reject(new Error(`Offline fixture exited (${code})`)); });
    readline.createInterface({ input: child.stdout }).on('line', line => {
      const match = /^http:\/\/127\.0\.0\.1:(\d{1,5})$/.exec(line.trim());
      if (!match) return;
      clearTimeout(timer);
      const port = Number(match[1]);
      if (port <= 1023 || port > 65535 || (port >= 8770 && port <= 8773)) {
        reject(new Error('Offline browser check requires a separate ephemeral port'));
      } else {
        resolve(match[0]);
      }
    });
  });
  return { child, ready };
}

async function stopFixture(child) {
  if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
  await new Promise((resolve, reject) => {
    const fallback = setTimeout(() => child.kill(), 1200);
    const timeout = setTimeout(() => reject(new Error('Offline fixture did not stop')), 5000);
    child.once('close', () => { clearTimeout(fallback); clearTimeout(timeout); resolve(); });
    child.stdin.on('error', () => {});
    child.stdin.end();
  });
}

async function exercise(browser, origin) {
  const context = await browser.newContext({ acceptDownloads: true, serviceWorkers: 'block' });
  try {
    const offOrigin = [];
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      offOrigin.push(new URL(route.request().url()).origin);
      return route.abort('blockedbyclient');
    });
    const page = await context.newPage();
    page.setDefaultTimeout(12000);
    const pageErrors = [];
    const requests = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    page.on('request', request => requests.push(request));

    const pageResponse = await page.goto(origin, { waitUntil: 'domcontentloaded' });
    assert.equal(pageResponse.status(), 200);
    const question = page.locator('#question');
    const downloadLink = page.locator('#download');
    assert.equal(await downloadLink.isVisible(), false, 'No final download may appear before running');
    await question.evaluate((field, input) => {
      const clipboardData = new DataTransfer();
      clipboardData.setData('text/plain', input);
      field.dispatchEvent(new ClipboardEvent('paste', { clipboardData, bubbles: true, cancelable: true }));
    }, QUESTION);
    assert.equal(await question.inputValue(), QUESTION.replace('\r\n', '\n'));

    const [start] = await Promise.all([
      page.waitForResponse(response => new URL(response.url()).pathname === '/api/runs' &&
        response.request().method() === 'POST'),
      page.waitForFunction(() => document.querySelector('#stages [data-status="running"]') &&
        !document.querySelector('#download').getAttribute('href')),
      page.locator('#run-button').click(),
    ]);
    assert(start.ok(), `Start failed (${start.status()})`);
    const requestBody = start.request().postDataJSON();
    assert.deepEqual(Object.keys(requestBody).sort(), ['question', 'run_id']);
    assert.equal(requestBody.question, QUESTION, 'Question must be submitted unchanged');
    const initial = await start.json();
    const id = initial.run_id;
    assert.match(id, /^[0-9a-f]{32}$/, 'Expected an opaque run ID');
    assert.equal(requestBody.run_id, id, 'Status tracking must use the submitted run ID');
    const runRoute = `/api/runs/${id}`;

    await page.locator('#run-status[data-status="succeeded"]').waitFor({ state: 'visible' });
    await downloadLink.waitFor({ state: 'visible' });
    assert(requests.some(request => request.method() === 'GET' && new URL(request.url()).pathname === runRoute),
      'Browser should poll actual run state');

    const snapshotResponse = await page.request.get(origin + runRoute);
    assert(snapshotResponse.ok(), 'Run snapshot should remain readable');
    const snapshot = await snapshotResponse.json();
    assert.equal(snapshot.status, 'succeeded');
    assert.equal(snapshot.mode, 'offline');
    assert.equal(await page.locator('#run-mode').textContent(), 'Offline mock · not verified against HKGAI');
    assert.deepEqual(snapshot.stages.map(stage => stage.role.toLowerCase()), ROLES.map(role => role.toLowerCase()));
    const replyIds = [];
    for (const stage of snapshot.stages) {
      assert.equal(stage.status, 'succeeded');
      assert.deepEqual(stage.read_reply_ids, replyIds, `${stage.role} must read the prior same-run replies`);
      assert(stage.receipt && typeof stage.receipt === 'object', `${stage.role} must retain a receipt`);
      const replyId = stage.reply.id;
      assert.match(replyId, /^[a-zA-Z0-9_-]+$/);
      assert(!replyIds.includes(replyId), 'Each retained reply must have a distinct ID');
      const card = page.locator(`#stages [data-role="${stage.role}" i][data-status="succeeded"]`);
      assert.equal(await card.count(), 1, `${stage.role} must have its own visible stage state`);
      assert.equal(await card.isVisible(), true);
      const evidence = await card.textContent();
      for (const displayedId of [...replyIds, replyId]) {
        assert(evidence.includes(displayedId), `${stage.role} card must display its reply and handoff IDs`);
      }
      replyIds.push(replyId);
    }

    const final = snapshot.artifact;
    assert.equal(final.source_reply_id, replyIds.at(-1), 'Only the Integrator reply is the final source');
    assert.equal(final.filename, FINAL_NAME);
    assert.equal(final.download_url, `${runRoute}/download`);
    assert.equal(await downloadLink.getAttribute('href'), final.download_url);
    assert.equal(await page.locator(`a[href="${final.download_url}"]`).count(), 1);
    assert.equal(await page.locator('#stages a[download], #stages a[href$="/download"]').count(), 0);
    const planner = page.locator('#stages [data-role="planner"]');
    await planner.locator('summary').click();
    assert.equal(snapshot.stages[0].reply.text, PLANNER_TEXT);
    assert.equal(await planner.locator('pre').textContent(), PLANNER_TEXT,
      'The workbench must show stage replies as plain text');
    const integrator = page.locator('#stages [data-role="integrator"]');
    await integrator.locator('summary').click();
    assert.equal(await integrator.locator('pre').textContent(), HTML_NOTICE);
    assert.equal(await page.locator('#stages script, #stages iframe, #stages object, #stages embed').count(), 0,
      'Opening phase details must not mount any generated HTML');

    const attachment = await page.request.head(origin + final.download_url);
    assert(attachment.ok());
    const headers = attachment.headers();
    assert.match(headers['content-type'], /^application\/octet-stream\b/i);
    assert.match(headers['content-disposition'], /^attachment\b/i);
    assert(headers['content-disposition'].includes(FINAL_NAME));
    assert.equal(headers['x-content-type-options'], 'nosniff');
    const [download] = await Promise.all([page.waitForEvent('download'), downloadLink.click()]);
    assert.equal(download.suggestedFilename(), FINAL_NAME);
    assert.equal(await download.failure(), null);
    const bytes = fs.readFileSync(await download.path());
    assert.equal(bytes.length, final.bytes);
    assert.equal(createHash('sha256').update(bytes).digest('hex'), final.sha256);
    assert.match(bytes.toString('utf8'), /Tactile Library Guide/);
    assert.match(bytes.toString('utf8'), /<script>window\.__liveGenericCandidateRan = true;<\/script>/);

    assert.equal(await page.evaluate(() => typeof window.__liveGenericCandidateRan), 'undefined',
      'Downloaded HTML must remain inert in the workbench');
    assert.equal(page.frames().length, 1, 'No generated HTML frame may execute');
    assert.equal(new URL(page.url()).origin, origin, 'Downloading must not navigate away');

    await page.reload({ waitUntil: 'domcontentloaded' });
    await page.locator('#run-status[data-status="succeeded"]').waitFor({ state: 'visible' });
    assert.equal(await downloadLink.getAttribute('href'), final.download_url,
      'Reload must read the same run without submitting a second time');
    assert.deepEqual(pageErrors, []);
    assert.deepEqual(offOrigin, [], 'Browser must never talk to the model backend or any external origin');
    const posts = requests.filter(request => request.method() === 'POST');
    assert.deepEqual(posts.map(request => new URL(request.url()).pathname), ['/api/runs']);
    assert(!(await posts[0].headerValue('authorization')), 'No course credential belongs in the browser');
  } finally {
    await context.close();
  }
}

async function main() {
  const { chromium, executablePath } = browserRuntime();
  const { child, ready } = startFixture();
  try {
    const origin = await ready;
    const browser = await chromium.launch({ executablePath, headless: true, env: fixtureEnvironment() });
    try {
      await exercise(browser, origin);
      console.log('Offline browser check passed: staged handoffs, Integrator-only attachment, inert HTML. No HKGAI calls.');
    } finally {
      await browser.close();
    }
  } finally {
    await stopFixture(child);
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
