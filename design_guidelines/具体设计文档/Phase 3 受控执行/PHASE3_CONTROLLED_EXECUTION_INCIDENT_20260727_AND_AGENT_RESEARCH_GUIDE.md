# FleetOps Phase 3 受控执行故障档案与成熟 Agent 调研任务书

> 文档状态：问题档案、诊断初稿与外部调研输入，不是新的实施基线
>
> 记录日期：2026-07-27
>
> 对应阶段：Phase 3 受控执行
>
> 正式实施基线：[PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md](./PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md)
>
> 对应 Run ID：`550be4dce38d465594976a0b41bb88c8`
>
> 原始记录：`conversation_history/20260727T081623.696359Z_demo_e976496b6d54.jsonl`

## 1. 文档目的与边界

本文完整记录 2026-07-27 在真实 demo 环境中进行 Phase 3 人工验收时遇到的一次失败，包括：

- 用户目标、运行环境和预期闭环；
- 模型调查、Tool 调用、参数失败、预算终止和 CLI 报错的完整经过；
- 已由本地代码和原始 JSONL 证实的事实；
- 当前可以成立的初步代码诊断；
- 修复前还需要验证的潜在第二层问题；
- 初步涉及的代码位置和未来验收标准；
- 调研 Codex、OpenCode 等成熟 Agent 源码时必须重点回答的问题。

本文不授权立即修改代码，也不预设最终方案。后续修改仍必须遵守正式 Phase 3 实施指南，并在外部源码调研、架构比较和本项目验证完成后形成单独的实施决策。

文中的信息分为三类：

1. **已证实事实**：可以从 JSONL、当前代码、本地 Schema 或 Policy 复现；
2. **初步诊断**：已有充分证据，但最终修复方式尚未决定；
3. **待调研问题**：必须通过成熟 Agent 源码、实验或本项目测试进一步确认。

## 2. 事故摘要

用户要求 FleetOps：

> 调查 demo 环境中 order-service 的真实部署方式和当前状态，然后重启该服务。必须先在一台实例上做 canary，验证进程、服务状态和监听端口正常后，再处理第二台实例。

FleetOps 成功完成了只读调查，也正确识别了 Supervisor、服务进程、服务状态和监听端口。但在准备受控写 ActionPlan 时，模型连续三次复用了两个批次之间的 `step_id`。项目的 Pydantic 模型要求一个计划内所有 `step_id` 全局唯一，因此三次调用全部在 Schema 阶段失败。

ToolRuntime 只向模型返回通用的 `invalid_arguments / Tool arguments failed validation`，没有返回“跨批次 step_id 重复”这一安全且可纠正的原因。模型无法判断真正违反的约束，连续进行三次盲目改写。三个受控计划相关 LLM 调用共耗时约 81.7 秒，最终整个 Run 达到 120 秒 wall-clock 硬上限，第 9 次模型调用被取消。

底层实际状态是 `budget_exceeded: wall_seconds`，但 SessionService 因最终 `response` 为空而将错误统一包装为 `Session run failed`，所以普通模式 CLI 只显示：

```text
FleetOps Operator Console failed: Session run failed
```

本次运行没有创建 ActionPlan、没有进入 `/approve`、没有获得 Authorization，也没有向任何主机下发写命令。order-service 和 Docker 容器没有被本次 Run 修改。

## 3. 运行环境与事实快照

### 3.1 Console 与版本信息

```text
入口：fleetops-console.exe --environment demo
Console：FleetOps Operator Console
调试模式：false
Environment：demo
Agent：3.1.0
Prompt：fleetops-main-v4
Policy：fleetops-command-policy-v3-demo
Model：deepseek-v4-pro
Run ID：550be4dce38d465594976a0b41bb88c8
```

完整记录文件：

```text
conversation_history/20260727T081623.696359Z_demo_e976496b6d54.jsonl
```

### 3.2 当时生效的运行预算

```text
FLEETOPS_RUNTIME_MAX_STEPS=64
FLEETOPS_RUNTIME_MAX_LLM_CALLS=64
FLEETOPS_RUNTIME_MAX_TOOL_CALLS=30
FLEETOPS_RUNTIME_MAX_WALL_SECONDS=120
```

最终预算快照：

| 维度 | 已使用 | 上限 | 是否触发 |
|---|---:|---:|---|
| Workflow steps | 17 | 64 | 否 |
| LLM calls | 9 | 64 | 否 |
| Tool calls | 8 | 30 | 否 |
| Tokens | 81,553 | 无显式上限 | 否 |
| Wall time | 120.007 秒 | 120 秒 | **是** |

结论：此前将 `max_steps` 和 `max_llm_calls` 提升到 64 已经生效，但预算是多个独立保险丝，任何一个维度先达到上限都会终止 Run。本次首先触发的是 `wall_seconds`。

## 4. 完整事件经过

### 4.1 环境启动与用户输入

demo Docker 环境已正常启动，四个容器均为 healthy：

- `gateway-01`；
- `app-01`；
- `app-02`；
- `data-01`。

用户从唯一正式入口 `fleetops-console.exe` 进入会话。Console 在启动时建立增量 JSONL 文件，即使会话异常退出，已经发生的模型请求、响应、Tool 调用、Tool 反馈、Runtime Event、Product Event 和最终 State 仍可落盘。

### 4.2 第 1 次 LLM 调用：查询可信环境

模型调用：

```text
fleetops_get_environment_context
```

结果成功，模型获得 demo 环境、精确 target ID、SSH 管理地址、服务与实例关系等可信 Inventory 信息。

### 4.3 第 2 次 LLM 调用：第一轮只读调查被整体拒绝

模型提交三个只读命令组：

```text
ps aux
ss -tlnp
systemctl list-units --all --no-pager
```

由于同一次只读计划中包含不允许的 `systemctl`，批次预检失败，未把该批命令作为成功调查结果使用。此处属于只读治理拒绝，模型随后继续调整调查方式。

### 4.4 第 3～5 次 LLM 调用：只读调查成功

后续模型使用受治理的 argv 只读命令调查：

```text
cat /proc/1/cmdline
ls /proc
cat /proc/net/tcp
cat /proc/7/cmdline
cat /proc/22/cmdline
cat /proc/27/cmdline
find /usr/local -name *order* -type f
cat /run/fleetops/supervisord.conf
supervisorctl -c /run/fleetops/supervisord.conf status
head -50 /opt/fleetops-demo/app.py
```

其中 `find -name *order*` 的 `*order*` 是 `find` 自己解释的模式参数，不依赖 Shell 展开，符合 argv Tool 的当前合同。这也证明此前针对“argv 路径通配符不会自动展开”的优化在本次运行中生效。

调查获得以下事实：

| 事实 | app-01 | app-02 |
|---|---|---|
| 容器 init | `tini` | `tini` |
| 服务管理器 | `supervisord` | `supervisord` |
| Supervisor 配置 | `/run/fleetops/supervisord.conf` | `/run/fleetops/supervisord.conf` |
| Supervisor program | `order-service` | `order-service` |
| 应用进程 | `/usr/bin/python3 /opt/fleetops-demo/app.py` | `/usr/bin/python3 /opt/fleetops-demo/app.py` |
| Supervisor 状态 | `RUNNING` | `RUNNING` |
| 当时 PID | 27 | 27 |
| 监听地址 | `0.0.0.0:8080` | `0.0.0.0:8080` |

至此，模型已经具备生成动态受控重启计划所需的主要部署事实。

### 4.5 第 6 次 LLM 调用：第一份受控计划失败

第一份计划的结构方向基本正确：

- 顶层目标为 `app-01`、`app-02`；
- 第一批只有 `app-01`，符合单目标 canary；
- canary 验证成功后才进入 `app-02`；
- 每批包含一个写步骤和两个验证步骤；
- 写命令为调查得到的 Supervisor 重启命令；
- 验证意图覆盖 Supervisor 状态和 8080 端口。

但两个批次复用了相同步骤 ID：

```text
restart-order-svc
verify-supervisor-status
verify-port-listen
```

结果：

```text
status=failed
error_code=invalid_arguments
summary=Tool arguments failed validation
target_ids=[]
plan_id=null
```

失败发生在 Pydantic Schema 阶段，尚未进入 Target Resolution、Parser、Policy、ActionPlan 或 Approval。

### 4.6 第 7 次 LLM 调用：修改命名格式，但重复关系不变

模型把连字符改成下划线，并显式增加空的 `additional_stop_conditions`：

```text
restart_order_svc
verify_supervisor_status
verify_port_listen
```

但是第二批仍然复制第一批的全部 `step_id`，所以再次得到相同的通用 `invalid_arguments`。

原始 reasoning 反映出模型对约束的错误理解：它曾判断“不同 batch 中重名应该没问题”。这说明问题并非 JSON 格式损坏，而是模型可见合同没有让“跨批次全局唯一”这一要求形成明确认知。

### 4.7 第 8 次 LLM 调用：进一步缩短 ID，仍然重复

第三份计划把步骤缩短为：

```text
第一批：s1、v1、v2
第二批：s1、v1、v2
```

仍然违反同一条全局唯一约束，再次返回同样的通用错误。

### 4.8 第 9 次 LLM 调用：wall-clock 到期

第 8 次响应完成后，Workflow 再次进入 `reason` 节点并启动第 9 次 LLM 调用。此时 120 秒预算只剩约 3.7 秒。

Runner 使用剩余 wall time 包裹整个 Node。到期后：

```text
llm_error=CancelledError
runtime_event=budget_exceeded
dimension=wall_seconds
limit=120.0
used≈120.006
last_node=reason
response=null
```

Session 状态被标记为 failed，Console 最终打印通用的 `Session run failed`。

## 5. LLM 调用耗时与成本特征

| LLM call | 主要目的 | 延迟 | 输入 tokens | 输出 tokens |
|---:|---|---:|---:|---:|
| 1 | Inventory | 3.197 秒 | 3,302 | 112 |
| 2 | 第一轮只读计划 | 6.721 秒 | 3,769 | 508 |
| 3 | `/proc` 调查 | 8.692 秒 | 4,305 | 486 |
| 4 | 精确进程调查 | 8.618 秒 | 8,454 | 638 |
| 5 | Supervisor 与应用调查 | 6.372 秒 | 10,101 | 436 |
| 6 | 第一份受控计划 | 32.798 秒 | 12,338 | 2,277 |
| 7 | 第一次盲目修正 | 24.133 秒 | 14,663 | 1,879 |
| 8 | 第二次盲目修正 | 24.756 秒 | 16,591 | 1,694 |

前八次模型调用累计约 115.287 秒。三次受控计划生成累计约 81.687 秒，是本次 wall-clock 耗尽的主要直接消耗来源。

每次失败结果进入上下文后，下一次请求都携带更多历史，输入 tokens 从 12,338 增加到 16,591。错误反馈没有增加有效纠错信息，却持续增加上下文和生成成本。这是典型的“可恢复错误不可观测，导致 Agent 空转”。

## 6. 已证实的直接根因

### 6.1 跨批次 `step_id` 重复

`ExecuteControlledCommandsInput.validate_plan()` 会把所有 batch 的 write steps 和 verification steps 放在一起检查：

```python
step_ids = tuple(
    step.step_id
    for batch in self.batches
    for step in (*batch.write_steps, *batch.verification_steps)
)
if len(set(step_ids)) != len(step_ids):
    raise ValueError("step_id values must be unique")
```

对应文件：

```text
fleetops/tools/builtin/linux_execute_controlled_commands.py
```

正式 Phase 3 指南也要求 `target_ids`、`batch_id`、`step_id` 各自唯一。因此当前 validator 的“计划级全局唯一”方向与设计基线一致，不应为了迁就这次模型输出简单改成“每批唯一”。

### 6.2 三份原始参数的本地复验结果

使用项目当前虚拟环境和同一个 `ExecuteControlledCommandsInput.model_validate_json()` 对 JSONL 中第 6、7、8 次模型调用进行复验，三次均得到：

```text
Value error, step_id values must be unique
```

只给第二批步骤 ID 添加 `-app02` 后，三份计划均可通过 Schema：

```text
total_steps=6
timeout_sum=70.0
schema=VALID
```

这证明本次 `invalid_arguments` 的直接原因已经定位，不是 working directory、timeout 类型、batch 数量、JSON 语法或 `shell_dialect`。

## 7. 促成故障的接口与架构问题

### 7.1 模型可见 JSON Schema 表达不了全部跨字段约束

模型看到的 Schema 可以表达：

- 单个 `step_id` 的正则格式；
- batch、step 数量上下限；
- timeout 的单字段上下限；
- 必填字段和额外字段禁止。

但 Pydantic `model_validator` 中的以下关系不会自动完整呈现在普通 JSON Schema 中：

- `step_id` 跨所有批次全局唯一；
- batch 的有序目标并集必须等于顶层 `target_ids`；
- 第一批必须恰好一个 canary；
- 所有远端步骤总数不超过 12；
- 所有步骤 timeout 总和不超过 100 秒。

因此，只有运行时 validator 知道这些规则，模型无法仅依靠当前字段 Schema 推导出全部合同。

### 7.2 Tool Description 没有补足不可由 Schema 表达的约束

当前 `TOOL_DESCRIPTION` 强调了完整计划、绝对工作目录、canary、后续目标、验证、审批和测试环境边界，但没有明确列出上述计划级不变量。

这与本次模型行为直接相关：模型持续修改字符格式和可选字段，却始终没有修改跨批次唯一性。

初步判断：Tool Description 或字段 description 应补充“模型完成调用所必需、但 JSON Schema 无法表达”的不变量。不得在 Prompt 或 Tool Description 中硬编码 Supervisor、Nginx 等具体答案。

### 7.3 ToolRuntime 丢弃了可安全返回的 ValidationError 细节

当前 ToolRuntime 捕获以下异常：

```text
ValidationError
JSONDecodeError
TypeError
ValueError
```

然后统一返回：

```text
invalid_arguments
Tool arguments failed validation
```

这实现了 fail closed，也避免泄漏内部 traceback，但把“安全”做成了“完全不可纠正”。`step_id values must be unique` 不包含秘密、远端输出或内部堆栈，理论上可以映射成有限、稳定、结构化的模型可见错误。

初步判断：需要研究成熟 Agent 如何在以下目标之间平衡：

- 不向模型暴露内部异常、秘密或不可信数据；
- 给出足够精确的字段位置、稳定错误码和可执行修正方向；
- 控制错误条数与文本长度，避免错误本身膨胀上下文；
- 让 UI、Audit 和模型上下文分别获得适合自身的错误详细度。

### 7.4 Agent 缺少针对“同类校验错误重复出现”的收敛机制

Prompt 已要求不要重复相同调用，但三次请求在字符层面不同，在语义上却违反同一条规则。当前循环没有识别“连续三次相同 validation code”的现象。

待调研：成熟 Agent 是依靠精确错误反馈自然纠正，还是还会增加以下机制：

- 同一 Tool、同一规范化错误的重试上限；
- 参数差异与失败原因的语义指纹；
- 连续无进展时转为明确回答或请求用户输入；
- 为可恢复参数错误保留独立的小预算，而不是消耗整个 Run；
- 对完全相同 Tool Call 做去重，对不同参数但同因失败做收敛检测。

不应在调研前直接增加一个粗暴的“失败两次就结束”，否则可能破坏模型正常自我修正能力。

### 7.5 64 次调用预算与 120 秒墙钟预算缺少产品层面的联合解释

单纯把 `max_steps` 和 `max_llm_calls` 提高到 64，并不意味着模型一定能进行 64 次调用。以本次模型延迟计算，8 次调用已经消耗约 115 秒。

当前预算本身工作正常；问题在于：

- 用户和开发人员容易把调用次数上限理解成实际可用轮数；
- Console 没有显示剩余 wall time；
- 模型开始第 9 次调用时只剩约 3.7 秒，没有足够时间完成一次正常响应；
- 没有按近期延迟估计“是否值得再启动一次模型调用”。

待调研成熟实现如何处理绝对 deadline、单次请求 timeout、剩余时间、重试退避和费用预算之间的关系。提高 wall time 可能是人工验收环境的必要调整，但它只能增加容错空间，不能代替错误可纠正性修复。

### 7.6 SessionService 把可诊断终止压缩成通用错误

WorkflowRunner 已经返回：

```text
status=budget_exceeded
error_code=budget_exceeded
error_message=Budget exceeded: wall_seconds
```

但该状态没有产生最终 FleetOpsResponse。SessionService 在 `response is None` 时抛出通用 `RUN_FAILED`，CLI 最终只能打印 `Session run failed`。

初步判断：需要区分至少三种信息层：

1. 面向模型的安全失败观察；
2. 面向操作员的安全、可行动终止原因；
3. 面向开发调试的完整 transcript 和内部异常链。

不能为了显示细节直接把 traceback 打到普通终端，也不能继续让操作员只看到没有诊断价值的通用错误。

### 7.7 普通模式、调试模式和 `/history` 的语义不同

本次启动时 `调试模式=false`，所以：

- LLM Request/Response、reasoning、Runtime Event 不实时打印；
- 它们仍然完整写入 JSONL；
- `/history` 只打印本 Session 的用户可见对话，不是内部执行轨迹；
- 本次异常直接退出 Console，用户没有机会在同一进程内再输入 `/history`。

这不是 JSONL 丢失，但普通操作员体验仍需评估：遇到失败时是否至少应打印错误码、Run ID、记录文件和安全摘要。

## 8. 尚未触发但已复现的第二层问题

### 8.1 当前验证命令不能命中 demo 写 Policy

给第二批步骤 ID 加唯一后，Schema 可以通过；继续使用本地 Parser、Inventory 和真实 `config/policies/demo.yaml` 对第三份计划预检，Policy 返回：

```text
disposition=deny
reason_code=write_disabled
safe_reason=Write capabilities are disabled
```

原因是模型提交的验证命令为：

```text
supervisorctl -c /run/fleetops/supervisord.conf status
cat /proc/net/tcp
```

当前 demo 受控写规则允许的相关精确模式为：

```text
supervisorctl -c /run/fleetops/supervisord.conf status order-service
ss -ltn
pgrep -f /opt/fleetops-demo/app.py
```

本次真实运行没有到达 Policy，所以这不是当前 `invalid_arguments` 的直接原因；但如果只修 step ID，下一次运行很可能在 Policy 阶段继续失败。

### 8.2 初步架构疑问

当前 PermissionRequest 把写步骤和验证步骤的全部规范命令放在同一个 WRITE 请求中匹配一条 Policy rule。因此，验证命令虽然自身是只读的，也必须在该写规则的 `command_patterns` 和 `path_prefixes` 范围内。

需要调研和决定：

- 受控计划中的 verification 是否应该继续和写步骤共享一份整体授权；
- Policy 是否应对 write commands 与 verification commands 使用不同资源/效果维度，但仍冻结在同一个 ActionPlan；
- 如何让模型知道“验证必须可被受控计划 Policy 接受”，又不把具体服务命令模板硬编码进 Prompt；
- Policy 拒绝时应返回 `write_disabled`，还是更精确但安全的 `command_not_allowed`、`path_not_allowed` 或 `verification_not_allowed`；
- 模型是否应优先复用调查阶段已成功的验证方式，以及调查允许集与受控验证允许集如何保持一致。

这一部分必须结合成熟 Agent 的 Policy、Sandbox、Approval 和 Tool error 设计调研后再决定，不能只为通过 demo 扩大命令白名单。

## 9. 本次系统正确发挥作用的部分

问题严重，但安全边界本身没有失守：

- Schema 在任何 Policy 和远端执行前拒绝了不完整合同；
- 三次失败均未生成 ActionPlan；
- 没有向用户展示一个与实际计划不同的审批对象；
- 没有因用户原始请求包含“重启”就绕过 `/approve`；
- 没有在错误后自动执行或猜测写命令；
- wall-clock 硬预算确实取消了超时 Node；
- 完整 JSONL 在异常退出时仍然落盘；
- argv 通配符防误用优化没有妨碍 `find` 自己解释模式；
- demo Docker 容器和 order-service 未被本次失败运行修改。

因此未来修复的目标是提高可纠正性、可观测性和闭环成功率，而不是削弱现有 fail-closed、审批、canary 和预算边界。

## 10. 初步涉及的代码位置

以下仅是候选修改面，不代表全部都必须修改。

### 10.1 受控 Tool 合同

```text
fleetops/tools/builtin/linux_execute_controlled_commands.py
```

重点：

- `TOOL_DESCRIPTION`；
- 输入字段 description；
- `ExecuteControlledCommandsInput.validate_plan()`；
- 全局唯一、总步骤数和总 timeout 等模型可见约束；
- Tool 输出是否能承载安全的结构化校验信息。

初步方向：保持 validator 的安全要求，把不可由 JSON Schema 表达的关键不变量准确传达给模型。

### 10.2 ToolRuntime 参数校验和失败投影

```text
fleetops/tools/core/runtime.py
fleetops/tools/core/types.py
```

重点：

- `_validate()` 对 Pydantic ValidationError 的处理；
- `ToolError`、`ToolResult` 和 `model_context` 的安全字段；
- UI、Audit、Evidence、模型上下文是否需要不同错误视图；
- 错误详情的脱敏、稳定错误码、数量和长度上限。

### 10.3 Agent 主循环与 Prompt

```text
fleetops/agents/fleetops/prompts.py
fleetops/agents/fleetops/nodes.py（以当前实际文件为准）
fleetops/agent_runtime/workflow/
```

重点：

- 相同错误的重复修正是否需要运行时收敛；
- 剩余预算不足时是否启动新 LLM 请求；
- Prompt 是否只补充通用行为，不包含 Supervisor/Nginx 答案；
- Tool Outcome 如何进入下一轮模型上下文。

### 10.4 Policy 与 Permission Request

```text
fleetops/application/services/permission_service.py
fleetops/application/ports/policy.py
config/policies/demo.yaml
```

重点：

- 写步骤与验证步骤如何投影为资源、效果和命令模式；
- 没有规则完全匹配时 `write_disabled` 的语义是否足够准确；
- Policy 如何给出安全、稳定、可纠正的拒绝原因；
- 不扩大通配范围、不泄漏敏感策略细节的前提下提高计划成功率。

### 10.5 Budget、取消和 Session 错误

```text
fleetops/agent_runtime/budgets.py
fleetops/agent_runtime/workflow/runner.py
fleetops/config/runtime.py
fleetops/agents/fleetops/session_service.py
```

重点：

- hard deadline 与单次 LLM timeout；
- 剩余 wall time 是否足够启动下一次调用；
- `budget_exceeded` 如何形成安全 FleetOpsResponse；
- Session 状态、Audit 状态和 Console 返回码是否保持一致。

### 10.6 Console 与 transcript

```text
fleetops/console/cli.py
fleetops/console/display.py
fleetops/console/session.py
fleetops/console/transcript.py
```

重点：

- 普通模式失败摘要；
- 调试模式完整轨迹；
- `/history` 的用户可见历史语义；
- JSONL 的开发调试语义；
- 异常结束后仍能给出 Run ID、文件路径和安全根因。

### 10.7 测试

```text
tests/unit/tools/
tests/unit/runtime/
tests/unit/sessions/
tests/unit/console/
tests/integration/test_ssh_fleetops.py
```

应补充或强化：

- 两个 batch 复用 `step_id` 时，模型可见结果包含稳定可纠正原因；
- 修正 ID 后完整计划能到达 `AWAIT_APPROVAL`；
- 不合规 verification 返回精确而安全的 Policy 原因；
- wall time 到期时 Console 不只显示通用失败；
- 连续同类参数错误不会无限消耗预算；
- 未批准时远端写调用严格为零；
- canary 未通过时 app-02 写调用严格为零；
- 正常 `/approve` 后按冻结计划执行，不重新让模型生成命令。

## 11. 修复前的验收目标草案

外部调研完成后，正式修改方案至少应覆盖以下可验证结果：

1. 模型第一次提交跨批次重复 `step_id` 时，收到安全、稳定、明确的错误；
2. 下一轮模型能只修改相关字段，不需要盲改命名风格或可选字段；
3. 合法的双实例 canary 计划在合理 LLM 调用数内进入 `AWAIT_APPROVAL`；
4. `/approve` 前主机写调用为零；
5. ActionPlan 中 app-01 为唯一 canary，验证通过后才执行 app-02；
6. 进程、服务状态和监听端口验证均来自计划冻结内容；
7. Policy 拒绝对模型和操作员都可理解，但不泄漏内部规则、秘密或 traceback；
8. 预算到期时 Session、Audit、JSONL 和 Console 对终止类型表述一致；
9. 普通模式保持简洁，调试模式和 JSONL 保留完整轨迹；
10. 不增加第二套 CLI、Workflow、专用重启 Tool 或硬编码服务管理命令。

建议为真实模型验收增加量化指标，但阈值应在多次样本后确定：

- 从用户输入到 `AWAIT_APPROVAL` 的 LLM calls；
- 重复 validation error 次数；
- 总 wall time；
- 输入/输出 token；
- 从 Policy 拒绝到合法新计划的修正轮数；
- 成功计划中事实引用和验证覆盖率。

## 12. 为什么先调研成熟 Agent，而不是立即打补丁

本次问题表面上可以通过两行描述和一条错误信息缓解，但它实际横跨：

- 模型可见 Tool 合同；
- JSON Schema 与跨字段 validator；
- Tool error 的安全投影；
- Agent 循环收敛；
- Policy 拒绝的可纠正性；
- 绝对 deadline 与模型调用预算；
- Session、CLI、Audit 和 transcript 的错误分层。

如果只在当前错误点增加特殊判断，容易形成以下坏结果：

- 为 `step_id` 写一个孤立 Prompt 补丁，下一次又在 batch/timeout 约束上重复失败；
- 把完整 Pydantic traceback 暴露给模型或用户；
- 为通过 demo 泄漏或硬编码 Policy 的具体命令模板；
- 简单增大预算，让不可收敛循环消耗更多时间和 tokens；
- 在 Console、Runtime、Session 分别维护不同的错误格式；
- 为某个服务新建专用 Tool，破坏通用受控 Shell 主线。

因此应先研究成熟 Agent 如何抽象相同问题，再将可复用机制映射到 FleetOps 的安全边界。

## 13. 成熟 Agent 源码调研的总方法

调研对象以 Codex、OpenCode 为主，可按需要补充 OpenHands、LangGraph/Agents SDK 类运行时作为对照。调研不是比较功能列表，而是追踪同一个失败场景在源码中的端到端生命线。

每个项目都应选定具体版本或 commit，并记录：

```text
项目名称
仓库 URL
commit/tag
许可证
阅读日期
相关入口
是否通过本地实验验证
```

禁止只阅读 README 后直接下结论。至少完成一次以下链路追踪：

```text
模型生成非法 Tool 参数
→ 参数解析/Schema 校验
→ 错误对象标准化
→ 错误进入会话/上下文
→ 模型决定重试或停止
→ 预算与 deadline 更新
→ UI/CLI 展示
→ transcript/trace 持久化
```

再完成一次高风险动作链路追踪：

```text
模型提出高风险动作
→ Policy/Sandbox 判断
→ 用户看到精确计划
→ approve/deny
→ 授权绑定与防重放
→ 执行
→ 验证
→ 失败停止
→ 最终解释与审计
```

## 14. 阅读 Codex 源码时要重点看什么

### 14.1 资料边界

编写本文时，官方 Codex 手册拉取请求返回 HTTP 403，当前环境也没有可调用的 OpenAI Developer Docs MCP。因此本文不声称 Codex 已采用某个具体内部实现，也不预写未经源码确认的文件路径。

后续调研应优先使用：

1. OpenAI 官方公开 Codex 文档；
2. OpenAI 官方公开源码仓库及固定 commit；
3. 可复现的本地 CLI 实验；
4. 最后才是二手文章，并明确标为非权威参考。

### 14.2 Tool 参数错误怎样回到模型

重点追踪：

- Tool 参数在哪里反序列化和校验；
- JSON 语法错误、Schema 错误、执行错误是否使用不同类型；
- 错误是否包含字段路径、稳定 code 和可修正摘要；
- 哪些内部信息会被过滤；
- 模型下一轮看到的 Tool Result 与终端看到的内容是否相同；
- 错误内容是否有限长、可序列化、可持久化；
- 同一错误再次出现时是否有专门收敛逻辑。

搜索概念建议：

```text
tool call
function call
invalid arguments
schema validation
tool error
tool output
conversation item
turn state
retry
```

### 14.3 Agent loop 如何判断继续、停止和重试

重点追踪：

- 一次 turn 的主循环入口；
- 模型响应、Tool 调用、Tool 结果如何追加到上下文；
- Tool 失败后由模型自由重试，还是 Runtime 根据错误类型决策；
- 完全相同调用是否去重；
- 连续无进展是否触发停止；
- retry 是 provider 传输重试、模型重试还是任务级重新规划；
- 用户输入、审批等待和普通 Tool 失败是否使用不同状态机。

### 14.4 Deadline、取消与预算

重点追踪：

- turn、单次模型请求、Tool 执行各自是否有 deadline；
- 剩余时间不足时是否还会启动一次新模型调用；
- 取消信号如何从 UI 传播到 LLM、Tool 和子进程；
- 超时后是否保留部分状态；
- token、费用、步骤、重试次数、wall time 如何共同限制循环；
- budget exceeded 如何形成用户可见结果，而不是通用异常。

### 14.5 Sandbox、Policy 和 Approval 如何配合

重点追踪：

- 模型是否知道能力边界的类别，而不知道敏感规则细节；
- deny 的原因对模型是否可纠正；
- 用户批准的是抽象意图还是精确命令；
- 审批是否绑定 cwd、环境、命令、参数和作用范围；
- 参数改变后是否强制重新审批；
- 授权是否一次性、是否防重放；
- Tool 校验失败与权限拒绝是否清晰区分；
- fail closed 如何避免演变成“只返回不可理解的 denied”。

### 14.6 事件、trace 与 CLI 展示

重点追踪：

- 是否存在统一事件模型；
- 模型边界、Tool 边界、审批、预算和取消是否都有事件；
- 普通模式、verbose/debug 模式分别展示什么；
- 完整轨迹如何持久化、脱敏和关联 run/turn/session；
- 异常退出时是否仍能落盘；
- 用户可见对话历史与开发调试 trace 是否明确分离；
- 顶层错误是否保留安全 cause code 和原始事件引用。

### 14.7 Context 管理

本次输入 tokens 随失败轮次显著增加，因此还要研究：

- Tool 输出如何截断、摘要或引用；
- 大型历史是否做 compaction；
- 错误重试时是否重复发送全部 Tool Specs 和历史；
- reasoning、Tool 原始输出和用户可见消息分别如何保存；
- trace 中保存完整信息时，模型上下文是否只保留必要投影；
- 如何确保压缩不丢失审批对象、错误原因和关键事实。

## 15. 阅读 OpenCode 源码时要重点看什么

不预设 OpenCode 的具体目录结构；先从 CLI/Server 入口识别 Session、Message、Tool、Permission、Event 的真实所有者，再沿调用图追踪。

重点问题：

### 15.1 Session 与消息部件

- 一次用户输入如何形成 session/turn/message；
- assistant 文本、reasoning、tool call、tool result、error 是否是不同 message part；
- 部分流式结果和最终状态如何合并；
- 异常退出后是否可恢复或重放显示；
- UI 历史与模型上下文是否来自同一事实源。

### 15.2 Tool registry 与参数校验

- Tool Schema 如何声明并提供给不同模型 Provider；
- 参数校验在 Provider adapter、Tool registry 还是执行器发生；
- validator 错误如何序列化回 assistant loop；
- 跨字段约束如何写入模型可见合同；
- Tool 自定义错误与统一 Runtime 错误怎样分层。

### 15.3 Permission/Approval

- 权限请求的最小对象是什么；
- 规则匹配失败会返回什么可见原因；
- 是否支持按命令、路径、Tool、Session 或规则持久批准；
- approve 后是否重新解析或验证参数；
- 权限状态怎样进入 UI 和会话；
- 拒绝后模型是重规划、回答还是再次请求。

### 15.4 主循环、重试与恢复

- Tool error 后主循环的 route；
- provider error 与 model-generated invalid args 是否区别重试；
- 连续失败的上限和退避；
- session abort/cancel 怎样中止进行中的请求与进程；
- context compaction 后 Tool call/result 配对如何保持；
- 服务重启后 session 是否能恢复，以及哪些状态不允许自动重放。

### 15.5 日志与可观测性

- event bus、日志、持久化 session 之间的关系；
- 是否能从一次 CLI 报错定位到具体 turn、tool call 和 cause；
- 敏感字段在哪里脱敏；
- debug 输出是否会改变运行行为；
- 测试如何断言事件顺序和失败收口。

搜索概念建议：

```text
session
message part
tool state
permission
approval
retry
abort
event
snapshot
compaction
```

## 16. 两个项目都必须回答的对照问题

| 关注点 | 必须得到的答案 |
|---|---|
| 非法 Tool 参数 | 模型下一轮究竟看到什么结构？ |
| 跨字段约束 | 如何让模型提前知道 JSON Schema 表达不了的规则？ |
| 错误安全 | 哪些详情保留，哪些详情被脱敏或截断？ |
| 重复失败 | 如何判断模型在有效修正还是空转？ |
| 预算 | 剩余 deadline 不足时是否仍启动新调用？ |
| Policy deny | 是否给模型稳定、可纠正但不泄密的原因？ |
| 审批 | 用户批准的内容是否与最终执行字节级一致？ |
| 参数变化 | 是否强制生成新计划并重新审批？ |
| 取消 | LLM、Tool、远程动作分别如何停止？ |
| unknown | 已下发但结果未知时是否禁止自动重放？ |
| 历史 | 用户对话、模型上下文和调试 trace 是否分层？ |
| 错误展示 | CLI 如何从底层 cause 生成安全可行动信息？ |
| 测试 | 是否有真实或仿真的端到端失败场景？ |

## 17. 建议执行的源码实验

仅阅读源码容易误判。每个候选项目至少运行以下受控实验，并记录输入、事件、模型可见内容和最终 UI：

### 实验 A：重复 ID 或跨字段错误

构造一个字段格式合法、但跨对象关系错误的 Tool Call，观察：

- 错误发生在哪一层；
- 模型是否得到具体约束；
- 下一次是否能一次纠正；
- 是否产生无效执行或审批。

### 实验 B：连续三次同类 invalid arguments

观察系统是否：

- 继续无限循环；
- 有同类错误计数；
- 主动停止并解释；
- 消耗什么预算。

### 实验 C：deadline 在模型调用中到期

观察：

- 请求是否真正取消；
- trace 是否完整；
- session 是否保留；
- CLI 是否显示 timeout/budget cause；
- 下一次能否安全继续。

### 实验 D：高风险命令被 Policy 拒绝

观察模型得到的是：

- 只有 denied；
- 规则类别；
- 字段级原因；
- 允许命令清单；
- 还是需要重新调查的提示。

重点评价安全与可纠正性的平衡，而不是拒绝后是否“想办法绕过”。

### 实验 E：批准后参数被修改

确认系统是否：

- 检测 hash/参数变化；
- 拒绝旧授权；
- 要求重新批准；
- 防止重复执行。

### 实验 F：异常退出后的历史

在 Tool 执行或模型流式响应中断进程，确认：

- 已发生事件是否落盘；
- 用户可见对话是否可恢复；
- 进行中的高风险动作如何标记 unknown；
- 是否会在恢复后自动重放。

## 18. 调研产出模板

每个项目调研完成后，应提交一份独立记录，至少包含：

```text
1. 项目、版本、commit、许可证
2. 端到端调用图
3. 关键类型与所有权
4. Tool 参数错误的数据结构
5. 模型实际看到的错误内容
6. 循环、重试、预算和取消规则
7. Policy/Sandbox/Approval 规则
8. CLI、事件和持久化机制
9. 已运行实验及原始证据
10. 可借鉴机制
11. 不适合 FleetOps 的机制及原因
12. 映射到 FleetOps 的候选修改点
13. 安全风险与兼容性风险
```

最终再建立对照矩阵：

| FleetOps 问题 | Codex 做法 | OpenCode 做法 | 其他项目 | FleetOps 决策 | 决策理由 |
|---|---|---|---|---|---|
| Schema 不可见约束 | 待调研 | 待调研 | 待调研 | 待定 | 必须有源码/实验依据 |
| ValidationError 投影 | 待调研 | 待调研 | 待调研 | 待定 | 同上 |
| 重复失败收敛 | 待调研 | 待调研 | 待调研 | 待定 | 同上 |
| Policy deny 可纠正性 | 待调研 | 待调研 | 待调研 | 待定 | 同上 |
| Deadline 与预算 | 待调研 | 待调研 | 待调研 | 待定 | 同上 |
| Session/CLI 错误分层 | 待调研 | 待调研 | 待调研 | 待定 | 同上 |

## 19. 调研时必须坚持的原则

1. **学习机制，不照搬代码。** FleetOps 是多服务器运维 Agent，安全边界和 coding agent 不完全相同。
2. **固定源码版本。** 所有结论必须绑定 commit/tag，避免引用漂移。
3. **事实与推断分开。** 阅读到的代码、运行实验和个人判断分别记录。
4. **端到端追踪。** 不只看某个漂亮的 error type，要确认它最后是否真的进入模型上下文和 UI。
5. **保留 FleetOps 上位约束。** 不因外部项目设计不同而削弱 ActionPlan、审批、canary、unknown 不重放、Audit/Evidence。
6. **不泄漏 Policy。** 可纠正性不等于把服务器秘密、完整白名单或内部 traceback 发送给模型。
7. **不硬编码业务答案。** 不把 Supervisor/Nginx 命令写进 Prompt 或专用 Tool。
8. **不新建平行主线。** 不增加第二个 CLI、第二个 Workflow、第二套 ToolRuntime 或平行 ActionPlan。
9. **先实验再移植。** 候选机制必须先通过本次失败的最小复现测试。
10. **预算不是正确性的替代品。** 先让错误可纠正，再依据真实延迟调整 wall time。

## 20. 后续工作顺序建议

本文落盘后，建议按以下顺序推进：

1. 冻结本次 JSONL、Run ID 和复验脚本输出，保留为问题证据；
2. 分别调研 Codex 和 OpenCode 的非法 Tool 参数闭环；
3. 调研两者的 Policy/Approval、预算取消和 Session/trace 分层；
4. 运行第 17 章的最小实验；
5. 完成对照矩阵，明确哪些机制适合 FleetOps；
6. 形成单独的修复设计，不直接在本问题档案中把候选方向升级为结论；
7. 经评审后再修改代码和版本合同；
8. 先运行纯本地单元/集成测试，再由人工通过唯一 `fleetops-console` 完成真实 demo 验收。

## 21. 当前结论

目前可以确定：

- 直接失败原因是受控计划跨批次复用 `step_id`；
- 模型可见合同和通用错误反馈共同造成三次无效修正；
- wall-clock 是最终终止保险丝，不是最初业务失败；
- SessionService/CLI 隐藏了底层安全可展示的预算原因；
- 只修 `step_id` 后仍可能遭遇 verification 与 demo Policy 不匹配；
- 安全治理没有被绕过，本次没有任何远端写入；
- 最终修复不应是单点 Prompt 补丁或简单扩大预算，而应在成熟 Agent 源码调研后，统一处理 Tool 合同、错误投影、循环收敛、Policy 可纠正性、预算取消和错误分层。

本文后续只补充新证据、调研链接和决策引用；正式实现要求继续以 Phase 3 实施指南及评审通过的修复设计为准。
