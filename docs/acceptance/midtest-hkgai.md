# Run the software Mid Test with HKGAI

For all three scenarios and staged deliverable generation, see the [course runner](midtest-course.md).

The authenticated group host can send a turn to `t2_hkgai-v3_fp8_1m_e7` at `https://api1.hkgai.net/v1/chat/completions`. It reads the four software role prompts from the operator's local course archive. Each turn sends only the target role prompt, the question, and authorized group context. Starting the server, creating a group, or reading history and receipts makes no model call. A new question or answer can incur usage. The default maximum is 4096 output tokens per turn. Set `--max-output-tokens` on the server to change it.

This guide uses the fixed course preset. To supply a key, base URL and model from a front end, see the [configurable provider API](midtest-provider-config.md).

## Credential configuration

| Setting | Value |
| --- | --- |
| Provider selected by the CLI | `hkgai` |
| Model | `t2_hkgai-v3_fp8_1m_e7` |
| HTTPS endpoint | `https://api1.hkgai.net/v1/chat/completions` |
| First credential source on any platform | `HKGAI_API_KEY` in the host process environment |
| Windows fallback for the signed-in user | Generic credential named `MACP/MidTest/HKGAI`, with the key in the password field |

Each operator supplies their own credential. The offline PR checks run with synthetic credentials and mock requests.

## Start the host

Use the checkout containing this feature and its Python 3.11 environment. In both PowerShell terminals, set the following values. On this D workstation, the virtual environment is in the primary checkout, two levels above the feature worktree.

```powershell
$env:PYTHONPATH = (Resolve-Path .\src).Path
$py = if (Test-Path ..\..\.venv-team\Scripts\python.exe) { (Resolve-Path ..\..\.venv-team\Scripts\python.exe).Path } else { (Get-Command python).Source }
$desktop = [Environment]::GetFolderPath('Desktop')
$state = Join-Path $env:LOCALAPPDATA 'MACP\midtest-hkgai'
```

In terminal 1:

```powershell
& $py -m macp.workspace.midtest serve --provider hkgai --port 8766 --state $state --course-archive (Join-Path $desktop 'Mid_Test.zip')
```

The server prints its loopback address. The initial `hkgai: not_verified` precedes the first provider response. On Windows, open Credential Manager, choose Windows Credentials, and add a generic credential. Enter `MACP/MidTest/HKGAI` as the address, `hkgai` as the user name, and your own API key as the password. The server reads it under your Windows account. On any platform, setting `HKGAI_API_KEY` in the host environment takes precedence. Use a private user directory for state. A live host reopens existing live state with its original member credentials.

## Create a group and submit a question

In terminal 2, create the group once. Use the saved group ID after a restart, and use the same state and port as the host.

```powershell
$client = @('--state', $state, '--url', 'http://127.0.0.1:8766')
$group = (& $py -m macp.workspace.midtest create-group @client --user owner --name Software --invite member --key software-group | ConvertFrom-Json).data
$gid = $group.group_id
```

Put the exact first question in a local UTF-8 file without a BOM, then submit it to the lead. The first command below makes a model call. Replace the example file path with your own. The last two commands read the locally stored evidence.

```powershell
$result = (& $py -m macp.workspace.midtest ask @client --user owner --group $gid --role lead --key software-q1 --text-file .\question-1.txt | ConvertFrom-Json).data
$result.reply.text
& $py -m macp.workspace.midtest receipts @client --user owner --group $gid
```

For a follow-up, use `answer --reply-to` with the stored reply's message ID. The provider receives the explicit reply target and original question even when optional older history must be dropped to fit the request. For question two use `ask` with a new key and the intended role. A confirmed connection failure is recorded as `connect_not_sent`: the same key replays that receipt, while a fresh key can submit a new turn after connectivity recovers. A write/read failure without response headers can leave the send unresolved; check receipts and do not automatically resubmit it. A turn with an unresolved send stays blocked.

## Live verification

On 2026-11-24 (Taipei) D submitted one synthetic readiness question through the authenticated host using the live gateway. The lead returned `READY`. The stored receipt showed HTTPS, HTTP 200, one attempt, finish reason `stop`, 104 input tokens and 17 output tokens. The output limit was 256. The official software role archive was parsed locally; the live probe used a synthetic role prompt and sent no exam questions. The two official tasks have not been evaluated with this entry point.

For repeatable regression tests without external calls:

```powershell
& $py scripts/verify_b_host_offline.py
& $py -m pytest -q tests/macp/integration/test_midtest_hkgai.py
```
