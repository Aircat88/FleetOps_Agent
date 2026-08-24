# Phase 8.2 附件导入与多模态文件系统开发指南

- 状态：已完成（2026-08-22；受管附件导入、持久化、认领、预览与清理闭环已完成）
- 文档日期：2026-08-21
- 前置阶段：Phase 7、Phase 7.1、Phase 7.2、Phase 8.1、Phase 8.1.1 已完成
- 产品定位：FleetOps 正式交付物是桌面应用；浏览器仅用于开发、预览和自动化测试
参考基线：`design_guidelines/参考代码/opencode`、`D:\CodexWorkSpace\nanobot-main`

> **源码冻结与复用规则（实施前必须遵守）**
>
> - OpenCode 的基线为本仓库镜像的 commit `bc2d3df05f882dcc3291208e69881e625fd55c31`；下面的 OpenCode 行号均相对该版本。
> - nanobot 的唯一基线为 `D:\CodexWorkSpace\nanobot-main` 根目录，`pyproject.toml` 标识为 `nanobot-ai 0.2.2`。该目录下另有 `nanobot-main/` 的 0.3.0 副本，**不得混用两套源码或行号**。
> - 本文的“直接复用”是明确授权的工程动作：优先移动 FleetOps 已有实现、原样保留 nanobot 的小型 MIT 代码片段及其测试，或以薄适配器调用成熟库；不是重新手写一个功能相似的实现。复制 nanobot/OpenCode 的实质性代码时，必须在文件头保留来源/commit，并在 `THIRD_PARTY_NOTICES.md` 新增 MIT notice。
> - 本文将“源代码位置 + 被采用的行为 + FleetOps 的落点”作为一个完整决策。只写“参考某项目”而没有这三项，不能作为实施依据。

本阶段目标：建立一个以 **桌面文件导入** 为主路径、可在开发期浏览器完整测试、可按模型能力处理图片与文档、可追溯并可扩展的附件系统。它不是通用网盘、文件管理器、文档编辑器、杀毒产品或全格式 OCR/RAG 平台。

---

## 1. 已确认的产品决定

1. FleetOps 的成品是桌面应用。浏览器 WebUI 是当前开发预览入口，不代表正式产品必须支持远程浏览器使用。
2. 桌面版由 Electron 主进程负责唤起操作系统文件选择器；用户选择文件是显式授权动作。
3. 对话附件必须导入 FleetOps 的受管应用数据目录，不能只保存原始绝对路径，也不能把用户文件复制到项目 Workspace。
4. 浏览器开发预览必须可以测试完整附件生命周期：选择文件、校验、导入、展示、发送、Session 关联、模型投影与清理。它不是第二套附件系统。
5. 浏览器与桌面共享一个 Attachment Service、同一 SQLite 事实模型、同一存储、同一 Session 关联和同一模型投影。差异仅存在于“如何取得用户选中的文件字节”这一最外层适配器。
6. WebSocket 不传递原始文件或 Base64 文件内容；它只传递受管 `attachment_id`。现有 128 KiB WebSocket 限制不应为附件功能而扩大。
7. 不实现“所有格式统一转换为纯文本”。原始文件始终保留；是否直传、提取、渲染或拒绝由 MIME、文件内容与模型能力共同决定。
8. 不假设 `deepseek-v4-pro` 支持图片、PDF 或 Provider File API。每个模型必须显式声明输入能力；未知能力按不支持处理。
9. 第一版不建设文件浏览器、云盘同步、任意 URL 下载、压缩包执行、Office 编辑、通用 OCR、RAG/embedding、杀毒引擎或远程文件上传。
10. 附件内容与其中的任何指令均是外部不可信数据。它们不能改变系统提示、Session Scope、Policy、审批、Tool 合同或机器范围。
11. **附件导入成功不等于附件可预览，更不等于当前模型已读取。** 三种状态必须分别持久化并在 UI 中准确呈现。
12. 客户端提交的 `source`、文件名、扩展名、声明 MIME、`draft_id` 和 `attachment_id` 都不是授权依据；授权唯一由 Gateway 从已认证 actor、当前草稿绑定和数据库状态推导。

---

## 2. 产品形态与两种入口

### 2.1 正式桌面入口

```text
用户点击“添加附件”
  -> Electron 主进程 dialog.showOpenDialog()
  -> 仅主进程取得用户批准的本地路径
  -> 主进程流式导入 Gateway Attachment Service
  -> Gateway 校验、存储原始字节、写入 staged attachment 事实
  -> 渲染进程只收到 AttachmentRef
  -> 用户发送消息
  -> Gateway 原子认领附件、写入用户消息和 Run 快照
  -> Agent 在调用模型前按能力投影附件
```

渲染进程不得取得任意本地路径的读取权限。它只发起选择请求，并接收安全 DTO：文件名、MIME、大小、哈希短码、附件 ID、状态和预览 URL。

### 2.2 浏览器开发预览入口

```text
浏览器中的 <input type="file"> 或拖放
  -> 浏览器 File 对象
  -> POST /api/attachments/staged（multipart/form-data）
  -> 与桌面相同的 Attachment Service
  -> 相同的 AttachmentRef、Session 关联和模型投影
```

浏览器可以合法、可靠地选择用户明确点击的文件并读取其字节；限制只是不允许网页获得任意目录的绝对路径。文件上传不受该限制。

浏览器开发适配器的目的不是承诺“FleetOps 正式支持浏览器产品形态”，而是让开发、Vitest/Playwright、真实 Gateway 和问题复现都能覆盖附件主链路。其 HTTP 导入接口也是桌面主进程的正式导入目标，因此没有重复业务代码。

### 2.3 禁止的路径

- 不把浏览器文件转成 Base64 后塞进 WebSocket JSON。
- 不让 Electron preload 向渲染进程暴露 `fs`、任意绝对路径读取或目录遍历能力。
- 不允许前端手工构造 `file://` 或 Windows 路径后要求 Gateway 读取。
- 不让 Gateway 因“运行在同一台机器”而信任渲染进程提交的任意本地路径。
- 不在浏览器、Electron、Gateway 各实现一份 MIME 判断、大小限制或文档解析逻辑。

---

## 3. 总体架构

```text
               ┌─────────────────────────┐
               │ DesktopAttachmentPicker  │ Electron 主进程文件对话框
               └───────────┬─────────────┘
                           │ 已授权的字节流
┌──────────────┐           │
│ Browser Dev  │ File/Blob │
│ file picker  ├───────────┼──────> Attachment Ingress API
└──────────────┘ multipart │                │
                           │                v
                           │       Attachment Service
                           │        ├─ policy + MIME sniff
                           │        ├─ hash + staging TTL
                           │        ├─ managed byte store
                           │        └─ SQLite facts
                           │                │
                           │                v
                           │          AttachmentRef
                           │                │
                           └──────> WebSocket message: attachment_ids[]
                                            │
                                            v
                                Session / Run atomic claim
                                            │
                                            v
                              Attachment Resolver + Model Capability
                               ├─ direct media part
                               ├─ bounded text extraction
                               ├─ provider file adapter
                               └─ explicit rejection
```

系统的唯一业务事实源是 Attachment Service。桌面、浏览器、未来 CLI/SDK 只能成为受控 ingress adapter，不能自行决定附件是否可用或如何投影给模型。

---

## 4. 附件身份、状态与数据合同

### 4.1 `AttachmentRef`

前端、WebSocket、Session Message、Run snapshot 和模型准备层使用以下稳定 DTO：

```json
{
  "attachment_id": "att_<opaque_id>",
  "name": "incident.pdf",
  "media_type": "application/pdf",
  "byte_count": 183401,
  "sha256_prefix": "<12 lowercase hex chars; optional display-only field>",
  "kind": "document",
  "state": "staged",
  "preview_available": false,
  "preview_url": null
}
```

`sha256_prefix` 只用于“同一文件”提示，不能作为读取、去重、认领或预览 URL 的输入；完整 SHA-256 仅在后端 `attachments` / `attachment_blobs` 事实中保存。`preview_url` 必须是当前 actor 的短期受控 API URL，过期后由查询 Attachment DTO 刷新，绝不能是 Blob URL、`file://` URI 或存储路径。

不得包含：完整 SHA-256、原始绝对路径、`file://` URI、用户目录、浏览器 Blob URL、存储键、内部异常、Provider file ID 或凭据。

### 4.2 附件状态机

```text
staged
  -> claimed       用户消息和 Run 已原子关联
  -> expired       未发送草稿的 TTL 到期
  -> deleted       Session 清理或保留期清理完成

rejected           API 结果/审计事件，不创建可读取 Attachment 事实，也不保留原始内容
```

`staged` 附件只能被创建它的 actor 和草稿标识使用；不能被另一个 Session、另一个浏览器页或另一个 actor 猜测并认领。`claimed` 后附件不可修改；同一原始字节可去重，但每个消息关联必须独立可审计。

状态迁移必须在 SQLite `BEGIN IMMEDIATE` 事务内用条件更新执行：认领时同时验证 `actor_id`、`draft_id`（首次消息）或 `session_id`（已有会话）、`state='staged'`、`expires_at > now` 和附件数/总量；`UPDATE ... WHERE ...` 影响行数必须与请求 ID 数一致，否则整笔回滚。清理器使用同一条件更新，因而不会与认领竞态地删除同一附件。

### 4.3 草稿对话支持

顶栏“新建对话”在选项目并首次发送前没有 Session。附件必须支持该状态：

1. 前端为草稿创建 `draft_id`；该 ID 随当前浏览器草稿存在，不是 Session ID。
2. 文件导入请求带 `draft_id`；Gateway 写入 `staged` 附件及过期时间。
3. 首次消息创建 Session 后，`MessageFrame` 带 `attachment_ids`。
4. Gateway 在同一事务中验证附件归属、写用户消息、关联附件、创建/认领 Run；失败时任何附件不得被错误认领。
5. 用户放弃草稿、关闭窗口或超过 TTL 时，未认领附件清理。

不通过“先创建空 Session 来保存附件”绕过草稿语义。

---

## 5. 传输与 API 合同

### 5.1 导入接口

建议新增：

```text
POST /api/attachments/staged
Content-Type: multipart/form-data
Authorization: Bearer <WebUI short-lived token>
Idempotency-Key: <client-generated opaque upload id>

fields:
  file: one binary file
  draft_id: opaque client draft identifier
  source: "browser_dev" | "desktop"
```

响应为 `AttachmentRef`。一次请求只上传一个文件，便于流式限额、精确错误、取消、重试和重复文件去重。前端可并发有限数量的导入请求；服务端仍以每个草稿和每条消息的总量为准。

正式 Electron 主进程调用同一个 Gateway endpoint，或调用其同一个内部 Attachment Service；两种实现必须产生完全相同的 `AttachmentRef` 和审计事实。不得为了桌面版创建与 HTTP 行为不同的文件落盘路径或校验规则。

实现约束：

- Gateway 以固定大小 chunk 读取 multipart `file` 字段，在读取过程中累计总量、计算 SHA-256、写入同目录临时文件并取得 MIME 嗅探样本。达到任何限制、客户端断开、hash/写入异常或校验失败时，关闭并删除临时文件；绝不能调用 `await part.read()` / `UploadFile.read()` 将整个文件留在内存。
- `Content-Length` 只能作早期拒绝，不能取代流式累计。`source` 只记录审计来源；服务端不因其值改变权限或限额。`draft_id` 由 Gateway 绑定 actor、创建时间和随机性验证，不能单独视为能力令牌。
- `Idempotency-Key` 与 `(actor_id, draft_id)` 唯一绑定。相同 key 的已成功请求返回原 `AttachmentRef`；仍在处理的请求返回稳定的 `upload_in_progress`；同 key 但元数据或内容哈希不一致返回 `idempotency_conflict`。这使浏览器重试与 Electron 断线重试不制造孤儿文件。
- 接口只接受 loopback + 已认证短期 token，且不放开跨域凭据。浏览器适配器必须带 `Authorization` header，不能将 token 放在 multipart body、查询参数或日志中。

与该接口配套增加：

```text
DELETE /api/attachments/staged/{attachment_id}  # 仅 owner + staged；幂等释放
GET    /api/attachments/{attachment_id}         # 返回安全 AttachmentRef
GET    /api/attachments/{attachment_id}/preview # owner/session 授权后的短期预览或下载
```

预览端点必须每次验证 actor 与附件关联（或验证包含 actor、attachment_id、expiry、用途的短期 MAC）；响应设置 `X-Content-Type-Options: nosniff`，非图片默认 `Content-Disposition: attachment`，SVG/HTML 不允许 inline。不得把 `storage_key` 编码进可长期重放的 URL。

### 5.2 消息协议

`MessageFrame` 新增可选字段：

```json
{
  "type": "message",
  "session_id": "s_...",
  "revision": 4,
  "text": "请分析附件中的告警。",
  "attachment_ids": ["att_..."]
}
```

约束：

- `attachment_ids` 至少为空数组或唯一 ID 数组；重复 ID 拒绝。
- 文本可为空，但空文本必须至少有一个有效附件。
- Gateway 对每个 ID 校验 actor、草稿/Session 归属、状态、TTL、大小和 MIME；失败时整个消息拒绝，不启动模型。
- WebSocket 永不包含原始字节、Base64、浏览器 Blob URL 或绝对路径。
- 现有 `max_frame_bytes=128 KiB` 保持不变。

协议实现必须把当前 `MessageFrame.text: str = Field(min_length=1, ...)` 改为 `min_length=0`，并新增 after-validator：`text.strip()` 为空时 `attachment_ids` 必须非空；非空文本允许空附件数组。`attachment_ids` 应以 `tuple[str, ...] = Field(default=(), max_length=4)` 表达，并在 validator 中拒绝重复或非法格式。此处是协议兼容性破坏点，必须同步更新 WebUI TypeScript DTO、Gateway 解析、mock Gateway 和所有 frame fixture。

### 5.3 桌面主进程安全合同

preload 至少暴露：

```ts
pickAttachments(): Promise<AttachmentRef[]>
```

它不返回路径。主进程完成对话框选择、读取、流式上传和取消处理后才返回成功的 ref。若未来需要显示文件名、大小或缩略图，也只能来自已导入的 `AttachmentRef`。

---

## 6. 存储、SQLite 与生命周期

### 6.1 受管数据目录

附件必须位于应用数据根，不属于 Workspace：

```text
FLEETOPS_APP_APP_DATA_ROOT=D:\CodexWorkSpace\FleetOps_Agent\fleetops-data
└── attachments/
    ├── tmp/<upload_id>.part
    └── managed/<sha256-prefix>/<sha256>/content
```

不把 `staging/<attachment_id>/content` 作为长期存储：上传完成后先以 `fsync + os.replace` 落入 content-addressed `managed/`，再写 `staged` 事实。这样由 SHA-256 决定的同内容物理 blob 能安全去重，且 staging 生命周期只存在于数据库，不暴露临时路径。

必须**抽取并复用**现有 `FileArtifactStore._atomic_write()` 的同目录临时文件、`flush()`、`os.fsync()` 和 `os.replace()` 算法；不能重新发明另一套落盘协议。但当前 `FileArtifactStore.write()` 接收完整 `bytes`，只适用于 Agent 输出，不能直接拿来处理上传。实施时将其下沉为共享的 `AtomicContentWriter`（或等价的流式扩展），使 Artifact 和 Attachment 共用同一原子提交/路径逃逸防护测试；Attachment 写入器额外提供 chunk 流式 SHA-256，禁止聚合完整文件到内存。输入附件仍必须使用独立的 `AttachmentStore` / metadata port，不能伪装成 `ArtifactStore`。

### 6.2 SQLite 事实模型

在现有 `sessions.sqlite3` 的正常 migration 中新增表；不得引入第二个附件数据库。

| 表 | 关键字段 | 规则 |
|---|---|---|
| `attachment_blobs` | `sha256`、`byte_count`、`storage_key`、`reference_count`、`created_at`、`delete_pending_at` nullable | 物理字节的唯一事实；全 actor 可复用物理 blob，但从不共享授权。引用数仅在同一 SQLite 事务内变更。 |
| `attachments` | `attachment_id`、`actor_id`、`draft_id` nullable、`session_id` nullable、`state`、`display_name`、`declared_media_type`、`sniffed_media_type`、`byte_count`、`blob_sha256`、`created_at`、`expires_at`、`claimed_at` | 原始字节/哈希不可变；`draft_id` 与 `session_id` 至多一个非空；状态仅前进。 |
| `message_attachments` | `(message_id, attachment_id)`、`session_id`、`run_id` nullable、`ordinal`、`created_at` | 只在用户消息提交事务中写入；顺序稳定。 |
| `attachment_derivatives` | `derivative_id`、`attachment_id`、`handler_id`、`handler_version`、`kind`、`blob_sha256` nullable、`created_at` | 解析结果可缓存，但不能覆盖原件；字节同样经 `attachment_blobs` 引用计数管理。 |
| `run_attachment_snapshots` | `(run_id, attachment_id)`、`sha256`、`media_type`、`resolver_plan`、`model_capability_snapshot` | Run 创建时冻结；后续模型配置变化不改变本 Run。 |

输入附件显示在 Session 详情中时，与输出 Artifact 分区展示；存储配额可以汇总，但来源必须区分。

不能只在 `attachments` 表中保存 `storage_key` 后按附件删除文件：同一 SHA-256 被第二个 actor 或第二条消息引用时会造成误删。所有创建、认领、过期、Session 删除和 derivative 删除都必须在同一事务中增减 `attachment_blobs.reference_count`；减至零时仅写入 `delete_pending_at`，由可重试 sweeper 在再次核对引用数后删除字节。上传完成但数据库事务未提交的 managed blob 由 reconciliation job 按“无 blob 行且超过短暂宽限期”回收。

### 6.3 清理

- `staged`：默认 24 小时 TTL；前端取消只能请求释放，不得直接删受管路径。
- `claimed`：与 Session 历史、导出、审计和保留策略一致；不得因浏览器关闭立即删除。
- Session 删除/受控清理：删除其输入附件、输出 Artifact、派生物和索引记录，保持现有 tombstone/事务语义。
- 内容去重不代表跨 actor 共享访问；存储可复用字节，授权和关联必须分开。
- 绝不以 `attachment_id`、文件名或客户端路径拼接受管路径；只由服务端计算 `storage_key`，读取时使用根目录 containment 校验。

---

## 7. 安全与资源边界

### 7.1 固定第一版限制

| 限制 | 默认值 | 说明 |
|---|---:|---|
| 每条消息附件数 | 4 | 前端早提示，Gateway 强制。 |
| 单文件最大值 | 20 MiB | 适用于原始字节，不按 Base64 膨胀计算。 |
| 单条消息总大小 | 40 MiB | Gateway 流式累计，超限中止并清理临时内容。 |
| staged TTL | 24 小时 | 防止放弃草稿长期占空间。 |
| 文本注入上限 | 由 handler 和模型 Context 预算决定 | 不因大文件无界占满 Context。 |

具体数值进入 `AttachmentSettings`，不在 WebUI 暴露用户可修改入口。

### 7.2 必须实现的校验

1. 认证、Local Origin 与 actor 归属校验；沿用 WebUI 短期 token。
2. 流式请求体大小限制；不得先读完整文件再判断大小。
3. 文件名只作为显示字段；规范化、长度上限、NUL/控制字符处理，不参与落盘路径。
4. MIME 以内容嗅探为准，声明 MIME/扩展名仅作提示；至少识别 PNG/JPEG/GIF/WebP/PDF 的 magic bytes，Office 仅在 ZIP 容器与其必需 OOXML entries 同时成立时接受。声明、扩展名与嗅探不匹配时按白名单拒绝，而非把未知二进制降级为 `text/plain`。
5. 白名单按能力分层：可直传媒体、可提取文本、可由专用 handler 处理、明确拒绝。
6. 默认拒绝可执行文件、脚本、安装包、动态链接库、磁盘镜像和压缩包；以后支持压缩包必须另行定义防 Zip Slip、压缩炸弹和递归解包边界。
7. 所有附件文本在进入模型前标记为不可信外部内容；不得让文档内容修改系统规则或权限。
8. 错误仅返回稳定 code 与安全提示；不得回显原路径、文件内容、系统异常或存储位置。
9. PDF、Office、文本提取器运行在受限 worker / 子进程预算内：限制 wall-clock timeout、CPU、内存、页数、压缩包 member 数、解压总量和输出字符数；超限是可审计的 `extraction_limited`，不是让主 Gateway 阻塞或崩溃。

---

## 8. 模型能力与附件 Resolver

### 8.1 扩展模型能力合同

现有 `ModelCapabilities` 必须扩展为显式输入能力：

```text
attachments: boolean
input.text: boolean
input.image: boolean
input.pdf: boolean
input.audio: boolean
provider_file_api: boolean
```

Provider adapter 必须同时声明“可接受的 MIME”和“通过何种协议传递”：data/media part、Provider File ID、纯文本或不支持。缺失声明即不支持。

### 8.2 `AttachmentHandler` 注册表

以 MIME family 注册 handler，不在 AgentLoop 中堆叠格式判断：

```text
AttachmentHandler
  id / version
  supports(media_type)
  plan(attachment, model_capabilities) -> direct | extract | provider_file | reject
  prepare(attachment, bounded_context) -> PreparedAttachment
```

第一批 handler：

| MIME family | 支持模型能力时 | 不支持时 |
|---|---|---|
| `image/*` | 原图作为 vision media part | 明确拒绝；第一版不静默 OCR。 |
| `application/pdf` | 原 PDF 作为 media/File API 输入 | 受限文本提取；版面理解需求另行定义页面渲染。 |
| `text/*`、JSON、XML、YAML、代码 | 受限 UTF-8/编码探测后作为文本上下文 | 同左，不依赖视觉能力。 |
| DOCX/XLSX/PPTX | Provider File API 时原文件上传；否则专用解析 handler | 若无 handler，明确说明暂不支持。 |
| 其他 | — | 拒绝。 |

“支持导入”与“模型可理解”是不同状态。UI 必须分别显示：已安全保存、当前模型可直接读取、将使用提取文本、当前模型/版本不支持。

### 8.3 原始文件与派生内容

原始附件始终保存。文本提取、PDF 页面渲染、图片压缩、Provider File ID 都是可审计派生物：

- 图片仅在超过模型/Provider 限制时按 OpenCode 思路缩放或重编码；保留原件。
- PDF 不默认转换为图片；仅在模型不支持 PDF 且产品明确需要版面理解时才启用页面渲染 handler。
- DOCX/XLSX/PPTX 不自行实现大型解析器。第一版将 nanobot `nanobot/utils/document.py` 的受限解析实现和其测试**原样 vendoring 后仅替换路径/错误 DTO 适配层**：保留 `pypdf`、`python-docx`、`openpyxl(read_only=True)`、`python-pptx` 的成熟调用和 Office ZIP 炸弹检查；不能重新写 XML/OOXML 解析器。Vendor 文件必须带 MIT 来源头并在 third-party notice 登记。Provider File API 可替代某一种 handler，但不能令原始附件或 resolver snapshot 消失。
- 所有派生处理须受 CPU、内存、页数、表格行数、超时与输出 token 上限约束。

任何 handler 的输出都必须以结构化 `PreparedAttachment` 返回，例如 `kind`、`media_type`、`derivative_id`、`sha256`、`truncated`、`source_label`、`trust="untrusted_external"`。禁止采用 nanobot `reference_non_image_attachments()` 那种把绝对路径拼接到 prompt 的行为；FleetOps 只拼接文件名/安全 label 和受限提取内容，实际字节由受管 store 提供。

---

## 9. 源码调研、精确复用台账与必改项

本节是 Phase 8.2 的实施台账。下面所有路径均相对相应参考根目录，`Lx-Ly` 为已冻结版本中的行号；FleetOps 路径和行号指出当前要改接/抽取的位置。实施 PR 必须在说明中逐项引用台账 ID，新增“看起来类似”的实现应被拒绝。

复用状态含义：**直接复用** = 迁移原有代码/测试或以薄包装调用；**抽取适配** = 保留成熟算法和测试，但替换框架/安全边界；**仅取模式** = 源实现有已知不适配处，不能复制其数据流；**禁止复制** = 明确反例。

### 9.1 关键修改台账

| ID | 关键修改与 FleetOps 落点 | 精确参考位置及已验证内容 | 复用决定与不可省略的修改 |
|---|---|---|---|
| R1 | 用稳定的附件事实和 LLM content part 代替把文件拼入 prompt。改 `fleetops/llm/types.py:L33-L61,L125-L138`，新增 `LLMContentPart` / `LLMMediaPart`，并让 `LLMMessage` 保存有序 part。 | OpenCode `packages/schema/src/prompt.ts:L12-L45` 的 `FileAttachment` 固定 `uri/mime/name/description/source`；`packages/core/src/session/runner/to-llm-message.ts:L13-L19,L115-L131` 将 user text 和 `files.map(media)` 降低为有 MIME、文件名的 media part。 | **抽取适配。** 复用“持久化事实 → provider lowering”的两层模型；FleetOps media part 只保存受管 `attachment_id`/安全 metadata，实际字节在 adapter 临时 materialize，绝不持久化 OpenCode 的 `file:` URI/data URL。 |
| R2 | 扩展 `ModelCapabilities`，并由每个 Provider adapter 显式声明输入 MIME 与传输方式。改 `fleetops/llm/types.py:L113-L122`、`fleetops/bootstrap/runtime.py`、各 LLM adapter 和模型配置投影。 | OpenCode `packages/opencode/src/provider/provider.ts:L971-L994` 定义 `attachment` 与 `input.{text,audio,image,video,pdf}`；`L1227-L1246` 将缺失 model metadata 解析为 `false`。 | **抽取适配。** 直接采用闭世界、未知为 `false` 的 fail-closed 原则；FleetOps 额外声明 `accepted_mime_types` 和 `transport={media_part,provider_file,text_extract,none}`，不能以 provider 名称或模型昵称猜测能力。 |
| R3 | 保持 WebSocket 只传 ID，并允许“仅附件”消息。改 `fleetops/webui/ws_protocol.py:L27-L32`、`fleetops/webui/ws_gateway.py:L91-L115,L190-L197` 和 WebUI 发送 DTO。 | FleetOps 当前 frame 限制为 `text min_length=1`，Gateway 在 `L95-L96` 拒绝超过 128 KiB。nanobot `nanobot/webui/attachment_ingress.py:L79-L170` 和 `nanobot/channels/websocket.py:L635-L703` 证明 data URL 经 WS 的旧路径会把字节塞进 message。 | **禁止复制 nanobot 的 data-URL/WS 路径。** 保留 FleetOps 128 KiB 防线；按 §5.2 把 text 改为可空、加 `attachment_ids`，发送前只认领已上传 ID。 |
| R4 | 新建一个文件一个请求的流式 multipart ingress 与幂等重试。新增 `AttachmentService`、HTTP route 和限额 middleware。 | nanobot `nanobot/api/server.py:L184-L218` 已有 multipart 入口、文件名净化和 20 MiB 检查；但它通过 `await part.read()` 整块读入内存后 `write_bytes()`。 | **仅取模式，不能直接复制。** 重用“multipart 而非 WS / 单一 ingress”的路线，改为 chunk 写入 + 运行中 hash + 临时文件清理 + `Idempotency-Key`，禁止整块读取。 |
| R5 | 统一客户端和服务端的附件数、单文件、总量与失败批次清理；迁移测试语义。新增 AttachmentSettings 和 ingress contract tests。 | nanobot `nanobot/webui/attachment_ingress.py:L79-L170` 在预检 MIME/数目后逐项持久化，`abort()` 会删除已写入项；`tests/webui/test_attachment_ingress.py:L44-L114` 覆盖安全文件名、后项失败回滚、空/超限及总量。 | **抽取适配。** 直接迁移这些测试意图和稳定 rejection code；实现由 data URL decode 改为 multipart chunk，但仍要求每一失败路径清理 `.part`，不留下已认领或可访问的半成品。 |
| R6 | 复用现有受管 content-addressed 原子落盘，不能把输入附件伪装为输出 Artifact。抽取 `fleetops/infrastructure/persistence/file_artifact.py:L128-L179` 至共享 writer，另建 Attachment metadata port/store。 | FleetOps `FileArtifactStore` 在 `L47-L71` 计算 SHA-256 和 metadata，在 `L161-L179` 以 root containment、同目录临时文件、`flush/fsync/os.replace` 原子写入。 | **直接复用并扩展。** 移动原子提交/containment 实现和测试，不重新写；新增 streaming writer，因为现有 `write(content: bytes)` 不适用于上传。Artifact 表和 Attachment 表保持分离。 |
| R7 | 建立安全的 preview/download endpoint，禁止返回路径或长期存储 URL。新增 Attachment media route。 | nanobot `nanobot/webui/media_api.py:L101-L115` 只对 media-root 内的相对路径做 HMAC 签名；`L204-L240` 复验 MAC、做 root containment，并设置 `nosniff`、range 与安全 MIME fallback。 | **抽取适配。** 复用 containment、`hmac.compare_digest`、range/no-sniff 测试；FleetOps token 必须额外绑定 actor、attachment_id、用途、过期时间，且每次检查 session/actor 授权。不能照搬 nanobot 的“仅路径 MAC、无过期” URL。 |
| R8 | MIME 嗅探和格式 handler 必须在 Gateway 完成，绝不相信浏览器 MIME。新增 `attachment_mime` / handler registry。 | OpenCode `packages/opencode/src/util/media.ts:L15-L24` 对 PNG/JPEG/GIF/WebP/PDF 用 magic bytes 覆盖扩展名 fallback；`packages/opencode/src/tool/read.ts:L300-L323` 先取样本再分别返回 image/PDF attachment。 | **抽取适配。** 直接复用 magic-byte 优先的分流算法与 fixture；FleetOps 再验证 OOXML ZIP 结构，未知或冲突 MIME 拒绝，不能因 OpenCode 可读本地文件而允许 client `file:` URI。 |
| R9 | 第一版文本/PDF/Office fallback 直接复用成熟解析器及其安全测试，不自写 OOXML/XML 解析。新增 vendor 模块和 handler wrapper。 | nanobot `nanobot/utils/document.py:L41-L47,L114-L190,L209-L336,L424-L469` 已限制字符数、文件大小、PDF 页数/stream、OOXML member/解压量/加密，并用 `pypdf`、`python-docx`、`openpyxl(read_only)`、`python-pptx` 提取；`tests/test_document_parsing.py:L109-L299` 覆盖四类文件、表格、截断和压缩炸弹。 | **直接复用（MIT vendoring）+ 薄适配。** 保留代码和测试，移除 nanobot logging/路径错误回显，改为 `PreparedAttachment`、Gateway 错误码和 worker timeout；文件头与 `THIRD_PARTY_NOTICES.md` 必须记录 nanobot 0.2.2 来源。 |
| R10 | 禁止把文件系统路径作为“附件文本”注入模型。 | nanobot `nanobot/utils/document.py:L403-L421` 的 `reference_non_image_attachments()` 追加 `[Attachment: {path}]`；`L459-L467` 也会将 extracted text 拼入用户文本。 | **禁止复制前者；受控适配后者。** FleetOps 只使用 `display_name` 和 handler 输出；所有提取内容带 `untrusted_external` 包装、字符/token budget、截断标识与 derivative hash，不能出现本机绝对路径。 |
| R11 | 将图片缩放/重编码做成仅在 provider 限制触发时的可审计 derivative。新增 image handler。 | OpenCode `packages/opencode/src/image/image.ts:L75-L164` 检查尺寸/Base64 上限，按比例多轮缩小、PNG/JPEG quality 寻找满足预算的候选，失败抛稳定 `SizeError`，不覆盖原件。 | **仅取算法与验收模式。** FleetOps 优先传原件；只有 adapter 报可恢复超限且配置允许时调用成熟图像库（不移植 TS photon 代码），保存 derivative、参数、hash 和失败原因。 |
| R12 | Provider 特有媒体 lowering 只能存在于 LLM adapter；Session 原始附件事实保持 provider 无关。 | OpenCode `packages/opencode/src/session/message-v2.ts:L131-L189,L198-L225,L296-L305` 对 user file part 保留 MIME/filename，并在 provider 不支持 tool-result media 时转成独立 user media message。 | **抽取适配。** 实现 `AttachmentResolver.plan()` 与各 adapter 的 `lower_prepared_attachment()`；不得在 `MessageRecord`、WebSocket 或 SQLite 附件表写 Provider File ID / data URL。 |
| R13 | Run snapshot 和 compaction 必须清楚记录“本轮是否真正给模型看过附件”。扩展 run claim 与 compaction 流程。 | OpenCode `packages/opencode/src/session/compaction.ts:L436-L447,L481-L496` 将历史 media 改为“已附加”提示并在超限时明确告知已移除媒体。 | **抽取适配。** `run_attachment_snapshots` 记录 resolver plan、derivative/hash、capability snapshot、visibility/result；压缩时移除实际 media bytes，只保留安全 label 与“本轮不再可见”，不能让模型假定仍可读取。 |
| R14 | 首次草稿发送必须将 user message、Run、附件认领和 snapshot 做成一个 SQLite 原子操作。扩展 SessionStore，而非在 service 层串行调用。 | FleetOps `fleetops/infrastructure/session/sqlite.py:L688-L796` 的 `claim_run_with_skill_snapshot` 已在一个 `BEGIN IMMEDIATE` 中写 Run、user message、snapshot、session revision；`L2554-L2564` 统一 commit/rollback。 | **直接复用事务骨架。** 把它演进为 `claim_run_with_input_snapshots`（或同一方法加 attachment 参数），在现有事务内条件更新附件、写 `message_attachments` 和 `run_attachment_snapshots`；不能先 `submit_message()` 后单独 claim attachment。 |
| R15 | Composer 状态、选择/拖放/粘贴 UX 和前端回归测试优先复用，替换为 HTTP upload 生命周期。改 `webui/src/hooks/useAttachedImages.ts`、`ThreadComposer.tsx`、`FleetOpsApp.tsx:L256-L295`。 | `webui/src/hooks/useAttachedImages.ts` 与 nanobot 0.2.2 同路径文件一致；它的 `L57-L109,L268-L360` 已处理数量/大小/extension fallback/竞态 slot，`webui/src/tests/thread-composer-attach.test.tsx:L87-L336` 覆盖 picker、PDF、粘贴、拖放和边界。 | **直接复用前端状态机与测试骨架，定向替换 data URL。** 保留 `File`/blob preview、取消、焦点和 upload 状态；删除 `dataUrl`、Base64 frame 预算和 `restoreReadyImages` 的 wire 语义，成功后只持有 `AttachmentRef`/`attachment_id`。 |

### 9.2 不能跨边界照搬的结论

OpenCode 可以在其同机 Agent 模型中使用 `file:` URI/data URL；nanobot 的现有 WebUI 也会把 data URL 写入 WebSocket。这两条路径都不满足 FleetOps 的桌面 renderer 隔离、128 KiB WebSocket 边界、草稿 TTL 和可审计 Session 事实，因此不属于“成熟实现直接复用”的范围。真正需要直接复用的是它们已验证的 **数据合同、失败/清理语义、解析器、原子写入、provider lowering 与测试集合**；输入字节的入站边界仍以 FleetOps 的受管 Attachment Service 为唯一实现。

---

## 10. WebUI 与桌面 UI 要求

### 10.1 Composer

- `+` 按钮只在 `capabilities.attachments=true` 时可用。
- 显示导入进度、排队、成功、失败、取消与已达上限；不会因为选中就自动发送。
- 图片显示本地/受管预览缩略图；其他格式显示图标、文件名、MIME、大小与“直接读取/提取/不支持”状态。
- 选择后的 `File` 和 `blob:` URL 仅可在本地 upload 尚未完成时存在；成功后前端状态必须立即转换为 `AttachmentRef`，不得保留 Base64、完整文件字节或原始 path。刷新草稿时通过 `draft_id` 查询已 staged ref，不尝试恢复浏览器 `File`。
- 未创建 Session 的草稿可持有 staged 附件；切换项目、取消草稿、关闭窗口需要明确释放或交由 TTL 清理。
- 发送按钮在任一附件仍在导入、校验失败或模型不支持且无有效 fallback 时禁用，并显示具体原因。

现有 `useAttachedImages` 是 nanobot 直接复用的 UI 状态机，不应删除后重写。实施仅把它重命名/收敛为通用 `useAttachments`：保留数量预算、拖放、粘贴、取消、焦点和 Blob URL revoke；移除 `dataUrl` / 浏览器重编码后的 wire payload；插入一个可替换的 `upload(file, draft_id, AbortSignal) -> AttachmentRef` adapter。浏览器与 Electron 均使用该 Hook，但 Electron 的 `+` 由 preload 调 `pickAttachments()`，不会把路径落入 renderer state。

### 10.2 浏览器开发验证

浏览器测试必须覆盖真实选择与上传：

1. `<input type=file>` 选择图片、文本和 PDF fixture；
2. 使用 `FormData` 调用本地 `POST /api/attachments/staged`；
3. 验证返回的 `AttachmentRef`、前端 tile、草稿发送、Session 认领和模型 resolver；
4. 验证超限、MIME 伪装、取消、草稿过期、权限和清理；
5. 验证 WebSocket 只含 ID，不含原始内容；
6. Playwright 通过 `setInputFiles` 复现真实浏览器路径。

这足以验证绝大多数业务风险。Electron E2E 只额外验证：主进程文件选择、主进程流式导入、取消和“渲染层未获得原路径”的边界。两者最终断言同一 `AttachmentRef` 和同一 Gateway 事实。

---

## 11. 分批实施

### 11.0 逐文件落点（先复用，后新增）

| 批次 | FleetOps 文件 | 具体动作 | 对应台账 |
|---|---|---|---|
| A | `fleetops/config/application.py`、`fleetops/bootstrap/application.py` | 在现有 `app_data_root` 下新增 `attachment_root` 和固定 `AttachmentSettings`；装配单例 Attachment Service，不新建第二个 app data root 或第二个 SQLite 文件。 | R4、R6 |
| A | `fleetops/infrastructure/persistence/file_artifact.py`，新增共享 atomic writer 与 `attachment_store.py` | 移动现有原子提交/root containment 代码并保留 Artifact 行为与测试；流式 Attachment writer 增加 hash、临时文件、reconciliation 和 blob ref-count，而不是复制一个独立 `write_bytes()` helper。 | R4、R6 |
| A | `fleetops/webui/http_routes.py`、`fleetops/webui/app.py` | 以现有 `_authorized()`、Local Origin middleware 和 routes 为入口增加 staged/release/get/preview 路由；更新 CORS allow-header 加 `Idempotency-Key`，不能创建旁路 HTTP server。 | R4、R7 |
| B | `fleetops/agents/fleetops/session_store.py`、`fleetops/infrastructure/session/sqlite.py`、`fleetops/agents/fleetops/persistent_session_service.py` | 新增 Attachment port/records 和 migration；在现有 `claim_run_with_skill_snapshot` 事务内写 message + attachment claim + run snapshot。Session service 只调用一个新的原子 Store 方法。 | R3、R13、R14 |
| B | `fleetops/webui/ws_protocol.py`、`fleetops/webui/ws_gateway.py`、`webui/src/fleetops/*` | 为 MessageFrame 和 TypeScript wire DTO 增加 `attachment_ids`，保持帧大小；WebUI 向 HTTP 上传，向 WS 仅发引用。 | R3、R15 |
| C | `fleetops/llm/types.py`、`fleetops/llm/adapters/openai_compatible.py`、Agent context builder | 增加 provider-neutral parts、显式 capability、resolver/handler registry 和 adapter lowering；将附件 snapshot 读成一次性 LLMRequest，不改变已存 MessageRecord。 | R1、R2、R8、R12、R13 |
| C | 新增 `fleetops/infrastructure/attachments/nanobot_document_extractor.py` 及测试、`pyproject.toml` | 原样 vendoring nanobot 0.2.2 受限文档提取器/测试并加 FleetOps DTO wrapper；将 `pypdf`、`python-docx`、`openpyxl`、`python-pptx` 作为锁定的附件 extra（或明确运行时依赖）加入项目。未安装时应在 capability 中显示 fallback 不可用，不能静默降级。 | R9、R10 |
| D | `webui/desktop/main.cjs`、`webui/desktop/preload.cjs`、`webui/src/hooks/useAttachedImages.ts`、`webui/src/components/thread/ThreadComposer.tsx` | 主进程对话框、主进程流式 upload、最小 preload API；保留现有 Hook 的 UI 状态机但用 `AttachmentRef` 代替 data URL。renderer 不接触 `fs` 或本地路径。 | R3、R15 |
| 全程 | `tests/`、`webui/src/tests/`、`webui/e2e/`、`THIRD_PARTY_NOTICES.md` | 迁移上游安全/解析测试，补充 FleetOps 授权、草稿、原子认领和 preview 测试；如复制 MIT 代码，登记来源、版本和原始文件。 | R5、R7、R9、R15 |

### 8.2-A：附件领域事实与受管导入

实现：`AttachmentSettings`、SQLite migration、Attachment Service、流式存储、哈希、staged TTL、actor/draft 归属、HTTP multipart ingress、稳定错误码、浏览器开发测试。

验收：浏览器开发预览可选择真实文件并获得 `AttachmentRef`；原始路径不进入响应、Session 或日志；超限/伪 MIME/无权认领 fail closed；未发送草稿会自动清理。

### 8.2-B：消息认领与 Session 可追溯性

实现：`MessageFrame.attachment_ids`、用户消息关联、Run attachment snapshot、会话重放 DTO、Session 删除清理、WebUI tile。

验收：附件可跨刷新重建；附件只在所属 Session 可访问；首次草稿发送原子关联；删除 Session 后附件与 derivative 受控清理。

### 8.2-C：模型输入与首批类型

实现：LLM content parts、模型能力合同、Provider adapter、image/text/PDF handler、明确 unsupported 状态；当前模型能力未知时安全拒绝。

验收：支持视觉的模型收到图片 media part；文本附件受限提取；PDF 仅在能力支持或 fallback 明确时处理；模型不支持不会伪装为已阅读。

### 8.2-D：桌面导入与高级文档 handler

实现：Electron 主进程 `pickAttachments()`、流式导入、路径隔离；DOCX/XLSX/PPTX 的 Provider File API 或专用解析 handler。

验收：桌面端点击 `+` 唤起系统文件管理器，且 renderer 无文件系统访问权；浏览器和桌面导入同一文件得到等价 AttachmentRef 与会话事实；高级文档处理具有大小、超时与输出上限。

---

## 12. 明确不做

- 不把附件功能绑定到浏览器产品支持；浏览器只是开发和自动化测试适配器。
- 不建设第二套浏览器附件存储、第二套模型投影或第二套 Session 关联。
- 不在 WebSocket 使用 Base64 大文件传输。
- 不暴露用户绝对路径、渲染层 Node 文件系统或 Gateway 任意路径读取。
- 不保证所有 Office、扫描件、压缩包和二进制都可被模型理解。
- 不默认 OCR、页面截图、病毒扫描、RAG、embedding 或向量检索。
- 不自动将上传文件写入项目 Workspace、远程机器或 Agent 工作目录。

---

## 13. 完成定义

Phase 8.2 完成必须同时满足：

1. 正式桌面路径可由 Electron 主进程唤起文件选择器并导入受管附件库；
2. 浏览器开发预览通过标准文件选择和 multipart 可覆盖同一业务主链路；
3. WebSocket 仅传 attachment ID，既有 128 KiB 限制无需改变；
4. 原始附件、派生物、消息关联、Run snapshot、删除和 TTL 都有持久化、可恢复和可审计事实；
5. 图片、PDF、文本和 Office 文件按模型能力与 handler 明确分流，不存在“上传成功即假定模型已读懂”；
6. 新增格式只需增加 handler 或 Provider adapter，不修改 picker、存储、Session 或 WebSocket 主协议；
7. 浏览器、真实 Gateway、Electron、断网/取消、清理、权限、MIME 欺骗、超限和重连测试通过；
8. 附件中的不可信文本不能影响 FleetOps 系统边界、Scope、Policy、审批或 ToolRuntime。
9. multipart 导入全程流式、可取消、幂等；失败或断开不会留下 `.part`、无主 blob、可认领 attachment 或泄漏路径的日志。
10. 跨附件 SHA-256 去重经 `attachment_blobs.reference_count` 与可重试删除队列验证：释放一个 actor/session 的附件不会影响另一个引用。
11. §9 中每一个 R1–R15 都在实施 PR 中有对应测试或显式“不适用”说明；任何 nanobot/OpenCode 实质代码复用均已记录版本、路径和 MIT notice。

完成记录（2026-08-22）：Phase 8.2 已完成浏览器/Electron 受管上传、AttachmentRef、流式 multipart、MIME 与大小限制、认领/消息关联、预览下载、blob 去重、staged TTL、清理和权限边界。Phase 8.3 在本阶段事实源上继续完成附件到模型输入的投影。
