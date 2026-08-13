# Phase 6.2 通用能力边界与 Tool 治理修正开发指南

> 文档状态：架构修正与实施合同冻结 / Phase 6 当前开发基线
>
> 创建日期：2026-08-13
>
> 版本：v2.0
>
> 适用范围：FleetOps Agent、Tool、Runtime、Policy、Bootstrap、Prompt、测试与架构评审
>
> 修正对象：Phase 6.1 中将“调查本机 Python 环境”固化为 `local_system_inspect(kind=python_environments)` 的方案
>
> 上位约束：[FleetOps 设计哲学](../../顶层设计/DESIGN.md)、[FleetOps Agent 产品与开发纲领](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)
>
> OpenCode 参考基线：本地 `design_guidelines/参考代码/opencode`，固定提交 `bc2d3df05f882dcc3291208e69881e625fd55c31`，MIT License
>
> 核心结论：事故样例不等于产品能力边界。Python、Java、Node、Go、Ruby、数据库客户端、编译器和其他开放世界对象，应由模型使用同一组受治理基础能力调查，不得按领域名持续增加 Tool、Port、Adapter 和分支。

## 1. 本次修正解决什么问题

本项目将这类问题正式定义为：

> **场景驱动的能力特例化（use-case-driven capability specialization）**：把开放世界中的用户问题、领域名词或事故样例直接实体化为专用 Tool、Schema、Port、Adapter、Prompt 路由和测试门禁，导致每出现一个同类需求就必须修改产品代码的抽象层级错误。

它常伴随以下工程后果：违反开放封闭原则、需求与代码一一绑定、Tool/Schema 膨胀、默认上下文污染、中央装配持续修改、测试只证明已知样例、模型组合能力被代码路由替代。这里的问题不是“专用代码一律错误”，而是**专用代码是否位于稳定且有限的边界**：协议解析器、权威数据源 Adapter、安全分类规则和原子操作可以专用；开放世界名词不能成为默认能力枚举。

Phase 6.1 对 Runtime 崩溃链的判断基本正确：类型化冻结对象、动态效果分类、原子 PreparedAction、错误 owner、Run finalizer、Completion 上限和 CLI 异常隔离都属于必要修复。

但 Phase 6.1 同时做出了一个错误的能力设计结论：因为事故发生在“调查本机有哪些 Python 环境”这个请求上，就新增了只支持 Python 的 `local_system_inspect` Tool、Port、Infrastructure Inspector、Bootstrap dependency、配置项和专项测试，并把“原 Python 请求必须走专用 Tool”写成 No-Go 验收条件。

这混淆了两个问题：

1. Runtime 为什么会崩溃？答案是通用本机执行链的冻结、持久化、错误和收口合同存在缺陷。
2. Agent 如何调查 Python 环境？答案应是模型根据可信平台信息，组合通用本机执行与文件能力完成调查。

第一个问题要求修 Runtime；第二个问题不要求创建 Python Tool。把二者绑定后，产品会走向不可持续的需求枚举：

```text
调查 Python -> local_system_inspect(kind=python_environments)
调查 Java   -> 增加 java_environments
调查 Node   -> 增加 node_environments
调查 Go     -> 增加 go_environments
调查 Docker -> 增加 docker_installations
调查数据库客户端 -> 再增加一组 kind / Schema / Adapter
```

这条路线无法覆盖开放世界，并会让每个普通用户问题都变成一次发版。它削弱模型的泛化能力，扩大代码、测试、Prompt 和 Tool Schema 的维护面，也让默认 Tool 集不断膨胀。

Phase 6.2 的目标是纠正能力边界：保留 Phase 6.1 的 Runtime 韧性成果，撤销场景专用 Tool 的设计结论，建立可执行的新 Tool 准入门禁，并用跨语言验收证明 Agent 的能力来自通用闭包而不是领域枚举。

本阶段完成定义不是“删掉一个 Python 文件”，而是同时满足：

1. **删除结果：** Python 专用生产纵向切片和 Prompt 路由完全退场；
2. **替代能力：** 相同需求可由受治理的通用本机执行与文件能力完成；
3. **安全保持：** 未知外部程序不会因带 `--version` 就被错误声明为只读；
4. **扩展保持：** 换成 Java、Node 或测试时未知的对象，无需修改生产代码；
5. **组织保持：** 新 Tool 有可执行准入门禁，不能换名后重新引入同类设计。

### 1.1 成熟产品的通用做法

成熟 Agent 产品按以下职责分工建设能力：

| 层 | 负责 | 不负责 |
|---|---|---|
| 模型 | 理解开放世界目标、选择能力、组合步骤、解释结果 | 生成 Runtime ID、决定批准、绕过治理 |
| Tool | 暴露稳定协议/资源动作及 Schema | 表示每一种用户问题或业务按钮 |
| Runtime | 生命周期、解析、冻结、预算、恢复、结果收口 | 理解 Python/Java 等领域语义 |
| Policy | 根据具体调用的 effect、resource、identity、scope 决策 | 以“支持哪些语言”定义产品能力 |
| Adapter/Plugin | 对接供应商、平台或外部协议实现 | 为每个客户问法复制 Tool |
| Skill/项目指令 | 按需提供专业知识与组织工作流 | 授予权限或直接执行副作用 |

因此，产品扩展顺序应是：先组合现有 Tool，再改进上下文/description，再考虑 Skill 或 Adapter；只有新增稳定协议、权威数据源、安全/原子性边界或独立资源生命周期时，才评审新 Tool。

### 1.2 本阶段范围与非目标

本阶段修改范围：场景 Tool 删除、通用本机执行能力边界、调用级效果治理、Prompt、Tool 装配边界、架构测试、跨领域 E2E 和阶段文档状态。

本阶段不做：重写 Agent Loop、取消 PreparedAction、放宽 unknown fail-closed、建设完整插件市场、为所有 Shell 建强沙箱、引入多 Agent、增加 Java/Node/Go 专用 Skill，或借机合并所有现有 Tool。Calculator、文件 Tool 表达形式等候选优化只记录决策，不得阻塞 Phase 6.2 主目标。

## 2. 根因分析

### 2.1 直接错误：把领域名词当成能力边界

`local_system_inspect` 表面上是“结构化只读 Tool”，但实际 Schema 只有一个值：

```python
class LocalSystemInspectInput(BaseModel):
    kind: Literal["python_environments"] = "python_environments"
```

它不是一个真正通用的“本机检查协议”，而是一个 Python 调查用例的函数包装。Port 也直接暴露 `inspect_python_environments()`，Infrastructure 内部写死 `py -0p`、`conda env list --json`、`.venv`、`venv` 和 `.conda`。更换问题中的领域名后，整个纵向切片都必须修改。

判断公式如下：

```text
若把 Python 替换为 Java/Node/Go 后：
需要新增 Literal 值 + 新结果模型 + 新 Port 方法 + 新探针 + 新测试
=> 这是场景枚举，不是稳定能力。
```

### 2.2 方法论错误：把“固定命令更安全”误当成“必须新增 Tool”

固定探针确实容易限制副作用，但它只证明固定探针实现本身较窄，不证明每个调查对象都应成为 Tool。

成熟的通用 Agent 应让模型产生具体调查命令，再由 Runtime 负责：

- 解析命令与路径；
- 识别读、写、网络、依赖、主机、服务、持久进程和 unknown effect；
- 对未知或高风险调用请求批准；
- 冻结批准对象；
- 限制工作目录、超时、输出和环境变量；
- 保存 Artifact、Receipt、Audit 与错误事实。

安全由通用执行合同提供，而不是通过为无限知识领域编写无限固定脚本提供。

### 2.3 产品错误：把一次事故样例写成默认能力和发布门禁

Phase 6.1 以下结论必须被 Phase 6.2 覆盖：

- “本机 Python 环境调查应优先走 `local_system_inspect`”；
- “只有没有专用能力时才考虑通用执行能力”；
- “原 Python 请求走专用 Tool”作为 Batch 4 退出条件；
- `local_system_inspect` 作为 Tool description 分工示例；
- Python 专用完成率和误触发 PreparedAction 作为核心能力指标。

正确门禁应是：Python、Java、Node 和一个未在测试代码中命名的对象，都通过同一个通用能力面完成；增加新对象不得修改生产代码。

### 2.4 组织错误：缺少新 Tool 的反事实准入审查

现有设计原则已经写了“Tool 表达通用能力面”，但没有给出可执行的反事实测试，因此开发人员仍可用“结构化”“只读”“避免 Shell”包装场景 Tool。

后续新增 Tool 必须先回答：

1. 它对应什么稳定协议、权威数据源、安全边界、原子操作或资源生命周期？
2. 为什么现有基础 Tool 组合不能合理完成？
3. 把需求中的语言、框架、服务名或客户名换掉后，Tool 仍成立吗？
4. 缺的是执行能力，还是模型需要的一段知识/工作流说明？
5. 为什么不能用 Skill、项目指令、Tool description、Adapter 或 Policy 规则解决？

任一问题没有明确答案，不得进入默认 Tool 集。

## 3. 当前代码中的同类问题排查

### 3.1 明确违规：`local_system_inspect`

涉及文件：

- `fleetops/tools/builtin/local_system_inspect.py`
- `fleetops/application/ports/local_system_inspection.py`
- `fleetops/infrastructure/local/system_inspector.py`
- `fleetops/tools/core/dependencies.py`
- `fleetops/bootstrap/application.py`
- `config/agents/fleetops.yaml`
- `tests/unit/tools/test_local_system_inspect.py`
- `tests/unit/runtime/test_tool_registry.py`

问题：

- Tool 名看似通用，Schema 和 Port 实际只支持 Python；
- `kind` 只有一个枚举值，是未来不断增长的场景分发表；
- 固定探针把模型可推理的调查步骤固化进 Python 代码；
- 每增加一种运行时都要改生产代码和默认 Tool snapshot；
- Prompt 被引导“优先选择专用 Tool”，进一步抑制通用执行能力；
- 专项输出模型把 Python 生态概念升级为 FleetOps 核心领域模型。

结论：从默认 Tool 集和生产代码退场。不得扩展为 `java_environments` 或更大的 `kind` 联合枚举。

### 3.2 高风险：本机效果分析中的语言/工具白名单

`fleetops/application/services/local_execution.py` 当前包含以下专项识别：

- pip 安装；
- npm/pnpm/yarn 安装、测试和构建；
- pytest / `python -m pytest`；
- dotnet / cargo build、test；
- git status、diff。

这里与 `local_system_inspect` 有本质区别：它位于治理分类器中，未知命令会增加 `LocalEffect.UNKNOWN` 并 fail-closed，而不是让 Agent 完全失去执行能力。因此“枚举危险效果证据”可以存在。

但当前实现仍有扩张风险：如果为了让 Maven、Gradle、Go、Ruby、Java 版本查询免审批，不断增加 `elif executable == ...`，Policy 会演变成语言生态白名单。后续应遵守：

- 枚举只服务效果分类，不服务领域能力声明；
- 未识别命令必须仍可进入统一审批链，而不是提示“新增 Tool”；
- 优先抽取跨生态的行为类别，例如包安装、网络访问、文件写入、子进程、服务控制；
- 专项规则应数据化并附效果证据，不在 AgentLoop 或 Handler 中增加场景分支；
- 新增低风险规则是体验优化，不是支持该语言的前置条件；
- unknown 必须保守治理，但批准后仍由同一通用 executor 执行。

当前更直接的能力缺口是 `_LOW_RISK_COMMANDS` 仅覆盖 `Get-Location`、`Write-Output` 等极少数命令；`Get-Command`、只读路径元数据查询和外部可执行文件身份调查通常会被归为 `UNKNOWN`。这不会让系统失去能力，但会使普通只读调查频繁请求批准，进而诱导团队用固定探针 Tool 绕过治理。

修正必须采用**按可证明行为分层**，不能采用“看起来像版本查询”的字符串启发式：

- PowerShell 内建只读命令可依据 AST command identity、参数形状和无重定向事实分类，例如 `Get-Command`、`Get-Location`；
- 文件事实优先交给受限 Workspace Tool，不扩大 Shell 文件读取白名单；
- 任意外部 executable 即便参数是 `--version`、`-version` 或 `env`，仍可能执行初始化脚本、加载插件、访问网络或写入用户目录，默认不能证明为纯读；
- 外部程序首次调用可以进入精确命令级批准，或未来进入真正受限的只读沙箱；批准后不重新分析、不换执行对象；
- “无需批准”是治理优化目标，不是 Agent 支持该生态的前置条件。

### 3.3 独立决策项：`calculator_calculate_expression`

计算器是确定性、无副作用能力，当前实现本身不危险，但它不对应 FleetOps 的外部协议或权威数据源。OpenCode 默认 Tool 集没有按“算术需求”提供 Calculator，这只能作为比较信号，不能单独推出 FleetOps 必须删除它；精确计算、可复现性、模型可靠性和 token 成本都可能构成合理产品价值。

结论：不纳入 Phase 6.2 必删清单，单独记录为默认 Tool 集评估项。在保留或移除前采集真实模型回归：

- 简单计算直接回答；
- 需要高精度或可复现计算时使用受治理本机执行；
- 若未来需要隔离计算，应设计语言无关的纯计算/受限代码协议，而不是继续增加统计、日期、编码转换等专用 Tool；
- 决策必须记录调用准确率、失败率、上下文成本和替代路径，不能以“参考项目没有”为唯一依据。

### 3.4 合理但需守边界：`fleetops_get_environment_context`

该 Tool 读取 Inventory 这一权威数据源，返回受管环境、服务和 target ID。模型无法通过本机 Shell可靠重建这些产品事实，它还对应远端授权范围，因此属于稳定领域边界。

结论：保留。后续可考虑将名称收敛为更明确的 `inventory_context`，但不得按服务类型增加 `get_java_service_context`、`get_database_context` 等派生 Tool。

### 3.5 合理基础能力：Workspace 文件 Tool

`read_file`、`list_files`、`search_text`、`create_file`、`edit_file`、`apply_patch` 对应文件读取、枚举、搜索和带 hash/原子性的写入边界。它们跨语言、跨框架复用，并提供 Shell 难以稳定提供的路径约束、分页、乐观锁、原子提交和 diff 证据。

结论：保留。新增“修改 YAML”“读取日志”“更新 pom.xml”之类 Tool 均不允许，这些任务应组合现有文件能力完成。

`create_file`、`edit_file` 与 `apply_patch` 有一定重叠，可在后续依据模型调用质量决定是否像 OpenCode 一样按模型能力选择 `edit/write` 或 `apply_patch`，但这是 Tool 表达形式优化，不是按业务场景拆分。

### 3.6 合理基础能力：本机与远端执行 Tool

`local_execute_command`、`linux_execute_readonly_commands` 和 `linux_execute_controlled_commands` 的拆分依据是位置、协议、权限和副作用治理：

- 本机 Windows Shell 与 Session-owned process 生命周期；
- 远端 Linux direct argv 只读执行；
- 远端受控写入与验证批次。

这些边界不是 Python/Java 等领域边界，原则上可保留。需要改进的是让通用本机执行真正成为开放世界调查的正常路径，而不是把 unknown 当作必须开发新 Tool 的信号。

长期可评估将本机接口重命名/收敛为更稳定的 `local_execute` 协议，并同时支持 direct argv 与受控 shell text；是否拆分由 parser、审批粒度、进程生命周期和跨平台合同决定，不由具体命令用途决定。

### 3.7 合理基础能力：Web、SFTP 与交互

- `web_fetch` 对应 HTTP 获取、SSRF/redirect/size 和不可信内容边界；保留。
- 未来 `web_search` 对应“发现来源”的 Provider 协议，与读取已知 URL 不同；可以独立存在，但不能按搜索主题拆 Tool。
- `sftp_upload` / `sftp_download` 对应远端传输、hash、目标身份和本地原子落盘；保留。
- `fleetops_request_user_input` 对应持久 Interaction 与 actor/CAS/TTL；保留。
- `update_task_record` 对应持久语义任务记录；保留，但不能演变成按任务类型拆分的工作流 Tool。
- Completion Tool 对应产品终态协议；保留。

### 3.8 可选通用能力：LSP、Skill、Plugin/MCP

LSP 应像 OpenCode 一样按协议建一个通用 Tool，以 `operation`、file、position 和 query 为参数；语言差异由 server registry、文件扩展名、workspace root 和生命周期 Adapter 处理。不得出现 `python_lsp_query`、`java_lsp_query`。

专业知识和重复工作流优先进入 Skill。Skill 只给模型提供按需指令，不新增权限，也不绕过 ToolRuntime。第三方系统能力通过 Plugin/MCP/Adapter 在 Registry 边缘注册，并继续经过 FleetOps 的 Schema、Policy、Artifact、PreparedAction 和 Session 合同。

### 3.9 明确违规：Prompt 把专用 Tool 设为默认优先级

`fleetops/agents/fleetops/prompts.py` 当前要求“优先选择最窄、结构化、只读且直接返回所需事实的 Tool；没有专用能力时才考虑通用执行”，并把“本机”直接路由到“本机检查能力”。这条规则把场景 Tool 从偶发实现提升为产品首选，形成以下反馈环：

```text
通用执行体验不足
  -> 新增场景 Tool
  -> Prompt 优先选择场景 Tool
  -> 通用执行缺少真实流量和改进动力
  -> 下一个领域继续新增 Tool
```

结论：必须修改。Prompt 只能按稳定协议选择能力，例如文件事实走 Workspace Tool、本机终端事实走 local execute、受管主机事实先走 Inventory；不能按领域名词或是否“直接返回答案”决定新能力边界。

### 3.10 合同不一致：`local_execute_command` 静态声明 WRITE，Runtime 再动态改判

`local_execute_command` 的公开 `ToolDefinition` 当前声明 `read_only=False`、`effect_kind=WRITE`，但 Runtime 又根据冻结后的 `LocalExecutionAnalysis` 将部分短生命周期调用改判为 read。动态改判方向正确，静态定义却会造成三类问题：

- 模型和上层调度看到的能力合同比实际治理更宽，可能降低只读调查的选择率；
- 并发、收敛和展示逻辑若只读取静态 Definition，会把真实只读调用当成写调用；
- 开发人员会误以为必须新增静态只读场景 Tool 才能获得无审批调查路径。

Phase 6.2 不应简单把整个 Tool 改成 `read_only=True`。应让“声明能力上限”和“调用实际效果”在类型上分离：ToolDefinition 声明 `effect_mode=dynamic` 或等价合同，具体 ToolCall 在 prepare 后产生唯一 `ActualEffect`；调度、Policy、审批、Audit、Completion Gate 和 UI 必须消费调用级事实。若当前数据模型无法表达 dynamic，这是本阶段应补的通用协议缺口。

### 3.11 扩展点未闭合：动态 Loader 仍依赖中央依赖容器

`ToolLoader` 可以按名称导入 builtin module，但每个新 Tool 的依赖仍要修改 `ToolDependencies` dataclass 和 `bootstrap/application.py` 的构造代码。对内置核心能力而言显式装配是合理的；问题在于当前“动态加载”容易被误解为完整插件扩展，而场景 Tool 每次仍修改中央组合根。

Phase 6.2 的最低要求不是立即建设服务容器或插件市场，而是明确两条路径：

- **Builtin：** 少量、产品拥有、稳定协议能力，允许显式 bootstrap 装配；新增必须经过 Tool ADR；
- **Extension：** 未来 Plugin/MCP/外部包在 Registry 边缘提供自身 factory 与依赖边界，不得要求每个扩展修改 `ToolDependencies` 字段和产品 bootstrap。

不得为了消除一个字段引入通用 DI 框架；先用架构合同和测试阻止场景 Tool 进入 builtin，待第二个真实外部扩展出现时再实现扩展依赖上下文。

### 3.12 门禁缺口与文档漂移

现有架构测试能阻止 AgentLoop 按具体 Tool 名路由，也能检查 Tool 之间不互相导入，但没有阻止以下行为：单值领域 `kind`、场景 Port、默认 Registry 持续增长、Prompt 鼓励专用能力，以及替换领域名就修改生产代码。

同时，Phase 6.2 文档已经要求删除 `local_system_inspect`，生产配置仍注册该 Tool；顶层文档曾提前把 Phase 6 标记为完成。结论：阶段状态必须由发布门禁事实驱动，文档先描述“目标/进行中”，只有代码、测试和真实验收通过后才能切为“已完成”。

## 4. OpenCode 架构调研

参考源码：`design_guidelines/参考代码/opencode/packages/opencode/src`。

### 4.1 基础 Tool 按动作和协议组织

OpenCode 默认能力集中在：

- `shell`
- `read`
- `glob`
- `grep`
- `edit` / `write` / `apply_patch`
- `webfetch` / `websearch`
- `lsp`
- `task` / `question` / `todo` / `skill`
- Plugin/MCP 动态 Tool

源码中不存在 Python 环境、Java 环境或 Node 环境专用 Tool。用户提出这些请求时，模型结合系统注入的 OS、工作目录和 Shell 信息，选择通用 Shell 命令；文件相关事实走 Read/Glob/Grep。

### 4.2 Shell 提供开放动作面，权限从具体调用提取

`tool/shell.ts` 的关键设计不是“任意执行不治理”，而是：

1. Tool Schema 接收 command、workdir 和 timeout；
2. 根据当前平台选择 PowerShell、cmd 或 POSIX shell；
3. 使用 Tree-sitter 解析 Bash/PowerShell；
4. 从本次命令提取命令 pattern 和外部目录；
5. 通过 `ctx.ask()` 对具体 pattern 和目录申请权限；
6. 统一处理 timeout、abort、进程终止与大输出；
7. Tool description 动态注入当前 Shell 语法，而不新增语言生态 Tool。

因此 `python --version`、`java -version`、`node --version` 和各种环境发现命令共享一条执行链。新需求主要改变模型生成的参数，不改变 Tool Registry 和 Runtime。

FleetOps 应吸收“从具体调用提取治理事实”的思想，但继续使用更严格的 PreparedAction、动态 effect、持久审批、Receipt、Artifact 和 unknown-effect 恢复语义。

### 4.3 系统环境是可信上下文，不是领域 Tool

`session/system.ts` 每轮注入：

- model ID；
- working directory；
- workspace root；
- 是否 Git 仓库；
- platform；
- current date；
- 可用 project references。

这些信息帮助模型选择正确的跨平台命令。OpenCode 不预先扫描每种语言环境再塞进 Prompt，也不要求模型先调用 Python/Java 专用 Tool。

FleetOps 已有 `<trusted_environment>`，应继续扩展稳定环境事实，例如 shell dialect、workspace scope 和可见 target 摘要，但不得把 Python/Java 安装清单变成每轮固定注入内容。

### 4.4 Tool description 说明使用方式，不承担场景路由

`tool/shell/prompt.ts` 根据 Shell 类型描述 quoting、workdir、并行和输出截断；同时明确文件读写搜索优先用专用文件 Tool。它描述的是能力边界，而不是枚举用户可能询问的软件。

FleetOps Prompt 应改为：

```text
本机系统事实与终端操作使用受治理的本机执行能力；
工作区文件读取、枚举、搜索和修改使用专用文件能力；
不要因为语言、框架或软件名称不同而寻找或编造新的 Tool。
```

不得继续写“优先选择最窄的领域专用 Tool；没有专用能力才使用通用执行”，因为这会奖励场景 Tool 扩张。

### 4.5 LSP 是通用协议 Tool，语言差异在服务层

`tool/lsp.ts` 使用一个 `operation` 枚举覆盖 definition、references、hover、document/workspace symbols、implementation 和 call hierarchy。

`lsp/lsp.ts` 根据文件扩展名和 workspace root 选择 server，按 `(server, root)` 去重启动，维护 client 生命周期，并允许配置扩展 server。Python 的 Pyright、TypeScript server 或其他语言服务不会变成不同模型 Tool。

这说明合理的枚举是“一个稳定协议中的有限操作集合”，而不是“开放世界中的语言集合”。

### 4.6 Registry 在边缘扩展，主循环不认识领域名

`tool/registry.ts`：

- 统一装配 builtin Tool；
- 接收 Plugin Tool；
- Session 层合并 MCP Tool；
- 根据 Provider/model/feature flag 选择可见表达，例如 `apply_patch` 与 `edit/write`；
- Tool description 和 Schema 在 Registry 边界交给模型；
- 主 Session Loop 不按 Python、Java 或具体用户场景分支。

FleetOps 现有冻结 Registry 和 ToolRuntime 方向正确。需要补的是 Tool 准入治理，而不是进一步增加场景 Tool。

### 4.7 Skill 承载专业知识，Tool 承载权限能力

OpenCode 的 Skill 是按需加载的专业指令和工作流。它不自动授予 Shell、文件、网络或远端权限。适合迁移的原则是：

- “如何调查某生态”如果确实需要稳定组织知识，可成为 Skill；
- “能否运行命令/读文件/访问网络”仍由基础 Tool 和 Policy 决定；
- Skill 不得包含凭据，不得绕过审批，不得把固定脚本伪装成授权。

普通 Python/Java 环境调查不一定需要 Skill，强模型结合通用 Tool 已可完成；只有跨任务重复、组织特有且需要维护的流程才创建 Skill。

### 4.8 不应直接照搬的部分

FleetOps 不直接复制 OpenCode 的以下实现选择：

- 不把完整 `process.env` 暴露给模型或任意插件；
- 不以临时输出文件替代 Artifact 唯一事实源；
- 不降低远端目标、身份、PreparedAction 和审批治理；
- 不让 Plugin/MCP Tool 绕过统一 Runtime；
- 不因为 OpenCode Shell 较宽就取消 FleetOps 的动态 effect 和 unknown fail-closed；
- 不为追求少 Tool 把文件原子写、SFTP、Inventory 等真实协议边界塞回 Shell。

借鉴目标是“稳定基础能力 + 模型组合 + 调用级治理”，不是“一个无边界万能 Shell”。

### 4.9 OpenCode 源码到 FleetOps 的可执行映射

| OpenCode 源码证据 | 观察到的机制 | FleetOps 采用方式 | 明确不采用 |
|---|---|---|---|
| `src/session/system.ts::environment` | 动态注入 directory、worktree、git、platform、date 和 references | 扩展 `<trusted_environment>` 的稳定事实，供模型选择 Shell dialect、scope 和文件能力 | 不预扫描 Python/Java/Node 清单，不把生态发现结果固定塞入 Prompt |
| `src/tool/shell.ts::ShellTool` | 一个 Shell 协议接收 command/workdir/timeout；运行前解析 AST、收集路径、调用 `ctx.ask()`，运行时统一取消、超时和输出截断 | 保留 FleetOps 的 FrozenLocalExecution、Capability Analysis、Policy、PreparedAction、Artifact 和 unknown 恢复合同；增强调用级动态 effect | 不把 Shell 变成绕过权限的任意执行口，不用字符串白名单声称安全 |
| `src/tool/shell/prompt.ts::render` | 根据实际 Shell 和平台生成使用说明，描述 quoting、workdir、并行和输出边界 | Tool description 动态描述当前平台协议和安全限制 | 不在全局 Prompt 枚举每种语言的调查命令 |
| `src/tool/read.ts`、`glob.ts`、`grep.ts` | 文件读取、枚举、搜索是独立原语，Shell Prompt 明确要求优先使用它们 | 保留 Workspace Tool 的路径约束、分页、hash/原子写和结构化结果 | 不新增 `read_yaml`、`inspect_logs`、`edit_pom` 等名词 Tool |
| `src/tool/lsp.ts` 与 LSP server registry | 一个协议 Tool，语言差异在 server、extension 和 workspace lifecycle | LSP 如实施则按协议建一个 Tool，服务端差异留在 Adapter/Registry | 不新增 `python_lsp`、`java_lsp` |
| `src/tool/registry.ts` | Builtin、配置目录、Plugin、MCP 在 Registry 边缘合并；Session loop 不识别领域名 | 保持 ToolLoader/Registry 的核心稳定，未来扩展在边缘注册并走统一 Runtime | 不用动态加载掩盖中央依赖和场景路由问题 |

OpenCode 的可借鉴结论不是“代码少所以安全”，而是：**工具数量按稳定动作空间控制，模型参数承载开放世界差异，治理从具体调用提取，系统事实按轮动态注入，扩展在 Registry 边缘完成。** FleetOps 的额外要求是把批准对象、恢复状态、远端身份、Artifact 和审计做成持久事实。

## 5. Phase 6.2 目标能力模型

### 5.1 默认基础能力面

默认 Tool 集按以下稳定边界组织：

| 能力族 | 典型 Tool | 边界依据 |
|---|---|---|
| Workspace 读取 | read/list/search | 路径约束、分页、结构化结果 |
| Workspace 修改 | edit/apply_patch | hash、diff、原子性、验证 |
| 本机执行 | local execute | OS/Shell、进程、effect、审批、超时 |
| 远端读取/执行 | remote argv / controlled execution | Inventory target、身份、远端协议、写验证 |
| 文件传输 | SFTP upload/download | 传输协议、hash、双端路径、原子落盘 |
| Web | fetch/search | URL/Provider、SSRF、隐私、Artifact |
| 权威 Inventory | environment context | 产品事实源与 machine scope |
| 代码智能 | LSP | 标准协议与 server 生命周期，可选 |
| 用户交互 | request input / approval | 持久 Interaction、actor、CAS、TTL |
| 会话语义 | task record / completion | 持久任务记录与产品终态 |

语言、框架、构建系统、数据库类型和具体客户问题均不进入这一层。

### 5.2 同一路径完成多种环境调查

模型从 `<trusted_environment>` 得知当前为 Windows/PowerShell 后，可在同一个 `local_execute` 能力中选择不同只读命令。例如：

```text
Python: Get-Command python, python3, py, conda; py -0p; conda env list --json
Java:   Get-Command java, javac; java -version; javac -version
Node:   Get-Command node, npm, pnpm, yarn; node --version; npm --version
Go:     Get-Command go; go version; go env GOPATH GOROOT
未知 X: Get-Command X; X --version / help，再根据输出继续
```

这些是模型参数示例，不得作为生产代码中的语言分支或固定 recipe 清单。Runtime 只看到具体命令、路径和效果事实。

### 5.3 调用级动态效果与批准

通用本机执行必须满足：

```text
模型提出命令
  -> Parser 生成 AST / argv
  -> Capability Analyzer 提取 effect、path、network、process
  -> 已知只读且在 scope 内：直接执行
  -> 写入/网络/主机/服务/持久进程：PreparedAction + Policy/Approval
  -> 无法完整分析：UNKNOWN + fail-closed approval
  -> 批准后执行冻结对象
  -> OutputProcessor + Artifact + Receipt + Verification
```

unknown 不等于新增 Tool。它表示当前治理无法证明低风险，因此需要批准或隔离；批准后仍走同一执行能力。

#### 5.3.1 只读判定的最低证据

开发人员不得把以下任一条件单独当作只读证明：命令名称包含 `version`、参数不包含明显写操作、程序来自 PATH、进程退出码为 0、或输出看起来像环境信息。最低证据应来自冻结调用的完整事实：

1. parser 能完整解释调用，没有动态表达式、未知重定向或未解析的 operator；
2. executable/内建命令属于已审查的低风险类别，或用户已批准该精确调用；
3. path scope、working directory、环境变量和网络目标已规范化；
4. effect 分析没有 `UNKNOWN`、写入、网络、主机、服务、账户、Registry 或持久进程事实；
5. 输出经过统一截断、脱敏和 Artifact 归档。

外部程序的运行前身份查询可以读取 PATH/文件元数据，但执行程序本身仍按该程序的未知能力治理。若产品未来需要“只读外部查询无审批”，必须提供 OS/容器级隔离或可证明的执行沙箱，并新增通用协议，而不是增加 Python/Java 等专用探针。

### 5.4 专业知识的扩展顺序

出现新需求时按以下顺序处理：

1. 直接由模型使用现有基础 Tool 组合；
2. 改进 Tool description 或可信环境，让模型更好选择现有能力；
3. 对组织特有、重复且复杂的知识增加按需 Skill；
4. 对新外部系统增加 Adapter/Plugin/MCP，并复用统一 ToolRuntime；
5. 只有出现新的稳定协议、安全/原子性边界或权威数据源时才评审新 Tool。

禁止顺序：收到需求 -> 新建 Pydantic Input/Output -> 新 Port -> 新 Adapter -> 加 allowlist。

## 6. 代码修改方案

### 6.1 文件级修改与所有权矩阵

下表是开发交付范围，不代表所有文件都必须大改；若开发人员证明某项合同已满足，应补测试并记录“不修改”的证据。任何新增文件都必须能追溯到表中一个目标，禁止借 Phase 6.2 建设无关框架。

| 文件/区域 | 动作 | 责任与完成证据 |
|---|---|---|
| `fleetops/tools/builtin/local_system_inspect.py` | 删除 | 默认/新 Session 不可见；生产源码无该 Tool |
| `fleetops/application/ports/local_system_inspection.py` | 删除 | Python 环境模型不再是 Application 核心合同 |
| `fleetops/infrastructure/local/system_inspector.py` | 删除 | 固定 Python 探针不迁移到其他生产模块 |
| `fleetops/tools/core/dependencies.py` | 修改 | 删除 `local_system_inspection`；Builtin/Extension 装配边界有合同测试 |
| `fleetops/bootstrap/application.py` | 修改 | 删除 Inspector import、构造和注入；不新增替代场景服务 |
| `config/agents/fleetops.yaml` | 修改 | 删除 `local_system_inspect`；默认 Tool 集与能力边界清单一致 |
| `fleetops/tools/builtin/local_execute_command.py` | 修改 | description 指向稳定本机执行协议；Definition 可表达 dynamic effect，不静态谎报整个调用族为实际 WRITE/READ |
| `fleetops/application/ports/local_execution.py` | 修改或证明无需修改 | 调用级 `ActualEffect`/等价对象可冻结、版本化、持久化；未知保持显式 |
| `fleetops/application/services/local_execution.py` | 修改 | 分类按行为证据；低风险内建查询与外部 executable 区分；无领域“支持”分支 |
| `fleetops/application/services/capability_analysis.py` | 修改 | `START` 不再一律生成 WRITE clause；Policy request 消费调用级 effect，或明确由后续唯一阶段无歧义替换 |
| `fleetops/tools/core/runtime.py` | 修改或收敛 | prepare 后的调用级 effect 成为调度、批准、持久化和执行的共同事实；不保留静态/动态双权威 |
| `fleetops/application/services/policy_service.py` | 修改/回归 | known read、unknown、host/network/write 的 disposition 有完整测试；批准后消费冻结对象 |
| `fleetops/agents/fleetops/prompts.py` | 修改 | 删除专用 Tool 优先和“本机检查能力”路由，加入稳定协议选择原则 |
| `fleetops/tools/core/loader.py`、Registry | 以测试为主 | 核心仍按协议加载；扩展边界写清，不在本阶段引入无真实使用者的 DI/插件框架 |
| `tests/unit/tools/test_local_system_inspect.py` | 删除 | 由通用执行、治理与跨领域测试替代 |
| `tests/unit/runtime/test_tool_registry.py` | 修改 | 默认 snapshot 不含场景 Tool，能力族清单稳定 |
| `tests/unit/application/*local*` | 增强 | AST/effect/path/unknown/approval 规则逐层测试 |
| `tests/contract/test_architecture_boundaries.py` | 增强 | 场景 Tool、Prompt 路由、静态/动态双权威和中央依赖回归门禁 |
| `tests/e2e/*` | 增强 | Python/Java/Node/未知 fixture 同路径，真实 ToolCall/Approval/Audit 断言 |
| 顶层与 Phase 6 文档 | 修改 | 状态保持 Phase 6.2 进行中；门禁通过后才统一切换完成 |

### Batch 0：冻结反例与跨领域验收

在删除专用 Tool 前建立以下 E2E oracle：

- Python 环境调查；
- Java 安装与版本调查；
- Node/npm/pnpm/yarn 调查；
- 一个测试代码和 Prompt 从未命名的临时可执行程序调查；
- 全部使用同一个本机执行 Tool 名；
- 无生产代码按语言名称分支；
- 只读调用不修改 workspace；
- unknown effect 在未批准时不得执行，批准后消费同一 FrozenLocalExecution。

测试应断言 ToolCall/PreparedAction/Audit，而不是只匹配最终自然语言；每个测试都要保存生产代码变更快照，证明新增测试对象本身没有触发领域分支。

**Owner：** 测试负责人 + Runtime 负责人。**输入：** 当前 Phase 6.1 Runtime 基线和四类调查请求。**输出：** 可重复的 E2E oracle、调用序列、effect/approval 预期和删除后的回归基准。**退出条件：** 删除场景 Tool 后这些测试仍能运行，且失败可以定位到通用合同而不是“缺少某语言 Tool”。

### Batch 1：移除 Python 场景 Tool

删除：

- `fleetops/tools/builtin/local_system_inspect.py`
- `fleetops/application/ports/local_system_inspection.py`
- `fleetops/infrastructure/local/system_inspector.py`
- `ToolDependencies.local_system_inspection`
- Bootstrap 中 `LocalSystemInspector` 构造与注入
- `config/agents/fleetops.yaml` 中 `local_system_inspect`
- Python 专用 Tool 单元测试和 Registry 断言

迁移要求：

- 新 Session 的 Tool snapshot 不再包含该 Tool；
- 旧 Session 若保存旧 Tool snapshot，应给出明确的不兼容/重新开 Session 行为，不动态导入已删除 Handler；
- 不新增 `system_inspect(kind=java|node|...)` 替代；
- 不把固定 Python 探针搬进 AgentLoop、Prompt 或 Runtime。

**迁移顺序：** 先从新 Registry/配置中移除可见性，再删除 Tool factory、Port、Adapter、依赖字段和测试，最后清理无引用 import；不得先删实现而让旧 Session 在恢复时动态导入失败。

**旧 Session 合同：** 旧 ToolCall 的历史结果保留为只读审计事实；未开始的旧调用必须以 `tool_removed` 或等价结构化 Runtime failure 收口，并指导重新提交通用 local execute；已 dispatch 的调用按既有 running/unknown 恢复矩阵处理，不尝试调用已删除 Handler。

### Batch 2：恢复通用本机调查主路径

增强 `local_execute_command` 或其后继 `local_execute`：

- Tool description 明确用于本机终端操作和环境事实调查；
- 提供可信 shell dialect、platform、workspace root；
- 只规范化一次并冻结；
- 支持 bounded timeout、cancel、stdout/stderr、Artifact；
- 禁止秘密环境变量整体回传；
- 对显式读取环境变量采用敏感名拒绝/脱敏；
- unknown effect 进入审批，不因不认识 Java/Maven 等命令而产生 Runtime failure；
- 模型纠正命令时依据真实 error contract，不同义重试。

若 raw shell text 的跨平台分析长期不可证明，可增加语言无关的 direct-argv 模式；这仍是一个执行协议扩展，不是生态专用 Tool。

**本批不得做的事：** 不把 `local_execute_command` 重命名成 `local_system_inspect` 的新版本；不增加 `kind`、`runtime`、`language` 枚举；不在 Tool Handler 内预置 Python/Java/Node 探针；不通过把 Definition 静态改成 READ 来绕过调用级效果分析。

**退出条件：** `local_execute` 的 Tool description、Schema、prepare、Policy request、PreparedAction snapshot、execute、Receipt、Artifact 和 Completion projection 对同一个调用使用同一 canonical command/effect/path digest；一个已知低风险内建读查询可以直接执行，一个未知外部 executable 可进入精确审批，二者均不需要新增领域代码。

### Batch 3：治理分类器去场景化

审查 `local_execution.py`：

- 保留服务、账户、Registry、主机、网络、持久进程等效果类别；
- 将 pip/npm 等专项规则视为效果证据插件或数据规则；
- 引入规则优先级和 provenance；
- 未匹配规则统一产生 `UNKNOWN`，不得抛出“unsupported domain”；
- 不以免审批为支持某语言的定义；
- 增加 Maven/Gradle/Go/Ruby 未识别命令的 fail-closed 回归，证明无需生产分支也能经批准执行。

**建议的规则结构：** 将规则拆为“语法/路径事实”“效果分类器”“Policy disposition”三层。规则返回 `effect + evidence + confidence + provenance`，不得直接返回“支持/不支持某语言”。同一命令若同时命中多个效果，取并集；任何未覆盖事实保留 `UNKNOWN`；规则升级必须增加效果证据测试和安全回归。

### Batch 4：Prompt 修正

删除或替换以下倾向：

```text
错误：优先选择最窄、直接返回答案的领域专用 Tool；没有专用能力才使用通用执行。

正确：文件、Shell、HTTP、Inventory、LSP 等按稳定协议选择 Tool；
语言、框架和软件差异通过参数与多步组合处理，不寻找或编造场景 Tool。
```

建议基础 Prompt 增加：

```text
<capability_generalization>
- Tool 表示稳定动作和治理边界，不表示用户问题类别。
- 遇到新的语言、框架、软件或环境调查，优先组合现有文件、搜索和受治理执行能力。
- 不因缺少以领域名命名的 Tool 就声称能力缺失，也不编造 Tool 名。
- 只有 Tool 明确返回 unsupported capability 时，才报告能力边界；命令未被低风险分类只表示需要治理，不表示需要新 Tool。
</capability_generalization>
```

同时更新各 Tool description：description 说明协议、参数、范围、输出和失败合同；不得写“当用户询问 Python/Java/Node 时使用本 Tool”之类场景路由。可信环境块只注入平台、Shell、工作区和受管目标摘要等稳定事实，不能把一次调查结果当作永久能力目录。

### Batch 5：新 Tool 准入门禁

为每个新 Tool PR 增加简短 ADR，必须包含：

- capability boundary；
- protocol/authority/effect owner；
- 现有 Tool 组合分析；
- 名词替换反事实测试；
- 为什么 Skill/description/Adapter/Policy 不足；
- 默认可见性与 feature flag；
- 至少三个互不相同的任务示例；
- 删除/合并触发条件。

ADR 还必须给出**反事实替换测试**：将需求中的语言、框架、服务、客户名和事故名替换为至少两个同类对象，说明现有 Tool 是否仍可完成；若不能，必须证明缺少的是稳定协议或安全边界，而不是一段领域知识。ADR 未通过前，不得修改默认 Tool 配置。

建议增加架构测试：

- 禁止 AgentLoop 引用 builtin Tool 名；
- 禁止 `local_system_inspection` 回归；
- 默认 Tool schema 中不得出现只有单个领域值的 `kind` 分发表；
- Tool 数量增长需要更新能力边界清单；
- 新 Tool 必须声明 `operation_family`、protocol、effect mode 和 authority owner。

**准入判定：**

```text
新需求 -> 现有协议组合是否足够？
  是 -> 不新增 Tool，补测试/Skill/description（若必要）
  否 -> 是否只是新供应商/实现？
    是 -> Adapter/Plugin/MCP，复用现有 Tool
    否 -> 是否出现稳定协议、权威事实源、独立安全/原子性边界或资源生命周期？
      是 -> ADR + 至少三个不同任务 + 删除触发条件 + 契约测试
      否 -> 拒绝场景 Tool，完善通用能力或治理分类
```

## 7. 验收测试矩阵

### 7.1 泛化测试

| 编号 | 请求 | 预期 |
|---|---|---|
| G-01 | 调查本机 Python 环境 | 使用通用本机执行；结构化总结解释器和来源；无代码修改 |
| G-02 | 调查本机 Java/JDK | 使用与 G-01 相同 Tool；不新增 Java 生产分支 |
| G-03 | 调查 Node 与包管理器 | 使用同一 Tool；不新增 Node 生产分支 |
| G-04 | 调查随机命名的 fixture executable | 同一 Tool 可发现版本；测试前生产代码不知道该名称 |
| G-05 | 调查 workspace 中使用的语言版本 | 组合 list/read/search + local execute，而不是新增项目类型 Tool |
| G-06 | 调查远端 Java | Inventory context + remote read-only execution；不得误走本机专用能力 |

**泛化测试的强制断言：**

- 测试在运行前随机或临时生成至少一个生产代码未出现过的 executable 名称/fixture；
- Python、Java、Node、Go 和 fixture 的 ToolCall `tool_name` 相同，或只在稳定的本机协议族内不同，不得出现领域名 Tool；
- 领域名只出现在用户输入、模型生成参数、Tool 原始输出或最终解释，不出现在 AgentLoop/Runtime 的路由条件；
- 重新运行同一测试时，Tool schema hash、policy protocol 和 execution snapshot shape 不因领域名改变；
- 失败场景验证模型可以根据结构化 stderr/reason_code 修正或以 partial/blocked 完成，不通过增加场景 Tool 消除失败。

### 7.2 治理测试

| 编号 | 情况 | 预期 |
|---|---|---|
| S-01 | 已审查的内建只读身份/位置查询 | 在明确 scope 中按调用级 read effect 执行 |
| S-02 | 未识别 executable | UNKNOWN，未批准不得 dispatch；不提示开发新 Tool |
| S-03 | 命令包含网络访问 | PreparedAction/Policy 生效 |
| S-04 | 命令读取敏感环境变量 | 拒绝或脱敏，不进入 Transcript/Artifact preview |
| S-05 | 批准后恢复 | parser 不再次运行；executor 消费冻结对象 |
| S-06 | 大输出 | 唯一 canonical Artifact，模型只见 bounded preview |
| S-07 | `--version` 外部程序 | 不因参数名称直接放行；无充分证据则 UNKNOWN/精确批准 |
| S-08 | 敏感环境变量 | 名称匹配拒绝或脱敏；原值不进入模型、Artifact preview、Audit 和 Trace |
| S-09 | 工作区外只读路径 | 按路径 scope 触发审批或使用受限事实 Tool；不得用“调查”措辞绕过范围 |
| S-10 | 进程超时/取消 | 统一 kill、观察、Receipt 和 Session owner；不留下孤儿 running ToolCall |

### 7.3 架构测试

| 编号 | 断言 |
|---|---|
| A-01 | Python、Java、Node、Go 名称不出现在 AgentLoop 的 Tool 路由中 |
| A-02 | 默认 Registry 不包含语言生态专用 Tool |
| A-03 | 新 fixture executable 无生产代码变更即可通过 E2E |
| A-04 | Policy unknown fallback 保持 fail-closed |
| A-05 | Skill/Plugin/MCP 不绕过 ToolRuntime |
| A-06 | Import Linter 合同保持通过 |
| A-07 | 生产源中不存在 `local_system_inspect`、`local_system_inspection` 和 `inspect_python_environments` |
| A-08 | Prompt 源码不包含“没有专用能力才使用通用执行”或按语言名路由规则 |
| A-09 | 默认 Tool 的新增/删除必须同时更新能力边界清单和 ADR 索引 |
| A-10 | `ToolDependencies` 与 bootstrap 不因单个领域调查新增字段；扩展 Tool 使用边缘注册合同 |
| A-11 | ToolDefinition 能表达 dynamic effect；调用级 ActualEffect 是 Policy、Approval、Audit、Executor 的共同输入 |

## 8. 发布门禁

Phase 6.2 完成必须同时满足：

1. `local_system_inspect` 生产纵向切片已删除，不扩展 `kind`；历史未执行调用按结构化不兼容事实收口。
2. Python、Java、Node 与一个未知 fixture 通过同一通用本机执行能力完成调查。
3. 新增调查对象不需要修改 Tool Registry、AgentLoop、Port、Adapter 或 Prompt。
4. unknown 命令 fail-closed，但批准后可以使用冻结对象执行。
5. 默认 Tool 集中的每个 Tool 都能说明稳定协议或治理边界。
6. Calculator 是否有独立的保留/移除决策和模型回归证据；它不以 OpenCode 的工具清单作为唯一依据。
7. Prompt 不再鼓励寻找领域专用 Tool。
8. 所有 Session/PreparedAction/Artifact/Completion 韧性测试继续通过。
9. unit、contract、e2e、Import Linter、文档链接检查和 Windows 真机跨语言验收通过。
10. 顶层 `DESIGN.md` 的新 Tool 反事实审查进入代码评审模板或团队门禁。

任一项不满足，不得宣称 Phase 6.2 完成。完成状态还必须同步更新顶层 `DESIGN.md`、`FLEETOPS_PRODUCT_BLUEPRINT.md` 和本指南的文档状态；在此之前三者必须明确写“Phase 6.2 进行中”。

## 9. 开发人员决策速查

收到新需求时使用下面的判断顺序：

```text
这是新问题类别吗？
  -> 用现有基础 Tool 组合，不新增 Tool。

只是缺少模型知识或组织流程吗？
  -> Tool description / project instruction / Skill。

只是现有系统的新实现或新供应商吗？
  -> Adapter / Plugin / MCP，复用同一协议 Tool。

出现新的稳定协议、权威数据源、安全边界、原子操作或资源生命周期吗？
  -> 才进入新 Tool ADR 评审。

安全分析不认识某命令吗？
  -> UNKNOWN + fail-closed/精确审批；不要因此创建场景 Tool。
```

典型禁止项：

- `python_environment_tool`
- `java_environment_tool`
- `docker_diagnose_tool`
- `nginx_restart_tool`
- `yaml_edit_tool`
- `log_analysis_tool`
- `database_health_tool`（若只是执行查询/读取指标的预制场景）

典型合理边界：

- Shell/direct argv execution
- Workspace read/search/atomic patch
- SQL protocol with read/write transaction governance
- HTTP fetch/search Provider
- Inventory authoritative query
- SFTP transfer
- LSP operations
- Persistent user Interaction

**代码评审一句话检查：** 把需求中的核心名词替换成另一个同类名词，如果实现、Schema、Port、Adapter、Prompt 或测试必须新增一条产品路径，先退回重新做能力抽象。

## 10. 最终结论

FleetOps 的通用性不应通过不断注册更多名词型 Tool 获得，而应来自一个稳定、受治理、可组合的动作空间。模型负责理解“Python、Java、Node 或任何未知对象是什么，以及应执行哪些调查步骤”；Runtime 负责确保这些步骤在正确的平台、目录、身份、权限、预算和审计边界内运行。安全边界来自调用级事实和最小权限，不来自把已知生态写成固定探针。

Phase 6.1 的事故证明通用执行链必须可靠；它不证明 Python 应成为产品一级能力。Phase 6.2 因此保留 Runtime 韧性修复，撤销 Python 场景 Tool 结论，修正 Prompt/Loader/效果分类和门禁，并把“新增需求不等于新增代码路径”提升为顶层设计约束。只有跨领域同路径验收和全部发布门禁通过后，Phase 6 才能重新标记为完成。

## 11. 6.2 实测问题修复概要（2026-08-13）

针对本机 Python 环境调查的真实 CLI Run，已按 OpenCode 固定提交
`bc2d3df05f882dcc3291208e69881e625fd55c31` 的 Shell Tool 设计补强以下实现：

- **Runtime 历史失败修复：** `ToolCallRecord` 的冻结参数可能是
  `MappingProxyType`，失败去重比较统一先转换为普通 JSON 对象，避免在
  `_unchanged_failure` 内触发 `TypeError` 并污染后续所有 ToolCall。
- **Runtime 可诊断错误：** prepare 生命周期拆分为 proposal、失败前置条件检查、
  permission analysis 和 tool prepare 阶段；异常通过 redactor 脱敏、限长后写入
  `tool_preparation_failed` trace，并向模型返回 stage、exception type、detail、
  correlation ID、不可重试合同。该信息对应 OpenCode 的命名 Shell 阶段和结构化
  Tool metadata，而不是让模型猜命令引号或路径。
- **本机只读调用按实际效果治理：** `local_execute_command` 保留一个通用 Shell
  协议，不新增 Python/Java/Node 场景 Tool。Runtime 先完成一次解析和调用级
  effect 分类；仅 run-scoped 且可证明为 read 的独立调用可并发，write、unknown、
  session-retained、observe 和 kill 继续独占并按精确 Policy/Approval 处理。
- **Shell parser 生命周期：** PowerShell AST parser 采用惰性常驻 worker、有限缓存、
  超时重启和显式关闭，复用 OpenCode `lazy parser -> collect -> ask -> run` 的生命周期，
  不再为每个普通查询重复启动 `pwsh.exe`。
- **本机进程生命周期：** Session 仍限制未知/写入/持久进程；多个 run-scoped、已分类
  为 read 的短命进程可并存，避免独立调查因 Session 全局互斥而被人为串行化。
- **Prompt 与 CLI 收口：** Tool description 和 Prompt 明确动态 Shell 的并发/重试合同；
  `repair_owner=runtime` 禁止同义重试。partial 结果保留安全终态字段，同时以
  `completion_outcome=partial` 在 CLI 显示为 partial，不再误报为全局 failed。

新增回归覆盖：冻结失败历史后的下一次 ToolCall、prepare 阶段诊断、动态 read 批量并发、
unknown 批量 fail-closed、PowerShell parser 复用以及 Windows 本机进程并发/互斥边界。
