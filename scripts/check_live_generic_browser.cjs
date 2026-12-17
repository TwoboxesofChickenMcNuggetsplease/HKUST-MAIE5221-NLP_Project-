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
const FINAL_NAME = 'tactile-library.html';
const HKCHAT = 'https://test-new-api.hkchat.app/v1';
const LEGACY_HKGAI = 'https://api1.hkgai.net/v1';
const COURSE_MODEL = 't2_hkgai-v3_fp8_1m_e7';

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

async function checkLayout(page, name) {
  for (const [device, width] of [['desktop', 1360], ['tablet', 768], ['mobile', 390]]) {
    await page.setViewportSize({width, height: 900});
    await page.evaluate(() => document.fonts.ready);
    assert(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth),
      name + ' overflows at ' + width + 'px');
    if (process.env.MIDTEST_SCREENSHOTS) {
      const output = process.env.MIDTEST_SCREENSHOTS;
      fs.mkdirSync(output, { recursive: true });
      await page.screenshot({ path: path.join(output, name + '-' + device + '.png'), fullPage: true });
    }
  }
  await page.setViewportSize({width: 1360, height: 900});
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

    const examples = page.locator('#examples .example');
    await examples.first().waitFor();
    assert(await examples.count() >= 3);
    await checkLayout(page, 'compose');
    const {examples: presets} = await (await page.request.get(origin + '/api/examples')).json();
    for (const [idx, preset] of presets.entries()) {
      await examples.nth(idx).click();
      assert.equal(await question.inputValue(), preset.question);
      assert.equal(await page.locator('#format').inputValue(), preset.skill.format);
      assert.equal(await page.locator('#skill').inputValue(), preset.skill.content);
    }
    assert(!requests.some(request => request.method() === 'POST'), 'Examples must only populate the editor');
    await page.locator('#clear').click();
    await page.locator('#model-status.ready').waitFor();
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
    assert.deepEqual(Object.keys(requestBody).sort(), ['provider_revision', 'question', 'run_id']);
    assert.match(requestBody.provider_revision, /^[a-f0-9]{32}$/);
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
    assert.equal(snapshot.provider.base_url, HKCHAT);
    assert.equal(snapshot.provider.model, COURSE_MODEL);

    assert.match(await page.locator('#run-mode').textContent(), /Offline mock/);
    assert.equal(snapshot.source, 'auto');
    assert.deepEqual(snapshot.plan.roles.map(role => role.id).sort(), ['access', 'routes']);
    assert.equal(await page.locator('#team .member').count(), snapshot.plan.roles.length);
    for (const role of snapshot.plan.roles) {
      assert((await page.locator('#team').textContent()).includes(role.name));
    }
    assert.equal(await page.locator('#stages .stage').count(), snapshot.stages.length);
    assert.equal(snapshot.stages.filter(stage => stage.kind === 'work').length, 3);
    const replies = new Set();
    for (const stage of snapshot.stages) {
      assert.equal(stage.status, 'succeeded');
      assert(stage.receipt?.request_attempts === 1);
      assert(!replies.has(stage.reply.id));
      replies.add(stage.reply.id);
      const row = page.locator('#stages [data-step="' + stage.id + '"]');
      assert(await row.isVisible());
      assert.equal(await row.getAttribute('data-role'), stage.role);
      assert.equal(await row.getAttribute('data-status'), stage.status);
      const evidence = await row.textContent();
      for (const id of [stage.reply.id, ...stage.read_reply_ids]) assert(evidence.includes(id));
    }
    const revision = snapshot.stages.find(stage => stage.kind === 'revision');
    assert(revision?.replaces);
    const work = snapshot.stages.find(stage => stage.id === revision.replaces);
    assert(revision.read_reply_ids.includes(work.reply.id), 'Revision must see the original output');
    const synthesis = snapshot.stages.find(stage => stage.kind === 'synthesis');
    assert(synthesis.read_reply_ids.includes(revision.reply.id));
    assert(!synthesis.read_reply_ids.includes(work.reply.id), 'Synthesis must use the revised version');
    assert.equal(await page.locator('#messages li').count(), snapshot.messages.length);
    const feedback = snapshot.messages.find(m => m.kind === 'feedback');
    assert(feedback && (await page.locator('#messages').textContent()).includes(feedback.text));
    assert.equal(await page.locator('#answer').textContent(), snapshot.answer);
    await checkLayout(page, 'complete');
    await page.evaluate(() => {
      Object.defineProperty(navigator, 'clipboard', {
        value: { writeText: async text => { window.copiedText = text; } },
      });
    });
    await page.locator('#copy').click();
    assert.equal(await page.evaluate(() => window.copiedText), snapshot.answer);
    const final = snapshot.artifact;
    assert.equal(final.source_reply_id, synthesis.reply.id, 'Only synthesis may deliver the artifact');
    assert.equal(final.filename, FINAL_NAME);
    assert.equal(final.download_url, `${runRoute}/download`);
    assert.equal(await downloadLink.getAttribute('href'), final.download_url);
    assert.equal(await page.locator(`a[href="${final.download_url}"]`).count(), 1);
    assert.equal(await page.locator('#stages a[download], #stages a[href$="/download"]').count(), 0);

    const row = page.locator('#stages [data-step="' + work.id + '"]');
    await row.locator('summary').click();
    assert.equal(await row.locator('pre').textContent(), work.reply.text);
    assert.equal(await page.locator('main script, main iframe, main object, main embed').count(), 0,
      'No generated HTML is interpreted, including in the final answer');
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

    const runPosts = () => requests.filter(request => request.method() === 'POST' &&
      new URL(request.url()).pathname === '/api/runs');
    assert.equal(runPosts().length, 1);
    assert(!(await runPosts()[0].headerValue('authorization')), 'Provider credentials stay server-side');
    await page.locator('#new-task').click();
    await question.fill(QUESTION);
    await page.locator('#preview').check();
    await page.locator('#run-button').click();
    const preview = page.locator('#run-status[data-status="awaiting_confirmation"]');
    await preview.waitFor();
    assert.equal(runPosts()[1].postDataJSON().preview, true);
    assert(!await downloadLink.isVisible());
    await checkLayout(page, 'plan');
    await page.locator('#edit').click();
    assert.equal(await question.inputValue(), QUESTION.replace('\r\n', '\n'));
    await page.locator('#preview').uncheck();
    await page.locator('#skill-box summary').click();
    const markdown = 'Use an Access Specialist to evaluate the entrance and a Route Designer to plan routes.';
    await page.locator('#upload').setInputFiles({
      name: 'team.md', mimeType: 'text/markdown', buffer: Buffer.from(markdown),
    });
    await page.waitForFunction(value => document.querySelector('#skill').value === value, markdown);
    await page.locator('#run-button').click();
    await preview.waitFor();
    const next = runPosts()[2].postDataJSON();
    assert.notEqual(next.run_id, runPosts()[1].postDataJSON().run_id);
    assert.deepEqual(next.skill, {format: 'markdown', content: markdown});
    assert(!next.preview, 'Free-form Markdown always needs confirmation');
    await page.reload({ waitUntil: 'domcontentloaded' });
    await preview.waitFor();
    // Lose the acknowledgement after the server accepted the confirmation.
    // The page must only poll the same ID, never replay that POST.
    await page.route(origin + '/api/runs/' + next.run_id + '/confirm', async route => {
      const response = await route.fetch();
      assert.equal(response.status(), 202);
      await route.abort('failed');
    });
    await page.locator('#confirm').click();
    await page.locator('#run-status[data-status="succeeded"]').waitFor();
    const posts = requests.filter(request => request.method() === 'POST');
    assert.deepEqual(posts.map(request => new URL(request.url()).pathname),
      ['/api/runs', '/api/runs', '/api/runs', '/api/runs/' + next.run_id + '/confirm']);
    await page.locator('#open-settings').click();
    const gateway = page.locator('#gateway');
    const destination = page.locator('#gateway-url');
    assert.equal(await gateway.inputValue(), HKCHAT);
    assert.equal(await gateway.locator('option:checked').textContent(), 'HKGAI (HKChat)');
    assert((await destination.textContent()).includes(HKCHAT));
    assert.equal(await page.locator('#model').inputValue(), COURSE_MODEL);
    await checkLayout(page, 'settings');
    const switchGateway = async (label, base, model) => {
      await page.locator('#key').fill('synthetic-do-not-forward');
      await gateway.selectOption({label});
      assert.equal(await gateway.inputValue(), base);
      assert((await destination.textContent()).includes(base));
      assert.equal(await page.locator('#key').inputValue(), '', 'Never reuse a key on another gateway');
      assert.equal(await page.locator('#model').inputValue(), model);
    };
    await switchGateway('HKGAI (legacy)', LEGACY_HKGAI, COURSE_MODEL);
    await switchGateway('HKGAI (HKChat)', HKCHAT, COURSE_MODEL);
    await switchGateway('DeepSeek', 'https://api.deepseek.com', '');
    await page.locator('#model').fill('offline-model');
    const key = 'synthetic-browser-credential';
    await page.locator('#key').fill(key);
    const [save] = await Promise.all([
      page.waitForResponse(response => response.request().method() === 'POST' &&
        new URL(response.url()).pathname === '/api/provider-config'),
      page.locator('#save').click(),
    ]);
    assert(save.ok(), 'Saving the model settings should not make a live call');
    assert.equal(await save.request().headerValue('x-macp-csrf'), 'workspace-v1');
    const saved = await save.json();
    assert.equal(saved.model, 'offline-model');
    assert.equal(saved.base_url, 'https://api.deepseek.com');
    assert.notEqual(saved.revision, requestBody.provider_revision);
    await page.locator('#settings').waitFor({ state: 'hidden' });
    assert.equal(await page.locator('#key').inputValue(), '');
    assert(!(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).includes(key));
    await page.locator('#open-settings').click();
    assert.equal(await gateway.inputValue(), saved.base_url);
    assert.equal(await page.locator('#model').inputValue(), saved.model);
    await page.locator('#cancel').click();
    assert.equal(runPosts().length, 3);
    await page.locator('#new-task').click();
    await question.fill('Preserve the draft after validation failure.');
    await page.locator('#skill-box summary').click();
    await page.locator('#format').selectOption('json');
    await page.locator('#skill').fill('{"roles": [');
    await page.locator('#run-button').click();
    await page.locator('#editor-error').waitFor();
    assert.equal(await question.inputValue(), 'Preserve the draft after validation failure.');
    assert.equal(await page.locator('#skill').inputValue(), '{"roles": [');
    assert.equal(await page.locator('#format').inputValue(), 'json');

    // A different tab changes the destination after this tab has loaded its settings.
    await question.fill(QUESTION);
    await page.locator('#format').selectOption('markdown');
    await page.locator('#skill').fill(markdown);
    await page.locator('#preview').check();
    const otherTab = await context.newPage();
    await otherTab.goto(origin);
    const changeProvider = model => otherTab.evaluate(async model => {
      const response = await fetch('/api/provider-config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-MACP-CSRF': 'workspace-v1'},
        body: JSON.stringify({
          base_url: 'https://api1.hkgai.net/v1', model, api_key: 'synthetic-second-tab-key',
        }),
      });
      return response.json();
    }, model);
    const updated = await changeProvider('updated-model');
    assert.match(updated.revision, /^[a-f0-9]{32}$/);
    assert.notEqual(updated.revision, saved.revision);
    const prior = runPosts().length;
    const [stale] = await Promise.all([
      page.waitForResponse(response => response.url() === origin + '/api/runs'),
      page.locator('#run-button').click(),
    ]);
    assert.equal(stale.status(), 409);
    assert.equal((await stale.json()).error.code, 'provider_changed');
    assert.equal(stale.request().postDataJSON().provider_revision, saved.revision);
    await page.locator('#editor-error').filter({hasText: 'Review the updated settings'}).waitFor();
    assert.equal(await question.inputValue(), QUESTION.replace('\r\n', '\n'));
    assert.equal(await page.locator('#skill').inputValue(), markdown);
    assert(await page.locator('#preview').isChecked());
    await page.locator('#open-settings').click();
    assert.equal(await page.locator('#model').inputValue(), updated.model);
    assert.equal(await gateway.inputValue(), LEGACY_HKGAI);
    assert((await destination.textContent()).includes(LEGACY_HKGAI));
    await page.locator('#cancel').click();
    assert.equal(runPosts().length, prior + 1, 'A provider change never replays a submission');
    await page.locator('#run-button').click();
    await preview.waitFor();
    assert.equal(runPosts().length, prior + 2);
    assert.equal(runPosts().at(-1).postDataJSON().provider_revision, updated.revision);

    // An unsuccessful refresh must not keep a usable stale provider.
    await page.locator('#edit').click();
    await changeProvider('changed-again');
    await otherTab.close();
    await page.route(origin + '/api/provider-config', route => route.abort('failed'));
    await page.locator('#run-button').click();
    await page.locator('#editor-error').filter({hasText: 'unavailable'}).waitFor();
    assert.equal(await page.locator('#model-status').textContent(), 'Settings unavailable');
    await page.locator('#run-button').click();
    await page.locator('#settings').waitFor();
    assert.equal(runPosts().length, prior + 3);
    assert.deepEqual(pageErrors, []);
    assert.deepEqual(offOrigin, [], 'No browser requests to providers or third-party origins');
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
      console.log('Offline browser check passed: examples, dynamic teams, revisions, confirmation, inert download, model settings. No live calls.');
    } finally {
      await browser.close();
    }
  } finally {
    await stopFixture(child);
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
