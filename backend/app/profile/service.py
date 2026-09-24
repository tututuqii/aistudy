"""学习画像的读服务（V0.9）：取事实 → 交给纯函数聚合。

薄壳的用途只有一个：**给路由一个方法调用**，别让路由自己拼查询与聚合。
所有判断都在 `stats.build_summary()` 里，这里是可替换的边界。
"""

from __future__ import annotations

from datetime import datetime
from typing import Any

from app.db.repository import Repository
from app.profile.stats import build_summary

__all__ = ["LearningProfileService"]


class LearningProfileService:
    """家长后台的读数入口。"""

    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    def summary(self, *, student_id: str, now: datetime) -> dict[str, Any]:
        """算出该学生的完整画像（今日 + 累计 + 薄弱点 + 重复错误）。"""
        events = self._repository.list_learning_events(student_id=student_id)
        mistakes = self._repository.list_mistakes(student_id=student_id)
        return build_summary(
            student_id=student_id, events=events, mistakes=mistakes, now=now
        )

    def recent_sessions(self, *, student_id: str, limit: int = 20) -> list[dict[str, Any]]:
        """最近的学习记录（次级查看入口用，不含消息正文）。"""
        sessions = self._repository.list_sessions_for_student(
            student_id=student_id, limit=limit
        )
        return [
            {
                "id": session.id,
                "subject": session.subject,
                "status": session.status,
                "created_at": session.created_at,
                "updated_at": session.updated_at,
                "message_count": self._repository.count_messages(session.id),
            }
            for session in sessions
        ]

    def session_messages(self, *, session_id: str) -> list[dict[str, Any]]:
        """某段学习的消息记录（只读最终回答，不含思考内容）。

        **不受"已结束 Session 不能读"的限制**：家长后台看的是历史，
        学生端那条 409 是写入一致性规则，不是隐私规则。
        """
        return [
            {
                "role": message.role,
                "content": message.content,
                "provider": message.provider,
                "created_at": message.created_at,
            }
            for message in self._repository.list_messages(session_id)
        ]
