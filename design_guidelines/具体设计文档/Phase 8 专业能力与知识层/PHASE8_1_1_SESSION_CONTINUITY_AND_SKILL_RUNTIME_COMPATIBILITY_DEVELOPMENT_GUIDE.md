# Phase 8.1.1 历史 Session 连续对话与 Skill 运行时兼容开发指南

状态：已完成（2026-08-22；Session 连续对话、当前 Runtime 重解析与 Skill 兼容性闭环已完成）  
文档日期：2026-08-22  
前置阶段：Phase 8.1 已实现 Skill ZIP 导入、目录、Run Skill snapshot 与 read_skill  
关联文档：PHASE8_1_SKILL_CAPABILITY_DEVELOPMENT_GUIDE.md 第 11 节  
本阶段目标：让历史 Session 可在同一 Session ID 中持续对话；在 Prompt、静态 Tool、Policy、模型或 Skill 目录发生演进后仍能安全继续；保留有效授权而不是在历史恢复时一律撤销。

## 1. 结论与产品决定

### 1.1 本次要解决的问题

当前实现把 Agent、Prompt、Tool 名称和 Policy 版本写入 Session，并在后续 Run 继续使用这份旧 RunSpec。Phase 8.1 新增 read_skill 后，旧 Session 的 Tool 集合不再等于当前运行时 Tool 集合；新消息虽然已被写入数据库，但 RunContext 创建会拒绝旧 Tool 集合，最终 WebUI 只显示“FleetOps run failed”。

这不是模型、Skill ZIP、grant 或 authorization 失效造成的问题，而是“会话历史”和“当前可执行运行时”被错误地当作同一种长期状态。

本阶段完成后，必须满足：

1. 用户可随时打开历史 Session 并用同一 Session ID 继续对话。
2. 对话历史永久保留；运行时能力始终以当前已启动的 FleetOps 为准。
3. 每个 Run 仍保存自己的 Agent、Prompt、Tool、Policy 和 Skill snapshot，审计可以准确重放“当时发生了什么”。
4. 后续新增或删除静态 Tool、修改 Prompt、更新 Policy、导入/启用/停用 Skill，不得使旧 Session 因版本不匹配而无法发新消息。
5. 有效 grant、一次性 authorization 和待审批卡片可以保留；只有在真正再次使用时才按当前事实判断是否仍有效。
6. 不自动重放中断、未知或可能产生副作用的旧执行。
7. 任何 Run 在被标记为 running 后发生异常，都必须有终态；不得遗留永久 running 的孤儿 Run。

### 1.2 明确采用的最小模型

FleetOps 采用三个彼此独立的生命周期，不增加第二套会话引擎，也不引入通用规则引擎：

| 状态平面 | 权威事实 | 是否永久保留 | 是否在新消息时使用当前值 |
| --- | --- | --- | --- |
| 对话平面 | Session ID、消息、Run、ToolCall、Artifact、审计 | 是 | 历史只读；新消息追加到同一 Session |
| 运行时平面 | 当前启动实例的 Agent、Prompt、静态 ToolRegistry、Policy、可用模型 | Run 启动时冻结到 RunRecord | 是，所有新 Run 都重新解析 |
| 授权平面 | Scope、grant、PreparedAction、authorization、Interaction、receipt | 是，保留记录 | 仅在复用动作或审批时按需复核 |

核心规则是：Session 是连续的对话容器；Run 才是一次可审计的执行快照。Session 绝不能成为旧运行时的永久锁定器。

### 1.3 本阶段不做

1. 不创建“基于历史继续”的新 Session ID；同一历史会话直接续聊。
2. 不将 OpenCode 的完整 Context Epoch、事件溯源和多进程调度框架移植到 FleetOps。
3. 不改变 Skill ZIP 的导入格式、来源策略或已有安全边界。
4. 不给每一个导入的 Skill 动态注册一个 Tool。
5. 不自动重放旧 ToolCall、旧审批或未知副作用。

## 2. 现场缺陷复盘

### 2.1 已确认的故障链

现场失败的历史 Session 创建于 fleetops-main-v11，其 Tool 列表没有 read_skill。当前 FleetOps 已运行 fleetops-main-v12，静态 ToolRegistry 已包含 read_skill。

现有路径如下：

1. 过期 Session 收到新消息后，reactivate_expired_session 只恢复 open 状态，并保留旧 prompt_version 与 tool_names。
2. PersistentRunCoordinator 先插入 Run、插入用户消息、把 Session 更新为 running。
3. 随后 context_factory 调用 new_run_context。
4. new_run_context 比较旧 RunSpec.tool_names 与当前 ToolRegistry.names，发现不一致并抛出“RunSpec tools do not match runtime”。
5. 此步骤位于 Run 的异常清理区之前，Run 未被结算，Session 遗留为 running。
6. WebSocket Gateway 捕获所有普通异常后只返回“FleetOps run failed”，没有把可行动原因送给用户。

因此数据库中可观察到：该失败 Run 的 llm_calls 为 0、没有 ToolCall、但 Run 状态为 running 且新用户消息已落库。它在调用模型之前就失败了。

### 2.2 根因与修复边界

| 当前行为 | 根因 | Phase 8.1.1 目标行为 |
| --- | --- | --- |
| 从 SessionRecord 直接构造下一次 RunSpec | Session 保存了已过期的运行时快照 | 每次新 Run 从当前运行时重新解析 RunSpec；Session 旧字段只作为历史元数据 |
| 仅在 expired Session 时尝试恢复 | 普通 open Session 在进程升级后同样可能持有旧快照 | 所有新 Run 都使用当前运行时，不以 Session 是否过期作为兼容条件 |
| Run claim 后才创建/校验 RunContext | 初始化异常会留下 running Run | 所有可预见兼容校验在 claim 前完成；claim 后异常统一结算 |
| 恢复时撤销全部授权并重置 full_auto | 把“对话过期”误作“所有授权不可信” | 记录保留，只有真实复用时再校验当前绑定 |
| 恢复时递增 scope_revision | Scope 实际未变化，却人为令所有 Scope 绑定失效 | 仅 Workspace 或机器范围实际变化时递增 scope_revision |

## 3. 第一性原理

### 3.1 为什么历史能继续而旧执行不能自动继续

对话文本是用户和 Agent 已经共同确认的事实，继续聊天不会重新执行它。相反，Tool 调用会作用于当前机器、文件、远程目标和 Policy；一个中断调用可能已经执行、未执行或处于未知状态。两者的风险模型不同。

因此：

- 历史文本、Session ID、工作区和机器范围属于对话连续性，应保留。
- 新 Run 使用当前 Agent、Prompt、Tool 和 Policy，因为它面对的是现在的产品版本和当前环境。
- 历史 ToolCall、receipt、PreparedAction 和审批记录必须保留用于审计，但不能因为打开会话而被重放。

### 3.2 为什么授权不必“会话过期即全撤销”

授权的安全性不取决于它是不是旧会话，而取决于它要保护的事实是否仍然相同。现有数据已保存大多数必要绑定：

- ReusableGrant 保存 Tool 名称、Tool schema hash、操作族、工作区、路径、机器范围、身份引用、effect class、Policy 版本、Scope revision 和有效期。
- PreparedAction 保存精确参数、目标、Tool schema hash、Policy snapshot、Action hash、有效期和副作用重放语义。
- SingleUseAuthorization 绑定 PreparedAction ID、Action hash、actor、Session 和有效期。

因此应采用“保留记录、使用时验证”，而不是“恢复会话时批量撤销”。验证失败只影响这一次高风险动作，不影响对话。

### 3.3 为什么 Skill 是说明资料而不是新能力

Skill 的本质是外部专业说明、流程和资源，不是代码插件，也不应改变 FleetOps 的 ToolRegistry、Policy 或权限。导入一个 ZIP Skill 只会改变可发现的内容目录；它不应该导致静态 Tool 集改变，更不能要求重启或破坏旧会话。

渐进式披露仍需要一个受控读取入口：模型先看摘要，确有需要时再读取正文。这是一个平台固定能力，而不是每个 Skill 自己新增的能力。

## 4. OpenCode 调研结论与 FleetOps 复用

### 4.1 OpenCode 的成熟做法

参考目录：design_guidelines/参考代码/opencode。

| OpenCode 实现 | 观察到的机制 | FleetOps 复用决定 |
| --- | --- | --- |
| packages/core/src/session.ts | prompt 先持久化写入 SessionInput，再唤醒 SessionExecution；Session ID 被直接复用而非强制 Fork | 保持同一 Session ID，先保证消息与状态原子落库，再执行 Run |
| packages/core/src/session/context-epoch.ts | 系统上下文与历史消息分离；每次继续时对当前来源做 reconcile 或 replacement | 借鉴“当前上下文与历史分离”的原则；FleetOps 仅在每个 Run 重建当前 RunSpec，不引入完整 Context Epoch 表 |
| packages/core/src/system-context/index.ts | 上下文来源可更新、移除或暂时不可用；历史不被删除 | Policy、Prompt、Tool 和 Skill catalog 的变化只影响新 Run，不改写历史 |
| packages/core/src/skill/guidance.ts | 系统上下文仅注入 Skill 名称和 description 的 available_skills 清单 | 保留 FleetOps 现有的 Skill 短目录投影 |
| packages/core/src/tool/skill.ts | 一个固定 skill Tool 按名称加载 Skill 正文与有限文件列表 | FleetOps 保留一个固定 read_skill Tool，按 Run snapshot 读取正文/reference，不为每个 Skill 注册 Tool |
| packages/opencode/src/skill/index.ts | Skill 发现与加载宽容，Skill 只是文件内容和 metadata；Permission 单独评估 | 延续 ZIP 宽容导入；allowed-tools 和脚本不获得 FleetOps 权限 |

### 4.2 不照搬的部分

OpenCode 的 skill Tool 输出包含本机 Skill 基目录，随后可由其文件能力读取相邻资源；它也以自身 Permission 模型评估 Skill 加载。FleetOps 的 Skill 包位于 App Data Root，不能把这个绝对路径、脚本可执行语义或文件系统旁路暴露给模型。

因此 FleetOps 使用 ID 和 Run snapshot 作为读取边界，允许读取 Skill 正文与 references 中的受限文本；scripts、assets 和包内真实路径都不进入模型权限面。

## 5. Skill 是否必须新增 read_skill Tool

答案：不必“每添加一个 Skill 就增加一个 Tool”，但若采用渐进式披露，就需要至少一个固定、受治理的读取能力。

| 方案 | 是否需要 Tool | 上下文成本 | 安全与可追溯性 | 结论 |
| --- | --- | --- | --- | --- |
| 每次把所有 SKILL.md 全文注入 Prompt | 否 | 随 Skill 数线性增加，容易超上下文 | 外部指令长期常驻，难以知道实际使用哪一份 | 不采用 |
| 每个 Skill 动态注册一个 Tool | 是，数量随包增长 | Tool schema 膨胀 | 外部包改变静态能力面，直接触发本次兼容问题 | 禁止 |
| 一个固定的 skill/read_skill Tool 按需读取 | 是，但仅一个平台 Tool | 只在需要时加载 | 可做 Run snapshot、长度、资源树和审计控制 | 采用 |

OpenCode 使用名为 skill 的单一 Tool；它接受 Skill 名称，返回完整说明、基目录和少量文件样本。FleetOps 当前的 read_skill 名称不同，但职责等价，且边界更适合受治理产品：输入为内部 skill_id，内容必须属于当前 Run snapshot，reference 受路径和字节限制，读取不会授予执行权限。

结论：

1. 当前 read_skill 的存在是合理的，保留该静态平台 Tool，不改为“Skill 自动执行”。
2. 添加或导入 Skill ZIP 不得再修改 config/agents/fleetops.yaml、ToolRegistry、PROMPT_VERSION 或 Session RunSpec。
3. 未来若新增的是平台能力而非内容包，例如新的数据库查询 Tool，仍可注册静态 Tool；Phase 8.1.1 的动态 RunSpec 机制会让历史会话继续可用。
4. 若以后希望与 OpenCode 命名对齐，可在 UI 文案称为“加载 Skill”，但不需要重命名后端 read_skill 或实现双 Tool。

## 6. 目标设计

### 6.1 每次新 Run 都解析当前运行时

在 PersistentFleetOpsSessionService 新增唯一的内部方法 resolve_execution_spec(record)：

1. 调用现有 run_spec_factory(record.environment_id)，得到当前启动实例的 Agent、Workflow、Prompt、静态 Tool 集和 Policy。
2. 校验 record.model_id 仍在当前 model_ids 中；不在时返回既有 session_model_unavailable，不创建 Run、不写入消息。
3. 以 Session 的已选 model_id 覆盖当前默认模型，其余字段全部使用当前运行时值。
4. 返回本轮即将使用的 RunSpec；不得再由 SessionRecord 的旧 agent_version、prompt_version、tool_names 或 policy_version 构造执行 RunSpec。

SessionRecord 中已有的 Agent、Prompt、Tool、Policy 字段保留为“创建时/上次展示的历史 metadata”，以避免无关 schema 迁移；执行真相写入每个新的 RunRecord 的 snapshots。SessionInfo 页面可将旧字段标注为“创建快照”，Run 页面显示“本 Run 实际使用快照”。

此决定有意避免新增 runtime_generations、context_epochs 或全局版本表。RunRecord 已经是审计所需的自然边界。

### 6.2 运行时变化的兼容矩阵

| 变化 | 历史文本 | 下一次 Run | 旧 grant | 旧 authorization / 审批 | 旧副作用调用 |
| --- | --- | --- | --- | --- | --- |
| 新增或删除静态 Tool | 保留 | 使用当前 ToolRegistry | 使用时比较 Tool schema；不匹配则重新审批 | 仅精确旧动作仍满足绑定时可用 | 不重放 |
| Prompt 或 Agent 版本更新 | 保留 | 使用当前 Prompt/Agent | 不因 Prompt 变化撤销 | 不因 Prompt 变化撤销 | 不重放 |
| Policy 版本或规则变化 | 保留 | 使用当前 Policy | 当前 Policy 不匹配则不使用 | 重新评估 PreparedAction；不一致则失效 | 不重放 |
| 模型被移除 | 保留 | 明确返回 session_model_unavailable | 不变 | 不变 | 不重放 |
| Workspace 或机器范围修改 | 保留 | 使用新范围 | Scope revision 变化，不可使用 | 范围/目标事实变化，失效 | 不重放 |
| Skill 导入、启用、停用、升级 | 保留 | 新 Run 冻结当前 Skill catalog | 不影响 | 不影响 | 不重放 |
| 已安装 Skill 内容被篡改 | 保留 | 新 Run 不采纳篡改内容 | 不影响 | 不影响 | 不重放 |

### 6.3 过期 Session 的原子重新打开

将 reactivate_expired_session 重命名为 reopen_expired_session。它只处理会话活动状态，不承担“清空授权”的职责。

同一 SQLite 事务必须：

1. 以 Session ID、actor 和 expected_revision 做 CAS；失败返回 stale_session_revision。
2. 将 Session 从 expired 改回 open，刷新 updated_at 和 expires_at，revision 加一。
3. 保留原 Session ID、Message、Run、Artifact、Evidence、workspace_root、machine_scope、mode、scope_revision 和 config_revision。
4. 不撤销 ReusableGrant，不撤销 SingleUseAuthorization，不把 full_auto 强制改为 approval_required。
5. 不主动终结待审批卡片；attach 和 thread 应继续返回 pending Interaction。
6. 不触碰已经完成的 ToolCall、Run、receipt 或 Skill snapshot。

scope_revision 只可由实际 Workspace 或机器范围变更递增。不能因为“用户隔天回来”而递增。config_revision 也不得因为 Prompt、Skill catalog、历史恢复或 UI 重新 attach 而递增；它只表示真正影响已有配置绑定的用户配置变动。

### 6.4 授权按需复核

不在打开历史会话或加载侧栏时扫描授权。只在以下三个动作调用统一 revalidate_authority 函数：

1. ToolRuntime 准备消费一个 ReusableGrant。
2. 用户点击批准一个待审批 Interaction。
3. ToolRuntime 准备消费一个 SingleUseAuthorization。

验证结果必须是“可用”“需重新审批”“不可继续且需重新准备”三种明确业务结果，不使用普通异常字符串做控制流。

#### 6.4.1 ReusableGrant

沿用既有 grant 字段，并在匹配时核对：

1. grant 未撤销且未过 expires_at；
2. actor、Session、工作区、路径范围、机器范围、身份引用和 effect class 一致；
3. 当前 ToolDefinition.name、operation_family 与 schema_hash 一致；
4. 当前 Policy version 仍等于 grant.policy_version；
5. 当前 Session scope_revision 仍等于 grant.session_scope_revision。

现有 FleetOpsSessionToolAuthorizer 已具备多数比较；改造重点是删除“Session 恢复时撤销 grant”和“把无关 config_revision 变化当作授权失效”的耦合。必须以传入的当前 Policy 为准，不应再用 Session 创建时的 policy_version 作为当前 Policy 的替身。

#### 6.4.2 SingleUseAuthorization 与待审批 Interaction

授权记录可以留存，只有消费时才验证：

1. authorization 未消费且未过期；
2. actor、Session、PreparedAction ID 与 Action hash 精确一致；
3. PreparedAction 哈希完整，目标、参数、工作区、机器范围和 Tool schema hash 仍与当前事实一致；
4. 当前 Policy 对该精确动作重新评估后仍允许该审批结果；
5. receipt 显示该动作尚未执行，且 ToolCall 不是 running、unknown、completed 或已被中断。

任一条件失败时，把该 Interaction 标记为 expired 或 invalidated，并显示“绑定的动作/目标/策略已变化，请重新准备并审批”。禁止把旧批准迁移到新参数或新目标。

#### 6.4.3 full_auto

full_auto 是用户选择的 Session 模式，不是绕过当前 Policy、Scope 或 ToolRuntime 的万能授权。恢复历史 Session 时保留此模式；每次 Tool 调用仍经过当前 Policy、当前 Scope、Tool schema、目标解析和 ToolRuntime。若当前 Policy 拒绝，full_auto 也不能执行。

### 6.5 中断和孤儿 Run 的恢复

本次现场失败证明“Run claim 成功后才做可能失败的初始化”会污染持久状态。按如下顺序改造 PersistentRunCoordinator.execute：

1. 在 claim 前读取历史、解析当前 RunSpec、校验模型、构建 RunContext，并完成所有纯内存兼容检查。
2. 再通过 claim_run_with_skill_snapshot 原子写入 Run、用户消息、Skill snapshot，并把 Session 置为 running。
3. claim 成功后，从 ActiveRunRegistry.register 开始直到 finish_run/Session 完成 CAS 的全部路径都放入同一个清理保护区。
4. 任意 BaseException 都必须将 Run 结算为 cancelled 或 interrupted，将未完成 ToolCall 结算为 interrupted；若 Adapter 已启动且副作用状态不确定，标记 unknown，不重试。
5. 清理后将 Session 恢复 open，revision 加一；异常继续向上转换为有稳定错误码的 SessionServiceError。

另外，在应用启动且开始接收 WebUI 消息前运行一次 recover_orphaned_runs：

- 找到数据库中 running/pending 但本进程没有 ActiveRunRegistry 所有者的 Run；
- 将 Run 标记 interrupted；
- 将无副作用的未完成 ToolCall 标记 interrupted；
- 将可能已经启动副作用但没有 authoritative receipt 的 ToolCall 标记 unknown；
- 使所属 Session 回到 open，保留全部记录并写明恢复原因。

这一步只在启动阶段执行，不能把当前进程真正运行的 Run 误判为孤儿。

### 6.6 错误合同与 WebUI

Gateway 不得把可预期异常折叠为“FleetOps run failed”。增加或复用以下稳定错误码：

| 情形 | 对外错误码 | 用户可见含义 |
| --- | --- | --- |
| 选中的模型已不存在 | session_model_unavailable | 此历史会话原模型已不可用，请选择当前可用模型 |
| 并发恢复/状态竞争 | stale_session_revision | 会话状态已更新，请刷新后重试 |
| 会话已有活动 Run | session_busy | 会话正在处理上一条请求 |
| 旧审批绑定失效 | approval_action_invalidated | 动作、目标、Tool 或策略已变化，需要重新准备并审批 |
| 孤儿 Run 已恢复 | run_recovered_interrupted | 上次执行未完成，未自动重放；现在可以继续对话 |
| 真正不可预期的内部故障 | run_failed，加 correlation ID | 本轮未完成；会话已恢复可继续状态 |

前端行为：

1. expired Session 显示“历史”标记，但可 attach、查看审批卡片、发送普通消息。
2. 首次发送触发服务端 reopen；成功后继续使用同一 Session ID。
3. pending Interaction 可点击审批；后端按需复核后再决定继续或提示重新准备。
4. 若 Run 被恢复为 interrupted，在时间线显示终态和安全原因，不将它表现为仍在执行。
5. 不在浏览器端复制 Policy、Tool schema 或目标哈希判断；浏览器只展示服务端事实。

## 7. 代码修改清单

### 7.1 后端

| 文件 | 修改 |
| --- | --- |
| fleetops/agents/fleetops/persistent_session_service.py | 用 resolve_execution_spec 替换 _spec(record) 的执行用途；expired 提交走 reopen；允许读出 pending Interaction；将可预期恢复/兼容失败转换为 SessionServiceError |
| fleetops/agents/fleetops/session_store.py | 将 reactivate_expired_session 合同替换为 reopen_expired_session；增加孤儿 Run 恢复所需的窄 Store 方法 |
| fleetops/infrastructure/session/sqlite.py | 重写恢复事务：不批量 revoke/expire/reset mode，不伪造 Scope revision；实现启动期孤儿 Run/ToolCall 原子结算 |
| fleetops/agents/fleetops/run_service.py | 先构建/校验上下文再 claim；claim 后所有路径进入 finally 式结算；杜绝 running Run 泄漏 |
| fleetops/agents/fleetops/permission.py | grant 匹配只比较真正的授权绑定，使用当前传入 Policy，不依赖 Session 创建时的运行时 metadata 或无关 config_revision |
| fleetops/tools/core/runtime.py 及 PreparedAction 复核入口 | 增加 SingleUseAuthorization/Interaction 的按需重新验证；绝不自动消费或重放 unknown 副作用 |
| fleetops/agents/fleetops/session_schemas.py | 补齐稳定错误码和安全消息 |
| fleetops/webui/ws_gateway.py | 传递已分类错误；仅未知异常映射为 run_failed，并记录服务器侧异常与 correlation ID |
| fleetops/bootstrap/application.py | 在开始接收请求前调用 orphan Run 恢复；保持启动幂等 |

### 7.2 前端

| 文件 | 修改 |
| --- | --- |
| webui/src/fleetops/useFleetOps.ts | expired attach 后正常发送同一 Session ID；收到恢复后的 session_updated 后更新 revision；展示分类错误并停止 loading |
| webui/src/FleetOpsApp.tsx | 历史标签不禁用 Composer；审批卡片由后端裁决是否可继续 |
| webui/src/components/ChatList.tsx | 保留“历史”标记，仅表示上一空闲周期结束，不表示只读 |
| webui/src/components/thread/StreamErrorNotice.tsx | 映射新增错误码为可行动说明 |

### 7.3 不需要修改的部分

1. Skill ZIP 宽容导入逻辑不因本阶段改动。
2. Skill 包结构、allowed-tools 的惰性元数据语义和脚本不执行边界不因本阶段改动。
3. 每个新 Run 的 Skill catalog snapshot 与 read_skill 的 Run snapshot 约束保持不变。
4. 不新增每-Skill Tool、动态 Tool schema 或浏览器权限判断。

## 8. 分批实施顺序

### 8.1-A：先消除运行时版本漂移与孤儿 Run

1. 实现 resolve_execution_spec，并使所有新 Run 使用它。
2. 调整 RunCoordinator 的 claim 前校验和 claim 后清理边界。
3. 加入应用启动期 orphan Run 恢复。
4. 修复 Gateway 分类错误。

验收：用 v11 Prompt/旧 Tool 列表构造持久 Session，在 v12/read_skill 运行时继续消息；Session ID 不变，Run 成功使用 v12/当前 Tool snapshot，不留下 running Run。

### 8.1-B：改为保留授权、按需复核

1. 将 expired reopen 事务改为只恢复活动状态。
2. 改造 grant 匹配条件，删除恢复即撤销和无关 config_revision 失效。
3. 接入 SingleUseAuthorization 与 Interaction 复核。
4. 保留 full_auto，并确认它仍经过当前 Policy/Scope/ToolRuntime。

验收：当前 Policy、Scope、Tool schema 和期限均未变化时，历史 grant/待审批卡可继续；任一受绑定事实改变时，只有该动作要求重新准备或审批。

### 8.1-C：WebUI 与历史事实展示

1. 历史 Session attach、发送、审批与错误文案联调。
2. 展示被恢复的 interrupted/unknown Run。
3. 更新 SessionInfo，区分创建 metadata 与本 Run 实际快照。

验收：浏览器刷新、WebUI 进程重启、服务重启后，历史对话可继续；用户不会看到虚假的 running 状态或笼统失败。

### 8.1-D：迁移现有异常状态与回归

1. 用启动期 orphan Run 恢复处理当前现场遗留的 running Run，不手工删除历史。
2. 跑完 Python、WebUI、构建、lint、import 边界和数据库迁移回归。
3. 将本开发指南与 Phase 8.1 第 11.3 交叉链接；若实现完成，再把旧“恢复即撤权”的条款标记为已废止。

## 9. 必须新增的测试

### 9.1 历史与运行时兼容

1. 旧 Session 的 Prompt 版本不同、Tool 列表缺少 read_skill：续聊成功，同一 Session ID，新 Run snapshot 使用当前版本。
2. 当前静态 Tool 新增、删除或 Tool schema hash 变化：历史对话仍可发消息，旧 ToolCall 不重放。
3. Session 未过期但服务升级重启：下一条消息同样使用当前 RunSpec，证明修复不依赖 expired 状态。
4. 原模型已移除：不创建 Run/用户消息，返回 session_model_unavailable，Session 保持 open。
5. Context 初始化故意抛错：不存在遗留 running Run；Run 与 Session 都有可恢复终态。

### 9.2 授权与审批

1. Session 过期但 Policy、Scope、Tool schema、目标和期限未变：grant 可以再次匹配。
2. Scope revision 变化：grant 不匹配，要求审批。
3. Policy 或 Tool schema hash 变化：grant 不匹配；旧 authorization/审批卡失效并要求重新准备。
4. 旧 authorization 已过期、已消费、Action hash 不同、目标事实不同：不得消费。
5. full_auto 跨历史恢复保持模式，但当前 Policy deny 时仍拒绝。
6. running/unknown 副作用 ToolCall 在恢复后永不自动重放。

### 9.3 WebUI、启动恢复与 Skill

1. expired Session 在侧栏显示“历史”，输入框可用，发送后保持同一 ID。
2. orphan Run 恢复后 UI 显示 interrupted/unknown，而不是无限 loading。
3. Gateway 为模型不可用、审批失效、状态冲突输出对应错误码。
4. 导入和启用新的 ZIP Skill 后，旧 Session 仍可继续；新 Run 拥有新的 Skill catalog snapshot。
5. read_skill 只能读取当前 Run snapshot 中的正文/reference；导入 Skill 不改变静态 ToolRegistry。

## 10. 完成定义

以下全部通过才可标记 Phase 8.1.1 完成：

- [x] 历史 Session 使用同一 ID 继续对话，不因 Prompt/Tool/Policy/Skill 演进而发生运行时版本不匹配。
- [x] 每个新 Run 使用当前运行时并保存自己的不可变 Run snapshot。
- [x] 旧 Session 的历史和审计事实不被改写、删除或自动重放。
- [x] Session 恢复不再无条件撤销 grant、authorization、Interaction 或 full_auto。
- [x] grant、authorization 与待审批卡仅在真实复用时按当前绑定事实复核。
- [x] Scope revision 只在范围真实变化时增加。
- [x] 新增 Skill ZIP 不要求新增 Tool；read_skill 是唯一固定的渐进读取入口。
- [x] claim 后任意异常不会留下 running Run 或永久 busy Session。
- [x] 启动期可恢复旧进程遗留的孤儿 Run，未知副作用明确标记且不重放。
- [x] Python 单元/集成测试、WebUI 测试、构建、lint、import 边界、数据库迁移和 git diff --check 全部通过。

完成记录（2026-08-22）：上述连续性、当前 Runtime 重解析、Run snapshot、孤儿 Run 恢复和取消收口均已在 Session/Run/WebUI 回归中验证，Phase 8.1.1 状态为“已完成”。

## 11. 参考实现索引

- OpenCode：packages/core/src/session.ts
- OpenCode：packages/core/src/session/context-epoch.ts
- OpenCode：packages/core/src/system-context/index.ts
- OpenCode：packages/core/src/skill/guidance.ts
- OpenCode：packages/core/src/tool/skill.ts
- OpenCode：packages/opencode/src/skill/index.ts
- FleetOps：fleetops/agents/fleetops/run_service.py
- FleetOps：fleetops/agents/fleetops/persistent_session_service.py
- FleetOps：fleetops/agents/fleetops/permission.py
- FleetOps：fleetops/infrastructure/session/sqlite.py
- FleetOps：fleetops/tools/builtin/read_skill.py
