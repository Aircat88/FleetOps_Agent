# FleetOps Phase 2.5 技术流程与架构对齐评审

> 评审边界：Phase 3 受控写操作开始之前  
> 文档基线：2026-07-26 Phase 2.5 完成状态
> 实施状态：统一 ToolRuntime、四个默认 Tool、Session/CAS、真实模型与真实容器 SSH 闭环均已完成验收

## 结论

FleetOps 的正确主干是“模型自由决策 + 程序确定性治理”，而不是固定诊断编排。Phase 2.5 的唯一目标调用链为：

```text
SessionService
→ FleetOpsAgent / 单一 Workflow
→ ReasonNode：最终文本或 Tool Calls
→ InvokeToolNode
→ ToolRuntime：统一生命周期与按需治理
→ ToolOutcome：ToolResult + ToolDirective
→ Tool Call / Result 写入 State
→ CONTINUE_REASONING 或 AWAIT_USER_INPUT
```

默认只向模型暴露四个 Tool：

```text
fleetops_request_user_input
fleetops_get_environment_context
linux_execute_readonly_commands
calculator_calculate_expression
```

这四个 Tool 平级进入同一个 Registry、Invoke 节点和 ToolRuntime。差异由 `target_kind`、`allowed_directives`、输入/输出 Schema 和治理中间件声明，不允许 Agent、Node、Workflow 或 Runtime 按具体 Tool 名称选择分支。计算器是不依赖目标和远程访问的本地只读 Tool，用于验证新增 Tool 只需独立文件与 allowlist 注册即可进入完整闭环。

准确的阶段判断是：Phase 0～2 已验证单 Agent、真实 SSH、Evidence、Audit 和动态结构化命令的基础能力；Phase 2.5 已完成 Session/CAS、统一 ToolRuntime、四个默认 Tool、Directive 与多轮 Tool Call 收口，并通过真实模型和真实容器 SSH 验收。知识与记忆属于 MVP 后增强；受控写操作属于当前 Phase 3。

## 技术流程图

```mermaid
flowchart TD
    A["用户问题<br/>CLI ask / chat"] --> SS["FleetOpsSessionService<br/>session_id · revision/CAS<br/>actor/environment · InMemorySessionRepository"]
    SS --> AG["FleetOpsAgent<br/>无会话实例状态"]
    AG --> RT["AgentRuntime + WorkflowRunner<br/>单一 WorkflowDefinition"]
    RT --> R["ReasonNode + LLM<br/>System Prompt + State 投影<br/>LLMRequest.tools"]

    R -->|"非空文本且无 Tool Call"| RESP["RespondNode<br/>answered"]
    RESP --> OUT["CLI / 调用方输出"]

    R -->|"一个或多个 Tool Calls"| INVOKE["InvokeToolNode<br/>LLMToolCall → ToolCallIntent"]
    INVOKE --> TR

    subgraph RUNTIME["ToolRuntime：所有模型 Tool 的统一生命周期入口"]
      direction LR
      TR["Registry Resolve<br/>RunSpec Visibility"] --> SCHEMA["JSON + Pydantic Schema"]
      SCHEMA --> PREFLIGHT["整批 Preflight<br/>暂停 Tool 独占 · 预算"]
      PREFLIGHT --> MW["按 ToolDefinition 启用中间件<br/>Environment · Target · Policy<br/>Executor · Redaction · Evidence"]
      MW --> HANDLER["受信任 Tool Handler"]
      HANDLER --> VALIDATE["Output / Directive / Payload 校验"]
      VALIDATE --> AUDIT["Audit + ToolOutcome"]
    end

    AUDIT --> HIST["更新 FleetOpsAgentState<br/>assistant Tool Call + role=tool Result<br/>tool_observations · evidence_refs"]
    HIST -->|"CONTINUE_REASONING"| R
    HIST -->|"AWAIT_USER_INPUT"| AWAIT["AwaitUserInputNode<br/>needs_user_input"]
    AWAIT --> PAUSE["当前 Run 结束<br/>Session = awaiting_user_input"]
    PAUSE --> USER["用户补充 + expected_revision"]
    USER --> CAS["Session CAS<br/>新 RunContext / 新 run_id"]
    CAS --> UPDATE["追加 user message<br/>恢复同一 Agent State"]
    UPDATE --> R

    RC["RunContext 横切约束<br/>step/LLM/Tool/wall/token 预算<br/>cancellation · RuntimeEvent · RunAudit"] -.-> RT
    RC -.-> TR
```

## 业务节点到技术实现的映射

| 业务行为 | 技术实现 | Phase 2.5 状态 |
|---|---|---|
| 用户问题 | `FleetOpsRequest` + SessionService + CLI `ask/chat` | 已完成；外部事件入口不属于 Phase 2.5 |
| LLM 分析上下文 | `ReasonNode` 构造只读 Model Projection，并携带显式允许的 `LLMRequest.tools` | 已完成；更长会话的精细预算属于 MVP 后优化 |
| 无需外部信息 | 非空文本且无 Tool Call，进入 `RespondNode` | 已完成 |
| 请求用户补充 | 模型调用 `fleetops_request_user_input`，Handler 返回 `success + AWAIT_USER_INPUT` | 已完成 |
| 用户补充 | Session revision/CAS 抢占后创建新 Run，先追加 user message | 已完成 |
| 获取系统背景 | `fleetops_get_environment_context` 返回可信环境、host ID、地址、端口、角色和服务拓扑 | 已完成 |
| 执行只读调查 | `linux_execute_readonly_commands` 接收模型生成的结构化 `argv`，Tool 执行 SSH | 已完成并接入唯一 ToolRuntime |
| 本地计算 | `calculator_calculate_expression` 安全解析算术表达式，不访问远端 | 已完成，用于验证 Tool 插件闭环 |
| 知识与记忆 | 后续以普通 Tool 接入 Registry 和 ToolRuntime | MVP 后 |
| 行动执行 | 后续扩展 ActionPlan、审批、canary、恢复验证和新 Directive | Phase 3 |
| 统一安全治理 | ToolRuntime 固定管线 + 按定义启用的治理中间件 | 已完成 |
| 受控结果回环 | `ToolOutcome → State/history → Context → ReasonNode` | 已完成端到端验收 |

## 关键架构判断

### 1. LLM 决策权与程序治理权分离

模型负责判断是否需要事实、选择 Tool、生成结构化命令和判断证据是否足够。程序负责可见性、Schema、目标、风险、权限、执行、证据、审计、预算和合法状态迁移。

`linux_execute_readonly_commands` 保留模型生成海量调查命令的能力，但只接收结构化 `argv`。SSH 连接、命令执行、高危拦截和回执归一全部由 Tool 与治理中间件完成。

### 2. ToolResult 与 ToolDirective 分离

业务/执行状态不能暗含 Workflow 方向：

```text
success + CONTINUE_REASONING
partial + CONTINUE_REASONING
denied + CONTINUE_REASONING
failed + CONTINUE_REASONING
success + AWAIT_USER_INPUT
```

高危命令被拒绝后，拒绝结果必须写入历史并返回模型调整；合法用户追问才暂停会话。Directive 只能由受信任 Handler 产生，模型参数不能直接提交 Directive。

### 3. 暂停 Tool 必须独占调用批次

只要 ToolDefinition 允许非 `CONTINUE_REASONING` Directive，该 Tool 就可能暂停当前 turn。一次模型响应中若同时出现暂停 Tool 和普通 Tool，ToolRuntime 必须在任何 Handler 执行前整体拒绝，避免先产生外部效果再进入等待状态。

### 4. 所有 Tool 平级，但中间件按需启用

统一入口不是让所有 Tool 假装有主机目标：

| Tool | target_kind | allowed_directives | 关键中间件 |
|---|---|---|---|
| `fleetops_request_user_input` | `NONE` | `AWAIT_USER_INPUT` | Registry、Schema、Budget、Event、Outcome、Audit |
| `fleetops_get_environment_context` | `ENVIRONMENT` | `CONTINUE_REASONING` | Environment、Audit、可选 Evidence |
| `linux_execute_readonly_commands` | `HOST_SET` | `CONTINUE_REASONING` | TargetResolver、Policy、CommandPolicy、Executor、Redaction、Evidence、Audit |

ToolRuntime 统一生命周期，ToolDefinition 控制权限与治理范围，因此不会因支持本地控制 Tool 而自动扩大机器访问权限。

### 5. State、Context 与 Evidence 分工

State 保存真实消息协议、Tool Observation、Evidence 引用和等待状态；Context 是从 State/Evidence 构造的只读模型投影；完整脱敏结果保存在 EvidenceStore。截断和 Provider 消息修复只能改变投影，不能反写事实源。

每次 Tool 调用进入下一状态前必须保留：

```text
assistant: tool_name + call_id + arguments_json
tool: call_id + status + summary + data/error + evidence_refs + directive
```

## Phase 3 前已完成的收口

1. 建立 `fleetops/tools/core` 的唯一合同来源：Definition、Result、Directive、Outcome、Registry、Loader、Runtime 和中间件。
2. 建立每 Tool 一个独立文件，并通过显式 allowlist 按名称加载；当前四个默认 Tool 均遵循此规则，禁止扫描目录后自动开放。该规则只约束插件组织，不允许被解释为“每个业务动作一个 Tool”。
3. `ReasonNode` 只处理最终文本和 Tool Calls，不创建用户输入 Tool Spec，也不识别具体 Tool 名称。
4. `InvokeToolNode` 成为唯一调用节点，所有 Tool 均进入 ToolRuntime。
5. `pending_tool_calls`、Tool Observation 和 role=tool 历史协议统一命名与实现。
6. 接通 Tool Result 有界投影和 Tool 消息协议自愈；更长 Session 的精细窗口选择属于 MVP 后优化。
7. 明确 CLI `ask` 的单次进程语义；持续会话使用长生命周期 `chat` 或未来服务入口。
8. 保持动态命令确定性防御、低权限 SSH、host-key 校验、Audit/Evidence 和敏感信息测试。
9. 建立暂停 Tool 独占批次、未知 Tool、高危命令和核心 Outcome 不变量的 fail-closed 验证；更完整的故障注入矩阵属于 MVP 后优化。
10. 已用真实模型和真实容器 SSH 验证 `Environment Context → Command → Result → Answer`、用户追问恢复、连续会话与计算器 Tool 调用。

## Phase 3 之后的扩展规则

确实出现新的协议、数据来源或信任边界，并且使用已有 Directive 时，新 Tool（例如未来 `grillme`）只新增一个 Tool 文件并在 allowlist 增加名称，不修改 Agent、Node、Workflow 或 ToolRuntime。若现有通用 Shell、SQL 或 API 能力已经可以承载操作，则复用该能力并调整声明式 Policy，不为业务动作另建 Tool。

新增全新系统状态转移（例如 `AWAIT_APPROVAL`、`HANDOFF`、`STOP`）不是普通插件改动，必须同时定义：

- 类型化 Payload 与不变量；
- Agent State 和产品响应；
- Workflow Edge 与恢复协议；
- Session 行为、Audit 和端到端测试。

Phase 3 的写操作继续复用 SessionService、InvokeToolNode 和 ToolRuntime，不建立审批专用主循环。状态未知的动作不得自动重放。

## 最终判断

产品方向仍然对齐：模型拥有目标理解、调查路径、操作方式和具体命令的规划自由，程序拥有环境、身份、目标、权限、风险、执行范围和状态迁移治理权。新的 ToolRuntime 结构比按名称特殊处理控制 Tool 更一致，也为环境、知识、交互和未来通用行动能力提供同一扩展面。

Phase 2.5 与 Phase 3 前 ToolRuntime 插件化收口已经完成，可以进入 Phase 3。Phase 3 的 ActionPlan、审批、canary、写操作执行和恢复验证仍需按受控执行合同实现。
