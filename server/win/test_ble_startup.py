"""用假 WinRT GATT 模拟 BLE 启动失败，不需要真实蓝牙。

覆盖：
1. advertise-error：start_advertising 抛 WinError 316 → 中心继续提供控制台
2. probe-error：预检发现适配器不支持外设广播 → 不进 GATT
3. ok：假广播成功 → advertising=true
4. single-instance：第二个中心提示后退出，第一个日志不被清空

运行（在 server/win/ 目录）：
    uv run python test_ble_startup.py

测试使用独立命名 mutex（BLUELINK_MUTEX），可以和正在运行的真实中心并存。
测试文件不会进发布包（build_server.py 只复制运行所需文件）。
"""

from __future__ import annotations

import asyncio
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace

CENTER = Path(__file__).resolve().parent
STATIC = CENTER.parent.parent / "client" / "web" / "dist"


class FakeCharacteristic:
    def __init__(self):
        self.write_cb = None
        self.sub_cb = None
        self.subscribed_clients = []
        self.max_notification_size = 20

    def add_write_requested(self, cb):
        self.write_cb = cb

    def add_subscribed_clients_changed(self, cb):
        self.sub_cb = cb


class FakeService:
    uplink_uuid = None

    def __init__(self, provider):
        self.provider = provider

    async def create_characteristic_async(self, uuid, params):
        char = FakeCharacteristic()
        if str(uuid) == str(self.uplink_uuid):
            self.provider.up = char
        else:
            self.provider.down = char
        return SimpleNamespace(characteristic=char)


class FakeProvider:
    mode = "ok"

    def __init__(self):
        self.service = FakeService(self)
        self.advertisement_status = 0
        self.up = None
        self.down = None

    def start_advertising(self, adv):
        if self.mode == "advertise-error":
            exc = OSError(316, "设备不支持命令功能")
            exc.winerror = 316
            raise exc
        self.advertisement_status = 2

    def stop_advertising(self):
        self.advertisement_status = 0


class FakeGattServiceProvider:
    error = None

    @classmethod
    async def create_async(cls, uuid):
        return SimpleNamespace(error=cls.error, service_provider=FakeProvider())


def install_fakes(server, mode: str) -> None:
    FakeProvider.mode = mode
    FakeService.uplink_uuid = server.UPLINK_UUID
    FakeGattServiceProvider.error = server.BluetoothError.SUCCESS
    server.GattServiceProvider = FakeGattServiceProvider

    async def fake_probe():
        if mode == "probe-error":
            return "模拟：蓝牙适配器不支持 BLE 外设（广播）角色"
        return None

    server.probe_bluetooth = fake_probe


def serve(mode: str, port: int) -> int:
    import server  # 延迟导入，确保父进程没有 winrt 也能启动测试脚本

    install_fakes(server, mode)
    args = server.parse_args(
        [
            "--port", str(port),
            "--static", str(STATIC),
            "--cert", str(CENTER / "_missing_cert.pem"),
            "--key", str(CENTER / "_missing_key.pem"),
        ]
    )
    return asyncio.run(server.main(args))


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def http_get(port: int, path: str) -> tuple[int, bytes]:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}{path}", timeout=2) as r:
        return r.status, r.read()


def wait_ready(proc: subprocess.Popen, port: int, timeout: float = 20.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if proc.poll() is not None:
            out = proc.stdout.read() if proc.stdout else ""
            raise AssertionError(f"中心提前退出（code={proc.returncode}）:\n{out}")
        try:
            status, body = http_get(port, "/api/messages")
            if status == 200:
                return json.loads(body.decode("utf-8"))
        except Exception:
            pass
        time.sleep(0.2)
    raise AssertionError(f"中心在 {timeout}s 内没有就绪（port={port}）")


def start_child(mode: str, port: int) -> subprocess.Popen:
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["BLUELINK_MUTEX"] = "Local\\BlueLinkCenterTest"
    return subprocess.Popen(
        [sys.executable, str(Path(__file__).resolve()), "--serve", mode, "--port", str(port)],
        cwd=str(CENTER),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def stop_child(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def test_scenario(mode: str, advertising: bool, error_text: str | None) -> None:
    port = free_port()
    proc = start_child(mode, port)
    try:
        snap = wait_ready(proc, port)
        assert snap.get("advertising") is advertising, snap
        if error_text:
            err = snap.get("ble_error") or ""
            assert error_text in err, err
        else:
            assert not snap.get("ble_error"), snap
        status, body = http_get(port, "/console")
        assert status == 200 and b"BlueLink" in body, status
        # 失败模式下进程必须还活着，控制台必须能继续响应
        assert proc.poll() is None, f"{mode} 中心退出了"
        print(f"PASS {mode}: advertising={advertising} ble_error={snap.get('ble_error')!r}")
    finally:
        stop_child(proc)


def test_single_instance() -> None:
    port_a = free_port()
    proc_a = start_child("probe-error", port_a)
    try:
        wait_ready(proc_a, port_a)

        port_b = free_port()
        proc_b = start_child("probe-error", port_b)
        try:
            out, _ = proc_b.communicate(timeout=10)
        except subprocess.TimeoutExpired:
            stop_child(proc_b)
            raise AssertionError("第二个中心没有退出")
        assert proc_b.returncode != 0, out
        assert "已有一个 BlueLink" in out, out
        assert proc_a.poll() is None, "第一个中心被误杀"

        snap = wait_ready(proc_a, port_a, timeout=5)
        assert snap.get("advertising") is False
        log_text = (CENTER / "server.log").read_text(encoding="utf-8")
        assert "BLE 广播未启动" in log_text, "第二个实例清空了第一个的日志"
        print("PASS single-instance: 第二个实例退出，第一个继续运行")
    finally:
        stop_child(proc_a)


def main() -> int:
    argv = sys.argv[1:]
    if argv and argv[0] == "--serve":
        return serve(argv[1], int(argv[3]))

    print("== 假 GATT 测试（不需要真实蓝牙）==")
    test_scenario("probe-error", advertising=False, error_text="外设")
    test_scenario("advertise-error", advertising=False, error_text="316")
    test_scenario("ok", advertising=True, error_text=None)
    test_single_instance()
    print("全部通过")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
