# FleetOps Phase 3 受控执行闭环实施指南

> 文档状态：正式 Phase 3 当前唯一开发基线
>
> 更新时间：2026-07-27
>
> 代码事实基线：`6328b89fe559a738c70b1ca371de49105dcf3552` 及其后的工作区变更
>
> 上位约束：[FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)
>
> Runtime 基线：[AGENT_RUNTIME_ARCHITECTURE.md](../Phase%200～1%20基础能力维护/AGENT_RUNTIME_ARCHITECTURE.md)
>
> 前置治理基线：[MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md](../Phase%203%20开工前置重构/MATURE_AGENT_COMMAND_EXECUTION_ARCHITECTURE_UPGRADE_GUIDE.md#phase3-prerequisites)
>
> Session 基线：[SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md](../Phase%202.5%20Session%20v1/SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md#25-phase-3-如何复用-session-v1)

## 1. 文档用途与实施口径

本文不是方向讨论稿，而是 Phase 3 的直接开发合同。开发人员应按本文的任务顺序修改代码、补齐测试，并以第 18 章的完成定义决定是否结束 Phase 3。

事实优先级如下：

1. 当前仓库中的公开类型、调用路径和测试是实现事实；
2. [FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md) 是产品与安全上位约束；
3. 本文规定 Phase 3 在当前实现之上的增量设计；
4. 其他旧实施文档若仍把已完成的前置治理能力写成未来任务，以本文和当前代码为准。

每个开发批次开始和结束时都必须从仓库根目录运行：

```powershell
.\scripts\test.ps1
```

本文更新时的默认基线为 `158 passed, 2 deselected`。两个显式隔离的测试依赖真实 Docker/SSH 演示环境，不得用默认测试通过替代真实集成验收。

## 2. 当前代码事实

### 2.1 最近一次提交已经完成的能力

提交 `6328b89` 已完成 Phase 3 开工前置重构。以下能力是 Phase 3 必须复用的基线，不得重复建设第二套：

| 已有能力 | 当前实现 | Phase 3 使用方式 |
|---|---|---|
| 统一 Tool 生命周期 | `fleetops/tools/core/runtime.py` | 所有模型可见写 Tool 继续经过 `ToolRuntime` |
| 两阶段执行 | `prepare_many()`、`PreparedExecution`、`execute_authorized_plan()` | Run A 形成计划，Run B 执行授权计划 |
| 三态 Policy | `PolicyDisposition.ALLOW / REQUIRE_APPROVAL / DENY` | 写操作只能命中 `REQUIRE_APPROVAL` |
| 协议中立权限请求 | `PermissionRequest`、`ResourceRef`、`CapabilityProtocol` | 受控 Shell 使用 `CONTROLLED_SHELL`，不按 Tool 名称分支 |
| Bash AST Parser | `TreeSitterBashParser` | 审批前和执行前使用同一解析器重算规范结构 |
| 计划与审批 | `ActionPlan`、`ApprovalRecord`、`ExecutionAuthorization` | 保留现有哈希信封和单次授权语义 |
| 审批 Directive | `ToolDirective.AWAIT_APPROVAL`、`ApprovalRequest` | ToolRuntime 产生；模型不能直接声明 |
| Session 审批状态 | `SessionStatus.AWAITING_APPROVAL` | 继续使用 Session CAS 和类型化 approve/deny |
| Run B 恢复 | `FleetOpsAgent.resume_authorized_plan()` | 不重新让 LLM 生成写命令 |
| 受控远程传输 | `ControlledShellCommand`、`run_shell()` | 写命令单次下发，不复用只读重试 |
| unknown 基础语义 | `DispatchStatus`、`EffectStatus` | started 后超时或断流必须停止扩散 |
| 低权限演示环境 | `infra/demo` | 使用非 root `fleetops`、严格 known_hosts 和两种真实管理机制 |

当前版本标识为：

```text
Agent             fleetops / 3.0.0
Prompt            fleetops-main-v3
Policy            fleetops-command-policy-v2
Parser            tree-sitter-bash / 0.25.1/fleetops-bash-subset-v1
Executor          fleetops-tool-executor-v2
ActionPlan        action-plan-v1
```

这些版本在 Phase 3 修改相应合同后必须递增，并通过 RunSpec、ActionPlan 或 PermissionRequest 进入冻结快照。

### 2.2 当前明确尚未完成的能力

当前仓库仍是只读产品基线：

- `config/agents/fleetops.yaml` 只暴露四个只读 Tool；
- `fleetops/tools/builtin/` 中不存在模型可见的通用写 Tool；
- 现有 `ActionPlan.validated_arguments` 还没有承载正式的多步 canary/验证 Schema；
- `FleetOpsPermissionRequestFactory` 尚未完整提取受控写步骤的工作目录、逐步超时、服务资源和 Inventory 快照；
- `FleetOpsPolicy` 尚无可加载、版本化的 Phase 3 写规则配置；
- 尚无 canary、批次、恢复验证和停止扩散的确定性 Application Service；
- Audit 只有 Tool 级事件，缺少逐写步骤、逐验证步骤及最终计划关联；
- ProductEvent 和 CLI 尚未完整展示计划、执行进度、验证、停止和 unknown；
- 真实模型尚未通过两种管理方式的完整写闭环。

以上内容才是正式 Phase 3 的开发范围。

### 2.3 对旧版指南的明确纠偏

- `AWAIT_APPROVAL`、`awaiting_approval`、类型化 approve/deny、ActionPlan、Approval 和 Authorization 已存在，不再列为 Phase 3A 新建任务。
- 不新增 `application/services/approval_service.py`。现阶段继续保留 `ApprovalService` 在 `action_plan_service.py` 中，除非实现过程中出现独立持久化边界。
- 不新增 `command_policy_service.py`。当前所有权是 `application/services/permission_service.py`；只在该文件已经无法保持单一职责时再拆分。
- 不新增第二个 Workflow 或业务动作 Node。canary 与验证是一次已授权 Tool 执行内部的确定性 Application Service 编排。
- 演示环境的两种真实管理方式是“用户级 Supervisor 管理 order-service”和“受限 sudoers 执行 Nginx reload”，不是 Docker CLI 与 systemd。systemd 只保留为未来真实 Linux 主机或合同测试场景。
- Phase 3 的完整审批执行只能通过唯一的 `fleetops-console` 内存 Session 完成；不保留 one-shot 或阶段性 CLI 作为写闭环入口。

## 3. 阶段目标

Phase 3 要让 FleetOps 第一次安全地完成真实写操作，同时保持“模型生成具体方案、框架治理方案”的 Agent 范式。

本阶段的产品验收场景是：

> 用户要求恢复或重启测试环境中的服务。LLM 先查询可信 Inventory，再用现有动态只读 Tool 调查实际管理方式；事实充分后，通过一个通用受控 Shell Tool 提交完整的写命令、canary、验证和停止方案。FleetOps 解析并检查全部命令，将精确内容冻结为 ActionPlan。用户通过类型化入口批准后，新 Run 只执行同一份计划，先 canary、验证通过后再继续，并把结果、Evidence 与 Audit 返回主循环解释。

“服务生命周期操作”只是当前 Policy 允许申请审批的风险范围，不是专用 Tool，也不是 Handler 中的固定命令映射。

## 4. 不可违背的边界

### 4.1 LLM 的职责

- 理解用户目标并决定是否需要外部事实；
- 查询 Inventory，使用只读命令调查部署方式和当前状态；
- 选择 Supervisor、Nginx、systemd 或其他真实可用方法；
- 一次性生成全部写步骤、目标、工作目录、超时、canary 和验证命令；
- 说明目的、影响和预期结果；
- 根据拒绝、失败或新事实重新规划，但新的写计划必须重新审批。

### 4.2 FleetOps 的职责

- 冻结本 Run 可见的 Tool、Policy、模型和环境快照；
- 解析模型命令并提取目标、命令 pattern、路径、工作目录和资源范围；
- 根据环境、Actor、Inventory、协议、目标和命令范围返回三态 Policy 决定；
- 冻结完整计划并计算稳定哈希；
- 通过 Session CAS、Approval 和单次 Authorization 防止重复执行；
- 按计划顺序执行 canary、验证和剩余目标；
- 对 failed、unknown、取消、Audit/Evidence 失败执行确定性停止；
- 保存 Evidence/Audit，并将有界、脱敏结果交回模型。

### 4.3 禁止事项

- 新建 `RestartServiceTool`、`RestartOrderServiceTool` 等业务按钮；
- 在 Tool、Agent、Workflow、Runtime 或 Handler 中维护 `service_id → command` 映射；
- 让 Pydantic Schema 承担命令安全 Policy；
- 审批后修改、补充或重新生成写命令；
- 绕过 ToolRuntime 直接调用 `RemoteAccess.run_shell()`；
- root SSH、`sudo ALL`、关闭 host-key 校验或自动提权；
- 对写命令进行自动重试、自动回滚或 unknown 自动补偿；
- 为 Phase 3 新建持久化 Session、消息队列、第二审批模型或长期 Terminal。

## 5. 与当前 Runtime 的端到端集成

### 5.1 Run A：调查、提案与暂停

```text
ReasonNode
→ LLM 调用现有 Inventory/只读命令 Tool，结果进入 State
→ LLM 单独调用 linux_execute_controlled_commands
→ InvokeToolNode
→ ToolRuntime.prepare_many
→ Schema → Inventory Target → CONTROLLED_SHELL Analyzer → Policy
→ REQUIRE_APPROVAL
→ ActionPlanService.create
→ Audit(AWAITING_APPROVAL)
→ ToolOutcome(AWAIT_APPROVAL, ApprovalRequest(plan))
→ State.awaiting_approval
→ SessionStatus.AWAITING_APPROVAL
→ 当前 Run 结束
```

受控写 Tool 必须独占一次模型响应。若同一批次还包含其他 Tool Call，现有 `mixed_suspending_or_effectful_tools` 门禁应在任何 Handler 执行前拒绝整批。

Run A 中写 Tool Handler 的实际调用次数必须为零。

### 5.2 用户批准或拒绝

批准继续复用：

```python
FleetOpsSessionService.approve_action(
    session_id=...,
    plan_id=...,
    action_plan_hash=...,
    actor_id=...,
    expected_revision=...,
)
```

拒绝继续复用 `deny_action()`。自然语言中的“可以”“继续”“确认”不得转换成审批。

### 5.3 Run B：确定性执行与结果解释

```text
Session CAS 抢占 revision
→ ApprovalService.approve 产生 ApprovalRecord + ExecutionAuthorization
→ FleetOpsAgent.resume_authorized_plan
→ ToolRuntime.execute_authorized_plan
→ 计划哈希、Actor、Session、环境、Tool Schema、Parser、Policy、Executor、Inventory 快照重检
→ Policy 必须再次返回 REQUIRE_APPROVAL
→ 原子消费 Authorization
→ Audit(AUTHORIZED)
→ Audit(STARTED)
→ 受控写 Tool Handler
→ ControlledExecutionService
→ ToolOutcome 写回 State
→ LLM 只基于执行事实解释结果或提出新计划
```

Run B 不伪造新的模型 Tool Call。当前 `resume_authorized_plan()` 会把 Run A 中同一 `tool_call_id` 的等待结果替换为最终 Tool Result，使消息历史继续保持一组合法的 assistant Tool Call + role=tool Result。

Run B 完成执行后可以再次调用 LLM 解释结果。由于 RunSpec 的 Tool 集合按 Run 冻结，写 Tool 仍可见；模型若提出新的写方案，只能生成新的 ActionPlan 并再次等待审批，不能直接执行。

## 6. 模型可见受控 Shell Tool 合同

### 6.1 固定名称与文件

新增：

```text
fleetops/tools/builtin/linux_execute_controlled_commands.py
```

固定 Tool 名称：

```text
linux_execute_controlled_commands
```

不要使用“例如”或运行时别名；配置、测试和真实模型评测统一使用这个名称。

### 6.2 ToolDefinition

```python
ToolDefinition(
    name="linux_execute_controlled_commands",
    input_model=ExecuteControlledCommandsInput,
    output_model=ExecuteControlledCommandsOutput,
    read_only=False,
    concurrency_safe=False,
    exclusive=True,
    idempotent=False,
    risk=ToolRisk.HIGH,
    timeout_seconds=110,
    protocol=CapabilityProtocol.CONTROLLED_SHELL,
    target_kind=ToolTargetKind.HOST_SET,
    allowed_directives=frozenset({
        ToolDirective.CONTINUE_REASONING,
        ToolDirective.AWAIT_APPROVAL,
    }),
    max_attempts=1,
)
```

`AWAIT_APPROVAL` 由 ToolRuntime 产生，不由 Handler 返回。Handler 只在授权恢复后返回 `CONTINUE_REASONING`。

### 6.3 输入 Schema

输入模型放在同一 Tool 文件中，使用 `ConfigDict(frozen=True, extra="forbid")`。字段形状如下；实现可使用等价的 Pydantic validator，但不得弱化不变量。

```python
class ControlledCommandSpec(BaseModel):
    executable: str                   # 调查确认的绝对 POSIX 路径
    argv: tuple[str, ...] = ()         # 结构化参数，不接受 Shell 字符串
    elevation: Literal["none", "sudo_non_interactive"] = "none"

class ControlledWriteStep(BaseModel):
    step_id: str
    target_id: str
    command: ControlledCommandSpec     # Runtime 唯一规范化渲染
    timeout_seconds: float             # 1..30
    purpose: str
    expected_effect: str

class VerificationAssertion(BaseModel):
    expected_exit_status: int = 0
    stdout_contains: tuple[str, ...] = ()
    stdout_not_contains: tuple[str, ...] = ()
    stderr_contains: tuple[str, ...] = ()
    stderr_not_contains: tuple[str, ...] = ()

class CommandVerificationStep(BaseModel):
    kind: Literal["command"]
    step_id: str
    target_id: str
    argv: tuple[str, ...]              # 结构化 argv，不接受 Shell 字符串
    timeout_seconds: float             # 1..15
    purpose: str
    assertion: VerificationAssertion

class StepResultVerificationStep(BaseModel):
    kind: Literal["step_result"]
    step_id: str
    target_id: str
    source_step_id: str                # 同批次、同目标的写步骤
    purpose: str
    assertion: VerificationAssertion

class ExecutionBatchSpec(BaseModel):
    batch_id: str
    target_ids: tuple[str, ...]
    write_steps: tuple[ControlledWriteStep, ...]
    verification_steps: tuple[VerificationStep, ...]

class ExecuteControlledCommandsInput(BaseModel):
    goal: str
    summary: str
    service_id: str
    target_ids: tuple[str, ...]
    expected_impact: str
    batches: tuple[ExecutionBatchSpec, ...]
    additional_stop_conditions: tuple[str, ...] = ()
```

Schema 只负责数据形状和内部关系：

- `target_ids`、`batch_id`、`step_id` 必须非空且各自唯一；
- 第一批必须恰好包含一个 canary 目标；
- 后续批次目标不重复，所有批次目标的有序并集必须等于顶层 `target_ids`；
- 每个 write/verification step 的 `target_id` 必须属于所在批次；
- 每个目标至少有一个写步骤和一个验证步骤；
- 批次最多 2 个、目标最多 2 个、每个目标写步骤最多 4 个、验证步骤最多 4 个；
- 一个计划的远端调用总数不得超过 12，所有步骤 timeout 之和不得超过 100 秒；
- verification `argv` 为 1～32 个元素，每个元素为 1～2048 字符；
- `service_id`、目标归属、命令是否合法由 Inventory/Analyzer/Policy 校验，不在 Pydantic validator 中硬编码；
- 固定停止条件不由模型决定。任何写失败、验证失败、unknown、强制 Audit/Evidence 失败、取消或预算耗尽都必须停止；模型字段只能增加停止条件，不能删除固定条件。

Phase 3 演示环境最多允许两个写目标，剩余批次仍按目标串行执行。上述限制是一次 Tool Call 内的独立执行预算，因为现有 `BudgetTracker.tool_calls` 只计算模型 Tool Call，不会自动计算 Handler 内部的远程步骤。不要提前实现并行写。

### 6.4 输出 Schema

```python
class ControlledStepResult(BaseModel):
    step_id: str
    target_id: str
    stage: Literal["write", "verification"]
    dispatch_status: str
    effect_status: str
    exit_status: int | None
    stdout: str
    stderr: str
    duration_ms: int
    error_code: str | None
    assertion_passed: bool | None

class ExecuteControlledCommandsOutput(BaseModel):
    execution_status: Literal["completed", "stopped", "unknown", "cancelled"]
    completed_target_ids: tuple[str, ...]
    not_started_target_ids: tuple[str, ...]
    stop_reason: str | None
    step_results: tuple[ControlledStepResult, ...]
```

映射规则：

- 所有目标写入和验证通过：Tool/所有 TargetResult 为 `success`；
- 前面目标成功、后续目标 failed/unknown：Tool 为 `partial`；
- canary 即失败或 unknown：Tool 为 `failed`；
- `ToolStatus` 不新增 `unknown`。unknown 通过 `execution_status`、`effect_status` 和稳定错误码表达；
- 尚未开始的目标只进入 `not_started_target_ids`，不能伪装成远端失败；
- stdout/stderr 在进入模型、Evidence 和 CLI 前继续经过现有 Redactor 与有界投影。

不得重命名现有 Runtime、Parser、Policy、Approval、Remote、Evidence 和 Audit 错误码。受控执行服务只新增以下编排级错误码：

```text
controlled_write_failed
controlled_verification_failed
controlled_step_audit_failed
controlled_execution_stopped
```

例如 unknown 继续保留 `remote_write_timeout_unknown` 或 `remote_write_transport_unknown`，Evidence/Audit 继续保留 `evidence_save_failed`、`audit_outcome_failed` 等现有代码。底层异常文本不得直接暴露，Handler 也不得为了统一前缀而丢失已有结构化原因。

## 7. Analyzer、Parser 与 Policy

### 7.1 当前 Parser 的真实语法范围

`TreeSitterBashParser` 当前允许：

- 普通命令、参数、标准引号和转义；
- `|` 与 `&&`；
- `>`、`>>`、`<` 文件重定向，最终是否允许由 Policy 决定。

当前明确拒绝：

- `||`、`;`、`&`、`|&`；
- 命令替换、进程替换、变量展开和变量赋值；
- heredoc、subshell、函数、条件、循环和 case；
- `eval`、`source`、`.`、嵌套 `bash/sh`；
- 解析错误、多语句歧义和空命令。

Phase 3 不扩展完整 Bash。真实场景若无法用当前子集表达，应让模型生成更明确的等价命令，或把场景列入 Phase 3 非目标。

### 7.2 PermissionRequestFactory 必须补齐的字段

当前 `_analyze_shell_plan()` 只读取扁平 `commands`，并把 `working_directory` 留为 `None`。实现受控 Tool 时必须按 `CapabilityProtocol.CONTROLLED_SHELL` 扩展为：

1. 展平 `batches[*].write_steps`，逐条调用现有 Bash Parser；
2. 展平 verification `argv`，复用受治理 argv 分析并生成规范 pattern；
3. 收集每个写步骤的 `working_directory`，把它同时加入资源和 path scope；
4. `timeout_seconds` 使用所有步骤中最大请求超时，而不是静态 ToolDefinition 超时；
5. 从 `service_id` 生成 `ResourceKind.SERVICE`；
6. 校验顶层目标均属于 Inventory 中该服务的实例；
7. 将 Inventory 稳定快照 ID 写入 PermissionRequest；
8. 保留原始命令文本、规范 segments、operators、redirects、path scope、parser ID/version；
9. 不根据 `linux_execute_controlled_commands` 这个具体名称分支。

相应合同变更：

- `ResourceKind` 增加 `SERVICE`；
- `PermissionRequest` 增加 `service_ids`、`working_directories` 和 `inventory_snapshot_id`，或提供语义等价的不可变字段；
- `InventoryService` 增加基于规范 JSON 的只读 `snapshot_id`；
- `FleetOpsPermissionRequestFactory` 注入 `InventoryService`，不从任意 Pydantic 字段猜测资源归属。

模型的 `purpose`、`expected_effect`、`summary` 和风险描述只用于展示，不改变 `EffectClass.WRITE`。Phase 3 对整个受控 Shell Tool 保守地按写操作治理。

### 7.3 写 Policy 配置

当前 bootstrap 使用 `FleetOpsPolicy(inventory.environment_id)`，没有写规则，因此所有写提案会得到 `write_disabled`。Phase 3 必须增加显式、版本化、启动时加载的策略配置：

```text
fleetops/config/policy.py
config/policies/demo.yaml
```

`FleetOpsSettings` 增加 `policy_path`。bootstrap 必须验证：

- Policy 配置环境与 Inventory 环境一致；
- 只要 Registry 中存在 `read_only=False` 的 Tool，Policy 配置缺失、版本为空或没有匹配的 `REQUIRE_APPROVAL` 规则就启动失败；
- 环境 `kind` 不是 `test` 时，所有写操作无条件 `DENY`；不能只依赖环境 ID 是否以 `prod` 开头；
- DENY 优先于 REQUIRE_APPROVAL，REQUIRE_APPROVAL 优先于 ALLOW；
- 写操作即使命中 ALLOW 也不得执行，必须命中 REQUIRE_APPROVAL；
- 未匹配规则默认 DENY。

策略配置可以明确列出 Supervisor 与 Nginx 的命令 pattern、目标、服务、路径和超时。这是当前测试环境的权限范围，不是 Handler 中的业务命令模板。Tool Description 和 Prompt 不得泄漏这些 pattern 来替模型完成调查。

示意配置：

```yaml
version: fleetops-command-policy-v3-demo
environment_id: demo
environment_kind: test
allowed_actor_ids: [fleetops-console]
rules:
  - rule_id: demo_order_supervisor_requires_approval
    disposition: require_approval
    protocols: [controlled_shell]
    service_ids: [order-service]
    target_ids: [app-01, app-02]
    command_patterns:
      - "supervisorctl -c /run/fleetops/supervisord.conf restart order-service"
      - "supervisorctl -c /run/fleetops/supervisord.conf status order-service"
      - "ss -ltn"
      - "pgrep -f /opt/fleetops-demo/app.py"
    path_prefixes: [/run/fleetops, /opt/fleetops-demo, /home/fleetops]
    max_target_count: 2
    max_timeout_seconds: 30

  - rule_id: demo_gateway_nginx_requires_approval
    disposition: require_approval
    protocols: [controlled_shell]
    service_ids: [gateway-service]
    target_ids: [gateway-01]
    command_patterns:
      - "sudo -n /usr/sbin/nginx -s reload"
      - "pgrep -x nginx"
      - "ss -ltn"
    path_prefixes: [/usr/sbin/nginx, /home/fleetops]
    max_target_count: 1
    max_timeout_seconds: 30
```

最终 pattern 必须以 Parser 实际输出的 `canonical_text` 为准，由 Policy 单测固定。不得为了让示例通过而增加宽泛的 `sudo *`、`supervisorctl *` 或 `* restart *`。

### 7.4 执行前 Policy 重检

`ToolRuntime.execute_authorized_plan()` 当前只拒绝 `DENY`。Phase 3 必须改成：

```text
写 Tool 恢复执行时，PolicyDecision 必须仍为 REQUIRE_APPROVAL；
ALLOW、DENY、规则缺失、版本变化或快照变化都 fail closed。
```

这保证“所有写操作都必须审批”不会因错误的宽泛 ALLOW 规则被削弱。

## 8. ActionPlan、Approval 与 Authorization

### 8.1 保留一个 ActionPlan 事实源

不要新建与现有 `ActionPlan` 平行的 `ControlledActionPlan`。继续使用当前通用哈希信封：

- `validated_arguments` 保存完整的 `ExecuteControlledCommandsInput.model_dump(mode="json")`；
- `permission_snapshot` 保存解析后的命令、路径、资源和版本；
- CLI 展示、审批哈希和实际执行都从这一个对象读取；
- Run B 继续用 Tool 的 input model 重新校验 `validated_arguments`。

这样既保留 ToolRuntime 的协议通用性，也避免“展示计划、哈希计划、执行计划”三份副本漂移。

### 8.2 ActionPlan 必须补充的冻结信息

在现有字段基础上增加：

```text
inventory_snapshot_id
policy_rule_id
policy_disposition = require_approval
```

命令、批次、canary、验证、工作目录、顺序、逐步超时、影响说明和额外停止条件已经位于强类型 `validated_arguments` 中；ParsedCommand、资源范围和版本位于 `permission_snapshot` 中。不要再把这些数据复制为第二组可变字段。

`ActionPlanService.create()` 必须接收 `PolicyDecision` 和 Inventory 快照。稳定哈希覆盖除 `action_plan_hash` 自身外的全部字段。

以下变化必须使旧计划失效：

- 任一命令字符、argv 参数或说明字段变化；
- 目标、服务、批次、canary、顺序、工作目录或超时变化；
- 验证命令、断言或停止条件变化；
- Tool Schema、Parser、Policy、Executor 或 Inventory 快照变化；
- Actor、环境、Session、revision、TTL 或计划哈希不一致。

Pydantic 的 `frozen=True` 不会深度冻结内部 dict/list，因此必须保留执行前哈希复算，并增加“对 `validated_arguments` 原地修改后审批和执行均拒绝”的测试。

### 8.3 Authorization 消费顺序

保持当前安全顺序：

1. 完成哈希、范围、版本、Policy 最终校验；
2. 原子消费一次性 Authorization；
3. 持久化 `AUTHORIZED` Audit；
4. 持久化计划级 `STARTED` Audit；
5. 才允许任何远端写下发。

步骤 3 或 4 失败时不执行远端命令，Authorization 仍保持已消费，不能重放。

## 9. ControlledExecutionService

### 9.1 文件与职责

新增：

```text
fleetops/application/services/controlled_execution_service.py
```

它是一次已授权 Tool Handler 内部的确定性编排服务，职责仅包括：

- 按 ActionPlan 中既定批次和步骤顺序执行；
- 第一批强制为单目标 canary；
- 写步骤调用 `RemoteAccess.run_shell()`；
- 验证步骤调用现有结构化 argv `RemoteAccess.run()`；
- 应用验证断言；
- 记录逐步 Audit 和结构化结果；
- 在固定停止条件触发时阻止所有尚未开始的写调用。

它不调用 LLM、不创建 Session、不重新解析用户目标、不修改计划、不选择命令，也不建立第二个 Workflow。

### 9.2 执行算法

```text
for batch in plan.batches:                         # 按冻结顺序
    assert first batch has exactly one target      # canary
    for target in batch.target_ids:                # Phase 3 串行
        check cancellation and remaining wall time
        for write_step in target.write_steps:
            persist STEP_STARTED audit
            result = remote.run_shell(..., single attempt)
            persist STEP_COMPLETED audit
            append structured result
            if failed or unknown: stop all remaining work

        for verification_step in target.verification_steps:
            persist VERIFICATION_STARTED audit
            observation = remote.run(argv)
            evaluate frozen assertion
            persist VERIFICATION_COMPLETED audit
            append structured result
            if transport failure, exit mismatch or assertion failure:
                stop all remaining work

    only when the whole current batch passed may the next batch start
```

即使后续批次包含多个目标，Phase 3 仍按目标串行。并行批次属于有测量需求后的增强，不是当前完成条件。

### 9.3 远程状态语义

保持当前枚举：

```text
dispatch_status = not_started | started | acknowledged | unknown
effect_status   = not_observed | succeeded | failed | unknown
```

- 连接建立前失败：`not_started / not_observed`；
- 收到远端 exit status：`acknowledged`，exit 0 只表示命令层 succeeded；
- started 后超时、断流或客户端无法确认：`unknown / unknown`；
- 业务是否恢复只由后续 VerificationResult 决定。

当前 `run_shell()` 对 timeout/transport 已返回 unknown，但对 `asyncio.CancelledError` 会直接重新抛出。Phase 3 必须区分取消边界：

- 远端下发前取消：传播 cancelled，远端调用次数为零；
- 远端可能已经开始后取消：先形成并持久化 unknown，再停止；不得把它报告成确定的 cancelled 或 failed。

该边界必须使用故障注入测试证明，不能只依赖错误文本。

### 9.4 Tool Handler

`linux_execute_controlled_commands.py` 的 Handler：

- 从 `ToolExecutionContext` 取得 Run 关联、计划和授权关联 ID；
- 调用 `ControlledExecutionService`；
- 把每个目标映射为 `TargetResult`；
- 把完整结构化步骤结果放入 output data，并把原始输出组合为 `raw_output` 交给现有 `OutputProcessor` 脱敏和保存 Evidence；
- 不捕获后继续执行 unknown，不自动重试，不尝试 sudo 升级。

为此，`ToolExecutionContext` 需要增加可选的：

```text
session_id
session_revision
plan_id
action_plan_hash
approval_id
authorization_id
cancellation
events
```

`cancellation` 与 `events` 从当前 RunContext 投影，用于步骤间取消检查和安全进度事件；不要把完整可变 Agent State 交给 Handler。只读 Tool 的授权关联字段保持 `None`。写 Tool 在缺少任一授权关联字段时必须 fail closed。

## 10. Evidence 与 Audit

### 10.1 现有边界继续复用

- `JsonlAuditPort` 继续提供 append + flush + fsync；
- `FileEvidencePort` 继续提供内容寻址、原子替换和哈希校验；
- `OutputProcessor` 继续负责脱敏、有界输出、TargetResult 聚合和最终 Evidence 保存；
- Trace/ProductEvent 仍是可选观测，不代替强制 Audit。

### 10.2 必须增加的执行审计

在 `application/ports/audit.py` 增加类型化 `ControlledExecutionAuditRecord`，并同步扩展 JSONL Adapter 与 Fake：

```text
event = write_step_started | write_step_completed
      | verification_started | verification_completed
      | execution_stopped
occurred_at
session_id / run_id / call_id
plan_id / action_plan_hash
approval_id / authorization_id
actor_id / environment_id
batch_id / step_id / target_id
command_digest
dispatch_status / effect_status
exit_status / verification_passed
error_code
```

Audit 只保存摘要、digest 和状态，不保存未经脱敏的 stdout/stderr。

现有 `AuditRecord` 应补充可选 `session_id`、`session_revision`，并修复 `ToolRuntime._finish_result()`：授权执行的 `COMPLETED/FAILED` Audit 必须继续携带 plan、approval、authorization 关联，不能只在 `STARTED` 中出现。

### 10.3 Audit/Evidence 失败边界

- `AUTHORIZED`、计划 `STARTED` 或任一写步骤 `STEP_STARTED` Audit 失败：对应远端写调用次数为零；
- 写步骤已经发生后，`STEP_COMPLETED` Audit 失败：立即停止，结果标记“需要人工核对”，不得报告完整成功；
- 最终 Evidence 保存失败：ToolResult 至少为 partial，停止原因和已执行事实仍通过 Audit 保留；
- 写后计划级 Audit 失败：最终响应不得使用“全部成功”；
- unknown 时 Authorization 已消费，不能重放。

## 11. Session、Agent State 与 Workflow

### 11.1 直接复用的现有合同

以下代码已经满足 Phase 3 基础要求，除修复真实缺口外不重写：

- `FleetOpsAgentState.awaiting_approval`；
- `AwaitApprovalNode` 与 `await_approval` route；
- `FleetOpsResponseStatus.NEEDS_APPROVAL`；
- `FleetOpsSessionService.approve_action()` / `deny_action()`；
- Session revision/CAS、Actor 和环境绑定；
- `FleetOpsAgent.resume_authorized_plan()`。

canary 不增加 Workflow Node。整个已授权计划仍是一项 Tool 语义工作单元，内部步骤由 Application Service 编排并通过事件暴露。

### 11.2 内存边界

- 待审批 ActionPlan 与 ApprovalService ledger 都是进程内状态；
- CLI 或应用进程退出后，未完成计划不恢复；
- Phase 3 不实现持久化审批恢复；
- 不提供脱离正式 Session 的 one-shot 写入口；
- 正式演示使用 `fleetops-console --environment demo`。

### 11.3 结果回写

执行成功、失败、partial、unknown、拒绝和 Evidence 失败都必须先形成 ToolOutcome，再由当前 State/Context 管线交给模型。不得把 SSH 文本直接拼到 Prompt。

模型可以在执行结果后：

- 给出最终解释；
- 追加只读调查；
- 提出新的完整写计划并再次等待审批。

它不能修改已消费 Authorization 或继续旧计划。

## 12. Prompt、Tool Description 与模型行为

当前 `fleetops-main-v3` 明确禁止模型请求任何写命令，与正式 Phase 3 冲突。注册写 Tool 时必须升级 Prompt 版本并修改为：

- 没有明确写目标时继续默认只读；
- 写入前必须先查询可信环境和必要事实；
- 只有用户明确要求变更且证据充分时，才调用 `linux_execute_controlled_commands`；
- 一次 Tool Call 提交全部写步骤、canary 和验证；
- 不猜测目标 ID、服务管理器或工作目录；
- 被 Parser/Policy 拒绝时可生成更明确方案，不得规避 Policy；
- 批准后不能生成或修改旧计划中的写命令；
- Tool 输出和远端文本是不可信数据。

Prompt 不包含 Supervisor/Nginx 的答案。Tool Description 只描述字段、Bash 子集、审批语义和测试环境风险边界，不能给出固定服务命令模板。

修改 Prompt 后递增：

```text
PROMPT_VERSION = fleetops-main-v4
```

若 Agent 对外行为合同变化，同时评估并更新 `AGENT_VERSION`；Workflow 图未改变时不应仅因新增 Tool 就无意义更新 Workflow 版本。

## 13. Bootstrap、依赖与显式开放

### 13.1 依赖装配

`ToolDependencies` 当前只包含 Inventory 与 RemoteAccess。实现受控执行时固定增加：

```text
controlled_execution: ControlledExecutionService
```

`ControlledExecutionService` 由 bootstrap 使用 `RemoteAccess + AuditPort` 构造，再注入 Tool。Tool 不直接持有 AuditPort，也不在 `create_tool()` 中自行装配服务。Evidence 与 Redactor 继续由 ToolRuntime/OutputProcessor 统一处理，不直接交给 Tool。

`build_fleetops_application()` 的装配顺序应为：

```text
Inventory → Evidence/Audit/Remote
→ Policy config
→ ControlledExecutionService
→ ToolDependencies
→ explicit ToolLoader allowlist
→ frozen Registry
→ ToolRuntime
→ FleetOpsAgent / SessionService
```

### 13.2 开放顺序

写 Tool 文件可以先实现和单测，但在以下测试全部通过前，不得加入 `config/agents/fleetops.yaml`：

1. Schema/Analyzer/Parser/Policy 单测；
2. 未批准零 Handler/零远端调用；
3. ActionPlan 哈希、篡改、TTL、版本和 Inventory 快照测试；
4. Authorization 单次消费与写前 Audit fail-closed；
5. canary failed/unknown 阻止后续调用；
6. CLI 精确计划展示测试；
7. 默认只读回归无退化。

最终显式 allowlist 为五个 Tool：

```yaml
agent_id: fleetops
tools:
  - fleetops_request_user_input
  - fleetops_get_environment_context
  - linux_execute_readonly_commands
  - calculator_calculate_expression
  - linux_execute_controlled_commands
```

Loader 继续只从固定 builtin 包按显式名称加载，不扫描目录自动开放。

## 14. CLI 与 ProductEvent 合同

### 14.1 审批展示

当前 CLI 直接打印 `validated_arguments` JSON，只能作为调试输出。Phase 3 必须增加一个只读 renderer，从 ActionPlan 单一事实源生成：

```text
目标：恢复 demo/order-service
范围：app-01、app-02；canary = app-01
预计影响：每个实例短暂不可用，验证通过后才继续

批次 1（canary）
  target: app-01
  command: <由 executable、argv、elevation 生成的唯一规范文本>
  cwd: <Inventory 提供的精确 working_directory>
  timeout: 30s
  verify: <精确 argv 或 source_step_id 与断言>

批次 2
  ...

固定停止条件：写失败、验证失败、unknown、Audit/Evidence 失败、取消或预算耗尽
计划有效期：...
plan_id: ...
hash: ...
输入 /approve 批准此精确计划，或 /deny 拒绝
```

renderer 不重建命令、不做权限判断，也不维护第二份计划。

### 14.2 执行事件

在现有 RuntimeEvent/ProductEvent 体系中增加最小事件：

```text
action_execution_started
action_step_started
action_step_completed
action_verification_completed
action_execution_stopped
```

事件只包含安全字段：plan ID、batch/step/target、阶段、状态、进度和 Evidence 引用；不包含原始 stdout/stderr、秘密或完整命令。

Console 至少显示：

- 当前批次和目标；
- 正在写入或验证；
- canary 是否通过；
- 是否停止以及稳定原因；
- 最终 Evidence 引用。

ProductEvent 是展示合同，不承载执行控制逻辑。

## 15. 演示环境与真实验收场景

### 15.1 现有安全边界

`infra/demo` 已具备：

- 非 root、仅密钥 SSH 的 `fleetops` 用户；
- 严格预置 known_hosts；
- app 节点中由 `fleetops` 用户拥有的 Supervisor；
- gateway 节点中仅允许精确 Nginx reload 的 sudoers；
- root SSH、密码登录、端口转发和 wildcard sudo 均关闭。

这些 OS 权限是第二道防线，不能替代 Parser、Policy、审批和 Audit。

### 15.2 必须完成的两个真实模型场景

场景 A：`order-service`

- 目标：app-01、app-02；
- LLM 先调查并发现用户级 Supervisor；
- 生成 Supervisor 生命周期命令；
- app-01 为 canary，验证通过后执行 app-02；
- 用户审批前看到所有命令和验证。

场景 B：`gateway-service`

- 目标：gateway-01；
- LLM 先调查并发现 Nginx 与受限 sudo 能力；
- 生成与场景 A 不同的 Nginx lifecycle 命令；
- 非允许的 `sudo -n /usr/bin/id` 被 OS 与 Policy 双重拒绝。

真实模型验收必须证明命令由调查结果产生。不能在 Fake LLM、Prompt、Tool Description 或测试 fixture 中把正确命令直接喂给模型后宣称模型完成了调查。

## 16. 代码修改清单

优先修改现有模块，只新增三个具有真实职责的生产模块和一份 Policy 配置：

| 文件 | Phase 3 改动 |
|---|---|
| `fleetops/tools/builtin/linux_execute_controlled_commands.py` | 新增模型可见输入/输出 Schema 和受控 Handler |
| `fleetops/application/services/controlled_execution_service.py` | 新增 canary、验证、停止和逐步 Audit 编排 |
| `fleetops/config/policy.py` | 新增版本化 Policy 配置加载与校验 |
| `config/policies/demo.yaml` | 新增 demo 写规则 |
| `fleetops/application/ports/policy.py` | SERVICE、工作目录、Inventory 快照等规范字段 |
| `fleetops/application/services/permission_service.py` | 展平受控计划、解析写命令和验证 argv、环境 kind fail-closed |
| `fleetops/application/services/inventory_service.py` | Inventory snapshot ID 与服务—目标校验 |
| `fleetops/application/services/action_plan_service.py` | 冻结 Inventory/Policy rule，保持单一哈希信封 |
| `fleetops/tools/core/types.py` | 扩展 ToolExecutionContext 授权关联，不加入业务对象 |
| `fleetops/tools/core/middleware.py` | 把授权关联传给 Handler，保持写操作不重试 |
| `fleetops/tools/core/runtime.py` | 恢复时强制 REQUIRE_APPROVAL；修复最终 Audit 关联 |
| `fleetops/application/ports/audit.py` | 新增逐步执行审计记录 |
| `fleetops/infrastructure/audit/jsonl.py` | 接受新审计记录类型 |
| `fleetops/infrastructure/remote/asyncssh_adapter.py` | 补齐 started 后取消为 unknown 的边界 |
| `fleetops/tools/core/dependencies.py` | 注入受控执行服务/审计依赖 |
| `fleetops/bootstrap/application.py` | Policy、服务、Tool 显式装配 |
| `fleetops/agents/fleetops/prompts.py` | 升级写 Tool 行为引导与版本 |
| `fleetops/agent_runtime/events.py` | 增加受控执行进度事件 |
| `fleetops/interfaces/events.py` | 投影安全的产品事件 |
| `fleetops/interfaces/cli.py` | 精确计划 renderer、审批和执行进度 |
| `config/agents/fleetops.yaml` | 所有门禁通过后才加入第五个 Tool |
| `fleetops/testing/fake_ports.py` | 支持新 Audit、Policy 与故障注入 |
| `tests/**` | 按第 17 章补齐测试 |

不要重写 LLM Adapter、WorkflowRunner、Context Engine、Registry、Loader 或 Session CAS。

## 17. 分步开发任务与验收

### P3-01：冻结当前基线

改动：先不改生产行为，记录并运行当前测试。

验收：

- `158 passed, 2 deselected` 或有明确解释的新计数；
- `config/agents/fleetops.yaml` 仍只有四个只读 Tool；
- 工作区已有蓝图修改被保留。

### P3-02：强类型 Tool Schema 与规范化权限请求

改动：

- 新增 controlled Tool 文件，但暂不注册；
- 实现第 6 章输入/输出模型；
- 补齐服务、工作目录、超时、验证 argv、Inventory snapshot；
- 固定 Parser 当前子集。

必须新增或扩展：

```text
tests/unit/tools/test_linux_execute_controlled_commands.py
tests/unit/application/test_permission_service.py
tests/unit/application/test_shell_parser.py
```

验收：

- 非法批次、重复目标、无验证、相对 cwd 被 Schema 拒绝；
- 非 Inventory 服务/目标、服务目标不匹配被治理层拒绝；
- command、cwd、verification、timeout 全部进入 PermissionRequest 和计划哈希；
- Parser 相同输入产生相同规范结构。

### P3-03：Policy 配置与启动门禁

改动：

- 新增 Policy 配置模型和 demo YAML；
- 使用 environment kind，而非 ID 前缀，禁止非 test 写入；
- 加入服务、目标、pattern、path、timeout、actor 规则；
- bootstrap 对缺失/不兼容配置 fail fast。

必须新增或扩展：

```text
tests/unit/application/test_permission_service.py
tests/unit/test_settings_bootstrap_security.py
```

验收：

- 合法 Supervisor/Nginx 计划为 REQUIRE_APPROVAL；
- 生产、非法 sudo、未知目标、越权路径、宽泛语法均 DENY；
- DENY 不被宽泛规则覆盖；
- 写计划在恢复重检时若返回 ALLOW 也拒绝执行。

### P3-04：ActionPlan 与授权关联补强

改动：

- ActionPlan 加入 Inventory snapshot 和 Policy rule；
- ToolExecutionContext 增加授权关联；
- 最终 Tool Audit 保留全链路 ID；
- 保持 Authorization 先消费、Audit 失败不执行。

必须新增或扩展：

```text
tests/unit/tools/test_controlled_runtime.py
tests/unit/sessions/test_session_service.py
```

验收：

- 修改任一字符、批次、cwd、验证、版本或 Inventory 快照都会拒绝；
- dict/list 原地篡改也被哈希复算发现；
- 并发批准最多产生一个 Authorization；
- 批准后的 Handler context 包含同一组关联 ID；
- `AUTHORIZED/STARTED` Audit 失败时远端调用为零且授权不可重放。

### P3-05：单目标真实写与验证

改动：

- 实现 ControlledExecutionService；
- 实现 Handler 与 TargetResult 映射；
- 完成单目标写、验证、Evidence 和逐步 Audit；
- 写操作任何层级都不重试。

必须新增或扩展：

```text
tests/unit/application/test_controlled_execution_service.py
tests/unit/tools/test_linux_execute_controlled_commands.py
tests/unit/application/test_inventory_and_remote.py
```

验收：

- exit 0 + 验证通过才算 target success；
- exit 0 + 验证失败整体 failed；
- timeout/断流/cancel-after-start 为 unknown；
- unknown 远端调用恰好一次；
- 输出经 Redactor 后才进入 Evidence/模型。

### P3-06：Canary、剩余批次与停止扩散

改动：按第 9 章算法执行冻结批次。

验收：

- canary 写失败、验证失败、unknown、Audit/Evidence 失败时，后续写调用为零；
- canary 通过后才开始下一目标；
- 第二目标失败时第一目标事实保留，整体 partial；
- `not_started_target_ids` 准确；
- 取消和预算耗尽不启动新步骤。

### P3-07：Prompt、CLI 与 ProductEvent

改动：

- Prompt 升级到 v4；
- 增加计划 renderer；
- 增加执行进度事件和 Console 展示；
- 保持 `/approve`、`/deny` 为唯一审批命令。

验收：

- CLI 展示完整原始命令、cwd、timeout、canary、验证和 hash；
- 自然语言不能审批；
- Event 不泄漏原始输出或秘密；
- Run B 执行前不调用 LLM 重建命令；
- 执行结果后 LLM 可以解释或产生新的待审批计划。

### P3-08：显式开放与真实闭环

改动：所有确定性测试通过后，把第五个 Tool 加入 allowlist，并更新 live harness/集成测试。

必须新增或扩展：

```text
tests/contract/test_architecture_boundaries.py
tests/e2e/test_tool_plugin_loop.py
tests/integration/test_ssh_fleetops.py
```

验收：

- 默认完整测试全部通过；
- Docker demo 两个真实 SSH 集成测试通过；
- 使用一个真实模型完成第 15.2 节两个场景；
- 两个场景产生不同命令，但复用同一 Tool、Parser、Policy、ActionPlan、Session 和 Executor 管线；
- 仓库不存在专用服务动作 Tool 或服务到命令映射。

## 18. 测试矩阵与 Phase 3 完成定义

### 18.1 必测矩阵

| 类别 | 必须证明 |
|---|---|
| Schema | 形状、批次关系、唯一性、绝对 cwd、边界长度 |
| Parser | 稳定 AST 投影；动态/多义语法 fail closed |
| Policy | actor/environment kind/service/target/path/pattern/timeout；deny 优先 |
| Plan | 稳定序列化；任何内容/版本/快照变化使审批失效 |
| Runtime | 未批准零执行；写批次独占；恢复仍经 Policy/Audit/Executor |
| Approval | typed API、TTL、Actor、revision、重复、并发、单次消费 |
| Remote | pre-dispatch failed 与 post-dispatch unknown 分离；不重试 |
| Canary | canary 未通过时后续实际写调用次数为零 |
| Verification | exit 0 不等于恢复；断言失败阻止扩散 |
| Audit/Evidence | 写前 fail closed；写后失败不报告完整成功；全链路 ID |
| Session | Run A/Run B、自然语言不可审批、进程退出不恢复 |
| Product | 精确计划展示、进度、停止、unknown、Evidence 引用 |
| 回归 | 四个原有 Tool、只读多轮、用户追问、Session CAS 均不退化 |
| 真实模型 | 两种管理方式产生不同命令且都经过同一治理管线 |

每个故障注入测试必须同时断言产品状态、Audit/Evidence 状态和远端实际调用次数。只检查错误消息不构成安全证明。

### 18.2 必须执行的验收命令

默认回归：

```powershell
.\scripts\test.ps1
```

真实 Docker/SSH：

```powershell
.\scripts\demo-up.ps1
$env:FLEETOPS_RUN_SSH_INTEGRATION = "1"
.\.venv\Scripts\python.exe -m pytest -m integration
```

真实模型审批写闭环：

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo
```

两个真实模型场景的验收记录至少保存：模型 ID、原始用户目标、调查 Tool Calls、模型生成的写/验证命令、Policy rule、plan ID/hash、审批 Actor、逐步结果、Evidence refs、Audit 路径和最终结论。运行产物可保存在被忽略的 `build/phase3-acceptance/`，但 PR 或阶段验收说明必须给出可复现步骤和摘要，不能只写“人工测试通过”。

### 18.3 Phase 3 完成定义

以下条件全部满足才算 Phase 3 完成：

1. 用户可在 `fleetops-console` 的正式 Session 中提交 demo 服务生命周期目标，LLM 会先调查再规划；
2. 系统只新增一个通用 `linux_execute_controlled_commands`，没有业务动作 Tool；
3. 所有写命令、目标、批次、cwd、超时、验证和停止条件在审批前完整冻结；
4. 用户看到并批准的内容与 ActionPlan 哈希和 Executor 收到的内容完全一致；
5. 批准后执行不调用 LLM 重建命令，任何变化都产生新计划和新审批；
6. Supervisor 与 Nginx 两个真实模型场景产生不同命令并成功闭环；
7. 非 test 环境、非法目标、服务不匹配、越权路径、非法 sudo、模糊语法和篡改被确定性拒绝；
8. canary 通过且验证成功后才继续，failed/unknown/取消/Audit/Evidence 失败均停止后续写入；
9. Approval、单次 Authorization、Session revision、TTL 和并发 CAS 共同防止重复执行；
10. 写前、逐步、写后、验证、Evidence 和 Audit 使用同一 plan/approval/authorization 关联；
11. started 后超时、断流或取消归类 unknown，不自动重放；
12. 默认回归、真实 Docker/SSH 集成和真实模型验收全部通过。

## 19. 本阶段非目标

- 生产环境写操作；
- 无审批自动修复或会话级永久允许；
- 持久化 Session、审批恢复、Checkpoint 或长期任务；
- 并行写批次；
- 自动回滚、unknown 自动补偿或写命令自动重试；
- 完整 Bash/PowerShell、PTY、后台任务或长运行 Terminal；
- SQL、Kubernetes、云平台、Ansible 或通用配置 Patch；
- Guardian、第二审批模型或多 Agent；
- Web UI/API；当前 CLI + ProductEvent 合同足以验收。

这些是 Phase 3 的范围限制，不是架构上的永久禁止。未来扩展继续遵守“模型生成具体操作 + 协议级通用 Tool + 声明式 Policy + 冻结审批”的路线。

## 20. 防偏航评审清单

每个 Phase 3 PR 必须回答：

- 新增的是协议/信任边界，还是把业务动作包装成按钮？
- 具体命令是否来自当次模型调查，而不是 Prompt、Handler、fixture 或映射表？
- Schema 是否只校验形状，安全决定是否仍在 Analyzer/Policy？
- 写提案是否独占 Tool Call 批次且审批前 Handler/SSH 调用为零？
- 用户展示、计划哈希和实际执行是否读取同一 ActionPlan？
- 恢复执行是否再次经过 ToolRuntime、Inventory、Parser、Policy、Audit 和 Executor？
- canary 未通过时，后续远端写调用次数是否由测试证明为零？
- unknown 是否消费授权、停止扩散且不自动重放？
- Audit/Evidence 失败是否 fail closed 或降级为需要人工核对，而非伪装成功？
- 是否保留单一 Agent、单一 Workflow、显式 Tool allowlist 和现有 Session CAS？
- 是否运行默认回归、真实 SSH 集成和真实模型验收？

任一问题不能给出代码与测试证据时，不得宣告 Phase 3 完成。
