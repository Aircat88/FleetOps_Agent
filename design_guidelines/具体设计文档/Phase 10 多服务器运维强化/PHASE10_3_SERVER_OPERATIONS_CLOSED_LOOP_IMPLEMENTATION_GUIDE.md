# Phase 10.3：远程主机完整运维实施方案

- 状态：最终实施与验收方案
- 前置：Phase 10.1 的受管主机、SSH 身份信任、Project/Session 主机范围和 Gateway；Phase 10.2 的统一 Tool Runtime、审批、Artifact、Audit 和 WebUI
- 交付目标：用户在对话中直接提出“到 xx 主机做什么”，LLM 能列目录、读写改删文件、编写和运行脚本、编写和验证代码、执行任意 Linux 运维命令，并把逐台主机的结果回显、保存和审计

## A. 统一远程工作区

### 产品与架构约束

远程主机在用户体验上是与本地工作区同等的一类文件空间。用户只需在对话中指定已登记主机，例如“在 app-01 的 `/srv/api` 查看文件并修复配置”或“为 data-01 编写备份脚本”；LLM 从当前 Session 可用主机中选择目标，不要求用户提供 IP、端口或凭据。

不增加 `remote_read_file`、`remote_write_file` 等平行 Tool。现有六个文件 Tool 统一支持 `local` 和 `remote` 两种位置，远程操作使用相同的 Tool 名称、diff、内容哈希和结果格式：

| Tool | 用户能力 | 保留原因 |
| --- | --- | --- |
| `list_files` | 列目录、按模式找文件 | 文件名和层级是调查入口，不能由内容搜索替代 |
| `read_file` | 读取代码、配置、脚本 | 为编辑提供内容与内容哈希 |
| `search_text` | 在多文件中查找文本或正则 | 代码定位不能靠逐文件读取代替 |
| `create_file` | 新建脚本、代码或配置 | 明确“必须不存在”的创建合同 |
| `edit_file` | 精确修改已读文件的一段内容 | 以旧文本和内容哈希防止覆盖他人修改 |
| `apply_patch` | 一次创建、替换或删除一组文件 | 保留多文件变更和统一 diff 的合同 |

`create_file`、`edit_file` 和 `apply_patch` 都有写能力，但其请求合同分别对应新建、精确编辑和多文件变更；不合并为一个含义模糊的大 Tool。现有 `sftp_upload` 与 `sftp_download` 在统一远程工作区上线后退出模型可见 Tool 集。

最终模型可见的远程能力固定为 7 个入口：上表的 6 个统一文件 Tool 与 B 章的 `remote_execute`。不新增其他远程 Tool。

远程文件路径以主机上的绝对 POSIX 路径为准。每次写入都先读取当前内容和 SHA-256，再显示文件清单与 diff，用户确认后执行。单文件写入使用临时文件和原子替换；多文件变更逐文件返回最终状态，任何中断或 SSH 断开均如实标为未知或部分完成，LLM 不得声称全部完成。

### 编码实施要求

1. 在 [workspace.py](../../../fleetops/application/ports/workspace.py) 中将 `WorkspacePort.root` 的类型扩展为 `PurePath`，新增 `RemoteWorkspaceResolver` 协议；本地 `LocalWorkspace` 保持原有行为。
2. 新增 `fleetops/application/ports/remote_workspace.py` 和 `fleetops/infrastructure/remote/remote_workspace.py`。`RemoteWorkspaceResolver.resolve(machine_id, root_path, session_id)` 必须验证主机处于当前 Session scope 后返回 `RemoteWorkspacePort`；它实现与 `WorkspacePort` 相同的 `list/read/search/create/edit/apply_patch` 语义。
3. 扩展 [remote_access.py](../../../fleetops/application/ports/remote_access.py) 与 [asyncssh_adapter.py](../../../fleetops/infrastructure/remote/asyncssh_adapter.py)，增加受限的目录枚举、文件状态、按 SHA-256 条件写入和按 SHA-256 条件删除操作。实现使用 SFTP；条件写入在同一主机的路径锁内检查摘要、上传临时文件、原子 rename 并回读校验。
4. 修改 [read_file.py](../../../fleetops/tools/builtin/read_file.py)、[list_files.py](../../../fleetops/tools/builtin/list_files.py)、[search_text.py](../../../fleetops/tools/builtin/search_text.py)、[create_file.py](../../../fleetops/tools/builtin/create_file.py)、[edit_file.py](../../../fleetops/tools/builtin/edit_file.py)、[apply_patch.py](../../../fleetops/tools/builtin/apply_patch.py)。每个输入新增统一的 `location`：`{kind: "local"}` 或 `{kind: "remote", machine_id, root_path}`；现有本地调用不传 `location` 时仍等价于 `{kind: "local"}`。
5. 修改 [dependencies.py](../../../fleetops/tools/core/dependencies.py)、[application.py](../../../fleetops/bootstrap/application.py)、[managed_host_service.py](../../../fleetops/application/services/managed_host_service.py) 和 Tool target resolver，使远程 `location.machine_id` 在 prepare、审批和 execute 三次都解析为同一受管主机。文件 Tool 对远程位置使用 `HOST_SET` 目标合同；本地位置保持无主机目标。
6. 保持 [fleetops.yaml](../../../config/agents/fleetops.yaml) 不注册 `sftp_upload` 与 `sftp_download`，删除对应的 builtin 模块和仅服务于它们的测试；不保留两条模型可见文件传输路线。
7. 新增 `tests/unit/infrastructure/test_remote_workspace.py`、`tests/unit/tools/test_unified_file_tools.py` 和 `tests/integration/test_phase10_remote_workspace.py`。覆盖远程列目录、读取、搜索、创建、精确编辑、删除、摘要冲突、路径越界、断线、部分多文件失败和 Session 范围拒绝；Docker 四机 fixture 必须验证真实 SFTP 写入和回读摘要。

现有项目参考：[WorkspacePort](../../../fleetops/application/ports/workspace.py)、[LocalWorkspace](../../../fleetops/infrastructure/workspace/local_workspace.py)、[文件 Tool](../../../fleetops/tools/builtin/read_file.py)、[SFTP transport](../../../fleetops/infrastructure/remote/asyncssh_adapter.py)。Claude Code 参考：[FileReadTool](../../../../claude-code-main/src/tools/FileReadTool/FileReadTool.ts)、[FileWriteTool](../../../../claude-code-main/src/tools/FileWriteTool/FileWriteTool.ts)、[FileEditTool](../../../../claude-code-main/src/tools/FileEditTool/FileEditTool.ts)。复刻严格 schema、先读后写、内容冲突、diff 和结果截断的行为；不复制 TypeScript 代码、本机路径模型或明文内容回传方式。

## B. 通用远程终端

### 产品与架构约束

新增唯一的 `remote_execute` Tool，覆盖用户无法仅靠文件操作完成的全部 Linux 运维任务：运行脚本、编译和测试代码、安装或升级软件、启动/停止/重启服务、查看日志、修改权限、创建账户、管理定时任务和执行自定义运维命令。用户通过自然语言表达意图，LLM 生成 Bash 命令并在已选择的主机上执行。

`remote_execute` 是远程命令的唯一入口，取代 `linux_execute_readonly_commands` 和 `linux_execute_controlled_commands`。不再保留按“只读”“服务”“软件包”“账户”拆分的命令 Tool；文件操作由 A 章的统一文件 Tool 完成，其余任意 Linux 操作由该 Tool 完成，因此没有功能重叠。

Tool 输入固定为 `target_ids`、`command`、`working_directory`、`description`、`timeout_seconds` 和可选 `verification_commands`。`command` 是完整 Bash 命令或脚本正文，支持管道、重定向、环境变量和多条命令；`verification_commands` 在主命令成功后执行，结果与主命令一并展示。单主机和多主机使用同一接口，多主机按用户确认的顺序逐台执行并显示逐机结果。

远程命令的自由度由 SSH 账户本身的 Linux 权限决定。产品只施加三项用户可理解的约束：主机必须已登记且在当前会话范围内；每次 `remote_execute` 调用都在执行前显示主机、命令、目录和验证命令并等待一次确认；取消、超时或断线后结果标为“执行结果未知”，不会自动重发。纯文件浏览优先使用 A 章的无确认文件 Tool，以保证日常查看和编辑效率。

### 编码实施要求

1. 将 [linux_execute_controlled_commands.py](../../../fleetops/tools/builtin/linux_execute_controlled_commands.py) 重构为新增模块 `fleetops/tools/builtin/remote_execute.py`，Tool 名称固定为 `remote_execute`。删除 `linux_execute_controlled_commands.py` 和 [linux_execute_readonly_commands.py](../../../fleetops/tools/builtin/linux_execute_readonly_commands.py)，并从 [fleetops.yaml](../../../config/agents/fleetops.yaml) 删除旧名称、只注册 `remote_execute`。
2. `RemoteExecuteInput` 使用严格 Pydantic schema：`target_ids: tuple[str, ...]`、`command: str`、`working_directory: str | None`、`description: str`、`timeout_seconds: float`、`verification_commands: tuple[RemoteVerificationCommand, ...]`。主机地址、凭据、shell 可执行文件和 sudo 密码不属于输入；目录缺省时取受管主机的 `working_directory`。
3. 将 [controlled_execution_service.py](../../../fleetops/application/services/controlled_execution_service.py) 重构为 `remote_execution_service.py`。它以 `RemoteAccess.run_shell()` 执行 Bash，以 `RemoteAccess.run()` 执行验证 argv，按主机保存主命令和每条验证命令的 exit code、stdout、stderr、时长、`DispatchStatus` 与 `EffectStatus`。输出超过上下文上限时写入 Artifact，模型和 UI 仅收到有界摘要与 Artifact 引用。
4. `remote_execute` 一律使用现有 `PreparedAction` 单次审批和 `NON_REPLAYABLE` 合同。prepare 阶段冻结目标、主机配置 revision、SSH 指纹、工作目录、命令、验证、scope revision 和 Tool hash；execute 阶段只能执行该冻结值。`FULL_AUTO` 和 reusable grant 不适用于远程命令。
5. 为 `remote_execute` 实现 `reconcile()`：当 dispatch 已开始但结果未知时，执行用户已声明的只读验证命令；没有验证命令或验证不足时返回 `unknown`，不重试原命令。保留现有 Audit、ToolCall、PreparedAction 和 Artifact，不新建平行审批或日志系统。
6. 修改 [prepared_action_service.py](../../../fleetops/application/services/prepared_action_service.py)、[runtime.py](../../../fleetops/tools/core/runtime.py)、[permission.py](../../../fleetops/agents/fleetops/permission.py) 和 [remote_access.py](../../../fleetops/application/ports/remote_access.py)，增加 `remote_execution` snapshot、远程命令预览和未知效果投影；删除受控批次、固定 canary、服务 ID 和演示环境专属字段。
7. 新增 `tests/unit/tools/test_remote_execute.py`、`tests/unit/application/test_remote_execution_service.py` 和 `tests/integration/test_phase10_remote_execute.py`。Docker 四机 fixture 必须覆盖：运行临时脚本、编写并执行 Python/TypeScript 代码、安装和查询测试包、重启测试服务、非零退出、验证失败、审批拒绝、取消、SSH 断线、未知效果和多主机部分失败。

现有项目参考：[受控远程命令 Tool](../../../fleetops/tools/builtin/linux_execute_controlled_commands.py)、[执行服务](../../../fleetops/application/services/controlled_execution_service.py)、[SSH transport](../../../fleetops/application/ports/remote_access.py)、[PreparedAction](../../../fleetops/application/services/prepared_action_service.py)。Claude Code 参考：[BashTool](../../../../claude-code-main/src/tools/BashTool/BashTool.tsx)、[Bash 权限判定](../../../../claude-code-main/src/tools/BashTool/bashPermissions.ts)、[Tool 执行生命周期](../../../../claude-code-main/src/services/tools/toolExecution.ts)。复刻严格输入、确认交互、取消和结果投影；不复制其本机命令权限缓存或任意自动授权语义。

## C. 对话、确认与结果闭环

### 产品与架构约束

用户始终在现有对话页完成远程运维，不需要理解 Tool、文件传输或审批对象。典型体验为：提出目标 -> LLM 选择主机并调查 -> 读取或展示拟修改文件/命令 -> 用户确认写入或执行 -> 页面逐台显示进行中、成功、失败或未知 -> LLM 基于真实结果继续修复、验证或总结。

文件写入的确认卡展示主机、路径、创建/修改/删除、内容 diff 和最终 SHA-256；命令确认卡展示主机、工作目录、完整命令、验证命令和预计影响。用户可批准一次、拒绝或取消。结果卡显示逐机输出摘要、验证状态和可打开的完整 Artifact。主机范围变化、审批过期、内容摘要变化或主机身份变化后，原确认自动失效并要求 LLM 重新生成操作。

审计记录用户、会话、主机、已确认的文件 diff 或命令摘要、执行结果、验证和 Artifact 引用。敏感值在写入消息、页面和审计前脱敏；凭据与 SSH 私钥永不进入 LLM、WebUI、Artifact 或日志。

### 编码实施要求

1. 复用 [Tool Runtime](../../../fleetops/tools/core/runtime.py)、[PreparedAction service](../../../fleetops/application/services/prepared_action_service.py)、[SQLite store](../../../fleetops/infrastructure/session/sqlite.py)、[Artifact store](../../../fleetops/infrastructure/persistence/file_artifact.py) 和 [JSONL audit](../../../fleetops/infrastructure/audit/jsonl.py)。远程文件和命令操作只向这一条链写入状态，不增加 ChangeSet、第二套审批表或独立运行日志。
2. 扩展 `PreparedAction.execution_snapshot` 为 `remote_workspace` 和 `remote_execution` 两个判别值；snapshot 包含远程 `machine_id`、配置 revision、主机指纹、root/工作目录、文件摘要或命令、验证命令和 scope revision。SQLite 序列化、恢复和 hash 校验必须同时更新。
3. 修改 [FleetOpsApp.tsx](../../../webui/src/FleetOpsApp.tsx)、[FleetOpsSessionInfoPopover.tsx](../../../webui/src/components/thread/FleetOpsSessionInfoPopover.tsx)、[api.ts](../../../webui/src/fleetops/api.ts)、[types.ts](../../../webui/src/fleetops/types.ts) 和 Gateway DTO/事件投影。现有确认 UI 必须渲染远程文件 diff、远程命令、逐机状态、完整输出 Artifact 和未知效果；不创建第二个运维页面或终端页面。
4. 新增 `tests/unit/runtime/test_remote_action_lifecycle.py`、`tests/unit/webui/test_remote_operation_cards.py`，扩展 [test_phase10_direct_ssh.py](../../../tests/integration/test_phase10_direct_ssh.py) 和 [fleetops.spec.ts](../../../webui/e2e/fleetops.spec.ts)。验证确认内容与实际执行内容一致、拒绝不建立 SSH 写入、过期 action 无法执行、scope 收缩阻止执行、WebSocket 不泄漏内容或凭据、刷新页面后可恢复真实终态。

现有项目参考：[Runtime 审批路径](../../../fleetops/tools/core/runtime.py)、[WebSocket 协议](../../../fleetops/webui/ws_protocol.py)、[Gateway](../../../fleetops/webui/ws_gateway.py)、[现有对话 E2E](../../../webui/e2e/fleetops.spec.ts)。Claude Code 参考：[FileWriteTool UI](../../../../claude-code-main/src/tools/FileWriteTool/UI.tsx)、[Bash Tool UI](../../../../claude-code-main/src/tools/BashTool/BashTool.tsx)、[大结果存储](../../../../claude-code-main/src/utils/toolResultStorage.ts)。复刻清晰的操作预览、结果摘要和可展开细节；不引入其 CLI、React 状态或转录存储结构。

## D. 发布与验收

### 产品与架构约束

10.3 完成后，用户能够通过自然语言在任何已授权的远程 Linux 主机上完成以下完整任务：浏览和搜索文件；读取、创建、修改、删除配置、脚本和代码；编写并执行脚本；编译、测试和运行代码；执行任意服务、软件包、账户、权限、日志和定时任务命令；查看逐主机结果并继续修复。系统不要求用户切换到 SSH 客户端、手工上传文件或拼接命令。

远程操作的唯一权限边界是受管主机、当前会话范围、SSH 账户实际权限和用户对每次变更/命令的确认。环境 ID、主机 role 和标签只用于组织、上下文和审计，不硬编码决定是否允许写入；所有受管主机使用同一体验和同一验收链，不引入第二条实现路径。

### 编码实施要求

1. 以 Docker 四机 SSH fixture 执行端到端验收：在 app-01 新建、读取、搜索、精确编辑和删除 Python 文件；创建 `deploy.sh`、赋予执行权限并运行；在 app-02 修改代码并执行测试；在 data-01 执行包、服务和定时任务命令；对两个主机执行同一命令并保留一台失败的真实结果。
2. 对每个远程写入场景验证：确认前服务器无变化；确认后文件 SHA-256 或命令验证结果与页面一致；拒绝、取消、scope 变化、SSH 指纹变化、超时和断线不会产生“成功”假象；操作历史、Audit 和 Artifact 可按会话回放。
3. 运行并通过 Python unit/contract/integration、前端 unit、Playwright 浏览器与 Electron、Import Linter 和 secret scan。所有被删除 Tool 的注册、提示词、测试和文档引用必须同时删除；`fleetops.yaml` 的最终远程能力仅为六个统一文件 Tool 与 `remote_execute`。
4. 在隔离环境通过全部验收后，使用一台低风险生产主机执行“读文件 -> 修改一行配置 -> 验证服务 -> 回读结果”的真实任务。该任务通过后，生产写入能力才可对用户开放。

现有项目参考：[四机 SSH 集成测试](../../../tests/integration/test_phase10_direct_ssh.py)、[SFTP Tool 测试](../../../tests/unit/tools/test_sftp_tools.py)、[Phase 10 Tool 合同测试](../../../tests/unit/phase10/test_phase10_contracts.py)。Claude Code 参考：[Tool 注册](../../../../claude-code-main/src/tools.ts)、[文件提示词](../../../../claude-code-main/src/tools/FileWriteTool/prompt.ts)、[Bash 提示词](../../../../claude-code-main/src/tools/BashTool/prompt.ts)。提示词必须明确“先调查、远程文件使用统一文件 Tool、任意远程命令使用 `remote_execute`、每次写/命令等待用户确认、以真实结果结束”；不能复制 Claude Code 的提示词原文或把其 Tool 集直接引入 FleetOps。
