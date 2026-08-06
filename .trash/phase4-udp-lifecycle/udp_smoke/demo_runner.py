#!/usr/bin/env python3
"""Demo runner: starts receiver and sender as children, shows 3 received packets, stays alive."""
import argparse, subprocess, sys, time, os, signal

def main() -> None:
    parser = argparse.ArgumentParser(description="UDP smoke demo runner")
    parser.add_argument("--host", required=True, help="Bind/dest address (must be 127.0.0.1)")
    args = parser.parse_args()
    if args.host != "127.0.0.1":
        print(f"ERROR: host must be 127.0.0.1, got {args.host!r}", file=sys.stderr)
        sys.exit(1)

    base = os.path.dirname(os.path.abspath(__file__))

    # Start receiver
    print("[RUNNER] Starting receiver...", flush=True)
    receiver = subprocess.Popen(
        [sys.executable, os.path.join(base, "receiver.py"), "--host", "127.0.0.1"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1
    )
    # Wait for receiver to be ready
    time.sleep(0.5)

    # Start sender
    print("[RUNNER] Starting sender...", flush=True)
    sender = subprocess.Popen(
        [sys.executable, os.path.join(base, "sender.py"), "--host", "127.0.0.1", "--count", "3"],
        stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
        text=True, bufsize=1
    )
    sender.wait(timeout=10)
    # Print sender output
    if sender.stdout:
        for line in sender.stdout:
            print(f"[SENDER] {line.rstrip()}", flush=True)

    # Print receiver output (up to 3 received lines)
    print("[RUNNER] Receiver output (showing up to 3 received packets):", flush=True)
    received = 0
    try:
        while received < 3 and receiver.poll() is None:
            line = receiver.stdout.readline()
            if not line:
                break
            print(f"[RECEIVER] {line.rstrip()}", flush=True)
            if "RECEIVED" in line:
                received += 1
    except Exception:
        pass

    print(f"[RUNNER] Demo complete -- {received} packet(s) received. Runner staying alive (pid={os.getpid()}).", flush=True)

    # Stay alive until killed
    try:
        while True:
            time.sleep(5)
    except KeyboardInterrupt:
        pass
    finally:
        print("[RUNNER] Shutting down children...", flush=True)
        for proc in [receiver, sender]:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    proc.kill()
        print("[RUNNER] Done.", flush=True)

if __name__ == "__main__":
    main()
