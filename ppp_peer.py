"""Isolated, experimental asynchronous PPP responder for QORKMODEM.
Implements the portion of LCP, IPCP, and IPv4 ICMP echo needed for a
native pppd tests and optional session DNS negotiation.
"""
import asyncio
import os
import shlex
import socket
import struct

INTERNET_MTU = 1500
LCP, IPCP, IPV4 = 0xc021, 0x8021, 0x0021
PEER = socket.inet_aton("192.0.2.1")
CLIENT = socket.inet_aton("192.0.2.2")

def fcs16(data):
    val = 0xffff
    for c in data:
        val ^= c
        for _ in range(8):
            val = (val >> 1) ^ (0x8408 if val & 1 else 0)
    return val

def encode_frame(proto, body):
    raw = b"\xff\x03" + struct.pack("!H", proto) + body
    raw += struct.pack("<H", fcs16(raw) ^ 0xffff)
    escaped = bytearray(b"\x7e")
    for c in raw:
        if c < 0x20 or c in (0x7d, 0x7e):
            escaped.extend((0x7d, c ^ 0x20))
        else:
            escaped.append(c)
    escaped.append(0x7e)
    return bytes(escaped)

class FrameReader:
    def __init__(self):
        self.buf = bytearray()
        self.inside = False
        self.escaped = False
        self.stats = {"wire_bytes":0,"valid_frames":0,"bad_fcs":0,"short_frames":0,
                      "aborted_frames":0,"oversize_frames":0,"ipv4_frames":0,
                      "control_frames":0,"other_frames":0,"discarded_accm_bytes":0}

    def feed(self, data):
        self.stats["wire_bytes"]+=len(data)
        for c in data:
            if c == 0x7e:
                if self.inside and self.escaped:
                    self.stats["aborted_frames"]+=1
                elif self.inside and self.buf:
                    if len(self.buf)<4:
                        self.stats["short_frames"]+=1
                    elif fcs16(self.buf)!=0xf0b8:
                        self.stats["bad_fcs"]+=1
                    else:
                        packet = bytes(self.buf[:-2])
                        if packet.startswith(b"\xff\x03"):
                            packet = packet[2:]
                        if packet and packet[0]&1:
                            proto,body=packet[0],packet[1:]
                        elif len(packet)>=2 and packet[1]&1:
                            proto,body=int.from_bytes(packet[:2],"big"),packet[2:]
                        else:
                            proto=None
                            self.stats["short_frames"]+=1
                        if proto is not None:
                            self.stats["valid_frames"]+=1
                            if proto==IPV4:
                                self.stats["ipv4_frames"]+=1
                            elif proto in (LCP,IPCP):
                                self.stats["control_frames"]+=1
                            else:
                                self.stats["other_frames"]+=1
                            yield proto,body
                self.inside = True
                self.escaped = False
                self.buf.clear()
            elif self.inside:
                if self.escaped:
                    self.buf.append(c ^ 0x20)
                    self.escaped = False
                elif c == 0x7d:
                    self.escaped = True
                elif c >= 0x20:
                    self.buf.append(c)
                else:
                    # Negotiated receive ACCM is all control characters.
                    self.stats["discarded_accm_bytes"]+=1
                if len(self.buf) > 4096:
                    self.stats["oversize_frames"]+=1
                    self.inside = False
                    self.escaped = False
                    self.buf.clear()

def cp(code, ident, body=b""):
    return struct.pack("!BBH", code, ident, len(body)+4) + body

def tlvs(body):
    while body:
        if len(body) < 2 or body[1] < 2 or body[1] > len(body):
            raise ValueError("bad control option")
        n = body[1]
        yield body[:n]
        body = body[n:]

def checksum(data):
    if len(data) % 2:
        data += b"\0"
    total = sum(struct.unpack("!"+"H"*(len(data)//2), data))
    while total >> 16:
        total = (total & 0xffff) + (total >> 16)
    return (~total) & 0xffff

def echo_reply(packet):
    if len(packet) < 28 or packet[0] != 0x45 or packet[9] != 1:
        return None
    size = int.from_bytes(packet[2:4], "big")
    if size > len(packet) or size < 28 or packet[12:16] != CLIENT or packet[16:20] != PEER:
        return None
    if packet[6] & 0x3f or packet[7] or checksum(packet[:20]):
        return None
    body = bytearray(packet[20:size])
    if body[0:2] != b"\x08\0" or checksum(bytes(body)):
        return None
    body[0] = 0
    body[2:4] = b"\0\0"
    body[2:4] = struct.pack("!H", checksum(bytes(body)))
    header = bytearray(packet[:20])
    header[12:20] = PEER + CLIENT
    header[8] = 64
    header[10:12] = b"\0\0"
    header[10:12] = struct.pack("!H", checksum(bytes(header)))
    return bytes(header + body)

class Peer:
    def __init__(self, internet=False, dns=()):
        self.dns = dict(zip((129,131), dns)) if internet else {}
        self.internet=internet
        self.magic = os.urandom(4)
        self.mru = INTERNET_MTU if internet else 576
        self.requests = {
            LCP: (1, struct.pack("!BBH", 1, 4, self.mru) + b"\x02\x06\xff\xff\xff\xff" + b"\x05\x06" + self.magic),
            IPCP: (2, b"\x03\x06" + PEER),
        }
        self.ours = {LCP: False, IPCP: False}
        self.theirs = {LCP: False, IPCP: False}
        self.started = False
        self.finished = False
        self.link_up = False

    def open(self, proto):
        return self.ours[proto] and self.theirs[proto]

    def request(self, proto):
        ident, options = self.requests[proto]
        return proto, cp(1, ident, options)

    def handle(self, proto, body):
        result = []
        if proto == IPV4:
            if self.link_up:
                reply = echo_reply(body)
                if reply:
                    print("AZZURRO: IPv4 echo request crossed the modem; replying", flush=True)
                    result.append((IPV4, reply))
            return result
        if proto not in (LCP, IPCP):
            if self.open(LCP):
                result.append((LCP, cp(8, 99, struct.pack("!H", proto)+body[:570])))
            return result
        if len(body) < 4:
            return result
        code, ident, size = struct.unpack("!BBH", body[:4])
        if size < 4 or size > len(body):
            return result
        data = body[4:size]
        if code == 1:
            reject = bytearray()
            nak = bytearray()
            addr_seen = False
            try:
                for o in tlvs(data):
                    if proto == LCP:
                        # Only ordinary MRU, ACCM and magic number. Reject compression/auth.
                        if o[0] == 1 and len(o) == 4:
                            if int.from_bytes(o[2:], "big") < self.mru:
                                nak.extend(struct.pack("!BBH",1,4,self.mru))
                        elif o[0] == 2 and len(o) == 6:
                            pass
                        elif o[0] == 5 and len(o) == 6:
                            pass
                        else:
                            reject.extend(o)
                    elif o[0] in self.dns and len(o) == 6:
                        # RFC 1877 primary and secondary DNS options.
                        if o[2:] != self.dns[o[0]]:
                            nak.extend(o[:2] + self.dns[o[0]])
                    elif o[0] == 3 and len(o) == 6:
                        addr_seen = True
                        if o[2:] != CLIENT:
                            nak.extend(b"\x03\x06" + CLIENT)
                    else:
                        reject.extend(o)
            except ValueError:
                return result
            if proto == IPCP and not addr_seen:
                nak.extend(b"\x03\x06" + CLIENT)
            if reject:
                result.append((proto, cp(4, ident, bytes(reject))))
            elif nak:
                result.append((proto, cp(3, ident, bytes(nak))))
            else:
                if proto == IPCP and self.dns:
                    primary = next((o[2:] for o in tlvs(data) if o[0] == 129), None)
                    if primary:
                        print("PPP negotiated DNS:", socket.inet_ntoa(primary), flush=True)
                    else:
                        print("GIALLO: pppd did not negotiate primary DNS.", flush=True)
                self.theirs[proto] = True
                result.append((proto, cp(2, ident, data)))
        elif code == 2:
            if (ident, data) == self.requests[proto]:
                self.ours[proto] = True
        elif code == 3 or code == 4:
            # Accept LCP option removal only; the isolated peer IP must not change.
            current_id, current = self.requests[proto]
            if ident == current_id and proto == LCP and code == 4:
                try:
                    declined = set(tlvs(data))
                    new = b"".join(o for o in tlvs(current) if o not in declined)
                    self.requests[proto] = ((ident + 1) % 256, new)
                    result.append(self.request(proto))
                except ValueError:
                    pass
        elif code == 5:
            result.append((proto, cp(6, ident, data)))
            self.finished = True
        elif proto == LCP and code == 9 and len(data) >= 4:
            result.append((LCP, cp(10, ident, self.magic + data[4:])))
        if self.open(LCP) and not self.started:
            print("AZZURRO: native PPP LCP open", flush=True)
            self.started = True
            result.append(self.request(IPCP))
        if self.open(IPCP) and self.open(LCP) and not self.link_up:
            self.link_up = True
            print("AZZURRO: native PPP IPv4 open"+(" (web gateway ready for proof)" if self.internet else " (isolated test only)"), flush=True)
            if not self.internet:
                print("In another Terminal: ping -c 5 192.0.2.1", flush=True)
        return result

async def serve_native_test(answerer, caller, ui=None, gateway=None, automatic=False, local_web=None, session=None):
    # No pppd process or privileged system changes from this program.
    a, b = caller.serial, answerer.serial
    path = a.path
    # Leave the descriptor open and idle to preserve the modem carrier.
    # Only Apple pppd will read/write the caller data stream from this point.
    if not os.path.exists(path):
        raise RuntimeError("The caller serial port disappeared when released")
    command = ["/usr/bin/sudo", "/usr/sbin/pppd", path, "115200", "local", "nocrtscts",
               "noauth", "nodefaultroute", "noccp", "novj", "nodetach", "debug",
               "192.0.2.2:192.0.2.1", "mtu", "576", "mru", "576"]
    if gateway is not None:
        command[-4:] = ["mtu", str(INTERNET_MTU), "mru", str(INTERNET_MTU)]
    connected=asyncio.Event()
    if automatic or local_web is not None:
        from automatic import authorize
        authorize()
    if not automatic and local_web is None:
        print("\nManual native PPP. Use a SECOND Terminal:")
        print(" ".join(shlex.quote(x) for x in command), flush=True)
        print("Stop any route trial FIRST; then pppd; then this call.", flush=True)

    peer, reader = Peer(gateway is not None, getattr(gateway, "peer_dns", ())), FrameReader()
    if gateway is not None:
        gateway.ppp=reader.stats
    client_started = False
    write_lock = asyncio.Lock()
    async def send_frame(proto, body):
        async with write_lock:
            await b.write(encode_frame(proto, body))

    async def upstream_replies():
        while True:
            packet = await gateway.receive()
            if peer.link_up:
                await send_frame(IPV4, packet)
    reply_task = asyncio.create_task(upstream_replies()) if gateway is not None else None
    status_task = asyncio.create_task(gateway.publish_status()) if gateway is not None else None

    async def run_link():
        nonlocal client_started
        while not peer.finished:
            if gateway is not None:
                gateway.check()
                if status_task.done():
                    status_task.result()
                if reply_task.done():
                    reply_task.result()
                    raise RuntimeError("dTinHub stopped")
            # Wait for pppd's initial request, avoiding a queue before it opens.
            try:
                incoming = await asyncio.wait_for(b.chunk(), 3)
            except asyncio.TimeoutError:
                active = IPCP if peer.started else LCP
                if client_started and not peer.ours[active]:
                    await send_frame(*peer.request(active))
                continue
            for proto, packet in reader.feed(incoming):
                if not client_started and proto == LCP:
                    client_started = True
                    await send_frame(*peer.request(LCP))
                if proto == IPV4 and peer.link_up and gateway is not None and packet[16:20]!=PEER:
                    gateway.send(packet)
                if proto == IPV4 and peer.link_up and local_web is not None:
                    for response in local_web.handle(packet):
                        await send_frame(IPV4,response)
                was_open = peer.link_up
                for response in peer.handle(proto, packet):
                    await send_frame(*response)
                if peer.link_up and not was_open:
                    if gateway is not None:
                        import sys
                        from pathlib import Path
                        gateway.online()
                        connected.set()
                        if automatic:
                            continue
                        command = [sys.executable, str(Path(__file__).resolve().parent / "internet_test.py"), gateway.ip, str(gateway.status_path)]
                        print("dTinHub: run this in a THIRD Terminal to test real Internet traffic:",flush=True)
                        print(" ".join(shlex.quote(x) for x in command),flush=True)
                        primary = [sys.executable, str(Path(__file__).resolve().parent / "web_route.py"), str(gateway.status_path)]
                        print("AFTER the host-route web test succeeds, start a temporary primary IPv4 web trial:")
                        print(" ".join(shlex.quote(x) for x in primary),flush=True)
                        if ui is not None:
                            ui.update(1.0, "Native PPP connected", "dTinHub web gateway ready; run the printed test.", "connected")
                    elif local_web is not None:
                        connected.set()
                    elif ui is not None:
                        ui.update(1.0, "Native PPP test connected", "Isolated IPv4 link; no Internet forwarding.", "connected")
    try:
        if automatic:
            from automatic import supervise, managed_workflow
            await supervise(run_link(),managed_workflow(command,gateway,connected))
        elif local_web is not None:
            from automatic import supervise
            from local_web import workflow
            await supervise(run_link(),workflow(command,connected,local_web,session))
        else:
            await run_link()
    finally:
        if local_web is not None:
            import json
            summary={"local_web":local_web.stats,"ppp":reader.stats}
            print("dTinNET local FINAL counters:",summary,flush=True)
            if session is not None:
                try:(session/"local-web-status.json").write_text(json.dumps(summary),encoding="utf-8")
                except OSError as exc:print("GIALLO: cannot save local diagnostic:",exc,flush=True)
        if status_task is not None:
            status_task.cancel()
            await asyncio.gather(status_task,return_exceptions=True)
            # Final status is exact, including all previously quiet drops.
            try:
                gateway.status()
            except OSError as exc:
                print("GIALLO: final PPP statistics could not be saved:",exc,flush=True)
        if reply_task is not None:
            reply_task.cancel()
            await asyncio.gather(reply_task,return_exceptions=True)
