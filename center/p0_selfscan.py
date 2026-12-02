"""P0 验证：本机 BLE 扫描器能否发现本机广播的 Service UUID。

若扫描不到自己的广播，说明单适配器无法自连（BLE 无线电不能和自己通信），
则「浏览器连本机 GATT」不可行，中心自身发送改用 localhost 回环接口。

运行：uv run python p0_selfscan.py （需另开一个终端先跑 p0_server.py）
"""

import asyncio
from uuid import UUID

from winrt.windows.devices.bluetooth.advertisement import (
    BluetoothLEAdvertisementWatcher,
    BluetoothLEScanningMode,
)

TARGET = UUID("7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f")


async def main():
    found = asyncio.Event()

    def on_received(sender, args):
        adv = args.advertisement
        for svc in adv.service_uuids:
            try:
                if UUID(svc) == TARGET:
                    print(f"[扫描] 发现目标服务广播！信号 {args.signal_strength_in_dbm} dBm", flush=True)
                    found.set()
            except Exception:
                pass

    watcher = BluetoothLEAdvertisementWatcher()
    watcher.scanning_mode = BluetoothLEScanningMode.ACTIVE
    watcher.add_received(on_received)
    watcher.start()
    print("[扫描] 已启动，监听 12 秒...", flush=True)

    try:
        await asyncio.wait_for(found.wait(), timeout=12)
        print("[P0] 结果：本机可发现自己的广播 → 自连理论上可能", flush=True)
    except asyncio.TimeoutError:
        print("[P0] 结果：12 秒内未发现本机广播 → 单适配器自连不可行，采用 localhost 回环", flush=True)
    finally:
        watcher.stop()


if __name__ == "__main__":
    asyncio.run(main())
