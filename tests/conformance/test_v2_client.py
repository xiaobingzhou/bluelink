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

        # 改名 -> profile
        transport.sent.clear()
        assert await core.set_name("新电脑")
        profile = next(m for m in transport.sent if m.type == MSG.PROFILE)
        assert profile.data["name"] == "新电脑"
        assert core.name == "新电脑"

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
        assert core.active_transfer_count() == 0

        # 本地回显：发送即上屏，状态先 queued 后 sending
        messages.clear()
        statuses.clear()
        transport.sent.clear()
        assert await core.send_text("echo", "dev-B")
        own = messages[-1]
        assert own["src"] == "dev-A" and own["data"]["text"] == "echo", own
        states = [s[2] for s in statuses]
        assert states[:2] == ["queued", "sending"], states
        sent_text = next(m for m in transport.sent if m.type == MSG.TEXT)
        assert sent_text.id == own["id"]

        # 离线排队：send_text 返回 False，仍回显为 queued；连接后补发
        transport.connected = False
        messages.clear()
        statuses.clear()
        transport.sent.clear()
        assert not await core.send_text("queued while offline", "dev-B")
        queued = messages[-1]
        assert [s[2] for s in statuses] == ["queued"], statuses
        transport.connected = True
        await core._flush_queue()
        resent = [m for m in transport.sent if m.type == MSG.TEXT]
        assert resent and resent[0].id == queued["id"], resent
        transport.feed(Message(type=MSG.ACK, src="center", dst="dev-A", data={
            "ref": queued["id"], "state": "accepted", "targets": ["dev-B"], "total": 1}))
        transport.feed(Message(type=MSG.RECEIPT, src="center", dst="dev-A", data={
            "ref": queued["id"], "to": "dev-B", "state": "delivered"}))
        await asyncio.sleep(0.01)
        assert statuses[-1][2] == "delivered", statuses

        # 重试：同一消息 id 再次发出
        transport.connected = False
        assert not await core.send_text("retry me", "dev-B")
        retry_id = messages[-1]["id"]
        transport.connected = True
        transport.sent.clear()
        assert await core.retry_text(retry_id)
        again = [m for m in transport.sent if m.type == MSG.TEXT]
        assert again and again[0].id == retry_id, again

        # 取消发送中的文件：不再发分片，状态 cancelled，并通知对端
        transport.sent.clear()
        transfers.clear()
        big = root / "big.bin"
        big.write_bytes(b"x" * 6000)
        task = asyncio.create_task(core.send_file(big, "dev-B"))
        await asyncio.sleep(0.02)
        offer = next(m for m in transport.sent if m.type == MSG.TRANSFER_OFFER)
        tid = offer.data["transfer_id"]
        assert core.active_transfer_count() == 1
        assert await core.cancel_transfer(tid)
        await asyncio.wait_for(task, timeout=5)
        await asyncio.sleep(0.01)
        cancelled = [j for e, j in transfers if j.get("state") == "cancelled"]
        assert cancelled, transfers
        assert cancelled[-1]["direction"] == "out"
        assert not [m for m in transport.sent if m.type == MSG.TRANSFER_CHUNK]
        assert any(m.type == MSG.TRANSFER_CANCEL for m in transport.sent), transport.sent
        assert core.active_transfer_count() == 0

        # 取消接收中的文件：删除分片，通知对端
        transport.sent.clear()
        transfers.clear()
        tid = new_id("t")
        transport.feed(Message(type=MSG.TRANSFER_OFFER, src="dev-B", dst="dev-A", data={
            "transfer_id": tid, "dst": "dev-A", "name": "stop.bin",
            "mime": "application/octet-stream", "size": 500,
            "sha256": hashlib.sha256(b"y" * 500).hexdigest(),
            "chunk_size": 250, "total": 2,
        }))
        await asyncio.sleep(0.02)
        transport.feed(Message(type=MSG.TRANSFER_CHUNK, src="dev-B", dst="dev-A", data={
            "transfer_id": tid, "index": 0, "data": base64.b64encode(b"y" * 250).decode()}))
        await asyncio.sleep(0.02)
        assert core.active_transfer_count() == 1
        await core.cancel_transfer(tid)
        await asyncio.sleep(0.02)
        assert core.active_transfer_count() == 0
        assert not core._partial_dir(tid).exists()
        assert any(j.get("state") == "cancelled" for e, j in transfers), transfers
        assert any(m.type == MSG.TRANSFER_CANCEL for m in transport.sent), transport.sent

        # 对端取消我正在发送的文件：立即停下
        transport.sent.clear()
        transfers.clear()
        peer_stop = root / "peer-stop.bin"
        peer_stop.write_bytes(b"z" * 6000)
        task = asyncio.create_task(core.send_file(peer_stop, "dev-B"))
        await asyncio.sleep(0.02)
        offer = next(m for m in transport.sent if m.type == MSG.TRANSFER_OFFER)
        transport.feed(Message(type=MSG.TRANSFER_CANCEL, src="dev-B", dst="dev-A", data={
            "transfer_id": offer.data["transfer_id"]}))
        await asyncio.wait_for(task, timeout=2)
        cancelled = [j for e, j in transfers if j.get("state") == "cancelled"]
        assert cancelled and cancelled[-1]["direction"] == "out", transfers
        assert core.active_transfer_count() == 0

        print("PASS v2 client: hello/roster/文本/回执/文件收发/回显/排队/重试/取消")


if __name__ == "__main__":
    asyncio.run(scenario())
    print("v2 client conformance 全部通过")
