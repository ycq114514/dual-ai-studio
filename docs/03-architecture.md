# 系统架构文档

## 1. 分层与依赖方向

```
┌──────────────────────────────────────────────────────────────┐
│ ui/            PySide6 桌面界面（主线程）                        │
│   main_window · chat_panel · workflow_panel · artifact/log     │
│   settings_panel · i18n · theme                                │
└───────────────┬───────────────────────────────┬──────────────┘
                │ 事件订阅 (EventBus)             │ 提交任务 (asyncio)
┌───────────────▼───────────────────────────────▼──────────────┐
│ orchestrator/   编排层（asyncio 事件循环，后台线程）              │
│   task_manager → workflow / debate / parallel                  │
│   state_machine · evaluator · scheduler · context · recovery    │
└───────┬───────────────────────────────┬──────────────────────┘
        │ 统一 Agent 接口                │ 存储
┌───────▼───────────────┐   ┌───────────▼──────────────────────┐
│ agents/               │   │ storage/                          │
│   base_agent (统一接口) │   │   database (SQLite, WAL)          │
│   registry (可扩展)    │   │   artifact_manager (工作目录/哈希) │
└───────┬───────────────┘   │   checkpoint · history (导出)      │
        │ 适配器接口          └──────────────────────────────────┘
┌───────▼───────────────────────────────────────────────────────┐
│ adapters/   软件适配层（唯一知道具体客户端细节的地方）              │
│   codex_cli · workbuddy_cli · workbuddy_cdp · workbuddy_ax     │
│   manual · mock                                                │
└───────────────────────────────────────────────────────────────┘
        ▲
┌───────┴───────────────────────────────────────────────────────┐
│ core/     types · errors · logging(脱敏) · events · config      │
│ security/ sandbox(路径沙箱) · injection · approval · permissions │
└───────────────────────────────────────────────────────────────┘
```

**依赖规则**：`ui → orchestrator → agents → adapters → core/security`。
上层不得反向依赖；`adapters` 不得包含任何工作流逻辑；`orchestrator` 只认 `BaseAgent`，
不知道背后是 CLI、GUI 自动化还是人。

## 2. 目录职责

| 目录 | 职责 |
|---|---|
| `core/` | 跨层类型、错误、事件总线、结构化日志（含凭证脱敏）、配置装配 |
| `security/` | 路径沙箱、提示注入防护、高风险审批、预算与付费 API 拒绝 |
| `adapters/` | 每种客户端一个适配器，统一 `BaseAdapter` 契约 |
| `agents/` | 统一 Agent 接口 + 注册表（新增 Claude/Gemini 只需注册一个工厂） |
| `orchestrator/` | 状态机、审核 Schema、调度（重试/心跳/GUI 锁）、工作流、辩论、并行、上下文、恢复 |
| `storage/` | SQLite、任务工作目录与产物版本、Checkpoint、JSON/Markdown 导出 |
| `ui/` | PySide6 界面，双栏对话 + 工作流状态图 + 产物 + 日志 + 历史 + 设置 |
| `prompts/` | 五个可编辑提示词模板（planner/executor/reviewer/synthesizer/debate） |
| `config/` | `settings.yaml`（运行设置）、`agents.yaml`（接入配置） |
| `scripts/` | 探测、登录、验证、打包脚本 |
| `tests/` | 单元测试 + 模拟测试（Mock 场景） |
| `docs/` | 本文档与调查报告、能力表、测试报告、安全说明等 |

## 3. 统一 Agent 接口

```python
class BaseAgent:
    async def connect(); async def disconnect(); async def health_check(deep=False)
    async def create_session(); async def send_message(message, session_id=None,
        attachments=None, *, options=None, timeout=None, cwd=None,
        output_schema=None, task_id=None)
    async def start_turn(...)            # 后台轮次，返回 turn_id
    async def get_status(task_id); async def get_result(task_id)
    async def stream_result(task_id)     # async generator
    async def cancel_task(task_id); async def recover_turn(session_id)
    async def upload_file(path); async def list_artifacts(task_id)
    async def download_artifact(id, dest)
    async def get_capabilities()
```

- 不支持的能力一律抛 `UnsupportedCapability`，**不做静默降级**
- `AgentStatus` 记录：名称、连接状态、适配器类型、流式/文件/会话/取消/并发能力、
  当前模型或模式、任务状态、最近错误

## 4. 工作流（规划—执行—审核—修订—交付）

```
CREATED → CONNECTING → PLANNING → EXECUTING → REVIEWING
                          ▲            │            │
                          │            ▼            ▼
                          └─────── REVISING ◄──────┘
                                        │
                                   （终止判定）
                                        ▼
                              DELIVER → COMPLETED
```

每轮：
1. **PLAN**：规划者产出计划 + `## 验收条件`
2. **EXECUTE**：执行者在任务工作目录内实际产出文件；记录**本轮新增文件**
3. **REVIEW**：审核者必须返回**通过 Schema 校验**的 JSON；不合规 → 触发一次「自我修复」重试，
   仍不合规则本轮**不算通过**
4. **交付物判定**：只统计**执行者本轮在 `output/` 新建的文件**（审核者/验收者写的文件不算）
5. **独立验收**：由非执行者 Agent 依据文件清单确认交付物真实存在
6. **终止判定**（`evaluator.decide_termination`）：全部满足才交付

终止条件（任一即停）：用户停止、额度限制、连接失效、超时、达到最大迭代、
连续两轮无改进、需要额外权限、可能产生未授权费用。

**AI 自评分只是辅助指标**：必须同时满足 `passed=true`、`score ≥ 阈值`、
无 `critical_issues`、硬性条件满足、交付文件存在、独立验收通过。

## 5. 状态机

`orchestrator/state_machine.py` 用显式转移表约束 13 个状态：

```
CREATED / CONNECTING / PLANNING / EXECUTING / REVIEWING / REVISING /
WAITING_FOR_APPROVAL / WAITING_FOR_USER / PAUSED / RETRYING /
COMPLETED / FAILED / CANCELLED
```

非法转移抛 `IllegalTransition`；每次转移写入数据库并广播 `task_state` 事件。

## 6. 调度与可靠性

| 机制 | 实现 |
|---|---|
| 异步队列 | `scheduler.TaskQueue`（并发上限可配） |
| 超时 | 单轮 `asyncio.wait_for` + 任务级总超时 |
| 重试 | 指数退避 + 抖动；**额度/取消/预算类错误绝不重试** |
| 心跳 | `scheduler.Heartbeat` 周期健康检查，掉线回调 |
| GUI 锁 | `scheduler.GuiLock` 全局 asyncio 锁，CDP/AX 适配器串行化，杜绝抢鼠标键盘 |
| 幂等 | 任务指纹去重；启动即落库 |
| **不盲目重发** | 轮次失败时先 `recover_turn(session_id)`（Codex 读本地 rollout），拿不到才报错，**不自动重提** |
| 检查点 | 每阶段写 `checkpoints`，支持重启后 `resume` |

## 7. 文件交换与工作空间

```
workspaces/task_<id>/
├── input/ references/ research/ intermediate/ review/ output/ logs/
└── metadata.json
```

- 所有 Agent 文件访问被 `security/sandbox.py` 限制在该目录内（防目录穿越、防符号链接逃逸）
- 产物登记：名称、路径、生成 Agent、轮次、大小、SHA-256、审查状态
- 版本化命名 `report_v1.docx`、`review_v1.json`，**永不覆盖**
- 大文件不转成聊天文本；通过工作目录路径共享

## 8. 上下文管理

- 每个 Agent 每个任务一个独立会话（Codex `thread_id` / WorkBuddy `session_id`）
- 长任务不重复传输全量历史：续接原会话 + 传「上下文摘要」
- 摘要包含：原始目标、已完成、已确认结论、未完成、最近审核意见、关键文件、不可丢失约束
- **未验证信息不会被写成已确认事实**（摘要由程序生成，不由模型臆测）

## 9. 安全设计

| 威胁 | 对策 |
|---|---|
| 提示注入 | 其他 AI 输出 / 网页 / 附件一律 `wrap_untrusted()` 包裹为「数据」；关键模式扫描，命中即拦截不转发 |
| 越权访问文件 | 路径沙箱 + 扩展名/大小限制 |
| 高风险操作 | `ApprovalGate` 拦截删除/外发/购买/系统设置/执行外部代码，需人工批准 |
| 费用失控 | `BudgetGuard`：轮数/时长/费用上限；`allow_paid_api=false` 默认拒绝任何付费适配器 |
| 循环放大 | 连续两轮无改进即终止 |
| 伪造交付 | 交付物按执行者本轮增量归属；独立验收 |
| 凭证泄露 | 日志全量脱敏；不读取 `~/.codex/auth.json`、`~/.codebuddy` 凭证、`wbipc` ticket |
| 客户端被操控 | 不使用私有 IPC/私有端口；不逆向认证 |

## 10. 扩展点

- 新增 Agent：`agents/registry.py` 注册一个工厂即可（工作流零改动）
- 新增适配器：实现 `BaseAdapter` 的 `health_check / send / capabilities`
- 新增工作流：`orchestrator/` 下新增 Runner，复用 `WorkflowEngine._turn` 与安全/存储能力
