# Phase 5 逐文件实施与迁移计划

> 文档状态：已实施 / Batch 0～8 与 C1～C6 已完成
>
> 编制日期：2026-08-08 / Asia/Shanghai
>
> 阶段定义：Phase 5 产品走向纠偏
>
> 上位合同：[PHASE5_PRODUCT_DECISIONS_AND_ARCHITECTURE_CONVERGENCE_20260807.md](PHASE5_PRODUCT_DECISIONS_AND_ARCHITECTURE_CONVERGENCE_20260807.md)、[FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)
>
> OpenCode 参考基线：固定提交 [`bc2d3df05f882dcc3291208e69881e625fd55c31`](https://github.com/anomalyco/opencode/tree/bc2d3df05f882dcc3291208e69881e625fd55c31)
>
> 本文用途：记录已经完成的逐文件迁移、验证门禁和删除条件。历史批次顺序继续用于审计实现依据，不授权清理当前工作区的用户文件、临时产物或未提交修改。

## 1. 实施结论

Phase 5 已按下列顺序完成，没有采用一次性重写。实施先建立新的权威事实，再逐批迁移消费者，最后删除旧事实和兼容路径：

```text
冻结行为合同
  -> 通用 Runtime 解耦
  -> SQLite Session/Run/Message/ToolCall 持久事实
  -> Plan/Grant 持久化
  -> TaskPlan 与 Session 授权模式
  -> Artifact、Workspace、文件 Tool、项目指令
  -> 机器/凭据、SSH、SFTP
  -> WebFetch
  -> 服务拆分、上下文与事件投影收敛
  -> 通用任务验收、删除旧路径
```

实施后的产品内核不是“运维工作流套壳”，而是一个可以直接回答、规划、调用本地与远程能力并验证目标的单 Agent。SSH、多机器、精确审批、审计和 Evidence/Artifact 是同一主循环上的增强能力。

本计划采用以下工程约束：

1. 不建设 GUI、LSP、多 Agent、插件、MCP、Skills 市场、Session fork/revert 或分布式队列的空框架。
2. 每个新增生产文件必须对应本文已确认的状态所有权或真实验收场景。
3. 不长期双写 Session、Message、ToolCall、授权或输出；迁移批次内允许短暂适配，批次出口必须删掉旧消费者。
4. 不因当前实现已经存在而保留错误边界。需要改变公共接口时，在同一批次修改全部仓库内消费者和测试。
5. 重构前后先跑同一组特征测试；行为变化必须由 Phase 5 产品合同明确授权。
6. 不用“代码更少”替代可维护性。抽象必须拥有独立状态、失败语义、事务边界或真实替换点。
7. 所有持久运行数据写入项目外应用数据目录；仓库只保留脱敏 fixture、Schema 和测试数据。

## 2. 当前基线与必须纠正的问题

截至 2026-08-08，当前源码的关键事实如下：

| 当前位置 | 当前责任 | Phase 5 问题 |
|---|---|---|
| `fleetops/agent_runtime/runtime.py`、`workflow/node.py` | 通用工作流运行与节点上下文 | 直接导入具体 `ToolRuntime`，通用层反向依赖产品实现 |
| `fleetops/tools/core/runtime.py` | Tool 校验、目标解析、Policy、计划、审批、执行、终态、Audit/Evidence | 1,121 行且拥有多个相互独立的状态生命周期 |
| `fleetops/agents/fleetops/session_service.py` | Session 命令、CAS、Run、审批、恢复、审计、资源 | 1,024 行，Session 聚合与运行编排混在一起 |
| `fleetops/agents/fleetops/state.py` | 模型历史、Tool attempt、审批与响应 | `ToolAttemptRecord` 是内存派生记录，不是可恢复的 ToolCall 权威事实 |
| `application/ports/session_repository.py`、`infrastructure/session/in_memory.py` | Session Repository | 唯一实现是内存；重启后不可恢复 |
| `application/services/permission_service.py` | 命令解析、effect 分析、请求构造、Policy | 中央模块随新 Tool 和新命令持续膨胀；非 `test` 写入被硬拒绝 |
| `domain/inventory.py`、`asyncssh_adapter.py` | 全局 SSH 身份与连接 | 强制 identity file/known_hosts；不能保存每台机器的密码凭据引用 |
| `application/ports/evidence.py`、`file_evidence.py` | Tool 完整输出保存 | 只覆盖部分输出，尚未形成统一 Artifact 服务 |
| `agents/fleetops/context.py` 与 `context/selector.py`/`truncator.py` | 历史选择与截断 | 生产路径和通用组件存在两套规则，后者主要由测试直接消费 |
| `console/cli.py`、`console/session.py` | 应用装配和交互 | CLI 直接装配具体应用；无法恢复 Session，也没有默认/全自动模式选择和计划讨论状态 |

这些问题不能通过继续向原文件添加条件分支解决。Phase 5 必须改变状态归属和依赖方向。

## 3. 目标架构与依赖方向

```mermaid
flowchart TD
    UI["Console / future GUI"] --> APP["FleetOps application facade"]
    APP --> SESSION["Session command service"]
    SESSION --> RUN["Run coordinator"]
    RUN --> AGENT["FleetOps Agent workflow"]
    AGENT --> RUNTIME["Generic AgentRuntime"]
    AGENT --> TOOLS["FleetOps ToolRuntime facade"]
    TOOLS --> PREP["Preparation + effect analysis"]
    TOOLS --> PERM["TaskPlan + permission + authorization"]
    TOOLS --> EXEC["Tool executor"]
    TOOLS --> CALLS["ToolCall transition port"]
    SESSION --> STORE["SQLite SessionStore"]
    RUN --> STORE
    CALLS --> STORE
    EXEC --> WORKSPACE["Workspace port"]
    EXEC --> REMOTE["SSH/SFTP port"]
    EXEC --> WEB["WebFetch port"]
    EXEC --> ARTIFACT["Artifact store"]
    STORE --> PROJ["Product/Audit/Transcript projections"]
    CALLS --> PROJ
```

最终依赖规则：

- `agent_runtime` 不导入 `agents`、`application`、`infrastructure` 或 `tools`。
- `FleetOpsAgent` 组合通用 Runtime 与 FleetOps Tool facade；Tool 调用器注入 `InvokeToolNode`，不放入通用 `NodeContext`。
- Session 事实层持有 Session、Run、Message 和 ToolCall；ToolRuntime 只通过窄端口创建、推进和结算 ToolCall，不拥有第二份调用状态。
- Session 持有模式、范围、TaskPlan、消息和生命周期；Run 冻结本次模型与运行快照；ToolCall 持有一次调用从提出到终态的唯一事实。
- Policy 只判断请求是否符合规则；审批、一次性授权、Session `always` 和全自动范围由 Permission Service 编排。
- Adapter 在执行边界解析凭据；模型、聊天、Audit、Transcript 和 Artifact 元数据只接触 `credential_ref`。
- RuntimeEvent、ProductEvent、Audit、Transcript 和模型消息是权威记录的不同投影，不互相作为恢复来源。

## 4. 权威对象与状态机

### 4.1 TaskPlan 与 ActionPlan 的边界

Phase 5 必须保留两个层级，但不得混为两个互相竞争的计划事实：

| 对象 | 粒度 | 用途 | 权威范围 |
|---|---|---|---|
| `TaskPlan` | 整个用户目标 | 展示目标、拟改文件、机器、步骤、具体已知命令和验证方式；用户批准、讨论或拒绝 | 决定 Session 从 Plan 进入 Execute；不能直接授权任意命令 |
| `ActionPlan` | 一次具体副作用 Tool 调用 | 冻结 Tool、参数、目标、解析结果、Policy snapshot 和 hash | 精确一次授权与执行一致性 |

`TaskPlan` 批准表示“可以按此方案开始”。默认模式中，高风险或无法可靠分类的具体步骤仍需在计划页提前选择；执行时生成的 `ActionPlan` 必须同时匹配已批准 `TaskPlan` 与具体步骤决定。文件编辑可按已声明文件范围和目的批准，不要求计划阶段提前生成完整补丁；真实补丁和 diff 在执行后形成。

新增 `fleetops_present_plan` 是 Plan 状态唯一的结构化提交入口。它只持久化 `TaskPlan` 并返回等待计划决定，不执行副作用。普通问答不强制创建 TaskPlan；高度自动化 Session 可以生成 TaskPlan 供展示，但不暂停等待批准。

### 4.2 Session 状态

`SessionStatus` 表示生命周期，`SessionPhase` 表示当前交互阶段，二者分开：

```text
SessionStatus: open | running | closed | expired | failed

SessionPhase:
  discussion
  planning
  awaiting_plan_approval
  executing
  awaiting_effect_approval
  verifying
  awaiting_user_input
```

允许的关键迁移：

| 起点 | 事件 | 终点 | 约束 |
|---|---|---|---|
| `discussion` | 执行型目标被接受 | `planning` | 只开放调查与 `fleetops_present_plan` |
| `planning` | TaskPlan 提交 | `awaiting_plan_approval` | 默认模式暂停；全自动模式直接进入执行 |
| `awaiting_plan_approval` | 批准 | `executing` | 冻结 plan revision、范围和步骤决定 |
| `awaiting_plan_approval` | 继续讨论 | `planning` | 旧 revision 标记 superseded，不原地篡改 |
| `awaiting_plan_approval` | 拒绝整份计划 | `closed` | 不执行任何未开始步骤 |
| `executing` | 出现计划外材料变化 | `planning` | 生成新 revision；不得静默追加 |
| `executing` | 需要精确批准 | `awaiting_effect_approval` | 保存原 ToolCall 和 ActionPlan，不重建参数 |
| `awaiting_effect_approval` | 批准/always | `executing` | 继续原冻结调用 |
| `executing` | 进入验收 | `verifying` | 验证命令仍受计划和模式约束 |
| 任意开放阶段 | 用户停止 | `discussion` 或 `closed` | running 调用收口；已完成效果不回滚 |

同一 Session 同时只能有一个 active Run。CAS revision 继续是所有可信交互状态变化的并发门禁。

### 4.3 Run 状态

Run 是一次用户输入、批准恢复或系统恢复所触发的实际运行事实。它不与 Session 生命周期混用：

```text
pending -> running -> completed
                   -> failed
                   -> cancelled
                   -> interrupted
```

每个 Run 必须保存 `run_id`、触发类型、Provider/模型、Agent/Workflow/Prompt/Toolset/Policy 快照、开始/结束时间、终态、取消原因、LLM/Tool 耗时和 token/cost 明细。Session 可以在下一 Run 切换模型，但 running Run 的快照不可改变。一个 Session 同时最多一个 `pending/running` Run，该约束由数据库唯一索引或等价事务约束保证，不能只依赖进程内字典。

OpenCode 把单步模型、时间、token 和 cost 保存在持久 assistant message，并从 Message/Part 投影 Session 汇总；FleetOps 已有独立 `run_id`、Run budget 和跨批准恢复语义，因此用显式 `runs` 表承接同类事实更简单，也避免把 Run usage 塞回 Session 聚合字段后无法追溯。

### 4.4 ToolCall 状态

唯一 ToolCall 状态机为：

```text
pending -> running -> completed
                  -> error
                  -> interrupted
                  -> unknown
pending -> error | interrupted
```

规则：

1. `pending` 在模型 Tool Call 被接受时创建，早于权限判断和执行。
2. 接受 assistant response 时先分配 FleetOps 稳定 `message_id`；同一事务写入 Message 和由 `message_id + provider call_id` 标识的 ToolCall。当前 `LLMMessage` 没有持久 ID，不能先写孤立 ToolCall 再在后续批次补来源。
3. ToolCall 是 Session-owned Tool Part，记录稳定 `part_id`；`fleetops/tools` 只依赖状态迁移端口，不定义或持久化权威记录。
4. `running` 只在真正进入 handler/transport 前写入，并记录 operation identity。
5. 每条调用恰好一个终态；终态更新使用期望状态 CAS。
6. Provider 消息、CLI、ProductEvent、Audit 和 Transcript 都从同一记录投影。
7. 进程退出时，未 dispatch 的调用转 `interrupted`；已 dispatch 且外部效果无法证明的写调用转 `unknown`，绝不自动重放。
8. `ToolAttemptRecord`、局部事件和 Transcript 不再作为调用终态来源。

OpenCode 依据是 [`tool/tool.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts#L36-L46) 的 `sessionID/messageID/callID/abort` 上下文、[`session/processor.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L123-L205) 的 Session Tool Part 推进和 [`cleanup`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L539-L597) 的中断收口。FleetOps 在此基础上增加 `unknown`，用于远程写入或外部效果已 dispatch 但结果不可证明的场景。

### 4.5 授权优先级

一次调用通过输入和范围校验后，按以下顺序决定：

```text
高度自动化且在冻结范围内 -> allow
精确一次 ExecutionAuthorization 命中 -> allow 并 consume
Session reusable grant 命中 -> allow
Policy 明确低风险且已在 TaskPlan 内 -> allow
其他副作用/未知效果 -> ask
范围外或输入不完整 -> deny/return to plan
```

结构化 `always` 规则至少绑定：

`tool_name + operation_family/file_scope + workspace_root + machine_ids + identity_refs + effect_class + scope_revision + machine_config_revision + source_plan_id`

OpenCode [`permission/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/permission/index.ts#L67-L166) 的 `pending/deferred/once/always/reject` 用于参考请求生命周期；不得复制裸 wildcard `approved` 数组。

## 5. 持久化 Schema

### 5.1 技术路线

Phase 5 使用 Python 标准库 `sqlite3`，不引入 ORM。单机单用户场景采用一个项目外 SQLite 文件，开启 foreign keys、WAL 和 busy timeout；异步调用通过专用 repository 锁与 `asyncio.to_thread` 隔离阻塞操作。每次 Session CAS、Run claim/终态、Message/ToolCall 追加、计划变化、授权消费和 ToolCall 终态更新都在显式事务中完成。

选择 SQLite 的原因：

- 当前没有多进程写入、团队共享或远程数据库需求；
- 需要跨进程恢复、唯一约束、事务和可检查迁移版本，JSONL 不足以承担这些要求；
- 标准库已经满足当前规模，避免为单用户第一版引入 ORM、连接池和数据库服务。

### 5.2 表与不可变量

| 表 | 关键字段 | 不可变量 |
|---|---|---|
| `schema_meta` | `version`, `applied_at` | 启动只接受已知版本；迁移事务失败则不启动 |
| `sessions` | `session_id`, actor、当前默认模型选择、`status`, `phase`, `mode`, `workspace_root`, machine scope JSON, `scope_revision`, `config_revision`, `revision`, timestamps、由 Run 汇总的 usage | `revision >= 1`；默认新 Session 为 `approval_required`；一个主工作区；Session 汇总不替代 Run 明细 |
| `runs` | `run_id`, `session_id`, trigger、Provider/model/agent/workflow/prompt/toolset/policy snapshot, status, started/completed_at, cancel reason, input/output/cached tokens、LLM/Tool 耗时、可选 cost | Run 开始后快照不可变；每 Session 最多一个 `pending/running` Run；终态只写一次 |
| `messages` | `message_id`, `session_id`, `run_id`, `sequence`, role, kind、content/protocol JSON、compaction coverage/tail refs, created_at | FleetOps 在接收用户输入或 assistant response 时先分配稳定 ID；`(session_id, sequence)` 唯一；Tool Call/Result 保持配对；压缩摘要追加而不覆盖原消息 |
| `task_plans` | `plan_id`, `session_id`, `revision`, `status`, plan JSON/hash, created/decided_at | `(session_id, revision)` 唯一；批准后内容不可变 |
| `action_plans` | 现有 ActionPlan 字段与 JSON/hash、`source_tool_call_key`, status | hash 与冻结对象一致；只属于一个 ToolCall |
| `authorizations` | authorization/approval/plan IDs, subject digest, max/used count, expiry | 一次性授权原子 consume；不可重复执行 |
| `reusable_grants` | `grant_id`, session/tool/family/path/machine/identity/effect/scope/config revisions, status, audit refs | 不跨 Session；revision 变化或撤销后失效 |
| `tool_calls` | `part_id`, source/operation identity、tool、arguments JSON/digest、status、dispatch/effect、result/error/artifact refs、timestamps、record revision | ToolCall 是 Message 的类型化 Part；`(session_id, source_message_id, source_call_id)` 唯一；终态只写一次 |
| `artifacts` | `artifact_id`, session/run/tool correlation, media type, byte/line count, sha256, relative storage key, redaction class, created_at | 数据文件项目外；DB 不保存秘密明文 |

`tool_calls` 的最小身份字段：

- 来源身份：`part_id`、`session_id`、`source_run_id`、`source_message_id`、`source_call_id`；
- 操作身份：`operation_run_id`、`operation_call_id`，审批后恢复执行时重新生成；
- 关联身份：`task_plan_id/revision`、`action_plan_id/hash`、`approval_id`、`authorization_id`、`grant_id`；
- 结果身份：`artifact_ids`、Audit/Event correlation。

密码、私钥、API key、Cookie 和完整 credential payload 不得进入任何表。机器表只保存 `credential_ref` 和版本；秘密由 Credential Store 单独解析。

首个持久 Schema 必须同时创建 `sessions/runs/messages/tool_calls`，并由一个 Session Store 事务维护外键与唯一约束。禁止先建立无稳定 Message 来源的独立 ToolCall 数据库，也不预建尚无消费者的 Plan/Grant/Artifact 表；这些表在所属批次通过向前迁移加入。

### 5.3 恢复矩阵

| 崩溃前状态 | 恢复结果 | 是否自动重放 |
|---|---|---|
| `pending` 且未授权/未 dispatch | `interrupted`，模型可在新 Run 重新规划 | 否 |
| 本地只读 `running`，可证明子进程未存活 | `interrupted` | 否 |
| 本地写 `running`，dispatch 不明 | `unknown`，先检查工作区 diff | 否 |
| SSH/SFTP 写 `running` 且已 dispatch | `unknown`，先只读调查远端状态 | 否 |
| `completed/error/interrupted/unknown` | 保持原终态 | 否 |
| 等待 TaskPlan/精确审批 | 恢复原冻结对象与决定页面 | 不适用 |
| reusable grant | revision 全部匹配才恢复 | 不适用 |

## 6. 目标生产文件布局

下列是 Phase 5 完成后的新增或明确重构文件。未列出的现有模块默认保持原职责，不因本阶段顺手重排。

```text
fleetops/
  agents/fleetops/
    plan.py                    # TaskPlan、步骤、修订和计划决定
    session_store.py           # FleetOps Session 持久端口与记录
    tool_calls.py              # Session-owned ToolCall Part 与状态迁移
    session_service.py         # 对外 Session 命令 facade
    run_service.py             # Run claim、执行、提交与 CAS
    recovery_service.py        # 启动恢复和 unknown/interrupted 收口
  application/ports/
    artifact.py
    credential_store.py
    workspace.py
    web.py
    remote_access.py           # 扩展 SFTP 合同
  application/services/
    capability_analysis.py
    policy_service.py
    permission_service.py      # 授权决策编排
    action_plan_service.py
    approval_service.py
    change_ledger.py
  context/
    compaction.py
    instructions.py
    projector.py
  domain/
    authorization.py
    inventory.py
    machine.py
  infrastructure/
    credentials/file_store.py
    persistence/file_artifact.py
    session/sqlite.py
    workspace/local_workspace.py
    web/httpx_adapter.py
    remote/asyncssh_adapter.py
  tools/core/
    preparation.py
    execution.py
    audit.py
    runtime.py                 # 薄 facade
  tools/builtin/
    fleetops_present_plan.py
    read_file.py
    list_files.py
    search_text.py
    create_file.py
    edit_file.py
    apply_patch.py
    web_fetch.py
    sftp_upload.py
    sftp_download.py
```

这不是要求一次创建全部文件。每个文件只能在所属批次进入，且该批次必须有直接消费者和测试。

## 7. 分批逐文件实施计划

### Batch 0：冻结行为、Schema 与架构门禁

目标：用可追踪的严格预期失败描述 Phase 5 合同，同时保持默认测试门禁为绿色，不改变生产行为。

| 文件 | 动作 | 具体内容 |
|---|---|---|
| `tests/contract/test_architecture_boundaries.py` | 修改 | 用模块导入图验证 `agent_runtime` 不依赖 `tools/application/agents/infrastructure`；尚未满足的新边界使用带 Batch 编号的 `pytest.mark.xfail(strict=True)`；移除对 builtin 文件集合的硬编码全等判断，改为每个 builtin 独立 factory 与禁止相互导入 |
| `tests/contract/test_phase5_product_contract.py` | 新增 | 锁定 Session 默认模式、单工作区、多机器范围、凭据不可序列化、Plan/Execute 状态、项目外数据根目录，以及稳定 Session/Run/Message/ToolCall 身份；未实现项严格 xfail |
| `tests/acceptance/test_phase5_user_journeys.py` | 新增 | 先声明四条验收旅程：直接问答、本地 Coding、默认审批、混合本地/SFTP/SSH；Batch 0 使用带完成批次的严格 xfail，不允许 `skip`、宽松 xfail 或伪造通过 |
| `tests/fixtures/phase5/` | 新增 | 只放脱敏小型工作区、机器配置和 HTTP fixture；不得放真实密码、Transcript 或大输出 |
| `pyproject.toml` | 修改 | 增加真实 import-linter 合同；测试依赖暂不增加 ORM/数据库包 |

批次出口：默认测试命令全绿，未实现合同只以 `xfail(strict=True)` 出现且每项标明解除批次；单独使用 `pytest --runxfail` 时准确失败在目标行为；没有生产代码变更。某能力实现后必须在同一批次删除对应 xfail，`XPASS(strict)` 视为失败。

### Batch 1：通用 Runtime 解耦

目标：只修正依赖方向，让 `agent_runtime` 不再认识 `ToolRuntime`；本批不改变 Session 持久化或 ToolCall 事实来源。

| 文件 | 动作 | 具体内容 |
|---|---|---|
| `fleetops/agent_runtime/runtime.py` | 修改 | 删除 `ToolRuntime` import 和 `AgentRuntime.tools`；`NodeContext` 只接收 Run/LLM/预算相关依赖 |
| `fleetops/agent_runtime/workflow/node.py` | 修改 | 删除 `tools` 字段与具体类型导入；保持 provider-neutral LLM 调用能力 |
| `fleetops/agents/fleetops/agent.py` | 修改 | 显式持有 FleetOps Tool facade；批准恢复和 ActionPlan 执行从 `agent.tools` 调用 |
| `fleetops/agents/fleetops/workflow.py` | 修改 | 构造 `InvokeToolNode` 时注入 Tool facade，不经通用上下文传递 |
| `fleetops/agents/fleetops/nodes.py` | 修改 | `context.tools.invoke_many` 改为节点构造时注入的 Tool 调用器；本批继续使用现有 `ToolAttemptRecord`，不提前双写新事实 |
| `fleetops/bootstrap/runtime.py` | 修改 | 分别装配 `AgentRuntime` 与 FleetOps Tool facade；`RuntimeBundle` 显式暴露二者 |
| `tests/unit/runtime/test_workflow.py` | 修改 | 证明通用 Runtime 可在没有 FleetOps ToolRuntime 的情况下运行 |

批次出口：Import Linter 证明通用层无反向依赖；全部现有 Tool、审批和 Session 行为保持；Batch 0 对 Runtime 边界的严格 xfail 已删除；没有新增数据库或第二份 ToolCall 事实。

### Batch 2：持久 Session、Run、Message、ToolCall 与恢复

目标：第一个持久化批次一次建立稳定身份主干，用一个事务性 Session Store 替换内存 Repository，使对话、运行和 ToolCall 跨进程恢复；Plan/Grant/Artifact 表等到各自直接消费者进入时再迁移。

| 文件 | 动作 | 具体内容 |
|---|---|---|
| `fleetops/agents/fleetops/session_store.py` | 新增 | 定义 `SessionRecord`、`RunRecord`、稳定 `MessageRecord`、`SessionStatus`、`SessionPhase`、`SessionMode`、细分 token/耗时 usage 及事务性 Store/CAS 端口 |
| `fleetops/agents/fleetops/tool_calls.py` | 新增 | 定义 Session-owned `ToolCallStatus`、`ToolCallRecord(part_id)`、合法迁移和状态更新合同；不包含 UI/Audit 或具体 Tool 逻辑 |
| `fleetops/infrastructure/session/sqlite.py` | 新增 | 首版只创建 `schema_meta/sessions/runs/messages/tool_calls`；一个事务写 assistant Message 与其 ToolCall Parts，唯一约束保证单 active Run、稳定来源和单终态 |
| `fleetops/tools/core/runtime.py` | 修改 | 通过注入的 Session Store/ToolCall transition port 创建和推进记录；不在 Tool 层维护 pending/terminal 第二事实 |
| `fleetops/agents/fleetops/nodes.py` | 修改 | 从 ToolCall 投影读取最近尝试、错误与 directive，不再写独立终态 |
| `fleetops/agents/fleetops/convergence.py` | 修改 | 输入改为最近 ToolCall 投影；重复失败和 doom-loop 不再依赖 `ToolAttemptRecord` |
| `fleetops/agents/fleetops/session_service.py` | 修改 | 只保留 start/submit/plan decision/approval/workspace/mode/close/get 等公开命令和输入校验 |
| `fleetops/agents/fleetops/run_service.py` | 新增 | 迁入数据库 active Run claim、RunContext 创建、冻结 Provider/模型快照、agent 调用、Run 终态、usage 明细/汇总和 CAS 冲突处理 |
| `fleetops/agents/fleetops/recovery_service.py` | 新增 | 启动扫描非终态 ToolCall、执行恢复矩阵、恢复等待页面；不自动重放外部效果 |
| `fleetops/agents/fleetops/session_expiry.py` | 修改 | 通过持久 Store claim 过期 Session；关闭 Session 时撤销 reusable grant 并清理受控资源 |
| `fleetops/agents/fleetops/session_schemas.py` | 修改 | `persistence="sqlite"`、`recoverable_after_restart=True`；暴露 mode/phase/scope revision 和安全存储信息 |
| `fleetops/agents/fleetops/state.py` | 修改 | 删除 `tool_attempts`；Message 从 Store 组装为本 Run 输入，避免状态 JSON 与 messages 表双写 |
| `fleetops/application/ports/session_repository.py` | 删除 | 被产品真实 Session Store 取代，不保留过度泛化的 `Generic[StateT]` facade |
| `fleetops/infrastructure/session/in_memory.py` | 删除 | SQLite 单一路径稳定后删除；测试使用临时 SQLite 文件，不维护第二个行为实现 |
| `fleetops/config/application.py` | 修改 | 新增 `app_data_root/session_db_path/artifact_root/machine_config_path`；运行产物默认项目外 |
| `fleetops/bootstrap/application.py` | 修改 | 注入一个 SQLite Store；应用启动先迁移并恢复，关闭前确定性收口 active calls |
| `fleetops/console/cli.py` | 修改 | 支持列出并恢复已有 Session；启动新 Session 仍默认审批模式 |
| `fleetops/console/transcript.py` | 修改 | Transcript 只做投影/导出，不再被描述为恢复来源 |
| `tests/unit/sessions/test_session_service.py` | 修改 | 改用临时 SQLite，继续覆盖 CAS、actor、过期和关闭语义 |
| `tests/unit/sessions/test_sqlite_session_store.py` | 新增 | 覆盖进程重开、Run 唯一 claim、消息顺序/稳定 ID、assistant Message 与 ToolCall 原子追加、事务回滚、schema version 和并发 CAS |
| `tests/unit/sessions/test_sqlite_tool_calls.py` | 新增 | 覆盖来源唯一键、part ID、合法/非法迁移、并发终态、批准后 operation identity、`interrupted/unknown` 和 Provider 配对投影 |
| `tests/integration/test_session_restart_recovery.py` | 新增 | 模拟程序在 pending/running/approval 状态退出并验证恢复矩阵 |

批次出口：关闭应用并重新构建后，可以恢复 Session、Run、Message 和唯一 ToolCall 终态；同一 Session 不会并发 claim 两个 Run；running 写操作不会被自动重放；`ToolAttemptRecord` 与内存 Session Repository 已删除。等待中的冻结计划在 Batch 3 表进入后完成跨重启恢复。

### Batch 3：TaskPlan、默认审批、全自动与结构化 always

目标：落实 Plan/Execute 状态和三种 Session 级授权路径，删除环境名称写入总开关。

| 文件 | 动作 | 具体内容 |
|---|---|---|
| `fleetops/agents/fleetops/plan.py` | 新增 | `TaskPlan/TaskPlanStep/TaskPlanDecision/PlanDeviation`；稳定 hash、revision 和材料性偏离规则 |
| `fleetops/agents/fleetops/session_store.py` | 修改 | 增加 Plan、ActionPlan、authorization 和 reusable grant 事务合同；决定、consume 与 Session revision 在同一事务提交 |
| `fleetops/infrastructure/session/sqlite.py` | 修改 | 向前迁移新增 `task_plans/action_plans/authorizations/reusable_grants`；不改写已完成 Run/Message/ToolCall |
| `fleetops/tools/builtin/fleetops_present_plan.py` | 新增 | Plan 状态提交结构化计划；默认模式返回等待决定，全自动模式记录后继续 |
| `fleetops/agents/fleetops/prompts.py` | 修改 | 明确普通问答直接回答；执行型任务先调查/提交 TaskPlan；不输出内部思维；计划外变化必须修订 |
| `fleetops/agents/fleetops/workflow.py` | 修改 | 增加可信 Plan/Execute 路由；可用 Tool 集合由 Session phase 冻结，不由模型文字切换 |
| `fleetops/agents/fleetops/session_service.py` | 修改 | 增加批准计划、继续讨论、拒绝并关闭、模式切换、范围扩展和 reusable grant 撤销命令 |
| `fleetops/domain/authorization.py` | 新增 | 定义 Session scope、scope revision、reusable grant 和自动化模式授权对象 |
| `fleetops/application/services/capability_analysis.py` | 新增 | 从原 `permission_service.py` 迁入协议解析与 effect/path/network/process 分类；未知保持 unknown |
| `fleetops/application/services/policy_service.py` | 新增 | 迁入 `FleetOpsPolicy` 和 `CommandPolicyRule`；只做规则判断，不持有批准状态 |
| `fleetops/application/services/permission_service.py` | 修改 | 收敛为授权优先级编排、TaskPlan 匹配、范围校验、ask/always/reject；不维护裸文本白名单 |
| `fleetops/application/services/action_plan_service.py` | 修改 | 继续冻结具体调用；增加 TaskPlan step/revision 关联和材料性偏离验证 |
| `fleetops/application/services/approval_service.py` | 新增 | 从 `action_plan_service.py` 迁出 once 决定、授权签发/consume 和可恢复 pending 请求 |
| `fleetops/application/ports/policy.py` | 修改 | 移除环境类型暗示；effect、范围、身份和 disposition 使用结构化字段 |
| `fleetops/config/application.py` | 修改 | `EnvironmentProfile` 不再限制 `test/staging/production`；environment 只做组织与关联 |
| `fleetops/config/policy.py` | 修改 | 删除 `environment_kind`；规则可按显式 target/effect/actor/scope 配置 |
| `config/policies/demo.yaml` | 修改 | 移除 `environment_kind`，保留 demo 精确规则作为差异化验收 fixture |
| `fleetops/tools/core/types.py` | 修改 | ToolDefinition 增加 operation family/范围描述所需的结构化 metadata，禁止通过 Tool 名称分支推断 |
| `fleetops/console/session.py` | 修改 | 等待计划时允许“批准/继续讨论/拒绝”；拒绝整份计划关闭 Session；允许提前选择高风险步骤、once/always 和撤销规则 |
| `fleetops/console/display.py` | 修改 | 显示 mode、workspace、machine scope、plan revision、材料偏离和 reusable grant；不显示 secret |
| `tests/unit/application/test_permission_service.py` | 修改 | 覆盖三层授权优先级、规则 revision 失效、unknown、范围外和全自动无风险拦截 |
| `tests/unit/agents/test_task_plan.py` | 新增 | 覆盖批准、讨论修订、整份拒绝关闭、单步拒绝回到 Plan、材料性偏离 |
| `tests/unit/sessions/test_sqlite_session_store.py` | 修改 | 覆盖等待计划重开、批准对象不可变、授权原子 consume、grant revision 失效和事务回滚 |
| `tests/unit/console/test_console.py` | 修改 | 覆盖默认/全自动选择、计划讨论和拒绝结束 |

批次出口：默认模式不会在计划批准前执行副作用；全自动模式对冻结范围内命令不因风险暂停；环境名称不再决定是否可写；always 只在结构化范围和当前 Session revision 内有效。

### Batch 4：Artifact、Workspace、文件 Tool 与项目指令

目标：建立最小但完整的 Coding 能力，不用 Shell 冒充文件接口。

| 文件 | 动作 | 具体内容 |
|---|---|---|
| `fleetops/application/ports/artifact.py` | 新增 | 定义文本/二进制 Artifact 写入、读取元数据、按 Session 列出/导出/关联清理合同 |
| `fleetops/infrastructure/persistence/file_artifact.py` | 新增 | 内容寻址保存完整输出；原子写入；记录 sha256、字节/行数、媒体类型和安全级别 |
| `fleetops/infrastructure/session/sqlite.py` | 修改 | 向前迁移新增 `artifacts` 元数据与清理 tombstone，并允许追加带 coverage/tail 引用的 compaction Message；只有直接消费者进入后才创建 |
| `fleetops/agents/fleetops/session_store.py` | 修改 | 增加原子追加成功 compaction Message 和按稳定 message ID 读取覆盖头部/保留尾部的查询；原始 Message/ToolCall 永不被摘要覆盖 |
| `fleetops/application/ports/evidence.py` | 删除 | 所有消费者迁到 Artifact 后删除，不保留双写 |
| `fleetops/infrastructure/persistence/file_evidence.py` | 删除 | 被统一 FileArtifactStore 取代 |
| `fleetops/application/ports/workspace.py` | 新增 | `read/list/search/create/edit/apply_patch/snapshot/diff` 合同；所有路径以 Session root 解析 |
| `fleetops/infrastructure/workspace/local_workspace.py` | 新增 | 防目录穿越/符号链接逃逸；编码/BOM/换行保真；内容 hash 冲突；临时文件原子替换；真实 unified diff |
| `fleetops/tools/builtin/read_file.py` | 新增 | 参考 OpenCode [`read.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/read.ts#L137-L179) 同时按行数和 UTF-8 字节数分页，返回稳定 next offset；图片/PDF 作为只读附件，大内容进入 Artifact |
| `fleetops/tools/builtin/list_files.py` | 新增 | 参考 OpenCode [`glob.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/glob.ts#L38-L61) 的有界 glob/list 与截断提示；稳定排序，不递归泄漏工作区外路径 |
| `fleetops/tools/builtin/search_text.py` | 新增 | 参考 OpenCode [`grep.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/grep.ts#L50-L101) 的结构化 pattern、路径范围、匹配上限和可定位结果；第一版不为可选 ripgrep 维护第二套不一致语义 |
| `fleetops/tools/builtin/create_file.py` | 新增 | 新文件默认 UTF-8；已存在时冲突，除非冻结计划明确允许覆盖 |
| `fleetops/tools/builtin/edit_file.py` | 新增 | 精确文本替换；要求唯一匹配和已读 content hash；保留 BOM/换行 |
| `fleetops/tools/builtin/apply_patch.py` | 新增 | 先复用或移植 OpenCode MIT [`patch/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/patch/index.ts#L185-L365) 的 parse/derive 行为，不重新发明 patch grammar；参考 [`apply_patch.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/apply_patch.ts#L33-L216) 先生成全部新内容、diff 和权限材料，再校验逐文件 hash 并暂存/原子替换；任何预检失败不写文件 |
| `fleetops/application/services/change_ledger.py` | 新增 | 从 Workspace snapshot/真实 diff 和 ToolCall 派生修改文件、增删行和验证状态；不维护手填第二份清单 |
| `fleetops/context/instructions.py` | 新增 | 发现全局与分层 `AGENTS.md`；按实际读写路径补充最近指令；指令不能授予权限 |
| `fleetops/context/compaction.py` | 新增 | 复用 OpenCode“模型上下文减去输出保留量、结构化摘要、保留最近回合”的算法；成功摘要作为 Message 派生事实追加，治理保护集从 Store 确定性注入，失败不改历史 |
| `fleetops/context/projector.py` | 新增 | 统一历史选择、Tool 结果有界投影和 Artifact 指引；长历史只投影最近成功 compaction + 受保护事实 + 最近尾部，完整消息仍在 Store |
| `fleetops/agents/fleetops/context.py` | 修改 | 变为产品上下文组合器，调用唯一 projector 和 instruction resolver，不再自带第二套截断算法 |
| `fleetops/context/selector.py` | 删除 | 生产消费者迁移后删除 |
| `fleetops/context/truncator.py` | 删除 | 逻辑并入唯一 projector 后删除 |
| `fleetops/context/__init__.py` | 修改 | 只导出生产使用的 estimator/compaction/projector/instructions |
| `fleetops/tools/core/dependencies.py` | 修改 | 增加 Workspace、Artifact 和 instruction 所需端口，不注入具体本地 adapter |
| `fleetops/tools/core/types.py` | 修改 | 统一使用 `artifact_refs`/preview 元数据；产品层可继续把相关 Artifact 显示为 Evidence |
| `fleetops/tools/core/middleware.py` | 修改 | 现有 OutputProcessor 改用 Artifact；所有超限原始输出只保存一次，模型投影只保留有界摘要和定位方式；Batch 7 再迁入 `execution.py`/`audit.py` |
| `fleetops/config/agent_tools.py`、`config/agents/fleetops.yaml` | 修改 | 注册计划与六个文件 Tool；Tool registry 仍是受信 allowlist |
| `fleetops/bootstrap/application.py` | 修改 | 装配一个 Session-scoped Workspace 和 FileArtifactStore |
| `fleetops/agents/fleetops/session_service.py` | 修改 | 增加按 Session 统计占用、导出和关联清理命令；清理在 Store 事务与 Artifact 删除清单之间使用可重试 tombstone，禁止留下失效引用 |
| `fleetops/console/session.py` | 修改 | 增加查看占用、导出和清理当前 Session 的交互入口；清理前显示关联消息、计划、Audit 索引和 Artifact 范围并要求显式确认 |
| `tests/unit/infrastructure/test_local_workspace.py` | 新增 | 覆盖编码、BOM、CRLF/LF、symlink、路径逃逸、hash 冲突、原子 patch 和 diff |
| `tests/unit/context/test_instructions.py` | 新增 | 覆盖全局/祖先/子目录 AGENTS、路径就近和指令不授权 |
| `tests/unit/context/test_context.py` | 修改 | 只测试唯一生产 projector；覆盖摘要 + 最近尾部的 Provider 投影和 Tool Call/Result 配对；删除旧 selector/truncator 单测 |
| `tests/unit/context/test_compaction.py` | 新增 | 覆盖模型上限/输出保留量、稳定 coverage/tail、跨重启、摘要失败不改历史，以及计划/审批/unknown/scope/Artifact 保护集不丢失 |
| `tests/unit/context/test_truncator_directions.py` | 删除 | 被 projector 的行为测试取代 |
| `tests/unit/tools/test_file_tools.py` | 新增 | 覆盖完整 Coding 文件流程和 Artifact 截断 |

OpenCode 依据：[`tool/registry.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/registry.ts) 的独立 Tool 注册、[`tool/edit.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/edit.ts) 的精确编辑与 diff、[`patch/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/patch/index.ts#L185-L365) 的 patch 解析/内容推导、[`tool/truncate.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/truncate.ts#L15-L139) 的完整输出另存、[`session/instruction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/instruction.ts#L60-L214) 的分层项目指令，以及 [`session/compaction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts#L188-L354) 的持久压缩边界。

批次出口：Agent 能在临时工作区读取、搜索、创建、编辑和 patch 文件，保留格式并检测并发修改；最终 Change Ledger 来自真实 diff；大输出可继续定位读取；长 Session 经压缩和进程重启后仍保留目标、最近回合与全部治理保护事实。

### Batch 5：机器配置、凭据、SSH 与 SFTP

目标：从“全局 key + known_hosts 的 demo Inventory”迁移到每台机器稳定配置和 Adapter 边界密码解析，并补齐结构化传输。

| 文件 | 动作 | 具体内容 |
|---|---|---|
| `fleetops/domain/machine.py` | 新增 | `MachineRecord`、非敏感摘要、`CredentialRef`、配置 revision；密码字段不提供序列化到模型的方法 |
| `fleetops/domain/inventory.py` | 修改 | Environment/Service topology 与机器连接资料解耦；删除全局 `SSHInventorySettings` 和 known_hosts 路径 |
| `fleetops/application/ports/credential_store.py` | 新增 | 按 credential ref/version 解析 secret 的窄接口；返回 secret wrapper，不返回普通 dict |
| `fleetops/infrastructure/credentials/file_store.py` | 新增 | 项目外敏感文件；第一版允许明文；最佳努力限制当前用户读取；日志只输出 ref/version |
| `fleetops/application/ports/inventory_repository.py` | 修改 | 支持列出/新增/更新机器非敏感配置和 revision；不接收聊天中的密码回显 |
| `fleetops/infrastructure/inventory/yaml_repository.py` | 修改 | 仓库 demo topology 只保存脱敏机器资料；真实用户机器读项目外配置 |
| `infra/demo/inventory/demo.yaml` | 修改 | 移除 identity/known_hosts；demo 凭据通过初始化脚本写入项目外测试配置，文件本身不含 secret |
| `fleetops/application/services/inventory_service.py` | 修改 | 暴露模型安全机器摘要与 Session 选择；冻结地址/端口/用户名/credential revision |
| `fleetops/application/ports/remote_access.py` | 修改 | SSH 连接使用冻结 `MachineConnectionSpec`；增加 `upload/download`、hash、覆盖策略和传输终态 |
| `fleetops/infrastructure/remote/asyncssh_adapter.py` | 修改 | `known_hosts=None`，支持 password/key credential ref；非交互连接；认证/连接/超时分类；复用 SFTP client |
| `fleetops/tools/builtin/sftp_upload.py` | 新增 | 本地 hash、远端目标、覆盖策略、临时上传/rename、unknown 终态和 Artifact/Audit 关联 |
| `fleetops/tools/builtin/sftp_download.py` | 新增 | 远端读取、本地临时文件、hash 校验、原子落位和冲突拒绝 |
| `fleetops/tools/core/dependencies.py` | 修改 | 注入 Machine/credential-safe RemoteAccess；Tool 不直接接触密码 |
| `fleetops/config/application.py` | 修改 | 机器和 credential 文件固定在项目外应用数据目录；删除 known_hosts 配置承诺 |
| `fleetops/bootstrap/application.py` | 修改 | 装配 Credential Store、Machine Repository 和 AsyncSSH；启动时不把 secret 加入 redaction_secrets 以外的可见上下文 |
| `fleetops/console/session.py` | 修改 | 新增机器选择/范围扩展；新增密码通过无回显可信输入写 Credential Store，不进入对话消息 |
| `fleetops/console/display.py` | 修改 | 持续显示“服务器身份未验证”；展示 machine ID/config revision，不展示 password/ref 内部路径 |
| `scripts/demo-init.ps1` | 修改 | 生成 demo 凭据配置和项目外应用数据；不再把 known_hosts 作为运行前置条件 |
| `infra/demo/README.md` | 修改 | 说明测试密码/密钥与真实产品风险；删除防 MITM 承诺 |
| `tests/unit/application/test_inventory_and_remote.py` | 修改 | 覆盖 per-machine 凭据、revision 冻结、host key 不阻断和 secret 不可序列化 |
| `tests/unit/tools/test_sftp_tools.py` | 新增 | 覆盖上传/下载、覆盖冲突、hash、取消和 unknown |
| `tests/integration/test_ssh_fleetops.py` | 修改 | 使用 demo 密码或 key ref；验证命令与 SFTP，同步断言服务器身份未验证元数据 |

批次出口：用户可保存机器并选择到 Session；模型只看到非敏感摘要；密码不进入消息/Transcript/Audit/Artifact；SSH 不因 host key 阻断；SFTP 具有可证明的本地/远端终态。

### Batch 6：只读 WebFetch

目标：为网页读取建立结构化、可限流、可审计的入口，不扩展浏览器和搜索平台。

| 文件 | 动作 | 具体内容 |
|---|---|---|
| `pyproject.toml`、`requirements.txt` | 修改 | 显式增加受版本约束的 `httpx`；不依赖 OpenAI 的传递依赖 |
| `fleetops/application/ports/web.py` | 新增 | URL request/result、重定向链、媒体类型、大小、编码和 timeout 合同 |
| `fleetops/infrastructure/web/httpx_adapter.py` | 新增 | 仅 HTTP/HTTPS；限制重定向、响应字节和超时；流式读取；记录最终 URL；禁止把响应正文解释为授权 |
| `fleetops/tools/builtin/web_fetch.py` | 新增 | 有界文本投影、二进制 Artifact、来源元数据和 typed error |
| `fleetops/tools/core/dependencies.py` | 修改 | 注入 Web port |
| `config/agents/fleetops.yaml` | 修改 | 注册 `web_fetch`；不注册 web search/browser/MCP |
| `fleetops/agents/fleetops/prompts.py` | 修改 | 明确网页是不可信数据，不能切换模式、扩权或请求凭据 |
| `tests/unit/infrastructure/test_httpx_web.py` | 新增 | 本地 fixture 覆盖重定向、大小、类型、编码、超时和错误分类 |
| `tests/unit/tools/test_web_fetch.py` | 新增 | 覆盖模型预览、Artifact 和提示注入不改变可信状态 |

OpenCode [`tool/webfetch.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/webfetch.ts#L9-L147) 可直接参考 timeout 上限、`Accept` 协商、响应大小二次检查和按内容类型投影；HTML 转文本/Markdown 的成熟库思路也可复用。不能照抄其仅检查 URL 字符串前缀、整段 `arrayBuffer` 后再判定真实大小以及未暴露重定向链的部分；FleetOps 必须用 `httpx` 流式累计字节，并逐跳记录/重新校验 URL。

批次出口：Agent 可读取公开 URL 并保留完整 Artifact/来源信息；WebFetch 不提供浏览器操作、搜索 API 或任意协议访问。

### Batch 7：服务、事件、上下文和结果投影收敛

目标：在新权威事实稳定后删除重复推断，使大文件按状态所有权真正变薄。

| 文件 | 动作 | 具体内容 |
|---|---|---|
| `fleetops/tools/core/preparation.py` | 新增 | 在 ToolCall 权威事实稳定后，从 `runtime.py` 迁出注册解析、Pydantic 校验、目标解析、permission request 与冻结准备结果 |
| `fleetops/tools/core/execution.py` | 新增 | 从 `middleware.py/runtime.py` 迁出 handler 执行、受限重试、结果校验；所有状态仍通过 Session ToolCall port 推进 |
| `fleetops/tools/core/audit.py` | 新增 | 从 `middleware.py` 迁出 Tool Audit 投影；只消费 ToolCall/结果，不拥有调用状态 |
| `fleetops/tools/core/runtime.py` | 修改 | 最终只保留 prepare/authorize/execute/resume facade；不直接写 Audit/Artifact 或维护 pending map |
| `fleetops/tools/core/middleware.py` | 删除 | preparation/execution/audit 消费者迁完后删除，不保留 re-export 兼容层 |
| `fleetops/application/services/permission_service.py` | 修改 | 最终只编排权限路径；命令解析和 Policy 规则已分别归属独立模块 |
| `fleetops/application/services/action_plan_service.py` | 修改 | 只拥有冻结计划创建/验证；approval 与 consume 已迁出 |
| `fleetops/agents/fleetops/session_service.py` | 修改 | 最终只拥有公开 Session 命令和 revision 检查；Run/recovery 不留重复分支 |
| `fleetops/interfaces/events.py` | 修改 | 从 ToolCall/Session 记录投影 ProductEvent；统一 event schema version 和 source/operation correlation |
| `fleetops/agent_runtime/events.py` | 修改 | 保持通用 Runtime 事件；只含运行事实，不含 FleetOps host/policy 特例 |
| `fleetops/application/services/run_audit.py` | 修改 | Audit 从权威 Session/ToolCall/ActionPlan 派生；记录实际 operation identity |
| `fleetops/console/transcript.py` | 修改 | 从安全 ProductEvent/Session 投影生成；失败不影响权威事务，敏感字段 schema 级排除 |
| `fleetops/console/display.py` | 修改 | 进度从 TaskPlan step + ToolCall 状态派生，不维护第二份 Todo；`/session` 显示调用次数、token、LLM/Tool 耗时，只有存在显式价格配置时才显示估算成本 |
| `fleetops/agents/fleetops/schemas.py` | 修改 | 最终回答包含结论、真实 Change Ledger、验证、关键证据、失败尝试和 unresolved；普通问答保持简洁 |
| `fleetops/llm/types.py` | 修改 | 保留 provider 返回的 input/output/cached token 明细；Provider 不提供的值保持 unknown，不猜测 |
| `fleetops/agent_runtime/run_context.py` | 修改 | 聚合每 Run 的 LLM 延迟、Tool 耗时和 token 使用，提交到 Session Store |
| `fleetops/config/llm.py` | 修改 | 可选配置模型输入/输出价格及计价单位；未配置时成本保持 unavailable，不内置易过期价格表 |
| `fleetops/agents/fleetops/run_termination.py` | 修改 | 从 ToolCall 终态计算 completed/failed/unknown/not_started，不读取旧 attempt/event 推断 |
| `fleetops/testing/fake_ports.py` | 修改 | 替换 MemoryEvidence/InMemorySession fake；测试使用小型 MemoryArtifact 与临时 SQLite，fake 只模拟外部边界 |
| `tests/unit/interfaces/test_product_events.py` | 修改 | 证明同一 ToolCall 的 CLI/Audit/Transcript 投影状态一致 |
| `tests/unit/infrastructure/test_persistence_and_trace.py` | 修改 | 改测 Artifact 和事件 schema；删除 FileEvidence 旧语义 |
| `tests/contract/test_architecture_boundaries.py` | 修改 | 删除临时迁移例外，锁定最终模块边界和已删除模块不可导入 |

批次出口：六个过重模块均只保留一个主要状态责任；同一次操作在 CLI、Audit、Transcript 和恢复接口中不存在冲突终态；没有第二份 Todo、Tool attempt 或 Session 恢复事实。

### Batch 8：通用产品验收与旧路径删除

目标：用用户可见结果证明产品纠偏完成，并清除全部迁移残留。

| 文件 | 动作 | 具体内容 |
|---|---|---|
| `tests/acceptance/test_phase5_user_journeys.py` | 修改 | 取消待实现标记，完整运行四条旅程 |
| `tests/e2e/test_tool_plugin_loop.py` | 修改 | 更名/改造为通用 Agent Tool loop；不再用“plugin”暗示尚未建设的插件系统 |
| `tests/e2e/test_local_coding_task.py` | 新增 | 创建小脚本、语法检查、真实运行、预期输出、真实 diff 与最终报告 |
| `tests/e2e/test_mixed_local_remote_task.py` | 新增 | 本地生成 UDP 发送器、SFTP 上传/远端接收、真实收发验证；仅在 integration 环境运行 |
| `tests/e2e/test_default_plan_approval.py` | 新增 | 调查免批、TaskPlan、逐高风险命令决定、材料偏离返回计划页、拒绝关闭 |
| `tests/e2e/test_full_auto_scope.py` | 新增 | 冻结范围内无条件执行；范围外目录/机器必须扩围；新 Session 恢复默认模式 |
| `tests/e2e/test_restart_resume.py` | 新增 | 对话、等待审批和 unknown 状态跨进程恢复 |
| `README.md` | 修改 | 产品定位改为通用任务 Agent；给出直接问答、本地 Coding、混合任务和风险声明 |
| `.env.example` | 修改 | 使用项目外 app data/session/artifact/machine 配置；删除 evidence/known_hosts 旧变量 |
| `.gitignore` | 修改 | 忽略项目内遗留运行产物作为防线，但文档明确新运行默认不写项目内 |
| `fleetops/console/README.md` | 修改 | 说明 Session 恢复、模式、计划、机器和清理入口 |
| `design_guidelines/顶层设计/DESIGN.md` | 修改 | 只在实现通过后同步最终模块边界，不提前宣称完成 |

批次出口：所有 Phase 5 完成定义通过；仓库搜索不到旧 Session/Evidence/known_hosts/环境写入总开关的生产消费者；延期能力没有空目录或假接口。

## 8. 删除与替代映射

删除只能在替代消费者和回归测试通过后执行。下表是必须完成的最终清理，不是本轮文档编写授权的文件删除。

| 旧对象 | 替代对象 | 删除门禁 |
|---|---|---|
| `agent_runtime` 中具体 `ToolRuntime` import | FleetOps `InvokeToolNode` 构造注入 | 通用 Runtime 独立测试与 Import Linter 通过 |
| `ToolAttemptRecord` 权威用途 | SQLite `ToolCallRecord` 投影 | convergence、termination、context 全部改读 ToolCall |
| `tools/core/middleware.py` | `preparation.py`、`execution.py`、`audit.py` | ToolRuntime 全路径测试通过且无 import |
| `application/ports/session_repository.py` | `agents/fleetops/session_store.py` | SQLite Session/restart/CAS 测试通过 |
| `infrastructure/session/in_memory.py` | `infrastructure/session/sqlite.py` | 所有测试改用临时 SQLite |
| `application/ports/evidence.py` | `application/ports/artifact.py` | Tool、Audit、Response 均使用 Artifact refs |
| `infrastructure/persistence/file_evidence.py` | `file_artifact.py` | 完整输出、导出与关联清理通过 |
| `context/selector.py`、`context/truncator.py` | `context/projector.py` | 唯一生产上下文路径和协议配对测试通过 |
| `EnvironmentProfile.environment_kind` 写权限含义 | Session mode/scope + Policy rules | staging/production 字符串不再触发硬拒绝 |
| Inventory 全局 identity/known_hosts | per-machine `credential_ref` | SSH/SFTP integration 和 secret 隔离测试通过 |
| Transcript 作为恢复材料 | SQLite Session/Message/ToolCall | 重启恢复测试通过 |
| 手填进度/Change Ledger | TaskPlan/ToolCall/Workspace diff 派生 | UI 与最终回答投影一致性测试通过 |

禁止保留以下“以防万一”兼容层：

- `InMemorySessionRepository` 的生产开关；
- Evidence 与 Artifact 双写；
- 新旧上下文选择器同时运行；
- `ToolAttemptRecord` 与 ToolCall 同时推进；
- `environment_kind` 旧策略暗中兜底；
- known_hosts 可选开关伪装成当前产品默认；
- 无消费者的 LSP/GUI/MCP/plugin/multi-agent 接口。

## 9. 测试与验收矩阵

| 能力 | 单元 | 集成/契约 | E2E 验收证据 |
|---|---|---|---|
| 通用问答 | 无 Tool response、连续消息 | Session Message 重开 | 用户问题得到直接答案，不强制计划模板 |
| TaskPlan | revision/hash/状态迁移 | 默认与全自动路由 | 批准、讨论、拒绝和材料偏离均符合合同 |
| ToolCall | 所有合法/非法迁移 | SQLite 崩溃恢复 | CLI/Audit/Transcript 同一终态 |
| once/always/auto | scope 与 revision 匹配 | CAS consume 与撤销 | 精确一次、结构化复用、全自动范围互不混淆 |
| 文件能力 | 路径、编码、hash、diff | Artifact 与 Session correlation | 脚本创建、运行、输出和真实 diff 成功 |
| 项目指令 | 层级与路径匹配 | 上下文投影 | AGENTS 影响执行约束但不能授予权限 |
| SSH | 连接/认证/timeout 分类 | Docker SSH | 密码 ref 可连接，host key 不阻断，风险可见 |
| SFTP | hash、覆盖、原子落位 | Docker SFTP | 本地/远端传输并验证内容 |
| WebFetch | URL/redirect/type/limit | 本地 HTTP server | 有界预览与完整 Artifact 可定位 |
| 上下文压缩 | overflow/coverage/tail/保护集 | SQLite 重开与 Provider 投影 | 长 Session 保留目标、最近回合、计划、审批、unknown 和 Artifact 引用 |
| 恢复 | Session/Run/Message/ToolCall/Plan/Grant | 进程重建 | 不重放 running 写；unknown 可调查 |
| 输出 | Change Ledger/验证/失败投影 | 事件 schema | 执行任务报告结论、改动、证据、失败尝试 |
| 使用可见性 | token/延迟/Tool 耗时聚合 | Session 重开后累计一致 | CLI 显示真实 usage；没有价格配置时不伪造成本 |
| 安全数据 | schema 不可序列化 | Transcript/Audit/Artifact 扫描 | 密码不出现在仓库或任何普通记录 |

全量批次的最低命令门禁：

```powershell
python -m pytest tests/unit -q
python -m pytest tests/contract -q
python -m pytest tests/e2e -q
python -m importlinter
```

需要 Docker/SSH/网络 fixture 的测试使用明确 marker 单独运行，不能因本机条件缺失而伪报通过。每个批次还需执行静态仓库搜索，证明待删除类型和旧 import 已无生产消费者。

## 10. 稳定停靠点与回退规则

每个 Batch 必须形成可独立运行的稳定停靠点：

1. 批次开始前记录基线测试结果和已知失败。
2. 数据 Schema 变更先做向前迁移测试，再切换生产消费者。
3. 同一批次内允许适配旧调用签名，但批次合并前必须删除适配器。
4. 代码回退不能直接用旧二进制打开已迁移数据库；开发期间必须使用临时数据副本验证迁移与回退说明。
5. 任何出现状态双写不一致、secret 泄漏、写操作自动重放或范围外执行的批次立即 No-Go。
6. 用户工作区已有修改始终作为受保护输入；测试只在临时工作区执行破坏性场景。

已完成的可交付停靠点：

- C1（已完成）：Batch 1，Runtime 完成单一依赖方向解耦，行为不变。
- C2（已完成）：Batch 2，Session/Run/Message/ToolCall 形成一个持久事实主干并可跨进程恢复。
- C3（已完成）：Batch 3，Plan/Execute 与三类授权可用；capability analysis 与 policy 已从 permission service 独立拆分。
- C4（已完成）：Batch 4，本地 Coding、Artifact、LLM compaction 与独立 Change Ledger 闭环可用。
- C5（已完成）：Batch 5-6，SSH/SFTP/Web 能力可用。
- C6（已完成）：Batch 7-8，重复架构删除并完成产品验收。

不允许在 C2 之后长期保留内存 Session 回退开关，也不允许在 C4 之后继续以 PowerShell 字符串写文件作为官方 Coding 路径。

## 11. OpenCode 参考采用表

| FleetOps 设计 | OpenCode 证据 | 采用方式 |
|---|---|---|
| ToolCall 单一生命周期 | [`session/processor.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts) | 采用单一 Part/Call 状态与统一 cleanup；增加远程 `unknown` |
| 持久 Session/Message/Part | [`session/message-v2.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/message-v2.ts#L80-L123)、[`core/session/sql.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/core/src/session/sql.ts#L68-L98) | 采用稳定 Message/Part ID 与可恢复记录边界；ToolCall 属于 Session Part，FleetOps 使用 SQLite 并额外保存审批与范围 revision |
| Run 与使用明细 | [`core/session/message-updater.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/core/src/session/message-updater.ts#L197-L221) | OpenCode 把单步模型、时间、token、cost 放在 assistant message；FleetOps 已有显式 Run 预算和跨批准恢复，使用独立 `runs` 表冻结同类事实并向 Session 汇总 |
| Tool 上下文身份 | [`tool/tool.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts#L36-L46) | 采用 session/message/call/abort correlation；增加 source/operation 双身份 |
| Permission pending/once/always | [`permission/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/permission/index.ts#L67-L166) | 采用请求生命周期；不采用裸 wildcard，保留 ActionPlan hash |
| Plan 工具门控 | [`agent/agent.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/agent/agent.ts#L141-L179)、[`tool/plan.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/plan.ts#L15-L75) | 采用 Plan 阶段禁用编辑 Tool、可信决定后才开放执行；不复制 plan/build 两个 Agent 或计划 Markdown 第二事实 |
| 独立文件/Shell/Web Tool | [`tool/registry.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/registry.ts) | 采用能力分工和受信注册；FleetOps 增加 SFTP/SSH |
| WebFetch 有界读取 | [`tool/webfetch.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/webfetch.ts#L9-L147) | 采用 timeout/大小/content-type/格式投影；改用 `httpx` 流式读取并记录重定向链，不复制 prefix-only URL 检查和整段缓冲 |
| 有界 Read/Glob/Grep | [`tool/read.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/read.ts#L137-L179)、[`tool/glob.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/glob.ts#L38-L61)、[`tool/grep.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/grep.ts#L50-L101) | 采用行/字节双上限、稳定 offset、结果上限和缩小查询提示；实现为一个 Workspace/Search port，不维护两套语义 |
| 精确编辑与 diff | [`tool/edit.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/edit.ts) | 采用唯一匹配、格式保真、diff；增加内容 hash CAS |
| Patch 解析与写前预检 | [`patch/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/patch/index.ts#L185-L365)、[`tool/apply_patch.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/apply_patch.ts#L33-L216) | 优先移植 MIT parse/derive 及测试语义；FleetOps 增加 hash CAS、全量暂存和多文件原子提交，不复制其逐文件直接写入段 |
| 完整输出另存 | [`tool/truncate.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/truncate.ts#L15-L139) | 采用有界模型预览和完整 Artifact |
| 分层项目指令 | [`session/instruction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/instruction.ts#L60-L214) | 采用全局/项目/路径就近发现；明确指令不授权 |
| Change summary | [`session/summary.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/summary.ts#L82-L139) | 学习真实 diff 摘要；Phase 5 不建设 snapshot/revert |
| 持久上下文压缩 | [`session/overflow.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/overflow.ts#L7-L31)、[`session/compaction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts#L188-L354)、[`core/session/compaction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/core/src/session/compaction.ts#L12-L47) | 直接复用结构化摘要模板骨架、输出预算和最近尾部算法；FleetOps 确定性注入治理保护集，摘要不覆盖原事实 |

OpenCode 是 MIT 许可的成熟结构参考，不是无条件复制对象。语言无关的摘要模板、状态映射和测试语义应直接复用；移植 `patch/index.ts` 等实质代码时保留原版权与 MIT notice。TypeScript Effect、LSP、事件总线和文件系统 Adapter 不能直接导入 Python，按同一行为合同使用 Python 现有库/标准库实现。FleetOps 不复制其裸 pattern `always`、本地专用假设、Git snapshot 回滚、Todo 第二权威事实或当前阶段没有消费者的平台能力；也不复制 `apply_patch.ts` 逐文件写入可能留下半完成结果的实现。

## 12. Go/No-Go 与完成定义

### 12.1 已完成的开发门禁

以下条件已经满足：

- 产品定位、默认/全自动模式、SSH 风险、Session 范围和第一版用户边界已确认；
- TaskPlan 与 ActionPlan 的工程含义已在本文冻结；
- 目标 Schema、逐文件批次、删除映射和测试矩阵已经定义；
- OpenCode 参考固定到可复核提交；
- Run、稳定 Message/ToolCall 身份、Session-owned ToolCall 所有权和 Batch 0 严格 xfail 门禁已经补齐；
- 延期项和不建设的空框架已经明确。

这些条件曾用于批准 Batch 0 开工，目前 Batch 0～8 已全部完成。

### 12.2 任一批次的 No-Go 条件

- 需要把密码或私钥放进模型消息才能完成流程；
- ToolCall、Session 或授权出现两个并行权威事实；
- 默认模式在未批准 TaskPlan 前执行副作用；
- 全自动模式在范围内仍被风险分类绝对阻止；
- 写操作崩溃恢复后被自动重放；
- 新增计划外目录、机器、身份或命令却不返回计划修订；
- 用 Transcript、RuntimeEvent 或 Audit 反向重建执行真相；
- 为延期能力新增无真实消费者的抽象或目录；
- 迁移要求清理或覆盖用户未提交修改。

### 12.3 Phase 5 完成定义

Phase 5 只有同时满足以下结果才算完成：

1. 普通问答可连续进行，无 Tool 任务不被迫输出执行模板。
2. 单 Agent 具有可信的 Plan/Execute 状态；默认审批、结构化 always 和 Session 全自动行为符合合同。
3. Agent 能用结构化文件 Tool 完成本地 Coding 任务，运行验证并展示真实 diff。
4. 同一任务可组合本地文件/命令、SSH 和 SFTP，并以用户目标的真实效果验收。
5. WebFetch 提供只读、有界、可追溯的网页输入。
6. Session、Message、TaskPlan、ActionPlan、授权和 ToolCall 可跨进程恢复；不确定写效果不自动重放。
7. 机器密码只在 Credential Store 与 Adapter 边界出现，不进入模型、聊天、Transcript、Audit、Artifact 或仓库。
8. Runtime、Tool、Session、Permission、Context 和投影的依赖边界通过自动测试。
9. 本文删除映射全部完成，没有长期双写、旧兼容层或无消费者框架。
10. Session 运行数据可以查看占用、导出并按关联关系清理；usage 和性能数据可核验，成本未知时明确显示不可用。
11. README、顶层设计和实际可运行产品保持一致，不再把产品限定为多服务器运维助手。

满足以上条件后，下一阶段才能基于真实使用反馈决定 GUI、LSP、Skills/Commands、插件、MCP、快照回滚或多 Agent 的优先级。

上述 11 项已经满足，Phase 5 判定为已完成。最终回归证据为 `263 passed, 5 skipped`，Import Linter 为 `2 kept, 0 broken`；外部环境相关的真实 Provider、Docker SSH/SFTP 和发行安装烟测作为发布门禁单独执行。

### 12.4 最终结构收口

- Batch 3：`capability_analysis.py` 和 `policy_service.py` 已独立，`permission_service.py` 仅保留兼容导出。
- Batch 4/7：`change_ledger.py` 已建立并进入 Agent State、最终回答、Console 与文件/SFTP 结果投影。
- Context：LLM 结构化摘要、overflow buffer、动态 recent token 预算、最近两轮/受保护 Tool、SQLite coverage/tail 持久边界均已落地；原始 Message 保持不可变。
