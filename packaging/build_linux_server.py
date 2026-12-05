#!/usr/bin/env python3
"""Build a portable Linux server package (bundled CPython, no install).

Run on Linux (or inside Docker):
    python packaging/build_linux_server.py --tag vX.Y.Z \
        --python-tar build/linux-cache/python-linux.tar.gz \
        --out build/bluelink-server-vX.Y.Z-linux-x64.tar.gz

Wheel platform defaults to the current machine (`manylinux2014_aarch64`
on aarch64, otherwise `manylinux2014_x86_64`); override with
`--wheel-platform` when cross-assembling. Package label defaults to
`x64` / `arm64` via `--arch`.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import subprocess
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

REPO = Path(__file__).resolve().parent.parent
BUILD = REPO / "build"
LINUX = REPO / "server" / "linux"
SHARED = REPO / "shared"
SERVER_SHARED = REPO / "server" / "shared"
WEB_DIST = REPO / "client" / "web" / "dist"
VIEWER = REPO / "server" / "win" / "viewer.html"

_MACHINE = platform.machine().lower()
MACHINE = "aarch64" if _MACHINE in ("aarch64", "arm64") else "x86_64"
DEFAULT_ARCH = "arm64" if MACHINE == "aarch64" else "x64"
DEFAULT_WHEEL_PLATFORM = f"manylinux2014_{MACHINE}"

START = """#!/bin/sh
# BlueLink Linux Server - portable launcher (no Python install needed).
set -eu
cd "$(dirname "$0")"
exec ./runtime/bin/python3 server/linux/server.py "$@"
"""

README = """BlueLink Linux Server（免安装）
================================

1. 解压：
   tar -xzf bluelink-server-{tag}-linux-{arch}.tar.gz
   cd bluelink_server

2. 前置条件（只依赖系统蓝牙，不需要 Python/Node）：
   - Linux {machine}
   - BlueZ + D-Bus 已安装（Debian/Ubuntu: sudo apt install bluez dbus）
   - 注册 GATT/广播通常需要 root 或 CAP_NET_ADMIN

3. 启动：
   ./start.sh
   本机入口：
     https://localhost:9443/         网页客户端（连另一台 BlueLink 设备）
     https://localhost:9443/console  本机控制台（发文本/文件、看消息）
   手机访问控制台显示的局域网地址（同一 Wi-Fi，仅用于加载页面），
   手机打开 / 会自动得到网页客户端。
   注意：Windows 包与此处不同——Windows 本机 / 是控制台，客户端在 /app。
   本机浏览器一般扫不到本机自己发出的 BLE 广播，给自己发消息用 /console。

4. 自检：
   ./start.sh --doctor

5. 常用参数：
   ./start.sh --port 9444
   ./start.sh --adapter /org/bluez/hci1

数据目录在 server/linux/（inbox/outbox/certs/state.json）。
日志在 server/linux/server.log；约 1MB 自动轮转为 server.log.1，最多两个文件。
文本和文件只走蓝牙；Wi-Fi 只用于加载 PWA/控制台。
"""


def log(msg: str) -> None:
    print(f"[build_linux_server] {msg}", flush=True)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, **kwargs)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", default="dev")
    parser.add_argument("--python-tar", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--index-url", default="https://pypi.tuna.tsinghua.edu.cn/simple")
    parser.add_argument("--stage", default="/tmp/bluelink-server-stage")
    parser.add_argument("--arch", default=DEFAULT_ARCH, choices=("x64", "arm64"),
                        help="包名/README 里的架构标签，默认当前机器")
    parser.add_argument("--wheel-platform", default=DEFAULT_WHEEL_PLATFORM,
                        help="pip download 的平台标签，默认当前机器")
    parser.add_argument("--pip-python", default="",
                        help="交叉构建时用于 pip download/install 的本机 Python；"
                             "默认用包内 runtime 的 python3（需能在本机执行）")
    args = parser.parse_args()

    py_tar = Path(args.python_tar).resolve()
    out = Path(args.out).resolve()
    stage = Path(args.stage).resolve()
    if not py_tar.exists():
        raise SystemExit(f"缺少 Python 运行时压缩包：{py_tar}")
    if not (WEB_DIST / "index.html").exists():
        raise SystemExit("缺少 client/web/dist，请先在 client/web 执行 npm run build")

    shutil.rmtree(stage, ignore_errors=True)
    root = stage / "bluelink_server"
    root.mkdir(parents=True)
    log(f"解压 Python 运行时到 {root / 'runtime'}")
    with tarfile.open(py_tar) as zf:
        zf.extractall(stage, filter="fully_trusted")
    (stage / "python").rename(root / "runtime")
    runtime = root / "runtime"

    log(f"安装 Linux 依赖（{args.wheel_platform} / glibc 2.17 兼容轮子）")
    wheels = Path("/tmp/bluelink-linux-wheels")
    shutil.rmtree(wheels, ignore_errors=True)
    wheels.mkdir(parents=True)
    # 交叉构建（如 x86_64 上打 arm64 包）时，runtime 里的 Python 无法在本机执行，
    # 用 --pip-python 指定的本机 Python 下载 wheel，再 --target 装进 runtime 的 site-packages。
    pip_python = args.pip_python or str(runtime / "bin" / "python3")
    cross = bool(args.pip_python)
    site_packages = runtime / "lib" / "python3.12" / "site-packages"
    run([pip_python, "-m", "pip", "download",
         "--no-cache-dir", "--disable-pip-version-check",
         "--only-binary=:all:", "--platform", args.wheel_platform,
         "--python-version", "3.12", "--implementation", "cp",
         "--abi", "cp312", "--abi", "abi3", "--abi", "none",
         "--index-url", args.index_url,
         "-d", str(wheels), "-r", str(LINUX / "requirements.txt")])
    install_cmd = [pip_python, "-m", "pip", "install",
                   "--no-cache-dir", "--disable-pip-version-check",
                   "--no-index", "--find-links", str(wheels)]
    if cross:
        # pip 会按本机平台过滤 wheel；交叉安装时必须显式指定目标平台/ABI。
        install_cmd += ["--target", str(site_packages),
                        "--only-binary=:all:",
                        "--platform", args.wheel_platform,
                        "--python-version", "3.12",
                        "--implementation", "cp",
                        "--abi", "cp312", "--abi", "abi3", "--abi", "none"]
    install_cmd += ["-r", str(LINUX / "requirements.txt")]
    run(install_cmd)

    log("复制服务端源码")
    for target_rel, source in (
        ("server/linux/server.py", LINUX / "server.py"),
        ("server/linux/README.md", LINUX / "README.md"),
        ("server/win/viewer.html", VIEWER),
    ):
        target = root / target_rel
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
    for name in ("shared", "server/shared"):
        target = root / name
        target.mkdir(parents=True, exist_ok=True)
        source_dir = SHARED if name == "shared" else SERVER_SHARED
        for path in source_dir.glob("*.py"):
            shutil.copy2(path, target / path.name)
    shutil.copytree(WEB_DIST, root / "client" / "web" / "dist")

    (root / "start.sh").write_text(START, encoding="utf-8")
    os.chmod(root / "start.sh", 0o755)
    (root / "README.txt").write_text(
        README.format(tag=args.tag, arch=args.arch,
                      machine="aarch64" if args.arch == "arm64" else "x86_64"),
        encoding="utf-8",
    )
    (root / "VERSION.txt").write_text(
        f"BlueLink Linux Server {args.tag}\n"
        f"built {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S UTC}\n",
        encoding="utf-8",
    )

    for cache in root.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    for path in (root / "server/linux/inbox", root / "server/linux/outbox",
                 root / "server/linux/certs", root / "server/linux/transfers"):
        shutil.rmtree(path, ignore_errors=True)

    if cross:
        log("冒烟：跳过（交叉构建，runtime 的 Python 无法在本机执行）")
    else:
        log("冒烟：导入依赖")
        run([str(runtime / "bin" / "python3"), "-c",
             "import dbus_fast, cryptography, qrcode; print('deps ok')"])

    out.parent.mkdir(parents=True, exist_ok=True)
    log(f"打包 {out}")
    run(["tar", "-czf", str(out), "-C", str(stage), "bluelink_server"])
    log(f"完成：{out}（{out.stat().st_size / 1024 / 1024:.1f} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
