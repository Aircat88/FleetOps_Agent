"""UDP smoke-test sender ? sends messages to 127.0.0.1 on the given port."""

import socket
import sys

def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: sender.py <port> [message ...]", file=sys.stderr)
        sys.exit(1)

    port = int(sys.argv[1])
    messages = sys.argv[2:] if len(sys.argv) > 2 else ["hello-1", "hello-2", "hello-3"]

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    for msg in messages:
        sent = sock.sendto(msg.encode("utf-8"), ("127.0.0.1", port))
        print(f"SENT {sent} bytes to 127.0.0.1:{port} data={msg!r}", flush=True)

    sock.close()

if __name__ == "__main__":
    main()
