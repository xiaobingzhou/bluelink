"""BlueLink v2 统一数据模型（四端唯一的消息/名册/作业定义）。"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from protocol import (
    DEFAULT_CAPS,
    PROTOCOL_VERSION,
    SERVER_ID,
    TEXT_LIMIT,
    TRANSFER_CHUNK_MAX,
    TRANSFER_CHUNK_MIN,
)


def new_id(prefix: str = "m") -> str:
    return f"{prefix}-{uuid.uuid4().hex[:16]}"


def conversation_id(src: str, dst: str) -> str:
    """稳定会话 ID：广播为 '*'，定向为双方 client_id 排序后的 pair。"""
    if dst == "*":
        return "*"
    a, b = sorted((src, dst))
    return f"direct:{a}:{b}"


def peer_for(my_id: str, msg: "Message") -> str:
    """在一条消息里，从我的视角看对方是谁。"""
    if msg.dst == "*":
        return msg.src if msg.src != my_id else ""
    return msg.dst if msg.src == my_id else msg.src


@dataclass
class Message:
    type: str
    id: str = ""
    src: str = ""
    dst: str = "*"
    ts: int = 0
    seq: int = 0
    data: dict[str, Any] = field(default_factory=dict)
    v: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if not self.id:
            self.id = new_id()
        if not self.ts:
            self.ts = int(time.time() * 1000)
        if not self.dst:
            self.dst = "*"

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": self.v,
            "type": self.type,
            "id": self.id,
            "src": self.src,
            "dst": self.dst,
            "ts": self.ts,
            "seq": self.seq,
            "data": self.data,
        }

    def to_json(self) -> bytes:
        return json.dumps(
            self.to_dict(), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")

    @classmethod
    def from_dict(cls, obj: dict[str, Any]) -> "Message | None":
        if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
            return None
        data = obj.get("data")
        try:
            return cls(
                type=obj["type"],
                id=str(obj.get("id", "")),
                src=str(obj.get("src", "")),
                dst=str(obj.get("dst", "*") or "*"),
                ts=int(obj.get("ts", 0) or 0),
                seq=int(obj.get("seq", 0) or 0),
                data=data if isinstance(data, dict) else {},
                v=int(obj.get("v", PROTOCOL_VERSION)),
            )
        except (TypeError, ValueError):
            return None

    @classmethod
    def from_json(cls, raw: bytes | str) -> "Message | None":
        try:
            return cls.from_dict(json.loads(raw))
        except (ValueError, TypeError, UnicodeDecodeError):
            return None

    @classmethod
    def server(
        cls,
        msg_type: str,
        data: dict[str, Any],
        dst: str = "*",
        seq: int = 0,
        msg_id: str | None = None,
    ) -> "Message":
        return cls(
            type=msg_type,
            id=msg_id or new_id("s"),
            src=SERVER_ID,
            dst=dst,
            seq=seq,
            data=data,
        )

    @property
    def conversation(self) -> str:
        return conversation_id(self.src, self.dst)


@dataclass
class Peer:
    client_id: str
    name: str
    role: str = "client"
    online: bool = False
    since: int = 0
    caps: tuple[str, ...] = DEFAULT_CAPS

    def to_dict(self) -> dict[str, Any]:
        return {
            "client_id": self.client_id,
            "name": self.name,
            "role": self.role,
            "online": self.online,
            "since": self.since,
            "caps": list(self.caps),
        }

    @classmethod
    def from_dict(cls, obj: dict[str, Any]) -> "Peer | None":
        if not isinstance(obj, dict) or not obj.get("client_id"):
            return None
        return cls(
            client_id=str(obj["client_id"]),
            name=str(obj.get("name") or obj["client_id"]),
            role=str(obj.get("role", "client")),
            online=bool(obj.get("online")),
            since=int(obj.get("since", 0) or 0),
            caps=tuple(str(x) for x in obj.get("caps", DEFAULT_CAPS)),
        )


@dataclass
class Receipt:
    ref: str
    to: str
    state: str
    ts: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {"ref": self.ref, "to": self.to, "state": self.state, "ts": self.ts}


@dataclass
class TransferJob:
    transfer_id: str
    direction: str                 # "up" = 对方发给我 / "down" = 我发给对方
    peer_id: str                   # 本作业的接收方（down）或发送方（up）
    conversation: str
    name: str
    mime: str
    size: int
    sha256: str
    chunk_size: int
    total: int
    origin: str = ""               # 原始发送方（文件作者）
    dst: str = "*"                 # 原始目标："*" 或 client_id
    have: set[int] = field(default_factory=set)
    state: str = "queued"          # queued|sending|paused|done|failed|cancelled|expired
    error: str = ""
    created: int = 0
    updated: int = 0

    def __post_init__(self) -> None:
        now = int(time.time())
        if not self.created:
            self.created = now
        self.updated = now

    @property
    def missing(self) -> list[int]:
        return [i for i in range(self.total) if i not in self.have]

    @property
    def percent(self) -> int:
        return int(len(self.have) * 100 / self.total) if self.total else 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "transfer_id": self.transfer_id,
            "direction": self.direction,
            "peer_id": self.peer_id,
            "conversation": self.conversation,
            "origin": self.origin,
            "dst": self.dst,
            "name": self.name,
            "mime": self.mime,
            "size": self.size,
            "sha256": self.sha256,
            "chunk_size": self.chunk_size,
            "total": self.total,
            "have": sorted(self.have),
            "state": self.state,
            "error": self.error,
            "created": self.created,
            "updated": self.updated,
        }


@dataclass
class Conversation:
    id: str
    kind: str                      # "public" | "direct"
    peer_id: str = ""
    name: str = ""
    unread: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "peer_id": self.peer_id,
            "name": self.name,
            "unread": self.unread,
        }


def safe_name(name: str, fallback: str = "file.bin") -> str:
    """只保留文件名，拒绝路径穿越与空名。"""
    return Path(str(name)).name or fallback


def validate_text(text: Any) -> tuple[bool, str]:
    if not isinstance(text, str) or not text:
        return False, "文本为空"
    if len(text.encode("utf-8")) > TEXT_LIMIT:
        return False, "文本超过 256KB"
    return True, ""


def validate_transfer(data: dict[str, Any]) -> tuple[bool, str]:
    name = safe_name(str(data.get("name", "")))
    if not name:
        return False, "文件名为空"
    try:
        size = int(data.get("size", 0))
        total = int(data.get("total", 0))
        chunk = int(data.get("chunk_size", 0))
    except (TypeError, ValueError):
        return False, "传输参数不是整数"
    if size <= 0 or total <= 0:
        return False, "文件大小或分片数非法"
    if chunk < TRANSFER_CHUNK_MIN or chunk > TRANSFER_CHUNK_MAX:
        return False, "分片大小越界"
    if not str(data.get("sha256", "")):
        return False, "缺少 sha256"
    return True, ""
