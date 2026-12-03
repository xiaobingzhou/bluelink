"""发现/引导的纯函数测试（不碰蓝牙）。

覆盖：短名派生稳定、从广播字节提取短名、二维码 SVG 生成。
"""

from __future__ import annotations

import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO / "shared"))
sys.path.insert(0, str(REPO / "server" / "shared"))

from protocol import (  # noqa: E402
    SERVICE_UUID, SHORT_NAME_PREFIX, parse_short_name, short_name,
)


def test_short_name() -> None:
    a = short_name("srv-a1a2a1f6602449c0")
    b = short_name("srv-a1a2a1f6602449c0")
    c = short_name("srv-0000000000000000")
    assert a == b, "同一 server_id 必须得到同一个短名"
    assert a != c, "不同 server_id 不应碰撞（本测试样例）"
    assert a.startswith(SHORT_NAME_PREFIX), a
    assert len(a) == 7, a
    assert all(ch in "0123456789ABCDEF" for ch in a[len(SHORT_NAME_PREFIX):]), a
    print(f"PASS short_name: {a}")


def test_parse_short_name() -> None:
    assert parse_short_name(b"BL-3F2A") == "BL-3F2A"
    assert parse_short_name(b"\x06\x09BL-3F2A") == "BL-3F2A"
    assert parse_short_name(b"bl-3f2a") == "BL-3F2A"
    assert parse_short_name(SERVICE_UUID.bytes_le + b"BL-77AA") == "BL-77AA"
    assert parse_short_name(b"random advertisement") == ""
    assert parse_short_name(b"") == ""
    print("PASS parse_short_name: 大小写/前后缀/128-bit ServiceData")


def test_qr_svg() -> None:
    from guide import qr_svg

    svg = qr_svg("https://192.168.1.14:9443/")
    assert svg.startswith(b"<?xml"), svg[:40]
    assert b"<svg" in svg[:300], svg[:300]
    assert svg.rstrip().endswith(b"</svg>"), svg[-40:]
    assert len(svg) < 200_000, len(svg)
    print(f"PASS qr_svg: {len(svg)} 字节")


def main() -> None:
    test_short_name()
    test_parse_short_name()
    test_qr_svg()
    print("discovery 测试全部通过")


if __name__ == "__main__":
    main()
