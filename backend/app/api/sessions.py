"""学习 Session 接口。

三个操作（`V0.4.md` 要求的最小集合）：

```text
POST /api/sessions                     开始学习：创建一个 Session
POST /api/sessions/{id}/end             结束本次学习
GET  /api/sessions/{id}/messages        读取这段学习的消息记录
```

本模块**不写 SQL**（走 `app.db.repository`），也**不做归属/状态判断**
（走 `app.db.service`）。所有失败都抛 `app.db.errors` 里的结构化异常，
由 `app.core.errors` 统一转成错误响应。

关于「当前学生」
----------------
V0.4 没有登录（登录是禁止项）。身份来自请求头 `X-Student-Id`：前端首次打开
时生成一个随机 id 存进 localStorage，后端按需建 `students` 行；不带请求头时
回落到默认学生 `local`。这是**设备本地匿名标识**，不是账号体系。
"""

from __future__ import annotations

import asyncio
from typing import Literal, get_args

from fastapi import APIRouter, Depends, status
from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.db.deps import get_repository, get_student_id
from app.db.errors import SessionNotFoundError
from app.db.repository import MessageRecord, Repository, SessionRecord
from app.db.schema import SUBJECT_LABELS
from app.db.service import resolve_session

logger = get_logger(__name__)

router = APIRouter(tags=["sessions"])

#: 可选科目。必须与 `schema.SESSION_SUBJECTS` 保持一致
#: （`tests/test_session_api.py` 有一条用例专门守这个不变量）。
Subject = Literal["math", "chinese", "english", "other"]

#: Session 标题长度上限（本版本前端不填标题，留给后续版本用）
MAX_TITLE_CHARS = 120


class CreateSessionRequest(BaseModel):
    """开始一段学习。"""

    subject: Subject = Field(description="科目：math / chinese / english / other")
    title: str = Field(
        default="",
        max_length=MAX_TITLE_CHARS,
        description="可选标题，留空则由前端按科目显示",
    )


class SessionResponse(BaseModel):
    """一段学习的完整描述。"""

    id: str = Field(description="Session id，后续问答与读取记录都要带它")
    student_id: str = Field(description="归属学生（设备本地匿名标识）")
    subject: str = Field(description="科目代码")
    subject_label: str = Field(description="科目中文名，由服务端统一给出")
    title: str = Field(description="标题，可能为空")
    status: str = Field(description="active（进行中）或 finished（已结束）")
    created_at: str = Field(description="创建时间（UTC，ISO 8601）")
    updated_at: str = Field(description="最近一次写入消息的时间")
    ended_at: str | None = Field(default=None, description="结束时间，未结束为 null")
    message_count: int = Field(description="已保存的消息条数（含提问与回答）")


class MessageResponse(BaseModel):
    """一条已保存的消息。

    只包含最终回答：思考内容在模型客户端就被丢弃，不会进入数据库。

    后四项是 **V0.6.6 的教学元数据**（回合级，提问与回答两行同值）。
    旧消息（V0.6.6 之前写入的）这四项都是 `null`——"没有这一项"与
    "这一项是空"必须能分开看。
    """

    id: int = Field(description="自增主键，同时决定消息顺序")
    role: str = Field(description="user 或 assistant")
    content: str = Field(description="消息正文")
    provider: str | None = Field(
        default=None, description="回答由谁产生（仅 assistant 有）"
    )
    created_at: str = Field(description="写入时间（UTC，ISO 8601）")
    question_type: str | None = Field(
        default=None, description="这一轮问题的分类结果（V0.6.6）"
    )
    teaching_strategy: str | None = Field(
        default=None, description="产生这条回答的教学策略（V0.6.6）"
    )
    hint_level: int | None = Field(
        default=None, description="产生这条回答时的提示等级号 0～6（V0.6.6）"
    )
    allow_final_answer: bool | None = Field(
        default=None, description="当时是否允许给出最终答案（V0.6.6）"
    )


class SessionMessagesResponse(BaseModel):
    """一次读取的返回：Session 元信息 + 全部消息。"""

    session: SessionResponse
    messages: list[MessageResponse]


def _session_payload(session: SessionRecord, message_count: int) -> SessionResponse:
    return SessionResponse(
        id=session.id,
        student_id=session.student_id,
        subject=session.subject,
        subject_label=SUBJECT_LABELS.get(session.subject, session.subject),
        title=session.title,
        status=session.status,
        created_at=session.created_at,
        updated_at=session.updated_at,
        ended_at=session.ended_at,
        message_count=message_count,
    )


def _message_payload(message: MessageRecord) -> MessageResponse:
    return MessageResponse(
        id=message.id,
        role=message.role,
        content=message.content,
        provider=message.provider,
        created_at=message.created_at,
        question_type=message.question_type,
        teaching_strategy=message.teaching_strategy,
        hint_level=message.hint_level,
        allow_final_answer=message.allow_final_answer,
    )


@router.post(
    "/sessions",
    response_model=SessionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="开始学习（创建 Session）",
    description=(
        "创建一段学习记录。返回的 `id` 要作为 `session_id` 传给\n"
        "`POST /api/chat` 与 `POST /api/chat/stream`，消息才会被保存。\n\n"
        "不带 `X-Student-Id` 请求头时归属默认学生 `local`。"
    ),
)
async def create_session(
    payload: CreateSessionRequest,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
) -> SessionResponse:
    session = await asyncio.to_thread(
        repository.create_session,
        student_id=student_id,
        subject=payload.subject,
        title=payload.title.strip(),
    )
    logger.info(
        "学习 Session 已创建 | session_id=%s | subject=%s | student=%s",
        session.id,
        session.subject,
        student_id,
    )
    return _session_payload(session, message_count=0)


@router.post(
    "/sessions/{session_id}/end",
    response_model=SessionResponse,
    summary="结束本次学习",
    description=(
        "把 Session 置为 `finished`。已结束的 Session 不能再读写：\n"
        "重复结束返回 409 `session_finished`；不存在返回 404 `session_not_found`；\n"
        "属于别的学生返回 403 `session_forbidden`。"
    ),
)
async def end_session(
    session_id: str,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
) -> SessionResponse:
    # 先校验：不存在 / 别人的 / 已结束 都在这里被挡住（已结束会抛 409）
    session = await asyncio.to_thread(
        resolve_session, repository, session_id, student_id
    )
    ended = await asyncio.to_thread(repository.end_session, session.id)
    if ended is None:  # pragma: no cover - 刚校验过，理论上不会发生
        raise SessionNotFoundError(
            "学习记录不存在", details={"session_id": session_id}
        )
    count = await asyncio.to_thread(repository.count_messages, ended.id)
    logger.info(
        "学习 Session 已结束 | session_id=%s | messages=%d", ended.id, count
    )
    return _session_payload(ended, message_count=count)


@router.get(
    "/sessions/{session_id}/messages",
    response_model=SessionMessagesResponse,
    summary="读取一段学习的消息记录",
    description=(
        "按时间正序返回消息，用于前端重新打开页面后恢复记录。\n\n"
        "只读取最终回答，不包含思考内容。已结束的 Session 同样返回 409，"
        "与写入保持一致（V0.4 还没有历史列表入口）。"
    ),
)
async def list_session_messages(
    session_id: str,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
) -> SessionMessagesResponse:
    session = await asyncio.to_thread(
        resolve_session, repository, session_id, student_id
    )
    messages = await asyncio.to_thread(repository.list_messages, session.id)
    return SessionMessagesResponse(
        session=_session_payload(session, message_count=len(messages)),
        messages=[_message_payload(message) for message in messages],
    )


#: 供测试断言 Literal 与 schema 常量一致
SUBJECT_LITERALS: tuple[str, ...] = get_args(Subject)
