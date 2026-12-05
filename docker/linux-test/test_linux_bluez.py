#!/usr/bin/env python3
"""Linux 模拟测试：私有 D-Bus + 假 org.bluez + 真 GATT 层闭环。

不需要真实蓝牙适配器。测试进程自己扮演 BlueZ：
- 导出 /org/bluez/hci0 的 GattManager1 / LEAdvertisingManager1
- 校验 Linux 中心通过 D-Bus 注册的 GATT 树和广播 UUID
- 调 StartNotify，再通过 WriteValue 发一帧 HELLO
- 从 PropertiesChanged 收齐下行帧，校验 HELLO_ACK

运行（容器内）：
    dbus-run-session -- python docker/linux-test/test_linux_bluez.py

测试发布包（不是仓库源码）：
    BLUELINK_SERVER_PY=/path/bluelink_server/server/linux/server.py \
    BLUELINK_PYTHON=/path/bluelink_server/runtime/bin/python3 \
    dbus-run-session -- python docker/linux-test/test_linux_bluez.py

单独构建：
    docker build -f docker/linux-test/Dockerfile -t bluelink-linux-test .
    docker run --rm bluelink-linux-test
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "shared"))
sys.path.insert(0, str(REPO / "server" / "shared"))
sys.path.insert(0, str(REPO / "server" / "linux"))

# 默认测仓库源码；设置这两个变量可测发布包里的 server.py 与自带运行时。
SERVER_PY = Path(os.environ.get(
    "BLUELINK_SERVER_PY", str(REPO / "server" / "linux" / "server.py")
))
SERVER_PYTHON = os.environ.get("BLUELINK_PYTHON", sys.executable)

from frame import HEADER, encode as frame_encode  # noqa: E402
from protocol import (  # noqa: E402
    PROTOCOL_VERSION, SERVICE_UUID, UPLINK_UUID, DOWNLINK_UUID,
)
import server as srv  # noqa: E402

from dbus_fast import BusType, Message, MessageType, NameFlag, Variant  # noqa: E402
from dbus_fast.aio import MessageBus  # noqa: E402
from dbus_fast.service import ServiceInterface, dbus_method  # noqa: E402

ADAPTER = "/org/bluez/hci0"
DEVICE = "/org/bluez/hci0/dev_TEST"
DEVICE2 = "/org/bluez/hci0/dev_TEST2"
APP = srv.APP_PATH
SERVICE = srv.SERVICE_PATH
UPLINK = srv.UPLINK_PATH
DOWNLINK = srv.DOWNLINK_PATH
ADV = srv.ADV_PATH
BUS_NAME = srv.BUS_NAME
MSG = srv.MSG


class FakeGattManager(ServiceInterface):
    def __init__(self, state: dict):
        super().__init__("org.bluez.GattManager1")
        self.state = state

    @dbus_method("RegisterApplication")
    async def register_application(self, app: "o", options: "a{sv}") -> "":
        self.state["app"] = app

    @dbus_method("UnregisterApplication")
    async def unregister_application(self, app: "o") -> "":
        self.state["unregistered_app"] = app


class FakeAdvertisingManager(ServiceInterface):
    def __init__(self, state: dict):
        super().__init__("org.bluez.LEAdvertisingManager1")
        self.state = state

    @dbus_method("RegisterAdvertisement")
    async def register_advertisement(self, adv: "o", options: "a{sv}") -> "":
        self.state["adv"] = adv

    @dbus_method("UnregisterAdvertisement")
    async def unregister_advertisement(self, adv: "o") -> "":
        self.state["unregistered_adv"] = adv


def unwrap(value):
    return getattr(value, "value", value)


async def call(
    bus: MessageBus, path: str, interface: str, member: str,
    signature: str = "", body: list | None = None,
) -> list:
    reply = await bus.call(Message(
        destination=BUS_NAME, path=path, interface=interface,
        member=member, signature=signature, body=body or [],
    ))
    if reply.message_type == MessageType.ERROR:
        detail = reply.body[0] if reply.body else ""
        raise AssertionError(f"{member} 失败：{reply.error_name}: {detail}")
    return reply.body


async def write_json(bus: MessageBus, msg: dict, msg_id: int, device: str = DEVICE):
    payload = json.dumps(msg, ensure_ascii=False).encode("utf-8")
    for frame in frame_encode(payload, msg_id, 512):
        await call(
            bus, UPLINK, "org.bluez.GattCharacteristic1", "WriteValue",
            "aya{sv}", [frame, {"device": Variant("o", device)}],
        )


async def get_props(bus: MessageBus, path: str, interface: str) -> dict:
    body = await call(bus, path, "org.freedesktop.DBus.Properties", "GetAll", "s", [interface])
    return {k: unwrap(v) for k, v in body[0].items()}


def start_server(log_path: Path) -> subprocess.Popen:
    env = os.environ.copy()
    env["BLUELINK_DBUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    env["BLUELINK_ADAPTER"] = ADAPTER
    log = log_path.open("wb")
    return subprocess.Popen(
        [SERVER_PYTHON, str(SERVER_PY)],
        stdout=log, stderr=subprocess.STDOUT, env=env,
    )


def read_log(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


async def wait_registered(proc: subprocess.Popen, state: dict, log_path: Path, timeout: float = 15.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        if state.get("app") and state.get("adv"):
            return
        if proc.poll() is not None:
            raise AssertionError(f"Linux 中心提前退出（code={proc.returncode}）：\n{read_log(log_path)}")
        await asyncio.sleep(0.1)
    raise AssertionError(f"Linux 中心 {timeout}s 内没有完成 GATT/广播注册：\n{read_log(log_path)}")


def stop_server(proc: subprocess.Popen):
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


async def check_gatt_tree(bus: MessageBus):
    body = await call(bus, APP, "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
    managed = body[0]
    assert SERVICE in managed, managed.keys()
    service_props = {k: unwrap(v) for k, v in managed[SERVICE]["org.bluez.GattService1"].items()}
    assert service_props["UUID"] == str(SERVICE_UUID), service_props
    assert service_props["Primary"] is True
    assert service_props["Characteristics"] == [UPLINK, DOWNLINK], service_props

    up = {k: unwrap(v) for k, v in managed[UPLINK]["org.bluez.GattCharacteristic1"].items()}
    down = {k: unwrap(v) for k, v in managed[DOWNLINK]["org.bluez.GattCharacteristic1"].items()}
    assert up["UUID"] == str(UPLINK_UUID), up
    assert "write" in up["Flags"], up
    assert down["UUID"] == str(DOWNLINK_UUID), down
    assert "notify" in down["Flags"], down
    print("PASS GATT 树：service + write/notify 两个特征，UUID 正确")


async def check_advertisement(bus: MessageBus):
    props = await get_props(bus, ADV, "org.bluez.LEAdvertisement1")
    assert props["Type"] == "peripheral", props
    assert str(SERVICE_UUID) in props["ServiceUUIDs"], props
    print(f"PASS 广播：Type=peripheral ServiceUUIDs={props['ServiceUUIDs']}")


async def collect_frames(bus: MessageBus, expected_type: str, timeout: float = 5.0) -> dict:
    frames: dict[int, dict[int, tuple[int, bytes]]] = {}
    result: dict[str, dict] = {}
    done = asyncio.Event()

    def on_message(msg: Message) -> bool:
        if msg.message_type != MessageType.SIGNAL:
            return False
        if msg.path != DOWNLINK or msg.member != "PropertiesChanged":
            return False
        if msg.interface != "org.freedesktop.DBus.Properties":
            return False
        if msg.body[0] != "org.bluez.GattCharacteristic1":
            return False
        value = msg.body[1].get("Value")
        if value is None:
            return False
        frame = bytes(value.value)
        if len(frame) < HEADER.size:
            return False
        mid, seq, count = HEADER.unpack_from(frame)
        frames.setdefault(mid, {})[seq] = (count, frame[HEADER.size:])
        parts = frames[mid]
        if len(parts) == next(iter(parts.values()))[0]:
            payload = b"".join(parts[i][1] for i in range(len(parts)))
            try:
                decoded = json.loads(payload.decode("utf-8"))
            except Exception:
                return False
            if decoded.get("type") == expected_type:
                result["msg"] = decoded
                done.set()
        return False

    bus.add_message_handler(on_message)
    try:
        await asyncio.wait_for(done.wait(), timeout)
    finally:
        bus.remove_message_handler(on_message)
    return result["msg"]


async def add_properties_match(bus: MessageBus):
    """D-Bus 广播信号只发给装了 match rule 的连接；add_message_handler 不会自动装。"""
    rule = (
        f"type='signal',sender='{BUS_NAME}',path='{DOWNLINK}',"
        "interface='org.freedesktop.DBus.Properties',member='PropertiesChanged'"
    )
    reply = await bus.call(Message(
        destination="org.freedesktop.DBus", path="/org/freedesktop/DBus",
        interface="org.freedesktop.DBus", member="AddMatch",
        signature="s", body=[rule],
    ))
    assert reply.message_type != MessageType.ERROR, reply.body


async def test_roundtrip(bus: MessageBus):
    await check_gatt_tree(bus)
    await check_advertisement(bus)
    await add_properties_match(bus)

    down_props = await get_props(bus, DOWNLINK, "org.bluez.GattCharacteristic1")
    assert down_props["Notifying"] is False, down_props
    await call(bus, DOWNLINK, "org.bluez.GattCharacteristic1", "StartNotify")
    down_props = await get_props(bus, DOWNLINK, "org.bluez.GattCharacteristic1")
    assert down_props["Notifying"] is True, down_props
    print("PASS StartNotify：Notifying=True")

    collector = asyncio.create_task(collect_frames(bus, MSG.HELLO_ACK))
    await asyncio.sleep(0.1)  # 让信号处理器先挂上

    hello = {
        "v": PROTOCOL_VERSION, "type": MSG.HELLO, "id": "hello-1",
        "src": "test-dev", "ts": int(time.time() * 1000),
        "data": {"app_ver": "test", "client_id": "test-dev", "name": "测试设备",
                 "caps": ["text", "file", "presence", "resume", "auth"]},
    }
    await write_json(bus, hello, 1)

    ack = await collector
    assert ack["type"] == MSG.HELLO_ACK, ack
    assert ack["dst"] == "test-dev", ack
    assert ack["data"]["server_name"] == "BlueLink", ack
    assert ack["data"]["auth"] in ("ok", "open"), ack
    print(f"PASS HELLO 上行 → HELLO_ACK 下行：dst={ack['dst']}")

    # 注册第二台设备，作为广播的接收方
    hello2 = {
        "v": PROTOCOL_VERSION, "type": MSG.HELLO, "id": "hello-2",
        "src": "test-dev2", "ts": int(time.time() * 1000),
        "data": {"app_ver": "test", "client_id": "test-dev2", "name": "测试设备2",
                 "caps": ["text", "file", "presence", "resume", "auth"]},
    }
    await write_json(bus, hello2, 2, device=DEVICE2)
    await asyncio.sleep(0.2)

    text_collector = asyncio.create_task(collect_frames(bus, MSG.TEXT))
    await asyncio.sleep(0.1)
    text = {
        "v": PROTOCOL_VERSION, "type": MSG.TEXT, "id": "text-1",
        "src": "test-dev", "ts": int(time.time() * 1000),
        "data": {"text": "hello linux"},
    }
    await write_json(bus, text, 3)
    delivered = await text_collector
    assert delivered["data"]["text"] == "hello linux", delivered
    print("PASS 文本上行 → 定向投递给另一台设备")

    await call(bus, DOWNLINK, "org.bluez.GattCharacteristic1", "StopNotify")
    down_props = await get_props(bus, DOWNLINK, "org.bluez.GattCharacteristic1")
    assert down_props["Notifying"] is False, down_props
    print("PASS StopNotify：Notifying=False")


async def test_missing_bluez():
    """没有 org.bluez 时必须给中文提示并退出 1，而不是挂死/裸异常。"""
    env = os.environ.copy()
    env["BLUELINK_DBUS_ADDRESS"] = os.environ["DBUS_SESSION_BUS_ADDRESS"]
    env["BLUELINK_ADAPTER"] = ADAPTER
    with tempfile.NamedTemporaryFile("wb", delete=False) as fh:
        out = Path(fh.name)
    try:
        proc = subprocess.run(
            [SERVER_PYTHON, str(SERVER_PY)],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env, timeout=15,
        )
        text = proc.stdout.decode("utf-8", errors="replace")
        assert proc.returncode == 1, f"期望退出码 1，实际 {proc.returncode}：\n{text}"
        assert "BlueLink 启动失败" in text, text
        assert "org.bluez" in text.lower(), text
        print("PASS 缺少 org.bluez：中文提示 + 退出码 1")
    finally:
        out.unlink(missing_ok=True)


async def main() -> int:
    if not os.environ.get("DBUS_SESSION_BUS_ADDRESS"):
        print("需要在私有 D-Bus 里运行：dbus-run-session -- python ...", file=sys.stderr)
        return 2

    bus = await MessageBus(bus_type=BusType.SESSION).connect()
    state: dict = {}
    gatt = FakeGattManager(state)
    adv_mgr = FakeAdvertisingManager(state)
    bus.export(ADAPTER, gatt)
    bus.export(ADAPTER, adv_mgr)
    reply = await bus.request_name("org.bluez", NameFlag.DO_NOT_QUEUE)
    assert reply.value in (1, 4), reply  # PRIMARY_OWNER / ALREADY_OWNER
    print(f"假 org.bluez 已就绪（总线 {os.environ['DBUS_SESSION_BUS_ADDRESS']}）")

    log_path = Path(tempfile.mkstemp(prefix="bluelink-linux-", suffix=".log")[1])
    proc = start_server(log_path)
    try:
        await wait_registered(proc, state, log_path)
        assert state["app"] == APP, state
        assert state["adv"] == ADV, state
        print(f"PASS 注册：GattManager1.RegisterApplication({APP}) + LEAdvertisingManager1")

        await test_roundtrip(bus)
    finally:
        stop_server(proc)
        print("---- Linux 中心日志 ----")
        print(read_log(log_path))
        log_path.unlink(missing_ok=True)

    # 释放 org.bluez，验证 Linux 中心的错误路径
    bus.unexport(ADAPTER, gatt)
    bus.unexport(ADAPTER, adv_mgr)
    await bus.release_name("org.bluez")
    await asyncio.sleep(0.2)
    await test_missing_bluez()

    bus.disconnect()
    print("Linux BlueZ 模拟测试全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
