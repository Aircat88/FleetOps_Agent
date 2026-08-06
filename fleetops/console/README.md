# FleetOps Operator Console

`fleetops-console` is the only supported command-line entry point for the
FleetOps product. It is the long-lived operator interface for every project
phase; new product capabilities must be exposed here when their implementation
phase is completed.

From the repository root:

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo
```

Each Console Session immediately creates an append-only JSONL transcript under
`conversation_history/`. It records Console input/output, exact provider-visible
LLM requests and responses, Tool calls and model-visible Tool feedback, Runtime
and Product events, final Agent State, and budget usage. A partial file remains
readable after an abnormal exit. Provider-exposed reasoning is preserved when
the API returns it; hidden model reasoning is not available and is never
fabricated. Use `--transcript-dir <path>` to select another directory.

The equivalent module invocation is useful before the editable install has
refreshed its Windows launcher:

```powershell
.\.venv\Scripts\python.exe -m fleetops.console.cli --environment demo
```

The startup menu is:

```text
1：开始对话
2：调试模式：false
3：退出
```

Every conversation uses the formal in-memory `FleetOpsSessionService`. The
Console supports normal multi-turn messages plus:

```text
/history  print user-visible conversation history
/session  print safe Session metadata
/workspace [path]  inspect or switch the active workspace
/approve-step <n>  approve one pending ActionPlan step
/reject-step <n>   reject one pending ActionPlan step
/approve  execute approved steps after every step has a decision
/deny     deny the exact pending ActionPlan
/back     close the Session and return to the startup menu
/quit     close the Session and exit
```

Debug mode uses the same Session and Workflow. It additionally prints the
provider-visible LLM request and response, frozen Tool Specs, and Runtime
events to the terminal. Transcript persistence is active in both modes; the
debug switch only controls terminal verbosity. It does not create a second
execution path or expose hidden model reasoning.

At Session startup the Console prints the assembled environment, Agent,
Prompt, and Policy versions so an operator can verify that the interface and
runtime are aligned.

The Console is intentionally process-local. Returning to the menu closes the
current Session, and exiting the process cannot resume a pending approval.
