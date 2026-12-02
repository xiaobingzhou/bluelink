# Linux 中心服务端（BlueZ）

与 Win 中心**共用上层协议代码**（frame.py / blob.py / protocol.py），只把 GATT 层换成 Linux BlueZ D-Bus。

## 依赖

```bash
sudo apt install bluez python3-dbus python3-gi
python3 -m pip install dbus-fast   # 或用系统自带的 dbus-python
```

注意：BlueZ 注册 GATT 服务通常需要 root 或 CAP_NET_ADMIN。Linux 开发者需确认权限方案（systemd 服务或 sudo 启动）。

## 运行

```bash
python3 server_bluez.py
```

## 与 Win 版的差异

| 项 | Win | Linux |
|---|---|---|
| GATT 层 | WinRT `GattServiceProvider` | BlueZ D-Bus `org.bluez.GattService1` |
| 广播 | `start_advertising` | `LEAdvertisement` + `org.bluez.LEAdvertisement1` |
| 上行写入 | `write_requested` 回调 | D-Bus `WriteValue` 方法 |
| 下行通知 | `notify_value_async` | D-Bus `PropertiesChanged` + `StartNotify` |
| 上层协议 | 共用 | 共用 |

## 切换流程（与 Win 手动切换）

1. 停掉当前中心的广播（Ctrl+C）
2. 在另一台电脑启动服务端，开始广播同一 Service UUID
3. 客户端断链后自动重连到新中心
4. 同一时刻只运行一个中心

## 待验证（需在 Linux 实机）

- BlueZ 版本对 GATT 服务的支持（BlueZ 5.40+）
- 广播是否被系统蓝牙服务占用
- 权限（root / CAP_NET_ADMIN）
