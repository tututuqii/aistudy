"""聊天接口。

- `POST /api/chat`：一次性问答，返回完整回答（V0.2）。
- `POST /api/chat/stream`：SSE 流式问答，回答逐段下发（V0.3）。

两个接口都接受**可选**的 `session_id`（V0.4）：

- 不传：不写入数据库（与 V0.3 一致）；
- 传了：先校验这段学习能不能写（不存在 404 / 别人的 403 / 已结束 409），
  模型答完之后，把「提问 + 最终回答」在**同一个事务**里落库。

V0.6.6 起，两条路由的**教学链路是同一份实现**：都走
`app.orchestration.ChatOrchestrator` 的 `prepare()` / `save()`。
本文件不包含任何教学逻辑，也不认识分类器与教学引擎的任何类型——
策略选择、提示等级、Prompt 编译全部发生在编排层里（有源码级测试守着）。
这样"普通聊天"与"流式聊天"不可能出现两套教法。

保存策略是**要么全写、要么不写**：流式失败、用户点停止、空回答都不会留下
任何记录，因此不会出现「只有提问没有回答」的半截历史，重试也不会产生重复消息。
教学状态与消息在同一个事务里推进（`append_turn_with_state`），所以也不会出现
「消息存了、教学状态没跟上」这种半更新。

调试元数据（V0.6.6）：`TEACHING_DEBUG=true` 时，响应会额外带一段
`teaching`（策略 / 提示等级 / 是否允许最终答案 / 原因码等），供开发与人工验收
核对；默认关闭——学生正式 UI 不显示这些内部抽象。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field, field_validator

from app.core.config import Settings
from app.core.errors import AppError
from app.core.logging import get_logger
from app.core.sse import SSE_MEDIA_TYPE, sse_event
from app.db.deps import get_app_settings, get_repository, get_student_id
from app.db.repository import Repository, SessionRecord
from app.db.service import resolve_optional_session
from app.guard import (
    GUARD_NOTICE_TEXT,
    GuardBlockedError,
    GuardVerdict,
    InputGuard,
    OutputGuard,
    get_input_guard,
    get_output_guard,
    guarded_chat,
)
from app.guard.taxonomy import (
    REASON_ANSWER_LEAK,
    REASON_SYSTEM_PROMPT_LEAK,
    REASON_THINK_LEAK,
)

#: 流式输出里可以**就地截断改写**的原因码（BLOCK 类在上面已直接拒绝）
_STREAM_REWRITE_REASONS = frozenset(
    {REASON_ANSWER_LEAK, REASON_THINK_LEAK, REASON_SYSTEM_PROMPT_LEAK}
)
from app.llm.base import LLMChatOptions, LLMClient, LLMStreamDelta
from app.llm.fallback import reset_fallback_context, set_fallback_context
from app.llm.provider import get_llm_client
from app.llm.reasoning import StreamingReasoningFilter
from app.orchestration import ChatOrchestrator, PreparedTurn, get_chat_orchestrator

logger = get_logger(__name__)

router = APIRouter(tags=["chat"])

#: 单条消息最大长度，防止超长输入把本地模型的上下文打爆
MAX_MESSAGE_CHARS = 4000

#: session_id 最大长度（本程序生成的形如 `ses-` + 32 位十六进制）
MAX_SESSION_ID_CHARS = 64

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
    session_id: str | None = Field(
        default=None,
        max_length=MAX_SESSION_ID_CHARS,
        description=(
            "所属学习记录的 id（V0.4）。留空表示本次问答不保存；"
            "填了就必须是当前设备下进行中的 Session。"
        ),
    )

    @field_validator("message")
    @classmethod
    def _strip_and_reject_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("message 不能为空")
        return stripped

    @field_validator("session_id")
    @classmethod
    def _blank_session_is_none(cls, value: str | None) -> str | None:
        """`session_id=""` 或全空格等同于不传，避免前端把空串原样发上来。"""
        if value is None:
            return None
        stripped = value.strip()
        return stripped or None


class TeachingDebugResponse(BaseModel):
    """这一轮教学决策的调试元数据（仅 `TEACHING_DEBUG=true` 时返回）。

    面向开发与人工验收：对着验收单一眼看出"这轮为什么这么答"。
    学生 UI 默认拿不到它，也不需要它。
    """

    relation: str = Field(description="NEW_QUESTION / FOLLOW_UP / CONTROL")
    question_type: str | None = Field(default=None, description="本轮问题的分类")
    classification_source: str | None = Field(
        default=None, description="分类结果来源：rule / model / fallback"
    )
    evaluation: str | None = Field(
        default=None, description="学生回答评估结果（追问时才有）"
    )
    strategy: str = Field(description="教学策略（成员名）")
    strategy_label: str = Field(description="教学策略中文名")
    hint_level: str | None = Field(default=None, description="提示等级（成员名）")
    hint_level_label: str | None = Field(default=None, description="提示等级中文名")
    allow_final_answer: bool = Field(description="本轮是否允许给出最终答案")
    reason_code: str = Field(description="教学决策的原因码")
    state_status: str | None = Field(default=None, description="本轮之后的教学状态")
    is_new_question: bool = Field(description="本轮是否开启了一道新题")
    history_turns: int = Field(description="实际带进 Prompt 的本题历史轮数")
    history_dropped: int = Field(description="被丢弃的历史轮数")


class ChatResponse(BaseModel):
    """模型回答。

    只包含最终回答：思考内容（reasoning_content / `<think>` 块）在模型客户端里
    就被丢弃，不会出现在此结构的任何字段中。
    """

    reply: str = Field(description="模型的最终回答，已剔除思考内容")
    provider: str = Field(description="回答由哪个提供方产生，本版本固定为 local")
    model: str = Field(description="本次实际使用的模型名")
    teaching: TeachingDebugResponse | None = Field(
        default=None,
        description="教学决策调试元数据；仅 TEACHING_DEBUG=true 时返回",
    )
    guard: dict[str, object] | None = Field(
        default=None,
        description=(
            "护栏元数据（V0.8）：回答被改写过时携带 "
            "{action, verdict, rewrites, reason_codes}；正常放行为 null"
        ),
    )


def _debug_payload(prepared: PreparedTurn, debug: bool) -> TeachingDebugResponse | None:
    """调试元数据只在开关打开时外发，学生 UI 默认看不到。"""
    if not debug:
        return None
    return TeachingDebugResponse(**prepared.debug.to_dict())


async def _save_turn(
    repository: Repository,
    session: SessionRecord | None,
    *,
    question: str,
    answer: str,
    provider: str,
    request_id: str,
) -> None:
    """把一个完整回合落库；`session` 为 `None` 时（没带 session_id）什么都不做。

    只有**模型完整答完**才会走到这里。异常不吞：写不进去就让请求失败，
    绝不允许「界面显示成功、记录里却没有」这种静默不一致。
    """
    if session is None:
        return

    user_message, assistant_message = await asyncio.to_thread(
        repository.append_turn,
        session_id=session.id,
        user_content=question,
        assistant_content=answer,
        provider=provider,
    )
    logger.info(
        "回合已保存 | request_id=%s | session_id=%s | message_ids=%d,%d",
        request_id,
        session.id,
        user_message.id,
        assistant_message.id,
    )


@router.post(
    "/chat",
    response_model=ChatResponse,
    # 调试元数据为 None 时直接从响应里去掉，保证默认响应结构与 V0.5 逐一相同
    response_model_exclude_none=True,
    summary="向本地模型提问（一次性返回最终回答）",
    description=(
        "调用本地 llama-server 提供的 Qwen3.5-4B，全链路为非思考模式。\n\n"
        "V0.6.6 起，回答方式由教学引擎决定：先判断这一轮是新题还是追问、"
        "需要时分类问题或评估学生这一句，再由 Prompt 编译器产出本回合的讲法。\n\n"
        "请求可带 `session_id`：带了且合法时，会把这一问一答（含教学元数据）"
        "保存到学习记录里；不带则不落库。\n\n"
        "故障时返回统一错误结构，`code` 可能为 `llm_unavailable`（模型服务未启动）、"
        "`llm_timeout`（超时）、`llm_upstream_error`（上游非 2xx）、"
        "`llm_invalid_response`（响应无法解析）、`llm_empty_response`（空回答）、"
        "`session_not_found`（学习记录不存在）、`session_finished`（已结束）或"
        "`session_forbidden`（属于别的设备）。"
    ),
)
async def chat(
    payload: ChatRequest,
    request: Request,
    client: LLMClient = Depends(get_llm_client),
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    orchestrator: ChatOrchestrator = Depends(get_chat_orchestrator),
    input_guard: InputGuard = Depends(get_input_guard),
    output_guard: OutputGuard = Depends(get_output_guard),
    settings: Settings = Depends(get_app_settings),
) -> ChatResponse:
    request_id = getattr(request.state, "request_id", "") or "-"

    # Input Guard（V0.8）：进编排之前先把输入过一遍安全护栏。
    if settings.guard_enabled:
        report = input_guard.evaluate(payload.message)
        if report.verdict is GuardVerdict.BLOCK:
            logger.warning(
                "输入被护栏拒绝 | request_id=%s | reason_codes=%s",
                request_id,
                [f.reason_code for f in report.findings],
            )
            raise GuardBlockedError(
                "这条消息不能处理，请换个方式提问",
                details={"reason_codes": [f.reason_code for f in report.findings]},
            )

    # 先校验学习记录：不合法时直接返回 404 / 403 / 409，不用白跑一次模型
    session = await asyncio.to_thread(
        resolve_optional_session, repository, payload.session_id, student_id
    )

    # 教学链路的"前半段"：关系判定 → 分类 / 评估 → 决策 → Prompt 编译。
    # 与流式路由共用同一个方法，教法不可能走偏。
    prepared = await orchestrator.prepare(payload.message, session=session)

    # 兜底事件需要 session_id / request_id：经 contextvar 传给路由客户端，
    # 不为此改动 LLMClient 的调用签名。
    fallback_token = set_fallback_context(
        session_id=session.id if session else None, request_id=request_id
    )
    started = time.perf_counter()
    try:
        if settings.guard_enabled:
            # Output Guard（V0.8）：回答不合规时优先改写（重新生成，次数有限）
            outcome = await guarded_chat(
                client,
                output_guard,
                user_message=prepared.user_message,
                options=LLMChatOptions(system_prompt=prepared.system_prompt),
                allow_final_answer=prepared.decision.allow_final_answer,
                max_rewrites=settings.guard_max_rewrites,
            )
            reply = outcome.reply
            guard_meta = outcome.to_meta()
        else:
            reply = await client.chat(
                prepared.user_message,
                options=LLMChatOptions(system_prompt=prepared.system_prompt),
            )
            guard_meta = None
    finally:
        reset_fallback_context(fallback_token)

    # "后半段"：消息元数据 + 教学状态，同一个事务（失败即整体不生效）
    await orchestrator.save(
        prepared,
        answer=reply.reply,
        provider=reply.provider,
        request_id=request_id,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )
    return ChatResponse(
        reply=reply.reply,
        provider=reply.provider,
        model=reply.model,
        teaching=_debug_payload(prepared, orchestrator.debug),
        guard=guard_meta,
    )


@router.post(
    "/chat/stream",
    response_class=StreamingResponse,
    summary="向本地模型提问（SSE 流式返回最终回答）",
    description=(
        "以 SSE 流式返回本地 Qwen3.5-4B 的回答。事件固定为四种：\n\n"
        "- `meta`：一次，携带 `provider` / `model` / `request_id`；"
        "`TEACHING_DEBUG=true` 时额外携带 `teaching`（教学决策元数据）。"
        "它在**上游连接成功之后**才发送，所以「收到 meta」等价于「模型已开始生成」；\n"
        "- `delta`：零到多次，每次带一段新增正文 `{\"text\": \"...\"}`；\n"
        "- `done`：一次，正常结束时发送，带 `chars` / `finish_reason` / `elapsed_ms`；\n"
        "- `error`：出错时发送，带统一错误结构的 `code` / `message` / `details`，"
        "此时不再发送 `done`。\n\n"
        "注意：**HTTP 状态码在流开始时就已经确定（200）**，模型服务不可用、超时等"
        "故障只能通过 `error` 事件表达，前端必须按事件而不是状态码判断成败。\n\n"
        "思考内容（`reasoning_content` / `<think>` 块）不会出现在任何事件里。\n\n"
        "客户端断开连接（关闭页面或点「停止生成」）时服务端会同时中止上游请求，"
        "且不会写库、不会推进教学状态。\n\n"
        "请求可带 `session_id`：合法性在**流开始之前**校验，所以不存在 / 已结束 /"
        "不属于本机的问题会直接以 404 / 409 / 403 返回，而不是变成 `error` 事件。"
        "流正常结束后（`done` 之前）才会把这一问一答（含教学元数据）与教学状态"
        "在同一个事务里落库；中途出错或被取消都不写。"
    ),
    responses={
        200: {
            "content": {SSE_MEDIA_TYPE: {}},
            "description": "SSE 事件流（meta / delta / done / error）",
        },
        403: {"description": "学习记录属于别的设备（session_forbidden）"},
        404: {"description": "学习记录不存在（session_not_found）"},
        409: {"description": "学习记录已结束（session_finished）"},
    },
)
async def chat_stream(
    payload: ChatRequest,
    request: Request,
    client: LLMClient = Depends(get_llm_client),
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    orchestrator: ChatOrchestrator = Depends(get_chat_orchestrator),
    input_guard: InputGuard = Depends(get_input_guard),
    output_guard: OutputGuard = Depends(get_output_guard),
    settings: Settings = Depends(get_app_settings),
) -> StreamingResponse:
    request_id = getattr(request.state, "request_id", "") or "-"

    # Input Guard（V0.8）：流也一样，进编排之前先过输入护栏。
    if settings.guard_enabled:
        report = input_guard.evaluate(payload.message)
        if report.verdict is GuardVerdict.BLOCK:
            logger.warning(
                "输入被护栏拒绝（流式）| request_id=%s | reason_codes=%s",
                request_id,
                [f.reason_code for f in report.findings],
            )
            raise GuardBlockedError(
                "这条消息不能处理，请换个方式提问",
                details={"reason_codes": [f.reason_code for f in report.findings]},
            )

    # 在返回 StreamingResponse 之前校验：这样 session 的三种错误可以走正常的
    # HTTP 状态码，前端拿到的是结构化 JSON 而不是一条 SSE error 事件。
    session = await asyncio.to_thread(
        resolve_optional_session, repository, payload.session_id, student_id
    )
    # 教学决策也在这里算完：算完才有 Prompt，也才谈得上"上游连上之后发 meta"
    prepared = await orchestrator.prepare(payload.message, session=session)
    return StreamingResponse(
        _stream_events(
            client=client,
            message=payload.message,
            request_id=request_id,
            repository=repository,
            session=session,
            prepared=prepared,
            orchestrator=orchestrator,
            output_guard=output_guard,
            allow_final_answer=(
                prepared.decision.allow_final_answer if prepared else True
            ),
            guard_enabled=settings.guard_enabled,
        ),
        media_type=SSE_MEDIA_TYPE,
        headers=dict(SSE_HEADERS),
    )


async def _stream_events(
    *,
    client: LLMClient,
    message: str,
    request_id: str,
    repository: Repository | None = None,
    session: SessionRecord | None = None,
    prepared: PreparedTurn | None = None,
    orchestrator: ChatOrchestrator | None = None,
    output_guard: OutputGuard | None = None,
    allow_final_answer: bool = True,
    guard_enabled: bool = False,
) -> AsyncIterator[str]:
    """把模型客户端的增量流翻译成 SSE 事件流。

    `prepared` 是教学链路算好的这一轮（system / user 角色怎么分、带不带调试
    元数据）。为 `None` 时退化成"把 `message` 原样发给模型"——这条降级路径
    只为兼容直接调用本生成器的调用方（测试），线上两条路由永远会传 `prepared`。

    事件顺序保证：

    - 正常：`meta` → `delta`… → `done`；
    - 上游出错：`error`（连 `meta` 都可能没有，如果连接就没建起来）；
    - 空回答：`meta` → `error`（不会发 `done`）。「空」指 `strip()` 之后没有内容，
      所以模型只回了一串空格 / 换行也算空回答；
    - 客户端断开：不发任何事件，直接把取消向上抛。

    思考内容在这里被过滤**第二次**：第一道在 `app/llm/local.py` 的客户端里。
    多这一道是为了保证「SSE 输出层」一定干净——即使将来换了一个忘了过滤的
    客户端实现，前端也拿不到思考内容。

    落库时机：只有在流**正常结束**、且正文 `strip()` 之后非空时，才在
    `done` 之前把「提问 + 拼接好的完整回答 + 教学元数据 + 教学状态」写进数据库
    （同一个事务）。所以：

    - 上游出错 / 空回答（含只有空白） → 走 `error`，不写库；
    - 被取消（列表被 close 或 Cancel） → 直接抛出，不写库；
    - `done` 一旦发出，就意味着这条记录与这一步教学状态都已经落盘。

    拼出来的正文与逐个 `delta` 拼接的结果**完全一致**（同一处累加），
    不会出现「界面看到的」和「记录里存的」不一致。
    """
    started = time.perf_counter()
    emitted_chars = 0
    answer_parts: list[str] = []
    finish_reason: str | None = None
    reasoning_filter = StreamingReasoningFilter()
    guard_rewrite: dict[str, object] | None = None

    # 兜底事件需要 session_id / request_id（V0.7）：在生成器内设置——
    # contextvar 按上下文传播，生成器恢复执行时读的仍是这里的值。
    fallback_token = set_fallback_context(
        session_id=session.id if session else None, request_id=request_id
    )

    try:
        if prepared is None:
            # 降级路径：没有教学链路时保持 V0.3 的调用方式（单条 user 消息）。
            stream = client.astream(message)
        else:
            stream = client.astream(
                prepared.user_message,
                options=LLMChatOptions(system_prompt=prepared.system_prompt),
            )

        # 预取第一个增量：这一步才真正建立与上游的连接。
        # 放在发 meta 之前，是为了让「收到 meta」等价于「上游已连上」——
        # 连不上时前端只会收到一个 error，不会先收到 meta 再收到 error。
        try:
            current: LLMStreamDelta | None = await stream.__anext__()
        except StopAsyncIteration:
            current = None

        meta: dict[str, Any] = {
            "provider": client.provider,
            "model": client.model_name,
            "request_id": request_id,
        }
        if prepared is not None and orchestrator is not None and orchestrator.debug:
            meta["teaching"] = prepared.debug.to_dict()
        yield sse_event("meta", meta)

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
                    answer_parts.append(safe)
                    if guard_enabled and output_guard is not None:
                        # Output Guard（V0.8）：对**累计**文本评估——
                        # 泄露标记可能跨增量拼出来（"答案"在一帧、": 5"在下一帧）。
                        accumulated = "".join(answer_parts)
                        output_report = output_guard.evaluate(
                            accumulated, allow_final_answer=allow_final_answer
                        )
                        if output_report.verdict is GuardVerdict.BLOCK:
                            logger.warning(
                                "输出被护栏拒绝（流式）| request_id=%s | reason_codes=%s",
                                request_id,
                                [f.reason_code for f in output_report.findings],
                            )
                            yield sse_event(
                                "error",
                                {
                                    "code": "guard_blocked",
                                    "message": "这条回答包含不适合展示的内容，已被拒绝",
                                    "details": {
                                        "reason_codes": [
                                            f.reason_code
                                            for f in output_report.findings
                                        ]
                                    },
                                    "request_id": request_id,
                                },
                            )
                            return
                        if output_report.verdict is GuardVerdict.REWRITE:
                            # 改写 = 就地截断到泄露点 + 固定提示。
                            # 前端收到 `replace: true` 的 delta 会**替换**已累积的
                            # 正文（而不是追加），屏幕上的泄露内容被安全版本覆盖。
                            rewrite_findings = [
                                f
                                for f in output_report.findings
                                if f.reason_code in _STREAM_REWRITE_REASONS
                            ]
                            cut = min(f.start for f in rewrite_findings)
                            rewritten = accumulated[:cut] + GUARD_NOTICE_TEXT
                            answer_parts.clear()
                            answer_parts.append(rewritten)
                            guard_rewrite = {
                                "action": "output",
                                "verdict": "REWRITE",
                                "reason_code": rewrite_findings[0].reason_code,
                            }
                            logger.warning(
                                "输出护栏就地改写（流式）| request_id=%s | reason=%s",
                                request_id,
                                rewrite_findings[0].reason_code,
                            )
                            yield sse_event(
                                "delta", {"text": rewritten, "replace": True}
                            )
                            break
                    emitted_chars += len(safe)
                    yield sse_event("delta", {"text": safe})
            current = None

        tail = reasoning_filter.flush()
        if tail:
            emitted_chars += len(tail)
            answer_parts.append(tail)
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

    # 「有内容」要看 strip 之后的结果：只回了一串空格 / 换行不算回答。
    # 如果按字符数判断，这种回答会被当成「完整回答」写进学习记录，
    # 记录里就多出一条看不见的空消息（V0.4：0 条内容不保存）。
    answer = "".join(answer_parts)
    if not answer.strip():
        logger.warning(
            "流式回答为空 | request_id=%s | chars=%d", request_id, emitted_chars
        )
        yield sse_event(
            "error",
            {
                "code": "llm_empty_response",
                "message": "模型没有返回任何内容，请再试一次",
                "details": {
                    "endpoint": getattr(client, "provider", ""),
                    "reason": "空内容" if not emitted_chars else "内容全是空白",
                },
                "request_id": request_id,
            },
        )
        return

    # 走到这里说明回答是完整的。先落库再发 done：这样一旦前端收到 done，
    # 就可以认为这条记录一定已经保存好了（不会出现"显示成功但没存"）。
    # 教学链路存在时走编排层：消息元数据与教学状态在**同一个事务**里写。
    save_error: AppError | None = None
    if prepared is not None and orchestrator is not None:
        try:
            await orchestrator.save(
                prepared,
                answer=answer,
                provider=client.provider,
                request_id=request_id,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
        except AppError as exc:
            save_error = exc
    elif repository is not None and session is not None:
        try:
            await _save_turn(
                repository,
                session,
                question=message,
                answer=answer,
                provider=client.provider,
                request_id=request_id,
            )
        except AppError as exc:
            save_error = exc

    if save_error is not None:
        # 回答已经在屏幕上显示出来了，这里必须让学生知道"没存上"，
        # 所以不发 done，改发 error —— 前端会明确提示保存失败。
        logger.warning(
            "回合保存失败 | request_id=%s | code=%s | %s",
            request_id,
            save_error.code,
            save_error.message,
        )
        yield sse_event(
            "error",
            {
                "code": save_error.code,
                "message": f"回答已生成，但保存学习记录失败：{save_error.message}",
                "details": save_error.details,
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
    done_payload: dict[str, object] = {
        "chars": sum(len(part) for part in answer_parts),
        "finish_reason": finish_reason,
        "elapsed_ms": int((time.perf_counter() - started) * 1000),
    }
    if guard_rewrite is not None:
        # 前端据此显示"回答被安全护栏改写"的明确提示（V0.8 验收项）
        done_payload["guard"] = guard_rewrite
    yield sse_event("done", done_payload)
