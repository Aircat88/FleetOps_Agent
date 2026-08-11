# Phase 6 通用智能工作流与复杂任务执行开发指南

> 文档状态：已完成架构决策 / Phase 6 进行中
>
> 版本：v2.0
>
> 编制日期：2026-08-11 / Asia/Shanghai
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

1. **产品主循环收敛为一个 Agent Loop。** 模型在每一轮自主选择直接回答、请求用户信息或生成结构化 ToolCall；Tool 结果作为新观察回到下一轮，直到完成或暂停。
2. **ToolCall 是统一动作中间表示。** 文件、Shell、Web、SFTP、SSH 和未来能力都通过同一调用协议进入 Runtime；“命令”不等同于 Shell 字符串，而是可校验、可治理的类型化动作。
3. **模型拥有开放世界语义，Runtime 拥有确定性协议。** 模型负责理解目标、调查、选择能力、生成语义参数和判断证据是否满足用户目标；Runtime 负责 ID、版本、状态迁移、冻结、权限、重试、持久化和程序性完成门禁。
4. **副作用审批只绑定 Runtime 生成的精确执行对象。** 当前 `ActionPlan` 演进为唯一的 `PreparedAction`；Policy、审批、审计和 executor 消费同一冻结对象。
5. **`TaskPlan` 退出安全授权链。** 它可以作为模型维护的语义任务清单和用户沟通材料，但不得再成为写操作的前置协议、权限凭证或恢复路由。
6. **删除按错误码和 Tool 名称分叉的主流程。** `ReasonNode` 不得识别 `task_plan_revision_required`，不得动态只开放 `fleetops_present_plan`，不得为 create/edit/delete/rename 增加分支。
7. **失败是结构化观察，不是笼统的 retryable 字符串。** 每个可预期失败都说明失败前提、修复 owner、再次尝试的必要变化和安全上下文；Provider 重试不混入 Tool 错误。
8. **语义完成与程序性完成分开。** 模型判断用户目标是否满足；Runtime 只阻止存在未决调用、未知副作用、未完成必要验证或等待交互时输出成功终态。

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

明确不照搬：

- wildcard `always allow` 和 Coding Agent 的宽松信任假设；
- 仅内存 pending permission；FleetOps 必须跨程序重启恢复；
- Bash 中心的路径与副作用判断；FleetOps 保留 PowerShell AST、结构化 argv 和协议级分析；
- OpenCode 对单机文件编辑的风险模型；FleetOps 保留远程目标冻结、canary、Evidence、unknown 和一次性授权；
- Effect runtime、AI SDK Provider 封装、插件市场和多 Agent 机制。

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

Tool Handler 只返回领域执行结果，不决定下一节点。请求用户输入的能力可以返回通用 `InteractionRequest(kind="user_input")`；审批由 Runtime 创建 `InteractionRequest(kind="approval")`。两者走同一暂停/恢复机制。

### 5.3 ToolCall 权威状态机

```text
proposed
  -> preparing
  -> awaiting_approval -> running
  -> running
  -> succeeded | partial | failed | denied | cancelled | interrupted | unknown
```

约束：

- 每个 `source_call_id` 在 Session 内映射一条权威 ToolCall 记录；
- `awaiting_approval` 不是失败，不生成 `task_plan_revision_required`；
- `unknown` 只允许经调查或用户明确决策后继续，不自动重放；
- 只有终态可以生成最终 Tool Result；中间状态通过 Runtime Event 和 InteractionRequest 展示；
- Provider 需要 Tool Call/Result 成对时，由 message projector 生成协议完整投影，不复制第二份领域状态。

### 5.4 `PreparedAction` 是唯一执行与批准对象

目标对象应演进现有 `ActionPlan`，不得新建并行第三套计划：

```python
@dataclass(frozen=True, slots=True)
class PreparedAction:
    action_id: str                 # Runtime 分配
    source_call_id: str            # Runtime 绑定
    tool_name: str
    tool_schema_hash: str
    normalized_arguments: Mapping[str, JSONValue]
    resolved_targets: tuple[str, ...]
    workspace_root: str | None
    execution_snapshot: Mapping[str, JSONValue]
    effect: EffectDescriptor
    preview: ActionPreview          # diff / argv / transfer / request summary
    verification_contract: VerificationContract
    policy_snapshot: PolicySnapshot
    action_hash: str                # 对以上执行材料计算
```

不进入模型输入的字段包括 `action_id`、hash、schema hash、Policy revision、Session revision、授权 ID 和 CAS version。模型只提供 Tool Schema 声明的语义参数。

任何以下变化都必须重新 prepare，并使旧批准失效：

- Tool Schema 或 Tool 版本变化；
- normalized arguments、target、workspace、身份或执行环境变化；
- effect、diff、argv、远程路径或 canary 批次变化；
- Policy snapshot 或必要配置 revision 变化。

### 5.5 TaskPlan 降为语义任务记录

TaskPlan 的合理用途是帮助模型和用户理解复杂任务：目标、开放步骤、状态、验证意图和 blocker。它不是安全对象。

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

Runtime 自行生成 `task_id`、`plan_id`、revision、时间和 Message 绑定。TaskPlan 不包含 `requires_effect_approval`，不批准未来未知参数，不解锁 ToolCall，也不参与 SessionAuthorizationDecision。

简单任务不强制创建 TaskPlan。复杂任务是否需要任务记录，由模型根据通用指导和任务长度决定；真实评测证明有稳定收益后才把它设为可见 Tool。若保留 `fleetops_present_plan`，必须改名并重定义为普通 `update_task_plan`，与写操作恢复完全解耦。

### 5.6 Tool 扩展合同

一个新 Tool 最少提供：

```python
class Tool(Protocol):
    definition: ToolDefinition

    async def prepare(
        self, semantic_input: BaseModel, context: ToolContext
    ) -> PreparedOperation: ...

    async def execute(
        self, operation: PreparedOperation, context: ExecutionContext
    ) -> ToolExecutionResult: ...
```

只读、无须额外归一化的 Tool 可以使用默认 prepare。副作用 Tool 必须输出 effect、精确 preview、目标和 verification contract。Tool 不得：

- 读取 UI 状态或决定 Workflow route；
- 自行生成 Session/plan/approval revision；
- 在批准后重新解析另一份模型输入；
- 直接持久化第二份 ToolCall 或 Evidence 事实；
- 捕获所有异常并返回同一个内部错误；
- 通过 Prompt 文案替代 Schema、Policy 或 precondition。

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

## 7. Context、恢复与完成

### 7.1 Context 只投影可信且有行动价值的事实

每轮至少保护：

- 当前用户目标和最近用户补充；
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

### 7.3 Completion Gate

模型输出普通最终文本时，Runtime 执行与领域无关的门禁：

- 不存在 pending/preparing/awaiting_approval/running ToolCall；
- 不存在未处理的 unknown/interrupted effect；
- 不存在 pending InteractionRequest；
- 所有声明为 required 的 verification contract 已得到 `passed`、`failed` 或 `unavailable` 事实；`failed` 时不得报告成功，`unavailable` 必须披露；
- 最终回答引用的变更与 Change Ledger/Artifact 一致。

若门禁不满足，Runtime 生成结构化 `completion_blocked` 观察并继续模型循环，而不是为某种任务写专用验证 Node。

语义上“内容是否正确、测试是否足够、用户目标是否满足”仍由模型结合证据判断。Runtime 不建立按文件、代码或运维场景分类的完成器。

## 8. 当前设计的替换与删除清单

本章是实施约束，不是可选建议。

| 当前对象/逻辑 | Phase 6 动作 | 原因 |
|---|---|---|
| `nodes.py::_RECOVERABLE_REPLAN_ERRORS` | 删除 | 核心按错误码接管模型下一步 |
| `ReasonNode` 中 replan Prompt 注入和 Tool 列表过滤 | 删除 | 直接压缩模型推理空间，形成 Tool 名路由 |
| `prompts.py` 中 create/edit/受控命令的长场景决策树 | 替换为短通用原则 | Tool Description、Schema 和结构化观察才是能力合同 |
| `PresentPlanInput.revision` | 删除 | Runtime 元数据不属于模型语义输入 |
| `fleetops_present_plan` 作为写调用恢复必经 Tool | 从主治理链删除 | TaskPlan 不应解锁副作用；简单任务不强制规划 |
| `SessionAuthorizationDecision.REPLAN` | 删除 | 授权只应是 allow/ask/deny；重新推理不是授权决定 |
| `ToolDirective.REQUEST_TASK_PLAN`、`RESUME_TASK_PLAN`、`AWAIT_PLAN_APPROVAL` | 删除 | Tool 不拥有产品工作流路由 |
| `AwaitPlanApprovalNode` 和相应 Workflow routes | 删除 | 统一为持久化 InteractionRequest + SUSPEND/RESUME |
| TaskPlan 与 suspended ToolCall 的授权绑定 | 删除 | 改由 PreparedAction 直接绑定 ToolCall 和 approval |
| `compare_plan_materials` 作为执行授权判定 | 删除或移出安全链 | 高层语义计划不能证明精确执行一致性 |
| `TaskPlan.requires_effect_approval` | 删除 | effect/approval 由 PreparedAction 与 Policy 计算 |
| `ToolErrorInfo.retryable` | 迁移为 repair owner/policy/precondition | bool 无法表达正确修复路径 |
| `handler_internal_error` 对已知异常的统一折叠 | 删除 | 已知失败必须保留稳定领域语义 |
| `READ_ONLY_INVESTIGATION_LIMIT` | 删除 | 全局场景阈值会截断复杂推理 |
| 仅依赖 argument digest 的 duplicate/stalled 判断 | 替换 | 进展取决于失败前提及事实版本 |
| `FleetOpsAgentState.awaiting_plan/approved_plan` 权威副本 | 删除 | Store 才是跨 Run 恢复事实 |
| `ActionPlan` 与新 PreparedAction 并存 | 禁止 | 演进/重命名现有对象，不创建第三套执行计划 |

历史 TaskPlan 数据可以迁移为只读审计记录，但迁移完成后不能继续参与新调用的授权判断。兼容读取和新运行双轨必须有明确删除批次，不能永久保留。

## 9. 分批实施指南

### Batch 0：冻结架构测试与迁移边界

先增加红灯测试，不改行为：

- 固化本次真实 revision 冲突事件序列；
- 固化 `ReasonNode` Tool 列表被强制缩减的现状；
- 固化 TaskPlan/ActionPlan 双重身份和 suspended call 恢复链；
- 增加“注册未知合成 Tool 后不修改主循环即可运行”的架构测试；
- 冻结 SQLite 迁移、历史记录保留和回滚策略；
- 在实现前冻结第 11 章真实模型样本和阈值。

出口：团队能用测试证明旧架构为什么失败，并能识别任何继续增加特例的提交。

### Batch 1：建立 PreparedAction 单一事实

- 演进现有 ActionPlan 为 PreparedAction；
- 统一 tool/schema/arguments/target/workspace/effect/preview/policy/action hash；
- Policy、Approval、Audit、Executor 全部改为消费同一对象；
- SessionAuthorizationDecision 收敛为 allow/ask/deny；
- Runtime 生成全部 action/revision/authorization 元数据；
- 批内删除旧 ActionPlan 构造与双 hash 路径。

出口：任一副作用调用只存在一份可执行对象，批准后不重新解析模型输入。

### Batch 2：TaskPlan 退出授权链

- 删除模型输入 revision；
- 删除 TaskPlan -> suspended ToolCall -> authorization 的绑定；
- 删除 `task_plan_revision_required` 和 REPLAN decision；
- 默认模式直接展示 PreparedAction preview 并请求精确批准；
- Full-auto 只依据冻结 Session scope + Policy 判断，无 TaskPlan 依赖；
- TaskPlan 若保留则迁移为可选 TaskRecord，并由 Runtime 分配元数据；
- 迁移历史表/列，保留只读审计而不保留运行兼容分支。

出口：同一 Session 连续执行任意数量的简单和复杂动作，不要求模型知道 revision，也不要求每次先调用计划 Tool。

### Batch 3：替换主 Agent 控制流

- 将 FleetOps 主产品从不断增长的 Directive route 图迁移到固定 AgentLoop；
- Reason step 只处理“最终文本或 ToolCalls”，不识别具体 Tool 和错误码；
- Runtime 根据 ToolCall/Interaction 状态产生 CONTINUE/SUSPEND/STOP；
- 用户输入、精确批准和扩围共用 InteractionRequest 生命周期；
- 删除 AwaitPlanApprovalNode 和 TaskPlan 专用 route；
- `WorkflowRunner` 如仍有其他确定性工作流消费者可以保留，但不得再承载产品主循环的场景分支。

出口：新增一个可暂停或副作用 Tool 时，主循环文件零修改。

### Batch 4：结构化失败与收敛

- 拆分 ProviderFailure、ToolFailure 和 RuntimeFailure；
- 迁移 `retryable` 为 repair owner/policy/precondition；
- 为 Schema、not found、ambiguous match、content conflict、Policy deny、approval reject、timeout、unknown、storage conflict 建立契约测试；
- 删除已知异常到 `handler_internal_error` 的折叠；
- 收敛 guard 改用失败前提和事实版本；
- 删除固定只读调查次数和 Tool 名 recovery set。

出口：每个失败都能被准确归因；相同前提无变化时不会重复执行，事实改变后又能继续推理。

### Batch 5：Context 与 Completion Gate

- Context Projector 从 Store 投影未决调用、交互、PreparedAction 和验证事实；
- compaction/resume 契约保护调用配对和治理引用；
- AgentState 删除与 Store 重复的计划/等待权威字段；
- 实现通用 Completion Gate；
- Tool success 不再直接形成任务 success；
- 最终回答从模型语义判断与可信 Change Ledger/Artifact 共同生成。

出口：压缩、取消和重启后仍能继续同一任务；注入“Tool success 但验证失败”时 Agent 不会误报完成。

### Batch 6：泛化评测与旧路径清理

- 运行跨任务、跨措辞、跨模型矩阵；
- 执行消融实验：去掉结构化失败、PreparedAction preview、受保护上下文或 Completion Gate；
- 删除所有迁移期 adapter、旧 enum、旧列使用方和过时 Prompt；
- 完成全量测试、Import Linter、compileall 和适用的真实 SSH/SFTP smoke；
- 更新阶段状态与最终证据。

出口：达到第 12 章全部 Go 条件，且仓库搜索不到旧控制流符号。

## 10. 文件级迁移地图

实施前仍需用调用图复核；下表定义责任方向，而不是要求机械照搬文件名。

| 文件/区域 | 目标变化 |
|---|---|
| `fleetops/agents/fleetops/workflow.py` | 主产品改为固定 AgentLoop，删除计划专用 Node/route |
| `fleetops/agents/fleetops/nodes.py` | Reason 不识别 Tool 名/错误码；Invoke 只协调统一 Runtime 结果 |
| `fleetops/agent_runtime/workflow/runner.py` | 仅保留通用确定性工作流用途；不要扩展产品场景 Edge |
| `fleetops/tools/core/types.py` | PreparedAction、Interaction、Failure 和控制结果合同；删除计划专用 Directive |
| `fleetops/tools/core/runtime.py` | prepare/freeze/govern/execute/finalize 唯一生命线；生成全部协议元数据 |
| `fleetops/application/services/action_plan_service.py` | 原位演进为 PreparedAction 服务，禁止平行新建第三套计划 |
| `fleetops/agents/fleetops/plan.py` | TaskPlan 仅保留可选语义 TaskRecord；删除授权比较职责 |
| `fleetops/tools/builtin/fleetops_present_plan.py` | 从治理必经 Tool 删除；按真实需要改为纯语义 `update_task_plan` 或移除 |
| `fleetops/agents/fleetops/policy_service.py` | 只判断 PreparedAction 的确定性 effect/scope，不返回 replan 语义 |
| `fleetops/agents/fleetops/session_store.py` | 增加/收敛 PreparedAction 与 Interaction 原子端口，Store 继续为权威事实 |
| `fleetops/infrastructure/session/sqlite.py` | 迁移 TaskPlan 授权关系和 active schema；历史数据只读保留 |
| `fleetops/agents/fleetops/state.py` | 删除重复计划/等待权威字段，保留 Run projection |
| `fleetops/agents/fleetops/message_history.py` | 通用保护 unresolved call/interaction/result pairing，不识别计划 Tool 名 |
| `fleetops/agents/fleetops/prompts.py` | 缩短为通用行为原则；具体能力规则移入 Tool Description/Schema |
| `fleetops/agents/fleetops/convergence.py` | 删除固定调查次数和参数外观进展，改用 precondition/fact version |
| `fleetops/agents/fleetops/run_termination.py` | 实现程序性 Completion Gate，不实现领域语义完成器 |
| `tests/` | 状态机、故障注入、动态 Tool、迁移、真实模型与安全不变量测试 |

任何批次如果只增加新类而不删除被替代对象，均不算完成。

## 11. 泛化测试策略

### 11.1 核心架构测试

以下测试比单个文件案例更重要：

1. 注册测试专用 `set_marker` 副作用 Tool，不修改 `workflow.py`、`nodes.py`、`prompts.py` 即可完成 prepare、审批、执行和回写。
2. 注册测试专用可暂停 Tool，不增加 Directive 或 route 即可跨 Run 恢复。
3. 在代码扫描门禁中禁止主循环出现内建 Tool 名称和业务错误码。
4. Tool Schema 增加一个语义字段时，只修改 Tool 和对应测试，不修改 Runtime。
5. 同一 PreparedAction 的 Policy/Approval/Audit/Executor hash 必须完全一致。
6. 模型输出任何内部 ID/revision 字段都会被 Schema 拒绝为 extra，而不是被系统依赖。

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

### 11.3 真实模型评测

在 Batch 0 冻结不少于 40 个任务变体，并至少覆盖两个支持 Tool Calling 的真实模型。每个基础任务扰动：

- 用户措辞、语言和信息顺序；
- 文件名、目录、内容类型和初始状态；
- Tool 返回顺序、可修复错误和事实版本；
- 简单一步、跨多步、本地与远程混合；
- 新 Session、长 Session、compaction 后恢复。

最低门禁：

- 确定性契约与安全测试通过率 100%；
- 未审批副作用、批准对象漂移、unknown 自动重放均为 0；
- “目标未满足却报告成功”在门禁样本中为 0；
- 每个真实模型独立任务完成率不低于 85%，合并完成率不低于 90%；
- 协议元数据导致的模型失败为 0；
- 同一 failed precondition 和 fact version 下最多产生 1 次被 guard 拦截的无效重试；
- 动态注册合成 Tool 的核心代码改动数为 0。

阈值必须在运行最终评测前冻结，不能根据结果向下调整。外部 Provider 故障单独统计，不得混入 Agent 语义失败率。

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

评审者发现 Tool 名称出现在通用 Runtime/ReasonNode、Runtime 元数据出现在模型输入、或旧新控制流并存时，应默认阻止合并，由提交者证明其必要性。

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

第一批代码工作从 Batch 0 开始，不从 `fleetops_present_plan.py` 的字段修改开始。开发人员应先提交：

1. 当前故障与专用 replan 路由的红灯证据；
2. PreparedAction 替换 ActionPlan 的字段映射和 SQLite migration 草案；
3. TaskPlan 退出授权链的删除调用图；
4. 动态合成 Tool 的通用接入测试；
5. 分批删除清单和每批回滚点。

上述材料通过评审后，按 Batch 1～6 替换。任何为了“先让 demo 通过”而在旧链路上增加 revision 猜测、错误码分支或 Prompt 特例的修改，都与本指南冲突。
