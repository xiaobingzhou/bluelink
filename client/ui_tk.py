"""tkinter 原生 GUI（Windows / Linux 共用）。

UI 线程只负责渲染；BLE 事件循环跑在后台线程，通过 queue 把回调安全地
送到 UI 线程（Tk 不允许跨线程操作控件）。

界面结构：连接栏 / 消息气泡 / 文件卡片（进度 + 取消 + 双击打开）/ 输入区。
诊断日志收进「日志」窗口，主界面只保留状态条。
"""

from __future__ import annotations

import asyncio
import json
import os
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
import traceback
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk

from core import ClientCore
from logutil import append_log

CLIENT_LOG = Path(__file__).parent / "client.log"

BG = "#eef1f6"
PANEL = "#ffffff"
OWN_BG = "#cfe3ff"
OWN_FG = "#0b2b4a"
IN_BG = "#ffffff"
IN_FG = "#111827"
DIM = "#6b7280"
BORDER = "#d7dce5"
OK = "#15803d"
WARN = "#b45309"
ERR = "#b91c1c"

FONT = ("Microsoft YaHei UI", 10)
SMALL = ("Microsoft YaHei UI", 9)
BOLD = ("Microsoft YaHei UI", 10, "bold")
TITLE = ("Microsoft YaHei UI", 14, "bold")


def fmt_time(ts_ms: int) -> str:
    try:
        dt = datetime.fromtimestamp(int(ts_ms) / 1000)
    except (TypeError, ValueError, OSError):
        return ""
    if dt.date() == datetime.now().date():
        return dt.strftime("%H:%M")
    return dt.strftime("%m-%d %H:%M")


def fmt_size(size: int) -> str:
    size = max(0, int(size or 0))
    if size >= 1024 * 1024:
        return f"{size / 1024 / 1024:.1f} MB"
    if size >= 1024:
        return f"{size / 1024:.0f} KB"
    return f"{size} B"


class App:
    def __init__(self, root: tk.Tk, config: dict, config_path: Path | None = None) -> None:
        self.root = root
        self.config = config
        self.config_path = Path(config_path) if config_path else (
            Path(__file__).resolve().parent / "config.json")
        self.queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.core: ClientCore | None = None
        self.loop: asyncio.AbstractEventLoop | None = None
        self.thread: threading.Thread | None = None
        self.roster: list[dict] = []
        self.peer_names: dict[str, str] = {}
        self.peer_online: dict[str, bool] = {}
        self.recipient_ids: dict[str, str] = {"所有人": "*"}
        self.msg_rows: dict[str, dict] = {}
        self.pending_status: dict[str, dict] = {}
        self.transfer_rows: dict[str, dict] = {}
        self.active_transfers: set[str] = set()
        self.wrap_labels: list[tk.Label] = []
        self.log_buffer: list[str] = []
        self.log_win: tk.Toplevel | None = None
        self.log_text: tk.Text | None = None
        self.connected = False
        self._connecting = False
        self._build()

    # ---------------------------------------------------------------- 布局
    def _build(self) -> None:
        self.root.title("BlueLink")
        self.root.geometry("780x680")
        self.root.minsize(580, 500)
        self.root.configure(bg=BG)
        self.root.option_add("*Font", FONT)
        self.root.option_add("*TCombobox*Listbox.font", FONT)

        header = tk.Frame(self.root, bg="#111827", padx=16, pady=10)
        header.pack(fill=tk.X)
        tk.Label(header, text="BlueLink", bg="#111827", fg="#ffffff",
                 font=TITLE).pack(side=tk.LEFT)
        self.name_label = tk.Label(
            header, text=self._device_label(), bg="#111827", fg="#9ca3af",
            font=SMALL, cursor="hand2")
        self.name_label.pack(side=tk.LEFT, padx=(10, 0), pady=(6, 0))
        self.name_label.bind("<Button-1>", lambda _e: self.rename_device())
        self.state_label = tk.Label(header, text="未连接", bg="#111827", fg="#e5e7eb",
                                    font=SMALL)
        self.state_label.pack(side=tk.RIGHT)
        self.dot = tk.Label(header, text="●", bg="#111827", fg="#6b7280", font=SMALL)
        self.dot.pack(side=tk.RIGHT, padx=(0, 5))

        bar = ttk.Frame(self.root, padding=(10, 8, 10, 6))
        bar.pack(fill=tk.X)
        ttk.Label(bar, text="服务端").pack(side=tk.LEFT)
        self.target_entry = ttk.Entry(bar, width=24)
        self.target_entry.insert(0, self.config.get("target", ""))
        self.target_entry.pack(side=tk.LEFT, padx=(5, 4))
        self.scan_btn = ttk.Button(bar, text="扫描", width=5, command=self.scan_servers)
        self.scan_btn.pack(side=tk.LEFT, padx=(0, 4))
        self.conn_btn = ttk.Button(bar, text="连接", width=6, command=self.toggle_connect)
        self.conn_btn.pack(side=tk.LEFT)
        ttk.Label(bar, text="发送给").pack(side=tk.LEFT, padx=(14, 4))
        self.recipient = ttk.Combobox(bar, values=["所有人"], state="readonly", width=24)
        self.recipient.set("所有人")
        self.recipient.pack(side=tk.LEFT)
        self.online_label = ttk.Label(bar, text="在线 0", foreground=DIM)
        self.online_label.pack(side=tk.LEFT, padx=(10, 0))

        chat_box = tk.Frame(self.root, bg=BG)
        chat_box.pack(fill=tk.BOTH, expand=True, padx=8, pady=(2, 0))
        self.chat_canvas = tk.Canvas(chat_box, bg=BG, highlightthickness=0)
        scroll = ttk.Scrollbar(chat_box, orient=tk.VERTICAL, command=self.chat_canvas.yview)
        self.chat_canvas.configure(yscrollcommand=scroll.set)
        self.chat_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self.chat_inner = tk.Frame(self.chat_canvas, bg=BG)
        self.chat_window = self.chat_canvas.create_window(
            (0, 0), window=self.chat_inner, anchor="nw")
        self.chat_inner.bind("<Configure>", self._on_inner_configure)
        self.chat_canvas.bind("<Configure>", self._on_canvas_configure)
        self.root.bind_all("<MouseWheel>", self._on_mousewheel)
        self.root.bind_all("<Button-4>", self._on_mousewheel)
        self.root.bind_all("<Button-5>", self._on_mousewheel)

        self.empty_label = tk.Label(
            self.chat_inner, text="还没有消息\n连接服务端后，收发内容会显示在这里",
            bg=BG, fg=DIM, font=FONT, justify=tk.CENTER)
        self.empty_label.pack(pady=60)

        composer = tk.Frame(self.root, bg=PANEL, padx=10, pady=8)
        composer.pack(fill=tk.X, side=tk.BOTTOM)
        self.entry = tk.Text(composer, height=3, wrap=tk.WORD, font=FONT,
                             bg="#ffffff", fg="#111827", relief=tk.SOLID, bd=1,
                             padx=8, pady=6)
        self.entry.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self.entry.bind("<Return>", self._on_enter)
        self.entry.bind("<Control-Return>", self._on_enter)
        self.send_btn = ttk.Button(composer, text="发送", width=7, command=self.send_text)
        self.send_btn.pack(side=tk.LEFT, padx=(8, 0), anchor=tk.N)
        self.file_btn = ttk.Button(composer, text="发文件", width=8, command=self.send_file)
        self.file_btn.pack(side=tk.LEFT, padx=(6, 0), anchor=tk.N)

        status = ttk.Frame(self.root, padding=(12, 5))
        status.pack(fill=tk.X, side=tk.BOTTOM)
        self.hint = ttk.Label(status, text="未连接", foreground=DIM)
        self.hint.pack(side=tk.LEFT)
        ttk.Button(status, text="收件箱", command=self.open_inbox).pack(side=tk.RIGHT)
        ttk.Button(status, text="日志", command=self.show_log).pack(side=tk.RIGHT, padx=6)
        self.transfer_label = ttk.Label(status, text="", foreground=DIM)
        self.transfer_label.pack(side=tk.RIGHT, padx=8)

        self.root.protocol("WM_DELETE_WINDOW", self.on_close)
        self.root.after(100, self.pump)

    # ---------------------------------------------------------------- 滚动
    def _on_inner_configure(self, _event=None) -> None:
        self.chat_canvas.configure(scrollregion=self.chat_canvas.bbox("all"))

    def _on_canvas_configure(self, event) -> None:
        self.chat_canvas.itemconfigure(self.chat_window, width=event.width)
        wrap = max(240, min(620, event.width - 190))
        for label in self.wrap_labels:
            try:
                label.configure(wraplength=wrap)
            except tk.TclError:
                pass

    def _on_mousewheel(self, event) -> None:
        try:
            if not str(event.widget).startswith(str(self.chat_canvas)):
                return
        except tk.TclError:
            return
        if getattr(event, "num", None) == 4:
            delta = 1
        elif getattr(event, "num", None) == 5:
            delta = -1
        else:
            delta = int(-event.delta / 120) if event.delta else 0
        if delta:
            self.chat_canvas.yview_scroll(delta, "units")

    def _near_bottom(self) -> bool:
        try:
            return self.chat_canvas.yview()[1] > 0.96
        except tk.TclError:
            return True

    def _scroll_bottom(self) -> None:
        self.root.after_idle(lambda: self.chat_canvas.yview_moveto(1.0))

    def _bubble_wrap(self) -> int:
        width = self.chat_canvas.winfo_width()
        return max(240, min(620, (width or 760) - 190))

    # ---------------------------------------------------------------- 线程回调
    def emit(self, kind: str, payload) -> None:
        self.queue.put((kind, payload))

    def on_state(self, state: str) -> None:
        append_log(CLIENT_LOG, f"状态: {state}")
        self.emit("state", state)

    def on_log(self, text: str) -> None:
        append_log(CLIENT_LOG, text)
        self.emit("log", text)

    def on_message(self, msg: dict) -> None:
        self.emit("message", msg)

    def on_file(self, info: dict) -> None:
        self.emit("file", info)

    def on_status(self, conversation, msg_id, state, delivered, total, error="") -> None:
        if state == "failed" and error:
            append_log(CLIENT_LOG, f"消息 {msg_id} 失败: {error}")
        self.emit("status", {"conversation": conversation, "id": msg_id,
                             "state": state, "delivered": delivered,
                             "total": total, "error": error})

    def on_roster(self, peers: list[dict]) -> None:
        self.emit("roster", peers)

    def on_transfer(self, event: str, job: dict) -> None:
        self.emit("transfer", {"event": event, "job": job})

    # ---------------------------------------------------------------- 事件泵
    def pump(self) -> None:
        while True:
            try:
                kind, payload = self.queue.get_nowait()
            except queue.Empty:
                break
            try:
                self._handle(kind, payload)
            except Exception as exc:  # UI 渲染异常不能杀死事件泵
                self._append(f"[界面] 渲染失败: {exc!r}")
        self.root.after(100, self.pump)

    def _handle(self, kind: str, payload) -> None:
        if kind == "state":
            self._set_state(str(payload))
        elif kind == "log":
            self._append(str(payload))
        elif kind == "message":
            self._render_message(payload)
        elif kind == "file":
            self._render_file(payload)
        elif kind == "status":
            self._render_status(payload)
        elif kind == "roster":
            self._set_roster(payload)
        elif kind == "scan":
            self.scan_btn.config(state=tk.NORMAL, text="扫描")
            if payload.get("error"):
                self._append(f"[扫描] 失败: {payload['error']}")
                messagebox.showerror("扫描失败", payload["error"])
            else:
                self._show_scan_results(payload.get("found") or [])
        elif kind == "transfer":
            self._render_transfer(payload["event"], payload["job"])
        elif kind == "core_done":
            self._connecting = False
            self.conn_btn.config(state=tk.NORMAL)
            core = payload.get("core")
            if payload.get("action") == "stopped" and self.core is core:
                self.core = None
        elif kind == "hint":
            self.hint.config(text=str(payload))

    def _set_state(self, state: str) -> None:
        self.connected = state in ("online", "connected")
        text = {
            "online": "已连接", "connected": "已连接",
            "connecting": "连接中…", "reconnecting": "重连中…",
            "offline": "未连接", "disconnected": "未连接",
            "error": "认证失败", "idle": "未连接",
        }.get(state, state)
        color = {"online": "#22c55e", "connected": "#22c55e",
                 "connecting": "#f59e0b", "reconnecting": "#f59e0b",
                 "error": "#ef4444"}.get(state, "#6b7280")
        self.state_label.config(text=text)
        self.dot.config(fg=color)
        self.conn_btn.config(text="断开" if self.connected else "连接")
        self.hint.config(text=text if not self.connected else "已连接，可以发送")
        if not self.connected and state not in ("connecting", "reconnecting"):
            self.online_label.config(text="在线 0")

    # ---------------------------------------------------------------- 消息
    def _peer_name(self, client_id: str) -> str:
        if client_id == self.config.get("dev_id"):
            name = str(self.config.get("name") or "").strip()
            return f"我 ({name})" if name else "我"
        if client_id == "center":
            return "服务端"
        return self.peer_names.get(client_id, client_id or "未知")

    def _set_roster(self, peers: list[dict]) -> None:
        self.roster = peers or []
        self.peer_names = {
            str(p.get("client_id")): str(p.get("name") or p.get("client_id"))
            for p in self.roster if p.get("client_id")
        }
        self.peer_online = {
            str(p.get("client_id")): bool(p.get("online")) for p in self.roster
        }
        self._refresh_recipients()
        online = sum(1 for v in self.peer_online.values() if v)
        self.online_label.config(text=f"在线 {online}")
        self._refresh_meta_labels()

    def _refresh_recipients(self) -> None:
        current = self.recipient_ids.get(self.recipient.get(), "*")
        labels = ["所有人"]
        self.recipient_ids = {"所有人": "*"}
        selected = "所有人"
        for cid, name in sorted(self.peer_names.items()):
            label = f"{name}  ({cid})"
            labels.append(label)
            self.recipient_ids[label] = cid
            if cid == current:
                selected = label
        self.recipient.config(values=labels)
        self.recipient.set(selected)

    def _add_copy_button(self, parent: tk.Frame, text: str) -> None:
        btn = tk.Button(parent, text="复制", font=SMALL, fg=DIM, bg=BG,
                        activebackground=BG, relief=tk.FLAT, bd=0,
                        cursor="hand2", command=lambda: self._copy_text(text, btn))
        btn.pack(side=tk.LEFT, padx=(8, 0))

    def _copy_text(self, text: str, btn: tk.Button) -> None:
        try:
            self.root.clipboard_clear()
            self.root.clipboard_append(text)
            self.root.update_idletasks()
        except tk.TclError as exc:
            self._append(f"[复制] 失败: {exc}")
            return
        btn.config(text="已复制")
        self.root.after(1200, lambda b=btn: self._reset_copy_button(b))

    @staticmethod
    def _reset_copy_button(btn: tk.Button) -> None:
        try:
            if btn.winfo_exists():
                btn.config(text="复制")
        except tk.TclError:
            pass

    def _render_message(self, msg: dict) -> None:
        msg = msg or {}
        if msg.get("type") != "text":
            return
        mid = str(msg.get("id") or "")
        if not mid or mid in self.msg_rows:
            return
        text = str((msg.get("data") or {}).get("text") or "")
        src = str(msg.get("src") or "")
        own = src == self.config.get("dev_id")
        if not own and src and src != "center" and src not in self.peer_names:
            self.peer_names[src] = src
            self._refresh_recipients()

        if self.empty_label is not None:
            self.empty_label.destroy()
            self.empty_label = None

        row = tk.Frame(self.chat_inner, bg=BG)
        row.pack(fill=tk.X, padx=12, pady=3)
        meta = tk.Label(
            row, text=f"{self._peer_name(src)}  {fmt_time(msg.get('ts', 0))}",
            bg=BG, fg=DIM, font=SMALL)
        bubble = tk.Frame(row, bg=OWN_BG if own else IN_BG,
                          highlightbackground=BORDER, highlightthickness=1)
        label = tk.Label(
            bubble, text=text, bg=OWN_BG if own else IN_BG,
            fg=OWN_FG if own else IN_FG, font=FONT, justify=tk.LEFT,
            anchor="w", padx=10, pady=7, wraplength=self._bubble_wrap())
        label.pack()
        self.wrap_labels.append(label)

        info = {"row": row, "status": None, "retry": None,
                "own": own, "meta": meta, "ts": msg.get("ts", 0), "src": src}
        if own:
            meta.pack(anchor=tk.E, padx=4)
            bubble.pack(anchor=tk.E, padx=4)
            footer = tk.Frame(row, bg=BG)
            footer.pack(anchor=tk.E, padx=2)
            history = bool(msg.get("history"))
            status = tk.Label(footer, text="已发送" if history else "排队中",
                              bg=BG, fg=DIM, font=SMALL)
            status.pack(side=tk.LEFT)
            self._add_copy_button(footer, text)
            retry = None
            if not history:
                retry = tk.Button(footer, text="重试", font=SMALL, fg=ERR, bg=BG,
                                  activebackground=BG, relief=tk.FLAT, bd=0,
                                  cursor="hand2", command=lambda m=mid: self.retry_text(m))
            info.update({"status": status, "retry": retry, "footer": footer})
        else:
            meta.pack(anchor=tk.W, padx=4)
            bubble.pack(anchor=tk.W, padx=4)
            footer = tk.Frame(row, bg=BG)
            footer.pack(anchor=tk.W, padx=2)
            self._add_copy_button(footer, text)

        self.msg_rows[mid] = info
        waiting = self.pending_status.pop(mid, None)
        if waiting:
            self._apply_status(info, waiting)
        if self._near_bottom():
            self._scroll_bottom()

    def _render_status(self, payload: dict) -> None:
        mid = str(payload.get("id") or "")
        info = self.msg_rows.get(mid)
        if info is None:
            self.pending_status[mid] = payload
            return
        self._apply_status(info, payload)

    def _apply_status(self, info: dict, payload: dict) -> None:
        status = info.get("status")
        retry = info.get("retry")
        if status is None:
            return
        state = str(payload.get("state") or "")
        delivered = int(payload.get("delivered") or 0)
        total = int(payload.get("total") or 0)
        error = str(payload.get("error") or "")
        if state == "queued":
            text, color = "排队中", DIM
        elif state == "sending":
            text, color = "发送中…", "#2563eb"
        elif state == "accepted":
            text = "已收" + (f" {delivered}/{total}" if total else "")
            color = "#0284c7"
        elif state == "delivered":
            text = "已送达" + (f" {delivered}/{total}" if total else "")
            color = OK
        elif state == "failed":
            text, color = "失败" + (f"：{error}" if error else ""), ERR
        elif state == "expired":
            text, color = "已过期", WARN
        elif state == "cancelled":
            text, color = "已取消", DIM
        else:
            text, color = state, DIM
        status.config(text=text, fg=color)
        if retry is not None:
            if state == "failed":
                retry.pack(side=tk.LEFT, padx=(6, 0))
            else:
                retry.pack_forget()

    # ---------------------------------------------------------------- 文件
    def _render_file(self, info: dict) -> None:
        tid = str(info.get("blob_id") or "")
        row = self.transfer_rows.get(tid)
        path = str(info.get("path") or "")
        if row is None:
            self._render_transfer("state", {
                "transfer_id": tid, "state": "done", "direction": "in",
                "name": info.get("name") or "文件", "size": info.get("size") or 0,
                "total": 1, "peer_id": "",
            })
            row = self.transfer_rows.get(tid)
        if row is None:
            return
        row["path"] = path
        if path:
            row["status"].config(text="接收完成 · 双击打开", fg=OK)
            row["open_btn"].pack(side=tk.RIGHT, padx=(4, 0))
            for widget in (row["card"], row["name"], row["status"]):
                widget.bind("<Double-Button-1>", lambda _e, p=path: self._open_path(p))
        self._append(f"[文件] {info.get('name')} → {path}")

    def _render_transfer(self, event: str, job: dict) -> None:
        tid = str(job.get("transfer_id") or "")
        if not tid:
            return
        if tid not in self.transfer_rows:
            self._create_transfer_row(tid, job)
        row = self.transfer_rows.get(tid)
        if row is None:
            return
        state = str(job.get("state") or "")
        total = int(job.get("total") or row.get("total") or 0)
        if total:
            row["total"] = total
            row["bar"].config(maximum=total)
        if job.get("name"):
            row["name"].config(text=str(job["name"]))
        if job.get("size"):
            row["size"].config(text=fmt_size(int(job["size"])))
        peer = str(job.get("peer_id") or "")
        if peer:
            row["peer"].config(text="所有人" if peer == "*" else self._peer_name(peer))

        if event == "progress" and not state:
            self.active_transfers.add(tid)
            sent = int(job.get("sent") or 0)
            if total:
                row["bar"].config(value=sent)
            pct = int(sent * 100 / total) if total else 0
            verb = "接收中" if row.get("direction") == "in" else "发送中"
            row["status"].config(text=f"{verb} {pct}%", fg="#2563eb")
            row["cancel"].pack(side=tk.RIGHT)
        elif state in ("queued", "sending", "receiving"):
            self.active_transfers.add(tid)
            text = {"queued": "排队中", "sending": "发送中…", "receiving": "接收中…"}[state]
            row["status"].config(text=text, fg="#2563eb")
            row["cancel"].pack(side=tk.RIGHT)
        elif state:
            self.active_transfers.discard(tid)
            row["cancel"].pack_forget()
            if state == "done":
                row["bar"].config(value=row["total"] or 1)
                row["status"].config(text="已送达", fg=OK)
            elif state == "failed":
                err = str(job.get("error") or "")
                row["status"].config(text="失败" + (f"：{err}" if err else ""), fg=ERR)
            elif state == "cancelled":
                row["status"].config(text="已取消", fg=DIM)
        self.transfer_label.config(
            text=f"传输中 {len(self.active_transfers)}" if self.active_transfers else "")
        if self._near_bottom():
            self._scroll_bottom()

    def _create_transfer_row(self, tid: str, job: dict) -> None:
        if self.empty_label is not None:
            self.empty_label.destroy()
            self.empty_label = None
        direction = str(job.get("direction") or (
            "in" if job.get("state") == "receiving" else "out"))
        total = int(job.get("total") or 0)
        row = tk.Frame(self.chat_inner, bg=BG)
        row.pack(fill=tk.X, padx=12, pady=3)
        card = tk.Frame(row, bg=PANEL, highlightbackground=BORDER, highlightthickness=1)
        card.pack(anchor=tk.E if direction == "out" else tk.W, padx=4, fill=tk.X)
        title = tk.Frame(card, bg=PANEL)
        title.pack(fill=tk.X, padx=10, pady=(8, 2))
        icon = "发送文件" if direction == "out" else "收到文件"
        tk.Label(title, text=icon, bg=PANEL, fg=DIM, font=SMALL).pack(side=tk.LEFT)
        name = tk.Label(title, text=str(job.get("name") or "文件"), bg=PANEL,
                        fg="#111827", font=BOLD, anchor="w")
        name.pack(side=tk.LEFT, padx=(8, 0), fill=tk.X, expand=True)
        size = tk.Label(title, text=fmt_size(int(job.get("size") or 0)),
                        bg=PANEL, fg=DIM, font=SMALL)
        size.pack(side=tk.RIGHT)
        bar = ttk.Progressbar(card, maximum=max(total, 1), value=0, length=340)
        bar.pack(fill=tk.X, padx=10, pady=(2, 4))
        foot = tk.Frame(card, bg=PANEL)
        foot.pack(fill=tk.X, padx=10, pady=(0, 8))
        status = tk.Label(foot, text="排队中", bg=PANEL, fg=DIM, font=SMALL)
        status.pack(side=tk.LEFT)
        peer = tk.Label(foot, text="", bg=PANEL, fg=DIM, font=SMALL)
        peer.pack(side=tk.LEFT, padx=(8, 0))
        cancel = tk.Button(foot, text="取消", font=SMALL, fg=ERR, bg=PANEL,
                           activebackground=PANEL, relief=tk.FLAT, bd=0,
                           cursor="hand2",
                           command=lambda t=tid: self.cancel_transfer(t))
        open_btn = tk.Button(foot, text="打开", font=SMALL, fg="#2563eb", bg=PANEL,
                             activebackground=PANEL, relief=tk.FLAT, bd=0,
                             cursor="hand2",
                             command=lambda t=tid: self._open_transfer(t))
        self.transfer_rows[tid] = {
            "row": row, "card": card, "name": name, "size": size, "bar": bar,
            "status": status, "peer": peer, "cancel": cancel, "open_btn": open_btn,
            "direction": direction, "total": total, "path": "",
        }

    def cancel_transfer(self, tid: str) -> None:
        if self.core is None or self.loop is None:
            return
        row = self.transfer_rows.get(tid)
        if row:
            row["status"].config(text="正在取消…", fg=WARN)
            row["cancel"].pack_forget()
        asyncio.run_coroutine_threadsafe(self.core.cancel_transfer(tid), self.loop)

    def _open_transfer(self, tid: str) -> None:
        row = self.transfer_rows.get(tid)
        if row and row.get("path"):
            self._open_path(row["path"])

    def _open_path(self, path: str) -> None:
        try:
            if sys.platform == "win32":
                os.startfile(path)  # type: ignore[attr-defined]
            else:
                subprocess.Popen(["xdg-open", str(path)])
        except Exception as exc:
            messagebox.showerror("打开失败", f"{path}\n{exc}")

    def open_inbox(self) -> None:
        path = Path(self.config.get("inbox") or Path(__file__).resolve().parent / "inbox")
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror("收件箱", str(exc))
            return
        self._open_path(str(path))

    # ---------------------------------------------------------------- 日志
    def _append(self, text: str) -> None:
        line = f"{datetime.now():%H:%M:%S} {text}"
        self.log_buffer.append(line)
        if len(self.log_buffer) > 600:
            del self.log_buffer[:200]
        if self.log_text is not None:
            self.log_text.config(state=tk.NORMAL)
            self.log_text.insert(tk.END, line + "\n")
            self.log_text.see(tk.END)
            self.log_text.config(state=tk.DISABLED)

    def show_log(self) -> None:
        if self.log_win is not None and self.log_win.winfo_exists():
            self.log_win.lift()
            return
        win = tk.Toplevel(self.root)
        win.title("BlueLink 日志")
        win.geometry("640x420")
        win.transient(self.root)
        text = tk.Text(win, wrap=tk.WORD, bg="#0f172a", fg="#e5e7eb",
                       insertbackground="#e5e7eb", font=("Consolas", 9))
        scroll = ttk.Scrollbar(win, orient=tk.VERTICAL, command=text.yview)
        text.configure(yscrollcommand=scroll.set)
        text.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        text.insert(tk.END, "\n".join(self.log_buffer) + ("\n" if self.log_buffer else ""))
        text.config(state=tk.DISABLED)
        text.see(tk.END)
        self.log_win, self.log_text = win, text
        win.protocol("WM_DELETE_WINDOW", self._close_log)

    def _close_log(self) -> None:
        if self.log_win is not None:
            self.log_win.destroy()
        self.log_win = None
        self.log_text = None

    # ---------------------------------------------------------------- 输入
    def _on_enter(self, event) -> str:
        if event.state & 0x1:  # Shift+Enter 换行
            return ""
        self.send_text()
        return "break"

    def send_text(self) -> None:
        text = self.entry.get("1.0", tk.END).strip()
        if not text:
            return
        if self.core is None:
            self.hint.config(text="先连接服务端再发送")
            return
        dst = self.recipient_ids.get(self.recipient.get(), "*")
        self.entry.delete("1.0", tk.END)
        if not self.core.transport.connected:
            self.hint.config(text="未连接：消息已排队，重连后自动发送")
        asyncio.run_coroutine_threadsafe(self.core.send_text(text, dst), self.loop)

    def send_file(self) -> None:
        if self.core is None or not self.core.transport.connected:
            self.hint.config(text="先连接服务端再发送文件")
            return
        paths = filedialog.askopenfilenames()
        if not paths:
            return
        dst = self.recipient_ids.get(self.recipient.get(), "*")

        async def do_send(path: str):
            try:
                await self.core.send_file(Path(path), dst)
            except Exception as exc:
                self.emit("log", f"文件发送失败 {Path(path).name}: {exc}")
                self.emit("hint", f"文件发送失败：{exc}")

        for path in paths:
            asyncio.run_coroutine_threadsafe(do_send(path), self.loop)

    # ---------------------------------------------------------------- 配置/设备名
    def _device_label(self) -> str:
        name = str(self.config.get("name") or "").strip() or "未命名"
        return f"设备名：{name} ✎"

    def _refresh_meta_labels(self) -> None:
        for info in self.msg_rows.values():
            meta = info.get("meta")
            if meta is not None:
                meta.config(
                    text=f"{self._peer_name(str(info.get('src') or ''))}  "
                         f"{fmt_time(info.get('ts', 0))}")

    def rename_device(self) -> None:
        current = str(self.config.get("name") or "")
        name = simpledialog.askstring(
            "修改设备名", "其他设备会看到这个名字：",
            initialvalue=current, parent=self.root)
        if name is None:
            return
        name = name.strip()
        for ch in '\\/:*?"<>|':
            name = name.replace(ch, "")
        name = name[:24]
        if not name:
            messagebox.showinfo("修改设备名", "设备名不能为空。", parent=self.root)
            return
        self.config["name"] = name
        self._save_config()
        self.name_label.config(text=self._device_label())
        self._refresh_meta_labels()
        self.hint.config(text=f"设备名已更新：{name}")
        if self.core is not None and self.loop is not None:
            asyncio.run_coroutine_threadsafe(self.core.set_name(name), self.loop)

    def _save_config(self) -> None:
        try:
            self.config_path.write_text(
                json.dumps(self.config, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError as exc:
            self._append(f"[配置] 保存失败: {exc}")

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
        self._append("[扫描] 正在搜索附近的 BlueLink 服务端（8 秒）…")

        async def do_scan():
            try:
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
        win.geometry("480x300")
        win.transient(self.root)
        ttk.Label(win, text="发现的服务端（双击选择）：", padding=8).pack(anchor=tk.W)
        frame = ttk.Frame(win, padding=(8, 0))
        frame.pack(fill=tk.BOTH, expand=True)
        box = tk.Listbox(frame, exportselection=False, font=SMALL)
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
            self.hint.config(text=f"已选择 {item.get('short_name') or item.get('name') or address}")
            win.destroy()

        box.bind("<Double-Button-1>", choose)
        box.bind("<Return>", choose)
        btns = ttk.Frame(win, padding=8)
        btns.pack(fill=tk.X)
        ttk.Button(btns, text="取消", command=win.destroy).pack(side=tk.RIGHT)
        ttk.Button(btns, text="选择", command=choose).pack(side=tk.RIGHT, padx=6)
        box.focus_set()

    def toggle_connect(self) -> None:
        if self.loop is None or self._connecting:
            return
        current = self.core
        if current is not None:
            self._connecting = True
            self.conn_btn.config(state=tk.DISABLED)
            self.hint.config(text="正在断开…")

            async def do_stop():
                try:
                    await current.stop()
                except Exception as exc:
                    self.emit("log", f"断开失败: {exc}")
                finally:
                    self.emit("core_done", {"action": "stopped", "core": current})

            asyncio.run_coroutine_threadsafe(do_stop(), self.loop)
            return
        target = self.target_entry.get().strip()
        if not target:
            messagebox.showinfo("连接", "请先扫描选择服务端，或手动填写蓝牙地址。")
            return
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
        self._connecting = True
        self.conn_btn.config(state=tk.DISABLED)
        self.config["target"] = target
        self._save_config()
        self.hint.config(text="连接中…")

        async def do_start():
            try:
                await core.start(target)
            except Exception as exc:
                self.emit("log", f"连接失败: {exc}")
            finally:
                self.emit("core_done", {"action": "started", "core": core})

        asyncio.run_coroutine_threadsafe(do_start(), self.loop)

    def retry_text(self, msg_id: str) -> None:
        if self.core is None or self.loop is None:
            return
        info = self.msg_rows.get(msg_id)
        if info and info.get("status"):
            info["status"].config(text="重试中…", fg="#2563eb")
        if info and info.get("retry"):
            info["retry"].pack_forget()
        asyncio.run_coroutine_threadsafe(self.core.retry_text(msg_id), self.loop)

    def on_close(self) -> None:
        active = self.core.active_transfer_count() if self.core is not None else 0
        if active and not messagebox.askyesno(
                "正在传输", f"还有 {active} 个文件在传输，确定退出？"):
            return
        if self.core is not None and self.loop is not None:
            try:
                fut = asyncio.run_coroutine_threadsafe(self.core.stop(), self.loop)
                fut.result(timeout=3)
            except Exception:
                pass
            self.core = None
        if self.loop is not None and self.loop.is_running():
            self.loop.call_soon_threadsafe(self.loop.stop)
        if self.thread is not None:
            self.thread.join(timeout=3)
        self.root.destroy()


def run(config: dict) -> None:
    append_log(CLIENT_LOG, "===== 客户端启动 =====")
    append_log(CLIENT_LOG, f"日志文件: {CLIENT_LOG}")
    root = tk.Tk()

    def report_callback_exception(exc, val, tb):
        append_log(CLIENT_LOG, "UI 异常:\n" + "".join(
            traceback.format_exception(exc, val, tb)))

    root.report_callback_exception = report_callback_exception
    app = App(root, config)
    app.emit("log", f"日志文件: {CLIENT_LOG}")
    loop = asyncio.new_event_loop()
    app.loop = loop

    def thread_main() -> None:
        asyncio.set_event_loop(loop)
        loop.run_forever()

    app.thread = threading.Thread(target=thread_main, daemon=True)
    app.thread.start()
    root.mainloop()
