"""服务端 doctor：把启动前最容易踩的坑逐项检查成可读报告。

Win/Linux 共用通用项（证书、端口、网页产物、收件箱、状态文件）；
蓝牙适配器能力由各自的 server 提供（平台 API 不同）。
"""

from __future__ import annotations

import http.client
import json
import socket
import ssl
import tempfile
from datetime import datetime, timezone
from pathlib import Path


class Report:
    def __init__(self) -> None:
        self.items: list[tuple[str, str, str]] = []

    def good(self, title: str, detail: str = "") -> None:
        self.items.append(("ok", title, detail))

    def warn(self, title: str, detail: str = "") -> None:
        self.items.append(("warn", title, detail))

    def bad(self, title: str, detail: str = "") -> None:
        self.items.append(("bad", title, detail))

    def finish(self, title: str) -> int:
        marks = {"ok": "[OK]", "warn": "[!] ", "bad": "[X] "}
        print(title)
        print("-" * 56)
        for level, head, detail in self.items:
            print(f"{marks[level]} {head}")
            for line in detail.splitlines():
                if line.strip():
                    print(f"   {line}")
        failed = any(level == "bad" for level, _, _ in self.items)
        print("-" * 56)
        print("结论：" + ("有必须处理的问题，见上方 [X]" if failed else "检查通过，可以启动"))
        return 1 if failed else 0


def cert_expiry(path: Path) -> datetime | None:
    try:
        decoded = ssl._ssl._test_decode_cert(str(path))  # type: ignore[attr-defined]
        return datetime.strptime(
            decoded["notAfter"], "%b %d %H:%M:%S %Y %Z"
        ).replace(tzinfo=timezone.utc)
    except Exception:
        return None


def check_certs(report: Report, cert: Path, key: Path) -> None:
    if not cert.is_file() or not key.is_file():
        report.warn("HTTPS 证书", "未找到 cert.pem/key.pem；首次启动会自动生成。")
        return
    expiry = cert_expiry(cert)
    if expiry is None:
        report.warn("HTTPS 证书", f"证书存在但无法读取有效期：{cert}")
        return
    days = (expiry - datetime.now(timezone.utc)).days
    if days < 0:
        report.bad("HTTPS 证书已过期", f"{cert}\n请删除 certs 目录后重启，让服务端重新生成。")
    elif days < 30:
        report.warn("HTTPS 证书即将过期", f"剩余 {days} 天：{cert}")
    else:
        report.good("HTTPS 证书有效", f"剩余 {days} 天：{cert}")


def _probe_bluelink(port: int) -> dict | None:
    """端口被占用时，确认占用者是不是正在运行的 BlueLink。"""
    for scheme in ("https", "http"):
        try:
            if scheme == "https":
                ctx = ssl._create_unverified_context()
                conn = http.client.HTTPSConnection("127.0.0.1", port, timeout=1.5, context=ctx)
            else:
                conn = http.client.HTTPConnection("127.0.0.1", port, timeout=1.5)
            conn.request("GET", "/api/messages")
            resp = conn.getresponse()
            body = resp.read(200000)
            conn.close()
            data = json.loads(body.decode("utf-8"))
            server = data.get("server") or {}
            if server.get("server_id"):
                return server
        except Exception:
            continue
    return None


def check_port(report: Report, port: int) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        sock.bind(("0.0.0.0", port))
    except OSError as exc:
        running = _probe_bluelink(port)
        if running:
            report.good(
                f"端口 {port} 已被运行中的 BlueLink 占用",
                f"server_id: {running.get('server_id')}  名称: {running.get('name')}",
            )
        else:
            report.bad(f"端口 {port} 被其他程序占用", f"{exc}\n换端口：--port {port + 1}")
    else:
        report.good(f"端口 {port} 可用")
    finally:
        sock.close()


def check_static(report: Report, dist: Path) -> None:
    if (dist / "index.html").is_file():
        report.good("手机页面（PWA）已构建", str(dist))
    else:
        report.warn(
            "手机页面未构建",
            f"缺少 {dist / 'index.html'}\n"
            "手机仍可通过控制台复制地址，但页面打不开；执行：cd client/web && npm run build",
        )


def check_inbox(report: Report, inbox: Path) -> None:
    try:
        inbox.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=inbox, prefix=".doctor-", delete=True):
            pass
    except OSError as exc:
        report.bad("收件箱不可写", f"{inbox}\n{exc}")
    else:
        report.good("收件箱可写", str(inbox))


def read_state(state_file: Path) -> dict:
    try:
        data = json.loads(state_file.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def check_state(report: Report, state_file: Path) -> dict:
    data = read_state(state_file)
    if not data:
        report.warn("首次运行", "还没有 state.json；启动后会生成 server_id 与短名。")
        return {}
    if not data.get("server_id"):
        report.warn("状态文件缺少 server_id", str(state_file))
        return data
    report.good("服务端身份", f"server_id: {data['server_id']}")
    return data
