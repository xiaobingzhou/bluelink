#!/usr/bin/env python3
r"""生成 BlueLink 中心用的自签 HTTPS 证书（含本机 IP 的 SAN）。

只依赖 cryptography，随中心包一起分发，不需要 openssl / Git Bash。

用法：
    runtime\python.exe gen_certs.py --out center\certs
    runtime\python.exe gen_certs.py --out center\certs --ips "192.168.1.14 10.0.0.5"
    runtime\python.exe gen_certs.py --out center\certs --force

证书 10 年有效，SAN 默认包含 localhost、127.0.0.1、::1 以及自动探测到的
本机 IPv4（手机要访问的局域网地址）。
"""

from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import socket
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

VALID_DAYS = 3650


def default_out() -> Path:
    """包内：<包根>/center/certs；仓库内：<repo>/center/certs。"""
    here = Path(__file__).resolve().parent
    if (here / "center").is_dir():  # 可执行文件在包根
        return here / "center" / "certs"
    if (here.parent / "center").is_dir() and (here.parent / "web").is_dir():
        return here.parent / "center" / "certs"  # 仓库里的 packaging/
    return here / "certs"


def local_ipv4() -> list[str]:
    """收集本机 IPv4，尽量把手机能访问到的局域网地址都放进 SAN。"""
    found: list[str] = []

    def add(value: str) -> None:
        try:
            addr = ipaddress.ip_address(value)
        except ValueError:
            return
        if addr.version != 4 or addr.is_loopback or addr.is_link_local:
            return
        text = str(addr)
        if text not in found:
            found.append(text)

    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            add(info[4][0])
    except OSError:
        pass

    # 不发送任何数据，只让系统选一条出口路由，拿到默认网卡的地址。
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        add(sock.getsockname()[0])
    except OSError:
        pass
    finally:
        sock.close()

    return found


def build_cert(extra_ips: list[str]):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name(
        [
            x509.NameAttribute(NameOID.COMMON_NAME, "BlueLink"),
            x509.NameAttribute(NameOID.ORGANIZATION_NAME, "BlueLink"),
        ]
    )

    san: list[x509.GeneralName] = [
        x509.DNSName("localhost"),
        x509.IPAddress(ipaddress.ip_address("127.0.0.1")),
        x509.IPAddress(ipaddress.ip_address("::1")),
    ]
    for item in extra_ips:
        try:
            san.append(x509.IPAddress(ipaddress.ip_address(item)))
        except ValueError:
            san.append(x509.DNSName(item))

    now = dt.datetime.now(dt.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(days=VALID_DAYS))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=True,
                data_encipherment=False,
                key_agreement=False,
                encipher_only=False,
                decipher_only=False,
                key_cert_sign=True,
                crl_sign=False,
            ),
            critical=True,
        )
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False
        )
        .add_extension(x509.SubjectAlternativeName(san), critical=False)
        .sign(key, hashes.SHA256())
    )
    return key, cert, san


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="生成 BlueLink 自签 HTTPS 证书")
    parser.add_argument("--out", help="输出目录（默认 center/certs）")
    parser.add_argument("--ips", default="", help="额外 SAN IP，空格或逗号分隔")
    parser.add_argument("--force", action="store_true", help="已存在也重新生成")
    args = parser.parse_args(argv)

    out = Path(args.out).resolve() if args.out else default_out()
    cert_path = out / "cert.pem"
    key_path = out / "key.pem"

    if cert_path.exists() and key_path.exists() and not args.force:
        print(f"证书已存在，跳过：{out}")
        print("需要换 IP 或重新生成时加 --force")
        return 0

    extra = [item for item in args.ips.replace(",", " ").split() if item]
    if not extra:
        extra = local_ipv4()

    key, cert, san = build_cert(extra)
    out.mkdir(parents=True, exist_ok=True)
    key_path.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))

    print(f"证书已生成（{VALID_DAYS // 365} 年有效）：{out}")
    print(f"  cert: {cert_path}")
    print(f"  key:  {key_path}")
    print("SAN:")
    for item in san:
        print(f"  {item.value}")
    print()
    print("启动中心后，手机访问 https://<上面某个IP>:9443/")
    print("首次打开会提示证书不受信任：选择「高级 → 继续访问」。")
    print("如果 Windows 弹出防火墙提示，请允许「专用网络」。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
