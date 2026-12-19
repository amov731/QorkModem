"""Offline integration tests; no external traffic, no network configuration."""
import asyncio
import json
import socket
import tempfile
from pathlib import Path
from ppp_peer import FrameReader, IPV4, CLIENT, encode_frame
from gateway import InternetGateway
import native_trial
from automatic import supervise

TARGET=socket.inet_aton("93.184.216.34")
PRIVATE=socket.inet_aton("192.168.1.1")

def tcp(addr=TARGET, port=80, source=CLIENT):
    p=bytearray(40)
    p[0]=0x45;p[3]=40;p[6]=0x40;p[9]=6
    p[12:16]=source;p[16:20]=addr
    p[20:22]=(54321).to_bytes(2,"big");p[22:24]=port.to_bytes(2,"big")
    p[32]=0x50;p[33]=2
    return bytes(p)

async def integration():
    with tempfile.TemporaryDirectory() as d:
        gw=InternetGateway(Path(d))
        gw.socket,helper=socket.socketpair(socket.AF_UNIX,socket.SOCK_DGRAM)
        gw.socket.setblocking(False);helper.setblocking(False)
        gw.ready=True
        reader=FrameReader()
        gw.ppp=reader.stats
        publisher=asyncio.create_task(gw.publish_status())
        try:
            frames=[tcp(PRIVATE)]*9+[tcp(source=PRIVATE),tcp(port=22),tcp()]
            wire=b"".join(encode_frame(IPV4,p) for p in frames)
            damaged=bytearray(encode_frame(IPV4,tcp()))
            damaged[-3]^=0x40
            wire+=damaged
            for i in range(0,len(wire),19):
                for proto,packet in reader.feed(wire[i:i+19]):
                    assert proto==IPV4
                    gw.send(packet)
            assert helper.recv(576)==tcp(port=22)
            assert helper.recv(576)==tcp()
            try:helper.recv(576)
            except BlockingIOError:pass
            else:raise AssertionError("Blocked packet forwarded")
            # Return a synthetic valid IPv4 reply over the inherited channel.
            reply=bytearray(tcp())
            reply[12:20]=TARGET+CLIENT
            reply[20:24]=reply[22:24]+reply[20:22]
            helper.send(bytes(reply))
            assert await asyncio.wait_for(gw.receive(),1)==bytes(reply)
            await asyncio.sleep(.55)
            data=json.loads(gw.status_path.read_text())
            assert data["seen"]==12 and data["sent"]==2 and data["rejected"]==10, data
            assert data["received"]==1
            assert data["reject_reasons"]=={"non-public destination":9,
                "unexpected PPP endpoint address":1}
            assert data["ppp"]["ipv4_frames"]==12 and data["ppp"]["bad_fcs"]==1,data
            assert data["ppp"]["wire_bytes"]==len(wire)
        finally:
            publisher.cancel()
            await asyncio.gather(publisher,return_exceptions=True)
            helper.close()
            gw.close()
            final=json.loads(gw.status_path.read_text())
            assert not final["online"] and final["seen"]==12

async def termination():
    async def link():await asyncio.sleep(.01)
    async def work():
        await asyncio.sleep(.04)
        raise RuntimeError("original failure")
    try:await supervise(link(),work())
    except RuntimeError as e:assert str(e)=="original failure",str(e)
    else:raise AssertionError("Original failure lost")
    async def success():await asyncio.sleep(.03)
    await supervise(link(),success())

async def main():
    assert native_trial.matches({"interface":"ppp0","flags":"<UP,DONE,CLONING,STATIC,GLOBAL>"},"ppp0",native_trial.PEER)
    assert not native_trial.matches({"interface":"ppp0","flags":"<UP,GLOBAL,GATEWAY>"},"ppp0",native_trial.PEER)
    assert not native_trial.matches({"interface":"en0","flags":"<UP,GLOBAL>"},"en0",native_trial.PEER)
    await integration()
    await termination()
    print("PASS: real local datagram channel, 10 rejected packets counted, valid packet and reply, corrupt FCS, live/final status, direct PPP route match and original worker error retained.")

if __name__=="__main__":asyncio.run(main())
