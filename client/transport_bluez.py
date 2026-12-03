"""Linux 客户端传输层：BlueZ D-Bus GATT client。

连接目标填服务端蓝牙地址（AA:BB:CC:DD:EE:FF），由地址推导 BlueZ 设备对象
路径，不扫描、不需要位置权限。只实现 Transport 接口。
"""

from __future__ import annotations

import asyncio
from typing import Callable

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus

from protocol import DOWNLINK_UUID, UPLINK_UUID

ADAPTER = "/org/bluez/hci0"


async def call(bus: MessageBus, path: str, interface: str, member: str,
               signature: str = "", body: list | None = None) -> list:
    reply = await bus.call(Message(
        destination="org.bluez", path=path, interface=interface,
        member=member, signature=signature, body=body or [],
    ))
    if reply.message_type == MessageType.ERROR:
        detail = reply.body[0] if reply.body else ""
        raise ConnectionError(f"{member}: {reply.error_name}: {detail}")
    return reply.body


class BlueZTransport:
    def __init__(self, adapter: str = ADAPTER) -> None:
        self.adapter = adapter
        self.bus: MessageBus | None = None
        self.up_path: str | None = None
        self.down_path: str | None = None
        self.device_path: str | None = None
        self.callback: Callable[[bytes], None] | None = None
        self.connected = False
        self._match_added = False

    def on_frame(self, callback: Callable[[bytes], None]) -> None:
        self.callback = callback

    async def connect(self, target: str) -> None:
        mac = target.strip().upper().replace("-", ":")
        if len(mac.split(":")) != 6:
            raise ValueError("目标格式应为 AA:BB:CC:DD:EE:FF")
        self.device_path = f"{self.adapter}/dev_{mac.replace(':', '_')}"
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        await call(self.bus, self.device_path, "org.bluez.Device1", "Connect")

        managed = (await call(
            self.bus, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
        ))[0]
        base = self.device_path + "/service"
        for path, interfaces in managed.items():
            if not path.startswith(base):
                continue
            props = interfaces.get("org.bluez.GattCharacteristic1")
            if not props:
                continue
            uuid = str(getattr(props.get("UUID"), "value", props.get("UUID", "")))
            if uuid == str(UPLINK_UUID):
                self.up_path = path
            elif uuid == str(DOWNLINK_UUID):
                self.down_path = path
        if not self.up_path or not self.down_path:
            raise ConnectionError("未找到 BlueLink GATT 特征")

        rule = (
            f"type='signal',sender='org.bluez',path='{self.down_path}',"
            "interface='org.freedesktop.DBus.Properties',member='PropertiesChanged'"
        )
        await call(
            self.bus, "/org/freedesktop/DBus", "org.freedesktop.DBus", "AddMatch",
            "s", [rule],
        )
        self._match_added = True
        self.bus.add_message_handler(self._on_message)
        await call(self.bus, self.down_path, "org.bluez.GattCharacteristic1", "StartNotify")
        self.connected = True

    def _on_message(self, msg: Message) -> bool:
        if (msg.message_type != MessageType.SIGNAL
                or msg.path != self.down_path
                or msg.member != "PropertiesChanged"
                or msg.body[0] != "org.bluez.GattCharacteristic1"):
            return False
        value = msg.body[1].get("Value")
        if value is None or self.callback is None:
            return False
        data = bytes(value.value) if hasattr(value, "value") else bytes(value)
        if data:
            self.callback(data)
        return False

    async def disconnect(self) -> None:
        self.connected = False
        if self.bus is None:
            return
        try:
            if self.down_path:
                await call(self.bus, self.down_path, "org.bluez.GattCharacteristic1", "StopNotify")
            if self.device_path:
                await call(self.bus, self.device_path, "org.bluez.Device1", "Disconnect")
        except Exception:
            pass
        try:
            self.bus.disconnect()
        except Exception:
            pass
        self.bus = None

    async def write(self, frame: bytes) -> None:
        if not self.connected or self.up_path is None or self.bus is None:
            raise ConnectionError("未连接")
        await call(
            self.bus, self.up_path, "org.bluez.GattCharacteristic1", "WriteValue",
            "aya{sv}", [frame, {}],
        )
