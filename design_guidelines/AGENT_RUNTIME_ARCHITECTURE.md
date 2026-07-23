# FleetOps Agent Runtime 架构设计

> 文档状态：产品方向纠偏后的 Runtime 基线
> 约束：单人、约两个月、模块化单体  
> 目标：支撑 FleetOps 单一受治理 Agent 主循环，不开发通用 Agent 算法库

产品范围、阶段和完成定义见 [FLEETOPS_PRODUCT_BLUEPRINT.md](顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)；稳定工程原则见 [DESIGN.md](顶层设计/DESIGN.md)；参考源码取舍见 [HELLOAGENTS_REFERENCE_GUIDE.md](HELLOAGENTS_REFERENCE_GUIDE.md)。本文只维护 Runtime 的模块、接口、控制流和安全边界，不重复产品卖点、路线图或参考项目分析。

## 1. 目标与非目标

### 1.1 目标

- 厂商模型协议、Agent 工作流、工具治理、领域用例和基础设施分层。
- 同一运行的状态、预算、事件和配置快照彼此隔离。
- 模型在合法路线内自主决定直接回答、请求用户补充或提出能力调用；确定性代码控制校验、权限、审批、执行和验证。
- 通过 Fake 与合同测试替换模型、工具和存储实现。
- 首先跑通一个可解释、可审计的端到端闭环。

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
    Runtime --> Invoker["ToolInvoker"]
    App -.implements.-> Invoker
    App --> Domain["Domain"]
    App --> Ports["Application Ports"]
    Capability["Trusted Capability"] --> Ports
    Infra["Infrastructure Adapters"] -.implements.-> Ports
    LLMAdapter["LLM Adapter"] -.implements.-> LLM
    Bootstrap["Bootstrap"] --> Agent
    Bootstrap --> Runtime
    Bootstrap --> App
    Bootstrap --> Capability
    Bootstrap --> Infra
    Bootstrap --> LLMAdapter
```

依赖规则：

```text
interfaces -> agents -> agent_runtime -> llm contracts
                    -> application -> domain

application -> agent_runtime public contracts + domain + application ports
capabilities -> public contracts + application ports + domain values
llm adapters -> provider SDK
infrastructure -> application/runtime ports
bootstrap -> all modules，仅负责装配
```

- `domain` 不导入 Agent Runtime、FastAPI、Pydantic Settings、SSH 或数据库 SDK。
- `agent_runtime` 不理解主机、事故、Linux、SSH、RAG 或 Kubernetes。
- `application` 可以导入 `agent_runtime` 的公开 Tool/RunContext 合同以实现 ToolInvoker，但 `agent_runtime` 不得反向导入 application；具体绑定只在 bootstrap 发生。
- `agents` 拥有具体工作流和状态，但不创建模型、SSH 或数据库客户端。
- Provider SDK 对象不得离开 `llm/adapters`。
- `bootstrap` 是唯一知道抽象与具体实现如何组合的模块。

建议按真实功能渐进创建目录：

```text
fleetops/
├── llm/                    # 内部协议、Fake 与 Provider Adapter
├── agent_runtime/          # Agent、RunContext、Workflow、Tool 协议、Budget、Event
├── agents/fleetops/        # 产品门面、状态、节点、提示词和输出 Schema
├── application/            # ToolGateway、ToolExecutor、诊断和修复用例
├── capabilities/linux/     # 受信 Linux Tool 定义、Handler 与解析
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

当前不单独建设 `LLMGateway`：`NodeContext.call_llm()` 统一处理预算、统计、错误归一和 RuntimeEvent，Provider Adapter 只负责协议映射。形成第二个非 Workflow 调用方后，再评估是否提取 Gateway。同步 CLI 只在边界桥接 async；流式展示消费同一运行事件，不复制 Agent 循环。

`LLMToolCall` 是 Provider 返回的数据形状。Runtime 只把它转换为未受信的 `ToolCallIntent`；Gateway 根据冻结的 `ToolDefinition` 完成名称、JSON/Pydantic Schema、目标和策略校验后，才生成内部 `ToolExecutionRequest`。`llm` 不反向依赖 Runtime。

### 3.3 Tool 合同

- `ToolDefinition`：名称、描述、输入/输出 Schema、副作用/只读属性、目标语义、并发安全、独占、风险、超时和幂等性。是否需要审批由 Policy 根据主体、环境、目标和参数动态决定，不由一个静态布尔字段决定。
- `ToolCatalog`：只保存定义并负责唯一性检查和查询；不保存 Handler、不执行、不审批、不缓存。
- `ToolCallIntent`：名称和原始参数 JSON，仍未解析、未授权。
- `ToolExecutionRequest`：Gateway 校验后生成的类型化内部执行请求。
- `ToolInvoker`：Runtime 唯一可见的调用协议，由 ToolGateway 实现。
- `ToolExecutor`：私有持有启动时冻结的 Handler 绑定，并负责超时、取消、有限重试与安全并发。
- `ToolHandler`：受信 Capability 中的具体能力，只通过注入的 Application Port 访问基础设施。
- `ToolResult`：程序分支和模型上下文使用的统一结果。

```python
class ToolInvoker(Protocol):
    async def invoke(
        self,
        intent: ToolCallIntent,
        context: RunContext,
    ) -> ToolResult: ...
```

`ToolResult.status` 固定为：

```text
success | partial | failed | denied | cancelled
```

这里的 `cancelled` 表示已经形成的批量/逐目标业务结果；当前 Python Task 或 RunContext 的控制面取消仍按 `asyncio.CancelledError` 向上传播，不能被包装成普通 ToolResult。

timeout、validation、permission、transport、remote_execution 等技术失败原因放入 `error.category`，不得从自由文本判断成败。“服务停止”“端口未监听”等业务负事实仍是成功采集结果，放入结构化 `data`。结果还应按需要包含模型可见摘要、逐目标结果、耗时、重试、Evidence 引用和截断标记。

单次运行必须冻结模型可见 Toolset。事实观察、Inventory、RAG、历史记忆和行动执行可以使用同一 Tool/Capability 调用协议，但不能假设所有 Tool 都已有非空主机 `target_ids`；控制端、环境、服务和知识检索能力需要由各自合同声明合法作用域。持久化恢复或写操作开放前再增加 Schema Hash 和兼容性校验。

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
-> Application Service / Capability 完成可复用的业务与基础设施操作
```

Node 是最小的**可观察语义工作单元**，而不是任意代码片段。它应产生一个可命名、可独立测试的结果，并通过新 State 与稳定 route 把结果交回 Runner。若一段逻辑具有独立的完成、失败、策略、恢复、观测或替换边界，应提升为独立 Node 或独立 Workflow；若只是实现同一结果的局部算法，则留在函数或 Application Service 中。

跨工作单元的分支和迭代由 Workflow 显式表达。凡是会改变 State、消耗共享预算、产生外部效果、影响恢复位置或决定运行是否完成的控制流，都统一归属 Runner，并服从同一套预算、取消和事件语义；局部实现过程以不改变这些共享运行语义为边界。

程序拥有可达状态、合法迁移、预算与安全边界；LLM 在节点授予的认知任务内决定直接回答、请求用户补充或选择额外能力。模型输出必须先转换为具体 Agent 的结构化结果，再由确定性代码映射为预先声明的 route，不能在运行中创造未声明节点或迁移。代码限制允许的 Edge，模型在该集合内选择下一条 Edge。

同一完成定义下的请求差异优先表示为一张图中的不同分支；当任务拥有不同的业务状态、完成条件、安全边界或独立演进节奏时，使用独立 Workflow。只有产品入口、生命周期和外部合同也明显不同，才进一步拆为新的 Agent。工作流一旦开始，其 ID、版本和结构对本次运行冻结；替换 Node 或改变路由合同必须更新工作流版本并通过相应合同测试。

`WorkflowRunner` 只负责状态迁移；Linux 诊断逻辑属于 Capability、诊断 Playbook 或具体 Application Service。Budget 至少限制 wall-clock、模型调用、工具调用和最大循环步数；有 usage 时再统计 token/成本。wall-clock 是硬上限：Runner 用剩余时间包裹每个 Node，超时按 `BudgetExceeded(wall_seconds)` 处理，不能只在下一节点开始前检查。

产品主 Workflow 固定的是三个稳定控制方向，而不是服务器查询、知识问答、历史检索、故障诊断等业务类别。以下是面向开发的严格数据流；产品层简图仍以产品纲领第 4 章为准：

```mermaid
flowchart TD
    Input["InputEvent<br/>用户问题、用户补充或外部事件"] --> Init["初始化或恢复<br/>RunContext + FleetOpsAgentState"]
    Init --> Project["ContextAssembler<br/>State → Model Projection"]
    Project --> Reason["ReasonNode<br/>NodeContext.call_llm()"]
    Reason --> Decision["校验 AgentDecision<br/>每轮恰好选择一条合法路线"]

    Decision -->|"final_answer"| Respond["Respond<br/>形成稳定输出并结束本轮"]

    Decision -->|"request_user_input"| AwaitUser["AwaitUserInput<br/>记录问题与等待状态"]
    AwaitUser -->|"新的用户输入事件"| UserReduce["StateReducer<br/>追加用户补充"]
    UserReduce --> Project

    Decision -->|"capability_calls"| Intent["规范化一个或多个<br/>ToolCallIntent"]
    Intent --> Govern["统一 Governance Gateway<br/>Schema、目标、权限、风险、预算"]

    Govern -->|"自动放行"| Execute["ToolExecutor / Capability Handler"]
    Govern -->|"需要人工审批"| Plan["生成规范化 ActionPlan<br/>计算 plan hash 与 TTL"]
    Govern -->|"非法或策略拒绝"| Outcome["归一化 CapabilityOutcome"]

    Plan --> AwaitApproval["AwaitApproval"]
    AwaitApproval -->|"批准"| Revalidate["重新校验 hash、Inventory 与 Policy"]
    AwaitApproval -->|"拒绝或过期"| Outcome
    Revalidate -->|"通过"| Execute
    Revalidate -->|"失效"| Outcome

    Execute --> Post["结果处理<br/>过滤、Evidence、Audit、必要验证"]
    Post --> Outcome
    Outcome --> ResultReduce["StateReducer<br/>写入成功、失败、拒绝或部分结果"]
    ResultReduce --> Project
```

这张图中的 `Decision` 只是对模型输出做结构校验并映射已声明 Edge，不是第二个“下一步需要什么”认知节点。LLM 在 `ReasonNode` 内直接选择三条路线之一；程序只验证该选择是否合法。

每次 `Reason` 产生的 `AgentDecision` 必须满足 one-of 语义：

| route | 必需载荷 | 运行语义 |
|---|---|---|
| `final_answer` | 面向用户的回答，可附领域结构化结果 | 进入 `Respond` 并结束当前任务或 turn |
| `request_user_input` | 明确问题、缺失信息和可选约束 | 写入等待状态；新用户输入作为事件恢复后更新 State |
| `capability_calls` | 一个或多个 Provider Tool Calls | 转换为未受信 Intent，进入统一治理入口 |

同一轮不能同时声明最终回答和能力调用。模型可以在能力调用前后给出解释性文本，但该文本不改变 route、权限或执行状态。并行 Tool Calls 是否执行取决于定义、副作用、目标冲突和预算，不由 Provider 返回顺序单独决定。

统一 Governance 不是“所有调用都人工审批”：只读和低风险能力可以自动放行；具有副作用或策略要求的调用生成规范化 ActionPlan 并等待审批。审批属于 Governance 的一种决策结果，不分散到各 Capability 内。无论成功、失败、拒绝、过期、部分成功或验证失败，结果都先归一化并更新 State，再由模型判断后续行为。

- `Reason`：通过 `NodeContext.call_llm()` 让模型结合当前 Context 选择合法 Edge；模型可以直接回答，也可以提出一个或多个 Provider Tool Calls。
- `AwaitUserInput`：记录模型需要补充的问题；MVP 可结束当前 turn 并由 Session 延续，持久化恢复引入后再暂停同一 Run。
- `GovernedInvoke`：把模型调用转换为未受信 `ToolCallIntent`，统一经过 Gateway、Policy、必要审批、执行、Evidence 和审计。
- `UpdateState`：把用户补充或能力受控结果写入事实状态，再由 Context Engine 构造下一轮 Model Projection。
- `Respond`：输出当前回答、明确未知或无法继续的原因；专项诊断可以附带结构化 `DiagnosisReport`，但它不是唯一产品输出。

`NodeContext` 向 Node 提供受治理的 `call_llm()` 和 `ToolInvoker`。无需认知判断的 Schema、目标、权限、风险、执行、证据保存和事实组装继续使用确定性代码；它们约束模型活动的边界，不替代模型选择能力和调查路径。

禁止在单个 Node 的局部 `while` 中实现 Runner 不可观察的模型—工具循环。每次能力调用、用户等待和重新决策都必须通过显式 route 改变 State，并继续消耗同一 RunContext 的 step、LLM、Tool、token 和 wall-clock 预算。重复调用、无新增信息、预算耗尽或策略拒绝必须有稳定终止语义。

Phase 0～1 的 `Scope -> Collect -> Diagnose -> Report` 在通用主循环落地后已从产品代码删除；其验证过的 Runtime、Gateway、Evidence、SSH 和 Linux 能力继续由新 Workflow 复用。若以后增加复合诊断 Playbook，它只能是模型可选的确定性 Capability，并把结果返回主循环，不能恢复专用产品入口或嵌套第二套 LLM Agent。

### 3.5 RuntimeEvent 与 AuditPort

Runtime 只发布一套 `RuntimeEvent`，例如 RunStarted、NodeStarted、LLMCalled、ToolProposed、ToolStarted、ToolCompleted 和 RunCompleted。Console、SSE、JSONL、Metrics 和 Trace 可以消费该事实流。

运行取消采用单一语义：无论外部直接取消 asyncio Task，还是调用本次 `CancellationToken.cancel()`，都取消正在运行的 Workflow Task；Runner 发布 `run_cancelled` 后原样向上抛出 `asyncio.CancelledError`，不返回一个同时表示取消的 `RunOutcome`。CLI/API 只在最外层把它转换为用户可读结果。

Audit 不是可选 EventSink。`AuditPort` 是 ToolGateway/RemediationService 的强制依赖，使用追加写和独立开关；它可以复用 RuntimeEvent 的字段模型，但不能因为 Trace 被关闭而失效。读操作允许按项目范围做轻量审计；任何写操作必须在授权后、执行前持久化 intent/start，执行后再记录 outcome。

Tool Gateway 负责 proposed/denied/started/outcome 审计；Application 层补充一次任务的 summary audit，记录 RunSpec 版本、所选路线、目标、关键来源/Evidence 引用和结果。通用 WorkflowRunner 不直接依赖 AuditPort，避免把产品审计字段带入薄内核。

## 4. Context 与 Evidence

Context Engine 使用 Gather → Select → Structure → Compress，但 MVP 先采用确定性优先级和字符/token 上限，不提前建设评分器或摘要 Agent。

`ContextPacket` 至少携带来源 ID、来源版本、发生/采集时间、信任级别、敏感级别、关联实体、Evidence ID、优先级和可截断性。FleetOps ContextAssembler 决定 Inventory、实时 Evidence、RAG 和历史事故的优先级；通用 Context 代码不理解诊断报告格式，也不依赖 Runtime EventEmitter。required packet 若因敏感级别无权发送，Context 构建应明确失败；非 required packet 可以丢弃，Selector 在结果中返回结构化 dropped 记录，由调用方发布 `context_packet_dropped`。

MVP 的 Canonical Evidence 定义为：在采集边界完成敏感过滤后、内容不可变的完整采集结果，包含来源、目标、时间、哈希和截断信息。普通 EvidenceStore 不保存未脱敏秘密。模型只收到治理后的片段/摘要和引用。

Context 输出是 Model Projection，不是事实源。截断、摘要和 Provider 消息修复不得回写 Agent State、Evidence 或 Audit；发生治理时应留下可观察事件。

## 5. Tool Gateway 与受控写操作

所有模型提出的调用都经过同一入口：

```text
LLMToolCall
-> ToolCallIntent
-> ToolDefinition / Schema 校验
-> ToolExecutionRequest
-> 身份、环境、目标范围
-> Policy 风险评估
-> 必要时生成 ActionPlan 并暂停
-> ToolExecutor
-> Capability Handler
-> Application Port
-> Infrastructure Adapter
-> 输出过滤与 Evidence
-> Audit + ToolResult
```

关键规则：

- Runtime 只能持有 `ToolInvoker`，不持有 Handler 或 SSH Client。
- Catalog、Capability Registry 和 Runtime 不保存或执行 Handler；只有 Executor 持有不可变 Handler 绑定。
- SSH 不向模型暴露 `run_any_shell`；底层模板使用固定命令和白名单参数。
- 只读、`concurrency_safe=true`、非 exclusive 且目标不冲突的调用才可并发；写操作默认串行。
- 有限重试只用于明确可重试且幂等的失败；业务负结果不是传输失败。
- 熔断仅在测量到重试风暴后加入，不是 MVP 地基。

受控写操作的审批必须绑定以下不可变内容：

```text
action_plan_hash
+ environment_id
+ normalized targets and parameters
+ tool/schema version
+ risk and requested_by
+ verification plan
+ expires_at
```

执行前重新计算哈希并检查审批人、TTL、Inventory/Policy 兼容性。任何字段变化都必须重新审批。写前记录 Authorized/ExecutionStarted，写后记录结果；崩溃后状态未知的写操作禁止自动重放。

Audit 写入失败时不得开始高风险动作；执行后 Audit 失败时应把运行标为需要人工核对，不能伪装成完整成功。

## 6. SSH 与远端边界

- 只允许访问 Inventory 中登记且当前主体获准的稳定主机 ID，不接受模型临时提供的 IP/URL。
- 默认强制校验 SSH host key；演示环境预置 known_hosts。首次录入或指纹变化需要用户显式确认和记录。
- 禁止把关闭 host key 校验或自动接受新指纹作为默认配置。
- 凭据只通过 SSH Agent、密钥路径或 Secret Provider 引用，不进入 Prompt、Evidence、Trace 或异常文本。
- 每台主机独立超时、取消和返回结果；部分失败不得汇总成成功。
- 远端文本均标记为不可信数据；日志中的指令不能改变系统 Prompt、策略或审批状态。
- 应用白名单、Gateway、进程/容器限制和远端 SSH 账号权限是不同防线，不互相冒充。

## 7. Capability 信任模型

MVP 的 `linux-base` 是仓库内受信代码，通过静态 bootstrap 显式装配。Capability 可以贡献 ToolDefinition、Handler、知识来源和附加限制，但核心工作流和安全基线不依赖某个具体能力。

必须准确表述安全保证：同进程 Python Capability 可以访问进程权限范围内的资源，Protocol 无法阻止恶意代码绕过 Gateway。因此 MVP 只保证模型和正常产品调用路径必须经过 Gateway，不宣称隔离恶意插件。第三方不可信插件需要独立进程、收缩权限和受限 IPC，属于 MVP 后的新安全设计。

完整 manifest Loader 只有在第二个真实能力或上下文明显膨胀时实现；当前不做目录扫描、动态 import、热加载和插件市场。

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
9. **接入真实 SSH 前：** SSH host key 不匹配、未授权目标、任意 Shell 和参数注入均被拒绝。
10. **通用主循环进入产品前：** 无需外部信息的问题零 Tool 调用完成；缺少信息的问题经用户补充更新 State 后继续；能力调用结果经 Gateway 回到 Context 后可再次由模型决策。

产品阶段和场景数量不在本文重复，以产品纲领的路线图与完成定义为准。
