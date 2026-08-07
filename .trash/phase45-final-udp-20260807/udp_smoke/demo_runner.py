"""Demo runner: starts UDP receiver and sender as child processes."""
import subprocess
import sys
import time
import os

def main():
    if len(sys.argv) != 2:
        print("Usage: python demo_runner.py <host>", file=sys.stderr)
        sys.exit(1)
    host = sys.argv[1]
    if host != "127.0.0.1":
        print("Error: host must be 127.0.0.1", file=sys.stderr)
        sys.exit(1)
    port = 54000
    script_dir = os.path.dirname(os.path.abspath(__file__))
    recv_path = os.path.join(script_dir, "udp_receiver.py")
    send_path = os.path.join(script_dir, "udp_sender.py")
    receiver_proc = subprocess.Popen(
        [sys.executable, recv_path, "127.0.0.1", str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    print(f"DEMO: started receiver PID {receiver_proc.pid}", flush=True)
    time.sleep(0.5)
    for i in range(1, 4):
        sender = subprocess.Popen(
            [sys.executable, send_path, "127.0.0.1", str(port), f"Hello packet {i}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )
        out, _ = sender.communicate(timeout=5)
        if out:
            print(out.strip(), flush=True)
        time.sleep(0.2)
    time.sleep(0.5)
    print("DEMO: three packets sent -- runner staying alive for observation", flush=True)
    try:
        while True:
            if receiver_proc.poll() is not None:
                print(f"DEMO: receiver exited with code {receiver_proc.returncode}", flush=True)
                break
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        if receiver_proc.poll() is None:
            receiver_proc.terminate()
            try:
                receiver_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                receiver_proc.kill()
                receiver_proc.wait()
        print("DEMO: runner exiting", flush=True)

if __name__ == "__main__":
    main()
