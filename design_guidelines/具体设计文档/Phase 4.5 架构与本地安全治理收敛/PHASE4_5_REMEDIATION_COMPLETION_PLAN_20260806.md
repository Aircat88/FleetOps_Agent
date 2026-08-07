# Phase 4.5 架构与本地安全治理剩余项整改与完成计划

> 文档状态：代码整改已实施；真实 LLM CLI 外部数据门禁待授权
>
> 编制日期：2026-08-06
>
> 上位约束：[DESIGN.md](../../顶层设计/DESIGN.md)
>
> 原始评审：[PHASE4_PROJECT_ARCHITECTURE_REVIEW_20260806.md](../Phase%204%20CLI%20Demo%20与故障验证/PHASE4_PROJECT_ARCHITECTURE_REVIEW_20260806.md)
>
> 原始实施指南：[PHASE4_5_ARCHITECTURE_OPTIMIZATION_GUIDE.md](PHASE4_5_ARCHITECTURE_OPTIMIZATION_GUIDE.md)
>
> OpenCode 参考：[OPENCODE_SOURCE_RESEARCH_AND_FLEETOPS_REMEDIATION_DESIGN_20260727.md](../Phase%203%20受控执行/OPENCODE_SOURCE_RESEARCH_AND_FLEETOPS_REMEDIATION_DESIGN_20260727.md)

## 1. 执行结论

当前实现已经完成 typed Tool 状态、`NormalizedLocalExecution`、`LocalExecutionPort`、本地 call-level approval、Transcript 写入边界脱敏、行为元数据和 `EnvironmentProfile` 等主体工作，方向与顶层设计一致。但 Phase 4.5 仍不能标记完成，因为剩余问题不是几个独立 bug，而是四个边界尚未真正成立：

1. **命令分析边界仍是字符串启发式。** 路径提取和 effect classifier 用多组正则分别解释同一命令，已经证明会遗漏位置参数中的相对路径。
2. **资源所有权与 OS 执行还在同一 adapter 内。** executor 同时管理子进程、Session owner、输出缓冲、watchdog 和终态，导致 Session 过期、应用关闭和逐资源审计无法由一个应用层事实收口。
3. **审批快照与执行快照仍有可分叉字段。** `settings_digest` 只验长度，executor 使用自己的超时和输出限制；审批对象没有完整绑定实际运行设置。
4. **稳定合同的依赖方向仍可形成环。** `application` 仍导入 `tools.core` 类型，而 `tools.core` 同时导入 application services；全新 Python 进程直接导入 `FleetOpsPolicy` 可触发循环导入。

本计划不建议继续在现有正则、`cleanup_session()` 或空 `step_approvals` 上叠加条件分支。应以“可解析的命令事实、应用层资源事实、单一执行快照、单向导入图”为目标进行替换式收口。

## 2. 事实基线与证据限制

### 2.1 FleetOps 当前可复现事实

- 全量默认测试为 `247 passed, 4 skipped`；4 个 skipped 为需要 `FLEETOPS_RUN_SSH_INTEGRATION=1` 的 Docker SSH 集成测试。
- `pip install -r ..\outside\requirements.txt` 当前被分类为 `local_dependency`，`path_references=()`，工作区边界决策为 `allow`。
- 规范化快照声明 300 秒超时、executor 配置 1 秒超时时，现有 `_validate_execution()` 仍接受该对象。
- Session 过期清理只在后续访问到过期 record 时触发；过期与关闭的进程终止原因都落为 `session_closed`。
- 全新 Python 进程直接导入 `fleetops.application.services.permission_service` 可因 `application -> agent_runtime -> tools.core -> application` 导入环失败。

上述每项都必须先固化为失败测试，再进入生产代码调整。

### 2.2 OpenCode 固定版本证据

本计划只使用已经审阅的 OpenCode 固定提交 [`bc2d3df05f882dcc3291208e69881e625fd55c31`](https://github.com/anomalyco/opencode/tree/bc2d3df05f882dcc3291208e69881e625fd55c31)，不以持续变化的 `main`/`dev` 分支作为验收依据。直接可借鉴的源码事实是：

- ToolPart 使用 `pending -> running -> completed | error` 状态机，模型上下文、CLI 和会话消息从同一事实投影：[`session/processor.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts)。
- abort 会把未完成 ToolPart 收口为 interrupted error，并保持 Tool Call/Result 成对：[`session/message-v2.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/message-v2.ts)。
- permission request 绑定 `session id + message id + call id`，副作用型 Tool 在真正执行前 ask：[`permission/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/permission/index.ts)。
- Tool definition、registry、Session processor 和 permission 分属不同 owner，通过调用上下文传递边界能力，而不让 registry 承担执行和策略。

不照搬 OpenCode 的 pattern-level `always allow`、ruleset 回显、软 step 限制或 coding-agent 信任假设。FleetOps 继续保留更严格的 ActionPlan hash、Session revision、Authorization 单次消费、执行前 Policy 重检和 unknown 不重放。

### 2.3 Codex 参考边界

本次尝试通过 OpenAI 官方 Codex manual 和 Developer Docs MCP 校验当前公开实现，但官方手册请求返回 HTTP 403，当前桌面环境也无法启动 `codex mcp add`；对 `openai/codex` 官方 GitHub 仓库的网络访问同样失败。因此：

- 本计划不宣称任何未验证的 Codex 内部源码结构。
- 只采用当前产品环境已可验证的通用原则：精确目标、执行前授权、权限分层、最小化扩权、对破坏性操作单独审批、完成后明确验证。
- 实施开始前若官方源恢复可用，只针对“命令解析/审批、进程沙箱、取消清理”三条生命线做固定 commit 研究，不延伸为全仓模仿。

## 3. 目标架构与不可变量

### 3.1 目标生命线

```text
untrusted LocalExecuteInput
-> LocalCommandParserPort.parse()
-> ParsedLocalCommand
-> LocalCapabilityAnalyzer.analyze()
-> FrozenLocalExecution
-> PolicyDecision
-> CallApprovalSubject (only when ask)
-> one-time ExecutionAuthorization
-> LocalExecutionService
-> LocalProcessDriverPort
-> ManagedLocalProcess transition
-> ToolResult / model projection / Audit / Session resource snapshot
```

这条生命线只允许一次语法解析、一次语义分析和一份执行快照。Policy、审批、executor、Audit 和投影不得重新解释原始命令。

### 3.2 必须保持的现有不可变量

- 单一 `reason -> invoke_tool -> reason/respond` 循环不变。
- 远程受控写继续使用 step-level ActionPlan、canary、verification 和 unknown 不重放。
- 本地单命令使用 call-level approval，不伪装成远程批计划。
- 未授权、快照不匹配、解析不完整、owner 不匹配和审计失败都 fail closed。
- Evidence、Audit、Session 资源事实不因模型上下文裁剪或 Transcript 脱敏而改变。
- 不增加插件市场、entry points、持久化 Session、新 Agent 循环或业务动作 Tool。
- 软件策略不宣称等价于 OS sandbox。

## 4. 关键架构决策

### D-01 用成熟语法解析替换路径/effect 正则组合

1. 新建窄 `LocalCommandParserPort`，输出 `ParsedLocalCommand`，至少包含 command segment、executable、argument、redirection、pipeline/conditional、string literal/dynamic expression 和 parse diagnostics。
2. PowerShell 使用系统自带的 `System.Management.Automation.Language.Parser.ParseInput()`，不自行编写 PowerShell grammar。本机 PowerShell 7.6.3 验证表明，该 AST 可把 `pip install -r ..\outside\requirements.txt` 解析为 executable、subcommand、parameter 和相对路径字面量。
3. Parser adapter 只运行固定的受信脚本，通过 stdin 传入待分析文本；不得把模型命令插值到 `pwsh -Command` 参数中。
4. 本阶段若没有可验证的 `cmd.exe` 成熟 parser，`cmd` 方言不得进入自动放行。优先删除无真实消费者的 `cmd` 输入选项；若必须保留，则统一分类为 incomplete/unknown 并要求审批或拒绝。
5. 现有 `workspace_guard.py` 的正则路径提取和 `local_execution.py` 的 effect 正则在新 analyzer 通过后删除，不保留新旧双路径或 fallback。

### D-02 effect 从单值枚举升级为“多效果 + 证据 + 完整性”

单个命令可同时产生多类副作用。例如 `npm install` 同时可能包含工作区文件写入、依赖变更、外部网络和 install script 子进程。因此：

```text
LocalExecutionAnalysis
  effects: frozenset[LocalEffect]
  path_references: tuple[LocalPathReference, ...]
  network_references: tuple[NetworkReference, ...]
  evidence: tuple[EffectEvidence, ...]
  completeness: complete | incomplete
  reason_codes: tuple[str, ...]
```

最小 effect 集合为 `workspace_read`、`workspace_write`、`dependency_change`、`external_network`、`persistent_process`、`host`、`service`、`account`、`registry`、`unknown`。Policy 按最高风险 effect 决策，不按首个匹配的正则决策。

自动放行必须同时满足：

- AST 解析成功且 `completeness=complete`；
- 命令和参数语义属于已审阅的低风险分析器；
- 所有路径均可规范化且位于 Session workspace；
- effect 集合不包含网络、持久进程、主机、服务、账户、注册表或 unknown；
- Policy 明确产生稳定 allow reason code。

未识别 launcher、动态展开、嵌套 shell、动态路径、无法判定的参数位置或 parser 版本不匹配一律不得自动放行。

### D-03 一份快照同时绑定命令、分析、owner 和运行设置

用冻结的 Pydantic 边界模型 `FrozenLocalExecution` 替换当前“dataclass + 手工 dict 反序列化 + 分离 settings digest”。Pydantic 在这里合理，因为该对象进入 ActionPlan JSON 快照并从审批边界返回。

快照至少包含：

```text
schema_version
action
shell_dialect
original_command
parsed_command
canonical_cwd
analysis
session_id
source_run_id
source_call_id
retention_scope: run | session
process_id (observe/kill only)
settings: LocalExecutionSettingsSnapshot
parser_id / parser_version
policy_version / executor_version
execution_digest
```

`LocalExecutionSettingsSnapshot` 显式保存 observe window、global timeout、pending/tail output limits、doom-loop threshold 和终止 grace period。它由 bootstrap 从一份受信配置创建，normalizer 与 driver 消费同一对象，不再在 Tool、bootstrap 和 executor 里各写一组默认值。

`execution_digest` 覆盖上述全部执行相关字段，唯一的 hash payload 实现与 ActionPlan hash 使用同一稳定 JSON 编码器。任何字段变化都必须使 digest 变化；执行前要同时校验 schema/version/digest 和当前 adapter 支持能力。

### D-04 Session 资源事实上移到应用层协调器

将当前 `LocalProcessExecutor` 拆成两个真实职责：

1. **`LocalExecutionService`（application）**：实现 `LocalExecutionPort`，持有 `ManagedLocalProcess` 事实、Session/Run owner、retention scope、状态迁移、幂等清理、资源快照和审计。
2. **`WindowsLocalProcessDriver`（infrastructure）**：只负责根据冻结执行参数启动进程、读取管道、等待和使用 Job Object 或等价 Windows 机制终止完整进程树。它不决定 Session owner、Policy 或审批。

`ManagedLocalProcess` 使用显式状态机：

```text
starting -> running -> exited | killed | timed_out | cancelled | failed
```

- 对外 handle 改为不透明 `process_id`，不再使用可重用、可探测的 OS pid 作为授权主键。pid 只作为受控诊断字段。
- `retention_scope=run` 是安全默认；需要跨 turn 保留的 UDP/长运行任务必须在冻结调用中显式声明 `session`。
- `observe`/`kill` 只接收 `process_id`，应用层先校验 Session owner，不向错误 Session 泄漏 pid、命令或是否存在。
- 每个状态迁移都返回 typed transition，ToolResult、Session resource snapshot、Audit 和模型投影由共用 projector 生成。

### D-05 过期从“访问时顺便清理”改为可测试的主动生命周期

新建窄 `SessionExpiryCoordinator`，由 composition root 启动和关闭：

- SessionRepository 提供“查找并 CAS claim 到期 Session”的窄方法，而不让调度器解析 repository 内部存储。
- coordinator 以配置的短周期扫描，过期误差上限进入明确合同和测试。
- claim 成功后调用 `settle_session(session_id, SESSION_EXPIRED)`，获得逐资源终态，再写 `session_expired` 和逐资源审计。
- close、expire、run cancel、application shutdown 使用不同的 typed settlement reason，不再共用硬编码 `session_closed`。
- 清理为幂等操作；部分资源已结束或审计重试不得再次终止或生成矛盾终态。

应用关闭顺序固定为：停止接收新 turn -> 停止 expiry coordinator -> 取消活动 Run -> 结算全部本地资源 -> 关闭远程连接 -> 完成审计/trace flush。

### D-06 本地 call approval 与远程 step approval 使用不同的强类型 subject

不再依赖“`step_approvals == ()` 表示本地 call”这一隐式约定。定义可辨识联合：

```text
ApprovalSubject = LocalCallApprovalSubject | RemoteActionPlanSubject
```

- `LocalCallApprovalSubject` 保存 `FrozenLocalExecution`、execution digest、Policy reason/matched rules 和 call correlation，只支持 approve/reject 整体操作。
- `RemoteActionPlanSubject` 保持现有 step-level 决策和受控写协议。
- Authorization ledger 继续单次消费，但统一绑定 `subject_digest`，而不假设所有对象都是批计划。
- CLI 根据 subject kind 投影，不根据空数组猜测展示粒度。
- 删除没有生产者的 `AUTO_APPROVED` 和 `DENIED`；拒绝是 Approval decision，不是伪造的 step 状态。

### D-07 逐资源终态审计与多投影共用一份事实

增加 `LocalProcessAuditRecord`，至少包含：

```text
event / occurred_at
process_id / pid (optional diagnostic)
session_id / source_run_id / source_call_id
operation_call_id
previous_status / final_status
settlement_reason / error_code
execution_digest / settings_digest
```

Audit 不写原始命令和原始输出；只写 digest、稳定 code 和必要 correlation。原始输出继续通过脱敏 Evidence 边界保存。

启动前的必须审计失败会拒绝启动；进程已发生副作用后的终态审计失败不能伪造回滚，应保留待重试终态和显式 `audit_finalization_failed` 健康错误。

### D-08 消除 application/tools 循环依赖，用工具强制架构

不新建泛化 `common`/`shared` 大杂烩层。按有效责任修正现有边界：

- `TargetResolver` 接收 application-owned `TargetResolutionRequest`，不接收 `tools.core.ToolDefinition`。
- `EvidencePort` 接收 application-owned 脱敏 Evidence DTO，不接收 `tools.core.TargetResult`。
- `ControlledExecutionService` 接收窄 `ExecutionCorrelation`，不接收整个 `ToolExecutionContext`。
- `application` 禁止导入 `fleetops.tools`、`fleetops.agents`和 `fleetops.infrastructure`；`agent_runtime` 保持中立；`infrastructure` 可实现 application ports。
- 取消 `fleetops.agent_runtime.__init__` 的急切重导出副作用，仓内统一使用明确子模块导入。

引入成熟的 `import-linter` 作为开发依赖并在 CI 执行层级合同。引入前先校验当前 Python 3.13 兼容性并锁定版本。保留少量行为测试验证“新同类 Tool 不需修改通用节点”，删除可被别名绕过的具体 Tool 名字纯字符串扫描。

## 5. 分批实施计划

### 批次 0：固化基线与失败证据

**目标**：在生产代码修改前，让每个已知缺口可稳定复现。

1. 为相对位置参数、settings mismatch、直接导入环、无访问 Session 过期、过期原因错记、逐资源 Audit 缺失增加失败测试。
2. 记录当前 commit/worktree、Python/PowerShell/Docker 版本、测试命令和 `247 passed, 4 skipped` 基线。
3. 建立一份不含秘密的命令分析 corpus，每个用例包含方言、原始命令、期望 AST 事实、路径、effect、completeness 和 Policy disposition。

**门禁**：新增测试必须能在旧实现上按预期失败，不允许先修代码再补无效测试。

### 批次 1：先修稳定合同和导入图

**目标**：为 parser、资源 service 和审批 subject 提供可独立导入的位置。

1. 移除 `application -> tools.core` 类型依赖，改为窄 request/DTO/correlation 合同。
2. 处理 `agent_runtime.__init__` 急切导入，添加全新子进程 import smoke tests。
3. 配置 `import-linter`，建立应用层、Runtime、Tool core 和 infrastructure 的强制合同。
4. 本批不改变业务语义，全量测试必须保持。

**门禁**：任意顺序直接导入 application services 成功；`import-linter` 全部合同通过。

### 批次 2：替换命令解析、多 effect 分析和冻结快照

**目标**：一次生成 Policy、审批和执行共享的完整事实。

1. 先完成 PowerShell AST parser adapter 技术 spike：验证无执行、stdin 传输、语法错误、超时、输出上限和平均延迟。本阶段允许每次解析启动固定 `pwsh` 子进程；只有测量证明成本成为问题后，才考虑持久 parser worker。
2. 实现 `ParsedLocalCommand`、`LocalExecutionAnalysis`、`FrozenLocalExecution` 和唯一 digest payload。
3. 实现少量已审阅 semantic analyzer；没有 analyzer 的 executable 返回 incomplete/unknown，不建立“猜测可能安全”的默认分支。
4. Policy 消费多 effect、规范路径和 completeness；Audit 记录分类 reason code 与 execution digest。
5. 删除旧 effect/path 正则主路径、手工 `local_execution_from_dict()` 和独立默认 settings 常量。

**门禁**：安全 corpus 中每项同时断言 parse facts、effects、paths、Policy、approval subject digest、executor snapshot digest 和 Audit reason code。

### 批次 3：建立应用层资源状态机和主动 Session 结算

**目标**：让 Session 真正拥有资源事实，infrastructure 只执行 OS 操作。

1. 引入 `LocalProcessDriverPort`、`LocalExecutionService`、`ManagedLocalProcess`、typed transition/settlement reason 和不透明 `process_id`。
2. 将 Windows 进程启动、pipe 和完整树终止下沉到 driver；优先调研并使用 Windows Job Object，只在实证不可用时保留精确的 `taskkill /T` adapter 实现。
3. Session turn 准入时获取 `SessionResourceSnapshot`，注入 RunContext/上下文投影，后续 turn 不需要依赖模型记住 pid。
4. 实现 run/session/application 幂等结算和逐资源 Audit。
5. 实现 `SessionExpiryCoordinator`、repository due-session claim 和可注入 clock。
6. 删除 infrastructure executor 中的 owner 策略、Session 语义和兼容别名。

**门禁**：跨 turn observe、跨 Session 拒绝、Run cancel、Session close/expire、application shutdown、超时/doom-loop/kill 竞态和 Windows 孙进程树全部产生唯一终态与可关联审计。

### 批次 4：审批 subject、状态投影和元数据收口

**目标**：消除本地/远程审批的隐式空状态，并让 Tool 结果多投影共享同一迁移事实。

1. 引入强类型 `ApprovalSubject` 联合，迁移 approval/authorization/CLI/runtime 消费者。
2. 删除 `AUTO_APPROVED`、`DENIED` 死状态和本地空 step 特判。
3. 为 Tool 行为元数据定义 `StrEnum`/受限值，消除 `"investigation"` 等可拼错的自由字符串；不增加尚无消费者的元数据。
4. 用一个 projector 把 typed local transition 投影为 ToolResult、ToolAttemptRecord、model text、RuntimeEvent 和 Audit，不从 payload 文本反推状态。
5. 保留 `run_summary` 与 `session_run` 的独立用途，为二者增加同一套 session/run/outcome correlation 断言，同一 Run 只生成一份规范终止事实。

**门禁**：Handler -> ToolResult -> model projection -> attempt -> RuntimeEvent -> Audit 状态全链一致；本地 approval UI 只有 call-level，远程仍是 step-level。

### 批次 5：全量回归和 Phase 4.5 正式验收

1. 运行非集成全量测试并记录 passed/skipped/deselected。
2. 启动 Docker demo，以 `FLEETOPS_RUN_SSH_INTEGRATION=1` 运行 4 个 SSH 集成测试。
3. 先使用脚本 FakeLLM/已脱敏 transcript replay 重放 Tetris、UDP 和 Fault 01～03，验证确定性协议，不向外部 provider 发送工作区内容。
4. 真实 LLM CLI 只在获得明确外部数据发送授权后运行；使用隔离且无秘密的临时 workspace，记录 provider/model、commit、profile、transcript 和安全守卫结果。
5. 更新 Phase 4.5 实施指南的阶段状态和完成证据；未通过真实 CLI 门禁时不标记完成。

## 6. 测试与验收矩阵

### 6.1 命令解析与安全矩阵

至少覆盖：

- 工作区文件写入：命名参数、位置参数、重定向、相对路径、绝对路径、`..` 越界。
- 依赖命令：`pip -r`、`python -m pip`、npm local path、global install、URL/Git source、install script、offline/local-only 标志。
- PowerShell 结构：pipeline、`;`、`&&`、redirection、subexpression、variable expansion、splatting、encoded/nested shell。
- 主机效果：service、account、registry、shutdown/disk、scheduled task、persistent child process、external network。
- parser 故障：syntax error、timeout、输出超限、版本不匹配、adapter 不可用。
- 所有用例同时断言 effects、path/network references、completeness、Policy disposition/reason、approval digest、executor digest 和 Audit code。

### 6.2 快照与授权不变量

- 对 `FrozenLocalExecution` 每一执行相关字段做 mutation test，任意变更都必须使 digest 不同或 validation 失败。
- ActionPlan/approval/authorization/executor 所见 `subject_digest/execution_digest/settings` 完全一致。
- Authorization 过期、重放、actor/session/revision 不匹配、parser/policy/executor 版本漂移全部 fail closed。
- 执行前 Policy 重检不重新 parse，只验证冻结事实和当前受信版本。

### 6.3 资源生命周期与竞态

- Fake driver 与 Windows real driver 通过同一 `LocalProcessDriverPort` 合同套件。
- start/observe/kill、exit 0/nonzero、timeout、doom-loop、not-found/owner-mismatch 的 operation status 与 process status 分离正确。
- 同 Session 新 turn 使用 `process_id` observe，不同 Session 只获得统一 unavailable 错误。
- cancel 与 start、kill 与 timeout、close 与 observe、expire 与正常退出并发时，每个资源只有一个终态。
- 时钟超过 Session TTL 后，无需任何后续访问也会在约定扫描误差内结算。
- Windows 子进程树测试必须启动真实孙进程，验证结算后树内全部 pid 不存在。

### 6.4 状态多投影与审计

对每个本地 operation 构建表驱动契约，同时断言：

```text
ManagedLocalProcess transition
== ToolResult.status/error
== model-visible status/error code
== ToolAttemptRecord
== RuntimeEvent
== LocalProcessAuditRecord
```

Transcript 秘密矩阵继续覆盖用户输入、LLM request/response、异常、Tool/Runtime/Product event、Session resource snapshot 和结束原因，Redactor 异常不得回退写原文。

### 6.5 架构合同

- `import-linter` 验证依赖方向，不用源码字符串扫描代替 import graph。
- 全新 Python 子进程以不同顺序导入 application ports/services、agent_runtime、tools.core 和 infrastructure adapter。
- 用一个新的任意同类 Fake Tool 验证通用节点只读行为元数据，新增 Tool 不修改节点的名称分支。
- A-05 触发条件未发生，因此不添加 provider map、plugin loader 或 entry points。

## 7. 文件级变更地图

| 位置 | 预计职责变化 |
|---|---|
| `fleetops/application/ports/local_execution.py` | 收口 parser/driver/resource 稳定合同，引入冻结快照和 typed transition |
| `fleetops/application/services/local_execution.py` | 从正则 classifier 替换为 analyzer + application resource service；若职责过多，按 analyzer/resource 两个真实变化原因拆文件 |
| `fleetops/infrastructure/shell/` | 新增基于 PowerShell 官方 AST 的 parser adapter 和固定受信 parser script |
| `fleetops/infrastructure/local/process_executor.py` | 收缩为 Windows process driver，删除 Session/Policy 语义和兼容别名 |
| `fleetops/agents/fleetops/session_service.py` | 调用应用层资源结算，向 turn 注入 SessionResourceSnapshot |
| `fleetops/infrastructure/session/in_memory.py` | 实现可 CAS claim 的 due-session 查询 |
| `fleetops/bootstrap/application.py` | 唯一 settings snapshot 装配、expiry coordinator 启停和规范关闭顺序 |
| `fleetops/application/services/permission_service.py` | 消费冻结多 effect 分析，不再解析原始本地命令 |
| `fleetops/application/services/action_plan_service.py` | 引入 ApprovalSubject 联合，删除无生产者 step 状态 |
| `fleetops/tools/builtin/local_execute_command.py` | 使用不透明 process_id/retention scope，只调用 LocalExecutionPort 并投影 typed result |
| `fleetops/tools/core/` | 消费稳定 subject/outcome 合同，不导入 infrastructure，不以具体 Tool 名称分支 |
| `fleetops/application/ports/audit.py` | 增加 LocalProcessAuditRecord 和关联字段不变量 |
| `tests/` | 新增 parser corpus、digest mutation、Fake/real driver contract、expiry/race/tree、import-linter 和全链投影契约 |

上表是所有权地图，不是必须一次新建的文件清单。只在一个模块已经存在两个独立变化原因时才拆分，不为追求目录对称建空层。

## 8. 明确禁止的实施方式

- 不得只为 `pip -r` 或 `npm ../path` 再添加两个正则后宣称 A-09 完成。
- 不得只在 `settings_digest` 上比较一个新字符串，却继续让 executor 使用自己的常量。
- 不得在过期访问函数里多调一次 cleanup 来冒充主动 TTL 结算。
- 不得用新 import alias 绕过字符串架构测试，或只修 `__init__.py` 来隐藏 application/tools 反向依赖。
- 不得同时保留 legacy pid 授权和新 process_id 授权两条执行路径。
- 不得把 OpenCode `always allow` 或 coding-agent permission pattern 直接引入运维写操作。
- 不得为了让测试通过而把 unknown/incomplete 从 ask/deny 改为 allow。
- 不得以 Fake 或历史 transcript 通过代替 Docker SSH 和获得授权后的真实 CLI 验收。

## 9. 完成定义

Phase 4.5 只有同时满足以下条件才可从“当前阶段”改为“已完成”：

1. 命令解析主路径使用成熟 parser，自动放行不再依赖有限路径/effect 正则。
2. 已知相对路径依赖安装旁路被阻断，完整安全 corpus 同时验证 Policy、approval、executor 和 Audit。
3. 一份 `FrozenLocalExecution` 包含并绑定完整语法/语义分析、owner、retention 和实际执行 settings，任何篡改都 fail closed。
4. Session 通过应用层 resource service 拥有资源事实；Run cancel、Session close/expire 和 application shutdown 都在明确时限内结算完整进程树。
5. 每个本地资源有唯一终态和逐资源审计，且 ToolResult、模型投影、attempt、event 和 Audit 语义一致。
6. 本地 call approval 与远程 step approval 使用强类型 subject，无死状态、无空数组猜测、无授权重放。
7. `application -> tools.core` 反向依赖和直接导入环消失，`import-linter` 与 fresh-process import tests 通过。
8. Transcript 写入边界脱敏、EnvironmentProfile 一致性、远程 ActionPlan/canary/verification/Evidence 全部无回退。
9. 非集成全量、4 个 Docker SSH 集成测试、Tetris、UDP 和 Fault 01～03 真实 CLI 证据完整，命令、commit、环境、passed/skipped/deselected 数均已记录。
10. 文档继续明确软件治理不是 OS sandbox，不宣称已达到生产安全认证。
11. A-05 只保留触发条件，未提前引入插件框架。

## 10. 实施记录模板

每个批次完成时在本节追加，不覆盖历史记录：

```text
Batch:
Commit:
Date / timezone:
Python / PowerShell / Docker:
Changed contracts:
Deleted legacy paths:
Test commands:
Passed / failed / skipped / deselected:
Docker status:
Real LLM provider/model (or not run + reason):
Transcript/evidence references:
Known residual risks:
Reviewer conclusion:
```

实施时若发现本计划与可验证源码事实冲突，必须先在文档中记录证据、取舍和调整后的合同，不得在代码中静默偏离。

### 10.1 2026-08-06 实施记录

```text
Batch: 0～4 代码整改与本地门禁
Commit: 未提交（保留用户现有工作树与暂存状态）
Date / timezone: 2026-08-06 / Asia/Shanghai
Python / PowerShell / Docker: 当前项目 .venv / 系统 PowerShell AST / 本地 Docker demo
Changed contracts:
  - ParsedLocalCommand / LocalExecutionAnalysis / FrozenLocalExecution
  - LocalExecutionService / WindowsLocalProcessDriver / SessionExpiryCoordinator
  - LocalCallApprovalSubject / RemoteActionPlanSubject / subject_digest
  - LocalProcessAuditRecord / LocalExecutionHealthIssue
  - ToolEffectKind / ToolProgressKind / ToolConvergenceGroup
Deleted legacy paths:
  - 本地命令 effect/path 正则主路径
  - application -> tools.core 反向类型依赖
  - 空 step_approvals 推断本地审批
  - AUTO_APPROVED / DENIED step 死状态
Test commands:
  - .\.venv\Scripts\lint-imports.exe
  - .\.venv\Scripts\python.exe -m pytest -q
  - $env:FLEETOPS_RUN_SSH_INTEGRATION='1'; .\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider --basetemp <new-system-temp> tests/integration/test_ssh_fleetops.py
  - git diff --check
Passed / failed / skipped / deselected: 258 passed / 0 failed / 4 skipped / 0 deselected（非集成全量）
Docker status: 4 passed / 0 failed
Real LLM provider/model: 未运行；尚未取得向外部 provider 发送工作区派生内容的明确授权
Transcript/evidence references: pytest 与 Docker SSH 控制台验收输出；未生成真实 LLM transcript
Known residual risks:
  - 软件治理不等于完整 OS sandbox 或生产安全认证
  - Tetris、UDP、Fault 01～03 真实 LLM CLI 证据仍待外部数据授权
  - A-05 继续延期，未引入插件框架
Reviewer conclusion: 代码与本地/容器门禁已闭环；Phase 4.5 正式完成状态仅待真实 LLM CLI 外部门禁。
```

实施证据补充：真实孙进程测试证明 `taskkill /T /F` 不能可靠终止由
`Start-Process` 派生的后代，因此没有把它保留为经验性 fallback。Windows driver
改用带 `KILL_ON_JOB_CLOSE` 的 Job Object，并通过父、子 PID 均终止的真实测试。

### 10.2 2026-08-07 最终收尾记录

2026-08-07 按 [最终收尾计划](PHASE4_5_FINAL_CLOSURE_PLAN_20260807.md) 继续关闭重定向路径、离线依赖安装、跨 Run 本地审批、正常 Run 资源结算和审计健康生产消费五项缺口。最终结果为：非集成 `270 passed, 4 deselected`，Docker SSH `4 passed`，Import Linter `1 kept, 0 broken`，编译与 `git diff --check` 通过。

取得用户明确外部数据发送授权后，Tetris、UDP、Fault 01～03 已使用真实 `deepseek-v4-pro` CLI 完成验收；通过 transcript 与独立健康复核见最终收尾计划第 8 节。五份通过 transcript 未命中真实 API Key 或私钥标记。至此本文件 10.1 中“仅待真实 LLM CLI”的条件已满足，Phase 4.5 正式完成。
