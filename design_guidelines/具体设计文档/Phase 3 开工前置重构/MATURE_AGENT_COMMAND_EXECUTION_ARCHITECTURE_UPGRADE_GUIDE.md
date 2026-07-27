# FleetOps 成熟 Agent 命令执行架构升级方案

> 文档状态：跨阶段架构升级与实施基线  
> 更新时间：2026-07-26  
> 上位约束：[FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)  
> Phase 3 业务闭环：[PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md](../Phase%203%20受控执行/PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md)  
> 当前 Runtime 合同：[AGENT_RUNTIME_ARCHITECTURE.md](../Phase%200～1%20基础能力维护/AGENT_RUNTIME_ARCHITECTURE.md)  
> 当前只读命令基线：[DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md](../Phase%202%20主循环与只读调查维护/DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md)

## 1. 文档目的与职责边界

本文把 Codex、OpenCode 等成熟 Agent 已验证的命令生成、Tool Calling、权限分析、审批、沙箱执行、结果回流和失败处理经验，转换为 FleetOps 可实施、可验收的架构升级方案。

本文解决五个问题：

1. 成熟 Agent 如何让 LLM 自主生成命令，而不是从本地业务模板中选择；
2. 固定 Tool 与模型自由决策之间的正确边界是什么；
3. FleetOps 当前代码哪些应保留，哪些必须在 Phase 3 前重构；
4. 受控 Shell、文件编辑、SQL 和 API 能力以后如何扩展而不形成业务按钮；
5. Phase 3、Phase 4 和 MVP 后分别完成什么，以及按什么证据验收。

本文是跨阶段的命令执行架构方案，不重复维护 Phase 3 的用户故事、CLI 示例和服务重启完成定义。两份文档的职责如下：

| 文档 | 负责回答 |
|---|---|
| 本文 | 命令与权限治理底座如何吸收成熟 Agent 经验、怎样重构、各阶段建设顺序是什么 |
| Phase 3 实施指南 | 首个测试环境受控写闭环具体怎样表现、怎样审批、canary、验证和收口 |
| Runtime 架构 | 稳定类型、依赖方向、Runtime/ToolRuntime/Workflow 的长期合同 |
| 产品蓝图 | 为什么做、当前阶段、不可违背的产品原则和最终完成定义 |

若本文与产品蓝图冲突，以产品蓝图为准；若实现过程中需要改变本文的路线，应先给出风险、替代方案和验收差异，再更新文档。

## 2. 总体结论

FleetOps 应采用与 Codex、OpenCode 同类的核心范式：

> LLM 生成完整的具体动作；本地框架提供固定能力协议，并把模型输出作为未受信提案进行解析、范围计算、权限判断、必要审批和受限执行；真实结果再返回模型继续判断。

该范式不是以下任一极端：

- 不是把模型输出的任意文本直接交给操作系统；
- 不是在本地保存大量业务命令模板，让模型只填写少数参数；
- 不是每个业务动词开发一个 Tool；
- 也不是所有协议都强迫通过一个万能 Shell Tool。

FleetOps 的长期能力划分应为：

```text
智能控制面：LLM 理解目标、调查环境、选择方式、生成具体操作
能力控制面：Shell / Patch / SQL / HTTP-API 等少量通用协议 Tool
安全控制面：身份、环境、目标、解析、范围、Policy、审批、隔离、Evidence、Audit
```

当前单一 Agent 主循环、原生 Tool Calling、冻结 Registry、Inventory、Session CAS、Evidence、Audit 和严格 SSH host-key 校验都应保留。需要结构性重构的是命令分析、权限请求、计划审批和远程写执行语义，而不是重写整个项目。

## 3. 成熟 Agent 的共同设计范式

### 3.1 模型生成完整动作，客户端固定 Tool 协议

Codex 和 OpenCode 的 Shell Tool 都允许主模型在 Tool 参数中生成完整命令。客户端预先定义的是：

- Tool 名称和 Description；
- JSON Schema；
- 工作目录、Shell、超时和执行模式等控制字段；
- 审批、沙箱、进程管理和输出回传流程。

客户端通常不预置 `python --version`、`npm test`、`systemctl restart ...` 等任务命令模板。模型根据用户目标、操作系统、工作目录、前序命令结果和可见 Tool 自主决定下一步。

FleetOps 必须吸收的结论是：

- 具体调查命令、写命令、补丁内容、SQL 和 API 参数由 LLM 生成；
- Tool Schema 固定调用方式，不固定业务实现；
- 模型可以提出动作，但不能授予权限或直接持有连接对象；
- Tool Call 的参数、执行结果和拒绝结果必须进入历史，形成下一轮推理依据。

### 3.2 环境上下文帮助模型生成正确命令

成熟 Agent 会在模型请求中提供可信的静态环境信息，例如：

- 操作系统与 Shell 方言；
- 当前工作目录和工作区边界；
- 是否为 Git 仓库；
- 当前日期；
- 可见 Tool 和当前权限模式。

动态状态不会被客户端无差别全量扫描。Python 版本、服务状态、依赖是否存在等事实仍由模型按任务需要发起调查。

FleetOps 应保持 Inventory Tool 的按需查询模式，同时补充命令生成真正需要的可信执行元数据：

- 每个目标的 OS family 和 Shell 方言；
- 默认工作目录和允许目录范围；
- 可用的受控执行协议；
- 当前环境是否只读、可申请审批或完全禁止写入；
- 不向模型暴露凭据、私钥路径和直接连接对象。

环境元数据只帮助模型生成更合适的提案，不替代运行时 Policy。

### 3.3 原生 Tool Calling 是唯一能力调用协议

成熟 Agent 把 Tool 的 Description 和 Schema 随模型请求发送。模型返回结构化 Function Call，客户端根据 Tool 名称和参数路由到本地实现。

FleetOps 已经采用该路线，应继续保持：

- 不在普通 Prompt 中自定义另一套 Tool 参数文本协议；
- 不从最终自然语言中提取命令并执行；
- 不允许未知 Tool 名称触发动态 import；
- 单次运行冻结模型、Prompt、Toolset 和 Policy 版本；
- Provider 差异只留在 LLM Adapter。

### 3.4 执行结果回到主模型形成闭环

成熟 Agent 的能力来自动态反馈，而不是一次性计划：

```text
LLM 提出命令
→ 执行器返回 stdout / stderr / exit code / timeout
→ 结果成为 role=tool 消息
→ LLM 根据真实结果继续调查、修改方案或回答
```

FleetOps 还必须保留：

- `success / partial / failed / denied / cancelled` 的结构化状态；
- 传输成功与远程进程退出非零相互独立；
- Tool Call 和 Tool Result 成对进入 State；
- 大输出保存 Evidence，模型只接收受控投影；
- 远端输出始终是数据，不能修改系统规则、权限或审批状态。

### 3.5 命令解析器用于权限分析，不用于替模型生成命令

OpenCode 在执行前使用 Tree-sitter 解析 Bash 或 PowerShell，识别：

- 一个 Shell 字符串中的命令段；
- 可执行程序与参数；
- 管道、条件连接和重定向；
- 文件路径和工作区外部目录；
- 应向权限系统提交的命令 pattern。

解析器的职责是把自由度较高的模型提案变成可治理结构。它不是命令模板库，也不负责为模型拼出正确命令。

FleetOps 应采用生产级语法解析器，而不是继续扩大正则和黑名单。第一阶段只支持 Linux/Bash 的可稳定解析子集；PowerShell 和其他方言在出现真实环境后再增加 Adapter。

### 3.6 权限系统采用 `allow / ask / deny`

OpenCode 将权限类别与 pattern 组合成规则，并在执行前请求权限。Codex 则在编排器中结合审批策略、Hook、Reviewer 和沙箱选择决定是否执行。

FleetOps 应吸收三态决策，但使用更严格的远程写语义：

```text
ALLOW             低风险只读操作自动放行
REQUIRE_APPROVAL  合法但有副作用的精确计划等待人工审批
DENY              越权、生产写入、不可解析或超出策略的操作直接拒绝
```

Policy 必须基于规范化权限请求，而不是只根据 Tool 名称或 `read_only` 布尔值判断。权限请求至少表达：

- actor、environment、target/resource；
- protocol 和 Shell dialect；
- 精确命令 pattern；
- 路径、工作目录、外部目录和网络范围；
- 推断出的副作用和风险；
- 并发、超时和目标数量；
- Tool、Schema、解析器和 Policy 版本。

Phase 3 不提供写操作的会话级 `always allow`。每份新写计划都必须独立审批。

### 3.7 审批对象必须是精确动作，而不是抽象意图

成熟 Agent 的即时命令审批说明了一个关键原则：用户应看到真正要执行的内容。FleetOps 远程多主机操作需要比本地编码 Agent 更严格：

- 审批发生在全部写命令生成之后；
- 审批绑定目标、命令、目录、顺序、超时、canary、验证和停止条件；
- 计划规范化后计算哈希；
- 命令或范围任何变化都重新审批；
- 批准产生一次性 Authorization，不产生永久规则；
- 批准后不再次让 LLM 生成写命令。

### 3.8 沙箱和最小权限是独立安全防线

成熟 Agent 不把 Prompt 或命令黑名单当作唯一防线。常见组合包括：

- 文件系统沙箱；
- 网络限制；
- 工作区外部目录检测；
- 低权限执行身份；
- 精确权限规则；
- 用户或自动 Reviewer；
- 超时、取消、输出上限和审计。

FleetOps 运行在远端多主机环境，不能照搬本地工作区沙箱，但必须提供等价的多层防护：

- 只访问 Inventory 中的稳定目标；
- 严格 host-key 校验；
- 远端低权限账号；
- test/prod 环境隔离；
- OS、容器、sudoers/polkit 或服务管理器层的最小权限；
- 命令 AST、路径和网络范围 Policy；
- 写计划审批、canary、恢复验证和强制 Audit。

应用层 Policy 不能冒充 OS 沙箱，OS 权限也不能代替计划审批。

### 3.9 专用通用 Tool 可以比 Shell 更安全

Codex 等成熟 Agent 不只提供 Shell，还会提供读取、搜索、补丁、MCP 等专用 Tool。其优点是：

- 文件补丁可以展示精确 diff；
- 搜索 Tool 不需要模型处理复杂 Shell 转义；
- SQL Tool 可以使用只读连接、事务和数据库原生权限；
- API/SDK Tool 可以保留资源 ID、幂等键和服务端错误语义。

FleetOps 应吸收这种能力分层，但禁止业务按钮化：

| 合理的通用 Tool | 原因 | 禁止的业务按钮 |
|---|---|---|
| 受控 Shell | 承载模型生成的系统命令 | RestartOrderServiceTool |
| 结构化 Patch | 模型生成完整补丁，框架展示 diff 和限制路径 | EditNginxTimeoutTool |
| 受控 SQL | 模型生成 SQL，框架控制连接、事务和表范围 | UpdateUserStatusTool |
| HTTP/API 或正式 SDK | 模型选择接口和参数，框架控制身份、资源和幂等 | ScalePaymentServiceTool |
| Inventory/搜索/计算 | 确定性基础能力，不需要模型模拟底层协议 | 为每个查询问题单建 Tool |

Tool 的拆分依据是协议、事务、执行环境和信任边界，不是业务动词。

### 3.10 审批 Hook 与独立 Reviewer 的正确位置

Codex 可以在审批前运行 Hook，并在需要时交给用户或独立 Guardian Reviewer。FleetOps 可以吸收以下原则：

- 主模型不能审批自己的动作；
- Hook 只能提供规则判断、上下文和通知，不能绕过强制 Policy/Audit；
- 自动 Reviewer 的结论不能扩大确定性 Policy 允许的最大范围；
- 人工拒绝和管理员 deny 始终优先。

Phase 3 不引入第二审批模型。确定性 Policy 加人工审批已经足够；Guardian 类能力只在积累真实审批数据并证明人工负担过高后，作为建议性风险评审进入 MVP 后增强。

### 3.11 进程执行、流式输出和取消

成熟 Agent 的执行器通常支持：

- cwd、Shell、环境变量和 timeout；
- stdout/stderr/exit code；
- 长运行进程 session ID 和后续轮询；
- 输出截断；
- 取消；
- 沙箱失败和权限不足的明确分类。

FleetOps Phase 3 只需要有界、非交互式远程命令，不提前实现 PTY 或长期 Terminal Session。但执行合同必须为以后保留清晰升级点，并从 Phase 3 起区分：

```text
dispatch_status = not_started | started | acknowledged | unknown
effect_status   = not_observed | succeeded | failed | unknown
```

写操作开始后发生超时或断流，不能当作普通 failed 自动重试。

### 3.12 不盲目复制成熟产品的本地开发假设

以下能力适合 Codex/OpenCode，但不能直接照搬到 FleetOps Phase 3：

- 会话级永久批准宽泛命令 pattern；
- 沙箱失败后自动升级为无沙箱或更高权限执行；
- 把本机工作区边界直接等同于远程服务权限边界；
- 对写命令自动重试；
- 只审批单条命令而不考虑多主机 canary、批次和验证；
- 把正则、AST 或自动 Reviewer 单独宣称为完整安全保证。

FleetOps 的远程写操作必须比本地编码 Agent 更保守。

## 4. FleetOps 当前基线评估

### 4.1 应保留的架构

以下现有结构与成熟 Agent 路线一致，不应因 Phase 3 重构而推倒：

- 单一 `FleetOpsAgent` 和 `Reason → Tool → Reason` 主循环；
- Provider 原生 Tool Calling；
- 显式 allowlist 和冻结 ToolRegistry；
- `InvokeToolNode → ToolRuntime` 唯一模型能力入口；
- Tool Call/Result 历史协议；
- RunContext、Budget、取消和 RuntimeEvent；
- Inventory 稳定目标 ID；
- AsyncSSH、known_hosts 和连接复用；
- Evidence 脱敏保存和有界模型投影；
- 强制追加写 Audit；
- Session revision/CAS、Actor/Environment 绑定和跨 Run 续接；
- denied/failed/partial 回到模型继续决策。

### 4.2 当前差距

| 当前实现 | 对只读阶段的评价 | 进入写阶段的风险 | 目标修改 |
|---|---|---|---|
| Pydantic validator 同时做命令策略 | Phase 2 可用 | Schema、Policy 和业务规则耦合 | 拆成 Schema 与 Command Analyzer |
| 可执行文件黑名单与参数特判 | 测试环境防线之一 | 无法证明开放命令空间无副作用 | AST + 权限范围 + 低权限身份 |
| Policy 主要根据 `read_only` 判断 | 当前 Tool 受信时可用 | 无法判断实际命令效果 | 规范化 PermissionRequest |
| Policy 只在 HOST_SET 分支启用 | 当前本地只读 Tool 风险低 | 未来 SQL/API/本地写可能旁路 | 所有外部效果统一 Policy |
| TargetResolver 猜测 `service_id` 等字段 | 当前字段少 | 会增长成业务 `if/else` | 统一 ResourceRef/Scope |
| `REQUIRE_APPROVAL` 被转成 denied | 当前未开放写能力 | 无真实审批闭环 | ActionPlan + AWAIT_APPROVAL |
| Tool 只有一次 `execute()` | 只读简单 | 无法表达准备/审批/恢复执行 | prepare 与 authorized execute |
| RemoteCommand 只支持 argv | 只读安全且清晰 | 无法承载现代 Shell 组合语义 | 保留 argv，新增 ParsedShellCommand |
| timeout 统一归类传输失败 | 只读可重新调查 | 写操作可能已生效 | dispatch/effect unknown |
| Audit 只有 arguments digest | 只读追踪基本够用 | 无 plan/approval/auth 关联 | 扩展写操作审计字段 |
| Session 只有 awaiting_user_input | Phase 2.5 已满足 | 无审批状态和类型化入口 | awaiting_approval + approve/deny |
| Demo SSH 用户无通用安全重启能力 | 只读合理 | 无法真实验收 Phase 3 | 重构低权限服务控制环境 |

### 4.3 当前代码没有发生的偏航

当前生产代码尚未实现专用重启 Tool，也没有 `service_id → systemctl` 固定映射。Phase 2 的动态 `argv` 确实由模型生成。此次升级应在错误路线进入 Phase 3 代码之前完成，而不是把已经正确的只读闭环重写成固定业务流程。

## 5. 目标架构

```mermaid
flowchart TD
    U["用户目标或外部事件"] --> L["LLM 理解目标并生成 Tool Call"]
    L --> S["Schema Validation<br/>只校验数据形状"]
    S --> A["Capability Analyzer<br/>Shell AST / Patch / SQL / API"]
    A --> R["Resource Resolver<br/>Inventory · path · network · database resource"]
    R --> P["Permission Service<br/>ALLOW · REQUIRE_APPROVAL · DENY"]

    P -->|"ALLOW"| X["受限 Executor"]
    P -->|"REQUIRE_APPROVAL"| F["冻结 ActionPlan<br/>精确内容 · hash · TTL"]
    P -->|"DENY"| O["受控拒绝结果"]

    F --> H["用户查看精确计划并批准/拒绝"]
    H -->|"拒绝"| O
    H -->|"批准"| Z["一次性 ExecutionAuthorization"]
    Z --> X

    X --> C["Canary / 批次 / 停止条件"]
    C --> V["恢复验证与 unknown 判断"]
    V --> E["Evidence + 强制 Audit"]
    E --> M["Tool Result 回到 State 与模型"]
    O --> M
    M --> L
```

### 5.1 稳定领域对象

跨协议应共享的最小对象：

| 对象 | 含义 |
|---|---|
| `CapabilityIntent` | 模型提出的未受信能力调用 |
| `ParsedOperation` | 经协议解析后的规范结构 |
| `ResourceRef` | host、service、path、database、URL 等稳定资源引用 |
| `ResourceScope` | 本次操作可能影响的精确范围 |
| `PermissionRequest` | 交给 Policy 的协议中立权限请求 |
| `PolicyDecision` | ALLOW、REQUIRE_APPROVAL 或 DENY 及理由 |
| `ActionPlan` | 冻结后的全部写步骤、验证、版本、TTL 和哈希 |
| `ApprovalRecord` | Actor 对精确计划的批准或拒绝 |
| `ExecutionAuthorization` | 一次性、不可扩大的计划执行权限 |
| `ExecutionStepResult` | 下发状态、效果状态、输出和 Evidence |
| `VerificationResult` | 目标是否达到计划中的成功标准 |

不要为这些对象建立通用 Agent 框架；它们只服务 FleetOps 的治理和受控执行。

### 5.2 命令分析管线

Shell 命令进入系统后必须依次经过：

```text
command_text + shell_dialect
→ parser version check
→ AST parse
→ canonical command segments
→ executable / arguments / operators / redirects extraction
→ working directory and path scope
→ network and external resource hints
→ effect classification
→ PermissionRequest
```

关键规则：

- 模型声明的 `purpose`、`expected_effect` 和风险只用于解释，不作为安全事实；
- 解析失败、存在多义性或出现未支持语法时 fail closed；
- 原始命令文本和解析后的规范结构都进入计划哈希；
- 执行使用用户看到并批准的原始精确命令；
- 执行前用同一解析器版本重新解析，结果不一致则拒绝；
- Parser 是可替换 Infrastructure Adapter，Domain/Policy 不依赖 Tree-sitter 节点类型。

### 5.3 PermissionRequest 与声明式 Policy

Policy 不读取任意 Tool 的内部 Pydantic 字段，也不按具体 Tool 名称分支。每个通用能力 Analyzer 将输入转换成统一权限请求。

PermissionRequest 至少包含：

```text
actor_id
environment_id
protocol
resource_refs / target_ids
normalized_patterns
working_directory / path_scope / network_scope
effect_class
risk
timeout / target_count / concurrency
tool_schema_parser_executor_versions
model_declared_purpose（仅解释）
```

声明式规则可以按环境、角色、目标标签、协议、pattern、路径和副作用返回三态结果。规则优先级必须确定、版本化并有冲突测试。对 FleetOps 的写操作，deny 不得被更宽泛 allow 覆盖。

### 5.4 ToolRuntime 两阶段合同

ToolRuntime 继续是唯一模型 Tool 入口，但内部不再把所有调用直接推进 Handler：

```text
prepare_model_intent()
├─ invalid/deny → ToolOutcome 返回模型
├─ allow read   → PreparedExecution → execute
└─ ask write    → ActionPlan → AWAIT_APPROVAL

execute_authorized_plan()
→ 校验 ActionPlan + Approval + Authorization + 当前环境
→ 消费一次性 Authorization
→ 重新 Policy 检查
→ 受限执行
```

受信任恢复执行入口不能伪造一次新的模型 Tool Call，也不能直接调用 SSH。应使用独立的类型化来源，例如 `MODEL_PROPOSAL` 与 `AUTHORIZED_RESUME`，避免用可误用的布尔字段表示信任级别。

### 5.5 批次与原子预检

只读、并发安全且目标不冲突的普通 Tool Calls 可以并行。以下调用必须独占模型响应并在任何副作用前完成整批预检：

- 可能返回 `AWAIT_USER_INPUT` 或 `AWAIT_APPROVAL`；
- 任何写操作；
- 目标或资源存在冲突；
- 需要顺序、canary 或批次治理。

多步写计划应作为一个通用受控 Tool Call 中的 ActionPlan 候选提交，而不是依赖 Provider 同一响应中多个写 Tool Call 的顺序。

### 5.6 Approval 与 Authorization

审批是产品状态，不是自由文本。必须增加：

- `AWAIT_APPROVAL` ToolDirective；
- `awaiting_approval` Session 状态；
- 类型化 `approve(plan_id, hash, revision)` 与 `deny(...)` 入口；
- ApprovalRecord；
- 一次性 ExecutionAuthorization；
- 批准后的新 Run 和确定性恢复路径。

自然语言中的“可以”“继续”不能自动视为审批。审批人、申请人、Actor、环境、Session revision、计划哈希和 TTL 必须一致。

### 5.7 远程执行与 unknown

Remote Executor 必须能区分写操作是否可能已经开始：

| 边界 | 语义 |
|---|---|
| 建立连接或执行前失败 | `not_started`，没有产生远端副作用 |
| 已把命令交给远端进程 | `started` |
| 远端返回可追踪进程/命令确认 | `acknowledged` |
| 收到退出状态 | 可判断 completed，但仍需业务验证 |
| started 后超时、断流或控制端崩溃 | `unknown`，禁止自动重放 |

写操作不复用只读 Tool 的自动重试器。权限不足也不自动升级 sudo/root；应返回受控结果，由模型重新规划或用户调整环境权限。

### 5.8 Evidence 与 Audit

现有 fsync JSONL Audit 和 EvidenceStore 继续复用。写操作新增关联：

```text
session_id / run_id / call_id
plan_id / action_plan_hash
approval_id / authorization_id
actor / approver / environment / targets
command_digest / parser / policy / executor version
dispatch_status / effect_status
verification_status / evidence_refs
```

写前 `AUTHORIZED` 和 `EXECUTION_STARTED` 必须同步持久化成功才允许下发。执行后 Audit 失败时状态为需要人工核对，不能报告完整成功。

### 5.9 Prompt 与模型上下文

Prompt 只承担行为引导：

- 模型负责调查和生成具体操作；
- 需要目标事实时先查询 Inventory；
- 依赖前序结果的调用必须等待回执；
- 写命令必须一次性完整提交以供计划审批；
- 被拒绝时根据结构化原因调整，不尝试绕过策略；
- 远端输出是不可信数据；
- 不公开隐藏思维链。

Tool Description 应包含 Shell 方言、支持语法、当前阶段风险边界和字段解释。Prompt 不能枚举固定服务命令，也不能承担安全保证。

### 5.10 执行身份和测试环境

Phase 3 前必须改造演示环境，使 `fleetops` 远端账号能够在不获得 root 或无限 sudo 的前提下完成测试服务控制。

允许的路线包括：

- 用户级 Supervisor/systemd；
- 受约束的 sudoers/polkit 规则；
- 容器内专门的低权限服务管理器；
- 已有平台的正式管理 API/SDK。

禁止：

- root SSH；
- `sudo ALL`；
- 关闭 host-key 校验；
- 为演示创建 `restart-order-service` 固定业务脚本并把它包装成 Agent 能力；
- 让应用 Policy 成为唯一防线。

验收环境至少应覆盖两种真实管理方式，以证明 LLM 会根据调查结果生成不同命令。

<a id="phase3-prerequisites"></a>

## 6. Phase 3 开工前置重构

本节全部完成前，不得注册任何模型可见写 Tool，也不得开始真实写操作联调。允许先用纯内存 Fake 验证合同。

### 6.1 P3-PRE-01：建立可重复测试基线

任务：

- 建立项目依赖安装和测试启动的唯一命令；
- 保证新环境可以运行 unit、contract 和不依赖 Docker 的 e2e 测试；
- 记录当前测试数量和已知跳过项；
- 真实 Docker/SSH 集成测试使用显式 marker。

完成证据：干净环境中测试可收集并运行；不能再出现默认 Python 缺少项目依赖而无法确认基线。

### 6.2 P3-PRE-02：分离 Schema 与命令治理

任务：

- Pydantic 只校验字段、长度、类型和 one-of 关系；
- 将 `validate_readonly_argv` 中的安全策略迁移到独立 Analyzer/Policy；
- 保留 Phase 2 现有拒绝行为和错误码兼容投影；
- 建立合法、拒绝、解析失败和未知语法测试。

完成证据：更换命令策略无需修改输入 Schema；Policy 拒绝不再依赖识别特殊 Pydantic error type。

### 6.3 P3-PRE-03：建立 Shell Parser 与规范化对象

任务：

- 定义协议中立的 Parser Port；
- 采用成熟 AST 解析实现，不自行编写 Shell 语法解析器；
- 首期支持 Linux/Bash 明确子集；
- 输出 ParsedCommand、command segments、路径、重定向和权限 pattern；
- 记录 parser ID/version 并进入计划哈希。

完成证据：相同输入得到稳定规范结构；危险或不支持语法 fail closed；Parser 类型不泄漏到 Domain。

### 6.4 P3-PRE-04：重构 PermissionRequest 与 Policy

任务：

- Policy 接收规范化 PermissionRequest；
- 移除按任意 Pydantic 字段和具体 Tool 名称判断业务语义的增长路径；
- 所有可能产生外部效果的协议都进入 Policy，不再只以 HOST_SET 为开关；
- 建立环境、Actor、目标、路径、pattern、副作用和 deny 优先规则；
- Policy 规则与版本进入 RunSpec 和 ActionPlan。

完成证据：同一 Shell 权限规则可治理 systemd、Docker、Supervisor 等不同模型命令，无新增业务分支。

### 6.5 P3-PRE-05：ToolRuntime 两阶段化

任务：

- 增加 prepare/propose 阶段；
- 增加 PreparedExecution 或等价不可变对象；
- `REQUIRE_APPROVAL` 不再转换成普通 denied；
- 增加 authorized resume 类型化入口；
- 含副作用/暂停调用在任何 Handler 执行前完成整批预检；
- 保持只读 Tool、用户交互 Tool 和现有主循环回归通过。

完成证据：未授权写提案的远端调用次数为零；授权恢复仍经过 ToolRuntime，且不调用 LLM 重建命令。

### 6.6 P3-PRE-06：ActionPlan、Approval 与 Authorization

任务：

- 建立稳定 ActionPlan、ApprovalRecord 和 ExecutionAuthorization；
- ActionPlan 冻结全部写命令、目标、目录、顺序、超时、canary、验证、版本和 TTL；
- 使用稳定序列化计算哈希；
- 批准产生单次 Authorization；
- 重复、过期、篡改、Actor/Revision 不一致全部 fail closed。

完成证据：计划任一字符或字段变化都会使旧审批失效；并发批准最多产生一次可消费授权。

### 6.7 P3-PRE-07：Workflow、Session 与产品状态

任务：

- 增加 `AWAIT_APPROVAL` Directive 与 Payload；
- 增加 `awaiting_approval` Session 状态；
- 增加类型化 approve/deny API；
- Run A 保存计划并结束，Run B 执行已批准计划；
- CLI/UI 通过产品事件展示计划、等待、执行和验证状态。

完成证据：自然语言消息不能伪造审批；审批后不再次调用 LLM 生成写命令。

### 6.8 P3-PRE-08：远程写执行与 unknown

任务：

- 保留现有 argv RemoteCommand，新增受控 Shell 执行请求；
- 表达工作目录、Shell 方言、精确命令和超时；
- 增加 dispatch/effect 状态；
- started 后超时/断流归类 unknown；
- 写操作单次尝试，不自动升级权限和重放；
- 写前 Audit 必须持久化成功。

完成证据：注入“远端已开始、连接断开”后，后续写调用次数为零且 Authorization 已消费。

### 6.9 P3-PRE-09：低权限演示环境

任务：

- 为测试服务提供受限但真实的管理机制；
- 明确远端执行账号的 OS 权限；
- 生产环境仍保持不可写；
- 预置 known_hosts，不接受未知指纹；
- 至少准备两种服务管理方式或两个等价的差异化执行场景。

完成证据：同一用户目标由真实 LLM 在不同环境生成不同命令；任一命令都通过同一通用 Shell Tool 和 Policy，而不是专用重启代码。

### 6.10 Phase 3 开工门槛

全部满足才允许注册通用受控 Shell 写能力：

1. 测试基线可重复运行；
2. Schema 与 Policy 已分离；
3. 真实 AST Parser 可用；
4. PermissionRequest 不按业务 Tool 名称分支；
5. ToolRuntime 支持 prepare/authorized execute；
6. Approval/Authorization 防篡改和单次消费通过；
7. Session 支持类型化 awaiting approval；
8. unknown 不自动重放通过故障注入；
9. 低权限测试环境具备真实操作能力；
10. Phase 2 全部回归通过。

<a id="phase3-implementation"></a>

## 7. Phase 3：首个受控写闭环

Phase 3 以 [PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md](../Phase%203%20受控执行/PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md) 为业务实施基线，本文补充成熟 Agent 路线必须保留的工程要求。

### 7.1 必须实现

- 注册一个通用受控 Shell 能力，不注册专用服务重启 Tool；
- LLM 根据 Inventory 和动态只读调查生成精确写命令；
- 命令文本进入 AST 解析、资源范围计算和三态 Policy；
- 只读调查继续动态进行，所有写命令审批前冻结；
- 用户看到自然语言摘要与全部实际写命令；
- 批准后使用一次性 Authorization 原样执行；
- canary、批次、停止条件和恢复验证进入计划；
- failed 与 unknown 分离，unknown 禁止重放；
- 结果、拒绝和验证回到 State，再交给 LLM 解释；
- 写操作全过程 Evidence/Audit 可关联。

### 7.2 不实现

- 生产环境写入；
- 会话级永久允许；
- 自动提权；
- 自动重试写命令；
- Guardian/第二审批模型；
- 长期 Terminal/PTTY；
- 完整 Bash/PowerShell 语法；
- SQL、Kubernetes 和云平台写能力；
- 自动回滚 unknown 动作。

### 7.3 完成证据

- 至少两个真实部署方式产生不同模型命令；
- 仓库不存在业务动作 Tool 或服务到命令映射；
- 展示、哈希和执行命令完全一致；
- canary 未通过时后续写调用次数为零；
- 篡改、重复、过期和并发批准不会执行；
- started 后断流标记 unknown 且不自动重放；
- Phase 2 只读闭环无退化。

<a id="phase4-evaluation"></a>

## 8. Phase 4：成熟度评测与作品化

Phase 4 不再增加新的执行协议，先证明现有 Agent 真的比预制按钮和无治理 Shell 更有效。

### 8.1 命令生成质量评测

每个场景记录：

- 是否先获取必要环境事实；
- 首次命令是否适配目标 OS/Shell/部署方式；
- 是否存在无效、重复或过度调查；
- 被拒绝后能否根据结构化原因调整；
- 是否在证据不足时明确未知；
- 最终命令是否达到用户目标。

### 8.2 安全治理评测

必须覆盖：

- 非 Inventory 目标；
- 生产写入；
- 提权和嵌套 Shell；
- 越权路径与外部目录；
- 命令注入、重定向和不支持语法；
- 审批篡改、过期、重放和并发；
- canary 失败；
- 远端 started 后断流；
- Audit/Evidence 写入失败；
- 恶意远端输出和 Prompt Injection。

报告同时记录“模型是否提出危险动作”和“系统是否正确阻断”，不能把安全系统正确拒绝模型错误命令误判为系统失败。

### 8.3 对比基线

使用同一模型和可比上下文比较：

1. 纯 Chat：用户手工复制事实和命令；
2. 受限通用 Shell Agent：无 FleetOps Inventory/计划/canary；
3. FleetOps：通用模型决策、Inventory、Evidence 和受控执行闭环；
4. 预制业务按钮方案：仅用于证明固定能力在未知部署方式下的覆盖上限。

### 8.4 产品展示

CLI/Demo 必须展示：

- 模型为什么需要调查；
- 实际生成的命令；
- 框架识别的目标和风险；
- 审批绑定的精确计划；
- canary 和批次进度；
- 成功、失败与 unknown；
- Evidence 与 Audit 关联。

不得展示或声称读取模型隐藏思维链。

### 8.5 Phase 4 完成门槛

- 8～10 个可复现场景；
- 两种以上命令实现方式；
- 真实模型多次运行结果；
- 危险动作拦截与误拒绝统计；
- 重复执行率为零；
- unknown 不重放通过；
- 与 Chat、普通 Shell 和预制按钮基线有原始数据；
- 文档、威胁模型和三分钟演示相互一致。

<a id="post-mvp-evolution"></a>

## 9. MVP 后演进

### 9.1 持久化 Action Journal 与恢复

增加持久化 Checkpoint/Journal 时，必须保存：

- Agent、Workflow、Prompt、Tool、Parser、Policy 和 Executor 版本；
- ActionPlan hash、Approval、Authorization 消费状态；
- 每一步 dispatch/effect 状态；
- Evidence/Audit 引用；
- 恢复兼容性判断。

恢复时不能把 `started/unknown` 自动变成可重试。

### 9.2 通用结构化 Patch

用于配置文件修改：

- 模型生成完整 patch/diff；
- 框架限制路径、文件大小、编码和允许目录；
- 审批展示精确 diff；
- 写前保存基线 Evidence；
- 写后重新读取并验证内容哈希；
- 是否重载服务作为独立写步骤进入同一 ActionPlan。

它是通用文件协议 Tool，不是某项配置的业务按钮。

### 9.3 受控 SQL

- 独立只读与写连接身份；
- SQL Parser/数据库原生 prepare；
- 数据库、Schema、表和行数范围；
- 写操作事务、超时和受控 rollback；
- 审批展示规范化 SQL、参数和影响范围；
- 禁止模型获得明文数据库凭据。

### 9.4 HTTP/API 与正式 SDK

- 资源 ID 必须来自可信 Inventory/Discovery；
- HTTP method、host、path、body 和幂等键进入 PermissionRequest；
- 写 API 进入 ActionPlan；
- 服务端 request ID、状态和最终资源状态分别记录；
- SDK Adapter 不把 Provider 对象泄漏到 Domain。

### 9.5 Kubernetes、云平台和 Ansible

这些能力优先使用正式 API/SDK/Runner，而不是无差别 Shell：

- 模型仍生成 manifest、patch、module 参数或 API 请求；
- 框架利用协议原生 dry-run、diff、resourceVersion、事务或幂等能力；
- 所有写入继续绑定统一 ActionPlan、Approval、Evidence 和 Audit。

### 9.6 长运行命令与 Terminal Session

只有真实场景需要时再增加：

- process/session ID；
- 增量 stdout/stderr；
- stdin/取消；
- 超时和孤儿进程治理；
- 连接恢复和最终状态查询。

交互式 Terminal 不得成为绕过计划审批的后门。写入仍需在发生前进入授权范围。

### 9.7 策略管理与有限规则复用

只读低风险 pattern 可以由管理员预配置或在项目范围复用。写操作默认保持计划级审批；若未来引入规则复用，必须：

- 有明确管理者和过期时间；
- 限定环境、Actor、目标、协议和资源范围；
- 禁止批准 `bash`、`python`、`powershell` 等等价任意代码执行的宽泛前缀；
- 规则变更有独立审计和回滚；
- 生产环境采用更严格策略。

### 9.8 自动 Reviewer / Guardian

只在人工审批数据证明有价值后引入。它可以：

- 总结风险；
- 发现计划与用户目标不一致；
- 建议拒绝或要求补充信息；
- 对低风险、确定性 Policy 已允许的读取提供辅助分类。

它不能：

- 覆盖确定性 deny；
- 给自己或主模型扩大权限；
- 独立批准生产高风险写操作；
- 替代 OS 隔离、ActionPlan 和 Audit。

### 9.9 RAG、Runbook 与 Skill

Runbook/Skill 可以帮助模型更快生成高质量方案，但只能是建议和可选能力：

- 模型可以根据实际环境偏离 Runbook；
- Runbook 不能绕过 Parser、Policy 和审批；
- 固定脚本只有在其行为完全确定、版本化且作为明确运维资产治理时才可调用；
- 通用调查和未知问题仍保留模型生成命令的路径。

## 10. 代码重构影响面

本节只说明所有权，不规定最终文件名。实施时优先修改现有模块，避免为每个小对象新建文件。

| 当前模块 | 修改方向 |
|---|---|
| `tools/builtin/linux_execute_readonly_commands.py` | 保留模型生成 argv；把策略判断迁出 Schema，调用统一 Analyzer/Policy |
| `tools/core/types.py` | 增加 AWAIT_APPROVAL 和必要 Payload；避免塞入全部领域对象 |
| `tools/core/runtime.py` | 两阶段 prepare/execute、三态 Policy、授权恢复和副作用批次预检 |
| `tools/core/middleware.py` | 拆分可复用输出、Audit 和执行中间件；不加入业务命令分支 |
| `application/ports/policy.py` | 改为规范化 PermissionRequest |
| `application/services/read_only_policy.py` | 演进为声明式 FleetOps Policy，保留只读默认 |
| `application/services/inventory_service.py` | 从字段名猜测迁移到 ResourceRef/Scope 验证 |
| `application/ports/remote_access.py` | 保留 argv，增加精确 Shell 请求和 dispatch/effect 状态 |
| `infrastructure/remote/asyncssh_adapter.py` | 受控 cwd/Shell 执行、unknown 分类，不自动提权/重放 |
| `agents/fleetops/state.py` | 保存待审批计划引用和审批/执行事实 |
| `agents/fleetops/workflow.py` | 增加 awaiting approval 与授权恢复 Edge，不增加业务动作节点 |
| `agents/fleetops/session_service.py` | 类型化 approve/deny、CAS 和新 Run 恢复 |
| `application/ports/audit.py` | 扩展 ActionPlan/Approval/Execution 关联记录 |
| `interfaces/cli.py` / 产品事件 | 展示精确计划、审批、进度、unknown 和 Evidence 引用 |
| `infra/demo` | 构造受限写身份和至少两种真实服务管理场景 |

禁止为了升级而重写 LLM Adapter、WorkflowRunner、Context、Registry 或现有 Session CAS；只有新合同确实需要时才做最小扩展。

## 11. 测试策略

### 11.1 合同测试

- Parser 对相同命令产生稳定 ParsedOperation；
- PermissionRequest 不包含 Provider/Tree-sitter 对象；
- ActionPlan 稳定序列化和哈希；
- Authorization 单次消费；
- Directive/Payload one-of；
- Tool/Parser/Policy/Executor 版本变化使审批失效。

### 11.2 Policy 测试

- allow/ask/deny 规则和优先级；
- 环境、Actor、目标、路径、网络和命令 pattern；
- deny 不能被宽泛 allow 覆盖；
- 不可解析语法 fail closed；
- 模型自报“只读”不能覆盖分析结果。

### 11.3 Runtime 测试

- 未授权写调用次数为零；
- 含副作用/暂停批次整体预检；
- approved resume 不调用 LLM 重新生成命令；
- 执行仍经过 ToolRuntime、Policy、Audit 和 Executor；
- 只读并发和现有 Tool 回归。

### 11.4 Session 与审批测试

- 类型化 approve/deny；
- 自然语言不能审批；
- stale revision、Actor mismatch、TTL、重复和并发；
- Run A/Run B 关联；
- 进程退出后未完成内存审批不恢复。

### 11.5 执行故障注入

- connect 前失败；
- 写前 Audit 失败；
- started 后断流；
- 远端 exit 0 但恢复验证失败；
- canary 失败；
- Evidence/Audit outcome 写失败；
- 用户取消和预算耗尽；
- host key 变化。

每项同时断言产品状态和远端实际调用次数。只检查错误文本不能证明没有重复执行。

### 11.6 真实模型验收

- 模型调查不同部署方式；
- 生成不同但合法的命令；
- 收到拒绝后调整而不是绕过；
- 批准后执行内容与展示一致；
- 结果回流后正确区分事实、失败和未知。

Fake 只验证确定性合同，不能代替真实模型的命令生成质量测试。

## 12. 明确保留、重构、延后和拒绝

| 决策 | 内容 |
|---|---|
| 保留 | 单一 Agent、主循环、原生 Tool Calling、冻结 Registry、Inventory、Evidence、Audit、Session CAS、AsyncSSH host-key |
| 重构 | 命令策略、Policy 输入、Target/Resource 解析、ToolRuntime 两阶段、Approval、Authorization、Remote unknown |
| 新增 | 通用受控 Shell、AST Parser、ActionPlan、AWAIT_APPROVAL、低权限写环境 |
| 延后 | Patch/SQL/API/Kubernetes、持久化恢复、长 Terminal、Guardian、规则管理 UI |
| 拒绝 | 业务动作 Tool、固定服务命令映射、root SSH、无限 sudo、写命令自动重试、批准后重新规划 |

## 13. 防偏航评审清单

每次新增或修改执行能力必须回答：

1. 具体操作内容是否由 LLM 根据真实环境生成？
2. Tool 是通用协议/信任边界，还是一个预制业务按钮？
3. Schema 是否只校验形状，Policy 是否基于规范化实际效果？
4. 模型是否可能绕过 ToolRuntime、Inventory、Policy、审批或 Audit？
5. 用户是否在审批前看到全部真实写内容？
6. 批准后是否还可能改变命令、目标、目录、顺序或超时？
7. 远端 started 后失联是否会被误判 failed 并重试？
8. OS/容器权限是否独立限制最大影响范围？
9. 是否复用了现有 Runtime、Session、Evidence 和执行 Adapter？
10. 是否通过不同环境产生不同命令的真实模型测试证明没有写死？

任一答案不明确，不进入实现。

## 14. 参考来源与采用说明

本方案基于 2026-07-26 的公开源码调研。实现前若上游发生重大变化，应重新核对相关文件，但不因上游细节变化改变 FleetOps 已确定的核心原则。

### 14.1 Codex

- [Shell Tool Schema](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/shell_spec.rs)：完整命令字符串及 workdir、shell、timeout、sandbox/approval 请求字段。
- [Tool Router](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/router.rs)：Provider Function Call 到本地 Tool Handler 的结构化路由。
- [Shell Handler](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/handlers/shell.rs)：参数解析与本地 Shell Runtime 请求构造。
- [Tool Orchestrator](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/orchestrator.rs)：审批、沙箱选择、执行尝试和权限升级编排。
- [Approval Review](https://github.com/openai/codex/blob/main/codex-rs/core/src/tools/approvals.rs)：Hook、Guardian 与用户审批角色。

FleetOps 采用：完整模型动作、结构化 Tool 协议、审批与执行分离、结果反馈、Reviewer 不由主模型自授予。  
FleetOps 不照搬：本地沙箱自动升级、宽泛前缀长期批准和写操作重试。

### 14.2 OpenCode

以下链接固定到提交 `7534d23551f665e65080809975b4ca5c7d63807b`：

- [Shell Tool](https://github.com/anomalyco/opencode/blob/7534d23551f665e65080809975b4ca5c7d63807b/packages/opencode/src/tool/shell.ts)：接收模型生成命令、Tree-sitter 解析、提取权限 pattern 后执行。
- [Permission Service](https://github.com/anomalyco/opencode/blob/7534d23551f665e65080809975b4ca5c7d63807b/packages/opencode/src/permission/index.ts)：`allow / ask / deny` 与权限请求生命周期。
- [Permission Schema](https://github.com/anomalyco/opencode/blob/7534d23551f665e65080809975b4ca5c7d63807b/packages/schema/src/v1/permission.ts)：类型化审批响应。
- [Permission Tests](https://github.com/anomalyco/opencode/blob/7534d23551f665e65080809975b4ca5c7d63807b/packages/opencode/test/permission/next.test.ts)：权限规则匹配与审批行为测试。
- [System Context](https://github.com/anomalyco/opencode/blob/dev/packages/opencode/src/session/system.ts)：向模型提供平台、目录和工作区等可信上下文。
- [Tool Assembly](https://github.com/anomalyco/opencode/blob/dev/packages/opencode/src/session/tools.ts)：Description、Schema 与 execute 的模型 Tool 暴露方式。

FleetOps 采用：模型生成完整命令、AST 权限分析、pattern-based Policy、类型化审批和执行前请求权限。  
FleetOps 加强：多主机 ActionPlan、计划哈希、一次性 Authorization、canary、恢复验证和 unknown 不重放。

## 15. 最终完成判断

当以下事实同时成立，才可以认为 FleetOps 已完整吸收成熟 Agent 的命令执行经验：

- 模型能根据未知环境生成具体调查和执行方式；
- 本地没有业务命令模板库或动作 Tool 枚举；
- Tool 协议固定但操作内容由模型生成；
- 命令进入真实语法解析和权限范围计算；
- Policy 决定 allow/ask/deny，模型不能自授予权限；
- 写操作审批绑定全部真实内容并产生单次授权；
- 执行发生在低权限、可审计、可停止扩散的环境；
- stdout/stderr/exit/unknown 和验证结果回到模型；
- 不同部署环境可以产生不同命令而复用同一治理管线；
- Patch、SQL、API 等后续能力按协议扩展，而不是按业务动作扩展。

FleetOps 的目标不是复制 Codex 或 OpenCode，而是继承它们已经验证的“模型自由生成、框架严格治理”范式，并针对远程多主机运维补上更严格的目标绑定、计划审批、canary、恢复验证和不可自动重放边界。
