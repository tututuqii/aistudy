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


class LLMFallbackExhaustedError(LLMError):
    """本地与云端兜底**全部失败**（V0.7）。

    比"最后一个错误"更明确：details 里同时带两边的错误码，学生看到一句
    "本地和云端都没能回答"，排查时能看到两条失败原因。
    """

    code = "llm_fallback_exhausted"
    status_code = status.HTTP_502_BAD_GATEWAY


class LLMDailyLimitError(LLMError):
    """云端每日调用上限已用完（V0.7）。

    触发场景：本地被显式关闭、只剩云端可用，而当天配额已耗尽。
    429（Too Many Requests）比 5xx 更诚实——这不是故障，是配额。
    """

    code = "llm_daily_limit_reached"
    status_code = status.HTTP_429_TOO_MANY_REQUESTS


class LLMCapabilityMismatchError(LLMError):
    """把任务发给了不具备所需能力的客户端（V0.7）。

    例如带图任务发给了不支持视觉的云端模型。正常情况下 Model Router 会
    在路由层拦住它——这条错误是防御性的：路由漏了也发不出去。
    """

    code = "llm_capability_mismatch"
    status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
