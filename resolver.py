"""Session DNS for native PPP. No writes to macOS network preferences."""
import ipaddress
import re
import socket
import subprocess
import time
from ppp_peer import CLIENT

DNS_SERVER = "8.8.8.8"
HOST = "www.google.com"

def session_dns():
    return (socket.inet_aton(DNS_SERVER),)

def public_answer(values):
    for value in values:
        try:
            addr = ipaddress.IPv4Address(value)
        except ValueError:
            continue
        if addr.is_global and not addr.is_multicast:
            return True
    return False

def check_lookup():
    # Bind the direct test to the negotiated PPP address
    # and separately check what macOS applications can resolve.
    direct = system = False
    try:
        result = subprocess.check_output(
            ["/usr/bin/dig", "-4", "-b", socket.inet_ntoa(CLIENT),
             "@"+DNS_SERVER, HOST, "A", "+short", "+bufsize=1232", "+tries=2", "+time=4"],
            text=True, timeout=12, stderr=subprocess.STDOUT)
        direct = public_answer(result.splitlines())
        if not direct:
            print("GIALLO: 8.8.8.8 returned no public IPv4 answer.", flush=True)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f"GIALLO: direct PPP DNS test failed ({exc}).", flush=True)
    if direct:
        print(f"8.8.8.8 answered for {HOST} from the PPP address.", flush=True)
    try:
        output = subprocess.check_output(
            ["/usr/bin/dscacheutil", "-q", "host", "-a", "name", HOST],
            text=True, timeout=10)
        system = public_answer(re.findall(r"(?m)^\s*ip_address:\s*(\S+)", output))
    except (OSError, subprocess.SubprocessError):
        pass
    print(f"macOS lookup for {HOST}: " + ("OK" if system else "FAILED"), flush=True)
    if direct and not system:
        print("GIALLO: Google DNS answered but macOS lookup failed. Check the PPP DNS settings.", flush=True)
    return direct and system


def require_dns():
    if check_lookup():
        return
    print("Waiting for macOS to finish updating DNS, then retrying…", flush=True)
    time.sleep(3)
    if not check_lookup():
        raise RuntimeError("PPP DNS verification failed twice. Restoring the previous route.")
