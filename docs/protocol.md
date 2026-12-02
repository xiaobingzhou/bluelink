# BlueLink 协议 v1（冻结版）

四方共用：Win 中心 / Linux 中心 / 网页 PWA / Android App。

## GATT 角色

- 中心 = GATT 服务端（peripheral），广播，接收写入，发通知
- 客户端 = GATT 客户端（central），扫描连接，写上行，订阅通知

## UUID

| 角色 | UUID |
|---|---|
| Service | `7d9f0001-3c4e-4b6a-9f2e-1a2b3c4d5e6f` |
| UPLINK（客户端写，WRITE\|WRITE_NO_RESPONSE） | `7d9f0002-3c4e-4b6a-9f2e-1a2b3c4d5e6f` |
| DOWNLINK（中心通知，NOTIFY） | `7d9f0003-3c4e-4b6a-9f2e-1a2b3c4d5e6f` |

## 帧格式（6 字节头）

| 偏移 | 长度 | 字段 |
|---|---|---|
| 0 | 2 | msg_id 大端 uint16，每条连接独立递增，回绕跳过 0 |
| 2 | 2 | frag_seq 大端 uint16，从 0 递增 |
| 4 | 2 | frag_count 大端 uint16，本消息总片数 |
| 6 | N | payload（UTF-8 JSON 字节，或 blob 分片 base64） |

下行通知上限 512 字节（Android GATT 栈限制），载荷 `L = min(reported, 512) - 6`。

## 消息 JSON

```json
{"v":1,"type":"text","id":"uuid","src":"dev-xxxx","dst":"*","ts":1764400000000,"data":{}}
```

## 消息类型与 data

| type | data |
|---|---|
| hello | `{ver, dev_id, caps}` |
| hello_ack | `{ver, dev_id, up_mtu, down_mtu}` |
| text | `{text}` |
| blob_begin | `{blob_id, kind, name, mime, size, chunk_count, sha256}` |
| blob_part | `{blob_id, index, data}` (base64) |
| blob_ack | `{blob_id, missing:[...]}` |
| blob_done | `{blob_id, ok}` |
| ack | `{ref_id}` |
| hb | `{}` |
| notice | `{text}` |
| error | `{code, msg}` |

**心跳语义**：中心与客户端各自每 3 秒发一次 `hb`；客户端以「收到任意下行」作为存活依据，
连续 9 秒无下行即主动断开并重连。中心必须主动下发心跳，否则客户端会误判断链。

## 重组规则

- 上行按 `(连接ID, msg_id)` 隔离重组槽（修正 BlueSend 全局单例串流 bug）
- 收齐 frag_count 片后按 frag_seq 拼接；超时 10s 丢弃并回 error(1003)
- 每条连接独立 MTU，下行分片按客户端分别保存

## 错误码

1001 版本不兼容 / 1002 格式错误 / 1003 分片超时 / 1004 SHA 校验失败 /
1005 ID 冲突 / 1006 目标离线 / 1007 蓝牙不可用 / 1008 文件超 20MB

## 通道边界

- BLE：文本 + ≤20MB 文件（网页/PWA）
- SPP：>20MB 文件（原生 App），UUID `00001101-0000-1000-8000-00805f9b34fb`

## 转发

中心收到消息：dst=`*` 广播给除 src 外所有客户端；dst=具体 ID 定向；dst=`center` 本机处理。按 id 去重（缓存 256 条）。

## 中心 → 客户端的文件补发（outbox）

中心本机上传的文件先写入 `center/outbox/`，不要求设备在线，也不新增消息类型：

1. 设备 `hello` 后，中心回 `hello_ack`、历史，再按该 `dev_id` 取出未送达的 outbox 文件。
2. 对每个文件，中心用 `blob_begin` / `blob_part` / `blob_done` 定向发给该设备的 `conn_id`
   （`dst` 必须是连接 ID，不是 `dev_id`；服务端按 `conn_id` 过滤）。
3. 每次投递的 `id` 都带随机串（`ob-{blob_id}-{uuid}-...`），不能复用旧 id，
   否则会被中心 `Hub.broadcast` 和客户端 `seenIds` 去重丢弃。
4. 全部片写成功后，中心按 `dev_id` 记录“已送达”，同一设备重连不重复发送；
   断开或写入失败不记录，下次 `hello` 重试。
5. “已送达”只代表 BLE 写入成功，不代表手机已保存到文件系统；
   手机浏览器拦截自动下载时，可在 PWA 卡片上手动下载，或在控制台点「重发」。
6. outbox 不按时间过期；总量上限 200MB，控制台可删除单个文件。
