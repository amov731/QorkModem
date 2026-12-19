"""Opt-in single-Terminal controller. No root Python, persistent service,
or security-setting changes. Child groups retain the Mac controlling TTY
for its authorized sudo session, but do not receive foreground Ctrl+C.
"""
import asyncio
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

from internet_test import current_ppp
from web_route import proxy_active

ROOT=Path(__file__).resolve().parent


class Child:
    def __init__(self, argv, log=None):
        # Use posix_spawn rather than a fork/preexec callback in a threaded
        # Python process. Same session, new process group, no stdin reads.
        actions=[(os.POSIX_SPAWN_OPEN,0,"/dev/null",os.O_RDONLY,0)]
        if log is not None:
            actions += [(os.POSIX_SPAWN_OPEN,1,str(log),os.O_WRONLY|os.O_CREAT|os.O_TRUNC,0o600),
                        (os.POSIX_SPAWN_DUP2,1,2)]
        argv=[str(x) for x in argv]
        self.pid=os.posix_spawn(argv[0],argv,os.environ.copy(),file_actions=actions,setpgroup=0)
        self.rc=None
        self.privileged=False
        self.stop_timeout=20

    def poll(self):
        if self.rc is None:
            pid,status=os.waitpid(self.pid,os.WNOHANG)
            if pid:
                self.rc=os.WEXITSTATUS(status) if os.WIFEXITED(status) else -os.WTERMSIG(status)
        return self.rc

    async def wait(self,timeout=None):
        start=time.monotonic()
        while self.poll() is None:
            if timeout is not None and time.monotonic()-start>=timeout:
                raise asyncio.TimeoutError()
            await asyncio.sleep(.15)
        return self.rc

    async def stop(self):
        if self.poll() is not None:
            return
        try:
            # The Python route/test scripts handle SIGTERM and execute their
            # finally blocks. sudo relays SIGTERM to its foreground command.
            os.kill(self.pid,signal.SIGTERM)
        except ProcessLookupError:
            pass
        except PermissionError:
            if self.privileged and self.poll() is None:
                # sudo's own monitor is a root-owned child on macOS.
                # Signal only our recorded, still-unreaped child; sudo
                # forwards TERM to pppd. Never pkill unrelated PPP jobs.
                result=subprocess.run(["/usr/bin/sudo","-n","/bin/kill","-TERM",str(self.pid)],check=False)
                if result.returncode:
                    print(f"GIALLO: authorized stop failed for managed PPP PID {self.pid}; inspect pppd.log.",flush=True)
            else:
                print("GIALLO: unable to signal the managed process; check its session log.",flush=True)
        try:
            await self.wait(getattr(self,"stop_timeout",20))
        except asyncio.TimeoutError:
            # Never SIGKILL a route script: that could prevent restoration.
            print("GIALLO: managed process did not exit; check the printed recovery instructions.",flush=True)


def approve():
    print("\nAutomatic native web connection:")
    print("Asks Apple pppd to publish its normal default route, then verifies actual modem Internet traffic.")
    print("Your IPv4 default may change BEFORE the proof; the ordinary Wi-Fi uplink is protected by a scoped route.")
    print("Public IPv4 TCP and UDP on all ports and ping can use this link, including background apps.")
    print("This PPP session requests Google Public DNS (8.8.8.8). Google may receive DNS queries.")
    print("No session time limit. Other IPv4 apps may be interrupted; Ctrl+C hangs up and attempts restoration.")
    print("Long sessions may require your Mac password again at disconnect to restore routing.")
    while True:
        answer=input("Connect to the Internet automatically? [y/n] ").strip().lower()
        if answer in ("y","yes"):
            break
        if answer in ("n","no"):
            return False
        print("Please enter y or n; no dial has started.")
    preflight()
    return True

def preflight():
    if proxy_active():
        raise RuntimeError("Active system proxy configuration; automatic primary routing refused.")
    if not Path("/etc/ppp/options").is_file():
        raise RuntimeError("Missing /etc/ppp/options; native pppd cannot start. Use the existing macOS PPP configuration.")
    interfaces=subprocess.check_output(["/sbin/ifconfig"],text=True)
    if "inet 192.0.2.2 --> 192.0.2.1" in interfaces:
        raise RuntimeError("A QORKMODEM PPP interface is already active. Disconnect it first.")

def authorize():
    preflight()
    subprocess.run(["/usr/bin/sudo","-v"],check=True)

async def finish_cleanup(coro):
    # A cancellation must not propagate into a route restoration or PPP stop.
    task=asyncio.create_task(coro)
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.shield(task)
        raise


async def workflow(pppd_command,gateway,connected):
    pppd=child=None
    try:
        print("Starting native Apple PPP…",flush=True)
        args=["/usr/bin/sudo","-n"]+pppd_command[1:]
        log=gateway.session/"pppd.log"
        pppd=Child(args,log)
        pppd.privileged=True
        deadline=time.monotonic()+60
        while True:
            if pppd.poll() is not None:
                raise RuntimeError(f"pppd exited ({pppd.rc}); inspect {log}")
            if connected.is_set():
                try:
                    interface=current_ppp()
                    break
                except RuntimeError:
                    pass
            if time.monotonic()>=deadline:
                raise RuntimeError(f"PPP setup timed out; inspect {log}")
            await asyncio.sleep(.25)
        print(f"AZZURRO: native {interface} connected. Testing Internet…",flush=True)
        child=Child([sys.executable,ROOT/"internet_test.py",gateway.ip,gateway.status_path,"--authorized"])
        code=await child.wait(100)
        if code!=0:
            raise RuntimeError("Internet proof failed; no primary route change.")
        child=None
        print("Starting approved temporary IPv4 routing trial…",flush=True)
        child=Child([sys.executable,ROOT/"web_route.py",gateway.status_path,"--approved"])
        code=await child.wait(None)
        if code!=0:
            raise RuntimeError("Primary route trial failed; check the restoration status above.")
        print("Native web trial finished.",flush=True)
    finally:
        async def cleanup():
            try:
                if child is not None:
                    await child.stop()
            finally:
                if pppd is not None:
                    await pppd.stop()
        await finish_cleanup(cleanup())

async def managed_workflow(pppd_command,gateway,connected):
    # The independent worker uses Apple's native defaultroute option and
    # watches the parent. It does all route ownership and PPP cleanup.
    child=Child([sys.executable,ROOT/"native_trial.py",gateway.status_path,
                 gateway.ip,pppd_command[2]])
    child.stop_timeout=50
    try:
        result=await child.wait(None)
        if result!=0:
            raise RuntimeError("Apple-managed PPP trial failed; see native trial message above.")
    finally:
        # Reauthorize only on disconnect, never keep sudo credentials alive
        # in the background for an unlimited session.
        try:
            if child.poll() is None and sys.stdin.isatty():
                check = subprocess.run(["/usr/bin/sudo", "-n", "-v"], timeout=5,
                                       stderr=subprocess.DEVNULL)
                if check.returncode:
                    print("Authorization expired. Reauthorize to restore network routes.", flush=True)
                    subprocess.run(["/usr/bin/sudo", "-v"], check=True, timeout=60)
        except (OSError, subprocess.SubprocessError):
            print("GIALLO: authorization unavailable. Check the restored route below.", flush=True)
        finally:
            await finish_cleanup(child.stop())


async def supervise(link,work):
    """The root controller owns signals; never cancel route cleanup twice."""
    link_task=asyncio.create_task(link)
    work_task=asyncio.create_task(work)
    try:
        done,_=await asyncio.wait((link_task,work_task),return_when=asyncio.FIRST_COMPLETED)
        if work_task in done:
            work_task.result()
        else:
            link_task.result()
            # LCP TermReq may be the worker's intentional disconnect.
            # Let it finish managed cleanup and report the original result.
            settled,_=await asyncio.wait((work_task,),timeout=12)
            if work_task in settled:
                work_task.result()
            else:
                raise RuntimeError("PPP peer closed before the native trial completed; inspect the native trial message and pppd.log.")
    finally:
        async def cleanup():
            try:
                if not work_task.done():
                    work_task.cancel()
                await asyncio.gather(work_task,return_exceptions=True)
            finally:
                if not link_task.done():
                    link_task.cancel()
                await asyncio.gather(link_task,return_exceptions=True)
        await finish_cleanup(cleanup())
