# 后续开发建议（路线图）

## P0 — 完成真实闭环（最高优先）

1. **WorkBuddy CLI 登录后跑通端到端**
   - `bash scripts/login_workbuddy_cli.sh` → `bash scripts/verify_workbuddy_cli.sh`
   - `.venv/bin/python scripts/probe_agents.py both`
   - `.venv/bin/python main.py run "<小任务>"`（双 AI 全流程）
   - 验证项：三轮以上自动问答、审核不通过自动修订、文件在两侧之间传递、停止后不再提交、重启后恢复

2. **补齐真实客户端测试报告**
   - 记录每轮的 token 用量、耗时、审核得分、产物哈希

3. **CDP 方式实测**（若 CLI 不可用时的备选）
   - `bash scripts/launch_workbuddy_debug.sh 9333`
   - `python scripts/probe_workbuddy_cdp.py 9333` → 把 landmarks 写回 `config/agents.yaml`
   - 补齐 `message_item` 选择器，验证流式/完成判定

## P1 — 稳定性与体验

4. **执行轮耗时优化**
   - 为 Codex 执行轮提供「轻量配置」选项（`--ignore-user-config` 或精简 MCP），
     避免每轮 18.6k token 固定开销与插件启动延迟
   - 支持按角色选择不同模型/推理强度（`role_options` 已有骨架）

5. **WorkBuddy CLI 的轮次恢复**
   - 仿照 Codex 的 `recover_turn`，读取 `~/.codebuddy/sessions` 判断已提交轮次是否完成

6. **断点续跑增强**
   - 当前 `resume` 会重新走完整流程；应支持「从最后一个成功阶段继续」，
     复用已生成的 plan / execution / review

7. **上下文压缩落地**
   - 目前摘要函数已实现但未在长任务中启用；建议超过 N 轮后自动切换为摘要 + 关键文件

8. **GUI 打磨**
   - 产物预览（PDF/DOCX/XLSX 内嵌预览）
   - 消息内搜索高亮、导出对话
   - 任务模板库（研究综述、竞品分析、代码审查）

## P2 — 能力扩展

9. **更多 Agent**
   - 注册表已就绪：`agents/registry.py` 增加 `claude` / `gemini` / `deepseek` / `qwen` 工厂即可
   - 注意：这些通常需要付费 API Key，默认应被 `assert_adapter_allowed` 拒绝

10. **可视化工作流编辑器**
    - 当前自定义工作流靠 YAML；可参考 LangGraph / Dify / n8n 做节点式编辑器，
      底层复用现有 `WorkflowEngine` 的阶段与安全机制

11. **WorkBuddy `--serve` / `--acp` 接入**
    - 官方 CLI 还支持 REST/SSE 服务与 ACP 协议，可替代子进程模式，
      获得更低的延迟与更稳定的事件流

12. **多模态与附件**
    - Codex 支持 `-i <image>`；可扩展为「截图/图表作为附件」
    - 大文件分块摘要后再入上下文

## P3 — 工程化

13. **打包与分发**
    - 完成 `scripts/build_app.sh` 实测；申请 Apple 开发者证书做签名与公证
    - 提供 DMG 与卸载脚本

14. **可观测性**
    - 成本看板（按任务/Agent/阶段统计 token 与时长）
    - 结构化日志导出到文件（已实现 `logs/app.jsonl`）

15. **更强的事实核查**
    - 审核阶段增加「引用可核验性」工具调用（DOI/arXiv 解析）
    - 引入第三个「裁判」Agent 做交叉验证

## 不建议做的方向

- ❌ 逆向私有认证协议、读取会话凭证、使用私有 IPC/内部端口
- ❌ 绕过验证码、访问控制或平台条款
- ❌ 默认依赖付费 API（违背「优先复用现有订阅」）
- ❌ 关闭 Gatekeeper 或降低系统安全性
