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
  retrying: "Retrying", cancelled: "Cancelled", paused: "Paused",
  partial_success: "Partial delivery", cancelling: "Cancelling",
};
const phase = {
  planning: "Planning", revision: "Revision", synthesis: "Synthesis", work: "Assignment",
  review: "Quality review",
};
const terminal = new Set(["succeeded", "blocked", "failed", "partial_success", "cancelled"]);
const activeStates = new Set(["queued", "planning", "running", "retrying", "cancelling"]);
const legacyPause = "waiting_for_user";
const uncertain = new Set(["provider_outcome_unknown", "provider_timeout", "provider_transport_error", "run_interrupted"]);
const limits = ["max_roles", "max_steps", "max_rounds", "max_calls"];
const storageKey = "macp-multitask-run-id";
const idPattern = /^[0-9a-f]{32}$/;
const stepPattern = /^[a-zA-Z][a-zA-Z0-9_-]{0,63}$/;
const filenamePattern = /^[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}\.[a-zA-Z0-9]{1,12}$/;
let active = null;
let timer;
let provider = null;
let continuation = null;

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
const deepSeek = "https://api.deepseek.com";

function isDeepSeek(base) {
  return base === deepSeek || base === deepSeek + "/v1";
}

function gatewayOption(config) {
  if (!config?.base_url) return gatewayOptions[0];
  const base = isDeepSeek(config.base_url) ? deepSeek : config.base_url;
  return gatewayOptions.find(option => option.value === base);
}

function selectedEndpoint() {
  const choice = $("gateway").value;
  // The two accepted DeepSeek bases share a menu item, not a session identity.
  return choice === deepSeek && isDeepSeek(provider?.base_url) ? provider.base_url : choice;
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

function updateThinking() {
  const supported = $("gateway").value === deepSeek;
  $("reasoning-options").hidden = !supported;
  $("thinking").disabled = !supported;
  $("reasoning-effort").disabled = !supported || $("thinking").value === "disabled";
  $("thinking-note").textContent = $("thinking").value === "disabled" ?
    "DeepSeek will answer directly. No effort level will be sent." :
    "Reasoning shares the output budget. Low can leave more room for the answer.";
}

function selectGateway() {
  $("key").value = "";
  const endpoint = selectedEndpoint();
  $("gateway-url").textContent = endpoint ? "Destination: " + endpoint : "Select a gateway.";
  $("model").value = $("gateway").selectedOptions[0]?.dataset.model || "";
  $("thinking").value = "enabled";
  $("reasoning-effort").value = "low";
  updateThinking();
  optionalText($("settings-error"), "");
}

function editProvider() {
  $("gateway").value = gatewayOption(provider)?.value || "";
  selectGateway();
  if (provider?.model) $("model").value = provider.model;
  if (provider?.thinking) {
    $("thinking").value = provider.thinking.type;
    $("reasoning-effort").value = provider.reasoning_effort || "low";
    updateThinking();
  }
  $("limit").value = provider?.max_output_tokens || "";
  $("request-limit").value = provider?.max_request_bytes || "";
  $("context-limit").value = provider?.max_context_tokens || "";
  $("settings").showModal();
}

$("open-settings").onclick = editProvider;
$("gateway").onchange = selectGateway;
$("thinking").onchange = updateThinking;
$("cancel").onclick = () => $("settings").close();
$("settings").onclose = () => { $("key").value = ""; };
$("settings-form").onsubmit = async event => {
  event.preventDefault();
  if ($("save").disabled) return;
  const config = {
    base_url: selectedEndpoint(),
    model: $("model").value.trim(),
    api_key: $("key").value,
  };
  $("key").value = "";
  if (isDeepSeek(config.base_url)) {
    config.thinking = {type: $("thinking").value};
    if (config.thinking.type === "enabled") config.reasoning_effort = $("reasoning-effort").value;
  }
  if ($("limit").value) config.max_output_tokens = $("limit").valueAsNumber;
  if ($("request-limit").value) config.max_request_bytes = $("request-limit").valueAsNumber;
  if ($("context-limit").value) config.max_context_tokens = $("context-limit").valueAsNumber;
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
  $("clear").hidden = !$("question").value && !skill && !$("output-extension").value;
  $("size").textContent = (size(value($("question"))) / 1024).toFixed(1) + " / 16 KiB";
  $("skill-note").textContent = !skill ? "Optional" :
    $("format").selectedOptions[0].text + " · " + (bytes / 1024).toFixed(1) + " / 24 KiB";
  const hybrid = $("hybrid").checked;
  $("team-mode").textContent = continuation ? "Saved team" : hybrid ? "Hybrid mode" :
    skill ? "Document mode" : "Auto mode";
  $("run-button").textContent = $("preview").checked || hybrid ? "Create plan" : "Run task";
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
$("output-extension").onchange = syncEditor;
$("preview").onchange = syncEditor;
$("hybrid").onchange = () => {
  $("skill").setCustomValidity("");
  syncEditor();
};
for (const id of limits) $(id).oninvalid = () => { $("limits").open = true; };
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

function requestedExtension(draft) {
  // A format chosen by the planner is still Auto when the user edits the task.
  return draft.output_extension ?? draft.planning_options?.output_extension ?? "";
}

function compose(draft = {}, prior = null) {
  clearTimeout(timer);
  active = null;
  continuation = prior;
  saveTracking(null);
  $("compose").hidden = false;
  $("run").hidden = true;
  $("run-button").disabled = false;
  setField($("question"), draft.question ?? "");
  setField($("skill"), prior ? "" : draft.skill?.content ?? "");
  $("input-title").textContent = prior ? "Continue task" : "New task";
  $("editor-intro").hidden = $("samples").hidden = $("skill-box").hidden = Boolean(prior);
  $("continuation").hidden = $("session-context").hidden = !prior;
  if (prior) {
    $("continue-context").textContent = "Session " + prior.session_id.slice(0, 8) +
      " · Share the team's saved context and " +
      (prior.version ? "file version " + prior.version : "the latest file") + " with the model.";
    $("session-team").textContent = prior.team || "The same team will continue this session.";
    $("session-task").textContent = prior.question;
  }
  $("file-note").textContent = "";
  $("output-extension").value = requestedExtension(draft);
  $("format").value = draft.skill?.format || "markdown";
  $("skill-box").open = !prior && Boolean(draft.skill);
  $("hybrid").checked = !prior && Boolean(draft.hybrid || draft.planning_options?.hybrid);
  $("quality-review").checked = Boolean(draft.quality_review || draft.limits?.quality_review);
  for (const id of limits) {
    $(id).value = draft[id] ?? draft.planning_options?.[id] ?? draft.limits?.[id] ?? $(id).defaultValue;
  }
  $("preview").checked = Boolean(draft.preview || draft.status === "awaiting_confirmation");
  syncEditor();
  $("question").focus();
}

$("new-task").onclick = () => compose();
$("clear").onclick = () => compose({}, continuation);
$("leave-session").onclick = () => compose({question: value($("question"))});
function editDraft(run) {
  compose(run, run.source === "session" ? {
    session_id: run.session_id, version: run.artifact_version, question: run.question,
    team: run.plan?.roles.map(role => role.name).join(" · "),
  } : null);
}
$("edit").onclick = async () => {
  const current = active;
  const run = current.snapshot;
  if (run.status === "awaiting_confirmation" && run.source === "session") {
    // A session cannot append another version while its current preview is open.
    await track(current, "cancel", {});
    if (active !== current || current.snapshot.status !== "cancelled") return;
  }
  editDraft(run);
};
$("continue-task").onclick = () => {
  const run = active.snapshot;
  compose({}, {
    session_id: run.session_id || run.run_id, version: run.version || 1,
    team: run.plan.roles.map(role => role.name).join(" · "), question: run.question,
  });
};

function download(label, path) {
  const link = create("a", label);
  link.href = path;
  link.download = "";
  return link;
}

function historyEntry(session) {
  const item = create("li");
  const heading = create("h3", session.title || "Saved session");
  heading.dir = "auto";
  item.append(heading, create("p", "Session " + session.session_id.slice(0, 8), "muted"));
  const tasks = create("ol");
  for (const run of session.runs) {
    if (!idPattern.test(run.run_id)) continue;
    const row = create("li");
    const button = create("button", "Task " + run.version + " · " + run.question, "plain");
    button.onclick = () => {
      $("history").close();
      void track(beginTracking(run.run_id, true));
    };
    const links = create("div", "", "inline");
    const status = create("span", "", "badge");
    badge(status, run.status);
    links.append(status, create("span", new Date(run.created_at).toLocaleString(), "muted"));
    if (run.artifact && ["succeeded", "partial_success"].includes(run.status)) {
      links.append(download("v" + run.version + " · " + run.artifact.filename,
        "/api/runs/" + run.run_id + "/download"));
      if (session.can_continue) {
        const useVersion = create("button", "Continue from v" + run.version, "plain");
        useVersion.onclick = () => {
          $("history").close();
          compose({}, {session_id: session.session_id, version: run.version, question: run.question});
        };
        links.append(useVersion);
      }
    }
    row.append(button, links);
    tasks.append(row);
  }
  item.append(tasks);
  return item;
}

$("close-history").onclick = () => $("history").close();
$("open-history").onclick = async () => {
  $("session-list").replaceChildren();
  $("history-note").textContent = "Reading saved sessions…";
  $("history").showModal();
  try {
    const {status, data} = await api("/api/sessions");
    if (status !== 200 || !Array.isArray(data.sessions)) throw new Error("No history");
    const saved = data.sessions.filter(session => idPattern.test(session.session_id));
    $("history-note").textContent = saved.length ?
      "Open a task to inspect its record or continue the same team from a saved file." :
      "No saved sessions yet. Run a task to start your first session.";
    $("session-list").replaceChildren(...saved.map(historyEntry));
  } catch {
    $("history-note").textContent = "Could not read history. Close this panel and reopen it to retry.";
  }
};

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
  if (status === legacyPause) status = "paused";
  element.dataset.status = status;
  element.textContent = labels[status] || status;
}

function stageName(stage, names) {
  const name = names.get(stage.role) || stage.role;
  return stage.kind === "work" ? name : name + " · " + (phase[stage.kind] || stage.kind);
}

function receipts(stage) {
  return stage.receipts?.length ? stage.receipts : stage.receipt ? [stage.receipt] : [];
}

function usage(stages) {
  const calls = stages.flatMap(receipts).filter(receipt => receipt.request_attempts);
  if (!calls.length) return "";
  const measured = calls.filter(call => Number.isFinite(call.usage?.total_tokens));
  const tokens = measured.reduce((sum, call) => sum + call.usage.total_tokens, 0);
  const elapsed = calls.reduce((sum, call) => sum + call.elapsed_ms, 0);
  const reported = measured.length === 0 ? "Token count unavailable" :
    tokens.toLocaleString("en") + " tokens" + (measured.length < calls.length ? " (incomplete)" : "");
  return calls.length + (calls.length === 1 ? " call" : " calls") + " · " + reported +
    (Number.isFinite(elapsed) ? " · " + (elapsed / 1000).toFixed(2) + " s cumulative" : "");
}

function renderTeam(run, names) {
  const source = {auto: "Selected for your task", document: "Defined by your document",
    extracted: "Extracted from your document", hybrid: "Supplied roles and proposed additions",
    session: "Restored from this session"};
  $("source").textContent = run.plan ? source[run.source] :
    terminal.has(run.status) ? "No team was assigned." : "The model is planning your team…";
  $("team").replaceChildren(...(run.plan?.roles || []).map(role => {
    const item = create("li", "", "member");
    const copy = create("div");
    const head = create("div", "", "inline");
    const stages = run.stages.filter(stage => stage.role === role.id);
    const status = ["running", "retrying", "failed", "blocked", "cancelled",
      "pending", "skipped"].find(state => stages.some(stage => stage.status === state)) || "succeeded";
    const tag = create("span", "", "badge");
    badge(tag, status);
    head.append(create("h3", names.get(role.id)), tag);
    const cost = usage(stages);
    const origin = run.source === "hybrid" && run.supplied_role_ids ?
      run.supplied_role_ids.includes(role.id) ? " · Supplied" : " · Proposed addition" : "";
    copy.append(head, create("p", role.id + origin + (cost ? " · " + cost : ""), "muted"),
      create("p", role.responsibility));
    if (role.capabilities?.length) copy.append(create("p", role.capabilities.join(" · "), "muted"));
    if (role.constraints?.length) copy.append(create("p", "Constraints: " + role.constraints.join(" · "), "muted"));
    const grants = run.tool_grants?.[role.id];
    if (Array.isArray(grants) && grants.length) {
      copy.append(create("p", "Tools granted: " + grants.join(", "), "muted"));
    }
    item.append(icon(), copy);
    return item;
  }));
}

function receiptLine(receipt) {
  const status = receipt.http_status == null ? "No HTTP response" : "HTTP " + receipt.http_status;
  const code = receipt.error_type ? " · " + receipt.error_type : "";
  const completed = receipt.usage?.completion_tokens;
  const used = Number.isInteger(completed) ? " · Completion " + completed + " tokens" : "";
  const reasoning = Number.isInteger(receipt.reasoning_tokens) ?
    " (including " + receipt.reasoning_tokens + " reasoning)" : "";
  return status + " · " + receipt.outcome + code + " · " + receipt.request_id + " · " +
    "Output cap " + receipt.max_output_tokens + used + reasoning +
    (receipt.finish_reason ? " · " + receipt.finish_reason : "");
}

function failedStage(stage) {
  return stage.status === "failed" || stage.status === "blocked";
}

function unknownDelivery(stage, run) {
  return failedStage(stage) && (uncertain.has(stage.error ?? run.issue?.code) || uncertain.has(stage.receipt?.error_type) ||
    stage.receipt?.outcome === "send_unknown");
}

function budgetSpent(run) {
  return Number.isInteger(run.limits?.max_calls) && run.calls >= run.limits.max_calls;
}

function recoverable(run) {
  if (budgetSpent(run)) return false;
  if (run.plan && !run.confirmed && (run.preview || ["extracted", "hybrid"].includes(run.source))) return false;
  return run.status === legacyPause ||
    (["blocked", "failed", "partial_success"].includes(run.status) && run.stages.some(failedStage));
}

// Key on step ID, not agent: an agent can deliver several outputs and revisions.
function renderStages(run, names) {
  const stages = new Map(run.stages.map((stage, index) => [stage.id, index + 1]));
  const optional = new Set(run.plan?.steps?.filter(step => step.optional).map(step => step.id));
  const retryAllowed = run.status !== legacyPause && recoverable(run);
  const done = run.stages.filter(stage => stage.status === "succeeded").length;
  $("progress").textContent = done + " of " + stages.size + " complete";
  $("progress-bar").max = stages.size;
  $("progress-bar").value = done;
  $("total-usage").textContent = usage(run.stages);
  for (const [id, item] of active.steps) {
    if (!stages.has(id)) {
      item.row.remove();
      active.steps.delete(id);
    }
  }
  for (const stage of run.stages) {
    let item = active.steps.get(stage.id);
    if (!item) {
      const row = create("li", "", "stage");
      row.dataset.step = stage.id;
      row.dataset.role = stage.role;
      row.tabIndex = -1;
      const heading = create("div", "", "row");
      const tag = create("span", "", "badge");
      const title = create("h3");
      heading.append(title, tag);
      const assignment = create("p");
      const inputs = create("p", "", "muted");
      const detail = create("details");
      const evidence = create("p", "", "muted");
      const reply = create("pre");
      reply.dir = "auto";
      detail.append(create("summary", "Reply & receipt"), evidence, reply);
      const diagnostics = create("p", "", "notice");
      const actions = create("div", "", "inline");
      row.append(heading, assignment, inputs, diagnostics, actions, detail);
      $("stages").append(row);
      item = {row, tag, title, assignment, inputs, detail, reply, evidence, diagnostics, actions};
      active.steps.set(stage.id, item);
    }
    item.title.textContent = stageName(stage, names);
    item.assignment.textContent = stage.replaces ?
      "Address peer feedback and update step " + stages.get(stage.replaces) + "." : stage.task;
    item.row.dataset.role = stage.role;
    item.row.id = "step-" + stages.get(stage.id);
    item.row.dataset.status = stage.status;
    badge(item.tag, stage.status);
    const deps = stage.depends_on.map(id => stages.get(id));
    const cost = usage([stage]);
    item.inputs.textContent = "Step " + stages.get(stage.id) +
      (optional.has(stage.id) ? " · Optional" : "") +
      (deps.length ? " · After step" + (deps.length > 1 ? "s " : " ") + deps.join(", ") : "") +
      (cost ? " · " + cost : "");
    item.detail.hidden = !stage.reply && !stage.receipt && !stage.checkpoint;
    const reply = stage.reply?.text || (stage.checkpoint && "Incomplete checkpoint:\n" + stage.checkpoint);
    if (item.reply.textContent !== (reply || "")) optionalText(item.reply, reply);
    const evidence = ["Step ID: " + stage.id];
    if (stage.read_reply_ids.length) evidence.push("Inputs: " + stage.read_reply_ids.join(", "));
    if (stage.reply) evidence.push("Reply: " + stage.reply.id);
    evidence.push(...receipts(stage).map(receiptLine));
    item.evidence.textContent = evidence.join("\n");
    const notes = (stage.diagnostics || []).map(d => d.code + ": " + d.message);
    if (stage.error && !(stage.diagnostics || []).some(d => d.code === stage.error)) notes.unshift(stage.error);
    optionalText(item.diagnostics, notes.join("\n"));
    // Keep the link and its keyboard focus while other stages are polling.
    const actionState = [stage.status, stages.get(stage.id), retryAllowed && failedStage(stage)].join(":");
    if (item.actionState !== actionState) item.actions.replaceChildren();
    item.actionState = actionState;
    if (retryAllowed && failedStage(stage)) {
      const retry = item.actions.firstElementChild || create("button", "Retry step", "retry");
      retry.hidden = false;
      retry.onclick = () => recover("retry", stage);
      if (!retry.parentNode) item.actions.append(retry);
    }
    if (!item.actions.childElementCount && stage.status === "succeeded" && stage.reply && stepPattern.test(stage.id)) {
      item.actions.append(download("Download step " + stages.get(stage.id),
        "/api/runs/" + active.id + "/steps/" + stage.id));
    }
    item.actions.hidden = !item.actions.childElementCount;
    const position = stages.get(stage.id) - 1;
    if ($("stages").children[position] !== item.row) {
      $("stages").insertBefore(item.row, $("stages").children[position] || null);
    }
  }
}

function svgElement(tag, attrs, text) {
  const element = document.createElementNS("http://www.w3.org/2000/svg", tag);
  for (const [key, value] of Object.entries(attrs)) element.setAttribute(key, value);
  if (text) element.textContent = text;
  return element;
}

function fitGraphLabel(text) {
  // Measure glyphs rather than counting characters: role names may mix scripts.
  const chars = Array.from(text.textContent);
  if (text.getComputedTextLength() <= 136) return;
  let min = 0;
  let max = chars.length;
  while (min + 1 < max) {
    const mid = Math.floor((min + max) / 2);
    text.textContent = chars.slice(0, mid).join("") + "…";
    if (text.getComputedTextLength() <= 136) min = mid;
    else max = mid;
  }
  text.textContent = chars.slice(0, min).join("") + "…";
}

// A column contains one dependency level, not one agent. Plan order need not be topological.
function renderGraph(run, names) {
  const area = $("dag");
  $("graph").hidden = !run.plan;
  if (!run.plan) return;
  const fingerprint = JSON.stringify(run.stages.map(s => [s.id, s.role, s.depends_on, s.status]));
  if (active.graph === fingerprint) return;
  active.graph = fingerprint;
  const nodes = run.stages.map((stage, i) => ({
    stage, index: i + 1, parents: stage.depends_on.length || stage.kind !== "work" ?
      stage.depends_on : [run.stages[0].id],
  }));
  const placed = new Map();
  const columns = [];
  while (placed.size < nodes.length) {
    const ready = nodes.filter(n => !placed.has(n.stage.id) && n.parents.every(id => placed.has(id)));
    if (!ready.length) {
      area.textContent = "This snapshot has unresolved dependencies. See the step list for details.";
      return;
    }
    const column = columns.push(ready) - 1;
    ready.forEach((n, i) => placed.set(n.stage.id, {x: 6 + column * 196, y: 6 + i * 82}));
  }
  // Reserve outer lanes for long edges, keeping arrows out from behind intermediate nodes.
  const skipsLevel = node => node.parents.some(id => placed.get(node.stage.id).x - placed.get(id).x > 196);
  const lanes = nodes.some(skipsLevel) ? 3 : 0;
  const height = Math.max(...columns.map(column => column.length)) * 82 + lanes * 16;
  for (const column of columns) {
    const offset = (height - column.length * 82) / 2;
    for (const node of column) placed.get(node.stage.id).y += offset;
  }
  const graph = svgElement("svg", {width: columns.length * 196 - 28, height});
  const edges = svgElement("g", {"aria-hidden": "true"});
  graph.append(edges);
  for (const node of nodes) {
    const {stage, index} = node;
    const {x, y} = placed.get(stage.id);
    for (const id of node.parents) {
      const from = placed.get(id);
      const start = from.x + 156;
      const target = x - 6;
      let line = "M" + start + " " + (from.y + 33);
      if (x - from.x > 196) {
        const lane = 6 + (index % lanes) * 7;
        line += " h13 V" + (from.y + 33 < height / 2 ? lane : height - lane) +
          " H" + (x - 14) + " V" + (y + 33) + " H" + target;
      } else {
        line += " C" + (start + 24) + " " + (from.y + 33) + " " + (target - 24) + " " +
          (y + 33) + " " + target + " " + (y + 33);
      }
      edges.append(svgElement("path", {d: line}), svgElement("polygon", {
        points: "0,0 -7,-4 -7,4", transform: "translate(" + x + " " + (y + 33) + ")",
      }));
    }
    const name = stage.kind === "work" ? names.get(stage.role) || stage.role : phase[stage.kind] || stage.kind;
    const status = labels[stage.status] || stage.status;
    const label = "Step " + index + ": " + name + " · " + status + " · " + stage.task;
    const link = svgElement("a", {href: "#step-" + index, "aria-label": label, "data-status": stage.status});
    link.append(svgElement("title", {}, label), svgElement("rect", {x, y, width: 156, height: 66, rx: 3}),
      svgElement("text", {x: x + 10, y: y + 24}, index + " · " + name),
      svgElement("text", {x: x + 10, y: y + 47, class: "graph-status"}, status));
    graph.append(link);
  }
  const scroll = area.scrollLeft;
  const focus = area.contains(document.activeElement) && document.activeElement.getAttribute("href");
  area.replaceChildren(graph);
  graph.querySelectorAll("text").forEach(fitGraphLabel);
  area.scrollLeft = scroll;
  if (focus) Array.from(graph.querySelectorAll("a")).find(a => a.getAttribute("href") === focus)?.focus();
}

function renderMessages(run, names) {
  const prior = active.messages || [];
  if (prior.some((m, i) => run.messages[i]?.reply_id !== m.reply_id || run.messages[i]?.text !== m.text)) {
    $("messages").replaceChildren();
  }
  active.messages = run.messages;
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

// These are labels only. The server enforces the run-local role allowlist.
const toolNames = new Map([
  ["text.analyze", "Count words & lines"], ["data.analyze", "Analyze numbers"],
  ["artifact.validate", "Inspect file structure"], ["file.read", "Read session files"],
  ["file.write", "Create run files"], ["web.search", "Search approved pages locally"],
  ["web.read", "Read approved pages"], ["deepseek.search", "DeepSeek web search"],
  ["python.run", "Run isolated Python"],
  ["browser.test", "Test HTML in isolation"],
]);

function supportsSearch(run) {
  // Preview approval uses the run's frozen client, even if another tab changes settings.
  return isDeepSeek(run.provider?.base_url) && Boolean(run.provider.thinking);
}

function selectedTools() {
  return Array.from($("tool-grants").querySelectorAll("input:checked")).filter(
    control => control.value !== "deepseek.search" || supportsSearch(active.snapshot));
}

function updatePermissions() {
  const selected = selectedTools();
  $("page-grants").hidden = !selected.some(control => control.value.startsWith("web."));
  $("permission-summary").textContent = "Tool access · " + (selected.length ?
    selected.length + (selected.length === 1 ? " permission" : " permissions") : "None granted");
}

function renderPermissions(run) {
  $("permissions").hidden = run.status !== "awaiting_confirmation";
  if ($("permissions").hidden || active.grantsRendered) return;
  const deepSeekSearch = supportsSearch(run);
  $("deepseek-search-note").hidden = !deepSeekSearch;
  $("tool-grants").replaceChildren(...run.plan.roles.map(role => {
    const group = create("fieldset");
    group.append(create("legend", role.name + " · " + role.id));
    const research = run.plan.steps.filter(step => step.role === role.id && step.needs_public_evidence);
    if (research.length) {
      group.append(create("p", "Public sources required for: " + research.map(step => step.id).join(", ") +
        ". Without page content, the delivery will be marked partial.", "muted"));
    }
    const tools = create("div", "", "fields");
    for (const [name, description] of toolNames) {
      if (name === "deepseek.search" && !deepSeekSearch) continue;
      const choice = create("label", "", "choice");
      const input = create("input");
      input.type = "checkbox";
      input.dataset.role = role.id;
      input.value = name;
      if (name === "deepseek.search") input.setAttribute("aria-describedby", "deepseek-search-note");
      input.onchange = updatePermissions;
      choice.append(input, description);
      tools.append(choice);
    }
    group.append(tools);
    return group;
  }));
  updatePermissions();
  active.grantsRendered = true;
}

function confirmation() {
  const selected = selectedTools();
  if (!selected.length) return {};
  const grants = Object.create(null);
  for (const control of selected) (grants[control.dataset.role] ??= []).push(control.value);
  const sources = $("page-grants").hidden ? [] :
    $("web-sources").value.split("\n").map(line => line.trim()).filter(Boolean);
  if (!$("page-grants").hidden && (!sources.length || sources.length > 8 ||
    new Set(sources).size !== sources.length ||
    sources.some(url => url.length > 512 || !/^https:\/\/[^\s?#@\\]+$/.test(url)))) {
    $("permissions").open = true;
    $("web-sources").setCustomValidity("Approve 1–8 distinct HTTPS pages without query strings or credentials.");
    $("web-sources").reportValidity();
    return null;
  }
  return {tool_grants: grants, web_sources: sources};
}
$("web-sources").oninput = () => $("web-sources").setCustomValidity("");

function searchSummary(record) {
  if (record.tool_name !== "deepseek.search" || record.verification !== "observed") return "";
  let output;
  try { output = JSON.parse(record.output); } catch { return ""; }
  if (!Number.isInteger(output?.matches)) return "";
  const pages = (record.external_sources || []).filter(source => source.status === "retrieved").length;
  const counts = output.unsafe_url_reasons || {};
  const labels = {not_https: "non-HTTPS", authority: "host or credentials", path: "path",
    query: "query", fragment: "fragment", too_long: "too long", malformed: "malformed"};
  const reasons = Object.entries(labels).filter(([key]) => counts[key] > 0)
    .map(([key, label]) => label + ": " + counts[key]);
  const summary = "Matches: " + output.matches + " \u00b7 Page excerpts: " + pages;
  return reasons.length ? summary + " \u00b7 Filtered URLs (" + reasons.join(", ") + ")" : summary;
}

function renderEvidence(run, names) {
  const records = run.evidence || [];
  const permissions = Object.values(run.tool_grants || {}).flat();
  $("tool-note").textContent = records.length ?
    "Tool records show what actually ran. Check the scope of each result." :
    permissions.length ? "No tool results yet." : "No tools granted. External checks are unavailable.";
  for (const record of records.slice($("evidence").childElementCount)) {
    const item = create("li");
    const details = create("details");
    const label = record.error_code || searchSummary(record) || record.verification;
    const author = names.get(record.role) || record.role;
    details.append(create("summary", record.tool_name + " · " + label),
      create("p", author + " · " + record.stage_id + " · " + record.duration_ms + " ms", "muted"),
      create("p", record.operation_id, "muted"));
    for (const source of record.external_sources || []) {
      const scope = source.status === "snippet" ? "Search snippet only" :
        source.status === "retrieved" ? "Page excerpt" : "";
      const time = source.retrieved_at || source.fetched_at;
      details.append(create("p", [scope, source.url, time].filter(Boolean).join(" · ")));
    }
    details.append(create("pre", record.output));
    item.append(details);
    $("evidence").append(item);
  }
  const files = Object.keys(run.files || {}).filter(name => filenamePattern.test(name));
  $("files").hidden = !files.length;
  $("file-list").replaceChildren(...files.map(name => {
    const item = create("li");
    item.append(download(name, "/api/runs/" + run.run_id + "/files/" + name));
    return item;
  }));
  renderQuality(run);
}

function renderQuality(run) {
  const {initial_review: initial, review, artifact, omissions = [], evidence_gaps: gaps = []} = run.quality || {};
  $("quality").hidden = !initial && !review && !artifact && !omissions.length && !gaps.length;
  const findings = [];
  for (const gap of gaps) {
    const reason = gap.reason === "no_page_content" ?
      "The lookup returned no usable page text." : "No page retrieval was recorded.";
    findings.push("Missing public evidence for " + gap.step_id + ": " + reason);
  }
  for (const gap of omissions) {
    findings.push("Missing step " + gap.step_id + ": " + gap.error +
      (gap.fallback ? ". Earlier result retained: " + gap.fallback : ""));
  }
  const additions = initial?.additional_steps || review?.additional_steps || [];
  if (additions.length) {
    findings.push("Added after review: " + additions.map(step => step.id).join(", "));
    if (!review) findings.push("Corrective work has not yet passed a follow-up review.");
  }
  if (review) {
    for (const result of review.criteria) {
      findings.push("Model review · " + result.status + ": " + run.plan.acceptance[result.index] +
        " — " + result.reason);
    }
    for (const conflict of review.conflicts) findings.push("Conflict: " + conflict);
  }
  if (artifact) {
    findings.push(artifact.message);
    const checks = artifact.checks;
    if (checks?.sum_conflict_lines?.length) {
      findings.push("Check the arithmetic on these lines: " + checks.sum_conflict_lines.join(", ") +
        ". The terms do not add up to the same total.");
    }
    if (Number.isInteger(checks?.words)) findings.push("Final file: " + checks.words + " words.");
    if (Array.isArray(checks?.text_analysis_ids)) {
      findings.push(checks.text_analysis_ids.length ?
        "Matching text analysis: " + checks.text_analysis_ids.join(", ") :
        "No text analysis matched the exact final file. Draft counts may differ.");
    }
    for (const citation of artifact.citations || []) {
      const note = citation.status === "retrieved" ? "Retrieved, claim not verified: " : "Unverified source: ";
      findings.push(note + citation.url);
    }
  }
  $("quality-findings").replaceChildren(...findings.map(text => create("li", text)));
  $("quality-report").textContent = JSON.stringify(run.quality || {}, null, 2);
}

function recover(action, stage) {
  if (!active || active.polling || !recoverable(active.snapshot)) return;
  if (!provider?.configured) return editProvider();
  const body = {provider_revision: provider.revision};
  if (stage) {
    body.step_id = stage.id;
    if (unknownDelivery(stage, active.snapshot)) {
      if (!$("accept-uncertainty").checked) {
        $("accept-uncertainty").focus();
        $("accept-uncertainty").reportValidity();
        return;
      }
      body.acknowledge_unknown = true;
    }
  }
  $("accept-uncertainty").checked = false;
  void track(active, action, body);
}
$("resume").onclick = () => recover("resume");
$("cancel-run").onclick = () => {
  if (!active || active.polling || terminal.has(active.snapshot?.status)) return;
  $("cancel-run").disabled = true;
  void track(active, "cancel", {});
};

function showAnswer(run) {
  const artifact = run.artifact;
  const expected = "/api/runs/" + run.run_id + "/download";
  const synthesis = run.stages.find(stage => stage.kind === "synthesis" &&
    stage.reply?.id && stage.reply.id === artifact?.source_reply_id);
  const partial = run.status === "partial_success";
  $("artifact").hidden = $("download").hidden = true;
  $("download").removeAttribute("href");
  if ((!partial && run.status !== "succeeded") || !run.answer || !synthesis?.reply?.id ||
      synthesis.status !== "succeeded" || artifact.download_url !== expected) return;
  $("artifact").dataset.status = run.status;
  $("answer-title").textContent = partial ? "Partial delivery · incomplete" : "Final answer";
  $("download").textContent = partial ? "Download partial file" : "Download file";
  $("answer").textContent = run.answer;
  $("artifact-file").textContent = artifact.filename + " · " +
    artifact.bytes.toLocaleString("en") + " bytes · Plain text preview. Verify before use.";
  optionalText($("artifact-check"), run.quality?.artifact?.message);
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
  const cancelling = !finished && (run.cancel_requested || run.status === "cancelling");
  const names = new Map((run.plan?.roles || []).map(role => [role.id, role.name]));
  names.set("orchestrator", "Orchestrator");
  active.snapshot = run;
  badge($("run-status"), cancelling ? "cancelling" : run.status);
  $("run-mode").textContent = gateway(run.provider || run) +
    (run.provider?.model ? " · " + run.provider.model : "") +
    " · Session " + (run.session_id || run.run_id).slice(0, 8) + " · Task " + (run.version || 1) +
    (run.limits?.max_calls ? " · Calls reserved: " + run.calls + "/" + run.limits.max_calls : "");
  $("export").href = "/api/runs/" + run.run_id + "/export";
  $("export").hidden = false;
  $("original").textContent = run.question;
  optionalText($("original-skill"), run.skill?.content);
  $("inputs").hidden = false;
  $("check-status").hidden = true;
  $("edit").hidden = $("new-task").hidden = !finished && !waiting;
  $("edit").textContent = waiting && run.source === "session" ? "Cancel & edit" : "Edit & replan";
  $("continue-task").hidden = !run.artifact || !["succeeded", "partial_success"].includes(run.status);
  $("continue-task").classList.toggle("primary", run.status === "succeeded");
  const unknown = run.stages.some(stage => unknownDelivery(stage, run));
  const canRecover = !cancelling && recoverable(run);
  $("uncertain").hidden = !canRecover || !unknown;
  $("resume").hidden = !canRecover || unknown;
  $("cancel-run").hidden = finished || (run.status === legacyPause && !$("resume").hidden);
  $("cancel-run").disabled = Boolean(cancelling);
  $("confirm").hidden = !waiting;
  $("confirm").disabled = budgetSpent(run);
  let notice = "";
  if (cancelling) {
    notice = "Cancellation requested. In-flight provider calls may still finish and incur charges.";
  } else if (run.status === legacyPause && !$("resume").hidden) {
    notice = "Resume this saved run to continue automatically.";
  } else if (run.issue) {
    const author = names.get(run.issue.role);
    notice = (author ? author + ": " : "") + run.issue.message + " (" + run.issue.code + ")";
  } else if (waiting) {
    notice = run.source === "hybrid" ? "Review added roles alongside your supplied team before confirming." :
      run.source === "extracted" ?
      "Review the roles extracted from your document. No agents will start until you confirm." :
      "Review the team and plan. Confirm to start the agents or edit your inputs to create a new plan.";
  }
  if (run.status === "partial_success") notice = "The delivery is incomplete. " + notice;
  if (budgetSpent(run) && !activeStates.has(run.status) && !["succeeded", "cancelled"].includes(run.status)) {
    const next = finished ? "Inspect the saved work or start a new task with a larger limit." :
      "Cancel this run before starting another task with a larger limit.";
    notice = (run.issue ? notice + " " : "") + "No model calls remain. " + next;
  }
  optionalText($("run-message"), notice);
  $("plan").hidden = !run.plan;
  if (run.plan) {
    $("intent").textContent = run.plan.intent;
    const output = run.plan.output;
    const extension = output?.extension || requestedExtension(run);
    $("deliverable").textContent = [
      run.plan.deliverable,
      extension && "Output format: ." + extension,
      output?.min_words && "Minimum " + output.min_words + " words",
      output?.max_words && "Maximum " + output.max_words + " words",
    ].filter(Boolean).join(" · ");
    $("acceptance").replaceChildren(...run.plan.acceptance.map(text => create("li", text)));
    optionalText($("guidance"), run.plan.guidance);
  }
  renderPermissions(run);
  renderTeam(run, names);
  renderStages(run, names);
  renderGraph(run, names);
  renderEvidence(run, names);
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
                     "new-task", "plan", "inputs", "run-message", "permissions",
                     "export", "graph", "quality", "files", "continue-task", "resume", "uncertain",
                     "cancel-run"]) $(key).hidden = true;
  $("download").removeAttribute("href");
  $("export").removeAttribute("href");
  $("inputs").open = $("permissions").open = $("quality").open = false;
  $("quality-details").open = false;
  $("web-sources").value = "";
  $("web-sources").setCustomValidity("");
  $("accept-uncertainty").checked = false;
  $("progress-bar").value = 0;
  for (const key of ["answer", "copy-message", "team", "messages", "stages", "progress",
                     "run-mode", "original", "original-skill",
                     "tool-grants", "evidence", "file-list", "dag", "quality-report", "total-usage",
                     "quality-findings", "artifact-check", "tool-note"]) $(key).replaceChildren();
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
    const endpoint = action === "start" ? "/api/runs" : action === "read" ? path : path + "/" + action;
    const {status, data} = await api(endpoint, body);
    if (active !== session) return;
    if (status === 409 && data.error?.code === "provider_changed") {
      optionalText($("run-message"), "Model settings changed. Checking the current configuration…");
      await refreshProvider();
      if (active !== session) return;
      if (action === "start") compose(body, continuation);
      else showRun(session.snapshot);
      optionalText($(action === "start" ? "editor-error" : "run-message"), provider ?
        data.error.message + " Review the updated settings before resubmitting. No model was called." :
        "Model settings changed and are now unavailable. Check the local server and configure a model before resubmitting.");
      return;
    }
    if (status >= 400 && status < 500 && status !== 408 && data.error?.code && action !== "read") {
      if (action === "start") compose(body, continuation);
      else showRun(session.snapshot);
      optionalText($(action === "start" ? "editor-error" : "run-message"), data.error.message || data.error.code);
      return;
    }
    if (![200, 202].includes(status) || data.run_id !== session.id || !Array.isArray(data.stages) ||
        ![...activeStates, "awaiting_confirmation", legacyPause, ...terminal].includes(data.status)) {
      throw new Error("Status unavailable");
    }
    // Old checkpoints resume unfinished assignments as ordinary pending steps.
    for (const stage of data.stages) {
      if (stage.status === legacyPause) stage.status = "pending";
    }
    session.misses = 0;
    showRun(data);
    if (!activeStates.has(data.status)) return;
  } catch {
    if (active !== session) return;
    badge($("run-status"), "unknown");
    $("inputs").hidden = false;
    for (const key of ["confirm", "resume", "continue-task", "cancel-run"]) $(key).hidden = true;
    for (const retry of $("stages").querySelectorAll(".retry")) retry.hidden = true;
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
  if (size(content) > 24576 || ((content || $("hybrid").checked) && !content.trim())) {
    $("skill-box").open = true;
    $("skill").setCustomValidity($("hybrid").checked && !content.trim() ?
      "Provide a structured document for hybrid mode." : "Enter a document up to 24 KiB (UTF-8) or clear the field.");
    $("skill").reportValidity();
    return;
  }
  if (!provider?.configured) {
    editProvider();
    return;
  }
  const id = crypto.randomUUID().replaceAll("-", "");
  const body = {run_id: id, question, provider_revision: provider.revision};
  if ($("output-extension").value) body.output_extension = $("output-extension").value;
  if (continuation) {
    body.session_id = continuation.session_id;
    if (continuation.version) body.artifact_version = continuation.version;
  } else if (content) {
    body.skill = {format: $("format").value, content};
    if ($("hybrid").checked) body.hybrid = true;
  }
  for (const field of limits) {
    if ($(field).value !== $(field).defaultValue) body[field] = $(field).valueAsNumber;
  }
  if ($("quality-review").checked) body.quality_review = true;
  if ($("preview").checked) body.preview = true;
  $("run-button").disabled = true;
  void track(beginTracking(id), "start", body);
};
$("confirm").onclick = () => {
  if (!active || active.polling || active.snapshot?.status !== "awaiting_confirmation") return;
  const body = confirmation();
  if (!body) return;
  $("confirm").disabled = true;
  $("edit").hidden = $("new-task").hidden = true;
  void track(active, "confirm", body);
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
