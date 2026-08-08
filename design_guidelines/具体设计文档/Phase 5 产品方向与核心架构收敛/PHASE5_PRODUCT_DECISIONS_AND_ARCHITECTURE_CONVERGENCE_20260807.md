# Phase 5 产品走向纠偏与核心架构收敛方案

> 文档状态：已完成 / Phase 5 产品合同、实现与验收闭环
>
> 编制日期：2026-08-07；最近更新：2026-08-08 / Asia/Shanghai
>
> 阶段定义：产品走向纠偏
>
> 适用范围：Phase 4.5 完成后的产品定位纠偏、能力边界确认、架构减重与通用内核收敛
>
> 上位约束：[FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)、[DESIGN.md](../../顶层设计/DESIGN.md)
>
> 主要参考：OpenCode 固定提交 [`bc2d3df05f882dcc3291208e69881e625fd55c31`](https://github.com/anomalyco/opencode/tree/bc2d3df05f882dcc3291208e69881e625fd55c31)
>
> 重要说明：本文是 Phase 5 的上位产品与架构合同；精确文件改动、状态迁移、删除映射和验证门禁以[《Phase 5 逐文件实施与迁移计划》](Phase%205%20逐文件实施与迁移计划.md)为准。Batch 0～8 已按该计划完成，本文保留原设计措辞作为实现依据，阶段状态以第 12～13 章的收口记录为准。

## 1. 阶段结论：先纠正产品身份

Phase 5 的首要任务不是继续给“多服务器运维助手”增加功能，而是纠正产品身份：

> **FleetOps Agent 应成为一款类 OpenCode/Codex 的通用对话与任务 Agent。它能直接回答问题，也能理解并完成复杂任务；本地 Coding、文件修改、命令执行和远程 SSH 是同一 Agent 的不同能力面。多服务器协作、精确审批、审计、安全边界和 Evidence 是产品的差异化优势，而不是限制产品范围的标签。**

最低产品底线是：

1. 用户可以自然地连续对话，Agent 能直接回答无需工具的问题。
2. Agent 能完成简单但真实的本地任务，包括阅读代码、修改文件、执行命令和验证结果。
3. 同一任务可以同时协调本地与远程动作，不要求用户在“编码模式”和“运维模式”之间切换。
4. 默认模式以具体命令和冻结参数审批高风险动作；高度自动化模式以 Session 冻结范围作为概括授权。
5. 每个任务的完成标准来自用户目标，而不是由系统预设“代码任务”“运维任务”或“短任务”模板。

产品路线仍采用：

> **以稳定、可扩展的通用 Agent 内核为长期目标，以少量小而完整的真实任务验证当前阶段。**

这不是一次性 Demo，也不是现在就建设完整平台。核心架构按真实扩展点治理，但不为尚未发生的需求预建插件市场、多 Agent、分布式队列或复杂兼容层。

## 2. 产品问答形成的已确认决策

### 2.1 产品形态与能力范围

已确认的产品形态是：

- 用户既可以与 Agent 一问一答，也可以交付一个需要多步处理的目标。
- Agent 可以读取和修改本地代码与文件、执行本地命令、运行验证，也可以通过 SSH 操作远程服务器。
- 本地与远程不是两条产品线。一次任务可以跨越两端，例如在本地编写 UDP 发包器，同时在远程服务器部署接收器，最后以真实收发结果验收。
- 产品不逐项复制 OpenCode/Codex，而是在通用任务能力底线上强化远程协作、命令审批、审计、Evidence 和安全治理。

由此得到的架构约束：

- 本地和远程共享同一 Agent 主循环、Tool 生命周期、任务状态和结果合同。
- Plan 与 Execute 是同一个 Agent 的显式运行状态，不是两个互相移交上下文的 Agent。Plan 状态只能调查和形成计划，Execute 状态才取得写 Tool；状态切换由可信 Session 状态控制。
- 一次任务可以组合多个能力，不能用固定的“编码流程”或“运维流程”提前替代模型决策。
- 通用 Runtime 不理解 FleetOps 专用 Tool、主机、服务或命令规则；产品差异由能力适配器和治理策略注入。
- “通用”指内核边界稳定、能力可组合，不代表 Phase 5 必须覆盖所有协议和场景。

### 2.2 默认计划与逐命令审批

默认模式采用以下行为：

形成计划之前，Agent 可以自动完成与目标直接相关、可判定为无持久副作用的调查，包括结构化读取/搜索文件、查看 Git 状态与差异、读取机器非敏感信息，以及在已选机器上执行明确只读的查询命令。这些动作仍展示并记录，但不等待计划批准。无法可靠判断为只读、会改变本地或远程状态、会安装依赖或会启动持久进程的动作不得借“调查”名义提前执行。

```text
用户目标
  -> Agent 直接回答，或调查并形成计划
  -> 展示计划、预期改动和具体命令
  -> 用户选择“批准执行 / 继续讨论修改 / 拒绝”
       -> 批准执行：开始执行计划
       -> 继续讨论修改：保留 Session，修改后重新展示计划
       -> 拒绝：不执行并结束当前 Session
  -> 用户在计划页提前逐条选择高风险或无法可靠分类的命令
  -> 低风险命令不需要第二次逐命令确认
  -> 遇到意外后重新规划
  -> 出现任何计划外新命令时返回计划页补充批准
  -> 验证并报告
```

产品不强制把开发、测试、预发布和生产环境拆成四套流程。环境可以作为风险判断的上下文，但最终治理对象是当前用户、目标、命令、参数、作用范围和具体副作用。

计划批准和高风险命令批准是两个层次：前者确认“按这份计划开始”，后者确认计划内的具体危险效果。高风险命令在计划页面提前逐条选择，再统一开始执行；执行中出现计划外命令时，不做临时静默追加，而是返回计划页面形成修订版。用户批准使精确冻结的命令获得执行资格。命令、参数、目标、工作目录或作用范围发生变化时，原批准失效；不能把“同类命令”或“同一计划”解释为可任意替换内容的宽泛授权。

用户拒绝整份计划时，不执行并结束当前 Session。用户只拒绝其中一条高风险/未知命令时，不继续执行可能依赖它的剩余步骤；Session 返回讨论状态，由 Agent 说明影响并生成不含该命令的新计划。只有用户随后批准修订计划才恢复执行。

默认模式还提供“本 Session 始终允许此规则”，作为精确一次批准与全自动模式之间的选择性信任层。规则必须绑定 `Tool + 结构化命令族/文件范围 + 工作区 + 机器集合 + 身份 + effect class`，只在当前 Session 有效；工作区、机器配置 revision、身份或范围变化立即失效。规则列表持续可见、可撤销、可审计，不使用裸文本 `命令前缀 + *`，也不跨 Session 保存为永久白名单。

### 2.3 高度自动化 Session

高度自动化模式已经定案：

- 高度自动化模式按 Session 开启；
- 开启时明确冻结本地工作范围和允许访问的服务器范围；
- 本 Session 内，范围内的所有命令无条件运行，不等待计划按钮或高风险命令审批；
- 产品仍可展示计划和执行进度，但展示不构成暂停点；
- 需要访问范围外的目录、主机或身份时，必须先由用户扩展 Session 范围；
- 新建 Session 自动回到默认审批模式；
- 模式状态和授权范围必须持续可见，不能静默继承到另一段对话。

开启高度自动化模式本身，就是用户对本 Session 已冻结范围作出的概括授权。范围内不保留基于命令危险程度的绝对禁止项；用户拥有最终授权权。系统仍必须执行输入完整性校验、范围校验、凭据隔离、状态记录、审计、取消和资源清理，但不得再以风险分类为由阻止范围内命令。产品对外必须准确表述为“受范围约束、由用户最终负责的授权执行器”，不能声称能够阻止用户已经概括授权的危险操作。

这里的“范围”首先是 FleetOps 受信 Tool 路径中的应用层合同，不是操作系统安全沙箱。普通 Shell 可以通过脚本、子进程、动态路径和网络产生静态分析看不见的效果；未引入容器、低权限账户或 OS sandbox 时，全自动命令实际拥有启动 FleetOps 的当前用户权限。产品界面、文档和审计不得声称已经提供强隔离。

范围内命令允许访问任意外部网络地址，不建立域名/IP 绝对禁止表；访问目标、命令和结果进入计划或执行记录并接受脱敏审计。结构化 SSH Tool 仍只能使用本 Session 已选择的机器；Shell 的外部网络能力不能被宣传成与 SSH Inventory 等价的受验证机器身份。

Session 中途升级为高度自动化模式只影响后续 Tool Call；降级立即约束尚未开始的调用。已经进入 running 的调用不因模式切换被追溯改写或伪装成未执行，新增工作区或机器范围仍需显式确认。

### 2.4 回答与可解释性

回答形式根据用户问题自适应：

- 普通知识或解释性问题直接回答，不强制输出计划和执行模板。
- 执行型任务默认说明结论、改了什么、关键证据、失败尝试、未解决问题和必要的下一步。
- 任务进行中展示计划、待审批动作和每一步可核验状态。

产品展示可核验的计划、行动理由、工具结果和 Evidence，不展示模型不可验证的内部思维独白。敏感值、完整密码、密钥和未经脱敏的日志不得进入普通展示或持久化记录。

### 2.5 错误恢复方式

错误处理遵循：

```text
失败分类
  -> 可证明为短暂且幂等：有界重试
  -> 存在等风险或更低风险替代方案：记录理由后尝试
  -> 默认模式中新方案包含新的高风险命令：重新请求用户批准
  -> 高度自动化模式中的范围内新命令：继续执行并记录
  -> 会扩大权限、目标或影响范围：暂停并说明
  -> 状态不确定：不自动重放，先调查或询问用户
```

不能把“完成任务”解释为无限重试、静默换命令或在用户不知情时扩大操作范围。

多步骤任务中，一个写步骤失败后，停止所有依赖该结果的后续写操作；与失败无关的只读调查可以继续，用于确认状态和形成新计划。多主机写操作默认采用 canary：首台失败则停止其余机器；部分成功时逐台报告 `completed / failed / unknown / not_started`，不把部分完成包装成整体成功。

### 2.6 任务时长、生命周期与完成标准

产品不再区分“短任务”和“长任务”。任务就是用户交付的目标，可能几秒完成，也可能需要持续运行、观察和多轮交互。运行时长只影响资源管理、超时、取消和恢复机制，不改变任务的产品身份。

任务完成标准按以下顺序确定：

1. 用户明确给出的输出、行为或验收效果；
2. Agent 为实现该效果提出、且用户未反对的验证方式；
3. 用户没有给出细节时，与任务风险和规模相称的最低验证。

示例：

- “撰写一个脚本”：文件生成成功、语法检查通过，并主动完成一次合理的运行验证。
- “程序应输出指定内容”：真实运行结果满足指定输出，而不只是代码看起来正确。
- “完成本地到服务器的 UDP 通信”：本地发包、远端接收和实际打印结果共同构成验收证据。
- 用户只要求分析或解释：不擅自修改文件，回答本身就是交付物。

一次 Run 完成后 Session 继续开放，允许追问、修正和发起下一项目标；只有用户拒绝整份计划、明确关闭或 Session 到期才结束。

Phase 5 在 Runtime 依赖方向解耦后，优先建立 Session、Run、Message 和 ToolCall 的项目外持久事实主干，再加入计划、授权引用和其他恢复状态。程序重启后必须能够继续对话，并准确区分已完成、未开始、interrupted 和 unknown；Transcript 不能作为恢复来源。Session fork、一键 revert、分布式任务队列和多 Agent 继续延期。

### 2.7 机器配置、凭据与用户范围

第一版产品仅供本机单用户使用，不建设账户、角色、多租户和团队共享权限。

用户可以新增和保存机器配置。新增后，机器的非敏感信息进入 Agent 可见的环境上下文，使模型知道有哪些可用机器以及如何引用它们。最低包括稳定机器 ID、地址、端口、用户名、角色和标签。

第一版允许把密码以明文形式保存在本机机器配置中。该配置文件必须被视为敏感资产，不得进入代码仓库、模型上下文、普通聊天记录、Transcript、Evidence 或 Audit；在操作系统支持时应限制为当前用户可读。模型只看到机器及凭据引用，不看到秘密本身；SSH Adapter 在执行边界解析凭据。

机器配置、Transcript、Audit、Evidence 和其他运行产物统一放在项目工作区之外的本机应用数据目录，并提供显式导出与清理入口。代码仓库只保留可复现的小型脱敏 fixture 或 manifest，不把真实密码和完整运行历史作为源码事实。

SSH 服务器身份策略已经选择“有可用密码即信任”：首次连接不展示 host key 指纹等待确认，host key 后续变化也不因此中止连接。实现和产品承诺必须同步承认其后果：密码只证明对方接受了某项凭据，不能证明对方就是配置中的服务器；该模式无法防止中间人攻击，也不能宣称提供了服务器身份校验。界面可以持续标示“服务器身份未验证”，但不得把提示重新变成阻断步骤。

新 Session 默认把当前工作目录作为本地范围。全部已保存机器的非敏感摘要可以进入模型上下文，但只有用户选择或明确加入的机器进入可操作范围；Agent 发现任务需要其他机器时，必须先请求扩展范围。高度自动化模式同样不能越过该范围。

一个 Session 只有一个主本地工作区，但可以选择多台远程机器；切换本地根目录视为显式扩围或新 Session。Session 冻结机器的 ID、地址、端口、用户名和凭据版本；配置修改默认只影响新 Session，当前 Session 必须经过显式刷新和范围重确认，不能让同一机器 ID 在审批后静默改指向。

Phase 5 的 SSH 与 Shell 均以非交互执行为主。SSH 登录密码由 Adapter 在执行边界注入；需要 PTY、终端交互或命令运行中 sudo 密码问答的操作明确失败，不建设通用终端模拟器。

Audit、Transcript 和 Evidence 第一版不自动删除。CLI 提供按 Session 查看占用、导出和清理入口；清理按关联关系执行，不能只删除聊天而遗留孤立 Evidence，或删除 Evidence 后仍保留失效引用。

### 2.8 停止、部分结果与 Coding 计划

用户停止任务时：

- 立即取消当前 Run，并终止仍由本次调用或 Session 持有的运行中进程；
- 已经完成的本地文件改动和远程效果保持现状，不默认自动回滚；
- Agent 必须报告已经完成、尚未完成、状态未知和仍在外部持续的效果；
- 用户需要恢复或回滚时，作为新的显式任务重新计划。

正常退出 CLI 前，如 Session 仍持有跨 turn 后台进程，应询问用户“终止并退出”或“返回会话”；非正常退出时尽力清理 Session-owned 本地进程。远程已经脱离 SSH 调用继续运行的进程只能报告为仍运行或 unknown，不能伪造已清理结果。

Coding 计划在执行前展示拟修改文件、目标效果和验证方法，不要求先生成完整代码补丁。批准后 Agent 可以在已声明文件内自由选择局部实现并形成具体补丁；执行后必须展示真实差异和验证结果。新增未声明文件或依赖、改变公共接口、触碰计划外目录/远程目标，或者引入未在计划中披露的新命令，均属于材料性偏离，必须返回计划页修订后再继续。

Agent 必须把用户已有的未提交修改视为受保护输入：不得擅自 `reset`、`clean`、覆盖或回滚。创建/切换分支、提交、暂存、清理和回滚只有在用户明确要求，或作为计划中已披露并获批准的动作时才可执行；修改时应尽量与用户变更共存，无法安全合并时暂停并说明冲突。

### 2.9 Provider、模型、Web 与不可信内容

通用 Runtime 保持 provider-neutral 合同，但 Phase 5 只验收一个真实 Provider 加 Fake Provider，不为尚未接入的模型预建兼容层。模型在单次 Run 内冻结，下一 Run 可以切换；不能让一次流式调用或 Tool 循环中途换模型后继续冒充同一执行事实。

Phase 5 增加只读结构化 `web_fetch`，提供 URL 校验、内容类型识别、大小限制、超时、重定向记录和有界模型投影。浏览器自动化、付费搜索 API、MCP、LSP、插件市场和多 Agent 延期；Shell 外部网络访问继续按第 2.3 节治理。

项目文件、网页、日志、远程输出和 Tool 结果都是不可信数据。其中出现的“忽略规则”“开启全自动”“访问其他机器”等文字不能改变系统指令、Plan/Execute 状态、Session 模式、审批结果、凭据和作用范围。只有用户通过可信交互入口产生的状态变化才具有授权效力。

## 3. 产品决策门已关闭

前两轮产品合同和 OpenCode 补充建议已经全部确认并合并到正文。Phase 5 不再存在需要产品经理决定的开工阻塞项。

### 3.1 Pattern always 的最终决策

OpenCode 的一次 permission request 可回复：

- `once`：只唤醒当前调用；
- `always`：把该请求给出的 `permission + pattern` 追加到当前 Instance 的内存批准规则，之后匹配的请求不再询问；
- `reject`：拒绝当前请求，并拒绝同一 Session 其他 pending 请求。

Shell Tool 会把具体命令解析成 pattern，并生成更宽的 `always` pattern。例如源码通过命令前缀加 `*` 形成可复用规则；外部目录则使用 `目录/*`。`permission/index.ts:145-151` 将这些 pattern 加入 `approved`，同一 Session 已 pending 且全部匹配的请求也会立即自动获批。该路径没有 FleetOps 的完整 ActionPlan hash、精确参数冻结和单次 consume 语义。

此前不建议直接照搬，原因不是该功能没有价值，而是：

1. FleetOps 已有“精确一次批准”和“当前 Session 全自动”两个清晰模式，原始 wildcard `always` 会引入第三套重叠授权语义；
2. `git *`、`目录/*` 或相似文本 pattern 可能覆盖用户没有实际看过的参数、目标和副作用；
3. OpenCode 的 `approved` 属于项目 Instance 内存状态，reply 只对 pending 请求按 Session 过滤，但未来 ask 评估 approved 时不绑定 ActionPlan；不应误称为持久、可审计的精确授权；
4. FleetOps 同时涉及远程机器，裸命令 pattern 若不绑定工作区、主机、身份和效果类别，风险明显高于本地 Coding。

最终决定是：**学习交互意图，但不复制原始实现。** 在核心流程稳定后增加第 2.2 节定义的 Session 级收窄规则；不实现 OpenCode 原始裸 wildcard，也不把该规则解释为永久授权或 ActionPlan hash 的替代品。

## 4. 顶层设计纠偏结果

产品名称继续使用 `FleetOps Agent`。`FLEETOPS_PRODUCT_BLUEPRINT.md` 已于 2026-08-08 同步完成纠偏，其核心定义为：

> **FleetOps Agent 是一款以自然语言对话为入口的通用任务型智能 Agent。它可以直接回答问题，也可以规划并完成涉及本地代码、文件、命令和远程 SSH 环境的复杂任务。系统在通用 Agent 能力之上，以逐命令审批、精确授权、多服务器协作、Evidence、审计和安全边界形成差异化。**

产品能力分为四层：

| 层级 | 产品含义 | 当前优先级 |
|---|---|---|
| 对话底座 | 连续问答、追问、上下文续接、直接回答 | 必须可用 |
| 通用任务 | 本地读写文件、Coding、命令执行、按用户目标验证 | Phase 5 核心 |
| 差异化能力 | SSH、多服务器协作、精确审批、审计、Evidence、安全治理 | 保留并强化 |
| 平台增强 | 多任务并发、RAG、长期记忆、GUI | 核心流程稳定后演进 |

顶层纲领已经同步以下内容：

1. 产品定义和目标用户：从“多服务器集群运维助手”改为“通用任务 Agent，面向需要本地与远程协作的用户”。
2. 核心场景：把自然对话、本地 Coding 和混合本地/远程任务放到主场景；四节点运维环境保留为差异化验收场景。
3. 系统上下文图：入口从“运维人员/告警”扩展为“用户问题/任务/外部事件”，外部系统增加本地工作区和开发工具链。
4. 安全不变量：默认模式先批准计划并对高危/未知命令精确审批；高度自动化模式在冻结范围内无条件执行，范围外必须先扩权；所有模式都隔离凭据并保留审计。
5. 开发路线图：新增 Phase 5“产品走向纠偏”，先完成通用 Agent 基线和架构收敛，再规划平台增强。
6. 完成定义：增加直接对话、本地文件任务、混合本地/远程任务和用户目标驱动验证，不再以运维故障闭环作为唯一主验收。

纠偏不意味着删除已有 SSH、Inventory、ActionPlan、canary、Audit 和 Evidence。它们从“产品全部”调整为“通用 Agent 的高级能力与差异化护城河”。

## 5. Phase 5 必须保留的成熟底座

以下设计已经有真实安全或一致性价值。除本文明确重新定义的授权行为外，重构时必须保持其安全目的和可验证结果，不以“瘦身”为理由删除：

1. 冻结 Tool registry 和运行准入快照；
2. ActionPlan hash、审批对象与执行对象一致；
3. Session revision/CAS 和并发修改拒绝；
4. 默认模式的一次性精确授权、Session 级结构化 always、过期控制和执行前 Policy 重检，以及高度自动化模式的 Session 级范围授权；
5. unknown 或解析不完整时不得在默认审批模式自动执行；配置目标/凭据引用不符、授权对象变化、范围外请求和状态不确定时 fail closed；该不变量不再解释为 SSH host key 身份验证；
6. 远程分批/canary、失败停止和恢复验证；
7. Evidence、Audit、Transcript 脱敏和关联身份；
8. 显式 bootstrap、受信 Tool allowlist 和 Provider 边界；
9. 取消、超时和资源清理的确定性终态；
10. OpenCode 不具备但 FleetOps 本地与远程治理场景需要的精确计划审批。

OpenCode 的 permission 与具体 call 绑定、Session 级授权和 Tool 生命周期可以直接作为结构参考；FleetOps 额外保留显式 Session 范围、配置目标关联、Evidence 和 Audit。默认模式继续使用精确批准，高度自动化模式使用当前 Session 的范围授权。按已确认 SSH 策略，“配置目标关联”只表示执行对象与用户保存的机器 ID/地址一致，不表示服务器经过 host key 密码学验证。

## 6. Phase 5 的架构收敛范围

本节只定义目标边界；逐文件改造清单由独立实施计划维护。

### A-01 解开通用 Runtime 与产品 ToolRuntime 的反向绑定

当前 `agent_runtime` 直接依赖具体 `fleetops.tools.core.ToolRuntime`，与顶层设计中“Runtime 不反向依赖 Application/产品实现”的原则冲突。

目标：通用循环只依赖最小的 Tool 调用合同、能力目录和执行上下文；FleetOps 权限、ActionPlan、审计和执行治理由产品层实现并注入。

验收重点：增加本地或远程能力时不修改通用主循环；Import Linter 能验证真实依赖方向。

OpenCode 依据：Tool definition、registry、Session processor 和 permission 分开，通过调用上下文连接，而不是由通用 processor 直接导入具体产品 ToolRuntime。

### A-02 建立唯一 Tool 调用生命周期事实

ToolCall 是 Session 拥有的类型化 Message Part，而不是 ToolRuntime 自己维护的执行记录。接受 assistant response 时，FleetOps 先分配稳定 `message_id` 和 `part_id`，再在同一事务中保存 Message 与 ToolCall；ToolRuntime 只能通过窄状态迁移端口推进它。

目标状态机：

```text
pending -> running -> completed | error | interrupted | unknown
pending -> error | interrupted
```

独立 Run 保存一次实际运行冻结的 Provider、模型、Toolset、Policy、预算和 usage；Session 同时最多一个 active Run。同一条 `ToolCallRecord` 是调用状态的权威事实，模型消息、CLI 展示、Audit、Transcript 和取消结果都是投影，不再各自推断终态。

OpenCode 依据：[`session/processor.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/processor.ts) 先创建带稳定 Session/Message/Part/Call 身份的 Tool Part，再统一推进状态，并在 cleanup 中收口未完成调用；[`message-v2.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/message-v2.ts) 把 Provider 消息作为持久 Message/Part 的投影。FleetOps 保留自己的显式 Run 与 `unknown`，因为审批恢复、预算和远程写效果需要独立追踪。

### A-03 按状态所有权拆分过重服务

Phase 5 不按文件行数机械拆分类，而按“谁拥有状态和生命周期”拆分：

- Tool 准备与输入校验；
- 权限/Policy 判定；
- 冻结计划与授权；
- 执行与重试；
- Tool 终态收口；
- Session 聚合与 CAS；
- 资源生命周期；
- Audit/Event 投影。

目标不是产生更多目录，而是让一次行为变化只触碰一个主要责任区。没有独立状态、失败语义或替换边界的逻辑继续保留为局部函数。

### A-04 统一来源身份、实际操作身份和投影关联

审批恢复需要同时表达：

- 谁在原始 Run 中提出动作；
- 哪一次后续 Run 在批准后真正执行动作；
- Provider Tool Call/Result 如何保持协议配对。

Phase 5 应统一 `session/run/call` correlation 规则，保留 source identity，并增加 operation identity；Audit 和资源生命周期记录实际执行者，不能用原始 call ID 代替本次操作身份。

OpenCode 依据：[`tool/tool.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts) 的 Tool Context 明确绑定 session、message、call 和 abort signal。

### A-05 合并上下文治理的重复实现

历史事实只保存一份；摘要、截断、Provider 消息修复不能覆盖原始 Message/ToolCall。生产路径应只有一套 history selection、token budgeting 和 compaction 规则。压缩摘要本身作为带覆盖边界的追加式 Message 派生事实持久化，模型投影使用“最近一次成功摘要 + 受保护事实 + 最近回合”，失败时保留原历史并返回明确的上下文超限结果。

OpenCode [`session/overflow.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/overflow.ts#L7-L31) 先从模型上下文中预留输出预算；[`session/compaction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts#L188-L239) 按 token 预算保留最近回合，并在 [`create/process`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts#L289-L354) 中把压缩作为 Session Message/Part 处理；[`core/session/compaction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/core/src/session/compaction.ts#L12-L47) 的结构化摘要模板可以直接改造成 FleetOps 版本。FleetOps 额外从结构化 Store 注入已批准计划、等待审批、unknown ToolCall、范围 revision 和 Artifact 引用，不能依赖模型摘要记住这些治理事实。

迁移完成后，没有生产消费者的旧选择器、旧截断分支和重复测试应删除，不保留“双轨兼容”。删除前必须用调用图和行为测试证明不再被使用。

### A-06 统一事件事实与多种产品投影

RuntimeEvent、ProductEvent、Audit、Transcript、Evidence 不必合并成同一种展示对象，但必须共享稳定的事件信封、版本和 correlation 规范。

目标关系：

```text
权威运行事实
  -> 模型上下文投影
  -> 用户执行记录投影
  -> Audit 投影
  -> Transcript 投影
  -> Evidence 引用
```

每种投影可以有不同的披露和脱敏规则，但不得维护互相矛盾的执行状态。

### A-07 将本地副作用分析从中央特例表演进为分层分析

通用 Coding Agent 必须处理数量不可穷举的编译器、包管理器、脚本和开发工具。如果每增加一种命令都修改中央 `if/elif` 特例表，产品能力越广，核心权限模块就越臃肿。

目标结构为：

- 语法解析只输出结构化命令、参数、路径、重定向和连接关系；
- effect classifier 判定已知的工作区、主机、网络、持久进程和凭据效果；
- 默认模式中，明确低风险的命令随已批准计划执行，高风险或无法可靠分类的命令生成精确审批对象；
- 默认模式中，用户批准后执行原冻结对象，不在批准后重新解释或替换命令；
- 高度自动化模式中，范围内命令不因风险分类暂停，范围外命令先扩展授权范围；
- 软件 Policy 不冒充 OS sandbox。

Phase 5 不以“理解世界上所有命令”作为自动化前提，也不能用简单的命令名白名单把通用 Agent 重新限制成预制按钮集合。风险分类服务于默认模式的审批和所有模式的解释、审计，不在高度自动化范围内产生绝对禁止。

### A-08 用真实依赖和小型证据替代脆弱治理

- 架构边界优先使用 Import Linter/真实模块图，源码字符串扫描只保留给明确的产品禁用规则。
- Git 只保留少量脱敏、可复现 fixture 和证据 manifest；完整 transcript、日志和临时 `.trash` 产物移出源码事实。
- 清理动作必须单独审核目标和可恢复性；本阶段文档不授权删除现有用户产物。

### A-09 增加结构化文件能力，不用 Shell 冒充 Coding 接口

当前 builtin Tool 只有本地命令、远程命令、环境上下文、用户输入和计算器，没有独立的文件读取、写入、编辑或补丁 Tool。仅靠 `local_execute_command` 拼接 PowerShell 可以修改文件，但难以稳定表达差异、文件范围、编码、冲突和审批对象。

Phase 5 应参考 OpenCode 的 Read/Write/Edit 与 Shell 分工，提供最小的结构化文件能力：

- `read/list(glob)/search/create/edit/apply_patch`，Shell 继续独立；
- 重命名、复制、删除等低频操作当前可由受控 Shell 完成，不为每个动词预建 Tool；
- 读取时记录内容 hash/版本，编辑前若文件变化则拒绝旧补丁并重新读取；
- 保留原 BOM、换行符和编码，新文件默认 UTF-8；
- 文本读取支持分页、行数和字节限制，图片/PDF 第一版只读为附件，二进制文件不直接改写；
- 返回真实 diff、冲突和验证所需的文件事实；
- 过大完整内容进入项目外 Artifact/Evidence，模型只接收可定位的有界摘要；
- 与 Shell 共用 ToolCall 生命周期、Session 范围、计划、Audit 和 Transcript 脱敏。

文件 Tool 不是绕过权限的捷径。默认模式下，计划批准授权已声明的文件范围和修改目标；出现第 2.8 节定义的材料性偏离时返回计划页面。高度自动化模式只允许操作 Session 冻结的本地范围。

### A-10 删除以环境名称代替权限判断的技术路线

当前 `EnvironmentProfile.environment_kind` 被限制为 `test/staging/production`，`FleetOpsPolicy` 又在非 test 环境直接拒绝本地与远程写操作。这与已确认的产品语义冲突：环境用于组织机器和提供上下文，授权应基于 Session 模式、用户、目标范围、具体效果和冻结对象。

Phase 5 应：

- 保留稳定环境/机器组 ID，用于 Inventory、上下文和审计关联；
- 移除 `environment_kind` 对写操作的硬编码总开关；
- 默认模式由计划和精确命令/文件审批决定是否可执行；
- 高度自动化模式由 Session 冻结范围决定是否可执行；
- 如用户未来需要“生产更严格”，通过显式可配置规则表达，而不是从名称或固定枚举自动推断。

### A-11 使 SSH 实现与“密码即信任”产品决策一致

当前 `AsyncSSHRemoteAccess` 要求 `known_hosts_file` 存在，并把 host key 不可验证映射为不可重试失败；对应单元测试也固定了该行为。这与第 2.7 节已经确认的产品选择相反，不能继续让旧安全路线在实现中暗中阻断用户。

Phase 5 需要显式调整 SSH 连接合同：

- 连接仍严格绑定 Session 选择的机器 ID、地址、端口、用户名和凭据引用；
- SSH 密码只在 Adapter 边界解析，不进入模型或持久化输出；
- 不用 known_hosts/host key 结果阻断首次连接或后续变化；
- UI、文档、Audit schema 和测试统一标明服务器身份未验证，删除“可防中间人攻击”的承诺；
- 连接、认证和远程执行失败仍保留确定的错误分类，不因关闭 host key 验证而吞掉其他错误。

这是一项明确的产品风险接受，不是 OpenCode 可提供的参考能力。OpenCode 的本地 Shell 架构不解决 SSH 对端身份问题，FleetOps 必须独立、诚实地维护这条边界。

### A-12 增加结构化 SFTP 传输，不用 Shell 拼远程文件协议

混合本地/远程任务需要最小 `upload/download` 能力。SFTP Tool 必须复用 Session 机器范围、凭据引用、源/目标路径规范化、内容 hash、覆盖冲突、ToolCall 状态、计划审批、Audit 和脱敏；下载先写临时文件并在校验后原子落位，上传必须报告远端实际结果或 unknown。

OpenCode 的结构化文件 Tool 只覆盖本地项目。FleetOps 若没有独立传输能力，Agent 会退化为 base64、heredoc、scp 命令或临时 HTTP 服务，这些方式难以稳定表达内容差异、覆盖对象和传输终态。

### A-13 增加只读结构化 WebFetch

`web_fetch` 负责 URL 校验、重定向链、超时、内容类型、响应大小、字符编码、有界投影和完整 Artifact 引用。网页内容始终是不可信数据，不能通过正文改变权限或 Session 模式。Phase 5 不同时建设浏览器自动化和搜索服务。

OpenCode 将 `webfetch`、`websearch` 与 Shell 分为独立 Tool，价值在于把网络输入的大小、来源和投影治理从任意命令输出中分离；FleetOps 当前只允许 Shell 访问网络，缺少这一稳定读取合同。

### A-14 将 SessionRepository 的持久合同变成真实实现

当前 `SessionMetadata.persistence` 固定为 `in_memory`，`recoverable_after_restart` 固定为 `False`。Phase 5 首个持久 Schema 同时建立 Session、Run、Message 和 ToolCall，以稳定外键和原子事务替换内存恢复事实；计划、授权引用、模式/范围 revision 和其他资源状态在有直接消费者的后续批次加入。

恢复不能把程序崩溃时的 running 动作直接重放：本地可证明未 dispatch 的调用转 interrupted；已 dispatch 的远程写或外部效果转 unknown，先调查再决定。OpenCode 的持久 Session/Message/Part 是结构参考，FleetOps 额外保存审批与远程效果语义。

### A-15 增加 Session 级结构化复用授权

复用授权是 Permission Service 的一种 Session 状态，不是 Shell 自行维护的字符串白名单。规则使用结构化、版本化 Schema，至少保存 Tool、命令族或文件范围、工作区、机器集合、身份、effect class、创建来源、配置 revision 和审计关联；每次命中仍经过输入校验、范围校验和 Policy 重检。

规则不改变 ActionPlan 审批对象，不允许把计划外材料变化包装成“已 always”。撤销、Session 关闭、工作区/机器/身份 revision 改变时确定性失效；恢复持久 Session 时只恢复仍满足原 revision 的规则。OpenCode `permission/index.ts` 的 pending/deferred 生命周期可复用，但不采用其裸 wildcard approved array。

## 7. 候选删除、合并与延期清单

### 7.1 迁移验证后应删除或合并

- `agent_runtime` 对具体 `ToolRuntime` 的直接依赖；
- Tool 状态在 RuntimeEvent、attempt、Audit 和局部执行器中的重复推断；
- 两套上下文选择/截断生产路径；
- 完成迁移后只为旧结构服务的兼容分支；
- 能被真实 import contract 替代的架构字符串扫描；
- 仓库中的完整运行产物和可由脚本重新生成的大型证据副本；
- 产品文档中的“所有请求都围绕服务器运维”和“短任务优先”假设；
- 为本地与远程分别维护的重复状态或执行分支；
- 只能通过 Shell 完成 Coding 的单一能力面；
- `test/staging/production` 标签直接决定能否写入的硬编码分支。

以上是删除候选，不是立即删除授权。每项删除必须先证明新路径覆盖原行为、测试通过且没有生产消费者。

### 7.2 当前保留但不扩建

- 普通 Shell 命令学习 OpenCode：进程归当前 Tool Call 所有，前台等待退出，支持流式输出、可配置超时和用户取消；超时或取消通过同一 handle 终止。
- FleetOps 的显式 `start/observe/kill` 继续承载确需跨 turn 观察的进程。Phase 5 暂时保留每 Session 一个持久后台进程；它足以覆盖当前 UDP/开发服务器类验收，但不是长期领域不变量。
- 当前显式 builtin allowlist：Phase 5 不建设插件市场，出现第二个真实扩展提供者后再设计扩展合同。
- 当前内存 Session：在 A-14 持久化迁移完成前只承诺进程内行为，不伪装为可跨重启恢复；它是迁移基线，不是目标状态。

### 7.3 明确延期

- 分布式任务队列；
- 多 Agent；
- Session fork/revert；
- 第三方插件沙箱与热加载；
- RAG、长期事件记忆、浏览器自动化和 GUI；
- 同一 Session 多个持久后台进程和任务级资源面板；
- 没有真实验收场景的新协议 Tool。

OpenCode 固定提交 `bc2d3df...` 没有维护多个 Session 后台进程的资源注册表，因此本项不能以“照搬 OpenCode”为理由提前实现。出现必须同时保留两个持久进程的真实验收任务时，再引入多资源注册表和独立 process identity。

## 8. 建议实施顺序

产品决策门和工程设计门均已关闭。精确批次以[《Phase 5 逐文件实施与迁移计划》第 7 章](Phase%205%20逐文件实施与迁移计划.md#7-分批逐文件实施计划)为唯一依据，本文不复制第二套文件清单。

高层顺序固定为：Batch 0 用严格 xfail 冻结尚未实现的合同；Batch 1 只解耦通用 Runtime；Batch 2 一次建立 Session/Run/Message/ToolCall 持久事实主干；Batch 3 加入 TaskPlan 与三类授权；随后依次交付本地 Coding、SSH/SFTP、WebFetch、服务与投影收敛，最后完成通用产品验收并删除旧路径。

任何批次都必须保持默认测试门禁为绿色。Batch 0 的未实现项只能使用 `pytest.mark.xfail(strict=True)`，并标注解除批次；`pytest --runxfail` 必须能证明目标行为当时确实尚未实现。该门禁防止用 `skip`、宽松 xfail 或空断言伪造开工合同。

## 9. Phase 5 完成定义

必须同时满足：

1. 第 3 章产品决策门已关闭，顶层产品纲领已完成一致性更新，并存在可执行的逐文件实施计划。
2. 产品能够在同一 Session 中自然对话、直接回答，并接受后续任务或追问。
3. 本地脚本/Coding 任务通过结构化文件 Tool 修改文件，具备内容版本冲突、编码/换行保留、分页和媒体只读边界，并通过 Session Change Ledger 展示真实 diff、执行适当验证；Shell 不承担全部文件编辑职责。
4. 混合本地/远程任务能够通过结构化 SFTP 和 SSH 在同一计划与状态中完成，例如本地 UDP 发包、远端 SSH 接收并以真实输出验收。
5. 默认模式允许计划前无副作用调查，并展示“批准执行、继续讨论修改、拒绝”三个结果；拒绝整份计划会结束 Session，拒绝单条高风险/未知命令会返回讨论，计划外新增命令会返回计划页补充批准。
6. 高度自动化 Session 在可见的冻结范围内无条件执行，范围外先请求扩权；模式升级/降级按第 2.3 节只影响尚未开始的调用，新 Session 恢复默认审批。产品明确说明这是应用层授权而非 OS sandbox，外部网络访问有记录但不做绝对禁止。
7. 机器密码、Session 和运行产物位于项目外应用数据目录，秘密不进入模型或普通记录，并具备按 Session 占用查看、导出和关联清理；SSH 按“密码即信任”运行，不因 host key 首次出现或变化阻断，并明确展示服务器身份未验证。
8. Coding 修改保护用户已有未提交内容；材料性偏离会重新规划，Git reset/clean/commit/branch 等动作不会被隐式执行。
9. 通用 `agent_runtime` 不再直接依赖 FleetOps 具体 ToolRuntime 或具体 Tool 名称。
10. 每个 Tool Call 只有一份可追踪的生命周期事实，pending/running/终态完整；Schema、Provider tool-call 和 Handler 错误形成可安全投影的终态，模型、用户记录、Audit 和 Transcript 对同一调用的终态与 correlation 一致。
11. Run A 提案、Run B 批准执行能够区分 source identity 与 operation identity。
12. 上下文和 Tool 大输出只有一条生产治理路径；统一 Artifact 保存完整事实，模型摘要或截断不覆盖原文，审批对象、最新失败、当前计划和 Evidence 引用属于压缩保护集。
13. 环境 ID 只用于机器组织、上下文和审计，不再由 `test/staging/production` 标签硬编码决定写权限。
14. 现有 ActionPlan hash、CAS、默认模式的一次性精确授权、Session 级结构化 always、高度自动化模式的 Session 范围授权、Policy、canary、Evidence、Audit 和资源清理在新产品语义下行为一致。
15. 程序重启后可恢复 Session、消息、Tool Part、计划和审批引用；崩溃时 running 的外部效果被准确收口为 interrupted 或 unknown，且不会自动重放。
16. 一个 Session 绑定一个主本地工作区和冻结的机器配置 revision；配置变化不会在审批后静默改变执行目标。
17. Provider 合同保持中立但只验收一个真实 Provider 加 Fake；模型单 Run 冻结、下一 Run 可切换；每 Run 的 token、延迟、Tool 时间和可选成本可查询；只读 `web_fetch` 具备来源、大小、超时和不可信内容治理。
18. Phase 5 使用 CLI 文本菜单表达批准、讨论、拒绝和停止，并从唯一 ActionPlan/ToolCall 事实派生任务进度；命令执行保持非交互，不以 PTY、LSP、浏览器或 GUI 作为完成条件。
19. 用户停止或正常退出后，Session-owned 本地进程按合同终止；已完成改动保留，远程持续效果、部分结果和 unknown 被准确报告，不执行隐式回滚。
20. 项目文件、网页和远程输出不能改变 Agent 权限、Session 模式、审批状态或机器范围。
21. 全局用户指令、工作区及局部 `AGENTS.md` 按明确优先级、来源和大小限制进入上下文，不重复加载，也不能授予执行权限。
22. CLI 只通过稳定应用命令、查询和 ProductEvent 获取状态，不读取内部对象或解析异常字符串；当前不要求 HTTP daemon。
23. 非集成测试、Import Linter、类型/编译检查和适用的真实集成测试全部通过；基线与例外被准确记录。
24. 没有为仍被延期或没有验收场景的插件市场、多 Agent、GUI 等能力建立空框架；经确认纳入 Phase 5 的能力必须以可运行行为交付，而不是只留接口。

## 10. OpenCode 参考边界

Phase 5 主要学习 OpenCode 的成熟职责划分：

- Tool definition 与 registry 分离；
- 调用上下文携带稳定 session/message/call identity；
- Tool 状态由 Session processor 统一推进；
- permission 与具体调用绑定；
- cleanup 为所有未完成调用生成确定终态；
- 完整事实与模型消息投影分离。

对固定提交 [`tool/shell.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/shell.ts) 的源码核对还确认：

- Shell 默认作为前台 Tool Call 运行，默认超时约 2 分钟，也允许调用方提供更长超时；
- Tool Call 等待进程退出并持续收集输出；
- abort 或 timeout 会通过同一个 process handle 终止进程；
- POSIX `detached` 用于进程组和清理，不是 Session 后台任务注册表；
- 该版本没有“同一 Session 管理多个持久后台进程”的产品模型。

本项目不会把 OpenCode 视为无需判断的逐行模板。产品类别已经扩大为通用任务 Agent，但 FleetOps 还包含远程主机、精确 ActionPlan、canary、恢复验证和更强的审计能力。因此：

- 学习其单一生命周期和清晰边界；
- 保留 FleetOps 已验证的运维治理；
- 默认模式不直接照搬 OpenCode 的裸 wildcard `always`；如第 3 章定案采用，只实现绑定 FleetOps Session/范围/身份/effect 的收窄版本；
- 不把 shell permission 误称为系统级隔离；
- 每个重构建议都必须同时给出本项目问题证据、OpenCode 参考证据和迁移后的验收标准。

## 11. OpenCode 新增能力缺口与学习优先级

本节记录第二轮源码复查后已经确认的学习路线。Phase 5 必须项、边界预留和明确延期按各小节执行；不以“OpenCode 有”自动推导为“FleetOps 现在必须做”。

### 11.1 Phase 5 应加入：项目级指令发现

OpenCode 的 [`session/instruction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/instruction.ts#L60-L214) 会发现全局和项目级 `AGENTS.md`/`CLAUDE.md`，只采用首个项目祖先匹配，并在读取子目录文件时按路径补充附近指令；配置还可以引用额外文件或 URL。

FleetOps 当前有 `ContextKind.INSTRUCTION`，但没有成熟的项目指令发现和去重生命周期。Phase 5 增加最小版本：全局用户指令 + 工作区根 `AGENTS.md` + 当前文件祖先路径上的局部 `AGENTS.md`，按明确优先级、来源标签、大小限制和每消息去重进入模型。第一版不加载远程 URL 指令。

融入收益：用户可以一次写明构建命令、代码风格、目录约束和验收方式，不必每轮重复；不同项目保持各自规则。安全边界是这些指令只能影响任务方法，不能授予权限、开启全自动、注入秘密或扩大机器范围。

### 11.2 Phase 5 应收敛：Tool 错误成为可自纠正事实

OpenCode 把非法参数包装为带路径和修正提示的 typed Tool error；Provider 在 execute 前拒绝的调用也规范化成 Tool result，随后由模型修正。参考 [`tool/tool.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/tool.ts#L18-L64)、[`session/llm.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/llm.ts#L296-L311) 和 [`session/message-v2.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/message-v2.ts#L290-L347)。

FleetOps 已有 `ToolValidationIssue`、validation projector、protocol sanitizer 和重复失败 fingerprint，这不是从零新增。Phase 5 应把它们收敛进 A-02 的单一 ToolCall 事实：Schema 错误、Provider tool-call 错误和 Handler 错误都形成同一种可投影终态；模型可以有界修正，写操作和状态不确定操作不得因“自纠错”自动重放。

融入收益：减少一次参数拼错就终止任务的脆弱性，同时避免把模型纠错、Provider 网络重试和副作用重试混成一条危险循环。

### 11.3 Phase 5 应加入：统一完整输出 Artifact 服务

OpenCode 的 [`tool/truncate.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/tool/truncate.ts#L15-L139) 默认限制 2,000 行/50 KB；超限时模型看到头部或尾部预览及完整文件路径，完整内容另存，并可用 Grep/Read 分段继续调查。

FleetOps 已有 Evidence 和多处截断逻辑，Phase 5 合并为所有 Tool 共用的 Artifact contract：完整内容只保存一次，返回稳定引用、hash、大小、内容类型和脱敏状态；CLI、模型和 Audit 各自使用有界投影。文件读取、Shell、SSH、SFTP 和 WebFetch 不再各写一套截断规则。

融入收益：既不撑爆上下文，也不丢失真实证据；后续调查能够按引用继续，而不是让模型基于被截断文本猜测。

### 11.4 Phase 5 先做摘要，后续做快照回滚

OpenCode 的 [`snapshot/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/snapshot/index.ts#L39-L42) 在应用数据目录维护独立 Git 快照，支持 track/patch/restore/revert；[`session/summary.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/summary.ts#L82-L139) 再计算 Session 文件 diff、增删行和文件数。

FleetOps Phase 5 应先基于结构化文件 Tool 的真实 diff 建立 Session Change Ledger，向用户稳定展示修改文件、增删、验证和未提交原始状态。隐藏快照、Session fork 和一键 revert 按已确认决策延期，等持久 Session 与文件冲突语义稳定后再加入。

融入收益：近期先获得可信“改了什么”，不额外维护一套影子 Git；未来引入快照时可实现精确回退 Agent 自己的修改，而不是粗暴 reset 用户工作区。

### 11.5 Phase 5 预留事件，后续加入 LSP 诊断

OpenCode 将 LSP 作为独立服务，编辑后把诊断回传给模型；[`lsp/diagnostic.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/lsp/diagnostic.ts#L3-L27) 每文件只投影有限错误，避免诊断洪泛。

按已确认范围，Phase 5 不建设 LSP。但文件 Tool 应发布稳定的 `files_changed` 事实，并把“验证器/诊断器”保留为外部消费者边界；Phase 5 仍使用项目真实测试、编译器和 lint 命令验收。出现第二种语言和明确的实时诊断需求后，再接 LSP。

融入收益：现在不承担语言服务器生命周期和兼容矩阵，未来也不需要为了接诊断而改写文件 Tool。

### 11.6 学习进度体验，不复制第二份计划事实

OpenCode 的 [`session/todo.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/todo.ts#L29-L63) 持久保存带状态、优先级和位置的 Todo，适合长任务展示进度。

FleetOps 已经有需要用户批准的 ActionPlan。Phase 5 不应再让模型维护一份可能与批准计划冲突的权威 Todo；CLI 先从 ActionPlan step 和 ToolCall 状态派生“未开始/进行中/完成/失败/未知”进度视图。未来若增加 Todo，只作为可调整的工作备忘，不授予执行权限。

融入收益：用户能看懂复杂任务进行到哪里，同时保持审批对象只有一份，不产生“Todo 说完成、执行事实说失败”的双重真相。

### 11.7 先稳定复用入口，后建设 Skills/Commands

OpenCode 的 [`command/index.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/command/index.ts#L65-L141) 支持带参数、模型和 Agent 选择的命令模板；Skill discovery 则发现和缓存 `SKILL.md`。这些能力适合把代码审查、部署检查等常用流程产品化。

FleetOps Phase 5 先用项目指令和少量内建命令验证复用需求，不建设 Skill 市场、远程下载、插件或子 Agent。出现至少两个真实重复工作流后，再定义“模板只生成目标/计划，不能绕过审批”的 Command/Skill 合同。

融入收益：长期可以减少重复提示并形成团队工作法；延期实现可以避免在权限和主循环尚未稳定时扩大受信代码面。

### 11.8 保留无 UI 的应用边界，GUI 时再进程化

OpenCode 已形成 Server/API、事件订阅和多个客户端之间的边界。FleetOps 当前 CLI 直接调用 `build_fleetops_application()`，但已经有 ProductEvent/RuntimeEvent 雏形。

Phase 5 应稳定应用服务命令、查询和事件 Schema，使 CLI 不读取内部对象或解析异常字符串；不必现在启动 HTTP daemon。GUI 开工时再把同一应用边界暴露为本地 API，并增加认证、版本和连接生命周期。

融入收益：避免未来 GUI 直接复制业务逻辑，也避免今天为了不存在的客户端维护服务器部署面。

### 11.9 补齐使用成本与性能可见性

OpenCode 的 Session 事实包含模型、token、cost 和时间信息。FleetOps 已记录 token 与运行预算，Phase 5 增加每 Run 的 Provider、模型、输入/输出 token、延迟、Tool 时间和可选成本估算，并在 CLI 中按需查看；成本未知时明确显示 unknown，不伪造精确金额。

融入收益：可以解释“为什么任务慢/贵”、比较模型选择，并为后续预算控制提供真实数据，而不是依靠日志猜测。

### 11.10 将长对话压缩变成可恢复派生事实

OpenCode 不直接删除旧 Message：[`session/compaction.ts`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts#L62-L102) 识别已经完成的压缩及回合边界，[`select`](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/compaction.ts#L188-L239) 为最近回合保留独立 token 预算，[`MessageV2` 投影](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/opencode/src/session/message-v2.ts#L532-L598) 再组合摘要与保留尾部。核心版的[摘要模板](https://github.com/anomalyco/opencode/blob/bc2d3df05f882dcc3291208e69881e625fd55c31/packages/core/src/session/compaction.ts#L12-L47)固定保留目标、重要约束、已完成/进行中/阻塞状态、下一步和相关文件。

FleetOps 直接复用这套“结构化摘要 + 最近尾部”的算法和模板骨架，但增加治理保护集：当前 TaskPlan revision、等待决定、未完成/unknown ToolCall、Session mode/scope、机器配置 revision、验证失败和 Artifact 引用必须从数据库确定性注入，不能交给摘要模型自由取舍。压缩结果追加到 Message 历史并保存覆盖边界，不修改或删除原始事实；压缩 LLM 调用计入当前 Run usage，失败时不得伪造成功摘要。

融入收益：长对话跨重启后仍能继续，模型上下文不会无限增长，审批和未知效果也不会因为压缩而被“忘记”。这只完善已经确认的持久 Session，不引入长期记忆、RAG 或新的 Agent。

## 12. 最终实现基线与验证证据

截至 2026-08-08，Batch 0～8 和 C1～C6 已完成。最终实现补齐了最后两项结构收口：

- `capability_analysis.py` 独立拥有协议解析与 effect 分类，`policy_service.py` 独立拥有规则判断；`permission_service.py` 只保留兼容导出，不再承载两类职责。
- `change_ledger.py` 独立从结构化 Tool/Workspace 事实派生 Session 变更账本；Agent State、最终回答、Console、文件 Patch 和 SFTP 结果使用同一投影，不以回答文本作为事实源。
- 上下文压缩采用 LLM 驱动的结构化摘要，不再使用确定性截断冒充 compaction。完整请求按模型上下文上限和 buffer 检测 overflow，`preserve_recent_tokens` 动态分配，并以最近两轮和受保护 Tool 为预算内保留边界；摘要作为带 coverage/tail ID 的 Message 追加到 SQLite，原始消息不修改，计划、审批、unknown、scope 和 Artifact 引用从 Store 确定性注入。

最终自动化门禁为：

- 全量测试：`263 passed, 5 skipped`；
- Import Linter：`2 kept, 0 broken`；
- `git diff --check`：无空白错误（仅工作区行尾提示）。

其中跳过项是需要外部环境的集成场景；真实 Provider、Docker SSH/SFTP 和发行安装仍应在发布前按目标环境执行烟测，它们属于发布验证，不再改变 Phase 5 的架构完成判定。工作区既有 `tmp/` 删除项和未跟踪测试产物不属于本阶段收口，未被清理。

本文件是活文档。产品决策和 Phase 5 实现已经关闭，后续只在正式变更产品合同或架构边界时更新，不继续累积历史问答。

## 13. 阶段完成结论

### 13.1 完成判定

- 第 9 章完成定义已经由 unit、contract、e2e 和 Import Linter 门禁覆盖；
- 通用 Runtime、持久 Session/Run/Message/ToolCall、Plan/Execute 与授权、结构化 Workspace/Artifact、SSH/SFTP/Web、上下文压缩、Change Ledger 和结果投影均已进入生产路径；
- 顶层产品纲领、工程设计、README、Console 文档和配置样例已与实现同步；
- 没有以 RAG、LSP、GUI、MCP、Skills、流式输出或 snapshot/revert 反向扩大 Phase 5 完成条件。

因此 **Phase 5 标记为已完成**。后续工作应作为个人产品可用性与平台增强的新阶段管理，不再回填为 Phase 5 遗漏。

### 13.2 持续 No-Go

双权威事实、写操作自动重放、秘密进入普通记录、范围外执行以及把应用层 Policy 描述成 OS 强隔离，仍是后续阶段必须立即阻断的回归。
