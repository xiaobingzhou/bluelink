"""Windows 客户端传输层：WinRT BLE central。

只实现 Transport 接口，不参与协议处理。连接目标填服务端的 48 位蓝牙地址
（十六进制，如 001A7DDA7111）。discover() 用 active scan 找 BlueLink 服务，
手动填 MAC 仍是扫描不可用时的兜底。
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Callable

from winrt.windows.devices.bluetooth import BluetoothLEDevice
from winrt.windows.devices.bluetooth.advertisement import (
    BluetoothLEAdvertisementWatcher,
    BluetoothLEScanningMode,
)
from winrt.windows.devices.bluetooth.genericattributeprofile import (
    GattClientCharacteristicConfigurationDescriptorValue,
    GattCommunicationStatus,
    GattWriteOption,
)
from winrt.windows.storage.streams import DataWriter

from protocol import (
    DOWNLINK_UUID, SERVICE_UUID, UPLINK_UUID, parse_short_name,
)
from logutil import append_log

CLIENT_LOG = Path(__file__).parent / "client.log"

SERVICE_UUID_TEXT = str(SERVICE_UUID).lower()
SERVICE_UUID_LE = SERVICE_UUID.bytes_le


def format_address(value: int) -> str:
    text = f"{int(value) & 0xFFFFFFFFFFFF:012X}"
    return ":".join(text[i:i + 2] for i in range(0, 12, 2))


def _service_data(adv) -> bytes:
    """把广播里的 Service Data 段拼起来，用于读取 BL-xxxx 短名。"""
    chunks: list[bytes] = []
    try:
        sections = adv.data_sections
    except Exception:
        return b""
    for section in sections:
        try:
            if int(section.data_type) not in (0x16, 0x21):
                continue
            raw = bytes(section.data)
        except Exception:
            continue
        if len(raw) >= 16 and raw[:16] == SERVICE_UUID_LE:
            raw = raw[16:]
        chunks.append(raw)
    return b"".join(chunks)


def _is_bluelink(adv) -> bool:
    try:
        for uuid in adv.service_uuids:
            if str(uuid).lower() == SERVICE_UUID_TEXT:
                return True
    except Exception:
        pass
    return False


async def scan_servers(timeout: float = 8.0) -> list[dict]:
    """active scan 一段时间，返回 [{address,name,short_name,rssi}]。"""
    watcher = BluetoothLEAdvertisementWatcher()
    watcher.scanning_mode = BluetoothLEScanningMode.ACTIVE
    found: dict[str, dict] = {}

    def on_received(sender, args) -> None:
        try:
            adv = args.advertisement
            name = str(adv.local_name or "")
            short = parse_short_name(_service_data(adv))
            if not (_is_bluelink(adv) or short or name.upper().startswith("BL-")):
                return
            address = format_address(args.bluetooth_address)
            item = found.setdefault(address, {
                "address": address, "name": "", "short_name": "", "rssi": -127,
            })
            if name:
                item["name"] = name
            if short:
                item["short_name"] = short
            rssi = getattr(args, "raw_signal_strength_in_dbm", None)
            if rssi is not None:
                item["rssi"] = max(int(rssi), item["rssi"])
            item["last_seen"] = time.time()
        except Exception:
            pass

    token = watcher.add_received(on_received)
    try:
        watcher.start()
    except Exception as exc:
        watcher.remove_received(token)
        raise ConnectionError(
            "无法启动蓝牙扫描：请确认系统蓝牙已打开；"
            "仍可手动填写服务端蓝牙地址。"
        ) from exc
    try:
        await asyncio.sleep(0.25)
        # 4 = BluetoothLEAdvertisementWatcherStatus.ABORTED（蓝牙关闭/权限/驱动异常）
        if int(watcher.status) == 4:
            raise ConnectionError(
                "蓝牙扫描被系统中止：请检查蓝牙开关；"
                "如果系统关闭了位置权限，请在 设置 → 隐私 → 位置 中允许桌面应用。"
            )
        await asyncio.sleep(max(0.75, float(timeout) - 0.25))
        if int(watcher.status) == 4:
            raise ConnectionError("蓝牙扫描被系统中止：请检查蓝牙开关/位置权限。")
    finally:
        try:
            watcher.stop()
        except Exception:
            pass
        try:
            watcher.remove_received(token)
        except Exception:
            pass
    return sorted(found.values(), key=lambda x: (-int(x.get("rssi", -127)), x["address"]))


def to_buffer(data: bytes):
    writer = DataWriter()
    writer.write_bytes(data)
    return writer.detach_buffer()


def value_bytes(args) -> bytes:
    """WinRT 的 GattValueChangedEventArgs 属性是 characteristic_value。"""
    value = getattr(args, "characteristic_value", None)
    if value is None:
        value = getattr(args, "value", None)
    return bytes(value) if value is not None else b""


class WinRTTransport:
    def __init__(self) -> None:
        self._device = None
        self._uplink = None
        self._downlink = None
        self._callback: Callable[[bytes], None] | None = None
        self._connected = False
        self._value_handler = None
        self._value_token = None

    @property
    def connected(self) -> bool:
        return self._connected

    def on_frame(self, callback: Callable[[bytes], None]) -> None:
        self._callback = callback

    async def discover(self, timeout: float = 8.0) -> list[dict]:
        return await scan_servers(timeout)

    async def connect(self, target: str) -> None:
        address = int(target.replace(":", "").replace("-", "").strip(), 16)
        self._device = await BluetoothLEDevice.from_bluetooth_address_async(address)
        if self._device is None:
            raise ConnectionError(f"找不到蓝牙设备 {target}")
        services = await self._device.get_gatt_services_async()
        if services.status != GattCommunicationStatus.SUCCESS:
            raise ConnectionError(f"服务发现失败: {services.status}")
        service = next(
            (s for s in services.services if str(s.uuid) == str(SERVICE_UUID)), None
        )
        if service is None:
            raise ConnectionError("未找到 BlueLink 服务")

        async def characteristic(uuid):
            result = await service.get_characteristics_for_uuid_async(uuid)
            if result.status != GattCommunicationStatus.SUCCESS or not result.characteristics:
                raise ConnectionError(f"未找到特征 {uuid}")
            return result.characteristics[0]

        self._uplink = await characteristic(UPLINK_UUID)
        self._downlink = await characteristic(DOWNLINK_UUID)

        def on_value_changed(sender, args):
            try:
                data = value_bytes(args)
                if self._callback and data:
                    self._callback(data)
            except Exception as exc:
                append_log(CLIENT_LOG, f"通知处理失败: {exc!r}")

        self._value_handler = on_value_changed
        self._value_token = self._downlink.add_value_changed(on_value_changed)
        config = GattClientCharacteristicConfigurationDescriptorValue.NOTIFY
        configure = getattr(
            self._downlink,
            "write_client_characteristic_configuration_descriptor_with_result_async",
            None,
        ) or getattr(
            self._downlink,
            "write_client_characteristic_configuration_descriptor_async",
            None,
        )
        if configure is None:
            raise RuntimeError("WinRT 投影缺少订阅通知 API，需先做 API spike")
        result = await configure(config)
        status = getattr(result, "status", result)
        if status != GattCommunicationStatus.SUCCESS:
            raise ConnectionError(f"订阅通知失败: {status}")
        self._connected = True

    async def disconnect(self) -> None:
        self._connected = False
        if self._downlink is not None and self._value_token is not None:
            try:
                self._downlink.remove_value_changed(self._value_token)
            except Exception:
                pass
        self._value_handler = None
        self._value_token = None
        if self._device is not None:
            try:
                self._device.close()
            except Exception:
                pass
        self._device = None
        self._uplink = None
        self._downlink = None

    async def write(self, frame: bytes) -> None:
        if not self._connected or self._uplink is None:
            raise ConnectionError("未连接")
        result = await self._uplink.write_value_async(
            to_buffer(frame), GattWriteOption.WRITE_WITHOUT_RESPONSE
        )
        if result != GattCommunicationStatus.SUCCESS:
            raise ConnectionError(f"写入失败: {result}")
