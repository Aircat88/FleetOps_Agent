# FleetOps Tool 能力边界清单与 ADR 索引

默认 Tool 只表达稳定协议、权威事实源或独立治理边界。修改 `config/agents/fleetops.yaml` 前，必须同步本清单；新增 Tool 还必须从 [ADR 模板](TOOL_ADR_TEMPLATE.md) 建立决策记录并加入索引。

| Tool | 能力边界 | Protocol | Effect mode | Authority owner | ADR |
|---|---|---|---|---|---|
| `update_task_record` | Session 语义任务记录 | internal | static | session store | 既有核心能力 |
| `fleetops_request_user_input` | 持久用户交互 | internal | static | interaction service | 既有核心能力 |
| `linux_execute_readonly_commands` | 已冻结受管服务器范围内的远端 direct argv 只读检查 | shell argv | static | remote access + RemoteScopeContext | [ADR-0002](adr/ADR-0002-phase10-readonly-tool-parity.md) |
| `calculator_calculate_expression` | 确定性纯计算 | internal | static | calculator evaluator | [ADR-0001](adr/ADR-0001-calculator-retention.md) |
| `local_execute_command` | 本机 PowerShell 进程与调用级治理 | local shell | dynamic | local execution runtime | 既有核心能力，Phase 6.2 修正 |
| `local_execute_readonly_commands` | 结构化本机只读检查 | local shell | static | local execution runtime | [ADR-0002](adr/ADR-0002-phase10-readonly-tool-parity.md) |
| `run_verification` | 工作区声明式验证命令 | verification catalog | static | verification catalog + local execution runtime | [ADR-0002](adr/ADR-0002-phase10-readonly-tool-parity.md) |
| `lsp_query` | 已启动语言服务的代码智能查询 | LSP JSON-RPC | static | LSP manager | [ADR-0002](adr/ADR-0002-phase10-readonly-tool-parity.md) |
| `read_file` / `list_files` / `search_text` | Workspace 受限读取 | internal | static | workspace port | 既有核心能力 |
| `read_skill` | 已冻结 Run 内的外部 Skill 正文与 `references/` 只读渐进披露；不暴露本机路径、不执行脚本 | internal | static | skill service + Run snapshot | Phase 8.1 静态可信 Tool |
| `create_file` / `edit_file` / `apply_patch` | Workspace 原子写入 | internal | static | workspace port | 既有核心能力 |
| `web_fetch` | HTTP 获取与 SSRF/大小边界 | internal | static | web port | 既有核心能力 |
| `web_search` | 外部搜索提供方的结果检索与可审计来源 | search provider | static | search adapter + secure credential store | [ADR-0002](adr/ADR-0002-phase10-readonly-tool-parity.md) |

阶段 10 的产品运行时不再提供 Inventory、远端受控写命令或 SFTP Tool；远端访问仅可通过受管服务器、显式信任和冻结范围进行只读 SSH 检查。

## 准入规则

新增 ADR 必须回答：能力边界；protocol/authority/effect owner；现有 Tool 组合为何不足；至少两个同类名词替换的反事实；Skill/description/Adapter/Policy 为何不足；默认可见性；至少三个不同任务；删除或合并触发条件。

若缺少的只是领域知识、供应商实现或低风险分类体验，不得新增默认 Tool。
