# Phase 11.1：模型提供商管理与设置优化实施指南

- 状态：产品与架构决策已冻结，待按本文实施
- 日期：2026-08-27
- 上位阶段：Phase 11 - 模型提供商与产品设置优化
- 责任范围：对话模型、嵌入模型、模型提供商、密钥、运行时注册表、设置页和对话模型选择器
- 非目标：本批次不改变 Agent、Tool、Project、Session、权限和审计的既有治理语义

## 1. 结论

FleetOps 必须把模型配置从仅由 `.env` 和静态启动装配决定，升级为用户可在产品设置中安全管理的本地模型注册表。用户应能在同一个提供商下维护多个对话或嵌入模型，并在对话输入区按提供商分组选择可用对话模型。

本批次不把“添加模型”做成只改变浏览器列表的假功能。每个保存操作都必须形成以下闭环：

```text
设置页表单
  -> 服务端校验、revision/CAS 和密钥写入
  -> SQLite 模型注册表 + Windows 安全凭据存储
  -> 原子替换运行时模型目录
  -> Settings 与对话选择器收到同一份目录事实
  -> 新请求实际使用所选 provider / endpoint / request model id
```

现有 `.env` 仅是本次升级的一次性迁移输入，绝不是启动配置来源。升级程序读取其中已有的主模型、次模型和嵌入模型，将其构造成 SQLite 模型注册表和 DPAPI 凭据；成功后应用的每一次启动、模型 CRUD、测试、发现和运行时装配都只读取注册表与安全凭据，代码中不得保留 `.env` 回退或双写路径。产品发布和后续运行均不假定 `.env` 存在。

## 2. 已冻结的产品决策

| 决策 | 冻结结论 | 原因 |
| --- | --- | --- |
| 初始提供商 | 首次模型注册表包含 OpenAI、DeepSeek、BurnCloud 三张可编辑提供商卡片 | 给用户可理解的初始分类，同时不限制后续自定义供应商 |
| BurnCloud | 与 OpenAI、DeepSeek 完全同级的初始提供商显示名称；不预置 URL、模型 ID 或密钥 | 提供商名称不决定协议或端点，用户可改名或新建任意名称 |
| 自定义提供商 | 用户可添加、重命名、编辑、启用、停用和删除提供商 | 产品不得把供应商集合固定在代码枚举中 |
| 模型归属 | 一个提供商可拥有多个模型；模型分为 `chat` 和 `embedding` | 供应商连接与模型请求 ID 是不同层级，嵌入模型不应出现在聊天选择器 |
| 首版协议 | 首版直接支持任意 OpenAI-compatible 连接；原生 Anthropic、Gemini 等协议在拥有对应适配器后再开放 | FleetOps 当前只拥有 `openai_compatible` LLM adapter，不能以 UI 标签虚假承诺原生协议支持 |
| 模型身份 | `profile_id` 是稳定内部 ID；显示名称和 request model ID 可以编辑 | Session、Run、审计和历史记录不能依赖用户会改动的请求字符串 |
| 密钥 | API Key 仅写入 Windows 安全凭据存储；经本机 Origin 与短期 Bearer Token 双重认证的提供商设置 GET 可回显原文并绑定到编辑框，SQLite、事件、Audit、日志、Trace 和模型上下文仍不得包含原文 | 用户明确选择可查看、可直接编辑的本机管理体验；该例外不得扩展到其他接口或持久化层 |
| `.env` 生命周期 | 仅由一次性迁移器读取；迁移结果可独立启动和运行，后续代码不再解析 `.env` | 用户未来可移除该文件，系统不能再次依赖它 |
| 无模型状态 | 注册表为空、迁移失败或无可路由聊天模型时，产品进入 `unconfigured`；Settings 可用，创建/发送对话被服务端拒绝 | 新装与坏旧配置必须仍能让用户完成首次设置 |
| 运行时生效 | 保存后新 Session 和下一次可启动请求立即使用新目录；正在运行的请求保留已冻结快照 | 配置更新不能中断或重解释正在执行的 Run |
| 删除语义 | 删除已被历史 Session 使用的模型只撤销“可选性”，不破坏历史回放；运行中模型不可删除 | 保留可追溯性并防止运行时失联 |
| UI 视觉来源 | 所有视觉设计必须以 `D:\CodexWorkSpace\nanobot-main\webui` 冻结源码为唯一基线 | 禁止凭感觉另画卡片、颜色、字体、圆角、阴影、间距和动效 |

任何实现若需要改变上表，必须先更新本文并说明迁移、风险和验收影响，不能在代码中静默改变。

## 3. 参考实现与复用边界

### 3.1 FleetOps 中必须复用的现有能力

- `fleetops.config.llm.LLMProfile`：保留其浏览器安全的模型身份投影，但 `profile_id` 不再等同于 request model ID。
- `fleetops.bootstrap.runtime.build_llm_client` 与 `OpenAICompatibleAdapter`：复用现有客户端构造和能力表达，不重新实现 OpenAI-compatible 请求协议。
- `fleetops.webui` 的 token、local-origin、HTTP 错误和 WebSocket 事件模式：新增模型 API 必须遵循同一认证和响应风格。
- `webui/src/components/ui`、Settings 导航、Dialog、DropdownMenu、Button、Input、Tooltip、`provider-brand.ts` 与 `useLogoFallback`：只组合或扩展已有组件，不建立第二套前端 primitive。
- Windows DPAPI 凭据存储的底层实现：复用加密与本机文件保护能力，但不得把 API Key 伪装成 SSH 密码或私钥。

### 3.2 DeepSeek Harness：功能与状态管理参考

直接参考下列成熟实现的职责划分，不复制 Cordis runtime 本身：

- `packages/client/ui-settings-models/ModelsSection.tsx`：提供商行、状态、添加入口和编辑器展开状态；
- `ProviderEditor.tsx` 与 `CustomProviderCard.tsx`：提供商编辑、密钥写入与新增自定义提供商；
- `ModelListEditor.tsx`：模型行、能力折叠、端点发现、勾选导入、手工添加与删除；
- `store.ts`：配置、凭据状态和提供商目录合并为一份浏览器快照；
- `packages/client/ui-model-selection/directory.ts` 与 `ModelSelect.tsx`：同一个会话模型目录同时服务聊天选择器和命令入口，按提供商分组渲染。

必须直接继承下列成熟行为，并映射到 FleetOps 的 Python/Starlette 架构：

- `directory.ts` 的“一会话一份共享目录快照、两个入口共用 `select`、较晚请求覆盖较早响应、失败保留最近成功目录”；
- `store.ts` 的“目录/配置为主事实，凭据状态只是独立可失败的只读补充，凭据服务失败不能让整个 Settings 空白”；
- `ModelListEditor.tsx` 的“用未保存草稿 URL/Key 探测，发现结果必须由用户勾选后才入库，绝不自动覆盖手工能力字段”；
- `ProviderEditor.tsx` 的 revision 围栏与 write-only key 交互。其环境变量凭据实现不适用于 FleetOps，不能照搬其配置先写、凭据后写的顺序；FleetOps 必须按 5.4 的 DPAPI/SQLite 恢复事务执行。

DeepSeek Harness 也证明了“无可用模型”必须是一种显式的可渲染状态，而不是让前端根据空数组猜测。FleetOps 采用同样的 readiness 投影，但模型注册表和凭据的真相源改为本机 SQLite 与 DPAPI。

### 3.3 nanobot：唯一视觉与布局参考

Phase 11 的所有可见视觉必须直接查阅 `D:\CodexWorkSpace\nanobot-main\webui\src\components\settings\SettingsView.tsx` 后实现，尤其是其中的 Providers、模型配置、`ModelPresetPicker` 和 `ProviderModelPicker` 模式。必须继承其：

- Settings 内容宽度、分区节奏、列表密度、卡片边界和窄屏行为；
- `Button`、`Input`、`Dialog`、`DropdownMenu` 的既有 variant、字号、内边距、圆角、focus ring、hover 和 dark mode；
- 提供商图标/Logo 的加载与 fallback 行为；
- 模型下拉菜单的搜索、加载、空态、错误、选中勾选与手工输入模式；
- 12-13px 紧凑操作面、muted 背景、既有字体和颜色 token。

只允许在 nanobot 没有现成模式时，以其现有 primitive 做最小组合扩展。不得新增品牌色体系、渐变、hero、悬浮大卡片、另一套字体、任意圆角尺度或自绘 SVG 图标。图标优先使用现有 Lucide 图标。

实现开始时必须记录 nanobot 的 commit/hash、所参考的文件、导入/改写方式和截图对比，写入 `webui/nanobot-phase11-ui-manifest.json`。该 manifest 的格式沿用 Phase 10 manifest，不另造记录格式。

## 4. 数据模型、存储与密钥

### 4.1 持久化位置

模型提供商和模型表属于 FleetOps 本机应用状态，作为现有 `fleetops-data/sessions.sqlite3` 的新迁移表保存，不创建可编辑的 `config/model-providers.yaml`、`.env` 副本或浏览器 localStorage 真相源。

建议的最小表：

| 表 | 关键字段 | 不可存储内容 |
| --- | --- | --- |
| `model_providers` | `provider_id`、`display_name`、`protocol`、规范化 `base_url`、`credential_ref`、`credential_version`、`auth_mode`、`status`、`origin`、`revision` | API Key、Authorization header、任何明文 secret |
| `model_profiles` | `profile_id`、`provider_id`、`kind`、`display_name`、`request_model_id`、能力参数、`enabled`、`is_default`、`status`、`revision` | API Key |
| `model_config_state` | 单行 `state`、全局默认 chat/active embedding/pending embedding `profile_id`、目录 revision、错误安全摘要 | `.env` 内容、API Key |
| `model_config_operations` | `operation_id`、幂等请求摘要、阶段、旧/新凭据引用、恢复结果、完成时间 | API Key、请求正文原文 |
| `model_config_migrations` | 迁移版本、源摘要、完成时间、结果、失败原因 | `.env` 原文、API Key、URL 查询中的 secret |
| `run_model_snapshots` | `run_id`、`profile_id`、provider/profile revision、显示名、request model ID、协议、端点安全摘要、能力快照 | API Key、完整 Authorization header |

`provider_id` 和 `profile_id` 一经创建不可复用。提供商显示名、URL、模型显示名和 request model ID 都是可编辑字段。一个 provider 的“默认模型”只在其 `chat` 子模型中有效；全局默认聊天模型由一个 `profile_id` 指向。

删除一律先转为 `archived` tombstone，不级联删除 Session、Run、快照或 DPAPI 记录。已归档对象不可再被选择或编辑，ID 永不复用；只有未来独立的维护功能在确认没有历史/运行时引用后才可物理清理。`auth_mode` 取 `api_key` 或 `none`，后者仅用于用户明确声明的本地/无认证 OpenAI-compatible 服务，不能因为 Key 输入为空而隐式降级。

### 4.2 密钥边界

新增 `ModelSecretStore` 或等价的专用端口，用 Windows DPAPI 保存、读取、覆盖和删除 API Key。它复用现有 `WindowsSecureCredentialStore` 的版本化、临时文件与原子替换能力，但 API 语义必须是 API Key，不能扩展 SSH `CredentialKind` 后混用调用方。每次覆盖 Key 都生成新的、不可变的 credential ref，而不是覆盖同一 ref；SQLite 必须同时保存 ref 与 version。

浏览器合同的普通接口只允许返回：`configured`、`readable`、`writable`、`source`（例如 `managed` 或 `legacy_env`）和最后一次测试的安全摘要。唯一例外是经本机 Origin 与短期 Bearer Token 双重认证的 `GET /api/model-providers`：它可返回 `api_key` 供提供商编辑框直接显示。保存时仅在内容变化后轮换凭据；不可读凭据必须要求重新输入，不得把“存在引用”误判为“可用”。前端不得把 Key 写入 LocalStorage、URL、日志、分析事件或错误消息。

对已有 provider 中 DPAPI 引用因旧登录上下文不可读、且稳定 Provider ID 或规范化 Base URL 能与原 `.env` 唯一匹配的历史记录，允许一次性、带终结迁移记录的修复迁移从对应字段重建凭据。它只处理已有对象，不创建新的配置源，不输出 Key；迁移完成或失败后均不得重复执行。

模型注册表变更必须同步更新运行时 Redactor 的敏感值集合，保证动态新增的 Key 同样不会出现在错误、Trace、Audit、Artifact 或 Tool 输出中。`SecretRedactor` 改为 copy-on-write 的 secret snapshot：先构造完整的新 Registry/Redactor snapshot，再以一次引用替换发布；正在运行的 Run 持有的旧 snapshot 所需 Key 在 Run 完成前仍保留在 Redactor 覆盖集合中。

### 4.3 Git 与本地文件保护

现有 `.gitignore` 已忽略整个 `/fleetops-data/`，因此新的 SQLite 表、迁移日志和 DPAPI 凭据都必须落在该根目录下，天然不会进入 Git。`.env` 及 `.env.*` 也已忽略，只有 `.env.example` 可以跟踪。

实现不得为调试、导出、测试夹具或迁移备份生成以下可提交文件：

- 明文模型提供商 JSON/YAML；
- 含 Key 的 CSV、截图、日志、pytest fixture、Playwright trace 或 HTML；
- 仓库根目录或 `config/` 下的模型注册表副本；
- API Key 出现在 URL query、错误消息、审计 detail 或浏览器状态。

需要导出诊断时只能导出脱敏 DTO，且文件写入 `/fleetops-data/diagnostics/`。实现时应在 `.gitignore` 的 `/fleetops-data/` 注释中明确 Phase 11 模型注册表、迁移日志和凭据也由该规则覆盖，而不是添加重复的子路径规则。

## 5. 一次性 `.env` 迁移与无模型启动

### 5.1 唯一读取时机

仅在本次升级的 `ModelConfigurationBootstrap` 内读取一次 `.env`，且只在 `model_config_migrations` 没有任何终结记录、注册表尚未建立时执行。无论成功或失败，都写入不可含 secret 的终结迁移记录；失败后不得在下一次启动时自动重读 `.env`，用户在 Settings 手工修复或添加连接。迁移器读取：

1. `FLEETOPS_LLM_*` 主对话模型；
2. `FLEETOPS_SECONDARY_LLM_*`；若不存在则读取兼容的 `FLEETOPS_EVAL_SECONDARY_LLM_*`；
3. `FLEETOPS_KNOWLEDGE_EMBEDDING_*` 嵌入模型。

迁移器是升级代码，不是 `LLMSettings` 的启动后备。迁移成功后删除 `BaseSettings(env_file=...)`、`load_webui_llm_profiles()` 的生产装配职责，以及任何“注册表失败则从环境构造客户端”的分支。普通启动顺序固定为：打开 SQLite -> 应用模型表迁移 -> 读取注册表/DPAPI -> 构造模型目录 -> 启动 WebUI；不读取 `.env`。

主/次项导入为 `chat` 模型，知识嵌入项导入为 `embedding` 模型。每个成功导入项保留 `origin=imported_env`，在设置页显示一次性“从环境导入”信息，但用户可立即重命名、编辑或归档。迁移完成的验收前提是将 `.env` 暂时移走后，应用仍能完整启动、列出导入模型并完成真实请求；运行包和后续环境不再包含该文件。

### 5.2 提供商归类

OpenAI、DeepSeek、BurnCloud 只是首次创建的三张提供商卡片的默认显示名称，与后续用户创建的 KIMI、Claude、abc 或任意名称完全同级；名称不推导协议、URL、认证方式或模型能力，也不参与路由。

导入不根据模型名称或 Base URL 猜测品牌。归类顺序固定为：

1. 旧配置显式 provider 名称为 `openai`、`deepseek` 或 `burncloud` 时，导入对应的初始卡片；
2. 旧配置有其他非空 provider 名称时，以该名称创建一个可编辑的已导入提供商卡片；
3. 旧配置仅表达通用协议 `openai_compatible` 时，创建“已导入 OpenAI Compatible”卡片；用户可将其显示名称改为 BurnCloud、KIMI、Claude、abc 或任意名称；
4. 两个导入项只有在协议、规范化 Base URL、认证模式和安全凭据指纹相同的情况下才落到同一连接卡片的多个模型；不相同则创建独立连接卡片。

没有对应模型时 OpenAI、DeepSeek、BurnCloud 显示“未配置”，而不是虚构连接成功或预置 API Key。用户可编辑任何已有卡片的显示名称、连接信息和模型，也可随时新增同级提供商；稳定 `provider_id` 仅为内部引用，不展示为品牌规则。

### 5.3 无模型状态与首次配置

`ModelConfigurationBootstrap` 总是先建立三张初始提供商卡片和 `model_config_state`，因此即使 `.env` 不存在、已损坏或迁移失败，WebUI 也能打开 Settings。状态只可为：

| 状态 | 可用行为 | 禁止行为 |
| --- | --- | --- |
| `migrating` | 显示安全进度/失败摘要、等待或重试迁移 | 创建 Session、发送 Run、把部分导入项作为可用模型 |
| `unconfigured` | 设置提供商、测试连接、发现/添加模型 | 创建 Session、发送 Run、选择空模型 |
| `ready` | 全部正常模型与对话功能 | 无 |
| `error` | Settings、修复或重试失败项、查看脱敏摘要 | 使用失败/未验证配置启动 Run |

对应 DeepSeek Harness `onboardingReadiness` 的成熟模式，前端只消费服务端 `model_configuration_state` 和共享目录，而不从“模型数组是否为空”推断可用性。FleetOps 的 Agent 入口在 `unconfigured`/`error` 由 registry 统一返回 `model_configuration_required`，使现有页面可以加载但服务端仍是最终防线；首个已启用且可路由的聊天模型发布后才转为 `ready`。

### 5.4 DPAPI/SQLite 恢复事务

DeepSeek Harness 的 write-only credential/revision 交互直接复用，但其环境变量存储顺序不能解决 FleetOps 的两个本机存储一致性问题。FleetOps 对新增、编辑、Key 轮换、导入和归档统一执行以下可恢复事务：

```text
生成 operation_id 并记录 pending 操作
  -> 将新 Key 写入新的不可变 DPAPI ref（或验证 auth_mode=none）
  -> 在内存构造候选 provider/profile/registry/redactor snapshot
  -> SQLite CAS 事务写入候选配置、credential ref+version、目录 revision 与完成回执
  -> 原子发布 RegistrySnapshot + RedactorSnapshot
  -> 广播目录 revision
  -> 在没有运行中 snapshot 引用旧 ref 后，异步清理旧 ref
```

任何请求重试必须携带或由服务端生成并返回 `operation_id`；同一个 ID 返回第一次的结果，不得创建第二个 provider 或第二把 Key。DPAPI 写入失败不写配置；内存预构造失败清理新 ref 并不改变目录；SQLite 提交后进程崩溃时，下次启动根据 `model_config_operations` 重建并发布已提交目录，或将失败对象标为 `error`，不回退到 `.env`。必须覆盖 DPAPI 失败、SQLite 失败、预构造失败、发布前崩溃、Key 轮换和归档后的恢复测试。

## 6. 服务端与运行时设计

### 6.1 模型注册表服务

新增 `ModelConfigurationService`，负责 provider/model CRUD、一次性导入、归并、端点测试、模型发现、密钥写入、revision/CAS、operation id 和目录事件。HTTP 层不得直接读写 SQLite 或 DPAPI。DTO 必须显式覆盖现有 `LLMSettings` 已支持的字段：协议、Base URL、超时、tool calling、structured output、上下文窗口、最大输出、附件/输入模态、MIME 类型和附件传输；首版不开放自定义 headers、URL query secret、provider-native auth 或未实现的原生协议。

所有输入在服务端校验：稳定 ID 使用受限字符且唯一、显示名/request ID 非空、同 provider 内 request ID 不重复、Base URL 规范化且不得含 user-info/query/fragment、能力数值有上下界、一个全局默认 chat/embedding 最多一个且只能指向启用对象。`api_key` 仅在 create/patch/test/discover body 中作为 write-only 字段出现，GET 和事件仅返回 `configured/writable/source`。

建议的浏览器安全 API：

| 方法 | 用途 |
| --- | --- |
| `GET /api/model-providers` | 返回 provider、其子模型、密钥状态、revision 和安全测试摘要 |
| `POST /api/model-providers` | 新建提供商；Key 仅随本次请求 write-only 传入 |
| `PATCH /api/model-providers/{provider_id}` | 编辑提供商非敏感字段或覆盖 Key，带 revision |
| `DELETE /api/model-providers/{provider_id}` | 有确认语义地停用/删除提供商 |
| `POST /api/model-providers/{provider_id}/test` | 验证当前草稿或已存连接，不回传 Key |
| `POST /api/model-providers/{provider_id}/discover-models` | 查询 OpenAI-compatible `/models`，返回候选而不自动保存 |
| `POST/PATCH/DELETE /api/model-profiles...` | 管理提供商下的模型 |
| `GET /api/model-directory` | 返回按 provider 分组的、仅可选择的 `chat` 模型 |
| `GET /api/model-configuration-state` | 返回 `migrating/unconfigured/ready/error`、目录 revision 和安全摘要 |

所有写接口必须接受 `expected_revision` 与 `operation_id`。冲突时返回可识别的 `settings_conflict`，前端保留草稿并要求用户刷新/重试；禁止最后写入者静默覆盖。参考 DeepSeek Harness `store.ts`，页面加载时并行获取目录和设置快照，凭据状态失败只降级状态点，不清空已成功加载的提供商行。

`test` 与 `discover-models` 仅为本地已认证用户的显式操作，采用专用的受限 OpenAI-compatible 探测客户端，不复用通用 Web 抓取器：仅 `http`/`https`，拒绝 user-info/query/fragment 和重定向，Key 只发送给首次规范化后的同一 origin，固定短连接/读取超时和响应体上限，且只能访问 `/models` 或已定义的最小测试请求。`localhost`、`127.0.0.0/8`、`::1` 是显式允许的本机部署目标，按 nanobot `isLoopbackHost` 的成熟规则规范化；其他私网目标不做“自动发现”，是否允许由本机产品网络策略显式决定。发现结果只在内存返回，必须经用户勾选/确认后保存，直接继承 DeepSeek Harness `ModelListEditor` 的行为。

### 6.2 原子运行时目录

当前运行时在 Gateway 启动时构造静态 `dict[model_id, LLMClient]`，这不足以支持产品设置。改造后由 `ModelRuntimeRegistry` 维护一个不可变的目录快照，字典 key 固定为稳定 `profile_id`，而 `OpenAICompatibleAdapter` 继续使用 profile 内可编辑的 `request_model_id` 发起请求：

```text
ModelConfigurationService 的恢复事务已提交
  -> 从安全存储构造候选 LLMClient
  -> 构造完整的 RegistrySnapshot + RedactorSnapshot
  -> 原子 swap
  -> 发布带 directory_revision 的 model-directory-updated 事件
```

新 Session 创建、会话模型切换和下一次 Run 组装读取最新目录。Run 启动时冻结 `profile_id`、provider/profile revision、显示名、request model ID、协议、端点安全摘要和 capabilities 到 `run_model_snapshots`；已开始的 Run 持有旧 snapshot 直到结束。禁用或归档模型后，新的选择、创建和 Run 均拒绝它，但历史 Session/Run 只渲染冻结快照，绝不通过当前 provider 名称重新解释历史。

`RunSpec.model_id` 在本批次后承载稳定 `profile_id`，审计/展示额外记录 provider 名称和 request model ID。不得再把用户可编辑的 request model ID 当作 Session 外键。SQLite 迁移新增 `model_profile_id`/`run_model_snapshots`，将已知旧 `model_id` 关联到本次导入的稳定 profile；无法唯一关联的旧 Session 标记为 `legacy_unavailable`、只读显示原字符串，不得静默路由到新模型。现有静态 model-id 校验、Session 创建、切换、Run 组装和历史 DTO 必须一起改造，不能只改表字段。

聊天默认值的状态机也由 registry 单点处理：没有可路由 chat profile 时无默认值；归档/停用当前默认值必须在同一 CAS 操作中选择另一个已验证 profile 或把状态转为 `unconfigured`；会话引用被停用/归档 profile 时保留历史但拒绝下一次 Run，并要求用户在可切换状态选择新模型。后台 Memory 等当前在启动时持有 LLM 的消费者必须明确绑定一个 registry profile（初始为导入的主模型，之后由全局默认 chat profile 管理），不可继续持有已失效的启动 client。

### 6.3 目录投影、刷新与事件

参考 DeepSeek Harness `ModelDirectory`，FleetOps 为每个 Session 保持一份共享的浏览器目录 snapshot，输入区、快捷选择入口和会话详情均只调用同一个 `load/select` 控制器。选择接口由服务端按最新 RegistrySnapshot 校验，目录分组只是推荐展示而非安全白名单；失败保留上一份成功目录和当前选择，较晚请求不得被较早响应覆盖。

现有 `SessionEventHub` 只有按 Session 的事件队列，不能假装承担全局配置刷新。因此新增同一认证 WebSocket 中的 `model-directory` 主题，事件只包含 `directory_revision` 和变更类型，不含 Key、URL 完整敏感部分或 DTO。保存成功的 HTTP 响应返回新的目录快照并立即更新当前浏览器；其他已打开页面收到更高 revision 后拉取 `GET /api/model-directory`，断线重连、选择器首次打开和 revision 跳跃也强制重新拉取。这是事件驱动收敛，不使用定时轮询或整页重载。

### 6.4 嵌入模型与知识库

嵌入模型使用相同 provider/secret，但模型类型与聊天模型隔离：

- 对话选择器只消费 `kind=chat` 且启用、路由可用的模型；
- Settings 中嵌入模型带有 `Embedding` 标识；首版只有一个全局 active embedding profile。编辑或选择新的 embedding profile 先写为 `pending_embedding_profile_id`，不立即替换知识库正在使用的 client；
- 变更嵌入模型、Base URL 或向量维度后，所有使用旧 profile 的项目都标为“需要重建”，不能静默混用旧向量；新文档继续使用当前 active profile，直到用户确认切换；
- 用户确认“重建全部知识库”后，`KnowledgeEmbeddingRegistry` 从 `ModelRuntimeRegistry` 固定候选 embedding snapshot，按现有 `LlamaIndexSemanticIndex` 的 project generation 模式构建；每个项目在新 generation 成功后才切换，旧 generation 始终可检索或退化为关键词检索；
- 全部项目完成后才将 pending profile 提升为 global active profile；失败项目保留旧 generation 与可重试状态；
- 现有 `LlamaIndexSemanticIndex` 固定 1536 维的限制必须先参数化为 profile capability，`KnowledgePluginModule.initialize()` 当前的自动 profile rebuild 必须移除，改为只恢复已确认的重建任务。

## 7. 页面与交互

### 7.1 Settings > Models

页面保持 nanobot 的 Settings 内容宽度和列表布局。页面顶部为“模型与提供商”标题与一个“添加提供商”操作；不做营销式 hero 或独立仪表盘。

`unconfigured`/`error` 时仍显示这张 Settings 页面和三张初始卡片，标题下只显示 nanobot 既有的紧凑状态提示及可执行的“添加提供商”入口；不新增引导页或装饰性大卡片。聊天编辑器显示不可发送状态，点击后导航/聚焦此 Settings 分区，但服务端仍以 `model_configuration_required` 拒绝绕过 UI 的请求。

每个提供商占一个 settings 行/展开编辑区，收起态显示：Logo fallback、显示名、协议/端点摘要、模型数量、密钥状态点、可用状态，以及编辑和删除图标按钮。展开态使用 nanobot 既有的紧凑表单节奏：

- 基础信息：显示名称、稳定 provider ID（创建后锁定）、协议、Base URL、认证模式、API Key、超时；
- 连接操作：测试连接、获取可用模型；发现结果在选择对话框中勾选后才写入；
- 子模型列表：模型显示名称、request model ID、类型、启用开关；每行用图标展开能力字段或删除；
- 高级模型字段：上下文窗口、最大输出、tool calling、结构化输出、文本/图片/PDF/音频输入能力；
- 默认聊天/嵌入模型、停用和归档等高级或危险操作必须在二次确认 Dialog 中完成，删除按钮使用现有 destructive variant。

添加提供商不是空白大页面，而是一个 nanobot 风格的 Dialog/Sheet 卡片。创建条件是显示名称、唯一 provider ID、协议、Base URL，以及至少一个模型或可稍后添加模型的明确状态；任何校验失败均在字段旁展示。所有未配置提供商卡片的 URL 和模型 ID 都由用户填写或通过端点发现得到。`api_key` 认证必须写入 Key 或显示现有已配置状态；`none` 认证必须由用户显式选择，避免空输入被误判为本机服务。

### 7.2 对话模型选择器

聊天输入区继续使用现有模型徽标位置和 nanobot 的 `DropdownMenu` 视觉。展开后的菜单结构固定为：

```text
搜索模型
OpenAI
  GPT-5.2              当前
  GPT-4o mini
DeepSeek
  DeepSeek V4 Pro
BurnCloud
  <已配置模型>
自定义提供商
  <各自已启用模型>
```

供应商标题不是可选模型；模型行显示 Logo、显示名称、必要时显示 request model ID/上下文摘要，以及选中勾选。无可用模型的 provider 不进入聊天菜单，但在 Settings 保留其未配置或错误状态。选择被拒绝、目录加载失败或连接更新时使用 nanobot 既有的轻量错误/重试模式，不中断编辑器输入；目录请求失败仍显示上一份成功目录，不用空列表覆盖当前选择。

“当前会话运行中、等待交互或历史只读时不能切换模型”的 FleetOps 既有约束保留。设置页保存成功后按 6.3 的 revision 事件或统一目录刷新使设置页与选择器收敛，不能靠定时轮询或页面重载。

## 8. 实施顺序

1. 冻结本文、数据库迁移、浏览器 DTO、状态机、operation id、secret 边界与 nanobot Phase 11 UI manifest；
2. 实现一次性 `.env` 迁移器、三张初始卡片、`model_config_state` 与移除所有生产 `.env` 装配路径；以“移走 `.env` 后仍可启动”验证；
3. 实现 `ModelSecretStore`、模型表、DPAPI/SQLite 恢复事务、归档 tombstone、旧 Session/Run 关联迁移与脱敏/崩溃测试；
4. 实现 `ModelConfigurationService`、CRUD/Test/Discover/Merge API、revision/CAS 与 operation id；
5. 用 `ModelRuntimeRegistry` 取代静态多客户端字典，实现 Run snapshot、默认状态机和动态 Redactor；
6. 实现全局目录 revision 事件、每会话共享目录控制器与按提供商分组的聊天选择器；
7. 实现 Settings 提供商页，视觉逐项复用 nanobot；
8. 接入嵌入模型 pending/active 状态、维度能力与用户确认的知识库 generation 重建；
9. 完成浏览器、Electron、真实 OpenAI-compatible fixture 的端到端验收及截图回归。

严禁先做 UI 假数据、后补运行时。每一批先完成后端合同和测试，再将该合同接到可见页面。

## 9. 验收标准

| 场景 | 必须证明的结果 |
| --- | --- |
| 首次升级 | `.env` 主/次/嵌入模型被准确导入；OpenAI、DeepSeek、BurnCloud 初始卡片存在；迁移后移走 `.env` 仍可启动、列出模型和发送真实请求 |
| 首次无配置 | `.env` 缺失/无效时 Settings 仍可打开；创建或发送请求被服务端以 `model_configuration_required` 拒绝；保存首个有效 chat 模型后无需重启进入 `ready` |
| 添加提供商 | 用户可输入 URL/Key，测试连接，发现并选择模型，保存后出现在对应分类 |
| 提供商与模型编辑 | 改名、URL、能力、显示名和 request model ID 生效；稳定 ID、历史 Session 和运行中 Run 不被破坏；保存/重试不重复创建 provider 或 DPAPI 凭据 |
| 密钥 | Key 仅在已认证的本机提供商设置 GET/编辑框中回显；WebSocket、日志、SQLite、持久化前端状态、Trace、Audit 和模型上下文不回显；覆盖、轮换、归档和崩溃恢复不产生孤立或错误引用的凭据 |
| Git 保护 | 新注册表、迁移记录、DPAPI ciphertext 与诊断均在 `/fleetops-data/`；`git status --ignored` 可验证它们被忽略 |
| 对话选择 | 模型菜单按 provider 分组；选中模型的真实请求命中对应 Base URL 和 request model ID；Settings 与打开的选择器通过目录 revision 收敛，失败保留最后成功目录 |
| 历史迁移 | 旧 Session/Run 迁移到稳定 profile 或标为只读 `legacy_unavailable`；历史展示使用 Run snapshot，不随当前改名/改 request ID 改写 |
| 删除与停用 | 运行中模型拒绝归档；停用/归档后不再可选；历史对话仍显示冻结快照；默认模型同步替换或回到 `unconfigured` |
| 并发 | 两个设置页同时编辑时旧 revision 被拒绝，草稿不会被静默覆盖 |
| 嵌入模型 | 聊天菜单不显示 embedding；更换 embedding 配置后知识库明确进入待重建状态；只有用户确认后才按项目 generation 重建并切换，旧向量不与新配置混用 |
| 探测安全 | 发现/测试拒绝含凭据 URL、重定向和非 HTTP(S) 端点；临时 Key 只发往规范化后的同一 origin；结果需用户勾选才入库 |
| 视觉 | desktop/mobile、light/dark、Settings/Dropdown/Dialog 各有 Playwright 截图；每项差异可追溯到 nanobot source/hash 或 manifest 中的最小适配说明 |

## 10. 明确禁止项

- 不把 API Key 写入 `.env`、YAML、SQLite、浏览器状态、测试快照或审计；
- 不在迁移完成后读取 `.env`、保留环境回退、双写 `.env` 或要求发布环境存在 `.env`；
- 不把新增模型仅保存在 React state、localStorage 或静态前端数组；
- 不从模型名称猜测供应商；
- 不把嵌入模型混入聊天模型选择器；
- 不以 provider 显示名或 request model ID 作为稳定数据库主键；
- 不因为保存新配置而中止正在运行的 Session；
- 不物理级联删除被 Session、Run 或 snapshot 引用的 provider/profile；
- 不把通用 Web 抓取器用于携带 API Key 的端点测试或模型发现；
- 不另建第二套 Settings 视觉、设计 token 或图标系统；
- 不绕过 FleetOps 既有 HTTP auth、local-origin、revision、日志脱敏和测试基线；
- 不直接复制 DeepSeek Harness 的 Cordis 运行时代码，必须将其成熟职责映射到 FleetOps 的 Python/Starlette + React 架构。
