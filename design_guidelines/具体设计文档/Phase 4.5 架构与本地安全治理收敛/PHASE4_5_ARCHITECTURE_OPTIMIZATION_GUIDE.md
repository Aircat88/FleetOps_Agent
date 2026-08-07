# Phase 4.5 架构与本地安全治理收敛实施指南

> 阶段状态：已完成（2026-08-07）
> 前置条件：Phase 4 功能演示已最终验收  
> 需求来源：[Phase 4 项目架构审查（2026-08-06，复核修订版）](../Phase%204%20CLI%20Demo%20与故障验证/PHASE4_PROJECT_ARCHITECTURE_REVIEW_20260806.md)  
> 阶段性质：MVP 后续能力扩展前的架构优化与本地安全治理收口

## 1. 阶段定位

Phase 4.5 不新增业务场景，也不重新验收 Phase 4 的演示结果。它处理演示通过后暴露的执行状态、资源所有权、本地副作用、转录脱敏和分层边界问题，使后续能力扩展建立在可预测、可验证的合同上。

本阶段完成后，可以宣称“Phase 4 已知架构与本地治理缺口已按既定门禁收敛”；仍不能仅凭此宣称“可安全用于生产环境”。生产安全还需要低权限账户、操作系统进程隔离、文件系统与网络约束、凭据管理、部署审计和运行保障。

## 2. 目标与非目标

### 2.1 必须达到的目标

1. 本地命令的 Tool 成败、进程状态、模型投影、Audit 和收敛记录语义一致。
2. 本地进程由 Session 拥有，可跨 turn 观察，并在取消、关闭和过期时可靠结算完整进程树。
3. 工作区自动放行同时考虑路径边界和副作用类型，未知或高风险效果不因 cwd 位于工作区而自动放行。
4. 审批、Policy 与 executor 消费同一冻结的本地执行对象。
5. 会话 JSONL 在统一写入边界脱敏，本地单命令审批粒度与执行原子一致。
6. 本地执行通过 Port 与基础设施解耦；通用 Agent 节点只消费必要行为元数据。
7. 环境在启动时完成可信装配，终止事实和审计关联可稳定追踪。

### 2.2 明确不做

- 不新增 Agent loop、工作流分支或业务动作 Tool。
- 不建设插件市场、Python entry points、热加载或仓库外不可信 Tool 沙箱。
- 不实现持久化 Session、跨进程恢复、RAG、事件记忆或新协议 Tool。
- 不把软件 Policy 描述为 OS sandbox，不依靠命令正则承担完整主机隔离。
- 不一次迁移全仓目录，不合并用途不同的 Audit，不重写远程受控执行协议。

## 3. 必须保持的不变量

- 单一 `reason -> invoke_tool -> reason/respond` 主循环不变。
- Session revision/CAS、ActionPlan hash 和 Authorization 单次消费语义不变。
- 远程批计划继续采用 step-level approval；状态未知的远程写操作不自动重放。
- Policy 在副作用发生前完成最终校验，审批后不能改变目标、命令、cwd 或 effect。
- Audit、Evidence 和 Session 事实不因模型上下文裁剪或转录脱敏而改变。
- 所有新增失败模式 fail closed，并提供稳定 reason/error code。

## 4. 目标合同

### 4.1 冻结的本地执行对象

在不可信 Tool 输入进入治理边界后，只进行一次规范化，生成不可变的 `NormalizedLocalExecution`。建议最小字段如下，最终命名可随现有类型体系调整：

| 字段 | 作用 |
|---|---|
| `action` | `start`、`observe` 或 `kill` |
| `canonical_cwd` | 以 Session workspace 为基准解析后的可信目录 |
| `command` / `arguments` | 唯一的规范执行表示 |
| `command_digest` | 审批、审计和执行前完整性校验 |
| `path_references` | 规范化后的显式路径集合 |
| `effect_kind` | 文件、依赖、网络、主机、服务、账户、注册表、持久进程或未知 |
| `session_id` | 资源 owner 主键 |
| `source_run_id` / `source_call_id` | 来源追踪，不作为后续 turn 的 owner 键 |
| `settings_digest` | 本地超时、输出限制等运行配置快照摘要 |

PermissionRequest、Policy、Approval 和 LocalExecutionPort 必须消费同一对象或其不可变引用。Handler 不再重新解析路径和危险模式，只做结构完整性、授权和执行前条件检查。

### 4.2 Tool 操作结果与进程状态

Tool 操作和被管理进程是两个相关但不同的状态面：

| 场景 | Tool 顶层状态 | 进程状态/说明 |
|---|---|---|
| start 成功并仍运行 | `SUCCESS` | `running`，返回稳定 handle |
| observe 成功且仍运行 | `SUCCESS` | `running`，返回增量输出 |
| observe 发现 exit 0 | `SUCCESS` | `exited`，`exit_code=0` |
| observe 发现非零退出 | `FAILED` | `exited`，带 typed error |
| 全局超时或 doom-loop | `FAILED` | `timeout` / `killed`，带稳定原因 |
| Agent 明确 kill 且执行成功 | `SUCCESS` | `killed`，表示终止操作成功 |
| pid/handle 不存在或 owner 不匹配 | `FAILED` | not-found / owner-mismatch |
| Run/Session 被取消 | `CANCELLED` | 活动进程树被结算 |

不得再从 payload 内部字符串反推顶层 Tool 成败。

### 4.3 Session 资源所有权

`session_id` 是活动本地进程的访问与清理 owner；创建它的 `run_id`、`call_id` 只用于审计关联。允许同一 Session 的新 turn 使用新 call 观察旧 handle，禁止其他 Session 观察或终止该资源。

生命周期策略固定为：

| 事件 | 行为 |
|---|---|
| 当前 Run 正常结束，进程仍在运行 | 可保留到同一 Session 后续 turn，并写明活动状态 |
| Run 主动取消 | 终止该 Run 创建且未显式保留的进程树，结算为 cancelled |
| Session close / expire | 终止该 Session 全部活动进程树并写最终状态 |
| 应用关闭 | 终止全部 owner，作为最后兜底 |
| observe / kill owner 不匹配 | 拒绝且不泄漏目标进程信息 |

跨 turn 保留必须是 Session 内可查询事实，不能只依赖模型记住 pid。

### 4.4 本地副作用分类

工作区内自动放行只适用于已识别、限制在工作区内的低风险效果。建议采用三态决策：

| 分类 | 默认决策 | 例子 |
|---|---|---|
| 工作区内低风险文件/构建效果 | `allow` | 写入工作区文件、局部构建 |
| 主机或环境级效果 | `require_approval` | global install、服务、账户、注册表、外部网络、持久进程 |
| 明确禁止效果 | `deny` | 关机、磁盘破坏、越权凭据操作、策略明令禁止项 |
| 未知解释器或无法确定效果 | `require_approval` 或更严格的 `deny` | 动态求值、嵌套 shell、未识别 launcher |

分类必须产生稳定 reason code。命令名或正则可作为证据，但不是唯一安全边界；执行环境仍应使用最小权限和 OS 级约束。

### 4.5 转录脱敏

`SessionTranscript.record()` 是 JSONL 持久化的唯一脱敏边界。它接收 Redactor，递归处理字符串、映射和序列后再序列化；用户输入、模型请求/响应、异常、Runtime event、Product event 和结束原因不得绕过该边界。

最低覆盖：配置注入的显式 secret、常见 API key/token、Bearer token、PEM 私钥和命令参数中的秘密。脱敏应保留事件结构与 correlation id。脱敏器异常时不得回退写入原始值。

## 5. 分批实施

### 5.1 第一批：P0 本地安全与生命周期闭环

范围：A-09、A-01、A-02，以及 A-06 中仅为三者服务的规范化对象。

1. 建立 `NormalizedLocalExecution` 和本地 effect classifier。
2. 让权限、Policy、审批和执行共享冻结对象及摘要。
3. 让 Handler 返回明确的顶层结果与 typed error，修正聚合器无目标结果时固定成功的问题。
4. 建立 Session 级资源注册、跨 turn 观察、owner 校验和进程树清理。
5. 补齐 allow/ask/deny、失败穿透和生命周期测试。

本批不得顺带重构通用 Agent 元数据、插件 loader 或全部 application/tools 目录。

### 5.2 第二批：持久化、审批与局部分层

范围：A-10、A-07、A-04 的本地执行切片。

1. 在 Transcript 写入边界注入递归 Redactor，补齐秘密矩阵测试。
2. 本地单命令改为 call-level approval；远程批计划保持 step-level approval。
3. 删除没有生产者或消费者的审批状态，或以真实状态迁移证明其保留必要性。
4. 提取 LocalExecutionPort，builtin Tool 不再直接依赖 `LocalProcessExecutor`。
5. 把 Tool 结果和错误合同放到无基础设施依赖的稳定边界，并增加 import graph 测试。

### 5.3 第三批：主流程与装配收口

范围：A-03、A-08。

1. 仅为现有消费者增加 `effect_kind`、`progress_kind`、`convergence_group`。
2. 通用节点不读取具体 Tool 名称；FleetOps 产品上下文策略可保留显式能力引用，并以行为测试限定。
3. CLI 启动先解析 `EnvironmentProfile`，未知或显示值与装配值不一致时立即失败。
4. 明确终止事实主触发点和 Agent/Session 兜底条件，保持共用 projector。
5. 保留 `run_summary` 与 `session_run`，统一 correlation 字段。

### 5.4 触发式延期：Tool provider map

A-05 不属于 Phase 4.5 完成门禁。出现下一种需要全新依赖类型的 Tool 时，才在 composition root 引入 provider map；在此之前继续使用显式 builtin allowlist，不引入 entry points 或插件市场。

## 6. 测试与验收门禁

### 6.1 自动化测试

- 单元测试：effect classifier、规范化与摘要、结果映射、owner 校验、递归脱敏、审批状态转换。
- 契约测试：Handler → ToolResult → 模型投影 → Audit → attempt 的状态一致性；LocalExecutionPort Fake/real 一致性。
- 生命周期测试：跨 turn observe、跨 Session 拒绝、Run cancel、Session close/expire、应用关闭和 Windows 子进程树。
- 架构测试：稳定合同不依赖 infrastructure；通用节点不按具体 Tool 名称分支。
- 回归测试：完整非集成测试和 4 个 Docker SSH 集成测试。

### 6.2 安全用例矩阵

至少覆盖以下工作区内命令类别：局部文件写入、局部依赖安装、global install、服务管理、账户管理、注册表、外部网络、持久进程、动态解释器、未知 launcher。每项同时断言分类、Policy disposition、审批对象摘要、executor 实际输入和 Audit reason code。

转录测试必须把 API key、Bearer token、私钥和命令行 secret 分别放入用户输入、LLM request/response、异常、Tool/Runtime/Product event 和嵌套集合，断言 JSONL 不含原文。

### 6.3 真实场景回归

1. 重跑 Tetris 与 UDP，验证 start/observe/kill 新语义及跨 turn owner。
2. 重跑 Fault 01～03，确认远程 step-level ActionPlan、canary、验证与 Evidence 不回退。
3. 记录测试命令、提交、环境、通过数和 deselected 数；Docker 未运行时不得表述为完整验收。

## 7. 阶段完成定义

Phase 4.5 只有同时满足以下条件才可标记完成：

1. A-09、A-01、A-02、A-10、A-07 已通过对应验收条件。
2. A-06 的本地执行冻结对象已落地，A-04 的本地执行依赖方向已修复。
3. A-03 只保留有明确产品 owner 的名称策略，A-08 的环境装配与关联字段已收口。
4. 非集成、Docker SSH 集成和真实 CLI 回归证据完整，且历史 Phase 4 场景无回退。
5. 文档明确软件治理层与 OS sandbox 的边界，没有生产安全的过度承诺。
6. A-05 的触发条件已记录，但无需为完成本阶段提前实现插件机制。

完成 Phase 4.5 后，再进入 RAG、持久化 Session、事件记忆或更多协议 Tool 等 MVP 后能力阶段。

## 8. OpenCode 参考取舍

本阶段复用 [OpenCode 源码研究与 FleetOps 修复设计](../Phase%203%20受控执行/OPENCODE_SOURCE_RESEARCH_AND_FLEETOPS_REMEDIATION_DESIGN_20260727.md) 对提交 `bc2d3df05f882dcc3291208e69881e625fd55c31` 的结论：采用单一 Tool 生命周期、Session 资源所有权、permission 与具体 call 绑定、registry 与调用上下文分离。

不照搬 pattern-level `always allow`，不以 OpenCode 的交互式编码助手信任模型替代 FleetOps 的精确 ActionPlan，也不把应用层 permission 当作操作系统隔离。转录统一脱敏没有可直接套用的固定版本结论，按最小披露和持久化前脱敏原则自行实现。
