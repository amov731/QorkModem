"""Own-call speaker controller. No packet capture or sound assets."""
import os
from pathlib import Path
import re
import socket
import subprocess


class SpeakerMonitor:
    def __init__(self,session):
        self.log=session/"speaker.log"
        self.pairs=[socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM) for _ in range(2)]
        self.proc=None
        self.closed=False
    def tap_fd(self,direction):
        return self.pairs[direction][1].fileno()
    def start(self,watchdog=None):
        exe=os.environ.get("QORKMODEM_SPEAKER")
        if not exe or not Path(exe).is_file():
            print("GIALLO: speaker helper unavailable; dialing silently.",flush=True)
            self.close()
            return
        fds=tuple(pair[0].fileno() for pair in self.pairs)
        try:
            with self.log.open("wb") as log:
                self.proc=subprocess.Popen([exe,*map(str,fds)],pass_fds=fds,
                    stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
            if watchdog is not None:
                watchdog.register(self.proc.pid)
            print("QORK speaker ON (actual local G.711 modem audio; low monitor gain).",flush=True)
        except (OSError,RuntimeError) as exc:
            print(f"GIALLO: speaker could not start: {exc}; dialing silently.",flush=True)
            self.close()
        finally:
            self.close_sockets()

    def close_sockets(self):
        if not self.closed:
            self.closed=True
            for pair in self.pairs:
                for sock in pair:sock.close()

    def close(self):
        self.close_sockets()
        if self.proc is not None:
            proc,self.proc=self.proc,None
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(.8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    try:proc.wait(1)
                    except subprocess.TimeoutExpired:pass
            try:
                data=self.log.read_text(errors="replace")
            except OSError:
                data=""
            if "received actual RTP" in data:
                matches=re.findall(r"packets (\d+) / (\d+)",data)
                detail=f" ({matches[-1][0]} / {matches[-1][1]} packets)" if matches else ""
                print("AZZURRO: actual modem audio received"+detail+"; speaker muted.",flush=True)
            else:
                print(f"GIALLO: no decodable modem audio captured. See {self.log}; no sound effect substituted.",flush=True)
