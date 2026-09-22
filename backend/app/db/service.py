"""Session 的领域规则。

这里放「一个 session_id 现在能不能用」这类判断，**不写 SQL**（那是
`repository.py` 的事），也**不碰 HTTP**（那是 `api/sessions.py` 的事）。
两个聊天接口和 Session 接口共用同一份规则，避免三处判断各写一遍、日后走偏。

规则（V0.4）
----------
1. 找不到 → `session_not_found`（404）；
2. 找到但属于别的学生 → `session_forbidden`（403）；
3. 已结束 → `session_finished`（409）。

判断顺序是「存在 → 归属 → 状态」：先确认归属，不会通过错误码泄漏
「这个 id 存在，只是不是你的」之外的更多信息。
"""

from __future__ import annotations

from app.db.errors import (
    SessionFinishedError,
    SessionForbiddenError,
    SessionNotFoundError,
)
from app.db.repository import Repository, SessionRecord


def resolve_session(
    repository: Repository,
    session_id: str,
    student_id: str,
    *,
    require_active: bool = True,
) -> SessionRecord:
    """校验一个 session_id 并返回记录，不合法时抛结构化异常。

    `require_active=False` 时允许读取已结束的 Session。V0.4 的三个操作
    都用默认值（已结束一律拒绝）；这个开关是为「结束之后仍要翻看历史」
    这类后续需求预留的，当前不对外暴露。
    """
    session = repository.get_session(session_id)
    if session is None:
        raise SessionNotFoundError(
            "学习记录不存在，可能已被清理，请重新开始学习",
            details={"session_id": session_id},
        )
    if session.student_id != student_id:
        raise SessionForbiddenError(
            "这段学习记录不属于当前设备",
            details={"session_id": session_id, "owner": session.student_id},
        )
    if require_active and not session.is_active:
        raise SessionFinishedError(
            "本次学习已经结束，请重新开始学习",
            details={"session_id": session_id, "status": session.status},
        )
    return session


def resolve_optional_session(
    repository: Repository,
    session_id: str | None,
    student_id: str,
    *,
    require_active: bool = True,
) -> SessionRecord | None:
    """`session_id` 缺省时返回 `None`（本次问答不落库），否则等同 `resolve_session`。

    两个聊天接口都接受可选 session_id：不传时行为与 V0.3 完全一致，
    这样旧的调用方不会被 V0.4 影响。
    """
    if not session_id:
        return None
    return resolve_session(
        repository, session_id, student_id, require_active=require_active
    )
