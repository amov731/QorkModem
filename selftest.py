"""Test the launcher-independent bridge with an in-memory socket link.
This does NOT exercise D-Modem, a physical line, or any internet service.
"""
import asyncio
import os
import socket
import struct
from qorkmodem import exchange, Mux, validate_56k

class Wire:
    def __init__(self, reader, writer):
        self.reader = reader
        self.writer = writer
    async def write(self, data):
        self.writer.write(data)
        await self.writer.drain()
    async def exact(self,n):
        return await self.reader.readexactly(n)

async def main():
    sa,sb = socket.socketpair()
    ar,aw = await asyncio.open_connection(sock=sa)
    br,bw = await asyncio.open_connection(sock=sb)
    a,b = Wire(ar,aw),Wire(br,bw)
    await exchange(a,b)
    async def echo(reader,writer):
        try:
            while True:
                chunk=await reader.read(2048)
                if not chunk:
                    break
                writer.write(chunk)
                await writer.drain()
        finally:
            writer.close()
    target=await asyncio.start_server(echo,"127.0.0.1",0)
    target_port=target.sockets[0].getsockname()[1]
    async def test_connect(host,port):
        assert host=="127.0.0.1" and port==target_port
        return await asyncio.open_connection(host,port)
    caller=Mux(a)
    answer=Mux(b,answering=True,connect=test_connect)
    tasks=[asyncio.create_task(caller.run()),asyncio.create_task(answer.run())]
    proxy=await asyncio.start_server(caller.socks,"127.0.0.1",0)
    proxy_port=proxy.sockets[0].getsockname()[1]
    async def client(n):
        r,w=await asyncio.open_connection("127.0.0.1",proxy_port)
        try:
            w.write(b"\x05\x01\x00"); await w.drain()
            assert await r.readexactly(2)==b"\x05\x00"
            w.write(b"\x05\x01\x00\x01"+socket.inet_aton("127.0.0.1")+struct.pack("!H",target_port))
            await w.drain()
            assert (await r.readexactly(10))[:2]==b"\x05\x00"
            payload=os.urandom(n)
            w.write(payload); await w.drain()
            w.write_eof()
            assert await r.readexactly(n)==payload
            assert await r.read()==b""
        finally:
            w.close(); await w.wait_closed()
    try:
        await asyncio.wait_for(asyncio.gather(client(24000),client(31000),client(2000)),15)
        await asyncio.sleep(.1)
        assert not caller.streams and not answer.streams
        print("PASS: three concurrent SOCKS connections, 57000 random bytes, half-closes, stream cleanup")
    finally:
        proxy.close(); target.close()
        await proxy.wait_closed(); await target.wait_closed()
        for t in tasks:t.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        aw.close(); bw.close()
        await aw.wait_closed(); await bw.wait_closed()
    print("All bridge tests passed using emulated transport; no real modem transfer tested.")

if __name__=="__main__":
    validate_56k("v90", ["+MCR: V90", "+MRR: 56000,33600", "CONNECT 56000"],
                        ["+MCR: V90", "+MRR: 33600,56000", "CONNECT 33600"])
    validate_56k("v91", ["CONNECT 56000"], ["CONNECT 56000"])
    for protocol, left, right in [
        ("v90", ["CONNECT 1200"], ["CONNECT 1200"]),
        ("v91", ["CONNECT 1200"], ["CONNECT 1200"]),
        ("v91", ["CONNECT 62667"], ["CONNECT 62667"]),
        ("v90", ["+MCR: V22", "CONNECT 56000"], ["CONNECT 56000"]),
        ("v91", ["+MRR: 1200,1200", "CONNECT 56000"], ["CONNECT 56000"]),
    ]:
        try:
            validate_56k(protocol, left, right)
        except RuntimeError:
            pass
        else:
            raise AssertionError("Unrequested or low-speed modem result accepted")
    print("PASS: 56K report validation; rejected 1200, wrong modulation, and wrong line rates")
    asyncio.run(main())
