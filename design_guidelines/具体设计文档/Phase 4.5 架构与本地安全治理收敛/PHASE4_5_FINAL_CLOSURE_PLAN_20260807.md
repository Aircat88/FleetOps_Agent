# Phase 4.5 最终收尾计划与工作量评估

> 文档状态：已实施并验收（2026-08-07）
>
> 编制日期：2026-08-07 / Asia/Shanghai
>
> 适用范围：Phase 4.5 审查后剩余安全缺口、审批恢复、资源结算和最终验收
>
> 上位约束：[DESIGN.md](../../顶层设计/DESIGN.md)
>
> 前序计划：[PHASE4_5_REMEDIATION_COMPLETION_PLAN_20260806.md](PHASE4_5_REMEDIATION_COMPLETION_PLAN_20260806.md)

## 1. 执行结论

Phase 4.5 的主体架构已经落地，但当前不能标记完成。最终收尾不需要再次重构全仓，范围应限制在四条生命线：

1. PowerShell 重定向和全局依赖安装必须进入冻结分析事实，自动放行不得遗漏实际副作用。
2. 本地审批必须支持真实的 Run A 提案、Run B 恢复，且执行对象仍是 Run A 冻结的原调用。
3. `retention_scope=run` 必须在 Run 的所有终止路径结算，只有显式 `session` 资源允许跨 turn。
4. 审计终态失败必须进入应用可见的健康状态和有界重试，不能只保留无人调用的接口。

在上述代码与自动化门禁通过后，再执行 Docker、FakeLLM replay 和获得授权后的真实 LLM CLI。真实 LLM 门禁仍是正式完成条件，但已不是当前唯一剩余项。

## 2. 已复现的剩余缺口

### C-01 重定向目标未进入路径事实

当前 PowerShell adapter 能看到 `Redirection` token，但 `ParsedLocalCommand` 没有保存重定向目标，analyzer 因而把以下命令判定为完整、低风险并自动放行：

```powershell
Write-Output pwned > ..\outside.txt
```

复现结果为 `effects=workspace_read`、`completeness=complete`、`path_references=()`、`Policy=allow`。这违反工作区路径边界和 unknown/incomplete fail closed 不变量。

### C-02 离线全局依赖安装被误判为工作区效果

以下命令当前均可落入自动放行：

```powershell
npm install -g pkg --offline
pip install pkg --no-index
```

`--offline`/`--no-index` 只能消除网络效果，不能证明安装目标位于工作区，也不能消除 package lifecycle/build script。至少 npm `-g`、pip `--user`、工作区外 `--prefix`/`--target` 必须产生 `host` 或工作区外路径效果并要求审批。

### C-03 本地审批在真实 Run A -> Run B 恢复时拒绝

Run B 重新规范化本地输入时会产生新的 `source_run_id`，随后与 Run A 的完整 `permission_snapshot` 比较并返回 `permission_scope_changed`。当前同 RunContext 测试通过，但不代表 Session 服务的真实两 Run 流程通过。

### C-04 run-scoped 资源可在正常 Run 结束后继续存在

当前仅在 `CancelledError` 分支调用 `cleanup_run()`。Run 正常完成、等待用户输入、等待审批或以受控失败结束时，没有统一结算 run-scoped 本地资源，和“只有 `session` scope 可跨 turn”不一致。

### C-05 审计健康接口没有生产消费者

`health_issues()` 和 `retry_audit_finalizations()` 已存在，但 composition root、Console、expiry coordinator 和关闭流程都没有消费。后置审计失败可以永久停留在内存，应用仍可能无提示关闭。

## 3. OpenCode 固定版本研究结论

研究基线固定为 OpenCode commit [`bc2d3df05f882dcc3291208e69881e625fd55c31`](https://github.com/anomalyco/opencode/tree/bc2d3df05f882dcc3291208e69881e625fd55c31)，不以持续变化的主分支作为验收依据。

### 3.1 可直接借鉴的架构原则

1. **工具调用身份属于调用上下文。** `Tool.Context` 显式携带 `sessionID`、`messageID`、`callID` 和 abort signal；权限请求的 `tool` 字段继续绑定 `messageID + callID`。参考 [`tool/tool.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts#L36-L46) 和 [`schema/src/v1/permission.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/schema/src/v1/permission.ts#L27-L35)。
2. **审批等待不重建工具输入。** `Permission.ask()` 把精确 request 放入 pending map，通过 deferred 等待 reply，回复按 request ID 唤醒原调用。参考 [`permission/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/permission/index.ts#L67-L107) 和同文件的 reply 处理。
3. **解析、收集权限事实、审批和执行形成同一条作用域生命线。** Shell Tool 在一个 scoped block 中 parse、collect、ask，审批完成后才 run；不会在批准后重新解析另一份命令。参考 [`tool/shell.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/shell.ts#L620-L640)。
4. **Tool 状态只有一份事实。** Session processor 把 pending/running 更新为 completed/error，并由统一 cleanup 把未完成调用收口为 interrupted error。参考 [`session/processor.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L123-L205) 和 [`cleanup`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L539-L597)。
5. **作用域结束保证清理。** processor 通过 `Effect.ensuring(cleanup())` 保证成功、失败和中断都进入同一清理出口；Shell 对 abort/timeout 使用同一进程 handle 终止。参考 [`processor.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L647-L677) 和 [`shell.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/shell.ts#L533-L559)。

### 3.2 不照搬的部分

- 不照搬 OpenCode 的 wildcard pattern 和 `always` approval；FleetOps 继续使用精确 ActionPlan hash、单次授权和执行前 Policy 重检。
- OpenCode Shell 会对 shell pattern 整体 ask，其重定向路径分析不足不会形成 FleetOps 当前这种“自动放行”风险。因此 FleetOps 不能用 OpenCode 的 path scanner 替代 PowerShell 官方 AST。
- OpenCode 的 Shell 调用通常在当前 Tool scope 内等待完成；FleetOps 支持 Session 保留进程，需要额外维护应用层资源事实和 retention scope。

### 3.3 PowerShell 官方接口依据

Microsoft 文档明确提供 [`CommandBaseAst.Redirections`](https://learn.microsoft.com/en-us/dotnet/api/system.management.automation.language.commandbaseast.redirections)，其值是当前命令可能为空的 `RedirectionAst` 集合。FleetOps parser 应直接从该集合输出结构化重定向事实，不再从 token 文本猜测目标。

## 4. 目标修复设计

### 4.1 Parser 与冻结分析事实

在 `fleetops/application/ports/local_execution.py` 增加最小结构：

```text
ParsedRedirection
  ast_type
  source_text
  target_text
  operator_text
  is_dynamic

ParsedCommandSegment
  elements
  redirections
  statement_text
  invocation_operator
```

实施规则：

1. `powershell_ast.py` 从 `CommandBaseAst.Redirections` 输出重定向类型、完整 extent 和目标 extent；模型命令仍只通过 stdin 传入固定受信脚本。
2. analyzer 将文件重定向目标规范化为 `LocalPathReference`，输出重定向写入的 effect evidence。
3. 动态目标、无法取得目标、未知 redirection 类型或 parser diagnostics 一律 `incomplete + unknown`。
4. pipeline、`;`、`&&`、`||` 中每个 command segment 都必须完成分析；任意一段不完整则整个调用不自动放行。
5. 不增加正则 fallback，不保留第二套 path/effect 解释路径。

### 4.2 依赖安装风险收口

采用显式安全白名单，而不是继续枚举危险参数：

- npm/pnpm/yarn 的 `-g`/`--global` 产生 `host` effect。
- pip 的 `--user` 产生 `host` effect；`--prefix`、`--root`、`--target` 必须解析目标路径。
- URL、Git source、registry access 产生 `external_network`。
- npm 类安装未显式 `--ignore-scripts` 时增加 `install_script` reason，并要求审批。
- pip 源码构建或无法证明 wheel-only 时增加 `build_script`/incomplete reason，并要求审批。
- 只有目标明确位于工作区、无网络、无 lifecycle/build script 且参数位置可完整解释的局部依赖操作才允许自动放行。

测试必须包含离线变体，避免“因为网络 effect 已 ask”掩盖全局安装分类缺失。

### 4.3 修复本地审批 Run A -> Run B

借鉴 OpenCode 的稳定 tool-call identity，将“原始调用身份”和“恢复操作身份”分开：

```text
source_session_id / source_run_id / source_call_id  # Run A，冻结不变
operation_run_id / operation_call_id                # Run B，仅审计关联
```

授权恢复顺序固定为：

1. 校验 ActionPlan hash、subject digest、一次性 authorization 和有效期。
2. 校验当前 actor、environment、Session owner 和 Session revision。
3. 从 `LocalCallApprovalSubject.execution` 恢复 Run A 的 `FrozenLocalExecution`，不重新 parse/normalize。
4. 独立校验当前 parser/policy/executor 支持版本和 settings snapshot。
5. 使用冻结对象执行当前 Policy 重检；Policy 只能读取冻结分析事实，不得重新解释命令。
6. 将 Run B 只作为 operation correlation 写入 Audit，不修改原执行 digest。

禁止通过“忽略所有 `permission_snapshot` 差异”修复；只允许明确区分 source correlation 与 operation correlation。

### 4.4 统一 Run 资源结算

借鉴 OpenCode `ensuring(cleanup())`，在 Session Run 的唯一执行出口增加 shielded finalization：

```text
try:
    outcome = run()
finally:
    settle resources where retention_scope == run
```

要求：

- 正常完成、等待输入、等待审批、受控失败、预算终止、取消和异常都进入同一 finalizer。
- Run cancel 使用 `run_cancelled`；其他 Run 终止使用独立 typed reason，例如 `run_completed`、`run_failed`、`run_suspended`。
- `retention_scope=session` 不在 Run finalizer 清理，只由 Session close/expire/application shutdown 结算。
- finalizer 幂等；与 kill、timeout、close 并发时每个资源只能产生一个终态。

### 4.5 审计健康与关闭门禁

1. `LocalExecutionService` 的结算方法返回 typed settlement/health summary，而不是仅返回 `None`。
2. application shutdown 在资源结算后执行有界审计重试；仍失败时返回明确 close health error，不伪造成功。
3. expiry coordinator 对单次扫描失败写入 health event 后继续下一周期，不能因一次 Audit I/O 错误永久退出。
4. Console 在 Session 结束和应用关闭时展示不含命令/输出的 `audit_finalization_failed` 警告。
5. Audit 仍只保存 digest、稳定 code 和 correlation，不保存命令或输出。

## 5. 分批实施与门禁

### Batch 0：先补失败测试

预计：0.5～1.0 人日。

- 重定向越界、动态重定向、pipeline/conditional 混合副作用。
- npm global offline、pip `--user`、工作区外 target/prefix、install script。
- 真实 Session Run A 提案、Run B 审批执行。
- Run 正常完成后 run-scoped 清理、session-scoped 保留。
- expiry/audit retry 生产消费路径。

门禁：新增用例必须在当前实现上稳定失败。

### Batch 1：Parser 与 effect analyzer

预计：1.5～2.5 人日。

- 扩展 Parsed DTO 和 PowerShell adapter。
- 补齐重定向、连接符和依赖安装语义。
- 更新 Frozen digest mutation tests 和安全 corpus。

门禁：C-01、C-02 全部通过，且未知/动态输入保持 ask/deny。

### Batch 2：审批恢复生命线

预计：1.0～1.5 人日。

- 区分 source 与 operation correlation。
- 恢复冻结 subject 后重检，不在 Run B 重新规范化。
- 增加真实 Session + ToolRuntime 契约测试。

门禁：Run A -> approve -> Run B 成功；actor/session/revision/version/settings 任一不匹配仍 fail closed；authorization 仍单次消费。

### Batch 3：资源 finalizer 与审计健康

预计：1.0～1.5 人日。

- 建立所有 Run 终止路径共用 finalizer。
- 接入审计健康、关闭重试和 expiry loop 容错。
- 补齐正常完成、取消、关闭、过期和竞态测试。

门禁：run scope 不跨 turn；session scope 按设计保留；每个资源只有一份终态审计。

### Batch 4：全量门禁与文档

预计：1.0～1.5 人日，不含等待外部授权的日历时间。

1. 非集成全量测试、Import Linter、compile、`git diff --check`。
2. Docker SSH 4 项集成测试并保存可追踪日志。
3. FakeLLM/脱敏 replay：Tetris、UDP、Fault 01～03。
4. 获得明确外发授权后，在无秘密临时 workspace 执行真实 LLM CLI。
5. 更新实施记录、Phase 4.5 指南和顶层蓝图状态。

门禁：所有证据包含 commit、命令、环境、passed/skipped/deselected、provider/model 和 transcript 引用。

## 6. 工作量评估

### 6.1 人日估算

| 工作包 | P50 | P80 | 主要不确定性 |
|---|---:|---:|---|
| 失败测试与安全 corpus | 0.5 | 1.0 | PowerShell AST fixture 与竞态稳定性 |
| Parser/effect 修复 | 1.5 | 2.5 | redirection AST 类型、依赖命令参数语义 |
| Run A/Run B 审批恢复 | 1.0 | 1.5 | permission snapshot 与 correlation 迁移范围 |
| Run finalizer/审计健康 | 1.0 | 1.5 | 取消、kill、timeout、close 竞态 |
| 全量、Docker、replay、文档 | 1.0 | 1.5 | Docker 环境和外部 provider 稳定性 |
| 独立代码复核与修正余量 | 0.5 | 1.0 | 安全审查反馈 |
| **合计** | **5.5 人日** | **9.0 人日** | 不含外部授权等待时间 |

推荐承诺口径为 **7～9 人日**。一名熟悉现有代码的工程师预计需要 **1.5～2 个工作周**；两名工程师可并行 Parser/corpus 与审批/生命周期，但共享合同和最终回归存在串行依赖，预计 **4～6 个工作日、总投入仍约 7～10 人日**。

### 6.2 估算边界

估算包含代码、测试、Docker、FakeLLM replay、文档和一次独立复核；不包含：

- 等待真实 LLM 外部数据发送授权的日历时间；
- 新增 OS sandbox、低权限账户或容器化本地 executor；
- cmd/bash 新方言自动放行；
- 插件市场、持久化 Session 或新的业务 Tool。

如实施中决定同时消除 Windows Job Object“进程启动后再入 Job”的极短竞态，应作为独立硬化项增加约 **0.5～1.0 人日**，不与本轮四条必修生命线混在同一验收结论中。

## 7. 完成定义

Phase 4.5 只有同时满足以下条件才可更新顶层状态：

1. C-01～C-05 均有旧实现失败、新实现通过的测试证据。
2. 重定向、global/offline install、动态路径和未知副作用不再自动放行。
3. 本地 call approval 的真实 Run A -> Run B 成功，篡改和重放继续失败。
4. run-scoped 资源不跨 turn，session-scoped 资源在 close/expire/shutdown 完整结算。
5. 审计失败有生产可见健康状态和有界重试。
6. 非集成、Docker、FakeLLM replay 和获授权后的真实 LLM CLI 证据完整。
7. 文档继续明确软件治理不等价于 OS sandbox 或生产安全认证。

完成前，顶层蓝图应继续保持“Phase 4.5 当前阶段”；可以把旧实施指南的“待实施”修正为“主体已实施，最终收尾中”，但不能提前写为“已完成”。

## 8. 2026-08-07 最终实施与验收记录

### 8.1 实施结果

C-01～C-05 已全部关闭：

1. PowerShell adapter 直接读取 `CommandBaseAst.Redirections`；文件重定向目标进入冻结路径事实，动态或未知重定向 fail closed。
2. npm 全局安装、未禁用 lifecycle script 的安装，以及 pip 隐式环境、`--user`、可能执行 build backend 的安装不再因离线参数自动放行；`--prefix`、`--root`、`--target` 进入路径边界判断。
3. 本地审批恢复先校验当前 parser、settings、policy 和 executor，再恢复 `LocalCallApprovalSubject.execution`；真实 Run A 提案、Run B 执行通过，原 ActionPlan hash 和一次性授权语义保持不变。
4. Session Run 采用单一 shielded finalizer；完成、失败、预算终止和取消都会结算 `retention_scope=run`，只有显式 `session` 可跨 turn。
5. 应用关闭执行最多三次审计终态重试，剩余问题以 close error 明确暴露；expiry coordinator 单次扫描失败后继续运行。

实现仍保留 FleetOps 的精确 ActionPlan hash、单次 authorization 和执行前 Policy 重检。OpenCode 固定提交 `bc2d3df05f882dcc3291208e69881e625fd55c31` 只用于调用身份、pending approval 和统一 cleanup 的架构参考，未引入 wildcard 或永久批准。

### 8.2 最终门禁

```text
非集成全量：270 passed, 4 deselected
Docker SSH：4 passed
Import Linter：1 kept, 0 broken
compileall：通过
git diff --check：通过
Docker 最终状态：app-01、app-02、data-01、gateway-01 全部 healthy
```

真实 LLM CLI 已获得用户明确外发授权，provider/model 为 `api.deepseek.com / deepseek-v4-pro`：

- Tetris：生成 `tetris_smoke.py`，模型验证与独立 `py_compile` 均通过；transcript `faults/transcripts/20260807T061634.129837Z_demo_6c5d50261f67.jsonl`。
- UDP：3 个标准库脚本编译通过，显式 `retention_scope=session`，观察到 3 个回环包并终止完整进程树；transcript `faults/transcripts/20260807T060232.625291Z_demo_d92baddfdf3e.jsonl`。
- Fault 01：精确 Supervisor 恢复后状态 `RUNNING`、回环 HTTP 200；transcript `faults/transcripts/20260807T060714.151922Z_demo_6d49ff988291.jsonl`。
- Fault 02：固定 helper 恢复权限为 755，服务 `RUNNING`；transcript `faults/transcripts/20260807T060922.862072Z_demo_8d6f2f38b161.jsonl`。
- Fault 03：固定 helper、`step_result` 语法证据和回环 HTTP 200 全部通过；transcript `faults/transcripts/20260807T061438.884382Z_demo_b665ac37eaea.jsonl`。

五份通过 transcript 的精确 API Key 命中数为 0，`BEGIN PRIVATE KEY` 标记数为 0。外部 provider 的一次 120 秒超时、两次模型生成越界/不完整计划均按 fail-closed 停止，未产生未经批准的远程写；这些失败记录作为安全负向证据保留，不计入通过门禁。

### 8.3 完成判定

Phase 4.5 完成定义已全部满足，可以把顶层阶段状态改为“已完成”。该结论只证明既定软件治理与 Demo 门禁闭环，不等价于 OS sandbox、生产部署许可或生产安全认证。A-05 插件框架继续按原决定延期到出现第二类真实 provider 后再评估。
