BlueLink 网页端（离线免安装包）
================================

一、这是什么
------------
手机 / 平板 / 其他电脑上的网页客户端，通过蓝牙连接「中心电脑」收发文本和文件。
解压即用，不需要安装 Node、不需要联网部署。

二、怎么启动
------------
Windows：双击 start.bat
UOS / Linux：终端执行  sh start.sh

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
  UOS / Linux:  sh start.sh 9443

四、离线使用（PWA）
------------
首次联网打开成功后，浏览器会缓存整页；之后断网也能打开（PWA）。
建议在手机 Chrome 菜单里「添加到主屏幕」。

五、运行时说明
------------
- Windows：安装 Python 3 时勾选 Add Python to PATH；或安装 Node.js（任一即可）。
- UOS / Linux：一般自带 python3；没有则 sudo apt install python3。
- 完全没有 Python/Node 时，Windows 会退到 PowerShell HTTP 模式，只能本机打开
  http://localhost:8443/ 预览界面，手机无法使用蓝牙功能。

六、前提
------------
需要先启动「中心服务端」（BlueLink 电脑端），手机才能连上。

七、常见问题
------------
- 手机打不开地址：确认手机和电脑同一 Wi-Fi、电脑防火墙放行端口。
- 点「连接中心」搜不到电脑：确认中心服务端在运行（BLE 正在广播）、手机蓝牙已开。
- UOS 的 Chrome 若提示不支持蓝牙：在 chrome://flags/#enable-web-bluetooth 开启后重启浏览器。
- 证书警告：自签证书，选择「高级 → 继续前往」即可。
