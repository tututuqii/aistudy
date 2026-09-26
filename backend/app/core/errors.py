"""统一异常与统一错误响应结构。

响应体固定为：

```json
{
  "error": {
    "code": "not_found",
    "message": "资源不存在",
    "details": null,
    "request_id": "0f8d1c2b3a4e5f60"
  }
}
```

所有异常都必须被结构化处理，禁止静默吞掉。

**422 的 `details` 必须脱敏**：FastAPI 的校验错误每条都带 `input`（有时还有 `ctx`），
原样放进响应体就等于回显用户提交的东西——密码超过 `max_length` 时尤其致命。
所以走 `sanitize_validation_errors()`：敏感字段（`password` / `token` / `api_key`…）
的 `input` / `ctx` 一律换成 `[已脱敏]`，整个请求体级别的错误则递归掩掉敏感键值；
`type` / `msg` / `loc` 全部保留，诊断能力不受影响。
"""

from __future__ import annotations

import re
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.core.logging import get_logger

logger = get_logger(__name__)

REQUEST_ID_HEADER = "X-Request-ID"

STATUS_CODE_TO_ERROR_CODE = {
    status.HTTP_400_BAD_REQUEST: "bad_request",
    status.HTTP_401_UNAUTHORIZED: "unauthorized",
    status.HTTP_403_FORBIDDEN: "forbidden",
    status.HTTP_404_NOT_FOUND: "not_found",
    status.HTTP_405_METHOD_NOT_ALLOWED: "method_not_allowed",
    status.HTTP_409_CONFLICT: "conflict",
    # 422：直接写字面量，避免不同 Starlette 版本常量改名带来的弃用告警。
    422: "validation_error",
    status.HTTP_429_TOO_MANY_REQUESTS: "too_many_requests",
    status.HTTP_500_INTERNAL_SERVER_ERROR: "internal_error",
    status.HTTP_503_SERVICE_UNAVAILABLE: "service_unavailable",
}

# ------------------------------------------------------------ 校验错误的脱敏

#: 敏感字段名（比较时忽略大小写与 `_` / `-`），命中就不回显提交值。
#:
#: 这是独立验收缺陷 D-02 的修复面：FastAPI 的 `exc.errors()` 每条都带 `input`
#: （有时还带 `ctx`），而统一错误处理器原先把它原样放进 `details` ——
#: 于是 `POST /api/admin/login` 提交一个超过 128 位的密码，422 响应就把
#: **密码原文**吐回来，进浏览器历史、Kiosk 日志、截图与任何客户端记录。
#: AU-03 要求凭据不出现在响应面，日志侧本来就干净（只记 path/request_id）。
SENSITIVE_FIELD_NAMES: frozenset[str] = frozenset(
    {
        "password",
        "adminpassword",
        "oldpassword",
        "newpassword",
        "confirmpassword",
        "token",
        "admin_token",
        "accesstoken",
        "refreshtoken",
        "apikey",
        "secret",
        "authorization",
        "credential",
    }
)

#: 替代提交值的固定字样（不含任何原文片段）
REDACTED = "[已脱敏]"


#: 上面那张表按"去掉 `_` / `-`、忽略大小写"后的形态使用（一次算好，别在热路径里重建）
_NORMALIZED_SENSITIVE_NAMES = frozenset(
    re.sub(r"[_\-\s]", "", name).casefold() for name in SENSITIVE_FIELD_NAMES
)


def _is_sensitive_key(key: Any) -> bool:
    """字段名是否承载凭据。用**包含**判断而不是相等判断：

    `X-Admin-Token` → `xadmintoken` 里含着 `admintoken`，`confirm_password` 里含着
    `password`——新加一个"带前缀/后缀的凭据字段"时，默认是不回显，
    而不是默认漏出去（宁可多掩一个字段，也不能少掩一个）。
    """
    normalized = re.sub(r"[_\-\s]", "", str(key)).casefold()
    return any(name in normalized for name in _NORMALIZED_SENSITIVE_NAMES)


def _mask_mapping(value: Any) -> Any:
    """递归掩掉 `{"password": "…"}` 这类敏感键值（整个请求体级别的错误会用到）。"""
    if isinstance(value, dict):
        return {
            key: (REDACTED if _is_sensitive_key(key) else _mask_mapping(item))
            for key, item in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_mask_mapping(item) for item in value]
    return value


def _scrub_text(text: str, secret: str) -> str:
    """把提交值本身从可读文案里抹掉（自定义校验器的 `msg` 可能带上原文）。"""
    if not isinstance(secret, str) or len(secret) < 1:
        return text
    return text.replace(secret, REDACTED)


def sanitize_validation_errors(errors: list[Any]) -> list[Any]:
    """校验错误列表 → 去掉凭据原文，保留定位与原因（`type` / `msg` / `loc`）。

    两条规则，对应两种泄露路径：

    1. 错误**落在敏感字段上**（`loc` 链里有 `password` / `token` / `api_key`…）：
       丢掉 `input` 与 `ctx`，并把 `msg` 里出现的原文换掉；
    2. 错误**落在整个请求体上**（缺字段、多余字段、JSON 解析失败）：`input`
       往往是**整个 body**，所以递归掩掉其中的敏感键值；body 是原始字符串且
       看着含敏感键时整条替换（宁可不给诊断，也不给密码）。
    """
    sanitized: list[Any] = []
    for error in errors:
        if not isinstance(error, dict):
            sanitized.append(error)
            continue
        item = dict(error)
        loc = tuple(item.get("loc") or ())
        field_names = [part for part in loc if isinstance(part, str)]
        sensitive_field = any(_is_sensitive_key(part) for part in field_names)

        if sensitive_field:
            raw_input = item.get("input")
            item.pop("input", None)
            item.pop("ctx", None)
            item["input"] = REDACTED
            if isinstance(raw_input, str) and isinstance(item.get("msg"), str):
                item["msg"] = _scrub_text(item["msg"], raw_input)
        elif loc and loc[0] == "body":
            # 整个请求体级别的错误（缺字段 / 多余字段 / JSON 解析失败）：
            # input 常常就是**整个 body**，里面可能正躺着密码
            body_input = item.get("input")
            if isinstance(body_input, (dict, list, tuple)):
                item["input"] = _mask_mapping(body_input)
            elif isinstance(body_input, str) and any(
                name in body_input.casefold() for name in _NORMALIZED_SENSITIVE_NAMES
            ):
                item["input"] = REDACTED
            if "ctx" in item:
                masked = _mask_mapping(item["ctx"])
                if masked is None:
                    item.pop("ctx")
                else:
                    item["ctx"] = masked

        sanitized.append(item)
    return sanitized



class AppError(Exception):
    """业务异常的基类。抛出后由全局处理器转换成统一错误响应。"""

    def __init__(
        self,
        message: str,
        *,
        code: str = "internal_error",
        status_code: int = status.HTTP_500_INTERNAL_SERVER_ERROR,
        details: Any | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.status_code = status_code
        self.details = details


def _request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "") or "-"


def error_response(
    *,
    code: str,
    message: str,
    status_code: int,
    request_id: str,
    details: Any | None = None,
) -> JSONResponse:
    """构造统一错误响应。"""
    payload = {
        "error": {
            "code": code,
            "message": message,
            "details": details,
            "request_id": request_id,
        }
    }
    return JSONResponse(
        status_code=status_code,
        content=jsonable_encoder(payload),
        headers={REQUEST_ID_HEADER: request_id},
    )


def register_exception_handlers(app: FastAPI) -> None:
    """把全部异常处理器注册到应用上。"""

    @app.exception_handler(AppError)
    async def _handle_app_error(request: Request, exc: AppError) -> JSONResponse:
        request_id = _request_id(request)
        logger.warning(
            "业务异常 | request_id=%s | code=%s | path=%s | %s",
            request_id,
            exc.code,
            request.url.path,
            exc.message,
        )
        return error_response(
            code=exc.code,
            message=exc.message,
            status_code=exc.status_code,
            request_id=request_id,
            details=exc.details,
        )

    @app.exception_handler(StarletteHTTPException)
    async def _handle_http_exception(
        request: Request, exc: StarletteHTTPException
    ) -> JSONResponse:
        request_id = _request_id(request)
        code = STATUS_CODE_TO_ERROR_CODE.get(exc.status_code, "http_error")
        message = exc.detail if isinstance(exc.detail, str) else "请求无法完成"
        return error_response(
            code=code,
            message=message,
            status_code=exc.status_code,
            request_id=request_id,
        )

    @app.exception_handler(RequestValidationError)
    async def _handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        request_id = _request_id(request)
        logger.info(
            "参数校验失败 | request_id=%s | path=%s", request_id, request.url.path
        )
        return error_response(
            code="validation_error",
            message="请求参数不合法",
            status_code=422,
            request_id=request_id,
            # 先脱敏再编码：`exc.errors()` 的 input/ctx 可能是任意对象（D-02）
            details=jsonable_encoder(sanitize_validation_errors(exc.errors())),
        )

    @app.exception_handler(Exception)
    async def _handle_unexpected_error(
        request: Request, exc: Exception
    ) -> JSONResponse:
        request_id = _request_id(request)
        logger.exception(
            "未捕获异常 | request_id=%s | path=%s", request_id, request.url.path
        )
        return error_response(
            code="internal_error",
            message="服务内部错误",
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            request_id=request_id,
        )
