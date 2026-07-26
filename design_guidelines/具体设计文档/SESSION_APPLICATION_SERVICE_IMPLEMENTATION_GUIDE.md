# FleetOps Session 应用服务实施指南

> 状态：Phase 2.5 已实现并完成验收，本文作为 Session v1 实施基线
> 所属阶段：Phase 2.5，位于 Phase 2 代码替换与 Phase 3 受控执行闭环之间  
> 本文范围：当前进程内的会话连续性与跨 Run 协调  
> 明确不在本文范围：持久化 Checkpoint、跨进程恢复、长期 Session、长期记忆

## 1. 决策摘要

当前代码已经满足“Agent 是无会话状态的执行器”：`FleetOpsAgent` 只持有长期稳定依赖，一次请求的数据位于 `FleetOpsAgentState` 和 `RunContext`。

Agent 上方已经建立正式的 `FleetOpsSessionService`，负责保存上一轮 State、接收用户补充、创建下一次 RunContext，并把多个 Run 组织成同一段连续交互。

Phase 2.5 已实现一个**仅内存、单进程、非持久化的 Session v1**：

1. Session 由独立服务持有，不能放进 `FleetOpsAgent.self`；
2. Session 保存当前 `FleetOpsAgentState` 和运行关联信息；
3. 每次用户消息仍创建新的 `RunContext` 和 `run_id`；
4. `needs_user_input` 结束当前 Run，但不结束 Session；
5. 用户补充通过 SessionService 调用 `FleetOpsAgent.continue_turn()`；
6. SessionService 不进行推理、不调用 Handler、不绕过 ToolRuntime；
7. Session v1 不写磁盘，进程重启后会话丢失；
8. 持久化 `SessionStore`、Checkpoint、审批恢复和跨进程 resume 继续留在 MVP 后增强。

该改动用于补齐 Phase 2 的产品接口闭环，并为 Phase 3 的“在当前会话中等待审批”提供承载层；它不是提前实现长期记忆或工作流持久化。

产品经理已确认并由开发侧完成技术定案：

1. Session v1 定义为聊天交互容器，不是并行多任务容器；
2. Agent 给出最终答案后 Session 保持 `OPEN`，允许继续追问；
3. 正式 `ask` 接口返回包含 `session_id`、`revision`、`run_id`、Session 状态和 `FleetOpsResponse` 的包装响应；
4. 内存 Session 默认空闲 30 分钟后过期；
5. Phase 2.5 必须建立 `session_id → run_id` 审计关联；
6. 接受 v1 在进程退出、CLI 退出或应用重启后丢失 Session；
7. 独立 `task_id` 推迟到并行任务或明确的任务级治理需求出现时；
8. `FAILED` Session 只允许查询和关闭，不在原 State 上原地重试；需要继续时新建 Session。

## 2. 产品经理视角：Session 是什么

可以把 FleetOps 系统理解成一次专家会诊：

- **Agent** 是专家本人：掌握稳定的方法、工具清单和工作流程，但不会把某个用户的病历记在自己身上；
- **State** 是本次会诊的病历：用户问题、模型消息、用户补充、能力结果和 Evidence 引用；
- **RunContext** 是专家一次坐诊的执行控制单：本次 `run_id`、预算、取消信号、模型和工具版本快照；
- **Run** 是专家从收到一条用户消息开始，到给出回答、请求补充或失败为止的一次执行；
- **Session** 是负责保管病历、安排下一次坐诊、核对患者身份并把多次坐诊串起来的服务台。

Session 不比 Agent 更聪明。它不判断服务器是否健康，也不决定调用哪个 Tool。它只负责“连续性”和“归属关系”。

## 3. Session 对应到产品功能负责什么

Session v1 负责以下用户可感知功能：

### 3.1 追问后继续

当 Agent 返回：

```text
needs_user_input: "请确认要检查哪个环境？"
```

Session 保存当时的 State。用户回答“demo”后，Session 将补充信息追加到原 State，并让 Agent 重新进入 `ReasonNode`，而不是重新创建一段失去上下文的新对话。

### 3.2 为一次连续交互分配稳定 ID

一次 Session 获得稳定的 `session_id`。该 ID 在多次 Run 之间不变：

```text
session_id = s-123

Run 1：用户提出问题
Run 2：用户回答 Agent 的追问
Run 3：用户继续追问最终结论
```

每个 Run 仍拥有独立 `run_id`。Session 不取代 Run，而是把多个 Run 关联起来。

### 3.3 防止不同用户或并发请求串线

Session 必须绑定：

- `actor_id`；
- `environment_id`；
- `agent_id` 和版本快照；
- 当前 State；
- 当前 revision。

其他用户不能仅凭猜到 `session_id` 就继续该会话。同一 Session 的两个过期或重复提交不能同时修改 State。

### 3.4 为 UI、CLI 和未来 API 提供统一续接接口

CLI 不再自行保存局部 `state`。CLI、Web UI 和未来 HTTP API 都调用同一套 SessionService：

```text
start_session()
submit_message()
get_session()
close_session()
```

这样“追问后继续”不再只在 `fleetops chat` 的本地 while 循环中成立。

### 3.5 为 Phase 3 当前会话审批提供容器

Phase 3 可以在相同 Session 中增加：

- `awaiting_approval` 状态；
- 当前 ActionPlan 引用和哈希；
- 用户批准或拒绝事件；
- 审批后的新 Run。

Session 只保管审批交互状态；ActionPlan 校验、TTL、目标和参数一致性仍属于治理与执行层。

## 4. Session 不负责什么

必须避免把 Session 变成新的“巨型状态中心”。Session v1 不负责：

1. LLM 推理或能力选择；
2. 直接调用 Tool Handler、SSH 或 Inventory；
3. 权限和策略判断；
4. 保存原始 Tool 输出；原始事实继续进入 EvidenceStore；
5. 长期记忆和历史事故知识；
6. RAG 检索；
7. Workflow 节点执行；
8. 在进程重启后恢复运行；
9. 保存正在执行节点的 Checkpoint；
10. 把用户 State 存入 `FleetOpsAgent` 实例。

## 5. Session、State、Run、Task、Memory 的区别

| 概念 | 当前含义 | 生命周期 | v1 是否实现 |
|---|---|---|---|
| Session | 一段连续的用户交互容器 | 多个用户消息和多个 Run | 是，仅内存 |
| State | Agent 当前任务事实源 | 随 Session 中的交互演进 | 已有 |
| Run | 一次 Runtime 执行 | 一条用户输入到回答/追问/失败 | 已有 |
| RunContext | 单个 Run 的预算、取消、事件和快照 | 单个 Run | 已有 |
| Task | 一个从问题到解决的产品目标 | 可跨多个 Run | v1 不单独建模 |
| Checkpoint | 中断后恢复节点和执行现场 | 可跨进程 | 暂不实现 |
| Memory | 已验证且可长期复用的历史知识 | 跨 Session | 暂不实现 |

### 5.1 为什么 v1 不同时增加 task_id

Phase 2 的直接缺口是会话续接，而不是多任务调度。当前 State 也没有并行任务结构。

Session v1 允许一个 Session 中只有一个活动交互链；Agent 给出回答后，Session 可以继续接收用户追问，但不支持在同一 Session 中并行执行多个任务。因此暂不引入独立 `task_id`，避免形成没有真实用途的第二套标识。

当出现以下真实需求时再增加 `task_id`：

- 同一聊天窗口同时运行多个长任务；
- 一个任务后台执行，用户同时发起另一个任务；
- ActionPlan、审批和评测必须绑定独立任务；
- Session 中需要任务列表、取消单个任务或任务级预算。

在增加 `task_id` 前，Phase 3 的 ActionPlan 可以绑定 `session_id + source_run_id + plan_hash`。

## 6. 当前代码现状与缺口

### 6.1 已有能力

当前代码已经具备：

- `FleetOpsAgent.run(request, context)`；
- `FleetOpsAgent.continue_turn(previous_state, user_input, new_context)`；
- 不可变 `FleetOpsAgentState`；
- 每个 Run 独立的 `RunContext`；
- `needs_user_input` 结构化响应；
- Agent 并发状态隔离测试；
- Run、Tool、Evidence 和 Audit 的基础设施。

### 6.2 当前临时实现

`fleetops chat` 在 CLI 局部变量中保存：

```python
state: FleetOpsAgentState | None = None
```

这个变量临时承担了 Session 的一部分职责，但没有 ID、身份绑定、并发控制、过期、查询或通用接口。

### 6.3 当前产品缺口

`fleetops ask` 只返回 `FleetOpsResponse`，不返回完整 State 或 continuation token。若结果为 `needs_user_input`，调用方无法通过正式接口继续。

当前还无法回答：

- 这条用户补充属于哪一个历史 State？
- 多个 Run 是否属于同一连续交互？
- 同一用户重复点击提交时应接受哪一个？
- 进程内同时存在多个 Session 时如何隔离？
- UI 应携带什么 ID 和 revision 继续？

## 7. 确定的系统位置与依赖方向

SessionService 位于接口层和 FleetOpsAgent 之间：

```mermaid
flowchart TD
    UI["CLI / Web / API"] --> SS["FleetOpsSessionService"]
    SS --> REPO["SessionRepository"]
    SS --> AGENT["FleetOpsAgent"]
    SS --> CTX["RunContext Factory"]
    AGENT --> RT["AgentRuntime"]
    RT --> WF["WorkflowRunner"]
    RT --> TR["InvokeToolNode / ToolRuntime"]
```

禁止以下反向依赖：

- `agent_runtime` 不得导入 Session；
- `FleetOpsAgent` 不得保存 SessionService；
- Node 不得读取 SessionRepository；
- ToolRuntime 不得负责会话续接或直接修改 Agent State；
- Infrastructure 不得调用 Agent；
- SessionService 不得直接调用 Tool Handler。

## 8. 确定的目录与文件变更

在不破坏现有依赖规则的前提下，实施时增加：

```text
fleetops/
├── application/
│   └── ports/
│       └── session_repository.py
├── agents/
│   └── fleetops/
│       ├── session_schemas.py
│       └── session_service.py
├── infrastructure/
│   └── session/
│       ├── __init__.py
│       └── in_memory.py
├── bootstrap/
│   └── application.py              # 装配 SessionService
└── interfaces/
    └── cli.py                      # 改为调用 SessionService

tests/
├── unit/
│   └── sessions/
│       ├── test_session_service.py
│       └── test_in_memory_repository.py
└── contract/
    └── test_architecture_boundaries.py
```

`session_repository.py` 只定义通用记录和 Repository Protocol，不得导入 `fleetops.agents`。FleetOps 特定的状态映射和响应映射放在 `agents/fleetops/session_service.py`。

## 9. Session v1 数据合同

### 9.1 SessionStatus

状态定义：

```python
class SessionStatus(StrEnum):
    OPEN = "open"
    RUNNING = "running"
    AWAITING_USER_INPUT = "awaiting_user_input"
    FAILED = "failed"
    CLOSED = "closed"
    EXPIRED = "expired"
```

语义：

- `OPEN`：可接受新的用户消息；上一 Run 已给出答案或可继续交互；
- `RUNNING`：正在执行一个 Run，不接受并发修改；
- `AWAITING_USER_INPUT`：Agent 明确请求用户补充；
- `FAILED`：Session 协调或 Runtime 出现不可恢复错误，需要新建 Session 或人工处理；
- `CLOSED`：用户或系统主动关闭；
- `EXPIRED`：超过内存 Session 空闲期限。

### 9.2 SessionRecord

使用不可变记录：

```python
@dataclass(frozen=True, slots=True)
class SessionRecord(Generic[StateT]):
    session_id: str
    actor_id: str
    environment_id: str
    agent_id: str
    agent_version: str
    workflow_id: str
    workflow_version: str
    prompt_version: str
    model_id: str
    tool_names: tuple[str, ...]
    policy_version: str
    state: StateT | None
    status: SessionStatus
    revision: int
    run_ids: tuple[str, ...]
    created_at: datetime
    updated_at: datetime
    expires_at: datetime
    usage: SessionUsage
```

其中 Session 级只读汇总定义为：

```python
@dataclass(frozen=True, slots=True)
class SessionUsage:
    total_runs: int = 0
    total_llm_calls: int = 0
    total_tool_calls: int = 0
    total_tokens: int = 0
```

约束：

1. `session_id` 由服务端生成，不接受用户指定；
2. `revision` 从 1 开始，每次成功写入递增；
3. Session 创建后不能更换 actor、environment 或 Agent 快照；
4. `run_ids` 按时间顺序追加且不得重复；
5. `state=None` 只允许出现在首个 Run 尚未完成的临时状态；
6. State 不直接返回给普通客户端；
7. `expires_at` 使用 UTC aware datetime；
8. v1 的 State 是内存对象，不承诺序列化兼容性。
9. `SessionUsage` 各字段不得为负，并且只根据已完成 Run 的 `RunOutcome.budget` 累加，失败的重复提交不得计入。

### 9.3 SessionTurnResult

对 CLI/UI/API 返回：

```python
class SessionTurnResult(BaseModel):
    session_id: str
    revision: int
    run_id: str
    session_status: SessionStatus
    response: FleetOpsResponse
```

客户端必须保存 `session_id` 和 `revision`。客户端不能得到或篡改内部 `FleetOpsAgentState`。

## 10. Repository 合同

Repository Protocol：

```python
class SessionRepository(Protocol[StateT]):
    async def create(self, record: SessionRecord[StateT]) -> None: ...

    async def get(self, session_id: str) -> SessionRecord[StateT] | None: ...

    async def compare_and_set(
        self,
        record: SessionRecord[StateT],
        *,
        expected_revision: int,
    ) -> bool: ...

    async def delete(self, session_id: str) -> None: ...
```

### 10.1 为什么需要 compare_and_set

假设浏览器重复提交两次同一个回答，两个请求都携带 `revision=3`：

- 第一个请求成功，将 revision 更新为 4；
- 第二个请求发现当前 revision 已经是 4，返回 `stale_session_revision`；
- 第二个请求不能再次调用 Agent 或重复执行 Tool。

这比仅依赖进程锁更能表达客户端过期和重复提交。

### 10.2 InMemorySessionRepository

Phase 2.5 只实现内存 Repository：

- 使用 `dict[str, SessionRecord]`；
- 使用 `asyncio.Lock` 保护创建和 CAS；
- 使用每 Session 锁或统一 CAS 防止并发覆盖；
- 通过读取时检查 `expires_at` 实现惰性过期；
- 不启动额外后台清理任务作为 Phase 2 完成条件。

明确限制：

- 进程退出后数据丢失；
- 多进程之间不共享；
- 不支持滚动部署恢复；
- 不支持等待审批期间重启恢复。

## 11. FleetOpsSessionService 接口

正式接口：

```python
class FleetOpsSessionService:
    async def start_session(
        self,
        *,
        query: str,
        environment_id: str,
        actor_id: str,
    ) -> SessionTurnResult: ...

    async def submit_message(
        self,
        *,
        session_id: str,
        user_input: str,
        actor_id: str,
        expected_revision: int,
    ) -> SessionTurnResult: ...

    async def get_session(
        self,
        *,
        session_id: str,
        actor_id: str,
    ) -> SessionMetadata: ...

    async def close_session(
        self,
        *,
        session_id: str,
        actor_id: str,
        expected_revision: int,
    ) -> None: ...
```

v1 不对外暴露：

```text
save_session(raw_state)
load_session(raw_state)
resume_session(checkpoint)
```

这些名称暗示客户端可以读写内部 State 或系统具备持久化恢复能力，当前都不成立。对用户补充的正确接口是 `submit_message()`。

## 12. start_session 详细流程

```mermaid
sequenceDiagram
    participant C as Client
    participant S as SessionService
    participant R as SessionRepository
    participant A as FleetOpsAgent
    participant RT as Runtime

    C->>S: start_session(query, environment, actor)
    S->>S: 生成 session_id 和初始 revision
    S->>R: create(status=RUNNING)
    S->>S: 创建新的 RunContext
    S->>A: run(FleetOpsRequest, RunContext)
    A->>RT: run_workflow(...)
    RT-->>A: RunOutcome + State
    A-->>S: RunOutcome
    S->>S: 映射 SessionStatus
    S->>R: compare_and_set(State, run_id, revision)
    S-->>C: SessionTurnResult
```

具体规则：

1. 校验 query、actor 和 environment；
2. 生成不可预测的 `session_id`；
3. 固定本 Session 的 Agent、Workflow、模型、Tool、Prompt 和 Policy 快照；
4. 创建 `RUNNING` 记录；
5. 创建独立 RunContext；
6. 调用 `FleetOpsAgent.run()`；
7. 保存 `outcome.state`；
8. 追加 `run_id`；
9. 累加 SessionUsage；
10. 根据产品响应更新 SessionStatus；
11. 返回 session_id、revision、run_id 和 FleetOpsResponse。

## 13. submit_message 详细流程

1. 读取 Session；
2. Session 不存在时返回 `session_not_found`；
3. 校验 actor 与 Session 绑定一致；
4. 校验 Session 未关闭或过期；
5. 校验 `expected_revision`；
6. 校验当前不处于另一个 `RUNNING` 更新；
7. 使用 CAS 将状态切换为 `RUNNING`；
8. 创建新的 RunContext 和 run_id；
9. 调用：

   ```python
   agent.continue_turn(previous_state, user_input, new_context)
   ```

10. 保存新的 State；
11. 追加 run_id；
12. 累加 SessionUsage；
13. 根据结果更新 SessionStatus；
14. revision 再次递增；
15. 返回 SessionTurnResult。

用户补充必须先进入 State，再由 `ReasonNode` 构造下一轮模型请求。SessionService 不能把用户文本直接拼入系统 Prompt。

## 14. 响应到 SessionStatus 的映射

| Run/Response 结果 | SessionStatus | 是否允许继续提交 |
|---|---|---|
| `answered` | `OPEN` | 是 |
| `needs_user_input` | `AWAITING_USER_INPUT` | 是 |
| `unable_to_complete` | `OPEN` | 是，用户可以补充或换问法 |
| Runtime `budget_exceeded` | `FAILED` | 否，v1 新建 Session |
| Runtime `failed` 且无产品响应 | `FAILED` | 否 |
| 用户关闭 | `CLOSED` | 否 |
| 空闲过期 | `EXPIRED` | 否 |

Session `OPEN` 不表示服务器健康，也不表示所有任务已经解决，只表示会话服务可以安全接受下一条消息。

## 15. RunContext 和预算语义

Session v1 维持当前实现：每一条用户消息创建一个新的 RunContext。

因此：

- 每个 Run 有独立 step、LLM、Tool、token 和 wall-clock 预算；
- Session 保存 Run 列表，但不把多个 Run 的 BudgetTracker 合并；
- 用户等待时间不消耗 Runtime wall-clock；
- `continue_turn` 不是恢复旧协程，而是从已有 State 开启新 Run。

SessionRecord 必须维护以下只读汇总：

```text
total_runs
total_llm_calls
total_tool_calls
total_tokens
```

该汇总用于观测和产品限额，不替代每个 RunContext 的强制预算。若未来要求“整个 Session 最多调用 30 次 Tool”，再增加独立 SessionBudget，不复用可变的旧 BudgetTracker。

## 16. 审计与可观测性

当前 ToolAudit 和 RunAudit 以 `run_id` 为主键。增加 Session 后，应能从 session_id 找到其所有 run_id。

采用独立的 Session 关联审计记录，不把 Session 逻辑塞进 Runtime Event：

```python
class SessionRunAuditRecord(BaseModel):
    event: Literal["session_run"]
    occurred_at: datetime
    session_id: str
    run_id: str
    actor_id: str
    environment_id: str
    revision: int
    session_status: SessionStatus
    response_status: str | None
    error_code: str | None
```

通过该记录可以执行：

```text
session_id
→ session_run 记录
→ run_id
→ RunAudit / ToolAudit / Evidence
```

Session 生命周期至少记录：

- session_created；
- session_run；
- session_closed；
- session_expired；
- stale_revision_rejected；
- actor_mismatch_rejected。

审计记录不得包含完整聊天内容、Tool 原始输出或秘密。

## 17. 安全要求

1. Session ID 使用服务端生成的高熵随机值；
2. 所有读写操作同时校验 session_id 和 actor_id；
3. environment_id 在 Session 创建后不可更换；
4. 不允许客户端上传序列化 FleetOpsAgentState；
5. 不允许客户端覆盖 Agent/Workflow/Tool/Policy 快照；
6. revision 不匹配必须在调用 LLM 和 Tool 之前拒绝；
7. SessionService 不记录 API Key、SSH 密钥或完整 Tool 原始输出；
8. Evidence 仍使用引用，不复制进 Session 仓库；
9. Session 关闭或过期后不能通过 `submit_message` 隐式恢复；
10. Phase 3 的审批必须绑定 plan_hash、精确写命令、目标、工作目录、顺序、超时、工具/解析器/Policy 版本和 TTL，不能只凭 session_id 放行写操作。

## 18. CLI 和未来 API 改造

### 18.1 chat

当前：

```text
CLI 局部变量保存 State
→ 直接调用 agent.run/continue_turn
```

改造后：

```text
第一条消息 → start_session
后续消息 → submit_message(session_id, revision)
退出 → close_session
```

CLI 不再拥有 `FleetOpsAgentState`。

### 18.2 ask

正式 `ask` 接口必须返回可续接的 SessionTurnResult，输出至少包含：

```json
{
  "session_id": "...",
  "revision": 2,
  "run_id": "...",
  "session_status": "awaiting_user_input",
  "response": {
    "status": "needs_user_input"
  }
}
```

这样未来 API 调用方可以拿 session_id 继续，而不是在 Agent 追问时丢失上下文。

为减少现有调用方迁移风险，可以暂时保留 `run_request() -> FleetOpsResponse` 作为明确标注的 one-shot convenience API；CLI 的 `fleetops ask` 和后续正式 API 必须使用返回 `SessionTurnResult` 的入口。旧 convenience API 遇到 `needs_user_input` 时不承诺续接能力，不能作为正式产品接口。

## 19. Bootstrap 改造

`FleetOpsApplication` 增加稳定依赖：

```python
@dataclass(frozen=True, slots=True)
class FleetOpsApplication:
    runtime: RuntimeBundle
    agent: FleetOpsAgent
    sessions: FleetOpsSessionService
    ...
```

Bootstrap 负责：

1. 构建现有 Runtime、Agent、Audit、Evidence 和 EventSink；
2. 构建 `InMemorySessionRepository`；
3. 构建 FleetOpsSessionService；
4. 向 SessionService 注入 RunContext factory；
5. 将 SessionService 暴露给 CLI/API。

SessionService 不应自行读取 `.env` 或创建 OpenAI/SSH 客户端。

## 20. 对 Agent 和 Runtime 的影响

### 20.1 AgentRuntime

不得为 Session 修改以下 Runtime 职责：

- WorkflowRunner 不感知 Session；
- AgentRuntime 不保存 Session；
- NodeContext 不查询 Session；
- RunContext 继续保持每 Run 独立。

### 20.2 FleetOpsAgent

不得增加任何会话字段。

可保留当前：

```text
run()
continue_turn()
```

SessionService 负责决定何时调用哪个方法。

### 20.3 FleetOpsAgentState

Phase 2.5 不要求为 Session 增加 `session_id` 字段。session_id 是应用协调元数据，不是模型需要推理的任务事实。

SessionRepository 以 SessionRecord 包裹 State，避免让模型看到或修改会话控制标识。

## 21. 错误合同

采用以下稳定错误码：

| 错误码 | 含义 | 是否调用 Agent |
|---|---|---|
| `session_not_found` | Session 不存在 | 否 |
| `session_actor_mismatch` | actor 不匹配 | 否 |
| `session_environment_mismatch` | environment 不匹配 | 否 |
| `stale_session_revision` | 客户端 revision 过期 | 否 |
| `session_busy` | 已有 Run 正在执行 | 否 |
| `session_closed` | Session 已关闭 | 否 |
| `session_expired` | Session 已过期 | 否 |
| `session_state_missing` | 内部 State 缺失 | 否 |
| `session_run_failed` | Runtime 无法产生可用响应 | 已调用 |

错误信息不得包含 State、Prompt、工具参数或内部异常文本。

## 22. 测试计划

### 22.1 SessionService 单元测试

必须覆盖：

1. 直接回答创建 Session，结果状态为 OPEN；
2. Agent 追问后状态为 AWAITING_USER_INPUT；
3. 用户补充调用 `continue_turn`，消息进入原 State；
4. 两次 Run 的 run_id 不同，session_id 相同；
5. Evidence 和 ToolObservation 在继续时保留；
6. actor 不匹配在 LLM 调用前拒绝；
7. revision 过期在 LLM 调用前拒绝；
8. Session 关闭后不能继续；
9. Session 过期后不能继续；
10. Runtime 失败时 Session 进入 FAILED；
11. 两个 Session 的 State、预算和消息不串线；
12. 同一 Session 的并发提交不会重复调用 Tool。

### 22.2 Repository 单元测试

必须覆盖：

- 重复 session_id 创建失败；
- get 不返回可变内部引用；
- CAS revision 正确；
- CAS 失败不覆盖记录；
- 过期判断使用 UTC；
- delete 只删除指定 Session。

### 22.3 端到端测试

至少增加以下场景：

```text
用户：检查一个服务
Agent：需要哪个服务？
用户：order-service
Agent：调用 Inventory/Linux 能力
Agent：形成答案
```

验收：

- 全流程使用一个 session_id；
- 至少两个 run_id；
- 用户补充进入 State 后才回到 Reason；
- 所有模型 Tool 仍经过 ToolRuntime；
- ToolAudit/Evidence 按 run_id 可追踪；
- SessionRunAudit 能把 run_id 关联回 session_id。

### 22.4 架构合同测试

增加或保持：

- `agent_runtime` 不导入 SessionService；
- `application` 不导入产品 Agent；
- FleetOpsAgent 不包含 `state`、`messages`、`session_id` 等实例字段；
- SessionService 不导入 SSH Adapter 或具体 Tool Handler；
- CLI 不再直接保存 FleetOpsAgentState。

## 23. 分步实施顺序

### Step 1：定义合同

- SessionStatus；
- SessionRecord；
- SessionTurnResult；
- SessionRepository Protocol；
- 稳定错误类型和错误码。

验证：纯类型和校验单元测试通过。

### Step 2：实现内存 Repository

- create/get/CAS/delete；
- revision；
- UTC 过期；
- 并发保护。

验证：Repository 单元测试通过。

### Step 3：实现 FleetOpsSessionService

- start_session；
- submit_message；
- get_session；
- close_session；
- 状态映射；
- actor、revision 和快照校验。

验证：FakeLLM 下的追问续接和并发测试通过。

### Step 4：接入 Bootstrap

- FleetOpsApplication 暴露 SessionService；
- 注入 Runtime、Agent、Repository、Context factory 和 Audit；
- 保持 AgentRuntime 无改动。

验证：Agent、ToolRuntime 和 Session 合同测试继续通过。

### Step 5：改造 CLI

- chat 使用 SessionService；
- ask 返回统一的可续接 `SessionTurnResult`；
- 删除 CLI 自行保存 FleetOpsAgentState 的职责。

验证：CLI 追问续接测试通过。

### Step 6：增加 Session 审计关联

- session_created；
- session_run；
- session_closed/expired；
- session_id 到 run_id 的关联。

验证：不记录敏感内容，且可以从 session_id 找到全部 RunAudit。

### Step 7：回归与真实环境验收

- 全量单元和合同测试；
- Docker SSH 场景；
- 真实模型追问场景；
- 并发 Session 场景；
- 重复提交和过期 revision 场景。

## 24. Phase 2.5 完成定义

满足以下条件才可称 Session v1 完成：

1. CLI 不再自行持有 Agent State；
2. `ask` 或正式 API 返回可续接的 session_id 和 revision；
3. `needs_user_input` 后可以通过 SessionService 提交用户补充；
4. 用户补充先进入 State，再回到 ReasonNode；
5. 一个 Session 的多个 Run 可审计关联；
6. 同一 Session 的重复和并发提交不会造成 Tool 重复执行；
7. actor 和 environment 不能在 Session 中被替换；
8. Agent 仍然无会话状态；
9. AgentRuntime 不依赖 Session；
10. 全量既有回归测试继续通过；
11. 新增 Session 单元、合同和端到端测试通过；
12. 文档明确声明进程重启后 Session 丢失。

## 25. Phase 3 如何复用 Session v1

Phase 3 不应另建第二套审批会话循环。应在 Session v1 上扩展：

```text
Reason
→ 模型通过通用受控执行 Tool 提交精确写命令计划
→ ToolRuntime 返回 ActionPlan + AWAIT_APPROVAL
→ Session 状态 awaiting_approval
→ 当前 Run 结束
→ 用户通过 Session 提交 approve/deny
→ 新 Run 校验 plan_hash、TTL、目标、精确命令、目录、顺序和版本
→ canary 执行
→ 恢复验证
→ 结果回到 State 和 Reason
```

新增状态和数据必须位于 SessionRecord 或 FleetOps State 的适当边界：

- Session 保存“正在等待哪一次用户交互”；
- State 保存 ActionPlan、批准/拒绝结果和验证事实；
- Policy/ToolRuntime 校验审批是否有效；
- Executor 执行；
- Evidence 保存写前、写后和验证结果。

## 26. MVP 后持久化演进

只有进入持久化恢复阶段后，才把 InMemorySessionRepository 替换为持久化实现。

届时需要新增：

- CheckpointEnvelope；
- Run Journal；
- State 序列化版本；
- Tool Schema Hash；
- Agent/Workflow/Prompt/Policy/Inventory 兼容性校验；
- 待执行 ActionPlan Hash 和 TTL；
- 加密、保留期限、删除和访问审计；
- 多实例原子 CAS；
- 崩溃后 RUNNING Session 的恢复或人工接管语义。

届时才适合提供：

```text
load_session()
resume_session()
list_sessions()
archive_session()
```

不能简单把 FleetOpsAgentState JSON 写入数据库后就宣称支持恢复。恢复前必须验证运行快照和审批上下文仍然兼容。

## 27. 已批准的产品与技术决策

以下边界已经确认，编码阶段不再作为开放问题：

1. **产品形态：** Session v1 是一个聊天交互容器，同一时刻只允许一个活动 Run，不建设并行多任务调度。
2. **最终回答后的状态：** Agent 给出 `answered` 后 Session 保持 `OPEN`，用户可以继续追问；用户主动退出、关闭、过期或发生不可恢复失败时才终止 Session。
3. **正式 ask 返回：** `fleetops ask` 和后续正式 API 返回 `SessionTurnResult` 包装对象，使回答、等待用户和受控失败等产品状态都具备统一的 session_id、revision 和 run_id。
4. **唯一产品接口：** `SessionTurnResult` 是 ask/chat/API 的统一返回合同，不保留其他运行返回形态。
5. **空闲过期：** 默认 idle TTL 为 30 分钟；每次成功提交和 State 更新后刷新 `expires_at`。v1 使用惰性过期检查，不要求后台清理任务。
6. **审计关联：** Phase 2.5 必须记录 `session_id → run_id` 关联；这是追问续接、并发排障和 Phase 3 审批审计的前置条件，不作为可选增强。
7. **进程重启语义：** 接受 v1 Session 在 CLI 退出、应用退出或进程重启后丢失。对外必须明确返回或展示该限制，不宣称支持恢复。
8. **FAILED 处理：** FAILED Session 只允许查询元数据和关闭，不允许在未知或部分执行状态上原地重试；用户需要继续时新建 Session，避免隐式重复执行 Tool。
9. **task_id：** v1 不增加独立 task_id。出现同 Session 并行任务、任务级取消、任务级预算或明确任务级审批需求后再建模。
10. **持久化边界：** SessionStore、Checkpoint、Run Journal、审批恢复和跨进程 resume 继续属于 MVP 后增强，不能混入 Phase 2.5。

## 28. 已批准的实施范围

现在开发 Session v1，并严格控制范围：

```text
现在实现：
内存 SessionService + session_id + revision + State 托管 + 跨 Run 续接 + 并发隔离 + 审计关联

现在不实现：
持久化 SessionStore + Checkpoint + 跨进程 resume + 长期 Session + 长期记忆
```

这样既能真正完成“用户追问后继续”的产品闭环，又不会把 Phase 2 扩大成持久化工作流工程；同时能让 Phase 3 的当前会话审批建立在同一条正式应用路径上。
