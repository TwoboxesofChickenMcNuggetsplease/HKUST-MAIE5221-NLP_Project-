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
const DEEPSEEK = 'https://api.deepseek.com';
const HKCHAT_MODEL = 't2_deepseek-v4-1-flash-1017_fp8_1m';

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

async function checkRouteGuards(page, origin) {
  // No valid run ID is needed: the handler must reject these before dispatch.
  const run = origin + '/api/runs/' + 'a'.repeat(32) + '/';
  const headers = {Origin: origin, 'Content-Type': 'application/json', 'X-MACP-CSRF': 'workspace-v1'};
  for (const [action, data] of [
    ['retry', {acknowledge_unknown: true}], ['cancel', {step_id: 'one'}],
    ['resume', {tool_grants: {}}], ['confirm', {step_id: 'one'}], ['confirm', '{"web_sources":[],"web_sources":[]}'],
  ]) {
    assert.equal((await page.request.post(run + action, {headers, data})).status(), 400);
  }
  const denied = await page.request.post(run + 'cancel', {headers: {...headers, Origin: 'https://other.invalid'}, data: {}});
  assert.equal(denied.status(), 403);
  for (const invalid of ['files/a%2frun.json', 'steps/..%5crun.json', 'export/other', 'files/a.b.txt', 'steps/x?t=1']) {
    assert.equal((await page.request.get(run + invalid)).status(), 404);
  }
}

async function exerciseControls(page, origin, original) {
  const field = id => page.locator('#' + id);
  const status = state => page.locator('#run-status[data-status="' + state + '"]').waitFor();
  const submit = async (action, button) => {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.request().method() === 'POST' &&
        (action ? r.url().endsWith('/' + action) : r.url() === origin + '/api/runs')),
      page.locator(button).click(),
    ]);
    assert(response.ok(), 'Offline ' + (action || 'submission') + ' failed: ' + response.status());
    return response.request().postDataJSON();
  };
  const task = async name => {
    await field('new-task').click();
    await field('question').fill('Offline controls: ' + name);
  };
  const read = async run => (await page.request.get(origin + '/api/runs/' + run.run_id)).json();

  await task('automatic');
  await page.locator('#skill-box summary').click();
  await field('format').selectOption('json');
  await field('skill').fill(JSON.stringify({version: 1, roles: original.plan.roles.slice(0, 1)}));
  await field('hybrid').check();
  await page.locator('#limits summary').click();
  await field('max_roles').fill('3');
  await field('max_steps').fill('5');
  await field('max_rounds').fill('1');
  await field('max_calls').fill('24');
  await field('quality-review').check();
  const first = await submit('', '#run-button');
  assert.equal(first.hybrid, true);
  assert(!Object.hasOwn(first, 'output_extension'), 'A new session resets the output format');
  assert.equal(first.quality_review, true);
  assert.deepEqual([first.max_roles, first.max_steps, first.max_rounds, first.max_calls], [3, 5, 1, 24]);
  await status('awaiting_confirmation');
  assert.equal(await page.locator('#team .member').count(), 2);
  assert.match(await field('deliverable').textContent(), /\.html/);
  assert.equal(await page.locator('#run form').count(), 0);
  assert.match(await field('source').textContent(), /proposed additions/);
  assert.match(await page.locator('#team .member').first().textContent(), /Supplied/);
  assert.match(await page.locator('#team .member').last().textContent(), /Proposed addition/);
  await field('permission-summary').click();
  const grant = name => page.locator('#tool-grants input[data-role="access"][value="' + name + '"]');
  assert.equal(await page.locator('#tool-grants input:checked').count(), 0);
  assert.equal(await page.locator('#tool-grants [value="deepseek.search"]').count(), 0);
  assert(!await field('deepseek-search-note').isVisible());
  await grant('web.read').check();
  await field('web-sources').fill('http://127.0.0.1/');
  await field('confirm').click();
  assert(await field('web-sources').evaluate(input => !input.validity.valid));
  await grant('web.read').uncheck();
  await grant('data.analyze').check();
  await grant('file.write').check();
  await checkLayout(page, 'permissions');
  const posts = [];
  const recordPost = request => {
    if (request.method() === 'POST') posts.push(new URL(request.url()).pathname);
  };
  page.on('request', recordPost);
  const approval = await submit('confirm', '#confirm');
  assert.deepEqual(approval, {tool_grants: {access: ['data.analyze', 'file.write']}, web_sources: []});
  await status('succeeded');
  page.off('request', recordPost);
  assert.deepEqual(posts, ['/api/runs/' + first.run_id + '/confirm'],
    'The approved workflow finishes without any further submissions');
  const completed = await read(first);
  assert.equal(completed.source, 'hybrid');
  assert(completed.stages.every(stage => stage.status === 'succeeded'));
  assert.match(await field('evidence').textContent(), /data\.analyze · observed/);
  assert.match(await field('evidence').textContent(), /file\.write · observed/);
  assert(completed.stages.some(stage => stage.kind === 'review'));
  assert(await field('quality').isVisible());
  assert.match(await field('quality-findings').textContent(), /Model review · met/);
  assert.match(await field('artifact-check').textContent(), /Browser behavior and safety were not tested/);
  const file = await page.locator('#file-list a[download]').getAttribute('href');
  assert.equal(file, '/api/runs/' + first.run_id + '/files/signs.txt');
  assert.equal(await (await page.request.get(origin + file)).text(), 'Use Braille and raised lettering.');
  await checkLayout(page, 'automatic');

  await field('continue-task').click();
  assert(!await field('skill-box').isVisible());
  assert.match(await field('continue-context').textContent(), /file version 1/);
  assert.equal(await field('output-extension').inputValue(), '');
  await field('output-extension').selectOption('html');
  await field('question').fill('Offline controls: continue');
  const follow = await submit('', '#run-button');
  assert.equal(follow.session_id, first.run_id);
  assert.equal(follow.artifact_version, 1);
  assert.equal(follow.output_extension, 'html');
  assert(!follow.skill && !follow.hybrid);
  await status('succeeded');
  const continued = await read(follow);
  assert.equal(continued.version, 2);
  assert.equal(continued.plan.output.extension, 'html');
  assert.match(await field('deliverable').textContent(), /Output format: \.html/);
  assert.match(continued.artifact.filename, /\.html$/);
  assert.equal(await field('answer').innerText(), continued.answer);
  assert.equal(await page.locator('#answer script, #answer iframe').count(), 0);
  assert.deepEqual(continued.identities, completed.identities);
  assert.equal(continued.evidence.length, 0);
  assert.match(await field('tool-note').textContent(), /No tools granted/);
  await field('open-history').click();
  const session = page.locator('#session-list > li').filter({hasText: 'Offline controls: automatic'});
  await session.waitFor();
  assert.equal(await session.locator('a[download]').count(), 2);
  await checkLayout(page, 'history');
  await session.getByRole('button', {name: /Task 1 ·/}).click();
  await status('succeeded');
  assert.equal(await field('download').getAttribute('href'), '/api/runs/' + first.run_id + '/download');

  await task('unknown');
  const failed = await submit('', '#run-button');
  await field('uncertain').waitFor();
  assert(!await field('resume').isVisible());
  const retry = '#stages [data-step="signs"] .retry';
  await page.locator(retry).click();
  assert(await field('accept-uncertainty').evaluate(input => !input.validity.valid));
  const before = await read(failed);
  await field('accept-uncertainty').check();
  const retried = await submit('retry', retry);
  assert.equal(retried.step_id, 'signs');
  assert.equal(retried.acknowledge_unknown, true);
  await status('succeeded');
  const after = await read(failed);
  const independent = run => run.stages.find(step => step.id === 'path').reply.id;
  assert.equal(independent(before), independent(after), 'Retry preserves completed independent work');

  await task('resume');
  const resumable = await submit('', '#run-button');
  await field('resume').waitFor();
  assert(!await field('uncertain').isVisible());
  // Simulate only the old GET representation. Resume still uses the loopback server.
  const legacy = await read(resumable);
  legacy.status = 'waiting_for_user';
  legacy.stages.find(step => step.id === 'signs').status = legacy.status;
  await page.route(origin + '/api/runs/' + resumable.run_id, route => route.fulfill({json: legacy}), {times: 1});
  await page.reload({waitUntil: 'domcontentloaded'});
  await status('paused');
  await page.locator('#model-status.ready').waitFor();
  assert.deepEqual(await page.locator('#run .overview button:visible').allTextContents(), ['Resume']);
  assert.equal(await page.locator('#stages [data-step="signs"]').getAttribute('data-status'), 'pending');
  assert.equal(await page.locator('#stages .retry:visible').count(), 0);
  const resumed = await submit('resume', '#resume');
  assert.deepEqual(resumed, {provider_revision: resumable.provider_revision});
  await status('succeeded');

  await task('partial');
  await submit('', '#run-button');
  await status('partial_success');
  assert.match(await field('answer-title').textContent(), /incomplete/);
  assert.match(await field('download').textContent(), /partial/);
  assert.match(await field('quality-findings').textContent(), /Missing step check/);
  assert.match(await page.locator('#stages [data-step="check"]').textContent(), /Optional/);
  await submit('retry', '#stages [data-step="check"] .retry');
  await status('succeeded');
  assert.equal(await field('answer-title').textContent(), 'Final answer');

  await task('budget');
  if (!await field('max_calls').isVisible()) await page.locator('#limits summary').click();
  await field('max_calls').fill('5');
  await field('max_rounds').fill('0');
  await field('quality-review').check();
  await submit('', '#run-button');
  await status('partial_success');
  assert.match(await field('run-mode').textContent(), /Calls reserved: 5\/5/);
  assert.match(await field('run-message').textContent(), /No model calls remain/);
  assert.match(await field('quality-findings').textContent(), /synthesis_reserved/);
  assert(await field('download').isVisible());
  assert(!await field('resume').isVisible());
  assert.equal(await page.locator('#stages .retry:visible').count(), 0);

  await task('cancel');
  await field('preview').check();
  await field('output-extension').selectOption('csv');
  const draft = await submit('', '#run-button');
  assert.equal(draft.output_extension, 'csv');
  await status('awaiting_confirmation');
  assert.match(await field('deliverable').textContent(), /Output format: \.csv/);
  await submit('cancel', '#cancel-run');
  await status('cancelled');
  assert(!await field('resume').isVisible() && !await field('download').isVisible());
}

async function exerciseSearchPermissions(page, origin) {
  const field = id => page.locator('#' + id);
  const remote = page.locator('#tool-grants input[value="deepseek.search"]');
  const local = page.locator('#tool-grants input[data-role="access"][value="web.search"]');
  const preview = page.locator('#run-status[data-status="awaiting_confirmation"]');
  await field('new-task').click();
  await field('question').fill('Offline controls: search permissions');
  await field('preview').check();
  const [start] = await Promise.all([
    page.waitForResponse(r => r.url() === origin + '/api/runs' && r.request().method() === 'POST'),
    field('run-button').click(),
  ]);
  await preview.waitFor();
  const runUrl = origin + '/api/runs/' + (await start.json()).run_id;
  const plan = await (await page.request.get(runUrl)).json();
  assert.equal(plan.provider.base_url, DEEPSEEK);
  // Change only the displayed snapshot, not the mock server's provider or plan.
  const showSnapshot = async snapshot => {
    await page.route(runUrl, route => route.fulfill({json: snapshot}), {times: 1});
    await page.reload({waitUntil: 'domcontentloaded'});
    await page.locator('#model-status.ready').waitFor();
    await page.locator('#run-status[data-status="' + snapshot.status + '"]').waitFor();
  };
  for (const [base_url, thinking, eligible] of [
    [DEEPSEEK, undefined, false],
    [DEEPSEEK + '.invalid', {type: 'enabled'}, false],
    [DEEPSEEK + '/v1', {type: 'disabled'}, true],
  ]) {
    await showSnapshot({...plan, provider: {...plan.provider, base_url, thinking}});
    await field('permission-summary').click();
    assert.equal(await remote.count(), eligible ? plan.plan.roles.length : 0);
    assert.equal(await field('deepseek-search-note').isVisible(), eligible);
  }
  const research = plan.plan.steps.map((step, index) =>
    index ? step : {...step, needs_public_evidence: true});
  await showSnapshot({...plan, plan: {...plan.plan, steps: research}});
  await field('permission-summary').click();
  assert((await field('tool-grants').innerText()).includes('Public sources required for: ' + research[0].id));
  assert.equal(await page.locator('#tool-grants input:checked').count(), 0);
  await page.reload({waitUntil: 'domcontentloaded'});
  await preview.waitFor();
  await field('permission-summary').click();
  assert.equal(await remote.count(), plan.plan.roles.length);
  assert.equal(await page.locator('#tool-grants input:checked').count(), 0);
  assert.match(await field('deepseek-search-note').innerText(), /DeepSeek Search API.*separate charges/);
  const access = page.locator('#tool-grants input[data-role="access"][value="deepseek.search"]');
  assert.equal(await access.getAttribute('aria-describedby'), 'deepseek-search-note');
  await access.check();
  assert(!await field('page-grants').isVisible());
  await local.check();
  assert.match(await field('page-grants').innerText(), /matches keywords on this computer/);
  await field('web-sources').fill('https://example.invalid/approved-only');
  await local.uncheck();
  assert(!await field('page-grants').isVisible());
  await checkLayout(page, 'search-permissions');

  // The offline model does not request any tools. Only the grant is being tested.
  const [approval] = await Promise.all([
    page.waitForResponse(r => r.url() === runUrl + '/confirm'),
    field('confirm').click(),
  ]);
  assert.deepEqual(approval.request().postDataJSON(), {
    tool_grants: {access: ['deepseek.search']}, web_sources: [],
  });
  assert(approval.ok(), 'DeepSeek search must not require an approved page list');
  await page.locator('#run-status[data-status="succeeded"]').waitFor();
  const completed = await (await page.request.get(runUrl)).json();
  assert.deepEqual(completed.tool_grants, {access: ['deepseek.search']});
  assert.deepEqual(completed.evidence, []);
  const receipts = page.locator('#stages .stage details .muted');
  assert.match(await receipts.first().textContent(), /Completion 15 tokens/);
  assert.doesNotMatch(await receipts.first().textContent(), /reasoning/);
  const totals = await field('total-usage').textContent();
  const counts = [0, 11];
  const stages = completed.stages.map((stage, i) => i < counts.length ?
    {...stage, receipts: [{...stage.receipt, reasoning_tokens: counts[i]}]} : stage);
  await showSnapshot({...completed, stages});
  for (const [i, count] of counts.entries()) {
    assert((await receipts.nth(i).textContent()).includes('15 tokens (including ' + count + ' reasoning)'));
  }
  assert.equal(await field('total-usage').textContent(), totals, 'Reasoning is part of completion usage');

  // Synthetic display data avoids making even a mock search call.
  const retrieved_at = '2026-01-02T03:04:05Z';
  await showSnapshot({...completed, evidence: [{
    tool_name: 'deepseek.search', role: 'access', stage_id: 'signs', verification: 'observed',
    duration_ms: 1, operation_id: 'offline-display',
    output: JSON.stringify({matches: 3, usable: 2, unsafe_url_reasons: {query: 1}}),
    external_sources: [
      {url: 'https://example.invalid/snippet', status: 'snippet', retrieved_at},
      {url: 'https://example.invalid/page', status: 'retrieved', retrieved_at},
    ],
  }]});
  await page.locator('#evidence summary').click();
  const evidence = await field('evidence').innerText();
  assert.match(evidence, /Matches: 3 .* Page excerpts: 1 .* Filtered URLs \(query: 1\)/);
  assert(evidence.includes('Search snippet only · https://example.invalid/snippet · ' + retrieved_at));
  assert(evidence.includes('Page excerpt · https://example.invalid/page · ' + retrieved_at));
  await showSnapshot({...completed, status: 'partial_success', quality: {
    ...completed.quality,
    artifact: {...completed.quality.artifact, checks: {sum_conflict_lines: [4, 9]}},
    evidence_gaps: [{step_id: 'review', reason: 'no_page_content'}, {step_id: 'draft', reason: 'not_retrieved'}],
  }});
  assert.match(await field('quality-findings').textContent(), /review: The lookup returned no usable page text/);
  assert.match(await field('quality-findings').textContent(), /draft: No page retrieval was recorded/);
  assert.match(await field('quality-findings').textContent(), /Check the arithmetic on these lines: 4, 9/);
  assert.match(await field('download').textContent(), /partial/);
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
    await checkRouteGuards(page, origin);
    const question = page.locator('#question');
    const output = page.getByRole('combobox', {name: 'Output format'});
    assert.equal(await output.inputValue(), '');
    assert.deepEqual(await output.locator('option').evaluateAll(options => options.map(o => o.value)),
      ['', 'html', 'md', 'txt', 'json', 'csv', 'tsv', 'svg']);
    await output.selectOption('svg');
    await page.locator('#clear').click();
    assert.equal(await output.inputValue(), '');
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
    assert.equal(snapshot.provider.model, HKCHAT_MODEL);

    assert.match(await page.locator('#run-mode').textContent(), /Offline mock/);
    assert.equal(snapshot.source, 'auto');
    assert.deepEqual(snapshot.plan.roles.map(role => role.id).sort(), ['access', 'routes']);
    assert.equal(await page.locator('#team .member').count(), snapshot.plan.roles.length);
    for (const [index, role] of snapshot.plan.roles.entries()) {
      const member = await page.locator('#team .member').nth(index).textContent();
      assert(member.includes(role.name));
      assert(member.includes(role.responsibility));
      const count = snapshot.stages.filter(stage => stage.role === role.id).length;
      assert(member.includes(count * 55 + ' tokens'));
      assert(member.includes(' s cumulative'));
    }
    assert.equal(await page.locator('#stages .stage').count(), snapshot.stages.length);
    assert.equal(await page.locator('#dag svg a').count(), snapshot.stages.length);
    assert.equal(await page.locator('#progress-bar').getAttribute('value'), String(snapshot.stages.length));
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
      assert.equal(await row.locator('a[download]').getAttribute('href'), runRoute + '/steps/' + stage.id);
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
    assert.equal(await page.locator('#stages a[href$="/download"]').count(), 0);
    assert.equal(await page.locator('#export').getAttribute('href'), runRoute + '/export');
    const exported = await page.request.get(origin + runRoute + '/export');
    assert(exported.ok());
    assert.match(exported.headers()['content-disposition'], /^attachment\b/i);
    assert((await exported.text()).includes(feedback.text));
    const intermediate = await page.request.get(origin + runRoute + '/steps/' + work.id);
    assert(intermediate.ok());
    assert.match(intermediate.headers()['content-type'], /^application\/octet-stream\b/i);
    assert.match(intermediate.headers()['content-disposition'], /^attachment\b/i);
    assert.equal(intermediate.headers()['x-content-type-options'], 'nosniff');
    assert.equal(await intermediate.text(), work.reply.text);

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
    await output.selectOption('html');
    await page.locator('#preview').check();
    await page.locator('#run-button').click();
    const preview = page.locator('#run-status[data-status="awaiting_confirmation"]');
    await preview.waitFor();
    assert.equal(runPosts()[1].postDataJSON().preview, true);
    assert.equal(runPosts()[1].postDataJSON().output_extension, 'html');
    assert.match(await page.locator('#deliverable').textContent(), /Output format: \.html/);
    assert(!await downloadLink.isVisible());
    await checkLayout(page, 'plan');
    await page.locator('#edit').click();
    assert.equal(await question.inputValue(), QUESTION.replace('\r\n', '\n'));
    assert.equal(await output.inputValue(), 'html');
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
    assert.equal(next.output_extension, 'html', 'Skill format does not change the deliverable format');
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
    await exerciseControls(page, origin, snapshot);
    const beforeSettings = runPosts().length;
    await page.locator('#open-settings').click();
    const gateway = page.locator('#gateway');
    const destination = page.locator('#gateway-url');
    const reasoning = page.locator('#reasoning-options');
    const thinking = page.locator('#thinking');
    const effort = page.locator('#reasoning-effort');
    assert.deepEqual(await gateway.locator('option').evaluateAll(items => items.map(item => item.value)), [HKCHAT, DEEPSEEK]);
    assert.equal(await gateway.inputValue(), HKCHAT);
    assert.equal(await gateway.locator('option:checked').textContent(), 'HKGAI (HKChat)');
    assert((await destination.textContent()).includes(HKCHAT));
    assert.equal(await page.locator('#model').inputValue(), HKCHAT_MODEL);
    assert(!await reasoning.isVisible());
    await checkLayout(page, 'settings');
    const switchGateway = async (label, base, model) => {
      await page.locator('#key').fill('synthetic-do-not-forward');
      await gateway.selectOption({label});
      assert.equal(await gateway.inputValue(), base);
      assert((await destination.textContent()).includes(base));
      assert.equal(await page.locator('#key').inputValue(), '', 'Never reuse a key on another gateway');
      assert.equal(await page.locator('#model').inputValue(), model);
      assert.equal(await reasoning.isVisible(), base === DEEPSEEK);
    };
    await switchGateway('DeepSeek', DEEPSEEK, '');
    assert.equal(await thinking.inputValue(), 'enabled');
    assert.equal(await effort.inputValue(), 'low');
    assert(await effort.isEnabled());
    await effort.selectOption('high');
    assert.equal(await effort.inputValue(), 'high');
    await thinking.selectOption('disabled');
    assert(await effort.isDisabled());
    await page.locator('#model').fill('offline-model');
    const key = 'synthetic-browser-credential';
    const saveDeepSeek = async (type, level) => {
      await page.locator('#key').fill(key);
      const [save] = await Promise.all([
        page.waitForResponse(response => response.request().method() === 'POST' &&
          new URL(response.url()).pathname === '/api/provider-config'),
        page.locator('#save').click(),
      ]);
      assert(save.ok(), 'Saving the model settings should not make a live call');
      assert.equal(await save.request().headerValue('x-macp-csrf'), 'workspace-v1');
      const config = await save.json();
      assert(!JSON.stringify(config).includes(key));
      assert.deepEqual(await (await page.request.get(origin + '/api/provider-config')).json(), config);
      for (const data of [save.request().postDataJSON(), config]) {
        assert.equal(data.model, 'offline-model');
        assert.equal(data.base_url, DEEPSEEK);
        assert.deepEqual(data.thinking, {type});
        if (type === 'disabled') assert(!Object.hasOwn(data, 'reasoning_effort'));
        else assert.equal(data.reasoning_effort, level);
      }
      await page.locator('#settings').waitFor({ state: 'hidden' });
      assert.equal(await page.locator('#key').inputValue(), '');
      assert(!(await page.evaluate(() => JSON.stringify([localStorage, sessionStorage]))).includes(key));
      return config;
    };
    const disabled = await saveDeepSeek('disabled');
    assert.notEqual(disabled.revision, requestBody.provider_revision);
    await page.locator('#open-settings').click();
    assert.equal(await thinking.inputValue(), 'disabled');
    assert(await effort.isDisabled());
    await thinking.selectOption('enabled');
    assert(await effort.isEnabled());
    await effort.selectOption('max');
    const saved = await saveDeepSeek('enabled', 'max');
    assert.notEqual(saved.revision, disabled.revision);
    await page.locator('#open-settings').click();
    assert.equal(await gateway.inputValue(), saved.base_url);
    assert.equal(await page.locator('#model').inputValue(), saved.model);
    assert.equal(await thinking.inputValue(), 'enabled');
    assert.equal(await effort.inputValue(), 'max');
    await switchGateway('HKGAI (HKChat)', HKCHAT, HKCHAT_MODEL);
    await page.locator('#cancel').click();
    assert.equal(runPosts().length, beforeSettings);
    await exerciseSearchPermissions(page, origin);
    await page.locator('#new-task').click();
    await question.fill('Preserve the draft after validation failure.');
    await output.selectOption('json');
    await page.locator('#skill-box summary').click();
    await page.locator('#format').selectOption('json');
    await page.locator('#skill').fill('{"roles": [');
    await page.locator('#run-button').click();
    await page.locator('#editor-error').waitFor();
    assert.equal(await question.inputValue(), 'Preserve the draft after validation failure.');
    assert.equal(await output.inputValue(), 'json');
    assert.equal(await page.locator('#skill').inputValue(), '{"roles": [');
    assert.equal(await page.locator('#format').inputValue(), 'json');

    // A different tab changes the destination after this tab has loaded its settings.
    await question.fill(QUESTION);
    await output.selectOption('html');
    await page.locator('#format').selectOption('markdown');
    await page.locator('#skill').fill(markdown);
    await page.locator('#preview').check();
    const otherTab = await context.newPage();
    await otherTab.goto(origin);
    await otherTab.locator('#model-status.ready').waitFor();
    await otherTab.locator('#open-settings').click();
    assert(await otherTab.locator('#reasoning-options').isVisible());
    assert.equal(await otherTab.locator('#thinking').inputValue(), 'enabled');
    assert.equal(await otherTab.locator('#reasoning-effort').inputValue(), 'max');
    assert.equal(await otherTab.locator('#key').inputValue(), '');
    await otherTab.locator('#cancel').click();
    const changeProvider = (model, base = HKCHAT) => otherTab.evaluate(async ({model, base}) => {
      const response = await fetch('/api/provider-config', {
        method: 'POST',
        headers: {'Content-Type': 'application/json', 'X-MACP-CSRF': 'workspace-v1'},
        body: JSON.stringify({
          base_url: base, model, api_key: 'synthetic-second-tab-key',
        }),
      });
      return response.json();
    }, {model, base});
    const alias = DEEPSEEK + '/v1';
    await changeProvider('alias-model', alias);
    await otherTab.reload();
    await otherTab.locator('#model-status.ready').waitFor();
    await otherTab.locator('#open-settings').click();
    assert.equal(await otherTab.locator('#gateway-url').innerText(), 'Destination: ' + alias);
    await otherTab.locator('#key').fill(key);
    const [resaved] = await Promise.all([
      otherTab.waitForResponse(r => r.url() === origin + '/api/provider-config' && r.request().method() === 'POST'),
      otherTab.locator('#save').click(),
    ]);
    assert.equal(resaved.request().postDataJSON().base_url, alias);
    assert.equal((await resaved.json()).base_url, alias);
    await otherTab.locator('#settings').waitFor({state: 'hidden'});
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
    assert.equal(await output.inputValue(), 'html');
    assert(await page.locator('#preview').isChecked());
    await page.locator('#open-settings').click();
    assert.equal(await page.locator('#model').inputValue(), updated.model);
    assert.equal(await gateway.inputValue(), HKCHAT);
    assert(!await reasoning.isVisible());
    assert((await destination.textContent()).includes(HKCHAT));
    await page.locator('#cancel').click();
    assert.equal(runPosts().length, prior + 1, 'A provider change never replays a submission');
    await page.locator('#run-button').click();
    await preview.waitFor();
    assert.equal(runPosts().length, prior + 2);
    assert.equal(runPosts().at(-1).postDataJSON().provider_revision, updated.revision);
    await page.locator('#permission-summary').click();
    assert.equal(await page.locator('#tool-grants [value="deepseek.search"]').count(), 0);
    assert(!await page.locator('#deepseek-search-note').isVisible());
    assert.equal(await page.locator('#tool-grants input:checked').count(), 0);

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
      console.log('Offline browser check passed: dynamic teams, revisions, automatic execution, grants, history, recovery, inert downloads, model settings. No live calls.');
    } finally {
      await browser.close();
    }
  } finally {
    await stopFixture(child);
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
