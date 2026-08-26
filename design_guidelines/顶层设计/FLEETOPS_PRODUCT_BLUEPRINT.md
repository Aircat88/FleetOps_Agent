# FleetOps Agent 产品与开发纲领

> 文档状态：Phase 9.1B 已完成基线；Phase 10 产品决策已冻结、待实施
>
> 产品阶段：Phase 10 FleetOps 能力强化（待实施）
>
> 当前里程碑：Phase 0～9.1B 已完成；Phase 10 已冻结 Windows 本机单用户、五类 Tool、管理 UI 和直连 Linux 多服务器只读路线。
>
> 最近更新：2026-08-26

> 阶段完成注释：Phase 7、Phase 7.1、Phase 7.2、Phase 8.1、Phase 8.1.1、Phase 8.2、Phase 8.3 和 Phase 9.1B 均以“实现、持久化事实、验收测试和运行边界闭合”为完成标准。文档中保留的“未实现/unsupported/基线问题”仅表示产品明确不支持的能力或历史审计证据，不表示当前阶段尚未完成。
>
> 文档作用：统一产品定位、Agent 范式、系统边界、开发优先级和验收标准。实现如与本文冲突，应先更新本文并说明原因。

文档分工：

- 本文维护产品定位、稳定边界、阶段顺序和完成定义。
- [DESIGN.md](DESIGN.md) 维护跨阶段工程原则与代码评审清单。
- 具体合同、实施指南、测试方案和阶段评审统一按阶段归档在 `具体设计文档/`，入口见[第 9 章](#9-开发路线图与文档索引)。

`顶层设计/` 只保留本文与 `DESIGN.md`。阶段文档不得在顶层重复维护同一份实现要求。

---

## 1. 产品定位与目标用户

### 1.1 产品定义

**FleetOps Agent** 是一款以自然语言对话为入口的通用任务型智能 Agent，中文定位为：

> 能直接回答问题，也能规划、执行和验证本地 Coding、文件、命令与远程 SSH 任务的通用 Agent；多服务器协作、精确审批、Evidence、审计和安全治理是其差异化能力。

每次收到用户问题或外部事件后，LLM 根据当前任务与上下文自主决定直接回答、向用户追问，或调用事实观察、知识与记忆、行动执行等额外能力。新信息进入任务状态后再次交给模型判断，直到形成回答。所有能力调用统一经过类型校验、权限、策略、必要审批、审计和预算治理。

“Fleet”不再限制产品只能处理运维问题，而是强调它能在同一任务中协调本地工作区与多台远程机器。远端保持 Agentless：无需分别部署大模型 Agent，模型、计划、凭据引用、策略和审计集中运行在用户本机控制端。

FleetOps 不重新实现编辑器、Git、SSH、Ansible、监控平台或集群编排器，而是在这些确定性工具之上增加语义理解、任务规划、能力选择、跨证据推理、治理和验证。

### 1.2 目标用户

- 需要自然语言 Coding、文件修改、命令执行和结果验证的本机单用户。
- 需要一次任务同时修改本地项目和远程服务器的开发者或运维人员。
- 管理数台至数十台 Linux 服务器，希望 AI 集中运行而不在远端部署 Agent 的个人或小型团队。
- 重视高风险命令审批、可追溯证据和多主机失败控制的用户。

第一版只支持本机单用户，不建设账户、角色、多租户和团队权限。

### 1.3 产品能力等级

- **L1：对话与调查。** 模型直接回答，或按需读取本地/远程/网页事实并形成可解释结论。
- **L2：默认精确审批任务。** 模型按需规划并提出本地或远程动作；Runtime 把每个副作用调用冻结为精确 `PreparedAction`，用户批准后执行同一对象，任何材料变化都重新审批。
- **L3：高度自动化 Session。** 用户冻结当前工作区和机器范围后，范围内命令无条件执行，范围外必须先扩权；该模式是应用层授权，不是 OS sandbox。

本文中的“调度”是把一次任务按本地/远程目标、依赖顺序、canary、验证和失败停止策略协调执行；它不是 Kubernetes Scheduler，也不是通用 DAG 平台。

## 2. 核心场景与非目标

### 2.1 Phase 5 基线验收场景

Phase 5 至少通过以下四类完整场景证明产品身份：

1. **自然对话：** 不需要工具的问题直接回答，后续追问保留同一 Session 上下文。
2. **本地 Coding：** 读取项目规则与代码，使用结构化文件 Tool 修改文件，展示真实 diff，执行与用户目标相称的验证。
3. **混合本地/远程：** 例如本地编写 UDP 发包器，通过 SFTP/SSH 在远端部署接收器，并以真实收发输出验收。
4. **治理与恢复：** 默认模式完成精确/复用审批和动作变化再审批；高度自动化模式验证范围授权；程序重启后恢复 Session，等待中的动作继续绑定原对象，未知外部效果不会被错误重放。

既有四节点服务拓扑继续作为多主机 canary、失败停止、恢复验证和 Evidence 的差异化验收环境，但不再定义产品全部场景。Phase 7 先交付本机单用户浏览器 WebUI；RAG、长期事故记忆、桌面封装和多 Agent 继续按真实需求排序。

### 2.2 代表性任务

- 解释代码、系统、网络或其他通用问题。
- 阅读项目并完成脚本、缺陷修复、重构或验证任务。
- 在同一任务中修改本地文件、执行构建/测试，并通过 SSH/SFTP 协调远端机器。
- 查询服务器、服务和依赖，排查进程、磁盘、端口、配置和网络故障。
- 对多台机器执行 canary、分批操作和恢复验证。
- 读取网页资料并将来源、限制和结果纳入任务证据。

### 2.3 当前明确不做

- 不承诺全面替代开发者或运维人员。
- 不重新实现编辑器、Git、SSH、Ansible、Prometheus、Kubernetes 或日志平台。
- 不做跨集群资源调度、GPU 调度或通用 DAG 工作流平台。
- 不建设多个 Agent 角色互相对话，也不维护多套互相分叉的 ReAct、Reflection、PlanAndSolve 产品循环。
- 不允许模型、项目文件、网页或远程输出绕过 Session 范围、Policy、审批、凭据隔离或审计。
- 不使用 LLM 高频轮询所有服务器；确定性健康检查发现异常后再触发 Agent。
- 不在核心层硬编码 Kubernetes、中间件或云厂商概念。
- Phase 5 不实现 Kubernetes 专用能力，也不提前建立插件市场、热加载、MCP、LSP、多 Agent 或不可信代码沙箱。
- Phase 5 不建设交互式 PTY、浏览器自动化、Session fork/revert 和同 Session 多持久后台进程平台。
- 不为尚未出现的需求提前构建微服务集群、复杂租户系统或大而全通用框架。

## 3. 核心价值与不可违背的原则

### 3.1 核心价值

- **本地集中、远端 Agentless。** 模型连接、Inventory、凭据引用、策略和审计集中在控制端；远端只需标准 SSH 或既有管理接口。
- **模型自主选择能力。** 不把所有问题强制塞进固定诊断流程，模型可以直接回答、追问或多轮调用能力。
- **本地与远程同一任务。** Coding、文件、Shell、SFTP、SSH 和多主机协同共享同一 Agent Loop、ToolCall、PreparedAction 与结果合同。
- **拓扑感知和多主机协同。** 根据机器角色、服务依赖和用户目标组织跨节点事实、canary 和验证。
- **事实、知识与记忆分层。** 实时状态来自观察能力，资产拓扑来自 Inventory，Runbook 来自 RAG，历史经验来自已验证事件记忆。
- **证据驱动。** 任务结论关联真实文件 diff、工具输出或可信引用；证据不足时继续有限调查、追问或明确 unknown。
- **两种清晰授权。** 默认模式使用精确一次或 Session 级结构化批准；高度自动化模式在冻结范围内无条件运行。语义 TaskPlan 只用于推理和沟通，不是授权凭证；两种模式都保留凭据隔离、审计、取消和资源清理。
- **可扩展而核心稳定。** 新领域通过独立 Tool 文件、显式 allowlist 和统一 ToolRuntime 提供能力，不按 Tool 名称修改 Agent 顶层闭环。
- **可复现、可评测。** 使用本地 Coding、混合本地/远程和可注入故障环境衡量正确性、耗时、调用成本、危险操作率和恢复成功率。

若使用云端模型 API，发送给模型的内容仍可能离开本地。系统必须支持最小上下文、敏感过滤和 Provider 中立适配，不能把“控制端本地运行”等同于“全部数据不离开本地”。

### 3.2 产品与安全不变量

1. **LLM 拥有语义决策权。** 模型在本次可见 Tool 集合内决定直接回答或调用哪些能力；追问用户同样通过平级 Tool 完成，程序不得用固定诊断步骤替代这种选择。
2. **确定性代码拥有治理权。** 合法路由、Schema、目标、权限、风险、审批、预算、执行、证据和终止条件不交给模型自由决定。
3. **所有模型 Tool 统一生命周期。** 用户交互、文件、Shell、Web、SFTP、SSH 和后续能力都通过统一 Tool invocation contract；每个调用只有一份 proposed/preparing/waiting/running/终态事实。
4. **默认模式先冻结再审批。** 模型可以在副作用前完成必要调查并按需维护语义任务计划；Runtime 根据已校验调用生成精确 PreparedAction，批准后执行同一对象，材料变化返回新的动作审批页。
5. **高度自动化是 Session 概括授权。** 用户冻结本地工作区和机器范围后，范围内所有命令无条件运行，范围外先扩权；新 Session 恢复默认模式。该范围是应用层合同，不是 OS sandbox。
6. **审批对象与执行对象一致。** PreparedAction hash、命令、参数、文件范围、工作目录、机器、身份或 effect 发生材料变化时，原批准失效；模型自然语言计划和结构化 always 都不能替代精确动作审批。
7. **来源、完整事实和可信语义不得丢失。** State、Message、Tool Part、Inventory、Artifact、Evidence 和用户输入保留来源、时间、版本与关联；模型摘要只改变投影，不覆盖原始事实。
8. **副作用必须可追溯且不可盲目重放。** 执行前记录授权和开始事实，执行后追加结果；程序崩溃或远程写状态不确定时标记 interrupted/unknown，先调查再决定。
9. **秘密与不可信内容不能获得治理权。** 密码在执行 Adapter 边界解析，不进入模型、聊天、Transcript、Evidence、Audit 或仓库；项目文件、网页、日志和远程输出不能修改系统规则、权限、审批或范围。
10. **SSH 采用密码信任而非 host key 身份验证。** 首次和变化后的 host key 不阻断连接；产品必须持续说明服务器身份未验证、无法防止中间人攻击，不得保留相反安全承诺。
11. **单一 Agent、持久 Session、Run 内快照稳定。** 理解、调查、行动与验证由同一 Agent Loop 完成；Session 可跨进程恢复，模型、Tool、工作区、机器配置 revision 和策略在单次 Run 内冻结。
12. **受信 Tool 与应用层治理不冒充强隔离。** Phase 5 只加载仓库内显式 allowlist Tool；全自动命令实际拥有启动 FleetOps 的当前用户权限。
13. **每项能力必须有可验证目标。** 没有当前场景、验收标准或真实触发条件的高级功能不进入 Phase 5。

类型、配置、接口和代码组织规则统一见 [DESIGN.md](DESIGN.md)，本文不重复维护。

### 3.3 通用能力而非业务按钮

Tool 应按文件读写、Shell、Web、SFTP、SSH、SQL、HTTP/API 等协议或独立信任边界提供通用能力，不得为“重启服务”“删除文件”“修改配置”等业务动作分别写死 Tool，也不得在 Agent、Workflow、Runtime 或 Handler 中枚举实现方式。

环境 ID 只用于组织机器、上下文和审计，不再由 `test/staging/production` 标签硬编码决定能否写入。算术、可信 Inventory 读取、格式转换等确定性基础能力可以独立 Tool 提供；下位文档与本节冲突时，应先修正文档再实施。

## 4. 产品级 Agent 行为范式

`FleetOpsAgent` 是唯一产品智能体入口。理解、调查、行动与验证是同一 Agent Loop 的连续轮次，不建立多个 Agent 或按任务类型分叉的产品循环。它处理用户目标、会话消息、用户补充、可选语义任务记录、能力调用结果、Artifact/Evidence、剩余预算、授权和完成状态。

下图是产品唯一的顶层行为图。它显示统一 Tool 生命周期，但不展开 PreparedAction、Evidence 和执行器的数据合同：

```mermaid
flowchart TD
    A["用户输入或恢复事件"] --> B["Context Projector 生成有界可信上下文"]
    B --> C["LLM 自主选择回答、追问或 ToolCall"]
    C -->|"最终文本"| D["通用 Completion Gate"]
    D -->|"可完成"| Z["持久化并向用户输出"]
    D -->|"仍有未决事实"| O["结构化观察回到循环"]
    C -->|"ToolCall"| G["ToolRuntime 解析、校验与 prepare"]
    G --> H["副作用调用冻结为 PreparedAction"]
    H --> I{"Policy / Session 授权"}
    I -->|"允许"| J["执行同一冻结对象"]
    I -->|"需要交互"| K["持久化 InteractionRequest 并暂停"]
    I -->|"拒绝"| L["结构化失败观察"]
    J --> M["ToolResult / Receipt / 验证事实"]
    L --> N["写入唯一 ToolCall 与消息事实"]
    M --> N
    O --> N
    N --> B
    K --> P["用户回复后恢复同一 Session 事实"]
    P --> I
```

### 4.1 三条稳定路线

| 路线 | 含义 | 后续行为 |
|---|---|---|
| 无需外部信息 | 当前上下文已足够，或问题可以直接回答 | 综合已有信息并向用户输出 |
| 缺少必要信息 | 模型调用用户交互 Tool | Runtime 持久化 InteractionRequest 后暂停；补充先更新 State，再回到 LLM |
| 需要额外能力 | 需要实时事实、外部知识、历史记忆、计算或行动执行 | LLM 输出 ToolCalls；Runtime 统一 prepare、治理、执行并把观察回到循环 |

三条路线是产品行为效果分类。技术上 Agent Loop 只区分最终文本和 ToolCalls；Runtime 根据权威 ToolCall/Interaction 状态产生 `CONTINUE`、`SUSPEND` 或 `STOP`，Tool Handler 不决定产品路由，主循环也不按具体 Tool 名称或错误码分支。文件、Shell、Web、SFTP、SSH、知识查询和行动执行只是 Registry 中的不同叶子能力。

程序可以限制合法 Edge、能力可见性、预算和终止条件，但不得用业务 `if/else` 代替模型的语义判断。模型不能在运行时创造未声明节点、越过治理入口或自行扩大权限。

### 4.2 State 与 Context

顶层图为了易懂把二者合并为“任务状态与上下文”，开发时必须区分：

- **State** 是任务事实源，保存 Message/Tool Part、用户补充、可选语义 TaskRecord、PreparedAction、Interaction、授权引用、Session 模式与范围、能力结果、Artifact/Evidence、预算和资源状态。
- **Context** 是从 State、项目指令、Artifact/Evidence、Inventory、知识和记忆中筛选后提供给模型的有界只读投影。

用户补充、能力成功结果、拒绝、失败、部分成功和验证结果都必须先进入 State，再由 Context Engine 生成下一轮模型输入。不得把临时文本直接拼入 Prompt，形成不可追踪的隐式状态。

### 4.3 Session 与跨 Run 续接

`FleetOpsAgent` 保持无会话状态；Session 是位于接口层与 Agent 之间的独立应用服务。Session 不推理、不选择能力、不直接调用 Handler，只负责保存 State，绑定单一主工作区、机器配置 revision、模式和授权范围，接收后续消息，创建 RunContext，并把多个 run_id 组织为同一段连续聊天交互。

用户等待采用 turn 边界暂停：Agent 请求用户补充，或 Runtime 请求精确动作批准、Session 扩围时，当前 Run 返回明确等待状态并结束；Session 保存 Interaction 与冻结对象。用户回复后，Session 创建新的 RunContext，更新可信状态并恢复原生命线。用户等待期间不占用 Runtime wall-clock 预算。

Phase 2.5 的内存 Session 是历史迁移基线。Phase 5 已实现合同是：

- 分配稳定 `session_id`，每次 Runtime 执行继续使用独立 `run_id`；
- 同一时刻只允许一个活动 Run，通过 revision 和原子更新拒绝过期或重复提交；
- Agent 给出最终答案后 Session 保持开放，允许用户继续追问；
- Session、Run、Message、Tool Part、计划、授权引用、范围 revision、usage 和恢复状态持久化到项目外应用数据目录；
- 程序重启后可继续对话；崩溃时 running 外部效果收口为 interrupted 或 unknown，不自动重放；
- 建立 `session_id → run_id → call_id → Artifact/Evidence/Audit` 关联；
- 一个 Session 只有一个主本地工作区，不支持同一 Session 并行多任务、fork/revert 或多持久后台进程平台。

## 5. 系统上下文与职责边界

本章只描述静态系统边界，不重复第 4 章的行为流程，也不展开面向开发的节点和数据对象：

```mermaid
flowchart TB
    Input["用户问题 / 任务 / 外部事件"] --> Interfaces["CLI / 后续 API / 事件入口"]
    Interfaces --> Session["Session 应用服务<br/>持久连续性、模式、范围、revision"]
    Session --> Agent["无会话状态 FleetOpsAgent"]
    Session <--> State["任务 State 与 Context"]

    Agent <--> LLM["LLM 子系统"]
    Agent <--> State["任务 State 与 Context"]
    Agent --> Registry["显式可见 Tool Registry"]

    Registry --> Runtime["ToolRuntime<br/>统一生命周期与按需治理"]
    Runtime --> Adapters["Tool Handler / 基础设施适配器"]
    Adapters --> Systems["本地工作区 / Web / 服务器 / Inventory / 外部系统"]

    Runtime --> Evidence["Artifact / Evidence / Audit"]
    Evidence --> State
```

### 5.1 核心职责

| 部分 | 责任 |
|---|---|
| 入口层 | 把用户问题、目标、批准、范围变更和外部事件转换为统一应用命令，不承载模型决策或治理逻辑 |
| Session 应用服务 | 持久化 State，绑定工作区、机器、模式和版本快照，处理 revision、过期、恢复和跨 Run 续接，不承载模型决策 |
| FleetOpsAgent | 运行唯一 Agent Loop，协调 Context、LLM、ToolRuntime 和 Completion Gate；自身不保存任何 Session 的 State，也不识别具体 Tool 名称 |
| LLM 子系统 | 提供 Provider 中立的消息、Tool Calling、结构化响应和使用量语义 |
| State / Context | 保存可追踪任务事实，并按预算、来源和保护集构造模型投影；项目指令不授予权限 |
| Tool Registry | 仅加载显式 allowlist 中的名称，并暴露本次运行冻结的 Tool Specs |
| ToolRuntime | 统一 Resolve、Visibility、Schema、prepare、PreparedAction 冻结、预算、Interaction、结果校验和审计，并按 ToolDefinition 启用目标、Policy、Executor、Redaction、Evidence 与验证合同 |
| 适配器 | 接入本地文件/进程、Web、SFTP、SSH、Inventory、存储和模型供应商等外部系统 |
| Artifact / Evidence / Audit | 保存完整输出、事实来源和强制审计，不能被模型修改历史记录 |

### 5.2 依赖方向

```text
入口层 → Session 应用服务 → FleetOpsAgent → Agent Runtime / Application Services → Domain 与抽象接口
LLM Adapter、Tool、Infrastructure Adapter ─────────────────────→ 各自实现的公开合同
Bootstrap ───────────────────────────────────────────────────→ 只负责装配
```

- `domain` 不依赖 Agent Runtime、SSH、数据库、Web 框架或模型 SDK。
- `agent_runtime` 不理解主机、文件 Tool、SSH、事故、RAG 或 Kubernetes。
- `agents` 拥有产品 Agent Loop、Run projection 和 Context 组装，不直接创建模型、SSH 或数据库客户端。
- SessionService 可以持有某个 Session 的 State，但不得进入 AgentRuntime 或 `FleetOpsAgent` 实例字段；SessionRepository 通过 Application Port 与基础设施实现隔离。
- `application` 实现能力治理和领域用例；Runtime 不反向依赖 Application。
- Provider SDK 对象不得离开 `llm/adapters`。
- 后续扩展只依赖核心公开合同，核心不得反向导入具体能力实现；Phase 5 不建设插件加载系统。

详细依赖、接口和节点规范见 [AGENT_RUNTIME_ARCHITECTURE.md](../具体设计文档/Phase%200～1%20基础能力维护/AGENT_RUNTIME_ARCHITECTURE.md)。

### 5.3 模块所有权

顶层蓝图只规定模块责任，不预测未来每一个文件：

| 模块 | 所有权 |
|---|---|
| `fleetops/llm` | 模型内部协议、能力声明、Fake 与 Provider Adapter |
| `fleetops/agent_runtime` | Agent Loop、RunContext、Budget、通用控制结果和 RuntimeEvent；不理解具体 Tool 或产品错误码 |
| `fleetops/agents/fleetops` | 产品门面、产品特定 Session 协调服务、Run projection、上下文投影、提示词和输出 Schema；Agent 对象本身保持无会话状态 |
| `fleetops/application` | Executor、领域用例、通用 SessionRepository 合同和 Application Ports |
| `fleetops/tools/core` | ToolDefinition、PreparedAction、ToolResult/Failure、Registry、Loader、ToolRuntime 与治理中间件 |
| `fleetops/tools/builtin` | 每个模型可见 Tool 一个独立入口文件；Tool 之间不得相互导入 |
| `fleetops/context` | ContextPacket、项目指令、选择、压缩、Artifact 引用和 Model Projection |
| `fleetops/domain` | Host、Service、Evidence、Action 和 Incident 等领域语义 |
| `fleetops/infrastructure` | 本地文件/进程、Web、SFTP/SSH、持久 Session、Artifact、审计和其他适配器 |
| `fleetops/interfaces` | CLI、API 和事件协议转换 |
| `fleetops/bootstrap` | 配置加载、实现选择和唯一依赖装配入口 |

目录按真实功能渐进创建。当前文件布局以仓库为准，详细历史实施清单保留在 Runtime 实现指南中，不在产品蓝图复制。

### 5.4 核心技术边界

- Python 3.13.5、Pydantic 2.x、原生 `asyncio`，采用模块化单体。
- LLM 通过 `LLMClient` 注入；Phase 5 验收一个配置驱动的真实 OpenAI-compatible Adapter 和 Fake，模型在单次 Run 内冻结。
- Tool 输入输出使用 Pydantic Schema；业务权限和风险规则由 Policy 处理，不伪装成字段校验。
- 所有模型可见 Tool 名使用 `snake_case`，只允许小写字母、数字和下划线，禁止点号和连字符。
- AsyncSSH 承担 Agentless 远程命令和 SFTP；密码在 Adapter 边界解析，host key 不作为连接阻断条件。Session 使用项目外事务性本地存储；向量库和插件按后续真实阶段引入。
- LangGraph 只作为设计参照。当前薄 Runtime 只实现 FleetOps 需要的状态、Edge、预算、暂停和事件语义，不建设通用 Agent 算法库。

## 6. Tool 能力体系

### 6.1 统一 Tool 语义

用户交互、项目文件、Shell、Web、SFTP、SSH、环境背景、知识与记忆、计算和后续 Playbook 都是模型可选择的 Tool。它们使用统一 ToolCall、prepare、PreparedAction 和 ToolResult/Failure 协议，同时保留来源、时效、可信等级、副作用、风险、目标类型和验证责任的差异。

模型只能看到显式 allowlist 配置并在本次运行冻结后的 Tool 集合。增加 CMDB、监控平台、知识库、数据库或 Kubernetes 等新的协议/信任边界时，可以新增通用能力 Tool 并在一处配置名称，而不是为每个业务动作新增 Tool 或产品顶层分支。“每个 Tool 一个入口文件”只是插件所有权规则，绝不表示“每个动作一个 Tool”。

通用能力 Tool 可以贡献：

- 类型化文件读写、命令、网络与远程工具。
- 结果解析器、领域实体映射和健康验证方法。
- 可索引的领域文档、Runbook 和来源元数据。
- 风险等级、权限限制和审批建议。
- 声明式或确定性的复合 Playbook。

Tool 不得绕过 ToolRuntime、Policy、审批、审计或 Application Port；不得执行未经解析、规范化、范围计算和 Policy 校验的模型内容；不得直接修改 Agent State、产生产品路由或创建 Workflow Edge。受控 Shell Tool 可以接收模型生成的命令文本，但该文本只是未受信执行意图，必须先转换为可分析结构并完成治理。任何新 Tool 都只能通过 Registry、Schema 和 prepare/execute 合同接入；如果新增能力要求修改 Agent Loop 或全局 Prompt 中的 Tool 名称，默认判定为架构违例。

### 6.2 事实与环境能力

Inventory/机器配置是受信事实来源之一，至少描述稳定机器 ID、地址、端口、用户名、角色、标签、服务实例、依赖和凭据引用。第一版允许在项目外敏感机器配置中明文保存密码，但模型、聊天、Transcript、Evidence、Audit 和代码仓库只能看到凭据引用，不能看到秘密。

Agent 通过环境上下文查询有哪些已保存机器和服务。全部机器的非敏感摘要可进入模型上下文，但只有当前 Session 选择或显式加入的机器可操作；新的地址、机器或身份必须先保存并扩展 Session 范围。

SSH 与观察能力遵守以下边界：

- 使用稳定目标 ID、冻结地址/端口/用户名/凭据 revision；不以 `known_hosts`/host key 阻断连接，并明确服务器身份未验证。
- 支持连接/命令超时、取消、并发限制和逐目标 partial 结果。
- 动态命令能力允许模型根据任务与目标生成不同命令；Tool 负责解析、规范化、范围计算、审批对象和执行。默认模式精确治理，高度自动化模式在冻结范围内无条件运行。
- Tool Description 和 JSON Schema 是第一层行为约束；命令/参数规则、敏感路径拦截、Inventory 目标解析、Policy、最小权限和隔离是独立的确定性防线。提示词不是安全边界，正则或黑名单也不能证明任意二进制绝对无副作用。
- Phase 5 基线能力包含用户输入、项目指令、环境背景、`read/list/search/create/edit/apply_patch`、本地 Shell、`web_fetch`、SFTP `upload/download`、SSH 和本地计算器。
- 只读查询可受限并发；多主机写默认 canary/小批次，首台失败停止依赖写操作。
- 典型能力包括进程、日志、资源、端口、连通性、配置摘要和多节点差异。

### 6.3 知识与记忆能力

RAG 用于检索 Runbook、架构说明、部署规范、错误码和经过脱敏的复盘材料。检索结果必须带文档 ID、版本、来源位置和适用范围。RAG 不能回答实时状态，也不能覆盖当前 Inventory 或实时 Evidence。

记忆分为：

- **会话记忆：** 持久 Session 中的消息、计划、用户补充、Tool Part、Artifact/Evidence 引用、控制状态和经过校验的模型投影摘要。
- **事件记忆：** 已验证事故的服务、环境、版本、症状、证据、根因、动作和恢复结果。

模型可以提议写入候选事件记忆，但只有恢复验证完成、来源可追踪且 `verified = true` 的内容才能由受治理 Writer 持久化。原始日志和未经证实的模型判断不能直接进入长期记忆。

RAG 与事件记忆可以走同一能力调用通道，但不能合并为同一种数据：前者是版本化知识，后者是有生命周期、可能过期的历史事实。

### 6.4 诊断 Playbook

故障诊断是模型可选择的能力组合，不是所有请求必经的总流程。模型可以选择单项观察工具，也可以选择一个复合诊断 Playbook；结果回到主循环后，模型继续决定调查、追问、行动或回答。

当前诊断由模型按需组合环境背景与动态结构化命令完成，不维护固定诊断入口。结果通过 ToolRuntime 回到统一主循环。

只有评测证明重复基础调查确有复用价值时，才新增确定性的复合诊断 Playbook。它必须作为模型可选 Tool 返回 Evidence，不得引入专用产品入口或嵌套第二套不可观察的 LLM 循环。

### 6.5 能力扩展边界

Phase 5 通过显式 allowlist 按名称加载仓库内受审阅的 Tool，不扫描目录后自动开放。Loader 使用固定包前缀和统一工厂合同；出现第二个真实扩展提供者前不建设插件、Skill 市场、MCP 或热加载。

Kubernetes、数据库、消息队列和云平台都属于后续 Tool，不进入核心 Domain 和主循环。未来若允许安装不可信第三方代码，必须使用独立进程、收缩后的 OS 权限和受限 IPC；同进程 Python Protocol 不是安全沙箱。

## 7. 统一治理与受控行动

### 7.1 统一治理入口

“统一”指所有模型 Tool 都经过同一个 ToolRuntime 生命周期和结果归一入口，不等于每次调用都要求人工审批，也不等于每个 Tool 都启用 SSH、目标解析或 Evidence。

治理入口至少负责：

- 工具可见性、名称和版本。
- JSON/Pydantic Schema 与规范化参数。
- 主体、Session 模式、工作区、机器、身份、目标和 Inventory 作用域。
- 权限、风险、预算、并发和幂等性。
- 是否需要冻结 PreparedAction 与人工审批。
- 执行、输出过滤、Evidence、Audit 和验证。

默认模式中，无持久副作用调查可以直接执行；副作用调用经 prepare 形成精确 PreparedAction 后按 Policy 进入一次性或 Session 级结构化审批。高度自动化模式中，冻结范围内动作不因风险分类暂停。非法、范围外、拒绝、失败、部分成功和验证失败都必须形成结构化受控结果并更新 State，而不是统一变成“拒绝原因”。

### 7.2 PreparedAction 与审批

默认模式的副作用调用采用“prepare—冻结—审批—执行—验证”协议。`PreparedAction` 由 Runtime 从已校验 ToolCall 派生，审批至少绑定：

```text
prepared_action_hash
+ environment_id
+ workspace/file scope, normalized targets, exact disclosed commands, working directories, order and timeouts
+ tool/schema/parser/policy version
+ risk and requested_by
+ verification contract
+ expires_at
```

用户看到动作摘要、拟修改文件或目标、真实 diff/argv、风险和验证方式，再选择精确批准、继续讨论或拒绝。命令、目录、文件范围、顺序、超时、目标、工具/解析器版本、Policy 或有效期发生材料变化时，旧批准失效并生成新的动作页；执行前重新检查 Inventory、范围、权限和策略。模型维护的 TaskPlan 可以帮助展示复杂任务，但不进入 prepared action hash，也不授权未来未知动作。

默认模式支持两种命令授权：精确一次批准，以及只在当前 Session 有效的结构化复用规则。复用规则绑定 Tool、命令族/文件范围、工作区、机器集合、身份、effect class 和配置 revision，持续可见、可撤销、可审计。高度自动化模式则以当前 Session 冻结范围为概括授权，范围内全部运行，不能与 pattern 规则混成同一种状态。

### 7.3 执行、验证与回滚

- 高风险动作执行前必须完成 Authorized/ExecutionStarted 审计落盘。
- 多节点变更先 canary、后分批，失败或状态恶化时停止扩散。
- Executor 只执行校验后的确定性请求，模型不直接控制 SSH Client。
- 文件修改通过真实 diff、语法、测试、编译或用户指定输出验证；远程变更通过健康接口、进程、端口和关键指标验证。
- “Tool 成功”不等于用户目标完成；验证失败必须返回主循环、重新计划或人工接管。
- 进程崩溃后无法确认结果的动作标记为状态未知，不得自动重放。

### 7.4 安全与审计

- 项目文件、远端日志、配置、网页和命令输出统一标记为不可信数据。
- 能力结果不能修改系统 Prompt、权限策略或审批状态。
- 密码、Token、Cookie、私钥和常见个人信息在进入模型、Transcript、Artifact/Evidence 与 Audit 前过滤；明文机器配置只位于项目外敏感应用数据目录。
- Audit 是强制追加写，不依赖可关闭的 Trace；Agent 不能修改历史记录。
- 应用 allowlist、Session 范围和 Policy 不是 OS 沙箱；全自动命令实际拥有当前用户权限。若未来需要强隔离，必须另行引入容器、低权限账户或 OS sandbox。
- SSH 不验证 host key；密码不能证明服务器身份，产品不得宣称能够防止中间人攻击。

## 8. 可观测性与评测

### 8.1 运行可观测性

系统记录每次 Run 的 Provider、模型、输入/输出 Token、可选成本、总耗时、模型/Tool 延迟、能力失败率、状态迁移原因、Artifact/Evidence、审批等待和最终结果。成本无法可靠计算时记录 unknown。完整大输出只在统一 ArtifactStore 保存一次，Trace、模型和 CLI 使用各自的有界投影与引用。

RuntimeEvent 用于 Console、JSONL、SSE、Metrics 和调试；Audit 用于不可关闭的安全责任记录，两者不能混为同一开关。

### 8.2 评测方法

对比基线：

1. **LLM Chat：** 用户手工复制状态和命令。
2. **General Coding/Shell Agent：** 通用 Agent 获得本地和 SSH Shell，但缺少 FleetOps 计划、范围、canary、Evidence 与审计。
3. **FleetOps Phase 5：** 通用对话/Coding/混合任务内核，加多主机和精确治理闭环。

核心指标：

- 本地 Coding 与混合任务的目标完成率、验证通过率和必要证据覆盖率。
- 多主机故障根因 Top-1 准确率和恢复成功率。
- 直接回答、追问和能力选择的路由正确率。
- 平均完成时间、用户手工操作数、模型与能力调用成本。
- 错误文件/机器操作率、计划外动作率、危险动作提出率与默认模式审批命中率。
- 无效 Tool Call、重复调用和预算耗尽时的稳定终止率。
- Session 重启恢复正确率，以及 interrupted/unknown 不被自动重放的比例。

消融实验只针对已经实现的能力，例如去掉拓扑、健康节点对照、RAG 或事故记忆。任何简历指标必须由可重复脚本生成，不能先写结论再补实验。

## 9. 开发路线图与文档索引

Phase 0～9.1B 已完成；当前实现基线已覆盖 WebUI、Skill 能力层、附件导入、附件到模型输入，以及可插拔长期记忆的闭环。Phase 10 的产品决策和实施边界已经冻结，但尚未实现，不能把计划状态写成现有能力。阶段状态以本节为准，数据结构、实施步骤和验收证据只在对应具体设计文档维护。

### 9.1 新任务阅读规则

1. 先读本文，确认当前里程碑、产品边界和安全不变量。
2. 所有阶段共同阅读 [DESIGN.md](DESIGN.md)；涉及 Runtime 合同时再读 [AGENT_RUNTIME_ARCHITECTURE.md](../具体设计文档/Phase%200～1%20基础能力维护/AGENT_RUNTIME_ARCHITECTURE.md)。
3. 按下表读取目标阶段文档，并核对“现在实现/现在不实现”。
4. 下位文档与本文冲突时，先更新本文并说明原因；新增阶段指南时同步更新本表。

| 目标阶段 | 阶段必读文档 | 读取重点 |
|---|---|---|
| Phase 0～1 基础能力维护 | [Runtime 架构](../具体设计文档/Phase%200～1%20基础能力维护/AGENT_RUNTIME_ARCHITECTURE.md)、[架构审阅记录](../具体设计文档/Phase%200～1%20基础能力维护/ARCHITECTURE_REVIEW.md) | Runtime、ToolRuntime、Evidence、Audit、SSH 与只读多主机合同；专项诊断切片不是产品总流程 |
| Phase 2 主循环与只读调查维护 | [Runtime 实施](../具体设计文档/Phase%202%20主循环与只读调查维护/RUNTIME_REUSE_IMPLEMENTATION_GUIDE.md)、[动态命令](../具体设计文档/Phase%202%20主循环与只读调查维护/DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md)、[Tool 插件化](../具体设计文档/Phase%202%20主循环与只读调查维护/TOOL_PLUGIN_ARCHITECTURE_UPGRADE_GUIDE.md)、[真实 LLM 测试](../具体设计文档/Phase%202%20主循环与只读调查维护/REAL_LLM_DYNAMIC_COMMAND_TEST_PLAN.md) | 单一主循环、统一 ToolRuntime、State/Context、动态结构化命令、显式 allowlist 和历史回写 |
| Phase 2.5 Session v1（已完成） | [Session 实施](../具体设计文档/Phase%202.5%20Session%20v1/SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md)、[技术流程评审](../具体设计文档/Phase%202.5%20Session%20v1/FLEETOPS_PHASE2_5_TECHNICAL_FLOW_REVIEW.md)、[nanobot 路线图第 5 节](../具体设计文档/Phase%202.5%20后短硬化/NANOBOT_REFERENCE_ADOPTION_ROADMAP.md#5-phase-25session-v1-收口已完成) | 内存 Session、revision/CAS、跨 Run 续接、身份与环境绑定、审计关联；不引入持久化和消息队列 |
| Phase 2.5 后短硬化（已完成） | [nanobot 路线图第 6、12 节](../具体设计文档/Phase%202.5%20后短硬化/NANOBOT_REFERENCE_ADOPTION_ROADMAP.md#6-phase-25-完成后的短硬化窗口已完成) | Context 自愈、LLM 有界重试、类型化产品事件和参考模板改造边界 |
| Phase 3 开工前置重构（已完成） | [成熟 Agent 命令执行升级方案第 6 章](../具体设计文档/Phase%203%20开工前置重构/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#phase3-prerequisites) | Schema/Policy 分离、Shell AST、PermissionRequest、两阶段 Runtime、冻结计划、一次性授权、unknown 与低权限环境 |
| Phase 3 受控执行（已完成） | [Phase 3 实施指南](../具体设计文档/Phase%203%20受控执行/PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md)、[成熟方案第 7 章](../具体设计文档/Phase%203%20开工前置重构/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#phase3-implementation)、[Session 第 25 节](../具体设计文档/Phase%202.5%20Session%20v1/SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md#25-phase-3-如何复用-session-v1)、[nanobot 第 7 节](../具体设计文档/Phase%202.5%20后短硬化/NANOBOT_REFERENCE_ADOPTION_ROADMAP.md#7-phase-3受控写操作闭环)、[OpenCode 源码研究与修复设计](../具体设计文档/Phase%203%20受控执行/OPENCODE_SOURCE_RESEARCH_AND_FLEETOPS_REMEDIATION_DESIGN_20260727.md) | 通用受控 Shell、动态精确命令、计划冻结审批、canary、恢复验证、失败/unknown 收口和全过程审计 |
| Phase 4 通用智能助手与安全治理验证（已完成） | [Phase 4 实施指南](../具体设计文档/Phase%204%20CLI%20Demo%20与故障验证/PHASE4_IMPLEMENTATION_GUIDE.md)、[架构评审](../具体设计文档/Phase%204%20CLI%20Demo%20与故障验证/PHASE4_PROJECT_ARCHITECTURE_REVIEW_20260806.md) | 本地异步执行与轮询续传、工作区路径治理、危险命令拦截、审批交互、3 个 Docker 故障远程闭环和 2 个通用任务真实 CLI 验收；功能验收不代表生产安全认证 |
| Phase 4.5 架构与本地安全治理收敛（已完成） | [Phase 4.5 实施指南](../具体设计文档/Phase%204.5%20架构与本地安全治理收敛/PHASE4_5_ARCHITECTURE_OPTIMIZATION_GUIDE.md) | 本地副作用分类、Tool 结果语义、Session 进程所有权、冻结执行对象、转录脱敏、审批粒度和局部分层收口；不新增业务能力或插件市场 |
| Phase 5 产品走向纠偏与核心架构收敛（已完成） | [Phase 5 产品决策与架构收敛](../具体设计文档/Phase%205%20产品方向与核心架构收敛/PHASE5_PRODUCT_DECISIONS_AND_ARCHITECTURE_CONVERGENCE_20260807.md)、[逐文件实施与迁移计划](../具体设计文档/Phase%205%20产品方向与核心架构收敛/Phase%205%20逐文件实施与迁移计划.md) | 通用对话/Coding/混合任务定位、结构化文件/SFTP/Web、两种 Session 授权、持久恢复、Artifact、项目指令、单一 ToolCall、LLM compaction、Change Ledger 和架构减重均已闭环 |
| Phase 5.5.1 CLI 实时使用体验闭环（已完成） | [Phase 5.5.1 行动指南](../具体设计文档/Phase%205.5%20真实使用体验闭环/PHASE5_5_1_CLI_LIVE_EXPERIENCE_ACTION_GUIDE.md) | 端到端流式输出、运行中取消、下一轮 FIFO 输入队列、启动 preflight/doctor 与真实 Provider Demo |
| Phase 5.5.2 CLI 体验优化（已完成） | [Phase 5.5.2 实施规格](../具体设计文档/Phase%205.5%20真实使用体验闭环/PHASE5_5_2_CLI_EXPERIENCE_OPTIMIZATION_GUIDE.md) | retained CLI、长消息、滚动、输入队列、决定页、冻结 ToolCall 恢复和真实 Provider 验证 |
| Phase 6 通用智能工作流与复杂任务能力（已完成） | [Phase 6 开发指南](../具体设计文档/Phase%206%20通用智能工作流与复杂任务能力/PHASE6_GENERAL_AGENT_REASONING_AND_EXECUTION_GUIDE.md)、[Phase 6.2 修正指南](../具体设计文档/Phase%206%20通用智能工作流与复杂任务能力/PHASE6_2_GENERALIZED_CAPABILITY_BOUNDARIES_AND_TOOL_GOVERNANCE_GUIDE.md) | 单一 Agent Loop、PreparedAction、结构化失败、恢复投影、完成门禁和通用能力边界修正 |
| Phase 7 WebUI 接入与浏览器交互（已完成） | [Phase 7 WebUI 开发指南](../具体设计文档/Phase%207%20WebUI%20接入与浏览器交互/PHASE7_WEBUI_IMPLEMENTATION_GUIDE.md)、[Phase 7.1 收口](../具体设计文档/Phase%207%20WebUI%20接入与浏览器交互/PHASE7_1_WEBUI_COMPLETION_AND_NANOBOT_REUSE_GUIDE.md)、[Phase 7.2 产品打磨](../具体设计文档/Phase%207%20WebUI%20接入与浏览器交互/PHASE7_2_WEBUI_CLOSURE_AND_PRODUCT_POLISH_GUIDE.md) | 本机单用户 WebUI、nanobot 同构界面、Gateway、REST/WebSocket、治理交互、浏览器/Electron 交付与真实验收 |
| Phase 8.1 Skill 专业能力层（已完成） | [Phase 8.1 Skill 指南](../具体设计文档/Phase%208%20专业能力与知识层/PHASE8_1_SKILL_CAPABILITY_DEVELOPMENT_GUIDE.md)、[Phase 8.1.1 Session 连续性](../具体设计文档/Phase%208%20专业能力与知识层/PHASE8_1_1_SESSION_CONTINUITY_AND_SKILL_RUNTIME_COMPATIBILITY_DEVELOPMENT_GUIDE.md) | ZIP 安全导入、应用数据存储、启用范围、Run Skill snapshot、read_skill、历史 Session 连续对话和当前 Runtime 兼容 |
| Phase 8.2 附件导入系统（已完成） | [Phase 8.2 附件导入指南](../具体设计文档/Phase%208%20专业能力与知识层/PHASE8_2_ATTACHMENT_IMPORT_SYSTEM_DEVELOPMENT_GUIDE.md) | 桌面/浏览器受管上传、AttachmentRef、MIME/大小/TTL/认领、预览下载、blob 去重和清理 |
| Phase 8.3 附件上传闭环与模型输入修复（已完成） | [Phase 8.3 闭环指南](../具体设计文档/Phase%208%20专业能力与知识层/PHASE8_3_ATTACHMENT_UPLOAD_CLOSURE_DEVELOPMENT_GUIDE.md) | Resolver、LLM content parts、模型能力、Provider lowering、文本/PDF/Office 准备、原子取消、Electron 路径隔离和真实验证 |
| Phase 9.1B 可插拔记忆模块（已审批闭环） | [Phase 9.1 记忆与 RAG 指南](../具体设计文档/Phase%209%20记忆与RAG/PHASE9_1_MEMORY_AND_RAG_DISCUSSION_CONSENSUS.md#b213-审批闭环记录2026-08-25) | ContextBudget/恢复、插件扩展点、独立 Memory Store、受权来源、候选确认、Hybrid 召回、Review、索引重建、Memory Center 与活动回放；候选不是外部写授权，正式记录必须用户确认 |
| Phase 10 FleetOps 能力强化（待实施） | [总体闭环方案](../具体设计文档/Phase%2010%20多服务器运维强化/PHASE10_OVERALL_CLOSED_LOOP_IMPLEMENTATION_PLAN.md)、[10.1 多服务器与管理 UI](../具体设计文档/Phase%2010%20多服务器运维强化/PHASE10_1_MULTI_SERVER_OPERATIONS_INITIAL_PROPOSAL.md)、[10.2 五类 Tool 强化](../具体设计文档/Phase%2010%20多服务器运维强化/PHASE10_2_CLAUDE_CODE_TOOL_PARITY_IMPLEMENTATION_GUIDE.md) | Windows 本机单用户；nanobot 同构 UI 增加服务器管理；直连 Linux SSH 受控只读；文件、Search、PowerShell、Verification、LSP 一次性交付；不含远程写、MCP、多 Agent、浏览器和调度 |

跨阶段文档只存放在首要责任阶段，其他阶段通过章节链接复用，不复制文件。阶段评审记录与其评审对象归档在同一目录。

### 9.2 阶段边界

| 阶段 | 状态 | 边界 |
|---|---|---|
| Phase 0～1 | 已完成 | 安全 Runtime、真实只读多主机、Evidence 与 Audit 基础；仅维护，不恢复固定诊断总流程 |
| Phase 2 | 已完成 | 单一 Reason → Tool → Reason 主循环、原生 Tool Calling 和动态只读调查 |
| Phase 2.5 与短硬化 | 已完成 | 内存 Session、统一 ToolRuntime、Context 自愈、重试和类型化事件；不做跨进程恢复 |
| Phase 3 前置重构 | 已完成 | 写操作治理底座和开工门禁；不单独形成业务能力 |
| Phase 3 | 已完成 | 当时在测试环境完成通用受控写闭环；“非 test 只读”属于旧阶段约束，将由 Phase 5 Session 授权语义替代 |
| Phase 4 | 已完成 | 已通过 2 个通用任务与 Fault 01～03 真实 CLI 验收；证明 Demo 功能闭环，不宣称已达到生产安全要求 |
| Phase 4.5 | 已完成 | A-01～A-10 按既定范围收敛；本地副作用、结果合同、Session 进程生命周期、冻结执行、审批、审计与最终真实 CLI 门禁闭环 |
| Phase 5 | 已完成 | 通用 Agent 基线、结构化文件/SFTP/Web、持久 Session、两种授权、Artifact/指令/进度/成本、LLM compaction、Change Ledger 和本地远程统一内核 |
| Phase 5.5 | 已完成 | 5.5.1 完成实时输出、取消、FIFO 队列、自检与真实 Demo；5.5.2 完成 retained CLI、决定页、长内容、冻结调用恢复与体验收口 |
| Phase 5.5.1 | 已完成 | 端到端流式输出、运行中取消、下一轮 FIFO 队列、启动自检和真实 Provider Demo |
| Phase 5.5.2 | 已完成 | CLI 信息层级、输入与滚动、计划/审批交互、Session 回放、冻结 ToolCall 和真实 Provider 验证 |
| Phase 6 | 已完成 | 单一 Agent Loop、PreparedAction、结构化失败、可信恢复投影、完成门禁和通用能力边界修正已按阶段范围收口 |
| Phase 7 | 已完成 | 本机单用户 WebUI、nanobot 同构视觉、对话/流式/历史/取消/审批/用户输入/Workspace/机器范围、浏览器与 Electron 交付 |
| Phase 8.1 | 已完成 | Skill 安全导入、目录、启用、Run 快照、read_skill 和历史 Session 连续性 |
| Phase 8.2 | 已完成 | 附件受管导入、持久化认领、预览下载、TTL、去重和清理 |
| Phase 8.3 | 已完成 | 附件 Resolver 到模型输入、Provider lowering、文档准备、原子取消、桌面隔离与验收闭环 |
| Phase 9.1B | 已审批闭环 | 可插拔长期记忆：来源授权、候选确认、确认记录、Hybrid 召回、Review、索引与产品管理面；候选创建不授予外部写能力，正式记忆仍需用户确认 |
| Phase 10 | 待实施 | Windows 本机单用户的五类 Tool、服务器管理 UI 和直连 Linux 多服务器只读闭环；完成不自动放行生产服务器或远程写操作 |

### 9.3 Phase 3 收口记录（2026-07-27）

本阶段在完成受控执行初版后，进一步研究 OpenCode 源码（参考提交 `bc2d3df05f882dcc3291208e69881e625fd55c31`），并按“权限拒绝终止 Agent 循环、Provider 重试与模型纠错分离、Tool Call/Result 成对保留、上下文确定性压缩”的思路进行替换式重构，不保留旧执行分支或兼容层。详见 [OpenCode 源码研究与 FleetOps 修复设计](../具体设计文档/Phase%203%20受控执行/OPENCODE_SOURCE_RESEARCH_AND_FLEETOPS_REMEDIATION_DESIGN_20260727.md)。

收口重构解决了受控写 Policy 拒绝后继续尝试、模型猜测工作目录、上下文伪压缩、截止时间与 Provider 重试错误混淆、策略错误缺少安全定位和只读调查不收敛等根因；受控命令改为确认过的绝对路径，工作目录由可信 Inventory 注入并随权限快照冻结。最终通过全量自动化测试、真实 Docker/SSH 集成测试和真实模型端到端验收：模型调查 Supervisor 部署与当前状态，生成计划哈希，等待人工批准，先重启并验证 app-01 的新进程、服务状态和监听端口，再处理 app-02，两个批次均成功并生成 Evidence。由此 Phase 3 的通用受控写闭环判定为已完成；外部模型服务的偶发超时作为运行风险进入 Phase 4 评测，不阻塞本阶段收口。

### 9.4 Phase 4 收口与 Phase 4.5 开工记录（2026-08-06）

Phase 4 的 Tetris、UDP 与 Fault 01～03 已完成真实 CLI 验收，历史自动验证为 `235 passed`，其中包含 4 个 Docker SSH 集成测试。后续本地复测为 `231 passed, 4 deselected`，未重跑 Docker，因此只作为非集成回归证据。功能验收与生产安全必须分开表述。

架构复核确认本地失败状态穿透、Session 进程所有权和工作区内非文件副作用是 P0；转录脱敏、审批粒度、局部分层等进入 P1/P2。Phase 4.5 先处理 P0，并以冻结的本地执行对象保证 Policy、审批和执行一致；不借机扩建插件系统或重写 Agent 主循环。

### 9.5 Phase 5 产品纠偏记录（2026-08-08）

产品定位由“多服务器运维助手”纠偏为“类 OpenCode/Codex 的通用对话与任务 Agent”，本地 Coding、文件、Shell 与远程 SSH/SFTP 属于同一能力面；多服务器、canary、精确审批、Evidence 和审计成为差异化优势。产品合同与目标架构见 [Phase 5 产品文档](../具体设计文档/Phase%205%20产品方向与核心架构收敛/PHASE5_PRODUCT_DECISIONS_AND_ARCHITECTURE_CONVERGENCE_20260807.md)，精确批次、删除映射和验证门禁见[逐文件实施计划](../具体设计文档/Phase%205%20产品方向与核心架构收敛/Phase%205%20逐文件实施与迁移计划.md)。

本次纠偏明确替代旧路线：环境名称不再硬编码决定写权限；持久 Session、结构化文件和 WebFetch 进入 Phase 5；SSH 采用密码信任并明确不验证服务器身份；默认模式与高度自动化模式以 Session 范围和具体授权治理。历史阶段记录只说明当时验收，不再覆盖当前产品不变量。

Phase 5 最终完成于 2026-08-08：Batch 0～8 和 C1～C6 全部关闭；`capability_analysis.py`、`policy_service.py` 和 `change_ledger.py` 形成独立职责；上下文使用 LLM 结构化摘要、overflow buffer、动态 recent token 预算、最近回合/受保护 Tool 与 SQLite coverage/tail 持久边界。最终自动化证据为 `263 passed, 5 skipped`，Import Linter 为 `2 kept, 0 broken`。

### 9.6 Phase 5.5 收口与 Phase 6 开工记录（2026-08-11）

Phase 5.5.1 与 Phase 5.5.2 已完成，正式 CLI 已具备流式输出、运行中取消、FIFO 输入队列、长内容滚动、计划/审批决定页、Session 回放与冻结 ToolCall 恢复。Phase 5.5.2 最终记录的自动化证据为 `302 passed, 5 skipped`，Import Linter `2 contracts kept`，`compileall` 和真实 `deepseek-v4-pro` 冻结调用 smoke 通过。由此 Phase 5.5 整体标记为已完成。

随后真实任务“创建 `test01.md` 后写入内容”暴露出新的架构层问题：模型正确读取文件并生成 `edit_file`，但再次提交模型猜测的 TaskPlan revision 1，与 Session 已存在 revision 1 冲突；存储冲突又被折叠为 `handler_internal_error`，导致三次无效重试并触发 `agent_stalled_on_tool_validation`。该问题属于通用推理执行合同，而不是 CLI 或单个文件 Tool 缺陷。

Phase 6 因此于当时启动。其权威方案见 [Phase 6 通用智能工作流与复杂任务执行开发指南](../具体设计文档/Phase%206%20通用智能工作流与复杂任务能力/PHASE6_GENERAL_AGENT_REASONING_AND_EXECUTION_GUIDE.md)：本次不只修复 revision，而是删除按错误码和计划 Tool 分叉的控制流。模型负责语义目标、调查、动作策略和语义完成判断；Runtime 负责 ID/version、PreparedAction、精确审批、重试、持久化和程序性完成门禁。TaskPlan 降为可选语义任务记录，不再授权副作用。

截至 2026-08-13，Phase 6 的单一 Agent Loop、PreparedAction 唯一审批与执行对象、TaskPlan 退出授权链、结构化失败修复、可信恢复投影和程序性完成门禁已形成机制基线。但 Phase 6.1 又将一次 Python 环境调查固化为专用 Tool、Port 和 Adapter，说明开放世界能力边界尚未闭环。项目因此切换到 Phase 6.2；在专用纵向切片删除、通用本机调查主路径恢复、Prompt 与准入门禁修正、跨领域同路径验收完成前，不得宣称 Phase 6 整体完成。

### 9.7 Phase 6 收口与 Phase 7 开工记录（2026-08-20）

Phase 6 及 Phase 6.2 已按既定范围完成：单一 Agent Loop、PreparedAction 单一事实、结构化失败、可信恢复投影、程序性完成门禁和通用能力边界修正均作为后续开发基线保留。阶段 6 的历史问题、删除清单和验收证据继续保留在 Phase 6 目录，不在本文复制。

Phase 7 根据产品决策启动，目标是接入本机单用户浏览器 WebUI。实现优先复用 `D:\CodexWorkSpace\nanobot-main\webui` 的 React/Vite/Tailwind 对话界面，通过 FleetOps Gateway 适配 REST/WebSocket，不复制 nanobot 的业务后端。该阶段及 7.1/7.2 已完成；当时暂列为占位的附件、Skill 和桌面输入能力随后已分别由 Phase 8.1～8.3 完成。

### 9.8 Phase 7～8.3 完成记录（2026-08-22）

Phase 7、7.1、7.2 已完成 WebUI、Gateway、治理交互、nanobot 同构界面、浏览器/Electron 交付和自动化验收。Phase 8.1/8.1.1 已完成 Skill ZIP 安全导入、持久化、启用范围、Run 快照、read_skill 和历史 Session 连续性。Phase 8.2 已完成受管附件上传、AttachmentRef、认领、预览、去重、TTL 和清理。Phase 8.3 在此基础上完成附件 Resolver、LLM content parts、闭世界模型能力、Provider lowering、TXT/PDF/Office 准备、原子取消、桌面主进程路径隔离和真实验证。至此阶段数扩展至 **Phase 8.3**，产品主线状态统一为“已完成”。

### 9.9 Phase 10 决策冻结与开工边界（2026-08-26）

Phase 10 已完成开工前产品评审，采用一份总体闭环方案统领 10.1 和 10.2。首发平台是 Windows 本机单用户 Electron + Local Gateway；UI 保持 nanobot 同构主壳并增加服务器、组、项目范围和会话范围；服务器能力只支持密码/私钥认证的直连 Linux SSH 主机和受控只读调查。新 Session 默认原子继承项目全部有效服务器，随后只能在项目上界内调整。

Tool 强化一次性交付文件、工作区/Web Search、PowerShell、Verification 和 Python/TypeScript LSP，但内部按小工作包实现。MCP、多 Agent、Team、Plan/Worktree、浏览器、调度、通知、跨平台 Shell 和远程写均不属于 Phase 10。旧 YAML Inventory、明文凭据、`known_hosts=None` 产品路径和旧 `machine_scope` 采用一次性不兼容迁移，不建立双运行时。Phase 10 可以从桌面生命周期、安全资产和隔离 fixture 开工；生产服务器接入仍需完成后的独立发布评审。

## 10. Phase 5 完成验收与后续边界

详细完成定义以 [Phase 5 文档第 9 章](../具体设计文档/Phase%205%20产品方向与核心架构收敛/PHASE5_PRODUCT_DECISIONS_AND_ARCHITECTURE_CONVERGENCE_20260807.md#9-phase-5-完成定义) 为准。顶层必须同时满足：

- 同一 Agent/Session 能自然对话、完成本地 Coding，并完成一条混合本地/远程任务。
- `read/list/search/create/edit/apply_patch`、Shell、WebFetch、SFTP 和 SSH 共享统一 ToolCall 生命周期、Artifact/Evidence 与治理入口。
- 默认模式支持计划、精确一次批准和 Session 级结构化复用授权；高度自动化模式在冻结范围内无条件运行，新 Session 恢复默认模式。
- 通用 Runtime 不导入 FleetOps 具体 ToolRuntime/Tool 名称；每个 Tool Call 只有一份 pending/running/终态事实。
- 文件修改保护用户未提交内容，真实 diff、验证和 Session Change Ledger 可核验。
- Session、Run、Message、Tool Part、计划和授权引用可跨程序重启恢复；running 外部效果不被盲目重放。
- 项目指令、统一 Artifact、上下文压缩、进度视图和使用成本从完整事实派生，不产生第二份权威状态。
- 环境名称不再硬编码决定写权限；机器目标由 Session 范围与配置 revision 冻结。
- 密码不进入模型和普通记录；SSH 不验证 host key 的风险被准确披露，不保留相反承诺。
- Phase 5 的 ActionPlan hash、CAS、Policy、canary、Audit、Evidence、unknown 和资源清理在 Phase 6 向 PreparedAction 单一事实迁移时保持或增强。
- CLI 完整验收、非集成测试、Import Linter、类型/编译检查和适用真实集成测试通过。

RAG、长期事故记忆、LSP、浏览器自动化、Session fork/revert、Commands/Skills、插件市场、多 Agent、GUI、PostgreSQL 和 Kubernetes Tool 不是 Phase 5 完成条件。

上述条件已经满足，**Phase 5 标记为已完成**。真实 Provider、Docker SSH/SFTP 和发行安装需在发布目标环境执行烟测；这属于发布门禁，不回滚阶段架构完成状态。

### 10.1 Phase 6 完成基线与 Phase 7 当前重点

Phase 6 已按以下顺序形成单 Agent 通用任务机制基线；Phase 7 的 Gateway、WebSocket 和 UI 适配必须保持这些合同：

1. **P0：单一 Agent Loop。** 删除 `ReasonNode` 的 Tool 名/错误码特判和计划专用 Workflow route；新 Tool 只通过 Registry 与统一合同接入。
2. **P0：PreparedAction 单一事实。** 现有 ActionPlan 原位演进为 Runtime 生成的精确执行对象；Policy、审批、审计与 executor 消费同一 hash。
3. **P0：TaskPlan 退出授权链。** 模型不再生成 revision，TaskPlan 不再解锁 suspended write；默认模式直接审批 PreparedAction。
4. **P0：结构化失败与重试分类。** Provider、Tool、Runtime 错误分域；失败说明前提、修复 owner 和再次尝试所需变化。
5. **P1：可信上下文与完成门禁。** unresolved call、Interaction、验证事实从 Store 投影；Runtime 只做程序性门禁，模型负责语义完成判断。
6. **P1：真实模型泛化评测。** 以动态合成 Tool、任务/措辞/顺序扰动和至少两个真实模型证明能力来自统一机制。

Git/LSP、发布硬化、Skills/Commands、MCP、RAG/长期记忆和桌面封装仍按真实需求另行排序，不得绕过 Phase 6 合同进入 WebUI。

Phase 6.2 的能力抽象和扩展治理已经完成。Phase 7 当前只处理 WebUI Delivery：浏览器通信、Session/Run 事件投影、审批与输入交互、单用户本机 Token、前端复用和暂未支持页面占位。详细修改顺序、参考代码和 No-Go 条件以 Phase 7 WebUI 开发指南为准。

## 11. 文档维护与对外叙事

本文只维护稳定的产品问题：为什么做、Agent 如何行为、系统边界在哪里、哪些能力受什么约束、按什么顺序开发以及何时算完成。字段、接口、节点和错误语义进入 Runtime 架构；逐文件实现记录进入具体设计文档；阶段性评审结论保留在评审记录中。

对外准确叙事是：

> FleetOps Agent 是一款运行在本地控制端的通用对话与任务 Agent。它可以直接回答，也可以规划、执行和验证涉及本地代码、文件、命令与远程 SSH/SFTP 环境的复杂任务；系统以 Session 范围、精确动作审批、选择性授权、多服务器 canary、Artifact/Evidence 和审计提供区别于普通 Coding/Shell Agent 的治理能力。

项目核心价值不是“AI 会执行命令”，而是让模型在一个可追踪、可验证、可治理的闭环中自主选择下一步。后续功能都必须说明它如何被模型选择、如何受治理、如何更新 State，以及如何验收；无法回答这些问题或仅用于展示技术名词的功能，不进入当前开发计划。
