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
    this.connecting = false;
    this.manualDisconnect = false;
    this.heartbeatTimer = null;
    this.lastHeartbeat = Date.now();

    // 下行重组
    this.downBuffer = new Map(); // msg_id -> {parts: Map, count, last}
    // 文件接收
    this.incoming = new Map(); // blob_id -> {name,size,sha256,count,parts: Map<index,b64>}
    // 下行去重（服务端广播给所有订阅者，包括发送者自己）
    this.seenIds = new Set();
    // 复用监听器引用，避免重连时重复注册导致消息重复处理
    this._notifyHandler = (e) => this.onNotify(e);
    this._dropHandler = () => this.onDrop();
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

  // 应用层过滤：广播合并（dst='*'）、定向隔离（dst=自己）、回环丢弃、按 id 去重
  accept(msg) {
    if (!msg || msg.src === this.devId) return false;
    if (msg.dst && msg.dst !== '*' && msg.dst !== this.devId) return false;
    const key = msg.id;
    if (key && this.seenIds.has(key)) return false;
    if (key) {
      this.seenIds.add(key);
      if (this.seenIds.size > 512) {
        this.seenIds = new Set(Array.from(this.seenIds).slice(-256));
      }
    }
    return true;
  }

  clearBuffers() {
    this.downBuffer.clear();
    this.incoming.clear();
  }

  pruneBuffers() {
    const now = Date.now();
    for (const [id, entry] of this.downBuffer) {
      if (now - (entry.last || now) > 10000) this.downBuffer.delete(id);
    }
    for (const [id, entry] of this.incoming) {
      if (now - (entry.last || now) > 10000) this.incoming.delete(id);
    }
  }

  // 把浏览器原始异常翻译成用户能看懂的话
  static friendly(e) {
    const m = (e && e.message) || String(e || '未知错误');
    if (e && e.name === 'NotFoundError') return '没有选择设备，已取消连接';
    if (e && e.name === 'SecurityError') return '需要 HTTPS 页面并点击按钮才能连接蓝牙';
    if (e && e.name === 'InvalidStateError') return '手机蓝牙未开启，请先打开蓝牙';
    if (/cancell?ed|chooser/i.test(m)) return '已取消选择设备';
    if (/NetworkError|GATT|connection|connect/i.test(m)) return '连接失败，请靠近电脑后再试';
    return m;
  }

  // 连接 + 服务发现整体重试：Windows BLE 外设首次连接常失败一次，重试即可
  async openGatt(attempts = 3) {
    let lastErr;
    for (let i = 0; i < attempts; i++) {
      try {
        const server = await this.device.gatt.connect();
        const svc = await server.getPrimaryService(SERVICE_UUID);
        const uplink = await svc.getCharacteristic(UPLINK_UUID);
        const downlink = await svc.getCharacteristic(DOWNLINK_UUID);
        return { server, uplink, downlink };
      } catch (e) {
        lastErr = e;
        if (i < attempts - 1) {
          this.log(`第 ${i + 1} 次连接失败，正在重试…`);
          try { this.device.gatt.disconnect(); } catch {}
          await new Promise(r => setTimeout(r, 500 * (i + 1)));
        }
      }
    }
    throw lastErr;
  }

  // ---- 连接 ----
  async connect() {
    if (!navigator.bluetooth || !navigator.bluetooth.requestDevice) {
      this.onState('unsupported');
      this.log('当前浏览器不支持蓝牙：请用 Android 版 Chrome 打开，iPhone 请用 Bluefy');
      return;
    }
    this.manualDisconnect = false;
    this.onState('connecting');
    this.connecting = true;
    try {
      // 已选过设备就直接重试，不再弹选择器；换中心电脑时刷新页面即可重新选择
      if (!this.device) {
        this.device = await navigator.bluetooth.requestDevice({
          filters: [{ services: [SERVICE_UUID] }],
          optionalServices: [SERVICE_UUID],
        });
        this.device.removeEventListener('gattserverdisconnected', this._dropHandler);
        this.device.addEventListener('gattserverdisconnected', this._dropHandler);
      }
      const { server, uplink, downlink } = await this.openGatt();
      this.server = server;
      this.uplink = uplink;
      this.downlink = downlink;
      // Chrome 订阅缓存 hack：先停再启，强制写 CCCD
      await this.downlink.stopNotifications().catch(() => {});
      await this.downlink.startNotifications();
      this.downlink.removeEventListener('characteristicvaluechanged', this._notifyHandler);
      this.downlink.addEventListener('characteristicvaluechanged', this._notifyHandler);
      this.connected = true;
      this.onState('connected');
      this.log('已连接到中心');
      this.sendHello();
      this.startHeartbeat();
    } catch (e) {
      this.onState('disconnected');
      this.log('连接失败: ' + BleClient.friendly(e));
    } finally {
      this.connecting = false;
    }
  }

  disconnect() {
    this.manualDisconnect = true;
    this.connected = false;
    this.clearBuffers();
    this.stopHeartbeat();
    this.onState('disconnected');
    this.log('已断开');
    try { this.device?.gatt?.disconnect(); } catch {}
  }

  onDrop() {
    if (this.manualDisconnect) { this.manualDisconnect = false; return; }
    if (!this.connected) return; // 连接/重试过程中主动 disconnect 不算掉线
    this.connected = false;
    this.clearBuffers();
    this.onState('disconnected');
    this.log('蓝牙断开');
    this.stopHeartbeat();
    setTimeout(() => this.reconnect(), 2000);
  }

  async reconnect() {
    if (!this.device || this.connected || this.connecting) return;
    this.connecting = true;
    try {
      const { server, uplink, downlink } = await this.openGatt();
      this.server = server;
      this.uplink = uplink;
      this.downlink = downlink;
      await this.downlink.stopNotifications().catch(() => {});
      await this.downlink.startNotifications();
      this.downlink.removeEventListener('characteristicvaluechanged', this._notifyHandler);
      this.downlink.addEventListener('characteristicvaluechanged', this._notifyHandler);
      this.clearBuffers();
      this.connected = true;
      this.onState('connected');
      this.log('已重连');
      this.sendHello(); // 重连也要握手，否则拿不到历史与 MTU 信息
      this.startHeartbeat();
    } catch (e) {
      this.log('重连失败，稍后重试: ' + BleClient.friendly(e));
      setTimeout(() => this.reconnect(), 3000);
    } finally {
      this.connecting = false;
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
      this.pruneBuffers();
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
      entry = { parts: new Map(), count: fragCount, last: Date.now() };
      this.downBuffer.set(msgId, entry);
    }
    entry.last = Date.now();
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
    // 收到任意下行都证明链路存活（不只 hb）
    this.lastHeartbeat = Date.now();
    if (msg.type === MSG.HB) return;
    if (msg.type === MSG.HELLO_ACK) { this.log('握手完成'); return; }
    if (msg.type === MSG.HISTORY) {
      const items = msg.data?.items || [];
      this.log(`收到历史 ${items.length} 条`);
      for (const item of items) {
        if (this.accept(item)) this.onMessage(item);
      }
      return;
    }
    if (!this.accept(msg)) return;
    if (msg.type === MSG.BLOB_BEGIN) {
      const d = msg.data || {};
      if (d.kind === 'file') {
        this.incoming.set(d.blob_id, {
          name: d.name, size: d.size, sha256: d.sha256,
          count: d.chunk_count, parts: new Map(), last: Date.now(),
        });
      }
      this.onMessage(msg);
      return;
    }
    if (msg.type === MSG.BLOB_PART) {
      const d = msg.data || {};
      const entry = this.incoming.get(d.blob_id);
      if (entry) {
        entry.last = Date.now();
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
      this.onFile({ name: entry.name, size: entry.size, bytes, ok, blobId });
    } catch (e) {
      this.log('文件重组失败: ' + e.message);
    }
  }

  // ---- 发送 ----
  async send(msg) {
    if (!this.connected || !this.uplink) return false;
    msg.v = PROTOCOL_VERSION;
    msg.src = this.devId;
    msg.dst = msg.dst || '*';
    msg.id = msg.id || ('m' + Date.now() + '-' + Math.random().toString(36).slice(2, 6));
    msg.ts = Date.now();
    const payload = enc.encode(JSON.stringify(msg));
    // Chrome/BlueZ 连接时都会协商 MTU（中心实测上报上限 512），
    // 240 字节帧之外留足余量；比 124 少一半写入次数。
    const size = 240;
    const count = Math.ceil(payload.length / size) || 1;
    try {
      for (let i = 0; i < count; i++) {
        if (!this.connected) return false;
        const part = payload.slice(i * size, (i + 1) * size);
        const frame = new Uint8Array(6 + part.length);
        frame[0] = (this.msgId >> 8) & 0xFF; frame[1] = this.msgId & 0xFF;
        frame[2] = (i >> 8) & 0xFF; frame[3] = i & 0xFF;
        frame[4] = (count >> 8) & 0xFF; frame[5] = count & 0xFF;
        frame.set(part, 6);
        try {
          // 逐帧 await：无响应写也是 Promise，不接住失败会静默丢消息
          await this.uplink.writeValueWithoutResponse(frame);
        } catch (e) {
          this.log('写入失败: ' + e.message);
          return false;
        }
      }
      return true;
    } finally {
      // 即使中途失败也要换 msgId，否则失败残片会和下一条消息串流
      this.msgId = (this.msgId + 1) & 0xFFFF;
      if (this.msgId === 0) this.msgId = 1;
    }
  }

  sendHello() {
    return this.send({ type: MSG.HELLO, data: { ver: PROTOCOL_VERSION, dev_id: this.devId, caps: ['text', 'file'] } });
  }

  sendText(text, dst = '*') {
    return this.send({ type: MSG.TEXT, dst, data: { text } });
  }

  // ---- 文件发送（BLE，≤20MB）----
  async sendFile(file, onProgress, dst = '*') {
    if (!this.connected) throw new Error('未连接中心');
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

    // 分片：每片 base64 后 ≤ 300 字符（单条消息约 2 帧，实测链路 MTU 足够）
    const chunk = 300;
    const parts = [];
    for (let i = 0; i < b64.length; i += chunk) parts.push(b64.slice(i, i + chunk));

    const blobId = 'f-' + Date.now() + '-' + Math.random().toString(36).slice(2, 6);
    if (!await this.send({
      type: MSG.BLOB_BEGIN,
      dst,
      data: {
        blob_id: blobId, kind: 'file', name: file.name, mime: file.type,
        size: file.size, chunk_count: parts.length, sha256,
      },
    })) throw new Error('连接已断开');
    for (let i = 0; i < parts.length; i++) {
      const ok = await this.send({ type: MSG.BLOB_PART, dst, data: { blob_id: blobId, index: i, data: parts[i] } });
      if (!ok) throw new Error('连接已断开');
      if (onProgress) onProgress(Math.round((i + 1) / parts.length * 100));
    }
    this.log(`文件 ${file.name} 已发出（${parts.length} 片）`);
    return blobId;
  }
}
