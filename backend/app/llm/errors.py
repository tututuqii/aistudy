"""LLM 调用的结构化异常。

全部继承 `AppError`，由 `app.core.errors` 统一转换成错误响应结构：

```json
{"error": {"code": "llm_unavailable", "message": "...", "details": {...}, "request_id": "..."}}
```

约束：
- `details` 只允许放状态码、超时秒数、上游响应片段等诊断信息；
- 不得放入 API Key、完整 Prompt 或思考内容（reasoning）。
"""

from __future__ import annotations

from typing import Any

from fastapi import status

from app.core.errors import AppError


class LLMError(AppError):
    """模型调用异常基类。"""

    code = "llm_error"
    status_code = status.HTTP_502_BAD_GATEWAY

    def __init__(self, message: str, *, details: Any | None = None) -> None:
        super().__init__(
            message,
            code=self.code,
            status_code=self.status_code,
            details=details,
        )


class LLMUnavailableError(LLMError):
    """连不上模型服务（进程没起、端口不通）。"""

    code = "llm_unavailable"
    status_code = status.HTTP_503_SERVICE_UNAVAILABLE


class LLMTimeoutError(LLMError):
    """模型服务在超时时间内没有任何响应。"""

    code = "llm_timeout"
    status_code = status.HTTP_504_GATEWAY_TIMEOUT


class LLMUpstreamError(LLMError):
    """模型服务返回了非 2xx。"""

    code = "llm_upstream_error"
    status_code = status.HTTP_502_BAD_GATEWAY


class LLMInvalidResponseError(LLMError):
    """模型服务的响应不是合法 JSON，或缺少必要字段。"""

    code = "llm_invalid_response"
    status_code = status.HTTP_502_BAD_GATEWAY


class LLMEmptyResponseError(LLMError):
    """模型返回了空回答（例如整段都被思考内容占满）。"""

    code = "llm_empty_response"
    status_code = status.HTTP_502_BAD_GATEWAY


class LLMUpstreamCancelledError(LLMError):
    """上游在响应过程中提前中断了连接。"""

    code = "llm_upstream_cancelled"
    status_code = status.HTTP_502_BAD_GATEWAY
