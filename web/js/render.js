import {
  PRESET,
  ROLES,
  STATUS_DETAILS,
  STATUS_LABELS,
  findMessage,
  groupLead,
  groupRoles,
  isFirstTurn,
  roleName,
  state,
} from "./state.js";
import { avatarSvg } from "./avatars.js";

const $ = (id) => document.getElementById(id);

export function escapeHtml(value) {
  return String(value ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function inlineCodeHtml(segment) {
  return String(segment)
    .split(/(`[^`\n]+`)/g)
    .map((part) => {
      if (part.startsWith("`") && part.endsWith("`") && part.length > 2) {
        return `<code>${escapeHtml(part.slice(1, -1))}</code>`;
      }
      return escapeHtml(part);
    })
    .join("");
}

/**
 * Safe subset of Markdown: fenced code blocks and inline code only.
 * Every character is escaped before it reaches the DOM; no raw HTML from a
 * model or artifact is ever interpreted.
 */
export function formatMessageText(text) {
  const raw = String(text ?? "");
  const parts = raw.split("```");
  return parts
    .map((part, index) => {
      if (index % 2 === 0) {
        return inlineCodeHtml(part);
      }
      let lang = "code";
      let code = part;
      const firstNewline = part.indexOf("\n");
      if (firstNewline >= 0) {
        const label = part.slice(0, firstNewline).trim();
        if (label) {
          lang = label.slice(0, 24);
        }
        code = part.slice(firstNewline + 1);
      }
      return `<div class="code-block">
        <div class="code-block__head">
          <span class="code-block__lang">${escapeHtml(lang)}</span>
          <button class="text-btn" type="button" data-action="copy-code">Copy</button>
        </div>
        <pre><code>${escapeHtml(code)}</code></pre>
      </div>`;
    })
    .join("");
}

export function shortId(value, length = 8) {
  if (!value) {
    return "Unknown";
  }
  let text = String(value);
  for (const prefix of ["group_", "msg_", "artifact_", "role_", "request_"]) {
    if (text.startsWith(prefix)) {
      text = text.slice(prefix.length);
      break;
    }
  }
  return text.length <= length ? text : text.slice(0, length);
}

export function formatTime(value) {
  if (!value) {
    return "Time unknown";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return String(value);
  }
  return new Intl.DateTimeFormat("en-US", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
    hour12: false,
  }).format(date);
}

export function formatDay(value) {
  if (!value) {
    return null;
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return null;
  }
  return new Intl.DateTimeFormat("en-US", {
    year: "numeric",
    month: "2-digit",
    day: "2-digit",
  }).format(date);
}

export function formatElapsed(ms) {
  if (!Number.isFinite(ms) || ms < 0) {
    return "Elapsed time unknown";
  }
  if (ms < 1000) {
    return "Less than 1 s";
  }
  const seconds = Math.round(ms / 1000);
  if (seconds < 60) {
    return `${seconds} s`;
  }
  const minutes = Math.floor(seconds / 60);
  const rest = seconds % 60;
  return rest ? `${minutes} min ${rest} s` : `${minutes} min`;
}

export function formatBytes(value) {
  if (!Number.isInteger(value) || value < 0) {
    return "Unknown";
  }
  if (value < 1024) {
    return `${value} B`;
  }
  if (value < 1024 * 1024) {
    return `${(value / 1024).toFixed(1)} KB`;
  }
  return `${(value / (1024 * 1024)).toFixed(1)} MB`;
}

export function usageText(value) {
  return Number.isInteger(value) && value >= 0 ? String(value) : "Unknown";
}

export function receiptState(receipt) {
  if (!receipt) {
    return "unknown";
  }
  const outcome = String(receipt.outcome || "").toLowerCase();
  if (outcome === "publishable_text") {
    return "success";
  }
  if (outcome === "http_response") {
    return "failed";
  }
  if (outcome === "preflight_not_sent" || outcome === "connect_not_sent") {
    return "not-sent";
  }
  if (outcome === "send_unknown") {
    return "unknown";
  }
  if (["success", "succeeded", "ok", "completed", "applied"].includes(outcome)) {
    return "success";
  }
  if (["failed", "error", "rejected", "failed_before_send", "not_sent"].includes(outcome)) {
    return "failed";
  }
  if (receipt.request_sent === false) {
    return "not-sent";
  }
  if (Number.isInteger(receipt.http_status)) {
    return receipt.http_status >= 200 && receipt.http_status < 300
      ? "success"
      : "failed";
  }
  return "unknown";
}

export function outcomeLabel(receipt) {
  if (!receipt) {
    return "Outcome unknown";
  }
  const outcome = String(receipt.outcome || "").toLowerCase();
  const labels = {
    publishable_text: "Success",
    http_response: "HTTP response received",
    preflight_not_sent: "Not sent (preflight)",
    connect_not_sent: "Not sent (connection failed)",
    send_unknown: "Send outcome unknown",
    success: "Success",
    succeeded: "Success",
    ok: "Success",
    completed: "Success",
    applied: "Success",
    failed: "Failed",
    error: "Failed",
    rejected: "Rejected",
    failed_before_send: "Not sent",
    not_sent: "Not sent",
    unknown: "Outcome unknown",
    uncertain: "Outcome unknown",
  };
  if (labels[outcome]) {
    return labels[outcome];
  }
  if (Number.isInteger(receipt.http_status)) {
    return receipt.http_status >= 200 && receipt.http_status < 300 ? "Success" : "Failed";
  }
  return "Outcome unknown";
}

export function receiptSummary(receipt) {
  if (!receipt) {
    return "Receipt missing";
  }
  const stateName = receiptState(receipt);
  if (stateName === "unknown") {
    return "Send outcome unknown";
  }
  if (stateName === "not-sent") {
    return receipt.error_type
      ? `Not sent · ${receipt.error_type}`
      : "Not sent";
  }
  if (stateName === "failed") {
    return `The call returned no usable reply${
      Number.isInteger(receipt.http_status) ? ` · HTTP ${receipt.http_status}` : ""
    }${receipt.error_type ? ` · ${receipt.error_type}` : ""}`;
  }
  const total =
    receipt.usage.total_tokens ??
    (Number.isInteger(receipt.usage.prompt_tokens) ||
    Number.isInteger(receipt.usage.completion_tokens)
      ? (receipt.usage.prompt_tokens || 0) + (receipt.usage.completion_tokens || 0)
      : null);
  const success = receipt.transport === "httpx_mock" ? "Offline mock succeeded" : "Call succeeded";
  return Number.isInteger(total)
    ? `${success} · ${total} tokens`
    : `${success} · usage unknown`;
}

function statusForUi() {
  if (state.provider.available === false) {
    return state.provider.status === "unconfigured" ? "unconfigured" : state.provider.status;
  }
  return state.provider.status;
}

function roleForMessage(message) {
  if (ROLES[message.role]) {
    return ROLES[message.role];
  }
  if (message.target_role && ROLES[message.target_role]) {
    return ROLES[message.target_role];
  }
  return null;
}

function authorName(message) {
  if (message.role === "user") {
    return "You";
  }
  return message.author_name || roleForMessage(message)?.name || "System";
}

function roleLabel(message) {
  if (message.role === "user") {
    const target = message.target_role ? ROLES[message.target_role] : null;
    return target ? `To ${target.name} · ${target.label}` : "Question author";
  }
  return roleForMessage(message)?.label || "System message";
}

function timeLabel(message) {
  if (message.created_at) {
    const formatted = formatTime(message.created_at);
    if (formatted !== "Time unknown") {
      return formatted;
    }
  }
  if (Number.isInteger(message.sequence)) {
    return `Sequence ${message.sequence}`;
  }
  return "Time unknown";
}

function replyQuoteHtml(message) {
  if (!message.reply_to) {
    return "";
  }
  const original = findMessage(message.reply_to);
  const who = original ? authorName(original) : "Original message";
  const excerpt = original
    ? original.content.replace(/\s+/g, " ").slice(0, 110)
    : "The original message is no longer in this view";
  const verb = message.kind === "answer" ? "Follow up" : "Reply";
  return `<blockquote class="reply-quote">
    <div class="reply-quote__who">${verb} ${escapeHtml(who)} · #${escapeHtml(
      shortId(message.reply_to),
    )}</div>
    <div class="reply-quote__excerpt">${escapeHtml(excerpt)}${
      excerpt.length >= 110 ? "…" : ""
    }</div>
  </blockquote>`;
}

function receiptChipHtml(receipt) {
  if (!receipt) {
    return "";
  }
  const stateName = receiptState(receipt);
  return `<div class="receipt-chip" data-state="${stateName}" title="${escapeHtml(
    receipt.request_id ? `Receipt ${receipt.request_id}` : "Call receipt",
  )}">${escapeHtml(receiptSummary(receipt))}</div>`;
}

function localStatusBadge(message) {
  if (message.localStatus === "sending") {
    return '<span class="message__status" data-state="sending">Sending</span>';
  }
  if (message.localStatus === "unknown") {
    return '<span class="message__status" data-state="unknown">Send outcome unknown</span>';
  }
  if (message.localStatus === "failed") {
    return '<span class="message__status" data-state="failed">Not sent</span>';
  }
  if (message.localStatus === "abandoned") {
    return '<span class="message__status" data-state="failed">Tracking stopped</span>';
  }
  return "";
}

function pendingBoxHtml(message) {
  const isAgent = message.role !== "user";
  const elapsed = state.pending
    ? Date.now() - state.pending.startedAt
    : 0;
  const title = isAgent ? "Waiting for model reply…" : "Sending…";
  const hint = isAgent
    ? "The backend does not stream. The reply will appear when it is complete."
    : "The request is with the local backend. Do not send it again.";
  return `<div class="pending-box">
    <div class="pending-box__line">
      <span class="pending-box__icon" aria-hidden="true">⌛</span>
      <span>${title}</span>
      <span class="pending-box__elapsed" data-pending-elapsed>${formatElapsed(elapsed)}</span>
    </div>
    <p class="pending-box__hint">${hint}</p>
  </div>`;
}

function unknownBoxHtml(message) {
  const isAgent = message.role !== "user";
  const blocked = Boolean(state.pending?.blocked);
  return `<div class="pending-box">
    <div class="pending-box__line">
      <span class="pending-box__icon" aria-hidden="true">!</span>
      <span>Send outcome unknown</span>
    </div>
    <p class="pending-box__hint">${
      blocked
        ? "The backend marked this turn unresolved and blocked retry. Check the receipt. The request will not be sent again automatically."
        : "The send outcome is unknown. Check the receipt or retry with the same key. The request will not be sent again automatically."
    }</p>
    <div class="pending-box__actions">
      ${
        isAgent && state.pending && !blocked
          ? '<button class="mini-btn" type="button" data-action="retry-pending">Retry with the same key</button>'
          : ""
      }
      <button class="text-btn" type="button" data-action="show-receipt">View receipt</button>
      ${
        isAgent && state.pending
          ? '<button class="text-btn text-btn--danger" type="button" data-action="abandon-pending">Stop tracking</button>'
          : ""
      }
    </div>
  </div>`;
}

function messageHtml(message) {
  if (message.role === "system") {
    return `<article class="message message--system" data-message-id="${escapeHtml(
      message.message_id,
    )}">
      <div class="message__bubble">
        <div class="message__meta">
          <span class="message__author">System</span>
          <time>${escapeHtml(formatTime(message.created_at))}</time>
        </div>
        <div class="message__body">${escapeHtml(message.content)}</div>
      </div>
    </article>`;
  }

  const isUser = message.role === "user";
  const role = isUser ? message.target_role : message.role;
  const roleVars = ROLES[role] ? `role-${role}` : "";
  const avatar = isUser
    ? '<div class="user-tile" aria-hidden="true">YOU</div>'
    : `<div class="avatar avatar--${role}" aria-hidden="true">${avatarSvg(role)}</div>`;

  const isPending = message.localStatus === "sending";
  const isUnknown = message.localStatus === "unknown";
  const body = isPending
    ? pendingBoxHtml(message)
    : isUnknown
      ? `${
          message.content
            ? `<div class="message__body">${formatMessageText(message.content)}</div>`
            : ""
        }${unknownBoxHtml(message)}`
      : `<div class="message__body">${formatMessageText(message.content)}</div>`;

  const canReply =
    message.kind === "role_reply" &&
    !isPending &&
    !isUnknown &&
    message.localStatus !== "abandoned" &&
    message.message_id &&
    !String(message.message_id).startsWith("pending_");

  const artifactLinks =
    message.artifacts?.length > 0
      ? `<div class="message__artifacts">${message.artifacts
          .map(
            (artifact) =>
              `<button class="text-btn" type="button" data-action="show-artifact" data-artifact-id="${escapeHtml(
                artifact.artifact_id,
              )}">Artifact · ${escapeHtml(artifact.name)}</button>`,
          )
          .join("")}</div>`
      : "";

  return `<article class="message ${
    isUser ? "message--user" : "message--agent"
  } ${roleVars}" data-message-id="${escapeHtml(message.message_id)}">
    ${avatar}
    <div class="message__bubble">
      <div class="message__meta">
        <span class="message__author">${escapeHtml(authorName(message))}</span>
        <span class="message__role">${escapeHtml(roleLabel(message))}</span>
        ${localStatusBadge(message)}
        <time datetime="${escapeHtml(message.created_at || "")}">${escapeHtml(
          timeLabel(message),
        )}</time>
      </div>
      ${replyQuoteHtml(message)}
      ${body}
      ${artifactLinks}
      ${receiptChipHtml(message.receipt)}
      <div class="message__actions">
        ${
          canReply
            ? `<button class="text-btn" type="button" data-action="reply" data-message-id="${escapeHtml(
                message.message_id,
              )}">Follow up</button>`
            : ""
        }
        ${
          message.receipt
            ? `<button class="text-btn" type="button" data-action="show-receipt" data-receipt-id="${escapeHtml(
                message.receipt.request_id || "",
              )}">View receipt</button>`
            : ""
        }
      </div>
    </div>
  </article>`;
}

function timelineEmptyHtml() {
  if (!state.currentGroupId) {
    return `<div class="empty-state">
      <div class="empty-state__art" aria-hidden="true">${pixelTerminalSvg()}</div>
      <h2>Create or open a group</h2>
      <p>The backend does not list groups. New group IDs are saved locally, or you can paste an existing group ID. History, artifacts, and receipts always come from the backend.</p>
      <div class="empty-state__actions">
        <button class="btn btn--primary" type="button" data-action="new-group">Create a group</button>
        <button class="btn btn--secondary" type="button" data-action="focus-open-group">Open an existing group</button>
      </div>
    </div>`;
  }
  return `<div class="empty-state">
    <div class="empty-state__art" aria-hidden="true">${pixelTerminalSvg()}</div>
    <h2>No messages yet</h2>
    <p>${escapeHtml(openingHint())}. The workbench displays the model reply once it is complete.</p>
    <button class="btn btn--primary" type="button" data-action="focus-composer">Write the first question</button>
  </div>`;
}

function pixelTerminalSvg() {
  return `<svg viewBox="0 0 16 16" width="58" height="58" shape-rendering="crispEdges" aria-hidden="true">
    <rect x="1" y="2" width="14" height="11" fill="#1e2430"/>
    <rect x="2" y="3" width="12" height="8" fill="#e4eaff"/>
    <rect x="3" y="4" width="2" height="1" fill="#2e5bff"/>
    <rect x="6" y="4" width="1" height="1" fill="#2e5bff"/>
    <rect x="3" y="6" width="6" height="1" fill="#2e5bff"/>
    <rect x="3" y="8" width="3" height="1" fill="#d98b16"/>
    <rect x="11" y="4" width="2" height="1" fill="#7b4fd1"/>
    <rect x="11" y="6" width="2" height="1" fill="#2f7d4f"/>
    <rect x="4" y="13" width="8" height="1" fill="#1e2430"/>
  </svg>`;
}

function openingHint() {
  const lead = groupLead();
  if (lead) {
    return `${roleName(lead)} gets the first question`;
  }
  return state.currentGroupId ? "Waiting for group roles" : "Create or open a group to see its roles";
}

function renderRoles() {
  const roles = groupRoles();
  const count = $("role-count");
  const note = $("role-note");
  if (count) {
    count.textContent = String(roles.length);
  }
  if (note) {
    note.textContent = roles.length
      ? `${openingHint()}. You can pick any role for later questions.`
      : `${openingHint()}.`;
  }
  const list = $("role-list");
  if (!list) {
    return;
  }
  list.innerHTML = roles.map((roleId) => {
    const role = ROLES[roleId];
    const current = state.targetRole === roleId ? 'aria-current="true"' : "";
    return `<li>
      <button class="role-item role-${roleId}" type="button" data-action="select-role" data-role="${roleId}" ${current}>
        <span class="avatar avatar--${roleId}" aria-hidden="true">${avatarSvg(roleId)}</span>
        <span class="role-item__text">
          <span class="role-item__name">${escapeHtml(role.name)}</span>
          <span class="role-item__label">${escapeHtml(role.label)}</span>
        </span>
        <span class="role-item__bar" aria-hidden="true"></span>
      </button>
    </li>`;
  }).join("");
}

function visibleGroups() {
  const query = state.groupQuery.trim().toLowerCase();
  const filtered = state.groups.filter(
    (group) =>
      !query ||
      group.name.toLowerCase().includes(query) ||
      group.group_id.toLowerCase().includes(query),
  );
  if (state.groupSort === "name") {
    filtered.sort((a, b) => a.name.localeCompare(b.name, "en-US"));
  } else {
    filtered.sort(
      (a, b) =>
        String(b.last_opened_at || "").localeCompare(
          String(a.last_opened_at || ""),
        ) || a.name.localeCompare(b.name, "en-US"),
    );
  }
  return filtered;
}

function renderGroups() {
  const list = $("group-list");
  const note = $("group-interface-note");
  const newBtn = $("new-group-btn");
  const copyLink = $("copy-group-link");
  if (!list) {
    return;
  }

  const groups = visibleGroups();
  if (state.loading.groups) {
    list.innerHTML = '<div class="group-empty">Loading saved groups…</div>';
  } else if (state.groupsInterface === "error") {
    list.innerHTML =
      '<div class="group-empty">Saved groups are unavailable. You can still open a group by its group_id.</div>';
  } else if (!state.groups.length) {
    list.innerHTML =
      '<div class="group-empty">No groups are saved yet. Create a group or paste a group_id to open one.</div>';
  } else if (!groups.length) {
    list.innerHTML = `<div class="group-empty">No groups match “${escapeHtml(
      state.groupQuery,
    )}”. Clear the search and try again.</div>`;
  } else {
    list.innerHTML = groups
      .map((group) => {
        const current =
          group.group_id === state.currentGroupId ? 'aria-current="true"' : "";
        return `<div class="group-row">
          <button class="group-item" type="button" data-action="select-group" data-group-id="${escapeHtml(
            group.group_id,
          )}" ${current}>
            <span class="group-item__name">${escapeHtml(group.name)}</span>
            <span class="group-item__meta">#${escapeHtml(
              shortId(group.group_id, 12),
            )}</span>
          </button>
          <button class="group-forget" type="button" data-action="forget-group" data-group-id="${escapeHtml(
            group.group_id,
          )}" title="Remove from this browser only. The backend group is not deleted." aria-label="Remove locally: ${escapeHtml(
            group.name,
          )}">×</button>
        </div>`;
      })
      .join("");
  }

  if (newBtn) {
    newBtn.disabled = false;
    newBtn.title = "Creating a group does not call the model";
  }
  const sortSelect = $("group-sort");
  if (sortSelect) {
    sortSelect.value = state.groupSort;
  }
  if (copyLink) {
    copyLink.hidden = !state.currentGroupId;
  }

  if (note) {
    if (state.groupsInterface === "error") {
      note.textContent = state.groupsError || "Could not load saved groups.";
    } else if (state.groupQuery && state.groups.length) {
      note.textContent = `Showing ${groups.length} of ${state.groups.length} saved groups.`;
    } else if (state.groups.length) {
      note.textContent =
        "Only group IDs and names are saved locally. Messages, artifacts, and receipts come from the backend.";
    } else {
      note.textContent = "Only group IDs and names are saved locally, not messages or credentials.";
    }
  }
}

function renderHeader() {
  const groupName = state.currentGroup?.name || "No group selected";
  const groupChip = $("group-chip-name");
  if (groupChip) {
    groupChip.textContent = groupName;
  }
  const title = $("chat-title");
  if (title) {
    title.textContent = state.currentGroup?.name || "No group selected";
  }
  const sub = $("chat-sub");
  if (sub) {
    if (state.currentGroup) {
      const count = state.messages.filter((message) => !message.localStatus).length;
      sub.textContent = `${count} saved message${count === 1 ? "" : "s"} · #${shortId(
        state.currentGroup.group_id,
      )} · ${openingHint()}`;
    } else {
      sub.textContent = openingHint();
    }
  }

  const modelName = $("model-chip-name");
  if (modelName) {
    if (state.provider.fixedMode) {
      modelName.textContent = "Fixed mode";
    } else {
      modelName.textContent = state.provider.configured
        ? state.provider.model || "Configured"
        : "Not configured";
    }
  }
  const dot = $("model-dot");
  if (dot) {
    dot.dataset.state = statusForUi();
  }
  const badge = $("call-status-badge");
  if (badge) {
    const status = statusForUi();
    badge.dataset.state = status;
    badge.textContent = STATUS_LABELS[status] || "Status unknown";
    badge.title = STATUS_DETAILS[status] || "";
  }

  const select = $("target-role");
  if (select) {
    select.innerHTML = groupRoles().map(
      (roleId) =>
        `<option value="${roleId}">${escapeHtml(ROLES[roleId].name)} · ${escapeHtml(
          ROLES[roleId].label,
        )}</option>`,
    ).join("");
    select.value = state.targetRole || "";
  }
}

function renderReplyBar() {
  const bar = $("reply-bar");
  const title = $("reply-bar-title");
  const excerpt = $("reply-bar-excerpt");
  if (!bar || !title || !excerpt) {
    return;
  }
  if (!state.replyTo) {
    bar.hidden = true;
    return;
  }
  const original = findMessage(state.replyTo.message_id);
  const who = original ? authorName(original) : state.replyTo.author || "Original message";
  const text = original
    ? original.content.replace(/\s+/g, " ")
    : state.replyTo.excerpt || "";
  title.innerHTML = `Replying to <strong>${escapeHtml(who)}</strong> · Message <code>#${escapeHtml(
    shortId(state.replyTo.message_id),
  )}</code>`;
  excerpt.textContent =
    text.length > 120 ? `${text.slice(0, 120)}…` : text || "(No text)";
  bar.hidden = false;
}

function renderTimeline() {
  const timeline = $("timeline");
  if (!timeline) {
    return;
  }
  const nearBottom =
    timeline.scrollHeight - timeline.scrollTop - timeline.clientHeight < 96;
  const previousTop = timeline.scrollTop;

  if (state.loading.group) {
    timeline.innerHTML = '<div class="loading-line">Loading group history…</div>';
    timeline.scrollTop = 0;
    return;
  }

  if (!state.messages.length) {
    timeline.innerHTML = timelineEmptyHtml();
    return;
  }

  let lastDay = null;
  const parts = [];
  for (const message of state.messages) {
    const day = formatDay(message.created_at);
    if (day && day !== lastDay) {
      parts.push(`<div class="timeline__day">${escapeHtml(day)}</div>`);
      lastDay = day;
    }
    parts.push(messageHtml(message));
  }
  timeline.innerHTML = parts.join("");

  if (nearBottom) {
    timeline.scrollTop = timeline.scrollHeight;
  } else {
    timeline.scrollTop = previousTop;
  }
}

function renderNotices() {
  const stack = $("notice-stack");
  if (!stack) {
    return;
  }
  stack.innerHTML = state.notices
    .map((notice) => {
      const actions = (notice.actions || [])
        .map(
          (action) =>
            `<button class="text-btn ${
              action.danger ? "text-btn--danger" : ""
            }" type="button" data-action="${escapeHtml(
              action.action,
            )}" data-id="${escapeHtml(action.id || "")}">${escapeHtml(
              action.label,
            )}</button>`,
        )
        .join("");
      return `<div class="notice" data-kind="${escapeHtml(notice.kind)}" data-notice-id="${escapeHtml(
        notice.id,
      )}">
        <span class="pending-box__icon" aria-hidden="true">${
          notice.kind === "success"
            ? "✓"
            : notice.kind === "danger"
              ? "!"
              : notice.kind === "warning"
                ? "▲"
                : "i"
        }</span>
        <div class="notice__content">
          <div class="notice__title">${escapeHtml(notice.title)}</div>
          ${
            notice.body
              ? `<div class="notice__body">${escapeHtml(notice.body)}</div>`
              : ""
          }
          ${actions ? `<div class="notice__actions">${actions}</div>` : ""}
        </div>
      </div>`;
    })
    .join("");
}

function artifactCard(artifact) {
  const role = artifact.producer_role ? ROLES[artifact.producer_role] : null;
  const loaded = Boolean(artifact.content_preview);
  const preview = loaded
    ? `<details class="details"><summary>View text</summary><pre>${escapeHtml(
        artifact.content_preview,
      )}</pre></details>`
    : "";
  return `<article class="artifact-card" data-artifact-id="${escapeHtml(
    artifact.artifact_id,
  )}">
    <div class="artifact-card__head">
      <span class="artifact-kind">${escapeHtml(artifact.kind || "Text")}</span>
      ${role ? `<span class="message__role role-${artifact.producer_role}">${escapeHtml(role.name)}</span>` : ""}
    </div>
    <h3>${escapeHtml(artifact.name)}</h3>
    <dl class="artifact-meta">
      <dt>ID</dt><dd>#${escapeHtml(shortId(artifact.artifact_id, 12))}</dd>
      <dt>SHA-256</dt><dd>${escapeHtml(artifact.sha256 ? shortId(artifact.sha256, 16) : "Unknown")}</dd>
      <dt>Linked message</dt><dd>#${escapeHtml(shortId(artifact.message_id || "", 12))}</dd>
    </dl>
    ${preview}
    <div class="details">
      ${
        loaded
          ? `<div class="artifact-actions">
              <button class="text-btn" type="button" data-action="copy-artifact" data-artifact-id="${escapeHtml(
                artifact.artifact_id,
              )}">Copy text</button>
              <button class="text-btn" type="button" data-action="download-artifact" data-artifact-id="${escapeHtml(
                artifact.artifact_id,
              )}">Download text</button>
            </div>`
          : `<button class="text-btn" type="button" data-action="show-artifact" data-artifact-id="${escapeHtml(
              artifact.artifact_id,
            )}">Load text</button>`
      }
    </div>
  </article>`;
}

function renderArtifacts() {
  const list = $("artifact-list");
  const count = $("artifact-count");
  if (count) {
    count.textContent = String(state.artifacts.length);
  }
  if (!list) {
    return;
  }
  if (!state.artifacts.length) {
    list.innerHTML =
      '<div class="empty-mini"><strong>No artifacts yet</strong>Artifacts come from group messages. Select an artifact to load its text.</div>';
    return;
  }
  list.innerHTML = state.artifacts.map(artifactCard).join("");
}

function sentLabel(receipt) {
  if (receipt.request_sent === true) {
    return "Yes";
  }
  if (receipt.request_sent === false) {
    return "No";
  }
  return "Unknown";
}

function receiptCard(receipt) {
  const stateName = receiptState(receipt);
  const role = receipt.target_role ? ROLES[receipt.target_role] : null;
  const total =
    receipt.usage.total_tokens ??
    (Number.isInteger(receipt.usage.prompt_tokens) ||
    Number.isInteger(receipt.usage.completion_tokens)
      ? (receipt.usage.prompt_tokens || 0) + (receipt.usage.completion_tokens || 0)
      : null);
  return `<article class="receipt-card" data-receipt-id="${escapeHtml(
    receipt.request_id,
  )}">
    <div class="receipt-card__head">
      <span class="receipt-outcome" data-state="${stateName}">${escapeHtml(
        outcomeLabel(receipt),
      )}</span>
      ${role ? `<span class="message__role role-${receipt.target_role}">${escapeHtml(role.name)}</span>` : ""}
    </div>
    <h3>${escapeHtml(receipt.request_id ? `#${shortId(receipt.request_id, 12)}` : "Receipt")}</h3>
    <dl class="receipt-meta">
      <dt>Model used</dt><dd>${escapeHtml(receipt.model || "Unknown")}</dd>
      <dt>Provider</dt><dd>${escapeHtml(receipt.provider || "Unknown")}</dd>
      <dt>Transport</dt><dd>${escapeHtml(
        receipt.transport === "httpx_mock" ? "Offline mock" : receipt.transport || "Unknown",
      )}</dd>
      <dt>HTTP</dt><dd>${Number.isInteger(receipt.http_status) ? escapeHtml(String(receipt.http_status)) : "Unknown"}</dd>
      <dt>Sent</dt><dd>${escapeHtml(sentLabel(receipt))}</dd>
      <dt>Attempts</dt><dd>${Number.isInteger(receipt.request_attempts) ? escapeHtml(String(receipt.request_attempts)) : "Unknown"}</dd>
      <dt>finish_reason</dt><dd>${escapeHtml(receipt.finish_reason || "Unknown")}</dd>
      <dt>Output limit</dt><dd>${Number.isInteger(receipt.max_output_tokens) ? escapeHtml(String(receipt.max_output_tokens)) : "Unknown"}</dd>
      <dt>Elapsed</dt><dd>${escapeHtml(formatElapsed(receipt.elapsed_ms))}</dd>
      <dt>Input message</dt><dd>#${escapeHtml(shortId(receipt.input_message_id || "", 12))}</dd>
      <dt>Sequence</dt><dd>${Number.isInteger(receipt.sequence) ? escapeHtml(String(receipt.sequence)) : "Unknown"}</dd>
      ${
        receipt.error_type
          ? `<dt>Error type</dt><dd>${escapeHtml(receipt.error_type)}</dd>`
          : ""
      }
      ${
        receipt.observation
          ? `<dt>Observation</dt><dd>${escapeHtml(receipt.observation)}</dd>`
          : ""
      }
    </dl>
    <dl class="usage-grid">
      <div><dt>Input</dt><dd>${escapeHtml(usageText(receipt.usage.prompt_tokens))}</dd></div>
      <div><dt>Output</dt><dd>${escapeHtml(usageText(receipt.usage.completion_tokens))}</dd></div>
      <div><dt>Total</dt><dd>${escapeHtml(usageText(total))}</dd></div>
    </dl>
  </article>`;
}

export function filteredReceipts() {
  return state.receipts.filter((receipt) => {
    if (
      state.receiptFilterRole !== "all" &&
      receipt.target_role !== state.receiptFilterRole
    ) {
      return false;
    }
    if (
      state.receiptFilterState !== "all" &&
      receiptState(receipt) !== state.receiptFilterState
    ) {
      return false;
    }
    return true;
  });
}

function renderReceipts() {
  const list = $("receipt-list");
  const count = $("receipt-count");
  const note = $("receipt-filter-note");
  const roleFilter = $("receipt-role-filter");
  const stateFilter = $("receipt-state-filter");
  if (count) {
    count.textContent = String(state.receipts.length);
  }
  if (roleFilter) {
    roleFilter.innerHTML = '<option value="all">All roles</option>' + groupRoles().map(
      (roleId) => `<option value="${roleId}">${escapeHtml(roleName(roleId))}</option>`,
    ).join("");
    roleFilter.value = state.receiptFilterRole;
  }
  if (stateFilter) {
    stateFilter.value = state.receiptFilterState;
  }

  const filtered = filteredReceipts();
  if (note) {
    if (!state.receipts.length) {
      note.textContent = "No receipts yet. Missing token usage is shown as Unknown, not 0.";
    } else if (!filtered.length) {
      note.textContent = "No receipts match these filters.";
    } else {
      note.textContent = `Showing ${filtered.length} of ${state.receipts.length} receipts.`;
    }
  }
  document
    .querySelectorAll(
      '[data-action="export-receipts-json"], [data-action="export-receipts-csv"]',
    )
    .forEach((button) => {
      button.disabled = !filtered.length;
    });

  if (!list) {
    return;
  }
  if (!filtered.length) {
    list.innerHTML =
      '<div class="empty-mini"><strong>No receipts to show</strong>Clear the role or outcome filter and try again.</div>';
    return;
  }
  list.innerHTML = filtered.map(receiptCard).join("");
}

function renderConnection() {
  const box = $("connection-status");
  if (!box) {
    return;
  }
  let level = "warn";
  let title = "Connecting to the local backend";
  let detail = "The browser only uses the same-origin proxy";

  if (state.connection.proxy === "missing-token") {
    level = "bad";
    title = "Local proxy is missing the owner token";
    detail = "Point --state to the backend state directory or --token-file to member-tokens.json";
  } else if (state.connection.backend === "offline") {
    level = "bad";
    title = "Backend is not running or cannot be reached";
    detail = "Start the backend with python -m macp.workspace.midtest serve";
  } else if (state.connection.auth === "denied") {
    level = "bad";
    title = "Owner token is invalid or does not have access";
    detail = "Only the owner can change model settings";
  } else if (state.connection.proxy === "ok" && state.connection.backend === "ok") {
    level = "ok";
    title = "Connected to the local backend";
    detail = state.health?.user_id
      ? `Same-origin proxy · ${state.health.user_id}`
      : "The browser only uses the same-origin proxy";
  } else if (state.connection.proxy === "ok") {
    level = "warn";
    title = "Same-origin proxy is ready";
    detail = "Waiting for the backend";
  }

  box.innerHTML = `<span class="connection__dot" data-state="${level}" aria-hidden="true"></span>
    <span>${escapeHtml(title)}<span class="connection__detail">${escapeHtml(
      detail,
    )}</span></span>`;
}

export function renderInfoTabs() {
  const isArtifacts = state.infoTab === "artifacts";
  const tabArtifacts = $("tab-artifacts");
  const tabReceipts = $("tab-receipts");
  const paneArtifacts = $("pane-artifacts");
  const paneReceipts = $("pane-receipts");
  if (tabArtifacts) {
    tabArtifacts.setAttribute("aria-selected", String(isArtifacts));
  }
  if (tabReceipts) {
    tabReceipts.setAttribute("aria-selected", String(!isArtifacts));
  }
  if (paneArtifacts) {
    paneArtifacts.hidden = !isArtifacts;
  }
  if (paneReceipts) {
    paneReceipts.hidden = isArtifacts;
  }
}

export function updateComposerState() {
  const input = $("composer-input");
  const send = $("send-btn");
  const select = $("target-role");
  const hint = $("target-hint");
  const composerHint = $("composer-hint");
  if (!input || !send) {
    return;
  }

  const blockedByPending = Boolean(state.pending);
  const noGroup = !state.currentGroupId;
  const groupReady = !noGroup && !state.loading.group && Boolean(groupLead());
  const missingQuestions = state.questionsInterface === "missing";
  const first = isFirstTurn();
  const replying = Boolean(state.replyTo);

  if (select) {
    select.disabled =
      state.sending || blockedByPending || first || !groupReady || replying;
  }
  input.disabled = state.sending;
  send.disabled =
    state.sending ||
    blockedByPending ||
    !groupReady ||
    missingQuestions ||
    !input.value.trim();

  if (state.sending) {
    send.textContent = "Waiting for model reply…";
  } else if (blockedByPending) {
    send.textContent = "Resolve pending request first";
  } else {
    send.textContent = "Send";
  }

  if (hint) {
    if (replying) {
      hint.textContent = `This follow-up goes to ${roleName(state.replyTo.role)}`;
    } else if (first) {
      hint.textContent = openingHint();
    } else if (state.sending) {
      hint.textContent = "Waiting for the complete model reply";
    } else if (blockedByPending) {
      hint.textContent = "A request has an unknown outcome";
    } else {
      hint.textContent = "You can choose any role for a new question";
    }
  }
  if (composerHint) {
    if (state.sending) {
      composerHint.textContent = "Waiting for the model reply. Sending is disabled to prevent duplicates.";
    } else if (blockedByPending) {
      composerHint.textContent = state.pending?.blocked
        ? "The backend blocked retry. View the receipt or stop tracking this request."
        : "View the receipt or retry with the same key.";
    } else if (missingQuestions) {
      composerHint.textContent = "Sending is unavailable because the question endpoint is missing.";
    } else {
      composerHint.textContent = "Ctrl + Enter to send";
    }
  }
  if (missingQuestions) {
    input.placeholder = "The question endpoint is unavailable. Model settings are still available.";
  } else if (noGroup) {
    input.placeholder = "Create or open a group first.";
  } else {
    input.placeholder = "Write a question…";
  }
}

export function renderAll() {
  renderRoles();
  renderGroups();
  renderHeader();
  renderReplyBar();
  renderTimeline();
  renderNotices();
  renderArtifacts();
  renderReceipts();
  renderInfoTabs();
  renderConnection();
  updateComposerState();
}

export { statusForUi, authorName, roleLabel };
