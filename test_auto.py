"""Tests no privileged commands, real route change, or real PPP."""
import asyncio
from pathlib import Path
import signal
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import automatic as a

def consent():
    with patch("builtins.input",return_value="n"),patch.object(a.subprocess,"run") as run:
        assert a.approve() is False
        run.assert_not_called()
    with patch("builtins.input",return_value="y"),patch.object(a,"proxy_active",return_value=True),patch.object(a.subprocess,"run") as run:
        try:
            a.approve()
        except RuntimeError: pass
        else: raise AssertionError("Accepted proxy override")
        run.assert_not_called()

async def simulated(fail=False,cancel=False):
    events=[]
    trial_started=asyncio.Event()
    class Child:
        def __init__(self,argv,log=None):
            self.name="PPP" if log else "PROOF" if "internet_test.py" in str(argv[1]) else "ROUTE"
            self.rc=None
            events.append("start "+self.name)
        def poll(self):return self.rc
        async def wait(self,timeout):
            if self.name=="PROOF":
                self.rc=int(fail)
                return self.rc
            if self.name=="ROUTE":
                trial_started.set()
                if cancel:await asyncio.Event().wait()
                self.rc=0
                return 0
        async def stop(self):
            events.append("stop "+self.name)
    with tempfile.TemporaryDirectory() as d:
        gateway=SimpleNamespace(session=Path(d),ip="93.184.216.34",status_path=Path(d)/"gateway-status.json")
        connected=asyncio.Event()
        connected.set()
        with patch.object(a,"Child",Child),patch.object(a,"current_ppp",return_value="ppp0"):
            cmd=["/usr/bin/sudo","/usr/sbin/pppd","/dev/qork-fake"]
            if cancel:
                task=asyncio.create_task(a.workflow(cmd,gateway,connected))
                await trial_started.wait()
                task.cancel()
                await asyncio.gather(task,return_exceptions=True)
                assert events[-2:]==["stop ROUTE","stop PPP"],events
            else:
                try: await a.workflow(cmd,gateway,connected)
                except RuntimeError: assert fail
                else: assert not fail
                assert events[:2]==["start PPP","start PROOF"]
                assert ("start ROUTE" in events)==(not fail)
                assert events[-1]=="stop PPP"
    return events

async def spawned_child():
    with tempfile.TemporaryDirectory() as d:
        log=Path(d)/"child.log"
        child=a.Child([sys.executable,"-c","print('QORK')"],log)
        assert await child.wait(5)==0
        assert log.read_text().strip()=="QORK"
        child=a.Child([sys.executable,"-c","import time; time.sleep(30)"],log)
        await child.stop()
        assert child.poll() is not None

async def test_supervise():
    events=[]
    ready=asyncio.Event()
    async def link():
        try: await asyncio.Event().wait()
        finally:events.append("link stopped")
    async def work():
        ready.set()
        try: await asyncio.Event().wait()
        finally:events.append("route restored")
    previous=signal.getsignal(signal.SIGINT)
    task=asyncio.create_task(a.supervise(link(),work()))
    await ready.wait()
    task.cancel()
    await asyncio.gather(task,return_exceptions=True)
    assert events==["route restored","link stopped"],events
    assert signal.getsignal(signal.SIGINT)==previous

async def privileged_stop():
    # Only the exact tracked sudo process receives the elevated TERM.
    child=a.Child.__new__(a.Child)
    child.pid=54321
    child.privileged=True
    from unittest.mock import AsyncMock
    with patch.object(child,"poll",return_value=None),patch.object(child,"wait",new=AsyncMock(return_value=0)), \
         patch.object(a.os,"kill",side_effect=PermissionError),patch.object(a.subprocess,"run",return_value=SimpleNamespace(returncode=0)) as run:
        await child.stop()
        run.assert_called_once_with(["/usr/bin/sudo","-n","/bin/kill","-TERM","54321"],check=False)

async def main():
    consent()
    await simulated()
    await simulated(fail=True)
    await simulated(cancel=True)
    await spawned_child()
    await privileged_stop()
    await test_supervise()
    print("PASS: Y/N, refuses system proxy, proof gate, cancel route before PPP, child process lifecycle, signal cleanup.")

asyncio.run(main())
