#!/usr/bin/env python3
"""组装 BlueLink Windows x64 中心免安装包。

产物结构：
    bluelink_center/
      start.bat  gen_certs.py  README.txt  VERSION.txt
      runtime/            CPython embeddable + winrt + cryptography
      center/             server.py / outbox.py / viewer.html ...
      protocol/protocol.py
      web/dist/           PWA 构建产物

用法（在仓库根目录）：
    cd web && npm run build && cd ..
    python packaging/build_center.py --tag v0.4.1

只使用标准库；wheel 下载调用当前 Python 的 pip。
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
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PACKAGING = REPO / "packaging"
PACK = PACKAGING / "center"
CENTER = REPO / "center"
PROTOCOL = REPO / "protocol"
WEB_DIST = REPO / "web" / "dist"
BUILD = REPO / "build"

CENTER_FILES = (
    "server.py",
    "frame.py",
    "blob.py",
    "outbox.py",
    "spp_server.py",
    "viewer.html",
)

EMBED_URLS = (
    "https://registry.npmmirror.com/-/binary/python/{ver}/python-{ver}-embed-amd64.zip",
    "https://mirrors.huaweicloud.com/python/{ver}/python-{ver}-embed-amd64.zip",
    "https://www.python.org/ftp/python/{ver}/python-{ver}-embed-amd64.zip",
)

FORBIDDEN_SUFFIXES = {".pem", ".pfx", ".key"}
FORBIDDEN_DIRS = {"certs", "__pycache__", ".venv", "inbox", "outbox", "node_modules"}


def log(msg: str) -> None:
    print(f"[build_center] {msg}", flush=True)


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
        except Exception as exc:  # noqa: BLE001 - 逐个镜像降级
            errors.append(f"{url}: {exc}")
            cache.unlink(missing_ok=True)

    raise SystemExit(
        "无法下载 Python embeddable 运行时，已尝试：\n  " + "\n  ".join(errors)
    )


def get_wheels(requirements: Path, index_url: str | None, force: bool) -> Path:
    wheels = BUILD / "wheels"
    stamp = wheels / ".requirements.sha256"
    digest = sha256(requirements)
    reusable = (
        not force
        and stamp.exists()
        and stamp.read_text(encoding="utf-8").strip() == digest
        and any(wheels.glob("*.whl"))
    )
    if reusable:
        log(f"使用缓存 wheels（{len(list(wheels.glob('*.whl')))} 个）")
        return wheels

    shutil.rmtree(wheels, ignore_errors=True)
    wheels.mkdir(parents=True, exist_ok=True)
    cmd = [
        sys.executable,
        "-m",
        "pip",
        "download",
        "--no-deps",
        "--only-binary=:all:",
        "--platform",
        "win_amd64",
        "--python-version",
        "3.12",
        "--implementation",
        "cp",
        "--abi",
        "cp312",
        "--abi",
        "abi3",
        "--abi",
        "none",
        "--disable-pip-version-check",
        "-d",
        str(wheels),
        "-r",
        str(requirements),
    ]
    if index_url:
        cmd.extend(["--index-url", index_url])
    log("下载 Windows wheels ...")
    subprocess.run(cmd, check=True)
    stamp.write_text(digest + "\n", encoding="utf-8")
    log(f"wheels 就绪（{len(list(wheels.glob('*.whl')))} 个）")
    return wheels


def install_wheel(wheel: Path, target: Path) -> None:
    """把 wheel 解压到 site-packages，跳过 scripts/headers。"""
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


def copy_center_files(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    for name in CENTER_FILES:
        shutil.copy2(CENTER / name, target / name)


def copy_protocol(target: Path) -> None:
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(PROTOCOL / "protocol.py", target / "protocol.py")


def check_package(root: Path) -> None:
    required = (
        "start.bat",
        "gen_certs.py",
        "README.txt",
        "runtime/python.exe",
        "runtime/Lib/site-packages/winrt/windows/devices/bluetooth/__init__.py",
        "center/server.py",
        "protocol/protocol.py",
        "web/dist/index.html",
    )
    missing = [name for name in required if not (root / name).exists()]
    if missing:
        raise SystemExit("打包缺少文件：" + ", ".join(missing))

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
        raise SystemExit("start.bat 不是 CRLF，cmd.exe 可能解析失败")


def make_zip(package_root: Path, out: Path) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for path in sorted(package_root.rglob("*")):
            if not path.is_file():
                continue
            zf.write(path, path.relative_to(package_root.parent).as_posix())
            count += 1
    log(f"已生成 {out}（{out.stat().st_size / 1024 / 1024:.1f} MB，{count} 个文件）")
    log(f"sha256 {sha256(out)}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="组装 BlueLink Windows 中心包")
    parser.add_argument("--tag", default="dev", help="版本号，例如 v0.4.1")
    parser.add_argument("--out", help="输出 zip 路径")
    parser.add_argument("--python-version", default="3.12.10", help="CPython 版本")
    parser.add_argument("--index-url", help="pip 索引（国内可用清华/阿里镜像）")
    parser.add_argument("--force", action="store_true", help="忽略缓存重新下载")
    args = parser.parse_args(argv)

    if not (WEB_DIST / "index.html").exists():
        raise SystemExit("找不到 web/dist，请先执行：cd web && npm run build")

    major_minor = ".".join(args.python_version.split(".")[:2])
    dll = f"python{major_minor.replace('.', '')}"
    out = Path(args.out).resolve() if args.out else (
        BUILD / f"bluelink-center-{args.tag}-windows-x64.zip"
    )

    stage = BUILD / "stage"
    shutil.rmtree(stage, ignore_errors=True)
    root = stage / "bluelink_center"
    runtime = root / "runtime"
    site_packages = runtime / "Lib" / "site-packages"

    embed = get_embeddable(args.python_version, args.force)
    log(f"解压运行时到 {runtime}")
    with zipfile.ZipFile(embed) as zf:
        zf.extractall(runtime)

    # embeddable 的 ._pth 会接管 sys.path，不会自动加入脚本所在目录；
    # 因此显式加入 ../center，server.py 才能 import frame / outbox。
    (runtime / f"{dll}._pth").write_text(
        "\n".join(
            [f"{dll}.zip", ".", r"Lib\site-packages", r"..\center", "import site"]
        )
        + "\n",
        encoding="utf-8",
    )

    wheels = get_wheels(PACK / "requirements-win.txt", args.index_url, args.force)
    site_packages.mkdir(parents=True, exist_ok=True)
    for wheel in sorted(wheels.glob("*.whl")):
        log(f"安装 {wheel.name}")
        install_wheel(wheel, site_packages)

    copy_center_files(root / "center")
    copy_protocol(root / "protocol")
    shutil.copytree(WEB_DIST, root / "web" / "dist")

    for name in ("gen_certs.py", "README.txt"):
        shutil.copy2(PACK / name, root / name)
    # 强制 CRLF，避免 Git/CI 的换行转换影响 cmd.exe 解析 goto。
    bat = (PACK / "start.bat").read_bytes().replace(b"\r\n", b"\n")
    (root / "start.bat").write_bytes(bat.replace(b"\n", b"\r\n"))

    (root / "VERSION.txt").write_text(
        f"BlueLink Center {args.tag}\n"
        f"built {datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}\n",
        encoding="utf-8",
    )

    check_package(root)
    make_zip(root, out)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
