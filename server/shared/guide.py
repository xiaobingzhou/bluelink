"""控制台首次连接引导：把手机页面地址生成二维码。

只依赖 qrcode 的纯 Python SVG 输出，不需要 Pillow；服务端包已把 qrcode
放进 requirements。生成失败时由调用方降级为纯文本地址。
"""

from __future__ import annotations

import io


def qr_svg(text: str) -> bytes:
    """返回可直接作为 image/svg+xml 下发的二维码。"""
    try:
        import qrcode
        import qrcode.image.svg
    except ImportError as exc:  # pragma: no cover - 只在缺依赖时触发
        raise RuntimeError("缺少 qrcode 依赖，无法生成二维码") from exc
    img = qrcode.make(
        text,
        image_factory=qrcode.image.svg.SvgPathImage,
        box_size=8,
        border=2,
    )
    buf = io.BytesIO()
    img.save(buf)
    return buf.getvalue()
