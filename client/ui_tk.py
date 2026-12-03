"""tkinter 原生 GUI（Windows / Linux 共用）。

UI 线程只负责渲染；BLE 事件循环跑在后台线程，通过 queue 把回调安全地
送到 UI 线程（Tk 不允许跨线程操作控件）。
"""

from __future__ import annotations

import asyncio
import json
import queue
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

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
        self.target_entry = ttk.Entry(top, width=26)
        self.target_entry.insert(0, self.config.get("target", ""))
        self.target_entry.pack(side=tk.LEFT, padx=4)
        self.scan_btn = ttk.Button(top, text="扫描", command=self.scan_servers)
        self.scan_btn.pack(side=tk.LEFT, padx=(0, 4))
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

    def on_status(self, conversation, msg_id, state, delivered, total, error="") -> None:
        self.emit("status", {"conversation": conversation, "id": msg_id,
                             "state": state, "delivered": delivered,
                             "total": total, "error": error})

    def on_roster(self, peers: list[dict]) -> None:
        self.emit("roster", peers)

    def on_transfer(self, event: str, job: dict) -> None:
        self.emit("transfer", {"event": event, "job": job})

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
            elif kind == "status":
                self._append(
                    f"[状态] {payload['id']}: {payload['state']} "
                    f"({payload.get('delivered', 0)}/{payload.get('total', 0)})\n", "#888")
            elif kind == "roster":
                self.roster = payload
                values = ["*"] + sorted(p["client_id"] for p in payload)
                self.recipient.config(values=values)
                self._append(f"[在线] {len(payload)} 台: " +
                             ", ".join(p.get("name", p["client_id"]) for p in payload) + "\n", "#888")
            elif kind == "scan":
                self.scan_btn.config(state=tk.NORMAL, text="扫描")
                if payload.get("error"):
                    self._append(f"[扫描] 失败: {payload['error']}\n", "#c00")
                    messagebox.showerror("扫描失败", payload["error"])
                else:
                    self._show_scan_results(payload.get("found") or [])
            elif kind == "transfer":
                job = payload["job"]
                self._append(
                    f"[传输] {job.get('transfer_id')}: {job.get('state')} "
                    f"{job.get('sent', '')}/{job.get('total', '')}\n", "#888")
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
        ts = datetime.fromtimestamp(msg.get("ts", 0) / 1000).strftime("%H:%M:%S") if msg.get("ts") else ""
        src = msg.get("src", "?")
        if src != self.config.get("dev_id"):
            if src not in self.targets:
                self.targets.add(src)
                values = ["*"] + sorted(self.targets)
                self.recipient.config(values=values)
        if mtype == "text":
            self._append(f"{ts} {src}: {msg.get('data', {}).get('text', '')}\n")
        elif mtype == "error":
            self._append(f"{ts} 错误: {msg.get('data', {}).get('msg')}\n", "#c00")

    # ---- 操作 ----
    def _save_config(self) -> None:
        path = Path(__file__).resolve().parent / "config.json"
        try:
            path.write_text(
                json.dumps(self.config, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            self._append(f"[配置] 保存失败: {exc}\n", "#c00")

    def _remember_server(self, item: dict) -> None:
        address = str(item.get("address", "")).strip()
        if not address:
            return
        name = str(item.get("name") or item.get("short_name") or address)
        entry = {
            "address": address,
            "name": name,
            "short_name": str(item.get("short_name", "")),
            "last_seen": int(time.time()),
        }
        servers = [
            s for s in self.config.get("servers", [])
            if str(s.get("address", "")).upper() != address.upper()
        ]
        self.config["servers"] = [entry] + servers[:7]
        self.config["target"] = address
        self._save_config()

    def scan_servers(self) -> None:
        if self.core is not None and self.core.transport.connected:
            messagebox.showinfo("扫描", "已连接时不能扫描；请先断开。")
            return
        if self.loop is None:
            return
        self.scan_btn.config(state=tk.DISABLED, text="扫描中…")
        self._append("[扫描] 正在搜索附近的 BlueLink 服务端（8 秒）…\n", "#888")

        async def do_scan():
            try:
                import sys
                if sys.platform == "win32":
                    from transport_winrt import WinRTTransport
                    transport = WinRTTransport()
                else:
                    from transport_bluez import BlueZTransport
                    transport = BlueZTransport()
                found = await transport.discover(8.0)
                self.emit("scan", {"found": found})
            except Exception as exc:
                self.emit("scan", {"error": str(exc)})

        asyncio.run_coroutine_threadsafe(do_scan(), self.loop)

    def _show_scan_results(self, found: list[dict]) -> None:
        if not found:
            messagebox.showinfo(
                "扫描完成",
                "附近没有发现 BlueLink 服务端。\n\n"
                "请确认服务端已启动、蓝牙广播正常；也可以手动填写服务端蓝牙地址。",
            )
            return
        win = tk.Toplevel(self.root)
        win.title("选择服务端")
        win.geometry("460x280")
        win.transient(self.root)
        ttk.Label(win, text="发现的服务端（双击选择）：", padding=8).pack(anchor=tk.W)
        frame = ttk.Frame(win, padding=(8, 0))
        frame.pack(fill=tk.BOTH, expand=True)
        box = tk.Listbox(frame, exportselection=False)
        scroll = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=box.yview)
        box.config(yscrollcommand=scroll.set)
        box.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        ordered = sorted(found, key=lambda x: -int(x.get("rssi", -127)))
        for item in ordered:
            short = item.get("short_name") or ""
            name = item.get("name") or "(未命名)"
            label = f"{short + '  ' if short else ''}{name}  {item.get('address', '')}"
            if item.get("rssi") is not None:
                label += f"  {item['rssi']} dBm"
            box.insert(tk.END, label)

        def choose(_event=None) -> None:
            selection = box.curselection()
            if not selection:
                return
            item = ordered[selection[0]]
            address = str(item.get("address", ""))
            self.target_entry.delete(0, tk.END)
            self.target_entry.insert(0, address)
            self._remember_server(item)
            self._append(
                f"[扫描] 选中 {item.get('short_name') or item.get('name') or address}"
                f"（{address}）\n", "#0a0")
            win.destroy()

        box.bind("<Double-Button-1>", choose)
        box.bind("<Return>", choose)
        btns = ttk.Frame(win, padding=8)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="取消", command=win.destroy).pack(side=tk.RIGHT)
        ttk.Button(btns, text="选择", command=choose).pack(side=tk.RIGHT, padx=6)
        box.focus_set()

    def toggle_connect(self) -> None:
        if self.core is not None and self.core.transport.connected:
            asyncio.run_coroutine_threadsafe(self.core.stop(), self.loop)
            self.core = None
            return
        target = self.target_entry.get().strip()
        if not target:
            self._append("请先填写服务端蓝牙地址\n", "#c00")
            return
        import sys
        if sys.platform == "win32":
            from transport_winrt import WinRTTransport
            transport = WinRTTransport()
        else:
            from transport_bluez import BlueZTransport
            transport = BlueZTransport()
        core = ClientCore(
            transport,
            self.config["dev_id"],
            self.config.get("name") or self.config["dev_id"],
            Path(self.config.get("inbox", "inbox")),
            self.on_message, self.on_log, self.on_state, self.on_file,
            self.on_status, self.on_roster, self.on_transfer,
            self.config.get("token", ""),
        )
        self.core = core
        self.config["target"] = target
        self._save_config()
        asyncio.run_coroutine_threadsafe(core.start(target), self.loop)

    def send_text(self) -> None:
        text = self.entry.get().strip()
        if not text or self.core is None:
            return
        dst = self.recipient.get()
        self.entry.delete(0, tk.END)

        async def do_send():
            ok = await self.core.send_text(text, dst)
            if ok:
                self.emit("log", f"我 → {dst}: {text}")
            else:
                self.emit("log", "未连接：消息未发送")

        asyncio.run_coroutine_threadsafe(do_send(), self.loop)

    def send_file(self) -> None:
        if self.core is None:
            return
        path = filedialog.askopenfilename()
        if not path:
            return
        dst = self.recipient.get()

        async def do_send():
            try:
                await self.core.send_file(
                    Path(path), dst,
                    lambda p: self.emit("log", f"发送进度 {p}%"),
                )
            except Exception as exc:
                self.emit("log", f"文件发送失败: {exc}")

        asyncio.run_coroutine_threadsafe(do_send(), self.loop)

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
