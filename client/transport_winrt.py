"""Windows 客户端传输层：WinRT BLE central。

只实现 Transport 接口，不参与协议处理。连接目标填服务端的 48 位蓝牙地址
（十六进制，如 001A7DDA7111），不扫描、不需要管理员/位置权限。
"""

from __future__ import annotations

import asyncio
from typing import Callable

from winrt.windows.devices.bluetooth import BluetoothLEDevice
from winrt.windows.devices.bluetooth.genericattributeprofile import (
    GattClientCharacteristicConfigurationDescriptorValue,
    GattCommunicationStatus,
    GattWriteOption,
)
from winrt.windows.storage.streams import DataWriter

from protocol import DOWNLINK_UUID, SERVICE_UUID, UPLINK_UUID


def to_buffer(data: bytes):
    writer = DataWriter()
    writer.write_bytes(data)
    return writer.detach_buffer()


class WinRTTransport:
    def __init__(self) -> None:
        self._device = None
        self._uplink = None
        self._downlink = None
        self._callback: Callable[[bytes], None] | None = None
        self._connected = False

    @property
    def connected(self) -> bool:
        return self._connected

    def on_frame(self, callback: Callable[[bytes], None]) -> None:
        self._callback = callback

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
            result = await service.get_characteristics_async(uuid)
            if result.status != GattCommunicationStatus.SUCCESS or not result.characteristics:
                raise ConnectionError(f"未找到特征 {uuid}")
            return result.characteristics[0]

        self._uplink = await characteristic(UPLINK_UUID)
        self._downlink = await characteristic(DOWNLINK_UUID)

        def on_value_changed(sender, args):
            value = args.value
            data = bytes(value) if value is not None else b""
            if self._callback and data:
                self._callback(data)

        self._downlink.add_value_changed(on_value_changed)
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
