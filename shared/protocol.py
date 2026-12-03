"""BlueLink 协议常量：与 client/web/src/protocol.js 保持一致。

四方（Win 中心 / Linux 中心 / 网页 PWA / Android App）共用这一份定义。
帧格式、消息类型、错误码的权威来源是 docs/protocol.md。
"""

from uuid import UUID

PROTOCOL_VERSION = 1

# 服务端在协议中的固定身份（消息 src/dst 用）
SERVER_ID = "center"

# GATT 三件套（复用 BlueSend，兼容其工具链）
SERVICE_UUID = UUID("7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f")
UPLINK_UUID = UUID("7d9f0002-3c4e-4b6a-9f2e-1a2b3c4d5e6f")
DOWNLINK_UUID = UUID("7d9f0003-3c4e-4b6a-9f2e-1a2b3c4d5e6f")

# 下行通知单包上限：Android GATT 栈静默丢弃 >512 字节的通知，Windows 报 MTU-3，
# 必须夹紧（BlueSend 踩过的坑）。
DOWNLINK_CHUNK_LIMIT = 512


def downlink_chunk_size(reported: int) -> int:
    return min(reported, DOWNLINK_CHUNK_LIMIT)


# 帧头：msg_id(2) + frag_seq(2) + frag_count(2) = 6 字节
FRAME_HEADER_SIZE = 6

# 消息类型
MSG_HELLO = "hello"
MSG_HELLO_ACK = "hello_ack"
MSG_TEXT = "text"
MSG_BLOB_BEGIN = "blob_begin"
MSG_BLOB_PART = "blob_part"
MSG_BLOB_ACK = "blob_ack"
MSG_BLOB_DONE = "blob_done"
MSG_ACK = "ack"
MSG_HB = "hb"
MSG_NOTICE = "notice"
MSG_ERROR = "error"
MSG_HISTORY = "history"  # 中心补发最近 N 条历史

# 历史保留条数
HISTORY_LIMIT = 10

# blob kind
KIND_TEXT = "text"
KIND_FILE = "file"

# 阈值与上限
BLE_FILE_LIMIT = 20 * 1024 * 1024  # 20 MB，超过走 SPP
BLOB_TIMEOUT_SECONDS = 10

# 心跳
HEARTBEAT_SECONDS = 3
HEARTBEAT_TIMEOUT_SECONDS = 9

# 消息类型字典（供 server 以 MSG.TEXT 方式引用）
MSG = {
    "HELLO": MSG_HELLO, "HELLO_ACK": MSG_HELLO_ACK, "TEXT": MSG_TEXT,
    "BLOB_BEGIN": MSG_BLOB_BEGIN, "BLOB_PART": MSG_BLOB_PART, "BLOB_ACK": MSG_BLOB_ACK,
    "BLOB_DONE": MSG_BLOB_DONE, "ACK": MSG_ACK, "HB": MSG_HB,
    "NOTICE": MSG_NOTICE, "ERROR": MSG_ERROR, "HISTORY": MSG_HISTORY,
}
KIND = {"TEXT": KIND_TEXT, "FILE": KIND_FILE}

# 错误码
ERR_PROTOCOL_VERSION = 1001
ERR_BAD_MESSAGE = 1002
ERR_FRAG_TIMEOUT = 1003
ERR_SHA_MISMATCH = 1004
ERR_DEVICE_ID_CONFLICT = 1005
ERR_TARGET_OFFLINE = 1006
ERR_BLUETOOTH = 1007
ERR_FILE_TOO_LARGE = 1008

ERR = {
    "PROTOCOL_VERSION": ERR_PROTOCOL_VERSION, "BAD_MESSAGE": ERR_BAD_MESSAGE,
    "FRAG_TIMEOUT": ERR_FRAG_TIMEOUT, "SHA_MISMATCH": ERR_SHA_MISMATCH,
    "DEVICE_ID_CONFLICT": ERR_DEVICE_ID_CONFLICT, "TARGET_OFFLINE": ERR_TARGET_OFFLINE,
    "BLUETOOTH": ERR_BLUETOOTH, "FILE_TOO_LARGE": ERR_FILE_TOO_LARGE,
}

# SPP
SPP_UUID = "00001101-0000-1000-8000-00805f9b34fb"  # 标准 Serial Port Profile
SPP_THRESHOLD = BLE_FILE_LIMIT
