"""教学状态接口（V0.6.3）。

本版本只开放一个操作：

```text
POST /api/sessions/{id}/teaching/reset    放弃当前这道题，回到空闲
```

它就是 V0.6.3 要求的「显式 reset API」：让学生（以及后续版本的「新题」按钮）
能主动结束当前教学流程，而不必等系统自己判定。语义是
`ACTIVE → ABANDONED → IDLE`——正在进行的题被标成"已放弃"留在库里，
然后写入一行空闲状态；已经是空闲时原样返回（幂等）。

**它不改变对话行为。** 本接口只动教学状态，不碰消息、不碰生成链路：
`app/api/chat.py` 至今不引用教学包（有源码级测试守着），真实问答与 V0.5
完全一致。把教学引擎接进聊天是 V0.6.6 的事。

关于归属与状态：复用 `app.db.service.resolve_session()`，所以"不存在 / 不属于
本机 / 已结束"分别得到 404 / 403 / 409，与 Session 接口保持同一套规则。
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.core.logging import get_logger
from app.db.deps import get_repository, get_student_id
from app.db.repository import Repository
from app.db.service import resolve_session
from app.llm.base import LLMClient
from app.llm.provider import get_llm_client
from app.teaching.service import (
    TeachingStateService,
    build_teaching_state_service,
)
from app.teaching.state import TeachingState

logger = get_logger(__name__)

router = APIRouter(tags=["teaching"])


class TeachingStateResponse(BaseModel):
    """当前教学状态。

    前半部分是 V0.6.3 契约的 9 个字段（与 `TeachingState.to_dict()` 一一对应），
    后半部分是给人和前端看的中文名——中文名不塞进契约本身，现取。
    """

    session_id: str = Field(description="归属的 Session")
    status: str = Field(description="IDLE / ACTIVE / SOLVED / ABANDONED")
    strategy: str | None = Field(
        default=None, description="当前这道题的教学策略；空闲时可能为 null"
    )
    anchor_message_id: int | None = Field(
        default=None, description="开启当前这道题的那条用户消息 id"
    )
    hint_level: str | None = Field(
        default=None, description="当前提示等级（如 L1_DIRECTION）；不涉及时为 null"
    )
    failed_attempts: int = Field(description="当前这道题上失败的次数")
    stuck_count: int = Field(description="学生连续表示卡住的次数")
    last_evaluation: str | None = Field(
        default=None, description="最近一次学生回答评估结果（取值域属 V0.6.4）"
    )
    updated_at: str = Field(description="最近一次更新时间（UTC，ISO 8601）")

    status_label: str = Field(description="教学状态中文名")
    strategy_label: str | None = Field(default=None, description="策略中文名")
    hint_level_label: str | None = Field(default=None, description="提示等级中文名")
    hint_level_number: int | None = Field(
        default=None, description="提示等级号（0～6）；不涉及时为 null"
    )


def get_teaching_state_service(
    repository: Repository = Depends(get_repository),
    client: LLMClient = Depends(get_llm_client),
) -> TeachingStateService:
    """FastAPI 依赖：每个请求装配一个教学状态服务。

    只依赖既有的 `get_repository` 与 `get_llm_client`，所以测试里覆盖那两个
    依赖就能把整条链换成假实现（临时数据库 + 假模型客户端），不需要真实模型。
    """
    return build_teaching_state_service(repository, client)


def _state_payload(state: TeachingState) -> TeachingStateResponse:
    return TeachingStateResponse(
        **state.to_dict(),
        status_label=state.status_label,
        strategy_label=state.strategy_label,
        hint_level_label=state.hint_level_label,
        hint_level_number=state.hint_level_number,
    )


@router.post(
    "/sessions/{session_id}/teaching/reset",
    response_model=TeachingStateResponse,
    summary="放弃当前这道题（重置教学状态）",
    description=(
        "把当前教学状态从 `ACTIVE` 推到 `ABANDONED`，再写入 `IDLE`：\n"
        "正在进行的题被标记为「已放弃」留在库里，之后回到空闲。\n\n"
        "已经是空闲状态时原样返回（幂等）。从未有过教学状态的 Session\n"
        "会得到一行 `IDLE`——「重置过」本身是一次有意义的动作。\n\n"
        "不存在返回 404 `session_not_found`，属于别的学生返回 403\n"
        "`session_forbidden`，已结束返回 409 `session_finished`。\n\n"
        "本接口**不影响聊天行为**：它只改教学状态。"
    ),
)
async def reset_teaching_state(
    session_id: str,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    service: TeachingStateService = Depends(get_teaching_state_service),
) -> TeachingStateResponse:
    # 先校验归属与状态：不存在 / 别人的 / 已结束 都在这里被挡住
    session = await asyncio.to_thread(
        resolve_session, repository, session_id, student_id
    )
    state = await asyncio.to_thread(service.reset, session.id)
    logger.info(
        "教学状态已重置（接口） | session_id=%s | status=%s", session.id, state.status.name
    )
    return _state_payload(state)
