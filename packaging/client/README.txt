BlueLink Windows 客户端（免安装）

1. 解压整个 zip 到任意目录（不要只解压 start.bat）。
2. 双击 start.bat，会弹出 BlueLink 原生窗口。
3. 第一次在窗口里填「服务端地址」：服务端电脑的蓝牙 MAC（十六进制，
   例如 001A7DDA7111），可从服务端控制台或系统蓝牙设置里查到。
4. 点「连接」。连上后：
   - 文本：输入并回车；「发送给」选「所有人」或某个在线设备 dev_id。
   - 文件：点「发文件」，≤20 MB，走 BLE 分片。
   - 收到的文件自动保存到 client\inbox\，不清理、不过期。

不需要管理员权限、不需要安装 Python/Node、不需要 HTTPS 证书。
数据全程走蓝牙；Wi-Fi 不参与传输。

配置在 client\config.json（自动生成）：target / dev_id / inbox。
换服务端时改 target 即可；同一目录下 dev_id 保持不变。
