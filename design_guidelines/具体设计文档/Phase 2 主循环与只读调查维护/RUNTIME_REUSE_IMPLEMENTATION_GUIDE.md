# FleetOps Agent Runtime 实施指南

> 文档状态：已实现基线
> 更新时间：2026-07-26
> 适用范围：FleetOps 单一产品 Agent、Agent Runtime、ToolRuntime、Context、Evidence、Audit 与装配
> 上位约束：[FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)
> Runtime 详细合同：[AGENT_RUNTIME_ARCHITECTURE.md](../Phase%200～1%20基础能力维护/AGENT_RUNTIME_ARCHITECTURE.md)
> 动态命令合同：[DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md](DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md)

本文只描述唯一有效的目标实现和下一步扩展边界。FleetOps 不维护固定诊断产品流程；Runtime、SSH、安全治理和 Evidence 由统一模型决策主循环与 `ToolRuntime` 使用。

---

## 1. 实施结论

FleetOps 只维护一个产品 Agent 和一个模型决策闭环：

```text
Reason
├─ final_answer → Respond → END
└─ tool_calls   → InvokeTool
                  ├─ CONTINUE_REASONING → Reason
                  └─ AWAIT_USER_INPUT   → AwaitUserInput → END（当前 turn）
```

实现必须遵守以下边界：

1. LLM 根据用户问题、会话上下文和 Tool 结果决定直接回答或调用 Tool；需要追问时调用平级用户交互 Tool。
2. 程序只声明合法 Edge，不使用固定业务分类器或固定诊断步骤替代模型判断。
3. 环境背景、Linux、用户交互、未来 RAG、Memory 和写操作都作为平级 Tool 暴露。
4. 所有 Tool 必须经过统一的 Registry、`ToolRuntime`、结果协议和历史写入管线；目标解析、Policy、Executor、Redaction 与 Evidence 按 Tool 声明启用。
5. 用户追问由普通 Tool Calling 发起；`fleetops_request_user_input` 通过 `ToolOutcome.directive=AWAIT_USER_INPUT` 暂停当前 turn，`ReasonNode` 不做名称特判。
6. 当前运行时只开放只读能力；写操作、ActionPlan、审批、执行和恢复验证尚未实现。
7. 不建立第二套产品 Agent、诊断 Workflow、Fake Workflow 或 Tool 内嵌 LLM 循环。
8. 默认不注册按命令语义拆分的固定调查 Tool；通用只读调查由模型通过 `linux_execute_readonly_commands` 生成结构化命令计划，不能被人为写死的命令分支限制。
9. 所有模型可见 Tool 名必须为 `snake_case`，禁止 `.` 和 `-`。

## 2. 当前目录与所有权

```text
fleetops/
├─ llm/                       # Provider 中立消息、响应和 Adapter
├─ agent_runtime/             # Workflow、RunContext、Budget、Event、Tool 合同
├─ agents/fleetops/           # 唯一产品 Agent、State、Node、Prompt、Schema
├─ application/
│  ├─ ports/                  # Audit、Evidence、Policy、RemoteAccess 等边界
│  └─ services/               # Executor、Inventory、Run Audit
├─ tools/
│  ├─ core/                   # Tool 合同、Registry、Loader、ToolRuntime 与中间件
│  └─ builtin/                # 每个 Tool 一个独立入口文件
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
pending_tool_calls
tool_observations
evidence_refs
executed_call_keys
awaiting_user_input
final_answer
error_code
response
```

State 使用 frozen Pydantic model。Node 必须返回新 State，不得把请求级可变状态保存在 Agent、Node、LLM Adapter 或 `ToolRuntime` 单例上。

以后增加 ActionPlan、Approval、Memory candidate 时，应扩展这一个 State；不得创建另一套产品 State 和循环。

### 3.3 响应

`FleetOpsResponse.status` 只有：

- `answered`：形成最终回答；
- `needs_user_input`：当前 turn 暂停，返回结构化问题；
- `unable_to_complete`：发生稳定、可解释的终止错误。

所有响应可携带 `evidence_refs` 和 `tool_observations`。专项诊断报告可以以后作为回答附件或 Tool 结果出现，但不是产品唯一输出类型。

## 4. 唯一 Workflow

### 4.1 ReasonNode

每次调用模型时提供：

- 版本化 System Prompt；
- State 中的会话消息；
- 本次运行显式允许且冻结的 Tool Specs。

模型输出映射规则：

| 模型输出 | route | 处理 |
|---|---|---|
| 非空文本且无 Tool Call | `final_answer` | 写入 `final_answer` |
| 一个或多个 Tool Call | `tool_calls` | 写入 `pending_tool_calls` |
| 空输出、文本与 Tool Calls 同时作为终态、重复 call id | `invalid_response` | fail closed |

模型不需要先输出 `situation=1/2/3`。`ReasonNode` 只识别最终文本和 Tool Calls；继续推理或暂停会话由 Tool 的受信任 Outcome 决定。

### 4.2 InvokeToolNode

该节点一次消费一个待调用项：

```text
LLMToolCall
→ ToolCallIntent(requested_by_model=True)
→ ToolRuntime.invoke_many(pending_tool_calls)
→ ToolOutcome(ToolResult + ToolDirective)
→ 有界 ToolObservation + Evidence 引用
→ Tool Message
→ CONTINUE_REASONING：ReasonNode
→ AWAIT_USER_INPUT：AwaitUserInputNode
```

同一 turn 内，工具名与规范化参数相同的调用只执行一次。重复调用生成受控 `duplicate_call` 观察结果并返回模型，不旁路预算和治理。

`success`、`partial`、`failed`、`denied` 和 `cancelled` 都是业务/执行状态，与 Workflow Directive 分离。除了 Runtime 预算或内部不可恢复错误外，Tool 失败默认返回 `CONTINUE_REASONING`，让模型改用其他能力、追问、明确未知或形成回答。

每次 Tool 调用必须在状态转移前形成一对可追踪消息：assistant 消息保存 Tool 名、call id 和完整 arguments（动态命令场景包含每条 `argv`），tool 消息保存由 `FleetOpsContextAssembler` 生成的受控结果投影与 Directive。完整结果另存 Evidence。只保存“工具执行成功”而丢失调用参数或 stdout/stderr，视为闭环不成立。

可能返回非 `CONTINUE_REASONING` Directive 的 Tool 必须独占一次模型响应。`InvokeToolNode` 在任何 Handler 执行前对整批调用做预检；暂停 Tool 与其他调用混合时整批拒绝并把受控结果返回模型，禁止部分执行。

### 4.3 AwaitUserInputNode

当前实现采用 turn 边界暂停：

1. 返回 `needs_user_input` 和结构化问题；
2. 调用方取得用户补充；
3. 使用 `FleetOpsAgent.continue_turn(previous_state, user_input, new_context)`；
4. 用户补充写入消息，再回到 ReasonNode。

当前没有持久化 checkpoint 或跨进程 resume。实现这些能力时应保存同一 State，并校验 Agent、Workflow、Prompt、模型、工具和策略快照，不能重建一条旁路流程。

### 4.4 RespondNode

RespondNode 只把 State 归一为产品响应，不重新做诊断或调用模型。模型的非空文本形成 `answered`；非法模型状态形成带稳定 `error_code` 的 `unable_to_complete`。

## 5. Tool 合同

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
allowed_directives
```

输入输出必须是 Pydantic Schema。模型只能看到 `ToolDefinition.to_llm_spec()` 的名称、描述和输入 Schema；Handler、凭据和执行实现不可见。模型在调用前读取 Tool Description 与 JSON Schema，并把参数作为 Function Call arguments 输出；Provider Adapter、`ToolRuntime` 和 Pydantic Schema 负责解析，Tool Handler 负责执行。Tool 不在内部再次调用 LLM。

当前 `ToolTargetKind`：

- `HOST_SET`：解析为 Inventory 中的稳定主机 ID；
- `ENVIRONMENT`：解析为 `environment:<id>` 逻辑目标。
- `NONE`：本地控制 Tool，不需要伪造目标，也不运行 TargetResolver。

增加知识库、记忆或外部 SaaS 时，可以按真实授权对象扩展 target kind，但不能用工具名称字符串在 Runtime、Node 或 Workflow 中写旁路。

### 5.2 默认模型可见 Tool

```text
fleetops_request_user_input
fleetops_get_environment_context
linux_execute_readonly_commands
```

`fleetops_request_user_input` 使用 `target_kind=NONE` 且只允许 `AWAIT_USER_INPUT`；`fleetops_get_environment_context` 使用 `target_kind=ENVIRONMENT`，向模型返回可信主机 ID、连接元数据和服务拓扑；`linux_execute_readonly_commands` 使用 `target_kind=HOST_SET`，在精确目标上执行模型生成的结构化只读 `argv`。后两个 Tool 只允许 `CONTINUE_REASONING`。

模型首次缺少环境事实时调用环境背景 Tool，再根据返回的合法 `host_id` 生成不同目标所需的只读命令。动态命令是通用探索主路径。若以后新增复合诊断 Playbook，它只能是确定性 Tool，不能在内部运行第二个 LLM Agent。

动态命令调用不是“LLM 执行 Shell”。完整边界为：

```text
Tool Description + JSON Schema
→ LLMToolCall(arguments_json 中包含 target_ids / commands / argv)
→ ToolRuntime JSON/Pydantic 解析
→ Inventory 目标解析 + Policy + 高危命令二次拦截
→ Handler 构造 RemoteCommand(argv)
→ AsyncSSH 执行
→ stdout/stderr/exit_status/Evidence
→ role=tool 消息进入 State.messages
→ ReasonNode 再次调用 LLM
```

当前二次拦截拒绝 Shell/解释器、提权、文件修改、进程与服务控制、包管理、外联工具、Shell 操作符和敏感路径。它是保守的初步防线，不是对任意二进制“绝对只读”的数学证明；生产部署仍必须依赖低权限账号、文件系统/网络隔离、无秘密运行环境和后续审批策略。

SSH 身份文件与 managed known_hosts 在首次真正建立 SSH 连接时检查。应用启动、直接回答和 Inventory 查询不依赖 SSH 文件存在；Linux 调用缺少配置时返回受控、非重试型失败。SSH 始终执行 host-key 校验。

## 6. 统一治理管线

所有 Tool 遵循同一固定生命周期；外部治理中间件按定义启用：

```text
ToolCallIntent
→ 可见性检查
→ ToolDefinition 查找
→ JSON 与 Pydantic 参数校验
→ 整批 Preflight 与 Directive 规则校验
→ 按 target_kind 运行 TargetResolver
→ 按风险和副作用运行 Policy
→ Audit proposed
→ 需要执行时 Audit started + ToolExecutor
→ 本地 Tool Handler 或外部 Tool Handler
→ 输出 Schema 校验与状态聚合
→ 按声明运行 Redaction / Evidence
→ Audit completed / failed
→ ToolOutcome(ToolResult + ToolDirective)
```

关键不变量：

- 不可见、未知或参数非法的能力调用安全拒绝；
- 主机、服务和环境目标必须来自受信任环境背景和 Inventory；`NONE` 目标不得触发主机解析；
- Policy 决定 allow、deny 或未来的 require_approval；
- Audit 的强制事件失败时按读写风险 fail closed 或降级，Trace 不能代替 Audit；
- Handler 输出先校验、脱敏并写 Evidence，模型只接收有界投影；
- ToolExecutor 只对只读、幂等、可重试的超时或传输错误重试；
- 写能力必须 exclusive、不可并发且单次尝试。

当前 `ReadOnlyFleetOpsPolicy` 拒绝全部写能力。因此 `ToolRuntime` 已定义统一生命周期，审批 Directive 和写操作闭环尚未开放；不得把 deny 伪装成已完成审批。

## 7. Context 与 Evidence

完整工具输出保存在 EvidenceStore。返回模型的 `ToolResultPayload` 只包含：

```text
status
summary
data
error_code
evidence_refs
```

`FleetOpsContextAssembler` 对序列化结果执行字节、字符和 token 三重限制。超限时返回仍可被 `json.loads` 解析的有界 JSON 信封，保留 status、error_code、Evidence 引用、原始字节数和 head-tail 预览；不得直接切断 JSON。截断只影响模型投影，不修改 Canonical Evidence。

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

Node 调用模型必须经过 `NodeContext.call_llm()`；Tool 调用必须按完整模型响应批次经过 `ToolRuntime.invoke_many()`。这样暂停 Tool 独占预检、取消、wall clock、调用次数、token、Event 和 Audit 才能统一生效。

## 9. 唯一装配与产品入口

`build_fleetops_application()` 当前完成：

```text
配置加载
→ YAML Inventory
→ 显式 Agent Tool allowlist
→ ToolLoader + ToolRegistry
→ ReadOnlyFleetOpsPolicy
→ ToolRuntime / ToolExecutor
→ AgentRuntime / WorkflowRunner
→ FleetOpsAgent
→ Evidence / Audit / Trace
```

FakeLLM、Fake Tool、Memory Audit 和 Memory Evidence 只用于测试替身，不拥有另一套产品 Workflow。

CLI 只有一个正式入口：

```powershell
fleetops-console --environment demo
```

`fleetops-console` 使用正式 SessionService 和应用装配，同时承载多轮对话、调试观测和审批。不得恢复 `ask`、`chat`、`llm-smoke`、`diagnose`、`diagnose-fake` 或阶段性观测台作为第二个 CLI 入口。

## 10. 测试基线

至少覆盖：

- 直接回答不调用外部能力；
- 模型调用用户输入 Tool，Outcome 使会话暂停，下一 turn 回到 Reason；
- 外部能力结果和 Evidence 引用返回模型后再回答；
- 多个能力调用按队列处理；
- 重复调用不重复执行；
- 暂停 Tool 与普通 Tool 混合时在 Handler 执行前整批 fail closed；
- 并发运行 State、Budget 和 Event 隔离；
- 环境背景 Tool 经过真实 ToolRuntime；
- Linux 多主机 partial 结果；
- 参数、目标、环境、策略和 Audit 拒绝；
- Provider 消息与 Tool Call 映射；
- Tool 名仅含小写字母、数字和下划线；
- Inventory Tool Call/Result 进入历史后，模型才能生成依赖真实 host_id 的动态命令调用；
- 动态命令 arguments、stdout/stderr、exit status 和 Evidence 进入下一次模型请求；
- 高危 argv 被 Schema 拒绝，不到达 AsyncSSH；不同目标可以执行不同 argv；
- SSH host key、认证、超时、连接复用和缺失配置；
- 正式 FleetOpsAgent 经 ToolRuntime、Evidence、Audit 的 E2E 闭环；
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

1. 按 [REAL_LLM_DYNAMIC_COMMAND_TEST_PLAN.md](REAL_LLM_DYNAMIC_COMMAND_TEST_PLAN.md) 先验证 `Environment Context → 动态命令 → 回执 → 最终回答` 的真实模型闭环。
2. 验证无新增信息、重复调用和预算终止时的回答质量。
3. 根据评测结果改进 Tool 描述、Context 投影和错误观察，不增加固定业务路由。
4. 只有原子能力组合产生稳定高频缺陷时，才增加确定性诊断 Playbook。

### 11.2 再增加知识与记忆能力

RAG、Runbook 和历史事件检索作为普通 Tool 接入同一目录、Registry 和 ToolRuntime。结果必须包含来源、版本、时间和可信等级。记忆写入必须先有独立准入、去重、保留和删除策略，不能让模型把任意对话直接持久化。

### 11.3 最后开放受控行动

写操作的目标闭环为：

```text
LLM 提出 ActionPlan
→ 规范化并计算计划哈希
→ 统一治理入口识别风险
→ 请求并持久化审批
→ 执行前重新校验
→ 通用受控执行面严格执行已冻结命令
→ 独立恢复验证
→ 结果更新 State
→ ReasonNode 再决策并回答
```

具体写命令必须由 LLM 在审批前生成并进入 ActionPlan；不得把服务重启等业务动作预制成内部写死实现的 Tool。审批可以由统一治理节点或服务承载，但必须按能力风险、环境和动作类型采用不同策略。统一的是治理入口和审批对象，不是所有调用都弹出同一种人工确认。

## 12. 禁止回归

- 不恢复固定 `Scope → Collect → Diagnose → Report` 产品 Workflow。
- 不按问题类型堆叠 `if/elif` 业务路由器。
- 不向模型暴露 SSH 连接、任意目标或绕过 Inventory/Policy 的执行入口；允许模型通过通用命令 Tool 生成结构化 `argv`，并在 Phase 3 通过解析、冻结和审批的受控 Shell 命令文本保留操作规划能力。
- 不让 Tool、CLI 或 Adapter 内嵌第二套 Agent 循环。
- 不为 Fake、同步、流式或专项诊断复制产品 Workflow。
- 不把 RAG 或 Memory 提升为第四条顶层路线；它们属于模型可选能力。
- 不在 `ReasonNode`、`InvokeToolNode` 或 Workflow 中按具体 Tool 名称选择 Edge。
- 不让任何模型 Tool 绕过 `ToolRuntime`；用户交互 Tool 与远端执行 Tool 使用同一生命周期协议。
- 不把普通只读调用与高风险写操作实施为同一种审批策略。
- 不将 Tool summary 当作完整 Evidence，也不把 Trace 当作 Audit。
- 不在写执行前缺少计划哈希、目标绑定、有效期、回滚和验证方法。

## 13. 当前完成定义

当前纠偏阶段完成必须同时满足：

- 仓库只有一个正式 `FleetOpsAgent` 和一个产品 Workflow；
- LLM 可以直接回答、请求用户输入或自主选择可见能力；
- 能力结果更新 State 后回到 LLM，支持有限多轮闭环；
- 默认只暴露用户输入、环境背景、动态只读命令和本地计算器四个 Tool；
- 所有 Tool 经过 Registry、ToolRuntime、Outcome 校验和历史协议，外部 Tool 再经过 Policy、TargetResolver、Audit 和 Evidence；
- 直接回答与环境背景查询不依赖 SSH 凭据，Linux 首次调用仍 fail closed；
- 旧诊断入口、专用节点、独立 Fake/ReAct Workflow 及对应孤儿测试已删除；
- 活跃文档不再把已删除的旧流程描述为实现要求；
- 全量离线测试和 `git diff --check` 通过。
