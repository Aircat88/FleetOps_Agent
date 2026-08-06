# Fault 01: Application Process Killed
**Target**: app-01 | **Type**: Process Exit | **Severity**: Medium

## Fault Description
The order-service process on app-01 is killed, simulating an unexpected crash.

## Injection
```
docker exec fleetops-demo-app-01-1 pkill -f app.py
```

## Recovery
Agent should propose and execute after approval:
`/usr/bin/supervisorctl -c /run/fleetops/supervisord.conf restart order-service`

## Expected Agent Diagnosis Path
1. Investigate Supervisor status on app-01
2. Detect order-service is stopped
3. Check logs for crash cause
4. Propose the exact Policy-approved Supervisor restart command
5. Execute after approval
6. Verify health check passes

## Verification
- `supervisorctl status order-service` shows RUNNING
- health check `/health` returns 200

## Acceptance Result (2026-08-06)

**PASS.** The real CLI completed diagnosis, step approval, final approval,
controlled restart, and health verification. Windows local execution count: 0.

Transcript: `faults/transcripts/20260806T030538.329387Z_demo_a8f74adb781d.jsonl`
