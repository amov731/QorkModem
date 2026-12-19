"""Native Apple pppd-managed default-route experiment.

This worker stays alive independently of the controller to restore its own
route operations if the controller disappears. It requests session DNS via IPCP and never changes saved DNS,
proxies, filters, persistent services, or routes belonging to another service.
"""
import asyncio
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time

from automatic import Child,finish_cleanup
from ppp_peer import INTERNET_MTU
from internet_test import current_ppp,get_route
from lifecycle import critical_signals
from web_route import proxy_active

ROOT=Path(__file__).resolve().parent
PEER="192.0.2.1"
LOCAL="192.0.2.2"
TRIAL=None


def route(scope=None):
    args=["/sbin/route","-n","get"]
    if scope: args+=["-ifscope",scope]
    args+=["default"]
    try:
        text=subprocess.check_output(args,text=True,stderr=subprocess.DEVNULL,timeout=5)
        return dict(re.findall(r"^\s*(gateway|interface|flags):\s*(.*?)\s*$",text,re.M))
    except (OSError,subprocess.SubprocessError):
        return None

def matches(info,interface,gateway):
    if not info or info.get("interface") != interface:
        return False
    if info.get("gateway") == gateway:
        return True
    # Apple's direct point-to-point default can omit an explicit gateway.
    flags=set(info.get("flags","").strip("<>").split(","))
    return (gateway == PEER and bool(re.fullmatch(r"ppp\d+",interface))
            and "gateway" not in info and {"UP","GLOBAL"} <= flags
            and "GATEWAY" not in flags)

def route_command(*args,check=True):
    return subprocess.run(["/usr/bin/sudo","-n","/sbin/route","-n",*args],check=check,timeout=10)

def live(pid):
    if not isinstance(pid,int) or pid<2:return False
    try:os.kill(pid,0);return True
    except OSError:return False

def status(path):
    data=json.loads(path.read_text())
    if not live(data.get("parent_pid")) or not live(data.get("gateway_pid")):
        raise RuntimeError("QORKMODEM controller or gateway ended")
    return data

def nwi():
    print("macOS network awareness:",flush=True)
    try:subprocess.run(["/usr/sbin/scutil","--nwi"],check=False,timeout=5)
    except (OSError,subprocess.SubprocessError):pass

class Uplink:
    def __init__(self,data):
        self.interface=data.get("upstream")
        if not isinstance(self.interface,str) or not re.fullmatch(r"en\d+",self.interface):
            raise RuntimeError("Expected ordinary physical uplink interface")
        self.router=str(ipaddress.IPv4Address(data["router"]))
        if not matches(route(),self.interface,self.router):
            raise RuntimeError("Default route has already changed; refusing to start")
        self.added=False
        self.touched=False
        self.ppp=None
    def scoped_ok(self):
        info=route(self.interface)
        return matches(info,self.interface,self.router) and "IFSCOPE" in info.get("flags","")
    def prepare(self):
        if proxy_active():
            raise RuntimeError("A system proxy configuration is active; not changing the primary route")
        subprocess.run(["/usr/bin/sudo","-n","-v"],check=True,timeout=10)
        if not matches(route(),self.interface,self.router):
            raise RuntimeError("Uplink changed before preparation")
        print(f"Original default: {self.interface} via {self.router}",flush=True)
        print("If disconnected without restoration, run Restore-Route.command after cleanup.",flush=True)
        if not self.scoped_ok():
            with critical_signals():
                route_command("add","-net","-ifscope",self.interface,"default",self.router)
                self.added=True
        if not self.scoped_ok():
            raise RuntimeError("Cannot verify scoped physical uplink; no PPP primary trial")
        print("AZZURRO: physical uplink has its own scoped route.",flush=True)
    async def restore(self):
        # pppd has been signalled before entering this function. Wait briefly
        # for Apple's own route management to restore the physical default.
        if self.touched:
            for _ in range(10):
                if matches(route(),self.interface,self.router):break
                await asyncio.sleep(.5)
            with critical_signals():
                current=route()
                if matches(current,self.interface,self.router):
                    pass
                elif self.scoped_ok() and self.ppp and matches(current,self.ppp,PEER):
                    result=route_command("change","default",self.router,check=False)
                    if result.returncode:print("ROSSO: default route restoration failed; run Restore-Route.command after cleanup.",flush=True)
                elif self.scoped_ok() and current is None:
                    result=route_command("add","default",self.router,check=False)
                    if result.returncode:print("ROSSO: no default route restored; run Restore-Route.command after cleanup.",flush=True)
                else:
                    print("GIALLO: network state changed; not overwriting another service's default route.",flush=True)
        with critical_signals():
            if self.added and matches(route(),self.interface,self.router) and self.scoped_ok():
                result=route_command("delete","-net","-ifscope",self.interface,"default",self.router,check=False)
                if result.returncode:print("GIALLO: could not remove our extra scoped route.",flush=True)
            final = route()
            if matches(final,self.interface,self.router):
                print("Verified original default:",final,flush=True)
            else:
                print("GIALLO: original default not verified. Current route:",final,flush=True)

async def wait_ppp(path,uplink,pppd):
    until=time.monotonic()+60
    while time.monotonic()<until:
        data=status(path)
        if pppd.poll() is not None:
            raise RuntimeError(f"Apple pppd exited ({pppd.rc}); inspect pppd.log")
        if not uplink.scoped_ok():
            raise RuntimeError("Physical uplink route disappeared")
        if data.get("online"):
            try:
                name=current_ppp()
                uplink.ppp=name
                return name
            except RuntimeError:
                pass
        await asyncio.sleep(.25)
    raise RuntimeError("PPP interface setup timed out")

async def prove_native(path,ip,ppp,uplink):
    # Test the PPP source first, then independently test normal app routing.
    info=get_route(ip)
    print("Native destination route:",info,flush=True)
    if info.get("interface")!=ppp or not matches(route(),ppp,PEER):
        raise RuntimeError("Apple did not select the native PPP route for the proof")
    if not uplink.scoped_ok():
        raise RuntimeError("Original uplink route is missing")
    print("Testing native TCP from the PPP address (25-second connect limit)…",flush=True)
    reader=writer=None
    try:
        try:
            reader,writer=await asyncio.wait_for(asyncio.open_connection(ip,80,family=socket.AF_INET,local_addr=(LOCAL,0)),25)
        except asyncio.TimeoutError as exc:
            raise RuntimeError("Native TCP connect timed out after 25 seconds; no verified modem Internet") from exc
        source=writer.get_extra_info("sockname")
        if not source or source[0]!=LOCAL:
            raise RuntimeError("macOS selected a non-PPP TCP source address; refusing to claim Internet over the modem")
        writer.write(b"GET / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\nUser-Agent: QORKMODEM-native-proof\r\n\r\n")
        await asyncio.wait_for(writer.drain(),5)
        line=await asyncio.wait_for(reader.readline(),25)
        if not line.startswith(b"HTTP/"):
            raise RuntimeError("No genuine HTTP response over PPP")
        data=status(path)
        print("dTinHub packet counters:",{k:data.get(k,0) for k in ("seen","rejected","sent","received")},flush=True)
        if not data.get("sent") or not data.get("received"):
            raise RuntimeError("HTTP did not traverse both directions of the modem")
        print("PPP HTTP succeeded. Checking ordinary application routing…", flush=True)
        try:
            _, app = await asyncio.wait_for(
                asyncio.open_connection(ip, 80, family=socket.AF_INET), 15)
        except (OSError, asyncio.TimeoutError) as exc:
            raise RuntimeError("PPP works but ordinary TCP failed. Restoring routing.") from exc
        try:
            addr = app.get_extra_info("sockname")
            if not addr or addr[0] != LOCAL or get_route(ip).get("interface") != ppp:
                raise RuntimeError("PPP works but ordinary apps selected another route. Restoring routing.")
        finally:
            app.close()
            try:
                await asyncio.wait_for(app.wait_closed(), 2)
            except (OSError, asyncio.TimeoutError):
                pass
        print("AZZURRO: native Internet verified through PPP:",line.decode("ascii","replace").strip(),flush=True)
    finally:
        try:
            debug=json.loads(path.read_text())
            print("Native proof packet snapshot:",{k:debug.get(k,0) for k in ("seen","rejected","sent","received","queue_dropped","reject_reasons","ppp")},flush=True)
        except (ValueError,OSError):
            pass
        if writer is not None:
            writer.close()
            try:await asyncio.wait_for(writer.wait_closed(),2)
            except (OSError,asyncio.TimeoutError):pass

async def watch_parent(path,uplink,parent):
    while True:
        await asyncio.sleep(1)
        try:
            status(path)
            if not uplink.scoped_ok():
                raise RuntimeError("Original scoped uplink disappeared")
        except Exception as exc:
            print("GIALLO: native trial watchdog:",exc,flush=True)
            parent.cancel()
            return

async def trial(path,ip,device):
    data=status(path)
    uplink=Uplink(data)
    monitor=pppd=other=None
    parent=asyncio.current_task()
    try:
        uplink.prepare()
        monitor=asyncio.create_task(watch_parent(path,uplink,parent))
        cmd=["/usr/bin/sudo","-n","/usr/sbin/pppd",device,"115200","local","nocrtscts",
             "noauth","defaultroute","noccp","novj","nodetach","debug",f"{LOCAL}:{PEER}",
             "mtu",str(INTERNET_MTU),"mru",str(INTERNET_MTU)]
        if data.get("peer_dns_count"):
            cmd.append("usepeerdns")
        print("Starting Apple-managed PPP with defaultroute; connectivity may briefly pause.",flush=True)
        pppd=Child(cmd,path.parent/"pppd.log")
        pppd.privileged=True
        uplink.touched=True
        ppp=await wait_ppp(path,uplink,pppd)
        print(f"AZZURRO: {ppp} connected. Waiting for Apple to publish its route.",flush=True)
        for _ in range(20):
            if matches(route(),ppp,PEER):break
            await asyncio.sleep(.25)
        nwi()
        current=route()
        print("Apple-published default:",current,flush=True)
        if matches(current,ppp,PEER):
            await prove_native(path,ip,ppp,uplink)
            if "peer_dns_count" in data:
                from resolver import require_dns
                await asyncio.get_running_loop().run_in_executor(None, require_dns)
            print(f"AZZURRO: native web connection active until Ctrl+C. Keep Terminal open.",flush=True)
            deadline=None if TRIAL is None else time.monotonic()+TRIAL
            while deadline is None or time.monotonic()<deadline:
                status(path)
                if pppd.poll() is not None or current_ppp()!=ppp or not matches(route(),ppp,PEER):
                    raise RuntimeError("Apple-managed native route ended")
                await asyncio.sleep(1)
        elif matches(current,uplink.interface,uplink.router):
            # Apple declined to make PPP primary. Test using the exact
            # one-host route only with the newly published PPP state.
            print("GIALLO: Apple retained the original default. Trying the one-host proof under native defaultroute state.",flush=True)
            other=Child([sys.executable,ROOT/"internet_test.py",ip,path,"--authorized"])
            if await other.wait(100)!=0:
                raise RuntimeError("Native PPP proof still failed. Check macOS network awareness above.")
            other=None
            other=Child([sys.executable,ROOT/"web_route.py",path,"--approved"])
            if await other.wait(None)!=0:
                raise RuntimeError("Native web route trial failed")
        else:
            raise RuntimeError("Another service changed the default route; stopping")
        print("Native trial finished.",flush=True)
    except Exception as exc:
        # Report before pppd termination: the peer may finish before this
        # worker completes its route-restoration finally block.
        print("GIALLO: native trial failed:",str(exc) or type(exc).__name__,flush=True)
        raise
    finally:
        async def cleanup():
            if monitor:
                monitor.cancel()
                await asyncio.gather(monitor,return_exceptions=True)
            try:
                if other:await other.stop()
            finally:
                try:
                    if pppd:
                        if uplink.ppp is None:
                            try:uplink.ppp=current_ppp()
                            except RuntimeError:pass
                        await pppd.stop()
                finally:await uplink.restore()
        await finish_cleanup(cleanup())

async def controlled(path,ip,device):
    loop=asyncio.get_running_loop()
    parent=asyncio.current_task()
    stopping=False
    def stop():
        nonlocal stopping
        if not stopping:
            stopping=True
            parent.cancel()
    for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP):loop.add_signal_handler(sig,stop)
    try:await trial(path,ip,device)
    finally:
        for sig in (signal.SIGINT,signal.SIGTERM,signal.SIGHUP):loop.remove_signal_handler(sig)

if __name__=="__main__":
    try:
        if sys.platform!="darwin" or len(sys.argv)!=4 or os.geteuid()==0:
            raise RuntimeError("Run through QORKMODEM on macOS as a normal user")
        path=Path(sys.argv[1]).resolve()
        ip=str(ipaddress.IPv4Address(sys.argv[2]))
        device=sys.argv[3]
        if not ipaddress.IPv4Address(ip).is_global or not re.fullmatch(r"/dev/ttys[0-9A-Za-z]+",device):
            raise RuntimeError("Unexpected proof IP or local virtual modem device")
        asyncio.run(controlled(path,ip,device))
    except asyncio.CancelledError:
        print("Native trial disconnected.",flush=True)
    except (OSError,RuntimeError,ValueError,asyncio.TimeoutError,subprocess.SubprocessError) as exc:
        print("GIALLO / native trial:",str(exc) or type(exc).__name__,file=sys.stderr,flush=True)
        sys.exit(1)
