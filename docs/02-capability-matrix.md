# 接口能力对照表

> 「实测」列只记录本机真实执行过的验证；未执行的一律为「未验证」。

## 1. 接入方式逐项评估

| # | 方案 | 真实存在 | 实测 | 用现有订阅 | 额外费用 | 稳定性 | 延迟 | 文件处理 | 多轮 | 自动化程度 | 权限要求 | 已知限制 |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 1 | 官方 Agent 接口 / SDK | ❌ 文档无 | — | — | — | — | — | — | — | — | — | 不存在 |
| 2 | **ChatGPT：官方 Codex CLI** | ✅ 随 ChatGPT.app 内置 | ✅ **已实测** | ✅ ChatGPT 订阅 | 无 | 高（子进程 + JSONL） | 单轮 5–60s | 本地工作目录读写（非上传） | ✅ `exec resume` | 全自动 | 无（CLI 沙箱） | 每次调用约 18.6k 输入 token 固定开销（多为缓存） |
| 3 | **WorkBuddy：官方内置 CLI** | ✅ 随 WorkBuddy.app 内置 | ⚠️ 已实测调用，**认证失败** | ✅ WorkBuddy 订阅 | 无 | 高（子进程 + stream-json） | 待测 | `--add-dir` 本地目录 | ✅ `--resume` | 全自动 | 需一次性 TTY `/login` | 登录态与桌面端独立；当前未登录 |
| 4 | 官方 MCP 接口 | ⚠️ WorkBuddy 仅为 MCP 客户端 | — | — | — | — | — | — | — | — | — | 未发现其作为 MCP Server 暴露 |
| 5 | 官方本地 IPC | ⚠️ `~/.workbuddy/wbipc/endpoint.json` | ❌ 未调用 | — | — | — | — | — | — | — | 需私有 ticket | **刻意不用**：私有协议 + 私有凭证 |
| 6 | macOS Accessibility API | ✅ 系统 API | ❌ 未验证 | ✅ | 无 | 中（依赖 AX 树） | 轮询 2s | 不支持上传 | 弱 | 半自动 | **需授予辅助功能权限** | 权限未授予（-10004）；Electron AX 树易变 |
| 7 | AppleScript / JXA | ⚠️ 部分可用 | ✅ 部分实测 | ✅ | 无 | 低 | — | — | — | 低 | 需自动化权限 | `quit` 事件被 TCC 拒绝（-10004） |
| 8 | 浏览器自动化 / CDP | ✅ 应用自带 `WORKBUDDY_REMOTE_DEBUGGING_PORT` | ❌ 未验证 | ✅ | 无 | 中（DOM 变更即失效） | 轮询 1.5s | **不支持上传** | 弱 | 半自动 | 需重启应用并注入环境变量 | 需已解锁桌面；消息条目选择器未在真实 DOM 确认 |
| 9 | 视觉识别 + 键鼠 | ✅ 可行 | ❌ | ✅ | 无 | 最低 | 慢 | 弱 | 弱 | 低 | 屏幕录制 + 辅助功能 | 不采用（最脆弱） |
| 10 | **人工辅助适配器** | ✅ 已实现 | ✅ 逻辑已测 | ✅ | 无 | 最高 | 取决于人 | 手动 | 手动 | 手动 | 无 | 需人工粘贴回答 |

## 2. Agent 统一接口能力（按实现）

| 能力 | ChatGPT (Codex CLI) | WorkBuddy (CLI) | WorkBuddy (CDP) | WorkBuddy (AX) | Manual | Mock |
|---|---|---|---|---|---|---|
| `connect` / `disconnect` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| `health_check` | ✅ `codex login status` | ✅ 深度模式发一次真实最小轮次 | ✅ 探测 DOM | ✅ 探测 AX 树 | ✅ | ✅ |
| `create_session` | ✅（首轮自动） | ✅ `--session-id` | ⚠️ 点击新建卡片 | ❌ `UnsupportedCapability` | ❌ | ✅ |
| `send_message` | ✅ | ✅ | ✅ | ✅ | ✅（人工） | ✅ |
| `get_status` | ✅ | ✅ | ❌ | ❌ | ❌ | ✅ |
| `get_result` | ✅ | ✅ | ❌ | ❌ | ❌ | ✅ |
| `stream_result` | ✅（JSONL 增量） | ✅（stream-json） | ✅（轮询差异） | ❌ | ❌ | ✅ |
| `cancel_task` | ✅ SIGINT→SIGKILL | ✅ | ✅ 点击停止 | ✅ 点击停止 | ❌ | ✅ |
| `upload_file` | ❌ **显式 Unsupported** | ❌ **显式 Unsupported** | ❌ | ❌ | ❌ | ❌ |
| `list_artifacts` / `download_artifact` | ❌（改用共享工作目录） | ❌（同上） | ❌ | ❌ | ❌ | ❌ |
| `get_capabilities` | ✅ | ✅ | ✅ | ✅ | ✅ | ✅ |
| 结构化输出 | ✅ `--output-schema` | ✅ `--json-schema` | ❌ | ❌ | ❌（提示词约束） | ✅ |
| 并发 | ✅ | ✅ | ❌（单窗口） | ❌ | ❌ | ✅ |
| 崩溃后恢复已提交轮次 | ✅ 读 `~/.codex/sessions` rollout | ❌（未实现） | ❌ | ❌ | ❌ | ❌ |

> 文件交换策略：两侧 CLI 都能访问**本地任务工作目录**，因此采用「共享工作目录 + 路径引用」，
> 而不是上传下载。`upload_file` / `download_artifact` 明确返回 `UnsupportedCapability`，
> 不做静默降级。

## 3. 角色 × 权限（可配置，非硬编码）

| 角色 | Codex sandbox | WorkBuddy CLI permission |
|---|---|---|
| planner | `read-only` | `plan` |
| reviewer | `read-only` | `plan` |
| synthesizer | `read-only` | `plan` |
| executor | `workspace-write`（仅任务工作目录） | `acceptEdits` + `-y` |

配置位置：`config/settings.yaml` 的 `role_options`、`config/agents.yaml` 的 `role_permissions`。

## 4. 各模式支持情况

| 模式 | ChatGPT | WorkBuddy CLI | 说明 |
|---|---|---|---|
| 规划—执行—审核—修订—交付 | ✅ | ✅ | 默认模式 |
| 反向协作 | ✅ | ✅ | 角色来自配置，非硬编码 |
| 双 AI 辩论 | ✅ | ✅ | 共识不等于事实验证 |
| 并行执行 | ✅ | ✅ | 客户端不支持并发时自动降级串行并在事件中说明 |
| 自定义工作流 | ✅ | ✅ | 角色/阈值/迭代/提示词均可配置；可视化编辑器未实现 |
