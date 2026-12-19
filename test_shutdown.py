"""No macOS network modifications or D-Modem launches in these tests."""
import asyncio
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import patch
import qorkmodem as q
import automatic as a
import lifecycle
from watchdog import Watchdog

def test_watchdog():
    with tempfile.TemporaryDirectory() as d:
        watch=Watchdog(Path(d))
        child=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"])
        unrelated=subprocess.Popen([sys.executable,"-c","import time;time.sleep(60)"])
        try:
            watch.register(child.pid)
            watch.close()
            assert child.wait(timeout=5)<0
            assert unrelated.poll() is None
        finally:
            for proc in (child,unrelated):
                if proc.poll() is None:
                    proc.terminate()
                    proc.wait(timeout=5)

def test_prompt():
    with patch("builtins.input",side_effect=["","typo","n"]),patch.object(a,"preflight") as p:
        assert a.approve() is False
        p.assert_not_called()
    with patch("builtins.input",side_effect=["","y"]),patch.object(a,"preflight") as p:
        assert a.approve() is True
        p.assert_called_once()

def test_lock():
    with tempfile.TemporaryDirectory() as d:
        with lifecycle.exclusive(Path(d)):
            try:
                with lifecycle.exclusive(Path(d)): pass
            except RuntimeError: pass
            else: raise AssertionError("Concurrent session permitted")

async def test_signals():
    events=[]
    ready=asyncio.Event()
    async def fake_run(args):
        try:
            ready.set()
            await asyncio.Event().wait()
        finally:
            events.append("cleanup")
            await asyncio.sleep(.12)
            events.append("done")
    with patch.object(q,"run",fake_run):
        task=asyncio.create_task(q.controlled_run(SimpleNamespace()))
        await ready.wait()
        os.kill(os.getpid(),signal.SIGINT)
        await asyncio.sleep(.03)
        os.kill(os.getpid(),signal.SIGINT)
        os.kill(os.getpid(),signal.SIGTERM)
        await asyncio.gather(task,return_exceptions=True)
        assert events==["cleanup","done"],events

test_watchdog()
test_prompt()
test_lock()
asyncio.run(test_signals())
print("PASS: watchdog stops only registered child; explicit Y/N; session lock; repeated Ctrl+C does not cancel cleanup.")
