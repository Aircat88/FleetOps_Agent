"""UDP receiver using only standard library."""
import socket
import sys

def main():
    if len(sys.argv) != 3:
        print("Usage: python udp_receiver.py <host> <port>", file=sys.stderr)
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
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind((host, port))
    print(f"RECEIVER: listening on {host}:{port}", flush=True)
    try:
        while True:
            data, addr = sock.recvfrom(65535)
            text = data.decode("utf-8")
            print(f"RECEIVER: received {len(data)} bytes from {addr}: {text}", flush=True)
    except KeyboardInterrupt:
        print("RECEIVER: shutting down", flush=True)
    finally:
        sock.close()

if __name__ == "__main__":
    main()
