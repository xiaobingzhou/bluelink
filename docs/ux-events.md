# BlueLink UX 事件契约（v1）

PWA（JavaScript）与 Python view-model 共用这一份事件定义。任何一端新增/修改事件，
必须同步更新本文与两端 fixture 测试。

## 1. 原则

- UI 只订阅事件，不直接解析协议帧、不判断连接布尔、不自己推断送达。
- 所有事件幂等；重复投递不应产生重复 UI 项。
- 事件必须带 `schema_version`（当前 1）。

## 2. 连接状态

```text
event: session.state
data:  { state, server_id?, server_name?, error? }
state: idle | discovering | connecting | handshaking | online | reconnecting | offline | error
```

- `reconnecting` 必须带 `retry_in_ms`。
- `error` 带 `{ code, message, action }`，UI 渲染为可操作提示。

## 3. 名册

```text
event: roster.changed
data:  { peers: [ { client_id, name, role, online, since, caps } ] }
```

- 全量快照，UI 直接替换，不做增量合并。
- 目标选择器只认这个事件，不从消息历史推断。

## 4. 会话

```text
event: conversation.list
data:  { conversations: [ { id, kind: "public"|"direct", peer_id, name, unread } ] }
```

- `public` 只有一个，`id = "*"`。
- 私聊按 `peer_id` 一条。

## 5. 消息

```text
event: message.added
data:  { conversation_id, message: Message, history?: true }

event: message.status
data:  { conversation_id, id,
         state: queued|sending|accepted|delivered|failed|expired,
         delivered_count, total, error? }
```

- `message.added` 用于收到/回放/本地历史加载，UI 按 `(conversation_id, message.id)` 去重。
- `history: true` 表示历史回放；自己的旧消息显示「已发送」，不显示排队/重试。
- `message.status` 只更新已有消息的状态条，不新增消息。
- 广播：`total` = 收件人快照数；`delivered_count` 由逐目标 receipt 累加。

## 6. 传输作业

```text
event: transfer.progress
data:  { transfer_id, conversation_id, direction: out|in, peer_id,
         name, size, sent, total, percent }

event: transfer.state
data:  { transfer_id, conversation_id, direction: out|in, peer_id,
         name, size, total,
         state: queued|sending|paused|done|failed|cancelled|expired,
         error? }
```

- 进度事件允许节流（如每 1% 或每 200ms 一次）。
- `paused` 必须带原因（断线/等待对方）。
- `direction` 是站在本机视角：`out` = 我发出，`in` = 我接收。

## 7. 错误

```text
event: error.raised
data:  { code, message, action, ref? }
```

- `action` 是给用户看的下一步（"打开设置""重试""查看日志"），不是命令。

## 8. UI 规则

1. 未连接时发送：进入 `queued`，不显示"已发送"。
2. `accepted` = 服务端已收；`delivered` = 目标设备已收；不显示"已读"。
3. 广播消息显示 `已送达 x/y`；私聊显示单目标状态。
4. 文件必须显示进度、可取消；断线显示 `paused`，重连自动续传。
5. 关闭窗口时若有 `sending/queued` 作业，必须二次确认。
6. 设备名统一来自 `roster`；`client_id` 只在调试/冲突时显示短码。
7. 文本消息提供复制按钮；自己的消息显示「我 (设备名)」。
8. 文件卡片显示方向、进度和取消；完成后提供打开/下载入口。

## 9. Fixture

`tests/conformance/ux-events.json` 为两端共用的样例：
Python 用 pytest 逐条喂给 view-model；PWA 用 Node 读取同一文件断言 store 输出。
任何一端漂移，契约测试失败。
