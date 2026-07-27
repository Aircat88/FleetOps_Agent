# FleetOps Agent Runtime 架构设计

> 文档状态：产品方向纠偏后的 Runtime 基线
> 约束：单人、约两个月、模块化单体  
> 目标：支撑 FleetOps 单一受治理 Agent 主循环，不开发通用 Agent 算法库

产品范围、阶段和完成定义见 [FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)；稳定工程原则见 [DESIGN.md](../../顶层设计/DESIGN.md)；参考源码取舍见 [HELLOAGENTS_REFERENCE_GUIDE.md](HELLOAGENTS_REFERENCE_GUIDE.md)。本文只维护 Runtime 的模块、接口、控制流和安全边界，不重复产品卖点、路线图或参考项目分析。

## 1. 目标与非目标

### 1.1 目标

- 厂商模型协议、Agent 工作流、工具治理、领域用例和基础设施分层。
- 同一运行的状态、预算、事件和配置快照彼此隔离。
- 模型自主决定直接回答或提出 Tool Calls；请求用户补充由平级交互 Tool 表达，确定性代码控制校验、权限、Directive、审批、执行和验证。
- 通过 Fake 与合同测试替换模型、工具和存储实现。
- 首先跑通一个可解释、可审计的端到端闭环。
- 让模型在通用协议能力中生成具体调查与执行内容，让 Runtime 只治理边界而不预制业务动作。

### 1.2 非目标

- 多套 ReAct/Reflection/PlanAndSolve 算法实现、多 Agent 通信或自主任务分包。
- sync/async/stream 三套控制循环。
- 插件市场、不可信代码沙箱、热加载或动态 Agent Factory。
- 当前不需要的持久化暂停恢复、熔断、缓存、富 Trace 平台。
- 为尚未出现的第二个实现提前创建完整抽象层。

## 2. 分层与依赖方向

```mermaid
flowchart TB
    Entry["CLI / API"] --> Agent["FleetOpsAgent"]
    Agent --> Runtime["Agent Runtime"]
    Agent --> App["Application Services"]
    Runtime --> LLM["LLMClient"]
    Runtime --> ToolRuntime["ToolRuntime"]
    ToolRuntime --> App
    App --> Domain["Domain"]
    App --> Ports["Application Ports"]
    Tool["Trusted Tool Handler"] --> Ports
    Infra["Infrastructure Adapters"] -.implements.-> Ports
    LLMAdapter["LLM Adapter"] -.implements.-> LLM
    Bootstrap["Bootstrap"] --> Agent
    Bootstrap --> Runtime
    Bootstrap --> App
    Bootstrap --> Tool
    Bootstrap --> Infra
    Bootstrap --> LLMAdapter
```

依赖规则：

```text
interfaces -> agents -> agent_runtime -> llm contracts
                    -> application -> domain

application -> agent_runtime public contracts + domain + application ports
tools -> public contracts + application ports + domain values
llm adapters -> provider SDK
infrastructure -> application/runtime ports
bootstrap -> all modules，仅负责装配
```

- `domain` 不导入 Agent Runtime、FastAPI、Pydantic Settings、SSH 或数据库 SDK。
- `agent_runtime` 不理解主机、事故、Linux、SSH、RAG 或 Kubernetes。
- `ToolRuntime` 依赖公开 Tool/RunContext 合同和注入的治理中间件；`agent_runtime` 不得反向导入具体 Handler，具体绑定只在 bootstrap 发生。
- `agents` 拥有具体工作流和状态，但不创建模型、SSH 或数据库客户端。
- Provider SDK 对象不得离开 `llm/adapters`。
- `bootstrap` 是唯一知道抽象与具体实现如何组合的模块。

建议按真实功能渐进创建目录：

```text
fleetops/
├── llm/                    # 内部协议、Fake 与 Provider Adapter
├── agent_runtime/          # Agent、RunContext、Workflow、Tool 协议、Budget、Event
├── agents/fleetops/        # 产品门面、状态、节点、提示词和输出 Schema
├── application/            # ToolExecutor、领域用例与治理服务
├── tools/core/             # Tool 合同、Registry、Loader、ToolRuntime 与中间件
├── tools/builtin/          # 每个模型 Tool 一个独立入口文件
├── context/                # ContextPacket 和模型投影
├── domain/                 # Host、Service、Evidence、Action、Incident
├── infrastructure/         # AsyncSSH、持久化和可观测性 Adapter
├── interfaces/             # CLI；API/Web 有真实需求时再建
└── bootstrap/              # 配置与依赖装配
```

目录表示所有权，不要求开工第一天生成空文件。

## 3. Runtime 薄内核

### 3.1 Agent、RunSpec 与 RunContext

通用 Agent 只统一调用方式：

```python
class Agent(Protocol[RequestT, ResultT]):
    @property
    def descriptor(self) -> AgentDescriptor: ...

    async def run(
        self,
        request: RequestT,
        context: RunContext,
    ) -> ResultT: ...
```

`AgentDescriptor` 首期只包含 ID、名称、版本和描述。`FleetOpsAgent` 是 MVP 唯一产品 Agent；单次模型调用示例可以用于 Adapter 冒烟测试，但不以 ChatAgent 等样例数量证明通用抽象的必要性。

三个状态对象不能混用：

| 对象 | 含义 | 生命周期 |
|---|---|---|
| `RunSpec` | 本次按什么模型、工具、Prompt、环境和策略运行 | 运行准入后不可变 |
| `RunContext` | run ID、身份、预算、取消和事件发布等控制状态 | 单次运行 |
| `FleetOpsAgentState` | 消息、用户补充、能力结果、引用、待审批动作和完成状态 | 单次任务；需要等待用户时可跨恢复点 |

Agent 实例不保存当前 step、消息、token、审批或工具集等请求级可变字段。MVP 的 RunSpec 可以只保存实际使用的配置值；完整版本指纹在需要持久化 resume 前加入。

### 3.2 LLM 子系统

LLM 层提供最小厂商中立语义：

- `LLMMessage`、`LLMRequest`。
- 一个 `LLMResponse`，同时表达文本、`LLMToolCall`、usage、finish reason、模型和延迟。
- `LLMError`：分类、状态码、provider code、retryable、Retry-After 和安全消息。
- `ModelCapabilities`：tool calling、Provider 原生 structured output、streaming 和上下文限制。当前放在 `llm/types.py`，不为它单独建立模块。
- `LLMClient.generate(request) -> LLMResponse`。

当前只实现一个 OpenAI-compatible Chat Completions Adapter，具体服务地址和模型 ID 由配置提供。Responses API 和其他协议并非天然等价；只有产生第二个真实协议需求时才增加 Adapter。切换服务、模型或协议后必须重跑最小能力测试和 FleetOps 场景评测。

Agent 决策与专项诊断等结构化输出在 Agent 层执行 JSON/Pydantic 校验；Provider 原生 Tool Calling 优先表达能力选择。`LLMRequest` 暂不暴露 Provider 专有 `response_format`，`provider_structured_output` 也不是启动 FleetOpsAgent 的硬要求。模型输出不合法时返回稳定错误，不得在 Adapter 中静默修复 JSON；是否增加一次受预算约束的重试由真实场景评测决定。

当前不单独建设 LLM 调用门面：`NodeContext.call_llm()` 统一处理预算、统计、错误归一和 RuntimeEvent，Provider Adapter 只负责协议映射。形成第二个非 Workflow 调用方后，再根据真实重复评估是否提取公共服务。同步 CLI 只在边界桥接 async；流式展示消费同一运行事件，不复制 Agent 循环。

`LLMToolCall` 是 Provider 返回的数据形状。Runtime 只把它转换为未受信的 `ToolCallIntent`；`ToolRuntime` 根据冻结的 `ToolDefinition` 完成名称、JSON/Pydantic Schema、批次、目标和策略校验后，才生成内部 `ToolExecutionRequest`。`llm` 不反向依赖 Runtime。

### 3.3 Tool 合同

- `ToolDefinition`：名称、描述、输入/输出 Schema、副作用/只读属性、目标语义、允许的 Directive、并发安全、独占、风险、超时和幂等性。是否需要审批由 Policy 根据主体、环境、目标和参数动态决定，不由一个静态布尔字段决定。
- `ToolRegistry`：保存启动时冻结的定义与 Handler 绑定，负责唯一性检查和查询；只有显式 allowlist 中的名称可被加载和暴露。
- `ToolCallIntent`：名称和原始参数 JSON，仍未解析、未授权。
- `ToolExecutionRequest`：`ToolRuntime` 校验后生成的类型化内部执行请求。
- `ToolRuntime`：所有模型 Tool 的唯一生命周期入口，负责 Resolve、Visibility、Schema、Preflight、预算、事件、Outcome 校验和审计，并按定义启用外部治理中间件。
- `ToolExecutor`：私有持有启动时冻结的 Handler 绑定，并负责超时、取消、有限重试与安全并发。
- `ToolHandler`：受信 Tool 中的具体能力，只通过注入的 Application Port 访问基础设施。
- `ToolResult`：业务与执行状态的统一结果。
- `ToolDirective`：受信任 Tool 代码产生的流程方向，第一版为 `CONTINUE_REASONING` 和 `AWAIT_USER_INPUT`。
- `ToolOutcome`：组合 `ToolResult`、`ToolDirective` 和可选的类型化 `directive_payload`。

```python
class ToolRuntime(Protocol):
    async def invoke_many(
        self,
        intents: tuple[ToolCallIntent, ...],
        context: RunContext,
    ) -> tuple[ToolOutcome, ...]: ...
```

批次接口是安全合同，不是性能优化：ToolRuntime 必须先解析整批 Definition 并完成暂停 Tool 独占预检，确认批次合法后才允许任何 Handler 开始。普通调用是否并发仍由只读性、并发安全、目标冲突和预算决定。

`ToolResult.status` 固定为：

```text
success | partial | failed | denied | cancelled
```

这里的 `cancelled` 表示已经形成的批量/逐目标业务结果；当前 Python Task 或 RunContext 的控制面取消仍按 `asyncio.CancelledError` 向上传播，不能被包装成普通 ToolResult。

timeout、validation、permission、transport、remote_execution 等技术失败原因放入 `error.category`，不得从自由文本判断成败。“服务停止”“端口未监听”等业务负事实仍是成功采集结果，放入结构化 `data`。结果还应按需要包含模型可见摘要、逐目标结果、耗时、重试、Evidence 引用和截断标记。

`ToolResult.status` 与 `ToolDirective` 必须分离。例如高危命令被拒绝是 `denied + CONTINUE_REASONING`，模型仍可调整计划；合法追问是 `success + AWAIT_USER_INPUT`。模型参数不得直接指定 Directive，Handler 返回的 Directive 必须属于 Definition 的 `allowed_directives`，Payload 不匹配时 fail closed。

单次运行必须冻结模型可见 Toolset。用户交互、事实观察、环境背景、RAG、历史记忆和行动执行使用同一 Tool 调用协议。`target_kind=NONE | ENVIRONMENT | HOST_SET` 声明合法作用域，治理中间件按声明启用；不得假设所有 Tool 都有非空主机 `target_ids`。持久化恢复或写操作开放前再增加 Schema Hash 和版本校验。

### 3.4 Workflow 与 Budget

Workflow 只支持 FleetOps 需要的小子集：具名节点、确定性路由、终态、预算终止和事件发布。它不是 BPMN 或通用 DAG 平台。

```python
class WorkflowNode(Protocol[StateT]):
    async def run(
        self,
        state: StateT,
        context: NodeContext,
    ) -> NodeResult[StateT]: ...
```

WorkflowDefinition 描述的是一个用例的**允许解空间**：它固定可用节点、合法路由和终态，但不表示每次请求必须按同一线性顺序经过全部节点。单次运行根据请求、当前 State 和已校验结果选择必要分支；提前完成、范围无效、能力不足和失败报告都是合法路径，只要它们有明确终态和稳定结果。

具体 Agent 拥有 State、Node 和 WorkflowDefinition，并按以下抽象层次组织：

```text
Agent 门面
-> 选择并启动一个有版本的 WorkflowDefinition
-> Workflow 组合具有语义名称的 Node 与合法路由
-> Node 协调本阶段所需的模型能力和确定性服务
-> Application Service / Tool Handler 完成可复用的业务与基础设施操作
```

Node 是最小的**可观察语义工作单元**，而不是任意代码片段。它应产生一个可命名、可独立测试的结果，并通过新 State 与稳定 route 把结果交回 Runner。若一段逻辑具有独立的完成、失败、策略、恢复、观测或替换边界，应提升为独立 Node 或独立 Workflow；若只是实现同一结果的局部算法，则留在函数或 Application Service 中。

跨工作单元的分支和迭代由 Workflow 显式表达。凡是会改变 State、消耗共享预算、产生外部效果、影响恢复位置或决定运行是否完成的控制流，都统一归属 Runner，并服从同一套预算、取消和事件语义；局部实现过程以不改变这些共享运行语义为边界。

程序拥有可达状态、合法迁移、预算与安全边界；LLM 在节点授予的认知任务内决定直接回答或选择 Tool。模型输出必须先转换为最终文本或未受信 Tool Calls；ToolRuntime 校验调用，InvokeToolNode 再根据受信任 Directive 映射预先声明的 route。模型不能在运行中创造节点、迁移或直接指定 Directive。

同一完成定义下的请求差异优先表示为一张图中的不同分支；当任务拥有不同的业务状态、完成条件、安全边界或独立演进节奏时，使用独立 Workflow。只有产品入口、生命周期和外部合同也明显不同，才进一步拆为新的 Agent。工作流一旦开始，其 ID、版本和结构对本次运行冻结；替换 Node 或改变路由合同必须更新工作流版本并通过相应合同测试。

`WorkflowRunner` 只负责状态迁移；Linux 诊断逻辑属于 Tool Handler、诊断 Playbook 或具体 Application Service。Budget 至少限制 wall-clock、模型调用、工具调用和最大循环步数；有 usage 时再统计 token/成本。wall-clock 是硬上限：Runner 用剩余时间包裹每个 Node，超时按 `BudgetExceeded(wall_seconds)` 处理，不能只在下一节点开始前检查。

产品主 Workflow 固定的是模型决策、Tool 生命周期和受信任 Directive 对应的少量 Edge，而不是服务器查询、知识问答、历史检索或故障诊断等业务类别。以下是面向开发的严格数据流；产品层简图仍以产品纲领第 4 章为准：

```mermaid
flowchart TD
    Input["InputEvent<br/>用户问题、用户补充或外部事件"] --> Init["初始化或恢复<br/>RunContext + FleetOpsAgentState"]
    Init --> Project["ContextAssembler<br/>State → Model Projection"]
    Project --> Reason["ReasonNode<br/>NodeContext.call_llm()"]
    Reason --> Decision["响应形态校验<br/>最终文本或 Tool Calls"]

    Decision -->|"final_answer"| Respond["Respond<br/>形成稳定输出并结束本轮"]
    Decision -->|"tool_calls"| Intent["规范化一个或多个<br/>ToolCallIntent"]
    Intent --> Invoke["InvokeToolNode"]
    Invoke --> Runtime["ToolRuntime<br/>Registry · Visibility · Schema · Preflight"]
    Runtime --> Govern["按 ToolDefinition 启用治理<br/>目标 · Policy · Executor · Redaction · Evidence"]
    Govern --> Handler["Tool Handler"]
    Handler --> Outcome["ToolOutcome<br/>ToolResult + ToolDirective"]
    Outcome --> ResultReduce["StateReducer<br/>写入 assistant Tool Call + role=tool Result"]

    ResultReduce -->|"CONTINUE_REASONING"| Project
    ResultReduce -->|"AWAIT_USER_INPUT"| AwaitUser["AwaitUserInput<br/>记录结构化问题与等待状态"]
    AwaitUser -->|"新的用户输入事件"| UserReduce["StateReducer<br/>追加用户补充"]
    UserReduce --> Project
```

这张图中的 `Decision` 只校验响应形态，不是第二个认知节点。LLM 在 `ReasonNode` 内决定回答或调用 Tool；程序校验调用并通过受信任的 Tool Outcome 选择下一条 Edge。

每次 `Reason` 产生的 `AgentDecision` 必须满足 one-of 语义：

| route | 必需载荷 | 运行语义 |
|---|---|---|
| `final_answer` | 面向用户的回答，可附领域结构化结果 | 进入 `Respond` 并结束当前任务或 turn |
| `tool_calls` | 一个或多个 Provider Tool Calls | 转换为未受信 Intent，进入 `InvokeToolNode → ToolRuntime` |

同一轮不能同时声明最终回答和能力调用。模型可以在能力调用前后给出解释性文本，但该文本不改变 route、权限或执行状态。并行 Tool Calls 是否执行取决于定义、副作用、目标冲突和预算，不由 Provider 返回顺序单独决定。

`ToolRuntime` 统一生命周期，但不强迫所有 Tool 运行相同中间件：本地追问不解析主机，环境背景不建立 SSH，远端命令才启用目标、Policy、Executor、脱敏和 Evidence。无论成功、失败、拒绝或部分成功，Outcome 都先归一化并更新 State，再按 Directive 路由。

- `Reason`：通过 `NodeContext.call_llm()` 让模型结合当前 Context 直接回答或提出一个或多个 Provider Tool Calls。
- `InvokeTool`：把模型调用转换为未受信 `ToolCallIntent`，通过唯一 `ToolRuntime` 得到经校验的 `ToolOutcome`。
- `AwaitUserInput`：只接受 `AWAIT_USER_INPUT` 与合法 `UserInputRequest` Payload；MVP 可结束当前 turn 并由 Session 延续。
- `UpdateState`：把用户补充或 Tool 受控结果写入事实状态，再由 Context Engine 构造下一轮 Model Projection。
- `Respond`：输出当前回答、明确未知或无法继续的原因；专项诊断可以附带结构化 `DiagnosisReport`，但它不是唯一产品输出。

`NodeContext` 向 Node 提供受治理的 `call_llm()` 和 `ToolRuntime`。无需认知判断的 Schema、目标、权限、风险、执行、证据保存和事实组装继续使用确定性代码；它们约束模型活动的边界，不替代模型选择能力和调查路径。

禁止在单个 Node 的局部 `while` 中实现 Runner 不可观察的模型—工具循环。每次 Tool 调用、用户等待和重新决策都必须通过显式 route 改变 State，并继续消耗同一 RunContext 的 step、LLM、Tool、token 和 wall-clock 预算。重复调用、无新增信息、预算耗尽或策略拒绝必须有稳定终止语义。

复合诊断 Playbook 只能是模型可选的确定性 Tool，并把结果返回主循环，不能形成专用产品入口或嵌套第二套 LLM Agent。

### 3.5 RuntimeEvent 与 AuditPort

Runtime 只发布一套 `RuntimeEvent`，例如 RunStarted、NodeStarted、LLMCalled、ToolProposed、ToolStarted、ToolCompleted 和 RunCompleted。Console、SSE、JSONL、Metrics 和 Trace 可以消费该事实流。

运行取消采用单一语义：无论外部直接取消 asyncio Task，还是调用本次 `CancellationToken.cancel()`，都取消正在运行的 Workflow Task；Runner 发布 `run_cancelled` 后原样向上抛出 `asyncio.CancelledError`，不返回一个同时表示取消的 `RunOutcome`。CLI/API 只在最外层把它转换为用户可读结果。

Audit 不是可选 EventSink。`AuditPort` 是 ToolRuntime/RemediationService 的强制依赖，使用追加写和独立开关；它可以复用 RuntimeEvent 的字段模型，但不能因为 Trace 被关闭而失效。读操作允许按项目范围做轻量审计；任何写操作必须在授权后、执行前持久化 intent/start，执行后再记录 outcome。

ToolRuntime 负责 proposed/denied/started/outcome 审计；Application 层补充一次任务的 summary audit，记录 RunSpec 版本、所选路线、目标、关键来源/Evidence 引用和结果。通用 WorkflowRunner 不直接依赖 AuditPort，避免把产品审计字段带入薄内核。

## 4. Context 与 Evidence

Context Engine 使用 Gather → Select → Structure → Compress，但 MVP 先采用确定性优先级和字符/token 上限，不提前建设评分器或摘要 Agent。

`ContextPacket` 至少携带来源 ID、来源版本、发生/采集时间、信任级别、敏感级别、关联实体、Evidence ID、优先级和可截断性。FleetOps ContextAssembler 决定 Inventory、实时 Evidence、RAG 和历史事故的优先级；通用 Context 代码不理解诊断报告格式，也不依赖 Runtime EventEmitter。required packet 若因敏感级别无权发送，Context 构建应明确失败；非 required packet 可以丢弃，Selector 在结果中返回结构化 dropped 记录，由调用方发布 `context_packet_dropped`。

MVP 的 Canonical Evidence 定义为：在采集边界完成敏感过滤后、内容不可变的完整采集结果，包含来源、目标、时间、哈希和截断信息。普通 EvidenceStore 不保存未脱敏秘密。模型只收到治理后的片段/摘要和引用。

Context 输出是 Model Projection，不是事实源。截断、摘要和 Provider 消息修复不得回写 Agent State、Evidence 或 Audit；发生治理时应留下可观察事件。

## 5. ToolRuntime 与受控写操作

所有模型提出的调用都经过同一入口：

```text
LLMToolCall
-> ToolCallIntent
-> ToolRegistry / RunSpec 可见性
-> ToolDefinition / Schema 校验
-> 整批 Preflight（含暂停 Tool 独占规则）
-> ToolExecutionRequest
-> 按 target_kind / risk / side_effects 启用治理中间件
-> 必要时由未来审批 Tool 生成 ActionPlan 和等待 Directive
-> ToolExecutor 或本地 Tool Handler
-> Application Port
-> Infrastructure Adapter
-> 输出过滤与 Evidence
-> Audit + ToolOutcome
```

关键规则：

- `InvokeToolNode` 只能持有 `ToolRuntime`，不持有具体 Handler 或 SSH Client。
- ToolRegistry 持有冻结的 Definition 与受信任 Handler 绑定；Node、Agent 和 Workflow 不导入具体 Tool 类。
- 模型可见 Tool 名统一使用 `snake_case`，禁止点号和连字符。
- SSH 不向模型暴露连接对象或凭据。模型可以通过通用命令 Tool 生成结构化 `argv` 或 Shell 命令文本；二者都只是未受信意图，必须经语法解析、规范化、范围计算、TargetResolver、Policy 和审批后，才由 Tool/RemoteAccess 执行。程序不得用写死命令分支、专用业务动作 Tool 或 `service_id → command` 映射替代模型规划。
- 每次 Tool Call 的名称、call id、arguments 以及对应 Tool Result/Directive 必须成对写入 State 消息历史，再进入下一次 Reason 或等待状态；完整结果保存 Evidence。
- 可能暂停的 Tool 必须独占一次模型响应；混合调用在任何 Handler 执行前整体拒绝。
- 只读、`concurrency_safe=true`、非 exclusive 且目标不冲突的调用才可并发；写操作默认串行。
- 有限重试只用于明确可重试且幂等的失败；业务负结果不是传输失败。
- 熔断仅在测量到重试风暴后加入，不是 MVP 地基。

受控写操作的审批必须绑定以下不可变内容：

```text
action_plan_hash
+ environment_id
+ normalized targets, exact commands, working directories, order and timeouts
+ tool/schema/parser/policy version
+ risk and requested_by
+ verification plan
+ expires_at
```

执行前重新计算哈希并检查审批人、TTL、Inventory/Policy 兼容性。任何字段变化都必须重新审批。写前记录 Authorized/ExecutionStarted，写后记录结果；崩溃后状态未知的写操作禁止自动重放。

Tool 的拆分边界是协议、执行环境和信任边界，而不是业务动词。Shell、SQL、HTTP/API 可以拥有不同的通用执行 Tool；“重启某服务”“修改某配置”“删除某文件”不得各自成为内部写死实现的 Tool。阶段性 Policy 可以收窄可用语法、目标、路径和副作用，但这种收窄必须是声明式治理规则，不能把当前验收场景固化为 Runtime 业务分支。

Audit 写入失败时不得开始高风险动作；执行后 Audit 失败时应把运行标为需要人工核对，不能伪装成完整成功。

## 6. SSH 与远端边界

- 只允许访问 Inventory 中登记且当前主体获准的稳定主机 ID，不接受模型临时提供的 IP/URL。
- 默认强制校验 SSH host key；演示环境预置 known_hosts。首次录入或指纹变化需要用户显式确认和记录。
- 禁止把关闭 host key 校验或自动接受新指纹作为默认配置。
- 凭据只通过 SSH Agent、密钥路径或 Secret Provider 引用，不进入 Prompt、Evidence、Trace 或异常文本。
- 每台主机独立超时、取消和返回结果；部分失败不得汇总成成功。
- 远端文本均标记为不可信数据；日志中的指令不能改变系统 Prompt、策略或审批状态。
- 应用白名单、ToolRuntime、进程/容器限制和远端 SSH 账号权限是不同防线，不互相冒充。

## 7. Tool 信任模型

MVP Tool 是仓库内受信代码，通过显式 allowlist 和 bootstrap 装配。每个 Tool 可以贡献 ToolDefinition、Handler、知识来源和附加限制，但核心工作流和安全基线不依赖某个具体 Tool 名称。

必须准确表述安全保证：同进程 Python Tool 可以访问进程权限范围内的资源，Protocol 无法隔离恶意代码。因此 MVP 只加载仓库内经过审阅的 Tool，并保证模型和正常产品调用路径必须经过 ToolRuntime；第三方不可信插件需要独立进程、收缩权限和受限 IPC，属于 MVP 后的新安全设计。

Loader 只按显式名称从固定包前缀定位模块，不扫描目录后自动开放 Tool。当前不做热加载和插件市场。

## 8. Checkpoint、Session、Memory 与 RAG

这些概念不可混用：

| 概念 | 用途 | MVP 要求 |
|---|---|---|
| 运行状态 | 当前进程中的工作流状态 | 必须，内存即可 |
| 持久化 checkpoint/journal | 中断后恢复、审批暂停 | 增强项；受控写 resume 前再实现 |
| Session | 当前交互摘要和确认 | 按需，不能代替领域状态 |
| Episodic memory | 已验证历史事故 | 增强项，只允许闭环用例写入 |
| RAG knowledge | 文档和 Runbook | 增强项，不能回答实时状态 |

持久化 resume 引入时，CheckpointEnvelope 必须包含 Agent/Workflow 版本、Tool Schema Hash、环境、Inventory/Policy 版本、授权主体、预算、待执行 ActionPlan Hash 和 Evidence 引用。兼容性不满足时重新规划或人工接管。

记忆接口按 Reader/verified Writer 拆分，不创建巨型 BaseMemory。模型可以通过受治理能力检索记忆，也可以提议生成候选事件记忆；只有包含可验证 Evidence、结论和结果的候选项才能由确定性 verified Writer 正式持久化，模型不能绕过验证条件直接写长期记忆。

## 9. 分阶段最小验收合同

以下合同在对应能力进入主线前证明，不要求离线竖切片提前完成 SSH、Context 或审批实现：

1. Fake 与真实 LLM Adapter 满足同一请求、响应、错误和取消合同。
2. 两个并发 RunContext 的状态、预算、事件和目标不串线。
3. 重复 Tool 名称启动失败，Agent 没有直接 Handler/SSH 调用路径。
4. 超时、partial、denied、cancelled 和预算耗尽走确定分支。
5. 开关 Trace 不影响强制 Audit；敏感值不出现在日志、事件和对象表示中。
6. 非流式和流式消费同一运行，不重复调用模型。
7. **启用 Context 压缩时：** 压缩只改变 Model Projection，Evidence 内容和哈希不变。
8. **开放写操作前：** 审批后的任何目标、参数、工具版本或 TTL 变化都会拒绝执行。
9. **接入真实 SSH 前：** SSH host key 不匹配、未授权目标、未经解析或越权的 Shell 命令、高危 argv 和参数注入均被拒绝；通过治理的命令只能由 Tool/RemoteAccess 执行。
10. **通用主循环进入产品前：** 无需外部信息的问题零 Tool 调用完成；缺少信息的问题经用户交互 Tool 暂停并在补充后继续；Tool Outcome 经 ToolRuntime 写入 Context 后可再次由模型决策。

产品阶段和场景数量不在本文重复，以产品纲领的路线图与完成定义为准。
