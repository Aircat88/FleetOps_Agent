# FleetOps Operator Console

`fleetops-console` is the only supported product CLI:

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo
```

For source-tree debugging, use the package entry point:

```powershell
.\.venv\Scripts\python.exe -m fleetops.console.cli --environment demo
```

Startup runs a fast offline preflight and then enters the prompt directly. Use
`--debug` for safe boundary metadata in the same UI. Resume a Session directly
from the command line with:

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo --resume <session-id>
```

Validate configuration without starting a Session with:

```powershell
.\.venv\Scripts\fleetops-console.exe doctor --environment demo
.\.venv\Scripts\fleetops-console.exe doctor --environment demo --online
```

The online Tool probe uses the same `tool_choice=auto` semantics as the product
Agent and verifies that the model actually emits the expected complete call.

Running `fleetops\console\cli.py` directly currently works after an editable
install, but it is not a supported entry point because package resolution then
depends on the active environment.

The Console uses the SQLite-backed production Session path. A detailed JSONL
Transcript is written under `conversation_history/` by default, but recovery
always comes from SQLite. Debug mode shows only safe request/response and Runtime
boundary metadata in the same renderer; it does not expose prompt text,
credentials, Tool payloads, or hidden reasoning.

The main commands are:

```text
/history                     show user-visible history
/cancel                      cancel the active Run
/queue                       show local prompts waiting for the next turn
/drop <n>                    remove a queued prompt before submission
/edit <n>                    move a queued prompt back to the composer
/new                         detach and start a blank Console
/session                     show Session metadata and usage
/sessions                    list persistent Sessions
/resume <session-id>         restore a Session and pending decision page
/workspace [absolute-path]   inspect or replace the workspace scope
/machines                    list non-secret machine summaries
/scope [id1,id2|clear]       inspect or replace the machine scope
/mode [default|full-auto]    inspect or change the Session mode
/approve-plan                approve the current TaskPlan
/discuss-plan                return the TaskPlan to discussion
/reject-plan                 reject the TaskPlan and close the Session
/approve-step <n>            approve one remote ActionPlan step
/reject-step <n>             reject one remote ActionPlan step
/approve                     authorize the exact frozen ActionPlan once
/deny                        deny the exact frozen ActionPlan
/storage                     show correlated records and Artifact bytes
/export <absolute-path>      export session.json and Artifacts
/cleanup                     preview correlated cleanup
/cleanup-confirm <id>        execute cleanup after the exact preview
/details [entry-id]          show technical details for a decision or entry
/close                       confirm and close the persistent Session
/quit                        detach and exit; the Session remains resumable
/back                        deprecated alias for /quit
```

During a Run, ordinary submitted text is kept in a process-local FIFO and is
not written to SQLite until it starts. Press `Esc` twice within five seconds or
use `/cancel` to cancel the current Run. Queue draining pauses while a TaskPlan,
ActionPlan, or user-input decision is pending. Unstarted queue items are
discarded with an explicit message when the Console exits.

`Enter` submits, `Alt+Enter` inserts a newline, and the composer grows to six
rows before scrolling. `Tab` completes slash commands or `@workspace-file`
mentions and moves between decision choices. `PageUp`/`PageDown` scroll without
new output taking focus; `End` resumes following the latest output. Pressing
`Ctrl+C` clears a non-empty draft first. Press `Ctrl+C` twice to exit or `Esc`
twice within five seconds to request cancellation. Set `NO_COLOR=1` (or use a
`TERM=dumb` output) for the same content in a plain, color-free rendering.

TaskPlan approval starts execution but is not a wildcard authorization. In
default mode, a concrete effect may still pause on an ActionPlan. Full-auto mode
allows effects only while workspace, machine, configuration and TaskPlan scope
still match. Changing workspace or machines increments the scope revision and
returns execution to planning.

Session export contains SQLite facts and Artifact content. Cleanup first writes
a retryable tombstone, removes Artifact files, and only then deletes correlated
database records. Transcript and Audit files remain independent projections.
