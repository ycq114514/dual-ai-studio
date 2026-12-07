# 示例工作流

## 示例 1：小规模验证（推荐第一次运行）

**任务描述**

```
写一份关于「检索增强生成（RAG）」的 600 字中文简述，保存为 output/rag_brief.md，
内容必须包含：定义、核心流程、3 个典型应用场景、2 条已知局限。
```

**参数**：模式 = 规划—执行—审核；Agent = ChatGPT + WorkBuddy；最大迭代 3；阈值 80；超时 30 分钟。

**预期过程**

```
[CONNECTING] 两个客户端健康检查
[PLAN]       ChatGPT 产出计划 + ## 验收条件        → research/plan_v0.md
[EXECUTE]    WorkBuddy 在工作目录内写文件            → output/rag_brief.md
[REVIEW]     ChatGPT 返回结构化 JSON（Schema 校验）
[VERIFY]     独立验收：确认 output/ 下文件真实存在
[DECISION]   满足全部条件 → deliver
[DELIVER]    汇总者输出 final_summary.md
[COMPLETED]
```

**预期产物**

```
workspaces/task_<id>/
├── research/plan_v0.md
├── intermediate/execution_report_v0.md
├── review/review_v0.json
├── output/rag_brief.md
├── output/final_summary.md
└── output/report_<task_id>.md      # 导出的完整报告
```

**若审核不通过**：自动进入 `REVISING`，把 `required_changes` + `next_instruction`
+ 程序判定的缺口（如「output/ 目录下没有交付文件」）交给执行者重做，轮次 +1。

---

## 示例 2：反向协作（WorkBuddy 规划 / ChatGPT 执行）

模式选「反向协作」，或 `config/settings.yaml`：

```yaml
roles:
  planner: workbuddy
  executor: chatgpt
  reviewer: workbuddy
  synthesizer: workbuddy
```

此时 ChatGPT 执行者会使用 `sandbox: workspace-write`（仅限任务工作目录）。

---

## 示例 3：双 AI 辩论

**任务描述**

```
围绕「大模型是否应当在 2026 年内全面替代传统搜索」进行辩论。
要求：给出可核查依据，明确区分事实与推断，指出对方论证缺陷。
```

参数：模式 = 双 AI 辩论；`debate_rounds: 3`。

**产物**：`output/debate_summary.json`

```json
{
  "consensus": ["..."],
  "disagreements": ["..."],
  "verified_facts": ["..."],
  "unverified_assumptions": ["..."],
  "argument_flaws": ["..."],
  "conclusion": "...",
  "open_questions": ["..."]
}
```

> 程序与提示词都强制：**双方达成一致 ≠ 事实已验证**。

---

## 示例 4：并行执行 + 比较

模式 = 并行执行。同一任务同时交给两个 AI（若客户端不支持并发则自动降级串行，
并在事件中说明），随后由审核者输出 `output/comparison.json`：

```json
{
  "correctness": "...", "completeness": "...", "rigor": "...",
  "timeliness": "...", "citations": "...", "efficiency": "...",
  "differences": ["..."], "winner": "...", "reason": "..."
}
```

再由汇总者产出 `output/final_summary.md`。

---

## 示例 5：最终验收场景（大型研究任务）

**任务描述**

```
搜索最近一年人工智能领域的重要研究论文，按照大语言模型、多模态模型、推理模型、
Agent、强化学习、世界模型、具身智能、AI 基础设施等方向进行分类，
生成详细研究综述和文献数据库。
```

**建议**：先完成示例 1 的小规模闭环，再执行本任务；阈值 80，最大迭代 5，超时 180 分钟。

**预期流程**

1. ChatGPT 生成研究计划与验收标准（`research/plan_v0.md`）
2. 程序把计划交给 WorkBuddy
3. WorkBuddy 检索、阅读、整理并生成 `output/review.md` + `output/literature.xlsx`
4. 程序登记产物（SHA-256、生成方、轮次）
5. ChatGPT 审核（引用可核验性、覆盖完整性、分类正确性）
6. 不通过 → 修改意见自动交给 WorkBuddy → 修订 → 再审核
7. 满足验收条件或达到终止条件 → 输出全部成果与 `report_<task_id>.md`

---

## 示例 6：人工辅助（当某个客户端无法自动化时）

把 `config/agents.yaml` 中 `workbuddy.adapter` 改为 `manual`：

```yaml
workbuddy:
  type: workbuddy
  adapter: manual
```

运行时程序会：
1. 把提示词写入 `workspaces/<task>/manual/turn_<ts>.prompt.md`
2. GUI 弹窗显示提示词，要求你把该客户端的回答粘贴回来
3. 你粘贴后流程继续（其余环节仍然自动）

> 人工辅助适配器**不会**被伪装成真实自动化接入；其结果在元数据中标记 `manual: true`。
