"""tkinter 原生 GUI（Windows / Linux 共用）。

UI 线程只负责渲染；BLE 事件循环跑在后台线程，通过 queue 把回调安全地
送到 UI 线程（Tk 不允许跨线程操作控件）。
"""

from __future__ import annotations

import asyncio
import queue
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, ttk

from core import ClientCore


class App:
    def __init__(self, root: tk.Tk, core_factory, config: dict) -> None:
        self.root = root
        self.config = config
        self.queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.core: ClientCore | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.targets: set[str] = set()
        self._build()

    def _build(self) -> None:
        self.root.title("BlueLink")
        self.root.geometry("620x480")
        top = ttk.Frame(self.root, padding=8)
        top.pack(fill=tk.X)
        ttk.Label(top, text="服务端地址:").pack(side=tk.LEFT)
        self.target_entry = ttk.Entry(top, width=32)
        self.target_entry.insert(0, self.config.get("target", ""))
        self.target_entry.pack(side=tk.LEFT, padx=4)
        self.conn_btn = ttk.Button(top, text="连接", command=self.toggle_connect)
        self.conn_btn.pack(side=tk.LEFT, padx=4)
        self.status = ttk.Label(top, text="未连接", foreground="#888")
        self.status.pack(side=tk.LEFT, padx=8)

        row = ttk.Frame(self.root, padding=(8, 0))
        row.pack(fill=tk.X)
        ttk.Label(row, text="发送给:").pack(side=tk.LEFT)
        self.recipient = ttk.Combobox(row, values=["*"], state="readonly", width=28)
        self.recipient.set("*")
        self.recipient.pack(side=tk.LEFT, padx=4)

        self.log = tk.Text(self.root, height=18, wrap=tk.WORD, state=tk.DISABLED)
        self.log.pack(fill=tk.BOTH, expand=True, padx=8, pady=8)

        bottom = ttk.Frame(self.root, padding=8)
        bottom.pack(fill=tk.X)
        self.entry = ttk.Entry(bottom)
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.entry.bind("<Return>", lambda _: self.send_text())
        ttk.Button(bottom, text="发送", command=self.send_text).pack(side=tk.LEFT, padx=4)
        ttk.Button(bottom, text="发文件", command=self.send_file).pack(side=tk.LEFT)

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self.pump)

    # ---- 线程安全回调 ----
    def emit(self, kind: str, payload) -> None:
        self.queue.put((kind, payload))

    def on_state(self, state: str) -> None:
        self.emit("state", state)

    def on_log(self, text: str) -> None:
        self.emit("log", text)

    def on_message(self, msg: dict) -> None:
        self.emit("message", msg)

    def on_file(self, info: dict) -> None:
        self.emit("file", info)

    def pump(self) -> None:
        while True:
            try:
                kind, payload = self.queue.get_nowait()
            except queue.Empty:
                break
            if kind == "state":
                self.status.config(text={
                    "connected": "已连接", "connecting": "连接中…",
                    "disconnected": "未连接",
                }.get(payload, payload))
                self.conn_btn.config(text="断开" if payload == "connected" else "连接")
            elif kind == "log":
                self._append(f"[日志] {payload}\n", "#888")
            elif kind == "message":
                self._render_message(payload)
            elif kind == "file":
                self._append(f"[文件] {payload['name']} → {payload['path']}\n", "#0a0")
        self.root.after(100, self.pump)

    def _append(self, text: str, color: str = "#000") -> None:
        self.log.config(state=tk.NORMAL)
        tag = "c" + color.replace("#", "")
        self.log.tag_configure(tag, foreground=color)
        self.log.insert(tk.END, text, tag)
        self.log.config(state=tk.DISABLED)
        self.log.see(tk.END)

    def _render_message(self, msg: dict) -> None:
        mtype = msg.get("type")
        if mtype == "blob_progress":
            return
        ts = datetime.fromtimestamp(msg.get("ts", 0) / 1000).strftime("%H:%M:%S") if msg.get("ts") else ""
        src = msg.get("src", "?")
        if src != self.config.get("dev_id"):
            if src not in self.targets:
                self.targets.add(src)
                values = ["*"] + sorted(self.targets)
                self.recipient.config(values=values)
        if mtype == "text":
            self._append(f"{ts} {src}: {msg.get('data', {}).get('text', '')}\n")
        elif mtype == "blob_begin":
            d = msg.get("data", {})
            self._append(f"{ts} {src} 发来文件: {d.get('name')} ({d.get('size')} 字节)\n", "#06c")
        elif mtype == "blob_done":
            d = msg.get("data", {})
            self._append(f"{ts} 文件 {d.get('name')} {'校验通过' if d.get('ok') else '校验失败'}\n", "#0a0")
        elif mtype == "error":
            self._append(f"{ts} 错误: {msg.get('data', {}).get('msg')}\n", "#c00")

    # ---- 操作 ----
    def toggle_connect(self) -> None:
        if self.core is not None and self.core.transport.connected:
            asyncio.run_coroutine_threadsafe(self.core.stop(), self.loop)
            self.core = None
            return
        target = self.target_entry.get().strip()
        if not target:
            self._append("请先填写服务端蓝牙地址\n", "#c00")
            return
        from transport_winrt import WinRTTransport
        from transport_bluez import BlueZTransport
        import sys

        transport = WinRTTransport() if sys.platform == "win32" else BlueZTransport()
        core = ClientCore(
            transport,
            self.config["dev_id"],
            Path(self.config.get("inbox", "inbox")),
            self.on_message, self.on_log, self.on_state, self.on_file,
        )
        self.core = core
        self.config["target"] = target
        asyncio.run_coroutine_threadsafe(core.start(target), self.loop)

    def send_text(self) -> None:
        text = self.entry.get().strip()
        if not text or self.core is None:
            return
        dst = self.recipient.get()
        asyncio.run_coroutine_threadsafe(self.core.send_text(text, dst), self.loop)
        self._append(f"我 → {dst}: {text}\n", "#00c")
        self.entry.delete(0, tk.END)

    def send_file(self) -> None:
        if self.core is None:
            return
        path = filedialog.askopenfilename()
        if not path:
            return
        dst = self.recipient.get()
        asyncio.run_coroutine_threadsafe(
            self.core.send_file(Path(path), lambda p: None, dst), self.loop
        )
        self._append(f"我 → {dst}: 文件 {Path(path).name}\n", "#00c")

    def on_close(self) -> None:
        if self.core is not None:
            asyncio.run_coroutine_threadsafe(self.core.stop(), self.loop)
        if self.loop:
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self.thread:
            self.thread.join(timeout=3)
        self.root.destroy()


def run(core_factory, config: dict) -> None:
    root = tk.Tk()
    app = App(root, core_factory, config)
    loop = asyncio.new_event_loop()
    app.loop = loop

    def thread_main() -> None:
        asyncio.set_event_loop(loop)
        loop.run_forever()

    app.thread = threading.Thread(target=thread_main, daemon=True)
    app.thread.start()
    root.mainloop()
