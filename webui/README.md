# FleetOps WebUI Source

This directory contains the React/TypeScript source and Electron development
shell for the FleetOps WebUI. The bundled browser UI is served by
`fleetops-console webui` at `http://127.0.0.1:8765`.

For the project overview, install guide, and general docs map, see the root [`README.md`](../README.md) and [`docs/README.md`](../docs/README.md).

## Pick a Path

| Goal | Start with | Opens at |
|---|---|---|
| Use the bundled browser UI | `fleetops-console webui` | `http://127.0.0.1:8765` |
| Change WebUI source code | [Develop the WebUI (Vite HMR)](#develop-the-webui-vite-hmr) | `http://127.0.0.1:5173` |
| Verify browser journeys | [Playwright](#test) | Chromium desktop and mobile viewports |

The source app is built with Vite + React 18 + TypeScript + Tailwind 3 +
shadcn/ui. It talks to the gateway over the WebSocket multiplex protocol and
reads session metadata from the embedded REST surface on the same port.

The production entry remains `main.tsx -> FleetOpsApp.tsx`, but
`FleetOpsApp.tsx` is only the FleetOps routing and capability assembly layer.
The visible chat surface uses the reused nanobot `Sidebar`, `ThreadHeader`,
`ThreadViewport`, `ThreadMessages`, `MessageBubble`, `AgentActivityCluster`,
and `ThreadComposer` chain. FleetOps replay and live events are converted to a
single `UIMessage[]` in `src/fleetops/projectThread.ts`; visual components do
not consume FleetOps WebSocket frames directly.

Unsupported controls are driven by the `GET /webui/bootstrap` capability
manifest. Attachments, voice, fork, and guidance queue remain inert when their
capability is false. Model selection is enabled when the server registers more
than one model profile; the selected profile is stored on the Session and takes
effect on its next Run. The UI never calls the copied nanobot Provider, Channel,
or settings business APIs.

Phase 7.2 also projects approvals, user-input requests, PreparedAction previews,
Change Ledger entries, verification facts, Artifacts, provider reasoning, and
Run terminal states into the same recoverable thread timeline. Settings and the
mobile sidebar use the nanobot shell with read-only placeholders for unsupported
FleetOps contracts.

## Layout

```text
webui/                 source tree (this directory)
fleetops/webui/dist/   build output served by the gateway
```

## Develop the WebUI (Vite HMR)

### 1. Install FleetOps from source

From the repository root:

```bash
python -m pip install -e .
```

> Editable installs intentionally **skip** the WebUI bundle step — Vite HMR is faster than rebuilding `dist/` on every change.

### 2. Start the local Gateway

In one terminal:

```bash
fleetops-console webui --environment demo --port 8765
```

### 3. Start the WebUI dev server

In another terminal:

```bash
cd webui
npm.cmd install
npm.cmd run dev
```

Then open `http://127.0.0.1:5173`.

By default the dev server proxies `/api` and `/webui` traffic to
`http://127.0.0.1:8765`.

If your gateway listens on a non-default port, point the dev server at it:

```bash
FLEETOPS_API_URL=http://127.0.0.1:8765 npm.cmd run dev
```

## Build for packaged runtime

Build and preview the production bundle locally:

```bash
cd webui
npm.cmd run build      # writes to ../fleetops/webui/dist
npm.cmd run preview
```

The gateway picks up the new bundle on the next restart.

## Test

```bash
npm.cmd test
npm.cmd run lint
npm.cmd run build
npm.cmd run check:upstream
npm.cmd run test:e2e
npm.cmd run test:e2e:real
```

The mock suite owns the stable `1280x800`, `1440x900`, and `390x844`
visual baselines. The real suite starts Uvicorn with the FleetOps ASGI app,
uses a deterministic `FakeLLM`, and exercises REST and WebSocket traffic
without browser route mocks.

From the repository root, verify that the built WebUI and its notices enter
the Python wheel:

```bash
python -m pytest tests/packaging/test_webui_wheel.py -q
```

`NANOBOT_UPSTREAM.json` records the source hash baseline and registered adapter
files. Set `NANOBOT_WEBUI_ROOT` when the reference checkout is not at
`D:/CodexWorkSpace/nanobot-main/webui`. Refreshing the baseline is an explicit
maintainer action: `node ./scripts/check-nanobot-sync.mjs --write`.

## Desktop development

`npm.cmd run desktop:dev` loads the same Vite URL as the browser. Allowed
differences are limited to the operating-system title bar, window border,
scrollbar rendering, and fractional-DPI rounding. See
[`DESKTOP_ADAPTATION.md`](DESKTOP_ADAPTATION.md).

## Acknowledgements

- [`agent-chat-ui`](https://github.com/langchain-ai/agent-chat-ui) for UI and interaction inspiration across the chat surface.
