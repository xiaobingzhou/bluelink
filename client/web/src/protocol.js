// BlueLink 协议常量（v2）：与 shared/protocol.py 保持一致。
// 权威来源：docs/protocol.md

export const PROTOCOL_VERSION = 2;

export const SERVICE_UUID = '7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f';
export const UPLINK_UUID = '7d9f0002-3c4e-4b6a-9f2e-1a2b3c4d5e6f';
export const DOWNLINK_UUID = '7d9f0003-3c4e-4b6a-9f2e-1a2b3c4d5e6f';

export const DOWNLINK_CHUNK_LIMIT = 512;
export const downlinkChunkSize = (reported) => Math.min(reported, DOWNLINK_CHUNK_LIMIT);

export const FRAME_HEADER_SIZE = 6;

export const MSG = {
  HELLO: 'hello', HELLO_ACK: 'hello_ack', PROFILE: 'profile',
  ROSTER: 'roster', BYE: 'bye',
  TEXT: 'text', ACK: 'ack', RECEIPT: 'receipt', HISTORY: 'history',
  TRANSFER_OFFER: 'transfer_offer', TRANSFER_ACCEPT: 'transfer_accept',
  TRANSFER_CHUNK: 'transfer_chunk', TRANSFER_ACK: 'transfer_ack',
  TRANSFER_DONE: 'transfer_done', TRANSFER_CANCEL: 'transfer_cancel',
  HB: 'hb', ERROR: 'error',
};

export const CAPS = ['text', 'file', 'presence', 'resume', 'auth'];

export const BLE_FILE_LIMIT = 20 * 1024 * 1024;
export const TRANSFER_CHUNK_DEFAULT = 225;
export const BLOB_TIMEOUT_MS = 10_000;
export const HEARTBEAT_MS = 3_000;
export const HEARTBEAT_TIMEOUT_MS = 9_000;

export const ERR = {
  PROTOCOL_VERSION: 1001, BAD_MESSAGE: 1002, FRAME_TIMEOUT: 1003, SHA_MISMATCH: 1004,
  IDENTITY_CONFLICT: 2001, ROSTER_REJECTED: 2002, AUTH_REQUIRED: 2003,
  FILE_TOO_LARGE: 3001, STORAGE_FULL: 3002, TRANSFER_MISSING: 3003, TRANSFER_BAD_CHUNK: 3004,
  CAPABILITY: 4001, BLUETOOTH: 5001, PERIPHERAL_UNSUPPORTED: 5002, PERMISSION: 5003,
};

export const SPP_UUID = '00001101-0000-1000-8000-00805f9b34fb';
