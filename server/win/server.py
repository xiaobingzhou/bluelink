"""BlueLink 中心服务端（Win）。

同时监听：
- BLE GATT（对外）：手机/平板/其他电脑连接，写上行、订阅下行
- HTTPS（单端口）：本机来源 → 桌面控制台；其他来源 → 手机 PWA；
  并提供本机专用的发文本/发文件/下载接口

所有消息汇入同一分发器；数据只走蓝牙，HTTP 只用于加载页面和本机操作。

运行：uv run python server.py [--port 9443]
"""

import argparse
import asyncio
import json
import mimetypes
import os
import socket
import ssl
import subprocess
import sys
import threading
from datetime import datetime
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

# 协议常量与共享层在 shared/；服务端公共代码在 server/shared/。
# 源码布局（repo/server/win）与发布包布局（bluelink_server/server）都能定位。
def _find_root() -> Path:
    here = Path(__file__).resolve()
    for candidate in (here.parents[2], here.parents[1], here.parents[0]):
        if (candidate / "shared" / "protocol.py").exists():
            return candidate
    return here.parents[2]


_REPO = _find_root()
sys.path.insert(0, str(_REPO / "shared"))
sys.path.insert(0, str(_REPO / "server" / "shared"))

from winrt.windows.devices.bluetooth import BluetoothAdapter, BluetoothError
from winrt.windows.devices.bluetooth.genericattributeprofile import (
    GattCharacteristicProperties,
    GattCommunicationStatus,
    GattLocalCharacteristicParameters,
    GattProtectionLevel,
    GattServiceProvider,
    GattServiceProviderAdvertisingParameters,
    GattWriteOption,
)
from winrt.windows.storage.streams import DataWriter

from frame import UplinkAssembler, encode as frame_encode
from hub import Hub as ProtocolHub
from models import Message
from protocol import (
    SERVER_ID, SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID,
    downlink_chunk_size, MSG as MSG_DICT, HEARTBEAT_SECONDS,
    TRANSFER_TOTAL_LIMIT, BLE_FILE_LIMIT,
    AUTH_OPEN, AUTH_TOKEN, short_name,
)
from guide import qr_svg

# 让 MSG 字典支持 MSG.TEXT 这样的属性访问
from types import SimpleNamespace
MSG = SimpleNamespace(**MSG_DICT)

LOG = Path(__file__).parent / "server.log"
CENTER_ID = SERVER_ID


def log(msg: str):
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


INBOX = Path(__file__).parent / "inbox"


ROOT = Path(__file__).resolve().parent
DEFAULT_PORT = 9443
LOCAL_IPS: set[str] = {"127.0.0.1"}

# 供本机控制台读取的运行状态（在事件循环里更新，HTTP 线程只读快照）
STATE: dict = {
    "advertising": False,
    "ble_error": None,
    "port": DEFAULT_PORT,
    "tls": False,
    "urls": {"lan": []},
    "short_name": "",
    "bluetooth_address": "",
    "hostname": socket.gethostname(),
}


def local_ips() -> list[str]:
    """本机所有 IPv4 地址（含 127.0.0.1），用于打印地址和判断本机来源。"""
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


def find_static(explicit: str | None) -> Path | None:
    """定位 PWA 构建产物目录；找不到返回 None（仍可运行仅本机控制台）。"""
    if explicit:
        p = Path(explicit).resolve()
        return p if (p / "index.html").exists() else None
    candidates = [
        _REPO / "client" / "web" / "dist",
        _REPO / "web" / "dist",  # 发布包内布局
        ROOT.parent / "public",
        ROOT.parent / "dist",
    ]
    for p in candidates:
        if (p / "index.html").exists():
            return p
    return None


def find_certs(cert_arg: str | None, key_arg: str | None) -> tuple[Path, Path] | None:
    """定位 HTTPS 证书；找不到返回 None（降级为仅本机 HTTP）。"""
    if cert_arg or key_arg:
        if not (cert_arg and key_arg):
            return None
        c, k = Path(cert_arg).resolve(), Path(key_arg).resolve()
        return (c, k) if c.exists() and k.exists() else None
    candidates = [
        (ROOT / "certs" / "cert.pem", ROOT / "certs" / "key.pem"),
        (_REPO / "client" / "web" / "certs" / "cert.pem",
         _REPO / "client" / "web" / "certs" / "key.pem"),
        (_REPO / "packaging" / "certs" / "cert.pem",
         _REPO / "packaging" / "certs" / "key.pem"),
    ]
    for c, k in candidates:
        if c.exists() and k.exists():
            return c, k
    return None


_MUTEX_HANDLE = None


def acquire_single_instance() -> bool:
    """同一 Windows 会话只允许一个中心，避免第二个进程抢 BLE 广播。

    BLUELINK_MUTEX 仅供自动化测试隔离（正常运行时不要设置）。
    """
    global _MUTEX_HANDLE
    if sys.platform != "win32":
        return True
    try:
        import ctypes

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_bool, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        mutex = os.environ.get("BLUELINK_MUTEX", "Local\\BlueLinkCenter")
        handle = k32.CreateMutexW(None, False, mutex)
        if not handle:
            return True
        if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
            return False
        _MUTEX_HANDLE = handle  # 保持引用，进程退出时自动释放
        return True
    except Exception:
        return True


def ble_error_hint(exc: Exception) -> str:
    """把 BLE 启动异常翻译成普通用户能照做的说明。"""
    code = getattr(exc, "winerror", None)
    if code is None and isinstance(exc, OSError):
        code = exc.errno
    if code == 316:  # ERROR_DEVICE_DOES_NOT_SUPPORT_COMMAND
        return (
            "蓝牙适配器拒绝了广播命令（WinError 316，设备不支持命令功能）。\n"
            "请按顺序检查（都不需要管理员权限）：\n"
            "1. Windows 设置 → 蓝牙和其他设备：确认蓝牙已打开、飞行模式已关闭；\n"
            "2. 关闭其他 BlueLink 窗口；任务管理器结束残留的 python.exe 后重试；\n"
            "3. 仍失败就重启电脑再试；\n"
            "4. 若上面的适配器信息显示“外设角色=False”，这台电脑的蓝牙适配器\n"
            "   不支持 BLE 外设（广播）模式，需要换适配器或换电脑。"
        )
    return f"蓝牙初始化失败：{exc}"


async def probe_bluetooth() -> str | None:
    """启动前检查适配器/无线电；返回错误说明，None 表示可以继续。"""
    try:
        adapter = await BluetoothAdapter.get_default_async()
    except Exception as exc:
        return f"无法读取蓝牙适配器：{exc}"
    if adapter is None:
        return "未检测到蓝牙适配器：请确认 Windows 蓝牙已打开、驱动正常。"

    le = peripheral = None
    try:
        le = bool(adapter.is_low_energy_supported)
        peripheral = bool(adapter.is_peripheral_role_supported)
    except Exception:
        pass

    radio_text = "未知"
    try:
        radio = await adapter.get_radio_async()
        if radio is not None:
            try:
                from winrt.windows.devices.radios import RadioState

                radio_text = "开" if radio.state == RadioState.ON else "关"
                if radio.state != RadioState.ON:
                    log(f"蓝牙适配器: 无线电={radio_text} LE={le} 外设角色={peripheral}")
                    return "蓝牙已关闭：请在 Windows 设置 → 蓝牙和其他设备中打开蓝牙。"
            except ImportError:
                radio_text = "未知（缺 radios 投影）"
    except Exception:
        pass

    try:
        address = int(getattr(adapter, "bluetooth_address", 0) or 0)
        address_text = f"{address:012X}"
    except Exception:
        address_text = "?"
    log(f"蓝牙适配器: {address_text} LE={le} 外设角色={peripheral} 无线电={radio_text}")

    if le is False:
        return "蓝牙适配器不支持 BLE（低功耗蓝牙）。"
    if peripheral is False:
        return (
            "蓝牙适配器不支持 BLE 外设（广播）角色，手机无法搜索到本机。\n"
            "这通常是硬件/驱动能力限制；普通权限下无法靠软件修复，\n"
            "需要换支持 BLE 4.0+ 外设模式的适配器或电脑。"
        )
    return None


def format_address(value: int) -> str:
    text = f"{int(value) & 0xFFFFFFFFFFFF:012X}"
    return ":".join(text[i:i + 2] for i in range(0, 12, 2))


async def read_adapter_address() -> str:
    """读取本机蓝牙地址（控制台/引导展示用）；失败返回空串。"""
    try:
        adapter = await BluetoothAdapter.get_default_async()
        if adapter is None:
            return ""
        return format_address(int(getattr(adapter, "bluetooth_address", 0) or 0))
    except Exception:
        return ""


def to_buffer(data: bytes):
    w = DataWriter()
    w.write_bytes(data)
    return w.detach_buffer()


class WinTransport:
    """WinRT 传输层：只管连接、MTU 与帧发送，协议逻辑在 ProtocolHub。"""

    def __init__(self):
        self.clients: dict[str, dict] = {}  # conn_id -> {char, mtu}
        self.dev_names: dict[str, str] = {}  # conn_id -> client_id
        self.seen_ids: set[str] = set()
        self.msg_id = 0
        self.send_lock = asyncio.Lock()
        self.adv_status_getter = None

    # ---- ServerTransport 接口 ----
    def log(self, text: str) -> None:
        log(text)

    def set_conn(self, conn_id: str, client_id: str) -> None:
        self.dev_names[conn_id] = client_id

    def conns_for(self, client_id: str) -> list[str]:
        return [cid for cid, did in self.dev_names.items() if did == client_id]

    def connected(self, client_id: str) -> bool:
        return any(did == client_id for did in self.dev_names.values())

    async def send(self, msg: Message, to: str) -> None:
        data = msg.to_json()
        async with self.send_lock:
            for conn_id, info in list(self.clients.items()):
                if self.dev_names.get(conn_id) != to:
                    continue
                size = info["mtu"]
                self.msg_id = (self.msg_id + 1) & 0xFFFF
                if self.msg_id == 0:
                    self.msg_id = 1
                for frame in frame_encode(data, self.msg_id, size):
                    try:
                        results = await info["char"].notify_value_async(to_buffer(frame))
                        if any(r.status != GattCommunicationStatus.SUCCESS for r in results):
                            log(f"通知失败: {conn_id}")
                            self.remove_client(conn_id)
                            break
                    except Exception as exc:
                        log(f"通知异常: {conn_id} {exc}")
                        self.remove_client(conn_id)
                        break

    # ---- 连接管理 ----
    def add_client(self, conn_id, characteristic):
        self.clients[conn_id] = {"char": characteristic, "mtu": 512}
        log(f"客户端连接: {conn_id}（当前 {len(self.clients)}）")

    def remove_client(self, conn_id):
        self.clients.pop(conn_id, None)
        self.dev_names.pop(conn_id, None)
        log(f"客户端离开: {conn_id}（当前 {len(self.clients)}）")

    def set_mtu(self, conn_id, reported):
        if conn_id in self.clients:
            self.clients[conn_id]["mtu"] = downlink_chunk_size(reported)
            log(f"{conn_id} 下行分片上限={self.clients[conn_id]['mtu']}")



async def start_ble(hub, loop, assembler):
    """初始化 GATT 并开始广播。

    返回 (provider, ble_error, sync_subscribers)。任何失败都不抛出：
    provider=None，调用方继续启动 HTTP 控制台。
    """
    def noop():
        return None

    hint = await probe_bluetooth()
    if hint:
        return None, hint, noop

    try:
        log("创建 GATT 服务...")
        result = await GattServiceProvider.create_async(SERVICE_UUID)
        if result.error != BluetoothError.SUCCESS:
            raise RuntimeError(f"GATT 服务创建失败: {result.error}")
        provider = result.service_provider

        up_params = GattLocalCharacteristicParameters()
        up_params.characteristic_properties = (
            GattCharacteristicProperties.WRITE | GattCharacteristicProperties.WRITE_WITHOUT_RESPONSE
        )
        up_params.write_protection_level = GattProtectionLevel.PLAIN
        up = (await provider.service.create_characteristic_async(UPLINK_UUID, up_params)).characteristic

        down_params = GattLocalCharacteristicParameters()
        down_params.characteristic_properties = GattCharacteristicProperties.NOTIFY
        down = (await provider.service.create_characteristic_async(DOWNLINK_UUID, down_params)).characteristic

        def on_write(sender, args):
            """写回调在 WinRT 线程池，必须同步取请求和应答。"""
            request = None
            try:
                request = args.get_request_async().get()
                # request.value 是 IBuffer，直接 bytes() 取内容；
                # 用 DataReader(IBuffer) 会抛 E_NOINTERFACE（不支持此接口）。
                data = bytes(request.value)
                if request.option == GattWriteOption.WRITE_WITH_RESPONSE:
                    request.respond()
                request = None
                conn_id = "ble"
                try:
                    conn_id = args.session.device_id.id
                except Exception:
                    pass
                assembler.feed(conn_id, data)  # 帧 → 重组器
            except Exception as e:
                log(f"写回调异常: {e}")
                if request is not None:
                    try:
                        request.respond()
                    except Exception:
                        pass

        up.add_write_requested(on_write)

        def sync_subscribers():
            """把当前订阅者同步进 hub。订阅事件可能漏发（尤其中心重启后），
            所以心跳循环里也会周期性调用一次。"""
            subs = list(down.subscribed_clients)
            ids = set()
            for c in subs:
                cid = "unknown"
                try:
                    cid = c.session.device_id.id
                except Exception:
                    pass
                ids.add(cid)
                known = hub.clients.get(cid)
                if not known:
                    hub.add_client(cid, down)
                    hub.set_mtu(cid, c.max_notification_size)
                    c.add_max_notification_size_changed(
                        lambda client, _, cid=cid: loop.call_soon_threadsafe(
                            hub.set_mtu, cid, client.max_notification_size)
                    )
                elif known["mtu"] != downlink_chunk_size(c.max_notification_size):
                    hub.set_mtu(cid, c.max_notification_size)
            for cid in list(hub.clients):
                if cid not in ids:
                    hub.remove_client(cid)

        def on_subscribe(sender, args):
            sync_subscribers()

        down.add_subscribed_clients_changed(on_subscribe)

        adv = GattServiceProviderAdvertisingParameters()
        adv.is_connectable = True
        adv.is_discoverable = True
        last_exc = None
        for attempt in range(3):
            try:
                provider.start_advertising(adv)
                last_exc = None
                break
            except Exception as exc:
                last_exc = exc
                log(f"BLE 广播启动失败（第 {attempt + 1}/3 次）: {exc}")
                if attempt < 2:
                    await asyncio.sleep(1)
        if last_exc is not None:
            raise last_exc
        log(f"BLE 广播已启动，状态={provider.advertisement_status}")
        return provider, None, sync_subscribers
    except Exception as exc:
        # 广播失败后不保留 provider，避免退出时 stop_advertising 再抛一次
        return None, ble_error_hint(exc), noop


async def main(args):
    if not acquire_single_instance():
        print("检测到已有一个 BlueLink 中心在运行（可能是之前的窗口/残留进程）。", flush=True)
        print("请先关闭它，或在任务管理器结束残留的 python.exe 后重试。", flush=True)
        return 1
    LOG.write_text("", encoding="utf-8")
    hub = WinTransport()
    loop = asyncio.get_running_loop()
    messages: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()  # 完整消息
    assembler = UplinkAssembler(lambda cid, data: loop.call_soon_threadsafe(messages.put_nowait, (cid, data)))

    # ---- v2 服务端中枢：身份/名册/文本/文件/回执 ----
    protocol_hub = ProtocolHub(
        ROOT, hub,
        server_name=args.name,
        auth_mode=args.auth,
        token=args.token,
    )
    short = short_name(protocol_hub.server_id)
    STATE["short_name"] = short
    STATE["bluetooth_address"] = await read_adapter_address()
    log(f"服务端身份: {protocol_hub.server_id}  短名: {short}")
    if STATE["bluetooth_address"]:
        log(f"蓝牙地址: {STATE['bluetooth_address']}")

    # ---- GATT 服务端 ----
    provider, ble_error, sync_subscribers = await start_ble(hub, loop, assembler)
    if ble_error:
        log("BLE 广播未启动：")
        for line in ble_error.splitlines():
            log(f"  {line}")
        log("中心继续运行：本机控制台可用，手机暂时无法连接。")

    async def read_loop():
        while True:
            conn_id, data = await messages.get()
            await protocol_hub.handle(conn_id, data)

    async def heartbeat_loop():
        """中心主动下行心跳：客户端以「收到任意下行」判断链路存活。"""
        last_adv = None
        while True:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            try:
                adv = int(provider.advertisement_status)
                if adv != last_adv:
                    log(f"BLE 广播状态: {adv}")
                    last_adv = adv
            except Exception:
                pass
            try:
                sync_subscribers()
            except Exception:
                pass
            await protocol_hub.heartbeat()
            await protocol_hub.tick()

    # ---- 单端口 HTTPS：本机控制台 + 手机 PWA + 本机接口 ----
    static_dir = find_static(args.static)
    certs = find_certs(args.cert, args.key)
    tls = certs is not None
    console_file = ROOT / "viewer.html"
    static_root = static_dir if static_dir else ROOT / "_no_static_"

    class UnifiedHandler(SimpleHTTPRequestHandler):
        def __init__(self, *a, **kw):
            super().__init__(*a, directory=str(static_root), **kw)

        def log_message(self, *a):
            pass

        # ---- helpers ----
        def _client_ip(self) -> str:
            ip = self.client_address[0]
            return ip[7:] if ip.startswith("::ffff:") else ip

        def _is_local(self) -> bool:
            return self._client_ip() in LOCAL_IPS

        def _api_ok(self) -> bool:
            if not self._is_local():
                return False
            origin = self.headers.get("Origin")
            if not origin:
                return True  # curl 等本机命令行
            try:
                host = urlparse(origin).hostname or ""
            except Exception:
                return False
            return host in LOCAL_IPS or host in ("localhost", "127.0.0.1", "::1")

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

        def _index_or_hint(self):
            if static_dir:
                return self._html(static_dir / "index.html")
            body = ("<!doctype html><meta charset=utf-8><title>BlueLink</title>"
                    "<h2>手机页面未构建</h2><p>在电脑上执行：<code>cd web && npm run build</code>，"
                    "然后重启中心。</p><p>本机控制台仍可用：<a href='/console'>/console</a></p>")
            body = body.encode("utf-8")
            self.send_response(503)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_json(self, length: int, limit: int = 4096):
            """读一个很小的 JSON 请求体；超限或格式错误返回 None。"""
            if length <= 0 or length > limit:
                return None
            body = self.rfile.read(length)
            try:
                return json.loads(body.decode("utf-8"))
            except Exception:
                return None

        def _reveal(self, payload: dict):
            """在资源管理器中定位 inbox 文件（只打开文件夹，不执行文件）。"""
            safe = Path(str(payload.get("name", ""))).name
            if not safe:
                return self._json(400, {"ok": False, "error": "缺少文件名"})
            target = (INBOX / safe).resolve()
            if target.parent != INBOX.resolve() or not target.is_file():
                return self._json(404, {"ok": False, "error": "文件不存在或已被移动"})
            try:
                if sys.platform == "win32":
                    subprocess.Popen(f'explorer /select,"{target}"')
                else:
                    subprocess.Popen(["xdg-open", str(target.parent)])
            except Exception as e:
                try:
                    os.startfile(str(target.parent))
                except Exception:
                    return self._json(500, {"ok": False, "error": f"打开文件夹失败: {e}"})
            return self._json(200, {"ok": True})

        # ---- routes ----
        def do_GET(self):
            parsed = urlparse(self.path)
            path = parsed.path
            if path in ("/", "/console"):
                if not self._is_local():
                    if path == "/console":
                        return self._json(403, {"ok": False, "error": "控制台仅限本机访问"})
                    return self._index_or_hint()
                return self._html(console_file)
            if path == "/app":
                return self._index_or_hint()
            if path == "/app/":
                self.send_response(302)
                self.send_header("Location", "/app")
                self.end_headers()
                return
            if path == "/api/qr.svg":
                if not self._api_ok():
                    return self._json(403, {"ok": False, "error": "接口仅限本机访问"})
                qs = parse_qs(parsed.query)
                url = (qs.get("url") or [""])[0]
                if not url:
                    lan = (STATE.get("urls") or {}).get("lan") or []
                    url = lan[0] if lan else f"https://localhost:{STATE.get('port', DEFAULT_PORT)}/"
                allowed = LOCAL_IPS | {"localhost", "127.0.0.1", "::1"}
                host = urlparse(url).hostname or ""
                if (len(url) > 300 or not url.startswith(("http://", "https://"))
                        or host not in allowed):
                    return self._json(400, {"ok": False, "error": "二维码地址无效"})
                try:
                    return self._svg(qr_svg(url))
                except Exception as exc:
                    return self._json(503, {"ok": False, "error": f"二维码不可用: {exc}"})
            if path == "/api/messages":
                if not self._api_ok():
                    return self._json(403, {"ok": False, "error": "接口仅限本机访问"})
                try:
                    fut = asyncio.run_coroutine_threadsafe(protocol_hub.snapshot(), loop)
                    snap = fut.result(timeout=2)
                    adv = False
                    if provider is not None:
                        try:
                            adv = int(provider.advertisement_status) in (2, 3)
                        except Exception:
                            pass
                    snap.update({
                        "advertising": adv,
                        "ble_error": STATE.get("ble_error"),
                        "port": STATE.get("port"),
                        "tls": STATE.get("tls"),
                        "urls": STATE.get("urls"),
                        "inbox": str(protocol_hub.inbox),
                        "outbox": {
                            "items": [{
                                "blob_id": j.transfer_id, "name": j.name,
                                "mime": j.mime, "size": j.size, "created": j.created,
                                "delivered_count": 1 if j.state == "done" else 0,
                            } for j in protocol_hub.outgoing.values()],
                            "total_bytes": sum(j.size for j in protocol_hub.outgoing.values()),
                            "limit": TRANSFER_TOTAL_LIMIT,
                        },
                    })
                    snap["server"].update({
                        "short_name": STATE.get("short_name", ""),
                        "address": STATE.get("bluetooth_address", ""),
                        "hostname": STATE.get("hostname", ""),
                    })
                    return self._json(200, snap)
                except Exception as e:
                    return self._json(500, {"ok": False, "error": f"状态读取失败: {e}"})
            if static_dir:
                return super().do_GET()
            return self._json(404, {"ok": False, "error": "not found"})

        def do_POST(self):
            parsed = urlparse(self.path)
            path = parsed.path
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
                    return self._json(413, {"ok": False, "error": "文本过长（上限 256KB）"})
                try:
                    payload = json.loads(self.rfile.read(length).decode("utf-8"))
                except Exception:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                text = str(payload.get("text", ""))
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
                if payload is None:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                return self._reveal(payload)

            if path == "/api/outbox/delete":
                payload = self._read_json(length)
                if payload is None:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                if not protocol_hub.delete_transfer(str(payload.get("blob_id", ""))):
                    return self._json(404, {"ok": False, "error": "文件不在队列中"})
                return self._json(200, {"ok": True})

            if path == "/api/outbox/redeliver":
                payload = self._read_json(length)
                if payload is None:
                    return self._json(400, {"ok": False, "error": "JSON 格式错误"})
                ok = asyncio.run_coroutine_threadsafe(
                    protocol_hub.redeliver(str(payload.get("blob_id", ""))), loop).result(timeout=3)
                if not ok:
                    return self._json(404, {"ok": False, "error": "文件不在队列中"})
                return self._json(200, {"ok": True})

            # /upload：保存到临时文件，再交给中枢做存储转发
            qs = parse_qs(parsed.query)
            name = Path((qs.get("name") or ["file.bin"])[0]).name or "file.bin"
            dst = (qs.get("dst") or ["*"])[0] or "*"
            if length <= 0:
                return self._json(400, {"ok": False, "error": "空文件"})
            if length > BLE_FILE_LIMIT:
                return self._json(413, {"ok": False, "error": "文件超过 20MB"})
            data = self.rfile.read(length)
            if len(data) != length:
                return self._json(400, {"ok": False, "error": "上传不完整，请重试"})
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
            log(f"本机文件已入队: {name}（{length} 字节, {online} 台在线）")
            return self._json(202, {"ok": True, "transfer_id": tid, "queued": True,
                                    "clients": online})

    try:
        http_server = ThreadingHTTPServer(
            ("0.0.0.0" if tls else "127.0.0.1", args.port), UnifiedHandler)
    except OSError as e:
        log(f"端口 {args.port} 无法监听: {e}")
        log(f"可能已有一个 BlueLink 在运行，或端口被其他程序占用；换端口：--port {args.port + 1}")
        return 1
    if tls:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(str(certs[0]), str(certs[1]))
        http_server.socket = ctx.wrap_socket(http_server.socket, server_side=True)
    threading.Thread(target=http_server.serve_forever, daemon=True).start()

    ips = local_ips()
    LOCAL_IPS.clear()
    LOCAL_IPS.update(ips)
    scheme = "https" if tls else "http"
    lan_urls = [f"{scheme}://{ip}:{args.port}/" for ip in ips if ip != "127.0.0.1"]
    state = {
        "advertising": bool(provider and int(provider.advertisement_status) in (2, 3)),
        "ble_error": ble_error,
        "port": args.port, "tls": tls, "urls": {"lan": lan_urls},
    }
    STATE.update(state)
    hub.adv_status_getter = (lambda: provider.advertisement_status) if provider else None

    local_url = f"{scheme}://localhost:{args.port}/console"
    phone_url = lan_urls[0] if lan_urls else "（未发现局域网 IP）"
    log(f"单端口服务已启动: {local_url}")
    log(f"手机页面: {phone_url}")
    log(f"本机短名: {short}（客户端扫描时用它核对；Windows 蓝牙列表显示系统蓝牙名称）")
    if protocol_hub.auth_mode == AUTH_TOKEN:
        log(f"配对码: {protocol_hub.token}")
    if not tls:
        log("警告: 未找到证书，已降级为仅本机 HTTP，手机无法访问 Web Bluetooth")
    if not static_dir:
        log("警告: 未找到网页构建产物（client/web/dist），手机页面不可用；本机控制台正常")
    print("=" * 60, flush=True)
    print("BlueLink 中心已启动（单端口模式）", flush=True)
    print(f"  本机控制台: {local_url}", flush=True)
    print(f"  手机页面:   {phone_url}", flush=True)
    print(f"  本机短名:   {short}", flush=True)
    if STATE["bluetooth_address"]:
        print(f"  蓝牙地址:   {STATE['bluetooth_address']}", flush=True)
    print("  手机蓝牙列表里选本机名称（通常是电脑名），连接后显示设备名", flush=True)
    print("  首次打开需信任自签证书；Windows 防火墙请允许“专用网络”", flush=True)
    print("=" * 60, flush=True)
    if args.open:
        import webbrowser
        webbrowser.open(local_url)

    read_task = asyncio.create_task(read_loop())
    hb_task = asyncio.create_task(heartbeat_loop())
    log("等待消息... (Ctrl+C 退出)")

    try:
        while True:
            await asyncio.sleep(1)
            assembler.prune()
    except KeyboardInterrupt:
        read_task.cancel()
        hb_task.cancel()
        if provider is not None:
            try:
                provider.stop_advertising()
            except Exception:
                pass
        http_server.shutdown()
        log("已停止")
    return 0


async def run_doctor(args) -> int:
    """启动前自检：蓝牙能力、证书、端口、网页产物、收件箱、二维码依赖。"""
    from doctor import (
        Report, check_certs, check_inbox, check_port,
        check_static, check_state,
    )

    report = Report()
    report.good("运行环境", f"Python {sys.version.split()[0]}  {sys.platform}  {ROOT}")

    err = await probe_bluetooth()
    address = await read_adapter_address()
    if err:
        report.bad("蓝牙适配器", err)
    else:
        report.good("蓝牙适配器支持 BLE 外设广播", f"地址: {address or '未知'}")

    data = check_state(report, ROOT / "state.json")
    if data.get("server_id"):
        report.good("广播短名", f"{short_name(data['server_id'])}（Linux 直接广播；"
                                "Windows 蓝牙列表显示系统蓝牙名称）")

    certs = find_certs(args.cert, args.key)
    if certs:
        check_certs(report, certs[0], certs[1])
    else:
        report.warn("HTTPS 证书", "未找到 cert.pem/key.pem；首次启动 start.bat 会自动生成。")

    check_port(report, args.port)
    static = find_static(args.static)
    check_static(report, static or (_REPO / "client" / "web" / "dist"))
    check_inbox(report, INBOX)

    try:
        svg = qr_svg("https://localhost/")
        if svg.startswith(b"<?xml") or b"<svg" in svg[:200]:
            report.good("二维码依赖可用")
        else:
            report.warn("二维码输出异常", "qrcode 生成了非 SVG 内容")
    except Exception as exc:
        report.warn("二维码不可用", f"{exc}\n重新安装服务端包，或检查 requirements 里的 qrcode。")

    report.warn(
        "手机页面打不开时",
        "Windows 防火墙需允许“专用网络”；手机与电脑要在同一 Wi-Fi。",
    )
    return report.finish("BlueLink 服务端 doctor")


def parse_args(argv=None):
    p = argparse.ArgumentParser(description="BlueLink 中心服务端（单端口 HTTPS）")
    p.add_argument("--port", type=int, default=DEFAULT_PORT, help="监听端口，默认 9443")
    p.add_argument("--static", help="PWA 构建产物目录（默认自动探测 client/web/dist）")
    p.add_argument("--cert", help="HTTPS 证书 cert.pem 路径")
    p.add_argument("--key", help="HTTPS 私钥 key.pem 路径")
    p.add_argument("--open", action="store_true", help="启动后自动打开本机控制台")
    p.add_argument("--name", default="BlueLink", help="服务端显示名")
    p.add_argument("--auth", choices=(AUTH_OPEN, AUTH_TOKEN), default=AUTH_OPEN,
                   help="认证模式：open（默认）或 token")
    p.add_argument("--token", default="", help="token 模式的配对码；留空自动生成")
    p.add_argument("--doctor", action="store_true", help="只做启动前自检，不启动服务")
    return p.parse_args(argv)


if __name__ == "__main__":
    _args = parse_args()
    if _args.doctor:
        sys.exit(asyncio.run(run_doctor(_args)))
    sys.exit(asyncio.run(main(_args)))
