#!/usr/bin/env python3
"""Windows Client 传输层冒烟：不碰真实蓝牙，验证 WinRT API 重载。

回归点：GattDeviceService.get_characteristics_async() 是带 cache-mode 的重载，
传 UUID 会报 `'UUID' object cannot be interpreted as an integer`。正确方法是
get_characteristics_for_uuid_async(uuid)。

运行（Windows，需 winrt）：
    build/stage-client/bluelink_client/runtime/python.exe tests/conformance/test_winrt_transport.py
"""

from __future__ import annotations

import asyncio
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "client"))
sys.path.insert(0, str(REPO / "shared"))

try:
    import winrt  # noqa: F401
except ImportError:
    print("SKIP winrt 不可用（仅 Windows 跑这个测试）")
    raise SystemExit(0)

import transport_winrt as t  # noqa: E402
from winrt.windows.devices.bluetooth.genericattributeprofile import (  # noqa: E402
    GattCommunicationStatus,
)


class Result:
    status = GattCommunicationStatus.SUCCESS

    def __init__(self, items=None):
        self.characteristics = items or []


class FakeCharacteristic:
    def add_value_changed(self, callback):
        self.callback = callback

    def remove_value_changed(self, token):
        pass

    async def write_client_characteristic_configuration_descriptor_with_result_async(
        self, value
    ):
        return Result()


class FakeArgs:
    def __init__(self, data):
        self.characteristic_value = data


class FakeService:
    uuid = t.SERVICE_UUID

    async def get_characteristics_for_uuid_async(self, uuid):
        return Result([FakeCharacteristic()])

    async def get_characteristics_async(self, *args):
        raise AssertionError("调用了错误的 WinRT 重载 get_characteristics_async")


class FakeServices:
    status = GattCommunicationStatus.SUCCESS
    services = [FakeService()]


class FakeDevice:
    @staticmethod
    async def from_bluetooth_address_async(address):
        return FakeDevice()

    async def get_gatt_services_async(self):
        return FakeServices()

    def close(self):
        pass


async def main() -> int:
    original = t.BluetoothLEDevice
    t.BluetoothLEDevice = FakeDevice
    try:
        transport = t.WinRTTransport()
        await transport.connect("00:11:22:33:44:55")
        assert transport.connected
        assert transport._uplink is not None
        assert transport._downlink is not None
        frames = []
        transport.on_frame(frames.append)
        transport._value_handler(None, FakeArgs(b"\x00\x01\x02"))
        assert frames == [b"\x00\x01\x02"], frames
    finally:
        t.BluetoothLEDevice = original
    print("PASS winrt_transport: 特征查找/通知取值走正确 WinRT API")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
