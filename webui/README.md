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
npm.cmd run test:e2e
```

## Desktop development

`npm.cmd run desktop:dev` loads the same Vite URL as the browser. Allowed
differences are limited to the operating-system title bar, window border,
scrollbar rendering, and fractional-DPI rounding. See
[`DESKTOP_ADAPTATION.md`](DESKTOP_ADAPTATION.md).

## Acknowledgements

- [`agent-chat-ui`](https://github.com/langchain-ai/agent-chat-ui) for UI and interaction inspiration across the chat surface.
