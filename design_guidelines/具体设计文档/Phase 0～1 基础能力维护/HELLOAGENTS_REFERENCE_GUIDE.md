# HelloAgents 参考实现决策指南

> 文档状态：参考审阅记录  
> 参考源码：`design_guidelines/参考代码/hello_agents`（项目内快照）  
> 原则：学习设计思想、独立实现；不把参考项目作为 FleetOps 运行时依赖

本文只记录对 HelloAgents 源码的采用、改造和拒绝依据。参考代码是项目组自有产物，可以自由复制、拆分、修改和复用，不设置额外复用门槛。FleetOps 的产品范围以 [FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md) 为准，Runtime 接口以 [AGENT_RUNTIME_ARCHITECTURE.md](AGENT_RUNTIME_ARCHITECTURE.md) 为准，通用工程原则以 [DESIGN.md](../../顶层设计/DESIGN.md) 为准。本文不再重复 FleetOps 的目录、阶段计划、测试清单和完整接口定义。

## 1. 审阅边界

重点审阅区域：

- `core/agent.py`、`core/llm.py`、`core/llm_adapters.py`、Message 和配置。
- `agents/simple_agent.py`、`agents/react_agent.py`、`agents/reflection_agent.py`。
- `tools/base.py`、`tools/response.py`、`tools/registry.py`、执行器和文件工具。
- `context/builder.py`、`context/truncator.py`、`skills/loader.py`。
- 会话/checkpoint、事件/trace、多 Agent TaskTool 和相关测试。

HelloAgents 适合帮助理解小型 Agent 框架的组成，但其教学型通用取舍不能直接成为安全敏感运维 Agent 的边界。以下发现只用于指导 FleetOps 独立设计，不是对参考项目的全面质量评价。

## 2. 决策标签

| 标签 | 含义 | FleetOps 行动 |
|---|---|---|
| Borrow | 当前确实需要且边界合适 | 独立实现最小版本并写契约测试 |
| Adapt | 目标有价值但职责或安全语义不合适 | 保留目标，重新划分接口和所有权 |
| Reject | 会造成耦合、旁路或重复机制 | 不进入目标架构 |
| Defer | 当前没有真实需求或测量依据 | 只记录触发条件，不创建占位实现 |

## 3. 决策矩阵

| HelloAgents 设计/实现 | 决策 | FleetOps 落点 | 依据 |
|---|---|---|---|
| 统一 LLM 接口与厂商 Adapter | Borrow | `LLMClient` 与 `llm/adapters` | 厂商对象不应泄漏到 Agent |
| 多种响应形态 | Adapt | 一个 `LLMResponse` | 文本、tool call、usage 和结束原因可统一表达 |
| Message 抽象 | Adapt | 最小 `LLMMessage`/content block | 不复制 MVP 用不到的多媒体全集 |
| 集成大量能力的 `BaseAgent` | Reject | 小型 `Agent` Protocol + 组合 | 避免隐式共享状态和 God class |
| 多种 Agent 各自维护循环 | Reject | 一个 WorkflowRunner | 防止 sync/async/stream、预算和工具语义分叉 |
| Agent 生命周期事件 | Adapt | 一套 `RuntimeEvent` | UI、SSE、Trace、Metrics 共用事实流；Audit 仍是强制独立 Port |
| `ToolResponse` 结构化返回 | Adapt | `ToolResult` | 增加稳定状态、错误分类、逐目标结果和证据引用 |
| Tool Registry | Adapt | Registry/ToolRuntime/Executor | 分离发现、生命周期治理和外部执行 |
| 全局 Registry | Reject | bootstrap 显式构造 | 防止测试污染、并发串线和隐式依赖 |
| Pydantic/JSON Schema 工具参数 | Borrow | Tool 输入输出边界 | 在进入执行前确定性校验 |
| 异步执行、超时和限流 | Borrow | ToolExecutor | LLM、SSH 和多主机操作均为 I/O 密集 |
| 工具链/Chain 编排 | Reject | Workflow/Application | 系统只保留一套编排语义 |
| “万物皆 Tool” | Adapt | 实时观察、Inventory、RAG、记忆检索和行动执行可作为模型可选能力 | Policy、审批、审计、State 更新和 verified Writer 是治理机制，不是可旁路的普通 Tool |
| GSSC ContextBuilder | Borrow | Context Engine | Gather/Select/Structure/Compress 边界清楚 |
| 长观察结果截断 | Adapt | 片段/摘要 + `raw_output_ref` | 控制上下文但保留可追溯证据 |
| Skill 渐进加载 | Defer/Adapt | Tool knowledge loading | 上下文明显膨胀后再做，且必须显式启用 |
| 自动目录扫描/热加载 | Reject MVP | 无 | 不自动导入未知代码 |
| 会话环境/工具指纹 | Defer/Adapt | `CheckpointEnvelope` | 仅在持久化暂停/恢复前实现 |
| Trace 可视化 | Adapt | EventSink + 展示层 | Trace 与 Audit 分离，输出脱敏和安全转义 |
| 巨型 Config | Reject | 按所有者拆分 Settings | 组件不接收无关配置 |
| AgentFactory/TaskTool | Reject MVP | bootstrap 显式装配 | 当前没有动态 Agent 或多 Agent 需求 |
| 工具熔断/缓存 | Defer | ToolExecutor 可选策略 | 只有测量证明需要时加入 |

## 4. 采用时必须保留的改造点

### 4.1 LLM 与控制流

- 当前生产模型路径使用配置驱动的 OpenAI-compatible Chat Completions Adapter；只复用参考 OpenAI Adapter 的协议映射片段，不继承多 Provider 自动检测。
- 诊断结构化输出是 JSON 文本加 Pydantic 校验，不从参考实现复制 JSON 修复或 Provider 专有结构化输出分支。
- Provider 协议只存在于 Adapter；切换模型仍需重跑能力测试和评测。
- 内部只维护一套异步控制流；流式输出消费同一 RuntimeEvent，不另写 Agent 循环。
- 产品主循环允许模型返回最终文本或原生 Tool Calls；ToolOutcome 的受信任 Directive 再选择继续推理或等待用户。这是一个显式 Workflow，不等于复制参考实现的多套 Agent 算法和隐藏循环。
- `LLMToolCall` 是 Provider 返回的数据形状；Runtime 只把它转换为仍未受信的 `ToolCallIntent`。只有 Registry、可见性、JSON/Pydantic Schema、批次、目标和策略校验通过后，ToolRuntime 才生成 `ToolExecutionRequest`。

### 4.2 Tool 责任拆分

| 组件 | 负责 | 不负责 |
|---|---|---|
| ToolRegistry | 显式名称加载、定义/Handler 绑定、唯一性、查询、模型 Schema 导出 | 自动扫描开放、业务路由、会话续接 |
| ToolRuntime | Resolve、Visibility、Schema、Preflight、预算、事件、Outcome 校验、强制 Audit，以及按定义启用的目标/策略/Evidence 中间件 | 具体 Tool 业务、会话 State 修改 |
| ToolExecutor | 不可变 Handler 绑定、超时、取消、有限重试、并发和 Handler 调用 | 目录查询、业务授权、模型暴露 |
| ToolHandler | 某个类型化领域操作，并返回受校验 ToolOutcome | 绕过 ToolRuntime 的产品调用路径 |

`ToolResult.status` 统一为 `success | partial | failed | denied | cancelled`；timeout、transport、validation 等具体原因进入结构化 `error.category`。`ToolDirective` 与 status 分离，第一版仅为 `CONTINUE_REASONING | AWAIT_USER_INPUT`。

### 4.3 Context 与证据

GSSC 只是一套上下文构建机制，不是新的事实源。MVP 的 Canonical Evidence 是在采集边界完成敏感过滤后、内容不可变的完整采集结果；模型只接收预算内片段或摘要及引用。截断、摘要和 Provider 消息修复不能回写 Evidence 或审计历史。

### 4.4 Tool 的真实信任边界

同进程 Python Tool 是受信代码，Protocol 不能隔离恶意插件。MVP 只按显式 allowlist 加载仓库内、经过审阅的 Tool；ToolRuntime 保证模型和正常产品调用路径不可旁路。允许安装第三方不可信插件时，必须另行采用独立进程、收缩后的 OS 权限和受限 IPC，该能力不从 HelloAgents 的自动扫描机制继承。

## 5. 明确拒绝或延后的内容

- 不采用带 History、Memory、Tool、Trace、Session 和子 Agent 能力的 BaseAgent。
- 不采用多套 ReAct/Reflection/PlanAndSolve 产品循环；FleetOps 使用一个由 WorkflowRunner 观察的“LLM 决策—可选能力—状态更新—再决策”主循环。
- 不把审批、审计、策略、checkpoint、任意 Shell、任意文件和 verified Writer 暴露为可旁路的普通 Tool。模型可以调用知识/记忆检索能力，也可以提议候选事件记忆，但不能直接把未验证内容提交为长期事实。
- 不使用全局可变 Registry、静默覆盖、未知目录自动扫描或插件热重载。
- 当前 Loader 只按显式名称从固定包前缀加载 Tool；不实现目录扫描、热加载、持久化 checkpoint、熔断、缓存、动态 Agent Factory、多 Agent 或富 HTML Trace。
- 熔断仅在观察到重试风暴后加入，并按 capability、tool、environment、target 隔离；validation、permission 和业务负结果不计为传输故障。

## 6. 参考实现给出的具体警示

以下代码级观察是 FleetOps 采用上述边界的证据：

1. `core/agent.py` 职责和规模过大，并出现 `_register_task_tool` 重复定义，说明功能持续进入基类后难以局部理解。
2. ReAct 的 stream 路径存在同一轮重复请求 LLM 的迹象，说明复制普通/流式循环容易产生费用和行为差异。
3. SimpleAgent 调用了 Registry 中不存在的 `unregister_tool`，说明模块之间缺少合同验证。
4. Reflection stream 路径引用未定义的 `_build_reflection_prompt`，说明次要执行路径容易漂移。
5. Tool Registry 同时承担目录、执行、缓存、熔断和全局状态，职责会随功能增长而模糊。
6. 文件工具允许宽泛绝对路径，不符合运维 Agent 的最小权限和工作区隔离要求。
7. 自动 Provider 检测、目录扫描和静默覆盖降低了装配的确定性和可审计性。

这些问题应转化为少量边界测试，而不是转化为更多框架类。测试要求统一维护在产品完成定义和对应模块测试中，不在本文复制完整清单。
