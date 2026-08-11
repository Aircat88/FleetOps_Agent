# Phase 5.5.1 CLI 实时使用体验闭环行动指南

> 文档状态：已完成 / 作为 Phase 5.5 历史基线维护
>
> 编制日期：2026-08-08 / Asia/Shanghai
>
> 阶段归属：Phase 5.5 真实使用体验闭环
>
> 上位基线：[FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)、[DESIGN.md](../../顶层设计/DESIGN.md)
>
> 前置阶段：[Phase 5 产品与架构合同](../Phase%205%20产品方向与核心架构收敛/PHASE5_PRODUCT_DECISIONS_AND_ARCHITECTURE_CONVERGENCE_20260807.md)、[Phase 5 逐文件实施计划](../Phase%205%20产品方向与核心架构收敛/Phase%205%20逐文件实施与迁移计划.md)
>
> OpenCode 参考基线：本地 `design_guidelines/参考代码/opencode`，固定提交 `bc2d3df05f882dcc3291208e69881e625fd55c31`，MIT License

## 1. 阶段定义

Phase 5 已证明 Agent 内核、Session、Tool、权限、持久化和上下文能够正确组合。Phase 5.5 不继续扩张能力面，而是回答一个更直接的问题：

> **一个人在普通终端中，能否打开 FleetOps，立即提出问题或任务，持续看到 Agent 正在做什么，随时停止或排队补充输入，并明确得到完成、等待决定、取消或失败的结果？**

Phase 5.5 定义为“真实使用体验闭环”。其中 Phase 5.5.1 是最小优先切片：

> **把当前阻塞式 CLI 改造成可实时观察、可控制、可连续使用的单用户 Agent Console，并用真实 Provider 跑通一个完整 Demo。**

本阶段不评价 Agent 答案是否足够聪明，也不以提示词效果作为完成条件。模型只要能在合法能力范围内完成一次从输入到终态的完整流程即可；推理质量、工具选择质量和提示词优化在后续迭代处理。

## 2. 第一性原理与最小实现集合

### 2.1 一个可用 Agent CLI 的最小闭环

用户实际感知的不是内部节点数量，而是下列闭环：

```text
可启动
  -> 可输入
  -> 立即确认已接收
  -> 持续显示模型输出 / Tool / 等待状态
  -> 用户可取消，或把下一条输入排队
  -> 明确进入完成 / 等待决定 / 取消 / 失败
  -> 保持 Session，可继续下一轮
```

只要其中一环缺失，产品就会出现“卡住了还是在思考”“输错了只能等”“配置失败但不知道改哪里”“任务结束后无法自然继续”等真实使用问题。

### 2.2 Phase 5.5.1 只实现四项

1. **端到端 LLM 流式输出。** Provider chunk 经过单一 LLM event 合同进入 Runtime，再由 Console 增量展示；最终 Response、usage 和 ToolCall 仍形成唯一完整事实。
2. **运行中控制。** Console 在 Run 进行时继续接收输入；支持可靠取消和本地 FIFO 下一轮队列，不实现改变当前 Run 语义的 mid-run steer。
3. **启动前自检与直接进入对话。** 增加 `doctor` 和启动 preflight；默认命令直接进入 Console，缺失配置时给出精确修复项，不再先经过无价值的启动菜单。
4. **完整 Demo 与发布烟测。** Fake 场景确定性覆盖流式/取消/队列，真实 OpenAI-compatible Provider 跑通直接问答和临时工作区任务。

这四项分别解决可见性、控制权、可启动性和可证明性。它们是本阶段最小集合，缺一项都不能自信地把 CLI 交给个人持续使用。

### 2.3 为什么不在 5.5.1 实现 SSH host key

SSH host key/指纹验证非常重要，但它主要改变安全保证，不改变 Agent 主流程能力：

| 当前行为 | 加入验证后的行为 | 用户体验差异 |
|---|---|---|
| `known_hosts=None`，连接最顺滑，但无法发现中间人 | 首次连接确认指纹，后续指纹变化拒绝连接 | 远程首次使用多一步信任确认；服务器重装或密钥变化时会明确阻断 |
| 远程命令/SFTP 功能可运行 | 远程命令/SFTP 功能仍相同 | 不提升任务完成质量，只提升“连接的是正确机器”的可信度 |

因此本阶段保留准确风险提示，不把身份验证混入 CLI 实时交互主干。它进入 Phase 5.5.2 安全与发布硬化，且在正式远程生产使用前必须完成。LLM Provider 凭据和 SSH 凭据的存储加密也同批处理。

## 3. 明确非目标

Phase 5.5.1 不实现：

- 多用户、多 Agent、子 Agent 或并发 Session UI；
- LSP、Git snapshot/revert、RAG、长期记忆、MCP、Skills/Commands；
- GUI、本地 HTTP API、浏览器自动化或附件；
- 通用 PTY 或 Shell 全屏终端模拟；
- mid-run steer，即把新用户消息强行插入已经冻结的模型/Tool 循环；
- 通用 Provider 市场、动态模型目录或新的凭据系统；
- SSH host key 管理和 OS keychain 迁移；
- 提示词质量优化、自动评测分数提升或任务成功率承诺。

若开发中发现这些能力有帮助，也不得提前建立空接口或顺手实现。

## 4. 目标用户体验

### 4.1 启动

正式入口保持：

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo
```

行为改为：

1. 执行快速 preflight；
2. 显示环境、模型、工作区、模式和远程身份风险摘要；
3. 直接进入输入框；
4. 缺少必要配置时停止在启动前，打印 `doctor` 同款的安全错误，不创建半初始化 Session。

调试模式改为显式参数 `--debug`，不再通过启动菜单切换。保留 `python -m fleetops.console.cli` 作为源码调试入口。

### 4.2 一次普通问答

```text
You> 解释这个项目的 Session 是怎么恢复的
FleetOps> thinking...
FleetOps> Session 的恢复事实保存在 SQLite ...   # 文本持续出现
FleetOps> completed | 2.4s | in 1,240 / out 380
You>
```

要求：Provider 产生首个 text delta 后，FleetOps 不得等到完整响应才显示；Console 自身不得人为批量缓存超过 100ms。

### 4.3 一次 Tool 任务

```text
You> 查看当前测试入口并运行最小测试
FleetOps> thinking...
FleetOps> tool: fleetops_search_workspace [running]
FleetOps> tool: fleetops_search_workspace [completed]
FleetOps> tool: fleetops_local_execute_command [running]
FleetOps> tool: fleetops_local_execute_command [completed]
FleetOps> 测试入口是 ...
FleetOps> completed | changed 0 files | verified 1 command
```

Tool 参数 delta 不直接作为已批准/已执行事实。只有完整 ToolCall 参数通过 JSON/Schema 校验后，才进入现有 pending → running → terminal 生命周期。

### 4.4 取消与排队

- Run 活跃时，连续两次 `Esc`（5 秒内）取消当前 Run；第一次只显示“再次按 Esc 取消”。
- `/cancel` 是可测试、可复制的文本后备命令。
- Run 活跃时提交普通输入，输入成为下一轮本地队列项，Console 显示 `queued: N`。
- `/queue` 查看队列，`/drop <n>` 删除尚未开始的项。
- 用户取消当前 Run 后，队首输入自动开始。
- 若当前 Run 结束为等待 TaskPlan/ActionPlan/用户补充，队列暂停，不得绕过等待状态自动提交；用户完成决定后再继续 drain。
- Console 退出时未开始的本地队列丢弃并明确提示。队列项在真正开始前不写入 SQLite Message，防止“用户删除了队列项但历史仍存在”。

本阶段不做 mid-run steer。新输入要么等待下一轮，要么由用户先取消当前 Run。这与 OpenCode direct interactive mode 的串行 prompt queue 一致，也保留 FleetOps 同 Session 单 active Run、冻结审批对象和 ToolCall 唯一事实。

## 5. OpenCode 直接复用策略

### 5.1 复用原则

OpenCode 是 TypeScript/Effect/OpenTUI 工程，FleetOps 是 Python/asyncio/Console 工程，不能直接导入其模块。但以下内容必须做“行为移植”，不得重新发明另一套语义：

- 事件种类、start/delta/end 配对和 Tool 参数累积规则；
- 流式 processor 对文本、reasoning、ToolCall、usage、finish 和 cleanup 的状态迁移；
- 串行 prompt queue、local queued item、删除队列项和关闭时 abort 的状态机；
- 双击中断确认和 Session abort 的传播路径；
- Session status 驱动 UI，而不是 UI 猜测是否 busy；
- Provider/model/startup 检查的 fail-fast 和非秘密摘要方式；
- Demo 使用合成流式事件验证 UI，再使用真实 Provider 做 smoke 的分层方式。

允许直接翻译 MIT 源码中的 switch/state-machine/test cases。若移植了可识别的实质代码，必须新增 `THIRD_PARTY_NOTICES.md`，保留 OpenCode MIT copyright 和来源文件；不能只在提交信息中注明。

终端输入、异步补全和安全重绘使用成熟 Python 库 `prompt_toolkit`，不得手写 Windows raw console、ANSI 光标状态机或后台 stdin 线程协议。

### 5.2 参考映射总表

| FleetOps 修改点 | OpenCode 固定提交中的直接参考 | 复用内容 | 不复制内容 |
|---|---|---|---|
| Provider stream adapter | `packages/opencode/src/session/llm.ts` 的 `streamText/fullStream`；`session/llm/ai-sdk.ts` 的 `adapterState()`、`toLLMEvents()` | start/delta/end、稳定 block ID、Tool name map、finish/usage 映射 | Effect runtime、AI SDK provider 封装、Copilot 专有计费 |
| Stream processor | `packages/opencode/src/session/processor.ts` 的 `handleEvent()` 与 `cleanup()` | text/reasoning/tool 输入累积、终态 flush、abort cleanup | Snapshot、LSP、plugin、provider-executed tool |
| Console stream reducer | `packages/opencode/src/cli/cmd/run/session-data.ts` 的 `message.part.delta/updated` 分支；`stream.ts` 的 commit/patch 分离 | 内容增量与状态投影分离、Tool 状态展示、reasoning 默认隐藏 | OpenTUI 组件、subagent、复杂 markdown scrollback |
| Prompt queue | `packages/opencode/src/cli/cmd/run/runtime.queue.ts` 的 `runPromptQueue()` | 单 active、FIFO、queued item、remove、close/abort、turn duration | `/new`、shell mode、subagent queue |
| 中断 | `packages/opencode/src/cli/cmd/run/footer.ts` 的双击 interrupt；`runtime.ts` 的 `sdk.session.abort()`；`session/prompt.ts` 的 `cancel()` | 5 秒双击确认、Session-owned cancel、幂等 abort | HTTP SDK 跳转和后台 Session API |
| Session status | `packages/opencode/src/session/status.ts`；`cli/cmd/run/stream.transport.ts` 的 status/idle 判定 | 从 Session/Run 明确事实投影 idle/running/retry/waiting，事件优先 | 远程 SSE polling fallback、第二份持久状态 |
| 启动检查 | `packages/opencode/src/cli/bootstrap.ts`、`project/bootstrap.ts` | 先建立上下文、失败即清理、慢服务不掩盖核心配置错误 | Plugin/LSP/Snapshot 并行初始化 |
| Provider/model 自检 | `packages/opencode/src/cli/cmd/providers.ts` 的 list/login 安全输出；`cli/cmd/models.ts` | 不打印 key、Provider/模型存在性、精确错误 | Provider 市场、OAuth/plugin auth、models.dev |
| Demo | `packages/opencode/src/cli/cmd/run/demo.ts` | 合成流式事件、Tool 状态和取消场景，不依赖真实模型 | subagent、permission gallery、完整 OpenTUI showcase |

## 6. 目标架构

```mermaid
flowchart LR
    SDK["OpenAI-compatible stream"] --> ADAPTER["LLM stream adapter"]
    ADAPTER --> LE["LLMEvent stream"]
    LE --> NC["NodeContext governed stream processor"]
    NC --> RE["RuntimeEvent delta/status"]
    NC --> FINAL["Final LLMResponse"]
    FINAL --> STORE["SQLite Message/ToolCall/Run"]
    RE --> UI["Console reducer + prompt_toolkit"]
    INPUT["Async prompt input"] --> QUEUE["Local serial prompt queue"]
    QUEUE --> SESSION["Persistent Session service"]
    SESSION --> NC
    INPUT --> CANCEL["Session cancel command"]
    CANCEL --> TOKEN["Active Run CancellationToken"]
    TOKEN --> NC
```

核心不变量：

1. `LLMClient.stream()` 是唯一 Provider 执行路径；非流式调用通过 collector 消费同一事件流，不维护第二个 `generate()` 实现。
2. RuntimeEvent 是 UI 投影通道，不是 Session 恢复事实源。
3. 文本 delta 可以实时展示；完整 assistant Message、ToolCall、usage 和 finish reason 只在 processor 验证后形成权威事实。
4. Tool 参数只在 `tool-input-end/tool-call` 后解析和校验，碎片不得提前审批或执行。
5. 同一 Session 仍只有一个 active Run；Console queue 是未提交意图，不是第二个 Session 事实源。
6. 取消由 Session service 定位 active Run，再触发已有 `CancellationToken`；Console 不直接持有 Runtime 内部对象。
7. 用户取消写操作后沿用 Phase 5 语义：未 dispatch 可安全取消；已 dispatch 且效果未知必须记录 `unknown`，不得显示“已安全撤销”。
8. 默认不展示或持久化原始 reasoning delta；UI 只显示 `thinking` 状态。调试模式也不得把隐藏推理当作产品承诺。

## 7. 数据合同

### 7.1 `LLMStreamEvent`

在 `fleetops/llm/events.py` 新增冻结类型，最小事件集合：

| 类型 | 必需字段 | 约束 |
|---|---|---|
| `response_start` | `response_id`, `model`, `started_at` | 每次 attempt 一个 |
| `text_start` | `block_id` | 同一响应内唯一 |
| `text_delta` | `block_id`, `text` | `text` 非空；孤儿 delta 拒绝或安全忽略并记录协议错误 |
| `text_end` | `block_id` | 关闭对应 block |
| `reasoning_start/delta/end` | `block_id`, `text?` | 参与组装但默认不向用户显示原文 |
| `tool_input_start` | `call_id`, `name` | 建立参数缓冲，不建立可执行 ToolCall |
| `tool_input_delta` | `call_id`, `text` | 只追加原始 JSON 片段 |
| `tool_input_end` | `call_id` | 关闭输入缓冲 |
| `tool_call` | `call_id`, `name`, `arguments_json` | 参数完整；后续走现有 Schema 校验 |
| `usage` | token fields | 缺失允许为 0/unknown，不猜测 |
| `response_finish` | `finish_reason`, usage, latency | 每次成功流唯一终态 |

Provider error 和 asyncio cancellation 使用异常通道，不再创建一套错误 event 事实。事件必须能确定性收集为现有 `LLMResponse`。

### 7.2 RuntimeEvent 增量

在现有 `RuntimeEventType` 增加：

- `LLM_TEXT_DELTA`：`block_id`, `text`；
- `LLM_TOOL_INPUT_STARTED`：`call_id`, `tool_name`；
- `LLM_TOOL_INPUT_COMPLETED`：`call_id`, `tool_name`；

不增加 reasoning 内容事件。`LLM_STARTED/COMPLETED/FAILED` 继续表示一次受治理调用的生命周期。

队列数量和 idle/waiting 不加入 RuntimeEvent：RuntimeEvent 必须归属于一个 Run，而 idle queue 可能不存在 run_id。Console reducer 使用三类明确输入生成状态栏：Run/Product events 表示 running/retry/tool，Session phase 表示 waiting，`turn_queue` 表示 queue size。该状态只做 UI 投影，不写成第二份持久事实。

### 7.3 Session active Run

新增 `ActiveRunRegistry` 维护进程内映射，由 Run coordinator 注册、Session service 查询/取消：

```text
session_id -> ActiveRun(run_id, cancellation, task)
```

- 注册发生在 SQLite `claim_run` 成功之后；
- 终态提交后在 `finally` 注销；
- `cancel_run(session_id, actor_id)` 幂等；
- 找不到 active Run 返回类型化 `NO_ACTIVE_RUN`，不抛内部 KeyError；
- 进程重启后 SQLite recovery 继续负责 interrupted/unknown，进程内映射不参与恢复。

## 8. 逐文件实施方案

### 8.1 LLM 层

| 文件 | 动作 | 实施内容 | OpenCode 来源 |
|---|---|---|---|
| `fleetops/llm/events.py` | 新增 | 直接移植 `LLMEvent` 的 start/delta/end 和 Tool 输入事件语义 | `session/llm/ai-sdk.ts` |
| `fleetops/llm/client.py` | 修改 | 协议改为 `stream(request) -> AsyncIterator[LLMStreamEvent]` | `session/llm.ts` 的单一 `stream` seam |
| `fleetops/llm/collector.py` | 新增 | 将 event stream 确定性收集成 `LLMResponse`，供 compaction/测试等非 UI 消费者复用 | `session/processor.ts` 的 text/tool/finish 累积规则 |
| `fleetops/llm/adapters/openai_compatible.py` | 修改 | 使用 `chat.completions.create(stream=True)`；直接移植稳定 call ID/name map、分片 Tool arguments 和 finish/usage 映射 | `session/llm/ai-sdk.ts` 的 `adapterState/toLLMEvents` |
| `fleetops/testing/fake_llm.py` | 修改 | Fake 按队列返回 event sequences；提供从完整 `LLMResponse` 自动展开的测试 helper | OpenCode `cli/cmd/run/demo.ts` 的 synthetic events |
| `fleetops/config/llm.py` | 修改 | `streaming` 不再是可关闭的伪能力开关；真实 Adapter 必须声明 streaming，启动时不支持则 fail-fast | OpenCode LLM stream 作为默认执行路径 |

迁移完成后删除 Adapter 内独立非流式 `generate()` 网络调用。可以保留同名 convenience method，但它只能调用 collector，不得再次请求 Provider。

### 8.2 Runtime 与 Agent processor

| 文件 | 动作 | 实施内容 | OpenCode 来源 |
|---|---|---|---|
| `fleetops/agent_runtime/workflow/node.py` | 修改 | `call_llm` 消费 canonical stream；逐 event 检查 cancellation/deadline；首个 delta 后失败不自动重试；完成后统一 usage/budget | `session/processor.ts`、`session/retry.ts` |
| `fleetops/agent_runtime/events.py` | 修改 | 增加 run-scoped 文本 delta 和 Tool 输入阶段事件 | OpenCode `message.part.delta/updated` |
| `fleetops/agents/fleetops/nodes.py` | 修改 | ReasonNode 继续只消费完整 `LLMResponse`；compaction 通过同一 collector；不在 Agent 内直接渲染 chunk | OpenCode LLM stream 与 processor 分层 |
| `fleetops/interfaces/events.py` | 修改 | 把 Runtime delta/Tool 阶段投影为类型化产品事件；不把 delta 写成新的领域事实 | OpenCode `session-data.ts` reducer |
| `fleetops/console/display.py` | 修改 | `ObservedLLM` 改为流式透传观察器；Transcript 记录 request、terminal response/error，不逐字符泄漏秘密 | OpenCode stream trace 只保留有界摘要 |

重试规则必须显式：

- Provider 在任何可见 delta 前失败：沿用现有有界 retry；
- 已向 Console 发出 text delta 后失败：保留部分显示，终止本 Run，不自动重试并重复输出；
- Tool input 已开始但未完整：不得创建/执行 ToolCall；Run 以 interrupted/failed 收口；
- cancellation：立即停止读取 stream，并确保 Provider iterator/aclose 被调用。

### 8.3 Session 取消

| 文件 | 动作 | 实施内容 | OpenCode 来源 |
|---|---|---|---|
| `fleetops/agents/fleetops/active_runs.py` | 新增 | 单一 active Run registry，拥有 register/unregister/cancel/wait-all；Run coordinator 与 Session service 是两个真实消费者 | `session/run-state.ts`、`session/prompt.ts cancel()` |
| `fleetops/agents/fleetops/persistent_session_service.py` | 修改 | 消费共享 registry，实现 `cancel_run()` 和 shutdown cancel-all | `session/prompt.ts cancel()`、`runtime.ts session.abort()` |
| `fleetops/agents/fleetops/run_service.py` | 修改 | 通过共享 registry 注册/注销 active Run；用户取消写 `RunStatus.CANCELLED`，其他进程异常仍为 `INTERRUPTED` | OpenCode processor abort cleanup |
| `fleetops/agents/fleetops/session_schemas.py` | 修改 | 增加取消结果和 `NO_ACTIVE_RUN` 类型化错误 | OpenCode session abort/status 合同 |
| `fleetops/bootstrap/application.py` | 修改 | shutdown 真实调用 cancel-all 并等待 active Run 收口；现有空实现必须删除 | OpenCode bootstrap acquire/release |

不得让 Console 通过 `asyncio.Task.cancel()` 跨层终止 Session。唯一入口是 application Session service。

### 8.4 Console 异步交互与队列

| 文件 | 动作 | 实施内容 | OpenCode 来源 |
|---|---|---|---|
| `pyproject.toml` | 修改 | 增加固定范围的 `prompt_toolkit` 依赖 | Python 终端成熟实现，替代自研 raw console |
| `fleetops/console/turn_queue.py` | 新增 | 直接按 `runtime.queue.ts` 移植单 active/FIFO/local queued/remove/close 状态机 | `cli/cmd/run/runtime.queue.ts` |
| `fleetops/console/terminal.py` | 新增 | `prompt_toolkit` async prompt、bottom toolbar、双击 Esc、safe stdout patch | `footer.ts` interrupt 与 footer status 行为 |
| `fleetops/console/session.py` | 修改 | 输入循环与 active turn 分离；处理 `/cancel`、`/queue`、`/drop`；等待审批时暂停 drain | `runtime.queue.ts` 与 permission/question blocker 语义 |
| `fleetops/console/display.py` | 修改 | reducer 接收 delta/tool/Run/Product events、Session phase 与 queue size；文本增量、Tool 行和最终状态分别渲染 | `session-data.ts`、`stream.ts` |
| `fleetops/console/cli.py` | 修改 | 去掉启动菜单，增加 `--debug`；直接启动 preflight 后进入 Session | OpenCode CLI 直接 bootstrap/run |
| `fleetops/console/README.md` | 修改 | 记录按键、取消、队列、doctor 和真实 smoke 流程 | 与实际命令同步 |

队列只属于当前 Console 进程。Phase 5.5.1 不创建 `queued_prompts` SQLite 表，因为没有跨重启继续“尚未提交用户意图”的产品要求。

### 8.5 Doctor 与启动 preflight

| 文件 | 动作 | 实施内容 | OpenCode 来源 |
|---|---|---|---|
| `fleetops/console/doctor.py` | 新增 | 只返回结构化检查结果，禁止直接 `print` | `providers list`、`models`、project bootstrap |
| `fleetops/console/cli.py` | 修改 | 增加 `doctor [--online]`；普通启动执行快速离线 preflight | OpenCode command/bootstrap fail-fast |
| `fleetops/bootstrap/preflight.py` | 新增 | 配置/路径/权限/Inventory/Policy/SQLite/模型能力检查 | `project/bootstrap.ts` 的显式初始化顺序 |
| `fleetops/config/*.py` | 按需修改 | 错误必须带配置键和安全修复提示，禁止打印 API key | `providers.ts` 的安全摘要 |

离线 `doctor` 必须检查：

1. LLM adapter、model、base URL、API key 是否存在，只显示 configured/missing；
2. model capability 必须包含 tool calling 与 streaming；
3. Inventory、Policy、agent tool config 能否解析且 environment 一致；
4. workspace 是否存在、可读，并能在专用临时目录完成写入/删除探针；
5. app-data、SQLite、Artifact、Audit、Trace 路径能否初始化；
6. machine/credential 只显示非秘密摘要；
7. 当前 SSH host identity 是 unverified，并给出准确风险提示。

`doctor --online` 额外执行一个有界、低 token 的 Provider probe：先验证多个 text delta，再提供一个不执行的 `fleetops_doctor_echo` Tool spec，以明确提示配合 `tool_choice=auto` 要求模型自主选择该 Tool，并验证分片参数能组成合法调用且终态为 `tool_calls`。不得使用 `tool_choice=required` 冒充通用能力检查：当前 DeepSeek `deepseek-v4-pro` 对强制模式返回 HTTP 400，但 production Agent 使用的 auto 模式可正常生成 ToolCall。DeepSeek 的 reasoning 和 Tool 参数共享 completion budget，probe 使用 256 token 的有界预算，避免低预算把 JSON 截断为 `length`。输出 model、延迟和 streaming/tool-calling capability，不打印响应正文或凭据。Provider 不支持 `/models` 时不得把它误判为聊天不可用；以真实 Chat Completions stream probe 为准。

本阶段不建设交互式 Provider 市场或写配置向导。缺失配置时给出精确 `.env` 键和 `.env.example` 位置即可；这足以支持当前单一 OpenAI-compatible 产品边界，并避免在体验阶段引入新的秘密持久化系统。

### 8.6 Demo 与验收资产

| 文件 | 动作 | 实施内容 | OpenCode 来源 |
|---|---|---|---|
| `tests/unit/llm/test_streaming.py` | 新增 | event 配对、Unicode、空 chunk、碎片 Tool JSON、usage、finish、error/cancel | `ai-sdk.ts` 事件映射测试语义 |
| `tests/unit/runtime/test_streaming.py` | 新增 | 首 delta 后不重试、预算/usage、cancel/aclose | `processor.ts cleanup` |
| `tests/unit/console/test_turn_queue.py` | 新增 | FIFO、remove、close、cancel、blocker pause | `runtime.queue.ts` 状态机 |
| `tests/e2e/test_phase55_cli_experience.py` | 新增 | Fake stream 贯穿 Provider→Runtime→Console→Session | OpenCode synthetic demo |
| `scripts/smoke_phase55_real_provider.ps1` | 新增 | 真实 Provider 的问答与临时工作区任务；有界、可重复、默认不访问 SSH | OpenCode demo + real run 分层 |
| `design_guidelines/具体设计文档/Phase 5.5 真实使用体验闭环/PHASE5_5_1_REAL_DEMO_RUNBOOK.md` | Batch 5 新增 | 人工按键取消、排队、审批和真实输出验收记录模板 | OpenCode direct interactive flow |

真实 smoke 必须使用临时 workspace，至少包含：

1. 普通问题：模型以多个 delta 输出，Console 实时显示并可继续追问；
2. 本地任务：读取一个 fixture，修改一个临时文件，运行验证，最终展示 Change Ledger；
3. 取消：长响应开始后触发 `/cancel`，1 秒内停止继续输出，Run 为 cancelled，Session 可继续；
4. 排队：第一轮运行时提交第二个问题，第一轮结束后自动执行且顺序不变；
5. 审批阻塞：任务进入计划/效果审批后队列不越过审批自动运行；
6. 重启恢复：关闭 Console 后恢复已完成/已取消 Session，不存在假 running Run。

## 9. 批次与稳定停靠点

### Batch 0：冻结行为合同

- 新增 stream event、cancel、queue 和 doctor 的合同测试，使用严格 xfail；
- 固定 OpenCode 提交和 MIT 复用说明；
- 不改变生产行为。

出口：每项需求都有会失败的测试，测试失败原因唯一指向未实现合同。

### Batch 1：Provider canonical stream

- 完成 `LLMStreamEvent`、OpenAI-compatible stream adapter、collector 和 Fake；
- 删除独立 Provider `generate()` 网络路径；
- compaction 通过 collector 保持行为不变。

出口：Adapter 的流式和收集结果与原 `LLMResponse` 语义一致，碎片 Tool JSON 可正确组装。

### Batch 2：Runtime 流式治理与 Console 投影

- NodeContext 消费 stream；
- 实现 retry/cancel/usage/finish 规则；
- RuntimeEvent 到 Console 的 delta/status 投影闭环。

出口：Fake Provider 首个 delta 可在 Run 完成前出现在 Console，且最终 SQLite Message 与显示文本逐字一致。

### Batch 3：运行中取消与本地队列

- Session active Run registry 和 cancel API；
- prompt_toolkit 异步输入、双击 Esc、`/cancel`；
- FIFO、`/queue`、`/drop` 和 blocker pause。

出口：Console 在模型/Tool 运行时仍可接收输入；取消和队列不破坏同 Session 单 active Run。

### Batch 4：启动体验与 doctor

- 默认直接进入对话，`--debug` 参数化；
- 离线 preflight 与 `doctor --online`；
- 更新 README 和 `.env.example`。

出口：配置完整时一条命令进入 prompt；配置缺失时一屏内说明缺什么、在哪里改、如何复测。

### Batch 5：真实 Demo 收口

- 完成 Fake e2e、真实 Provider smoke、人工交互 Runbook；
- 记录首 delta、取消延迟、队列顺序和最终状态；
- 全量回归、Import Linter、文档一致性通过。

出口：5.5.1 完成定义全部通过，Demo 可以由另一名开发者按文档重复执行。

## 10. 测试矩阵

| 风险 | 必测场景 | 通过标准 |
|---|---|---|
| 文本丢失/重复 | 1 字符、多字节中文、多个 block、空 delta | Console、collector、最终 Message 内容一致 |
| Tool 参数碎片 | name 与 JSON 跨多个 chunk | 只产生一个完整 ToolCall；未闭合不执行 |
| Retry 重复输出 | 首 delta 前失败、首 delta 后失败 | 前者可重试；后者不自动重试 |
| Cancel 不传播 | 模型 stream、retry wait、Tool 前、Tool 后 | 1 秒内停止；写后 unknown 语义不退化 |
| active Run 泄漏 | 正常、异常、取消、shutdown | registry 清空；SQLite 无假 running |
| Queue 越权 | Run 活跃、等待审批、取消、退出 | FIFO；blocker 暂停；未开始项不入历史 |
| Console 重绘污染 | delta 与 Tool event 交错、输入中打印 | 输入不丢，输出不覆盖，Transcript 可读 |
| 配置泄密 | doctor/debug/异常 | API key/密码不出现在 stdout、Transcript、Audit |
| Provider 差异 | usage 在尾 chunk、无 reasoning、无 `/models` | 允许 unknown；Chat stream probe 决定可用性 |
| 恢复 | cancel 后重启、部分 Tool input 后重启 | Session 可继续；无半个可执行 ToolCall |

## 11. 完成定义

Phase 5.5.1 只有同时满足以下条件才算完成：

1. 正式 CLI 一条命令直接进入对话，不再需要启动菜单。
2. 普通回答在完整 Response 返回前持续显示 text delta，无字符丢失或重复。
3. Tool 名称和 running/completed/failed 状态实时可见；碎片参数不会提前执行。
4. Console 在 Run 活跃时继续接收输入，支持双击 Esc 和 `/cancel`。
5. 普通输入按 FIFO 排队；等待审批/用户输入时队列暂停；任何时刻同 Session 只有一个 active Run。
6. 用户取消在 1 秒内停止新的模型输出，Run/ToolCall 终态符合 Phase 5 恢复语义，Session 随后仍可继续。
7. `doctor` 能在不泄露秘密的前提下定位配置、路径、Provider 和 capability 问题。
8. Fake e2e 可重复通过；真实 Provider 完成问答、本地任务、取消和队列 smoke。
9. 最终 Message、ToolCall、usage、Change Ledger、Transcript 和 Console 投影没有第二权威事实。
10. 全量非集成测试、Import Linter、编译检查和文档残留搜索通过；适用真实测试结果写入 Runbook。

完成后的准确产品叙事是：

> FleetOps 已具有可持续使用的单用户 CLI 体验：用户可以自由提问或交付任务，实时观察模型与 Tool 进展，随时取消或排队下一条输入，并在同一持久 Session 中得到明确终态。Agent 的任务质量仍通过后续提示词和评测迭代优化。

## 12. Go/No-Go

### 12.1 Go 条件

- Phase 5 已完成，现有 `263 passed, 5 skipped` 与 Import Linter `2 kept, 0 broken` 为改造前基线；
- `CancellationToken`、RuntimeEvent、SQLite Run/Message/ToolCall 和 Console 产品事件可直接复用；
- OpenCode 参考提交、本阶段范围、状态语义和测试门禁已经冻结；
- 不需要先决定 LSP、RAG、GUI、MCP 或 SSH host key 方案。

因此 Phase 5.5.1 可以从 Batch 0 开始开发。

### 12.2 任一批次 No-Go

- 为流式输出保留第二套 Provider 网络调用；
- Console delta 成为恢复事实或覆盖原始 Message；
- Tool 参数未完整校验就进入审批或执行；
- 首个可见 delta 后静默重试并重复内容；
- Console 直接取消内部 Task，绕过 Session/Run 终态；
- 排队输入在真正执行前写入 Message，或越过审批自动运行；
- cancel 把已 dispatch 写操作伪装成安全 cancelled；
- doctor、debug、Transcript 或异常打印 API key/密码；
- 为延期项创建无消费者的框架；
- 复制 OpenCode 实质代码却不保留 MIT notice。

## 13. 后续阶段边界

Phase 5.5.1 完成后，按真实使用反馈决定：

- **Phase 5.5.2 安全与发布硬化：** SSH host key/TOFU/指纹治理、凭据加密、打包安装、升级和发布 smoke。
- **Phase 5.5.3 Coding 体验增强：** Git change review、snapshot/revert、LSP/索引和附件。
- **提示词与评测迭代：** 以失败任务样本调整 prompt、tool description、上下文和模型选择，不回改本阶段交互事实合同。

上述编号只定义边界，不表示 5.5.2/5.5.3 已经批准开工；是否建立对应文档由 5.5.1 Demo 的真实反馈决定。
