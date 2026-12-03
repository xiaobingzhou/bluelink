"""BlueLink 帧编解码：6 字节头（msg_id + frag_seq + frag_count）+ 载荷。

上行重组按连接隔离——修正 BlueSend 全局单例多端串流 bug。
"""

import struct
import threading
import time

HEADER = struct.Struct(">HHH")  # msg_id, frag_seq, frag_count
HEADER_SIZE = HEADER.size  # 6


def encode(payload: bytes, msg_id: int, chunk_size: int) -> list[bytes]:
    """把一条消息切成若干帧，每帧 = 6 字节头 + 载荷片。"""
    count = (len(payload) + chunk_size - 1) // chunk_size or 1
    return [
        HEADER.pack(msg_id & 0xFFFF, i, count) + payload[i * chunk_size:(i + 1) * chunk_size]
        for i in range(count)
    ]


class FrameError(Exception):
    pass


class UplinkAssembler:
    """按连接隔离的上行重组器。

    submit(conn_id, payload_bytes)：一条完整消息就绪时回调。
    每个连接独立维护 msg_id 序列与在途分片，互不干扰。
    """

    def __init__(self, submit, timeout: float = 10.0):
        self._submit = submit
        self._timeout = timeout
        self._lock = threading.Lock()
        self._conns: dict[str, dict] = {}

    def reset_conn(self, conn_id: str):
        with self._lock:
            self._conns.pop(conn_id, None)

    def feed(self, conn_id: str, chunk: bytes):
        if len(chunk) < HEADER_SIZE:
            raise FrameError(f"帧太短: {len(chunk)}")
        msg_id, frag_seq, frag_count = HEADER.unpack_from(chunk)
        payload = chunk[HEADER_SIZE:]
        now = time.monotonic()
        with self._lock:
            state = self._conns.setdefault(conn_id, {"inflight": {}, "last": now})
            state["last"] = now
            entry = state["inflight"].get(msg_id)
            if entry is None:
                entry = [now, {}, frag_count]
                state["inflight"][msg_id] = entry
            entry[1][frag_seq] = payload
            if len(entry[1]) == frag_count:
                del state["inflight"][msg_id]
                data = b"".join(entry[1][i] for i in range(frag_count))
                self._submit(conn_id, data)

    def prune(self):
        now = time.monotonic()
        with self._lock:
            for state in self._conns.values():
                for mid in list(state["inflight"]):
                    if now - state["inflight"][mid][0] > self._timeout:
                        del state["inflight"][mid]
