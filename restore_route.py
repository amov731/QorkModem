"""Restore the original network after QORKMODEM has ended; verify route and system DNS."""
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
        return True
    print(f"Current default: {action[1]}. Saved DHCP router: {router} on {interface}.")
    if not sys.stdin.isatty() or input("Restore this IPv4 default route? [y/N] ").strip().lower() not in ("y","yes"):
        print("Route unchanged. Run the recovery utility again when ready.")
        return False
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
            return True
    raise RuntimeError("Could not verify restoration. Reconnect Wi-Fi or Ethernet.")


# Test the current macOS system resolver. Do not choose a replacement DNS
# server, edit network preferences, or bypass configured network policies.
DNS_PROBE = "www.apple.com"

def dns_works():
    try:
        result = subprocess.run(
            ["/usr/bin/dscacheutil", "-q", "host", "-a", "name", DNS_PROBE],
            capture_output=True, text=True, timeout=10
        )
    except subprocess.TimeoutExpired:
        return False
    if result.returncode:
        return False
    for value in re.findall(r"(?m)^\s*(?:ip_address|ipv6_address):\s*(\S+)", result.stdout):
        try:
            ipaddress.ip_address(value)
            return True
        except ValueError:
            continue
    return False

def check_normal_network(interface, router):
    if read_default() != (interface, router):
        raise RuntimeError("Original route is no longer active; no DNS repair attempted.")
    if dns_works() and read_default() == (interface, router):
        print(f"AZZURRO: original route and system DNS verified ({DNS_PROBE}).")
        return True

    print("GIALLO: original route restored, but the system DNS check failed.")
    if not sys.stdin.isatty() or input(
        "Refresh the macOS DNS cache using your existing settings? [y/N] "
    ).strip().lower() not in ("y", "yes"):
        print("DNS unchanged. Reconnect Wi-Fi or Ethernet and renew DHCP if needed.")
        return False

    # Request administrator approval normally and never change sudo settings.
    subprocess.run(["/usr/bin/sudo", "-v"], check=True, timeout=60)
    if read_default() != (interface, router):
        raise RuntimeError("Network changed during authorization; leaving DNS alone.")
    physical_router(interface, router)

    subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/dscacheutil", "-flushcache"],
                   check=True, timeout=10)
    subprocess.run(["/usr/bin/sudo", "-n", "/usr/bin/killall", "-HUP", "mDNSResponder"],
                   check=True, timeout=10)

    for _ in range(3):
        time.sleep(1)
        if read_default() != (interface, router):
            raise RuntimeError("Original route changed while checking DNS.")
        if dns_works() and read_default() == (interface, router):
            print(f"AZZURRO: original route and system DNS verified ({DNS_PROBE}).")
            return True

    raise RuntimeError(
        "The original route is restored, but system DNS is still unavailable. "
        "An abandoned PPP process may still need to be stopped by an administrator. "
        "Reconnect your normal Wi-Fi or Ethernet and renew DHCP if needed."
    )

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
        if verify(data["upstream"],data["router"]):
            if not check_normal_network(data["upstream"],data["router"]):
                return 1
            return 0
        return 1

if __name__=="__main__":
    try:
        sys.exit(main())
    except (Exception,KeyboardInterrupt) as exc:
        sys.exit(f"Route check stopped: {exc}. If offline, reconnect Wi-Fi or Ethernet.")
