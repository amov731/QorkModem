"""Explicit, time-limited native IPv4 default-route trial.
Run as the normal Mac user; only individual route operations use sudo.
Changing the default can briefly affect all IPv4 apps, so a verified
scoped test and explicit local confirmation are prerequisites.
"""
import ipaddress
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import time

from gateway import route_info
from internet_test import current_ppp
from lifecycle import critical_signals

TRIAL_SECONDS=None

def command(*args,check=True):
    return subprocess.run(["/usr/bin/sudo","-n","/sbin/route","-n",*args],check=check)

def alive(pid):
    if not isinstance(pid,int) or pid<2:
        return False
    try:
        os.kill(pid,0)
        return True
    except OSError:
        return False

def read_status(path):
    data=json.loads(path.read_text())
    if not data.get("online") or not alive(data.get("parent_pid")) or not alive(data.get("gateway_pid")):
        raise RuntimeError("The native dTinHub session is not active")
    if not isinstance(data.get("sent"),int) or not isinstance(data.get("received"),int) or not data["sent"] or not data["received"]:
        raise RuntimeError("Complete the printed host-route Internet test first; no bidirectional Internet packets recorded")
    return data

def proxy_active():
    text=subprocess.check_output(["/usr/sbin/scutil","--proxy"],text=True)
    return bool(re.search(r"\b(?:HTTPEnable|HTTPSEnable|SOCKSEnable|ProxyAutoConfigEnable|ProxyAutoDiscoveryEnable)\s*:\s*1\b",text))

def try_route(scope=None):
    try:
        return route_info(scope)
    except (subprocess.CalledProcessError,RuntimeError):
        return None

def matches(info,interface,gateway):
    return info is not None and info.get("interface")==interface and info.get("gateway")==gateway

def main():
    approved = len(sys.argv)==3 and sys.argv[2]=="--approved"
    if sys.platform!="darwin" or (len(sys.argv)!=2 and not approved) or os.geteuid()==0:
        raise RuntimeError("Run the printed QORKMODEM command in a normal Mac Terminal, not sudo.")
    path=Path(sys.argv[1]).resolve()
    data=read_status(path)
    ppp=current_ppp()
    try:
        proof=json.loads(path.with_name("web-test-proof.json").read_text())
    except (OSError,ValueError):
        raise RuntimeError("Run the printed host-route HTTP test to completion first.")
    if (proof.get("parent_pid")!=data["parent_pid"] or proof.get("gateway_pid")!=data["gateway_pid"]
        or proof.get("interface")!=ppp or not 0<=time.time()-proof.get("time",0)<=600):
        raise RuntimeError("The host-route Internet proof is stale; repeat the test for this call.")
    upstream=data.get("upstream")
    if not isinstance(upstream,str) or not re.fullmatch(r"en\d+",upstream):
        raise RuntimeError("Expected original physical en* interface.")
    router=str(ipaddress.IPv4Address(data["router"]))
    if not matches(route_info(),upstream,router):
        raise RuntimeError("Original default route changed; stop rather than override another network service.")
    if proxy_active():
        raise RuntimeError("A system proxy or proxy configuration is active. Primary trial won't override it.")
    print(f"Temporary PRIMARY IPv4 web trial: {upstream} -> {ppp}.")
    print("Public IPv4 TCP, UDP and ICMP ping are supported.")
    print("Other IPv4 applications may temporarily fail. IPv6 and LAN routes stay unchanged.")
    print("No session time limit. Ctrl+C disconnects. Keep this Terminal open.")
    print("If offline after cleanup, run Restore-Route.command.")
    if not approved and input("Type YES to temporarily change your Mac's IPv4 default route: ").strip()!="YES":
        print("Cancelled; no route changes.")
        return
    subprocess.run(["/usr/bin/sudo",*(["-n"] if approved else []),"-v"],check=True)
    # Recheck after authorization, before any changes.
    if not matches(route_info(),upstream,router) or current_ppp()!=ppp:
        raise RuntimeError("Network changed while awaiting approval.")
    read_status(path)
    scoped_added=False
    tried_change=False
    try:
        scoped=try_route(upstream)
        if not (matches(scoped,upstream,router) and "IFSCOPE" in scoped.get("flags","")):
            with critical_signals():
                command("add","-net","-ifscope",upstream,"default",router)
                scoped_added=True
        scoped=try_route(upstream)
        if not (matches(scoped,upstream,router) and "IFSCOPE" in scoped.get("flags","")):
            raise RuntimeError("Could not verify a separate scoped uplink route; not changing default.")
        with critical_signals():
            tried_change=True
            command("change","default","192.0.2.1")
        if not matches(try_route(),ppp,"192.0.2.1"):
            raise RuntimeError("Mac did not install a PPP primary route.")
        if not matches(try_route(upstream),upstream,router):
            raise RuntimeError("Physical upstream no longer has its own route.")
        if "peer_dns_count" in data:
            from resolver import require_dns
            require_dns()
        print(f"AZZURRO: {ppp} is the default IPv4 route. Try a NEW web connection.",flush=True)
        print("For a definite IPv4 test in another Terminal: curl -4 https://example.com")
        print("Ctrl+C here restores the original route.",flush=True)
        deadline=None if TRIAL_SECONDS is None else time.monotonic()+TRIAL_SECONDS
        while deadline is None or time.monotonic()<deadline:
            read_status(path)
            if current_ppp()!=ppp or not matches(try_route(),ppp,"192.0.2.1"):
                raise RuntimeError("PPP primary route disappeared; ending trial.")
            if not matches(try_route(upstream),upstream,router):
                raise RuntimeError("Physical upstream route changed; ending trial.")
            time.sleep(1)
        print("Trial expired.")
    finally:
        with critical_signals():
            if tried_change:
                current=try_route()
                scoped=try_route(upstream)
                if matches(current,ppp,"192.0.2.1") and matches(scoped,upstream,router):
                    result=command("change","default",router,check=False)
                    if result.returncode:
                        print("GIALLO: restoration failed. Run Restore-Route.command after cleanup.",file=sys.stderr)
                elif current is None and matches(scoped,upstream,router):
                    result=command("add","default",router,check=False)
                    if result.returncode:
                        print("GIALLO: restoration failed. Check the original network service.",file=sys.stderr)
                elif not matches(current,upstream,router):
                    print("GIALLO: another service changed the route; not overwriting it.",file=sys.stderr)
            # Remove ONLY the extra scoped route we created, and only after the
            # original default is restored. If restoration failed, keep the
            # physical scoped route available for recovery.
            if scoped_added and matches(try_route(),upstream,router):
                scoped=try_route(upstream)
                if matches(scoped,upstream,router) and "IFSCOPE" in scoped.get("flags",""):
                    command("delete","-net","-ifscope",upstream,"default",router,check=False)
            print("Current default:",try_route(),flush=True)

if __name__=="__main__":
    def stop(_sig,_frame):raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGHUP,stop)
    try:
        main()
    except KeyboardInterrupt:
        print("\nTrial stopped.")
    except (RuntimeError,OSError,ValueError,subprocess.CalledProcessError) as exc:
        print("GIALLO:",exc,file=sys.stderr)
        sys.exit(1)
