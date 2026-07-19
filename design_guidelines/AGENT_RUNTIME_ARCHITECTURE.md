# FleetOps Agent Runtime 架构设计

> 文档状态：开工基线  
> 约束：单人、约两个月、模块化单体  
> 目标：支撑 FleetOps 的最小运维闭环，不开发通用 Agent 框架

产品范围、阶段和完成定义见 [FLEETOPS_PRODUCT_BLUEPRINT.md](顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)；稳定工程原则见 [DESIGN.md](顶层设计/DESIGN.md)；参考源码取舍见 [HELLOAGENTS_REFERENCE_GUIDE.md](HELLOAGENTS_REFERENCE_GUIDE.md)。本文只维护 Runtime 的模块、接口、控制流和安全边界，不重复产品卖点、路线图或参考项目分析。

## 1. 目标与非目标

### 1.1 目标

- 厂商模型协议、Agent 工作流、工具治理、领域用例和基础设施分层。
- 同一运行的状态、预算、事件和配置快照彼此隔离。
- 模型只能提出工具意图，确定性代码控制校验、权限、审批、执行和验证。
- 通过 Fake 与合同测试替换模型、工具和存储实现。
- 首先跑通一个可解释、可审计的端到端闭环。

### 1.2 非目标

- 通用 Agent 算法库、多 Agent 通信或自主任务分包。
- sync/async/stream 三套控制循环。
- 插件市场、不可信代码沙箱、热加载或动态 Agent Factory。
- Phase 0 的持久化暂停恢复、熔断、缓存、富 Trace 平台。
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
| `FleetOpsAgentState` | 范围、证据、假设、动作和验证结果 | 单次诊断领域状态 |

Agent 实例不保存当前 step、消息、token、审批或工具集等请求级可变字段。MVP 的 RunSpec 可以只保存实际使用的配置值；完整版本指纹在需要持久化 resume 前加入。

### 3.2 LLM 子系统

LLM 层提供最小厂商中立语义：

- `LLMMessage`、`LLMRequest`。
- 一个 `LLMResponse`，同时表达文本、`LLMToolCall`、usage、finish reason、模型和延迟。
- `LLMError`：分类、状态码、provider code、retryable、Retry-After 和安全消息。
- `ModelCapabilities`：tool calling、Provider 原生 structured output、streaming 和上下文限制。Phase 0 可放在 `llm/types.py`，不为它单独建立模块。
- `LLMClient.generate(request) -> LLMResponse`。

MVP 已确定使用 `deepseek-v4-pro`，通过 DeepSeek 的 OpenAI-compatible Chat Completions 协议调用，只实现这一个 Adapter。Responses API 和其他兼容协议并非天然等价；只有产生第二个真实需求时才增加 Adapter。切换 Provider、模型或协议后必须重跑最小能力测试和 FleetOps 场景评测。

Phase 0 的诊断结构化输出采用“模型返回 JSON 文本，Agent 层执行 `json.loads` 与 Pydantic Schema 校验”。`LLMRequest` 暂不暴露 Provider 专有 `response_format`，`provider_structured_output` 也不是启动 FleetOpsAgent 的硬要求。模型输出不合法时返回稳定的 `invalid_model_output`，不得在 Adapter 中静默修复 JSON；是否增加一次受预算约束的重试由真实场景评测决定。

Phase 0 不单独建设 `LLMGateway`：`NodeContext.call_llm()` 统一处理预算、统计、错误归一和 RuntimeEvent，Provider Adapter 只负责协议映射。形成第二个非 Workflow 调用方后，再评估是否提取 Gateway。同步 CLI 只在边界桥接 async；流式展示消费同一运行事件，不复制 Agent 循环。

`LLMToolCall` 是 Provider 返回的数据形状。Runtime 只把它转换为未受信的 `ToolCallIntent`；Gateway 根据冻结的 `ToolDefinition` 完成名称、JSON/Pydantic Schema、目标和策略校验后，才生成内部 `ToolExecutionRequest`。`llm` 不反向依赖 Runtime。

### 3.3 Tool 合同

- `ToolDefinition`：名称、输入/输出 Schema、只读、并发安全、独占、风险、超时和幂等性。是否需要审批由 Policy 根据主体、环境、目标和参数动态决定，不由一个静态布尔字段决定。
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

Phase 0 不需要为 Toolset 建设完整版本系统；只要按稳定名称排序并在单次运行中冻结定义即可。持久化恢复阶段再增加 Schema Hash 和兼容性校验。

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

程序拥有可达状态、合法迁移、预算与安全边界；LLM 只在节点授予的认知任务内提出内容或候选决策。模型输出必须先转换为具体 Agent 的结构化结果，再由确定性代码映射为预先声明的 route，不能在运行中创造未声明节点或迁移。

同一完成定义下的请求差异优先表示为一张图中的不同分支；当任务拥有不同的业务状态、完成条件、安全边界或独立演进节奏时，使用独立 Workflow。只有产品入口、生命周期和外部合同也明显不同，才进一步拆为新的 Agent。工作流一旦开始，其 ID、版本和结构对本次运行冻结；替换 Node 或改变路由合同必须更新工作流版本并通过相应合同测试。

`WorkflowRunner` 只负责状态迁移；Linux 诊断逻辑属于具体 Agent 节点或 Application Service。Budget 至少限制 wall-clock、模型调用、工具调用和最大调查轮数；有 usage 时再统计 token/成本。wall-clock 是硬上限：Runner 用剩余时间包裹每个 Node，超时按 `BudgetExceeded(wall_seconds)` 处理，不能只在下一节点开始前检查。

MVP 的诊断用例推荐四个逻辑阶段：

```text
Scope -> Collect -> Diagnose -> Report
```

- Scope：LLM 可提取候选实体，最终范围必须由 Inventory 校验。
- Collect：确定性执行允许的只读 Tool，可根据已有证据追加有限调查。
- Diagnose：LLM 生成有限候选根因、支持/反对证据和未知项。
- Report：Schema 校验后输出报告；若请求修复，进入独立 Remediation 用例。

`NodeContext` 向所有 Node 提供受治理的 `call_llm()` 和 `ToolInvoker`，因此任一语义阶段在合同需要时都可以使用模型或工具；这是一种能力，不是“每个阶段、每次运行都必须调用”的要求。具体 Agent 必须在节点合同中声明模型/工具调用的目的、输入输出 Schema、预算消耗、可返回 route 和失败语义。无需认知判断的校验、权限、路由、执行、证据保存和事实组装继续使用确定性代码。

Phase 1 允许 Scope 使用 LLM 产生候选实体，但最终 target 由 Inventory/TargetResolver 裁决；允许 Collect 使用 LLM 产生有上限的调查计划或 Provider tool calls，但它们只能转换为未受信 `ToolCallIntent` 并经过 ToolGateway；Diagnose 可以返回 `needs_more_evidence` 和结构化追加检查建议，由 Workflow 显式路由回 Collect；Report 可以可选调用 LLM 生成 Narrative，但 Canonical DiagnosisReport 必须从已验证 State/Evidence 确定性构造，Narrative 不得新增事实或修改引用。

禁止在单个 Node 内实现不可观察的 ReAct/tool loop。只要追加调查会改变 State、消耗共享预算、产生 Tool 外部效果或影响完成判断，就必须通过 `NodeResult.route` 回到 Runner。每次 `Collect -> Diagnose -> Collect` 迁移都消耗 step 预算，并同时受 LLM、Tool、token、wall-clock、重复调用和“是否新增 Evidence”终止条件限制。

这四个阶段定义诊断用例的主要语义单元，不要求所有请求全部经过：范围无效或采集失败可以直接形成报告，已经满足完成条件的请求无需进入后续阶段。受控变更属于具有独立安全和完成条件的 Remediation 用例；其迁移由程序控制，不作为模型自由扩展诊断图的路线。

### 3.5 RuntimeEvent 与 AuditPort

Runtime 只发布一套 `RuntimeEvent`，例如 RunStarted、NodeStarted、LLMCalled、ToolProposed、ToolStarted、ToolCompleted 和 RunCompleted。Console、SSE、JSONL、Metrics 和 Trace 可以消费该事实流。

运行取消采用单一语义：无论外部直接取消 asyncio Task，还是调用本次 `CancellationToken.cancel()`，都取消正在运行的 Workflow Task；Runner 发布 `run_cancelled` 后原样向上抛出 `asyncio.CancelledError`，不返回一个同时表示取消的 `RunOutcome`。CLI/API 只在最外层把它转换为用户可读结果。

Audit 不是可选 EventSink。`AuditPort` 是 ToolGateway/RemediationService 的强制依赖，使用追加写和独立开关；它可以复用 RuntimeEvent 的字段模型，但不能因为 Trace 被关闭而失效。读操作允许按项目范围做轻量审计；任何写操作必须在授权后、执行前持久化 intent/start，执行后再记录 outcome。

Phase 0 先实现工具 proposed/denied/started/outcome 审计；Phase 1 由 Application 层补充一次诊断的 summary audit，记录 RunSpec 版本、目标、关键 Evidence 引用和结果。通用 WorkflowRunner 不直接依赖 AuditPort，避免把产品审计字段带入薄内核。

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

记忆接口按 Reader/verified Writer 拆分，不创建巨型 BaseMemory。未验证事故写入不是模型可调用 Tool。

## 9. 分阶段最小验收合同

以下合同在对应能力进入主线前证明，不要求 Phase 0 提前完成 SSH、Context 或审批实现：

1. Fake 与真实 LLM Adapter 满足同一请求、响应、错误和取消合同。
2. 两个并发 RunContext 的状态、预算、事件和目标不串线。
3. 重复 Tool 名称启动失败，Agent 没有直接 Handler/SSH 调用路径。
4. 超时、partial、denied、cancelled 和预算耗尽走确定分支。
5. 开关 Trace 不影响强制 Audit；敏感值不出现在日志、事件和对象表示中。
6. 非流式和流式消费同一运行，不重复调用模型。
7. **进入 Phase 1 Context 前：** Context 压缩只改变 Model Projection，Evidence 内容和哈希不变。
8. **进入 Phase 2 写操作前：** 审批后的任何目标、参数、工具版本或 TTL 变化都会拒绝执行。
9. **接入真实 SSH 前：** SSH host key 不匹配、未授权目标、任意 Shell 和参数注入均被拒绝。

产品阶段和场景数量不在本文重复，以产品纲领的路线图与完成定义为准。
