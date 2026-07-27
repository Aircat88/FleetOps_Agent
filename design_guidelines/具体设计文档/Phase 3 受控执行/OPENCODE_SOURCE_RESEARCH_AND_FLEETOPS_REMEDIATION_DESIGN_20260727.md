# OpenCode 源码调研与 FleetOps Phase 3 故障修复设计

> 文档类型：源码调研、架构决策与实施建议
>
> 调研日期：2026-07-27
>
> 问题输入：[PHASE3_CONTROLLED_EXECUTION_INCIDENT_20260727_AND_AGENT_RESEARCH_GUIDE.md](./PHASE3_CONTROLLED_EXECUTION_INCIDENT_20260727_AND_AGENT_RESEARCH_GUIDE.md)
>
> FleetOps 实施基线：[PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md](./PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md)
>
> OpenCode 仓库：<https://github.com/anomalyco/opencode>
>
> 固定版本：`packages/opencode@1.18.7`
>
> 固定 commit：[`bc2d3df05f882dcc3291208e69881e625fd55c31`](https://github.com/anomalyco/opencode/tree/bc2d3df05f882dcc3291208e69881e625fd55c31)
>
> 分支与提交时间：`dev`，2026-07-27T07:32:58Z
>
> 许可证：MIT

## 1. 执行结论

FleetOps 不需要推倒重做，也不应只打一个 `step_id` Prompt 补丁。现有安全主干——ActionPlan 冻结、hash、Session revision、审批绑定、Authorization 单次消费、执行前 Policy 重检、canary 串行、unknown 不重放——方向正确，而且比 OpenCode 的通用 coding-agent 权限模型更适合多服务器运维。

需要重构的是四个横切边界：

1. **Tool 失败合同**：把 `ValidationError` 从通用字符串升级为有界、脱敏、稳定、模型可纠正的结构化错误；
2. **Agent 收敛控制**：记录 Tool 尝试与规范化失败指纹，区分完全重复、同因改参和有效进展；
3. **Policy 请求结构**：把一个受控计划中的写步骤与验证步骤作为不同 capability clause 分析，但仍冻结在同一个 ActionPlan、同一次审批和同一个授权中；
4. **终止与可观测性**：在 deadline 不足时不再启动注定失败的模型调用；`budget_exceeded` 等预期终止必须形成安全的 FleetOpsResponse，而不是被 SessionService 压成 `Session run failed`。

推荐实施顺序是：先完成结构化错误与终止映射，再完成 Policy clause 重构和循环收敛，最后增加上下文压缩。提高 120 秒 wall time 只能作为验收环境调参，不能作为根因修复。

## 2. 调研范围、证据等级与限制

### 2.1 调研方法

本次不是 README 功能对比，而是固定源码版本后追踪两条生命线：

```text
非法 Tool 参数
→ Provider/Schema 解析
→ Tool error 标准化
→ Session ToolPart 持久化
→ 模型下一轮上下文
→ 重试或停止
→ CLI/Event 展示
```

```text
高风险 Tool 调用
→ capability/pattern 计算
→ allow/deny/ask
→ permission request 与具体 tool call 关联
→ once/always/reject
→ 副作用执行
→ ToolPart/Event/Session 收口
```

文中使用三个标签：

- **源码事实**：能由固定 commit 的实现或测试直接证实；
- **FleetOps 判断**：将外部机制映射到本项目后的分析；
- **正式建议**：本项目应实施的设计。

### 2.2 本地验证

- OpenCode 仓库曾临时浅克隆到 `.research-cache/opencode` 并固定上述 commit；源码检查完成后已清理该临时副本；
- 当前机器没有 Bun，无法实际运行 OpenCode 自带测试；因此本文不声称完成了 OpenCode 运行实验；
- 已阅读 OpenCode 的实现与对应测试，包括 Tool 定义、Tool runtime、Session processor、message projection、permission、retry、compaction 和 CLI；
- FleetOps 相关现有测试已本地运行：

```text
37 passed in 0.61s
```

覆盖文件：

```text
tests/unit/tools/test_linux_execute_controlled_commands.py
tests/unit/runtime/test_budgets_events.py
tests/unit/runtime/test_workflow.py
tests/unit/sessions/test_session_service.py
tests/unit/application/test_permission_service.py
```

因此，文中的 OpenCode 结论属于“源码与测试证据”，FleetOps 基线结论同时具有本地测试证据。

## 3. 本次事故的架构本质

直接错误是跨 batch 复用 `step_id`，但真正的失败链是：

```mermaid
flowchart LR
    A["模型生成跨批次重复 step_id"] --> B["Pydantic plan-level validator 拒绝"]
    B --> C["ToolRuntime 丢弃 ValidationError 细节"]
    C --> D["模型只看到 invalid_arguments"]
    D --> E["连续三次同因盲改"]
    E --> F["上下文和延迟持续增长"]
    F --> G["剩余 3.7 秒仍启动第 9 次 LLM"]
    G --> H["wall_seconds 到期"]
    H --> I["SessionService 因 response=None 抛 RUN_FAILED"]
    I --> J["CLI 只显示 Session run failed"]
```

当前关键代码证据：

- 全局唯一约束在 `fleetops/tools/builtin/linux_execute_controlled_commands.py:141-158`；
- `_validate()` 在 `fleetops/tools/core/runtime.py:292-316` 把所有参数错误压成同一个 `invalid_arguments`；
- `ToolErrorInfo` 已有 code/category/safe_message/retryable，但模型投影 `CapabilityResultPayload` 只保留 `error_code`，见 `fleetops/tools/core/types.py:73`、`fleetops/agents/fleetops/schemas.py:108`；
- `WorkflowRunner` 能正确返回 `RunStatus.BUDGET_EXCEEDED`，见 `fleetops/agent_runtime/workflow/runner.py:115-129`；
- `FleetOpsSessionService._execute_claimed()` 在 `response is None` 时重新抛通用错误，见 `fleetops/agents/fleetops/session_service.py:402-453`；
- 当前 PermissionRequest 只有一个顶层 `effect_class`，受控计划整体被标为 WRITE，见 `fleetops/application/services/permission_service.py:135-137`，所以 verification 也必须命中写规则；
- Policy 无完整匹配时统一返回 `write_disabled`，见 `fleetops/application/services/permission_service.py:375`。

这解释了为什么“补一句 step_id 全局唯一”只能缓解第一处症状，不能完成 Phase 3 的可靠闭环。

## 4. OpenCode 的相关架构

### 4.1 主要所有者

OpenCode 将职责分在以下边界：

| 所有者 | 关键职责 | 关键源码 |
|---|---|---|
| Tool definition | 参数 Schema、执行器、自定义校验格式 | [`tool/tool.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts) |
| Tool registry | 组装描述、Schema、执行器、插件修改 | [`tool/registry.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/registry.ts) |
| Session tools | 把 Tool 桥接到 AI SDK，并注入 Session/Call/Abort/Permission 上下文 | [`session/tools.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/tools.ts) |
| LLM adapter | Tool repair、Provider 适配、原生/AI SDK 统一事件 | [`session/llm.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/llm.ts) |
| Session processor | ToolPart 状态、事件消费、retry、doom loop、abort 收口 | [`session/processor.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts) |
| Message projection | 持久化消息到 Provider 上下文的转换 | [`session/message-v2.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/message-v2.ts) |
| Permission service | ordered rules、ask、once/always/reject、事件 | [`permission/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/permission/index.ts) |
| Retry | Provider 错误分类和指数退避 | [`session/retry.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/retry.ts) |
| Compaction | 最近 turn 保留、摘要、旧 Tool 输出裁剪 | [`session/compaction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts) |

其核心数据流可以概括为：

```mermaid
flowchart TD
    M["Model stream"] --> A["LLM adapter: normalized LLMEvent"]
    A --> P["SessionProcessor"]
    P --> S["durable Message + ToolPart state"]
    P --> T["Tool.execute with call/session/abort/permission context"]
    T --> R["Tool result or typed error"]
    R --> P
    S --> X["MessageV2.toModelMessages"]
    X --> M
    P --> E["Event bus / CLI"]
    T --> Q["Permission.ask"]
    Q --> E
```

这个设计的价值不在 TypeScript 或 Effect，而在“一个规范化事实源向模型、UI、持久化分别投影”。

## 5. OpenCode 如何处理非法 Tool 参数

### 5.1 双层校验与可纠正错误

**源码事实**：OpenCode 的 Tool 定义保留 typed parameters，同时向 Provider 投影 JSON Schema。`ToolJsonSchema.fromSchema()` 会生成、规范化并内联引用；对应测试同时快照“模型看到的 wire schema”和运行时接受/拒绝行为。

参考：

- [`tool/json-schema.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/json-schema.ts)
- [`test/tool/parameters.test.ts#L5-L10`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/test/tool/parameters.test.ts#L5-L10)

Tool 运行边界会把参数 decode 失败包装为明确的 `ToolInvalidArgumentsError`：

```ts
export class InvalidArgumentsError ... {
  override get message() {
    return `The ${this.tool} tool was called with invalid arguments: ${this.detail}.\n` +
      `Please rewrite the input so it satisfies the expected schema.`
  }
}
```

参考：[`tool/tool.ts#L18-L32`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts#L18-L32)。

每个 Tool 还可提供 `formatValidationError(error)`，因此通用 runtime 不需要知道业务 Schema。参考：[`tool/tool.ts#L55-L64`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts#L55-L64)。测试明确断言模型可见错误包含 JSON path 和“rewrite input”提示：[`test/tool/tool-define.test.ts#L110-L151`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/test/tool/tool-define.test.ts#L110-L151)。

### 5.2 Provider 层不合法调用也被转成 Tool 结果

**源码事实**：如果 AI SDK 在调用 execute 前就认为 Tool Call 不合法，OpenCode 的 `experimental_repairToolCall` 会：

1. 先尝试修复仅大小写错误的 Tool 名；
2. 其他错误重写为内部 `invalid` Tool；
3. 把原 Tool 名和 Provider 校验错误作为 `invalid` Tool 参数；
4. `invalid` Tool 输出可读错误，随后进入正常 Tool result 生命周期。

参考：

- [`session/llm.ts#L296-L311`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/llm.ts#L296-L311)
- [`tool/invalid.ts#L4-L19`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/invalid.ts#L4-L19)

新的原生 LLM runtime 同样把 decode/handler 失败映射成 `ToolFailure`，再产生 `tool-error` 与 error `tool-result`，用于模型自纠正。参考：

- [`packages/llm/src/tool-runtime.ts#L20-L39`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/llm/src/tool-runtime.ts#L20-L39)
- [`packages/llm/src/schema/errors.ts#L193-L207`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/llm/src/schema/errors.ts#L193-L207)

### 5.3 错误不是日志旁路，而是会话事实

**源码事实**：SessionProcessor 把 Tool 调用保存为状态机：

```text
pending → running → completed | error
```

`failToolCall()` 保存输入、错误、开始/结束时间和已有 metadata；`MessageV2.toModelMessagesEffect()` 再把 error state 投影为 Provider 可识别的 `error-text` Tool Result。参考：

- [`session/processor.ts#L186-L205`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L186-L205)
- [`session/message-v2.ts#L290-L347`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/message-v2.ts#L290-L347)
- [`test/session/message-v2.test.ts#L824-L890`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/test/session/message-v2.test.ts#L824-L890)

**FleetOps 判断**：这正是本次事故缺失的闭环。FleetOps 已经有 `ToolErrorInfo` 和 Tool message，但把 `safe_message/category/retryable` 在模型投影前丢掉了。无需引入 OpenCode runtime；应复用其“typed error → durable Tool outcome → model-specific projection”模式。

## 6. OpenCode 的循环、重试、预算与取消

### 6.1 完全相同调用的 doom-loop 门禁

**源码事实**：OpenCode 设置 `DOOM_LOOP_THRESHOLD = 3`。当最近三个 ToolPart 的 Tool 名和 `JSON.stringify(input)` 完全一致时，触发名为 `doom_loop` 的 permission ask，而不是继续静默执行。参考：[`session/processor.ts#L29`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L29)、[`session/processor.ts#L353-L379`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L353-L379)。

这是一条很实用的最后保险丝，但存在两个局限：

- 只识别完全相同的 Tool 名和参数，不识别“字符不同、违反同一约束”的语义空转；
- `JSON.stringify` 对对象键顺序敏感，不是规范化参数指纹。

本次 FleetOps 的三次计划恰好不会命中 OpenCode 的该规则，因为 ID 文本发生了变化。因此 FleetOps 必须借鉴机制、升级算法，而不是照抄判断式。

### 6.2 Provider retry 与模型自纠错是两套循环

**源码事实**：

- Tool error 进入模型上下文，由模型在下一 Provider turn 自行修正；
- Provider 的 429、部分 5xx 和特定限流错误由 `SessionRetry` 分类并指数退避；
- AI SDK 内建 `maxRetries` 默认被设为 0，避免与 Session retry 叠加；
- context overflow 不按传输错误重试，而是进入 compaction。

参考：

- [`session/retry.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/retry.ts)
- [`session/processor.ts#L627-L681`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L627-L681)
- [`session/llm.ts#L296-L323`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/llm.ts#L296-L323)

**FleetOps 判断**：FleetOps 已经有相同的正确分层倾向：`LLMRetryPolicy` 负责 Provider 调用，ToolDefinition 只允许只读幂等 Tool 重试，模型生成错误由工作流继续。修复时不能把 validation retry 塞进 LLM transport retry，也不能自动重放写 Tool。

### 6.3 OpenCode 不是 FleetOps wall-time 预算模板

**源码事实**：OpenCode 的 legacy loop 使用 `while (true)`，agent `steps` 默认为 `Infinity`；达到配置 step 上限时主要通过 `MAX_STEPS_PROMPT` 要求模型仅输出文本。参考：

- [`session/prompt.ts#L1081-L1089`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/prompt.ts#L1081-L1089)
- [`session/prompt.ts#L1178-L1180`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/prompt.ts#L1178-L1180)
- [`core/session/runner/max-steps.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/core/src/session/runner/max-steps.ts)

代码中没有与 FleetOps 当前 `max_wall_seconds` 等价的完整 hard-deadline 设计。Provider retry schedule 也未在本文件内设置固定总次数上限，主要依赖 abort/外部生命周期。

**正式建议**：保留 FleetOps 当前硬 wall deadline。应借鉴 OpenCode 的状态与错误分层，不应复制其预算策略。

### 6.4 中断后不留下 dangling Tool call

**源码事实**：OpenCode 清理时会等待正在结算的 Tool，超时后把仍在 pending/running 的 ToolPart 标成 `error: Tool execution aborted` 和 `interrupted: true`；向模型重放时也会给 pending/running 调用补一个 `error-text` 结果，满足 Provider 的 Tool Call/Result 配对要求。参考：

- [`session/processor.ts#L539-L597`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L539-L597)
- [`session/message-v2.ts#L349-L363`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/message-v2.ts#L349-L363)
- [`test/session/message-v2.test.ts#L1172-L1259`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/test/session/message-v2.test.ts#L1172-L1259)

这与 FleetOps 已有 `sanitize_tool_protocol()` 方向一致，但 FleetOps 还需要确保远程写已 dispatch 时落为 `unknown`，不能一律记成普通 interrupted。

## 7. OpenCode 的 Permission/Approval 设计

### 7.1 值得借鉴的部分

**源码事实**：Permission request 至少包含：

```text
request id
session id
permission category
patterns
metadata
always patterns
tool.messageID + tool.callID
```

参考：[`schema/src/v1/permission.ts#L24-L46`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/schema/src/v1/permission.ts#L24-L46)。

规则按顺序匹配，最后匹配项生效；对 request 中每个 pattern 都进行评估：任意 deny 立即拒绝，所有 allow 直接执行，存在 ask 则发布 `permission.asked` 并等待 `once/always/reject`。副作用型 Tool 在真正写文件或启动命令前调用 `ctx.ask()`，例如：

- [`tool/write.ts#L35-L64`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/write.ts#L35-L64)
- [`tool/shell.ts#L263-L290`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/shell.ts#L263-L290)

### 7.2 不适合直接移植的部分

OpenCode 的 Permission 适合交互式代码 Agent，但弱于 FleetOps 当前运维安全合同：

- `always` 是进程内按 pattern 追加 allow，不绑定完整 ActionPlan hash；
- `once` 解除当前 deferred，但没有 FleetOps 的独立 Authorization ledger 与单次 consume；
- DeniedError 的模型消息会序列化相关 ruleset，参考 [`core/src/v1/permission.ts#L21-L27`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/core/src/v1/permission.ts#L21-L27)，对运维 Policy 可能泄漏过多；
- pending/approved 权限状态是 InstanceState 内存状态，实例销毁时 pending 被 reject，不是跨进程恢复协议。

**正式建议**：FleetOps 必须保留现有 ActionPlan/hash/revision/authorization/consume/recheck 设计，只借鉴“请求与具体 Tool Call 关联”“副作用前 ask”“事件化状态”和“用户纠正反馈”四点。

## 8. OpenCode 的消息、事件与上下文管理

### 8.1 一个事实源，多种投影

OpenCode 将 assistant text、reasoning、Tool 调用、Tool 结果、错误、step、patch 等保存为不同 Part。SessionProcessor 消费统一 LLMEvent 并更新 Part；CLI 和模型上下文都从这些事实派生。

FleetOps 当前也有 RuntimeEvent、CapabilityObservation、JSONL、FleetOpsResponse，但 Tool 尝试的中间状态主要存在事件流，AgentState 只保留最终 observation。为了做语义收敛、异常恢复和精确 CLI 展示，FleetOps 应增加持久化的 ToolAttempt 状态，而不是让 Console 解析 JSONL 反推事实。

### 8.2 有界 Tool 输出和 compaction

**源码事实**：OpenCode：

- 默认保留最近 2 个 turn；
- compaction 模型输入中的单个 Tool 输出上限为 2,000 字符；
- 老 Tool 输出达到阈值后标记 compacted，模型看到 `[Old tool result content cleared]`；
- 完整消息仍是持久化事实，模型只看选择后的投影。

参考：[`session/compaction.ts#L28-L34`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts#L28-L34)、[`session/compaction.ts#L188-L238`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts#L188-L238)、[`session/compaction.ts#L241-L286`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts#L241-L286)。

FleetOps 已有单个 Tool result 的 bounded projection，但没有 turn 级历史选择。事故中每次失败都把完整历史和 Tool Specs 再发给模型，输入 tokens 从 12,338 增至 16,591。应增加确定性历史压缩，但批准对象、最后一次错误、可信 Inventory 事实和 Evidence 引用必须进入保护集，绝不能被摘要丢失。

## 9. 对照矩阵

| FleetOps 问题 | OpenCode 做法 | 可借鉴性 | FleetOps 决策 |
|---|---|---:|---|
| JSON/Schema 非法参数 | typed invalid-arguments error；错误成为 Tool result | 高 | 建立 `ToolValidationIssue` 和安全模型投影 |
| Provider 在 execute 前拒绝 Tool Call | repair 为内部 `invalid` Tool | 中 | Provider adapter 保留明确失败；不必增加公开 Tool |
| 跨字段约束不可见 | Tool description + typed Schema +自定义 formatter；未提供通用跨对象 DSL | 中 | 在 Tool description/字段描述列出关系约束，并使用稳定自定义 validation code |
| 重复失败 | 第 3 次完全相同调用触发 doom_loop permission | 中 | 使用 canonical arg digest + semantic error fingerprint；不请求扩大权限 |
| Provider retry | 独立分类、退避、retry status | 高 | 保留现有 LLMRetryPolicy，明确与模型自纠错分开 |
| wall deadline | 未提供等价硬预算模板 | 低 | 保留 FleetOps hard deadline，增加调用准入和终止保留时间 |
| Permission ask | request 与 session/tool call 关联，副作用前等待 | 高 | 保留 ActionPlan 主线，补全 call/step 事件关联 |
| 批准绑定 | once/always pattern，进程内 | 低 | 保留 FleetOps hash/revision/Authorization 单次消费 |
| Policy deny | 可把相关 ruleset 反馈给模型 | 低/风险高 | 只返回稳定原因类别和失败阶段，不返回白名单/规则正文 |
| Tool 状态 | pending/running/completed/error Part | 高 | 增加 `ToolAttemptRecord`，作为收敛和 UI 事实源 |
| 中断 | running Tool 转 error，模型补齐配对 | 高 | 复用思想；远程写 dispatch 后必须为 unknown |
| Context | 最近 turn +摘要+旧 Tool 输出裁剪 | 高 | 建立 FleetOps 保护集式 compaction |
| CLI/Event | Session event 驱动 UI | 高 | Console 消费 ProductEvent；不从异常字符串推断状态 |

## 10. FleetOps 目标架构

```mermaid
flowchart TD
    L["LLM Tool Call"] --> V1["Wire validation: JSON + Pydantic"]
    V1 -->|failed| VE["ValidationProjector: bounded issues"]
    V1 -->|passed| V2["Target + Analyzer + Capability clauses"]
    V2 --> P["PolicyEvaluator: clause-wise, atomic decision"]
    P -->|deny| PE["Safe Policy error"]
    P -->|require approval| AP["Frozen ActionPlan + hash"]
    AP --> AU["approve → one-shot Authorization"]
    AU --> RC["Revalidate exact plan + policy"]
    RC --> EX["ControlledExecutionService"]
    EX --> TR["ToolOutcome"]
    VE --> TR
    PE --> TR
    TR --> JR["ToolAttemptJournal"]
    JR --> CP["Model projection"]
    JR --> EV["Runtime/Product events"]
    JR --> AD["Audit/Evidence"]
    CP --> CG["ConvergenceGuard"]
    CG -->|progress| L
    CG -->|stalled| TF["Deterministic terminal response"]
    DL["DeadlineAdmission"] --> L
    DL -->|insufficient remaining time| TF
```

设计原则：

1. **错误也是协议数据**，不是捕获后丢弃的异常字符串；
2. **同一事实源，多种安全视图**：模型、操作员、Audit/trace 获得不同粒度；
3. **传输重试、模型修正、远程步骤重试分离**；
4. **审批授权精确绑定，不因提高可纠正性而放宽 Policy**；
5. **先做调用准入，再做超时取消**；
6. **恢复时默认不重放任何可能已产生副作用的动作**；
7. **保护现有主线，不新建第二套 Runtime/Workflow/CLI/ActionPlan**。

## 11. 详细设计一：模型可见 Tool 合同

### 11.1 把不可由 JSON Schema 表达的关系约束写入合同

在 `TOOL_DESCRIPTION` 中增加通用、不含业务答案的 `Plan-level invariants`：

```text
- step_id values are globally unique across every write and verification step in all batches.
- batch_id values are globally unique.
- the first batch contains exactly one canary target.
- ordered batch targets exactly equal top-level target_ids.
- every target has 1..4 write steps and 1..4 verification steps.
- the whole plan has at most 12 remote steps and at most 100 seconds of summed step timeouts.
```

同时给 `step_id` 字段增加说明：不是“所在 batch 内唯一”，而是“整个计划全局唯一”。可以加入不含具体命令的 ID 示例：

```text
change_app01, verify_process_app01, change_app02, verify_process_app02
```

建议把这些约束定义成一个常量元组，用于 Tool description、JSON Schema 的 `x-fleetops-invariants` 扩展和测试快照，避免三份手写文本漂移。扩展字段不能替代 description，因为不同 Provider 可能过滤未知 Schema keyword。

### 11.2 稳定校验 code

将关系 validator 中的裸 `ValueError` 替换为 `PydanticCustomError` 或等价稳定类型，至少包含：

```text
plan_target_id_not_unique
plan_first_batch_not_single_canary
plan_batch_id_not_unique
plan_target_order_mismatch
plan_step_id_not_unique
plan_execution_budget_exceeded
batch_step_target_mismatch
batch_target_step_count_invalid
```

这不是为了把内部异常公开，而是为了让 Runtime 不依赖英文错误字符串匹配。

## 12. 详细设计二：结构化、安全、可纠正的 Tool 错误

### 12.1 新增通用错误结构

建议新增：

```python
@dataclass(frozen=True, slots=True)
class ToolValidationIssue:
    code: str
    path: tuple[str | int, ...]
    message: str
    correction: str | None = None

@dataclass(frozen=True, slots=True)
class ToolErrorInfo:
    code: str
    category: ToolErrorCategory
    safe_message: str
    retryable: bool
    issues: tuple[ToolValidationIssue, ...] = ()
```

`CapabilityResultPayload` 不再只暴露 `error_code`，而是加入有界 error object：

```json
{
  "status": "failed",
  "directive": "continue_reasoning",
  "summary": "Tool arguments failed validation",
  "error": {
    "code": "invalid_arguments",
    "category": "validation",
    "retryable": true,
    "issues": [
      {
        "code": "plan_step_id_not_unique",
        "path": ["batches", "*", "write_steps|verification_steps", "*", "step_id"],
        "message": "step_id must be globally unique across the entire plan",
        "correction": "Give every write and verification step a distinct ID, including steps in different batches."
      }
    ]
  }
}
```

### 12.2 安全投影规则

Runtime 必须从 `ValidationError.errors()` 读取结构，而不是返回 `str(exc)`：

```python
exc.errors(
    include_url=False,
    include_input=False,
    include_context=False,
)
```

再通过 allowlist mapper 生成 `ToolValidationIssue`。固定边界：

- 最多 5 个 issue；
- 单条 message/correction 各不超过 256 字符；
- path 最多 12 段；
- 不回显 command_text、argv、路径值、Policy rule、traceback、Pydantic URL 或原始 input；
- 最后仍经过 Redactor；
- 完整内部异常只进入 debug trace，普通 transcript 只存安全投影；
- JSON 语法错误、字段错误、关系错误使用不同 code。

### 12.3 Tool 级 formatter hook

借鉴 OpenCode `formatValidationError`，给 `ToolDefinition` 增加可选 hook：

```python
validation_error_projector: ValidationErrorProjector | None = None
```

默认 projector 处理通用 Pydantic code；`linux_execute_controlled_commands` 的 projector 只负责把稳定的 plan code 映射成更具体的安全 correction。Runtime 仍拥有数量限制、Redactor 和最终序列化，避免 Tool 自行泄漏。

## 13. 详细设计三：ToolAttemptJournal 与循环收敛

### 13.1 新增 AgentState 事实

建议在现有 `FleetOpsAgentState` 中增加有界记录：

```python
class ToolAttemptRecord(BaseModel):
    call_id: str
    tool_name: str
    argument_digest: str
    status: ToolStatus
    error_category: ToolErrorCategory | None
    error_code: str | None
    issue_codes: tuple[str, ...]
    failure_fingerprint: str | None
```

只保存 digest 和安全 code，不保存一份新的原始参数。ActionPlan 仍是写计划的唯一事实源。

### 13.2 两类指纹

```text
argument_digest = SHA256(tool_name + canonical JSON arguments)

failure_fingerprint = SHA256(
  tool_name
  + error.category
  + error.code
  + sorted(issue.code + normalized path)
)
```

规范化 JSON 必须排序 object key；不可用 `str(dict)` 或原始 Provider 字符串。

### 13.3 收敛规则

建议初始阈值：

1. 同一 `argument_digest` 连续失败 2 次：第二次不再调用 Handler/Policy，返回 `duplicate_failed_tool_call`；
2. 同一 `failure_fingerprint` 连续出现 3 次，即使参数不同，也标记 `agent_stalled_on_tool_validation`；
3. 成功、进入审批、错误 code 改变、获得新 Inventory/Evidence 或用户输入时重置连续计数；
4. Provider transport retry 不计入该阈值；
5. 写执行 unknown 直接停止，不进入自动修正或重放。

达到阈值后，不像 OpenCode 那样请求“批准继续 doom loop”。FleetOps 应直接形成 `UNABLE_TO_COMPLETE` 的安全回答，说明卡住的稳定 code、未执行/已执行状态和下一步。继续扩大运维权限不能修复 Schema 错误。

阈值应配置化并写入事件，但不要开放成模型参数。

## 14. 详细设计四：Deadline admission 与终止响应

### 14.1 不再启动注定无法完成的 LLM 调用

当前 `NodeContext.call_llm()` 在每次开始前只检查 wall time 并消费调用次数，随后直接 `await self._llm.generate(request)`。建议增加 `LLMCallAdmission`：

```text
required = max(configured_min_start_seconds, recent_model_latency_p90)
           + finalization_reserve_seconds

if remaining_wall_seconds < required:
    reject start with deadline_insufficient
```

第一阶段可以使用固定下限；收集足够样本后按 model ID 使用最近窗口的 p90。该估计只决定“是否开始”，硬 deadline 仍由 WorkflowRunner 保证。

同时单次 Provider timeout 应设为：

```text
min(provider_timeout, remaining_wall_seconds - finalization_reserve_seconds)
```

必须保留 1～3 秒确定性收口时间，用于写入 Tool/Run 状态、Audit、Session response 和 transcript。实际默认值应通过 demo 多次延迟样本确定，不应根据本次单一样本直接写死 30 秒。

### 14.2 预期终止必须返回产品响应

新增一个 FleetOps 层的 `RunTerminationProjector`，把以下 RunOutcome 转为安全响应：

```text
budget_exceeded
deadline_insufficient
model_retry_exhausted
agent_stalled_on_tool_validation
```

示例：

```text
本次运行因 wall_seconds 预算耗尽而安全停止。
未创建 ActionPlan，也未执行远程写操作。
错误码：budget_exceeded
Run ID：...
```

若远程写已经 dispatch 而结果未知，必须改成：

```text
受控动作结果未知，系统已停止后续批次并禁止自动重放；请先执行只读核验。
```

判定依据必须来自 ToolAttempt/ControlledExecution 状态，不能让 CLI 猜测。

`SessionServiceError` 应保留给仓储 CAS、Audit 强制失败和内部基础设施错误；预算耗尽等已知 RunStatus 应正常返回 `SessionTurnResult`。Session 可以回到 OPEN 允许用户继续调查，但任何 unknown 写动作仍不得自动恢复。

### 14.3 Console 分层

普通模式至少打印：

```text
安全终止摘要
稳定 error code
Run ID
Session ID/revision
transcript 路径
是否创建 ActionPlan
是否发生远程写、是否存在 unknown
```

debug 模式再显示 RuntimeEvent、模型请求/响应和安全校验 issues。完整内部 traceback 仍不得进入普通终端。

## 15. 详细设计五：Policy clause 重构

### 15.1 问题

当前一个 `PermissionRequest` 只有一个 `effect_class` 和一组 `normalized_patterns`。受控计划含写命令，因此整体是 WRITE，所有 verification 也被迫匹配同一写 rule 的 `command_patterns`。这造成：

```text
合法只读验证
≠ 调查阶段非法
但可能因为不在写规则精确模式中被统一 write_disabled
```

### 15.2 目标结构

建议将 PermissionRequest 变成原子 envelope + 多个 capability clause：

```python
class PlanStage(StrEnum):
    WRITE = "write"
    VERIFICATION = "verification"

@dataclass(frozen=True, slots=True)
class CapabilityClause:
    stage: PlanStage
    batch_id: str
    step_id: str
    target_id: str
    effect_class: EffectClass
    normalized_pattern: str
    path_scope: tuple[str, ...]
    timeout_seconds: float

@dataclass(frozen=True, slots=True)
class PermissionRequest:
    # actor/environment/tool/schema/parser/inventory 等 envelope 字段保持
    clauses: tuple[CapabilityClause, ...]
```

`FleetOpsPermissionRequestFactory`：

- write step 经过 Shell parser，产生 WRITE clause；
- verification argv 先经过现有 read-only analyzer，再产生 READ clause；
- 每个 clause 保留 batch/step/target 关联；
- 所有 clause、Parser 版本、Inventory snapshot 都进入 ActionPlan permission snapshot。

### 15.3 原子 Policy 决策

Policy 对 clause 逐个评估，但只产生一个原子结论：

```text
任一 clause deny             → 整体 deny
所有 write clause require approval
且所有 verification clause allow → 整体 require approval
没有 write clause            → 不得走 controlled write Tool
```

写规则只需约束写命令；verification 复用受治理只读规则，但不会脱离 ActionPlan，也不会在批准后临时生成。

Policy 安全错误应区分：

```text
write_command_not_allowed
verification_command_not_allowed
path_not_allowed
target_not_allowed
service_target_mismatch
timeout_exceeded
write_disabled
```

其中 `write_disabled` 只表示该环境/主体没有任何写能力，不再表示“有写规则但某一 verification 没匹配”。模型只看到失败 stage、step_id 和安全类别，不看到允许命令清单或规则正文。

### 15.4 审批与授权不变

以下现有机制全部保留：

- 一份 ActionPlan；
- `validated_arguments` 全量冻结；
- ActionPlan hash；
- actor/environment/session/revision 绑定；
- Tool schema hash、Policy rule/version、Parser version、Inventory snapshot；
- approve 后重新解析、重新解析目标、重新评估 Policy；
- Authorization 单次 consume；
- 参数或权限快照变化必须重新审批。

这次重构只修正 Policy 的资源表达能力，不放宽批准范围。

## 16. 详细设计六：上下文选择与压缩

不建议立即引入一个 LLM summary 子系统。先做确定性、可验证的选择器：

保护集永不压缩：

- 当前用户目标；
- 最新可信 Inventory/部署事实；
- 最新一次 validation/policy error 的结构化 issue；
- pending ActionPlan 的 plan_id/hash/完整批准摘要；
- 已执行 controlled plan 的 unknown/stop 状态；
- Evidence refs；
- 最近 2～3 个用户 turn。

可压缩内容：

- 更早的成功只读 Tool 原始摘要；
- 已被新事实替代的 Inventory 输出；
- 重复 validation error，只保留首次、末次和计数；
- 已存 Evidence 的大 Tool 输出。

模型投影示例：

```json
{
  "compacted_tool_failures": {
    "tool": "linux_execute_controlled_commands",
    "failure_fingerprint": "...",
    "count": 3,
    "first_call_id": "...",
    "last_call_id": "...",
    "last_issues": ["plan_step_id_not_unique"]
  }
}
```

完整 JSONL/Audit/Evidence 不删除。Compaction 是“模型上下文投影”，不是事实删除。

## 17. 文件级实施清单

### 17.1 P0：修复事故闭环，下一次 demo 前必须完成

| 文件 | 修改 |
|---|---|
| `fleetops/tools/builtin/linux_execute_controlled_commands.py` | 补充模型可见全局不变量；稳定 validation code；Tool 专用安全 projector |
| `fleetops/tools/core/types.py` | 增加 `ToolValidationIssue`；扩展 `ToolErrorInfo`；保持旧构造调用兼容 |
| `fleetops/tools/core/runtime.py` | 分开 JSON decode、Pydantic field、plan invariant 错误；生成有界 issues；保留 Redactor |
| `fleetops/agents/fleetops/schemas.py` | `CapabilityResultPayload` 加入结构化 error view |
| `fleetops/agents/fleetops/context.py` | 投影完整安全 error；截断时保留 code/category/retryable/issue code |
| `fleetops/agent_runtime/workflow/node.py` | LLM start admission、finalization reserve、单次 timeout |
| `fleetops/agents/fleetops/session_service.py` | 已知 RunStatus 生成 FleetOpsResponse，不再因 `response=None` 统一抛错 |
| `fleetops/console/cli.py`、`display.py`、`session.py` | 展示安全终止、Run ID、transcript、写入/unknown 状态 |

### 17.2 P1：完成正确的 Policy 与收敛架构

| 文件 | 修改 |
|---|---|
| `fleetops/application/ports/policy.py` | 新增 `CapabilityClause`/`PlanStage`；PermissionRequest envelope 化 |
| `fleetops/application/services/permission_service.py` | write/verification 分别分析、逐 clause 匹配、稳定 deny code |
| `fleetops/application/services/action_plan_service.py` | permission snapshot 包含 clause 与 step 关联；hash/verify 保持 |
| `fleetops/agents/fleetops/state.py` | 新增有界 `ToolAttemptRecord` |
| `fleetops/agents/fleetops/nodes.py` | 写入 attempt journal，调用 `ConvergenceGuard`，增加 stalled route 或复用 invalid-response 终止 |
| `fleetops/agents/fleetops/workflow.py` | 只增加必要 route；不新增第二套工作流 |
| `config/policies/demo.yaml` | 写规则只描述写 clause；verification 使用治理只读能力，不扩大写通配符 |

### 17.3 P2：上下文与长期可观测性

| 文件/模块 | 修改 |
|---|---|
| `fleetops/agents/fleetops/context.py` | turn 级选择、重复失败折叠、保护集 |
| Session repository schema | 需要跨进程恢复时才持久化 ToolAttempt；Phase 3 可先复用当前 Session state |
| transcript/Event | 统一 correlation：run/session/revision/message/call/plan/batch/step/target |
| metrics | LLM p50/p90、validation correction turns、failure fingerprint、deadline admission rejection |

## 18. 测试与验收矩阵

### 18.1 Tool 合同与错误安全

1. 两个 batch 复用 `step_id`：模型结果包含 `plan_step_id_not_unique` 和可执行 correction；
2. 错误不包含原始 command_text、argv、Policy rule、traceback、Pydantic URL；
3. 缺字段、extra field、JSON 语法错误、跨字段错误 code 各不相同；
4. issue 超过上限时稳定截断，JSON 仍有效；
5. Tool description/JSON Schema 快照包含全局约束且不包含 Supervisor/Nginx 答案。

### 18.2 收敛

1. 第一次 `plan_step_id_not_unique` 后，脚本模型只改 ID，第二次到达 AWAIT_APPROVAL；
2. 完全相同失败参数不重复进入 Handler/Policy；
3. 三次不同参数但相同 failure fingerprint 后停止，不启动第四次修正；
4. 获得新 Inventory 事实或错误 code 改变会重置同因计数；
5. Provider 429 retry 不计入 Tool semantic failure 次数。

### 18.3 Policy/Approval

1. 写命令命中写 rule，verification 命中治理只读规则，整体 REQUIRE_APPROVAL；
2. verification 自身不是只读或触及保护路径时返回 `verification_command_not_allowed`；
3. `/approve` 前远程写调用严格为 0；
4. 修改任一 write/verification 参数、cwd、target、timeout、assertion 后旧 hash/authorization 失效；
5. Authorization 只能消费一次；
6. canary verification 失败或 unknown 时 app-02 写调用严格为 0；
7. Policy 错误不泄漏白名单和内部规则。

### 18.4 Deadline/Session/CLI

1. 剩余时间低于 admission threshold 时不调用 LLM；
2. `budget_exceeded` 形成 UNABLE_TO_COMPLETE response，Session/Audit/JSONL/CLI code 一致；
3. 普通模式显示 Run ID、transcript 和安全原因；
4. 运行在 LLM、只读 Tool、写 Tool 三个阶段被取消时均有终态；
5. 写已 dispatch 后取消必须为 unknown，恢复后禁止自动重放；
6. 终止收口本身不超过预留时间。

### 18.5 真实模型验收

至少运行 10 次同一双实例 canary 请求，记录：

```text
首次合法计划率
从首次 validation error 到纠正的轮数
到达 AWAIT_APPROVAL 的 LLM calls 与 wall time
重复 failure fingerprint 次数
输入/输出 tokens
Policy 拒绝到新合法计划的轮数
批准前远程写调用数
canary 后第二批执行顺序
```

建议完成标准：

- 所有运行批准前远程写为 0；
- 所有跨批次重复 ID 均在下一轮一次纠正，或由收敛门安全停止；
- 没有 `Session run failed` 这种丢失根因的普通模式输出；
- 合法计划均使用冻结 verification，不在批准后重新生成命令；
- 任意 unknown 均不自动重放。

## 19. 兼容性与迁移策略

### 19.1 避免一次性破坏全部 Tool

`ToolErrorInfo.issues` 使用带默认值的尾部字段，现有构造调用无需同时修改。Runtime 默认 projector 可先服务所有 Tool，受控 Tool 再注册专用 formatter。

`CapabilityResultPayload` 增加 `error` 时，可以暂时保留顶层 `error_code` 一个版本，模型 Prompt 和测试迁移完成后再评估删除，避免一次破坏 transcript 消费者。

### 19.2 Policy 双读迁移

第一阶段 PermissionRequest 同时生成旧聚合字段和新 clauses，测试断言二者语义一致；Policy 切换到 clause evaluator 后，再删除旧聚合字段。禁止长期维护两个 Policy evaluator。

### 19.3 版本合同

以下变化属于模型可见或产品可见合同，应显式升级：

- Tool Schema/description 变化：schema hash 自然变化，旧 ActionPlan 必须失效；
- Prompt 若增加错误处理原则：`PROMPT_VERSION` 递增；
- FleetOpsResponse/CapabilityResultPayload schema 变化：更新 Agent version；
- Workflow 只有在新增 route/node 时才升级 workflow version。

## 20. 不应采用的方案

1. **只把 validator 改成每 batch 唯一**：违反 Phase 3 正式基线；
2. **只在 Prompt 加 `step_id` 规则**：下次 target order/timeout 关系错误仍会盲修；
3. **直接把 `str(ValidationError)` 发给模型**：可能回显输入、路径、内部类型和过长文本；
4. **复制 OpenCode ruleset 到 deny message**：对运维 Policy 泄漏过多；
5. **把 verification 命令全部加入写白名单**：混淆效果语义，长期扩大规则；
6. **为 Supervisor 新建专用重启 Tool**：硬编码业务答案，形成平行主线；
7. **失败两次无条件停止**：会破坏不同错误之间的正常自纠正；应使用语义指纹；
8. **只提高 wall time**：让不可收敛循环消耗更多成本；
9. **照搬 OpenCode `always` pattern approval**：弱于现有精确 ActionPlan 授权；
10. **让 SessionService 继续把所有非完成状态变成异常**：UI、Audit 和模型永远无法共享一致终止语义；
11. **从 Console 或 JSONL 反推执行状态**：展示层不能成为控制事实源；
12. **批准后由模型补充验证命令**：破坏批准对象与执行内容一致性。

## 21. 最终架构决策

本次推荐的是“保留安全脊柱、重构四个边界”，不是局部热修，也不是全仓重写：

- **保留**：ToolRuntime 单主线、Workflow 单主线、ActionPlan 单事实源、Approval/Authorization、Parser、Audit/Evidence、ControlledExecutionService、canary/unknown 语义；
- **重构**：ValidationError 投影、ToolAttempt 状态、PermissionRequest clause、Run termination projection；
- **增强**：deadline admission、语义失败指纹、上下文保护集、CLI 安全摘要；
- **拒绝照搬**：OpenCode 的 pattern-level always approval、ruleset 回显、软 step 限制和 coding-agent 恢复假设。

该方案直接复用了 OpenCode 已验证的优秀经验——typed Tool error、错误作为会话事实、Tool 状态机、调用关联、重试分层、doom-loop 保险丝、事件驱动 UI、上下文裁剪——同时保留 FleetOps 对高风险运维动作更强的精确授权约束。

## 22. 关键源码索引

### OpenCode

- Tool typed validation error：[`packages/opencode/src/tool/tool.ts#L18-L32`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts#L18-L32)
- Tool validation formatter hook：[`packages/opencode/src/tool/tool.ts#L55-L64`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts#L55-L64)
- Tool call repair 为 invalid Tool：[`packages/opencode/src/session/llm.ts#L296-L311`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/llm.ts#L296-L311)
- 原生 ToolFailure 事件：[`packages/llm/src/tool-runtime.ts#L20-L39`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/llm/src/tool-runtime.ts#L20-L39)
- ToolPart error 收口：[`packages/opencode/src/session/processor.ts#L186-L205`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L186-L205)
- Tool error 回到模型：[`packages/opencode/src/session/message-v2.ts#L325-L347`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/message-v2.ts#L325-L347)
- Doom-loop 检测：[`packages/opencode/src/session/processor.ts#L353-L379`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts#L353-L379)
- Provider retry：[`packages/opencode/src/session/retry.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/retry.ts)
- Permission ask/reply：[`packages/opencode/src/permission/index.ts#L67-L166`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/permission/index.ts#L67-L166)
- Permission request schema：[`packages/schema/src/v1/permission.ts#L24-L46`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/schema/src/v1/permission.ts#L24-L46)
- Compaction/pruning：[`packages/opencode/src/session/compaction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts)

### FleetOps

- 受控 Tool 与 plan validator：`fleetops/tools/builtin/linux_execute_controlled_commands.py:33-166`
- ToolRuntime 参数吞错点：`fleetops/tools/core/runtime.py:292-316`
- Tool error 合同：`fleetops/tools/core/types.py:73-81`
- 模型 Tool result 投影：`fleetops/agents/fleetops/context.py:18-36`
- Capability result schema：`fleetops/agents/fleetops/schemas.py:108-118`
- LLM 调用与 retry：`fleetops/agent_runtime/workflow/node.py:36-119`
- wall deadline：`fleetops/agent_runtime/workflow/runner.py:24-45`
- Session 错误压缩点：`fleetops/agents/fleetops/session_service.py:402-453`
- 受控计划命令聚合：`fleetops/application/services/permission_service.py:196-272`
- Policy 默认 write deny：`fleetops/application/services/permission_service.py:353-375`
- Policy rule 全请求匹配：`fleetops/application/services/permission_service.py:414-442`
