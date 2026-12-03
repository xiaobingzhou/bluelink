"""v2 服务端中枢 conformance（fake transport，无蓝牙）。

覆盖：身份/名册、文本广播与定向、回执、离线回放、历史、认证、版本、文件作业。
"""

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

from hub import Hub  # noqa: E402
from models import Message, new_id  # noqa: E402
from protocol import (  # noqa: E402
    AUTH_OK, AUTH_DENIED, AUTH_PAIR_REQUIRED, ERR, MSG, PROTOCOL_VERSION,
)
from types import SimpleNamespace

MSG = SimpleNamespace(**MSG)
ERR = SimpleNamespace(**ERR)


class FakeTransport:
    def __init__(self):
        self.conns: dict[str, str] = {}
        self.online: set[str] = set()
        self.sent: list[tuple[str, Message]] = []

    async def send(self, msg, to):
        self.sent.append((to, msg))

    def set_conn(self, conn_id, client_id):
        self.conns[conn_id] = client_id
        self.online.add(client_id)

    def conns_for(self, client_id):
        return [c for c, x in self.conns.items() if x == client_id]

    def connected(self, client_id):
        return client_id in self.online

    def log(self, text):
        pass

    def clear(self):
        self.sent.clear()

    def to(self, client_id):
        return [m for cid, m in self.sent if cid == client_id]


def conn(client_id):
    return "conn-" + client_id


async def hello(hub, transport, client_id, name, token=None, ver=PROTOCOL_VERSION):
    transport.clear()
    msg = Message(type=MSG.HELLO, src=client_id, data={
        "app_ver": "test", "client_id": client_id, "name": name,
        "caps": ["text", "file", "presence", "resume", "auth"],
        "token": token or "",
    })
    msg.v = ver
    await hub.handle(conn(client_id), msg.to_json())
    return [m for m in transport.to(client_id) if m.type == MSG.HELLO_ACK]


async def scenario_text():
    with tempfile.TemporaryDirectory() as td:
        transport = FakeTransport()
        hub = Hub(Path(td), transport)

        ack = await hello(hub, transport, "dev-A", "电脑A")
        assert ack and ack[0].data["auth"] == AUTH_OK, ack

        transport.clear()
        await hello(hub, transport, "dev-B", "手机B")
        roster = [m for _, m in transport.sent if m.type == MSG.ROSTER]
        assert roster, "上线后没有 roster"

        # 广播：A -> 所有人；B 收到，A 不收自己的
        transport.clear()
        text = Message(type=MSG.TEXT, id="t1", src="dev-A", dst="*", data={"text": "hello"})
        await hub.handle(conn("dev-A"), text.to_json())
        a = transport.to("dev-A")
        b = transport.to("dev-B")
        assert any(m.type == MSG.ACK for m in a), a
        assert any(m.type == MSG.TEXT for m in b), b
        assert not any(m.type == MSG.TEXT for m in a), a

        # B 回执 -> A 收到 delivered
        transport.clear()
        await hub.handle(conn("dev-B"), Message(
            type=MSG.RECEIPT, src="dev-B", dst="dev-A",
            data={"ref": "t1", "to": "dev-A", "state": "delivered"},
        ).to_json())
        receipts = [m for m in transport.to("dev-A") if m.type == MSG.RECEIPT]
        assert receipts and receipts[0].data["state"] == "delivered", receipts

        # 定向：A -> B，只有 B
        transport.clear()
        await hub.handle(conn("dev-A"), Message(
            type=MSG.TEXT, id="t2", src="dev-A", dst="dev-B", data={"text": "direct"},
        ).to_json())
        assert any(m.data.get("text") == "direct" for m in transport.to("dev-B"))
        assert not any(m.type == MSG.TEXT for m in transport.to("dev-A"))

        # 离线：B 断开，A 发消息，B 重连后回放
        await hub.disconnect(conn("dev-B"))
        transport.clear()
        await hub.handle(conn("dev-A"), Message(
            type=MSG.TEXT, id="t3", src="dev-A", dst="dev-B", data={"text": "offline"},
        ).to_json())
        assert not transport.to("dev-B")
        await hello(hub, transport, "dev-B", "手机B")
        assert any(m.data.get("text") == "offline" for m in transport.to("dev-B"))

        print("PASS v2 text: 身份/名册/广播/定向/回执/离线回放")


async def scenario_auth_version():
    with tempfile.TemporaryDirectory() as td:
        transport = FakeTransport()
        hub = Hub(Path(td), transport, auth_mode="token", token="123456")

        acks = await hello(hub, transport, "dev-A", "A", token="000000")
        assert acks and acks[0].data["auth"] == AUTH_DENIED, acks

        acks = await hello(hub, transport, "dev-A", "A", token=None)
        assert acks and acks[0].data["auth"] == AUTH_PAIR_REQUIRED, acks

        acks = await hello(hub, transport, "dev-A", "A", token="123456")
        assert acks and acks[0].data["auth"] == AUTH_OK, acks

        transport.clear()
        acks = await hello(hub, transport, "dev-A", "A", token="123456", ver=1)
        assert acks == [], "版本不一致不应回 hello_ack"
        errors = [m for _, m in transport.sent if m.type == MSG.ERROR]
        assert errors and errors[0].data["code"] == ERR.PROTOCOL_VERSION, errors

        print("PASS v2 auth/version: 配对码与版本校验")


async def scenario_transfer():
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        transport = FakeTransport()
        hub = Hub(root, transport)
        await hello(hub, transport, "dev-A", "A")
        await hello(hub, transport, "dev-B", "B")

        payload = b"v2 transfer payload " * 30
        sha = hashlib.sha256(payload).hexdigest()
        chunk = 225
        parts = [payload[i:i + chunk] for i in range(0, len(payload), chunk)]
        tid = new_id("t")

        transport.clear()
        await hub.handle(conn("dev-A"), Message(type=MSG.TRANSFER_OFFER, src="dev-A", dst="*", data={
            "transfer_id": tid, "dst": "*", "name": "hello.bin", "mime": "application/octet-stream",
            "size": len(payload), "sha256": sha, "chunk_size": chunk, "total": len(parts),
        }).to_json())
        accepts = [m for m in transport.to("dev-A") if m.type == MSG.TRANSFER_ACCEPT]
        assert accepts, "没有 transfer_accept"

        for i, part in enumerate(parts):
            await hub.handle(conn("dev-A"), Message(type=MSG.TRANSFER_CHUNK, src="dev-A", data={
                "transfer_id": tid, "index": i, "data": base64.b64encode(part).decode(),
            }).to_json())
        transport.clear()
        await hub.handle(conn("dev-A"), Message(type=MSG.TRANSFER_DONE, src="dev-A", data={
            "transfer_id": tid,
        }).to_json())
        done = [m for m in transport.to("dev-A") if m.type == MSG.TRANSFER_DONE]
        assert done and done[0].data.get("ok"), done
        assert (root / "inbox" / "hello.bin").read_bytes() == payload

        offers = [m for m in transport.to("dev-B") if m.type == MSG.TRANSFER_OFFER]
        assert offers, "服务端没有向 B 发起文件作业"

        # 模拟 B 接收
        bdir = root / "client-B" / ".partial" / tid
        bdir.mkdir(parents=True)
        received: dict[int, bytes] = {}
        await hub.handle(conn("dev-B"), Message(type=MSG.TRANSFER_ACCEPT, src="dev-B", data={
            "transfer_id": tid, "have": [],
        }).to_json())
        await asyncio.sleep(0.02)
        for m in transport.to("dev-B"):
            if m.type == MSG.TRANSFER_CHUNK and m.data.get("transfer_id") == tid:
                received[int(m.data["index"])] = base64.b64decode(m.data["data"])
        assert len(received) == len(parts), (len(received), len(parts))
        assert b"".join(received[i] for i in range(len(parts))) == payload
        await hub.handle(conn("dev-B"), Message(type=MSG.TRANSFER_DONE, src="dev-B", data={
            "transfer_id": tid, "ok": True,
        }).to_json())
        receipts = [m for m in transport.to("dev-A") if m.type == MSG.RECEIPT]
        assert receipts and receipts[0].data["state"] == "delivered", receipts

        print("PASS v2 transfer: 存储转发/分片/回执")


async def scenario_local_file() -> None:
    """控制台本机发送：未连接过的设备要明确报错，文件发送名不能被临时名污染。"""
    with tempfile.TemporaryDirectory() as td:
        transport = FakeTransport()
        hub = Hub(Path(td), transport)
        sample = Path(td) / "report.txt"
        sample.write_bytes(b"hello file")

        try:
            await hub.local_file(sample, "*", name="报告.pdf")
            raise AssertionError("没有已知设备时不应静默入队")
        except ValueError as exc:
            assert "连接" in str(exc), exc

        try:
            await hub.local_text("hello", "dev-unknown")
            raise AssertionError("定向到未知设备不应静默成功")
        except ValueError as exc:
            assert "名册" in str(exc), exc

        await hello(hub, transport, "dev-A", "电脑A")
        tid = await hub.local_file(sample, "*", name="报告.pdf")
        jobs = [j for j in hub.outgoing.values() if j.transfer_id == tid]
        assert jobs and jobs[0].name == "报告.pdf", jobs
        assert any(m.type == MSG.TRANSFER_OFFER for m in transport.to("dev-A"))
        print("PASS v2 local file: 已知设备入队 + 发送名保持原名")


async def main():
    await scenario_text()
    await scenario_auth_version()
    await scenario_transfer()
    await scenario_local_file()
    print("v2 hub conformance 全部通过")


if __name__ == "__main__":
    asyncio.run(main())
