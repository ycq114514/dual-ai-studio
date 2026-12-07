# 已知问题与未验证项

> 本清单严格区分「已验证」「未验证」「当前无法实现」。

## 1. 已验证（实测通过）

| 项 | 证据 |
|---|---|
| ChatGPT 侧官方 Codex CLI 存在且可用 | `codex --version` → `codex-cli 0.174.0-alpha.17` |
| ChatGPT 侧复用现有订阅 | `codex login status` → `Logged in using ChatGPT` |
| 发送消息 / 读取回答 / 判断完成 | 实测 JSONL：`thread.started` → `item.completed(agent_message)` → `turn.completed` |
| 瞬时错误不误判失败 | 实测出现 `Reconnecting... 2/5` 后仍正常完成 |
| WorkBuddy 官方 CLI 存在且可无头调用 | `codebuddy -p --output-format json` 真实执行 |
| WorkBuddy stream-json 事件结构 | 实测 `system/init`、`assistant`、`result` |
| WorkBuddy 认证失败可被正确识别 | 实测 `result.is_error=true` + `Authentication required` → 适配器抛 `AgentConnectionError`，健康检查报 `not authenticated` |
| 编排引擎全流程（Mock） | `main.py selftest` → COMPLETED；55 项测试通过 |
| 审核必须过 Schema（关键词不算通过） | 测试 `test_keyword_answer_never_passes` |
| 注入拦截、额度不重试、超时不重发、路径沙箱、预算、审批、去重 | 单元测试覆盖 |
| 交付物按执行者本轮增量归属 | 测试 `test_missing_files_blocks_delivery` |
| GUI 可构建（5 标签页 + 全部控制按钮） | 无头 Qt 构造验证 |

## 2. 未验证（已实现但未在真实环境跑通）

| 项 | 阻塞原因 | 解决方式 |
|---|---|---|
| **WorkBuddy CLI 端到端问答** | CLI 未登录（实测 `Authentication required`） | 用户执行 `scripts/login_workbuddy_cli.sh` 后即可 |
| WorkBuddy CLI 多轮（`--resume`）、`--json-schema` 结构化输出 | 同上 | 同上 |
| **CDP 图形自动化** | 需重启应用并注入 `WORKBUDDY_REMOTE_DEBUGGING_PORT`；`osascript quit` 被 TCC 拒（-10004）、`launchctl setenv` 被沙箱拒 | 用户执行 `scripts/launch_workbuddy_debug.sh` 后运行 `scripts/probe_workbuddy_cdp.py` |
| CDP 消息条目选择器 | 静态分析未覆盖真实 DOM | 探测脚本输出 landmarks 后补齐 `config/agents.yaml` 的 `selectors` |
| **Accessibility 适配器** | 辅助功能权限未授予（System Events `-10004`） | 系统设置 → 隐私与安全性 → 辅助功能 → 授权后运行探测 |
| 人工辅助适配器在 GUI 中的弹窗链路 | 未做人工点击测试 | 手动验证 |
| `.app` 打包产物 | 未执行打包（PyInstaller 未安装/未运行） | `bash scripts/build_app.sh` |
| 锁屏 / 睡眠 / 最小化场景 | 未测试 | GUI 自动化方式需已解锁桌面；CLI 方式不受影响 |
| 大型研究任务（多小时、多轮） | 未执行 | 建议先小规模验证再放大 |

## 2.1 本轮修复后仍待真实验证的行为

| 行为 | 说明 |
|---|---|
| 真实客户端的中断恢复 | 恢复逻辑由模拟测试覆盖（检查点续跑、已完成步骤不重提、结果未知先确认）；未在真实 CLI 上做「中断→重启→续跑」 |
| 真实执行前审批弹窗 | 逻辑已测（执行前拦截、拒绝后 Agent 零调用）；GUI 弹窗未做人工点击验证 |
| 原地修改交付物的真实场景 | 指纹逻辑与工作流均已测；真实 Agent 是否会原地改写文件未验证 |
| `.app` 双击启动 | 重新打包后已验证无参数启动不再退出码 2；Finder 双击的完整 GUI 交互未人工验证 |
| 反向模式的真实双 AI 协同 | 角色互换已用发布配置验证；真实执行仍待 WorkBuddy CLI 登录 |

## 3. 已知限制

| 限制 | 说明 | 规避 |
|---|---|---|
| **WorkBuddy 与 ChatGPT 是两个不同产品** | 两侧模型、知识与工具不同，结论可能不一致 | 辩论/并行模式显式保留分歧；不得把「一致」当「已验证」 |
| Codex 每轮固定开销 | 实测约 18.6k 输入 token（多为缓存），来自用户已启用的插件/技能/MCP | 需要时在 `agents.yaml` 设 `use_user_config: false`（会失去插件能力） |
| Codex 执行轮可能很慢 | 高推理强度 + 插件/MCP 启动；实测单轮可达 10 分钟以上 | 调大 `timeout`；或降低 `reasoning_effort` |
| Codex CLI 无「上传文件」概念 | 采用共享工作目录 + 路径引用 | `upload_file` 显式返回 `UnsupportedCapability` |
| WorkBuddy CLI 亦无上传/下载接口 | 同上 | 同上 |
| 文件产物不进入模型上下文 | 两侧 AI 需自己读工作目录里的文件 | 提示词中已列出文件清单与路径 |
| 单实例锁 | WorkBuddy 同一数据目录只能有一个实例 | CDP 方式必须先退出再带端口启动 |
| 沙箱宿主下 `mkdir` 不遵守 `exist_ok` | 开发环境（WorkBuddy 沙箱）特有 | 已用 `core/fsutil.ensure_dir` 规避 |
| 私有 IPC / 内部端口 | 存在但**刻意不用** | 属逆向私有认证，违反约束 |
| 无可视化工作流编辑器 | 自定义工作流仅支持 YAML 配置 | 见路线图 |

## 4. 当前无法实现

| 项 | 原因 |
|---|---|
| 读取云端 AI 客户端的完整聊天历史 | 官方 CLI 只暴露本轮结果；不读取私有会话存储 |
| 上传/下载文件到云端客户端 | 两侧官方 CLI 均无此接口；本项目改用本地共享工作目录 |
| 在锁屏/睡眠状态下驱动 GUI | 系统限制 |
| 自动完成 WorkBuddy 桌面端登录 | 登录是交互式浏览器授权，必须人工完成 |
| 保证 AI 结论正确 | 只能做结构化审核 + 独立验收 + 人工复核，无法保证事实正确 |
| 签名/公证 `.app` | 需要 Apple 开发者证书；本项目**不会**关闭 Gatekeeper 来绕过 |

## 5. 风险提示

- **额度消耗**：两侧均消耗各自订阅额度。长任务、多轮迭代会显著消耗额度，
  建议先用小任务验证，并设置 `max_iterations` / `timeout_minutes` / `max_turns`。
- **执行者权限**：WorkBuddy 执行者默认 `acceptEdits` + `-y`（跳过常规权限提示）。
  如需更严格，把 `config/agents.yaml` 中 executor 的 `skip_permissions` 改为 `false`。
- **AI 自评分不可作为唯一验收依据**：程序已强制叠加「无严重问题 + 文件真实存在 + 独立验收」。
