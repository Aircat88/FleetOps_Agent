# Phase 4 项目架构审查（2026-08-06，复核修订版）

## 1. 审查结论

Phase 4 的功能演示已经最终验收通过，但这只证明既定 CLI Demo、三个 Docker 故障和两个通用任务达到阶段目标，不能据此宣称系统已可安全用于生产环境。

原评审的 A-01、A-02、A-04、A-06、A-07 成立；A-03、A-05、A-08 的问题依据存在，但应缩小改造范围或降低优先级。本次复核新增 A-09（工作区自动放行无法约束非文件副作用）和 A-10（会话转录缺少统一脱敏）。最终优先级为 3 个 P0、5 个 P1、2 个 P2。

原文关于“Fault 02/03 尚未通过、Phase 4 未完成”的结论已经过时。`PHASE4_IMPLEMENTATION_GUIDE.md` 第 12.1 节已补录真实 CLI 重验：历史验收为 `235 passed`，包含 4 个 Docker SSH 集成测试；Tetris、UDP 与 Fault 01～03 均通过。本次复核采用用户提供的最新本地结果 `231 passed, 4 deselected`，未重新运行 Docker 集成测试。两组结果用途不同，不应相互覆盖。

本轮只修订文档，不修改源码。后续改造纳入 [Phase 4.5 架构与本地安全治理收敛](../Phase%204.5%20架构与本地安全治理收敛/PHASE4_5_ARCHITECTURE_OPTIMIZATION_GUIDE.md)。

## 2. 优先级总览

| 编号 | 级别 | 结论 | 首要处理点 |
|---|---|---|---|
| A-01 | P0 | 成立 | 统一本地执行的顶层 Tool 状态与 typed error |
| A-02 | P0 | 成立 | 让 Session 成为本地进程资源的所有者 |
| A-09 | P0 | 新增、成立 | 工作区放行同时约束路径与非文件副作用 |
| A-03 | P1 | 部分成立 | 只抽取已有消费者需要的行为元数据 |
| A-04 | P1 | 成立 | 先修本地执行 Port 与公共合同的依赖方向 |
| A-06 | P1 | 成立 | 冻结一次规范化的本地执行对象 |
| A-07 | P1 | 成立 | 本地单命令采用 call-level 审批 |
| A-10 | P1 | 新增、成立 | 在转录写入边界统一脱敏 |
| A-05 | P2 | 成立但不紧迫 | 新 Tool 类型出现时才引入 provider map |
| A-08 | P2 | 部分成立 | 启动时校验环境，收敛兜底触发责任与关联字段 |

P0 表示当前实现可能错误表达执行结果、遗留无主副作用或扩大本地执行边界，应在继续扩展产品能力前处理。P1 表示架构和安全治理债务，应在 Phase 4.5 收口。P2 表示问题真实但尚未形成当前阻塞，应按触发条件实施。

## 3. 架构问题与建议

### A-01（P0）本地失败被聚合为 Tool 成功

**问题本身**

`LocalExecuteCommandTool` 把 `error`、`timeout`、`killed` 等进程结果写在 payload 内部，Handler 仍返回普通映射；`ResultAggregationMiddleware` 在没有 `target_results` 时固定构造 `ToolResult.success()`。因此非零退出、超时、doom-loop 或进程不存在可能在顶层表现为成功，继而污染模型投影、失败指纹、Audit 和收敛判断。

**问题定位范围**

- `fleetops/tools/builtin/local_execute_command.py:90-185`
- `fleetops/tools/core/middleware.py:315-346`
- `fleetops/tools/core/types.py:22-27, 88-162`
- `fleetops/infrastructure/local/process_executor.py:104-225`
- `fleetops/agents/fleetops/convergence.py:41-94`

**OpenCode 做法与可借鉴点**

固定版本源码研究显示，OpenCode 以一个 Tool part 状态机表达 `pending -> running -> completed | error`，processor、消息投影和界面读取同一权威状态。FleetOps 可借鉴“一份执行事实、多种投影”，无需照搬其 TypeScript 数据结构。

**改进建议**

1. 允许 Handler 明确返回顶层 `ToolStatus` 与 `ToolErrorInfo`，并以 `ToolResult.status` 作为唯一权威成败；进程状态只描述被管理进程，不覆盖 Tool 操作结果。
2. 明确语义：正常退出为成功；非零退出、timeout、doom-loop、进程不存在为失败；Run/Session 取消为取消。Agent 主动请求 `kill` 且成功时，“终止操作”本身为成功，同时在数据中记录目标进程最终为 `killed`，不能把所有 `killed` 一律判为失败。
3. 增加从 Handler 到模型投影、Audit、`ToolAttemptRecord` 的全链契约测试。

**验收条件**：exit 1、timeout、doom-loop、not-found 不产生顶层成功；显式 kill 成功同时准确表达“操作成功”和“进程已终止”；四种投影读取同一权威结果。

### A-02（P0）本地进程生命周期游离于 Session/Run

**问题本身**

运行进程、输出缓冲、watchdog、doom-loop 计数和 owner 关系只存在于 `LocalProcessExecutor._processes`。Session 关闭不清理其资源，应用关闭才统一清理；Run wall budget 又短于进程硬超时。系统没有明确规定 Run 取消、Session 关闭或过期时如何结算子进程，也没有可跨 turn 查询的 Session 级所有权。

**问题定位范围**

- `fleetops/infrastructure/local/process_executor.py:75-225`
- `fleetops/agents/fleetops/state.py:28-43`
- `fleetops/agents/fleetops/session_service.py:527-567`
- `fleetops/bootstrap/application.py:50-65, 102-105`
- `fleetops/config/runtime.py:17-26`

**OpenCode 做法与可借鉴点**

OpenCode 的 SessionProcessor 持有运行中的 Tool part，abort/清理会把未完成调用结算为 interrupted error 并保持调用结果协议完整。可借鉴的是“活动工作归属 Session，终止必须落成可查询事实”。

**改进建议**

1. 引入窄的本地执行 Port 与 Session 资源协调器。所有权主键使用 `session_id`；`run_id`、原始 `call_id` 作为来源和关联字段，不能把新一轮 `call_id` 当 owner，否则后续 turn 无法观察旧进程。
2. 明确跨 turn 保留策略，以及 Run cancel、Session close、Session expire、应用关闭的结算矩阵；close/expire 必须终止该 Session 的完整子进程树。
3. 终止、超时和清理都写入最终 Tool 状态与 Audit，并覆盖 Windows 子进程树和孤儿进程测试。

**验收条件**：同一 Session 后续 turn 可观察其旧进程；其他 Session 不可访问；cancel/close/expire 后无该 owner 的活动进程树，每个资源都有最终状态和关联审计。

### A-03（P1）通用编排仍混入具体 Tool 名称，但不应全面禁止产品特例

**问题本身**

Workflow 已收敛为 `reason -> invoke_tool -> reason/respond`，但收敛次数、进度判断和终止语义仍有具体 Tool 名称判断，字符串搜索式架构测试也容易被常量导入绕过。问题在于通用节点依赖具体实现身份，而不是所有名称判断都不合法：例如 FleetOps 对环境上下文的保留属于明确产品策略，可以引用具体能力，只要不改变通用 Runtime 的控制流。

**问题定位范围**

- `fleetops/agents/fleetops/nodes.py:12-20, 131-176`
- `fleetops/agents/fleetops/convergence.py:13-17, 41-50`
- `fleetops/agents/fleetops/context.py:129-139`
- `fleetops/agents/fleetops/run_termination.py:11-55`
- `tests/contract/test_architecture_boundaries.py:67-91`

**OpenCode 做法与可借鉴点**

OpenCode 的 processor 消费 Tool part 生命周期与权限类别，registry/definition 提供能力合同。可借鉴的是让通用生命周期由协议驱动，同时允许产品层保留有明确责任人的策略。

**改进建议**

1. 只抽取已有消费者需要的 `effect_kind`、`progress_kind`、`convergence_group`，不一次引入 `context_retention` 等尚无稳定消费者的字段。
2. 通用节点只读取元数据；FleetOps 特有上下文保护留在产品 policy，并在测试中明确其允许边界。
3. 架构测试改为 AST/import/行为测试，防止通用节点通过别名读取具体 Tool 身份。

**验收条件**：新增同类执行 Tool 时不修改通用节点的名称分支；产品特例有明确 owner、理由和行为测试。

### A-04（P1）`application`、`tools/core` 与基础设施形成双向依赖

**问题本身**

`tools/core` 依赖 application services 并直接依赖 `LocalProcessExecutor`，application ports/services 又依赖 Tool 类型，本地 Tool 也直接导入基础设施实现。目录表达的依赖方向与实际 import graph 不一致，使 Tool engine、Policy 和执行器难以独立替换与测试。

**问题定位范围**

- `fleetops/tools/core/dependencies.py:5-18`
- `fleetops/tools/core/types.py:15-19`
- `fleetops/tools/core/runtime.py:14-43`
- `fleetops/tools/core/middleware.py:18-44`
- `fleetops/tools/builtin/local_execute_command.py:8-19`
- `fleetops/application/ports/evidence.py:8-9`
- `fleetops/application/ports/target_resolver.py:7-8`

**OpenCode 做法与可借鉴点**

OpenCode 将 Tool definition、registry、Session bridge、permission 和 processor 分配给不同所有者，通过执行上下文注入边界能力。可借鉴的是所有权和依赖倒置，而非复制其目录结构。

**改进建议**

先把本地执行 Port 和 `ToolResult`/typed error 等稳定合同移到无基础设施依赖的边界，再让 bootstrap 注入实现；本阶段不搬迁全仓模块，也不把 A-03、A-04、A-06 合并成一次大重构。新增 import graph 契约，阻止 application 与 tool engine 继续双向增长。

**验收条件**：本地 Tool 和其治理服务可用 Fake Port 单测；导入 Tool 稳定合同不触发具体 infrastructure 或产品 service。

### A-05（P2）Tool 发现仍是固定 builtin allowlist

**问题本身**

`ToolLoader` 固定导入 `fleetops.tools.builtin.<name>`，依赖袋和固定文件全集测试会随能力类型扩张。它是受审阅 builtin allowlist，不是开放插件机制。不过 Phase 4 明确不建设插件市场，当前 Tool 数量尚不足以证明需要立刻改造。

**问题定位范围**

- `fleetops/tools/core/loader.py:17-42`
- `fleetops/tools/core/dependencies.py:12-18`
- `fleetops/bootstrap/application.py:84-147`
- `tests/contract/test_architecture_boundaries.py:94-117`

**OpenCode 做法与可借鉴点**

OpenCode 的 registry 可组装 builtin、custom 和 plugin Tool，并把 provider 注册与调用上下文分开。FleetOps 当前只借鉴这条分离原则，不提前复制插件生态。

**改进建议**

把“出现下一个需要全新依赖类型的 Tool”设为触发条件，届时在 composition root 引入 `tool_name -> provider` map，并改测 allowlist、重复名称、未知 provider 和 schema。现在不引入 entry points、热加载或插件市场。

**验收条件**：未触发前保持现状并记录债务；触发后新增能力不再扩大全局 `ToolDependencies`。

### A-06（P1）审批、Policy 与执行重复解析本地参数

**问题本身**

同一 action、cwd、命令和 deny pattern 在 PermissionRequest、Policy、Handler 多次解释；预检结果没有携带可供执行器直接使用的不可变规范化输入。“被批准的对象”与“实际执行的对象”等价性依赖多处代码长期同步，存在 TOCTOU 和语义漂移风险。执行阈值也散落在 Tool、bootstrap、executor 和配置中。

**问题定位范围**

- `fleetops/application/services/permission_service.py:125-158, 576-620`
- `fleetops/application/services/workspace_guard.py:29-86`
- `fleetops/tools/builtin/local_execute_command.py:34, 116-185`
- `fleetops/bootstrap/application.py:99-105`
- `fleetops/infrastructure/local/process_executor.py:16-21`
- `fleetops/config/application.py:8-24`

**OpenCode 做法与可借鉴点**

OpenCode 将 permission ask 与具体 session/tool call 绑定。FleetOps 应保留更严格的冻结 ActionPlan，同时落实“审批对象就是执行对象”。

**改进建议**

一次生成冻结的 `NormalizedLocalExecution`，至少包含 action、canonical cwd、规范命令/参数、command digest、path refs、effect classification 和来源关联。审批、Policy 与 executor 消费同一对象；策略只在统一治理边界判定，执行器只验证完整性和前置条件。配置快照单独收口，不与 A-03/A-04 打包实施。

**验收条件**：模型参数到进程启动只规范化一次；审批摘要与 executor 输入摘要一致；篡改冻结对象会 fail closed。

### A-07（P1）本地单命令与逐步骤审批模型粒度不一致

**问题本身**

`LocalExecuteInput` 一次只有一条命令，但 UI 把它展示为逐步骤计划；`AUTO_APPROVED`、`DENIED` 缺少实际生产者，本地授权后过滤又被跳过。现有状态空间大于真实执行语义，增加理解和验证成本。

**问题定位范围**

- `fleetops/tools/core/runtime.py:148-163, 335-389`
- `fleetops/tools/builtin/local_execute_command.py:48-55`
- `fleetops/application/services/action_plan_service.py:38-43, 189-245`
- `fleetops/console/session.py:121-148, 254-291`

**OpenCode 做法与可借鉴点**

OpenCode permission ask 绑定具体 Tool call；FleetOps 的远程批量受控写则有理由保留 step-level ActionPlan。审批原子应与执行原子一致。

**改进建议**

本地单命令采用 call-level approval；远程冻结批计划继续采用 step-level approval。删除无生产者状态，或先证明其真实迁移。只有出现本地批计划需求时，才单独设计 `local_execute_plan`。

**验收条件**：CLI 展示粒度与最小执行单元一致；每个 approval status 都有生产者、消费者和状态转换测试。

### A-08（P2）环境装配不可信，终止兜底触发责任重复

**问题本身**

CLI 的 `--environment` 只改变展示和 RunSpec，应用仍加载固定 demo 配置，可能出现界面宣称 `prod`、实际装配 demo 的情况。终止响应虽有多个触发点，但已共用 `project_run_termination`，因此不能称为三个独立构造器；准确问题是兜底触发责任重复。`run_summary` 与 `session_run` 用途不同，也不应直接合并。

**问题定位范围**

- `fleetops/console/cli.py:30-42, 78-123`
- `fleetops/config/application.py:16-24`
- `fleetops/bootstrap/application.py:79-118, 158-190`
- `fleetops/agents/fleetops/run_termination.py:11-55`
- `fleetops/agents/fleetops/agent.py:219-248`
- `fleetops/agents/fleetops/session_service.py:569-647`
- `fleetops/application/services/run_audit.py:9-40`

**OpenCode 做法与可借鉴点**

OpenCode 让 SessionProcessor 收口生命周期事实，再由不同消费者投影。可借鉴的是唯一事实源和稳定关联，不是强行合并用途不同的记录。

**改进建议**

1. 启动时解析并验证 `EnvironmentProfile`，由其确定 inventory、policy、workspace 与 environment kind；未知或不一致立即失败。
2. 保留共用的 `project_run_termination`，明确 Workflow 主触发点和 Agent/Session 兜底条件，避免同一结果被重复触发。
3. 保留两类 Audit，统一 `session_id`、`run_id`、source call、outcome code 等关联字段。

**验收条件**：CLI 环境与实际 profile 严格一致；同一 Run 只产生一次规范终止事实；两类 Audit 可按统一字段稳定关联。

### A-09（P0）工作区自动放行不能约束非文件副作用

**问题本身**

`evaluate_local_permission()` 只验证 cwd、动态路径表达式和有限的显式路径引用，未识别副作用类型。只要 cwd 位于工作区且未命中 deny pattern，`npm install -g`、服务/账户/注册表操作、外部网络调用、持久进程或未知解释器都可能被判为 `allow`。现有测试还明确把工作区内 `npm install` 作为自动放行样例，证明该规则是路径治理，不是主机能力隔离。

**问题定位范围**

- `fleetops/application/services/workspace_guard.py:9-50`
- `fleetops/application/services/permission_service.py:576-620`
- `config/policies/deny_patterns.yaml`
- `tests/unit/application/test_phase4_local_governance.py:82-126`

**OpenCode 做法与可借鉴点**

OpenCode permission 以能力类别和 pattern 对调用进行 ask，但其 `always allow` 适合交互式编码助手，不足以直接满足 FleetOps 的主机治理目标。可借鉴“先分类再询问、权限绑定具体调用”，不能用其模式匹配替代 OS 隔离。

**改进建议**

1. 在 A-06 的规范化边界增加可审计的 effect classification。主机、账户、服务、注册表、全局安装、外部网络、持久进程和未知解释器默认要求审批；明确禁止项直接拒绝；只有已识别且限制在工作区内的低风险效果自动放行。
2. 采用 allow/ask/deny 三态并保留稳定 reason code；未知分类必须 fail closed 到 ask 或 deny。
3. 对外文档明确：这是软件治理层，不是 OS sandbox。生产执行仍需低权限账户、容器/Job Object、网络与系统策略等隔离。

**验收条件**：`npm install -g`、服务、账户、注册表、外网、持久进程和未知解释器均不会因 cwd 在工作区而自动放行；分类结果、审批对象和实际执行对象一致；测试同时覆盖允许、询问和拒绝。

### A-10（P1）会话转录没有统一脱敏边界

**问题本身**

`SessionTranscript.record()` 将任意数据直接 JSON 序列化并写盘；`ConsoleIO` 记录用户输入和输出，`ConsoleTracePrinter` 原样记录 LLM 请求、响应和异常，Runtime/Product event 也进入同一文件。应用虽然为 Evidence/ToolResult 装配 `SecretRedactor`，但该 redactor 没有注入 Transcript。当前样例未发现密钥，只能证明样例干净，不能证明机制安全。

**问题定位范围**

- `fleetops/console/transcript.py:14-74`
- `fleetops/console/display.py:45-56, 81-140, 183-204`
- `fleetops/console/cli.py:79-105, 132-150`
- `fleetops/security/redaction.py:6-26`
- `tests/unit/console/test_console.py:343-389`

**OpenCode 做法与可借鉴点**

现有固定版本研究没有给出可直接复用、覆盖 FleetOps JSONL 转录边界的统一方案，因此不把 OpenCode 当作该问题的充分依据。这里应采用通用安全工程原则：持久化边界默认最小披露，先脱敏再落盘。

**改进建议**

1. 向 `SessionTranscript` 注入统一 Redactor，在 `record()` 写入边界递归处理字符串值；调用方不各自实现脱敏。
2. 覆盖显式 secrets、API key、Bearer token、私钥和命令参数秘密；保留字段结构、事件名与关联 ID，避免破坏可诊断性。
3. 明确原始敏感调试数据默认不落盘；如未来确有需要，应使用独立受控通道、最短保留期和显式授权。

**验收条件**：上述秘密出现在用户输入、LLM request/response、Tool event、异常或嵌套集合中时，JSONL 均不含原文；脱敏失败不得静默回退为原文写入。

## 4. Phase 4.5 实施顺序

1. **第一批：本地安全与生命周期闭环。** 同步处理 A-09、A-01、A-02；只引入 A-06 中保障“审查对象就是执行对象”所需的 `NormalizedLocalExecution`，不扩成通用能力内核重构。
2. **第二批：持久化与审批边界。** 完成 A-10、A-07，并以本地执行 Port 和公共结果合同为范围渐进处理 A-04。
3. **第三批：主流程与装配收口。** 窄化处理 A-03、A-08；只增加真实消费者需要的元数据和关联字段。
4. **触发式延期。** A-05 等出现下一种全新 Tool 依赖类型后再实施，不阻塞 Phase 4.5 完成。

每批都必须保持现有 Session revision/CAS、ActionPlan hash、Authorization 单次消费、Policy 执行前重检、远程 unknown 不自动重放和远程 step-level 审批不变。

## 5. 验证门禁

| 门禁 | 必须新增的验证 |
|---|---|
| 本地副作用治理 | 工作区内的 global install、服务、账户、注册表、网络、持久进程、未知解释器不能自动放行 |
| Tool 结果合同 | exit 1、timeout、doom-loop、not-found、显式 kill 从 Handler 到模型、Audit、attempt 全链一致 |
| 资源生命周期 | 跨 turn 观察；跨 Session 拒绝；Run cancel、Session close/expire、应用 close 后无 owner 残留进程树 |
| 执行对象一致性 | Policy、审批、executor 接收同一 canonical cwd、command digest 与 effect classification |
| 转录脱敏 | API key、Bearer token、私钥、显式 secret 和命令参数秘密覆盖所有 JSONL 事件入口 |
| 审批粒度 | 本地 call-level、远程 step-level；每个状态可达且拒绝项不执行 |
| 架构边界 | 本地 Tool 依赖 Port；通用节点不按具体 Tool 名路由；产品特例有明确测试 |
| 环境与审计 | 未知环境启动即失败；终止事实唯一；两类 Audit 可用统一 correlation 字段关联 |
| 回归 | 非集成测试、Docker SSH 集成测试、两个通用任务和三个故障 CLI 场景均不回退 |

## 6. 本轮不建议事项

- 不新建第二套 Agent loop、local workflow 或并行 approval service。
- 不一次搬迁全仓目录或同时重构 A-03/A-04/A-06。
- 不建设插件市场、entry points、热加载、事件溯源框架或分布式队列。
- 不把工作区路径分析宣传成 OS sandbox，也不以更多正则替代低权限和进程隔离。
- 不合并用途不同的 `run_summary` 与 `session_run`，只统一关联合同。
- 不削弱远程精确 ActionPlan/Authorization 来换取 pattern-level 的永久放行。

## 7. OpenCode 参考边界

本评审复用仓库内 [OpenCode 源码研究与 FleetOps 修复设计](../Phase%203%20受控执行/OPENCODE_SOURCE_RESEARCH_AND_FLEETOPS_REMEDIATION_DESIGN_20260727.md)，参考提交为 `bc2d3df05f882dcc3291208e69881e625fd55c31`。可复用的是单一 Tool 生命周期、Session 所有权、permission 与具体调用绑定、注册和执行上下文分离；不可直接照搬的是弱于 FleetOps 精确计划的 pattern-level 永久授权，以及不能替代操作系统隔离的应用层权限模型。
