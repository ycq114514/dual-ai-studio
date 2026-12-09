# Dual AI Studio

让 **ChatGPT** 与 **WorkBuddy** 在 Windows 和 macOS 上自动协同工作的本地应用：
规划 → 执行 → 审核 → 修订 → 交付，全程无需人工复制粘贴提示词。

- 两侧均使用**现有订阅**，**不产生额外 API 费用**（默认禁止任何付费 API）
- 两侧均通过**官方 CLI** 接入，保留各自原有的 Agent、搜索、文件处理与任务执行能力
- 严格 Schema 校验的自动审核 + 独立验收 + 多种终止条件
- 提示注入防护、路径沙箱、高风险操作人工确认、预算上限
- PySide6 桌面界面（中/英、深/浅色、双栏对话、工作流状态图、产物与日志）

## 桌面版 v2.2.1

- **Windows x64**：完整解压免安装 ZIP，双击目录里的 `Dual AI Studio.exe`。需要时可用 `Launch Dual AI Studio.cmd` 备用入口或 `Check AI Clients.cmd` 检查客户端。免安装包自带 Python 和 Qt。请把应用目录整体移动。
- **macOS**：将同架构的 `Dual AI Studio.app` 拖入「应用程序」，再打开。源码可以在 Apple Silicon 或 Intel Mac 上用 `scripts/build_app.sh` 原生打包。
- 两边均可在「设置」填写官方 CLI 路径，或自动检测。Windows 使用 [官方 Codex CLI](https://github.com/openai/codex) 和 [官方 WorkBuddy Code CLI](https://www.codebuddy.cn/docs/cli/installation)，首次使用按各自客户端提示登录。Windows 的 Codex 沙箱按 [官方 Windows 说明](https://learn.chatgpt.com/docs/windows/windows-sandbox)完成设置。
- Windows 应用数据位于 `%LOCALAPPDATA%\Dual AI Studio`。macOS 沿用 `~/Library/Application Support/Dual AI Studio`。任务历史、项目记忆和模型设置独立保留。
- Windows 支持必需文件检查、Python/JSON 静态检查和 Agent 验收。运行隔离的 Python 测试命令以及 WorkBuddy Accessibility 接入由 macOS 提供。

### 从源码构建 Windows ZIP

在 Windows PowerShell 中使用 Python 3.13 x64：

```powershell
python -m pip install -r requirements.txt pyinstaller
pwsh -File scripts/build_windows.ps1 -Smoke
```

构建结果位于 `dist/Dual-AI-Studio-Windows-x64.zip`。Windows 免安装包也可在其他平台使用 `scripts/build_windows_portable.py` 组装。输入为官方嵌入式 CPython x64 ZIP，以及用 pip 的 `--target`、`--platform win_amd64`、`--only-binary=:all:`、`--no-compile` 安装的 Windows 目标环境依赖。运行时依赖以 `pyproject.toml` 的项目依赖为准，免安装包可以使用 PySide6-Essentials 提供的 Qt Widgets。

## 快速开始（macOS 源码）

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

## v2.0 桌面工作台

在「设置 → Agent 管理」中添加 Codex 或 WorkBuddy 实例。每个实例有独立 ID、显示名称、模型和思考强度。同一客户端的多个实例可使用同一登录，但任务会话彼此独立。「客户端与模型」仍用于配置内置实例。保存后回到任务面板勾选参加者，可启用「手动分配角色」。

| 协作模式 | 流程 |
| --- | --- |
| 快速 | 执行、验收，由程序生成交付说明 |
| 标准 | 规划、执行、审核、验收、汇总 |
| 深度 | 标准流程，每轮重做规划，另做一次边界情况验收 |

用「测试选中客户端和模型」检查当前设置。CLI 测试会发起一条短消息，使用客户端的订阅额度。模型菜单提供同类实例已配置的模型，也可手动输入模型 ID。可通过测试确认当前账户能否使用所选模型和思考强度。

勾选「交付前人工确认」可以在验收后检查文件和差异。任务中断、验收后未确认或交付失败时，可在「历史」选中原任务继续。已提交且结果无法确认的轮次会暂停恢复，避免重复提交。辩论和并行比较保留原工作流程，暂不支持从断点继续。

「产物」可以比较交付文件与任务执行前的差异，并逐文件恢复。恢复前会把当前版本保存在任务的备份目录。并行比较为每个参与的写入者准备独立候选目录，不自动合并文件。

## v2.2 分工协作与项目任务

1. **分工协作**。选择「分工协作」和至少两个 Agent。Agent 提出方案后，规划者确定分工。执行者各自在独立目录写文件，程序按相对路径合并。选中三个及以上实例时，程序为审核者保留独立验收角色。
2. **同名文件冲突**。完全相同的候选文件只合并一份。相同路径内容不同时，任务会等待你在「历史 → 处理文件冲突」选择版本。保存后复用已完成的子任务继续验收。文件与目录同名时，需要调整分工路径。
3. **项目记忆**。输入项目名，点击「项目记忆」编辑 Markdown 笔记。同名项目的任务可以使用笔记和最近五次交付记录。项目名、笔记和交付历史存放在本机 SQLite 中。同名任务的相关笔记会作为上下文发送给参与的 Agent。
4. **自动测试**。在「自动测试设置」指定必需文件、检查 Python/JSON 语法，或运行 unittest / pytest。Python 测试在有文件和网络限制的临时副本中运行，使用已有依赖，运行记录可在「产物」查看。pytest 请选择已安装 pytest 的解释器。自动检查通过后，仍会按所选工作流进入 Agent 验收。
5. **任务队列**。用「加入队列」保存任务，再到「任务队列」点击「运行队列」。按提交时间逐项运行，可以在当前项完成后暂停，也可以取消等待中的任务。重启后保留队列，点击「运行队列」即可接着运行。
