"""Linux 中心服务端骨架：BlueZ D-Bus GATT 服务端。

复用上层协议代码（frame/blob/protocol），GATT 层用 BlueZ 实现。
本机无 Linux 环境，未实测；供 Linux 开发者按此骨架实现并验证。

需要：bluez 5.40+、dbus-python 或 dbus-fast、root/CAP_NET_ADMIN。

实现要点（TODO 标注处需 Linux 侧补全）：
1. 注册 org.bluez.GattService1 / GattCharacteristic1 到 /org/bluez/hci0
2. 创建 LEAdvertisement 广播 Service UUID
3. WriteValue 回调 → UplinkAssembler.feed(conn_id, value)
4. StartNotify 后，通知变化时发 PropertiesChanged 信号
"""

import asyncio
import json
import sys
from datetime import datetime
from pathlib import Path

# 复用上层协议代码
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "protocol"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "center"))

from protocol import (  # noqa: E402
    PROTOCOL_VERSION, SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID,
    MSG, ERR, BLE_FILE_LIMIT, downlink_chunk_size,
)
from frame import UplinkAssembler  # noqa: E402
from blob import BlobRegistry  # noqa: E402

LOG = Path(__file__).parent / "server_bluez.log"


def log(msg: str):
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


class BlueZHub:
    """消息分发：维护订阅客户端，广播消息。上层逻辑与 Win 版一致。"""

    def __init__(self):
        self.subscribers: dict[str, dict] = {}  # path -> {fd, mtu}
        self.seen: set[str] = set()
        self.msg_id = 0

    def add_subscriber(self, path: str, fd: int, mtu: int = 512):
        self.subscribers[path] = {"fd": fd, "mtu": downlink_chunk_size(mtu)}
        log(f"订阅者 +1: {path}（共 {len(self.subscribers)}）")

    def remove_subscriber(self, path: str):
        self.subscribers.pop(path, None)
        log(f"订阅者 -1: {path}（共 {len(self.subscribers)}）")

    async def broadcast(self, msg: dict, exclude: str | None = None):
        mid = msg.get("id")
        if mid and mid in self.seen:
            return
        if mid:
            self.seen.add(mid)
        data = json.dumps(msg, ensure_ascii=False).encode("utf-8")
        # TODO(Linux): 对每个订阅者按 mtu 分片，通过 D-Bus 发 PropertiesChanged
        # 伪代码：
        # for path, info in self.subscribers.items():
        #     if path == exclude: continue
        #     for frame in frame_encode(data, next_id(), info['mtu']):
        #         await dbus_signal_value_changed(path, frame)
        log(f"广播 {msg.get('type')} 给 {len(self.subscribers)} 个客户端（exclude={exclude}）")


async def main():
    LOG.write_text("", encoding="utf-8")
    log("Linux 中心服务端启动（BlueZ 骨架）")

    hub = BlueZHub()
    blobs = BlobRegistry(BLE_FILE_LIMIT)
    messages: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
    loop = asyncio.get_running_loop()
    assembler = UplinkAssembler(lambda cid, data: loop.call_soon_threadsafe(messages.put_nowait, (cid, data)))

    # TODO(Linux): 初始化 D-Bus 系统总线
    # from dbus_fast.aio import MessageBus
    # bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    # await register_gatt_service(bus, SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID)
    # await start_advertising(bus, SERVICE_UUID)
    log(f"TODO: 注册 GATT 服务 {SERVICE_UUID} 并开始广播（需 Linux 侧实现 D-Bus 层）")

    async def handle_message(conn_id: str, raw: bytes):
        try:
            msg = json.loads(raw.decode("utf-8"))
        except Exception:
            return
        kind = msg.get("type")
        src = msg.get("src", conn_id)
        data = msg.get("data", {})
        log(f"收到 {kind} from {src}")
        if kind == MSG.TEXT:
            log(f"文本: {data.get('text', '')[:80]}")
            await hub.broadcast(msg, exclude=conn_id)
        elif kind == MSG.HELLO:
            await hub.broadcast({
                "v": PROTOCOL_VERSION, "type": MSG.HELLO_ACK,
                "id": "ack-" + str(msg.get("id", "")), "src": "center", "dst": src,
                "ts": int(datetime.now().timestamp() * 1000),
                "data": {"ver": PROTOCOL_VERSION, "dev_id": "center", "up_mtu": 512, "down_mtu": 512},
            })
        else:
            await hub.broadcast(msg, exclude=conn_id)

    async def read_loop():
        while True:
            conn_id, data = await messages.get()
            await handle_message(conn_id, data)

    task = asyncio.create_task(read_loop())
    log("等待消息... (Ctrl+C 退出)")
    # TODO(Linux): 启动 D-Bus 事件循环监听 WriteValue / StartNotify
    try:
        while True:
            await asyncio.sleep(1)
            assembler.prune()
    except KeyboardInterrupt:
        task.cancel()
        log("已停止")


if __name__ == "__main__":
    asyncio.run(main())
