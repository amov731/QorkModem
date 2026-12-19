import os
import struct
from ppp_peer import (
    FrameReader, Peer, cp, encode_frame, fcs16, checksum, echo_reply,
    LCP, IPCP, IPV4, CLIENT, PEER
)

# RFC 1662 reflected CRC-16 check value for a standard test string.
assert fcs16(b"123456789") ^ 0xffff == 0x906e
data = bytes(range(256)) + os.urandom(1000)
wire = encode_frame(IPV4, data)
r = FrameReader()
decoded = []
for i in range(0, len(wire), 17):
    decoded.extend(r.feed(wire[i:i+17]))
assert decoded == [(IPV4, data)]
broken = bytearray(wire)
broken[-3] ^= 0x40
assert not list(FrameReader().feed(bytes(broken)))
assert not list(FrameReader().feed(b"CONNECT 56000\r\n"))

p = Peer()
# Reject PFC and ACFC, then acknowledge an uncompressed LCP request.
assert p.handle(LCP, cp(1, 3, b"\x07\x02\x08\x02")) == [(LCP, cp(4, 3, b"\x07\x02\x08\x02"))]
opts = b"\x01\x04\x02\x40" + b"\x05\x06abcd"
assert p.handle(LCP, cp(1, 4, opts)) == [(LCP, cp(2, 4, opts))]
ident, ours = p.requests[LCP]
assert p.handle(LCP, cp(2, ident, ours)) == [p.request(IPCP)]
assert p.open(LCP)
assert p.handle(IPCP, cp(1, 5, b"\x03\x06" + b"\x00"*4)) == [(IPCP, cp(3, 5, b"\x03\x06"+CLIENT))]
assert p.handle(IPCP, cp(1, 6, b"\x03\x06"+CLIENT)) == [(IPCP, cp(2, 6, b"\x03\x06"+CLIENT))]
ident, ours = p.requests[IPCP]
assert p.handle(IPCP, cp(2, ident, ours)) == []
assert p.link_up

icmp = bytearray(b"\x08\x00\x00\x00\x01\x02\x03\x04hello")
icmp[2:4] = struct.pack("!H", checksum(bytes(icmp)))
header = bytearray(struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20+len(icmp), 0, 0, 64, 1, 0, CLIENT, PEER))
header[10:12] = struct.pack("!H", checksum(bytes(header)))
packet = bytes(header+icmp)
[(proto, reply)] = p.handle(IPV4, packet)
assert proto == IPV4 and reply[12:20] == PEER+CLIENT and reply[20] == 0
assert checksum(reply[:20]) == checksum(reply[20:]) == 0
assert echo_reply(reply) is None
assert p.handle(LCP, cp(5, 7)) == [(LCP, cp(6, 7))]
assert p.finished
print("PASS: PPP framing/FCS, escaped binary round trip, rejection of damaged frames, LCP/IPCP, isolated IPv4 echo and termination.")
