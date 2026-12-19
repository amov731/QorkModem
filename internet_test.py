"""One public HTTP test via the already-running local PPP lab.
Uses only the system's normal resolver and a temporary unscoped host route.
The default route and existing services are never edited.
"""
import ipaddress
import json
from pathlib import Path
import re
import signal
import socket
import subprocess
import sys
import time
from lifecycle import critical_signals


def execute(args, **kw):
    return subprocess.run(args,check=True,**kw)

def get_route(address):
    text=subprocess.check_output(["/sbin/route","-n","get",address],text=True,timeout=8)
    return dict(re.findall(r"^\s*(destination|gateway|interface|flags):\s*(.*?)\s*$",text,re.M))

def default_interface():
    return get_route("default").get("interface")

def test_route_owned(info,address,interface):
    return (info.get("destination")==address and info.get("gateway")=="192.0.2.1"
            and info.get("interface")==interface and "HOST" in info.get("flags","")
            and "STATIC" in info.get("flags",""))

def counters(interface):
    try:
        info=subprocess.check_output(["/usr/sbin/netstat","-ibn","-I",interface],text=True,timeout=5)
        print(info.strip(),flush=True)
    except (OSError,subprocess.SubprocessError):
        print("GIALLO: interface counters unavailable",flush=True)

def remove_owned_route(delete,address,interface,upstream):
    try:
        route=get_route(address)
    except (OSError,subprocess.SubprocessError):
        print("GIALLO: cannot verify host route ownership. Inspect the printed recovery command.",file=sys.stderr)
        return False
    if test_route_owned(route,address,interface):
        result=subprocess.run(delete,check=False,timeout=10)
        if result.returncode:
            print("GIALLO: temporary route deletion failed. Inspect the printed recovery command.",file=sys.stderr)
            return False
        return True
    if route.get("interface")==upstream and route.get("destination")!=address:
        print("Temporary host route appears to have already disappeared.",flush=True)
        return True
    print("GIALLO: route changed since installation; not deleting another route.",file=sys.stderr)
    return False

def current_ppp():
    data=subprocess.check_output(["/sbin/ifconfig"],text=True)
    matches=[]
    for block in re.split(r"\n(?=\S)",data):
        m=re.match(r"(ppp\d+):",block)
        if m and re.search(r"\binet 192\.0\.2\.2 --> 192\.0\.2\.1\b",block):
            matches.append(m.group(1))
    if len(matches)!=1:
        raise RuntimeError("Exactly one QORKMODEM PPP test interface must be active")
    return matches[0]

def main():
    authorized = len(sys.argv)==4 and sys.argv[3]=="--authorized"
    if sys.platform!="darwin" or (len(sys.argv) not in (2,3) and not authorized):
        raise RuntimeError("Run the test command printed by QORKMODEM on your Mac")
    address=str(ipaddress.IPv4Address(sys.argv[1]))
    normal_ips={a[4][0] for a in socket.getaddrinfo("example.com",80,family=socket.AF_INET,type=socket.SOCK_STREAM)}
    if address not in normal_ips or not ipaddress.IPv4Address(address).is_global:
        raise RuntimeError("The supplied IP is not a current public example.com DNS result. Redial.")
    interface=current_ppp()
    upstream=default_interface()
    if not upstream or not re.fullmatch(r"en\d+",upstream):
        raise RuntimeError("Expected unchanged direct en* upstream. Stop rather than change your network.")
    sudo=["/usr/bin/sudo"]+(["-n"] if authorized else [])
    add=sudo+["/sbin/route","-n","add","-host",address,"192.0.2.1"]
    delete=sudo+["/sbin/route","-n","delete","-host",address,"192.0.2.1"]
    # First prove IPv4 data traverses the PPP link, before introducing
    # any Internet route. IPCP alone does not prove usable IP transport.
    print(f"Testing local PPP peer on {interface} (no external route yet)…",flush=True)
    local=subprocess.run(["/sbin/ping","-n","-c","1","-W","2000","192.0.2.1"],
                         check=False,timeout=15)
    if local.returncode:
        raise RuntimeError("Native PPP peer did not answer ping. No Internet route changed.")
    print("AZZURRO: PPP IPv4 echo verified.",flush=True)
    print(f"Temporary host route for example.com ({address}) via {interface}, next hop 192.0.2.1.")
    print("Only this exact IPv4 address is temporarily rerouted; the default route is not edited.")
    print("Default route remains on "+upstream+".")
    print("The route will be removed on completion. If interrupted, the cleanup command is:")
    print(" ".join(delete),flush=True)
    print("PPP interface counters before the Internet proof:",flush=True)
    counters(interface)
    installed=False
    http_ok=False
    cleaned=False
    try:
        with critical_signals():
            execute(add)
            installed=True
        route=get_route(address)
        print("Selected host route:",route,flush=True)
        if not test_route_owned(route,address,interface):
            raise RuntimeError("Exact PPP host route not verified; refusing to test")
        if default_interface()!=upstream:
            raise RuntimeError("Default route changed unexpectedly; refusing to test")
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as conn:
            conn.settimeout(35)
            # A normal destination route selects the interface; retain the
            # explicit PPP source address without a separate socket scope.
            conn.bind(("192.0.2.2",0))
            start=time.monotonic()
            print("Opening TCP from the native PPP source address…",flush=True)
            conn.connect((address,80))
            conn.sendall(b"GET / HTTP/1.1\r\nHost: example.com\r\nConnection: close\r\nUser-Agent: QORKMODEM-native-PPP-test\r\n\r\n")
            response=bytearray()
            while len(response)<65536:
                part=conn.recv(min(4096,65536-len(response)))
                if not part:
                    break
                response.extend(part)
            elapsed=time.monotonic()-start
        if not response.startswith(b"HTTP/"):
            raise RuntimeError("No valid HTTP response through the PPP link")
        http_ok=True
        print(response.decode("utf-8","replace")[:1200])
        print(f"AZZURRO: {len(response)} HTTP bytes over native {interface}; {elapsed:.2f} seconds")
        print("Check the dTinHub Terminal for both outgoing and incoming modem packets.")
    finally:
        with critical_signals():
            if installed:
                cleaned=remove_owned_route(delete,address,interface,upstream)
            print("Default interface:",default_interface())
            print("PPP interface counters after the Internet proof:",flush=True)
            counters(interface)
            if len(sys.argv)>=3:
                try:
                    debug=json.loads(Path(sys.argv[2]).read_text())
                    print("dTinHub packet counters:", {k:debug.get(k,0) for k in ("seen","rejected","sent","received")},flush=True)
                except (OSError,ValueError):
                    pass
    if http_ok and cleaned and len(sys.argv)>=3:
        path=Path(sys.argv[2]).resolve()
        status=json.loads(path.read_text())
        if status.get("online") and status.get("sent",0)>0 and status.get("received",0)>0:
            proof=path.with_name("web-test-proof.json")
            proof.write_text(json.dumps({"parent_pid":status["parent_pid"],"gateway_pid":status["gateway_pid"],
                                         "time":time.time(),"interface":interface}))
            print("AZZURRO: HTTP proof recorded. The primary-route trial is available.")
            return
        raise RuntimeError("No matching native link traffic; proof not recorded")
    if authorized:
        raise RuntimeError("Host-route test or route cleanup failed")

if __name__=="__main__":
    def stop(_signum,_frame):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM,stop)
    signal.signal(signal.SIGHUP,stop)
    try:
        main()
    except (RuntimeError, OSError, ValueError, subprocess.SubprocessError, KeyboardInterrupt) as exc:
        print("GIALLO:",str(exc) or type(exc).__name__,file=sys.stderr)
        sys.exit(1)
