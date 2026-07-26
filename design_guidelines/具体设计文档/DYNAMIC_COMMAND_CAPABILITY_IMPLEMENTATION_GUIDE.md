# 动态命令 Tool 实施指南

> 文档状态：Phase 2.5 已实现基线
> 更新时间：2026-07-26
> 上位约束：[FLEETOPS_PRODUCT_BLUEPRINT.md](../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)  
> 配套测试：[REAL_LLM_DYNAMIC_COMMAND_TEST_PLAN.md](../测试方案/REAL_LLM_DYNAMIC_COMMAND_TEST_PLAN.md)
> 真实模型观测台：[live_agent_harness/README.md](../../fleetops/devtools/live_agent_harness/README.md)

## 1. 决策结论

FleetOps 的通用调查能力不能由一组写死 Shell 的语义 Tool 定义上限。正确分工是：

- LLM 根据用户任务、Inventory 和前序回执生成合适的命令计划；
- 模型输出的是 Function Call 中的结构化 `argv`，不是自由 Shell 文本；
- ToolRuntime 解析、校验、授权并调度 Tool 执行命令，LLM 永远不持有 SSH 连接；
- 默认能力空间不注册按命令语义拆分的固定调查 Tool；
- Tool Call、参数、回执和 Evidence 必须进入 State，随后重新交给 LLM 决策。

因此禁止以下伪 Agent 实现：模型只能从 `check_cpu`、`check_disk`、`check_port` 等人为写死分支中选择，而每个 Tool 内部永远执行固定命令。通用调查必须保留模型在结构化、安全边界内规划命令的能力。

## 2. 当前闭环

```mermaid
flowchart TD
    U["用户：查询每台容器基础信息"] --> R1["ReasonNode 第一次调用 LLM<br/>System Prompt + 历史 + 全部 Tool Specs"]
    R1 -->|"未知目标"| IC["assistant Tool Call<br/>fleetops_get_environment_context {}"]
    IC --> GW1["ToolRuntime<br/>Registry · Schema · Environment · Audit"]
    GW1 --> IR["Environment Context Result<br/>环境、host_id、地址、端口、角色、服务拓扑"]
    IR --> H1["assistant Tool Call + role=tool Result<br/>写入 State.messages"]
    H1 --> R2["ReasonNode 第二次调用 LLM"]
    R2 --> DC["assistant Tool Call<br/>linux_execute_readonly_commands<br/>target_ids + commands + argv"]
    DC --> V["Pydantic + 命令策略 + Inventory TargetResolver<br/>拒绝高危/非法目标"]
    V --> SSH["LinuxHandlers + AsyncSSH<br/>Tool 执行，不是 LLM 执行"]
    SSH --> RR["stdout · stderr · exit_status · duration<br/>partial/failed · Evidence"]
    RR --> H2["动态命令 Tool Call + role=tool Result<br/>写入 State.messages"]
    H2 --> R3["ReasonNode 第三次调用 LLM"]
    R3 -->|"证据足够"| OUT["按 host_id 汇总并引用 Evidence"]
    R3 -->|"仍缺事实"| R2
```

这不是“Tool 调用模型再解析自然语言”。Provider 原生 Tool Calling 已经完成结构化输出：模型看见 Description/Schema 后直接生成 `LLMToolCall.arguments_json`；Tool 从这里开始接管确定性流程。

## 3. Tool 命名和模型可见性

所有模型可见名称必须匹配：

```text
^[a-z][a-z0-9_]{2,63}$
```

即只使用小写字母、数字和下划线。禁止点号和连字符。默认模型可见 Tool 仅为：

```text
fleetops_request_user_input
fleetops_get_environment_context
linux_execute_readonly_commands
```

注册流程为：

```text
ToolDefinition + ToolHandler
→ 显式 allowlist 按名称加载
→ ToolRegistry 启动时检查唯一名称
→ RunSpec 冻结本次可见 tool_names
→ ToolDefinition.to_llm_spec()
→ 每次 LLMRequest.tools
→ OpenAI-compatible function.name/description/parameters
```

模型通过每次请求携带的 `LLMRequest.tools` 得知有哪些 Tool，而不是依赖模型预训练记忆。运行中不可静默新增、改名或替换 Tool。

## 4. `linux_execute_readonly_commands` 合同

### 4.1 模型输入

```json
{
  "target_ids": ["gateway-01", "app-01"],
  "commands": [
    {
      "command_id": "kernel",
      "purpose": "读取内核与架构信息",
      "target_ids": ["gateway-01"],
      "argv": ["uname", "-a"],
      "timeout_seconds": 10
    },
    {
      "command_id": "memory",
      "purpose": "读取内存容量与可用量",
      "target_ids": ["app-01"],
      "argv": ["cat", "/proc/meminfo"],
      "timeout_seconds": 10
    }
  ]
}
```

约束：

- `target_ids` 必须来自 Inventory，顶层集合必须等于所有 command 引用目标的并集；
- `command_id` 在一次计划内唯一；
- `argv` 是参数数组，不接受 `"uname -a | ..."` 这类 Shell 字符串；
- 不同主机可以使用不同命令，同一命令也可以安全地作用于多个目标；
- 单次计划、参数数量、参数长度和每条命令超时均有上限。

### 4.2 Tool 输出

每个 command × target 返回：

```text
target_id / command_id / purpose / argv
status / exit_status
stdout / stderr / duration_ms
error_code
stdout_truncated / stderr_truncated
```

传输成功但进程退出码非零仍是“命令已完成”，模型应结合 `exit_status/stderr` 判断含义；SSH 超时或传输异常是 `failed`。一个目标部分命令失败时目标状态为 `partial`。

### 4.3 安全分层

第一层是模型行为约束：System Prompt、Tool Description、字段 Description 和 JSON Schema 明确只读、无提权、无写入、无服务控制、无包管理、无外联、无敏感路径。

第二层是确定性校验：当前 `command_policy.py` 拒绝 Shell/解释器、提权工具、文件修改、进程/服务控制、包管理、外联工具、Shell 运算符、命令替换、危险 `find/sysctl/ip` 参数和敏感路径。

第三层是执行治理：ToolRuntime 可见性、Inventory 目标解析、Policy、Audit、预算、并发/超时、Evidence、脱敏和 strict host-key SSH。

第四层应由部署环境提供：专用低权限 SSH 用户、只读或受限文件系统、无秘密环境、网络出口限制、容器/虚拟机隔离和操作系统审计。

必须承认边界：开放海量命令空间与证明“任意二进制绝对无副作用”不可同时成立。Description 可能被模型违反，正则/黑名单也可能遗漏，因此生产安全不能只依赖前两层。当前 Tool 适合受控 demo/测试环境的只读调查；扩大生产范围前必须完成低权限与隔离验证。

## 5. 会话历史合同

一次 Tool 调用必须保留两条消息：

1. assistant 消息：保存 `tool_calls`，其中包括 call id、Tool 名和原始 `arguments_json`；动态命令的每条 `argv` 因而可追溯。
2. tool 消息：保存同 call id 对应的受控 `ToolResultPayload`，包含 status、summary、data、error_code、evidence_refs 和 Directive。

完整脱敏输出另存 EvidenceStore，State 保存 `ToolObservation` 与引用。下一次 `ReasonNode` 必须在这两条消息已经进入 `state.messages` 后才能调用模型。依赖环境背景结果的动态命令不得和环境背景调用在同一个模型响应中预先猜测。Tool Result 超过 Context 上限时也必须保持合法 JSON，使用包含 `truncated/original_bytes/preview/evidence_refs` 的有界信封，禁止直接从字符串中间截断 JSON。

当前实现位置：

- `ReasonNode` 保存 assistant Tool Call；
- `InvokeToolNode` 调用 ToolRuntime，并追加 role=tool 回执；
- `FleetOpsContextAssembler` 对 Tool Result 做有界投影；
- `Workflow` 根据 `ToolOutcome.directive` 从 `invoke_tool` 回到 `reason` 或进入 `await_user_input`。

## 6. 通用 Tool 模板

新增同类 Tool 时沿用以下最小结构，不在 Handler 内嵌第二个 LLM：

```python
class ExampleInput(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    target_ids: tuple[str, ...]
    operations: tuple[OperationSpec, ...]

class ExampleOutput(BaseModel):
    results: tuple[OperationResult, ...]

definition = ToolDefinition(
    name="domain_operation_name",
    description="告诉模型何时调用、参数格式、禁止事项和返回内容",
    input_model=ExampleInput,
    output_model=ExampleOutput,
    read_only=True,
    idempotent=True,
    concurrency_safe=True,
    exclusive=False,
    risk=ToolRisk.MEDIUM,
    timeout_seconds=30,
    max_attempts=1,
    target_kind=ToolTargetKind.HOST_SET,
    allowed_directives=frozenset({ToolDirective.CONTINUE_REASONING}),
)

async def handler(request: ExampleInput, execution) -> ToolOutcome:
    # 只做确定性校验、外部执行、归一化和回执；不再次调用模型。
    ...

registration = ToolRegistration(definition, handler)
```

审查清单：

- 名称是否为 `snake_case`；
- Description 是否说明使用时机、禁止事项、目标来源和输出语义；
- Schema 是否 `extra="forbid"`、有长度/数量/格式上限；
- Handler 是否只通过 Application Port 访问外部系统；
- 是否经过统一 TargetResolver、Policy、Audit、Evidence 和预算；
- Handler 返回的 Directive 是否属于 Definition 的允许集合；
- Tool Call 与 Result 是否都能进入下一轮模型历史；
- 是否有允许、拒绝、partial、超时和历史闭环测试。

## 7. 当前对齐判断

已经对齐：

- 单一 `Reason → Invoke → Reason` 主循环；
- Provider 原生 Tool Calling 和结构化参数；
- 动态只读命令 Tool、不同目标不同 argv、Tool 执行 AsyncSSH；
- 环境背景 Tool 提供环境信息、稳定 host_id、管理地址/端口、角色、标签和服务拓扑；
- 高危命令二次拦截、目标授权、Audit/Evidence 和消息历史回写；
- 默认不注册固定命令语义 Tool，调查命令由模型在结构化边界内规划。

不阻塞 Phase 2.5 的后续边界：

- 更长 Session 的精细全会话消息选择与预算优化放到 MVP 后处理；
- 当前命令策略定位于受控测试环境，生产级 OS 隔离在扩大部署范围时另行验证；
- 真实模型与真实容器 SSH 已按 `Environment Context → 动态命令 → 回答` 完成验收；
- Phase 3 写操作必须使用独立 ActionPlan/审批合同，不能复用此只读 Tool 偷渡写命令。

真实模型联调统一使用 `fleetops-live-test`（或 `python -m fleetops.devtools.live_agent_harness.cli`）。该开发工具复用正式 LLM Adapter、Agent、ToolRuntime、Policy、Evidence 和 SSH，只增加终端观测，不建立第二套业务 Workflow。它打印供应商实际返回的文本与 Tool Calls，但不声称能够读取模型未返回的隐藏思维链。
