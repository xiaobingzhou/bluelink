"""P0 验证服务端：持续广播，打印写入/订阅事件，供浏览器自连验证。

运行：uv run python p0_server.py
前台运行，Ctrl+C 退出。日志打到 stdout 和 p0_server.log。
"""

import asyncio
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID

from winrt.windows.devices.bluetooth import BluetoothError
from winrt.windows.devices.bluetooth.genericattributeprofile import (
    GattCharacteristicProperties,
    GattCommunicationStatus,
    GattLocalCharacteristicParameters,
    GattProtectionLevel,
    GattServiceProvider,
    GattServiceProviderAdvertisingParameters,
    GattWriteOption,
)
from winrt.windows.storage.streams import DataReader

SERVICE_UUID = UUID("7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f")
UPLINK_UUID = UUID("7d9f0002-3c4e-4b6a-9f2e-1a2b3c4d5e6f")
DOWNLINK_UUID = UUID("7d9f0003-3c4e-4b6a-9f2e-1a2b3c4d5e6f")

LOG = Path(__file__).parent / "p0_server.log"


def log(msg: str) -> None:
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


async def main() -> int:
    LOG.write_text("", encoding="utf-8")
    log("创建 GATT 服务...")

    result = await GattServiceProvider.create_async(SERVICE_UUID)
    if result.error != BluetoothError.SUCCESS:
        log(f"FAIL 服务创建失败: {result.error}")
        return 1
    provider = result.service_provider

    up_params = GattLocalCharacteristicParameters()
    up_params.characteristic_properties = (
        GattCharacteristicProperties.WRITE | GattCharacteristicProperties.WRITE_WITHOUT_RESPONSE
    )
    up_params.write_protection_level = GattProtectionLevel.PLAIN
    up_result = await provider.service.create_characteristic_async(UPLINK_UUID, up_params)
    if up_result.error != BluetoothError.SUCCESS:
        log(f"FAIL 上行特征值: {up_result.error}")
        return 1
    uplink = up_result.characteristic

    down_params = GattLocalCharacteristicParameters()
    down_params.characteristic_properties = GattCharacteristicProperties.NOTIFY
    down_result = await provider.service.create_characteristic_async(DOWNLINK_UUID, down_params)
    if down_result.error != BluetoothError.SUCCESS:
        log(f"FAIL 下行特征值: {down_result.error}")
        return 1
    downlink = down_result.characteristic

    def on_write(sender, args):
        try:
            request = args.get_request_async().get()
            reader = DataReader(request.value)
            data = reader.read_bytes(reader.unconsumed_buffer_length)
            text = bytes(data).decode("utf-8", errors="replace")
            log(f"写入 {len(data)} 字节: {text[:100]}")
            if request.option == GattWriteOption.WRITE_WITH_RESPONSE:
                request.respond()
            # 回显：通知所有订阅客户端
            import asyncio as _aio
            _aio.get_running_loop()  # 仅确认在事件循环线程
        except Exception as e:
            log(f"写入回调异常: {e}")

    uplink.add_write_requested(on_write)

    def on_subscribe(sender, args):
        log("有客户端订阅下行特征值")

    downlink.add_subscribed_clients_changed(on_subscribe)

    adv = GattServiceProviderAdvertisingParameters()
    adv.is_connectable = True
    adv.is_discoverable = True
    provider.start_advertising(adv)
    log(f"广播已启动，状态={provider.advertisement_status}")
    log("等待浏览器连接... (Ctrl+C 退出)")

    try:
        while True:
            await asyncio.sleep(1)
    except KeyboardInterrupt:
        provider.stop_advertising()
        log("已停止")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
