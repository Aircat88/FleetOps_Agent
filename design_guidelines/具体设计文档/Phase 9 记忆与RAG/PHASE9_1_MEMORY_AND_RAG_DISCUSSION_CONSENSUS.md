# Phase 9.1：可插拔记忆与 RAG 三阶段开发指南

- 状态：架构基线
- 文档日期：2026-08-23
- FleetOps 基线：当前工作区源码与 Phase 8.3 完成状态
- DeepSeek Harness 参考：`D:\CodexWorkSpace\deepseek-harness-master`，版本 `0.1.1-rc.2`

## 总体目标

FleetOps 采用“项目实例 + 通用 Agent 基座 + 可插拔能力模块”的产品架构。项目实例是会话、项目级 Skill、记忆和知识的逻辑隔离边界；记忆与 RAG 分别作为独立能力接入，Agent 只消费当前 Run 已装配的 Tool，不感知能力内部的数据模型、存储、索引或检索技术。

先完成项目实例基线，再按三个阶段推进：

| 阶段 | 交付物 | 完成标志 |
|---|---|---|
| P | 项目实例基线 | 每个用户创建的项目都有独立 `project_id`；同路径项目的会话、Skill 与插件数据逻辑隔离 |
| A | 最小可插拔能力框架 | 一个仓库内受信模块可以独立装配 Service、Tool、生命周期和版本快照 |
| B | 记忆模块 | 记忆可独立安装、查询、生成候选并由用户确认，Agent 主循环保持通用 |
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
9. **模型指引是受限贡献。** 插件只能贡献短、固定、版本化的使用说明；运行数据通过 ToolResult 进入模型，不通过插件修改基础 System Prompt 或注入未记录的动态文本。
10. **生命周期必须事务化。** 插件构造阶段无 I/O；初始化按依赖顺序执行，失败时逆序回滚；关闭必须取消并排空后台工作，再逆序释放资源。应用在全部启用插件 ACTIVE 前不接收 Run。
11. **插件拥有独立数据边界。** 插件默认只写入 `app_data_root/plugins/<plugin_id>/`，通过窄 Port 读取 Session、Artifact、Credential 等核心事实，不持有其他插件的数据库连接或内部 Repository。
12. **当前安全域是受信进程内代码。** PluginModule 隔离依赖与生命周期，但不是恶意代码沙箱。未来仓库外第三方代码使用独立进程和受限 RPC Service Contract，不能把本接口当作安全边界。
13. **历史 Session 使用当前运行时。** Session 保留历史；每个新 Run 重新解析当前 Plugin/Tool 视图并持久化本次快照。旧 Run 仅用于审计，不锁定未来 Run，也不触发旧 ToolCall 重放。
14. **A 阶段只交付框架。** 本阶段使用合成 Provider/Consumer 验证插件闭环，不引入任何记忆、知识、Chunk、Embedding、向量库或检索实现。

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
  -> 汇总 Tool 与 ModelInstruction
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
- Provider 数据目录由 Host 解析并验证位于 `app_data_root/plugins/<plugin_id>/`；插件不接收用户 Home、仓库根或未解析相对路径作为存储根。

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

#### A.2.7 模型指引和可回放展示

`ModelInstruction` 只承载跨 Tool 的稳定使用规则，例如“先 search，再 read”。Registry：

- 要求 `instruction_id` 在 plugin 内唯一；
- 按 `(plugin_id, instruction_id)` 稳定排序；
- 每个 plugin 最多贡献 4 个 section，单 section 最多 4 KiB、合计最多 8 KiB，并继续计入现有 Context token 预算；
- 对文本计算 hash 并写入 Run snapshot；
- 要求 `tool_names` 非空且只能引用同一 plugin 贡献的 Tool；
- instruction 只能包含固定受信说明，不读取配置秘密、用户内容、数据库内容或当前时间；
- 仅在 plugin 及其相关 Tool 可见时加入模型固定上下文。

修改 [`fleetops/agents/fleetops/agent_loop.py`](../../../fleetops/agents/fleetops/agent_loop.py)，从 RuntimeBundle 的冻结 instructions 生成额外 SYSTEM message。Agent Loop 只遍历通用结构，不识别 plugin ID。每个 Run 的 `prompt_snapshot` 保存实际 instruction ID、hash 和完整固定文本，使模型所见插件指引可审计；动态检索结果继续通过 ToolResult 持久化，不使用 ModelInstruction。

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
  ]
}
```

快照规则：

- 使用稳定排序、UTF-8、紧凑 JSON 和明确 schema version；
- config fingerprint 来自已验证配置的 canonical JSON；
- Secret 通过 Credential reference 提供，快照只记录 reference ID/revision，不散列或序列化秘密值；
- 快照在 Run claim 前完成并与 RunSpec 校验；
- `RunRecord.toolset_snapshot_json` 扩展为 tools + plugins，不增加平行真相列；
- `RunRecord.prompt_snapshot_json` 保存本 Run 实际使用的 plugin instruction 文本与 hash；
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
| 模型体验 | 有界 instruction、Tool schema、结果预算、Artifact/citation |
| 展示 | 通用 presentation payload 或 generic fallback，无 Tool 名 UI 分支 |
| 安全 | 威胁边界、秘密处理、路径/data root、授权位置、日志脱敏 |
| 快照 | plugin、config、service、tool、instruction 版本与 hash |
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
| [`fleetops/bootstrap/runtime.py`](../../../fleetops/bootstrap/runtime.py) | 冻结 plugin/tool/instruction 视图并校验 RunSpec |
| [`fleetops/agent_runtime/run_context.py`](../../../fleetops/agent_runtime/run_context.py) | RunSpec 增加版本化 plugin snapshot |
| [`fleetops/agents/fleetops/run_service.py`](../../../fleetops/agents/fleetops/run_service.py) | claim 前构造快照，所有 Run 类型共用 builder |
| [`fleetops/agents/fleetops/agent_loop.py`](../../../fleetops/agents/fleetops/agent_loop.py) | 通用投影冻结 model instructions |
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

### B.1 产品与架构约束

1. **记忆服务跨 Session 保存经过治理的信息。** 记忆覆盖用户明确偏好、项目约定和历史事件经验，与 Session 消息和上下文压缩保持独立。
2. **正式记忆由用户控制。** Agent 可以创建候选；用户可以查看、编辑、确认、拒绝、纠正和退役；只有确认后的记录进入正式检索。
3. **历史经验只提供参考。** 记忆不证明当前机器或文件状态，不授予权限，不改变 Session Scope，也不替代当前 Tool 观察和 Verification Fact。
4. **来源与版本可追溯。** 每条正式记忆保存作用域、来源引用、确认人、确认时间和不可变修订历史。
5. **运维成功经验必须有验证依据。** 声称“已修复”或“已验证”的事件记忆引用通过的 Verification Fact 及关联 ToolCall/Evidence。
6. **模块独立交付。** 记忆模块只消费 P、A 阶段合同；关闭模块后，Agent、Project、Session、附件、Skill 和其他 Tool 正常工作。

### B.2 编码实施要求

#### B.2.1 模块结构

新增：

```text
fleetops/
  domain/memory.py
  application/ports/memory.py
  application/services/memory_service.py
  plugins/memory/
    module.py
    tools.py
  infrastructure/memory/
    repository.py
    search_provider.py
```

`application/ports/memory.py` 定义窄合同：

- `MemoryRepository`：候选、正式记录和 revision 的事实读写；
- `MemorySearchPort`：显式接收 `ProjectAccessContext`，按 record scope 查询并按 ID 精读；
- `MemorySourceResolver`：验证 Message、ToolCall、Artifact 和 Verification Fact 引用。

具体数据库与索引实现位于 `infrastructure/memory/`，不得进入 Tool 或 Agent 代码。

#### B.2.2 领域不变量

领域模型至少区分：

```text
MemoryCandidate: pending | confirmed | rejected | expired
MemoryRecord:    active | contradicted | superseded | retired
MemoryRevision:  immutable content + scope + source refs
```

`MemoryService` 是正式写入的唯一入口，确认操作绑定：

```text
authenticated actor
+ ProjectAccessContext
+ candidate_id
+ expected_revision
+ content_hash
+ confirmed scope kind
```

用户偏好必须引用明确的用户表达；事件成功记忆必须引用 `VerificationDisposition.PASSED`。并发 revision 或内容 hash 不一致时确认失败。

#### B.2.3 模型 Tool 与用户入口

Memory plugin 贡献三个 Tool：

| Tool | 合同 |
|---|---|
| `search_memory` | 只读、幂等，返回少量摘要、scope、状态、时间和 citation |
| `read_memory` | 只读、幂等，按 memory ID/revision 返回有界正式内容 |
| `draft_memory_candidate` | 写入待确认候选，返回结构化预览和 candidate ID |

`search_memory` 和 `read_memory` 声明 `target_kind=NONE`。
`draft_memory_candidate` 如实声明写效果、独占执行和持久化 read-back verification；它只创建候选。

确认、编辑、拒绝、纠正和退役由认证 Web API/UI 调用 `MemoryService`，不作为模型 Tool。候选卡直接渲染结构化结果，不解析 Agent 自然语言提取字段。

#### B.2.4 装配位置

- [`fleetops/bootstrap/application.py`](../../../fleetops/bootstrap/application.py)：通过 PluginCatalog 装配 Memory Provider、MemoryService 和 MemoryPluginModule；
- [`fleetops/agents/fleetops/run_service.py`](../../../fleetops/agents/fleetops/run_service.py)：保持通用，只持久化 plugin/toolset snapshot；
- [`fleetops/tools/core/runtime.py`](../../../fleetops/tools/core/runtime.py)：继续治理候选创建，不加入 memory 专用分支；
- [`fleetops/application/services/verification_service.py`](../../../fleetops/application/services/verification_service.py)：作为已验证事件记忆的权威依据；
- Web Gateway 与 WebUI：新增候选查询、编辑、确认、拒绝、纠正和退役入口。

Memory 数据访问不加入现有 `SessionStore` Protocol。SessionStore 只提供被引用的 Session 与 Project 事实；MemoryRepository 独立负责跨 Session 记忆。项目记录以 `project_id` 隔离；actor-private 记录只能由同一 actor 读取。

#### B.2.5 DeepSeek Harness 参考

| 学习目标 | 参考源码 |
|---|---|
| Service 与 Provider 分离 | [SessionQuery Definition](../../../../deepseek-harness-master/packages/session-query/session-query/src/index.ts)、[查询类型](../../../../deepseek-harness-master/packages/session-query/session-query/src/types.ts) |
| 查询与精读分离 | [Tool Session Query](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/index.ts)、[Operations](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/operations.ts) |
| 读取前完成 scope 授权 | [Workspace Access](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/workspace-access.ts) |
| 内部错误映射为模型安全错误 | [Service Boundary](../../../../deepseek-harness-master/packages/session-query/tool-session-query/src/service-boundary.ts) |
| 只把真实用户来源识别为用户动作 | [Skill 用户手势识别](../../../../deepseek-harness-master/packages/skill/tool-skill/src/index.ts) |

#### B.2.6 阶段完成门禁

- Memory plugin 可以独立启停；
- 未确认候选不会被 `search_memory` 召回；
- project-scoped 记录的跨 actor、跨 `project_id` 查询和 direct read 全部拒绝；actor-private 记录只允许同一 actor 读取；
- 用户确认、修订、纠正和退役可在重启后恢复；
- 删除检索索引后可从正式 MemoryRecord 重建；
- 记忆召回结果不会被表达为当前已验证事实。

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
