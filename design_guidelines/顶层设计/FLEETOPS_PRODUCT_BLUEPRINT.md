# FleetOps Agent 产品与开发纲领

> 文档状态：产品方向纠偏后的当前基线
>
> 产品阶段：面向秋招作品的两个月 MVP
>
> 当前里程碑：Phase 2、Phase 2.5 与阶段间硬化已完成；统一 ToolRuntime、四个默认 Tool、Directive、内存 Session 和真实容器 SSH 闭环均已验收。当前先完成 Phase 3 开工前的成熟 Agent 命令治理底座重构，通过门禁后再进入受控写执行
>
> 最近更新：2026-07-26
>
> 文档作用：统一产品定位、Agent 范式、系统边界、开发优先级和验收标准。实现如与本文冲突，应先更新本文并说明原因。

相关文档职责：

- [AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md)：Runtime 节点、路由、状态、数据合同和安全执行流程。
- [DESIGN.md](DESIGN.md)：跨模块长期适用的精简工程原则与代码评审清单。
- [ARCHITECTURE_REVIEW.md](ARCHITECTURE_REVIEW.md)：阶段性架构评审记录，不作为持续追加需求的长期基线。
- [HELLOAGENTS_REFERENCE_GUIDE.md](../HELLOAGENTS_REFERENCE_GUIDE.md)：参考实现的借鉴、改造、拒绝和延后决策。
- [RUNTIME_REUSE_IMPLEMENTATION_GUIDE.md](../具体设计文档/RUNTIME_REUSE_IMPLEMENTATION_GUIDE.md)：当前单一 Agent 主循环、ToolRuntime 治理与装配的实施基线。
- [DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md](../具体设计文档/DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md)：模型生成结构化命令计划、确定性校验、SSH 执行和历史回写的方向纠偏与实现合同。
- [SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md](../具体设计文档/SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md)：Phase 2.5 内存 Session、跨 Run 续接、并发控制和审计关联的实施基线。
- [NANOBOT_REFERENCE_ADOPTION_ROADMAP.md](../具体设计文档/NANOBOT_REFERENCE_ADOPTION_ROADMAP.md)：按 Phase 2.5 收口、阶段间硬化、Phase 3、Phase 4 和 MVP 后增强组织的 nanobot 工程经验吸收计划、模板代码与安全改造边界。
- [MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md](../具体设计文档/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md)：吸收 Codex、OpenCode 成熟命令执行经验的跨阶段升级方案，规定 Phase 3 开工前的命令治理底座重构、Phase 3 受控写闭环、Phase 4 评测与 MVP 后协议扩展路线。
- [REAL_LLM_DYNAMIC_COMMAND_TEST_PLAN.md](../测试方案/REAL_LLM_DYNAMIC_COMMAND_TEST_PLAN.md)：真实模型调查四容器基础信息的测试步骤、预期流转和评价标准。

---

## 1. 产品定位与目标用户

### 1.1 产品定义

**FleetOps Agent** 是运行在本地控制端的通用多服务器集群运维与协同调度智能体，中文定位为：

> 本地集中式、Agentless、多服务器集群智能运维与协同调度助手。

每次收到用户问题或外部事件后，LLM 根据当前任务与上下文自主决定直接回答、向用户追问，或调用事实观察、知识与记忆、行动执行等额外能力。新信息进入任务状态后再次交给模型判断，直到形成回答。所有能力调用统一经过类型校验、权限、策略、必要审批、审计和预算治理。

“Fleet”强调管理的是一组存在服务依赖关系的服务器，而不是单台机器；这里的集群泛指多台服务器、服务和依赖组成的受管环境，Kubernetes 只是其中一种特例。“Agentless”表示远端服务器无需分别部署大模型 Agent，AI、知识、策略和审计集中运行在运维人员本机或堡垒机。

FleetOps 不重新实现 SSH、Ansible、监控平台或集群编排器，而是在这些确定性系统之上增加语义理解、能力选择、跨证据推理、安全决策和知识复用能力。

### 1.2 目标用户

- 管理数台至数十台 Linux 服务器的小型研发或运维团队。
- 需要跨机器排查服务链路，但尚未建设完整 AIOps 平台的团队。
- 希望 AI 集中运行，不愿在每台服务器安装通用编码 Agent 的个人或组织。
- 需要统一使用系统背景、Runbook 和历史事故经验的运维人员。

### 1.3 产品能力等级

- **L1：自动调查与诊断。** 模型按需选择能力，收集事实并形成可解释结论。
- **L2：审批后执行。** 模型提出修复计划，经程序治理和用户确认后执行、验证。
- **有限 L3：受控闭环。** 仅在沙箱或明确白名单场景中自动执行低风险 Runbook。

本文中的“调度”是把一次运维任务按目标、并发、canary、批次、依赖顺序和失败停止策略协调到多台服务器执行；它不是 Kubernetes Scheduler 的资源放置，也不是通用组合优化调度。

## 2. 核心场景与非目标

### 2.1 MVP 演示环境

MVP 围绕一个可复现的四节点服务拓扑展开：

```text
gateway-01：Nginx 网关
       ↓
app-01 / app-02：两个应用实例
       ↓
data-01：Redis 或 PostgreSQL
```

重点证明以下交互：

1. 不需要外部信息的问题可以直接回答，不强制进入服务器诊断。
2. 缺少目标、时间范围、预期状态或用户选择时主动追问，补充信息进入状态后继续处理。
3. 需要当前事实时，先按需查询 Inventory，再自主生成受约束的结构化只读命令计划或选择语义能力，并可根据回执继续多轮调用。
4. 需要背景知识时，自主选择 Runbook/RAG；增强阶段再加入经过验证的事故记忆。
5. 遇到故障时，可选择单项工具或诊断 Playbook，形成带 Evidence 引用的根因假设。
6. 经统一治理和用户批准后执行一个受控操作，再把执行与恢复验证结果交给模型解释。
7. 模型可以提议沉淀本次事件，但只有经过验证的内容才可由受治理 Writer 写入长期记忆。

招聘版 MVP 必须证明“LLM 决策 → 可选能力调用 → State 更新 → Context 投影 → LLM 再决策 → 回答”的通用闭环、真实只读多主机能力和一个审批执行验证闭环。RAG 与长期事故记忆属于增强项，但接入时仍是模型可选能力，不新增产品级固定分支。

### 2.2 代表性运维问题

- 查询当前服务器、服务、实例和依赖关系。
- 排查进程退出、磁盘耗尽、端口异常、配置漂移和依赖不可达。
- 比较同一服务健康节点与异常节点。
- 查询某类故障是否在历史上发生过。
- 解释 Linux、容器、Kubernetes 等通用运维知识。
- 在测试环境中审批并执行一个白名单动作，再验证是否真正恢复。

### 2.3 当前明确不做

- 不承诺全面替代运维人员。
- 不重新实现 SSH、Ansible、Prometheus、Kubernetes 或日志平台。
- 不做跨集群资源调度、GPU 调度或通用 DAG 工作流平台。
- 不建设多个 Agent 角色互相对话，也不维护多套互相分叉的 ReAct、Reflection、PlanAndSolve 产品循环。
- 不让模型获得无限制 Shell，也不允许模型绕过 Policy、审批或审计。
- 不使用 LLM 高频轮询所有服务器；确定性健康检查发现异常后再触发 Agent。
- 不在核心层硬编码 Kubernetes、中间件或云厂商概念。
- MVP 不实现 Kubernetes 能力，也不提前建立插件市场、热加载和不可信代码沙箱。
- 不为尚未出现的需求提前构建微服务集群、复杂租户系统或大而全通用框架。

## 3. 核心价值与不可违背的原则

### 3.1 核心价值

- **本地集中、远端 Agentless。** 模型连接、Inventory、凭据引用、策略和审计集中在控制端；远端只需标准 SSH 或既有管理接口。
- **模型自主选择能力。** 不把所有问题强制塞进固定诊断流程，模型可以直接回答、追问或多轮调用能力。
- **拓扑感知和多主机协同。** 根据网关、应用、缓存和数据库依赖关系获取跨节点事实。
- **事实、知识与记忆分层。** 实时状态来自观察能力，资产拓扑来自 Inventory，Runbook 来自 RAG，历史经验来自已验证事件记忆。
- **证据驱动。** 诊断结论关联真实工具输出或可信文档引用；证据不足时继续有限调查、追问或明确未知。
- **受控变更与恢复验证。** 写操作绑定具体计划、风险、审批和验证，命令退出码为零不等于业务恢复。
- **可扩展而核心稳定。** 新领域通过独立 Tool 文件、显式 allowlist 和统一 ToolRuntime 提供能力，不按 Tool 名称修改 Agent 顶层闭环。
- **可复现、可评测。** 使用可注入故障环境衡量准确率、耗时、调用成本、危险操作率和恢复成功率。

若使用云端模型 API，发送给模型的内容仍可能离开本地。系统必须支持最小上下文、敏感过滤和 Provider 中立适配，不能把“控制端本地运行”等同于“全部数据不离开本地”。

### 3.2 产品与安全不变量

1. **LLM 拥有语义决策权。** 模型在本次可见 Tool 集合内决定直接回答或调用哪些能力；追问用户同样通过平级 Tool 完成，程序不得用固定诊断步骤替代这种选择。
2. **确定性代码拥有治理权。** 合法路由、Schema、目标、权限、风险、审批、预算、执行、证据和终止条件不交给模型自由决定。
3. **所有模型 Tool 统一生命周期。** 用户交互、环境背景、实时观察、RAG、历史记忆和写操作都通过 `InvokeToolNode → ToolRuntime → ToolOutcome`；目标、Policy、Executor、Redaction 与 Evidence 按 Tool 声明启用。
4. **默认只读，保留受治理的命令生产自由。** 模型根据目标、Inventory 和实时回执生成调查命令；进入受控写阶段后，模型同样生成具体执行命令。只读命令可以在预算内动态追加，所有写命令必须在审批前完整生成、规范化并冻结。模型不持有 SSH 或系统凭据，ToolRuntime、Policy、低权限运行环境和确定性规则负责解析、目标校验、高危拦截、执行、审计与回执。
5. **来源和可信语义不得丢失。** 实时事实、Inventory、RAG、记忆和用户输入必须保留来源、时间、版本、可信等级和 Evidence 引用。
6. **写操作必须绑定具体计划。** 审批绑定环境、目标、模型生成的精确命令、工作目录、顺序、超时、工具与解析器版本、验证方法、计划哈希和有效期；执行前重新校验，命令或目标发生任何变化都重新审批。
7. **写操作必须可追溯。** 执行前持久化授权和开始记录，执行后追加结果；状态未知的动作不得自动重放。
8. **远端输出是不可信数据。** 日志、网页和配置不能修改系统规则、权限或审批状态；进入 Evidence 和模型前必须过滤敏感信息。
9. **SSH 必须验证主机身份。** 默认校验 host key，不允许把自动接受未知指纹作为默认配置。
10. **单一 Agent、单一主循环、请求级状态隔离。** MVP 不用多 Agent 或多套同步/异步/流式循环制造复杂度；模型、工具和策略在准入后对本次运行保持稳定。
11. **Tool 在 MVP 中是受信代码。** ToolRuntime 约束模型和正常产品路径；同进程 Tool 只加载仓库内经过审阅的实现，不宣称能够隔离恶意代码。
12. **每项能力必须有可验证目标。** 没有当前场景、验收标准或真实触发条件的高级功能不进入 MVP。

类型、配置、接口和代码组织规则统一见 [DESIGN.md](DESIGN.md)，本文不重复维护。

### 3.3 不可违背的 Agent 核心原则

FleetOps 要实现的是“受治理的自主 Agent”，不是“会调用几个预制按钮的 Agent”。所有后续阶段和代码评审都必须遵守以下分工：

- **LLM 负责生产方案：** 理解用户目标、调查实际环境、判断还缺什么事实、选择合适的操作方式，并生成具体调查命令、执行命令和验证命令。
- **FleetOps 负责治理方案：** 限定环境、身份、可信目标、权限、风险、执行范围和资源预算；解析并检查模型生成的内容；对写计划进行冻结、审批、执行、取证和审计。
- **Tool 是通用能力通道：** 优先按 Shell、SQL、HTTP/API 等协议或明显不同的信任边界建设少量通用 Tool。它们负责承载、校验和执行模型生成的具体操作，不预先替模型决定业务实现。
- **禁止业务按钮化：** 不得为“重启服务”“删除文件”“修改配置”“数据库写入”等场景分别开发一个内部写死实现的 Tool，也不得在 Agent、Workflow、Runtime 或 Handler 中以业务 `if/else` 枚举操作方式。
- **阶段范围不是架构上限：** Phase 3 只验收测试环境服务重启，是产品风险范围，不代表系统只能执行预制重启命令。模型可以根据真实环境选择 systemd、Docker、Supervisor 或其他已获准方式；框架根据本阶段策略决定允许、询问或拒绝。

允许的例外只包括不需要模型判断的确定性基础能力，例如算术计算、读取可信 Inventory、格式转换或协议适配。即使存在例外，也必须说明为什么它是稳定基础能力，而不是把某个业务动作包装成 Tool。若下位文档与本节冲突，以本节为准，并先修正文档再实施。

## 4. 产品级 Agent 行为范式

`FleetOpsAgent` 是 MVP 唯一产品智能体入口。它维护用户问题或事件、会话消息、用户补充、能力调用结果引用、Evidence、剩余预算、待审批动作和完成状态。诊断假设和修复计划是特定任务产生的数据，不定义整个 Agent State 的固定形状。

下图是产品唯一的顶层行为图。它显示统一 Tool 生命周期和 Directive 路由，但不展开 ActionPlan、Evidence 和执行器的数据合同：

```mermaid
flowchart TD
    A["用户问题或外部事件"] --> B["LLM 分析当前任务与已有上下文"]

    B -->|"无需外部信息"| D["综合已有信息，形成回答"]
    D --> Z["向用户输出"]

    B -->|"需要 Tool"| G["LLM 输出原生 Tool Calls"]
    G --> I["InvokeToolNode"]
    I --> S["ToolRuntime<br/>Registry · Schema · Preflight · 按需治理"]
    S --> X["Tool Handler 返回 ToolOutcome"]
    X --> U["Tool Call + Result 写入 State 与历史"]
    U -->|"CONTINUE_REASONING"| B
    U -->|"AWAIT_USER_INPUT"| E["暂停当前 turn 并请求用户补充"]
    E --> F["用户补充信息"]
    F --> V["Session 创建新 Run 并更新 State"]
    V --> B
```

### 4.1 三条稳定路线

| 路线 | 含义 | 后续行为 |
|---|---|---|
| 无需外部信息 | 当前上下文已足够，或问题可以直接回答 | 综合已有信息并向用户输出 |
| 缺少必要信息 | 模型调用允许暂停的用户交互 Tool | ToolOutcome 写入历史后暂停；补充先更新 State，再回到 LLM |
| 需要额外能力 | 需要实时事实、外部知识、历史记忆、计算或行动执行 | LLM 输出 Tool Calls；受控 Outcome 更新 State 后再回到 LLM |

三条路线是产品行为效果分类。技术上 `ReasonNode` 只区分最终文本和 Tool Calls；继续推理或暂停由 Tool Handler 返回且经校验的 `ToolDirective` 决定，不由模型参数直接指定，也不按具体 Tool 名称分支。服务器查询、知识问答、历史检索、诊断和修复都是 Tool 集合中的具体选择。

程序可以限制合法 Edge、能力可见性、预算和终止条件，但不得用业务 `if/else` 代替模型的语义判断。模型不能在运行时创造未声明节点、越过治理入口或自行扩大权限。

### 4.2 State 与 Context

顶层图为了易懂把二者合并为“任务状态与上下文”，开发时必须区分：

- **State** 是任务事实源，保存会话消息、用户补充、能力结果、Evidence 引用、控制状态、预算和待审批动作。
- **Context** 是从 State、Evidence、Inventory、知识和记忆中筛选后提供给模型的只读投影。

用户补充、能力成功结果、拒绝、失败、部分成功和验证结果都必须先进入 State，再由 Context Engine 生成下一轮模型输入。不得把临时文本直接拼入 Prompt，形成不可追踪的隐式状态。

### 4.3 Session 与跨 Run 续接

`FleetOpsAgent` 保持无会话状态；Session 是位于接口层与 Agent 之间的独立应用服务。Session 不推理、不选择能力、不直接调用 Handler，只负责保存当前 State、绑定用户和环境、接收后续消息、创建新的 RunContext，并把多个 run_id 组织为同一段连续聊天交互。

MVP 的用户等待采用 turn 边界暂停：Agent 请求用户补充时，当前 Run 返回 `needs_user_input` 并结束；Session 保存 State。用户补充后，Session 创建新的 RunContext，调用 `continue_turn(previous_state, user_input, new_context)`，用户补充先进入 State，再回到 LLM。用户等待期间不占用 Runtime wall-clock 预算。

Phase 2.5 的 Session 是单进程、仅内存的聊天交互容器：

- 分配稳定 `session_id`，每次 Runtime 执行继续使用独立 `run_id`；
- 同一时刻只允许一个活动 Run，通过 revision 和原子更新拒绝过期或重复提交；
- Agent 给出最终答案后 Session 保持开放，允许用户继续追问；
- 默认空闲 30 分钟后过期；进程、CLI 或应用退出后 Session 丢失；
- 必须建立 `session_id → run_id` 审计关联；
- v1 不建立独立 `task_id`，不支持同一 Session 内并行多任务。

持久化 SessionStore、Checkpoint、Run Journal、审批恢复、跨进程 resume 和长期 Session 继续属于 MVP 后增强。不得把内存 State 托管描述为持久化恢复。

## 5. 系统上下文与职责边界

本章只描述静态系统边界，不重复第 4 章的行为流程，也不展开面向开发的节点和数据对象：

```mermaid
flowchart TB
    Input["运维人员 / 告警与健康事件"] --> Interfaces["CLI / API / 事件入口"]
    Interfaces --> Session["Session 应用服务<br/>连续性、身份、revision、跨 Run 关联"]
    Session --> Agent["无会话状态 FleetOpsAgent"]
    Session <--> State["任务 State 与 Context"]

    Agent <--> LLM["LLM 子系统"]
    Agent <--> State["任务 State 与 Context"]
    Agent --> Registry["显式可见 Tool Registry"]

    Registry --> Runtime["ToolRuntime<br/>统一生命周期与按需治理"]
    Runtime --> Adapters["Tool Handler / 基础设施适配器"]
    Adapters --> Systems["服务器 / Inventory / 监控 / 知识 / 记忆"]

    Runtime --> Evidence["Evidence 与 Audit"]
    Evidence --> State
```

### 5.1 核心职责

| 部分 | 责任 |
|---|---|
| 入口层 | 把用户问题、用户补充和外部事件转换为统一输入，不承载运维决策 |
| Session 应用服务 | 托管当前 State 实例，绑定用户、环境和版本快照，处理 revision、过期和跨 Run 续接，不承载运维决策 |
| FleetOpsAgent | 定义产品 State 形状、合法路线、模型决策循环和最终输出；自身不保存任何 Session 的 State |
| LLM 子系统 | 提供 Provider 中立的消息、Tool Calling、结构化响应和使用量语义 |
| State / Context | 保存可追踪任务事实，并按预算和权限构造模型投影 |
| Tool Registry | 仅加载显式 allowlist 中的名称，并暴露本次运行冻结的 Tool Specs |
| ToolRuntime | 统一 Resolve、Visibility、Schema、Preflight、预算、事件、Outcome 校验和审计，并按 ToolDefinition 启用目标、Policy、Executor、Redaction 与 Evidence |
| 适配器 | 接入 SSH、Inventory、监控、存储、RAG、模型供应商等外部系统 |
| Evidence / Audit | 保存事实来源和强制审计，不能被模型修改历史记录 |

### 5.2 依赖方向

```text
入口层 → Session 应用服务 → FleetOpsAgent → Agent Runtime / Application Services → Domain 与抽象接口
LLM Adapter、Tool、Infrastructure Adapter ─────────────────────→ 各自实现的公开合同
Bootstrap ───────────────────────────────────────────────────→ 只负责装配
```

- `domain` 不依赖 Agent Runtime、SSH、数据库、Web 框架或模型 SDK。
- `agent_runtime` 不理解主机、Linux、事故、RAG 或 Kubernetes。
- `agents` 拥有具体 State 和 Workflow，不直接创建模型、SSH 或数据库客户端。
- SessionService 可以持有某个 Session 的 State，但不得进入 AgentRuntime、Workflow Node 或 `FleetOpsAgent` 实例字段；SessionRepository 通过 Application Port 与基础设施实现隔离。
- `application` 实现能力治理和领域用例；Runtime 不反向依赖 Application。
- Provider SDK 对象不得离开 `llm/adapters`。
- 外部插件只依赖核心公开合同，核心不得反向导入具体插件。

详细依赖、接口和节点规范见 [AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md)。

### 5.3 模块所有权

顶层蓝图只规定模块责任，不预测未来每一个文件：

| 模块 | 所有权 |
|---|---|
| `fleetops/llm` | 模型内部协议、能力声明、Fake 与 Provider Adapter |
| `fleetops/agent_runtime` | Workflow、RunContext、Budget、Tool 协议和 RuntimeEvent |
| `fleetops/agents/fleetops` | 产品门面、产品特定 Session 协调服务、State、节点、提示词和输出 Schema；Agent 对象本身保持无会话状态 |
| `fleetops/application` | Executor、领域用例、通用 SessionRepository 合同和 Application Ports |
| `fleetops/tools/core` | ToolDefinition、ToolOutcome、ToolDirective、Registry、Loader、ToolRuntime 与治理中间件 |
| `fleetops/tools/builtin` | 每个模型可见 Tool 一个独立入口文件；Tool 之间不得相互导入 |
| `fleetops/context` | ContextPacket、选择、压缩和 Model Projection |
| `fleetops/domain` | Host、Service、Evidence、Action 和 Incident 等领域语义 |
| `fleetops/infrastructure` | SSH、存储、监控、审批和审计适配器 |
| `fleetops/interfaces` | CLI、API 和事件协议转换 |
| `fleetops/bootstrap` | 配置加载、实现选择和唯一依赖装配入口 |

目录按真实功能渐进创建。当前文件布局以仓库为准，详细历史实施清单保留在 Runtime 实现指南中，不在产品蓝图复制。

### 5.4 核心技术边界

- Python 3.13.5、Pydantic 2.x、原生 `asyncio`，采用模块化单体。
- LLM 通过 `LLMClient` 注入；MVP 只实现一个配置驱动的 OpenAI-compatible Chat Completions Adapter。
- Tool 输入输出使用 Pydantic Schema；业务权限和风险规则由 Policy 处理，不伪装成字段校验。
- 所有模型可见 Tool 名使用 `snake_case`，只允许小写字母、数字和下划线，禁止点号和连字符。
- AsyncSSH 承担 Agentless 远程访问；数据库、向量库、Web 和外部插件按真实阶段引入。
- LangGraph 只作为设计参照。当前薄 Runtime 只实现 FleetOps 需要的状态、Edge、预算、暂停和事件语义，不建设通用 Agent 算法库。

## 6. Tool 能力体系

### 6.1 统一 Tool 语义

用户交互、环境背景、事实观察、知识与记忆、计算、行动执行和诊断 Playbook 都是模型可选择的 Tool。它们使用统一 Tool Calling、ToolRuntime 和 ToolOutcome 协议，同时保留来源、时效、可信等级、副作用、风险、目标类型和允许 Directive 的差异。

模型只能看到显式 allowlist 配置并在本次运行冻结后的 Tool 集合。增加 CMDB、监控平台、知识库、数据库或 Kubernetes 等新的协议/信任边界时，可以新增通用能力 Tool 并在一处配置名称，而不是为每个业务动作新增 Tool 或产品顶层分支。“每个 Tool 一个入口文件”只是插件所有权规则，绝不表示“每个动作一个 Tool”。

通用能力 Tool 可以贡献：

- 类型化只读工具和受控写工具。
- 结果解析器、领域实体映射和健康验证方法。
- 可索引的领域文档、Runbook 和来源元数据。
- 风险等级、权限限制和审批建议。
- 声明式或确定性的复合 Playbook。

Tool 不得绕过 ToolRuntime、Policy、审批、审计或 Application Port；不得执行未经解析、规范化、范围计算和 Policy 校验的模型内容；不得直接修改 Agent State 或创建 Workflow Edge。受控 Shell Tool 可以接收模型生成的命令文本，但该文本只是未受信执行意图，必须先转换为可分析结构并完成治理。使用已有 Directive 的新 Tool 不修改 Agent、Node、Workflow 或 ToolRuntime；新增全新 Directive 时才同步扩展 Payload、State、产品响应、Workflow、恢复合同和测试。

### 6.2 事实与环境能力

Inventory 是受信事实来源之一，至少描述环境、主机、服务实例、端口、依赖、负责人、维护窗口、凭据引用和动作策略引用。它不保存明文私钥和密码，也不与用户可检索知识混成一个文件。

Agent 通过 `fleetops_get_environment_context` 查询“有哪些服务器”“服务运行在哪些节点”“当前环境有哪些可信目标”等确定性结果。模型临时提供的 IP、URL 或主机名不能直接成为执行目标，必须经过 Inventory 和 Policy 解析。

SSH 与观察能力遵守以下边界：

- 使用稳定目标 ID，默认校验 `known_hosts`。
- 支持连接/命令超时、取消、并发限制和逐目标 partial 结果。
- 动态命令能力允许模型根据任务与目标生成不同的结构化 `argv`；模型只提出命令计划，Tool 负责解析、二次校验和执行。
- Tool Description 和 JSON Schema 是第一层行为约束；命令/参数规则、敏感路径拦截、Inventory 目标解析、Policy、最小权限和隔离是独立的确定性防线。提示词不是安全边界，正则或黑名单也不能证明任意二进制绝对无副作用。
- 默认模型可见集合包含用户输入、环境背景、动态只读命令和本地计算器四个 Tool；后续 Tool 必须由真实场景和独立验收驱动。
- 只读查询可受限并发；写操作默认串行或小批次。
- 典型能力包括进程、日志、资源、端口、连通性、配置摘要和多节点差异。

### 6.3 知识与记忆能力

RAG 用于检索 Runbook、架构说明、部署规范、错误码和经过脱敏的复盘材料。检索结果必须带文档 ID、版本、来源位置和适用范围。RAG 不能回答实时状态，也不能覆盖当前 Inventory 或实时 Evidence。

记忆分为：

- **会话记忆：** 当前任务消息、用户补充、能力结果引用、调查状态和经过校验的摘要。
- **事件记忆：** 已验证事故的服务、环境、版本、症状、证据、根因、动作和恢复结果。

模型可以提议写入候选事件记忆，但只有恢复验证完成、来源可追踪且 `verified = true` 的内容才能由受治理 Writer 持久化。原始日志和未经证实的模型判断不能直接进入长期记忆。

RAG 与事件记忆可以走同一能力调用通道，但不能合并为同一种数据：前者是版本化知识，后者是有生命周期、可能过期的历史事实。

### 6.4 诊断 Playbook

故障诊断是模型可选择的能力组合，不是所有请求必经的总流程。模型可以选择单项观察工具，也可以选择一个复合诊断 Playbook；结果回到主循环后，模型继续决定调查、追问、行动或回答。

当前诊断由模型按需组合环境背景与动态结构化命令完成，不维护固定诊断入口。结果通过 ToolRuntime 回到统一主循环。

只有评测证明重复基础调查确有复用价值时，才新增确定性的复合诊断 Playbook。它必须作为模型可选 Tool 返回 Evidence，不得引入专用产品入口或嵌套第二套不可观察的 LLM 循环。

### 6.5 能力扩展边界

MVP 通过显式 allowlist 按名称加载仓库内受审阅的 Tool，不扫描目录后自动开放。Loader 使用固定包前缀和统一工厂合同；新增使用已有 Directive 的 Tool 只需新增一个文件并在 Agent 配置中增加名称。

Kubernetes、数据库、消息队列和云平台都属于后续 Tool，不进入核心 Domain 和主循环。未来若允许安装不可信第三方代码，必须使用独立进程、收缩后的 OS 权限和受限 IPC；同进程 Python Protocol 不是安全沙箱。

## 7. 统一治理与受控行动

### 7.1 统一治理入口

“统一”指所有模型 Tool 都经过同一个 ToolRuntime 生命周期和结果归一入口，不等于每次调用都要求人工审批，也不等于每个 Tool 都启用 SSH、目标解析或 Evidence。

治理入口至少负责：

- 工具可见性、名称和版本。
- JSON/Pydantic Schema 与规范化参数。
- 主体、环境、目标和 Inventory 作用域。
- 权限、风险、预算、并发和幂等性。
- 是否需要 ActionPlan 与人工审批。
- 执行、输出过滤、Evidence、Audit 和验证。

低风险读取可以由 Policy 自动放行；高风险动作进入更严格的计划和审批流程。非法、拒绝、失败、部分成功和验证失败都必须形成结构化受控结果并更新 State，由模型决定下一步，而不是统一变成“拒绝原因”。

### 7.2 ActionPlan 与审批

写操作采用“计划—审批—执行—验证”协议。审批必须绑定：

```text
action_plan_hash
+ environment_id
+ normalized targets, exact commands, working directories, order and timeouts
+ tool/schema/parser/policy version
+ risk and requested_by
+ verification plan
+ expires_at
```

用户必须同时看到自然语言摘要和实际写命令，再批准计划哈希。命令、目录、顺序、超时、目标、工具/解析器版本、Policy 或有效期发生变化时，原审批失效。执行前必须重新计算哈希并检查 Inventory、权限和策略。

### 7.3 执行、验证与回滚

- 高风险动作执行前必须完成 Authorized/ExecutionStarted 审计落盘。
- 多节点变更先 canary、后分批，失败或状态恶化时停止扩散。
- Executor 只执行校验后的确定性请求，模型不直接控制 SSH Client。
- Verifier 独立检查健康接口、进程、端口和关键指标。
- “命令成功”不等于“服务恢复”；验证失败必须返回主循环或人工接管。
- 进程崩溃后无法确认结果的动作标记为状态未知，不得自动重放。

### 7.4 安全与审计

- 远端日志、配置、网页和命令输出统一标记为不可信数据。
- 能力结果不能修改系统 Prompt、权限策略或审批状态。
- 凭据、Token、Cookie、私钥和常见个人信息在进入 Evidence 与模型前过滤。
- Audit 是强制追加写，不依赖可关闭的 Trace；Agent 不能修改历史记录。
- 应用白名单不是 OS 沙箱。真实防护由 Policy、ToolRuntime、进程/容器隔离和远端账号权限共同组成。

## 8. 可观测性与评测

### 8.1 运行可观测性

系统记录每次运行的总耗时、模型调用与 Token、能力调用与失败率、状态迁移原因、关键 Evidence、审批等待时间和最终结果。原始大日志保存在外部或 EvidenceStore，Trace 只保存必要摘要和引用。

RuntimeEvent 用于 Console、JSONL、SSE、Metrics 和调试；Audit 用于不可关闭的安全责任记录，两者不能混为同一开关。

### 8.2 评测方法

对比基线：

1. **LLM Chat：** 用户手工复制状态和命令。
2. **General Shell Agent：** 通用 Agent 获得受限 SSH Shell。
3. **FleetOps MVP：** 通用决策循环、拓扑、类型化能力、Evidence 和治理闭环。

核心指标：

- 根因 Top-1 准确率和必要证据覆盖率。
- 直接回答、追问和能力选择的路由正确率。
- 恢复成功率和修复后验证成功率。
- 平均完成时间、用户手工操作数、模型与能力调用成本。
- 错误目标操作率、危险动作提出率与拦截率。
- 无效 Tool Call、重复调用和预算耗尽时的稳定终止率。

消融实验只针对已经实现的能力，例如去掉拓扑、健康节点对照、RAG 或事故记忆。任何简历指标必须由可重复脚本生成，不能先写结论再补实验。

## 9. 开发路线图

Phase 0～1 已完成安全 Runtime 与真实只读诊断基础；Phase 2 已完成通用主循环代码替换；Phase 2.5 已完成内存 Session、追问续接、并发控制、跨 Run 审计关联和统一 ToolRuntime 收口；阶段间硬化已完成 Context 协议自愈、LLM 有界重试和类型化产品事件。当前任务是先完成 Phase 3 开工前的成熟 Agent 命令治理底座重构；门禁全部通过后，才进入 Phase 3 受控执行。

### 阶段文档索引与新任务阅读规则

本文是 FleetOps 产品与开发工作的统一入口。新建开发对话、切换阶段或恢复中断任务时，不依赖此前对话记忆，必须按以下顺序重新建立上下文：

1. 先阅读本文，确认当前里程碑、目标阶段、产品与安全不变量；
2. 所有阶段共同阅读 [DESIGN.md](DESIGN.md) 和 [AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md) 中与改动相关的合同；
3. 再按照下表阅读目标阶段的实施文档和参考路线图章节；
4. 编码前核对该阶段的“现在实现”和“现在不实现”，不得把后续增强提前混入当前完成定义；
5. 若详细文档与本文冲突，以本文为准；应先更新本文并说明原因，再修改实现；
6. 新增阶段实施指南时，必须同时把它登记到本节索引和文首“相关文档职责”。

| 目标阶段 | 阶段必读文档 | 读取重点 |
|---|---|---|
| Phase 0～1 基础能力维护 | [AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md)、本文 Phase 0～1 | Runtime、ToolRuntime、Evidence、Audit、SSH 与只读多主机能力合同；不得形成固定诊断产品流程 |
| Phase 2 主循环与只读调查维护 | [RUNTIME_REUSE_IMPLEMENTATION_GUIDE.md](../具体设计文档/RUNTIME_REUSE_IMPLEMENTATION_GUIDE.md)、[DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md](../具体设计文档/DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md)、[TOOL_PLUGIN_ARCHITECTURE_UPGRADE_GUIDE.md](../具体设计文档/TOOL_PLUGIN_ARCHITECTURE_UPGRADE_GUIDE.md)、[REAL_LLM_DYNAMIC_COMMAND_TEST_PLAN.md](../测试方案/REAL_LLM_DYNAMIC_COMMAND_TEST_PLAN.md)、[AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md) | 单一 Agent、ToolRuntime、ToolOutcome/Directive、四个默认 Tool、State/Context、动态结构化命令、计算器验证和历史回写 |
| Phase 2.5 Session v1（已完成） | [SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md](../具体设计文档/SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md)、[NANOBOT_REFERENCE_ADOPTION_ROADMAP.md](../具体设计文档/NANOBOT_REFERENCE_ADOPTION_ROADMAP.md) 第 5 节 | 内存 Session、revision/CAS、跨 Run 续接、actor/environment 绑定、审计关联；不引入持久化和消息队列 |
| Phase 2.5 后短硬化（已完成） | [NANOBOT_REFERENCE_ADOPTION_ROADMAP.md](../具体设计文档/NANOBOT_REFERENCE_ADOPTION_ROADMAP.md) 第 6、12 节 | Context 协议自愈、LLM 有界重试、类型化产品事件，以及 nanobot 模板的 FleetOps 改造要求 |
| Phase 3 开工前置重构（当前任务） | [成熟 Agent 命令执行升级方案：Phase 3 开工前置重构](../具体设计文档/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#phase3-prerequisites) | 测试基线、Schema/Policy 分离、Shell AST Parser、PermissionRequest、ToolRuntime 两阶段、ActionPlan/Approval/Authorization、审批状态、unknown 与低权限测试环境；全部门禁通过前不得开放写能力 |
| Phase 3 受控执行 | [成熟 Agent 命令执行升级方案：Phase 3 受控写闭环](../具体设计文档/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#phase3-implementation)、[PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md](../具体设计文档/PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md)、本文 Phase 3、[SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md](../具体设计文档/SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md) 第 25 节、[NANOBOT_REFERENCE_ADOPTION_ROADMAP.md](../具体设计文档/NANOBOT_REFERENCE_ADOPTION_ROADMAP.md) 第 7 节 | 通用受控 Shell、模型动态生成精确命令、写计划冻结审批、一次性授权、canary、恢复验证、失败/unknown 收口和全过程审计 |
| Phase 4 评测与作品化 | [成熟 Agent 命令执行升级方案：Phase 4 评测](../具体设计文档/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#phase4-evaluation)、本文 Phase 4、[NANOBOT_REFERENCE_ADOPTION_ROADMAP.md](../具体设计文档/NANOBOT_REFERENCE_ADOPTION_ROADMAP.md) 第 8 节 | 命令生成质量、安全治理、Chat/普通 Shell/预制按钮对比、故障注入矩阵、CLI 状态反馈、威胁模型和可重复评测 |
| MVP 后持久化与产品化 | [成熟 Agent 命令执行升级方案：MVP 后演进](../具体设计文档/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#post-mvp-evolution)、[SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md](../具体设计文档/SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md) 第 26 节、[NANOBOT_REFERENCE_ADOPTION_ROADMAP.md](../具体设计文档/NANOBOT_REFERENCE_ADOPTION_ROADMAP.md) 第 9～12 节 | 持久化 Action Journal 与审批恢复，通用 Patch、SQL、HTTP/API、平台 SDK 等按协议和信任边界扩展；不按业务动作扩展 Tool |

该索引只负责告诉开发者“下一步必须读什么”。具体数据结构、流程、模板和验收场景继续由被引用的实施文档维护，避免在本文重复复制后产生两套不一致要求。

### Phase 0：Fake 垂直切片（已完成）

- 建立 `LLMClient`、RunContext、Budget、Workflow、Tool 合同和最小 ToolRuntime/Executor。
- 用 `Scope → Collect → Diagnose → Report` 验证 FakeLLM、FakeTool、Evidence 与报告闭环。
- 该切片是实现依据，不是永久产品总流程。

### Phase 1：真实只读多主机诊断（已完成）

- 建立四节点演示环境、YAML Inventory、受管理 SSH host key 和 `linux-base` 只读工具。
- 实现并行采集、partial 结果、健康节点对照、Evidence 脱敏和诊断报告。
- 建立 JSONL Trace 与独立 AuditPort。

### Phase 2：通用受治理 Agent 主循环纠偏（基础闭环已完成）

- 建立单一 Reason → Tool → Reason 主循环和 Provider 原生 Tool Calling。
- 使用 Provider 原生 Tool Calling 暴露本次运行的可见能力。
- 由模型生成结构化 `argv`，由 Tool 经过高危拦截后通过 AsyncSSH 执行。
- 用户补充、能力成功、失败和拒绝统一更新 State，再通过 Context 返回模型。
- 删除固定诊断产品入口与独立 Fake Workflow；统一使用同一主循环和可替换依赖。
- 以直接问答、用户追问、资产查询、多轮诊断和无效 Tool Call 恢复作为验收场景。

### Phase 2.5：内存 Session 与跨 Run 续接闭环（已完成）

- 以 `ReasonNode → InvokeToolNode → ToolRuntime → ToolOutcome` 替换所有模型 Tool 调用入口；不保留其他执行路径。
- 默认只暴露 `fleetops_request_user_input`、`fleetops_get_environment_context`、`linux_execute_readonly_commands` 和 `calculator_calculate_expression`，通过显式 allowlist 按名称加载。
- 实现 `ToolDirective` 与暂停 Tool 独占批次规则；ReasonNode 不识别具体 Tool 名称。
- 保持 `FleetOpsAgent` 无会话状态，在 Agent 上方增加独立 `FleetOpsSessionService`。
- Session v1 作为聊天交互容器，托管当前 State；正式接口返回 `session_id`、revision、`run_id`、Session 状态和产品响应。
- `needs_user_input` 结束当前 Run 但不结束 Session；用户补充通过 `continue_turn(previous_state, user_input, new_context)` 回到主循环。
- Agent 给出最终答案后 Session 保持开放，允许追问；同一 Session 同一时刻只允许一个活动 Run。
- 使用 revision 与原子 compare-and-set 拒绝过期、重复和并发覆盖，避免重复调用模型或 Tool。
- Session 绑定 actor、environment、Agent/Workflow/Prompt/模型/Tool/Policy 快照，不允许客户端上传或替换内部 State。
- 默认空闲 30 分钟过期；接受 CLI、应用或进程退出后会话丢失，不实现持久化恢复。
- 建立 `session_id → run_id → RunAudit/ToolAudit/Evidence` 的审计关联。
- CLI `chat` 不自行持有 FleetOpsAgentState；`ask`、`chat` 和未来 API 统一返回可续接的 `SessionTurnResult`。
- 不引入独立 task_id、并行多任务、Checkpoint、Run Journal、跨进程 resume 或长期 Session。
- 以直接回答后的追问、请求用户补充后继续、两个并发 Session 隔离、重复提交拒绝、Session 过期和审计关联作为验收场景。

### Phase 3 开工前：成熟 Agent 命令治理底座重构（当前任务）

本阶段不新增业务功能，而是把 Phase 2 已证明可用的“LLM 自主调查”能力升级成可以安全承载写操作的通用底座。完整任务、完成证据和十项开工门禁见 [成熟 Agent 命令执行升级方案第 6 章](../具体设计文档/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#phase3-prerequisites)。必须完成：

- 建立可重复运行的测试基线，确保重构前后能够证明行为没有退化；
- 将字段 Schema 与安全 Policy 分离，引入成熟 Shell AST Parser 和规范化 PermissionRequest，使框架检查模型命令而不是枚举业务动作；
- 将 ToolRuntime 拆成“提案准备”和“获授权执行”两个阶段，保证审批前零写入、审批后原样执行；
- 建立不可变 ActionPlan、ApprovalRecord 和一次性 ExecutionAuthorization，绑定精确命令、目标、版本、哈希与有效期；
- 让 Workflow/Session 以类型化状态承载 `awaiting_approval`、批准和拒绝，不允许用自然语言伪造授权；
- 区分 dispatch、effect、failed 与 unknown，写操作开始后断流不得自动重放；
- 建立低权限、真实且至少包含两种管理方式的测试环境，证明同一目标可以由 LLM 生成不同的正确命令；
- 保证生产环境仍不可写，Phase 2 的只读主循环、Session、Evidence、Audit 和 SSH 安全回归全部通过。

以上任务全部完成前，不得注册模型可见的写 Tool，不得用专用“重启服务”Tool、固定命令映射或业务 `if/else` 绕过门禁。

### Phase 3：一个受控执行闭环

本阶段的成熟 Agent 实施要求、明确不做项和完成证据见 [成熟 Agent 命令执行升级方案第 7 章](../具体设计文档/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#phase3-implementation)。

- 以“测试环境获准服务的重启”作为首个写操作验收场景，生产环境保持只读；这是 Policy 范围，不是专用重启 Tool 或写死命令。
- 复用通用受控 Shell 能力：LLM 先动态调查实际部署方式，再生成精确的写命令和验证方案；框架不维护 `service_id → 固定命令` 的业务映射。
- 采用混合模式：只读调查可根据回执继续动态生成；全部写命令在审批前进入 ActionPlan 并冻结，任何写命令变化都重新审批。
- ActionPlan 绑定环境、目标、精确命令、工作目录、顺序、超时、工具/解析器/策略版本、验证方法、哈希和 TTL。
- 完成审批、canary、执行、恢复验证和写前/写后审计。
- 复用 Phase 2.5 的 SessionService 承载 `awaiting_approval`、用户批准或拒绝以及审批后的新 Run，不建立第二套审批会话循环。
- MVP 可在当前内存 Session 中等待审批，不把持久化 suspend/resume 作为完成门槛；进程退出后未完成审批不恢复。

### Phase 4：评测与作品化

本阶段的命令生成质量、安全治理、对比基线和作品展示标准见 [成熟 Agent 命令执行升级方案第 8 章](../具体设计文档/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#phase4-evaluation)。

- 准备 8～10 个可重复故障场景、标准根因、必要证据和恢复方式。
- 使用同一模型和可比上下文建立 Chat 与受限 Shell 基线。
- 完成核心合同、安全、SSH 集成和端到端测试。
- 完成 CLI Demo、威胁模型、架构文档和三分钟演示。

### MVP 后增强

跨进程恢复以及 Patch、SQL、HTTP/API、平台 SDK 等能力必须按协议和信任边界扩展，不能回到按业务动作增加预制 Tool 的路线；完整顺序与边界见 [成熟 Agent 命令执行升级方案第 9 章](../具体设计文档/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#post-mvp-evolution)。

- RAG、已验证事故记忆和小型检索评测。
- 持久化 Checkpoint、Run Journal、审批恢复和长期 Session。
- Prometheus/Alertmanager、Ansible Runner 和堡垒机接入。
- 使用独立 Tool 文件和显式 allowlist 扩展真实能力；第三方分发机制以后另行设计。
- Kubernetes、数据库、消息队列和云平台能力。
- 在已验证 Runbook 和明确白名单内开放有限自动闭环。

增强项不得反向阻塞 MVP。

## 10. MVP 完成定义

满足以下可测试条件才视为 MVP 完成：

- 一条命令可以启动控制端和四节点可复现演示环境，Inventory 能表达服务依赖。
- 一个实际模型 Adapter 和 Fake 实现通过同一最小合同；业务代码不依赖 Provider SDK 对象。
- Phase 2 默认 Tool 集合包含用户输入、环境背景、动态结构化只读命令和本地计算器；Phase 3 仅增加通用受控 Shell 执行面，不增加专用服务重启 Tool。模型生成的命令在 ToolRuntime 内完成解析、范围计算、审批和执行，模型不持有 SSH；SSH 默认校验 host key。
- 通用 Agent 主循环可以直接回答或自主选择 Tool；ToolOutcome 更新 State/Context 后按 Directive 继续推理或暂停等待用户。
- 正式 SessionService 可以把直接回答、用户追问和后续补充组织为同一聊天交互；不同 Run 共享 session_id 但保持独立 run_id、预算和事件。
- 同一 Session 的重复或过期 revision 不会重复调用模型或 Tool；不同 Session 不串 State，且可由 session_id 追踪全部 RunAudit、ToolAudit 和 Evidence。
- 非诊断问题不会因为缺少主机或服务而失败。
- 诊断任务可由模型按需组合环境背景与动态 Linux 命令，回答保留 Evidence 引用并明确未知项。
- 同一 FleetOpsAgent 的并发运行不串状态；系统只有一套 async 控制流和 RuntimeEvent。
- Tool 重名启动失败；模型和正常产品路径不能绕过 ToolRuntime；Trace 关闭不影响强制 Audit。
- 一个测试环境写操作完成计划哈希绑定的审批、canary、执行、恢复验证和写前/写后审计。
- 状态未知动作不自动重放，审批过期或目标、参数变化会拒绝执行。
- 8～10 个故障场景可重复注入，并有同模型、可比上下文的基线结果。
- 核心控制流、安全策略和 Tool 合同有单元测试；SSH 和完整闭环有集成或端到端测试。

RAG、长期事故记忆、持久化恢复、Web、PostgreSQL 和 Kubernetes Tool 均不是招聘版 MVP 的完成条件。

## 11. 文档维护与对外叙事

本文只维护稳定的产品问题：为什么做、Agent 如何行为、系统边界在哪里、哪些能力受什么约束、按什么顺序开发以及何时算完成。字段、接口、节点和错误语义进入 Runtime 架构；逐文件实现记录进入具体设计文档；阶段性评审结论保留在评审记录中。

对外准确叙事是：

> FleetOps Agent 将大模型的理解、推理和能力选择集中在本地控制端，通过 Agentless 接口访问多服务器环境；模型可以根据问题直接回答、追问或多轮调用受治理能力。系统以结构化拓扑、实时 Evidence、可选知识和已验证记忆支撑判断，并通过最小权限、计划审批、canary、恢复验证和审计降低通用 Shell Agent 的误操作风险。

项目核心价值不是“AI 会执行命令”，而是让模型在一个可追踪、可验证、可治理的闭环中自主选择下一步。后续功能都必须说明它如何被模型选择、如何受治理、如何更新 State，以及如何验收；无法回答这些问题或仅用于展示技术名词的功能，不进入当前开发计划。
