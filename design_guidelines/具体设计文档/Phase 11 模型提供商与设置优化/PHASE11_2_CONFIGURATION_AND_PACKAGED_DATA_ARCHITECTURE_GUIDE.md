# Phase 11.2：统一配置与 EXE 数据根架构实施指南

- 状态：架构决策已冻结，待实施
- 日期：2026-08-27
- 上位阶段：Phase 11 - 模型提供商与产品设置优化
- 前置阶段：[Phase 11.1 模型提供商管理与设置优化实施指南](./PHASE11_1_MODEL_PROVIDER_MANAGEMENT_IMPLEMENTATION_GUIDE.md)
- 责任范围：产品设置、模型与嵌入模型接线、数据根、资源根、EXE 启动参数、`.env` 退役、迁移和验收
- 非目标：本阶段不放宽 Tool、Policy、审批、审计、主机凭据或 Session 的既有安全边界

## 1. 冻结结论

FleetOps 采用“统一配置服务，分层持久化”的方案，不采用“一个明文配置文件承载所有配置”的方案。

1. 模型提供商、模型 Profile、默认模型和模型状态继续以现有 `fleetops-data/sessions.sqlite3` 中的 Phase 11.1 表为唯一真相源；不创建 `model-providers.json`、`model-providers.yaml` 或 `.env` 副本。
2. API Key、搜索密钥、SSH 密码/私钥和其他 Secret 继续只保存到各自的 Windows DPAPI 凭据存储；SQLite、JSON、YAML、日志和导出均不得保存明文 Secret。模型 API Key 仅允许在 Phase 11.1 定义的已认证本机提供商设置 DTO 中短暂回显，不构成第二持久化来源；其他 Secret 与其他浏览器 DTO 不适用该例外。
3. 可由用户修改的非敏感产品设置进入同一 SQLite 文件中的版本化 `application_settings` 聚合，并由 `ApplicationSettingsService` 统一读写。它是“统一配置中心”，但不是不受约束的键值对仓库。
4. Tool Policy、拒绝规则、Agent 工具声明和插件清单属于产品安全与发布资源，继续作为随包只读配置，不进入 Settings 页面，不转存为用户可写配置。
5. 最终 EXE 不读取、也不携带 `.env`。`.env` 只在升级迁移窗口中由受控导入器显式读取一次；迁移后由用户自行删除原文件，产品不自动删除包含 Secret 的用户文件。
6. 标准安装的可变数据根不放在安装目录，而是放在 Electron `userData` 下。仅便携版可显式把数据根设为 EXE 同级的 `fleetops-data`，且必须先通过可写性检查。

这六项共同解决两个问题：模型配置不退回为文件编辑，且安装、升级、权限与数据备份不会依赖当前工作目录或仓库路径。

## 2. 两类根目录与路径决策

配置系统必须在打开 SQLite 之前确定路径。为此新增不可变 `AppPaths`，由启动器创建后注入所有 Bootstrap、Preflight、Console、WebUI 和服务工厂；业务代码不得自行从 `Path.cwd()`、`__file__` 或环境变量推导持久化路径。

| 概念 | 用途 | 写入规则 | 来源 |
| --- | --- | --- | --- |
| `resource_root` | 打包的 WebUI 静态资源、默认 Agent/Plugin/Policy YAML、内置提示词和版本信息 | 只读 | 打包器/安装目录；开发时为仓库受控资源目录 |
| `data_root` | SQLite、DPAPI 凭据、附件、工件、审计、Trace、插件运行数据和诊断 | 唯一可写产品状态根 | Electron/Console 的显式启动参数 |
| `workspace_root` | 用户选择或默认的受治理工作区 | 独立于产品数据根 | `application_settings` 中的默认值，Session 可另行选择 |

### 2.1 `data_root` 选择顺序

生产启动必须只按以下顺序选择；选定后将绝对规范化路径写入本进程的 `AppPaths`，不再接受二次覆盖。

1. 用户显式的 `--data-dir <absolute-path>`；这是 Console、Gateway、自动化脚本和便携版的通用入口。
2. Electron 标准安装由主进程传给 Gateway 的 `--data-dir <app.getPath('userData')/fleetops-data>`。
3. 明确的 `--portable` 模式使用 `<exe-dir>/fleetops-data`。只有目录创建、临时文件写入和 SQLite 探测全部成功时才允许启动；失败必须报告错误并退出，不得静默改写到其他目录。
4. 仅开发构建允许仓库内 `<repo>/fleetops-data` 默认值，且必须由开发启动脚本明确传入，不得依赖 Python 模块位置推断。

标准安装不能把安装目录作为默认数据根。Windows 的 `Program Files` 通常不可写，升级可能替换安装树，卸载也可能误删业务数据；这些行为都与持久 Session、DPAPI 凭据和审计保留冲突。便携模式是用户主动选择的发行模式，不是标准安装的降级回退。

标准安装的 Electron 主进程必须在 `ready` 之前显式创建并固定 `userData` 到 `%APPDATA%/FleetOps`，再把 `<userData>/fleetops-data` 作为 Gateway 的 `--data-dir`。不得依赖 Electron 从可变 `package.json.name` 推导默认目录；产品显示名、NPM 包名、构建目录或安装目录的改变都不能改变这个路径。

### 2.2 资源配置的发布边界

仓库内现有 `config/agents/`、`config/plugins/` 和 `config/policies/` 是版本控制下的发布资源。打包时必须作为 Python/Electron 资源随包包含，并由 `resource_root` 解析为只读文件；部署运行时不得要求当前工作目录恰好是仓库根目录。

`FleetOpsSettings.agent_config_path`、`plugin_config_path`、`policy_path` 和 `deny_patterns_path` 的职责改为由 `AppPaths` 提供的资源定位结果，而不是用户在 `.env` 中填写的自由路径。需要开发实验的替换资源只能通过显式开发命令行参数提供，且必须在启动诊断中标记为 `development_override`。

## 3. 最终目录布局

以下布局定义了标准安装和便携安装中 `data_root` 的唯一结构。所有目录由具体服务按需创建；不存在的可选目录不表示配置错误。

```text
<data_root>/
  sessions.sqlite3                         # Session、Run、模型注册表、application_settings
  credentials/
    model-credentials/                     # ModelSecretStore 的 DPAPI ciphertext
    ...                                    # 现有 SSH/Search 等受控凭据存储
  artifacts/
    metadata/
    <session-id>/
  attachments/
    managed/
    tmp/
  plugins/
    knowledge/
    memory/
  skills/
    packages/
    staging/
  audit/
    audit.jsonl
  trace/
    runtime.jsonl
  diagnostics/                             # 仅脱敏诊断导出
  backups/                                 # 明确触发的 SQLite 备份，不含明文 Secret
```

不得在 `data_root` 创建下列真相源：

- 任何包含 API Key、Token、密码或私钥的 `.env`、JSON、YAML、CSV；
- `model-providers.*`、`application-settings.*` 的可编辑明文副本；
- 从 SQLite 无条件导出的未脱敏数据库转储；
- 未经用户确认的自动 `.env.bak` 或包含旧 Secret 的迁移备份。

允许生成的文件只有运行数据、受 DPAPI 保护的凭据、数据库备份和经过 DTO 脱敏的诊断导出。备份与导出能力必须单独设计访问控制、保留期和用户确认，不能作为普通启动副作用。

## 4. 配置分类与权威存储

| 类别 | 典型字段 | 权威位置 | 生效语义 | 禁止项 |
| --- | --- | --- | --- | --- |
| 模型连接 | Provider、Base URL、Profile、能力、默认模型、启用状态 | `sessions.sqlite3` 的 Phase 11.1 模型表 | 保存后原子发布；新 Session/下一次 Run 使用新目录 | 文本文件、localStorage、可编辑模型导出 |
| 嵌入模型 | active/pending embedding profile、维度、重建状态 | 模型表及知识库 generation 元数据 | 用户确认重建后切换 | `KnowledgeEmbeddingSettings` 直接持有 `.env` Key |
| 密钥 | API Key、Search Key、SSH Secret | `credentials/` 中的专用 DPAPI Store | 保存后与引用配置一起恢复 | SQLite/JSON/YAML/日志/响应中明文 |
| 普通产品设置 | Runtime、Context、附件限制、Skill 限制、Search 元数据、LSP、Trace、默认工作区 | `sessions.sqlite3` 的 `application_settings` | 保存后标明 `restart_required`，重启 Gateway 后生效 | 每个模块各自读取 `.env` |
| 安全与产品资源 | Policy、拒绝规则、内置 Agent/Plugin 定义 | `resource_root` 中的随包 YAML | 发布时固定 | Settings 页面任意编辑、写入 `data_root` 覆盖 |
| Session/Project 业务状态 | Session 选择的模型、项目工作区、项目服务器范围 | 既有业务表 | 按既有领域合同生效 | 错当成全局设置写入 `application_settings` |
| UI 外壳私有偏好 | Electron 窗口状态等 | Electron `userData` 自身机制 | Electron 管理 | 写入后端配置表或携带 Secret |

`application_settings` 仅保存全局、非敏感、产品定义的字段。Phase 11.2 不引入“任意字符串 key + 任意 JSON value”的扩展点，也不把 Project/Session 状态塞入全局设置聚合；需要新设置时先扩展受 Pydantic 校验的模式，再添加迁移和 API 字段。

## 5. SQLite 设置聚合设计

### 5.1 表与版本

在现有 `sessions.sqlite3` 中新增下列表，不新增第二个 `settings.sqlite3`。模型配置已与 Run 快照、操作回执和审计形成关联，将普通设置放在同一数据库可复用迁移、事务、备份与恢复机制，并避免出现两个版本不一致的本机配置库。

```sql
CREATE TABLE application_settings (
  singleton INTEGER PRIMARY KEY CHECK (singleton = 1),
  schema_version INTEGER NOT NULL,
  revision INTEGER NOT NULL,
  payload_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);

CREATE TABLE application_settings_operations (
  operation_id TEXT PRIMARY KEY,
  request_hash TEXT NOT NULL,
  stage TEXT NOT NULL CHECK (stage IN ('pending', 'completed', 'failed')),
  result_json TEXT,
  failure_code TEXT,
  created_at TEXT NOT NULL,
  completed_at TEXT
);

CREATE TABLE application_settings_migrations (
  migration_version INTEGER PRIMARY KEY,
  source_summary TEXT NOT NULL,
  result TEXT NOT NULL,
  failure_code TEXT,
  completed_at TEXT NOT NULL
);
```

`payload_json` 是一个由 `ApplicationSettingsSnapshot` 独占的、版本化的 Pydantic 文档；它不接受未知字段。读路径先读数据库，再使用代码内受控默认值补齐历史 schema，最后校验上界和相互约束。写路径必须验证完整候选快照，执行 `expected_revision` CAS，并保存由服务端生成或验证的 `operation_id`。

重放同一 `operation_id` 必须返回第一次的回执；复用同一 ID 但请求摘要不同必须拒绝。并发页面提交旧 revision 必须返回 `settings_conflict`，不得静默最后写入者覆盖。

### 5.2 初始字段集合

Phase 11.2 的 `ApplicationSettingsSnapshot` 只包含当前已经存在且明确可配置的非敏感字段：

```text
runtime:
  max_steps, max_llm_calls, max_tool_calls, max_wall_seconds,
  min_llm_start_seconds, finalization_reserve_seconds,
  provider_timeout_seconds, max_concurrent_tools, max_concurrent_hosts

context:
  max_tokens, max_evidence_tokens, max_packet_bytes, max_packet_chars,
  compaction_auto, compaction_trigger_percent, compaction_buffer_tokens,
  compaction_output_tokens, preserve_recent_min_tokens,
  preserve_recent_max_tokens, compaction_tool_output_chars, compaction_tail_turns

application:
  default_workspace_root, trace_enabled, session_expiry_scan_seconds,
  local_observe_window_ms, local_global_timeout_ms,
  local_pending_output_limit_chars, local_tail_output_limit_chars,
  local_doom_loop_threshold, local_termination_grace_ms

attachments:
  max_count, max_file_bytes, max_total_bytes, staging_ttl_seconds,
  max_filename_chars, chunk_bytes

skills:
  max_archive_bytes, max_file_count, max_file_bytes, max_total_bytes,
  max_skill_markdown_bytes, staging_ttl_seconds

search:
  provider, credential_ref, credential_version, endpoint,
  timeout_seconds, max_results

lsp:
  enabled, python_command, typescript_command,
  request_timeout_seconds, max_source_bytes, max_results
```

`max_tokens`、工具并发、文件大小、超时和命令路径仍须受代码内硬上限、Policy 和平台能力校验约束。Settings 中的“可编辑”不等于用户可以解除系统安全界限。

`data_root`、`resource_root`、数据库路径、凭据根和审计根不属于 `ApplicationSettingsSnapshot`；它们是 `AppPaths` 派生路径。把数据根写到位于数据根内部的配置中会产生启动循环，也会让安装器和便携模式无法可靠决定数据位置。

### 5.3 运行时装配与生效边界

Phase 11.2 中，模型目录继续支持 Phase 11.1 的保存后原子热替换。其他后端设置统一采用“保存成功，Gateway 重启后生效”的语义；页面必须返回并显示 `restart_required=true`。这避免已创建的 `RuntimeBundle`、Tool、LSP 进程、附件服务和插件模块只部分换用新参数。

每次启动的顺序固定为：

```text
启动器决定 AppPaths
  -> 打开 sessions.sqlite3 并执行所有迁移
  -> 读取并校验 ApplicationSettingsSnapshot
  -> 读取模型注册表与 DPAPI 凭据，发布 ModelRuntimeRegistry
  -> 从同一设置快照构造 Runtime、Context、附件、Skill、Search、LSP、插件
  -> 启动 WebUI / Console
```

Preflight、Doctor 与实际 Gateway 必须接收同一个 `AppPaths` 和同一份已校验快照。禁止 Preflight 从 `.env` 验证一套路径、Gateway 从默认值启动另一套路径。

## 6. 嵌入模型收口

Phase 11.1 已将旧 `FLEETOPS_KNOWLEDGE_EMBEDDING_*` 导入为 `embedding` Profile，但当前知识库仍通过 `KnowledgeEmbeddingSettings()` 直接构造 OpenAI embedding 客户端。Phase 11.2 必须删除这条平行来源。

1. 新增 `KnowledgeEmbeddingRegistry`，它只从 `ModelRuntimeRegistry` 的 embedding Profile 与 `ModelSecretStore` 构造受限 embedding client。
2. `model_config_state.active_embedding_profile_id` 是唯一生效嵌入模型；`pending_embedding_profile_id` 只表示用户选择的候选，不得立即混入现有向量库。
3. Base URL、request model ID 或 embedding dimension 改变时，相关项目标记为 `rebuild_required`；用户确认后逐项目构建新 generation，成功后才切换。
4. `LlamaIndexSemanticIndex` 的 1536 维硬编码改为 Profile capability，并把 profile ID、capability revision 和 chunk profile 固化到 generation 元数据。
5. Knowledge 插件无可用 embedding Profile 时只保留关键词检索并报告安全状态；不得回退到 `.env` 或默认 OpenAI URL。

完成后删除 `KnowledgeEmbeddingSettings` 的 `BaseSettings` 职责及其 `.env` 字段，知识库运行时不会再读取或保存嵌入 API Key；只有通用提供商设置编辑器可按 Phase 11.1 的本机认证例外回显对应 Key，Knowledge DTO 与 RAG 链路不得暴露它。

## 7. `.env` 退役与一次性迁移

### 7.1 目标状态

产品运行时代码不得存在 `SettingsConfigDict(env_file='.env')`、`dotenv_values()`、`load_dotenv()`、`Path.cwd() / '.env'` 或“环境缺失则回退 `.env`”的路径。`FLEETOPS_*` 进程环境变量也不是正式产品配置接口；仅测试和开发启动脚本可在明确隔离的 fixture 中使用。

Phase 11.1 的模型迁移记录保留，且仍是模型数据的唯一历史迁移依据。Phase 11.2 新增普通产品设置的独立迁移记录，避免把模型迁移与普通设置迁移耦合成一次不可诊断的大事务。

### 7.2 升级导入规则

首次升级到 Phase 11.2 时，允许用户通过以下显式动作导入旧文件：

- Console：`fleetops-console settings import-legacy-env --file <absolute-path>`；
- WebUI：仅在未完成普通设置迁移时展示本地文件选择的“导入旧 .env”操作；文件内容只提交给本机 Gateway，不写入浏览器状态、日志或审计详情。

打包 EXE 不自动扫描当前目录、安装目录或用户目录的 `.env`。开发环境可以由开发脚本显式传入仓库根 `.env`，但这不是发布行为。

导入映射如下：

| 旧前缀 | 目标 | 规则 |
| --- | --- | --- |
| `FLEETOPS_RUNTIME_*` | `application_settings.runtime` | 严格验证所有边界和交叉字段 |
| `FLEETOPS_CONTEXT_*` | `application_settings.context` | 严格验证所有边界和交叉字段 |
| `FLEETOPS_APP_WORKSPACE_ROOT` 等非派生应用设置 | `application_settings.application` | 路径必须存在且可访问；数据根与派生路径永不导入 |
| `FLEETOPS_ATTACHMENTS_*`、`FLEETOPS_SKILLS_*` | 对应设置子文档 | 仅接收受支持字段 |
| `FLEETOPS_SEARCH_*` | `application_settings.search` | 只导入 provider、endpoint、credential ref/version；Key 必须已经在安全存储中 |
| `FLEETOPS_LSP_*` | `application_settings.lsp` | 命令按现有受限解析器验证 |
| `FLEETOPS_LLM_*`、`FLEETOPS_SECONDARY_LLM_*`、`FLEETOPS_EVAL_SECONDARY_LLM_*` | Phase 11.1 模型迁移 | Phase 11.2 不重复导入 |
| `FLEETOPS_KNOWLEDGE_EMBEDDING_*` | Phase 11.1 embedding Profile + Phase 11.2 registry 接线 | Phase 11.2 不保留明文或平行设置 |
| `FLEETOPS_APP_APP_DATA_ROOT`、Session/Artifact/Credential 路径 | 忽略并给出安全提示 | 数据根只能由启动器决定 |

导入成功或失败都必须写入不含原文和 Secret 的终结迁移记录。用户可在失败后修复文件并使用新的 `operation_id` 手动再次导入；系统不能在每次启动时自动重复解析 `.env`。成功导入后应提示用户“原 `.env` 已不再被 FleetOps 使用，可在确认后手动删除”。

### 7.3 删除顺序

只有同时满足以下条件，才可从仓库和发布包删除 `.env` 兼容实现：

1. 聊天模型与嵌入模型都只由注册表和 DPAPI 构造；
2. 所有普通设置都只从 `ApplicationSettingsSnapshot` 注入；
3. Preflight、Doctor、Console、Gateway 与 Electron 都不再调用 dotenv 读取；
4. 迁移命令已覆盖受支持的旧字段，并具备成功、无文件、损坏文件和冲突的测试；
5. 发布说明已告知用户手动移除遗留 `.env`。

完成后删除 `.env.example` 的产品配置职责、`python-dotenv` 的生产依赖和所有 `env_file` 声明。测试可改用直接构造 Pydantic 快照与临时 SQLite，而不是在工作目录写 `.env`。

## 8. EXE、Electron 与 Console 启动合同

### 8.1 Gateway 参数

`fleetops.webui.gateway_main` 增加必需参数 `--data-dir` 与内部参数 `--resource-dir`。Electron 主进程启动 Python Gateway 时传递这两个参数，替代当前通过 `FLEETOPS_APP_DATA_ROOT` 注入子进程环境变量的方式。

```text
fleetops-local-gateway \
  --environment demo \
  --port <reserved-loopback-port> \
  --static-dir <packed-webui-dir> \
  --resource-dir <packed-fleetops-resource-dir> \
  --data-dir <electron-userData/fleetops-data>
```

`--static-dir` 只解决浏览器静态资源；`--resource-dir` 解决后端默认 YAML 和其他只读资源；两者均不是数据目录。Gateway 需要把解析后的 `AppPaths` 显式传给 `build_production_webui()` 和所有 Bootstrap 函数。

Console 也接受 `--data-dir`、`--resource-dir` 和 `--portable`，并在未给出数据根时使用与当前发行类型一致的默认策略。Console 与 WebUI 不能因入口不同而创建两套数据目录。

### 8.2 便携模式

便携版采用一个明确的标记文件 `<exe-dir>/fleetops-portable.json`，内容只包含：

```json
{"schema_version":1,"portable":true}
```

它不是产品设置文件，也不得包含路径、模型、Secret 或任意用户偏好。存在该文件时启动器等价于接收 `--portable`；不存在时绝不猜测用户希望把数据写入安装目录。便携数据仍位于 `<exe-dir>/fleetops-data`，用户可整体备份该目录，但 DPAPI 密钥绑定当前 Windows 用户，跨账户迁移后需要重新录入 Secret。

### 8.3 用户可感知的安装与升级合同

Phase 11.2 的标准发行物是一个普通 Windows 安装程序，例如 `FleetOps Setup 1.2.0.exe`。用户不需要理解 `data_root`、SQLite、DPAPI、模型迁移或命令行参数，正常路径固定为：

```text
首次安装
  用户运行 FleetOps Setup 1.2.0.exe
  -> 选择安装目录，例如 D:\Apps\FleetOps
  -> 安装程序只写入 D:\Apps\FleetOps
  -> 首次启动自动创建 %APPDATA%\FleetOps\fleetops-data

后续升级
  用户运行 FleetOps Setup 1.3.0.exe
  -> 选择同一安装目录 D:\Apps\FleetOps
  -> 安装程序识别为 FleetOps 的升级并替换程序文件
  -> 不删除或重建 %APPDATA%\FleetOps\fleetops-data
  -> 新版本首次启动完成数据迁移并继续显示已有数据
```

升级完成后，用户必须无需重新配置即可继续看到并使用：

- 已添加的模型提供商、Profile、默认模型和同一 Windows 用户的 DPAPI API Key；
- 已安装的 Skill、启用状态和其历史 Run 快照；
- Project、Session、消息、Run、审批、审计关联和历史展示；
- 附件、Artifact、知识库源、可恢复的向量 generation，以及普通产品设置。

安装目录只承载当前版本的 EXE、Python runtime、WebUI 与只读资源；用户数据并不依赖安装目录。因此即使安装器覆盖其中全部程序文件，只要以同一 Windows 用户和同一 FleetOps 产品身份升级，数据仍在稳定的用户数据根中。用户选择同一安装目录是正常升级流程的一部分，但数据保留不依赖“安装目录未被覆盖”这一偶然条件。

为实现此合同，正式 Windows 打包必须使用受控的 `electron-builder` + NSIS assisted installer，并永久固定以下身份：

```json
{
  "build": {
    "appId": "com.fleetops.agent",
    "productName": "FleetOps",
    "executableName": "FleetOps",
    "win": { "target": ["nsis"] },
    "nsis": {
      "oneClick": false,
      "allowToChangeInstallationDirectory": true
    }
  }
}
```

`appId` 一经首个正式版本发布不得改变。它是安装器升级/卸载身份和 Windows 应用身份；任何新版本使用不同 `appId`、不同安装器 GUID 或“FleetOps Beta”作为独立身份时，都必须被视为另一产品，不能宣称是无感升级。卸载器不得删除 `%APPDATA%\FleetOps` 或用户显式 `--data-dir` 的目录；若未来提供“删除所有用户数据”，必须是额外、默认不选中的确认操作。

### 8.4 升级执行与失败恢复

升级的完整性由启动时的 `DataUpgradeCoordinator` 保证，不能依赖安装器复制文件完成的偶然顺序：

1. 新版本启动时取得 `data_root` 独占升级锁；旧 Gateway 仍运行时显示“请先退出 FleetOps”，不并发迁移。
2. 读取当前 SQLite schema、数据格式版本和应用版本；若数据库来自未来版本，拒绝启动并绝不写入。
3. 对已有数据库使用 SQLite Backup API 在 `backups/` 建立带旧 schema 和时间戳的备份；文件系统数据迁移则在 staging 目录复制、校验 hash 后才原子切换。
4. 在单个 SQLite 事务内依序运行前向 migration，提交后执行 `PRAGMA integrity_check`、`PRAGMA foreign_key_check`、模型注册表构建和必需数据目录的可访问性检查。
5. 全部检查通过才记录“升级成功”版本并启动 Gateway；失败则回滚未提交事务，保留升级前备份和脱敏失败码，应用不得以半迁移数据继续运行。
6. 用户选择回退到旧 EXE 时，旧 EXE 必须因 schema 过新而拒绝写入；恢复路径是显式选择升级前备份。回退会放弃回退后新增的数据，因此不是普通升级成功路径的替代品。

这是一条“前向升级不丢数据”的合同，不承诺任意旧 EXE 能读写新 EXE 已迁移的数据，也不承诺跨 Windows 用户或跨机器直接复用 DPAPI Secret。

## 9. 服务与代码边界

实施应建立以下明确依赖方向：

```text
Electron/Console launcher
  -> AppPaths
  -> SettingsBootstrap
       -> SQLite application_settings
       -> ModelConfigurationService + ModelSecretStore
  -> immutable RuntimeConfigurationSnapshot
  -> Application / Plugins / WebUI
```

建议新增或改造的模块如下：

| 模块 | 责任 |
| --- | --- |
| `fleetops.bootstrap.paths` | 解析 `AppPaths`、发行类型、`--data-dir`、`--portable`、资源根和可写探测 |
| `fleetops.application.services.application_settings_service` | 设置 DTO、Pydantic 校验、CAS、幂等回执、迁移和脱敏投影 |
| `fleetops.infrastructure.session.sqlite` | `application_settings`、operation 和 migration 表的 schema/repository 迁移 |
| `fleetops.config.application`、`runtime`、`context`、`search`、`lsp` | 由 `BaseSettings` 改为纯 Pydantic schema/snapshot；不得读取环境或文件 |
| `fleetops.bootstrap.application` | 接收已构造的 `AppPaths` 与 `RuntimeConfigurationSnapshot`，禁止自行实例化设置类 |
| `fleetops.bootstrap.preflight` | 使用同一 Bootstrap 输出，不再单独构造 `FleetOpsSettings()` |
| `fleetops.plugins.knowledge` | 接入 `KnowledgeEmbeddingRegistry`，删除 `KnowledgeEmbeddingSettings` 的直接注入 |
| `fleetops.webui.gateway_main`、`webui/desktop/main.cjs` | 以 CLI 参数传递数据根和资源根，不再以 `FLEETOPS_APP_DATA_ROOT` 传递产品配置 |

`ApplicationSettingsService` 是唯一可写入口。HTTP 层、React 状态、插件和 Console 不能直接写 SQLite，不能自行保存 JSON，也不能绕过 revision/CAS。模型 CRUD 继续由 `ModelConfigurationService` 拥有；两者可以共享数据库迁移和事务边界，但不能合并成含大量 `if kind == ...` 的万能服务。

## 10. Settings API 与 UI 合同

新增本机认证 API：

| 方法 | 作用 |
| --- | --- |
| `GET /api/application-settings` | 返回当前非敏感设置快照、`revision`、`restart_required` 和字段状态 |
| `PATCH /api/application-settings` | 接收完整或受控 patch、`expected_revision`、`operation_id`；返回持久化快照 |
| `POST /api/application-settings/import-legacy-env` | 仅本机显式导入；返回脱敏导入摘要，不回显文件内容 |
| `GET /api/application-settings/migration-status` | 返回是否需要导入、终结状态和安全错误码 |

模型 API 仍独立于普通设置 API。Settings 页面可以将“模型与提供商”“运行与上下文”“本地集成”“诊断”放在同一导航下，但每个区域必须使用自己的 DTO、revision 和保存操作。浏览器不保存 API Key、完整设置真相源或迁移文件文本到 localStorage。

Phase 11.2 的普通后端设置保存后显示“下次重启本机服务时生效”，并提供不丢失草稿的冲突处理。模型保存继续沿用 Phase 11.1 的即时目录更新语义；页面不得把两种行为混为一谈。

## 11. 实施批次

1. **安装升级基线**：冻结 `appId`、产品名、NSIS upgrade identity 和安装器配置；在 Electron `ready` 前固定 `userData`；实现 `DataUpgradeCoordinator`、独占升级锁、备份目录和恢复入口。
2. **路径基线**：实现 `AppPaths` 和启动参数；将 Electron 的 `FLEETOPS_APP_DATA_ROOT` 改为 `--data-dir`；为标准、便携和开发三种路径策略写单元测试。
3. **配置聚合**：新增 SQLite 表、`ApplicationSettingsSnapshot`、Repository 和 Service；以当前 Pydantic 默认值建立初始行，并实现 CAS、`operation_id` 与迁移记录。
4. **启动统一**：改造 Gateway、Console、Doctor、Preflight 与 `build_fleetops_application()`，使它们只接受 Bootstrap 产出的不可变快照；删除运行时 `BaseSettings(env_file=...)`。
5. **设置接线**：把 Runtime、Context、附件、Skills、Search、LSP 和默认工作区切换到快照依赖注入；保存统一采用 `restart_required`。
6. **嵌入模型**：完成 `KnowledgeEmbeddingRegistry`、pending/active 和知识库 generation 重建；删除 `KnowledgeEmbeddingSettings` 的 `.env` 与明文 Key 路径。
7. **遗留迁移与 UI**：实现显式旧 `.env` 导入、设置页、脱敏迁移状态和冲突处理；更新发布说明。
8. **删除兼容层**：确认验收后删除 `.env.example` 产品模板、dotenv 正常启动读取、环境配置回退和过时测试夹具。

每一批结束前必须保持上一批可启动、数据可恢复；不得以“重新配置所有模型”或“删除旧数据目录”作为升级前提。

## 12. 验收标准

| 场景 | 必须证明的结果 |
| --- | --- |
| 正常 EXE 首次安装 | 用户运行安装程序、选择安装目录后即可使用；安装目录只含程序文件，用户数据根自动建立在固定 `%APPDATA%\\FleetOps\\fleetops-data` |
| 正常 EXE 覆盖升级 | 在同一 Windows 用户下先用旧 EXE 添加模型、Skill、Session、附件和知识库，再运行新 EXE 并选择同一安装目录；升级后无需重新配置，全部既有对象的稳定 ID、数量、内容 hash 和可用状态保持 |
| 安装器身份 | 两个版本使用同一 `appId`、NSIS 升级身份和稳定 `userData` 路径；改变产品显示名或构建目录不创建第二个数据根 |
| 卸载保护 | 正常升级或卸载不删除 `%APPDATA%\\FleetOps\\fleetops-data`；清理全部用户数据只能经过额外、默认未选中的确认操作 |
| 升级失败恢复 | 受控迁移失败后旧数据库仍可打开，升级前备份存在且可恢复；不会产生半迁移 Session、模型引用、Skill 元数据或知识库 generation |
| 旧版本防写入 | 已升级数据库被旧 EXE 打开时明确拒绝，不执行降级写入或覆盖新数据 |
| 标准 EXE 首启 | Gateway 数据写入 Electron `userData/fleetops-data`，安装目录不产生运行数据库或凭据 |
| 便携 EXE 首启 | 仅在显式 `--portable` 或标记文件存在时写入 EXE 同级 `fleetops-data`；不可写时失败且不静默回退 |
| 不含 `.env` 的启动 | WebUI、Console、Doctor、Preflight 与知识库可启动；无模型时只进入 `unconfigured`，不因缺少 dotenv 崩溃 |
| 旧 `.env` 导入 | 每类支持字段正确进入目标存储；模型 Key 只进 DPAPI；数据根相关字段被忽略并有安全摘要 |
| 导入重放与失败 | 同一 operation 幂等；损坏文件和冲突不改变已生效设置；终结记录不含原文、URL Secret 或 Key |
| 配置一致性 | Preflight 显示的根、工作区和限制与 Gateway 实际使用的同一快照完全一致 |
| 设置并发 | 两个页面提交旧 revision 时返回 `settings_conflict`，无静默覆盖 |
| 普通设置生效 | 保存后明确标记重启要求；重启前旧 Runtime 不半更新，重启后新快照完整生效 |
| 嵌入模型切换 | 聊天目录不显示 embedding；新模型先 pending；只有确认并成功重建后才切换 generation |
| Secret 审计 | SQLite、HTTP、WebSocket、Trace、Audit、诊断导出、失败消息和浏览器状态均无明文 Secret |
| 打包资源 | 改变当前工作目录后，EXE 仍能读取内置 Policy/Plugin/Agent 资源；数据路径不依赖仓库根 |

## 13. 明确禁止项

- 不创建一个包含模型连接、API Key 和普通设置的“统一 `config.json`”。
- 不把模型注册表从现有 SQLite 迁回 JSON/YAML，也不复制一份作为所谓备份真相源。
- 不把 `data_root`、凭据根或数据库路径存入位于 `data_root` 内的设置。
- 不在标准 EXE 中默认向安装目录写任何状态；不因便携目录不可写而偷偷改写用户目录。
- 不保留 `.env` 的启动回退、双写、自动扫描或发布时隐式导入。
- 不允许 Settings 修改 Tool Policy、拒绝规则、安全上限或发布资源路径。
- 不允许模块自行构造 `RuntimeSettings()`、`ContextSettings()`、`SearchSettings()` 等隐式设置对象。
- 不允许知识库继续直接读取 `FLEETOPS_KNOWLEDGE_EMBEDDING_*` 或保留 embedding API Key 的内存外持久化副本。

## 14. 完成定义

Phase 11.2 完成时，FleetOps 的正式产品配置由 `AppPaths`、SQLite 配置聚合、模型注册表和 DPAPI 凭据共同组成；每项配置均有明确所有者、落盘位置、迁移策略、生效语义和安全边界。用户可以在 Settings 中管理允许管理的配置，EXE 可以在标准与便携模式下可靠启动，而 `.env` 不再是安装、运行、密钥或模型配置的组成部分。
