"""协议一致性场景集（传输无关）。

同一套场景用 fake transport 跑服务端 Dispatcher 和客户端 ClientCore，
Win/Linux/PWA/GUI 四端共用这份基线；协议变更只会在这里体现一次。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "shared"))
sys.path.insert(0, str(REPO / "server" / "shared"))
sys.path.insert(0, str(REPO / "client"))

from dispatcher import Dispatcher  # noqa: E402
from message import Message  # noqa: E402
from outbox import Outbox  # noqa: E402
from protocol import MSG as MSG_DICT  # noqa: E402
from types import SimpleNamespace

MSG = SimpleNamespace(**MSG_DICT)

from core import ClientCore  # noqa: E402


class FakeServerTransport:
    def __init__(self):
        self.sent: list[Message] = []
        self.dev_names: dict[str, str] = {}
        self.connections: set[str] = set()

    def log(self, text): pass

    def set_dev(self, conn_id, dev_id): self.dev_names[conn_id] = dev_id

    def dev_ids(self): return dict(self.dev_names)

    def conns_for_dev(self, dev_id):
        return [c for c, d in self.dev_names.items() if d == dev_id]

    def connected(self, conn_id): return conn_id in self.connections

    def client_snapshot(self): return []

    async def broadcast(self, msg, dst=None, exclude=None):
        self.sent.append(msg)


class FakeTransport:
    def __init__(self):
        self.connected = True
        self.frames: list[bytes] = []
        self.callback = None

    def on_frame(self, cb): self.callback = cb

    async def connect(self, target): self.connected = True

    async def disconnect(self): self.connected = False

    async def write(self, frame): self.frames.append(frame)

    def deliver(self, msg: Message):
        from frame import encode
        for frame in encode(msg.to_json(), 1, 240):
            self.callback(frame)


def test_server_hello_text_blob_outbox():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        transport = FakeServerTransport()
        transport.connections.add("conn-A")
        saved: list[str] = []
        ob = Outbox(root / "outbox")
        ob.load()
        dispatcher = Dispatcher(transport, ob, lambda t: saved.append(t.name) or t.name)

        async def scenario():
            hello = Message(type=MSG.HELLO, id="h1", src="dev-A", data={"dev_id": "dev-A"})
            await dispatcher.handle("conn-A", hello.to_json())
            ack = next(m for m in transport.sent if m.type == MSG.HELLO_ACK)
            assert ack.dst == "dev-A", ack

            transport.sent.clear()
            await dispatcher.handle("conn-A", Message(
                type=MSG.TEXT, id="t1", src="dev-A", data={"text": "hello"}).to_json())
            assert transport.sent[0].type == MSG.TEXT

            payload = b"file content" * 4
            sha = hashlib.sha256(payload).hexdigest()
            chunks = [payload[i:i+8] for i in range(0, len(payload), 8)]
            await dispatcher.handle("conn-A", Message(type=MSG.BLOB_BEGIN, id="b1", src="dev-A", data={
                "blob_id": "b1", "kind": "file", "name": "a.txt", "size": len(payload),
                "chunk_count": len(chunks), "sha256": sha}).to_json())
            for i, chunk in enumerate(chunks):
                await dispatcher.handle("conn-A", Message(type=MSG.BLOB_PART, id=f"p{i}", src="dev-A", data={
                    "blob_id": "b1", "index": i, "data": base64.b64encode(chunk).decode()}).to_json())
            assert saved == ["a.txt"], saved

            entry = ob.add("out.txt", "text/plain", b"outbox data")
            transport.sent.clear()
            await dispatcher.deliver_blob(entry["blob_id"], "conn-A", "dev-A")
            assert transport.sent[0].type == MSG.BLOB_BEGIN
            assert transport.sent[0].dst == "dev-A"
            assert transport.sent[-1].type == MSG.BLOB_DONE
            assert "dev-A" in ob.get(entry["blob_id"])["delivered"]

        asyncio.run(scenario())
        print("PASS dispatcher: HELLO/文本/blob落盘/outbox定向")


def test_client_filter_and_merge():
    logs, messages, files = [], [], []
    transport = FakeTransport()
    core = ClientCore(transport, "dev-A", Path("."),
                      lambda m: messages.append(m),
                      logs.append,
                      lambda s: None,
                      lambda f: files.append(f))

    transport.deliver(Message(type=MSG.TEXT, id="x1", src="dev-B", dst="*", data={"text": "broadcast"}))
    assert any(m.get("data", {}).get("text") == "broadcast" for m in messages)

    transport.deliver(Message(type=MSG.TEXT, id="x2", src="dev-B", dst="dev-A", data={"text": "direct"}))
    assert any(m.get("data", {}).get("text") == "direct" for m in messages)

    transport.deliver(Message(type=MSG.TEXT, id="x3", src="dev-A", dst="*", data={"text": "echo"}))
    assert not any(m.get("data", {}).get("text") == "echo" for m in messages)

    transport.deliver(Message(type=MSG.TEXT, id="x4", src="dev-C", dst="dev-B", data={"text": "other"}))
    assert not any(m.get("data", {}).get("text") == "other" for m in messages)

    print("PASS client: 广播合并 / 定向隔离 / 回环丢弃")


if __name__ == "__main__":
    test_server_hello_text_blob_outbox()
    test_client_filter_and_merge()
    print("协议一致性场景全部通过")
