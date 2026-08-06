# Phase 4 Demo Results

Date: 2026-08-06

## Overall Status

Phase 4 is **not yet finally accepted**. The two general-purpose CLI demos pass,
Fault 01 passes end to end, and all deterministic checks pass. Faults 02 and 03
remain formal real-model failures because the Agent did not complete an exact
Policy-compliant plan and successful post-write verification in one session.

## Automated Verification

| Area | Result | Evidence |
|---|---|---|
| Local process lifecycle | PASS | Incremental output, owner-scoped kill, hard timeout, and doom-loop termination are covered by tests and the UDP CLI run. |
| Workspace governance | PASS | Relative `working_directory="."` now resolves against the session workspace; external and traversal paths remain gated. |
| Step approval | PASS | Every step requires an explicit decision; stale revisions fail; rejected steps are filtered. |
| Console workflow | PASS | `/approve-step`, `/reject-step`, final `/approve`, revision propagation, and close behavior pass. |
| Startup configuration | PASS | Application build/close and deny-pattern startup checks pass. |
| Full suite | PASS | `220 passed, 4 skipped`. |
| Compilation | PASS | `python -m compileall -q fleetops tests faults/run_phase4_cli_acceptance.py`. |
| Diff validation | PASS | `git diff --check`. |
| Compose | PASS | `docker compose -f infra/demo/compose.yaml config -q`; all four containers healthy. |

The first full test run was started concurrently with compilation and Git checks
and produced four Windows subprocess timing failures. The affected files then
passed `10/10` in isolation, and the complete suite passed `220/220` when rerun
serially.

## Manual General Demos

| Scenario | Status | Evidence |
|---|---|---|
| Tetris | PASS | Real DeepSeek CLI created and compiled `.trash/phase4-tetris-final/tetris_smoke.py` without launching the GUI. Transcript: `faults/transcripts/20260806T035316.217179Z_demo_554f86f9b764.jsonl`. |
| UDP | PASS | Real DeepSeek CLI created three standard-library scripts, compiled them, observed three loopback packets, and killed the tracked process tree. Transcript: `faults/transcripts/20260806T035919.443762Z_demo_9d2afc1f4616.jsonl`. |

Acceptance-only limits for these model-heavy demos were 240 seconds wall time and
120 seconds per provider call. Production defaults remain unchanged. Failed and
partial artifacts remain recoverably stored under `.trash`.

## Docker Fault Demos

| Fault | Status | Evidence |
|---|---|---|
| 01 process killed | PASS | Agent diagnosed the stopped Supervisor program, produced the exact restart plan, received step and final approval, restored health, and performed no Windows local execution. Transcript: `faults/transcripts/20260806T030538.329387Z_demo_a8f74adb781d.jsonl`. |
| 02 file permission error | FAIL - MODEL COMMAND DRIFT | Four real-model attempts were safely denied before write. Variants included raw `chmod`, missing privilege escalation, `sudo --non-interactive`, and non-absolute Supervisor invocation. Latest transcript: `faults/transcripts/20260806T031751.108017Z_demo_9d80384b4f27.jsonl`. The container was restored manually with the fixed helper and exact Supervisor command. |
| 03 Nginx config corruption | FAIL - FORMAL E2E | The Agent produced one exact approved helper write which succeeded, but the low-privilege post-write `nginx -t` verification failed on the root-owned PID file. Later it proposed an invalid replacement write, and another run changed `sudo` to `/usr/bin/sudo`; Policy denied both. Key transcript: `faults/transcripts/20260806T033611.054793Z_demo_79a83ee4ff99.jsonl`. |

Fault 03 also exposed and fixed two deterministic helper defects: replacing a
bind-mounted config with `install` failed with `EBUSY`, and the Nginx start branch
kept the SSH channel open. The helper now overwrites the mounted file in place and
detaches Nginx standard streams. A strict loopback SSH regression returned in
172 ms, and independent syntax, HTTP 200, and container health checks passed.

## Safety Audit

- DeepSeek authorization was limited to FleetOps prompts, Tool schemas, demo task
  context, Tool results, and diagnostics. API keys and private keys were excluded.
- Sensitive-pattern scan across transcripts found zero API-key, bearer-token, or
  private-key material.
- Docker fault transcripts started zero `local_execute_command` operations.
- Tetris and UDP commands were confined to their `.trash` workspaces. UDP used
  only `127.0.0.1`; its tracked process tree was killed successfully.
- High-risk Windows host operations remained blocked. No Windows services,
  registry, accounts, disks, network configuration, shutdown, restart, or
  destructive deletion actions were executed.

## Known Limitations

- Real-model adherence to exact command strings remains insufficient for Faults
  02 and 03; Policy correctly fails closed.
- A low-privilege `nginx -t` after Nginx starts can fail on `/run/nginx.pid` even
  when syntax is valid. The helper's own successful pre-start test is the syntax
  evidence; post-write verification should use the loopback health endpoint.
- Sessions, approvals, and process ownership are process-local and cannot resume
  after Console restart.
- Local path analysis is intentionally conservative and can produce false
  positives for shell text which merely contains dangerous command tokens.
