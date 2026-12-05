"""Linux 服务端：BlueZ D-Bus GATT + 共享协议分发器。

与 Win 服务端共用 shared/ 的协议、帧、blob、消息模型，以及
server/shared/ 的 dispatcher 和 outbox；本文件只负责：

- org.bluez.GattService1 / GattCharacteristic1 注册到 /org/bluez/hci0
- org.bluez.LEAdvertisement1 广播 BlueLink Service UUID
- 上行 WriteValue -> UplinkAssembler -> Dispatcher
- 下行 PropertiesChanged(Value) 发送分片帧
- 局域网 HTTPS：PWA + 本机控制台 + 本机 API（数据仍只走 BLE）

运行（Linux，需要 BlueZ 和 D-Bus 权限）：
    python3 server.py
    python3 server.py --adapter /org/bluez/hci1 --downlink-chunk 100

测试（不需要真实蓝牙）：
    docker/linux-test/test_linux_bluez.py
"""

from __future__ import annotations

import argparse
import asyncio
import json
import mimetypes
import os
import re
import socket
import ssl
import subprocess
import sys
import threading
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO / "shared"))
sys.path.insert(0, str(_REPO / "server" / "shared"))

from protocol import (  # noqa: E402
    PROTOCOL_VERSION, SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID,
    MSG as MSG_DICT, HEARTBEAT_SECONDS, downlink_chunk_size,
)
from frame import UplinkAssembler, encode as frame_encode  # noqa: E402
from hub import Hub as ProtocolHub  # noqa: E402
from models import Message  # noqa: E402
from gen_certs import build_cert, local_ipv4  # noqa: E402
from protocol import (  # noqa: E402
    PROTOCOL_VERSION, SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID,
    MSG as MSG_DICT, HEARTBEAT_SECONDS, downlink_chunk_size,
    AUTH_OPEN, AUTH_TOKEN, BLE_FILE_LIMIT, short_name,
)
from guide import qr_svg  # noqa: E402
from logutil import append_log  # noqa: E402

MSG = SimpleNamespace(**MSG_DICT)

try:
    from dbus_fast import BusType, Message, MessageType, NameFlag, Variant
    from dbus_fast.aio import MessageBus
    from dbus_fast.service import (
        PropertyAccess,
        ServiceInterface,
        dbus_method,
        dbus_property,
    )
except ImportError:  # pragma: no cover - 只在没装依赖时触发
    print("缺少 dbus-fast：请先执行 pip install -r requirements.txt", file=sys.stderr)
    raise SystemExit(2)

try:
    import fcntl
except ImportError:  # pragma: no cover - 非 Linux 平台
    fcntl = None

LOG = Path(__file__).parent / "server.log"
INBOX = Path(__file__).parent / "inbox"
OUTBOX = Path(__file__).parent / "outbox"
CERTS = Path(__file__).parent / "certs"
LOCK = Path(__file__).parent / ".instance.lock"
CONSOLE = _REPO / "server" / "win" / "viewer.html"
WEB_DIST = _REPO / "client" / "web" / "dist"

# BLE 连接管理辅助脚本（root 执行，sudoers 授权本机免密调用；
# 未安装时相关 API 优雅降级为不可用，不影响服务主体）
BLECTL = Path("/usr/local/sbin/bluelink-blectl.sh")


def _blectl(args: list[str]) -> tuple[bool, str]:
    """调用 root 辅助脚本；返回 (ok, 输出)。"""
    if not BLECTL.exists():
        return False, "未安装 BLE 连接管理脚本（/usr/local/sbin/bluelink-blectl.sh）"
    try:
        p = subprocess.run([str(BLECTL), *args],
                           capture_output=True, text=True, timeout=8)
        if p.returncode != 0:
            return False, (p.stderr or p.stdout or "").strip() or f"退出码 {p.returncode}"
        return True, p.stdout.strip()
    except Exception as exc:
        return False, str(exc)


def _ble_connections() -> list[dict]:
    ok, out = _blectl(["list"])
    if not ok:
        return []
    rows = []
    for line in out.splitlines()[1:]:  # 跳过表头
        parts = line.split()
        if len(parts) >= 3:
            rows.append({"address": parts[0], "handle": parts[1],
                         "bluelink": parts[2] == "1"})
    return rows

# GATT 对象路径（BlueZ 要求 app 下的对象路径稳定）
APP_PATH = "/org/bluelink"
SERVICE_PATH = APP_PATH + "/service0"
UPLINK_PATH = SERVICE_PATH + "/char0"
DOWNLINK_PATH = SERVICE_PATH + "/char1"
ADV_PATH = "/org/bluelink_adv0"
BUS_NAME = "org.bluelink.server"
ADAPTER_PATH = "/org/bluez/hci0"
DEFAULT_PORT = 9443
LOCAL_IPS: set[str] = {"127.0.0.1", "localhost", "::1"}


def log(msg: str):
    print(append_log(LOG, msg), flush=True)


def local_ipv4s() -> list[str]:
    """本机 IPv4（含 127.0.0.1），用于控制台地址与本机接口白名单。"""
    ips: set[str] = {"127.0.0.1"}
    try:
        ip = local_ipv4()
        if ip:
            ips.add(ip)
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except Exception:
        pass
    return sorted(ips)


def acquire_single_instance():
    """同一 Linux 主机只允许一个中心，避免抢 BLE 广播和端口。"""
    if fcntl is None:
        return None
    handle = LOCK.open("a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        handle.close()
        return None
    return handle


def ensure_certs() -> tuple[Path, Path]:
    CERTS.mkdir(parents=True, exist_ok=True)
    cert_path, key_path = CERTS / "cert.pem", CERTS / "key.pem"
    if not (cert_path.exists() and key_path.exists()):
        from cryptography.hazmat.primitives import serialization

        key, cert, san = build_cert(local_ipv4())
        key_path.write_bytes(
            key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
        log("自签 HTTPS 证书已生成（客户端首次访问请点「高级 → 继续访问」）")
        for item in san:
            log(f"  SAN: {item.value}")
    return cert_path, key_path


def _opt_value(options: dict, key: str, default=None):
    """D-Bus a{sv} 里取普通值。"""
    value = options.get(key, default)
    return getattr(value, "value", value)


class BlueZHub:
    """BlueZ 传输层：连接和帧发送；协议逻辑在 ProtocolHub。"""

    def __init__(self, downlink: "DownlinkCharacteristic", chunk_limit: int):
        self.char = downlink
        self.chunk_limit = chunk_limit
        self.dev_names: dict[str, str] = {}
        self.conn_ids: set[str] = set()
        self.msg_id = 0
        self.send_lock = asyncio.Lock()

    @property
    def notifying(self) -> bool:
        return self.char.notifying

    # ---- ServerTransport 接口 ----
    def log(self, text: str) -> None:
        log(text)

    def set_conn(self, conn_id: str, client_id: str) -> None:
        self.dev_names[conn_id] = client_id
        self.conn_ids.add(conn_id)

    def conns_for(self, client_id: str) -> list[str]:
        return [cid for cid, did in self.dev_names.items() if did == client_id]

    def connected(self, client_id: str) -> bool:
        return any(did == client_id for did in self.dev_names.values())

    def remember_conn(self, conn_id: str) -> None:
        self.conn_ids.add(conn_id)

    async def send(self, msg: Message, to: str) -> None:
        """BlueZ 通知是特征级广播：所有订阅者都收到，由客户端按 dst/src 过滤。"""
        data = msg.to_json()
        async with self.send_lock:
            self.msg_id = (self.msg_id + 1) & 0xFFFF
            if self.msg_id == 0:
                self.msg_id = 1
            for frame in frame_encode(data, self.msg_id, self.chunk_limit):
                self.char.notify_frame(frame)
        log(f"下行 {msg.type} -> {len(data)} 字节（to={to} dst={msg.dst}）")



class GattService(ServiceInterface):
    """org.bluez.GattService1"""

    def __init__(self, characteristic_paths: list[str]):
        super().__init__("org.bluez.GattService1")
        self._characteristics = characteristic_paths

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return str(SERVICE_UUID)

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> "b":
        return True

    @dbus_property(access=PropertyAccess.READ)
    def Characteristics(self) -> "ao":
        return self._characteristics


class BaseCharacteristic(ServiceInterface):
    """org.bluez.GattCharacteristic1 的公共属性。"""

    def __init__(self, uuid, flags: list[str]):
        super().__init__("org.bluez.GattCharacteristic1")
        self._uuid = str(uuid)
        self._flags = flags
        self._value = b""
        self._notifying = False

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> "s":
        return self._uuid

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> "o":
        return SERVICE_PATH

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> "as":
        return self._flags

    @dbus_property(access=PropertyAccess.READ)
    def Value(self) -> "ay":
        return self._value

    @dbus_property(access=PropertyAccess.READ)
    def Notifying(self) -> "b":
        return self._notifying


class UplinkCharacteristic(BaseCharacteristic):
    """客户端写入的帧从这里进来。"""

    def __init__(self, on_write):
        super().__init__(UPLINK_UUID, ["write", "write-without-response"])
        self._on_write = on_write

    @dbus_method("WriteValue")
    async def write_value(self, value: "ay", options: "a{sv}") -> "":
        data = bytes(value)
        device = _opt_value(options, "device") or "bluez"
        self._on_write(str(device), data)


class DownlinkCharacteristic(BaseCharacteristic):
    """中心下行：StartNotify 后每次广播都用 PropertiesChanged 更新 Value。"""

    def __init__(self):
        super().__init__(DOWNLINK_UUID, ["notify"])

    @property
    def notifying(self) -> bool:
        return self._notifying

    @dbus_method("StartNotify")
    def start_notify(self) -> "":
        if not self._notifying:
            self._notifying = True
            self.emit_properties_changed({"Notifying": True})
            log("客户端已订阅下行通知")

    @dbus_method("StopNotify")
    def stop_notify(self) -> "":
        if self._notifying:
            self._notifying = False
            self.emit_properties_changed({"Notifying": False})
            log("客户端取消订阅下行通知")

    def notify_frame(self, frame: bytes):
        """发送一帧：更新 Value 并触发 PropertiesChanged。"""
        self._value = bytes(frame)
        self.emit_properties_changed({"Value": self._value})


class Advertisement(ServiceInterface):
    """org.bluez.LEAdvertisement1"""

    def __init__(self, local_name: str):
        super().__init__("org.bluez.LEAdvertisement1")
        self._local_name = local_name
        self._on_release = None

    def set_release_callback(self, callback) -> None:
        """BlueZ 释放广播时回调（连接占用/适配器重启等场景需要自动重注册）。"""
        self._on_release = callback

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> "s":
        return "peripheral"

    @dbus_property(access=PropertyAccess.READ)
    def ServiceUUIDs(self) -> "as":
        return [str(SERVICE_UUID)]

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> "s":
        return self._local_name

    @dbus_method("Release")
    def release(self) -> "":
        log("BlueZ 已释放广播对象")
        if self._on_release is not None:
            self._on_release()


async def dbus_call(
    bus: MessageBus, destination: str, path: str, interface: str,
    member: str, signature: str = "", body: list | None = None,
) -> list:
    """低层方法调用：失败时抛出带 error_name 的 RuntimeError。"""
    reply = await bus.call(Message(
        destination=destination, path=path, interface=interface,
        member=member, signature=signature, body=body or [],
    ))
    if reply.message_type == MessageType.ERROR:
        detail = reply.body[0] if reply.body else ""
        raise RuntimeError(f"{reply.error_name}: {detail}")
    return reply.body


async def read_adapter_address(bus: MessageBus, adapter: str) -> str:
    """读取适配器蓝牙地址；失败返回空串（只用于展示）。"""
    try:
        body = await dbus_call(
            bus, "org.bluez", adapter, "org.freedesktop.DBus.Properties", "Get",
            "ss", ["org.bluez.Adapter1", "Address"],
        )
        value = body[0] if body else ""
        return str(getattr(value, "value", value))
    except Exception:
        return ""


async def read_adapter_props(bus: MessageBus, adapter: str) -> dict:
    body = await dbus_call(
        bus, "org.bluez", adapter, "org.freedesktop.DBus.Properties", "GetAll",
        "s", ["org.bluez.Adapter1"],
    )
    return body[0] if body else {}


async def ensure_adapter_powered(bus: MessageBus, adapter: str) -> None:
    """适配器未开启时尝试 power on（BlueZ 注册广播要求 Powered=true）。"""
    props = await read_adapter_props(bus, adapter)
    if bool(_opt_value(props, "Powered", False)):
        return
    log("蓝牙适配器未开启，尝试 power on ...")
    await dbus_call(
        bus, "org.bluez", adapter, "org.freedesktop.DBus.Properties", "Set",
        "ssv", ["org.bluez.Adapter1", "Powered", Variant("b", True)],
    )
    for _ in range(10):
        await asyncio.sleep(0.2)
        props = await read_adapter_props(bus, adapter)
        if bool(_opt_value(props, "Powered", False)):
            log("蓝牙适配器已开启")
            return
    raise RuntimeError("蓝牙适配器仍处于关闭状态（可能被 rfkill 阻止）")


async def describe_adapter(bus: MessageBus, adapter: str) -> str:
    """注册广播失败时输出关键状态，便于区分权限/电源/能力问题。"""
    parts: list[str] = []
    try:
        props = await read_adapter_props(bus, adapter)
        parts.append(f"Powered={bool(_opt_value(props, 'Powered', False))}")
        parts.append(f"Address={_opt_value(props, 'Address', '?')}")
        parts.append(f"Discoverable={bool(_opt_value(props, 'Discoverable', False))}")
    except Exception as exc:
        parts.append(f"Adapter1 读取失败: {exc}")
    try:
        adv = (await dbus_call(
            bus, "org.bluez", adapter, "org.freedesktop.DBus.Properties", "GetAll",
            "s", ["org.bluez.LEAdvertisingManager1"],
        ))[0]
        for key in ("SupportedInstances", "ActiveInstances", "SupportedIncludes"):
            if key in adv:
                parts.append(f"{key}={_opt_value(adv, key)}")
    except Exception as exc:
        parts.append(f"LEAdvertisingManager1 读取失败: {exc}")
    return "  ".join(parts)


async def register_advertisement(bus: MessageBus, adapter: str, attempts: int = 3) -> None:
    """注册 BLE 广播；短暂状态抖动时重试，全部失败才抛出。"""
    last_exc: Exception | None = None
    for attempt in range(attempts):
        try:
            await dbus_call(
                bus, "org.bluez", adapter, "org.bluez.LEAdvertisingManager1",
                "RegisterAdvertisement", "oa{sv}", [ADV_PATH, {}],
            )
            return
        except Exception as exc:
            last_exc = exc
            log(f"注册 BLE 广播失败（第 {attempt + 1}/{attempts} 次）：{exc}")
            if attempt + 1 < attempts:
                await asyncio.sleep(1)
    assert last_exc is not None
    raise last_exc


async def connect_bus(address: str | None) -> MessageBus:
    if address:
        return await MessageBus(bus_address=address).connect()
    try:
        return await MessageBus(bus_type=BusType.SYSTEM).connect()
    except (FileNotFoundError, ConnectionError) as exc:
        raise RuntimeError(
            "连不上系统 D-Bus（通常是 /run/dbus/system_bus_socket 不存在）。\n"
            "请确认 dbus 服务在运行；容器/无 systemd 环境可用 "
            "BLUELINK_DBUS_ADDRESS 指向私有总线。"
        ) from exc


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="BlueLink Linux 服务端（BlueZ D-Bus）")
    parser.add_argument("--adapter", default=os.environ.get("BLUELINK_ADAPTER", ADAPTER_PATH),
                        help="BlueZ 适配器对象路径，默认 /org/bluez/hci0")
    parser.add_argument("--dbus-address", default=os.environ.get("BLUELINK_DBUS_ADDRESS"),
                        help="私有 D-Bus 地址（测试用），默认系统总线")
    parser.add_argument("--local-name", default="BlueLink",
                        help="完整服务端名（广播短名 BL-xxxx 由 server_id 派生）")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="HTTPS 端口，默认 9443")
    parser.add_argument("--downlink-chunk", type=int, default=512,
                        help="下行单帧载荷上限，默认 512；真机丢帧时调小（如 100）")
    parser.add_argument("--auth", choices=(AUTH_OPEN, AUTH_TOKEN), default=AUTH_OPEN,
                        help="认证模式：open（默认）或 token")
    parser.add_argument("--token", default="", help="token 模式的配对码；留空自动生成")
    parser.add_argument("--doctor", action="store_true", help="只做启动前自检，不启动服务")
    return parser.parse_args(argv)


async def run_doctor(args) -> int:
    """启动前自检：BlueZ 适配器/广播接口、证书、端口、网页产物、收件箱。"""
    from doctor import (
        Report, check_certs, check_inbox, check_port,
        check_static, check_state,
    )

    root = Path(__file__).parent
    report = Report()
    report.good("运行环境", f"Python {sys.version.split()[0]}  {sys.platform}  {root}")

    data = check_state(report, root / "state.json")
    if data.get("server_id"):
        report.good("广播短名", short_name(data["server_id"]))

    bus = None
    try:
        bus = await connect_bus(args.dbus_address)
        report.good("D-Bus 已连接", bus.unique_name)
    except Exception as exc:
        report.bad("BlueZ / D-Bus 不可用", f"{exc}\n请确认 bluetoothd 正在运行。")

    if bus is not None:
        try:
            props = await read_adapter_props(bus, args.adapter)
            powered = bool(_opt_value(props, "Powered", False))
            address = str(_opt_value(props, "Address", "") or "")
            alias = str(_opt_value(props, "Alias", "") or "")
            if powered:
                report.good("蓝牙适配器已开启", f"{alias or args.adapter}  {address}")
            else:
                report.bad("蓝牙适配器未开启", f"{args.adapter}\n执行：bluetoothctl power on")
        except Exception as exc:
            report.bad("读不到适配器", f"{args.adapter}: {exc}")

        try:
            adv = (await dbus_call(
                bus, "org.bluez", args.adapter, "org.freedesktop.DBus.Properties", "GetAll",
                "s", ["org.bluez.LEAdvertisingManager1"],
            ))[0]
            supported = _opt_value(adv, "SupportedInstances", None)
            active = _opt_value(adv, "ActiveInstances", None)
            includes = _opt_value(adv, "SupportedIncludes", None)
            if supported == 0:
                report.bad("适配器不支持 BLE 广播", "SupportedInstances=0，换适配器或换机器。")
            else:
                report.good("BLE 广播接口可用",
                            f"SupportedInstances={supported}  ActiveInstances={active}  "
                            f"SupportedIncludes={includes}")
        except Exception as exc:
            report.bad("缺少 LEAdvertisingManager1", f"{args.adapter}: {exc}")

        if hasattr(os, "geteuid") and os.geteuid() != 0:
            report.warn("当前不是 root", "BlueZ 注册广播通常需要 root 或 CAP_NET_ADMIN；"
                                        "启动报权限错误时用 sudo 运行。")
        try:
            bus.disconnect()
        except Exception:
            pass

    cert, key = CERTS / "cert.pem", CERTS / "key.pem"
    if cert.exists() and key.exists():
        check_certs(report, cert, key)
    else:
        report.warn("HTTPS 证书", "首次启动会自动生成自签证书。")
    check_port(report, args.port)
    check_static(report, WEB_DIST)
    check_inbox(report, INBOX)

    try:
        svg = qr_svg("https://localhost/")
        if b"<svg" in svg[:200]:
            report.good("二维码依赖可用")
        else:
            report.warn("二维码输出异常", "qrcode 生成了非 SVG 内容")
    except Exception as exc:
        report.warn("二维码不可用", f"{exc}\n安装 requirements.txt 后重试。")

    return report.finish("BlueLink Linux 服务端 doctor")


def make_http_server(protocol_hub: ProtocolHub, port: int,
                     cert: Path, key: Path, loop: asyncio.AbstractEventLoop,
                     server_info: dict | None = None) -> ThreadingHTTPServer:
    static_root = WEB_DIST if (WEB_DIST / "index.html").exists() else _REPO / "_no_static_"
    info = server_info if server_info is not None else {}

    class Handler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(static_root), **kw)

        def log_message(self, *a):
            pass

        def _is_local(self) -> bool:
            ip = self.client_address[0]
            return ip.removeprefix("::ffff:") in LOCAL_IPS

        def _api_ok(self) -> bool:
            if not self._is_local():
                return False
            origin = self.headers.get("Origin")
            if not origin:
                return True
            try:
                return urlparse(origin).hostname in LOCAL_IPS
            except Exception:
                return False

        def _json(self, code: int, obj: dict):
            body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _html(self, path: Path):
            try:
                body = path.read_bytes()
            except OSError:
                return self._json(500, {"ok": False, "error": "页面文件缺失"})
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _svg(self, body: bytes):
            self.send_response(200)
            self.send_header("Content-Type", "image/svg+xml; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self, length: int, limit: int = 4096):
            if length <= 0 or length > limit:
                return None
            try:
                return json.loads(self.rfile.read(length).decode("utf-8"))
            except Exception:
                return None

        def _index_or_hint(self):
            if static_root == WEB_DIST:
                return self._html(WEB_DIST / "index.html")
            return self._json(503, {"ok": False, "error": "未找到 client/web/dist，请先 npm run build"})

        def _reveal(self, payload: dict):
            safe = Path(str(payload.get("name", ""))).name
            if not safe:
                return self._json(400, {"ok": False, "error": "缺少文件名"})
            target = (INBOX / safe).resolve()
            if target.parent != INBOX.resolve() or not target.is_file():
                return self._json(404, {"ok": False, "error": "文件不存在"})
            try:
                subprocess.Popen(["xdg-open", str(target.parent)])
                return self._json(200, {"ok": True})
            except OSError as exc:
                return self._json(500, {"ok": False, "error": f"打开文件夹失败: {exc}"})

        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/", "/console"):
                if path == "/console" and not self._is_local():
                    return self._json(403, {"ok": False, "error": "控制台仅限本机访问"})
                if path == "/":
                    return self._index_or_hint()
                return self._html(CONSOLE)
            if path == "/app":
                return self._index_or_hint()
            if path == "/api/qr.svg":
                if not self._api_ok():
                    return self._json(403, {"ok": False, "error": "接口仅限本机访问"})
                url = (parse_qs(parsed.query).get("url") or [""])[0]
                if not url:
                    lan = [f"https://{ip}:{port}/" for ip in LOCAL_IPS
                           if ip not in ("127.0.0.1", "localhost", "::1")]
                    url = lan[0] if lan else f"https://localhost:{port}/"
                host = urlparse(url).hostname or ""
                if (len(url) > 300 or not url.startswith(("http://", "https://"))
                        or host not in LOCAL_IPS):
                    return self._json(400, {"ok": False, "error": "二维码地址无效"})
                try:
                    return self._svg(qr_svg(url))
                except Exception as exc:
                    return self._json(503, {"ok": False, "error": f"二维码不可用: {exc}"})
            if path == "/api/ble/connections":
                if not self._api_ok():
                    return self._json(403, {"ok": False, "error": "接口仅限本机访问"})
                return self._json(200, {"ok": True, "connections": _ble_connections()})
            if path == "/api/messages":
                if not self._api_ok():
                    return self._json(403, {"ok": False, "error": "接口仅限本机访问"})
                try:
                    fut = asyncio.run_coroutine_threadsafe(protocol_hub.snapshot(), loop)
                    snap = fut.result(timeout=2)
                    snap.update({
                        "advertising": info.get("ble_status") in ("ok", "external"),
                        "ble_error": info.get("ble_error") or None,
                        "port": port,
                        "tls": True,
                        "urls": {"lan": [f"https://{ip}:{port}/" for ip in sorted(LOCAL_IPS)
                                          if ":" not in ip]},
                        "inbox": str(protocol_hub.inbox),
                        "outbox": {
                            "items": [{
                                "blob_id": j.transfer_id, "name": j.name,
                                "mime": j.mime, "size": j.size, "created": j.created,
                                "delivered_count": 1 if j.state == "done" else 0,
                            } for j in protocol_hub.outgoing.values()],
                            "total_bytes": sum(j.size for j in protocol_hub.outgoing.values()),
                            "limit": 200 * 1024 * 1024,
                        },
                    })
                    snap["server"].update({
                        "short_name": info.get("short_name", ""),
                        "address": info.get("address", ""),
                        "hostname": info.get("hostname", ""),
                        "ble_status": info.get("ble_status", "unknown"),
                        "ble_error": info.get("ble_error", ""),
                    })
                    return self._json(200, snap)
                except Exception as exc:
                    return self._json(500, {"ok": False, "error": f"状态读取失败: {exc}"})
            if static_root == WEB_DIST:
                return super().do_GET()
            return self._json(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            routes = ("/send", "/upload", "/api/reveal",
                      "/api/outbox/delete", "/api/outbox/redeliver",
                      "/api/ble/disconnect", "/api/messages/clear")
            if path not in routes:
                return self._json(404, {"ok": False, "error": "not found"})
            if not self._api_ok():
                return self._json(403, {"ok": False, "error": "接口仅限本机访问"})
            try:
                length = int(self.headers.get("Content-Length", "0") or 0)
            except ValueError:
                return self._json(400, {"ok": False, "error": "Content-Length 无效"})

            if path == "/send":
                if length <= 0 or length > 256 * 1024:
                    return self._json(413, {"ok": False, "error": "文本过长"})
                try:
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                text = str(payload.get("text", ""))
                if not text and isinstance(payload.get("data"), dict):
                    # 新版控制台发送 {"type":"text","data":{"text":...}}
                    text = str(payload["data"].get("text", ""))
                dst = str(payload.get("dst") or "*")
                try:
                    fut = asyncio.run_coroutine_threadsafe(
                        protocol_hub.local_text(text, dst), loop)
                    fut.result(timeout=3)
                except Exception as exc:
                    return self._json(400, {"ok": False, "error": str(exc)})
                online = sum(1 for p in protocol_hub.peers.values() if p.online)
                return self._json(200, {"ok": True, "clients": online})

            if path == "/api/reveal":
                payload = self._read_json(length)
                return (self._reveal(payload) if payload is not None
                        else self._json(400, {"ok": False, "error": "JSON 格式错误"}))

            if path == "/api/outbox/delete":
                payload = self._read_json(length)
                if payload is None:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                if not protocol_hub.delete_transfer(str(payload.get("blob_id", ""))):
                    return self._json(404, {"ok": False, "error": "文件不在队列中"})
                return self._json(200, {"ok": True})

            if path == "/api/messages/clear":
                n = protocol_hub.clear_history()
                return self._json(200, {"ok": True, "cleared": n})

            if path == "/api/ble/disconnect":
                payload = self._read_json(length)
                if payload is None:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                mode = str(payload.get("mode", "handle"))
                if mode == "foreign":
                    ok, out = _blectl(["disconnect-foreign"])
                    n = 0
                    for line in out.splitlines():
                        if line.startswith("disconnected="):
                            try:
                                n = int(line.split("=", 1)[1])
                            except ValueError:
                                pass
                    return self._json(200 if ok else 503,
                                      {"ok": ok, "disconnected": n,
                                       "error": None if ok else out})
                address = str(payload.get("address", "") or payload.get("handle", "")).strip()
                if not address or not re.fullmatch(r"[0-9A-Fa-f:]+", address):
                    return self._json(400, {"ok": False, "error": "缺少合法的蓝牙地址"})
                ok, out = _blectl(["disconnect", address])
                return self._json(200 if ok else 503,
                                  {"ok": ok, "error": None if ok else out})

            if path == "/api/outbox/redeliver":
                payload = self._read_json(length)
                if payload is None:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                ok = asyncio.run_coroutine_threadsafe(
                    protocol_hub.redeliver(str(payload.get("blob_id", ""))), loop).result(timeout=3)
                if not ok:
                    return self._json(404, {"ok": False, "error": "文件不在队列中"})
                return self._json(200, {"ok": True})

            qs = parse_qs(urlparse(self.path).query)
            name = Path((qs.get("name") or ["file.bin"])[0]).name or "file.bin"
            dst = (qs.get("dst") or ["*"])[0] or "*"
            if length <= 0:
                return self._json(400, {"ok": False, "error": "空文件"})
            if length > BLE_FILE_LIMIT:
                return self._json(413, {"ok": False, "error": "文件超过 20MB"})
            data = self.rfile.read(length)
            if len(data) != length:
                return self._json(400, {"ok": False, "error": "上传不完整"})
            tmp = protocol_hub.transfers / f"upload-{datetime.now():%Y%m%d%H%M%S%f}-{name}"
            try:
                tmp.write_bytes(data)
                fut = asyncio.run_coroutine_threadsafe(protocol_hub.local_file(tmp, dst, name=name), loop)
                tid = fut.result(timeout=3)
            except ValueError as exc:
                return self._json(400, {"ok": False, "error": str(exc)})
            except Exception as exc:
                return self._json(500, {"ok": False, "error": f"保存失败: {exc}"})
            finally:
                tmp.unlink(missing_ok=True)
            online = sum(1 for p in protocol_hub.peers.values() if p.online)
            return self._json(202, {"ok": True, "transfer_id": tid, "queued": True,
                                    "clients": online})

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert), str(key))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    return server


async def main(args) -> int:
    lock = acquire_single_instance()
    if lock is None:
        log("已有一个 BlueLink 服务端在运行，退出。")
        return 1
    log("===== 启动 =====")
    log(f"日志文件: {LOG}")

    log("Linux 服务端启动（BlueZ D-Bus + v2 中枢）")
    log(f"适配器={args.adapter} 服务 UUID={SERVICE_UUID}")

    loop = asyncio.get_running_loop()
    messages: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
    assembler = UplinkAssembler(
        lambda cid, data: loop.call_soon_threadsafe(messages.put_nowait, (cid, data))
    )

    downlink = DownlinkCharacteristic()
    hub = BlueZHub(downlink, downlink_chunk_size(args.downlink_chunk))
    protocol_hub = ProtocolHub(
        Path(__file__).parent, hub,
        server_name=args.local_name,
        auth_mode=args.auth,
        token=args.token,
    )
    short = short_name(protocol_hub.server_id)
    LOCAL_IPS.update(local_ipv4s())
    log(f"服务端身份: {protocol_hub.server_id}  短名: {short}")

    def on_write(conn_id: str, chunk: bytes):
        hub.remember_conn(conn_id)
        try:
            assembler.feed(conn_id, chunk)
        except Exception as exc:
            log(f"丢弃坏帧（{conn_id}）: {exc}")

    uplink = UplinkCharacteristic(on_write)
    service = GattService([UPLINK_PATH, DOWNLINK_PATH])
    adv = Advertisement(short)
    server_info: dict = {
        "short_name": short, "address": "", "hostname": socket.gethostname(),
        "ble_status": "unknown", "ble_error": "",
    }
    bus = None
    http_server = None
    tasks: list[asyncio.Task] = []
    adv_event = asyncio.Event()
    shutting_down = False

    def on_adv_released():
        """BlueZ 释放广播（例如适配器被其他连接占用）后触发自动重注册。"""
        if shutting_down:
            return
        log("广播被释放，准备重新注册...")
        server_info["ble_status"] = "released"
        server_info["ble_error"] = "BlueZ 已释放广播对象（适配器可能被其他连接占用）"
        adv_event.set()

    adv.set_release_callback(on_adv_released)

    async def advertising_watchdog():
        while True:
            await adv_event.wait()
            adv_event.clear()
            while not shutting_down:
                try:
                    await register_advertisement(bus, args.adapter)
                    server_info["ble_status"] = "ok"
                    server_info["ble_error"] = ""
                    log("BLE 广播已启动（重新注册）")
                    break
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    server_info["ble_status"] = "failed"
                    server_info["ble_error"] = str(exc)
                    log(f"BLE 广播重新注册失败：{exc}；5 秒后重试")
                    await asyncio.sleep(5)
    try:
        bus = await connect_bus(args.dbus_address)
        log(f"D-Bus 已连接：{bus.unique_name}")
        try:
            await ensure_adapter_powered(bus, args.adapter)
        except Exception as exc:
            log(f"开启适配器失败：{exc}（继续尝试注册广播）")
        server_info["address"] = await read_adapter_address(bus, args.adapter)
        if server_info["address"]:
            log(f"蓝牙地址: {server_info['address']}")
        for path, obj in (
            (SERVICE_PATH, service),
            (UPLINK_PATH, uplink), (DOWNLINK_PATH, downlink),
            (ADV_PATH, adv),
        ):
            bus.export(path, obj)
        try:
            await bus.request_name(BUS_NAME, NameFlag.DO_NOT_QUEUE)
            log(f"已申请总线名 {BUS_NAME}")
        except Exception as exc:
            log(f"申请总线名 {BUS_NAME} 失败（不影响 GATT）：{exc}")

        await dbus_call(
            bus, "org.bluez", args.adapter, "org.bluez.GattManager1",
            "RegisterApplication", "oa{sv}", [APP_PATH, {}],
        )
        log("GATT 服务已注册")
        ble_error = ""
        if os.environ.get("BLUELINK_NO_ADVERTISE") == "1":
            # 某些 Realtek 适配器 + 老内核的 extended advertising 有 bug：
            # BlueZ 用 instance 1 作为 handle 会拿到 Unknown Advertising Identifier。
            # 此时广播由外部用 handle 0 配置，这里只注册 GATT/HTTPS。
            log("跳过 BlueZ 广播注册（BLUELINK_NO_ADVERTISE=1，广播由外部配置）")
        else:
            try:
                await register_advertisement(bus, args.adapter)
                log("BLE 广播已启动")
            except Exception as exc:
                ble_error = str(exc)
                log("BLE 广播未启动：")
                for line in ble_error.splitlines():
                    log(f"  {line}")
                log(f"适配器状态：{await describe_adapter(bus, args.adapter)}")
                log("可尝试：sudo systemctl restart bluetooth；"
                    "sudo rfkill unblock bluetooth；sudo hciconfig <hciX> reset")
                log("中心继续运行：本机控制台可用，手机暂时无法连接。")
        if os.environ.get("BLUELINK_NO_ADVERTISE") == "1":
            server_info["ble_status"] = "external"
        else:
            server_info["ble_status"] = "failed" if ble_error else "ok"
        server_info["ble_error"] = ble_error

        cert, key = ensure_certs()
        http_server = make_http_server(protocol_hub, args.port, cert, key, loop,
                                       server_info=server_info)
        threading.Thread(target=http_server.serve_forever, daemon=True).start()
        log(f"HTTPS 已启动：https://localhost:{args.port}/console")
        lan = [f"https://{ip}:{args.port}/" for ip in LOCAL_IPS
               if ip not in ("127.0.0.1", "localhost", "::1")]
        if lan:
            log(f"手机页面：{lan[0]}")
        if protocol_hub.auth_mode == AUTH_TOKEN:
            log(f"配对码: {protocol_hub.token}")
        if not WEB_DIST.exists():
            log("警告：未找到 client/web/dist，手机页面不可用")
        if ble_error:
            log("BLE 广播不可用；本机控制台仍可打开，手机暂时无法发现此中心")
        else:
            log("手机蓝牙列表里选择 " + short + "（Linux 广播名）")

        async def read_loop():
            while True:
                conn_id, data = await messages.get()
                try:
                    await protocol_hub.handle(conn_id, data)
                except Exception as exc:
                    log(f"处理消息异常: {exc!r}")

        async def heartbeat_loop():
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                await protocol_hub.heartbeat()
                await protocol_hub.tick()

        tasks = [
            asyncio.create_task(read_loop()),
            asyncio.create_task(heartbeat_loop()),
            asyncio.create_task(advertising_watchdog()),
        ]
        log("等待设备连接... (Ctrl+C 退出)")
        await asyncio.Event().wait()
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        log("BlueLink 启动失败：")
        for line in str(exc).splitlines():
            log(f"  {line}")
        log("请检查：1) BlueZ 已安装并运行（bluetoothd）；2) 适配器存在且已打开；")
        log("        3) 当前用户有 D-Bus/BlueZ 权限（通常需 root 或 CAP_NET_ADMIN）；")
        log("        4) 适配器支持 BLE Peripheral 广播角色。")
        return 1
    finally:
        shutting_down = True
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if http_server is not None:
            http_server.shutdown()
        if bus is not None:
            for path, obj in (
                (ADV_PATH, adv), (SERVICE_PATH, service),
                (UPLINK_PATH, uplink), (DOWNLINK_PATH, downlink),
            ):
                try:
                    bus.unexport(path, obj)
                except Exception:
                    pass
            try:
                bus.disconnect()
            except Exception:
                pass
        if lock is not None:
            lock.close()
    log("已停止")
    return 0


def run(argv=None) -> int:
    args = parse_args(argv)
    if args.doctor:
        return asyncio.run(run_doctor(args))
    return asyncio.run(main(args))


if __name__ == "__main__":
    raise SystemExit(run())
