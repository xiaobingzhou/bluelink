"""BlueLink 中心服务端（Win）。

同时监听：
- BLE GATT（对外）：手机/平板/其他电脑连接，写上行、订阅下行
- localhost HTTP（对内）：中心自身发文本（P0 实测单适配器无法自连）

两条入口汇入同一消息分发器；收到的消息广播给除来源外的所有客户端。

运行：uv run python server.py
"""

import asyncio
import collections
import json
import sys
from datetime import datetime
from pathlib import Path
from uuid import UUID

# 协议常量在上级 protocol/ 目录
sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "protocol"))

from winrt.windows.devices.bluetooth import BluetoothError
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

from protocol import (
    PROTOCOL_VERSION, SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID,
    DOWNLINK_CHUNK_LIMIT, downlink_chunk_size,
    MSG, ERR, HEARTBEAT_SECONDS, KIND, BLE_FILE_LIMIT, HISTORY_LIMIT,
)

# 让 MSG/ERR/KIND 字典支持 MSG.TEXT 这样的属性访问
from types import SimpleNamespace
MSG = SimpleNamespace(**MSG)
ERR = SimpleNamespace(**ERR)
KIND = SimpleNamespace(**KIND)
from frame import UplinkAssembler, encode as frame_encode

LOG = Path(__file__).parent / "server.log"
CENTER_ID = "center"


def log(msg: str):
    line = f"{datetime.now():%H:%M:%S} {msg}"
    print(line, flush=True)
    with LOG.open("a", encoding="utf-8") as f:
        f.write(line + "\n")


INBOX = Path(__file__).parent / "inbox"


def save_blob(t):
    """把收齐的文件写到 inbox/，文件名做安全处理。"""
    INBOX.mkdir(exist_ok=True)
    name = Path(t.name).name or "file.bin"
    target = INBOX / name
    # 重名不覆盖：追加序号
    if target.exists():
        stem, suffix = target.stem, target.suffix
        i = 1
        while (INBOX / f"{stem}-{i}{suffix}").exists():
            i += 1
        target = INBOX / f"{stem}-{i}{suffix}"
    target.write_bytes(t.data())
    log(f"文件已保存: {target}（{len(t.data())} 字节）")


def to_buffer(data: bytes):
    w = DataWriter()
    w.write_bytes(data)
    return w.detach_buffer()


class Hub:
    """消息分发中心：维护已连接客户端，广播消息。"""

    def __init__(self):
        self.clients: dict[str, dict] = {}  # conn_id -> {characteristic, mtu}
        self.seen_ids: set[str] = set()
        self.msg_id = 0
        self.send_lock = asyncio.Lock()
        self.history: list[dict] = []  # 最近 N 条可见消息，供新客户端补发
        # 查看页用的最近消息（比协议 history 多，独立生命周期）
        self.recent: collections.deque = collections.deque(maxlen=50)

    def remember(self, msg: dict):
        """记录可见消息：history 供协议补发（10 条），recent 供查看页（50 条）。"""
        t = msg.get("type")
        if t not in (MSG.TEXT, MSG.BLOB_DONE):
            return
        self.history.append(json.loads(json.dumps(msg)))  # 拷贝隔离
        if len(self.history) > HISTORY_LIMIT:
            self.history = self.history[-HISTORY_LIMIT:]

        data = msg.get("data", {})
        ts = msg.get("ts") or int(datetime.now().timestamp() * 1000)
        if t == MSG.TEXT:
            self.recent.append({
                "ts": ts, "src": msg.get("src", ""), "type": "text",
                "text": data.get("text", ""),
            })
        else:
            self.recent.append({
                "ts": ts, "src": data.get("from") or msg.get("src", ""), "type": "file",
                "name": data.get("name", ""), "size": data.get("size", 0),
                "ok": bool(data.get("ok")),
            })

    async def send_history(self, dst: str):
        """向指定客户端补发历史。"""
        if not self.history:
            return
        await self.broadcast({
            "v": PROTOCOL_VERSION, "type": MSG.HISTORY, "src": CENTER_ID, "dst": dst,
            "id": "hist-" + str(int(datetime.now().timestamp() * 1000)),
            "ts": int(datetime.now().timestamp() * 1000),
            "data": {"items": self.history},
        })

    def add_client(self, conn_id, characteristic):
        self.clients[conn_id] = {"char": characteristic, "mtu": 512}
        log(f"客户端连接: {conn_id}（当前 {len(self.clients)}）")

    def remove_client(self, conn_id):
        self.clients.pop(conn_id, None)
        log(f"客户端离开: {conn_id}（当前 {len(self.clients)}）")

    def set_mtu(self, conn_id, reported):
        if conn_id in self.clients:
            self.clients[conn_id]["mtu"] = downlink_chunk_size(reported)
            log(f"{conn_id} 下行分片上限={self.clients[conn_id]['mtu']}")

    async def broadcast(self, message: dict, exclude: str | None = None):
        """把 JSON 消息广播给所有客户端（可排除来源）。"""
        mid = message.get("id")
        if mid and mid in self.seen_ids:
            return
        if mid:
            self.seen_ids.add(mid)
            if len(self.seen_ids) > 512:
                self.seen_ids = set(list(self.seen_ids)[-256:])
        data = json.dumps(message, ensure_ascii=False).encode("utf-8")
        dst = message.get("dst")
        async with self.send_lock:
            for conn_id, info in list(self.clients.items()):
                if conn_id == exclude:
                    continue
                if dst and dst != "*" and dst != conn_id:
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
                            break
                    except Exception as e:
                        log(f"通知异常: {conn_id} {e}")
                        break


async def main():
    LOG.write_text("", encoding="utf-8")
    hub = Hub()

    # ---- GATT 服务端 ----
    log("创建 GATT 服务...")
    result = await GattServiceProvider.create_async(SERVICE_UUID)
    if result.error != BluetoothError.SUCCESS:
        log(f"FAIL 服务创建失败: {result.error}")
        return 1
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

    loop = asyncio.get_running_loop()
    messages: asyncio.Queue[tuple[str, bytes]] = asyncio.Queue()  # 完整消息
    assembler = UplinkAssembler(lambda cid, data: loop.call_soon_threadsafe(messages.put_nowait, (cid, data)))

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

    def on_subscribe(sender, args):
        # 订阅变化：把当前订阅客户端的 char 登记进 hub
        subs = list(down.subscribed_clients)
        ids = set()
        for c in subs:
            cid = "unknown"
            try:
                cid = c.session.device_id.id
            except Exception:
                pass
            ids.add(cid)
            hub.add_client(cid, down)
            hub.set_mtu(cid, c.max_notification_size)
            c.add_max_notification_size_changed(
                lambda client, _: loop.call_soon_threadsafe(hub.set_mtu, cid, client.max_notification_size)
            )
        for cid in list(hub.clients):
            if cid not in ids:
                hub.remove_client(cid)

    down.add_subscribed_clients_changed(on_subscribe)

    adv = GattServiceProviderAdvertisingParameters()
    adv.is_connectable = True
    adv.is_discoverable = True
    provider.start_advertising(adv)
    log(f"BLE 广播已启动，状态={provider.advertisement_status}")

    # ---- blob 传输登记处（文本/文件共用）----
    from blob import BlobRegistry
    from protocol import BLE_FILE_LIMIT
    blobs = BlobRegistry(BLE_FILE_LIMIT)

    # ---- 消息处理 ----
    async def handle_message(conn_id: str, raw: bytes):
        try:
            msg = json.loads(raw.decode("utf-8"))
        except Exception:
            return
        kind = msg.get("type")
        src = msg.get("src", conn_id)
        data = msg.get("data", {})
        log(f"收到 {kind} from {src}")

        if kind == MSG.TEXT:
            log(f"文本: {data.get('text', '')[:80]}")
            hub.remember(msg)
            await hub.broadcast(msg, exclude=conn_id)

        elif kind == MSG.HELLO:
            ack = {
                "v": PROTOCOL_VERSION, "type": MSG.HELLO_ACK, "id": "ack-" + str(msg.get("id", "")),
                "src": CENTER_ID, "dst": conn_id, "ts": int(datetime.now().timestamp() * 1000),
                "data": {"ver": PROTOCOL_VERSION, "dev_id": CENTER_ID, "up_mtu": 512, "down_mtu": 512},
            }
            await hub.broadcast(ack)
            # 重连/新客户端补发最近 10 条历史（用 conn_id 定向，不是 src）
            await hub.send_history(conn_id)

        elif kind == MSG.BLOB_BEGIN:
            ok, err = blobs.begin(
                data.get("blob_id", ""), data.get("kind", "file"), data.get("name", ""),
                data.get("mime", ""), data.get("size", 0), data.get("chunk_count", 0),
                data.get("sha256", ""),
            )
            if not ok:
                log(f"blob 拒绝: {err}")
                await hub.broadcast({
                    "v": PROTOCOL_VERSION, "type": MSG.ERROR, "src": CENTER_ID, "dst": src,
                    "id": "err-" + str(msg.get("id", "")), "ts": int(datetime.now().timestamp() * 1000),
                    "data": {"code": ERR.FILE_TOO_LARGE, "msg": err},
                })
            else:
                log(f"blob 开始: {data.get('name')} ({data.get('size')} 字节, {data.get('chunk_count')} 片)")
                await hub.broadcast(msg, exclude=conn_id)

        elif kind == MSG.BLOB_PART:
            blob_id = data.get("blob_id", "")
            t = blobs.add_part(blob_id, data.get("index", 0), data.get("data", ""))
            # 每一片都要转发给其他客户端，不能只发最后一片
            await hub.broadcast(msg, exclude=conn_id)
            if t and t.is_complete():
                ok = t.verify()
                log(f"blob 收齐 {blob_id}: 校验{'通过' if ok else '失败'}")
                if ok and t.kind == KIND.FILE:
                    save_blob(t)
                done = {
                    "v": PROTOCOL_VERSION, "type": MSG.BLOB_DONE, "src": CENTER_ID, "dst": "*",
                    "id": "done-" + blob_id, "ts": int(datetime.now().timestamp() * 1000),
                    "data": {"blob_id": blob_id, "ok": ok, "name": t.name, "size": t.size,
                             "from": src},
                }
                await hub.broadcast(done)
                hub.remember(done)
                if ok:
                    blobs.remove(blob_id)
            elif t and data.get("index", 0) % 50 == 0:
                log(f"blob {blob_id} 进度 {len(t.parts)}/{t.chunk_count}")

        elif kind == MSG.BLOB_ACK:
            blob_id = data.get("blob_id", "")
            t = blobs.transfers.get(blob_id)
            if t:
                missing = t.missing()
                if missing:
                    log(f"blob {blob_id} 补发 {len(missing)} 片")
                    for i in missing:
                        # 通知来源端补发第 i 片（简化：回一个 ack 消息带缺失列表）
                        await hub.broadcast({
                            "v": PROTOCOL_VERSION, "type": MSG.BLOB_ACK, "src": CENTER_ID, "dst": src,
                            "id": "ack2-" + blob_id, "ts": int(datetime.now().timestamp() * 1000),
                            "data": {"blob_id": blob_id, "missing": missing},
                        })
                        break

        else:
            await hub.broadcast(msg, exclude=conn_id)

    async def read_loop():
        while True:
            conn_id, data = await messages.get()
            await handle_message(conn_id, data)

    # ---- localhost 回环 HTTP（中心自身发送）----
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    class LoopbackHandler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            if self.path in ("/", "/index.html"):
                viewer = Path(__file__).parent / "viewer.html"
                try:
                    body = viewer.read_bytes()
                except OSError:
                    body = b"<h1>viewer.html not found</h1>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            if self.path == "/api/messages":
                body = json.dumps({"messages": list(hub.recent)}, ensure_ascii=False).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            self.send_response(404)
            self.end_headers()

        def do_POST(self):
            if self.path != "/send":
                self.send_response(404); self.end_headers(); return
            length = int(self.headers.get("Content-Length", 0))
            body = self.rfile.read(length)
            try:
                msg = json.loads(body.decode("utf-8"))
            except Exception:
                self.send_response(400); self.end_headers(); return
            msg.setdefault("type", MSG.TEXT)
            msg.setdefault("src", CENTER_ID)
            msg.setdefault("dst", "*")
            msg.setdefault("id", "loop-" + datetime.now().strftime("%H%M%S%f"))
            msg.setdefault("ts", int(datetime.now().timestamp() * 1000))
            loop.call_soon_threadsafe(lambda: asyncio.create_task(handle_message("__center__", json.dumps(msg).encode())))
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(b'{"ok":true}')

    http_server = ThreadingHTTPServer(("127.0.0.1", 8766), LoopbackHandler)
    import threading
    threading.Thread(target=http_server.serve_forever, daemon=True).start()
    log("localhost 回环接口已启动: http://127.0.0.1:8766/send")

    read_task = asyncio.create_task(read_loop())
    log("等待消息... (Ctrl+C 退出)")

    try:
        while True:
            await asyncio.sleep(1)
            assembler.prune()
    except KeyboardInterrupt:
        read_task.cancel()
        provider.stop_advertising()
        http_server.shutdown()
        log("已停止")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
