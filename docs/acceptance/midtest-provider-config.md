# Mid Test provider configuration API

Use this mode to configure a Chat Completions endpoint, model and Bearer credential from a front end. `openai-compatible` names the request format, not a provider. The course harness allows live requests only to the official HKGAI and DeepSeek gateways. This mode is independent of the fixed `--provider hkgai` preset and the offline modes. No front-end screen is included.

## Start the backend

Use the project's Python 3.11 environment and a private, separate state directory. As with the fixed preset, pass the local course ZIP containing the software role prompts.

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
$state = Join-Path $env:LOCALAPPDATA 'MACP\midtest-openai-compatible'
$course = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Mid_Test.zip'
python -m macp.workspace.midtest serve --provider openai-compatible --course-archive $course --state $state
```

The backend starts unconfigured on `http://127.0.0.1:8766`. Use `https://api1.hkgai.net/v1` for the HKGAI course gateway or `https://api.deepseek.com` (also accepts `/v1`) for DeepSeek. No CLI option can add another gateway.

## Read and update settings

Both operations use `/v1/midtest/provider-config` and require `Authorization: Bearer <owner member token>`. The owner member token authenticates the local host request; it is not the provider's API key. The host does not allow cross-origin browser requests. Use a same-origin integration; if the front end uses a local reverse proxy, it must enforce the browser origin and maintain the backend's loopback Host/Origin policy. Do not bundle the owner token into front-end code.

`GET` returns the current public settings. `POST` replaces the configuration atomically and requires `Content-Type: application/json` and `X-MACP-CSRF: workspace-v1`. Example POST body (use the operator's key input in place of the placeholder):

```json
{
  "base_url": "https://api1.hkgai.net/v1",
  "model": "t2_hkgai-v3_fp8_1m_e7",
  "api_key": "<operator-key>",
  "max_output_tokens": 4096
}
```

- `base_url` accepts one of the provider base URLs above or its full `/chat/completions` URL. The backend normalizes it to one completions suffix. Only the named HTTPS origins on port 443 and the documented API paths are allowed. User information, query strings, fragments, IP literals and local hostnames are not accepted. Redirects and environment proxies are disabled.
- `model` is the provider's request model ID. Providers must accept a non-streaming Chat Completions request with `model`, `messages` and `max_tokens`, and return a complete text choice.
- `api_key` is write-only and required at every update. The settings and key live only in the backend process; a restart requires configuration again. Do not retain the key in browser storage, URLs, source or logs.
- `max_output_tokens` is optional, 1 through 16384; omitting it uses the server default (4096 unless changed at startup).

Both operations return an API envelope with `data` containing `configured`, `base_url`, `model` and `max_output_tokens`, but never the key. Before configuration, `configured` is `false` and `base_url` and `model` are `null`. A successful update validates the settings locally; it neither checks the key against the provider nor spends tokens. Invalid input returns `400 invalid_request`, and a well-formed URL on an unapproved origin returns `403 provider_origin_denied`. A member who is not the owner receives `403 scope_denied`. In other provider modes the owner receives `409 provider_configuration_disabled`.

## Trips to the provider

New `questions` and `answers` require configuration and otherwise return `503 provider_not_configured`, without consuming that turn's idempotency key. Group creation, history and completed same-key replays do not send a request. A fresh turn uses the current configuration and records `provider: openai-compatible` and the model ID in its receipt. In this mode the legacy `hkgai` status is `null`; use the receipt's `http_status` and `outcome` to tell what happened.

The selected gateway receives the current turn and bounded, authorized group context. If switching to another provider, use a separate state directory when existing group history should not be sent to the new destination. Transport or provider diagnostics never return raw response error payloads.

To smoke-test a configuration, create a fresh group and submit one synthetic question to `lead`, using the same state, URL and owner credential as in the [course preset guide](midtest-hkgai.md#create-a-group-and-submit-a-question). Inspect the recorded receipt for one request, an HTTP status and the requested model ID. Do not use exam questions or private context for a health check. A successful smoke test verifies the current configuration, not latency or provider reliability.
