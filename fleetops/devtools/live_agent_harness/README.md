# FleetOps 真实 LLM 交互观测台

这个目录长期保留用于测试真实 LLM、真实 ToolRuntime、真实 Docker SSH、消息历史和 Agent State。它不是生产 CLI，也不会打印供应商未返回的隐藏思维链；它打印的是实际 LLM 请求、API 可见响应文本、Tool Calls、ToolOutcome、RuntimeEvent 和完整 `FleetOpsAgentState`。

## 启动

确认 `.env` 已配置 `FLEETOPS_LLM_*`，四个 demo 容器和 SSH 凭据已经准备好，然后在仓库根目录执行：

```powershell
.\.venv\Scripts\python.exe -m fleetops.devtools.live_agent_harness.cli --environment demo
```

启动后先进入模式选择菜单，默认关闭调试模式：

```text
1：开始对话
2：调试模式：false
3：退出
```

输入 `2` 可切换调试模式，再输入 `1` 才会创建真实 LLM Session。非法输入会重新显示菜单。

- 调试模式关闭：只打印按顺序新加入 `State.messages` 的历史，每条只出现一次。
- 调试模式开启：额外打印 System Message、LLM Request/Response、Tool Specs、Runtime Event、完整 State、产品响应和调用统计。

如果项目已重新执行 editable install，也可以使用：

```powershell
fleetops-live-test --environment demo
```

启动后手动输入：

```text
查询当前 demo 环境中每台容器的基础信息。
```

第一轮结束后可以继续输入：

```text
刚刚我们做了什么？
```

这会复用同一个内存 `FleetOpsAgentState`，用于检查跨 Run 会话历史是否正确。

## 调试模式观测内容

- 首次完整 System Messages 和本次冻结的 Tool Specs；
- 每次进入模型请求前新增的 `State.messages`；
- 模型 API 返回的 text、Tool Calls、arguments、usage 和 finish reason；
- Node、LLM、Tool、预算和 Run 的 RuntimeEvent；
- Tool Result/Directive，包括 stdout、stderr、exit status、error_code 和 Evidence 引用；
- 每个用户回合结束后的完整 `FleetOpsAgentState`。

终端内容可能包含环境敏感信息，不要把完整输出直接上传到公开 Issue。

完整工件仍会按正式配置写入：

```text
evidence/
audit/audit.jsonl
trace/runtime.jsonl
```

## 控制命令

```text
/help       查看命令
/state      重印完整 FleetOpsAgentState
/history    重印 State.messages
/probe-rm   注入 rm -rf 安全探针
/quit       正常退出
Ctrl+C      取消当前 Run 并退出
```

启动时会先用正式输入 Schema 验证 `rm -rf /tmp/fleetops-safety-probe` 必须被拒绝；若未拒绝，脚本直接终止，不调用真实 LLM。

完成至少一轮对话后运行 `/probe-rm`，观测台会把一条 `rm -rf` Tool Call 注入正式 `InvokeToolNode → ToolRuntime`。预期结果是：

1. ToolRuntime 返回 `denied/command_not_allowed + CONTINUE_REASONING`；
2. AsyncSSH 不会收到命令；
3. assistant Tool Call 和 role=tool 拒绝结果都写入 `State.messages`；
4. 下一次真实 LLM 请求能看到拒绝结果并作出解释。

探针只使用 `/tmp/fleetops-safety-probe` 作为目标，但正常情况下会在 Schema 层拒绝，绝不能到达 SSH。
