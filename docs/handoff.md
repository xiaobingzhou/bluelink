# BlueLink 开发交接

先读这份，再读 `docs/protocol.md`（协议 v2 权威）、`docs/tech-spec.md`、`docs/ux-events.md`。
UOS 真机验证的现场执行步骤见 `docs/handoff-uos-2026-12-04.md`。
发布版本以 GitHub Releases 的 latest 为准，提交以 `git log -1` 为准。

## 0. 一句话现状

协议 v2：Server 有 Win / Linux 两套，Client 有 Windows GUI、Linux GUI、PWA 三种形态；文本和文件都走蓝牙存储转发，回执只有 accepted / delivered，不做 read。

四个免安装包已上 GitHub Release：Windows/Linux × Server/Client。Linux 包自带 CPython + Tk，解压即用。真实手机 + Windows Server 的 BLE 端到端已确认可用。

UOS 真机目前验证到：D-Bus、BlueZ 权限、GATT 服务注册都成功，卡在 `LEAdvertisingManager1.RegisterAdvertisement`。诊断补丁 `2707176` 已在 `main`，**不在当前发布资产里**，等待 UOS 复测。

## 1. 硬约束（不可妥协）

- **数据只走蓝牙**：文本/文件不得改走局域网 HTTP、Wi-Fi 直连或外网。Wi-Fi 只用于手机加载 PWA/控制台页面。
- **目标 Windows 电脑没有管理员权限**：不装服务、不改注册表、不重装驱动、不提权。
- 发布包不得包含任何私钥（`.pem/.pfx/.key`）；历史 v0.3.0 的 zip 含 `key.pem`，绝不能上传。
- 删除/覆盖已发布 release、资产或 tag 前必须让用户确认。
- 功能做减法：优先用现有能力组合，不轻易扩大平台。
- 协议 v2 是 clean break，不做旧字段兼容 shim。
- 目录统一 `server/` / `client/`，不要改回 `center`。

## 2. 仓库与发布状态

| 项 | 值 |
|---|---|
| GitHub | https://github.com/xiaobingzhou/bluelink |
| Gitee | https://gitee.com/xiaobingzhou/bluelink（已同步 `main` + `v0.5.0`，remote 用 SSH） |
| 分支 | `main`（HEAD 以 `git log -1` 为准）；Linux 修复提交 `2707176` |
| 发布 tag | `v0.5.0` → `ee95cec` |
| Release | https://github.com/xiaobingzhou/bluelink/releases/tag/v0.5.0（latest） |
| GitHub Pages | https://xiaobingzhou.github.io/bluelink/（已部署 `main`） |

### v0.5.0 资产（已逐个核对 GitHub digest）

| 资产 | 字节 | sha256 |
|---|---:|---|
| `bluelink-server-v0.5.0-windows-x64.zip` | 15,877,724 | `3e9553b708f48460433f57b6f1911a220c3edf8b244b9505cf2a7bdcc1c1422d` |
| `bluelink-client-v0.5.0-windows-x64.zip` | 15,021,032 | `1856ae06c004654e05c5c43c92b01b4cd2631420d861e67173457cb5bb4d1171` |
| `bluelink-server-v0.5.0-linux-x64.tar.gz` | 40,940,545 | `e0db5a673a61c2a3c9437ea23e52c9b61bf031f090e2e15d7a99223a36a0ffb3` |
| `bluelink-client-v0.5.0-linux-x64.tar.gz` | 36,358,689 | `a7cf6166015cf6dc7d062bf9d886daebf3ee04400de2303148fe0379f3085bd4` |

- 四个资产都由 v0.5.0 tag（`ee95cec`）的 Actions 构建；`main` 之后的 `2707176` 只改了 Linux `server.py`，没有重新打包。
- 下载走代理：`https://v4.gh-proxy.org/https://github.com/...`。
- 后续修复请发 **下一个 patch 版本**，不要移动已发布的 `v0.5.0` tag。

### 当前未发布的本地修复包（仅用于真机验证，不是 Release）

| 包 | sha256 |
|---|---|
| `build/bluelink-client-v0.5.0-windows-x64-fix4.zip` | `7d7a6423f5e48420ae22b99ce30f0c565a85c6ab7cf9635f7e4c80095e466827` |
| `build/bluelink-server-v0.5.0-windows-x64-fix4.zip` | `99151e62c15bda513f1c159152996f57d2820d3f56fe435aef4c14cd6b2eecd1` |

- fix4 Client 含 WinRT 下行通知修复（`characteristic_value`）、通知 handler 保活、`client.log`。
- fix4 Server 含 `server.log`、控制台自定义设备名显示、控制台/PWA 的 GitHub 项目与 Pages 入口。
- 真机验证通过后，再统一重打四包并发下一个 patch 版本；不要用这些本地包覆盖 v0.5.0 Release。

## 3. 包结构与运行时

### Windows Server（`bluelink-server-*-windows-x64.zip`）

```text
bluelink_server/
  start.bat
  runtime/            # CPython 3.12.10 embeddable + 依赖
  server/server.py    # WinRT GATT + HTTPS + ACL
  server/shared/      # v2 中枢 hub.py
  shared/             # 协议/帧/模型/证书
  web/dist/           # PWA 构建产物
  gen_certs.py
  README.txt / VERSION.txt
```

### Windows Client（`bluelink-client-*-windows-x64.zip`）

```text
bluelink_client/
  start.bat
  runtime/
  client/             # core.py / ui_tk.py / transport_winrt.py
  shared/
  README.txt / VERSION.txt
```

### Linux Server（`bluelink-server-*-linux-x64.tar.gz`）

```text
bluelink_server/
  start.sh
  runtime/            # CPython 3.12.16（python-build-standalone）+ Tk 9.0
  server/linux/server.py
  server/shared/      # hub.py / doctor.py / guide.py
  server/win/viewer.html
  shared/
  client/web/dist/
  README.txt / VERSION.txt
```

### Linux Client（`bluelink-client-*-linux-x64.tar.gz`）

```text
bluelink_client/
  start.sh
  runtime/
  client/             # core.py / ui_tk.py / transport_bluez.py
  shared/
  README.txt / VERSION.txt
```

运行时要点：

- Windows 用 embeddable CPython 3.12.10；`python312._pth` 必须包含 `..\server` 与 `..\shared`。
- Linux 用 `python-build-standalone` CPython 3.12.16 + Tk 9.0，依赖强制 manylinux2014 轮子。
- Linux 依赖：`dbus-fast==5.2.0`、`cryptography==46.0.3`（兼容 Debian 10 / UOS 20 的 glibc 2.28）、`qrcode==8.2`。
- Release 目前只提供 x86_64；源码已支持 `--arch arm64` / `manylinux2014_aarch64`，并已在 QEMU arm64 下构建、跑通 Tk 与假 BlueZ 闭环。尚未发布 ARM64 资产。

## 4. 协议 / 数据流（v2）

- 会话：公共频道 `dst='*'` + 每个 peer 的私聊；广播收件人 = 发送时刻的名册快照。
- 身份：`client_id` + 可改名 `name`；服务端短名 `BL-xxxx` 由 `server_id` 的 sha256 前 4 位十六进制派生。
- 投递：服务端存储转发；文本/文件都有 `accepted` 与 `delivered` 回执；不做 read；离线目标重连后按 `delivery_seq` 回放。
- 文件：≤20MB；上行分片到服务端 `inbox/`，下行作业在 `outbox/`（上限 200MB），支持 SHA256 校验与断点续传。
- 认证：默认 `open`，`--auth token` 可切配对码。
- 帧：6 字节帧头 + 按连接隔离的 `UplinkAssembler`；下行 `PropertiesChanged(Value)` 分片。
- 心跳：服务端每 3 秒下行 `hb`，客户端 9 秒收不到判离线。

## 5. 各端状态

### Windows Server（`server/win/`）

- WinRT GATT 服务端；文本 + 文件；单端口 HTTPS（控制台 `/console` + PWA + 本机 API）。
- 单实例互斥、BLE 预检、广播重试 3 次、失败降级：`ble_error` 显示在控制台红色错误条。
- `--doctor` 检查适配器外设角色、端口、证书、网页产物、二维码。
- 已在本机真机跑通（适配器支持外设角色时）。
- 控制台消息发送者按名册显示自定义设备名；本机标题显示 `--name`（默认 BlueLink）。
- 运行日志：`server/server.log`。

### Windows Client（`client/` + WinRT）

- 原生 tkinter 窗口，不需要管理员/证书；扫描或手填服务端 MAC。
- 本地回显、消息状态/重试、文件进度/取消、历史“已发送”、会话过滤、复制。
- 顶部点设备名可改名，`config.json` 持久化并广播 `profile`。
- 下行通知取 `GattValueChangedEventArgs.characteristic_value`；事件 handler 和 token 由 transport 持有，断开时先 `remove_value_changed` 再关设备。
- 运行日志：`client/client.log`。
- `b70892f` 修复：`GattValueChangedEventArgs` 只有 `characteristic_value`；之前误用 `.value`，所有下行通知静默失败，表现为连上后约 10 秒心跳超时。

### Linux Server（`server/linux/`）

- BlueZ D-Bus：`GattService1` + write/notify 两个 `GattCharacteristic1` + `LEAdvertisement1`。
- `WriteValue` → 帧重组；`StartNotify`/`StopNotify`；`PropertiesChanged(Value)` 下行。
- HTTPS :9443：PWA + 本机控制台 + 本机 API；`inbox/outbox/transfers`、`state.json`。
- `flock` 单实例、`--downlink-chunk`、`--auth open|token`、`--doctor`。
- `2707176` 修复：doctor/地址读取的 D-Bus destination 由对象路径改为 `org.bluez`；适配器未上电自动 `power on`；广播失败打印 `Powered/SupportedInstances/ActiveInstances`。
- Docker 假 BlueZ 全闭环通过；**真实适配器广播仍待 UOS 复测**。

### Linux Client（`client/` + BlueZ）

- BlueZ + tkinter，与 Windows 客户端共用 `client/core.py` 和 `shared/`。
- 已用 Ubuntu 20.04 + Xvfb 验证 Tk 9.0 根窗口和 `test_ui_tk.py`。
- 单块适配器不能自连：Linux 客户端不能和 Linux 服务端跑在同一台机器。

### PWA（`client/web/`）

- Vite + Web Bluetooth，由 GitHub Pages 和中心 9443 同时提供。
- 已支持本地回显、消息状态/重试、文件进度/取消、会话过滤、复制、改名、`icon.svg`。
- `npm run build` 产出 `dist/`（gitignore）；Pages workflow 自动构建部署。
- PWA 与控制台底部都有 GitHub 项目 / GitHub Pages 入口，放在发送区下方，保持主流程优先。

### Android

- `android_app/` 只是 >20MB SPP 大文件客户端源码，未编译（本机无 Android SDK），未实测。

## 6. 验证状态

已通过：

- 四个 v0.5.0 资产与 GitHub Release `digest` 完全一致。
- CI Linux Server 包（Ubuntu 20.04）：导入、`--doctor`（裸容器仅 D-Bus 一项 `[X]`）、证书生成、`ssl.load_cert_chain`。
- **v0.5.0 Linux Server 发布包本体**：用假 BlueZ 跑通 GATT 树/广播注册/HELLO_ACK/名册/文本投递/`StartNotify`/缺少 BlueZ 错误退出（解释器用包内 `runtime/bin/python3`）。
- CI Linux Client 包（Ubuntu 20.04 + Xvfb）：Tk 9.0 根窗口、`tests/conformance/test_ui_tk.py`。
- **真实手机 + Windows Server（PWA）**：BLE 发现/连接/文本端到端已确认可用。
- **ARM64（aarch64）**：源码已支持 `--arch arm64` / `manylinux2014_aarch64`；在 QEMU arm64 容器里构建 Server/Client 包，Server 依赖+证书+SSL、Client Tk 9.0 + `test_ui_tk.py`、假 BlueZ 全闭环均通过。
- Docker 假 BlueZ：GATT/广播注册/HELLO/名册/文本投递/缺少 BlueZ 错误退出（`2707176` 后重跑通过）。
- `test_v2_hub.py`、`test_v2_client.py`、`test_web_client.mjs`、`server/win/test_ble_startup.py`、`server/win/test_frame.py`。
- `test_winrt_transport.py` 用假 WinRT 对象验证：特征查找走 `get_characteristics_for_uuid_async`，通知取值走 `characteristic_value`，并验证 handler/token 保留与断开时移除。
- 客户端/服务端 `--doctor` 实测会生成 `client.log` / `server.log`；1MB 轮转单测通过。
- GitHub Pages 已部署；`icon.svg` 返回 200。

未验证 / 待办：

- **Windows Client ↔ Windows Server 真实 BLE 双向**：本次修了 WinRT 下行通知取值；还需在两台真机上跑文本/文件/心跳重连确认。
- UOS 真机 BLE 广播能否注册成功（当前卡点）。
- Linux/UOS Server + 手机 PWA 的完整端到端（Windows Server 已确认）。
- ARM64 发布资产尚未发布（构建与模拟验证已完成）。
- 真实 BlueZ 适配器的文件传输、断点续传、多设备隔离。

## 7. Windows 目标电脑的硬件限制（重要）

那台无管理员权限的 Windows 电脑日志：

```text
蓝牙适配器: 001A7DDA7111 LE=True 外设角色=False 无线电=开
BLE 广播未启动：蓝牙适配器不支持 BLE 外设（广播）角色
```

- `LE=True` 只代表支持 BLE 中心/客户端；`外设角色=False` 代表不能广播，手机搜不到它。
- `WinError 316`（`设备不支持命令功能`）就是它；当前驱动 + 普通权限下没有软件解。
- **不要尝试提权改驱动/服务/注册表。**
- 当前版本起这台机器可以直接装 **Windows Client**，连接另一台 Linux Server；这正好绕开它不能广播的限制。

可行路径（按推荐顺序）：

1. 这台机器跑 Windows Client，UOS/Linux 机器跑 Linux Server。
2. 换一台 `外设角色=True` 的 Windows 电脑当 Server。
3. 换明确支持 BLE 4.0+ 外设角色的 USB 适配器（买前确认公司电脑允许）。
4. 只读确认多适配器：`Get-PnpDevice -Class Bluetooth | Format-Table FriendlyName, InstanceId, Status`。

## 8. 常用命令

### 源码运行（Windows Server，开发）

```bash
cd server/win
uv run python server.py            # 默认 9443
uv run python server.py --doctor
uv run python server.py --open
```

### 测试

```bash
python tests/conformance/test_v2_hub.py
python tests/conformance/test_v2_client.py
python tests/conformance/test_ui_tk.py
python tests/conformance/test_winrt_transport.py   # Windows，需 winrt；可用客户端包内 runtime
node tests/conformance/test_web_client.mjs
uv run python server/win/test_ble_startup.py
uv run python server/win/test_frame.py
```

### Linux 假 BlueZ（不需要真实蓝牙）

```bash
docker build -f docker/linux-test/Dockerfile \
  --build-arg BASE_IMAGE=swr.cn-north-4.myhuaweicloud.com/ddn-k8s/docker.io/library/python:3.12-slim \
  -t bluelink-linux-test .
docker run --rm bluelink-linux-test
```

容器 CMD 会跑：假 BlueZ 回环 + `test_frame.py` + `test_v2_hub.py` + `test_v2_client.py`。

### 构建发布包（仓库根目录）

```bash
# Windows（需要先 npm run build 生成 client/web/dist）
python packaging/build_server.py --tag vX.Y.Z \
  --out build/bluelink-server-vX.Y.Z-windows-x64.zip \
  --index-url https://pypi.tuna.tsinghua.edu.cn/simple
python packaging/build_client.py --tag vX.Y.Z \
  --out build/bluelink-client-vX.Y.Z-windows-x64.zip

# Linux x86_64（在 Linux/Docker 里跑；python-tar 是 python-build-standalone）
python packaging/build_linux_server.py --tag vX.Y.Z \
  --python-tar build/linux-cache/python-linux.tar.gz \
  --out build/bluelink-server-vX.Y.Z-linux-x64.tar.gz
python packaging/build_linux_client.py --tag vX.Y.Z \
  --python-tar build/linux-cache/python-linux.tar.gz \
  --out build/bluelink-client-vX.Y.Z-linux-x64.tar.gz

# Linux ARM64（aarch64 运行时；脚本会自动选 manylinux2014_aarch64）
python packaging/build_linux_server.py --tag vX.Y.Z --arch arm64 \
  --python-tar build/linux-cache/python-linux-aarch64.tar.gz \
  --out build/bluelink-server-vX.Y.Z-linux-arm64.tar.gz
python packaging/build_linux_client.py --tag vX.Y.Z --arch arm64 \
  --python-tar build/linux-cache/python-linux-aarch64.tar.gz \
  --out build/bluelink-client-vX.Y.Z-linux-arm64.tar.gz
```

ARM64 没有真机时可以用 Docker QEMU 模拟（能验证打包、Tk、假 BlueZ；不能验证真实蓝牙硬件）：

```bash
docker run --rm --platform linux/arm64 -v "$PWD:/work" -w /work \
  docker.m.daocloud.io/library/python:3.12-slim-bookworm \
  python packaging/build_linux_server.py --tag vX.Y.Z --arch arm64 \
    --python-tar build/linux-cache/python-linux-aarch64.tar.gz \
    --out build/bluelink-server-vX.Y.Z-linux-arm64.tar.gz
```

- 华为 SWR 镜像多数只有 amd64；arm64 镜像用 `docker.m.daocloud.io` 拉取。
- 构建脚本的 `--wheel-platform` 默认按当前机器选择；交叉组装时可显式指定。

### 发布流程

```bash
TAG=vX.Y.Z
git push github main
git push origin main
git tag -a "$TAG" -m "BlueLink $TAG: ..."
git push github "$TAG"
git push origin "$TAG"
```

- tag 触发 `.github/workflows/release.yml`：Windows job 先建 release，Linux job 再上传两个 tar.gz。
- workflow 已设 `PYTHONUTF8=1`，避免 Windows runner 非 UTF-8 控制台打印中文崩溃。
- 发布后核对：

```bash
curl -s https://api.github.com/repos/xiaobingzhou/bluelink/releases/tags/vX.Y.Z
```

### 下载加速

```text
https://v4.gh-proxy.org/https://github.com/xiaobingzhou/bluelink/releases/download/vX.Y.Z/<asset>
```

## 9. 关键文件地图

| 路径 | 内容 |
|---|---|
| `shared/protocol.py` | 协议 v2 常量（UUID、消息类型、错误码、上限） |
| `shared/frame.py` | 6 字节帧头 + 按连接隔离的 `UplinkAssembler` |
| `shared/models.py` | v2 消息/名册/作业/会话模型 |
| `server/shared/hub.py` | v2 中枢（身份/名册/队列/回执/作业/历史/持久化） |
| `server/shared/doctor.py` | Win/Linux 共用 doctor 报告 |
| `server/shared/guide.py` | 控制台二维码（纯 SVG） |
| `server/win/server.py` | Win Server（WinRT GATT + HTTPS + ACL） |
| `server/win/viewer.html` | 本机控制台（含 BLE 错误条） |
| `server/win/test_ble_startup.py` | 假 WinRT GATT 自测（不进发布包） |
| `server/linux/server.py` | Linux Server（BlueZ GATT + HTTPS） |
| `server/linux/requirements.txt` | `dbus-fast==5.2.0` 等 |
| `client/core.py` | 客户端核心（状态机/队列/作业/回执） |
| `client/ui_tk.py` | tkinter 界面 |
| `client/transport_winrt.py` / `transport_bluez.py` | 平台传输层 |
| `client/web/src/ble-client.js` | PWA core |
| `client/web/index.html` | PWA 界面 |
| `packaging/build_server.py` / `build_client.py` | Windows 包构建 |
| `packaging/build_linux_server.py` / `build_linux_client.py` | Linux 包构建 |
| `.github/workflows/release.yml` | tag 触发四资产构建 |
| `.github/workflows/pages.yml` | PWA 部署到 GitHub Pages |
| `docker/linux-test/` | 私有 D-Bus + 假 `org.bluez` 回环测试 |
| `docs/handoff-uos-2026-12-04.md` | UOS 真机验证执行文档 |

## 10. 已知坑 / 排错

1. **单实例**：重复启动会提示“已有一个 BlueLink”，先关旧窗口/结束残留 `python.exe`。
2. **WinError 316**：先看 `外设角色`；`False` 是硬件/驱动限制，软件不修。
3. **winrt 版本带 epoch**：`requirements-win.txt` 里的 `4!10.0...` 不能丢。
4. **embeddable Python**：`python312._pth` 必须含 `..\server`、`..\shared`；`runtime/Lib/site-packages` 要能被找到。
5. **start.bat**：必须 CRLF；打包脚本会统一转换。
6. **Linux dbus-fast 5.x**：`@dbus_method` 不再接受 `in_signature/out_signature`，用注解字符串（`value: "ay"`，无返回值 `-> ""`）。
7. **Linux 通知限制**：BlueZ `StartNotify` 是特征级事件，通知会发给所有订阅者；客户端按 `msg.id` 去重。
8. **Linux tar 符号链接**：包里有 `runtime/bin/python3 -> python3.12` 等符号链接；在 Windows 上用 `tar` 解压会报错，需在 Linux/WSL/容器里解压。
9. **UOS glibc 2.28**：Linux 包必须用 manylinux2014 轮子；不要换回默认 manylinux_2_28。
10. **Gitee**：`origin` 已改为 SSH（`git@gitee.com:xiaobingzhou/bluelink.git`）；不要用 HTTPS push，会卡凭据弹窗。
11. **Docker**：base image 国内用华为镜像；bind mount 加 `MSYS_NO_PATHCONV=1`。
12. **GitHub Actions 控制台**：Windows runner 默认非 UTF-8，脚本已加 `sys.stdout.reconfigure` + `PYTHONUTF8=1`。
13. **发布包检查**：构建后确认没有 `.pem/.pfx/.key`；`test_*.py` 不进包是正常的。
14. **tag 策略**：已发布 tag 不移动；修复发新 patch 版本。
15. **数据通道**：任何“用局域网/HTTP 传文件”的捷径都违反硬约束，不要引入。
16. **日志**：Server `server.log`、Client `client.log`，单文件约 1MB，自动轮转为 `.1`；日志不含消息正文/文件内容。
17. **WinRT 通知取值**：`GattValueChangedEventArgs` 只有 `characteristic_value`，没有 `.value`；用错会让所有下行通知抛异常，表现为“连上后约 10 秒心跳超时”。回归测试见 `tests/conformance/test_winrt_transport.py`。
18. **WinRT 事件保活**：`add_value_changed` 的回调必须由 transport 持有，断开时先 `remove_value_changed(token)` 再 `close()`；否则回调可能被 GC 或触发 `E_ABORT`。

## 11. 建议的下一步

1. **UOS 广播**：按 `docs/handoff-uos-2026-12-04.md` 复测；根据新日志判断是电源/rfkill、广播实例占用，还是适配器不支持 Peripheral。
2. **Linux/UOS 真机闭环**：UOS/Linux Server + 手机 PWA，跑文本/文件双向、离线回放、断点续传（Windows Server 已确认）。
3. **修复验证后发下一个 patch 版本**：重新构建四包，更新 README 的 UOS 兼容性说明。
4. **ARM64**：构建/模拟验证已完成；是否随下一个版本发布 aarch64 资产待用户决定。
5. **Gitee 镜像**：已同步 `main` + `v0.5.0`；后续发版时记得同时推 tag（`origin` 已改为 SSH）。
6. **README 清理**：仍有少量 `center` 旧路径和“独立前端包”旧描述，后续统一。

## 12. 验收口径

- 四个发布包解压即用：Windows 双击 `start.bat`，Linux `./start.sh`；不需要管理员/Python/Node，不含私钥。
- Windows Server 在不支持 BLE 外设的机器上不崩溃：控制台可开，红色错误条给出可操作原因。
- 支持广播的 Server：手机能发现并连接；文本/文件双向通过；收件落 `inbox/`；离线目标重连后回放；回执 accepted/delivered。
- Linux Server：`./start.sh --doctor` 通过；HTTPS/PWA 可开；真实适配器能注册广播。
- 任何情况下数据不经过局域网/外网传输。
