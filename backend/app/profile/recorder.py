"""学习画像的写入门面（V0.9）。

**所有画像写入只经过这里**，路由/编排层只调方法，不拼事件、不碰 SQL：

- 事件与错题记录都带 `dedup_key` / 唯一键，写入是 `INSERT OR IGNORE` 语义
  （数据层保证），所以"重复的 SSE done、重放回合、重试"不会造成重复统计；
- 知识点按 `(科目, 题型)` 确定性映射，用到时才登记进词表；
- **画像失败绝不打断学生对话**：任何写入异常只记日志并返回，回答照常返回
  （幂等键在，补写是安全的）。这条是刻意的取舍——画像重要，但学生的这一轮
  学习更重要。
- 日志只记学生/会话/事件类型/结果，不记回答原文与题面（学生隐私面最小化）。
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from app.db.repository import LearningEventRecord, Repository, new_id
from app.profile.models import build_learning_event
from app.profile.taxonomy import (
    LearningEventType,
    knowledge_point_id,
    knowledge_point_name,
)

logger = logging.getLogger("app.profile")

__all__ = ["LearningEventRecorder"]


def _now() -> str:
    """与 `app.db.repository._now()` 同一格式（带时区 ISO 8601，毫秒精度）。"""
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class LearningEventRecorder:
    """把"学生发生了什么"写进画像（幂等、失败不打断对话）。"""

    def __init__(self, repository: Repository) -> None:
        self._repository = repository

    # ------------------------------------------------------------ 内部工具

    def _register_knowledge_point(
        self, *, subject: str | None, question_type: str | None
    ) -> str | None:
        """登记并返回知识点名（缺科目/题型 → `None`，聚合时进"未标注"）。"""
        name = knowledge_point_name(subject, question_type)
        point_id = knowledge_point_id(subject, question_type)
        if name is None or point_id is None:
            return None
        try:
            self._repository.ensure_knowledge_point(
                point_id=point_id, name=name, subject=subject
            )
        except Exception:  # pragma: no cover - 词表登记失败不影响事件本身
            logger.exception("知识点登记失败 | point_id=%s", point_id)
        return name

    def _inherit_knowledge_point(self, session_id: str) -> str | None:
        """续问继承本会话最近的知识点（取不到就如实留空）。"""
        try:
            return self._repository.latest_knowledge_point(session_id)
        except Exception:  # pragma: no cover - 读失败按"没继承到"处理
            logger.exception("知识点继承查询失败 | session_id=%s", session_id)
            return None

    def _write(self, event: LearningEventRecord, *, label: str) -> bool | None:
        """写一条事件：构造失败/写库失败都只记日志。"""
        try:
            inserted = self._repository.record_learning_event(event)
        except Exception:
            logger.exception(
                "学习事件写入失败 | event_type=%s | dedup_key=%s | label=%s",
                event.event_type,
                event.dedup_key,
                label,
            )
            return None
        if not inserted:
            logger.debug(
                "学习事件已存在，跳过（幂等） | dedup_key=%s", event.dedup_key
            )
        return inserted

    def _build(self, **kwargs: object) -> LearningEventRecord | None:
        try:
            return build_learning_event(**kwargs)  # type: ignore[arg-type]
        except ValueError:
            # 未知事件类型 / 非法等级等：明确处理——记日志并跳过，
            # 绝不把脏数据写进画像，也绝不因为画像而让学习中断。
            logger.warning(
                "学习事件被拒绝（不写入画像） | event_type=%s | dedup_key=%s",
                kwargs.get("event_type"),
                kwargs.get("dedup_key"),
            )
            return None

    # ------------------------------------------------------------ 回合类事件

    def record_turn(
        self,
        *,
        student_id: str,
        assistant_message_id: int,
        session_id: str | None,
        subject: str | None,
        question_type: str | None,
        hint_level: int | None,
        evaluation_success: bool | None = None,
        duration_ms: int = 0,
    ) -> None:
        """记一个已完成回合：一条"提问"，若有对错判定再加一条"作答"。

        - 幂等键挂在**助手消息 id** 上：同一个回合无论被保存几次都只记一次；
        - 耗时只记在"提问"那条上，"作答"记 0，避免今日学习时间被算两遍；
        - `evaluation_success` 为 `None` 表示这一轮没有对错判定
          （新开一道题、或评估降级），此时不写"作答"事件——**不猜**。
        """
        knowledge_point = self._register_knowledge_point(
            subject=subject, question_type=question_type
        )
        if knowledge_point is None and question_type is None and session_id:
            # 续问（题型为 None，因为没跑分类器）仍在讲同一道题：
            # 继承本会话最近的知识点，别让画像把它算成「未标注」。
            knowledge_point = self._inherit_knowledge_point(session_id)
        created_at = _now()
        question = self._build(
            event_id=new_id("ev"),
            student_id=student_id,
            event_type=LearningEventType.QUESTION,
            dedup_key=f"turn:{assistant_message_id}",
            created_at=created_at,
            session_id=session_id,
            subject=subject,
            knowledge_point=knowledge_point,
            hint_level=hint_level,
            success=None,
            duration_ms=duration_ms,
        )
        if question is not None:
            self._write(question, label="question")

        if evaluation_success is None:
            return
        attempt = self._build(
            event_id=new_id("ev"),
            student_id=student_id,
            event_type=LearningEventType.ANSWER_ATTEMPT,
            dedup_key=f"attempt:{assistant_message_id}",
            created_at=created_at,
            session_id=session_id,
            subject=subject,
            knowledge_point=knowledge_point,
            hint_level=hint_level,
            success=evaluation_success,
            duration_ms=0,
        )
        if attempt is not None:
            self._write(attempt, label="attempt")

    # ------------------------------------------------------------ 错题类

    def register_mistake(
        self,
        *,
        workflow_id: str,
        student_id: str,
        subject: str | None,
        question_type: str,
        question_text: str | None,
        session_id: str | None = None,
        error_type: str | None = None,
    ) -> None:
        """确认进入引导时登记一条错题（一次工作流一行；不含图片）。"""
        knowledge_point = self._register_knowledge_point(
            subject=subject, question_type=question_type
        )
        try:
            self._repository.record_mistake(
                mistake_id=new_id("mis"),
                workflow_id=workflow_id,
                student_id=student_id,
                session_id=session_id,
                subject=subject,
                knowledge_point=knowledge_point,
                error_type=(error_type or "").strip() or None,
                question_text=(question_text or "").strip()[:200] or None,
            )
        except Exception:  # pragma: no cover - 与其它画像写入同样不打断对话
            logger.exception("错题登记失败 | workflow_id=%s", workflow_id)
            return

        event = self._build(
            event_id=new_id("ev"),
            student_id=student_id,
            event_type=LearningEventType.MISTAKE_CONFIRMED,
            dedup_key=f"mistake:{workflow_id}:confirmed",
            created_at=_now(),
            session_id=session_id,
            subject=subject,
            knowledge_point=knowledge_point,
            hint_level=None,
            success=None,
        )
        if event is not None:
            self._write(event, label="mistake_confirmed")

    def finish_mistake(
        self,
        *,
        workflow_id: str,
        student_id: str,
        correct: bool,
        subject: str | None = None,
        question_type: str | None = None,
        session_id: str | None = None,
        hint_level: int | None = None,
    ) -> None:
        """订正结束（完成 / 放弃）：回填错题结果并记一条事件。

        回填是幂等的（已有结果不覆盖）；从未确认过的分析没有错题行，
        回填影响 0 行——**未确认的分析不进画像**，这是刻意的规则。
        """
        knowledge_point = self._register_knowledge_point(
            subject=subject, question_type=question_type
        )
        try:
            self._repository.finish_mistake(
                workflow_id=workflow_id,
                final_correct=correct,
                hint_level=hint_level,
            )
        except Exception:  # pragma: no cover
            logger.exception("错题结果回填失败 | workflow_id=%s", workflow_id)

        event = self._build(
            event_id=new_id("ev"),
            student_id=student_id,
            event_type=(
                LearningEventType.MISTAKE_CORRECTED
                if correct
                else LearningEventType.MISTAKE_ABANDONED
            ),
            dedup_key=f"mistake:{workflow_id}:{'corrected' if correct else 'abandoned'}",
            created_at=_now(),
            session_id=session_id,
            subject=subject,
            knowledge_point=knowledge_point,
            hint_level=hint_level,
            success=correct,
        )
        if event is not None:
            self._write(event, label="mistake_outcome")
