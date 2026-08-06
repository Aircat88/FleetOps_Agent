#!/usr/bin/env python3
"""Standard-library UDP receiver -- listens on an unprivileged port at 127.0.0.1."""
import argparse, socket, sys, time

def main() -> None:
    parser = argparse.ArgumentParser(description="UDP receiver")
    parser.add_argument("--host", required=True, help="Bind address (must be 127.0.0.1)")
    args = parser.parse_args()
    if args.host != "127.0.0.1":
        print(f"ERROR: host must be 127.0.0.1, got {args.host!r}", file=sys.stderr)
        sys.exit(1)
    PORT = 9999
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind((args.host, PORT))
    print(f"RECEIVER listening on {args.host}:{PORT}", flush=True)
    while True:
        data, addr = sock.recvfrom(4096)
        msg = data.decode("utf-8", errors="replace").rstrip("\n\r")
        print(f"RECEIVED [{addr[0]}:{addr[1]}] {msg}", flush=True)

if __name__ == "__main__":
    main()
