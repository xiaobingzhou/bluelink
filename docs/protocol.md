# BlueLink 协议 v2（权威）

四方共用：Windows Server / Linux Server / 网页 PWA / Windows GUI / Linux GUI。
v2 与 v1 **不兼容**，不做双字段、不做兼容层。

## 1. 角色与传输

- Server = GATT 服务端（peripheral），广播，接收写入，发送通知。
- Client = GATT 客户端（central），扫描连接，写上行，订阅下行。
- 数据只走蓝牙；Wi-Fi 仅用于加载 PWA/控制台页面。

### GATT

| 角色 | UUID |
|---|---|
| Service | `7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f` |
| UPLINK（客户端写） | `7d9f0002-3c4e-4b6a-9f2e-1a2b3c4d5e6f` |
| DOWNLINK（服务端通知） | `7d9f0003-3c4e-4b6a-9f2e-1a2b3c4d5e6f` |

### 帧

6 字节头：`msg_id(2) + frag_seq(2) + frag_count(2)`，大端；后接 payload。
下行单帧载荷上限 512 字节（Android GATT 栈限制）；上行建议 240 字节。

## 2. 信封

```json
{
  "v": 2,
  "type": "text",
  "id": "m-...",
  "src": "<client_id | server_id>",
  "dst": "* | <client_id> | server",
  "ts": 1764400000000,
  "seq": 0,
  "data": {}
}
```

- `id`：发送方生成，全局唯一；服务端按 `(conversation, src, id)` 去重。
- `seq`：服务端在投递时分配单调序号；上行填 0。
- `ts`：仅展示，不用于排序（设备时钟可能不准）。
- `v` 必须严格等于 2；不一致回 `error 1001` 并断开。

## 3. 身份、名册、认证

### 消息

```text
hello        { app_ver, client_id, name, caps, token?, resume: { transfers: [id...] } }
hello_ack    { server_id, server_name, app_ver, caps, up_mtu, down_mtu,
               auth: "ok"|"open"|"pair_required"|"denied" }
profile      { name }
roster       { peers: [ { client_id, name, role, online, since, caps } ] }
bye          {}
```

- `client_id`：安装实例稳定 UUID，存本地。
- `name`：默认 `<hostname>-<4位短码>`，可改；`profile` 修改后服务端广播 `roster`。
- `server_id`：服务端稳定 UUID，与蓝牙地址解耦。
- `roster` 为全量快照（幂等），连接/断开/改名时推送。
- 认证：`open` 或 `token`。`token` 模式由控制台显示配对码；客户端首次配对后保存。
  缺 token → `auth:"pair_required"`；错误 → `auth:"denied"` + `error 2003`。

### 会话模型

| 会话 | `dst` | 说明 |
|---|---|---|
| 公共频道 | `*` | 所有人可见；收件人 = 发送时刻名册快照 |
| 私聊线程 | `<client_id>` | 只有目标处理；每个 peer 一条 |

会话 ID：广播为 `*`；定向为 `direct:<min(a,b)>:<max(a,b)>`。
历史按会话分区；新设备加入不回放旧广播。

## 4. 文本、顺序、回执

```text
text     { text }
ack      { ref, state: "accepted", targets: [client_id...] }
receipt  { ref, to, state: "delivered"|"expired" }
history  { items: [ Message... ] }
```

生命周期：

```text
queued -> sending -> accepted -> delivered
                            \-> expired / failed
```

规则：

1. 服务端收到 `text`：校验长度（≤256KB）→ 去重 → 分配 `seq` → 写历史 → 回 `ack`。
2. 广播收件人 = 发送时刻名册快照（排除发送方）；定向必须目标存在。
3. 离线目标进入投递队列；重连时回放 `seq > last_delivered_seq`。
4. 客户端收到后回 `receipt(delivered)`；服务端更新游标并转发给发送方。
5. 重复 `receipt` 幂等；已过期的 ref 忽略。
6. 离线超过 TTL（默认 24h）→ `expired`，通知发送方。
7. `hello` 后服务端发送 `history`（最近 50 条/会话），客户端按 `(conversation, src, id)` 合并。

队列上限：每设备 200 条；溢出丢最旧并给发送方 `expired`。

## 5. 文件传输作业

```text
transfer_offer   { transfer_id, dst, name, mime, size, sha256, chunk_size, total }
transfer_accept  { transfer_id, have: [index...] }
transfer_chunk   { transfer_id, index, data }      # base64
transfer_ack     { transfer_id, missing: [index...] }
transfer_done    { transfer_id, ok? }              # 发送方完成时无 ok；接收方回带 ok
transfer_cancel  { transfer_id }
```

流程（存储转发）：

1. 发送方 `transfer_offer`，`dst` 为 `*` 或 client_id。
2. 接收方（服务端或客户端）回 `transfer_accept {have}`。
3. 发送方只发 `missing` 分片；接收方周期性 `transfer_ack {missing}`。
4. 发送方发完发 `transfer_done`；接收方校验 sha256 后回 `transfer_done {ok}`。
5. 服务端对 `dst='*'` 先完整落盘，再按目标逐个建下行作业；每目标独立续传。
6. 目标完成/失败通过 `receipt {ref: transfer_id, to, state}` 回给发送方。

规则：

- `transfer_id` 与 `sha256` 绑定；内容变了必须换新 id。
- 接收方 `.partial/<transfer_id>/` 保存分片与 `meta.json`；完成后校验并移入 inbox。
- 取消双向传播；取消后删除 `.partial`。
- 每客户端同时最多 1 个上行 + 1 个下行作业；其余排队。
- 单文件 ≤20MB；`chunk_size` 64–2048 字节。
- 10 分钟无进展 → `paused`；24h 未完成 → `expired`。
- 磁盘满 → `failed` + `error 3002`。
- 文件名只取 basename，拒绝路径穿越。

## 6. 心跳与错误

```text
hb     {}                                  # 双向，3s；9s 无下行判离线
error  { code, msg, ref, action? }
```

错误码：

| 码 | 含义 |
|---|---|
| 1001 | 协议版本不一致 |
| 1002 | 消息格式错误 |
| 1003 | 分片/重组超时 |
| 1004 | SHA 校验失败 |
| 2001 | 设备身份冲突 |
| 2002 | 名册拒绝/被踢 |
| 2003 | 认证失败/需要配对 |
| 3001 | 文件超过 20MB |
| 3002 | 队列/磁盘已满 |
| 3003 | 作业不存在/已取消 |
| 3004 | 分片索引非法 |
| 4001 | 能力不支持 |
| 5001 | 蓝牙不可用 |
| 5002 | 适配器不支持外设广播 |
| 5003 | 权限不足 |

每个错误必须带可操作的中文提示（`protocol.ERROR_ACTIONS`）。

## 7. 发现（广播）

Legacy advertising PDU 上限 31 字节：

- `Flags 3B + 128-bit Service UUID 18B = 21B`，只剩 10B。
- 短码由 `server_id` 稳定派生 4 位十六进制：`BL-xxxx`（7 字符）。
- Linux（BlueZ）：`LEAdvertisement1.LocalName = BL-xxxx`，手机/客户端蓝牙列表直接显示短名。
- Windows（WinRT `GattServiceProvider`）：广播名由系统蓝牙名称决定，**WinRT 不提供
  设置局部名的 API**；控制台同时显示电脑名与短名，用户按电脑名选择即可。
- 客户端使用 active scan（WinRT `ACTIVE`、BlueZ `StartDiscovery`），按 Service UUID
  与 `BL-` 前缀过滤；扫描不到时可手填 MAC。
- 完整服务端名字不塞进广播，连接后由 `hello_ack.server_name` 补全。

## 8. 服务端持久化

- 队列、游标、作业、位图、回执、历史均落盘，带 `schema_version`。
- 恢复顺序：PeerRegistry → DeliveryCursor → DeliveryQueue → TransferStore → ReceiptLedger → ConversationStore。
- 写入使用临时文件 + 原子替换。

## 9. 通道边界

- BLE：文本 + ≤20MB 文件。
- SPP：>20MB 文件（暂不实现）。
