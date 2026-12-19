import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
import native_trial as n

async def check(address):
    route = {"interface":"ppp0","gateway":n.PEER}
    reader = AsyncMock()
    reader.readline.return_value = b"HTTP/1.1 200 OK\r\n"
    def writer(ip):
        w = Mock(drain=AsyncMock(), wait_closed=AsyncMock())
        w.get_extra_info.return_value=(ip,1234)
        return w
    bound, ordinary = writer(n.LOCAL), writer(address)
    connect = AsyncMock(side_effect=[(reader,bound),(None,ordinary)])
    with patch.object(n,"get_route",return_value=route), patch.object(n,"route",return_value=route), \
         patch.object(n,"status",return_value={"sent":1,"received":1}), patch.object(asyncio,"open_connection",connect):
        try:
            await n.prove_native(Path("missing-status.json"),"203.0.113.1","ppp0",Mock())
        except RuntimeError as exc:
            assert address != n.LOCAL and "ordinary apps" in str(exc), exc
        else:
            assert address == n.LOCAL
        assert connect.await_args_list[0].kwargs["local_addr"] == (n.LOCAL,0)
        assert "local_addr" not in connect.await_args_list[1].kwargs
        bound.close.assert_called_once()
        ordinary.close.assert_called_once()

asyncio.run(check(n.LOCAL))
asyncio.run(check("192.168.1.10"))
print("PASS: PPP source and ordinary app routing")
