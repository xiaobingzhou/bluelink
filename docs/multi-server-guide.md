# BlueLink 多机部署使用说明

> 适用场景：需要手机和多台电脑分别通信，但单台电脑的蓝牙适配器带不动多个 BLE 连接。
> 对应方案：每台电脑各跑一个 server，手机按需连接到对应的那个。

---

## 一、为什么需要多机部署

BlueLink 的客户端通过 BLE 连接服务端。实测在 UOS 的 RTL8852BU 适配器（内核 4.19）上：

- 广播本身占用一个资源
- 只能再稳定带 **2 个** 客户端连接
- 连接数占满后，广播无法开启（HCI 报错 `Connection Limit Exceeded 0x09`），手机就扫不到 `BL-xxxx` 了

所以「一台 server + 3 台设备同时连」在这块适配器上做不到。让每台电脑各跑一个 server，每台只需带 1 个连接，就绕开了这个限制。

**代价**：server 之间不互通（代码里没有 server 间同步），手机一次只能连一个 server，要看另一台的消息需要断开切换。

---

## 二、两种模式对比

| 模式 | 做法 | 优点 | 缺点 |
|---|---|---|---|
| 单 server 中枢 | 所有设备连同一台 server | 设备间天然互通，一个名册 | 受适配器连接数限制，本适配器最多 2 个客户端 |
| 多 server（本文档） | 每台电脑各跑一个 server | 每台只需 1 连接，绕开限制 | server 间不互通，手机要按短名切换 |

如果你只需要「手机 ↔ 一台电脑」，用单 server 就够，别让多余浏览器占着连接。

---

## 三、每台电脑安装（各做一次）

### 1. 下载对应平台包

从 Release 页面下载：

```text
https://github.com/xiaobingzhou/bluelink/releases/tag/v0.5.2
```

- Linux x86_64：`bluelink-server-v0.5.2-linux-x64.tar.gz`
- Windows x64：`bluelink-server-v0.5.2-windows-x64.zip`

### 2. 解压

```bash
# Linux
tar -xzf bluelink-server-v0.5.2-linux-x64.tar.gz
cd bluelink_server
```

Windows：用资源管理器解压到一个可写目录（例如 `D:\BlueLink`），**不要放在 `C:\Program Files`**。

### 3. 启动并记下短名

```bash
# Linux
./start.sh
```

Windows：双击 `start.bat`。

启动窗口/日志里会打印两样关键信息，**记下来**：

```text
服务端身份: srv-xxxxxxxx  短名: BL-3F2A
手机页面:   https://192.168.1.14:9443/
```

- `BL-3F2A` 就是这台 server 的广播短名，手机靠它区分不同电脑
- 短名由 `state.json` 里的 `server_id` 派生（sha256 前 4 位），每台首次启动随机生成，天然不会撞

### 4. 手机首次访问这台 server

手机和该电脑连**同一个 Wi-Fi**，浏览器打开上面打印的「手机页面」地址：

```text
https://192.168.1.14:9443/
```

首次会提示自签证书不安全 → 选择「高级 → 继续访问」。每台 server 的证书不同，所以每台都要信任一次。

### 5. 端口说明

默认都是 9443，**不冲突**——每台监听自己的局域网 IP，不是同一个地址。如果某台端口被占用，加参数换端口：

```bash
./start.sh --port 9444
```

手机地址里的端口要跟着改。

---

## 四、手机端使用

### 通用客户端页面

任意一台 server 的 `/app`，或免安装的 GitHub Pages：

```text
https://xiaobingzhou.github.io/bluelink/
```

这个页面是通用的，不绑定某台 server——连谁由蓝牙选择器里的短名决定。

### 连接步骤

1. 打开上面的页面，点「连接服务端」
2. 在蓝牙弹窗里按短名选择目标电脑（如 `BL-3F2A`）
3. 收发文本/文件

### 切换电脑

1. 在当前页面断开连接（或关掉页面）
2. 重新点「连接服务端」
3. 选另一个短名的电脑

> 注意：手机浏览器同时一般只保持一个 BlueLink 连接。想看另一台的消息必须切换。

---

## 五、重要限制

1. **server 之间不互通**：A 电脑的历史消息不会出现在 B 电脑。这是架构决定的，当前版本没有 server 间同步功能。
2. **手机一次只能连一个**：切换要断开重连，不能「同时看着两台」。
3. **每台单独配证书**：每台 server 首次用手机浏览器打开都要信任一次自签证书。
4. **广播保活（仅 UOS）**：UOS 那台配了 15 秒广播保活定时器；新装的电脑如果也出现广播丢失，需要按同样方式配置，或重启 server。
5. **文件目录各自独立**：每台 server 的收件箱/发件箱在自己目录下（`server/linux/inbox`、`server/outbox` 等），互不共享。

---

## 六、常见问题

**Q：手机扫不到任何 `BL-xxxx`**
- 确认目标电脑的 server 正在运行，日志里有「BLE 广播已启动」
- 确认该电脑的蓝牙适配器支持 BLE 外设（广播）角色
- UOS 那台可手动跑一次保活：`sudo /usr/local/sbin/bluelink-adv-keepalive.sh`

**Q：能看到短名但连不上**
- 手机蓝牙要开着；Android 要开定位并允许「附近的设备」权限
- 确认该 server 没有其他客户端占着连接（每台只带 1 个最稳）

**Q：换了网络后手机打不开 server 页面**
- 电脑 IP 变了。删除 `server/linux/certs/`（或 Windows 的 `server\certs\`）后重启 server，会按新 IP 重签证书

**Q：想把短名改成好记的**
- 短名由 `state.json` 里的 `server_id` 派生。改 `server_id` 后重启即可，但会丢失该 server 的历史关联，建议只在首次部署前设定

---

## 七、相关文档

- 单 server 的 UOS 使用说明：`/data/software/bluelink_server/README.txt`（本机）
- 协议与广播格式：`docs/protocol.md`
- 技术规格：`docs/tech-spec.md`
