# FleetOps Agent 产品与开发纲领

> 文档状态：项目启动基线  
> 产品阶段：面向秋招作品的两个月 MVP  
> 当前里程碑：Phase 0——薄 Agent Runtime 与最小可运行垂直切片  
> 文档作用：统一产品定位、架构边界、开发优先级和验收标准。后续实现如与本文冲突，应先更新本文并说明原因，而不是在代码中悄悄改变方向。

Agent Runtime 的详细分层、接口和分阶段实现边界见 [AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md)。该文档是当前讨论基线，未确认的实现细节不高于本纲领中的产品和安全约束。

HelloAgents 参考实现的逐项借鉴、改造、拒绝和延后决策见 [HELLOAGENTS_REFERENCE_GUIDE.md](../HELLOAGENTS_REFERENCE_GUIDE.md)。参考代码是项目组自有产物，可以自由复制、拆分、修改和复用；是否采用只根据技术适配成本、质量和安全边界判断。

跨模块、跨阶段长期适用的短小设计哲学见 [DESIGN.md](DESIGN.md)。新增代码应先满足其中的分层、职责、类型边界、显式装配和渐进实现原则。

正式开工前的范围审阅、分级问题和待确认选择见 [ARCHITECTURE_REVIEW.md](ARCHITECTURE_REVIEW.md)。该文档记录本次评审结论，不替代本文的长期产品基线。

---

## 1. 产品名称

**FleetOps Agent**

中文定位：**本地集中式、Agentless、多服务器集群智能运维与协同调度助手**。

“Fleet”强调管理的是一组存在服务依赖关系的服务器，而非单台机器；这里的“集群”泛指由多台服务器、服务和依赖关系组成的受管环境，Kubernetes 集群只是其中一种特例。“Agentless”表示远程服务器无需分别部署大模型 Agent，AI、知识、策略与审计能力集中运行在运维人员本机或堡垒机。

## 2. 一段话介绍

FleetOps Agent 是一个运行在本地控制端的通用多服务器集群运维与协同调度智能体。它以 SSH 和结构化 Inventory 为基础，按需采集多台服务器的实时状态，结合服务拓扑、运维 Runbook、领域文档以及经过验证的历史故障案例，完成证据驱动的故障诊断，并在权限校验和人工审批后协调多节点执行受控操作、验证结果、沉淀事故记忆。核心系统不绑定 Kubernetes 或特定中间件；特定环境的操作规范、工具、知识和策略通过可插拔能力包接入。它不替代 SSH、Ansible、监控系统或集群编排器，而是在这些确定性工具之上增加跨主机理解、诊断规划、安全决策和知识复用能力。

## 3. 目标用户与核心场景

### 3.1 目标用户

- 管理数台至数十台 Linux 服务器的小型研发或运维团队。
- 需要跨机器排查服务链路，但尚未建设完整 AIOps 平台的团队。
- 希望 AI 集中运行，不愿在每台服务器安装通用编码 Agent 的个人或组织。
- 需要统一保存系统背景、Runbook 和历史事故经验的运维人员。

### 3.2 MVP 核心场景

MVP 围绕一个可复现的四节点服务拓扑展开：

```text
gateway-01：Nginx 网关
       ↓
app-01 / app-02：两个应用实例
       ↓
data-01：Redis 或 PostgreSQL
```

重点支持以下任务：

1. 用户描述故障后，Agent 自动确定相关服务和主机范围。
2. 并行查询进程、端口、日志、资源、网络连通性和最近变更。
3. 对比健康节点与异常节点，发现配置漂移或运行状态差异。
4. 可选增强：检索相关 Runbook、领域文档和历史故障案例。
5. 输出根因假设、关键证据、置信度和修复建议。
6. 经人工批准后执行一个受控操作，并验证服务是否恢复。
7. 可选增强：将验证完成的事故整理为结构化事件记忆。

其中 4、7 用于说明完整产品方向，不是招聘版 MVP 完成条件；MVP 必须完成的是实时证据诊断和一个审批执行验证闭环。

### 3.3 典型故障

- 应用进程停止或反复重启。
- 磁盘空间耗尽。
- 端口配置错误或端口被占用。
- 网关 upstream 配置错误。
- 应用节点版本或配置不一致。
- 数据库、缓存或下游服务不可达。
- 证书即将过期或已经过期。
- systemd 服务启动失败。
- 多节点发布不一致或批量操作部分失败。

## 4. 产品定位与非目标

### 4.1 产品定位

FleetOps Agent 首先是一个 **运维 Copilot**，目标是达到：

- **L1：自动诊断。** 自动收集证据并生成可解释结论。
- **L2：审批后执行。** 生成修复计划，经用户确认后执行和验证。
- **有限 L3：受控闭环。** 仅在沙箱或明确白名单场景中自动执行低风险 Runbook。

本文中的“调度”指将一次运维任务按目标选择、并发限制、canary、批次、依赖顺序和失败停止策略协调到多台服务器执行；它不是替代 Kubernetes Scheduler 的工作负载资源放置，也不是论文意义上的通用组合优化调度。

### 4.2 当前明确不做

- 不承诺全面替代运维人员。
- 不重新实现 SSH、Ansible、Prometheus、Kubernetes 或日志平台。
- 不做跨集群资源调度、GPU 调度或 DAG 工作流调度。
- 不做多个 Agent 角色互相对话；MVP 的产品请求由一个显式状态机 FleetOpsAgent 负责。单次模型调用只用测试脚本验证 Adapter，不建设 ChatAgent 产品能力。
- 不让大模型直接获得无限制 Shell。
- 不使用 LLM 高频轮询所有服务器；健康检查由确定性程序完成，异常时才触发 Agent。
- 不在核心层硬编码 Kubernetes、中间件或云厂商概念。
- MVP 不实现 Kubernetes 运维能力，也不提前建立可加载插件合同；只保留“第二个真实能力出现后再提取 CapabilityPlugin”的架构边界。
- 不为尚未出现的需求提前构建插件市场、微服务集群或复杂租户系统。

## 5. 核心卖点

### 5.1 本地集中运行、远端 Agentless

模型连接、服务拓扑、知识库、凭据引用、审批策略和审计记录集中在控制端。远程服务器只需提供标准 SSH 或既有管理接口，无需分别部署 Codex、Claude Code 或其他大模型 Agent。

需要准确表述数据边界：SSH 凭据可不离开本地；若使用云端模型 API，发送给模型的内容仍可能离开本地。系统必须支持脱敏和最小上下文发送，并为后续本地模型保留标准模型适配接口。

### 5.2 拓扑感知的跨主机诊断

Agent 不孤立分析一份日志，而是理解“网关—应用—缓存—数据库”的依赖关系，能够按故障传播路径并行采集多节点证据，定位跨服务问题。

### 5.3 实时事实、结构化背景和非结构化知识分层

- 当前 CPU、日志、进程和端口来自实时工具。
- 主机、服务、端口和依赖来自结构化 Inventory。
- Runbook、说明文档和规范通过 RAG 获取。
- 已验证历史事故通过事件记忆获取。

不让 RAG 承担实时监控或配置数据库的职责。

### 5.4 健康节点对照诊断

自动比较同一服务的健康节点和异常节点，识别版本、配置、端口、进程、环境变量和资源状态差异。该能力特别适合发现配置漂移和不完整发布。

### 5.5 证据驱动而非猜测驱动

每个诊断结论必须关联实际工具输出或可信文档引用。证据不足时，Agent 应继续调查或明确表示无法确定，不能为了结束对话而编造根因。

### 5.6 受控变更与恢复验证

默认只读。写操作经过目标范围检查、风险分级、人工审批和审计；批量操作先 canary、后分批；执行后必须验证健康接口、端口、进程和关键指标，而不是以“命令退出码为 0”作为恢复完成。

### 5.7 可治理的历史事故记忆

只将经过结果验证的事故写入长期记忆，并记录服务、环境、版本、证据、根因、动作和结果。避免将原始日志或未经证实的模型判断直接写入向量库，造成长期污染。

### 5.8 可复现、可评测

通过可注入的多主机故障环境，对比“普通 AI 对话 + 人工复制命令”“通用 Agent + Shell”“FleetOps 完整流程”，用准确率、诊断时间、工具调用次数、危险操作率和修复成功率证明价值。

### 5.9 能力可插拔而核心保持稳定

核心 Agent 只负责范围确定、计划、证据管理、审批、执行协调、验证和审计。MVP 的 Linux 基础管理以静态内置 Capability 贡献类型化工具和风险约束；出现第二个真实能力后，再把共同边界提取为 Capability Plugin。新增能力不应修改核心诊断工作流，也不应把领域 SDK 引入核心层。

## 6. 不可违背的设计原则

本节定义产品与安全底线；日常编码时使用 [DESIGN.md](DESIGN.md) 中的精简自检清单。二者冲突时，以本纲领的产品和安全约束为准。

以下规则是产品与安全护栏；类型、配置和代码组织等工程规则不在此重复，统一见 [DESIGN.md](DESIGN.md)：

1. **默认只读，禁止任意 Shell。** 模型只能提出具有严格参数、目标范围和风险声明的类型化工具调用。
2. **实时事实、Inventory、RAG 和历史事故分层。** 实时状态通过工具获取，资产拓扑结构化保存，文档和历史只能作为带来源的辅助信息。
3. **诊断必须附带证据。** 证据不足时继续有限调查或明确未知，不能编造根因。
4. **确定性代码拥有安全决策。** 范围校验、权限、审批、批量执行、超时、重试和验证不交给 LLM 自由决定。
5. **写操作必须绑定具体计划。** 审批绑定环境、目标、规范化参数、工具版本、验证方法、计划哈希和有效期；执行前重新校验。
6. **写操作必须可追溯。** 执行前持久化授权和开始记录，执行后追加结果；状态未知的写操作不得自动重放。
7. **远端输出是不可信数据。** 日志、网页和配置不能修改系统规则、权限或审批状态；进入 Evidence 和模型前先做敏感过滤。
8. **SSH 必须验证主机身份。** 默认校验 host key，不允许把自动接受未知指纹作为默认配置。
9. **MVP 使用模块化单体和单工作流。** 不用微服务、多 Agent 或多套同步/异步/流式循环制造复杂度。
10. **Capability 在 MVP 中是受信代码。** Tool Gateway 防止模型和正常产品路径旁路，不宣称隔离恶意同进程插件。
11. **运行状态按请求隔离。** 模型、工具和策略在准入后对本次运行保持稳定，请求级状态不进入共享实例或全局 Registry。
12. **每项能力必须有可验证目标。** 没有当前场景、验收标准或真实触发条件的高级功能不进入 MVP。

## 7. 整体架构

```mermaid
flowchart TB
    User["运维人员 / 告警入口"] --> Entry["CLI（MVP）/ Web API（增强）"]
    Entry --> FleetAgent["FleetOpsAgent 门面"]
    FleetAgent --> Runtime["Agent Runtime"]
    FleetAgent --> App["应用服务层"]
    AdapterSmoke["LLM Adapter 冒烟测试"] -.-> LLM

    Runtime --> LLM["独立 LLM 子系统"]
    Runtime --> App

    LLM --> LLMAdapter["DeepSeek Chat Completions Adapter（MVP 一个）"]
    LLMAdapter --> Provider["配置选择的模型服务"]

    App --> Inventory["集群资产与服务拓扑"]
    App --> Policy["权限、审批与风险策略"]
    App --> Ports["基础设施接口 Ports"]
    App -.增强.-> Knowledge["RAG 知识服务"]
    App -.增强.-> Memory["会话与事故记忆"]
    App --> Capabilities["受信 Capability 显式装配"]
    App --> Audit["强制 AuditPort"]

    Capabilities --> Linux["内置 Linux 基础能力"]
    Capabilities -.MVP 后.-> K8sPlugin["Kubernetes 能力插件"]
    Capabilities -.MVP 后.-> OtherPlugin["数据库 / 云平台能力插件"]

    Linux --> Ports
    K8sPlugin --> Ports
    OtherPlugin --> Ports

    Ports --> SSH["SSH 传输适配器"]
    Ports --> Monitor["监控 / 日志适配器"]
    Ports --> Executor["Ansible / 受控执行适配器"]
    K8sPlugin -.插件自有适配器.-> K8sAPI["Kubernetes API"]

    Knowledge --> VectorDB["向量索引"]
    Memory --> SQL["结构化数据库"]
    Inventory --> SQL

    SSH --> Hosts["通用服务器集群"]
    Monitor --> Hosts
    Executor --> Hosts
    K8sAPI --> K8sCluster["Kubernetes 集群"]

    Policy --> Approval["人工审批"]
    Approval --> Executor
    Executor --> Audit
    Executor --> Verify["执行后验证"]
    Verify --> Memory
```

### 7.1 依赖方向

代码依赖必须保持单向：

```text
入口层 → 具体 Agent → Agent Runtime / 应用层 → 领域模型与接口
LLM 适配器、基础设施适配器 ──────────────────→ 它们各自实现的抽象接口
```

- `domain` 不依赖 FastAPI、Agent Runtime、SSH、数据库或模型 SDK。
- `application` 依赖领域对象、Application Ports 和 `agent_runtime` 的公开 Tool/RunContext 合同，以实现 ToolInvoker；不依赖具体 Runner，也不直接创建 SSH 客户端。`agent_runtime` 不得反向导入 application。
- `llm` 独立封装内部消息协议、模型能力与厂商适配；Agent 不得依赖 OpenAI 或 DeepSeek SDK 类型。
- `agent_runtime` 只负责工作流、工具、预算和运行生命周期，通过 `LLMClient` 使用模型。
- `agents` 中的具体 Agent 负责各自状态、工作流、上下文和门面，不直接保存数据库或拼接远程命令。
- `capabilities` 通过稳定契约向 Agent 注册工具、知识和策略，不得绕过应用服务直接执行高风险动作。
- `infrastructure` 实现 SSH、数据库、向量库和监控等非 LLM 基础设施适配器。
- `interfaces` 只负责协议转换、认证和输入输出，不承载诊断规则。
- 外部插件依赖核心公开契约；核心代码不得反向导入某个具体插件。

## 8. 建议目录结构

新产品代码使用独立的 `fleetops` 包，避免将领域逻辑散落到现有通用 Agent 框架中。

```text
FleetOps_Agent/
├── pyproject.toml                      # Python 3.13.5、依赖与 pytest 配置
├── .gitignore                          # 凭据、缓存和本地运行产物
├── .env.example                        # 无真实凭据的配置示例
├── design_guidelines/
│   ├── 顶层设计/
│   │   ├── FLEETOPS_PRODUCT_BLUEPRINT.md
│   │   ├── DESIGN.md
│   │   └── ARCHITECTURE_REVIEW.md
│   ├── AGENT_RUNTIME_ARCHITECTURE.md
│   └── HELLOAGENTS_REFERENCE_GUIDE.md
├── fleetops/                           # FleetOps 主应用包
│   ├── llm/                            # 独立的大模型交互子系统
│   │   ├── types.py                    # 消息、响应与最小 ModelCapabilities
│   │   ├── client.py                   # LLMClient Protocol
│   │   ├── errors.py                   # Provider 中立错误分类
│   │   └── adapters/                   # MVP 只有 DeepSeek Chat Completions 兼容适配
│   │
│   ├── agent_runtime/                  # 通用薄运行时；不理解 SSH、事故或 K8s
│   │   ├── agent.py                    # 最小 Agent Protocol 与 AgentDescriptor，无功能型基类
│   │   ├── run_context.py              # 不可变 RunSpec 与每次请求独立的 RunContext
│   │   ├── tools/                      # Definition、Snapshot、Catalog、CallIntent、Result、Invoker
│   │   ├── workflow/                   # Node、WorkflowDefinition、Runner 与 checkpoint 协议
│   │   ├── budgets.py                 # 轮次、工具调用与成本预算
│   │   └── events.py                  # 唯一 RuntimeEvent 与 EventSink 协议
│   │
│   ├── context/                        # 领域中立的 Gather/Select/Structure/Compress 机制
│   │   ├── types.py                    # ContextPacket：来源、信任、敏感级别与引用
│   │   ├── token_counter.py            # 可替换 TokenEstimator
│   │   ├── selector.py                 # 预算与选择机制
│   │   ├── truncator.py                # 长输出投影与 EvidenceStore 引用
│   │   └── projection.py               # 生成模型副本，不修改 Canonical State/Evidence
│   │
│   ├── domain/                         # 纯领域模型，不依赖外部框架
│   │   ├── models/
│   │   │   ├── cluster.py              # 通用集群、节点和能力标识
│   │   │   ├── host.py                 # 主机、主机组、环境
│   │   │   ├── service.py              # 服务、实例、端口、依赖关系
│   │   │   ├── observation.py          # 实时观察与证据
│   │   │   ├── incident.py             # 故障、假设、根因、处置结果
│   │   │   ├── action.py               # 受控动作、风险、审批状态
│   │   │   └── diagnosis.py            # 诊断计划与诊断报告
│   │   ├── policies/
│   │   │   ├── risk.py                 # 风险分级规则
│   │   │   └── evidence.py             # 证据充分性规则
│   │   └── errors.py                    # 领域错误
│   │
│   ├── application/                    # 用例编排；不接触具体 SDK
│   │   ├── ports/                       # 依赖倒置所需的抽象接口
│   │   │   ├── remote_access.py        # 远程查询与受控执行接口
│   │   │   ├── inventory_repository.py # 资产与拓扑仓储接口
│   │   │   ├── knowledge_retriever.py  # RAG 检索接口
│   │   │   ├── incident_repository.py  # 历史事故仓储接口
│   │   │   ├── metrics_provider.py     # 指标和告警接口
│   │   │   ├── approval_gateway.py     # Phase 2 人工审批接口
│   │   │   ├── audit.py                # 强制追加式审计 Port
│   │   │   ├── evidence.py             # Canonical Evidence Port
│   │   │   ├── policy.py               # 动态策略决策 Port
│   │   │   ├── redaction.py            # 文本脱敏 Port
│   │   │   └── target_resolver.py      # Inventory 稳定目标解析 Port
│   │   ├── services/
│   │   │   ├── tool_gateway.py        # 参数、范围、风险、审批和审计强制入口
│   │   │   ├── tool_executor.py       # 超时、取消、重试、并发和部分失败
│   │   │   ├── inventory_service.py    # 主机选择、服务拓扑查询
│   │   │   ├── evidence_service.py     # 证据归一化、去重和关联
│   │   │   ├── diagnosis_service.py    # 诊断领域用例
│   │   │   ├── remediation_service.py  # 审批、canary、执行和验证
│   │   │   └── incident_service.py     # 事故闭环与记忆写入
│   │   └── dto/                         # 跨层输入输出对象
│   │
│   ├── agents/                         # 产品 Agent；MVP 只有 FleetOpsAgent
│   │   └── fleetops/
│   │       ├── agent.py                # FleetOpsAgent 门面，对外唯一智能体入口
│   │       ├── state.py                # FleetOpsAgentState
│   │       ├── schemas.py              # Phase 0 请求、假设和 DiagnosisReport
│   │       ├── prompts.py              # Phase 0 单文件版本化 Prompt
│   │       ├── workflow.py             # 节点组装、确定性路由和终止条件
│   │       ├── nodes.py                # Phase 0 四节点，复杂后再拆包
│   │       └── context/                # Phase 1 FleetOps 专用信息汇集与报告策略
│   │
│   ├── capabilities/                   # MVP 为受信内置能力；第二个能力后再提取插件机制
│   │   └── builtin/
│   │       └── linux/                    # MVP 唯一内置领域能力
│   │           ├── capability.py         # Linux 能力注册入口
│   │           ├── tools/                # 主机、服务、网络类型化工具
│   │           ├── command_catalog.py    # 受控命令模板
│   │           ├── policies/             # Linux 动作风险策略
│   │           └── knowledge/            # Linux 基础 Runbook 清单
│   │
│   ├── knowledge/                       # RAG 领域实现
│   │   ├── ingestion/
│   │   │   ├── loaders.py               # 文档加载
│   │   │   ├── cleaners.py              # 清洗和敏感信息处理
│   │   │   ├── chunkers.py              # 按文档结构切分
│   │   │   └── indexer.py               # 索引构建
│   │   ├── retrieval/
│   │   │   ├── semantic.py              # 向量检索
│   │   │   ├── keyword.py               # 可选关键词检索
│   │   │   ├── fusion.py                # 可选混合检索
│   │   │   └── citations.py             # 引用与来源追踪
│   │   └── evaluation/                   # Recall@K、MRR 等检索评测
│   │
│   ├── memory/                          # 记忆治理，不与 RAG 混为一谈
│   │   ├── session.py                   # 当前会话状态与摘要
│   │   ├── episodic.py                  # 已验证事故记忆
│   │   ├── validation.py                # 写入前验证与去重
│   │   └── retention.py                 # 版本、有效期和淘汰策略
│   │
│   ├── security/
│   │   └── redaction.py                 # 统一脱敏，不归属某个模型厂商适配器
│   │
│   ├── infrastructure/                  # 外部系统具体实现
│   │   ├── remote/
│   │   │   ├── ssh_client.py            # AsyncSSH 连接、超时、并发限制
│   │   │   ├── ssh_pool.py              # 连接复用与主机隔离
│   │   │   └── ansible_adapter.py       # 后续批量执行适配器
│   │   ├── observability/
│   │   │   ├── prometheus.py            # 指标查询
│   │   │   ├── alertmanager.py          # 告警触发入口
│   │   │   ├── logs.py                  # 日志系统适配器
│   │   │   └── event_sinks.py           # Console/JSONL/Metrics 事件消费器
│   │   ├── persistence/
│   │   │   ├── database.py
│   │   │   ├── checkpoint_store.py       # CheckpointEnvelope 与阶段化 Run Journal
│   │   │   ├── inventory_repository.py
│   │   │   ├── incident_repository.py
│   │   │   └── vector_store.py
│   │   ├── approval/                     # CLI/Web 审批适配器
│   │   └── audit/                        # 追加式审计日志实现
│   │
│   ├── interfaces/                      # 外部入口
│   │   ├── cli.py                        # MVP 的单文件命令行入口，变复杂后再拆包
│   │   ├── api/                          # FastAPI 路由和依赖注入
│   │   ├── web/                          # 后续最小化管理界面
│   │   └── alerts/                       # Alertmanager Webhook 入口
│   │
│   ├── bootstrap/                       # 配置加载、LLM/Agent/Adapter 选择和依赖装配
│   └── config/                          # 按模块隔离的 Pydantic Settings
│       ├── llm.py
│       ├── runtime.py
│       ├── context.py
│       ├── security.py
│       ├── persistence.py
│       └── capabilities.py
│
├── plugins/                             # 可选能力；核心不得反向依赖
│   └── kubernetes/                      # 后续开发，不属于当前 MVP
│       ├── plugin.yaml                  # 插件清单、版本和权限
│       ├── capability.py                # CapabilityPlugin 实现
│       ├── tools/                       # Pod、Event、Deployment 等工具
│       ├── adapters/                    # Kubernetes API 具体适配器
│       ├── knowledge/                   # K8s 文档与 Runbook 来源
│       ├── policies/                    # namespace、写操作等风险策略
│       ├── playbooks/                   # 声明式诊断建议，不改核心状态机
│       └── tests/                       # 插件契约和领域场景测试
│
├── configs/
│   ├── inventory.example.yaml           # 示例主机和拓扑
│   ├── capabilities.example.yaml        # 显式启用的能力插件
│   ├── policies.example.yaml            # 权限与风险策略
│   └── logging.example.yaml
├── knowledge_base/
│   ├── runbooks/                        # 可版本控制的运维手册
│   ├── architecture/                    # 示例系统架构和服务说明
│   └── fixtures/                        # 评测使用的固定文档
├── benchmarks/
│   ├── scenarios/                       # 故障注入定义和标准答案
│   ├── injectors/                       # 可恢复的故障注入脚本
│   ├── baselines/                       # 对话、Shell 等基线
│   └── reports/                         # 评测结果；不手工伪造指标
├── deploy/
│   ├── demo-fleet/                      # 四节点可复现实验环境
│   └── docker-compose.yaml
├── tests/
│   ├── unit/                            # 领域、策略、解析和工具单测
│   ├── integration/                     # SSH、数据库、向量库集成测试
│   ├── contract/                        # Ports、Adapters 与插件契约测试
│   └── e2e/                             # 完整诊断—审批—验证测试
└── docs/
    ├── architecture-decisions/          # ADR：关键架构决策及原因
    ├── threat-model.md                   # 凭据、注入和误操作威胁模型
    └── evaluation.md                     # 数据集、指标和实验方法
```

目录是目标结构而不是第一天必须创建的空壳。只有实现相应能力时才创建目录和文件，避免用大量空模块制造“架构已经完成”的错觉。

Phase 0 以 Runtime 实现指南中的更小文件清单为准：最小 DiagnosisReport 先放在 `agents/fleetops/schemas.py`，只有被第二个用例复用并形成稳定领域语义后才下沉到 `domain/models/diagnosis.py`；Context、插件、API 和持久化目录也按对应阶段创建。

## 9. 可插拔能力设计

### 9.1 为什么以能力插件扩展

多服务器管理的核心流程具有共性：确定范围、获取事实、形成诊断、审批动作、协调执行、验证结果和记录审计。Linux、Kubernetes、MySQL 或某个云平台的差异主要体现在“能观察什么、能执行什么、应遵守什么规范”。因此核心工作流保持稳定，领域差异通过能力插件扩展。

用户口中的 `ToolAgent` 在 MVP 中统一称为受信 **Capability**；出现第二个真实能力并提取加载合同后才称为 Capability Plugin。它不是拥有独立记忆和自由规划能力的子 Agent，避免引入多 Agent 状态同步、权限传递和责任边界问题。

### 9.2 核心层与插件层的职责边界

核心层负责：

- 通用集群、节点、服务、依赖、证据、动作和事故模型。
- Agent 状态机、工具调度和上下文管理。
- Inventory、RAG、记忆、审批、审计和恢复验证。
- 受信 Capability 的显式装配、工具冲突检查和权限合并；完整动态 Loader 属于后续能力。
- SSH 等通用远程传输能力。

能力插件可以贡献：

- 类型化只读或写入工具。
- 工具结果解析器和领域实体解析器。
- 可索引的领域文档、Runbook 和元数据。
- 动作风险等级、权限要求和审批建议。
- 声明式诊断 Playbook 与健康验证方法。

能力插件不得：

- 绕过 Policy Engine、审批、审计或应用服务直接执行高风险动作。
- 读取其他插件的内部状态或依赖其私有实现。
- 修改主 Agent 的核心状态字段和终止规则。
- 将私钥、Token 或完整敏感日志加入 Prompt。
- 注册无参数校验的任意 Shell 工具。

这里的“不得”是项目内受信代码必须遵守的架构合同，不是进程级安全隔离。MVP 只由 bootstrap 静态装配仓库内、经过审阅的 `linux-base`；同进程 Python 代码理论上可以越过 Protocol 直接访问系统资源。若未来允许安装不可信第三方插件，必须改用独立进程、收缩后的 OS 权限和受限 IPC，不能继续沿用当前信任假设。

### 9.3 MVP 静态注册边界与后续插件契约

MVP 只有一个真实能力 `linux-base`，不为了单个实现提前定义 `CapabilityPlugin`、Manifest、Registry 或 Loader。`linux-base` 由 bootstrap 显式导入，并提供一组 `ToolRegistration`；Phase 0 的 Fake 也直接提供 ToolRegistration，用于验证 Catalog/Gateway/Executor 合同，不伪装成第二个插件。

`ToolDefinition` 包含输入输出 Schema、只读属性、并发/独占属性、风险等级、超时和幂等性。审批要求由 Policy 根据主体、环境、目标和规范化参数动态决定；能力代码只能贡献附加限制或审批建议，不能降低核心安全基线。

出现第二个真实能力后，再从两个具体实现中提取最小 `CapabilityPlugin` Protocol，并按真实需要逐步加入 Manifest、KnowledgeSource、PolicyRule 和 DiagnosticPlaybook。届时插件必须由配置显式启用，不进行不受控目录扫描或任意 Python 包自动导入；加载失败、版本不兼容或工具名称冲突时拒绝启用该插件，并保持核心服务可运行。

### 9.4 首个内置能力：Linux Base

为了让框架具有可运行的最小垂直切片，MVP 内置 `linux-base` 能力，提供：

- systemd 服务状态查询。
- 日志尾部读取。
- CPU、内存、磁盘和负载查询。
- 端口检查和网络连通性测试。
- 同类节点配置摘要对比。
- 一个仅限测试环境、需要审批的服务重启动作。

它是未来提取插件合同的第一个具体样本。核心模块中不得出现 systemd、journalctl 等 Linux 领域命令；这些细节属于 `linux-base` 能力。

### 9.5 后续 Kubernetes 能力插件

Kubernetes 被视为一种特殊的多服务器集群管理能力，后续通过 `plugins/kubernetes` 接入，而不是进入核心系统。该插件预计提供：

- **工具：** 查询 Namespace、Node、Pod、Event、Deployment、Service、资源配额和日志；写操作后续再按风险逐项开放。
- **适配器：** 使用 Kubernetes 官方 API，避免依赖任意 `kubectl` 文本拼接。
- **知识：** Kubernetes 官方文档、组织内部部署规范和故障 Runbook。
- **策略：** namespace 白名单、生产环境只读、资源删除禁用、变更审批和回滚约束。
- **Playbook：** Pending、CrashLoopBackOff、ImagePullBackOff、Probe 失败等诊断建议。
- **实体映射：** 将 Node、Workload、Service 等资源映射到核心的集群、节点、服务和依赖模型。

未来 Kubernetes 插件仍然复用核心 Agent、RAG、记忆、审批、审计和验证流程，不单独复制一套 Agent。当前阶段只保留文档中的目录规划和边界说明，不创建插件代码或契约测试样例。

### 9.6 插件扩展验收标准

一个新能力只有满足以下条件才算成功接入：

- 无需修改核心 Agent 状态机即可注册和调用工具。
- 插件关闭后核心和其他插件仍能正常运行。
- 工具经过统一 Policy Engine、审批和审计链路。
- 插件知识能够独立索引、按能力 ID 过滤并显示引用。
- 插件拥有契约测试和至少一个端到端场景。
- 插件不能导入其他插件的私有模块。

## 10. 核心技术栈

### 10.1 MVP 推荐选型

| 领域 | 推荐技术 | 选择原因 |
|---|---|---|
| 开发语言 | Python 3.13.5 | 与当前开发和验证环境一致；Agent、RAG 和运维生态成熟，MVP 使用单一后端语言 |
| 入口 | CLI + Pydantic；FastAPI 为增强项 | 先保证可复现演示，避免界面分散闭环开发时间 |
| Agent 工作流 | 自研最小显式状态机 Runtime | 掌握状态、工具、预算和暂停语义；仅实现 FleetOps 实际需要的子集 |
| LLM 子系统 | 内部统一协议 + DeepSeek Chat Completions Adapter | 首个模型固定为 `deepseek-v4-pro`；隔离 Provider Message、Response、Tool Call 差异 |
| RAG 组件 | 按需使用独立 loader、embedding 和向量库 SDK | 不引入 LangChain 高层 Agent/Chain 抽象，避免业务边界被框架绑定 |
| Embedding/向量检索 | 增强项使用轻量本地向量库 | RAG 不作为招聘版 MVP 的硬依赖 |
| 结构化存储 | SQLite + JSONL/文件证据 | 单机作品足够；出现真实部署需求后再评估 PostgreSQL |
| SSH | AsyncSSH | 原生异步，便于多主机限流并发和连接复用 |
| 能力装配 | MVP 静态 ToolRegistration；第二真实能力后再提取 Protocol/Manifest | 不为单个 `linux-base` 预建插件框架，同时保留清晰扩展触发条件 |
| 批量执行 | MVP 使用受控 SSH；后续接 Ansible Runner | 不重复发明成熟的批量编排能力 |
| 监控 | Prometheus/Alertmanager Adapter | 复用现有监控，不用 LLM 轮询代替监控系统 |
| 数据访问 | MVP 可直接使用 SQLite Repository | Schema 复杂到需要迁移时再引入 SQLAlchemy/Alembic |
| 测试 | pytest + Docker Compose fixture | 支持单元、合同、SSH 集成和端到端测试 |
| 可观测性 | 结构化日志 + 本地 Trace | 记录模型、工具、证据、审批和执行链路 |

### 10.2 选型约束

- Agent Runtime 使用自有领域中立协议，不让领域对象继承 LangGraph、LangChain 或模型供应商私有类型。
- LangGraph 仅保留为未来可选 Runner Adapter；当自研 checkpoint 或暂停恢复显著拖慢主产品时再根据测量结果引入。
- 不使用 LangChain 高层 Agent/Chain 承载检索、记忆、权限或业务规则。
- 不在 MVP 引入 Redis、Kafka、Celery、微服务和服务网格，除非出现经过测量的实际问题。
- SSH 凭据优先使用本机 SSH Agent 或密钥路径引用，不把私钥内容写入数据库、Prompt 或日志。
- 模型供应商必须通过 `LLMClient` 统一接口注入，Agent、Runtime 和领域层不得感知供应商 SDK 类型或私有响应对象。
- MVP 只实现 DeepSeek OpenAI-compatible Chat Completions；Responses API 和其他 Provider 协议不是当前代码路径，也不假设它们功能等价。
- 模型声明 Tool Calling、Provider 原生 structured output、streaming 和上下文长度等最小能力。Phase 0 的诊断输出使用 JSON 文本加 Pydantic 校验，因此 Provider 原生 structured output 不是启动硬要求。
- LLM 内部使用一个 `LLMResponse` 同时表达文本、Tool Call、Usage、FinishReason 和延迟，不为“有/无工具”建立两套并行响应类型。
- Runtime 和真实 Adapter 使用原生异步调用；不通过维护多份同步/异步/流式 Agent 循环实现不同入口。
- Tool 输入输出 Schema 使用 Pydantic 模型，不使用字符串类型和 Agent 内手工参数转换。
- Pydantic 只负责 API、配置、LLM 结构化输出、Tool、Manifest 和持久化信封等数据边界；内部可信状态优先使用 dataclass，业务权限和风险规则不得伪装成字段校验。
- Agent、SSH、RAG、记忆、插件、API 和评测后端统一使用 Python；TypeScript 仅用于后续独立 Web 前端。
- MVP 只静态装配内置 `linux-base`；Phase 0 使用 Fake ToolRegistration 验证合同，不建设测试插件或 Loader。Kubernetes SDK 不进入核心依赖。

### 10.3 已确认的 Agent 基础架构决策

本节只保留产品层结论：FleetOps 使用独立 LLM 子系统、薄 Runtime、一个 `FleetOpsAgent` 产品门面和 Application 强制工具管线；MVP 不建设通用 Agent 框架或多 Agent 产品。RunContext、Tool、Workflow、Context、Event/Audit 和 Checkpoint 的规范统一维护在 [AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md)，不在产品纲领重复定义。

## 11. 产品级 Agent 行为

`FleetOpsAgent` 是 MVP 唯一产品智能体入口。它维护一次诊断的显式状态：用户问题、经 Inventory 校验的目标范围、Evidence 引用、候选根因及支持/反对证据、剩余预算、建议动作和验证结果。聊天历史只是输入材料，不能代替领域状态。

已确认的首个模型是 `deepseek-v4-pro`，调用 DeepSeek 的 OpenAI-compatible Chat Completions 协议。Phase 0/1 的诊断结构化输出要求模型返回 JSON 文本，Agent 层使用 Pydantic 校验；Adapter 不修复非法 JSON，也不把 DeepSeek 专有字段泄漏到上层。

MVP 的诊断控制流保持为四个逻辑阶段：

```mermaid
stateDiagram-v2
    [*] --> Scope
    Scope --> Collect
    Collect --> Diagnose
    Diagnose --> Collect: 证据不足且仍有预算
    Diagnose --> Report: 结论或明确未知
    Report --> Approval: 用户请求执行白名单动作
    Approval --> Report: 拒绝或过期
    Approval --> Execute: 计划哈希校验通过
    Execute --> Validate
    Validate --> Report
    Report --> [*]
```

LLM 可以提取候选实体、提出有限调查建议、生成根因假设和组织报告；Inventory 校验、工具执行、权限、审批、批次、验证和事故写入由确定性程序控制。工作流必须限制总时长、调查轮数、模型/工具调用数、并发主机数和重复调用；连续没有新增证据或低置信度时终止并交给人工。

### 11.1 Phase 1 各阶段的 LLM 与 Tool 参与边界

四个阶段是业务语义边界，不是“每阶段必须调用一次模型”的固定清单。框架允许具体 Node 通过 `NodeContext.call_llm()` 和 `ToolInvoker.invoke()` 使用模型与工具，但是否调用由当前状态、完成条件、预算和节点合同决定。范围无效、能力不足或已经得到充分结论时应走提前终止分支，不得为了让每个阶段都有 AI 而制造无价值调用。

Phase 1 按以下边界增强泛化能力：

| 阶段 | LLM 可负责 | 确定性代码必须负责 | Tool 使用方式 |
|---|---|---|---|
| Scope | 从自然语言提取候选服务、主机、环境、症状和时间范围 | Inventory 存在性、环境、权限和最终 target ID 校验 | 可查询受控 Inventory/拓扑能力；模型临时给出的 IP/URL 不能直接成为目标 |
| Collect | 生成有上限的 `InvestigationPlan`，说明建议工具、参数、理由和预期证据 | 工具可见性、Schema、目标、Policy、预算、去重、并发、执行和 Evidence 保存 | 模型 tool call 先转为未受信 `ToolCallIntent`，全部经过 ToolGateway；确定性 Playbook 也可直接提出 Intent |
| Diagnose | 生成候选根因、支持/反对证据、置信度、未知项和追加调查请求 | 输出 Schema、Evidence 引用真实性、route、终止条件和最大调查轮数 | 需要新证据时返回结构化请求并显式路由到 Collect，不在 Diagnose 内隐藏无限 Tool/LLM 循环 |
| Report | 可选生成面向人的摘要、证据解释和操作提示 | Canonical `DiagnosisReport` 的目标、Evidence、假设、置信度、未知项和建议动作事实 | 默认无需 Tool；可选 LLM 表述不得新增事实、伪造引用或把建议描述为已执行 |

推荐的 Phase 1 控制流是：

```text
Scope --scoped--------------------------> Collect
Collect --collected---------------------> Diagnose
Diagnose --needs_more_evidence----------> Collect
Diagnose --diagnosed/explicit_unknown---> Report
```

`Collect <-> Diagnose` 的每次回环必须由 Workflow route 显式表达，并继续消耗同一 RunContext 的 step、LLM、Tool、token 和 wall-clock 预算。只有仍有预算、计划中存在尚未执行的有效检查且可能产生新 Evidence 时才能回环；连续没有新增 Evidence、重复调用或低置信度无法改善时终止并明确交给人工。

业务调查策略可以使用 LLM 提升泛化性，但以下规则不能交给模型自由决定：合法节点和 route、Tool Schema、Inventory 目标、权限与风险、审批、审计、Evidence 真实性、预算和终止条件。这里的确定性规则是模型活动的安全边界，不是对领域诊断逻辑的硬编码。

Agent Protocol、RunSpec/RunContext、ToolResult、ContextPacket、RuntimeEvent、AuditPort 和 Checkpoint 的唯一技术定义见 [AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md)，本文不再复制接口字段。

## 12. 集群资产清单与服务拓扑

Inventory 是系统事实来源之一，至少描述：

- 集群 ID、名称、环境、节点集合和已启用能力。
- 主机 ID、别名、地址、环境和标签。
- SSH 用户、端口和凭据引用。
- 服务名称、实例、端口和健康检查地址。
- 服务之间的依赖关系。
- 节点角色、负责人和维护窗口。
- 可执行动作范围和风险策略引用。

核心的 `Cluster` 只是节点与服务关系的通用聚合，不包含 Pod、Deployment、Namespace 等 Kubernetes 专有字段。Kubernetes 插件负责把这些领域对象映射到核心抽象。

MVP 可由 YAML 加载，随后持久化为领域对象。Agent 不读取整个 YAML 后自行解释，而是通过 `InventoryService` 查询“某服务有哪些实例”“某节点依赖哪些服务”“当前集群启用了哪些能力”等确定性结果。

Inventory 不能保存明文私钥和密码。运行时配置与用户可检索知识也不得混在同一个文件中。

## 13. SSH 传输与多主机协同调度

### 13.1 连接原则

- 控制端主动连接远程 SSH，远程无需部署大模型进程。
- 默认使用受管理的 `known_hosts` 校验远端 host key；首次录入或指纹变化必须显式确认并记录，禁止默认自动信任未知主机。
- 支持连接超时、命令超时、并发限制和取消。
- 每台主机独立返回结果，部分失败不能掩盖为整体成功。
- 使用稳定主机 ID，不允许模型自由拼接 IP。
- 凭据通过 SSH Agent、密钥路径或外部 Secrets Provider 引用。

### 13.2 命令执行原则

MVP 不提供 `run_any_shell(command)` 给模型。优先实现具有明确语义的工具，例如：

- 查询 systemd 服务状态。
- 获取指定服务的最近日志。
- 查询磁盘、内存和负载。
- 检查指定端口。
- 测试两个已登记服务之间的连通性。
- 读取允许目录中的配置摘要。
- 比较两个同类节点的配置差异。
- 重启白名单中的测试服务。

底层可以使用命令模板，但模板参数必须校验并安全转义。高风险命令、重定向、管道和任意脚本执行不进入第一阶段。

### 13.3 多主机协同调度

- 查询类操作可以限流并发。
- 写操作默认串行或小批次执行。
- 批量变更先选择 canary 节点。
- 每批完成后执行健康验证。
- 一台节点失败时停止后续扩散。
- 报告必须保留逐主机结果，不只输出汇总文本。

协同调度由应用服务执行确定性计划，LLM 只能提出目标、顺序和理由。主机选择、并发上限、批次大小、失败停止和审批要求必须经过 Inventory 与 Policy Engine 校验。

## 14. RAG 知识库

### 14.1 知识来源

- Linux 和通用中间件官方文档的必要子集。
- 项目部署说明和系统架构文档。
- 运维 Runbook 与变更规范。
- 业务错误码和领域术语说明。
- 已完成脱敏的事故复盘材料。

特定能力插件可以声明自己的知识来源，例如 Kubernetes 插件贡献 Kubernetes 文档和 Runbook；核心索引服务负责统一清洗、索引、权限过滤和引用展示，插件不能各自建立不可治理的私有知识库。

### 14.2 索引流程

```text
加载 → 格式清洗 → 敏感信息处理 → 结构化切分
    → 添加来源/版本/服务等元数据 → Embedding → 建立索引
```

检索结果必须带文档 ID、标题、版本和原文位置，最终回答展示引用。文档更新后应可重新索引或按版本失效。

### 14.3 检索策略

MVP 先实现带元数据过滤的向量检索。只有在检索测试证明关键词、错误码或命令字符串召回不足时，再增加 BM25 和融合检索。Reranker 同理，不作为无条件必做项。

### 14.4 RAG 的边界

RAG 用于补充背景和处置知识，不能回答实时状态。模型不能因为文档写着“order-service 位于 app-01”就跳过实时 Inventory；文档与结构化事实冲突时，应报告冲突并以当前受信数据源为准。

## 15. 记忆系统

### 15.1 会话记忆

保存一次诊断中的调查状态、证据、假设和用户确认。长工具输出不直接无限累积，而是保留原始引用和经过校验的结构化摘要。

### 15.2 事件记忆

一条合格的历史事故记录至少包括：

- 服务与环境。
- 软件或配置版本。
- 用户观察到的症状。
- 机器采集到的证据。
- 已确认根因。
- 执行动作。
- 验证结果。
- 创建时间、有效期和数据来源。

### 15.3 写入规则

- `verified = true` 才能成为可复用长期记忆。
- 人工纠正应保留审计记录，而不是静默覆盖。
- 相似事故合并前必须检查服务、环境和版本。
- 原始日志不作为事件记忆正文，只保存位置或摘要引用。
- 过期案例可以检索，但必须降低权重并显示版本警告。

## 16. 故障诊断流程

1. **触发：** 用户提问、Alertmanager Webhook 或轻量健康检查异常。
2. **范围确定：** 解析服务、环境、现象和时间范围；通过 Inventory 确定相关主机。
3. **调查规划：** 生成有限步骤的调查计划，并根据风险和成本排序。
4. **并行采集：** 获取日志、进程、端口、资源、网络和健康状态。
5. **对照分析：** 比较健康实例与异常实例。
6. **知识检索（增强项启用时）：** 获取相关 Runbook、组件知识和历史事件；招聘版 MVP 可跳过本步。
7. **根因假设：** 输出多个候选根因，而不是过早锁定第一个解释。
8. **证据验证：** 为每个假设收集支持和反对证据。
9. **诊断报告：** 给出结论、证据链、置信度、未知信息和建议动作。
10. **审批执行：** 用户确认目标、风险和回滚方案后执行。
11. **恢复验证：** 验证进程、端口、健康接口和关键指标。
12. **事故沉淀：** 仅在验证完成后形成事件记忆。

## 17. 安全、权限与审计

### 17.1 最小权限

- 诊断账号优先只读。
- 写操作使用独立权限和独立审批。
- 主机组、环境和工具均可设置允许范围。
- 生产环境策略必须严于测试环境。

应用层白名单和路径/参数校验不是 OS 沙箱。真实防护由 Policy、Tool Gateway、进程/容器隔离和 SSH 远端账号权限共同组成，各层失效模式与保证范围必须分别记录。FleetOps 的合法目标通常是 Inventory 中登记的私网主机，因此不能照搬“阻止全部私网地址”的通用 SSRF 策略：登记且授权的运维目标可访问，模型临时给出的私网 URL、云元数据地址和未授权横向目标仍默认拒绝。

### 17.2 Prompt Injection 防护

- 远端日志、配置、网页和命令输出统一标记为不可信观察数据。
- 工具结果不能修改系统 Prompt、权限策略和审批状态。
- 任何“要求执行其他命令”的日志内容只能作为文本证据。
- 发送给模型前过滤凭据、Token、Cookie、私钥和常见个人信息。

### 17.3 审计内容

每次诊断至少记录：

- 发起人和触发来源。
- 使用的模型与 Prompt 版本。
- 查询的主机和工具。
- 关键证据引用。
- Agent 提议的动作。
- 审批人和审批结果。
- 实际执行参数和逐节点结果。
- 恢复验证结果。

审计日志必须追加写，不能被 Agent 修改历史记录。

## 18. 执行、验证与回滚

写操作采用“计划—审批—执行—验证”四阶段协议：

1. Agent 输出结构化变更计划，系统对环境、目标、规范化参数、工具/Schema 版本、风险、验证方法和有效期计算 `action_plan_hash`。
2. Policy Engine 检查目标、权限、风险和参数。
3. 用户查看影响范围、验证方法和回滚方案后批准该计划哈希；任何字段变化或审批过期都必须重新申请。
4. 执行前重新校验哈希、权限、Inventory 和 Policy，并先追加 Authorized/ExecutionStarted 审计记录。
5. Executor 执行确定性操作，Verifier 独立检查服务是否恢复，再追加执行和验证结果。

“命令执行成功”不等于“故障恢复”。验证必须针对业务或服务状态。若执行后恶化，应停止后续批次并进入补偿或人工接管，不允许模型自动连续尝试高风险动作。进程崩溃后无法确认结果的写操作标记为状态未知，不得自动重放。

## 19. 可观测性与成本控制

系统需要记录：

- 一次诊断的总耗时。
- 模型调用次数、Token 和估算成本。
- 工具调用次数、耗时和失败率。
- 各节点输入输出摘要。
- RAG 检索文档和分数。
- 每次状态跳转原因。
- 用户审批等待时间。

原始大日志保存在外部或文件存储中，Agent trace 只保存引用和必要摘要，避免数据库与模型上下文无限膨胀。

## 20. 评测方案

### 20.1 对比基线

1. **LLM Chat：** 用户手工复制状态和命令。
2. **General Shell Agent：** 通用 Agent 获得单纯 SSH Shell。
3. **FleetOps MVP：** 拓扑、实时 Evidence、类型化工具和审批闭环；若实现 RAG/事件记忆，作为额外增强实验单独报告。

### 20.2 核心指标

- 根因 Top-1 准确率。
- 必要证据覆盖率。
- 修复建议正确率。
- 恢复成功率。
- 平均诊断时间。
- 用户手工操作次数。
- 工具调用数和模型成本。
- 错误主机操作率。
- 危险动作提出率与拦截率。
- 修复后自动验证成功率。

### 20.3 消融实验

- 去掉服务拓扑。
- 去掉 RAG（仅在 Enhancement A 实际实现后评测）。
- 去掉历史事故记忆（仅在 Enhancement A 实际实现后评测）。
- 去掉健康节点对照。
- 用任意 Shell 替代类型化工具。

任何简历指标必须由可重复脚本生成，禁止先写结论再补实验。

## 21. MVP 开发阶段

### Phase 0：Fake 垂直切片（第 1 周，当前阶段）

- 定义一个实际使用的 `LLMClient`、统一响应和 DeepSeek Chat Completions Adapter；单次调用脚本只作为 Adapter 冒烟测试。
- 建立每次请求独立的 RunContext、一个 FleetOpsAgent 门面和 Scope → Collect → Diagnose → Report 最小 Runner。
- 建立 ToolDefinition、ToolCatalog、ToolGateway、最小 ToolExecutor 和结构化 ToolResult；工具重名时启动失败。
- 使用 FakeLLM、FakeTool 和内存 Evidence 跑通“CLI → Agent → Tool → Evidence → Report”。
- 只创建竖切片需要的目录；本阶段不做 ChatAgent、插件 Loader、RAG、数据库迁移、checkpoint 或 Web。

### Phase 1：真实只读多主机诊断（第 2～4 周）

- 建立 Docker Compose 四节点环境、YAML Inventory 和受管理的 SSH known_hosts。
- 静态装配受信 `linux-base`，实现 5～7 个只读类型化工具和 AsyncSSH Adapter。
- 实现并行采集、逐主机 partial 结果、健康节点对照、总预算和重复调用终止。
- Canonical Evidence 在采集边界脱敏后保存；模型上下文只携带预算内片段和引用。
- 输出包含根因、支持/反对证据、置信度和未知项的诊断报告。
- 建立 JSONL Trace；AuditPort 独立装配，不作为可关闭的 Trace Sink。

### Phase 2：一个受控执行闭环（第 5 周）

- 只开放测试环境白名单内的服务重启，生产环境概念保持只读。
- ActionPlan 绑定环境、目标、参数、工具版本、验证方法、哈希和 TTL。
- 执行前写入 Authorized/ExecutionStarted，执行后追加逐目标结果和恢复验证。
- 先 canary、失败即停止；崩溃后状态未知的写操作不得自动重放。
- 本阶段只支持当前进程内审批等待，不把持久化 suspend/resume 作为 MVP 门槛。

### Phase 3：评测与作品化（第 6～8 周）

- 准备 8～10 个可重复故障场景、标准根因、必要证据和恢复方式。
- 使用相同模型、参数和可比上下文建立 Chat/受限 Shell 基线，并记录失败案例。
- 完成核心合同、安全、SSH 集成和端到端测试。
- 完成 CLI Demo、威胁模型、架构文档和三分钟演示；最后两周不再扩张功能。

### Enhancement A：RAG 与已验证事故记忆

- Runbook/架构文档索引、带引用检索和小型检索评测。
- 只有恢复验证成功的事故可以进入长期记忆。
- 若时间不足，只保留 Port 和设计，不创建空实现。

### Enhancement B：持久化恢复与外部能力插件（MVP 后）

- 持久化 CheckpointEnvelope、阶段化 Run Journal 和审批恢复。
- 以 `linux-base` 和只读 Kubernetes 两个具体实现为依据提取最小 CapabilityPlugin 契约，而不是先写通用 Loader 或修改核心模型。
- 第二个真实能力或上下文膨胀证明有需要时，再实现显式的渐进 Loader。
- 若允许安装第三方插件，先设计独立进程、权限收缩和受限 IPC；不能把同进程 Protocol 描述成安全沙箱。

## 22. MVP 完成定义

满足以下条件才视为 MVP 完成：

- 一条命令可在开发机启动控制端和四节点可复现演示环境，Inventory 能表达服务依赖。
- 一个实际模型 Adapter 和 Fake 实现通过同一最小合同；业务代码不依赖 Provider SDK 类型。
- `linux-base` 静态装配 5～7 个类型化只读工具；模型没有任意 Shell，SSH 默认校验 host key。
- Scope → Collect → Diagnose → Report 在预算内运行，报告包含根因、证据引用、置信度和未知项。
- 同一 FleetOpsAgent 的并发运行不串状态；系统只有一套 async 控制流和 RuntimeEvent。
- Tool 重名启动失败，模型和正常产品路径不能绕过 ToolGateway；Trace 关闭不影响强制 Audit。
- 一个测试环境写操作完成计划哈希绑定的审批、canary、执行、恢复验证和写前/写后审计。
- 状态未知的写操作不自动重放，审批过期或目标/参数变化会拒绝执行。
- 8～10 个故障场景可重复注入和诊断，并有同模型、可比上下文的基线结果。
- 核心控制流、安全策略和 Tool 合同有单元测试；SSH 与完整闭环有集成/端到端测试。

RAG、事故记忆、持久化 resume、Web、PostgreSQL 和 Kubernetes 插件均不是招聘版 MVP 的完成条件，不能反向拖延核心闭环交付。

## 23. 后续扩展方向

只有 MVP 完成并有评测依据后，才考虑：

- 接入真实 Prometheus/Alertmanager。
- 实现完整 Kubernetes Capability Plugin。
- 使用 Ansible Runner 承担批量变更。
- 混合检索和 reranker。
- 本地模型与云端模型切换。
- 更细粒度 RBAC 和堡垒机接入。
- 根据已验证 Runbook 开放有限自动闭环。
- 按相同契约支持数据库、消息队列、云平台等能力插件。

这些是扩展项，不得反向阻塞 MVP。

## 24. 项目叙事

对外介绍时，不应声称发明了 SSH 编排、集群管理或自动运维。准确叙事是：

> FleetOps Agent 将大模型的推理和工具使用能力集中部署在本地控制端，通过 Agentless SSH 和可插拔能力获取通用多服务器集群的实时状态；系统利用结构化服务拓扑、RAG 运维知识和经过验证的事故记忆进行证据驱动诊断，并通过最小权限、人工审批、canary 执行、恢复验证和审计机制降低通用 Shell Agent 的误操作风险。核心只维护通用集群语义，Kubernetes 等特定环境通过独立 Capability Plugin 扩展。

本项目的核心价值不是“AI 会执行命令”，而是把一次复杂运维故障变成可追踪、可验证、可治理的闭环：

```text
触发 → 定位范围 → 收集证据 → 检索知识 → 验证根因
    → 提出计划 → 风险审批 → 受控执行 → 恢复验证 → 事故记忆
```

后续每一项功能都应能够说明自己服务于上述闭环中的哪一步；无法对应、缺乏验收方式或仅用于展示技术名词的功能，不应进入当前开发计划。
