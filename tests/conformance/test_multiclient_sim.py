"""多客户端端到端模拟（无蓝牙硬件）。

用内存 transport 模拟 BLE GATT：
- 上行：客户端 ClientCore 发出的帧经 UplinkAssembler 重组后交给服务端 Dispatcher
- 下行：支持两种模式
    * per_client：模拟 WinRT（按 dev_id 定向写）
    * broadcast_all：模拟 BlueZ（特征级广播，所有订阅者收到，客户端自行过滤）

验证广播合并、定向隔离、文件双向、outbox 只发目标设备。
"""

from __future__ import annotations

import asyncio
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "shared"))
sys.path.insert(0, str(REPO / "server" / "shared"))
sys.path.insert(0, str(REPO / "client"))

from dispatcher import Dispatcher  # noqa: E402
from frame import UplinkAssembler, encode as frame_encode  # noqa: E402
from message import Message  # noqa: E402
from outbox import Outbox  # noqa: E402
from protocol import MSG as MSG_DICT  # noqa: E402
from types import SimpleNamespace

from core import ClientCore  # noqa: E402

MSG = SimpleNamespace(**MSG_DICT)


class FakeClientTransport:
    def __init__(self, conn_id: str, server: "SimServer"):
        self.conn_id = conn_id
        self.server = server
        self.core: ClientCore | None = None
        self.connected = True
        self.callback = None

    def on_frame(self, callback):
        self.callback = callback

    async def connect(self, target):
        self.connected = True

    async def disconnect(self):
        self.connected = False

    async def write(self, frame):
        # 上行帧 → 服务端重组 → 分发
        self.server.uplink.feed(self.conn_id, frame)

    def receive(self, frame):
        if self.callback:
            self.callback(frame)


class SimServer:
    """实现 ServerTransport，模拟一个或多个客户端连接。"""

    def __init__(self, mode: str = "broadcast_all"):
        self.mode = mode
        self.clients: dict[str, FakeClientTransport] = {}
        self.dev_names: dict[str, str] = {}
        self.connected_ids: set[str] = set()
        self.msg_id = 0
        self.uplink = UplinkAssembler(
            lambda cid, data: asyncio.get_running_loop().create_task(
                self.dispatcher.handle(cid, data)
            )
        )
        self.dispatcher: Dispatcher | None = None

    def log(self, text):
        pass

    def set_dev(self, conn_id, dev_id):
        self.dev_names[conn_id] = dev_id

    def dev_ids(self):
        return dict(self.dev_names)

    def conns_for_dev(self, dev_id):
        return [c for c, d in self.dev_names.items() if d == dev_id]

    def connected(self, conn_id):
        return conn_id in self.connected_ids

    def client_snapshot(self):
        return []

    def add_client(self, dev_id: str, inbox: Path, messages: list, logs: list, files: list):
        conn_id = "conn-" + dev_id
        transport = FakeClientTransport(conn_id, self)
        core = ClientCore(
            transport, dev_id, inbox,
            lambda m: messages.append(m), logs.append,
            lambda s: None, lambda f: files.append(f),
        )
        transport.core = core
        self.clients[conn_id] = transport
        self.connected_ids.add(conn_id)
        return core

    async def broadcast(self, msg: Message, dst=None, exclude=None):
        self.msg_id = (self.msg_id + 1) & 0xFFFF or 1
        data = msg.to_json()
        frames = frame_encode(data, self.msg_id, 240)
        for conn_id, transport in list(self.clients.items()):
            if self.mode == "per_client":
                if conn_id == exclude:
                    continue
                if dst and dst != "*" and self.dev_names.get(conn_id) != dst:
                    continue
            # broadcast_all 模式下不做服务端过滤，交给 ClientCore.accept
            for frame in frames:
                transport.receive(frame)


async def scenario(mode: str):
    with tempfile.TemporaryDirectory() as td:
        root = Path(td)
        sim = SimServer(mode)
        outbox = Outbox(root / "outbox")
        outbox.load()
        sim.dispatcher = Dispatcher(sim, outbox, lambda t: (root / t.name).write_bytes(t.data()) or t.name)

        states = {}
        for dev in ("dev-A", "dev-B", "dev-C"):
            states[dev] = {"messages": [], "logs": [], "files": []}
        for dev, state in states.items():
            state["core"] = sim.add_client(
                dev, root / dev, state["messages"], state["logs"], state["files"]
            )
        for dev, state in states.items():
            await state["core"]._connect("sim")
        await asyncio.sleep(0.01)

        # 1. 广播文本：B、C 可见，A 自己不可见
        await states["dev-A"]["core"].send_text("广播消息")
        await asyncio.sleep(0.01)
        assert any(m.get("data", {}).get("text") == "广播消息" for m in states["dev-B"]["messages"])
        assert any(m.get("data", {}).get("text") == "广播消息" for m in states["dev-C"]["messages"])
        assert not any(m.get("data", {}).get("text") == "广播消息" for m in states["dev-A"]["messages"])

        # 2. 定向文本：只有 B 可见
        await states["dev-A"]["core"].send_text("定向消息", "dev-B")
        await asyncio.sleep(0.01)
        assert any(m.get("data", {}).get("text") == "定向消息" for m in states["dev-B"]["messages"])
        assert not any(m.get("data", {}).get("text") == "定向消息" for m in states["dev-C"]["messages"])

        # 3. A 发文件给所有人：服务端落盘，B/C 各收到一份
        src = root / "hello.txt"
        src.write_bytes(b"multiclient sim file content" * 20)
        await states["dev-A"]["core"].send_file(src)
        await asyncio.sleep(0.01)
        assert (root / "hello.txt").exists(), "服务端 inbox 未落盘"
        assert any(f["name"] == "hello.txt" for f in states["dev-B"]["files"])
        assert any(f["name"] == "hello.txt" for f in states["dev-C"]["files"])

        # 4. 服务端 outbox 定向补发给 dev-C：只有 C 收到
        entry = outbox.add("only-c.txt", "text/plain", b"only for C")
        await sim.dispatcher.deliver_blob(entry["blob_id"], "conn-dev-C", "dev-C")
        await asyncio.sleep(0.01)
        assert any(f["name"] == "only-c.txt" for f in states["dev-C"]["files"])
        assert not any(f["name"] == "only-c.txt" for f in states["dev-A"]["files"])
        assert not any(f["name"] == "only-c.txt" for f in states["dev-B"]["files"])

        print(f"PASS {mode}: 广播合并 / 定向隔离 / 文件双向 / outbox 定点")


if __name__ == "__main__":
    for mode in ("per_client", "broadcast_all"):
        asyncio.run(scenario(mode))
    print("多客户端模拟全部通过")
