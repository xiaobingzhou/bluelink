"""BlueLink 前端本地 HTTPS 静态服务器（零依赖，仅标准库）。

Web Bluetooth 要求安全上下文：手机通过局域网 IP 访问必须 HTTPS。
运行后按打印的地址在手机 Chrome 打开（首次信任自签证书）。

用法：
    python serve.py [端口]      默认 8443
    python serve.py 8443
"""

import os
import socket
import ssl
import sys
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST = ROOT / "dist"
CERTS = ROOT / "certs"
DEFAULT_PORT = 8443


def local_ips() -> list[str]:
    ips: set[str] = {"127.0.0.1"}
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("8.8.8.8", 80))
        ips.add(s.getsockname()[0])
        s.close()
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    return sorted(ips)


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DIST), **kwargs)

    def log_message(self, fmt, *args):
        pass  # 静默访问日志


def main() -> int:
    if not DIST.is_dir():
        print("错误：dist/ 目录不存在", flush=True)
        return 1
    if not (CERTS / "cert.pem").exists() or not (CERTS / "key.pem").exists():
        print("错误：certs/ 下缺少 cert.pem 或 key.pem", flush=True)
        return 1

    port = DEFAULT_PORT
    if len(sys.argv) > 1:
        try:
            port = int(sys.argv[1])
        except ValueError:
            print(f"端口参数无效: {sys.argv[1]}", flush=True)
            return 1

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(CERTS / "cert.pem", CERTS / "key.pem")

    try:
        httpd = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    except OSError as e:
        print(f"端口 {port} 无法监听: {e}", flush=True)
        print("可换个端口：python serve.py 9443", flush=True)
        return 1
    httpd.socket = ctx.wrap_socket(httpd.socket, server_side=True)

    print("=" * 56, flush=True)
    print("BlueLink 网页已启动（HTTPS）", flush=True)
    print(f"  本机访问:  https://localhost:{port}/", flush=True)
    for ip in local_ips():
        if ip != "127.0.0.1":
            print(f"  手机访问:  https://{ip}:{port}/", flush=True)
    print("", flush=True)
    print("手机和电脑需在同一 Wi-Fi（仅用于首次加载网页；", flush=True)
    print("数据传输走蓝牙，不依赖这个网络）。", flush=True)
    print("首次打开会提示证书不安全 → 选择「继续访问」。", flush=True)
    print("按 Ctrl+C 停止。", flush=True)
    print("=" * 56, flush=True)

    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止", flush=True)
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
