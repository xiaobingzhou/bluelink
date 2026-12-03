# Linux 中心服务端（BlueZ）

与 Win 中心**共用上层协议代码**（frame.py / protocol.py），只把 GATT 层换成 Linux BlueZ D-Bus。

## 当前状态

✅ 最小 BlueZ GATT 层已实现，Docker 假 D-Bus 测试通过（不需要真实蓝牙）：

- `GattManager1.RegisterApplication` 注册 GATT 树
- `GattService1` + 两个 `GattCharacteristic1`（write / notify）
- `LEAdvertisement1` 广播 BlueLink Service UUID + 短名 `BL-xxxx`
- 上行 `WriteValue` → 帧重组 → v2 中枢（身份/名册/文本/文件/回执）
- 下行 `StartNotify` 后通过 `PropertiesChanged(Value)` 发送分片帧
- 单端口 HTTPS：PWA + 本机控制台 + 本机 API，证书自动生成
- `--doctor` 启动前自检（适配器/广播接口/证书/端口/网页产物）

⚠️ 真实 BlueZ 适配器、真实手机连接尚未联调（Docker 假 BlueZ 已覆盖协议/接口）。

## 依赖

```bash
sudo apt install bluez dbus
python3 -m pip install -r requirements.txt   # dbus-fast + cryptography + qrcode
```

注册 GATT 和广播通常需要 **root 或 CAP_NET_ADMIN**。普通用户直连系统总线可能被 BlueZ 的 D-Bus policy 拒绝。

## 运行

```bash
python3 server.py
# 启动前自检：
python3 server.py --doctor
# 适配器不是 hci0 时：
python3 server.py --adapter /org/bluez/hci1
```

可选环境变量：

| 变量 | 说明 |
|---|---|
| `BLUELINK_ADAPTER` | 适配器对象路径，默认 `/org/bluez/hci0` |
| `BLUELINK_DBUS_ADDRESS` | 私有 D-Bus 地址（测试用），默认系统总线 |

启动成功时日志出现：

```
GATT 服务已注册
BLE 广播已启动
等待手机连接...
```

## Docker 模拟测试

Docker Desktop 的 Linux 虚拟机没有蓝牙硬件，不能测真实广播；测试用**私有 D-Bus + 假 `org.bluez`** 验证我们这一侧的 D-Bus 接口和协议闭环。

```bash
# 在仓库根目录
docker build -f docker/linux-test/Dockerfile -t bluelink-linux-test .
docker run --rm bluelink-linux-test
```

测试内容：

1. 假 BlueZ 导出 `/org/bluez/hci0` 的 `GattManager1` / `LEAdvertisingManager1`
2. 校验中心注册的 GATT 树（Service/Uplink/Downlink UUID、write/notify 标志）
3. 校验广播对象（`Type=peripheral`、`ServiceUUIDs`）
4. `StartNotify` → `WriteValue` 发一帧 HELLO → 从 `PropertiesChanged` 收 HELLO_ACK
5. 移除 `org.bluez` 后重启中心，确认给出中文错误并以 1 退出
6. 顺带在容器里跑 `server/win/test_frame.py`、`server/win/test_blob.py`

覆盖不到的部分：真实 BlueZ 的行为差异、内核/适配器的 BLE 外设能力、真实手机连接。

## 与 Win 版的差异

| 项 | Win | Linux |
|---|---|---|
| GATT 层 | WinRT `GattServiceProvider` | BlueZ D-Bus `org.bluez.GattService1` |
| 广播 | `start_advertising` | `LEAdvertisement1` + `LEAdvertisingManager1` |
| 上行写入 | `write_requested` 回调 | D-Bus `WriteValue` |
| 下行通知 | 每客户端 `notify_value_async` | 特征级 `PropertiesChanged`（所有订阅者都收到） |
| 多客户端定向 | 按 conn_id 精确投递 | 暂不支持，按单中心/少量设备设计 |

BlueZ 的 `StartNotify`/`StopNotify` 是特征级事件，拿不到 WinRT 那样的每客户端特征实例。当前实现会让所有订阅者收到同一条通知；客户端可按 `msg.id` 去重。多设备定向投递需要后续在应用层按 `device` 路径过滤。

## 切换流程（与 Win 手动切换）

1. 停掉当前中心的广播（Ctrl+C）
2. 在另一台电脑启动服务端，开始广播同一 Service UUID
3. 客户端断链后自动重连到新中心
4. 同一时刻只运行一个中心

## 待办（需要 Linux 实机）

- 真实 BlueZ 适配器 + 手机联调（适配器需支持 BLE 外设/广播角色）
- 文件传输（blob）与 outbox
- HTTPS 控制台/本机接口
- 多客户端定向投递
- systemd 服务与权限方案（root 或 CAP_NET_ADMIN）
