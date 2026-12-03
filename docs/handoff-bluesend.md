# Linux 版蓝牙文本传输工具 —— 需求交接

## 一、背景与硬约束

现成工具 BlueSend（https://github.com/HaujetZhao/BlueSend）只支持 Windows，架构决定了它无法在 Linux 上运行。需要在 Linux 上开发对应版本，参考 BlueSend 的协议实现互通。

**硬约束（不可妥协）：**

- **只用蓝牙（BLE）通信，不走局域网、不连外网。** 所有「传文件走局域网」「用 LOCALSend/Barrier 之类工具」的方案都不接受。
- 目标环境是 **Linux（含统信等发行版）**，要与 Windows 机器双向传文本。
- Linux 端要 **解压免安装**（绿色版 / AppImage 形式），类似 BlueSend Windows 版解压即用、删目录即卸载。

## 二、需求清单

1. **Linux → Win**：Linux 上打字，文字实时出现在 Windows 光标处；剪贴板双向推送/拉取。
2. **Win → Linux**：Windows 上打字，文字出现在 Linux 光标处；剪贴板双向同步。
3. **多客户端可连**：手机 + Linux 可同时连到同一台 Windows（连接层支持，但见「已知缺陷」）。
4. **协议兼容**：复用 BlueSend 的 UUID 和帧格式，使现有手机网页端、Windows 端能直接连 Linux 版，无需改动两端。
5. 不需要传文件（蓝牙通道本身没有文件传输能力）。

## 三、BlueSend 参考实现要点（开发者必读）

### 3.1 角色与通道

- **Windows 端 = BLE GATT 服务端（peripheral）**：创建 GATT 服务并广播，等客户端连。
- **客户端 = Web Bluetooth 浏览器（central）**：扫描、连接、订阅通知、写入。
- 蓝牙通道承载的消息类型：`text`（打字）、`key`（按键）、`clip`/`pull`（剪贴板推拉）、`bench`（测速）、心跳、`mtu`、`hello`（版本协商）。

### 3.2 协议常量（`core/protocol.py`）

```
SERVICE_UUID  = 7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f
UPLINK_UUID   = 7d9f0002-3c4e-4b6a-9f2e-1a2b3c4d5e6f   # 手机写入，WRITE | WRITE_WITHOUT_RESPONSE
DOWNLINK_UUID = 7d9f0003-3c4e-4b6a-9f2e-1a2b3c4d5e6f   # 电脑通知，NOTIFY
```

- 帧格式：每条上行消息先切片，每片 **4 字节片头（2 字节消息 ID + 2 字节片序号）+ 载荷**；完整消息体是 JSON。
- 下行同理按 MTU 切片后 notify，接收端按帧重组。

### 3.3 关键实现坑（源码注释里的实测经验，务必规避）

1. **ATT 事务应答有线程亲和性**：带响应写必须在写回调所在线程同步 `respond()`，否则 30 秒超时断链；无响应写不能调 `respond()`。
2. **写回调并发乱序**：回调跑在线程池上，投递顺序会颠倒，必须按「消息 ID + 片序号」重组（`UplinkAssembler`），不能按到达顺序拼接。
3. **CCCD 订阅缓存**：Chrome 会缓存订阅状态，服务端重启后 `startNotifications()` 可能直接返回而不写 CCCD，导致收不到通知。客户端要先 `stopNotifications()` 再 `startNotifications()` 强制重写。
4. **MTU 是连接作用域的，不能写死**：分片大小按协商的 MTU 计算，且同一次发送中「步长」和「切片长度」必须用同一快照值。
5. **订阅变化不等于连接边界**：多客户端时一个退订也会触发订阅变化事件，不能因此重置重组器（否则在途消息永远等不到开头的 0）。只有订阅清零才是连接边界。

### 3.4 已知缺陷（Linux 版应修正）

- **多客户端上行串流**：BlueSend 的 `UplinkAssembler` 是全局单例，不按设备隔离；每条连接都从消息 ID `0` 开始编号，收到 `0` 时会清空在途缓冲。手机和 Linux 同时打字会互相冲掉消息。**Linux 版应按设备 ID 隔离上行重组器。**
- **下行分片大小是全局变量**：取最后协商的客户端 MTU，两端 MTU 不同时先连的一端会收到不合适分片。应按客户端分别保存。

## 四、Linux 版技术方案建议

### 4.1 角色选择（推荐：Linux 做服务端 + 复用浏览器客户端）

这样**不必修改现有 Windows 程序**即可实现双向：

- **Linux 做 GATT 服务端（BlueZ via D-Bus）** → Windows 上开 Chrome 打开网页客户端连 Linux 服务端 = **Win → Linux 通**。
- **Linux 上开浏览器客户端连 Windows 的 BlueSend.exe** = **Linux → Win 通**。

注意：Linux Chrome 的 Web Bluetooth **默认关闭**，需在 `chrome://flags/#enable-web-bluetooth` 开启，或用启动参数 `--enable-features=WebBluetooth`。若不想依赖浏览器开关，可在 Linux 版程序里内置一个 GATT 客户端角色直接连 Win 端。

### 4.2 需要替换的 Windows 专属依赖

| Windows 端（BlueSend） | Linux 端替代方案 |
|---|---|
| WinRT `GattServiceProvider` 广播 GATT 服务 | BlueZ D-Bus `org.bluez.GattService` / `LEAdvertisement` |
| `keyboard` 库（`SendInput` 打字） | X11 用 XTEST（`xdotool`/`python-xlib`）；Wayland 需对应协议（注意 Linux 有 X11 和 Wayland 两种会话） |
| `pywin32` 剪贴板 | X11 CLIPBOARD selection / Wayland 对应实现 |
| `pystray` + `ctypes/wintypes` 托盘 | GTK/Qt 系统托盘 |
| PyInstaller 打包 exe | AppImage 或绿色目录 + 启动脚本（满足免安装） |

### 4.3 协议兼容验收

Linux 版必须能与**未修改的** BlueSend Windows 端和手机网页端互通：UUID、帧格式、消息类型、版本/协议号协商都要对齐。

## 五、验收标准

1. Linux 端解压即可运行，无需 installation，蓝牙适配器支持 BLE 外设角色。
2. 手机网页端能扫描到 Linux 版并连接，打字上屏、剪贴板推拉正常。
3. Linux 浏览器连 Windows BlueSend.exe，Linux 打字上屏到 Win，剪贴板双向正常。
4. Windows 浏览器连 Linux 版服务端，Win 打字上屏到 Linux，剪贴板双向正常。
5. 手机 + Linux 同时连接时，两端各自打字不互相冲掉（修正 3.4 的缺陷）。
6. 全程不依赖局域网或外网。

## 六、参考源码位置

- 协议与 UUID：`core/protocol.py`
- 帧重组：`core/frame_codec.py`（`UplinkAssembler`/`Decoder`）
- GATT 服务端与消息分发：`core/server.py`
- 输入注入：`core/text_input.py`
- 剪贴板：`core/clipboard.py`
- 网页客户端（Web Bluetooth）：`client/web/src/ble-client.js`
