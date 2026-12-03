"""服务端协议分发器（与传输层、平台无关）。

Win 服务端和 Linux 服务端都把上行字节交给本类，由本类完成：
HELLO/HELLO_ACK、历史、文本广播、blob 收发、outbox 定向补发、心跳与清理。

传输层只需实现 ServerTransport：负责把 Message 切成帧发给客户端、维护
连接与 dev_id 映射。任何平台判断都不应出现在本文件里。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import time
import uuid
from collections import deque
from typing import Callable, Protocol

from blob import BlobRegistry, BlobTransfer
from message import Message
from outbox import Outbox
from protocol import (
    BLE_FILE_LIMIT,
    ERR as ERR_DICT,
    HISTORY_LIMIT,
    KIND as KIND_DICT,
    MSG as MSG_DICT,
    PROTOCOL_VERSION,
    SERVER_ID,
)
from types import SimpleNamespace

MSG = SimpleNamespace(**MSG_DICT)
ERR = SimpleNamespace(**ERR_DICT)
KIND = SimpleNamespace(**KIND_DICT)


class ServerTransport(Protocol):
    """服务端传输接口：分发器只依赖这些能力。"""

    async def broadcast(
        self,
        msg: Message,
        dst: str | None = None,
        exclude: str | None = None,
    ) -> None: ...

    def set_dev(self, conn_id: str, dev_id: str) -> None: ...

    def conns_for_dev(self, dev_id: str) -> list[str]: ...

    def connected(self, conn_id: str) -> bool: ...

    def log(self, text: str) -> None: ...


class Dispatcher:
    def __init__(
        self,
        transport: ServerTransport,
        outbox: Outbox,
        save_blob: Callable[[BlobTransfer], str],
        file_limit: int = BLE_FILE_LIMIT,
        recent_limit: int = 50,
    ) -> None:
        self.transport = transport
        self.outbox = outbox
        self.save_blob = save_blob
        self.blobs = BlobRegistry(file_limit)
        self.seen_ids: set[str] = set()
        self.history: list[dict] = []
        self.recent: deque[dict] = deque(maxlen=recent_limit)
        self.receiving: dict[str, dict] = {}
        self.sending: dict[str, dict] = {}
        self.delivery_queue: asyncio.Queue[tuple[str, str, str]] = asyncio.Queue()
        self.delivery_pending: set[tuple[str, str, str]] = set()
        self._log = transport.log

    # ---- 记录 ----
    def remember(self, msg: Message, path: str = "") -> None:
        if msg.type not in (MSG.TEXT, MSG.BLOB_DONE):
            return
        self.history.append(msg.to_dict())
        if len(self.history) > HISTORY_LIMIT:
            self.history = self.history[-HISTORY_LIMIT:]

        data = msg.data
        if msg.type == MSG.TEXT:
            self.recent.append({
                "ts": msg.ts, "src": msg.src, "type": "text",
                "text": str(data.get("text", "")),
            })
        else:
            self.recent.append({
                "ts": msg.ts,
                "src": str(data.get("from") or msg.src),
                "type": "file",
                "name": str(data.get("name", "")),
                "size": int(data.get("size", 0)),
                "ok": bool(data.get("ok")),
                "file": str(data.get("file", "")),
                "path": path,
            })

    async def send_history(self, dst: str) -> None:
        if not self.history:
            return
        await self.transport.broadcast(Message.server_message(
            MSG.HISTORY,
            f"hist-{int(time.time() * 1000)}",
            {"items": list(self.history)},
            dst=dst,
        ))

    # ---- 上行处理 ----
    async def handle(self, conn_id: str, raw: bytes) -> None:
        msg = Message.from_json(raw)
        if msg is None:
            return
        self._log(f"收到 {msg.type} from {msg.src or conn_id}")

        if msg.type == MSG.TEXT:
            self._log(f"文本: {str(msg.data.get('text', ''))[:80]}")
            self.remember(msg)
            await self.transport.broadcast(msg, exclude=conn_id)

        elif msg.type == MSG.HELLO:
            dev_id = str(msg.data.get("dev_id") or "")
            if dev_id:
                self.transport.set_dev(conn_id, dev_id)
            await self.transport.broadcast(Message.server_message(
                MSG.HELLO_ACK,
                "ack-" + str(msg.id),
                {
                    "ver": PROTOCOL_VERSION,
                    "dev_id": SERVER_ID,
                    "up_mtu": 512,
                    "down_mtu": 512,
                },
                dst=dev_id,
            ))
            await self.send_history(dev_id)
            if dev_id:
                self.enqueue_pending_for(conn_id, dev_id)

        elif msg.type == MSG.BLOB_BEGIN:
            ok, err = self.blobs.begin(
                str(msg.data.get("blob_id", "")),
                str(msg.data.get("kind", "file")),
                str(msg.data.get("name", "")),
                str(msg.data.get("mime", "")),
                int(msg.data.get("size", 0)),
                int(msg.data.get("chunk_count", 0)),
                str(msg.data.get("sha256", "")),
            )
            if not ok:
                self._log(f"blob 拒绝: {err}")
                await self.transport.broadcast(Message.server_message(
                    MSG.ERROR,
                    "err-" + str(msg.id),
                    {"code": ERR.FILE_TOO_LARGE, "msg": err},
                    dst=msg.src or conn_id,
                ))
                return
            self._log(
                f"blob 开始: {msg.data.get('name')} "
                f"({msg.data.get('size')} 字节, {msg.data.get('chunk_count')} 片)"
            )
            blob_id = str(msg.data.get("blob_id", ""))
            transfer = self.blobs.transfers.get(blob_id)
            if transfer is not None:
                transfer.src = msg.src
                if transfer.kind == KIND.FILE:
                    self.receiving[blob_id] = {
                        "blob_id": blob_id,
                        "name": transfer.name,
                        "size": transfer.size,
                        "got": 0,
                        "total": transfer.chunk_count,
                        "src": msg.src,
                        "started": int(time.time()),
                    }
            await self.transport.broadcast(msg, exclude=conn_id)

        elif msg.type == MSG.BLOB_PART:
            blob_id = str(msg.data.get("blob_id", ""))
            index = int(msg.data.get("index", 0))
            transfer = self.blobs.add_part(blob_id, index, str(msg.data.get("data", "")))
            await self.transport.broadcast(msg, exclude=conn_id)
            if transfer is not None and blob_id in self.receiving:
                self.receiving[blob_id]["got"] = len(transfer.parts)
            if transfer is not None and transfer.is_complete():
                ok = transfer.verify()
                self._log(f"blob 收齐 {blob_id}: 校验{'通过' if ok else '失败'}")
                self.receiving.pop(blob_id, None)
                saved = self.save_blob(transfer) if ok and transfer.kind == KIND.FILE else ""
                done = Message.server_message(
                    MSG.BLOB_DONE,
                    "done-" + blob_id,
                    {
                        "blob_id": blob_id,
                        "ok": ok,
                        "name": transfer.name,
                        "size": transfer.size,
                        "from": msg.src,
                        "file": saved,
                    },
                )
                await self.transport.broadcast(done)
                self.remember(done)
                if ok:
                    self.blobs.remove(blob_id)
            elif transfer is not None and index % 50 == 0:
                self._log(f"blob {blob_id} 进度 {len(transfer.parts)}/{transfer.chunk_count}")

        elif msg.type == MSG.BLOB_ACK:
            blob_id = str(msg.data.get("blob_id", ""))
            transfer = self.blobs.transfers.get(blob_id)
            if transfer is None:
                return
            missing = transfer.missing()
            if missing:
                self._log(f"blob {blob_id} 补发 {len(missing)} 片")
                await self.transport.broadcast(Message.server_message(
                    MSG.BLOB_ACK,
                    "ack2-" + blob_id,
                    {"blob_id": blob_id, "missing": missing},
                    dst=msg.src or conn_id,
                ))

        else:
            await self.transport.broadcast(msg, exclude=conn_id)

    # ---- outbox ----
    def enqueue_delivery(self, blob_id: str, conn_id: str, dev_id: str) -> None:
        key = (blob_id, conn_id, dev_id)
        if key in self.delivery_pending:
            return
        self.delivery_pending.add(key)
        self.delivery_queue.put_nowait(key)

    def enqueue_pending_for(self, conn_id: str, dev_id: str) -> None:
        for entry in self.outbox.pending_for(dev_id):
            self.enqueue_delivery(entry["blob_id"], conn_id, dev_id)

    async def enqueue_for_online(self, blob_id: str) -> None:
        seen: set[str] = set()
        for conn_id, dev_id in list(self.transport.dev_ids().items()):
            if not dev_id or dev_id in seen:
                continue
            seen.add(dev_id)
            self.enqueue_delivery(blob_id, conn_id, dev_id)

    async def deliver_blob(self, blob_id: str, conn_id: str, dev_id: str) -> None:
        entry = self.outbox.get(blob_id)
        if entry is None or dev_id in entry["delivered"]:
            return
        target = self.outbox.path(blob_id)
        if target is None or not target.is_file():
            self._log(f"待发送文件已不存在: {blob_id}")
            return

        # 按 dev_id 重新定位当前连接：设备可能已重连并换了 conn_id
        current = self.transport.conns_for_dev(dev_id)
        if not current or not self.transport.connected(current[0]):
            return
        conn_id = current[0]

        data = target.read_bytes()
        size = len(data)
        sha256 = hashlib.sha256(data).hexdigest()
        chunk_count = max(1, (size + 224) // 225)
        uid = uuid.uuid4().hex[:10]
        key = f"{blob_id}:{dev_id}"
        token = uuid.uuid4().hex
        info = {
            "blob_id": blob_id,
            "name": entry["name"],
            "size": size,
            "sent": 0,
            "total": chunk_count,
            "state": "sending",
            "to": dev_id,
            "token": token,
        }
        self.sending[key] = info
        try:
            now = int(time.time() * 1000)
            await self.transport.broadcast(Message.server_message(
                MSG.BLOB_BEGIN,
                f"ob-{blob_id}-{uid}-begin",
                {
                    "blob_id": blob_id,
                    "kind": KIND.FILE,
                    "name": entry["name"],
                    "mime": entry.get("mime", ""),
                    "size": size,
                    "chunk_count": chunk_count,
                    "sha256": sha256,
                },
                dst=dev_id,
            ))
            for i in range(chunk_count):
                if not self.transport.connected(conn_id):
                    raise ConnectionError("设备已断开")
                part = base64.b64encode(data[i * 225:(i + 1) * 225]).decode("ascii")
                await self.transport.broadcast(Message.server_message(
                    MSG.BLOB_PART,
                    f"ob-{blob_id}-{uid}-{i}",
                    {"blob_id": blob_id, "index": i, "data": part},
                    dst=dev_id,
                ))
                info["sent"] = i + 1
            await self.transport.broadcast(Message.server_message(
                MSG.BLOB_DONE,
                f"ob-{blob_id}-{uid}-done",
                {
                    "blob_id": blob_id,
                    "ok": True,
                    "name": entry["name"],
                    "size": size,
                    "from": SERVER_ID,
                },
                dst=dev_id,
            ))
            self.outbox.mark_delivered(blob_id, dev_id)
            info["state"] = "done"
            self._log(f"待发送文件已送达: {entry['name']} → {dev_id}")
        except Exception as exc:
            info["state"] = "error"
            self._log(f"待发送文件失败: {entry['name']} → {dev_id}: {exc}")
        finally:
            def cleanup() -> None:
                if self.sending.get(key, {}).get("token") == token:
                    self.sending.pop(key, None)

            asyncio.get_running_loop().call_later(60, cleanup)

    async def delivery_worker(self) -> None:
        while True:
            blob_id, conn_id, dev_id = await self.delivery_queue.get()
            self.delivery_pending.discard((blob_id, conn_id, dev_id))
            try:
                await self.deliver_blob(blob_id, conn_id, dev_id)
            except Exception as exc:
                self._log(f"投递任务异常: {exc}")
            finally:
                self.delivery_queue.task_done()

    # ---- 定时 ----
    def prune(self) -> None:
        cutoff = int(time.time()) - 600
        for bid, info in list(self.receiving.items()):
            if info.get("started", 0) < cutoff:
                self.receiving.pop(bid, None)
                self.blobs.remove(bid)

    async def heartbeat(self) -> None:
        self.prune()
        await self.transport.broadcast(Message.server_message(
            MSG.HB,
            f"hb-{int(time.time() * 1000)}",
            {},
        ))

    # ---- 控制台 ----
    def snapshot(self, extra: dict | None = None) -> dict:
        snap = {
            "messages": list(self.recent),
            "clients": self.transport.client_snapshot(),
            "receiving": list(self.receiving.values()),
            "sending": list(self.sending.values()),
        }
        if extra:
            snap.update(extra)
        return snap
