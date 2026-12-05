# 用独立蓝牙适配器隔离 BlueLink 与系统蓝牙

> 适用情况：手机/其他电脑的系统蓝牙（如魅族互传、多屏协同）会主动连接本机，
> 反复占用 BLE 连接名额，导致 BlueLink 客户端连不上、文件发不出。
> 软件层断开会被对端立刻重连，断不干净。

---

## 一、原理

一台机器插两个蓝牙适配器：

| 适配器 | 用途 | 谁在用 |
|---|---|---|
| `hci0`（内置 RTL8852BU） | 系统蓝牙 | 魅族互传、耳机、键鼠等 |
| `hci1`（USB dongle） | BlueLink | 手机浏览器 / 客户端 |

两者物理隔离，系统蓝牙随便连，都不影响 BlueLink 的广播和连接名额。
BlueLink 只监听 `hci1`，系统蓝牙只占用 `hci0`。

---

## 二、选购建议

### 便宜的 BT5.x 可以用，但要认芯片

低价 BT5.x dongle 多数是 **Realtek RTL8761B/BU**，这台 UOS 的条件是齐的：

- 厂商驱动 `rtk_btusb` v3.1（2023 版）的 alias 覆盖所有 `0BDA` 设备
- 固件已内置：`/lib/firmware/rtl_bt/rtl8761bu_fw.bin`、`rtl8761bu_config.bin`
- 外部 handle-0 广播用的是标准扩展广播命令，RTL8761BU（BT5.1）原生支持

| 芯片 | 能否用 | 说明 |
|---|---|---|
| **RTL8761B / RTL8761BU** | 推荐 | 驱动+固件都齐，大概率即插即用 |
| CSR8510 A10（常标成"5.0"） | 可用 | BT4.0，内核自带 `btusb` 支持 |
| MTK / Broadcom 的 5.x | 避开 | 内核 4.19 可能没有驱动或固件 |

下单时认准商品页/评价里写 **RTL8761B**；没写就选明确标 CSR8510 的。
插上后用 `dmesg | grep -iE "bluetooth|firmware"` 确认固件加载成功，
失败就是芯片买错了。

> 关键不是蓝牙版本高低，而是「多一个独立控制器」，
> 让广播和连接名额不被系统蓝牙抢走。BT4.0 的 CSR8510 同样够用。

---

## 三、插上后确认识别

```bash
hciconfig -a
```

应看到两个适配器：

```text
hci0: ... Bus: USB  BD Address: C0:09:25:1C:8B:A5 ...
hci1: ... Bus: USB  BD Address: xx:xx:xx:xx:xx:xx ...
```

如果只有 `hci0`：

```bash
lsusb | grep -i bluetooth        # 看 dongle 是否被 USB 识别
dmesg | tail -20                 # 看内核是否加载 btusb
```

---

## 四、一键切换 BlueLink 到新适配器

```bash
sudo /usr/local/sbin/bluelink-use-adapter.sh hci1
```

脚本会：

1. 把 `bluelink.service` 的 `BLUELINK_ADAPTER` 指向 `/org/bluez/hci1`
2. 新适配器优先让 **BlueZ 自己注册广播**（兼容 BT4.0 老 dongle）
3. 关闭只适用于内置 RTL 的外部广播保活定时器
4. 重启服务并验证 `advertising: True`

如果 BlueZ 注册广播失败，脚本会自动回退到外部 handle-0 广播。

切回内置适配器：

```bash
sudo /usr/local/sbin/bluelink-use-adapter.sh hci0
```

强制指定广播方式：

```bash
sudo /usr/local/sbin/bluelink-use-adapter.sh hci1 bluez
sudo /usr/local/sbin/bluelink-use-adapter.sh hci1 external
```

---

## 五、验证

```bash
# 服务状态
systemctl status bluelink --no-pager | head -5

# 广播与短名
curl -sk https://localhost:9443/api/messages | \
  python3 -c "import json,sys;d=json.load(sys.stdin);print(d['advertising'],d['server']['short_name'])"

# 确认 BlueLink 用的是 hci1
journalctl -u bluelink --no-pager -n 20 | grep -E "适配器|蓝牙地址|广播"
```

手机重新打开页面，点连接服务端，应能在蓝牙列表看到 `BL-xxxx`（短名不变）。

---

## 六、常见问题

**Q：插上 dongle 后 BlueLink 还是连不上**
- 确认 `hciconfig -a` 能看到 `hci1`
- 确认脚本执行后日志里适配器是 `/org/bluez/hci1`
- 用 `sudo /usr/local/sbin/bluelink-use-adapter.sh hci1 external` 强制外部广播再试

**Q：系统蓝牙（魅族）还会连 BlueLink 的 dongle 吗**
- 不会。魅族连的是它配对/扫描到的系统适配器 `hci0`；BlueLink 的 `hci1`
  不参与系统蓝牙的常规连接（除非手动去连它）。

**Q：能不能反过来，BlueLink 用内置、系统用 dongle**
- 可以，但没必要。内置 RTL 在内核 4.19 下有广播兼容问题（需要外部 handle-0
  保活），新 dongle 更适合承担 BlueLink。建议保持 BlueLink 用 dongle。

**Q：没有第二个适配器时怎么办**
- 用多机方案（每台电脑各跑 server），或接受「断开占坑连接」的临时办法
  （控制台「BLE 连接」面板可手动断开）。
