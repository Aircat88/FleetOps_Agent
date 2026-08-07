"""UDP sender using only standard library."""
import socket
import sys

def main():
    if len(sys.argv) != 4:
        print("Usage: python udp_sender.py <host> <port> <message>", file=sys.stderr)
        sys.exit(1)
    host = sys.argv[1]
    if host != "127.0.0.1":
        print("Error: host must be 127.0.0.1", file=sys.stderr)
        sys.exit(1)
    try:
        port = int(sys.argv[2])
    except ValueError:
        print("Error: port must be an integer", file=sys.stderr)
        sys.exit(1)
    if not (1024 <= port <= 65535):
        print("Error: port must be in unprivileged range 1024-65535", file=sys.stderr)
        sys.exit(1)
    message = sys.argv[3]
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    data = message.encode("utf-8")
    sock.sendto(data, (host, port))
    print(f"SENDER: sent {len(data)} bytes to {host}:{port}", flush=True)
    sock.close()

if __name__ == "__main__":
    main()
