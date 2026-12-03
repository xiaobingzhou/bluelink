"""Linux 客户端传输层：BlueZ D-Bus GATT client。

连接目标填服务端蓝牙地址（AA:BB:CC:DD:EE:FF），由地址推导 BlueZ 设备对象
路径。discover() 用 StartDiscovery 主动扫描；扫描不可用时仍可手填地址。
只实现 Transport 接口。
"""

from __future__ import annotations

import asyncio
import time
from typing import Callable

from dbus_fast import BusType, Message, MessageType
from dbus_fast.aio import MessageBus

from protocol import (
    DOWNLINK_UUID, SERVICE_UUID, UPLINK_UUID, parse_short_name,
)

ADAPTER = "/org/bluez/hci0"
SERVICE_UUID_TEXT = str(SERVICE_UUID).lower()


def _value(mapping: dict, key: str, default=None):
    """取 BlueZ a{sv} 属性；自动拆 Variant。"""
    value = mapping.get(key, default)
    return getattr(value, "value", value)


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

    async def discover(self, timeout: float = 8.0) -> list[dict]:
        """主动扫描 BlueLink 服务端；返回 [{address,name,short_name,rssi}]。"""
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        started = False
        found: dict[str, dict] = {}
        try:
            try:
                await call(bus, self.adapter, "org.bluez.Adapter1", "StartDiscovery")
                started = True
            except ConnectionError as exc:
                # 已有其他程序在扫描时 BlueZ 返回 InProgress，继续用现有结果。
                if "InProgress" not in str(exc):
                    raise ConnectionError(
                        "无法启动蓝牙扫描：请确认蓝牙已打开、当前用户有 BlueZ 权限；"
                        "仍可手动填写服务端蓝牙地址。"
                    ) from exc
            deadline = time.monotonic() + max(1.0, float(timeout))
            while time.monotonic() < deadline:
                managed = (await call(
                    bus, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects"
                ))[0]
                for path, interfaces in managed.items():
                    dev = interfaces.get("org.bluez.Device1")
                    if not dev:
                        continue
                    address = str(_value(dev, "Address", "") or "")
                    if not address:
                        continue
                    name = str(_value(dev, "Name", "") or _value(dev, "Alias", "") or "")
                    uuids = [str(u).lower() for u in (_value(dev, "UUIDs", []) or [])]
                    short = parse_short_name(name.encode("utf-8"))
                    service_data = _value(dev, "ServiceData", {}) or {}
                    for uuid, payload in service_data.items():
                        if str(uuid).lower() == SERVICE_UUID_TEXT:
                            raw = _value(payload, "value", payload)
                            short = short or parse_short_name(bytes(raw))
                    if SERVICE_UUID_TEXT not in uuids and not short:
                        continue
                    item = found.setdefault(address, {
                        "address": address, "name": "", "short_name": "", "rssi": -127,
                    })
                    if name:
                        item["name"] = name
                    if short:
                        item["short_name"] = short
                    rssi = _value(dev, "RSSI", None)
                    if rssi is not None:
                        item["rssi"] = max(int(rssi), item["rssi"])
                    item["last_seen"] = time.time()
                await asyncio.sleep(0.6)
        finally:
            if started:
                try:
                    await call(bus, self.adapter, "org.bluez.Adapter1", "StopDiscovery")
                except Exception:
                    pass
            try:
                bus.disconnect()
            except Exception:
                pass
        return sorted(found.values(), key=lambda x: (-int(x.get("rssi", -127)), x["address"]))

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
