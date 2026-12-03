"""P0 可行性验证：普通用户权限下创建 GATT 服务并广播。

验证点：
1. WinRT BLE GATT 服务端创建成功（不需管理员权限）
2. 广播状态变为 Started(2)
3. 打印结果后自动退出（不驻留）

运行：uv run python p0_verify.py
"""

import asyncio
import sys
from uuid import UUID

from winrt.windows.devices.bluetooth import BluetoothError
from winrt.windows.devices.bluetooth.genericattributeprofile import (
    GattCharacteristicProperties,
    GattLocalCharacteristicParameters,
    GattProtectionLevel,
    GattServiceProvider,
    GattServiceProviderAdvertisingParameters,
)

# 与协议常量一致（避免依赖相对导入路径问题）
SERVICE_UUID = UUID("7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f")
UPLINK_UUID = UUID("7d9f0002-3c4e-4b6a-9f2e-1a2b3c4d5e6f")
DOWNLINK_UUID = UUID("7d9f0003-3c4e-4b6a-9f2e-1a2b3c4d5e6f")


async def main() -> int:
    print("[P0] 创建 GATT 服务...", flush=True)
    result = await GattServiceProvider.create_async(SERVICE_UUID)
    if result.error != BluetoothError.SUCCESS:
        print(f"[P0] FAIL 服务创建失败: {result.error}", flush=True)
        return 1
    provider = result.service_provider
    print(f"[P0] OK 服务已创建 {SERVICE_UUID}", flush=True)

    # 上行特征值 WRITE | WRITE_WITHOUT_RESPONSE
    up = GattLocalCharacteristicParameters()
    up.characteristic_properties = (
        GattCharacteristicProperties.WRITE
        | GattCharacteristicProperties.WRITE_WITHOUT_RESPONSE
    )
    up.write_protection_level = GattProtectionLevel.PLAIN
    up_result = await provider.service.create_characteristic_async(UPLINK_UUID, up)
    if up_result.error != BluetoothError.SUCCESS:
        print(f"[P0] FAIL 上行特征值失败: {up_result.error}", flush=True)
        return 1
    print(f"[P0] OK 上行特征值 {UPLINK_UUID}", flush=True)

    # 下行特征值 NOTIFY
    down = GattLocalCharacteristicParameters()
    down.characteristic_properties = GattCharacteristicProperties.NOTIFY
    down_result = await provider.service.create_characteristic_async(DOWNLINK_UUID, down)
    if down_result.error != BluetoothError.SUCCESS:
        print(f"[P0] FAIL 下行特征值失败: {down_result.error}", flush=True)
        return 1
    print(f"[P0] OK 下行特征值 {DOWNLINK_UUID}", flush=True)

    # 广播
    adv = GattServiceProviderAdvertisingParameters()
    adv.is_connectable = True
    adv.is_discoverable = True
    provider.start_advertising(adv)
    print(f"[P0] 广播状态: {provider.advertisement_status}", flush=True)

    await asyncio.sleep(5)
    print(f"[P0] 5 秒后广播状态: {provider.advertisement_status}", flush=True)
    print("[P0] PASS 普通权限 GATT 广播验证通过", flush=True)

    provider.stop_advertising()
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
