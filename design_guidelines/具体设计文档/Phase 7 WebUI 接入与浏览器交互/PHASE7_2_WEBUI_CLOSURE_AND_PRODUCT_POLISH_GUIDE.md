# Phase 7.2 WebUI 收口闭环与产品打磨开发指南

状态：已完成（2026-08-22；产品决策、实现与自动化验收已闭环）
文档日期：2026-08-21
前置阶段：Phase 7、Phase 7.1 已完成
参考基线：`D:\CodexWorkSpace\nanobot-main`，WebUI 同步基线 2026-08-21

## 1. 文档定位

Phase 7 已交付本机 WebUI 对话闭环，Phase 7.1 已恢复 nanobot 的主界面组件链并完成真实 Gateway、Electron、发行包和视觉尺寸门禁。产品试用确认当前版本整体可用。

Phase 7.2 不再重复建设聊天页面，而是负责三个收口目标：

1. 将 FleetOps 特有的审批、用户输入、PreparedAction、Change Ledger、Artifact 和强终态语义正确嵌入 nanobot 的成熟时间线。
2. 将仍由 FleetOps 自制的 Settings、移动侧栏和页面路由收回 nanobot 应用壳，未实现能力保留完整页面并明确占位。
3. 修正模型事实、模型切换边界和重复“模型思考中”等真实使用问题。

本阶段继续遵守以下原则：

- nanobot 已有的布局、组件、状态机、响应式和交互模式优先直接复用。
- nanobot 没有的 FleetOps 治理能力，只复用其展示骨架；业务事实必须来自 FleetOps SQLite、Session、Interaction、PreparedAction、Receipt、VerificationFact、Artifact 和 ProductEvent。
- 不用前端猜测补齐后端事实，不为占位控件伪造成功响应。
- 待产品决策项在本文件保留明确占位；拍板前不得先写实现倒逼产品接受。

## 2. nanobot 调研结论与事实纠偏

### 2.1 调研证据

| 问题 | nanobot 的真实实现 | FleetOps 结论 |
|---|---|---|
| Agent 运行中审批/用户输入 | nanobot 没有 FleetOps 这种运行中审批和结构化追问；WebUI 中的 approve 主要是 Channel pairing，不属于 Agent turn | 不能照搬成品业务组件；应复用 nanobot 的统一 turn/time-line 机制，自建 FleetOps interaction 展示单元 |
| 统一时间线 | `UIMessage` 使用 `turnId + turnPhase + turnSeq + activitySegmentId`；`normalizeActivityTimeline()` 将 reasoning、tool、file edit 和 answer 按真实顺序组合 | Interaction 必须成为同一投影中的正式时间线单元，不能固定悬浮在 Composer 上方 |
| Tool/Evidence/File | `ToolProgressEvent` 保存 arguments/result/error/files/embeds；`AgentActivityCluster`、`ActivityEvidencePreview`、`FileEditRow`、`DiffPair`、`FileReferenceChip` 负责折叠和详情 | PreparedAction、Change Ledger、Artifact 不另建视觉系统，适配成 activity details、file edit 和 evidence |
| 运行状态 | nanobot 以 `isStreaming` 驱动活动展开和计时；步骤状态是 pending/running/done/error；`turn_end` 关闭流式并写 latency | 复用其活动折叠、计时和完成后短暂停留；FleetOps 的 waiting/cancelling/cancelled/denied/interrupted/unknown 需做薄扩展 |
| Session 信息 | nanobot 的 `SessionInfoPopover` 实际展示 Session 标题和关联 Automations，不展示 usage/tool count | 复用按钮位置、Popover 尺寸与层级；内容改为 FleetOps 可证明的 Session/Run/usage/governance 事实 |
| Settings | nanobot 使用完整 `SettingsView + SettingsSidebar`，包含 Overview、Appearance、Models、Image、Voice、Browser、Channels、Apps、Automations、Skills、System、Security | FleetOps 应恢复同构页面壳；未支持分区使用 disabled/read-only 内容，不挂载 nanobot 业务 API |
| Provider 事实 | `SettingsPayload` 明确返回 agent.model、agent.provider、resolved_provider、model_presets 和 providers[].configured；ThreadShell 使用这些事实构建徽标 | FleetOps 必须由后端返回 provider/model registry 事实；不得再由模型名字猜 provider |
| 模型徽标 | nanobot 当前模型已配置时徽标不可点击；只有未配置时跳 Models；模型选择发生在 Settings 的 `ModelPresetPicker` 或 `/model [preset]` | “点击徽标原地展开切换”不是当前 nanobot 行为，若采用属于 FleetOps 产品增强；可复用 `ModelPresetPicker` 的下拉视觉和 model preset 合同 |
| 移动侧栏 | nanobot 使用 Radix `Sheet + SheetContent + Sidebar`，与桌面共享 Sidebar props；主题使用 `ThemeProvider/useTheme` | FleetOps 自制遮罩并非技术栈限制，而是 7.1 接入遗漏，应直接恢复上游壳 |
| 思考提示 | nanobot 不把每次 LLM started 持久化成“模型思考中”行；真实 provider reasoning 使用 reasoning_delta/reasoning_end，同一活动段合并展示 | FleetOps 反复显示“正在调用模型”是投影策略偏差，不是 Agent 真正重复执行 |

### 2.2 对前期判断的修正

1. `SessionInfoPopover` 可以复用，但“usage/duration/tool 数”是 FleetOps 适配内容，不是 nanobot 原组件自带能力。
2. nanobot 的模型徽标不是正常状态下的模型切换器。产品若坚持就地切换，应复用其 `ModelPresetPicker`，但切换语义必须由 FleetOps 后端先定义。
3. nanobot 没有 PreparedAction/Interaction，所以 7.2 的治理卡片属于 FleetOps 专属组件；其位置、折叠、状态和 evidence 交互仍应服从 nanobot 时间线。

## 3. 已冻结的产品与架构决定

以下内容已由产品反馈或上游事实确定，可以直接开发，不需要再次发散设计。

### 3.1 审批和用户输入进入统一历史时间线

目标形态：

```text
用户消息
  -> 思考/工具活动
  -> 审批请求（可展开计划）
  -> 用户决定：批准一次 / 本 Session 批准 / 拒绝
  -> 执行与验证活动
  -> 最终回答
```

实现规则：

1. 在 UI 投影合同中增加 `interaction` 类型和 `turnPhase=interaction`，保留 `turnId/run_id`、`turnSeq/sequence`。
2. `ThreadMessages` 在消息与 activity 之间按 sequence 渲染 `FleetOpsInteractionCard`；卡片不得固定放在 Composer 区域。
3. pending 卡片保持可操作；answered/approved/rejected/expired/cancelled 卡片转为只读历史，不消失。
4. 审批卡片默认突出但不过度抢占：沿用 Activity 卡片间距和圆角，pending 使用 warning 层级，approved 使用 success，rejected/expired 使用 neutral/error。
5. 审批内容至少显示：计划摘要、目标范围、Tool/操作类型、影响类型、是否可逆、验证方法、过期时间和短 hash；展开后显示 `ActionPreview.details` 中的安全计划详情。
6. 用户决定必须可见，例如“已批准一次”“已对本 Session 授权”“已拒绝”。
7. 用户输入卡片显示问题、选项和最终回答摘要；自由文本是否完整回放见第 9.2 节待决策项。
8. 刷新、断线恢复和实时路径必须投影为同一种卡片和同一顺序。

后端必须从 SQLite 读取所有 Interaction，而不是只返回 pending interaction。`InteractionRequest` 已持久化 status、response、created_at、decided_at 和 PreparedAction 绑定，7.2 只补安全历史投影，不创建第二事实源。

### 3.2 PreparedAction 展示

新增安全的 `PreparedActionView`，只投影用户可理解且允许展示的事实：

- `action_id`、短 `action_hash`、创建/过期时间；
- `tool_name`、`preview.kind/summary/details`；
- `resolved_targets`、workspace scope；
- `effect_class`、external side effect、reversible；
- Tool risk 的冻结快照；
- verification method、target refs、成功标准摘要；
- policy reason code 和是否允许 Session grant。

禁止直接向浏览器返回：未审查的 normalized arguments、credential/identity payload、完整 policy clauses、storage key、任意本地路径和原始执行快照。

当前 `PreparedAction` 没有保存 Tool risk；7.2 应在 PreparedAction 版本升级时冻结 risk，而不是历史回放时读取当前 Registry 后猜测。

### 3.3 Change Ledger 展示

不增加独立的“变更中心”页面。沿用 nanobot 文件活动路线：

- 本地文件变更映射为 `UIFileEdit`，复用 `FileEditRow + DiffPair`；
- 多文件变更显示文件数、增加/删除行数和可展开 diff；
- 远程写入、SFTP 和非文件副作用映射为普通 ActivityStep，显示 target、operation、effect status；
- VerificationFact 映射为紧随变更后的验证步骤，显示 passed/failed/unavailable 和 safe_summary；
- 实时 ActionProgress 与刷新后的 ChangeLedger 必须按 prepared_action_id/call_id 对齐，不重复生成两套条目。

### 3.4 Artifact 展示

Artifact 作为 Activity evidence，而不是普通聊天消息：

1. Tool activity 下显示 `FileReferenceChip/ActivityEvidencePreview` 风格的 Artifact chip。
2. chip 显示安全名称、media type、大小和“完整输出/证据”等来源说明，不显示 storage_key。
3. PUBLIC/SANITIZED 可以在同源鉴权接口读取；SENSITIVE 默认只显示锁定元数据，不返回内容。
4. 文本/图片是否在 7.2 内开启侧栏预览，见第 9.3 节待决策项；无论是否开启，引用本身必须进入实时和历史路径。

### 3.5 运行状态与终态

复用 nanobot 的 Activity header、计时、自动展开和完成后约 900ms 收拢行为，建立一个单一 FleetOps 状态映射：

| FleetOps 状态 | 用户显示 | nanobot 视觉语义 |
|---|---|---|
| running/model/tool | 思考中 / 处理中 | active + sheen + elapsed |
| waiting_user_input | 等待你的输入 | warning，Interaction 保持展开 |
| waiting_approval | 等待审批 | warning，审批卡保持展开 |
| cancelling | 正在停止… | active/neutral，停止按钮禁用防重复 |
| succeeded/completed | 已完成 | success，短暂停留后收拢 |
| failed/denied/rejected | 失败 / 已拒绝 | error 或 neutral，显示安全原因 |
| cancelled | 已取消 | neutral |
| interrupted | 已中断 | warning，提示可恢复或重试 |
| unknown | 结果未知，需要人工确认 | warning，不得显示成功 |

`terminalStatus` 不再只是 hook 内部字段，必须进入 Thread/Activity 可见状态和历史 replay。Sidebar 的 running dot、Composer stop/send、Interaction 和 Activity header 都使用同一映射表。

### 3.6 Session 信息入口

复用 nanobot `ThreadHeader.sessionInfoAction -> SessionInfoPopover` 的位置、按钮和 Popover 外观，改为 FleetOps 内容：

- Session 标题、ID、环境、模型/provider；
- 状态、模式、创建/更新时间；
- Workspace 和机器范围；
- Run 数、LLM 调用数、Tool 调用数；
- input/output/cached tokens、usage 是否完整；
- LLM/Tool 累计耗时、最近一次 Run 耗时；
- Artifact 数量、存储占用；
- 当前是否有 pending approval/user input；
- SSH host key 未验证等安全提示。

所有字段从现有 Session/Run/usage/storage API 投影；缺失值显示“暂无数据”，不得估算为确定事实。

### 3.7 Settings 和应用壳完整复原

1. FleetOps 主壳改为复用 nanobot `App/Shell` 的路由组织、`ThemeProvider/useTheme`、桌面 sidebar flow、移动 `Sheet`、Settings 覆盖层和 hash 路由。
2. `FleetOpsApp` 只保留 FleetOps store、adapter、capability 和路由装配，不再实现 `FleetOpsUtilityView`、移动遮罩或独立主题状态。
3. 复用 `SettingsView + SettingsSidebar` 的分区、间距、标题、卡片和响应式结构。
4. 各分区首版状态：

| 分区 | 7.2 行为 |
|---|---|
| Overview | 显示 FleetOps 真实运行事实、usage 和安全状态 |
| Appearance | 主题、密度和本地展示偏好可用 |
| Models | 页面完整复刻；模型切换行为等待第 9.1 节决策 |
| Image / Voice / Browser / Channels | 页面壳和控件完整；capability=false 时整体只读，显示“当前版本未接入” |
| Apps / Automations / Skills | 保留 nanobot 导航和页面布局；不调用 nanobot API，使用 FleetOps capability/空状态 |
| System | 显示 Gateway、环境、版本、数据根、运行状态；不提供未经定义的重启写操作 |
| Security | 显示本机访问范围、Workspace/机器范围、Policy 和 SSH host key 风险 |

5. disabled 占位必须保留 tooltip/说明，不能用空白页或一段统一文本代替完整信息架构。

### 3.8 移动侧栏和主题

这是确定的漏接，不是技术限制：

- 删除 FleetOps 自制 fixed overlay；使用 `Sheet + SheetContent + Sidebar`；
- 桌面、移动共用同一组 Sidebar props 和 capability；
- 使用 `ThemeProvider/useTheme`，保留当前 `fleetops-webui.theme` 的一次性迁移；
- 复用 nanobot hash route 和返回聊天行为；
- 390×844 必须覆盖打开侧栏、设置分区、Interaction 卡片和 SessionInfoPopover，而不只测关闭状态。

### 3.9 重复“模型思考中”修正

代码和真实 trace 证明，同一 Agent Run 在 Tool 前后会有多次合法 `LLM_STARTED`。当前投影为每次事件创建新的 trace，导致用户看到两个或多个“正在调用模型”；这是展示重复，不是模型被异常调用两次。

按 nanobot 路线修正：

1. `LLM_STARTED` 只更新当前 activity phase，不创建永久 trace row。
2. 相同 Run/模型阶段的占位按 `run_id + model iteration` 更新；没有正文时只显示一个 shimmer/elapsed header。
3. 将 provider 明确暴露的 `reasoning_delta/reasoning_end` 投影为 nanobot reasoning block；不得把隐藏思维链或普通进度文案伪装成 reasoning。
4. Tool activity 到来时结束当前 reasoning segment；Tool 完成后的下一次模型调用新建下一个 reasoning segment，保持 `Thought -> Tool -> Thought -> Answer` 顺序。
5. 没有 provider reasoning 时只显示“思考中/处理中”状态，不堆叠“正在调用模型”明细。
6. 增加多 LLM iteration 回归测试，确保两个合法 `LLM_STARTED` 不生成两个相同灰色提示。

## 4. 目标前端架构

```text
FleetOpsApp（薄装配）
  +-- nanobot Shell / route / ThemeProvider
  +-- nanobot desktop Sidebar flow / mobile Sheet
  +-- nanobot SettingsView / SettingsSidebar
  +-- FleetOps API + WebSocket + capability adapter
  +-- FleetOps Session store
  +-- FleetOps canonical timeline projection
        +-- message
        +-- reasoning/activity
        +-- interaction
        +-- prepared action / execution / verification
        +-- artifact evidence
        +-- answer / terminal outcome
```

视觉组件不得直接解析 FleetOps 原始 WS frame；实时和历史都先进入同一个纯投影层。

## 5. 后端最小合同

### 5.1 Thread timeline

`GET /api/sessions/{id}/webui-thread` 补充：

- 所有 Interaction 的安全历史投影；
- Interaction 对应的 PreparedActionView；
- ToolCall 的 ChangeLedger/Receipt/VerificationFact 摘要；
- Artifact 安全 metadata/ref；
- Run terminal status、started/completed、duration；
- 可稳定排序的 sequence/occurred_at。

### 5.2 Provider/model facts

在模型切换方案未拍板前，bootstrap/settings 至少先返回当前事实：

```json
{
  "current_model": {
    "model_id": "...",
    "provider_id": "...",
    "provider_label": "..."
  },
  "model_selection": {
    "supported": false,
    "scope": "none",
    "profiles": []
  }
}
```

provider_id 必须来自配置/注册表，不从 model_id 猜测；credential 只保留在服务端。

### 5.3 Artifact 同源接口

如第 9.3 节决定开启内容访问，接口必须同时校验 WebUI token、Session 所有权、Artifact ID、redaction_class、MIME 和大小，并设置安全的 Content-Type/Disposition；禁止暴露 storage_key 或接受任意路径。

## 6. 分批开发动作

### 7.2-A：恢复 nanobot Shell、Settings 和移动 Sheet

验收：桌面/移动/Settings DOM 来自上游组件；删除 `FleetOpsUtilityView` 和自制移动遮罩。

### 7.2-B：Interaction 历史与 PreparedActionView

验收：pending 可操作、终态只读；刷新前后计划、决定和顺序一致。

### 7.2-C：Change Ledger、Verification 和 Artifact evidence

验收：实时/历史不重复；文件 diff、远程步骤、验证事实和 Artifact 引用来自权威记录。

### 7.2-D：运行状态和重复思考提示

验收：多次 LLM iteration 只显示正确阶段；所有 FleetOps 强终态可见且不误报成功。

### 7.2-E：SessionInfoPopover

验收：显示真实 Session/Run/usage/storage/governance 信息，移动端不溢出。

### 7.2-F：Provider 事实和模型选择

此批次先实现 provider/model 真实只读投影；切换行为按第 9.1 节拍板结果补齐。

### 7.2-G：测试、视觉和发行收口

验收：unit、lint、build、mock E2E、真实 Gateway E2E、Electron、wheel、upstream sync 全绿；增加同 fixtures 的 nanobot reference golden 和 browser/Electron 同内容对比。

## 7. 关键测试场景

1. 审批请求实时出现，显示安全计划；批准一次后卡片转为只读历史。
2. 本 Session 批准、拒绝、过期、取消均有正确终态。
3. 用户输入问题和回答刷新后仍在原顺序位置。
4. Tool 前后两次 LLM 调用不产生重复“正在调用模型”。
5. provider reasoning 按 Thought -> Tool -> Thought -> Answer 排列；无 reasoning 时不伪造内容。
6. PreparedAction hash/revision 与实际执行 Receipt/VerificationFact 一致。
7. Change Ledger 实时和历史的文件数、行数、diff、验证结果一致。
8. PUBLIC/SANITIZED/SENSITIVE Artifact 分别遵守访问规则。
9. SessionInfoPopover 的 usage/tool count 与 SQLite 一致。
10. Settings 全分区存在，unsupported 控件不发请求。
11. 390×844 打开移动 Sheet、Settings、审批卡和 Session 信息无溢出。
12. 两个 Session 并发时 Interaction、terminal status、model 信息不串线。

## 8. 完成定义

Phase 7.2 完成必须同时满足：

- Interaction、PreparedAction、执行、验证和回答形成可恢复的统一历史时间线。
- PreparedAction/Change Ledger/Artifact 只展示安全、权威事实，不建立第二事实源。
- running/waiting/cancelling/terminal 全部可见，unknown/interrupted 不误报成功。
- SessionInfoPopover 显示已约定的真实信息。
- Settings、移动 Sheet、主题和路由恢复 nanobot 同构壳，unsupported 页面完整占位。
- provider/model 徽标不再猜测；模型选择按产品拍板的作用域实现。
- 重复“模型思考中”消失，provider reasoning 与普通进度严格区分。
- reference golden、真实 Gateway、Electron、发行包和上游同步门禁全绿。

## 9. 待产品拍板项

以下项目已于 2026-08-21 完成产品拍板，作为正式开发合同执行。

### 9.1 模型切换作用域（已拍板）

现状事实：

- 生产只构建一个 `LLMClient`；`LLMSettings` 只有一组 model/api_key/base_url。
- `.env` 的 `FLEETOPS_EVAL_SECONDARY_*` 是评测配置，不是 WebUI 可选生产 provider。
- Session 和 Run 固定 `model_id`，Runtime 会拒绝与当前 client 不一致的 RunSpec。
- nanobot 有 model preset/Provider registry 和运行时更新能力，但其 Composer 徽标本身不负责已配置模型的切换。

候选路线：

| 路线 | 语义 | 优点 | 代价/风险 |
|---|---|---|---|
| A. nanobot 式全局 active preset | 切换后整个实例的新调用使用新模型 | 最接近 nanobot，改动较小 | 现有 FleetOps Session 固定 model_id，需要定义旧 Session 恢复/迁移；切换影响其他 Session |
| B. Session 级 model profile | 新建 Session 选择，空闲 Session 可切；活跃 Run 禁止切换或下一 Run 生效 | 符合 Composer 就地下拉直觉，多 Session 不互相影响 | 需要正式 ModelRegistry、ClientRouter、Session revision 和 credential 隔离，改动最大 |
| C. 仅新建 Session 时选择 | Composer hero 可选；已有 Session 徽标只读 | 边界清晰，避免中途变更模型 | 不满足在现有会话中随时切换的直觉 |

产品决定：采用 B，建立正式 ModelRegistry、ClientRouter 和 Session 级 model profile。点击 Composer 模型徽标原地展开复用 nanobot `ModelPresetPicker` 视觉的候选栏。活跃 Run 和等待 Interaction 时禁止切换；空闲的既有 Session 允许切换，增加 Session revision，新模型从下一 Run 生效。新建 Session 使用用户在 hero Composer 选择的模型，未选择时使用默认 profile。

实现说明：生产配置优先读取 `FLEETOPS_SECONDARY_LLM_*`；已有 `FLEETOPS_EVAL_SECONDARY_LLM_*` 保留兼容回退。两组配置在服务端构建 ModelRegistry 和独立 LLM client，浏览器只接收 profile/model/provider 的安全元数据。

### 9.2 用户自由文本回答的历史展示（已拍板）

候选路线：

- A. 完整显示经过现有 redaction 的回答；最符合可追溯历史。
- B. 默认显示“已回答”，点击后展开脱敏回答；更稳妥。
- C. 只显示结构化 choice，开放文本永不回显；最保守但历史信息不足。

产品决定：采用 B。选择题直接显示具体选项；开放文本默认显示“已回答”，点击后展开经过 FleetOps redaction 的回答。历史接口不得返回未脱敏的自由文本副本。

### 9.3 Artifact 交互深度（已拍板）

候选路线：

- A. 7.2 只显示 metadata chip，不可打开。
- B. 文本/图片在 nanobot FilePreviewPanel 中同源预览，其他类型下载。
- C. 所有类型仅下载，不做预览。

产品决定：采用 B。PUBLIC/SANITIZED 文本和图片使用 nanobot 同构的侧栏预览，其他类型下载；SENSITIVE 只显示锁定 metadata，不向浏览器返回内容。

## 10. 完成记录

Phase 7.2 已完成以下闭环：

- Interaction、PreparedAction、用户决定和脱敏自由文本进入统一历史时间线；
- Change Ledger、文件 diff、VerificationFact 和 Artifact evidence 复用 nanobot Activity 组件；
- PUBLIC/SANITIZED Artifact 使用同源鉴权预览/下载，SENSITIVE 只显示锁定引用；
- provider reasoning 使用 reasoning_delta/reasoning_end，重复 LLM_STARTED 不再生成灰色历史行；
- Run 完成、失败、取消、中断和 unknown 使用统一终态行；
- SessionInfoPopover 显示 Session、Run、usage、storage、scope 和 pending interaction；
- Session 配置遇到 stale revision 时先刷新后端事实并最多重试一次，且迟到的旧 REST 快照不能覆盖较新的 WebSocket revision；消息、审批和外部操作不进入自动重试；
- SessionInfoPopover 的打开状态由页面壳持有，后台 Session 列表/线程刷新不会再使已打开的信息面板意外关闭；
- Settings、ThemeProvider、移动 Sheet 和路由恢复 nanobot 同构壳，未支持分区完整只读占位；
- 两个服务端模型 profile 可在新 Session 和空闲既有 Session 中切换，活跃 Run/Interaction 禁止切换；
- nanobot 同步基线锁定 155 个上游文件和 19 个登记适配点；浏览器三尺寸和 Electron 快照更新并通过。

最终门禁：Python unit `300 passed`、contract `66 passed`、Python E2E `10 passed`、前端 unit `580 passed`、mock Playwright `5 passed`、真实 Gateway/Electron Playwright `5 passed`、关键真实 Gateway 场景连续运行 `3 passed`、wheel `1 passed`；lint、build、Import Linter 和 nanobot sync 全部通过。
