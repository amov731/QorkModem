import asyncio
from unittest.mock import patch, Mock, AsyncMock
import automatic, native_trial, web_route

async def check():
    assert native_trial.TRIAL is None and web_route.TRIAL_SECONDS is None
    worker = Mock()
    worker.wait = AsyncMock(return_value=0)
    worker.stop = AsyncMock()
    worker.poll.return_value = 0
    with patch.object(automatic, "Child", return_value=worker):
        await automatic.managed_workflow(["sudo","pppd","tty"],Mock(),None)
    worker.wait.assert_awaited_once_with(None)
    worker.stop.assert_awaited_once()
    worker.poll.return_value = None
    worker.wait = AsyncMock(side_effect=asyncio.CancelledError)
    with patch.object(automatic,"Child",return_value=worker), \
         patch.object(automatic.sys.stdin,"isatty",return_value=True), \
         patch.object(automatic.subprocess,"run",return_value=Mock(returncode=1)) as run:
        try:
            await automatic.managed_workflow(["sudo","pppd","tty"],Mock(),None)
        except asyncio.CancelledError:
            pass
        assert run.call_count==2 and worker.stop.await_count==2
asyncio.run(check())
print("PASS: unlimited managed waits, cancellation and expired authorization cleanup")
