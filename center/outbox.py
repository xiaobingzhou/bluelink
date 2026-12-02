"""中心待发送文件队列（outbox）。

本机上传的文件先落盘保存，设备连接后由 server.py 的投递器逐个通过 BLE 发送。
按 dev_id 记录已送达；不按时间过期，只在总量超过上限时拒绝新文件。
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path

OUTBOX_LIMIT = 200 * 1024 * 1024


class OutboxFull(Exception):
    """待发送队列超过总量上限。"""


class Outbox:
    def __init__(self, root: Path, limit: int = OUTBOX_LIMIT):
        self.root = Path(root)
        self.limit = limit
        self.index_file = self.root / "index.json"
        self.lock = threading.Lock()
        self.items: dict[str, dict] = {}
        self._reserved = 0  # 正在写入磁盘、尚未进 index 的字节数

    # ---- 磁盘 ----
    def _save_locked(self):
        payload = {"v": 1, "items": list(self.items.values())}
        tmp = self.index_file.with_name("index.json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.index_file)

    def _total_locked(self) -> int:
        return sum(int(item.get("size", 0)) for item in self.items.values())

    def load(self):
        """读索引；索引损坏时备份为 index.json.bad，文件本身不删。"""
        with self.lock:
            self.root.mkdir(parents=True, exist_ok=True)
            try:
                raw = json.loads(self.index_file.read_text(encoding="utf-8"))
            except FileNotFoundError:
                self.items = {}
                return
            except (OSError, ValueError, TypeError):
                try:
                    self.index_file.replace(self.root / "index.json.bad")
                except OSError:
                    pass
                self.items = {}
                return

            items: dict[str, dict] = {}
            for entry in raw.get("items", []):
                try:
                    blob_id = str(entry.get("blob_id", ""))
                    if not blob_id or Path(blob_id).name != blob_id:
                        continue
                    if not (self.root / blob_id).is_file():
                        continue
                    items[blob_id] = {
                        "blob_id": blob_id,
                        "name": str(entry.get("name") or "file.bin"),
                        "mime": str(entry.get("mime") or "application/octet-stream"),
                        "size": int(entry.get("size", 0)),
                        "sha256": str(entry.get("sha256") or ""),
                        "created": int(entry.get("created", 0)),
                        "delivered": [str(x) for x in entry.get("delivered", [])],
                    }
                except (TypeError, ValueError):
                    continue
            self.items = items
            if len(self.items) != len(raw.get("items", [])):
                self._save_locked()

    # ---- 查询 ----
    def get(self, blob_id: str) -> dict | None:
        with self.lock:
            entry = self.items.get(blob_id)
            if not entry:
                return None
            result = dict(entry)
            result["delivered"] = list(entry["delivered"])
            return result

    def path(self, blob_id: str) -> Path | None:
        with self.lock:
            if blob_id not in self.items:
                return None
            return self.root / blob_id

    def total_bytes(self) -> int:
        with self.lock:
            return self._total_locked()

    def summary(self) -> dict:
        with self.lock:
            items = []
            for entry in sorted(self.items.values(), key=lambda x: x.get("created", 0)):
                items.append({
                    "blob_id": entry["blob_id"],
                    "name": entry["name"],
                    "mime": entry["mime"],
                    "size": entry["size"],
                    "created": entry["created"],
                    "delivered_count": len(entry["delivered"]),
                })
            return {"items": items, "total_bytes": self._total_locked(), "limit": self.limit}

    def pending_for(self, dev_id: str) -> list[dict]:
        with self.lock:
            result = []
            for entry in sorted(self.items.values(), key=lambda x: x.get("created", 0)):
                if dev_id not in entry["delivered"]:
                    copy = dict(entry)
                    copy["delivered"] = list(entry["delivered"])
                    result.append(copy)
            return result

    # ---- 写入 ----
    def add(self, name: str, mime: str, data: bytes) -> dict:
        safe_name = Path(name).name or "file.bin"
        size = len(data)
        blob_id = "ob-" + time.strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:10]
        entry = {
            "blob_id": blob_id,
            "name": safe_name,
            "mime": mime or "application/octet-stream",
            "size": size,
            "sha256": hashlib.sha256(data).hexdigest(),
            "created": int(time.time()),
            "delivered": [],
        }
        with self.lock:
            if self._total_locked() + self._reserved + size > self.limit:
                raise OutboxFull(
                    f"待发送队列已满（{self.limit // 1024 // 1024} MB），"
                    f"请在控制台删除旧文件后再发")
            self._reserved += size
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            (self.root / blob_id).write_bytes(data)
        except Exception:
            with self.lock:
                self._reserved -= size
            raise
        with self.lock:
            self._reserved -= size
            self.items[blob_id] = entry
            self._save_locked()
        result = dict(entry)
        result["delivered"] = []
        return result

    def mark_delivered(self, blob_id: str, dev_id: str) -> bool:
        with self.lock:
            entry = self.items.get(blob_id)
            if not entry:
                return False
            if dev_id not in entry["delivered"]:
                entry["delivered"].append(dev_id)
                self._save_locked()
            return True

    def clear_delivered(self, blob_id: str) -> bool:
        with self.lock:
            entry = self.items.get(blob_id)
            if not entry:
                return False
            entry["delivered"] = []
            self._save_locked()
            return True

    def delete(self, blob_id: str) -> bool:
        with self.lock:
            entry = self.items.pop(blob_id, None)
            if not entry:
                return False
            try:
                (self.root / blob_id).unlink(missing_ok=True)
            except OSError:
                pass
            self._save_locked()
            return True
