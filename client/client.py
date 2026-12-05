#!/usr/bin/env python3
"""BlueLink GUI 客户端入口（Windows / Linux 共用）。

配置 client/config.json：
{
  "target": "AA:BB:CC:DD:EE:FF",   // 上次连接的服务端蓝牙地址
  "dev_id": "dev-xxxxxxxx",        // 留空则自动生成并写回
  "name": "我的设备-xxxx",
  "inbox": "inbox",                // 收到文件的保存目录
  "servers": []                    // 扫描/连接过的服务端（多服务端记忆）
}

命令行：
    python client.py            打开 GUI
    python client.py --doctor   自检配置、蓝牙扫描，不打开 GUI
"""

from __future__ import annotations

import asyncio
import json
import sys
import traceback
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT.parent / "shared"))

from ui_tk import run  # noqa: E402
from logutil import append_log  # noqa: E402

CLIENT_LOG = ROOT / "client.log"


def save_config(cfg: dict) -> None:
    (ROOT / "config.json").write_text(
        json.dumps(cfg, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def load_config() -> dict:
    path = ROOT / "config.json"
    try:
        cfg = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = {}
    if not cfg.get("dev_id"):
        cfg["dev_id"] = "dev-" + uuid.uuid4().hex[:8]
    cfg.setdefault("name", "我的设备-" + cfg["dev_id"][-4:])
    cfg.setdefault("target", "")
    cfg.setdefault("inbox", str(ROOT / "inbox"))
    cfg.setdefault("servers", [])
    cfg.setdefault("token", "")
    cfg.setdefault("schema_version", 1)
    save_config(cfg)
    return cfg


def _scan(timeout: float):
    if sys.platform == "win32":
        from transport_winrt import WinRTTransport
        return WinRTTransport().discover(timeout)
    from transport_bluez import BlueZTransport
    return BlueZTransport().discover(timeout)


def doctor(cfg: dict) -> int:
    print("BlueLink 客户端 doctor")
    print("-" * 56)
    print(f"配置: {ROOT / 'config.json'}")
    print(f"设备: {cfg.get('name')}  ({cfg.get('dev_id')})")
    print(f"目标: {cfg.get('target') or '（未设置，可扫描选择）'}")
    print(f"上次服务端: {len(cfg.get('servers') or [])} 个")
    inbox = Path(cfg.get("inbox") or ROOT / "inbox")
    try:
        inbox.mkdir(parents=True, exist_ok=True)
        probe = inbox / ".doctor"
        probe.write_bytes(b"ok")
        probe.unlink()
        print(f"收件箱: [OK] 可写  {inbox}")
    except OSError as exc:
        print(f"收件箱: [X] 不可写  {inbox}\n   {exc}")
        return 1

    target = str(cfg.get("target") or "").replace(":", "").replace("-", "")
    if target and (len(target) != 12 or any(c not in "0123456789abcdefABCDEF" for c in target)):
        print("目标地址: [X] 格式不对（应为 12 位十六进制，如 AA:BB:CC:DD:EE:FF）")
        return 1
    if target:
        print("目标地址: [OK] 格式正确")

    print("蓝牙扫描: 正在搜索 8 秒…")
    try:
        found = asyncio.run(_scan(8.0))
    except Exception as exc:
        print(f"蓝牙扫描: [X] {exc}")
        print("  可手动填写服务端蓝牙地址，或检查系统蓝牙是否已打开。")
        return 1
    if not found:
        print("蓝牙扫描: [!] 没有发现 BlueLink 服务端")
        print("  确认服务端已启动、BLE 广播正常；仍可手动填写地址连接。")
        return 0
    print(f"蓝牙扫描: [OK] 发现 {len(found)} 个服务端")
    for item in found:
        label = item.get("short_name") or item.get("name") or "(未命名)"
        print(f"  {label:16} {item.get('address', ''):18} {item.get('rssi', '?')} dBm")
    print("\n把上面的地址填进「服务端地址」，或直接在对话框里选择。")
    return 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    append_log(CLIENT_LOG, f"启动: {' '.join(sys.argv)}")
    cfg = load_config()
    if "--doctor" in argv:
        code = doctor(cfg)
        append_log(CLIENT_LOG, f"doctor 退出码: {code}")
        return code
    try:
        run(cfg)
    except Exception:
        append_log(CLIENT_LOG, "未捕获异常:\n" + traceback.format_exc())
        raise
    append_log(CLIENT_LOG, "客户端退出")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
