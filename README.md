# Dual AI Studio

让 **ChatGPT** 与 **WorkBuddy** 在你的 Mac 上自动协同工作的本地应用：
规划 → 执行 → 审核 → 修订 → 交付，全程无需人工复制粘贴提示词。

- 两侧均使用**现有订阅**，**不产生额外 API 费用**（默认禁止任何付费 API）
- 两侧均通过**官方 CLI** 接入，保留各自原有的 Agent、搜索、文件处理与任务执行能力
- 严格 Schema 校验的自动审核 + 独立验收 + 多种终止条件
- 提示注入防护、路径沙箱、高风险操作人工确认、预算上限
- PySide6 桌面界面（中/英、深/浅色、双栏对话、工作流状态图、产物与日志）

## 快速开始

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt

# 1) 检查两个客户端
.venv/bin/python main.py doctor --deep

# 2) WorkBuddy 侧一次性登录（ChatGPT 侧无需操作）
bash scripts/login_workbuddy_cli.sh      # 在交互界面输入 /login
bash scripts/verify_workbuddy_cli.sh

# 3) 启动界面
.venv/bin/python main.py gui
```

命令行跑一个任务：

```bash
.venv/bin/python main.py run "写一份 600 字的 RAG 简述，保存为 output/rag_brief.md" \
  --max-iterations 3 --threshold 80 --timeout 60
```

先用 Mock 验证流程（不接真实客户端）：

```bash
.venv/bin/python main.py selftest
```

## 接入方式（实测结论）

| 侧 | 方式 | 状态 |
|---|---|---|
| ChatGPT | `ChatGPT.app` 内置官方 **Codex CLI**（`codex exec --json` / `resume` / `--output-schema`） | ✅ 已真实验证 |
| WorkBuddy | `WorkBuddy.app` 内置官方 **CLI**（`codebuddy -p --output-format stream-json` / `--json-schema` / `--resume`） | ⚠️ 适配器已验证，**需一次性 `/login`** |
| WorkBuddy（备选） | CDP 图形自动化（应用自带 `WORKBUDDY_REMOTE_DEBUGGING_PORT` 开关）→ Accessibility → 人工辅助 | 已实现，未验证 |

详见 [`docs/01-investigation-report.md`](docs/01-investigation-report.md) 与
[`docs/02-capability-matrix.md`](docs/02-capability-matrix.md)。

## 目录结构

```
dual-ai-studio/
├── main.py                  # 入口：doctor / run / selftest / gui / history / export / resume
├── core/                    # 类型、错误、事件总线、脱敏日志、配置、幂等文件工具
├── security/                # 路径沙箱、注入防护、审批、预算/付费 API 拒绝
├── adapters/                # codex_cli · workbuddy_cli · workbuddy_cdp · workbuddy_ax · manual · mock
├── agents/                  # 统一 Agent 接口 + 可扩展注册表
├── orchestrator/            # 状态机、审核 Schema、调度、工作流、辩论、并行、上下文、恢复
├── storage/                 # SQLite、任务工作目录与产物版本、检查点、导出
├── ui/                      # PySide6 桌面界面
├── prompts/                 # 五个可编辑提示词模板
├── config/                  # settings.yaml / agents.yaml
├── scripts/                 # 探测、登录、验证、打包
├── tests/                   # 单元测试 + 模拟测试
└── docs/                    # 调查报告、能力表、架构、手册、测试报告、安全、路线图
```

## 测试

```bash
.venv/bin/python -m pytest tests/ -q          # 单元 + 模拟
.venv/bin/python main.py selftest             # Mock 全流程
.venv/bin/python scripts/probe_agents.py both # 真实客户端最小测试
```

## 文档

| 文档 | 内容 |
|---|---|
| [01 调查报告](docs/01-investigation-report.md) | 本机环境、两个客户端的真实接口与实测结果 |
| [02 能力对照表](docs/02-capability-matrix.md) | 每种接入方式的 12 项评估 |
| [03 架构](docs/03-architecture.md) | 分层、状态机、工作流、调度、扩展点 |
| [04 使用手册](docs/04-user-manual.md) | 安装、界面、模式、命令行、故障排查 |
| [05 测试报告](docs/05-test-report.md) | 单元 / 模拟 / 真实客户端测试结果 |
| [06 已知问题](docs/06-known-issues.md) | 未验证项、限制与规避 |
| [07 安全说明](docs/07-security.md) | 威胁模型与代码级对策 |
| [08 后续建议](docs/08-roadmap.md) | 下一步开发方向 |
| [09 示例工作流](docs/09-example-workflow.md) | 端到端示例与预期产物 |

## 重要约束

- 不绕过验证码、访问控制、平台安全限制或服务条款
- 不使用私有 IPC / 私有内部端口 / 私有认证协议
- 不读取、不复制、不上传任何会话凭证
- 默认禁止付费 API；预算与轮数有硬上限
- GUI 自动化方式需要已解锁桌面；锁屏/睡眠时不可用（CLI 方式不受影响）

## 许可

仅供个人本地使用。ChatGPT 与 WorkBuddy 的使用受各自服务条款约束。
