# FleetOps Tool 能力边界清单与 ADR 索引

默认 Tool 只表达稳定协议、权威事实源或独立治理边界。修改 `config/agents/fleetops.yaml` 前，必须同步本清单；新增 Tool 还必须从 [ADR 模板](TOOL_ADR_TEMPLATE.md) 建立决策记录并加入索引。

| Tool | 能力边界 | Protocol | Effect mode | Authority owner | ADR |
|---|---|---|---|---|---|
| `update_task_record` | Session 语义任务记录 | internal | static | session store | 既有核心能力 |
| `fleetops_request_user_input` | 持久用户交互 | internal | static | interaction service | 既有核心能力 |
| `fleetops_get_environment_context` | 权威 Inventory 事实 | inventory | static | inventory repository | 既有核心能力 |
| `linux_execute_readonly_commands` | 远端 direct argv 读取 | shell argv | static | remote access | 既有核心能力 |
| `calculator_calculate_expression` | 确定性纯计算 | internal | static | calculator evaluator | [ADR-0001](adr/ADR-0001-calculator-retention.md) |
| `linux_execute_controlled_commands` | 远端受控变更与验证 | controlled shell | static | controlled execution | 既有核心能力 |
| `local_execute_command` | 本机 PowerShell 进程与调用级治理 | local shell | dynamic | local execution runtime | 既有核心能力，Phase 6.2 修正 |
| `read_file` / `list_files` / `search_text` | Workspace 受限读取 | internal | static | workspace port | 既有核心能力 |
| `read_skill` | 已冻结 Run 内的外部 Skill 正文与 `references/` 只读渐进披露；不暴露本机路径、不执行脚本 | internal | static | skill service + Run snapshot | Phase 8.1 静态可信 Tool |
| `create_file` / `edit_file` / `apply_patch` | Workspace 原子写入 | internal | static | workspace port | 既有核心能力 |
| `sftp_upload` / `sftp_download` | 受管主机文件传输 | internal | static | remote access | 既有核心能力 |
| `web_fetch` | HTTP 获取与 SSRF/大小边界 | internal | static | web port | 既有核心能力 |

## 准入规则

新增 ADR 必须回答：能力边界；protocol/authority/effect owner；现有 Tool 组合为何不足；至少两个同类名词替换的反事实；Skill/description/Adapter/Policy 为何不足；默认可见性；至少三个不同任务；删除或合并触发条件。

若缺少的只是领域知识、供应商实现或低风险分类体验，不得新增默认 Tool。
