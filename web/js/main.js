import {
  addNotice,
  clearNotices,
  createIdempotencyKey,
  findMessage,
  groupLead,
  groupRoles,
  isFirstTurn,
  removeNotice,
  resetGroupView,
  roleName,
  setProviderStatus,
  state,
} from "./state.js";
import * as api from "./api.js";
import {
  filteredReceipts,
  formatElapsed,
  receiptState,
  receiptSummary,
  renderAll,
  renderInfoTabs,
  shortId,
  updateComposerState,
} from "./render.js";
import {
  closeSettings,
  initSettings,
  loadProviderConfig,
  openSettings,
} from "./settings.js";
import {
  activateOverlay,
  deactivateOverlay,
  isOverlayActive,
} from "./overlays.js";

const $ = (id) => document.getElementById(id);
const FIRST_QUESTION_ERRORS = new Set([
  "first_question_requires_lead",
  "first_question_requires_group_lead",
]);

let pendingTicker = null;
let lastTimelineNotice = 0;

function input() {
  return $("composer-input");
}

function sendButton() {
  return $("send-btn");
}

function autoGrow() {
  const node = input();
  if (!node) {
    return;
  }
  node.style.height = "auto";
  node.style.height = `${Math.min(node.scrollHeight, 210)}px`;
}

function isNarrowGroups() {
  return window.matchMedia("(max-width: 820px)").matches;
}

function isNarrowInfo() {
  return window.matchMedia("(max-width: 1180px)").matches;
}

function toast(message) {
  const region = $("toasts");
  if (!region) {
    return;
  }
  const node = document.createElement("div");
  node.className = "toast";
  node.textContent = message;
  region.append(node);
  window.setTimeout(() => node.remove(), 3200);
}

const DRAFT_PREFIX = "macp.midtest.draft.";
const PENDING_PREFIX = "macp.midtest.pending.";
let draftTimer = null;

function pendingStorageKey(groupId) {
  return `${PENDING_PREFIX}${groupId || "__none__"}`;
}

function readStoredPending(groupId) {
  if (!groupId) {
    return null;
  }
  try {
    const raw = window.sessionStorage.getItem(pendingStorageKey(groupId));
    if (!raw) {
      return null;
    }
    const record = JSON.parse(raw);
    if (!record || typeof record.key !== "string" || !record.key) {
      return null;
    }
    return record;
  } catch {
    return null;
  }
}

function storePending(groupId, record) {
  if (!groupId) {
    return;
  }
  try {
    window.sessionStorage.setItem(
      pendingStorageKey(groupId),
      JSON.stringify(record),
    );
  } catch {
    // Losing the record only means a reload cannot prove the same key.
  }
}

function clearStoredPending(groupId) {
  if (!groupId) {
    return;
  }
  try {
    window.sessionStorage.removeItem(pendingStorageKey(groupId));
  } catch {
    // Nothing to do: storage is a best-effort guard against double sends.
  }
}

function draftKey(groupId) {
  return `${DRAFT_PREFIX}${groupId || "__none__"}`;
}

function readDraft(groupId) {
  try {
    return window.sessionStorage.getItem(draftKey(groupId)) || "";
  } catch {
    return "";
  }
}

function writeDraft(groupId, value) {
  try {
    if (value) {
      window.sessionStorage.setItem(draftKey(groupId), value);
    } else {
      window.sessionStorage.removeItem(draftKey(groupId));
    }
  } catch {
    // Drafts are a convenience; losing one must never block sending.
  }
}

function scheduleDraftSave() {
  window.clearTimeout(draftTimer);
  draftTimer = window.setTimeout(() => {
    writeDraft(state.currentGroupId, input()?.value || "");
  }, 250);
}

function restoreDraft(groupId) {
  const node = input();
  const draft = readDraft(groupId);
  if (node && draft && !node.value) {
    node.value = draft;
    autoGrow();
    updateComposerState();
  }
}

function clearDraft(groupId) {
  writeDraft(groupId, "");
}

/**
 * A reload during an in-flight turn must not invite a new key for the same
 * operation. If a pending record survived, show it as an unresolved turn and
 * keep the original key for an explicit, user-initiated replay.
 */
function restoreStoredPending(groupId) {
  const record = readStoredPending(groupId);
  if (!record || state.pending) {
    return;
  }
  const text = typeof record.text === "string" ? record.text : "";
  if (!text.trim()) {
    clearStoredPending(groupId);
    return;
  }
  const role = groupRoles().includes(record.role) ? record.role : null;
  const mode = record.mode === "answer" ? "answer" : "question";
  const key = record.key;

  const backendCopy = state.messages.find(
    (message) =>
      message.role === "user" &&
      message.kind === mode &&
      message.target_role === role &&
      message.reply_to === (record.reply_to || null) &&
      message.content === text &&
      !message.localStatus,
  );
  const backendResolved =
    Boolean(backendCopy) &&
    state.receipts.some(
      (receipt) => receipt.input_message_id === backendCopy.message_id,
    );
  if (backendResolved) {
    clearStoredPending(groupId);
    return;
  }

  let localMessageId = backendCopy?.message_id || `local_${key}`;
  let agentMessageId = `pending_${key}`;
  if (!backendCopy) {
    const now = new Date().toISOString();
    pushUniqueMessage({
      message_id: localMessageId,
      role: "user",
      target_role: role,
      kind: mode,
      author_name: null,
      content: text,
      created_at: now,
      sequence: null,
      reply_to: record.reply_to || null,
      artifacts: [],
      receipt: null,
      localStatus: "unknown",
    });
    pushUniqueMessage({
      message_id: agentMessageId,
      role,
      target_role: role,
      kind: "role_reply",
      author_name: null,
      content: "",
      created_at: now,
      sequence: null,
      reply_to: localMessageId,
      artifacts: [],
      receipt: null,
      localStatus: "unknown",
    });
  } else {
    agentMessageId = null;
    backendCopy.localStatus = "unknown";
  }

  const blocked = Boolean(backendCopy) || !role;
  state.pending = {
    key,
    groupId,
    payload: {
      mode,
      role,
      reply_to: record.reply_to || null,
      text,
    },
    localMessageId,
    agentMessageId,
    startedAt: Number.isFinite(record.startedAt) ? record.startedAt : Date.now(),
    text,
    targetRole: role,
    replyTo: record.reply_to || null,
    blocked,
  };
  setProviderStatus("unknown");
  notice(
    "danger",
    "Send outcome unknown",
    backendCopy
      ? "The backend received this turn before the page reloaded, but the outcome is unknown. Check the receipt. The turn is unresolved on the server, so retry is unavailable."
      : blocked
        ? "The saved target is not in this group's roster. The request will not be sent again."
        : "The previous send was still unresolved when the page reloaded. Check the receipt or retry with the same key. The request will not be sent again automatically.",
    [
      ...(blocked
        ? []
        : [{ label: "Retry with the same key", action: "retry-pending" }]),
      { label: "View receipt", action: "show-receipt" },
      { label: "Stop tracking", action: "abandon-pending", danger: true },
    ],
  );
}

function safeFilename(name, fallback) {
  return (
    String(name || fallback)
      .replace(/[\\/:*?"<>|\u0000-\u001f]/g, "_")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, 120) || fallback
  );
}

function downloadTextFile(filename, text, mime = "text/plain") {
  const blob = new Blob([text], { type: `${mime};charset=utf-8` });
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.rel = "noopener";
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), 1000);
}

function notice(kind, title, body = "", actions = [], options = {}) {
  state.notices = state.notices.filter((item) => item.title !== title);
  const id = addNotice(kind, title, body, actions, options);
  renderAll();
  return id;
}

function removeTopNoticeLike(title) {
  const found = state.notices.find((item) => item.title === title);
  if (found) {
    removeNotice(found.id);
    renderAll();
  }
}

function markBackendOk() {
  state.connection.backend = "ok";
  state.connection.auth = "ok";
}

function setBackendError(error) {
  if (!(error instanceof api.ApiError)) {
    state.connection.backend = "offline";
    return;
  }
  if (error.status === 0 || error.status === 502) {
    state.connection.backend = "offline";
  } else if (error.status === 401 || error.code === "scope_denied") {
    state.connection.auth = "denied";
  }
}

async function checkHealth() {
  try {
    const health = await api.getHealth();
    state.health = health;
    state.connection.proxy =
      health.owner_token === "missing" ? "missing-token" : "ok";
    if (health.owner_token === "missing") {
      notice(
        "danger",
        "Local proxy is missing the owner token",
        "Restart the proxy with --token-file pointing to control/member-tokens.json. The browser never needs or stores the owner token.",
      );
    }
  } catch (error) {
    state.health = null;
    if (error instanceof api.ApiError && error.status === 404) {
      // A plain static server has no /__ui/health. Keep the UI honest and let
      // the real API calls surface the missing proxy.
      state.connection.proxy = "ok";
      notice(
        "warning",
        "Same-origin proxy unavailable",
        "This page may not be served by scripts/midtest_ui_server.py. The browser should only call the same-origin proxy.",
        [],
        { autoHideMs: 6000 },
      );
    } else {
      state.connection.proxy = "missing-token";
    }
  }
  renderAll();
}

async function loadGroups({ selectFirst = true } = {}) {
  state.loading.groups = true;
  renderAll();
  try {
    // The host has no group-list route. This index contains IDs and names
    // only; messages, artifacts and receipts always come from the backend.
    const groups = await api.listGroups();
    state.groups = groups;
    state.groupsInterface = "ok";
    state.groupsError = null;

    if (!state.currentGroupId && groups.length && selectFirst) {
      await openGroup(groups[0].group_id);
    }
  } catch (error) {
    state.groupsInterface = "error";
    state.groupsError =
      error instanceof api.ApiError ? error.code : "Could not load saved groups";
  } finally {
    state.loading.groups = false;
    renderAll();
  }
}

function fallbackGroup(groupId) {
  return (
    state.groups.find((group) => group.group_id === groupId) || {
      group_id: groupId,
      name: "Group",
    }
  );
}

async function openGroup(groupId, { force = false } = {}) {
  if (!groupId || state.loading.group) {
    return;
  }
  if (state.sending) {
    toast("You cannot switch groups while a request is being sent.");
    return;
  }
  if (state.pending) {
    toast("Resolve the pending request before continuing.");
    return;
  }
  if (!force && groupId === state.currentGroupId && state.messages.length) {
    return true;
  }
  if (state.currentGroupId) {
    writeDraft(state.currentGroupId, input()?.value || "");
  }
  if (groupId !== state.currentGroupId && input()) {
    window.clearTimeout(draftTimer);
    input().value = "";
    autoGrow();
  }

  state.currentGroupId = groupId;
  state.currentGroup = fallbackGroup(groupId);
  state.messages = [];
  state.artifacts = [];
  state.receipts = [];
  state.replyTo = null;
  state.loading.group = true;
  renderAll();
  let opened = false;

  try {
    const detail = await api.getGroup(groupId);
    state.currentGroup = detail.group;
    state.messages = detail.messages;
    state.artifacts = detail.artifacts;
    state.receipts = detail.receipts;
    const roles = groupRoles();
    if (isFirstTurn() || !roles.includes(state.targetRole)) {
      state.targetRole = groupLead();
    }
    if (!roles.includes(state.receiptFilterRole)) {
      state.receiptFilterRole = "all";
    }
    state.groups = api.readKnownGroups();
    markBackendOk();
    restoreDraft(groupId);
    restoreStoredPending(groupId);
    opened = true;
  } catch (error) {
    setBackendError(error);
    const status = error instanceof api.ApiError ? error.status : 0;
    let message;
    if (status === 403) {
      message =
        "The owner cannot access this group (group_scope_denied). Check the group_id or remove it from the local list. No group history was loaded.";
    } else if (status === 404) {
      message =
        "The group endpoint is unavailable: GET /v1/midtest/group returned 404. No cached or sample conversation is shown.";
    } else if (status === 401) {
      message = "Could not load group history because the owner token is missing or invalid.";
    } else {
      message = `Could not load group history (${
        error instanceof api.ApiError ? error.code : "network error"
      }). No cached or sample messages are shown.`;
    }
    state.currentGroupId = null;
    resetGroupView();
    state.messages = [
      {
        message_id: `system_group_error_${Date.now()}`,
        role: "system",
        content: message,
        created_at: new Date().toISOString(),
        reply_to: null,
        receipt: null,
        localStatus: null,
      },
    ];
  } finally {
    state.loading.group = false;
    renderAll();
    scrollTimelineToBottom();
  }
  return opened;
}

function scrollTimelineToBottom() {
  const timeline = $("timeline");
  if (timeline) {
    timeline.scrollTop = timeline.scrollHeight;
  }
}

function focusComposer() {
  const node = input();
  if (!node) {
    return;
  }
  if (isNarrowGroups()) {
    closeGroupsPanel();
  }
  node.focus();
  autoGrow();
}

function setReplyTo(messageId) {
  if (state.sending) {
    toast("You cannot select another message to reply to while waiting for the model.");
    return;
  }
  if (state.pending) {
    toast("Resolve the pending request before continuing.");
    return;
  }
  const message = findMessage(messageId);
  if (!message) {
    return;
  }
  if (message.kind !== "role_reply") {
    toast("You can follow up only on a role reply. To change the topic, send a new question.");
    return;
  }
  if (!groupRoles().includes(message.role)) {
    return;
  }
  state.replyTo = {
    message_id: message.message_id,
    role: message.role,
    kind: message.kind,
    author: message.author_name || roleName(message.role),
    excerpt: message.content.replace(/\s+/g, " ").slice(0, 120),
  };
  state.targetRole = message.role;
  renderAll();
  focusComposer();
}

function clearReply() {
  state.replyTo = null;
  renderAll();
  focusComposer();
}

function selectRole(roleId) {
  if (!groupRoles().includes(roleId) || state.loading.group) {
    return;
  }
  if (state.replyTo) {
    toast("Follow-ups go to the role that wrote the original reply. Cancel the reply to switch roles.");
    return;
  }
  if (isFirstTurn()) {
    toast(`${roleName(groupLead())} gets the first question. You can switch roles after sending it.`);
    return;
  }
  if (state.sending || state.pending) {
    return;
  }
  state.targetRole = roleId;
  renderAll();
  focusComposer();
}

function addReceiptToState(receipt) {
  if (!receipt) {
    return;
  }
  if (
    receipt.request_id &&
    state.receipts.some((item) => item.request_id === receipt.request_id)
  ) {
    return;
  }
  state.receipts.unshift(receipt);
}

function pushUniqueMessage(message) {
  if (!message) {
    return;
  }
  if (message.message_id && state.messages.some((item) => item.message_id === message.message_id)) {
    return;
  }
  state.messages.push(message);
}

function startPendingTicker() {
  stopPendingTicker();
  pendingTicker = window.setInterval(() => {
    if (!state.pending) {
      return;
    }
    const node = document.querySelector("[data-pending-elapsed]");
    if (node) {
      node.textContent = formatElapsed(Date.now() - state.pending.startedAt);
    }
  }, 1000);
}

function stopPendingTicker() {
  if (pendingTicker !== null) {
    window.clearInterval(pendingTicker);
    pendingTicker = null;
  }
}

function setSendingUi() {
  state.sending = true;
  const button = sendButton();
  if (button) {
    button.disabled = true;
    button.textContent = "Waiting for model reply…";
  }
  renderAll();
  startPendingTicker();
}

function restoreReplyTo(replyTo) {
  if (!replyTo) {
    state.replyTo = null;
    return;
  }
  const original = findMessage(replyTo);
  state.replyTo = {
    message_id: replyTo,
    role: original?.role || null,
    author:
      original?.role === "user"
        ? "You"
        : original?.author_name || (original ? roleName(original.role) : "Original message"),
    excerpt: original?.content?.replace(/\s+/g, " ").slice(0, 120) || "",
  };
}

function definiteNotSent(error) {
  if (!(error instanceof api.ApiError)) {
    return false;
  }
  const status = error.status;
  const code = error.code;
  if (status === 400 || status === 401 || status === 403 || status === 404) {
    return true;
  }
  if (status === 409) {
    return FIRST_QUESTION_ERRORS.has(code) || code === "idempotency_conflict";
  }
  if (status === 503 && code === "provider_not_configured") {
    return true;
  }
  if (status === 429) {
    return true;
  }
  if (status === 0 && code === "network_error" && navigator.onLine === false) {
    return true;
  }
  return false;
}

function blockedTurn(error) {
  if (!(error instanceof api.ApiError)) {
    return false;
  }
  return (
    error.code === "adapter_outcome_unknown_no_replay" ||
    error.code === "group_turn_unresolved"
  );
}

function notSentReason(error) {
  if (!(error instanceof api.ApiError)) {
    return "The request was rejected before it was sent.";
  }
  if (FIRST_QUESTION_ERRORS.has(error.code)) {
    return `The first question must go to ${roleName(groupLead())}. The backend did not send this question.`;
  }
  const map = {
    provider_not_configured:
      "No model is configured. The backend did not send the question or use the request key.",
    invalid_request: "The request fields are invalid. The backend did not send the question.",
    authentication_required: "The local proxy is missing a valid owner token.",
    scope_denied: "The current credentials cannot send questions.",
    group_scope_denied: "The owner is not a member of this group. The backend did not send the question.",
    idempotency_conflict:
      "This key already belongs to a different request. Nothing was sent. Use a new request key.",
    endpoint_not_found: "The endpoint is unavailable. The backend may be an older version.",
    rate_limited: "The request was rate limited and was not sent.",
    http_404: "The endpoint is unavailable. The backend may be an older version.",
  };
  if (map[error.code]) {
    return map[error.code];
  }
  if (error.status === 429) {
    return "The request was rate limited and was not sent.";
  }
  if (error.status === 401) {
    return "The local proxy is missing a valid owner token.";
  }
  return "The request was rejected before it was sent. Fix the issue and send it again.";
}

function handleSendError(error, { replay = false } = {}) {
  const pending = state.pending;
  if (!pending) {
    state.sending = false;
    renderAll();
    return;
  }
  setBackendError(error);

  if (definiteNotSent(error)) {
    state.messages = state.messages.filter(
      (message) =>
        message.message_id !== pending.localMessageId &&
        message.message_id !== pending.agentMessageId,
    );
    state.sending = false;
    const replyTo = pending.replyTo;
    state.pending = null;
    clearStoredPending(pending.groupId);
    state.notices = state.notices.filter(
      (item) => item.title !== "Not sent" && item.title !== "Send outcome unknown",
    );
    setProviderStatus("not-sent");
    const inputNode = input();
    if (inputNode) {
      inputNode.value = pending.text;
      autoGrow();
      writeDraft(state.currentGroupId, pending.text);
    }
    restoreReplyTo(replyTo);
    if (error.code === "provider_not_configured") {
      state.provider.configured = false;
      state.provider.status = "unconfigured";
    }
    if (FIRST_QUESTION_ERRORS.has(error.code)) {
      state.targetRole = groupLead();
    }
    const actions = [];
    if (error.code === "provider_not_configured") {
      actions.push({ label: "Open model settings", action: "open-settings" });
    }
    if (error.status === 404) {
      state.questionsInterface = "missing";
    }
    if (error.status === 401 || error.code === "scope_denied") {
      actions.push({ label: "View connection help", action: "show-connection-help" });
    }
    notice("warning", "Not sent", notSentReason(error), actions);
    renderAll();
    return;
  }

  // Anything else is an unknown outcome. Keep the pending key and payload; do
  // not create a new key and do not resend automatically.
  state.sending = false;
  const userMessage = findMessage(pending.localMessageId);
  const agentMessage = findMessage(pending.agentMessageId);
  if (userMessage) {
    userMessage.localStatus = "unknown";
  }
  if (agentMessage) {
    agentMessage.localStatus = "unknown";
  }
  const isBlocked = blockedTurn(error);
  pending.blocked = isBlocked;
  setProviderStatus("unknown");
  state.notices = state.notices.filter((item) => item.title !== "Send outcome unknown");
  notice(
    "danger",
    "Send outcome unknown",
    isBlocked
      ? "The backend marked this turn unresolved and blocked retry with the same key. Check the receipt. The request will not be sent again automatically."
      : replay
        ? "Retrying with the same key did not resolve the outcome. Check the receipt. The request will not be sent again automatically."
        : "The request may or may not have been delivered. Check the receipt. The request will not be sent again automatically.",
    [
      ...(isBlocked
        ? []
        : [{ label: "Retry with the same key", action: "retry-pending" }]),
      { label: "View receipt", action: "show-receipt" },
      { label: "Stop tracking", action: "abandon-pending", danger: true },
    ],
  );
  renderAll();
}

function applyAskResult(result, pending) {
  state.messages = state.messages.filter(
    (message) =>
      message.message_id !== pending.localMessageId &&
      message.message_id !== pending.agentMessageId,
  );

  let question = result.input;
  if (!question) {
    question = {
      message_id: `msg_${pending.key}`,
      role: "user",
      target_role: pending.targetRole,
      kind: pending.payload.mode === "answer" ? "answer" : "question",
      author_name: null,
      content: pending.text,
      created_at: new Date().toISOString(),
      sequence: null,
      reply_to: pending.replyTo,
      artifacts: [],
      receipt: null,
      localStatus: null,
    };
  }
  question.localStatus = null;
  pushUniqueMessage(question);

  let reply = result.reply;
  if (!reply) {
    const stateName = receiptState(result.receipt);
    reply = {
      message_id: `reply_${pending.key}`,
      role: pending.targetRole,
      target_role: pending.targetRole,
      kind: "role_reply",
      author_name: null,
      content:
        stateName === "success"
          ? "The backend reported success but returned no usable reply text. Check the receipt."
          : stateName === "failed"
            ? "The backend returned no usable reply text. It may have been filtered, truncated, or empty. Check the receipt."
            : "The backend returned no reply text. Check the receipt.",
      created_at: new Date().toISOString(),
      sequence: null,
      reply_to: question.message_id,
      artifacts: result.artifacts || [],
      receipt: result.receipt || null,
      localStatus: null,
    };
  } else {
    reply.reply_to = reply.reply_to || question.message_id;
    if (!groupRoles().includes(reply.role)) {
      reply.role = pending.targetRole;
    }
    reply.target_role = reply.target_role || pending.targetRole;
    reply.receipt = reply.receipt || result.receipt || null;
    reply.localStatus = null;
  }
  pushUniqueMessage(reply);

  for (const artifact of [
    ...(question.artifacts || []),
    ...(reply.artifacts || []),
  ]) {
    if (!state.artifacts.some((item) => item.artifact_id === artifact.artifact_id)) {
      state.artifacts.push({
        ...artifact,
        message_id: artifact.message_id || reply.message_id,
      });
    }
  }
  addReceiptToState(result.receipt);
  state.pending = null;
  state.sending = false;
  clearStoredPending(pending.groupId);
  state.provider.lastCallAt = Date.now();
  if (result.receipt?.model) {
    state.provider.receiptModel = result.receipt.model;
  }
  if (state.provider.available === true && !state.provider.fixedMode) {
    state.provider.configured = true;
  }
  state.groups = api.readKnownGroups();

  const callState = result.receipt ? receiptState(result.receipt) : "unknown";
  state.notices = state.notices.filter(
    (item) => item.title !== "Send outcome unknown" && item.title !== "Not sent",
  );

  if (!result.receipt) {
    setProviderStatus("unknown");
    notice(
      "warning",
      "Reply received without a receipt",
      "The model used, HTTP status, and token usage cannot be verified. The question response must include a receipt.",
      [{ label: "View receipt", action: "show-receipt" }],
    );
  } else if (callState === "success") {
    setProviderStatus("success");
    notice(
      "success",
      "Call succeeded",
      `${receiptSummary(result.receipt)}. View the receipt for the model used and token usage. Missing usage is shown as Unknown.`,
      [{ label: "View receipt", action: "show-receipt" }],
      { autoHideMs: 6500 },
    );
  } else if (callState === "not-sent") {
    setProviderStatus("not-sent");
    notice(
      "warning",
      "Not sent",
      `${receiptSummary(result.receipt)}. The question is in the group history, but no model request was sent. See error_type in the receipt.`,
      [{ label: "View receipt", action: "show-receipt" }],
    );
  } else if (callState === "failed") {
    setProviderStatus("failed");
    notice(
      "warning",
      "Call failed",
      `${receiptSummary(result.receipt)}. The request may still have been sent. See the HTTP status and error type in the receipt.`,
      [{ label: "View receipt", action: "show-receipt" }],
    );
  } else {
    setProviderStatus("unknown");
    notice(
      "warning",
      "Receipt received, outcome unknown",
      "The receipt does not establish the outcome. Check its HTTP status and token usage. The request will not be sent again automatically.",
      [{ label: "View receipt", action: "show-receipt" }],
    );
  }
  renderAll();
  scrollTimelineToBottom();
}

function buildPayload() {
  const text = input()?.value.trim() || "";
  if (state.replyTo?.message_id) {
    return {
      mode: "answer",
      role: state.replyTo.role,
      reply_to: state.replyTo.message_id,
      text,
    };
  }
  return { mode: "question", role: state.targetRole, text };
}

async function submitQuestion() {
  if (state.sending) {
    return;
  }
  if (state.pending) {
    notice(
      "warning",
      "Resolve pending request first",
      "The previous send outcome is unknown. Check the receipt. The request will not be sent again automatically.",
      [
        ...(state.pending.blocked
          ? []
          : [{ label: "Retry with the same key", action: "retry-pending" }]),
        { label: "Stop tracking", action: "abandon-pending", danger: true },
      ],
    );
    return;
  }

  const text = input()?.value.trim() || "";
  if (!text) {
    toast("Enter a question.");
    input()?.focus();
    return;
  }
  if (state.loading.provider) {
    toast("Wait for model settings to load before sending.");
    return;
  }
  if (state.provider.available === true && !state.provider.configured) {
    state.provider.status = "unconfigured";
    notice(
      "warning",
      "Not sent: no model configured",
      "Enter the API URL, model, and API key in model settings, then save. Saving does not verify the key or call the model.",
      [{ label: "Open model settings", action: "open-settings" }],
    );
    openSettings();
    renderAll();
    return;
  }
  if (!state.currentGroupId || state.loading.group || !groupLead()) {
    notice("warning", "No group is open", "Create or open a group first.");
    return;
  }
  if (state.questionsInterface === "missing") {
    notice(
      "warning",
      "Not sent: question endpoint unavailable",
      "The backend does not implement POST /v1/midtest/questions or /answers. No reply is shown.",
    );
    return;
  }
  if (!state.replyTo && (isFirstTurn() || !groupRoles().includes(state.targetRole))) {
    state.targetRole = groupLead();
  }

  const key = createIdempotencyKey();
  const payload = buildPayload();
  const targetRole = payload.role;
  const now = new Date().toISOString();
  const localMessage = {
    message_id: `local_${key}`,
    role: "user",
    target_role: targetRole,
    kind: payload.mode === "answer" ? "answer" : "question",
    author_name: null,
    content: text,
    created_at: now,
    sequence: null,
    reply_to: payload.reply_to || null,
    artifacts: [],
    receipt: null,
    localStatus: "sending",
  };
  const pendingMessage = {
    message_id: `pending_${key}`,
    role: targetRole,
    target_role: targetRole,
    kind: "role_reply",
    author_name: null,
    content: "",
    created_at: now,
    sequence: null,
    reply_to: localMessage.message_id,
    artifacts: [],
    receipt: null,
    localStatus: "sending",
  };

  state.messages.push(localMessage, pendingMessage);
  state.pending = {
    key,
    groupId: state.currentGroupId,
    payload,
    localMessageId: localMessage.message_id,
    agentMessageId: pendingMessage.message_id,
    startedAt: Date.now(),
    text,
    targetRole,
    replyTo: payload.reply_to || null,
    blocked: false,
  };
  storePending(state.currentGroupId, {
    key,
    mode: payload.mode,
    role: targetRole,
    reply_to: payload.reply_to || null,
    text,
    startedAt: state.pending.startedAt,
  });
  state.replyTo = null;
  if (input()) {
    input().value = "";
    autoGrow();
  }
  clearDraft(state.currentGroupId);
  clearNotices("success");
  setSendingUi();
  scrollTimelineToBottom();

  try {
    const result =
      payload.mode === "answer"
        ? await api.askAnswer(state.currentGroupId, {
            replyTo: payload.reply_to,
            text,
            idempotencyKey: key,
          })
        : await api.askQuestion(state.currentGroupId, {
            role: payload.role,
            text,
            idempotencyKey: key,
          });
    applyAskResult(result, state.pending);
  } catch (error) {
    handleSendError(error);
  } finally {
    stopPendingTicker();
    state.sending = false;
    renderAll();
    autoGrow();
  }
}

async function retryPending() {
  if (!state.pending || state.pending.blocked || state.sending) {
    return;
  }
  const pending = state.pending;
  const userMessage = findMessage(pending.localMessageId);
  const agentMessage = findMessage(pending.agentMessageId);
  if (userMessage) {
    userMessage.localStatus = "sending";
  }
  if (agentMessage) {
    agentMessage.localStatus = "sending";
  }
  pending.startedAt = Date.now();
  state.sending = true;
  state.notices = state.notices.filter((item) => item.title !== "Send outcome unknown");
  renderAll();
  startPendingTicker();
  scrollTimelineToBottom();

  try {
    // Replay exactly the original operation: an answer must stay an answer.
    const result =
      pending.payload.mode === "answer"
        ? await api.askAnswer(pending.groupId || state.currentGroupId, {
            replyTo: pending.payload.reply_to,
            text: pending.text,
            idempotencyKey: pending.key,
          })
        : await api.askQuestion(pending.groupId || state.currentGroupId, {
            role: pending.targetRole,
            text: pending.text,
            idempotencyKey: pending.key,
          });
    applyAskResult(result, pending);
  } catch (error) {
    handleSendError(error, { replay: true });
  } finally {
    stopPendingTicker();
    state.sending = false;
    renderAll();
  }
}

function abandonPending() {
  if (!state.pending || state.sending) {
    return;
  }
  const pending = state.pending;
  const userMessage = findMessage(pending.localMessageId);
  const agentMessage = findMessage(pending.agentMessageId);
  if (agentMessage) {
    state.messages = state.messages.filter(
      (message) => message.message_id !== agentMessage.message_id,
    );
  }
  if (userMessage) {
    userMessage.localStatus = "abandoned";
  }
  state.pending = null;
  clearStoredPending(pending.groupId);
  setProviderStatus("unknown");
  state.notices = state.notices.filter((item) => item.title !== "Send outcome unknown");
  notice(
    "warning",
    "Tracking stopped for the unresolved request",
    "No request was sent again automatically. New questions use new keys and may duplicate context if the original was delivered.",
  );
  renderAll();
  focusComposer();
}

function showReceipt(receiptId = "") {
  state.infoTab = "receipts";
  if (
    receiptId &&
    !filteredReceipts().some((receipt) => receipt.request_id === receiptId)
  ) {
    // Clear filters so the requested receipt is actually on screen.
    state.receiptFilterRole = "all";
    state.receiptFilterState = "all";
  }
  renderInfoTabs();
  if (isNarrowInfo()) {
    openInfoPanel();
  }
  renderAll();
  window.setTimeout(() => {
    if (!state.receipts.length) {
      notice(
        "warning",
        "No call receipt yet",
        "The workbench does not retry automatically. Without a receipt from the backend, it cannot confirm the outcome.",
      );
      return;
    }
    const targetId = receiptId || state.receipts[0]?.request_id || "";
    const node = targetId
      ? document.querySelector(
          `[data-receipt-id="${CSS.escape(targetId)}"]`,
        )
      : null;
    if (node) {
      node.scrollIntoView({ block: "center" });
      node.classList.add("is-highlight");
      window.setTimeout(() => node.classList.remove("is-highlight"), 1600);
    }
  }, 0);
}

function openGroupsPanel() {
  const panel = $("groups-panel");
  if (!panel) {
    return;
  }
  panel.classList.add("is-open");
  activateOverlay("groups");
  const button = document.querySelector('[data-action="toggle-groups"]');
  if (button) {
    button.setAttribute("aria-expanded", "true");
  }
}

function closeGroupsPanel() {
  const panel = $("groups-panel");
  if (!panel) {
    return;
  }
  panel.classList.remove("is-open");
  deactivateOverlay("groups");
  document
    .querySelectorAll('[data-action="toggle-groups"]')
    .forEach((button) => button.setAttribute("aria-expanded", "false"));
}

function toggleGroupsPanel() {
  if (!isNarrowGroups()) {
    const first = document.querySelector("#group-list .group-item");
    if (first instanceof HTMLElement) {
      first.focus();
    }
    return;
  }
  const panel = $("groups-panel");
  if (panel?.classList.contains("is-open")) {
    closeGroupsPanel();
  } else {
    openGroupsPanel();
  }
}

function openInfoPanel() {
  const panel = $("info-panel");
  if (!panel) {
    return;
  }
  panel.classList.add("is-open");
  activateOverlay("info");
  document
    .querySelectorAll('[data-action="toggle-info"]')
    .forEach((button) => button.setAttribute("aria-expanded", "true"));
}

function closeInfoPanel() {
  const panel = $("info-panel");
  if (!panel) {
    return;
  }
  panel.classList.remove("is-open");
  deactivateOverlay("info");
  document
    .querySelectorAll('[data-action="toggle-info"]')
    .forEach((button) => button.setAttribute("aria-expanded", "false"));
}

function toggleInfoPanel() {
  if (!isNarrowInfo()) {
    return;
  }
  const panel = $("info-panel");
  if (panel?.classList.contains("is-open")) {
    closeInfoPanel();
  } else {
    openInfoPanel();
  }
}

function closeAllPanels() {
  closeGroupsPanel();
  closeInfoPanel();
  const settings = $("settings-drawer");
  if (settings && !settings.hidden) {
    closeSettings();
  }
}

async function refreshAll() {
  if (state.sending) {
    toast("You cannot refresh while waiting for a model reply.");
    return;
  }
  if (state.pending) {
    toast("Resolve the pending request before continuing.");
    return;
  }
  const current = state.currentGroupId;
  state.loading.groups = true;
  renderAll();
  await checkHealth();
  await loadProviderConfig({ quiet: true });
  await loadGroups({ selectFirst: false });
  if (current) {
    await openGroup(current, { force: true });
  }
  state.loading.groups = false;
  renderAll();
  toast("Refreshed. Loading model settings does not verify the API key.");
}

async function createGroupFromForm(event) {
  event.preventDefault();
  if (state.pending || state.sending || state.loading.group) {
    toast("Wait for the current group or request before creating another group.");
    return;
  }
  const form = $("new-group-form");
  const nameInput = $("new-group-name");
  const submit = form?.querySelector('button[type="submit"]');
  if (!form || !nameInput) {
    return;
  }
  const name = nameInput.value.trim();
  if (!name) {
    nameInput.focus();
    return;
  }
  if (submit) {
    submit.disabled = true;
    submit.textContent = "Creating…";
  }
  try {
    const group = await api.createGroup(name);
    state.groupsInterface = "ok";
    markBackendOk();
    state.groups = api.readKnownGroups();
    form.hidden = true;
    nameInput.value = "";
    notice(
      "success",
      "Group created",
      `Group ID saved locally: ${group.group_id}. Creating a group does not call the model.`,
      [{ label: "Copy group ID", action: "copy-group-id", id: group.group_id }],
      { autoHideMs: 9000 },
    );
    if (group.group_id) {
      await openGroup(group.group_id);
    }
    renderAll();
  } catch (error) {
    setBackendError(error);
    if (error instanceof api.ApiError && error.status === 404) {
      notice(
        "warning",
        "Create group endpoint unavailable",
        "The backend does not implement POST /v1/midtest/groups. No model request was sent.",
      );
    } else {
      notice(
        "danger",
        "Could not create group",
        error instanceof api.ApiError
          ? `The backend returned ${error.code}. No model request was sent.`
          : "The local proxy is unreachable. No model request was sent.",
      );
    }
  } finally {
    if (submit) {
      submit.disabled = false;
      submit.textContent = "Create group";
    }
    renderAll();
  }
}

async function openGroupFromForm(event) {
  event.preventDefault();
  const node = $("open-group-id");
  const groupId = node?.value.trim() || "";
  if (!groupId) {
    node?.focus();
    return;
  }
  if (state.sending || state.pending) {
    toast("Wait for sending to finish or resolve the pending request before continuing.");
    return;
  }
  const opened = await openGroup(groupId);
  if (opened) {
    if (node) {
      node.value = "";
    }
    closeGroupsPanel();
  }
}

function forgetGroupAction(groupId) {
  if (!groupId) {
    return;
  }
  api.forgetGroup(groupId);
  state.groups = api.readKnownGroups();
  if (state.currentGroupId === groupId) {
    resetGroupView();
    state.currentGroupId = null;
  }
  notice(
    "info",
    "Removed from saved groups",
    "Only the saved group ID was removed. The backend group, history, and artifacts were not deleted. Paste the group_id to open the group again.",
    [],
    { autoHideMs: 6000 },
  );
  renderAll();
}

async function copyGroupId(groupId) {
  const id = groupId || state.currentGroupId;
  if (!id) {
    return;
  }
  try {
    await navigator.clipboard.writeText(id);
    toast("Group ID copied.");
  } catch {
    notice("info", "group_id", id);
  }
}

async function copyGroupLink() {
  const id = state.currentGroupId;
  if (!id) {
    toast("No group is open.");
    return;
  }
  const url = new URL(window.location.href);
  url.search = "";
  url.hash = "";
  url.searchParams.set("group_id", id);
  try {
    await navigator.clipboard.writeText(url.toString());
    toast("Group link copied.");
  } catch {
    notice("info", "Group link", url.toString());
  }
}

function findArtifact(artifactId) {
  return (
    state.artifacts.find((item) => item.artifact_id === artifactId) || null
  );
}

async function ensureArtifactText(artifact) {
  if (!artifact) {
    return null;
  }
  if (artifact.content_preview) {
    return artifact;
  }
  if (!state.currentGroupId) {
    throw new api.ApiError(0, "no_group", "No group is open");
  }
  const full = await api.getArtifact(
    state.currentGroupId,
    artifact.artifact_id,
  );
  Object.assign(artifact, full);
  return artifact;
}

async function showArtifact(artifactId) {
  if (!artifactId || !state.currentGroupId) {
    return;
  }
  const artifact = findArtifact(artifactId);
  if (!artifact) {
    return;
  }
  state.infoTab = "artifacts";
  renderInfoTabs();
  if (isNarrowInfo()) {
    openInfoPanel();
  }
  if (!artifact.content_preview) {
    try {
      await ensureArtifactText(artifact);
    } catch (error) {
      notice(
        "danger",
        "Could not load artifact",
        error instanceof api.ApiError
          ? `The backend returned ${error.code}. No sample content is shown.`
          : "The local proxy is unreachable. No sample content is shown.",
      );
      return;
    }
  }
  renderAll();
  window.setTimeout(() => {
    const node = document.querySelector(
      `[data-artifact-id="${CSS.escape(artifactId)}"]`,
    );
    if (node) {
      node.scrollIntoView({ block: "center" });
      node.classList.add("is-highlight");
      window.setTimeout(() => node.classList.remove("is-highlight"), 1600);
    }
  }, 0);
}

async function copyArtifact(artifactId) {
  const artifact = findArtifact(artifactId);
  if (!artifact) {
    return;
  }
  try {
    const loaded = await ensureArtifactText(artifact);
    await navigator.clipboard.writeText(loaded?.content_preview || "");
    toast("Artifact text copied.");
    renderAll();
  } catch (error) {
    notice(
      "danger",
      "Could not copy artifact",
      error instanceof api.ApiError
        ? `The backend returned ${error.code}.`
        : "The local proxy is unreachable.",
    );
  }
}

async function downloadArtifact(artifactId) {
  const artifact = findArtifact(artifactId);
  if (!artifact) {
    return;
  }
  try {
    const loaded = await ensureArtifactText(artifact);
    const name = loaded?.name || "artifact.txt";
    const filename = /\.(md|txt|json|csv|html?)$/i.test(name)
      ? safeFilename(name, "artifact.txt")
      : `${safeFilename(name, "artifact")}.txt`;
    downloadTextFile(filename, loaded?.content_preview || "", "text/plain");
    toast("Artifact downloaded.");
    renderAll();
  } catch (error) {
    notice(
      "danger",
      "Could not download artifact",
      error instanceof api.ApiError
        ? `The backend returned ${error.code}.`
        : "The local proxy is unreachable.",
    );
  }
}

function csvCell(value) {
  if (value === null || value === undefined) {
    return "";
  }
  const text = String(value);
  return /[",\r\n]/.test(text) ? `"${text.replaceAll('"', '""')}"` : text;
}

function exportReceipts(format) {
  const receipts = filteredReceipts();
  if (!receipts.length) {
    toast("No receipts to export.");
    return;
  }
  const rows = receipts.map((receipt) => ({
    request_id: receipt.request_id,
    target_role: receipt.target_role,
    outcome: receipt.outcome,
    provider: receipt.provider,
    transport: receipt.transport,
    model: receipt.model,
    http_status: receipt.http_status,
    request_sent: receipt.request_sent,
    request_attempts: receipt.request_attempts,
    finish_reason: receipt.finish_reason,
    max_output_tokens: receipt.max_output_tokens,
    prompt_tokens: receipt.usage.prompt_tokens,
    completion_tokens: receipt.usage.completion_tokens,
    total_tokens: receipt.usage.total_tokens,
    elapsed_ms: receipt.elapsed_ms,
    error_type: receipt.error_type,
    input_message_id: receipt.input_message_id,
    sequence: receipt.sequence,
    observation: receipt.observation,
  }));
  const group = shortId(state.currentGroupId || "group", 8);
  if (format === "csv") {
    const header = Object.keys(rows[0]);
    const lines = [
      header.join(","),
      ...rows.map((row) => header.map((key) => csvCell(row[key])).join(",")),
    ];
    downloadTextFile(
      `midtest-receipts-${group}.csv`,
      lines.join("\r\n"),
      "text/csv",
    );
  } else {
    downloadTextFile(
      `midtest-receipts-${group}.json`,
      JSON.stringify(
        {
          group_id: state.currentGroupId,
          exported_at: new Date().toISOString(),
          receipts: rows,
        },
        null,
        2,
      ),
      "application/json",
    );
  }
  toast(`Exported ${rows.length} receipt${rows.length === 1 ? "" : "s"}.`);
}

async function copyCode(button) {
  const code = button.closest(".code-block")?.querySelector("code")?.textContent;
  if (!code) {
    return;
  }
  try {
    await navigator.clipboard.writeText(code);
    toast("Code copied.");
  } catch {
    notice("info", "Code", code);
  }
}

function onDocumentClick(event) {
  const target = event.target instanceof Element ? event.target.closest("[data-action]") : null;
  if (!target) {
    return;
  }
  const action = target.getAttribute("data-action");
  switch (action) {
    case "toggle-groups":
      event.preventDefault();
      toggleGroupsPanel();
      break;
    case "toggle-info":
      event.preventDefault();
      toggleInfoPanel();
      break;
    case "close-info":
      event.preventDefault();
      closeInfoPanel();
      break;
    case "open-settings":
      event.preventDefault();
      openSettings();
      break;
    case "close-settings":
      event.preventDefault();
      closeSettings();
      break;
    case "reply":
      event.preventDefault();
      setReplyTo(target.getAttribute("data-message-id") || "");
      break;
    case "cancel-reply":
      event.preventDefault();
      clearReply();
      break;
    case "select-role":
      event.preventDefault();
      selectRole(target.getAttribute("data-role") || "");
      break;
    case "select-group":
      event.preventDefault();
      openGroup(target.getAttribute("data-group-id") || "");
      closeGroupsPanel();
      break;
    case "new-group": {
      event.preventDefault();
      const form = $("new-group-form");
      if (form) {
        form.hidden = false;
        $("new-group-name")?.focus();
      }
      break;
    }
    case "focus-open-group":
      event.preventDefault();
      if (isNarrowGroups()) {
        openGroupsPanel();
      }
      $("open-group-id")?.focus();
      break;
    case "forget-group":
      event.preventDefault();
      forgetGroupAction(target.getAttribute("data-group-id") || "");
      break;
    case "show-artifact":
      event.preventDefault();
      void showArtifact(target.getAttribute("data-artifact-id") || "");
      break;
    case "copy-group-id":
      event.preventDefault();
      void copyGroupId(target.getAttribute("data-id") || "");
      break;
    case "copy-group-link":
      event.preventDefault();
      void copyGroupLink();
      break;
    case "copy-artifact":
      event.preventDefault();
      void copyArtifact(target.getAttribute("data-artifact-id") || "");
      break;
    case "download-artifact":
      event.preventDefault();
      void downloadArtifact(target.getAttribute("data-artifact-id") || "");
      break;
    case "copy-code":
      event.preventDefault();
      void copyCode(target);
      break;
    case "export-receipts-json":
      event.preventDefault();
      exportReceipts("json");
      break;
    case "export-receipts-csv":
      event.preventDefault();
      exportReceipts("csv");
      break;
    case "cancel-new-group": {
      event.preventDefault();
      const form = $("new-group-form");
      if (form) {
        form.hidden = true;
      }
      break;
    }
    case "refresh":
      event.preventDefault();
      void refreshAll();
      break;
    case "focus-composer":
      event.preventDefault();
      focusComposer();
      break;
    case "show-receipt":
      event.preventDefault();
      showReceipt(target.getAttribute("data-receipt-id") || "");
      break;
    case "retry-pending":
      event.preventDefault();
      void retryPending();
      break;
    case "abandon-pending":
      event.preventDefault();
      abandonPending();
      break;
    case "refresh-provider":
      event.preventDefault();
      void loadProviderConfig({ quiet: false });
      break;
    case "show-connection-help":
      event.preventDefault();
      notice(
        "info",
        "Connection help",
        "Start the backend, then run scripts/midtest_ui_server.py to start the same-origin proxy. Point --state to the backend state directory or --token-file directly to member-tokens.json. The owner token is never sent to the browser.",
      );
      break;
    default:
      break;
  }
}

function onInfoTabClick(event) {
  const tab = event.target instanceof Element ? event.target.closest("[data-info-tab]") : null;
  if (!tab) {
    return;
  }
  state.infoTab = tab.getAttribute("data-info-tab") || "artifacts";
  renderInfoTabs();
  renderAll();
}

function wireEvents() {
  document.addEventListener("click", onDocumentClick);
  document.querySelector(".tabs")?.addEventListener("click", onInfoTabClick);

  $("composer")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void submitQuestion();
  });
  $("composer-input")?.addEventListener("input", () => {
    autoGrow();
    updateComposerState();
    scheduleDraftSave();
  });
  $("group-search")?.addEventListener("input", (event) => {
    state.groupQuery =
      event.target instanceof HTMLInputElement ? event.target.value : "";
    renderAll();
  });
  $("group-sort")?.addEventListener("change", (event) => {
    state.groupSort =
      event.target instanceof HTMLSelectElement ? event.target.value : "recent";
    renderAll();
  });
  $("receipt-role-filter")?.addEventListener("change", (event) => {
    state.receiptFilterRole =
      event.target instanceof HTMLSelectElement ? event.target.value : "all";
    renderAll();
  });
  $("receipt-state-filter")?.addEventListener("change", (event) => {
    state.receiptFilterState =
      event.target instanceof HTMLSelectElement ? event.target.value : "all";
    renderAll();
  });
  $("composer-input")?.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) {
      event.preventDefault();
      void submitQuestion();
    }
  });
  $("target-role")?.addEventListener("change", (event) => {
    const value = event.target instanceof HTMLSelectElement ? event.target.value : "";
    selectRole(value);
  });
  $("new-group-form")?.addEventListener("submit", (event) => {
    void createGroupFromForm(event);
  });
  $("open-group-form")?.addEventListener("submit", (event) => {
    void openGroupFromForm(event);
  });
  $("backdrop")?.addEventListener("click", () => {
    closeAllPanels();
  });
  document.addEventListener("keydown", (event) => {
    if (event.key !== "Escape") {
      return;
    }
    const settings = $("settings-drawer");
    if (settings && !settings.hidden) {
      return;
    }
    if (isOverlayActive("groups") || isOverlayActive("info")) {
      event.preventDefault();
      closeAllPanels();
    }
  });
  window.addEventListener("resize", () => {
    if (!isNarrowGroups() && isOverlayActive("groups")) {
      closeGroupsPanel();
    }
    if (!isNarrowInfo() && isOverlayActive("info")) {
      closeInfoPanel();
    }
  });
  window.addEventListener("app:notice-expired", () => {
    renderAll();
  });
}

async function boot() {
  initSettings();
  wireEvents();
  renderAll();
  await checkHealth();
  await Promise.allSettled([
    loadProviderConfig({ quiet: true }),
    loadGroups({ selectFirst: false }),
  ]);
  const params = new URLSearchParams(window.location.search);
  if (params.get("tab") === "receipts" || params.get("tab") === "artifacts") {
    state.infoTab = params.get("tab");
  }
  const requested = params.get("group_id");
  if (requested) {
    await openGroup(requested, { force: true });
  } else {
    await loadGroups({ selectFirst: true });
  }
  renderAll();
  autoGrow();
  if (params.get("settings") === "1") {
    openSettings();
  }
}

boot();
