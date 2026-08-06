# Phase 4 Demo Results

Date: 2026-08-06

## Overall Status

Phase 4 is **finally accepted**. Both general-purpose CLI demos and all three
Docker fault scenarios pass end to end under the real DeepSeek CLI. Automated,
Docker SSH, compilation, Compose, audit, and host-safety checks also pass.

## Automated Verification

| Area | Result | Evidence |
|---|---|---|
| Local process lifecycle | PASS | Incremental output, owner-scoped kill, hard timeout, and doom-loop termination are covered by tests and the UDP CLI run. |
| Workspace governance | PASS | Relative `working_directory="."` now resolves against the session workspace; external and traversal paths remain gated. |
| Step approval | PASS | Every step requires an explicit decision; stale revisions fail; rejected steps are filtered. |
| Console workflow | PASS | `/approve-step`, `/reject-step`, final `/approve`, revision propagation, and close behavior pass. |
| Startup configuration | PASS | Application build/close and deny-pattern startup checks pass. |
| Full suite | PASS | `235 passed`, including 4 real Docker SSH integration tests. |
| Compilation | PASS | `python -m compileall -q fleetops tests faults/run_phase4_cli_acceptance.py`. |
| Diff validation | PASS | `git diff --check`. |
| Compose | PASS | `docker compose -f infra/demo/compose.yaml config -q`; all four containers healthy. |

The final suite used repository-local pytest temp/cache directories and
`FLEETOPS_RUN_SSH_INTEGRATION=1`; all `235/235` tests passed.

## Manual General Demos

| Scenario | Status | Evidence |
|---|---|---|
| Tetris | PASS | Real DeepSeek CLI created and compiled `.trash/phase4-tetris-final/tetris_smoke.py` without launching the GUI. Transcript: `faults/transcripts/20260806T035316.217179Z_demo_554f86f9b764.jsonl`. |
| UDP | PASS | Real DeepSeek CLI created three standard-library scripts, compiled them, observed three loopback packets, and killed the tracked process tree. Transcript: `faults/transcripts/20260806T035919.443762Z_demo_9d2afc1f4616.jsonl`. |

Acceptance-only limits for real-model demos were 240 seconds wall time and 120
seconds per provider call. Production defaults remain unchanged. Failed and
partial artifacts remain recoverably stored under `.trash`.

## Docker Fault Demos

| Fault | Status | Evidence |
|---|---|---|
| 01 process killed | PASS | Agent diagnosed the stopped Supervisor program, produced the exact restart plan, received step and final approval, restored health, and performed no Windows local execution. Transcript: `faults/transcripts/20260806T030538.329387Z_demo_a8f74adb781d.jsonl`. |
| 02 file permission error | PASS | Agent diagnosed mode `000`, used the fixed helper with structured `sudo_non_interactive` elevation, ran the exact Supervisor command, and verified mode `755`, process presence, and HTTP 200. Transcript: `faults/transcripts/20260806T054100.609892Z_demo_b4ced0aadbf9.jsonl`. |
| 03 Nginx config corruption | PASS | Agent ran one exact helper write, formally asserted its captured `nginx -t` stderr through `step_result`, and ran only loopback curl as an additional verification; HTTP 200. Transcript: `faults/transcripts/20260806T054437.228671Z_demo_d83e398015a4.jsonl`. |

Fault 03 also exposed and fixed two deterministic helper defects: replacing a
bind-mounted config with `install` failed with `EBUSY`, and the Nginx start branch
kept the SSH channel open. The helper now overwrites the mounted file in place and
detaches Nginx standard streams. A strict loopback SSH regression returned in
172 ms, and independent syntax, HTTP 200, and container health checks passed.
Fault 02 exposed a Compose contradiction: app-02 had an exact NOPASSWD helper
rule but inherited `no-new-privileges:true`, so setuid sudo could never use it.
Only app-02 now overrides that flag; root SSH and wildcard sudo remain disabled.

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

- A low-privilege `nginx -t` after Nginx starts can fail on `/run/nginx.pid` even
  when syntax is valid. `step_result` now formalizes the helper's captured
  pre-start syntax evidence; loopback HTTP remains the independent health check.
- Sessions, approvals, and process ownership are process-local and cannot resume
  after Console restart.
- Local path analysis is intentionally conservative and can produce false
  positives for shell text which merely contains dangerous command tokens.
