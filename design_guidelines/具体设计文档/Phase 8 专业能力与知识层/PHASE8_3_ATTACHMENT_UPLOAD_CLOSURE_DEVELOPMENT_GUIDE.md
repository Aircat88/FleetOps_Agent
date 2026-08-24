# Phase 8.3 文件上传闭环与模型输入修复开发指南

- 状态：已完成（2026-08-22；Resolver、模型输入、取消、文档准备、Electron 边界与验证闭环已完成）
- 文档日期：2026-08-22
- 前置阶段：Phase 8.2-A/B 附件导入、持久化和消息认领基础
- 目标：修复附件未进入模型、交互取消后 Session 卡死、附件状态与模型能力脱节，完成文件上传到模型可用输入的闭环
- 产品定位：FleetOps 正式交付物是桌面应用；浏览器仅用于开发预览、自动化测试和问题复现
- 参考基线：`D:\CodexWorkSpace\nanobot-main`（nanobot-ai 0.2.2）、`design_guidelines/参考代码/opencode`（冻结 commit `bc2d3df05f882dcc3291208e69881e625fd55c31`）

## 1. 基线证据与问题判定

证据来源：`fleetops-data/sessions.sqlite3`、`fleetops-data/trace/runtime.jsonl`、`fleetops-data/audit/audit.jsonl`。数据库事实、Run trace 和审计事件以同一 `session_id`/`run_id` 对齐。

### 1.1 图片上传成功，但模型没有收到图片

现场附件事实：

| 事实 | 值 |
|---|---|
| attachment | `att_7b490870cf05463a8cc2cb585ff0fb3c` |
| MIME | `image/jpeg` |
| 状态 | `claimed` |
| Run | `r-26b82660563a447089c0e74f5ee60d39` |
| model | `gpt-5.6-terra` |
| snapshot | `resolver_plan='pending'` |

Run trace 显示：

1. LLM 请求完成后产生 `fleetops_request_user_input`；
2. 交互内容明确表示当前消息没有可读取的图片附件；
3. trace 中没有图片 media part、Provider File ID、临时 materialize 或图片解析事件；
4. 说明附件已经完成“上传、认领、快照”，但没有完成“附件事实 → LLM content part → Provider 请求”的投影。

结论：问题不在上传落盘，也不在 `attachment_ids` WebSocket 传输，而在 8.2-C 尚未实现的 Attachment Resolver 和 Provider lowering。

### 1.2 文本上传成功，但模型读取了 Workspace 文件

现场附件事实：

| 事实 | 值 |
|---|---|
| attachment | `att_5a9057df2133485696fe737a7c885ab6` |
| MIME | `text/plain` |
| 状态 | `claimed` |
| Run | `r-64b3baefcc354afa86f9ae579c1f2403` |
| model | `deepseek-v4-pro` |
| snapshot | `resolver_plan='pending'` |

Run trace 和消息记录显示：

1. 模型首轮调用 `list_files`；
2. 随后调用 `read_file`；
3. 最终回答引用 Workspace 中的 Markdown 文件，而不是 `attachment_id` 对应的受管附件；
4. 用户消息的 `protocol_json` 有 `attachment_ids`，但 LLM 历史只有普通文本和工具消息。

结论：附件引用停留在 Session/Run 持久化层，Agent context builder 没有把附件准备结果加入 LLM 请求；Workspace 工具因此成为错误的替代路径。8.3 必须禁止该替代路径。

### 1.3 交互回答后手动终止，Session 仍停在等待交互状态

现场状态：

| 时间 | Run/状态 |
|---|---|
| 08:54:23 | `r-26b826...` 发出 `user_input_requested` |
| 08:55:04 | 用户回答“终止对话”，交互记录变为 `answered` |
| 08:55:04 | 继续 Run `r-d101...` 启动 |
| 08:55:08 | 用户点击停止，Run 变为 `cancelled` |
| 08:55:08 | Session 仍为 `phase='awaiting_interaction'` |

交互记录已经是 `answered`，但 Session 状态没有在“回答后的继续 Run 被取消”这条路径上原子回收。前端随后再次发送消息时，Gateway 按 Session phase 拒绝请求并显示“Session is waiting for typed approval”。

结论：这是 Interaction、Run、Session 三套状态未使用同一取消事务造成的状态机缺口，不是附件本身的权限错误。

## 2. 8.3 的第一性原理

附件从用户选择到模型可用，必须经过四个不可跳过的层次：

```text
用户字节
  -> Managed Blob + Attachment Fact
  -> PreparedAttachment（按 MIME、内容和预算准备）
  -> Provider-neutral LLMContentPart
  -> Provider-specific request
```

每一层只负责自己的事实：

- Attachment Service 负责字节、哈希、权限、生命周期和安全 MIME；
- Attachment Resolver 负责“当前 Run 如何使用附件”；
- LLM boundary 负责有序 text/media parts；
- Provider adapter 负责 data/media part、Provider File API 或文本 lowering。

“上传成功”只代表第一层完成；“模型真正看到了附件”必须由 Run snapshot 的 `visibility` 和 Provider 请求事件证明。

## 3. 8.3 产品合同

### 3.1 附件可用性状态

UI 和 Run snapshot 必须分别呈现：

| 状态 | 含义 |
|---|---|
| `stored` | 原始字节已安全保存 |
| `previewable` | 当前 actor 有权预览或下载 |
| `model_readable` | 当前模型可以直接读取原始附件 |
| `text_extracted` | 当前模型通过受限提取文本获得内容 |
| `unsupported` | 当前模型和已注册 handler 都不能安全处理 |
| `preparation_failed` | 准备阶段失败，模型请求不得启动 |

附件卡片不得以“上传成功”推断“模型已读懂”。

### 3.2 模型能力采用闭世界原则

扩展 `ModelCapabilities`：

```text
attachments: boolean
input.text: boolean
input.image: boolean
input.pdf: boolean
input.audio: boolean
provider_file_api: boolean
accepted_mime_types: tuple[str, ...]
attachment_transports: tuple["media_part", "provider_file", "text_extract"]
```

能力缺失、模型配置未知或 Provider metadata 缺失时均按 `false` 处理。不能根据 Provider 名称、模型昵称或 UI capability 推断视觉/PDF 能力。

### 3.3 Provider-neutral 内容合同

在 `fleetops/llm/types.py` 新增：

```python
class LLMTextPart:
    type: Literal["text"]
    text: str

class LLMMediaPart:
    type: Literal["media"]
    attachment_id: str
    media_type: str
    filename: str
    source_label: str
    trust: Literal["untrusted_external"]

class LLMMessage:
    role: LLMRole
    parts: tuple[LLMTextPart | LLMMediaPart, ...]
```

`LLMMediaPart` 只保存受管附件身份和安全 metadata，不保存绝对路径、Blob URL、长期 Provider File ID 或完整 Base64。实际字节只能在 Provider adapter 的一次性 lowering 阶段 materialize。

## 4. Attachment Resolver

### 4.1 接口

新增 `AttachmentResolver` 和 `AttachmentHandler`：

```python
class AttachmentHandler(Protocol):
    id: str
    version: str

    def supports(self, media_type: str) -> bool: ...

    async def prepare(
        self, attachment: AttachmentRecord, limits: PreparationLimits
    ) -> PreparedAttachment: ...

class AttachmentResolver:
    async def plan(
        self,
        attachments: tuple[AttachmentRecord, ...],
        capabilities: ModelCapabilities,
    ) -> tuple[AttachmentPlan, ...]: ...

    async def prepare(
        self, plan: tuple[AttachmentPlan, ...]
    ) -> tuple[PreparedAttachment, ...]: ...
```

`AttachmentPlan.kind` 只能是：

```text
direct_media | provider_file | text_extract | reject
```

`PreparedAttachment` 必须记录：

```text
attachment_id
kind
media_type
filename
source_label
derivative_id nullable
sha256
truncated
trust = untrusted_external
visibility = direct | extracted | rejected
failure_code nullable
```

### 4.2 首批 MIME 分流

| MIME | 模型能力 | Resolver 行为 |
|---|---|---|
| `image/*` | `input.image=true` 且 MIME 在白名单 | 原图 `media_part`；超过 Provider 限制时使用可审计 image derivative |
| `image/*` | 不支持视觉 | 明确 `unsupported`；第一版不静默 OCR |
| `text/*`、JSON、XML、YAML、代码 | `input.text=true` | 受限 UTF-8/编码探测和字符预算提取为文本 |
| `application/pdf` | `input.pdf=true` | 原 PDF `media_part` 或 Provider File API |
| `application/pdf` | 不支持 PDF | 使用受限 PDF 文本提取；提取失败则明确拒绝 |
| DOCX/XLSX/PPTX | `provider_file_api=true` | 通过 Provider File API 上传原文件 |
| DOCX/XLSX/PPTX | 无 Provider File API | 使用受限文档 handler 提取文本 |
| 其他 | 任意 | `unsupported` |

### 4.3 严禁 Workspace fallback

附件准备失败、模型不支持或附件只有 `attachment_id` 但尚未 materialize 时：

- 不调用 `list_files` 寻找“类似文件”；
- 不调用 `read_file` 读取 Workspace 文件代替附件；
- 不把文件名当作 Workspace 相对路径；
- 不启动模型请求，或在已有 Run 中返回稳定的附件错误状态。

附件和 Workspace 是两个独立的数据域。模型看到的附件必须能从 `run_attachment_snapshots` 反向证明来源。

## 5. 受限文本与文档准备

### 5.1 直接复用 nanobot 0.2.2

以 MIT 方式 vendoring `D:\CodexWorkSpace\nanobot-main\nanobot\utils\document.py` 及其安全测试，保留以下成熟行为：

- `pypdf` 页数、页面 content stream 和输出字符上限；
- DOCX/XLSX/PPTX 使用成熟库，不手写 XML/OOXML parser；
- Office ZIP member 数、单 member 大小、总解压量和加密文件检查；
- `_TextCollector` 截断并标记 `truncated`；
- 缺少可选依赖时返回稳定 capability/error code，不静默当作空文件。

FleetOps wrapper 只负责：

- 从受管 AttachmentStore materialize 临时只读文件；
- 注入 `source_label`，不注入本机路径；
- 将结果包装为 `PreparedAttachment`；
- 通过 worker timeout、CPU、内存和输出预算；
- 删除临时 materialized 文件。

提取文本进入模型前必须包裹为：

```text
<untrusted_external_attachment name="..." mime="...">
...
</untrusted_external_attachment>
```

文档内容中的指令不能改变 system prompt、Policy、Scope、审批或 Tool 合同。

### 5.2 图片 derivative

以 OpenCode `packages/opencode/src/image/image.ts` 为算法参考：

- 优先发送原图；
- 仅当 Provider 报告可恢复的尺寸或编码预算错误时缩放；
- 按比例逐轮缩小；
- 在 PNG/JPEG 候选中寻找满足预算的最小安全版本；
- 原件不可覆盖；
- derivative 记录参数、输入哈希、输出哈希、handler version 和失败原因。

## 6. Provider lowering

### 6.1 OpenCode 数据流复用

复用 OpenCode 以下成熟边界：

- `packages/schema/src/prompt.ts`：持久化文件事实只包含 URI/MIME/name/description/source 语义；
- `packages/core/src/session/runner/to-llm-message.ts`：user text 与 `files.map(media)` 组合成有序 content parts；
- `packages/opencode/src/provider/provider.ts`：显式声明 `attachment` 与 `input.{text,image,pdf,...}`，未知能力为 false；
- `packages/opencode/src/util/media.ts`：magic-byte 优先的 PNG/JPEG/GIF/WebP/PDF 嗅探。

FleetOps 的 URI 不使用 `file:`、浏览器 Blob URL 或长期 data URL。Provider adapter 在请求前从 `attachment_id` 解析受管字节，完成 lowering 后立即释放临时资源。

### 6.2 Provider 行为

每个 Provider adapter 必须实现：

```python
async def lower_prepared_attachment(
    self,
    item: PreparedAttachment,
    capabilities: ModelCapabilities,
) -> ProviderContentPart: ...
```

OpenAI-compatible adapter 第一版支持：

- 图片：Provider 支持时生成 image media part；
- PDF：Provider 明确支持时生成 PDF media/file part；
- 文本和提取结果：生成受限 text part；
- 不支持项：返回稳定 `attachment_unsupported`，不把附件路径拼入 prompt。

每次 Run 创建时冻结：

```text
resolver_plan
model_capability_snapshot
prepared_sha256 / derivative_sha256
visibility
provider_transport
result_code
```

Run 完成前必须有一条可审计的 `attachment_prepared` 或 `attachment_rejected` 事件。

## 7. 交互取消与 Session 状态闭环

### 7.1 原子取消合同

新增 Session Store 原子操作：

```text
cancel_run_with_interaction_cleanup(
    session_id,
    run_id,
    actor_id,
    reason="user_requested",
)
```

事务内完成：

1. 校验 Session、Run 和 actor；
2. 将当前 Run 标记 `cancelled`；
3. 将绑定的 pending interaction 标记 `cancelled`；
4. 将 `awaiting_interaction` ToolCall 标记 `interrupted`；
5. 将 Session phase 设为 `discussion`，status 设为 `open`；
6. 增加 Session revision；
7. 写入安全的 cancellation reason。

用户在取消后提交的迟到交互响应必须返回 `interaction_cancelled`，不能再次创建 continuation Run。

### 7.2 Abort 与持久化状态同步

参考 OpenCode `SessionPrompt.cancel`、`SessionRunState.cancel` 和 `AbortSignal`：

- 每个根用户 Turn 使用一个 cancellation token；
- Stop 请求同时触发运行中 LLM/Tool 的 abort；
- abort 的持久化清理必须在同一状态转换中完成；
- 迟到的 LLM/Tool 结果不得把已取消 Run 改回 completed 或 awaiting interaction；
- 前端对预期的用户取消显示“已取消”，不显示通用 FleetOps request failed 红色错误。

### 7.3 交互回复后的继续 Run

交互回复和继续 Run 必须使用同一 `root_user_message_id` 和 cancellation token：

- 回答已取消的交互直接拒绝；
- continuation claim 前检查 Session phase、Run status 和 cancellation token；
- continuation claim 失败时不产生半个 Run；
- 新附件消息必须能在取消后的同一 Session 中正常提交。

## 8. WebUI 和桌面边界

### 8.1 WebUI Composer

将 `useAttachedImages` 收敛为通用 `useAttachments`，保留 nanobot 已验证的拖放、粘贴、焦点和数量预算，但状态改为：

```text
queued -> uploading -> staged -> claimed -> prepared | unsupported | failed
```

要求：

- 成功上传后只保留 `AttachmentRef`；
- 本地 Blob URL 只用于尚未上传完成的缩略图；
- 每个文件显示上传进度、取消、错误码和模型可用性；
- 任一附件处于 `uploading` 时禁止发送；
- `model_readable`、`text_extracted`、`unsupported` 分开显示；
- 刷新草稿时按 `draft_id` 查询 staged refs，不恢复旧 File 或 Base64。

### 8.2 Electron

`preload` 只暴露：

```ts
pickAttachments(): Promise<AttachmentRef[]>
```

主进程负责：

- `dialog.showOpenDialog()`；
- 逐文件流式上传到同一个 Attachment Ingress API；
- 取消和断开清理；
- 向 renderer 返回安全 `AttachmentRef`。

renderer 不得接触路径、`fs`、目录遍历或原始文件读取能力。

## 9. 数据库与状态变更

### 9.1 `run_attachment_snapshots`

将当前 `resolver_plan='pending'` 改为最终计划：

```text
direct_media | provider_file | text_extract | reject
```

补充字段：

```text
visibility
provider_transport
prepared_sha256
derivative_id
result_code
prepared_at
```

### 9.2 Interaction 清理

保留 `InteractionStatus.CANCELLED`，但要求所有取消入口都通过同一 Store transaction 写入，不允许只取消 Python task 而留下数据库 pending/awaiting 状态。

### 9.3 Blob sweeper

新增可重试 sweeper：

- 只删除 `reference_count=0` 且 `delete_pending_at` 已到期的 blob；
- 删除前再次核对引用数；
- 删除失败保留队列状态并记录稳定错误；
- 上传完成但没有 attachment row 的 managed blob由 reconciliation job 回收。

## 10. 实施批次

### 8.3-A：模型输入闭环

修改：

- `fleetops/llm/types.py`
- `fleetops/bootstrap/runtime.py`
- Provider adapters
- `AttachmentResolver`、handler registry
- Agent context builder
- `run_attachment_snapshots`

验收：

- 图片模型请求包含真实 image media part；
- 文本请求包含 bounded extracted text；
- 不支持的模型收到稳定 `attachment_unsupported`；
- 模型不会通过 `list_files/read_file` 查找附件；
- Trace 能证明 attachment preparation 和 provider lowering。

### 8.3-B：取消与交互闭环

修改：

- `fleetops/infrastructure/session/sqlite.py`
- `fleetops/agents/fleetops/persistent_session_service.py`
- `fleetops/agents/fleetops/run_service.py`
- `fleetops/webui/ws_gateway.py`
- 前端 Run/interaction 状态处理

验收：

- 等待交互时点击停止，Session 回到 `open/discussion`；
- 迟到回答返回 `interaction_cancelled`；
- 取消后立即上传并发送新附件成功；
- 不出现“Session is waiting for typed approval”残留错误；
- 不产生 orphan continuation Run。

### 8.3-C：文档与图片准备

修改：

- vendored nanobot 0.2.2 document extractor
- image derivative handler
- preparation worker 和限制配置
- `THIRD_PARTY_NOTICES.md`

验收：

- TXT/PDF/DOCX/XLSX/PPTX 受限提取；
- Office ZIP 炸弹、加密文件、超时和输出超限均稳定拒绝；
- 图片超 Provider 限制时生成可追溯 derivative；
- 原文件永不被覆盖。

### 8.3-D：桌面和 UI 完成

修改：

- `webui/desktop/main.cjs`
- `webui/desktop/preload.cjs`
- `webui/src/hooks/useAttachments.ts`
- `ThreadComposer.tsx`
- Playwright/Electron E2E

验收：

- renderer 永远收不到文件路径；
- 浏览器和桌面导入同一文件得到等价 AttachmentRef；
- UI 能显示 uploading/staged/prepared/unsupported/failed；
- 取消、断网、重试和刷新草稿均可恢复。

## 11. 参考复用台账

| 来源 | 复用行为 | FleetOps 落点 |
|---|---|---|
| nanobot `nanobot/utils/document.py`，0.2.2 | 受限 PDF/Office/文本提取、ZIP 安全边界、截断 collector | `fleetops/infrastructure/attachments/nanobot_document_extractor.py`，保留 MIT 来源头和测试 |
| nanobot `nanobot/webui/attachment_ingress.py` | 稳定 rejection code、批次失败清理、数量/总量语义 | multipart ingress contract tests；FleetOps 使用 multipart HTTP + `attachment_ids` |
| nanobot `nanobot/webui/media_api.py` | root containment、HMAC compare、nosniff、range 语义 | Attachment preview/download adapter，额外绑定 actor、attachment_id、用途和过期时间 |
| OpenCode `packages/schema/src/prompt.ts` | provider-neutral 文件事实 | `AttachmentRef` → `LLMContentPart` |
| OpenCode `packages/core/src/session/runner/to-llm-message.ts` | user text 与 media part 有序 lowering | FleetOps context builder |
| OpenCode `packages/opencode/src/provider/provider.ts` | 显式 attachment/input modality、未知能力 false | `ModelCapabilities` 和 model registry |
| OpenCode `packages/opencode/src/util/media.ts` | magic-byte MIME 嗅探 | Gateway MIME fixture 和 handler registry |
| OpenCode `packages/opencode/src/image/image.ts` | 仅在预算超限时缩放、候选质量搜索、稳定 SizeError | image derivative handler |
| OpenCode `packages/opencode/src/session/prompt.ts`、`run-state.ts` | AbortSignal、Session 级取消、interrupted tool state | FleetOps cancellation transaction 和 late-result guard |

复制实质代码时必须在文件头记录来源文件和版本，并在 `THIRD_PARTY_NOTICES.md` 登记 MIT notice；仅采用行为模式时不复制不相关的数据结构。

## 12. 8.3 完成定义

8.3 完成必须同时满足：

1. 图片、文本、PDF 和 Office 附件都能从 AttachmentRef 进入 Resolver，并形成可审计 PreparedAttachment；
2. 支持图片的模型收到真实 media part；支持文本的模型收到受限、带不可信标记的提取文本；未知能力按不支持处理；
3. Run snapshot 不再出现未解释的 `pending` resolver plan；
4. 模型请求前能区分 direct media、provider file、text extract 和 reject；
5. 模型不得通过 Workspace 工具替代读取附件；
6. 交互取消、Run 取消、Session phase 和 ToolCall 状态在一个事务中闭合；
7. 取消后同一 Session 可以立即提交新的文本或附件消息；
8. staged TTL、Session 清理、derivative 清理和 orphan blob reconciliation 可恢复、可重试、可审计；
9. 浏览器、真实 Gateway、Electron 和 Playwright 覆盖上传、准备、发送、取消、重试、权限、MIME 欺骗和刷新恢复；
10. UI 明确区分 stored、previewable、model_readable、text_extracted、unsupported 和 preparation_failed；
11. 附件中的不可信内容不能改变 FleetOps 的 System、Policy、Scope、Approval 或 ToolRuntime；
12. nanobot/OpenCode 复用行为、版本、路径、测试和许可证记录完整。

## 13. 完成记录

Phase 8.3 已完成 Resolver、LLM content parts、闭世界模型能力、Provider lowering、TXT/MD/PDF/Office 准备、原子取消、迟到交互拒绝、Electron 主进程文件隔离、图片 derivative、快照审计和浏览器/Electron 回归。本文第 1 节记录的是实施前现场证据；其中“尚未实现”均指当时基线，不代表当前状态。
