#!/usr/bin/env python3
"""组装 BlueLink Windows x64 GUI 客户端免安装包。

产物结构：
    bluelink_client/
      start.bat  README.txt  VERSION.txt
      runtime/    CPython embeddable + winrt + Tcl/Tk
      client/     client.py / core.py / transport_winrt.py / ui_tk.py
      shared/     protocol.py / frame.py / blob.py / message.py

不需要证书，不需要 cryptography，不需要管理员权限。

用法（仓库根目录）：
    python packaging/build_client.py --tag vX.Y.Z \
      --out build/bluelink-client-vX.Y.Z-windows-x64.zip \
      --index-url https://pypi.tuna.tsinghua.edu.cn/simple
"""

from __future__ import annotations

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from datetime import datetime, timezone

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACK = REPO / "packaging" / "client"
CLIENT = REPO / "client"
SHARED = REPO / "shared"
BUILD = REPO / "build"

CLIENT_FILES = (
    "client.py", "core.py", "transport_winrt.py", "transport_bluez.py", "ui_tk.py",
)
SHARED_FILES = ("protocol.py", "frame.py", "models.py", "logutil.py")

EMBED_URLS = (
    "https://registry.npmmirror.com/-/binary/python/{ver}/python-{ver}-embed-amd64.zip",
    "https://mirrors.huaweicloud.com/python/{ver}/python-{ver}-embed-amd64.zip",
    "https://www.python.org/ftp/python/{ver}/python-{ver}-embed-amd64.zip",
)
FORBIDDEN_SUFFIXES = {".pem", ".pfx", ".key"}
FORBIDDEN_DIRS = {"certs", "__pycache__", ".venv", "inbox", "outbox", "node_modules"}


def log(msg: str) -> None:
    print(f"[build_client] {msg}", flush=True)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def valid_embeddable(path: Path) -> bool:
    try:
        with zipfile.ZipFile(path) as zf:
            names = set(zf.namelist())
        return {"python.exe", "python312.zip"}.issubset(names)
    except (OSError, zipfile.BadZipFile):
        return False


def download(url: str, dest: Path) -> None:
    log(f"下载 {url}")
    req = urllib.request.Request(url, headers={"User-Agent": "bluelink-build/1.0"})
    tmp = dest.with_suffix(dest.suffix + ".part")
    with urllib.request.urlopen(req, timeout=120) as resp, tmp.open("wb") as fh:
        shutil.copyfileobj(resp, fh)
    os.replace(tmp, dest)


def get_embeddable(version: str, force: bool) -> Path:
    cache = BUILD / "cache" / f"python-{version}-embed-amd64.zip"
    cache.parent.mkdir(parents=True, exist_ok=True)
    if cache.exists() and not force and valid_embeddable(cache):
        log(f"使用缓存运行时 {cache}")
        return cache
    errors: list[str] = []
    for template in EMBED_URLS:
        url = template.format(ver=version)
        try:
            download(url, cache)
            if valid_embeddable(cache):
                log(f"运行时下载完成（{cache.stat().st_size / 1024 / 1024:.1f} MB）")
                return cache
            errors.append(f"{url}: 压缩包内容不完整")
        except Exception as exc:
            errors.append(f"{url}: {exc}")
            cache.unlink(missing_ok=True)
    raise SystemExit("无法下载 Python embeddable 运行时：\n  " + "\n  ".join(errors))


def get_wheels(requirements: Path, index_url: str | None, force: bool) -> Path:
    wheels = BUILD / "wheels-client"
    stamp = wheels / ".requirements.sha256"
    digest = sha256(requirements)
    reusable = (
        not force and stamp.exists()
        and stamp.read_text(encoding="utf-8").strip() == digest
        and any(wheels.glob("*.whl"))
    )
    if reusable:
        log(f"使用缓存 wheels（{len(list(wheels.glob('*.whl')))} 个）")
        return wheels
    shutil.rmtree(wheels, ignore_errors=True)
    wheels.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable, "-m", "pip", "download", "--no-deps",
        "--only-binary=:all:", "--platform", "win_amd64",
        "--python-version", "3.12", "--implementation", "cp",
        "--abi", "cp312", "--abi", "abi3", "--abi", "none",
        "--disable-pip-version-check", "-d", str(wheels), "-r", str(requirements),
    ]
    if index_url:
        cmd.extend(["--index-url", index_url])
    log("下载 Windows wheels ...")
    subprocess.run(cmd, check=True)
    stamp.write_text(digest + "\n", encoding="utf-8")
    return wheels


def install_wheel(wheel: Path, target: Path) -> None:
    with zipfile.ZipFile(wheel) as zf:
        for member in zf.infolist():
            if member.is_dir():
                continue
            parts = member.filename.split("/")
            if len(parts) > 1 and parts[0].endswith(".data"):
                if parts[1] not in ("purelib", "platlib"):
                    continue
                parts = parts[2:]
            dest = target.joinpath(*parts)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(member))


def bundle_tcl_tk(runtime: Path) -> None:
    """从构建环境的 CPython 3.12 复制 Tcl/Tk 运行时（版本必须与 embeddable 一致）。"""
    base = Path(sys.base_prefix)
    src_tkinter = base / "Lib" / "tkinter"
    src_dlls = base / "DLLs"
    src_tcl = base / "tcl"
    required = [
        src_tkinter / "__init__.py", src_dlls / "_tkinter.pyd",
        src_dlls / "tcl86t.dll", src_dlls / "tk86t.dll",
        src_tcl / "tcl8.6", src_tcl / "tk8.6",
    ]
    missing = [str(p) for p in required if not p.exists()]
    if missing:
        raise SystemExit("构建环境缺少 Tcl/Tk，请先安装完整 CPython 3.12：\n  " + "\n  ".join(missing))

    shutil.copytree(
        src_tkinter, runtime / "Lib" / "tkinter",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    # tcl86t.dll 依赖 zlib1.dll；_tkinter.pyd 依赖 tcl86t/tk86t。
    for name in ("_tkinter.pyd", "tcl86t.dll", "tk86t.dll", "zlib1.dll"):
        shutil.copy2(src_dlls / name, runtime / name)
    (runtime / "tcl").mkdir(parents=True, exist_ok=True)
    for name in ("tcl8.6", "tk8.6"):
        shutil.copytree(
            src_tcl / name, runtime / "tcl" / name,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
    log("Tcl/Tk 运行时已打包")


def check_package(root: Path) -> None:
    required = (
        "start.bat", "README.txt", "VERSION.txt",
        "runtime/python.exe", "runtime/_tkinter.pyd", "runtime/tcl/tcl8.6",
        "client/client.py", "client/core.py", "shared/protocol.py",
        "shared/logutil.py",
    )
    missing = [name for name in required if not (root / name).exists()]
    if missing:
        raise SystemExit("打包缺少文件：" + ", ".join(missing))

    smoke = "import protocol, core, transport_winrt;print('import ok')"
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    proc = subprocess.run(
        [str(root / "runtime" / "python.exe"), "-c", smoke],
        capture_output=True, text=True, timeout=90, env=env,
    )
    if proc.returncode != 0:
        raise SystemExit(
            "包内 Python import 失败：\n" + (proc.stdout or "") + (proc.stderr or "")
        )
    for cache in root.rglob("__pycache__"):
        shutil.rmtree(cache, ignore_errors=True)
    bad: list[str] = []
    for path in root.rglob("*"):
        if path.suffix.lower() in FORBIDDEN_SUFFIXES:
            bad.append(str(path.relative_to(root)))
            continue
        if any(part in FORBIDDEN_DIRS for part in path.relative_to(root).parts):
            bad.append(str(path.relative_to(root)))
    if bad:
        raise SystemExit("包里出现了不该有的文件：" + ", ".join(bad[:10]))
    if b"\r\n" not in (root / "start.bat").read_bytes():
        raise SystemExit("start.bat 不是 CRLF")


def make_zip(package_root: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(package_root.rglob("*")):
            if path.is_file():
                zf.write(path, path.relative_to(package_root.parent).as_posix())
                count += 1
    log(f"已生成 {out}（{out.stat().st_size / 1024 / 1024:.1f} MB，{count} 个文件）")
    log(f"sha256 {sha256(out)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="组装 BlueLink Windows GUI 客户端包")
    parser.add_argument("--tag", default="dev", help="版本号，例如 vX.Y.Z")
    parser.add_argument("--out", help="输出 zip 路径")
    parser.add_argument("--python-version", default="3.12.10", help="CPython 版本")
    parser.add_argument("--index-url", help="pip 索引")
    parser.add_argument("--force", action="store_true", help="忽略缓存重新下载")
    args = parser.parse_args(argv)

    out = Path(args.out).resolve() if args.out else (
        BUILD / f"bluelink-client-{args.tag}-windows-x64.zip")
    major_minor = ".".join(args.python_version.split(".")[:2])
    dll = f"python{major_minor.replace('.', '')}"

    stage = BUILD / "stage-client"
    shutil.rmtree(stage, ignore_errors=True)
    root = stage / "bluelink_client"
    runtime = root / "runtime"
    embed = get_embeddable(args.python_version, args.force)
    with zipfile.ZipFile(embed) as zf:
        zf.extractall(runtime)

    (runtime / f"{dll}._pth").write_text(
        "\n".join([
            f"{dll}.zip", ".", r"Lib", r"Lib\site-packages",
            r"..\client", r"..\shared", "import site",
        ]) + "\n",
        encoding="utf-8",
    )
    bundle_tcl_tk(runtime)

    site_packages = runtime / "Lib" / "site-packages"
    site_packages.mkdir(parents=True, exist_ok=True)
    for wheel in sorted(get_wheels(PACK / "requirements-win.txt",
                                   args.index_url, args.force).glob("*.whl")):
        log(f"安装 {wheel.name}")
        install_wheel(wheel, site_packages)

    client_dir = root / "client"
    client_dir.mkdir(parents=True, exist_ok=True)
    for name in CLIENT_FILES:
        shutil.copy2(CLIENT / name, client_dir / name)
    shared_dir = root / "shared"
    shared_dir.mkdir(parents=True, exist_ok=True)
    for name in SHARED_FILES:
        shutil.copy2(SHARED / name, shared_dir / name)

    shutil.copy2(PACK / "README.txt", root / "README.txt")
    bat = (PACK / "start.bat").read_bytes().replace(b"\r\n", b"\n")
    (root / "start.bat").write_bytes(bat.replace(b"\n", b"\r\n"))
    (root / "VERSION.txt").write_text(
        f"BlueLink Client {args.tag}\n"
        f"built {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}\n",
        encoding="utf-8",
    )

    check_package(root)
    make_zip(root, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
