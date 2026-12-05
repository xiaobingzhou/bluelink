#!/usr/bin/env python3
"""广播注册失败降级测试：假 org.bluez 的 RegisterAdvertisement 始终失败，
验证 Linux 中心不退出，控制台继续可用，并在 /api/status 暴露失败原因。

运行：
    dbus-run-session -- python docker/linux-test/test_linux_adv_failure.py
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "shared"))
sys.path.insert(0, str(REPO / "server" / "shared"))
sys.path.insert(0, str(REPO / "server" / "linux"))

import server as srv  # noqa: E402

from dbus_fast import BusType, DBusError, Message, MessageType, NameFlag  # noqa: E402
from dbus_fast.aio import MessageBus  # noqa: E402
from dbus_fast.service import ServiceInterface, dbus_method  # noqa: E402

ADAPTER = "/org/bluez/hci0"
SERVER_PY = Path(os.environ.get(
    "BLUELINK_SERVER_PY", str(REPO / "server" / "linux" / "server.py")
))
SERVER_PYTHON = os.environ.get("BLUELINK_PYTHON", sys.executable)


class FakeGattManager(ServiceInterface):
    def __init__(self):
        super().__init__("org.bluez.GattManager1")

    @dbus_method("RegisterApplication")
    async def register_application(self, app: "o", options: "a{sv}") -> "":
        pass


class FailingAdvertisingManager(ServiceInterface):
    def __init__(self, state: dict):
        super().__init__("org.bluez.LEAdvertisingManager1")
        self.state = state

    @dbus_method("RegisterAdvertisement")
    async def register_advertisement(self, adv: "o", options: "a{sv}") -> "":
        self.state["attempts"] = self.state.get("attempts", 0) + 1
        if self.state.get("fail", True):
            raise DBusError("org.bluez.Error.Failed", "Failed to register advertisement")


def read_log(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def stop_server(proc: subprocess.Popen):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


async def main() -> int:
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        print("需要在私有 D-Bus 里运行", file=sys.stderr)
        return 2

    bus = await MessageBus(bus_type=BusType.SESSION).connect()
    state: dict = {"attempts": 0}
    gatt = FakeGattManager()
    adv_mgr = FailingAdvertisingManager(state)
    bus.export(ADAPTER, gatt)
    bus.export(ADAPTER, adv_mgr)
    reply = await bus.request_name("org.bluez", NameFlag.DO_NOT_QUEUE)
    assert reply.value in (1, 4), reply

    log_path = Path(tempfile.mkstemp(prefix="bluelink-adv-fail-", suffix=".log")[1])
    env = os.environ.copy()
    env["BLUELINK_DBUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    env["BLUELINK_ADAPTER"] = ADAPTER
    log = log_path.open("wb")
    proc = subprocess.Popen(
        [SERVER_PYTHON, str(SERVER_PY)],
        stdout=log, stderr=subprocess.STDOUT, env=env,
    )
    try:
        deadline = time.time() + 15
        while time.time() < deadline and proc.poll() is None:
            text = read_log(log_path)
            if "等待设备连接" in text:
                break
            await asyncio.sleep(0.1)

        text = read_log(log_path)
        assert proc.poll() is None, f"广播失败后中心退出（code={proc.returncode}）：\n{text}"
        assert state["attempts"] == 3, f"期望重试 3 次，实际 {state['attempts']}：\n{text}"
        for expected in ("BLE 广播未启动", "中心继续运行", "等待设备连接",
                         "org.bluez.Error.Failed"):
            assert expected in text, f"日志缺少 {expected!r}：\n{text}"
        print(f"PASS 广播失败降级：重试 {state['attempts']} 次，中心仍在运行")

        req = urllib.request.Request("https://localhost:9443/api/messages")
        import ssl
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        with urllib.request.urlopen(req, context=ctx, timeout=5) as resp:
            snap = json.loads(resp.read().decode("utf-8"))
        server = snap["server"]
        assert server["ble_status"] == "failed", server
        assert "org.bluez.Error.Failed" in server["ble_error"], server
        assert snap["advertising"] is False, snap
        assert "org.bluez.Error.Failed" in snap["ble_error"], snap
        print("PASS /api/messages 暴露 ble_status=failed、advertising=false 与失败原因")

        # 模拟 BlueZ 释放广播（设备连接占用/适配器重启）后自动重注册
        state["fail"] = False
        owner = await bus.call(Message(
            destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
            interface="org.freedesktop.DBus", member="GetNameOwner",
            signature="s", body=[srv.BUS_NAME],
        ))
        assert owner.message_type != MessageType.ERROR, owner
        reply = await bus.call(Message(
            destination=owner.body[0], path=srv.ADV_PATH,
            interface="org.bluez.LEAdvertisement1", member="Release",
        ))
        assert reply.message_type != MessageType.ERROR, reply
        deadline = time.time() + 15
        while time.time() < deadline:
            text = read_log(log_path)
            if "BLE 广播已启动（重新注册）" in text:
                break
            await asyncio.sleep(0.1)
        assert "BLE 广播已启动（重新注册）" in text, text
        with urllib.request.urlopen(req, context=ctx, timeout=5) as resp:
            snap = json.loads(resp.read().decode("utf-8"))
        assert snap["server"]["ble_status"] == "ok", snap
        assert snap["advertising"] is True, snap
        print("PASS 广播被释放后自动重注册，状态恢复 ok")
    finally:
        stop_server(proc)
        log.close()
        print("---- Linux 中心日志 ----")
        print(read_log(log_path))
        log_path.unlink(missing_ok=True)

    bus.unexport(ADAPTER, gatt)
    bus.unexport(ADAPTER, adv_mgr)
    await bus.release_name("org.bluez")
    bus.disconnect()
    print("广播失败降级测试全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
