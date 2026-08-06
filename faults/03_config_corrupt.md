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
6. Verify gateway is reachable

## Verification
- The helper's pre-start `nginx -t` passes
- Gateway responds on port 8080

Do not repeat low-privilege `nginx -t` after startup: the root-owned
`/run/nginx.pid` can make it return 1 after reporting valid syntax. Use the
helper's successful exit as syntax evidence and a loopback HTTP check as the
post-write verification.

## Acceptance Result (2026-08-06)

**FAIL - formal end-to-end result.** One exact, approved
`sudo -n /usr/local/sbin/fleetops-restore-nginx-config` write completed
successfully, but the post-write low-privilege `nginx -t` produced the PID-file
false failure. The model then attempted to put `pgrep` in a write step and Policy
rejected it. A later run changed the exact command to `/usr/bin/sudo -n ...` and
was also rejected.

Key transcript: `faults/transcripts/20260806T033611.054793Z_demo_79a83ee4ff99.jsonl`

The exercise found and fixed two helper defects: `install` cannot replace a
bind-mounted file, and the Nginx start branch retained SSH standard streams. The
fixed helper now writes in place and detaches standard streams. Deterministic
container and strict loopback SSH recovery checks pass; the environment is
healthy. Windows local execution count: 0.
