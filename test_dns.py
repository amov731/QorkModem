import socket
from unittest.mock import patch
from resolver import session_dns, check_lookup
from ppp_peer import Peer, cp, IPCP, CLIENT
from gateway import permitted

dns=session_dns()
assert dns==(socket.inet_aton("8.8.8.8"),)
p=Peer(True,dns)
addr=b"\x03\x06"+CLIENT
ask=b"\x81\x06"+bytes(4)
second=b"\x83\x06"+bytes(4)
offer=b"\x81\x06"+dns[0]
assert p.handle(IPCP,cp(1,1,addr+ask+second))==[(IPCP,cp(4,1,second))]
assert p.handle(IPCP,cp(1,2,addr+ask))==[(IPCP,cp(3,2,offer))]
assert p.handle(IPCP,cp(1,3,addr+offer))==[(IPCP,cp(2,3,addr+offer))]
assert Peer().handle(IPCP,cp(1,1,addr+ask))==[(IPCP,cp(4,1,ask))]
for proto,size in ((6,40),(17,28)):
    for outgoing in (True,False):
        packet=bytearray(size)
        packet[0]=0x45
        packet[3]=size
        packet[9]=proto
        packet[12:20]=CLIENT+dns[0] if outgoing else dns[0]+CLIENT
        packet[23 if outgoing else 21]=53
        if proto==17:packet[25]=8
        else:packet[32]=0x50
        assert permitted(bytes(packet),outgoing=outgoing)
for direct,system in [(True,True),(True,False),(False,True),(False,False)]:
    with patch("resolver.subprocess.check_output",side_effect=[
            "142.250.1.1" if direct else "", "ip_address: 142.250.1.1" if system else ""]) as call:
        assert check_lookup()==(direct and system)
        argv=call.call_args_list[0][0][0]
        assert "@8.8.8.8" in argv and "www.google.com" in argv and "192.0.2.2" in argv
print("PASS: DNS selection, IPCP, UDP/TCP filters and separate lookup reporting")

from ppp_peer import LCP, FrameReader, IPV4, encode_frame
from resolver import require_dns
assert p.requests[LCP][1][:4]==bytes.fromhex("010405dc")
assert Peer().requests[LCP][1][:4]==bytes.fromhex("01040240")
for length in (576,577,1260,1500,1501):
    body=bytearray(length)
    body[0]=0x45
    body[2:4]=length.to_bytes(2,"big")
    body[9]=17
    body[12:20]=dns[0]+CLIENT
    body[20:24]=bytes.fromhex("0035abcd")
    body[24:26]=(length-20).to_bytes(2,"big")
    frame=list(FrameReader().feed(encode_frame(IPV4,bytes(body))))
    assert frame==[(IPV4,bytes(body))]
    assert permitted(frame[0][1],outgoing=False)==(length<=1500)
with patch("resolver.time.sleep"):
    with patch("resolver.check_lookup",side_effect=[False,True]):
        require_dns()
    with patch("resolver.check_lookup",return_value=False):
        try:require_dns()
        except RuntimeError:pass
        else:raise AssertionError("DNS failure ignored")
print("PASS: large DNS responses across PPP, retry and failure gate")
