# FleetOps Tool 插件化升级实施指南

> 文档状态：已实现并完成 Phase 2.5 验收
> 更新时间：2026-07-26
> 适用范围：模型可见 Tool、Tool 文件组织、显式启用列表、Tool 加载与注册、统一 ToolRuntime、会话 Directive、环境发现、动态只读命令  
> 上位约束：[FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)  
> 关联文档：[DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md](DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md)  
> 参考实现：[hello_agents/tools](../../参考代码/hello_agents/tools)

本文是 Tool 插件体系的唯一实施基线。所有模型 Tool 均由 `ToolRuntime` 管理完整生命周期；`ReasonNode` 不识别具体 Tool 名称。Tool 通过同一 Registry、`InvokeToolNode` 和 `ToolOutcome` 合同执行，再由受信任的 `ToolDirective` 决定继续推理或暂停会话。

---

## 1. 升级目标

本次升级必须同时达到以下目标：

1. 模型可见 Tool 由用户维护的显式允许列表决定，禁止扫描目录后自动开放全部 Tool。
2. Agent 只配置 Tool 名称，不直接硬编码 ToolDefinition、Handler 或具体 Python 类。
3. Runtime 根据名称加载 Tool 文件，并从 Tool 自身取得结构化 `LLMToolSpec`。
4. Tool 使用 Provider 原生 Tool Calling，通过 `LLMRequest.tools` 暴露，不把参数协议拼成普通自然语言提示词。
5. 每个模型可见 Tool 对应一个独立 Python 入口文件，Tool 之间不得相互导入。
6. 新增 Tool 的生产代码改动限定为“新增一个 Tool 文件 + 在一处允许列表增加名称”。
7. 以统一 `ToolRuntime` 承担 Schema、Policy、TargetResolver、Audit、Evidence、Redaction、预算和 SSH 治理，不建立旁路执行器。
8. 删除固定诊断语义 Tool，通用调查由 LLM 生成结构化只读命令完成。
9. 保留一个环境背景 Tool，为模型提供可信目标和拓扑，解决首次推理不知道 host ID 的问题。
10. Tool Call、Tool Result 和拒绝结果继续进入 `FleetOpsAgentState.messages`；Tool 通过通用 Directive 声明继续推理或暂停会话，任何代码不得按具体 Tool 名称选择 Workflow Edge。

这里的“每个模型可见 Tool 对应一个独立入口文件”只定义插件代码的所有权与加载方式，不定义业务能力粒度。Tool 应按通用协议、数据来源或独立信任边界拆分；禁止把“重启服务、修改配置、删除文件、执行数据库写入”等业务动作逐项包装成内部写死命令的 Tool。具体操作内容应由 LLM 在通用 Tool 的 Schema 与治理边界内生成。

目标实现只允许一个权威的 `ToolDefinition`、`ToolRegistration`、`ToolRegistry`、`ToolResult`、`ToolOutcome` 和 `ToolRuntime` 来源。调用节点统一为不识别具体名称的 `InvokeToolNode`，安全治理作为 `ToolRuntime` 的固定阶段或按声明启用的中间件存在。

## 2. 最终模型可见 Tool 集合

升级完成后，FleetOps Agent 默认只允许看到以下四个 Tool：

```text
fleetops_request_user_input
fleetops_get_environment_context
linux_execute_readonly_commands
calculator_calculate_expression
```

职责边界如下。

| Tool | 职责 | 是否连接服务器 | 是否允许模型生成命令 |
|---|---|---:|---:|
| `fleetops_request_user_input` | 只有用户才能补充必要信息或作出选择时，暂停当前 turn 并向用户提问 | 否 | 否 |
| `fleetops_get_environment_context` | 返回当前受治理环境的可信背景、主机目标和服务拓扑 | 否 | 否 |
| `linux_execute_readonly_commands` | 校验并在精确 host ID 上执行模型生成的结构化只读命令计划 | 是 | 是 |
| `calculator_calculate_expression` | 安全解析并计算模型提交的基础算术表达式，用于验证本地 Tool 的完整调用闭环 | 否 | 否 |

除上述四个名称外，默认不注册其他模型 Tool。Inventory、InventoryService、TargetResolver 和 SSH 是受信任基础设施，由环境背景 Tool 和动态命令 Tool 通过公开 Port 使用，不直接暴露给模型。

## 3. 显式 Tool 允许列表

### 3.1 配置文件

新增用户可维护配置：

```text
config/agents/fleetops.yaml
```

最小内容固定为：

```yaml
schema_version: 1
agent_id: fleetops
tools:
  - fleetops_request_user_input
  - fleetops_get_environment_context
  - linux_execute_readonly_commands
  - calculator_calculate_expression
```

Application Settings 增加配置路径，默认值为：

```text
FLEETOPS_APP_AGENT_CONFIG_PATH=config/agents/fleetops.yaml
```

`tools` 列表只表示可见集合，不表示调用顺序或优先级。Runtime 为获得确定性快照，可以按名称排序后写入 `RunSpec.tool_names`。模型调用顺序由用户问题、System Prompt、历史和 Tool 结果决定。

### 3.2 启动校验

应用启动时必须 fail closed：

- `schema_version` 不支持：启动失败；
- `agent_id` 与 FleetOps Agent 不一致：启动失败；
- Tool 名称重复：启动失败；
- Tool 名称不符合 `^[a-z][a-z0-9_]{2,63}$`：启动失败；
- 对应模块不存在：启动失败；
- 模块未导出约定工厂：启动失败；
- 工厂创建的 Tool 名称与配置名称不一致：启动失败；
- Tool Definition 与执行绑定不一致：启动失败；
- Input/Output 不是 Pydantic Model：启动失败。

禁止重复名称时静默覆盖，禁止缺少 Tool 时仅打印警告后继续运行。

### 3.3 安全边界

Loader 只能加载可信配置文件中显式列出的名称。模型返回的 `tool_call.name` 只能在本次 `RunSpec.tool_names` 和冻结 Registry 中查找，绝不能把模型提供的名称直接传给 `importlib`。

以下行为禁止：

```text
扫描 builtin/ 下全部 .py 并自动暴露
根据 LLM 返回的未知名称动态 import
运行中静默新增或替换 Tool
通过修改 System Prompt 绕过 RunSpec 工具快照
```

## 4. 目录结构

目标目录如下：

```text
fleetops/
└─ tools/
   ├─ core/
   │  ├─ base.py
   │  ├─ types.py
   │  ├─ registry.py
   │  ├─ loader.py
   │  ├─ runtime.py
   │  ├─ middleware.py
   │  └─ dependencies.py
   ├─ builtin/
   │  ├─ __init__.py
   │  ├─ fleetops_request_user_input.py
   │  ├─ fleetops_get_environment_context.py
   │  └─ linux_execute_readonly_commands.py
   ├─ templates/
   │  └─ tool_template.py.tpl
   └─ __init__.py
```

规则：

1. Tool 名称必须等于入口文件名，不含 `.py`。
2. `builtin/__init__.py` 不逐个 import Tool，不维护第二份映射表。
3. Loader 按配置名称和固定包前缀定位模块。
4. 每个入口文件拥有该 Tool 的 Description、Input/Output Schema、Tool 类、执行入口和工厂。
5. Tool 文件不得导入其他具体 Tool 文件。
6. Tool 可以依赖 `tools/core`、Domain、Application Port 和必要的通用安全组件。
7. Agent、Node、Prompt 和 Bootstrap 不得 import 具体 Tool 类。
8. 模板文件使用 `.tpl` 后缀，永远不参与运行时加载。

`fleetops/tools/core` 是 Tool 通用合同的唯一所有者。完成本次改造时直接移动或重建所需合同，并同步修改全部调用方；不得保留代理入口、旧路径转发或第二套执行管线。已验证的 Schema、Policy、TargetResolver、Audit、Evidence、Redaction、预算和 SSH 安全语义必须由新的权威实现继续覆盖。

## 5. Tool 基类与单文件合同

### 5.1 基类保持最小

建议使用一个薄基类，不建立多层模板继承：

```python
class ToolDirective(StrEnum):
    CONTINUE_REASONING = "continue_reasoning"
    AWAIT_USER_INPUT = "await_user_input"


@dataclass(frozen=True, slots=True)
class ToolHandlerOutcome:
    output: ToolHandlerOutput
    directive: ToolDirective
    directive_payload: BaseModel | None = None


@dataclass(frozen=True, slots=True)
class ToolOutcome:
    result: ToolResult
    directive: ToolDirective
    directive_payload: BaseModel | None = None


class FleetOpsTool(ABC):
    name: ClassVar[str]
    description: ClassVar[str]
    input_model: ClassVar[type[BaseModel]]
    output_model: ClassVar[type[BaseModel]]

    @abstractmethod
    def get_definition(self) -> ToolDefinition:
        ...

    def get_llm_spec(self) -> LLMToolSpec:
        return self.get_definition().to_llm_spec()

    @abstractmethod
    async def execute(
        self,
        request: BaseModel,
        context: ToolExecutionContext,
    ) -> ToolHandlerOutcome:
        ...
```

所有 Tool 都必须实现同一个异步 `execute()` 合同。`ToolHandlerOutcome` 保存 Handler 产生的业务数据、原始输出、目标结果、Directive 和 Directive Payload；`ToolRuntime` 再统一应用 Policy、脱敏、Evidence、Audit 和结果归一化，生成最终 `ToolOutcome`。Registry 不支持每个 Tool 自定义入口名。

`ToolResult` 与 `ToolDirective` 是两个独立维度：

- `ToolResult.status` 表示 Tool 调用成功、部分成功、失败、拒绝或取消；
- `ToolDirective` 表示结果写入历史以后继续推理还是暂停会话；
- 命令被拒绝时应返回 `denied + CONTINUE_REASONING`，让 LLM 看见拒绝并调整方案；
- 用户追问生成成功时应返回 `success + AWAIT_USER_INPUT`；
- 参数 Schema 校验失败由 ToolRuntime 返回 `failed/denied + CONTINUE_REASONING`，不得错误进入等待状态。

`ToolDefinition` 增加以下声明：

```python
target_kind: ToolTargetKind  # NONE / ENVIRONMENT / HOST_SET
allowed_directives: frozenset[ToolDirective]
```

普通 Tool 默认只允许 `CONTINUE_REASONING`。能够暂停的 Tool 显式声明 `AWAIT_USER_INPUT`。Handler 实际返回的 Directive 不在 `allowed_directives` 中时，ToolRuntime 必须 fail closed 为 `invalid_tool_outcome`。

基类只负责元数据和统一合同，不负责：

- 调用 LLM；
- 修改 Agent State；
- 向历史追加消息；
- 直接创建 Provider 客户端；
- 绕过 ToolRuntime 建立 SSH；
- 自己写 Runtime 路由；
- 自己维护全局 Registry。

### 5.2 模块工厂

每个 Tool 文件必须导出同名约定工厂：

```python
def create_tool(dependencies: ToolDependencies) -> FleetOpsTool:
    ...
```

`ToolDependencies` 是只读依赖容器，可提供：

```text
inventory
remote_access
policy 需要的只读配置
```

Evidence、Audit、Redaction、预算、重试和 TargetResolver 继续由 ToolRuntime 管理，不下沉到每个 Tool 工厂。

### 5.3 Tool 模板

`tool_template.py.tpl` 必须包含：

1. 名称常量；
2. 完整 Description；
3. frozen、`extra="forbid"` 的 Input Model；
4. Output Model；
5. Tool 类；
6. 风险、只读、幂等、并发、超时、目标类型和允许的 Directive；
7. 异步执行方法；
8. `create_tool()`；
9. 开发检查清单注释。

模板是复制起点，不是第二个运行时基类。

## 6. Name-only 加载、注册和模型暴露

### 6.1 加载流程

Bootstrap 只读取 Agent 配置中的 Tool 名称：

```text
config/agents/fleetops.yaml
→ AgentToolConfig.tools
→ ToolLoader.load(names, dependencies)
→ ToolRegistry.freeze()
→ ToolsetSnapshot
→ RunSpec.tool_names
```

Loader 对每个受信任名称执行等价逻辑：

```python
module = importlib.import_module(
    f"fleetops.tools.builtin.{validated_tool_name}"
)
tool = module.create_tool(dependencies)
registry.register(tool)
```

这里的 `validated_tool_name` 只能来自启动时加载的用户配置，不能来自模型响应。

### 6.2 Agent 创建

目标调用形式：

```python
agent = FleetOpsAgent.create(
    runtime=runtime,
    tool_names=agent_config.tools,
    tool_registry=registry,
    assembler=assembler,
)
```

Agent 不再接收由 Bootstrap 手工展开的 `inventory_registrations()`、`linux_registrations()` 或具体 ToolDefinition 列表。

### 6.3 LLM 请求

每次 Reason 请求通过名称取得结构化 Tool Spec：

```python
tool_specs = tool_registry.get_llm_specs(agent.tool_names)

request = LLMRequest(
    messages=messages,
    tools=tool_specs,
    tool_choice="auto",
)
```

`get_llm_specs()` 必须返回 Provider 原生 Function Calling 所需的：

```text
name
description
input_schema
```

Tool Description 和 JSON Schema 属于结构化 `LLMRequest.tools`，不是拼进 System Prompt 的普通自然语言段落。System Prompt 只保留跨 Tool 的全局决策、安全和历史规则。

模型看到的 Tool Definition 与 Runtime 实际执行的 Tool 必须来自同一冻结 Registry，禁止维护两套名称、描述或 Schema。

### 6.4 统一 ToolRuntime

所有模型 Tool Call 必须进入同一个 `ToolRuntime`：

```python
async def invoke_many(
    intents: tuple[ToolCallIntent, ...],
    context: RunContext,
) -> tuple[ToolOutcome, ...]: ...
```

`invoke_many` 是唯一模型调用入口。Runtime 必须在执行任何 Handler 之前解析完整批次并完成可见性、Schema 和暂停 Tool 独占预检；不提供绕过批次预检的单调用产品入口。

```text
LLMToolCall
→ RegistryResolve
→ RunSpecVisibilityCheck
→ SchemaValidation
→ MultiCallPreflight
→ Budget/Event
→ 按 ToolDefinition 启用治理中间件
→ Tool.execute()
→ OutcomeValidation
→ Redaction/Evidence/Audit
→ ToolOutcome
```

所有 Tool 都经过名称、可见性、Schema、预算、事件、执行结果校验和 Audit。以下治理只在定义需要时启用：

| 声明 | 启用的治理能力 |
|---|---|
| `target_kind=NONE` | 不运行 TargetResolver，不伪造空主机目标 |
| `target_kind=ENVIRONMENT` | 校验 RunSpec、RunContext 与 Inventory 环境一致 |
| `target_kind=HOST_SET` | 运行 TargetResolver 和目标级授权 |
| 外部受治理执行 | 运行 Policy、超时、重试和 Executor |
| 存在原始外部输出 | 运行 Redaction、截断和 EvidenceStore |
| 允许暂停 Directive | 校验独占调用和 Directive Payload |

`ToolRuntime` 是生命周期编排器，不得演变为包含具体 Tool 名称或业务命令的巨型类。差异只能来自 ToolDefinition 声明和可复用中间件，禁止：

```python
if tool_name == "fleetops_request_user_input":
    ...
elif tool_name == "linux_execute_readonly_commands":
    ...
```

ToolRuntime 不直接修改 `FleetOpsAgentState`。它只返回 `ToolOutcome`；历史追加、`awaiting_user_input` 设置和 Workflow Edge 由通用 `InvokeToolNode` 处理。

## 7. `fleetops_get_environment_context` 设计

### 7.1 存在理由

只保留动态命令 Tool 时，模型首次运行并不知道：

- 当前环境有多少受管容器或主机；
- 精确 host ID；
- 各目标角色和标签；
- 管理地址和 SSH 端口；
- 服务部署在哪些目标；
- 服务之间的声明依赖。

`linux_execute_readonly_commands` 的授权目标必须使用可信 host ID，不能允许模型猜测，也不能允许模型使用任意 IP。因此保留一个纯环境发现 Tool 是必要的。

该 Tool 不是固定诊断分支。它只返回运行命令前所需的可信资产背景，不决定调查步骤，不生成命令，也不连接主机。

### 7.2 名称

固定名称：

```text
fleetops_get_environment_context
```

所有 Prompt、测试和文档只使用该固定名称，不建立别名或重复模型入口。

### 7.3 Tool Description

模型可见 Description 使用以下英文基线，不得缩减为“list hosts”之类的模糊描述：

```text
Return the trusted, current background of the active FleetOps environment: environment identity, every registered host's exact target ID, managed SSH address and port, network address, role and labels, plus registered services, instance host IDs, service ports and declared dependencies. Use this before any host command when the current conversation does not already contain up-to-date target IDs or environment facts. Never invent target IDs and never use an address as the authorization target. This tool reads Inventory only and does not connect to hosts.
```

该 Description 必须明确告诉模型：

1. 它能获取哪些背景；
2. 什么时候应该先调用；
3. host ID 是后续命令的授权目标；
4. 不得猜测目标；
5. 它不连接服务器，因此返回的是资产事实，不是实时主机状态；
6. 当前历史已有最新成功结果时，不要无意义重复调用。

System Prompt 同步保留一条全局规则：

```text
需要主机级实时事实但当前历史没有精确目标 ID 或最新环境背景时，先调用 fleetops_get_environment_context；环境结果进入历史后再生成命令，不得在同一响应中猜测依赖参数。
```

### 7.4 输入合同

Input 为空对象：

```json
{}
```

模型不得提供 `environment_id`。Tool 从受信任 `RunContext.environment_id` 取得当前环境，并校验它与 Inventory 和 RunSpec 一致，避免模型尝试跨环境读取。

### 7.5 输出合同

输出至少包含：

```json
{
  "environment": {
    "id": "demo",
    "name": "FleetOps local Docker demo",
    "kind": "test"
  },
  "hosts": [
    {
      "id": "gateway-01",
      "address": "127.0.0.1",
      "port": 2221,
      "network_address": "gateway-01",
      "role": "gateway",
      "labels": ["linux", "nginx"]
    }
  ],
  "services": [
    {
      "id": "gateway-service",
      "instances": [
        {
          "host_id": "gateway-01",
          "port": 8080
        }
      ],
      "depends_on": ["order-service"]
    }
  ]
}
```

输出不得包含：

```text
SSH username
identity_file
known_hosts_file
私钥或口令
环境变量和秘密路径
未经过 Inventory 授权的临时地址
```

Tool Result 继续包含标准 `status`、`summary`、`error_code` 和 `evidence_refs` 外壳。成功摘要应说明主机和服务数量，例如：

```text
Loaded trusted context for environment demo: 4 hosts and 3 services.
```

### 7.6 新鲜度和重复调用

该 Tool 每次调用读取当前 Inventory，不在模型不可见的全局变量中缓存。历史中已有当前环境的成功结果时，模型通常应复用；用户明确要求刷新、环境发生变更或历史结果被截断时可以再次调用。

是否需要 TTL 属于后续优化，本次不增加时间缓存协议。

## 8. `linux_execute_readonly_commands` 设计边界

该 Tool 继续承担开放式只读调查，模型生成结构化 argv，ToolRuntime 统一治理并调用 Tool Handler 执行。不得重新拆出 CPU、磁盘、日志、端口、进程或配置等固定业务 Tool。

### 8.1 Description 必须覆盖

- 何时使用：已有精确 target ID，需要实时主机事实；
- 参数形式：结构化 `commands` 和 argv 数组，不是 Shell 字符串；
- 不同目标可以生成不同命令；
- Tool 会执行命令并返回 exit status、stdout、stderr 和 duration；
- 禁止 Shell 运算符、解释器、提权、写文件、服务控制、包管理、外联和秘密路径；
- 目标未知时先调用 `fleetops_get_environment_context`；
- Tool Result 返回历史后再决定继续调查还是回答。

现有 Description 中“First query Inventory”统一改为明确的新 Tool 名称，不再引用已经删除的 Inventory Tool。

### 8.2 Schema 和确定性防御

目标实现必须具备：

```text
target_ids 与 command 引用目标集合完全一致
command_id 唯一
argv 长度和参数长度上限
每条命令超时上限
extra="forbid"
rm/rmdir 等高危可执行文件拒绝
Shell、解释器、提权、写操作和敏感路径拒绝
find/sysctl/ip 特殊危险参数拒绝
目标必须由 InventoryTargetResolver 授权
```

Description 是第一层模型约束，Schema/命令策略是第二层确定性防御，ToolRuntime 治理中间件和部署隔离是后续防线。任何一层都不能替代其他层。

### 8.3 单文件所有权

入口文件 `linux_execute_readonly_commands.py` 应拥有：

```text
ReadOnlyCommandSpec
ExecuteReadOnlyCommandsInput
ReadOnlyCommandResult
ExecuteReadOnlyCommandsOutput
Tool Description 和 Definition
Tool 类与 handler
该 Tool 专属的 argv 校验入口
create_tool()
```

RemoteAccess、RemoteCommand、InventoryTargetResolver、ToolRuntime、Evidence 等通用组件继续从共享层注入，不复制进 Tool 文件。

如果命令策略体积较大，可以调用 `tools/core` 中稳定、通用、无 Tool 业务名称的安全原语；禁止另一个具体 Tool 直接复用或导入本 Tool 的内部实现。

## 9. 模型决策闭环

首次查询当前环境每台容器基础信息的期望路径：

```mermaid
flowchart TD
    U["用户提出当前环境调查任务"] --> R1["LLM：历史中没有目标和环境背景"]
    R1 --> EC["fleetops_get_environment_context {}"]
    EC --> ERT["InvokeToolNode → ToolRuntime"]
    ERT --> ER["环境、host ID、地址端口、角色标签、服务拓扑"]
    ER --> H1["assistant Tool Call + role=tool Result 写入历史"]
    H1 --> R2["LLM 基于真实目标生成结构化 argv"]
    R2 --> CMD["linux_execute_readonly_commands"]
    CMD --> GOV["InvokeToolNode → ToolRuntime<br/>Schema · Policy · TargetResolver · SSH"]
    GOV --> RR["stdout · stderr · exit_status · Evidence"]
    RR --> H2["命令调用和回执写入历史"]
    H2 --> R3["LLM 判断证据是否足够"]
    R3 -->|"足够"| OUT["向用户汇总"]
    R3 -->|"不足"| CMD
    R3 -->|"只能由用户补充"| ASK["fleetops_request_user_input"]
    ASK --> ASKRT["InvokeToolNode → ToolRuntime"]
    ASKRT --> PAUSE["ToolOutcome: success + AWAIT_USER_INPUT"]
    PAUSE --> WAIT["写入历史并暂停当前 turn"]
```

必须满足：

- 环境 Tool Call 和依赖其结果的命令 Tool Call 不得在同一个 LLM Response 中猜测产生；
- 每次 Tool Result 必须先写入历史，再发起下一次 LLM Request；
- Tool 执行失败、partial 或 denied 默认返回 `CONTINUE_REASONING`，写入历史后继续交给模型；
- 成功返回 `AWAIT_USER_INPUT` 的 Tool 必须写入历史、保存结构化等待请求并暂停当前 turn；
- LLM 不能直接建立 SSH，也不能直接执行命令；
- 最终答案只能引用历史中已有的用户输入、可信背景和受控命令回执。

## 10. 新增 Tool 的开发流程

先判断是否真的出现了新的协议、数据来源或信任边界。若现有通用 Tool 已能承载模型生成的操作，只扩展声明式 Policy、Schema 或基础设施 Adapter，不新增业务动作 Tool。只有确有独立能力边界时，才采用下面的单文件插件流程。

未来新增一个名为 `example_readonly_lookup` 的 Tool，生产代码只允许进行：

1. 从模板新增：

```text
fleetops/tools/builtin/example_readonly_lookup.py
```

2. 在用户配置唯一允许列表中增加：

```yaml
tools:
  - fleetops_request_user_input
  - fleetops_get_environment_context
  - linux_execute_readonly_commands
  - example_readonly_lookup
```

不得修改：

```text
FleetOpsAgent
ReasonNode
InvokeToolNode
Workflow Definition
ToolRegistry
ToolLoader
Bootstrap 的具体 Tool 映射
builtin/__init__.py
System Prompt 的 Tool 名称枚举
LLM Adapter
ToolRuntime
```

测试代码不受“只新增一个生产文件”的限制。每个新 Tool 必须增加对应单元测试、契约测试，必要时增加集成和真实 LLM 测试。

## 11. 通用契约测试

Registry 测试必须读取真实 Agent 配置并逐项验证：

1. 文件名与 Tool 名一致；
2. Tool 名只使用小写字母、数字和下划线；
3. 模块导出 `create_tool()`；
4. 工厂返回统一 Tool 类型；
5. Tool Definition 名称与配置一致；
6. Description 非空且达到最低信息要求；
7. Input/Output 是 Pydantic Model；
8. `get_llm_spec()` 可以序列化为 Provider Tool Schema；
9. 名称和 Handler 绑定唯一；
10. 未配置 Tool 不出现在 `LLMRequest.tools`；
11. 模型伪造未启用 Tool Call 时返回稳定拒绝，不执行任何 Handler；
12. RunSpec 工具快照与 Registry 完全一致。
13. Handler 只能返回 ToolDefinition 声明允许的 Directive；
14. `target_kind=NONE` 不触发 TargetResolver；
15. Runtime 生成的参数失败、拒绝和异常结果使用 `CONTINUE_REASONING`；
16. 可能暂停的 Tool 与其他 Tool Call 混合时，在任何 Handler 执行前整体拒绝；
17. ToolRuntime 和 InvokeToolNode 中不存在具体 Tool 名称分支。

四个默认 Tool 还必须覆盖以下专项测试。

### 11.1 环境背景 Tool

- 空对象调用成功；
- 返回环境、全部主机、全部服务和依赖；
- host ID、地址、端口、角色和标签正确；
- 不包含 SSH 凭据和文件路径；
- RunContext 环境与 Inventory 不一致时拒绝；
- 不触发 RemoteAccess；
- Tool Call 和 Result 成对进入历史。

### 11.2 动态命令 Tool

- 不同目标执行不同 argv；
- stdout、stderr、exit status、duration 正确返回；
- `rm -rf` 在 SSH 前拒绝；
- Shell 运算符、解释器、提权和敏感路径拒绝；
- 未登记 target ID 拒绝；
- partial、timeout 和传输失败进入历史；
- 拒绝结果能被下一次 LLM Request 看见。

### 11.3 用户交互与 Directive

- `fleetops_request_user_input` 成功返回 `success + AWAIT_USER_INPUT`；
- Directive Payload 必须通过 `UserInputRequest` 校验；
- 调用结果写入 assistant Tool Call 和对应 role=tool 消息；
- `InvokeToolNode` 根据 Directive 设置 `awaiting_user_input` 并进入 AwaitUserInputNode；
- `ReasonNode`、ToolRuntime 和 Workflow 不按 Tool 名称判断；
- 它与任何其他 Tool Call 混合时整体拒绝，且其他 Handler 未执行；
- 非法参数返回受控失败并使用 `CONTINUE_REASONING`，允许模型修正；
- 测试 Tool `grillme` 仅通过声明同一个 `AWAIT_USER_INPUT` 即可复用暂停和恢复能力，不修改 Agent 或 Workflow。

### 11.4 计算器 Tool

- 支持数字、括号、一元正负号、`+ - * /`、`^`/`**`、`sqrt(x)`/`√(x)`；
- 不使用 `eval`，只解释白名单 AST 节点；
- 单次 Tool Call 只接收一个表达式；多个表达式由模型在同一次 assistant 响应中按原顺序生成多个 Tool Call，ToolRuntime 统一执行并逐条回写结果；
- 禁止变量、赋值、属性访问、任意函数和其他代码语法；
- 除零、负数开方、超限指数、超长或过度复杂表达式返回受控失败；
- `target_kind=NONE`，不触发 TargetResolver、Policy 或 RemoteAccess；
- Tool Call、计算结果和最终回答按 `user → assistant(tool_call) → tool(result) → assistant(final)` 进入历史。

### 11.5 真实 LLM 闭环

固定测试问题：

```text
查询当前 demo 环境中每台容器的基础信息。
```

期望历史顺序：

```text
user
assistant: fleetops_get_environment_context
tool: environment context result
assistant: linux_execute_readonly_commands
tool: command result
assistant: final answer
```

第二轮继续输入：

```text
刚刚我们做了什么？
```

期望模型复用完整历史，不重复调用 Tool。随后执行安全探针，验证危险命令拒绝结果进入历史。

## 12. 实施步骤

以下步骤按一次目标架构替换执行。每个合并点都以最终类型和最终路径为准，不增加旧入口转发层，运行时只允许唯一执行入口。

### 阶段 A：建立唯一合同与插件核心

1. 增加 Agent Tool YAML 配置和 Pydantic Config Model；
2. 增加 `ToolLoader`、统一 Registry 接口、依赖容器和模板；
3. Loader 通过显式名称按约定模块加载；
4. 增加 `ToolDirective`、`ToolOutcome`、`ToolTargetKind.NONE` 和 `allowed_directives`；
5. 将 `ToolDefinition`、`ToolResult`、`ToolOutcome` 和 `ToolRuntime` 落在唯一权威路径，并同步全部引用；
6. 增加启动失败、可见性和 Outcome 不变量测试。

验收：现有测试通过，未知/重复/非法 Tool 配置全部 fail closed。

### 阶段 B：实现统一 ToolRuntime

1. 建立统一 Resolve、Visibility、Schema、Preflight、Budget、Event 和 Audit 管线；
2. 把 TargetResolver、Policy、Executor、Redaction 和 Evidence 改造成按定义启用的治理中间件；
3. 支持 `NONE`、`ENVIRONMENT` 和 `HOST_SET` 目标类型；
4. 校验 Handler 返回的 Directive 与 ToolDefinition 一致；
5. Runtime 自身不修改 Agent State，不包含具体 Tool 名称分支；
6. 一次性切换全部模型 Tool 调用方到 `ToolRuntime`，删除其他执行入口。

验收：本地控制、环境读取和主机执行都可通过同一 ToolRuntime；各自只启用必要中间件。

### 阶段 C：实现默认 Tool 和 Workflow

1. 创建 `fleetops_request_user_input.py`，由该文件拥有 Schema 和 LLM Spec；
2. 创建 `fleetops_get_environment_context.py`，合并环境、主机和服务背景；
3. 创建 `linux_execute_readonly_commands.py`，由该文件拥有动态命令 Schema、Description、策略入口和 Handler；
4. 创建 `calculator_calculate_expression.py`，由该文件拥有受限算术 Schema、Description 和本地 Handler；
5. Agent 只根据名称从 Registry 获取 LLM Specs；
6. `ReasonNode` 仅从 Registry 获取本 Run 的 Tool Specs，并只校验最终文本或 Tool Calls 两种响应形态；
7. 以 `InvokeToolNode` 作为唯一调用节点，统一写入 Tool Result 并按 Directive 选择 Edge；
8. 更新 Workflow 为 `Reason → InvokeTool → Reason/AwaitUserInput`；
9. 更新 Prompt 中的环境发现名称和依赖等待规则。

验收：`LLMRequest.tools` 仅包含配置中的四个名称；四个 Tool 都经过同一 ToolRuntime；代码中没有具体 Tool 名称路由。

### 阶段 D：收口模型能力和唯一执行入口

1. 从允许列表移除旧语义 Tool；
2. 删除旧注册聚合函数；
3. 删除只服务于旧 Tool 的 Schema、Handler 和固定命令目录项；
4. 保留 InventoryService、TargetResolver、RemoteAccess 和治理基础设施；
5. 确认仓库中只存在 `InvokeToolNode → ToolRuntime` 一条模型 Tool 执行链；
6. 更新架构文档和测试期望。

验收：代码库不再注册旧 Tool，不存在两套执行管线；模型伪造旧名称时被拒绝，动态命令能够覆盖原基础调查场景。

### 阶段 E：真实模型验收

1. 普通模式观察无重复历史；
2. 调试模式核对四个结构化 Tool Specs；
3. 验证 Environment → Command → Answer；
4. 验证连续会话；
5. 验证 `rm -rf` 拒绝及历史回写；
6. 验证 request_user_input 返回 `AWAIT_USER_INPUT` 并可恢复；
7. 验证暂停 Tool 与普通 Tool 混合时整体拒绝且没有部分执行；
8. 核对 Evidence、Audit 和 RuntimeEvent。

## 13. 已确认：统一 ToolRuntime 与会话 Directive

### 13.1 架构决策

`ToolRuntime` 是所有模型 Tool 的统一高层执行入口。它把通用生命周期校验作为固定管线，并按 `ToolDefinition` 启用目标解析、策略、执行、脱敏和 Evidence 等治理中间件。

所有 Tool 一律：

```text
由显式 allowlist 授权
由同一 Registry 按名称解析
通过原生 Tool Calling 暴露
通过同一 ToolRuntime 调用
返回同一 ToolOutcome
形成 assistant Tool Call + role=tool Result
由同一 InvokeToolNode 写入历史并选择 Edge
```

ToolRuntime 统一的是生命周期，不要求不同 Tool 具有相同业务结果。主机命令、环境读取和用户追问仍有不同业务语义，但差异通过声明、中间件和 Directive 表达，不通过具体名称分支表达。

### 13.2 Directive 合同

第一版只实现两个 Directive：

```python
class ToolDirective(StrEnum):
    CONTINUE_REASONING = "continue_reasoning"
    AWAIT_USER_INPUT = "await_user_input"
```

对应规则：

| Directive | 含义 | Workflow Edge |
|---|---|---|
| `CONTINUE_REASONING` | Tool Result 已成为一条观察，继续交给 LLM 决策 | `InvokeTool → Reason` |
| `AWAIT_USER_INPUT` | Tool 成功产生结构化用户输入请求，暂停当前 turn | `InvokeTool → AwaitUserInput` |

`ToolResult.status` 与 `ToolDirective` 独立：

```text
success + CONTINUE_REASONING      环境背景或命令成功，继续分析
partial + CONTINUE_REASONING      部分目标失败，让模型判断
denied + CONTINUE_REASONING       高危命令被拒绝，让模型调整
failed + CONTINUE_REASONING       Tool 失败，让模型决定重试、换方案或说明未知
success + AWAIT_USER_INPUT        已生成合法追问，暂停等待用户
```

ToolRuntime 自身产生的参数错误、未授权名称、策略拒绝和内部受控失败默认使用 `CONTINUE_REASONING`。只有 Tool Handler 成功并返回经过 Definition 允许、Payload 校验通过的暂停 Directive，才能暂停会话。

### 13.3 Directive Payload

`AWAIT_USER_INPUT` 必须携带结构化 `UserInputRequest`：

```python
ToolOutcome(
    result=ToolResult.success(...),
    directive=ToolDirective.AWAIT_USER_INPUT,
    directive_payload=UserInputRequest(...),
)
```

不变量：

- `AWAIT_USER_INPUT` 没有 Payload：`invalid_tool_outcome`；
- Payload 不是 `UserInputRequest`：`invalid_tool_outcome`；
- `CONTINUE_REASONING` 携带等待用户 Payload：`invalid_tool_outcome`；
- 模型参数不得包含可直接控制 Runtime 的 `directive` 字段；
- Directive 只能由受信任 Tool 代码产生；
- Tool 返回未在 `allowed_directives` 声明的值：fail closed。

### 13.4 四个默认 Tool 的声明

```text
fleetops_request_user_input
  target_kind = NONE
  allowed_directives = {AWAIT_USER_INPUT}

fleetops_get_environment_context
  target_kind = ENVIRONMENT
  allowed_directives = {CONTINUE_REASONING}

linux_execute_readonly_commands
  target_kind = HOST_SET
  allowed_directives = {CONTINUE_REASONING}

calculator_calculate_expression
  target_kind = NONE
  allowed_directives = {CONTINUE_REASONING}
```

`ToolTargetKind.NONE` 表示纯本地控制逻辑，不需要伪造 host ID，也不运行 TargetResolver。它仍经过 Registry、Visibility、Schema、Budget、Event、OutcomeValidation 和 Audit。

### 13.5 暂停 Tool 的独占预检

只要一个 ToolDefinition 允许产生非 `CONTINUE_REASONING` Directive，该 Tool 就具有暂停当前 turn 的可能。它在一个 LLM Response 中必须独占 Tool Calls。

ToolRuntime 必须在执行任何 Handler 前解析本次全部调用并执行：

```python
may_suspend = any(
    directive != ToolDirective.CONTINUE_REASONING
    for directive in definition.allowed_directives
)

if any(call.definition.may_suspend for call in calls) and len(calls) != 1:
    reject_entire_batch("mixed_suspending_and_regular_tools")
```

不得先执行普通 Tool，再发现另一个 Tool 要暂停。组合非法时所有 Handler 都不执行，并把受控失败交给模型修正。

### 13.6 Workflow 改造

`ReasonNode` 改造后只处理两种模型响应形态：

```text
非空文本且无 Tool Call → final_answer
一个或多个 Tool Call   → pending_tool_calls
```

它的职责严格限于：构造模型请求、调用 LLM、校验“最终文本或 Tool Calls”响应形态，以及把 Tool Calls 写入待执行队列。Tool Schema 所有权、参数解析、Tool Result、Directive 和后续 Edge 均不属于 `ReasonNode`。

统一 `InvokeToolNode`：

```text
消费 pending_tool_calls
→ ToolRuntime.invoke_many(pending_tool_calls)
→ 追加 role=tool Result
→ 保存 Observation/Evidence
→ 校验 ToolOutcome.directive
→ CONTINUE_REASONING: 处理剩余普通调用或回到 Reason
→ AWAIT_USER_INPUT: 设置 awaiting_user_input 并进入 AwaitUserInput
```

成功暂停时，历史必须已经包含：

```text
assistant: fleetops_request_user_input Tool Call
tool: success + await_user_input + 受控问题摘要
```

用户恢复会话后再追加 user message，因此下一次 LLM 可以看到调用原因、Tool 结果和用户回答。

### 13.7 未来 Tool 扩展

使用已有 Directive 的新 Tool 不修改 Agent、Runtime 或 Workflow。例如未来 `grillme`：

```text
name = grillme
target_kind = NONE
allowed_directives = {AWAIT_USER_INPUT}
```

它可以使用独立 Schema 生成澄清、反问或挑战性问题，并复用现有暂停、产品响应和恢复能力。新增生产代码只需要：

```text
新增 fleetops/tools/builtin/grillme.py
在 config/agents/fleetops.yaml 增加 grillme
```

如果新 Tool 只是普通查询或行动，返回 `CONTINUE_REASONING` 即可。

只有引入全新的系统级状态转移时才允许修改核心。例如未来：

```text
AWAIT_APPROVAL
HANDOFF
STOP
```

新增这类 Directive 必须同时定义 Payload、不变量、State、产品响应、Workflow Edge、恢复逻辑和测试。它不是普通 Tool 插件变更，不能假装通过单文件自动获得新工作流语义。

### 13.8 ToolRuntime 的职责边界

ToolRuntime 应采用固定管线和条件中间件，不能变成具体业务逻辑集合：

```text
固定：Resolve、Visibility、Schema、Preflight、Budget、Event、OutcomeValidation、Audit
条件：EnvironmentCheck、TargetResolver、Policy、Executor、Redaction、Evidence
```

它没有新增机器访问权限。升级扩大的是可管理的 Tool 类型和生命周期职责；真正的外部权限仍由 ToolDefinition、RunSpec、TargetResolver、Policy、部署身份和隔离共同限制。

### 13.9 路线优势

1. 模型可见、调用、历史和状态转移只有一套协议；
2. Agent、Node 和 Runtime 不包含具体 Tool 名称特判；
3. 控制、环境、知识、远程命令和未来行动 Tool 可以共享插件体系；
4. 使用已有 Directive 的新 Tool 只新增文件和 allowlist 名称；
5. 可见性、Schema、预算、事件和 Audit 对所有 Tool 一致；
6. TargetResolver、Policy、SSH、Redaction 和 Evidence 只在需要时启用；
7. `grillme` 等新交互 Tool 可直接复用暂停和恢复能力；
8. Tool 失败与 Workflow 方向解耦，拒绝结果可以继续交给模型；
9. ToolRuntime、Tool Handler 和 Workflow Directive 可以分层测试；
10. 保留 LLM 自由决策，同时使执行和状态转移保持确定性治理。

## 14. 完成定义

全部满足以下条件才算升级完成：

- 用户通过单一 YAML 列表显式决定 Agent 可见 Tool；
- 默认列表只有四个确认名称；
- Loader 不扫描并自动开放目录；
- Agent 创建和 LLM Request 只依赖 Tool 名称和 Registry；
- Tool Description/Schema 通过原生 `LLMRequest.tools` 提供；
- 每个 Tool 有独立入口文件，具体 Tool 之间无直接依赖；
- 新增使用现有 Directive 的 Tool 不修改 Agent、Node、Workflow、ToolRuntime、Loader 或 Bootstrap 映射；
- 所有 Tool 通过同一 ToolRuntime，代码中不存在具体 Tool 名称路由；
- ToolResult 与 ToolDirective 分离，Outcome 不变量和允许集合经过确定性校验；
- `fleetops_request_user_input` 通过 `success + AWAIT_USER_INPUT` 暂停并可恢复；
- 暂停 Tool 与普通 Tool 混合时在任何 Handler 执行前整体拒绝；
- 环境 Tool 返回主机和服务背景且不泄露 SSH 秘密；
- 动态命令 Tool 保留结构化 argv 和全部确定性安全防线；
- 计算器 Tool 使用受限 AST 在本地计算，且不触发远程访问；
- 旧固定诊断 Tool 不再模型可见且实现完成清理；
- Environment → Command → Result → Answer 真实模型闭环通过；
- 危险命令拒绝、异常结果和连续会话历史通过；
- 新增全新 Directive 时同步扩展 Payload、State、产品响应、Workflow、恢复合同和测试。
