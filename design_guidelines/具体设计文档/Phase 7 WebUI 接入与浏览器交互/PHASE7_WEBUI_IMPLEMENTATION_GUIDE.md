# Phase 7 WebUI 接入与浏览器交互开发指南

状态：已完成（2026-08-22；Phase 7、7.1、7.2 的实现、验证与产品收口均已完成）
启动日期：2026-08-20  
产品决策：本机单用户 WebUI；保留暂未实现的导航和页面；可修改的品牌文字先改为 FleetOps，暂缺的图片素材先复用 nanobot 素材。

## 1. 阶段目标

为 FleetOps 增加一个运行在本机浏览器中的 WebUI。第一版必须完成“新建会话 → 发送消息 → 流式回答 → 工具活动 → 审批/输入 → 结束或取消 → 刷新恢复”的垂直闭环，并继续使用 FleetOps 现有的 Session、Run、ToolCall、Interaction、Artifact、Audit 和 SQLite 事实源。

第一版不追求复制 nanobot 的全部设置能力。nanobot WebUI 中暂时没有 FleetOps 后端合同的页面必须保留入口，但应明确显示暂未支持，不得伪造成功状态或删除入口。

## 2. 产品边界

### 2.1 已确定决策

| 决策 | 结论 |
|---|---|
| 访问范围 | 本机单用户；第一版不做 LAN、多用户、账号体系 |
| 交付形态 | 先交付浏览器页面，后续再考虑桌面封装；桌面壳开发时加载同一份 WebUI |
| 视觉基线 | 严格学习并复用 nanobot WebUI 的布局、颜色、字体层级、间距、动效、输入体验、活动时间线和响应式规则；不得自行重新设计 |
| 品牌 | 可直接修改的名称、欢迎语、标题和可见文案改为 FleetOps；Logo 等未提供素材先复用 nanobot 素材 |
| 未实现页面 | 保留导航和页面骨架，使用只读或“暂未支持”占位 |
| 后端事实 | FleetOps SQLite/Session/Run/Event 为唯一事实；WebUI transcript 只能是投影 |

### 2.2 第一版范围

必须支持：新建会话、历史会话列表、历史恢复、文本消息、流式文本、Markdown、工具活动、运行状态、取消、审批一次、Session 级审批、用户输入、Workspace 选择、机器范围、错误和重连。

可以展示但不阻塞主流程：Session usage、Run duration、Tool 数量、Change Ledger、Artifact 引用和安全提示。

保留占位：Provider/模型设置、Channels、Apps、Automations、Skills、MCP、音频转写、图片附件、文件预览、Diff、Fork、Slash Commands。没有后端合同的控制项必须禁用或返回明确的“暂未支持”，不能发送无效请求。

## 3. 参考实现与许可证

nanobot WebUI 使用 MIT 许可证。复制源码时保留 nanobot 的版权声明、第三方许可和新增 FleetOps 版权说明；不得把 nanobot 的 Python Gateway、Session、Channel 或设置业务代码直接导入 FleetOps。

参考项目：`D:\CodexWorkSpace\nanobot-main\webui`

参考入口和复制定位：

| 用途 | 直接参考文件 |
|---|---|
| 应用壳、路由、认证初始化 | `D:\CodexWorkSpace\nanobot-main\webui\src\App.tsx`、`src\lib\bootstrap.ts` |
| WebSocket 多会话客户端 | `D:\CodexWorkSpace\nanobot-main\webui\src\lib\nanobot-client.ts` |
| REST 请求封装 | `D:\CodexWorkSpace\nanobot-main\webui\src\lib\api.ts` |
| UI/WS 数据合同 | `D:\CodexWorkSpace\nanobot-main\webui\src\lib\types.ts` |
| 流式事件合并 | `D:\CodexWorkSpace\nanobot-main\webui\src\hooks\useNanobotStream.ts` |
| 会话列表、恢复和分页 | `D:\CodexWorkSpace\nanobot-main\webui\src\hooks\useSessions.ts`、`src\components\ChatList.tsx` |
| 对话布局 | `src\components\thread\ThreadShell.tsx`、`ThreadViewport.tsx`、`ThreadHeader.tsx` |
| 输入框和上传交互 | `src\components\thread\ThreadComposer.tsx`、`src\hooks\useClipboardAndDrop.ts` |
| 工具/推理/文件活动 | `src\components\thread\AgentActivityCluster.tsx`、`src\components\thread\activity\` |
| Markdown、代码和 Diff | `src\components\MarkdownText.tsx`、`MarkdownTextRenderer.tsx`、`CodeBlock.tsx` |
| 通用组件和主题 | `src\components\ui\`、`src\globals.css`、`tailwind.config.js` |
| 可复用测试 | `src\tests\thread-*.test.tsx`、`message-bubble.test.tsx`、`agent-activity-cluster.test.tsx` |

可优先整目录复制的前端部分：`components/ui`、Markdown/代码渲染、消息气泡、Thread activity、Thread viewport、Sidebar/ChatList、Delete/Rename/Search 对话框、主题和大部分 i18n。复制后只改品牌文本、类型导入和后端适配，不重新实现布局、颜色、间距或动效。

不应直接复制后不审查的部分：`SettingsView.tsx`、`App.tsx`、`api.ts`、`bootstrap.ts`、`nanobot-client.ts`、`useNanobotStream.ts`、`types.ts`。这些文件包含 nanobot 的 Session、Provider、Channel 和 WS 语义，必须经过 FleetOps 适配。

## 4. 总体技术架构

```text
Browser (React/Vite)
    |  REST: bootstrap/sessions/settings subset
    |  WebSocket: multiplexed chat events
    v
FleetOps WebUI Gateway (delivery layer)
    |-- auth/token and local-origin policy
    |-- REST serializers
    |-- WebSocket connection/session routing
    |-- per-session event fan-out
    v
FleetOpsSessionService / ActiveRunRegistry / ProductEventProjector
    v
SQLite + Artifact + Audit + existing Agent Runtime
```

Gateway 只负责传输、认证、序列化和连接生命周期，不负责 Agent 决策、Policy、审批判断、Tool 执行或持久化事实。建议使用 Starlette + Uvicorn 提供同端口 HTTP/WebSocket 服务；不要复制 nanobot 的 HTTP Handler 实现，也不要在 WebUI 层增加第二个 Agent Loop。

建议新增目录：

```text
fleetops/webui/
  __init__.py
  app.py              # ASGI 应用和静态资源挂载
  auth.py             # 本机 Token、过期和 Bearer 校验
  http_routes.py      # bootstrap、sessions、workspaces、settings subset
  ws_protocol.py      # 入站/出站帧的 Pydantic 合同
  ws_gateway.py       # attach、message、stop、连接清理
  event_hub.py        # session_id -> subscriber fan-out
  projections.py      # Session/Run/ProductEvent 到 WebUI payload
  transcript.py       # 可选的 UI 投影，不得成为恢复事实
```

## 5. 后端改造顺序

### 5.1 先补齐 Session 入口

现有 `start_session` 会创建 Session 并立即执行查询；WebUI 需要先创建空 Session。因此在 [persistent_session_service.py](../../../fleetops/agents/fleetops/persistent_session_service.py) 中提取公共的 Session 构造逻辑，新增一个只创建、不运行的入口，例如 `create_session`。它必须复用现有的 `EnvironmentProfile`、workspace 校验、mode、machine scope、revision 和 idle TTL 规则。

`submit_message`、`cancel_run`、`resume_session`、`reply_interaction`、`set_workspace` 和 `set_machine_scope` 继续作为唯一业务入口，Gateway 不得直接访问 SQLite 私有方法。

### 5.2 增加 WebUI 事件订阅

现有 [interfaces/events.py](../../../fleetops/interfaces/events.py) 已有 `TextDelta`、`ProgressUpdated`、`ToolInputStatus`、`CapabilityCompleted`、`ApprovalRequested`、`UserInputRequested` 和 `TurnCompleted`。为 Gateway 增加一个按 `session_id` 管理的异步 `ProductEventSink`/EventHub：

1. Run 开始时注册 Session 订阅。
2. 事件到达时复制安全的结构化字段并广播给该 Session 的连接。
3. 连接断开不影响 Run；事件不得阻塞 Agent 主循环。
4. 没有浏览器订阅时只保留 SQLite/审计事实，不无限缓存事件。
5. 多个 Session 的事件必须按 `session_id` 隔离，禁止广播到同一浏览器的其他聊天。

### 5.3 REST 最小合同

第一版实现以下 nanobot 兼容路径，响应字段以 FleetOps 事实投影：

| 路径 | 作用 | FleetOps 来源 |
|---|---|---|
| `GET /webui/bootstrap` | 短期 WS/API Token、WS 路径、限制和模型显示名 | Gateway/auth/runtime |
| `GET /api/sessions` | 会话列表、状态、更新时间、workspace | `sessions.list_sessions` |
| `GET /api/sessions/{id}/webui-thread` | 历史 UI 消息和工具终态摘要 | `sessions.resume_session` |
| `DELETE/POST /api/sessions/{id}/delete` | 关闭或删除 UI 会话入口 | `close_session`；清理需显式确认 |
| `GET /api/workspaces` | 默认 workspace、能力开关 | `default_workspace_root`、inventory |
| `GET /api/settings` | 第一版最小运行信息 | `RuntimeBundle`、`FleetOpsSettings` |
| `GET /api/settings/usage` | 使用量 | `SessionMetadata.usage` 或聚合投影 |
| `GET /api/commands` | 可用基础命令；未实现项不返回可执行命令 | Gateway 静态清单 |

settings、skills、apps、automations 等路径可以返回结构化 `supported: false` 占位响应，但不能返回 nanobot 的假配置。

### 5.4 WebSocket 最小合同

沿用 nanobot 前端已经实现的帧名称，减少 `nanobot-client.ts` 和 `useNanobotStream.ts` 改动：

| 入站帧 | Gateway 行为 |
|---|---|
| `new_chat` | 创建空 FleetOps Session，回 `attached` |
| `attach` | 校验 actor/session，回 `attached` 并发送历史/运行状态 |
| `message` | 校验文本、scope、revision；异步调用 `submit_message` |
| `stop` 或等价取消帧 | 调用 `sessions.cancel_run`，回安全状态 |
| `set_workspace_scope` | 调用 `set_workspace` 或机器范围入口 |

出站帧映射：

| FleetOps 事件 | WebUI 帧 |
|---|---|
| `TextDelta` | `delta` |
| `ProgressUpdated(stage=model)` | `message`/assistant activity start |
| `ProgressUpdated(stage=capability)` | `message` + 工具 start |
| `ToolInputStatus` | 工具参数收集中间状态 |
| `CapabilityCompleted` | `message` + 工具 end/error |
| `ApprovalRequested` | FleetOps 专属 interaction/approval 帧，或兼容 `message` 并携带结构化请求 |
| `UserInputRequested` | FleetOps 专属 input 帧，或兼容 `message` 并携带安全 payload |
| `TurnCompleted` | `turn_end` |
| Session/权限错误 | `error`，不泄露凭据、完整命令或内部栈 |

如果前端适配能更清楚地表达 FleetOps 审批，允许在 `types.ts` 中增加 `fleetops_approval` 和 `fleetops_input` 两种事件；但不要让这些事件进入 Agent Runtime。

## 6. 前端改造顺序

### 6.1 建立独立 FleetOps WebUI

将 nanobot `webui` 复制为 FleetOps 的独立前端目录，建议放在仓库根目录 `webui/`。第一阶段保留 React/Vite/Tailwind/shadcn 依赖和目录结构，避免无收益的重排。修改 `vite.config.ts`：

- 开发代理变量改为 `FLEETOPS_API_URL`。
- 生产输出改为 FleetOps 可打包的 `fleetops/web/dist`。
- 开发端口可继续使用 `5173`，Gateway 使用另一个本机端口。

### 6.2 先改协议边界，再改视觉

推荐顺序：

1. `types.ts`：保留可复用 UI 类型，新增 FleetOps Session/approval/workspace 类型。
2. `api.ts`：替换 URL、鉴权头和 FleetOps REST 响应解析。
3. `bootstrap.ts`：改为 FleetOps token 名称和 Gateway 地址。
4. `nanobot-client.ts`：优先只改品牌命名；如果帧合同完全兼容，可暂时保留文件名，避免重复造轮子。
5. `useSessions.ts`、`useNanobotStream.ts`：将 `chat_id` 映射到 `session_id`，处理 FleetOps revision 和 approval。
6. `App.tsx`：替换欢迎语、品牌、模型/环境显示和占位页面。
7. 最后修改 CSS、Logo 和具体中文文案。

### 6.3 FleetOps 视觉与交互

保留 nanobot 的信息密度、侧边栏、底部输入框、响应式 Thread viewport、Markdown 和活动折叠方式。必须补充 FleetOps 特有信息：

- 当前 Workspace 和机器范围。
- `approval_required`/`full_auto` 模式。
- 正在运行、等待输入、等待审批、取消中、失败和 unknown 状态。
- 受控动作的目标、风险和验证状态。
- SSH host key 未验证等既有产品限制。

不能用“成功”文字掩盖 `unknown`、`interrupted` 或未经验证的外部效果。完整技术细节放在可展开区域，普通对话保持 nanobot 的简洁层级。

### 6.4 视觉保真和浏览器/桌面一致性

视觉实现遵循“nanobot 视觉基线优先”原则：开发人员不得凭个人偏好改动主布局、颜色系统、字体层级、圆角、阴影、间距、输入框位置、活动折叠方式或动效节奏。FleetOps 只增加必要的治理信息，并使用 nanobot 既有组件、tokens 和 CSS 组织方式承载；新增样式必须先证明现有组件无法表达，再做局部扩展。

浏览器开发和未来桌面应用必须使用同一套 React 组件、CSS、资源和状态逻辑。桌面壳只负责窗口、进程和启动生命周期，不复制一套桌面页面。生产桌面壳必须加载与浏览器生产预览相同的 `dist` 构建产物；开发桌面壳应加载 Vite 开发地址，以便修改后快速刷新。

“浏览器优先”本身不会自动保证桌面视觉一致。视觉一致的保证条件是：同一份前端源码、同一份生产构建产物、显式固定的字体/图标/资源、受控的 WebView/Chromium 版本，以及浏览器与桌面壳的同尺寸截图回归。浏览器和桌面壳仍可能因字体、DPI、滚动条、WebView 版本或窗口边界产生差异；这些差异必须在适配清单中登记并通过验收，不能通过另一套 CSS 或页面副本“调到看起来一致”。

为降低浏览器和桌面差异，必须：

1. 字体、图标和品牌资源显式作为项目资源加载，不依赖系统默认字体或外部 CDN。
2. 使用稳定的 `min-height`、`100dvh`、明确的网格/弹性约束和滚动容器，避免 `100vh`、系统滚动条和窗口边框造成布局漂移。
3. 不用 `file://` 直接加载生产页面；桌面生产模式通过本机 HTTP 资源或等价的受控协议加载。
4. 不按浏览器和桌面复制主要页面；允许的差异仅限系统标题栏、窗口菜单、拖拽区和进程启动 UI。
5. 动效必须有稳定的结束状态，并支持测试环境关闭或等待动画完成。
6. 至少对 `1280x800`、`1440x900` 和 `390x844` 视口做截图比对；桌面壳接入后对相同内容区尺寸再做一次截图比对。

允许存在的差异必须记录在桌面壳适配清单中。内容区布局、消息排版、输入框、侧边栏、活动时间线和主题颜色不属于可接受差异。

## 7. 页面和占位约定

Sidebar 保留 nanobot 的 Chat、Settings、Apps、Automations、Skills 等入口。第一版：

- Chat：真实可用。
- Settings Overview：显示 FleetOps 模型、环境、workspace、模式和安全状态。
- Settings 的 Provider/Channels/Browser/Image/Voice：只读占位。
- Apps/Automations/Skills：保留页面壳，显示暂未支持和计划接口，不显示可点击的假操作。

品牌可直接改的内容包括应用名、欢迎语、导航标题、错误文案和运行状态文案。`public/brand` 中缺少 FleetOps Logo 时，先复用 nanobot 图标和 Logo，并在后续素材到位后替换，不因素材阻塞开发。

## 8. 开发预览与打包策略

日常开发不应每次修改后生成 exe。采用四级预览：

| 场景 | 运行方式 | 用途 |
|---|---|---|
| 日常前端开发 | `npm run dev`，浏览器打开 Vite 地址 | HMR 快速预览 React/CSS，保留开发状态 |
| 前端生产预览 | `npm run build` 后 `npm run preview` | 检查生产分包、静态资源、懒加载和 CSS 构建结果 |
| 桌面壳开发 | 桌面壳加载 Vite 地址 | 在真实桌面窗口中快速验证窗口尺寸、滚动和系统边界，不生成 exe |
| 发布验证 | 构建 `dist`，再打包桌面壳/后端 | 只在发布候选版本执行安装包、升级和完整回归 |

开发人员应尽早在 Batch 7.2 或 7.3 接入一个最小桌面壳开发模式，验证内容区一致性；不等到所有功能完成后才首次打开桌面壳。桌面壳技术选型不改变 WebUI 组件和视觉合同：若优先视觉可控性，Electron 的固定 Chromium 更容易复现；若优先包体积，Tauri/WebView2 也可使用，但必须纳入 WebView2 版本、字体、DPI 和截图回归门禁。

## 9. 安全与边界门禁

1. 第一版只监听 `127.0.0.1`，不自动开放 LAN。
2. Bootstrap 使用短期 Token；REST 使用 Bearer；Token 不写入日志、Transcript 或 SQLite。
3. WebSocket 每个连接绑定固定本机 actor，例如 `fleetops-webui`；业务调用仍由 Session Service 校验 actor、environment 和 revision。
4. 文本、帧大小、事件队列和历史分页必须有上限。
5. 前端只接收 `safe_payload`、Artifact 引用和结构化摘要，不接收 credential payload、原始 secret 或未经脱敏的环境变量。
6. Gateway 不得绕过 `ToolRuntime`、Policy、PreparedAction、Interaction、Audit 或 Artifact。
7. 断线重连只恢复连接和历史，不自动重放 Run 或 unknown ToolCall。
8. 静态资源和文件预览必须进行路径归一化；文件预览未实现时返回明确的 unsupported，不直接暴露任意本地路径。

## 10. 开发阶段拆分

### Batch 7.0：前端基线复制

复制 nanobot WebUI，保留许可证，完成 npm 安装、TypeScript、lint、单元测试和空页面启动。验收标准是页面可以在浏览器打开，所有原有组件测试可运行。

### Batch 7.1：Gateway 和 Bootstrap

新增 ASGI Gateway、静态资源服务、本机 Token、Bootstrap、健康检查和 CORS/Origin 策略。验收标准是浏览器能获得 Token 并建立 WS，非法/过期 Token 被拒绝。

### Batch 7.2：Session 对话闭环

新增空 Session 创建、列表、attach、历史恢复、message、delta、turn_end 和 cancel。验收标准是新建、刷新、恢复、取消和多会话隔离全部通过。

### Batch 7.3：治理交互

接入 Tool 活动、Approval、UserInput、Workspace、机器范围和 Change Ledger。验收标准是审批对象、执行对象、审计和 UI 展示使用同一 PreparedAction 事实。

### Batch 7.4：品牌与占位页面

修改 FleetOps 名称、欢迎语、导航、状态文案和可用 Logo；保留暂未实现页面。验收标准是无 nanobot 产品名泄漏，未支持操作不会发送无效请求。

### Batch 7.5：浏览器、桌面壳一致性验收和发行准备

增加 Playwright 桌面/移动端测试、浏览器/桌面壳截图比对、断线重连、错误和安全回归；将 `webui/dist` 纳入 Python 包，并增加 `fleetops-console webui` 启动入口。正式桌面发行包不属于本阶段必要条件，但最小桌面壳开发模式必须验证同一内容区的视觉一致性。

## 11. 测试清单

后端必须新增协议契约测试：Bootstrap、Token、REST schema、WebSocket frame、attach、message、cancel、approval、input、workspace scope、事件隔离、历史恢复、payload 上限和路径安全。

前端继续运行 nanobot 已有组件测试，并新增 FleetOps adapter 测试：FleetOps Session 到 UIMessage 的映射、ProductEvent 到 delta/tool/approval/turn_end 的映射、revision 冲突、unknown/interrupted 展示和 unsupported 占位。

浏览器 E2E 至少覆盖：

1. 新建会话并获得流式答案。
2. 刷新浏览器后恢复历史。
3. 同时打开两个会话，事件不串线。
4. 工具执行中取消，Session 保持可继续。
5. 审批一次、Session 级批准和拒绝。
6. 用户输入请求和继续 Run。
7. 断开 Gateway 后自动重连，不重复执行外部动作。
8. 浏览器桌面宽屏、窄屏和移动视口没有文字重叠或溢出。
9. 桌面壳接入后，相同内容区尺寸下的布局、主题、消息排版、输入框和活动时间线与浏览器生产预览一致；差异只限已记录的系统窗口区域。

既有门禁仍需通过：`pytest tests/unit`、`pytest tests/contract`、适用的 `tests/e2e`、Import Linter、前端 `npm test`、`npm run lint` 和 `npm run build`。

## 12. 完成定义

阶段 7 第一阶段完成必须同时满足：

- 本机浏览器可启动并完成真实 FleetOps 对话闭环。
- Session/Run/ToolCall/Interaction/Artifact/Audit 仍由现有 FleetOps 事实源拥有。
- 流式输出、工具活动、审批、用户输入、取消和历史恢复可验证。
- 多 Session 事件隔离、Token、actor、revision 和路径安全测试通过。
- 暂未实现页面保留且明确占位，不产生假成功。
- FleetOps 品牌文字已替换；未提供的图片素材使用 nanobot 素材并保留替换点。
- 浏览器开发模式、浏览器生产预览和桌面壳开发模式均可重复运行；生产静态资源构建可被桌面壳直接加载。

阶段 7 已完成。nanobot Provider、Channels、Automations、Skills、附件、Fork 和桌面壳中超出本阶段的能力，已分别由 Phase 8.1、8.2、8.3 及桌面交付批次完成或明确纳入对应完成记录；本阶段保留的 unsupported 页面仍是产品边界，不代表未完成。
