"use strict";

const $ = id => document.getElementById(id);
const create = (tag, text = "", className = "") => {
  const element = document.createElement(tag);
  element.textContent = text;
  element.className = className;
  return element;
};
const optionalText = (element, text) => {
  element.textContent = text || "";
  element.hidden = !text;
};
const size = text => new TextEncoder().encode(text).length;
const icon = () => $("agent-icon").content.cloneNode(true);
const labels = {
  queued: "Queued", submitting: "Submitting", planning: "Planning", running: "Running",
  awaiting_confirmation: "Review plan", succeeded: "Complete", failed: "Failed",
  blocked: "Blocked", unknown: "Status unknown", pending: "Waiting", skipped: "Skipped",
};
const phase = {
  planning: "Planning", revision: "Revision", synthesis: "Synthesis", work: "Assignment",
};
const terminal = new Set(["succeeded", "blocked", "failed"]);
const storageKey = "macp-multitask-run-id";
const idPattern = /^[0-9a-f]{32}$/;
let active = null;
let timer;
let provider = null;

async function api(path, body) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 10000);
  try {
    const init = {
      credentials: "omit", cache: "no-store", mode: "same-origin",
      redirect: "error", signal: controller.signal,
    };
    if (body !== undefined) {
      init.method = "POST";
      init.headers = {"Content-Type": "application/json", "X-MACP-CSRF": "workspace-v1"};
      init.body = JSON.stringify(body);
    }
    const response = await fetch(path, init);
    return {status: response.status, data: await response.json()};
  } finally {
    clearTimeout(timeout);
  }
}

// Keep the write-only credential out of storage, snapshots and submission data.
const gatewayOptions = Array.from($("gateway").options);
const courseModel = "t2_hkgai-v3_fp8_1m_e7";

function gatewayOption(config) {
  if (!config?.base_url) return gatewayOptions[0];
  const base = config.base_url === "https://api.deepseek.com/v1" ?
    "https://api.deepseek.com" : config.base_url;
  return gatewayOptions.find(option => option.value === base);
}

function gateway(config) {
  if (config?.mode === "offline") return "Offline mock";
  const option = gatewayOption(config);
  return option ? option.text + " · " + new URL(option.value).hostname : "Unknown gateway";
}

function showProvider(config) {
  if (!idPattern.test(config?.revision)) config = null;
  provider = config;
  $("model-status").classList.toggle("ready", Boolean(config?.configured));
  $("model-status").textContent = !config ? "Settings unavailable" :
    config.configured ? gateway(config) : "No model configured";
  $("provider-note").textContent = !config?.configured ?
    "Open Model settings to configure a provider before running." :
    config.mode === "offline" ? "Offline mock. No requests will reach a live provider." :
    "Your task and optional document will go to " + gateway(config) + " (" + config.model +
    "). Planning and execution use separate model calls.";
}

async function refreshProvider() {
  const before = provider;
  let config = null;
  try {
    const {status, data} = await api("/api/provider-config");
    if (status === 200) config = data;
  } catch { /* Do not use stale credentials when the settings cannot be read. */ }
  // An in-flight read must not undo a more recent save from this tab.
  if (provider === before) showProvider(config);
}

function selectGateway() {
  $("key").value = "";
  const endpoint = $("gateway").value;
  $("gateway-url").textContent = endpoint ? "Destination: " + endpoint : "Select a gateway.";
  $("model").value = endpoint && endpoint !== "https://api.deepseek.com" ? courseModel : "";
  optionalText($("settings-error"), "");
}

function editProvider() {
  $("gateway").value = gatewayOption(provider)?.value || "";
  selectGateway();
  if (provider?.model) $("model").value = provider.model;
  $("limit").value = provider?.max_output_tokens || "";
  $("settings").showModal();
}

$("open-settings").onclick = editProvider;
$("gateway").onchange = selectGateway;
$("cancel").onclick = () => $("settings").close();
$("settings").onclose = () => { $("key").value = ""; };
$("settings-form").onsubmit = async event => {
  event.preventDefault();
  if ($("save").disabled) return;
  const config = {
    base_url: $("gateway").value,
    model: $("model").value.trim(),
    api_key: $("key").value,
  };
  $("key").value = "";
  if ($("limit").value) config.max_output_tokens = $("limit").valueAsNumber;
  $("save").disabled = true;
  try {
    const {status, data} = await api("/api/provider-config", config);
    if (status !== 200 || !idPattern.test(data?.revision)) {
      optionalText($("settings-error"), data.error?.message || "Check the model settings.");
      return;
    }
    showProvider(data);
    optionalText($("editor-error"), "");
    $("settings").close();
  } catch {
    optionalText($("settings-error"), "Could not confirm these settings. Check the local server.");
  } finally {
    $("save").disabled = false;
  }
};

// Textareas normalize CRLF. Retain exact input until the first user edit.
const originals = new Map();
function setField(field, text) {
  field.value = text;
  originals.set(field, text);
  field.setCustomValidity("");
}
const value = field => originals.get(field) ?? field.value;

function syncEditor() {
  const skill = value($("skill"));
  const bytes = size(skill);
  $("clear").hidden = !$("question").value && !skill;
  $("size").textContent = (size(value($("question"))) / 1024).toFixed(1) + " / 16 KiB";
  $("skill-note").textContent = !skill ? "Optional" :
    $("format").selectedOptions[0].text + " · " + (bytes / 1024).toFixed(1) + " / 24 KiB";
  $("run-button").textContent = $("preview").checked ? "Create plan" : "Run task";
  optionalText($("editor-error"), "");
}

for (const field of [$("question"), $("skill")]) {
  field.onpaste = event => {
    if (field.selectionStart || field.selectionEnd !== field.value.length) return;
    const original = event.clipboardData?.getData("text/plain");
    if (!original?.includes("\r")) return;
    event.preventDefault();
    setField(field, original);
    if (field === $("skill")) $("file-note").textContent = "";
    syncEditor();
  };
  field.oninput = () => {
    originals.delete(field);
    field.setCustomValidity("");
    if (field === $("skill")) $("file-note").textContent = "";
    syncEditor();
  };
}
$("format").onchange = syncEditor;
$("preview").onchange = syncEditor;
$("load-file").onclick = () => $("upload").click();
$("upload").onchange = async () => {
  const file = $("upload").files[0];
  if (!file) return;
  $("upload").value = "";
  const format = new Map([["md", "markdown"], ["markdown", "markdown"], ["json", "json"],
    ["yaml", "yaml"], ["yml", "yaml"]]).get(file.name.split(".").pop().toLowerCase());
  if (!format || !file.size || file.size > 24576) {
    $("file-note").textContent = "Choose a nonempty Markdown, YAML or JSON file up to 24 KiB.";
    return;
  }
  $("run-button").disabled = true;
  try {
    const text = new TextDecoder("utf-8", {fatal: true}).decode(await file.arrayBuffer());
    if (!text.trim()) throw new Error("Empty file");
    setField($("skill"), text);
    $("format").value = format;
    $("file-note").textContent = file.name + " loaded. Edit the text above if needed.";
    syncEditor();
  } catch {
    $("file-note").textContent = "Cannot read this file. Check that it contains UTF-8 text.";
  } finally {
    $("run-button").disabled = false;
  }
};

function saveTracking(id) {
  try {
    if (id) sessionStorage.setItem(storageKey, id);
    else sessionStorage.removeItem(storageKey);
  } catch { /* Continue tracking within this page if storage is disabled. */ }
}

function compose(draft = {}) {
  clearTimeout(timer);
  active = null;
  saveTracking(null);
  $("compose").hidden = false;
  $("run").hidden = true;
  $("run-button").disabled = false;
  setField($("question"), draft.question ?? "");
  setField($("skill"), draft.skill?.content ?? "");
  $("file-note").textContent = "";
  $("format").value = draft.skill?.format || "markdown";
  $("skill-box").open = Boolean(draft.skill);
  $("preview").checked = Boolean(draft.preview || draft.status === "awaiting_confirmation");
  syncEditor();
  $("question").focus();
}

$("clear").onclick = $("new-task").onclick = () => compose();
$("edit").onclick = () => compose(active.snapshot);

async function loadExamples() {
  const list = $("examples");
  try {
    const {data} = await api("/api/examples");
    if (!data.examples.length) throw new Error("No examples");
    list.replaceChildren(...data.examples.map(example => {
      const button = create("button", "", "example");
      const copy = create("span");
      copy.append(create("strong", example.title), create("span", example.description, "muted"));
      button.append(icon(), copy);
      button.onclick = () => compose(example);
      return button;
    }));
  } catch {
    list.textContent = "Examples are unavailable. You can still enter your own task.";
  }
}

function badge(element, status) {
  element.dataset.status = status;
  element.textContent = labels[status] || status;
}

function stageName(stage, names) {
  const name = names.get(stage.role) || stage.role;
  return stage.kind === "work" ? name : name + " · " + phase[stage.kind];
}

function renderTeam(run, names) {
  const source = {auto: "Selected for your task", document: "Defined by your document",
    extracted: "Extracted from your document"};
  $("source").textContent = run.plan ? source[run.source] :
    terminal.has(run.status) ? "No team was assigned." : "The model is planning your team…";
  $("team").replaceChildren(...(run.plan?.roles || []).map(role => {
    const item = create("li", "", "member");
    const copy = create("div");
    const head = create("div", "", "inline");
    const stages = run.stages.filter(stage => stage.role === role.id);
    const status = stages.find(stage => stage.status === "running")?.status ||
      stages.find(stage => stage.status !== "succeeded")?.status || "succeeded";
    const tag = create("span", "", "badge");
    badge(tag, status);
    head.append(create("h3", names.get(role.id)), tag);
    copy.append(head, create("p", role.responsibility));
    if (role.capabilities.length) copy.append(create("p", role.capabilities.join(" · "), "muted"));
    item.append(icon(), copy);
    return item;
  }));
}

function receiptLine(receipt) {
  const status = receipt.http_status == null ? "No HTTP response" : "HTTP " + receipt.http_status;
  const code = receipt.error_type ? " · " + receipt.error_type : "";
  return status + " · " + receipt.outcome + code + " · " + receipt.request_id;
}

// Key on step ID, not agent: an agent can deliver several outputs and revisions.
function renderStages(run, names) {
  const stages = new Map(run.stages.map((stage, index) => [stage.id, index + 1]));
  const done = run.stages.filter(stage => stage.status === "succeeded").length;
  $("progress").textContent = done + " of " + stages.size + " complete";
  for (const stage of run.stages) {
    let item = active.steps.get(stage.id);
    if (!item) {
      const row = create("li", "", "stage");
      row.dataset.step = stage.id;
      row.dataset.role = stage.role;
      const heading = create("div", "", "row");
      const tag = create("span", "", "badge");
      heading.append(create("h3", stageName(stage, names)), tag);
      const inputs = create("p", "", "muted");
      const detail = create("details");
      const evidence = create("p", "", "muted");
      const reply = create("pre");
      reply.dir = "auto";
      detail.append(create("summary", "Reply & receipt"), evidence, reply);
      const assignment = stage.replaces ?
        "Address peer feedback and update step " + stages.get(stage.replaces) + "." : stage.task;
      row.append(heading, create("p", assignment), inputs, detail);
      $("stages").append(row);
      item = {row, tag, inputs, detail, reply, evidence};
      active.steps.set(stage.id, item);
    }
    if (item.row.dataset.status === stage.status) continue;
    item.row.dataset.status = stage.status;
    badge(item.tag, stage.status);
    const deps = stage.depends_on.map(id => stages.get(id));
    item.inputs.textContent = "Step " + stages.get(stage.id) +
      (deps.length ? " · After step" + (deps.length > 1 ? "s " : " ") + deps.join(", ") : "");
    item.detail.hidden = !stage.reply && !stage.receipt;
    optionalText(item.reply, stage.reply?.text);
    const evidence = ["Step ID: " + stage.id];
    if (stage.read_reply_ids.length) evidence.push("Inputs: " + stage.read_reply_ids.join(", "));
    if (stage.reply) evidence.push("Reply: " + stage.reply.id);
    if (stage.receipt) evidence.push(receiptLine(stage.receipt));
    item.evidence.textContent = evidence.join(" · ");
  }
}

function renderMessages(run, names) {
  $("empty-log").hidden = Boolean(run.messages.length);
  if (!run.messages.length && terminal.has(run.status)) $("empty-log").textContent = "No messages exchanged.";
  for (const message of run.messages.slice($("messages").childElementCount)) {
    const li = create("li");
    const sender = names.get(message.from) || message.from;
    const recipient = names.get(message.to) || message.to;
    const self = message.from === message.to;
    const details = create("details");
    details.open = message.kind !== "handoff";
    const body = create("pre", message.text);
    body.dir = "auto";
    const source = create("details");
    source.append(create("summary", "Message source"),
      create("p", message.step_id + " → " + message.target_step + " · " + message.reply_id, "muted"));
    details.append(create("summary", self ? "Earlier work" : "Read " + message.kind), body, source);
    li.append(create("strong", self ? sender + " · Continued work" : sender + " → " + recipient), details);
    $("messages").append(li);
  }
}

function showAnswer(run) {
  const artifact = run.artifact;
  const expected = "/api/runs/" + run.run_id + "/download";
  const synthesis = run.stages.find(stage => stage.kind === "synthesis");
  if (run.status !== "succeeded" || !run.answer || !synthesis?.reply?.id ||
      synthesis.status !== "succeeded" || artifact?.source_reply_id !== synthesis.reply.id ||
      artifact.download_url !== expected) return;
  $("answer").textContent = run.answer;
  $("artifact-file").textContent = artifact.filename + " · " +
    artifact.bytes.toLocaleString("en") + " bytes · Plain text preview. Verify before use.";
  $("download").href = expected;
  $("download").hidden = false;
  $("artifact").hidden = false;
}

$("copy").onclick = async () => {
  try {
    await navigator.clipboard.writeText($("answer").textContent);
    $("copy-message").textContent = "Answer copied.";
  } catch {
    $("copy-message").textContent = "Clipboard unavailable. Select the answer text to copy it manually.";
  }
};

function showRun(run) {
  const waiting = run.status === "awaiting_confirmation";
  const finished = terminal.has(run.status);
  const names = new Map((run.plan?.roles || []).map(role => [role.id, role.name]));
  names.set("orchestrator", "Orchestrator");
  active.snapshot = run;
  badge($("run-status"), run.status);
  $("run-mode").textContent = gateway(run.provider || run) +
    (run.provider?.model ? " · " + run.provider.model : "");
  $("original").textContent = run.question;
  optionalText($("original-skill"), run.skill?.content);
  $("inputs").hidden = false;
  $("check-status").hidden = true;
  $("edit").hidden = $("new-task").hidden = !finished && !waiting;
  $("confirm").hidden = !waiting;
  $("confirm").disabled = false;
  let notice = "";
  if (run.issue) {
    const author = names.get(run.issue.role);
    notice = (author ? author + ": " : "") + run.issue.message + " (" + run.issue.code + ")";
  } else if (waiting) {
    notice = run.source === "extracted" ?
      "Review the roles extracted from your document. No agents will start until you confirm." :
      "Review the team and plan. Confirm to start the agents or edit your inputs to create a new plan.";
  }
  optionalText($("run-message"), notice);
  $("plan").hidden = !run.plan;
  if (run.plan) {
    $("intent").textContent = run.plan.intent;
    $("deliverable").textContent = run.plan.deliverable;
    $("acceptance").replaceChildren(...run.plan.acceptance.map(text => create("li", text)));
  }
  renderTeam(run, names);
  renderStages(run, names);
  renderMessages(run, names);
  showAnswer(run);
}

function beginTracking(id, restoring = false) {
  clearTimeout(timer);
  active = {id, polling: false, misses: 0, steps: new Map()};
  saveTracking(id);
  $("compose").hidden = true;
  $("run").hidden = false;
  for (const key of ["artifact", "download", "confirm", "check-status", "edit",
                     "new-task", "plan", "inputs", "run-message"]) $(key).hidden = true;
  $("download").removeAttribute("href");
  $("inputs").open = false;
  for (const key of ["answer", "copy-message", "team", "messages", "stages", "progress",
                     "run-mode", "original", "original-skill"]) $(key).replaceChildren();
  $("empty-log").hidden = false;
  $("empty-log").textContent = "Handoffs and feedback will appear here.";
  $("source").textContent = "Waiting for the plan…";
  $("run-id").textContent = "Run ID: " + id;
  badge($("run-status"), restoring ? "unknown" : "submitting");
  $("run-title").focus();
  window.scrollTo(0, 0);
  return active;
}

// POST is issued once. Any ambiguous result is resolved with GET on that ID only.
async function track(session, action = "read", body) {
  if (session !== active || session.polling) return;
  session.polling = true;
  clearTimeout(timer);
  let delay = 600;
  const path = "/api/runs/" + session.id;
  try {
    const endpoint = action === "start" ? "/api/runs" : action === "confirm" ? path + "/confirm" : path;
    const {status, data} = await api(endpoint, body);
    if (active !== session) return;
    if (action === "start" && status === 409 && data.error?.code === "provider_changed") {
      optionalText($("run-message"), "Model settings changed. Checking the current configuration…");
      await refreshProvider();
      compose(body);
      optionalText($("editor-error"), provider ?
        "The model settings changed. Review the updated settings before resubmitting. No model was called." :
        "Model settings changed and are now unavailable. Check the local server and configure a model before resubmitting.");
      return;
    }
    if (status >= 400 && status < 500 && status !== 408 && data.error?.code && action !== "read") {
      if (action === "start") compose(body);
      else showRun(session.snapshot);
      optionalText($(action === "start" ? "editor-error" : "run-message"), data.error.message || data.error.code);
      return;
    }
    if (![200, 202].includes(status) || data.run_id !== session.id || !Array.isArray(data.stages) ||
        !["queued", "planning", "running", "awaiting_confirmation", ...terminal].includes(data.status)) {
      throw new Error("Status unavailable");
    }
    session.misses = 0;
    showRun(data);
    if (terminal.has(data.status) || data.status === "awaiting_confirmation") return;
  } catch {
    if (active !== session) return;
    badge($("run-status"), "unknown");
    $("inputs").hidden = false;
    $("confirm").hidden = true;
    $("check-status").hidden = false;
    const paused = ++session.misses >= 6;
    $("new-task").hidden = !paused;
    optionalText($("run-message"), paused ?
      "Status unavailable. Check the original run ID before starting another task. Nothing was resent." :
      "Checking this run ID only. Please do not resubmit the task.");
    if (paused) return;
    delay = 1750;
  } finally {
    session.polling = false;
  }
  timer = setTimeout(() => track(session), delay);
}

$("run-form").onsubmit = event => {
  event.preventDefault();
  if ($("run-button").disabled) return;
  const question = value($("question"));
  const content = value($("skill"));
  if (!question.trim() || size(question) > 16384) {
    $("question").setCustomValidity("Enter a non-empty task up to 16 KiB (UTF-8).");
    $("question").reportValidity();
    return;
  }
  if (size(content) > 24576 || (content && !content.trim())) {
    $("skill-box").open = true;
    $("skill").setCustomValidity("Enter a document up to 24 KiB (UTF-8) or clear the field.");
    $("skill").reportValidity();
    return;
  }
  if (!provider?.configured) {
    editProvider();
    return;
  }
  const id = crypto.randomUUID().replaceAll("-", "");
  const body = {run_id: id, question, provider_revision: provider.revision};
  if (content) body.skill = {format: $("format").value, content};
  if ($("preview").checked) body.preview = true;
  $("run-button").disabled = true;
  void track(beginTracking(id), "start", body);
};
$("confirm").onclick = () => {
  if (!active || active.polling || active.snapshot?.status !== "awaiting_confirmation") return;
  $("confirm").disabled = true;
  $("edit").hidden = $("new-task").hidden = true;
  void track(active, "confirm", {});
};
$("check-status").onclick = () => {
  if (!active) return;
  active.misses = 0;
  void track(active);
};

syncEditor();
void loadExamples();
void refreshProvider();
let previousId;
try { previousId = sessionStorage.getItem(storageKey); } catch { /* Restoration is optional. */ }
if (previousId && idPattern.test(previousId)) void track(beginTracking(previousId, true));
