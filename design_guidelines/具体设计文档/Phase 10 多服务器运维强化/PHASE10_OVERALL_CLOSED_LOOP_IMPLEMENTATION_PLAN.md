# Phase 10：FleetOps 能力强化总体闭环实施方案

- 状态：产品决策已冻结，待按批次实施
- 日期：2026-08-26
- 当前基线：Phase 0～9.1B 已完成，Python unit/contract 基线 `465 passed`，Import Linter `2 kept`
- 责任文档：本文负责目标、边界、顺序和总体验收；10.1 负责多服务器与 UI；10.2 负责 Tool 强化

## 1. 结论

FleetOps 当前可以开始 Phase 10 改造，但只能按受控批次开工，不能把“可以改造”理解为以下任一行为：

- 直接登记并操作生产服务器；
- 同时铺开服务器资产、全量 UI、全部 Claude Code Tool 和远程写操作；
- 用新页面或新提示词掩盖后端授权、凭据和主机身份缺口；
- 以 Tool 数量或界面相似度代替端到端验收。

现有单 Agent Loop、Tool Runtime、PreparedAction、Policy、审批、审计、Project、持久 Session、Gateway 和 nanobot 同构 WebUI 均可继续演进。真正的首要工作是把桌面应用生命周期、服务器资产、SSH 身份、凭据和 Project/Session 范围变成同一条可信执行链。

Phase 10 完成后，用户应能在 Windows 本机桌面应用中管理直连 Linux 服务器，在项目中选择服务器，由新会话默认继承项目全部有效服务器，并让 Agent 使用增强后的本地 Tool 和受控远程只读 Tool 完成调查、验证、逐机结果汇总和审计回放。

## 2. 已冻结的产品决策

| 决策 | 冻结结论 | 影响 |
| --- | --- | --- |
| 文档组织 | 新增总体方案，10.1/10.2 保留为专题文档 | 避免三条路线各自扩张，本文是冲突时的上位依据 |
| 首个交付 | 多台直连 Linux 服务器的受控只读调查 | 远程写操作不属于 Phase 10 完成条件 |
| Tool 范围 | 一次性交付文件、Search、Shell、Verification、LSP 五类能力 | MCP、多 Agent、Team、浏览器、调度、通知和 Worktree 退出 10.2 |
| UI 路线 | 保留当前 nanobot 同构主壳；字体、token、组件、图标、动效和响应式从 nanobot 冻结源码直接复用 | 不凭感觉重画，不进行全局换肤或第二套前端 |
| 服务器范围 | 首版只支持直接可达的 Linux SSH 主机 | 不支持 Windows/WinRM、堡垒机、ProxyJump、云发现或 Kubernetes |
| 产品平台 | Windows 本机单用户 Electron + Local Gateway | 不承诺中心化、多用户或跨平台首发 |
| 会话默认范围 | 新会话默认启用项目范围内全部有效服务器 | UI 必须明确展示默认继承，用户可在会话内缩小 |
| 数据迁移 | 一次性硬切；旧 Session 只读，服务器重新登记 | 不保留 YAML/SQLite 双运行时或自动导入 |
| SSH 认证 | 密码、私钥、可选私钥口令 | 不读取宿主 SSH Agent，不支持企业 Vault/硬件密钥 |
| 来源许可 | Claude Code 源码和提示词已有明确内部使用、修改和分发授权 | 仍须记录来源、版本/hash、适配差异和第三方 notice |

任何需要改变上表的实现需求，必须先修订本文并说明迁移、风险和验收变化，不能在下位实现文档或代码中静默改变。

## 3. 三个目标及其闭环

### 3.1 目标一：Tool 功能强化

Phase 10.2 只交付五类能力：

1. 文件：升级 Read/Glob/Grep/Edit/Write 等价语义，不建立重复文件 Tool；
2. Search：同时强化工作区搜索和新增真正的 Web Search provider；
3. Shell：强化 Windows PowerShell 本机执行，提供结构化只读命令路径；远程仍使用受控 argv；
4. Verification：将项目声明的 test/lint/build 从任意 Shell 中分离并形成可审计验证结果；
5. LSP：为 Python 和 TypeScript 提供 definition、references、hover 和 symbol 的首版能力。

闭环不是“Tool 可以被调用”，而是 `schema -> prompt -> effect analysis -> Policy -> execution -> bounded result -> Artifact/Evidence -> completion gate -> test` 全链可验证。

### 3.2 目标二：UI 与服务器管理

保留现有 nanobot 同构的 React/Vite/Tailwind 主壳、设置导航、对话页、响应式布局和 FleetOps 治理时间线。新增四个明确工作面：

1. `Settings > 服务器`：主机和服务器组的管理、测试、信任、归档；
2. `项目详情 > 服务器范围`：项目可用服务器上界；
3. 对话输入区：本会话服务器范围，可从默认全集缩小；
4. Session 详情：授权状态、可达状态、移除授权和显式断开。

视觉实现以 `D:\CodexWorkSpace\nanobot-main\webui` 的冻结源码为默认源。已有 primitives 和组件直接 import；尚未抽出的 Settings/列表/详情/Popover 纯视觉组件按 source/hash 抽取；只有 nanobot 没有对应模式时才允许组合既有组件做最小适配。字体、颜色 token、圆角、阴影、间距、Lucide 图标、按钮 variant、Dialog/Dropdown/Sheet 动效、light/dark 和移动断点均不得凭空另定。

闭环不是“页面存在”或“看起来相似”，而是每个 UI 状态都来自后端事实，所有修改使用 revision/CAS，secret 永不回显，范围变化能立即约束 Agent 上下文和真实 Tool 执行；每个新视觉组件还有 nanobot source/hash、适配 manifest 和浏览器/Electron screenshot 证据。

### 3.3 目标三：多服务器运维强化

首版只支持用户显式登记且身份已确认的直连 Linux SSH 主机。服务器必须经过：

```text
登记非敏感元数据
  -> 提交凭据到 Windows 安全存储
  -> 测试并获得 SSH 主机指纹
  -> 用户带外核验并显式信任
  -> 加入项目范围
  -> 新会话默认冻结项目全部有效主机
  -> RemoteScopeContext 注入安全摘要
  -> 受控只读 Tool 逐次校验范围并执行
  -> 逐机结果、失败、Artifact 和 Audit 回放
```

任一步未完成都不能用模糊的“已连接”状态跳过后续条件。

## 4. 统一架构与所有权

```text
Electron BrowserWindow / Vite browser preview
                     |
                     | same-origin HTTP + WebSocket
                     v
FleetOps Local Gateway (loopback, lifecycle owner)
                     |
                     v
FleetOpsApplication
  |-- Project / Session / Run
  |-- Tool Runtime / Policy / Audit / Artifact / Verification
  |-- ManagedHostService / HostGroupService / Scope services
  |-- Windows SecureCredentialStore
  |-- RemoteConnectionManager -> AsyncSSH -> direct Linux hosts
  |-- SearchPort -> configured search provider
  +-- LspManager -> local Python/TypeScript language servers
```

所有能力共用同一个 `FleetOpsApplication` 和 Tool Runtime：

- Electron main 只管理 Gateway 子进程和最小原生选择器；
- renderer、preload 和 IPC handler 不运行 SSH、Shell 或读取 secret；
- 本机 Tool 使用 ProjectAccessContext/workspace guard；
- 远程 Tool 额外使用 RemoteScopeContext；
- UI 不直接推导权限，服务端 DTO 和 revision 是唯一事实；
- LSP、Search 和 Verification 不能绕开 Policy、审计、输出上限或 Artifact。

## 5. 实施顺序

### 5.1 Batch 10.0：合同冻结与迁移护栏

交付：

- 冻结本文、10.1、10.2 的范围和命名；
- 建立一次性数据库迁移和升级前备份规则；
- 标记旧 Session 为历史只读；
- 建立 secret、host key、scope、Tool contract 和 UI DTO 的测试夹具；
- 记录 Claude Code 与 nanobot 来源、版本/hash、适配点和许可证。
- 建立 Phase 10 nanobot UI manifest，冻结可直接复用的字体/token/primitives/Settings/Thread 组件和参考截图。

退出条件：旧/new 对象删除映射完整，任何临时兼容层都有明确禁止项，不进入功能实现后再讨论双写。

### 5.2 Batch 10.1A：桌面与安全资产底座

交付：

- Electron 生产模式启动、探活并关闭 Python Gateway；
- SQLite `managed_hosts`、凭据引用、主机密钥、服务器组和健康事件；
- Windows 安全凭据存储；
- AsyncSSH 主机密钥 pinning；
- 连接测试、凭据/地址/指纹版本失效和连接池关闭。

退出条件：secret 不进入 SQLite、JSON、模型、Trace、Audit、Artifact、WebSocket 或 DOM；未信任/不匹配的指纹绝不建立产品连接。

### 5.3 Batch 10.1B：UI、项目范围与会话范围

交付：

- 服务器/组设置页；
- 项目服务器范围和组快照 diff；
- 新会话默认冻结项目全部有效服务器；
- 会话缩小范围、Session 详情状态和显式断开；
- Agent context、Tool pool、resolver、authorizer 和 executor 共用范围快照。
- nanobot Settings、列表/详情、Dialog、Dropdown、Sheet、Tooltip、Thread controls 的直接复用和 adaptation manifest。

退出条件：项目 A 无法在 UI、模型上下文、Tool schema、执行结果或审计中观察项目 B 的服务器；范围收缩后旧调用不能启动下一步；三种视口、light/dark、浏览器/Electron 和完整状态矩阵的视觉差异均可追溯到 nanobot source 或已登记适配。

### 5.4 Batch 10.1C：多服务器只读垂直闭环

交付：

- 四机 Docker fixture 通过新资产 API 注册并确认指纹；
- Agent 使用稳定 `machine_id` 并行执行允许的只读 argv；
- UI 逐机展示成功、失败、超时和未知；
- 完整输出进入受管 Artifact，模型仅获得有界脱敏摘要；
- 连接生命周期、取消、关闭和审计闭合。

退出条件：隔离测试环境中的“登记 -> 信任 -> 项目 -> 会话 -> 调查 -> 结果 -> 审计”全链通过。此时仍不自动放行生产服务器。

### 5.5 Batch 10.2：五类 Tool 一次性交付

10.2 是一个发布目标，但内部仍按依赖顺序实现和验收：

1. Tool prompt/snapshot 基础；
2. 文件与工作区 Search；
3. PowerShell、本机只读命令和 Verification；
4. Web Search provider；
5. Python/TypeScript LSP；
6. 五类 Tool 共同的真实任务和回归验收。

10.2 不依赖远程写能力，但必须继承 10.1 已建立的 Session、Project、审计和范围不变量。缺失 provider 或 language server 时返回受控 capability failure，不得用未治理 Shell 或模型猜测降级。

### 5.6 Batch 10.R：生产只读候选评审

它是发布评审，不是新功能批次。只有以下证据同时成立，才可由用户决定是否接入一台低风险生产只读主机：

- 安全资产、指纹、凭据和范围测试全绿；
- 四机集成与 Electron 真机闭环通过；
- 日志、存储、WebSocket、DOM 和 Artifact 的 secret 扫描通过；
- 一台隔离测试机连续完成连接、调查、断开和重启恢复；
- 已准备备份、恢复、升级失败处理和用户可见风险说明。

## 6. 统一状态与失败语义

### 6.1 服务器状态

UI 必须分别显示：`已登记`、`身份已信任`、`最近可达状态`、`项目允许`、`会话已授权`。SSH 连接池是否当前持有 socket 不是授权状态，也不应成为主状态文案。

### 6.2 Tool 失败

五类本机 Tool 与远程只读 Tool 共用以下原则：

- 参数/范围错误：模型可修正，但不能扩大权限；
- capability unavailable：提示配置 provider/server，不使用虚构结果；
- timeout/truncated：保留截断标记和 Artifact 引用；
- unknown effect：不得以另一条等价命令绕过分析；
- partial remote failure：逐机保留事实，禁止总结为整体成功；
- verification failure：任务不能标记完成，除非用户明确接受失败结果。

## 7. 总体验收矩阵

| 目标 | 核心验收 | 证据 |
| --- | --- | --- |
| Tool 强化 | 文件、Search、Shell、Verification、LSP 各有 schema/权限/成功/失败/上限/prompt contract 测试 | unit、contract、e2e、真实模型任务 |
| UI 管理 | 服务器、组、项目范围、会话范围、状态和断开直接复用 nanobot 视觉组件；桌面/窄屏一致 | source/hash manifest、frontend unit、Playwright、light/dark 截图回归、键盘检查 |
| SSH 安全 | 未信任或不匹配指纹阻断，secret 全链不可检索 | integration、存储/日志/DOM 扫描 |
| 项目隔离 | 项目 A 无法观察或执行项目 B 主机 | context、API、Tool、Audit 的负向测试 |
| 默认会话 | 新会话原子继承项目全部有效主机并冻结 revision | service、REST/WebSocket、UI e2e |
| 范围收缩 | 移除主机后上下文、resolver、authorizer、executor 同时拒绝 | 并发 Run 与旧 revision 测试 |
| 多机只读 | 四机并行调查逐机保留终态，部分失败不冒充成功 | Docker SSH/SFTP integration |
| 桌面交付 | Electron 启停 Gateway、关闭子进程、恢复 SQLite 和连接池 | packaged Electron e2e |
| 回归 | Phase 0～9.1B 合同不退化 | Python/frontend 全量门禁、Import Linter |

## 8. 明确不做

Phase 10 不包含：

- 远程任意 Shell、部署、重启、配置写入和批量修复；
- Windows 服务器、WinRM、堡垒机、ProxyJump、云发现和 Kubernetes；
- 本机 SSH Agent、企业 Vault、硬件密钥和团队共享凭据；
- 多用户、组织 ACL、中心化 Gateway 和跨平台发行；
- MCP、多 Agent、Team、TaskGraph、Plan mode、Worktree；
- 交互浏览器、定时任务、monitor、通知、PR 订阅和 remote workflow；
- 全局 UI 换肤、第二套前端或 nanobot 后端接入；
- YAML 与 SQLite 双读、旧 Tool/字段 fallback 或旧 Session 继续运行。

这些能力以后必须各自提供用户场景、权限模型、生命周期和验收，不因 Claude Code 存在同名能力而自动进入 FleetOps。

## 9. 风险和停止条件

| 风险 | 停止条件 | 处理 |
| --- | --- | --- |
| secret 泄漏 | 任一 secret 出现在普通持久化、事件或 DOM | 停止 UI/远程开发，先修复数据流和回归扫描 |
| SSH 身份绕过 | `known_hosts=None` 或自动接受新指纹仍可进入产品路径 | 禁止连接非 fixture 主机 |
| 范围竞态 | 范围收缩后旧 Run 仍能启动远程步骤 | 停止多机发布，补 revision/cancellation gate |
| 10.2 膨胀 | 出现五类之外的新 Tool/子系统 | 移入后续候选，不进入本阶段实现 |
| UI 成为事实源 | 前端本地状态可以扩大服务器授权 | 收回服务端 CAS API，不继续页面堆叠 |
| 兼容层扩散 | YAML、新 SQLite 或旧/new scope 同时决定运行权限 | 回到一次性迁移，删除双运行时 |

## 10. 开工判断与完成定义

### 10.1 现在可以做

- 冻结 schema、API、DTO、错误码和删除映射；
- 实现 Electron Gateway 生命周期；
- 实现 Windows 安全凭据存储和主机密钥 pinning；
- 用 Docker fixture 开发资产、范围、UI 和远程只读链；
- 按 10.2 顺序强化五类本机 Tool。

### 10.2 现在不能做

- 连接生产服务器；
- 开放远程写操作；
- 让 Agent 接受消息中的任意 IP/hostname；
- 在没有 Search provider/LSP server 时用抓搜索页或模型猜测伪装能力；
- 提前实现本文明确排除的 10.2 外能力。

### 10.3 Phase 10 完成定义

只有同时满足以下条件，Phase 10 才能标记完成：

1. Windows Electron、本机 Gateway 和同一 React Bundle 形成可打包、可关闭、可恢复的单一路线；
2. 服务器资产、凭据、指纹、组、Project scope 和 Session scope 具有唯一持久化事实源；
3. 新会话默认继承项目全部有效服务器，用户缩小范围后所有执行层立即一致拒绝；
4. 直连 Linux 多服务器只读调查在四机 fixture 中形成完整证据和审计闭环；
5. 文件、Search、Shell、Verification 和 LSP 五类 Tool 全部达到 10.2 的完成定义；
6. nanobot 同构 UI 增加完整服务器工作流，桌面、窄屏、键盘和状态可访问性通过；
7. 旧 YAML Inventory、明文凭据、`known_hosts=None` 产品路径、旧 `machine_scope` 和环境上下文 Tool 不再参与产品运行；
8. Python、前端、contract、integration、Playwright、Electron、Import Linter 和 secret 扫描门禁通过；
9. 生产只读仍需独立的 10.R 用户放行决定，Phase 10 完成不自动授予生产接入资格。

## 11. 文档所有权

- [Phase 10.1 多服务器运维强化方案](PHASE10_1_MULTI_SERVER_OPERATIONS_INITIAL_PROPOSAL.md)：资产、凭据、主机身份、组、Project/Session scope、UI、SSH 和多机只读。
- [Phase 10.2 Tool 强化实施方案](PHASE10_2_CLAUDE_CODE_TOOL_PARITY_IMPLEMENTATION_GUIDE.md)：文件、Search、Shell、Verification、LSP 的 Tool 合同、工作包和验收。
- [Phase 10.3 服务器运维闭环实施方案](PHASE10_3_SERVER_OPERATIONS_CLOSED_LOOP_IMPLEMENTATION_GUIDE.md)：Phase 10 只读交付后的远程资源 CRUD、ChangeSet、写策略、审批、验证、补偿和审计。它不追溯改变本文的 Phase 10 完成定义，必须按独立评审和发布门禁实施。
- [FleetOps 产品蓝图](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)：当前阶段状态和文档索引。

下位文档不能扩大本文的产品平台、服务器类型、Tool 范围、迁移策略或远程效果边界；若发生冲突，以本文为准并先修订本文。
