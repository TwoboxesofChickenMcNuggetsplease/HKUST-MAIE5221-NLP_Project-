import {
  ApiError,
  loadProviderConfig as fetchProviderConfig,
  saveProviderConfig,
} from "./api.js";
import {
  PRESET,
  STATUS_DETAILS,
  STATUS_LABELS,
  addNotice,
  state,
} from "./state.js";
import { escapeHtml, renderAll } from "./render.js";
import { activateOverlay, deactivateOverlay } from "./overlays.js";

const $ = (id) => document.getElementById(id);

let saving = false;
let lastFocused = null;
let formError = "";

function drawer() {
  return $("settings-drawer");
}

function modeValue() {
  const checked = document.querySelector('input[name="config-mode"]:checked');
  return checked ? checked.value : "preset";
}

function setMode(mode, { fill = false } = {}) {
  const radios = document.querySelectorAll('input[name="config-mode"]');
  radios.forEach((radio) => {
    radio.checked = radio.value === mode;
  });
  const baseInput = $("setting-base-url");
  const modelInput = $("setting-model");
  const maxField = $("max-tokens-field");
  const baseNote = $("base-url-note");
  const preset = mode === "preset";

  if (preset && fill) {
    baseInput.value = PRESET.base_url;
    modelInput.value = PRESET.model;
    const maxInput = $("setting-max-tokens");
    if (maxInput) {
      maxInput.value = "";
    }
  }
  if (baseInput) {
    baseInput.readOnly = preset;
  }
  if (modelInput) {
    modelInput.readOnly = preset;
  }
  if (maxField) {
    maxField.hidden = preset;
  }
  if (baseNote) {
    baseNote.textContent = preset
      ? "The backend allows the course preset by default. Selecting it fills in the form without changing the backend mode."
      : "Use an HTTPS gateway approved by the backend. IP addresses, query strings, and redirects are not supported.";
  }
  updateGatewayWarning();
}

function providerStatusForUi() {
  if (state.loading.provider) {
    return "loading";
  }
  return state.provider.status || "unconfigured";
}

function renderStatus() {
  const box = $("settings-status");
  if (!box) {
    return;
  }
  const status = providerStatusForUi();
  const label = STATUS_LABELS[status] || "Status unknown";
  let detail = STATUS_DETAILS[status] || "";

  if (state.provider.available === false) {
    if (state.provider.status === "disabled") {
      detail =
        "This backend mode does not allow model settings to be changed from the workbench. This only affects settings and does not trigger a model call.";
    } else if (state.provider.status === "error") {
      detail =
        "The backend does not expose /v1/midtest/provider-config, or the proxy is connected to the wrong backend.";
    }
  }
  if (state.provider.restarted) {
    detail =
      "The backend restarted and cleared the settings. Enter the API key and save again. Only a model call can verify the key.";
  }

  const extra =
    state.provider.available === false && !state.provider.fixedMode
      ? '<span class="status-badge" data-state="error">Endpoint unavailable</span>'
      : "";
  if (state.provider.fixedMode && status !== "disabled") {
    detail += " The backend uses a fixed provider. Model settings cannot be read or changed here.";
  }
  const retry =
    state.provider.available === false
      ? '<button class="mini-btn" type="button" data-action="refresh-provider">Reload settings</button>'
      : "";

  box.innerHTML = `<div class="settings-status__head">
      <span class="status-badge" data-state="${escapeHtml(status)}">${escapeHtml(
        label,
      )}</span>
      ${extra}
      <span class="pixel" aria-hidden="true">PROVIDER</span>
    </div>
    <div class="settings-status__body">${escapeHtml(detail)}</div>
    ${retry ? `<div class="settings-status__actions">${retry}</div>` : ""}`;
}

function renderCurrent() {
  const box = $("settings-current");
  if (!box) {
    return;
  }
  const status = providerStatusForUi();
  const configured = state.provider.configured;
  const max = Number.isInteger(state.provider.max_output_tokens)
    ? `${state.provider.max_output_tokens} tokens`
    : "Server default";
  const fixed = state.provider.fixedMode;
  const unread = status === "error";
  const base = configured
    ? escapeHtml(state.provider.base_url || "Unknown")
    : fixed
      ? "Managed by the backend in fixed mode"
      : unread
        ? "Not loaded"
        : "Not configured";
  const model = configured
    ? escapeHtml(state.provider.model || "Unknown")
    : fixed
      ? "Managed by the backend in fixed mode"
      : unread
        ? "Not loaded"
        : "Not configured";
  const cap = configured
    ? escapeHtml(max)
    : fixed
      ? "Managed by the backend"
      : unread
        ? "Not loaded"
        : "Not configured";
  box.innerHTML = `<dl class="kv">
    <dt>Status</dt>
    <dd><span class="status-badge" data-state="${escapeHtml(status)}">${escapeHtml(
      STATUS_LABELS[status] || "Status unknown",
    )}</span></dd>
    <dt>API URL</dt>
    <dd>${base}</dd>
    <dt>Model</dt>
    <dd>${model}</dd>
    <dt>Output limit</dt>
    <dd>${cap}</dd>
    <dt>Verification</dt>
    <dd>${configured ? "API key not verified" : "—"}</dd>
  </dl>`;
}

function renderFormError() {
  const box = $("settings-form-error");
  if (!box) {
    return;
  }
  box.hidden = !formError;
  box.textContent = formError;
}

function syncFormAvailability() {
  const status = providerStatusForUi();
  const blocked =
    state.provider.fixedMode ||
    (state.provider.available === false && status === "error");
  const form = $("settings-form");
  if (!form) {
    return;
  }
  form.querySelectorAll("input, select").forEach((element) => {
    element.disabled = blocked;
  });
  const save = $("save-settings");
  if (save) {
    save.disabled = blocked || saving;
    save.title = blocked ? "Model settings cannot be saved in the current backend mode or connection state" : "";
  }
  form.classList.toggle("is-readonly", blocked);
}

export function renderSettings() {
  renderStatus();
  renderCurrent();
  renderFormError();
  syncFormAvailability();
}

export function populateSettingsForm() {
  if (!state.provider.base_url) {
    setMode("preset", { fill: true });
  } else {
    const mode =
      state.provider.base_url === PRESET.base_url ? "preset" : "custom";
    setMode(mode, { fill: false });
    $("setting-base-url").value = state.provider.base_url;
    $("setting-model").value = state.provider.model || "";
  }

  const maxInput = $("setting-max-tokens");
  if (maxInput) {
    maxInput.value = Number.isInteger(state.provider.max_output_tokens)
      ? String(state.provider.max_output_tokens)
      : "";
  }
  const keyInput = $("setting-api-key");
  if (keyInput) {
    keyInput.value = "";
    keyInput.type = "password";
  }
  const keyToggle = $("toggle-key-btn");
  if (keyToggle) {
    keyToggle.textContent = "Show";
  }
  const keyNote = $("key-note");
  if (keyNote) {
    keyNote.textContent = state.provider.configured
      ? "The saved key is never filled in again. Enter it again to update settings. The key is not stored in the browser, URLs, or logs."
      : "The key is sent only to the same-origin backend and is not stored in the browser, URLs, or logs. The field clears after saving.";
  }
  formError = "";
  renderFormError();
  updateGatewayWarning();
}

export function updateGatewayWarning() {
  const warning = $("gateway-warning");
  const baseInput = $("setting-base-url");
  if (!warning || !baseInput) {
    return;
  }
  const draft = baseInput.value.trim().replace(/\/+$/, "");
  const current = (state.provider.base_url || "").replace(/\/+$/, "");
  const switching = Boolean(draft) && draft !== current;
  // Changing a live gateway always warns. With no live gateway (for example
  // after a backend restart) only warn when the group already holds history
  // that the next call would send to the newly saved destination.
  const changed = switching && (Boolean(current) || state.messages.length > 0);
  warning.hidden = !changed;
  warning.textContent = current
    ? "Switching gateways may send some group history to the new gateway on the next call. Make sure its operator is allowed to receive that history."
    : "This group has history but no model is configured. After you save, the next call may send some of that history to the new gateway. Make sure its operator is allowed to receive that history.";
}

export async function loadProviderConfig({ quiet = false } = {}) {
  state.loading.provider = true;
  renderSettings();
  try {
    const config = await fetchProviderConfig();
    const wasConfigured = state.provider.configured;
    state.provider.available = true;
    state.provider.fixedMode = false;
    state.provider.configured = config.configured;
    state.provider.base_url = config.base_url;
    state.provider.model = config.model;
    state.provider.max_output_tokens = config.max_output_tokens;

    if (!config.configured) {
      if (wasConfigured) {
        state.provider.restarted = true;
      }
      state.provider.status = "unconfigured";
    } else if (["success", "failed", "unknown"].includes(state.provider.status)) {
      // Keep the observed call status; loading the form does not validate again.
    } else {
      state.provider.status = "saved";
    }

    state.connection.backend = "ok";
    state.connection.auth = "ok";
    if (!quiet) {
      renderAll();
    }
    renderSettings();
    return { ok: true, config };
  } catch (error) {
    handleProviderLoadError(error);
    if (!quiet) {
      renderAll();
    }
    renderSettings();
    return { ok: false, error };
  } finally {
    state.loading.provider = false;
    renderSettings();
    renderAll();
  }
}

function handleProviderLoadError(error) {
  const status = error instanceof ApiError ? error.status : 0;
  state.provider.available = false;

  if (status === 404) {
    state.provider.status = "error";
    state.provider.configured = false;
    state.connection.backend = "ok";
    addNotice(
      "warning",
      "Model settings endpoint unavailable",
      "The backend does not expose /v1/midtest/provider-config. You can still open settings, but you cannot save changes.",
    );
    return;
  }
  if (status === 401) {
    state.provider.status = "error";
    state.connection.auth = "denied";
    state.connection.backend = "ok";
    return;
  }
  if (status === 403 && error.code === "scope_denied") {
    state.provider.status = "error";
    state.connection.auth = "denied";
    addNotice(
      "danger",
      "Owner access required",
      "Only the owner can read or change model settings. Ask an administrator to start the local proxy with the owner token.",
    );
    return;
  }
  if (error.code === "provider_configuration_disabled") {
    state.provider.status = "disabled";
    state.provider.available = false;
    state.provider.fixedMode = true;
    state.connection.backend = "ok";
    return;
  }
  if (status === 0 || status === 502) {
    state.provider.status = "error";
    state.connection.backend = "offline";
    return;
  }
  state.provider.status = "error";
}

export function openSettings() {
  const node = drawer();
  if (!node) {
    return;
  }
  lastFocused = document.activeElement;
  populateSettingsForm();
  renderSettings();
  node.hidden = false;
  activateOverlay("settings");
  const first =
    node.querySelector("#setting-api-key") ||
    node.querySelector(
      'input[name="config-mode"]:checked, button, input, select, textarea',
    );
  if (first instanceof HTMLElement && !first.disabled) {
    window.setTimeout(() => first.focus(), 0);
  }
}

export function closeSettings() {
  const node = drawer();
  if (!node) {
    return;
  }
  const keyInput = $("setting-api-key");
  if (keyInput) {
    keyInput.value = "";
    keyInput.type = "password";
  }
  const toggle = $("toggle-key-btn");
  if (toggle) {
    toggle.textContent = "Show";
  }
  node.hidden = true;
  deactivateOverlay("settings");
  if (lastFocused instanceof HTMLElement) {
    lastFocused.focus();
  }
  lastFocused = null;
}

function setFormError(message) {
  formError = message;
  renderFormError();
}

function collectForm() {
  const mode = modeValue();
  const preset = mode === "preset";
  const baseUrl = (preset ? PRESET.base_url : $("setting-base-url").value).trim();
  const model = (preset ? PRESET.model : $("setting-model").value).trim();
  const apiKey = $("setting-api-key").value;
  const maxRaw = $("setting-max-tokens").value.trim();

  if (!apiKey) {
    return {
      ok: false,
      field: "setting-api-key",
      message: "Enter an API key each time you save. A saved key is never filled in again.",
    };
  }
  if (!baseUrl) {
    return { ok: false, field: "setting-base-url", message: "Enter the API URL." };
  }
  let url;
  try {
    url = new URL(baseUrl);
  } catch {
    return {
      ok: false,
      field: "setting-base-url",
      message: "Enter a valid API URL.",
    };
  }
  if (url.protocol !== "https:") {
    return {
      ok: false,
      field: "setting-base-url",
      message: "The gateway must use HTTPS. The backend does not accept plain HTTP.",
    };
  }
  if (url.username || url.password) {
    return {
      ok: false,
      field: "setting-base-url",
      message: "The API URL must not contain a username or password.",
    };
  }
  if (url.search || url.hash) {
    return {
      ok: false,
      field: "setting-base-url",
      message: "The API URL must not contain a query string or fragment.",
    };
  }
  if (!model) {
    return { ok: false, field: "setting-model", message: "Enter the model name." };
  }

  let maxOutputTokens = null;
  if (!preset && maxRaw) {
    const value = Number(maxRaw);
    if (!Number.isInteger(value) || value < 1 || value > 16384) {
      return {
        ok: false,
        field: "setting-max-tokens",
        message: "max_output_tokens must be an integer from 1 to 16384. Leave it blank to use the server default.",
      };
    }
    maxOutputTokens = value;
  }

  return {
    ok: true,
    body: {
      base_url: baseUrl,
      model,
      api_key: apiKey,
      max_output_tokens: maxOutputTokens,
    },
  };
}

function configErrorMessage(error) {
  if (!(error instanceof ApiError)) {
    return "Could not save settings: the local proxy is unreachable.";
  }
  const map = {
    invalid_request: "One or more fields are invalid. Check the HTTPS URL, model name, and output limit.",
    provider_origin_denied:
      "The backend has not approved this HTTPS gateway. Ask an administrator to add it with --allow-provider-origin and try again.",
    scope_denied: "Owner access is required to read or change model settings.",
    provider_configuration_disabled:
      "This backend mode does not allow model settings to be changed from the workbench.",
    authentication_required: "The local proxy is missing a valid owner token.",
    provider_not_configured: "No model is configured.",
  };
  if (map[error.code]) {
    return map[error.code];
  }
  if (error.status === 0 || error.status === 502) {
    return "Could not reach the local proxy or backend. Settings were not saved.";
  }
  if (error.status === 401) {
    return "The local proxy is missing a valid owner token. Settings were not saved.";
  }
  return `Could not save settings (${error.code}). Check the fields and try again.`;
}

async function handleSubmit(event) {
  event.preventDefault();
  if (saving) {
    return;
  }
  setFormError("");
  const collected = collectForm();
  if (!collected.ok) {
    setFormError(collected.message);
    const field = $(collected.field);
    if (field instanceof HTMLElement) {
      field.focus();
    }
    return;
  }

  saving = true;
  const button = $("save-settings");
  if (button) {
    button.disabled = true;
    button.textContent = "Saving…";
  }
  try {
    const saved = await saveProviderConfig(collected.body);
    state.provider.available = true;
    state.provider.fixedMode = false;
    state.provider.configured = saved.configured;
    state.provider.base_url = saved.base_url;
    state.provider.model = saved.model;
    state.provider.max_output_tokens = saved.max_output_tokens;
    state.provider.status = "saved";
    state.provider.savedThisSession = true;
    state.provider.restarted = false;
    state.connection.backend = "ok";
    state.connection.auth = "ok";

    const keyInput = $("setting-api-key");
    if (keyInput) {
      keyInput.value = "";
      keyInput.type = "password";
    }
    const toggle = $("toggle-key-btn");
    if (toggle) {
      toggle.textContent = "Show";
    }
    addNotice(
      "success",
      "Saved, not verified",
      "The local backend saved the settings without verifying the API key or calling the model. They will be used for the next question.",
      [],
      { autoHideMs: 5000 },
    );
    renderAll();
    renderSettings();
    populateSettingsForm();
  } catch (error) {
    setFormError(configErrorMessage(error));
  } finally {
    saving = false;
    if (button) {
      button.textContent = "Save settings";
    }
    renderSettings();
  }
}

function trapFocus(event) {
  if (event.key !== "Tab") {
    return;
  }
  const node = drawer();
  if (!node || node.hidden) {
    return;
  }
  const focusable = [
    ...node.querySelectorAll(
      'button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled), a[href]',
    ),
  ].filter((element) => element.offsetParent !== null);
  if (!focusable.length) {
    return;
  }
  const first = focusable[0];
  const last = focusable[focusable.length - 1];
  if (event.shiftKey && document.activeElement === first) {
    event.preventDefault();
    last.focus();
  } else if (!event.shiftKey && document.activeElement === last) {
    event.preventDefault();
    first.focus();
  }
}

export function initSettings() {
  const form = $("settings-form");
  if (form) {
    form.addEventListener("submit", handleSubmit);
  }
  document
    .querySelectorAll('input[name="config-mode"]')
    .forEach((radio) => {
      radio.addEventListener("change", () => {
        setMode(radio.value, { fill: radio.value === "preset" });
      });
    });
  const baseInput = $("setting-base-url");
  if (baseInput) {
    baseInput.addEventListener("input", updateGatewayWarning);
  }
  const keyToggle = $("toggle-key-btn");
  if (keyToggle) {
    keyToggle.addEventListener("click", () => {
      const input = $("setting-api-key");
      if (!input) {
        return;
      }
      const show = input.type === "password";
      input.type = show ? "text" : "password";
      keyToggle.textContent = show ? "Hide" : "Show";
    });
  }
  const node = drawer();
  if (node) {
    node.addEventListener("keydown", (event) => {
      if (event.key === "Escape") {
        event.preventDefault();
        closeSettings();
      } else {
        trapFocus(event);
      }
    });
  }
  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape") {
      const settings = drawer();
      if (settings && !settings.hidden) {
        event.preventDefault();
        closeSettings();
      }
    }
  });
  renderSettings();
}
