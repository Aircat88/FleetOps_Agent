# Phase 6.3 CLI 交互体验升级开发指南

> 文档状态：待实施设计规格
>
> 版本：v1.0
>
> 编制日期：2026-08-13 / Asia/Shanghai
>
> 阶段归属：Phase 6 通用智能工作流与复杂任务能力
>
> 前置基线：[Phase 6 通用智能工作流与复杂任务执行开发指南](PHASE6_GENERAL_AGENT_REASONING_AND_EXECUTION_GUIDE.md)
>
> OpenCode 参考基线：本地 `design_guidelines/参考代码/opencode`，固定提交 `bc2d3df05f882dcc3291208e69881e625fd55c31`，MIT License
>
> 本文对象：Console 开发人员、Agent Runtime 开发人员、测试人员、代码审阅者

## 1. 决策摘要

FleetOps Console 已具备持久 Session、流式文本、Tool 状态、审批、队列和恢复等基础能力，但其交互渲染仍是“将整个会话拼成一个字符串后全量重绘”的早期实现。随着流式回答、长 Tool 输出和会话重放增加，用户会遇到以下可见问题：

1. Agent 流式输出时滚动离开底部，回看内容卡顿、跳动，或暂时像是内容消失。
2. 最终 Turn 摘要显示 `duration unknown` 和 `usage unknown`，但运行时与 SQLite 已持有真实数据。
3. Context window 使用量、即将压缩、当前模型调用轮次等关键运行事实没有产品级展示。
4. Tool 行大多只显示泛化的活动名或 Artifact 引用，不能稳定回答“做了什么、作用于哪里、结果如何、是否需要我批准”。
5. notices、系统事件、Tool 结果和最终回答的层级不稳定，部分内容是瞬时提示，部分内容进入历史，用户难以回看一个完整 Turn。

本阶段的结论如下：

1. **保留 Python + `prompt_toolkit`，不因体验问题立刻迁移到 TypeScript/OpenTUI。** 现有问题不是 Python 的能力边界，而是 FleetOps 使用了全量字符串渲染和逻辑行滚动。`prompt_toolkit` 可以承载视口级 `UIControl` 和按条目缓存的渲染模型。
2. **将 Console 重构为“持久化事实 -> 表现事件 -> 保留式 Entry Store -> 视口渲染”的单向链路。** 新流式 token 只能改变 active entry；已提交历史不得因 token 到来而重新格式化。
3. **Turn telemetry 与 context telemetry 必须来自 Runtime 的真实事实。** 不允许以固定值、`None` 或历史文本长度伪造 token、时长或窗口占用。
4. **Tool 行是结构化产品对象，不是 Tool JSON 的截断文本。** 所有 Tool 统一映射为可扫描的一行摘要、可展开详情和明确生命周期。
5. **吸收 OpenCode 的交互合同，不复制其技术栈。** OpenCode 的 retained scrollback surface、streaming block commit、队列、turn summary 和 footer patch 是行为参考；FleetOps 必须保持自身的 SQLite、PreparedAction、Interaction 和安全脱敏边界。

## 2. 范围、非目标与成功定义

### 2.1 本阶段范围

| 范围 | Phase 6.3 必须交付 |
|---|---|
| 流式回答 | 稳定追加、历史回看时不闪烁、回到底部后无全页跳变 |
| 滚动 | 鼠标滚轮、PageUp/PageDown、End、窗口 resize 的正确视口语义 |
| Telemetry | 实时阶段、已知 Run usage、Session 累计 usage、context window 估算、压缩状态 |
| Tool 呈现 | 统一 lifecycle、目标摘要、结果摘要、详情展开、审批/验证状态 |
| 信息层级 | 用户、助手、Tool、审批、系统提示、Turn Summary 的稳定 Entry 类型 |
| 会话恢复 | 只重放用户可理解的历史条目，恢复后不重复产生临时通知 |
| 测试 | 确定性 UI 测试、事件到界面契约测试、长会话/高频流式回归测试 |

### 2.2 非目标

1. 不改变 Agent Loop、Tool 治理、PreparedAction、Completion Gate 或 SQLite 的权威性。
2. 不以 UI 需求泄露 prompt、隐藏推理、凭据、原始 Tool 私密载荷或未经脱敏的远端输出。
3. 不在本阶段实现多窗格 IDE、GUI、Web Console、协同编辑、会话 fork/revert。
4. 不把未持久化的排队 Prompt 宣传为 crash-safe；其 durable admission 是独立的 Session 输入语义工作。
5. 不将 provider 未提供的 token usage、context window 或成本显示为精确值。

### 2.3 成功标准

一次真实或 Fake Provider Turn 在 UI 中必须满足：

```text
用户提交 -> 用户 Entry 固化 -> 真实运行状态 -> 流式 active Entry 追加
-> Tool/Interaction Entry 固化 -> 最终回答固化 -> 真实 Turn Summary 固化
```

其中任意阶段发生取消、拒绝、Provider 重试、Tool 失败或重启恢复时，历史仍须可解释，且不得把未确认副作用显示为成功。

## 3. 现状证据与问题归因

### 3.1 真实接线与占位显示盘点

| 可见内容 | 当前事实来源 | 当前状态 | 问题 |
|---|---|---|---|
| `THINKING` / `RESPONDING` / `TOOL` / `WAITING` | `ConsoleProductEventSink` -> `ConsoleUiReducer` | 已真实接线 | 仅表示粗粒度 phase，缺少当前轮次和可解释活动 |
| 模型名、环境、模式、队列数 | `OperatorSession` / `SessionView` | 已真实接线 | 默认值为 `unknown`；正常启动应在 provider 配置正确时替换 |
| Tool preparing/running/terminal | Product events 与 Tool lifecycle | 部分接线 | 可见摘要常不足，Tool 详情与结果未形成统一产品行 |
| 每 Turn input/output tokens | `RunContext.usage`、`RunRecord`、SQLite 已保存 | **未接 UI** | `session.py` 调用 summary 时显式传入 `None` |
| 每 Turn duration | Run `started_at/completed_at` 已保存 | **未接 UI** | `render_turn_summary()` 因 `None` 显示 `duration unknown` |
| Session 累计 usage | `SessionUsage` 已在 SQLite 累加 | **未接 UI** | `/storage` 仅展示存储使用量，不是模型 usage |
| context window 占用 | Context assembler 已计算预算与 overflow | **未接 UI** | 无产品事件、无 UI 数据模型、无估算标识 |
| compaction 状态 | `CONTEXT_PACKET_DROPPED` Runtime event 与持久 Summary | **未接 UI** | 用户无法知道当前请求发生压缩，重放也没有压缩说明 |

必须将“数据不存在”与“数据未接 UI”分开处理。Phase 6.3 不得通过渲染层重新估算已经可由 Run/Runtime 提供的权威数据。

### 3.2 滚动问题的根因

当前 `AsyncConsoleTerminal` 通过一个 `FormattedTextControl` 承载整个会话主体。每次 `render()` 都会 `invalidate()`；随后 `_body_text()` 调用 `render_state_plain()`，对完整 `scrollback + active + decision + notice` 重新拼接字符串、按宽度处理 Markdown、`splitlines()` 并重新创建所有 fragments。

离开底部时，当前代码把整个 `ConsoleViewState` 保存为 `_frozen_body_state`，以阻止后续 token 改动历史视图；回到底部时再将整页切换为最新 state。滚动位置基于 `len(text.splitlines())`，不是终端实际折行后的视觉行。

这导致：

1. 每个 delta 的成本与全部历史长度相关，而不是与新增 delta 长度相关。
2. Markdown、长代码块、中文宽度、表格与 resize 会让逻辑行数和显示行数失配。
3. 离开/回到底部会切换两份完整页面，而非保持同一 scrollback 中的稳定条目。
4. 高速滚轮与高频 token 同时发生时，终端 diff、重排和缓存失效叠加，表现为卡顿、跳动或短暂空白。

**这不是 Python 或 `prompt_toolkit` 的固有限制。** 当前实现选择了最简单的全量文本模型；Phase 6.3 应改为带条目缓存和视口索引的 retained rendering。

## 4. OpenCode 对照与吸收边界

| OpenCode 源码事实 | 应吸收的交互原则 | FleetOps 适配，禁止照抄的部分 |
|---|---|---|
| `packages/opencode/src/cli/cmd/run/scrollback.surface.ts` 为 active stream 创建独立 `ScrollbackSurface`，并只提交稳定 rows/Markdown blocks | 流式内容拥有稳定 surface；历史已提交后不随新 token 重渲染 | 保留 `prompt_toolkit`，实现 `ConsoleEntryStore`、entry layout cache 与 viewport `UIControl`；不引入 OpenTUI 或 SolidJS |
| 同文件的 `flushActive()` 对 text/code/markdown 分别追加稳定行或 block | 不同内容类型不能以同一整页字符串渲染 | FleetOps 至少区分 plain text、Markdown、code、structured Tool/approval；首版不要求复制 OpenCode 的 Tree-sitter 渲染 |
| `scrollback.writer.tsx` 将静态 entry 写成独立 writer，turn summary 是独立固定行 | Entry 是稳定 UI 单位，不是全局字符串的一段 | `ScrollbackEntry` 演进为不可变 `ConsoleEntry`，每一项保留 id、kind、presentation payload 与 layout revision |
| `runtime.queue.ts` 单独管理 active prompt、可编辑 queued prompt、取消和 turn duration | 队列与渲染要有清晰 ownership | FleetOps 继续由 `TurnQueue` 管理内存队列，但将 queue lifecycle 与 footer telemetry 显式投影 |
| `stream.ts` 统一将 reducers 输出转换为 commits 与 footer patches | 领域事件与终端绘制之间需要稳定 presentation 事件层 | FleetOps 新增 `ConsolePresentationProjector`，禁止 Terminal 直接推断 Runtime 语义 |
| `turn-summary.ts` 从已完成消息时间构建稳定摘要 | 最终摘要必须来自事实，不由 UI 猜测 | FleetOps 从 `RunRecord` / `SessionUsage` 构建，明确区分 per-run 与 session total |
| OpenCode footer 的 queue、phase、status、duration 等独立 patch | Footer 是受限但实时的数据面板 | FleetOps footer 在窄宽度降级显示，不能挤压 composer 或换行破坏布局 |

OpenCode 的性能优势来自“保留式条目 + 增量提交 + 实际渲染行”，不是来自 TypeScript 本身。FleetOps 必须吸收这一模型，同时保留自身较严格的 PreparedAction、Interaction、Artifact、redaction 与 unknown-effect 语义。

## 5. 目标交互模型

### 5.1 单向数据流

```mermaid
flowchart LR
  R["Runtime / Session Store\n权威事实"] --> P["ConsolePresentationProjector\n脱敏与语义投影"]
  P --> S["ConsoleUiReducer\n不可变 Presentation State"]
  S --> E["ConsoleEntryStore\n稳定条目与 layout cache"]
  E --> V["Viewport UIControl\n仅绘制可见视觉行"]
  V --> T["prompt_toolkit Terminal"]
  U["用户输入 / 键盘 / 鼠标"] --> Q["OperatorSession / TurnQueue"]
  Q --> R
```

所有箭头均单向。Terminal 不得读取 SQLite、解析 Tool JSON、推断 Token 或直接修改 Session；Runtime 不得依赖具体 terminal 行数或滚动位置。

### 5.2 Console Entry 合同

将当前泛化 `ScrollbackEntry(content, details)` 演进为不可变、可缓存的表现对象。可保留兼容字段，但新路径不得让 renderer 从未约束的 `details` 猜语义。

```python
@dataclass(frozen=True, slots=True)
class ConsoleEntry:
    entry_id: str
    kind: ConsoleEntryKind
    lifecycle: EntryLifecycle
    run_id: str | None
    created_at: datetime | None
    title: str | None
    body: ConsoleBody
    metadata: ConsoleEntryMetadata
    expandable: bool
    layout_revision: int
```

最低 Entry kind：

| Kind | 用途 | 是否可流式 | 是否写入重放 |
|---|---|---:|---:|
| `user` | 用户提交的 Prompt | 否 | 是 |
| `assistant` | 已完成回答 | 否 | 是 |
| `assistant_stream` | 当前模型流式文本 | 是 | 完成后归并为 `assistant` |
| `tool` | Tool 生命周期与结果 | 可更新 | 是，使用安全摘要 |
| `interaction` | 审批或用户输入请求 | 可更新 | 是，使用安全 payload |
| `system` | Session/恢复/压缩等产品事件 | 否 | 有选择地写入 |
| `turn_summary` | Run 的真实统计摘要 | 否 | 是 |
| `notice` | 短暂提醒 | 否 | 否，除非升级为 system/error entry |
| `error` | 用户可操作错误 | 否 | 是 |

`entry_id` 必须稳定。active stream、Tool prepared/running/completed、Interaction pending/decided 必须更新同一 entry，而不是反复附加彼此矛盾的行。

### 5.3 视口与滚动语义

实现 `ConsoleViewport`，维护以下状态：

```text
follow_tail: bool
top_visual_line: int
viewport_height: int
layout_width: int
unseen_entry_count: int
unseen_visual_line_count: int
```

规范：

1. 用户位于尾部时，新 active delta 追加并跟随尾部。
2. 用户滚动离开尾部后，`follow_tail=False`；新输出只增加 unseen 计数，不改变 `top_visual_line` 对应的可见内容。
3. `End` 回到尾部并清除 unseen 标记；不得从旧的“整页快照”切换到新的整页快照。
4. PageUp/PageDown 按 viewport 高度减去固定重叠行移动；滚轮按 3 个**视觉行**移动。
5. resize 使 layout cache 失效，但保持“锚点 entry + entry 内 visual line offset”；不得简单按旧全局行号恢复。
6. 流式更新只使 active entry 的 layout revision 失效；已提交历史的 cache 不得失效。
7. 当 active markdown 中尚无稳定 block 时，可显示末尾不稳定区；不得重排已提交 block。

### 5.4 `prompt_toolkit` 实施方式

不再使用一个 `FormattedTextControl` 返回完整会话文本。新增自定义 `UIControl`（建议名 `ConsoleViewportControl`）：

1. `ConsoleEntryStore` 按 entry id 保留每个 Entry 的 `EntryLayout`：视觉行 fragments、宽度、layout revision、估算高度。
2. `ConsoleViewportControl.create_content(width, height)` 仅索引 `[top_visual_line, top_visual_line + height)` 的条目行，返回按需生成的 `UIContent`。
3. text/Markdown/code 的布局必须有缓存。首版可继续使用 Rich 将单个静态 Markdown Entry 转为纯文本 fragments；不允许每帧渲染整个历史。
4. active plain text 仅追加新 fragments；active Markdown 在节/空行边界提交稳定块。若首版无法可靠实现 Markdown block 增量，允许 active Entry 在有限大小内重绘自身，但不得重绘其他 Entry。
5. `render()` 只在 state 的可见条目、active entry、footer 或 composer 变化时 invalidate；对同一 event loop tick 的 text delta 做 16ms 节流/合并，确保不丢字。
6. 脱敏发生在进入 `ConsoleEntryStore` 前；cache 中不得保存未脱敏文本。

该设计保留了 `prompt_toolkit` 的键盘、鼠标、Buffer、补全与 terminal compatibility 优势，同时消除当前全会话字符串重建模型。

## 6. 真实 Telemetry 设计

### 6.1 Turn telemetry

新增只读的 `RunPresentation`，由 `PersistentRunCoordinator.execute()` 在 Run 落库后构造并放入 `SessionTurnResult`。禁止 Console 用 `time.monotonic()` 猜测执行时长，或从最终回答猜 Tool 数。

```python
@dataclass(frozen=True, slots=True)
class RunPresentation:
    run_id: str
    status: Literal["completed", "partial", "failed", "cancelled", "interrupted"]
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None
    llm_calls: int
    tool_calls: int
    input_tokens: int
    output_tokens: int
    cached_tokens: int
    llm_latency_ms: int
    tool_latency_ms: int
    estimated_cost: float | None
```

展示规则：

| 数据 | 显示规则 |
|---|---|
| `duration_ms` | 已知时显示 `8.4s`；仅在 Run 没有完成时间时显示 `duration unavailable` |
| input/output tokens | 显示 `12,480 in / 1,103 out`；Provider 未返回 usage 时显示 `usage not reported by provider`，不能显示 `0 in / 0 out` 作为真值 |
| cached tokens | 仅在大于 0 时显示 `cache 8,192` |
| cost | 只有 provider 给出可审计成本时显示；不做估算成本 |
| Tool count | 来自 `RunRecord.tool_calls`，可与用户可见 Tool entries 区分 |
| Session 总量 | Footer/details 使用 `SessionMetadata.usage`，不得与当前 Run 数混淆 |

`SessionTurnResult` 的 response 仍是语义结果；`RunPresentation` 是运行事实。两者禁止互相替代。

### 6.2 Context telemetry

新增 Runtime 到 Product UI 的 `ContextUsageUpdated` 事件，内容只包含计数和阶段，不包含 prompt 内容：

```python
@dataclass(frozen=True, slots=True)
class ContextUsageSnapshot:
    run_id: str
    llm_call_index: int
    estimated_input_tokens: int
    fixed_tokens: int
    history_tokens: int
    tool_schema_tokens: int
    usable_input_tokens: int | None
    context_window_tokens: int | None
    compaction_applied: bool
    estimate_source: Literal["heuristic"]
```

生成位置：`AgentLoop._request()` 完成 fixed messages、history projection 与 Tool spec 组装之后、调用 provider 之前。必须对压缩前后分别以最终实际 request 为准发出一次最终快照，避免 UI 显示已经被压缩掉的旧 history。

展示规则：

```text
context ~42k / 128k (33%)
context ~42k / 128k (33%) · compacted
context estimate unavailable
```

规则：

1. `context_window_tokens is None` 时，不得显示百分比。
2. token count 为 heuristic 时必须使用 `~` 或 `estimate` 标识。
3. `usable_input_tokens` 应扣除安全 buffer 和声明的 output reservation；UI 不得用 provider 原始窗口作为“可继续输入”的可用空间。
4. 每次 provider call 都更新；footer 默认显示最近一次 request，`/details` 可查看本 Run 各 LLM call 的记录。
5. 发生 compaction 时展示一次稳定 system entry，例如 `Context compacted: retained recent turns and governance facts.`；不得展示摘要正文、原始 prompt 或被丢弃的私密内容。

### 6.3 Footer 信息优先级

Footer 必须一行、不可换行，按终端宽度降级。建议 token 格式：

```text
宽屏：THINKING | responding | context ~42k/128k 33% | queue 1 | approval_required | model
中屏：THINKING | context 33% | queue 1 | model
窄屏：THINKING | queue 1
```

优先级：phase > pending interaction/cancel hint > active activity > unseen output > context > queue > mode > model > session usage。`new output` 必须带数量，如 `3 new entries`，不能只显示模糊文案。

## 7. Tool 行与 Interaction 重新设计

### 7.1 Tool Presentation 合同

Tool 运行态不再只渲染 `TOOL running` 或 `Evidence: ...`。新增 `ToolPresentation`，由 `ConsolePresentationProjector` 从已脱敏 Product Event、ToolOutcome、PreparedAction、Receipt 和 VerificationFact 构造。

```python
@dataclass(frozen=True, slots=True)
class ToolPresentation:
    call_id: str
    tool_name: str
    lifecycle: ToolPresentationState
    label: str
    target: str | None
    summary: str
    started_at: datetime | None
    completed_at: datetime | None
    duration_ms: int | None
    effect_kind: str | None
    verification: VerificationPresentation | None
    artifact_refs: tuple[str, ...]
    detail_rows: tuple[DetailRow, ...]
```

状态必须至少覆盖：

| 状态 | 行首样式 | 用户可读含义 |
|---|---|---|
| `preparing` | `…` | 正在校验参数、范围或生成 PreparedAction |
| `awaiting_approval` | `?` | 已冻结精确动作，等待用户决定 |
| `running` | `…` | Tool 或批准后的动作正在执行 |
| `succeeded` | `✓` | 已完成，必要验证通过或不适用 |
| `partial` | `△` | 有可用结果，但目标或验证未完全满足 |
| `failed` | `×` | 失败，详情中必须给出可操作的安全原因 |
| `denied` | `−` | 被用户或策略拒绝，未执行副作用 |
| `cancelled` | `−` | 已取消；若副作用可能已开始，显示其明确状态 |
| `unknown` | `!` | 不得称成功；需要调查或 reconcile |

默认折叠行示例：

```text
✓ Read  fleetops/console/terminal.py  · 428 lines
✓ Edited fleetops/console/terminal.py  · +84 -31 · verification passed
? Create workspace/result.txt  · approval required
… Run pytest tests/unit/console  · running
! Upload release artifact  · remote effect unknown; verification required
```

详情展开必须经 `/details <entry-id>` 或未来快捷键触发，且只显示允许的 `detail_rows`：目标、受控命令的安全摘要、diff 统计、退出码、验证事实、Artifact 引用、失败代码与下一步。不得展示 Secret、凭据、原始 headers、未脱敏 stdout 或原始 PreparedAction hash，除非现有 debug/权限策略明确允许。

### 7.2 Interaction 行

审批行是可交互的稳定 Entry，不是临时正文块。必须展示：

```text
PERMISSION REQUIRED
Create workspace/result.txt
Writes one new file in the selected workspace.
[Approve once]  Approve for session  Reject
```

决定后同一 entry 更新为：

```text
✓ Approved once · executing frozen action
− Rejected · no action executed
```

不得额外创建一条“批准成功”但保留旧 pending 行；这会制造两份冲突事实。

### 7.3 信息层级规则

1. `notice` 仅用于输入错误、短暂帮助和不需要历史解释的局部反馈。
2. 影响任务理解、执行、审批、恢复或失败诊断的事件必须形成 scrollback entry。
3. `Change Ledger` 不得以一大段 JSON 直接写入会话体。默认汇总为文件数、增删行、验证结果；完整结构在 details 中展示。
4. Tool 完成不可覆盖最终回答；最终回答不可重复输出已经流式显示并已固化的相同文本。
5. Session replay 仅投影用户可理解、安全且稳定的 entries；active ephemeral spinner、notice、raw debug 不重放。

## 8. 实施分批与文件边界

### Batch 6.3.0：事实与表现合同冻结

目标：先建立不能被 renderer 反向解释的 Presentation contract。

| 文件 | 修改 |
|---|---|
| `fleetops/interfaces/events.py` | 增加 `ContextUsageUpdated`；确认 telemetry 事件不含敏感 payload |
| `fleetops/agents/fleetops/agent_loop.py` | 在最终 `LLMRequest` 形成后发出 context snapshot；压缩时发出明确标志 |
| `fleetops/agents/fleetops/session_schemas.py` | 增加 `RunPresentation` 并作为 `SessionTurnResult` 的只读字段 |
| `fleetops/agents/fleetops/run_service.py` | 从完成的 `RunRecord` 构造真实 RunPresentation |
| `fleetops/console/presentation.py`（新增） | 定义 `ConsoleEntry`、`ToolPresentation`、telemetry 到 UI action 的投影 |
| `fleetops/console/view_model.py` | 用 typed presentation action 替代无约束 `details` 语义 |

验收：每个 `SessionTurnResult` 能给出真实 run id、状态、时长、调用数与 token usage；Context event 能独立序列化并通过 redaction 审查。

### Batch 6.3.1：真实 Telemetry 接入与 Summary 修复

目标：消除 `duration unknown`、`usage unknown` 占位显示，加入真实且诚实的 context 估算。

| 文件 | 修改 |
|---|---|
| `fleetops/console/session.py` | 使用 `result.run`、`SessionMetadata.usage`；删除向 renderer 传 `None` 的路径 |
| `fleetops/console/view_model.py` | 增加 `RunTelemetryUpdated`、`ContextTelemetryUpdated` 和 footer presentation state |
| `fleetops/console/renderers.py` | 替换 `render_turn_summary` 的 unknown 默认；按数据可用性显示精确/未报告/估算 |
| `fleetops/console/display.py` | 将 Product Event 投影到 typed UI telemetry action，不直接输出调试文本 |
| `fleetops/console/commands.py`、`session.py` | 将 `/storage` 文案明确为“storage”，可新增只读 `/usage` 查看 Session 模型 usage |

验收：

1. Fake Provider 的可控 usage 显示精确值。
2. Provider 未报告 usage 时显示 `not reported by provider`，不显示误导性的零值。
3. context window 未知时没有百分比；已知时百分比以 usable budget 为分母。
4. 关闭/恢复 Session 后累计 usage 与 SQLite `SessionUsage` 一致。

### Batch 6.3.2：保留式 Entry Store 与视口渲染

目标：替换全量文本+冻结快照滚动模型。

| 文件 | 修改 |
|---|---|
| `fleetops/console/entry_store.py`（新增） | Entry 索引、layout cache、visual line 索引、resize invalidation、unseen 计数 |
| `fleetops/console/viewport.py`（新增） | `prompt_toolkit` `UIControl` / `UIContent` 适配，按视口提供可见行 |
| `fleetops/console/terminal.py` | 删除 `_frozen_body_state`、全页 `_body_text` 与逻辑行 cursor；接入 viewport control |
| `fleetops/console/renderers.py` | 将渲染函数改为单 entry renderer；不得提供“全 state -> 一大字符串”的生产路径 |
| `fleetops/console/view_model.py` | active entry 更新只影响目标 entry 的 `layout_revision` |

硬性约束：

1. 新 delta 不得重新格式化已提交 Entry。
2. scrollback 中有 500 个静态 Entry 时，active token 更新只能重建 active Entry 与可见 viewport 范围。
3. 离开尾部后，连续 1,000 个 TextDelta 不得改变当前 viewport 的文本内容和 anchor。
4. `End` 回尾部后必须立即展示累积 output，且 unseen 计数归零。
5. resize 后保持 anchor entry；视觉行可因折行变化调整，但不能跳到不同历史 Entry。

### Batch 6.3.3：Tool 与 Interaction 体验重构

目标：所有 Agent 行动具备可扫描、可解释、可展开的统一视觉语言。

| 文件 | 修改 |
|---|---|
| `fleetops/console/presentation.py` | Tool/Interaction/verification 的结构化映射与脱敏规则 |
| `fleetops/console/renderers.py` | Tool compact row、details panel、turn summary、change ledger 摘要 |
| `fleetops/console/terminal.py` | details 展开/收起的快捷键或命令路由；审批 entry 就地更新 |
| `fleetops/console/session.py` | `/details` 改为按 presentation entry 精确查询；`/history` 仅显示持久用户可见条目 |
| `fleetops/console/commands.py` | 为 `/usage`、必要的 entry details 操作增加稳定命令规格 |

验收：读、搜索、编辑、命令、Web、SSH/SFTP、被拒绝审批、unknown effect、验证失败均有不依赖 JSON 的 compact row，并在 details 可追到安全原因。

### Batch 6.3.4：可用性回归与真实 Provider 验证

目标：保证 UI 升级不破坏 Agent 实际闭环。

必测场景：

1. 多轮普通问答，包含 10 次以上 provider call。
2. 一次 Tool 调用、多 Tool 调用、Tool 失败、Provider retry、取消。
3. 审批 pending -> 退出 -> resume -> approve/reject。
4. context compaction -> 关闭应用 -> resume -> 继续对话。
5. 500 条重放历史 + 1,000 次流式 delta + 鼠标滚轮/PageUp/End/resize。
6. 宽/中/窄终端宽度，以及中文、Emoji、代码块、Markdown 表格和长无空格字符串。
7. 默认模式与 full-auto 模式，确保 UI 不弱化审批或 unknown-effect 警告。
8. 真实 Provider smoke：流式、Tool Calling、usage 未报告/已报告两种情况；测试前确认费用和凭据授权。

## 9. 测试策略与验收门禁

### 9.1 单元测试

| 测试区域 | 必须断言 |
|---|---|
| `ConsolePresentationProjector` | 输入 Runtime/Product facts 后生成正确 kind、lifecycle、target、详情；无 Secret 泄漏 |
| Run telemetry | usage、duration、session cumulative usage 的来源与未知语义 |
| Context telemetry | window 已知/未知、压缩前后、Tool schema 占用、估算标记 |
| Entry store | stable id 更新、layout cache 失效范围、anchor 保持、unseen 统计 |
| Viewport control | visual line 而非逻辑行滚动；resize 后 anchor 一致 |
| Tool rows | 每个终态的图标、摘要、details 以及 unknown 不得显示成功 |
| Interaction | pending/approved/rejected 就地更新，不创建重复 pending 行 |

### 9.2 终端集成测试

使用 `create_pipe_input()`、`DummyOutput()` 或等价可控终端输出，新增以下证据：

```text
given: 500 committed entries + active streamed entry
when: user scrolls 100 visual lines away from tail and 1000 deltas arrive
then: viewport text and anchor entry are byte-identical before End

given: an active stream and terminal resize
when: width changes from 120 to 72
then: selected anchor entry remains visible and no entries disappear

given: a completed Run with actual usage
then: turn summary has exact usage/duration and no "unknown" placeholder
```

性能门禁必须采用相对而非机器绝对值的断言：在相同测试终端中，1000 个 active delta 的 layout/render 调用次数不得与已提交 Entry 数量线性增长；测试应公开计数器（静态 entry layout rebuilds、active layout rebuilds、viewport redraws），避免只以墙钟时间断言造成 CI 抖动。

### 9.3 回归与安全门禁

1. `python -m pytest tests/unit/console tests/e2e -q` 必须通过。
2. 原有 Session、审批、取消、恢复、compaction 和 redaction 测试不得删除或降级。
3. `git diff --check` 必须通过；不进行与 Phase 6.3 无关的格式化。
4. Transcript 和 debug 输出仍须遵守脱敏规则；新的 telemetry 只存计数和状态。
5. 任一 UI 显示 unknown effect 时，最终 summary 不得显示 `completed`。

## 10. 迁移风险与决策规则

| 风险 | 原因 | 缓解与 No-Go 条件 |
|---|---|---|
| 提前切换 UI 框架 | 迁移会把产品 bug、终端兼容和 Agent 行为变更混在一起 | Phase 6.3 不迁移框架；除非 `prompt_toolkit` 原型无法实现 viewport anchor，才提出单独 ADR |
| 两个渲染 owner 并存 | 旧 `render_state_plain` 与新 Entry Store 同时决定历史内容 | Batch 6.3.2 完成后删除旧生产路径；测试辅助可保留但不可被 Terminal 使用 |
| UI 自行推断 Tool 语义 | details dict/JSON 变化会破坏渲染且可能泄露信息 | Projector 是唯一 Tool Presentation owner，输入为脱敏结构化事实 |
| Token 统计误导 | provider 可缺少 usage；heuristic 与真实 usage 混淆 | 标识 source；未报告不得显示 0；context 永远标估算 |
| 视口缓存泄露 | cache 可能长期保留未脱敏内容 | 先 redaction 后缓存；Session close/cleanup 清空内存 Entry Store |
| 优化掩盖协议缺陷 | 顺滑 UI 可能把 unknown/approval 状态淡化 | lifecycle 和安全状态优先于视觉简化；unknown 强制警告样式 |

## 11. 完成定义

Phase 6.3 只有在以下条件同时满足时才可标记完成：

1. 所有 Turn Summary 使用真实 Run 数据；`usage unknown` 和 `duration unknown` 不再由当前可得数据路径产生。
2. Context window 仅在已知时以“估算”形式显示，压缩会产生可理解但不泄密的产品事件。
3. 流式输出期间滚动离开尾部，历史 anchor 稳定；回尾部无整页闪烁或历史重建。
4. Tool、approval、verification、unknown effect 都以稳定 Entry 呈现，且详情安全可追溯。
5. 会话恢复后 UI 重放、模型上下文恢复与持久化 facts 不产生冲突或重复。
6. 所有 Phase 6.3 单元、Console 集成、E2E 门禁与一次经授权的真实 Provider smoke 通过。

在完成前，不得以“已有 thinking 状态”“已有 `/storage`”或“可鼠标滚动”宣称 CLI telemetry 和滚动体验已经闭环；这些只是局部能力，不是产品级交互闭环。
