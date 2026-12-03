"""Linux 中心服务端：BlueZ D-Bus GATT 实现（最小可用）。

与 Win 中心共用上层协议代码（frame.py / protocol.py），只把 GATT 层换成
BlueZ D-Bus：

- org.bluez.GattService1 / GattCharacteristic1 注册到 /org/bluez/hci0
- org.bluez.LEAdvertisement1 广播 BlueLink Service UUID
- 上行 WriteValue -> UplinkAssembler.feed()
- 下行 StartNotify 后，用 PropertiesChanged(Value) 发送分片帧

当前范围（刻意保持最小）：HELLO/HELLO_ACK、文本广播、心跳、最近 10 条文本历史。
文件传输（blob）、HTTPS 控制台、outbox 仍未实现——这些在 Win 中心已有，
Linux 侧等真实硬件联调后再补，避免把“可测试的 GATT 层”扩大成半个产品。

运行（Linux，需要 BlueZ 和 D-Bus 权限）：
    python3 server_bluez.py
    python3 server_bluez.py --adapter /org/bluez/hci0

测试（不需要真实蓝牙，Docker 私有 D-Bus + 假 org.bluez）：
    docker/linux-test/test_linux_bluez.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from types import SimpleNamespace

# 复用上层协议代码
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "protocol"))
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "center"))

from protocol import (  # noqa: E402
    PROTOCOL_VERSION, SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID,
    DOWNLINK_CHUNK_LIMIT, MSG as MSG_DICT,
    HEARTBEAT_SECONDS, HISTORY_LIMIT,
)
from frame import UplinkAssembler, encode as frame_encode  # noqa: E402

# 让 MSG 字典支持 MSG.TEXT 这样的属性访问（与 Win 版一致）
MSG = SimpleNamespace(**MSG_DICT)

try:
    from dbus_fast import BusType, Message, MessageType, NameFlag
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import (
        PropertyAccess,
        ServiceInterface,
        dbus_method,
        dbus_property,
    )
except ImportError:  # pragma: no cover - 只在没装依赖时触发
    print("缺少 dbus-fast：请先执行 pip install dbus-fast（见 requirements.txt）", file=sys.stderr)
    raise SystemExit(2)

LOG = Path(__file__).parent / "server_bluez.log"
CENTER_ID = "center"

# GATT 对象路径（BlueZ 要求 app 下的对象路径稳定）
APP_PATH = "/org/bluelink"
SERVICE_PATH = APP_PATH + "/service0"
UPLINK_PATH = SERVICE_PATH + "/char0"
DOWNLINK_PATH = SERVICE_PATH + "/char1"
ADV_PATH = "/org/bluelink_adv0"
BUS_NAME = "org.bluelink.center"
ADAPTER_PATH = "/org/bluez/hci0"


def log(msg: str):
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def _opt_value(options: dict, key: str, default=None):
    """D-Bus a{sv} 里取普通值。"""
    value = options.get(key, default)
    return getattr(value, "value", value)


class BlueZHub:
    """消息分发：维护一个 GATT 下行特征（BlueZ 的通知天然广播给所有订阅者）。

    与 Win 版的差异：BlueZ 的 StartNotify/StopNotify 是整个特征级别的，
    无法像 WinRT 那样拿到每个客户端的特征实例，所以这里按“单中心、少量设备”
    设计——通知会发给所有订阅者，echo 由客户端按 msg id 去重。多设备定向
    投递留给后续用 device 路径 + 应用层过滤实现。
    """

    def __init__(self):
        self.char: DownlinkCharacteristic | None = None
        self.conn_id: str | None = None
        self.dev_names: dict[str, str] = {}
        self.seen_ids: set[str] = set()
        self.msg_id = 0
        self.history: list[dict] = []
        self.send_lock = asyncio.Lock()

    def remember(self, msg: dict):
        if msg.get("type") != MSG.TEXT:
            return
        self.history.append(json.loads(json.dumps(msg)))
        if len(self.history) > HISTORY_LIMIT:
            self.history = self.history[-HISTORY_LIMIT:]

    async def send_history(self):
        if not self.history:
            return
        now = int(datetime.now().timestamp() * 1000)
        await self.broadcast({
            "v": PROTOCOL_VERSION, "type": MSG.HISTORY, "src": CENTER_ID, "dst": "*",
            "id": f"hist-{now}", "ts": now, "data": {"items": self.history},
        })

    async def broadcast(self, message: dict, exclude: str | None = None):
        """把 JSON 消息编码成帧，通过 PropertiesChanged 发出去。

        exclude 参数仅为与 Win 版签名兼容；BlueZ 无法按客户端排除。
        """
        mid = message.get("id")
        if mid and mid in self.seen_ids:
            return
        if mid:
            self.seen_ids.add(mid)
            if len(self.seen_ids) > 512:
                self.seen_ids = set(list(self.seen_ids)[-256:])

        char = self.char
        if char is None or not char.notifying:
            return

        dst = message.get("dst")
        if dst and dst not in ("*", self.conn_id):
            return

        data = json.dumps(message, ensure_ascii=False).encode("utf-8")
        async with self.send_lock:
            self.msg_id = (self.msg_id + 1) & 0xFFFF
            if self.msg_id == 0:
                self.msg_id = 1
            for frame in frame_encode(data, self.msg_id, DOWNLINK_CHUNK_LIMIT):
                char.notify_frame(frame)
        log(f"下行 {message.get('type')} -> {len(data)} 字节（dst={dst or '*'}）")


class GattService(ServiceInterface):
    """org.bluez.GattService1"""

    def __init__(self, characteristic_paths: list[str]):
        super().__init__("org.bluez.GattService1")
        self._characteristics = characteristic_paths

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return str(SERVICE_UUID)

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> "b":
        return True

    @dbus_property(access=PropertyAccess.READ)
    def Characteristics(self) -> "ao":
        return self._characteristics


class BaseCharacteristic(ServiceInterface):
    """org.bluez.GattCharacteristic1 的公共属性。"""

    def __init__(self, uuid, flags: list[str]):
        super().__init__("org.bluez.GattCharacteristic1")
        self._uuid = str(uuid)
        self._flags = flags
        self._value = b""
        self._notifying = False

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return self._uuid

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> "o":
        return SERVICE_PATH

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> "as":
        return self._flags

    @dbus_property(access=PropertyAccess.READ)
    def Value(self) -> "ay":
        return self._value

    @dbus_property(access=PropertyAccess.READ)
    def Notifying(self) -> "b":
        return self._notifying


class UplinkCharacteristic(BaseCharacteristic):
    """手机写入的帧从这里进来。"""

    def __init__(self, on_write):
        super().__init__(UPLINK_UUID, ["write", "write-without-response"])
        self._on_write = on_write

    @dbus_method("WriteValue")
    async def write_value(self, value: "ay", options: "a{sv}") -> "":
        data = bytes(value)
        device = _opt_value(options, "device") or "bluez"
        self._on_write(str(device), data)


class DownlinkCharacteristic(BaseCharacteristic):
    """中心下行：StartNotify 后每次广播都用 PropertiesChanged 更新 Value。"""

    def __init__(self, on_subscribe=None):
        super().__init__(DOWNLINK_UUID, ["notify"])
        self._on_subscribe = on_subscribe

    @property
    def notifying(self) -> bool:
        return self._notifying

    @dbus_method("StartNotify")
    def start_notify(self) -> "":
        if not self._notifying:
            self._notifying = True
            self.emit_properties_changed({"Notifying": True})
            log("客户端已订阅下行通知")
        if self._on_subscribe:
            self._on_subscribe(True)

    @dbus_method("StopNotify")
    def stop_notify(self) -> "":
        if self._notifying:
            self._notifying = False
            self.emit_properties_changed({"Notifying": False})
            log("客户端取消订阅下行通知")
        if self._on_subscribe:
            self._on_subscribe(False)

    def notify_frame(self, frame: bytes):
        """发送一帧：更新 Value 并触发 PropertiesChanged。"""
        self._value = bytes(frame)
        self.emit_properties_changed({"Value": self._value})


class Advertisement(ServiceInterface):
    """org.bluez.LEAdvertisement1"""

    def __init__(self, local_name: str):
        super().__init__("org.bluez.LEAdvertisement1")
        self._local_name = local_name

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "peripheral"

    @dbus_property(access=PropertyAccess.READ)
    def ServiceUUIDs(self) -> "as":
        return [str(SERVICE_UUID)]

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> "s":
        return self._local_name

    @dbus_method("Release")
    def release(self) -> "":
        log("BlueZ 已释放广播对象")


async def dbus_call(
    bus: MessageBus, destination: str, path: str, interface: str,
    member: str, signature: str = "", body: list | None = None,
) -> list:
    """低层方法调用：失败时抛出带 error_name 的 RuntimeError。"""
    reply = await bus.call(Message(
        destination=destination, path=path, interface=interface,
        member=member, signature=signature, body=body or [],
    ))
    if reply.message_type == MessageType.ERROR:
        detail = reply.body[0] if reply.body else ""
        raise RuntimeError(f"{reply.error_name}: {detail}")
    return reply.body


async def connect_bus(address: str | None) -> MessageBus:
    if address:
        return await MessageBus(bus_address=address).connect()
    try:
        return await MessageBus(bus_type=BusType.SYSTEM).connect()
    except (FileNotFoundError, ConnectionError) as exc:
        raise RuntimeError(
            "连不上系统 D-Bus（通常是 /run/dbus/system_bus_socket 不存在）。\n"
            "请确认 dbus 服务在运行；容器/无 systemd 环境可用 "
            "BLUELINK_DBUS_ADDRESS 指向私有总线。"
        ) from exc


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="BlueLink Linux 中心（BlueZ D-Bus）")
    parser.add_argument("--adapter", default=os.environ.get("BLUELINK_ADAPTER", ADAPTER_PATH),
                        help="BlueZ 适配器对象路径，默认 /org/bluez/hci0")
    parser.add_argument("--dbus-address", default=os.environ.get("BLUELINK_DBUS_ADDRESS"),
                        help="私有 D-Bus 地址（测试用），默认系统总线")
    parser.add_argument("--local-name", default="BlueLink", help="BLE 广播名称")
    return parser.parse_args(argv)


async def main(args) -> int:
    LOG.write_text("", encoding="utf-8")
    log("Linux 中心服务端启动（BlueZ D-Bus）")
    log(f"适配器={args.adapter} 服务 UUID={SERVICE_UUID}")

    hub = BlueZHub()
    messages: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
    loop = asyncio.get_running_loop()
    assembler = UplinkAssembler(
        lambda cid, data: loop.call_soon_threadsafe(messages.put_nowait, (cid, data))
    )

    def on_write(conn_id: str, chunk: bytes):
        hub.conn_id = conn_id
        try:
            assembler.feed(conn_id, chunk)
        except Exception as exc:  # 坏帧不能让 D-Bus 服务崩掉
            log(f"丢弃坏帧（{conn_id}）: {exc}")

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
            hub.remember(msg)
            await hub.broadcast(msg, exclude=conn_id)
        elif kind == MSG.HELLO:
            dev_id = str(data.get("dev_id") or "")
            if dev_id:
                hub.dev_names[conn_id] = dev_id
            ack = {
                "v": PROTOCOL_VERSION, "type": MSG.HELLO_ACK,
                "id": "ack-" + str(msg.get("id", "")), "src": CENTER_ID, "dst": conn_id,
                "ts": int(datetime.now().timestamp() * 1000),
                "data": {"ver": PROTOCOL_VERSION, "dev_id": CENTER_ID, "up_mtu": 512, "down_mtu": 512},
            }
            await hub.broadcast(ack)
            await hub.send_history()
        else:
            await hub.broadcast(msg, exclude=conn_id)

    async def read_loop():
        while True:
            conn_id, data = await messages.get()
            try:
                await handle_message(conn_id, data)
            except Exception as exc:  # 单条消息失败不能打死整个读循环
                log(f"处理消息异常: {exc!r}")

    async def heartbeat_loop():
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            assembler.prune()
            if hub.char is not None and hub.char.notifying:
                now = int(datetime.now().timestamp() * 1000)
                await hub.broadcast({
                    "v": PROTOCOL_VERSION, "type": MSG.HB, "src": CENTER_ID, "dst": "*",
                    "id": f"hb-{now}", "ts": now, "data": {},
                })

    bus = None
    service = uplink = downlink = adv = None
    try:
        bus = await connect_bus(args.dbus_address)
        log(f"D-Bus 已连接：{bus.unique_name}")

        uplink = UplinkCharacteristic(on_write)
        downlink = DownlinkCharacteristic()
        hub.char = downlink
        service = GattService([UPLINK_PATH, DOWNLINK_PATH])
        adv = Advertisement(args.local_name)

        for path, obj in (
            (SERVICE_PATH, service),
            (UPLINK_PATH, uplink), (DOWNLINK_PATH, downlink),
            (ADV_PATH, adv),
        ):
            bus.export(path, obj)

        try:
            await bus.request_name(BUS_NAME, NameFlag.DO_NOT_QUEUE)
            log(f"已申请总线名 {BUS_NAME}")
        except Exception as exc:
            # 系统总线的 name policy 可能不允许普通用户占名；不影响 GATT 注册。
            log(f"申请总线名 {BUS_NAME} 失败（不影响 GATT）：{exc}")

        await dbus_call(
            bus, "org.bluez", args.adapter, "org.bluez.GattManager1",
            "RegisterApplication", "oa{sv}", [APP_PATH, {}],
        )
        log("GATT 服务已注册")

        await dbus_call(
            bus, "org.bluez", args.adapter, "org.bluez.LEAdvertisingManager1",
            "RegisterAdvertisement", "oa{sv}", [ADV_PATH, {}],
        )
        log("BLE 广播已启动")

        tasks = [
            asyncio.create_task(read_loop()),
            asyncio.create_task(heartbeat_loop()),
        ]
        log("等待手机连接... (Ctrl+C 退出)")
        try:
            await asyncio.Event().wait()
        finally:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log("BlueLink 启动失败：")
        for line in str(exc).splitlines():
            log(f"  {line}")
        log("请检查：1) BlueZ 已安装并运行（bluetoothd）；2) 适配器存在且已打开；")
        log("        3) 当前用户有 D-Bus/BlueZ 权限（通常需要 root 或 CAP_NET_ADMIN）。")
        return 1
    finally:
        if bus is not None:
            for path, obj in (
                (ADV_PATH, adv), (SERVICE_PATH, service),
                (UPLINK_PATH, uplink), (DOWNLINK_PATH, downlink),
            ):
                if obj is None:
                    continue
                try:
                    bus.unexport(path, obj)
                except Exception:
                    pass
            try:
                bus.disconnect()
            except Exception:
                pass
    log("已停止")
    return 0


def run(argv=None) -> int:
    return asyncio.run(main(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(run())
