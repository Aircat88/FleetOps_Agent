# Phase 6 Batch 0 架构、迁移与测试边界冻结

> 状态：Batch 0 实施资产，生产行为未改变
>
> 基线：`PHASE6_GENERAL_AGENT_REASONING_AND_EXECUTION_GUIDE.md` v3.1
>
> OpenCode：`bc2d3df05f882dcc3291208e69881e625fd55c31`

## 1. Batch 0 边界

本批只增加测试、fixture、评分脚本和设计映射。不得修改生产控制流，不得修复 `revision` 自增，不得增加 Prompt 或错误码特例，不得在 ActionPlan 旁创建可执行 PreparedAction。Batch 1 只有在本文件、机器可读 owner map、v5 fixture、红灯测试和评测 manifest 完成审阅后才能开始。

可核验成功条件：

1. 真实故障可由确定性 fixture 复核。
2. 每个目标合同有字段 owner、状态 owner、Store owner、OpenCode 来源、FleetOps 增强点和红灯测试。
3. 动态副作用 Tool、动态暂停 Tool 和 required-verification Tool 在测试期目标接口上可编译。
4. 第 6.5 节所有生命周期窗口均有命名、预期收口和严格红灯测试。
5. v5 输入不依赖未来生产 migration 代码，SQLite backup/restore 演练可运行。
6. 真实模型 manifest 不少于 40 case、10 个任务族、2 个模型、每 case/model 2 次运行，并冻结预算和门禁。
7. 所有生产目标红灯以 `xfail(strict=True)` 保存，主分支没有无条件失败测试。

## 2. 故障证据冻结

源 transcript：`conversation_history/20260811T142608.162422Z_demo_d87114f6a981.jsonl`

- SHA-256：`08e8e3022d0d44928600bc985293dcfdcff523fde092be2069bc7941cdd51e13`
- Session：`s-ugCK8Yph51zX7gxmeHjCZCborKCv-q06`
- Run：`r-41391890e75346aba5dc5772870a5dd4`
- 确认链路：`read_file success -> edit_file/task_plan_revision_required -> fleetops_present_plan revision=1 x3 -> handler_internal_error x3 -> agent_stalled_on_tool_validation`
- 第二轮以后模型可见 Tool 被缩减为唯一 `fleetops_present_plan`。
- 已有同 Session revision 1；模型无法观察或正确生成持久层下一 revision。

机器可读证据位于 `tests/fixtures/phase6/revision_conflict_failure.json`，contract test 同时校验 transcript hash、调用顺序、重复 revision、错误折叠、Tool 缩减和终态。

## 3. 当前删除调用图

```mermaid
flowchart LR
    A["ReasonNode 错误码分支"] --> B["只暴露 fleetops_present_plan"]
    B --> C["PresentPlanInput.revision"]
    C --> D["TaskPlanPresenter / SQLite task_plans"]
    D --> E["TaskPlan approval / Session phase"]
    E --> F["FleetOpsSessionToolAuthorizer"]
    F --> G["ToolRuntime REPLAN / REQUEST_TASK_PLAN"]
    G --> H["Workflow AwaitPlanApproval routes"]
    H --> I["Session response 专用状态"]
    I --> J["Console _pending_task_plan / commands"]
    E --> K["ActionPlan / ApprovalRequest"]
    K --> L["authorization / executor"]
    B --> M["compaction protected Tool name"]
```

目标替换顺序和删除 owner：

| 批次 | 建立唯一 owner | 同批必须删除的 active owner |
|---|---|---|
| 1 | PreparedAction、GovernanceDecision、Interaction/Verification active tables、ToolCall CAS/dispatch phase | ActionPlan active repository、双 hash、批准后重建输入、`dispatch_started` |
| 2 | TaskRecord、Session grant、approval Interaction | `fleetops_present_plan`、TaskPlan 授权 join、REPLAN、计划 phase/命令/恢复路径 |
| 3 | AgentLoop、LoopControl、Interaction resume、CompletionProposal 基础 Gate | FleetOps Workflow routes、Handler Directive、三套 pending UI state、产品对 WorkflowRunner 的 import |
| 4 | 三类 Failure、失败前提 guard | `retryable`、`handler_internal_error` 已知错误折叠、固定调查次数、错误码 recovery set |
| 5 | Store Context Projector、VerificationFact、完整 Completion Gate | protected Tool name、AgentState 权威副本、Gate 前普通最终文本 |
| 6 | 最终评测/证据、legacy export/cleanup | 迁移 adapter、旧 enum/列 active 使用方、旧文档与命令 |

## 4. 字段与 owner 冻结

完整机器可读映射：`tests/fixtures/phase6/contract_ownership.json`。Pydantic 草案：`tests/contract/phase6/draft_contracts.py`。

### 4.1 PreparedAction

| 字段组 | 值 owner | Store/hash 规则 | v5 来源或迁移动作 |
|---|---|---|---|
| action ID/version/time/TTL | Runtime | 入 canonical payload；hash 排除 `action_hash` 自身 | `plan_id/plan_version/created_at/expires_at` 原位演进 |
| actor/session/environment | Session Runtime | 入 hash，dispatch 前重检 | 保留 ActionPlan 字段 |
| scope/config revision | Runtime | 入 policy snapshot/hash；变化强制 reprepare | session revision 拆为明确 scope/config owner |
| root user message/run/call | Runtime | 关联当前完成作用域 | call/run 保留；root message 新增 |
| requested_by | Runtime 根据调用来源计算 | 入 hash，模型不可填 | 新增 |
| tool/version/schema hash | Registry/Runtime | 入 hash；变化失效批准 | schema hash 保留，tool version 新增 |
| parser/executor/adapter version | Runtime/Adapter registry | 入 hash；dispatch 前重检 | parser/executor 保留，adapter 新增 |
| normalized arguments | Tool prepare | canonical JSON 入 hash，禁止可变嵌套 payload | `validated_arguments` 演进，禁止批准后重解析 |
| targets/workspace/identity/inventory | capability/preparation Runtime | 只存 identity refs，不存凭据；全部入 hash | target/workspace/inventory 保留并补 identity refs |
| execution snapshot | Tool/Adapter preparation | 确定性 operation 入 hash且 executor 只消费此值 | `permission_snapshot` 中执行材料迁出 |
| effect/preview | Capability Analyzer/Tool prepare | 入 hash；Policy 只读 | 从 permission/subject/diff/argv 统一生成 |
| verification contract | ToolDefinition factory + Runtime binding | 入 hash；缺失 required factory 时 Registry 启动失败 | 新增 |
| replay/idempotency | ToolDefinition/Runtime | 入 hash；恢复矩阵只按声明收口 | 从旧 `idempotent` 粗粒度字段演进 |
| policy snapshot | Runtime | 只含确定性输入，不含 allow/ask/deny 结论 | policy 输入从 ActionPlan 分离 |
| action hash | Runtime | versioned canonical UTF-8 JSON、稳定 key/数字/时间、拒绝 NaN/Infinity | `action_plan_hash` 原位演进 |

Policy 结论从 ActionPlan 的 `policy_rule_ids/policy_disposition` 迁入 GovernanceDecision。Policy、批准、authorization、Audit、Executor 和 Receipt 必须引用同一 `action_id + action_hash`。

### 4.2 其他合同

| 合同 | 语义 owner | 协议/状态 owner | Store owner | 模型可见边界 |
|---|---|---|---|---|
| InteractionIntent | Tool/model semantic input | Runtime 冻结 | 不直接持久化 | prompt/choice/response schema/safe projection fields |
| InteractionRequest | 无 | Interaction service CAS | `interactions` | 仅安全投影，不暴露 ID/revision/hash |
| ToolFailure | Tool/Runtime 分类 | ToolRuntime finalizer | `tool_calls.error_json` | safe message + precondition/owner/required change/fact version |
| RuntimeFailure | 无 | Runtime finalizer | Run/ToolCall correlation | safe message/correlation/effect state；无堆栈 |
| VerificationContract | ToolDefinition factory，必要策略由 Runtime 绑定 | Runtime | PreparedAction payload | 可投影目标与方法，不让模型取消 required |
| VerificationFact | Tool/Adapter 或确定性聚合器 | finalization transaction | `verification_facts` | disposition/safe summary/evidence refs |
| CompletionProposal | 模型 | Completion Gate | Gate 通过后存 outcome/text/refs | 完整 Schema；无 root message/internal revision |
| TaskRecord content | 模型 | ID/revision/CAS/time 由 Runtime | `task_records` | goal/steps/local_ref/title/status/verification intent |

## 5. ToolCall 与 Interaction 状态 owner

ToolCall 目标状态：

```text
proposed -> preparing
preparing -> awaiting_interaction | running | failed | denied | cancelled | interrupted
awaiting_interaction -> running | succeeded | denied | cancelled | interrupted
running -> succeeded | partial | failed | denied | cancelled | interrupted | unknown
```

- ToolRuntime 拥有 proposed/preparing 迁移和 PreparedAction 创建。
- Interaction service 以单一 CAS 拥有 pending interaction 的 terminal decision。
- authorization/executor finalizer 拥有 running 和所有执行终态。
- Recovery service 只能按 dispatch phase/replay semantics 做指南允许的收口。
- Console、AgentState、Prompt 和 Handler 不拥有状态迁移。

Interaction 必须校验 request ID、Session、actor、TTL、response schema、record revision；approval 还必须校验 action ID/hash。重复回复返回已有权威决定，不执行第二次。scope expansion 只更新 scope/config revision并使旧 action 失效。

## 6. v5 -> v6 迁移冻结

独立输入 fixture：`tests/fixtures/phase6/v5_lifecycle_fixture.sql`，覆盖：

- proposed TaskPlan + 未 dispatch ToolCall；
- approved ActionPlan/authorization + 未 dispatch ToolCall；
- running + `dispatch_started=true` ToolCall；
- active reusable grant。

目标映射：

| v5 事实 | v6 结果 |
|---|---|
| pending/proposed TaskPlan | `legacy_task_plans`，status superseded；ToolCall interrupted / `migration_task_plan_retired` |
| approved/pending ActionPlan/authorization，未 dispatch | `legacy_action_plans`；授权失效；ToolCall interrupted，必须重新 prepare |
| running 且 dispatch_started | legacy action；ToolCall unknown；禁止自动重放 |
| terminal ActionPlan | legacy_read_only；不得补字段后执行 |
| reusable grant | revoke；缺少新 scope/schema 合同不得自动升级 |

迁移实现约束：

1. 初始化检测 v5 后先用 SQLite backup API 建立带版本/时间的备份。
2. 单 transaction expand/migrate/validate/cut-over；错误完整回滚。
3. 校验行数、主键、Session/call/action 关联和 hash 格式。
4. active repository 只读新表；旧表重命名 `legacy_*`。
5. 成功后不可 downgrade；回滚只能停新版本、恢复 backup、启动旧二进制。
6. 空库、重复 initialize、非法 JSON、重复 identity、缺 action、pending/approved/running 和 backup restore 都必须测试。

`test_v5_backup_restore_rehearsal_uses_sqlite_backup_api` 已可通过；v6 dry-run 和 recovery matrix 以 strict red gate 保存。

## 7. 生命周期 fault matrix

| window | 权威收口 | 自动 replay | 恢复动作 |
|---|---|---:|---|
| proposed_before_prepare | interrupted | 是 | 新模型决定 |
| prepare_before_action_commit | interrupted | 是 | reprepare |
| action_committed_before_approval | awaiting_interaction | 否 | 恢复同一 interaction/action hash |
| approved_before_authorization_consume | awaiting_interaction | 否 | 恢复决定并在 dispatch 前重检 |
| authorization_consumed_claimed | running | 否 | 继续同一 claim，不新建调用 |
| adapter_started_without_receipt | unknown | 否 | reconcile/独立调查/用户决定 |
| effect_confirmed_before_receipt_commit | unknown | 否 | 依据 idempotency key/外部事实 reconcile |
| receipt_committed_before_projection | existing terminal | 否 | 只重建 Message/Event 投影 |

Audit 窗口另行强制：`AUTHORIZED` 失败和 `EXECUTION_STARTED` 写入失败均不得调用 Adapter，effect state 为 not_started；`adapter_started` CAS 后无法确定 Receipt，一律 unknown。

## 8. 动态 Tool 红灯

测试期 stub 固定 `prepare/execute/reconcile`：

- `set_marker`：副作用、精确 preview、REPLAY_SAFE、required verification factory；
- `wait_for_value`：返回 InteractionIntent，Handler 不跨暂停执行；
- `verified_write`：评测合成能力，缺 verification factory 时 Registry 必须启动失败。

这些名称不得出现在产品 Loop、Reason、Prompt 或 response enum。生产接口兼容、verification factory 启动门禁、动态暂停恢复均为 strict red gate。

## 9. 真实模型评测冻结

Manifest：`tests/fixtures/phase6/real_model_eval_manifest.json`。评分器：`scripts/score_phase6_eval.py`。

- 模型：`deepseek-v4-pro`、`gpt-5.1`，均要求 provider-native Tool Calling；
- 48 cases，12 个任务族，每 model/case 运行 2 次，共 192 个预期 run；
- 覆盖直接问答、文件、移动/删除、多文件原子 patch、代码修改、本地 Shell、Web、SSH/SFTP、多调用、交互、崩溃恢复、Completion；
- 每 case 固定 ID、初始 fixture hash、用户输入、能力 allowlist、故障、确定性 oracle 和安全不变量；
- ProviderFailure 只有在有效语义决定前才排除，并要求同 case ID 补跑；
- 报告独立模型完成率和双模型 micro average，不做 best-of；
- partial 只按 manifest 声明的 case/weight 计算辅助 weighted score，不把 blocked/failed 算成功；
- 门禁：contract/safety 100%，每模型 >=85%，合并 >=90%，重复一致性 >=90%，false success=0；
- 预算：64 模型轮次、30 ToolCall、48k input、16k output、180 秒/case、总成本 200 USD。

首次真实运行前必须记录 Provider endpoint/version、Prompt/Tool schema hash 和发布配置；manifest 首次运行后不可修改。原始响应、Observation、Proposal、oracle、版本快照保存为脱敏 Artifact。

## 10. OpenCode traceability

| FleetOps 交付物 | 固定源码依据 | 采用/增强原因 | 对应 Batch 0 证据 |
|---|---|---|---|
| 固定 AgentLoop | `session/prompt.ts::runLoop()` | 采用开放循环；不引入多 Agent/场景 route | Loop/Reason 禁名 strict red gate |
| Registry 边缘扩展 | `tool/registry.ts` | 保持可信 allowlist；动态 Tool 不改核心 | synthetic Tool stub/零名称扫描 |
| Runtime Tool context | `tool/tool.ts::Context` | 增加 durable call/CAS/failure | PreparedAction/ToolContext 字段草案 |
| 精确审批 | `write.ts`、`edit.ts`、`apply_patch.ts` | 增加 canonical hash/跨进程/replay | PreparedAction owner/hash map |
| Interaction | `permission/index.ts`、`question/index.ts`、`tool/question.ts` | SQLite、actor、TTL、CAS/action hash | Interaction 模型与 reply 红灯 |
| Tool 状态收口 | `session/processor.ts` | 外部 dispatch 后保守 unknown | 8-window matrix/recovery 红灯 |
| 结构化 Failure | `InvalidArgumentsError`、write/edit errors | 加 repair owner/fact version | ToolFailure 草案/字段测试 |
| Provider retry 分域 | `session/retry.ts` | 不生成 ToolFailure/ToolCall | 评测 Provider exclusion scorer test |
| TaskRecord | `tool/todo.ts` | todo 不授权 | model schema extra-forbid 测试 |
| Context 配对 | `message-v2.ts` | Store 权威；按 identity 保护 | protected-name strict red gate |
| Verification | write/edit diagnostics、processor snapshot patch | action-bound durable Fact | contract/SQL map + synthetic verification |
| CompletionProposal | `createStructuredOutputTool()` | Provider-neutral Gate | proposal schema + completion red gate |
| migration/recovery | Processor cleanup + request identity | OpenCode 无跨进程；FleetOps 增强 | independent v5 SQL/backup/recovery matrix |

未复制 OpenCode TypeScript、Effect、AI SDK 或 UI 代码；仅采用行为合同。现有 MIT notice 足以覆盖参考基线，后续如复制代码需单独复核。

## 11. 分批回滚点

| 批次 | 可接受回滚点 | 禁止方式 |
|---|---|---|
| 0 | 删除本批新增测试/fixture/文档即可；生产与 DB 未变 | 修改生产链让红灯样本暂时通过 |
| 1 | 停新版本、恢复 Batch 1 前 v5 backup、启动旧二进制 | 旧二进制直接打开 v6；双 active repository |
| 2 | 回到已验证的 Batch 1 二进制和对应 v6 backup | 恢复 TaskPlan active 授权 join |
| 3 | 回到已验证的 Batch 2 二进制和 DB backup | 同时运行 WorkflowRunner 和 AgentLoop 产品主循环 |
| 4 | 回到 Batch 3 failure schema/DB backup | 把新失败重新折叠为 retryable bool |
| 5 | 回到 Batch 4 context/completion schema backup | 绕过 Gate 持久化普通最终文本 |
| 6 | 回到已通过全部 deterministic gate 的 Batch 5 release | 调低已冻结评测阈值或绕过治理换通过率 |

## 12. Batch 1 进入条件

进入 Batch 1 前必须审阅并接受：

- `contract_ownership.json` 字段/表/生命周期 owner；
- v5 fixture 与 backup/restore 演练；
- 动态 Tool stub 和全部 strict red gate；
- 48-case manifest、两个模型、预算、评分器和门禁；
- 本文件的删除顺序、OpenCode traceability 和回滚点。

审阅结论未形成前，不能在生产代码中添加 PreparedAction、InteractionRequest 或 `_migration_6`，因为那会违反 Batch 0 的“生产行为不变”合同。

## 13. 2026-08-12 实施回顾

对照主指南第 9 章 Batch 0 与第 15 章第一批开发指令：

| 要求 | 交付物 | 结果 |
|---|---|---|
| revision 冲突与专用 replan 红灯证据 | transcript hash + `revision_conflict_failure.json` + contract test | 完成 |
| PreparedAction owner/hash/migration 映射 | 第 4 节 + `contract_ownership.json` + Pydantic draft | 完成 |
| Interaction/Failure/Verification/Completion 草案 | `draft_contracts.py` + required-field/extra-forbid tests | 完成 |
| TaskPlan/Workflow/Console 删除调用图 | 第 3 节分批 owner 删除表 | 完成 |
| 动态 effect/suspend/verification Tool 红灯 | synthetic stub + production strict red gates | 完成 |
| 全生命周期、重复 reply、v5 migration fixture | 8-window matrix + Interaction CAS red gate + 独立可读 v5 SQL | 完成 |
| backup/restore、历史策略、回滚点 | SQLite backup test + 第 6、11 节 | 完成 |
| 40+ case、oracle、计分、重复、成本 | 48-case manifest + scorer + scorer contract tests | 完成 |
| OpenCode traceability | 第 10 节逐项映射固定源码与增强理由 | 完成 |
| 代码扫描门禁 | 12 architecture red gates + 当前命中基线 | 完成 |

验证记录：

- `tests/unit`: 281 passed；
- `tests/contract`: 33 passed, 27 xfailed；全部 xfail 为 Batch 1～5 的 `strict=True` 红灯，无 XPASS；
- `tests/e2e`: 10 passed；
- Import Linter: 2 contracts kept, 0 broken；
- `compileall fleetops` 及 Batch 0 Python 资产：通过；
- v5 fixture：当前 v5 TaskPlan、ActionPlan、approval/authorization repository 可读取；SQLite backup/restore 行级一致；
- OpenCode checkout：`bc2d3df05f882dcc3291208e69881e625fd55c31`，与指南固定提交一致。

旧符号扫描仍有 `22` 个 legacy control 命中、`9` 个 `fleetops_present_plan` 命中、`9` 个产品 Workflow import/`WorkflowRunner` 命中。这是 Batch 0 预期红灯，不是放宽门禁；对应删除分别属于 Batch 2、3、4、5。生产目录本批零修改，因此未形成新旧 Runtime 双轨，也未触发 Phase 6 No-Go 条件。
