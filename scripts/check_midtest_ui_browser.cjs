#!/usr/bin/env node
'use strict';

// Real browser -> same-origin proxy -> Mid Test host. Only the model transport
// is a deterministic offline mock; no browser API responses are stubbed.
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const readline = require('node:readline');

const ROOT = path.resolve(__dirname, '..');
const API = '/v1/midtest/';
const ROSTERS = {
  software: ['lead', 'dev', 'qa', 'release'],
  newsroom: ['chief_editor', 'reporter', 'fact_checker', 'editor'],
  fund: ['fund_manager', 'research', 'risk', 'marketing'],
};
const OFFLINE_REPLY = 'Offline mock: which acceptance criterion should the group check?';

function progress(stage) {
  if (process.env.MIDTEST_BROWSER_DEBUG === '1') console.error(`Mid Test browser: ${stage}`);
}

function bootstrapEnv() {
  // Let the subprocesses start without inheriting model credentials or proxies.
  const allowed = new Set(['path', 'systemroot', 'systemdrive', 'windir', 'comspec', 'userprofile',
    'appdata', 'localappdata', 'programdata', 'programfiles', 'programfiles(x86)', 'temp', 'tmp',
    'tmpdir', 'lang', 'lc_all', 'home', 'ld_library_path', 'display', 'xauthority', 'xdg_runtime_dir']);
  return Object.fromEntries(Object.entries(process.env).filter(([key]) => allowed.has(key.toLowerCase())));
}

function runtimePath(name) {
  const value = process.env[name];
  if (!value) return null;
  assert(path.isAbsolute(value) && fs.existsSync(value), `${name} must be an existing absolute path`);
  return value;
}

function browserRuntime() {
  const bundled = path.join(os.homedir(), '.cache', 'codex-runtimes', 'codex-primary-runtime',
    'dependencies', 'node', 'node_modules', 'playwright');
  const override = runtimePath('MIDTEST_PLAYWRIGHT_MODULE');
  let modulePath = override || (fs.existsSync(bundled) && bundled);
  if (!modulePath) {
    try {
      modulePath = require.resolve('playwright');
    } catch (error) {
      if (error.code !== 'MODULE_NOT_FOUND') throw error;
      throw new Error('Playwright not installed; set MIDTEST_PLAYWRIGHT_MODULE to an installed package.');
    }
  }
  const { chromium } = require(modulePath);
  const candidates = [process.env.ProgramFiles, process.env['ProgramFiles(x86)'], process.env.LOCALAPPDATA]
    .filter(Boolean)
    .flatMap(root => [path.join(root, 'Google', 'Chrome', 'Application', 'chrome.exe'),
      path.join(root, 'Microsoft', 'Edge', 'Application', 'msedge.exe')]);
  candidates.push('/usr/bin/google-chrome', '/usr/bin/chromium',
    '/Applications/Google Chrome.app/Contents/MacOS/Google Chrome', chromium.executablePath());
  const executablePath = runtimePath('MIDTEST_CHROME_PATH') || candidates.find(file => fs.existsSync(file));
  assert(executablePath && fs.statSync(executablePath).isFile(),
    'Chromium not installed; set MIDTEST_CHROME_PATH to a Chrome/Chromium executable.');
  return { chromium, executablePath };
}

function service(children, label, args, readOrigin) {
  const child = spawn(process.env.MIDTEST_PYTHON || 'python', args, {
    cwd: ROOT, windowsHide: true, stdio: ['ignore', 'pipe', 'pipe'],
    env: { ...bootstrapEnv(), PYTHONPATH: path.join(ROOT, 'src'), PYTHONIOENCODING: 'utf-8' },
  });
  children.push(child);
  return new Promise((resolve, reject) => {
    const diagnostics = [];
    let pending = true;
    const finish = (error, origin) => {
      if (!pending) return;
      pending = false;
      clearTimeout(timer);
      if (error) reject(error);
      else resolve(origin);
    };
    const timer = setTimeout(() => {
      finish(new Error(`${label} did not announce its loopback port. ${diagnostics.join(' ')}`));
    }, 15000);
    for (const stream of [child.stdout, child.stderr]) {
      readline.createInterface({ input: stream }).on('line', line => {
        if (!pending) return;
        diagnostics.push(line.slice(0, 240));
        if (diagnostics.length > 4) diagnostics.shift();
        try {
          const origin = readOrigin(line);
          if (origin) {
            assert.match(origin, /^http:\/\/127\.0\.0\.1:[1-9]\d{0,4}$/);
            finish(null, origin);
          }
        } catch (error) {
          finish(error);
        }
      });
    }
    child.once('error', error => finish(new Error(`${label}: ${error.message}`)));
    child.once('close', code => finish(new Error(`${label} exited (${code}). ${diagnostics.join(' ')}`)));
  });
}

async function stopService(child) {
  if (!child.pid || child.exitCode !== null || child.signalCode !== null) return;
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Could not stop a test server.')), 5000);
    child.once('exit', () => { clearTimeout(timer); resolve(); });
    child.kill('SIGKILL');
  });
}

function responseFor(page, origin, method, route) {
  return page.waitForResponse(response => {
    const url = new URL(response.url());
    return url.origin === origin && url.pathname === API + route && response.request().method() === method;
  });
}

async function apiData(response) {
  const route = new URL(response.url()).pathname;
  assert.equal(response.status(), 200, `${route} must respond with HTTP 200`);
  assert(!(await response.request().headerValue('authorization')), `${route} exposed browser authorization`);
  const payload = await response.json();
  assert(payload && typeof payload.data === 'object', `${route} must return its API data envelope`);
  return payload.data;
}

function identified(page, attribute, id) {
  assert.equal(typeof id, 'string', `Missing ${attribute}`);
  assert.match(id, /^[a-z0-9_-]+$/i);
  return page.locator(`[${attribute}="${id}"]`);
}

async function showMessage(page, message) {
  const body = identified(page, 'data-message-id', message.message_id).locator('.message__body');
  await body.waitFor({ state: 'visible' });
  assert.equal(await body.innerText(), message.text, 'Rendered text must match the API response');
}

async function exercise(browser, origin, scenario) {
  const context = await browser.newContext({
    serviceWorkers: 'block', acceptDownloads: false, viewport: { width: 1440, height: 900 },
  });
  try {
    const blocked = [];
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      blocked.push(new URL(route.request().url()).origin);
      return route.abort('blockedbyclient');
    });
    const page = await context.newPage();
    page.setDefaultTimeout(9000);
    const pageErrors = [];
    page.on('pageerror', error => pageErrors.push(error.message));
    const posts = [];
    page.on('request', request => {
      if (request.method() === 'POST') posts.push(new URL(request.url()).pathname);
    });

    const [config, document] = await Promise.all([
      responseFor(page, origin, 'GET', 'provider-config'), page.goto(origin, { waitUntil: 'domcontentloaded' }),
    ]);
    assert.equal(document?.status(), 200);
    assert.equal(config.status(), 409, 'The offline provider must not expose configurable settings');
    assert.equal((await config.json()).error, 'provider_configuration_disabled');
    progress('page and provider configuration loaded');

    const groupName = `Browser acceptance: ${scenario}`;
    await page.locator('#new-group-btn').click();
    await page.locator('#new-group-name').fill(groupName);
    const [created] = await Promise.all([
      responseFor(page, origin, 'POST', 'groups'), page.locator('#new-group-form button[type="submit"]').click(),
    ]);
    const group = await apiData(created);
    assert.equal(group.name, groupName);
    assert(group.group_id, 'The host must return a group ID');
    const roles = ROSTERS[scenario];
    assert.deepEqual(Object.keys(group.roles).sort(), [...roles].sort());
    await page.getByRole('heading', { name: groupName, exact: true }).waitFor();
    await page.locator('#timeline').getByText('Write the first question', { exact: true }).waitFor();
    const selector = page.locator('#target-role');
    assert.deepEqual(await selector.locator('option').evaluateAll(items => items.map(item => item.value)), roles);
    assert.equal(await selector.inputValue(), roles[0]);
    assert(await selector.isDisabled(), 'The initial target is the group lead');
    progress('group created and roles loaded');

    const question = 'Which acceptance criterion should the group verify first?';
    await page.locator('#composer-input').fill(question);
    const [asked] = await Promise.all([
      responseFor(page, origin, 'POST', 'questions'), page.locator('#send-btn').click(),
    ]);
    const turn = await apiData(asked);
    const sent = asked.request().postDataJSON();
    assert.deepEqual([sent.group_id, sent.role, sent.text], [group.group_id, roles[0], question]);
    assert(sent.idempotency_key, 'The question must carry an idempotency key');
    assert.equal(turn.input.text, question);
    assert.equal(turn.provider, 'b-mock');
    assert.equal(turn.reply.role, roles[0]);
    assert.equal(turn.reply.text, OFFLINE_REPLY);
    assert.deepEqual([turn.receipt.transport, turn.receipt.http_status], ['httpx_mock', 200]);
    await showMessage(page, turn.input);
    await showMessage(page, turn.reply);
    progress('question round trip matched');

    const artifactId = turn.artifacts[0].artifact_id;
    await identified(page, 'data-message-id', turn.reply.message_id)
      .getByRole('button', { name: `Artifact · ${turn.artifacts[0].name}` }).waitFor();
    const artifact = identified(page.locator('#artifact-list'), 'data-artifact-id', artifactId);
    const [loaded] = await Promise.all([
      responseFor(page, origin, 'GET', 'artifact'), artifact.getByRole('button', { name: 'Load text' }).click(),
    ]);
    const artifactData = await apiData(loaded);
    assert.equal(artifactData.artifact_id, artifactId);
    assert.equal(artifactData.message_id, turn.reply.message_id);
    assert.equal(artifactData.text, question);
    await artifact.getByText('View text', { exact: true }).click();
    await artifact.locator('pre').waitFor({ state: 'visible' });
    assert.equal(await artifact.locator('pre').innerText(), question);

    await identified(page, 'data-message-id', turn.reply.message_id)
      .getByRole('button', { name: 'Follow up' }).click();
    const answer = 'The HTTP response and its displayed text must match.';
    await page.locator('#composer-input').fill(answer);
    const [answered] = await Promise.all([
      responseFor(page, origin, 'POST', 'answers'), page.locator('#send-btn').click(),
    ]);
    const followUp = await apiData(answered);
    const followUpBody = answered.request().postDataJSON();
    assert.deepEqual([followUpBody.group_id, followUpBody.reply_to, followUpBody.text],
      [group.group_id, turn.reply.message_id, answer]);
    assert(followUpBody.idempotency_key && followUpBody.idempotency_key !== sent.idempotency_key);
    assert.equal(followUp.reply.role, roles[0]);
    assert.equal(followUp.reply.text, OFFLINE_REPLY);
    await showMessage(page, followUp.input);
    await showMessage(page, followUp.reply);
    progress('artifact and follow-up matched');

    const second = 'What should we record as evidence for the next check?';
    await selector.selectOption(roles[1]);
    await page.locator('#composer-input').fill(second);
    const [askedNext] = await Promise.all([
      responseFor(page, origin, 'POST', 'questions'), page.locator('#send-btn').click(),
    ]);
    const secondTurn = await apiData(askedNext);
    const secondBody = askedNext.request().postDataJSON();
    assert.deepEqual([secondBody.group_id, secondBody.role, secondBody.text], [group.group_id, roles[1], second]);
    assert(secondBody.idempotency_key && ![sent.idempotency_key, followUpBody.idempotency_key]
      .includes(secondBody.idempotency_key));
    assert.equal(secondTurn.reply.role, roles[1]);
    assert.equal(secondTurn.reply.text, OFFLINE_REPLY);
    await showMessage(page, secondTurn.input);
    await showMessage(page, secondTurn.reply);
    progress('second question used the selected role');

    const [historyResponse, receiptsResponse] = await Promise.all([
      responseFor(page, origin, 'GET', 'history'), responseFor(page, origin, 'GET', 'receipts'),
      page.reload({ waitUntil: 'domcontentloaded' }),
    ]);
    const history = await apiData(historyResponse);
    const turns = [turn, followUp, secondTurn];
    const messages = turns.flatMap(item => [item.input, item.reply]);
    assert.equal(history.group_id, group.group_id);
    assert.deepEqual(history.messages.map(message => message.message_id), messages.map(message => message.message_id));
    for (const message of messages) await showMessage(page, message);
    const receipts = await apiData(receiptsResponse);
    assert.equal(receipts.group_id, group.group_id);
    assert.deepEqual(receipts.receipts.map(({ receipt }) => [receipt.request_id, receipt.target_role, receipt.transport]),
      turns.map(item => [item.receipt.request_id, item.reply.role, 'httpx_mock']));
    await page.locator('#tab-receipts').click();
    const receiptList = page.locator('#receipt-list');
    for (const { receipt } of receipts.receipts) {
      const card = identified(receiptList, 'data-receipt-id', receipt.request_id);
      await card.locator(`.message__role.role-${receipt.target_role}`).waitFor({ state: 'visible' });
    }
    await page.locator('#receipt-role-filter').selectOption(roles[1]);
    await identified(receiptList, 'data-receipt-id', secondTurn.receipt.request_id).waitFor({ state: 'visible' });
    assert.equal(await receiptList.locator('.receipt-card').count(), 1);
    assert.deepEqual(posts, ['groups', 'questions', 'answers', 'questions'].map(route => API + route),
      'Reload must not replay a send');
    assert.deepEqual(blocked, [], 'The workbench attempted requests outside its loopback origin');
    assert.deepEqual(pageErrors, [], 'Unexpected browser JavaScript errors');
    progress('reloaded history and role-filtered receipts matched');
  } finally {
    await context.close();
  }
}

async function main() {
  const args = process.argv.slice(2);
  const scenario = args[0] || 'software';
  assert(args.length <= 1 && Object.hasOwn(ROSTERS, scenario),
    'Usage: node scripts/check_midtest_ui_browser.cjs [software|newsroom|fund]');
  const { chromium, executablePath } = browserRuntime();
  const tempRoot = fs.realpathSync(os.tmpdir());
  const scratch = fs.mkdtempSync(path.join(tempRoot, 'macp-midtest-browser-'));
  const state = path.join(scratch, 'state');
  const children = [];
  let browser;
  try {
    const upstream = await service(children, 'Mid Test backend', [
      '-m', 'macp.workspace.midtest', 'serve', '--provider', 'b-mock', '--port', '0', '--state', state,
      ...(scenario === 'software' ? [] : ['--scenario', scenario]),
    ], line => {
      if (!line.startsWith('{')) return null;
      const announcement = JSON.parse(line);
      assert.equal(announcement.provider, 'b-mock');
      assert.equal(announcement.hkgai, 'not_run');
      return announcement.api;
    });
    progress('backend listening');
    const origin = await service(children, 'Mid Test UI proxy', [
      path.join(ROOT, 'scripts', 'midtest_ui_server.py'), '--state', state, '--port', '0', '--upstream', upstream,
    ], line => /^Pixel Software Works: (http:\/\/127\.0\.0\.1:\d+)\//.exec(line)?.[1]);
    progress('proxy listening');
    browser = await chromium.launch({
      executablePath, headless: true, chromiumSandbox: true, env: bootstrapEnv(), timeout: 15000,
      args: ['--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1', '--disable-background-networking',
        '--disable-component-update', '--dns-prefetch-disable', '--no-proxy-server'],
    });
    progress('isolated Chromium started');
    await exercise(browser, origin, scenario);
  } finally {
    try {
      if (browser) await browser.close();
    } finally {
      for (const child of children.reverse()) await stopService(child);
      const target = fs.realpathSync(scratch);
      assert.equal(path.dirname(target), tempRoot);
      assert(path.basename(target).startsWith('macp-midtest-browser-'));
      fs.rmSync(target, { recursive: true, force: true, maxRetries: 4 });
    }
  }
  console.log(`PASS ${scenario}: browser created a group, sent two questions and a follow-up, and displayed the replies, artifact, reloaded history, and filtered receipts (b-mock; no external model call).`);
}

main().catch(error => {
  console.error(`FAIL Mid Test browser acceptance: ${error.message}`);
  process.exitCode = 1;
});
