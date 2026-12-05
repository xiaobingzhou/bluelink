// BlueLink v2 网页客户端：Web Bluetooth 连接服务端，收发文本/文件。
import {
  SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID,
  PROTOCOL_VERSION, MSG, CAPS,
  HEARTBEAT_MS, HEARTBEAT_TIMEOUT_MS, TRANSFER_CHUNK_DEFAULT,
} from './protocol.js';

const enc = new TextEncoder();
const dec = new TextDecoder();

function convId(myId, src, dst) {
  if (dst === '*') return '*';
  const [a, b] = [src, dst].sort();
  return `direct:${a}:${b}`;
}

function newId(prefix) {
  return `${prefix}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 8)}`;
}

export class BleClient {
  constructor(onState, onMessage, onLog, onFile) {
    this.onState = onState || (() => {});
    this.onMessage = onMessage || (() => {});
    this.onLog = onLog || (() => {});
    this.onFile = onFile || (() => {});
    this.onRoster = () => {};
    this.onStatus = () => {};
    this.onTransfer = () => {};

    this.device = null;
    this.server = null;
    this.uplink = null;
    this.downlink = null;
    this.devId = this.load('bluelink-client-id', () => 'dev-' + Math.random().toString(36).slice(2, 10));
    this.name = this.load('bluelink-client-name', () => '浏览器-' + this.devId.slice(-4));
    this.token = localStorage.getItem('bluelink-token') || '';
    this.msgId = 0;
    this.connected = false;
    this.connecting = false;
    this.manualDisconnect = false;
    this.heartbeatTimer = null;
    this.lastDown = Date.now();

    this.downBuffer = new Map();
    this.seen = new Set();
    this.historySeen = new Set();
    this.outgoing = new Map();       // id -> {conv, delivered, total, message, state}
    this.sending = new Map();        // transfer_id -> job meta（我发出的文件）
    this.cancelled = new Set();      // transfer_id（已请求取消）
    this.incoming = new Map();       // transfer_id -> {meta, parts, last}
    this.acceptWaiters = new Map();  // transfer_id -> resolve(have)
    this.doneWaiters = new Map();    // transfer_id -> resolve(ok)
    this._notifyHandler = (e) => this.onNotify(e);
    this._dropHandler = () => this.onDrop();
  }

  load(key, make) {
    let v = localStorage.getItem(key);
    if (!v) { v = make(); localStorage.setItem(key, v); }
    return v;
  }

  log(msg) { this.onLog(msg); }

  static friendly(e) {
    const m = (e && e.message) || String(e || '未知错误');
    if (e && e.name === 'NotFoundError') return '没有选择设备，已取消连接';
    if (e && e.name === 'SecurityError') return '需要 HTTPS 页面并点击按钮才能连接蓝牙';
    if (e && e.name === 'InvalidStateError') return '手机蓝牙未开启，请先打开蓝牙';
    if (e && e.name === 'NotSupportedError') return '浏览器未启用蓝牙：点「蓝牙帮助」查看开启方法';
    if (e && e.name === 'NotAllowedError') return '蓝牙权限被拒绝：请允许浏览器使用「附近的设备」';
    if (/cancell?ed|chooser/i.test(m)) return '已取消选择设备';
    if (/NetworkError|GATT|connection|connect/i.test(m)) return '连接失败，请靠近服务端后再试';
    return m;
  }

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

  async connect() {
    if (!navigator.bluetooth || !navigator.bluetooth.requestDevice) {
      this.onState('unsupported');
      this.log('当前浏览器不支持蓝牙：请用 Android 版 Chrome，iPhone 请用 Bluefy');
      return;
    }
    this.manualDisconnect = false;
    this.onState('connecting');
    this.connecting = true;
    try {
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
      await this.downlink.stopNotifications().catch(() => {});
      await this.downlink.startNotifications();
      this.downlink.removeEventListener('characteristicvaluechanged', this._notifyHandler);
      this.downlink.addEventListener('characteristicvaluechanged', this._notifyHandler);
      this.connected = true;
      this.onState('connected');
      this.log('已连接到服务端');
      await this.sendHello();
      this.startHeartbeat();
      await this.flushQueue();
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
    this.downBuffer.clear();
    this.failIncoming('连接已断开');
    this.stopHeartbeat();
    this.onState('disconnected');
    this.log('已断开');
    try { this.device?.gatt?.disconnect(); } catch {}
  }

  failIncoming(reason) {
    for (const [tid, job] of this.incoming) {
      this.onTransfer('state', { transfer_id: tid, state: 'failed',
        conversation: job.conv, name: job.name, size: job.size, total: job.count,
        direction: 'in', peer_id: job.from, error: reason });
    }
    this.incoming.clear();
  }

  onDrop() {
    if (this.manualDisconnect) { this.manualDisconnect = false; return; }
    if (!this.connected) return;
    this.connected = false;
    this.downBuffer.clear();
    this.failIncoming('连接已断开');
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
      this.connected = true;
      this.onState('connected');
      this.log('已重连');
      await this.sendHello();
      this.startHeartbeat();
      await this.flushQueue();
    } catch (e) {
      this.log('重连失败，稍后重试: ' + BleClient.friendly(e));
      setTimeout(() => this.reconnect(), 3000);
    } finally {
      this.connecting = false;
    }
  }

  startHeartbeat() {
    this.stopHeartbeat();
    this.lastDown = Date.now();
    this.heartbeatTimer = setInterval(() => {
      if (Date.now() - this.lastDown > HEARTBEAT_TIMEOUT_MS) {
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
    const bytes = new Uint8Array(event.target.value.buffer);
    if (bytes.length < 6) return;
    const msgId = (bytes[0] << 8) | bytes[1];
    const seq = (bytes[2] << 8) | bytes[3];
    const count = (bytes[4] << 8) | bytes[5];
    let entry = this.downBuffer.get(msgId);
    if (!entry) {
      entry = { parts: new Map(), count, last: Date.now() };
      this.downBuffer.set(msgId, entry);
    }
    entry.last = Date.now();
    entry.parts.set(seq, bytes.slice(6));
    if (entry.parts.size === count) {
      this.downBuffer.delete(msgId);
      const chunks = [];
      for (let i = 0; i < count; i++) chunks.push(entry.parts.get(i));
      const total = chunks.reduce((a, c) => a + c.length, 0);
      const raw = new Uint8Array(total);
      let off = 0;
      for (const c of chunks) { raw.set(c, off); off += c.length; }
      this.handleMessage(dec.decode(raw));
    }
  }

  accept(msg) {
    if (!msg || msg.src === this.devId) return false;
    if (msg.dst && msg.dst !== '*' && msg.dst !== this.devId) return false;
    const key = `${convId(this.devId, msg.src, msg.dst)}:${msg.src}:${msg.id}`;
    if (this.seen.has(key)) return false;
    this.seen.add(key);
    if (this.seen.size > 1024) this.seen = new Set(Array.from(this.seen).slice(-512));
    return true;
  }

  handleMessage(raw) {
    let msg;
    try { msg = JSON.parse(raw); } catch { return; }
    this.lastDown = Date.now();
    if (msg.type === MSG.HB) return;
    if (msg.type === MSG.HELLO_ACK) {
      if (msg.data?.auth === 'pair_required' || msg.data?.auth === 'denied') {
        this.log('认证失败：请在服务端控制台查看配对码');
        this.onState('error');
      } else {
        this.log('握手完成');
        this.onState('connected');
      }
      return;
    }
    if (msg.type === MSG.ROSTER) {
      this.onRoster(msg.data?.peers || []);
      return;
    }
    if (msg.type === MSG.HISTORY) {
      for (const item of msg.data?.items || []) {
        const key = `${convId(this.devId, item.src, item.dst)}:${item.src}:${item.id}`;
        if (this.historySeen.has(key) || this.seen.has(key)) continue;
        this.historySeen.add(key);
        item.history = true;
        this.onMessage(item);
      }
      return;
    }
    if (msg.type === MSG.ACK) {
      const out = this.outgoing.get(msg.data?.ref);
      if (out) {
        out.total = msg.data.total || out.total;
        out.state = 'accepted';
        this.onStatus(out.conv, msg.data.ref, 'accepted', out.delivered, out.total, '');
      }
      return;
    }
    if (msg.type === MSG.RECEIPT) {
      const out = this.outgoing.get(msg.data?.ref);
      if (out) {
        const state = msg.data.state || 'delivered';
        if (state === 'delivered') out.delivered += 1;
        out.state = state === 'delivered'
          ? (out.delivered >= Math.max(out.total, 1) ? 'delivered' : 'accepted')
          : state;
        this.onStatus(out.conv, msg.data.ref, out.state, out.delivered, out.total, '');
      }
      return;
    }
    if (!this.accept(msg)) return;

    if (msg.type === MSG.TEXT) {
      this.onMessage(msg);
      this.send({ type: MSG.RECEIPT, dst: msg.src,
        data: { ref: msg.id, to: msg.src, state: 'delivered', seq: msg.seq } });
      return;
    }
    if (msg.type === MSG.TRANSFER_OFFER) { this.onOffer(msg); return; }
    if (msg.type === MSG.TRANSFER_CHUNK) { this.onChunk(msg); return; }
    if (msg.type === MSG.TRANSFER_ACCEPT) {
      const w = this.acceptWaiters.get(msg.data?.transfer_id);
      if (w) { this.acceptWaiters.delete(msg.data.transfer_id); w(msg.data.have || []); }
      return;
    }
    if (msg.type === MSG.TRANSFER_ACK) {
      const w = this.acceptWaiters.get(msg.data?.transfer_id);
      if (w) { this.acceptWaiters.delete(msg.data.transfer_id); w(null, msg.data.missing || []); }
      return;
    }
    if (msg.type === MSG.TRANSFER_DONE) {
      const d = msg.data || {};
      if ('ok' in d) {
        const w = this.doneWaiters.get(d.transfer_id);
        if (w) { this.doneWaiters.delete(d.transfer_id); w(!!d.ok); }
      } else {
        this.finishIncoming(d.transfer_id);
      }
      return;
    }
    if (msg.type === MSG.TRANSFER_CANCEL) {
      const tid = msg.data?.transfer_id;
      if (!tid) return;
      const inc = this.incoming.get(tid);
      if (inc) {
        this.incoming.delete(tid);
        this.onTransfer('state', { transfer_id: tid, state: 'cancelled',
          conversation: inc.conv, name: inc.name, size: inc.size, total: inc.count,
          direction: 'in', peer_id: inc.from });
      } else {
        this.cancelled.add(tid);
      }
      return;
    }
    if (msg.type === MSG.ERROR) {
      const action = msg.data?.action ? `（${msg.data.action}）` : '';
      this.log(`服务端错误 ${msg.data?.code}: ${msg.data?.msg}${action}`);
      return;
    }
    this.onMessage(msg);
  }

  // ---- 发送 ----
  async send(msg) {
    if (!this.connected || !this.uplink) return false;
    msg.v = PROTOCOL_VERSION;
    msg.src = this.devId;
    msg.dst = msg.dst || '*';
    msg.id = msg.id || newId('m');
    msg.ts = Date.now();
    if (msg.seq === undefined) msg.seq = 0;
    const payload = enc.encode(JSON.stringify(msg));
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
        await this.uplink.writeValueWithoutResponse(frame);
      }
      return true;
    } catch (e) {
      this.log('写入失败: ' + e.message);
      return false;
    } finally {
      this.msgId = (this.msgId + 1) & 0xFFFF;
      if (this.msgId === 0) this.msgId = 1;
    }
  }

  sendHello() {
    return this.send({ type: MSG.HELLO, data: {
      app_ver: '0.5.1', client_id: this.devId, name: this.name,
      caps: CAPS, token: this.token,
      resume: { transfers: Array.from(this.incoming.keys()) },
    } });
  }

  setName(name) {
    const clean = String(name || '').trim().replace(/[\\/:*?"<>|]/g, '').slice(0, 24);
    if (!clean) return false;
    this.name = clean;
    localStorage.setItem('bluelink-client-name', clean);
    if (this.connected) this.send({ type: MSG.PROFILE, data: { name: clean } });
    return true;
  }

  async sendText(text, dst = '*') {
    const id = newId('m');
    const conv = convId(this.devId, this.devId, dst);
    const msg = { type: MSG.TEXT, v: PROTOCOL_VERSION, id, src: this.devId, dst,
      ts: Date.now(), seq: 0, data: { text } };
    const out = { conv, delivered: 0, total: dst === '*' ? 0 : 1, message: msg, state: 'queued' };
    this.outgoing.set(id, out);
    // 本地回显：UI 用同一个 id 显示自己的消息，后续状态按 id 更新。
    this.onMessage(msg);
    this.onStatus(conv, id, 'queued', 0, out.total, '');
    if (!this.connected) return false;
    return this._sendQueued(id, out);
  }

  async _sendQueued(id, out) {
    out.state = 'sending';
    this.onStatus(out.conv, id, 'sending', out.delivered, out.total, '');
    const ok = await this.send(out.message);
    if (!ok) {
      out.state = 'queued';
      this.onStatus(out.conv, id, 'queued', out.delivered, out.total, '未连接');
      return false;
    }
    return true;
  }

  async retryText(id) {
    const out = this.outgoing.get(id);
    if (!out) return false;
    out.delivered = 0;
    out.state = 'queued';
    this.onStatus(out.conv, id, 'queued', 0, out.total, '');
    if (!this.connected) return false;
    return this._sendQueued(id, out);
  }

  async flushQueue() {
    for (const [id, out] of this.outgoing) {
      if (out.state !== 'queued') continue;
      if (!await this._sendQueued(id, out)) break;
    }
  }

  async sendFile(file, onProgress, dst = '*') {
    if (!this.connected) throw new Error('未连接服务端');
    if (file.size > 20 * 1024 * 1024) throw new Error('文件超过 20MB');
    const tid = newId('t');
    const conv = dst === '*' ? '*' : convId(this.devId, this.devId, dst);
    const meta = {
      transfer_id: tid, conversation: conv, name: file.name, size: file.size,
      total: 0, direction: 'out', peer_id: dst, state: 'queued', error: '',
    };
    this.sending.set(tid, meta);
    this.onTransfer('state', { ...meta });
    try {
      const buffer = await file.arrayBuffer();
      const bytes = new Uint8Array(buffer);
      let binary = '';
      for (let i = 0; i < bytes.length; i += 8192) {
        binary += String.fromCharCode(...bytes.subarray(i, i + 8192));
      }
      const b64 = btoa(binary);
      let sha256 = '';
      if (crypto.subtle) {
        const digest = await crypto.subtle.digest('SHA-256', bytes);
        sha256 = Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
      }
      const chunk = TRANSFER_CHUNK_DEFAULT;
      const chunkB64 = Math.ceil(chunk * 4 / 3);
      const parts = [];
      for (let i = 0; i < b64.length; i += chunkB64) parts.push(b64.slice(i, i + chunkB64));
      meta.total = parts.length;
      if (this.cancelled.has(tid)) { this.markCancelled(tid); return tid; }
      const accepted = new Promise(resolve => this.acceptWaiters.set(tid, resolve));
      if (!await this.send({ type: MSG.TRANSFER_OFFER, dst, data: {
        transfer_id: tid, dst, name: file.name, mime: file.type || 'application/octet-stream',
        size: file.size, sha256, chunk_size: chunk, total: parts.length,
      } })) throw new Error('连接已断开');
      if (this.cancelled.has(tid)) {
        await this.send({ type: MSG.TRANSFER_CANCEL, dst, data: { transfer_id: tid } });
        this.markCancelled(tid);
        return tid;
      }
      let have = [];
      try { have = await Promise.race([accepted, new Promise(r => setTimeout(() => r([]), 10000))]) || []; }
      catch { have = []; }
      this.acceptWaiters.delete(tid);
      if (this.cancelled.has(tid)) { this.markCancelled(tid); return tid; }
      const skip = new Set(Array.isArray(have) ? have : []);
      meta.state = 'sending';
      this.onTransfer('state', { ...meta });
      for (let i = 0; i < parts.length; i++) {
        if (this.cancelled.has(tid)) { this.markCancelled(tid); return tid; }
        if (skip.has(i)) continue;
        const ok = await this.send({ type: MSG.TRANSFER_CHUNK, dst, data: {
          transfer_id: tid, index: i, data: parts[i],
        } });
        if (!ok) throw new Error('连接已断开');
        if (onProgress) onProgress(Math.round((i + 1) / parts.length * 100));
        this.onTransfer('progress', { transfer_id: tid, sent: i + 1, total: parts.length, conversation: conv });
      }
      if (this.cancelled.has(tid)) { this.markCancelled(tid); return tid; }
      const done = new Promise(resolve => this.doneWaiters.set(tid, resolve));
      await this.send({ type: MSG.TRANSFER_DONE, dst, data: { transfer_id: tid } });
      let ok = false;
      try { ok = await Promise.race([done, new Promise(r => setTimeout(() => r(false), 120000))]); }
      catch { ok = false; }
      this.doneWaiters.delete(tid);
      if (this.cancelled.has(tid)) { this.markCancelled(tid); return tid; }
      meta.state = ok ? 'done' : 'failed';
      meta.error = ok ? '' : '接收方未确认';
      this.sending.delete(tid);
      this.onTransfer('state', { ...meta });
      if (!ok) throw new Error(meta.error);
      return tid;
    } catch (e) {
      if (this.cancelled.has(tid)) { this.markCancelled(tid); return tid; }
      const job = this.sending.get(tid);
      if (job) {
        job.state = 'failed';
        job.error = e.message || String(e);
        this.sending.delete(tid);
        this.onTransfer('state', { ...job });
      }
      throw e;
    }
  }

  markCancelled(tid) {
    const job = this.sending.get(tid);
    this.cancelled.delete(tid);
    if (!job) return;
    job.state = 'cancelled';
    job.error = '';
    this.sending.delete(tid);
    this.onTransfer('state', { ...job });
  }

  async cancelTransfer(tid) {
    const job = this.sending.get(tid);
    if (job) {
      if (['done', 'cancelled', 'failed'].includes(job.state)) return false;
      this.cancelled.add(tid);
      const accept = this.acceptWaiters.get(tid);
      if (accept) { this.acceptWaiters.delete(tid); accept([]); }
      const done = this.doneWaiters.get(tid);
      if (done) { this.doneWaiters.delete(tid); done(false); }
      job.state = 'cancelled';
      job.error = '';
      this.sending.delete(tid);
      this.onTransfer('state', { ...job });
      await this.send({ type: MSG.TRANSFER_CANCEL, dst: job.peer_id, data: { transfer_id: tid } });
      return true;
    }
    const inc = this.incoming.get(tid);
    if (inc) {
      this.incoming.delete(tid);
      this.onTransfer('state', { transfer_id: tid, state: 'cancelled',
        conversation: inc.conv, name: inc.name, size: inc.size, total: inc.count,
        direction: 'in', peer_id: inc.from });
      await this.send({ type: MSG.TRANSFER_CANCEL, dst: inc.from, data: { transfer_id: tid } });
      return true;
    }
    return false;
  }

  activeTransferCount() {
    return this.sending.size + this.incoming.size;
  }

  // ---- 接收 ----
  onOffer(msg) {
    const d = msg.data || {};
    const tid = d.transfer_id;
    if (!tid) return;
    const conv = msg.dst === '*' ? '*' : convId(this.devId, msg.src, msg.dst);
    this.incoming.set(tid, {
      name: d.name || 'file.bin', size: d.size || 0, sha256: d.sha256 || '',
      count: d.total || 0, parts: new Map(), from: msg.src, conv, last: Date.now(),
    });
    this.onTransfer('state', { transfer_id: tid, state: 'receiving', conversation: conv,
      name: d.name, size: d.size || 0, total: d.total || 0,
      direction: 'in', peer_id: msg.src });
    this.send({ type: MSG.TRANSFER_ACCEPT, dst: msg.src, data: { transfer_id: tid, have: [] } });
  }

  onChunk(msg) {
    const d = msg.data || {};
    const entry = this.incoming.get(d.transfer_id);
    if (!entry) return;
    entry.parts.set(d.index, d.data);
    entry.last = Date.now();
    this.onTransfer('progress', {
      transfer_id: d.transfer_id, sent: entry.parts.size, total: entry.count,
      conversation: entry.conv, direction: 'in',
    });
    if (entry.parts.size === entry.count) this.finishIncoming(d.transfer_id);
  }

  async finishIncoming(tid) {
    const entry = this.incoming.get(tid);
    if (!entry) return;
    try {
      const b64 = Array.from({ length: entry.count }, (_, i) => entry.parts.get(i) || '').join('');
      const binary = atob(b64);
      const bytes = new Uint8Array(binary.length);
      for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
      let ok = !entry.sha256;
      if (entry.sha256 && crypto.subtle) {
        const digest = await crypto.subtle.digest('SHA-256', bytes);
        const hex = Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
        ok = hex === entry.sha256;
      }
      this.incoming.delete(tid);
      this.onTransfer('state', { transfer_id: tid, state: ok ? 'done' : 'failed',
        conversation: entry.conv, name: entry.name, size: entry.size, total: entry.count,
        direction: 'in', peer_id: entry.from, error: ok ? '' : '校验失败' });
      if (ok) this.onFile({ name: entry.name, size: entry.size, bytes, ok, blobId: tid });
      await this.send({ type: MSG.TRANSFER_DONE, dst: entry.from, data: { transfer_id: tid, ok } });
    } catch (e) {
      this.log('文件重组失败: ' + e.message);
    }
  }
}
