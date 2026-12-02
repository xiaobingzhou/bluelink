# BlueLink —— 纯蓝牙多端文本/文件同步

Win / UOS / Android 手机 / Android 平板四台设备，只用蓝牙互通文本和文件，不走局域网、不连外网。

## 公网地址（PWA）

- GitHub Pages：https://xiaobingzhou.github.io/bluelink/
- 源码仓库：https://github.com/xiaobingzhou/bluelink ／ https://gitee.com/agent-ai/bluelink

手机用任意网络打开该地址即可（首次加载后 PWA 离线可用），数据全程走蓝牙。

## 架构

```
        中心（Win 或 UOS，同一时刻一台）
        ├── BLE GATT 服务端：文本 + ≤20MB 文件（网页/PWA）
        ├── localhost 回环：中心自身发文本（P0 实测单适配器无法自连）
        └── SPP 服务端：>20MB 文件（原生 App）
              │
        PWA 客户端 × 3 + Android App（大文件）
```

## 目录

| 路径 | 内容 | 本机验证状态 |
|---|---|---|
| `protocol/` | 协议常量（Python/JS）+ `docs/protocol.md` 冻结版 | ✅ |
| `center/` | Win 中心服务端（GATT + 回环 + blob + SPP）+ 单元测试 | ✅ 已跑通 |
| `web/` | PWA 网页客户端（Vite + vite-plugin-pwa） | ✅ 构建通过 |
| `android_app/` | Android SPP 大文件 App 源码 | ⚠️ 未编译（无 SDK） |
| `uos_center/` | UOS BlueZ 服务端骨架 | ⚠️ 未实测（无 UOS） |

## 已验证（本机 Win）

1. **P0 普通权限 BLE 广播**：`center/p0_verify.py` PASS（无需管理员、不装软件）
2. **P0 自连不可行**：`center/p0_selfscan.py` 扫描不到自身广播 → 采用 localhost 回环
3. **帧编解码/多端隔离**：`center/test_frame.py` 全过（不同设备 msg_id 都从 0 开始不串）
4. **blob 分片/校验/续传/上限**：`center/test_blob.py` 全过
5. **消息分发**：回环 POST → 服务端解析 → 广播，日志确认
6. **PWA 构建**：`web/npm run build` 生成 sw.js + manifest
7. **中心服务端**：`center/server.py` 启动，GATT 广播 + 回环 + blob 流程全跑通

## 如何运行（Win 中心）

```bash
cd center
uv run python server.py
```

- BLE 广播启动后，手机 Chrome 打开网页（见下）即可扫描连接
- **中心查看页**：浏览器打开 `http://127.0.0.1:8766/`，可实时看到收到的文本与文件（只读，最近 50 条）
- 中心自身发文本：`POST http://127.0.0.1:8766/send`，body 为消息 JSON
- 大文件（>20MB）：先配对，`uv add pybluez` 后运行 `uv run python spp_server.py`

## 网页客户端

**方式一：离线免安装包（推荐给最终用户）**

`../bluelink-frontend-v0.2.zip` —— 解压后双击 `start.bat`（Windows）或 `sh start.sh`（UOS/Linux），
窗口会打印访问地址（如 `https://192.168.1.14:8443/`），手机 Chrome 打开即可。
包内含构建产物、自签证书、说明，以及三级降级启动链：

1. **Python 3** → `serve.py` HTTPS（功能完整，手机可用）
2. **Node.js** → `serve.js` HTTPS（功能完整，手机可用）
3. **PowerShell**（仅 Windows）→ `serve_http.ps1` HTTP（仅本机预览，手机 Web Bluetooth 不可用）

**方式二：开发模式**

```bash
cd web
npm run dev        # HTTPS 开发服务器 8443（自签证书）
npm run build      # 产出 dist/，含 PWA
```

部署 `dist/` 到 HTTPS 站点后，手机/平板 Chrome 打开即可连接；首次联网后离线可用。

## 已修复的关键 bug

- BLE 写回调用 `DataReader(IBuffer)` 导致 `E_NOINTERFACE`，改为 `bytes(request.value)`
- blob 只转发最后一片，改为逐片转发
- 中心收到文件不落盘，现保存到 `center/inbox/`（重名自动加序号）
- 新增历史同步：中心保留最近 10 条，客户端重连/握手时补发

## 真机验证清单（发布门槛）

1. 启动中心：`cd center && uv run python server.py`，日志出现「BLE 广播已启动」
2. 启动前端：解压 `bluelink-frontend-v0.3.0.zip`，双击 `start.bat`（或 `cmd /c start.bat 9443`），窗口打印访问地址
3. 手机 Chrome 打开地址 → 信任自签证书 → 「连接中心」选择电脑
4. 手机发文本 → 中心查看页与 `server.log` 都能看到
5. 中心反向发：`POST http://127.0.0.1:8766/send` → 手机收到
6. 手机断开重连 → 收到最近 10 条历史
7. 手机发 ≤1MB 文件 → 进度走完，`center/inbox/` 出现文件且校验通过
8. 第二台设备同时在线时，两端各发文本互不串流

## 仍需你/开发者完成的部分

| 项 | 原因 |
|---|---|
| 手机实际连接测试 | 本机无 Android 设备；原生蓝牙选择器无法自动化 |
| Android App 编译 | 本机无 Android SDK |
| UOS 服务端 D-Bus 层实现 | 本机无 UOS；`uos_center/server_bluez.py` 已给出骨架与 TODO 标记 |
| SPP 实测 | 需适配器支持 RFCOMM 监听（部分 Win 蓝牙不支持） |

## 文档

- 规格与实施计划：`../蓝牙文本同步-技术规格.md`（v0.4）
- 协议冻结版：`docs/protocol.md`
