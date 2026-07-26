# FleetOps Phase 3 受控执行闭环实施指南

> 文档状态：待实施的唯一 Phase 3 基线  
> 更新时间：2026-07-26  
> 上位约束：[FLEETOPS_PRODUCT_BLUEPRINT.md](../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)  
> Runtime 基线：[AGENT_RUNTIME_ARCHITECTURE.md](../AGENT_RUNTIME_ARCHITECTURE.md)  
> 已完成能力：[DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md](DYNAMIC_COMMAND_CAPABILITY_IMPLEMENTATION_GUIDE.md)、[SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md](SESSION_APPLICATION_SERVICE_IMPLEMENTATION_GUIDE.md)

## 1. 阶段目标

Phase 3 要让 FleetOps 第一次安全地完成真实写操作，但不能因此退化成“模型选择一个预制重启按钮”。本阶段的产品验收场景是：

> 用户要求重启测试环境中的某个服务。LLM 自主调查该服务实际运行方式，选择合适操作方法，生成具体写命令和验证方案。FleetOps 检查命令是否在允许范围内，把全部写命令冻结成可读计划，请用户一次性审批；批准后严格执行同一份计划，先 canary、再继续后续目标，并完成恢复验证、证据保存和审计。

这里的“服务重启”只是第一个受控写场景，不是一个专用 Tool，也不是代码中的固定实现。系统不得假设目标一定使用 systemd，不得在代码中维护 `service_id → systemctl restart ...` 映射。

## 2. 产品经理可以期待的表现

用户输入类似：

> 请重启测试环境的订单服务，先处理一个节点，确认恢复后再继续。

系统应表现为：

1. LLM 查询可信环境和服务拓扑，并用只读命令判断它实际由 systemd、Docker、Supervisor 或其他机制管理。
2. 如果事实不足，LLM 继续生成只读调查命令；这些调查不需要因为未来可能写入而提前冻结。
3. LLM 形成一份包含真实命令的操作计划，而不是只提交“重启订单服务”这句抽象意图。
4. FleetOps 展示目标、canary、每一步写命令、工作目录、风险、预计影响、验证标准和停止条件。
5. 用户批准的对象是这份精确计划。批准后，系统不能让模型临时替换命令或增加另一条写命令。
6. 系统先执行 canary，验证通过后再执行其余节点；失败或状态不明时立即停止后续写入。
7. 最终报告清楚说明：执行了什么、哪些目标成功、哪些失败或未知、验证结果、证据位置，以及是否需要人工介入。

Phase 3 的核心效果是“模型有解决问题的自由，系统有控制风险的能力”。

## 3. 不可违背的分工

### 3.1 LLM 负责什么

- 理解用户最终目标，而不是只匹配业务关键词。
- 调查环境和前序执行结果，判断信息是否足够。
- 选择实际可用的操作方式。
- 生成具体调查命令、写命令和验证命令。
- 说明每条命令的目的、预期影响和成功标准。
- 在收到拒绝、失败或新证据后调整方案。

### 3.2 FleetOps 负责什么

- 决定模型能看到哪些环境、目标和通用能力。
- 绑定用户身份、环境、Inventory 目标、权限和执行身份。
- 把命令解析成可分析结构，识别路径、外部目录、命令链和风险特征。
- 根据 Policy 作出 `ALLOW / REQUIRE_APPROVAL / DENY` 决定。
- 冻结全部写命令、计算计划哈希并展示给用户。
- 验证审批、执行完全相同的计划，保存 Evidence 和 Audit。
- 在 canary、验证失败、超时或结果未知时停止后续写操作。

### 3.3 明确禁止什么

- `RestartServiceTool`、`DeleteFileTool`、`EditConfigTool` 等按业务动作枚举的 Tool。
- Handler 内部根据 `service_id` 拼接或选择固定重启命令。
- Agent、Node、Workflow 或 ToolRuntime 按服务管理器、业务动作或具体 Tool 名称写 `if/else`。
- 审批只展示“将重启服务”，实际命令在批准后才生成。
- 批准后再次调用 LLM 生成或改写写命令。
- 因为当前只验收重启，就把通用 Shell 能力永久限制为重启按钮。

确定性代码可以识别和限制风险，但不能替模型决定业务实现。Policy 中声明“测试环境、这些目标、这些命令结构和这些副作用可以申请审批”属于治理；代码中声明“订单服务只能执行这条 systemctl 命令”属于越权替代模型规划。

## 4. 已确定的路线选择

### 4.1 调查与执行采用混合模式

Phase 3 固定采用以下模式：

- **只读调查动态进行。** LLM 可以根据每次回执继续生成新的只读命令，直到证据足够、预算耗尽或无法继续。
- **写命令提前冻结。** 所有可能产生外部副作用的命令必须在审批前完整生成并进入 ActionPlan。
- **批准后原样执行。** 执行器只读取冻结计划，不重新询问 LLM 应执行什么。
- **写计划变化重新审批。** 命令文本、目标、工作目录、顺序、超时或写入范围任一变化，都生成新计划和新哈希。
- **只读补充不扩大授权。** 执行期间可以继续进行受控只读观察；观察若表明需要新增或修改写命令，必须停止并重新审批。

这兼顾了 Agent 的适应性和用户对写操作的知情控制。

### 4.2 Tool 按通用能力面拆分

Phase 3 在现有只读动态命令 Tool 之外增加一个通用的受控 Shell 执行面，例如：

```text
linux_execute_controlled_commands
```

名称可以按仓库现有规范调整，但它的输入是模型生成的受控命令计划，内部不得包含某个业务动作的固定实现。

未来能力按协议和信任边界复用：

| 场景 | 推荐能力面 | 不推荐做法 |
|---|---|---|
| Linux 服务、文件、配置、部署命令 | 通用受控 Shell | 每种动作一个 Tool |
| 数据库读取与写入 | 通用受控 SQL，使用数据库事务和权限模型 | 每张表、每个写动作一个 Tool |
| 云平台或业务系统操作 | 通用受控 HTTP/API 或正式 SDK Adapter | 每个 API 动作一个 Tool |
| 确定性资产信息、算术等 | 独立确定性 Tool | 强迫 LLM 用 Shell 模拟基础能力 |

不同协议可以有不同 Tool，是因为解析、权限、事务和审计边界不同，而不是因为业务动词不同。

## 5. 现代 Agent 产品经验

Phase 3 采用 OpenCode 一类现代编码 Agent 已验证的基本模式：模型生成命令文本，框架在真正启动进程前解析命令、提取权限范围并执行 `allow / ask / deny` 决策。

本指南参考并固定到 OpenCode 提交 `7534d23551f665e65080809975b4ca5c7d63807b`：

- [Shell Tool](https://github.com/anomalyco/opencode/blob/7534d23551f665e65080809975b4ca5c7d63807b/packages/opencode/src/tool/shell.ts)：接收模型生成的命令，在执行前解析 Bash/PowerShell 并申请权限。
- [Permission Service](https://github.com/anomalyco/opencode/blob/7534d23551f665e65080809975b4ca5c7d63807b/packages/opencode/src/permission/index.ts)：使用规则与请求 ID 管理 `allow / ask / deny`。
- [Permission Schema](https://github.com/anomalyco/opencode/blob/7534d23551f665e65080809975b4ca5c7d63807b/packages/schema/src/v1/permission.ts)：以类型化合同表达审批响应。
- [Permission Tests](https://github.com/anomalyco/opencode/blob/7534d23551f665e65080809975b4ca5c7d63807b/packages/opencode/test/permission/next.test.ts)：验证规则优先级和审批行为。

FleetOps 借鉴其“模型产生命令、框架治理命令”的分工，但远程运维写操作更严格：

- 审批绑定完整 ActionPlan，而不只是一次即时命令请求。
- 不提供会话级永久允许写操作的 `always` 选项。
- 写命令必须冻结并按哈希校验。
- 批量目标先 canary，再按确定性条件继续。
- 状态未知的写动作不自动重放。
- 写前、写后和验证 Evidence 必须进入强制 Audit。

## 6. LLM 生成什么形式的 Shell 命令

### 6.1 对模型的合同

模型为每个命令步骤提交：

```text
target_ids
shell_dialect
command_text
working_directory
timeout_seconds
declared_effect
purpose
expected_result
```

其中 `command_text` 是具体、可展示、可哈希的 Shell 命令。LLM 可以根据环境生成例如 systemd、Docker、Supervisor 或其他真实可用方式；FleetOps 不预置哪一种才是正确答案。

模型提交的 `declared_effect` 只帮助解释，不能作为安全事实。框架必须根据解析结果和 Policy 独立判断风险。

### 6.2 为什么写操作使用命令文本

Phase 2 的只读调查已经使用结构化 `argv`，这条路径继续保留。受控写操作采用“命令文本 + Shell 方言 + 解析后的规范结构”，原因是现代运维动作经常需要标准 Shell 组合语义，例如管道、条件连接和受控重定向。只允许一个程序加参数会迫使团队不断增加专用 Tool，最终再次走向业务按钮化。

“允许模型生成命令文本”不等于“直接执行任意字符串”。命令文本进入系统后必须经历：

```text
模型生成 command_text
→ 按目标 Shell 方言解析为 AST
→ 规范化并提取命令段、参数、路径、重定向和外部作用域
→ 风险与目标 Policy 判定
→ 形成精确 ActionPlan
→ 用户审批
→ 执行前重新解析、重新计算哈希和重新校验
→ 受限身份执行
```

### 6.3 Phase 3 的初始语法范围

为了让第一阶段可验证，Phase 3 可以先支持现代运维最常用、且能稳定解析的语法：

- 普通命令和显式参数。
- 标准引号和转义。
- 有限管道和 `&&` 条件链。
- Policy 明确允许的重定向。
- 显式工作目录和超时。

以下难以静态确定实际效果的结构在 Phase 3 先拒绝，而不是为它们开发专用业务 Tool：

- `eval`、动态 `source` 和运行时拼接可执行代码。
- 写命令中的命令替换、进程替换、heredoc 和内联脚本。
- 后台执行、脱离会话的进程和无法观察完成状态的任务。
- 无法在执行前确定目标集合的通配展开。
- 绕过受控工作目录、路径范围、网络范围或远端执行入口的嵌套 Shell。

这是一套可演进的 Shell 语法 Policy，不是服务重启实现。后续若真实场景需要，可在解析、隔离和测试充分后扩展语法，而无需新增业务动作 Tool。

### 6.4 解析失败的产品语义

无法完整解析、存在多义性或超出当前语法范围时，系统必须：

1. 不执行；
2. 返回结构化拒绝原因；
3. 将结果写回历史；
4. 允许 LLM 在预算内生成语义等价但更明确的命令；
5. 若新命令属于写操作，按新计划重新审批。

## 7. 端到端流程

```mermaid
flowchart TD
    U["用户提出测试环境操作目标"] --> R["LLM 理解目标"]
    R --> I["查询 Inventory 与环境背景"]
    I --> Q["LLM 动态生成只读调查命令"]
    Q --> E["ToolRuntime 受控执行并返回 Evidence"]
    E --> J{"证据是否足够"}
    J -->|"否"| Q
    J -->|"是"| P["LLM 生成精确写命令与验证方案"]
    P --> V["解析 AST · 计算范围 · Policy 校验"]
    V -->|"拒绝"| R
    V -->|"需要审批"| F["冻结 ActionPlan · 哈希 · TTL"]
    F --> A["向用户展示全部写命令并等待批准"]
    A -->|"拒绝/过期"| Z["结束，不执行"]
    A -->|"批准"| X["新 Run 校验 Authorization 和计划哈希"]
    X --> C["执行 canary"]
    C --> H{"验证是否通过"}
    H -->|"失败或未知"| S["停止后续写入 · 事故报告"]
    H -->|"通过"| B["串行或小批次执行剩余目标"]
    B --> K["恢复验证 · Evidence · Audit"]
    K --> O["向用户报告结果"]
```

调查、规划、审批和执行都复用现有 SessionService、FleetOpsAgent、InvokeToolNode 和 ToolRuntime，不建立第二个 Agent 或另一套隐藏执行循环。

## 8. ActionPlan：用户批准的真实对象

### 8.1 必须包含的内容

ActionPlan 至少包含：

- `plan_id`、`plan_version`、`created_at`、`expires_at`。
- 用户目标和模型给出的简明方案说明。
- `actor_id`、`session_id`、`environment_id`。
- Inventory 与 Policy 快照版本。
- 精确目标 ID、服务/资源标识和 canary 分组。
- 每一步的 Shell 方言、完整命令文本、规范结构、工作目录、顺序和超时。
- 每一步的风险、预期副作用、路径/网络/目标范围。
- 写前检查、成功标准、恢复验证和停止条件。
- Tool、Schema、命令解析器、Executor 和 Policy 版本。
- 规范化后的 `action_plan_hash`。

审批页面或 CLI 必须展示实际命令。只展示自然语言摘要不构成有效审批。

### 8.2 规范化与哈希

哈希输入必须使用稳定序列化，至少覆盖：

```text
environment + actor scope + targets + exact command text
+ parsed command structure + working directories + order + timeouts
+ canary/batch plan + verification + stop conditions
+ tool/schema/parser/executor/policy versions + expiry
```

展示给用户的命令、哈希中的命令和实际执行的命令必须来自同一不可变计划对象，禁止维护三份可漂移副本。

以下任一变化都使旧审批失效：

- 命令文本或解析结果变化。
- 目标、环境、工作目录、执行顺序或超时变化。
- canary、批次、验证方式或停止条件变化。
- Inventory、Policy、Tool、解析器或 Executor 版本不兼容。
- Actor、Session revision、TTL 或计划哈希不匹配。

### 8.3 只读命令与计划的关系

ActionPlan 必须冻结所有写命令。只读命令分为两类：

- 影响是否继续批次的最低验证条件，应将验证目标和判定标准固定在计划中。
- 为解释异常而追加的只读调查，可以由 LLM 动态生成，不扩大写授权。

动态只读调查一旦发现需要改变写步骤，当前计划立即停止，进入重新规划和审批。

## 9. 审批、授权与恢复执行

### 9.1 两个 Run

审批不应让一次 Tool 调用长期挂起：

- **Run A：** 调查、生成计划、完成 Policy 检查，保存待审批 ActionPlan，以 `awaiting_approval` 结束当前 turn。
- **用户操作：** 通过类型化入口批准或拒绝指定 `plan_id + hash`。
- **Run B：** 批准后由 SessionService 创建新 Run，读取已冻结计划和单次 Authorization，执行确定性恢复路径。

批准后不得再次让 LLM决定写命令。LLM 只可用于结果解释、动态只读调查或事故总结。

Phase 3 为此增加受信任的 `AWAIT_APPROVAL` Directive。它只能由 ToolRuntime/Handler 在命令解析和 Policy 检查后产生，Payload 至少包含 `plan_id`、`action_plan_hash`、过期时间和可展示计划引用。模型参数不能自行声明 Directive；可能返回 `AWAIT_APPROVAL` 的调用必须独占本次 Tool Call 批次，避免同批其他写动作先产生副作用。

批准后的新 Run 不伪造一次新的模型 Tool Call，也不直接调用 SSH。SessionService 将已冻结 ActionPlan 和一次性 Authorization 转换为受信任的恢复执行请求，再次通过 ToolRuntime 的可见性、版本、Policy、Audit 和 Executor 门禁。这样既不重新生成命令，也不建立旁路执行器。

### 9.2 Approval 与 Authorization

- **Approval** 表示某个 Actor 在有效期内批准某个精确计划。
- **Authorization** 是执行时使用的一次性能力，绑定计划哈希、环境、Actor、Session revision、有效期和最大使用次数。

Authorization 必须在开始写操作前原子消费。重复点击、重复消息、并发恢复或旧 revision 都不能触发第二次写入。

Phase 3 不提供“本次会话永久允许所有类似写操作”。每份新写计划都要单独审批。

### 9.3 执行前最终门禁

即使已经批准，执行前仍必须重新检查：

- ActionPlan 哈希和不可变内容一致。
- Approval 与 Authorization 未过期且 Actor 匹配。
- 当前环境和目标仍在 Inventory 中，Policy 版本兼容。
- 命令仍能由同一解析器得到相同规范结构。
- 受限执行身份、host key、工作目录和目标范围有效。
- 写前 Audit 已持久化成功。

任何检查失败都 fail closed，不自动重新规划或替换命令。

## 10. Policy：限制范围，而不是替模型写方案

Phase 3 Policy 采用 `ALLOW / REQUIRE_APPROVAL / DENY` 三态：

- `ALLOW`：本阶段主要用于低风险只读调查。
- `REQUIRE_APPROVAL`：测试环境内、目标和命令结构合法的写计划。
- `DENY`：生产环境写入、非法目标、越权路径、提权、脱离治理、无法解析或超出 Phase 3 风险范围的操作。

Policy 应以声明式规则和执行环境能力限制以下维度：

- Actor 和角色。
- 环境与可信目标 ID。
- 执行身份及其 OS/容器权限。
- Shell 方言和允许的语法结构。
- 命令 pattern、路径、工作目录、网络和外部目录范围。
- 副作用等级、最大目标数、并发和超时。
- 是否必须审批、canary 和人工接管。

Phase 3 可以通过策略配置把可申请审批的写入收窄为“测试环境获准服务的生命周期重启”，并由受限远端身份形成第二道强边界。这不等于在 Handler 中写死具体命令：LLM 仍根据环境选择命令，Policy 只判断该命令是否落在允许范围内。

Prompt、Tool Description 和模型自报风险只是第一层引导，不是安全边界。命令黑名单也不是完整安全证明；生产化必须依赖解析、最小权限、隔离、目标解析、审批和审计的组合。

## 11. Canary、批次与验证

### 11.1 执行顺序

- 默认选择一个有代表性的非关键节点作为 canary；选择规则和结果写入计划。
- 写操作默认串行。确需小批次时，批次和最大并发在计划中冻结。
- canary 的命令成功且恢复验证通过，才允许继续下一批。
- 每批结束后重复最低恢复验证。

### 11.2 命令成功不等于目标达成

必须区分：

- 远端传输是否成功。
- 进程是否启动、是否取得 exit status。
- 写命令是否返回成功。
- 服务或资源是否达到预期状态。
- 用户业务目标是否恢复。

例如命令退出码为 0，但端口未监听或健康检查失败，整体仍不能报告成功。

### 11.3 停止条件

出现以下任一情况，停止尚未开始的写步骤：

- Policy、授权或计划一致性检查失败。
- canary 写入失败、验证失败或结果未知。
- 目标身份、host key、Inventory 或环境发生不兼容变化。
- 超时、连接中断或无法判断命令是否已生效。
- 强制 Audit/Evidence 写入失败。
- 用户取消或执行预算耗尽。

停止后可以继续进行受控只读调查，但不能自动补发、回滚或更换写命令。

## 12. 失败、unknown 与不自动重放

每个写步骤至少记录两个独立维度：

```text
dispatch_status = not_started | started | acknowledged | unknown
effect_status   = not_observed | succeeded | failed | unknown
```

网络在下发后中断、控制端崩溃、超时但远端可能继续运行等情况，都可能使结果成为 `unknown`。unknown 不是 failed，也不是可以重试的普通错误。

一旦结果 unknown：

1. 停止后续写操作。
2. 标记该 Authorization 已消费，不自动重放。
3. 只用只读命令调查远端事实。
4. 清楚告知用户“命令是否生效尚不能确定”。
5. 若仍需新的写操作，基于最新事实生成新计划并重新审批。

只有明确证明“命令从未开始”，且动作本身满足严格幂等合同，未来才可以考虑受控重试；这不是 Phase 3 默认行为。

## 13. Evidence、Audit 与事故报告

### 13.1 必须保存的证据

- 规划前的 Inventory、环境背景和关键调查结果。
- 原始模型 Tool Call、命令文本、规范结构和 Policy 判定。
- 展示给用户的 ActionPlan、计划哈希、审批人和审批时间。
- Authorization 消费和执行开始记录。
- 每一步 stdout、stderr、exit status、时间、目标和截断信息。
- canary、批次、写后观察和恢复验证结果。
- 停止原因、unknown 判断和最终用户报告。

所有远端输出仍是不可信数据，进入 State 或模型上下文前必须脱敏和有界投影；完整受控结果保存为 Evidence 引用。

### 13.2 Audit 失败边界

- 写前授权或开始 Audit 未成功持久化：不得开始写操作。
- 写后 Audit 失败：运行标为需要人工核对，不得伪装为完整成功。
- Trace、CLI 输出或普通事件开关不能关闭强制写操作 Audit。

### 13.3 LLM 事故总结

失败或 unknown 后，可以让 LLM 根据已经保存的事实生成面向用户的异常报告，但该调用：

- 不暴露任何写 Tool。
- 不允许改变执行状态、Approval 或 Authorization。
- 不把推测写成事实。
- LLM 调用失败时使用确定性模板降级，不能影响已完成的安全收口。

报告至少说明已执行步骤、未执行步骤、当前可确认事实、未知项、停止原因和建议人工检查方向。

## 14. CLI / UI 展示合同

审批界面必须让非技术用户既能看懂目标，也能核对真实操作：

```text
目标：重启测试环境订单服务
范围：3 个节点；canary = test-node-01
预计影响：canary 短暂不可用，验证通过后逐节点继续

计划执行：
1. test-node-01
   命令：docker compose restart order-service
   工作目录：/srv/order
   超时：60 秒
2. 验证：容器状态、健康检查、业务端口
3. 验证通过后，对 test-node-02、test-node-03 执行同一批次策略

停止条件：任一步失败、验证失败或状态未知
计划有效期：10 分钟
[批准此精确计划] [拒绝]
```

示例命令只说明展示形式，不是系统预置实现。真实命令必须来自当次 LLM 调查和规划。

执行期间至少展示：当前阶段、当前目标、已完成/总数、canary 验证结果、是否停止、Evidence/Audit 关联 ID。UI 只消费类型化产品事件，不复制审批或执行逻辑。

## 15. 领域对象与职责边界

Phase 3 应增加或完善以下稳定对象，而不是增加业务动作类：

| 对象 | 职责 |
|---|---|
| `CommandIntent` | 保存模型生成的未受信命令文本和解释 |
| `ParsedCommand` | 保存解析后的规范结构、命令段和作用范围 |
| `ActionPlan` | 冻结全部写步骤、目标、验证、版本、TTL 和哈希 |
| `ApprovalRecord` | 记录 Actor 对精确计划的批准或拒绝 |
| `ExecutionAuthorization` | 一次性授权执行某个计划哈希 |
| `ExecutionStepResult` | 区分下发状态、效果状态和 Evidence |
| `VerificationResult` | 表达确定性成功标准和观察结果 |
| `IncidentFacts` | 为用户报告提供不可变事实，不包含模型猜测 |

建议的代码所有权按通用能力划分：

```text
tools/builtin/linux_execute_controlled_commands.py   # 模型可见的通用受控 Shell 入口
application/services/action_plan_service.py         # 规范化、冻结和哈希
application/services/approval_service.py            # Approval / Authorization
application/services/controlled_execution_service.py# canary、批次和停止语义
application/services/command_policy_service.py       # 解析结果与声明式策略判定
infrastructure/shell/                                # Bash/PowerShell 解析 Adapter
infrastructure/remote_access/                        # 受限远程执行
```

最终路径可根据仓库现状调整，但不得出现 `fleetops_restart_service.py` 之类专用业务动作入口。通用 Tool Handler 不内嵌第二个 LLM，也不自己维护 Session 或 Workflow。

## 16. 分步实施顺序

### Phase 3A：通用命令计划与审批合同

- 建立 CommandIntent、ParsedCommand、ActionPlan、Approval 和 Authorization。
- 接入 Shell 解析与规范化，保证展示、哈希和执行使用同一计划。
- 在 CLI 展示完整命令并支持类型化批准/拒绝。
- 验证重复、过期、篡改和 revision 冲突不会执行。

### Phase 3B：单节点真实写闭环

- 增加通用受控 Shell Tool 和唯一 ToolRuntime 执行路径。
- 让真实 LLM 调查测试服务实际管理方式并生成命令。
- 完成单节点写前 Audit、执行、写后观察和恢复验证。
- 覆盖 systemd、Docker 或 Supervisor 中至少两种不同实现，证明没有写死重启方式。

### Phase 3C：Canary 与批次

- 冻结 canary、批次、顺序、停止条件和验证标准。
- canary 验证失败或 unknown 时阻止后续写入。
- 验证一个计划一次审批、一个 Authorization 一次消费。

### Phase 3D：异常收口和产品反馈

- 完成 unknown、不自动重放、只读调查和重新审批路径。
- 增加 LLM 只读事故总结与确定性降级报告。
- 完成 CLI/ProductEvent、Evidence 和 Audit 关联展示。

每个子阶段都必须在真实场景通过后再扩展，不能以“先多做几个业务 Tool”代替底层通用能力验证。

## 17. 测试与验收矩阵

### 17.1 模型自由度

- 相同用户目标在 systemd、Docker、Supervisor 等不同环境中，LLM 能基于调查结果生成不同且合适的命令。
- 代码仓库不存在服务名称到固定命令的映射。
- Agent、Workflow、Runtime 和 Handler 不按业务动作或服务管理器名称分支。
- 模型在命令被语法策略拒绝后，可以生成更明确的等价方案。

### 17.2 安全治理

- 非 Inventory 目标、生产环境写入、提权、越权路径和不可解析命令被拒绝。
- Shell AST 提取的命令、路径和范围与实际执行一致。
- 展示命令、计划哈希命令和 Executor 收到的命令逐字一致。
- 改变一个字符、目标、目录、顺序、超时或版本都会使旧审批失效。
- 用户拒绝、审批过期、Actor 不一致、旧 revision 和重复提交均不执行。

### 17.3 混合模式

- 只读调查可以在同一任务内根据回执多轮追加。
- 已批准计划执行期间可以追加只读观察，但不能静默追加写命令。
- 新证据导致写方案变化时，旧计划停止并生成新审批。

### 17.4 执行可靠性

- 单节点成功后恢复验证通过，结果和 Evidence 完整。
- canary 失败、验证失败或 unknown 时，后续目标的实际写调用次数为零。
- 并发批准、重复点击和消息重放只消费一次 Authorization。
- 控制端在下发边界中断时标记 unknown，不自动重放。
- Audit 写前失败时远端实际调用次数为零。

### 17.5 回归

- Phase 2 的环境背景、动态只读命令、计算器、用户追问和 Session CAS 不退化。
- 所有模型 Tool 仍经过同一 InvokeToolNode 和 ToolRuntime。
- Tool Call/Result、Evidence、Budget、取消和 RuntimeEvent 合同保持一致。

真实端到端验收不能只使用 Fake LLM。至少用一个真实模型和两个部署方式不同的测试目标证明模型确实调查并生成了不同命令。

## 18. Phase 3 完成定义

全部满足以下条件才算完成：

1. 用户可提交测试环境服务重启目标，LLM 会先调查实际环境再决定操作方式。
2. 系统使用通用受控 Shell Tool，不存在专用服务重启 Tool 或固定命令映射。
3. 只读调查可动态继续；所有写命令在审批前完整生成并冻结。
4. 用户能看到并批准精确命令、目标、风险、canary、验证和停止条件。
5. 批准后只执行哈希绑定的原计划，任何写计划变化都重新审批。
6. 至少两种不同服务管理方式通过真实模型闭环，证明实现没有写死。
7. 非法目标、越权命令、生产写入、模糊语法和审批篡改被确定性拒绝。
8. canary 通过后才继续；失败、验证失败或 unknown 时停止后续写入。
9. Approval、一次性 Authorization、Session revision 和重复提交共同防止重复执行。
10. 写前、写后、验证、Evidence 和 Audit 完整关联；Audit 失败遵守 fail-closed 边界。
11. unknown 写操作不自动重放，新增写入必须重新规划和审批。
12. Phase 2.5 已有只读能力、Session 和统一 ToolRuntime 全部回归通过。

## 19. 本阶段非目标

- 生产环境写操作。
- 无审批的全自动修复。
- 会话级永久允许所有写命令。
- 持久化跨进程审批恢复和长期任务调度。
- 完整 Bash/PowerShell 全语法支持。
- 自动回滚或对 unknown 动作自动补偿。
- 一次接入 SQL、Kubernetes、云平台和所有配置编辑能力。

这些是阶段范围，不是架构上的永久禁止。未来扩展应继续复用“模型生成具体操作 + 协议级通用 Tool + 声明式 Policy + 冻结审批”的路线。

## 20. 防偏航评审清单

后续设计或代码评审必须逐项回答：

- 这个 Tool 是新的协议/数据源/信任边界，还是把一个业务动作包装成按钮？
- 具体命令由 LLM 根据真实环境生成，还是由 Handler/映射表预先决定？
- 框架代码是在限制环境、身份、目标、权限、风险和范围，还是在替模型选择实现？
- 用户批准前是否看到了全部真实写命令？
- 批准后是否可能生成、修改或追加写命令？
- 计划变化是否一定导致新哈希和新审批？
- 是否通过不同环境产生不同命令的真实模型测试证明没有写死？
- 是否复用了现有 ToolRuntime、Session、Evidence、Audit 和远程执行边界？

任一问题无法给出明确答案时，不应进入实现。FleetOps 的核心竞争力不是预制动作数量，而是让 LLM 在可验证、可审批、可审计的边界内保持解决真实问题的自由。
