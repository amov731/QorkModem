"""Native IPv4 web gateway using QORKMODEM's private static libslirp."""
import asyncio
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import tempfile
import socket
import sys
import subprocess
from ppp_peer import CLIENT, INTERNET_MTU

def public_ip(a):
    ip=ipaddress.IPv4Address(bytes(a) if isinstance(a,bytearray) else a)
    return ip.is_global and not (ip.is_multicast or ip.is_reserved or ip.is_unspecified or ip.is_loopback or ip.is_link_local)

def reject_reason(packet,*,outgoing=True):
    if not 28 <= len(packet) <= INTERNET_MTU or packet[0] != 0x45:
        return "unexpected IPv4 size/header"
    if int.from_bytes(packet[2:4], "big") != len(packet):
        return "IPv4 length differs from PPP payload"
    if packet[6] & 0xbf or packet[7]:
        return "fragmented/reserved flags"
    local, external = (packet[12:16],packet[16:20]) if outgoing else (packet[16:20],packet[12:16])
    if local != CLIENT:
        return "unexpected PPP endpoint address"
    if not public_ip(external):
        return "non-public destination" if outgoing else "non-public source"
    if packet[9]==1:
        # Echo requests go out. Return echo replies and ICMP diagnostics.
        kind,code=packet[20:22]
        if kind==(8 if outgoing else 0) and code==0:
            return None
        if not outgoing and kind in (3,11,12) and len(packet)>=56:
            return None
        return "unsupported ICMP message"
    if packet[9]==6:
        if len(packet)<40:
            return "short TCP header"
        tcp_len = (packet[32] >> 4) * 4
        if not 20 <= tcp_len <= len(packet)-20:
            return "invalid TCP header"
        if packet[33] & 0x20 or packet[38:40] != b"\0\0":
            return "TCP urgent flag/pointer"
        return None
    if packet[9]==17:
        return None if int.from_bytes(packet[24:26],"big")==len(packet)-20 else "invalid UDP length"
    return "unsupported IPv4 protocol"

def permitted(packet,*,outgoing=True):
    return reject_reason(packet,outgoing=outgoing) is None

def route_info(scope=None):
    args=["/sbin/route","-n","get"]
    if scope:
        args.extend(["-ifscope",scope])
    args.append("default")
    text=subprocess.check_output(args,text=True,stderr=subprocess.DEVNULL)
    result=dict(re.findall(r"^\s*(gateway|interface|flags):\s*(.*?)\s*$",text,re.M))
    if not all(x in result for x in ("gateway","interface")):
        raise RuntimeError("Cannot identify the existing IPv4 route")
    return result

class InternetGateway:
    def __init__(self, session):
        self.session = session
        self.status_path=session/"gateway-status.json"
        self.socket = None
        self.child = None
        self.peer_dns = ()
        self.seen = 0
        self.rejected = 0
        self.sent = 0
        self.received = 0
        self.queue_dropped = 0
        self.reply_rejected = 0
        self.reject_reasons = {}
        self.ppp = {}
        self.ready=False
        self.upstream=None
        self.gateway=None
        self.ip=None

    def status(self):
        data={"peer_dns_count":len(self.peer_dns),"online":self.ready,"parent_pid":os.getpid(),"gateway_pid":self.child.pid if self.child else None,
              "upstream":self.upstream,"router":self.gateway,"seen":self.seen,"rejected":self.rejected,
              "sent":self.sent,"received":self.received,"queue_dropped":self.queue_dropped,
              "reply_rejected":self.reply_rejected,"reject_reasons":dict(self.reject_reasons),"ppp":dict(self.ppp)}
        temp=self.status_path.with_suffix(".tmp")
        temp.write_text(json.dumps(data),encoding="utf-8")
        temp.replace(self.status_path)

    async def publish_status(self):
        # A quiet connection still gets a current snapshot. Never write
        # payloads, addresses of traffic, or website names to this log.
        while True:
            self.status()
            await asyncio.sleep(0.5)

    @staticmethod
    async def build_helper():
        root = Path(__file__).resolve().parent
        source = root / "dtinhub.c"
        build_dir = Path.home() / "Library" / "Application Support" / "QORKMODEM"
        build_dir.mkdir(parents=True,exist_ok=True,mode=0o700)
        src = root / "libslirp-4.9.8" / "src"
        units = sorted(src.glob("*.c"))
        if len(units) != 31 or not (src/"libslirp-version.h").is_file():
            raise RuntimeError("Incomplete libslirp source. Extract the entire QORKMODEM 0.21 ZIP.")
        exe = build_dir / "dtinhub-0.21"
        inputs = [source, Path(__file__), *units, *src.glob("*.h")]
        if exe.is_file() and os.access(exe, os.X_OK) and exe.stat().st_mtime >= max(f.stat().st_mtime for f in inputs):
            return str(exe)
        env = os.environ.copy()
        prefixes = ["/opt/local", "/opt/homebrew", "/usr/local"]
        env["PATH"] = os.pathsep.join([env.get("PATH",os.defpath)] + [p+"/bin" for p in prefixes])
        env["PKG_CONFIG_PATH"] = os.pathsep.join(filter(None, [
            env.get("PKG_CONFIG_PATH"), *(p+"/lib/pkgconfig" for p in prefixes)]))
        try:
            flags = shlex.split(subprocess.check_output(
                ["pkg-config", "--cflags", "--libs", "glib-2.0"], env=env, text=True))
        except (FileNotFoundError, subprocess.CalledProcessError) as exc:
            raise RuntimeError("GLib and pkg-config are required. With MacPorts run "
                               "'sudo port install glib2 pkgconfig' or with Homebrew run "
                               "'brew install glib pkgconf', then retry option 6.") from exc
        print("Building dTinHub with bundled libslirp 4.9.8 before dialing…", flush=True)
        with tempfile.TemporaryDirectory(prefix="dtinhub-build-",dir=build_dir) as d:
            tmp=Path(d)/"dtinhub"
            child=await asyncio.create_subprocess_exec("/usr/bin/clang","-std=gnu11","-D_DARWIN_C_SOURCE","-O1",
                '-DG_LOG_DOMAIN="Slirp"', "-DBUILDING_LIBSLIRP", "-I", str(src),
                str(source), *map(str, units), "-o", str(tmp), *flags, "-lresolv",env=env,stdout=asyncio.subprocess.PIPE,stderr=asyncio.subprocess.STDOUT)
            try:
                output,_=await asyncio.wait_for(child.communicate(),90)
            except BaseException:
                if child.returncode is None:
                    child.kill()
                    await child.wait()
                raise
            if child.returncode:
                print(output.decode(errors="replace"))
                raise RuntimeError("Private dTinHub adapter could not compile")
            tmp.replace(exe)
        return str(exe)

    async def start(self, watchdog=None):
        exe=await self.build_helper()
        route=route_info()
        interface=route["interface"]
        if not re.fullmatch(r"en\d+",interface):
            raise RuntimeError("No direct en* default route; not overriding another network service")
        self.upstream=interface
        self.gateway=str(ipaddress.IPv4Address(route["gateway"]))
        from resolver import session_dns
        self.peer_dns = session_dns()
        dns_addresses = [socket.inet_ntoa(addr) for addr in self.peer_dns]
        print("PPP primary DNS offer:", dns_addresses[0], flush=True)
        # Resolve the proof host normally before any optional default route changes.
        loop=asyncio.get_running_loop()
        infos=await loop.getaddrinfo("example.com",80,family=socket.AF_INET,type=socket.SOCK_STREAM)
        candidates=[info[4][0] for info in infos if public_ip(info[4][0])]
        if not candidates:
            raise RuntimeError("The ordinary system resolver did not supply a public example.com IPv4")
        self.ip=candidates[0]
        parent, child=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
        parent.setblocking(False)
        self.socket=parent
        try:
            with (self.session/"dtinhub.log").open("wb") as log:
                monitor = Path(__file__).resolve().with_name("hub_monitor.py")
                self.child=subprocess.Popen([sys.executable, str(monitor), str(os.getpid()),
                     exe,str(child.fileno()),interface],
                     pass_fds=(child.fileno(),),stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                     start_new_session=True)
                if watchdog is not None:
                    watchdog.register(self.child.pid)
        finally:
            child.close()
        try:
            ready=await asyncio.wait_for(loop.sock_recv(parent,64),5)
        except asyncio.TimeoutError:
            self.check()
            raise RuntimeError(f"dTinHub startup timed out. See {self.session / 'dtinhub.log'}")
        if ready!=b"READY":
            raise RuntimeError("Private dTinHub helper did not initialize")
        self.status()
        print(f"AZZURRO: dTinHub running on {interface}; public IPv4 TCP, UDP and ping enabled.")
        print("PPP requests Google DNS (8.8.8.8).",flush=True)

    def online(self):
        self.ready=True
        self.status()

    def send(self,packet):
        self.seen+=1
        reason=reject_reason(packet)
        if reason:
            self.rejected+=1
            self.reject_reasons[reason]=self.reject_reasons.get(reason,0)+1
            if self.reject_reasons[reason]==1 or self.rejected<=4:
                print(f"GIALLO: PPP packet filtered: {reason} ({len(packet)} bytes)",flush=True)
                self.status()
            return
        self.check()
        try:
            self.socket.send(packet)
        except BlockingIOError:
            self.queue_dropped+=1
            if self.sent==0:
                print("GIALLO: gateway receive queue full before the first forwarded packet",flush=True)
            return
        self.sent+=1
        if self.sent==1:
            self.status()
            print("AZZURRO: public IPv4 packet crossed native PPP into dTinHub",flush=True)

    async def receive(self):
        loop=asyncio.get_running_loop()
        while True:
            packet=await loop.sock_recv(self.socket,2048)
            if packet == b"READY":
                print("GIALLO: dTinHub restarted. PPP stayed up. Reload any stalled pages.", flush=True)
                continue
            if self.ready and permitted(packet,outgoing=False):
                self.received+=1
                if self.received==1:
                    self.status()
                    print("AZZURRO: upstream reply received; sending through the modem",flush=True)
                return packet
            self.reply_rejected+=1

    def check(self):
        if self.child is not None and self.child.poll() is not None:
            log = self.session / "dtinhub.log"
            try:
                with log.open("rb") as f:
                    f.seek(max(0, os.fstat(f.fileno()).st_size-2048))
                    lines = f.read().decode(errors="replace").splitlines()[-6:]
                for line in lines:
                    print("dTinHub:", ascii(line), flush=True)
            except OSError:
                pass
            raise RuntimeError(f"dTinHub supervisor exited ({self.child.returncode}). See {log}")

    def close(self):
        self.ready=False
        try:
            self.status()
        except OSError as exc:
            print("GIALLO: could not save final dTinHub statistics:",exc,flush=True)
        print("dTinHub FINAL counters:",{"seen":self.seen,"rejected":self.rejected,
              "sent":self.sent,"received":self.received,"queue_dropped":self.queue_dropped,
              "reply_rejected":self.reply_rejected,"reject_reasons":self.reject_reasons,
              "ppp":self.ppp},flush=True)
        if self.child is not None and self.child.poll() is None:
            self.child.terminate()
            try:
                self.child.wait(2)
            except subprocess.TimeoutExpired:
                self.child.kill()
                self.child.wait()
        if self.socket is not None:
            self.socket.close()
