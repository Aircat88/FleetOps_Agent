# Phase 7.1 WebUI 完整性纠偏与 nanobot 复用开发指南

状态：已完成（2026-08-22；实现、真实 Gateway/Electron E2E 与验收闭环完成）
文档日期：2026-08-21  
适用基线：FleetOps `91fc4e9`；参考目录 `D:\CodexWorkSpace\nanobot-main\webui`  
上游文档：[PHASE7_WEBUI_IMPLEMENTATION_GUIDE.md](./PHASE7_WEBUI_IMPLEMENTATION_GUIDE.md)

> 本文是 Phase 7 的第二步开发动作，不是对原文中“Batch 7.1：Gateway 和 Bootstrap”的重命名。为避免混淆，本文内部使用 `7.1-A` 至 `7.1-H` 表示本轮纠偏批次。

> 完成说明：本文第 2～3 节记录的是开发前基线审计，不代表完成后的现状。7.1 已完成 nanobot 主组件链恢复、统一消息投影、能力开关、真实 Gateway/Electron E2E、发行包和上游同步门禁；经产品试用确认已整体可用。审批历史、治理详情、运行终态、Session 信息、Settings 完整壳、模型事实/切换和体验细节不再回改本文，统一由 [Phase 7.2](./PHASE7_2_WEBUI_CLOSURE_AND_PRODUCT_POLISH_GUIDE.md) 收口。

## 1. 文档目的

本文完成三件事：

1. 对照 Phase 7 文档、当前代码和现有测试，判断第一步开发是否真正完成。
2. 重新审阅 nanobot WebUI，识别当前已复制但未接入、可以直接复用、必须薄适配和禁止复制的部分。
3. 将遗漏项、原文未细化项和当前实现偏差转成可直接执行、可验收的 Phase 7.1 开发动作。

本文坚持以下原则：

- **前端复用优先**：nanobot 已有成熟 UI 时，不重新写同类布局、组件、状态交互或 CSS。
- **适配集中在边界**：FleetOps 差异只进入协议适配、事实投影和少量能力开关，不扩散到视觉组件。
- **后端事实不迁移**：Session、Run、ToolCall、Interaction、Artifact、Audit 和 SQLite 继续由 FleetOps 拥有。
- **不伪造能力**：没有 FleetOps 合同的按钮可以保留并明确禁用，但不能静默丢弃数据、调用 nanobot API 或显示假成功。
- **不借纠偏扩张产品范围**：先恢复 nanobot 基线和 Phase 7 已承诺能力，再评估真正的模型切换、附件上传、语音等新增业务合同。

## 2. 审计结论

### 2.1 总结

**Phase 7 目前不能判定为完成。**

当前实现已经具备可运行的本机 Gateway 和基本对话闭环：浏览器可建立连接、创建 Session、发送文本、接收流式回答，并处理取消、审批、用户输入和执行范围。后端方向基本正确。

主要问题在前端：仓库虽然复制了 nanobot WebUI，生产入口却没有使用 nanobot 的主界面链路，而是进入新写的 `FleetOpsApp.tsx`。因此大量成熟组件只是“存在于源码和测试中”，没有进入用户实际看到的页面。

当前静态对比结果：

| 项目 | 结果 |
|---|---:|
| nanobot `webui/src` 文件数 | 155 |
| FleetOps 与 nanobot 同路径且内容完全相同 | 149 |
| FleetOps 额外适配/测试文件 | 7 |
| 当前生产入口 | `main.tsx -> FleetOpsApp.tsx` |
| 未被生产入口使用的 nanobot 主入口 | `App.tsx` |
| 当前自制页面规模 | `FleetOpsApp.tsx` 378 行 |

这说明问题不是“没有复制到文件”，而是**复制后的成熟实现被旁路了**。当前输入框、侧栏、消息区、活动时间线和设置页是简化重写版本，所以自然缺少 nanobot 已有的附件按钮、模型徽标、拖放/粘贴、Slash 菜单、运行计时、消息内活动编排、历史窗口和响应式细节。

### 2.2 当前门禁实测

2026-08-21 在当前工作区得到以下结果：

| 门禁 | 结果 | 结论 |
|---|---|---|
| `.venv\Scripts\python.exe -m pytest tests\unit\webui -q` | 12 passed | Gateway 单元/协议基线通过 |
| `npm.cmd run lint` | 通过 | 当前前端 lint 通过 |
| `npm.cmd test -- --reporter=dot` | 570 passed，1 failed | nanobot 原有 `ThreadShell` 文件预览测试未全绿 |
| `npm.cmd run test:e2e` | 前 3 项通过，第 4 项截图失败 | mock E2E 的 `1280x800` 截图有 218 像素差异；相对时间使快照不稳定 |
| 真实浏览器 + 真实 Gateway + FakeLLM E2E | 不存在 | 当前 Playwright 拦截 REST/WS 并模拟 Gateway，不能证明真实链路闭环 |
| 浏览器与 Electron 同内容截图 | 不存在 | 桌面一致性尚未验收 |

因此，“页面能打开、能对话”和“Phase 7 完成”必须分开判断。

## 3. Phase 7 要求逐项核对

状态定义：

- **完成**：代码进入生产路径，并有与风险相称的自动化证据。
- **部分完成**：存在实现或测试，但交互、事实一致性、生产接入或门禁不完整。
- **未完成**：生产路径缺失，或只有未接入的复制代码/占位文件。

### 3.1 核心闭环

| Phase 7 要求 | 当前证据 | 状态 | 7.1 动作 |
|---|---|---|---|
| 新建空 Session | `new_chat -> create_session` | 完成 | 保留现有 Gateway 合同 |
| 历史会话列表 | `GET /api/sessions` 和自制 Sidebar | 部分完成 | 接入 nanobot `Sidebar/ChatList`；补显示投影和稳定排序测试 |
| attach 与刷新恢复 | WS `attach` 返回 `thread_payload` | 部分完成 | 使用 nanobot 历史窗口；`turn_end` 后用事实源校准临时消息 |
| 文本发送 | `message` 帧和 `submit_message` | 完成 | 只改前端调用入口，不改业务入口 |
| 流式回答 | `TextDelta -> delta` | 部分完成 | 改用 nanobot 流式消息合并和滚动行为 |
| Markdown/代码 | 当前只接入 `MarkdownText` | 部分完成 | 复用 `MessageBubble`、Markdown renderer、CodeBlock 全链路 |
| 工具活动 | 当前自制 `ActivityCluster` | 部分完成 | 用 `AgentActivityCluster` 与 activity 子组件替换，按 Run/sequence 插入消息流 |
| 运行状态 | `running` 布尔值和简单文案 | 部分完成 | 映射 running/waiting/cancelling/failed/unknown/interrupted；接入运行计时 |
| 取消 | `stop -> cancel_run` | 完成 | 复用 Composer stop 按钮并校验最终 `turn_end` |
| 审批一次 | interaction response | 完成 | 保持 PreparedAction hash/revision；视觉放入统一时间线 |
| Session 级批准 | `approve_for_session` | 完成 | 增加真实 E2E 和审计一致性断言 |
| 用户输入 | `fleetops_input` | 完成 | 复用 nanobot 交互容器样式，保留 FleetOps schema |
| Workspace | 可输入路径 | 部分完成 | 复用 `WorkspaceControls` 的外观；使用 FleetOps 路径/范围语义 |
| 机器范围 | checkbox 列表 | 部分完成 | 保留 FleetOps 专属字段，嵌入 nanobot 控件布局 |
| 错误与重连 | 指数退避和错误条 | 部分完成 | 复用 `StreamErrorNotice/ConnectionBadge`；增加 token 续期与真实断线测试 |
| 多 Session 隔离 | EventHub 隔离；前端多数事件过滤 | 部分完成 | 修正 `session_updated` 对非活动会话影响全局 running 状态的问题；真实双会话测试 |

### 3.2 治理、事实和展示

| 要求 | 当前情况 | 状态 | 7.1 动作 |
|---|---|---|---|
| Tool 终态与历史一致 | 历史有 tool replay，实时 activity 独立存放 | 部分完成 | 实时与历史统一投影为同一种 `UIMessage`，禁止两套渲染模型 |
| PreparedAction 同一事实 | 审批响应携带 hash | 部分完成 | UI 显示目标、风险、验证状态并用合同测试锁定字段 |
| Change Ledger | 无正式展示 | 未完成 | 用已有安全 payload/Tool 终态投影到可展开活动详情；不新建第二事实表 |
| Artifact 引用 | 前端生产路径未展示 | 未完成 | 先接入引用 chip；预览未支持时明确禁用 |
| usage/duration/tool 数 | settings/usage API 存在，生产页面基本未使用 | 部分完成 | 复用 `SessionInfoPopover`，只显示 FleetOps 可证明字段 |
| unknown/interrupted | 简单颜色判断，未覆盖完整运行终态 | 部分完成 | 建立单一状态映射表和回归测试 |
| 安全提示 | Settings 有 SSH host key 提示 | 部分完成 | 保留并移入 nanobot 设置壳；不要硬编码成永远 false/true 的假事实 |

### 3.3 页面、输入框和占位能力

| 要求/参考能力 | 当前生产页面 | 状态 | 7.1 处理 |
|---|---|---|---|
| nanobot 输入框形态 | 自制 textarea + 发送/停止 | 未完成 | 直接使用 `ThreadComposer` |
| 添加文件按钮 | 无 | 未完成 | 必须恢复 `+` 按钮位置与样式；按能力合同禁用或启用 |
| 粘贴/拖放附件 | 复制代码存在但未接入 | 未完成 | 复用 `useAttachedImages`、`useClipboardAndDrop` 和 worker；只有后端支持时启用 |
| 当前模型徽标 | 无 | 未完成 | 从 bootstrap/settings 显示当前模型和 provider；不得伪装成已支持切换 |
| 模型选择 | FleetOps 运行时只有单一 LLM，无切换合同 | 未完成且原 Phase 7 明确为占位 | 7.1 先提供只读模型入口；真实选择必须另行满足第 8.3 节前置条件 |
| Workspace 控件 | 在 Header 自制弹层 | 部分完成 | 复用 Composer 中 `WorkspaceControls` 视觉，扩展 FleetOps 机器范围 |
| 语音按钮 | 无；后端无转写合同 | 符合原范围但占位不完整 | 保留位置或在设置中明确 unsupported；不发送无效帧 |
| Slash Commands | `/api/commands` 仅有基础清单，Composer 未接入 | 未完成 | 适配成 nanobot `SlashCommand`；只暴露真正可执行命令 |
| 运行中 guidance queue | 复制实现存在但未接入 | 未完成 | 在不改变 Session 语义前提下复用；若不支持则能力开关关闭 |
| 文件预览/Diff/Fork | 复制组件存在，生产入口未接入 | 占位不完整 | 保留可见入口或明确 unsupported；不得调用任意本地路径 |
| Apps/Automations/Skills | 只有统一自制占位页 | 部分完成 | 复用 nanobot 导航和页面壳，禁用内部操作和网络请求 |
| Provider/Channels/Browser/Image/Voice/MCP | Settings 中只有文本列表 | 部分完成 | 复用 Settings 分区导航与只读壳，不挂载 nanobot 配置业务 |
| 会话搜索/重命名/删除确认 | 搜索为侧栏输入，删除用 `window.confirm`，复制对话框未使用 | 部分完成 | 复用 `SessionSearchDialog/DeleteConfirm/RenameChatDialog`；无合同项禁用 |

### 3.4 视觉、桌面和发行

| 要求 | 当前情况 | 状态 | 7.1 动作 |
|---|---|---|---|
| 严格使用 nanobot 布局/间距/动效 | 自制 `FleetOpsApp` 重新实现 | 未完成 | 删除生产路径中的重复视觉实现，恢复上游组件组合 |
| 同一 React/CSS 供浏览器和桌面 | Electron dev 加载 Vite | 部分完成 | 保留；增加生产 dist 模式和同尺寸截图 |
| 固定字体/图标/资源 | 图标本地；字体仍依赖 system-ui | 未完成 | 将选定字体作为本地资源打包，禁止页面运行时依赖 CDN |
| 1280x800、1440x900、390x844 截图 | 有快照但当前失败 | 部分完成 | 冻结时钟/数据，先与 nanobot golden 对比，再更新 FleetOps baseline |
| 生产 dist 进入 Python 包 | package-data 已声明，dist 被 gitignore | 部分完成 | 增加可重复构建和 wheel 内容测试，不能依赖开发机残留 dist |
| `fleetops-console webui` | 已实现且监听 127.0.0.1 | 完成 | 保留并补生产静态资源缺失错误测试 |

## 4. 根因与纠偏原则

### 4.1 根因

当前生产路径是：

```text
main.tsx
  -> FleetOpsApp.tsx
      -> 本地 Sidebar/Header/ChatView/Composer/ActivityCluster/SettingsView
      -> useFleetOps.ts
      -> FleetOps Gateway
```

nanobot 成熟路径是：

```text
App.tsx
  -> Sidebar + ChatList + dialogs
  -> ThreadShell
      -> ThreadHeader
      -> ThreadViewport
          -> ThreadMessages -> MessageBubble -> AgentActivityCluster
          -> ThreadComposer
  -> protocol/client/hooks
```

当前实现只复用了零散基础组件和 `MarkdownText`，没有复用真正决定体验的第二条链路。Phase 7 原文虽列出了参考文件，但没有把“生产入口必须使用哪些组件”和“禁止在 `FleetOpsApp` 内重写哪些组件”写成验收门禁，导致开发结果满足了功能演示，却偏离了复用原则。

### 4.2 纠偏后的代码边界

保留：

- `fleetops/webui/*` 当前 Gateway、安全、投影和 WS 协议方向。
- `webui/src/fleetops/api.ts`、`types.ts`、`useFleetOps.ts` 作为 FleetOps 边界，但需要拆分职责并增强映射。
- nanobot 已复制的视觉组件、hooks、CSS、i18n 和测试。

替换或收缩：

- `FleetOpsApp.tsx` 只做路由、能力装配和组件组合，不再定义 Composer、Sidebar、消息气泡、活动列表、设置视觉等替代实现。
- `useFleetOps.ts` 不再维护 `messages[] + activities[]` 两套无法排序的 UI 状态；改为按 Session/Run 投影统一 `UIMessage[]`。

禁止：

- 复制 nanobot Python Gateway、SessionManager、Channel、Provider 或设置持久化代码。
- 为了让复制的页面“看起来能用”而伪造 provider、model preset、channel 或 attachment 成功响应。
- 重新写另一套 CSS 去模仿 `ThreadComposer`、`ThreadViewport`、`Sidebar` 或活动时间线。
- 在前端直接访问 SQLite、Artifact 私有路径或任意本地文件。
- 为浏览器和 Electron 分叉页面或主题。

## 5. nanobot 新参考点与复用分类

### 5.1 可直接复用，原则上保持上游结构

| 能力 | nanobot 文件 | 复用要求 |
|---|---|---|
| 输入框完整体验 | `components/thread/ThreadComposer.tsx` | 保留布局、附件 chip、模型徽标、send/stop、run strip、队列、响应式和动效 |
| 粘贴和拖放 | `hooks/useAttachedImages.ts`、`useClipboardAndDrop.ts`、`workers/imageEncode.worker.ts` | 保留 MIME/大小前端校验；由 capability 决定是否启用 |
| 消息滚动和历史窗口 | `ThreadViewport.tsx`、`PromptRail.tsx`、`PromptNavigator.tsx` | 保留软键盘、自动滚动、读取历史时不抢滚动和 prepend 定位 |
| 消息显示 | `ThreadMessages.tsx`、`MessageBubble.tsx` | FleetOps 只提供 `UIMessage` 投影 |
| 工具/推理活动 | `AgentActivityCluster.tsx`、`components/thread/activity/*`、`lib/activity-timeline.ts` | 复用折叠、分组、终态和详情布局 |
| Markdown/代码/Diff | `MarkdownText*`、`CodeBlock.tsx`、`DiffPair.tsx` | 保留现有 lazy rendering、copy 和 syntax highlight |
| 侧栏与会话列表 | `Sidebar.tsx`、`ChatList.tsx` | 通过 props 注入 FleetOps 会话；无合同的菜单项必须禁用 |
| 通用对话框 | `SessionSearchDialog.tsx`、`DeleteConfirm.tsx`、`RenameChatDialog.tsx` | 有真实后端动作时启用，否则保持禁用/隐藏动作 |
| 连接/错误/主题 | `ConnectionBadge.tsx`、`StreamErrorNotice.tsx`、`useTheme.ts` | 用 FleetOps 连接状态驱动，不另写样式 |
| 基础 UI 和主题 | `components/ui/*`、`globals.css`、Tailwind 配置 | 不按个人偏好重做 tokens、圆角、间距和颜色 |

### 5.2 薄适配后复用

| 能力 | 参考文件 | FleetOps 适配点 |
|---|---|---|
| 应用壳 | `App.tsx` | 复用布局/路由组织，不照搬认证、Channels、Provider 调用 |
| 对话壳 | `ThreadShell.tsx` | 将 ClientProvider/useNanobotStream 依赖替换为 FleetOps adapter props 或兼容 facade |
| 流式状态 | `useNanobotStream.ts` | 复用纯 UI reducer/合并算法；帧解析在 FleetOps adapter 完成 |
| 会话状态 | `useSessions.ts` | 映射 `session_id/revision/status/page`；继续以 FleetOps API 为事实源 |
| Workspace | `WorkspaceControls.tsx` | `project_path/access_mode` 映射为 FleetOps workspace/mode，并保留 machine scope 扩展 |
| Settings | `SettingsView.tsx` | 复用导航和页面壳；只挂载 FleetOps Overview 和 supported=false 分区 |
| Session 信息 | `SessionInfoPopover.tsx` | 只传 usage、duration、tool count 等已存在事实 |
| 文件引用 | `FileReferenceChip.tsx`、`FilePreviewAvailabilityContext.tsx` | Artifact ref 可启用；本地预览必须等路径安全合同 |

### 5.3 只参考设计，不复制业务代码

| nanobot 文件 | 可参考内容 | 不得复制内容 |
|---|---|---|
| `nanobot/webui/attachment_ingress.py` | MIME 白名单、数量/单文件/总大小、失败回滚 | nanobot media 目录和 Session 消息语义 |
| `nanobot/webui/file_preview.py` | workspace 范围解析、大小限制、二进制拒绝、语言映射 | 绕过 FleetOps Artifact/Workspace 边界的文件读取 |
| `nanobot/webui/session_list_index.py` | 可重建列表投影、title/preview 思路 | 第二个持久化会话事实源 |
| `nanobot/webui/ws_http.py`、`gateway_services.py` | 帧限额、连接生命周期、能力 bootstrap | nanobot Gateway/Agent Loop/SessionManager |
| `nanobot/webui/settings_api.py` | supported capability 和模型配置 UX | Provider 密钥存储、模型切换和配置持久化 |

## 6. 目标前端架构

```text
FleetOpsApp (薄装配层)
  |-- FleetOpsApi / FleetOpsSocket
  |-- FleetOps session store
  |-- FleetOps -> nanobot UI projection adapter
  |-- capability manifest
  |
  +-- nanobot Sidebar / ChatList / dialogs
  +-- nanobot ThreadHeader
  +-- nanobot ThreadViewport
        +-- ThreadMessages / MessageBubble / AgentActivityCluster
        +-- ThreadComposer
  +-- nanobot Settings navigation + FleetOps panels
```

### 6.1 单一消息投影

当前 `messages` 与 `activities` 分开渲染会破坏真实顺序，并使工具活动总是堆在消息末尾。7.1 必须建立一个纯函数投影层：

```text
FleetOps replay + live ProductEvent
  -> normalize by session_id/run_id/sequence
  -> reconcile temporary and canonical entries
  -> nanobot UIMessage[]
  -> existing ThreadMessages/AgentActivityCluster
```

最低映射要求：

| FleetOps 事实 | UI 投影 |
|---|---|
| user replay | `UIMessage(role=user)` |
| assistant replay/TextDelta | 同一 Run 的 assistant answer；delta 追加而非新建气泡 |
| ProgressUpdated(model) | reasoning/progress activity，不伪装成回答 |
| ToolInputStatus | pending tool activity |
| CapabilityCompleted | 更新同一 call 的 terminal activity |
| Action/PreparedAction 事件 | 受控动作活动，包含目标、风险、状态和验证摘要 |
| ApprovalRequested/UserInputRequested | 专属 interaction panel，并保持所在 Run 顺序 |
| TurnCompleted | 终结流式状态，记录 duration/status，并触发 canonical reconcile |
| replay tool entry | 与实时 tool activity 使用同一种展示模型 |

投影层必须是可单测的纯逻辑；视觉组件不得认识 FleetOps Pydantic/WS 原始帧。

### 6.2 每 Session 状态隔离

至少按 `session_id` 保存：

- canonical thread page 和 before cursor；
- live delta/activity overlay；
- interaction；
- running/runStartedAt/terminal status；
- revision；
- reconnect/refresh generation。

非活动 Session 的 `session_updated` 只能更新会话列表行，不能修改当前页面的 running、interaction、messages 或 error。切换会话时不得复用上一会话 activities。

### 6.3 能力合同

扩展 `GET /webui/bootstrap` 或增加同源最小 capability 响应，至少明确：

```json
{
  "capabilities": {
    "attachments": false,
    "model_selection": false,
    "voice_transcription": false,
    "file_preview": false,
    "fork": false,
    "slash_commands": true,
    "workspace": true,
    "machine_scope": true,
    "approval": true,
    "user_input": true
  }
}
```

前端所有可见但未支持的控制项都由这一个事实控制。禁止在不同组件内散落硬编码的 `true/false`。

## 7. Phase 7.1 开发动作

### 7.1-A：冻结参考基线与允许差异

目标：让后续开发知道哪些文件必须保持 nanobot 原样，哪些是 FleetOps 适配。

动作：

1. 记录 nanobot 来源目录、同步日期和文件 hash 清单。
2. 将前端文件分为 `upstream-identical`、`brand-only`、`fleetops-adapter`、`fleetops-only` 四类。
3. 建立允许差异清单：品牌文案、FleetOps 合同、治理字段和 supported=false；视觉差异不在默认允许范围。
4. 后续同步只更新上游组件，不把 nanobot Python 业务代码带入 FleetOps。

验收：可以自动列出上游共同文件中的未登记差异；当前 149 个相同文件不得无理由改写。

### 7.1-B：恢复 nanobot 生产组件链

目标：消除 `FleetOpsApp.tsx` 中的重复视觉实现。

动作：

1. 保留 `main.tsx -> FleetOpsApp` 命名没有问题，但 `FleetOpsApp` 只做装配。
2. 用复制来的 `Sidebar/ChatList` 替换本地 Sidebar。
3. 用 `ThreadHeader + ThreadViewport + ThreadMessages + ThreadComposer` 替换本地 Header/ChatView/Composer。
4. 用 `MessageBubble + AgentActivityCluster` 替换本地 Message/ToolReplay/ActivityCluster。
5. 用 nanobot 对话框替换 `window.confirm` 和自制搜索输入体验。
6. 删除生产路径中的重复 CSS/JSX；不顺手改写上游组件风格。

验收：

- 生产 DOM 确实来自上述组件；仅有源文件和测试不算接入。
- `FleetOpsApp.tsx` 不再定义名为 Composer、Sidebar、Message、ActivityCluster、SettingsView 的替代组件。
- 与同 fixtures 的 nanobot 参考截图相比，主布局差异只来自品牌和 FleetOps 治理信息。

### 7.1-C：输入框完整性

目标：恢复用户指出的 `+`、模型信息及 nanobot 输入体验。

必须接入：

- nanobot `ThreadComposer` 的 hero/thread 两种状态；
- `+` 附件按钮的位置、尺寸、hover/focus/disabled 状态；
- 当前模型徽标和 provider 图标/文本；
- Workspace/访问范围控件；
- send/stop 状态切换；
- multiline、自适应高度、Enter/Shift+Enter、自动 focus；
- run elapsed strip；
- inline error 和断线/等待交互时的禁用状态；
- `/new`、`/stop` 等真实基础命令的 Slash 菜单。

能力处理：

| 控件 | 7.1 默认行为 |
|---|---|
| 添加文件 | 控件必须可见；`attachments=false` 时禁用并显示“暂未支持”，不得打开后静默丢弃文件 |
| 当前模型 | 始终显示 bootstrap/settings 的真实模型 |
| 模型选择 | `model_selection=false` 时只读；点击进入 Models 占位说明，不显示虚构候选模型 |
| 语音 | 只有 `voice_transcription=true` 且有真实 handler 时显示可操作按钮 |
| Fork/Diff/File preview | capability false 时不发送请求，并提供明确 unavailable 状态 |

验收：输入框视觉和交互回归直接复用 nanobot 既有测试；增加 FleetOps capability on/off 测试。

### 7.1-D：统一消息、工具活动与治理交互

目标：让实时和刷新后的页面呈现相同事实和顺序。

动作：

1. 新增 `FleetOps replay/event -> UIMessage` 纯投影模块。
2. 以 `session_id + run_id + sequence/call_id` 去重和排序。
3. `ToolInputStatus` 与 `CapabilityCompleted` 更新同一活动，不重复生成条目。
4. `turn_end` 后调用 canonical thread 或等价事实投影，替换临时 user/stream ID。
5. 接入 `AgentActivityCluster` 的 pending/success/failed/cancelled/unknown/interrupted 展示。
6. 审批和用户输入保持 FleetOps 专属响应合同，但使用 nanobot 的层级、间距和展开详情样式。
7. 将 Change Ledger、Artifact ref、风险和验证摘要放入已有 activity evidence/details 容器，不新造卡片系统。

验收：同一 Run 在实时、刷新、断线恢复三种路径下，消息/活动顺序和终态一致。

### 7.1-E：侧栏、历史和页面壳

目标：恢复 nanobot 导航信息密度和响应式行为。

动作：

1. 使用 `Sidebar/ChatList/SessionSearchDialog`。
2. 会话列表投影补充真实 title/preview 时，只从 FleetOps replay/metadata 派生；缓存必须可重建，不能成为事实源。
3. 接入 history `page.has_more_before/before_cursor` 和 `ThreadViewport.onLoadOlder`。
4. Apps/Automations/Skills/Settings 子入口保留原导航结构。
5. 未支持页面使用统一 read-only shell；不挂载会自动请求 nanobot Provider/Channel API 的业务组件。
6. Rename/Pin/Archive 等没有 FleetOps 合同时，菜单项明确 disabled；Delete/Close 继续调用 FleetOps `close_session`。

验收：桌面、折叠侧栏、移动 Sheet、搜索和历史加载均来自 nanobot 组件并有测试。

### 7.1-F：最小后端补充，不重建 Agent 能力

目标：只补前端完整接入必需的合同。

允许新增：

- bootstrap capability manifest；
- Slash Commands 的 UI 兼容 schema；
- session list 的安全 title/preview 投影；
- thread pagination 的前端消费测试；
- Artifact 引用的只读安全投影；
- 真实 E2E 使用的受控测试装配。

默认不在本批次新增：

- 多 Provider/多模型运行时和热切换；
- nanobot attachment media 目录；
- Channels、Apps、Automations、Skills、MCP 业务实现；
- 任意文件预览；
- 第二套 Session/Transcript 存储。

验收：Gateway 仍只调用 FleetOps Session Service 公开入口，Import Linter 和现有核心测试通过。

### 7.1-G：测试与视觉门禁纠偏

目标：测试证明真实生产路径，而不是只证明复制文件和 mock 页面。

新增/修正：

1. 修复当前 1 个 nanobot `ThreadShell` 测试失败，完整 `npm test` 必须全绿。
2. Playwright 冻结系统时间或使用绝对稳定 fixture，禁止相对时间造成截图漂移。
3. 保留 mock E2E 作为前端快速测试，但名称明确为 `mock-gateway`。
4. 新增真实 Gateway E2E：启动 FleetOps TestClient/Uvicorn + FakeLLM，浏览器不得 route mock `/api` 或 WS。
5. 真实 E2E 覆盖新建、流式回答、工具活动、刷新、双会话、取消、三种审批决策、用户输入、scope、断线恢复。
6. 以同一 fixtures 分别渲染 nanobot reference shell 和 FleetOps shell，做 `1280x800`、`1440x900`、`390x844` golden 对比。
7. Electron 加载同一 Vite/dist，在相同内容区尺寸再截图一次。
8. 增加 wheel 内容测试，确认安装包中存在 `fleetops/webui/dist/index.html` 和静态资源。
9. 检查生产 bundle 不包含可达的 nanobot 产品文案、未授权外部资源请求或 Provider 假配置。

验收：第 10 节所有命令和场景通过，不允许用更新快照掩盖布局回归。

### 7.1-H：文档、清理与完成判定

目标：收敛第一步遗留的双实现。

动作：

1. 更新 `webui/README.md`，说明上游组件、FleetOps adapter 和 capability 行为。
2. 更新 `DESKTOP_ADAPTATION.md`，记录真实截图结论、DPI、字体和允许差异。
3. 删除只服务于旧自制页面且已无引用的代码；删除前必须由 import/coverage 证明。
4. 保留 `NOTICE.md` 和 `NANOBOT_LICENSE`，品牌素材替换点继续明确。
5. 将 Phase 7 原文状态改为“完成”前，逐项签署本文验收矩阵。

验收：生产路径只有一套界面实现，文档、代码、测试和发行物一致。

## 8. 模型与附件的范围裁决

### 8.1 为什么当前不能直接“做一个模型下拉框”

FleetOps 当前应用装配只有一个 LLM client/runtime。Session 保存 `model_id`，但不存在可用模型注册表、按 Session 选择、切换时的 Run 一致性、凭据隔离或恢复合同。nanobot 的 `/model`、model presets 和 Settings API 属于其业务系统，不能直接搬入。

因此 7.1 的最小正确动作是：

- 复用 nanobot 模型徽标，显示真实当前模型；
- 保留 Models 入口；
- 在 capability 为 false 时明确“当前实例为单模型，暂不支持切换”；
- 不发送 `/model`，不返回虚构候选项。

### 8.2 为什么附件按钮要先恢复、能力要受控

输入框缺少 `+` 是明显的视觉复刻缺口，但“显示按钮”和“安全接收附件”是两件事。真实附件至少需要：

- 前后端一致的 MIME、数量、单文件、总大小和 frame 限额；
- base64/二进制传输方案；
- Artifact 所有权、Session 关联、清理和审计；
- LLM 是否支持图片/文档，或如何将文档变成 Workspace/Artifact 引用；
- 重连、历史恢复和消息气泡中的引用；
- 路径归一化和 secret/任意文件泄露防护。

在这些合同完成前，按钮必须保持 nanobot 位置和样式但处于明确 unsupported 状态，不能允许选中文件后忽略。

### 8.3 真正启用模型选择和附件的前置条件

模型选择另立开发项时必须先具备：

1. FleetOps 模型注册表和安全的只读列表合同。
2. Session 级 model selection 的应用服务入口及 revision 规则。
3. 活跃 Run 禁止切换或明确定义下一 Run 生效。
4. Provider credential 不进入浏览器。
5. 恢复、审计、usage 和错误测试。

附件另立开发项时应优先复用：

- 前端 `ThreadComposer/useAttachedImages/useClipboardAndDrop/imageEncode.worker`；
- FleetOps 现有 Artifact Store、Workspace 和 Audit；
- nanobot `attachment_ingress.py` 的校验思路，而不是它的存储和 Session 业务代码。

## 9. 逐文件实施清单

### 9.1 前端主要文件

| 文件 | 动作 |
|---|---|
| `webui/src/main.tsx` | 保持单入口，继续加载 FleetOps 装配层 |
| `webui/src/FleetOpsApp.tsx` | 收缩为路由/装配；移除重复视觉组件定义 |
| `webui/src/fleetops/types.ts` | 增加 capability、pagination、统一状态类型 |
| `webui/src/fleetops/api.ts` | 保持 FleetOps REST；不导入 nanobot settings API |
| `webui/src/fleetops/useFleetOps.ts` | 拆分连接/session store/projection，按 Session 隔离 |
| `webui/src/fleetops/projectThread.ts` | 建议新增纯投影模块；唯一允许新增的核心前端抽象之一 |
| `components/thread/ThreadComposer.tsx` | 优先原样复用；只增加通用 capability/disabled 接口时才局部修改 |
| `ThreadViewport.tsx/ThreadMessages.tsx` | 原样复用并接通 pagination/UIMessage |
| `AgentActivityCluster.tsx/activity/*` | 原样复用；FleetOps 映射发生在 adapter |
| `Sidebar.tsx/ChatList.tsx` | 原样复用；通过 props/capabilities 关闭无合同动作 |
| `SettingsView.tsx` | 不直接挂载全部 nanobot 业务；复用壳或拆出纯展示区域 |
| `lib/nanobot-client.ts/useNanobotStream.ts` | 不让两套客户端同时掌权；只提取/复用纯 UI reducer，或提供单一 facade |
| `globals.css` | 保持 nanobot tokens；只补 FleetOps 必要状态，不重新主题化 |

### 9.2 后端主要文件

| 文件 | 动作 |
|---|---|
| `fleetops/webui/http_routes.py` | 补 capability、兼容 commands、可选列表展示投影 |
| `fleetops/webui/ws_protocol.py` | 只在真实新合同需要时扩展；unsupported 控件不得产生帧 |
| `fleetops/webui/ws_gateway.py` | 保持业务入口；修正真实多会话/重连测试发现的问题 |
| `fleetops/webui/projections.py` | 补安全 title/preview/Artifact/status 投影，不持久化第二事实源 |
| `fleetops/webui/event_hub.py` | 保持 bounded fan-out；增加 overflow/slow subscriber 终态测试 |
| `fleetops/webui/app.py` | 保持本机 origin/path 安全和同源静态资源 |

### 9.3 测试文件

| 测试 | 动作 |
|---|---|
| `src/tests/fleetops-adapter.test.tsx` | 扩展为 replay/event/UIMessage 和多 Session reducer 测试 |
| `src/tests/fleetops-app.test.tsx` | 断言生产入口使用 nanobot 组件和 capability 状态 |
| `src/tests/thread-*.test.tsx` | 保持上游测试全绿，不因当前入口未使用而忽略失败 |
| `e2e/fleetops.spec.ts` | 重命名/定位为 mock Gateway 快速 E2E并冻结时钟 |
| 新增真实 Gateway E2E | 禁止 route mock REST/WS；使用 FakeLLM 但真实 ASGI/WS |
| `tests/unit/webui/*` | 增加 capability/schema/session display/status 合同 |
| package test | 构建 wheel 后检查 dist 和许可证 |

## 10. 验收命令与场景

### 10.1 自动化命令

```powershell
.\.venv\Scripts\python.exe -m pytest tests\unit\webui -q
.\.venv\Scripts\python.exe -m pytest tests\contract -q
.\.venv\Scripts\python.exe -m pytest tests\e2e -q
cd webui
npm.cmd test
npm.cmd run lint
npm.cmd run build
npm.cmd run test:e2e
```

还必须执行新增的真实 Gateway Playwright 任务和 wheel 内容测试。只有 mock E2E 通过不算完成。

### 10.2 用户可见验收

1. 首屏、会话页、侧栏和输入框与 nanobot 基线同构，只替换品牌和增加 FleetOps 治理信息。
2. 输入框可见 `+`、Workspace、当前模型、send/stop；unsupported 控件有明确状态且不产生网络请求。
3. 消息、推理、工具和最终回答按真实发生顺序显示，刷新后顺序不变。
4. 运行中取消、批准一次、本 Session 批准、拒绝和用户输入均可继续或结束到正确终态。
5. 两个 Session 同时有事件时，当前页面状态不被另一 Session 污染。
6. 断线重连不重复执行外部动作；恢复后以 SQLite/Session 事实校准 UI。
7. 1280x800、1440x900、390x844 无溢出、遮挡或文字重叠。
8. Electron 和浏览器相同内容区截图只存在登记过的系统窗口差异。
9. 无 nanobot 产品名误显示；临时 nanobot 图片素材仍有明确 notice。

## 11. 完成定义

Phase 7.1 完成必须同时满足：

- 当前 Gateway 与 Session 对话闭环没有回归。
- 生产页面使用 nanobot 的 Sidebar、ThreadViewport、ThreadComposer、消息和活动组件，不再使用自制替代界面。
- Phase 7 必须能力全部进入真实生产路径，并通过真实 Gateway 浏览器 E2E。
- 用户指出的输入框缺口被纠正：附件入口、当前模型、Workspace、send/stop 和相应 unsupported 状态完整可见。
- 实时事件和历史 replay 使用单一 UI 投影，顺序、状态和治理事实一致。
- 未支持页面和控件保留但不发送无效请求、不伪造成功。
- 前端 unit、lint、build、mock E2E、真实 E2E、截图、桌面一致性和 Python 协议门禁全部通过。
- dist 可重复构建并进入发行包；字体、图标和运行时资源不依赖未登记的外部 CDN。
- 代码库只保留一套实际使用的 WebUI 展示实现。

上述条件已满足，Phase 7.1 状态置为“已完成”。后续模型能力声明、附件模型输入闭环和桌面导入细节已在 Phase 8.2/8.3 中完成，不改变本文对 nanobot WebUI 复用基线的结论。
