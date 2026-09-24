"""视觉能力（V0.6.7）：图片校验、临时存储、结构化识别。

这一层的边界
------------

- **认识图片，不认识错题**：它把一张合法的图变成受校验的 `questions[]`，
  至于"这道题该怎么讲"是教学引擎的事，它一个字都不参与；
- **不认识 HTTP 与数据库**：路由与落库分别归 `app.api.mistake` 与
  `app.db.repository`，所以这一层可以整个换掉而不动接口；
- **不引第三方图像库**：校验靠文件头与结构（见 `images.py`），
  读几个字节不值得拉进一个几 MB 的依赖。

对外只有四样东西：怎么校验图（`inspect_image` / `ImageStore`）、
识别结果长什么样（`ExtractionResult` / `ExtractedQuestion`）、
谁来识别（`VisionExtractor` 及其三个实现）、出错怎么表达（`VisionError` 家族）。
"""

from app.vision.errors import (
    CorruptedImageError,
    EmptyImageError,
    ImageTooLargeError,
    ImageTypeNotAllowedError,
    InvalidExtractionError,
    VisionError,
    VisionUnavailableError,
)
from app.vision.extractor import (
    EXTRACTION_PROMPT,
    LocalVisionExtractor,
    UnavailableVisionExtractor,
    VisionExtractor,
    build_vision_extractor,
    parse_extraction_payload,
)
from app.vision.images import (
    ALLOWED_EXTENSIONS,
    ALLOWED_MIME_TYPES,
    DEFAULT_MAX_IMAGE_BYTES,
    DEFAULT_TTL_SECONDS,
    ImageInfo,
    ImageStore,
    StoredImage,
    inspect_image,
)
from app.vision.models import (
    DEFAULT_LOW_CONFIDENCE_THRESHOLD,
    ExtractedQuestion,
    ExtractionResult,
    build_extracted_question,
    build_extraction_result,
)

__all__ = [
    "ALLOWED_EXTENSIONS",
    "ALLOWED_MIME_TYPES",
    "DEFAULT_LOW_CONFIDENCE_THRESHOLD",
    "DEFAULT_MAX_IMAGE_BYTES",
    "DEFAULT_TTL_SECONDS",
    "EXTRACTION_PROMPT",
    "CorruptedImageError",
    "EmptyImageError",
    "ExtractedQuestion",
    "ExtractionResult",
    "ImageInfo",
    "ImageStore",
    "ImageTooLargeError",
    "ImageTypeNotAllowedError",
    "InvalidExtractionError",
    "LocalVisionExtractor",
    "StoredImage",
    "UnavailableVisionExtractor",
    "VisionError",
    "VisionExtractor",
    "VisionUnavailableError",
    "build_extracted_question",
    "build_extraction_result",
    "build_vision_extractor",
    "inspect_image",
    "parse_extraction_payload",
]
