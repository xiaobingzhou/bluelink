#!/usr/bin/env python3
"""Build a portable Linux GUI client package (bundled CPython + Tk).

Run on Linux (or inside Docker):
    python packaging/build_linux_client.py --tag vX.Y.Z \
        --python-tar build/linux-cache/python-linux.tar.gz \
        --out build/bluelink-client-vX.Y.Z-linux-x64.tar.gz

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
CLIENT = REPO / "client"
SHARED = REPO / "shared"
CLIENT_FILES = ("client.py", "core.py", "ui_tk.py", "transport_bluez.py",
                "requirements-linux.txt")

_MACHINE = platform.machine().lower()
MACHINE = "aarch64" if _MACHINE in ("aarch64", "arm64") else "x86_64"
DEFAULT_ARCH = "arm64" if MACHINE == "aarch64" else "x64"
DEFAULT_WHEEL_PLATFORM = f"manylinux2014_{MACHINE}"

START = """#!/bin/sh
# BlueLink Linux Client - portable launcher (no Python install needed).
set -eu
cd "$(dirname "$0")"
export PYTHONPATH="$PWD/shared:${PYTHONPATH:-}"
exec ./runtime/bin/python3 client/client.py "$@"
"""

README = """BlueLink Linux Client（免安装）
================================

1. 解压：
   tar -xzf bluelink-client-{tag}-linux-{arch}.tar.gz
   cd bluelink_client

2. 前置条件：
   - Linux {machine} 桌面环境（需要 X11/Wayland 显示）
   - BlueZ + D-Bus（Debian/Ubuntu: sudo apt install bluez dbus）
   - 蓝牙适配器；同一块适配器不能同时跑服务端和客户端

3. 启动：
   ./start.sh

4. 自检：
   ./start.sh --doctor

首次使用：在窗口里点「扫描」选择 BlueLink 服务端，或手动填蓝牙 MAC。
配置与收件箱在 client/ 下（config.json / inbox/）。
日志在 client/client.log（约 1MB 轮转为 .1，最多两个文件）。
数据只走蓝牙；不需要安装 Python/Node，也不需要 HTTPS 证书。
"""


def log(msg: str) -> None:
    print(f"[build_linux_client] {msg}", flush=True)


def run(cmd: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(cmd, check=True, **kwargs)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--tag", default="dev")
    parser.add_argument("--python-tar", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--index-url", default="https://pypi.tuna.tsinghua.edu.cn/simple")
    parser.add_argument("--stage", default="/tmp/bluelink-client-stage")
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

    shutil.rmtree(stage, ignore_errors=True)
    root = stage / "bluelink_client"
    root.mkdir(parents=True)
    log(f"解压 Python 运行时到 {root / 'runtime'}")
    with tarfile.open(py_tar) as zf:
        zf.extractall(stage, filter="fully_trusted")
    (stage / "python").rename(root / "runtime")
    runtime = root / "runtime"

    log(f"安装 Linux 客户端依赖（{args.wheel_platform}）")
    wheels = Path("/tmp/bluelink-client-wheels")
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
         "-d", str(wheels), "-r", str(CLIENT / "requirements-linux.txt")])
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
    install_cmd += ["-r", str(CLIENT / "requirements-linux.txt")]
    run(install_cmd)

    log("复制客户端源码")
    client_dir = root / "client"
    client_dir.mkdir()
    for name in CLIENT_FILES:
        shutil.copy2(CLIENT / name, client_dir / name)
    shared_dir = root / "shared"
    shared_dir.mkdir()
    for path in SHARED.glob("*.py"):
        shutil.copy2(path, shared_dir / path.name)

    (root / "start.sh").write_text(START, encoding="utf-8")
    os.chmod(root / "start.sh", 0o755)
    (root / "README.txt").write_text(
        README.format(tag=args.tag, arch=args.arch,
                      machine="aarch64" if args.arch == "arm64" else "x86_64"),
        encoding="utf-8",
    )
    (root / "VERSION.txt").write_text(
        f"BlueLink Linux Client {args.tag}\n"
        f"built {datetime.now(timezone.utc):%Y-%m-%d %H:%M:%S UTC}\n",
        encoding="utf-8",
    )

    for cache in root.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    shutil.rmtree(root / "client" / "inbox", ignore_errors=True)
    (root / "client" / "config.json").unlink(missing_ok=True)

    if cross:
        log("冒烟：跳过（交叉构建，runtime 的 Python 无法在本机执行）")
    else:
        log("冒烟：Tk / dbus-fast / ui 导入")
        run([str(runtime / "bin" / "python3"), "-c",
             "import tkinter, dbus_fast; print('deps ok', tkinter.TkVersion)"])
        run([str(runtime / "bin" / "python3"), "-c", "import ui_tk; print('ui ok')"],
            cwd=root, env={**os.environ, "PYTHONPATH": f"{root}/shared:{root}/client"})

    out.parent.mkdir(parents=True, exist_ok=True)
    log(f"打包 {out}")
    run(["tar", "-czf", str(out), "-C", str(stage), "bluelink_client"])
    log(f"完成：{out}（{out.stat().st_size / 1024 / 1024:.1f} MB）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
