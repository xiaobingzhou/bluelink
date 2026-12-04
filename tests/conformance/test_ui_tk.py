"""tkinter 界面冒烟（假 core，无蓝牙）。

验证：消息气泡与状态、失败重试、名册下拉、文件进度/取消/完成、
收到文件后的「打开」入口、* 收件人显示。需要图形环境；无显示时跳过。
"""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
import threading
import time
import tkinter as tk
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "shared"))
sys.path.insert(0, str(REPO / "client"))

import ui_tk  # noqa: E402


class FakeTransport:
    def __init__(self) -> None:
        self.connected = True


class FakeCore:
    def __init__(self) -> None:
        self.transport = FakeTransport()
        self.texts: list[tuple[str, str]] = []
        self.retried: list[str] = []
        self.cancelled: list[str] = []
        self.names: list[str] = []
        self.stopped = False

    async def send_text(self, text: str, dst: str) -> bool:
        self.texts.append((text, dst))
        return True

    async def retry_text(self, msg_id: str) -> bool:
        self.retried.append(msg_id)
        return True

    async def cancel_transfer(self, transfer_id: str) -> bool:
        self.cancelled.append(transfer_id)
        return True

    async def set_name(self, name: str) -> bool:
        self.names.append(name)
        return True

    def active_transfer_count(self) -> int:
        return 0

    async def stop(self) -> None:
        self.stopped = True
        self.transport.connected = False


def pump(app: ui_tk.App, root: tk.Tk) -> None:
    app.pump()
    root.update()


def wait_until(app: ui_tk.App, root: tk.Tk, cond, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        pump(app, root)
        if cond():
            return
        time.sleep(0.01)
    raise AssertionError("等待界面状态超时")


def main() -> None:
    try:
        root = tk.Tk()
    except tk.TclError as exc:
        print(f"SKIP ui_tk: 无图形环境（{exc}）")
        return
    root.withdraw()

    loop = asyncio.new_event_loop()
    thread = threading.Thread(
        target=lambda: (asyncio.set_event_loop(loop), loop.run_forever()),
        daemon=True)
    thread.start()

    with tempfile.TemporaryDirectory() as td:
        inbox = Path(td) / "inbox"
        config = {
            "dev_id": "dev-A", "name": "电脑A", "target": "AA:BB:CC:DD:EE:FF",
            "inbox": str(inbox), "servers": [], "token": "",
        }
        app = ui_tk.App(root, config, config_path=Path(td) / "config.json")
        app.loop = loop
        core = FakeCore()
        app.core = core
        app._set_state("online")

        # 自己的文本：本地回显 + 状态流转 + 失败后可重试
        mid = "m-own"
        app.emit("message", {"type": "text", "id": mid, "src": "dev-A",
                             "dst": "dev-B", "ts": int(time.time() * 1000),
                             "data": {"text": "你好"}})
        app.emit("status", {"id": mid, "conversation": "x", "state": "queued",
                            "delivered": 0, "total": 1, "error": ""})
        pump(app, root)
        row = app.msg_rows[mid]
        assert row["status"].cget("text") == "排队中", row["status"].cget("text")
        meta_label = row["row"].winfo_children()[0]
        assert "我 (电脑A)" in meta_label.cget("text"), meta_label.cget("text")

        app.emit("status", {"id": mid, "conversation": "x", "state": "sending",
                            "delivered": 0, "total": 1, "error": ""})
        pump(app, root)
        assert row["status"].cget("text") == "发送中…"

        app.emit("status", {"id": mid, "conversation": "x", "state": "delivered",
                            "delivered": 1, "total": 1, "error": ""})
        pump(app, root)
        assert row["status"].cget("text") == "已送达 1/1", row["status"].cget("text")

        # 复制按钮
        copy_btn = next(w for w in row["footer"].winfo_children()
                        if isinstance(w, tk.Button) and w.cget("text") == "复制")
        copy_btn.invoke()
        pump(app, root)
        assert root.clipboard_get() == "你好"

        # 修改设备名：配置、界面、core 同步
        old_ask = ui_tk.simpledialog.askstring
        ui_tk.simpledialog.askstring = lambda *a, **k: " 新电脑 "
        try:
            app.rename_device()
        finally:
            ui_tk.simpledialog.askstring = old_ask
        wait_until(app, root, lambda: bool(core.names))
        assert core.names[-1] == "新电脑", core.names
        assert app.config["name"] == "新电脑"
        assert "新电脑" in app.name_label.cget("text")
        assert "我 (新电脑)" in row["meta"].cget("text"), row["meta"].cget("text")
        saved = json.loads((Path(td) / "config.json").read_text(encoding="utf-8"))
        assert saved["name"] == "新电脑", saved

        app.emit("status", {"id": mid, "conversation": "x", "state": "failed",
                            "delivered": 0, "total": 1, "error": "超时"})
        pump(app, root)
        assert "失败" in row["status"].cget("text")
        assert row["retry"].winfo_manager() == "pack", "失败消息应显示重试按钮"

        app.retry_text(mid)
        wait_until(app, root, lambda: mid in core.retried)

        # 收到的文本
        app.emit("message", {"type": "text", "id": "m-in", "src": "dev-B",
                             "dst": "dev-A", "ts": int(time.time() * 1000),
                             "data": {"text": "收到"}})
        pump(app, root)
        assert "m-in" in app.msg_rows

        # 历史回放：自己的旧消息不显示「排队中」，也没有重试按钮
        app.emit("message", {"type": "text", "id": "m-old", "src": "dev-A",
                             "dst": "*", "ts": int(time.time() * 1000),
                             "history": True, "data": {"text": "旧消息"}})
        pump(app, root)
        old = app.msg_rows["m-old"]
        assert old["status"].cget("text") == "已发送"
        assert old["retry"] is None

        # 名册与收件人切换
        app.emit("roster", [{"client_id": "dev-B", "name": "手机B", "online": True}])
        pump(app, root)
        values = list(app.recipient.cget("values"))
        assert any("手机B" in v and "dev-B" in v for v in values), values
        assert app.online_label.cget("text") == "在线 1"
        label = next(v for v in values if "dev-B" in v)
        app.recipient.set(label)
        app.entry.insert("1.0", "定向消息")
        app.send_text()
        wait_until(app, root, lambda: bool(core.texts))
        assert core.texts[-1] == ("定向消息", "dev-B"), core.texts

        # 发送文件：排队 -> 进度 -> 完成
        tid = "t-out"
        app.emit("transfer", {"event": "state", "job": {
            "transfer_id": tid, "state": "queued", "direction": "out",
            "name": "a.bin", "size": 2048, "total": 10, "peer_id": "dev-B"}})
        app.emit("transfer", {"event": "progress", "job": {
            "transfer_id": tid, "sent": 4, "total": 10}})
        pump(app, root)
        trow = app.transfer_rows[tid]
        assert trow["bar"].cget("value") == 4, trow["bar"].cget("value")
        assert trow["status"].cget("text") == "发送中 40%", trow["status"].cget("text")
        assert trow["cancel"].winfo_manager() == "pack"

        app.cancel_transfer(tid)
        wait_until(app, root, lambda: tid in core.cancelled)
        app.emit("transfer", {"event": "state", "job": {
            "transfer_id": tid, "state": "cancelled", "direction": "out",
            "name": "a.bin", "size": 2048, "total": 10, "peer_id": "dev-B"}})
        pump(app, root)
        assert trow["status"].cget("text") == "已取消"
        assert not trow["cancel"].winfo_manager()

        # 广播文件显示「所有人」
        app.emit("transfer", {"event": "state", "job": {
            "transfer_id": "t-all", "state": "queued", "direction": "out",
            "name": "b.bin", "size": 10, "total": 1, "peer_id": "*"}})
        pump(app, root)
        assert app.transfer_rows["t-all"]["peer"].cget("text") == "所有人"

        # 接收文件：进度 -> 完成 -> 打开入口
        tid_in = "t-in"
        app.emit("transfer", {"event": "state", "job": {
            "transfer_id": tid_in, "state": "receiving", "direction": "in",
            "name": "in.bin", "size": 500, "total": 2, "peer_id": "dev-B"}})
        app.emit("transfer", {"event": "progress", "job": {
            "transfer_id": tid_in, "sent": 1, "total": 2}})
        pump(app, root)
        irow = app.transfer_rows[tid_in]
        assert irow["status"].cget("text") == "接收中 50%", irow["status"].cget("text")
        saved = inbox / "in.bin"
        app.emit("file", {"name": "in.bin", "size": 500, "ok": True,
                          "blob_id": tid_in, "path": str(saved)})
        pump(app, root)
        assert irow["path"] == str(saved)
        assert "接收完成" in irow["status"].cget("text")
        assert irow["open_btn"].winfo_manager() == "pack"

        # 关闭：确认流程不弹窗（无活动传输），core 收到 stop
        app.on_close()
        assert core.stopped

    if loop.is_running():
        loop.call_soon_threadsafe(loop.stop)
    thread.join(timeout=3)
    print("PASS ui_tk: 气泡/状态/重试/名册/文件进度/取消/打开入口")


if __name__ == "__main__":
    main()
