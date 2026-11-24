function courseRole(id, name, label, avatar) {
  return Object.freeze({ id, name, label, avatar });
}

export const ROLES = Object.freeze({
  lead: Object.freeze({
    id: "lead",
    name: "Lead",
    label: "Technical Lead",
    short: "Planning and coordination",
    description: "Clarifies goals, chooses an approach, breaks down work, and coordinates delivery.",
    color: "#2e5bff",
    soft: "#e4eaff",
    ink: "#173aae",
  }),
  dev: Object.freeze({
    id: "dev",
    name: "Dev",
    label: "Software Developer",
    short: "Implementation and debugging",
    description: "Turns requirements into working software and resolves implementation problems.",
    color: "#2f7d4f",
    soft: "#e3f3e8",
    ink: "#1d5233",
  }),
  qa: Object.freeze({
    id: "qa",
    name: "QA",
    label: "QA Engineer",
    short: "Testing and quality",
    description: "Tests from a user perspective, reproduces issues, and verifies fixes.",
    color: "#d98b16",
    soft: "#fbefd4",
    ink: "#8f5a08",
  }),
  release: Object.freeze({
    id: "release",
    name: "Release",
    label: "Release Manager",
    short: "Versioning and delivery",
    description: "Manages versions, delivers working software, and prepares release notes.",
    color: "#7b4fd1",
    soft: "#eee8fb",
    ink: "#4e2f8c",
  }),
  chief_editor: courseRole("chief_editor", "Chief Editor", "Editorial Direction", "lead"),
  reporter: courseRole("reporter", "Reporter", "Reporting and Research", "dev"),
  fact_checker: courseRole("fact_checker", "Fact Checker", "Evidence Verification", "qa"),
  editor: courseRole("editor", "Editor", "Editing and Publishing", "release"),
  fund_manager: courseRole("fund_manager", "Fund Manager", "Portfolio Strategy", "lead"),
  research: courseRole("research", "Research", "Investment Research", "dev"),
  risk: courseRole("risk", "Risk", "Risk Management", "qa"),
  marketing: courseRole("marketing", "Marketing", "Client Communication", "release"),
});

export function isCourseRole(role) {
  return typeof role === "string" && Object.hasOwn(ROLES, role);
}

export function groupRoles(group = state.currentGroup) {
  // The host emits the roster in course order, with the opening role first.
  return Object.keys(group?.roles || {}).filter(isCourseRole);
}

export function groupLead(group = state.currentGroup) {
  return groupRoles(group)[0] || null;
}

export const PRESET = Object.freeze({
  base_url: "https://api1.hkgai.net/v1",
  model: "t2_hkgai-v3_fp8_1m_e7",
  max_output_tokens: 4096,
});

export const STATUS_LABELS = Object.freeze({
  unconfigured: "Not configured",
  saved: "Saved, not verified",
  success: "Call succeeded",
  failed: "Call failed",
  "not-sent": "Not sent",
  unknown: "Send outcome unknown",
  disabled: "Settings disabled",
  error: "Could not load settings",
  loading: "Loading settings",
});

export const STATUS_DETAILS = Object.freeze({
  unconfigured: "No model is configured yet. Save your settings to use them on the next question.",
  saved: "The local backend saved the settings without verifying the API key or calling the model.",
  success: "The most recent model call receipt reports success.",
  failed: "The receipt reports a failed call. The request may still have been sent.",
  "not-sent": "The request was rejected before it was sent. Fix the issue and send it again.",
  unknown: "The outcome is unknown. Check the receipt. The request will not be sent again automatically.",
  disabled: "This backend mode does not allow model settings to be changed from the workbench.",
  error: "Could not load model settings. Check the local proxy and backend.",
  loading: "Loading the current settings.",
});

export const state = {
  health: null,
  connection: {
    proxy: "checking",
    backend: "unknown",
    auth: "unknown",
    detail: "Connecting to the local backend",
  },
  provider: {
    available: null,
    configured: false,
    base_url: null,
    model: null,
    max_output_tokens: null,
    status: "unconfigured",
    fixedMode: false,
    restarted: false,
    savedThisSession: false,
    receiptModel: null,
    lastCallAt: null,
  },
  groups: [],
  groupsInterface: "unknown",
  questionsInterface: "unknown",
  groupsError: null,
  groupQuery: "",
  groupSort: "recent",
  currentGroupId: null,
  currentGroup: null,
  messages: [],
  artifacts: [],
  receipts: [],
  replyTo: null,
  targetRole: null,
  sending: false,
  pending: null,
  notices: [],
  infoTab: "artifacts",
  receiptFilterRole: "all",
  receiptFilterState: "all",
  loading: {
    groups: false,
    group: false,
    provider: false,
  },
};

let noticeSeq = 0;

export function addNotice(kind, title, body = "", actions = [], options = {}) {
  const id = `notice_${++noticeSeq}`;
  const notice = {
    id,
    kind,
    title,
    body,
    actions,
    autoHideMs: Number.isFinite(options.autoHideMs) ? options.autoHideMs : 0,
  };
  state.notices.push(notice);
  if (notice.autoHideMs > 0) {
    window.setTimeout(() => {
      removeNotice(id);
      window.dispatchEvent(new CustomEvent("app:notice-expired"));
    }, notice.autoHideMs);
  }
  return id;
}

export function removeNotice(id) {
  const index = state.notices.findIndex((notice) => notice.id === id);
  if (index >= 0) {
    state.notices.splice(index, 1);
  }
}

export function clearNotices(kind = null) {
  if (kind === null) {
    state.notices.length = 0;
    return;
  }
  for (let index = state.notices.length - 1; index >= 0; index -= 1) {
    if (state.notices[index].kind === kind) {
      state.notices.splice(index, 1);
    }
  }
}

export function createIdempotencyKey() {
  if (globalThis.crypto && typeof globalThis.crypto.randomUUID === "function") {
    return globalThis.crypto.randomUUID();
  }
  const bytes = new Uint8Array(16);
  if (globalThis.crypto && typeof globalThis.crypto.getRandomValues === "function") {
    globalThis.crypto.getRandomValues(bytes);
  } else {
    for (let index = 0; index < bytes.length; index += 1) {
      bytes[index] = Math.floor(Math.random() * 256);
    }
  }
  bytes[6] = (bytes[6] & 0x0f) | 0x40;
  bytes[8] = (bytes[8] & 0x3f) | 0x80;
  const hex = [...bytes].map((value) => value.toString(16).padStart(2, "0"));
  return `${hex.slice(0, 4).join("")}-${hex.slice(4, 6).join("")}-${hex
    .slice(6, 8)
    .join("")}-${hex.slice(8, 10).join("")}-${hex.slice(10).join("")}`;
}

export function roleName(role) {
  return isCourseRole(role) ? ROLES[role].name : "System";
}

export function roleLabel(role) {
  return ROLES[role]?.label || "System message";
}

export function isFirstTurn() {
  // A rejected or abandoned local message was never recorded by the backend,
  // so the next send is still the group's first question.
  return !state.messages.some(
    (message) =>
      message.role === "user" &&
      message.localStatus !== "failed" &&
      message.localStatus !== "abandoned",
  );
}

export function findMessage(messageId) {
  return state.messages.find((message) => message.message_id === messageId) || null;
}

export function setProviderStatus(status) {
  if (STATUS_LABELS[status]) {
    state.provider.status = status;
  }
}

export function resetGroupView() {
  state.currentGroup = null;
  state.messages = [];
  state.artifacts = [];
  state.receipts = [];
  state.replyTo = null;
  state.targetRole = null;
  state.pending = null;
  state.sending = false;
}
