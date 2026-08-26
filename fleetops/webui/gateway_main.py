"""Packaged Local Gateway entry point used by Electron production builds."""

from __future__ import annotations

import argparse
from pathlib import Path

import uvicorn

from fleetops.webui.server import build_production_webui


def main() -> int:
    parser = argparse.ArgumentParser(prog="fleetops-local-gateway")
    parser.add_argument("--environment", required=True)
    parser.add_argument("--port", required=True, type=int)
    parser.add_argument("--static-dir", required=True, type=Path)
    args = parser.parse_args()
    if not 1 <= args.port <= 65535:
        parser.error("port must be between 1 and 65535")
    static_dir = args.static_dir.expanduser().resolve()
    if not (static_dir / "index.html").is_file():
        parser.error("static-dir must contain index.html")
    app = build_production_webui(environment_id=args.environment, static_dir=static_dir)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
