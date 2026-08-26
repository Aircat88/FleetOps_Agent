# ADR-0002: Phase 10 只读工具能力对齐

## 决策

产品运行时新增结构化本机只读执行、声明式验证、LSP 查询和外部搜索；远端检查统一使用受管服务器范围内的 direct SSH 只读命令。Inventory、远端受控写命令和 SFTP 不再作为产品 Tool 暴露。

## 能力边界

- 本机只读命令仅接受受限命令集合，不接受管道、重定向或任意 PowerShell 脚本。
- 验证仅执行工作区 `fleetops.verification.json` 中声明的命令。
- LSP 仅执行 definition、references、hover、symbol 等查询。
- 搜索凭据只通过安全凭据存储按引用解析，结果作为可审计来源返回。
- 远端命令必须先通过受管主机信任与 Session 冻结范围校验，且只允许 readonly argv。

## 协议与权威来源

本机命令使用 local shell；验证使用 verification catalog；代码智能使用 LSP JSON-RPC；搜索使用 provider adapter；远端检查使用 shell argv 和 `RemoteScopeContext`。各 Tool 不读取 YAML Inventory 或明文远端凭据。

## 反事实与删除条件

将任一能力替换为提示词、Skill 或 Adapter 描述都无法产生可验证的执行边界、结构化事实和审计记录。若上游运行时已提供等价的受治理协议，或某一能力长期没有有效任务与验证证据，应将对应 Tool 合并或删除。

## 验证

覆盖 `tests/unit/phase10/test_tool_enhancements.py`、`tests/integration/test_phase10_direct_ssh.py`、工具注册表测试及 Web UI 端到端测试。
