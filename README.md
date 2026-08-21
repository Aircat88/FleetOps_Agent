# FleetOps Agent

FleetOps is a persistent single-Agent task runtime. It can answer directly,
plan and edit files in one workspace, run governed local commands, fetch public
web content, and combine SSH/SFTP work across an explicitly selected machine
scope. Remote operations are capabilities on the same Agent loop, not a
separate operations workflow.

The supported product entry point is:

```powershell
.\.venv\Scripts\fleetops-console.exe --environment demo
```

New Sessions use approval-required mode. Each concrete side effect is frozen as
one immutable PreparedAction before policy evaluation. High-risk actions pause
on an Interaction bound to that exact action hash; approval resumes the same
object without rebuilding model arguments. Full-auto mode skips eligible pauses
only inside the frozen workspace and machine scope.

Session, Run, Message, ToolCall, PreparedAction, Interaction, Receipt,
VerificationFact, usage and Artifact metadata are stored in SQLite under the
application data directory.
Complete sanitized outputs are stored as Artifacts outside the project. The
Console can list and resume Sessions after restart, inspect usage and storage,
export a Session, and perform explicitly confirmed correlated cleanup. JSONL
Transcript, Audit and Runtime Trace files are projections, not recovery sources.

Typical tasks include:

- direct questions that need no Tool;
- local coding work using bounded read/search/edit/patch and verification;
- public URL retrieval with bounded model previews and complete Artifacts;
- mixed local, SFTP and SSH work over selected machines.

Credentials are resolved only by the Credential Store and remote adapter.
Credential payloads must not enter model messages, Transcript, Audit, SQLite or
Artifacts. The current SSH product connection uses `known_hosts=None`; server
identity is therefore not verified and the connection is vulnerable to active
interception. Use only on networks where that risk is acceptable.

## Development

### FleetOps WebUI

The Phase 7 browser console is local-only and binds to `127.0.0.1`:

```powershell
.\.venv\Scripts\fleetops-console.exe webui --environment demo --port 8765
```

Open `http://127.0.0.1:8765`. For frontend work, run the Vite app in a second
terminal from `webui`:

```powershell
npm.cmd install
npm.cmd run dev
```

The production bundle is emitted to `fleetops/webui/dist` and is included in
the Python package. The Electron development shell loads the same Vite page:

```powershell
npm.cmd run desktop:dev
```

The first release keeps Apps, Automations, Skills, and provider/channel pages
visible as read-only unsupported placeholders. It does not expose the Gateway
outside the local machine.

From the repository root, the repeatable baseline is:

```powershell
.\scripts\test.ps1
```

The direct gates are:

```powershell
.\.venv\Scripts\python.exe -m pytest tests/unit -q
.\.venv\Scripts\python.exe -m pytest tests/contract -q
.\.venv\Scripts\python.exe -m pytest tests/e2e -q
.\.venv\Scripts\lint-imports.exe
```

Docker SSH/SFTP tests are isolated behind the `integration` marker and require
the demo environment:

```powershell
.\.venv\Scripts\python.exe -m pytest -m integration
```

See `fleetops/console/README.md` for Console commands and
`infra/demo/README.md` for the local four-machine fixture.
