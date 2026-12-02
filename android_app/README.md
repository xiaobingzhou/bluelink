# BlueLink Android App（SPP 大文件通道）

## 作用

PWA 只能走 BLE 传文本和 ≤20 MB 文件。超过 20 MB 的文件由本 App 通过经典蓝牙 SPP 传输（1–3 MB/s）。

## 功能（极简）

1. 列出已配对蓝牙设备
2. 选择中心电脑（先在系统蓝牙设置里配对一次）
3. 选文件（>20 MB）
4. 按私有协议发送：头 20 字节 + 文件名 + 文件字节流，等 ACK
5. 显示进度条

## 项目结构

```
android_app/
  settings.gradle.kts
  build.gradle.kts
  app/
    build.gradle.kts
    src/main/AndroidManifest.xml
    src/main/java/com/bluelink/spp/
      MainActivity.kt        # UI + 权限 + 设备选择
      SppSender.kt           # SPP 连接与文件发送
```

## 构建

需要 Android Studio / Android SDK（本机无 SDK，未编译验证）。

```bash
gradle assembleDebug
```

## 私有协议（与 spp_server.py 一致）

- 头 20 字节：`BL` + 6 位文件名长度 + 12 位文件大小
- 接着发文件名（UTF-8）
- 接着发文件原始字节流
- 收 3 字节回执：`ACK` / `ERR`
