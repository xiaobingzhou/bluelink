#!/usr/bin/env python3
"""BlueLink GUI 客户端入口（Windows / Linux 共用）。

配置 client/config.json：
{
  "target": "AA:BB:CC:DD:EE:FF",   // 服务端蓝牙地址
  "dev_id": "dev-xxxxxxxx",        // 留空则自动生成并写回
  "inbox": "inbox"                 // 收到文件的保存目录
}
"""

from __future__ import annotations

import json
import sys
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / "shared"))

from ui_tk import run  # noqa: E402


def load_config() -> dict:
    path = ROOT / "config.json"
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    if not cfg.get("dev_id"):
        cfg["dev_id"] = "dev-" + uuid.uuid4().hex[:8]
    cfg.setdefault("target", "")
    cfg.setdefault("inbox", str(ROOT / "inbox"))
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


def main() -> int:
    run(None, load_config())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
