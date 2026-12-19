"""Offline IPv4 filtering tests, no network."""
import ipaddress
import socket
from gateway import permitted,public_ip
from ppp_peer import CLIENT

target=socket.inet_aton("93.184.216.34")  # fixture, never contacted
dns=socket.inet_aton("8.8.8.8")  # fixture only; never used as an actual resolver
assert public_ip(target)
assert not public_ip("192.168.1.1")
assert not public_ip("224.0.0.1")
def tcp(address,port):
    p=bytearray(40)
    p[0]=0x45;p[3]=40;p[6]=0x40;p[9]=6
    p[12:16]=CLIENT;p[16:20]=address
    p[20:22]=(54321).to_bytes(2,"big");p[22:24]=port.to_bytes(2,"big")
    p[32]=0x50;p[33]=2
    return p
assert permitted(tcp(target,80))
assert permitted(tcp(target,443))
assert permitted(tcp(socket.inet_aton("142.250.1.1"),443))
assert permitted(tcp(target,22))
assert not permitted(tcp(socket.inet_aton("127.0.0.1"),443))
assert not permitted(tcp(socket.inet_aton("192.168.1.1"),443))
assert permitted(tcp(dns,53))
p=tcp(target,443)
p[33]|=0x20
assert not permitted(p)
p=tcp(target,443);p[7]=1
assert not permitted(p)
p=tcp(target,443);p[12:20]=target+CLIENT;p[20:24]=p[22:24]+p[20:22]
assert permitted(p,outgoing=False)
udp=bytearray(28)
udp[:20]=tcp(dns,53)[:20];udp[3]=28;udp[9]=17
udp[20:24]=tcp(dns,53)[20:24];udp[25]=8
assert permitted(udp)
udp[22:24]=(443).to_bytes(2,"big")
assert permitted(udp)
udp[25]=7
assert not permitted(udp)
from ppp_peer import checksum, FrameReader, encode_frame, IPV4, echo_reply
for outgoing in (True,False):
    packet=bytearray(84)
    packet[0]=0x45
    packet[3]=84
    packet[8]=64
    packet[9]=1
    packet[12:20]=CLIENT+target if outgoing else target+CLIENT
    packet[20]=8 if outgoing else 0
    packet[10:12]=checksum(packet[:20]).to_bytes(2,"big")
    packet[22:24]=checksum(packet[20:]).to_bytes(2,"big")
    [(proto,body)]=FrameReader().feed(encode_frame(IPV4,packet))
    assert permitted(body,outgoing=outgoing)
    assert not echo_reply(body)  # no locally fabricated public ping replies
    packet[20]=5
    assert not permitted(packet,outgoing=outgoing)
print("PASS: public TCP, UDP, ping, private address and malformed packet checks")
