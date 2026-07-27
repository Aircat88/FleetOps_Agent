# FleetOps 架构审阅与开工建议

> 审阅日期：2026-07-15  
> 方向纠偏：2026-07-23
> 项目定位：单人、约两个月、秋招作品到小型开源项目  
> 结论：安全 Runtime 与专项诊断切片成立；将固定诊断工作流作为产品总范式的结论已被后续讨论修正，当前长期基线以产品纲领和 Runtime 架构文档为准。

本文是一次性架构审阅记录。2026-07-23 的方向纠偏保留一个 `FleetOpsAgent`、一个 WorkflowRunner、类型化 Tool 和统一治理管线，但把产品主流程改为“LLM 决策—可选能力—状态/上下文更新—再决策”。下文涉及 `Scope → Collect → Diagnose → Report` 的内容只描述已完成诊断切片，不再约束未来产品入口。

## 1. 总体判断

FleetOps 最有价值的主线不是“自研一个通用 Agent 框架”，而是完成一个可以复现和评测、同时保留模型语义自主性的受治理运维闭环：

```text
用户问题或事件 → LLM 决定回答或调用 Tool
              → ToolOutcome 更新状态并继续推理或等待用户
              → 新信息进入上下文 → LLM 再决策 → 最终响应
```

评审前的方案已经明确了模块化单体、Agentless SSH、结构化 Inventory、类型化 Tool、证据驱动和默认只读，这些选择适合本项目。主要问题是 MVP 同时规划了自研 Runtime、多模型适配、插件加载、RAG、事故记忆、持久化 checkpoint、Web/API、完整评测和多种开发 Agent。单人两个月全部完成时，最可能得到“模块很多、闭环不深”的作品。

建议把“最小但完整的运维闭环”作为招聘版 MVP，把 RAG、事故记忆、外部插件和持久化恢复作为增强项。这样简历叙事仍完整，也更容易拿出可信的代码、测试和演示。

## 2. 按严重程度的问题与修改建议

### P0：开工前必须处理（已落实到长期基线）

#### 2.1 MVP 范围超过单人两个月的可靠交付能力

评审前的完成定义同时要求三种 Agent、通用 Runtime、插件契约、RAG、事故记忆、审批、canary、checkpoint、多个存储后端、10～15 个故障场景和界面。每一项都合理，但组合后已经接近小团队项目。

修改建议：招聘版 MVP 只承诺以下内容。

- 一个 `FleetOpsAgent` 产品入口和一套通用受治理主循环；不建设多套 Agent 算法或多 Agent 产品。
- 一个配置驱动的 OpenAI-compatible Chat Completions Adapter；其他协议只保留内部接口，不在 MVP 验收。
- YAML Inventory、四节点容器化演示环境，以及用户输入、环境背景、动态只读命令、本地计算器四个默认 Tool。
- 模型响应只分最终文本或 Tool Calls；ToolOutcome Directive 决定继续推理或等待用户，程序控制权限与执行语义。
- 一个测试环境白名单修复动作，完成“计划哈希绑定的审批 → 执行 → 验证 → 审计”。
- 8～10 个可重复故障场景、CLI 演示和同模型基线。
- SQLite/文件存储和 JSONL 即可；PostgreSQL、pgvector、Web、持久化 resume、外部插件均为增强项。

#### 2.2 安全边界对 Python 插件的约束表述不成立

同进程 Python Tool 本质上是受信代码：恶意实现可以直接读文件、发网络请求或自行创建 SSH 客户端，Protocol 和 Registry 无法形成进程级隔离。

修改建议：MVP 只按显式 allowlist 加载仓库内、经过审阅的受信 Tool；ToolRuntime 防止模型和正常业务路径旁路，不宣称能隔离恶意插件。第三方不可信插件需要独立进程、权限收缩和 IPC 协议，放到 MVP 后。

#### 2.3 审批没有明确绑定“批准的具体动作”

只记录“用户批准”不足以防止审批后目标、参数、工具版本或环境发生变化。写操作还存在执行成功但进程在写审计前崩溃的窗口。

修改建议：审批对象必须包含并绑定 `action_plan_hash`、工具/Schema/解析器版本、环境、目标集合、模型生成的精确命令、工作目录、顺序、超时、风险、验证方法、申请人、审批人和过期时间。执行前校验哈希和 TTL；写操作前先持久化 Authorized/ExecutionStarted，执行后追加结果。状态不明时禁止自动重放。

#### 2.4 SSH 缺少主机身份校验规则

当前已约束凭据和目标范围，但没有明确 known_hosts/host key 验证。关闭主机密钥校验会使控制端可能把凭据和命令发给伪造主机。

修改建议：默认强制校验 host key；演示环境预置 known_hosts。禁止把 `known_hosts=None` 或自动接受新指纹作为默认设置；首次录入或指纹变化必须由用户显式确认并留下记录。

### P1：进入对应能力前处理（边界已确定，按 Phase 0～2 分阶段实现）

#### 2.5 Audit 与 RuntimeEvent 的职责混淆

RuntimeEvent 适合 UI、Trace 和指标，但安全审计不能只是一个可选 EventSink，否则调用方配置错误、队列丢事件或 Sink 关闭都可能造成未审计写操作。

修改建议：RuntimeEvent 是可观测事实流；AuditPort 是 ToolRuntime/Remediation Service 的强制依赖。两者可以使用相同事件字段，但审计必须独立配置、追加写，并在关键写操作前后同步确认落盘。

#### 2.6 工作流中 LLM 与确定性代码的边界还不够具体

现有状态机节点较多，如果每个节点都调用模型，会增加成本、随机性和调试难度。

修改建议：ReasonNode 只校验“最终文本或 Tool Calls”；LLM 负责选择具体 Tool，受信任 ToolDirective 负责选择继续推理或等待用户。Inventory、Schema、Approval、Execute、Validate、Record 由确定性代码控制。专项诊断的实体和 Evidence 仍需确定性校验，但不得用固定 Scope/Collect 阶段替代所有请求的模型判断。

#### 2.7 “完整原始证据”和“脱敏后证据”语义需要统一

敏感原文如果先进入 EvidenceStore，再在发送模型时脱敏，会扩大泄漏面；如果先脱敏，又不能称为完整原始输出。

修改建议：MVP 的 Canonical Evidence 定义为“在采集边界完成敏感过滤后、内容不可变的完整采集结果”，保留哈希、来源、时间和截断信息。确需保存未脱敏原件属于未来的受限取证能力，不进入普通 EvidenceStore。

### P2：开发过程中修正（术语已统一，其余随评测执行）

#### 2.8 部分术语和合同不一致

`ToolResult.status` 在文档中同时出现 `error` 与 `failed/denied/cancelled` 两套枚举；`Agent.run()` 与 `FleetOpsAgent.diagnose()` 也存在入口叙述差异。

修改建议：统一 Tool 状态为 `success | partial | failed | denied | cancelled`，具体原因进入结构化 `error.category`。产品入口统一实现 `Agent.run()`；`diagnose()`/`resume()` 如保留，只是显式业务方法或适配层。

当前基线已采用 `ToolCallIntent -> ToolExecutionRequest` 两阶段命名，并确定 `FleetOpsAgent.run()` 为唯一产品入口；离线 Fake 不提供 diagnose/resume 第二入口。

#### 2.9 评测基线可能把“上下文差异”误当成“架构收益”

若 FleetOps 获得 Inventory/Runbook，而 Chat 基线没有同等信息，最终结果不能说明状态机或类型化工具本身有效。

修改建议：固定同一模型和采样参数，分别控制工具、拓扑、RAG、历史事故和审批能力；每个随机场景运行多次，报告原始结果和失败案例，不追求论文级统计显著性。

#### 2.10 过早冻结了过多框架级抽象

CheckpointEnvelope、完整插件 Loader、多个 Settings、Model Projection 修复器和多 Provider 能力矩阵都可以有价值，但不是首条竖切片的前置条件。

修改建议：先用具体实现跑通闭环；只有形成真实的第二实现、安全边界或可测替换需求时再稳定 Protocol。可以先定义最小接口，不必提前创建全部文件和字段。

## 3. 推荐的招聘版 MVP 边界

| 必须完成 | 有余力再做 | MVP 后 |
|---|---|---|
| CLI、YAML Inventory、四节点 Demo | 小型 Runbook RAG | 外部第三方插件 |
| 一个模型 Adapter | 已验证事故检索 | Kubernetes 插件 |
| 3 个默认 Tool + 统一 ToolRuntime | 简单 Web 只读展示 | 多模型完整适配矩阵 |
| 通用受治理 Agent 主循环和证据引用 | 第二个白名单动作 | 持久化 suspend/resume |
| 一个审批写操作及恢复验证 | 健康节点配置 diff | 多 Agent、热加载 |
| JSONL Audit/Trace、8～10 个场景 | 更多消融实验 | PostgreSQL/分布式组件 |

方向纠偏后的顺序是：保留已经完成的 Fake/真实只读诊断切片，下一阶段先把通用 LLM 决策—能力—反馈循环提升为产品入口，再完成审批写操作和验证，最后做场景评测、文档、Demo 和必要修复。

## 4. 文档职责

- `FLEETOPS_PRODUCT_BLUEPRINT.md`：产品范围、用户场景、系统级约束、路线图和完成定义。
- `AGENT_RUNTIME_ARCHITECTURE.md`：Runtime、LLM、Tool、Workflow、Context 的详细接口和依赖方向。
- `DESIGN.md`：跨阶段的短小工程原则和代码评审清单。
- `HELLOAGENTS_REFERENCE_GUIDE.md`：只保留对项目组参考源码的采用/拒绝依据和缺陷证据。
- 本文：一次性架构审阅结论和已确认项目选择；不作为长期实现规范。

## 5. 已确认的项目选择

1. 招聘版 MVP 保留一个“审批后重启测试服务并验证恢复”的写操作验收场景；它由 LLM 调查环境并通过通用受控 Shell 能力生成实际命令，不建立专用重启 Tool。在审批、计划哈希和恢复验证完成前，产品保持只读。
2. 演示环境接受 Docker Compose 模拟四台逻辑主机，以保证招聘展示和评测可以复现。
3. 真实模型通过 OpenAI-compatible Adapter 接入，服务地址和模型 ID 由配置提供。产品主循环优先使用 Provider 原生 Tool Calling 表达能力选择；专项诊断结构化输出仍可采用 JSON 文本加 Pydantic 校验。
4. MVP 只支持仓库内受信、通过显式 allowlist 加载的 Tool，不允许用户安装不可信第三方 Python 插件；不可信插件隔离属于 MVP 后的新设计。
