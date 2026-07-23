#!/usr/bin/env python3
"""Tiny deterministic HTTP service used by the Phase 1 demo topology."""

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os


NODE_ID = os.environ.get("NODE_ID", "unknown")
SERVICE_VERSION = os.environ.get("SERVICE_VERSION", "unknown")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802 - stdlib callback name
        status = 200 if self.path in ("/", "/health") else 404
        payload = {
            "node_id": NODE_ID,
            "service": "order-service",
            "version": SERVICE_VERSION,
            "healthy": status == 200,
        }
        body = json.dumps(payload, sort_keys=True).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        print(f"{self.address_string()} - {format % args}", flush=True)


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
