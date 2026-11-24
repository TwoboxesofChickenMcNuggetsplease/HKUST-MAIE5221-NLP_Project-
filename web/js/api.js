import { ROLE_ORDER, createIdempotencyKey } from "./state.js";

/**
 * Same-origin adapter for the real Mid Test host (develop @ 807a8cd).
 *
 * Provider configuration: /v1/midtest/provider-config
 * Groups: create /v1/midtest/groups, read /v1/midtest/group?group_id=...
 * Turns:  POST /v1/midtest/questions or /v1/midtest/answers
 * Reads:  /v1/midtest/history, /v1/midtest/receipts, /v1/midtest/artifact
 *
 * There is no group-list endpoint in the host. The UI remembers group IDs
 * locally (IDs and names only, never conversation content or credentials) and
 * always reads the actual group, history, artifacts and receipts from the
 * backend.
 */
export const ENDPOINTS = Object.freeze({
  health: "/__ui/health",
  providerConfig: "/v1/midtest/provider-config",
  groups: "/v1/midtest/groups",
  group: (groupId) =>
    `/v1/midtest/group?group_id=${encodeURIComponent(groupId)}`,
  history: (groupId, after = 0, limit = 32) =>
    `/v1/midtest/history?group_id=${encodeURIComponent(
      groupId,
    )}&after=${encodeURIComponent(String(after))}&limit=${encodeURIComponent(
      String(limit),
    )}`,
  receipts: (groupId, after = 0, limit = 32) =>
    `/v1/midtest/receipts?group_id=${encodeURIComponent(
      groupId,
    )}&after=${encodeURIComponent(String(after))}&limit=${encodeURIComponent(
      String(limit),
    )}`,
  artifact: (groupId, artifactId) =>
    `/v1/midtest/artifact?group_id=${encodeURIComponent(
      groupId,
    )}&artifact_id=${encodeURIComponent(artifactId)}`,
  questions: "/v1/midtest/questions",
  answers: "/v1/midtest/answers",
});

const KNOWN_GROUPS_KEY = "macp.midtest.known-groups.v1";
const PAGE_LIMIT = 32;
const MAX_PAGES = 10;

export class ApiError extends Error {
  constructor(status, code, message, options = {}) {
    super(message || code || "Request failed");
    this.name = "ApiError";
    this.status = status;
    this.code = code || `http_${status}`;
    this.payload = options.payload ?? null;
  }
}

function extractCode(payload) {
  const error = payload && payload.error;
  if (typeof error === "string") {
    return error;
  }
  if (error && typeof error.code === "string") {
    return error.code;
  }
  if (payload && typeof payload.code === "string") {
    return payload.code;
  }
  return null;
}

function extractMessage(payload) {
  const error = payload && payload.error;
  if (error && typeof error.message === "string") {
    return error.message;
  }
  if (payload && typeof payload.message === "string") {
    return payload.message;
  }
  return "";
}

async function request(path, options = {}) {
  const method = options.method || "GET";
  const headers = {
    Accept: "application/json",
    ...(options.headers || {}),
  };
  const init = {
    method,
    headers,
    credentials: "same-origin",
    cache: "no-store",
  };
  if (options.body !== undefined && options.body !== null) {
    headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.body);
  }
  if (options.signal) {
    init.signal = options.signal;
  }

  let response;
  try {
    response = await fetch(path, init);
  } catch (error) {
    const aborted = error && error.name === "AbortError";
    throw new ApiError(
      0,
      aborted ? "request_aborted" : "network_error",
      aborted ? "Request was aborted" : "Could not reach the same-origin backend",
      { payload: null },
    );
  }

  const text = await response.text();
  let payload = null;
  if (text) {
    try {
      payload = JSON.parse(text);
    } catch {
      payload = null;
    }
  }

  if (!response.ok) {
    throw new ApiError(
      response.status,
      extractCode(payload) || `http_${response.status}`,
      extractMessage(payload),
      { payload },
    );
  }
  return payload;
}

export function unwrap(payload) {
  if (payload && typeof payload === "object" && "data" in payload) {
    return payload.data;
  }
  return payload;
}

function pick(object, keys) {
  if (!object || typeof object !== "object") {
    return undefined;
  }
  for (const key of keys) {
    if (object[key] !== undefined && object[key] !== null) {
      return object[key];
    }
  }
  return undefined;
}

function asArray(value) {
  return Array.isArray(value) ? value : [];
}

function asInt(value) {
  return Number.isInteger(value) && value >= 0 ? value : null;
}

function asString(value) {
  return typeof value === "string" && value.trim() ? value : null;
}

export function normalizeRole(value) {
  const raw = typeof value === "string" ? value.trim().toLowerCase() : "";
  if (ROLE_ORDER.includes(raw)) {
    return raw;
  }
  if (raw === "user" || raw === "human" || raw === "requester" || raw === "instructor") {
    return "user";
  }
  return "system";
}

function normalizeIdRef(value) {
  if (typeof value === "string" && value.trim()) {
    return value;
  }
  if (value && typeof value === "object") {
    const id = pick(value, ["message_id", "id"]);
    return typeof id === "string" && id.trim() ? id : null;
  }
  return null;
}

/* ------------------------------------------------------------------ */
/* Local group index: IDs/names only, never messages or credentials.  */
/* ------------------------------------------------------------------ */

export function readKnownGroups() {
  try {
    const raw = window.localStorage.getItem(KNOWN_GROUPS_KEY);
    if (!raw) {
      return [];
    }
    const parsed = JSON.parse(raw);
    const groups = Array.isArray(parsed) ? parsed : parsed?.groups;
    if (!Array.isArray(groups)) {
      return [];
    }
    return groups
      .filter(
        (item) =>
          item &&
          typeof item.group_id === "string" &&
          item.group_id.trim() &&
          typeof item.name === "string",
      )
      .map((item) => ({
        group_id: item.group_id,
        name: item.name,
        last_opened_at:
          typeof item.last_opened_at === "string" ? item.last_opened_at : null,
      }));
  } catch {
    return [];
  }
}

function writeKnownGroups(groups) {
  try {
    window.localStorage.setItem(
      KNOWN_GROUPS_KEY,
      JSON.stringify(
        groups.slice(0, 30).map((group) => ({
          group_id: group.group_id,
          name: group.name,
          last_opened_at: group.last_opened_at || null,
        })),
      ),
    );
  } catch {
    // Storage is a convenience index only. The group still works by ID.
  }
}

export function rememberGroup(group) {
  if (!group?.group_id) {
    return;
  }
  const existing = readKnownGroups().filter(
    (item) => item.group_id !== group.group_id,
  );
  existing.unshift({
    group_id: group.group_id,
    name: group.name || "Untitled group",
    last_opened_at: new Date().toISOString(),
  });
  writeKnownGroups(existing);
}

export function forgetGroup(groupId) {
  writeKnownGroups(
    readKnownGroups().filter((item) => item.group_id !== groupId),
  );
}

export async function listGroups() {
  return readKnownGroups();
}

/* ------------------------------------------------------------------ */
/* Normalizers                                                         */
/* ------------------------------------------------------------------ */

export function normalizeReceipt(raw, meta = {}) {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const usage = raw.usage && typeof raw.usage === "object" ? raw.usage : {};
  return {
    request_id: asString(pick(raw, ["request_id", "receipt_id", "id"])) || "",
    target_role: ROLE_ORDER.includes(pick(raw, ["target_role", "role"]))
      ? pick(raw, ["target_role", "role"])
      : null,
    model: asString(pick(raw, ["model", "requested_model", "actual_model"])),
    provider: asString(raw.provider),
    outcome: asString(pick(raw, ["outcome", "result"])) || null,
    http_status: asInt(pick(raw, ["http_status", "status_code"])),
    request_sent:
      raw.request_sent === true
        ? true
        : raw.request_sent === false
          ? false
          : null,
    request_attempts: asInt(raw.request_attempts),
    finish_reason: asString(raw.finish_reason),
    max_output_tokens: asInt(raw.max_output_tokens),
    usage: {
      prompt_tokens: asInt(pick(usage, ["prompt_tokens"]) ?? pick(raw, ["prompt_tokens"])),
      completion_tokens: asInt(
        pick(usage, ["completion_tokens"]) ?? pick(raw, ["completion_tokens"]),
      ),
      total_tokens: asInt(pick(usage, ["total_tokens"]) ?? pick(raw, ["total_tokens"])),
    },
    elapsed_ms: Number.isFinite(raw.elapsed_ms) ? raw.elapsed_ms : null,
    error_type:
      typeof raw.error_type === "string" && raw.error_type ? raw.error_type : null,
    created_at: asString(pick(raw, ["created_at", "timestamp"])),
    input_message_id: asString(meta.input_message_id),
    sequence: asInt(meta.sequence),
    observation: asString(meta.observation),
    raw,
  };
}

export function normalizeArtifact(raw, index = 0) {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const text = asString(pick(raw, ["text", "content", "text_content"]));
  return {
    artifact_id:
      asString(pick(raw, ["artifact_id", "id"])) || `artifact_remote_${index + 1}`,
    name:
      asString(pick(raw, ["name", "title", "path", "filename"])) ||
      `Artifact ${index + 1}`,
    kind:
      asString(pick(raw, ["kind", "type", "media_type", "content_type"])) || "Text",
    size_bytes: asInt(pick(raw, ["size_bytes", "size"])),
    sha256: asString(pick(raw, ["sha256", "content_hash", "digest"])),
    producer_role: ROLE_ORDER.includes(pick(raw, ["producer_role", "role"]))
      ? pick(raw, ["producer_role", "role"])
      : null,
    message_id: asString(pick(raw, ["message_id"])),
    created_at: asString(pick(raw, ["created_at", "timestamp"])),
    content_preview: text && text.length <= 200_000 ? text : null,
    raw,
  };
}

export function normalizeMessage(raw, index = 0) {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const kind = asString(raw.kind) || "role_reply";
  const human = kind === "question" || kind === "answer";
  const targetRole = ROLE_ORDER.includes(raw.role)
    ? raw.role
    : ROLE_ORDER.includes(raw.target_role)
      ? raw.target_role
      : null;
  const text = pick(raw, ["text", "content", "body"]);
  if (typeof text !== "string" || !text.trim()) {
    return null;
  }
  const artifacts = asArray(raw.artifacts)
    .map((item, artifactIndex) => normalizeArtifact(item, artifactIndex))
    .filter(Boolean);
  const receiptRaw = pick(raw, ["receipt", "model_receipt"]);
  return {
    message_id:
      asString(pick(raw, ["message_id", "id", "turn_id"])) || `remote_${index + 1}`,
    role: human ? "user" : targetRole || "system",
    target_role: targetRole,
    kind,
    author_name: asString(pick(raw, ["author_name", "display_name", "name"])),
    content: text,
    created_at: asString(pick(raw, ["created_at", "timestamp", "time"])),
    sequence: asInt(raw.sequence),
    question_number: asInt(raw.question_number),
    reply_to: normalizeIdRef(pick(raw, ["reply_to", "replyTo", "in_reply_to"])),
    artifacts,
    receipt: receiptRaw ? normalizeReceipt(receiptRaw) : null,
    provider: asString(raw.provider),
    hkgai: asString(raw.hkgai),
    localStatus: null,
    raw,
  };
}

export function normalizeGroup(raw, fallbackId = null) {
  if (!raw || typeof raw !== "object") {
    return {
      group_id: fallbackId,
      name: "Untitled group",
      roles: {},
      created_at: null,
    };
  }
  return {
    group_id:
      asString(pick(raw, ["group_id", "id", "thread_id"])) || fallbackId || "",
    name: asString(pick(raw, ["name", "title"])) || "Untitled group",
    roles: raw.roles && typeof raw.roles === "object" ? raw.roles : {},
    created_at: asString(pick(raw, ["created_at", "timestamp"])),
    raw,
  };
}

function attachReceiptsToMessages(messages, receipts) {
  const byInput = new Map(
    receipts
      .filter((receipt) => receipt.input_message_id)
      .map((receipt) => [receipt.input_message_id, receipt]),
  );
  for (const message of messages) {
    if (message.kind === "role_reply" && message.reply_to) {
      const receipt = byInput.get(message.reply_to);
      if (receipt) {
        message.receipt = receipt;
      }
    }
    if (!message.receipt && byInput.has(message.message_id)) {
      message.receipt = byInput.get(message.message_id);
    }
  }
}

function mergeArtifacts(messages, extra = []) {
  const seen = new Set();
  const result = [];
  for (const message of messages) {
    for (const artifact of message.artifacts || []) {
      if (seen.has(artifact.artifact_id)) {
        continue;
      }
      seen.add(artifact.artifact_id);
      result.push({ ...artifact, message_id: message.message_id });
    }
  }
  for (const artifact of extra) {
    if (!artifact || seen.has(artifact.artifact_id)) {
      continue;
    }
    seen.add(artifact.artifact_id);
    result.push(artifact);
  }
  return result;
}

/* ------------------------------------------------------------------ */
/* Reads                                                               */
/* ------------------------------------------------------------------ */

async function readPages(reader, limit = PAGE_LIMIT, maxPages = MAX_PAGES) {
  const all = [];
  let after = 0;
  for (let page = 0; page < maxPages; page += 1) {
    const batch = await reader(after, limit);
    all.push(...batch);
    if (batch.length < limit) {
      break;
    }
    const last = batch[batch.length - 1];
    const next = Number.isInteger(last?.sequence) ? last.sequence : null;
    if (next === null || next <= after) {
      break;
    }
    after = next;
  }
  return all;
}

async function readHistory(groupId) {
  const items = await readPages(async (after, limit) => {
    const payload = await request(ENDPOINTS.history(groupId, after, limit));
    const data = unwrap(payload) || {};
    return asArray(data.messages)
      .map((item, index) => normalizeMessage(item, index))
      .filter(Boolean);
  });
  return items;
}

async function readReceipts(groupId) {
  const items = await readPages(async (after, limit) => {
    const payload = await request(ENDPOINTS.receipts(groupId, after, limit));
    const data = unwrap(payload) || {};
    return asArray(data.receipts)
      .map((item) =>
        normalizeReceipt(item.receipt, {
          input_message_id: item.input_message_id,
          sequence: item.sequence,
          observation: item.observation,
        }),
      )
      .filter(Boolean);
  });
  return items;
}

export async function getHealth() {
  const payload = await request(ENDPOINTS.health);
  return payload && typeof payload === "object" ? payload : {};
}

export async function loadProviderConfig() {
  const payload = await request(ENDPOINTS.providerConfig);
  const data = unwrap(payload) || {};
  return {
    configured: Boolean(data.configured),
    base_url: asString(data.base_url),
    model: asString(data.model),
    max_output_tokens: Number.isInteger(data.max_output_tokens)
      ? data.max_output_tokens
      : null,
  };
}

export async function saveProviderConfig({ base_url, model, api_key, max_output_tokens }) {
  const body = { base_url, model, api_key };
  if (max_output_tokens !== null && max_output_tokens !== undefined) {
    body.max_output_tokens = max_output_tokens;
  }
  const payload = await request(ENDPOINTS.providerConfig, {
    method: "POST",
    body,
    headers: { "X-MACP-CSRF": "workspace-v1" },
  });
  const data = unwrap(payload) || {};
  return {
    configured: Boolean(data.configured),
    base_url: asString(data.base_url),
    model: asString(data.model),
    max_output_tokens: Number.isInteger(data.max_output_tokens)
      ? data.max_output_tokens
      : null,
  };
}

export async function getGroup(groupId) {
  const [metaPayload, messages, receipts] = await Promise.all([
    request(ENDPOINTS.group(groupId)),
    readHistory(groupId),
    readReceipts(groupId),
  ]);
  const group = normalizeGroup(unwrap(metaPayload), groupId);
  attachReceiptsToMessages(messages, receipts);
  const artifacts = mergeArtifacts(messages);
  rememberGroup(group);
  return { group, messages, artifacts, receipts };
}

export async function createGroup(name, idempotencyKey = createIdempotencyKey()) {
  const payload = await request(ENDPOINTS.groups, {
    method: "POST",
    body: {
      name: name.trim(),
      members: [],
      idempotency_key: idempotencyKey,
    },
    headers: { "X-MACP-CSRF": "workspace-v1" },
  });
  const group = normalizeGroup(unwrap(payload));
  rememberGroup(group);
  return group;
}

export async function getArtifact(groupId, artifactId) {
  const payload = await request(ENDPOINTS.artifact(groupId, artifactId));
  return normalizeArtifact(unwrap(payload), 0);
}

function normalizeTurn(payload) {
  const data = unwrap(payload) || {};
  const inputRaw = pick(data, ["input", "question", "message"]);
  const replyRaw = pick(data, ["reply", "answer", "agent_message"]);
  const input = inputRaw && typeof inputRaw === "object"
    ? normalizeMessage(inputRaw, 0)
    : null;
  const reply = replyRaw && typeof replyRaw === "object"
    ? normalizeMessage(replyRaw, 1)
    : null;
  const receipt = data.receipt ? normalizeReceipt(data.receipt) : reply?.receipt || null;
  const artifacts = asArray(data.artifacts)
    .map((item, index) => normalizeArtifact(item, index))
    .filter(Boolean);
  // The host publishes a turn's artifacts on the input message (for example
  // the question brief), not on the role reply. Attach them where they belong.
  const artifactOwner = input || reply;
  if (artifactOwner && artifacts.length) {
    artifactOwner.artifacts = artifacts;
    for (const artifact of artifacts) {
      artifact.message_id = artifact.message_id || artifactOwner.message_id;
    }
  }
  return { input, reply, receipt, artifacts, raw: data };
}

async function ask(path, body, timeoutMs) {
  const controller = new AbortController();
  let timedOut = false;
  const timer = window.setTimeout(() => {
    timedOut = true;
    controller.abort();
  }, timeoutMs);
  try {
    const payload = await request(path, {
      method: "POST",
      body,
      signal: controller.signal,
      headers: { "X-MACP-CSRF": "workspace-v1" },
    });
    return normalizeTurn(payload);
  } catch (error) {
    if (error instanceof ApiError && error.status === 0 && timedOut) {
      throw new ApiError(0, "request_timeout", "Timed out waiting for the model reply", {
        payload: null,
      });
    }
    throw error;
  } finally {
    window.clearTimeout(timer);
  }
}

export async function askQuestion(
  groupId,
  { role, text, idempotencyKey },
  options = {},
) {
  return ask(
    ENDPOINTS.questions,
    {
      group_id: groupId,
      role,
      text,
      idempotency_key: idempotencyKey,
    },
    Number.isFinite(options.timeoutMs) ? options.timeoutMs : 180_000,
  );
}

export async function askAnswer(
  groupId,
  { replyTo, text, idempotencyKey },
  options = {},
) {
  return ask(
    ENDPOINTS.answers,
    {
      group_id: groupId,
      reply_to: replyTo,
      text,
      idempotency_key: idempotencyKey,
    },
    Number.isFinite(options.timeoutMs) ? options.timeoutMs : 180_000,
  );
}
