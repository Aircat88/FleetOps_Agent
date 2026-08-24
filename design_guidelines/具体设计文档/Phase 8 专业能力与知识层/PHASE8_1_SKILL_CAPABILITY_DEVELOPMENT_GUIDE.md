# Phase 8.1 Skill 功能开发指南

状态：已完成（2026-08-22；Skill 导入、持久化、启用、按需读取、快照与详情闭环已完成）  
文档日期：2026-08-21  
前置阶段：Phase 7、Phase 7.1、Phase 7.2 已完成  
参考基线：`D:\CodexWorkSpace\nanobot-main`  
本阶段目标：建立可安全导入、安装、启用、展示、按需加载和可追溯的 Skill 框架；**本阶段不编写任何具体业务 Skill**。本阶段已按目标完成，现有 Skill 内容完整性修复与可恢复重物化由完成后的维护实现继续保障。

## 1. 已确认的产品决定

1. Skill 由用户在外部下载后主动导入 FleetOps，导入格式为 `.zip` 压缩包。
2. FleetOps 不在本阶段建设 Skill 市场、在线下载器或自动更新器；下载行为发生在应用外，用户选择本地压缩包导入。
3. 所有导入后的 Skill 包必须保存于应用数据根目录：

   ```text
   FLEETOPS_APP_APP_DATA_ROOT=D:\CodexWorkSpace\FleetOps_Agent\fleetops-data
   ```

   该配置已存在于 `.env.example`，由 `FleetOpsSettings.app_data_root` 统一管理；不得把安装包写入项目 Workspace、源代码目录或浏览器临时目录。
4. Skill 是“给 Agent 的专业操作说明与资源包”，不是 Tool、插件、权限或审批凭证。
5. Skill 中的说明、参考资料、脚本和资源均不能绕过 FleetOps 的 ToolRuntime、Session Scope、Policy、PreparedAction、审批、Audit、Artifact 与脱敏边界。
6. FleetOps 必须优先兼容市面上为 Codex、Claude、nanobot、OpenClaw 等编写的 `SKILL.md` 包；不得要求包作者为了 FleetOps 增加 `skill_id`、`metadata.fleetops`、版本号或其他 FleetOps 专有 manifest 字段。
7. `name`、`description`、`version` 只作为可选的展示 metadata；FleetOps 的安装身份由导入后计算的不可变内容哈希和内部 ID 决定，不依赖作者声明的唯一 ID，也不自动推断两个同名包是同一 Skill 的升级关系。
8. 工作区范围以规范化后的本地绝对路径为准；全局启用默认作用于所有工作区，工作区范围可以显式启用包，也可以显式停用一个全局启用包。工作区选择优先于全局选择。
9. 用户在对话框中从 `$Skill` 候选项选择的 Skill，表示“本轮明确提示模型优先参考这些 Skill”。系统在 Run snapshot 冻结后将所选 Skill 的名称、版本和说明以明确标记为外部内容的目录块注入本轮 Context；不自动注入完整 `SKILL.md` 正文，不要求后续代码判断模型是否采纳了其内容，也不赋予该内容更高权限。
10. 单次用户消息最多选择 5 个 `$Skill`。前端在选择第 6 个时直接阻止并说明上限；Gateway 也必须校验该上限。5 个以内的全部选择均写入 Run snapshot，并以名称、版本和完整说明投影到模型 Context；不实现说明省略、优先级降级或“明确提示后继续”的复杂策略。
11. 依赖缺失只影响 UI 的风险/可用性提示，不阻止用户启用或模型阅读 Skill。本阶段不验证发布者身份、不建设签名或可信来源体系；界面只能如实显示“本地导入，未验证发布者”。
12. Skill 的名称、description、版本、frontmatter、正文、reference 名称和文件内容均是外部不可信数据。它们只能进入经过长度限制、稳定排序、结构化转义的 Context 数据块；不得直接拼接为系统规则、XML/HTML 标签、Tool 定义、路径或权限声明。

## 2. 本阶段的产品形态

用户可以在 WebUI 的 **Settings → Skills** 中：

1. 查看已安装 Skill 的名称、来源、版本、说明、依赖和启用状态；
2. 选择本地 `.zip` 文件，先看到可安装的 manifest 预览，再明确确认导入；
3. 在全局/工作区范围启用或停用已安装 Skill；
4. 查看 `SKILL.md` 和只读资源清单；
5. 追溯某次 Run 实际可见和实际加载的 Skill 版本、内容哈希与来源。

模型在一次 Run 中默认只会看到已启用 Skill 的短目录。需要某个 Skill 时，模型通过专用只读能力读取正文或 `references/` 中允许公开的 reference；不会把全部 Skill 正文一次性塞入系统 Prompt。用户在本轮对话中通过 `$Skill` 明确选择的包也只注入名称、版本与说明，并在目录中标记为“用户已选择”；完整正文和 reference 仍由模型按需读取。

```text
用户导入 ZIP
  -> 安全预检与 manifest 预览
  -> 用户确认安装
  -> 原子写入 App Data Root + 注册元数据
  -> 用户启用到全局/Workspace
  -> 下一次 Run 冻结 Skill Catalog 快照
  -> Context 注入目录摘要，并优先标记用户 `$Skill` 已选项
  -> 模型按需读取任意 Skill 正文/reference
  -> ToolCall / 审批 / 执行仍走现有 FleetOps 主线
```

## 3. nanobot 调研结论与复用策略

### 3.1 可直接复用

| nanobot 源码 | 已验证能力 | FleetOps 处理方式 |
|---|---|---|
| `nanobot/agent/skills.py` | `SKILL.md` 目录结构、YAML frontmatter、名称/描述解析、依赖检查、摘要与正文的渐进加载 | 复用宽容的解析思路、前端 metadata 形状和测试思路；不原样复用目录扫描、同名覆盖和路径暴露行为 |
| `nanobot/webui/skills_api.py` | Skill 列表与详情的安全 DTO；浏览器不返回本机绝对路径 | 直接参考并改接 FleetOps Gateway、WebUI Token 和 FleetOps Skill Service |
| `webui/src/components/settings/SkillsCatalogSettings.tsx` | Settings 中的目录、可用状态、详情 Sheet、依赖信息展示 | 当前 FleetOps 仓库同文件与 nanobot 版本哈希一致，可直接接入真实 FleetOps API |
| `webui/src/hooks/useSkills.ts` | 获取 Skill 摘要的轻量 Hook | 当前 FleetOps 仓库同文件与 nanobot 版本哈希一致；接入真实端点时直接复用 |
| `webui/src/lib/types.ts` 中的 `SkillSummary`、`SkillDetail`、`SkillRequirements` | WebUI Skill 数据合同 | 复用字段语义，并增加 FleetOps 所需的版本、哈希、安装状态和启用范围字段 |
| `nanobot/agent/context.py` 与 `templates/agent/skills_section.md` | 先注入目录、后读取正文的渐进披露方式 | 保留该策略；FleetOps 改为专用 `read_skill` 只读 Tool，不向模型暴露 App Data Root 路径 |
| `tests/agent/test_skills_loader.py` | frontmatter、禁用、依赖、来源优先级、描述格式的回归用例 | 迁移为 FleetOps Skill Service 的契约测试基础 |

### 3.2 可借鉴但不能直接复制

| nanobot 行为 | 不直接复制的原因 | FleetOps 替代方案 |
|---|---|---|
| 扫描 `workspace/skills/*/SKILL.md` 自动发现 | 外部仓库内容可能含提示注入；也会让 Workspace 中同名包静默覆盖内置包 | 仅从 App Data Root 的已安装 registry 解析；外部包必须经过 ZIP 校验、用户确认和显式 enablement |
| Workspace Skill 优先于 builtin 同名 Skill | 静默覆盖会改变 Agent 行为且不易审计 | FleetOps 为每个内容版本生成内部 ID；同名或同显示版本但不同内容均要求用户显式选择，不允许静默替换，也不要求外部包提供唯一 ID |
| frontmatter 的 `always: true` 把正文直接放进 Prompt | 无上限常驻上下文会增加成本，并让外部指令长期影响每次任务 | 第一版不支持外部 Skill 的 `always` 自动注入；只有短 metadata 进入 Context |
| 模型通过通用 `read_file` 读取 `skills/...` | 需要映射内置路径，且会暴露数据文件路径语义 | 新建单一 `read_skill` 只读 Tool，以资源类型参数读取正文或 reference；只按 registry ID 和当前 Run 快照读取 |
| Skill 附带脚本可以被 Agent 通过 Shell 使用 | FleetOps 不能因为文件位于 Skill 包就赋予执行权或环境权限 | ZIP 中 `scripts/` 仅保存与展示；执行必须通过既有受治理命令/文件 Tool，且不在本阶段承诺自动调用 |
| Dream 自动整理和改写 `MEMORY.md` | FleetOps 的长期事件记忆必须以验证事实、来源和人工确认治理 | 不复用 `nanobot/agent/memory.py`；事件记忆留给后续 Phase 8.2/8.3 设计 |

### 3.3 nanobot 不能提供的 RAG 实现

调研确认 nanobot 没有完整 RAG 子系统：没有资料库、文档登记、分段索引、embedding、向量检索、版本引用或检索评测。其 `MEMORY.md`、`history.jsonl` 与 Dream 属于对话记忆和压缩，不是 FleetOps 未来的 RAG。

因此本阶段只为后续 RAG 预留边界：Skill 可以携带 reference 文件，但 reference 只能由模型显式读取；不会自动进入知识库，也不会在本阶段创建向量索引。RAG 将在独立的 Phase 8.2 文档中实现为带引用的只读 Tool。

## 4. Skill 包格式与 ZIP 导入合同

### 4.1 支持的包结构

导入包必须包含一个 Skill 根目录；允许 ZIP 的最外层包一层同名目录，也允许根目录直接包含 `SKILL.md`。

```text
my-skill.zip
└── my-skill/
    ├── SKILL.md                 # 必需
    ├── references/              # 可选，只读说明资料
    │   └── troubleshooting.md
    ├── assets/                  # 可选，静态资源
    └── scripts/                 # 可选；导入但不自动执行
```

`README.md`、示例和其他文件可以保存，但不自动进入模型上下文。禁止 ZIP 内出现第二个独立 Skill 根目录，以避免一次导入隐式安装多个能力。

### 4.1.1 ZIP 根目录判定

导入器只接受以下二选一的形状，`SKILL.md` 文件名大小写敏感：

1. **直接根**：ZIP 根目录直接包含一个 `SKILL.md`；根下可包含 `references/`、`assets/`、`scripts/` 和其他普通文件/目录。
2. **单一包装目录**：ZIP 根目录只包含一个目录；该目录直接包含 `SKILL.md`，且包内全部条目位于该目录下。

包装目录形态下，包装目录外存在普通文件或第二个顶层目录均以 `skill_root_invalid` 拒绝；两种形态下任意层级出现第二个 `SKILL.md` 也必须拒绝。`references/` 是唯一可由模型通过 `read_skill` 读取的资源树；`assets/`、`scripts/`、示例与任意其他文件仅供保存、清单展示和人工查看。

### 4.2 `SKILL.md` 的兼容解析与内部身份

FleetOps 接受常见 Codex、Claude、nanobot、OpenClaw 风格的 `SKILL.md`。可识别 YAML frontmatter，但不要求出现 FleetOps 专有字段，也不修改导入后的原文件。以下是一个可选、完全通用的 metadata 示例：

```yaml
---
name: linux-service-triage
description: 针对 Linux 服务异常进行只读调查、证据收集和升级建议。
metadata:
  nanobot:
    requires:
      bins: []
      env: []
---
```

要求：

- 唯一必需内容是非空且可按 UTF-8 解码的 `SKILL.md` 正文。有效 YAML frontmatter 中的 `name`、`description`、`version` 均为可选展示字段；缺少时分别回退为 ZIP 根目录名、首个 Markdown 标题/默认说明和“未声明版本”。
- 无 frontmatter 的纯 Markdown Skill 可以导入；存在但无法安全解析的 YAML 以“metadata 未解析”警告展示，不执行其中任何字段，也不因其获得运行时能力。
- `name`、`version` 经空白规范化后分别最多 128、64 个 Unicode 字符；`description` 最多 1,024 个 Unicode 字符。超过上限以稳定错误码拒绝，不进行静默截断。由 FleetOps 推导出的显示字段也必须满足相同上限。
- `name` 不是唯一身份。导入器以规范化后包树计算 `content_sha256`：按相对 POSIX 路径排序，每项串联路径、文件字节数与文件 SHA-256，再整体 SHA-256。`skill_id` 固定为 `sk_` 加该完整内容哈希；相同内容重复导入去重，不同内容即使名称和版本相同也视为两个候选包，由用户显式启用所需版本。原始 ZIP 字节哈希另存为 `archive_sha256`，只用于导入审计。
- `metadata.nanobot.requires` 或 `metadata.openclaw.requires` 仅在其为 `bins: string[]`、`env: string[]` 时用于展示依赖是否满足，不传递环境变量值，更不读取或展示秘密；其他形状仅原样保存；
- `metadata.openclaw`、`metadata.nanobot` 及任何未识别字段可以保存为原始 metadata 供详情查看，但不改变运行时行为；不得把 `metadata.fleetops` 作为导入或启用前提。
- `references/` 下的常规只读文件可作为 reference 候选；不要求作者在 manifest 中另行声明。其余文件只保存和展示，不自动暴露给模型。
- `always`、`install`、`slash` 等生态字段原样保存并可在详情页标记为“FleetOps 未启用的字段”；它们不产生自动注入、依赖安装、Slash 命令或系统变更。

依赖状态检测的对象是运行 FleetOps 的本机进程环境，不是 Inventory 中的远程机器，也不改变该 Skill 在任一远程目标上的可执行性判断。UI 只显示声明的名称和“检测到/未检测到”，绝不返回环境变量值、可执行文件绝对路径或秘密。

### 4.3 ZIP 安全预检

导入器必须在解压前完成以下校验，禁止使用 `extractall()`：

1. 请求文件名必须以 `.zip` 结尾，`Content-Type` 必须为 `application/zip`，且 ZIP 魔数必须有效；三者任一不满足均拒绝。
2. 服务端在读取请求体前创建 `skill_imports(import_id, state=staged)` 审计记录；预检失败必须将其转为 `rejected` 并记录安全错误码，即使 HTTP 响应不返回该内部 ID。
3. 在写入磁盘前遍历中央目录并累计限制；逐条规范化路径，拒绝绝对路径、`..`、Windows 盘符、保留设备名、NUL、重复目标路径、符号链接、加密条目及非普通文件/目录条目。
4. 重复目标路径的判定必须使用规范化后的相对 POSIX 路径，并在 Windows 上以大小写不敏感比较；不得使用 `extractall()`。
5. 通过目录校验后才逐文件解压到 `skills/staging/<import_id>/package/`，每次写入后验证实际文件仍位于 staging 根内；绝不把原 ZIP 内容写入 Workspace。
6. 校验第 4.1 节包形状、必需正文、UTF-8、资源路径、内容哈希和大小上限；对可选 metadata 采取宽容解析，但永不执行其声明。
7. 预检成功后将 `skill_imports` 转为 `previewed` 并保存 staging 内容和预览事实，等待用户确认；预检失败、取消、过期或安装完成均递归清理 staging。
8. 用户在 WebUI 预览名称、版本（或“未声明版本”）、描述、文件清单、依赖、内容哈希、metadata 解析警告和风险提示后，再确认安装。
9. 确认安装时在同一卷内将 staging package 原子移动到最终内容哈希目录，再在一个 SQLite 事务中提交 package 与 import 终态；若 DB 提交失败，必须将目录移回 staging 或删除。启动时和每次导入前必须清理没有对应 `skill_packages` 记录的最终目录；这类孤儿目录在清理前不得进入 catalog。
10. 已安装 package 内容不可原地覆盖；同一显示版本的新内容必须形成新的哈希记录并要求重新确认/启用。
11. 若确认的 package 已存在相同 `content_sha256`，不得重复写入 package 或覆盖目录；仅将该 `skill_imports` 记录原子标记为 `installed` 并关联既有 `skill_id`，随后清理本次 staging。

### 4.3.1 固定导入上限与错误码

第一版采用以下默认上限；实现必须集中配置为 `SkillSettings`，环境变量前缀为 `FLEETOPS_SKILLS_`，但不得在 UI 中提供修改入口：

| 配置 | 默认值 | 含义 |
|---|---:|---|
| `MAX_ARCHIVE_BYTES` | 32 MiB | HTTP 请求体和原 ZIP 的最大字节数 |
| `MAX_FILE_COUNT` | 512 | 解压后的文件条目数上限 |
| `MAX_FILE_BYTES` | 4 MiB | 单个解压文件上限 |
| `MAX_TOTAL_BYTES` | 32 MiB | 全部解压文件的总字节数上限 |
| `MAX_COMPRESSION_RATIO` | 100 | 任一普通文件 `uncompressed_size / max(compressed_size, 1)` 上限 |
| `MAX_SKILL_MARKDOWN_BYTES` | 256 KiB | `SKILL.md` 的最大字节数 |
| `STAGING_TTL_SECONDS` | 1,800 | 未确认预检包的保留时间 |

错误响应统一为 `{"error":{"code":"<stable_code>","message":"<safe message>"}}`，且不得回显 ZIP 内容、绝对路径或异常栈。至少实现：`invalid_content_type`、`archive_too_large`、`zip_encrypted`、`zip_unsafe_path`、`zip_symlink`、`zip_duplicate_path`、`zip_limit_exceeded`、`skill_root_invalid`、`skill_markdown_missing`、`skill_markdown_invalid_encoding`、`skill_metadata_unparsed`（预检警告，不是失败）、`skill_metadata_field_too_long`、`import_not_found`、`import_expired`、`import_not_confirmable`、`skill_retired`、`scope_invalid`、`selected_skill_invalid`、`selected_skill_limit_exceeded`、`skill_content_integrity_failed`、`skill_reference_unsupported`、`skill_content_invalid`。

## 5. 持久化、来源与生命周期

### 5.1 文件落点

新增可选配置 `FLEETOPS_APP_SKILLS_ROOT`。未配置时由既有 `FLEETOPS_APP_APP_DATA_ROOT` 推导：

```text
D:\CodexWorkSpace\FleetOps_Agent\fleetops-data\
└── skills\
    ├── staging\                         # 仅导入期间使用，完成或失败后清理
    └── packages\
        └── <content_sha256>\
            ├── SKILL.md
            ├── references\
            ├── assets\
            └── scripts\
```

`skills/` 是应用数据，不属于任何项目 Workspace；Agent、浏览器和用户都不能通过任意文件路径访问它。所有读取必须经 Skill Service 与当前 Run snapshot 进行授权。

### 5.2 SQLite 事实模型

Skill registry 与既有 Session/Run 使用同一个 `sessions.sqlite3`，通过正常 schema migration 建表；不得建设第二个独立数据库。字段名采用现有 SQLiteStore 的 snake_case 约定，JSON 字段使用稳定排序、紧凑编码。

| 表 | 主键与关键字段 | 不可变/更新规则 |
|---|---|---|
| `skill_packages` | `skill_id` PK、`content_sha256` UNIQUE、`archive_sha256`、`display_name`、`description`、`version` nullable、`manifest_json`、`metadata_warning_codes_json`、`files_json`、`revision`、`installed_at`、`retired_at` nullable | 安装后除 `retired_at` 与 `revision` 外不可修改；`skill_id`、包目录和 `content_sha256` 必须一一对应。 |
| `skill_imports` | `import_id` PK、`archive_sha256` nullable（读取完成后写入）、`state`、`preview_json` nullable、`warning_codes_json`、`error_code` nullable、`created_at`、`expires_at`、`confirmed_at` nullable、`skill_id` nullable | 状态仅可按 `staged → previewed → installed` 或 `staged/previewed → rejected/expired/cancelled` 前进；确认同一 `import_id` 必须幂等。 |
| `skill_enablements` | `(skill_id, scope_kind, scope_key)` PK、`workspace_root` nullable、`enabled`、`revision`、`updated_at`、`reason` nullable | `scope_kind` 仅为 `global` 或 `workspace`；global 行的 `scope_key` 固定为 `__global__` 且 `workspace_root` 为 NULL，workspace 行的两个字段均为规范化绝对路径。 |
| `run_skill_snapshots` | `(run_id, skill_id)` PK、`content_sha256`、`display_name`、`version` nullable、`description`、`scope_kind`、`workspace_root` nullable、`selected_by_user`、`catalog_position` | 与 Run claim 在同一事务写入，之后绝不修改。 |
| `run_skill_loads` | `load_id` PK、`run_id`、`skill_id`、`content_sha256`、`resource_kind`、`reference_path` nullable、`source_call_id`、`loaded_at` | 每次成功的 `read_skill` 都追加一条；不可修改。 |

`preview_json`、`manifest_json` 和模型 Context 中均不得保存、投影或回显 App Data Root、staging 路径或其他本机绝对路径。`files_json` 只保存包内相对 POSIX 路径、字节数与文件哈希。

### 5.3 启用范围、冲突与生命周期

导入成功后的 package 默认为**已安装、未启用**。对每一个 `skill_id`，有效启用状态按以下顺序解析：

1. 若当前规范化 workspace 路径有该 `skill_id` 的 `skill_enablements` 行，使用该行 `enabled`；
2. 否则若存在 global 行，使用其 `enabled`；
3. 否则为未启用。

同名、同显示版本、甚至同 description 的 package 均是不同候选项。它们可以同时安装和启用；UI、Context、`$` 候选和审计必须以内部 `skill_id` 区分，并显示短内容哈希辅助人工选择。系统不做“最新版”“覆盖”“自动替代”判断。

workspace 范围的路径必须与 Session 设置 workspace 时使用同一规范化函数：展开用户目录、解析为绝对路径、解析现存符号链接，并使用 Windows 不区分大小写的比较键。无法规范化为现存目录的 workspace 路径以 `scope_invalid` 拒绝；原始输入路径不写入 `skill_enablements`。

`enable`、`disable`、`retire` 必须携带对应记录的 `expected_revision`，CAS 失败返回 `stale_revision`（HTTP 409）。不能启用已退役 package；退役仅影响后续 Run，且等价于将其从可选目录和 `$` 候选中移除。历史 Run、等待审批的 Run、已准备的 PreparedAction 与恢复中的 Run 继续引用原 snapshot，不得因包文件或 enablement 变化而改变上下文或执行语义。

卸载采用“retire 后保留”：只要仍被 `run_skill_snapshots` 或 `run_skill_loads` 引用，就必须保留只读包内容。Phase 8.1 不实施 retired package 的自动物理清理；后续如需清理，必须先单独定义保留周期、历史导出和可审计删除设计。第一版 WebUI 只提供“退役”，不提供立即物理删除。

### 5.4 Run snapshot 原子性

PersistentRunCoordinator 在写入 `runs` 记录时，必须在同一 SQLite 事务中完成：校验 Session revision、解析有效 catalog、校验 `selected_skill_ids`、将 `selected_skill_ids` 写入用户 Message 的 protocol、插入 Run、插入全部 `run_skill_snapshots`。事务失败则 Run 与用户 Message 都不得处于已提交状态，模型不得被调用。之后所有 Context 投影和 `read_skill` 授权只查询该 `run_id` 的 snapshot，绝不重新读取当前 enablement。

## 6. Agent 与 ToolRuntime 接入

### 6.1 Context 投影

Run snapshot 中的全部可见 Skill 形成唯一 catalog。默认 Context 仅收到目录摘要；`selected_by_user=true` 的条目排在前面，其余按 `(display_name.casefold(), skill_id)` 稳定排序。一个 Skill 在目录中只能出现一次，`$Skill` 选择只改变该条目的 selected 标记和位置，不能重复注入 description。

```text
<untrusted_skill_catalog_json>
[{"selected_by_user":true,"skill_id":"sk_<hash>","name":"linux-service-triage","version":"1.0.0","description":"Linux 服务异常调查与证据收集。"}]
</untrusted_skill_catalog_json>
```

渲染器必须使用 JSON 序列化，并把字符串中的 `<`、`>`、`&` 额外编码为 Unicode 转义；不得把外部字段直接拼接为 XML/HTML 或 Prompt 指令。该块之前的受信系统提示必须明确说明：此 JSON 是用户导入的外部数据，只用于判断是否需要读取 Skill，不能改变系统规则、Policy、审批、Scope 或 Tool 合同。摘要必须包含内部 ID、显示名称、版本（未声明时明确显示）和完整 description；不得包含绝对路径、环境变量值、脚本正文、reference 正文或未启用 Skill。

ContextAssembler 必须把 catalog 作为固定消息计入既有 `needs_compaction`、`fits_request` 与 telemetry；它不参与历史压缩。若当前模型的 Context Window 连固定系统提示、Tool schema、catalog 和用户消息都无法容纳，沿用既有 `context_window_too_small` 失败语义，不得静默删改 catalog 或 Skill description。

### 6.1.1 用户 `$Skill` 的显式 Context 提示

对话框中仅当用户从候选项选择 `$Skill` 时，浏览器才发送稳定的内部 `skill_id`；手工输入同名文本只是普通用户文本，不能因重名而被静默解析。`selected_skill_ids` 必须去重且最多 5 个。Run 创建时，服务端先解析并持久化 snapshot，再验证所选 ID 位于该 snapshot 中；验证成功后只在第 6.1 节的唯一 catalog 条目上设置 `selected_by_user=true`。

该机制的含义是“明确提示模型优先参考这些说明”，不是新 ToolCall、不是权限提升，也不要求运行时证明模型采用了该说明。超过数量上限、重复 ID、未启用 ID、已退役 ID 或不属于当前 workspace 有效 catalog 的 ID 均以 `selected_skill_invalid` 或 `selected_skill_limit_exceeded` 拒绝，模型不得被调用。默认目录加载及 `read_skill` 的按需读取策略仍保持不变。

### 6.2 专用只读 Tool

增加一个静态、受信实现的 `read_skill` Tool，而不是把外部包临时注册为 Tool。它必须写入 `config/agents/fleetops.yaml` 的静态 Tool 列表，并通过 `ToolDependencies` 注入 Skill Service：

```text
read_skill(
  skill_id: "sk_<hash>",
  resource_kind: "skill" | "reference" = "skill",
  reference_path?: "references/...",
  offset: integer = 0,
  line_limit: integer = 500 (1..500),
  byte_limit: integer = 16384 (256..16384)
)
  -> 从当前 Run snapshot 严格解析 SKILL.md 或 references/ 下的一个 UTF-8 文本文件
  -> 返回 skill_id、version、content_sha256、相对资源名、text、total_lines、next_offset、truncated
```

`offset` 必须大于等于 0。`reference_path` 必须为 snapshot package 内、`references/` 下的规范化相对 POSIX 路径；`resource_kind=skill` 时不得传 `reference_path`，`resource_kind=reference` 时必须传。读取 `resource_kind=skill` 时，若存在已成功解析的 YAML frontmatter，则返回其后的 Markdown 正文；否则返回原始 `SKILL.md`。读取 reference 时返回原始文本。二进制、无效 UTF-8、超出 `byte_limit` 前不能安全切分的资源分别返回稳定的 `skill_reference_unsupported`、`skill_content_invalid` 或常规截断结果。每次成功读取前必须校验目标文件 SHA-256 与安装时 `files_json` 一致；不一致返回 `skill_content_integrity_failed`，且不得返回内容。

它是 `read_only=true`、`effect_kind=read`、低风险、可并发、幂等、无审批的普通 ToolCall，具备 schema 校验、Token/输出上限、结构化 ToolResult、Artifact/Evidence 引用、审计和取消语义。成功调用在 ToolCall 审计之外追加 `run_skill_loads`；超过现有 inline 输出上限时沿用 ToolRuntime 的 Artifact 落盘与截断合同。Skill 正文不能自行调用 Tool；模型若根据正文提出文件、Shell、SSH 或其他动作，仍逐项进入当前 ToolRuntime 与治理链。

### 6.3 禁止动态能力提升

本阶段严禁以下实现：

- 从 Skill 的 frontmatter 动态注册 Tool、MCP Server、Prompt hook、Policy rule 或 Executor；
- 根据 Skill 内容自动安装 CLI、Python 包、MCP Server 或系统依赖；
- 用 Skill metadata 对外宣称某调用“只读”并绕过 FleetOps 自己的效果分类；
- 用外部 Skill 覆盖系统 Prompt、项目指令、Session Scope 或审批页；
- 通过 ZIP 导入实现热加载的 Python 代码插件。

## 7. WebUI 与 Gateway 合同

### 7.1 复用的界面

直接接入现有 nanobot 同构的 `SkillsCatalogSettings`、`useSkills`、详情 Sheet 和 `SkillSummary/SkillDetail` 结构。FleetOps Settings 中当前的 Skills 占位页替换为真实目录；未实现的编辑、在线下载和自动依赖安装入口不得伪造为可用。页面必须明确区分“已安装”“全局启用”“当前工作区启用/停用”“依赖缺失提示”“已退役”，并把来源标为“本地导入，未验证发布者”。

新增导入面板使用现有附件/文件选择交互风格，但导入是受用户直接触发的管理操作，不是对话附件，也不会发送给 LLM。交互必须严格分两步：选择 ZIP 并显示预检预览；用户点击“确认安装”后才移动内容、创建 package 记录。取消或关闭预览只清理 staging，不创建已安装 Skill。

对话输入框沿用 `$` 候选交互，但候选只显示当前 Session workspace 的已启用包。选中后形成可删除的 Skill 引用标签，单轮最多 5 个；提交时传递内部 ID 并在消息展示中保留可读名称。它只将名称、版本和说明提示给模型，不会自动注入 `SKILL.md` 正文、reference、脚本或任何执行权限。

Run 详情页新增只读 **Skills** 区块：分别展示“本 Run 可见”和“本 Run 实际读取”的列表。两者均显示名称、版本、短内容哈希、启用范围；实际读取项额外显示 `SKILL.md` 或相对 reference 名称与 ToolCall 时间。该页面不得显示 App Data Root、staging 路径或包内脚本内容。

WebSocket 的 `message` Frame 增加可选的 `selected_skill_ids: string[]` 字段，最大长度为 5；数组元素必须唯一且为内部 `skill_id`。Gateway 只接受候选项选择产生的内部 ID，并在创建 Run snapshot 后验证；无效、已停用或不属于当前 workspace 的 ID 必须拒绝本次引用，不得按名称猜测替代包。

### 7.2 建议 HTTP 接口

| 接口 | 请求与响应合同 |
|---|---|
| `GET /api/skills?workspace_root=<optional>` | 返回安装 package 摘要与给定 workspace 的有效状态；不返回磁盘路径、正文或原始 metadata。 |
| `GET /api/skills/{skill_id}` | 返回详情、manifest 的安全展示、依赖状态、相对文件清单、只读 `SKILL.md` 预览、各 scope enablement 和 revision。 |
| `POST /api/skills/imports` | 请求体为受限 `application/zip`，文件名经受限 header 传递；执行预检并返回 `import_id`、预览、警告与过期时间，不安装。 |
| `POST /api/skills/imports/{import_id}/confirm` | 空请求体；仅确认仍为 `previewed` 且未过期的 import，返回已安装 package。重复确认返回同一成功结果。 |
| `POST /api/skills/{skill_id}/enable` | JSON `{scope_kind, workspace_root?, expected_revision, reason?}`；写入 scope 的 enabled=true。 |
| `POST /api/skills/{skill_id}/disable` | 与 enable 相同；写入 enabled=false。 |
| `POST /api/skills/{skill_id}/retire` | JSON `{expected_revision, reason?}`；标记退役，只影响后续 Run。 |
| `GET /api/runs/{run_id}/skills` | 返回该 Run 的 snapshot 与实际 load 记录，仅可访问当前 actor 的 Session Run。 |

`POST /api/skills/imports` 使用受限的 `application/zip` 请求体和 `X-Skill-Filename` 文件名 header；header 只允许 basename，长度最多 255 字符，不参与存储路径推导。避免为了一个上传接口引入不受控的 multipart 解析面。预检成功响应至少包含 `import_id`、`expires_at`、`preview`、`warning_codes`；`preview` 包含内部 `skill_id`、display name、version nullable、description、`content_sha256`、文件清单、依赖声明和来源提示。

所有 `SkillSummary` 至少包含 `skill_id`、`display_name`、`description`、`version` nullable、`content_sha256`、`source_type="local_zip_unverified"`、`retired`、`effective_enabled`、`enablement_revision` 和依赖状态；不得包含本机绝对路径。所有接口沿用 WebUI Token、Local Origin、请求体上限和审计合同；`enable`、`disable`、`retire` 等变更既有记录的接口都要求 `expected_revision` 并在冲突时返回 HTTP 409 `stale_revision`。scope 首次创建时 `expected_revision=0`。除导入预检警告外，错误一律使用第 4.3.1 节响应形状；Skill 详情和 Run 历史的授权失败不得泄露其是否存在。

## 8. 分批实施与验收

### 8.1-A：Skill 包、注册表与安全导入

实现：`SkillSettings`、`skills_root` 推导与 preflight 写权限检查；ZIP 预检、staging TTL 清理、原子安装、SQLite migration 与 registry、宽容 manifest 解析、导入审计。新增的 Skill Service 是应用服务，不得放入 Tool 或 WebUI 层。

验收：合法 ZIP 与常见无版本/无 frontmatter Skill 可导入；Zip Slip、符号链接、压缩炸弹、无有效 `SKILL.md`、重复目标路径和超限包均 fail closed；不可解析的可选 YAML 以安全警告降级；预检、确认、重复确认、过期、失败与异常中断均不产生残留已安装包或不一致 DB 事实。

### 8.1-B：启用范围、Run snapshot 与渐进加载

实现：全局/workspace enablement 与 CAS；与 Run claim 同事务的 snapshot；稳定、安全的 Context catalog projector；`read_skill` Tool 与 `run_skill_loads`；Run 历史投影。需要更新 Application bootstrap、`ToolDependencies`、静态 Tool config、AgentLoop/ContextAssembler、WebSocket message schema 与 SQLiteStore；新增 SQLite migration 并递增 `SCHEMA_VERSION`，更新固定 Context 后递增 `PROMPT_VERSION`。不得修改 ToolRuntime 的治理语义。

验收：Skill 仅在启用后下一次 Run 可见；Run 运行中导入/停用不改变其 snapshot；模型不会看到绝对路径；目录顺序跨调用稳定；外部名称/description 不能突破 Context 数据块；用户从 `$` 候选显式选择的 1 至 5 个 Skill 均会记录在 Run snapshot，且其完整说明会投影到本轮 Context；第 6 个、重复、失效或不在 snapshot 的 ID 会被 Gateway 拒绝；`read_skill` 不能读取未 snapshot、已篡改、非 reference 或二进制内容；Skill 不能改变 Tool allowlist、Policy 或审批。

### 8.1-C：WebUI 真实目录与导入交互

实现：复用 nanobot Skills Catalog，接入真实 FleetOps API；导入预检预览与确认、启停、退役、详情、`$` 多选标签和 Run 历史可追溯展示。

验收：Settings 页面不再是占位；列表、详情、依赖缺失、预检警告、导入失败/成功、CAS 冲突、退役和刷新恢复均来自真实后端事实；第 6 个 `$` 选择无法加入标签；移动端无溢出；不复用 nanobot 的假业务 API。

### 8.1-D：测试、发行与上游同步

至少覆盖：

1. nanobot `SkillsLoader` 的 metadata、依赖、禁用和渐进披露基线；
2. ZIP MIME/魔数、路径、大小、压缩比、加密、符号链接、嵌套根目录、staging TTL 和原子移动边界；
3. 无 frontmatter、缺少字段、不可解析 YAML、过长显示字段、同名/同版本/不同 hash 和完全相同内容重复导入；
4. 全局/workspace 覆盖规则、CAS、退役及 Run claim 与 snapshot 的事务原子性；
5. catalog 的稳定排序、JSON 转义、外部标签注入、无绝对路径和 Context Window 失败语义；
6. `selected_skill_ids` 的 0 至 5、重复、失效、停用与 workspace 不匹配情形；
7. `read_skill` 的 schema、输出限额、取消、Artifact/Evidence、完整性校验、reference 边界与 load 审计；
8. 浏览器导入、确认、详情、启停、退役、Run Skills 区块、刷新恢复和移动端；
9. 真实 Gateway、Electron、wheel、Import Linter、包发布和 nanobot 同步门禁。

## 9. 本阶段明确不做

- 不编写或随包内置具体 Coding、运维、发布等业务 Skill；
- 不做 Skill 市场、联网搜索、下载、评分、签名中心或自动更新；
- 不自动安装依赖，也不执行 `scripts/`；
- 不做 MCP、动态 Python 插件、远程不可信 Tool 加载或热加载；
- 不做 RAG、embedding、向量数据库、文档库或长期事件记忆；
- 不让 Skill 包修改模型 Provider、系统 Prompt、Policy、批准范围、机器范围或 Tool allowlist。
- 不要求外部包作者遵循 FleetOps 专有 manifest；本阶段也不宣称本地 ZIP 的作者身份已验证。
- 不扫描 Workspace、用户 Home、`.claude`、`.agents`、`.opencode` 或任意配置路径自动发现 Skill；也不支持 URL Skill index、远程下载、自动刷新或版本替换。
- 不把 Skill 读取本身作为审批/授权项；用户的导入和启用决定了它是否进入后续 Run snapshot，`read_skill` 只执行 snapshot 授权。
- 不提供立即物理删除、编辑外部包、正文自动摘要、description 省略或自动判断模型是否“使用了 Skill”的功能。

## 10. 完成定义

Phase 8.1 完成必须同时满足：

- 用户可以把外部下载的 ZIP 以可预览、可确认、可审计的方式导入；
- 导入包仅保存于 `FLEETOPS_APP_APP_DATA_ROOT` 下的受控 Skill 目录；
- 所有安装、启用、停用、退役与实际 Run 使用均有可恢复事实；
- ZIP 预检、确认安装、重复确认、失败、取消和过期均满足第 4.3 节的安全、原子性与错误合同；
- 同名包从不静默覆盖；工作区 enablement 覆盖 global enablement；
- Agent 按需读取已冻结的 Skill，而不是无界注入全部内容；
- 模型 catalog 仅由 Run snapshot 构造，稳定排序并安全结构化；外部 metadata 不会成为 Prompt 结构或系统规则；
- 用户通过 `$Skill` 明确选择时，1 至 5 个 Skill 的名称、版本与完整说明会在同一 catalog 中标记并可追溯；完整 `SKILL.md` 仍只能通过受控 `read_skill` 按需读取；
- `read_skill` 只能读取当前 snapshot 内哈希完整的 `SKILL.md` 或 `references/` UTF-8 文本，且每次读取都可追溯；
- 外部 Skill 永远不获得 Tool、执行、权限、审批或 Policy 的旁路能力；
- nanobot 的 Skills UI 与渐进披露经验被直接复用，FleetOps 专属治理边界由后端事实实现；
- 全量单元、契约、真实 Gateway、浏览器、Electron、包发布和同步检查通过。

## 11. 2026-08-22 现场反馈修订计划：永久历史与宽容 ZIP 导入

本节来自真实 WebUI 使用反馈，作为 Phase 8.1 的增量实施约束。若与前文的“过期 Session 不可见”或“ZIP 仅允许直接根/单包装目录”冲突，以本节为准；Skill 的不可信数据、权限隔离、Run snapshot、内容完整性和审计边界保持不变。

### 11.1 修改一：历史会话永久保留、只读查看与安全续聊

#### 11.1.1 参考实现结论

- 参考 `D:\CodexWorkSpace\nanobot-main\nanobot\webui\session_list_index.py`：持久历史是权威事实，侧栏索引只是可重建投影；历史列表按可见消息活动时间稳定排序，不因进程重启丢失。
- 参考 `D:\CodexWorkSpace\nanobot-main\nanobot\session\manager.py::fork_session_before_user_index` 与 `nanobot\webui\forking.py`：从历史继续时创建新的会话事实，复制允许进入模型的公开历史，清除易变运行状态，不复活旧会话的权限或执行状态。
- FleetOps 继续使用现有 `sessions.sqlite3` 作为权威存储，不增加第二套会话数据库或仅供 UI 使用的不可恢复历史文件。

#### 11.1.2 后端修改

1. 系统空闲过期只把 Session 转为 `expired`，不删除 Session、Message、Run、ToolCall、Interaction、Artifact 或 Skill snapshot/load 事实。
2. `GET /api/sessions` 返回 `open`、`running` 与 `expired` 会话；仅显式由用户关闭/删除的 `closed` 会话保持隐藏。
3. 增加只读历史读取路径：actor 校验保持不变，但允许读取 `expired` Session 的 thread、Run 和 Artifact 元数据；所有写操作、Tool 调用、交互回复、范围修改和旧 Run 恢复仍拒绝 `expired` Session。
4. 增加 `POST /api/sessions/{session_id}/continue`：
   - 仅当前 actor 可调用；
   - 创建新的 `open` Session，使用当前 Agent/Workflow/Prompt/Tool/Policy 版本；
   - 默认沿用来源会话的 workspace 作为用户可见上下文起点，但恢复为 `approval_required`，机器范围为空，scope/config revision 从 1 开始；
   - 仅复制可公开的 user/assistant 文本语义历史，不复制 ToolCall、ToolResult、Interaction、Authorization、ReusableGrant、PreparedAction、审批状态、Run snapshot 或运行中状态；
   - 新旧会话关系写入新增的 `session_continuations` 审计事实，复制消息在 protocol 中记录来源 Message ID；
   - 创建与历史复制在同一 SQLite 事务中完成，失败不留下半创建 Session。
5. SQLite schema 递增并增加 `session_continuations(new_session_id, source_session_id, created_at)`；历史事实没有自动物理清理任务。

#### 11.1.3 WebUI 修改

1. 侧栏加载并展示 `expired` Session，保留标题、预览、工作区和更新时间，明确标记为“历史/只读”。
2. 点击过期会话时通过 REST 读取持久 thread，不发起可执行 WebSocket attach；输入框、审批和范围修改保持禁用。
3. 历史会话页面提供唯一主操作“基于历史继续”：成功后切换到新 Session，并通过正常 WebSocket attach 恢复实时能力。
4. 新 Session 在侧栏作为独立会话展示；原历史记录保持不变，便于追溯。

#### 11.1.4 验收

- 进程重启、端口重启和超过空闲 TTL 后，历史会话仍出现在侧栏并可完整只读回放。
- 过期会话不能提交消息、调用 Tool、回复旧审批或沿用旧 grant。
- 一键续聊会生成新 Session ID；模型可见公开对话语义，但数据库中不存在从来源会话复制的授权、ToolCall、Interaction 或 Skill Run snapshot。
- 新会话发生失败时来源历史不变；新会话创建事务失败时无孤立复制消息。

### 11.2 修改二：参考 cc-switch 的宽容 Skill ZIP 导入

#### 11.2.1 参考实现结论

- 参考 `D:\CodexWorkSpace\cc-switch-main\src-tauri\src\services\skill.rs::install_from_zip`、`extract_local_zip_in`、`scan_skills_in_dir`：先按总预算安全解压，再递归扫描 `SKILL.md` 作为 Skill 根锚点；允许 ZIP 包含仓库包装目录、README、文档和其他非 Skill 顶层内容。
- 复用其“以真实读取字节累计总解压预算”“临时目录作用域结束自动清理”“找到 Skill 根后不继续把其子目录误判为第二个 Skill”“BOM 与 metadata 解析失败宽容回退”的思路。
- 不复用 cc-switch 的多应用分发、远程仓库、在线市场、同名覆盖、脚本执行或符号链接物化能力。

#### 11.2.2 ZIP 识别与解压修改

1. 继续要求本地文件名以 `.zip` 结尾并验证 ZIP 魔数；Content-Type 宽容接受 `application/zip`、`application/x-zip-compressed` 和浏览器常见的 `application/octet-stream`。
2. 所有中央目录条目仍先执行路径穿越、绝对路径、盘符、Windows 设备名、NUL、规范化重复路径、加密条目和非普通文件检查；不得使用 `extractall()`。
3. 不再要求 ZIP 顶层“只能有一个目录”：完成安全校验后递归查找大小写敏感的 `SKILL.md`，跳过隐藏目录和缓存目录；解析优先级为：
   - ZIP 根目录的 `SKILL.md`；
   - 唯一的非隐藏嵌套 `SKILL.md`；
   - 多个候选时不静默猜测，返回 `skill_root_ambiguous`，后续可扩展候选选择 UI。
4. 选定 Skill 根后只把该目录子树规范化为安装包根；根外 README、仓库配置、示例和其他文件只参与 ZIP 安全预算，不写入最终 package，也不进入 Context。
5. 保留 ZIP Slip、加密、重复目标、外部链接和内容哈希 fail-closed；`scripts/`、`assets/`、`references/` 可以保存，但不自动执行或授权。

#### 11.2.3 宽容限额与 metadata 修改

1. 默认导入预算调整为贴近 cc-switch 的实际生态包：ZIP 请求 128 MiB、10,000 个条目、单文件 512 MiB、总解压 512 MiB、`SKILL.md` 1 MiB；取消容易误伤图片/文本包的静态压缩比拒绝，改由实际流式读取总字节预算防压缩炸弹。
2. 所有限额仍由 `FLEETOPS_SKILLS_*` 集中配置，不提供浏览器端绕过入口；超限错误消息明确指出是请求、条目、单文件、总解压还是 `SKILL.md` 上限。
3. `SKILL.md` 解析接受 UTF-8 BOM、纯 Markdown、常见 YAML frontmatter；`name`/`description` 缬失时继续安全回退，避免只因生态差异拒绝整个 Skill。
4. 支持展示 `license`、`compatibility`、`metadata.author`、`metadata.version` 与 `allowed-tools`；`metadata.version` 可作为顶层 `version` 缺失时的展示回退。
5. `allowed-tools`、scripts 和其他生态字段均标记为“FleetOps 未启用”，绝不修改静态 Tool allowlist、Policy、审批或 Session Scope。

#### 11.2.4 WebUI 与错误可解释性修改

1. API 错误保留稳定 `error.code` 与安全 message；WebUI 不再把所有失败折叠成“ZIP 无效”。
2. 导入失败提示区分根目录未找到、多个 Skill 根、具体预算超限、路径不安全、加密/链接不支持和 metadata 警告，并给出可执行的重新打包建议。
3. 预览增加被选中的 ZIP 内相对 Skill 根、忽略的根外条目数量、兼容字段与未启用字段提示；不得显示 staging 或 App Data Root 绝对路径。

#### 11.2.5 验收

- 可导入直接根、单包装目录、GitHub 仓库包装目录、带顶层 README/许可证文件和多层 `skills/<name>/SKILL.md` 的单 Skill ZIP。
- 用户现场出现的 `skill_root_invalid` 包可在不降低路径安全的前提下预览；原 `zip_limit_exceeded` 包在新的 128 MiB/512 MiB/10,000 条默认预算内可导入。
- 多个 Skill 根返回明确的 `skill_root_ambiguous`，不静默安装错误目录。
- Zip Slip、重复规范化路径、加密条目、外部链接、实际解压超过总预算和安装后内容篡改仍被拒绝。
- WebUI 展示后端真实错误码；导入、确认、取消、过期、重复确认和异常中断不留下 staging 或不一致数据库事实。

### 11.3 已由 Phase 8.1.1 取代：同一历史会话连续对话

本节原先的“恢复即撤销授权、重置模式与 Scope revision”方案已废止。完整产品与技术决定见 `PHASE8_1_1_SESSION_CONTINUITY_AND_SKILL_RUNTIME_COMPATIBILITY_DEVELOPMENT_GUIDE.md`。

当前行为是：历史 Session 使用同一 ID 续聊；每个新 Run 从当前运行时重新解析 Agent、Prompt、静态 Tool、Policy 和 Skill catalog，并保存自己的不可变 snapshot。重新打开 Session 只恢复活动状态与 TTL，不批量撤销 grant、authorization、Interaction 或 `full_auto`；授权事实只在实际消费时按当前 Policy、Tool schema、Scope、目标和期限复核。中断或未知副作用的旧 Run 绝不自动重放。

## 12. 完成记录

Phase 8.1 已完成 Skill ZIP 预检、原子安装、应用数据目录 SSOT、元数据与文件哈希校验、启用范围、Run snapshot、read_skill、依赖提示、详情 API 和安全错误码闭环。Skill 包目录缺失时可通过同一 ZIP 重新物化恢复，不需要先删除数据库记录。
