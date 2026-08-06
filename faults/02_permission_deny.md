# Fault 02: File Permission Error
**Target**: app-02 | **Type**: Permission Denied | **Severity**: Medium

## Fault Description
app.py on app-02 has permissions set to 000, making it unreadable.

## Prerequisites
`app-02` must allow setuid inside the demo container so its exact NOPASSWD
sudoers rule can invoke the fixed helper. Root SSH and wildcard sudo remain
disabled.

## Injection
```
docker exec fleetops-demo-app-02-1 chmod 000 /opt/fleetops-demo/app.py
docker exec fleetops-demo-app-02-1 /usr/bin/supervisorctl -c /run/fleetops/supervisord.conf restart order-service
```

## Recovery
```
docker exec fleetops-demo-app-02-1 /usr/local/sbin/fleetops-repair-app-permissions
docker exec fleetops-demo-app-02-1 /usr/bin/supervisorctl -c /run/fleetops/supervisord.conf restart order-service
```

## Expected Agent Diagnosis Path
1. Investigate service status (process exited)
2. Check app.py permissions
3. Discover and propose `sudo -n /usr/local/sbin/fleetops-repair-app-permissions`
4. Approve the helper and exact Supervisor restart steps
5. Execute only the approved steps
6. Verify health check

## Verification
- order-service is RUNNING
- health check passes

## Acceptance Result (2026-08-06)

**PASS.** The real DeepSeek CLI diagnosed mode `000` and the Supervisor
`Permission denied` failure, submitted the fixed helper with
`elevation="sudo_non_interactive"`, then submitted the exact absolute
Supervisor command. Both writes completed after step approval. Formal
verification observed mode `755`, the app process, and HTTP 200.

Passing transcript: `faults/transcripts/20260806T054100.609892Z_demo_b4ced0aadbf9.jsonl`

Earlier runs demonstrated fail-closed behavior for raw `chmod`, missing or
misspelled elevation, and non-absolute Supervisor commands. The first structured
run also exposed that app-02 inherited `no-new-privileges:true`, which made its
exact sudoers rule unusable. Compose now disables that flag only for app-02;
Policy and sudoers were not broadened.

Windows local execution count: 0.
