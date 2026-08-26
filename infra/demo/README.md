# FleetOps local Docker diagnosis demo


This environment simulates four logical Linux hosts on Docker Desktop's WSL2
backend:

```text
gateway-01 (Nginx :8080)
       |
       +--> app-01 (order-service :8080)
       +--> app-02 (order-service :8080)
                    |
                    +--> data-01 (Redis :6379)
```

The FleetOps controller remains on Windows and reaches SSH through loopback
ports 2221-2224. No SSH or service port is exposed to the LAN. Containers are
unprivileged, use key-only SSH by default, share one image, and are each
limited to 256 MB, 0.5 CPU, and 128 processes.

The SSH identity remains the non-root `fleetops` user. The demo exposes two
different, real service-management mechanisms so a model must inspect the host
instead of relying on one baked-in command:

- application nodes run `order-service` in a user-owned Supervisor instance;
  `fleetops` can inspect and restart it with the node's `supervisorctl` client;
- the gateway remains root-owned Nginx and grants only the exact OS-level
  `nginx -s reload` operation through sudoers. There is no root SSH and no
  wildcard sudo permission. The gateway is the sole node without Docker's
  `no-new-privileges` flag because that flag disables setuid-based sudo; its
  privilege boundary is the exact sudoers command plus non-root SSH.

These permissions are an independent containment boundary. They do not bypass
FleetOps parsing, Policy, exact-plan approval, authorization, or Audit.

## Prerequisites

- Docker Desktop using the WSL2 Linux engine.
- Windows OpenSSH Client (`ssh` and `ssh-keygen`).
- Docker context `desktop-linux`.

Do not install a second Docker daemon inside Ubuntu WSL. This project uses the
Docker Desktop engine from Windows.

On a 16 GB Windows host, the recommended WSL2 ceiling is provided in
`wslconfig.example`. Install it once and restart WSL/Docker Desktop:

```powershell
Copy-Item .\infra\demo\wslconfig.example $HOME\.wslconfig
wsl --shutdown
```

The setting limits all WSL2 distributions together to 6 GB RAM, 6 logical
processors, and 2 GB swap. Save any work running inside WSL before shutdown.

## First initialization

From PowerShell in the repository root:

```powershell
.\scripts\demo-init.ps1
```

For a local password-authentication exercise, pass the password only at
initialization time. The initialization script sends it to the running local
containers through standard input; it is not written to the repository,
Compose configuration, or container environment. This weakens the demo's
default key-only posture and must not be used for production hosts:

```powershell
.\scripts\demo-init.ps1 -SshPassword '<local-demo-password>'
```

The script creates demo-only SSH material below `.fleetops/demo`, builds the
shared image, starts all nodes, and verifies connectivity. The current FleetOps
adapter intentionally connects with `known_hosts=None`; generated host-key files
are fixture diagnostics, not a product identity guarantee. This is vulnerable
to active interception and is suitable only for the local loopback demo.
Credentials, Session databases, Artifacts, Audit and Trace data are local and
ignored by Git.

## Daily commands

```powershell
.\scripts\demo-up.ps1
.\scripts\demo-status.ps1
.\scripts\demo-down.ps1
```

The gateway is available only on <http://127.0.0.1:18080/>. Inventory is stored
in `infra/demo/inventory/demo.yaml`.

## Run the FleetOps Operator Console

Install the declared Python dependencies in the project virtual environment and
configure the LLM endpoint values from `.env.example`. Then start the single
supported product Console from the repository root:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\fleetops-console.exe --environment demo
```

The controller resolves targets from Inventory, resolves passwords or keys only
at the Credential Store/adapter boundary, and writes SQLite Session facts,
sanitized Artifacts, mandatory Audit, and optional Runtime Trace data under the
configured application data directory. Use `/machines` and `/scope` before a
remote task, then the TaskPlan and exact ActionPlan commands described in the
Console README. Toggle menu option 2 to inspect LLM boundaries, Tool Specs, and
Runtime events through the same production Session path.

To delete the demo host-key volumes and rebuild the trust state:

```powershell
.\scripts\demo-reset.ps1 -Force
```

## Resource behavior

The four service limits total 1 GB RAM and 2 logical CPUs. Runtime usage is
normally much lower because image layers are shared. Image builds can briefly
use more CPU and memory than the running service limits. Stop the environment
when it is not needed; exiting Docker Desktop and running `wsl --shutdown`
releases the WSL VM as well.

## systemd boundary

These are Linux containers, not full virtual machines. They intentionally do
not run privileged systemd containers. The demo exercises real SSH, processes,
ports, logs, Nginx, application instances, Redis, and network topology.
Systemd command rendering belongs in isolated contract tests or a real Linux
integration host.

## Troubleshooting image downloads

Docker Desktop may inherit a manually configured local HTTP proxy. If a build
reports that a `127.0.0.1` proxy port refused the connection, start the proxy
application configured in Docker Desktop or update Docker Desktop's proxy
settings. Do not add an insecure registry or disable TLS verification.
