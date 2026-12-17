"use strict";

const $ = (id) => document.getElementById(id);
const roles = {
  planner: ["Planner", "Identify the deliverable and acceptance criteria."],
  producer: ["Producer", "Draft the deliverable using the plan."],
  reviewer: ["Reviewer", "Check the draft against the original assignment."],
  integrator: ["Integrator", "Read the group replies and assemble the final candidate."],
};
const stageLabels = {
  pending: "Pending", running: "Running", succeeded: "Replied",
  blocked: "Blocked", failed: "Failed", skipped: "Skipped",
};
const runLabels = {
  idle: "Not started", submitting: "Submitting", queued: "Queued", running: "Running",
  succeeded: "Run complete", blocked: "Run blocked", failed: "Run failed",
  unknown: "Status unconfirmed", rejected: "Not accepted",
};
const terminal = new Set(["succeeded", "blocked", "failed"]);
const providerModes = {hkgai: "Course HKGAI", offline: "Offline mock · not verified against HKGAI"};
const idPattern = /^[0-9a-f]{32}$/;
const storageKey = "macp-live-generic-run-id";
const requestLimit = 16384;
const stages = new Map();
let active = null;
let timer;
let uneditedPaste;

function setText(element, text) {
  if (element.textContent !== text) element.textContent = text;
}

function optionalText(element, text) {
  setText(element, text);
  element.hidden = !text;
}

function node(tag, className, text = "") {
  const element = document.createElement(tag);
  if (className) element.className = className;
  setText(element, text);
  return element;
}

for (const [index, [key, [name, assignment]]] of Object.entries(roles).entries()) {
  const card = node("li", "stage");
  card.dataset.role = key;
  card.dataset.step = String(index + 1);
  const heading = node("div", "stage-heading");
  const badge = node("span", "badge");
  heading.append(node("h3", "", name), badge);
  const input = node("p", "muted stage-meta");
  const output = node("p", "muted stage-meta");
  const receipt = node("p", "muted stage-meta");
  const details = node("details");
  const title = node("summary", "", "View stage reply (plain text)");
  const text = node("pre");
  details.append(title, text);
  card.append(heading, node("p", "muted", assignment), input, output, receipt, details);
  $("stages").append(card);
  stages.set(key, {card, badge, input, output, receipt, details, text});
}

function stateBadge(element, status, label) {
  element.dataset.status = status;
  setText(element, label);
}

function showStatus(status, message = "") {
  stateBadge($("run-status"), status, runLabels[status]);
  optionalText($("run-message"), message);
}

function receiptLine(receipt) {
  if (!receipt) return "";
  const status = receipt.http_status == null ? "No HTTP response" : `HTTP ${receipt.http_status}`;
  const attempts = `${receipt.request_attempts} ${receipt.request_attempts === 1 ? "attempt" : "attempts"}`;
  const code = receipt.error_type ? ` · ${receipt.error_type}` : "";
  return `Receipt: ${status} · ${attempts} · ${receipt.outcome}${code} · ${receipt.request_id}`;
}

function isHtmlSource(text) {
  return /^@@FILE [^\r\n]+\.html?\s*$/mi.test(text)
    || /```html?\b|<(?:!doctype\s+html|html\b|head\b|body\b|script\b|iframe\b)/i.test(text);
}

function showStages(run = null) {
  const replies = new Map(run?.stages.filter((stage) => stage.reply)
    .map((stage) => [stage.reply.id, roles[stage.role]?.[0]]) ?? []);
  for (const [role, item] of stages) {
    const stage = run?.stages.find((entry) => entry.role === role);
    const status = stage && Object.hasOwn(stageLabels, stage.status) ? stage.status : "pending";
    item.card.dataset.status = status;
    stateBadge(item.badge, status, stageLabels[status]);
    const predecessors = stage?.read_reply_ids ?? [];
    const handoff = predecessors.map((id) => `${replies.get(id) ?? "Previous reply"} · ${id}`);
    optionalText(item.input, handoff.length ? `Handoff inputs: ${handoff.join("; ")}` : "");
    optionalText(item.output, stage?.reply ? `Reply ID: ${stage.reply.id}` : "");
    optionalText(item.receipt, receiptLine(stage?.receipt));
    const text = stage?.reply?.text ?? "";
    // Never put generated markup in an execution context or preview HTML source.
    const html = isHtmlSource(text) || (role === "integrator" && /\.html?$/i.test(run?.artifact?.filename ?? ""));
    setText(item.text, html ? "This reply contains HTML. The workbench does not preview it. Only the final candidate is downloadable." : text);
    item.details.hidden = !text;
    if (!text) item.details.open = false;
  }
}

function showArtifact(run = null) {
  const link = $("download");
  const artifact = run?.artifact;
  const expected = run && `/api/runs/${run.run_id}/download`;
  const integrator = run?.stages.find((stage) => stage.role === "integrator");
  const ready = run?.status === "succeeded" && integrator?.status === "succeeded"
    && Boolean(integrator.reply?.id) && artifact?.source_reply_id === integrator.reply.id
    && artifact.download_url === expected;
  link.hidden = !ready;
  $("artifact").hidden = !ready;
  if (!ready) {
    link.removeAttribute("href");
    setText($("artifact-file"), "");
    return;
  }
  link.setAttribute("href", expected);
  const bytes = new Intl.NumberFormat("en").format(artifact.bytes);
  setText($("artifact-file"), `${artifact.filename} · ${bytes} bytes`);
}

function showRun(run) {
  const issue = run.issue;
  const role = issue && roles[issue.role]?.[0];
  showStatus(run.status, issue ? `${role ? `${role}: ` : ""}${issue.message} (${issue.code})` : "");
  optionalText($("run-mode"), providerModes[run.mode]);
  showStages(run);
  showArtifact(run);
  $("run-button").disabled = !terminal.has(run.status);
}

function saveTracking(runId) {
  try {
    if (runId) sessionStorage.setItem(storageKey, runId);
    else sessionStorage.removeItem(storageKey);
  } catch { /* Storage may be disabled; the current page can still track. */ }
}

function beginTracking(runId) {
  clearTimeout(timer);
  active = {id: runId, polling: false, misses: 0};
  saveTracking(runId);
  $("run-button").disabled = true;
  $("check-status").hidden = false;
  optionalText($("run-id"), `Run ID: ${runId}`);
  optionalText($("run-mode"), "");
  showStages();
  showArtifact();
  return active;
}

async function api(path, init) {
  const controller = new AbortController();
  const timeout = setTimeout(() => controller.abort(), 8000);
  try {
    const response = await fetch(path, {
      ...init, credentials: "omit", cache: "no-store", mode: "same-origin",
      redirect: "error", signal: controller.signal,
    });
    return {status: response.status, data: await response.json()};
  } finally {
    clearTimeout(timeout);
  }
}

function isRun(data, tracking) {
  return data?.run_id === tracking.id && Array.isArray(data.stages)
    && (terminal.has(data.status) || data.status === "running" || data.status === "queued")
    && Object.hasOwn(providerModes, data.mode);
}

function schedule(tracking, delay = 700) {
  if (active !== tracking) return;
  clearTimeout(timer);
  timer = setTimeout(() => void poll(tracking), delay);
}

async function poll(tracking) {
  if (active !== tracking || tracking.polling) return;
  tracking.polling = true;
  clearTimeout(timer);
  let delay = 700;
  try {
    const {status, data} = await api(`/api/runs/${tracking.id}`);
    if (active !== tracking) return;
    if (status !== 200 || !isRun(data, tracking)) throw new Error("status_unavailable");
    tracking.misses = 0;
    showRun(data);
    if (terminal.has(data.status)) return;
  } catch {
    if (active !== tracking) return;
    tracking.misses += 1;
    showStatus("unknown", tracking.misses < 6
      ? "Status unavailable. Checking the same run ID without resubmitting the assignment."
      : "Status still unavailable. Check the local log or select Check status. The assignment was not automatically resubmitted.");
    if (tracking.misses >= 6) return;
    delay = 1750;
  } finally {
    tracking.polling = false;
  }
  schedule(tracking, delay);
}

$("run-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  if ($("run-button").disabled) return;
  const field = $("question");
  const question = uneditedPaste?.display === field.value ? uneditedPaste.original : field.value;
  if (!question.trim() || new TextEncoder().encode(question).length > requestLimit) {
    field.setCustomValidity("Enter a non-empty assignment of at most 16 KiB (UTF-8).");
    field.reportValidity();
    return;
  }
  const runId = crypto.randomUUID().replaceAll("-", "");
  const tracking = beginTracking(runId);
  $("check-status").disabled = true;
  showStatus("submitting");
  try {
    const {status, data} = await api("/api/runs", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({run_id: runId, question}),
    });
    if ((status === 200 || status === 202) && isRun(data, tracking)) {
      showRun(data);
      if (!terminal.has(data.status)) schedule(tracking);
      return;
    }
    if (status >= 400 && status < 500 && status !== 408 && data?.error?.code) {
      active = null;
      saveTracking(null);
      $("run-button").disabled = false;
      $("check-status").hidden = true;
      optionalText($("run-id"), "");
      showStatus("rejected", data.error.message ?? data.error.code);
      return;
    }
  } catch { /* An interrupted POST is not retried. Query by its original ID. */ }
  finally { $("check-status").disabled = false; }
  showStatus("unknown", "Submission could not be confirmed. Checking only this run ID, without resubmitting the assignment.");
  schedule(tracking, 0);
});

$("question").addEventListener("paste", (event) => {
  const field = event.target;
  if (field.selectionStart !== 0 || field.selectionEnd !== field.value.length) return;
  const original = event.clipboardData?.getData("text/plain");
  if (!original?.includes("\r")) return;
  // A textarea normalizes CRLF for editing. Keep the unedited whole-field paste separately.
  event.preventDefault();
  field.setRangeText(original, 0, field.value.length, "end");
  field.setCustomValidity("");
  uneditedPaste = {original, display: field.value};
});

$("question").addEventListener("input", (event) => {
  uneditedPaste = undefined;
  event.target.setCustomValidity("");
});

$("check-status").addEventListener("click", () => {
  if (!active) return;
  active.misses = 0;
  void poll(active);
});

showStages();
let previousId;
try { previousId = sessionStorage.getItem(storageKey); } catch { /* Optional restoration. */ }
if (previousId && idPattern.test(previousId)) {
  const tracking = beginTracking(previousId);
  showStatus("unknown", "Checking this tab's most recent run.");
  void poll(tracking);
}
