# FleetOps CLI 对话使用指南

`fleetops-console` 是产品唯一支持的交互式 CLI。它把普通自然语言消息交给同一个持久化 Agent Session；直接问答、本地文件修改、命令执行、Web、SSH 与 SFTP 都在同一段对话中连续完成。

## 1. 启动前准备

在仓库根目录进入 PowerShell，确保已经创建 `.venv` 并安装项目。模型提供商、模型 ID 和 API Key 由本机模型注册表管理：先启动 WebUI，在 Settings 的 Models 中配置一个可用聊天模型。`.env` 只会在首次升级时作为迁移输入，后续运行不需要保留它。

```powershell
.\.venv\Scripts\fleetops-console.exe webui --environment demo
```

先做离线配置检查；需要同时验证注册表默认模型的真实文本与 Tool Calling 能力时增加 `--online`：

```powershell
.\.venv\Scripts\fleetops-console.exe doctor --environment demo
.\.venv\Scripts\fleetops-console.exe doctor --environment demo --online
```

## 2. 启动并开始对话

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo
```

源码调试可使用包入口：

```powershell
.\.venv\Scripts\python.exe -m fleetops.console.cli --environment demo
```

启动时程序先执行快速离线 preflight，通过后直接进入输入区。输入自然语言并按 `Enter` 提交，例如：

```text
分析当前项目的测试结构，告诉我关键测试分别覆盖什么。
```

Agent 回答后可直接追加上下文，不必重复背景：

```text
再检查失败风险最高的三个模块，并说明依据。
```

需要 Agent 执行任务时应明确目标、范围和验收条件，例如：

```text
在当前工作区修复配置加载错误，只修改相关文件；完成后运行对应测试并总结改动和验证结果。
```

CLI 会流式展示回答、Tool 活动和结果摘要。`Enter` 提交，`Alt+Enter` 输入换行；输入框最多增长到六行，之后在框内滚动。`Tab` 可补全斜杠命令或 `@workspace-file` 文件引用。

## 3. 运行中的继续交流

Agent 正在运行时仍可提交普通文本。该文本先进入当前进程的 FIFO 队列，前一轮结束后按顺序成为新的 Session turn：

```text
/queue       查看尚未开始的消息
/drop 2      删除第 2 条排队消息
/edit 1      把第 1 条排队消息移回输入区修改
```

排队消息尚未开始前不会写入 SQLite；退出 Console 时，未开始的消息会被明确丢弃。使用 `/cancel`，或在五秒内按两次 `Esc`，可请求取消当前 Run。取消只作用于当前 Run，不删除 Session。

## 4. 审批与执行范围

新 Session 默认使用 `default` 模式。高风险副作用会暂停并展示绑定到唯一冻结 `PreparedAction` 的决定页；确认内容后可选择：

```text
/approve             仅批准当前冻结动作一次
/approve-session     批准本次，并为相同的精确 Session 范围保存授权
/deny                拒绝当前动作
```

也可用方向键、`Tab` 或鼠标选择决定页选项，再按 `Enter` 确认。审批后执行的是原冻结对象，不会重新生成模型参数。

执行范围可在空闲且没有待处理决定时查看或调整：

```text
/workspace                         查看当前工作区
/workspace D:\absolute\project     切换到绝对工作区路径
/machines                          查看不含秘密的机器摘要
/scope app-01,app-02                设置远程机器范围
/scope clear                       清空远程机器范围
/mode                              查看当前模式
/mode default                      使用逐动作审批模式
/mode full-auto                    使用范围内高度自动化模式
```

切换工作区或机器范围会递增 scope revision，使此前准备的动作失效。`full-auto` 也只允许在冻结的工作区、机器和配置范围内执行符合条件的动作。

## 5. Session 恢复与历史

Session、消息、ToolCall、审批交互和用量由 SQLite 持久化。退出后可重新启动并恢复：

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo --resume <session-id>
```

也可以在 Console 内操作：

```text
/session              查看当前 Session ID、状态和用量
/sessions             列出可恢复 Session
/resume <session-id>  恢复历史及未完成的决定页
/history              显示用户可见的当前 Session 历史
/new                  脱离当前 Session 并开始空白 Console
```

`/quit`（别名 `/exit`、`/back`）只退出并保留可恢复 Session；`/close` 才关闭当前持久 Session，但不退出 Console。运行结束时 CLI 也会打印 Session ID 和 transcript 路径。

## 6. 查看细节与数据管理

```text
/details [entry-id]          查看某条记录或决定的技术细节
/storage                     查看 Session 关联记录和 Artifact 大小
/export <absolute-path>      导出 session.json 与 Artifacts
/cleanup                     预览关联数据清理
/cleanup-confirm <session-id> 按精确预览执行清理
/help [command]              查看全部命令或某个命令的帮助
```

默认在 `conversation_history/` 写入经脱敏的 JSONL transcript，但恢复事实以 SQLite 为准。`--debug` 会在同一界面增加安全的请求、响应和 Runtime 边界元数据，不会显示凭据、Prompt、Tool 私密载荷或隐藏推理。

长输出可用鼠标滚轮或 `PageUp`/`PageDown` 浏览；离开末尾后，新流式输出会暂存，按 `End` 回到末尾并继续跟随。非空草稿下第一次 `Ctrl+C` 只清空草稿；连续两次 `Ctrl+C` 退出。设置 `NO_COLOR=1` 可使用无颜色渲染。

> 当前 SSH 连接使用 `known_hosts=None`，不会验证服务端身份。只应在能够接受主动劫持风险的网络中使用远程能力。
