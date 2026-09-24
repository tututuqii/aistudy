"""图片的校验与临时存储（V0.6.7）。

两件事，都刻意做得很窄
----------------------

**一、校验靠文件内容，不靠文件名。**
文件名和浏览器给的 `Content-Type` 都是学生可以随便改的，所以判定"这是什么图"
只看**文件头魔数**；声明的 MIME 只用来交叉核对（不一致就拒），不做依据。
"损坏文件"也不靠猜：PNG 必须有合法的 IHDR 且以 IEND 收尾，JPEG 必须以 EOI
收尾，WebP 的 RIFF 长度必须和实际大小对得上——被截断或伪造的空壳在这里就被挡住。

**二、存储生命周期取最小。**
文件名由**服务端**生成（只用工作流 id + 随机串 + 规范扩展名），学生提供的
文件名一个字节都不会进入路径，所以不存在目录穿越与覆盖写。
图片只在"识别 → 等待学生确认"这段窗口内有价值：一旦确认进入引导（引导是纯文本
对话，不需要原图），上层就应该调 `delete_for_workflow()` 把文件删掉；
没走到确认就离开的残留由 `purge_expired()` 按 TTL 兜底清理。

**不引入图像处理库。** 上述校验全部用标准库完成——把一个几 MB 的第三方依赖
拉进运行时，只为了读几个字节的文件头，代价不成比例。
"""

from __future__ import annotations

import os
import re
import secrets
import time
from dataclasses import dataclass
from pathlib import Path

from app.core.logging import get_logger
from app.vision.errors import (
    CorruptedImageError,
    EmptyImageError,
    ImageTooLargeError,
    ImageTypeNotAllowedError,
)

__all__ = [
    "ALLOWED_EXTENSIONS",
    "ALLOWED_MIME_TYPES",
    "DEFAULT_MAX_IMAGE_BYTES",
    "DEFAULT_TTL_SECONDS",
    "ImageInfo",
    "ImageStore",
    "StoredImage",
    "inspect_image",
]

logger = get_logger(__name__)

#: 单张图片的大小上限。手机直出照片通常 2～5 MB，10 MB 足够留出余量，
#: 又不至于让一次 base64 编码后把上下文撑爆。
DEFAULT_MAX_IMAGE_BYTES = 10 * 1024 * 1024

#: 未被确认的图片最多留多久（秒）。默认 2 小时：够一次学习过程，又不会长期堆积。
DEFAULT_TTL_SECONDS = 2 * 60 * 60

#: 允许的图片类型：MIME → 规范扩展名
ALLOWED_MIME_TYPES: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}

#: 允许的扩展名（小写，含常见写法）→ 规范 MIME
ALLOWED_EXTENSIONS: dict[str, str] = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
}

#: 浏览器与各系统对 JPEG 的写法不统一，先归一，避免"同一张图两种类型"。
_MIME_ALIASES: dict[str, str] = {
    "image/jpg": "image/jpeg",
    "image/pjpeg": "image/jpeg",
    "image/x-png": "image/png",
}

_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_IEND = b"\x00\x00\x00\x00IEND\xaeB`\x82"
_JPEG_SOI = b"\xff\xd8"
_JPEG_EOI = b"\xff\xd9"

#: 服务端生成文件名时允许保留的工作流 id 字符（其余一律丢弃，防目录穿越）
_SAFE_ID = re.compile(r"[^A-Za-z0-9_-]")


@dataclass(frozen=True)
class ImageInfo:
    """一张通过校验的图片的元信息。

    没有"原始文件名"这一项：它既不安全也不必要，学生看到的是自己刚选的那张图，
    服务端需要的只是类型、大小和尺寸。
    """

    mime_type: str
    extension: str
    byte_size: int
    width: int | None = None
    height: int | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "mime_type": self.mime_type,
            "extension": self.extension,
            "byte_size": self.byte_size,
            "width": self.width,
            "height": self.height,
        }


@dataclass(frozen=True)
class StoredImage:
    """已经落盘的一张图。

    `path` 是**服务端内部**用的绝对路径，不允许进入任何响应体；
    对外只暴露 `name`（服务端生成的文件名）与元信息。
    """

    name: str
    path: Path
    info: ImageInfo


def _normalize_mime(raw: str | None) -> str:
    value = (raw or "").strip().lower()
    if not value:
        return ""
    # 浏览器偶尔会带上 `;charset=` 之类的参数，先切掉
    value = value.split(";", 1)[0].strip()
    return _MIME_ALIASES.get(value, value)


def _sniff(data: bytes) -> str | None:
    """按文件头判断真实类型；认不出返回 `None`。"""
    if data.startswith(_PNG_SIGNATURE):
        return "image/png"
    if data.startswith(_JPEG_SOI):
        return "image/jpeg"
    if len(data) >= 12 and data[0:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _png_size(data: bytes) -> tuple[int, int]:
    """从 PNG 的 IHDR 里取宽高（IHDR 必须是第一个块）。"""
    if len(data) < 33 or data[12:16] != b"IHDR":
        raise CorruptedImageError(
            "这张图片的 PNG 结构不完整（缺少 IHDR），请重新拍一张",
            details={"reason": "missing_ihdr", "byte_size": len(data)},
        )
    width = int.from_bytes(data[16:20], "big")
    height = int.from_bytes(data[20:24], "big")
    return width, height


def inspect_image(
    data: bytes,
    *,
    filename: str = "",
    declared_mime: str | None = None,
    max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
) -> ImageInfo:
    """校验一张图片并返回它的元信息；不合法就抛结构化异常。

    校验顺序是"从便宜到贵"，且每一步都给出可断言的具体原因：

    1. 空文件；
    2. 超过大小上限；
    3. 扩展名不在白名单（给了文件名才检查）；
    4. 文件头认不出类型 → 不是允许的图片；
    5. 声明的 MIME 与实际内容不符（给了才检查）；
    6. 结构完整性（截断 / 伪造）；
    7. PNG 解出宽高，为 0 视为损坏。
    """
    if not data or not data.strip(b"\x00 \r\n\t"):
        raise EmptyImageError(
            "这张图片是空的，请重新选择",
            details={"byte_size": len(data)},
        )

    byte_size = len(data)
    if byte_size > max_bytes:
        raise ImageTooLargeError(
            f"图片太大了（{byte_size / 1024 / 1024:.1f} MB），请压缩后再上传",
            details={"byte_size": byte_size, "max_bytes": max_bytes},
        )

    suffix = Path(filename).suffix.lower() if filename else ""
    if suffix and suffix not in ALLOWED_EXTENSIONS:
        raise ImageTypeNotAllowedError(
            "只支持 PNG / JPG / WebP 三种图片格式",
            details={
                "extension": suffix,
                "allowed": sorted(ALLOWED_EXTENSIONS),
            },
        )

    sniffed = _sniff(data)
    if sniffed is None:
        raise ImageTypeNotAllowedError(
            "这个文件不是可识别的图片，请选择 PNG / JPG / WebP 图片",
            details={"extension": suffix or None, "byte_size": byte_size},
        )

    declared = _normalize_mime(declared_mime)
    if declared and declared.startswith("image/") and declared != sniffed:
        # 文件名与内容不符通常意味着改名、选错文件或上传被截断的中间层
        raise ImageTypeNotAllowedError(
            "文件类型与内容不一致，请重新选择正确的图片",
            details={"declared_mime": declared, "actual_mime": sniffed},
        )
    if declared and not declared.startswith("image/") and declared != sniffed:
        raise ImageTypeNotAllowedError(
            "上传的不是图片文件",
            details={"declared_mime": declared, "actual_mime": sniffed},
        )

    width: int | None = None
    height: int | None = None

    if sniffed == "image/png":
        if not data.endswith(_PNG_IEND):
            raise CorruptedImageError(
                "这张图片好像没有传完（PNG 数据被截断），请重新上传",
                details={"reason": "missing_iend", "byte_size": byte_size},
            )
        width, height = _png_size(data)
        if width <= 0 or height <= 0:
            raise CorruptedImageError(
                "这张图片的尺寸不合法，请重新拍一张",
                details={"reason": "zero_dimension", "width": width, "height": height},
            )
    elif sniffed == "image/jpeg":
        if not data.endswith(_JPEG_EOI):
            raise CorruptedImageError(
                "这张图片好像没有传完（JPEG 数据被截断），请重新上传",
                details={"reason": "missing_eoi", "byte_size": byte_size},
            )
    else:  # webp
        declared_size = int.from_bytes(data[4:8], "little") + 8
        if declared_size > byte_size:
            raise CorruptedImageError(
                "这张图片好像没有传完（WebP 数据被截断），请重新上传",
                details={
                    "reason": "truncated_riff",
                    "declared_size": declared_size,
                    "byte_size": byte_size,
                },
            )

    return ImageInfo(
        mime_type=sniffed,
        extension=ALLOWED_MIME_TYPES[sniffed],
        byte_size=byte_size,
        width=width,
        height=height,
    )


class ImageStore:
    """图片的落盘与清理。

    目录布局极简：**所有图片平铺在一个目录里**，文件名自带工作流 id 前缀。
    不按工作流建子目录——"最小必要"同样适用于目录结构，而 `delete_for_workflow()`
    按前缀删除已经足够精确。
    """

    def __init__(
        self,
        root: Path,
        *,
        max_bytes: int = DEFAULT_MAX_IMAGE_BYTES,
        ttl_seconds: int = DEFAULT_TTL_SECONDS,
    ) -> None:
        self._root = Path(root)
        self._max_bytes = int(max_bytes)
        self._ttl_seconds = int(ttl_seconds)

    @property
    def root(self) -> Path:
        return self._root

    @property
    def max_bytes(self) -> int:
        return self._max_bytes

    def ensure_ready(self) -> None:
        """确保目录存在。幂等，可以每次启动都调。"""
        self._root.mkdir(parents=True, exist_ok=True)

    # ------------------------------------------------------------ 路径安全

    def _safe_workflow_token(self, workflow_id: str) -> str:
        """把工作流 id 清洗成文件名安全片段。

        只保留字母数字与 `-` `_`，其余一律丢掉；清洗后为空则退回固定串。
        这样即使上层传进来 `../../etc/passwd`，落盘用的也只是 `etcpasswd`。
        """
        cleaned = _SAFE_ID.sub("", workflow_id or "")
        return cleaned or "workflow"

    def _resolve(self, name: str) -> Path:
        """把文件名解析成绝对路径，并确认它**仍在存储根目录内**。

        双重保险：文件名本来就是服务端生成的，但"生成时正确"不能替代"使用时校验"
        ——将来若有人从数据库读回一个名字再拼路径，这一层仍然拦得住。
        """
        candidate = (self._root / name).resolve()
        root = self._root.resolve()
        if not candidate.is_relative_to(root):
            raise ImageTypeNotAllowedError(
                "图片路径不合法",
                details={"reason": "path_outside_store"},
            )
        return candidate

    # ------------------------------------------------------------ 写 / 读 / 删

    def save(
        self,
        workflow_id: str,
        data: bytes,
        *,
        filename: str = "",
        declared_mime: str | None = None,
    ) -> StoredImage:
        """校验并保存一张图，返回落盘结果。

        校验先做：不合法时**一个字节都不会写**，所以磁盘上不会留下半成品。
        """
        info = inspect_image(
            data,
            filename=filename,
            declared_mime=declared_mime,
            max_bytes=self._max_bytes,
        )
        self.ensure_ready()

        token = self._safe_workflow_token(workflow_id)
        # 随机串防重名；扩展名用**嗅探出来的规范值**，不用学生给的那个。
        name = f"{token}-{secrets.token_hex(8)}{info.extension}"
        path = self._resolve(name)

        # 先写临时文件再改名：避免落盘过程中被并发读到半张图
        tmp = path.with_name(path.name + ".part")
        tmp.write_bytes(data)
        os.replace(tmp, path)

        logger.info(
            "错题图片已保存 | workflow=%s | name=%s | bytes=%d | mime=%s",
            token,
            name,
            info.byte_size,
            info.mime_type,
        )
        return StoredImage(name=name, path=path, info=info)

    def read(self, name: str) -> bytes:
        """按名字读回图片字节（引导阶段不需要，留给调试与将来按需回看）。"""
        return self._resolve(name).read_bytes()

    def delete(self, name: str) -> bool:
        """删除一张图；文件本来就不在时返回 `False`（不抛异常）。"""
        path = self._resolve(name)
        try:
            path.unlink()
            return True
        except FileNotFoundError:
            return False

    def delete_for_workflow(self, workflow_id: str) -> int:
        """删掉某个工作流的全部图片，返回删除数量。

        确认进入引导、或放弃这次分析时调用——这是"最小生命周期"的落点：
        图片不参与后续的文本引导，所以不该继续留在磁盘上。
        """
        token = self._safe_workflow_token(workflow_id)
        self.ensure_ready()
        removed = 0
        for path in self._root.glob(f"{token}-*"):
            if path.is_file():
                try:
                    path.unlink()
                    removed += 1
                except OSError:  # pragma: no cover - 权限/占用等环境问题
                    logger.warning("清理错题图片失败 | path=%s", path.name)
        if removed:
            logger.info("已清理错题图片 %d 张 | workflow=%s", removed, token)
        return removed

    def purge_expired(self, *, now: float | None = None) -> int:
        """清理超过 TTL 的残留图片，返回清理数量。

        兜底路径：学生上传后直接关掉页面，工作流不会被确认也不会被放弃，
        文件就会留在磁盘上。进程启动时调一次即可（与 `purge_empty_sessions()`
        同一个思路）。
        """
        self.ensure_ready()
        deadline = (time.time() if now is None else now) - self._ttl_seconds
        removed = 0
        for path in self._root.iterdir():
            if not path.is_file():
                continue
            try:
                if path.stat().st_mtime < deadline:
                    path.unlink()
                    removed += 1
            except OSError:  # pragma: no cover
                logger.warning("清理过期错题图片失败 | path=%s", path.name)
        if removed:
            logger.info("已清理过期错题图片 %d 张", removed)
        return removed
