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
from message import Message  # noqa: E402
from outbox import Outbox, OutboxFull  # noqa: E402
from dispatcher import Dispatcher  # noqa: E402
from gen_certs import build_cert, local_ipv4  # noqa: E402

MSG = SimpleNamespace(**MSG_DICT)

try:
    from dbus_fast import BusType, Message, MessageType, NameFlag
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
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    try:
        with LOG.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass


def save_blob(t) -> str:
    INBOX.mkdir(parents=True, exist_ok=True)
    name = Path(t.name).name or "file.bin"
    target = INBOX / name
    if target.exists():
        stem, suffix = target.stem, target.suffix
        i = 1
        while (INBOX / f"{stem}-{i}{suffix}").exists():
            i += 1
        target = INBOX / f"{stem}-{i}{suffix}"
    target.write_bytes(t.data())
    log(f"文件已保存: {target}（{len(t.data())} 字节）")
    return target.name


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
    """BlueZ 传输层：只管连接和帧发送，协议逻辑交给 Dispatcher。"""

    def __init__(self, downlink: "DownlinkCharacteristic", chunk_limit: int):
        self.char = downlink
        self.chunk_limit = chunk_limit
        self.dev_names: dict[str, str] = {}
        self.conn_ids: set[str] = set()
        self.msg_id = 0
        self.send_lock = asyncio.Lock()
        self.dispatcher: Dispatcher | None = None

    @property
    def notifying(self) -> bool:
        return self.char.notifying

    # ---- ServerTransport 接口 ----
    def log(self, text: str) -> None:
        log(text)

    def set_dev(self, conn_id: str, dev_id: str) -> None:
        self.dev_names[conn_id] = dev_id

    def dev_ids(self) -> dict[str, str]:
        return dict(self.dev_names)

    def conns_for_dev(self, dev_id: str) -> list[str]:
        return [cid for cid, did in self.dev_names.items() if did == dev_id]

    def connected(self, conn_id: str) -> bool:
        return conn_id in self.conn_ids

    def client_snapshot(self) -> list[dict]:
        return [
            {"id": self.dev_names.get(cid, cid[-12:]), "mtu": self.chunk_limit}
            for cid in self.conn_ids
        ]

    def remember_conn(self, conn_id: str) -> None:
        self.conn_ids.add(conn_id)

    async def broadcast(
        self,
        msg: Message,
        dst: str | None = None,
        exclude: str | None = None,
    ) -> None:
        """BlueZ 通知是特征级广播：所有订阅者都收到，由客户端按 dst/src 过滤。"""
        data = msg.to_json()
        dst = dst or msg.dst
        async with self.send_lock:
            self.msg_id = (self.msg_id + 1) & 0xFFFF
            if self.msg_id == 0:
                self.msg_id = 1
            for frame in frame_encode(data, self.msg_id, self.chunk_limit):
                self.char.notify_frame(frame)
        log(f"下行 {msg.type} -> {len(data)} 字节（dst={dst or '*'}）")

    async def snapshot(self) -> dict:
        snap = self.dispatcher.snapshot({
            "advertising": True,
            "ble_error": None,
            "port": DEFAULT_PORT,
            "tls": True,
            "urls": {"lan": [f"https://{ip}:{DEFAULT_PORT}/" for ip in sorted(LOCAL_IPS)
                              if ":" not in ip]},
            "inbox": str(INBOX),
        })
        if self.dispatcher.outbox is not None:
            snap["outbox"] = self.dispatcher.outbox.summary()
        return snap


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
    parser.add_argument("--local-name", default="BlueLink", help="BLE 广播名称")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT, help="HTTPS 端口，默认 9443")
    parser.add_argument("--downlink-chunk", type=int, default=512,
                        help="下行单帧载荷上限，默认 512；真机丢帧时调小（如 100）")
    return parser.parse_args(argv)


def make_http_server(hub: BlueZHub, dispatcher: Dispatcher, outbox: Outbox, port: int,
                     cert: Path, key: Path, loop: asyncio.AbstractEventLoop) -> ThreadingHTTPServer:
    static_root = WEB_DIST if (WEB_DIST / "index.html").exists() else _REPO / "_no_static_"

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
            path = urlparse(self.path).path
            if path in ("/", "/console"):
                if path == "/console" and not self._is_local():
                    return self._json(403, {"ok": False, "error": "控制台仅限本机访问"})
                if path == "/":
                    return self._index_or_hint()
                return self._html(CONSOLE)
            if path == "/app":
                return self._index_or_hint()
            if path == "/api/messages":
                if not self._api_ok():
                    return self._json(403, {"ok": False, "error": "接口仅限本机访问"})
                try:
                    fut = asyncio.run_coroutine_threadsafe(hub.snapshot(), loop)
                    return self._json(200, fut.result(timeout=2))
                except Exception as exc:
                    return self._json(500, {"ok": False, "error": f"状态读取失败: {exc}"})
            if static_root == WEB_DIST:
                return super().do_GET()
            return self._json(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            path = urlparse(self.path).path
            routes = ("/send", "/upload", "/api/reveal",
                      "/api/outbox/delete", "/api/outbox/redeliver")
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
                    msg = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                msg.setdefault("type", MSG.TEXT)
                msg.setdefault("src", "center")
                msg.setdefault("dst", "*")
                msg.setdefault("id", "loop-" + datetime.now().strftime("%H%M%S%f"))
                asyncio.run_coroutine_threadsafe(
                    dispatcher.handle("__center__", json.dumps(msg).encode("utf-8")),
                    loop,
                )
                return self._json(200, {"ok": True, "clients": len(hub.conn_ids)})

            if path == "/api/reveal":
                payload = self._read_json(length)
                return (self._reveal(payload) if payload is not None
                        else self._json(400, {"ok": False, "error": "JSON 格式错误"}))

            if path == "/api/outbox/delete":
                payload = self._read_json(length)
                if payload is None:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                if not outbox.delete(str(payload.get("blob_id", ""))):
                    return self._json(404, {"ok": False, "error": "文件不在队列中"})
                return self._json(200, {"ok": True})

            if path == "/api/outbox/redeliver":
                payload = self._read_json(length)
                if payload is None:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                blob_id = str(payload.get("blob_id", ""))
                if not outbox.clear_delivered(blob_id):
                    return self._json(404, {"ok": False, "error": "文件不在队列中"})
                asyncio.run_coroutine_threadsafe(
                    dispatcher.enqueue_for_online(blob_id), loop)
                return self._json(200, {"ok": True})

            qs = parse_qs(urlparse(self.path).query)
            name = Path((qs.get("name") or ["file.bin"])[0]).name or "file.bin"
            mime = (qs.get("mime") or [mimetypes.guess_type(name)[0]
                                       or "application/octet-stream"])[0]
            if length <= 0:
                return self._json(400, {"ok": False, "error": "空文件"})
            data = self.rfile.read(length)
            if len(data) != length:
                return self._json(400, {"ok": False, "error": "上传不完整"})
            try:
                entry = outbox.add(name, mime, data)
            except OutboxFull as exc:
                return self._json(413, {"ok": False, "error": str(exc)})
            except OSError as exc:
                return self._json(500, {"ok": False, "error": f"保存失败: {exc}"})
            asyncio.run_coroutine_threadsafe(
                dispatcher.enqueue_for_online(entry["blob_id"]), loop)
            return self._json(202, {"ok": True, "blob_id": entry["blob_id"], "queued": True})

    server = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.load_cert_chain(str(cert), str(key))
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    return server


async def main(args) -> int:
    LOG.write_text("", encoding="utf-8")
    lock = acquire_single_instance()
    if lock is None:
        log("已有一个 BlueLink 服务端在运行，退出。")
        return 1

    log("Linux 服务端启动（BlueZ D-Bus + 共享协议分发器）")
    log(f"适配器={args.adapter} 服务 UUID={SERVICE_UUID}")

    outbox = Outbox(OUTBOX)
    outbox.load()
    loop = asyncio.get_running_loop()
    messages: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()
    assembler = UplinkAssembler(
        lambda cid, data: loop.call_soon_threadsafe(messages.put_nowait, (cid, data))
    )

    downlink = DownlinkCharacteristic()
    hub = BlueZHub(downlink, downlink_chunk_size(args.downlink_chunk))
    dispatcher = Dispatcher(hub, outbox, save_blob)
    hub.dispatcher = dispatcher

    def on_write(conn_id: str, chunk: bytes):
        hub.remember_conn(conn_id)
        try:
            assembler.feed(conn_id, chunk)
        except Exception as exc:
            log(f"丢弃坏帧（{conn_id}）: {exc}")

    uplink = UplinkCharacteristic(on_write)
    service = GattService([UPLINK_PATH, DOWNLINK_PATH])
    adv = Advertisement(args.local_name)
    bus = None
    http_server = None
    tasks: list[asyncio.Task] = []
    try:
        bus = await connect_bus(args.dbus_address)
        log(f"D-Bus 已连接：{bus.unique_name}")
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
        await dbus_call(
            bus, "org.bluez", args.adapter, "org.bluez.LEAdvertisingManager1",
            "RegisterAdvertisement", "oa{sv}", [ADV_PATH, {}],
        )
        log("BLE 广播已启动")

        cert, key = ensure_certs()
        http_server = make_http_server(hub, dispatcher, outbox, args.port, cert, key, loop)
        threading.Thread(target=http_server.serve_forever, daemon=True).start()
        log(f"HTTPS 已启动：https://localhost:{args.port}/console")
        if WEB_DIST.exists():
            log(f"手机页面：https://<本机IP>:{args.port}/")
        else:
            log("警告：未找到 client/web/dist，手机页面不可用")

        async def read_loop():
            while True:
                conn_id, data = await messages.get()
                try:
                    await dispatcher.handle(conn_id, data)
                except Exception as exc:
                    log(f"处理消息异常: {exc!r}")

        async def heartbeat_loop():
            while True:
                await asyncio.sleep(HEARTBEAT_SECONDS)
                await dispatcher.heartbeat()

        tasks = [
            asyncio.create_task(read_loop()),
            asyncio.create_task(heartbeat_loop()),
            asyncio.create_task(dispatcher.delivery_worker()),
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
    return asyncio.run(main(parse_args(argv)))


if __name__ == "__main__":
    raise SystemExit(run())
