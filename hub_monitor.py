"""Keep the local datagram endpoint open across limited dTinHub restarts."""
import os
import signal
import subprocess
import sys
import time

def supervise(parent, argv):
    stopping = False
    def stop(*_):
        nonlocal stopping
        stopping = True
    for sig in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
        signal.signal(sig, stop)
    def active():
        return not stopping and parent > 1 and os.getppid() == parent

    fd = int(argv[1])
    for attempt in range(3):
        if not active():
            return 0
        child = subprocess.Popen(argv, pass_fds=(fd,))
        try:
            while active() and child.poll() is None:
                time.sleep(.1)
        finally:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=1)
                except subprocess.TimeoutExpired:
                    child.kill()
                    child.wait()
        if not active():
            return 0
        print(f"dTinHub worker exited with status {child.returncode} (attempt {attempt+1}/3)", flush=True)
        if attempt < 2:
            time.sleep(.35)
    return 1

if __name__ == "__main__":
    sys.exit(supervise(int(sys.argv[1]), sys.argv[2:]))
