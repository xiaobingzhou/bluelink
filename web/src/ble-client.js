// BlueLink 网页客户端：Web Bluetooth 连接中心，收发消息。
import {
  SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID,
  DOWNLINK_CHUNK_LIMIT, PROTOCOL_VERSION, MSG, HEARTBEAT_MS, HEARTBEAT_TIMEOUT_MS,
} from './protocol.js';

const enc = new TextEncoder();
const dec = new TextDecoder();

export class BleClient {
  constructor(onState, onMessage, onLog, onFile) {
    this.onState = onState || (() => {});
    this.onMessage = onMessage || (() => {});
    this.onLog = onLog || (() => {});
    this.onFile = onFile || (() => {});
    this.device = null;
    this.server = null;
    this.uplink = null;
    this.downlink = null;
    this.devId = this.loadDevId();
    this.msgId = 0;
    this.connected = false;
    this.heartbeatTimer = null;
    this.lastHeartbeat = Date.now();

    // 下行重组
    this.downBuffer = new Map(); // msg_id -> {parts: Map, count, last}
    // 文件接收
    this.incoming = new Map(); // blob_id -> {name,size,sha256,count,parts: Map<index,b64>}
  }

  loadDevId() {
    let id = localStorage.getItem('bluelink-dev-id');
    if (!id) {
      id = 'dev-' + Math.random().toString(36).slice(2, 10);
      localStorage.setItem('bluelink-dev-id', id);
    }
    return id;
  }

  log(msg) { this.onLog(msg); }

  // ---- 连接 ----
  async connect() {
    this.onState('connecting');
    try {
      this.device = await navigator.bluetooth.requestDevice({
        filters: [{ services: [SERVICE_UUID] }],
        optionalServices: [SERVICE_UUID],
      });
      this.device.addEventListener('gattserverdisconnected', () => this.onDrop());
      this.server = await this.device.gatt.connect();
      const svc = await this.server.getPrimaryService(SERVICE_UUID);
      this.uplink = await svc.getCharacteristic(UPLINK_UUID);
      this.downlink = await svc.getCharacteristic(DOWNLINK_UUID);
      // Chrome 订阅缓存 hack：先停再启，强制写 CCCD
      await this.downlink.stopNotifications().catch(() => {});
      await this.downlink.startNotifications();
      this.downlink.addEventListener('characteristicvaluechanged', (e) => this.onNotify(e));
      this.connected = true;
      this.onState('connected');
      this.log('已连接到中心');
      this.sendHello();
      this.startHeartbeat();
    } catch (e) {
      this.onState('disconnected');
      this.log('连接失败: ' + e.message);
    }
  }

  onDrop() {
    this.connected = false;
    this.onState('disconnected');
    this.log('蓝牙断开');
    this.stopHeartbeat();
    setTimeout(() => this.reconnect(), 2000);
  }

  async reconnect() {
    if (!this.device || this.connected) return;
    try {
      this.server = await this.device.gatt.connect();
      const svc = await this.server.getPrimaryService(SERVICE_UUID);
      this.uplink = await svc.getCharacteristic(UPLINK_UUID);
      this.downlink = await svc.getCharacteristic(DOWNLINK_UUID);
      await this.downlink.stopNotifications().catch(() => {});
      await this.downlink.startNotifications();
      this.downlink.addEventListener('characteristicvaluechanged', (e) => this.onNotify(e));
      this.connected = true;
      this.onState('connected');
      this.log('已重连');
      this.startHeartbeat();
    } catch (e) {
      this.log('重连失败，稍后重试: ' + e.message);
      setTimeout(() => this.reconnect(), 3000);
    }
  }

  startHeartbeat() {
    this.stopHeartbeat();
    this.lastHeartbeat = Date.now();
    this.heartbeatTimer = setInterval(() => {
      if (Date.now() - this.lastHeartbeat > HEARTBEAT_TIMEOUT_MS) {
        this.log('心跳超时，触发重连');
        this.stopHeartbeat();
        try { this.device?.gatt?.disconnect(); } catch {}
        return;
      }
      this.send({ type: MSG.HB, data: {} });
    }, HEARTBEAT_MS);
  }

  stopHeartbeat() {
    if (this.heartbeatTimer) clearInterval(this.heartbeatTimer);
    this.heartbeatTimer = null;
  }

  // ---- 帧 ----
  onNotify(event) {
    const buf = event.target.value.buffer;
    const bytes = new Uint8Array(buf);
    if (bytes.length < 6) return;
    const msgId = (bytes[0] << 8) | bytes[1];
    const fragSeq = (bytes[2] << 8) | bytes[3];
    const fragCount = (bytes[4] << 8) | bytes[5];
    const part = bytes.slice(6);
    let entry = this.downBuffer.get(msgId);
    if (!entry) {
      entry = { parts: new Map(), count: fragCount };
      this.downBuffer.set(msgId, entry);
    }
    entry.parts.set(fragSeq, part);
    if (entry.parts.size === fragCount) {
      this.downBuffer.delete(msgId);
      const total = entry.count;
      const chunks = [];
      for (let i = 0; i < total; i++) chunks.push(entry.parts.get(i));
      const raw = new Uint8Array(chunks.reduce((a, c) => a + c.length, 0));
      let off = 0;
      for (const c of chunks) { raw.set(c, off); off += c.length; }
      this.handleMessage(dec.decode(raw));
    }
  }

  handleMessage(raw) {
    let msg;
    try { msg = JSON.parse(raw); } catch { return; }
    if (msg.type === MSG.HB) { this.lastHeartbeat = Date.now(); return; }
    if (msg.type === MSG.HELLO_ACK) { this.log('握手完成'); return; }
    if (msg.type === MSG.HISTORY) {
      const items = msg.data?.items || [];
      this.log(`收到历史 ${items.length} 条`);
      for (const item of items) this.onMessage(item);
      return;
    }
    if (msg.type === MSG.BLOB_BEGIN) {
      const d = msg.data || {};
      if (d.kind === 'file') {
        this.incoming.set(d.blob_id, {
          name: d.name, size: d.size, sha256: d.sha256,
          count: d.chunk_count, parts: new Map(),
        });
      }
      this.onMessage(msg);
      return;
    }
    if (msg.type === MSG.BLOB_PART) {
      const d = msg.data || {};
      const entry = this.incoming.get(d.blob_id);
      if (entry) {
        entry.parts.set(d.index, d.data);
        this.onMessage({ type: 'blob_progress', data: { blob_id: d.blob_id, got: entry.parts.size, count: entry.count } });
        if (entry.parts.size === entry.count) {
          this.finishBlob(d.blob_id, entry);
          this.incoming.delete(d.blob_id);
        }
      }
      return; // 文件分片不逐片渲染
    }
    if (msg.type === MSG.BLOB_DONE) {
      this.onMessage(msg);
      return;
    }
    this.onMessage(msg);
  }

  async finishBlob(blobId, entry) {
    try {
      const b64 = Array.from({ length: entry.count }, (_, i) => entry.parts.get(i) || '').join('');
      const binary = atob(b64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      let ok = true;
      if (entry.sha256 && crypto.subtle) {
        const digest = await crypto.subtle.digest('SHA-256', bytes);
        const hex = Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
        ok = hex === entry.sha256;
      }
      this.log(`文件 ${entry.name} 接收${ok ? '完成，校验通过' : '完成，校验失败'}`);
      this.onFile({ name: entry.name, size: entry.size, bytes, ok });
    } catch (e) {
      this.log('文件重组失败: ' + e.message);
    }
  }

  // ---- 发送 ----
  send(msg) {
    if (!this.connected || !this.uplink) return;
    msg.v = PROTOCOL_VERSION;
    msg.src = this.devId;
    msg.dst = msg.dst || '*';
    msg.id = msg.id || ('m' + Date.now() + '-' + Math.random().toString(36).slice(2, 6));
    msg.ts = Date.now();
    const payload = enc.encode(JSON.stringify(msg));
    // Web Bluetooth 无 MTU 查询 API；124 字节是 ATT 默认 MTU(23)-3-6 之上的安全值，
    // 兼容未协商 MTU 的适配器。下行由服务端按客户端 MTU 分片，上行保守取值即可。
    const size = 124;
    const count = Math.ceil(payload.length / size) || 1;
    for (let i = 0; i < count; i++) {
      const part = payload.slice(i * size, (i + 1) * size);
      const frame = new Uint8Array(6 + part.length);
      frame[0] = (this.msgId >> 8) & 0xFF; frame[1] = this.msgId & 0xFF;
      frame[2] = (i >> 8) & 0xFF; frame[3] = i & 0xFF;
      frame[4] = (count >> 8) & 0xFF; frame[5] = count & 0xFF;
      frame.set(part, 6);
      try {
        this.uplink.writeValueWithoutResponse(frame);
      } catch (e) {
        this.log('写入失败: ' + e.message);
        return;
      }
    }
    this.msgId = (this.msgId + 1) & 0xFFFF;
    if (this.msgId === 0) this.msgId = 1;
  }

  sendHello() {
    this.send({ type: MSG.HELLO, data: { ver: PROTOCOL_VERSION, dev_id: this.devId, caps: ['text', 'file'] } });
  }

  sendText(text) {
    this.send({ type: MSG.TEXT, data: { text } });
  }

  // ---- 文件发送（BLE，≤20MB）----
  async sendFile(file, onProgress) {
    const LIMIT = 20 * 1024 * 1024;
    if (file.size > LIMIT) {
      this.log('文件超过 20MB，请用 App 走 SPP 通道');
      throw new Error('FILE_TOO_LARGE');
    }
    const buffer = await file.arrayBuffer();
    const bytes = new Uint8Array(buffer);
    // base64
    let binary = '';
    for (let i = 0; i < bytes.length; i += 8192) {
      binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
    }
    const b64 = btoa(binary);

    // SHA256
    let sha256 = '';
    if (crypto.subtle) {
      const digest = await crypto.subtle.digest('SHA-256', bytes);
      sha256 = Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
    }

    // 分片：每片 base64 后 ≤ 110 字节（保守，ATT 默认 MTU 可用）
    const chunk = 80;
    const parts = [];
    for (let i = 0; i < b64.length; i += chunk) parts.push(b64.slice(i, i + chunk));

    const blobId = 'f-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6);
    this.send({
      type: MSG.BLOB_BEGIN,
      data: {
        blob_id: blobId, kind: 'file', name: file.name, mime: file.type,
        size: file.size, chunk_count: parts.length, sha256,
      },
    });
    for (let i = 0; i < parts.length; i++) {
      this.send({ type: MSG.BLOB_PART, data: { blob_id: blobId, index: i, data: parts[i] } });
      if (onProgress) onProgress(Math.round((i + 1) / parts.length * 100));
      // 让出事件循环，避免一次性写爆 BLE 队列
      await new Promise(r => setTimeout(r, 5));
    }
    this.log(`文件 ${file.name} 已发出（${parts.length} 片）`);
    return blobId;
  }
}
