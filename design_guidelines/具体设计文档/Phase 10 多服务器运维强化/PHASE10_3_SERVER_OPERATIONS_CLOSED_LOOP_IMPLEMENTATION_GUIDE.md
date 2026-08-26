# Phase 10.3：服务器运维闭环实施方案

- 状态：待评审，未授权实现或接入生产服务器
- 日期：2026-08-26
- 前置：Phase 10.1 的受管主机、主机密钥、Project/Session 范围和多机只读闭环，以及 Phase 10.2 的统一 Tool Runtime、PreparedAction、Verification、Artifact 和 Audit 均已通过阶段验收
- 上位基线：[Phase 10 总体闭环实施方案](PHASE10_OVERALL_CLOSED_LOOP_IMPLEMENTATION_PLAN.md)
- 本文定位：在只读调查能力之上，新增受控的远程资源增、删、改能力，形成“发现问题到验证、观察、补偿和审计”的服务器运维闭环

## 1. 结论

下一步不应新增一个接受任意远程 shell 字符串的 `linux_execute_write_commands` Tool。那会把模型输出直接变成远程执行权限，无法可靠地展示影响、限定资源、生成可验证的回滚方案，现有只读边界也会失效。

10.3 采用**声明式资源 Tool + 冻结 ChangeSet + 人工审批 + 逐机执行 + 独立验证 + 观察/补偿 + 审计回放**的单一路线。读取、诊断和目标状态由模型辅助；权限判断、变更编译、审批绑定、执行顺序、结果判定和完成门禁仍由 FleetOps Runtime 负责。

这里的“冻结”不是锁定服务器，也不是禁止用户再改计划。它是指预检结束后，将本次变更的目标主机、资源、操作、当前基线摘要、目标状态、policy/scope/主机身份 revision、验证和补偿方案写成不可变的 `ChangeSet`，并计算 `action_hash`。用户批准的是这一个精确版本；任意字段变化或审批过期都会使它失效，必须重新预检、生成新的 hash 并重新审批。因此执行器不能在批准后悄悄扩大目标、替换文件内容或改用另一条命令。

首发必须实现下列五类远程资源的完整 CRUD 语义，并沿用已完成的只读调查作为 Read：

| 资源 Tool | Create | Update | Delete | 主要运维用途 |
| --- | --- | --- | --- | --- |
| `remote_file_apply` | 创建受管配置文件 | 基于内容摘要原子替换，并可调整允许的元数据 | 删除并保留可恢复前像 | 配置修复、发布配置 |
| `remote_service_apply` | 创建 FleetOps 受管的 systemd unit 或首次纳管 | 更新 unit/受管配置与期望状态 | 停用并删除受管 unit | 启停、重载、变更服务配置 |
| `remote_package_apply` | 安装声明的软件包 | 升级或变更到允许版本 | 卸载声明的软件包 | 补丁、依赖修复 |
| `remote_account_apply` | 创建受管本地账户 | 变更允许的组、shell、锁定状态或 SSH key 引用 | 删除受管账户 | 受控运维账户生命周期 |
| `remote_schedule_apply` | 创建 FleetOps 受管 systemd timer | 更新 unit、频率或启用状态 | 停用并删除受管 timer | 定时维护和巡检 |

这里的“完整”不表示所有操作都可自动回滚。每个操作都必须在变更计划中明确标记 `rollback_supported`；软件包升级、账户主目录删除等不可逆或高不确定性行为不能被标成可回滚，也不能因发生失败而被静默重试。

10.3 新增的模型可见远程 Tool 固定为 **7 个**：`remote_resource_inspect`、`remote_file_read` 和上表的 5 个写 Tool。加上已经存在的 `linux_execute_readonly_commands`，首发远程 Tool 总数为 **8 个**。`ChangeSet`、`RemoteWritePolicy`、审批、reconcile、验证和补偿是 Runtime/API 能力，不另做模型可调用 Tool；尤其不新增通用远程写 Shell。

## 2. 目标、范围与非目标

### 2.1 闭环目标

一次可完成的服务器运维任务必须经过以下事实链：

```text
受管只读调查
  -> 变更意图和目标状态
  -> 预检、基线快照、影响与补偿计划
  -> 冻结 ChangeSet / PreparedAction
  -> 用户审批精确内容
  -> canary 与逐机受控执行
  -> 资源级验证和业务健康验证
  -> 观察期
  -> 完成 / 局部失败收口 / 补偿
  -> Artifact、Audit 和可回放变更记录
```

不能把“SSH 命令返回 0”视为完成。只有目标资源状态和声明的验证条件同时成立，ChangeSet 才能完成；部分主机失败、超时或网络中断必须逐机保留，不能总结为整体成功。

### 2.2 冻结范围

- 仍仅支持用户显式登记、SSH 主机密钥已信任的直连 Linux 主机；不新增 Windows/WinRM、堡垒机、ProxyJump、云发现、Kubernetes 或任意 IP/hostname 输入。
- 所有目标都必须同时位于 Project 上界和当前 Session 冻结范围内。写范围是只读范围的严格子集，不能由前端状态、模型文本或服务器组的后续修改扩大。
- systemd 是服务和调度资源的唯一首版协议；软件包管理器仅支持预检识别出的 `apt` 或 `dnf`；不支持裸 `cron`、Docker CLI、Terraform、数据库 DDL 或应用私有部署脚本。
- 远程写默认只允许隔离测试环境。staging 和 production 必须由独立的主机环境标记、项目写策略和发布评审共同放行，不能仅凭 `role`、标签或 Session 的 `FULL_AUTO` 模式推断。
- 当前 `RemoteAccess.run_shell()` 是 transport 内部能力，不能注册为模型可见 Tool，也不能接受模型直接生成的 shell text。模型只可调用本文定义的类型化资源 Tool。

### 2.3 明确不做

- 通用远程终端、`sudo bash -c`、管道、重定向、解释器、下载后执行、后台任务和任意脚本上传；
- 自动接受主机密钥、读取 SSH Agent、明文 credential、明文 secret 进入模型上下文、Audit、Artifact、WebSocket 或 DOM；
- 以“重试一次”处理写操作的超时、取消、连接中断或未知效果；
- 跨项目批量修改、默认全量发布、无人值守生产改动、审批复用、删除主目录、修改 root/系统保留账户或变更 SSH/网络防火墙策略；
- 将监控、告警、CMDB、工单、排班和通知系统作为 10.3 的前置依赖。这些能力可消费 ChangeSet 事件，但不改变本阶段的写入授权链。

## 3. 不变量与权限模型

### 3.1 写入前必须同时成立的条件

一次远程写入只有在以下条件全为真时才可创建 PreparedAction：

1. 主机为 `ACTIVE`，SSH 指纹为 `TRUSTED`，且当前连接使用的配置 revision 与预检时一致；
2. `machine_id` 属于本 Run 的 Session scope，且该主机仍属于 Project 的写入上界；
3. `RemoteWritePolicy` 明确允许该环境、资源种类、操作、路径/服务/包/账户选择器和目标数量；
4. 每个资源都有当前基线：文件摘要、unit 摘要、包版本、账户属性或 timer 摘要；
5. 操作带有乐观并发前置条件，执行时基线仍匹配；
6. ChangeSet、Tool definition、policy、Project/Session scope、主机身份和目标列表均已冻结并写入 action hash；
7. 当前用户已审批该唯一 PreparedAction，审批未过期且尚未消费；
8. canary、并发、验证、观察期和补偿策略均为该风险级别所要求的值。

任一条件不成立，Runtime 返回一个可定位的安全错误，例如 `remote_change_precondition_failed`、`remote_write_policy_denied`、`remote_change_stale_baseline` 或 `remote_effect_unknown`；它不能回退为另一条命令、扩大范围或自动生成新审批。

### 3.2 RemoteWritePolicy

新增独立的项目级 `RemoteWritePolicy`，它不是 UI 中的便利开关，也不从会话模式推导。其最小规则维度如下：

| 维度 | 约束 |
| --- | --- |
| 环境 | `sandbox`、`staging`、`production` 显式枚举；新主机默认为无写权限 |
| 资源/操作 | 精确到资源类型与 `create`、`update`、`delete`，而非笼统的“可写” |
| 目标选择器 | 最大主机数、角色/标签、可否跨可用区，以及每波 canary 数量 |
| 资源边界 | 允许的绝对路径前缀、systemd unit 名、包名模式、账户名/组名、timer 名 |
| 风险门槛 | 单次审批、二次确认、观察期、是否必须 canary、是否允许补偿 |
| 权限配置 | 每台服务器的最小 sudo 模板 allowlist；不接受通配的 `ALL` |
| 时间与限额 | 维护窗口、PreparedAction TTL、每日/每项目的目标和操作上限 |

服务器资产需要新增不可空的 `environment` 字段；已有主机迁移为 `unclassified`，在用户明确标记并配置策略前无法写入。Project policy 使用 revision/CAS 维护，Session 和 PreparedAction 仅保存其冻结快照，不读取变化后的实时规则来扩大权限。

### 3.3 审批规则

远程写一律绕过 `FULL_AUTO` 和 reusable grant，使用短 TTL、单次消费的 `SingleUseAuthorization`。审批页面必须可辨认地呈现：

- 变更原因、目标环境、精确主机清单和执行波次；
- 每个资源的 create/update/delete、当前值摘要、目标值摘要、统一 diff 和受影响服务；
- 是否会重启/重载服务、安装/卸载包、删除数据或变更账户；
- 前置条件、验证命令/断言、观察期、可执行补偿和不可自动回滚声明；
- ChangeSet hash、policy revision、主机指纹和 scope revision。

`delete`、生产环境、服务中断、包卸载和账户删除要求用户完成二次显式确认。审批任何字段变化后立即失效，必须重新预检、重建 ChangeSet 并取得新审批。

## 4. 统一变更对象与状态机

### 4.1 ChangeSet

`PreparedAction` 继续是审批和执行的唯一权威对象；`ChangeSet` 是其冻结的运维载荷，而不是第二条授权链。一个 ChangeSet 至少包含：

```text
change_set_id / change_set_hash
project_id / session_id / source_run_id / actor_id
policy_revision / project_scope_revision / session_scope_revision
host: machine_id / config_revision / trusted_host_key / environment
operation: operation_id / resource_type / mutation / desired_state
baseline: observed_at / resource_revision_or_digest / safe_summary
impact: risk / disruption / affected_resources / requires_restart
execution: dependency_order / canary_wave / timeout / idempotency_key
verification: resource_assertions / service_health / business_probe
compensation: inverse_operation_or_reason_unavailable / encrypted_preimage_ref
approval: prepared_action_id / action_hash / expiry / consumed_at
```

10.3.0 在既有 `PreparedAction.execution_snapshot` 判别联合中新增 `remote_change` 版本，而非让 `none` 或 `local_execution` 快照解释远程写操作。`change_set_hash` 覆盖完整的、规范化后的操作列表与上述所有冻结值；PreparedAction 和 ChangeSet 只保存这一份规范化载荷的受控投影。

每次 dispatch 都有唯一 `dispatch_token`，用于本地 Audit、receipt、事件关联和未知效果后的 reconcile；直连 SSH 主机没有常驻 FleetOps executor，因此 token 本身不承诺服务器端消重。所有远程写均使用 `NON_REPLAYABLE`，保持 `exclusive=True`、`concurrency_safe=False`、`max_attempts=1`；网络异常后只能读取实际状态，不能依据 token 自动重发。

### 4.2 状态机

```text
draft
  -> preflight_failed | awaiting_approval
awaiting_approval
  -> rejected | expired | approved
approved
  -> executing
executing
  -> verifying | failed | partial_failure | effect_unknown
verifying
  -> observing | verification_failed | effect_unknown
observing
  -> succeeded | observation_failed
failed | partial_failure | verification_failed | observation_failed
  -> compensating | closed_with_manual_recovery
compensating
  -> compensated | compensation_failed | effect_unknown
```

取消、SSH 中断和超时一旦发生在 dispatch 开始之后，终态至少为 `effect_unknown`。Runtime 必须先调用该资源的 `reconcile()` 读取实际状态；确认未发生或已达到目标后才可形成新的计划。禁止基于网络异常自动再发写请求。

## 5. Tool 合同与 CRUD 语义

### 5.1 共用 Tool 形态

每个远程写 Tool 都必须是小而固定的 Pydantic schema，至少含有 `operation_id`、`target_ids`、`mutation`、`expected_baseline`、资源目标状态和验证级别。它们不得出现 `command`、`script`、`shell`、`sudo`、`hostname`、`address`、`password` 或无限制 `environment` 字段。

Tool Runtime 的 prepare 阶段负责：解析受管目标、读取基线、验证策略、编译确定性操作模板、生成 diff/影响/补偿，并建立冻结的 ChangeSet/PreparedAction。execute 阶段只接受与 action hash 对应的编译结果，不能重新解释模型参数。

写入内容不得通过 secret 字段、聊天消息或普通 Artifact 传递。配置内容只能来自受管工作区版本、不可变 change artifact 或 `secret_ref` 占位符；`secret_ref` 仅由 executor 在目标机写入时解析，审计与模型只看到引用和脱敏 diff。

### 5.2 资源矩阵

| Tool | 受支持 CRUD | 首版编译方式 | 必须验证 | 补偿边界 |
| --- | --- | --- | --- |
| `remote_file_apply` | 常规文件 create/update/delete | SFTP 原子临时文件、校验摘要、允许的 metadata 模板 | SHA-256、mode/owner/group、配置解析及关联服务 probe | update/delete 保存加密前像；create 删除新文件 |
| `remote_service_apply` | FleetOps 受管 systemd unit create/update/delete；期望状态变更 | 固定 `systemctl` argv 模板与受管 unit 文件操作 | `daemon-reload`、unit 状态、启动失败日志摘要、端口/HTTP/命令 probe | 恢复旧 unit 和旧 enable/state；不可恢复需显示声明 |
| `remote_package_apply` | install/upgrade/remove 映射 create/update/delete | 固定 apt/dnf 模板，锁定 package 名和版本 | 查询实际版本、依赖冲突、受影响 service probe | 仅在有可用旧版本且策略允许时生成；否则 `unavailable` |
| `remote_account_apply` | 受管用户 create/update/delete | 固定 user/group/key 模板，不传登录 secret | uid/gid、组、锁定状态、SSH key fingerprint | 删除仅限 FleetOps 创建且未请求删除 home；恢复账户属性 |
| `remote_schedule_apply` | FleetOps 受管 systemd timer create/update/delete | timer/service unit 文件 + 固定 systemctl 模板 | unit load、enable/state、下次/最近触发时间 | 恢复前一版受管 unit 和状态 |

首版文件目标只接受普通文件和受管 unit 文件：绝对、规范化、策略前缀内，且路径组件不允许 symlink 跳转。目录、设备文件、FIFO、socket、ACL、SELinux/AppArmor、xattr 和递归删除不进入 10.3。删除操作先核对类型和摘要；不存在、类型不符或摘要变化都以冲突失败收口。

账户、服务和 timer 的删除只适用于 FleetOps 变更记录中已纳管的资源，不能接管或删除系统已有的任意资源。包名、unit 名、账户名和路径均需要由 policy allowlist 做精确匹配，而不是依赖 prompt 约束。

### 5.3 Read 路径与预检

`linux_execute_readonly_commands` 继续仅用于诊断。10.3 另增加只读的 `remote_resource_inspect` 与 `remote_file_read`，通过 `RemoteAccess.download()` 和受限 argv 获取结构化基线；写 Tool 不接受模型自行填写的“当前状态”。

预检收集的完整文件内容、服务日志和配置前像属于敏感数据：模型仅接收有界、脱敏摘要和 diff；原始内容按项目访问控制保存在加密的 change evidence 中，并带 retention/删除策略。若平台尚未具备安全的加密存储和密钥轮换，含可能 secret 的文件不能进入 10.3 写路径。

### 5.4 Claude Code 参考边界与清单

可以参考 `D:\CodexWorkSpace\claude-code-main`，但只把它当作 Tool schema、输入校验、文件并发冲突、权限交互和有界结果处理的**设计参考**。不能复制其 TypeScript 实现、Bash 的任意命令模型、权限缓存语义或本地文件权限模型；FleetOps 必须使用自己的 Python/Pydantic、PreparedAction、Project/Session scope、RemoteWritePolicy、Artifact/Audit 和 direct SSH transport。

Claude Code 当前源码没有可复用的 SSH 服务器资源 Tool，也没有专门的 systemd、apt/dnf、账户或 timer CRUD 实现。因此 `remote_service_apply`、`remote_package_apply`、`remote_account_apply` 和 `remote_schedule_apply` 没有“照搬来源”，其资源 schema、固定 argv 模板、预检、验证和补偿均由 FleetOps 设计并测试。`remote_file_read` 与 `remote_file_apply` 只参考文件操作的通用安全语义。

| FleetOps 能力 | 参考文件 | 可借鉴的模式 | 不得照搬的部分 |
| --- | --- | --- | --- |
| `remote_file_read` / `remote_file_apply` | `src/tools/FileReadTool/FileReadTool.ts`、`FileWriteTool/FileWriteTool.ts`、`FileEditTool/FileEditTool.ts` | 严格 schema、先读后写、修改冲突检测、diff、前像与结果上限 | 任意本机绝对路径、明文内容回传、以本地 mtime 替代远端摘要/主机范围/审批 |
| `remote_resource_inspect` | `src/tools/BashTool/readOnlyValidation.ts`、`BashTool/BashTool.tsx` | 只读分类、结构化结果、取消传播 | 允许模型提交任意 shell string 或把 read-only 分类用于写操作 |
| 五个写 Tool 的审批和策略交互 | `src/tools/BashTool/bashPermissions.ts`、`bashSecurity.ts`、`src/services/tools/toolExecution.ts` | 严格输入、权限检查、拒绝/取消语义、Tool 调用生命周期 | temporary/always permission、hook 改写参数后直接执行、通用 Bash 授权 |
| Artifact/模型输出投影 | `src/utils/toolResultStorage.ts` | 大结果外置、摘要替换和稳定结果投影 | Claude Code 的本地结果存储、转录格式和明文配置保留 |

`claude-code-main` 当前没有 `.git` 目录，不能用 commit hash 锚定。10.3.0 必须在仓库内建立 source manifest，记录许可证/授权结论、读取日期、相对路径、完整 SHA-256、FleetOps 适配点和测试证据；源码变更后必须重新审查，而不是继续沿用旧结论。本文写入时的起始清单为：

| 相对路径 | SHA-256 |
| --- | --- |
| `src/tools/FileReadTool/FileReadTool.ts` | `09d6bc8554732ce7f1abbb7edda07dfb6cb97b0413ade26d78f37f1499098e36` |
| `src/tools/FileWriteTool/FileWriteTool.ts` | `996a5284e0376c8686bdd2f8d2e66f740c5e1d8cebf3ca95a79f92876d91fe80` |
| `src/tools/FileEditTool/FileEditTool.ts` | `a9fa2ac618273f5b1d48b20ae54e6a3b06d4be2c731daa78dfae654c1ca6652e` |
| `src/tools/BashTool/BashTool.tsx` | `8a4c50056686e97c1887b7eb510673346889621bcd36eb341145471f9ee18392` |
| `src/tools/BashTool/readOnlyValidation.ts` | `07a99b7cc73ce9ee45dc0a5cb47755ef5cf2170e6b0d95cd273ff9ece5656c18` |
| `src/tools/BashTool/bashPermissions.ts` | `8656e6b59b6923cd730451f29dccac140e9622dd64c0a5ae6c1d52a5ca1b987b` |
| `src/tools/BashTool/bashSecurity.ts` | `38309be3f92d997316422114fe43badc8cf6278534a14a51c7ceeb05c99608c7` |
| `src/services/tools/toolExecution.ts` | `77aae23a5b8b68aa1ee32b99eb25c6360071d7a4c4c46e6d2c95d584fb6e25e0` |
| `src/utils/toolResultStorage.ts` | `db2bf39064319eefccebf49cf5c4521b42a13bc63caf2c57b21113f6204e6bcd` |

任何代码复制、分发或以 Claude Code 源码作为实现输入之前，仍须按项目已记录的第三方来源流程确认许可和授权；本文的路径/摘要记录不构成许可判断。

## 6. 执行、验证、观察与补偿

### 6.1 执行顺序

一个 ChangeSet 的默认策略是每台主机串行、每波只一台 canary。只有 policy 明确允许时，上一波完整通过资源验证和最短观察期后才能扩展下一波；同一主机的可变资源始终串行。执行器按依赖拓扑运行，例如：包 -> 配置文件 -> `daemon-reload` -> 服务状态 -> 健康探针。

写 transport 必须从现有 `RemoteAccess` 演进出受限 `RemoteResourceAccess`：

- 文件以原子 SFTP upload/rename、受检 metadata 和删除/恢复原语执行；
- 服务、包和账户只调用编译后的 template ID + typed arguments，再由 adapter 生成固定 argv；
- 特权操作使用每台机器显式登记的最小 sudo allowlist，不能产生通配 `sudo` 或解释器包装；
- 每次 dispatch 都带本地关联用的 `dispatch_token`，结果保留 `DispatchStatus` 与 `EffectStatus`；它不替代直连 SSH 下的效果确认；
- 所有 stdout/stderr、diff 和文件内容在进入模型、Audit 和 UI 前先做上限、脱敏与 Artifact 分流。

当前的 `run_shell()` 只能作为迁移中的内部 transport 测试基线；在正式 Tool 路径中替换为 template/argv 驱动后，应删除它被误注册为产品能力的可能。

### 6.2 验证与观察

每个 ChangeSet 至少有三层验证：

1. **资源验证**：目标文件摘要/属性、unit 内容、安装版本、账户属性或 timer 状态精确匹配；
2. **运行验证**：service active/failed 状态、最近日志错误摘要、端口、HTTP 或项目声明的安全 probe；
3. **观察验证**：在策略规定的最短窗口内再次检查健康指标和服务重启次数。

验证脚本同样不能是任意 shell。它由资源 Tool 的 verification factory 或项目受管 verification catalog 生成，并受现有 Project/Session/Artifact/Audit 边界约束。任何 required verification 未运行、失败、超时、数据缺失或未知效果，Completion Gate 都不得宣称任务已完成。

### 6.3 补偿与人工恢复

补偿操作本身也是一个新的、冻结且经审批的 ChangeSet，不能由执行器在失败后无条件静默触发。例外仅是同一台 canary 已写入、后续验证失败且 policy 预先要求立即恢复的低风险可逆操作；该例外的 inverse operation 必须已经包含在原审批显示中。

当补偿不可用、补偿失败或效果未知时，系统保存 `closed_with_manual_recovery`，给出事实性主机/资源/时间线/证据引用和下一次只读 reconcile 建议。它不能把主机标成健康，也不能重试原变更。

## 7. 数据、API 与 UI 所有权

### 7.1 持久化

新增或扩展以下单一事实源，全部在现有 SQLite migration 与 repository/port 边界内完成：

- `managed_hosts.environment` 与主机特权能力快照；
- `project_remote_write_policies`，包含规则、revision、审计元数据；
- `change_sets`、`change_operations`、`change_targets`，持久化冻结定义和逐机状态；
- `change_baselines`、`change_evidence`、`compensation_records`，存储摘要、受控引用和加密前像；
- `change_events`，记录 prepare、approve、dispatch、verify、observe、compensate 和关闭事实。

PreparedAction、ToolCall、Audit 和 Artifact 继续复用，不能创建平行的审批、日志或 Session 系统。删除/归档策略必须保证普通 SQLite、Trace、WebSocket 和 DOM 从不保存明文 secret 或完整敏感配置。

### 7.2 Gateway 与 UI

Gateway 提供受 Session/Project 约束的 ChangeSet 查询、详情、审批、取消、reconcile 和受控补偿 API；它不提供绕过 Agent/PreparedAction 的“直接执行” REST endpoint。WebSocket 只投影安全摘要、状态和受控 Artifact 引用。

WebUI 在现有服务器管理与 Session 详情工作面新增 Change Center：待审批变更、逐机波次、diff、验证、观察、补偿和审计回放。所有显示状态来自服务端 DTO；approve/reject/cancel 使用 action hash、revision 和单次 token 的 CAS，不能由 renderer 缓存决定写权限。视觉组件继续复用 Phase 10 的 nanobot manifest，状态覆盖桌面、窄屏、键盘和 light/dark。

## 8. 实施批次

| 批次 | 交付 | 退出条件 |
| --- | --- | --- |
| 10.3.0 合同冻结 | ChangeSet schema、状态机、错误码、环境/写策略迁移、Tool/Prompt 快照、删除映射 | 没有模型可见通用写 Shell；现有只读回归全绿 |
| 10.3.1 变更编排底座 | prepare/preflight、baseline、单次审批、dispatch token、reconcile、Audit/Artifact、Change Center 基础 | 取消/超时/断线均形成 `effect_unknown`，且不重试写入 |
| 10.3.2 文件 CRUD | `remote_file_read`、`remote_file_apply`、加密前像、原子写、删除恢复、配置验证 | 四机 fixture 完成 create/update/delete、摘要冲突、未知效果与补偿用例 |
| 10.3.3 服务与软件包 | `remote_service_apply`、`remote_package_apply`、template/argv transport、canary/观察 | systemd 与 apt/dnf 的成功、失败、滚回不可用、逐机部分失败均可回放 |
| 10.3.4 账户与定时任务 | `remote_account_apply`、`remote_schedule_apply`、受管资源账本和高危删除二次确认 | 不可操作系统/非纳管账户；create/update/delete 和负向策略测试齐全 |
| 10.3.5 发布收口 | 端到端 UI、恢复、secret 扫描、负载/并发、Electron、隔离环境真实任务 | 完成定义全部满足，才可进入 production 候选评审 |

第一个代码工作包固定为 **10.3.0**。在 schema、策略和审批绑定未冻结前，不实现任何可达的远程写 Tool，也不为后续资源操作预留未受治理的通用 adapter。

## 9. 验收矩阵与完成定义

| 维度 | 必须证明的事实 |
| --- | --- |
| CRUD | 五类资源的 create/update/delete 都具备 schema、policy、审批、执行、成功/失败/冲突和 Audit 测试 |
| 范围与身份 | 任意项目、Session、主机 revision、指纹或环境不匹配均在 dispatch 前拒绝 |
| 审批 | 改变目标、内容、基线、策略、scope、tool binding 或审批过期后无法执行旧 action |
| 效果语义 | timeout/取消/断网在 dispatch 后不自动重试；必须 reconcile 后才可关闭或新建变更 |
| 回滚 | 可逆操作保有可用前像和经审批补偿；不可逆操作清楚标记并走人工恢复状态 |
| 多机 | canary、串行波次、部分失败、观察失败和停止扩散在 Docker SSH fixture 中通过 |
| 安全 | secrets、敏感配置和 credential 不出现在 SQLite 普通表、模型、Audit、Artifact 明文、日志、WebSocket 或 DOM |
| 用户体验 | WebUI/Electron 可查看变更、精确审批、取消、逐机状态、验证、观察、补偿和回放，且所有 mutation 使用 CAS |
| 回归 | Phase 0～10.2 的 Python、contract、integration、frontend、Playwright、Electron、Import Linter 与 secret 扫描门禁通过 |

10.3 只有在以上九项都成立时才可标记完成。完成也不自动允许生产写入；生产接入仍需要单独选择低风险主机、配置 production policy、完成一次隔离演练并由用户明确放行。

## 10. 停止条件

出现以下任一情况时，暂停所有后续远程写开发和发布，优先修正基础链路：

- secret 或完整敏感配置进入普通持久化、模型上下文、日志、Audit、Artifact、WebSocket 或 DOM；
- 能通过任意 shell string、`sudo` 通配、地址输入、旧 `machine_scope` 或 UI 本地状态绕过资源 policy；
- ChangeSet 中任一冻结值在批准后可被替换，或同一批准可执行多个目标/多次；
- dispatch 结果未知后仍自动重发写请求，或系统把逐机失败总结为整体成功；
- 对未纳管系统资源执行 delete，或补偿前像无法安全保存和访问控制。

## 11. 文档所有权

- [Phase 10.1 多服务器运维与管理 UI](PHASE10_1_MULTI_SERVER_OPERATIONS_INITIAL_PROPOSAL.md)：受管服务器身份、凭据、项目/会话只读范围和连接生命周期。
- [Phase 10.2 五类核心 Tool 强化](PHASE10_2_CLAUDE_CODE_TOOL_PARITY_IMPLEMENTATION_GUIDE.md)：本机文件/Search/Shell/Verification/LSP 能力及其统一 Tool 合同。
- 本文：远程资源写 Tool、ChangeSet、写策略、审批、执行、验证、观察、补偿和运维回放。

10.3 不修改 10.1/10.2 的只读完成定义，也不以历史的 Phase 3 写执行能力作为当前服务器写权限的依据。所有远程写产品路径必须以本文的策略、冻结和验收要求为准。
