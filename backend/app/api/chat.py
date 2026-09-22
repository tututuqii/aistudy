"""聊天接口。

- `POST /api/chat`：一次性问答，返回完整回答（V0.2）。
- `POST /api/chat/stream`：SSE 流式问答，回答逐段下发（V0.3）。

会话历史（Session）、问题分类、教学策略、多模态输入都**不属于**这两个接口。
两个接口都只把**当前这一轮**学生消息发给模型——也就是说模型看不到上一轮，
会话记忆属于后续版本。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.sse import SSE_MEDIA_TYPE, sse_event
from app.llm.base import LLMClient, LLMStreamDelta
from app.llm.provider import get_llm_client
from app.llm.reasoning import StreamingReasoningFilter

logger = get_logger(__name__)

router = APIRouter(tags=["chat"])

#: 单条消息最大长度，防止超长输入把本地模型的上下文打爆
MAX_MESSAGE_CHARS = 4000

#: 流式响应的响应头。
#: `no-cache, no-transform` 防止中间层缓存或改写；`X-Accel-Buffering: no`
#: 让 nginx 一类反向代理不要缓冲——否则流式会被攒成一个整包再吐，等于没流式。
SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "X-Accel-Buffering": "no",
}


class ChatRequest(BaseModel):
    """学生这一轮的问题。"""

    message: str = Field(
        min_length=1,
        max_length=MAX_MESSAGE_CHARS,
        description="学生的问题，不能为空",
    )

    @field_validator("message")
    @classmethod
    def _strip_and_reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("message 不能为空")
        return stripped


class ChatResponse(BaseModel):
    """模型回答。

    只包含最终回答：思考内容（reasoning_content / `<think>` 块）在模型客户端里
    就被丢弃，不会出现在此结构的任何字段中。
    """

    reply: str = Field(description="模型的最终回答，已剔除思考内容")
    provider: str = Field(description="回答由哪个提供方产生，本版本固定为 local")
    model: str = Field(description="本次实际使用的模型名")


@router.post(
    "/chat",
    response_model=ChatResponse,
    summary="向本地模型提问（一次性返回最终回答）",
    description=(
        "调用本地 llama-server 提供的 Qwen3.5-4B，全链路为非思考模式。\n\n"
        "故障时返回统一错误结构，`code` 可能为 `llm_unavailable`（模型服务未启动）、"
        "`llm_timeout`（超时）、`llm_upstream_error`（上游非 2xx）、"
        "`llm_invalid_response`（响应无法解析）或 `llm_empty_response`（空回答）。"
    ),
)
async def chat(
    payload: ChatRequest,
    client: LLMClient = Depends(get_llm_client),
) -> ChatResponse:
    reply = await client.chat(payload.message)
    return ChatResponse(
        reply=reply.reply,
        provider=reply.provider,
        model=reply.model,
    )


@router.post(
    "/chat/stream",
    response_class=StreamingResponse,
    summary="向本地模型提问（SSE 流式返回最终回答）",
    description=(
        "以 SSE 流式返回本地 Qwen3.5-4B 的回答。事件固定为四种：\n\n"
        "- `meta`：一次，携带 `provider` / `model` / `request_id`。"
        "它在**上游连接成功之后**才发送，所以「收到 meta」等价于「模型已开始生成」；\n"
        "- `delta`：零到多次，每次带一段新增正文 `{\"text\": \"...\"}`；\n"
        "- `done`：一次，正常结束时发送，带 `chars` / `finish_reason` / `elapsed_ms`；\n"
        "- `error`：出错时发送，带统一错误结构的 `code` / `message` / `details`，"
        "此时不再发送 `done`。\n\n"
        "注意：**HTTP 状态码在流开始时就已经确定（200）**，模型服务不可用、超时等"
        "故障只能通过 `error` 事件表达，前端必须按事件而不是状态码判断成败。\n\n"
        "思考内容（`reasoning_content` / `<think>` 块）不会出现在任何事件里。\n\n"
        "客户端断开连接（关闭页面或点「停止生成」）时服务端会同时中止上游请求。"
    ),
    responses={
        200: {
            "content": {SSE_MEDIA_TYPE: {}},
            "description": "SSE 事件流（meta / delta / done / error）",
        }
    },
)
async def chat_stream(
    payload: ChatRequest,
    request: Request,
    client: LLMClient = Depends(get_llm_client),
) -> StreamingResponse:
    request_id = getattr(request.state, "request_id", "") or "-"
    return StreamingResponse(
        _stream_events(
            client=client,
            message=payload.message,
            request_id=request_id,
        ),
        media_type=SSE_MEDIA_TYPE,
        headers=dict(SSE_HEADERS),
    )


async def _stream_events(
    *,
    client: LLMClient,
    message: str,
    request_id: str,
) -> AsyncIterator[str]:
    """把模型客户端的增量流翻译成 SSE 事件流。

    事件顺序保证：

    - 正常：`meta` → `delta`… → `done`；
    - 上游出错：`error`（连 `meta` 都可能没有，如果连接就没建起来）；
    - 空回答：`meta` → `error`（不会发 `done`）；
    - 客户端断开：不发任何事件，直接把取消向上抛。

    思考内容在这里被过滤**第二次**：第一道在 `app/llm/local.py` 的客户端里。
    多这一道是为了保证「SSE 输出层」一定干净——即使将来换了一个忘了过滤的
    客户端实现，前端也拿不到思考内容。
    """
    started = time.perf_counter()
    emitted_chars = 0
    finish_reason: str | None = None
    reasoning_filter = StreamingReasoningFilter()

    try:
        stream = client.astream(message)

        # 预取第一个增量：这一步才真正建立与上游的连接。
        # 放在发 meta 之前，是为了让「收到 meta」等价于「上游已连上」——
        # 连不上时前端只会收到一个 error，不会先收到 meta 再收到 error。
        try:
            current: LLMStreamDelta | None = await stream.__anext__()
        except StopAsyncIteration:
            current = None

        yield sse_event(
            "meta",
            {
                "provider": client.provider,
                "model": client.model_name,
                "request_id": request_id,
            },
        )

        while True:
            if current is None:
                try:
                    current = await stream.__anext__()
                except StopAsyncIteration:
                    break

            if current.finish_reason:
                finish_reason = current.finish_reason
            if current.text:
                safe = reasoning_filter.feed(current.text)
                if safe:
                    emitted_chars += len(safe)
                    yield sse_event("delta", {"text": safe})
            current = None

        tail = reasoning_filter.flush()
        if tail:
            emitted_chars += len(tail)
            yield sse_event("delta", {"text": tail})

    except asyncio.CancelledError:
        # 客户端断开或用户点了「停止生成」。这里不能吞掉：要让 Starlette
        # 正常走完取消流程，同时记一条日志便于排查「回答为什么只出来一半」。
        logger.info(
            "流式问答被取消 | request_id=%s | reply_chars=%d",
            request_id,
            emitted_chars,
        )
        raise
    except AppError as exc:
        logger.warning(
            "流式问答失败 | request_id=%s | code=%s | %s",
            request_id,
            exc.code,
            exc.message,
        )
        yield sse_event(
            "error",
            {
                "code": exc.code,
                "message": exc.message,
                "details": exc.details,
                "request_id": request_id,
            },
        )
        return
    except Exception:
        logger.exception("流式问答出现未预期异常 | request_id=%s", request_id)
        yield sse_event(
            "error",
            {
                "code": "internal_error",
                "message": "服务内部错误",
                "details": None,
                "request_id": request_id,
            },
        )
        return

    if emitted_chars == 0:
        logger.warning("流式回答为空 | request_id=%s", request_id)
        yield sse_event(
            "error",
            {
                "code": "llm_empty_response",
                "message": "模型没有返回任何内容，请再试一次",
                "details": {"endpoint": getattr(client, "provider", "")},
                "request_id": request_id,
            },
        )
        return

    logger.info(
        "流式问答完成 | request_id=%s | reply_chars=%d | finish_reason=%s",
        request_id,
        emitted_chars,
        finish_reason,
    )
    yield sse_event(
        "done",
        {
            "chars": emitted_chars,
            "finish_reason": finish_reason,
            "elapsed_ms": int((time.perf_counter() - started) * 1000),
        },
    )
