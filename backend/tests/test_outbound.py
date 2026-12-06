"""Browser sends: ordered, never blocking the caller, bounded."""

import asyncio

from app.ws.voice_gateway import Outbound


class SlowWS:
    def __init__(self, delay_s: float = 0.0) -> None:
        self.sent: list[str | bytes] = []
        self.delay_s = delay_s

    async def send_text(self, s: str) -> None:
        await asyncio.sleep(self.delay_s)
        self.sent.append(s)

    async def send_bytes(self, b: bytes) -> None:
        await asyncio.sleep(self.delay_s)
        self.sent.append(b)


async def test_order_kept_and_final_message_drained() -> None:
    ws = SlowWS(0.001)
    out = Outbound(ws)  # type: ignore[arg-type]
    for i in range(20):
        out.put(f"e{i}" if i % 2 else bytes([i]))
    out.put("session_end")
    await out.aclose()
    assert len(ws.sent) == 21 and ws.sent[-1] == "session_end"
    assert ws.sent[:3] == [bytes([0]), "e1", bytes([2])]


async def test_put_never_blocks_and_overflow_fails_the_session() -> None:
    ws = SlowWS(10.0)  # a client that stopped reading
    out = Outbound(ws, maxsize=5)  # type: ignore[arg-type]
    for i in range(10):
        out.put(f"e{i}")  # returns immediately even though nothing is being sent
    assert out.failed.is_set() and out.overflowed
    await out.aclose(timeout_s=0.05)


async def test_send_error_fails_the_session() -> None:
    class Broken(SlowWS):
        async def send_text(self, s: str) -> None:
            raise RuntimeError("socket closed")

    out = Outbound(Broken())  # type: ignore[arg-type]
    out.put("x")
    await asyncio.wait_for(out.failed.wait(), 1)
    assert not out.overflowed  # a disconnect, not a slow reader
    await out.aclose()
