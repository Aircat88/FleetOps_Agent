# FleetOps 设计哲学

> 本文只记录短小、稳定、跨阶段适用的工程原则。产品范围见 [FLEETOPS_PRODUCT_BLUEPRINT.md](FLEETOPS_PRODUCT_BLUEPRINT.md)，实现细节见 [AGENT_RUNTIME_ARCHITECTURE.md](../具体设计文档/Phase%200～1%20基础能力维护/AGENT_RUNTIME_ARCHITECTURE.md)。当代码与本文冲突时，应先说明理由并更新设计，而不是在实现中悄悄改变边界。

## 1. 价值排序

```text
安全与正确性 > 可维护性与可读性 > MVP 可交付性 > 可扩展性 > 未经测量的性能优化
```

代码最终由人维护。不得为了追求框架完整、极致抽象或未经测量的性能，牺牲清晰的权责和自然的认知结构。

## 2. 核心原则

1. **核心保持稳定，能力向边缘扩展。** 新领域能力优先进入独立 Tool、Application Service 或 Infrastructure Adapter，不把具体 Tool 特例塞进 Agent Runtime。
2. **分层解耦，依赖单向。** 上层依赖稳定接口，领域层不依赖厂商 SDK、数据库、SSH、Web 框架或具体 Agent 框架。
3. **职责单一。** 一个模块应只有一个主要变化原因；目录管理、策略治理、执行调度和业务实现不能堆进同一个 Registry 或 Agent。
4. **接口统一，厂商差异留在边界。** LLM、Tool、存储和基础设施通过项目内部协议交互，供应商 SDK、SSH 客户端或数据库对象不得泄漏到上层。
5. **少建框架层。** 只有真实复杂度、第二个使用者或重要安全边界出现后才增加抽象，不为未来想象创建空基类和空目录。
6. **允许有限局部重复。** 宁可保留几行清晰重复，也不为消除表面重复引入难懂的继承树、通用工厂或元编程。
7. **显式优于自动猜测。** Provider、插件、权限、环境和策略由配置与 bootstrap 明确装配；冲突和不兼容应尽早失败，不静默覆盖或自动纠正。
8. **组合优于继承。** Agent 通过构造器注入 LLM、Workflow、ToolRuntime、Context 和服务；基类不承载 History、Memory、Tool、Trace 或 Session。
9. **运行状态按请求隔离。** 消息、预算、取消、审批、迭代次数和工具结果属于 RunContext/Agent State，不写入共享 Agent、Catalog 或全局变量。
10. **单一控制流。** 同步、异步和流式入口复用同一 Agent/Workflow 循环；流式只是 RuntimeEvent 的消费方式。
11. **事实与模型投影分离。** Evidence、审计和领域状态是事实源；截断、摘要、协议修复只作用于发给模型的副本。
12. **语义决策与治理分离。** LLM 理解目标、调查环境、选择操作方式，并在通用能力通道中生成具体调查与执行内容；受信任 ToolDirective 决定继续推理或暂停。代码负责环境、身份、目标、权限、风险、预算、执行范围、审批、证据和审计，不用固定业务步骤、业务动作 Tool 或 Tool 名称特判替代模型判断。
13. **安全边界不可旁路。** 模型只能提出调用意图；所有 Tool 必须经过 ToolRuntime 的可见性、Schema、Preflight、Outcome 与审计管线，外部 Tool 再按声明经过目标、策略、执行、脱敏和证据中间件。
14. **渐进建设，触发式升级。** 先交付最小垂直切片；熔断、缓存、多 Agent、热加载等能力只有在真实需求或测量证据出现后加入。
15. **替换必须可验证。** 可插拔不是“定义了接口”，而是 Fake 与真实实现通过同一契约测试，上层调用方无需改动。
16. **认知结构优先。** 目录、类名和门面应让维护者自然找到“模型在哪、Agent 在哪、工具如何执行、数据由谁保存”。
17. **单次运行先冻结再执行。** 模型、工具集、策略和环境版本在运行准入时形成不可变快照，运行中的配置变化只影响后续请求。
18. **持久化按重要性保证原子性。** Checkpoint、审批、写操作和审计失败不能留下似是而非的半状态；普通 Trace 可以采用更轻的批量写入。
19. **工作流描述允许空间，不是强制清单。** 程序定义可达状态、合法迁移和完成条件，LLM 可以在允许集合内选择下一条 Edge；单次请求只经过实现其目标所必需的路径，不因存在某个阶段就强迫所有请求执行该阶段。
20. **重要控制流必须显式。** 会改变运行状态、预算、外部效果、恢复位置或完成判断的分支与迭代，必须进入 Runtime 可观察、可取消、可审计的状态迁移；组件内部只保留不改变这些运行语义的局部实现细节。
21. **按语义边界拆分工作单元。** 一个工作单元应产生一个可命名、可独立测试的业务结果；当一段逻辑具有独立的完成、失败、策略、恢复或替换边界时应拆分，反之使用函数或 Application Service 保持局部内聚。
22. **变化通过稳定合同组合。** Agent 组装工作流，工作流组合节点，节点协调模型与确定性服务；可替换性由状态、路由、外部效果和错误语义的合同保证，而不是由类名相同或实现可被动态加载来保证。
23. **Tool 表达通用能力面，不表达预制业务按钮。** Shell、SQL、HTTP/API 等 Tool 可以按协议和信任边界拆分；不得为“重启某服务”“删除某文件”“修改某配置”逐项开发专用 Tool 或业务 `if/else`。阶段范围可以限制当前允许的目标和副作用，但不能把一种实现命令写死成能力本身。

## 3. Python 类型与接口准则

### 3.1 Pydantic 用在数据边界

Python 是动态类型语言。Pydantic 的主要价值，是在不可信数据或跨模块数据进入系统时完成解析、校验和清晰报错，避免错误数据深入核心后才失败。

```python
from pydantic import BaseModel, Field

class ServiceStatusInput(BaseModel):
    host_id: str = Field(min_length=1)
    service_name: str = Field(min_length=1)
```

应该使用 Pydantic 的位置：

- API 请求和响应。
- 配置与环境变量加载。
- LLM 结构化输出。
- Tool 输入和输出 Schema。
- ToolDefinition、Tool allowlist 与未来第三方包清单。
- 持久化 checkpoint 等需要版本校验的数据边界。

不应机械使用 Pydantic 的位置：

- 只在单个函数内部使用的临时变量。
- 已经由可信代码构造的简单内部状态。
- 性能敏感且没有外部输入的纯计算对象。

内部值对象优先使用普通 `dataclass`；无状态计算优先使用函数。Pydantic 负责数据形状，不替代权限、风险、证据充分性等业务规则。

### 3.2 Protocol 是默认可替换接口

Agent、LLMClient、ToolRuntime、EventSink、Repository 和 Adapter 默认使用小型 `Protocol`。它允许 Fake、第三方实现和现有类按结构满足接口，不强迫所有实现继承某个框架基类。

```python
from typing import Protocol, runtime_checkable

@runtime_checkable
class Agent(Protocol):
    async def run(self, request, context): ...
```

Protocol 只统一调用方式，不提供 History、Memory、Tool 或 Session 默认实现。bootstrap 可用 `isinstance(agent, Agent)` 拒绝缺少 `run()` 的对象；静态类型检查负责签名兼容，接口行为仍必须通过契约测试验证。

### 3.3 ABC 用于确有共同继承关系的扩展点

`ABC + @abstractmethod` 可以强制继承该基类的子类实现指定方法：

```python
from abc import ABC, abstractmethod

class AgentABC(ABC):
    @abstractmethod
    async def run(self, request, context):
        ...
```

但它只能约束“选择继承该基类”的实现，不能证明方法行为正确。FleetOps 的通用 Agent 契约仍使用 Protocol；只有同时满足以下条件时才引入 ABC：

1. 框架明确拥有并控制全部实现的继承关系。
2. 已有至少两个真实实现。
3. 存在稳定的共同生命周期或共享实现，组合不如继承清晰。

抽象基类必须保持小型；`@abstractmethod` 不得成为向 BaseAgent 持续塞入功能的入口。

## 4. 来自参考实现的取舍

从 Nanobot 吸收：核心稳定、能力向边缘扩展、少建层级、允许有限重复、显式配置、单次运行隔离和上下文治理。

从 HelloAgents 吸收：统一 LLM/Message 协议、结构化工具结果、异步执行、上下文构建、渐进能力加载和模块契约测试。

明确不吸收：上帝 BaseAgent、全局可变 Registry、Registry 同时执行工具、多套彼此分叉的 Agent 循环、静默覆盖、任意目录扫描，以及把 Policy、审批、审计和 verified Writer 等治理机制伪装成模型可旁路的普通 Tool。知识与记忆检索可以是模型可选能力；长期记忆只允许模型提议候选内容，正式写入仍由验证规则控制。具体依据见 [HELLOAGENTS_REFERENCE_GUIDE.md](../具体设计文档/Phase%200～1%20基础能力维护/HELLOAGENTS_REFERENCE_GUIDE.md)。

## 5. 代码评审自检

提交代码前至少回答：

1. 这项功能属于哪一层，谁拥有它的数据和生命周期？
2. 是否把领域特例带进了 Runtime 或通用接口？
3. 是否可以用更简单的函数、具体类或组合完成？
4. Pydantic 是否只用于真实数据边界？
5. 新基类是否已有两个真实实现和稳定共享行为？
6. 是否引入了全局可变状态、隐式自动发现或静默覆盖？
7. 同一 Agent 并发运行时是否会串状态？
8. 是否存在绕过 ToolRuntime、Policy、Approval、Audit 或 Evidence 的调用路径？
9. 替换实现时是否有契约测试证明上层不变？
10. 这项复杂度是否服务当前 MVP；如果不是，触发条件是什么？
11. 工作流是否把可选阶段误写成所有请求都必须经过的固定清单？
12. 影响运行语义的分支或迭代是否对 Runtime、预算、取消和事件可见？
13. 工作单元的边界是否对应一个可独立验收的语义结果？
14. 新增变化应扩展现有分支、拆出新工作流，还是形成新的 Agent；判断依据是否来自完成定义而非表面差异？
15. LLM 是否可以在合法范围内自主选择回答或 Tool 调用，暂停是否仅由受信任 Directive 触发，而不是被固定诊断步骤提前替代？
16. 用户补充和能力结果是否先进入 State，再由 Context 投影回模型？
