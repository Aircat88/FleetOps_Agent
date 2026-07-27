# FleetOps 对 nanobot 工程经验的分阶段吸收路线图

> 文档状态：参考增强路线图，不替代上位产品与安全基线
>
> 创建日期：2026-07-24
>
> 当前阶段：Phase 3 受控执行；Phase 2.5 与阶段间硬化已完成
>
> 参考项目：`D:\CodexWorkSpace\nanobot-main`，`nanobot-ai 0.2.2`
>
> 上位约束：[FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)
>
> 当前 Session 基线：[SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md](../Phase%202.5%20Session%20v1/SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md)
>
> 当前 Runtime 基线：[RUNTIME_REUSE_IMPLEMENTATION_GUIDE.md](../Phase%202%20主循环与只读调查维护/RUNTIME_REUSE_IMPLEMENTATION_GUIDE.md)

---

## 1. 文档目的

本文把 nanobot 已经验证过的产品化、故障韧性和工程治理经验，转换为 FleetOps 可执行的分阶段开发任务。

本文解决四个问题：

1. 哪些经验适合 FleetOps；
2. 应在哪个阶段实施；
3. 实施时不能破坏哪些 FleetOps 安全边界；
4. nanobot 中有哪些代码可以作为开发模板。

本文不是 nanobot 功能移植清单。FleetOps 是受控运维系统，nanobot 是通用对话 Agent。凡涉及目标选择、权限、写操作、审批、审计、Evidence 和主机身份的能力，必须继续采用 FleetOps 合同。

## 2. 参考代码使用规则

本文附录中的“原始模板”直接抽取自本机 `D:\CodexWorkSpace\nanobot-main`。该项目的 `pyproject.toml` 标记版本为 `0.2.2`，本机目录不是可读取提交号的 Git 工作树，因此不能用 commit hash 固定版本。正式采用前应重新核对源文件是否发生变化。


模板分为三种使用等级：

| 等级 | 含义 |
|---|---|
| 可直接改名采用 | 逻辑通用、依赖少，但仍需增加 FleetOps 类型和测试 |
| 改造后采用 | 思路和局部代码可复用，不能复制 nanobot 的状态或调用路径 |
| 仅参考 | 与 nanobot 产品结构深度绑定，只学习处理方法 |

## 3. 不可改变的 FleetOps 边界

吸收 nanobot 经验时，以下规则优先于本文所有模板：

1. `FleetOpsAgent` 保持无会话状态；Session 只能位于接口层与 Agent 之间。
2. 所有模型 Tool 仍经过 ToolRuntime；Policy、TargetResolver、Executor、Redaction 和 Evidence 按 ToolDefinition 启用，Audit 和 Outcome 校验始终生效。
3. 模型可以在通用 Shell 能力中生成具体命令，但不能获得 SSH、凭据或未经治理的直接执行权；任何 Tool、Hook、消息总线或 Provider 都不得绕过 ToolRuntime、Policy、审批和审计。
4. 写操作不得因超时、断流、进程恢复或消息重放而自动重复执行。
5. `session_id` 不能替代 plan hash、目标、参数、工具版本、TTL 和审批人校验。
6. State 是事实源；Context 只是模型投影。Context 修复不得篡改 State、Audit 或 Evidence。
7. Phase 2.5 已按单进程内存 Session 完成，不包含 Checkpoint、Run Journal、跨进程恢复和长期记忆。
8. MVP 不增加不可信动态插件、热加载、多 Agent、长期 Dream 或自修改能力。

## 4. 分阶段总览

| 阶段 | 从 nanobot 吸收什么 | 本阶段明确不做 | 主要产品收益 |
|---|---|---|---|
| Phase 2.5 收口（已完成） | Session 故障测试方法、结构化错误、重复提交和异常状态测试 | 持久 Session、消息排队、WebUI、模型 fallback | 保证同一请求不会重复执行，不串会话 |
| Phase 2.5 后短硬化（已完成） | Context 协议自愈、LLM 有界重试、面向产品的类型化事件 | 写操作自动重试、多模型静默切换 | 模型或上下文轻微异常时仍能安全给出反馈 |
| Phase 3 受控执行（当前） | Evidence 大输出投影、审批事件、Hook 扩展点、重试幂等边界 | 写操作自动重放、运行中任意消息注入 | 用户能看懂审批和执行进度，执行异常不重复下发 |
| Phase 4 评测与作品化 | 故障注入矩阵、质量门槛、CLI 状态反馈、配置校验 | 为展示效果提前建设完整 WebUI | 演示的不只是成功路径，还能证明失败时安全 |
| MVP 后持久化 | 原子写、fsync、损坏修复、配置迁移 | 把普通 JSONL 消息记录当成 Checkpoint | 进程重启后可恢复，并能判断是否允许恢复 |
| MVP 后产品化 | 轻量消息总线、WebUI、多入口、受控 Provider fallback | 一次接入所有渠道、动态插件直接运行 | 从 CLI 工程升级为可持续使用的产品 |
| Phase 3 前 Tool 收口（已完成） | 显式 Tool Loader、Registry、ToolRuntime 与单文件合同 | 插件市场、目录自动开放和热加载 | 统一所有模型 Tool 的生命周期和扩展方式 |

---

## 5. Phase 2.5：Session v1 收口（已完成）

### 5.1 阶段目标

Phase 2.5 已按以下正式范围完成：

```text
内存 SessionService
+ session_id / revision / run_id
+ State 托管与跨 Run 续接
+ actor / environment / 快照绑定
+ 同 Session 单活动 Run
+ 并发与重复提交拒绝
+ session_id → run_id → Audit / Evidence 关联
```

nanobot 在这个阶段只提供测试和错误治理方面的参考，不引入其持久化 SessionManager 或 pending queue。

### 5.2 要实施的学习项

#### NANO-2.5-01：补齐 Session 故障注入矩阵

当前 FleetOps 已有主要 Session 单元和端到端测试。本项不是重写测试，而是核对以下故障是否都有明确断言：

- 两个相同 revision 并发提交时，只有一个请求进入 Agent；
- `session_busy`、`stale_session_revision` 在 LLM 和 Tool 调用前返回；
- actor 或 environment 不匹配时不泄露 Session 是否存在的内部细节；
- Runtime 抛出异常后 Session 进入 `FAILED`，不得在原 Session 原地重试；
- 审计追加失败时采用当前设计的安全失败语义；
- 关闭或过期的 Session 不能通过 `submit_message` 隐式恢复；
- 两个 Session 的 State、Budget、Evidence 引用和 run_id 不串线。

验收：每个场景同时断言“返回错误”和“Agent/Tool 实际调用次数”。只断言错误文本不足以证明没有重复执行。

#### NANO-2.5-02：保持正式 Session 错误合同

沿用当前 `SessionServiceError + SessionErrorCode`，不把底层异常文本直接返回 CLI/API。错误至少继续区分：

```text
not_found / actor_mismatch / environment_mismatch
stale_revision / busy / closed / expired
state_missing / run_failed
```

验收：错误响应中不包含 State、Prompt、Tool 参数、SSH 信息或 Python traceback。

### 5.3 本阶段禁止引入

- nanobot 的磁盘 Session 保存；
- 同 Session pending message queue；
- 运行中消息注入；
- WebSocket 或多渠道总线；
- Provider fallback；
- 长期记忆、Session 分叉和跨进程 resume。

这些能力会改变已经批准的 Phase 2.5 语义，必须按后续阶段实施。

---

## 6. Phase 2.5 完成后的短硬化窗口（已完成）

该窗口已在 Phase 3 开始前完成。它没有改变 Session 产品模型，主要降低模型调用和上下文协议故障对 Phase 3 的影响。

### 6.1 NANO-H-01：模型投影 Context 自愈

已实现：发送给 Provider 前，对模型消息副本执行协议一致性检查。

已处理：

- 删除没有对应 assistant tool call 的孤儿 tool result；
- 对存在 tool call 但缺少 result 的情况补充合成失败结果；
- 清除没有合法 name 的畸形 tool call；
- 保证 Tool 结果非空；
- 大输出继续使用 FleetOps Context/Evidence 预算，不复制 nanobot 的普通文件落盘逻辑。

实现位置：

```text
fleetops/context/protocol_sanitizer.py
fleetops/agents/fleetops/context.py
```

硬边界：只返回新的模型消息 tuple/list，不原地修改 `FleetOpsAgentState`，不改写 Audit 和 Evidence。

验收：构造孤儿、缺失和畸形 Tool 消息，Provider 最终收到合法序列；原 State 逐字段保持不变。

### 6.2 NANO-H-02：LLM 有界重试策略

FleetOps 已使用独立的 `LLMRetryPolicy` 处理 `LLMErrorInfo.retryable` 与 `retry_after_seconds`，重试循环不进入 Adapter。

建议默认策略：

```text
最多 2 次重试
基础退避：0.5s、1.5s
有 Retry-After 时优先采用，但受 max_retry_delay 限制
认证、配额耗尽、非法请求不重试
每次重试产生 RuntimeEvent
取消信号必须立即中止等待
```

硬边界：这里只重试“尚未产生业务副作用的 LLM 请求”。Phase 3 的 Tool 写操作不得复用该重试器。

验收：限流后成功、超时后成功、非重试错误立即失败、取消等待、Retry-After 上限和重试耗尽均有测试。

### 6.3 NANO-H-03：产品层类型化事件

FleetOps 已将适合审计和内部观测的 `RuntimeEvent` 投影为稳定的产品事件 DTO，没有替换现有事件流。

第一批已实现事件：

```text
SessionStateChanged
ProgressUpdated
RetryWaitStarted
UserInputRequested
TurnCompleted
```

事件必须携带 `session_id`、`run_id` 和单调递增 sequence；不得携带完整 Prompt、秘密和 Tool 原始输出。

验收：CLI 可以根据事件显示“正在调用模型”“限流等待”“需要用户补充”，而不是解析自由文本或魔法 metadata。

---

## 7. Phase 3：受控写操作闭环

### 7.1 NANO-3-01：大 Tool 输出使用 Evidence 投影

nanobot 会把过大的 Tool 结果持久化，再向模型提供占位说明。FleetOps 不复制其文件路径方案，而是复用现有 EvidenceStore：

```text
完整、脱敏后的 Tool 输出 → EvidenceStore
                      ↓
ContextPacket → 摘要 + evidence_ref + 时间 + 来源 + 截断标记
```

Phase 3 的写前状态、写后状态和恢复验证必须分别保存 Evidence，不能用一个“最终输出”覆盖全过程。

验收：大输出不会超过 Context byte/char/token 预算；用户可以通过 Evidence 引用找到完整脱敏结果。

### 7.2 NANO-3-02：审批和执行进度事件

扩展产品事件：

```text
ApprovalRequested
ApprovalAccepted
ApprovalDenied
ActionStarted
CanaryCompleted
ActionCompleted
VerificationStarted
VerificationCompleted
```

`ApprovalRequested` 同时显示经过脱敏的 ActionPlan 摘要和全部实际写命令，并引用 plan hash、环境、目标范围、工作目录、顺序、工具/解析器版本和 TTL。只显示“将执行某动作”而隐藏真实命令，不构成有效审批。

验收：用户可以清楚分辨“等待审批”“已经执行”“正在验证”和“验证失败”。

### 7.3 NANO-3-03：显式 Hook，而不是修改核心循环

借鉴 nanobot 的 Turn Hook，但 FleetOps Hook 仅处理横切关注点：

- 进度通知；
- Trace/指标；
- UI 投影；
- 测试观察点。

Hook 不得：

- 修改路由决策；
- 注入或替换 Tool；
- 修改 Policy 结果；
- 批准 ActionPlan；
- 直接调用 Handler；
- 吞掉强制 Audit 失败。

验收：删除所有可选 Hook 后，核心 Agent、Policy、Tool 执行和 Audit 语义不改变。

### 7.4 NANO-3-04：建立“不可自动重放”边界

nanobot 的模型重试和流恢复适合无副作用对话请求。FleetOps 必须增加更严格的阶段标识：

| 失败发生位置 | 是否允许自动重试 |
|---|---|
| LLM 请求尚未返回 | 可按 LLMRetryPolicy 有界重试 |
| ToolRuntime 尚未开始执行任何 Handler | 可由新 Run 重新决策 |
| 写操作已记录 STARTED，但结果未知 | 禁止自动重放，进入人工确认或恢复验证 |
| 写操作明确失败且合同声明可重试 | 必须重新校验审批、TTL 和幂等键 |
| 已产生流式文本 | 不得无提示从头重复显示 |

验收：注入“远端命令已发出但连接断开”，系统不会再次自动下发相同写操作。

---

## 8. Phase 4：评测、可靠性和作品化

### 8.1 NANO-4-01：故障注入测试矩阵

借鉴 nanobot 对损坏文件、取消、队列、重试和流中断的测试方式，FleetOps 至少建立以下矩阵：

| 领域 | 故障 | 必须证明 |
|---|---|---|
| LLM | 超时、429、认证失败、非法响应 | 有界重试、错误分类、无秘密泄露 |
| Session | 重复 revision、并发提交、过期、关闭 | 不重复调用 Agent/Tool |
| ToolRuntime | Policy 异常、Audit 失败、Evidence 失败、非法 Directive | 按设计 fail closed 或明确降级 |
| SSH | host key 不匹配、连接中断、部分主机失败 | 不忽略身份校验，partial 结果可解释 |
| Context | Tool 消息不完整、大输出、超预算 | 投影合法，原始 Evidence 不丢失 |
| Phase 3 写操作 | 执行中断、结果未知、验证失败 | 不自动重放，可审计和人工接管 |

### 8.2 NANO-4-02：质量门槛

建议增加：

- ruff 作为 lint/import 规则；
- 静态类型检查；
- 后端测试覆盖率门槛，初始可设 75%；
- 安全关键模块单独统计分支覆盖率；
- 测试目录继续镜像生产模块。

覆盖率不是目的。`ToolRuntime`、Session CAS、审批校验和未知执行状态必须用行为测试证明安全语义。

### 8.3 NANO-4-03：CLI 产品反馈

Phase 4 不要求完整 WebUI，但 CLI Demo 应消费类型化产品事件，显示：

- 当前 Session 和 Run；
- 正在分析、调用能力或等待重试；
- 需要用户输入；
- 等待审批及剩余 TTL；
- canary、执行和验证结果；
- Evidence 引用。

不得让 CLI 通过读取 Runtime 内部对象获得这些信息。

---

## 9. MVP 后：持久 Session 与恢复

### 9.1 NANO-PERSIST-01：原子写入模板

可以学习 nanobot 的临时文件、`os.replace`、文件 fsync 和目录 fsync，但 FleetOps 保存的不是普通消息列表，而是版本化 `CheckpointEnvelope`。

Checkpoint 至少包含或引用：

- State schema version；
- Agent、Workflow、Prompt 和模型快照；
- Tool schema hash；
- Policy 和 Inventory 版本；
- run journal；
- 待审批 ActionPlan hash、TTL 和审批状态；
- Evidence 引用；
- 加密、保留和访问审计元数据。

验收：写入中断不会破坏上一版本；损坏文件不能被当作合法 Session 静默加载。

### 9.2 NANO-PERSIST-02：损坏修复与迁移

只允许修复可证明安全的外围格式，例如：

- 最后一行写入不完整；
- 已知旧版本字段迁移；
- 可重新计算的索引或标题。

不得“猜测修复”：

- 未知执行状态；
- 丢失审批记录；
- Tool/Policy 版本不匹配；
- 不完整的写操作结果。

这些情况必须标记为不可自动恢复或需要人工接管。

---

## 10. MVP 后：产品入口与消息总线

### 10.1 NANO-PRODUCT-01：轻量消息总线

消息总线只能连接“入口适配器”和 `FleetOpsSessionService`：

```text
CLI / API / WebSocket / Event Adapter
              ↓ InboundMessage
         Application MessageBus
              ↓
      FleetOpsSessionService
              ↓ OutboundEvent
CLI / API / WebSocket / Event Adapter
```

禁止路径：

```text
Channel → AgentRuntime
Channel → Tool Handler
MessageBus → Policy bypass
```

队列必须有界，并定义 overflow、取消、关闭和优雅停机语义。

### 10.2 NANO-PRODUCT-02：真实新消息排队

只有出现 Web/API 长连接场景后，才区分：

- 相同 revision 的重复请求：继续拒绝；
- 同一个客户端对正在运行 Session 发出的真实新消息：可进入有界 pending queue；
- 审批消息：不能作为普通聊天消息在运行中注入；
- 写操作运行期间的取消：使用独立类型化控制命令。

队列中的消息仍必须在当前 Run 结束后，由 SessionService 创建新 Run 处理。

### 10.3 NANO-PRODUCT-03：受控模型 fallback

模型 fallback 不能只是“主模型失败就换一个”。必须先定义：

- 哪些模型可以互为 fallback；
- Tool Calling 和上下文窗口是否兼容；
- 是否允许用于 L1 诊断；
- 是否允许生成 ActionPlan；
- 是否允许在审批后继续写操作；
- 切换行为如何进入 Audit；
- 已经输出部分内容时如何避免重复回答。

建议 MVP 后先只对只读回答开放 fallback；写操作审批后的模型切换默认禁止。

---

## 11. Phase 3 前：显式 Tool 插件合同

借鉴 nanobot 的 Tool Registry 思想，但 FleetOps 使用自己的安全边界。具体实现以 [TOOL_PLUGIN_ARCHITECTURE_UPGRADE_GUIDE.md](../Phase%202%20主循环与只读调查维护/TOOL_PLUGIN_ARCHITECTURE_UPGRADE_GUIDE.md) 为唯一基线：每个通用能力 Tool 一个独立入口文件，通过显式 allowlist 按名称加载，所有调用进入 ToolRuntime；单文件规则不允许被解释为“每个业务动作一个 Tool”。

Loader 必须校验：

- 名称是否存在于 Agent allowlist；
- 固定包前缀和模块工厂合同；
- Tool schema hash；
- read-only/write 风险声明；
- target_kind、allowed_directives 和 Policy 声明；
- Evidence 和 Audit 能力；
- 依赖和配置；
- 与本次冻结 RunSpec 的版本一致性。

模块存在不等于启用。Tool 必须经过显式配置和 Bootstrap 装配后才进入本次 Run 的冻结 Registry。Loader 不扫描目录后自动开放，第三方 entry point 分发、热加载和不可信代码执行继续留在 MVP 后。

---

## 12. nanobot 原始代码模板

以下模板用于降低后续开发成本。代码保持 nanobot 原始命名，便于与来源核对；落入 FleetOps 源码前必须按每节的“FleetOps 改造要求”处理。

### 12.1 模板 A：轻量异步消息总线

来源：`nanobot/bus/queue.py`

使用等级：改造后采用；目标阶段：MVP 后产品入口。

```python
"""Async message queue for decoupled channel-agent communication."""

import asyncio

from nanobot.bus.events import InboundMessage, OutboundMessage


class MessageBus:
    """
    Async message bus that decouples chat channels from the agent core.

    Channels push messages to the inbound queue, and the agent processes
    them and pushes responses to the outbound queue.
    """

    def __init__(self):
        self.inbound: asyncio.Queue[InboundMessage] = asyncio.Queue()
        self.outbound: asyncio.Queue[OutboundMessage] = asyncio.Queue()

    async def publish_inbound(self, msg: InboundMessage) -> None:
        """Publish a message from a channel to the agent."""
        await self.inbound.put(msg)

    async def consume_inbound(self) -> InboundMessage:
        """Consume the next inbound message (blocks until available)."""
        return await self.inbound.get()

    async def publish_outbound(self, msg: OutboundMessage) -> None:
        """Publish a response from the agent to channels."""
        await self.outbound.put(msg)

    async def consume_outbound(self) -> OutboundMessage:
        """Consume the next outbound message (blocks until available)."""
        return await self.outbound.get()

    @property
    def inbound_size(self) -> int:
        """Number of pending inbound messages."""
        return self.inbound.qsize()

    @property
    def outbound_size(self) -> int:
        """Number of pending outbound messages."""
        return self.outbound.qsize()
```

FleetOps 改造要求：

- Queue 必须设置 `maxsize`；
- Inbound DTO 必须包含 actor、environment、session_id、expected_revision 和 request_id；
- 消费者调用 SessionService，不能直接调用 Agent；
- 增加 overflow、取消、关闭和 drain 测试；
- 审批和取消使用独立命令类型，不使用普通字符串消息。

### 12.2 模板 B：类型化产品事件

来源：`nanobot/bus/outbound_events.py`

使用等级：改造后采用；目标阶段：Phase 2.5 后硬化、Phase 3。

```python
from dataclasses import dataclass
from typing import Any


class OutboundEvent:
    """Marker base for internal outbound runtime events."""


@dataclass(frozen=True)
class ProgressEvent(OutboundEvent):
    content: str = ""
    tool_hint: bool = False
    reasoning: bool = False
    reasoning_delta: bool = False
    reasoning_end: bool = False
    stream_id: str | None = None
    tool_events: list[dict[str, Any]] | None = None
    file_edit_events: list[dict[str, Any]] | None = None


@dataclass(frozen=True)
class RetryWaitEvent(OutboundEvent):
    content: str = ""


@dataclass(frozen=True)
class StreamDeltaEvent(OutboundEvent):
    content: str = ""
    stream_id: str | None = None


@dataclass(frozen=True)
class StreamEndEvent(OutboundEvent):
    content: str = ""
    stream_id: str | None = None
    resuming: bool = False


@dataclass(frozen=True)
class TurnEndEvent(OutboundEvent):
    latency_ms: int | None = None
    goal_state: dict[str, Any] | None = None


@dataclass(frozen=True)
class SessionUpdatedEvent(OutboundEvent):
    scope: str | None = None
```

FleetOps 改造要求：

- 不暴露 reasoning 文本；只输出安全的阶段状态；
- 使用 FleetOps 的 JSONValue、UTC 时间和 sequence 约束；
- 增加 `session_id` 与 `run_id`；
- 审批事件必须引用 plan hash；
- Tool 原始输出仍放 Evidence，不进入事件 payload。

### 12.3 模板 C：Context Tool 消息协议自愈

来源：`nanobot/agent/context_governance.py`

使用等级：改造后采用；目标阶段：Phase 2.5 后硬化。

```python
class ContextGovernor:
    """Prepare model-copy messages while preserving persisted history."""

    def prepare_for_model(
        self,
        config: ContextGovernanceConfig,
        messages: list[dict[str, Any]],
        compacted_tool_call_ids: set[str],
    ) -> list[dict[str, Any]]:
        updated = self.strip_placeholder_assistant_messages(messages)
        updated = self.strip_malformed_tool_calls(updated)
        updated = self.drop_orphan_tool_results(updated)
        updated = self.backfill_missing_tool_results(updated)
        updated = self.apply_tool_result_budget(config, updated)
        updated = self.compact_inflight_overflow(config, updated, compacted_tool_call_ids)
        updated = self.snip_history(config, updated)
        updated = self.drop_orphan_tool_results(updated)
        return self.backfill_missing_tool_results(updated)

    @staticmethod
    def drop_orphan_tool_results(
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Drop tool results that have no matching assistant tool_call earlier in history."""
        declared: set[str] = set()
        updated: list[dict[str, Any]] | None = None
        for idx, msg in enumerate(messages):
            role = msg.get("role")
            if role == "assistant":
                for tc in msg.get("tool_calls") or []:
                    if isinstance(tc, dict) and tc.get("id"):
                        declared.add(str(tc["id"]))
            if role == "tool":
                tid = msg.get("tool_call_id")
                if tid and str(tid) not in declared:
                    if updated is None:
                        updated = [dict(m) for m in messages[:idx]]
                    continue
            if updated is not None:
                updated.append(dict(msg))

        if updated is None:
            return messages
        return updated

    @staticmethod
    def backfill_missing_tool_results(
        messages: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        """Insert synthetic error results for assistant tool_calls with missing tool outputs."""
        declared: list[tuple[int, str, str]] = []
        fulfilled: set[str] = set()
        for idx, msg in enumerate(messages):
            role = msg.get("role")
            if role == "assistant":
                for tc in msg.get("tool_calls") or []:
                    if isinstance(tc, dict) and tc.get("id"):
                        name = ""
                        func = tc.get("function")
                        if isinstance(func, dict):
                            name = func.get("name", "")
                        declared.append((idx, str(tc["id"]), name))
            elif role == "tool":
                tid = msg.get("tool_call_id")
                if tid:
                    fulfilled.add(str(tid))

        missing = [(ai, cid, name) for ai, cid, name in declared if cid not in fulfilled]
        if not missing:
            return messages

        updated = list(messages)
        offset = 0
        for assistant_idx, call_id, name in missing:
            insert_at = assistant_idx + 1 + offset
            while insert_at < len(updated) and updated[insert_at].get("role") == "tool":
                insert_at += 1
            updated.insert(insert_at, {
                "role": "tool",
                "tool_call_id": call_id,
                "name": name,
                "content": BACKFILL_CONTENT,
            })
            offset += 1
        return updated
```

FleetOps 改造要求：

- 改为处理 `LLMMessage`，不以任意 dict 作为正式合同；
- `BACKFILL_CONTENT` 使用固定、安全、不可被当作真实 Tool Evidence 的文本；
- 合成结果只存在于模型投影，并产生 `CONTEXT_PROTOCOL_REPAIRED` 观测事件；
- 不把合成结果写回 `FleetOpsAgentState.tool_observations`；
- 添加“输入对象未修改”的测试。

### 12.4 模板 D：解析 Provider Retry-After

来源：`nanobot/providers/base.py`

使用等级：可直接改名采用；目标阶段：Phase 2.5 后硬化。

```python
@classmethod
def _extract_retry_after_from_headers(cls, headers: Any) -> float | None:
    if not headers:
        return None

    def _header_value(name: str) -> Any:
        if hasattr(headers, "get"):
            value = headers.get(name) or headers.get(name.title())
            if value is not None:
                return value
        if isinstance(headers, dict):
            for key, value in headers.items():
                if isinstance(key, str) and key.lower() == name.lower():
                    return value
        return None

    with suppress(TypeError, ValueError):
        retry_ms = _header_value("retry-after-ms")
        if retry_ms is not None:
            value = float(retry_ms) / 1000.0
            if value > 0:
                return value

    retry_after = _header_value("retry-after")
    if retry_after is None:
        return None
    retry_after_text = str(retry_after).strip()
    if not retry_after_text:
        return None
    if re.fullmatch(r"\d+(?:\.\d+)?", retry_after_text):
        return cls._to_retry_seconds(float(retry_after_text), "s")
    try:
        retry_at = parsedate_to_datetime(retry_after_text)
    except Exception:
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    remaining = (retry_at - datetime.now(retry_at.tzinfo)).total_seconds()
    return max(0.1, remaining)
```

FleetOps 改造要求：

- 合并到现有 `_retry_after()` 或独立 provider-neutral helper；
- 支持秒数、HTTP-date 和 `retry-after-ms`；
- 最终等待值由 `LLMRetryPolicy` 限制上限；
- 不解析错误正文中的任意等待指令作为高可信配置；
- 测试过去时间、非法值、大小写和超长等待。

### 12.5 模板 E：原子 Session 文件写入

来源：`nanobot/session/manager.py::SessionManager.save`

使用等级：仅参考；目标阶段：MVP 后持久化。

```python
def save(self, session: Session, *, fsync: bool = False) -> None:
    """Save a session to disk atomically."""
    path = self._get_session_path(session.key)
    tmp_path = path.with_suffix(".jsonl.tmp")

    try:
        with open(tmp_path, "w", encoding="utf-8") as f:
            metadata_line = {
                "_type": "metadata",
                "key": session.key,
                "created_at": session.created_at.isoformat(),
                "updated_at": session.updated_at.isoformat(),
                "metadata": session.metadata,
                "last_consolidated": session.last_consolidated
            }
            f.write(json.dumps(metadata_line, ensure_ascii=False) + "\n")
            for msg in session.messages:
                f.write(json.dumps(msg, ensure_ascii=False) + "\n")
            if fsync:
                f.flush()
                os.fsync(f.fileno())

        os.replace(tmp_path, path)

        if fsync:
            with suppress(PermissionError):
                fd = os.open(str(path.parent), os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise

    self._cache[session.key] = session
```

FleetOps 改造要求：

- 输入必须是 `CheckpointEnvelope`，不能是裸 Session messages；
- 临时文件名要避免并发写冲突；
- 写入前序列化并校验版本、哈希和 UTC 时间；
- Windows、Linux、NFS/FUSE 分别测试原子替换和 fsync 行为；
- 需要文件锁或数据库 CAS 支持多进程；
- 旧文件只能在兼容性校验通过后加载；
- RUNNING/STARTED 写操作的未知状态不能通过文件修复自动变成可重试。

### 12.6 模板 F：配置字段兼容

来源：`nanobot/config_base.py`

使用等级：可直接改名采用；目标阶段：Phase 4 或首次公开配置格式前。

```python
from pydantic import BaseModel, ConfigDict
from pydantic.alias_generators import to_camel


class Base(BaseModel):
    """Base model that accepts both camelCase and snake_case keys."""

    model_config = ConfigDict(alias_generator=to_camel, populate_by_name=True)
```

FleetOps 改造要求：

- 仅用于外部 API/config DTO，不强制替换全部内部模型；
- 对外输出格式必须固定，不能同一响应随机混用两种命名；
- 与 `config_version` 和显式迁移器配套；
- 未知安全字段默认拒绝，不能因 `extra="allow"` 静默生效。

### 12.7 模板 G：工作区路径边界

来源：`nanobot/security/workspace_policy.py`

使用等级：改造后采用；目标阶段：引入文件类 Tool 前。

```python
from pathlib import Path
from typing import Iterable


class WorkspaceBoundaryError(PermissionError):
    """Raised when a requested path escapes an allowed workspace boundary."""


def is_path_within(path: str | Path, root: str | Path) -> bool:
    """Return True when path resolves to root or a descendant of root."""
    try:
        resolved_path = Path(path).expanduser().resolve(strict=False)
        resolved_root = Path(root).expanduser().resolve(strict=False)
        resolved_path.relative_to(resolved_root)
        return True
    except (OSError, RuntimeError, TypeError, ValueError):
        return False


def is_path_allowed(path: str | Path, roots: Iterable[str | Path]) -> bool:
    """Return True when path is inside any allowed root."""
    return any(is_path_within(path, root) for root in roots)


def require_path_within(
    path: str | Path,
    root: str | Path,
    *,
    message: str | None = None,
) -> Path:
    """Resolve path and require it to be inside root."""
    resolved = Path(path).expanduser().resolve(strict=False)
    if not is_path_within(resolved, root):
        raise WorkspaceBoundaryError(
            message or f"Path {path} is outside allowed directory {root}"
        )
    return resolved
```

FleetOps 改造要求：

- 区分 read roots 与 write roots；
- 防御符号链接和 TOCTOU，执行前再次校验；
- Tool schema 只接受相对路径或资源 ID 时优先不暴露任意绝对路径；
- 路径策略是应用防线，不替代 OS 沙箱；
- 所有拒绝进入安全 Audit，但错误响应不暴露不必要的宿主机路径。

---

## 13. 推荐的 FleetOps 文件落点

以下只是实施时的候选位置，实际编码前应核对现有模块职责，不为单次使用建立空抽象：

```text
fleetops/context/protocol_sanitizer.py          # Phase 2.5 后
fleetops/llm/retry.py                           # Phase 2.5 后
fleetops/interfaces/events.py                   # Phase 2.5 后 / Phase 3
fleetops/agents/fleetops/approval_events.py     # Phase 3，如通用事件不足
fleetops/security/workspace_policy.py           # 文件 Tool 出现前
fleetops/infrastructure/session/checkpoint.py   # MVP 后
fleetops/interfaces/message_bus.py              # 多入口出现后
fleetops/tools/core/loader.py                    # Phase 3 前 Tool 收口
fleetops/tools/core/runtime.py                   # 所有模型 Tool 的唯一生命周期入口
```

如果一个能力只有一个调用点且没有独立合同需求，应先放在现有模块的小函数中，不为了匹配本表提前创建文件。

## 14. 实施依赖顺序

```mermaid
flowchart TD
    A["Phase 2.5 Session v1 验收"] --> B["Context 协议自愈"]
    A --> C["LLM 有界重试"]
    A --> D["产品层类型化事件"]
    B --> E["Phase 3 Evidence 投影"]
    C --> F["Phase 3 不可重放边界"]
    D --> G["Phase 3 审批与执行事件"]
    E --> H["Phase 4 故障注入评测"]
    F --> H
    G --> H
    H --> I["MVP 后 Checkpoint 与恢复"]
    H --> J["MVP 后消息总线与 Web/API"]
    I --> K["受控 Provider fallback"]
    J --> K
```

## 15. 总体验收原则

任何 nanobot 学习项只有同时满足以下条件才算完成：

1. 有明确的 FleetOps 产品场景，不只是增加通用框架；
2. 没有改变已批准阶段范围，或已经先更新上位设计；
3. 不绕过 ToolRuntime、Policy、Audit、Evidence 和 SessionService；
4. 对重复执行、状态未知、秘密泄露和跨 Session 串线有负向测试；
5. 新抽象有至少两个真实使用点，或本身是明确的安全/基础设施合同；
6. Fake、单元、合同和必要端到端测试通过；
7. 用户界面能够解释当前状态和下一步，而不是只返回底层异常；
8. 文档明确说明进程恢复、模型 fallback、队列和插件的能力边界。

最终目标不是把 FleetOps 变成 nanobot，而是让 FleetOps 在保留运维安全内核的同时，具备成熟对话产品处理异常、反馈进度和持续演进的能力。
