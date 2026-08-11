# Phase 5.5.2 CLI 体验优化实施规格

> 文档状态：已完成 / 作为 Phase 6 前置基线维护
>
> 版本：v1.1
>
> 编制日期：2026-08-11 / Asia/Shanghai
>
> 阶段归属：Phase 5.5 真实使用体验闭环
>
> 前置基线：[PHASE5_5_1_CLI_LIVE_EXPERIENCE_ACTION_GUIDE.md](PHASE5_5_1_CLI_LIVE_EXPERIENCE_ACTION_GUIDE.md)、[PHASE5_5_1_REAL_DEMO_RUNBOOK.md](PHASE5_5_1_REAL_DEMO_RUNBOOK.md)
>
> OpenCode 参考基线：本地 `design_guidelines/参考代码/opencode`，固定提交 `bc2d3df05f882dcc3291208e69881e625fd55c31`，MIT License

## 1. 阶段定义

Phase 5.5.1 已具备可启动、真实模型流式输出、Tool 调用、取消、FIFO 排队、审批阻塞、Session 持久化和真实 Provider smoke。当前问题不再是“Agent 能否运行”，而是“普通用户能否不理解内部事件合同，也能清晰、连续、可信地使用它”。

Phase 5.5.2 定义为：

> **不改变 FleetOps Agent、Runtime、Session、Tool、安全和审批的权威设计，把现有日志式 REPL 强化为可交付的单用户 Agent CLI 入口，并在当前 Python/prompt_toolkit 底座上尽可能对齐 OpenCode direct interactive mode 的成熟交互。**

本阶段一次性纳入所有不要求重构主项目设计即可实现的 CLI 体验项。文末“待进一步评估”中的能力不属于本阶段完成条件，也不得为其提前建立空接口。

## 2. 结论与设计决策

### 2.1 当前体验是否已与 OpenCode 对齐

**没有。** FleetOps 已有可工作的 Agent 闭环，但界面仍是“业务事件到达后直接追加字符串”的 REPL；OpenCode 的 direct interactive mode 则是“事件先进入纯 UI reducer，再投影为对话滚动区、活跃状态区、决定页和固定输入区”。差距主要在信息层级和交互状态表达，不在 Agent 核心能力。

当前最明显的问题：

| 现状 | 用户影响 | 代码证据 |
|---|---|---|
| preflight、transcript 路径、版本字段先于欢迎标题打印 | 首屏像诊断日志，不像产品入口 | `fleetops/console/cli.py:83-116`、`160-186` |
| 欢迎内容只有标题和一句提示，且仍提示不存在的“主菜单” | 用户不知道当前工作区、模型、模式和可执行动作 | `fleetops/console/session.py:69-73` |
| Prompt 同时出现 `FleetOps>`、workspace 和 `You>` | 输入归属和运行状态混在一行 | `fleetops/console/session.py:138-140` |
| ProductEvent 到达即直接打印 | preparing/running/completed 形成日志瀑布，用户无法快速扫读 | `fleetops/console/display.py:251-323` |
| TaskPlan 输出原始 JSON | 计划无法按目标、步骤、影响、验证快速审查 | `fleetops/console/session.py:443-450` |
| ActionPlan 有业务信息，但命令、风险、审批动作和技术 ID 混在同一正文 | 审批页面阅读成本高，hash 抢占主要视觉层级 | `fleetops/console/display.py:325-425` |
| 命令使用长 `if/elif` 分发，帮助文本另行维护 | 解析、帮助、补全和状态可用性容易不一致 | `fleetops/console/session.py:161-223`、`485-508` |
| 未识别的 slash 输入可能作为普通问题提交给模型 | 用户拼错命令会无意创建 Run | `fleetops/console/session.py:213-222` |
| `/history` 仅显示本进程 `_history` | `/resume` 后看不到持久化对话 | `fleetops/console/session.py:648-654` |
| `/resume` 只恢复元数据和等待页，不回放对话 | 用户无法确认恢复到了哪段上下文 | `fleetops/console/session.py:676-712` |
| `/back`、`/quit` 的帮助和真实关闭语义不一致 | 用户不知道退出后能否恢复 | `fleetops/console/session.py:130-136`、`507-508` |
| toolbar 只显示 idle/running/waiting 和 queue 数量 | 看不到模型、模式、Tool 和错误状态 | `fleetops/console/session.py:232-241` |

### 2.2 本阶段采用的方案

在 Console 内增加单向 UI 投影：

```text
ProductEvent / RuntimeEvent / Session result / local input
                         |
                         v
                  ConsoleUiReducer
                         |
                         v
                   ConsoleViewState
             /             |              \
      Scrollback       Active surface      Footer/composer
   immutable entries   replace in place    fixed interaction
```

核心决策：

1. Domain/Runtime 继续产生权威事实，Console 只做投影，不反向发明业务状态。
2. 同一 ProductEvent 既更新 UI reducer，也完整写 Transcript；屏幕只显示有界、用户可读信息。
3. 已完成内容进入不可变 scrollback；流式回答、运行中 Tool、决定页属于 retained active surface，可原位更新。
4. 固定 composer 和状态栏由同一个 `prompt_toolkit.Application` 管理，不再由任意业务代码直接 `print`。
5. Markdown、代码块、表格和 diff 通过成熟终端渲染库处理，不手写通用 Markdown 解析器。
6. Session 恢复只增加现有持久事实的只读投影，不修改 SQLite schema、Session 状态机或消息写入语义。

### 2.3 本阶段依赖选择

- 保留 `prompt_toolkit>=3.0.51,<4.0`，用其 `Application`、`Layout`、`Buffer`、`Completer`、`KeyBindings` 和测试输入/输出实现完整 Console UI。
- 在 `pyproject.toml` 增加 `rich>=13.9,<15.0`，用于 Markdown、Syntax、Table 和 diff 的静态渲染；通过内存 `Console` 输出 ANSI，再由 `prompt_toolkit.formatted_text.ANSI` 转为格式片段。
- 现有 `tree-sitter` 仍服务 Agent/代码分析；本阶段不再引入第二套 TUI 框架。
- 不移植 OpenTUI、SolidJS、Effect 或 OpenCode SDK。

## 3. 目标、非目标与不变量

### 3.1 目标

1. 启动后第一屏是 FLEET 欢迎界面，而不是日志或配置转储。
2. 用户、模型、Tool、System、Warning、Error 有稳定且明显不同的视觉语义。
3. 同一 ToolCall 的准备、运行、结束在一个活跃区域更新，终态只提交一次。
4. 用户始终知道当前是 READY、THINKING、TOOL、WAITING、CANCELLING 还是 ERROR。
5. TaskPlan、ActionPlan、用户补充问题都使用专用决定页，不显示原始对象 JSON。
6. 命令的解析、帮助、补全、别名和可用条件由同一注册表产生。
7. 支持多行输入、历史导航、slash 补全和 `@workspace-file` 补全。
8. `/resume` 和 `--resume` 回放持久化对话、Tool 终态及未完成决定页。
9. 宽终端、窄终端、浅色、深色和 `NO_COLOR` 均可读。
10. 真实 smoke 能证明界面确实经历模型流式输出和真实 Tool 终态，不允许只匹配最终文案形成假阳性。

### 3.2 非目标

- 不修改 Agent workflow、节点、prompt、模型调用策略或 Tool 选择逻辑。
- 不修改 RuntimeEvent/ProductEvent 的领域含义。
- 不修改 SQLite schema、Message/Run/ToolCall 的权威持久化语义。
- 不改变 TaskPlan、ActionPlan、Approval、Authorization、Grant 的安全边界。
- 不新增 shell mode、subagent、MCP、附件、undo/revert 或模型市场。
- 不显示模型隐藏 reasoning 原文；THINKING 仅是产品状态。
- 不把 debug 建成另一条执行路径。

### 3.3 必须保持的不变量

1. UI 显示的 approved/completed/failed/cancelled 必须来自权威结果，不能根据文字或超时推断。
2. Tool 参数未完成并通过现有 Schema 校验前，不得显示为“将执行的精确事实”。
3. ActionPlan 的批准仍绑定 `plan_id`、`action_plan_hash`、subject 和 revision；UI 按钮只是调用现有审批 API。
4. Full-auto 仍服从现有 Tool/Policy/Permission 决策，不由 UI 擅自跳过审批。
5. Queue 仍是进程内、尚未提交的用户意图；未执行项不写入 Session Message。
6. `/quit` 不得关闭持久 Session；`/close` 才能显式关闭。
7. Transcript、Audit、Trace、SQLite 继续保留其各自事实责任；`ConsoleViewState` 不持久化为第二份事实。
8. 所有屏幕文本在输出前经过现有 `SecretRedactor`。

## 4. 目标界面

以下示例定义信息结构和行为，不要求逐字符复刻配色。

### 4.1 首次启动

```text
 _____ _     _____ _____ _____
|  ___| |   | ____| ____|_   _|
| |_  | |   |  _| |  _|   | |
|  _| | |___| |___| |___  | |
|_|   |_____|_____|_____| |_|

FleetOps Agent Console
D:\CodexWorkSpace\FleetOps_Agent

Model        deepseek-v4-pro
Environment  demo
Mode         approval required

 /help       Commands and shortcuts
 /sessions   Resume a previous session
 /workspace  View or change workspace
 /mode       View or change execution mode

Ask a question or describe a task.
```

首屏约束：

- Logo 必须是源码内固定 ASCII 常量，不在启动时依赖 `pyfiglet`。
- 宽度小于 64 列时只显示 `FLEETOPS` 紧凑字标和一行元数据；不得截断 Logo。
- preflight 通过时不单独打印 `FleetOps preflight | ...`。
- Transcript 路径不占首屏，只在 `/session`、`/details` 或退出页显示。
- debug 警告在欢迎页底部显示一行 `DEBUG ENABLED`，不得在 Logo 前打印模型上下文。
- 最近有可恢复 Session 时，在命令区上方最多显示 3 条：短 Session ID、phase、updated_at、workspace basename，并提示 `/resume <id>`。

### 4.2 普通对话

```text
YOU
  请解释 Session 恢复流程，并指出入口文件。

FLEET
  Session 的恢复入口位于 `persistent_session_service.py` ...

  关键流程：
  1. 校验 Session 所属 actor 和 environment。
  2. 恢复 metadata 与待决定对象。
  3. Console 回放持久消息并重新打开决定页。

  ▣ fleetops-agent · deepseek-v4-pro · 2.4s · 1,240 in / 380 out
```

渲染规则：

- 用户提交成功后立即生成一个 `USER` entry；被识别为本地命令的输入不生成 USER entry。
- Assistant 首个 delta 前显示 THINKING；首个 delta 到达后创建一个 `FLEET` active entry。
- 同一 `run_id + block_id` 的 delta 只追加到同一 entry，不重复角色标题。
- 回答完成后 active entry 原位转为 immutable entry，再追加 turn summary。
- 空 delta、重复 terminal event 和最终完整响应不得造成重复回答。
- 用户与模型 entry 之间至少有一个空行；不能每个 delta 加前缀。

### 4.3 Tool 任务

```text
YOU
  读取 pyproject.toml，并告诉我 Python 版本要求。

FLEET
  我先检查项目配置。

  ✓ Read  pyproject.toml                                      0.1s

  项目要求 Python 3.13.5 或更高版本。

  ▣ fleetops-agent · deepseek-v4-pro · 1.8s · 820 in / 96 out
```

Tool 运行中，固定活跃区显示：

```text
TOOL  Reading pyproject.toml...
```

同一 ToolCall 不得永久打印 preparing、running、completed 三行。运行中只更新 retained active tool；进入 terminal state 时提交一条终态 entry。Tool 输出很长时，屏幕默认显示摘要和首尾有界内容，完整内容保留在 Transcript/Artifact 中。

### 4.4 TaskPlan 决定页

```text
PLAN REVIEW
Goal       为订单服务补充输入校验并运行测试
Workspace  D:\work\order-service
Scope      local workspace

  1. [ ] Inspect validation and tests
     Files: src/order.py, tests/test_order.py
     Verify: identify the missing invalid-input case

  2. [ ] Update validation
     Effect: workspace write · approval required
     Verify: targeted test passes

  3. [ ] Run targeted tests
     Verify: pytest tests/test_order.py

Choose: [Approve]  [Discuss]  [Reject]
```

规则：

- 使用 `goal`、`workspace_root`、`machine_scope` 和 `steps` 生成 checklist。
- 每步显示 title、files/machine、effect_class、known_command、verification 和 `requires_effect_approval`；空字段不占行。
- `plan_id`、revision、content hash 放入可展开 details，不进入主要正文。
- 默认选中 Approve；左右键或 Tab 切换，Enter 确认，Esc 等价于 Discuss，不等价于 Reject。
- 文本后备命令继续支持 `/approve-plan`、`/discuss-plan`、`/reject-plan`。

### 4.5 ActionPlan 审批页

```text
PERMISSION REQUIRED
Workspace write · 2 files

  Modify  src/order.py
  Create  tests/test_order.py

  + 18  - 3
  Verification: pytest tests/test_order.py
  Risk: local workspace write; no remote target

Choose: [Approve once]  [Reject]
```

规则：

- 页首明确 effect、target、数量和风险，不以 hash 开头。
- 文件写操作显示 diff；命令操作显示 canonical command、cwd、timeout；远程操作显示 environment/machine/service。
- 多步骤 ActionPlan 显示编号、Pending/Approved/Rejected 和汇总。
- `plan_id`、hash、approval ID、authorization ID 只在 details 中显示，但批准请求仍必须携带精确值。
- 本阶段只能提供 `Approve once` 和 `Reject`。不得仿照 OpenCode 展示 `Always allow`，因为 FleetOps 当前没有可复用授权合同。
- 提交中禁用重复操作并显示 `Submitting decision...`；失败后恢复按钮并显示安全错误。

### 4.6 用户补充问题

```text
INPUT REQUIRED
需要确认目标测试范围。

  直接输入答案；Esc 保留当前草稿并返回输入框。
```

- 当前 `UserInputRequest` 只有一个 question，因此本阶段只实现单问题文本输入。
- 输入内容作为下一轮用户消息提交；不得伪造成批准。
- pending user input 时 Queue 暂停，状态栏显示 WAITING · input required。

### 4.7 退出页

```text
FLEETOPS
Session   ses_01J...
Status    waiting for plan approval
Continue  fleetops-console --environment demo --resume ses_01J...
Transcript D:\...\conversation_history\....jsonl
```

- `/quit`、`/exit`、EOF 和正常 Ctrl+C 退出时显示；未创建 Session 时不显示 Continue。
- resume 命令必须可直接执行，不要求先启动再手工输入 slash 命令。
- 有未执行队列时先显示丢弃数量，再显示退出页。
- 异常退出保留 stderr 简短错误和 transcript 路径，不打印 traceback；`--debug` 才打印 traceback。

## 5. OpenCode 参考与行为移植

### 5.1 总体思想

OpenCode 值得学习的不是颜色或 Logo，而是下列结构：

1. **UI reducer 是纯投影。** `session-data.ts` 把 message、part、permission、question 和 status event 归并为 commits 与 footer patch，组件不直接解释 SDK 事件。
2. **已完成和活跃内容分离。** `scrollback.surface.ts` 保持正在流式变化的 retained surface；完成后才写入 append-only scrollback，避免日志式重复。
3. **输入区是状态机。** `footer.prompt.tsx`、`prompt.shared.ts` 统一处理草稿、历史、slash、mention、提交和中断。
4. **等待决定就是页面。** `footer.permission.tsx`、`footer.question.tsx` 用明确状态机接管 footer，不让用户猜命令。
5. **恢复等于重放事实。** `session-replay.ts` 从持久 message/part/permission/question 重建与实时事件相同的 UI 状态。
6. **响应式和主题是策略。** `footer.width.ts`、`theme.ts` 集中决定窄屏信息取舍和浅/深色映射，而不是散落条件判断。

### 5.2 源码映射

| FleetOps 需求 | OpenCode 位置/符号 | 学习内容 | FleetOps 落地方式 |
|---|---|---|---|
| 入口/退出欢迎页 | `packages/opencode/src/cli/cmd/run/splash.ts`：`entrySplash()`、`exitSplash()`、`splashMeta()` | 首尾都是 scrollback snapshot；退出明确给 resume command | `render_welcome()`、`render_exit()`；使用 FLEET ASCII、环境和恢复命令 |
| 生命周期和固定 footer | `runtime.lifecycle.ts`：`createRuntimeLifecycle()` | renderer 独占输出；footer close/destroy/shutdown 顺序；退出时写 splash | `AsyncConsoleTerminal` 独占 stdout；`close()` 后再关闭 application/transcript |
| UI reducer | `session-data.ts`：`createSessionData()`、`reduceSessionData()` | SDK event 先归并状态，再产生 commit/patch | `ConsoleUiReducer.reduce(action)` 产出 immutable `ConsoleViewState` |
| Entry 类型 | `entry.body.ts`：`entryBody()`、`entryFlags()`、`entryDone()` | user/assistant/tool/error 不同正文和边距；流式完成条件明确 | `ScrollbackEntryKind` 和纯 renderer |
| retained stream | `scrollback.surface.ts`：`RunScrollbackStream` | 活跃内容原位更新，完成后提交 | `ActiveEntry` 按 `run_id/block_id/call_id` 更新；terminal 后 commit |
| Markdown/diff/todo/question snapshot | `scrollback.writer.tsx` | 不同内容类型由专属 writer 输出 | Rich Markdown/Syntax/Table/Diff renderer；决定页完成后写 snapshot |
| Tool 专属视图 | `tool.ts`：`toolView()`、`toolInlineInfo()`、`toolSnapshot()`、`toolEntryBody()` | Tool 名到“标题、参数摘要、终态正文”的注册规则 | FleetOps `ToolRenderRule` 注册表，不显示通用 JSON |
| 输入区 | `footer.prompt.tsx`：`createPromptState()`、`RunPromptBody` | 1-6 行 composer、placeholder、slash、@ mention、草稿 | prompt_toolkit Buffer + Completer + Validator；最多 6 行 |
| 输入历史 | `prompt.shared.ts`：`createPromptHistory()`、`movePromptHistory()` | 历史游标和当前草稿分离 | 上/下键只在首/末行触发历史；恢复未提交草稿 |
| Command palette | `footer.command.tsx`、`footer.menu.tsx` | 命令名、描述、可用状态和选择来自统一数据 | `CommandRegistry` 同时服务解析、help 和 completion |
| 状态栏 | `footer.view.tsx` | phase、status、model、queue、context hint 分层显示 | `FooterState` 按宽度策略组合，不直接拼散乱字符串 |
| 审批页 | `footer.permission.tsx`、`permission.shared.ts` | 决策选项、键盘移动、提交中状态、拒绝输入是独立状态机 | 映射现有 ActionPlan approve/deny；不提供 Always |
| 补充问题页 | `footer.question.tsx`、`question.shared.ts` | question 接管 footer，普通 prompt 暂停 | 当前实现单文本问题；结构化多选进入待评估 |
| Queue | `runtime.queue.ts`：`runPromptQueue()` | local queued prompt、删除、关闭、duration、串行 drain | 保留 `TurnQueue`，增加查看/删除/编辑 UI 和 reducer patch |
| Session 回放 | `session-replay.ts`：`replaySession()` | 历史和实时使用同一 commit 类型；恢复未完成决定 | `SessionReplayItem -> UiAction -> ConsoleUiReducer`，禁止单独拼字符串 |
| turn summary | `turn-summary.ts`：`turnSummaryCommit()` | 每轮末尾用低视觉权重显示 agent/model/duration | 增加 token usage、Tool/Change 数量；数据缺失显示 unknown，不猜测 |
| 响应式 | `footer.width.ts`：`footerWidthPolicy()` | 集中断点决定显示密度 | FleetOps 固定 64/80/120/150 断点策略 |
| 主题 | `theme.ts`：`resolveRunTheme()` | 基于终端浅/深色与调色板生成语义色 | `ConsoleTheme` 语义色 + `NO_COLOR` 降级 |

### 5.3 明确不照搬的内容

- OpenCode 的 `Always allow`、shell mode、agent/model/variant selector、subagent footer 和 MCP resource 不适用于当前合同。
- 不复制 OpenCode 的 OpenTUI/SolidJS 实现；只移植行为和状态机思想。
- 不显示 OpenCode 的 reasoning 内容。
- 若开发中直接翻译了可识别的实质源码或测试，应按 5.5.1 要求补充 `THIRD_PARTY_NOTICES.md`；仅采用设计思想和独立实现不要求复制源码声明。

## 6. Console UI 状态合同

### 6.1 `ConsoleViewState`

在 `fleetops/console/view_model.py` 定义冻结 dataclass：

```python
class ConsolePhase(StrEnum):
    READY = "ready"
    THINKING = "thinking"
    TOOL = "tool"
    WAITING = "waiting"
    CANCELLING = "cancelling"
    ERROR = "error"

@dataclass(frozen=True, slots=True)
class ConsoleViewState:
    phase: ConsolePhase
    session: SessionView
    scrollback: tuple[ScrollbackEntry, ...]
    active: ActiveEntry | None
    decision: DecisionView | None
    queue: tuple[QueuedTurnView, ...]
    composer: ComposerState
    footer: FooterState
    notice: NoticeView | None
```

责任边界：

- `SessionView`：session_id、revision、environment、workspace、mode、model、phase。
- `ScrollbackEntry`：已提交且不再变化的 user/assistant/tool/system/error/plan/permission/summary entry。
- `ActiveEntry`：当前 assistant block 或 ToolCall；key 必须是稳定 `run_id + block_id/call_id`。
- `DecisionView`：TaskPlan、ActionPlan、UserInput、CloseConfirm 四种互斥页面。
- `ComposerState`：草稿、cursor、history index、completion menu、enabled/disabled。
- `FooterState`：phase、activity、queue size、model、mode、Esc 提示。
- `NoticeView`：短暂的非阻塞提示，例如 queued、copied、unknown command；不得写入对话历史。

### 6.2 UI Action

Reducer 只能接收类型化 action：

```text
ConsoleStarted
SessionSelected / SessionDetached / SessionClosed
UserPromptAccepted
AssistantStarted / AssistantDelta / AssistantCompleted / AssistantFailed
ToolPrepared / ToolStarted / ToolCompleted / ToolFailed / ToolCancelled
TaskPlanRequested / TaskPlanDecided
ActionPlanRequested / ActionPlanDecided
UserInputRequested / UserInputAnswered
QueueChanged
CancelRequested / RunCancelled
TurnCompleted
CommandSucceeded / CommandFailed
ReplayStarted / ReplayItem / ReplayCompleted
```

`ConsoleProductEventSink` 和 `ConsoleRuntimeEventSink` 负责把现有事件映射为 action；它们不渲染。`OperatorSession` 负责调用应用服务并把返回结果转换为 action；它不直接写屏幕。

### 6.3 状态来源优先级

状态栏 phase 按以下优先级计算，避免 waiting 被 running 覆盖：

1. `ERROR`：当前 Console 命令或 Run 进入未处理错误，直到用户提交下一动作或错误被确认。
2. `CANCELLING`：已发送取消、尚未收到 Run terminal fact。
3. `WAITING`：存在 TaskPlan、ActionPlan 或 UserInput decision。
4. `TOOL`：存在 running ToolCall。
5. `THINKING`：active Run 存在，且没有 running ToolCall。
6. `READY`：无 active Run 和 decision。

不得从“多久没有 delta”推断状态。Retry 仍显示 THINKING，并在 activity 中显示 `retrying`，不创建新的 phase。

### 6.4 Reducer 不变量

- 每个 `entry_id` 只提交一次；相同 terminal event 幂等。
- Assistant delta 的 key 不匹配 active block 时记录协议诊断，不拼到其他回答。
- Tool terminal event 到达后先提交终态 entry，再清空 active tool。
- Decision 打开时 composer 切换为决定输入，Queue 不 drain。
- Replay 使用与实时完全相同的 action；禁止建立 `render_resumed_history()` 特殊字符串路径。
- reducer 不执行 I/O、异步调用、redaction 或时间读取；时间作为 action 字段传入，便于确定性测试。

## 7. 渲染与交互详细规格

### 7.1 Renderer 所有权

`AsyncConsoleTerminal` 必须成为交互期间唯一终端 renderer。除 preflight 失败、进程级 fatal stderr 和测试注入外，`fleetops/console` 不得直接调用 `print()`。

Renderer 布局：

```text
┌ scrollback: immutable entries, PageUp/PageDown/End ┐
│                                                    │
├ active surface: assistant/tool/decision            ┤
├ composer: 1..6 rows                                ┤
└ status: phase | activity | queue | mode | model    ┘
```

- `prompt_toolkit.Application` 使用单一 event loop，`invalidate()` 合并刷新，最大 30 FPS。
- Delta 到达可以立即更新 state，但 renderer 每帧最多绘制一次；不得延迟首 delta 超过 100ms。
- 默认焦点在 composer；PageUp/PageDown 滚动对话，End 回到底部。
- 新 entry 到达时，只有用户当前位于底部才自动跟随；用户正在查看历史时显示 `new output` notice，不强制跳到底部。
- Console 正常退出时先完成最后一次 render，再销毁 Application，最后打印退出页。

### 7.2 Entry 视觉语义

| 类型 | 标题/标记 | 颜色语义 | 默认正文 |
|---|---|---|---|
| user | `YOU` / `›` | accent | 原始用户文本，保留换行 |
| assistant | `FLEET` | normal text | Markdown |
| tool success | `✓` + 动词 | success | 目标、摘要、duration |
| tool running | spinner + 动词 | status accent | 只在 active surface |
| tool failed | `×` + 动词 | error | 安全错误和下一步 |
| system | `•` | muted | session/queue/command 结果 |
| warning | `△` | warning | 风险或可恢复问题 |
| error | `ERROR` | error | 原因、已完成、下一步 |
| summary | `▣` | muted | agent/model/duration/usage |

颜色不是唯一信号；每种状态必须同时有文字或符号。`NO_COLOR` 下保留相同结构。

### 7.3 Tool 专属渲染规则

在 `fleetops/console/renderers.py` 定义 `ToolRenderRule` 注册表。没有规则的 Tool 使用通用安全摘要，禁止直接 dump 全部 arguments/result。

| Tool family/name | running 文案 | terminal 主信息 | 展示上限 |
|---|---|---|---|
| workspace read | `Reading <relative path>...` | `Read <path>`、行数/字节数 | 默认不回显全文 |
| workspace create | `Creating <path>...` | `Created <path>`、新增行数 | diff 最多 200 行 |
| workspace edit/apply patch | `Editing <path>...` | `Modified <path>`、`+N -N` | unified diff 最多 200 行 |
| workspace search | `Searching <query>...` | 命中数量与前 10 个路径 | 每行截断到终端宽度 |
| local command | `Running <command>...` | command、exit code、duration | stdout/stderr 各首尾 20 行 |
| remote read | `Reading <machine>:<path>...` | machine/path/摘要 | 不显示 credential |
| remote command | `Running on <machine>...` | target、command、exit/unknown | 必须显示 effect/dispatch state |
| plan presenter | `Preparing task plan...` | 不生成普通 Tool entry | 直接打开 TaskPlan decision |

所有路径优先显示相对 workspace 路径；workspace 外路径显示绝对路径。command 使用已有 canonical text，禁止从 arguments 自行重新拼 shell 字符串。

### 7.4 Markdown、代码、表格与 diff

- Assistant 和回放文本使用 Rich `Markdown`。
- fenced code block 使用 Rich `Syntax`，语言未知时按 plaintext；不得执行代码。
- Markdown table 在宽度足够时渲染表格；窄屏转为逐行 key/value，不横向溢出。
- unified diff 使用 added/removed/context 三类语义色；`NO_COLOR` 保留 `+`、`-`、空格前缀。
- 超过 200 行或 32 KiB 的单个 Tool 正文在屏幕截断，末尾显示 `… output truncated; /details <entry-id>`；Transcript 不截断既有记录。
- 长单词、hash、路径按中间省略；关键文件 basename 和命令首段不得被省略。
- Markdown link 在终端显示 `label (url)`；本地路径不自动执行或打开。

### 7.5 Composer

- 默认 1 行，随换行增长，最多 6 行；超过后内部滚动。
- `Enter` 提交；`Alt+Enter` 或 `Esc` 后 `Enter` 插入换行；粘贴中的换行不得触发提交。
- 空白输入不提交，不产生 notice。
- 首次 Session placeholder：`Ask anything or describe a task`；后续为空 placeholder。
- active Run 期间仍允许输入普通文本，提交后进入 Queue。
- decision 页面打开时普通 composer 被决定控件替换；不得把任意自然语言误解释为批准。
- 上/下键仅在 cursor 位于第一/最后一行时遍历历史；编辑后的草稿必须在离开历史后恢复。
- 历史保存本进程已提交的自然语言输入和恢复 Session 的 user messages；本地 slash 命令不进入模型 prompt history，但可进入独立 command history。

### 7.6 Slash 和 `@file` 补全

- 输入以 `/` 开头且 cursor 位于命令 token 内时打开 command menu；显示命令、参数语法和一句用途。
- fuzzy 匹配只匹配命令名和 alias；Enter 选择，Esc 关闭，Tab 补全。
- 输入 `@` 后用当前 `workspace_root` 递归查找文件；忽略 `.git`、`.venv`、`__pycache__` 和策略定义的排除目录。
- completion 只返回 workspace 内真实路径，最多 100 项；菜单最多显示 8 项。
- 选中后插入 `@relative/path`；提交给当前 Agent 的仍是纯文本，不新增附件协议。
- 路径补全不读取文件正文，不绕过 Tool 权限和 workspace 边界。

### 7.7 响应式策略

| 终端宽度 | 行为 |
|---|---|
| `<64` | 紧凑 Logo；状态栏只显示 phase 和 queue；决定按钮垂直排列；隐藏 model |
| `64-79` | 显示命令提示；Tool 目标中间省略；决定按钮垂直排列 |
| `80-119` | 标准布局；显示 mode；ActionPlan 双列信息转单列 |
| `120-149` | 显示 model、mode、queue 和 activity |
| `>=150` | 显示完整 footer 元数据和最多 3 个上下文提示 |

高度小于 16 行时欢迎页只保留紧凑 Logo、workspace、model 和两条命令。任何宽高下 composer、decision 和 status 不得重叠。

### 7.8 主题和无颜色降级

`fleetops/console/theme.py` 定义语义 token，不允许业务代码使用裸 ANSI code：

```text
text, muted, accent, success, warning, error,
surface, border, diff_added, diff_removed, selection
```

- 优先读取 `COLORFGBG`、终端 palette 能力和 `NO_COLOR`。
- 无法判断时使用 16 色兼容主题，不假定深色背景。
- 浅色/深色都必须保证主要正文、muted、selection 的可读对比。
- `TERM=dumb` 或非交互测试输出使用纯文本 renderer；内容和顺序与 TUI 相同，只去除样式和 retained 更新。

## 8. 命令注册表与精确语义

### 8.1 注册表合同

`fleetops/console/commands.py` 定义：

```python
@dataclass(frozen=True, slots=True)
class CommandSpec:
    name: str
    aliases: tuple[str, ...]
    usage: str
    description: str
    availability: CommandAvailability
    handler: CommandHandler
```

同一注册表必须同时服务：解析、`/help`、slash completion、未知命令建议和当前状态下的 enabled/disabled。不得再维护独立 help 字符串。

解析规则：

1. 仅当第一个非空字符是 `/` 时尝试本地命令。
2. command name 大小写不敏感，参数保留原文。
3. 未知 slash 命令显示 `Unknown command /foo. Did you mean /mode?`，不得调用 `_submit()`，Run 数量和 Session revision 不变。
4. 已知但当前不可用的命令显示原因和允许动作，不进入模型。
5. `quit`、`exit` 无 slash 形式不再作为命令；它们是正常自然语言。只保留 `/quit`、`/exit`。

### 8.2 命令表

| 命令 | 精确语义 | 可用状态 |
|---|---|---|
| `/help [command]` | 显示命令分组或单命令详情 | 任意 |
| `/new` | detach 当前 Session，清空回放/决定/本地 history view，创建空白 Console；首个自然语言输入再创建 Session | 无 active Run；无未处理 decision |
| `/session` | 显示当前 Session 安全元数据和 transcript 路径 | 任意；无 Session 时显示提示 |
| `/sessions` | 显示最近持久 Session，默认 20 条 | 非 active Run |
| `/resume <id>` | detach 当前 Session，加载目标 Session，回放历史并恢复决定页 | 无 active Run；当前无未处理 decision |
| `/history` | 打开当前 Session 的可见历史视图 | 有 Session |
| `/workspace [absolute-path]` | 无参数查看；有参数按现有服务切换 | 无 active Run；decision 期间禁用 |
| `/mode [default\|full-auto]` | 无参数查看；有参数按现有服务切换 | 无 active Run；decision 期间禁用 |
| `/machines` | 显示非敏感 machine 摘要 | 非 active Run |
| `/scope [ids\|clear]` | 查看或替换 machine scope | 无 active Run；decision 期间禁用 |
| `/queue` | 打开 Queue 视图，显示编号与单行预览 | 任意 |
| `/drop <n>` | 删除第 n 个未开始项 | 队列非空 |
| `/edit <n>` | 将第 n 项移回 composer 并从 Queue 删除 | 队列非空 |
| `/cancel` | 请求取消当前 Run | active Run；否则显示 `No active run` |
| `/approve-plan` | 批准当前 TaskPlan | TaskPlan decision |
| `/discuss-plan` | 退回讨论，保留 Session | TaskPlan decision |
| `/reject-plan` | 拒绝计划并按现有状态机收口 | TaskPlan decision |
| `/approve-step <n>` | 批准 ActionPlan 第 n 个待审批步骤 | ActionPlan decision |
| `/reject-step <n>` | 拒绝 ActionPlan 第 n 个步骤 | ActionPlan decision |
| `/approve` | 批准精确 ActionPlan/已批准步骤 | ActionPlan decision |
| `/deny` | 拒绝精确 ActionPlan | ActionPlan decision |
| `/storage` | 显示关联记录和 Artifact 占用 | 有 Session；非 active Run |
| `/export <absolute-path>` | 导出 Session 快照与 Artifact | 有 Session；非 active Run |
| `/cleanup` | 打开现有清理预览/确认流程 | 有 Session；非 active Run |
| `/details [entry-id]` | 显示当前决定或指定 entry 的技术详情 | 任意 |
| `/close` | 打开 Session close 确认页；确认后关闭 Session 并回到空白 Console，不退出进程 | 有 Session；无 active Run |
| `/quit` | detach Session 并退出，Session 保持可恢复 | 任意；active Run 时先要求取消确认 |
| `/exit` | `/quit` alias | 同 `/quit` |
| `/back` | 暂时作为 `/quit` deprecated alias，显示一次迁移提示 | 同 `/quit` |

### 8.3 键盘约定

| 按键 | 行为 |
|---|---|
| `Enter` | 提交 prompt / 确认当前决定 |
| `Alt+Enter` | composer 插入换行 |
| `Tab` / `Shift+Tab` | 补全或决定选项前后移动 |
| `Up` / `Down` | 菜单移动；composer 边界处移动历史 |
| `PageUp` / `PageDown` | 滚动对话 |
| `End` | 回到最新输出 |
| `Esc` | 关闭菜单；再按 Esc 进入取消确认；决定页按该页规则处理 |
| `Ctrl+C` | 草稿非空时先清空草稿；草稿空时两次确认退出，不把 Ctrl+C 直接当 Run cancelled |
| `Ctrl+L` | 重绘界面，不清空 Session 或 history |

双 Esc 取消窗口继续使用 5 秒。第一次 Esc 的提示显示在 status，不写入 scrollback。

## 9. Session 恢复与回放

### 9.1 最小只读合同扩展

当前 `SessionResumeResult` 只有 metadata、TaskPlan 和 ApprovalRequest，不能构造可见历史。本阶段允许增加只读客户端投影，但不改变持久层模型：

```python
class SessionReplayEntry(BaseModel):
    entry_id: str
    sequence: int
    run_id: str | None
    kind: Literal["user", "assistant", "tool", "system"]
    content: str | None
    tool_name: str | None = None
    tool_status: str | None = None
    tool_summary: dict[str, object] | None = None
    created_at: datetime

class SessionResumeResult(BaseModel):
    metadata: SessionMetadata
    replay: tuple[SessionReplayEntry, ...] = ()
    task_plan: TaskPlan | None = None
    approval_request: ApprovalRequest | None = None
```

`PersistentFleetOpsSessionService.resume_session()` 使用现有 `list_messages()` 和 `list_tool_calls()` 生成按 sequence/created_at 稳定排序的安全投影：

- user/assistant text message 进入 replay；system compaction、隐藏 protocol 和内部 tool context 不作为用户对话正文。
- ToolCall 只投影 tool_name、terminal status、目标摘要、时间和有界结果，不暴露 credential、authorization token 或完整 protocol。
- 所有字段仍在 Console renderer 处经过 redactor。
- 该扩展不新增表、不修改写入顺序、不改变 Agent 恢复使用的 history。

### 9.2 回放流程

1. CLI `--resume <id>` 或 `/resume <id>` 调用 `resume_session()`。
2. reducer 收到 `ReplayStarted`，清空当前 scrollback、active、decision 和 notice。
3. 每个 `SessionReplayEntry` 转为正常 `UserPromptAccepted`、`AssistantCompleted` 或 Tool terminal action。
4. 回放期间不显示 spinner、不发送 ProductEvent、不写新的 Transcript domain event，只记录一次 `console_replay_started/completed`。
5. replay 完成后，根据 `task_plan` 或 `approval_request` 打开对应 DecisionView。
6. footer 使用 metadata 恢复 environment/workspace/mode/model/session phase。
7. `/history` 读取 reducer 当前 replay/实时 entries，不再只读进程 `_history`。

幂等标准：同一 Session 连续 resume 两次，屏幕 entry 数量不翻倍，SQLite Message/Run/ToolCall 数量完全不变。

## 10. 错误、终止和结果摘要

### 10.1 错误页结构

所有用户可见错误必须包含：

```text
ERROR
What happened  <安全的人类可读原因>
Completed      <已完成步骤或 none>
Next action    <可执行命令或修复建议>
Details        <error code / run id，默认折叠>
```

- Provider/config 错误指向 `fleetops-console doctor --online`。
- approval mismatch/stale revision 指向重新 `/resume <session-id>`。
- Tool unknown effect 显示“结果未知，需要人工检查”，不得显示安全 cancelled。
- `UNABLE_TO_COMPLETE` 展示 termination 已有字段、Change Ledger 和下一步；不再打印一行密集的 `error=... | run=...`。
- command 参数错误显示 usage，不打印 traceback。

### 10.2 Turn summary

每个 Run terminal 后追加：

```text
▣ <agent> · <model> · <duration> · <input> in / <output> out · <N> tools
```

- 有 Change Ledger 时追加 `· <N> files changed`。
- cancel 显示 `cancelled after <duration>`；failed 显示 `failed after <duration>`。
- usage 缺失显示 `usage unknown`，不得以 0 冒充 Provider 事实。
- summary 使用低视觉权重，但纯文本模式必须保留。

## 11. 文件级实施清单

本节是完整开发范围。所有条目均为阶段完成条件，不表示可省略的后续批次。

### 11.1 新增文件

| 文件 | 责任 | 禁止事项 |
|---|---|---|
| `fleetops/console/view_model.py` | UI dataclass、UiAction、纯 reducer、状态优先级和 replay action 映射 | 不 I/O、不调用 application service、不读时间 |
| `fleetops/console/commands.py` | `CommandSpec`、注册表、parser、availability、help/completion 数据 | 不渲染、不直接 `_submit()` |
| `fleetops/console/theme.py` | dark/light/16-color/NO_COLOR 语义主题和宽度策略 | 不包含业务状态判断 |
| `fleetops/console/renderers.py` | welcome、entry、Tool、TaskPlan、ActionPlan、question、error、summary、details 的纯渲染函数 | 不改变 plan/approval 对象，不执行 Tool |

不预先建立 `components/` 层。只有 `renderers.py` 在实现后超过约 800 行且存在三个以上独立稳定组件时，才按 welcome/messages/tools/decisions 拆包；拆分不能改变外部行为。

### 11.2 修改文件

| 文件 | 精确修改 |
|---|---|
| `fleetops/console/terminal.py` | 用单一 `prompt_toolkit.Application` 替换薄 `PromptSession` 包装；实现 scrollback、active、decision、1-6 行 composer、status、completion、scroll、resize、Ctrl+C/Esc 状态机和 plain renderer |
| `fleetops/console/display.py` | `ConsoleIO` 改为 renderer facade；Product/Runtime sink 只 dispatch UiAction；移除事件级直接 `line()`；`render_action_plan()` 移至纯 renderer；Trace 仍完整记录但不占普通屏幕 |
| `fleetops/console/session.py` | `OperatorSession` 只协调命令、Session service、Queue 和 reducer；使用 CommandRegistry；删除 `_history` 第二份事实；实现 decision callback、`/new`、`/close`、`/details`、`/edit`、安全退出语义和 replay |
| `fleetops/console/cli.py` | 增加 `--resume SESSION_ID`；preflight 成功信息并入 welcome；先完成 app startup 和可选 resume，再启动 UI；正常退出输出精确 resume command；debug 走相同 renderer |
| `fleetops/console/turn_queue.py` | 增加按位置读取/replace-or-edit 能力；每次改变发 `QueueChanged`；保持进程内 FIFO 和 close 丢弃语义 |
| `fleetops/agents/fleetops/session_schemas.py` | 增加冻结 `SessionReplayEntry`，扩展 `SessionResumeResult.replay`；只包含安全客户端字段 |
| `fleetops/agents/fleetops/persistent_session_service.py` | 用现有 Store 查询生成 replay；不改 Session phase/revision；不写任何新记录 |
| `pyproject.toml` | 增加固定范围 `rich` 依赖；不新增 OpenTUI/urwid/Textual |
| `fleetops/console/README.md` | 更新启动、`--resume`、命令、按键、退出/关闭区别、NO_COLOR 和 debug 说明 |
| `README.md` | 将正式入口和最小使用示例指向新的 Console 体验 |
| `scripts/smoke_phase55_real_provider.py` | 为 UI smoke 输出 machine-readable probe markers：真实 provider request id、delta count、ToolCall id/status、Session/Run terminal fact |
| `scripts/smoke_phase55_real_provider.ps1` | 只依据进程 exit code 和 machine-readable markers 判定；禁止以自然语言答案片段作为成功条件 |

### 11.3 不得修改的模块

- `fleetops/agents/fleetops/agent.py` 的 workflow 和恢复语义；
- `fleetops/agents/fleetops/nodes.py` 的推理与 Tool 循环；
- `fleetops/agent_runtime/**` 的 Runtime 合同；
- `fleetops/tools/**` 的 Tool schema、effect 和执行器；
- `fleetops/application/services/action_plan_service.py` 的审批/授权合同；
- SQLite migration 和既有 SessionStore 记录结构；
- Policy、credential、SSH host identity 的治理语义。

若实现过程中发现必须修改上述模块才能完成某项 UI 行为，应停止该项并移至第 15 节评估，不得以“仅为 UI”绕过边界。

## 12. 实施顺序与稳定检查点

以下是依赖顺序，不是功能拆分；最终交付必须全部完成。

1. 固化 `ConsoleViewState`、UiAction、状态优先级和 reducer 单元测试。
2. 建立 CommandRegistry，替换 slash `if/elif`，先消除未知命令提交模型的问题。
3. 建立 renderer 与主题 snapshot，完成欢迎、entry、Tool、decision 和纯文本降级。
4. 将 ProductEvent/RuntimeEvent sink 改为 action adapter，确保 Transcript 记录不退化。
5. 将 terminal 升级为单一 Application，接入 composer、active surface、footer、completion 和 resize。
6. 接入 TaskPlan/ActionPlan/UserInput 决定页和 Queue 视图。
7. 增加只读 replay contract，完成 `/resume`、`--resume`、`/history` 和退出 resume command。
8. 完成错误/summary/details、README、自动化测试和真实 smoke。

每一步必须保持非交互测试可运行；不得长期保留新旧两套 renderer 的 runtime feature flag。测试可以注入 plain renderer，但生产入口只有一条执行路径。

## 13. 测试规格

### 13.1 单元测试

新增或扩展：

| 测试文件 | 必测内容 |
|---|---|
| `tests/unit/console/test_view_model.py` | 所有 action 转移、状态优先级、幂等 terminal、delta key、decision blocker、replay 幂等 |
| `tests/unit/console/test_commands.py` | parser、aliases、usage、availability、unknown suggestion、未知 slash 不调用 submit |
| `tests/unit/console/test_renderers.py` | welcome、角色 entry、TaskPlan、ActionPlan、Tool family、error、summary、NO_COLOR golden |
| `tests/unit/console/test_terminal.py` | 多行、历史草稿、slash/file completion、resize、scroll follow、双 Esc、Ctrl+C、decision 键盘 |
| `tests/unit/console/test_console.py` | Product/Runtime event adapter、stream 无重复、Queue、退出/关闭语义、debug 同路径 |
| `tests/unit/sessions/test_persistent_session_service.py` | replay 过滤/排序/安全字段、resume 不写数据、pending decision 同时恢复 |

Renderer golden 至少覆盖宽度 `50、63、64、79、80、119、120、149、150`，高度 `12、16、24`，并验证任意一行可见宽度不超过终端列数。

### 13.2 prompt_toolkit 集成测试

使用 `create_pipe_input()` 和 `DummyOutput`，不得依赖人工键盘：

1. 启动后焦点位于 composer。
2. 输入中文、粘贴多行并提交，文本不丢失。
3. Run 活跃时提交第二条，Queue 显示 1，当前 Run 完成后按 FIFO 启动。
4. Tool preparing/running/completed 后 scrollback 只有一个 terminal Tool entry。
5. TaskPlan/ActionPlan 打开时普通 prompt 不会提交。
6. PageUp 后新 delta 不抢滚动位置，End 恢复 follow tail。
7. resize 不造成 composer、decision、status 重叠。
8. `NO_COLOR=1` 不含 ANSI color sequence。

### 13.3 E2E Fake 闭环

扩展 `tests/e2e/test_phase55_cli_experience.py`：

```text
welcome
  -> user question
  -> multiple assistant deltas
  -> TaskPlan decision
  -> approve
  -> Tool read
  -> ActionPlan decision
  -> approve
  -> Tool write terminal
  -> verification Tool terminal
  -> final answer + Change Ledger + turn summary
  -> follow-up question
  -> quit + exact resume command
  -> --resume replay + same pending/terminal state
```

断言必须检查 reducer state、Session/Run/ToolCall 事实和 plain snapshot，不能只检查 stdout 中存在某句话。

### 13.4 真实 Provider smoke

真实 smoke 使用临时 workspace，任务为读取 fixture、创建或修改临时目录内文件、运行无副作用验证；不得删除用户文件、修改系统配置或连接生产 SSH。

必须输出并校验以下 markers：

```text
SMOKE_PROVIDER_REQUEST request_id=<non-empty>
SMOKE_STREAM delta_count=<n>=2
SMOKE_TOOL_CALL call_id=<non-empty> name=<expected>
SMOKE_TOOL_TERMINAL call_id=<same> status=completed
SMOKE_RUN_TERMINAL run_id=<non-empty> status=completed
SMOKE_SESSION session_id=<non-empty> revision=<n>
SMOKE_VERIFICATION path=<temp-result> content_sha256=<expected>
SMOKE_RESULT PASS
```

判定规则：

- `SMOKE_RESULT PASS` 只有脚本内部逐项验证前述事实后才能打印。
- PowerShell wrapper 同时要求子进程 exit code 为 0、marker 每项恰好一次、call/run ID 前后一致、临时文件 hash 正确。
- 模型最终文字中出现 `PASS`、Tool 名或预期答案不能作为 marker。
- Fake 路径和真实 Provider 路径必须显式标注，真实 smoke 不得在 Provider 失败后回退 Fake 并返回 0。
- 所有 marker 由测试 harness 输出，模型和 Tool stdout 中的同名文本必须转义或加来源前缀。

### 13.5 回归命令

开发完成后至少执行：

```powershell
python -m pytest -m "not integration"
lint-imports
python -m compileall fleetops tests
.scriptssmoke_phase55_real_provider.ps1
```

真实 Provider 未配置时，前三项仍必须通过；第四项应明确 skip/fail 原因，不得记录为完整验收通过。

### 13.6 2026-08-11 实际使用问题闭环

本次针对“创建 `test01.md`”失败、审批重复提交、长消息显示不完整和运行中输入丢失完成以下加固：

- 非只读 Tool 在缺少匹配 TaskPlan 时返回可恢复的 `task_plan_revision_required`，不得因错误对象合同不合法退化为 `policy_evaluation_failed`；Reason 层随后只允许调用 `fleetops_present_plan`。
- TaskPlan 批准后写入强类型 `approved_plan` 执行状态；下一次模型请求只暴露与冻结步骤匹配的非只读 Tool。普通 Agent 循环保持 Provider 兼容的 `tool_choice=auto`，由 FleetOps 对返回结果强制校验必须包含 Tool Call；模型文字不得覆盖可信审批状态，也不得以“计划仍是 proposed”等文字提前结束执行。
- TaskPlan/ActionPlan 提交后立即关闭决定页并锁定重复输入；服务失败时恢复原决定页。界面明确显示 `←/→`、`Tab`、`Enter` 和鼠标点击操作提示。
- Assistant 长文本不再套用 Tool 输出截断；滚动位置与跟随尾部状态分离。运行中连续输入进入进程内 Queue，可在输入框上方查看，并可用 `/edit <n>`、`/drop <n>` 修改或取消。
- Tool 产品事件的 `completed`、`success`、`partial` 统一显示成功标记，`failed`、`denied`、`cancelled` 显示失败标记。
- 回归测试必须覆盖真实 `ToolRuntime + Session authorizer` 的缺计划路径、批准后 Tool 约束、Provider 违反 required Tool 响应、审批提交锁/失败恢复、鼠标选择、连续输入缓冲和长消息完整渲染。

OpenCode 的参考原则是：审批动作应挂起或锁定确定的执行状态，批准后继续执行，不能重新让模型从历史文案猜测授权状态。FleetOps 当前 TaskPlan 不包含完整 Tool 参数，因此本阶段采用一次性的强类型执行门，而不引入“恢复原 Tool 调用”的大规模重构；后续仅在 TaskPlan 合同能够冻结完整调用时再评估同调用挂起/恢复。

Provider 兼容性遵循 OpenCode 的另一条边界：普通 Agent Tool 循环不使用 `required` 强制模式，只有 Provider 明确支持的结构化输出场景才可启用；HTTP 400/422 等非瞬态拒绝不得重放，并以 `model_request_rejected` 暴露，而不是误报 `model_retry_exhausted`。

## 14. 完成定义与 Go/No-Go

### 14.1 完成定义

Phase 5.5.2 只有同时满足以下条件才完成：

1. 正常启动第一屏是响应式 FLEET 欢迎页，无 preflight/transcript/JSON 日志抢占。
2. 用户、Assistant、Tool、System、Error 在彩色和 `NO_COLOR` 下都能明确区分。
3. 流式回答首 delta 在 100ms 内进入 active entry，最终不重复打印完整回答。
4. 同一 ToolCall 运行中原位更新，scrollback 最终只产生一个 terminal entry。
5. TaskPlan、ActionPlan、UserInput 使用专用决定页，TaskPlan 不再显示原始 JSON。
6. CommandRegistry 同时驱动解析、help 和 completion；未知 slash 不创建 Run。
7. 多行、历史、slash completion、`@file`、Queue 查看/删除/编辑均通过自动测试。
8. footer 准确显示 READY/THINKING/TOOL/WAITING/CANCELLING/ERROR、queue、mode 和可用 model 信息。
9. `/quit`、`/close`、`/new` 语义与帮助一致；不再存在虚假的“返回主菜单”。
10. `/resume` 和 `--resume` 回放可见历史及等待页，不写新消息、不重复 entry。
11. 退出页给出可直接执行的 resume 命令和 transcript 路径。
12. 50 列到 150 列、12 行到 24 行没有重叠、越界或不可操作控件。
13. `--debug` 使用同一 reducer/renderer，只增加 details，不改变执行和审批语义。
14. Fake E2E、全量非集成测试、Import Linter、compileall 通过。
15. 真实 smoke 以 provider/delta/ToolCall/Run/verification 事实通过，不存在文本匹配假阳性。

### 14.2 No-Go 条件

出现任一情况不得合并：

- Console 根据文案猜测 Tool/Run terminal state；
- UI 按钮绕过 Session service 直接修改 plan/approval；
- Full-auto 在没有现有 authorization 时被 UI 自动批准写操作；
- 未知 slash 命令发送给模型；
- resume 直接访问 SQLite 实现类或创建第二套历史事实；
- ProductEvent、RuntimeEvent 和 Session result 各自直接渲染，绕过 reducer；
- 生产入口同时保留日志 REPL 和新 UI 两条行为路径；
- debug 打印 secret、隐藏 reasoning 或完整 credential；
- 为待评估能力预建无消费者接口；
- 真实 smoke 在 Provider/Tool 失败时回退 Fake 或仅匹配模型文本仍返回成功。

## 15. 待进一步评估，不纳入本阶段

以下能力需要新的主项目合同、持久化设计或终端技术决策，不能在本阶段以 UI 假实现：

| 能力 | 当前阻碍 | 后续需要评估的设计 |
|---|---|---|
| `Always allow` | 后端没有可复用、可撤销、带 scope/expiry 的 permission grant 合同 | Grant 生命周期、scope、撤销、审计和重放 |
| 结构化多选/多问题 | `UserInputRequest` 只有单一文本 question | Tool schema、Session 持久化、答案类型和恢复 |
| 运行中模型/variant 切换 | Session snapshot 固定 model，当前没有安全切换合同 | 每轮/每 Session 模型选择、能力校验、成本和恢复 |
| shell mode | 普通自然语言与直接 shell 的治理语义不同 | parser、effect classification、审批、审计、PTY |
| subagent tabs/background agent | 当前单 Session 单 active Run | 父子 Session、并发、取消、上下文和 UI ownership |
| 持久输入队列 | 当前 Queue 是进程内未提交意图 | event-sourced queue、编辑/撤销、重启恢复和幂等提交 |
| 可持久草稿、附件、MCP resource | 当前 Message/Prompt 没有相应 part 合同 | 内容寻址、权限、大小限制、redaction 和 Provider mapping |
| undo/redo/revert | 当前没有 workspace snapshot/change-set restore 合同 | Git/snapshot、冲突、Tool effect 和审计 |
| Session 标题自动生成/重命名 | SessionMetadata 没有 title 字段 | 标题来源、持久化、并发 revision 和隐私 |
| 完整 OpenTUI 等级原生 scrollback | prompt_toolkit 在超长历史、复杂 retained Markdown 或终端兼容上可能达不到 OpenCode 水平 | 先用本阶段性能测试量化；不达标再评估 Textual/OpenTUI/自有 renderer，不在主项目预埋抽象 |
| 鼠标、图片和富媒体 | 当前 CLI 产品边界是文本终端 | 终端协议、fallback、Artifact 安全和跨平台支持 |

## 16. 最终交付叙事

完成本阶段后，对外可以准确描述为：

> FleetOps 提供一个可交付的单用户 Agent CLI：启动即可看到当前环境并开始对话；用户、模型和 Tool 输出清晰分层；模型和 Tool 进度实时可见；计划、写操作和补充问题使用明确决定页；输入支持历史、补全、队列和取消；持久 Session 可以完整恢复；退出、失败和继续方式都有确定结果。所有体验改造复用现有 Agent、Runtime、Session 和安全治理事实，不建立第二套业务状态机。

## 17. 2026-08-11 TaskPlan 冻结调用恢复

本次修改以 OpenCode 的“挂起具体 ToolCall，批准后恢复同一调用”为准，取代 13.6 中审批后再次请求模型生成执行调用的临时设计：

- 写 Tool 缺少 TaskPlan 时保持权威 ToolCall 为 `pending`；`fleetops_present_plan` 在同一 SQLite 事务内将计划绑定到该调用的 `task_plan_id/revision`。
- 默认模式批准后由工作流入口直接把绑定调用送入 Tool 节点；全自动模式在计划记录后立即走同一路径。`call_id`、Tool 名和参数不重新生成。
- 删除审批后专用 Prompt、可信审批文字注入、Tool 筛选和 `approved_plan_execution_tool_required` 分支；模型只在执行完成后总结真实 Tool 结果。
- TaskPlan 退回讨论或拒绝时将绑定调用终结为 `interrupted`，防止 pending 孤儿；历史投影折叠已被最终结果替代的计划中间消息。
- ActionPlan 继续绑定同一个 Session-owned ToolCall，支持 TaskPlan Run、审批 Run 和副作用审批 Run 跨 Run 迁移。
- Agent/Workflow 版本升级为 `4.1.0`，Prompt 升级为 `fleetops-main-v7`；普通工作区文件变更在 TaskPlan 已展示精确范围时不要求模型额外申请副作用审批，治理策略仍可强制审批。

验证结果：全量测试 `302 passed, 5 skipped`，Import Linter `2 contracts kept`，`compileall` 通过；真实 `deepseek-v4-pro` smoke 中冻结调用跨两个 Run 保持同一 `call_id`，审批 Run 仅有一次用于最终总结的 LLM 调用，最终输出 `SMOKE_RESULT PASS`。

## 18. 阶段收口

截至 2026-08-11，本规格定义的 CLI 体验、决定页、输入队列、长内容渲染、Session 回放和 TaskPlan 冻结调用恢复已经完成，Phase 5.5.2 与 Phase 5.5 整体标记为已完成。

后续真实任务暴露出的 TaskPlan revision 所有权、结构化错误修复和复杂任务完成判定问题，不属于 CLI 局部体验缺陷，已转入 [Phase 6 通用智能工作流与复杂任务执行开发指南](../Phase%206%20通用智能工作流与复杂任务能力/PHASE6_GENERAL_AGENT_REASONING_AND_EXECUTION_GUIDE.md)。Phase 5.5.2 不再继续追加按场景修复。
