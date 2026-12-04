# UOS 真机验证交接（2026-12-04）

给 UOS 电脑上的 opencode 执行。目标只有一个：**确认 BlueLink Linux 服务端能否成功注册 BLE 广播；如果失败，拿到真实原因。**

## 0. 当前已知状态

UOS 机器上已解压发布包，路径：

```text
/data/software/bluelink_server
```

上一轮启动日志：

```text
D-Bus 已连接
GATT 服务已注册
注册广播失败：org.bluez.Error.Failed: Failed to register advertisement
```

说明 D-Bus、BlueZ 权限、GATT 都正常，只卡在 `LEAdvertisingManager1.RegisterAdvertisement`。

已推送修复（GitHub `main`，commit `2707176`）：

- 修复 doctor / 蓝牙地址读取把 D-Bus **对象路径**当成**总线名**的 bug（会导致自检误报“读不到适配器 / 缺少 LEAdvertisingManager1”）。
- 适配器未上电时自动尝试 `power on`。
- 广播注册失败时打印 `Powered / Address / Discoverable / SupportedInstances / ActiveInstances / SupportedIncludes`。

下面所有命令默认在 **root shell** 执行（当前 `root@uos-PC`）。

## 1. 硬约束

- 只改 `/data/software/bluelink_server/server/linux/server.py` 这一个文件，改前备份。
- 不要重新打包、不要动 Release 资产、不要升级 BlueZ/内核、不要重启电脑。
- `systemctl restart bluetooth` 会断开当前已连接的蓝牙设备；执行前告知用户。
- `hciconfig hci0 reset` 会重置适配器；只在第 7 节需要时执行。
- 不要删除 `certs/`、`inbox/`、`outbox/`、`state.json`。
- 失败时保留原始输出，不要只贴“失败了”。

## 2. 更新 server.py

> GitHub / Gitee 均已同步；下面的命令用 GitHub（国内可走代理）。

```bash
cd /data/software/bluelink_server
cp -a server/linux/server.py "server/linux/server.py.bak.$(date +%Y%m%d-%H%M%S)"
```

方式 A（推荐，只拉一个文件；国内网络走 gh-proxy）：

```bash
curl -fL --retry 3 -o /tmp/bluelink-server.py \
  "https://v4.gh-proxy.org/https://raw.githubusercontent.com/xiaobingzhou/bluelink/main/server/linux/server.py"
grep -q "ensure_adapter_powered" /tmp/bluelink-server.py
cp /tmp/bluelink-server.py server/linux/server.py
```

代理不可用时，去掉 `https://v4.gh-proxy.org/` 前缀直连：

```text
https://raw.githubusercontent.com/xiaobingzhou/bluelink/main/server/linux/server.py
```

方式 B（拉 git 仓库再复制；仓库里没有构建好的 PWA，**不要**直接从 clone 运行服务）：

```bash
rm -rf /tmp/bluelink-src
git clone --depth 1 https://github.com/xiaobingzhou/bluelink.git /tmp/bluelink-src
grep -q "ensure_adapter_powered" /tmp/bluelink-src/server/linux/server.py
cp /tmp/bluelink-src/server/linux/server.py server/linux/server.py
```

GitHub 直连失败时，git clone 也可以套代理（代理不支持时改用方式 A）：

```bash
git clone --depth 1 \
  https://v4.gh-proxy.org/https://github.com/xiaobingzhou/bluelink.git /tmp/bluelink-src
```

确认补丁生效：

```bash
grep -n "ensure_adapter_powered\|org.bluez.*org.freedesktop.DBus.Properties" server/linux/server.py | head
./runtime/bin/python3 -m py_compile server/linux/server.py
sha256sum server/linux/server.py
```

## 3. 采集基线

```bash
{
  date -Is
  uname -a
  head -5 /etc/os-release
  bluetoothctl --version || true
  bluetoothctl show
  rfkill list bluetooth
  lsusb | grep -i -E "bluetooth|blue" || true
  hciconfig -a 2>/dev/null || true
  dmesg 2>/dev/null | grep -i -E "bluetooth|hci|firmware" | tail -30 || true
} 2>&1 | tee /tmp/bluelink-baseline.log
```

重点记录：

- `Powered: yes/no`
- 是否有 `No default controller available`
- `rfkill` 是否 `Soft blocked: yes` / `Hard blocked: yes`
- 适配器型号（`lsusb` / `hciconfig`）

## 4. 跑新版 doctor

```bash
cd /data/software/bluelink_server
./start.sh --doctor 2>&1 | tee /tmp/bluelink-doctor.log
```

期望看到：

```text
[OK] 蓝牙适配器已开启 ...
[OK] BLE 广播接口可用  SupportedInstances=...  ActiveInstances=...  SupportedIncludes=...
```

如果仍是 `[X]`，先不要继续，直接跳到第 7 节判读，并按第 8 节汇报。

## 5. 系统级广播测试（关键分界）

用 BlueZ 自带客户端注册一个普通广播，判断问题在系统还是 BlueLink：

```bash
(printf 'power on\n'; sleep 1; printf 'advertise on\n'; sleep 3; printf 'advertise off\nquit\n') \
  | bluetoothctl 2>&1 | tee /tmp/bluetoothctl-advertise.log
```

判读：

- 出现 `Advertising object registered` → 系统广播正常，继续第 6 节。
- 出现 `Failed to register advertisement` → 系统/适配器问题，跳到第 7 节，BlueLink 代码不是主因。
- 出现 `No default controller available` → 适配器没被 BlueZ 接管，跳到第 7 节。

确认测试用的广播已关闭（脚本里已执行 `advertise off`）。

## 6. 启动 BlueLink

### 6.1 冒烟启动（前台，60~90 秒）

```bash
cd /data/software/bluelink_server
timeout 90 ./start.sh 2>&1 | tee /tmp/bluelink-start.log
```

期望成功标志：

```text
GATT 服务已注册
BLE 广播已启动
HTTPS 已启动：https://localhost:9443/console
等待设备连接... (Ctrl+C 退出)
```

`timeout` 到点会杀掉进程，这是正常的。**等它完全退出后**再做 6.2，否则会撞单实例锁和 9443 端口。

### 6.2 常驻启动 + 功能测试

```bash
cd /data/software/bluelink_server
nohup ./start.sh > /tmp/bluelink-run.log 2>&1 &
echo $! > /tmp/bluelink.pid
sleep 5
grep -E "短名|BLE 广播已启动|HTTPS 已启动|手机页面|等待设备" /tmp/bluelink-run.log
ss -ltnp 2>/dev/null | grep 9443 || true
```

需要人工配合的部分（服务保持运行）：

1. 用手机蓝牙扫描，确认能看到 `BL-xxxx`（短名在日志里）。
2. 手机浏览器打开日志里的 `https://<UOS 局域网 IP>:9443/`，接受自签证书。
3. 在 PWA 里发一条文本，确认 UOS 控制台/收件箱收到。
4. 测试完成后停止：

```bash
kill "$(cat /tmp/bluelink.pid)"
```

## 7. 失败判读与处理

先看新日志里的这一行：

```text
适配器状态：Powered=... Address=... Discoverable=... SupportedInstances=... ActiveInstances=... SupportedIncludes=...
```

| 现象 | 含义 | 处理 |
|---|---|---|
| `Powered=False` 且前面有 `开启适配器失败` | 适配器没上电，或被 rfkill/硬件开关阻止 | `rfkill list bluetooth`；`rfkill unblock bluetooth`；检查 BIOS/机身开关；再跑 `bluetoothctl power on` |
| `SupportedInstances=0` | 控制器不支持 LE 广播 | 换适配器/换机器；记录 `lsusb` 型号 |
| `ActiveInstances` 已达 `SupportedInstances` | 广播实例被别的程序占用 | `systemctl restart bluetooth`；关闭 UOS 蓝牙设置面板 / blueman；再试 |
| `Powered=True`、`SupportedInstances>0`、`ActiveInstances=0`，仍 `Failed` | 控制器/固件/BlueZ 状态异常 | `systemctl restart bluetooth` 后重试；仍失败再看下一行 |
| `org.bluez.Error.InvalidLength` | 广播数据超过控制器上限 | 直接汇报，代码需要做精简广播兜底 |
| `org.bluez.Error.NotPermitted` | 达到最大广播实例数 | `systemctl restart bluetooth`，检查占用广播的程序 |

`systemctl restart bluetooth` 后必须重新跑第 4、6 节。

如果 `Powered=True`、能力正常，但始终 `Failed`，再尝试重置适配器（会短暂断开所有蓝牙设备）：

```bash
bluetoothctl power off
sleep 2
bluetoothctl power on
```

仍失败时，如果机器上有 `hciconfig`，可以再试一次更彻底的重置：

```bash
hciconfig hci0 reset
```

仍失败时抓 BlueZ 内核跟踪（可选，先确认 `command -v btmon` 有输出）：

```bash
command -v btmon || { echo "btmon 未安装，跳过"; }
timeout 20 btmon -w /tmp/bluelink-btmon.snoop &
sleep 1
timeout 15 ./start.sh 2>&1 | tee /tmp/bluelink-start-btmon.log
wait
```

把 `/tmp/bluelink-btmon.snoop` 和启动日志一起带回。

## 8. 需要汇报的内容

按顺序贴，保留原始文本：

1. `uname -a`、`head -5 /etc/os-release`、`bluetoothctl --version`
2. 第 3 节基线完整输出（`bluetoothctl show` / `rfkill` / `lsusb` / `hciconfig` / `dmesg`）
3. `/tmp/bluelink-doctor.log` 全文
4. `/tmp/bluetoothctl-advertise.log` 全文
5. `/tmp/bluelink-start.log` 的前 40 行 + 失败块（`注册 BLE 广播失败` 到结尾）
6. 手机是否看到 `BL-xxxx`；PWA 是否能打开；文本是否能送达
7. `sha256sum server/linux/server.py`

如果成功，请额外记录：

- 适配器型号 / 芯片（`lsusb`）
- `SupportedInstances`、`ActiveInstances`、`SupportedIncludes`
- UOS 版本和内核版本

这些会用于更新 README 的 UOS 兼容性说明。

## 9. 回滚

恢复备份即可：

```bash
cd /data/software/bluelink_server
ls -1t server/linux/server.py.bak.* | head -1
cp "$(ls -1t server/linux/server.py.bak.* | head -1)" server/linux/server.py
```

## 10. 已知无害日志

```text
申请总线名 org.bluelink.server 失败 ... security policies
```

这条不影响 GATT/广播，可以忽略。
