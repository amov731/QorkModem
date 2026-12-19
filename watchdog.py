"""A detached, ordinary-user process watches a private parent pipe.
EOF means the controller exited. Only children explicitly registered
by the controller with matching process identities may be terminated.
"""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time


def fingerprint(pid):
    try:
        result=subprocess.run(["/bin/ps","-p",str(pid),"-o","uid=","-o","lstart=","-o","comm="],
                              stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,text=True,timeout=3)
        if result.returncode or not result.stdout.strip():
            return None
        line=result.stdout.strip()
        if int(line.split(None,1)[0])!=os.getuid():
            return None
        return line
    except (OSError,ValueError,subprocess.TimeoutExpired):
        return None


def matches(pid,identity):
    return bool(identity) and fingerprint(pid)==identity


def stop_registered(entries):
    for pid,identity in entries:
        if matches(pid,identity):
            try:
                os.kill(pid,signal.SIGTERM)
                print(f"Watchdog: TERM registered child {pid}",flush=True)
            except ProcessLookupError:
                pass
    if entries:
        time.sleep(1.5)
    for pid,identity in entries:
        if matches(pid,identity):
            try:
                os.kill(pid,signal.SIGKILL)
                print(f"Watchdog: KILL registered child {pid}",flush=True)
            except ProcessLookupError:
                pass


class Watchdog:
    def __init__(self,session):
        with (session/"watchdog.log").open("wb") as log:
            self.proc=subprocess.Popen([sys.executable,str(Path(__file__).resolve())],
                          stdin=subprocess.PIPE,stdout=log,stderr=log,start_new_session=True)
    def register(self,pid):
        identity=fingerprint(pid)
        if identity is None:
            raise RuntimeError(f"Could not register process {pid} with the shutdown watchdog")
        self.proc.stdin.write((json.dumps([pid,identity])+"\n").encode())
        self.proc.stdin.flush()
    def close(self):
        if self.proc.stdin and not self.proc.stdin.closed:
            self.proc.stdin.close()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            print("GIALLO: detached watchdog still finishing; see watchdog.log.",flush=True)


if __name__=="__main__":
    entries=[]
    try:
        for line in sys.stdin:
            try:
                pid,identity=json.loads(line)
                if isinstance(pid,int) and pid>1 and isinstance(identity,str):
                    entries.append((pid,identity))
            except (ValueError,TypeError):
                continue
    finally:
        stop_registered(entries)
