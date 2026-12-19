"""Isolated HTTP proof over the existing native PPP peer.

A deliberately limited TCP responder for one fixed local IPv4 address and
port. No OS listener, proxy, resolver, forwarding or upstream sockets.
"""
import asyncio
import json
import secrets
import socket
import struct
import time
from ppp_peer import CLIENT, PEER, checksum

SERVER_IP="192.0.2.1"
CLIENT_IP="192.0.2.2"
PORT=8080
MASK=0xffffffff
FIN,SYN,RST,PSH,ACK=1,2,4,8,16
LIMIT=2048
TTL=45
HOLD_SECONDS=120

def plus(seq,n):return (seq+n)&MASK

def segment(source,dest,sport,dport,seq,ack,flags,payload=b"",options=b"",ipid=0):
    """Build one IPv4/TCP packet with real header and TCP checksums."""
    if len(options)%4 or len(options)>40:
        raise ValueError("TCP option size")
    header=struct.pack("!HHIIBBHHH",sport,dport,seq,ack,
        (5+len(options)//4)<<4,flags,4096,0,0)+options
    tcp=bytearray(header+payload)
    pseudo=source+dest+struct.pack("!BBH",0,6,len(tcp))
    tcp[16:18]=struct.pack("!H",checksum(pseudo+tcp))
    ip=bytearray(struct.pack("!BBHHHBBH4s4s",0x45,0,20+len(tcp),ipid,0x4000,64,6,0,source,dest))
    ip[10:12]=struct.pack("!H",checksum(bytes(ip)))
    return bytes(ip+tcp)

class Connection:
    def __init__(self,seq):
        self.client_next=plus(seq,1)
        self.server_isn=secrets.randbits(32)
        self.server_next=plus(self.server_isn,1)
        self.touched=time.monotonic()
        self.request=bytearray()
        self.reply=b""
        self.reply_acked=False
        self.syn_seq=seq

class LocalWeb:
    def __init__(self):
        self.token=secrets.token_hex(8)
        self.body=("<!doctype html><meta charset=utf-8><title>dTinNET</title>"
                   "<h1>dTinNET: AZZURRO</h1><p>Native QORKMODEM PPP web test.</p>"
                   "<p>56K V.91 modem link; local test, not Internet.</p>"
                   "<p>Proof: "+self.token+"</p>").encode("ascii")
        self.connections={}
        self.stats={"tcp_packets":0,"wrong_endpoint":0,"invalid_ip":0,
                    "invalid_tcp":0,"syn":0,"requests":0,"responses":0,
                    "response_acks":0,"out_of_order":0,"retransmissions":0}
        self.ipid=0

    def reply(self,port,seq,ack,flags,data=b"",options=b""):
        self.ipid=(self.ipid+1)&0xffff
        return segment(PEER,CLIENT,PORT,port,seq,ack,flags,data,options,self.ipid)

    def http(self,request):
        first=request.split(b"\r\n",1)[0].split(b" ")
        if len(first)==3 and first[0]==b"GET" and first[1] in (b"/",b"/proof"):
            status=b"200 OK";body=self.body
        else:
            status=b"404 Not Found";body=b"Not available in this isolated PPP test."
        response=b"HTTP/1.1 "+status+b"\r\nContent-Type: text/html; charset=utf-8\r\nConnection: close\r\nContent-Length: "+str(len(body)).encode()+b"\r\n\r\n"+body
        # PPP MTU 576: one small complete response, no IP fragmentation.
        assert len(response)<=536
        return response

    def handle(self,packet):
        if len(packet)<20 or packet[9]!=6:
            return []
        self.stats["tcp_packets"]+=1
        if packet[12:20]!=CLIENT+PEER:
            self.stats["wrong_endpoint"]+=1
            return []
        if (not 40<=len(packet)<=576 or packet[0]!=0x45 or
            int.from_bytes(packet[2:4],"big")!=len(packet) or
            packet[6]&0xbf or packet[7] or checksum(packet[:20])):
            self.stats["invalid_ip"]+=1
            return []
        tcp=packet[20:]
        offset=(tcp[12]>>4)*4
        pseudo=CLIENT+PEER+struct.pack("!BBH",0,6,len(tcp))
        if offset<20 or offset>len(tcp) or checksum(pseudo+tcp) or tcp[13]&0x20:
            self.stats["invalid_tcp"]+=1
            return []
        sport,dport,seq,ack=struct.unpack("!HHII",tcp[:12])
        if dport!=PORT or not sport:
            self.stats["wrong_endpoint"]+=1
            return []
        flags=tcp[13]
        payload=tcp[offset:]
        now=time.monotonic()
        for port,state in list(self.connections.items()):
            if now-state.touched>TTL:self.connections.pop(port,None)
        c=self.connections.get(sport)
        if flags&RST:
            self.connections.pop(sport,None)
            return []
        if flags&SYN and not flags&(ACK|FIN):
            if payload:return []
            if c is None or c.syn_seq!=seq:
                if len(self.connections)>=8 and sport not in self.connections:return []
                c=Connection(seq)
                self.connections[sport]=c
                self.stats["syn"]+=1
                print("AZZURRO: native TCP SYN received through 56K PPP",flush=True)
            else:self.stats["retransmissions"]+=1
            c.touched=now
            return [self.reply(sport,c.server_isn,c.client_next,SYN|ACK,options=b"\x02\x04\x02\x18")]
        if c is None or not flags&ACK:
            return []
        c.touched=now
        if c.reply:
            end=plus(c.server_next,len(c.reply)+1)
            if ack==end and not c.reply_acked:
                c.reply_acked=True
                self.stats["response_acks"]+=1
            if flags&FIN and seq==c.client_next:
                c.client_next=plus(c.client_next,1)
                return [self.reply(sport,end,c.client_next,ACK)]
            if payload and not c.reply_acked and ack==c.server_next:
                self.stats["retransmissions"]+=1
                return [self.reply(sport,c.server_next,c.client_next,ACK|PSH|FIN,c.reply)]
            return []
        if ack!=c.server_next:return []
        if seq!=c.client_next:
            self.stats["out_of_order"]+=1
            return [self.reply(sport,c.server_next,c.client_next,ACK)]
        if payload:
            c.request.extend(payload)
            c.client_next=plus(c.client_next,len(payload))
            if len(c.request)>LIMIT:
                del self.connections[sport]
                return [self.reply(sport,c.server_next,c.client_next,RST|ACK)]
            if b"\r\n\r\n" in c.request:
                self.stats["requests"]+=1
                c.reply=self.http(bytes(c.request))
                self.stats["responses"]+=1
                if flags&FIN:c.client_next=plus(c.client_next,1)
                print("AZZURRO: native HTTP request received through PPP; returning local dTinNET page",flush=True)
                return [self.reply(sport,c.server_next,c.client_next,ACK|PSH|FIN,c.reply)]
        if flags&FIN:
            c.client_next=plus(c.client_next,1)
            self.connections.pop(sport,None)
            return [self.reply(sport,c.server_next,c.client_next,ACK|FIN)]
        if payload:
            return [self.reply(sport,c.server_next,c.client_next,ACK)]
        return []

async def prove(web):
    reader=writer=None
    try:
        reader,writer=await asyncio.wait_for(asyncio.open_connection(SERVER_IP,PORT,family=socket.AF_INET),15)
        source=writer.get_extra_info("sockname")
        if not source or source[0]!=CLIENT_IP:
            raise RuntimeError("macOS chose a non-PPP source even for the isolated local peer")
        writer.write(b"GET /proof HTTP/1.1\r\nHost: 192.0.2.1:8080\r\nConnection: close\r\n\r\n")
        await asyncio.wait_for(writer.drain(),5)
        header=await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"),15)
        if not header.startswith(b"HTTP/1.1 200 OK\r\n"):
            raise RuntimeError("Local dTinNET returned an unexpected HTTP response")
        body=await asyncio.wait_for(reader.readexactly(len(web.body)),15)
        if body!=web.body or web.stats["requests"]<1 or web.stats["responses"]<1:
            raise RuntimeError("Local HTTP content or modem-path proof mismatched")
        print("AZZURRO: native HTTP body and per-call proof token verified through actual 56K PPP",flush=True)
    except asyncio.TimeoutError as exc:
        raise RuntimeError("Local native TCP/HTTP proof timed out") from exc
    finally:
        if writer:
            writer.close()
            try:await asyncio.wait_for(writer.wait_closed(),2)
            except (OSError,asyncio.TimeoutError):pass

async def workflow(command,connected,web,session):
    from automatic import Child,finish_cleanup
    from internet_test import current_ppp,get_route
    child=None
    original=get_route("default")
    def unchanged():
        current=get_route("default")
        return (current.get("interface"),current.get("gateway"))==(original.get("interface"),original.get("gateway"))
    if not original.get("interface") or original["interface"].startswith("ppp"):
        raise RuntimeError("Expected an ordinary existing default route")
    try:
        print("Starting isolated Apple PPP (nodefaultroute); no Internet route change.",flush=True)
        child=Child(["/usr/bin/sudo","-n"]+command[1:],session/"pppd.log")
        child.privileged=True
        deadline=time.monotonic()+60
        while True:
            if child.poll() is not None:
                raise RuntimeError("Apple pppd exited; inspect pppd.log")
            if not unchanged():
                raise RuntimeError("Default route changed unexpectedly; stopping isolated PPP")
            if connected.is_set():
                try:interface=current_ppp()
                except RuntimeError:pass
                else:break
            if time.monotonic()>=deadline:raise RuntimeError("Isolated PPP setup timed out")
            await asyncio.sleep(.3)
        if get_route(SERVER_IP).get("interface")!=interface:
            raise RuntimeError("Local peer route is not on the actual PPP interface")
        print("AZZURRO: native",interface,"ready; default route remains",original["interface"],flush=True)
        try:
            from native_inventory import inventory
            available=inventory()
            (session/"native-interfaces.json").write_text(json.dumps(available),encoding="utf-8")
            print("Apple SystemConfiguration interfaces:",available,flush=True)
            print("PPP interface listed by Apple API:",any(i["bsd"]==interface for i in available),flush=True)
        except (OSError,RuntimeError) as exc:
            print("GIALLO: native interface inventory unavailable:",exc,flush=True)
        await prove(web)
        if not unchanged():raise RuntimeError("Default route changed during local proof; stopping")
        print("Open http://192.0.2.1:8080/ for the isolated dTinNET page. Ctrl+C hangs up.",flush=True)
        deadline=time.monotonic()+HOLD_SECONDS
        while time.monotonic()<deadline:
            if child.poll() is not None:raise RuntimeError("Native PPP ended")
            if not unchanged():raise RuntimeError("Default route changed; stopping local proof")
            await asyncio.sleep(1)
    finally:
        if child is not None:await finish_cleanup(child.stop())
        print("Current default route:",get_route("default"),flush=True)
