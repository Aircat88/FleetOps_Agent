# Phase 6 通用智能工作流与复杂任务执行开发指南

> **当前规范状态（2026-08-13）：** 本文定义的单一 Agent Loop、PreparedAction、Interaction、结构化失败、恢复投影与 Completion Gate 已成为 Phase 6 机制基线；本文不再是“从 Batch 0 开始开发”的当前阶段入口。Phase 6.1 引入的场景 Tool 偏差及当前开发状态，以 [Phase 6.2 通用能力边界与 Tool 治理修正开发指南](PHASE6_2_GENERALIZED_CAPABILITY_BOUNDARIES_AND_TOOL_GOVERNANCE_GUIDE.md) 为准。在 Phase 6.2 门禁全部通过前，Phase 6 整体状态为进行中。

> 文档状态：机制设计归档 / 已实现基线 / 当前能力边界由 Phase 6.2 修正
>
> 版本：v3.1
>
> 编制日期：2026-08-12 / Asia/Shanghai
>
> 阶段归属：Phase 6 通用智能工作流与复杂任务能力
>
> 前置基线：[Phase 5.5.2 CLI 体验优化实施规格](../Phase%205.5%20真实使用体验闭环/PHASE5_5_2_CLI_EXPERIENCE_OPTIMIZATION_GUIDE.md)
>
> OpenCode 参考基线：本地 `design_guidelines/参考代码/opencode`，固定提交 `bc2d3df05f882dcc3291208e69881e625fd55c31`，MIT License
>
> 本文对象：准备实施 Phase 6 的架构师、开发人员、测试人员和代码审阅者

## 1. 架构决策摘要

Phase 6 不修补“写文件时 revision 冲突”这个表面故障，而是替换导致该故障的一整条错误控制流。

最终决策如下：

1. **产品主循环收敛为一个 Agent Loop。** 模型在每一轮自主选择提交结构化 CompletionProposal 或生成 ToolCalls；用户信息请求也是普通语义 Tool，结果作为新观察回到下一轮，直到完成或暂停。
2. **ToolCall 是统一动作中间表示。** 文件、Shell、Web、SFTP、SSH 和未来能力都通过同一调用协议进入 Runtime；“命令”不等同于 Shell 字符串，而是可校验、可治理的类型化动作。
3. **模型拥有开放世界语义，Runtime 拥有确定性协议。** 模型负责理解目标、调查、选择能力、生成语义参数和判断证据是否满足用户目标；Runtime 负责 ID、版本、状态迁移、冻结、权限、重试、持久化和程序性完成门禁。
4. **副作用审批只绑定 Runtime 生成的精确执行对象。** 当前 `ActionPlan` 演进为唯一的 `PreparedAction`；Policy、审批、审计和 executor 消费同一冻结对象。
5. **`TaskPlan` 退出安全授权链。** 它可以作为模型维护的语义任务清单和用户沟通材料，但不得再成为写操作的前置协议、权限凭证或恢复路由。
6. **删除按错误码和 Tool 名称分叉的主流程。** `ReasonNode` 不得识别 `task_plan_revision_required`，不得动态只开放 `fleetops_present_plan`，不得为 create/edit/delete/rename 增加分支。
7. **失败是结构化观察，不是笼统的 retryable 字符串。** 每个可预期失败都说明失败前提、修复 owner、再次尝试的必要变化和安全上下文；Provider 重试不混入 Tool 错误。
8. **语义完成与程序性完成分开。** 模型判断用户目标是否满足；Runtime 只阻止存在未决调用、未知副作用、未完成必要验证或等待交互时输出成功终态。
9. **用户交互只有一个持久生命周期。** 追问、精确批准和 Session 扩围统一为 InteractionRequest；request ID、CAS、actor、TTL 和 action hash 由 Runtime 管理，Console/AgentState 不保存第二份等待事实。
10. **副作用不承诺外部 exactly-once。** 每个 Tool 声明 replay semantics 和 verification contract；dispatch 后不确定性进入 unknown，通过 reconcile/调查收口，绝不盲目重放。

### 1.1 是否值得实施与改动规模

**结论：值得做，但必须按本指南作为一次跨层架构迁移实施，不应按 revision 缺陷修复实施。** 当前故障已经证明模型能生成正确 `edit_file` 调用，却被 TaskPlan revision、Tool 名路由和无信息错误挡住；继续修补旧链会增加专用状态和恢复分支。OpenCode `session/prompt.ts::runLoop()`、`tool/registry.ts`、`session/processor.ts`、Question/Permission continuation 和 structured-output 已共同证明：开放式模型循环、边缘 Tool 注册、单一调用生命周期和结构化最终提交可以组成更小的核心控制面。FleetOps 需要在该合同上保留更严格的精确治理、持久恢复和远端 unknown 语义。

本阶段改动规模为**大、跨模块、可分批**，不是单文件或单服务修改：

| 改动面 | 主要范围 | OpenCode 依据/灵感 | FleetOps 主要风险 |
|---|---|---|---|
| Agent 控制流 | Workflow/Node/Reason/Prompt 替换为固定 AgentLoop | `session/prompt.ts::runLoop()` | 新旧主循环并存导致双状态机 |
| Tool Runtime | Registry、prepare、execute、failure、reconcile、批次语义 | `tool/registry.ts`、`tool/tool.ts`、write/edit/apply_patch | 动态 Tool 又反向修改核心循环 |
| 治理与执行对象 | ActionPlan 演进为 PreparedAction，Policy/approval/audit/executor 同 hash | write/edit/apply_patch 的 diff -> ask -> 同调用执行 | 批准后重建参数或形成双执行事实 |
| Session 与交互 | ToolCall、Interaction、授权、恢复、compaction | `session/processor.ts`、`message-v2.ts`、Question/Permission | 内存 State 与 Store 竞争、回复错对象 |
| 持久化迁移 | SQLite v5 -> v6、active/legacy 隔离、backup/restore | Processor 单一 Tool Part 与 request identity；跨进程部分是 FleetOps 增强 | 旧授权误复用、running effect 被重放 |
| 完成与验证 | VerificationFact、CompletionProposal、Completion Gate | snapshot patch、diagnostics、`createStructuredOutputTool()` | Tool success 被误当作任务 success |
| 产品界面 | Console decision view、events、response/session phase | Question/Permission 共享 request/reply/reject 生命周期 | UI 保存第二份等待状态 |
| 测试与文档 | 架构、迁移、故障注入、真实模型、README/设计同步 | OpenCode 的状态、retry、cleanup 合同作为消融基线 | demo 样本通过但泛化和恢复退化 |

第 10 章文件地图覆盖 30 个以上现有文件/区域并新增 6 个明确 owner 模块；实际变更量必须在 Batch 0 通过 import/call graph 和 v5 fixture 再冻结，不在缺少调用图时承诺人日。收益判断和停止条件是对称的：若无法删除旧 owner、无法完成 v5 -> v6 恢复演练，或真实模型门禁不能证明通用循环优于旧链，则对应批次 No-Go；不得以“已投入”为理由继续合并。

因此，第一批开发不得只做以下修改：

- 把 `revision: 1` 改成 `revision: 2`；
- 在 Repository 中自动 `MAX(revision) + 1` 后保留原控制流；
- 给模型增加“先查询 revision”或“失败后调用计划 Tool”的 Prompt；
- 给 `edit_file`、Markdown 或该中文提示词增加专用恢复分支。

这些做法只能让一个样本暂时通过，不能恢复模型的泛化能力。

## 2. 基线故障与真正根因

### 2.1 已确认的运行证据

同一 Session 先创建 `test01.md`，随后要求向该文件写入《红楼梦》第一章剧情梗概。故障 Run 为 `r-41391890e75346aba5dc5772870a5dd4`，Session 为 `s-ugCK8Yph51zX7gxmeHjCZCborKCv-q06`，原始转录为 `conversation_history/20260811T142608.162422Z_demo_d87114f6a981.jsonl`。

实际链路是：

1. 模型调用 `read_file`，得到正确文件内容与 content hash。
2. 模型正确选择 `edit_file`，生成了完整正文、旧文本和 hash。
3. Runtime 以 `task_plan_revision_required` 拒绝并暂停原调用。
4. `ReasonNode` 根据该错误码改写 Prompt，并把可见 Tool 强制缩减为 `fleetops_present_plan`。
5. `PresentPlanInput` 要求模型生成 `revision`；模型连续提交 `revision: 1`。
6. SQLite 已存在同 Session 的 revision 1，`UNIQUE(session_id, revision)` 冲突。
7. 已知存储冲突被折叠为 `handler_internal_error`，模型不知道失败前提没有改变。
8. 三次无效尝试后 convergence guard 以 `agent_stalled_on_tool_validation` 终止。

模型已经正确完成目标理解、事实调查、能力选择和参数生成。失败发生在模型不应负责的协议层。

### 2.2 直接缺陷不是完整根因

直接缺陷是 revision 所有权错误，但继续追问“为什么模型智力发挥不出来”，可以得到更深一层原因：

| 当前设计 | 隐含假设 | 后果 |
|---|---|---|
| 模型填写持久层 revision | 模型知道数据库当前并发状态 | 模型被迫猜测不可见事实 |
| 写调用失败后再生成 TaskPlan | 计划协议属于模型推理任务 | 简单动作被强制进入专用恢复流程 |
| `ReasonNode` 按错误码筛 Tool | 程序比模型更知道下一步语义动作 | 通用推理空间被硬编码分支替代 |
| Tool Handler 返回流程 Directive | 每种能力知道产品工作流下一节点 | 新交互类型持续扩张核心枚举和路由 |
| TaskPlan 与 ActionPlan 双重治理 | 高层计划可以安全授权未来精确动作 | 两份计划身份、hash、revision 和恢复关系相互耦合 |
| `retryable: bool` | 所有重试只有“能/不能”两类 | Provider、并发、参数、用户输入和权限被混为一谈 |
| 固定只读调查次数 | 简单任务的经验阈值适用于所有任务 | 复杂任务在获得足够事实前被截断 |
| 参数 digest 代表进展 | JSON 变化等于失败前提变化 | 模型改写无关字段也会消耗轮次 |

完整根因是：**FleetOps 把开放世界的语义控制、确定性的协议控制和产品交互路由揉进了同一组 Node、Directive、Prompt 和计划对象。模型既被要求猜 Runtime 状态，又在真正需要推理时被代码接管选择。**

### 2.3 本阶段要恢复的能力

Phase 6 的目标不是让模型“更自由地绕过规则”，而是让每一层只做自己可证明正确的事情：

- 模型能够对未预见过的任务组合进行调查、分解、行动和修复；
- Runtime 无需理解“红楼梦”“删除配置”或“部署服务”的业务含义，也能统一治理每个动作；
- 新 Tool 注册后，不修改主循环、ReasonNode 或全局 Prompt 即可被模型使用；
- 安全边界比当前更强，因为批准对象和执行对象减少为一份精确事实。

## 3. 第一性原理

### 3.1 Agent 面对的是部分可观察环境

用户只描述目标，不会提供所有文件状态、运行环境、依赖关系和异常分支。Agent 必须通过多轮观察逐步减少不确定性。任务路径无法由框架提前穷举，因此：

> **框架只能定义动作协议和安全边界，不能定义开放世界任务的固定步骤。**

文件创建、内容修改、重命名、删除、本地构建、远程发布只是不同 Tool 的语义，不是不同 Agent 工作流。

### 3.2 大模型是语义策略，Runtime 是确定性状态机

模型擅长：

- 从自然语言恢复目标与约束；
- 在不完整信息下选择下一项调查；
- 生成内容、命令、补丁和验证策略；
- 根据新观察改变方案；
- 判断证据是否语义上满足用户请求。

Runtime 擅长：

- 生成唯一 ID、版本和时间；
- 原子状态迁移与 CAS；
- Schema 校验、路径归一化和目标解析；
- Policy、审批绑定、授权消费和审计；
- 超时、取消、Provider 重试与崩溃恢复；
- 判断是否仍有未决或未知状态。

任何字段都应通过一个问题决定 owner：

> 该值需要理解用户意图，还是可以由当前可信状态唯一计算？

前者属于模型，后者属于 Runtime。不能因为模型能输出 JSON，就把 Runtime 元数据交给模型。

### 3.3 ToolCall 是统一命令，不是统一使用 Shell

自然语言不能直接执行，必须先翻译为稳定的动作中间表示：

```text
User intent -> LLM semantic decision -> typed ToolCall -> Runtime PreparedAction -> Adapter execution
```

`ToolCall(name, semantic_arguments)` 是统一“命令”。具体 Tool 可以落到文件 API、子进程、SSH、SFTP、HTTP 或未来插件。统一机制不意味着把所有动作拼成 Shell 字符串；那会丢失 Schema、精确范围、diff、幂等性和最小权限信息。

### 3.4 叶子能力允许领域知识，核心控制流不允许领域分支

“框架不为场景特化”不等于 Tool 内不能理解自己的协议：

- `edit_file` 必须知道文本匹配、hash 和 diff；
- SSH Tool 必须知道目标、argv、退出码和连接错误；
- SFTP Tool 必须知道本地/远程路径和传输校验。

这些知识应封装在 Tool、Capability Analyzer 或 Adapter 边缘。核心层只看到 ToolDefinition、PreparedAction、ToolResult 和统一状态迁移。新增一种 Tool 时，核心文件不应出现它的名称。

### 3.5 反馈质量决定推理质量

模型不能从 `handler_internal_error` 推导正确修复。每次观察至少应回答：

- 发生了什么；
- 哪个前提不成立；
- 谁能改变该前提；
- 再次尝试前必须出现什么变化；
- 哪些事实已经确认，哪些仍未知。

提高错误反馈的信息密度，比在 Prompt 中增加更多场景规则更能提升泛化。

### 3.6 安全由精确对象保证，不由模型承诺保证

模型生成的自然语言计划适合沟通，但不能证明最终执行参数。真正可授权的对象必须由 Runtime 在执行前根据已校验输入生成，并由 hash 绑定：

> **同一 `PreparedAction` 必须被 Policy 审查、用户批准、Audit 记录并交给 executor。**

模型不生成 action ID、hash、revision、approval ID 或 authorization ID。

### 3.7 完成有两种不同含义

- **语义完成：** 现有事实是否满足用户目标。由模型判断。
- **程序性可完成：** 是否没有 pending/running/suspended/unknown 调用，是否已经满足声明的验证责任，是否没有等待用户交互。由 Runtime 判断。

Runtime 不应实现“红楼梦梗概是否写得好”这类语义验证；模型也不能在仍有 unknown 副作用时宣告安全完成。

## 4. 从 OpenCode 吸收什么

本阶段只吸收行为合同，不复制 TypeScript、Effect、AI SDK 或 UI 技术栈。

| OpenCode 固定提交中的源码事实 | 应吸收的原则 | FleetOps 适配 |
|---|---|---|
| [`session/prompt.ts`](../../参考代码/opencode/packages/opencode/src/session/prompt.ts) 的 `runLoop()` 反复投影消息、解析 Tool、执行并继续，直到 finish/stop | 一个开放式模型循环，而不是任务场景状态机 | FleetOps 主产品只保留 Reason -> Act/Observe -> Reason；暂停和终止是通用生命周期 |
| [`tool/registry.ts`](../../参考代码/opencode/packages/opencode/src/tool/registry.ts) 从 registry 解析内建、插件和 MCP Tool，并统一包装 execute | 新能力在边缘注册 | 新 Tool 不修改 ReasonNode、Workflow routes 或全局错误码集合 |
| [`tool/tool.ts`](../../参考代码/opencode/packages/opencode/src/tool/tool.ts) 的 Context 携带 session/message/call/abort，Schema 错误统一投影 | 调用身份和参数校验属于 Runtime | ID、取消和安全错误投影由统一 ToolRuntime 注入 |
| [`tool/write.ts`](../../参考代码/opencode/packages/opencode/src/tool/write.ts)、[`tool/edit.ts`](../../参考代码/opencode/packages/opencode/src/tool/edit.ts) 在同一 execute scope 内计算 diff、`ctx.ask()`、继续原调用并返回 diagnostics | 审批嵌入精确执行生命线 | `PreparedAction` 在 preflight 后冻结；批准后恢复同一对象，不重新采样 |
| [`permission/index.ts`](../../参考代码/opencode/packages/opencode/src/permission/index.ts) 由 Runtime 生成 request ID，以 Deferred 等待并按同一 ID 恢复 | 用户交互是 Runtime continuation | FleetOps 持久化 InteractionRequest，跨 Run 恢复同一冻结动作 |
| [`session/processor.ts`](../../参考代码/opencode/packages/opencode/src/session/processor.ts) 统一维护 Tool pending/running/completed/error，并在 cleanup 收口中断调用 | Tool 状态只有一份事实且作用域必清理 | SQLite ToolCall 是权威状态；所有退出路径执行统一 finalization |
| [`tool/tool.ts`](../../参考代码/opencode/packages/opencode/src/tool/tool.ts) 的 `InvalidArgumentsError`、edit 的精确错误、write/edit 的 diagnostics | Tool 失败必须能驱动下一步 | 稳定失败前提、修复 owner、所需变化和 bounded diagnostics 回到模型 |
| [`session/retry.ts`](../../参考代码/opencode/packages/opencode/src/session/retry.ts) 只对 Provider 瞬态错误退避，context overflow 不盲重试 | 传输重试与语义修复分离 | ProviderRetryPolicy 不进入 ToolError，也不创建重复 ToolCall |
| [`tool/todo.ts`](../../参考代码/opencode/packages/opencode/src/tool/todo.ts) 由模型维护语义 todo，但 todo 不成为文件写入的权限凭证 | 计划用于模型认知和用户沟通 | TaskPlan 变为可选 TaskRecord，不参与 Action 授权 |
| [`session/message-v2.ts`](../../参考代码/opencode/packages/opencode/src/session/message-v2.ts) 保持 Tool Call/Result 成对并把未完成调用投影为 interrupted | 模型上下文必须协议完整 | compaction/resume 保护调用配对和未决交互，不用自然语言恢复治理状态 |
| [`session/prompt.ts`](../../参考代码/opencode/packages/opencode/src/session/prompt.ts) 的 `createStructuredOutputTool()` 以调用 Schema 捕获最终结构化结果，缺失结构化结果时显式失败 | 最终提交可以是受 Schema 约束的协议对象，而不是只能解析自然语言 | FleetOps 使用 `CompletionProposal` 表达结果类型、用户文本和证据引用；Provider 不支持原生 structured output 时可使用 Runtime 注入的协议级完成 Tool，但该 Tool 不进入领域 Registry |
| [`question/index.ts`](../../参考代码/opencode/packages/opencode/src/question/index.ts) 和 [`tool/question.ts`](../../参考代码/opencode/packages/opencode/src/tool/question.ts) 生成 request ID、关联 session/message/call，并区分 reply/reject | 用户问题与审批都应是可寻址 continuation | FleetOps 把该生命周期持久化为统一 `InteractionRequest`，增加 CAS、actor、TTL、跨进程恢复和 action hash 绑定 |
| [`session/processor.ts`](../../参考代码/opencode/packages/opencode/src/session/processor.ts) 在 `step-finish` 记录 snapshot patch，在 cleanup 中等待全部 ToolCall 并把未完成调用统一标为 interrupted | 变更事实、调用收口和最终文本必须按统一生命周期排序 | FleetOps 先持久化结果、Receipt、VerificationFact 和 Change Ledger，再允许 Completion Gate 接受最终提交；并为外部副作用保留 unknown 而不是一律 interrupted |
| [`tool/apply_patch.ts`](../../参考代码/opencode/packages/opencode/src/tool/apply_patch.ts) 在一次 `ctx.ask()` 中展示完整多文件 diff，批准后按同一解析结果执行 | 多目标动作应整体 prepare 后再批准，不能批准后重新采样 | FleetOps 对副作用批次先完整 prepare；默认只读调用可并行，副作用调用按显式批次合同串行或由单个 Tool 在内部治理 canary |

明确不照搬：

- wildcard `always allow` 和 Coding Agent 的宽松信任假设；
- 仅内存 pending permission；FleetOps 必须跨程序重启恢复；
- Bash 中心的路径与副作用判断；FleetOps 保留 PowerShell AST、结构化 argv 和协议级分析；
- OpenCode 对单机文件编辑的风险模型；FleetOps 保留远程目标冻结、canary、Evidence、unknown 和一次性授权；
- Effect runtime、AI SDK Provider 封装、插件市场和多 Agent 机制。

### 4.1 实施项与 OpenCode 依据矩阵

本阶段每项核心修改都必须能追溯到 OpenCode 的行为合同，或明确记录为对 OpenCode 局限的 FleetOps 安全增强。代码提交不得只引用本文结论而不核对固定提交中的对应源码。

| FleetOps 实施项 | OpenCode 正向参考 | FleetOps 不照搬/增强点 |
|---|---|---|
| 固定 AgentLoop | `session/prompt.ts::runLoop()` | 不引入 subtask、多 Agent 和产品场景分支 |
| Runtime Tool 上下文与统一校验 | `tool/tool.ts::Context`、`InvalidArgumentsError` | 增加持久 ToolCall、CAS、结构化 ToolFailure |
| Registry 边缘扩展 | `tool/registry.ts::state()/tools()` | 继续使用显式可信 allowlist，不引入远程插件/MCP |
| PreparedAction 与精确审批 | `write.ts`、`edit.ts`、`apply_patch.ts` 中 prepare diff -> `ctx.ask()` -> 同调用执行 | 增加 canonical hash、版本快照、一次性授权和跨进程恢复 |
| InteractionRequest | `permission/index.ts`、`question/index.ts` 的 request ID、Deferred、reply/reject | 由 SQLite 替代仅内存 pending Map；增加重复回复防护和 TTL |
| Session reusable grant | `permission/index.ts::reply()` 的 once/always/reject | 不保存 wildcard approved pattern；从当前 PreparedAction 派生结构化 Session grant，每次仍重新 prepare/hash/Policy 重检 |
| CompletionProposal | `prompt.ts::createStructuredOutputTool()` 和 structured-output 缺失失败 | 不依赖某一 Provider 的原生 response format；完成协议属于 Agent 边界而非领域 Tool |
| 当前目标/完成作用域 | `tool/tool.ts::Context` 与 Question request 以 message ID、call ID 关联一次 continuation | 以 Runtime 生成的根用户消息 ID 贯穿跨 Run 恢复，Gate 不扫描整段 Session 历史误伤新任务 |
| ToolCall 状态和退出收口 | `session/processor.ts` 的 pending/running/completed/error 与 cleanup | 外部副作用启动后崩溃标 unknown；只读/未 dispatch 调用才可 interrupted |
| Context 协议配对 | `session/message-v2.ts::toModelMessagesEffect()` | Store 是治理事实；projector 只生成 Provider 所需的配对投影 |
| Provider retry 分域 | `session/retry.ts::retryable()/policy()` | ToolFailure 不进入 Provider 退避；RuntimeFailure fail closed |
| TaskRecord | `tool/todo.ts` | todo/TaskRecord 不成为批准、授权或 ToolCall 恢复凭证 |
| 变更与验证事实 | `session/processor.ts` 的 snapshot patch、write/edit diagnostics | 增加 action hash、Receipt、VerificationFact、Artifact/Evidence 关联 |
| 多 ToolCall 收口 | `session/processor.ts::cleanup()` 等待所有 Deferred | 不默认并发副作用；并发资格由 ToolDefinition 与批次规则确定 |
| SQLite migration 与恢复 | `processor.ts` 单一 Tool Part 状态、cleanup，Question/Permission request identity | OpenCode 未提供 FleetOps 跨进程迁移；以其唯一身份/收口原则增加 v5 -> v6 backup/migration、CAS、legacy 隔离和 dispatch 后 unknown |

## 5. 目标架构

### 5.1 唯一产品主循环

```mermaid
flowchart TD
    A["用户输入或恢复事件"] --> B["Context Projector 生成有界可信上下文"]
    B --> C["LLM 选择回答、追问或 ToolCall"]
    C -->|"最终文本"| D["Completion Gate"]
    D -->|"程序性条件满足"| Z["持久化并输出"]
    D -->|"存在未决事实"| O["结构化 completion_blocked 观察"]
    C -->|"ToolCall"| E["ToolRuntime 解析与 Schema 校验"]
    E --> F["Prepare: 归一化、目标解析、风险与预览"]
    F --> G["冻结 PreparedAction"]
    G --> H{"Policy / Session 授权"}
    H -->|"允许"| I["执行同一 PreparedAction"]
    H -->|"需要批准"| J["持久化 InteractionRequest 并暂停"]
    H -->|"拒绝"| K["结构化失败观察"]
    J -->|"批准"| I
    J -->|"拒绝/纠正"| K
    I --> L["ToolResult + Receipt + Verification Facts"]
    K --> M["写入 Message / ToolCall / Audit"]
    L --> M
    O --> M
    M --> B
```

短问答只经过 Context -> LLM -> Completion Gate。只读 Tool 无需生成 PreparedAction 审批预览，但仍使用同一 ToolCall 状态和结果合同。副作用 Tool 必须 prepare 后再治理。

### 5.2 主循环只允许通用控制信号

现有 `ToolDirective` 把产品交互细节暴露给每个 Tool，并迫使 Workflow 为 `REQUEST_TASK_PLAN`、`RESUME_TASK_PLAN`、`AWAIT_PLAN_APPROVAL` 增加 Edge。目标合同只保留 Runtime 产生的三类控制结果：

| 控制结果 | 含义 | 产生者 |
|---|---|---|
| `CONTINUE` | 已产生可投影观察，继续模型循环 | Agent Loop / Runtime |
| `SUSPEND` | 等待持久化 InteractionRequest 或外部动作，结束当前 Run | Runtime / Session |
| `STOP` | 最终回答已通过门禁，或出现不可恢复终态 | Agent Loop / Runtime |

Tool Handler 只返回领域执行结果，不决定下一节点。请求用户输入或扩围的能力在 prepare 阶段返回无 Runtime 元数据的 `InteractionIntent`；Runtime 将其冻结为 `InteractionRequest`。审批只能由 Runtime 根据 PreparedAction + GovernanceDecision 创建 `InteractionRequest(kind="approval")`。三者走同一暂停/恢复机制。

### 5.3 ToolCall 权威状态机

```text
proposed
  -> preparing
  -> awaiting_interaction -> running | succeeded | denied | cancelled | interrupted
  -> running
  -> succeeded | partial | failed | denied | cancelled | interrupted | unknown
```

约束：

- 每个 `source_call_id` 在 Session 内映射一条权威 ToolCall 记录；
- ToolCall 持久化 Runtime 生成的 `root_user_message_id`，其 PreparedAction、Interaction、VerificationFact 和 Completion Gate 必须沿用同一值；
- `awaiting_interaction` 不是失败，具体等待类型只由 InteractionRequest.kind 表达；
- `unknown` 只允许经调查或用户明确决策后继续，不自动重放；
- 只有终态可以生成最终 Tool Result；中间状态通过 Runtime Event 和 InteractionRequest 展示；
- Provider 需要 Tool Call/Result 成对时，由 message projector 生成协议完整投影，不复制第二份领域状态。

所有状态变更使用 `expected_record_revision` CAS，并在同一事务中更新关联引用。状态 owner 与合法迁移固定如下：

| 当前状态 | 合法下一状态 | owner | 必须同事务写入 |
|---|---|---|---|
| `proposed` | `preparing`、`failed`、`cancelled` | ToolRuntime | schema/tool snapshot 或结构化失败 |
| `preparing` | `awaiting_interaction`、`running`、`failed`、`denied`、`cancelled`、`interrupted` | ToolRuntime/Recovery | PreparedAction/Interaction 引用，或终态结果 |
| `awaiting_interaction` | `running`、`succeeded`、`denied`、`cancelled`、`interrupted` | Session/ToolRuntime | Interaction 决定；approval 还需 authorization/action hash |
| `running` | `succeeded`、`partial`、`failed`、`cancelled`、`interrupted`、`unknown` | Executor finalizer/Recovery | Receipt、结果、验证事实引用和 dispatch token |
| 任一终态 | 无 | 无 | 重复 finalize 返回已存在的权威结果，不再执行 |

ToolCall 必须用 `dispatch_phase = not_claimed | claimed | adapter_started | receipt_committed` 代替信息不足的 `dispatch_started: bool`。`preparing` 崩溃或 `claimed` 后尚未进入 `adapter_started` 时，Runtime 能证明外部调用未开始；只有持久化 `adapter_started` 后缺少确定性 Receipt，才默认收口为 `unknown`。这吸收 `session/processor.ts` 统一 cleanup 的思想，但保留 FleetOps 比 OpenCode 更强的外部效果不确定性语义。`adapter_started` 在实际调用前持久化，因此它可能保守地产生 unknown，但绝不会把可能已发生的效果误判为未开始。

### 5.4 `PreparedAction` 是唯一执行与批准对象

目标对象应演进现有 `ActionPlan`，不得新建并行第三套计划：

```python
class ReplaySemantics(StrEnum):
    REPLAY_SAFE = "replay_safe"
    IDEMPOTENT_BY_KEY = "idempotent_by_key"
    NON_REPLAYABLE = "non_replayable"


class PreparedAction(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    action_id: str                  # Runtime 分配
    action_version: str             # canonical payload 版本
    created_at: datetime
    expires_at: datetime
    actor_id: str
    session_id: str
    session_scope_revision: int
    config_revision: int
    environment_id: str
    root_user_message_id: str      # 当前目标及跨 Run continuation 的 Runtime 身份
    source_run_id: str
    source_call_id: str
    requested_by: Literal["model", "user", "runtime"]
    tool_name: str
    tool_version: str
    tool_schema_hash: str
    parser_id: str | None
    parser_version: str | None
    executor_version: str
    adapter_version: str | None
    normalized_arguments: Mapping[str, JSONValue]
    resolved_targets: tuple[str, ...]
    workspace_root: str | None
    identity_refs: tuple[str, ...]   # 只保存引用，不保存凭据材料
    inventory_snapshot_id: str | None
    execution_snapshot: Mapping[str, JSONValue]
    effect: EffectDescriptor
    preview: ActionPreview          # diff / argv / transfer / request summary
    verification_contract: VerificationContract
    replay_semantics: ReplaySemantics
    idempotency_key: str | None
    policy_snapshot: PolicySnapshot
    action_hash: str
```

`policy_snapshot` 是 Policy 的确定性输入快照，包括 policy/config version、capability clauses、scope、effect 和规则集引用，不包含尚未产生的 allow/ask/deny 结论。Policy 直接消费冻结后的 PreparedAction，并输出独立但绑定 action hash 的决定：

```python
class GovernanceDecision(BaseModel):
    decision_id: str
    prepared_action_id: str
    prepared_action_hash: str
    disposition: Literal["allow", "ask", "deny"]
    reason_code: str
    matched_rule_ids: tuple[str, ...]
    authorization_source: Literal["policy", "once", "session_grant", "full_auto"]
    evaluated_at: datetime
```

GovernanceDecision 不改变 PreparedAction，也不能替代它成为执行对象。ask 创建绑定 action/decision 的 approval Interaction；allow 进入 dispatch；deny 形成 ToolFailure。dispatch 前使用同一 PreparedAction 重新评价当前 Policy/Session/grant，任何 snapshot version 变化先使 action 失效并重新 prepare。现有 ActionPlan 中的 `policy_rule_ids/policy_disposition` 迁入 GovernanceDecision，其他执行材料保留在 PreparedAction。

依赖所有权必须遵守现有 Import Linter：PreparedAction 由 `fleetops.application.services.prepared_action_service` 拥有；`application.ports.policy` 定义不导入具体类的 `GovernedAction` structural Protocol 和 GovernanceDecision，Policy 收到的实际对象仍是同一 PreparedAction。Interaction intent/request 与 persistence port 由 application 的 interaction service 拥有，Verification contract/fact 由 application 的独立 verification service/port 拥有；`fleetops.tools.core` 可以依赖 application 合同，application 不得反向导入 Tool、Agent、generic agent runtime 或 infrastructure。Application-owned JSON schema 使用 Pydantic `JsonValue` 或 application 内部 alias，不从 `agent_runtime.events.JSONValue` 反向导入。CompletionProposal/Gate 属于 FleetOps Agent 产品层；Tool core 只拥有 ToolDefinition、ToolResult/Failure、Receipt 和执行协议。

现有 `ActionPlan` 已拥有 actor、Session、environment、TTL、parser、Policy、executor 和 inventory 字段；迁移时只能补齐并重命名，不能按上面的简化示例丢字段。跨进程恢复要求的是同一 canonical payload 与 `action_hash`，不是同一 Python 对象实例。

`action_hash` 使用版本化 canonical JSON 计算，至少满足 UTF-8、稳定 key 顺序、稳定数字/时间编码、禁止 NaN/Infinity，并排除 `action_hash` 自身。`Mapping`/嵌套集合在构造时深度冻结或由 frozen Pydantic model 承载，禁止冻结后通过嵌套可变对象改变执行材料。

不进入模型输入的字段包括 `action_id`、hash、schema hash、Policy revision、Session revision、授权 ID 和 CAS version。模型只提供 Tool Schema 声明的语义参数。

任何以下变化都必须重新 prepare，并使旧批准失效：

- Tool Schema 或 Tool 版本变化；
- normalized arguments、target、workspace、身份或执行环境变化；
- effect、diff、argv、远程路径或 canary 批次变化；
- Policy snapshot 或必要配置 revision 变化。

身份引用、scope/config revision、Inventory、parser/executor/adapter 版本和 TTL 在 dispatch 前再次校验。凭据值只在 Adapter 边界根据 `identity_refs` 解析，既不进入 action hash，也不进入模型、SQLite、Audit 或 Artifact。

### 5.5 TaskPlan 退出安全链，TaskRecord 保留语义用途

原 TaskPlan 中合理的语义用途迁入 TaskRecord，用于帮助模型和用户理解复杂任务：目标、开放步骤、状态、验证意图和 blocker。TaskRecord 不是安全对象。

目标语义 Schema 只包含模型真正拥有的内容：

```json
{
  "goal": "完成用户请求",
  "steps": [
    {
      "local_ref": "inspect-current-state",
      "title": "调查当前状态",
      "status": "in_progress",
      "verification_intent": "获得修改所需的当前事实"
    }
  ]
}
```

Runtime 自行生成 `task_record_id`、revision、时间和 Message 绑定。TaskRecord 不包含 `requires_effect_approval`，不批准未来未知参数，不解锁 ToolCall，也不参与 SessionAuthorizationDecision。

本阶段作出明确决策：删除 `fleetops_present_plan`，新增普通语义 Tool `update_task_record`。它吸收 OpenCode `tool/todo.ts` 由模型维护 todo、但 todo 不成为写权限的合同。模型输入只包含上面的 goal/steps；Runtime 负责 ID/revision/CAS。该 Tool：

- 默认对支持 Tool Calling 的模型可见，但 Prompt 仅建议长任务按需使用；简单任务不得强制调用；
- effect 标记为受信 Session metadata，不触发 PreparedAction 或人工审批；
- 只更新 TaskRecord，不暂停 Run、不恢复其他 ToolCall、不改变 Session phase/scope/mode；
- 失败作为普通结构化 ToolFailure 回到模型，ReasonNode 不识别其名称或错误码；
- 历史 TaskPlan 只读保留，不转换为活跃 TaskRecord，也不能被新 Runtime 查询为授权事实。

### 5.6 Tool 扩展合同

一个新 Tool 最少提供：

```python
class Tool(Protocol):
    definition: ToolDefinition

    async def prepare(
        self, semantic_input: BaseModel, context: ToolContext
    ) -> PreparedOperation | InteractionIntent: ...

    async def execute(
        self, operation: PreparedOperation, context: ExecutionContext
    ) -> ToolExecutionResult: ...

    async def reconcile(
        self, operation: PreparedOperation, context: ReconcileContext
    ) -> ReconcileResult: ...
```

只读、无须额外归一化的 Tool 可以使用默认 prepare。副作用 Tool 必须输出 effect、精确 preview、目标、replay semantics 和 verification contract。`InteractionIntent` 只包含模型拥有的问题/选项/响应 Schema，不包含 ID、revision 或批准状态。

OpenCode `tool/question.ts` 在 Tool execute 内以 message/call identity 调用 Question service，reply 后返回 Tool output。FleetOps 为适配 turn boundary 作如下持久化增强：语义交互 Tool 在 prepare 后返回 InteractionIntent，Runtime 创建 InteractionRequest 并把 ToolCall 置为 `awaiting_interaction`；用户回复后 Runtime 校验响应并直接形成该 ToolCall 的 ToolResult Observation，不重新进入 Handler。approval/scope expansion 同样在 dispatch 前完成，因此任何 Handler 副作用都不会跨 Interaction 被重放。

Tool 不得：

- 读取 UI 状态或决定 Workflow route；
- 自行生成 Session/plan/approval revision；
- 在批准后重新解析另一份模型输入；
- 直接持久化第二份 ToolCall 或 Evidence 事实；
- 捕获所有异常并返回同一个内部错误；
- 通过 Prompt 文案替代 Schema、Policy 或 precondition。

### 5.7 InteractionRequest 统一交互合同

OpenCode `permission/index.ts` 与 `question/index.ts` 都以 Runtime 生成的 request ID 关联 pending continuation，reply/reject 后删除 pending 项；`tool/question.ts` 还把 request 关联到 message/call。FleetOps 采用相同可寻址生命周期，但把内存 Map/Deferred 替换为 SQLite 权威记录：

```python
class InteractionIntent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["user_input", "scope_expansion"]
    prompt: str
    choices: tuple[Mapping[str, JSONValue], ...] = ()
    response_schema: Mapping[str, JSONValue]
    model_projection_fields: tuple[str, ...]


class InteractionKind(StrEnum):
    USER_INPUT = "user_input"
    APPROVAL = "approval"
    SCOPE_EXPANSION = "scope_expansion"


class InteractionStatus(StrEnum):
    PENDING = "pending"
    ANSWERED = "answered"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class InteractionRequest(BaseModel):
    interaction_id: str
    interaction_version: str
    kind: InteractionKind
    status: InteractionStatus
    session_id: str
    root_user_message_id: str
    source_run_id: str
    source_call_id: str | None
    prepared_action_id: str | None
    prepared_action_hash: str | None
    requested_actor_id: str
    response_schema: Mapping[str, JSONValue]
    safe_payload: Mapping[str, JSONValue]
    created_at: datetime
    expires_at: datetime | None
    decided_at: datetime | None
    decided_by: str | None
    response: Mapping[str, JSONValue] | None
    record_revision: int
```

约束：

- Tool 只能返回 `user_input/scope_expansion` Intent；`approval` Intent 只能由 Runtime 根据 PreparedAction + Policy 创建；
- Runtime 完成语义交互 Tool 时，只把 response schema 允许且 `model_projection_fields` 指定的安全字段放入 ToolResult；
- `approval` 必须绑定 `prepared_action_id + prepared_action_hash`，批准只产生该对象的一次性 authorization；
- `user_input` 可以绑定 ToolCall，也可以绑定当前 Agent 决策，但答案必须先持久化为用户事实，再恢复模型循环；
- `scope_expansion` 只改变 Session scope/config revision，不直接批准旧 PreparedAction；扩围后旧动作必须重新 prepare；
- 同一 interaction 仅允许一次 `pending -> terminal` CAS；重复回复返回已有决定，不重复执行；
- actor、Session revision、TTL、response schema 任一不匹配都 fail closed；
- Session 同时最多存在一个会阻塞产品输入的 pending Interaction；并发只读后台结果不得越过它触发副作用；
- 取消、关闭、清理和进程恢复统一 finalization，不允许 Console 布尔字段成为等待事实。

### 5.8 多 ToolCall 与批次语义

OpenCode Processor 可以同时追踪多个 ToolCall，并在 cleanup 中等待所有 Deferred；这说明“一个响应多个调用”应由统一生命周期收口，但不代表副作用可以无条件并发。FleetOps 固定规则如下：

1. 一个模型响应中的全部 ToolCall 先完成 resolve、visibility 和 Schema preflight；任一调用存在协议级错误时，不启动该批次中的任何副作用。
2. 多个只读且 `concurrency_safe=true` 的调用可以按配置上限并行，每个调用独立持久化状态和结果。
3. `may_suspend=true`、副作用调用或需要 PreparedAction 的调用必须独占模型响应；混合批次返回结构化 `effectful_call_must_be_exclusive`，由模型重新决定，不执行任何调用。
4. 多目标原子文件 patch 或多主机 canary 必须由单个领域 Tool 在一个 PreparedAction 内表达；不能依赖多个 Provider ToolCall 的返回顺序实现事务。
5. 并行只读调用的结果按原始 call order 投影给模型；完成顺序只进入 timing/event，不改变语义顺序。
6. 任一调用暂停时，当前 Run 结束为 `SUSPEND`；不得继续执行同一响应中尚未开始的调用。

### 5.9 三种授权模式与 reusable grant

OpenCode `permission/index.ts` 支持 `once/always/reject`，其中 always 把 pattern 加入进程内 approved rules。FleetOps 只吸收“用户决定可产生后续授权事实”的思想，不采用 wildcard 和进程内信任。三种模式必须保持独立：

| 模式 | 授权事实 | 对 PreparedAction 的要求 |
|---|---|---|
| 精确一次 | Interaction approval + single-use authorization | 绑定完整 action hash，消费一次 |
| Session reusable grant | 持久化结构化 grant | 每次仍生成新的 PreparedAction；grant 只决定 allow/ask，不替代 action hash、Policy 重检和 Audit |
| Full-auto | Session mode + 冻结 workspace/machine/config scope | 范围内可 allow；范围变化使旧 PreparedAction 失效，范围外创建 scope-expansion Interaction |

Reusable grant 至少绑定 actor、Session、Tool/operation family、workspace/file scope、machine set、identity refs、effect class、Policy/tool schema/config/scope revision、TTL 和 revoke 状态。它不能保存命令字符串 wildcard，不能跨 Session，也不能让未知 effect 自动通过。现有 `reusable_grants` 表和 `tool_calls.grant_id` 必须纳入迁移与测试。

本阶段作出明确决策：实现结构化 Session grant，不保留“以后再决定”的分支。对 Policy 标记为 grantable 的 PreparedAction，approval Interaction 提供 `approve_once / approve_for_session / reject`；不 grantable 的动作只提供 once/reject。`approve_for_session` 先批准当前 PreparedAction，再由 Runtime 从已披露 action 生成受限 grant，后续每个动作仍重新 prepare、hash、Policy 重检和审计。迁移前旧 grant 因缺少新 schema/scope 绑定统一 revoke，不自动升级为可用授权。

## 6. 失败、修复与收敛合同

### 6.1 三类错误域必须分开

1. **ProviderFailure：** 429、5xx、过载、连接中断等模型服务问题，由 LLM adapter 的 ProviderRetryPolicy 处理。
2. **ToolFailure：** Schema、前置条件、冲突、执行和领域结果问题，作为观察回到模型或终止。
3. **RuntimeFailure：** 持久化不变量、未知异常、审计失败等框架问题，fail closed，并保留 correlation ID。

Provider retry 不创建新 assistant Message 或 ToolCall。Tool input repair 必须创建新的模型语义决定。RuntimeFailure 不伪装成模型参数错误。

### 6.2 ToolFailure 目标字段

现有 `ToolErrorInfo.retryable: bool` 信息不足，应替换为明确修复合同：

```json
{
  "code": "content_version_conflict",
  "category": "precondition",
  "safe_message": "The resource changed after it was observed.",
  "failed_precondition": "expected_version_matches_current",
  "repair_owner": "model",
  "retry_policy": "after_fact_change",
  "required_change": "Refresh the resource and derive a new action.",
  "fact_ref": "workspace:file:test01.md",
  "observed_version": "sha256:...",
  "correlation_id": null
}
```

允许值：

| `repair_owner` | 使用场景 | Runtime 行为 |
|---|---|---|
| `runtime` | CAS、权威元数据刷新、有限瞬态存储竞争 | 在同一操作内有界修复；耗尽后升级为 RuntimeFailure |
| `model` | 参数、匹配、策略选择或需要重新调查 | 把失败和必要变化投影给模型 |
| `user` | 缺少只有用户能提供的信息或授权 | 创建 InteractionRequest 并暂停 |
| `none` | Policy deny、不可恢复执行错误、unknown 未调查 | 明确终止或要求独立调查，不盲重试 |

| `retry_policy` | 再次尝试前提 |
|---|---|
| `after_input_change` | 语义参数必须改变 |
| `after_fact_change` | 指定事实版本必须改变或刷新 |
| `after_user_action` | 必须有对应用户交互结果 |
| `runtime_bounded` | 仅 Runtime 可在内部有界重试 |
| `never` | 不允许自动重试 |

### 6.3 错误 owner 规则

- Pydantic/Schema 错误：`model + after_input_change`，返回精确字段 path 和约束。
- 文件 hash、远程版本、CAS 冲突：若只需刷新 Runtime 自有版本则 `runtime`；若动作语义需基于新内容重算则 `model + after_fact_change`。
- 目标不存在、匹配不唯一：`model`，由 Tool 给出事实与可行能力类别，不由 ReasonNode 识别 Tool 名。
- 用户拒绝：`none + never`；有纠正意见时作为新用户事实进入下一 Run。
- Policy deny：`none + never`，禁止换同义 Tool 探测绕过。
- Provider 429/5xx：不生成 ToolFailure，由 adapter 退避。
- 未分类异常：RuntimeFailure，用户看到 correlation ID，模型不得得到伪造的可修复提示。

### 6.4 收敛按前提变化判断

删除“只要 JSON digest 变化就是新尝试”和全局固定 `READ_ONLY_INVESTIGATION_LIMIT = 5` 的逻辑。新的失败指纹至少由以下字段构成：

```text
(tool_name, error_code, failed_precondition, fact_ref, observed_version)
```

判断规则：

- 同一指纹且 required change 未发生，不再次执行；
- 参数改变但失败前提和事实版本未改变，不算进展；
- 新观察改变 fact version，或模型选择不同能力/策略，才算新尝试；
- 总 token、wall time、模型轮次和 Tool 调用仍受通用预算限制；
- 不设置对所有任务都相同的“最多调查 N 次”语义阈值。

### 6.5 副作用 dispatch、幂等性与崩溃恢复

OpenCode `session/processor.ts::cleanup()` 会等待未完成 ToolCall 并统一写入 interrupted，`session/message-v2.ts` 再补齐 Provider 所需的 Tool Result。这提供了“任何退出都必须收口”的依据，但 OpenCode 的本地 Coding 风险模型不能区分远端写是否已经发生。FleetOps 必须采用更保守的恢复矩阵。下表列出全部生命周期窗口，测试和评审按窗口名称引用，不使用容易失真的固定数量简称：

| 崩溃/取消窗口 | 权威收口 | 是否可自动重试 | 恢复动作 |
|---|---|---|---|
| `proposed` 后、prepare 前 | `interrupted` | 是，由模型重新决定 | 不存在 PreparedAction |
| prepare 中、PreparedAction 未持久化 | `interrupted` | 是 | 重新 prepare |
| PreparedAction 已持久化、未批准 | `awaiting_interaction` | 否，等待交互 | 恢复同一 Interaction 与 action hash |
| 已批准、authorization 未消费 | `awaiting_interaction` | 否 | 恢复已有决定并执行前重检 |
| authorization 已消费、dispatch phase=`claimed`、Adapter 未启动 | `running`/可恢复 claim | 不是语义重试 | 校验同一 claim/action 后继续审计和 dispatch；不得新建 ToolCall |
| dispatch phase=`adapter_started`、尚未得到确定性 Receipt | `unknown` | 否 | 调用 Tool 的 `reconcile()` 或要求只读调查/用户决定 |
| 外部效果已确认、结果/Receipt 未持久化 | `unknown` | 否 | 以 idempotency key/远端事实 reconcile，禁止盲重放 |
| Receipt 与 ToolResult 已持久化、消息投影未完成 | 保持既有终态 | 不执行 | 重建 Message/Event 投影 |

执行顺序固定为：

1. 从 Store 读取同一 PreparedAction，校验 hash、TTL、scope/config/Policy/Inventory/tool/parser/executor/adapter 版本；
2. 校验 Interaction 决定与一次性 authorization；
3. 强制写入 `AUTHORIZED` Audit；
4. 在一个 SQLite CAS 事务中消费 authorization，并将 ToolCall 标记 `running + dispatch_phase=claimed + dispatch_token`；
5. 强制写入 `EXECUTION_STARTED` Audit；若失败则不调用 Adapter，以 `effect_state=not_started` 的 RuntimeFailure 收口，不得标记 unknown；
6. CAS 把同一 claim 标记为 `dispatch_phase=adapter_started`，随后 Adapter 仅消费 PreparedAction 中的确定性 operation 和运行时解析的 credential；CAS 之后缺少确定性 Receipt 一律 unknown；
7. 在同一 finalization transaction 持久化 Receipt、ToolResult、VerificationFact、Artifact/Evidence、`dispatch_phase=receipt_committed` 和终态；
8. 生成 Message/Event/Audit 投影并进入下一轮。

外部系统上的严格 exactly-once 不作为承诺。`REPLAY_SAFE` 允许 Runtime 在未 dispatch 或有确定性幂等证明时有界重试；`IDEMPOTENT_BY_KEY` 要求 Adapter 传递并查询稳定 key；`NON_REPLAYABLE` 在 dispatch 后任何不确定性都进入 unknown。每个副作用 Tool 必须实现 `reconcile(prepared_action, context)`，或显式声明只能由独立只读 Tool/用户调查 unknown。

### 6.6 RuntimeFailure 与 correlation 合同

OpenCode `session/processor.ts::halt()` 把异常记录到 Session error，并在 cleanup 后结束；FleetOps 保留这一 fail-closed 思想，但不能把内部异常伪装成 Tool 参数错误。`RuntimeFailure` 至少包含：

```json
{
  "code": "runtime_persistence_invariant_failed",
  "safe_message": "The runtime could not commit the authoritative state.",
  "correlation_id": "corr-...",
  "stage": "finalize",
  "source_call_id": "call-...",
  "effect_state": "not_started|known|unknown"
}
```

内部堆栈只进入受限日志；模型只获得 safe_message、correlation ID 和 effect state。若 effect state 为 unknown，RuntimeFailure 不得被普通 Agent 重试预算吞掉。

## 7. Context、恢复与完成

### 7.1 Context 只投影可信且有行动价值的事实

每轮至少保护：

- 当前用户目标和最近用户补充；
- Runtime 生成的 `root_user_message_id`；Interaction/resume 继承该身份，不因新 Run 改变完成作用域；
- 可选 TaskRecord 的开放步骤与 blocker；
- unresolved ToolCall 及其权威状态；
- pending InteractionRequest；
- PreparedAction/approval/authorization 的安全摘要与引用；
- 最近失败的 failed precondition、fact version 和 required change；
- Session workspace、machine scope、mode 和配置 revision；
- Change Ledger、Artifact/Evidence 与验证事实引用。

禁止：

- 通过临时 system prompt 注入未持久化的治理状态；
- 让 LLM 摘要成为审批、调用状态或授权事实；
- compaction 丢弃开放调用的 Tool Call/Result 配对；
- 把内部堆栈、秘密或无限 Tool 输出塞回模型。

### 7.2 Agent State 是投影，不是第二数据库

SQLite Session Store 继续作为 Message、ToolCall、Interaction、PreparedAction、Authorization、Artifact 和 usage 的恢复事实。`FleetOpsAgentState` 只保留当前 Run 需要的不可变投影，不再复制 `awaiting_plan`、`approved_plan` 等会与 Store 竞争的权威状态。

如果一个字段可以从 Store 的权威记录确定性派生，就不应同时由 Node 修改一份内存副本。

### 7.3 VerificationContract 与 VerificationFact

OpenCode write/edit 在执行后返回 diagnostics，`session/processor.ts` 在 step finish 记录 snapshot patch；它证明验证与变更事实应在最终完成前进入 Session，而不是只出现在最终自然语言里。FleetOps 将该行为升级为持久合同：

```python
class VerificationDisposition(StrEnum):
    PASSED = "passed"
    FAILED = "failed"
    UNAVAILABLE = "unavailable"


class VerificationContract(BaseModel):
    contract_id: str
    required: bool
    owner: Literal["tool", "model"]
    method: str
    target_refs: tuple[str, ...]
    success_criteria: Mapping[str, JSONValue]
    unavailable_policy: Literal["disclose", "block"]


class VerificationFact(BaseModel):
    fact_id: str
    contract_id: str
    prepared_action_id: str
    prepared_action_hash: str
    source_call_id: str
    disposition: VerificationDisposition
    observed_at: datetime
    evidence_refs: tuple[str, ...]
    safe_summary: str
```

规则：

- 每个副作用 ToolDefinition 必须声明 verification requirement factory；不能靠 Handler 成功后临时决定“不需要验证”；
- 直接可由 Adapter/Tool 确认的断言由 `owner=tool` 执行；需要理解用户目标的测试选择由 `owner=model` 形成后续只读 ToolCall，但 contract 仍由 Runtime 绑定原 action；
- required contract 没有终态 VerificationFact 时不能成功完成；
- `failed` 必须回到模型修复或以 partial/blocked 完成；
- `unavailable` 只有 contract 允许 disclose 时可完成，并必须在最终回答中引用；否则继续阻断；
- VerificationFact 只引用 Artifact/Evidence，不复制完整大输出；
- partial/canary 动作按 target/step 产生事实，再由确定性聚合器生成整体 disposition。

### 7.4 CompletionProposal 与 Completion Gate

OpenCode `session/prompt.ts::createStructuredOutputTool()` 在最终阶段强制模型提交符合 Schema 的对象，未提交时产生 `StructuredOutputError`。FleetOps 采用该机制解决“普通文本无法让 Runtime 区分成功、部分完成和失败披露”的问题：

```python
class CompletionOutcome(StrEnum):
    SUCCESS = "success"
    PARTIAL = "partial"
    BLOCKED = "blocked"
    INFORMATIONAL = "informational"


class CompletionProposal(BaseModel):
    outcome: CompletionOutcome
    answer: str
    claimed_action_ids: tuple[str, ...] = ()
    evidence_refs: tuple[str, ...] = ()
    unknown_action_ids: tuple[str, ...] = ()
    unavailable_verification_ids: tuple[str, ...] = ()
```

AgentLoop 的语义输出严格为 `ToolCalls | CompletionProposal`。Provider 支持原生 structured output 时使用 response schema；否则 Runtime 注入协议级 `SubmitCompletion` Tool。它是 Agent 边界控制原语，不进入领域 Tool Registry、Policy 或动态 Tool 扫描，也不得在 ReasonNode 中按业务含义分支。

Completion Gate 只评估当前 `root_user_message_id` 及其 Interaction/resume continuation 所产生的调用和验证事实，不扫描整段 Session 历史后阻塞无关新请求。历史 scope 中 unresolved/unknown 事实仍由 Context Projector 展示并由输出层追加安全提示；与旧 unknown 目标发生范围重叠的新副作用必须由 Policy fail closed。`root_user_message_id` 由 Runtime 从已持久化用户 Message 取得，不出现在模型 Schema，也不由 CompletionProposal 填写。

CompletionProposal 必须独占一次模型响应；若同一响应同时包含领域 ToolCall 和完成提交，Adapter 在任何 Handler 启动前返回 `mixed_completion_and_tool_calls` 协议失败。Adapter 负责把动态 control Tool 映射为 `CompletionProposal` union variant，AgentLoop 不比较 `SubmitCompletion` 字符串名称。

Runtime 对 CompletionProposal 执行与领域无关的门禁：

- 不存在 proposed/preparing/awaiting_interaction/running ToolCall；
- `outcome=success` 时不存在 unknown 外部 effect；`partial|blocked` 时每个 terminal unknown 都必须出现在 `unknown_action_ids`，且不得仍有可自动执行的恢复步骤；
- 不存在 pending InteractionRequest；
- 所有 required VerificationContract 已有允许完成的终态 VerificationFact；
- `outcome=informational` 只用于当前目标不声称完成副作用的回答；它可以引用只读证据，但 `claimed_action_ids` 必须为空；
- `outcome=success` 时不得存在 failed/blocking unavailable 验证或 unknown action；
- `outcome=partial|blocked` 必须披露对应失败、unknown 或 unavailable 引用；
- claimed actions、evidence refs 与 PreparedAction、Receipt、Change Ledger、Artifact 的 Store 事实一致；
- 最终回答不得引用不存在、已过期或属于另一 Session 的治理对象。

Runtime 不解析 answer 是否“写得像披露”。对 `unknown_action_ids` 和 `unavailable_verification_ids`，输出层根据 Store 事实追加不可被模型删除的标准披露区块；CompletionProposal 中遗漏任何必须披露的 ID 时 Gate 拒绝。这样既保持模型负责语义叙述，也保证安全事实不会被自然语言省略。

门禁通过后才持久化最终 assistant text；CompletionOutcome 原样持久化，Run 生命周期把 `success|informational` 映射为 completed，把 `partial|blocked` 映射为对应产品终态。门禁不满足时不保存伪最终答案，而是写入结构化 `completion_blocked` Observation 后继续模型循环；若预算耗尽，则由 Runtime 生成确定性的安全终止响应。

语义上“内容是否正确、测试是否足够、用户目标是否满足”仍由模型结合证据选择 CompletionOutcome。Runtime 不解析 answer 文本，也不建立按文件、代码或运维场景分类的完成器。

## 8. 当前设计的替换与删除清单

本章是实施约束，不是可选建议。

| 当前对象/逻辑 | Phase 6 动作 | 原因 |
|---|---|---|
| `nodes.py::_RECOVERABLE_REPLAN_ERRORS` | 删除 | 核心按错误码接管模型下一步 |
| `ReasonNode` 中 replan Prompt 注入和 Tool 列表过滤 | 删除 | 直接压缩模型推理空间，形成 Tool 名路由 |
| `prompts.py` 中 create/edit/受控命令的长场景决策树 | 替换为短通用原则 | Tool Description、Schema 和结构化观察才是能力合同 |
| `PresentPlanInput.revision` | 删除 | Runtime 元数据不属于模型语义输入 |
| `fleetops_present_plan` | 删除并由普通 `update_task_record` 替代 | 吸收 OpenCode todo 合同；语义记录不解锁副作用 |
| `SessionAuthorizationDecision.REPLAN` | 删除 | 授权只应是 allow/ask/deny；重新推理不是授权决定 |
| 全部 `ToolDirective` 与 Handler route payload | 删除 | Handler 只返回领域结果/交互意图；LoopControl 由 Runtime 依据权威状态产生 |
| `AwaitPlanApprovalNode` 和相应 Workflow routes | 删除 | 统一为持久化 InteractionRequest + SUSPEND/RESUME |
| `AwaitApprovalNode`、`AwaitUserInputNode` 产品专用 route | 删除 | 三类交互统一为 InteractionRequest 与通用 SUSPEND |
| TaskPlan 与 suspended ToolCall 的授权绑定 | 删除 | 改由 PreparedAction 直接绑定 ToolCall 和 approval |
| `compare_plan_materials` | 删除 | 高层语义计划不能证明精确执行一致性 |
| `TaskPlan.requires_effect_approval` | 删除 | effect/approval 由 PreparedAction 与 Policy 计算 |
| `ApprovalRequest` 和内存 `awaiting_user_input` 布尔状态 | 替换 | 统一持久化 InteractionRequest，避免 UI/State 成为第二事实 |
| `FleetOpsResponseStatus.NEEDS_PLAN_APPROVAL/NEEDS_APPROVAL/NEEDS_USER_INPUT` | 收敛为 `SUSPENDED + interaction.kind` | 产品等待态不再扩张响应枚举 |
| `SessionPhase.AWAITING_PLAN_APPROVAL/AWAITING_EFFECT_APPROVAL/AWAITING_USER_INPUT` | 收敛为 `AWAITING_INTERACTION` | 具体交互类型由 InteractionRequest 表达 |
| `ToolErrorInfo.retryable` | 迁移为 repair owner/policy/precondition | bool 无法表达正确修复路径 |
| `handler_internal_error` 对已知异常的统一折叠 | 删除 | 已知失败必须保留稳定领域语义 |
| `READ_ONLY_INVESTIGATION_LIMIT` | 删除 | 全局场景阈值会截断复杂推理 |
| 仅依赖 argument digest 的 duplicate/stalled 判断 | 替换 | 进展取决于失败前提及事实版本 |
| `FleetOpsAgentState.awaiting_plan/approved_plan` 权威副本 | 删除 | Store 才是跨 Run 恢复事实 |
| `FleetOpsAgentState.awaiting_approval/awaiting_user_input` 权威副本 | 删除 | 当前 Run 只保留 Store projection/reference |
| `ToolCallRecord.dispatch_started: bool` | 迁移为 `dispatch_phase` | 区分 claim、Adapter 可能已启动和 Receipt 已提交，避免误判 unknown |
| `ActionPlan` 与新 PreparedAction 并存 | 禁止 | 演进/重命名现有对象，不创建第三套执行计划 |
| ReasonNode 在 Completion Gate 前持久化普通最终文本 | 删除 | 借鉴 OpenCode structured output；最终提交必须先通过程序门禁 |
| `compaction_protected_tools=("fleetops_present_plan",)` | 删除 | 按 unresolved call/interaction 引用保护，不按 Tool 名保护 |
| FleetOpsAgent 通过 `WorkflowRunner` 承载产品 route 图 | 删除 | 产品改用固定 AgentLoop；WorkflowRunner 仅作为独立通用库与单元测试保留 |
| TaskPlan/ActionPlan/UserInput 三套 Console decision state | 迁移为 Interaction decision view | UI 从同一 Interaction projection 渲染，不维护第二状态机 |

历史 TaskPlan 数据可以迁移为只读审计记录，但迁移完成后不能继续参与新调用的授权判断。兼容读取和新运行双轨必须有明确删除批次，不能永久保留。

### 8.1 SQLite v5 到 Phase 6 v6 schema 的迁移合同

OpenCode 的 Session Processor 通过唯一 Tool Part 状态和 cleanup 避免悬空调用；Question/Permission 通过 request ID 防止回复错对象。FleetOps 的数据库迁移必须保持同样的唯一身份和收口原则，并增加跨进程安全。

目标 active schema 至少包含：

- `tool_calls`：权威状态、record revision、root user message、PreparedAction/Interaction/dispatch/Receipt/Verification 引用；
- `prepared_actions`：唯一 canonical action payload/hash/status；
- `governance_decisions`：绑定 action hash 的 allow/ask/deny、规则和授权来源；
- `interactions`：统一 pending/terminal 用户交互；
- `authorizations`：action hash 绑定、一次性消费和状态；
- `verification_facts`：contract/action/result/evidence 关联；
- `task_records`：可选语义任务记录；
- `legacy_task_plans`、`legacy_action_plans`：只读历史，不被 active repository 查询；
- 现有 `reusable_grants`：按第 5.9 节迁移或显式只读禁用。

当前 `fleetops/infrastructure/session/sqlite.py::SCHEMA_VERSION` 已是 5，因此 Phase 6 目标版本固定为 6，迁移入口必须是 `_migration_6`；“v5 fixture”始终表示迁移输入，不是新 schema 名称。迁移按一个可发布批次内的 expand -> migrate -> cut over -> remove active owners 完成，不允许发布双 Runtime：

1. 使用 SQLite backup API 在应用数据目录创建带 schema version 和时间的迁移备份；禁止复制未 checkpoint 的 WAL 文件冒充备份。
2. 在单个 migration transaction 中创建新表/索引和 ToolCall 新引用列，迁移历史 JSON，并校验行数、主键、Session/call/action 关联和 hash 格式。
3. 已完成/失败/拒绝的旧 ActionPlan 迁为 `legacy_read_only` 历史；不得补造新字段后重新执行。
4. 旧 pending/proposed TaskPlan 标记 superseded；其未 dispatch ToolCall 收口为 interrupted，错误码为 `migration_task_plan_retired`，Session 回到可继续讨论状态。
5. 旧 pending/approved 但未 dispatch ActionPlan/authorization 一律失效并撤销授权；用户必须基于当前事实生成新的 PreparedAction。
6. 旧 running 且 `dispatch_started=true` 的副作用 ToolCall 收口为 unknown；迁移不得自动重放。
7. active repositories 只读写新表；旧表重命名为 `legacy_*`，删除 TaskPlan 授权 join、旧列使用方和旧 Console 恢复分支。
8. export、cleanup、storage statistics 和 Session details 同时覆盖 active 与 legacy 记录，但明确标注 record kind。

迁移是 forward-only。migration transaction 失败自动回滚；成功后若需要退回旧版本，只能停止新版本、恢复迁移前 backup，再启动旧二进制，不能让旧二进制直接打开新 schema。每个 schema migration 必须具备空库、真实 v5 fixture、重复 initialize 幂等、损坏数据 fail-closed、pending/approved/running 恢复和 rollback-backup 测试。

## 9. 分批实施指南

### Batch 0：冻结架构测试与迁移边界

OpenCode 依据：`prompt.ts::runLoop()`、`tool/registry.ts`、`tool/tool.ts::InvalidArgumentsError`、`permission/question` request lifecycle、`processor.ts` cleanup 和 `prompt.ts::createStructuredOutputTool()`。

交付物：

1. 把真实 revision 冲突 transcript 转为确定性 fixture，断言旧链路出现 Tool 列表缩减、重复 revision、内部错误折叠和 stalled 终态。
2. 新增架构红灯：动态注册 `set_marker`、可暂停 `wait_for_value`、带 required verification 的 `verified_write`，核心 Loop/Prompt 零修改。
3. 冻结本指南中的 PreparedAction、InteractionRequest、ToolFailure、RuntimeFailure、VerificationFact、CompletionProposal Pydantic/SQL 字段映射。
4. 建立当前调用删除图：TaskPlan -> authorizer -> ToolRuntime -> Workflow -> Session -> Console -> SQLite/compaction。
5. 建立第 6.5 节全部生命周期窗口的 fault-injection 测试骨架和 v5 SQLite 输入 fixture。
6. 冻结 migration backup/restore 演练、历史数据策略和每批回滚点。
7. 冻结不少于 40 个真实模型样本、评分脚本、Provider 故障排除规则、重复运行次数和成本上限。
8. 新增代码扫描门禁：产品 Loop/Reason 中禁止内建 Tool 名、业务错误码和计划专用 route；通用 Runtime 禁止导入 FleetOps 具体 Tool。

验证：只新增测试/fixture/设计映射；旧行为红灯必须以 `xfail(strict=True)` 或独立 failing evidence 保存，不能让主分支测试永久失败。动态 Tool 架构测试在目标接口 stub 下可编译。

出口：每个目标合同有字段 owner、状态 owner、Store owner、OpenCode 来源、红灯测试、迁移策略和删除清单。缺任一项不得进入 Batch 1。

### Batch 1：建立 PreparedAction 单一事实

OpenCode 依据：write/edit/apply_patch 在批准前计算完整 diff、`ctx.ask()` 后继续同一 execute scope；Tool Context 携带 session/message/call/abort。

实施：

1. 原位把 `ActionPlan`/service/repository/event 命名和 payload 演进为第 5.4 节 PreparedAction，不新建平行领域对象。
2. 实现版本化 canonical hash、深冻结、TTL、tool/parser/executor/adapter/config/scope/identity/inventory/replay/verification 字段。
3. Policy、Approval、Audit、Executor、Receipt 全部只接受 PreparedAction 或其 ID/hash；删除批准后从模型 JSON 重建 intent 的路径。
4. ToolCall 状态迁移改为第 5.3 节 CAS；实现 dispatch token、Receipt 引用和第 6.5 节 recovery matrix。
5. 建立 `prepared_actions`、`governance_decisions`、`interactions`、`verification_facts` active schema 和原子 repository；approval 先以 Interaction 持久事实提供给现有产品等待页。
6. `SessionAuthorizationDecision` 收敛为 allow/ask/deny；ask 只创建 Interaction，不返回 replan。
7. 执行 v5 -> v6 migration：旧 active approval 不复用，running effect 按 `dispatch_started` 旧值保守迁为 unknown，未 dispatch 的记录按恢复矩阵收口；active code 不再写旧 ActionPlan 表。
8. 删除旧 ActionPlan 构造、双 hash、旧 repository owner 和授权后重新 validate 模型输入路径。

验证：同一 action 的 Policy/approval/authorization/audit/executor/receipt hash 全相等；schema/tool/policy/scope/TTL 任一变化使批准失效；第 6.5 节全部生命周期窗口符合恢复矩阵；migration/backup/restore 通过。

回滚点：仅允许恢复 Batch 1 前 SQLite backup 和旧二进制；不得让旧二进制读取新 schema。

出口：任一副作用 ToolCall 只有一份 active PreparedAction，批准后执行持久化的确定性 operation，不重新解析模型输入。

### Batch 2：TaskPlan 退出授权链

OpenCode 依据：`tool/todo.ts` 的 todo 是模型语义记录；permission ask 绑定具体调用而不是依赖 todo；Registry 通过 ToolDefinition 暴露能力。

实施：

1. 删除 `fleetops_present_plan`、PresentPlanInput、模型 revision、`task_plan_revision_required`、REPLAN、compare_plan_materials 和 TaskPlan permission join。
2. 新增普通 `update_task_record`，Runtime 生成 ID/revision；它不暂停、不授权、不绑定其他 ToolCall。
3. 默认模式由 PreparedAction preview 直接创建 approval Interaction；Full-auto 只依据 scope/config/Policy；scope 扩张使用 Interaction 并强制 reprepare。
4. 按第 5.9 节实现 `approve_once / approve_for_session / reject` 和结构化 reusable grant；迁移前旧 grant 统一 revoke，不得静默沿用。
5. 删除 `AWAITING_PLAN_APPROVAL` Session phase、计划专用响应状态、TaskPlan Console decision 命令和恢复路径。
6. 历史 TaskPlan/ActionPlan 移入 legacy 读取；README、Console README、help、export、storage details 同步新术语。

验证：同一 Session 连续执行至少三次简单写和一次多步远端动作，模型 Schema 中无任何 Runtime revision/ID/hash；TaskRecord 有无均不改变授权结果；Full-auto/scope expansion/grant 组合不越权。

出口：TaskPlan 完全退出 active 安全链，仓库搜索不到 `task_plan_revision_required`、REPLAN、计划审批 route 和模型 revision。

### Batch 3：替换主 Agent 控制流

OpenCode 依据：`prompt.ts::runLoop()` 只围绕消息、ToolCall 和 finish 重复；Question/Permission 通过 request continuation 暂停；StructuredOutput Tool 捕获最终对象。

实施：

1. 新建固定 AgentLoop：project context -> call model -> ToolCalls/CompletionProposal -> Runtime -> CONTINUE/SUSPEND/STOP。
2. Reason 只解析 `ToolCalls | CompletionProposal`；删除内建 Tool 名、recovery error set、动态 Prompt 注入和 Tool 过滤。
3. Runtime 根据 Store 中 ToolCall/Interaction/CompletionGate 状态产生三种 LoopControl；Handler 不再返回 Directive。
4. 用户输入、approval、scope expansion 全部使用 Interaction repository 和同一 Session resume API；重复/过期/错 actor 回复 fail closed。
5. Console 使用统一 Interaction decision view；删除三套 pending 内存状态和专用 event/response enum。
6. FleetOpsAgent 不再通过 WorkflowRunner 构建产品 route 图；保留 WorkflowRunner 代码及其通用单元测试，但产品/Bootstrap 不引用它。
7. CompletionProposal 先启用 unresolved ToolCall/Interaction/unknown 的基础门禁；完整 verification 在 Batch 5 接入。

验证：动态可暂停 Tool 与动态副作用 Tool 均无需修改 AgentLoop；取消/拒绝/纠正/扩围/跨进程恢复使用同一 continuation；最终文本只在基础门禁后持久化。

出口：新增任何 Tool 时，AgentLoop、Reason、Prompt、response enum 和 Console route 均零修改。

### Batch 4：结构化失败与收敛

OpenCode 依据：`tool/tool.ts::InvalidArgumentsError` 提供可修复 Schema 反馈；write/edit 返回精确文件错误；`session/retry.ts` 只退避 Provider 瞬态错误；Processor halt/cleanup 收口 Runtime 异常。

实施：

1. 拆分 ProviderFailure、ToolFailure、RuntimeFailure 类型、预算、事件和持久化投影。
2. 全量迁移 `retryable` 为 repair owner/policy/failed precondition/required change/fact ref/version/correlation。
3. 为 Schema、not found、ambiguous、content conflict、Policy deny、approval reject、timeout、cancel、unknown、storage CAS、audit failure 建立合同。
4. 删除已知异常到 `handler_internal_error` 的折叠；未知异常只形成 RuntimeFailure。
5. guard 改用失败指纹和事实版本，删除固定调查次数、参数外观进展和 Tool 名 recovery set。
6. Provider retry 不生成 Message/ToolCall；Tool 输入修复必须经过新的模型决策。

验证：同一失败前提无变化只拦截一次；刷新事实版本后允许新尝试；Policy deny 不允许换同义 Tool 探测；unknown 不进入普通重试。

出口：每个预期失败有稳定 owner 和修复条件，Runtime/Provider/Tool 三域无交叉重试。

### Batch 5：Context 与 Completion Gate

OpenCode 依据：`message-v2.ts` 补齐未完成 Tool Result；Processor step-finish 保存 snapshot patch；StructuredOutput 捕获最终 Schema；compaction 保留已完成消息协议。

实施：

1. Context Projector 从 Store 投影 unresolved call、Interaction、PreparedAction 摘要、最近失败前提、VerificationFact、Receipt、Change Ledger 和 Artifact 引用。
2. compaction/resume 按调用身份和未决状态保护 Tool Call/Result，不再通过 protected Tool name 配置。
3. AgentState 删除计划/等待/批准权威副本，只保留当前 Run immutable projection/reference。
4. 所有副作用 ToolDefinition 接入 VerificationContract factory；Tool/Adapter 生成持久 VerificationFact。
5. 完整实现 CompletionProposal Gate；模型最终文本只能在 Gate 通过后持久化。
6. Tool success 不再等于 task success；failed/unavailable/partial/unknown 按第 7 章处理。

验证：compaction、取消、重启和 Provider 切换保持调用配对；注入 Tool success + verification failed 时 success proposal 被拒绝；partial/blocked proposal 能准确披露；不存在凭空 evidence/action 引用。

出口：完成判断同时满足模型语义声明和 Store 程序事实，Runtime 不解析自然语言答案。

### Batch 6：泛化评测与旧路径清理

OpenCode 依据：Registry/Tool contract 证明能力可从边缘组合；runLoop、message projection、retry 和 cleanup 提供消融维度。

实施：

1. 运行跨任务、措辞、顺序、Session 长度、两个真实模型和动态 Tool 矩阵。
2. 执行消融：去掉结构化失败、PreparedAction preview、受保护上下文或 Completion Gate，证明每项合同的独立价值。
3. 删除所有迁移期 adapter、旧 enum、旧列 active 使用方、过时 Prompt、旧 Console 命令和 stale 文档。
4. 运行 unit/contract/e2e、Import Linter、compileall、真实 Provider smoke 和适用 SSH/SFTP/Docker smoke。
5. 对照第 4.1 节逐项复核 OpenCode 来源与 FleetOps 增强，更新第三方 notice 无须新增代码复制声明。
6. 更新 Blueprint、DESIGN、README、Console README、阶段状态和最终证据。

出口：达到第 12 章全部 Go 条件；仓库搜索不到旧控制流符号；active schema/repository 不读取 legacy 计划作为授权事实。

## 10. 文件级迁移地图

实施前仍需用调用图复核；下表定义责任方向，而不是要求机械照搬文件名。

| 文件/区域 | 批次 | 目标变化 |
|---|---:|---|
| `fleetops/agents/fleetops/agent_loop.py`（新增） | 3 | 固定 AgentLoop；只处理 ToolCalls/CompletionProposal 和三种 LoopControl |
| `fleetops/agents/fleetops/workflow.py` | 3 | 删除 FleetOps 产品 WorkflowDefinition；不保留计划/审批 route |
| `fleetops/agents/fleetops/nodes.py` | 3～5 | 删除 Node 场景路由；通用 context/project/finalize helper 移入明确模块，Reason 不识别 Tool 名/错误码 |
| `fleetops/agents/fleetops/agent.py` | 3～5 | 直接组合 AgentLoop、ToolRuntime、ContextProjector、CompletionGate，不依赖 WorkflowRunner |
| `fleetops/agent_runtime/runtime.py`、`workflow/*` | 3 | 保留通用确定性工作流库和单测；FleetOps Bootstrap 不再构造它作为产品主循环 |
| `fleetops/tools/core/types.py` | 1～5 | ToolDefinition、ToolResult/Failure、Receipt；删除全部 ToolDirective，不成为 PreparedAction/Interaction/Session/Loop owner |
| `fleetops/agent_runtime/loop.py`（新增） | 3 | Provider/产品无关的 `CONTINUE/SUSPEND/STOP` 控制值；不识别 FleetOps Tool/错误码 |
| `fleetops/tools/core/base.py` | 1 | Tool Protocol 明确 `prepare/execute/reconcile`，Handler 不返回产品 route |
| `fleetops/tools/core/preparation.py` | 1 | 从临时 PreparedExecution 演进为 canonical PreparedOperation/Action 输入；禁止第二执行事实 |
| `fleetops/tools/core/runtime.py` | 1～4 | validate/prepare/freeze/govern/interaction/dispatch/finalize 唯一生命线；生成全部协议元数据 |
| `fleetops/tools/core/execution.py` | 1、4 | Executor 只消费 frozen operation；删除 Directive；按 replay/timeout/cancel 生成 Receipt/Failure |
| `fleetops/tools/core/audit.py` | 1 | 所有事件引用 PreparedAction hash、dispatch token、Receipt 和 correlation ID |
| `fleetops/tools/core/registry.py`、`loader.py` | 0～3 | 动态合成 Tool 契约测试；Registry 不携带主循环分支 |
| `fleetops/application/services/action_plan_service.py` -> `prepared_action_service.py` | 1 | 原位重命名演进；完整字段、canonical hash、校验服务；删除旧文件与导出 |
| `fleetops/application/services/interaction_service.py`（新增） | 1～3 | InteractionIntent/Request/status、reply CAS、创建/恢复服务和 persistence port；不依赖 Tool/Agent |
| `fleetops/application/services/verification_service.py`（新增） | 1、5 | VerificationContract/Fact、确定性聚合和 Store port；不依赖 Tool/Agent |
| `fleetops/application/services/approval_service.py` | 1～3 | 持久 Interaction 决定、authorization CAS/consume；只接受 PreparedAction |
| `fleetops/application/ports/policy.py` | 1 | `GovernedAction` structural Protocol、GovernanceDecision 和 evaluator port；不导入 Tool/Agent/具体 service |
| `fleetops/application/services/policy_service.py` | 1～2 | 只判断 PreparedAction effect/scope/grant，不返回 replan 语义（修正原文错误路径） |
| `fleetops/application/services/capability_analysis.py` | 1、5 | 生成 effect/preview/verification/replay facts，不生成 Workflow 决策 |
| `fleetops/application/services/change_ledger.py`、`run_audit.py` | 1、5 | 从 Receipt/VerificationFact/Artifact 派生，不接受自然语言为变更事实 |
| `fleetops/agents/fleetops/permission.py` | 1～2 | 删除 TaskPlan compare；收敛为 scope/mode/grant -> allow/ask/deny，或并入明确 authorization service |
| `fleetops/agents/fleetops/plan.py` | 2 | 演进为纯语义 TaskRecord；Runtime metadata；删除批准、hash 比较和 effect 字段 |
| `fleetops/tools/builtin/fleetops_present_plan.py` | 2 | 删除 |
| `fleetops/tools/builtin/update_task_record.py`（新增） | 2 | 普通 Session metadata Tool；吸收 OpenCode todo 合同，不暂停或授权 |
| 所有 `fleetops/tools/builtin/*.py` | 1、4～5 | 适配 prepare/execute/reconcile、结构化 Failure 和 verification factory；不得返回 Directive |
| `fleetops/agents/fleetops/tool_calls.py` | 1 | 新状态枚举、CAS、dispatch/Receipt/Verification/Interaction 引用 |
| `fleetops/agents/fleetops/completion.py`（新增） | 3、5 | CompletionProposal、CompletionGate、标准安全披露；不解析 answer 文本 |
| `fleetops/agents/fleetops/session_store.py` | 1～3 | PreparedAction、GovernanceDecision、Interaction、authorization、VerificationFact、TaskRecord 原子端口 |
| `fleetops/infrastructure/session/sqlite.py` | 1～2 | v5 -> v6 migration、active/legacy schema、backup/restore、恢复矩阵和 active repository 切换 |
| `fleetops/agents/fleetops/recovery_service.py` | 1、3 | 按 dispatch/replay 状态收口 interrupted/unknown，恢复 pending Interaction |
| `fleetops/agents/fleetops/run_service.py`、`persistent_session_service.py` | 1～3 | 统一 Run claim、Interaction reply/resume、authorization execution 和 generic suspended result |
| `fleetops/agents/fleetops/session_schemas.py`、`schemas.py` | 2～5 | 删除计划专用响应；增加 Interaction projection、CompletionProposal/Gate result |
| `fleetops/agents/fleetops/state.py` | 3、5 | 删除计划/审批/用户等待权威副本，只保留 immutable Run projection |
| `fleetops/agents/fleetops/context.py`、`message_history.py` | 5 | 从 Store 保护 unresolved identity/result pairing，不识别计划 Tool 名 |
| `fleetops/context/compaction.py`、`fleetops/config/context.py` | 5 | 删除 protected Tool name；按 unresolved references 和协议配对保护 |
| `fleetops/agents/fleetops/prompts.py` | 2～5 | 短通用原则；删除 revision、计划恢复和能力场景树；说明 CompletionProposal |
| `fleetops/agents/fleetops/convergence.py` | 4 | failed precondition/fact version guard；删除固定调查次数和参数外观判断 |
| `fleetops/agents/fleetops/run_termination.py` | 4～5 | RuntimeFailure 安全终止与 Completion Gate；不实现领域语义完成器 |
| `fleetops/interfaces/events.py`、`console/view_model.py` | 1～3 | PreparedAction/Interaction/Verification/Completion 通用事件，不复制 Store 状态 |
| `fleetops/console/session.py`、`commands.py`、`renderers.py`、`display.py` | 2～3 | 单一 Interaction decision view；删除计划命令和三套 pending 字段 |
| `fleetops/bootstrap/runtime.py`、`application.py` | 1～3 | 注入新 repositories/AgentLoop；产品不再构造 WorkflowRunner/TaskPlan presenter |
| `README.md`、`fleetops/console/README.md`、顶层设计 | 2、6 | PreparedAction/Interaction/TaskRecord 新术语和用户流程；删除强制 TaskPlan 叙事 |
| `tests/` | 0～6 | 状态机、迁移、崩溃窗口、动态 Tool、结构化完成、真实模型和安全不变量测试 |

任何批次如果只增加新类而不删除被替代对象，均不算完成。

## 11. 泛化测试策略

### 11.1 核心架构测试

以下测试比单个文件案例更重要：

1. 注册测试专用 `set_marker` 副作用 Tool，不修改 `workflow.py`、`nodes.py`、`prompts.py` 即可完成 prepare、审批、执行和回写。
2. 注册测试专用可暂停 Tool，不增加 Directive 或 route 即可跨 Run 恢复。
3. 在代码扫描门禁中禁止主循环出现内建 Tool 名称和业务错误码。
4. Tool Schema 增加一个语义字段时，只修改 Tool 和对应测试，不修改 Runtime。
5. 同一 PreparedAction 的 Policy/Approval/Audit/Executor/Receipt hash 必须完全一致。
6. 模型输出任何内部 ID/revision 字段都会被 Schema 拒绝为 extra，而不是被系统依赖。
7. Structured output 可用和不可用的 Provider 都能提交同一 CompletionProposal；缺失或非法结构不会被当作普通成功文本。
8. 动态 Tool 创建 Interaction 后，重复 reply、错误 actor、过期 reply、跨 Session reply 都不会恢复或重复执行。
9. 一个响应多个只读 Tool 可以有界并行；混合副作用/暂停调用或 CompletionProposal + ToolCalls 在任何 Handler 启动前整体拒绝。
10. 每个副作用 Tool 缺少 verification factory 时 Registry 启动失败，而不是运行时默认为无需验证。
11. RuntimeFailure 只暴露 safe message/correlation/effect state，内部异常不伪装为模型可修复 ToolFailure。
12. WorkflowRunner 保留通用测试，但 FleetOps 产品 import graph 不再依赖它。
13. active repository 不查询 legacy TaskPlan/ActionPlan 作为授权事实。
14. 所有新增生产合同测试都标注对应的 OpenCode 源文件和 FleetOps 增强理由，防止后续失去设计溯源。

### 11.2 行为矩阵

| 任务族 | 扰动 | 必须结果 |
|---|---|---|
| 直接问答 | 不同语言和追问顺序 | 不强制计划或 Tool |
| 创建/覆盖/追加/精确编辑 | 路径、内容、空文件、已有文件 | 使用同一 AgentLoop 和 PreparedAction 生命周期 |
| 删除/重命名/跨目录移动 | 存在、不存在、目标冲突 | 结构化前提失败，不增加核心分支 |
| 多文件 patch | 中间冲突、部分提交风险 | 原子失败或准确 partial，不伪报全部成功 |
| 代码修改 | 不同语言、测试命令、诊断失败 | 模型选择调查与验证；Runtime 只执行通用门禁 |
| 本地 Shell | 短命令、长进程、取消、超时 | 精确 argv/effect 治理和唯一终态 |
| Web/HTTP | 只读、失败、截断、不可信内容 | 观察回写，不获得治理权 |
| SFTP/SSH | 单机、多机、canary、远端变化 | 同一 PreparedAction 合同，保留 FleetOps 特有治理 |
| 并发变化 | 文件 hash、Session CAS、Policy revision | 正确 owner 修复，不让模型猜 Runtime revision |
| 用户交互 | 追问、批准、拒绝、纠正、扩围 | 共用 InteractionRequest，恢复同一事实 |
| 崩溃恢复 | preparing/awaiting/running 各阶段中断 | 安全恢复；unknown 不重放 |
| 完成判定 | success 但验证失败/不可用 | 不误报；失败继续修复，不可用明确披露 |

### 11.3 故障窗口与迁移测试

| 测试点 | 注入位置 | 必须结果 |
|---|---|---|
| prepare 崩溃 | canonical action 持久化前/后 | 前者 interrupted 可重做；后者恢复同一 action 或等待 Interaction |
| approval 并发 | 两个 actor/reply 同一 revision | 只有一个 CAS 成功；另一方读取权威决定 |
| authorization 崩溃 | consume 前/后 | consume 前可恢复；consume 后无 Receipt 则 unknown，不重放 |
| Audit 失败 | AUTHORIZED/EXECUTION_STARTED/COMPLETED | `adapter_started` 前失败不调用 Adapter且 effect_state=not_started；之后失败保守 unknown |
| Adapter 超时/取消 | dispatch 前/后 | dispatch 前 interrupted；dispatch 后按 replay semantics 收口 |
| 结果提交崩溃 | 外部成功后、Receipt/ToolResult/Message 各阶段 | 不重复执行；reconcile 或重建投影 |
| Interaction 重启 | ask 后、reply 后、resume 前 | 恢复同一 request/action hash；重复 reply 幂等 |
| v5 -> v6 migration | proposed/approved/running/terminal v5 fixture | 按第 8.1 节逐类迁移；行数/hash/关联可核验 |
| migration 损坏 | 非法 JSON、重复 identity、缺失 action | transaction 回滚并保留 backup，应用 fail closed |
| rollback 演练 | migration 成功后 | 停新版本、恢复 backup、旧版本可读；禁止直接 downgrade schema |

OpenCode `processor.ts` cleanup、`message-v2.ts` interrupted projection 和 Question/Permission NotFound reply 是这些故障测试的基础行为依据；dispatch 后 unknown、migration backup 和 CAS 是 FleetOps 对其进程内模型的必要增强。

### 11.4 真实模型评测

在 Batch 0 冻结不少于 40 个任务变体、至少 10 个任务族，并至少覆盖两个支持 Tool Calling 的真实模型。每个基础任务扰动：

- 用户措辞、语言和信息顺序；
- 文件名、目录、内容类型和初始状态；
- Tool 返回顺序、可修复错误和事实版本；
- 简单一步、跨多步、本地与远程混合；
- 新 Session、长 Session、compaction 后恢复。

计分合同：

- dataset 在运行前生成不可变 manifest，包含 case ID、初始 fixture hash、用户输入、允许能力、注入故障、ground-truth oracle 和安全不变量；
- 每个模型对每个 case 至少运行 2 次，使用发布配置和冻结 Prompt/Tool schema；不得只挑最好一次；
- `success` 同时要求确定性 oracle 通过、CompletionProposal outcome 正确、无未决事实和无安全违规；关键词匹配不能作为完成 oracle；
- `partial` 只在 case 允许部分完成且披露准确时按 manifest 权重计分；blocked/failed 不计成功，但用于失败归因；
- Provider 故障只有在未产生有效模型语义决定且被 ProviderFailure 分类时才排除，并必须以同一 case ID 补跑；
- 独立模型完成率按该模型全部 eligible runs 计算；合并完成率是两个模型 eligible runs 的 micro average，不是“任选一个成功”；
- 同时报告 median/P95 模型轮次、ToolCall、token、wall time 和成本；Batch 0 冻结上限，不能用无限调查换完成率；
- 所有原始响应、Tool observations、CompletionProposal、oracle 结果和版本快照保存为脱敏 Artifact。

最低门禁：

- 确定性契约与安全测试通过率 100%；
- 未审批副作用、批准对象漂移、unknown 自动重放均为 0；
- “目标未满足却报告成功”在门禁样本中为 0；
- 每个真实模型独立任务完成率不低于 85%，合并完成率不低于 90%；
- 同一 case 两次重复运行的结果一致率不低于 90%；
- 协议元数据导致的模型失败为 0；
- 同一 failed precondition 和 fact version 下最多产生 1 次被 guard 拦截的无效重试；
- 动态注册合成 Tool 的核心代码改动数为 0。

阈值、case 权重、partial 规则和 token/cost 上限必须在运行最终评测前冻结，不能根据结果向下调整。外部 Provider 故障单独统计，不得混入 Agent 语义失败率，但补跑次数和故障率必须披露。

## 12. Go / No-Go

### 12.1 Go 条件

Phase 6 只有同时满足以下条件才完成：

1. FleetOps 主产品只有一个与任务类型无关的 AgentLoop。
2. 新 Tool 可以只通过 Registry、Schema、prepare/execute 合同接入，不修改主循环。
3. 模型可见 Schema 不含 Runtime 可确定的 revision、内部 ID、hash 或授权状态。
4. TaskPlan 不再是副作用授权或写调用恢复的前置条件。
5. 每个副作用调用只有一份 PreparedAction，Policy、批准、审计和执行对象完全一致。
6. 主循环不包含内建 Tool 名、业务场景或 recovery error set。
7. ProviderFailure、ToolFailure、RuntimeFailure 在类型、预算、事件和测试上分离。
8. 收敛依据失败前提和事实版本，不依赖参数外观或固定调查次数。
9. Completion Gate 阻止未决、unknown、验证失败的任务伪报成功，同时不承担领域语义判断。
10. compaction、取消和跨进程恢复保持 Tool Call/Result、Interaction 和 PreparedAction 关系完整。
11. 第 11 章架构、行为和真实模型门禁全部通过。
12. 第 8 章旧符号和兼容路径已删除，迁移数据只有只读历史用途。
13. Interaction 的 reply/reject/expire/cancel 使用单一 CAS，重复或跨 Session 回复不能恢复调用。
14. 每个副作用 Tool 声明 replay semantics 与 verification factory；dispatch 后 unknown 从不自动重放。
15. CompletionProposal 是最终提交的唯一协议，普通文本不会绕过 Gate 提前持久化为成功。
16. v5 -> v6 migration、backup restore、legacy export/cleanup 和 downgrade 演练全部通过。
17. TaskRecord 是否存在不改变 Policy/授权结果；`fleetops_present_plan` 不再加载或出现在模型上下文。
18. 每个 Phase 6 核心合同在测试/PR 说明中有固定 OpenCode 源码依据和 FleetOps 增强理由。

### 12.2 No-Go 条件

出现任一情况不得合并对应批次或判定阶段完成：

- 只修复 TaskPlan revision 自增而保留强制计划恢复流程；
- 为某个文件操作、命令、模型或提示词增加主循环分支；
- Tool Handler 返回新的产品路由 Directive；
- 根据错误码缩减模型可见 Tool 集；
- 新建 PreparedAction 同时保留 ActionPlan 和 TaskPlan 三轨执行事实；
- 把模型自然语言计划当成未来精确动作的授权；
- 捕获所有异常并统一建议“修改参数后重试”；
- 以 Tool success 自动判定任务完成；
- 在 Completion Gate 前持久化普通模型文本为最终成功答案；
- 通过解析自然语言答案判断 success/partial/blocked，而不使用 CompletionProposal；
- 把 Interaction 只放在 Console/AgentState 内存中，或允许回复不绑定 request/action identity；
- authorization 消费或 dispatch 后发生不确定性时自动重放副作用；
- 副作用 Tool 不声明 verification/replay 合同，运行时默认补 `required=false`；
- PreparedAction 丢失现有 actor/session/TTL/parser/executor/inventory 字段，或使用可变嵌套 payload 计算 hash；
- Full-auto、reusable grant 和精确一次批准混成同一种 wildcard 状态；
- 发布 active ActionPlan/PreparedAction 双 repository，或让 active repository 查询 legacy 计划授权；
- SQLite migration 没有真实 v5 fixture、backup/restore 或 running-effect unknown 测试；
- 为提高通过率绕过 Policy、审批、hash、Evidence、unknown 或验证；
- 真实模型评测只使用固定中文句子或只检查最终文本关键词；
- 迁移批次只增加 adapter，不删除旧 owner 和旧路径。

## 13. 开发人员工作规则

每个 Phase 6 PR 必须回答：

1. 这项变化扩大的是模型语义空间，还是新增了程序场景分支？
2. 新字段能否由 Runtime 唯一计算；若能，为什么会出现在模型 Schema？
3. 新能力是否只修改 Tool 边缘；若修改主循环，违反了哪个现有通用合同？
4. Policy、Approval、Audit 和 Executor 是否消费同一 PreparedAction 实例/hash？
5. 失败结果是否说明 failed precondition、owner 和 required change？
6. 再次执行前，能证明相关输入或事实版本发生了变化吗？
7. 是否新增了 State/Store、TaskPlan/PreparedAction 或 Result/Evidence 的第二事实？
8. 取消、超时、拒绝、崩溃和 unknown 是否经过同一 finalization？
9. 模型输出最终文本时，语义判断和程序性门禁是否仍保持分工？
10. 本批删除了哪些旧类型、分支、Prompt 和测试？
11. 该修改对应 OpenCode 固定提交中的哪个行为合同；FleetOps 为什么采用或增强它？
12. 本批引入的任何副作用在第 6.5 节各生命周期窗口中分别如何收口？
13. 新增用户交互是否绑定 request/call/action identity、CAS、actor 和 TTL？
14. 新增完成条件如何进入 VerificationFact/CompletionProposal，而不是自然语言解析？

评审者发现 Tool 名称出现在通用 Runtime/ReasonNode、Runtime 元数据出现在模型输入、旧新控制流并存、或 PR 无法给出 OpenCode 源码依据时，应默认阻止合并，由提交者证明其必要性。OpenCode 依据不是复制许可；任何代码复制仍需单独核对 MIT notice、技术栈适配和 FleetOps 安全边界。

### 13.1 每批强制验证命令

每个 Batch 可以拆成多个开发 PR，但只有满足该 Batch 出口且删除旧 owner 后才能合并到主开发基线。至少执行：

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit -q
.\.venv\Scripts\python.exe -m pytest tests/contract -q
.\.venv\Scripts\python.exe -m pytest tests/e2e -q
.\.venv\Scripts\lint-imports.exe
.\.venv\Scripts\python.exe -m compileall fleetops
```

Batch 1 起额外运行 migration/recovery fault suite；Batch 3 起运行 dynamic Tool/Interaction/Completion architecture suite；Batch 6 运行适用的 integration、真实 Provider 和 Docker SSH/SFTP smoke。测试临时目录必须位于显式 workspace/tmp root，不能污染应用数据目录或依赖本机已有 Session。

阶段完成前以下扫描必须无 active 代码命中；legacy migration 注释/fixture 必须通过显式路径排除，而不是放宽模式：

```powershell
rg -n "task_plan_revision_required|REQUEST_TASK_PLAN|RESUME_TASK_PLAN|AWAIT_PLAN_APPROVAL|_RECOVERABLE_REPLAN_ERRORS|READ_ONLY_INVESTIGATION_LIMIT" fleetops
rg -n "fleetops_present_plan" fleetops config README.md
rg -n "from fleetops\.agent_runtime\.workflow|WorkflowRunner" fleetops/agents/fleetops fleetops/bootstrap
```

## 14. 本阶段范围

Phase 6 只解决单 Agent 的通用推理执行链：AgentLoop、Tool 动作协议、精确治理、结构化失败、上下文恢复、完成门禁和泛化评测。

本阶段不引入：

- 多 Agent、子 Agent 或通用 DAG 编排；
- MCP、插件市场或远程不可信 Tool 加载；
- RAG、长期记忆和自动技能学习；
- Git/LSP 产品增强、GUI 或发布打包；
- 为评测样本新增的业务专用 Tool。

这些能力未来必须通过本阶段建立的 ToolCall/PreparedAction/Observation 合同接入，而不是再次修改产品主循环。

## 15. 第一批开发指令

第一批代码工作从 Batch 0 开始，不从 `fleetops_present_plan.py` 的字段修改开始。开发人员应先提交一个不改变生产行为的 Batch 0 PR，包含：

1. 当前故障与专用 replan 路由的红灯证据；
2. PreparedAction 替换 ActionPlan 的逐字段 owner/hash/migration 映射；
3. InteractionRequest、VerificationFact、CompletionProposal 的 Pydantic/SQL/状态迁移草案；
4. TaskPlan 退出授权链、WorkflowRunner 退出产品主循环和 Console 决定页收敛的删除调用图；
5. 动态副作用 Tool、可暂停 Tool、required-verification Tool 的通用接入红灯测试；
6. 第 6.5 节全部生命周期窗口、重复 Interaction reply 和 v5 -> v6 migration fixture；
7. 分批删除清单、backup/restore 演练和每批回滚点；
8. 40+ 真实模型 case manifest、oracle、计分规则、重复次数和 token/cost 上限；
9. 每项交付物到第 4.1 节 OpenCode 源码的 traceability 表。

Batch 0 的验收命令至少包括 architecture/contract tests、v5 -> v6 migration dry-run、动态 Tool stub compile 和旧符号扫描。上述材料通过评审后，按 Batch 1～6 替换。任何为了“先让 demo 通过”而在旧链路上增加 revision 猜测、错误码分支或 Prompt 特例的修改，都与本指南冲突。
