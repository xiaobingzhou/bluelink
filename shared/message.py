"""BlueLink 消息模型（四端唯一的消息格式定义）。

所有服务端/客户端只通过本模块构造和解析消息，避免各端散落字典拼接导致
字段漂移。传输层只负责把 to_json() 的字节切成帧、以及把重组后的字节交给
from_json()。
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from typing import Any

from protocol import PROTOCOL_VERSION, SERVER_ID


@dataclass
class Message:
    """一条 BlueLink 协议消息。"""

    type: str
    id: str = ""
    src: str = ""
    dst: str = "*"
    ts: int = 0
    data: dict[str, Any] = field(default_factory=dict)
    v: int = PROTOCOL_VERSION

    def __post_init__(self) -> None:
        if not self.dst:
            self.dst = "*"
        if not self.ts:
            self.ts = int(time.time() * 1000)

    def to_dict(self) -> dict[str, Any]:
        return {
            "v": self.v,
            "type": self.type,
            "id": self.id,
            "src": self.src,
            "dst": self.dst,
            "ts": self.ts,
            "data": self.data,
        }

    def to_json(self) -> bytes:
        return json.dumps(
            self.to_dict(), ensure_ascii=False, separators=(",", ":")
        ).encode("utf-8")

    @classmethod
    def from_json(cls, raw: bytes | str) -> Message | None:
        try:
            obj = json.loads(raw)
        except (ValueError, TypeError, UnicodeDecodeError):
            return None
        if not isinstance(obj, dict) or not isinstance(obj.get("type"), str):
            return None
        data = obj.get("data")
        return cls(
            type=obj["type"],
            id=str(obj.get("id", "")),
            src=str(obj.get("src", "")),
            dst=str(obj.get("dst", "*") or "*"),
            ts=int(obj.get("ts", 0) or 0),
            data=data if isinstance(data, dict) else {},
            v=int(obj.get("v", PROTOCOL_VERSION)),
        )

    def is_for(self, dev_id: str) -> bool:
        """客户端过滤规则：广播或指定给自己，且不是自己的回环。"""
        return self.dst in ("*", dev_id) and self.src != dev_id

    @classmethod
    def server_message(
        cls,
        msg_type: str,
        msg_id: str,
        data: dict[str, Any],
        dst: str = "*",
    ) -> Message:
        return cls(
            type=msg_type,
            id=msg_id,
            src=SERVER_ID,
            dst=dst,
            data=data,
        )
