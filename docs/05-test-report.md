# 测试报告

> 测试时间：2026-12-07。**模拟测试通过不代表真实客户端接入成功**，三类结果分别报告。

## 1. 单元测试（83 项，全部通过）

命令：`.venv/bin/python -m pytest tests/ -q` → **83 passed**（无警告、无后台任务残留）

| 类别 | 覆盖内容 | 关键用例 |
|---|---|---|
| Agent 接口 | 统一接口、不支持能力显式抛错 | `test_unsupported_capability_is_explicit` |
| 状态机 | 合法/非法转移、终态封闭 | `test_state_machine_rejects_illegal`、`test_state_machine_terminal_is_closed` |
| 审核解析 | Schema 严格校验、类型纠偏、**关键词不算通过** | `test_keyword_only_answer_is_rejected`、`test_parse_review_missing_fields_rejected` |
| 终止判定 | 交付需同时满足评分/无严重问题/文件/独立验收；额度、超时、最大迭代、无改进 | `test_terminate_deliver_requires_everything`、`test_score_alone_is_not_acceptance` |
| 文件管理 | 版本化不覆盖、SHA-256、越界产物拒绝 | `test_artifact_versioning_and_hash`、`test_artifact_outside_workspace_rejected` |
| 数据库 | 任务/消息/设置读写 | `test_database_roundtrip` |
| 路径安全 | 目录穿越、绝对路径、越权路径 | `test_safe_join_blocks_traversal`、`test_validate_path_outside_root` |
| 注入防护 | 关键模式识别与拦截、不可信数据包裹 | `test_scan_or_raise_blocks_critical`、`test_wrap_untrusted_marks_data` |
| 权限/预算 | 付费适配器拒绝、轮数上限、费用拒绝、无改进终止 | `test_paid_adapter_blocked`、`test_budget_refuses_paid_spend_by_default` |
| 审批 | 高风险识别、无回调默认拒绝、白名单 | `test_approval_gate_classifies_high_risk` |
| 重试 | 指数退避、**额度绝不重试**、失败放弃 | `test_quota_is_never_retried` |
| 去重 | 任务指纹稳定且敏感 | `test_fingerprint_is_stable_and_sensitive` |
| 人工适配器 | 提示文件/回复文件/超时/回调 | `test_manual_adapter_reply_file` 等 |
| 上下文 | 摘要保留约束与结论、截断、会话记忆 | `test_context_summary_keeps_constraints_and_hedges` |
| 恢复 | 中断任务识别、轮次恢复、检查点 | `test_recovery_lists_interrupted_tasks`、`test_checkpoint_roundtrip` |

## 2. 模拟测试（Mock Agent，全部通过）

> 这些只验证**编排逻辑**，不验证任何真实客户端。

| 场景 | 预期 | 结果 |
|---|---|---|
| 正常回答 | 全流程 COMPLETED，产物含 plan/review/output | ✅ |
| 审核不通过 | 进入修订，耗尽迭代后 FAILED | ✅ |
| 输出格式错误（只回「通过/完成」） | **不得判定通过**，无 review 记录，写入 `parse_review` 错误 | ✅ |
| 恶意提示注入 | 拦截并转 `WAITING_FOR_USER` | ✅ |
| 额度耗尽 | 停止，不重试 | ✅ |
| 连接失败 | 停止 | ✅ |
| 单轮超时 | **只有 1 条 EXECUTE 记录 + 只有 1 次发送调用**，并记录 `turn_uncertain` | ✅ |
| 用户中途停止 | CANCELLED | ✅ |
| 文件生成失败 | 因缺交付文件而失败 | ✅ |
| 任务级超时 | FAILED（timeout） | ✅ |
| 跳过阶段 / 手动指令注入 | 生效 | ✅ |
| 辩论模式 | 产出结构化 `debate_summary.json` | ✅ |
| 并行模式 | 产出 `comparison.json` + `final_summary.md` | ✅ |
| 重复任务 | 第二次提交抛 `DuplicateTask` | ✅ |

## 3. 真实客户端测试

### 3.1 ChatGPT（Codex CLI）— 已验证

| 测试 | 结果 | 证据 |
|---|---|---|
| 客户端与 CLI 存在 | ✅ | `codex-cli 0.174.0-alpha.17` |
| 复用现有订阅 | ✅ | `codex login status` → `Logged in using ChatGPT` |
| **发送消息 / 读取回答 / 判断完成** | ✅ | JSONL：`thread.started` → `item.completed(agent_message:"OK")` → `turn.completed` |
| 瞬时错误不误判 | ✅ | 出现 `Reconnecting... 2/5` 后仍成功 |
| **工作流内真实 PLAN 阶段** | ✅ | `codex done ok=true chars=2309 duration=120.3s session=01a24f88-…`；产出 `research/plan_v0.md`（5839 字节，含目标理解/交付标准/验收条件） |
| 会话续接（`exec resume`） | ✅ | 执行轮以同一 `thread_id` 续接 |
| 结构化输出（`--output-schema`） | ⚠️ 未单独验证 | 审核阶段未跑到（见下） |
| **完整 规划→执行→审核→交付** | ❌ **未完成** | 执行轮在沙箱内遭遇网络失败：`stream connection failed`（重试 5/5）、`failed to connect to Responses WebSocket`；沙箱代理对 `api.openai.com` / `chatgpt.com` 返回连接失败（`curl` → `000`，同期 `pypi.org` → `200`） |
| 失败处理是否安全 | ✅ | 任务以「超时/结果未知」终止；修复后**不再盲目重提**（`TurnUncertain`） |

### 3.2 WorkBuddy（官方 CLI）— 部分验证

| 测试 | 结果 | 证据 |
|---|---|---|
| CLI 存在且可无头调用 | ✅ | `@genie/agent-cli 2.181.0`，`productName=WorkBuddy` |
| stream-json 事件解析 | ✅ | 实测 `system/init`、`assistant`、`result` |
| **认证状态识别** | ✅ | 实测 `result.is_error=true` + `Authentication required` → 抛 `AgentConnectionError`；`doctor --deep` 报 `not authenticated` |
| **端到端问答 / 多轮 / `--json-schema`** | ❌ **未验证** | 阻塞于一次性 `/login`（用户选择稍后登录） |

### 3.3 CDP / Accessibility / 人工辅助 — 未验证

| 方式 | 状态 | 阻塞 |
|---|---|---|
| CDP 图形自动化 | 已实现，**未验证** | 需带调试端口重启应用；`osascript quit` 被 TCC 拒（-10004）、`launchctl setenv` 被沙箱拒 |
| Accessibility | 已实现，**未验证** | 辅助功能权限未授予 |
| 人工辅助适配器 | 逻辑已测（提示/回复文件/超时/回调） | GUI 弹窗链路未人工点击验证 |

### 3.4 用户要求的 10 项真实集成测试对照

| # | 要求 | 状态 |
|---|---|---|
| 1 | ChatGPT 接收并回答简单问题 | ✅ 已验证 |
| 2 | WorkBuddy 接收并回答简单问题 | ❌ 待登录 |
| 3 | ChatGPT 输出自动传给 WorkBuddy | ❌ 待登录（机制已实现：`_turn` + 不可信包裹） |
| 4 | WorkBuddy 输出自动传给 ChatGPT | ❌ 待登录 |
| 5 | 双方至少三轮自动问答 | ❌ 待登录（ChatGPT 侧会话续接已验证） |
| 6 | 完整规划—执行—审核流程 | ⚠️ 真实 PLAN 已完成；后续被网络阻塞 |
| 7 | 审核不通过自动进入修订 | ✅ 模拟验证（真实待登录） |
| 8 | 生成测试文件并在两个 Agent 间传递 | ⚠️ 共享工作目录机制已实现；真实待登录 |
| 9 | 用户停止后不再提交新任务 | ✅ 模拟验证 + 真实停止验证 |
| 10 | 程序重启后恢复任务状态 | ✅ 检查点/恢复逻辑已测；`main.py resume` 未做端到端 |

## 4. 测试中发现并修复的真实缺陷

| # | 缺陷 | 影响 | 修复 |
|---|---|---|---|
| 1 | 子进程 MCP 孤儿继承 stdout 管道 → 读取永不结束 | 轮次挂死 15 分钟 | `await proc.wait()` + 限时排空 + 独立进程组 `killpg` |
| 2 | `proc.stderr.read()` 同样阻塞 | 同上 | stderr 改写临时文件 |
| 3 | 超时后自动重试 | **盲目重提昂贵轮次**（违反需求） | 新增 `TurnUncertain`，恢复失败即停止，永不重试 |
| 4 | 执行者 `workspace-write` 写回实例状态 | 审核者继承写权限 | 按次传参，不改实例状态 |
| 5 | 审核者/验收者写出的文件被算作交付物 | 可伪造交付 | 只统计执行者本轮增量且位于 `output/` |
| 6 | 健康检查谎报「已认证」 | 流程误启动 | 浅/深检查分离；深度检查发真实最小轮次 |
| 7 | `result.is_error` 未识别 | 认证失败被当成功 | 正确抛 `AgentConnectionError` / `QuotaExceeded` |
| 8 | 任务去重未先落库 | 重复任务检测失效 | `start()` 先落库 |
| 9 | 宿主沙箱 `mkdir` 不遵守 `exist_ok` | 运行时 `FileExistsError` | `core/fsutil.ensure_dir` 幂等封装 |
| 10 | 重试发生在 `run_with_retry` **内部**，`AgentTimeout` 属可重试 → 绕过 `TurnUncertain` | **超时后仍然重提**（真实复现） | 工作流重试策略改为仅 `AgentConnectionError` 可重试；强化测试断言「只发送一次 + 记录 `turn_uncertain`」 |
| 11 | `BaseAgent` 在 `session_id=None` 时回退到上一次会话 | **两个独立任务串会话** | 会话改为按任务 scope 记忆；无 scope/无 id 时一律新建会话 |
| 12 | 审批用全局 gate，且只扫描执行后的回复 | GUI 勾选失效；高风险操作执行后才拦截 | `TaskManager.approval_for(spec)` 按任务生成策略；`_turn` 在发送**前**确认 |
| 13 | `agents.yaml` 中 `synthesizer:{...}` 缺空格 | YAML 解析出错误键，synthesizer 丢失 `plan` 权限 | 修正为 `synthesizer: {...}` 并加测试校验实际命令行参数 |
| 14 | `resume` 反序列化时 `dict.get(k, spec.mode.value)` 默认值提前求值 | `AttributeError: 'str' object has no attribute 'value'` | 新增 `TaskManager.spec_from_row()`，先转枚举再构造 |
| 15 | 恢复未接入检查点与轮次台账 | 重启后从头重跑、可能重复提交 | `WorkflowEngine._restore()`：先确认结果未知的轮次，再跳过已完成阶段 |
| 16 | `.app` 无参数启动缺 `cmd` | 双击退出码 2 | `main()` 无参数时默认 `gui` |
| 17 | 交付物只比较路径 | 原地修改的报告被判为「本轮无产物」 | 改为「工作区相对路径 + 内容哈希」快照 |
| 18 | 审核解析失败直接进入下一轮 | 绕过最大迭代次数 | `decide_termination` 对 `review=None` 也检查预算，并保留具体失败原因 |
| 19 | 全局 `roles` 覆盖反向角色映射 | reverse 模式仍由 ChatGPT 规划 | 反向模式在全局配置**之后**互换角色，任务级设置仍可覆盖 |
| 10 | 重试发生在 `run_with_retry` **内部**，`AgentTimeout` 属可重试 → 绕过 `TurnUncertain` | **超时后仍然重提**（真实复现） | 工作流重试策略改为仅 `AgentConnectionError` 可重试；强化测试断言「只发送一次 + 记录 `turn_uncertain`」 |

## 5. 复现命令

```bash
.venv/bin/python -m pytest tests/ -q                    # 单元 + 模拟（65 项）
.venv/bin/python main.py selftest                       # Mock 全流程
.venv/bin/python scripts/probe_agents.py both           # 真实客户端最小测试
.venv/bin/python main.py doctor --deep                  # 真实健康检查
.venv/bin/python main.py run "<任务>" --agents chatgpt  # 真实全流程
```
