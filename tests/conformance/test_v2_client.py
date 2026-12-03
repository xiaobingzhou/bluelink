"""v2 客户端 core conformance（fake transport，无蓝牙）。"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "shared"))
sys.path.insert(0, str(REPO / "server" / "shared"))
sys.path.insert(0, str(REPO / "client"))

from core import ClientCore  # noqa: E402
from frame import UplinkAssembler, encode as frame_encode  # noqa: E402
from models import Message, new_id  # noqa: E402
from protocol import MSG as MSG_DICT, PROTOCOL_VERSION  # noqa: E402
from types import SimpleNamespace

MSG = SimpleNamespace(**MSG_DICT)


class FakeTransport:
    def __init__(self):
        self.connected = True
        self.callback = None
        self.sent: list[Message] = []
        self.msg_id = 0
        self.assembler = UplinkAssembler(
            lambda cid, raw: self.sent.append(Message.from_json(raw))
        )

    def on_frame(self, cb):
        self.callback = cb

    async def connect(self, target):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def write(self, frame):
        self.assembler.feed("conn", frame)

    def feed(self, msg: Message):
        self.msg_id = (self.msg_id + 1) & 0xFFFF or 1
        for frame in frame_encode(msg.to_json(), self.msg_id, 240):
            self.callback(frame)


async def scenario():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        transport = FakeTransport()
        messages, logs, files, statuses, rosters, transfers = [], [], [], [], [], []
        core = ClientCore(
            transport, "dev-A", "电脑A", root / "inbox",
            messages.append, logs.append, lambda s: None, files.append,
            lambda *a: statuses.append(a), lambda r: rosters.append(r),
            lambda e, j: transfers.append((e, j)),
        )
        await core._connect("fake")
        await asyncio.sleep(0.01)
        hello = next(m for m in transport.sent if m.type == MSG.HELLO)
        assert hello.data["client_id"] == "dev-A", hello
        assert hello.data["name"] == "电脑A", hello

        transport.feed(Message(type=MSG.HELLO_ACK, src="center", dst="dev-A",
                               data={"auth": "ok", "server_name": "服务端"}))
        transport.feed(Message(type=MSG.ROSTER, src="center", dst="*", data={"peers": [
            {"client_id": "dev-A", "name": "电脑A", "online": True},
            {"client_id": "dev-B", "name": "手机B", "online": True},
        ]}))
        await asyncio.sleep(0.01)
        assert rosters and len(rosters[0]) == 2, rosters

        # 收文本 -> on_message + receipt
        transport.sent.clear()
        txt = Message(type=MSG.TEXT, id="t1", src="dev-B", dst="*", seq=7, data={"text": "hi"})
        transport.feed(txt)
        await asyncio.sleep(0.01)
        assert any(m.get("data", {}).get("text") == "hi" for m in messages), messages
        receipt = [m for m in transport.sent if m.type == MSG.RECEIPT]
        assert receipt and receipt[0].data["ref"] == "t1", receipt

        # 发文本 -> ack + receipt -> 状态更新
        statuses.clear()
        assert await core.send_text("yo", "dev-B")
        await asyncio.sleep(0.01)
        out = next(m for m in transport.sent if m.type == MSG.TEXT)
        transport.feed(Message(type=MSG.ACK, src="center", dst="dev-A", data={
            "ref": out.id, "state": "accepted", "targets": ["dev-B"], "total": 1}))
        transport.feed(Message(type=MSG.RECEIPT, src="center", dst="dev-A", data={
            "ref": out.id, "to": "dev-B", "state": "delivered"}))
        await asyncio.sleep(0.01)
        assert any(s[2] == "delivered" for s in statuses), statuses

        # 收文件 -> accept/chunk/done -> 落盘 + done ok
        payload = b"client receive " * 40
        sha = hashlib.sha256(payload).hexdigest()
        parts = [payload[i:i + 225] for i in range(0, len(payload), 225)]
        tid = new_id("t")
        transport.sent.clear()
        transport.feed(Message(type=MSG.TRANSFER_OFFER, src="dev-B", dst="dev-A", data={
            "transfer_id": tid, "dst": "dev-A", "name": "in.bin",
            "mime": "application/octet-stream", "size": len(payload),
            "sha256": sha, "chunk_size": 225, "total": len(parts),
        }))
        await asyncio.sleep(0.01)
        assert any(m.type == MSG.TRANSFER_ACCEPT for m in transport.sent), transport.sent
        for i, part in enumerate(parts):
            transport.feed(Message(type=MSG.TRANSFER_CHUNK, src="dev-B", dst="dev-A", data={
                "transfer_id": tid, "index": i, "data": base64.b64encode(part).decode(),
            }))
        await asyncio.sleep(0.01)
        transport.feed(Message(type=MSG.TRANSFER_DONE, src="dev-B", dst="dev-A", data={
            "transfer_id": tid}))
        await asyncio.sleep(0.05)
        saved = root / "inbox" / "in.bin"
        assert saved.read_bytes() == payload, "客户端未落盘"
        done = [m for m in transport.sent if m.type == MSG.TRANSFER_DONE and "ok" in m.data]
        assert done and done[0].data["ok"], done

        # 发文件 -> offer/accept/chunks/done -> done ok
        src = root / "out.bin"
        src.write_bytes(b"client send " * 50)
        transport.sent.clear()
        task = asyncio.create_task(core.send_file(src, "dev-B"))
        await asyncio.sleep(0.02)
        offer = next(m for m in transport.sent if m.type == MSG.TRANSFER_OFFER)
        transport.feed(Message(type=MSG.TRANSFER_ACCEPT, src="center", dst="dev-A", data={
            "transfer_id": offer.data["transfer_id"], "have": []}))
        await asyncio.sleep(0.05)
        chunks = [m for m in transport.sent if m.type == MSG.TRANSFER_CHUNK]
        assert chunks, "没有发出分片"
        transport.feed(Message(type=MSG.TRANSFER_DONE, src="center", dst="dev-A", data={
            "transfer_id": offer.data["transfer_id"], "ok": True}))
        await asyncio.wait_for(task, timeout=5)
        print("PASS v2 client: hello/roster/文本/回执/文件收发")


if __name__ == "__main__":
    asyncio.run(scenario())
    print("v2 client conformance 全部通过")
