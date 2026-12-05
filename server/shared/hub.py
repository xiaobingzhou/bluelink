"""BlueLink v2 服务端中枢（与传输层、平台无关）。

职责：身份/名册、认证、文本存储转发、投递游标、回执、文件作业与续传、历史。
Win/Linux 只实现 ServerTransport；本文件不出现任何平台判断。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from models import (
    Conversation,
    Message,
    Peer,
    TransferJob,
    conversation_id,
    new_id,
    safe_name,
    validate_text,
    validate_transfer,
)
from protocol import (
    AUTH_DENIED,
    AUTH_OK,
    AUTH_OPEN,
    AUTH_PAIR_REQUIRED,
    AUTH_TOKEN,
    BLE_FILE_LIMIT,
    DEFAULT_CAPS,
    ERR as ERR_DICT,
    ERROR_ACTIONS,
    HEARTBEAT_SECONDS,
    HISTORY_LIMIT,
    HISTORY_REPLAY_LIMIT,
    MSG as MSG_DICT,
    PROTOCOL_VERSION,
    ROSTER_LIMIT,
    SERVER_ID,
    TEXT_QUEUE_LIMIT,
    TEXT_QUEUE_TTL_SECONDS,
    TRANSFER_EXPIRE_SECONDS,
    TRANSFER_TIMEOUT_SECONDS,
    TRANSFER_TOTAL_LIMIT,
)
from types import SimpleNamespace

MSG = SimpleNamespace(**MSG_DICT)
ERR = SimpleNamespace(**ERR_DICT)
STATE_VERSION = 1


class ServerTransport(Protocol):
    """服务端传输接口：中枢只依赖这些能力。"""

    async def send(self, msg: Message, to: str) -> None: ...

    def set_conn(self, conn_id: str, client_id: str) -> None: ...

    def conns_for(self, client_id: str) -> list[str]: ...

    def connected(self, client_id: str) -> bool: ...

    def log(self, text: str) -> None: ...


@dataclass
class PeerSession:
    peer: Peer
    conn_id: str = ""
    online: bool = False
    last_delivered_seq: int = 0
    queue: deque[Message] = field(default_factory=deque)


class Hub:
    def __init__(
        self,
        root: Path,
        transport: ServerTransport,
        server_name: str = "BlueLink",
        server_id: str = "",
        auth_mode: str = AUTH_OPEN,
        token: str = "",
    ) -> None:
        self.root = Path(root)
        self.transport = transport
        self.server_name = server_name
        self.server_id = server_id or new_id("srv")
        self.auth_mode = auth_mode
        self.token = token or (f"{int(time.time()) % 1000000:06d}" if auth_mode == AUTH_TOKEN else "")
        self.peers: dict[str, PeerSession] = {}
        self.next_seq = 1
        self.history: dict[str, deque[Message]] = {}
        self.receipts: dict[str, dict[str, Any]] = {}
        self.incoming: dict[str, TransferJob] = {}
        self.outgoing: dict[tuple[str, str], TransferJob] = {}
        self._tasks: set[asyncio.Task] = set()
        self._lock = asyncio.Lock()

        self.inbox = self.root / "inbox"
        self.outbox = self.root / "outbox"
        self.transfers = self.root / "transfers"
        self.state_file = self.root / "state.json"
        for path in (self.inbox, self.outbox, self.transfers,
                     self.transfers / "incoming", self.transfers / "outgoing"):
            path.mkdir(parents=True, exist_ok=True)
        self._load_state()

    # ------------------------------------------------------------------ log
    def log(self, text: str) -> None:
        self.transport.log(text)

    # -------------------------------------------------------------- 持久化
    def _state_dict(self) -> dict[str, Any]:
        return {
            "schema_version": STATE_VERSION,
            "server_id": self.server_id,
            "next_seq": self.next_seq,
            "token": self.token,
            "peers": [{"peer": p.peer.to_dict(), "last": p.last_delivered_seq} for p in self.peers.values()],
            "queues": {cid: [m.to_dict() for m in p.queue] for cid, p in self.peers.items()},
            "history": {k: [m.to_dict() for m in v] for k, v in self.history.items()},
            "receipts": self.receipts,
            "incoming": [j.to_dict() for j in self.incoming.values()],
            "outgoing": [j.to_dict() for j in self.outgoing.values()],
        }

    def _save(self) -> None:
        payload = json.dumps(self._state_dict(), ensure_ascii=False, indent=2)
        tmp = self.state_file.with_name("state.json.tmp")
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, self.state_file)

    def _load_state(self) -> None:
        try:
            raw = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if raw.get("schema_version") != STATE_VERSION:
            self.log(f"状态 schema 不匹配（{raw.get('schema_version')}），忽略旧状态")
            return
        self.server_id = str(raw.get("server_id") or self.server_id)
        self.next_seq = int(raw.get("next_seq", 1) or 1)
        self.token = str(raw.get("token") or self.token)
        for item in raw.get("peers", []):
            peer = Peer.from_dict(item.get("peer", {}))
            if peer is None:
                continue
            session = PeerSession(peer=peer, last_delivered_seq=int(item.get("last", 0)))
            for msg_dict in raw.get("queues", {}).get(peer.client_id, []):
                msg = Message.from_dict(msg_dict)
                if msg is not None:
                    session.queue.append(msg)
            self.peers[peer.client_id] = session
        for conv, items in raw.get("history", {}).items():
            self.history[conv] = deque(
                [m for m in (Message.from_dict(x) for x in items) if m is not None],
                maxlen=HISTORY_LIMIT,
            )
        self.receipts = raw.get("receipts", {}) or {}
        for item in raw.get("incoming", []):
            job = self._job_from_dict(item)
            if job is not None:
                self.incoming[job.transfer_id] = job
        for item in raw.get("outgoing", []):
            job = self._job_from_dict(item)
            if job is not None:
                self.outgoing[(job.transfer_id, job.peer_id)] = job

    @staticmethod
    def _job_from_dict(item: dict[str, Any]) -> TransferJob | None:
        try:
            return TransferJob(
                transfer_id=str(item["transfer_id"]),
                direction=str(item["direction"]),
                peer_id=str(item["peer_id"]),
                conversation=str(item.get("conversation", "*")),
                origin=str(item.get("origin", "")),
                dst=str(item.get("dst", "*")),
                name=str(item["name"]),
                mime=str(item.get("mime", "")),
                size=int(item["size"]),
                sha256=str(item["sha256"]),
                chunk_size=int(item["chunk_size"]),
                total=int(item["total"]),
                have=set(int(x) for x in item.get("have", [])),
                state=str(item.get("state", "queued")),
                error=str(item.get("error", "")),
                created=int(item.get("created", 0)),
                updated=int(item.get("updated", 0)),
            )
        except (KeyError, TypeError, ValueError):
            return None

    # -------------------------------------------------------------- 工具
    def _session(self, client_id: str) -> PeerSession | None:
        return self.peers.get(client_id)

    def _online_peers(self) -> list[PeerSession]:
        return [p for p in self.peers.values() if p.online]

    def _peer_list(self) -> list[dict[str, Any]]:
        return [p.peer.to_dict() for p in self.peers.values()]

    def _targets_snapshot(self, sender_id: str) -> list[str]:
        return [p.peer.client_id for p in self.peers.values()
                if p.peer.client_id != sender_id]

    async def _send(self, client_id: str, msg: Message) -> bool:
        if not self.transport.connected(client_id):
            return False
        try:
            await self.transport.send(msg, client_id)
            return True
        except Exception as exc:
            self.log(f"发送失败 {client_id}: {exc}")
            return False

    async def _broadcast(self, msg: Message) -> None:
        for session in self._online_peers():
            await self._send(session.peer.client_id, msg)

    async def _roster(self) -> None:
        await self._broadcast(Message.server(MSG.ROSTER, {"peers": self._peer_list()}))

    def _error(self, code: int, text: str, dst: str, ref: str = "") -> Message:
        return Message.server(MSG.ERROR, {
            "code": code, "msg": text, "ref": ref, "action": ERROR_ACTIONS.get(code, ""),
        }, dst=dst)

    def _history_for(self, client_id: str) -> list[Message]:
        items: list[Message] = []
        public = self.history.get("*")
        if public:
            items.extend(list(public)[-HISTORY_REPLAY_LIMIT:])
        for conv, messages in self.history.items():
            if conv == "*":
                continue
            parts = conv.split(":")
            if len(parts) >= 3 and client_id in parts[1:]:
                items.extend(list(messages)[-HISTORY_REPLAY_LIMIT:])
        items.sort(key=lambda m: m.seq)
        return items[-HISTORY_REPLAY_LIMIT * 2:]

    def _remember(self, msg: Message) -> None:
        conv = msg.conversation
        bucket = self.history.setdefault(conv, deque(maxlen=HISTORY_LIMIT))
        if not any(x.id == msg.id and x.src == msg.src for x in bucket):
            bucket.append(msg)

    # -------------------------------------------------------------- 生命周期
    async def handle(self, conn_id: str, raw: bytes) -> None:
        msg = Message.from_json(raw)
        if msg is None:
            return
        async with self._lock:
            if msg.v != PROTOCOL_VERSION:
                client_id = self._find_dev_by_conn(conn_id)
                if not client_id and msg.type == MSG.HELLO:
                    client_id = str(msg.data.get("client_id") or msg.src or "")
                    if client_id:
                        self.transport.set_conn(conn_id, client_id)
                if client_id:
                    await self._send(client_id, self._error(
                        ERR.PROTOCOL_VERSION, "协议版本不一致", client_id, msg.id))
                self.log(f"拒绝版本 {msg.v}（需要 {PROTOCOL_VERSION}）")
                return
            handler = {
                MSG.HELLO: self._on_hello,
                MSG.PROFILE: self._on_profile,
                MSG.BYE: self._on_bye,
                MSG.TEXT: self._on_text,
                MSG.RECEIPT: self._on_receipt,
                MSG.TRANSFER_OFFER: self._on_transfer_offer,
                MSG.TRANSFER_ACCEPT: self._on_transfer_accept,
                MSG.TRANSFER_CHUNK: self._on_transfer_chunk,
                MSG.TRANSFER_ACK: self._on_transfer_ack,
                MSG.TRANSFER_DONE: self._on_transfer_done,
                MSG.TRANSFER_CANCEL: self._on_transfer_cancel,
                MSG.HB: self._on_hb,
            }.get(msg.type)
            if handler is None:
                client_id = self._find_dev_by_conn(conn_id) or msg.src
                await self._send(client_id, self._error(
                    ERR.BAD_MESSAGE, f"未知消息类型 {msg.type}", client_id, msg.id))
                return
            try:
                await handler(conn_id, msg)
            except Exception as exc:
                self.log(f"处理 {msg.type} 异常: {exc!r}")
                client_id = self._find_dev_by_conn(conn_id) or msg.src
                if client_id:
                    await self._send(client_id, self._error(
                        ERR.BAD_MESSAGE, "消息处理失败", client_id, msg.id))

    def _find_dev_by_conn(self, conn_id: str) -> str:
        for cid, session in self.peers.items():
            if session.conn_id == conn_id:
                return cid
        return ""

    async def disconnect(self, conn_id: str) -> None:
        async with self._lock:
            client_id = self._find_dev_by_conn(conn_id)
            if not client_id:
                return
            session = self.peers[client_id]
            session.online = False
            session.conn_id = ""
            self.log(f"设备离线: {client_id}")
            await self._roster()
            self._save()

    async def tick(self) -> None:
        """定时清理过期队列；心跳由服务端循环单独发送。"""
        async with self._lock:
            now = time.time()
            changed = False
            for session in self.peers.values():
                keep: deque[Message] = deque()
                for msg in session.queue:
                    if now - (msg.ts / 1000) > TEXT_QUEUE_TTL_SECONDS:
                        changed = True
                        self._mark_receipt(msg.id, session.peer.client_id, "expired")
                        origin = self.receipts.get(msg.id, {}).get("src", "")
                        if origin and origin in self.peers:
                            await self._send(origin, Message.server(MSG.RECEIPT, {
                                "ref": msg.id, "to": session.peer.client_id, "state": "expired",
                            }, dst=origin))
                    else:
                        keep.append(msg)
                session.queue = keep
            for job in list(self.outgoing.values()):
                if job.state in ("done", "cancelled", "failed"):
                    continue
                if now - job.updated > TRANSFER_EXPIRE_SECONDS:
                    job.state = "expired"
                    changed = True
            if changed:
                self._save()

    # -------------------------------------------------------------- 身份
    async def _on_hello(self, conn_id: str, msg: Message) -> None:
        d = msg.data
        client_id = str(d.get("client_id") or "")
        name = safe_name(str(d.get("name") or ""), client_id or "设备")
        if not client_id:
            return
        # 先建立临时连接映射，认证失败时也能把原因发回去
        self.transport.set_conn(conn_id, client_id)
        if self.auth_mode == AUTH_TOKEN:
            if str(d.get("token") or "") != self.token:
                state = AUTH_PAIR_REQUIRED if not d.get("token") else AUTH_DENIED
                await self._send(client_id, Message.server(MSG.HELLO_ACK, {
                    "server_id": self.server_id, "server_name": self.server_name,
                    "app_ver": str(d.get("app_ver", "")), "caps": list(DEFAULT_CAPS),
                    "up_mtu": 512, "down_mtu": 512, "auth": state,
                }))
                await self._send(client_id, self._error(
                    ERR.AUTH_REQUIRED, "需要配对码", client_id, msg.id))
                self.log(f"认证失败: {client_id}")
                return

        existing = self.peers.get(client_id)
        if existing is None and len(self.peers) >= ROSTER_LIMIT:
            await self._send(client_id, self._error(
                ERR.ROSTER_REJECTED, "在线设备已达上限", client_id, msg.id))
            return
        peer = Peer(
            client_id=client_id, name=name, online=True, since=int(time.time()),
            caps=tuple(str(x) for x in d.get("caps", DEFAULT_CAPS)),
        )
        if existing is not None:
            peer.since = existing.peer.since or int(time.time())
            session = existing
            session.peer = peer
        else:
            session = PeerSession(peer=peer)
            self.peers[client_id] = session
        session.online = True
        session.conn_id = conn_id
        self.transport.set_conn(conn_id, client_id)
        self.log(f"设备上线: {name} ({client_id})")

        await self._send(client_id, Message.server(MSG.HELLO_ACK, {
            "server_id": self.server_id, "server_name": self.server_name,
            "app_ver": str(d.get("app_ver", "")), "caps": list(DEFAULT_CAPS),
            "up_mtu": 512, "down_mtu": 512, "auth": AUTH_OK,
        }, dst=client_id))
        await self._roster()
        history = self._history_for(client_id)
        if history:
            await self._send(client_id, Message.server(
                MSG.HISTORY, {"items": [m.to_dict() for m in history]}, dst=client_id))
        await self._replay_queue(session)
        await self._resume_for(client_id)
        self._save()

    async def _on_profile(self, conn_id: str, msg: Message) -> None:
        client_id = self._find_dev_by_conn(conn_id)
        if not client_id:
            return
        name = safe_name(str(msg.data.get("name") or ""), client_id)
        self.peers[client_id].peer.name = name
        await self._roster()
        self._save()

    async def _on_bye(self, conn_id: str, msg: Message) -> None:
        await self.disconnect(conn_id)

    async def _on_hb(self, conn_id: str, msg: Message) -> None:
        return

    def _heartbeat(self) -> Message:
        return Message.server(MSG.HB, {})

    async def heartbeat(self) -> None:
        msg = self._heartbeat()
        await self._broadcast(msg)

    # -------------------------------------------------------------- 文本
    async def _on_text(self, conn_id: str, msg: Message) -> None:
        sender = self._find_dev_by_conn(conn_id)
        if not sender:
            return
        ok, err = validate_text(msg.data.get("text"))
        if not ok:
            await self._send(sender, self._error(ERR.BAD_MESSAGE, err, sender, msg.id))
            return
        if msg.dst == "*":
            targets = self._targets_snapshot(sender)
        else:
            targets = [msg.dst] if msg.dst in self.peers and msg.dst != sender else []
        seq = self.next_seq
        self.next_seq += 1
        outgoing = Message(
            type=MSG.TEXT, id=msg.id, src=sender, dst=msg.dst, ts=msg.ts,
            seq=seq, data={"text": msg.data.get("text", "")},
        )
        self._remember(outgoing)
        self.receipts[outgoing.id] = {
            "total": len(targets), "src": sender,
            "targets": {tid: "accepted" for tid in targets},
        }
        await self._send(sender, Message.server(MSG.ACK, {
            "ref": outgoing.id, "state": "accepted", "targets": targets,
            "total": len(targets),
        }, dst=sender))
        for tid in targets:
            session = self.peers.get(tid)
            if session is None:
                continue
            session.queue.append(outgoing)
            if session.online:
                await self._send(tid, outgoing)
        self._save()

    async def _on_receipt(self, conn_id: str, msg: Message) -> None:
        sender = self._find_dev_by_conn(conn_id)
        if not sender:
            return
        ref = str(msg.data.get("ref") or "")
        to = str(msg.data.get("to") or msg.dst)
        state = str(msg.data.get("state") or "delivered")
        self._mark_receipt(ref, sender, state)
        # 从该设备的待投递队列移除，并用队列里的 seq 推进游标
        session = self.peers.get(sender)
        if session:
            seq = int(msg.data.get("seq", 0) or 0)
            for item in session.queue:
                if item.id == ref:
                    seq = max(seq, item.seq)
            session.queue = deque(m for m in session.queue if m.id != ref)
            session.last_delivered_seq = max(session.last_delivered_seq, seq)
        origin = self.receipts.get(ref, {}).get("src", "")
        if origin and origin in self.peers:
            await self._send(origin, Message.server(MSG.RECEIPT, {
                "ref": ref, "to": sender, "state": state,
            }, dst=origin))
        self._save()

    def _mark_receipt(self, ref: str, target: str, state: str) -> None:
        entry = self.receipts.get(ref)
        if not entry:
            return
        entry.setdefault("targets", {})[target] = state

    async def _replay_queue(self, session: PeerSession) -> None:
        for msg in list(session.queue):
            if msg.seq > session.last_delivered_seq:
                await self._send(session.peer.client_id, msg)

    # -------------------------------------------------------------- 文件
    def _incoming_dir(self, transfer_id: str) -> Path:
        return self.transfers / "incoming" / transfer_id

    def _outgoing_file(self, job: TransferJob) -> Path:
        return self.transfers / "outgoing" / f"{job.transfer_id}_{safe_name(job.name)}"

    async def _on_transfer_offer(self, conn_id: str, msg: Message) -> None:
        sender = self._find_dev_by_conn(conn_id)
        if not sender:
            return
        d = msg.data
        ok, err = validate_transfer({**d, "total": d.get("total", 0)})
        if not ok:
            await self._send(sender, self._error(ERR.BAD_MESSAGE, err, sender, msg.id))
            return
        size = int(d["size"])
        if size > BLE_FILE_LIMIT:
            await self._send(sender, self._error(ERR.FILE_TOO_LARGE, "文件超过 20MB", sender, msg.id))
            return
        tid = str(d.get("transfer_id") or new_id("t"))
        existing = self.incoming.get(tid)
        part = self._incoming_dir(tid)
        have: set[int] = set()
        if existing is not None:
            have = set(existing.have)
        elif part.exists():
            for item in part.glob("chunk-*"):
                try:
                    have.add(int(item.name.split("-")[1]))
                except (IndexError, ValueError):
                    pass
        job = TransferJob(
            transfer_id=tid, direction="up", peer_id=sender,
            conversation=conversation_id(sender, str(d.get("dst", "*"))),
            name=safe_name(str(d["name"])), mime=str(d.get("mime", "")),
            size=size, sha256=str(d["sha256"]), chunk_size=int(d["chunk_size"]),
            total=int(d["total"]), have=have, state="sending",
            origin=sender, dst=str(d.get("dst", "*")),
        )
        self.incoming[tid] = job
        part.mkdir(parents=True, exist_ok=True)
        (part / "meta.json").write_text(json.dumps({
            "size": size, "sha256": job.sha256, "chunk_size": job.chunk_size,
            "total": job.total, "name": job.name, "dst": str(d.get("dst", "*")),
        }, ensure_ascii=False), encoding="utf-8")
        await self._send(sender, Message.server(MSG.TRANSFER_ACCEPT, {
            "transfer_id": tid, "have": sorted(have),
        }, dst=sender))
        self._save()

    async def _on_transfer_chunk(self, conn_id: str, msg: Message) -> None:
        sender = self._find_dev_by_conn(conn_id)
        if not sender:
            return
        d = msg.data
        tid = str(d.get("transfer_id") or "")
        job = self.incoming.get(tid)
        if job is None:
            return
        try:
            index = int(d.get("index", -1))
        except (TypeError, ValueError):
            return
        if index < 0 or index >= job.total:
            await self._send(sender, self._error(ERR.TRANSFER_BAD_CHUNK, "分片索引非法", sender, msg.id))
            return
        try:
            data = base64.b64decode(str(d.get("data", "")))
        except Exception:
            return
        part = self._incoming_dir(tid)
        part.mkdir(parents=True, exist_ok=True)
        (part / f"chunk-{index}").write_bytes(data)
        job.have.add(index)
        job.updated = int(time.time())
        if len(job.have) % 20 == 0:
            await self._send(sender, Message.server(MSG.TRANSFER_ACK, {
                "transfer_id": tid, "missing": job.missing,
            }, dst=sender))
            self._save()

    async def _on_transfer_ack(self, conn_id: str, msg: Message) -> None:
        sender = self._find_dev_by_conn(conn_id)
        if not sender:
            return
        tid = str(msg.data.get("transfer_id") or "")
        job = self.outgoing.get((tid, sender))
        if job is None:
            return
        missing = set(int(x) for x in msg.data.get("missing", []))
        job.have = set(range(job.total)) - missing
        job.updated = int(time.time())
        job.state = "sending"
        self._spawn(self._run_outgoing(job))

    async def _on_transfer_done(self, conn_id: str, msg: Message) -> None:
        sender = self._find_dev_by_conn(conn_id)
        if not sender:
            return
        d = msg.data
        tid = str(d.get("transfer_id") or "")
        outgoing = self.outgoing.get((tid, sender))
        if outgoing is not None:
            if bool(d.get("ok")):
                outgoing.state = "done"
                self.outgoing.pop((tid, sender), None)
                self._remember(Message.server(MSG.TRANSFER_DONE, {
                    "transfer_id": tid, "ok": True, "name": outgoing.name,
                    "size": outgoing.size, "from": outgoing.origin or SERVER_ID,
                }, seq=self.next_seq))
                self.next_seq += 1
                origin = outgoing.origin
                if origin and origin in self.peers:
                    await self._send(origin, Message.server(MSG.RECEIPT, {
                        "ref": tid, "to": sender, "state": "delivered",
                    }, dst=origin))
            else:
                outgoing.state = "failed"
                outgoing.error = "接收方校验失败"
            self._save()
            return

        job = self.incoming.get(tid)
        if job is None:
            return
        payload = self._assemble_incoming(job)
        ok = payload is not None and hashlib.sha256(payload).hexdigest() == job.sha256
        if not ok:
            job.state = "failed"
            await self._send(sender, Message.server(MSG.TRANSFER_DONE, {
                "transfer_id": tid, "ok": False,
            }, dst=sender))
            return
        assert payload is not None
        target = self.inbox / safe_name(job.name)
        if target.exists():
            stem, suffix = target.stem, target.suffix
            i = 1
            while (self.inbox / f"{stem}-{i}{suffix}").exists():
                i += 1
            target = self.inbox / f"{stem}-{i}{suffix}"
        target.write_bytes(payload)
        job.state = "done"
        self.incoming.pop(tid, None)
        self._remember(Message.server(MSG.TRANSFER_DONE, {
            "transfer_id": tid, "ok": True, "name": job.name, "size": job.size,
            "from": sender, "file": target.name,
        }, seq=self.next_seq))
        self.next_seq += 1
        await self._send(sender, Message.server(MSG.TRANSFER_DONE, {
            "transfer_id": tid, "ok": True,
        }, dst=sender))
        await self._fanout(job, payload)
        self._save()

    async def _on_transfer_cancel(self, conn_id: str, msg: Message) -> None:
        sender = self._find_dev_by_conn(conn_id)
        if not sender:
            return
        tid = str(msg.data.get("transfer_id") or "")
        job = self.incoming.pop(tid, None)
        if job:
            import shutil
            shutil.rmtree(self._incoming_dir(tid), ignore_errors=True)
        for (out_tid, target), out_job in list(self.outgoing.items()):
            if out_tid == tid:
                out_job.state = "cancelled"
                self.outgoing.pop((out_tid, target), None)
                await self._send(target, Message.server(MSG.TRANSFER_CANCEL, {
                    "transfer_id": tid,
                }, dst=target))
        self._save()

    def _assemble_incoming(self, job: TransferJob) -> bytes | None:
        part = self._incoming_dir(job.transfer_id)
        chunks = []
        for i in range(job.total):
            file = part / f"chunk-{i}"
            if not file.exists():
                return None
            chunks.append(file.read_bytes())
        return b"".join(chunks)

    async def _fanout(self, job: TransferJob, payload: bytes) -> None:
        origin = job.origin or job.peer_id
        if job.dst == "*":
            targets = self._targets_snapshot(origin)
        else:
            targets = [job.dst] if job.dst in self.peers else []
        for target in targets:
            out = TransferJob(
                transfer_id=job.transfer_id, direction="down", peer_id=target,
                conversation="*" if job.dst == "*" else conversation_id(origin, target),
                name=job.name, mime=job.mime, size=job.size, sha256=job.sha256,
                chunk_size=job.chunk_size, total=job.total, state="queued",
                origin=origin, dst=job.dst,
            )
            self.outgoing[(job.transfer_id, target)] = out
            self._outgoing_file(out).write_bytes(payload)
            await self._send(target, Message(
                type=MSG.TRANSFER_OFFER, src=origin,
                dst="*" if job.dst == "*" else target,
                seq=self.next_seq,
                data={
                    "transfer_id": job.transfer_id, "dst": out.dst,
                    "name": job.name, "mime": job.mime, "size": job.size,
                    "sha256": job.sha256, "chunk_size": job.chunk_size, "total": job.total,
                },
            ))
            self.next_seq += 1

    async def _resume_for(self, client_id: str) -> None:
        for job in self.incoming.values():
            if job.peer_id == client_id and job.state != "done":
                await self._send(client_id, Message.server(MSG.TRANSFER_ACCEPT, {
                    "transfer_id": job.transfer_id, "have": sorted(job.have),
                }, dst=client_id))
        for (tid, target), job in self.outgoing.items():
            if target != client_id or job.state in ("done", "cancelled", "failed"):
                continue
            origin = job.origin or SERVER_ID
            await self._send(client_id, Message(
                type=MSG.TRANSFER_OFFER, src=origin,
                dst="*" if job.dst == "*" else client_id,
                seq=self.next_seq,
                data={
                    "transfer_id": tid, "dst": job.dst,
                    "name": job.name, "mime": job.mime, "size": job.size,
                    "sha256": job.sha256, "chunk_size": job.chunk_size, "total": job.total,
                },
            ))
            self.next_seq += 1

    async def _on_transfer_accept(self, conn_id: str, msg: Message) -> None:
        sender = self._find_dev_by_conn(conn_id)
        if not sender:
            return
        tid = str(msg.data.get("transfer_id") or "")
        job = self.outgoing.get((tid, sender))
        if job is None:
            return
        job.have = set(int(x) for x in msg.data.get("have", []))
        job.state = "sending"
        job.updated = int(time.time())
        self._spawn(self._run_outgoing(job))

    def _spawn(self, coro) -> None:
        task = asyncio.create_task(coro)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _run_outgoing(self, job: TransferJob) -> None:
        path = self._outgoing_file(job)
        if not path.exists():
            job.state = "failed"
            return
        data = path.read_bytes()
        target = job.peer_id
        try:
            for i in range(job.total):
                if job.state in ("cancelled", "failed", "done"):
                    return
                if i in job.have:
                    continue
                chunk = data[i * job.chunk_size:(i + 1) * job.chunk_size]
                await self._send(target, Message(
                    type=MSG.TRANSFER_CHUNK, src=SERVER_ID, dst=target,
                    data={
                        "transfer_id": job.transfer_id, "index": i,
                        "data": base64.b64encode(chunk).decode("ascii"),
                    },
                ))
                job.updated = int(time.time())
            await self._send(target, Message(
                type=MSG.TRANSFER_DONE, src=SERVER_ID, dst=target,
                data={"transfer_id": job.transfer_id},
            ))
        except Exception as exc:
            job.state = "paused"
            job.error = str(exc)
            self.log(f"投递作业暂停 {job.transfer_id} -> {target}: {exc}")

    # -------------------------------------------------------------- 控制台
    async def local_text(self, text: str, dst: str = "*") -> str:
        ok, err = validate_text(text)
        if not ok:
            raise ValueError(err)
        if dst != "*" and dst not in self.peers:
            raise ValueError("目标设备不在名册中：先让该设备连接一次")
        client_id = SERVER_ID
        seq = self.next_seq
        self.next_seq += 1
        msg = Message(type=MSG.TEXT, src=client_id, dst=dst, seq=seq, data={"text": text})
        self._remember(msg)
        targets = self._targets_snapshot(client_id) if dst == "*" else [dst]
        self.receipts[msg.id] = {"total": len(targets), "src": client_id,
                                 "targets": {t: "accepted" for t in targets}}
        for tid in targets:
            session = self.peers.get(tid)
            if session:
                session.queue.append(msg)
                if session.online:
                    await self._send(tid, msg)
        self._save()
        return msg.id

    async def redeliver(self, transfer_id: str) -> bool:
        """控制台重发：把该作业重新 offer 给目标（在线才发）。"""
        found = False
        for (tid, target), job in self.outgoing.items():
            if tid != transfer_id:
                continue
            found = True
            job.state = "queued"
            job.error = ""
            if self.transport.connected(target):
                await self._send(target, Message(
                    type=MSG.TRANSFER_OFFER, src=job.origin or SERVER_ID,
                    dst="*" if job.dst == "*" else target, seq=self.next_seq,
                    data={"transfer_id": tid, "dst": job.dst, "name": job.name,
                          "mime": job.mime, "size": job.size, "sha256": job.sha256,
                          "chunk_size": job.chunk_size, "total": job.total},
                ))
                self.next_seq += 1
        if found:
            self._save()
        return found

    def clear_history(self) -> int:
        """清空控制台消息历史与回执/待转发队列，返回清掉的消息条数。"""
        count = sum(len(v) for v in self.history.values())
        self.history.clear()
        self.receipts.clear()
        self.incoming.clear()
        self._save()
        return count

    def delete_transfer(self, transfer_id: str) -> bool:
        removed = False
        for key in [k for k in self.outgoing if k[0] == transfer_id]:
            job = self.outgoing.pop(key)
            try:
                self._outgoing_file(job).unlink(missing_ok=True)
            except OSError:
                pass
            removed = True
        if removed:
            self._save()
        return removed

    async def local_file(self, path: Path, dst: str = "*", name: str | None = None) -> str:
        path = Path(path)
        if dst == "*":
            targets = self._targets_snapshot(SERVER_ID)
            if not targets:
                raise ValueError("还没有设备连接过：先让手机/客户端连接一次，再发送文件")
        else:
            if dst not in self.peers:
                raise ValueError("目标设备不在名册中：先让该设备连接一次")
            targets = [dst]
        data = path.read_bytes()
        if len(data) > BLE_FILE_LIMIT:
            raise ValueError("文件超过 20MB")
        display = safe_name(name or path.name)
        tid = new_id("t")
        sha = hashlib.sha256(data).hexdigest()
        chunk = 225
        total = max(1, (len(data) + chunk - 1) // chunk)
        for target in targets:
            job = TransferJob(
                transfer_id=tid, direction="down", peer_id=target,
                conversation="*" if dst == "*" else conversation_id(SERVER_ID, target),
                name=display, mime="application/octet-stream",
                size=len(data), sha256=sha, chunk_size=chunk, total=total,
                state="queued", origin=SERVER_ID, dst=dst,
            )
            self.outgoing[(tid, target)] = job
            self._outgoing_file(job).write_bytes(data)
            await self._send(target, Message(
                type=MSG.TRANSFER_OFFER, src=SERVER_ID,
                dst="*" if dst == "*" else target, seq=self.next_seq,
                data={"transfer_id": tid, "dst": dst, "name": job.name,
                      "mime": job.mime, "size": job.size, "sha256": sha,
                      "chunk_size": chunk, "total": total},
            ))
            self.next_seq += 1
        self._save()
        return tid

    async def snapshot(self) -> dict[str, Any]:
        receiving = [{
            "blob_id": j.transfer_id, "name": j.name, "size": j.size,
            "got": len(j.have), "total": j.total, "src": j.origin, "state": j.state,
        } for j in self.incoming.values()]
        sending = [{
            "blob_id": j.transfer_id, "name": j.name, "size": j.size,
            "sent": len(j.have), "total": j.total, "state": j.state,
            "to": j.peer_id,
        } for j in self.outgoing.values()]
        clients = [{"id": p.peer.client_id, "name": p.peer.name, "mtu": 512}
                   for p in self.peers.values() if p.online]
        return {
            "server": {"server_id": self.server_id, "name": self.server_name,
                       "auth": self.auth_mode, "token": self.token if self.auth_mode == AUTH_TOKEN else ""},
            "peers": self._peer_list(),
            "clients": clients,
            "receiving": receiving,
            "sending": sending,
            "messages": self._recent_messages(),
            "conversations": list(self.history.keys()),
            "inbox": str(self.inbox),
            "outbox": str(self.outbox),
        }

    def _recent_messages(self, limit: int = 50) -> list[dict[str, Any]]:
        items: list[Message] = []
        for bucket in self.history.values():
            items.extend(bucket)
        items.sort(key=lambda m: m.seq)
        result: list[dict[str, Any]] = []
        for msg in items[-limit:]:
            if msg.type == MSG.TEXT:
                result.append({"ts": msg.ts, "src": msg.src, "type": "text",
                               "text": str(msg.data.get("text", ""))})
            elif msg.type == MSG.TRANSFER_DONE:
                d = msg.data
                result.append({"ts": msg.ts, "src": str(d.get("from") or msg.src),
                               "type": "file", "name": str(d.get("name", "")),
                               "size": int(d.get("size", 0)), "ok": bool(d.get("ok")),
                               "file": str(d.get("file", "")), "path": ""})
        return result
