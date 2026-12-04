BlueLink Windows 客户端（免安装）

1. 解压整个 zip 到任意目录（不要只解压 start.bat）。
2. 双击 start.bat，会弹出 BlueLink 原生窗口。
3. 第一次点「扫描」，在列表里选择附近的服务端（显示短名/电脑名与蓝牙地址）；
   也可以手动填服务端蓝牙 MAC（十六进制，例如 001A7DDA7111）。
   选中后会自动记住上次服务端。
4. 点「连接」。连上后：
   - 文本：输入并回车；「发送给」选「所有人」或某个在线设备 dev_id。
   - 文件：点「发文件」，≤20 MB，走 BLE 分片。
   - 设备名：点窗口顶部的「设备名：…」，其他设备会同步看到新名字。
   - 收到的文件自动保存到 client\inbox\，不清理、不过期。
5. 连不上时先自检：
   runtime\python.exe client\client.py --doctor

不需要管理员权限、不需要安装 Python/Node、不需要 HTTPS 证书。
数据全程走蓝牙；Wi-Fi 不参与传输。

配置在 client\config.json（自动生成）：target / dev_id / inbox / servers。
换服务端时改 target 或重新扫描；同一目录下 dev_id 保持不变。

日志与排查
----------
运行日志在 client\client.log。单文件约 1MB，写满后自动转存为
client.log.1，最多保留两个文件（约 2MB）。
日志记录连接、状态、发送失败和 UI 异常，不记录消息正文/文件内容。
连不上或断线时先看这个文件，再带日志反馈。
