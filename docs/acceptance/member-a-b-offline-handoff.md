# A → D：B 适配器的离线宿主交付（2026-11-24）

从 `codex/rft-12-pilot-host` 的干净 `2779040` 接续。这个交付验证的是 **A 鉴权宿主 → B 请求构造与解析 → HTTPX MockTransport → A 入库**，不需要 B 的 ZIP、课程材料、环境变量或外网。真实 HKGAI：`not_run`；本轮 Docker 和四格：`not_run`。不要把 mock 的 HTTP 200、request_sent、token 计量或回复当成实网、推理质量或账单。

**本轮实跑：**以干净的实现提交 `a0ee2c97edc3f80e089645afff2b9885a30655f8` 执行下述复验脚本，**124 passed、3 deselected**。分项是 B 适配器与 CLI 单测 43、Mid Test 宿主 18（新增 14 + 原 fake 4）、Reviewer 新生命周期 1、已有笔记 23、旧库计数与宿主控制 39。冻结检查核对 676 个入口文件，663 个受保护，B 历史冻结文件 62/62 匹配。手动按双终端命令另起并重启宿主，也看到 6 条有序消息、3 份回执、首题 brief 哈希一致和群外的 3 次拒读。

[本轮脱敏证据](member-a-b-offline-evidence.json)保存 12 组 Mid Test 观察、同一 Reviewer 三次实发的 run/session/request ID、快照哈希与实际入选引用，以及旧库计数判例（SHA-256：`723ec9e08ec6f78de8ed618872f8620c659c3f82abd8b5f78b5ceea55cf08fd9`）。18 次 Coder 请求均不含 Reviewer 笔记；同组其他成员读取笔记、读回执、尝试撤回均为 403。证据提交只新增这份报告和说明，不改变受测实现。

## 取得代码和运行环境

同仓库可直接检出本地分支。若收到的是 `a-b-offline.bundle`，在已有项目的干净 clone 中导入；需要该仓库的 `c3660de` 和祖先（已交付的 A 分支包含它）。以下 fetch **只读取本地文件**，不会推送，也不连接远端：

```powershell
git bundle verify .\a-b-offline.bundle
git fetch .\a-b-offline.bundle refs/heads/codex/rft-12-pilot-host
git switch --detach FETCH_HEAD
```

在仓库根目录使用已准备好的 Python 3.11 / Pydantic 2 测试环境（依赖见仓库 README 的开发设置，含 HTTPX、pytest 和 pytest-asyncio）。不需要安装 B 的包。下面各终端先运行：

```powershell
$py = if (Test-Path .macp/pr24-venv/Scripts/python.exe) { (Resolve-Path .macp/pr24-venv/Scripts/python.exe).Path } else { (Get-Command python).Source }
$env:PYTHONPATH = (Resolve-Path src).Path
$state = '.macp/d-b-midtest'
```

## 一条命令复验

```powershell
& $py scripts/verify_b_host_offline.py
```

脚本先运行原有冻结检查，再跑选定的 B 单测、真实宿主的 mock 链路、原 fake 宿主、新旧笔记和旧库计数／控制回归。依赖 pytest 的临时目录隔离状态，显式排除 `sandbox` 与 `live`；一次失败不会生成可分享的成功报告。每次创建不同的 `.macp/d-b-offline-*` 输出目录。**只分享打印的 `evidence.json`**，不要打包数据库、令牌、状态目录、原始请求、回复、日志或失败的 JUnit。与上次比较语义和版本；新运行的 ID、新随机笔记的哈希和耗时会不同。

只想定位某一链路时，可分别运行：

```powershell
& $py -m pytest -q tests/macp/integration/test_midtest_b_host.py
& $py -m pytest -q tests/macp/integration/test_workspace_reviewer_note_lifecycle.py
& $py -m pytest -q tests/macp/integration/test_workspace_export_accounting.py tests/macp/unit/test_workspace_request_accounting.py
```

## 手动启动、建群、首题与重启

终端 1（省略 `--provider` 仍是原来的 `fake`；`b-mock` 才经过 B 的适配器）：

```powershell
& $py -m macp.workspace.midtest serve --provider b-mock --state $state --port 8766
```

终端 2（同一仓库，先执行上面的环境设置）。以下是**自拟题目，不是课程原文**：

```powershell
$client = @('--state', $state, '--url', 'http://127.0.0.1:8766')
$group = (& $py -m macp.workspace.midtest create-group @client --user owner --name Software --invite member --key software-1 | ConvertFrom-Json).data
$gid = $group.group_id
$first = (& $py -m macp.workspace.midtest ask @client --user owner --group $gid --role lead --text 'Which release checks do we need?' --key question-1 | ConvertFrom-Json).data
$reply = $first.reply.message_id
$artifact = $first.artifacts[0].artifact_id
$first.receipt | Select-Object outcome,transport,target_role,history_count,artifact_ref_count
```

预期 `publishable_text / httpx_mock / lead / 0 / 0`。要演示原文保真，可以用 `--text-file .\synthetic-question.txt` **替代** `--text`：仅限操作者明确选取的常规 UTF-8 无 BOM 文件，保留首尾空白和 CRLF/LF；两种入口都拒绝全空白。每道题最多 2,048 字符 / 8,192 个 UTF-8 字节；回复按 **16,384 个 UTF-8 字节**封顶，恰好达界可以发布，超出则整条拒绝，不截断。不要用凭据文件或私有材料作为题目。

终端 1 按 Ctrl-C，以**同一**命令和 `$state` 重启；终端 2 保留已有变量：

```powershell
& $py -m macp.workspace.midtest answer @client --user member --group $gid --reply-to $reply --text 'Require reviewed tests.' --key answer-1
& $py -m macp.workspace.midtest ask @client --user member --group $gid --role qa --text 'What is the second check?' --key question-2
& $py -m macp.workspace.midtest history @client --user member --group $gid
& $py -m macp.workspace.midtest artifact @client --user member --group $gid --artifact-id $artifact
& $py -m macp.workspace.midtest receipts @client --user member --group $gid
& $py -m macp.workspace.midtest history @client --user outsider --group $gid
& $py -m macp.workspace.midtest artifact @client --user outsider --group $gid --artifact-id $artifact
& $py -m macp.workspace.midtest receipts @client --user outsider --group $gid
```

前五条成功；后三条均为 403（CLI 退出 1）。首题作者应为群内稳定的 `$group.roles.lead`，追问回答仍绑定原题，第二题路由到 QA。相同成员重复投递完全相同的已完成命令及 key，返回已存结果，不会再调用。要另开独立实验，两个终端换用同一个新状态目录；不要删除原目录。命令行中的 `--user` 是本地凭据选择，不能替代服务端鉴权。

## 宿主与 B 分别证明什么

- 软件组是独立的 `lead/dev/qa/release`，与 Week 3 的 `coder/reviewer` 无关。宿主先按群、凭据和目标消息授权；保留排序后的 16 条有界窗口（跨窗口追问固定原题与目标），仅按当前消息 **ID** 排除本条，同文不同消息仍保留。人类问题与回答映射为 `user`，角色回复映射为真实角色。产物上下文只含同群已选历史消息关联的不透明 ID（最多 32 个），不查正文或解析路径。
- B 只返回候选文本与白名单诊断。宿主在一个事务中保存回执、通过校验的回复和自己的产物：成功的问题产生一份固定命名的原题 brief；回答不另产 brief。模型正文提到移交角色、发布文件或授权均只是文字，不会触发任何操作。空、截断、失败、超长回复均不发布。经成员认证的 `GET /v1/midtest/receipts?group_id=...` 只给本群回执元数据；支持 `after`（输入消息序号）和 `limit`。

| 宿主看到的证据 | 入库与重放语义 |
|---|---|
| `preflight_not_sent`：0 次、sent=false | 无角色回复、无产物；同 key 重放这份未发送结果。 |
| `send_unknown`：1 次尝试、sent=null、无响应头 | 可查已存的未知回执；同 key 重放或用新 key 绕过同群未决轮次都返回 409。 |
| `http_response`：收到模拟 HTTP 响应头，但没有能发布的文本 | 记录状态、错误及可用计量，不发布。HTTP 200 自身不能证明有文本。 |
| `publishable_text`：2xx、stop、完整且符合大小限制 | 原文发布到已授权群；同 key 重放、重启回读不再调用。 |
| 投递已登记，但结果事务写回前中断 | `no_adapter_receipt`、receipt=null。即使测试端看到模拟 HTTP 响应，宿主也不能补报 0 或 1；不自动重发，未提交的回复、brief 一并回滚。 |

Reviewer 专项通过认证 API 确认 v1、编辑 v2、关闭并重开同一数据库，然后在新会话观察真实交给 **fake provider** 的请求，最后撤回并检查下一次实发请求。每阶段核对 run/session/request ID、版本、整份授权快照哈希及实际入选引用；Coder 的完整请求和同组无权成员均不可读取 Reviewer 笔记。旧的回执不被撤回改写。独立临时状态不会给四格加笔记。

旧库请求计数与 Mid Test 的新回执分开：可证没发为 0，独立可信的持久化发送证据按物理请求计一次，只有旧可疑行则为 `null`（显示为 `unknown`）。脚本会重新跑中断和去重回归。

## 来源与继承边界

经核对的 `B-to-A-Week3-2026-11-23.zip` SHA-256 为 `ed5ef5084798c17549bb95cb0e16025d9796a7964c05c327eb5762821e899583`；实际采用的是 `02-mid-test-hkgai-adapter.patch`（`0241d7cfa9956c32693bb92bea35e4c362080593e1221cee296e185d8702bf8e`）中的实现和测试。原 `hkgai.py` 文件 SHA-256 为 `68015319f0b1f3d7c600fe67c1a4a78d9c348c9439492495dab7c2cc5f1a2301`，原测试为 `a825c80c0b1da07daf50c379abc10a3701de3c305370ece9a712fa3b2a525ade`（Git LF 文件）。请求构造、解析及状态分类的核心逻辑沿用 B；仅在允许新增的 `macp.workspace` 中接入，改用合成角色文本、显式模拟配置和必须注入的 MockTransport。保留 B 的 28 个适配器测试场景，不移植两个面向 live-smoke 命令的用例，另加离线与 CLI 边界测试。没有移植 B 的 live 入口。

`01-week3-note-readback.patch` 未套用，既有授权笔记接入、冻结规则、四格和旧库计数实现不变。[上一轮宿主交付](member-a-host-handoff.md)中的四格是 **2026-11-23** 的真实 Docker / fake 模型、空笔记证据，不是本轮重跑。旧四格报告 SHA-256：`51349c1636159ce2b970a419216cd1a0670794b63cc2449e23be3cd81719d9cb`。
