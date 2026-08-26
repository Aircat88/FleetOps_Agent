# FleetOps 设计哲学

> 本文只记录短小、稳定、跨阶段适用的工程原则。产品范围见 [FLEETOPS_PRODUCT_BLUEPRINT.md](FLEETOPS_PRODUCT_BLUEPRINT.md)，实现细节见 [AGENT_RUNTIME_ARCHITECTURE.md](../具体设计文档/Phase%200～1%20基础能力维护/AGENT_RUNTIME_ARCHITECTURE.md)。当代码与本文冲突时，应先说明理由并更新设计，而不是在实现中悄悄改变边界。

## 1. 价值排序

```text
安全与正确性 > 可维护性与可读性 > MVP 可交付性 > 可扩展性 > 未经测量的性能优化
```

代码最终由人维护。不得为了追求框架完整、极致抽象或未经测量的性能，牺牲清晰的权责和自然的认知结构。

## 2. 核心原则

1. **核心保持稳定，能力向边缘扩展。** 新需求先由现有稳定协议和基础能力组合完成；只有出现新的外部协议、权威数据源、安全/原子性边界或资源生命周期时，才在边缘增加 Tool、Application Service 或 Infrastructure Adapter。领域名词和用户问法不得进入 Agent Runtime，也不得直接成为 Tool。
2. **分层解耦，依赖单向。** 上层依赖稳定接口，领域层不依赖厂商 SDK、数据库、SSH、Web 框架或具体 Agent 框架。
3. **职责单一。** 一个模块应只有一个主要变化原因；目录管理、策略治理、执行调度和业务实现不能堆进同一个 Registry 或 Agent。
4. **接口统一，厂商差异留在边界。** LLM、Tool、存储和基础设施通过项目内部协议交互，供应商 SDK、SSH 客户端或数据库对象不得泄漏到上层。
5. **少建框架层。** 只有真实复杂度、第二个使用者或重要安全边界出现后才增加抽象，不为未来想象创建空基类和空目录。
6. **允许有限局部重复。** 宁可保留几行清晰重复，也不为消除表面重复引入难懂的继承树、通用工厂或元编程。
7. **显式优于自动猜测。** Provider、插件、权限、环境和策略由配置与 bootstrap 明确装配；冲突和不兼容应尽早失败，不静默覆盖或自动纠正。
8. **组合优于继承。** Agent 通过构造器注入 LLM、ToolRuntime、Context 和服务；独立的确定性 Workflow 也通过组合接入，基类不承载 History、Memory、Tool、Trace 或 Session。
9. **运行状态按请求隔离。** 消息、预算、取消、审批、迭代次数和工具结果属于 RunContext/Agent State，不写入共享 Agent、Catalog 或全局变量。
10. **单一控制流。** 同步、异步和流式入口复用同一 Agent Loop；流式只是 RuntimeEvent 的消费方式，不能形成第二套执行语义。
11. **事实与模型投影分离。** Evidence、审计和领域状态是事实源；截断、摘要、协议修复只作用于发给模型的副本。
12. **语义决策与治理分离。** LLM 理解目标、调查环境、选择操作方式，并在通用能力通道中生成具体调查与执行内容；Runtime 根据权威 ToolCall 与 Interaction 状态决定继续、暂停或终止。代码负责环境、身份、目标、权限、风险、预算、执行范围、审批、证据和审计。通用 Runtime 不得以具体 Tool 名称或业务错误码替代协议语义；产品层可以保留有明确 owner、理由和行为测试的能力策略，但不得借此分叉主流程。
13. **安全边界不可旁路。** 模型只能提出调用意图；所有 Tool 必须经过 ToolRuntime 的可见性、Schema、Preflight、Outcome 与审计管线，外部 Tool 再按声明经过目标、策略、执行、脱敏和证据中间件。
14. **渐进建设，触发式升级。** 先交付最小垂直切片；熔断、缓存、多 Agent、热加载等能力只有在真实需求或测量证据出现后加入。
15. **替换必须可验证。** 可插拔不是“定义了接口”，而是 Fake 与真实实现通过同一契约测试，上层调用方无需改动。
16. **认知结构优先。** 目录、类名和门面应让维护者自然找到“模型在哪、Agent 在哪、工具如何执行、数据由谁保存”。
17. **单次运行先冻结再执行。** 模型、工具集、策略和环境版本在运行准入时形成不可变快照，运行中的配置变化只影响后续请求。
18. **持久化按重要性保证原子性。** Checkpoint、审批、写操作和审计失败不能留下似是而非的半状态；普通 Trace 可以采用更轻的批量写入。
19. **状态机描述允许空间，不是强制清单。** 程序定义通用可达状态、合法迁移和程序性完成条件，LLM 可以在可见能力集合内选择下一项语义动作；单次请求只经过实现其目标所必需的路径，不因存在某个阶段就强迫所有请求执行该阶段。
20. **重要控制流必须显式。** 会改变运行状态、预算、外部效果、恢复位置或完成判断的分支与迭代，必须进入 Runtime 可观察、可取消、可审计的状态迁移；组件内部只保留不改变这些运行语义的局部实现细节。
21. **按语义边界拆分工作单元。** 一个工作单元应产生一个可命名、可独立测试的业务结果；当一段逻辑具有独立的完成、失败、策略、恢复或替换边界时应拆分，反之使用函数或 Application Service 保持局部内聚。
22. **变化通过稳定合同组合。** 产品 Agent Loop 协调模型、ToolRuntime 与确定性服务；额外的确定性工作流只能作为独立应用能力组合。可替换性由 ToolCall、PreparedAction、Interaction、Result/Failure 和状态迁移合同保证，而不是由类名相同或实现可被动态加载来保证。
23. **Tool 表达通用能力面，不表达预制业务按钮。** Shell、SQL、HTTP/API 等 Tool 可以按协议和信任边界拆分；不得为“重启某服务”“删除某文件”“修改某配置”逐项开发专用 Tool 或业务 `if/else`。阶段范围可以限制当前允许的目标和副作用，但不能把一种实现命令写死成能力本身。
24. **开放世界需求不得实体化为场景 Tool。** Python、Java、Node、框架名和事故样例属于模型语义，不是 Tool 边界。新 Tool 必须对应稳定协议、权威数据源、安全/原子性边界或资源生命周期；替换领域名后若必须新增 Schema、Port 或 Handler，设计默认不合格。
25. **通用能力闭包优先。** 默认 Tool 集覆盖稳定动作空间，由模型组合参数和步骤；专业知识进入 Skill、项目指令或 Tool description。Policy 可以按效果和资源保守分类并对未知输入 fail-closed，但不得以治理枚举代替 Agent 的领域泛化能力。
26. **审批对象就是执行对象。** 路径、目标、参数、副作用分类和配置快照只规范化一次并冻结；Policy、审批、审计与 executor 消费同一事实，任何摘要或对象不一致都必须拒绝执行。
27. **软件治理不冒充系统隔离。** 工作区路径、命令模式和应用层 Policy 只能约束正常产品路径；涉及主机、账户、服务、网络和持久进程时仍需最小权限与 OS 级隔离，对外叙事必须说明边界。
28. **敏感数据在持久化边界统一脱敏。** Evidence、Audit、Transcript 和调试记录在写入前执行集中脱敏；调用方不能依赖样例干净或各自处理，脱敏失败不得回退写入原文。

本项目将“每出现一种用户场景，就新增一条专用 Tool/Schema/Port/Adapter/Prompt/测试纵向切片”的做法定义为**场景驱动的能力特例化（use-case-driven capability specialization）**。它的本质是抽象层级错误：把开放世界中的问题名词误当成有限的软件能力边界，造成需求与代码一一绑定、默认 Tool 膨胀和组合爆炸。

成熟做法是建立一个按协议、资源和副作用划分的稳定能力闭包，由模型理解开放世界语义并组合参数与步骤，由 Runtime 统一负责解析、范围、权限、冻结、执行、验证、恢复和审计。领域知识优先留在模型、项目指令或按需 Skill；供应商差异进入 Adapter/Plugin；Policy 对未知调用保守治理，但不得用领域白名单代替 Agent 的泛化能力。

## 3. Python 类型与接口准则

### 3.1 Pydantic 用在数据边界

Python 是动态类型语言。Pydantic 的主要价值，是在不可信数据或跨模块数据进入系统时完成解析、校验和清晰报错，避免错误数据深入核心后才失败。

```python
from pydantic import BaseModel, Field

class ServiceStatusInput(BaseModel):
    host_id: str = Field(min_length=1)
    service_name: str = Field(min_length=1)
```

应该使用 Pydantic 的位置：

- API 请求和响应。
- 配置与环境变量加载。
- LLM 结构化输出。
- Tool 输入和输出 Schema。
- ToolDefinition、Tool allowlist 与未来第三方包清单。
- 持久化 checkpoint 等需要版本校验的数据边界。

不应机械使用 Pydantic 的位置：

- 只在单个函数内部使用的临时变量。
- 已经由可信代码构造的简单内部状态。
- 性能敏感且没有外部输入的纯计算对象。

内部值对象优先使用普通 `dataclass`；无状态计算优先使用函数。Pydantic 负责数据形状，不替代权限、风险、证据充分性等业务规则。

### 3.2 Protocol 是默认可替换接口

Agent、LLMClient、ToolRuntime、EventSink、Repository 和 Adapter 默认使用小型 `Protocol`。它允许 Fake、第三方实现和现有类按结构满足接口，不强迫所有实现继承某个框架基类。

```python
from typing import Protocol, runtime_checkable

@runtime_checkable
class Agent(Protocol):
    async def run(self, request, context): ...
```

Protocol 只统一调用方式，不提供 History、Memory、Tool 或 Session 默认实现。bootstrap 可用 `isinstance(agent, Agent)` 拒绝缺少 `run()` 的对象；静态类型检查负责签名兼容，接口行为仍必须通过契约测试验证。

### 3.3 ABC 用于确有共同继承关系的扩展点

`ABC + @abstractmethod` 可以强制继承该基类的子类实现指定方法：

```python
from abc import ABC, abstractmethod

class AgentABC(ABC):
    @abstractmethod
    async def run(self, request, context):
        ...
```

但它只能约束“选择继承该基类”的实现，不能证明方法行为正确。FleetOps 的通用 Agent 契约仍使用 Protocol；只有同时满足以下条件时才引入 ABC：

1. 框架明确拥有并控制全部实现的继承关系。
2. 已有至少两个真实实现。
3. 存在稳定的共同生命周期或共享实现，组合不如继承清晰。

抽象基类必须保持小型；`@abstractmethod` 不得成为向 BaseAgent 持续塞入功能的入口。

## 4. 来自参考实现的取舍

从 Nanobot 吸收：核心稳定、能力向边缘扩展、少建层级、允许有限重复、显式配置、单次运行隔离和上下文治理。

从 HelloAgents 吸收：统一 LLM/Message 协议、结构化工具结果、异步执行、上下文构建、渐进能力加载和模块契约测试。

明确不吸收：上帝 BaseAgent、全局可变 Registry、Registry 同时执行工具、多套彼此分叉的 Agent 循环、静默覆盖、任意目录扫描，以及把 Policy、审批、审计和 verified Writer 等治理机制伪装成模型可旁路的普通 Tool。知识与记忆检索可以是模型可选能力；长期记忆只允许模型提议候选内容，正式写入仍由验证规则控制。具体依据见 [HELLOAGENTS_REFERENCE_GUIDE.md](../具体设计文档/Phase%200～1%20基础能力维护/HELLOAGENTS_REFERENCE_GUIDE.md)。

## 5. 代码评审自检

提交代码前至少回答：

1. 这项功能属于哪一层，谁拥有它的数据和生命周期？
2. 是否把领域特例带进了 Runtime 或通用接口？
3. 是否可以用更简单的函数、具体类或组合完成？
4. Pydantic 是否只用于真实数据边界？
5. 新基类是否已有两个真实实现和稳定共享行为？
6. 是否引入了全局可变状态、隐式自动发现或静默覆盖？
7. 同一 Agent 并发运行时是否会串状态？
8. 是否存在绕过 ToolRuntime、Policy、Approval、Audit 或 Evidence 的调用路径？
9. 替换实现时是否有契约测试证明上层不变？
10. 这项复杂度是否服务当前 MVP；如果不是，触发条件是什么？
11. 工作流是否把可选阶段误写成所有请求都必须经过的固定清单？
12. 影响运行语义的分支或迭代是否对 Runtime、预算、取消和事件可见？
13. 工作单元的边界是否对应一个可独立验收的语义结果？
14. 新增变化应扩展现有分支、拆出新工作流，还是形成新的 Agent；判断依据是否来自完成定义而非表面差异？
15. LLM 是否可以在合法范围内自主选择回答或 Tool 调用，暂停是否由 Runtime 的权威 ToolCall/Interaction 状态触发，而不是被固定诊断步骤或 Tool Handler 路由提前替代？
16. 用户补充和能力结果是否先进入 State，再由 Context 投影回模型？
17. Policy 审查、用户批准和 executor 接收的是否为同一个冻结对象？
18. 工作区内命令是否仍可能产生主机、账户、服务、网络或持久进程副作用？
19. 所有持久化与调试输出是否在统一边界脱敏，并对失败采取 fail-closed？
20. 新 Tool 是否对应稳定协议或治理边界，而不是把某种语言、框架、软件、客户问法或事故样例固化为产品能力？
21. 把需求中的 Python/Java/服务名替换为同类名词后，现有基础 Tool 是否仍能完成；如果不能，缺的是通用动作还是仅仅缺一段专业知识？
22. 能否通过 Tool 参数、组合、Skill、项目指令、Adapter 或 Policy 规则扩展，而不新增 Tool、`kind` 枚举、AgentLoop 分支和场景 Port？

## 6. Phase 5 已实现基线

截至 2026-08-08，生产实现采用以下权威边界：

1. 通用 `agent_runtime` 只拥有运行、节点、预算、取消和事件协议，不依赖 FleetOps Tool、应用服务或基础设施。
2. SQLite 是 Session、Run、Message、TaskPlan、ActionPlan、Authorization、ToolCall、usage 和 Artifact 元数据的恢复事实；Transcript、Audit 和 Runtime Event 只做投影。
3. ToolCall 在 assistant Message 接受时以 `pending` 原子写入，dispatch 前进入 `running`，并以 CAS 写入唯一终态。等待精确审批的冻结调用跨重启保留，已 dispatch 且效果不明的写调用恢复为 `unknown`，不自动重放。
4. 默认模式区分 TaskPlan 批准与具体 ActionPlan 授权；一次性 Authorization 在 SQLite 中原子消费。Full-auto 只在冻结 workspace、machine scope、config revision 和 TaskPlan 内生效。
5. Tool 层统一返回 `artifact_refs`。产品层可以把相关 Artifact 展示为 Evidence，但不得建立第二份输出事实。Session 支持占用统计、结构化导出和 tombstone 驱动的关联清理。
6. Workspace 只接受受限相对路径和 hash 乐观锁；文件 patch 先校验全部输入再原子提交。Credential payload 只在 Credential Store 与远程 Adapter 边界解析。
7. SSH 当前不验证服务端 host key，必须把主动劫持风险明确展示为产品限制；不得把生成的 `known_hosts` fixture 描述为生产身份保证。
8. Capability analysis 只负责把协议输入归一化为 effect/path/network/process 事实；Policy service 只负责规则判断；Permission service 只保留兼容导出，批准状态继续归 Session 所有。
9. Change Ledger 由独立应用服务从结构化 Tool/Workspace 结果派生，供 Agent State、最终回答和 Console 共用；任何自然语言摘要都不能成为改动事实源。
10. Context compaction 使用专门提示词驱动 LLM 生成结构化摘要。完整请求按模型 context limit、输出/buffer 预留和可配置触发比例（默认 80%）提前压缩；最近 token 预算动态计算，保留最近两轮与受保护 Tool。未配置的模型 context limit 默认 256k。摘要以 coverage/tail Message 追加到 SQLite，原始 Message 不修改，治理事实从 Store 确定性注入。

该基线由 unit、contract、e2e 与 Import Linter 门禁共同约束；最终证据为 `263 passed, 5 skipped` 和 `2 kept, 0 broken`。新增能力必须扩展这些权威对象或窄端口，不得重新引入内存 Session、Tool attempt、Evidence 双写或具体 Tool 名称路由。

## 7. Phase 6～9.1B 已完成状态

截至 2026-08-20，Phase 6 的单一 Agent Loop、PreparedAction、结构化失败、恢复投影、Completion Gate 和通用能力边界修正均按阶段范围完成，**Phase 6 标记为已完成**。Phase 6 机制方案见 [Phase 6 通用智能工作流与复杂任务执行开发指南](../具体设计文档/Phase%206%20通用智能工作流与复杂任务能力/PHASE6_GENERAL_AGENT_REASONING_AND_EXECUTION_GUIDE.md)，能力边界修正见 [Phase 6.2 通用能力边界与 Tool 治理修正开发指南](../具体设计文档/Phase%206%20通用智能工作流与复杂任务能力/PHASE6_2_GENERALIZED_CAPABILITY_BOUNDARIES_AND_TOOL_GOVERNANCE_GUIDE.md)。以下合同作为已完成基线，Phase 7 及后续阶段不得破坏：

1. **主产品只有一个 Agent Loop。** 模型每轮选择最终文本或 ToolCalls；Runtime 只根据通用生命周期产生 `CONTINUE`、`SUSPEND`、`STOP`，不得按 Tool 名称、业务场景或 recovery error set 分支。
2. **ToolCall 是统一动作中间表示。** 文件、Shell、Web、SFTP、SSH 与未来能力通过 Registry、Schema、prepare/execute 接入；新增 Tool 不得修改 Agent Loop 或全局 Prompt。
3. **模型拥有语义，Runtime 拥有协议。** 目标理解、调查策略、语义参数、修复策略和语义完成判断属于模型；ID、revision、CAS、状态迁移、冻结、授权、重试时钟和程序性完成门禁属于 Runtime。
4. **Runtime 可确定的值不得进入模型必填 Schema。** 模型不生成 plan/action/session revision、内部 ID、hash、批准状态或 authorization ID。
5. **PreparedAction 是唯一审批与执行对象。** Phase 5 的 ActionPlan 原位演进为 PreparedAction；Policy、审批、Audit 和 executor 消费同一冻结对象，禁止再建立平行计划事实。
6. **TaskPlan 只表达语义任务状态。** 它可以记录目标、步骤、状态和验证意图，但不得授权副作用、绑定写调用或决定 Session permission；简单任务不强制创建 TaskPlan。
7. **Tool Handler 不拥有产品控制流。** 计划专用 ToolDirective、AwaitPlanApprovalNode 和按错误码筛选 Tool 的 ReasonNode 逻辑必须删除；用户输入和审批统一为持久化 InteractionRequest。
8. **错误按 Provider、Tool、Runtime 分域。** ToolFailure 必须给出 failed precondition、repair owner、required change 和 fact version；已知冲突不得折叠为 `handler_internal_error`，Provider retry 不创建重复 ToolCall。
9. **收敛依据前提变化。** 参数 JSON 外观变化不代表进展；固定只读调查次数不得替代通用 token、时间、调用预算和失败前提判断。
10. **语义完成与程序性完成分离。** 模型判断证据是否满足用户目标；Runtime 只阻止存在未决 Interaction、未终结/unknown ToolCall 或必要验证未收口时输出成功终态。
11. **Store 是恢复事实，Agent State 是投影。** unresolved call、PreparedAction、Interaction、authorization 和验证事实从持久 Store 确定性投影，不在 Node 或 LLM 摘要中维护第二份权威状态。
12. **替换批次必须同步删除旧路径。** 只新增 adapter、Prompt 或兼容分支不算完成；每批必须有删除清单、迁移门禁和动态合成 Tool 的零核心改动测试。

Phase 6 已解决同一 Session 中先创建文件、再编辑文件时的 TaskPlan revision 冲突及其控制流根因；Phase 6.2 已删除场景切片、恢复受治理通用本机执行、按调用事实分类效果、修正 Prompt 与 Tool 装配边界，并以跨语言/未预先命名对象的同路径验收确认新增问题类别不需要新增生产代码。Phase 7～8.3 随后完成了 WebUI/Electron 交付、Skill 能力层、附件导入、附件到模型输入的 Resolver/Provider lowering、原子取消和文档准备闭环。Phase 9.1B 随后完成了独立记忆模块、受权来源、候选确认、持久化活动、异步审查、可重建检索与产品管理面；待确认候选是内部状态，不是外部写授权，正式记录仍只能由用户确认。Phase 0～9.1B 当前均为**已完成**；后续工作只能在不破坏这些事实源和安全边界的前提下作为维护或新阶段提出。

## 8. Phase 8 专业能力与知识层原则

1. Skill 与附件都是受管外部内容，不得改变 System、Policy、Scope、Approval 或 ToolRuntime 合同。
2. Skill 采用应用数据目录中的内容哈希 SSOT，并以数据库元数据、文件清单和内容哈希共同证明可用性；缺失或损坏的包必须可检测、可重物化、可审计。
3. 附件必须经过 Managed Blob、Attachment Resolver、Provider-neutral content parts 和 Provider lowering 四层；上传成功不等于模型可读。
4. 模型能力采用闭世界声明；未知的附件、视觉、PDF、音频或 Provider File 能力按不支持处理，不得根据 Provider 名称猜测。
5. TXT/MD/PDF/Office 提取内容必须以不可信外部内容进入模型；不得通过 Workspace `list_files/read_file` 替代受管附件来源。
6. Electron renderer 不接触本机路径、`fs` 或目录遍历；主进程只返回安全 AttachmentRef。
7. Interaction、Run、Session、ToolCall 和附件快照的取消/清理必须在持久化状态上闭合，迟到结果不得复活已取消状态。

## 9. Phase 7 WebUI 接入原则

1. WebUI 是 Delivery 层，不得成为第二个 Agent Loop、Policy、ToolRuntime 或恢复事实源。
2. 优先复用 nanobot WebUI 的 React/Vite/Tailwind、对话布局、流式合并、活动时间线和测试；通过 FleetOps Gateway 适配 REST/WebSocket，不复制 nanobot 的业务后端。
3. SQLite 的 Session、Run、Message、ToolCall、Interaction、Artifact 和 Audit 是唯一事实；浏览器状态和 WebUI transcript 只能是可丢弃投影。
4. 第一版只服务本机单用户；Token、actor、origin、payload 上限和事件隔离必须在 Gateway 明确处理。
5. Phase 7 的历史 unsupported 页面仍保留明确占位；已由 Phase 8.1～8.3 完成的 Skill、附件和模型输入能力必须走真实 Gateway/API，不发送假请求，不伪造成功。
6. FleetOps 的 PreparedAction、审批、unknown、验证和 SSH host key 风险必须在界面中可见，不能被普通工具活动摘要掩盖。
7. 界面布局、颜色、字体层级、间距、动效和响应式规则以 nanobot WebUI 为视觉基线；不得自行重新设计。浏览器和未来桌面壳必须使用同一份 React/CSS/资源构建产物，桌面差异仅限系统窗口区域，并通过截图回归验证。
8. 日常开发使用 Vite HMR 和桌面壳开发模式，不以每次修改后生成 exe 作为预览方式；正式打包只用于发布候选版本验证。

## 10. Phase 10 能力强化原则

1. Phase 10 的上位范围以[总体闭环实施方案](../具体设计文档/Phase%2010%20多服务器运维强化/PHASE10_OVERALL_CLOSED_LOOP_IMPLEMENTATION_PLAN.md)为准；10.1 和 10.2 不能自行扩大平台、Tool、服务器或远程效果边界。
2. 首发是 Windows 本机单用户 Electron + Local Gateway；Electron renderer、preload 和 IPC 不得运行 SSH、Shell、LSP 或读取 secret。
3. 服务器必须先成为受治理资产，再进入 Project 和 Session 范围；消息中的 IP、hostname 或 Tool 参数不能构成授权。
4. 新 Session 默认原子继承项目全部有效服务器，但该默认只产生授权快照，不代表已建立 SSH 连接；会话范围只能在项目上界内变化。
5. SSH 主机身份 pinning 和 Windows 安全凭据存储是产品连接的前置条件；`known_hosts=None` 与明文凭据只能存在于迁移前基线或明确隔离的 fixture，不能进入新产品路径。
6. UI 保持 nanobot 同构主壳，字体/token/primitives/Settings/Thread 组件、Lucide 图标和既有动效必须优先从冻结 nanobot 源码直接复用并登记 source/hash；没有现成组件时才允许组合既有 primitives 做最小适配，不得凭感觉另定样式。服务端 DTO/revision 是唯一权限事实，前端本地状态不能扩大服务器或 Tool 范围。
7. 10.2 只实现文件、Search、PowerShell、Verification 和 LSP；不得为 MCP、多 Agent、浏览器、调度或跨平台 Shell 提前建立生产抽象。
8. Phase 10 只交付直连 Linux 多服务器只读调查。远程写操作、生产接入和新网络拓扑必须分别评审，不能由现有审批框架自动推导为已获授权。
