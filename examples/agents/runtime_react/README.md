# RuntimeReActAgent teaching example

This example demonstrates how to build a tool-using Agent without adding a
second Agent loop. `WorkflowRunner` owns the explicit route:

```text
reason -> act -> reason -> finalize
```

Every model call goes through `NodeContext.call_llm()`. Every model-proposed
tool call becomes a `ToolCallIntent` and goes through the configured
`ToolGateway`. Conversation history is owned by the CLI and passed explicitly
to each new run; the Agent instance remains stateless.

The example is intentionally outside the `fleetops` package. It is a local
learning and smoke-test program, not a second FleetOps product Agent.

## Run

Configure the LLM endpoint variables in the project `.env`, then start ordinary
conversation without tools:

```powershell
.\.venv\Scripts\python.exe examples\react_chat.py --no-tools
```

For the governed `calculator_evaluate` tool, first confirm provider Function Calling
with the existing smoke procedure and set:

```text
FLEETOPS_LLM_TOOL_CALLING=true
```

Then run:

```powershell
.\.venv\Scripts\python.exe examples\react_chat.py
```

One-shot mode is also available:

```powershell
.\.venv\Scripts\python.exe examples\react_chat.py --no-tools -q "Hello"
```

Interactive commands are `/clear`, `/help`, `/exit`, `/quit`, and `/q`.
