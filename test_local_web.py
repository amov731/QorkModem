"""Offline tests of the isolated native web responder and workflow."""
import asyncio
import socket
import struct
import tempfile
from pathlib import Path
from unittest.mock import patch
import local_web as w
from ppp_peer import FrameReader,IPV4,encode_frame,CLIENT,PEER,checksum
import automatic
import internet_test

def unpack(packet):
    assert checksum(packet[:20])==0
    tcp=packet[20:]
    assert checksum(packet[12:20]+struct.pack("!BBH",0,6,len(tcp))+tcp)==0
    sport,dport,seq,ack=struct.unpack("!HHII",tcp[:12])
    return sport,dport,seq,ack,tcp[13],tcp[(tcp[12]>>4)*4:]

def frame_path(server,p):
    reader=FrameReader()
    responses=[]
    wire=encode_frame(IPV4,p)
    for i in range(0,len(wire),11):
        for proto,data in reader.feed(wire[i:i+11]):
            assert proto==IPV4
            responses.extend(server.handle(data))
    assert reader.stats["valid_frames"]==1 and not reader.stats["bad_fcs"]
    return responses

def handshake():
    web=w.LocalWeb()
    port=49152
    port2=49153
    seq=0xfffffffe # exercise wraparound
    def tx(seq,ack,flags,payload=b"",dest=PEER,dport=w.PORT,source=CLIENT,sport=port):
        return w.segment(source,dest,sport,dport,seq,ack,flags,payload)
    assert not frame_path(web,tx(seq,0,w.SYN,dest=socket.inet_aton("93.184.216.34")))
    assert not frame_path(web,tx(seq,0,w.SYN,dport=443))
    assert not frame_path(web,tx(seq,0,w.SYN,source=socket.inet_aton("192.168.1.130")))
    damaged=bytearray(tx(seq,0,w.SYN));damaged[-1]^=1
    assert not frame_path(web,bytes(damaged))
    assert web.stats["wrong_endpoint"]==3 and web.stats["invalid_tcp"]==1
    [synack]=frame_path(web,tx(seq,0,w.SYN))
    [repeat]=frame_path(web,tx(seq,0,w.SYN))
    _,_,server_seq,client_next,flags,_=unpack(synack)
    assert unpack(repeat)[2:5]==unpack(synack)[2:5]
    assert client_next==w.plus(seq,1) and flags==(w.SYN|w.ACK)
    ack=w.plus(server_seq,1)
    assert not frame_path(web,tx(client_next,ack,w.ACK))
    first=b"GET /proof HTTP/1.1\r\nHost: 192.0.2.1:8080\r\n"
    [part]=frame_path(web,tx(client_next,ack,w.ACK|w.PSH,first))
    nxt=w.plus(client_next,len(first))
    assert unpack(part)[3:5]==(nxt,w.ACK)
    [out_of_order]=frame_path(web,tx(w.plus(nxt,3),ack,w.ACK|w.PSH,b"\r\n"))
    assert unpack(out_of_order)[3]==nxt
    [response]=frame_path(web,tx(nxt,ack,w.ACK|w.PSH,b"\r\n"))
    _,_,sseq,cack,rflags,body=unpack(response)
    assert sseq==ack and cack==w.plus(nxt,2)
    assert rflags==(w.ACK|w.PSH|w.FIN)
    assert body.startswith(b"HTTP/1.1 200 OK") and body.endswith(web.body)
    assert len(response)<=576
    [retransmit]=frame_path(web,tx(nxt,ack,w.ACK|w.PSH,b"\r\n"))
    assert unpack(retransmit)==unpack(response)
    finalack=w.plus(sseq,len(body)+1)
    assert not frame_path(web,tx(cack,finalack,w.ACK))
    assert web.stats["response_acks"]==1
    [finack]=frame_path(web,tx(cack,finalack,w.ACK|w.FIN))
    assert unpack(finack)[3]==w.plus(cack,1)
    assert web.stats["syn"]==1 and web.stats["requests"]==1 and web.stats["responses"]==1
    assert web.stats["out_of_order"]==1 and web.stats["retransmissions"]==2
    # Only fixed content; arbitrary paths do not proxy.
    assert web.http(b"GET /https://example.com HTTP/1.1\r\n\r\n").startswith(b"HTTP/1.1 404")
    print("PASS: correct IP and TCP checksums, PPP frame roundtrip, SYN retransmit, fragmented HTTP request, sequence wrap, response token, ACK/FIN, wrong endpoint and corrupt-packet rejection")

async def workflow(fail=False):
    history=[]
    route={"default":{"interface":"en0","gateway":"192.168.1.1"},
        w.SERVER_IP:{"interface":"ppp0"}}
    class Child:
        def __init__(self,args,log):
            assert args[:3]==["/usr/bin/sudo","-n","/usr/sbin/pppd"]
            assert "nodefaultroute" in args and "defaultroute" not in args
            history.append("started")
        def poll(self):return None
        async def stop(self):history.append("stopped")
    async def proof(web):
        history.append("proof")
        if fail:raise RuntimeError("test failure")
    connected=asyncio.Event();connected.set()
    cmd=["/usr/bin/sudo","/usr/sbin/pppd","/dev/ttys-test","nodefaultroute"]
    with tempfile.TemporaryDirectory() as d,patch.object(automatic,"Child",Child),patch.object(internet_test,"get_route",side_effect=lambda key:route[key]),patch.object(internet_test,"current_ppp",return_value="ppp0"),patch.object(w,"prove",proof),patch.object(w,"HOLD_SECONDS",0):
        try:await w.workflow(cmd,connected,w.LocalWeb(),Path(d))
        except RuntimeError:assert fail
        else:assert not fail
    assert history==["started","proof","stopped"]
    print("PASS: isolated native PPP child cleanup", "on failure" if fail else "on success")

async def main():
    handshake()
    await workflow()
    await workflow(True)

if __name__=="__main__":asyncio.run(main())
