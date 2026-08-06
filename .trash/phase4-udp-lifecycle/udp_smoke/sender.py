#!/usr/bin/env python3
"""Standard-library UDP sender -- sends a fixed payload to 127.0.0.1:9999."""
import argparse, socket, sys, time

def main() -> None:
    parser = argparse.ArgumentParser(description="UDP sender")
    parser.add_argument("--host", required=True, help="Destination address (must be 127.0.0.1)")
    parser.add_argument("--count", type=int, default=3, help="Packets to send (default 3)")
    args = parser.parse_args()
    if args.host != "127.0.0.1":
        print(f"ERROR: host must be 127.0.0.1, got {args.host!r}", file=sys.stderr)
        sys.exit(1)
    PORT = 9999
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    print(f"SENDER targeting {args.host}:{PORT}, {args.count} packets", flush=True)
    for i in range(1, args.count + 1):
        msg = f"SMOKE_PKT_{i:03d}"
        sock.sendto(msg.encode("utf-8"), (args.host, PORT))
        print(f"SENT {msg}", flush=True)
        time.sleep(0.3)
    print("SENDER done", flush=True)

if __name__ == "__main__":
    main()
