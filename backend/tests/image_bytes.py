"""测试用的图片字节制造器（V0.6.7）。

为什么要有它
------------

图片校验的测试必须给出**真实可解析**的图片，不能拿一段随便的字节冒充：
`inspect_image` 会读文件头、校验 PNG 的 IHDR/IEND、JPEG 的 EOI、WebP 的 RIFF
长度——用假数据测出来的"通过"没有意义，用假数据测出来的"被拒"也说不清
到底是被哪一条规则拒的。

同时它**只用标准库**：PNG 用 `zlib` 现场编码（真 PNG），JPEG / WebP 内嵌
一张 24×18 的真实样本。这样自动测试既不需要 Pillow，也不需要任何图片文件，
符合"自动测试不得依赖真实模型、真实网络"的同一条纪律——测试夹具也不该
引入运行时不需要的依赖。
"""

from __future__ import annotations

import base64
import struct
import zlib

__all__ = [
    "JPEG_BYTES",
    "WEBP_BYTES",
    "make_jpeg",
    "make_png",
    "make_webp",
    "truncate",
]

#: 一张 24×18 的纯色 JPEG（真实编码，含完整的 SOI…EOI）
JPEG_BYTES: bytes = base64.b64decode(
    "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgcGBQgHBwcJCQgKDBQNDAsLDBkSEw8UHRofHh0a"
    "HBwgJC4nICIsIxwcKDcpLDAxNDQ0Hyc5PTgyPC4zNDL/2wBDAQkJCQwLDBgNDRgyIRwhMjIyMjIy"
    "MjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjIyMjL/wAARCAASABgDASIA"
    "AhEBAxEB/8QAHwAAAQUBAQEBAQEAAAAAAAAAAAECAwQFBgcICQoL/8QAtRAAAgEDAwIEAwUFBAQA"
    "AAF9AQIDAAQRBRIhMUEGE1FhByJxFDKBkaEII0KxwRVS0fAkM2JyggkKFhcYGRolJicoKSo0NTY3"
    "ODk6Q0RFRkdISUpTVFVWV1hZWmNkZWZnaGlqc3R1dnd4eXqDhIWGh4iJipKTlJWWl5iZmqKjpKWm"
    "p6ipqrKztLW2t7i5usLDxMXGx8jJytLT1NXW19jZ2uHi4+Tl5ufo6erx8vP09fb3+Pn6/8QAHwEA"
    "AwEBAQEBAQEBAQAAAAAAAAECAwQFBgcICQoL/8QAtREAAgECBAQDBAcFBAQAAQJ3AAECAxEEBSEx"
    "BhJBUQdhcRMiMoEIFEKRobHBCSMzUvAVYnLRChYkNOEl8RcYGRomJygpKjU2Nzg5OkNERUZHSElK"
    "U1RVVldYWVpjZGVmZ2hpanN0dXZ3eHl6goOEhYaHiImKkpOUlZaXmJmaoqOkpaanqKmqsrO0tba3"
    "uLm6wsPExcbHyMnK0tPU1dbX2Nna4uPk5ebn6Onq8vP09fb3+Pn6/9oADAMBAAIRAxEAPwD3miii"
    "oAKKKKACiiigAooooA//2Q=="
)

#: 一张 24×18 的真实无损 WebP
WEBP_BYTES: bytes = base64.b64decode(
    "UklGRjgAAABXRUJQVlA4ICwAAADwAgCdASoYABIAPm0ylkekIyIhKAgAgA2JaQAAPi9kAAD++pIO"
    "QnZnD4oAAA=="
)

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_IEND = b"\x00\x00\x00\x00IEND\xaeB`\x82"


def _chunk(tag: bytes, payload: bytes) -> bytes:
    """按 PNG 规范拼一个块：长度 + 类型 + 数据 + CRC32。"""
    return (
        struct.pack(">I", len(payload))
        + tag
        + payload
        + struct.pack(">I", zlib.crc32(tag + payload) & 0xFFFFFFFF)
    )


def make_png(width: int = 40, height: int = 30, color: tuple[int, int, int] = (252, 252, 248)) -> bytes:
    """现场编码一张**真的** PNG（8 位 RGB，无隔行）。

    真到可以被任何图像库打开——所以"校验通过"这个断言才是有意义的。
    """
    if width <= 0 or height <= 0:
        raise ValueError("宽高必须为正")
    raw = b"".join(
        b"\x00" + bytes(color) * width for _ in range(height)  # 每行前缀 0 = 无滤波
    )
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (
        _PNG_SIGNATURE
        + _chunk(b"IHDR", ihdr)
        + _chunk(b"IDAT", zlib.compress(raw, 9))
        + _chunk(b"IEND", b"")
    )


def make_png_with_size_field(width: int, height: int, *, keep_iend: bool = True) -> bytes:
    """造一张 IHDR 尺寸可以随意指定（含 0）的 PNG，专测"尺寸不合法"。"""
    ihdr = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    body = _PNG_SIGNATURE + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", b"\x78\x9c\x03\x00\x00\x00\x00\x01")
    if keep_iend:
        body += _PNG_IEND
    return body


def make_jpeg() -> bytes:
    """真实 JPEG 的副本（每次返回新对象，避免用例互相改到同一份字节）。"""
    return bytes(JPEG_BYTES)


def make_webp() -> bytes:
    """真实 WebP 的副本。"""
    return bytes(WEBP_BYTES)


def truncate(data: bytes, drop: int = 8) -> bytes:
    """截掉尾部若干字节——用来模拟"上传没传完"。"""
    if drop <= 0 or drop >= len(data):
        raise ValueError("截断长度不合法")
    return data[:-drop]
