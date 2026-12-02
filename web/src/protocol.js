// BlueLink 协议常量：与 protocol/protocol.py 保持一致。
// 权威来源：docs/protocol.md

export const PROTOCOL_VERSION = 1;

export const SERVICE_UUID = '7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f';
export const UPLINK_UUID = '7d9f0002-3c4e-4b6a-9f2e-1a2b3c4d5e6f';
export const DOWNLINK_UUID = '7d9f0003-3c4e-4b6a-9f2e-1a2b3c4d5e6f';

// Android GATT 栈丢弃 >512 字节通知，必须夹紧。
export const DOWNLINK_CHUNK_LIMIT = 512;
export const downlinkChunkSize = (reported) => Math.min(reported, DOWNLINK_CHUNK_LIMIT);

export const FRAME_HEADER_SIZE = 6;

export const MSG = {
  HELLO: 'hello', HELLO_ACK: 'hello_ack', TEXT: 'text',
  BLOB_BEGIN: 'blob_begin', BLOB_PART: 'blob_part', BLOB_ACK: 'blob_ack', BLOB_DONE: 'blob_done',
  ACK: 'ack', HB: 'hb', NOTICE: 'notice', ERROR: 'error', HISTORY: 'history',
};

export const KIND = { TEXT: 'text', FILE: 'file' };

export const BLE_FILE_LIMIT = 20 * 1024 * 1024;
export const BLOB_TIMEOUT_MS = 10_000;
export const HEARTBEAT_MS = 3_000;
export const HEARTBEAT_TIMEOUT_MS = 9_000;

export const ERR = {
  PROTOCOL_VERSION: 1001, BAD_MESSAGE: 1002, FRAG_TIMEOUT: 1003, SHA_MISMATCH: 1004,
  DEVICE_ID_CONFLICT: 1005, TARGET_OFFLINE: 1006, BLUETOOTH: 1007, FILE_TOO_LARGE: 1008,
};

export const SPP_UUID = '00001101-0000-1000-8000-00805f9b34fb';
