"""Verify the last QORKMODEM default and offer a narrowly scoped repair."""
import ipaddress
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from lifecycle import exclusive
from internet_test import current_ppp

BASE = Path.home() / "Library" / "Application Support" / "QORKMODEM"

def read_default():
    result = subprocess.run(["/sbin/route", "-n", "get", "default"],
        capture_output=True, text=True, timeout=5, env=dict(os.environ, LC_ALL="C"))
    if result.returncode:
        if "not in table" in result.stderr.lower() or "no such process" in result.stderr.lower():
            return None
        raise RuntimeError("Cannot read default route: " + result.stderr.strip())
    fields = dict(re.findall(r"^[ \t]*(gateway|interface):[ \t]*(\S+)", result.stdout, re.M))
    if "interface" not in fields:
        raise RuntimeError("Unrecognized route output")
    return fields["interface"], fields.get("gateway")

def physical_router(interface, router):
    # Require the current DHCP lease and the kernel's path to agree.
    lease = subprocess.check_output(["/usr/sbin/ipconfig","getoption",interface,"router"],
                                    text=True, timeout=5).split()
    if not lease or lease[0] != router:
        raise RuntimeError("Current DHCP router differs from the saved router.")
    path = subprocess.check_output(["/sbin/route","-n","get",router],text=True,timeout=5)
    if not re.search(r"(?m)^\s*interface:\s*" + re.escape(interface) + r"\s*$",path):
        raise RuntimeError("Saved router is no longer reachable on the original interface.")

def plan(interface, router):
    if not isinstance(interface,str) or not re.fullmatch(r"en[0-9]+",interface):
        raise RuntimeError("No valid saved Ethernet or Wi-Fi interface.")
    ip = ipaddress.IPv4Address(router)
    if str(ip)!=router or ip.is_loopback or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
        raise RuntimeError("Invalid saved router.")
    current = read_default()
    if current == (interface,router):
        return None
    if current is not None:
        name, gateway = current
        if not re.fullmatch(r"ppp[0-9]+",name) or gateway not in (None,"192.0.2.1") or current_ppp()!=name:
            raise RuntimeError(f"A different service owns the current default {current}. Leaving it alone.")
    physical_router(interface,router)
    return ("add" if current is None else "change", current)

def verify(interface, router):
    action = plan(interface,router)
    if action is None:
        print(f"Verified original IPv4 default on {interface} via {router}.")
        return
    print(f"Current default: {action[1]}. Saved DHCP router: {router} on {interface}.")
    if not sys.stdin.isatty() or input("Restore this IPv4 default route? [y/N] ").strip().lower() not in ("y","yes"):
        print("Route unchanged. Run Restore-Route.command when ready.")
        return
    subprocess.run(["/usr/bin/sudo","-v"], check=True, timeout=60)
    # Recheck ownership after the prompt and authorization delay.
    if plan(interface,router) != action:
        raise RuntimeError("Network changed while waiting. No route command issued.")
    subprocess.run(["/usr/bin/sudo","-n","/sbin/route","-n",action[0],"default",router],
                   check=True,timeout=10)
    for _ in range(6):
        time.sleep(.5)
        if read_default()==(interface,router):
            print(f"Verified restored IPv4 default on {interface} via {router}.")
            return
    raise RuntimeError("Could not verify restoration. Reconnect Wi-Fi or Ethernet.")

def main():
    if sys.platform!="darwin" or os.geteuid()==0:
        raise RuntimeError("Run as your regular Mac account.")
    with exclusive(BASE):
        paths=list((BASE/"sessions").glob("qork-*/gateway-status.json"))
        if not paths:
            raise RuntimeError("No saved QORKMODEM gateway session.")
        path=max(paths,key=lambda item:item.stat().st_mtime_ns)
        print("Checking",path)
        data=json.loads(path.read_text())
        verify(data["upstream"],data["router"])

if __name__=="__main__":
    try:
        main()
    except (Exception,KeyboardInterrupt) as exc:
        sys.exit(f"Route check stopped: {exc}. If offline, reconnect Wi-Fi or Ethernet.")
