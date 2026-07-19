# FleetOps Runtime 参考代码复用与实现行动指南

> 文档状态：可直接执行的开发基线  
> 适用范围：FleetOps 的 LLM 子系统、Agent Runtime、最小 Context、ToolGateway/ToolExecutor 以及 Phase 0 Fake 垂直切片  
> 参考代码：`design_guidelines/参考代码/hello_agents`  
> 目标：在不继承参考实现结构性缺陷的前提下，最大化复用，最小化自主开发量

> 已确认实现选择（2026-07-15）：首个真实模型为 `deepseek-v4-pro`，使用 DeepSeek OpenAI-compatible Chat Completions；诊断结构化输出采用 JSON 文本加 Pydantic 校验；招聘版 MVP 保留一个 Phase 2 测试服务重启审批闭环。

本文是开发任务书，不是概念说明。除明确标记为“增强项”的内容外，开发人员应按本文的文件、类型、接口、算法和测试顺序实现。若实现与本文冲突，先修改本文并记录原因，不允许在代码中静默改变合同。

---

## 0. 一页执行结论

### 0.1 最终复用策略

参考代码不能整体搬成 FleetOps Runtime。最省开发量的做法是：

1. **直接复制并小改**约 8 个小型实现片段：Message、LLM Response、OpenAI-compatible 映射、Runtime Event、Tool Response、TokenCounter、SSE/JSONL 序列化、原子 JSON 写入。
2. **只借算法、不复制结构**：Context GSSC、输出截断、会话指纹。
3. **完全不复用**：`core/agent.py`、所有现成 Agent 循环、ToolRegistry、文件工具、HTML Trace、多 Agent/TaskTool、Skill 自动扫描、当前熔断器。
4. 新写一个薄 Runtime 和最小产品竖切片，并为关键合同编写相近规模的测试。行数不是验收指标；以职责清晰、Fake E2E 和合同测试通过为准。这比复制后重构 BaseAgent、Registry 和多套 Agent 循环更快，风险也更低。

### 0.2 第一里程碑

第一里程碑必须在真实 SSH、RAG、Memory 之前完成：

```text
CLI
-> FleetOpsAgent
-> WorkflowRunner
-> ScopeNode
-> CollectNode
-> FakeToolInvoker
-> Evidence 引用
-> DiagnoseNode
-> DiagnosisReport
```

验收条件：两个以上节点可确定性运行；Fake 工具被调用一次；超过预算能终止；两个并发 RunContext 不串线；所有测试不访问真实模型和 SSH。

### 0.3 禁止先做

- BaseAgent、ChatAgent、ReAct、Reflection、PlanAndSolve。
- 动态 Agent Factory、多 Agent、TaskTool。
- 插件扫描、热加载、SkillTool。
- 持久化 checkpoint、熔断、缓存。
- HTML Trace、Web、SSE 服务端。
- 多 Provider 完整矩阵。
- 任意 Shell、任意文件工具。

---

## 1. 项目内参考代码复用声明

`design_guidelines/参考代码/hello_agents` 是本项目组自有产物。FleetOps 开发可以自由复制、粘贴、拆分、修改和重组其中的任意代码，不需要额外确认、审批或合规审查。

本指南对代码作出 COPY、ADAPT、IDEA、REJECT、DEFER 分类，只考虑技术适配成本、质量和安全边界。开发人员应优先直接复制已经可用的实现；只有当参考实现与 FleetOps 的异步、安全或模块边界冲突时才进行改造或重写。

为方便后续维护，建议在复制后改动较大的文件头记录内部来源路径和主要修改点。这只是技术追溯建议，不是使用条件。

### 1.1 本文后续标记

- **COPY**：可直接复制一个文件或实现片段，再按清单修改。
- **ADAPT**：可复用 30%～70% 的局部实现，禁止整文件复制。
- **IDEA**：只采用思想，独立实现。
- **REJECT**：不得进入 FleetOps Runtime。
- **DEFER**：当前不实现。

---

## 2. 参考代码审阅结果

### 2.1 文件级复用矩阵

| 参考文件 | 结论 | 可利用内容 | 必须修改/拒绝原因 | FleetOps 落点 |
|---|---|---|---|---|
| `core/message.py` | COPY | Pydantic 消息、角色、序列化轮廓 | 删除自定义 `__init__`；不用本地时间；补 tool call 字段；Provider 转换移出模型 | `fleetops/llm/types.py` |
| `core/llm_response.py` | ADAPT | usage、latency、tool call 数据形状 | 合并 `LLMResponse`/`LLMToolResponse`；补 finish reason、response ID；arguments 保留原始 JSON | `fleetops/llm/types.py` |
| `core/llm_adapters.py` 的 `OpenAIAdapter` | ADAPT | `AsyncOpenAI` 创建片段、Chat Completions 请求、usage/tool call 映射 | client 创建移到 bootstrap 并注入 Adapter；只留一个 async Chat Completions 路径；结构化错误；不自动判断 Provider；不保存共享 last_stats | `fleetops/llm/adapters/openai_compatible.py` + bootstrap |
| `core/llm.py` | IDEA | 统一门面思想 | 同步/异步/流式重复；线程池包装；从环境变量偷偷装配；响应类型分裂 | `LLMClient` Protocol + bootstrap |
| `core/lifecycle.py` | COPY | Enum + dataclass + `to_dict` 轮廓 | 改成 RuntimeEvent；补 run_id、sequence、UTC 时间；删除 Agent 特定 reflection/plan 事件 | `agent_runtime/events.py` |
| `core/streaming.py` | COPY | `stream_to_sse`、`stream_to_json` | 输入改为 RuntimeEvent；SSE 只做边界 Adapter；不维护第二套 Event Enum | `interfaces/streaming.py`，MVP 后可建 |
| `core/session_store.py` | COPY/DEFER | 临时文件 + `os.replace` 原子写模式 | 整个 SessionStore 不复用；路径可越界；Schema 无版本校验；恢复只警告不拒绝 | Phase 3 `JsonCheckpointStore` |
| `core/config.py` | REJECT | 无 | 巨型 Config，默认启用大量功能，所有模块耦合 | 按模块小 Settings |
| `core/exceptions.py` | IDEA | 模块异常分组 | 信息不足，不能表达 retryable/category/provider code | 各模块少量语义错误 |
| `core/agent.py` | REJECT | 无直接代码 | 1,273 行 God BaseAgent；共享历史；构造时创建组件；同步/异步双路径；工具旁路；重复方法 | 小型 Agent Protocol + 组合 |
| `tools/response.py` | ADAPT | 工厂方法、结构化 status/data/error/stats | status 不完整；text 与事实混用；缺逐目标、Evidence、信任和截断 | `agent_runtime/tools/types.py` |
| `tools/errors.py` | COPY | 稳定错误码集合 | 改为 `StrEnum`；按 category/code 分离；删除当前不需要的文件错误 | `agent_runtime/tools/types.py` |
| `tools/base.py` | REJECT/IDEA | Schema 导出目标 | ABC 太重；手写字符串类型；运行时猜类型；同步为主；装饰器自动发现 | Pydantic 输入/输出模型 + ToolDefinition |
| `tools/registry.py` | REJECT | 无直接代码 | 目录、执行、熔断、缓存混合；全局实例；重名静默覆盖；直接执行 Handler | ToolCatalog + ToolGateway + ToolExecutor |
| `tools/circuit_breaker.py` | DEFER | Closed/Open 思路 | 键只有 tool name；所有 ERROR 都计失败；无 half-open；不适合多主机 | 有重试风暴证据后独立实现 |
| `tools/tool_filter.py` | REJECT | 无 | 按工具名称黑白名单，元数据可伪装；`full` 默认放行未知工具 | Policy 根据 ToolDefinition + target 判定 |
| `context/token_counter.py` | ADAPT | tiktoken、缓存、降级结构 | 中文 `len/4` 会低估；缓存键未限制；Message 类型需替换 | `context/token_counter.py`，Phase 1 |
| `context/builder.py` | IDEA | Gather/Select/Structure/Compress 步骤 | 文件自称暂不可用；中文按空格重叠失效；可丢 Evidence；输出模板硬编码 | 确定性 ContextSelector |
| `context/truncator.py` | IDEA/ADAPT | head/tail/head_tail 算法 | 保存未脱敏原文；单长行可越过 byte 限制；文件名未治理；同步落盘 | `context/truncator.py` + EvidenceStore |
| `context/history.py` | DEFER | 最近轮次 + summary 思路 | FleetOps 状态不是聊天历史；Phase 0 不需要 | 后续 Session 服务 |
| `observability/trace_logger.py` | REJECT/ADAPT | JSONL 追加的基本思路 | HTML 未转义，存在注入；共享文件句柄不适合并发；Trace/Audit 混淆风险 | 简单 JsonlEventSink；不复制 HTML |
| `skills/loader.py` | DEFER | 元数据优先、正文按需 | 自动扫描、热重载、路径/大小/类型未限制 | 第二个 Capability 后再实现 |
| `agents/simple_agent.py` | REJECT | Tool loop 仅用于理解消息顺序 | 直接 Registry 执行；同步主循环；`unregister_tool` 不存在；失败后仍可能标成功 | FleetOps Workflow |
| `agents/react_agent.py` | REJECT | 无直接代码 | 多套控制流；所有用户工具默认并发；直接 Handler；流式路径额外调用；安全语义不符 | FleetOps Workflow |
| `agents/reflection_agent.py` | REJECT | 无直接代码 | 独立循环；引用不存在的 `_build_reflection_prompt`；无安全价值 | 不实现 |
| `agents/plan_solve_agent*.py` | REJECT | 计划/执行概念 | 与 FleetOps 显式状态机重复；同步工具调用；独立 stream 循环 | Scope/Collect/Diagnose 节点 |
| `agents/factory.py` | REJECT | 无 | MVP 只有一个产品 Agent，不需要动态算法选择 | bootstrap 直接构造 |
| `tools/builtin/file_tools.py` | REJECT | 原子写和乐观锁仅可借思路 | 接受绝对路径和 `..`；不验证 resolved path；不适合远端运维 Tool | 不进入 Runtime |
| `tools/builtin/task_tool.py` | REJECT | 无 | 多 Agent；共享 Registry；名称过滤；权限传递不成立 | 不实现 |
| `tools/builtin/skill_tool.py` | DEFER | 渐进披露思想 | 把完整 Skill 文本直接交给模型；无来源/敏感/预算治理 | ContextPacket，增强项 |
| calculator/todo/devlog | REJECT/无关 | Calculator 可做示例，但无产品价值 | 增加非核心功能；持久化边界不符合 Runtime | 测试 Fake 代替 |
| 所有 `__init__.py` | REJECT | 无 | 顶层 eager import 全部 Agent/工具，并导出 global registry | 仅导出稳定公开类型 |

### 2.2 已确认的具体缺陷

开发人员不得把下列行为带入 FleetOps：

1. `core/agent.py` 中 `_register_task_tool` 定义两次，后者静默覆盖前者。
2. `agents/simple_agent.py::remove_tool()` 调用不存在的 `ToolRegistry.unregister_tool()`；实际方法名是 `unregister()`。
3. `agents/reflection_agent.py::arun_stream()` 调用不存在的 `_build_reflection_prompt()` 和 `_build_refinement_prompt()`。
4. `ToolRegistry.register_tool()` 遇到重名只打印警告并覆盖；FleetOps 必须启动失败。
5. `ToolRegistry` 同时保存文件读取缓存、执行 Tool、熔断和全局实例，无法形成强制 Gateway。
6. `core/agent.py::_execute_tool_call()` 直接调用 `tool.run_with_timing()`，绕开统一权限、审批和 Audit。
7. `ReActAgent._execute_tools_async()` 将所有非内置工具并发执行，未检查 read-only、目标冲突、exclusive 和风险。
8. `TraceLogger` 把 payload JSON 直接插入 `<pre>`，未使用 HTML escape，远端日志可以注入 HTML/脚本。
9. `file_tools.py::_resolve_path()` 接受绝对路径，也不对相对路径执行 `resolve()` 后的根目录检查。
10. `ObservationTruncator` 先按行截断，无法限制一个超长单行的字节数，并会保存未经过统一脱敏的完整输出。
11. `SessionStore` 的 session name/load/delete 没有目录边界校验；一致性变化只警告仍继续恢复。
12. `ContextBuilder` 使用 `lower().split()` 做关键词相关性，对无空格中文基本失效；`min_relevance` 可能丢掉关键 Evidence。
13. `OpenAIAdapter` 把所有异常包装为字符串，丢失 HTTP 状态、Retry-After、认证、配额和重试语义。
14. `HelloAgentsLLM.ainvoke()` 和 `ainvoke_with_tools()` 通过线程池包装同步请求，不符合 FleetOps 的 async-first 边界。
15. 提供的参考代码子树没有测试；任何复用片段必须由 FleetOps 自己的合同测试覆盖。

---

## 3. Runtime 实现边界

### 3.1 本文包含

- `fleetops/llm`：统一模型类型、Protocol、Fake 和一个 OpenAI-compatible Adapter。
- `fleetops/agent_runtime`：Agent、RunContext、Budget、RuntimeEvent、Tool 合同、WorkflowRunner 和 AgentRuntime 门面。
- `fleetops/context`：Phase 1 所需最小 ContextPacket、TokenEstimator、确定性选择和安全截断。
- `fleetops/application/services/tool_gateway.py`：最小强制治理入口。
- `fleetops/application/services/tool_executor.py`：超时、取消、有限重试、并发规则。
- 测试 Fake 和 Phase 0 垂直切片所需合同。

### 3.2 本文不包含

- Linux SSH Tool 的业务实现。
- Inventory、Evidence、Policy、Audit 的具体数据库/文件 Adapter；本文只定义 Runtime 需要的 Port。
- FleetOps 的正式 Prompt、Phase 1 完整诊断领域模型和报告展示；本文只固定 Phase 0 Fake 竖切片所需的最小 Schema。
- RAG、Memory、持久化 resume、Web、Kubernetes。

### 3.3 依赖方向

```text
agents/fleetops -> agent_runtime -> llm contracts
               -> application ports/services -> domain

application/services -> agent_runtime public Tool/RunContext contracts
llm/adapters -> openai SDK
application/tool_gateway -> policy/audit/evidence ports
application/tool_executor -> trusted ToolHandler
bootstrap -> all concrete implementations
```

禁止依赖：

- `agent_runtime` 导入 `agents.fleetops`、SSH、数据库、FastAPI、OpenAI SDK。
- `agent_runtime` 导入 `application`；方向只能是 application 实现 agent_runtime 的公开 Protocol。
- `llm` 导入 Runtime ToolCallIntent/ToolExecutionRequest/ToolResult。
- Node 直接导入 ToolHandler 或 AsyncSSH。
- Runtime、Catalog、Agent 使用进程级全局可变实例。

---

## 4. 目标目录与文件清单

按提交切片渐进创建下列文件；没有进入当前切片的目录不创建空壳。增强项文件暂不创建。

```text
pyproject.toml                       # Python 3.13.5、依赖与 pytest 配置
.gitignore                           # .env、虚拟环境、缓存、运行证据/日志
.env.example                         # 无真实凭据的 DeepSeek/Runtime 配置示例

fleetops/
├── llm/
│   ├── __init__.py
│   ├── types.py
│   ├── client.py
│   ├── errors.py
│   └── adapters/
│       ├── __init__.py
│       └── openai_compatible.py
├── agent_runtime/
│   ├── __init__.py
│   ├── agent.py
│   ├── run_context.py
│   ├── budgets.py
│   ├── events.py
│   ├── runtime.py
│   ├── tools/
│   │   ├── __init__.py
│   │   ├── types.py
│   │   ├── catalog.py
│   │   └── invoker.py
│   └── workflow/
│       ├── __init__.py
│       ├── types.py
│       ├── node.py
│       ├── definition.py
│       └── runner.py
├── agents/
│   └── fleetops/
│       ├── __init__.py
│       ├── agent.py                # 唯一产品 Agent 门面
│       ├── state.py                # FleetOpsAgentState
│       ├── schemas.py              # 请求、假设与 DiagnosisReport
│       ├── prompts.py              # Phase 0 诊断 JSON Prompt 与版本
│       ├── nodes.py                # Phase 0 四节点，复杂后再拆包
│       └── workflow.py             # 定义和确定性路由
├── context/                         # Phase 1 再实现，但接口在本指南固定
│   ├── types.py
│   ├── token_counter.py
│   ├── selector.py
│   └── truncator.py
├── application/
│   ├── ports/
│   │   ├── audit.py
│   │   ├── evidence.py
│   │   ├── policy.py
│   │   ├── redaction.py
│   │   └── target_resolver.py
│   └── services/
│       ├── tool_gateway.py
│       └── tool_executor.py
├── config/
│   ├── llm.py
│   └── runtime.py
├── bootstrap/
│   └── runtime.py
├── interfaces/
│   └── cli.py                      # Phase 0 单文件 CLI
└── testing/
    ├── fake_llm.py
    ├── fake_tool.py
    ├── fake_event_sink.py
    └── fake_ports.py

tests/
├── unit/llm/
├── unit/runtime/
├── unit/context/
├── unit/application/
├── contract/
└── e2e/test_fake_vertical_slice.py
```

`__init__.py` 只能导出稳定公开接口，不得像参考代码一样 eager import 所有 Agent、Tool 或创建全局对象。

---

## 5. 通用编码约定

1. Python 3.13.5，所有 I/O 接口为原生 `async`。
2. API、LLM、Tool、Settings 等不可信/跨模块数据边界用 Pydantic v2。
3. Runtime 内部的小型可信值对象优先 `@dataclass(frozen=True, slots=True)`。
4. 枚举使用 `StrEnum`，序列化值固定，禁止依赖 Enum 名称。
5. 时间：持久化/事件使用 UTC aware datetime；预算使用 `time.monotonic()`。
6. ID：使用 `uuid4().hex`；测试允许注入 ID factory/clock。
7. 异常消息不得包含 API key、完整 Prompt、原始远端输出或凭据。
8. `asyncio.CancelledError` 必须原样向上抛出，不得被 `except Exception` 转成普通失败。
9. Runtime 不打印；日志和展示全部通过 EventSink/边界层。
10. MVP 不引入 DI 框架、消息队列、ORM、插件框架和通用 DAG 库。

依赖建议：

```text
pydantic>=2
pydantic-settings>=2
openai>=1
pytest
pytest-asyncio
tiktoken                 # Phase 1 可选
```

`pyproject.toml` 固定 `requires-python = ">=3.13.5"`，并配置 pytest 的 asyncio mode。`.gitignore` 至少排除 `.env`、虚拟环境、`__pycache__`、pytest/类型检查缓存以及本地 Evidence/Audit/Trace 输出；`.env.example` 只保留占位 API key、选定模型/协议和非秘密默认值。参考代码子树中已有的缓存文件不得复制进产品包。Phase 0 不强制 Ruff、mypy、pre-commit 或构建发布流程；先保证一条命令可以运行全部测试。

---

## 6. LLM 子系统详细实现

### 6.1 `fleetops/llm/types.py`

#### 6.1.1 `LLMRole`

固定值：

```text
system | user | assistant | tool
```

不要加入 `summary` Provider 角色。摘要在内部作为普通 system/user 内容投影，Provider 不认识项目私有角色。

#### 6.1.2 `LLMMessage`

Pydantic frozen model，字段：

| 字段 | 类型 | 规则 |
|---|---|---|
| `role` | `LLMRole` | 必填 |
| `content` | `str | None` | assistant 有 tool_calls 时允许 None；其他普通消息必填 |
| `tool_call_id` | `str | None` | 仅 tool 消息允许 |
| `tool_calls` | `tuple[LLMToolCall, ...]` | 仅 assistant 消息允许 |

model validator 必须拒绝：tool 消息没有 `tool_call_id`；非 tool 消息设置 `tool_call_id`；tool call assistant 消息既无 content 又无 tool_calls。

参考 `core/message.py` 的角色和序列化轮廓，但删除 timestamp/metadata。时间属于 RuntimeEvent，不属于 Provider 消息；任意 metadata 不能直接发给 Provider。

`content` 使用 `Field(repr=False)`；`LLMToolCall.arguments_json` 和 `LLMResponse.text` 同样不进入默认 repr，避免 Prompt、模型输出或工具参数在断言/日志中被对象表示意外展开。正常 Provider 序列化仍显式读取字段，不依赖 repr。

#### 6.1.3 `LLMToolCall`

字段：

```text
id: str
name: str
arguments_json: str
```

必须保留原始 JSON 字符串。Adapter 不替模型“修好”参数；Runtime/Gateway 负责 JSON 解析和 Pydantic Schema 校验。

#### 6.1.4 `LLMToolSpec`

字段：

```text
name: str
description: str
input_schema: dict[str, Any]
```

只表达模型可见声明，不包含 Handler、权限对象或 Provider SDK 类型。

#### 6.1.5 `TokenUsage`

字段均为非负整数，缺失时为 0：

```text
input_tokens
output_tokens
total_tokens
```

若 Provider total 缺失，计算 input + output。

#### 6.1.6 `FinishReason`

固定值：

```text
stop | tool_calls | length | content_filter | cancelled | unknown
```

#### 6.1.7 `LLMResponse`

唯一响应类型：

```text
text: str | None
tool_calls: tuple[LLMToolCall, ...] = ()
usage: TokenUsage
finish_reason: FinishReason
model: str
latency_ms: int >= 0
response_id: str | None
```

禁止再创建 `LLMToolResponse`。text 和 tool_calls 可以同时存在。

#### 6.1.8 `ModelCapabilities`

frozen dataclass，字段：

```text
tool_calling: bool
provider_structured_output: bool
streaming: bool
context_window_tokens: int | None
```

它是“当前 Adapter 已配置并验证可用”的能力快照，不通过 base URL 或模型名称猜测。当前 `deepseek-v4-pro` 的能力值由 LLMSettings 显式提供并由 production bootstrap 构造；Phase 0 的诊断 JSON 通过普通文本返回和 Pydantic 校验，因此 `provider_structured_output` 不是启动硬要求。`context_window_tokens` 未确认时允许为 None，Context 仍使用项目自己的保守预算。

#### 6.1.9 `LLMRequest`

```text
messages: tuple[LLMMessage, ...]          # 至少 1 条
tools: tuple[LLMToolSpec, ...] = ()
temperature: float = 0.0                  # MVP 诊断默认确定性
max_output_tokens: int | None = None
tool_choice: Literal["auto", "none", "required"] = "auto"
```

MVP 不暴露任意 Provider kwargs；需要新增参数时先扩展内部合同。

校验：messages 非空；temperature 为 0～2；max_output_tokens 为正数或 None；`tool_choice="required"` 时 tools 必须非空。Adapter 收到 tools 但 `capabilities.tool_calling=false` 时，在网络调用前抛 `LLMCallError(invalid_request)`。

Phase 0/1 不在 `LLMRequest` 中加入 `response_format` 或任意 Provider 专有结构化输出字段。DiagnoseNode 要求 `response.text` 是 JSON object 字符串，按 `json.loads` → Pydantic Schema 的顺序严格校验；不得自动删除 Markdown fence、补括号或修复字段。失败映射为具体 Agent 的稳定错误 `invalid_model_output`，本阶段不透明重试。

### 6.2 `fleetops/llm/errors.py`

定义：

```text
LLMErrorCategory:
  timeout | connection | rate_limit | quota | authentication |
  invalid_request | provider_error
```

`LLMErrorInfo` 字段：

```text
category
safe_message
retryable
status_code: int | None
provider_code: str | None
retry_after_seconds: float | None
```

`LLMCallError(Exception)` 只保存 `info`，`str(error)` 返回 `safe_message`。原始异常可用 `raise ... from exc` 维持本地 traceback，但不得放入 Event payload。

### 6.3 `fleetops/llm/client.py`

唯一 Protocol：

```python
class LLMClient(Protocol):
    @property
    def model_id(self) -> str: ...

    @property
    def capabilities(self) -> ModelCapabilities: ...

    async def generate(self, request: LLMRequest) -> LLMResponse: ...
```

Phase 0 不定义同步、流式和 tool 专用方法。未来流式也应在同一请求语义上产生 RuntimeEvent，不新增 Agent 主循环。

### 6.4 `fleetops/llm/adapters/openai_compatible.py`

MVP 的唯一生产实例固定用于 `deepseek-v4-pro` 和 DeepSeek OpenAI-compatible Chat Completions。文件名保持协议中立是为了隔离 SDK 数据形状，不表示 Phase 0 同时支持其他 Provider 或 Responses API。

可从参考 `OpenAIAdapter` 提取以下实现：

- `AsyncOpenAI(api_key, base_url, timeout)` 客户端创建片段放入生产 bootstrap；Adapter 构造器接收已创建 client，便于合同测试注入 Fake SDK client。
- Chat Completions 的 messages/tools/tool_choice 映射。
- `response.choices[0].message.content/tool_calls` 解析。
- usage 和 latency 计算。

必须按以下算法改写：

```text
generate(request):
  1. 使用构造器注入的 AsyncOpenAI-compatible client；生产 bootstrap 创建真实 client，测试注入 Fake client。
  2. 把 LLMMessage 映射为 dict；不包含 timestamp/metadata。
  3. 把 LLMToolSpec 映射为 OpenAI function schema。
  4. 用 monotonic 记录耗时。
  5. await client.chat.completions.create(model="deepseek-v4-pro", ...)，仅在非 None 时映射 max_tokens
  6. 解析第一个 choice；没有 choice -> provider_error。
  7. tool_calls 原样保存 arguments_json。
  8. 将 Provider finish_reason 映射到内部枚举，未知值 -> unknown。
  9. 返回唯一 LLMResponse。
 10. CancelledError 原样抛出。
 11. 其余 OpenAI 异常按类型/status code 映射为 LLMCallError。
```

错误映射最低要求：

| 条件 | category | retryable |
|---|---|---|
| 请求超时 | timeout | true |
| 网络连接失败 | connection | true |
| HTTP 429 且非 quota | rate_limit | true |
| insufficient_quota | quota | false |
| HTTP 401/403 | authentication | false |
| HTTP 400/422 | invalid_request | false |
| HTTP 5xx | provider_error | true |
| 其他 | provider_error | false |

读取 Retry-After 时优先响应头；无法解析则 None。禁止通过 base URL 自动猜 Adapter。禁止打印“正在调用模型”。禁止 `last_call_stats` 共享可变字段；统计只存在于响应和本次 RunContext。模型名最终来自经校验的 `LLMSettings.model`，其 MVP 默认值为 `deepseek-v4-pro`；上面伪代码中的字面量用于标明已确认选型，不允许请求层任意覆盖模型。

### 6.5 `fleetops/testing/fake_llm.py`

实现脚本化 Fake：

```text
responses: deque[LLMResponse | Exception]
requests: list[LLMRequest]
model_id: str
capabilities: ModelCapabilities
generate(request): 记录 request，弹出并返回/抛出下一项
```

队列耗尽时抛 `AssertionError`，帮助测试发现多余 LLM 调用。支持可选 `asyncio.Event`，用于并发隔离和取消测试。

---

## 7. Agent、RunContext 与 Budget

### 7.1 `agent_runtime/agent.py`

#### `AgentDescriptor`

frozen dataclass：

```text
agent_id: str
name: str
version: str
description: str
```

#### `Agent` Protocol

```python
class Agent(Protocol[RequestT, ResultT]):
    @property
    def descriptor(self) -> AgentDescriptor: ...

    async def run(self, request: RequestT, context: RunContext) -> ResultT: ...
```

不得提供 History、Tool、Memory、Trace、Session 默认实现。不得建立 `BaseAgent`。

### 7.2 `agent_runtime/run_context.py`

#### `RunSpec`

frozen dataclass：

```text
agent_id
agent_version
workflow_id
workflow_version
environment_id
model_id
tool_names: tuple[str, ...]       # 已排序、单次运行冻结
prompt_version
policy_version
```

Phase 0 不要求 tool schema hash；字段可在持久化 resume 前增加，但不得改变已开始运行。

#### `CancellationToken`

内部持有 `asyncio.Event`：

```text
cancel(): event.set()
is_cancelled: bool
raise_if_cancelled(): 若已取消，raise asyncio.CancelledError
wait(): await event.wait()
```

#### `RunContext`

每次请求新建，非 frozen dataclass：

```text
run_id: str
actor_id: str
spec: RunSpec
budget: BudgetTracker
cancellation: CancellationToken
events: EventEmitter
```

不允许放：消息历史、FleetOps 诊断字段、SSH Client、数据库连接、当前工具 Handler。

提供 `RunContext.create(...)` 便利构造器生成 run_id。单调时间只由 `BudgetTracker` 持有，避免两套开始时间漂移；测试必须允许直接传固定 run_id，并为 BudgetTracker 注入 fake clock。

### 7.3 `agent_runtime/budgets.py`

#### `BudgetLimits`

frozen dataclass，默认值仅供 Demo：

```text
max_steps = 12
max_llm_calls = 6
max_tool_calls = 30
max_wall_seconds = 120.0
max_tokens: int | None = None
```

所有值必须大于 0；None 表示不使用 token 上限。

#### `BudgetTracker`

请求级可变对象：

```text
steps
llm_calls
tool_calls
tokens
started_monotonic
clock: Callable[[], float]
```

方法：

```text
check_wall_time()
remaining_wall_seconds() -> float
consume_step(count=1)
consume_llm_call(count=1)
consume_tool_call(count=1)
add_tokens(count)
snapshot() -> BudgetSnapshot
```

`consume_step/llm_call/tool_call` 必须“先判断下一次是否越界，再增加”；越界抛 `BudgetExceeded(dimension, limit, used)`。`add_tokens` 不同：usage 在调用完成后才知道，因此先记录真实累计值，再在超过上限时抛出，BudgetSnapshot 必须保留实际已消耗 token。wall time 在每个 Node、LLM 和 Tool 调用前后检查；Runner 还必须用 `remaining_wall_seconds()` 包裹 Node await，使 wall-clock 成为硬上限，而不是等到下一节点才发现超时。

不要从参考 `ExecutionContext` 复制任意 metadata 字典；预算字段必须显式。

---

## 8. RuntimeEvent

### 8.1 `agent_runtime/events.py`

先在本文件定义 JSON 类型别名，供 Event 和 Workflow metadata 复用：

```python
type JSONScalar = str | int | float | bool | None
type JSONValue = JSONScalar | list[JSONValue] | dict[str, JSONValue]
```

Workflow 的 `metadata` 从本模块导入 `JSONValue`；不要在多个文件各写一份不一致的递归类型。

#### `RuntimeEventType`

Phase 0/1 初始固定集合：

```text
run_started
run_completed
run_failed
run_cancelled
budget_exceeded
node_started
node_completed
llm_started
llm_completed
llm_failed
tool_proposed
tool_started
tool_completed
tool_denied
context_packet_dropped
```

不要添加 FleetOps 专有的“根因”“反思”等事件。它们可作为 node metadata。

#### `RuntimeEvent`

frozen dataclass：

```text
type: RuntimeEventType
run_id: str
sequence: int
occurred_at: datetime             # UTC aware
payload: Mapping[str, JSONValue]
```

payload 只能包含可 JSON 序列化、已经脱敏的数据。不得放异常对象、Provider Response、Secret、原始日志和 Pydantic 类对象。

#### `EventSink`

```python
class EventSink(Protocol):
    async def emit(self, event: RuntimeEvent) -> None: ...
```

#### `EventEmitter`

- 每个 RunContext 独立实例。
- 内部 sequence 从 1 增长。
- 用一个 `asyncio.Lock` 保护 sequence 和 emit，保证同一 run 的事件顺序。
- Sink 失败策略由构造参数决定：Phase 0 内存 Sink 传播失败；JSONL Trace Sink 未来使用 best-effort wrapper。Audit 不通过此机制实现。

#### `CompositeEventSink`

按配置顺序逐一 await，保证顺序；Phase 0 不并发 fan-out。某个 best-effort sink 的异常由其自己的 wrapper 吞掉并记录本地日志，Composite 不自行判断重要性。

参考 `core/lifecycle.py` 的 Enum/dataclass/to_dict 可以小改复用；`core/streaming.py` 的 SSE/JSONL 转换只能消费本 RuntimeEvent，不保留 StreamEventType。

---

## 9. Tool 合同

### 9.1 `agent_runtime/tools/types.py`

#### 枚举

```text
ToolStatus: success | partial | failed | denied | cancelled
ToolRisk: low | medium | high
ToolErrorCategory:
  validation | permission | timeout | transport |
  remote_execution | internal | cancelled
```

“服务停止”“端口未监听”等是成功采集到的业务事实，不是 Tool failed，也不计入熔断。

Python Task/RunContext 的控制面取消始终抛 `CancelledError`，不转换为 ToolResult。`ToolStatus.cancelled` 只用于已经形成的批量/逐目标结果，例如底层远端系统明确报告某个目标任务被取消；不能用它吞掉当前 Python Task 的取消。

#### `ToolErrorInfo`

frozen dataclass：

```text
code: str
category: ToolErrorCategory
safe_message: str
retryable: bool
```

#### `ToolTiming`

```text
duration_ms: int
attempts: int = 1
```

#### `TargetResult`

```text
target_id: str
status: ToolStatus
data: Mapping[str, JSONValue]
error: ToolErrorInfo | None
```

#### `ToolResult`

frozen dataclass：

```text
status: ToolStatus
summary: str                         # 允许进入模型的治理后文本
data: Mapping[str, JSONValue]
error: ToolErrorInfo | None
timing: ToolTiming
target_results: tuple[TargetResult, ...] = ()
evidence_refs: tuple[str, ...] = ()
raw_output_ref: str | None = None    # 指向已脱敏 Canonical Evidence
truncated: bool = False
```

校验规则：failed/denied 必须有 error；success 不允许 error；cancelled 的 category 必须是 cancelled；partial 可以有部分错误和可用 data。

提供 `success()`、`partial()`、`failed()`、`denied()`、`cancelled()` 工厂方法。可以借用参考 `ToolResponse` 工厂方法写法，但不得复制其不完整字段。

#### `ToolDefinition`

frozen dataclass：

```text
name: str
description: str
input_model: type[BaseModel]
output_model: type[BaseModel]
read_only: bool
concurrency_safe: bool
exclusive: bool
idempotent: bool
risk: ToolRisk
timeout_seconds: float
max_attempts: int = 1
```

构造校验：

- name 仅允许 `[a-z][a-z0-9_.-]{2,63}`。
- timeout > 0；`1 <= attempts <= 3`。
- `read_only=false` 时强制 `concurrency_safe=False`、`exclusive=True`、`max_attempts=1`；不是依赖调用方记住“默认值”。
- `max_attempts > 1` 只允许 read_only 且 idempotent。

ToolDefinition 不包含静态 `requires_approval`。是否需要审批由 Policy 根据 actor、environment、target 和规范化参数动态决定，避免一个布尔字段错误覆盖环境差异。

方法 `to_llm_spec()` 使用 `input_model.model_json_schema()` 产生 LLMToolSpec。禁止手工维护字符串类型映射和从 docstring 猜安全元数据。

#### `ToolCallIntent`

frozen dataclass：

```text
call_id: str
tool_name: str
arguments_json: str
requested_by_model: bool = True
```

`arguments_json` 必须从 repr 隐藏。它由 `LLMToolCall` 或确定性 Node 构造，仍未解析、未授权、尚未生成目标集合。不要称为“已校验执行请求”。

#### `ToolExecutionRequest`

Gateway 校验后生成：

```text
intent: ToolCallIntent
definition: ToolDefinition
input: BaseModel
target_ids: tuple[str, ...]
```

### 9.2 `agent_runtime/tools/catalog.py`

实现定义专用的 `ToolCatalog`：

```text
__init__(definitions: Iterable[ToolDefinition])
get_definition(name) -> ToolDefinition | None
definitions() -> tuple[ToolDefinition, ...]
snapshot() -> ToolsetSnapshot
```

`ToolRegistration` = definition + handler，只是 bootstrap 输入类型，不由 Catalog 保存。Catalog 构造时完成全部定义注册，之后不可变；不提供 register/unregister/clear。重名直接抛 `DuplicateToolError`，错误中包含冲突名称，不覆盖。

`ToolsetSnapshot`：

```text
definitions: tuple[ToolDefinition, ...]   # 按 name 排序
names: tuple[str, ...]
```

Phase 0 不计算 hash。Catalog 不保存 Handler、不执行、不缓存业务结果、不保存请求状态、不创建 global instance。

进入 Phase 2 写操作前，`ToolDefinition`/snapshot 必须增加稳定工具版本与 Schema Hash，并纳入 ActionPlan Hash；这不是 Phase 0 字段，也不得在缺少版本绑定时开放写工具。

### 9.3 `agent_runtime/tools/invoker.py`

```python
class ToolInvoker(Protocol):
    async def invoke(
        self,
        intent: ToolCallIntent,
        context: RunContext,
    ) -> ToolResult: ...
```

Runtime 和 Node 只能依赖此 Protocol。

#### Handler 合同

```python
class ToolHandler(Protocol):
    async def __call__(
        self,
        request: BaseModel,
        execution: ToolExecutionContext,
    ) -> ToolHandlerOutput: ...
```

`ToolExecutionContext` 只包含 run_id、actor_id、environment_id、target_ids 和 attempt，不包含 Gateway、Catalog 或任意 Service Locator。

Handler/Infrastructure 不直接抛裸 `TimeoutError` 表达下游错误；下游连接/读取超时统一映射为项目 `TransportError` 并携带安全分类。Executor 自己的 `asyncio.wait_for` 到期才映射为 Tool timeout，避免把 Handler 主动抛出的同名异常误判为调度超时。

`ToolHandlerOutput`：

```text
data: Mapping[str, Any]                 # Handler 边界输入，Executor 校验后转 JSON-safe
model_text: str
raw_output: str | None
target_results: tuple[TargetResult, ...]
```

`raw_output` 字段实现时必须 `repr=False`，避免调试对象表示直接泄露远端文本。Handler 不返回 denied/approval/audit 状态；这些由 Gateway 决定。Handler 的结构化 data 仍视为不可信边界数据，必须经 output_model 校验并转换为 JSON-safe 值。

`ToolExecutionOutcome` 是 Executor 到 Gateway 的内部结果，定义在 `tool_executor.py`：

```text
status: success | partial | failed
output: ToolHandlerOutput | None
error: ToolErrorInfo | None
timing: ToolTiming
```

Executor 不产生 denied；取消通过 CancelledError 传播。success 必须有 output 且无 error，failed 必须有 error。

若 Handler 返回逐目标结果，Executor 按确定性规则汇总：全部目标 success -> success；至少一个 success 且至少一个 failed/cancelled -> partial；全部目标失败 -> failed，并生成稳定 `all_targets_failed` 聚合错误。Handler 不得返回 denied，授权拒绝只由 Gateway 产生。业务负事实仍按 success data 表达，不参与该失败汇总。

---

## 10. Workflow

### 10.1 `workflow/types.py`

```text
RunStatus: completed | failed | budget_exceeded
END = "__end__"
```

`NodeResult[StateT]` frozen dataclass：

```text
state: StateT
route: str
metadata: Mapping[str, JSONValue] = {}
```

实现必须使用 `field(default_factory=dict)`，不得把可变 `{}` 作为 dataclass 默认值。

`RunOutcome[StateT]`：

```text
status: RunStatus
state: StateT
last_node: str | None
error_code: str | None
error_message: str | None
budget: BudgetSnapshot
```

error_message 必须是安全消息。

### 10.2 `workflow/node.py`

```python
class WorkflowNode(Protocol[StateT]):
    async def run(
        self,
        state: StateT,
        context: NodeContext,
    ) -> NodeResult[StateT]: ...
```

Node 按可独立验收的语义结果划分，不按函数长度、模型调用次数或工具数量机械划分。每个 Node 的合同至少包括：接收的 State、产生的新 State、可能返回的 route、可观察的外部效果和稳定错误语义。请求级数据只通过 State/RunContext 流转；Node 实例只持有启动时注入的稳定依赖和不可变配置。

工作流是跨语义阶段控制流的唯一事实源。影响 State、共享预算、外部效果、恢复位置或完成判断的分支与迭代，以 NodeResult 和 Workflow route 返回 Runner；局部过程的边界是服务于同一语义结果，且不产生独立的恢复与路由语义。这样节点实现可以复杂，但运行语义仍然统一可见。

Node 的可替换性以合同兼容为准：替换实现必须保持下游依赖的 State、route、效果和错误语义，并通过节点合同与工作流场景测试；合同发生变化时更新 Workflow 版本。Node 需要复用的确定性逻辑优先下沉为 Application Service 或函数，避免通过扩大通用 Node 接口传播领域差异。

`NodeContext` 包含：

```text
run: RunContext
tools: ToolInvoker
_llm: LLMClient                    # 私有，只能通过 call_llm 使用
```

公开方法：

```python
async def call_llm(self, request: LLMRequest) -> LLMResponse: ...
```

固定算法：检查 cancellation/wall time；`consume_llm_call()`；发 `llm_started`（只记录消息数、工具数和模型 ID，不记录完整 Prompt）；调用 `_llm.generate()`；再次检查 wall time；记录 usage token；发 `llm_completed`。若 `add_tokens` 因记录后的真实累计值超限而抛 BudgetExceeded，`call_llm` 必须先补发带实际 usage 和 `over_budget=true` 的 `llm_completed`，再继续抛出，使已完成调用仍可观察且只发一次 completed。发生 `LLMCallError` 时发只有 category/status 的 `llm_failed` 后继续抛出；CancelledError 原样抛出。Node 不得在 `call_llm()` 外再次消费同一次 LLM 预算。

不得把 `_llm` 暴露为公共属性，避免各 Node 遗漏预算和事件。NodeContext 不得包含具体 Catalog、Handler、SSH、Repository。Node 需要业务服务时，由具体 Agent 在构造 Node 时注入，而不是放入通用 NodeContext。

### 10.3 `workflow/definition.py`

`WorkflowDefinition` frozen dataclass：

```text
workflow_id
version
entry_node
nodes: Mapping[str, WorkflowNode]
routes: Mapping[tuple[node_name, route], next_node_or_END]
```

构造时验证：

1. entry 存在。
2. route 的源节点存在。
3. route 的目标为 END 或已注册节点。
4. 不允许空节点名和 END 被注册为普通节点。
5. Phase 0 不做静态“所有路径必达终态”分析，依靠步数预算兜底。

WorkflowDefinition 表达一个用例允许的状态迁移，不是要求每次请求遍历全部节点的步骤清单。请求差异和运行结果差异通过预先声明的分支表达；完成定义相同的变化扩展现有 Workflow，业务状态、完成条件或安全边界不同的变化使用独立 Workflow。运行中不得根据模型输出动态创建节点或路由；模型结果只能由具体 Agent 代码映射到定义中已有的 route。

### 10.4 `workflow/runner.py`

唯一控制循环按下列伪代码实现：

```text
run(definition, initial_state, node_context):
  current = definition.entry_node
  state = initial_state
  last_node = None

  try:
    cancellation.raise_if_cancelled()
    emit run_started
    while current != END:
      cancellation.raise_if_cancelled()
      budget.check_wall_time()
      budget.consume_step()

      last_node = current
      emit node_started(node=current)

      result = await run_node_with_wall_budget(
          definition.nodes[current], state, node_context, budget
      )
      budget.check_wall_time()
      state = result.state

      emit node_completed(node=current, route=result.route, metadata=result.metadata)

      key = (current, result.route)
      if key not in routes:
         raise UnknownRouteError(current, result.route)
      current = routes[key]

    emit run_completed
    return RunOutcome(COMPLETED, state, last_node, budget snapshot)

  except CancelledError:
    emit run_cancelled
    raise
  except BudgetExceeded as exc:
    emit budget_exceeded(dimension, limit, used)
    return RunOutcome(BUDGET_EXCEEDED, state, last_node, safe error)
  except Exception as exc:
    emit run_failed(error_code=stable code)
    return RunOutcome(FAILED, state, last_node, safe error)
```

规则：

- 不在失败时自动重跑 Node。
- 不捕获后继续运行未知状态。
- Node 返回的 state 是下一节点唯一事实源。
- Runner 不解释 FleetOps 业务，不拼 Prompt，不执行 Tool。
- 非流式调用等待 RunOutcome；流式展示订阅同一 EventSink，禁止第二个 stream runner。
- 运行取消不返回 `RunOutcome(CANCELLED)`：Runner 发出 `run_cancelled` 后原样抛出 `asyncio.CancelledError`，由 CLI/API 边界转换为用户可读状态。
- `run_node_with_wall_budget` 使用剩余 wall time 限制 Node；只有计时器自身到期才转换为 `BudgetExceeded(wall_seconds)`。Node 主动抛出的 `TimeoutError` 必须保留为普通 Node 失败，不能误报为总预算耗尽。

### 10.5 `agent_runtime/runtime.py`

`AgentRuntime` 只是组合门面：

```text
runner: WorkflowRunner
llm: LLMClient
tools: ToolInvoker
```

方法：

```python
async def run_workflow(definition, initial_state, context) -> RunOutcome:
    node_context = NodeContext(run=context, _llm=self.llm, tools=self.tools)
    workflow_task = asyncio.create_task(
        runner.run(definition, initial_state, node_context)
    )
    cancel_waiter = asyncio.create_task(context.cancellation.wait())
    # 等待 workflow 或 token；token 先完成时取消 workflow_task 并等待
    # Runner 发布 run_cancelled 后继续传播 CancelledError。
    return await _await_workflow_or_cancel(workflow_task, cancel_waiter)
```

`_await_workflow_or_cancel` 必须在任一分支完成后取消并 await 另一任务，避免后台 Task 泄漏；外部直接取消 `run_workflow` 时也必须取消 workflow_task。不从环境变量创建依赖，不保存当前运行状态，不拥有共享 Budget/EventSink。

运行准入校验：`context.spec.workflow_id/version` 必须与传入 definition 一致，`context.spec.model_id` 必须与注入 LLMClient 的 `model_id` 一致；工具快照一致性由 bootstrap/new_run_context 校验。任一不一致在发出 `run_started` 前以稳定配置错误拒绝。

---

## 11. ToolGateway 与 ToolExecutor

### 11.1 必需 Ports

#### `TargetResolver`

```python
async def resolve(
    definition: ToolDefinition,
    validated_input: BaseModel,
    run: RunContext,
) -> tuple[str, ...]
```

负责把 service/host 等输入解析为 Inventory 中登记的稳定 target ID。未知目标或空目标集合抛 `TargetResolutionError`。

#### `PolicyEvaluator`

返回 `PolicyDecision`。使用单一 disposition，避免 `allowed` 与 `requires_approval` 形成无效组合：

```text
disposition: allow | deny | require_approval
reason_code: str
safe_reason: str
```

Phase 0 只允许 read-only；写工具返回 `disposition=require_approval` 或 `deny`，均不执行。

Protocol 签名固定：

```python
@property
def version(self) -> str: ...

async def evaluate(
    actor_id: str,
    environment_id: str,
    definition: ToolDefinition,
    target_ids: tuple[str, ...],
    validated_input: BaseModel,
) -> PolicyDecision
```

#### `AuditPort`

```python
async def append(record: AuditRecord) -> None
```

Audit 是 Gateway 强制依赖，不是 Runtime EventSink。Phase 0 至少记录 proposed、denied、started、completed/failed。进入 Phase 2 前扩展 authorized、execution_started、verification 等写操作事件，并实现写前同步持久化；不得用当前 Phase 0 枚举直接开放写操作。

Phase 0 的 `AuditRecord` 是工具审计 Pydantic frozen model：

```text
event: proposed | denied | started | completed | failed
occurred_at: UTC datetime
run_id
call_id
actor_id
environment_id
tool_name
target_ids: tuple[str, ...]
arguments_digest: str                # 规范化输入 SHA-256，不默认保存完整参数
status: str | None
error_code: str | None
```

arguments digest 使用 `model_dump(mode="json")`、稳定键排序和紧凑 JSON 计算；审批阶段需要完整 ActionPlan 时由独立审批存储保存，不把敏感参数塞进普通 RuntimeEvent。

它不是产品全部诊断审计。进入 Phase 1 时，由 Application 层在运行结束追加 diagnosis summary record，记录 actor、model/prompt/workflow/policy 版本、目标、关键 Evidence 引用和结果状态，以满足产品纲领的诊断审计要求；该记录可以复用 RunSpec/RunOutcome 字段，但仍通过强制 AuditPort 写入，不能用可关闭 Trace 代替。不要把这项产品逻辑塞进通用 WorkflowRunner。

#### `EvidencePort`

`EvidenceMetadata` 是 Pydantic frozen model：

```text
collected_at: UTC datetime
content_type: str
truncated: bool
```

```python
async def save_tool_output(
    run_id: str,
    tool_name: str,
    target_ids: tuple[str, ...],
    sanitized_data: JSONValue,
    sanitized_raw_output: str | None,
    sanitized_target_results: tuple[TargetResult, ...],
    metadata: EvidenceMetadata,
) -> EvidenceRef
```

`EvidenceRef` 在 Runtime 边界只是 `NewType("EvidenceRef", str)`。传入的一定是脱敏后的 Canonical Evidence；未脱敏原文不进入普通 EvidenceStore。

`save_tool_output` 的参数语义固定为：output_model 校验并 `model_dump(mode="json")` 后递归脱敏的 `sanitized_data`、脱敏后的 `sanitized_raw_output`、已脱敏逐目标结果，以及来源/目标/时间/截断 metadata。Adapter 负责生成内容哈希和不可变 EvidenceRef；不得接收 Handler 原始对象或未脱敏字符串。

#### `Redactor`

位于 `application/ports/redaction.py`：

```python
class Redactor(Protocol):
    def redact(self, text: str) -> str: ...
```

Phase 0 的具体实现由 bootstrap 注入，至少处理配置给出的固定 secret 值、Bearer token、常见 API key 和私钥块。Redactor 自身不得记录输入原文；测试使用确定性 FakeRedactor。Gateway 在 Evidence、RuntimeEvent、ToolResult summary 和 Audit 之前统一调用它。

### 11.2 `application/services/tool_executor.py`

`ToolExecutor` 构造参数：启动时冻结的 `Mapping[str, ToolHandler]`、`max_concurrent_tools`、clock，以及可选 sleep function。Executor 不依赖 ToolCatalog；bootstrap 必须校验 Handler 名称集合与 Catalog 定义集合完全一致。

执行算法：

```text
execute(request, run_context):
  definition = request.definition
  handler = handlers.get(name); missing -> internal failed
  attempts = definition.max_attempts

  for attempt in 1..attempts:
    cancellation.raise_if_cancelled()
    budget.check_wall_time()
    emit tool_started(name, targets, attempt)

    try:
      output = await asyncio.wait_for(
          handler(validated_input, execution_context),
          timeout=definition.timeout_seconds
      )
      validated = definition.output_model.model_validate(output.data)
      normalized_data = validated.model_dump(mode="json")
      return ToolExecutionOutcome(success, output with normalized_data, no error, timing)
    except CancelledError: raise
    except TimeoutError/TransportError as exc:
      if not retryable(definition, exc, attempt): return failed ToolExecutionOutcome
      await bounded_backoff(attempt)
    except OutputValidationError: return internal failed ToolExecutionOutcome; never retry
    except Exception: return internal failed ToolExecutionOutcome with generic safe message
```

重试条件必须同时满足：

- read_only。
- idempotent。
- 当前 attempt < max_attempts。
- 错误属于 timeout 或 transport。

默认 backoff：0.2s、0.5s；`max_attempts` 总次数不超过 3（即最多 2 次重试）。MVP 不做熔断。

并发规则不由单次 `execute()` 自动猜测。需要批量执行时提供 `execute_batch(requests, run_context)`：

- 全部 definition read_only=true。
- 全部 concurrency_safe=true。
- 全部 exclusive=false。
- target 集合互不冲突。
- 满足以上条件后使用 Semaphore；否则保持输入顺序串行。

`max_concurrent_tools` 只限制同时执行的逻辑 ToolExecutionRequest。单个 Handler 内部访问多个主机时，还必须经过 Phase 1 AsyncSSH/RemoteAccess Adapter 的独立 `max_concurrent_hosts` 限制；两者是不同层级，不互相冒充。

### 11.3 `application/services/tool_gateway.py`

Gateway 是 `ToolInvoker` 的唯一产品实现。严格按此顺序：

`max_tool_calls` 统计进入 Gateway 的逻辑调用意图，因此 validation/denied 也占一次预算；Executor 内部重试不重复消费该计数，实际 attempts 记录在 ToolTiming，并继续受 wall-clock 上限约束。

```text
1. cancellation + wall budget 检查
2. budget.consume_tool_call()
3. emit tool_proposed
4. 从本次 RunSpec.tool_names 检查工具可见性
5. Catalog 查 ToolDefinition；不存在 -> failed/not_found
6. json.loads(arguments_json)；必须得到 object
7. definition.input_model.model_validate(arguments)
8. TargetResolver.resolve()；目标必须来自 Inventory
9. 计算规范化参数 digest；Audit proposed（此时已有稳定 targets）
10. PolicyEvaluator.evaluate()
11. disposition=deny/require_approval -> Audit denied，返回 denied；Phase 0 不暂停执行
12. Audit started；写入失败不得调用 Handler
13. ToolExecutor.execute()
14. 对 output.model_text/raw_output、normalized_data 和 target_results.data 中的所有字符串递归 redaction
15. sanitized_data + sanitized raw + sanitized target_results 保存 Evidence；不得再次执行 output_model 校验
16. 生成 ToolResult，summary 和 data 只使用已脱敏值
17. Audit completed/failed
18. emit tool_completed/tool_denied
19. 返回 ToolResult
```

关键语义：

- JSON/Pydantic 错误 -> `ToolStatus.FAILED + category=validation`。
- 未授权目标/策略拒绝 -> `DENIED + permission`。
- 需要审批但当前阶段不支持暂停 -> `DENIED + code=approval_required`，不等同于策略拒绝。
- 取消 -> 抛 CancelledError；Runner 统一处理，不伪装 failed。
- Handler 报“服务 inactive”但命令成功 -> SUCCESS，data 中 `active=false`。
- Evidence 保存失败：只读 MVP 返回 PARTIAL，明确 evidence 缺口；写操作阶段必须 fail closed。
- Audit proposed/denied/started 失败：Phase 0 只读默认 fail closed；写操作始终 fail closed。执行完成后的 Audit outcome 失败时，只读结果降为 partial；写操作阶段标记为需要人工核对，不能伪装成完整成功。

Gateway 不允许 Node 传入 Handler，不允许模型选择关闭 Policy/Audit/Evidence。

---

## 12. 最小 Context（Phase 1）

### 12.1 `context/types.py`

```text
ContextKind: instruction | task | inventory | evidence | history | knowledge
TrustLevel: trusted | untrusted
Sensitivity: public | internal | restricted
```

`ContextPacket` frozen dataclass：

```text
packet_id
kind
content
priority: int                    # 数字越小越优先
required: bool
trust
sensitivity
source_id
source_version: str | None
occurred_at: datetime | None          # UTC aware；无真实发生时间时为 None
entity_ids: tuple[str, ...]
evidence_ref: str | None
estimated_tokens: int
truncatable: bool
```

### 12.2 `context/token_counter.py`

从参考 TokenCounter 小改：

- 定义 `TokenEstimator` Protocol：`count_text(text) -> int`。
- `TiktokenEstimator` 接收 encoding/model。
- 降级估算不能统一 `len/4`：ASCII 可按 4 chars/token，CJK 字符按 1 char/token，最终向上取整并至少为 1。
- 缓存使用有界 `functools.lru_cache(maxsize=4096)`，不使用无限 dict。
- Phase 0 不创建 Context 模块；进入 Phase 1 时先用 `HeuristicTokenEstimator`，不让 tiktoken 阻塞真实只读链路。

### 12.3 `context/selector.py`

Phase 1 不复制参考关键词相关性/MMR。确定性算法：

Selector 返回 `ContextSelectionResult(selected, dropped)`；`dropped` 包含 packet_id 和稳定 reason code。通用 context 模块不导入 EventEmitter，具体 FleetOps ContextAssembler/Node 根据 dropped 记录发布 RuntimeEvent。

```text
1. 接收显式 `allow_restricted: bool`，不得从模型名猜权限。
2. sensitivity=restricted 且无发送权限：required packet 抛 `ContextAccessError`；非 required packet 加入 dropped 记录。
3. required packet 按 priority、packet_id 排序，全部放入；若 required 已超预算，抛 ContextBudgetError。
4. 其余 packet 按 priority、packet_id 排序。
5. 能完整放入则加入。
6. 放不下且 truncatable=true，则用 Truncator 生成剩余预算内片段。
7. 放不下且不可截断则加入 dropped 记录。
8. Structure 固定分区：Instructions、Task、Inventory、Evidence、Other Context。
9. untrusted 内容放入明确标签，不与系统规则混合。
```

不得因为语义相关性低丢弃 required Evidence。RAG 相关性排序属于 KnowledgeRetriever，不属于通用 ContextSelector。

### 12.4 `context/truncator.py`

可复用参考 head/tail/head_tail 思路，但实现必须同时满足字符/字节/token预算。

默认策略：日志用 tail；配置摘要用 head_tail；其他用 head。无论方向，都在预览中加入：

```text
[TRUNCATED original_bytes=... evidence_ref=...]
```

顺序：

```text
raw Tool output
-> redaction
-> Canonical Evidence 保存
-> 依据 byte/token 生成 model preview
```

禁止 Truncator 自己创建任意文件名或保存未脱敏原文。单行超长时必须按 UTF-8 安全边界截断，不能只切行。

---

## 13. Phase 0 Fake 垂直切片

### 13.1 产品入口与最小 Schema

`fleetops/agents/fleetops/schemas.py` 定义跨边界 Pydantic frozen model：

```text
FleetOpsRequest:
  query: str                         # 非空
  environment_id: str               # 非空

DiagnosisHypothesis:
  cause: str
  confidence: float                 # 0..1
  supporting_evidence_refs: tuple[str, ...]
  opposing_evidence_refs: tuple[str, ...]

CollectionGap:
  target_id: str | None
  code: str
  safe_message: str

DiagnosisReport:
  query: str
  environment_id: str
  target_ids: tuple[str, ...]
  hypotheses: tuple[DiagnosisHypothesis, ...]
  evidence_refs: tuple[str, ...]
  unknowns: tuple[str, ...]
  recommendations: tuple[str, ...]
```

Phase 0 的 DiagnoseNode 要求 `LLMResponse.text` 是一个符合诊断输出 Schema 的 JSON object；严格 `json.loads` 后再 Pydantic 校验。非法 JSON、Markdown fence、缺字段或类型错误统一进入 `invalid_model_output` 确定分支，不在 Adapter 或 Node 中猜测修复。

`prompts.py` 只定义当前诊断 Prompt 和稳定 `PROMPT_VERSION = "phase0-v1"`；RunSpec.prompt_version 必须来自该常量。Prompt 变更需要同步版本和相关快照测试，不建立 Prompt 管理框架。

`FleetOpsAgent` 实现唯一产品 `Agent.run(request, context) -> RunOutcome[FleetOpsAgentState]`，负责创建 initial state 并调用 `AgentRuntime.run_workflow()`；不保存请求级状态。运行前验证 RunSpec 的 agent_id/version 与 descriptor 一致，且 request.environment_id 与 RunSpec.environment_id 一致；不一致在 run_started 前拒绝。所有正常终止路径（包括范围无效、采集失败和模型输出非法）都由 ReportNode 写入 `state.report`。`interfaces/cli.py` 只负责参数解析、创建 RunContext、调用 Agent 和渲染 DiagnosisReport，取消时在边界捕获 `CancelledError`，不复制工作流。

### 13.2 最小 FleetOps State

具体 Agent 可以先定义：

```text
query: str
environment_id: str
candidate_services: tuple[str, ...]
target_ids: tuple[str, ...]
evidence_refs: tuple[str, ...]
observations: tuple[Mapping, ...]
hypotheses: tuple[DiagnosisHypothesis, ...]
collection_gaps: tuple[CollectionGap, ...]
diagnosis_error_code: str | None
report: DiagnosisReport | None
```

State 使用 Pydantic frozen model 或 frozen dataclass；Node 用 `model_copy(update=...)`/`replace()` 返回新状态，避免共享可变 list。

### 13.3 四个节点

#### ScopeNode

- Phase 0 可用确定性解析或 FakeLLM。
- 标准 Phase 0 E2E 固定使用确定性 Scope，因此整条脚本只调用一次 LLM（DiagnoseNode）。
- 输出 candidate service/target。
- 真实阶段必须经 InventoryService 校验。
- routes：`scoped` 或 `invalid_scope`。

#### CollectNode

- 创建一个固定 Fake `ToolCallIntent`。
- `await context.tools.invoke()`。
- success/partial：把 Evidence/observation 加入 state。
- failed/denied：记录结构化缺口，不把错误字符串当事实。
- routes：`collected` 或 `collection_failed`。

#### DiagnoseNode

- 只通过 `await context.call_llm(request)` 调用模型，由 NodeContext 消费一次 LLM 预算并发布事件。
- 发 LLMRequest，要求返回 JSON object；Phase 0 Fake 返回固定 JSON 文本。
- 严格解析并校验为具体 Agent Schema；失败设置 `diagnosis_error_code=invalid_model_output`，不透明重试。
- routes：`diagnosed`、`insufficient_evidence` 或 `invalid_model_output`。

#### ReportNode

- 纯函数式生成 DiagnosisReport。
- 不再调用模型。
- routes：`done`。

### 13.4 工作流定义

```text
entry = scope
(scope, scoped) -> collect
(scope, invalid_scope) -> report
(collect, collected) -> diagnose
(collect, collection_failed) -> report
(diagnose, diagnosed) -> report
(diagnose, insufficient_evidence) -> report
(diagnose, invalid_model_output) -> report
(report, done) -> END
```

该图是 Phase 0 诊断用例的最小允许路径，不是 FleetOps 所有请求永久共用的线性流程。它已经允许范围无效、采集失败和模型输出无效时跳过不再必要的阶段并形成报告。Phase 0 不建设通用意图路由器；后续请求若与诊断共享业务状态和完成定义，应通过有版本的分支扩展表达，若完成定义或安全边界不同，则装配独立 Workflow。

Phase 0 将证据不足收敛到 Report，以证明终止语义。Phase 1 只有在真实场景需要追加调查时，才把有限迭代表达为显式 Workflow route，并继续由同一 Runner 计入步骤、模型、工具和 wall-clock 预算，保持跨阶段控制权单一。

---

## 14. 测试规范

没有对应测试的复用代码不得合并。测试不得访问网络，除 Adapter 合同的显式集成测试外。

### 14.1 LLM 单元测试

1. Message validator 拒绝非法 role/tool_call 组合。
2. 同一 LLMResponse 可同时包含 text 和 tool_calls。
3. OpenAI adapter 正确映射普通文本、tool calls、usage、finish reason。
4. tool arguments 保留原始 JSON，不在 Adapter 中类型修复。
5. 401、429、quota、timeout、5xx 映射正确。
6. 错误和 RuntimeEvent 不包含 api_key。
7. CancelledError 原样传播。
8. Fake 队列耗尽时失败，能够发现额外模型调用。
9. `deepseek-v4-pro` Chat Completions 的 `model`、`max_tokens`、messages 和 tools 映射正确；max_output_tokens=None 时不发送 `max_tokens`。
10. ModelCapabilities 由配置显式提供，不根据 base URL 猜测。

使用 Fake SDK client 注入 Adapter，不 monkeypatch 全局 OpenAI 模块。

### 14.2 Budget/RunContext 测试

1. step/llm/tool consume 在越界前抛出，计数不超过 limit；token usage 超限时保留实际累计值并在 llm_completed 后抛出。
2. wall clock 使用 fake clock 可确定测试。
3. 两个 RunContext 的 Budget、Cancellation 和 Event sequence 独立。
4. 取消 A 不影响 B。
5. RunSpec 构造后不可修改。
6. token 在 Node/LLM 等待期间取消时，正在运行的 Workflow Task 被取消，且不留下后台 Task。

### 14.3 Event 测试

1. 同一 run sequence 严格递增。
2. 并发 emit 不产生重复 sequence。
3. payload 可 JSON 序列化。
4. Composite 保持 sink 顺序。
5. RuntimeEvent 与 SSE/JSONL 输出只有一套事件类型。

### 14.4 Tool 合同测试

1. Pydantic input/output Schema 是唯一 Schema 来源。
2. ToolDefinition 拒绝非法名称、timeout、重试组合。
3. ToolResult 工厂满足状态不变式。
4. Catalog 重名启动失败，不覆盖。
5. snapshot 名称稳定排序且不可变。
6. 业务负结果以 success data 表达，不作为 transport failure。
7. Catalog 不保存或返回 Handler；Executor 的 Handler 绑定集合与 definitions 不一致时 bootstrap 失败。

### 14.5 WorkflowRunner 测试

1. 两节点按定义路由并完成。
2. Node 返回未知 route -> failed。
3. Node 异常 -> run_failed 事件 + FAILED outcome。
4. 步数耗尽 -> BUDGET_EXCEEDED。
5. 取消 -> run_cancelled 且 CancelledError 向上传播，不返回 CANCELLED outcome。
6. 非流式等待和事件订阅不会重复执行 Node/LLM。
7. Runner 不导入 FleetOps/SSH/OpenAI 模块，可通过架构测试或 import 扫描验证。
8. 分支可以跳过非必要节点并到达合法终态，不要求每次运行遍历全图。
9. 显式回环的每次迁移都消耗 step 预算，并能由预算确定终止。
10. 节点合同测试固定下游依赖的 State、route、效果和错误语义；合同变化必须对应新的 Workflow 版本。

### 14.6 ToolGateway 测试

1. 不可见工具/不存在工具不会到达 Handler。
2. 非 JSON object 参数失败。
3. Pydantic 校验失败不会到达 Handler。
4. 未知/未授权 target 被拒绝。
5. Policy denied 不执行 Handler，Audit 有 proposed/denied。
6. Handler 只能在 Gateway 通过后被调用。
7. timeout、transport、output validation 分类正确。
8. 重试只发生在 read-only + idempotent + retryable。
9. Evidence 接收的是脱敏后文本。
10. Evidence 失败时只读返回 partial；写操作 fail closed。
11. Audit 失败默认 fail closed。
12. Tool result summary 不包含测试 secret。
13. Audit started 成功前 Handler 不会执行。
14. normalized data 中嵌套字符串同样经过脱敏，Evidence/ToolResult 不包含测试 secret。
15. Evidence 保留已脱敏逐目标结果，partial 不会退化成只有汇总文本。

### 14.7 Context 测试

1. required Evidence 永不因相关性被丢弃。
2. restricted packet 在无权限时被拒绝。
3. 中文估算不出现 `len/4` 严重低估。
4. 单行超长输出满足 byte/token 上限。
5. preview 截断不改变 Canonical Evidence 哈希。
6. 不可信内容被放在明确分区，不能进入 system instructions。
7. required + restricted 且无发送权限时明确失败；非 required 才进入 dropped 记录，FleetOps 调用方据此产生 `context_packet_dropped`。

### 14.8 E2E Fake 竖切片

固定脚本：

```text
输入："app-01 的 order-service 为什么不可用？"
Fake Tool：service active=false，exit_code=1，evidence_ref=ev-1
Fake LLM：返回合法 JSON object，候选根因 systemd service stopped，置信度 0.9
期望报告：包含 target app-01、根因、ev-1、未知项
```

断言：

- 节点顺序 scope/collect/diagnose/report。
- Tool 调用 1 次、LLM 调用 1 次。
- 事件顺序合法。
- RunOutcome completed。
- 第二个并发 run 的 evidence/预算/事件不串入第一个。
- CLI/测试入口最终得到符合 Pydantic Schema 的 DiagnosisReport；非法模型 JSON 走 `invalid_model_output` 分支。

---

## 15. 开发顺序与提交切片

每一项完成后再进入下一项。不要同时铺开所有目录。

Commit 1～7 构成 Phase 0；达到其 Definition of Done 后才能进入 Commit 8。Commit 8～9 属于 Phase 1，不反向成为 Phase 0 的验收门槛。

### Commit 1：项目脚手架、LLM 内部合同和 Fake

实现：`pyproject.toml`、`.gitignore`、`.env.example`、包最小 `__init__.py`、`llm/types.py`、`client.py`、`errors.py`、`testing/fake_llm.py`。

验收：Python/pytest 配置生效，类型/validator/ModelCapabilities/Fake 单测全部通过；不创建网络客户端也能运行测试。

### Commit 2：RunContext、Budget、Event

实现请求隔离和事件流。

验收：并发、取消、预算、事件顺序测试通过。

### Commit 3：Tool 数据合同与 Catalog

从参考 ToolResponse/ToolErrorCode 小改；ToolDefinition 使用 Pydantic Schema。

验收：状态不变式、重复拒绝、稳定 snapshot 测试通过。

### Commit 4：WorkflowRunner 与 AgentRuntime

只实现具名节点和确定性 route。

验收：两节点、未知 route、异常、取消、预算测试通过。

### Commit 5：FleetOpsAgent、Fake Invoker 与垂直切片

实现最小请求/状态/报告 Schema、版本化单文件 Prompt、FleetOpsAgent、四个 Node、workflow 和单文件 CLI；先用 FakeToolInvoker 跑 Scope/Collect/Diagnose/Report。

验收：E2E Fake 测试通过。此时冻结 Runtime 核心合同，除测试证明外不加功能。

### Commit 6：DeepSeek Chat Completions Adapter

从参考 OpenAIAdapter 提取映射，小改为单一 async generate，生产配置固定 `deepseek-v4-pro` 和 DeepSeek Chat Completions 协议。

验收：Fake SDK 合同测试、能力快照和异常分类通过；不得真实联网。另提供显式手工 smoke 命令，但不进入默认测试。

### Commit 7：最小 ToolGateway/ToolExecutor

实现 Schema、target、policy、audit、execution、evidence 顺序。

验收：Gateway 全部合同测试通过，Audit started 前不执行 Handler，Node 不直接接触 Handler。

### Commit 8：Context 和安全截断（Phase 1）

只在真实 Linux 工具长输出出现前实现。

验收：预算、中文、单长行、Evidence 不变性测试通过。

### Commit 9：接真实 Linux Capability/SSH（Phase 1）

不属于本文代码细节；接入时 Runtime 核心合同不应修改。Phase 1 增加 Inventory/TargetResolver、`linux-base` ToolDefinition/Handler、AsyncSSH 与 Evidence/Audit Adapter、FleetOps ContextAssembler，并把具体 Agent 的 Fake 节点装配替换为真实只读服务，补齐集成与场景测试。

---

## 16. 复用操作清单

参考代码可自由复制。开发人员按以下清单复制并改造；出于技术边界和减少返工的考虑，不要把整个 `hello_agents` 目录原样搬入 FleetOps。

### 16.1 可复制片段

1. `core/message.py`：字段/序列化轮廓；删除自定义 init、timestamp、metadata。
2. `core/llm_response.py`：usage/latency/tool call dataclass 轮廓；合并响应类型。
3. `core/llm_adapters.py::OpenAIAdapter`：客户端创建、异步请求和 response mapping；删除其他 Adapter、同步/stream 路径和通用 Base ABC。
4. `core/lifecycle.py`：事件 Enum/dataclass 的基本形状；改名、补 run ID/sequence/UTC。
5. `core/streaming.py::stream_to_sse/stream_to_json`：改输入类型后放在 interfaces。
6. `tools/response.py`：工厂方法模式；扩展为 ToolResult。
7. `tools/errors.py`：少量通用 code 名称；改 StrEnum/category。
8. `core/session_store.py::save()` 中 temp + `os.replace` 片段；只在持久化阶段使用。
9. `context/token_counter.py`：tiktoken 初始化与降级框架；修正中文和缓存。

### 16.2 建议保留的内部技术追溯注释

```text
Adapted from internal reference: design_guidelines/参考代码/hello_agents/<path>.
FleetOps changes: <主要修改点>.
```

该注释仅帮助开发者追踪参考实现和后续修复，不是复制或使用代码的前置条件。

### 16.3 禁止复制的目录

```text
hello_agents/core/agent.py
hello_agents/agents/
hello_agents/tools/registry.py
hello_agents/tools/builtin/file_tools.py
hello_agents/tools/builtin/task_tool.py
hello_agents/observability/trace_logger.py
hello_agents/skills/
```

---

## 17. Definition of Done

Runtime Phase 0 完成必须同时满足：

- [ ] 参考代码复用片段已按本文技术清单完成必要改造并通过对应合同测试。
- [ ] `pyproject.toml`/`.gitignore`/`.env.example` 生效，一条命令可运行 Phase 0 全部测试，示例不含真实凭据，产品包不包含缓存或本地运行产物。
- [ ] 只有一个异步 LLM generate 合同和一个 LLMResponse。
- [ ] `deepseek-v4-pro` Chat Completions Adapter 通过 Fake SDK 映射/错误合同测试；诊断 JSON 只在 Agent 层经 Pydantic 校验。
- [ ] 只有一个 WorkflowRunner 控制循环。
- [ ] 只有一套 RuntimeEvent；Trace/SSE 不复制运行循环。
- [ ] Agent/Runtime 没有共享请求级可变状态。
- [ ] ToolCatalog 不可变、无 global、重名失败。
- [ ] Runtime/Node 只能通过 ToolInvoker 调工具。
- [ ] ToolGateway 的验证、目标、策略、Audit、执行、Evidence 顺序有测试。
- [ ] CancelledError、预算耗尽、unknown route 和 Handler 错误有确定语义。
- [ ] Fake LLM、Fake ToolInvoker、MemoryEventSink 可替换真实实现。
- [ ] Fake 垂直切片可从 CLI/测试入口输出 DiagnosisReport。
- [ ] 两个并发运行的状态、预算、事件和 Evidence 引用不串线。
- [ ] Phase 0 的 Node、State 和 route 边界可独立测试，跨语义阶段的控制流由 WorkflowRunner 统一观察和限制。
- [ ] 生产代码未包含 ChatAgent、ReAct、Reflection、PlanAndSolve、多 Agent、热加载、熔断、缓存、HTML Trace。
- [ ] Commit 1～7 已创建模块的所有单元、合同和 Fake E2E 测试通过；Context/SSH 测试属于 Phase 1。

## 18. 最终开发原则

参考代码最值得复用的是已经验证过的 SDK 映射和小型序列化模式，不是其框架层级。FleetOps 的 Runtime 应保持“薄、异步、无领域知识、无全局状态、只有一套循环”。

遇到新需求时按以下顺序判断：

```text
能否在具体 FleetOps Node/Application Service 中解决？
  是 -> 不修改 Runtime
  否 -> 是否形成第二个真实使用者或关键安全边界？
       否 -> 保持具体实现
       是 -> 先补合同测试，再扩展最小 Protocol
```

任何新增 Runtime 能力都必须回答：它服务当前哪个场景、由谁拥有状态、失败如何表达、如何测试、为什么不能放在更具体的层。无法回答时，不进入 Runtime。

---

## 19. Settings 与 Bootstrap 的唯一装配方式

### 19.1 `config/llm.py`

`LLMSettings` 使用 `pydantic-settings` 的 `BaseSettings`，由 CLI composition root 创建，自动读取项目根目录的 `.env`，环境变量前缀固定为 `FLEETOPS_LLM_`，字段仅包括：

```text
provider: Literal["deepseek_chat_completions"] = "deepseek_chat_completions"
model: str = "deepseek-v4-pro"
api_key: SecretStr
base_url: str
timeout_seconds: float = 60.0
tool_calling: bool
provider_structured_output: bool = False
streaming: bool = False
context_window_tokens: int | None = None
```

校验：MVP provider 只能取固定值，model 必须是 `deepseek-v4-pro`；api_key/base_url 非空；timeout > 0；context window 为正数或 None。bootstrap 从四个能力字段构造 frozen `ModelCapabilities`，不按 base URL 或模型名运行时猜测。`streaming` 的默认 false 表示当前 Adapter 未实现流式路径，不对 Provider 本身作能力断言。项目在手工能力 smoke 后更新示例环境值；未验证前不宣称 tool calling 可用。`repr` 和 model dump 默认不得显示 SecretStr 明文。temperature/max_output_tokens 属于具体 `LLMRequest`，不在 Adapter Settings 中维护第二份默认值。未来切换模型时先扩展配置与能力测试，不通过环境变量静默改成任意字符串。

本地 `.env` 可以先保留空的 `FLEETOPS_LLM_API_KEY`，但创建生产 `LLMSettings`（例如执行 `llm-smoke`）时仍会明确拒绝空 key；离线 Fake 诊断不创建生产模型配置，因此不受影响。操作系统环境变量优先于 `.env` 中的同名值。

### 19.2 `config/runtime.py`

`RuntimeSettings` 同样使用 `BaseSettings`，环境变量前缀固定为 `FLEETOPS_RUNTIME_`：

```text
max_steps: int = 12
max_llm_calls: int = 6
max_tool_calls: int = 30
max_wall_seconds: float = 120
max_tokens: int | None = None
max_concurrent_tools: int = 5
```

RuntimeSettings 只负责生成 BudgetLimits 和 Executor 并发上限，不包含 LLM endpoint、SSH、数据库、Capability 开关或业务策略。

### 19.3 `bootstrap/runtime.py`

先定义生产模型构造函数，且只在 Composition Root 使用：

```python
def build_deepseek_llm(settings: LLMSettings) -> LLMClient:
    """创建 AsyncOpenAI client 和 Chat Completions Adapter。"""
```

再定义与 Provider 无关的显式装配函数，不使用容器框架：

```python
def build_runtime(
    llm: LLMClient,
    runtime_settings: RuntimeSettings,
    registrations: Iterable[ToolRegistration],
    policy: PolicyEvaluator,
    targets: TargetResolver,
    audit: AuditPort,
    evidence: EvidencePort,
    redactor: Redactor,
) -> RuntimeBundle: ...
```

`RuntimeBundle` frozen dataclass：

```text
runtime: AgentRuntime
catalog: ToolCatalog
toolset: ToolsetSnapshot
limits: BudgetLimits
model_id: str
model_capabilities: ModelCapabilities
policy_version: str
```

装配顺序必须固定：

```text
1. 调用方先用 `build_deepseek_llm` 创建生产 LLM，或在测试中直接传 FakeLLM。
2. 先执行 `registrations = tuple(registrations)`，避免一次性 Iterable 被消费两次；再提取 definitions 创建不可变 ToolCatalog，冲突立即启动失败。
3. 从同一 tuple 提取不可变 Handler mapping；校验名称集合与 Catalog 完全一致，然后创建 ToolExecutor(handlers, max_concurrent_tools)。
4. 创建 ToolGateway(catalog, executor, policy, targets, audit, evidence, redactor)。
5. 创建 WorkflowRunner。
6. 创建 AgentRuntime(runner, llm, tool_gateway)。
7. 返回 RuntimeBundle；不创建 RunContext。
```

每次入口请求单独调用：

```python
def new_run_context(bundle, actor_id, run_spec, event_sink) -> RunContext:
    assert run_spec.model_id == bundle.model_id
    assert run_spec.tool_names == bundle.toolset.names
    assert run_spec.policy_version == bundle.policy_version
    limits = bundle.limits
    budget = BudgetTracker(limits)
    emitter = EventEmitter(event_sink)
    return RunContext.create(...)
```

禁止 bootstrap：

- 根据 base URL 猜 Provider。
- 扫描目录动态 import Capability。
- 创建 global Catalog/Runtime。
- 把 RunContext、BudgetTracker 或 EventEmitter 复用到多个请求。
- 把 LLMSettings 整体传给 WorkflowRunner、ToolGateway 或 Node。
- 接受与实际 model/toolset/policy 不一致的 RunSpec；上面伪代码中的 `assert` 实现为稳定的配置异常，不使用 Python assert。

### 19.4 Bootstrap 测试

1. 重复工具名、definitions/handlers 名称不一致导致 `build_runtime` 失败。
2. 无效 LLM/Runtime Settings 在创建网络客户端前失败。
3. 两次 `new_run_context` 使用不同 Budget、Cancellation、Emitter 和 run ID。
4. `build_runtime(FakeLLM, Fake Ports...)` 不创建 AsyncOpenAI，AgentRuntime 与 WorkflowRunner 代码不变。
5. model_id、tool_names 或 policy_version 与 RuntimeBundle 不一致的 RunSpec 在运行前失败。
6. workflow ID/version 与 WorkflowDefinition 不一致时在 run_started 前失败。
7. agent ID/version 或 request.environment_id 与 RunSpec 不一致时在 run_started 前失败。
8. 运行开始后修改默认 Settings，不改变已创建 RunSpec、ModelCapabilities 和 ToolsetSnapshot。

---

## 20. Phase 0 实施对齐记录（2026-07-16）

本节记录 Phase 0 完成后相对原任务书更严格或更具体的实现选择。以下选择不改变产品方向和模块边界，并从本节加入后成为后续维护基线；代码不得再与这些行为静默分叉。

### 20.1 DiagnoseNode 的 Evidence 引用校验

除 `DiagnosisModelOutput` 的 JSON/Pydantic 形状校验外，DiagnoseNode 还执行确定性 Evidence 引用校验：

- 每个根因假设至少包含一个 `supporting_evidence_ref`。
- 支持和反对证据引用都必须属于当前 Run 的 `state.evidence_refs`。
- 引用不存在、引用其他 Run 的 Evidence 或完全没有支持证据时，统一进入 `invalid_model_output`，不把该假设写入报告，也不自动修复或重试。

原因：产品纲领要求诊断结论必须关联实际证据。仅靠 Prompt 要求模型正确引用不足以形成安全合同，因此由确定性代码执行最终校验。

### 20.2 Phase 0 写工具的 Gateway 硬拒绝

原任务书要求 Phase 0 的 Policy 对写工具返回 `require_approval` 或 `deny`。最终实现额外增加 Gateway 兜底：即使错误配置的 Policy 对 `read_only=false` 工具返回 `allow`，Gateway 仍强制转换为 `approval_required`，记录 denied audit，且不调用 Handler。

影响：Phase 0 不可能通过单一 Policy 配置错误意外执行写操作。进入 Phase 2 时不能简单删除此保护；必须先实现 ActionPlan、审批哈希、TTL、写前审计和验证合同，再用有测试的阶段能力替换 Phase 0 拒绝逻辑。

### 20.3 Scope 标识规范化

Phase 0 的确定性 Scope 将识别出的主机 ID 和服务 ID 统一转为小写，再交给后续目标解析。这样 `APP-01` 与 `app-01` 不会形成两个逻辑目标；真实 Inventory 接入后仍由 InventoryService/TargetResolver 完成最终存在性与权限校验。

### 20.4 Phase 0 CLI 的最终装配

Commit 5 阶段使用 `FakeToolInvoker` 验证节点合同；完成 Commit 7 后，离线 CLI 的最终装配改为“真实 ToolGateway/ToolExecutor + Fake Handler/Fake Ports”。因此默认 CLI 仍不访问 SSH 或网络，但会覆盖参数、目标、Policy、Audit、Handler、脱敏和 Evidence 的完整 Phase 0 管线。`FakeToolInvoker` 继续用于节点合同和隔离测试。

### 20.5 本地配置与 Python 基线

- 开发和验证解释器统一为 Python 3.13.5，`pyproject.toml` 最低版本同步为 `>=3.13.5`。
- `LLMSettings` 与 `RuntimeSettings` 自动读取项目根目录 `.env`；操作系统环境变量优先。
- 首个生产配置固定为 `deepseek-v4-pro`、`https://api.deepseek.com` 和 DeepSeek OpenAI-compatible Chat Completions。
- 本地 `.env` 被 Git 忽略，允许 API key 暂时留空；创建生产 LLMSettings 时空 key 仍会失败，防止无凭据调用。离线 Fake 诊断不读取生产 key。

### 20.6 Phase 1 的 LLM/Tool 扩展方向

Phase 0 保持当前已验证合同：确定性 Scope、固定 Fake Collect、一次 Diagnose LLM、纯函数 Report。进入 Phase 1 时，通过新的 Prompt/Workflow 版本逐步增加模型泛化能力，不回写或伪装 Phase 0 的测试语义：

1. Scope 可调用 LLM 输出候选实体 Schema，最终范围仍由 InventoryService/TargetResolver 校验。
2. Collect 可调用 LLM 输出有最大调用数的 `InvestigationPlan`，或消费 Provider `LLMToolCall`；二者都先转换为 `ToolCallIntent`，不得直接接触 Handler。
3. Diagnose 可输出 `needs_more_evidence` 和结构化追加检查建议；Runner 通过显式 route 回到 Collect，不在 Node 内建立第二套循环。
4. Report 的 Canonical DiagnosisReport 继续确定性生成；如评测证明有价值，可以增加经 Schema 和引用校验的可选 Narrative 模型调用。
5. 任一阶段“可以使用 LLM/Tool”不等于“每次运行必须调用”。无效范围、已有充分证据、预算不足或明确未知时走合法短路分支。
6. 新增模型输出必须定义 Pydantic Schema、稳定失败 route、是否允许重试和节点合同测试；新增回环必须证明 step/LLM/Tool/token/wall-clock 预算与无新增 Evidence 终止条件。

以上扩展不得改变 ToolGateway、RunContext、WorkflowRunner 和 Canonical Evidence 的所有权：模型负责候选理解、调查建议、根因推理和可选表达；确定性程序继续负责事实校验、安全决策、执行、审计、预算、route 和最终状态。
