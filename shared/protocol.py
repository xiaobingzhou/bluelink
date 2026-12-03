"""BlueLink 协议常量（v2，四方共用）。

权威定义见 docs/protocol.md。v2 与 v1 不兼容，不做双字段/兼容层：
身份、名册、投递游标、回执、传输作业、认证字段都在这一版定死。
"""

from __future__ import annotations

import hashlib
from uuid import UUID

PROTOCOL_VERSION = 2

# 服务端在协议中的固定身份（消息 src 用）
SERVER_ID = "center"

# GATT 三件套
SERVICE_UUID = UUID("7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f")
UPLINK_UUID = UUID("7d9f0002-3c4e-4b6a-9f2e-1a2b3c4d5e6f")
DOWNLINK_UUID = UUID("7d9f0003-3c4e-4b6a-9f2e-1a2b3c4d5e6f")

# 下行单包上限（Android GATT 栈限制）
DOWNLINK_CHUNK_LIMIT = 512
FRAME_HEADER_SIZE = 6

# ---- 发现（广播短名） ----
# 广播里放 BL-xxxx（7 字符），由 server_id 稳定派生；完整名字走扫描响应/hello_ack。
SHORT_NAME_PREFIX = "BL-"
SHORT_NAME_LENGTH = 7


def downlink_chunk_size(reported: int) -> int:
    return min(reported, DOWNLINK_CHUNK_LIMIT)


def short_name(seed: str) -> str:
    """把稳定身份（server_id）派生为 4 位十六进制短码，例如 BL-3F2A。"""
    digest = hashlib.sha256(str(seed).encode("utf-8")).hexdigest().upper()
    return f"{SHORT_NAME_PREFIX}{digest[:4]}"


def parse_short_name(data: bytes) -> str:
    """从广播/扫描响应的原始字节里找 BL-xxxx；找不到返回空串。"""
    text = bytes(data or b"").upper()
    prefix = SHORT_NAME_PREFIX.encode("ascii")
    for i in range(max(0, len(text) - SHORT_NAME_LENGTH + 1)):
        piece = text[i:i + SHORT_NAME_LENGTH]
        if piece.startswith(prefix):
            tail = piece[len(prefix):]
            if all(c in b"0123456789ABCDEF" for c in tail):
                return piece.decode("ascii")
    return ""


# ---- 消息类型 ----
# 身份
MSG_HELLO = "hello"
MSG_HELLO_ACK = "hello_ack"
MSG_PROFILE = "profile"
MSG_ROSTER = "roster"
MSG_BYE = "bye"
# 消息
MSG_TEXT = "text"
MSG_ACK = "ack"
MSG_RECEIPT = "receipt"
MSG_HISTORY = "history"
# 文件传输作业
MSG_TRANSFER_OFFER = "transfer_offer"
MSG_TRANSFER_ACCEPT = "transfer_accept"
MSG_TRANSFER_CHUNK = "transfer_chunk"
MSG_TRANSFER_ACK = "transfer_ack"
MSG_TRANSFER_DONE = "transfer_done"
MSG_TRANSFER_CANCEL = "transfer_cancel"
# 控制
MSG_HB = "hb"
MSG_ERROR = "error"

MSG = {
    "HELLO": MSG_HELLO, "HELLO_ACK": MSG_HELLO_ACK, "PROFILE": MSG_PROFILE,
    "ROSTER": MSG_ROSTER, "BYE": MSG_BYE,
    "TEXT": MSG_TEXT, "ACK": MSG_ACK, "RECEIPT": MSG_RECEIPT, "HISTORY": MSG_HISTORY,
    "TRANSFER_OFFER": MSG_TRANSFER_OFFER, "TRANSFER_ACCEPT": MSG_TRANSFER_ACCEPT,
    "TRANSFER_CHUNK": MSG_TRANSFER_CHUNK, "TRANSFER_ACK": MSG_TRANSFER_ACK,
    "TRANSFER_DONE": MSG_TRANSFER_DONE, "TRANSFER_CANCEL": MSG_TRANSFER_CANCEL,
    "HB": MSG_HB, "ERROR": MSG_ERROR,
}

# ---- 能力 ----
CAP_TEXT = "text"
CAP_FILE = "file"
CAP_PRESENCE = "presence"
CAP_RESUME = "resume"
CAP_AUTH = "auth"
ALL_CAPS = (CAP_TEXT, CAP_FILE, CAP_PRESENCE, CAP_RESUME, CAP_AUTH)
DEFAULT_CAPS = (CAP_TEXT, CAP_FILE, CAP_PRESENCE, CAP_RESUME, CAP_AUTH)

# ---- 认证模式 ----
AUTH_OPEN = "open"
AUTH_TOKEN = "token"
AUTH_OK = "ok"
AUTH_OPENED = "open"
AUTH_PAIR_REQUIRED = "pair_required"
AUTH_DENIED = "denied"

# ---- 上限与超时 ----
BLE_FILE_LIMIT = 20 * 1024 * 1024
TEXT_LIMIT = 256 * 1024
TEXT_QUEUE_LIMIT = 200
TEXT_QUEUE_TTL_SECONDS = 24 * 3600
HISTORY_LIMIT = 500
HISTORY_REPLAY_LIMIT = 50
ROSTER_LIMIT = 32

TRANSFER_CHUNK_MIN = 64
TRANSFER_CHUNK_MAX = 2048
TRANSFER_CHUNK_DEFAULT = 225           # 原始字节；base64 后约 300 字符
TRANSFER_TOTAL_LIMIT = 200 * 1024 * 1024
TRANSFER_TIMEOUT_SECONDS = 10 * 60
TRANSFER_EXPIRE_SECONDS = 24 * 3600

HEARTBEAT_SECONDS = 3
HEARTBEAT_TIMEOUT_SECONDS = 9

# ---- 错误码 ----
ERR_PROTOCOL_VERSION = 1001
ERR_BAD_MESSAGE = 1002
ERR_FRAME_TIMEOUT = 1003
ERR_SHA_MISMATCH = 1004
ERR_IDENTITY_CONFLICT = 2001
ERR_ROSTER_REJECTED = 2002
ERR_AUTH_REQUIRED = 2003
ERR_FILE_TOO_LARGE = 3001
ERR_STORAGE_FULL = 3002
ERR_TRANSFER_MISSING = 3003
ERR_TRANSFER_BAD_CHUNK = 3004
ERR_CAPABILITY = 4001
ERR_BLUETOOTH = 5001
ERR_PERIPHERAL_UNSUPPORTED = 5002
ERR_PERMISSION = 5003

ERR = {
    "PROTOCOL_VERSION": ERR_PROTOCOL_VERSION, "BAD_MESSAGE": ERR_BAD_MESSAGE,
    "FRAME_TIMEOUT": ERR_FRAME_TIMEOUT, "SHA_MISMATCH": ERR_SHA_MISMATCH,
    "IDENTITY_CONFLICT": ERR_IDENTITY_CONFLICT, "ROSTER_REJECTED": ERR_ROSTER_REJECTED,
    "AUTH_REQUIRED": ERR_AUTH_REQUIRED, "FILE_TOO_LARGE": ERR_FILE_TOO_LARGE,
    "STORAGE_FULL": ERR_STORAGE_FULL, "TRANSFER_MISSING": ERR_TRANSFER_MISSING,
    "TRANSFER_BAD_CHUNK": ERR_TRANSFER_BAD_CHUNK, "CAPABILITY": ERR_CAPABILITY,
    "BLUETOOTH": ERR_BLUETOOTH, "PERIPHERAL_UNSUPPORTED": ERR_PERIPHERAL_UNSUPPORTED,
    "PERMISSION": ERR_PERMISSION,
}

ERROR_ACTIONS = {
    ERR_PROTOCOL_VERSION: "请把服务端与客户端升级到同一版本",
    ERR_BAD_MESSAGE: "内部错误，请导出日志",
    ERR_FRAME_TIMEOUT: "请靠近设备后重试",
    ERR_SHA_MISMATCH: "文件校验失败，请重新发送",
    ERR_IDENTITY_CONFLICT: "请修改设备名或重置本地 client_id",
    ERR_ROSTER_REJECTED: "在线设备已达上限或被服务端拒绝",
    ERR_AUTH_REQUIRED: "请在服务端控制台查看配对码",
    ERR_FILE_TOO_LARGE: "文件超过 20MB，请改用更小的文件",
    ERR_STORAGE_FULL: "请清理服务端 inbox/outbox 后重试",
    ERR_TRANSFER_MISSING: "传输作业不存在或已取消，请重新发起",
    ERR_TRANSFER_BAD_CHUNK: "分片索引非法，请重新发送",
    ERR_CAPABILITY: "对端不支持该能力，请升级",
    ERR_BLUETOOTH: "请打开系统蓝牙",
    ERR_PERIPHERAL_UNSUPPORTED: "适配器不支持 BLE 外设广播，请换适配器或换机器",
    ERR_PERMISSION: "需要 root 或 plugdev/CAP_NET_ADMIN 权限",
}

# SPP（暂不实现，保留常量）
SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"
SPP_THRESHOLD = BLE_FILE_LIMIT
