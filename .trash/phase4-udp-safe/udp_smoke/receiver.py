"""UDP smoke-test receiver ? binds 127.0.0.1 on an unprivileged port."""

import socket
import sys

def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 0

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", port))
    assigned = sock.getsockname()[1]
    print(f"RECEIVER_READY port={assigned}", flush=True)

    count = 0
    while True:
        data, addr = sock.recvfrom(1024)
        msg = data.decode("utf-8", errors="replace")
        count += 1
        print(f"RECEIVED #{count} from={addr[0]}:{addr[1]} data={msg!r}", flush=True)

if __name__ == "__main__":
    main()
