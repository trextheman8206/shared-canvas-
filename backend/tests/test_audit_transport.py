import asyncio
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock

from app.hub import Hub


def test_frontend_waits_for_chat_acceptance():
    root = Path(__file__).resolve().parents[2]
    done = subprocess.run(['node', str(Path(__file__).parent/'js/transport_harness.js'), str(root/'frontend/src/ws.js')], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stdout + done.stderr


def test_chat_receipts_do_not_submit_a_retry_twice(monkeypatch):
    from app import main
    submit, send = AsyncMock(), AsyncMock()
    monkeypatch.setattr(main, 'handle_chat_text', submit)
    monkeypatch.setattr(main.hub, 'send', send)
    async def run():
        message={'type':'chat','text':'hello','message_id':'audit-retry'}
        await main.handle('first', message)
        await main.handle('reconnected', message)
        assert submit.await_count == 1
        assert send.call_args.args[1] == {'type':'chat_ack','message_id':'audit-retry','ok':True}
    asyncio.run(run())


def test_slow_client_is_removed_within_a_bounded_send_deadline(monkeypatch):
    import app.hub as module
    monkeypatch.setattr(module, 'SEND_TIMEOUT', .02, raising=False)
    class Socket:
        def __init__(self, slow=False): self.slow, self.sent = slow, []
        async def accept(self): pass
        async def send_text(self, text):
            if self.slow: await asyncio.Event().wait()
            self.sent.append(text)
    async def run():
        hub=Hub()
        slow, fast=Socket(True), Socket()
        cid=await hub.connect(slow)
        await hub.connect(fast)
        await asyncio.wait_for(hub.broadcast({'type':'chat','text':'hello'}),.5)
        assert fast.sent and cid not in hub._clients
    asyncio.run(run())
