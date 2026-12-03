BlueLink 网页端（开发预览包）
================================

注意：正常使用不需要这个包，它也不再随 Release 发布。
完整功能请下载 Release 里的 bluelink-center-<版本>-windows-x64.zip：
那个包自带 Python 运行时，双击 start.bat 就能启动蓝牙中心 + 本机控制台。

本包仅用于开发时单独预览页面、或部署纯静态 PWA；
它不包含后端服务、本机控制台、发文件接口和收件落盘/打开文件夹功能，
因此必须借助已安装的 Python 或 Node.js 才能启动一个静态服务器。

一、这是什么
------------
手机 / 平板 / 其他电脑上的网页客户端，通过蓝牙连接「中心电脑」收发文本和文件。
解压即用，不需要安装 Node、不需要联网部署。

二、怎么启动
------------
Windows：双击 start.bat
Linux：终端执行  sh start.sh

首次使用 HTTPS 前先生成自签证书（需要 openssl；Git Bash 自带）：
  sh gen_certs.sh
  # 需要手机访问时，带上本机局域网 IP，让证书 SAN 匹配：
  BLUELINK_IPS="192.168.1.14" sh gen_certs.sh

注意：证书只用 openssl 生成，和 Python/Node.js 无关。
先生成了证书、但机器上没有 Python/Node.js 时，start.bat 仍然会提示找不到运行时——
因为本包不带运行时，证书不能代替静态服务器。

没有 openssl 时，Windows 可先用 PowerShell 的 HTTP 预览（仅本机，手机蓝牙不可用）。

启动脚本会自动选择可用运行时（降级链）：
  1) Python 3  → HTTPS，功能完整，手机可用（推荐）
  2) Node.js   → HTTPS，功能完整，手机可用
  3) PowerShell（仅 Windows）→ HTTP，只够本机预览，手机上的 Web Bluetooth 不可用

窗口会打印访问地址，例如：
  本机访问:  https://localhost:8443/
  手机访问:  https://192.168.1.14:8443/

手机和电脑需在同一 Wi-Fi（仅用于首次加载网页；数据走蓝牙，不依赖这个网络）。
手机 Chrome 打开打印的「手机访问」地址，首次会提示证书不安全 → 选择「继续访问」。

三、换端口
------------
默认 8443。被占用时：
  Windows:      start.bat 9443
  Linux:  sh start.sh 9443

四、离线使用（PWA）
------------
首次联网打开成功后，浏览器会缓存整页；之后断网也能打开（PWA）。
建议在手机 Chrome 菜单里「添加到主屏幕」。

五、运行时说明
------------
- Windows：安装 Python 3 时勾选 Add Python to PATH；或安装 Node.js（任一即可）。
- Linux：一般自带 python3；没有则 sudo apt install python3。
- 完全没有 Python/Node 时，Windows 会退到 PowerShell HTTP 模式，只能本机打开
  http://localhost:8443/ 预览界面，手机无法使用蓝牙功能。

六、前提
------------
需要先启动「中心服务端」（BlueLink 电脑端），手机才能连上。

七、常见问题
------------
- 手机打不开地址：确认手机和电脑同一 Wi-Fi、电脑防火墙放行端口。
- 点「连接中心」搜不到电脑：确认中心服务端在运行（BLE 正在广播）、手机蓝牙已开。
- 首次连接失败：页面会自动重试 3 次；仍失败就再点一次「连接中心」。
- 提示「当前浏览器不支持蓝牙」：Android 请用 Chrome（部分厂商浏览器、Edge 移动版没有 Web Bluetooth）；
  iPhone/iPad 请用 Bluefy；Linux 的 Chrome 在 chrome://flags/#enable-web-bluetooth 开启后重启。
- 证书警告：自签证书，选择「高级 → 继续前往」即可。
