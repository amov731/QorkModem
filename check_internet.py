"""Check example.com over HTTPS through an emulated modem pair."""
import asyncio
import socket
from qorkmodem import Mux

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
    caller=Mux(a)
    answer=Mux(b,answering=True)
    tasks=[asyncio.create_task(caller.run()),asyncio.create_task(answer.run())]
    proxy=await asyncio.start_server(caller.socks,"127.0.0.1",0)
    proxy_port=proxy.sockets[0].getsockname()[1]
    from qorkmodem import check_web
    try:
        if not await check_web(proxy_port):
            raise SystemExit("HTTPS unverified")
        print("PASS: HTTPS over emulated link")
    finally:
        proxy.close()
        await proxy.wait_closed()
        for t in tasks: t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        aw.close()
        bw.close()

if __name__ == "__main__":
    asyncio.run(main())
