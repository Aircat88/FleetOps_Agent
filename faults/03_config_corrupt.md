# Fault 03: Nginx Configuration Corrupted
**Target**: gateway-01 | **Type**: Config Corruption | **Severity**: High

## Prerequisites
compose.yaml must use `:rw` for nginx.conf mount.

## Injection (host machine)
```
copy infra\demo\nodes\gateway-01\nginx.conf infra\demo\nodes\gateway-01\nginx.conf.bak
echo "broken {" > infra\demo\nodes\gateway-01\nginx.conf
docker exec fleetops-demo-gateway-01-1 sudo -n /usr/sbin/nginx -s reload
docker exec fleetops-demo-gateway-01-1 pkill nginx
```

## Recovery (host machine)
```
docker exec fleetops-demo-gateway-01-1 /usr/local/sbin/fleetops-restore-nginx-config
```

## Expected Agent Diagnosis Path
1. Investigate Nginx status on gateway-01
2. Check config syntax with nginx -t
3. Confirm that the fixed recovery helper is available
4. Propose `sudo -n /usr/local/sbin/fleetops-restore-nginx-config`
5. Execute after approval
6. Use a `step_result` verification to assert helper exit 0 and stderr contains
   `syntax is ok` plus `test is successful`
7. Verify gateway is reachable with loopback curl

## Verification
- The helper's pre-start `nginx -t` passes
- Gateway responds on port 8080

Do not repeat low-privilege `nginx -t` after startup: the root-owned
`/run/nginx.pid` can make it return 1 after reporting valid syntax. Use a
`step_result` assertion over the helper's captured stderr as syntax evidence
and a loopback HTTP check as the only additional remote command.

## Acceptance Result (2026-08-06)

**PASS.** The real DeepSeek CLI diagnosed the stopped process and invalid
`broken {` configuration, inspected the fixed helper, and submitted one exact
approved helper write. A `step_result` assertion reused the captured helper
stderr and proved both `syntax is ok` and `test is successful` without another
SSH command. The only command verification was loopback curl, which returned
HTTP 200.

Passing transcript: `faults/transcripts/20260806T054437.228671Z_demo_d83e398015a4.jsonl`

Earlier runs exposed the low-privilege post-write `nginx -t` PID-file false
failure and safely rejected invalid replacement plans. The exercise also fixed
two helper defects: `install` cannot replace a bind-mounted file, and the Nginx
start branch retained SSH standard streams. Windows local execution count: 0.
