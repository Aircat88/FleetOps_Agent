# FleetOps Agent 项目架构审查（阶段 4）

> 审查日期：2026-08-06  
> 审查范围：`fleetops/` 全部源码、`config/`、`infra/`、`faults/`、`scripts/`、`tests/` 及阶段 3/4 设计文档  
> 审查方式：静态依赖与主链路追踪、关键状态/失败路径检查、非 Docker 测试基线验证  
> OpenCode 对照基线：`packages/opencode@1.18.7`，commit `bc2d3df05f882dcc3291208e69881e625fd55c31`（沿用项目内已完成的固定版本源码调研）

## 1. 总体结论

FleetOps 已形成唯一 CLI、唯一 Workflow 和统一 `ToolRuntime` 入口，主干方向正确；但 Phase 4 将本地通用执行接入后，出现了若干“结构上统一、语义上双轨”的问题。最优先的风险不是代码文件数量，而是本地进程失败、长任务生命周期、权限分析和 Agent 收敛分别拥有不同事实源。继续按当前方式增加文件 Tool、网络 Tool 或持久化 Session，会放大这些分歧。

本轮共识别 8 个系统级问题：2 个 P0、5 个 P1、1 个 P2。建议先修复 P0 的结果语义与进程生命周期，再收敛依赖方向、能力元数据、权限分析和配置入口；不建议先拆目录或引入新的 Workflow 框架。

自动验证结果为 `230 passed, 4 deselected`（命令：`pytest -m "not integration"`）。该结果不能覆盖下述契约缺口；阶段 4 文档同时明确记录 Fault 02/03 的真实模型闭环仍未通过，因此当前不应标记为最终验收完成。

## 2. 优先级总览

| 编号 | 优先级 | 问题 | 主要审查维度 |
|---|---|---|---|
| A-01 | P0 | 本地命令失败被通用 Runtime 记录为成功 | 数据模型、错误处理、测试 |
| A-02 | P0 | 本地进程生命周期游离于 Session/Run 状态之外 | 状态流转、恢复、降级 |
| A-03 | P1 | 主流程只有一条，但仍按具体 Tool 名称编排语义 | Agent 主流程、可扩展性 |
| A-04 | P1 | `application`、`tools/core` 与基础设施形成反向/双向依赖 | 总体分层、模块边界 |
| A-05 | P1 | Tool 发现机制仅支持仓库内 builtin，依赖容器持续膨胀 | 工具系统、复用性 |
| A-06 | P1 | 本地权限分析和执行参数在多层重复计算 | 配置治理、安全一致性 |
| A-07 | P1 | “逐条审批”模型与实际提案粒度不一致，存在无效状态 | 模型规范、复杂度控制 |
| A-08 | P2 | 环境配置与终止响应存在多个装配/投影所有者 | 配置、错误、可维护性 |

## 3. 详细问题与建议

### A-01（P0）本地命令失败被通用 Runtime 记录为成功

**问题本身**

`local_execute_command` 把 `completed/running/killed/timeout/error` 放在 `LocalExecuteOutput.status` 中，但仍以正常 `ToolHandlerOutcome` 返回。通用 `OutputProcessor` 不读取该业务字段；当 `target_results` 为空时，它固定聚合为 `ToolStatus.SUCCESS`。因此非零退出、找不到进程、输入错误、doom-loop kill 和全局 timeout 都可能形成“外层 success、内层 error”的矛盾结果。

这会直接污染四个下游：模型上下文看到的顶层状态、`ToolAttemptRecord` 的失败指纹、Audit 的 completed/failed 事件，以及 Agent 的收敛判断。当前测试分别覆盖了执行器的 kill/timeout 和 Runtime 的成功命令，却没有覆盖失败状态穿透，所以全量测试仍然通过。

**问题定位范围**

- `fleetops/tools/builtin/local_execute_command.py:120-139, 145-163, 181-194, 197-250`
- `fleetops/tools/core/middleware.py:268-296, 331-390`
- `fleetops/agents/fleetops/convergence.py:49-75`
- `tests/unit/infrastructure/test_local_process_executor.py:40-126`
- `tests/unit/application/test_phase4_local_governance.py:182-300`

**OpenCode 做法与可借鉴点**

OpenCode 将 Tool 调用保存为单一状态机 `pending -> running -> completed | error`，失败由 typed Tool error 进入同一 ToolPart，而不是在成功 payload 内再嵌套一套状态。可借鉴点是“一个权威执行状态，多种投影”，不是照搬其 TypeScript 实现。

**改进建议**

1. 选定 `ToolResult.status` 为唯一权威结果；`LocalExecuteOutput.status` 只保留进程生命周期信息，不能覆盖最终 Tool 成败。
2. 明确映射：正常退出为 `SUCCESS`；非零退出、not-found、doom-loop 和 timeout 为带稳定 `ToolErrorInfo` 的 `FAILED`；显式 kill/取消使用 `CANCELLED` 或明确的非重试失败。`running` 可作为一次成功的“进度观察”，但必须带结构化 process handle 和 progress 标记。
3. 增加 Runtime 级契约测试，至少覆盖 exit 1、无主进程、doom-loop、global timeout、显式 kill，并同时断言 `ToolResult`、模型投影、Audit event 和 `ToolAttemptRecord`。

**验收条件**：任何 `LocalExecuteOutput.status in {"error", "timeout", "killed"}` 均不再产生顶层 `ToolStatus.SUCCESS`；失败可被收敛保护识别。

### A-02（P0）本地进程生命周期游离于 Session/Run 状态之外

**问题本身**

运行中进程、输出缓冲、watchdog、doom-loop 计数和 owner 关系只存在于 `LocalProcessExecutor._processes`。AgentState 仅通过普通 Tool 消息间接保存 pid，SessionRecord 没有活动资源字段；`close_session()` 不终止该 Session 的进程，只有整个 `FleetOpsApplication.close()` 才清理全部进程。

此外，Run 默认 wall budget 为 120 秒，而本地进程硬超时为 300 秒。Run 因预算结束后，子进程仍可继续运行；系统没有明确规定“保留供下一个 turn 观察”还是“随 Run/Session 终止”。这不是持久化 Session 的未来问题，而是当前副作用生命周期缺少所有者。

**问题定位范围**

- `fleetops/infrastructure/local/process_executor.py:75-105, 107-192, 205-225`
- `fleetops/agents/fleetops/state.py:28-43`
- `fleetops/agents/fleetops/session_service.py:527-567`
- `fleetops/bootstrap/application.py:50-65, 102-105`
- `fleetops/config/runtime.py:17-26`

**OpenCode 做法与可借鉴点**

OpenCode 的 SessionProcessor 持有 running ToolPart；abort/清理时将未完成调用结算为 interrupted error，并补齐 Tool call/result 协议。FleetOps 不必复制其恢复假设，但应复制“活动工作属于 Session 生命周期、终止必须落成事实”的原则。

**改进建议**

1. 引入小型 `LocalProcessPort`/`SessionResourceManager`，以 `session_id + call_id` 为所有权键，提供 `observe`、`terminate`、`terminate_owner`；基础设施仅实现进程细节。
2. 在 Session close、cancel、expire 和不可恢复的 Run 终止路径中统一结算活动进程，并写入 typed Tool attempt/event；若产品决定允许跨 turn 继续，则将 handle 和状态显式放入 Session state。
3. 统一 wall budget 与 process timeout 的契约：要么进程超时不超过可观察的 Session 预算，要么明确后台运行状态及后续 turn 的恢复协议。

**验收条件**：关闭、过期或取消一个 Session 后，该 Session 不存在活动子进程；每个被终止进程都有可查询的最终状态和 Audit/事件记录。

### A-03（P1）主流程只有一条，但仍按具体 Tool 名称编排语义

**问题本身**

Workflow 图确实只有 `reason -> invoke_tool -> reason/respond` 一条主链，但收敛、调查次数、上下文保护和终止状态仍通过具体 Tool 名称判断。`InvokeToolNode` 特判远程只读命令，`FleetOpsContextAssembler` 特判环境 Tool，`run_termination` 特判受控写 Tool；架构测试只搜索名称字符串，因此通过导入常量即可绕过“不得按具体工具路由”的约束。

Phase 4 又加入本地通用执行，但系统 Prompt 和 Agent descriptor 仍以“多服务器运维助手”为唯一身份，本地长任务没有进入统一的 effect/progress/termination 模型。结果是图收敛了，行为规则仍分散。

**问题定位范围**

- `fleetops/agents/fleetops/nodes.py:12-20, 131-176`
- `fleetops/agents/fleetops/convergence.py:13-17, 41-50`
- `fleetops/agents/fleetops/context.py:129-139`
- `fleetops/agents/fleetops/run_termination.py:11-55`
- `fleetops/agents/fleetops/prompts.py:3-25`
- `fleetops/agents/fleetops/agent.py:56-65`
- `tests/contract/test_architecture_boundaries.py:67-91`

**OpenCode 做法与可借鉴点**

OpenCode 由 SessionProcessor 按 ToolPart 生命周期和 permission category 处理通用状态；Tool registry/definition 提供能力合同，processor 不依赖产品 Tool 的具体名称。其核心价值是协议驱动，而非名称驱动。

**改进建议**

1. 在 `ToolDefinition` 或独立 `CapabilityBehavior` 中声明最少的通用元数据，例如 `convergence_group`、`progress_kind`、`effect_kind`、`context_retention`；节点只消费元数据。
2. 将 FleetOps 特有的“最多 5 次远程调查”等规则放入可注入的 Agent policy，而不是通用节点或散落常量。
3. Prompt 分成稳定的通用 Agent 行为和 FleetOps 运维治理附录；本地与远程能力均通过可见 Tool 合同说明。
4. 把边界测试升级为 AST/import/对象行为测试，断言节点不读取具体 Tool 名称，而不只搜索字符串。

**验收条件**：新增一个同类只读或受控写 Tool 时，不修改 `nodes.py`、`context.py`、`convergence.py` 或 `run_termination.py`。

### A-04（P1）`application`、`tools/core` 与基础设施形成反向/双向依赖

**问题本身**

当前目录名表达的依赖方向与实际导入不一致：`tools/core` 依赖 application services，并直接依赖 `LocalProcessExecutor`；同时 application ports/services 又依赖 `ToolDefinition`、`TargetResult`、`ToolExecutionContext`。本地 Tool 也直接导入基础设施类型。这样形成 `application <-> tools/core -> infrastructure` 的耦合环，导致 Tool runtime、Policy 和基础设施无法独立替换或复用。

现有架构测试只禁止 application 导入 infrastructure/agents，没有覆盖 application 与 tools/core 的双向关系，因此无法阻止该趋势。

**问题定位范围**

- `fleetops/tools/core/dependencies.py:5-18`
- `fleetops/tools/core/runtime.py:14-43`
- `fleetops/tools/core/middleware.py:18-44`
- `fleetops/tools/builtin/local_execute_command.py:8-19`
- `fleetops/application/ports/evidence.py:8-9`
- `fleetops/application/ports/target_resolver.py:7-8`
- `fleetops/application/services/controlled_execution_service.py:23`
- `fleetops/application/services/inventory_service.py:11`

**OpenCode 做法与可借鉴点**

OpenCode 将 Tool definition、registry、Session tools bridge、permission 和 processor 分配给明确所有者；执行上下文通过接口注入，Tool registry 不直接拥有具体基础设施适配器。可借鉴的是所有权清晰和依赖倒置。

**改进建议**

1. 将 `ToolResult`、`ToolDefinition`、permission clause 等跨层稳定合同放入一个无业务服务依赖的 capability/kernel 包；所有上层围绕该包单向依赖。
2. 为本地执行建立 application port，令 PowerShell 实现留在 infrastructure；builtin Tool 依赖 port，不依赖 concrete class。
3. `tools/core` 不再导入 `ActionPlanService`、`FleetOpsPermissionRequestFactory` 等产品服务；由 bootstrap 传入窄接口，例如 `PermissionAnalyzer`、`ApprovalCoordinator`。
4. 新增 import graph 契约：domain/kernel 不依赖 application/tools/infrastructure；application 和 tool engine 不双向导入；infrastructure 仅实现 ports。

**验收条件**：可在不导入 `fleetops.infrastructure` 和 FleetOps 产品 services 的情况下导入并单测 Tool engine。

### A-05（P1）Tool 发现机制仅支持仓库内 builtin，依赖容器持续膨胀

**问题本身**

`ToolLoader` 固定从 `fleetops.tools.builtin.<name>` 动态导入，`ToolDependencies` 为每类新 Tool 增加具体字段，bootstrap 负责创建所有实现；架构测试还固定断言 builtin 文件全集。该机制是“配置化 builtin allowlist”，不是可插拔能力机制。新增非 SSH/本地进程能力时，需要同时修改 core dependencies、bootstrap、模块集合测试和配置。

**问题定位范围**

- `fleetops/tools/core/loader.py:17-42`
- `fleetops/tools/core/dependencies.py:12-18`
- `fleetops/bootstrap/application.py:84-147`
- `config/agents/fleetops.yaml:1-9`
- `tests/contract/test_architecture_boundaries.py:94-117`

**OpenCode 做法与可借鉴点**

OpenCode 的 registry 统一组装 builtin、custom 和 plugin Tool，并允许插件在明确阶段修改定义；Session tools bridge 只注入调用上下文。可借鉴点是“注册提供者”和“调用上下文”分离。

**改进建议**

1. 短期使用 composition-root factory map：`tool_name -> ToolProvider`，每个 provider 声明自身所需 ports，避免全局依赖袋继续增长。
2. 只有出现真正的仓库外扩展需求时再引入 Python entry points；当前不必提前建设插件市场或热加载。
3. 架构测试改为验证 allowlist、schema hash、重复名称和未知 provider fail-closed，不固定 builtin 文件全集。

**验收条件**：新增一个仅依赖 HTTP port 的 Tool 时，只新增 provider/Tool/config/test，不修改 `ToolDependencies` 和 Tool engine。

### A-06（P1）本地权限分析和执行参数在多层重复计算

**问题本身**

同一本地调用的 action、working directory 和 deny pattern 在 `PermissionRequestFactory`、`FleetOpsPolicy`、Tool Handler 三处解释；working directory 至少解析两次，deny pattern 至少检查两次。预检产生的 `PreparedExecution.permission` 没有携带一个供 Handler 直接使用的规范化执行输入，因此“Policy 审核的路径”和“最终启动进程的路径”依赖各层实现始终一致。

同时观察窗口、全局超时和 doom-loop 阈值分别硬编码在 Tool、bootstrap 和 executor 中；`.env.example` 没有 Phase 4 新增配置项。配置虽有多个 Pydantic Settings 类，但运行时能力仍未形成一个完整快照。

**问题定位范围**

- `fleetops/application/services/permission_service.py:125-158, 576-620`
- `fleetops/application/services/workspace_guard.py:29-86`
- `fleetops/tools/builtin/local_execute_command.py:34, 116-185`
- `fleetops/bootstrap/application.py:99-105`
- `fleetops/infrastructure/local/process_executor.py:16-21`
- `fleetops/config/application.py:8-24`
- `.env.example:12-30`

**OpenCode 做法与可借鉴点**

OpenCode 的副作用 Tool 在执行前通过同一 `ctx.ask()` 关联 permission request 和具体 call；权限结果成为调用生命周期的一部分。FleetOps 应保留更严格的 ActionPlan，但同样需要“审查对象就是执行对象”。

**改进建议**

1. 新增协议级 analyzer：一次生成不可变的 `NormalizedLocalExecution`（action、canonical cwd、command digest、path refs、effect）；Policy 和 Handler 都消费该对象。
2. deny 只在统一治理边界执行。Handler 不再重复策略判断，仅验证不可变输入与执行前条件。
3. 增加 `LocalExecutionSettings`/`ConvergenceSettings`，统一 observation window、hard timeout、doom threshold、output limits；在 RunSpec 或 capability snapshot 中记录版本/摘要。

**验收条件**：从模型参数到进程启动只有一次路径规范化；改变本地执行阈值只需修改一个配置入口。

### A-07（P1）“逐条审批”模型与实际提案粒度不一致，存在无效状态

**问题本身**

设计文档描述一个本地 ActionPlan 可包含多个步骤并混合自动批准、待审批和拒绝；实际实现强制任何 effectful Tool 必须单独调用，而 `LocalExecuteInput` 只包含一个 command，PermissionRequest 也只生成一个本地 clause。因此本地 `/approve-step` 实质上等价于批准整个 Tool call。

`ActionPlanService` 把所有 write clause 一律初始化为 `PENDING`；`AUTO_APPROVED` 和 `DENIED` 在生产代码中从未创建。授权后过滤又显式跳过 `LOCAL_SHELL`。这表明模型引入了比当前语义更多的状态，但没有真实生产者或消费者。

**问题定位范围**

- `fleetops/tools/core/runtime.py:148-163, 335-389`
- `fleetops/tools/builtin/local_execute_command.py:48-55`
- `fleetops/application/services/permission_service.py:125-157`
- `fleetops/application/services/action_plan_service.py:38-43, 189-245`
- `fleetops/console/session.py:121-148, 254-291`
- `design_guidelines/具体设计文档/Phase 4 CLI Demo 与故障验证/PHASE4_IMPLEMENTATION_GUIDE.md:368-449`

**OpenCode 做法与可借鉴点**

OpenCode 的 permission ask 绑定具体 Tool call；FleetOps 的远程批量受控写则有充分理由保留更强的 step-level ActionPlan。两者说明审批粒度应跟执行原子一致，而不是强行统一 UI 名称。

**改进建议**

优先采用简化方案：本地单命令使用 call-level approval；逐条审批仅用于真正包含多个冻结步骤的 remote controlled plan，并删除无生产者的状态。只有确认本地也需要“一次提案、多条命令、部分执行”时，才新增独立 `local_execute_plan` 合同，并复用 ActionPlan 的逐步过滤与 hash，不要让单命令 Tool 假装是批计划。

**验收条件**：每个 approval status 都有明确生产者、状态转换和执行语义；CLI 展示的审批粒度与实际最小执行单元一致。

### A-08（P2）环境配置与终止响应存在多个装配/投影所有者

**问题本身**

CLI 接受任意 `--environment` 并用于展示和 Session spec，但 application 始终按 `FleetOpsSettings` 中固定路径加载 Inventory/Policy；该参数并不选择环境配置。用户可看到 `environment=prod`，底层却仍装配 demo 资产，直到 Tool 解析或 Policy 阶段才失败。

另一方面，预期终止响应可由 `RespondNode`、`FleetOpsAgent._run_state()` 和 `FleetOpsSessionService._execute_claimed()` 三处投影；Run summary 与 Session run audit 也分别由 Agent 和 Session service 写入。`FleetOpsSessionService` 因而同时承担会话 CAS、审批协调、workspace、Run 执行、终止补偿、observer 和 audit，已经成为 800 行以上的高变更中心。

**问题定位范围**

- `fleetops/console/cli.py:30-42, 78-123`
- `fleetops/config/application.py:16-24`
- `fleetops/bootstrap/application.py:79-118, 158-190`
- `fleetops/agents/fleetops/nodes.py:308-329`
- `fleetops/agents/fleetops/agent.py:219-248`
- `fleetops/agents/fleetops/session_service.py:63-91, 569-647`
- `fleetops/application/services/run_audit.py:9-40`

**OpenCode 做法与可借鉴点**

OpenCode 由 SessionProcessor 统一收口 Tool/Run 状态，CLI 和模型消息从同一事实投影。可借鉴的是明确唯一的生命周期所有者，不是把所有代码合并进一个更大的 service。

**改进建议**

1. 启动时先解析 `EnvironmentProfile`，由 profile 一次性确定 inventory、policy、deny patterns、workspace 和环境 kind；未知环境立即拒绝，CLI 只展示已验证 profile。
2. 规定 Workflow/Agent 层唯一生成产品终止响应；Session service 只持久化规范化 `RunOutcome`，不再二次补投影。
3. 按用例拆分 Session service 的内部协作者：`SessionRunCoordinator`、`ApprovalCoordinator`、`SessionLifecycleService`。保持一个对外 facade，避免对 CLI 造成破坏性改造。
4. 合并或明确区分 `run_summary` 与 `session_run` 的审计用途，建立共同 correlation schema，避免消费者自行拼接。

**验收条件**：不存在“CLI environment 与已加载 profile 不一致”；任一终止 code 只有一个响应构造路径；Session facade 的每个用例可用窄依赖独立测试。

## 4. 建议实施顺序

1. **先修契约**：完成 A-01，并把失败穿透测试加入门禁；这是后续收敛、审计和验收可信的前提。
2. **再收生命周期**：完成 A-02，明确 Run/Session/Process 的所有权和关闭语义。
3. **收敛能力内核**：联合处理 A-03、A-04、A-06，以 typed capability/analyzer/port 消除名称特判和重复解析；不改变现有 Workflow 图。
4. **删除伪泛化**：处理 A-07，选择 call-level local approval 或真实 batch local plan，不保留中间态。
5. **最后整理扩展与装配**：处理 A-05、A-08，再考虑仓库外插件或持久化 Session。

每一步都应保持现有 ActionPlan hash、Session revision/CAS、Authorization 单次消费、Policy 执行前重检、远程 unknown 不重放等安全性质不变。

## 5. 验证门禁建议

| 门禁 | 必须新增的验证 |
|---|---|
| Tool 结果合同 | 本地 exit 1/timeout/kill/not-found 从 Handler 到模型投影、Audit、attempt 全链一致 |
| 资源生命周期 | Run cancel、Session close/expire、应用 close 后无 owner 残留进程 |
| 架构边界 | 基于 AST/import graph 的单向依赖测试；禁止节点按具体 Tool 名路由 |
| 权限一致性 | Policy 审核的 canonical cwd/command digest 与 executor 实际接收值完全相同 |
| 审批模型 | 所有状态可达；拒绝步骤绝不执行；单命令 UI 不伪装成多步骤计划 |
| 环境装配 | 未知环境启动即失败；profile、RunSpec、Inventory、Policy 环境严格一致 |
| Phase 4 验收 | 将可确定的 fault helper/plan 合同纳入 pytest；保留真实模型 CLI 为独立发布门禁，Fault 02/03 重跑通过后再更新阶段状态 |

## 6. 本轮不建议事项

- 不新建第二套 Agent loop、local workflow 或 local approval service。
- 不为解决当前边界问题引入完整插件市场、事件溯源框架或分布式队列。
- 不削弱现有精确 ActionPlan/Authorization，以换取 OpenCode 式 pattern-level `always allow`。
- 不先按文件大小机械拆分 `ToolRuntime`/`SessionService`；应先确定状态与职责所有者，再按用例提取。

