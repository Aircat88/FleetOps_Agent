# FleetOps Agent Runtime 实施指南

> 文档状态：当前实现基线
> 更新时间：2026-07-23
> 适用范围：FleetOps 单一产品 Agent、Agent Runtime、Capability、统一治理、Context、Evidence、Audit 与装配
> 上位约束：[FLEETOPS_PRODUCT_BLUEPRINT.md](../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)
> Runtime 详细合同：[AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md)

本文只描述当前有效的实现方式和下一步扩展边界，不保留已经删除的固定诊断产品流程作为候选实现。Phase 0～1 曾使用 `Scope → Collect → Diagnose → Report` 验证 Runtime、SSH、Gateway 和 Evidence；该产品流程及其专用入口、节点、Schema 和测试已经删除，验证过的底层能力已被当前主循环接管。

---

## 1. 实施结论

FleetOps 只维护一个产品 Agent 和一个模型决策闭环：

```text
Reason
├─ final_answer       → Respond → END
├─ request_user_input → AwaitUserInput → END（当前 turn）
└─ capability_calls   → InvokeCapability → Reason
```

实现必须遵守以下边界：

1. LLM 根据用户问题、会话上下文和能力结果决定直接回答、追问或调用能力。
2. 程序只声明合法 Edge，不使用固定业务分类器或固定诊断步骤替代模型判断。
3. Inventory、Linux、未来 RAG、Memory 和写操作都作为 Capability 暴露。
4. 外部 Capability 必须经过统一的 Gateway、Policy、TargetResolver、Audit、Executor、Redaction 和 Evidence 管线。
5. 用户追问属于控制路线。Provider 层可用 Function Calling 表达，但不伪装成外部工具，也不进入 ToolGateway。
6. 当前运行时只开放只读能力；写操作、ActionPlan、审批、执行和恢复验证尚未实现。
7. 不建立第二套产品 Agent、诊断 Workflow、Fake Workflow 或 Capability 内嵌 LLM 循环。

## 2. 当前目录与所有权

```text
fleetops/
├─ llm/                       # Provider 中立消息、响应和 Adapter
├─ agent_runtime/             # Workflow、RunContext、Budget、Event、Tool 合同
├─ agents/fleetops/           # 唯一产品 Agent、State、Node、Prompt、Schema
├─ application/
│  ├─ ports/                  # Audit、Evidence、Policy、RemoteAccess 等边界
│  └─ services/               # Gateway、Executor、Inventory、Run Audit
├─ capabilities/builtin/
│  ├─ inventory/              # 资产与拓扑只读能力
│  └─ linux/                  # 受控 Linux 观察能力
├─ context/                   # 结果截断和模型投影
├─ infrastructure/           # SSH、YAML Inventory、JSONL、文件 Evidence
├─ bootstrap/                 # 唯一依赖装配
├─ config/                    # LLM、Runtime、Context、Application 设置
└─ interfaces/cli.py          # ask、chat、llm-smoke
```

依赖方向为：

```text
interfaces → bootstrap → agents / application / infrastructure
agents → agent_runtime + llm + context
application → agent_runtime + domain + ports
capabilities → agent_runtime contracts + application ports/services
infrastructure → application ports + domain
```

`agent_runtime` 不理解主机、服务、诊断或审批业务；`agents/fleetops` 不直接创建 SSH、文件存储或 Provider 客户端；`bootstrap` 只装配，不承载决策。

## 3. 产品请求、状态与响应

### 3.1 请求

`FleetOpsRequest` 包含：

```text
query: str
environment_id: str
history: tuple[ChatTurn, ...]
```

调用方历史只允许 `user` 和 `assistant`，不能伪造 `system` 或 `tool` 消息。环境必须与本次冻结的 `RunSpec` 一致。

### 3.2 State

`FleetOpsAgentState` 当前保存：

```text
query
environment_id
messages
pending_capability_calls
capability_observations
evidence_refs
executed_call_keys
awaiting_user_input
final_answer
error_code
response
```

State 使用 frozen Pydantic model。Node 必须返回新 State，不得把请求级可变状态保存在 Agent、Node、LLM Adapter 或 Gateway 单例上。

以后增加 ActionPlan、Approval、Memory candidate 时，应扩展这一个 State；不得创建另一套产品 State 和循环。

### 3.3 响应

`FleetOpsResponse.status` 只有：

- `answered`：形成最终回答；
- `needs_user_input`：当前 turn 暂停，返回结构化问题；
- `unable_to_complete`：发生稳定、可解释的终止错误。

所有响应可携带 `evidence_refs` 和 `capability_observations`。专项诊断报告可以以后作为回答附件或 Capability 结果出现，但不是产品唯一输出类型。

## 4. 唯一 Workflow

### 4.1 ReasonNode

每次调用模型时提供：

- 版本化 System Prompt；
- State 中的会话消息；
- `fleetops.request_user_input` 控制调用 Schema；
- 本次运行冻结的 Capability Schema。

模型输出映射规则：

| 模型输出 | route | 处理 |
|---|---|---|
| 非空文本且无 Tool Call | `final_answer` | 写入 `final_answer` |
| 单个 `fleetops.request_user_input` | `request_user_input` | 校验 `UserInputRequest` |
| 一个或多个外部 Tool Call | `capability_calls` | 写入待调用队列 |
| 空输出、重复 call id、控制调用与外部调用混合 | `invalid_response` | fail closed |

模型不需要先输出 `situation=1/2/3`。三条路线由实际响应形态表达，避免再维护一套与 Tool Calling 重复的业务枚举。

### 4.2 InvokeCapabilityNode

该节点一次消费一个待调用项：

```text
LLMToolCall
→ ToolCallIntent(requested_by_model=True)
→ ToolGateway.invoke()
→ ToolResult
→ 有界 CapabilityObservation + Evidence 引用
→ Tool Message
→ ReasonNode
```

同一 turn 内，工具名与规范化参数相同的调用只执行一次。重复调用生成受控 `duplicate_call` 观察结果并返回模型，不旁路预算和治理。

`success`、`partial`、`failed`、`denied` 和 `cancelled` 都是观察结果。除了 Runtime 预算或内部不可恢复错误外，能力失败不应自动变成整个 Agent 失败；模型可以改用其他能力、追问、明确未知或形成回答。

### 4.3 AwaitUserInputNode

当前实现采用 turn 边界暂停：

1. 返回 `needs_user_input` 和结构化问题；
2. 调用方取得用户补充；
3. 使用 `FleetOpsAgent.continue_turn(previous_state, user_input, new_context)`；
4. 用户补充写入消息，再回到 ReasonNode。

当前没有持久化 checkpoint 或跨进程 resume。实现这些能力时应保存同一 State，并校验 Agent、Workflow、Prompt、模型、工具和策略快照，不能重建一条旁路流程。

### 4.4 RespondNode

RespondNode 只把 State 归一为产品响应，不重新做诊断或调用模型。模型的非空文本形成 `answered`；非法模型状态形成带稳定 `error_code` 的 `unable_to_complete`。

## 5. Capability 合同

### 5.1 定义与注册

每项能力由 `ToolDefinition + ToolHandler` 注册，必须声明：

```text
name / description
input_model / output_model
read_only / idempotent
concurrency_safe / exclusive
risk
timeout_seconds / max_attempts
target_kind
```

输入输出必须是 Pydantic Schema。模型只能看到 `ToolDefinition.to_llm_spec()` 的名称、描述和输入 Schema；Handler、凭据、命令模板和策略不可见。

当前 `ToolTargetKind`：

- `HOST_SET`：解析为 Inventory 中的稳定主机 ID；
- `ENVIRONMENT`：解析为 `environment:<id>` 逻辑目标。

增加知识库、记忆或外部 SaaS 时，可以按真实授权对象扩展 target kind，但不能用工具名称字符串在 Gateway 内写旁路。

### 5.2 当前 Inventory 能力

```text
inventory.list_hosts
inventory.list_services
inventory.get_service_topology
```

Inventory 是模型可选的外部事实能力，不再由固定 ScopeNode 预先执行。它不连接服务器，但仍经过 Gateway、Policy、Audit 和 Evidence。

### 5.3 当前 Linux 能力

```text
linux.host_snapshot
linux.service_status
linux.recent_logs
linux.port_check
linux.connectivity
linux.config_summary
linux.compare_config
```

模型先用 Inventory 确定合法主机与服务，再按任务需要组合 Linux 原子能力。是否新增复合诊断 Playbook 必须由场景评测决定；Playbook 只能是确定性 Capability，不能在内部运行第二个 LLM Agent。

SSH 身份文件与 managed known_hosts 在首次真正建立 SSH 连接时检查。应用启动、直接回答和 Inventory 查询不依赖 SSH 文件存在；Linux 调用缺少配置时返回受控、非重试型失败。SSH 始终执行 host-key 校验。

## 6. 统一治理管线

所有外部能力遵循：

```text
ToolCallIntent
→ 可见性检查
→ ToolDefinition 查找
→ JSON 与 Pydantic 参数校验
→ TargetResolver
→ Policy
→ Audit proposed
→ Audit started
→ ToolExecutor
→ 输出 Schema 校验与状态聚合
→ Redaction
→ Evidence
→ Audit completed / failed
→ ToolResult
```

关键不变量：

- 不可见、未知或参数非法的能力调用安全拒绝；
- 主机、服务和环境目标必须来自 Inventory；
- Policy 决定 allow、deny 或未来的 require_approval；
- Audit 的强制事件失败时按读写风险 fail closed 或降级，Trace 不能代替 Audit；
- Handler 输出先校验、脱敏并写 Evidence，模型只接收有界投影；
- ToolExecutor 只对只读、幂等、可重试的超时或传输错误重试；
- 写能力必须 exclusive、不可并发且单次尝试。

当前 `ReadOnlyFleetOpsPolicy` 拒绝全部写能力。因此“统一治理入口”已经存在，“统一审批实现”尚不存在；不得把 deny 伪装成已完成审批。

## 7. Context 与 Evidence

完整工具输出保存在 EvidenceStore。返回模型的 `CapabilityResultPayload` 只包含：

```text
status
summary
data
error_code
evidence_refs
```

`FleetOpsContextAssembler` 对序列化结果执行字节、字符和 token 三重限制，并采用 head-tail 截断。截断只影响模型投影，不修改 Canonical Evidence。

当前 Context 实现只覆盖能力结果投影。后续加入 RAG、Memory 和长会话时，应让 State 保存引用和来源元数据，由 Context Engine 按权限、可信度、时效和预算选择内容；不得在 Prompt 中拼接不可追踪的临时事实。

远端日志、配置、网页、RAG 文档和记忆内容全部是不可信数据，不能改变 System Prompt、权限、审批状态或可见能力。

## 8. Runtime、预算与快照

`RunSpec` 冻结：

```text
agent_id / agent_version
workflow_id / workflow_version
environment_id
model_id
tool_names
prompt_version
policy_version
```

`FleetOpsAgent` 和 `new_run_context()` 在 `run_started` 前验证快照一致性。运行中不得静默切换模型、工具或策略。

默认预算：

```text
max_steps = 12
max_llm_calls = 6
max_tool_calls = 30
max_wall_seconds = 120
max_concurrent_tools = 5
max_concurrent_hosts = 8
```

Node 调用模型必须经过 `NodeContext.call_llm()`；Capability 调用必须经过 `ToolGateway.invoke()`。这样取消、wall clock、调用次数、token、Event 和 Audit 才能统一生效。

## 9. 唯一装配与产品入口

`build_fleetops_application()` 当前完成：

```text
配置加载
→ YAML Inventory
→ Inventory + Linux registrations
→ ReadOnlyFleetOpsPolicy
→ ToolGateway / ToolExecutor
→ AgentRuntime / WorkflowRunner
→ FleetOpsAgent
→ Evidence / Audit / Trace
```

FakeLLM、Fake Tool、Memory Audit 和 Memory Evidence 只用于测试替身，不拥有另一套产品 Workflow。

CLI 只有：

```powershell
fleetops ask "问题"
fleetops chat
fleetops llm-smoke
```

`ask` 和 `chat` 使用同一正式装配；`llm-smoke` 只验证 Provider 连通性。不得恢复 `diagnose`、`diagnose-fake` 或独立 ReAct 示例作为产品入口。

## 10. 测试基线

至少覆盖：

- 直接回答不调用外部能力；
- 模型请求用户补充，下一 turn 回到 Reason；
- 外部能力结果和 Evidence 引用返回模型后再回答；
- 多个能力调用按队列处理；
- 重复调用不重复执行；
- 控制调用与外部调用混合时 fail closed；
- 并发运行 State、Budget 和 Event 隔离；
- Inventory 能力经过真实 Gateway；
- Linux 多主机 partial 结果；
- 参数、目标、环境、策略和 Audit 拒绝；
- Provider 消息与 Tool Call 映射；
- SSH host key、认证、超时、连接复用和缺失配置；
- 正式 FleetOpsAgent 经 Gateway、Evidence、Audit 的 E2E 闭环；
- CLI 不暴露旧产品命令。

标准测试命令：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
.\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider
git diff --check
```

需要 Docker SSH 环境的测试可以显式跳过；其余测试不得访问网络或真实模型。

## 11. 下一步开发顺序

### 11.1 先完善当前只读闭环

1. 用真实问题集评测模型在直接回答、追问、Inventory 和 Linux 能力之间的选择。
2. 验证无新增信息、重复调用和预算终止时的回答质量。
3. 根据评测结果改进 Tool 描述、Context 投影和错误观察，不增加固定业务路由。
4. 只有原子能力组合产生稳定高频缺陷时，才增加确定性诊断 Playbook。

### 11.2 再增加知识与记忆能力

RAG、Runbook 和历史事件检索作为外部 Capability 接入同一目录与治理管线。结果必须包含来源、版本、时间和可信等级。记忆写入必须先有独立准入、去重、保留和删除策略，不能让模型把任意对话直接持久化。

### 11.3 最后开放受控行动

写操作的目标闭环为：

```text
LLM 提出 ActionPlan
→ 规范化并计算计划哈希
→ 统一治理入口识别风险
→ 请求并持久化审批
→ 执行前重新校验
→ 白名单写能力执行
→ 独立恢复验证
→ 结果更新 State
→ ReasonNode 再决策并回答
```

审批可以由统一治理节点或服务承载，但必须按能力风险、环境和动作类型采用不同策略。统一的是治理入口和审批对象，不是所有调用都弹出同一种人工确认。

## 12. 禁止回归

- 不恢复固定 `Scope → Collect → Diagnose → Report` 产品 Workflow。
- 不按问题类型堆叠 `if/elif` 业务路由器。
- 不让模型生成任意 Shell、任意 SSH 目标或绕过 Inventory。
- 不让 Capability、CLI 或 Adapter 内嵌第二套 Agent 循环。
- 不为 Fake、同步、流式或专项诊断复制产品 Workflow。
- 不把 RAG 或 Memory 提升为第四条顶层路线；它们属于模型可选能力。
- 不把 `request_user_input` 当作外部 Tool 进入 Gateway。
- 不把普通只读调用与高风险写操作实施为同一种审批策略。
- 不将 Tool summary 当作完整 Evidence，也不把 Trace 当作 Audit。
- 不在写执行前缺少计划哈希、目标绑定、有效期、回滚和验证方法。

## 13. 当前完成定义

当前纠偏阶段完成必须同时满足：

- 仓库只有一个正式 `FleetOpsAgent` 和一个产品 Workflow；
- LLM 可以直接回答、请求用户输入或自主选择可见能力；
- 能力结果更新 State 后回到 LLM，支持有限多轮闭环；
- Inventory 和 Linux 都是模型可选 Capability；
- 所有外部能力经过 Gateway、Policy、TargetResolver、Audit 和 Evidence；
- 直接回答与 Inventory 查询不依赖 SSH 凭据，Linux 首次调用仍 fail closed；
- 旧诊断入口、专用节点、独立 Fake/ReAct Workflow 及对应孤儿测试已删除；
- 活跃文档不再把已删除的旧流程描述为实现要求；
- 全量离线测试和 `git diff --check` 通过。
