"""经典蓝牙 SPP 服务端（中心侧）：接收 >20MB 大文件。

协议（私有，跑在 SPP 字节流上）：
  客户端先发 8 字节 ASCII 头：'BL' + 6 位十进制文件长度
  随后发送文件原始字节流
  服务端读满长度后回 3 字节：'ACK'（成功）或 'ERR'（失败/校验错）
  文件保存到 inbox/ 目录，文件名用客户端随后发来的名字（第二个头）

运行需要蓝牙适配器支持 SPP（经典蓝牙），且已与客户端配对。
Win: 依赖 pybluez（pip install pybluez），部分适配器不支持监听，需实测。
UOS/Linux: 依赖 pybluez + bluez，rfcomm 监听。

运行：uv run python spp_server.py
"""

import socket
import sys
from datetime import datetime
from pathlib import Path

INBOX = Path(__file__).parent / "inbox"
LOG = Path(__file__).parent / "spp_server.log"

# 标准 SPP UUID，与 protocol.py 一致
SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"


def log(msg: str):
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


def recv_exact(conn, n: int) -> bytes:
    buf = b""
    while len(buf) < n:
        chunk = conn.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("连接断开")
        buf += chunk
    return buf


def serve_win():
    """Win 端：pybluez 监听 RFCOMM。"""
    import bluetooth
    server = bluetooth.BluetoothSocket(bluetooth.RFCOMM)
    server.bind(("", bluetooth.PORT_ANY))
    server.listen(1)
    port = server.getsockname()[1]
    bluetooth.advertise_service(
        server, "BlueLink-SPP",
        service_id=SPP_UUID,
        service_classes=[SPP_UUID, bluetooth.SERIAL_PORT_CLASS],
        profiles=[bluetooth.SERIAL_PORT_PROFILE],
    )
    log(f"SPP 监听中，RFCOMM 通道 {port}（等待配对客户端连接）")
    return server


def serve_uos():
    """UOS/Linux 端：pybluez 监听。"""
    import bluetooth
    server = bluetooth.BluetoothSocket(bluetooth.RFCOMM)
    server.bind(("", bluetooth.PORT_ANY))
    server.listen(1)
    port = server.getsockname()[1]
    bluetooth.advertise_service(server, "BlueLink-SPP", service_id=SPP_UUID,
                                service_classes=[SPP_UUID, bluetooth.SERIAL_PORT_CLASS],
                                profiles=[bluetooth.SERIAL_PORT_PROFILE])
    log(f"SPP 监听中（UOS），通道 {port}")
    return server


def handle_client(conn, addr):
    try:
        # 头 1: 'BL' + 6 位文件名长度 + 12 位文件大小
        head = recv_exact(conn, 20)
        if head[:2] != b"BL":
            conn.sendall(b"ERR")
            return
        name_len = int(head[2:8])
        size = int(head[8:20])
        name = recv_exact(conn, name_len).decode("utf-8", errors="replace")
        name = Path(name).name  # 防路径穿越
        log(f"接收文件: {name} ({size} 字节)")

        INBOX.mkdir(exist_ok=True)
        target = INBOX / name
        remaining = size
        with target.open("wb") as f:
            while remaining > 0:
                chunk = conn.recv(min(65536, remaining))
                if not chunk:
                    raise ConnectionError("传输中断")
                f.write(chunk)
                remaining -= len(chunk)
        log(f"接收完成: {target}")
        conn.sendall(b"ACK")
    except Exception as e:
        log(f"接收失败: {e}")
        try:
            conn.sendall(b"ERR")
        except Exception:
            pass
    finally:
        conn.close()


def main():
    LOG.write_text("", encoding="utf-8")
    INBOX.mkdir(exist_ok=True)
    if sys.platform == "win32":
        server = serve_win()
    else:
        server = serve_uos()
    log("等待 SPP 客户端... (Ctrl+C 退出)")
    try:
        while True:
            conn, addr = server.accept()
            log(f"客户端接入: {addr}")
            handle_client(conn, addr)
    except KeyboardInterrupt:
        server.close()
        log("已停止")


if __name__ == "__main__":
    main()
