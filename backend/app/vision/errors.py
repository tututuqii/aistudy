"""视觉（多模态）能力的结构化异常（V0.6.7）。

与 `app.teaching.errors` 同样的两条注意：

1. **每个直接继承 `AppError` 的基类都必须覆写 `__init__`** 把 `self.code` /
   `self.status_code` 转发下去（`self.code` 是运行时多态的，子类只写类属性即可）。
   不转发会让错误码静默变成 `internal_error`。
2. 状态码要区分"学生给错了东西"（422）与"内部契约被违反"（500）：
   图片不合法是前者，识别结果解析出枚举外取值是后者。

本模块只放**跨模块共用**的异常；视觉包内部的具体错误类型就地定义会散开，
所以统一收在这里。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.errors import AppError


class VisionError(AppError):
    """视觉能力的异常基类。"""

    code = "vision_error"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message,
            code=self.code,
            status_code=self.status_code,
            details=details,
        )


class ImageTypeNotAllowedError(VisionError):
    """图片类型不在白名单里。

    触发场景：扩展名不认识、MIME 不是 `image/*`、或**声明的类型与实际内容不符**
    （例如把 `.txt` 改名成 `.png`）。判断依据是文件头的魔数，不是文件名——
    文件名是学生可以随便改的。
    """

    code = "image_type_not_allowed"
    status_code = 422


class EmptyImageError(VisionError):
    """上传了空文件（0 字节，或只有空白）。"""

    code = "empty_image"
    status_code = 422


class ImageTooLargeError(VisionError):
    """图片超过允许的大小上限。"""

    code = "image_too_large"
    status_code = 422


class CorruptedImageError(VisionError):
    """图片数据结构不完整或损坏。

    触发场景：文件头正确但缺少结尾标记（被截断）、PNG 的 IHDR 缺失或宽高为 0、
    JPEG 没有结束标记等。这类文件交给模型只会得到一段胡言乱语，
    所以在这里就挡住，让学生重新拍一张。
    """

    code = "corrupted_image"
    status_code = 422


class InvalidExtractionError(VisionError):
    """视觉提取结果违反数据契约。

    触发场景：模型返回的不是 JSON、JSON 结构不对、`confidence` 越界或不是数字、
    `questions` 里有非对象成员等。

    状态码是 500 而不是 422：识别结果由本项目自己的提取器解析，走到这里说明
    **上游模型给了一个我们约定好不接受的形状**，属于内部契约违例。
    对学生的表述由工作流层转成"识别失败，请重新上传"。
    """

    code = "invalid_extraction"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR


class VisionUnavailableError(VisionError):
    """当前没有可用的视觉通道，需要重新上传或人工确认。

    这是 V0.6.7 为 **V0.7 的统一视觉 fallback** 预留的位置：本版本的实现里
    只有本地多模态一条路，所以当它不可用（模型不支持图片、没有 mmproj、
    或将来需要云端兜底而云端尚未接入）时，抛出本异常。

    语义刻意不是"重试一下就好了"，而是**明确的终态提示**：学生要么换一张图
    重新上传，要么自己核对并确认识别结果。状态码用 503 表示"这项能力此刻不可用"。
    """

    code = "vision_unavailable"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


__all__ = [
    "CorruptedImageError",
    "EmptyImageError",
    "ImageTooLargeError",
    "ImageTypeNotAllowedError",
    "InvalidExtractionError",
    "VisionError",
    "VisionUnavailableError",
]
