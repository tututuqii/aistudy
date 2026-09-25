"""家长后台接口（V0.9 读画像，V1.0 起要求家长身份）。

三条路由，职责分明：

- `GET /api/profile/summary`：**首页要看的数字**（今日 + 累计 + 薄弱点 +
  重复错误 + 独立完成比例），全部由确定性聚合算出；
- `GET /api/profile/sessions`：次级——最近的学习记录列表；
- `GET /api/profile/sessions/{id}/messages`：次级——某段学习的消息记录。

统计口径（"今日"、"独立完成"、"知识点粒度"）随响应一起返回（`definitions`），
页面上直接展示给家长——数字有定义才可核对。所有查询**不经过任何模型**。

V1.0：三条路由全部要求 `require_admin`。学生端页面本来就不调它们（问答题与
错题流程都不需要画像），所以加鉴权不改变任何学生可见行为；但家长后台的数据
是"谁的学习记录、卡在哪、错了什么"，一个能背下 `/dashboard` 地址的小学生
不该读得到它。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from app.admin.deps import require_admin
from app.db.deps import get_student_id
from app.profile import LearningProfileService, get_learning_profile_service

router = APIRouter(tags=["profile"])


# ---------------------------------------------------------------- 响应模型


class TodayStatsResponse(BaseModel):
    study_seconds: int = Field(description="今日作答耗时之和（秒）")
    study_display: str = Field(description="今日学习时间的人类可读形式")
    session_count: int = Field(description="今日有多少段学习记录有事件")
    question_count: int = Field(description="今日提问数")
    active_window: dict[str, str] | None = Field(
        default=None, description="今日首次/最后一次学习的时间（本地时间 HH:MM）"
    )


class OverallStatsResponse(BaseModel):
    session_count: int
    question_count: int
    attempt_count: int = Field(description="有确定性对错判定的作答数")
    event_count: int
    subject_counts: list[dict[str, Any]] = Field(description="各科目提问数")
    hint_distribution: list[dict[str, Any]] = Field(
        description="L0-L2 / L3-L4 / L5-L6 提示分布（外加未标注）"
    )
    independent_completion: dict[str, Any] = Field(
        description="独立完成比例：{completed, total, rate}"
    )


class ProfileSummaryResponse(BaseModel):
    student_id: str
    generated_at: str
    today: TodayStatsResponse
    overall: OverallStatsResponse
    weak_knowledge_points: list[dict[str, Any]] = Field(
        description="出过错的知识点（按失败数 + 错题数排序）"
    )
    repeated_errors: list[dict[str, Any]] = Field(
        description="同一（知识点, 错误类型）出现 2 次及以上"
    )
    definitions: dict[str, str] = Field(description="口径说明（页面直接展示）")


class ProfileSessionSummary(BaseModel):
    id: str
    subject: str | None
    status: str
    created_at: str
    updated_at: str
    message_count: int


class ProfileSessionsResponse(BaseModel):
    sessions: list[ProfileSessionSummary]


class ProfileMessage(BaseModel):
    role: str
    content: str
    provider: str | None = None
    created_at: str


class ProfileSessionMessagesResponse(BaseModel):
    session_id: str
    messages: list[ProfileMessage]


# ---------------------------------------------------------------- 路由


@router.get(
    "/profile/summary",
    response_model=ProfileSummaryResponse,
    summary="学习画像概览（家长后台首页）",
    description=(
        "返回今日学习时间 / Session 数 / 问题数、各科目数量、提示等级分布、"
        "高频薄弱知识点、重复错误与独立完成比例。\n\n"
        "所有数字都由 `learning_events`（学习事件流水）确定性聚合得到，"
        "不经过任何模型；口径随响应返回（`definitions`）。\n\n"
        "`X-Student-Id` 决定看谁的画像（缺省 `local`）。"
    ),
)
async def profile_summary(
    service: LearningProfileService = Depends(get_learning_profile_service),
    student_id: str = Depends(get_student_id),
    _identity: dict[str, Any] = Depends(require_admin),
) -> ProfileSummaryResponse:
    summary = service.summary(
        student_id=student_id, now=datetime.now().astimezone()
    )
    return ProfileSummaryResponse(**summary)


@router.get(
    "/profile/sessions",
    response_model=ProfileSessionsResponse,
    summary="最近的学习记录（次级查看）",
    description="返回最近的 Session 列表（不含消息正文），用于「想看具体聊了什么」时点进去。",
)
async def profile_sessions(
    limit: int = 20,
    service: LearningProfileService = Depends(get_learning_profile_service),
    student_id: str = Depends(get_student_id),
    _identity: dict[str, Any] = Depends(require_admin),
) -> ProfileSessionsResponse:
    sessions = service.recent_sessions(student_id=student_id, limit=limit)
    return ProfileSessionsResponse(
        sessions=[ProfileSessionSummary(**item) for item in sessions]
    )


@router.get(
    "/profile/sessions/{session_id}/messages",
    response_model=ProfileSessionMessagesResponse,
    summary="某段学习的消息记录（次级查看）",
    description=(
        "只读最终回答，不含思考内容。**不受学生端「已结束不能读」的限制**："
        "家长后台看的是历史记录。"
    ),
)
async def profile_session_messages(
    session_id: str,
    service: LearningProfileService = Depends(get_learning_profile_service),
    _identity: dict[str, Any] = Depends(require_admin),
) -> ProfileSessionMessagesResponse:
    messages = service.session_messages(session_id=session_id)
    return ProfileSessionMessagesResponse(
        session_id=session_id,
        messages=[ProfileMessage(**item) for item in messages],
    )
