# 接入方式调查报告（Phase 0）

> 调查时间：2026-12-07。本报告只记录**实际执行过的检查**和**实测结果**；
> 未验证项一律标注「未验证」，不以推测代替测试。

## 1. 本机环境（实测）

| 项目 | 实测值 |
|---|---|
| 机型 / 架构 | MacBook Air M5，`arm64` |
| 系统 | macOS 27.0 (Build 26A428) |
| Python | 3.13.12（`~/.workbuddy/binaries/python/versions/3.13.12/bin/python3`） |
| Node | v22.23.4（WorkBuddy 自带 `~/.workbuddy/binaries/node/versions/22.23.4-6/bin/node`） |
| 已安装 AI 客户端 | `/Applications/ChatGPT.app`、`/Applications/WorkBuddy.app`、`/Applications/WorkBuddy AI.app` |
| 磁盘 | 460 GiB，剩余 323 GiB |

## 2. ChatGPT / Codex 侧

### 2.1 客户端事实（实测）

| 项目 | 值 |
|---|---|
| Bundle ID | `com.openai.codex` |
| 版本 | `26.1201.41126`（build 33981），体积 1.4 GB |
| URL Scheme | `codex`、`http`、`https` |
| 可执行文件 | `Contents/MacOS/ChatGPT` |
| **内置官方 CLI** | `Contents/Resources/codex-cli/bin/codex`，`codex-cli 0.174.0-alpha.17` |
| 登录状态 | `codex login status` → **`Logged in using ChatGPT`**（使用现有订阅，非 API Key） |
| 配置 | `~/.codex/config.toml`：`model = "gpt-6.2-sol"`、`model_reasoning_effort = "high"`，启用 browser / computer-use / plan / visualize / documents / pdf / spreadsheets / presentations 等插件，以及 `mcp_servers.node_repl` |
| 会话存储 | `~/.codex/sessions/YYYY/MM/DD/rollout-*.jsonl`（用于崩溃后恢复已提交但未收到结果的轮次） |

### 2.2 CLI 能力（`--help` 实测）

- `codex exec`：**非交互执行**（本次接入的核心）
  - `--json`：输出 JSONL 事件流
  - `-o/--output-last-message`：把最终回答写入文件
  - `--output-schema <FILE>`：**结构化输出**（审核 JSON 严格校验的基础）
  - `--sandbox read-only|workspace-write|danger-full-access`
  - `-C/--cd`、`--add-dir`、`--skip-git-repo-check`、`--ephemeral`
  - `codex exec resume <SESSION_ID>`：**多轮续接**
- `codex app-server` / `codex exec-server` / `codex remote-control`：实验性，本项目未使用
- `codex mcp`：本版本**仅用于管理外部 MCP Server（客户端方向）**，没有 `mcp-server` 子命令
- `codex login / logout / doctor / queue / archive / fork / cloud`

### 2.3 真实最小测试（实测通过）

命令（提示词经 stdin 传入）：

```
codex exec --json --sandbox read-only --skip-git-repo-check \
  -C <workspace> -c model_reasoning_effort="low" -
```

实测事件流：

```json
{"type":"thread.started","thread_id":"01a24f65-05af-74b2-a636-c72974fa0147"}
{"type":"turn.started"}
{"type":"error","message":"Reconnecting... 2/5 (workspace routing discovery failed)"}
{"type":"item.completed","item":{"id":"item_0","type":"agent_message","text":"OK"}}
{"type":"turn.completed","usage":{"input_tokens":18645,"cached_input_tokens":14464,"output_tokens":5}}
```

结论：
- 发送消息 ✅、读取回答 ✅、判断完成（`turn.completed`）✅
- 出现过一次**瞬时** `error` 事件但随后正常完成 —— 因此适配器把 `error` 事件视为「非致命」，只有「无 agent_message 且进程结束」才判失败
- 每次调用固定开销约 18.6k 输入 token（其中 14.4k 命中缓存），来自用户已启用的插件/技能/MCP 配置

### 2.4 明确区分（避免混淆）

| 名称 | 本项目是否使用 | 说明 |
|---|---|---|
| ChatGPT 聊天客户端 | ❌ | GUI，未使用 |
| ChatGPT Deep Research | ❌ | GUI 功能，未使用 |
| Codex CLI | ✅ **本项目采用** | 官方、随客户端内置、复用 ChatGPT 订阅 |
| Codex 桌面客户端 | ❌ | GUI，未使用 |
| OpenAI API | ❌ **默认禁止** | 需单独付费；`security/permissions.py` 默认拒绝 |

## 3. WorkBuddy 侧

### 3.1 客户端事实（实测）

| 项目 | WorkBuddy.app | WorkBuddy AI.app |
|---|---|---|
| Bundle ID | `com.tencent.workbuddy.mac` | `com.workbuddy.workbuddy-ai` |
| 版本 | 5.12.3 | 5.12.3 |
| 运行时 | Electron 37.10.3 / Chrome 138 | 同 |
| URL Scheme | `workbuddy` | `workbuddy-ai` |
| 数据目录 | `~/.workbuddy` | `~/.workbuddy-ai` |
| app.asar SHA-256 | `62ba59ab…81f14` | `630ad523…c18d1a`（**不同构建**） |

> 用户确认「国际版」= `WorkBuddy.app`。本项目默认目标即该应用。

### 3.2 官方文档（实测抓取）

`https://www.workbuddy.cn/docs/workbuddy/Overview` 及「创建任务」等页面**只描述 GUI 能力**：
自然语言交互、自主规划执行、多模态任务、本地文件操作、多任务并行、结果交付。
**文档中没有** CLI / SDK / 开放 API / MCP Server / 无头模式 / URL Scheme 提交任务的说明。

### 3.3 关键发现：应用内置官方 CLI（实测）

应用包内存在：

```
/Applications/WorkBuddy.app/Contents/Resources/app.asar.unpacked/cli/
├── bin/codebuddy            # 可执行入口（node 脚本）
├── package.json             # @genie/agent-cli 2.181.0
├── product.json             # {"productName":"WorkBuddy","platform":"CLI", ...}
├── builtin/{skills,workflows,mods,web-mods,remote-host}
└── dist/codebuddy-lite-wb.mjs
```

`codebuddy --help` 实测能力（节选）：

| 能力 | 参数 |
|---|---|
| 无头执行 | `-p, --print` |
| 输出格式 | `--output-format text\|json\|stream-json` |
| 结构化输出 | `--json-schema <schema>` |
| 多轮 | `--session-id <uuid>`、`-r/--resume [id]`、`-c/--continue`、`--fork-session` |
| 目录授权 | `--add-dir <dirs...>` |
| 权限 | `--permission-mode acceptEdits\|bypassPermissions\|default\|plan\|dontAsk\|auto`、`-y` |
| 工具控制 | `--tools`、`--allowedTools`、`--disallowedTools`、`--max-turns` |
| 模型 | `--model`（auto, glm-5.1, glm-5.0, kimi-k2.5, minimax-m2.7, deepseek-v3-2-volc …） |
| 推理强度 | `--effort minimal\|low\|medium\|high\|xhigh\|max` |
| MCP | `--mcp-config <file\|json>`、`--strict-mcp-config` |
| 子 Agent | `--agent`、`--agents <json>` |
| 提示词 | `--system-prompt`、`--append-system-prompt`、`--prompt-vars-file` |
| **HTTP 服务** | `--serve`（Web UI + REST API + ACP over SSE）、`--port`、`--auth password\|none` |
| **ACP** | `--acp`（Agent Client Protocol，stdio ndJSON） |

**实测结论：这是 WorkBuddy 官方的无头 Agent 接入方式**，与桌面端同一套 Agent 运行时与技能，
使用 WorkBuddy 订阅，不产生额外 API 费用。

### 3.4 认证状态（实测：**未登录**）

```
$ node <cli>/bin/codebuddy -p --output-format json --max-turns 1 "只回复OK"
→ result: {"subtype":"error_during_execution","is_error":true,
           "errors":["Authentication required. Please use /login command to sign in to your account"]}
```

- CLI 的登录态与桌面端**相互独立**，凭证位于 `~/.codebuddy`（本项目**从不读取**其内容）
- 登录是**交互式**的：需在 TTY 中执行 CLI 并输入 `/login`，浏览器授权
- 已提供 `scripts/login_workbuddy_cli.sh`（登录）与 `scripts/verify_workbuddy_cli.sh`（验证）
- 两个应用自带的 CLI 共用 `~/.codebuddy`，实测两者都报未认证

### 3.5 stream-json 事件结构（实测）

适配器解析器已按真实输出验证：

```json
{"type":"system","subtype":"init","session_id":"…","apiKeySource":"www.workbuddy.cn",
 "cwd":"…","tools":["Agent","Read","Write","Edit","Bash","WebSearch","WebFetch","Skill",…],
 "mcp_servers":[],"model":"auto","permissionMode":"plan","slash_commands":[…]}
{"type":"system","subtype":"status","status":null,…}
{"type":"assistant","message":{"content":[{"type":"text","text":"…"}],…}}
{"type":"system","subtype":"usage_update",…}
{"type":"result","subtype":"error_during_execution","is_error":true,"errors":[…],"usage":{…}}
```

成功时最后一条为 `{"type":"result","subtype":"success","result":"…","session_id":"…"}`。

### 3.6 其他接入方式（调查结论）

| 方式 | 是否真实存在 | 是否实测 | 结论 |
|---|---|---|---|
| 官方 Agent 接口 / SDK | ❌ 文档中不存在 | — | 不采用 |
| 官方 CLI | ✅ 应用内置 | ✅ 已实测调用（认证失败路径） | **主方案**，待登录 |
| 官方 MCP 接口 | ⚠️ WorkBuddy 是 MCP **客户端**；未见其作为 MCP Server 暴露 | — | 不采用 |
| 官方本地 IPC | ⚠️ 存在 `~/.workbuddy/wbipc/endpoint.json`（含 ticket） | ❌ 未调用 | **刻意不用**：属私有协议 + 私有凭证，违反「不逆向私有认证」约束 |
| 本地私有 HTTP 端口 | ⚠️ 观察到 127.0.0.1:18488/18489/39140/39141 等 | ❌ 未调用 | **刻意不用**：私有内部接口 |
| URL Scheme 深链 | ✅ `workbuddy://` | ✅ 已解析 | 仅用于打开分享/快照（`deeplink.open` / `deeplink.share` / `deeplink.task`），**未发现可提交新任务的参数**，不采用 |
| macOS Accessibility | ✅ API 存在 | ❌ 未验证 | 权限未授予（System Events 返回 `-10004`）；已实现适配器 |
| AppleScript / JXA | ⚠️ 可读属性（`get version`/`get id` 成功） | ✅ | **`quit` 事件被拒（-10004）**，无法脚本化重启应用 |
| CDP 远程调试 | ✅ **应用自带开关** | ❌ 未验证 | 见下 |
| 视觉识别 + 键鼠 | 可行但最脆弱 | ❌ | 不采用 |

### 3.7 CDP 调试开关（关键发现，未完成实测）

在 `app.asar` 主进程代码中检索到应用**自带的**调试开关：

```js
let n = process.env.WORKBUDDY_REMOTE_DEBUGGING_PORT;
if (n && /^\d+$/.test(n)) {
  electron.app.commandLine.appendSwitch('remote-debugging-port', n);
  electron.app.commandLine.appendSwitch('remote-allow-origins',
    `http://127.0.0.1,http://localhost,http://127.0.0.1:${n},http://localhost:${n}`);
  logInfo(`[WorkBuddy] CDP remote debugging enabled on port ${n}`);
}
```

- 这是**应用自身提供**的本地调试能力，不是逆向私有认证，也不需要读取任何凭证
- 但**当前运行中的实例没有开启**（端口探测：`/json/version` 全部无 CDP 响应）
- 启用需要重启应用并注入该环境变量。实测阻碍：
  - `osascript … to quit` 被 TCC 拒绝（`-10004`）
  - `launchctl setenv` 被沙箱拒绝（`Not privileged to set domain environment`）
  - `open -a … --args` 对**已在运行**的应用只会激活，不会重启
- 因此 CDP 适配器**已实现但未验证**；`scripts/launch_workbuddy_debug.sh` 供用户手动重启

### 3.8 渲染层语义选择器（静态分析，目标应用 WorkBuddy.app）

从 `app.asar` 提取的 `data-testid`（用于 CDP 适配器，避免坐标点击）：

| 选择器 | 用途 |
|---|---|
| `conversation-input` / `conversation-input-area` | 聊天输入区 |
| `conversation-streaming-footer` | **生成中** |
| `conversation-finished-footer` | **生成完成** |
| `conversation-shell` / `conversation-topbar` | 会话容器 |
| `automation-conversation-create-card` | 新建会话入口 |
| `conversation-prompt-queue-overlay` / `conversation-network-recovery` | 队列/网络恢复 |

编辑器为 Lexical（`contenteditable`），非 `textarea`。
**注意**：消息条目（message item）的精确选择器尚未在真实 DOM 上确认，需运行 `scripts/probe_workbuddy_cdp.py`。

## 4. 结论与方案选型

| 侧 | 采用方案 | 状态 |
|---|---|---|
| ChatGPT | **官方 Codex CLI**（随 ChatGPT.app 内置） | ✅ **已真实验证**（单轮问答 + 完成判定） |
| WorkBuddy | **官方内置 CLI**（`codebuddy -p`） | ⚠️ 适配器已验证解析与错误识别，**待用户一次性 `/login` 后可完成端到端** |
| WorkBuddy（备选） | CDP 图形自动化 → Accessibility → 人工辅助 | 已实现，均**未验证** |

费用：两侧均使用**现有订阅**，不产生额外 API 费用；本项目默认禁止任何付费 API（`allow_paid_api: false`）。
