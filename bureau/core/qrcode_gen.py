"""CLI 扫码登录 URL 转高对比度标准黑白 PNG 二维码（零外网依赖）。"""

from __future__ import annotations

import io
import re
from urllib.parse import urlsplit

import qrcode
from qrcode.constants import ERROR_CORRECT_M

_ALLOWED_SCHEMES = frozenset({"http", "https", "lark", "feishu", "dingtalk", "weixin", "wxwork"})
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
MAX_URL_LEN = 2048


def validate_qr_url(url: str) -> str:
    """校验待编码的登录 URL：禁止控制字符与 javascript:/data: 等危险伪协议。"""
    s = str(url or "").strip()
    if not s:
        raise ValueError("url 不能为空")
    if len(s) > MAX_URL_LEN:
        raise ValueError(f"url 长度不能超过 {MAX_URL_LEN} 字符")
    if _CTRL_RE.search(s):
        raise ValueError("url 不能包含控制字符或换行")
    parts = urlsplit(s)
    scheme = (parts.scheme or "").lower()
    if scheme not in _ALLOWED_SCHEMES:
        raise ValueError(f"不支持的二维码协议：{scheme or '空'}（仅允许 http/https 及常见 IM 扫码协议）")
    if scheme in ("http", "https") and not parts.netloc:
        raise ValueError("http(s) 链接缺少主机名")
    return s


def render_qr_png(url: str, *, box_size: int = 10, border: int = 4) -> bytes:
    """将登录 URL 转为高对比度纯黑白 PNG 二维码字节流（无任何外网请求）。"""
    clean = validate_qr_url(url)
    box = max(4, min(int(box_size or 10), 24))
    pad = max(2, min(int(border or 4), 12))
    qr = qrcode.QRCode(
        version=None,
        error_correction=ERROR_CORRECT_M,
        box_size=box,
        border=pad,
    )
    qr.add_data(clean)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white").convert("1")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
