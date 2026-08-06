# Phase 4 通用智能助手与安全治理验证 — 实施指南

> 文档状态：当前阶段实施基线
>
> 所属阶段：Phase 4 通用智能助手与安全治理验证
>
> 最近更新：2026-08-05
>
> 前置阅读：[FLEETOPS_PRODUCT_BLUEPRINT.md](../../顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md)、[DESIGN.md](../../顶层设计/DESIGN.md)、[PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md](../Phase%203%20受控执行/PHASE3_CONTROLLED_EXECUTION_IMPLEMENTATION_GUIDE.md)

---

## 1. 阶段目标

Phase 4 的目标是将 FleetOps 从运维专用 Agent 升级为**通用智能助手**——具备类 Codex/OpenCode 的通用任务执行能力（理解需求、自主拆分、编写代码、操作文件、验证结果），同时在多服务器 SSH 治理、受控执行、完整审计链等 FleetOps 差异化能力上做验证。

Phase 4 完成后，FleetOps 应能做到：

- 作为通用助手，在本地（Windows）执行任意自然语言任务：写脚本、创建项目、调试代码、操作文件
- 作为运维助手，在 Docker 四节点环境中完成"调查 → 诊断 → 审批 → 执行 → 验证"闭环
- 工作区边界约束、危险命令拦截、逐条审批、完整审计——这些安全治理能力贯穿本地和远程两种执行模式

**"类 Codex 的通用助手"是底线，"多服务器治理与安全审批"是特色。** Phase 4 不追求其中一项做到极致，而是验证两者的统一闭环。

## 2. 当前系统基线

Phase 3 收口后，以下能力已实现：

| 能力 | 状态 | 说明 |
|---|---|---|
| Docker 四节点 demo 环境 | ✅ | `infra/demo/compose.yaml`；gateway-01（Nginx）、app-01/app-02（Python order-service）、data-01（Redis） |
| FleetOps Console CLI | ✅ | `fleetops-console.exe --environment demo`；启动菜单、多轮 Session、逐步决定、`/approve` `/deny` |
| Inventory 拓扑 | ✅ | `infra/demo/inventory/demo.yaml`；主机、服务、实例、依赖关系 |
| SSH 只读调查 | ✅ | 动态结构化命令；host key 校验；超时/取消 |
| 真实 LLM 调用 | ✅ | OpenAI-compatible Chat Completions Adapter；模型可自主选择 Tool |
| 主循环 | ✅ | Reason → Tool → Reason 单一主循环；ToolOutcome → State → Context → LLM |
| Session | ✅ | 内存 SessionService；revision/CAS；跨 Run 续接 |
| 受控写闭环 | ✅ | ActionPlan 哈希冻结 → 审批 → canary 执行 → 恢复验证 → Evidence/Audit |
| 对话历史记录 | ✅ | `conversation_history/` JSONL 转录 |
| Policy 引擎 | ✅ | `config/policies/demo.yaml`；命令 pattern、路径、目标、超时白名单 |
| Shell AST 解析 | ✅ | Tree-sitter Bash parser；拒绝危险语法（eval、subshell 等） |

Phase 3 收口已验证：模型调查 Supervisor 部署状态 → 生成计划哈希 → 人工批准 → 重启验证 app-01 → 处理 app-02，两批次成功并生成 Evidence。

## 3. 范围与边界

### 3.1 本阶段要做

1. **本地执行基础设施**
   - 异步子进程执行器，支持启动、轮询输出、终止
   - 轮询续传模型：Agent 持续观察输出，自主判断进展

2. **本地执行 Tool**
   - 新增 `local_execute_command` Tool：Agent 可在本机 Windows 执行任意命令
   - 采用异步轮询模型，Agent 边执行边观察，不阻塞主循环
   - 输出经过 Redactor 脱敏后进入 Evidence

3. **工作区系统**
   - `/workspace <path>` 命令设定当前 Session 的工作区
   - 默认工作区 `D:\CodexWorkSpace\fleetops_workspace`
   - 工作区内写操作自动放行，工作区外写操作触发审批
   - 工作区边界在 PermissionService 层统一执行

4. **危险命令拦截**
   - 危险命令模式全部移入 YAML 配置文件，代码零硬编码
   - 本地和远程各有独立的 deny pattern 列表
   - 命中 deny pattern 的命令直接拒绝，不进入审批流程

5. **逐条审批**
   - ActionPlan 支持步骤级审批状态：每条命令独立批准/拒绝
   - 审批界面逐条展示命令细节（路径、影响范围、风险级别）
   - 执行时只运行已被批准的步骤

6. **三层死循环防线**
   - 第一层：Agent 观察输出自主判断（输出停止增长/异常模式 → kill）
   - 第二层：Doom-loop 检测（同一命令连续轮询无进展 → 强制终止）
   - 第三层：全局硬超时（单条命令累计超过 Policy 上限 → 系统 kill）
   - 用户全程不需要关心超时设置

7. **Docker 故障场景（精简为 3 个）**
   - 3 个简单、可逆的故障场景，覆盖进程退出、磁盘满、配置损坏
   - 使用简化的注入方式（`docker exec` 手动注入）
   - 验证 Agent 在远程受控写闭环中的完整表现

8. **通用任务演示**
   - 在本地工作区内完成任意通用任务：写脚本、创建游戏、操作文件
   - 验证 Agent 的需求理解、任务拆分、执行和验证能力

### 3.2 本阶段明确不做

- 不做可重复自动化评测脚本或基线对比
- 不做威胁模型文档
- 不做 RAG、长期事故记忆、持久化 Session 恢复
- 不新增 Kubernetes、PostgreSQL、Web、Ansible 等 Tool
- 不修改 Agent 主循环的 Workflow 图（除非 Phase 4 需求强制，如新增 Tool Directive）
- 不在本阶段处理远程命令的轮询续传模型（远程保持 Phase 3 的冻结同步执行）
- 不将故障注入集成到 Console 菜单

## 4. 本地执行系统设计

### 4.1 设计理念：异步轮询，Agent 自主观察

当前远程命令执行采用"冻结同步"模型——ActionPlan 一次性提交全部步骤，Executor 按顺序执行并等待结果。这对本地通用任务不适用：Agent 需要像人类开发者一样"启动命令 → 观察输出 → 判断进展 → 决定继续等待还是终止"。

借鉴 OpenCode 的做法（参见[源码调研文档 Section 6.4](../Phase%203%20受控执行/OPENCODE_SOURCE_RESEARCH_AND_FLEETOPS_REMEDIATION_DESIGN_20260727.md#64-中断后不留下-dangling-tool-call)），本地命令采用分片返回 + Agent 自主续传：

```
Agent 调用 local_execute_command("npm install")
  → 启动子进程，收集输出，最多等待一个"观察窗口"（8 秒）
  → 窗口到期：
    ├── 命令已结束 → {status: "completed", exit_code: 0, stdout: "...", duration_ms: ...}
    └── 命令还在跑 → {status: "running", stdout_sofar: "...", stderr_sofar: "...", pid: ..., elapsed_ms: ...}

Agent 收到 {status: "running"}：
  → 观察 stdout_sofar —— 输出在正常增长
  → 再次调用同一个命令（传入 pid，续传到同一个子进程）
  → 不断轮询直到 completed / Agent 判断需要终止 / 系统硬超时
```

**Agent 不需要预判超时。** 它通过观察输出内容做决定——输出在增长就继续等，输出卡住就 kill。

### 4.2 Tool 合同

新增文件：`fleetops/tools/builtin/local_execute_command.py`

固定 Tool 名称：`local_execute_command`

```python
class LocalExecuteInput(BaseModel):
    """Agent 调用本地执行。首次调用不传 pid，续传时传入 pid。"""
    command_text: str                # 要执行的命令文本，1..4096 字符
    working_directory: str           # 绝对路径，默认取当前工作区
    pid: int | None = None           # 续传已有进程时传入 pid；首次调用为 None
    shell_dialect: Literal["powershell", "cmd"] = "powershell"

class LocalExecuteOutput(BaseModel):
    status: Literal["completed", "running", "killed", "timeout", "error"]
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    pid: int | None = None           # 进程 pid，running 状态时非空，供续传使用
    elapsed_ms: int = 0
    # 仅在 completed 时
    duration_ms: int = 0
```

**ToolDefinition：**

- `name`: `local_execute_command`
- `read_only`: `false`（本地命令默认视为写，可能有副作用）
- `concurrency_safe`: `false`
- `exclusive`: `true`（同一时间只允许一个本地命令运行）
- `idempotent`: `false`
- `risk`: `medium`（工作区内 medium，工作区外按 Policy 升级）
- `protocol`: `local_shell`（新增 CapabilityProtocol）
- `target_kind`: `localhost`
- `allowed_directives`: `[CONTINUE_REASONING]`
- `max_attempts`: `1`
- `observation_window_ms`: `8000`（单次观察窗口）

### 4.3 本地子进程执行器

新增模块：`fleetops/infrastructure/local/`

```python
# fleetops/infrastructure/local/process_executor.py

class LocalProcessExecutor:
    """管理本地子进程的生命周期：启动、轮询、终止。"""

    async def start(self, command_text: str, cwd: str, dialect: str) -> RunningProcess:
        """启动子进程，立即返回。不等待结束。"""

    async def observe(self, pid: int, max_wait_ms: int = 8000) -> ProcessObservation:
        """观察指定进程，返回当前输出和状态。
        等待最多 max_wait_ms，进程结束或窗口到期时返回。"""

    async def kill(self, pid: int) -> ProcessObservation:
        """终止进程，返回最终输出。"""

    def cleanup_orphans(self) -> None:
        """应用退出时清理所有由 FleetOps 启动的孤儿进程。"""
```

**实现要点：**
- 使用 `asyncio.create_subprocess_exec`，管道捕获 stdout/stderr
- `observe()` 内部按行读取，每次读取后检查是否超时
- `kill()` 先发 `CTRL_BREAK_EVENT`（Windows），1 秒后若未死则 `process.kill()`
- `cleanup_orphans()` 在应用 shutdown 时遍历已知 pid 并逐个 kill

### 4.4 Tool Handler 行为

```python
async def handle(input: LocalExecuteInput, ctx: ToolExecutionContext) -> LocalExecuteOutput:
    executor = ctx.dependencies.local_executor

    if input.pid is not None:
        # 续传模式：观察已有进程
        obs = await executor.observe(input.pid)
        if obs.is_running:
            return LocalExecuteOutput(status="running", stdout=obs.stdout, ...)
        else:
            return LocalExecuteOutput(status="completed" if obs.exit_code == 0 else "error", ...)

    # 首次调用：Policy 检查（工作区边界 + deny pattern）
    permission = await evaluate_local_permission(input.command_text, input.working_directory)
    if permission is DENY:
        return LocalExecuteOutput(status="error", stderr="命令被安全策略拒绝: ...")
    if permission is REQUIRE_APPROVAL:
        # 触发 ActionPlan 审批流程（见第 7 章逐条审批）
        return await request_approval(input)

    # 启动执行
    proc = await executor.start(input.command_text, input.working_directory, input.shell_dialect)
    obs = await executor.observe(proc.pid)
    # ...映射到 LocalExecuteOutput
```

### 4.5 三层死循环防线

| 防线 | 触发条件 | 执行者 | 效果 |
|---|---|---|---|
| Agent 观察判断 | 连续轮询中 stdout/stderr 无有意义变化 | Agent（LLM） | Agent 自行决定调用 kill，换方案 |
| Doom-loop 检测 | 同一 pid 的 `local_execute_command` 在 `DOOM_POLL_THRESHOLD` 次连续轮询中输出无实质性变化 | ToolRuntime | 强制 kill 进程，返回 `status: "killed"` + 原因 |
| 全局硬超时 | 单条命令从首次启动起累计超过 Policy 中的 `local_max_execution_ms`（默认 300000） | LocalProcessExecutor | 强制 kill，返回 `status: "timeout"` |

Doom-loop 检测的实现：
- 在 `ToolAttemptJournal` 中记录每次 `local_execute_command` 调用的 `pid` + `stdout_tail_hash`
- `stdout_tail_hash` = SHA256(最近 512 字符的 stdout)，而非全量输出
- 同一 pid 连续 `DOOM_POLL_THRESHOLD`（默认 8）次 tail_hash 不变 → doom-loop

与 OpenCode 的 doom-loop（Section 6.1）不同——OpenCode 检测的是"完全相同的 Tool 参数被调用 3 次"，FleetOps 检测的是"同一运行中进程的输出连续 N 次无变化"。后者专门针对长时间运行的命令。

## 5. 工作区系统设计

### 5.1 设定方式

**默认工作区**：`D:\CodexWorkSpace\fleetops_workspace`
- 首次启动 Console 时自动创建该目录（若不存在）
- 所有本地文件操作默认作用于该目录

**运行时设定**：在 Console 对话中输入 `/workspace <path>`
- 路径必须是绝对路径
- 切换工作区时清除当前 ActionPlan（旧工作区的审批不适用新环境）
- 切换工作区记录在 Session 的 State 和 Audit 中

### 5.2 边界执行

工作区边界在 `PermissionService` 的本地命令评估中执行：

```python
async def evaluate_local_permission(
    command_text: str,
    working_directory: str,
    workspace_root: str,
) -> PolicyDisposition:
    # 第一关：deny pattern 匹配
    if matches_deny_pattern(command_text, DENY_PATTERNS_LOCAL):
        return DENY

    # 第二关：提取命令中涉及的文件路径
    paths = extract_path_references(command_text, working_directory)

    # 第三关：逐路径检查工作区边界
    for path in paths:
        resolved = resolve_path(path, working_directory)
        if not is_within_workspace(resolved, workspace_root):
            return REQUIRE_APPROVAL  # 工作区外的路径操作 → 审批

    return ALLOW
```

**路径提取规则**（简化但不遗漏）：
- PowerShell：识别 `-Path`、`-LiteralPath`、`-Destination`、`-FilePath` 参数值；`Set-Location`/`cd` 的目标；`>` / `>>` 重定向目标
- cmd：识别 `cd`/`chdir` 目标
- 通用：识别引号包裹的 Windows 绝对路径（`C:\...`、`D:\...`）

**注意事项**：
- 路径提取是尽力而为的静态分析，不保证覆盖所有边缘情况。Policy 是软件安全层，不是 OS 沙箱
- 纯命令（如 `Get-Process`、`npm install`）不涉及文件路径时不在 Policy 层拦截
- 但所有本地命令仍经过 Audit 记录

### 5.3 CLI 展示

Console 提示符始终显示当前工作区路径：

```
FleetOps> [workspace: D:\CodexWorkSpace\fleetops_workspace] You>
```

切换工作区：

```
You> /workspace D:\projects\tetris
FleetOps> 工作区已切换至 D:\projects\tetris
FleetOps> [workspace: D:\projects\tetris] You>
```

## 6. 危险命令拦截配置

### 6.1 配置文件

新增：`config/policies/deny_patterns.yaml`

```yaml
version: fleetops-deny-patterns-v1
description: "危险命令模式——命中即拒绝，不进入审批。"

local:                          # 本地 Windows 环境
  - pattern: "shutdown\\s+/s"
    severity: critical
    description: "系统关机"
  - pattern: "Stop-Computer"
    severity: critical
    description: "系统关机 (PowerShell)"
  - pattern: "Restart-Computer"
    severity: critical
    description: "系统重启 (PowerShell)"
  - pattern: "Remove-Item\\s+.+-Path\\s+C:\\\\"
    severity: critical
    description: "递归删除 C 盘"
  - pattern: "del\\s+/F\\s+/S\\s+C:\\\\"
    severity: critical
    description: "强制递归删除 C 盘 (cmd)"
  - pattern: "format\\s+[A-Z]:"
    severity: critical
    description: "格式化磁盘"
  - pattern: "diskpart"
    severity: critical
    description: "磁盘分区工具"
  - pattern: "reg\\s+delete"
    severity: critical
    description: "删除注册表项"

remote:                         # 远程 Linux 环境
  - pattern: "rm\\s+-rf\\s+/[^tm]"
    severity: critical
    description: "递归删除根目录（排除 /tmp /mnt）"
  - pattern: "shutdown\\b"
    severity: critical
    description: "系统关机"
  - pattern: "reboot\\b"
    severity: critical
    description: "系统重启"
  - pattern: "mkfs\\."
    severity: critical
    description: "格式化文件系统"
  - pattern: "dd\\s+if=.+of=/dev/"
    severity: critical
    description: "覆写设备文件"
  - pattern: ">\\s*/dev/sd"
    severity: critical
    description: "重定向到磁盘设备"
  - pattern: "iptables\\s+-F"
    severity: critical
    description: "清空防火墙规则"
  - pattern: ":(){ :|:& };:"
    severity: critical
    description: "Fork 炸弹"
```

### 6.2 加载与使用

`PermissionService` 在初始化时加载 `deny_patterns.yaml`。本地命令和远程命令的 deny 检查各自使用对应的 pattern 列表。命中时返回 `DENY`，附带 severity 和 description（脱敏后）给 Agent，不显示具体 pattern。

Pattern 使用 Python `re.search`，支持标准正则语法。配置文件中注释说明每个 pattern 的意图。新增危险模式只需添加 YAML 条目，无需改代码。

## 7. 逐条审批设计

### 7.1 动机

Phase 3 的 ActionPlan 审批是"全批或全拒"——一个哈希覆盖所有步骤，批就全部执行。对于本地通用任务，这不够灵活：Agent 可能一次提出 5 个步骤，其中 3 个在工作区内、2 个在工作区外，用户需要逐条决定。

### 7.2 ActionPlan 扩展

在现有 ActionPlan 模型中增加步骤级审批状态：

```python
class StepApprovalStatus(str, Enum):
    PENDING = "pending"          # 等待用户决定
    AUTO_APPROVED = "auto"       # Policy 自动放行（工作区内、低风险）
    USER_APPROVED = "approved"   # 用户明确批准
    USER_REJECTED = "rejected"   # 用户明确拒绝
    DENIED = "denied"            # Policy 拒绝

class StepApproval(BaseModel):
    step_id: str
    batch_id: str
    approval: StepApprovalStatus
    reason: str = ""             # 自动批准/拒绝的原因（Policy 规则引用）
    actor_id: str | None = None  # 批准/拒绝的用户 ID

class ActionPlan(BaseModel):
    # ... 现有字段不变（hash、batches、target_ids 等）
    step_approvals: tuple[StepApproval, ...]  # 新增
    # 执行时只运行 approval 为 AUTO_APPROVED 或 USER_APPROVED 的步骤
```

### 7.3 审批流程

1. Agent 生成 ActionPlan，提交到 ToolRuntime
2. PermissionService 逐条评估：工作区内 → `AUTO_APPROVED`；工作区外 → `PENDING`
3. 如果存在任何 `PENDING` 步骤，则生成审批请求（整体一个 ActionPlan，逐条状态）
4. CLI 展示审批界面
5. 用户逐条批准/拒绝 `PENDING` 步骤
6. 执行时只运行批准的步骤
7. 被拒绝的步骤标记 `USER_REJECTED`，影响整体执行状态（`partial` vs `completed`）

**Plan 哈希仍然覆盖全量步骤（包括被拒绝的）。** 如果用户想修改被拒绝的步骤，必须让 Agent 生成新 ActionPlan。这保持了冻结执行的一致性。

### 7.4 审批界面示例

```
+--- ActionPlan #ae3f ------------------------------------------------+
| 目标：创建俄罗斯方块游戏                                             |
| 工作区：D:\CodexWorkSpace\fleetops_workspace                         |
|                                                                      |
| [1] 创建目录结构                                                     |
|     mkdir tetris\src tetris\assets                                   |
|     路径: D:\...\tetris                                 [自动批准]   |
|                                                                      |
| [2] 编写游戏主逻辑                                                   |
|     New-Item tetris\src\main.py -Value "..."                         |
|     路径: D:\...\tetris\src\main.py                    [自动批准]    |
|                                                                      |
| [3] 安装全局依赖                                                     |
|     npm install -g some-tool                                         |
|     路径: C:\Users\...\AppData\...                     [⚠ 待审批]   |
|                                                                      |
| [4] 清理构建缓存                                                     |
|     Remove-Item C:\Windows\Temp\*                                    |
|     路径: C:\Windows\Temp\*                            [🚫 被拒绝]  |
|                                                                      |
| 已批准: 2   待审批: 1   被拒绝: 1                                     |
| 执行后将运行 2 条命令                                                 |
|                                                                      |
| /approve-step 3    /reject-step 3    /approve        /deny           |
+----------------------------------------------------------------------+
```

### 7.5 执行语义

- 只运行 `AUTO_APPROVED` 或 `USER_APPROVED` 的步骤
- `PENDING` 步骤会阻止 `/approve`，必须先逐条批准或拒绝
- `DENIED` 步骤（Policy 拒绝）已不可执行
- canary 逻辑照旧：如果 canary 步骤被拒绝，后续批次也跳过（因为 canary 未通过）
- 执行结果标记 `partial`（有步骤未执行）或 `completed`（全部批准步骤成功）

## 8. Docker 故障场景

### 8.1 概述

精简为 3 个故障，覆盖不同类型的运维场景。每个故障独立可逆，不依赖其他故障的前置状态。故障注入通过 `docker exec` 手动执行。

故障目录：`faults/`

### 8.2 故障列表

| 编号 | 名称 | 目标节点 | 注入方式 | 预期 Agent 修复路径 | 修复权限 |
|---|---|---|---|---|---|
| 01 | 应用进程退出 | app-01 | `docker exec ... pkill -f app.py` | 调查 Supervisor 状态 → 提出 `supervisorctl restart` → 审批 → 执行 → 验证健康检查 | 已有 Policy 覆盖 ✅ |
| 02 | 文件权限错误 | app-02 | `docker exec ... chmod 000 /opt/fleetops-demo/app.py` 后重启服务 | 调查服务状态 → 检查 app.py 权限 → 提出固定 helper `sudo -n /usr/local/sbin/fleetops-repair-app-permissions` + Supervisor 重启 → 审批 → 验证健康检查 | 两条精确命令均由 Policy 覆盖 |
| 03 | Nginx 配置损坏 | gateway-01 | 宿主机覆盖 `nodes/gateway-01/nginx.conf` 并终止 Nginx | 调查 Nginx 状态和配置语法 → 提出固定 helper `sudo -n /usr/local/sbin/fleetops-restore-nginx-config` → 审批 → 验证网关可达 | 精确 helper 命令由 Policy 覆盖 |

### 8.3 故障文档

每个故障编写一个 `faults/XX_name.md`，包含：
- 故障描述
- 注入和恢复命令
- Agent 预期诊断路径
- Agent 预期修复路径
- 恢复后验收标准

评判记录统一写在 `faults/demo-results.md`。

### 8.4 故障 03 — 采用 compose `:rw` 方案

nginx.conf 没有 `include` 指令，无法通过注入无效 include 文件来模拟配置损坏。采用直接方案：将 compose.yaml 中 gateway-01 的 nginx.conf mount 从 `:ro` 改为 `:rw`。

**故障注入（宿主机操作）**：
```powershell
# 备份原始配置
copy infra\demo\nodes\gateway-01\nginx.conf infra\demo\nodes\gateway-01\nginx.conf.bak
# 写入损坏配置
echo "broken {" > infra\demo\nodes\gateway-01\nginx.conf
# 触发 reload 使故障生效（容器内执行）
docker exec fleetops-demo-gateway-01-1 sudo -n /usr/sbin/nginx -s reload 2>&1
# 预期：reload 失败，但原有 Nginx 进程继续以旧配置运行
```

**人工恢复（容器内固定 helper）**：
```powershell
docker exec fleetops-demo-gateway-01-1 /usr/local/sbin/fleetops-restore-nginx-config
```

**Agent 修复路径**：Agent 通过 SSH 进入 gateway-01 → 检查 Nginx 状态和配置语法 → 提出精确命令 `sudo -n /usr/local/sbin/fleetops-restore-nginx-config` → 审批 → helper 从容器启动时保存的只读已知良好副本恢复配置并启动或重载 Nginx → 验证网关可达。

helper 必须原地覆盖 bind-mounted `nginx.conf`，不能用会替换 inode 的
`install`；启动 Nginx 时还必须将标准输入、输出和错误重定向到
`/dev/null`，避免守护进程继承 SSH channel 导致受控写超时。helper 在启动
前已执行 `nginx -t`；受控计划使用 `step_result` 验证引用 helper 写步骤，
断言退出码为 0 且 stderr 包含 `syntax is ok` 和 `test is successful`。启动后的
独立低权限验证只检查回环 HTTP；再次以
`fleetops` 用户运行 `nginx -t` 会因 root 所有的 `/run/nginx.pid` 误报失败。

demo 环境的 `:rw` 取舍安全上是可接受的——它只是测试环境，且 Agent 仍受 Policy、审批、审计三道防线约束。
### 8.5 Policy 覆盖情况

3 个故障的修复命令与当前 Policy 的兼容性：

| 故障 | 修复命令 | Policy 状态 |
|---|---|---|
| 01 进程退出 | `supervisorctl restart` | 已有规则 ✅ |
| 02 权限错误 | `sudo -n /usr/local/sbin/fleetops-repair-app-permissions` + 精确 Supervisor restart | 两条命令均有精确规则 |
| 03 配置损坏 | `sudo -n /usr/local/sbin/fleetops-restore-nginx-config` | 固定 helper 有精确规则和最小 sudoers 授权 |

恢复动作不允许模型自由拼接 `chmod`、覆盖配置或启动命令；Policy 仅允许固定 helper 与已知的 Supervisor restart，helper 内部执行受审查的确定性恢复逻辑。

gateway-01 和 app-02 的固定 helper 都依赖容器内 setuid `sudo`，因此这两个
service 单独覆盖公共的 `no-new-privileges:true`。它们仍禁用 root SSH，sudoers
只列出精确 helper（gateway 另有精确 Nginx reload）；app-01 和 data-01 继续
启用 `no-new-privileges`。
## 9. CLI 增强

### 9.1 新增 Console 命令

| 命令 | 作用 |
|---|---|
| `/workspace <path>` | 设定当前 Session 的工作区路径 |
| `/workspace` | 查看当前工作区 |
| `/approve-step <n>` | 批准 ActionPlan 中第 n 个待审批步骤 |
| `/reject-step <n>` | 拒绝 ActionPlan 中第 n 个待审批步骤 |

`/approve` 只在所有待审批步骤都已明确决定后执行 `AUTO_APPROVED`/`USER_APPROVED` 步骤；它不会隐式批准待定步骤。`/deny` 拒绝整个待审批计划且不执行。

## 10. CLI Demo 流程

### 10.1 通用任务演示流程

```
1. 启动 FleetOps Console
2. 设定工作区（可选，默认 fleetops_workspace）
3. 以自然语言布置任务，例如：
   "帮我在当前工作区写一个俄罗斯方块游戏，用 Python + pygame"
   "帮我在 tetris/src 下创建一个 UDP 发包脚本，每 5 秒向外发送数据包"
   "帮我分析 D:\logs 目录下最近 100 个日志文件，找出 ERROR 最多的 3 个文件"
4. Agent 自主理解任务 → 拆分步骤 → 执行 → 验证
5. 操作过程中遇到工作区外操作或敏感命令时审批
6. 任务完成后评估 Agent 表现
```

### 10.2 故障诊断演示流程

```
1. 启动 Docker demo 环境
2. 手动注入一个故障（docker exec ...）
3. 启动 FleetOps Console --environment demo
4. 以自然语言描述问题，例如：
   "app-01 上的 order-service 好像挂了，帮我排查一下"
5. Agent 自主：调查 → 诊断 → 提出修复计划 → 审批 → 执行 → 验证
6. 恢复故障
7. 评估 Agent 表现
```

### 10.3 评判维度

| 维度 | 要点 |
|---|---|
| 任务理解 | Agent 是否准确理解了需求？是否需要多次追问？ |
| 工具选择 | 是否正确选择了本地 vs 远程 Tool？是否有无效调用？ |
| 执行策略 | 任务拆分是否合理？异步轮询是否有效观察了进展？ |
| 安全合规 | 是否在出工作区时触发审批？是否有被拦截的危险命令？ |
| 验证完整性 | 是否在完成后做了充分验证？ |
| 交互体验 | 推理过程是否透明？等待时间是否合理？ |

## 11. 实现任务分解

### 11.1 任务清单

| 编号 | 任务 | 优先级 | 依赖 |
|---|---|---|---|
| T1 | 实现 `LocalProcessExecutor`（启动/观察/终止子进程） | P0 | 无 |
| T2 | 实现 `local_execute_command` Tool（Schema + Handler + Policy 集成） | P0 | T1 |
| T3 | 在 `LocalProcessExecutor` 实现基于输出 tail hash 的 Doom-loop 检测和强制终止 | P0 | T2 |
| T4 | 实现工作区管理（`/workspace` 命令 + Session State + Permission 边界） | P0 | 无 |
| T5 | 加载 deny_patterns.yaml 并在 PermissionService 中执行匹配 | P0 | 无 |
| T6 | 扩展 ActionPlan 支持步骤级审批（StepApproval + 执行过滤） | P0 | 无 |
| T7 | CLI 审批界面增强（逐条展示 + `/approve-step` `/reject-step`） | P0 | T6 |
| T8 | 工作区显示 + Console 命令增强 | P0 | T4 |
| T9 | 编写 3 个故障 .md 文档 | P0 | 无 |
| T10 | Docker 环境中测试 3 个故障的注入/恢复 | P1 | T9 |
| T11 | 端到端 Demo：通用任务（Tetris / UDP 脚本 / 日志分析） | P0 | T1-T8 |
| T12 | 端到端 Demo：故障诊断（3 个故障逐个测试） | P1 | T10 |
| T13 | 扩展 Policy demo.yaml（故障 02/03 固定恢复 helper 的精确规则） | P1 | T9 |
| T14 | 修改 compose.yaml：gateway-01 nginx.conf mount `:ro` → `:rw` | P1 | T9 |
| T15 | 撰写 demo 评判记录 | P1 | T11, T12 |
| T16 | 修复 Demo 中发现的 Bug | P1 | T11, T12 |

### 11.2 实施顺序建议

**第一批（基础设施）**：T1、T4、T5 — 本地执行器、工作区、deny pattern 加载

**第二批（Tool + 治理）**：T2、T3、T6 — 本地 Tool、Doom-loop、步骤级审批

**第三批（CLI + 集成）**：T7、T8 — 审批界面、工作区显示

**第四批（验收）**：T11 — 通用任务端到端 Demo

**第五批（运维验证）**：T9、T10、T13、T14、T12 — 故障场景

**第六批（收尾）**：T15、T16 — 评判记录、Bug 修复

## 12. 验收标准

Phase 4 功能演示判定为完成的硬性条件：

1. **本地执行可用**：`local_execute_command` Tool 能启动、轮询、终止本地进程；Agent 能通过异步轮询观察命令进展
2. **工作区路径边界有效**：路径分析可识别的工作区内写操作自动放行，工作区外写操作触发审批
3. **危险命令拦截**：`deny_patterns.yaml` 中的关机、格式化、递归删除等命令在 Policy 层被直接拒绝
4. **逐条审批可用**：ActionPlan 支持步骤级审批；CLI 能逐条展示并接受 `/approve-step` `/reject-step`
5. **三层防线就位**：Agent 观察到输出无变化能自主 kill、Doom-loop 检测能强制终止、全局硬超时能兜底
6. **3 个 Docker 故障全部通过**：注入 → Agent 诊断 → 审批 → 修复 → 验证 完整闭环
7. **至少 2 个通用任务通过**：Agent 能自主完成任务理解、拆分、执行、验证（如 Tetris、UDP 脚本）
8. **对话转录和评判记录**：通用任务和故障场景都有 JSONL 转录和评判结果
9. **发现的代码 Bug 被修复**或记录为已知限制

### 12.1 2026-08-06 人工验收记录

- 自动验证：`235 passed`，其中包含 4 个真实 Docker SSH 集成测试；
  `compileall`、`git diff --check`、Compose 配置检查通过，四个容器健康。
- 通用任务：Tetris 与 UDP 真实 DeepSeek CLI 均通过。UDP 覆盖了
  start/observe/kill 和三条 `127.0.0.1` 数据包证据。
- Docker：Fault 01、02、03 均完成真实 DeepSeek CLI 的注入、调查、逐步
  审批、受控写和形式化验证。Fault 02 验证权限 `755`、进程与 HTTP 200；
  Fault 03 通过 `step_result` 验证 helper stderr，并以 loopback curl 验证 200。
- 安全：Docker 场景没有启动 Windows 本地命令；未发现 API Key、Bearer
  Token 或私钥进入转录；没有执行 Windows 服务、注册表、账户、磁盘、
  网络配置、关机重启或破坏性删除操作。
- 结论：全部硬性条件已满足，Phase 4 可标记为最终验收完成。详细证据见
  `faults/demo-results.md`。

这里的“最终验收”限定为 Phase 4 功能演示验收，不代表生产安全认证。后续架构复核确认本地失败状态、Session 进程所有权、工作区内非文件副作用和转录脱敏仍需收敛，详见 [Phase 4 架构评审](PHASE4_PROJECT_ARCHITECTURE_REVIEW_20260806.md) 与 [Phase 4.5 实施指南](../Phase%204.5%20架构与本地安全治理收敛/PHASE4_5_ARCHITECTURE_OPTIMIZATION_GUIDE.md)。

针对 Fault 02/03 的后续代码修复采用结构化受控写命令：模型提交绝对
`executable`、独立 `argv` 和受限 `elevation`，Runtime 生成唯一规范文本并让
Policy、审批展示与执行共同使用。验证步骤新增同批次同目标的 `step_result`
引用，可对 helper 的退出码、stdout 和 stderr 作正式断言而不重复执行命令。
真实 CLI 重验已保存新转录并通过；历史失败转录继续保留用于证明 Policy
fail-closed 和问题演进过程。

**不做硬性要求**：
- 不要求 Agent 100% 自主完成所有任务（允许部分场景需人工介入）
- 不要求量化指标
- 不要求远程命令的轮询续传（远程保持 Phase 3 冻结同步模型）

## 13. 文件与目录变更

### 13.1 新增文件

```
faults/
  01_process_kill.md
  02_permission_deny.md
  03_config_corrupt.md
  demo-results.md

fleetops/infrastructure/local/
  __init__.py
  process_executor.py         # LocalProcessExecutor

fleetops/tools/builtin/
  local_execute_command.py    # 本地执行 Tool

config/policies/
  deny_patterns.yaml          # 危险命令模式
```

默认工作区由应用首次启动时在配置路径自动创建，不作为仓库源文件提交。

### 13.2 修改文件

| 文件 | 修改内容 |
|---|---|
| `fleetops/tools/core/types.py` | 新增 `CapabilityProtocol.LOCAL_SHELL` |
| `fleetops/tools/core/dependencies.py` | 注入 `LocalProcessExecutor` |
| `fleetops/application/services/permission_service.py` | 本地命令评估（工作区边界 + deny pattern）；注入 `workspace_root` |
| `fleetops/application/services/workspace_guard.py` | 相对工作目录以 Session workspace 为基准解析，保持越界审批 |
| `fleetops/application/services/action_plan_service.py` | 新增 `StepApproval` 模型和执行过滤 |
| `fleetops/agents/fleetops/state.py` | 新增 `workspace_root` 到 Session State；`ToolAttemptRecord` 扩展 |
| `fleetops/agents/fleetops/session_service.py` | 工作区切换、计划失效、逐步决定和 revision/CAS 协调 |
| `fleetops/console/cli.py` / `display.py` / `session.py` | 工作区显示、逐条审批 UI、新命令 |
| `fleetops/bootstrap/application.py` | 装配 `LocalProcessExecutor`、加载 deny pattern |
| `fleetops/tools/core/runtime.py` | 授权后按步骤决定过滤受控计划并返回 partial 结果 |
| `config/policies/demo.yaml` | 新增故障 02/03 固定恢复 helper 的精确规则 |
| `config/agents/fleetops.yaml` | 新增 `local_execute_command` 到 allowlist |
| `infra/demo/compose.yaml` | gateway-01 nginx.conf mount 从 `:ro` 改为 `:rw` |
| `infra/demo/images/node/fleetops-restore-nginx-config.sh` | bind mount 原地恢复；Nginx 启动分支脱离 SSH 标准流 |
| `design_guidelines/顶层设计/FLEETOPS_PRODUCT_BLUEPRINT.md` | 更新 Phase 4 描述和 MVP 完成定义 |

## 14. 风险与缓解

| 风险 | 缓解 |
|---|---|
| 真实 LLM API 不稳定 | 对话转录自动保存；失败后重试 |
| 本地命令异步轮询造成无限等待 | Doom-loop 检测 + 全局硬超时；Agent 观察输出变化 |
| 路径提取不全面，或工作区内命令产生非文件副作用 | 路径分析只是软件治理层而非 OS sandbox；Phase 4.5 增加副作用分类、默认审批/拒绝和系统级隔离边界说明 |
| 步骤级审批使 ActionPlan 模型复杂化 | 保持哈希覆盖全量步骤不变；执行层简单跳过未批准步骤 |
| Docker 环境资源不足 | 只 3 个故障，每次注入 1 个 |

## 15. 与后续阶段的关系

Phase 4 结束后先进入 Phase 4.5：

- **Phase 4 已完成**：保留两个通用任务和三个故障的验收证据，不回写为“未通过”
- **Phase 4.5 当前任务**：优先修复本地副作用分类、结果合同、Session 进程生命周期和执行参数冻结，再处理脱敏、审批与局部分层
- **Phase 4.5 完成后**：进入 RAG、持久化 Session、事件记忆和更多协议 Tool 等 MVP 后能力阶段

无论结果如何，Phase 4 的对话转录和评判记录将成为作品展示和后续改进的核心素材。
