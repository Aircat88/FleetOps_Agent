# Phase 10.1：多服务器运维与管理 UI 实施方案

- 状态：产品边界已冻结，待按 10.1A～10.1C 实施
- 日期：2026-08-26
- 基线：Phase 0～9.1B 已完成的当前 FleetOps 工作区
- 本阶段定位：将现有的静态 SSH 演示能力收敛为“用户可管理服务器、项目最小授权、会话可见范围、受控多机运维”的产品能力。
- 上位方案：[Phase 10 总体闭环实施方案](PHASE10_OVERALL_CLOSED_LOOP_IMPLEMENTATION_PLAN.md)

## 0. 单一路线：浏览器预览与桌面应用共用同一条本机执行链

### 0.1 架构决策

FleetOps 只保留一条产品执行链，不为浏览器、Electron 或未来本地打包版分别实现 SSH、PowerShell、凭据、审批或 Agent Runtime：

```text
浏览器预览 / Electron BrowserWindow（同一 React Bundle）
                         |
                         | 同源 HTTP + WebSocket
                         v
FleetOps Local Gateway（本机 loopback，唯一 API 与生命周期入口）
                         |
                         v
FleetOpsApplication -> Tool Runtime -> Policy / Audit / Credential Store
                         |                         |
                         +--> RemoteConnectionManager / pwsh.exe
```

浏览器只是开发预览与调试载体，Electron 是最终的本地应用宿主；二者都只是渲染同一 React UI，并通过同一个 Local Gateway 访问同一个 `FleetOpsApplication`。SSH 和 PowerShell 永远只在 Python 后端进程中运行，不能进入浏览器 renderer、Electron preload 或任意 IPC handler。

首发平台冻结为 Windows 本机单用户桌面应用。跨平台发行、中心化 Gateway、远程浏览器访问和多人共享均不属于 10.1；代码仍通过 Port 隔离系统凭据实现，但不以跨平台适配阻塞本阶段。

### 0.2 打包运行逻辑

1. Electron main process 启动打包后的 Python Gateway 子进程，传入一次性的随机 loopback 端口和运行目录；等待 `/health` 成功后才创建窗口。
2. Gateway 在该端口同时服务 `fleetops/webui/dist` 与 REST/WebSocket；`BrowserWindow` 仅加载该 `http://127.0.0.1:<port>/` 同源地址，生产版禁止 `file://` 和独立 Vite server。
3. Renderer 继续使用现有 HTTP/WebSocket 客户端，不开发 Python IPC、Node SSH 或 renderer Shell 备选实现。Electron preload 只保留文件/目录选择等最小原生 UI bridge。
4. Electron main process 负责子进程健康检查、意外退出提示、窗口关闭后的有序停止和升级前备份；Gateway 负责 Application、SSH 连接池、PowerShell 子进程、审计和 secret store 的完整关闭。
5. 浏览器开发预览仍可通过 Vite proxy 连到同一个 Gateway；这只是开发代理，不是第二条业务路线。

当前 Electron 壳已经加载同一 Bundle，但尚未启动/管理 Gateway 子进程。这是打包工作项，不需要重写 Agent、SSH 或 PowerShell 执行代码。

## 1. 结论：可以开始实施和隔离测试，但不能直接开放生产服务器接入

**可以开始的测试**：使用本机 Docker SSH 演示环境或隔离的测试服务器，验证多台已注册主机的只读诊断、项目授权、会话范围切换、状态展示和审计闭环。

**当前不能直接开放的能力**：让用户在 WebUI 中登记任意生产服务器并由 Agent 执行控制命令。阻塞项不是 Agent 主循环，而是服务器资产管理、SSH 身份校验、凭据保护，以及项目/会话范围在所有远程工具上的强制执行。

因此，Phase 10 的首个可交付版本冻结为“直连 Linux 多服务器受控只读运维”，不是“任意 SSH 远程终端”或“批量自动化变更平台”。写操作可复用既有审批和金丝雀执行框架，但必须在 Phase 10 之外另行评审，不能作为 10.1 的隐藏扩展项。

## 2. 当前基线盘点

| 已有能力 | 当前事实 | 对 Phase 10 的价值 |
| --- | --- | --- |
| Agent、Tool Runtime、Policy、审批与审计 | 每次副作用可冻结为 `PreparedAction`，高风险操作可绑定精确审批并记录审计 | 可承接远程变更的治理链，不需要新建第二个 Agent |
| SSH/SFTP 传输 | `AsyncSSHRemoteAccess` 已支持按主机复用连接、并发上限、密码或私钥、命令超时和 SFTP | 可作为受管连接池，避免业务代码直接调用 SSH |
| 机器清单与拓扑 | `MachineRecord`、Inventory、服务依赖和稳定 `machine_id` 已存在 | 可作为服务器、分组和项目授权的数据模型起点 |
| 多机只读诊断 | `linux_execute_readonly_commands` 可对多个精确主机 ID 并行运行受限 argv 命令，输出限长 | 适合作为首个真实多服务器对话能力 |
| 受控远程写入执行器 | 已有单机金丝雀、分批、验证、未知效果停止和逐步审计 | 后续写操作有可复用底座，但本版不默认暴露 |
| 项目与会话 | Project 有稳定 `project_id`；Session 有持久化 `machine_scope`、`scope_revision` 和项目访问上下文 | 可承接“项目允许什么、会话当前看到什么”的双层授权 |
| WebUI 承载点 | Settings 已有侧栏；对话右上角已有 Session 信息菜单；当前输入区已有机器范围入口 | 不需重做导航和会话页面骨架 |
| 测试条件 | 仓库提供四机 Docker SSH/SFTP fixture 和 integration marker | 可先覆盖真实多机传输，不必连接生产网络 |

### 2.1 已确认的关键缺口

1. **库存是启动时加载的 YAML。** 当前没有服务器、凭据或分组的 WebUI CRUD，也没有相应的持久化表和 API。
2. **SSH 主机身份未校验。** 现有连接使用 `known_hosts=None`，README 与设置页都明确标识为未验证。该实现会接受中间人伪造的主机，不可作为用户登记生产服务器的默认行为。
3. **凭据文件当前为明文 JSON。** `FileCredentialStore` 虽然避免把密钥序列化到普通领域对象中，但保存的 secret 没有加密，Windows 上的 `chmod(0600)` 也不能构成充分保护。
4. **当前远程只读 Tool 未受会话范围强制限制。** `FleetOpsSessionToolAuthorizer` 会直接放行 read-only Tool；目标解析器只验证目标在全局 Inventory 中。因此不能把现有 `machine_scope` 当作项目隔离或服务器授权边界。
5. **环境上下文会返回全局 Inventory。** Agent 能看到所有静态主机，和“项目只知道被选中的组/机器”的目标冲突。
6. **连接状态没有产品合同。** 当前连接池按进程和主机缓存连接，不区分 Session；没有健康探测、最近测试结果、断开原因或连接生命周期 API。
7. **删除、分组、凭据轮换和主机密钥轮换尚无语义。** 若直接物理删除，会破坏历史审计、历史 Run 和审批回放可读性。
8. **当前 Gateway 是单机单 actor 产品。** 这足够支持本机个人运维测试；若将来开放多用户，服务器资产和凭据必须先增加 actor/组织级 ACL，不得共享现有单用户存储。

## 3. Phase 10.1 的目标与非目标

### 3.1 目标

1. 用户在“服务器”设置页登记、编辑、测试、归档服务器，并以密码或私钥建立受信 SSH 连接。
2. 用户可把原子服务器组成显式成员制的命名组；分组是管理便利，不绕过任何授权。
3. 项目只可关联用户明确选择的服务器和服务器组；该项目的新会话默认启用创建时全部有效服务器，并冻结对应项目范围 revision。
4. 会话可以从默认集合中移除具体服务器，也可重新启用仍属于当前项目允许范围的服务器。Agent 上下文、Tool 可见目标和真实执行必须使用同一份会话有效范围。
5. 右上角 Session 详情展示本会话实际授权的服务器及连接状态；用户可移除授权或显式断开连接。
6. 首版只开放受控只读远程诊断。所有跨主机目标必须是稳定 `machine_id`，模型不能凭 IP、主机名或自然语言绕过范围校验。

### 3.2 非目标

- 不提供任意 Shell、交互式终端、端口扫描、跳板机链路、远程桌面或长期后台 SSH shell。
- 不支持 Windows 服务器、WinRM、堡垒机、ProxyJump、云资源发现、Kubernetes 或非直连网络拓扑。
- 不支持宿主 SSH Agent、SSH 证书、硬件密钥或企业 Vault；首版认证仅为密码、私钥和可选私钥口令。
- 不在 10.1 自动执行重启、部署、配置写入、包管理或批量修复；这些属于后续受控写操作阶段。
- 不做云厂商资源发现、CMDB 同步、动态服务发现、嵌套组和跨环境编排。
- 不做跨平台发行、中心化 Gateway、多用户或团队共享服务器资产。
- 不把密码、私钥、私钥口令、非必要的私有网络细节或原始敏感命令输出写入模型上下文、消息、SQLite Session、审计投影或 Artifact；模型只接收已授权服务器的最小安全摘要。

## 4. 核心概念与边界

### 4.1 四个必须区分的状态

“服务器已连接”在产品中至少包含四层意思，不能用一个绿色圆点混为一谈。

| 状态 | 含义 | 保存位置 | 能否让 Agent 执行 |
| --- | --- | --- | --- |
| 已注册 | 用户保存了主机的非敏感地址、端口、账号、主机密钥信任和凭据引用 | 服务器资产库 | 否 |
| 可达 / 不可达 | 最近一次测试或健康探测的传输结果 | 健康状态记录 | 否 |
| 项目允许 | 项目配置中明确包含该主机或其解析后的组快照 | 项目服务器范围 | 否，需会话启用 |
| 本会话已授权 | 当前 Session 的有效主机集合；模型上下文、目标解析和 Tool 执行都只使用它 | Session 服务器范围 | 是，仍受 Tool/Policy 约束 |

SSH TCP 连接池是进程内部实现，不是权限状态。它可以因为性能在短时间内处于 idle，但必须不能在服务器从 Session 范围移除后再次承载该 Session 的命令。

### 4.2 资产层级

```text
Actor（当前本机用户）
  ├─ Credential（只保存引用与安全存储句柄）
  ├─ ManagedHost（原子服务器，稳定 machine_id）
  └─ HostGroup（显式成员：machine_id[]，不支持嵌套）

Project
  └─ ProjectServerScope（选择的主机、组来源与解析后的 host 快照）
       └─ SessionServerScope（本会话当前已授权的 host 集合）
            └─ Agent context / Target resolver / Remote Tool executor
```

`ManagedHost` 是对现有 `MachineRecord` 的替换，不与旧 YAML Inventory 并行运行。每个服务器至少有不可变 `machine_id`、显示名、SSH 地址、端口、登录账号、工作目录、标签、认证引用、主机密钥记录、配置版本和生命周期状态。

### 4.3 组与范围的决策

- 组采用**显式成员**，首版不支持组嵌套、规则匹配或循环依赖。
- 项目选择组时，保存“组 ID、选择时的组版本、解析后 `machine_id` 快照”。组后来新增成员不会静默扩大项目权限；项目页面必须由用户确认“同步组变更”后才更新范围。
- 项目允许范围是上界，会话只能缩小它，不能在输入框或 Tool 参数中扩大它。
- 新 Session 创建时默认启用项目范围内全部有效服务器，并记录 `source_project_scope_revision`；这项默认继承必须在创建界面和 Session 详情中可见，不能用“自动连接”描述。
- 修改项目范围不自动扩大已有 Session。已有 Session 保留原有效范围；用户必须在该 Session 中明确添加新允许的服务器。项目范围收缩则立即从所有活跃 Session 移除超出部分，并撤销相关可复用授权。
- 服务器删除采用**归档**：新项目和新会话不可选择，历史 Run/审计仍显示脱敏快照。真正清除凭据必须是独立、二次确认且无引用的操作。

## 5. 产品体验与 UI 方案

本阶段保留 Phase 7 已形成的 nanobot 同构主壳、Settings、对话布局、移动 Sheet、主题、时间线和响应式规则。这里的“nanobot 同构”不是凭感觉模仿：字体、颜色 token、圆角、阴影、间距、图标、按钮、菜单、弹窗、加载状态、动效和断点都必须先从冻结的 nanobot WebUI 源码中寻找并直接复用。UI 改造只围绕服务器资产和范围工作流增加页面、面板与状态，不进行全局换肤，不引入第二套路由、状态管理或 nanobot 业务后端。

### 5.1 nanobot 视觉与组件直接复用合同

#### 5.1.1 来源优先级

实现任何服务器 UI 前，按以下顺序选择视觉实现：

1. FleetOps 中已经与 nanobot 源文件 hash 一致的组件，直接 import 使用，不复制第二份；
2. nanobot 中已有但 FleetOps 尚未抽出的纯视觉组件，从冻结源码原样抽取或复制，并登记 source path/hash；
3. nanobot 组件包含 Provider、Channel、Automation 等业务语义时，只抽取其纯展示骨架和交互状态，数据和动作改接 FleetOps API；
4. nanobot 确实没有同类组件时，组合现有 primitives，并沿用最近似组件的 class、尺寸、状态和动效；
5. 只有前三步都无法覆盖时才允许新增样式，新增项必须在 UI adaptation manifest 中说明没有可复用源、选择依据和截图差异。

“直接复用”不表示运行时从 `D:\CodexWorkSpace\nanobot-main` 绝对路径加载代码，也不表示复制 nanobot 后端。发布包内只能包含 FleetOps 自己锁定、登记并测试的前端源码和资产。

#### 5.1.2 复用矩阵

| 视觉/交互对象 | nanobot 冻结来源 | Phase 10 用法 |
| --- | --- | --- |
| 字体与排版 | `webui/src/globals.css`、`webui/tailwind.config.js`、FleetOps 已引入的 `@fontsource-variable/noto-sans-sc` | 保持现有 font stack、抗锯齿、CJK 行高、字号/字重层级；不为服务器页面另选字体 |
| 颜色、主题、边框、阴影 | `globals.css` 的 HSL tokens、light/dark、sidebar、scrollbar；`SettingsView.tsx` 的 Settings surface classes | 只使用现有 semantic tokens 和 nanobot 已存在的透明度/阴影组合，不新增服务器专属主题 |
| 桌面/移动 Settings 壳 | `components/settings/SettingsView.tsx` 的 `SettingsSidebar`、section content 和响应式导航 | 服务器入口使用同一侧栏宽度、图标行、active/hover 状态、顶部间距和移动横向导航 |
| 设置分组和行 | `SettingsSectionTitle`、`SettingsGroup`、`SettingsRow`、`ProviderSection`、`ByokSectionHeader`、`ByokEmptyState` | 表单分段、只读详情、空状态和数量标题直接复用；不得再造另一套 Settings 卡片 |
| 资产列表/详情双栏 | `SettingsView.tsx` 的 Automation 列表/详情布局、`AutomationListItem`、`AutomationDetailPanel` 的纯视觉骨架 | 替换为服务器 DTO 和动作；保持列表密度、选中/hover、详情区域、窄屏返回行为 |
| Tabs/筛选/状态 | `SegmentedControl`、`StatusPill`、Settings 搜索与 filter controls | “服务器/服务器组”、状态筛选和计数使用同一控件形态与尺寸 |
| 表单和确认流程 | `components/ui/input.tsx`、`textarea.tsx`、`dialog.tsx`、`alert-dialog.tsx`、Settings 中的 edit/delete dialog | 新增/编辑、信任指纹、归档和危险确认直接复用焦点、overlay、圆角、按钮和开合动画 |
| 按钮和图标动作 | `components/ui/button.tsx`、`tooltip.tsx`、`lucide-react` | 使用 nanobot 已有 Button variant/size；图标按钮配 Tooltip 和 aria-label，不画自定义 SVG |
| 菜单和溢出动作 | `components/ui/dropdown-menu.tsx` | 测试、编辑、移出会话、断开和归档使用同一菜单 padding、focus、fade/zoom 和定位 |
| 移动详情 | `components/ui/sheet.tsx` 与 nanobot mobile Settings/Sidebar flow | 窄屏从列表进入详情 Sheet/页面，不新增自制遮罩或不同的移动导航 |
| 对话区服务器控件 | `components/thread/WorkspaceControls.tsx` 的 picker/menu 视觉与 Composer 底部控制条 | 复用圆角、间距、Dropdown 和选中标记，业务改为 Session server scope |
| 右上角会话详情 | `components/thread/ThreadHeader.tsx`、`SessionInfoPopover.tsx` | 保持圆形 icon button、popover 宽度、分隔、状态行和 hover；内容替换为服务器事实 |
| 加载/状态动效 | `Loader2 animate-spin`、Dialog/Dropdown `animate-in/out`、fade/zoom、`transition-colors`、hover translate | 只在对应状态复用既有动效；遵守 nanobot `prefers-reduced-motion`，不增加装饰性动画 |

当前 `webui/src/components/ui/` 中的 `button`、`dialog`、`dropdown-menu`、`input`、`sheet`、`tooltip`、`separator`、`textarea` 和 `alert-dialog` 已与 nanobot 对应源文件保持 hash 一致，Phase 10 必须继续直接使用。当前 FleetOps 的简化 `SettingsView.tsx` helpers 不是服务器页面的最终视觉基线；实现 10.1B 时应从 nanobot 完整 `SettingsView.tsx` 抽取所需纯视觉组件，避免继续手写近似 class。

#### 5.1.3 禁止凭空设计

- nanobot 已有按钮、输入框、菜单、Popover、Dialog、Sheet、状态 pill 或空状态时，不得新建同用途组件。
- 不得为服务器页面随意新增 hex 颜色、font family、font scale、shadow、radius、motion duration 或 easing。
- 不得用文字圆角按钮替代已有的熟悉图标动作；新增、搜索、更多、断开、编辑、删除等优先使用 `lucide-react` 对应图标。
- 不得把 Settings 页面改成营销式大卡片、仪表盘大数字、嵌套卡片或独立深色运维主题。
- 不得复制 nanobot Provider/Channel/Automation API、状态管理或业务文案；复用的是视觉组件和交互行为，事实仍来自 FleetOps。
- 不得为了快速实现而用 `window.alert/confirm/prompt`、自制 overlay、自制 dropdown 或 CSS 全局补丁替代现有组件。

#### 5.1.4 来源登记和同步

新增 `webui/nanobot-phase10-ui-manifest.json`，每个受影响组件登记：

- FleetOps file；
- nanobot source file 和 source SHA-256；
- 分类：`upstream-identical | extracted-upstream | fleetops-adapter | fleetops-only`；
- 保留的 class/variant/animation；
- 业务适配点和允许的视觉差异；
- 对应 unit、interaction 和 screenshot test。

若 nanobot 源码以后更新，只按 manifest 审阅同步；不得整包覆盖 FleetOps API、Session、Policy 或事件投影。

#### 5.1.5 视觉验收

服务器页面不能仅以“功能可点击”验收。至少固定以下截图与交互矩阵：

| 视口/宿主 | 主题 | 必测画面 |
| --- | --- | --- |
| `1440x900` 浏览器 | light/dark | Settings 服务器列表+详情、编辑 Dialog、项目范围 |
| `1280x800` Electron | light/dark | 相同内容与 BrowserWindow chrome/inset，不能出现额外尺寸漂移 |
| `390x844` 浏览器/Electron | light/dark | Settings 横向导航、列表、详情 Sheet、会话服务器菜单 |

每种画面覆盖 loading、empty、normal、hover/focus、disabled、validation error、untrusted fingerprint、host-key mismatch、unreachable 和 archived。使用同一 fixture 同时渲染 nanobot reference surface 与 FleetOps server surface，检查字体、行高、间距、圆角、阴影、icon size/stroke、overlay、开合动效和响应式结构；所有视觉差异必须能追溯到 manifest 中的 FleetOps 业务适配，不能以“总体差不多”通过。

### 5.2 导航与页面位置

在 Settings 侧栏新增一级入口“服务器”，位于“Skills / Memory”之后、“System”之前。它是资产管理面，不应塞入聊天输入区或项目侧栏的二级菜单。

项目详情增加“服务器范围”页签；会话操作保留在聊天输入区的机器范围菜单，并在右上角详情菜单中呈现状态。三处职责如下：

| 位置 | 用户意图 | 允许动作 |
| --- | --- | --- |
| Settings > 服务器 | 管理资产和连通性 | 新增、编辑、测试、归档主机；管理组成员 |
| 项目详情 > 服务器范围 | 决定项目可使用什么 | 选择主机/组、同步组变更、查看有效上界 |
| 聊天输入区 | 决定本次会话可知道什么 | 查看默认继承的全部有效主机，并在项目允许范围内添加/移除主机 |
| 右上角 Session 详情 | 查看并控制当前事实 | 查看授权与状态、移除会话授权、显式断开 |

### 5.3 服务器设置页

页面使用 nanobot Automation Settings 的列表/详情双栏视觉骨架：一个紧凑资产列表和右侧只读详情面板，不使用嵌套卡片。桌面端左侧为可搜索列表，右侧为详情；新增和编辑复用 nanobot Settings 的 Edit Dialog 形态，信任指纹和归档分别复用 Dialog/AlertDialog；窄屏复用 Settings/Sheet 的列表到详情流。列表每行显示：状态点、显示名、`user@host:port`、标签/组数、最近测试时间和溢出菜单。

顶部提供搜索、状态筛选、`+` 图标按钮（新增服务器）与“新建组”命令按钮。常用动作必须可用键盘访问，颜色不作为唯一状态信息。

新增/编辑表单分段为：

1. **识别**：显示名、可选角色、标签；`machine_id` 服务端生成且不可编辑。
2. **SSH**：地址、端口（默认 22）、用户名、远程工作目录、连接和命令超时。地址不接受 URI、内嵌账号或控制字符。
3. **认证**：密码或私钥；私钥可有单独口令。已保存凭据只显示“已配置、最后更新于”，永远不可回显。
4. **主机身份**：首次测试返回算法和指纹，用户通过带外渠道核对后显式“信任此指纹”；指纹不匹配时红色阻断，不提供自动覆盖。
5. **连接测试**：执行最小 SSH 握手和固定只读探针，不运行模型生成的命令。结果显示可读状态、耗时、时间、错误类别和已验证指纹，绝不显示密码或私钥。

保存和测试分离：用户可以先测试未保存的表单值，再明确保存。测试通过不等于主机已被任何项目或会话授权。

### 5.4 服务器组

“服务器组”与“服务器”在同一设置页使用 tabs。组列表显示名称、成员数、引用该组的项目数、版本和最近更新时间。编辑组时可按名称、地址、标签和状态筛选原子服务器，以复选框选择成员。

删除组只删除逻辑分组，绝不删除成员服务器。若被项目引用，操作前显示受影响项目，并要求用户选择“保留旧的项目主机快照”或先移除引用；首版默认保留快照，避免意外丢失可用范围。

### 5.5 项目服务器范围

项目详情页分为“已选组”“单独服务器”“有效服务器”三段。前两段反映选择来源，第三段展开最终的稳定主机清单并展示最后测试状态。

选择一个组后，在确认栏清楚列出本次会新增和移除的主机数与名称；同步组变更同样显示 diff。项目范围变更带 `expected_revision`，避免两个浏览器标签页互相覆盖。项目被归档时范围只读。

### 5.6 会话范围与右上角详情

聊天输入区的“机器范围”控件改为“本会话服务器”，只列出该项目允许的有效服务器。它显示“已授权 N 台”，而不是模糊的“已连接 N 台”。从这里移除服务器会立即：

1. 更新 Session 范围和 `scope_revision`；
2. 让后续 Agent 上下文不再包含该服务器；
3. 拒绝该服务器的后续目标解析与 Tool 执行；
4. 撤销绑定旧范围的可复用授权；
5. 取消或阻止与旧范围冲突的运行，避免范围变更竞争。

右上角的 Session 信息菜单新增“本会话服务器”区块，每行包含：可访问名称、状态文字、状态点、最后检查时间和溢出菜单。状态含义固定为：

- 绿色 `可达`：已验证身份，最近探测或实际命令成功；
- 红色 `不可达`：最近探测/命令失败，附安全错误类别；
- 灰色 `未知`：从未测试、状态过期或尚未尝试；
- 黄色 `检查中`：当前正执行连接测试或健康检查。

该区块中提供两个不同的动作：

- “从本会话移除”：撤销权限和上下文可见性，默认动作；
- “立即断开 SSH”：关闭该主机在连接池中的底层通道，供用户有明确网络断开诉求时使用。

不采用“用户关闭后 Agent 不知道，但后台仍保持该 Session 可用连接”的语义。逻辑移除后，空闲连接最多只能在受控 TTL 内被动保留以完成传输清理，且不得再用于已撤销 Session 的任何调用；默认应尽快关闭。界面只能把它称为“后台连接正在清理”，不能显示为仍已连接。

## 6. 授权、连接与执行合同

### 6.1 可信执行流

```text
用户选择项目范围 / 会话范围
        |
        v
服务端计算并冻结 RemoteScopeContext（稳定 machine_id、scope_revision）
        |
        +--> Context assembler：在每个 Run 开始时直接注入本范围服务器和组摘要
        +--> Tool pool：仅装配当前范围可用的远程 Tool；无服务器时不装配
        +--> Target resolver：目标必须属于本范围
        +--> Session authorizer：所有远程 Tool（含只读）再次校验本范围
        +--> Remote adapter：按 machine_id 从 ManagedHostDirectory 获取连接规格与凭据引用
        +--> Audit / Tool result：记录 machine_id、范围版本和安全结果
```

这条链必须有同一个服务端计算的范围快照。模型输入中的主机名、IP、群组名、`target_ids` 和地址均不能构成授权依据。名称有歧义时，Agent 必须询问，不得猜测或选择“全部”。

### 6.2 Session 状态机

| 事件 | 允许结果 | 禁止结果 |
| --- | --- | --- |
| 创建 Session | 原子读取项目当前有效范围，默认启用全部有效主机并冻结项目 scope revision | 从其他项目/全局目录带入主机，或与项目范围修改形成半旧半新的集合 |
| 启用服务器 | 仅从当前项目有效范围选择，并产生新 `scope_revision` | 输入 IP/ID 绕过项目范围 |
| 移除服务器 | 立即拒绝后续访问，撤销范围绑定授权 | 已在排队的 Tool 继续以旧权限启动 |
| 变更范围时有活动 Run | 先取消/等待到安全检查点，再 CAS 更新范围 | 并发修改后静默执行旧范围的命令 |
| 连接测试失败 | 保存安全错误分类和时间，可重试 | 把原始认证资料或完整异常回显给模型 |
| 服务器归档 | 新建范围不可包含；历史可读 | 擦除审计中的服务器身份快照 |

每一个远程 Tool 都必须在开始执行前重新比较其 `target_ids` 与当前有效范围和 `scope_revision`。只读不再是跳过范围校验的理由；“无副作用”不等于“可读取任意生产主机”。

### 6.3 主机身份、凭据与网络边界

1. **主机密钥固定（pinning）是上线前置条件。** 首次测试只返回指纹供用户核验；显式确认后保存 `algorithm + fingerprint + address + port`。以后每次 SSH 均严格校验。变更需显式轮换流程并留下审计记录。
2. **凭据不得再落入明文 JSON。** 首发 Windows 使用独立 `SecureCredentialStore` Port，默认实现采用 DPAPI 保护的受管 secret blob；数据库只保存 `credential_id`、种类、版本、创建/轮换时间和安全存储句柄。Credential Manager 可在验证容量和备份语义后作为替代 Adapter，但不能形成第二份凭据事实。跨平台 keyring 不属于 10.1。
3. **只允许 Agent 调用已登记的 `machine_id`。** 注册表单可以使用可配置的网络允许范围；运行期不能把用户消息中的任意 `host:port` 传给 SSH。
4. **密码、私钥和私钥口令只在提交时传输到本机 Gateway 并立即写入安全存储。** 所有 GET、事件、日志、异常、审计、Trace、模型消息和页面重新加载数据均不可返回它们。
5. **错误分类而非泄漏细节。** UI/Tool 只使用 `host_key_untrusted`、`host_key_mismatch`、`authentication_failed`、`connection_timeout`、`connection_refused`、`transport_failed` 等安全码；诊断细节只在受保护的本机运维日志中以脱敏形式保留。
6. **连接池按资产和认证版本隔离。** 服务器编辑、凭据轮换、主机密钥变更、归档或用户显式断开都必须使旧连接失效并关闭，不能复用旧身份的会话。
7. **首版只连接直连 Linux SSH 主机。** 连接规格不接受 jump host、proxy command、WinRM 或用户自定义传输命令；认证种类只接受密码、私钥和可选私钥口令。

## 7. 数据模型与 API 初稿

### 7.1 持久化对象

服务器资产库是 SQLite 中唯一的产品运行时来源。现有 YAML Inventory、加载器和启动配置不作为导入源、回退源或兼容模式保留；测试改为直接构造受管主机 fixture。

| 对象 | 关键字段 | 说明 |
| --- | --- | --- |
| `managed_hosts` | `machine_id`、`actor_id`、`display_name`、`address`、`port`、`username`、`working_directory`、`credential_id`、`host_key_id`、`status`、`revision` | 非敏感连接元数据；归档而非直接删除 |
| `host_credentials` | `credential_id`、`actor_id`、`kind`、`secure_handle`、`version`、`rotated_at` | 不含 secret 内容 |
| `host_keys` | `host_key_id`、`algorithm`、`fingerprint`、`verified_at`、`rotated_at` | 一台主机可有受控历史，但仅一个当前可信键 |
| `host_groups` | `group_id`、`actor_id`、`display_name`、`revision` | 显式命名组 |
| `host_group_members` | `group_id`、`machine_id`、`added_at` | 首版无嵌套 |
| `project_server_scopes` | `project_id`、`revision`、`source_kind`、`source_id`、`resolved_machine_ids` | 记录选择来源与解析快照 |
| `session_server_scopes` | `session_id`、`machine_id`、`source_project_scope_revision`、`enabled_at` | 当前会话授权集合；替换并删除现有 `machine_scope` |
| `host_health_events` | `machine_id`、`kind`、`status`、`checked_at`、`latency_ms`、`safe_error_code` | 测试和实际连接的安全状态历史 |

所有可编辑对象使用 revision/CAS。审计记录保存当时的显示名和 `machine_id` 快照，不能依赖未来的可变名称反查。

### 7.2 最小服务边界

- `ManagedHostService`：资产、凭据引用、指纹信任、健康测试、归档与安全 DTO。
- `HostGroupService`：组及显式成员，返回变更影响的项目数。
- `ProjectServerScopeService`：项目选择来源、解析快照、同步 diff、项目收缩传播。
- `SessionServerScopeService`：范围 CAS、运行冲突控制、授权撤销和事件通知。
- `RemoteConnectionManager`：连接池、主机密钥验证、凭据版本失效、显式断开、idle TTL；由现有 `AsyncSSHRemoteAccess` 演进，Tool 不直接管理连接。

建议的 Gateway 路由包括：

```text
GET    /api/managed-hosts
POST   /api/managed-hosts
PATCH  /api/managed-hosts/{machine_id}
POST   /api/managed-hosts/{machine_id}/test
POST   /api/managed-hosts/{machine_id}/trust-host-key
POST   /api/managed-hosts/{machine_id}/disconnect
DELETE /api/managed-hosts/{machine_id}                 # 归档

GET/POST/PATCH/DELETE /api/host-groups[/{group_id}]
GET/PUT  /api/projects/{project_id}/server-scope
POST     /api/projects/{project_id}/server-scope/sync
GET/PUT  /api/sessions/{session_id}/server-scope
POST     /api/sessions/{session_id}/servers/{machine_id}/disconnect
```

所有响应均使用脱敏 DTO；凭据提交和主机密钥确认均使用写入专用 request model，绝不复用详情 DTO。删除现有 WebSocket `session.controls.machine_scope` 合同，直接以带版本和明确动作语义的 `server_scope` 合同替换；不保留双读、字段别名或 fallback。

## 8. Agent 对话行为

当项目没有有效服务器或会话未启用服务器时，远程 Tool 不应进入可用工具集，Agent 应明确说明当前会话未授权服务器。启用后，模型只获得如下安全摘要：显示名、稳定主机 ID、角色、标签、受信状态和最近连通状态；不获得密码、私钥、完整私有网络拓扑或其他项目服务器。

处理“访问 xxx 机器”时：

1. 先按当前会话摘要匹配显示名/标签；
2. 唯一匹配时只使用稳定 `machine_id` 调用当前 Tool pool 中的远程诊断 Tool；
3. 多个匹配、未匹配或服务器不在范围时，要求用户确认或在会话范围中显式添加；
4. 首版只执行可治理的只读诊断命令；涉及变更时生成计划和审批说明，但不执行远程写入。

不要把“服务器组”直接作为远程命令目标。组只在服务端解析为冻结的 `machine_id` 集合，执行结果必须逐机显示成功、失败、超时或未知，禁止把部分失败总结成“组已完成”。

## 9. 实施分批与验收门槛

### 9.1 推荐分批

| 批次 | 交付 | 放行条件 |
| --- | --- | --- |
| 10.1A 桌面、安全与资产底座 | Electron Gateway 生命周期、SQLite 资产/组/范围模型、Windows 安全凭据存储、主机密钥 pinning、测试 fixture 重建 | Gateway 可有序启停；密码不再进入 JSON 文件；指纹不可信时绝不连接 |
| 10.1B 设置与项目范围 | 服务器/组页面、连接测试、项目范围与变更 diff、CAS、审计 | 资产 CRUD 无 secret 泄漏；组变化不静默扩大项目权限 |
| 10.1C 会话与只读 Agent | 新会话默认继承项目全部有效服务器；`RemoteScopeContext` 直接注入、动态 Tool pool、所有远程 Tool 范围校验、详情状态与显式断开 | 项目 A 无法观察或调用项目 B 的服务器；四机测试通过 |
| 10.2 五类 Tool 强化 | 文件、Search、Shell、Verification、LSP 一次性交付；远程 Tool 全部消费 10.1 范围 | 五类 Tool 不绕过 workspace、服务器信任、范围、Policy 和审计 |
| 后续受控远程写操作（不属于 Phase 10） | 仅限声明式操作、审批、单机金丝雀、验证与停止规则 | 必须另行产品评审，不由 Phase 10 自动放行 |

### 9.2 必测场景

1. 四台 Docker 测试机可被注册、逐一指纹确认、分组成两个组，并可在项目中选择不同范围。
2. 项目 A 选择 `web` 组、项目 B 选择 `db` 组时，两边的上下文、服务器列表、Tool schema/结果和审计都不泄漏另一组主机。
3. 一个会话移除主机后，旧 `machine_id` 的只读 Tool 调用也被拒绝；正在运行的相关调用不会在范围变更后启动下一步。
4. 组新增成员后，已绑定项目不会自动获得该主机；同步前后的 diff 和确认可测试。
5. 首次指纹、错误指纹、指纹轮换、认证失败、超时和连接拒绝均有可理解但不泄密的状态。
6. 保存、编辑、测试、Session 信息、Trace、Audit、Artifact、WebSocket frame 和浏览器 DOM 中均检索不到密码、私钥或口令。
7. 状态展示同时包含文本和图标/颜色；键盘、窄屏和屏幕阅读器可读取服务器名称、授权状态、连接状态与断开动作。
8. 服务器归档后，历史 Session 仍可回放，新的项目范围和会话选择器不再提供该服务器。
9. 连接池在凭据/指纹/地址变更、归档、会话撤销和应用关闭时关闭旧连接，不会跨旧范围复用。

## 10. 已冻结决策与实施期配置项

### 10.1 已冻结决策

1. 首版认证仅支持密码、私钥和可选私钥口令，不支持本机 SSH Agent。
2. 首版只支持 Windows 本机单用户桌面应用连接直连 Linux SSH 主机。
3. 新 Session 默认启用创建时项目范围内全部有效服务器，并冻结项目范围 revision。
4. 采用一次性不兼容迁移：不导入旧 YAML Inventory，旧 Session 只读，用户重新登记服务器。
5. Phase 10 只开放远程只读调查；远程写操作另行评审。
6. UI 保留 nanobot 同构主壳，只增加服务器、组、项目范围、会话范围和状态工作流。

### 10.2 不改变架构的实现期配置项

以下数值可在实现批次中通过安全测试确定，不再阻塞开工：

- 主机测试状态的过期时间；首版不增加主动后台轮询，只在用户测试或实际 Tool 调用时更新。
- 连接 idle TTL、命令 timeout、并发上限和输出上限。
- 可登记网络的本机受管 allowlist；模型、项目和用户消息均不能修改它。
- DPAPI secret blob 的备份/恢复提示和不可恢复错误文案。

这些配置只能在上位安全边界内收紧或调参，不能借配置加入 SSH Agent、跳板机、远程写、多用户或新传输协议。

## 11. 方案冻结前的判断

Phase 1-9 已让 FleetOps 拥有足够成熟的 Agent、会话、工具治理、项目隔离、审计和 SSH 传输基础，**足以启动 Phase 10 的隔离多服务器只读测试**。但当前静态 Inventory、未验证 SSH 身份、明文凭据文件，以及 read-only Tool 尚未执行会话范围校验，构成明确的生产阻塞项。

Phase 10.1 应先把服务器当作受治理的资产，而不是聊天中的任意 SSH 参数。完成 10.1A-10.1C 的安全与范围闭环后，“注册服务器 -> 确认指纹 -> 组 -> 项目选择 -> 新会话默认继承 -> 会话缩小范围 -> Agent 只读调查 -> 右上角状态与断开 -> 审计回放”路径才构成可靠的多服务器运维入口。

## 12. 一次性迁移与删除清单

### 12.1 不兼容迁移原则

Phase 10 是一次性切换，不提供旧 Inventory/YAML 与新资产库并存、读旧写新、字段别名、自动导入、运行时 fallback 或旧 Tool 调用自动转换。升级前可由用户导出历史记录；升级后旧 Session 只允许作为历史文本查看，不能继续产生 Run 或远程调用。用户需在新“服务器”页面重新登记测试/生产主机、重新核验指纹，并重新为项目配置服务器范围。

| 旧运行时对象 | 新运行时对象 | 处理 |
| --- | --- | --- |
| `YamlInventoryRepository`、`inventory_path`、全局 `InventoryService` | `ManagedHostDirectory`、`ManagedHostService` | 删除旧模块和启动配置；新库是唯一来源 |
| `MachineRecord` | `ManagedHostRecord` | 替换，不做双模型适配 |
| `fleetops_get_environment_context` | `RemoteScopeContext`（每个 Run 直接注入） | 删除 Tool、提示词和注册项，不以另一个“列出全部机器”Tool 替代 |
| `InventoryTargetResolver` | `SessionHostScopeResolver` | 替换；解析必须读取当前 Session 范围 |
| Session `machine_scope`、`set_machine_scope`、`session.controls.machine_scope` | `SessionServerScope`、`server_scope` API/event | 删除旧字段、WebSocket frame、UI 控件数据源和测试 |
| `workspaces.machines` | `/api/managed-hosts` 与项目/会话 scope DTO | 替换浏览器数据源，前端不再读取静态机器列表 |
| `linux_execute_readonly_commands`、`linux_execute_controlled_commands`、`sftp_*` 的旧 Inventory 依赖 | 新的 scoped remote Tool 实现 | 保留“受控 argv/审批/SFTP”能力，但以新 Tool contract 和依赖重写，不做旧名称或参数兼容 |
| demo YAML | 直接构造 ManagedHost 测试 fixture | 仅测试代码保留样例事实；不进入产品运行时 |

### 12.2 新的远程上下文与 Tool 规则

`RemoteScopeContext` 由服务端从 ProjectServerScope 与 SessionServerScope 构造，冻结在 Run 开始时。它只包含模型完成任务所需的安全摘要：`machine_id`、显示名、角色、标签、组名、受信状态和最新健康状态；SSH 地址、端口、账号、凭据引用、主机指纹和其他项目服务器不进入模型上下文。

不再让模型先调用 `fleetops_get_environment_context` 才知道可以操作的机器。范围摘要已在上下文内，远程诊断 Tool 仅接受其中的稳定 ID；运行期还会再次按当前 scope revision 校验，防止旧 Run、伪造 ID 或范围收缩后的调用越权。

### 12.3 10.2 的能力收益与约束

实施 10.2 会提升 Agent 的通用问题解决能力：高频本机只读命令可正确分类，文件和工作区搜索更精确，Web Search 提供可追溯来源，Verification 形成正式验证事实，LSP 提供代码语义导航。这对多服务器运维的直接收益是更少无效探测、更可靠的逐机证据汇总，以及更严格的失败和验证表达。

但 10.2 不会替代 10.1。服务器是否可信、项目能否看见主机、会话能否访问主机、远程命令是否可执行，仍完全由 10.1 的 `ManagedHostDirectory + RemoteScopeContext + Policy` 决定。10.2 的文件、Search、Shell、Verification 和 LSP Tool 不能重新发现全局机器、接受任意远程地址或扩大当前范围。
