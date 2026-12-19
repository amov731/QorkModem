"""Single-instance lock and safe, explicit handling of previous QORK sessions."""
import fcntl
import os
from pathlib import Path
import re
import signal
import subprocess
import time
from contextlib import contextmanager

@contextmanager
def exclusive(base):
    base.mkdir(parents=True,exist_ok=True,mode=0o700)
    with (base/"modem-session.lock").open("a+") as lock:
        try:
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("Another QORKMODEM call is active. Close it normally first.")
        try: yield
        finally: fcntl.flock(lock,fcntl.LOCK_UN)

def old_modems(engine):
    # Match the exact locally installed engine path, current user,
    # and the QORKMODEM-reserved last modem name, not arbitrary dmodemd.
    out=subprocess.check_output(["/bin/ps","-axo","pid=,ppid=,uid=,command="],text=True)
    records=[]
    for line in out.splitlines():
        fields=line.strip().split(None,3)
        if len(fields)!=4: continue
        pid,ppid,uid,cmd=fields
        try: pid,ppid,uid=int(pid),int(ppid),int(uid)
        except ValueError: continue
        if uid==os.getuid() and cmd.startswith(str(engine)+" ") and re.search(r"\sQK[SC][0-9A-Fa-f]+$",cmd):
            records.append((pid,ppid,cmd))
    return records

def check_previous(engine):
    found=old_modems(engine)
    if not found: return
    for pid,ppid,_ in found:
        print(f"GIALLO: existing QORKMODEM modem PID {pid}, parent {ppid}")
    if any(ppid!=1 for _,ppid,_ in found):
        raise RuntimeError("A previous session may still be running. Close it normally; not terminating active sessions.")
    if input("Stop these verified orphan QORKMODEM modem processes? [y/N] ").strip().lower() not in ("y","yes"):
        raise RuntimeError("Leftover modem processes; not starting another call.")
    for sig in (signal.SIGTERM,signal.SIGKILL):
        current={pid:(ppid,cmd) for pid,ppid,cmd in old_modems(engine)}
        for pid,ppid,cmd in found:
            if current.get(pid)==(ppid,cmd):
                try: os.kill(pid,sig)
                except ProcessLookupError: pass
        time.sleep(1)
    if old_modems(engine):
        raise RuntimeError("Previous modem processes are still present; not starting another call.")

@contextmanager
def critical_signals():
    # Defer ordinary disconnect signals across short route mutations and
    # cleanup. A signal arriving just after /sbin/route succeeds must not
    # interrupt ownership bookkeeping.
    saved=signal.pthread_sigmask(signal.SIG_BLOCK,{signal.SIGINT,signal.SIGTERM,signal.SIGHUP})
    try: yield
    finally: signal.pthread_sigmask(signal.SIG_SETMASK,saved)
