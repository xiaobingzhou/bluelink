"""BlueLink v2 客户端核心（传输/UI 无关）。

只依赖 Transport 接口与 shared/models；WinRT/BlueZ 传输层各自实现 Transport，
tkinter/PWA 只消费事件。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

from frame import encode as frame_encode
from models import (
    Conversation,
    Message,
    Peer,
    TransferJob,
    conversation_id,
    new_id,
    peer_for,
    safe_name,
)
from protocol import (
    ALL_CAPS,
    AUTH_DENIED,
    AUTH_PAIR_REQUIRED,
    BLE_FILE_LIMIT,
    DEFAULT_CAPS,
    HEARTBEAT_SECONDS,
    HEARTBEAT_TIMEOUT_SECONDS,
    MSG as MSG_DICT,
    PROTOCOL_VERSION,
    SERVER_ID,
    TRANSFER_CHUNK_DEFAULT,
    TRANSFER_CHUNK_MAX,
    TRANSFER_CHUNK_MIN,
)
from types import SimpleNamespace

MSG = SimpleNamespace(**MSG_DICT)


class Transport(Protocol):
    @property
    def connected(self) -> bool: ...

    async def connect(self, target: str) -> None: ...

    async def disconnect(self) -> None: ...

    async def write(self, frame: bytes) -> None: ...

    def on_frame(self, callback: Callable[[bytes], None]) -> None: ...


@dataclass
class Outgoing:
    message: Message
    state: str = "queued"       # queued|sending|accepted|delivered|failed|expired
    delivered: int = 0
    total: int = 0
    conversation: str = "*"


class ClientCore:
    def __init__(
        self,
        transport: Transport,
        dev_id: str,
        name: str,
        inbox: Path,
        on_message: Callable[[dict], None],
        on_log: Callable[[str], None],
        on_state: Callable[[str], None],
        on_file: Callable[[dict], None],
        on_status: Callable[..., None] | None = None,
        on_roster: Callable[[list[dict]], None] | None = None,
        on_transfer: Callable[[str, dict], None] | None = None,
        token: str = "",
    ) -> None:
        self.transport = transport
        self.dev_id = dev_id
        self.name = name
        self.inbox = Path(inbox)
        self.token = token
        self.on_message = on_message
        self.on_log = on_log
        self.on_state = on_state
        self.on_file = on_file
        self.on_status = on_status or (lambda *a, **k: None)
        self.on_roster = on_roster or (lambda peers: None)
        self.on_transfer = on_transfer or (lambda event, job: None)

        self.state = "idle"
        self.msg_id = 0
        self.seen: set[tuple[str, str, str]] = set()
        self.history_seen: set[tuple[str, str, str]] = set()
        self.down_buffer: dict[int, dict] = {}
        self.outgoing: dict[str, Outgoing] = {}
        self.incoming: dict[str, TransferJob] = {}
        self.sending: dict[str, TransferJob] = {}
        self._accept_waiters: dict[str, asyncio.Future] = {}
        self._done_waiters: dict[str, asyncio.Future] = {}
        self.last_down = time.monotonic()
        self._tasks: list[asyncio.Task] = []
        self._running = False
        self._target = ""
        self._reconnecting = False
        self.partial = self.inbox / ".partial"
        self.transport.on_frame(self.handle_frame)

    # ------------------------------------------------------------------ 状态
    def _state(self, state: str) -> None:
        self.state = state
        self.on_state(state)

    async def start(self, target: str) -> None:
        self._running = True
        self._target = target
        await self._connect(target)
        self._tasks = [asyncio.create_task(self._heartbeat_loop())]

    async def stop(self) -> None:
        self._running = False
        for task in self._tasks:
            task.cancel()
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)
        await self.transport.disconnect()
        self._state("offline")

    async def _connect(self, target: str) -> None:
        self._state("connecting")
        try:
            await self.transport.connect(target)
            self.clear_buffers()
            self.last_down = time.monotonic()
            self._state("online")
            self.on_log("已连接到服务端")
            await self._send_now(Message(type=MSG.HELLO, data={
                "app_ver": "0.5.0", "client_id": self.dev_id, "name": self.name,
                "caps": list(ALL_CAPS), "token": self.token,
                "resume": {"transfers": list(self.incoming.keys())},
            }))
            await self._flush_queue()
        except Exception as exc:
            self._state("disconnected")
            self.on_log(f"连接失败: {exc}")

    async def _reconnect(self, target: str) -> None:
        self._state("reconnecting")
        try:
            await self._connect(target)
        except Exception:
            pass

    # ------------------------------------------------------------------ 帧
    def clear_buffers(self) -> None:
        self.down_buffer.clear()

    def handle_frame(self, frame: bytes) -> None:
        if len(frame) < 6:
            return
        mid = (frame[0] << 8) | frame[1]
        seq = (frame[2] << 8) | frame[3]
        count = (frame[4] << 8) | frame[5]
        entry = self.down_buffer.setdefault(mid, {"parts": {}, "count": count, "last": time.monotonic()})
        entry["parts"][seq] = frame[6:]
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
        key = (msg.conversation, msg.src, msg.id)
        if key in self.seen:
            return False
        self.seen.add(key)
        if len(self.seen) > 1024:
            self.seen = set(list(self.seen)[-512:])
        return True

    # ------------------------------------------------------------------ 消息
    def handle_message(self, raw: bytes) -> None:
        msg = Message.from_json(raw)
        if msg is None:
            return
        self.last_down = time.monotonic()
        if msg.type == MSG.HB:
            return
        if msg.type == MSG.HELLO_ACK:
            auth = str(msg.data.get("auth", ""))
            if auth in (AUTH_PAIR_REQUIRED, AUTH_DENIED):
                self.on_log("认证失败：请在服务端控制台查看配对码")
                self._state("error")
            else:
                self.on_log("握手完成")
                self._state("online")
            return
        if msg.type == MSG.ROSTER:
            peers = [Peer.from_dict(p) for p in msg.data.get("peers", [])]
            self.on_roster([p.to_dict() for p in peers if p is not None])
            return
        if msg.type == MSG.HISTORY:
            for item in msg.data.get("items", []):
                old = Message.from_dict(item)
                if old is None:
                    continue
                key = (old.conversation, old.src, old.id)
                if key in self.history_seen or key in self.seen:
                    continue
                self.history_seen.add(key)
                self.on_message(old.to_dict())
            return
        if msg.type == MSG.ACK:
            out = self.outgoing.get(str(msg.data.get("ref", "")))
            if out:
                out.state = "accepted"
                out.total = int(msg.data.get("total", len(msg.data.get("targets", []))))
                self.on_status(out.conversation, out.message.id, out.state,
                               out.delivered, out.total)
            return
        if msg.type == MSG.RECEIPT:
            ref = str(msg.data.get("ref", ""))
            out = self.outgoing.get(ref)
            if out:
                state = str(msg.data.get("state", "delivered"))
                if state == "delivered":
                    out.delivered += 1
                    out.state = "delivered" if out.delivered >= max(out.total, 1) else "accepted"
                else:
                    out.state = state
                self.on_status(out.conversation, out.message.id, out.state,
                               out.delivered, out.total)
            return

        if not self._accept(msg):
            return
        if msg.type == MSG.TEXT:
            self.on_message(msg.to_dict())
            self._spawn(self._send_receipt(msg, "delivered"))
        elif msg.type == MSG.TRANSFER_OFFER:
            self._on_offer(msg)
        elif msg.type == MSG.TRANSFER_CHUNK:
            self._on_chunk(msg)
        elif msg.type == MSG.TRANSFER_ACCEPT:
            fut = self._accept_waiters.get(str(msg.data.get("transfer_id", "")))
            if fut and not fut.done():
                fut.set_result(set(int(x) for x in msg.data.get("have", [])))
        elif msg.type == MSG.TRANSFER_ACK:
            fut = self._accept_waiters.get(str(msg.data.get("transfer_id", "")))
            if fut and not fut.done():
                tid = str(msg.data.get("transfer_id", ""))
                job = self.sending.get(tid)
                if job is not None:
                    fut.set_result(set(range(job.total)) - set(
                        int(x) for x in msg.data.get("missing", [])))
        elif msg.type == MSG.TRANSFER_DONE:
            self._on_done(msg)
        elif msg.type == MSG.TRANSFER_CANCEL:
            self._on_cancel(msg)
        elif msg.type == MSG.ERROR:
            action = msg.data.get("action") or ""
            self.on_log(
                f"服务端错误 {msg.data.get('code')}: {msg.data.get('msg')}"
                + (f"\n提示: {action}" if action else "")
            )
        else:
            self.on_message(msg.to_dict())

    async def _send_receipt(self, msg: Message, state: str) -> None:
        await self._send_now(Message(type=MSG.RECEIPT, dst=msg.src, data={
            "ref": msg.id, "to": msg.src, "state": state, "seq": msg.seq,
        }))

    # ------------------------------------------------------------------ 发送
    async def _send_now(self, msg: Message) -> bool:
        if not self.transport.connected:
            return False
        if not msg.src:
            msg.src = self.dev_id
        if not msg.dst:
            msg.dst = "*"
        msg.v = PROTOCOL_VERSION
        msg.ts = int(time.time() * 1000)
        payload = msg.to_json()
        for frame in frame_encode(payload, self.msg_id, 240):
            await self.transport.write(frame)
        self.msg_id = (self.msg_id + 1) & 0xFFFF or 1
        return True

    async def send_text(self, text: str, dst: str = "*") -> bool:
        msg = Message(type=MSG.TEXT, src=self.dev_id, dst=dst, data={"text": text})
        conv = msg.conversation
        out = Outgoing(message=msg, conversation=conv, total=1 if dst != "*" else 0)
        self.outgoing[msg.id] = out
        self.on_status(conv, msg.id, "queued", 0, out.total)
        if not self.transport.connected:
            return False
        out.state = "sending"
        self.on_status(conv, msg.id, out.state, 0, out.total)
        try:
            await self._send_now(msg)
        except Exception as exc:
            out.state = "failed"
            self.on_log(f"发送失败: {exc}")
            self.on_status(conv, msg.id, out.state, 0, out.total, str(exc))
            return False
        return True

    async def _flush_queue(self) -> None:
        for out in list(self.outgoing.values()):
            if out.state == "queued":
                out.state = "sending"
                try:
                    await self._send_now(out.message)
                except Exception:
                    out.state = "queued"
                    break

    # ------------------------------------------------------------------ 文件发送
    async def send_file(self, path: Path, dst: str = "*", on_progress=None) -> str:
        path = Path(path)
        data = path.read_bytes()
        if len(data) > BLE_FILE_LIMIT:
            raise ValueError("文件超过 20MB")
        chunk = TRANSFER_CHUNK_DEFAULT
        total = max(1, (len(data) + chunk - 1) // chunk)
        tid = new_id("t")
        job = TransferJob(
            transfer_id=tid, direction="down", peer_id=dst,
            conversation="*" if dst == "*" else conversation_id(self.dev_id, dst),
            name=safe_name(path.name), mime="application/octet-stream",
            size=len(data), sha256=hashlib.sha256(data).hexdigest(),
            chunk_size=chunk, total=total, state="queued", origin=self.dev_id, dst=dst,
        )
        self.sending[tid] = job
        self.on_transfer("state", {"transfer_id": tid, "state": "queued",
                                   "conversation": job.conversation, "name": job.name})
        fut = asyncio.get_running_loop().create_future()
        self._accept_waiters[tid] = fut
        await self._send_now(Message(type=MSG.TRANSFER_OFFER, src=self.dev_id, dst=dst, data={
            "transfer_id": tid, "dst": dst, "name": job.name, "mime": job.mime,
            "size": job.size, "sha256": job.sha256, "chunk_size": chunk, "total": total,
        }))
        try:
            have = await asyncio.wait_for(fut, timeout=10)
        except asyncio.TimeoutError:
            have = set()
        self._accept_waiters.pop(tid, None)
        job.state = "sending"
        self.on_transfer("state", {"transfer_id": tid, "state": "sending",
                                   "conversation": job.conversation, "name": job.name})
        try:
            for i in range(total):
                if i in have:
                    continue
                chunk_data = data[i * chunk:(i + 1) * chunk]
                await self._send_now(Message(type=MSG.TRANSFER_CHUNK, src=self.dev_id, dst=dst, data={
                    "transfer_id": tid, "index": i,
                    "data": base64.b64encode(chunk_data).decode("ascii"),
                }))
                job.have.add(i)
                if on_progress:
                    on_progress(int((i + 1) * 100 / total))
                self.on_transfer("progress", {"transfer_id": tid, "sent": i + 1,
                                              "total": total, "conversation": job.conversation})
            done_fut = asyncio.get_running_loop().create_future()
            self._done_waiters[tid] = done_fut
            await self._send_now(Message(type=MSG.TRANSFER_DONE, src=self.dev_id, dst=dst, data={
                "transfer_id": tid,
            }))
            try:
                ok = await asyncio.wait_for(done_fut, timeout=120)
            except asyncio.TimeoutError:
                ok = False
            self._done_waiters.pop(tid, None)
            job.state = "done" if ok else "failed"
            job.error = "" if ok else "接收方未确认"
            self.on_transfer("state", {"transfer_id": tid, "state": job.state,
                                       "conversation": job.conversation, "name": job.name,
                                       "error": job.error})
        except Exception as exc:
            job.state = "failed"
            job.error = str(exc)
            self.on_transfer("state", {"transfer_id": tid, "state": "failed",
                                       "conversation": job.conversation, "error": str(exc)})
            raise
        return tid

    # ------------------------------------------------------------------ 文件接收
    def _partial_dir(self, tid: str) -> Path:
        return self.partial / tid

    def _on_offer(self, msg: Message) -> None:
        d = msg.data
        tid = str(d.get("transfer_id") or "")
        if not tid:
            return
        part = self._partial_dir(tid)
        part.mkdir(parents=True, exist_ok=True)
        have: set[int] = set()
        for item in part.glob("chunk-*"):
            try:
                have.add(int(item.name.split("-")[1]))
            except (IndexError, ValueError):
                pass
        job = TransferJob(
            transfer_id=tid, direction="up", peer_id=msg.src,
            conversation=msg.conversation, name=safe_name(str(d.get("name", "file.bin"))),
            mime=str(d.get("mime", "")), size=int(d.get("size", 0)),
            sha256=str(d.get("sha256", "")), chunk_size=int(d.get("chunk_size", 0)),
            total=int(d.get("total", 0)), have=have, state="receiving",
            origin=msg.src, dst=str(d.get("dst", "*")),
        )
        self.incoming[tid] = job
        (part / "meta.json").write_text(json.dumps({
            "name": job.name, "size": job.size, "sha256": job.sha256,
            "chunk_size": job.chunk_size, "total": job.total,
        }, ensure_ascii=False), encoding="utf-8")
        self.on_transfer("state", {"transfer_id": tid, "state": "receiving",
                                   "conversation": job.conversation, "name": job.name})
        self._spawn(self._send_now(Message(type=MSG.TRANSFER_ACCEPT, src=self.dev_id, dst=msg.src, data={
            "transfer_id": tid, "have": sorted(have),
        })))

    def _on_chunk(self, msg: Message) -> None:
        d = msg.data
        tid = str(d.get("transfer_id") or "")
        job = self.incoming.get(tid)
        if job is None:
            return
        try:
            index = int(d.get("index", -1))
            data = base64.b64decode(str(d.get("data", "")))
        except Exception:
            return
        if index < 0 or index >= job.total:
            return
        part = self._partial_dir(tid)
        part.mkdir(parents=True, exist_ok=True)
        (part / f"chunk-{index}").write_bytes(data)
        job.have.add(index)
        self.on_transfer("progress", {
            "transfer_id": tid, "sent": len(job.have), "total": job.total,
            "conversation": job.conversation,
        })
        if len(job.have) % 20 == 0:
            self._spawn(self._send_now(Message(type=MSG.TRANSFER_ACK, src=self.dev_id, dst=msg.src, data={
                "transfer_id": tid, "missing": job.missing,
            })))

    def _on_done(self, msg: Message) -> None:
        d = msg.data
        tid = str(d.get("transfer_id") or "")
        if "ok" not in d:
            # 发送方已完成，进入校验
            job = self.incoming.get(tid)
            if job is None:
                return
            self._finish_incoming(job)
            return
        fut = self._done_waiters.pop(tid, None)
        if fut and not fut.done():
            fut.set_result(bool(d.get("ok")))

    def _finish_incoming(self, job: TransferJob) -> None:
        part = self._partial_dir(job.transfer_id)
        chunks = []
        for i in range(job.total):
            file = part / f"chunk-{i}"
            if not file.exists():
                return
            chunks.append(file.read_bytes())
        data = b"".join(chunks)
        ok = hashlib.sha256(data).hexdigest() == job.sha256
        if not ok:
            job.state = "failed"
            self.on_transfer("state", {"transfer_id": job.transfer_id, "state": "failed",
                                       "conversation": job.conversation, "error": "校验失败"})
            self._spawn(self._send_now(Message(type=MSG.TRANSFER_DONE, src=self.dev_id,
                                               dst=job.peer_id, data={"transfer_id": job.transfer_id,
                                                                      "ok": False})))
            return
        self.inbox.mkdir(parents=True, exist_ok=True)
        target = self.inbox / safe_name(job.name)
        if target.exists():
            stem, suffix = target.stem, target.suffix
            i = 1
            while (self.inbox / f"{stem}-{i}{suffix}").exists():
                i += 1
            target = self.inbox / f"{stem}-{i}{suffix}"
        target.write_bytes(data)
        job.state = "done"
        self.incoming.pop(job.transfer_id, None)
        import shutil
        shutil.rmtree(part, ignore_errors=True)
        self.on_transfer("state", {"transfer_id": job.transfer_id, "state": "done",
                                   "conversation": job.conversation, "name": job.name})
        self.on_file({"name": job.name, "size": job.size, "bytes": data,
                      "ok": True, "blob_id": job.transfer_id, "path": str(target)})
        self._spawn(self._send_now(Message(type=MSG.TRANSFER_DONE, src=self.dev_id,
                                           dst=job.peer_id, data={"transfer_id": job.transfer_id,
                                                                  "ok": True})))

    def _on_cancel(self, msg: Message) -> None:
        tid = str(msg.data.get("transfer_id") or "")
        job = self.incoming.pop(tid, None)
        if job:
            import shutil
            shutil.rmtree(self._partial_dir(tid), ignore_errors=True)
        fut = self._accept_waiters.pop(tid, None)
        if fut and not fut.done():
            fut.set_exception(ConnectionError("已取消"))

    # ------------------------------------------------------------------ 定时
    async def _heartbeat_loop(self) -> None:
        while self._running:
            await asyncio.sleep(HEARTBEAT_SECONDS)
            if not self.transport.connected:
                if not self._reconnecting and self._target:
                    self._spawn(self._try_reconnect())
                continue
            if time.monotonic() - self.last_down > HEARTBEAT_TIMEOUT_SECONDS:
                self.on_log("心跳超时，断开重连")
                self._state("reconnecting")
                await self.transport.disconnect()
                continue
            now = time.monotonic()
            for mid, entry in list(self.down_buffer.items()):
                if now - entry["last"] > 10:
                    self.down_buffer.pop(mid, None)
            await self._send_now(Message(type=MSG.HB, src=self.dev_id, data={}))

    async def _try_reconnect(self) -> None:
        self._reconnecting = True
        delay = 1
        try:
            while self._running and not self.transport.connected:
                self._state("reconnecting")
                try:
                    await self._connect(self._target)
                    if self.transport.connected:
                        return
                except Exception:
                    pass
                await asyncio.sleep(min(delay, 30))
                delay = min(delay * 2, 30)
        finally:
            self._reconnecting = False

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        task.add_done_callback(lambda t: t.exception() if not t.cancelled() else None)
