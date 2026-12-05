# BlueLink —— 纯蓝牙多端文本/文件同步

Win / Linux / Android 手机 / Android 平板四台设备，只用蓝牙互通文本和文件，不走局域网、不连外网。

## 公网地址（PWA）

- GitHub Pages：https://xiaobingzhou.github.io/bluelink/
- 源码仓库：https://github.com/xiaobingzhou/bluelink ／ https://gitee.com/xiaobingzhou/bluelink

手机用任意网络打开该地址即可（首次加载后 PWA 离线可用），数据全程走蓝牙。

PWA 和控制台底部都提供「GitHub 项目 / GitHub Pages 网页版」入口，放在发送区下方，避免打断连接和发送主流程。

如果安装到桌面后仍显示旧的 BlueLink 图标，卸载应用/清除站点数据后重新安装即可（浏览器会缓存安装时的图标）。

## 下载即用（Windows 中心）

从 [Releases](https://github.com/xiaobingzhou/bluelink/releases/latest) 下载
`bluelink-server-<版本>-windows-x64.zip`，解压到可写目录，双击 `start.bat`。

- 自带 CPython 3.12 + WinRT + cryptography，**不需要安装 Python / Node.js**，也不需要联网。
- 首次启动自动生成自签 HTTPS 证书；Windows 防火墙提示时允许「专用网络」。
- 自动打开本机控制台 `https://localhost:9443/console`：显示手机地址、二维码、三步连接引导、短名与蓝牙地址。
- 手机与电脑同一 Wi-Fi 仅用于加载页面；文本和文件全程走蓝牙。
- 收件在 `server\inbox`（不过期），待发在 `server\outbox`（上限 200MB，连上自动补发）。
- 首次发文件前先让手机连接一次（服务端按已知设备入队）；纯文本可先发，连接后补历史。
- 中心电脑的蓝牙适配器需要支持 **BLE 4.0+ 外设（广播）角色**；部分台式机 USB 蓝牙棒只支持中心角色。
- BLE 广播失败时中心不会退出：本机控制台仍可打开，并显示具体原因和排错步骤。
- 启动前自检：`start.bat --doctor` 或 `runtime\python.exe server\server.py --doctor`。

> 独立前端 zip 不再随 Release 发布：中心包已包含 `client/web/dist`，公网 PWA 由 GitHub Pages 提供。

### 发布包说明

Release 提供 **Windows x64** 和 **Linux x86_64** 包：

- `bluelink-server-<版本>-windows-x64.zip`：Windows Server（中心），含蓝牙服务端、PWA、控制台和运行时。
- `bluelink-client-<版本>-windows-x64.zip`：Windows GUI Client，含 WinRT 传输和 tkinter 界面。
- `bluelink-server-<版本>-linux-x64.tar.gz`：Linux Server（免安装，自带 Python 运行时）。
- `bluelink-client-<版本>-linux-x64.tar.gz`：Linux GUI Client（免安装，自带 Python + Tk）。

Linux 包解压后直接运行（系统需要 `bluez` / `dbus`）：

```bash
tar -xzf bluelink-server-<版本>-linux-x64.tar.gz
cd bluelink_server && sudo ./start.sh
```

```bash
tar -xzf bluelink-client-<版本>-linux-x64.tar.gz
cd bluelink_client && ./start.sh
```

Release 目前只提供 x86_64；源码已支持 ARM64（aarch64）构建，并已在 QEMU 模拟环境验证打包、Tk 和假 BlueZ 闭环，ARM64 发布资产待后续版本。

### Windows GUI 客户端（免证书）

下载 `bluelink-client-<版本>-windows-x64.zip`，解压双击 `start.bat`：原生窗口，
不需要管理员/Python/Node/HTTPS 证书。点「扫描」选择附近的服务端（也可手填蓝牙 MAC），
选中后会记住上次服务端。收件自动保存到 `client/inbox/`。配置见 `client/config.json`。
点窗口顶部的「设备名：…」可改名，其他设备会同步看到。启动前自检：`runtime\python.exe client\client.py --doctor`。

### Linux GUI 客户端

优先下载 Release 里的 `bluelink-client-<版本>-linux-x64.tar.gz`，解压运行：

```bash
tar -xzf bluelink-client-<版本>-linux-x64.tar.gz
cd bluelink_client && ./start.sh
```

源码运行（开发/非 x86_64）：
```bash
sudo apt install python3-tk dbus
pip3 install -r client/requirements-linux.txt
cd client && ./start.sh
```
同样填服务端蓝牙 MAC（`AA:BB:CC:DD:EE:FF`）。注意：单块适配器不能自连，
所以 Linux 客户端不能跑在 Linux 服务端同一台机器上。

## 架构（Server / Client）

```
Server（Win 或 Linux，同一时刻一台）
├── BLE GATT 服务端：文本 + ≤20MB 文件（共用 server/shared/hub.py）
├── HTTPS :9443：PWA（手机/平板）+ 本机控制台 + 本机 API
├── 身份/名册/投递游标/回执/文件作业（协议 v2）
└── inbox/outbox/transfers

Client（三种形态，同一套协议 v2）
├── Windows 原生 GUI：WinRT + tkinter，解压即用，不需要证书/管理员
├── Linux  原生 GUI：BlueZ D-Bus + tkinter，不需要浏览器
└── PWA：手机/平板浏览器，从 Server 的 HTTPS 加载

任意 Client 都可发给「所有人」（广播）或指定 client_id（私聊）。
消息有 排队→已收→已送达 状态；文件有进度/取消/断点续传。
数据全程走 BLE；Wi-Fi 只用于加载 PWA 页面。
```

不支持 BLE 外设角色的 Windows 电脑只能当 Client，需连接 Linux Server。

文件流向：

- **设备 → 服务端**：文件按作业分片上传，校验后保存到服务端 `inbox/`，不清理、不过期。
- **服务端 → 设备**：控制台上传先落盘，按目标 `client_id` 建下行作业；设备连上后自动续传，总量上限 200MB。
- 文本与文件都存储转发：离线目标重连后回放，发送方看到 accepted/delivered 状态。

BLE 单适配器无法自连，所以本机不走 Web Bluetooth，改走同端口的本机 HTTP 接口；
数据仍然只经过蓝牙，HTTPS 只用于加载页面和本机操作。

## 目录

| 路径 | 内容 | 本机验证状态 |
|---|---|---|
| `shared/` | 协议常量、消息/名册/作业模型、帧编解码、证书生成（四端共用） | ✅ |
| `server/shared/` | v2 服务端中枢 `hub.py`（身份/名册/队列/回执/作业/历史） | ✅ |
| `server/win/` | Win Server（WinRT GATT + HTTPS + SPP） | ✅ 已跑通 |
| `server/linux/` | Linux Server（BlueZ GATT + HTTPS + inbox/outbox） | ✅ 假 D-Bus 通过；⚠️ 真实适配器待测 |
| `client/` | GUI 客户端核心 + WinRT/BlueZ 传输层 + tkinter UI | ✅ Windows 真机 BLE 通过；Linux 真机待测 |
| `client/web/` | PWA 网页客户端（Vite + vite-plugin-pwa） | ✅ 构建通过 |
| `android_app/` | Android SPP 大文件 App 源码 | ⚠️ 未编译（无 SDK） |
| `packaging/` | build_server.py / build_client.py + 包内模板 | ✅ 构建通过 |
| `tests/conformance/` | v2 服务端/客户端一致性场景集 | ✅ |

## 已验证（本机 Win）

1. **P0 普通权限 BLE 广播**：`server/win/p0_verify.py` PASS（无需管理员、不装软件）
2. **P0 自连不可行**：`server/win/p0_selfscan.py` 扫描不到自身广播 → 采用本机接口
3. **帧编解码/多端隔离**：`server/win/test_frame.py` 全过（不同设备 msg_id 都从 0 开始不串）
4. **协议 v2 服务端中枢**：`tests/conformance/test_v2_hub.py` 覆盖身份/名册/广播/定向/回执/离线回放/认证/版本/文件作业
5. **协议 v2 客户端 core**：`tests/conformance/test_v2_client.py` 覆盖 hello/roster/文本回执/文件收发
6. **单端口 HTTPS**：本机控制台 `/console`、手机 PWA `/`、PWA 入口 `/app` 同一端口
7. **本机接口 ACL**：非本机来源与非法 Origin 返回 403；curl 本机请求正常
8. **本机发文本/文件**：文本经中枢入历史并广播；文件进入传输作业，无设备也排队
9. **收文件落盘**：来件校验后保存到服务端 inbox；客户端保存到本地 inbox
10. **PWA 构建**：`client/web/npm run build` 生成 sw.js + manifest
11. **Windows Server/Client 包**：自带 CPython 3.12.10 + 依赖，解压双击 `start.bat` 可启动/导入
12. **假 GATT 自测**：`server/win/test_ble_startup.py` 覆盖 WinError 316、预检失败、广播成功、单实例
13. **Linux 假 BlueZ 自测**：Docker 容器 + 私有 D-Bus + 假 `org.bluez`，验证 v2 HELLO/名册/文本投递、缺少 BlueZ 时中文报错
14. **多客户端模拟**：`test_v2_hub.py` 内模拟两台设备，验证广播合并、定向投递、离线回放、文件存储转发
15. **真实手机端到端**：Windows Server + 手机 PWA 的 BLE 发现/连接/文本收发已确认
16. **ARM64 模拟**：QEMU aarch64 下构建 Server/Client 包，Tk 9.0 与假 BlueZ 闭环通过（未发布资产）
17. **Windows Client ↔ Windows Server 真机 BLE**：连接、文本/心跳保持、重连验证通过（v0.5.1 修复 WinRT 下行通知后确认）

## Linux 模拟测试（Docker，不需要真实蓝牙）

```bash
docker build -f docker/linux-test/Dockerfile -t bluelink-linux-test .
docker run --rm bluelink-linux-test
```

Docker Desktop 的 Linux 虚拟机没有蓝牙硬件，测的是我们这一侧的 D-Bus 接口和协议闭环；
Linux 真实 BlueZ 适配器的手机连接和文件传输仍需 Linux 实机。详见 `server/linux/README.md`。
ARM64 可用 `--platform linux/arm64` 的 QEMU 容器构建并做 Tk/假 BlueZ 验证，但真实蓝牙仍需 aarch64 实机。

## 从源码运行（Windows 中心，开发用）

普通用户直接用上面的免安装包；下面是改代码时的跑法（需要 Python 3.12 + uv）。

```bash
cd server/win
uv run python server.py            # 默认 9443，自动探测 client/web/dist 与证书
uv run python server.py --open     # 启动后自动打开本机控制台
uv run python server.py --doctor   # 启动前自检（适配器/端口/证书/网页产物）
```

启动后：

- **本机控制台**：`https://localhost:9443/console`（也可直接打开 `https://localhost:9443/`）
- **手机页面**：`https://<本机局域网 IP>:9443/`（控制台顶部会显示并支持一键复制）
- **本机接口**：`/send`、`/upload`、`/api/messages`、`/api/reveal`、
  `/api/outbox/delete`、`/api/outbox/redeliver`，仅接受本机来源

参数：

| 参数 | 说明 |
|---|---|
| `--port` | 监听端口，默认 9443 |
| `--static` | PWA 构建产物目录，默认自动探测 `client/web/dist` / `public/` / 同级 `bluelink_frontend/dist` |
| `--cert` / `--key` | 指定 HTTPS 证书，默认自动探测 `client/web/certs` 等 |
| `--open` | 启动后自动打开本机控制台 |
| `--doctor` | 只做启动前自检（蓝牙外设角色、端口、证书、网页产物、二维码） |

首次使用注意：

1. **生成自签证书**：`sh packaging/gen_certs.sh`（需要 openssl，Git Bash 自带；证书已 gitignore）。
   需要手机访问时带上本机局域网 IP：`BLUELINK_IPS="192.168.1.14" sh packaging/gen_certs.sh`。
2. **先构建网页**：`cd client/web && npm run build`（`client/web/dist` 已 gitignore）。未构建时中心仍能启动，但手机页面不可用。
3. **信任自签证书**：首次打开 `https://` 会提示不安全，选择「高级 → 继续访问」。
4. **Windows 防火墙**：首次启动会弹窗，请允许「专用网络」，否则手机打不开页面。
5. **端口被占用**：会提示换端口，例如 `uv run python server.py --port 9444`。

大文件（>20MB）：先配对，`uv add pybluez` 后运行 `uv run python spp_server.py`。

## 网页客户端

**正常使用**：不用单独启动网页服务，中心进程已经在 9443 同时提供 PWA 和本机控制台。

**开发模式**：

```bash
cd client/web
npm run dev        # HTTPS 开发服务器 8443（自签证书）
npm run build      # 产出 dist/，含 PWA
```

**独立前端包**：不再随 Release 发布；仓库里的 `packaging/` 只用于开发预览。
手机页面由中心进程在 9443 提供，公网 PWA 由 GitHub Pages 提供；
独立前端包需要机器上已安装 Python 或 Node.js，证书不能代替运行时。

**浏览器要求**：Android 用 Chrome（推荐），部分厂商浏览器和 Edge 移动版没有 Web Bluetooth；
iPhone/iPad 需用 Bluefy；Linux Chrome 需先在 `chrome://flags/#enable-web-bluetooth` 开启。
页面启动时会检测，不支持则直接禁用连接按钮并给出提示。

## 已修复的关键 bug

- BLE 写回调用 `DataReader(IBuffer)` 导致 `E_NOINTERFACE`，改为 `bytes(request.value)`
- blob 只转发最后一片，改为逐片转发
- 中心收到文件不落盘，现保存到 `server/win/inbox/`（重名自动加序号），控制台显示绝对路径
- 收件卡片重复提供「下载」造成“文件还要再下载一次”的误解；已去掉，改为打开文件夹/复制路径
- 无设备时发文件直接 409 且文件被丢弃；现在先存 `server/win/outbox/`，设备连上后自动补发
- 补发复用旧 message id 会被服务端和客户端去重吞掉；现在每次投递生成唯一 id
- PWA 按文件名找文件卡，同名/重发会串卡；现在按 `blob_id` 索引，并保留手动下载按钮
- 新增历史同步：中心保留最近 10 条，客户端重连/握手时补发
- 中心从不主动发心跳，客户端 9 秒收不到下行就误判断线、每 10 秒重连一次；现中心每 3 秒下行 `hb`
- 未连接时点发送仍画气泡（假成功）；现在发送失败会提示且不写本地气泡
- 上行写入未 await、异步失败被吞；现在逐帧 await，断链立即报错并中止文件分片
- 首次连接 Windows BLE 外设常失败一次；`gatt.connect` + 服务发现现在自动重试 3 次
- 订阅事件可能漏发（中心重启后手机只发心跳、收不到下行）；心跳循环每 3 秒同步一次订阅者
- Edge/移动浏览器底部工具栏遮住输入框；改用 `100dvh` + `safe-area-inset-bottom`
- 不支持 Web Bluetooth 的浏览器点连接才抛 TypeError；现在打开页面即提示并禁用连接
- BLE 广播启动失败（WinError 316/适配器不支持外设角色）会让中心直接退出；现在预检 + 重试 + 降级，控制台显示原因
- 重复双击会启动第二个中心抢广播；现在单实例互斥，提示先关闭旧窗口/残留 `python.exe`
- Windows Client 特征查找误用了带 cache-mode 的 `get_characteristics_async`，连接报 `'UUID' object cannot be interpreted as an integer`；改用 `get_characteristics_for_uuid_async`
- Windows Client 下行通知误取 `GattValueChangedEventArgs.value`（实际只有 `characteristic_value`），所有通知静默失败，表现为连上后约 10 秒心跳超时；已修正并加回归测试

## 真机验证清单（发布门槛）

1. 启动中心：发布包双击 `start.bat`，或源码 `cd server/win && uv run python server.py`；
   日志出现 BLE 广播与 `https://localhost:9443/console`
2. 本机打开 `https://localhost:9443/console`，信任证书；确认显示「BLE 广播中 · 在线 0 台」和手机地址
3. 手机 Chrome 打开控制台显示的地址 → 信任自签证书 → 「连接中心」选择电脑；控制台变为「在线 1 台」
4. 手机发文本 / 文件 → 控制台先显示「接收中 x%」，完成后出现文件卡片；卡片显示
   `server/win/inbox/` 绝对路径，「打开文件夹」能在资源管理器定位，**不需要再点下载**
5. 控制台发文本 → 手机收到；控制台发 100KB 文件 → 进度走完，手机 PWA 自动下载且 SHA 通过
6. 没有设备在线时：发文本提示「已存入历史」；发文件返回 202 并进入「待发送文件」，
   手机连接后自动收到；重连不重复下载
7. 手机浏览器打开 `https://<IP>:9443/api/messages` → 403
8. 手机断开重连 → 收到最近 10 条历史；第二台设备同时在线时互不串流，且待发送文件按设备分别送达
9. 控制台「重发」「删除」待发送文件生效；重启中心后队列仍在

## 仍需你/开发者完成的部分

| 项 | 原因 |
|---|---|
| Linux/UOS 真机端到端 | Windows Server + 手机已确认；Linux/UOS 的真实 BlueZ、手机连接、文件传输仍需实机 |
| Android App 编译 | 本机无 Android SDK |
| SPP 实测 | 需适配器支持 RFCOMM 监听（部分 Win 蓝牙不支持） |

## 日志与排查

- Windows Server：`server\server.log`；Windows/Linux Client：`client\client.log`；Linux Server：`server/linux/server.log`。
- 单个日志约 1MB 封顶，写满后转存为 `.1`，每个程序最多保留两个文件（约 2MB）。
- 日志只记录连接、状态、投递和错误，不写聊天正文或文件内容；排查问题先看这里。

## 文档

- 技术规格与实施计划：`docs/tech-spec.md`
- 协议冻结版：`docs/protocol.md`
- 开发交接（持续更新）：`docs/handoff.md`
- UOS 真机验证交接：`docs/handoff-uos-2026-12-04.md`
