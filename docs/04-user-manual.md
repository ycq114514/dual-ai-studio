# 用户使用手册

## 1. 安装

### 1.1 环境要求

- macOS（Apple Silicon 已验证：M5 / arm64）
- 已安装 **ChatGPT.app**（内置官方 Codex CLI）与 **WorkBuddy.app**
- Python 3.10+（开发环境为 3.13.12）

### 1.2 安装步骤

```bash
cd dual-ai-studio
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
```

### 1.3 一次性登录（仅 WorkBuddy 侧需要）

WorkBuddy 官方 CLI 的登录态与桌面端**相互独立**，必须单独登录一次：

```bash
bash scripts/login_workbuddy_cli.sh
# 在交互界面输入：/login  → 浏览器授权 → 完成后输入 /exit
bash scripts/verify_workbuddy_cli.sh      # 应看到 JSON 结果而非 Authentication required
```

ChatGPT 侧无需任何操作：直接复用 ChatGPT.app 已有的登录态（`codex login status` 显示
`Logged in using ChatGPT`）。

## 2. 启动

```bash
.venv/bin/python main.py doctor --deep   # 检查两个客户端是否就绪
.venv/bin/python main.py gui             # 启动桌面界面（推荐）
.venv/bin/python main.py run "任务描述"    # 命令行跑一个任务
```

## 3. 界面说明

### 3.1 顶部状态栏

- `● ChatGPT` / `● WorkBuddy`：连接状态与原因（如「not authenticated」）
- **刷新连接**：重新健康检查（浅检查，不消耗额度）
- **设置**：客户端路径、接入方式、工作目录、超时、重试、并发、主题、语言、费用上限、人工确认

### 3.2 任务输入区（左）

| 字段 | 说明 |
|---|---|
| 任务描述 | 必填，越具体越好 |
| 协作模式 | 规划—执行—审核 / 反向协作 / 双 AI 辩论 / 并行执行 |
| 参与 Agent | ChatGPT / WorkBuddy |
| 最大迭代次数 | 默认 3 |
| 审核阈值 | 默认 80（0–100） |
| 最大运行时间 | 分钟 |
| 附件 | 会复制到任务工作目录 `input/` |
| 需要人工确认 | 高风险操作（删除/外发/购买/系统设置）需弹窗批准 |
| 允许额外 API 费用 | **默认关闭**；开启后界面会显示橙色警告 |

### 3.3 双 AI 对话区

左栏 = ChatGPT（规划/分析/审核/修改指令），右栏 = WorkBuddy（执行过程/搜索/生成文件/修改结果）。

支持：Markdown 渲染、代码块、复制、按关键字搜索历史、长消息折叠/展开。
底部输入框可**手动插入指令**，会在下一轮提示词中以「用户补充指令」注入。

### 3.4 工作流状态图

`规划 → 执行 → 审核 → 修订 → 交付`，当前阶段高亮，显示每阶段状态、耗时与错误原因。

### 3.5 产物区

列出文件名、生成 Agent、轮次、大小、SHA-256、审查状态；双击打开文件。

### 3.6 控制按钮

| 按钮 | 作用 | 说明 |
|---|---|---|
| 开始任务 | 提交任务 | — |
| 暂停调度 | 暂停**本地**调度 | 不会中断远程 AI 正在生成的回答 |
| 继续 | 恢复调度 | — |
| 停止任务 | 结束工作流并尝试取消远程生成 | — |
| 重跑当前阶段 | 重做当前阶段 | — |
| 跳过当前阶段 | 跳过当前阶段 | — |
| 中断远程生成 | 取消当前轮次的远程生成 | 本地调度继续；随后按恢复策略处理（不盲目重提） |
| 强制结束 | 立即终止 | — |
| 保存状态 | 写入检查点 | — |
| 导出报告 | 导出 Markdown 报告并打开 | — |

不支持的控制能力会**禁用并说明原因**（如人工辅助适配器不支持取消）。

## 4. 常见任务

### 4.1 研究类任务（推荐流程）

1. 先用**小规模**任务验证闭环（避免不必要额度消耗）
2. 任务描述中明确：分类维度、交付格式、文件路径、验收标准
3. 阈值建议 75–85，最大迭代 3–5

示例：

```
搜索最近一年人工智能领域的重要研究论文，按照大语言模型、多模态模型、推理模型、
Agent、强化学习、世界模型、具身智能、AI 基础设施等方向进行分类，
生成详细研究综述（output/review.md）和文献数据库（output/literature.xlsx）。
每条文献必须包含标题、作者、年份、来源链接；无法核实的必须标注「未核实」。
```

### 4.2 反向协作（WorkBuddy 规划 / ChatGPT 执行）

在任务输入区把模式改为「反向协作」，或在 `config/settings.yaml` 的 `roles` 中调整。

### 4.3 双 AI 辩论

模式选「双 AI 辩论」，轮数由 `debate_rounds` 控制。
输出 `output/debate_summary.json`，包含：共识、分歧、已验证事实、未验证假设、
论证缺陷、综合结论、待研究问题。**双方一致不等于事实已验证**。

### 4.4 并行执行

模式选「并行执行」。若客户端不支持并发，会自动降级为串行并在事件中明确说明。

## 5. 命令行

```bash
main.py doctor [--deep] [--agents chatgpt workbuddy]
main.py run "<任务>" [--mode plan_execute_review|reverse|debate|parallel]
                    [--agents chatgpt workbuddy] [--max-iterations 3]
                    [--threshold 80] [--timeout 60]
main.py selftest                      # 用 Mock 跑完整流程（模拟，不接真实客户端）
main.py history [--limit 30]
main.py export <task_id> [--format markdown|json]
main.py resume <task_id>
main.py gui
```

## 6. 任务恢复

程序重启后：

```bash
main.py history                 # 找到未完成的任务 ID
main.py resume <task_id>        # 从检查点恢复
```

已发送但未收到结果的轮次会先尝试 `recover_turn`（Codex 侧读取本地 rollout 记录），
**不会盲目重新提交**。

## 7. 提示词模板

`prompts/` 下五个文件可直接编辑（界面「设置 → 打开提示词目录」）：

- `planner.md` / `executor.md` / `reviewer.md` / `synthesizer.md` / `debate.md`

也可用 `PromptLibrary.export_all()` / `import_all()` 导入导出。

## 8. 故障排查

| 现象 | 原因 | 处理 |
|---|---|---|
| `not authenticated` | WorkBuddy CLI 未登录 | 运行 `scripts/login_workbuddy_cli.sh` |
| ChatGPT 报 auth | ChatGPT.app 未登录 | 在 ChatGPT.app 中登录 |
| 审核一直不通过 | 阈值过高或交付物缺失 | 看「决策」事件里的 `missing` 列表 |
| 任务超时 | 单轮耗时过长 | 调大 `--timeout`，或降低 `reasoning_effort` |
| 检测到注入被拦截 | 某 Agent 输出含越权指令 | 查看日志与 `errors` 表，人工确认后再继续 |
| GUI 无法启动 | 缺少 PySide6 | `pip install -r requirements.txt` |
| 沙箱环境 `FileExistsError` | 宿主代理的 mkdir 不遵守 `exist_ok` | 已用 `core/fsutil.ensure_dir` 规避 |
