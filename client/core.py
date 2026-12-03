"""客户端协议状态机（与平台、UI 无关）。

只依赖 Transport 接口和 shared/ 的协议模型；WinRT / BlueZ 传输层各自实现
Transport，tkinter / 网页 UI 只调用本类。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, Protocol

from frame import HEADER, encode as frame_encode
from message import Message
from protocol import (
    BLE_FILE_LIMIT,
    HEARTBEAT_SECONDS,
    HEARTBEAT_TIMEOUT_SECONDS,
    MSG as MSG_DICT,
    PROTOCOL_VERSION,
)
from types import SimpleNamespace

MSG = SimpleNamespace(**MSG_DICT)


class Transport(Protocol):
    """客户端传输接口：core.py 不关心 WinRT 还是 BlueZ。"""

    @property
    def connected(self) -> bool: ...

    async def connect(self, target: str) -> None: ...

    async def disconnect(self) -> None: ...

    async def write(self, frame: bytes) -> None: ...

    def on_frame(self, callback: Callable[[bytes], None]) -> None: ...


@dataclass
class IncomingBlob:
    name: str
    size: int
    sha256: str
    count: int
    parts: dict[int, str] = field(default_factory=dict)
    last: float = field(default_factory=time.monotonic)


class ClientCore:
    def __init__(
        self,
        transport: Transport,
        dev_id: str,
        inbox: Path,
        on_message: Callable[[dict], None],
        on_log: Callable[[str], None],
        on_state: Callable[[str], None],
        on_file: Callable[[dict], None],
    ) -> None:
        self.transport = transport
        self.dev_id = dev_id
        self.inbox = Path(inbox)
        self.on_message = on_message
        self.on_log = on_log
        self.on_state = on_state
        self.on_file = on_file

        self.msg_id = 0
        self.seen_ids: set[str] = set()
        self.down_buffer: dict[int, dict] = {}
        self.incoming: dict[str, IncomingBlob] = {}
        self.last_down = time.monotonic()
        self._tasks: list[asyncio.Task] = []
        self._running = False
        self.transport.on_frame(self.handle_frame)

    # ---- 生命周期 ----
    async def start(self, target: str) -> None:
        self._running = True
        await self._connect(target)
        self._tasks = [
            asyncio.create_task(self._heartbeat_loop()),
        ]

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.transport.disconnect()

    async def _connect(self, target: str) -> None:
        self.on_state("connecting")
        try:
            await self.transport.connect(target)
            self.clear_buffers()
            self.last_down = time.monotonic()
            self.on_state("connected")
            self.on_log("已连接到服务端")
            await self.send(Message(type=MSG.HELLO, data={
                "ver": PROTOCOL_VERSION, "dev_id": self.dev_id,
                "caps": ["text", "file"],
            }))
        except Exception as exc:
            self.on_state("disconnected")
            self.on_log(f"连接失败: {exc}")

    # ---- 帧 ----
    def clear_buffers(self) -> None:
        self.down_buffer.clear()
        self.incoming.clear()

    def handle_frame(self, frame: bytes) -> None:
        if len(frame) < HEADER.size:
            return
        mid, seq, count = HEADER.unpack_from(frame)
        payload = frame[HEADER.size:]
        entry = self.down_buffer.setdefault(
            mid, {"parts": {}, "count": count, "last": time.monotonic()}
        )
        entry["parts"][seq] = payload
        entry["last"] = time.monotonic()
        if len(entry["parts"]) == count:
            self.down_buffer.pop(mid, None)
            raw = b"".join(entry["parts"][i] for i in range(count))
            self.handle_message(raw)

    def _accept(self, msg: Message) -> bool:
        if msg.src == self.dev_id:
            return False
        if msg.dst not in ("*", self.dev_id):
            return False
        if msg.id and msg.id in self.seen_ids:
            return False
        if msg.id:
            self.seen_ids.add(msg.id)
            if len(self.seen_ids) > 512:
                self.seen_ids = set(list(self.seen_ids)[-256:])
        return True

    def handle_message(self, raw: bytes) -> None:
        msg = Message.from_json(raw)
        if msg is None:
            return
        self.last_down = time.monotonic()
        if msg.type == MSG.HB:
            return
        if msg.type == MSG.HELLO_ACK:
            self.on_log("握手完成")
            return
        if msg.type == MSG.HISTORY:
            for item in msg.data.get("items", []):
                old = Message.from_json(json.dumps(item).encode("utf-8"))
                if old is not None and self._accept(old):
                    self.on_message(old.to_dict())
            return
        if not self._accept(msg):
            return

        if msg.type == MSG.BLOB_BEGIN:
            d = msg.data
            if d.get("kind") == "file":
                self.incoming[str(d.get("blob_id", ""))] = IncomingBlob(
                    name=str(d.get("name", "file.bin")),
                    size=int(d.get("size", 0)),
                    sha256=str(d.get("sha256", "")),
                    count=int(d.get("chunk_count", 0)),
                )
            self.on_message(msg.to_dict())
        elif msg.type == MSG.BLOB_PART:
            d = msg.data
            blob_id = str(d.get("blob_id", ""))
            entry = self.incoming.get(blob_id)
            if entry is not None:
                entry.parts[int(d.get("index", 0))] = str(d.get("data", ""))
                entry.last = time.monotonic()
                self.on_message({
                    "type": "blob_progress",
                    "data": {"blob_id": blob_id, "got": len(entry.parts), "count": entry.count},
                })
                if len(entry.parts) == entry.count:
                    self._finish_blob(blob_id, entry)
        else:
            self.on_message(msg.to_dict())

    def _finish_blob(self, blob_id: str, entry: IncomingBlob) -> None:
        self.incoming.pop(blob_id, None)
        try:
            b64 = "".join(entry.parts[i] for i in range(entry.count))
            data = base64.b64decode(b64)
            ok = not entry.sha256 or hashlib.sha256(data).hexdigest() == entry.sha256
            self.inbox.mkdir(parents=True, exist_ok=True)
            target = self.inbox / (Path(entry.name).name or "file.bin")
            if target.exists():
                stem, suffix = target.stem, target.suffix
                i = 1
                while (self.inbox / f"{stem}-{i}{suffix}").exists():
                    i += 1
                target = self.inbox / f"{stem}-{i}{suffix}"
            target.write_bytes(data)
            self.on_log(f"文件 {entry.name} 已接收，校验{'通过' if ok else '失败'}")
            self.on_file({
                "name": entry.name, "size": entry.size, "bytes": data,
                "ok": ok, "blob_id": blob_id, "path": str(target),
            })
        except Exception as exc:
            self.on_log(f"文件重组失败: {exc}")

    # ---- 发送 ----
    async def send(self, msg: Message) -> bool:
        if not self.transport.connected:
            return False
        if not msg.id:
            msg.id = "c-" + uuid.uuid4().hex[:12]
        if not msg.src:
            msg.src = self.dev_id
        if not msg.dst:
            msg.dst = "*"
        msg.v = PROTOCOL_VERSION
        msg.ts = int(time.time() * 1000)
        payload = msg.to_json()
        for frame in frame_encode(payload, self.msg_id, 240):
            try:
                await self.transport.write(frame)
            except Exception as exc:
                self.on_log(f"写入失败: {exc}")
                self.msg_id = (self.msg_id + 1) & 0xFFFF or 1
                return False
        self.msg_id = (self.msg_id + 1) & 0xFFFF or 1
        return True

    async def send_text(self, text: str, dst: str = "*") -> bool:
        return await self.send(Message(type=MSG.TEXT, dst=dst, data={"text": text}))

    async def send_file(self, path: Path, on_progress=None, dst: str = "*") -> str:
        path = Path(path)
        data = path.read_bytes()
        if len(data) > BLE_FILE_LIMIT:
            raise ValueError("文件超过 20MB")
        b64 = base64.b64encode(data).decode("ascii")
        sha256 = hashlib.sha256(data).hexdigest()
        chunk = 300
        parts = [b64[i:i + chunk] for i in range(0, len(b64), chunk)] or [""]
        blob_id = "f-" + uuid.uuid4().hex[:12]
        if not await self.send(Message(type=MSG.BLOB_BEGIN, dst=dst, data={
            "blob_id": blob_id, "kind": "file", "name": path.name,
            "mime": "application/octet-stream", "size": len(data),
            "chunk_count": len(parts), "sha256": sha256,
        })):
            raise ConnectionError("连接已断开")
        for i, part in enumerate(parts):
            if not await self.send(Message(type=MSG.BLOB_PART, dst=dst, data={
                "blob_id": blob_id, "index": i, "data": part,
            })):
                raise ConnectionError("连接已断开")
            if on_progress:
                on_progress(round((i + 1) / len(parts) * 100))
        self.on_log(f"文件 {path.name} 已发出（{len(parts)} 片）")
        return blob_id

    # ---- 定时 ----
    async def _heartbeat_loop(self) -> None:
        while self._running:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            if not self.transport.connected:
                continue
            if time.monotonic() - self.last_down > HEARTBEAT_TIMEOUT_SECONDS:
                self.on_log("心跳超时，断开重连")
                await self.transport.disconnect()
                self.on_state("disconnected")
                continue
            now = time.monotonic()
            for mid, entry in list(self.down_buffer.items()):
                if now - entry["last"] > 10:
                    self.down_buffer.pop(mid, None)
            for bid, entry in list(self.incoming.items()):
                if now - entry.last > 10:
                    self.incoming.pop(bid, None)
            await self.send(Message(type=MSG.HB, data={}))
