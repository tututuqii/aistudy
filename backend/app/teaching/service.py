"""教学状态服务（V0.6.3）：把"当前这道题教到哪了"落到库里，并识别这一轮的关系。

它是**领域层**：不写 SQL（那是 `app.db.repository` 的事），不碰 HTTP
（那是 `app.api.teaching` 的事），不认识 FastAPI。

三个操作
--------

```text
load(session_id)                          读：当前状态；从未有过则 None
begin_question(session_id, decision=…)    写：开一道新题（旧的 ACTIVE 被放弃）
reset(session_id)                         写：ACTIVE → ABANDONED → IDLE
resolve_turn(session_id, message)         判：这条消息是新题 / 追问 / 控制
```

三条边界（本版本刻意不做）
--------------------------

- **不评估学生答得对不对**：`resolve_turn` 只回答"属于哪一种关系"，
  `CORRECT` / `STUCK` 那套属 V0.6.4 的 `StudentResponseEvaluator`；
- **不升级 Hint**：`begin_question` 只把策略的初始提示等级写进去，
  之后的升级是 V0.6.4 的状态机；
- **不构建 Prompt、不接聊天**：那是 V0.6.5 / V0.6.6。

一个明确的取舍：兜底为 FOLLOW_UP
---------------------------------
有活动题、但规则与模型都说不出这是什么时，`resolve_turn` 返回 `FOLLOW_UP`
（继续当前题），而不是 `NEW_QUESTION`。因为两种误判的代价不对等：
把追问误判成新题，会丢掉学生正在求助的那道题的上下文（他说"还是不会"，
系统却重新开一道）；把新题误判成追问，最差也只是带着旧题的教学指令回答，
而 V0.6.5 的 Compiler 只注入"当前题必要历史"，串味很轻。
"""

from __future__ import annotations

import asyncio

from app.core.logging import get_logger
from app.db.repository import Repository, TeachingStateRecord
from app.llm.base import LLMClient
from app.teaching.models import TeachingDecision
from app.teaching.relation import (
    TurnRelationClassifier,
    build_turn_relation_classifier,
)
from app.teaching.state import TeachingState, build_state
from app.teaching.taxonomy import (
    HintLevel,
    TeachingStateStatus,
    TurnRelation,
)

__all__ = [
    "TeachingStateService",
    "build_teaching_state_service",
]

logger = get_logger(__name__)

#: 构造契约对象时的来源标识（只进错误详情）
_ORIGIN = "teaching_state_service"


def _to_contract(record: TeachingStateRecord) -> TeachingState:
    """把数据层的一行翻译成教学契约对象。

    库里 `hint_level` 存的是等级号，这里用 `HintLevel.from_level()` 转回枚举——
    "0～6" 的边界判定只有那一处，读回来的路径也走它。
    """
    return build_state(
        session_id=record.session_id,
        status=record.status,
        strategy=record.strategy,
        anchor_message_id=record.anchor_message_id,
        hint_level=(
            None if record.hint_level is None else HintLevel.from_level(record.hint_level)
        ),
        failed_attempts=record.failed_attempts,
        stuck_count=record.stuck_count,
        last_evaluation=record.last_evaluation,
        updated_at=record.updated_at,
        origin=_ORIGIN,
    )


class TeachingStateService:
    """教学状态的读写与回合关系判定。

    依赖全部从构造函数注入，所以测试可以塞一个临时数据库与一个假判定器，
    不需要真实模型、真实网络。
    """

    def __init__(
        self,
        repository: Repository,
        classifier: TurnRelationClassifier,
    ) -> None:
        self._repository = repository
        self._classifier = classifier

    @property
    def classifier_name(self) -> str:
        """当前判定器的实现标识（用于日志与调试验收）。"""
        return self._classifier.name

    # ------------------------------------------------------------ 读

    def load(self, session_id: str) -> TeachingState | None:
        """当前的（最新一条）教学状态；这个 Session 从未推进过状态时是 `None`。

        没有行就是没有行——本方法**不会**替它造一个 IDLE 出来。因为"从没教过"
        与"教完了回到空闲"是两件事，只有后者在库里留下过痕迹。
        """
        record = self._repository.get_latest_teaching_state(session_id)
        return None if record is None else _to_contract(record)

    # ------------------------------------------------------------ 写

    def begin_question(
        self,
        session_id: str,
        *,
        decision: TeachingDecision,
        anchor_message_id: int | None = None,
    ) -> TeachingState:
        """开一道新题：把该 Session 的教学状态推进到 `ACTIVE`。

        - `strategy` / `hint_level` 直接取自教学决策——状态是决策的落库形态，
          不在这一层重新做一次策略选择；
        - `anchor_message_id` 指向开启这道题的那条**用户消息**；
        - 上一道题如果还在进行中，会被**放弃**（`ABANDONED`）：一名 Session
          同时最多只能有一个活动状态，这是表上的唯一索引强制要求的。
        """
        record = self._repository.push_teaching_state(
            session_id=session_id,
            status=TeachingStateStatus.ACTIVE.value,
            strategy=decision.strategy.name,
            anchor_message_id=anchor_message_id,
            hint_level=None if decision.hint_level is None else decision.hint_level.level,
        )
        logger.info(
            "开启新题 | session_id=%s | strategy=%s | hint=%s | anchor=%s",
            session_id,
            decision.strategy.name,
            decision.hint_level.name if decision.hint_level else "-",
            anchor_message_id,
        )
        return _to_contract(record)

    def reset(self, session_id: str) -> TeachingState:
        """回到空闲：`ACTIVE → ABANDONED → IDLE`。

        两步都发生在 `repository.push_teaching_state()` 的同一个事务里：
        正在进行的题被标成 `ABANDONED`（"被放弃过"这件事留在库里可查），
        然后写入一行 `IDLE`。

        幂等：已经是 `IDLE` 时原样返回，不重复写行。已经从没推进过状态的
        Session 会得到一行 `IDLE`——"重置过"本身就是一次有意义的动作。
        """
        current = self.load(session_id)
        if current is not None and current.status is TeachingStateStatus.IDLE:
            return current

        record = self._repository.push_teaching_state(
            session_id=session_id,
            status=TeachingStateStatus.IDLE.value,
        )
        logger.info(
            "教学状态已重置 | session_id=%s | from=%s",
            session_id,
            current.status.name if current is not None else "NONE",
        )
        return _to_contract(record)

    # ------------------------------------------------------------ 判

    async def resolve_turn(self, session_id: str, message: str) -> TurnRelation:
        """判断这一轮消息与当前题目的关系。

        规则（确定性，先跑）：

        - 当前**没有**活动教学状态 → 一律 `NEW_QUESTION`。没有"上一题"，
          就谈不上追问与控制，也不该为此动用模型；
        - 有活动状态 → 交给判定器（规则优先，判不出才调可 Mock 的本地模型）。

        判定器返回 `None`（连模型都说不清）时兜底为 `FOLLOW_UP`，
        理由见模块文档：两种误判的代价不对等。
        """
        active = await asyncio.to_thread(
            self._repository.get_active_teaching_state, session_id
        )
        if active is None:
            return TurnRelation.NEW_QUESTION

        relation = await self._classifier.classify(message)
        if relation is None:
            logger.info(
                "回合关系判不出，按追问处理 | session_id=%s | message_chars=%d",
                session_id,
                len(message),
            )
            return TurnRelation.FOLLOW_UP
        return relation


def build_teaching_state_service(
    repository: Repository,
    client: LLMClient,
) -> TeachingStateService:
    """装配默认的教学状态服务（规则优先 + 本地模型兜底的判定器）。"""
    return TeachingStateService(
        repository,
        build_turn_relation_classifier(client),
    )
