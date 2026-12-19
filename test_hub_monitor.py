"""Simulate a worker failure on a local socket, with no external network."""
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile

root = Path(__file__).resolve().parent
with tempfile.TemporaryDirectory() as d:
    script = Path(d)/"worker.py"
    script.write_text("#!"+sys.executable+"\n"+"""import socket,sys,time
s=socket.socket(fileno=int(sys.argv[1]))
s.send(b'READY')
if s.recv(32)==b'quit':
    sys.exit(2)
time.sleep(15)
""")
    script.chmod(0o700)
    for crashes in (1,3):
        parent,child=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
        parent.settimeout(5)
        with parent,child,subprocess.Popen([sys.executable,root/"hub_monitor.py",str(os.getpid()),
                 script,str(child.fileno())],pass_fds=(child.fileno(),)) as proc:
            try:
                for _ in range(crashes):
                    assert parent.recv(32)==b'READY'
                    parent.send(b'quit')
                if crashes==3:
                    assert proc.wait(5)==1
                else:
                    assert parent.recv(32)==b'READY'
                    parent.send(b'stay')
                    proc.terminate()
                    assert proc.wait(5)==0
            finally:
                if proc.poll() is None:
                    proc.terminate()
print("PASS: restart, bounded failure, shutdown")
