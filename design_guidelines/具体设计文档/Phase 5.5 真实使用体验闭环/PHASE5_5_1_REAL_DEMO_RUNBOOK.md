# Phase 5.5.1 真实 Demo 运行记录

## 前置条件

- 从 `.env.example` 配置真实 OpenAI-compatible Provider，不提交凭据。
- 使用临时 workspace，不连接 SSH 生产目标。
- 确认 `doctor` 只显示 `configured/missing`，不显示 API key 或响应正文。

## 自动 Smoke

```powershell
.\scripts\smoke_phase55_real_provider.ps1
```

脚本依次验证在线 text/tool stream、Fake 端到端 delta、真实问答、本地临时文件
任务、FIFO 排队、取消和取消后继续。脚本保留临时目录，便于检查 SQLite、Trace、
Audit、Transcript、`result.txt` 和 Change Ledger。

## 人工按键检查

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo
```

1. 提交长回答，记录首个 delta 是否在完整回答前出现。
2. Run 活跃时提交两条普通输入，用 `/queue` 确认顺序，再用 `/drop 2` 删除第二条。
3. 连续两次按 `Esc`，记录最后一个新 delta 到停止输出的延迟，要求不超过 1 秒。
4. 让任务进入 TaskPlan 或 ActionPlan 等待态，确认队列不自动越过决定页。
5. 用 `/quit` 退出，重启后 `/resume <session-id>`，确认已完成/已取消 Run 不显示为 running。

## 结果模板

```text
date/time:
provider/model:
workspace:
online doctor: pass/fail
first delta latency:
cancel latency:
queue order: pass/fail
approval blocker: pass/fail
restart recovery: pass/fail
local task verification: pass/fail
secret scan: pass/fail
notes:
```

## 2026-08-09 开发机记录

```text
provider/model: configured OpenAI-compatible / deepseek-v4-pro
workspace: repository-local temporary workspace
offline doctor: pass (SSH host identity warning retained)
online text stream: pass
online tool-call probe: fail (HTTP 400, invalid_request_error)
fake end-to-end stream/cancel/queue: pass
non-integration tests: 272 passed, 5 deselected
Import Linter: 2 kept, 0 broken
compileall: pass
full real Agent task smoke: not run because the required tool-call probe failed
```

结论：实现门禁通过，但当前 Provider/model 配置尚不满足 Phase 5.5.1 的真实 ToolCall
能力门禁。不得把本次记录标记为完整真实 Demo 通过；更换或修正支持 Chat
Completions streaming tool calls 的模型配置后，重新运行 PowerShell smoke。

## 2026-08-10 DeepSeek ToolCall 兼容修复

```text
required + 32 tokens: HTTP 400 invalid_request_error
explicit auto + 64 tokens: request accepted, arguments truncated, finish=length
omitted tool_choice + 64 tokens: request accepted, arguments truncated, finish=length
explicit auto + 256 tokens: pass, 10 argument deltas, {"value":"probe"}, finish=tool_calls
doctor --online after fix: pass
non-integration tests after fix: 273 passed, 5 deselected
Import Linter after fix: 2 kept, 0 broken
```

修复结论：`deepseek-v4-pro` 的 ToolCall 能力可用，之前的失败不是 API key、模型 ID
或 stream adapter 故障。Doctor 不再使用 DeepSeek 不支持的强制 ToolCall，而是按生产
Agent 的真实 `auto` 语义，通过明确提示验证模型确实选择指定诊断 Tool。文本和 Tool
probe 均使用 256 token 有界预算，避免 reasoning 消耗预算后截断可见文本或 JSON。
