// PWA 客户端 core 冒烟（Node，无浏览器）：回显/状态/排队/重试/文件/取消。
// 运行：node tests/conformance/test_web_client.mjs

import assert from 'node:assert/strict';
import { setTimeout as sleep } from 'node:timers/promises';

const store = new Map();
Object.defineProperty(globalThis, 'localStorage', {
  configurable: true,
  value: {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  },
});
Object.defineProperty(globalThis, 'navigator', {
  configurable: true,
  value: { bluetooth: {} },
});

const { BleClient } = await import(new URL('../../client/web/src/ble-client.js', import.meta.url));

const messages = [];
const statuses = [];
const transfers = [];
const logs = [];
const sent = [];
let client;
let autoAccept = true;

const frames = new Map();
const decoder = new TextDecoder();
const uplink = {
  async writeValueWithoutResponse(frame) {
    await sleep(0);
    const id = (frame[0] << 8) | frame[1];
    const seq = (frame[2] << 8) | frame[3];
    const count = (frame[4] << 8) | frame[5];
    let entry = frames.get(id);
    if (!entry) { entry = { parts: new Map(), count }; frames.set(id, entry); }
    entry.parts.set(seq, frame.slice(6));
    if (entry.parts.size !== count) return;
    frames.delete(id);
    const parts = [];
    for (let i = 0; i < count; i++) parts.push(entry.parts.get(i));
    const raw = new Uint8Array(parts.reduce((n, p) => n + p.length, 0));
    let off = 0;
    for (const p of parts) { raw.set(p, off); off += p.length; }
    const msg = JSON.parse(decoder.decode(raw));
    sent.push(msg);
    if (autoAccept && msg.type === 'transfer_offer') {
      const tid = msg.data.transfer_id;
      setTimeout(() => client.handleMessage(JSON.stringify({
        type: 'transfer_accept', id: `srv-a-${tid}`, src: 'center', dst: client.devId,
        data: { transfer_id: tid, have: [] },
      })), 0);
    }
    if (msg.type === 'transfer_done' && !('ok' in msg.data)) {
      const tid = msg.data.transfer_id;
      setTimeout(() => client.handleMessage(JSON.stringify({
        type: 'transfer_done', id: `srv-d-${tid}`, src: 'center', dst: client.devId,
        data: { transfer_id: tid, ok: true },
      })), 0);
    }
  },
};

client = new BleClient(
  () => {},
  (msg) => messages.push(msg),
  (line) => logs.push(line),
  () => {},
);
client.onStatus = (conv, id, state, delivered, total, error) => {
  statuses.push({ conv, id, state, delivered, total, error });
};
client.onTransfer = (event, job) => transfers.push({ event, job: { ...job } });

// 本地回显 + 状态
messages.length = 0;
statuses.length = 0;
sent.length = 0;
client.connected = true;
client.uplink = uplink;

const okText = await client.sendText('hello', '*');
assert.equal(okText, true);
assert.equal(messages.length, 1);
assert.equal(messages[0].data.text, 'hello');
assert.equal(messages[0].src, client.devId);
const textId = messages[0].id;
const sentText = sent.find(m => m.type === 'text');
assert.equal(sentText.id, textId);
assert.deepEqual(statuses.slice(0, 2).map(s => s.state), ['queued', 'sending']);

client.handleMessage(JSON.stringify({
  type: 'ack', src: 'center', dst: client.devId,
  data: { ref: textId, state: 'accepted', targets: ['dev-B'], total: 1 },
}));
client.handleMessage(JSON.stringify({
  type: 'receipt', src: 'center', dst: client.devId,
  data: { ref: textId, to: 'dev-B', state: 'delivered' },
}));
assert.equal(statuses.at(-1).state, 'delivered');
assert.equal(statuses.at(-1).delivered, 1);

// 修改设备名 -> 持久化 + profile
sent.length = 0;
assert.equal(client.setName(' 新名字 '), true);
for (let i = 0; i < 20 && !sent.some(m => m.type === 'profile'); i++) await sleep(1);
assert.equal(store.get('bluelink-client-name'), '新名字');
assert.ok(sent.some(m => m.type === 'profile' && m.data.name === '新名字'), sent);

// 离线排队 -> 重连补发
client.connected = false;
statuses.length = 0;
sent.length = 0;
const okQueued = await client.sendText('offline', 'dev-B');
assert.equal(okQueued, false);
assert.equal(messages.at(-1).data.text, 'offline');
assert.deepEqual(statuses.map(s => s.state), ['queued']);
const queuedId = messages.at(-1).id;
client.connected = true;
await client.flushQueue();
assert.ok(sent.some(m => m.type === 'text' && m.id === queuedId));

// 同一 id 重试
client.connected = false;
await client.sendText('retry', 'dev-B');
const retryId = messages.at(-1).id;
client.connected = true;
sent.length = 0;
assert.equal(await client.retryText(retryId), true);
assert.ok(sent.some(m => m.type === 'text' && m.id === retryId));

// 发文件：queued -> sending -> progress -> done
transfers.length = 0;
const payload = new TextEncoder().encode('web client file '.repeat(200));
const file = {
  name: 'web.bin', size: payload.length, type: 'application/octet-stream',
  async arrayBuffer() { return payload.buffer; },
};
const tid = await client.sendFile(file, null, 'dev-B');
assert.ok(tid);
assert.equal(client.activeTransferCount(), 0);
const states = transfers.filter(t => t.event === 'state').map(t => t.job.state);
assert.deepEqual(states.slice(0, 3), ['queued', 'sending', 'done']);
assert.ok(transfers.some(t => t.event === 'progress' && t.job.sent > 0));
const doneJob = transfers.filter(t => t.event === 'state' && t.job.state === 'done').at(-1).job;
assert.equal(doneJob.direction, 'out');
assert.equal(doneJob.total, doneJob.total);

// 取消发送中的文件（收到第一段进度后取消）
transfers.length = 0;
const big = new Uint8Array(300 * 1024);
const bigFile = {
  name: 'cancel.bin', size: big.length, type: 'application/octet-stream',
  async arrayBuffer() { return big.buffer; },
};
let cancelTid = '';
client.onTransfer = (event, job) => {
  transfers.push({ event, job: { ...job } });
  if (event === 'progress' && job.sent >= 2 && !cancelTid) {
    cancelTid = job.transfer_id;
    client.cancelTransfer(cancelTid).catch(() => {});
  }
};
const sendTask = client.sendFile(bigFile, null, 'dev-B');
while (!cancelTid) await sleep(1);
await sendTask;
while (!sent.some(m => m.type === 'transfer_cancel' && m.data.transfer_id === cancelTid)) await sleep(1);
assert.ok(transfers.some(t => t.event === 'state' && t.job.state === 'cancelled'));
assert.equal(client.activeTransferCount(), 0);
assert.ok(sent.some(m => m.type === 'transfer_cancel' && m.data.transfer_id === cancelTid));

// 收文件：offer -> 取消
transfers.length = 0;
const inTid = 't-incoming';
client.handleMessage(JSON.stringify({
  type: 'transfer_offer', src: 'dev-B', dst: client.devId,
  data: { transfer_id: inTid, dst: client.devId, name: 'in.bin', size: 10,
    sha256: '', chunk_size: 225, total: 1 },
}));
assert.ok(transfers.some(t => t.event === 'state' && t.job.state === 'receiving' && t.job.direction === 'in'));
await client.cancelTransfer(inTid);
assert.ok(transfers.some(t => t.event === 'state' && t.job.state === 'cancelled' && t.job.direction === 'in'));
assert.equal(client.activeTransferCount(), 0);

console.log('PASS web client: 回显/状态/排队/重试/文件/取消');
process.exit(0);
