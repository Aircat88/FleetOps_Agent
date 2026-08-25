# Phase 9.1：可插拔记忆与 RAG 三阶段开发指南

- 状态：Phase 9.1B 已审批闭环
- 文档日期：2026-08-25
- FleetOps 基线：当前工作区源码与 Phase 8.3 完成状态
- DeepSeek Harness 参考：`D:\CodexWorkSpace\deepseek-harness-master`，版本 `0.1.1-rc.2`

## 总体目标

FleetOps 采用“项目实例 + 通用 Agent 基座 + 可插拔能力模块”的产品架构。项目实例是会话、项目级 Skill、记忆和知识的逻辑隔离边界；记忆与 RAG 分别作为独立能力接入，Agent 只消费当前 Run 已装配的 Tool，不感知能力内部的数据模型、存储、索引或检索技术。

先完成项目实例基线，再按三个阶段推进：

| 阶段 | 交付物 | 完成标志 |
|---|---|---|
| P | 项目实例基线 | 每个用户创建的项目都有独立 `project_id`；同路径项目的会话、Skill 与插件数据逻辑隔离 |
| A | 最小可插拔能力框架 | 一个仓库内受信模块可以独立装配 Service、Tool、生命周期和版本快照 |
| B | 记忆模块（已审批闭环） | 记忆可独立安装、查询、生成候选并由用户确认，Agent 主循环保持通用 |
| C | RAG 模块 | 知识可独立导入、检索和引用，检索后端可以替换，Agent 主循环保持通用 |

三个阶段遵守同一条依赖方向：

```text
Agent Loop
    |
    v
ToolRegistry / ToolRuntime
    |
    v
Plugin Tool Consumer
    |
    v
Stable Service Port
    |
    v
Provider / Repository / Index
```

Tool 是模型入口，Service Port 是稳定边界，Provider 是可替换实现。能力模块负责把三者装配在一起，并由 FleetOps 应用统一管理生命周期。

## P. 项目实例基线（A 阶段前置改造）

### P.1 产品与架构约束

1. **项目是用户创建的逻辑工作单元。** 用户选择目录并创建项目时，系统生成新的不可变 `project_id`；名称默认来自目录名但不要求唯一，同一目录可以创建任意多个项目。
2. **目录不是项目身份。** `workspace_root` 是项目选择的物理执行目录，只用于文件读写边界、工作目录和并发冲突判断；相同路径的项目共享真实文件状态，但不共享项目元数据、会话、项目级 Skill、记忆或知识。
3. **Session 永远归属一个项目。** 新 Session 必须指定 `project_id`；项目归属不可变，切换目录或逻辑工作单元必须创建或选择另一个项目，不能再修改既有 Session 的 `workspace_root`。
4. **项目级设置只能收紧，不能扩大产品权限。** 项目可以独立选择 Skill、默认运行模式和已启用插件拥有的项目数据；项目不能启停插件、改变 Tool schema 或放行被应用级 Policy、认证、审批和工具治理拒绝的操作。
5. **数据访问使用可信项目上下文。** Host 从已认证 actor、所属 Session 和 ProjectRecord 构造不可变 `ProjectAccessContext`；其中包含 `actor_id`、`project_id`、`session_id`、`environment_id`、`workspace_root` 和 `scope_revision`。插件和 Service 不从模型参数、路径字符串或进程全局状态推断项目归属。
6. **数据边界按资源语义执行。** 项目级 Skill、知识和项目记忆以 `project_id` 隔离；仅明确标注为 actor 私有的记忆可以跨同一 actor 的项目读取。环境仅约束依赖环境事实的资源，不使同一项目的文档或项目记忆被无意分裂。
7. **项目隔离不是文件系统隔离。** 两个项目引用同一 `workspace_root` 时，写 Tool 仍可能修改同一文件；产品必须在界面中标明共享目录，真正隔离修改使用不同目录、Git worktree 或副本。
8. **名称可变，身份不可变。** `display_name` 是可重命名的显示字段；所有 API、UI key、Skill 启用、会话归属、审计和数据查询使用 `project_id`。名称和目录均不参与身份比较。
9. **项目先归档，后删除。** P 阶段仅提供归档项目；归档项目可查看历史、Skill 配置和后续插件数据，但拒绝新建 Session 与从已有 Session 发起新 Run，恢复为 active 后才允许继续执行。归档不删除物理目录。永久删除、插件数据清理与保留期在具备统一数据保留策略后再单独交付。
10. **Skill 使用显式项目覆盖。** 项目 Skill 设置为 `inherit`、`enabled` 或 `disabled`：项目设置存在时覆盖 global 设置，`inherit` 时回退 global，global 不存在时默认 disabled。新项目初始为 `inherit`；UI 必须展示继承状态，不能把“未设置”误写为关闭。

### P.2 编码实施要求

新增 `ProjectRecord` 与项目服务：

```text
fleetops/
  domain/project.py
  application/ports/project.py        # ProjectRecord、ProjectAccessContext、ProjectStore
  application/services/project_service.py
```

`ProjectRecord` 至少保存 `project_id`、`actor_id`、`display_name`、`workspace_root`、`status(active|archived)`、`revision`、`created_at` 和 `updated_at`。`project_id` 由服务端生成并全局唯一；`display_name` 和 `workspace_root` 均不构成唯一键。创建时规范化并验证绝对目录；项目存续期间 `workspace_root` 不可变。

修改 [`fleetops/agents/fleetops/session_store.py`](../../../fleetops/agents/fleetops/session_store.py) 与 [`fleetops/infrastructure/session/sqlite.py`](../../../fleetops/infrastructure/session/sqlite.py)：

- 增加 `projects` 表，`sessions.project_id` 外键指向项目；Session 中保留 `workspace_root` 作为创建时的不可变执行快照，并要求其与所属 ProjectRecord 一致；
- 将每个已有 Session 迁移为同 actor、同目录的独立 legacy Project，避免旧会话因路径相同而被意外合并；
- 将已有 workspace-scoped Skill 启用记录复制到所有匹配的 legacy Project；新创建项目不继承路径 scoped 记录；全局 Skill 保持全局；
- `skill_enablements` 与 Run skill snapshot 增加 `project` scope，以 `project_id` 作为唯一 scope key；项目 scope 保存 `inherit|enabled|disabled`，按“项目覆盖、否则 global、否则 disabled”解析；移除新代码对路径 scoped Skill 的有效查询；
- 删除 `set_workspace()` 的产品入口和 WebSocket 消息；新建或选择 Project 后再创建 Session，历史 Session 的执行目录保持可回放。

修改 [`fleetops/agents/fleetops/persistent_session_service.py`](../../../fleetops/agents/fleetops/persistent_session_service.py)、[`fleetops/agent_runtime/run_context.py`](../../../fleetops/agent_runtime/run_context.py)、[`fleetops/tools/core/types.py`](../../../fleetops/tools/core/types.py) 与 [`fleetops/tools/core/runtime.py`](../../../fleetops/tools/core/runtime.py)：

- `create_project()`、`list_projects()`、`create_session(project_id=...)` 成为唯一项目与会话入口；创建 Session 前验证 actor 是 Project owner；
- `RunContext` 与 `ToolExecutionContext` 传递同一份完整 `ProjectAccessContext`；`RunSpec` 和 Run snapshot 只记录不可变 `project_snapshot(project_id, workspace_root, project_revision)`；Tool 只能读取 Host 构造的 context，不能接受模型提供的 actor、project、session、environment 或 workspace 参数；
- 文件 Tool 继续使用 `workspace_root` 作物理路径校验和写入协调键；项目级 Service 使用 `project_id` 作数据查询与持久化边界。

修改 [`fleetops/application/services/skill_service.py`](../../../fleetops/application/services/skill_service.py)、[`fleetops/webui/http_routes.py`](../../../fleetops/webui/http_routes.py) 和 [`webui/src/FleetOpsApp.tsx`](../../../webui/src/FleetOpsApp.tsx)：

- Skill 查询、启停和 Run snapshot 使用 `project_id`，不再以路径判断项目级有效 Skill；
- Gateway 只返回认证 actor 的 ProjectRecord，并提供 `GET /api/projects`、`POST /api/projects`、`PATCH /api/projects/{project_id}` 与 `POST /api/projects/{project_id}/sessions`；重命名、归档和恢复使用 `expected_revision` 进行并发控制；归档项目的 Session history 只读，Gateway 拒绝其新 Run 请求；
- Skill 启用 API 接收 `project_overrides[{project_id, state, revision}]`，其中 state 为 `inherit|enabled|disabled`，不再接收 `workspace_roots`；项目列表直接来自 Project API，不能从已有 Session 推导，因此没有 Session 的项目也可管理 Skill；
- WebUI 先创建或选择 Project，再创建会话；项目列表、侧栏分组、折叠状态、Skill 开关、运行快照与 React key 均使用 `project_id`，允许相同名称与路径；
- 统一项目条目为“`display_name` + 浅灰小字号短 `project_id` + 次行短目录”。短 ID 仅用于识别；悬停或键盘 focus 的详情卡显示完整 ID、完整目录、创建与最近活动时间，并提供复制 ID、复制目录操作；
- 侧栏项目标题保留展开/折叠职责；`···` 菜单提供重命名、项目详情、复制 ID、复制目录和“在此项目中新建会话”。移动端在同一菜单提供全部详情，不依赖 hover；
- 新建会话的项目选择器展示名称、短 ID 和目录；“选择目录并新建项目”是独立动作。目录已被其他项目引用时显示数量并要求确认，但绝不自动合并或复用；
- 共享目录提示出现在项目选择器、项目详情与写操作审计中；Session 搜索结果、审批记录以及后续 Memory/RAG 管理页沿用同一项目身份呈现；
- 原路径型 `project_name_overrides` 迁移为对应 legacy Project 的 `display_name`；路径型折叠状态不迁移，所有项目默认展开。

P 阶段完成必须同时满足：

1. 同一 actor 可创建两个同名、同路径的项目，两个项目有不同 `project_id`，Session 列表互不混入；
2. 在一个项目启停 Skill 不改变另一个同路径项目的有效 Skill 和 Run snapshot；
3. 项目级 Service 测试夹具只能读取本 `project_id` 数据；猜测其他项目 ID 不泄漏其存在；
4. 同路径项目的文件操作仍指向同一物理目录，界面和审计明确记录项目 ID 与目录；
5. 现有 Session、Skill 和历史 Run 在迁移后可读取、可回放且不获得额外权限。
6. 两个同名、同路径项目在侧栏、项目选择器、Session 搜索和 Skill 启用页均显示为独立条目；重命名或启停其中一个项目的 Skill 不影响另一个；
7. 键盘用户和移动端用户无需 hover 即可读取完整项目身份并执行重命名、复制和新建会话操作；
8. global Skill、项目 `inherit`、项目 `enabled` 和项目 `disabled` 的有效结果及 Run snapshot 均通过合同测试；归档项目无法创建 Session 或发起 Run，恢复后可继续执行；

#### P.3 成熟实现参考映射

| FleetOps 采用的机制 | 参考源码 |
|---|---|
| 项目身份与物理目录分离 | [OpenCode Project resolution](../../参考代码/opencode/packages/core/src/project.ts)、[Project directory relation](../../参考代码/opencode/packages/core/src/project/sql.ts) |
| 独立 Workspace 身份与 Project 归属 | [OpenCode Workspace schema](../../参考代码/opencode/packages/core/src/control-plane/workspace.sql.ts)、[Workspace ID](../../参考代码/opencode/packages/schema/src/workspace-id.ts) |
| Session 持久化项目与工作区关联 | [OpenCode Session schema](../../参考代码/opencode/packages/core/src/session/sql.ts)、[Session projector](../../参考代码/opencode/packages/core/src/session/projector.ts) |
| Session 执行目录作为不可变元数据 | [DeepSeek Session header](../../../../deepseek-harness-master/packages/core/session/src/types.ts)、[header validation](../../../../deepseek-harness-master/packages/core/session/src/index.ts) |
| 项目选择器的主/次信息层次与侧栏悬停操作 | [nanobot Workspace controls](../../../../nanobot-main/webui/src/components/thread/WorkspaceControls.tsx)、[nanobot Chat list](../../../../nanobot-main/webui/src/components/ChatList.tsx) |

## A. 建立可插拔能力基座

### A.1 产品与架构约束

1. **Agent 基座只认识通用协议。** Agent Loop 负责模型请求、ToolCall、ToolResult、暂停和完成；能力选择来自当前 Run 的冻结目录，主循环不按插件 ID、Tool 名或业务领域分支。
2. **插件是一个完整能力单元。** 插件同时声明身份、配置、Service 依赖、Service 提供、Tool、短模型指引、健康状态、生命周期和运行快照。Tool 是插件面向模型的 Consumer，不承担领域存储和 Provider 职责。
3. **Service 是插件之间的稳定边界。** Consumer 依赖定义在 Application Port 中的 Service Contract；Provider 可以替换，Consumer、Agent 和 Tool schema 保持不变。
4. **插件框架只管理插件边界。** FleetOps 保留现有显式 Application composition root；PluginRegistry 只解析插件的 Service 依赖与贡献，不接管全部应用服务，也不成为任意对象的全局 Service Locator。
5. **运行时采用确定性静态装配。** 插件来自仓库内受信目录和封闭 Catalog，由类型化配置在应用启动时选择。配置变更在下一次应用启动生效，每个新 Run 使用当时已激活的能力集合。
6. **同一能力集合同时驱动可见性和执行。** Tool schema、Tool resolve、模型指引、健康状态和 Run snapshot 来自同一份冻结 Plugin/Tool 视图，避免“模型看得到但不能执行”或“执行存在但没有指引”。
7. **安全治理保持唯一入口。** 插件 Tool 全部经过现有 ToolRegistry、ToolRuntime、Policy、审批、Artifact、Audit、Verification 和 Session 持久化；插件不能声明额外权限或旁路执行链。
8. **产品管理面由 FleetOps 控制。** 插件暴露类型化管理 Service 和安全 DTO；HTTP 路由、认证、CSRF/Origin、防泄漏投影和 WebUI 组件由 Gateway/WebUI 集中装配。插件不直接注入任意路由、HTML、React 组件或中间件。
9. **模型指引与动态上下文都是受限贡献。** 插件可以贡献短、固定、版本化的使用说明；如确有必要，也只能通过通用、可快照、受预算的 `ContextContributor` 返回结构化上下文附件。插件不得修改基础 System Prompt、绕过 Run 持久化注入动态文本，或为自己添加 Agent Loop 专用分支。
10. **生命周期必须事务化。** 插件构造阶段无 I/O；初始化按依赖顺序执行，失败时逆序回滚；关闭必须取消并排空后台工作，再逆序释放资源。应用在全部启用插件 ACTIVE 前不接收 Run。
11. **插件拥有独立数据边界。** 插件默认只写入 `app_data_root/plugins/<plugin_id>/`，通过窄 Port 读取 Session、Artifact、Credential 等核心事实，不持有其他插件的数据库连接或内部 Repository。产品明确声明为“随项目携带”的项目级数据时，Host 才能通过受权的 `ProjectLocalStoragePort` 为该插件分配项目内的存储根；该根必须由可信 `ProjectAccessContext` 计算、受 Host 校验并受 Git 忽略规则保护，插件不得从模型参数或任意路径自行推导。跨项目的 actor 私有数据仍放在 actor 的应用数据区，不能借某一个项目目录伪装为全局数据。
12. **当前安全域是受信进程内代码。** PluginModule 隔离依赖与生命周期，但不是恶意代码沙箱。未来仓库外第三方代码使用独立进程和受限 RPC Service Contract，不能把本接口当作安全边界。
13. **历史 Session 使用当前运行时。** Session 保留历史；每个新 Run 重新解析当前 Plugin/Tool 视图并持久化本次快照。旧 Run 仅用于审计，不锁定未来 Run，也不触发旧 ToolCall 重放。
14. **A 阶段只交付框架。** 本阶段使用合成 Provider/Consumer 验证插件闭环，不引入任何记忆、知识、Chunk、Embedding、向量库或检索实现。
15. **后台反应通过通用事件总线发生。** Host 先持久化生命周期、完成、压缩等 RuntimeEvent，再按冻结的订阅目录异步通知插件；插件只能通过受管、可取消、可排空的 Subscriber 调度自身工作，不能在 Agent Loop 中注册匿名回调或读取任意 Session 内部状态。

### A.2 编码实施要求

#### A.2.1 目录和职责

新增：

```text
fleetops/plugins/
  __init__.py
  contracts.py       # 描述符、ServiceKey、贡献、健康状态和快照
  catalog.py         # 仓库内受信 PluginFactory 的封闭目录
  graph.py           # requires/provides 校验与确定性拓扑排序
  registry.py        # configure/freeze/initialize/close 状态机
  context.py         # 仅暴露已声明依赖的 ServiceResolver
  testing.py         # 插件作者共享的合同测试工具
  <plugin_id>/       # 正式插件包；__init__.py 只导出 FACTORY

fleetops/config/
  plugins.py         # 配置文件模型和逐插件 Config 校验

tests/unit/plugins/
tests/contract/plugins/
tests/fixtures/plugins/
```

Plugins 包只依赖 Application Port、Tool 核心合同、配置模型和标准库；不得导入 Agent Loop、WebUI、具体 Memory/RAG 包或基础设施实现。

#### A.2.2 Service、Factory、Module 与 Contribution 合同

`ServiceKey[T]` 是插件 Service Definition 的稳定身份，由拥有该合同的 `application/ports/*.py` 文件导出。Key 使用 `name + contract_version` 精确匹配，不实现隐式 SemVer 范围和最近版本回退。

```python
@dataclass(frozen=True, slots=True)
class ServiceKey(Generic[T]):
    name: str
    contract_version: int


@dataclass(frozen=True, slots=True)
class PluginDescriptor:
    plugin_id: str
    display_name: str
    owner: str
    contract_version: int
    implementation_id: str
    implementation_version: str
    state_schema_version: int | None = None
    requires: tuple[ServiceKey[object], ...] = ()
    provides: tuple[ServiceKey[object], ...] = ()


@dataclass(frozen=True, slots=True)
class ServiceBinding(Generic[T]):
    key: ServiceKey[T]
    value: T


@dataclass(frozen=True, slots=True)
class ModelInstruction:
    instruction_id: str
    text: str
    tool_names: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ContextContributionRequest:
    access: ProjectAccessContext       # Host 生成，含 actor/project/session
    user_text: str                     # 已脱敏、有长度上限的本轮用户文本
    request_id: str
    token_budget: int
    cancellation: CancellationToken


@dataclass(frozen=True, slots=True)
class ContextAttachment:
    contributor_id: str
    attachment_id: str
    kind: str
    text: str
    citations: tuple[OpaqueCitation, ...] = ()


class ContextContributor(Protocol):
    contributor_id: str

    async def contribute(
        self, request: ContextContributionRequest
    ) -> tuple[ContextAttachment, ...]: ...


class RuntimeEventSubscriber(Protocol):
    subscription_id: str
    event_types: tuple[str, ...]

    async def handle(self, event: TrustedRuntimeEvent) -> None: ...


class PluginHealth(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    status: Literal["starting", "ready", "degraded", "failed", "stopped"]
    code: str
    safe_summary: str
    checked_at: datetime
    correlation_id: str | None = None


@dataclass(frozen=True, slots=True)
class PluginContribution:
    services: tuple[ServiceBinding[object], ...] = ()
    tools: tuple[FleetOpsTool, ...] = ()
    instructions: tuple[ModelInstruction, ...] = ()
    context_contributors: tuple[ContextContributor, ...] = ()
    event_subscribers: tuple[RuntimeEventSubscriber, ...] = ()


class ServiceResolver(Protocol):
    def require(self, key: ServiceKey[T]) -> T: ...


class PluginFactory(Protocol):
    descriptor: PluginDescriptor
    config_model: type[BaseModel]

    def create(
        self,
        config: BaseModel,
        services: ServiceResolver,
        data_dir: Path,
    ) -> PluginModule: ...


class PluginModule(Protocol):
    descriptor: PluginDescriptor
    contribution: PluginContribution

    async def initialize(self) -> None: ...
    async def health(self) -> PluginHealth: ...
    async def close(self) -> None: ...
```

合同约束：

- `plugin_id` 匹配 `^[a-z][a-z0-9_.-]{2,63}$`，`ServiceKey.name` 匹配 `^[a-z][a-z0-9_.-]{0,63}$`，`instruction_id` 匹配 Tool 同类 snake_case 规则；ID 变更视为新合同，display/owner 是有界安全文本。
- `contract_version` 为正整数，`implementation_version` 为不可变发布版本字符串，`state_schema_version` 为正整数或 `None`。
- `contract_version` 只在不兼容接口变化时递增；`implementation_version` 在实现行为变化时递增。
- 持久插件显式声明 `state_schema_version`；无持久状态的插件使用 `None`。
- Descriptor 在 Factory 注册时即可读取，不允许构造模块后才声明依赖。
- Module descriptor 必须与 Factory descriptor 完全相等。
- `requires` 中的 Service 才能通过 ServiceResolver 读取；访问未声明 Key 直接失败。
- `provides` 与实际 `ServiceBinding` 必须完全一致；一个 ServiceKey 在一个装配作用域内只有一个 Provider。
- 插件依赖全部显式。可选联动通过独立 bridge plugin 表达，不让同一插件因“碰巧发现某 Service”产生不同隐藏行为。
- Factory/create 和 Module 属性读取必须无文件、网络、数据库、线程或 asyncio Task 副作用；资源创建统一进入 `initialize()`。
- Consumer 可以在 create 阶段保存 Provider Service 引用，但全部 Service 方法只能在 Registry 完成依赖初始化并进入 ACTIVE 后调用。
- PluginContribution 在 ToolRegistry 冻结前一次性生成，冻结后不可增删或替换。
- `ContextContributor` 和 `RuntimeEventSubscriber` 的身份、订阅事件类型、最大附件数量和最大预算在 freeze 时固定；运行时只传入 Host 生成的 `ProjectAccessContext`、有界文本和不透明事件引用，插件不得从进程全局变量猜测 actor、project、路径或 SessionStore。
- Context 附件按 `(plugin_id, contributor_id, attachment_id)` 稳定排序、校验类型和长度，并作为独立的 `ContextContribution` 事件持久化；Contributor 失败、超时、取消或超预算时 fail closed 为无附件，不中断主 Run。
- Subscriber 只能接收已持久化的 `TrustedRuntimeEvent`；需要历史内容时必须经显式的 Host Port 取得有界、受权窗口。它创建的后台 Job 必须登记在所属 Plugin 生命周期中，应用关闭时取消并排空。

PluginRegistry 是插件专用的小型组合容器。核心 Application Service 通过窄 Adapter 预绑定为 ServiceKey；普通 FleetOps 代码继续使用显式构造函数注入。

#### A.2.3 Catalog、配置与依赖图

新增 `config/plugins/fleetops.yaml`，A 阶段生产配置为空：

```yaml
schema_version: 1
plugins: []
```

`PluginCatalog` 使用代码中的显式 Factory 列表。合成插件只注册在测试 Catalog，后续正式插件才进入 builtin Catalog：

```python
BUILTIN_PLUGIN_FACTORIES: tuple[PluginFactory, ...] = ()
```

Catalog 和配置遵守：

- 配置 ID 必须存在于 Catalog，重复 ID、未知 ID 和未知字段启动失败；
- 每个 Factory 使用自己的 frozen Pydantic `config_model`，统一 `extra="forbid"`；
- 配置只保存普通值和 Credential reference，不保存明文秘密；
- 不扫描目录、不读取 Python entry point、不接受配置中的 import path；
- Plugin Factory 顶层只导入合同和配置；可选数据库/Embedding/SDK 依赖在启用插件的 create/initialize 阶段加载，禁用插件不因可选依赖缺失而影响启动；
- 插件包 `__init__.py` 只导出 `FACTORY`，import 本身不读取环境、创建单例或注册全局状态；
- Catalog 增加插件只修改插件包和 `catalog.py`，不修改 Agent、ToolRuntime 或 Bootstrap 分支；
- 当前实例的 plugin 集合是应用级集合；每个 Run 的 `ProjectAccessContext` 只约束 Service/Tool 可访问的数据和物理执行目录，不动态改变 Tool schema。

`PluginLimits` 是服务器侧固定配置，初始默认值为：最多 32 个启用插件、每插件 16 个 Tool、32 个 requires/provides、64 KiB canonical config 和 64 KiB 单 Tool schema。Registry freeze 同时计算全部 Tool schema 与 instruction 的固定 token 成本；超过 PluginLimits 或所有已启用且支持 Tool 的模型中的最小固定 Context 预算时启动失败，并指出 owner plugin。

[`config/agents/fleetops.yaml`](../../../config/agents/fleetops.yaml) 继续只保存核心 builtin allowlist。插件 Tool 的唯一启用开关是 plugin 配置，最终 Toolset 为 `builtin tools + enabled plugin tools` 的冻结并集；Agent、LLM schema 和 RunSpec 全部读取该并集。启用插件只使 Tool 可见，不修改 Policy 规则、Session Scope 或审批要求。

`graph.py` 在任何 Module 创建前完成：

1. 合并核心预绑定 Service 与启用插件的 `provides`；
2. 拒绝重复 Provider、缺失 requirement、自依赖和依赖环；
3. 以 Service 依赖建立 DAG；
4. 按拓扑顺序装配，同层按 `plugin_id` 排序；
5. 生成可诊断的缺失链或环路径，不只返回“plugin load failed”。

#### A.2.4 两阶段装配与生命周期状态机

装配分为同步 configure/freeze 和异步 activate：

```text
读取 Catalog 与配置
  -> 校验每个 Config
  -> 构建并校验 Service DAG
  -> 按拓扑顺序 create Module
  -> 发布并校验 ServiceBinding
  -> 汇总 Tool、ModelInstruction、ContextContributor 与 RuntimeEventSubscriber
  -> 冻结 PluginRegistry / ToolRegistry / Runtime snapshot
  -> 初始化核心持久化
  -> 按拓扑顺序 initialize Module
  -> 全部 ACTIVE 后开始接收 Run
```

每个模块具有单调状态：

```text
CONFIGURED -> INITIALIZING -> ACTIVE -> STOPPING -> STOPPED
                         \-> FAILED
```

生命周期规则：

- initialize 只能调用一次；失败模块进入 FAILED，已经 ACTIVE 的依赖消费者和 Provider 按逆拓扑顺序关闭；
- close 必须幂等；关闭 ACTIVE、FAILED 或部分初始化模块均安全；
- Provider 在最后一个 Consumer 关闭后再关闭；
- close 先停止新工作，再取消自有任务并等待完全停稳，最后关闭句柄；
- 一个 close 失败不阻止其他模块清理；Registry 聚合安全错误，保留第一个故障为主因；
- 应用关闭顺序为：停止接收 Run → 取消并等待活动 Run → 关闭 PluginRegistry → 关闭其依赖的核心资源；
- 初始化和关闭使用部署级超时；超时记录明确 health/audit 故障并继续清理其他模块，不能把“已发出 cancel”报告为“已完全关闭”；
- Registry 冻结后不支持本实例内热加载、卸载或 Provider 替换。

修改 [`fleetops/bootstrap/application.py`](../../../fleetops/bootstrap/application.py)，让 `FleetOpsApplication` 持有 PluginRegistry，并在现有 `start()/close()` 中执行上述顺序。所有清理路径使用 `try/finally`，包括启动失败和 WebUI lifespan 退出。

#### A.2.5 Service 贡献规则

- Service Contract 定义在 Application Port，方法接收并返回 FleetOps 领域类型或 provider-neutral DTO。
- Consumer 只导入 ServiceKey 和 Protocol，不导入 Provider、数据库模型或 SDK 类型。
- ServiceKey 在运行时只校验精确身份和版本；每个 Service Definition 同时提供可复用 contract test，所有 Provider 必须通过该测试验证行为语义。
- Provider 拥有连接池、索引句柄和后台 worker；Consumer 不关闭 Provider 资源。
- 插件 Service 的数据读写方法必须显式接收 `ProjectAccessContext` 和取消事实；不得从进程全局变量、路径字符串或模型参数推断 actor、project 或 session。
- 授权过滤在 Service 查询边界执行；Tool 展示层的二次过滤只作为防御，不作为唯一权限控制。
- Service 异常使用封闭错误 code 与安全 message；原始异常只进入内部日志和 correlation ID。
- ServiceKey 不保存运行对象，PluginRegistry 不允许字符串模糊查找、覆盖注册或最近版本自动选择。
- Product composition/Gateway 可以从已冻结 PluginRegistry 按精确 ServiceKey 取得管理 Service；普通领域代码继续使用构造函数注入。
- Provider 数据目录默认由 Host 解析并验证位于 `app_data_root/plugins/<plugin_id>/`；对于显式声明的项目随行数据，Host 仅可从可信 `ProjectAccessContext` 派生并验证项目内固定子目录，然后以受限 `ProjectLocalStoragePort` 交给插件。插件不接收用户 Home、仓库根、模型提供的路径或未解析相对路径作为存储根。

#### A.2.6 Tool 贡献和 ToolDefinition 升级

插件 Tool 仍实现 [`FleetOpsTool`](../../../fleetops/tools/core/base.py)，并注册到唯一 [`ToolRegistry`](../../../fleetops/tools/core/registry.py)。修改 [`ToolLoader`](../../../fleetops/tools/core/loader.py)，使其先实例化 builtin Tool，再与 PluginContribution.tools 合并，最后统一冻结。

[`fleetops/bootstrap/application.py`](../../../fleetops/bootstrap/application.py) 创建 Agent 时使用 `runtime.toolset.names`，不再把 `agent_config.tools` 当作最终可见集合。

`ToolRegistration` 增加 `owner_plugin_id`、`definition_hash` 和 `binding_hash`。基础 Tool 的 owner 固定为 `fleetops.core`；插件 Tool 的 owner 由 Registry 写入，Tool 不能自行伪造。

当前 `ToolDefinition.schema_hash` 只覆盖输入 schema，不能保护完整 Tool 合同。新增 `definition_hash`，对以下规范化内容计算 SHA-256：

- Tool 名称、description；
- input 和 output Pydantic JSON Schema；
- read_only、effect_kind/effect_mode、risk、protocol、target_kind；
- concurrency_safe、exclusive、idempotent、max_attempts、timeout；
- may_suspend、replay_semantics、operation_family、authority_owner；
- progress_kind、convergence_group 和 scope_description。

PluginRegistry 另行计算 `resolution_hash`，覆盖 plugin descriptor、已验证配置 fingerprint，以及每个 required Service 实际 Provider 的 `resolution_hash`；核心预绑定 Service 使用 `fleetops.core + contract/implementation version` 作为根。ToolRegistry 再计算：

```text
binding_hash = sha256(
  owner_plugin_id
  + owner_resolution_hash
  + tool_definition_hash
)
```

因此替换 Provider 时 Tool schema 和 `definition_hash` 可以不变，`binding_hash` 必须变化。PreparedAction、ReusableGrant、Policy request 和执行前重检逐步改用 `tool_binding_hash`。旧 `tool_schema_hash` 只作为历史字段读取；使用旧 hash 的授权在复用时失配并重新治理。

每个插件 Tool 必须满足：

1. input/output model 为 frozen Pydantic model，`extra="forbid"`，字段和集合有上限；
2. description 描述稳定动作、来源和边界，不包含动态配置、秘密或用户数据；
3. Tool 名全局唯一且稳定，Registry 对冲突 fail loud；
4. actor、project、session、environment、workspace 与 machine scope 全部来自 `ToolExecutionContext` 中的 Host `ProjectAccessContext`，不信任模型参数；
5. prepare 只规范化、解析和生成冻结预览，不执行外部副作用；
6. write/dynamic effect 如实声明，写 Tool 独占、单次执行并提供 Verification；
7. execute 传播 CancellationToken，不启动未登记后台任务，不实现隐藏无限重试；
8. 仅只读、幂等 Tool 可以声明 Runtime bounded retry 和并发安全；
9. 输出先经 output model 校验、脱敏和大小治理；完整大结果写 Artifact，模型只接收有界内容和引用；
10. Provider/transport 异常转换为稳定 ToolErrorInfo，不能把连接串、SQL、文件路径或原始异常送给模型；
11. 外部效果未知时 reconcile 返回 unknown，不能把进程返回、超时或取消推断为成功；
12. Tool 不直接调用另一个具体 Tool；共享实现通过 Service 组合，多步模型行为由 Agent Loop 根据 ToolResult 继续决策；
13. Tool 模块不导入 Agent Loop、WebUI、具体其他插件或全局 PluginRegistry。

#### A.2.7 模型指引、动态上下文和可回放展示

`ModelInstruction` 只承载跨 Tool 的稳定使用规则，例如“先 search，再 read”。Registry：

- 要求 `instruction_id` 在 plugin 内唯一；
- 按 `(plugin_id, instruction_id)` 稳定排序；
- 每个 plugin 最多贡献 4 个 section，单 section 最多 4 KiB、合计最多 8 KiB，并继续计入现有 Context token 预算；
- 对文本计算 hash 并写入 Run snapshot；
- 要求 `tool_names` 非空且只能引用同一 plugin 贡献的 Tool；
- instruction 只能包含固定受信说明，不读取配置秘密、用户内容、数据库内容或当前时间；
- 仅在 plugin 及其相关 Tool 可见时加入模型固定上下文。

`ContextContributor` 是动态数据的唯一通用入口，不是第二套 System Prompt。Host 在收到实质性用户消息、完成身份/ProjectAccessContext 绑定后，按冻结顺序调用所有已启用 Contributor：

```text
可信 RunContext + 有界本轮用户文本
  -> ContextContributor.contribute()
  -> 校验 scope、citation、数量、字节/token 预算
  -> 持久化 ContextContribution 事件
  -> 作为明确标记的 context attachment 加入本次模型请求
```

合同与运行时边界：

- Contributor 的声明、ID、版本、允许 attachment kind 和最大附件/字节/token 预算在 Registry freeze 时进入 RuntimeBundle；一个 plugin 默认至多 2 个 Contributor，每个用户请求合计不超过 2 KiB，具体 plugin 可更低；
- `ContextContributionRequest` 只含 Host 生成的 access、当前 Session、已脱敏且有界的本轮用户文本、取消事实和预算，不含数据库句柄、任意历史消息、文件路径或模型可伪造的 actor/project 字段；
- attachment 只能是结构化、明确标记的辅助上下文，必须包含 contributor ID、稳定 attachment ID、文本和可选不透明 citation；不得伪装成用户消息、基础 System Prompt、ToolResult 或 Project Profile/Policy；
- 在 scope 过滤、来源授权和内容截断全部完成后才允许返回。超时、异常、取消、无命中或预算不足均返回空附件；主 Agent 可继续使用 Tool 主动查询，不能因 Contributor 不可用而失败；
- 每个实际 attachment 的文本、hash、citation、触发输入摘要、token 和 contributor implementation/version 作为 `ContextContribution` 事件写入 Run 历史；它不是长期记忆，也不能跨 Session 自动重放；
- Contributor 不执行外部写入、审批、Agent 调度或任何业务 Tool。需要异步工作时使用下述 Subscriber，且其结果只能通过下一次受管贡献、ToolResult 或产品事件重新进入对话。

`RuntimeEventSubscriber` 让插件获得 Claude Code 式“回合结束后异步处理”的体验，同时保持 Agent Loop 无业务分支。Host 先持久化 `agent_turn_completed`、`tool_completed`、`context_compacted`、`session_closing` 等通用事件，再按冻结订阅表投递给 Subscriber。Subscriber 只调度、合并、取消和排空自己的受管后台 Job；它不能阻塞回复、改写已经发送的模型上下文、修改其他插件或直接写入用户已确认的数据。

修改 [`fleetops/agents/fleetops/agent_loop.py`](../../../fleetops/agents/fleetops/agent_loop.py)，从 RuntimeBundle 的冻结 instructions 生成额外 SYSTEM message，并以通用循环消费已校验的 ContextAttachment。Agent Loop 只遍历通用结构，不识别 plugin ID。每个 Run 的 `prompt_snapshot` 保存实际 instruction ID、hash 和完整固定文本；每个动态附件另以 `ContextContribution` 事件持久化，使模型所见插件指引与动态提示都可审计，而不把动态检索结果混入 ModelInstruction。

为避免插件 Tool 在 WebUI 中依赖名称分支，在 [`fleetops/tools/core/types.py`](../../../fleetops/tools/core/types.py) 增加可选纯函数 `presentation_projector`，返回有限的 `ToolPresentationPayload`：

```text
title
summary
bounded key/value facts
artifact refs
citations/resource links
```

投影器只读取已验证参数和已脱敏 ToolResult，不执行 I/O；输出经 Pydantic 校验并随 ToolCall 结果持久化。citation/resource link 只能使用产品拥有的不透明 ID 或受控相对路由，不能携带本地路径和任意 URL。Console/WebUI 渲染统一 payload，失败时回退现有 generic presentation。确认按钮、HTTP 动作和任意组件代码不属于 presentation payload。

#### A.2.8 快照、兼容和配置指纹

新增 `PluginSnapshot`，每个 Run 保存：

```json
{
  "snapshot_schema_version": 1,
  "id": "synthetic_consumer",
  "owner": "fleetops",
  "contract_version": 1,
  "implementation": {
    "id": "fleetops.synthetic-consumer",
    "version": "1.0.0"
  },
  "state_schema_version": null,
  "config_fingerprint": "sha256:...",
  "resolution_hash": "sha256:...",
  "requires": [{"name": "synthetic.echo", "version": 1}],
  "provides": [],
  "tools": [
    {
      "name": "synthetic_echo",
      "definition_hash": "...",
      "binding_hash": "..."
    }
  ],
  "instructions": [
    {
      "id": "usage",
      "tool_names": ["synthetic_echo"],
      "sha256": "..."
    }
  ],
  "context_contributors": [
    {
      "id": "synthetic_hint",
      "implementation_version": "1.0.0",
      "max_attachments": 1,
      "max_bytes": 1024
    }
  ],
  "event_subscriptions": ["agent_turn_completed"]
}
```

快照规则：

- 使用稳定排序、UTF-8、紧凑 JSON 和明确 schema version；
- config fingerprint 来自已验证配置的 canonical JSON；
- Secret 通过 Credential reference 提供，快照只记录 reference ID/revision，不散列或序列化秘密值；
- 快照在 Run claim 前完成并与 RunSpec 校验；
- `RunRecord.toolset_snapshot_json` 扩展为 tools + plugins，不增加平行真相列；
- `RunRecord.prompt_snapshot_json` 保存本 Run 实际使用的 plugin instruction 文本与 hash；
- `RunRecord` 关联每个实际 `ContextContribution` 事件；PluginSnapshot 保存 Contributor/Subscriber 的冻结声明、版本、预算和订阅类型，但不把某一轮的动态文本伪装为静态 prompt snapshot；
- Session 的创建 metadata 保留；每个新 Run 使用当前 RuntimeBundle 并写入自己的快照；
- Plugin/Tool 合同变化使旧 PreparedAction/Grant 在真实复用时失配，不影响历史消息继续对话；
- 指令文本变化由 instruction hash 体现，不要求每个 plugin 修改基础 `PROMPT_VERSION`。

持久插件在 initialize 阶段迁移自己的状态：

- migration 在 Tool 可调用前完成，成功后才进入 ready；
- schema 逐版本、事务化、可重复检测，不跳版本猜测；
- 数据库版本高于当前 `state_schema_version` 时拒绝启动并给出安全错误；
- 插件不得把自己的领域表和 migration 追加到 SessionStore；跨域关联保存稳定 ID，由 Service Port 解析；
- Provider 替换必须声明对既有状态的读取、迁移或重建策略。

修改：

- [`fleetops/agent_runtime/run_context.py`](../../../fleetops/agent_runtime/run_context.py)：RunSpec 增加 plugin/tool contract snapshot；
- [`fleetops/bootstrap/runtime.py`](../../../fleetops/bootstrap/runtime.py)：RuntimeBundle 保存冻结视图并在 `new_run_context()` 校验；
- [`fleetops/agents/fleetops/run_service.py`](../../../fleetops/agents/fleetops/run_service.py)：两个 Run 创建路径写入同一 snapshot builder；
- [`fleetops/agents/fleetops/persistent_session_service.py`](../../../fleetops/agents/fleetops/persistent_session_service.py)：继续为每个新 Run 解析当前 Runtime，不从旧 Session 构造 plugin 快照；
- [`fleetops/application/services/prepared_action_service.py`](../../../fleetops/application/services/prepared_action_service.py) 与 [`fleetops/application/ports/policy.py`](../../../fleetops/application/ports/policy.py)：绑定完整 Tool binding hash。

#### A.2.9 健康状态和可观测性

`PluginHealth` 使用封闭状态：

```text
starting | ready | degraded | failed | stopped
```

并携带稳定 code、safe summary、checked_at 和可选 correlation ID。要求：

- 启动时启用插件必须达到 ready 才开放 Run；
- 运行中 Provider 暂时故障标记 degraded，Tool 保持可见并返回稳定 unavailable error，不在一次 Run 中移除 schema；
- failed 表示模块不能提供合同；Gateway health 报告失败，新的相关请求 fail closed；
- health 不返回配置值、路径、凭据、SQL、远端地址或原始异常；
- `health()` 是有界、无副作用快照读取；Registry 不为每个插件自动创建轮询任务，Provider 自有监控仍归 Provider 生命周期管理；
- lifecycle 和 health 转换写入现有内部日志/Audit，观察者失败不能破坏 Registry；
- 未认证 `/health` 只返回聚合状态；认证后的 bootstrap/settings 才投影 plugin ID、版本、状态和安全摘要。

修改 [`fleetops/webui/app.py`](../../../fleetops/webui/app.py) 和 [`fleetops/webui/http_routes.py`](../../../fleetops/webui/http_routes.py)，从 PluginRegistry 读取安全状态。路由仍由产品层静态注册，插件不能直接取得 Starlette app。

#### A.2.10 插件包准入清单

每个新增 Plugin PR 必须同时提交：

| 项目 | 必需内容 |
|---|---|
| 身份 | plugin ID、合同版本、实现 ID/版本、owner |
| 配置 | frozen Pydantic Config、默认值、上限、Credential refs、配置文档 |
| 依赖 | 精确 requires/provides ServiceKey，无隐藏 optional lookup |
| Service | Port、provider-neutral DTO、错误 code、取消和 scope 合同 |
| 状态 | 受管 data root、state schema version、migration、删除和重建策略 |
| Tool | Definition、definition/binding hash、effect/authority、输入输出上限 |
| Policy | protocol/resource/effect 映射、allow/ask/deny 测试；plugin enablement 不授予权限 |
| 生命周期 | 无副作用 create、initialize、health、幂等 close、后台任务 drain |
| 模型体验 | 有界 instruction、Tool schema、结果预算、Artifact/citation；如使用动态 ContextContributor，必须声明触发条件、附件 kind/预算、scope 授权、失败降级与可回放事件 |
| 后台反应 | 如订阅 RuntimeEvent，必须声明事件类型、Job 合并/取消/drain、输入 Host Port、速率/成本上限和用户可见结果；不得阻塞主 Run 或写入已确认数据 |
| 展示 | 通用 presentation payload 或 generic fallback，无 Tool 名 UI 分支 |
| 安全 | 威胁边界、秘密处理、路径/data root、授权位置、日志脱敏 |
| 快照 | plugin、config、service、tool、instruction、Contributor/Subscriber 声明和版本/hash |
| 测试 | Factory、graph、lifecycle、Tool contract、snapshot、E2E、关闭清理 |
| 许可 | 第三方代码来源、固定 commit/version、许可证和 notice |

插件接入不得要求修改：

- Agent Loop 的业务分支和基础 System Prompt；
- ToolRuntime 的具体 Tool 名判断；
- `ToolDependencies` 新增插件专用字段；
- 其他插件的 Provider/Repository；
- Policy 的默认放行规则；
- Session 历史格式之外的第二套 Agent 运行引擎。

#### A.2.11 现有代码改造清单

| 文件 | 改造要求 |
|---|---|
| [`fleetops/tools/core/loader.py`](../../../fleetops/tools/core/loader.py) | builtin 实例化与 Registry freeze 分离；接收 plugin Tool contributions |
| [`fleetops/tools/core/registry.py`](../../../fleetops/tools/core/registry.py) | 注册 owner、definition/binding hash、统一冻结 snapshot |
| [`fleetops/tools/core/types.py`](../../../fleetops/tools/core/types.py) | definition_hash 与可选纯 presentation projector |
| [`fleetops/tools/core/dependencies.py`](../../../fleetops/tools/core/dependencies.py) | 保留 builtin 兼容；插件改用声明式 ServiceKey，不继续膨胀该 dataclass |
| [`config/agents/fleetops.yaml`](../../../config/agents/fleetops.yaml) | 明确为核心 builtin allowlist，不重复登记 plugin Tool |
| [`fleetops/config/application.py`](../../../fleetops/config/application.py) | 增加 plugin config path 与受管 plugin data root 推导 |
| [`fleetops/bootstrap/preflight.py`](../../../fleetops/bootstrap/preflight.py) | 启动前校验配置可读、受管根可创建及权限边界 |
| [`fleetops/bootstrap/application.py`](../../../fleetops/bootstrap/application.py) | 预绑定核心 Service、构造 Registry、统一 start/close |
| [`fleetops/bootstrap/runtime.py`](../../../fleetops/bootstrap/runtime.py) | 冻结 plugin/tool/instruction/ContextContributor/Subscriber 视图并校验 RunSpec |
| [`fleetops/agent_runtime/run_context.py`](../../../fleetops/agent_runtime/run_context.py) | RunSpec 增加版本化 plugin snapshot 和 ContextContribution 事件关联 |
| [`fleetops/agents/fleetops/run_service.py`](../../../fleetops/agents/fleetops/run_service.py) | claim 前构造快照，所有 Run 类型共用 builder |
| [`fleetops/agents/fleetops/agent_loop.py`](../../../fleetops/agents/fleetops/agent_loop.py) | 通用投影冻结 model instructions，并以通用循环消费已校验/持久化的 ContextAttachment；回合结束发布通用 RuntimeEvent |
| [`fleetops/agents/fleetops/persistent_session_service.py`](../../../fleetops/agents/fleetops/persistent_session_service.py) | 历史 Session 的新 Run 使用当前 plugin 视图 |
| [`fleetops/agents/fleetops/session_schemas.py`](../../../fleetops/agents/fleetops/session_schemas.py) | 增加通用、可回放 Tool presentation payload |
| [`fleetops/application/services/capability_analysis.py`](../../../fleetops/application/services/capability_analysis.py) | PreparedAction/permission 构造改绑 Tool binding hash |
| [`fleetops/agents/fleetops/permission.py`](../../../fleetops/agents/fleetops/permission.py) | Grant 复用比较 Tool binding hash |
| [`fleetops/webui/http_routes.py`](../../../fleetops/webui/http_routes.py) | 安全投影 plugin inventory/health |
| [`fleetops/infrastructure/session/sqlite.py`](../../../fleetops/infrastructure/session/sqlite.py) | 复用 toolset snapshot JSON；迁移 Tool binding hash 的治理记录 |
| [`webui/src/fleetops/types.ts`](../../../webui/src/fleetops/types.ts)、[`projectThread.ts`](../../../webui/src/fleetops/projectThread.ts) | 渲染通用 presentation DTO，不按插件 Tool 名分支 |

#### A.2.12 DeepSeek Harness 参考映射

| FleetOps 采用的机制 | DeepSeek Harness 源码 |
|---|---|
| Service Definition / Provider / Consumer | [架构](../../../../deepseek-harness-master/docs/architecture.zh.md)、[Capability Seams](../../../../deepseek-harness-master/docs/capability-seams.zh.md) |
| requires/provides 与依赖激活 | [Registry](../../../../deepseek-harness-master/vendor/cordis/src/registry.ts)、[Service](../../../../deepseek-harness-master/vendor/cordis/src/service.ts)、[Reflect](../../../../deepseek-harness-master/vendor/cordis/src/reflect.ts) |
| 注册副作用归 owner、卸载逆序清理 | [Fiber](../../../../deepseek-harness-master/vendor/cordis/src/fiber.ts)、[Cordis Primer](../../../../deepseek-harness-master/docs/cordis-primer.zh.md) |
| 显式 Bundle/Profile 组合 | [Profile](../../../../deepseek-harness-master/packages/boot/app-boot/src/profile.ts)、[Base Bundle](../../../../deepseek-harness-master/packages/bundle/base/cordis.patch.yml) |
| Tool 可见性、注册、执行共用同一视图 | [ToolRuntime](../../../../deepseek-harness-master/packages/core/tools/src/index.ts)、[Scope](../../../../deepseek-harness-master/packages/core/scope/src/index.ts) |
| Service、Provider、Tool Consumer 独立包 | [SessionQuery Definition](../../../../deepseek-harness-master/packages/session-query/session-query/src/index.ts)、[SQLite Provider](../../../../deepseek-harness-master/packages/session-query/session-query-sqlite/src/index.ts)、[Tool Consumer](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/index.ts) |
| 规范输出与纯 UI projection | [ToolDefinition](../../../../deepseek-harness-master/packages/core/tools/src/index.ts)、[Presentation](../../../../deepseek-harness-master/packages/core/tools/src/presentation.ts) |
| dispose 达到完全停稳、回调异常隔离 | [Defensive Patterns](../../../../deepseek-harness-master/docs/defensive-patterns.zh.md) |
| 注册和清理合同测试 | [Testing Strategy](../../../../deepseek-harness-master/docs/testing.zh.md) |

FleetOps 复刻职责边界、依赖图、不变量、快照和测试方法；实现保持 Python/Pydantic、显式 Composition Root、当前 ToolRuntime 和持久治理模型。

#### A.2.13 实施批次与完成门禁

**A0：合同与合成插件**

- 新增 ServiceKey、PluginDescriptor、PluginFactory、PluginModule、PluginContribution、PluginHealth、PluginSnapshot；
- 在 `tests/fixtures/plugins/` 实现 SyntheticProvider，提供 `synthetic.echo@1` Service；
- 在测试 Catalog 实现 SyntheticConsumer，依赖该 Service 并贡献 `synthetic_echo` Tool 和短 instruction；
- Application assembly 提供代码级 Catalog/config 注入 seam 供测试使用，生产入口固定使用 builtin Catalog 与已验证配置文件；
- 冻结共享 contract test，生产代码中不出现 Memory/RAG 类型。

**A1：Catalog、依赖图与事务生命周期**

- 完成配置、DAG、确定性排序、缺失/重复/循环诊断；
- 完成 configure/freeze/initialize/rollback/close 状态机；
- 覆盖 create 无副作用、初始化失败回滚、close 幂等、任务 drain 和清理异常聚合。

**A2：Tool、instruction、presentation 与 snapshot**

- plugin Tool 与 builtin Tool 进入同一冻结 Registry；
- 完成 Tool definition/binding hash、owner、ModelInstruction 和 generic presentation；
- Run claim 前持久化 plugin/tool/instruction/config 快照；
- 覆盖 instruction 与 Tool 可见性一致、presentation 回放一致、snapshot 跨进程确定性；
- 旧 Session 发起的新 Run 使用当前 runtime snapshot。

**A3：Bootstrap、健康与真实入口**

- Console 和 WebUI 使用同一 PluginRegistry 生命周期；
- health/bootstrap 返回安全 plugin inventory；
- Synthetic Provider 替换实现后，Consumer Tool definition hash、schema 和 Agent 代码不变，resolution/binding hash 准确变化；
- 应用启动失败、正常关闭、重复关闭和活动 Run 取消均无遗留 task/handle。

A 阶段完成必须同时满足：

1. 合成插件通过测试专用 Catalog/配置完成闭环，生产 Catalog 和配置保持为空；
2. A 阶段完成后，后续正式插件接入不需要修改 Agent Loop、ToolRuntime、基础 Prompt 或 `ToolDependencies`；
3. 缺失 Service、重复 Provider、依赖环、Tool 重名和 instruction 重名均在接受 Run 前失败；
4. 模型可见 Tool、实际执行 Tool、短指引和 Run snapshot 来自同一冻结视图；
5. Provider 替换不改变 Consumer、Tool schema、Agent 和 UI 通用投影；
6. 所有治理复用 Tool binding hash，过期授权不会跨合同或 Provider 实现复用；
7. 历史 Session 可以继续对话，新 Run 准确记录当前 plugin 实现；
8. 任何启动/关闭失败都能定位 plugin ID、阶段和 correlation ID，并完成其余安全清理。

## B. 开发独立记忆模块

### B-Preflight：开工定位、当前代码基线与复用原则

**本阶段不是从零另建上下文系统。** 截至本文基线，FleetOps 已经具备以下可演进实现：

- [`fleetops/context/compaction.py`](../../../fleetops/context/compaction.py) 已实现 Provider-neutral 的 LLM 结构化摘要、动态 recent token 预算、受保护事实、ToolResult 摘要裁剪和 coverage/tail 边界；
- [`fleetops/agents/fleetops/context.py`](../../../fleetops/agents/fleetops/context.py) 已把固定 Prompt、Tool schema 与历史消息计入预算，并负责压缩后投影；
- [`fleetops/agents/fleetops/agent_loop.py`](../../../fleetops/agents/fleetops/agent_loop.py) 已在主循环中触发压缩并持久化 `MessageKind.COMPACTION`；[`fleetops/agents/fleetops/run_service.py`](../../../fleetops/agents/fleetops/run_service.py) 与 Gateway 已提供手动 `/compact`；
- [`fleetops/infrastructure/session/sqlite.py`](../../../fleetops/infrastructure/session/sqlite.py) 当前为 schema v14，已有 Project、Session、Run、Message、ToolCall、Verification Fact 和可迁移备份基础；
- [`fleetops/domain/project.py`](../../../fleetops/domain/project.py) 与 [`fleetops/agent_runtime/run_context.py`](../../../fleetops/agent_runtime/run_context.py) 已传递可信 `ProjectAccessContext`；
- [`fleetops/plugins/contracts.py`](../../../fleetops/plugins/contracts.py) 当前只落地了 Service、Tool 和 ModelInstruction contribution，尚未落地本文 A 阶段设计的 `ContextContributor`、`RuntimeEventSubscriber` 和通用事件持久化/异步投递；
- 当前仓库没有正式 Memory 领域、MemoryRepository 或 Retrieval Provider。

因此，B 阶段必须**原位演进**现有 `ContextCompactor`、`FleetOpsContextAssembler`、Run/Message 持久化和 PluginRegistry，不得再创建第二套 Agent Loop、第二份 Session history、第二个 compaction truth source 或 Memory 专用事件循环。A 阶段尚未落地的通用合同是 B 的硬前置；开发时以源码而不是文档状态为准，未通过 A 阶段 Contributor/Subscriber 合同测试前，不得用 Memory 特例抢跑。

Claude Code 代码按“直接移植算法与测试不变量，重写所有权和接线层”处理。允许并优先大规模逐字复用纯算法、成熟提示词、边界处理和测试样例；不得把成熟 Prompt 降格为仅参考标题后重新凭感觉编写。路径、进程全局状态、Feature Gate、直接 Markdown 写入、主 Agent 专用回调和 team scope 必须改造成 FleetOps 的 Port、`ProjectAccessContext`、SQLite 事实、Candidate 审批及 Plugin 生命周期。移植代码与 Prompt 在来源清单记录源文件、symbol、参考 commit/build、源文本 hash、运行时文本 hash 和 FleetOps 差异，便于后续同步，不以“参考思想”掩盖实际复制。

| Claude Code 已验证机制 | FleetOps 处理方式 | 主要落点 |
|---|---|---|
| `getEffectiveContextWindowSize`、自动阈值和三次失败熔断 | 直接移植预算公式与状态机；Provider 能力改由模型注册表提供 | `fleetops/context/compaction.py`、`fleetops/config/context.py` |
| `truncateHeadForPTLRetry` | 直接移植“完整 API 回合成组裁剪”算法和测试，不按单条消息截断 | `fleetops/context/compaction.py` |
| `adjustIndexToPreserveAPIInvariants`、`calculateMessagesToKeepIndex` | 直接移植 ToolCall/ToolResult、同 response thinking block 和压缩边界不拆分算法 | `fleetops/context/projector.py` |
| Session Memory 的 10k/5k/3 阈值、15 秒等待、结构模板与预算 | 移植为 Session-scoped 持久 `SessionWorkingSummary`，不用模块全局变量或 Markdown 文件 | `fleetops/context/working_summary.py`、Session SQLite migration |
| `initExtractMemories` 的游标、主写入互斥、latest-context 合并、trailing run 和 drain | 直接移植调度状态机；Worker 只产 Candidate，不直接写正式记忆 | `memory_review_scheduler.py` |
| `scanMemoryFiles`/`findRelevantMemories` 的“小清单选主题” | 事实来源改为 scope-filtered RetrievalHit；可选语义选择器只能从受权候选 ID 中选择 | `search_provider.py`、`context.py` |
| `startRelevantMemoryPrefetch`、已展示/已读取去重、4 KiB/文件、20 KiB/轮、60 KiB/会话 | 移植为通用 turn-scoped Contributor 协调，不把 Memory 分支写入 Agent Loop | `fleetops/context/contributions.py`、Memory contributor |
| `memoryTypes.ts` 与 `memdir.ts` 的类型、排除、时效验证、任务/计划分界 | 改写为 FleetOps Candidate、project/actor-private scope 与 source citation 合同 | `instructions.py`、`review_prompts.py` |

### B-Architecture：第一性原理复杂度预算与核心改动边界

阶段 B 只为五个不可合并的问题保留五条机制，不再把每个行为扩展成独立子系统：

| 原始问题 | 最短闭环 | 不再增加的中间层 |
|---|---|---|
| 长会话超过模型窗口 | 现有 Context facade 内完成“本地 ToolResult 裁剪 → 工作摘要优先压缩 → 全量压缩兜底” | 第二套 compactor、第二份消息真相源 |
| Agent 不知道存在相关记忆 | 一个通用 Contributor 内完成本地 Hint，并按 D1-A 非阻塞预取 semantic attachment | Memory 专用 Agent Loop、阻塞首轮的检索 Agent |
| 模型需要主动查细节 | `search_memory` → `read_memory` | 把全部记忆常驻 Prompt、自动读取全部来源 |
| 对话中出现可复用经验 | 主 Agent/后台 Worker 都只调用同一 Candidate 服务，用户确认后生成正式 revision | Worker 直写正式记忆、为每条触发路径建立独立写模型 |
| 插件需要在回合后工作 | 一条 Host 持久 RuntimeEvent + delivery outbox + Subscriber | 同步 `CompositeEventSink` 回调、Memory 专用事件总线 |

“Memory 与 Agent 解耦”不等于阶段 B 对核心零修改。首个需要动态上下文和回合后处理的插件，必须一次性补齐通用扩展点；这是平台成本，不是 Memory 业务侵入。改动严格分三层：

1. **B0 是核心上下文能力升级。** 修改现有 Context/Compaction/Provider/Session 持久化链，但它在关闭或未安装 Memory 时仍完整工作，不得导入 `plugins.memory`。
2. **B1 是一次性的插件平台能力。** 核心只认识 `ContextContributor`、结构化 attachment、`RuntimeEventSubscriber` 和通用 outbox；Agent Loop 每次 LLM iteration 只调用通用 coordinator，不认识 Hint、FTS、selector、Candidate 或 review。
3. **B2～B5 是 Memory 插件与产品管理面。** Memory domain、Repository、索引、Worker 和 Tool 位于插件边界；Gateway/WebUI 只依赖 Memory 管理 Service DTO。除静态产品路由装配外，不再修改 Agent Loop、ToolRuntime、SessionStore Protocol 或其他插件。

必须用依赖测试固定以下方向：

```text
Agent Loop / Context / Runtime
            |
            v
generic plugin contracts + event/contribution ports
            ^
            |
Memory Plugin --> Memory Service --> Memory Repository / Retrieval Provider
```

核心包禁止导入任何 `memory_*` 领域类型或插件实现；Memory Plugin 禁止取得 SessionStore/Agent Loop 数据库句柄。移除 Memory Plugin 后，同一组非 Memory 回归测试、上下文压缩和 Session 恢复必须无条件通过。B 阶段不建设通用工作流引擎、通用 CQRS 框架或第二套 EventBus；outbox 只是现有 RuntimeEvent 的可靠异步投递实现。

### B-Prompt：Claude 成熟提示词复刻合同

**首版 Prompt 不是自由创作任务。** 开发顺序固定为“锁定 Claude 源码版本 → 提取完整原文与组合顺序 → 建立逐项适配表 → 仅替换架构不兼容部分 → golden test → 固定评测”。运行时优先保留 Claude 已验证的英文原文、强调顺序、重复提醒、XML/Markdown 结构、few-shot 示例和输出后处理；不得为了中文化、简短、风格统一或所谓可维护性先行改写。用户输入与最终产品 UI 可以是中文，Prompt 不要求翻译。

必须复刻的 Prompt 资产如下：

| FleetOps Prompt | Claude 源文件与 symbol | 首版复制范围 | 仅允许的 FleetOps 适配 |
|---|---|---|---|
| 全量/局部上下文压缩 | [`services/compact/prompt.ts`](../../../../claude-code-main/src/services/compact/prompt.ts) 的 `NO_TOOLS_PREAMBLE`、`DETAILED_ANALYSIS_*`、`BASE_COMPACT_PROMPT`、`PARTIAL_COMPACT_PROMPT`、`PARTIAL_COMPACT_UP_TO_PROMPT`、`NO_TOOLS_TRAILER` | 完整复制 no-tools 前后夹击、分析草稿、九段结构、全部用户消息、原文引用、partial/up-to 区分和示例 | Tool 名称替换为 FleetOps 可见 Tool；增加 citation/受保护治理事实；保留 `formatCompactSummary()` 去除 analysis 的语义 |
| 压缩后续接 | 同文件 `getCompactUserSummaryMessage()` | 完整复制“这是延续会话、近期消息原文保留、直接继续、不寒暄、不复述、不重新提问”的续接规则 | transcript path 改为受权 Session history citation；主动模式只在 FleetOps 存在等价状态时启用 |
| SessionWorkingSummary 模板与更新 | [`services/SessionMemory/prompts.ts`](../../../../claude-code-main/src/services/SessionMemory/prompts.ts) 的 `DEFAULT_SESSION_MEMORY_TEMPLATE`、`getDefaultUpdatePrompt()`、预算 reminder | 完整复制十节模板、模板指令不可改、只补实际内容、允许跳过、禁止 filler、Current State 必须最新、精确信息与 2k/12k 压缩优先级 | 将 Edit 文件改为一次结构化 Summary patch；排除 FleetOps Project Profile/Policy 和历史 compaction；Host 校验 section/header/budget |
| 主 Agent 记忆政策 | [`memdir/memdir.ts`](../../../../claude-code-main/src/memdir/memdir.ts) 的 `buildMemoryLines()` 与 [`memdir/memoryTypes.ts`](../../../../claude-code-main/src/memdir/memoryTypes.ts) 的类型、禁止保存、何时召回、时效验证与 trust sections | 大规模复制类型定义、正反例、显式 remember/forget、去重、Why/How to apply、Plan/Task/Memory 分界、ignore memory 和“记忆不等于当前事实” | file/MEMORY.md 写入改为 `propose_memory`；private/team 映射为 actor_private/project；当前状态验证走受权 Tool/SourceResolver；禁止直接确认正式记录 |
| 后台候选提炼 | [`services/extractMemories/prompts.ts`](../../../../claude-code-main/src/services/extractMemories/prompts.ts) 的 opener 与 auto-only 类型/排除/去重段 | 完整复制“仅最近窗口、先看 manifest、避免重复、不调查源码、不为扫描强造记忆、显式 remember/forget”的约束 | 文件 read/edit/write 两轮策略改为单次结构化 `MemoryReviewResult`；只产 Candidate；来源改为 opaque source refs；允许空列表 |
| 相关记忆 selector | [`memdir/findRelevantMemories.ts`](../../../../claude-code-main/src/memdir/findRelevantMemories.ts) 的 `SELECT_MEMORIES_SYSTEM_PROMPT` | 原文复制“最多 5 个、确定有用才选、不确定不选、允许空、近期 Tool 文档排除但 warning/gotcha 保留” | filename 改为 opaque memory/revision ID；输入只含有界 manifest；输出 JSON schema 白名单 |
| 用户 `/remember` 审查 | [`skills/bundled/remember.ts`](../../../../claude-code-main/src/skills/bundled/remember.ts) 的 `SKILL_PROMPT` | 复制先列全量提议再修改、分类、重复/过期/冲突、歧义询问和逐项批准 | CLAUDE.md/Team destinations 改为 Project Profile/Policy、actor-private/project Candidate；任何写入仍走审批 Service |

当前 `D:\CodexWorkSpace\claude-code-main` 是仅含 `src/`、没有 `.git` 与 package metadata 的源码快照，不能虚构 commit/version。本文调研基线以 2026-08-24 的逐文件 SHA-256 锁定，开发时原样写入 `claude_prompt_golden.json`：

| 源文件 | SHA-256 |
|---|---|
| `services/compact/prompt.ts` | `7E676E4003A0C1DD4C5B3CA9E7FA413DC957BF03E937DA17D2ED900876708C55` |
| `services/SessionMemory/prompts.ts` | `37C52FA005CFDA8EBE3978D7E93A6101C1D956010F2A4733B9A38481D0B85975` |
| `memdir/memdir.ts` | `244CD4A01A4C82660DBEFFE6F60808A45A12482D6342601F2B640542604F3E7C` |
| `memdir/memoryTypes.ts` | `DD4D891FAF3856C2DDB0EBAC7763C16FE576EBDB4F4C8703DCA897E217BE0D93` |
| `services/extractMemories/prompts.ts` | `0AC1179D56716466629822A15C2C2C736847E092708E9D14D7F9A6202DB86C9E` |
| `memdir/findRelevantMemories.ts` | `360C291993881D94EB3B427ED60F25E61ABFCCE020292B4FD528C97908BF52ED` |
| `skills/bundled/remember.ts` | `25E7D7AA7BDC0907D47F4CBB81D38AAB277CB4A4A373F9FC75DF67367F89698E` |

实现中建立单一 Prompt Registry，禁止把长 Prompt 散落在 Agent Loop、Worker 或 Tool 中。每个 PromptDefinition 至少包含：`prompt_id`、`runtime_version`、`source_repo`、`source_commit_or_build`、`source_files_and_symbols`、`source_sha256`、`adaptation_manifest`、`runtime_sha256`、输入 schema、输出 schema 和预算。`adaptation_manifest` 必须逐块标明 `verbatim`、`renamed`、`removed`、`fleetops_added` 及理由；“措辞更自然”“翻译一下”“按我们的理解重写”不是合格理由。

测试门禁：

1. 为每个 Prompt 保存 golden 文本和组合顺序；意外的空格、段落、强调顺序、示例或 no-tools 前后夹击变化都使测试失败。
2. 压缩 parser 必须验证 analysis 草稿不会进入后续上下文；九段、partial/up-to 和续接提示分别有 fixture。
3. SessionWorkingSummary 必须验证模板 header/description 不漂移、Current State 更新、允许无变化、超预算压缩和 Prompt 注入隔离。
4. Memory 主政策、Review Worker 和 selector 使用 Claude 源码中的关键正反例扩展成中英文 fixture；必须覆盖显式 ignore、过期验证、代码可推导信息不保存、成功反馈、重复、空结果和 warning/gotcha。
5. 第一轮 eval 以“最小架构替换后的 Claude 原文版”为 baseline。任何 FleetOps 自增/删改文案必须提交同 fixture 的 A/B 结果；没有稳定收益或安全必要性不得合入。
6. Run/Compaction/ReviewJob 必须持久化实际 `prompt_id + runtime_version + runtime_sha256`，不能只记录笼统的应用版本。

Claude 源码升级时先生成 source diff 和 adaptation replay 报告，再由评测决定是否同步；禁止自动覆盖 FleetOps 的权限、scope、Candidate 审批和结构化输出适配。复制提示词不复制 Claude 的耦合权限模型，Prompt 仍不能绕过 Host 强制边界。

### B.0 上下文管理前置能力

Memory 开发以前，先在现有压缩链上完成通用上下文管理升级。它属于 Agent 基座能力，不是 Memory 的子功能；Memory 只订阅其中产生的压缩事件和可引用来源。FleetOps 移植 Claude Code 的“微压缩 → 异步会话工作摘要 → 基于工作摘要的压缩 → 九段式全量压缩兜底”控制流，同时保留现有 SQLite coverage/tail、受保护治理事实和确定性 Host 状态恢复。现有 `ContextCompactor` 是唯一演进起点，不新建并行 compactor。

```text
每次模型请求前
  ├─ ContextBudget 计算有效上下文预算
  ├─ ToolResultPruner 微压缩旧 ToolResult
  └─ 若达到自动阈值：
       ├─ SessionWorkingSummary + 最近原文 → SessionMemoryCompactor
       │     └─ 结果仍超预算、摘要不可用或边界不可靠 → 回退
       └─ StructuredContextCompactor（九段式 LLM 压缩）
              └─ ContextRehydrator 重建规则、计划、技能、工具与近期文件
```

本节直接参考以下代码的行为和不变量：[`autoCompact.ts`](../../../../claude-code-main/src/services/compact/autoCompact.ts)、[`microCompact.ts`](../../../../claude-code-main/src/services/compact/microCompact.ts)、[`sessionMemoryCompact.ts`](../../../../claude-code-main/src/services/compact/sessionMemoryCompact.ts)、[`sessionMemory.ts`](../../../../claude-code-main/src/services/SessionMemory/sessionMemory.ts)、[`compact.ts`](../../../../claude-code-main/src/services/compact/compact.ts) 与 [`prompt.ts`](../../../../claude-code-main/src/services/compact/prompt.ts)。其中 Provider 专属的 prompt-cache edit 仅在 Provider 明确支持该协议时启用；其余 Provider 使用同一语义的本地上下文投影。

#### B.0.1 上下文预算与 Tool Result 微压缩

`ContextBudget` 在每次模型请求前计算：

```text
effective_context_window
  = provider_context_window - min(model_max_output_tokens, 20_000)

auto_compact_threshold
  = effective_context_window - auto_compact_buffer_tokens
```

默认大窗口配置移植 Claude Code 参考值：压缩摘要输出预留上限 20,000 tokens、自动压缩缓冲 13,000 tokens、手动压缩阻塞缓冲 3,000 tokens。它们不是对小窗口模型的无条件常量。`ModelCapabilities` 必须新增 `max_output_tokens`，预算读取“当前 Run 冻结模型能力 + ContextSettings”，并满足 `0 < auto_compact_threshold < manual_blocking_threshold < effective_context_window`。模型窗口不足时按显式比例缩小摘要预留和缓冲；无法给摘要、固定 Prompt、Tool schema 与最小 recent tail 留出正预算时，在 Run claim 前以 `context_budget_invalid` 拒绝，而不是进入每轮压缩循环。现有 `FLEETOPS_CONTEXT_MAX_TOKENS=6000` 是未知 Provider 能力时的兼容上限，不得与 20k/13k 常量直接相减。

`ToolResultPruner` 在同一请求前执行、本地完成且不调用 LLM：

- 始终保留全部 ToolCall 的名称、参数摘要、执行状态、时间、citation 和最近 5 条完整、可压缩 ToolResult；
- 超出保护范围的旧 ToolResult 正文替换为 `[Old tool result content cleared]`，保留其 `tool_call_id`、目标和受管来源引用；
- ToolCall 与对应 ToolResult、同一模型回复拆分出的 thinking/tool blocks 必须作为原子组保留，禁止裁掉一半导致 Provider 协议无效；
- 修剪只改变本次模型上下文，不修改 Session 审计记录、Artifact、原始 ToolResult 或 Verification Fact；模型如需详情，必须重新调用相应 Tool 或通过已授权来源重新读取；
- 当前 Run、尚未消费的结果、失败诊断和最近保护窗口不得被修剪。保护数量、单条结果上限和总 token 预算由 Host 配置；
- Provider 支持 cache edit 时，Host 在缓存层删除同一批旧结果而不改变本地审计消息；缓存已失效或 Provider 不支持时，使用上述正文占位符投影。缓存策略不得改变 Agent、Tool 或 Session 的语义。

这里采用的是 Claude `microCompact.ts` 的**内容清除算法与协议不变量**，不是照搬其启用条件：Claude 当前只在支持 cache edit 的模型或主线程缓存超过时间阈值时执行，旧 legacy 路径已经移除；FleetOps 没有该 Provider 专属缓存协议，因此首版在本地请求投影层确定性执行。默认“保留最近 5 条”来自 Claude 的 time-based 配置，但必须通过现有 `ContextSettings` 冻结进 Run snapshot。若未来 Provider Adapter 支持 cache edit，只替换投影策略，不改变清理集合、审计事实或回放结果。

#### B.0.2 确定性 Host 状态恢复材料

`SessionContextLedger` 从 Session/Run/Tool/Verification 事件重建 `SessionContextSnapshot`，只保存 Host 可确定的结构化状态：原始用户指令引用、当前 Run/审批/未完成项、最近操作的文件/Artifact 及版本、关键 ToolCall、错误与通过的 Verification Fact、当前 Plugin/Tool 快照。它不承担语义总结，不调用 LLM。

`SessionContextSnapshot` 与 Project Profile/Policy、当前计划、已启用 Skill、已发现 Tool/MCP 指令共同构成 `ContextRehydrator` 的恢复材料。它仅服务当前 Session，不进入 MemoryRepository，也不作为跨 Session 的正式事实。

#### B.0.3 异步 SessionWorkingSummary

`SessionWorkingSummary` 是当前 Session 的内部工作摘要，不是用户长期记忆、不是 RAG 文档、不能跨 Session 检索，也不出现在“我的记忆”或“项目记忆”中。它以固定结构保存：会话标题、当前状态、任务说明、关键文件和函数、工作流、错误与纠正、系统说明、经验、关键结果、简短工作日志。直接移植 Claude 的首版上限：每节约 2,000 tokens、总量 12,000 tokens；写入前由 Host 再次解析结构并执行硬截断，不能只相信提示词。无实质新增信息时允许不更新。

主 Agent 每次完成回复后，由 `SessionWorkingSummaryScheduler` 判断是否提交一个隔离、顺序执行的 LLM Worker：

- 当前上下文首次达到 10,000 tokens 后才启用；
- 距上次成功更新至少新增 5,000 tokens；
- 且自上次更新至少发生 3 次 ToolCall，或本轮最后一个 Agent 回复不含 ToolCall、形成自然停顿点；
- Worker 只可读取其有界会话输入、既有工作摘要和 Host 提供的受权来源，只可写入当前 Session 的工作摘要；不得调用业务 Tool、修改项目规则或写入正式 MemoryRecord；
- Worker 使用独立 Agent Context，不污染主 Agent 的 Tool/文件读取状态；主任务不等待它完成。压缩时若 Worker 正在运行，最多等待 15 秒，随后按当前可用摘要继续。

工作摘要、`last_summarized_message_id`、`tokens_at_last_success`、最近处理的 ToolCall 游标和状态 revision 必须写入 Session SQLite，不能像 Claude CLI 一样依赖进程模块全局变量；重启/恢复后仍能判断准确边界。只有最后一轮不存在未配对 ToolCall 时才推进该边界，保证之后的裁剪不会留下孤立 ToolResult。Scheduler 必须用 `try/finally` 清理运行中 lease；崩溃留下的 lease 超时后可重领，失败不推进游标，并在下一次自然触发时重试同一窗口。

#### B.0.4 基于 SessionWorkingSummary 的优先压缩

达到自动压缩阈值或用户执行不带自定义关注点的 `/compact` 时，`SessionMemoryCompactor` 先尝试使用 `SessionWorkingSummary` 压缩，而不立即发起全量总结调用：

- 摘要不存在、仍是空模板、最后覆盖消息 ID 不在当前消息链中、或摘要不满足结构/预算要求时，直接回退 B.0.5；
- 从已覆盖边界后的原始消息开始保留最近上下文：至少 10,000 tokens、至少 5 条含文本的消息，最多 40,000 tokens；
- 保留范围必须向前扩展以包含匹配的 ToolCall/ToolResult 和同一回复中的 thinking blocks，且不得跨越既有压缩边界；
- 压缩后执行 `ContextRehydrator`，重新加载 Project Profile/Policy 与 Session Start Hook 结果；
- 若“工作摘要 + 保留原文 + 恢复材料”的真实 token 计数仍达到自动压缩阈值，拒绝本路径并回退 B.0.5；
- 成功后清除旧摘要边界和微压缩追踪状态，写入可回放的 `context_compacted` 事件。

这条路径不在压缩时额外调用 LLM，但其工作摘要由前述异步 Worker 增量维护；它降低的是临界时全量压缩的频率与风险，不是把 LLM 成本误记为零。

#### B.0.5 九段式 LLM 全量压缩与恢复

当 B.0.4 不可用、压缩后仍超预算、用户执行 `/compact [focus]`，或 Provider 返回可恢复的 `prompt_too_long` 时，执行一次 `StructuredContextCompactor`。压缩 Agent 禁止调用 Tool，仅输出文本；其草稿分析区不得进入后续模型上下文或用户界面。压缩输出固定包含九段，并在关键用户要求、文件名、命令和错误信息处保留原文短语与 citation：

1. 用户原始意图；
2. 核心技术概念；
3. 关注的文件和代码；
4. 错误及修复方式；
5. 问题解决逻辑链；
6. 用户消息摘要；
7. 待办事项；
8. 当前正在做什么；
9. 建议的下一步。

压缩完成后，Host 创建新的上下文段，注明其延续关系，并由 `ContextRehydrator` 重装配冻结的 Project Profile/Policy、当前计划、已调用 Skill、已发现 Tool/MCP 指令及 Session Start Hook 结果；在 ProjectAccessContext 授权范围内重新读取最近访问、且未被保留尾部覆盖的至多 5 个文件。总重读预算为 50,000 tokens，单文件上限为 5,000 tokens。

若压缩请求本身返回 `prompt_too_long`，按完整 API 回合从最旧处裁剪足以释放的上下文后重试，最多追加 3 次；流式摘要调用总尝试不超过 2 次。若普通模型请求因“输入 + 最大输出”超出上下文窗口，Provider Adapter 只有在取得服务端实际输入量且仍可保留最小输出预算时，才下调本次最大输出并重试一次。连续 3 次自动压缩失败时，触发本 Session 的熔断：停止自动压缩、写入可诊断事件并显示可恢复错误；手动 `/compact` 仍可由用户再次发起。用户取消、认证失败、内容过滤和不可重试 Provider 错误不计入普通重试，但必须结束当前压缩 lease。

自动、手动、基于工作摘要和全量压缩都在对话流中写入一个可展开的持久化 `ContextCompaction` 事件，显示触发原因、压缩路径、压缩前后 token、保留范围、恢复材料、重试/失败原因和“查看摘要/原始历史”的受权入口。UI 只展示动作、结果和摘要，不展示模型私有推理链。

#### B.0.6 现有实现迁移清单

| 现有文件 | B 阶段原位修改 | 禁止事项 |
|---|---|---|
| [`fleetops/context/compaction.py`](../../../fleetops/context/compaction.py) | 保留 `CompactionResult` 与 coverage/tail；加入 provider-aware budget、失败熔断、完整回合 PTL 裁剪、九段模板和工作摘要优先路径 | 新建平行 `StructuredContextCompactor` 真相源 |
| [`fleetops/context/projector.py`](../../../fleetops/context/projector.py) | 移植 API 原子组边界调整与 ToolResult 微压缩；统一生成最终 request projection | 修改或删除原始 Session Message/ToolResult |
| [`fleetops/agents/fleetops/context.py`](../../../fleetops/agents/fleetops/context.py) | 继续作为唯一 Context facade；计算 fixed/history/tool/contribution/rehydration 分项预算 | 让 Memory Plugin 直接拼 LLMMessage |
| [`fleetops/agents/fleetops/agent_loop.py`](../../../fleetops/agents/fleetops/agent_loop.py) | 只调用通用 Context facade、ContributionCoordinator 和 RuntimeEventPublisher | 出现 `if memory`、MemoryRepository、FTS 或 review 阈值 |
| [`fleetops/agents/fleetops/session_store.py`](../../../fleetops/agents/fleetops/session_store.py) 与 [`fleetops/infrastructure/session/sqlite.py`](../../../fleetops/infrastructure/session/sqlite.py) | 增加 `session_working_summaries`、`context_compactions` 和通用 `runtime_events/event_delivery_outbox`；`ContextContribution` 只是其中一种事件，不再建立平行真相表；保持迁移备份和 schema 校验 | 把正式跨 Session MemoryRecord 加进 SessionStore Protocol |
| [`fleetops/llm/types.py`](../../../fleetops/llm/types.py) 与 Provider Adapter | 冻结 `max_output_tokens`、规范化 `prompt_too_long`/usage 事实并实现一次安全输出下调 | 在 Agent Loop 解析 Provider 私有错误字符串 |

上下文升级必须先为现有行为建立 characterization tests，再替换算法。至少保留：旧 SQLite compaction 可恢复、coverage/tail 不倒退、最近两轮与未完成 ToolCall 不丢失、手动 `/compact` 契约不变、关闭 Memory plugin 后压缩仍独立工作。迁移后的策略标识从 `llm_structured_summary_v1` 升级为版本化 union（如 `working_summary_v1|llm_nine_section_v2`），历史 v1 记录继续可读，不做破坏性重写。

### B.1 产品与架构约束

1. **记忆服务跨 Session 保存经过治理的信息。** 正式记忆覆盖用户明确偏好、项目约定和历史事件经验；它与 Session 消息、上下文压缩和临时任务状态保持独立。不得把全部历史消息自动提升为正式记忆。
2. **作用域采用“项目为主、用户私有为辅”，所有权永远以产品 Project 为准。** `project` 记录以不可变 `project_id` 隔离，是项目约定、架构决策和事件经验的默认作用域；`actor_private` 记录仅以 `actor_id` 绑定，可在同一 actor 的项目间读取，适合用户明确的个人偏好和工作方式。按 B-D4-A，二者统一保存在 Memory Plugin 的应用数据区数据库，以 `actor_id + project_id` 做强制 scope-first 隔离，workspace 零写入。`workspace_root`、规范化目录、Git 根目录和 worktree 不是 MemoryRecord 的 owner、检索 namespace 或隐式共享键：同一路径可以创建多个项目，其 project memory 必须完全隔离。这样允许同一代码目录被用于“重构方案”“事故处置”“教学演示”等不同人设、目标和约束，而不会把其中一个项目的纠正或决策泄漏到另一个项目。若用户确实希望复用，必须在 UI 选择复制/迁移具体记录；服务为目标 `project_id` 新建 candidate/revision 并重新检查来源权限，不能因目录相同自动共享。不存在由普通 Agent 自动写入、可被所有 actor/项目读取的“全局记忆”。产品级规则、硬性安全约束和组织公共知识属于显式配置、Policy、Skill 或 Knowledge/RAG，不属于普通 Memory。
3. **正式记忆由用户控制，候选发现默认开启。** 主 Agent 默认可通过 `propose_memory` 创建一个待审批 Candidate；受控 Review Worker 也默认运行但只创建候选。用户可以查看、编辑、确认、拒绝、纠正和退役。只有确认后的记录进入正式检索，任何自动流程不得绕过确认直接写入正式 MemoryRecord。
4. **历史经验只提供参考。** 记忆不证明当前机器或文件状态，不授予权限，不改变 Session Scope，也不替代当前 Tool 观察和 Verification Fact。检索结果必须标注为历史记忆及其 scope/citation；当前用户请求、仓库内容、实时 Tool 结果和 Verification Fact 优先。
5. **来源、冲突与版本可追溯。** 每条正式记忆保存 scope、来源引用、确认人、确认时间和不可变 revision 历史。新内容与既有记录重复、矛盾或替代时，MemoryService 必须显式产生去重、`contradicted` 或 `superseded` 关系，不能静默覆盖旧内容。
6. **运维成功经验必须有验证依据。** 声称“已修复”或“已验证”的事件记忆引用通过的 Verification Fact 及关联 ToolCall/Evidence；普通失败也只能作为带来源、可退役的候选或正式历史教训，不能伪装为当前环境事实。
7. **召回默认按需发生，但允许轻量、可审计的“记忆提示”。** 冻结的 ModelInstruction 引导模型在确有长期上下文需求时调用 `search_memory`/`read_memory`；不在每轮自动把完整记忆或未记录的动态文本注入基础 System Prompt。Memory 的通用 `ContextContributor` 在实质性用户消息到达时先用当前可信 access 做一次本地 FTS 元数据检索，最多给出少量标题、极短摘要、scope 和时效提示；无命中完全正常。按 B-D1-A，并行启动一次受限语义 selector，且只在后续 LLM iteration 已完成时注入经再次授权的有界正文。所有产物均为可回放 ContextContribution；不阻塞首轮、不替代模型 Tool、不为 Memory 增加 Agent Loop 专用分支。
8. **Memory、Session History 与 Knowledge/RAG 是三个事实域。** Memory 搜索已确认的长期记录；未来的 Session History Search 搜索获授权的历史对话、Run 和 ToolCall；Knowledge/RAG 搜索用户显式导入、版本化的文档。三者可以共享检索基础设施，但不得共享事实表、确认语义或 citation 语义。
9. **共享检索层只保存可重建投影。** 关键词、FTS、Embedding、向量、混合检索和重排均属于 Provider；MemoryRecord 是 Memory 的唯一事实源。检索后端以受 Host 控制的 namespace/filter 查询，模型不能提交 actor、project、namespace 或其他 scope 身份。
10. **模块独立交付。** Memory 模块只消费 P、A 阶段及本节新增的窄合同；关闭 Memory 后，Agent、Project、Session、附件、Skill 和其他 Tool 正常工作。共享 Retrieval Provider 仍可被 Knowledge/RAG 独立使用，Memory 不得成为其隐式前置依赖。
11. **记忆保存“可理解的结论 + 可验证的来源”，而非原始资料副本。** 正式记录以短小摘要、适用条件和受权限控制的 `MemorySourceRef` 组成；后者至少含来源类型、opaque citation、版本/内容 hash 与可用状态。长文件、菜单配置、长对话和 Tool 输出默认留在其权威来源；模型只有在记忆卡片命中且确有细节需求时，才经 `MemorySourceResolver` 权限校验后精读来源。失效、不可访问或跨 scope 的来源必须显式标识，不能借由记忆链接越权读取。
12. **把“每轮规则、会话状态、会话工作摘要、长期记忆、原始知识”分层，避免上下文膨胀。** 项目规则、人设、硬性安全限制是由项目授权成员在显式 Policy/Project Profile 中维护的配置，可由 Agent 提议但不能由 Agent 自动改写；它们可以每轮少量、固定地进入上下文。`SessionContextSnapshot` 是确定性 Host 状态，`SessionWorkingSummary` 是有界、仅当前 Session 可用的内部工作交接摘要；二者都不是 Memory 领域记录，不能跨 Session 检索或出现在用户的记忆中心。已确认的 MemoryRecord 按需检索；长文档、历史对话和原始 Tool 输出属于 Session History 或 Knowledge/RAG，按需检索/精读，不能全量注入或自动等同于 Memory。
13. **记忆必须是用户可管理的产品能力。** WebUI 至少提供“我的记忆（actor-private）”“项目记忆”和“候选记忆”入口，展示内容、scope、来源、状态、版本、冲突关系和最后使用时间。用户可查看、编辑、确认、拒绝、退役、purge 和导出自己的记录；purge 按 B-D3 的数据承诺实施。跨 scope 的提升、复制、迁移或导入必须生成新 revision，重新校验来源可访问性，并由用户确认，不能通过修改一行 scope 静默完成。
14. **B 阶段不实现团队记忆。** 没有 `team`/organization scope、多人共享目录、远程同步、团队冲突合并或组织级自动写入。未来若有明确产品需求，应以独立 scope、成员权限、审计、密钥扫描和同步协议重新立项；不能把 project memory 放宽成“同目录或同仓库所有人自动共享”。
15. **独立插件要提供原生体验，而不是退化为被动数据库。** MemoryPlugin 通过 A 阶段的 `ModelInstruction`、`ContextContributor`、`RuntimeEventSubscriber`、Tool 和产品事件接入标准接口：模型获得固定记忆政策与少量相关提示，能主动读和提出候选；回合完成/压缩后插件可异步 review；对话流与记忆中心实时显示进展。Agent Loop、ToolRuntime 和 SessionStore 仍不识别 Memory 的业务名词、表结构或触发阈值。
16. **提示词是复制、适配并评测的行为合同，不是装饰文案。** 主 Agent 固定记忆政策与 Review Worker 固定提炼政策必须按 B-Prompt 从 Claude Code 完整原文起步，版本化、hash 后写入 Run/Job 审计；只把直接 Markdown 写入、private/team scope 和文件 Tool 权限改造成 FleetOps 的 Candidate、actor_private/project、来源与用户审批语义。禁止另起炉灶重写“更像 FleetOps”的同义 Prompt。提示词不能授予权限、不能替代服务端校验，也不能把历史记忆说成当前事实。

### B.2 编码实施要求

#### B.2.1 共享检索基础

在 Memory 领域实现之前，先冻结一个不包含 Memory、Session 或 Knowledge 领域类型的最小检索合同：

```text
RetrievalIndexPort
  - upsert / delete / rebuild derived index entries
  - query(trusted namespace + server-side filters + bounded query)
  - 返回 provider-neutral RetrievalHit
```

该 Port 是检索基础设施，不是模型 Tool，也不保存领域事实。B 阶段首个 Provider 使用本地 SQLite FTS5：对已确认的 MemoryRevision 建立可重建的 `title + compact_content + applicable_conditions + kind` 投影；Candidate、已退役/矛盾记录、原始 Tool 输出和 SourceRef 正文不进该索引。中英文首版使用 FTS5 `trigram` tokenizer，并在 preflight 通过临时表实际验证 tokenizer 可用；不能用默认 `unicode61` 后再以“至少四个汉字”掩盖中文召回失效。运行环境不支持 trigram 时，该 Provider 标记 `degraded/fts_tokenizer_unavailable`，Memory 的精确 ID 读取与正式事实管理仍可用，但不得静默切到跨 scope 的 LIKE 扫描。是否增加 Embedding、向量检索、混合融合或语义重排，由 B.2.9 的固定中英文语料和对照评测决定。

Memory 和 Knowledge/RAG 必须使用不同 namespace；scope filter 在候选排名前执行，且 namespace 只由 Host 根据可信 `ProjectAccessContext` 生成。`MemoryHintPort` 和 `search_memory` 都只能读取这个过滤后的投影，不能因目录、Git root、相似文本或模型参数把其他 `project_id` 的记录混入。Provider 查询必须同时限制候选数、查询字节数、执行 deadline 和返回总字节；FTS query 由结构化 builder 生成并转义，禁止把模型字符串直接拼成 MATCH 表达式。

#### B.2.2 模块结构

新增：

```text
fleetops/
  prompts/
    registry.py                 # PromptDefinition、来源/适配 manifest、稳定组合与 hash
  context/
    working_summary.py          # 演进现有 Context facade，不建立第二条压缩链
    prompts.py                  # Claude-derived compact/partial/continuation/working-summary Prompt
    contributions.py            # 通用 turn-scoped Contributor 协调与去重
  domain/memory.py
  application/ports/memory.py
  application/ports/retrieval.py
  application/ports/runtime_event_delivery.py
  application/services/memory_service.py
  application/services/memory_review_scheduler.py
  plugins/retrieval/
    module.py                    # 可被 Memory、Knowledge 独立依赖的 Provider
  plugins/memory/
    module.py
    tools.py
    context.py                   # MemoryContextContributor；有界 Hint/可选 ready 预取
    events.py                    # 通用 RuntimeEventSubscriber；只调度 Review Job
    instructions.py              # Claude-derived 主 Agent MemoryPolicy，版本化文本
    selector_prompt.py           # Claude-derived relevance selector Prompt
  infrastructure/retrieval/
    index_provider.py
  infrastructure/memory/
    storage.py                   # 插件应用数据区、连接池、迁移与事务边界
    repository.py                # SQLite 为权威事实库
    search_provider.py           # Memory scope/revision -> RetrievalIndexPort 适配
    review_worker.py             # 受限 LLM Worker 与结构化结果校验
    review_prompts.py            # Claude-derived ReviewPolicy，结构化 Candidate 适配
    migrations.py
```

`application/ports/memory.py` 定义窄合同：

- `MemoryRepository`：候选、正式记录和 revision 的事实读写；
- `MemoryStoragePort`：只接收 Host 构造的 `ProjectAccessContext`，在 `app_data_root/plugins/memory/` 的插件数据库中返回当前 actor/project 的事务边界和 Repository 能力；不向 Agent、Tool 或 Worker 暴露数据库句柄、namespace 或可拼接路径；
- `MemorySearchPort`：显式接收 `ProjectAccessContext`，按 record scope 查询并按 ID/revision 精读；
- `MemoryHintPort`：只为 `MemoryContextContributor` 提供当前 actor/project 下的 FTS 元数据命中；返回的 Hint 只含已确认记录的 opaque ID、短标题/摘要、scope、状态、时间和 citation，不返回完整内容、来源正文、actor/project 身份或任意 namespace；
- `MemorySourceResolver`：验证 Message、ToolCall、Artifact 和 Verification Fact 引用。
- `MemoryReviewSourcePort`：向受控 Review Worker 提供带上限、可审计的 `periodic_review`、`context_compacted`、`manual_remember` 事件包；不得暴露 SessionStore 内部 Repository 或任意原始数据库查询。
- `MemoryCandidateEvaluator`：仅接收单个有界 ReviewWindow 和同 scope 的少量去重候选，返回“无候选”或带理由、类型、建议 scope、摘要和来源的结构化 Candidate 提议；它没有确认、读取任意历史或写入正式记录的能力。
- `MemoryReviewJobPort`：创建、合并、取消、查询和关闭时 drain Review Job；其接口接收可信 Session/Project 事件引用，不接收模型提供的 scope、路径或数据库查询。
- `RuntimeEventDeliveryPort`：Host 持久化事件和 delivery outbox 后异步投递；Subscriber acknowledgement、重试、dead-letter 和 shutdown drain 均由 Host 管理。Memory 只能提交自身 Job，不能成为 `CompositeEventSink` 中会阻塞 `EventEmitter.emit()` 的同步 sink。

`MemoryRepository` 的 SQLite 数据库是正式候选、确认、revision、来源和状态的唯一真相源。Markdown 如在后续提供，只能是人工可读导出，或走“导入差异 -> 候选 -> 用户确认”的编辑入口，不能绕过 revision 直接成为权威数据。

具体数据库、索引和 Review Worker 实现位于 `infrastructure/memory/` 或 `infrastructure/retrieval/`，不得进入 Tool 或 Agent 代码。

`MemoryPluginModule` 只负责把上述 Service、三个 Memory Tool、一个固定 `MemoryPolicy` instruction、一个 `MemoryContextContributor` 和一个 `MemoryRuntimeSubscriber` 声明为 A 阶段的通用 contribution。它不在 `agent_loop.py`、`ToolRuntime`、SessionStore 或 WebSocket 协议中写 Memory 特例；Host 通过通用 ContextContribution/EventBus 合同调用它。当前 `CompositeEventSink` 是串行 await 模型，不能直接挂 Subscriber；B 阶段必须先落地“主事实持久化成功 → outbox 入队 → 后台 dispatcher 投递”的通用路径，使插件延迟和故障不进入主 Run 延迟。

```python
class MemoryPluginModule:
    descriptor = MEMORY_PLUGIN_DESCRIPTOR

    def __init__(self, service: MemoryService, hints: MemoryHintPort,
                 jobs: MemoryReviewJobPort) -> None:
        self._service = service
        self._jobs = jobs
        self.contribution = PluginContribution(
            services=(ServiceBinding(MEMORY_SERVICE_KEY, service),),
            tools=(SearchMemoryTool(service), ReadMemoryTool(service),
                   ProposeMemoryTool(service)),
            instructions=(MEMORY_POLICY_INSTRUCTION,),
            context_contributors=(MemoryContextContributor(hints),),
            event_subscribers=(MemoryRuntimeSubscriber(jobs),),
        )

    async def initialize(self) -> None:
        await self._service.initialize_and_migrate()

    async def close(self) -> None:
        await self._jobs.cancel_and_drain()
        await self._service.close()
```

该伪代码表达依赖方向：Tool/Contributor/Subscriber 都只依赖 `MemoryService` 或 Port，不能拥有 SQLite 连接；`MemoryPluginModule` 的 `initialize/close` 管理 migration 和后台 Job；Agent Loop 只消费 `PluginContribution` 的通用字段。

#### B.2.3 领域不变量

领域模型至少区分：

```text
MemoryScope:     project(project_id) | actor_private(actor_id)
MemoryKind:      user_preference | working_feedback | project_context
                 | reference | verified_experience
MemoryCandidate: pending | confirmed | rejected | expired
MemoryRecord:    active | contradicted | superseded | retired
MemoryRevision:  immutable content + scope + source refs
MemorySourceRef: source kind + opaque citation + version/content hash + availability
MemoryHint:      memory_id + revision + short title/summary + scope + age + citation
```

`project` candidate 必须绑定 Host 提供的当前 `project_id`；`actor_private` candidate 必须绑定当前认证 actor。模型输入只能表达建议 scope kind，不能提交任何 actor/project ID，也不能请求跨项目读取。用户在确认时显式选择或确认 scope kind；对“用户偏好”必须能回溯到明确用户表达，对“项目约定”必须绑定当前项目来源。

`workspace_root`、Git root、worktree 名称、目录 hash 和文件路径只能出现在 `MemorySourceRef` / ProjectAccessContext 的受权来源定位中；它们不能成为 MemoryScope、`MemoryRecord` 唯一键、FTS namespace、物理存储位置或“同目录即共享”的捷径。数据库必须允许两个不同 `project_id` 使用相同 `workspace_root`，且它们的 candidate、record、revision、hint 和检索索引全部互不相见。创建、复制或迁移到目标项目时，目标 `project_id` 是唯一 owner；原项目 ID 和来源 workspace 只作为 migration/source relation 保留。

`MemoryKind` 的边界固定如下：`user_preference` 保存明确、跨项目可能有用的用户协作偏好；`working_feedback` 保存可复用的纠正或被验证的工作方式；`project_context` 保存代码和 Git 不能推导的项目目标、决定、约束与缘由；`reference` 保存外部权威来源的用途与入口，不复制其正文；`verified_experience` 保存有 Verification Fact 支持的历史经验。代码结构、文件内容、架构快照、Git 历史、一次性任务进度、原始长 Tool 输出、敏感数据、未验证推测及项目规则正文都不属于普通 Memory；项目规则进入 Project Profile/Policy，原始资料留在权威来源。

`MemoryService` 是正式写入的唯一入口，确认操作绑定：

```text
authenticated actor
+ ProjectAccessContext
+ candidate_id
+ expected_revision
+ content_hash
+ confirmed scope kind
```

用户偏好必须引用明确的用户表达；事件成功记忆必须引用 `VerificationDisposition.PASSED`。并发 revision 或内容 hash 不一致时确认失败。候选确认前执行同 scope 的去重/冲突检查；替代或退役是新 revision/状态迁移，不能原地删除历史。

scope 迁移、提升或复制不是普通编辑：`MemoryService` 必须新建目标 scope 的 candidate/revision，保留原记录和迁移关系，逐个重新检查每个 `MemorySourceRef` 在目标 scope 内是否可读。任一来源不适用时，UI 必须要求用户移除该来源、保留为摘要，或放弃迁移；不得生成可跨项目越权的链接。

#### B.2.3.1 SQLite 事实表、索引投影与事务

**设计纲领。** SQLite 中保存的是可审计的领域事实，不是“模型上下文缓存”。一个正式 MemoryRecord 有稳定 ID 和状态；每次修改都产生不可变 revision；Candidate、来源、关系、Review Job 和 FTS 都各司其职。删除索引、重建索引或更换 Retrieval Provider 均不得改变正式事实。目录/Git root 绝不能加入记录 owner、唯一索引、检索 namespace 或数据库定位。

**具体实现。** 按 B-D4-A，Memory Plugin 只在 Host 分配的应用数据目录中初始化一套数据库、连接池和 migration：

```text
<app_data_root>/
  plugins/
    memory/
      memory.sqlite
      memory.sqlite-wal
      memory.sqlite-shm
```

同一插件数据库保存 project 与 actor-private 两种 scope 的事实和索引。所有查询必须从可信 `ProjectAccessContext` 构造 scope predicate，并在排序、MATCH、按 ID 精读和 relation/source 解析前执行；不得先全库召回再在 Tool/UI 层过滤。跨 scope 的复制、迁移或提升不是行内修改：MemoryService 在目标 scope 创建新的 candidate/revision，并保存来源关系和幂等操作 ID。数据库复制或项目目录复制不会自动迁移记忆；便携性统一通过受权 export/import 完成。所有 ID 为 opaque UUID/ULID，所有时间为 UTC：

| 表 | 关键字段与约束 |
|---|---|
| `memory_records` | `memory_id`、`scope_kind`、`owner_actor_id`、`owner_project_id`、`state`、`active_revision_id`、`created_at`、`last_confirmed_at`、`last_used_at`；CHECK：`project` 必有 `owner_project_id`，`actor_private` 必有 `owner_actor_id`，不允许 team 字段或 directory owner；索引 `(scope_kind, owner_project_id, state)` 与 `(scope_kind, owner_actor_id, state)` |
| `memory_revisions` | `revision_id`、`memory_id`、顺序 revision、`memory_kind`、`title`、`compact_content`、`applicable_conditions`、`content_hash`、`created_by`、`created_at`；`(memory_id, revision)` 唯一，已确认 revision 不可 UPDATE |
| `memory_candidates` | `candidate_id`、建议 scope/kind/content、适用条件、`content_hash`、单调 `revision`、`status`、`origin` (`agent_proposal` / `periodic_review` / `context_compacted` / `manual_remember` / `user_edit`)、`review_job_id`、创建/最近编辑 actor 与时间、`resolved_at`；不建立到 FTS 的投影。Candidate 是可丢弃的审批草稿，只用 revision/hash 做乐观并发；编辑前后值进入通用审计事件，不再建立第二套不可变 CandidateRevision 历史。正式确认时才创建不可变 `MemoryRevision` |
| `memory_source_refs` | `owner_type + owner_id`、`source_kind`、opaque citation、`version_or_hash`、`availability`；不复制长正文、绝不保存本地绝对路径或凭据 |
| `memory_relations` | `from_memory_id`、`to_memory_id`、`relation_kind` (`duplicate_of` / `contradicts` / `supersedes` / `copied_from` / `migrated_from`)；Service 对两端分别做 scope 授权，跨 scope 仅允许明确的复制/迁移来源关系 |
| `memory_review_jobs` | `job_id`、`session_id`、`project_id`、幂等键、触发集合、ReviewWindow 起止消息 ID、cursor、prompt/model version/hash、token/耗时、`queued|leased|succeeded|failed|cancelled`、lease owner/expiry、attempt、空结果原因；不能保存完整未脱敏 transcript |
| `memory_purge_tombstones` | `memory_id`、无内容 scope key、`purged_at`、`audit_event_id`、幂等 operation ID；不保存 title/content/source。备份恢复必须先保留当前 tombstone 集，再以逻辑导入方式恢复并重放 tombstone，禁止用旧数据库文件直接覆盖使内容复活 |
| `memory_index_outbox` | `event_id`、memory/revision、operation、幂等键、状态、attempt、next_attempt_at；与正式确认同事务写入，索引成功后 ack，可重放/重建 |
| `memory_fts` | 只保存 active、confirmed revision 的可重建检索投影及可信 namespace；删除/重建不影响前述事实表 |

search/hint/read 使用事实写入 Host 的通用持久 RuntimeEvent 流，不再为 Memory 建立第二张 usage 事件真相表；插件异步、幂等地把相关事件投影到 `memory_records.last_used_at`。指标直接消费同一事件流，失败只造成使用时间短暂滞后，不得影响只读召回。

确认 Candidate 的单事务顺序为：按 `candidate_id + expected revision + expected hash` 条件更新锁定 candidate → 重新验证 actor/ProjectAccessContext、source 可读性、scope 和去重/冲突 → 创建或追加 `memory_records/memory_revisions` → 写入关系与 source refs → 将 candidate 标记为 confirmed → 写入可重建索引 outbox 和通用用户可见事件 outbox。索引异步失败只使 Hint/Search 降级或变旧，不回滚正式确认；恢复后以 active revision 全量重建。所有命令接受 Host 生成的 idempotency key；重复确认、重复事件投递和 Worker 重试返回同一结果，不能创建双 revision。`propose_memory`、Review Worker、UI 编辑、复制/迁移均必须调用同一个 `MemoryService`，禁止直接操作 Repository 表。

purge 的单事务顺序为：按当前 active revision/hash 与二次确认 token 锁定记录 → 写入无内容 tombstone 与审计引用 → 删除 revision 正文、source、关系和管理型导出缓存 → 写入 FTS delete outbox → 删除正式 record。重复 purge 返回同一 tombstone；读、召回、导出和备份逻辑遇到 tombstone 一律不得恢复正文。已有外部导出、文件系统快照和脱离产品控制的备份只按 B-D3-A 显示边界声明，不能作出无法兑现的物理擦除承诺。

#### B.2.4 候选触发与 Review Worker

**设计纲领。** 候选发现采用“主 Agent 快速提出 + 后台 Worker 按 eligible turn 补漏 + 用户 `/remember` 主动审查”三条路径，不使用关键词规则判断长期价值，也不把提炼调用嵌入主回答链。关键词只能被 UI/命令解析器用来识别显式 `/remember`；“这是纠正吗”“是否值得跨会话保留”“适用哪个 scope”都属于受限语义判断。任何一条路径都允许零候选。主任务的连续性优先：扫描、提炼、去重和 UI 通知全部在主 Agent 回复后异步发生，不能阻塞回答或压缩，也不能无限期阻塞关闭。

`MemoryRuntimeSubscriber` 是 MemoryPlugin 的通用 `RuntimeEventSubscriber`。它只监听 Host 已持久化的 `agent_turn_completed`、`context_compacted`、`manual_memory_review_requested` 和 `session_closing` 事件，并把 opaque 事件引用交给 `MemoryReviewScheduler`；`tool_completed` 只作为 ReviewWindow 内的来源，不单独按数量启动昂贵 Worker。Agent Loop 不检查任何 memory 特例。

调度状态机直接移植 Claude `initExtractMemories()` 的成熟边界：产品将一次用户请求从开始执行到最终回复视为一个 `run`，无论其中调用多少次模型、ToolCall 或审批恢复；每个已完成的主 Agent `run` 都产生一个 eligible turn。`review_turn_interval` 默认 5 且为应用级技术配置；只有累计达到 5 个 eligible turn，才按“自上次成功 cursor 之后的 model-visible 消息”创建一次周期性 Review Job。这里的 5 不是 5 次内部 LLM iteration，也不是把 ToolCall 单独计数。调度器为每个 Session 持久化独立的 `review_turn_count`，在主 Agent `run` 完成后加一；达到 5 并成功创建/合并 Review Job 后立即清零，下一次从 0 重新累计。Review Worker 获得的是从 cursor 到当前窗口终点的有界 `ReviewWindow`，概念上会把这 5 个 run 之间新增的对话历史放在同一个 Review 输入窗口中，但实际仍受输入 token、消息边界、摘要和来源 citation 预算限制，不会无上限发送全部原文。手动 `/remember` 或 `context_compacted` 触发并成功创建/合并 Review Job 时同样立即将 `review_turn_count` 清零，不等待 Worker 完成；`review_turn_count` 与消息 `cursor` 独立维护，cursor 仍只在 Worker 成功返回或明确跳过时推进。若这一窗口内主 Agent 已成功调用 `propose_memory`，后台 Worker 跳过该窗口并推进 cursor，避免同回合重复提炼；该成功的候选提议也视为一次记忆操作并清零当前计数。若 Job 正在运行，只覆盖保存**最新** pending window 终点；当前 Job 结束后最多启动一次 trailing Job，按刚提交的新 cursor 只处理新增消息，绝不并行扫描同一 Session，也不重复扫描已成功窗口。

cursor 只在 Worker 成功返回结构化结果（包括 `candidates=[]`）或因主 Agent 已提出候选而明确跳过时推进；超时、Provider 错误、进程退出和结构校验失败均不推进。若 cursor 消息因上下文压缩不在当前模型投影中，`MemoryReviewSourcePort` 仍按 SQLite Message ID 读取受权事实；找不到历史事实时记录 `review_cursor_unresolvable` 并从最近持久化 compaction boundary 开始，不能默认为零消息而永久停止，也不能把整个数据库交给 Worker。

`context_compacted` 和用户显式 `/remember [可选关注点]` 立即合并为高优先级触发，不受 `review_turn_interval` 限制；触发成功入队后将该 Session 的 `review_turn_count` 清零。`/remember` 扫描当前 Session 最近的可用上下文段、最近压缩/工作摘要和受管来源引用，不打断正在执行的主任务。Scheduler 先停止接收新 Job，再对已租约 Job软等待 30 秒；仍未完成则取消并保留可重试状态，应用下次启动可重新领取。上下文压缩是高价值触发点，但压缩完成不意味着一定应产生记忆。

**具体实现。** `MemoryReviewSourcePort` 先根据事件的 opaque ID 构造有界 `ReviewWindow`：只包含最近新消息、关联 ToolCall 的摘要/citation、最近 `SessionContextSnapshot`、最近 `SessionWorkingSummary` 或九段式压缩摘要、明确的用户消息，以及当前 scope 中有限数量的潜在重复记录。Worker 不获得 SessionStore、项目工作目录、任意文件、业务 Tool、网络或 actor/project 可写身份；超出 `review_input_budget` 的历史只以摘要和 citation 表达。Worker 以冻结的 `MemoryReviewPolicy` 调用一次受限 LLM，返回严格校验的结构化结果：

```text
MemoryReviewResult
  - candidates: [] | MemoryCandidateProposal[]
  - each proposal:
      compact_content, memory_kind, suggested_scope_kind,
      source_refs, dedupe_or_conflict_relation, user_visible_reason
  - no_candidate_reason: optional
```

`candidates=[]` 是完全正常的成功结果。`MemoryService` 在写入前重新验证每个 source、当前 scope、敏感信息、长度、种类、去重与冲突关系后，才写入 `pending` Candidate；Worker 和 Subscriber 永远不能确认、修改或删除正式 MemoryRecord。Review Job 记录触发原因、窗口边界、模型/Prompt 版本与 hash、输入/输出 token、耗时、候选数、空结果、失败原因和后续确认结果；确认率由离线指标聚合，不能把未来用户动作回写成不可变 Job 输入。Worker 调用受独立并发、token、日成本、超时和重试预算约束，主 Run 的 BudgetTracker 与 Worker Budget 分账审计。

冻结的 `MemoryReviewPolicy` 不再由本文另写一份简化文案作为实现源。首版必须从 [`extractMemories/prompts.ts`](../../../../claude-code-main/src/services/extractMemories/prompts.ts) 的完整 opener、类型、禁止保存、去重和显式 remember/forget 规则复制，并复用 [`memoryTypes.ts`](../../../../claude-code-main/src/memdir/memoryTypes.ts) 的正反例；仅按 B-Prompt adaptation manifest 将“读取/编辑 memory 文件”替换为“读取 Host 提供的 ReviewWindow/manifest 并返回结构化 Candidate”。实现放在 `plugins/memory/review_prompts.py`，源 hash、适配 manifest 和运行时 hash 记录在 ReviewJob。实际后台合并与权限收敛继续直接参考 [`extractMemories.ts`](../../../../claude-code-main/src/services/extractMemories/extractMemories.ts)，但不复刻其“Worker 直接写正式 Markdown”的权限模型。

#### B.2.5 模型 Tool、召回与用户入口

**设计纲领。** 模型应既不会“忘了自己可能有记忆”，也不会把所有历史塞入上下文。Claude Code 的成熟做法是“小索引/元数据帮助定位，主题内容按需取回”；FleetOps 将它重构为“少量 FTS Hint → 可选非阻塞语义预取/主动精读 → 受权来源验证”的分层召回。Hint 只是导航，正式内容才是记忆，当前 Tool/文件/Verification 才是事实。模型写入方向也只到 Candidate：它可以在看到明确偏好、纠正、验证结论或用户明确要求记住时提出一条候选，但不能确认、编辑、删除或跨 scope 迁移正式记录。

Memory plugin 向模型贡献三个 Tool：

| Tool | Effect / 合同 | 模型绝不能控制的内容 |
|---|---|---|
| `search_memory` | 只读、幂等；按当前受权 scope 返回少量摘要、kind、scope、状态、时间、时效提示和 opaque citation | actor、project、namespace、路径、跨项目 filter |
| `read_memory` | 只读、幂等；按可见 memory ID/revision 返回有界正式内容、适用条件、source refs 和“历史参考”标记 | 他人/其他项目 ID、未确认 Candidate、任意 source 正文 |
| `propose_memory` | 受管内部写；只创建 `pending` Candidate，并在对话流显示待审批卡 | 正式 Record、确认/拒绝、scope owner、任意来源路径或跨项目目标 |

三个 Tool 都使用 Host 生成的 `ProjectAccessContext`，不从模型参数接收 actor/project/namespace。`search_memory` 和 `read_memory` 声明 `target_kind=NONE`；`propose_memory` 明确声明为内部候选写入，必须经过 ToolRuntime 的审计、输出上限和可回放 presentation，但不创建外部副作用或绕过用户审批。`propose_memory` 的输入只允许 `memory_kind`、短 content、适用条件、建议 scope kind、当前对话中已出现的 opaque source ID 和可选 user-visible reason；MemoryService 重新校验后才接受。无论来自 Tool 还是 Review Worker，pending Candidate 都不参与搜索。

`search_memory`、`read_memory` 和 Hint 只在可信 access 可见范围内工作：当前项目 active 记录 + 当前 actor active `actor_private` 记录。项目记录排序优先于 actor-private；scope 过滤必须在 FTS 候选召回之前完成，不能因相似度高而越界。返回的任一条实时相关信息必须标记为：

```text
历史记忆，记录于 <time>；它不是当前事实。
涉及文件、机器、服务、函数、配置或外部系统状态时，
先用当前 Tool/已授权来源重新验证；当前观察冲突时以当前观察为准。
```

`MemoryContextContributor` 在实质性用户消息抵达后异步执行一次本地、确定性的 `MemoryHintPort` 查询：经 Unicode 规范化后，中文至少保留 4 个 CJK 字符，或其他语言至少保留 2 个词元才尝试；阈值必须是 Host 配置而非依赖空格的英文正则。在已确认、当前 scope 的 FTS 元数据中选取高于阈值的至多 3 条；每条只给标题、最多 180 字摘要、kind、scope、年龄和 citation，所有 Hint 合计最多 1.5 KiB。检索没有命中、得分低、索引不可用、用户文本很短、请求取消或预算不足时返回空附件。它不调用 LLM、不读完整记录、不使用 Embedding/向量、不做每轮模型侧语义重排；模型看到 Hint 后仍可忽略或调用 `read_memory`。这正是独立插件逼近 Claude“记得自己记得什么”的关键：效果原生，边界仍由通用 ContextContributor 和 Service 授权控制。

```python
class MemoryContextContributor:
    contributor_id = "memory_recall_hint"

    async def contribute(self, request: ContextContributionRequest) -> tuple[ContextAttachment, ...]:
        if not is_substantive(request.user_text):
            return ()
        hits = await self._hints.query(
            access=request.access, query=request.user_text,
            limit=3, max_bytes=1536,
        )
        if not has_confident_hits(hits):
            return ()
        return (render_memory_hint_attachment(hits),)
```

为了在解耦条件下逼近 Claude 的异步 recall 体验，B 阶段同时把 A 的 one-shot Contributor 调用补成通用的 **turn-scoped contribution coordinator**：`ContextContributionRequest` 增加 Host 生成的 `turn_id`、`llm_iteration`、`phase(initial|continuation)` 和 active-context contribution IDs；Host 在每次 LLM request 组装前并发调用冻结的 Contributor，但所有调用都受独立短 deadline，按 `(plugin_id, contributor_id, attachment_id)` 去重并在 Run 结束时取消。Agent Loop 仍只遍历通用结构，不知道 Memory。

Memory contributor 支持两层召回：

1. **确定性快车道。** 首次 request 在 50ms deadline 内完成 scope-first FTS5 查询，返回前述至多 3 条、合计 1.5 KiB 的 Hint；超时或失败立即返回空，不阻塞首轮模型。
2. **可选语义预取。** 首次调用只启动一个受管 side-query task 并立即返回；它从已完成 scope 过滤、按时效与 FTS 候选排序、最多 200 条且受 selector 输入 token 预算约束的 RetrievalHit manifest 中选择至多 5 个 memory revision ID，不能生成 ID 或改变 scope。200 条上限直接对应 Claude `memoryScan.ts` 的扫描上限；预算更小时从尾部截断而不是扩容。后续 LLM iteration 只在 task 已完成时收集，不等待；收集后由 Service 再授权并读取正文，每条最多 4 KiB、单轮最多 20 KiB、当前 active context segment 累计最多 60 KiB。若本回合没有后续 iteration，结果不迟到注入下一回合；Run 结束即取消。

语义预取移植 Claude `startRelevantMemoryPrefetch()` 的“一轮只启动一次、首轮不等待、后续 iteration 收集、退出即取消”控制流，以及 `collectSurfacedMemories()`/`filterDuplicateMemoryAttachments()` 的去重顺序。FleetOps 的去重键是 `(memory_id, revision_id)`，不是路径；先排除 active context 已展示或已由 `read_memory` 精读的 revision，再让 selector 使用最多 5 个槽位。Context compaction 移除旧 attachment 后允许重新展示，但仍受新 context segment 的 60 KiB 总预算。最近成功使用某 Tool 时，selector 应排除仅描述该 Tool 用法的 reference memory，保留 warning/gotcha 类记录。

语义 selector 只接收当前用户文本、候选短标题/摘要/kind/age、最近成功 Tool 名称和 opaque ID；不接收完整记忆、actor/project ID、namespace、原始历史或路径。其结构化输出必须白名单校验，失败降级到确定性 Hint。按 B-D1-A，hybrid 默认启用；deterministic 仍作为 selector 不可用时的同一 Contributor 内部降级路径和固定评测基线，不形成第二套接口或架构。

`/remember [可选关注点]` 与 `/compact [focus]` 是 Web Gateway 处理的用户命令，不是模型 Tool。前者提交 `manual_remember` Review Job；后者执行 B.0 的上下文压缩并触发 `context_compacted` Review Job。确认、编辑、拒绝、纠正、退役、导出和迁移只由认证 Web API/UI 调用 `MemoryService`。候选卡直接渲染结构化结果，不解析 Agent 的自然语言来猜测字段。

冻结的主 Agent `MemoryPolicy` 实现在 `plugins/memory/instructions.py`，并作为 A 阶段 `ModelInstruction` 进入 Run snapshot。首版应大量采用 Claude Code 的“类型、保存条件、排除、读取、过期验证”结构，同时保持我们的 scope 与候选模型：

```text
# FleetOps Memory Policy

你可以使用受管的跨会话记忆。它只保存已确认的长期信息；候选尚未生效。
当前项目记忆与当前用户的 actor_private 记忆可见，但所有权和授权由系统决定，
你不能指定 actor、project、目录、Git 根或检索 namespace。

## 何时读取
- 当用户引用过去工作、既往决定、稳定偏好、重复故障或外部参考入口时，先调用 search_memory；
- 若某条结果会影响建议、操作或解释，调用 read_memory 查看有限详情和来源；
- 普通一次性解释、当前实时状态、当前文件/机器问题不因“可能有记忆”而跳过当前 Tool 观察；
- 若 Host 标记本轮 memory disabled，不调用 search_memory/read_memory，也不引用 Hint；
- 若用户在普通自然语言中明确要求不使用记忆，即使本轮已有 Hint，也不得应用、引用、比较或提及其内容。

## 如何相信记忆
- 记忆是某时刻的历史参考，不是当前事实，也不授予权限；
- 记忆提到文件、函数、机器、服务、配置或外部系统时，先通过当前已授权 Tool 或来源重新验证；
- 当前用户请求、Project Profile/Policy、实时 Tool 结果和 Verification Fact 与记忆冲突时，以它们为准；
- 不要把“记忆说 X”表达为“X 现在仍然成立”。

## 何时提出候选
- 用户明确要求记住；
- 用户纠正你的工作方式，或明确验证一个不显而易见、未来可复用的做法；
- 得到代码/Git 无法推导的稳定项目背景、决定与缘由；
- 得到外部权威来源的用途/入口，或有 Verification Fact 支持的可复用历史经验。
调用 propose_memory 只会生成待用户审批的候选。简短说明结论、适用条件和本轮可见的来源；
不要声称已经保存为正式记忆。无法判断时不提出，让后台 review 或用户 /remember 处理。

## 绝不提出
- 代码/架构/文件内容/Git 历史、原始 Tool 输出、会话进度、一次性待办或未验证猜测；
- 敏感数据、负面用户标签、跨项目内容、他人项目内容；
- 已存在于 Project Profile/Policy 的规则正文。规则可提出给用户，但不能通过记忆自动改写。
```

提示词参考链接：Claude Code 的主保存/搜索政策 [`memdir.ts`](../../../../claude-code-main/src/memdir/memdir.ts)，类型、排除与“先验证再推荐” [`memoryTypes.ts`](../../../../claude-code-main/src/memdir/memoryTypes.ts)，主题索引/相关选择 [`findRelevantMemories.ts`](../../../../claude-code-main/src/memdir/findRelevantMemories.ts) 与 [`memoryScan.ts`](../../../../claude-code-main/src/memdir/memoryScan.ts)，异步预取与总预算 [`attachments.ts`](../../../../claude-code-main/src/utils/attachments.ts)，用户审查而非直接修改 [`remember.ts`](../../../../claude-code-main/src/skills/bundled/remember.ts)。FleetOps 可复刻这些提示词的思维骨架，不能复刻其本地文件路径、直接写 Markdown 或 team scope。

每轮固定注入的只有经授权成员维护的少量 Project Profile/Policy 和当前 `SessionContextSnapshot`；Memory Hint 是按用户消息、命中和预算产生的动态 attachment，不是固定 Prompt。正式 Memory 正文通常由模型主动精读；B-D1-A 的 ready semantic prefetch 也只能按单条/单轮/segment 预算注入。命中更长内容时仍先给卡片摘要和 `MemorySourceRef`，随后经受权来源能力精读，不能将原始内容全量复制入 Prompt。

#### B.2.6 装配位置

- [`fleetops/bootstrap/application.py`](../../../fleetops/bootstrap/application.py)：通过 PluginCatalog 装配 Retrieval Provider、Memory Provider、MemoryService 和 MemoryPluginModule；以 `CoreServiceBinding` 预绑定 `MemorySourceResolver`、`MemoryReviewSourcePort` 等 Host Adapter，以显式 ServiceKey 连接共享 Retrieval Provider，不能把 Registry 当作全局 Service Locator；
- [`fleetops/agents/fleetops/run_service.py`](../../../fleetops/agents/fleetops/run_service.py)：保持通用，只持久化 plugin/toolset snapshot，并在 Run 创建时组装冻结的 ContextContributor/Subscriber 目录及 turn-scoped coordinator；它不导入或判断 MemoryPlugin；
- [`fleetops/agents/fleetops/agent_loop.py`](../../../fleetops/agents/fleetops/agent_loop.py)：在每次模型 request 组装前，以通用循环调用 RuntimeBundle 中冻结的 ContextContributor；`llm_iteration=0` 启动本回合 contribution，后续 iteration 只收集 ready 结果。Host 校验、去重并持久化 `ContextContribution` 后，再将 attachment 投影到本次请求。此处没有 `if memory`、没有 Memory SQL、没有 scope 推断；Contributor 失败只产生空附件。模型回合结束后，Host 先写通用 RuntimeEvent/outbox，再由后台 dispatcher 按冻结订阅异步投递；
- 上下文基座：实现 `ContextBudget`、`ToolResultPruner`、`SessionContextLedger`、`SessionContextSnapshot`、`SessionWorkingSummaryScheduler`、`SessionMemoryCompactor`、`StructuredContextCompactor` 和 `ContextRehydrator`。它们只发布通用、已持久化的 `context_compacted` RuntimeEvent，不导入 Memory Port 或写入 MemoryRecord；MemorySubscriber 收到事件后，才经窄 `MemoryReviewSourcePort` 获取受权 ReviewWindow；
- [`fleetops/tools/core/runtime.py`](../../../fleetops/tools/core/runtime.py)：继续治理 Tool 执行和 ToolResult 上限，不加入 memory 专用分支；
- [`fleetops/application/services/verification_service.py`](../../../fleetops/application/services/verification_service.py)：作为已验证事件记忆的权威依据；
- Web Gateway 与 WebUI：系统设置提供“我的记忆”（actor-private），项目页面提供“项目记忆”和“候选记忆”；页面必须明确显示每条项目记忆所属的 `project_id`/项目名称，而不是只显示同名目录。用户可查询、编辑、确认、拒绝、退役、purge、导出、导入、提升、复制和迁移记录；purge 必须采用 B-D3-A 的二次确认和备份边界文案。同时查看来源、版本、冲突/替代关系及检索可见性。创建/迁移向导在发现相同 `workspace_root` 的其他项目时，只提供“从此项目选择性复制记忆”的显式选项，默认不共享；向导必须展示目标 scope、将创建的新 revision、不可访问来源与用户确认步骤，禁止静默搬迁。
- 对话流：将 `MemoryHint`、`MemoryCandidateProposed` 与 `MemoryReview` 作为与 Tool 调用、用户确认相同等级的可持久化产品事件。扫描开始只更新非持久 loading 状态；扫描完成（包括空结果）、Agent 提出候选、Worker 候选生成、用户确认/拒绝和正式保存写入可回放事件，避免每个后台启动动作永久污染历史。Hint 卡只说明“发现可能相关的历史记忆”，不泄露未读取正文；候选卡展示触发原因、扫描范围、状态、候选摘要、建议 scope、来源 citation、耗时和确认/拒绝操作；有候选时追加“发现 N 条候选记忆，等待审批”的系统回复并发送非阻塞通知，但只有用户当前仍位于该会话且未在编辑/选择时才聚焦审批卡。UI 展示可验证的动作和结果说明，不展示模型私有推理链。
- Project Profile/Policy：由项目授权成员在独立的项目设置入口创建、编辑、版本化和启停；例如“必须使用 Python”“禁止修改生产数据”。Agent 可以在回答中提出规则建议，但无 Tool 或后台 Worker 可直接改写这些规则。其每轮注入使用冻结快照，与 MemoryCandidate 生命周期分离。

Memory 数据访问不加入现有 `SessionStore` Protocol。SessionStore 只通过窄 Host Adapter 提供被引用的 Session 与 Project 事实；MemoryRepository 独立负责跨 Session 记忆。未来 Session History Search 也使用独立 Port/Provider，不能让 MemoryRepository 直接索引或查询所有 Session。

#### B.2.7 参考实现与可复用经验

| 学习目标 | 参考源码 |
|---|---|
| Service 与 Provider 分离 | [SessionQuery Definition](../../../../deepseek-harness-master/packages/session-query/session-query/src/index.ts)、[查询类型](../../../../deepseek-harness-master/packages/session-query/session-query/src/types.ts) |
| 查询与精读分离 | [Tool Session Query](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/index.ts)、[Operations](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/operations.ts) |
| 读取前完成 scope 授权 | [Workspace Access](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/workspace-access.ts) |
| 内部错误映射为模型安全错误 | [Service Boundary](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/service-boundary.ts) |
| 只把真实用户来源识别为用户动作 | [Skill 用户手势识别](../../../../deepseek-harness-master/packages/skill/tool-skill/src/index.ts) |
| 按需检索的固定记忆策略与 Tool 引导 | [Pi Hermes memory policy](../../../../pi-hermes-memory-main/src/constants.ts)、[memory search tool](../../../../pi-hermes-memory-main/src/tools/memory-search-tool.ts) |
| Session History Search 与正式 Memory 分离 | [Pi Hermes session search](../../../../pi-hermes-memory-main/src/tools/session-search-tool.ts)、[SQLite FTS schema](../../../../pi-hermes-memory-main/src/store/schema.ts) |
| 周期性 review、上下文 flush 与异步 LLM 调用 | [Pi Hermes background review](../../../../pi-hermes-memory-main/src/handlers/background-review.ts)、[session flush](../../../../pi-hermes-memory-main/src/handlers/session-flush.ts) |
| Claude 的主 Agent 记忆政策：保存、索引、搜索既往上下文、记忆与任务/计划的界线 | [Claude Code memdir prompt builder](../../../../claude-code-main/src/memdir/memdir.ts) |
| Claude 的记忆类型、禁止保存项、显式 recall、时效验证与“不能把记忆当当前事实” | [Claude Code memory type policy](../../../../claude-code-main/src/memdir/memoryTypes.ts) |
| Claude 的跨会话目录身份、stable Git root/worktree 共享及可配置记忆根 | [Claude Code memory paths](../../../../claude-code-main/src/memdir/paths.ts) |
| Claude 的后台提炼：回合完成后 fork、已主写入则跳过、窗口游标、合并、5 回合上限和只允许写 memory dir | [Claude Code extract memories](../../../../claude-code-main/src/services/extractMemories/extractMemories.ts)、[extract prompt](../../../../claude-code-main/src/services/extractMemories/prompts.ts) |
| Claude 的主题文件扫描、frontmatter 元数据和最多五个高确定性相关主题选择 | [Claude Code memory scan](../../../../claude-code-main/src/memdir/memoryScan.ts)、[relevance selector](../../../../claude-code-main/src/memdir/findRelevantMemories.ts) |
| Claude 的异步 recall prefetch、单文件/会话总预算、附件注入和重放去重 | [Claude Code relevant-memory attachments](../../../../claude-code-main/src/utils/attachments.ts) |
| Claude 的用户可见记忆保存事件、文件入口及人工审查命令 | [Claude Code saved-memory message](../../../../claude-code-main/src/components/messages/SystemTextMessage.tsx)、[memory editor](../../../../claude-code-main/src/commands/memory/memory.tsx)、[`/remember` policy](../../../../claude-code-main/src/skills/bundled/remember.ts) |
| 自动压缩阈值、有效窗口计算、自动失败熔断 | [Claude Code auto compact](../../../../claude-code-main/src/services/compact/autoCompact.ts) |
| 旧 ToolResult 占位清理与 Provider cache edit 适配 | [Claude Code micro compact](../../../../claude-code-main/src/services/compact/microCompact.ts)、[time-based micro compact config](../../../../claude-code-main/src/services/compact/timeBasedMCConfig.ts) |
| 异步会话工作摘要、更新阈值、隔离 Worker 与摘要边界 | [Claude Code session memory](../../../../claude-code-main/src/services/SessionMemory/sessionMemory.ts)、[session-memory thresholds](../../../../claude-code-main/src/services/SessionMemory/sessionMemoryUtils.ts)、[summary template](../../../../claude-code-main/src/services/SessionMemory/prompts.ts) |
| 工作摘要优先压缩、保留尾部和 Tool 协议完整性 | [Claude Code session-memory compaction](../../../../claude-code-main/src/services/compact/sessionMemoryCompact.ts) |
| 九段式摘要、超长重试、压缩后恢复文件/计划/技能/工具 | [Claude Code compact](../../../../claude-code-main/src/services/compact/compact.ts)、[compact prompt](../../../../claude-code-main/src/services/compact/prompt.ts)、[post-compact cleanup](../../../../claude-code-main/src/services/compact/postCompactCleanup.ts) |
| 延迟、合并并取消冗余的后台记忆处理 | [LangMem Delayed Background Memory Processing](https://langchain-ai.github.io/langmem/guides/delayed_processing/) |
| 用户显式记忆与压缩时后台整理 | [Letta Memory & Dreaming](https://github.com/letta-ai/letta-docs-md/blob/main/configuration/memory/index.md) |
| 异步、单次 LLM 的记忆提取与 scope | [Mem0 Add Memories](https://docs.mem0.ai/api-reference/memory/add-memories) |

FleetOps 的上下文压缩采用 Claude Code 的预算、微压缩、异步 SessionWorkingSummary、优先摘要压缩、全量摘要兜底、状态恢复与失败熔断逻辑；正式记忆学习 Claude 的“固定行为政策 + 小索引/元数据定位 + 按需精读 + 后台提炼 + 用户可见事件”，学习 Pi Hermes 的调度、限流、内容扫描和“按需搜索”工程模式。两者都不直接照搬：Claude 的 canonical Git root 是其 CLI 中“仓库即项目”的稳定目录键，FleetOps 已支持同一目录的多个产品项目，因此以不可变 `project_id` 为唯一 project owner；Claude 的主/后台 Agent 直接写 Markdown，FleetOps 仅允许它们提出 Candidate，并通过审批卡由用户确认后成为正式 MemoryRecord；Claude 的 team memory 不进入 B 阶段。

#### B.2.8 配置、API、错误与可观测合同

`MemorySettings` 由应用级配置加载并冻结进 Plugin snapshot，至少包含：`enabled`、`review_enabled`、`review_turn_interval`（默认 5，表示每累计 5 个主 Agent `run` 触发一次周期性 Review Job；周期性、手动 `/remember`、`context_compacted` 或成功的 `propose_memory` 记忆操作入队后将 Session 的 `review_turn_count` 清零）、`review_model_id`、`review_input_tokens`、`review_output_tokens`、`review_timeout_seconds`、`review_daily_token_budget`、`recall_mode(deterministic|hybrid)`（按 B-D1-A 默认 `hybrid`）、`hint_deadline_ms`（默认 50）、`hint_max_items`（默认 3）、`hint_max_bytes`（默认 1536）、`semantic_manifest_max_items`（最大 200）、`semantic_input_tokens`、`semantic_max_items`（最大 5）、`semantic_item_bytes`（最大 4096）、`semantic_turn_bytes`（最大 20 KiB）和 `semantic_context_segment_bytes`（最大 60 KiB）。启动时校验交叉约束；非法配置使 Memory plugin `failed`，不能带病回退到越权或无预算模式。项目只能控制本项目是否使用已安装 Memory 能力及 review/recall 偏好，不能安装插件、扩大 scope 或提高应用级硬上限。

Gateway 使用认证 actor 和 Host 构造的 `ProjectAccessContext`，不接受 owner ID/namespace/path。首版路由合同：

| 路由 | 用途与并发合同 |
|---|---|
| `GET /api/memories?scope=project|actor_private&project_id=...` | 列出当前 actor 可见记录；project ID 必须再次做 owner/成员校验 |
| `GET /api/memories/{memory_id}` | 返回 active revision、来源可用性、关系和使用投影；不可见 ID 与不存在统一 404 |
| `GET /api/memory-candidates` | 查询当前 actor/current project 的 pending/rejected/confirmed 候选，不跨项目聚合 |
| `POST /api/memory-candidates/{id}/confirm` | 必须提交 Candidate 的 `expected_revision`、`content_hash`、`scope_kind` 和 CSRF/idempotency token；成功后创建不可变正式 MemoryRevision |
| `POST /api/memory-candidates/{id}/reject` | 幂等拒绝并记录 actor/reason code；不能删除审计事实 |
| `PATCH /api/memory-candidates/{id}` | 以 `expected_revision + content_hash` 乐观更新草稿并递增 revision；前后值进入通用审计事件，不建立 CandidateRevision 表 |
| `PATCH /api/memories/{id}` | 产生新的正式 revision；必须提交 expected active revision/hash |
| `POST /api/memories/{id}/retire` | 逻辑退役并移除检索投影 |
| `POST /api/memories/{id}/purge` | 二次确认后删除正文、source、FTS 与导出缓存，只保留无内容 tombstone/审计 ID；响应明确备份和外部副本边界 |
| `POST /api/memories/{id}/copy`、`/migrate` | 显式目标 project/scope、来源再授权、预览后确认；创建目标 Candidate |
| `POST /api/memory-reviews` | `/remember` 的 HTTP 内核；按 session + focus 创建幂等 review request |
| `POST /api/memories/export`、`POST /api/memories/import` | 结构化版本包；导入只生成 Candidate，不直接写正式记录 |

统一安全错误码至少包含：`memory_disabled`、`memory_not_found`（同时用于不可见）、`memory_candidate_resolved`、`memory_revision_conflict`、`memory_source_unavailable`、`memory_scope_denied`、`memory_index_degraded`、`memory_review_budget_exhausted`、`memory_review_unavailable` 和 `memory_storage_unavailable`。ToolResult、API 与产品事件只暴露安全 message/correlation ID；SQLite 错误、绝对路径、查询原文、actor ID 和 namespace 不进入模型或浏览器日志。

指标至少覆盖：Hint/Search/Read 命中与空结果、scope-deny、重复过滤数、贡献延迟/超时/字节、selector 启动/收集/取消、Review queue/lease/retry/空结果/Candidate/确认率、索引 lag/rebuild、compaction 路径/前后 token/失败熔断和每类 Worker token/成本。禁止把记忆正文、用户查询、ReviewWindow 或完整 Prompt 放进 metrics label/log；调试内容只能进入受控本地审计并应用既有脱敏。

#### B.2.9 固定评测与测试证据

开发前建立版本化 fixture，而不是用现场直觉决定 Embedding 或语义预取：

- `tests/fixtures/prompts/claude_prompt_golden.json`：逐个记录 B-Prompt 表中的 source file/symbol/hash、verbatim block、适配 manifest、运行时 hash、组合顺序和必须/禁止出现的片段；
- `tests/fixtures/prompts/prompt_behavior_cases.json`：覆盖 full/partial/up-to 压缩、续接、SessionWorkingSummary、主 Agent memory policy、Review Worker、selector 和 `/remember` 的中英文行为样例；
- `tests/fixtures/memory/recall_cases.json`：至少覆盖中文、英文、混合语言、同义表达、否定词、过期记忆、无命中、同名同路径不同 `project_id`、actor-private 跨项目、reference 与 verified experience；每例标注允许/禁止 revision ID；
- `tests/fixtures/memory/review_cases.json`：覆盖用户偏好、成功/失败反馈、项目缘由、外部 reference、已验证经验、代码可推导信息、临时任务、敏感信息、重复、矛盾与空结果；
- `tests/fixtures/context/protocol_groups.json`：覆盖多 ToolCall、混合 ToolResult、同 response thinking blocks、既有 compaction boundary、Provider `prompt_too_long` 和恢复后游标缺失。

Recall 报告分别给出 scope violation（必须为 0）、top-3 recall、precision、空结果准确率、p50/p95 延迟、首轮额外延迟、注入 bytes/tokens 和 selector 成本；review 报告候选 precision、空结果准确率、敏感信息误收率（必须为 0）、重复率和用户确认率。`deterministic` 与 Claude-style `hybrid` 使用同一 fixture 对照；D1-A 已确定 hybrid 为默认，B6 必须证明它相对 deterministic 有稳定收益且满足预算，否则阶段 B 不通过，不能静默把产品行为改回 deterministic。FTS5 trigram 不达标时再评估 Embedding/混合检索，不能先加入向量库再补证据。

自动化至少分为：纯算法单元测试、Repository migration/transaction/crash-recovery、Port contract、Plugin 生命周期、跨 scope 安全、真实 SQLite FTS、Fake LLM Worker、Gateway CSRF/认证、WebUI 交互、重启恢复和端到端主循环。故障注入覆盖索引删除、outbox 重放、重复 RuntimeEvent、Worker 崩溃/超时、Provider PTL、Contributor 超时、插件应用数据目录只读、WAL 中断、备份恢复后 tombstone 重放和 shutdown drain；测试不得访问真实用户记忆目录。

#### B.2.10 实施批次与逐批门禁

| 批次 | 实施内容 | 进入下一批前的证据 |
|---|---|---|
| B0 | 锁定 Claude source version 并落地 Prompt Registry/golden；原位升级 ContextBudget、ToolResultPruner、API 原子组、PTL retry、SessionWorkingSummary、两条 compaction path | Claude-derived compact/session-summary Prompt 的 source/runtime hash 与行为 fixture 全绿；现有 Session/`/compact` 回归全绿；旧 v1 compaction 可恢复；Memory 尚不存在 |
| B1 | 落地 A 阶段缺失的 ContextContributionCoordinator、RuntimeEvent outbox/dispatcher、Contributor/Subscriber snapshot 与生命周期；冻结应用数据区 `MemoryStoragePort` 合同 | synthetic plugin 验证首轮/后续 iteration、超时降级、事件不阻塞、重启重投和 shutdown drain；核心无 Memory import |
| B2 | 实现 B-D4-A 单一插件 Store、schema/migration；Memory domain、Candidate 乐观 revision、正式 MemoryRevision、source/relations、事务确认、index outbox、FTS5 Provider | Repository/Port/scope/crash tests 全绿；删除 FTS 可重建；无模型 Tool |
| B3 | 按 B-Prompt 复制/适配主 MemoryPolicy、selector 与 `/remember`；实现 `search_memory`、`read_memory`、`propose_memory`、deterministic Hint、去重与预算；按 B-D1-A 默认开启 hybrid selector | Prompt golden/行为 eval、Tool contract、安全错误、跨 project/actor、context snapshot/回放及 recall fixture 报告 |
| B4 | 按 B-Prompt 复制/适配 extract prompt；实现 ReviewSource、单次结构化 Worker、消息 cursor、主提议互斥、latest-window coalescing、trailing run、lease/retry/drain | Prompt golden/行为 eval、空结果、重复事件、崩溃恢复、预算耗尽、重启和 Candidate 审批 E2E |
| B5 | Gateway/WebUI：记忆中心、候选审批、对话卡、导入导出、复制迁移、设置/命令 | 桌面/移动端、键盘、CSRF/Origin、同路径项目隔离和历史回放 E2E |
| B6 | 中英文 eval、真实模型小规模回归、故障演练、性能/成本基线、文档与 THIRD_PARTY_NOTICES/provenance 更新 | B.2.12 全部门禁及 B-D1～B-D4 均已关闭，才可标记 B 完成 |

每批只引入该批需要的表、Port 和 UI；不得在 B0/B1 预建未来向量库、team scope、组织同步或通用工作流引擎。B0 与 B1 可以并行准备测试，但 B2 依赖 B1 冻结合同；B3/B4 依赖 B2；B5 只消费已冻结 Service DTO，不能反向驱动 Repository 形状。

#### B.2.11 产品决策结论与剩余占位

**[已决 B-D1-A] 默认使用 `hybrid` 召回。** 每个实质性用户回合启动一次非阻塞小模型 selector；首轮只使用本地 FTS Hint，selector 仅在后续 LLM iteration 已 ready 时注入经再次授权的有界正文。Selector 超时、失败或无结果时，本回合自然退化为 deterministic Hint + `search_memory/read_memory`，不得阻塞或重试主回答。设置、隐私说明、Run snapshot 和 B6 成本/质量报告均以 hybrid 为默认行为。

**[已决 B-D2-A] 提供三层显式关闭能力。** 产品同时提供项目级开关、Session `/memory on|off` 与单回合 `/no-memory <prompt>`。关闭范围内后端不执行 Hint、semantic prefetch、`search_memory/read_memory` 或 review；固定 instruction 只声明本回合关闭，Tool 执行端也必须 fail closed，不能只靠隐藏 schema。普通自然语言“这轮别用记忆”由主模型尽力遵循，但首版不增加前置意图分类器，也不承诺在进入模型前可靠识别。

**[已决 B-D3-A] 区分 `retire` 与 `purge`。** retire 保留正式 revision 审计但退出召回，可按产品权限恢复；purge 是二次确认的不可逆内容清除，删除正文、source、FTS 和产品管理的导出缓存，只保留不含内容的 tombstone 与审计 ID。UI/API 必须明确：SQLite 既有备份、用户已复制的导出和文件系统快照不保证即时抹除；恢复备份时必须重新应用 tombstone，防止被清除内容复活。

**[已决 B-D4-A] Memory 统一存放在插件应用数据区。** project 与 actor-private 事实统一使用 `app_data_root/plugins/memory/memory.sqlite`，以可信 `actor_id + project_id` 做 scope-first 强隔离；workspace 零写入，只维护一套 migration、连接池、备份、tombstone 和 FTS。目录复制、Git clone 不迁移记忆；跨项目复用与设备便携统一走显式、受权的 export/import。该结论与“Project 是逻辑身份、目录不是身份”的 P 阶段原则一致。

**阶段闭环判断（2026-08-25）：已审批完成。** B-D1～B-D4 和 B0～B5 的实现、权限、持久化、管理面与回归证据已关闭；B6 中原本作为阶段阻塞项的文档、provenance 和验收审查已随本次审批完成。真实模型质量与成本观测转为后续版本的持续发布验证，不再重开 Phase 9.1B；它们不得改变既定 `hybrid` 默认、来源授权、候选确认、purge 或 scope-first 隔离合同。

#### B.2.12 阶段完成门禁

- B-Prompt 表中所有运行时 Prompt 均由锁定 Claude source 的完整原文复制起步，具有 source/runtime hash、逐块 adaptation manifest、golden text、组合顺序测试和行为 eval；代码中不存在未登记的压缩/记忆长 Prompt 或“按意思重写”的平行版本；
- full/partial/up-to 压缩、压缩后续接、SessionWorkingSummary、主 MemoryPolicy、Review Worker、selector 与 `/remember` 均通过对应 fixture；任何偏离 Claude baseline 的 FleetOps 文案都有权限必要性或同集 A/B 收益证据；
- `ContextBudget` 按 Provider/模型的上下文窗口、最大输出预留与安全缓冲计算有效阈值；不会产生负阈值、无限重试或在每轮触发压缩；
- `ToolResultPruner` 在每次模型请求前运行；旧 ToolResult 正文被替换后仍保留 ToolCall、来源和审计记录，ToolCall/ToolResult 与同回复 thinking block 的协议原子性不被破坏，模型可通过受权 Tool 重读来源；
- `SessionContextSnapshot` 可仅由 Session/Run/Tool/Verification 事件重建；`SessionWorkingSummary` 仅由受限、异步 Worker 写入当前 Session，二者均绝不进入 MemoryRepository 或跨 Session 召回；
- 达到上下文安全预算或用户执行不带 focus 的 `/compact` 时，先验证并使用 `SessionWorkingSummary + 最近原文`；摘要不存在、边界无效、结果仍超预算或用户提供 focus 时回退九段式 LLM 压缩。两条路径均能恢复 Project Profile/Policy、计划、Tool/Skill/MCP 指令及受权的最近文件；
- Provider 返回 `prompt_too_long` 时，全量压缩按完整 API 回合裁剪并有限重试；普通请求的输入/输出窗口溢出能够下调最大输出重试；连续三次自动压缩失败会熔断本 Session 的自动压缩；
- 自动、手动、基于工作摘要和全量压缩均作为可展开的 `ContextCompaction` 事件持久化；历史中可查看触发、路径、token、保留/恢复材料和摘要，但不展示模型私有推理链；
- Memory plugin 可以独立启停；
- 每累计达到 `review_turn_interval`（默认 5）个主 Agent `run`，会创建或合并可追踪的周期性异步 Review Job，并在入队后将 `review_turn_count` 清零；自动/手动压缩和 `/remember` 仍是立即触发，不受该间隔限制，触发成功入队后同样清零。ReviewWindow 通常聚合这 5 个 run 自上次成功 cursor 以来的新增历史，但受预算和有界来源约束；同一 Session 不并发扫描，运行中只保留最新 pending 终点并至多补一次 trailing run；主 Agent 已成功 `propose_memory` 的窗口由后台明确跳过并推进 cursor，不重复提炼，并清零当前计数；
- Review Job 可以成功返回空 Candidate 列表；成功空结果推进消息 cursor，失败不推进；其输入边界、模型/Prompt 版本、token、耗时、结果数量和错误可审计；Worker 不阻塞主任务或压缩，关闭时按合同有界 drain 后取消并可在重启后重领；
- 未确认候选不会被 `search_memory` 召回；
- 模型只有 `propose_memory` 候选 Tool，没有创建正式记录、确认、编辑、删除、迁移或跨 scope 查询的 Tool；所有 Agent/Worker 自动结果均为可审计 Candidate，并由用户确认后写入正式 MemoryRecord；
- project-scoped 记录的跨 actor、跨 `project_id` 查询和 direct read 全部拒绝；actor-private 记录只允许同一 actor 读取，并能在该 actor 的两个项目中被正确召回；
- 模型不能通过 Tool 参数猜测或指定 actor、project、namespace、路径或跨项目 scope；同名、同路径但不同 `project_id` 的项目记忆绝不混入；
- 用户确认、修订、纠正和退役可在重启后恢复；
- 对话流持久化显示 MemoryHint、MemoryReview 完成（包括空结果）、Agent/Worker 候选、审批和保存事件；扫描中的 loading 状态不制造永久历史噪声，审批卡可完成确认或拒绝；
- “我的记忆”“项目记忆”“候选记忆”入口能展示来源、scope、revision 和状态；跨 scope 迁移创建新 revision，来源不可访问时不能完成迁移；Project Profile/Policy 与普通 MemoryRecord 分表、分权限、分生命周期；
- 删除检索索引后可仅从正式 MemoryRecord 重建；确认事务与 index outbox 原子，重复投递幂等；索引故障不会改变正式记录、revision 或候选状态；
- FTS5 trigram 的中英文 scope-first 查询通过固定 fixture；tokenizer 不可用时明确 degraded，不以无边界 LIKE 扫描替代；
- 模型可见内容只包含固定记忆策略、Tool schema、`SessionContextSnapshot`、模型主动获得的 ToolResult，以及经通用 `ContextContributor` 产生并持久化的有界 Hint/ready semantic attachment；不存在 Memory 专用的未快照 Prompt 注入、完整记忆常驻注入或阻塞首轮的每轮 LLM 预取；
- Contributor 每个 turn 只启动一次预取，后续 iteration 仅收集 ready 结果；按 memory/revision 去重并遵守单条、单轮、active context segment 总预算，Run 结束取消未完成任务；
- 原始文件、历史对话和 Tool 输出默认不复制进正式记忆或自动向量化；命中 `MemorySourceRef` 后的来源精读仍须通过 scope/权限校验；
- 记忆召回结果不会被表达为当前已验证事实；当前 Tool/Verification 观察与用户最新请求和记忆冲突时优先；
- `workspace_root`、Git root 或 worktree 相同的两个不同 `project_id` 不会共享 Candidate、Record、Revision、Hint 或 Retrieval namespace；UI 只能通过用户显式复制/迁移产生目标项目的新 revision；
- B 阶段不存在 team/organization scope、团队同步或同仓库自动共享；
- 主 Agent `MemoryPolicy`、Worker `MemoryReviewPolicy`、ContextContributor 与 Subscriber 的实现版本、hash、预算、附件和触发事件均可在 Run/Job 审计中追溯；
- B-D1-A、B-D2-A、B-D3-A、B-D4-A 已落实到配置、API、UI 文案和测试，Repository 不存在双实现分叉；

#### B.2.13 审批闭环记录（2026-08-25）

Phase 9.1B 已获批准闭环。交付包括 ContextBudget 与可恢复上下文、通用插件 Contributor/Subscriber 与 outbox、独立 SQLite Memory Store 及可重建索引、来源再授权和 verified experience 的通过事实约束、候选确认/修订/purge 生命周期、Hybrid Hint/selector、异步 Review、Memory Center 与可回放的对话活动。`propose_memory` 仅创建待确认候选，属于受来源授权和审计约束的内部应用状态变更；它不授予文件、Shell、远程服务或正式 MemoryRecord 的写权限。最终答案即使仅由 completion Tool 参数产生，也必须进入持久会话历史并通过产品事件显示，不能出现“已完成但无正文”。

## C. 开发独立 RAG 模块

### C.1 产品与架构约束

1. **RAG 管理版本化知识。** Runbook、架构文档、规范和复盘材料通过显式导入进入知识库，并与对话附件和 Skill reference 保持独立生命周期。
2. **回答必须可引用。** 每个检索结果绑定文档 ID、版本和片段位置；用户能够从回答或检索卡打开来源。
3. **知识不代表实时状态。** RAG 用于解释、规划和提出调查方向；当前环境结论仍由实时 Tool 和 Verification Fact 提供。
4. **检索合同稳定，技术实现可替换。** Agent 和 Tool 只依赖 KnowledgeSearchPort；关键词、向量、混合检索和重排属于 Provider。
5. **导入由用户显式发起。** Attachment 或 Skill reference 可以作为导入来源，但上传、选择或读取本身不会自动创建知识文档。
6. **事实与索引分离。** 文档及版本是事实源；Chunk、FTS、Embedding、向量和重排缓存是可重建投影。

### C.2 编码实施要求

#### C.2.1 模块结构

新增：

```text
fleetops/
  domain/knowledge.py
  application/ports/knowledge.py
  application/services/knowledge_service.py
  plugins/knowledge/
    module.py
    tools.py
  infrastructure/knowledge/
    repository.py
    parser_registry.py
    search_provider.py
```

`application/ports/knowledge.py` 定义：

- `KnowledgeRepository`：Document、DocumentVersion 和来源事实；
- `KnowledgeIngestionPort`：解析、规范化和确定性分段；
- `KnowledgeSearchPort`：显式接收 `ProjectAccessContext`，在 `project_id` 内搜索与按 citation 精读；
- `KnowledgeIndexPort`：按文档 revision 幂等更新、删除和重建派生索引。

Provider 返回统一 `RetrievalHit`，至少包含：

```text
document_id
version_id
bounded snippet
location
project_id
source time
trust state
match reasons
```

Provider 原始相似度、数据库 cursor、索引路径和内部分页参数不进入模型 Tool 输出。

#### C.2.2 导入与版本

KnowledgeService 负责：

```text
用户导入请求
  -> ProjectAccessContext 校验
  -> 读取受管来源
  -> parser 解析
  -> deterministic chunking
  -> 提交 DocumentVersion
  -> 更新派生索引
```

每个 DocumentVersion 保存内容 hash、parser version、chunker version、来源和生效时间。更新文档创建新版本，citation 始终绑定具体版本。

附件来源复用现有受管存储与解析能力：

- [`fleetops/infrastructure/attachments/service.py`](../../../fleetops/infrastructure/attachments/service.py)
- [`fleetops/infrastructure/attachments/resolver.py`](../../../fleetops/infrastructure/attachments/resolver.py)
- [`fleetops/infrastructure/attachments/nanobot_document_extractor.py`](../../../fleetops/infrastructure/attachments/nanobot_document_extractor.py)

KnowledgeDocument 获得独立保留和删除状态，不依赖原消息附件继续存在。

#### C.2.3 模型 Tool 与检索 Provider

Knowledge plugin 贡献：

| Tool | 合同 |
|---|---|
| `search_knowledge` | 只读、幂等，返回少量版本化命中与 citation |
| `read_knowledge` | 只读、幂等，读取指定 citation 的有界正文 |

首个 Provider 在 C 阶段实现文档中根据评测语料确定。Provider 必须同时满足：

- `project_id` 过滤在排名前执行；
- 查询文本按数据处理并参数化；
- 结果有字符、字节和 token 上限；
- 索引记录 source revision 和 generation；
- Provider 不可用时返回稳定、可观察的错误；
- 替换 Provider 不改变 Tool schema、KnowledgeService 或 Agent Loop。

混合检索采用独立候选 Provider 和统一融合层：

```text
Lexical Provider ----+
                     +--> Fusion/Rerank --> RetrievalHit
Semantic Provider ---+
```

Embedding 模型、维度、规范化方法和 chunker 版本属于索引 generation；generation 不同的向量不混合查询。

#### C.2.4 装配位置

- [`fleetops/bootstrap/application.py`](../../../fleetops/bootstrap/application.py)：通过 PluginCatalog 装配 Knowledge plugin；
- A 阶段 `PluginRegistry`：贡献 Tool、生命周期和版本快照；
- Web Gateway/WebUI：新增文档导入、更新、状态、删除、重建和来源查看入口；
- [`fleetops/agents/fleetops/context.py`](../../../fleetops/agents/fleetops/context.py)：继续统一限制 ToolResult 大小，不加入知识专用投影；
- [`fleetops/agents/fleetops/agent_loop.py`](../../../fleetops/agents/fleetops/agent_loop.py)：继续从冻结 ToolRegistry 获取 schema，不加入 RAG 专用流程。

#### C.2.5 DeepSeek Harness 参考

| 学习目标 | 参考源码 |
|---|---|
| 派生索引与事实源分离 | [SQLite Provider](../../../../deepseek-harness-master/packages/session-query/session-query-sqlite/src/index.ts)、[Schema Guard](../../../../deepseek-harness-master/packages/session-query/session-query-sqlite/src/schema.ts) |
| 查询规范化、参数化过滤和 bounded snippet | [Query](../../../../deepseek-harness-master/packages/session-query/session-query-sqlite/src/query.ts) |
| 索引 generation 与 opaque cursor | [Cursor](../../../../deepseek-harness-master/packages/session-query/session-query/src/cursor.ts)、[查询类型](../../../../deepseek-harness-master/packages/session-query/session-query/src/types.ts) |
| 模型只看到有界搜索与精读 | [Tool Operations](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/operations.ts)、[Presentation](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/presentation.ts) |

DeepSeek Harness 的 Session Query 提供全文检索工程模式。FleetOps Knowledge plugin 使用同类不变量实现文档知识检索，并根据 FleetOps 中英文知识语料独立确定 tokenizer、Embedding 和重排方案。

#### C.2.6 阶段完成门禁

- Knowledge plugin 可以独立启停，Memory plugin 无代码变化；
- 上传附件不会自动进入知识库；
- 文档更新后 citation 精确绑定版本，退役版本不会冒充当前版本；
- 删除整个索引后可从 DocumentVersion 重建；
- 跨 `project_id` 检索、猜测 ID 和 direct read 均不泄漏文档存在性；
- 固定评测集报告 Recall@K、MRR 或 nDCG@K、citation correctness、p95 延迟和 token 成本；
- 替换检索 Provider 后 Tool 合同、UI citation 和 Agent 行为保持兼容。
