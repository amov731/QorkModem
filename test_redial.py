import asyncio
from types import SimpleNamespace
from unittest.mock import patch
import qorkmodem as q

async def test():
    failure = q.NegotiationError("NO CARRIER")
    for outcomes, expected in [([failure, None], None), ([failure]*3, failure),
                               ([RuntimeError("PPP")], RuntimeError)]:
        with patch.object(q, "run", side_effect=outcomes) as dial, \
             patch("lifecycle.check_previous") as check, patch("asyncio.sleep"):
            try:
                await q.controlled_run(SimpleNamespace(engine="mock"))
            except RuntimeError as exc:
                assert exc is outcomes[-1]
            else:
                assert expected is None
            assert dial.call_count == len(outcomes)
            assert check.call_count == len(outcomes)-1

if __name__ == "__main__":
    asyncio.run(test())
