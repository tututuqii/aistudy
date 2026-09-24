"""教学状态的数据契约（V0.6.3）。

`TeachingState` 就是 V0.6.3 要求的那份固定结构——"这段学习里，当前这道题
教到哪了"：

```json
{
  "session_id": "ses-1f0c8b…",
  "status": "ACTIVE",
  "strategy": "GUIDED_PROBLEM_SOLVING",
  "anchor_message_id": 42,
  "hint_level": "L1_DIRECTION",
  "failed_attempts": 0,
  "stuck_count": 0,
  "last_evaluation": null,
  "updated_at": "2026-09-23T12:00:00.000+00:00"
}
```

三条关键约定
------------

- **`status` 是必填的枚举**：四个取值见 `taxonomy.TeachingStateStatus`。
  `ACTIVE` 时 `strategy` **不能为空**——"正在教，但不知道该用什么策略"
  不是一种状态，是上游出了问题，所以直接拒绝；
- **`hint_level` 与 `strategy` 必须合法匹配**：沿用在 V0.6.1 就定下的
  `taxonomy.ALLOWED_HINT_LEVELS`。同样的规矩只留一处判定；
- **`last_evaluation` 只校验形态**（非空字符串或 `None`），不在这里钉死取值：
  它的取值域由 V0.6.4 的 `taxonomy.StudentResponseStatus` 定义，而"写进去的是什么"
  由状态机（`state_machine.py`）保证。在 `build_state()` 里再校验一次枚举没有收益，
  反而会把"读回库里一个旧值"的路径也一并卡死——形态校验就够了。

序列化与 `TeachingDecision` 同一套写法：枚举输出**成员名**、空值输出 `null`、
键一个不多一个不少，所以 `build_state(**state.to_dict())` 能直接回环。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NoReturn

from app.teaching.errors import InvalidTeachingStateError
from app.teaching.taxonomy import (
    TEACHING_STATUSES,
    HintLevel,
    TeachingStateStatus,
    TeachingStrategy,
    hint_level_label,
    hint_levels_allowed_for,
    is_hint_level_allowed,
    strategy_label,
    teaching_status_label,
)

#: `last_evaluation` 的长度上限。它是个"码"（例如 V0.6.4 的 `CORRECT`），
#: 不是一句话。
MAX_EVALUATION_CHARS = 64


@dataclass(frozen=True)
class TeachingState:
    """一段学习里当前这道题的教学状态（不可变）。"""

    #: 归属的 Session
    session_id: str
    #: 教学状态
    status: TeachingStateStatus
    #: 当前这道题的教学策略；`ACTIVE` 时必有
    strategy: TeachingStrategy | None
    #: 开启当前这道题的那条**用户消息** id；没有锚点时为 `None`
    anchor_message_id: int | None
    #: 当前提示等级；`None` 表示这道题不涉及提示等级
    hint_level: HintLevel | None
    #: 真的动手做了、但没得出正确最终结果的次数（V0.6.4 用它挡"过早要答案"：
    #: `PARTIAL` / `INCORRECT` 才计入，`STUCK` 与 `REQUEST_ANSWER` 不计）
    failed_attempts: int
    #: 学生连续表示"卡住"的次数（V0.6.4 记录它用于观测；升级链本身按提示等级推进）
    stuck_count: int
    #: 最近一次学生回答评估结果；取值见 `taxonomy.StudentResponseStatus`（V0.6.4）
    last_evaluation: str | None
    #: 最近一次更新时间（UTC，ISO 8601）
    updated_at: str

    # ------------------------------------------------------------ 只读派生

    @property
    def is_active(self) -> bool:
        """这道题是否正在进行中。"""
        return self.status is TeachingStateStatus.ACTIVE

    @property
    def status_label(self) -> str:
        """教学状态中文名（展示用）。"""
        return teaching_status_label(self.status)

    @property
    def strategy_label(self) -> str | None:
        """策略中文名（展示用）；没有策略时为 `None`。"""
        if self.strategy is None:
            return None
        return strategy_label(self.strategy)

    @property
    def hint_level_label(self) -> str | None:
        """提示等级中文名（展示用）；为空时为 `None`。"""
        return hint_level_label(self.hint_level)

    @property
    def hint_level_number(self) -> int | None:
        """提示等级号（0～6）；为空时为 `None`。"""
        return None if self.hint_level is None else self.hint_level.level

    def to_dict(self) -> dict[str, Any]:
        """序列化。键与取值都是**稳定**的。

        - `status` / `strategy` / `hint_level` 输出**成员名**（`"ACTIVE"` /
          `"GUIDED_PROBLEM_SOLVING"` / `"L1_DIRECTION"`），不输出中文名、
          不输出等级数字：这样 `build_state(**payload)` 能直接回环；
        - 空值输出 `None`（JSON `null`），**不会**省略这个键。

        中文名请用 `taxonomy` 里的 `*_label()` 现取，不塞进契约本身。
        """
        return {
            "session_id": self.session_id,
            "status": self.status.name,
            "strategy": self.strategy.name if self.strategy is not None else None,
            "anchor_message_id": self.anchor_message_id,
            "hint_level": self.hint_level.name if self.hint_level is not None else None,
            "failed_attempts": self.failed_attempts,
            "stuck_count": self.stuck_count,
            "last_evaluation": self.last_evaluation,
            "updated_at": self.updated_at,
        }


def _reject(
    message: str,
    *,
    field: str,
    value: object,
    allowed: list[str],
    origin: str,
    reason: str = "",
) -> NoReturn:
    """抛一个带足够定位信息的契约错误。"""
    details: dict[str, Any] = {
        "field": field,
        "allowed": allowed,
        "origin": origin,
    }
    if value is None or isinstance(value, (str, int, float, bool)):
        details["value"] = value
    else:
        details["value"] = type(value).__name__
    if reason:
        details["reason"] = reason
    raise InvalidTeachingStateError(message, details=details)


def _resolve_status(value: object, origin: str) -> TeachingStateStatus:
    """把成员或规范成员名字符串解析成 `TeachingStateStatus`；其余一律拒绝。"""
    if isinstance(value, TeachingStateStatus):
        return value
    if isinstance(value, str):
        try:
            return TeachingStateStatus[value]
        except KeyError:
            pass
    _reject(
        "status 不是合法的教学状态",
        field="status",
        value=value,
        allowed=[member.name for member in TEACHING_STATUSES],
        origin=origin,
        reason="只接受 TeachingStateStatus 成员或规范成员名字符串",
    )


def _resolve_strategy(value: object, origin: str) -> TeachingStrategy | None:
    """把成员 / 规范成员名字符串 / `None` 解析成 `TeachingStrategy | None`。"""
    if value is None:
        return None
    if isinstance(value, TeachingStrategy):
        return value
    if isinstance(value, str):
        try:
            return TeachingStrategy[value]
        except KeyError:
            pass
    _reject(
        "strategy 不是合法的教学策略",
        field="strategy",
        value=value,
        allowed=["null", *[member.name for member in TeachingStrategy]],
        origin=origin,
        reason="只接受 TeachingStrategy 成员、规范成员名字符串或 None",
    )


def _resolve_hint_level(value: object, origin: str) -> HintLevel | None:
    """把成员 / 规范成员名字符串 / `None` 解析成 `HintLevel | None`。

    与 `models.build_decision()` 一致：**不接受裸整数**，数值请走
    `HintLevel.from_level()`，让"0～6"的边界只有一处判定。
    """
    if value is None:
        return None
    if isinstance(value, HintLevel):
        return value
    if isinstance(value, str):
        try:
            return HintLevel[value]
        except KeyError:
            pass
    _reject(
        "hint_level 不是合法的提示等级",
        field="hint_level",
        value=value,
        allowed=["null", *[member.name for member in HintLevel]],
        origin=origin,
        reason="只接受 HintLevel 成员、规范成员名字符串或 None；整数请用 HintLevel.from_level()",
    )


def _resolve_count(value: object, field: str, origin: str) -> int:
    """非负整数计数器（`failed_attempts` / `stuck_count`）。

    布尔必须单独挡掉：`isinstance(True, int)` 为真，不挡的话 `True` 会静默变成 1。
    """
    if isinstance(value, bool) or not isinstance(value, int):
        _reject(
            f"{field} 必须是非负整数",
            field=field,
            value=value,
            allowed=["≥ 0 的整数"],
            origin=origin,
        )
    if value < 0:
        _reject(
            f"{field} 不能是负数",
            field=field,
            value=value,
            allowed=["≥ 0 的整数"],
            origin=origin,
        )
    return value


def _resolve_anchor_message_id(value: object, origin: str) -> int | None:
    """消息 id 是自增主键，从 1 开始；`None` 表示这道题还没有锚点。"""
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        _reject(
            "anchor_message_id 必须是正整数或 None",
            field="anchor_message_id",
            value=value,
            allowed=["null", "≥ 1 的整数"],
            origin=origin,
        )
    return value


def build_state(
    *,
    session_id: object,
    status: object,
    strategy: object = None,
    anchor_message_id: object = None,
    hint_level: object = None,
    failed_attempts: object = 0,
    stuck_count: object = 0,
    last_evaluation: object = None,
    updated_at: object,
    origin: str = "",
) -> TeachingState:
    """校验并构造教学状态。**唯一**的构造入口。

    - `session_id`：非空、无首尾空白的字符串；
    - `status`：`TeachingStateStatus` 成员或规范成员名字符串；
    - `strategy`：`TeachingStrategy` 成员 / 成员名字符串 / `None`。
      `status` 为 `ACTIVE` 时**必须有值**；
    - `hint_level`：`HintLevel` 成员 / 成员名字符串 / `None`。非 `None` 时
      既要求有 `strategy`，也要求落在 `ALLOWED_HINT_LEVELS[strategy]` 里；
    - `anchor_message_id`：正整数或 `None`；
    - `failed_attempts` / `stuck_count`：非负整数（`True` 不算）；
    - `last_evaluation`：非空字符串或 `None`（取值域属 V0.6.4）；
    - `updated_at`：非空字符串；
    - `origin`：只用于把"是谁构造的"带进错误详情，不参与校验。
    """
    if not isinstance(session_id, str) or not session_id.strip():
        _reject(
            "session_id 必须是非空字符串",
            field="session_id",
            value=session_id,
            allowed=["非空字符串"],
            origin=origin,
        )
    if session_id != session_id.strip():
        _reject(
            "session_id 不能有首尾空白",
            field="session_id",
            value=session_id,
            allowed=["非空字符串"],
            origin=origin,
        )

    resolved_status = _resolve_status(status, origin)
    resolved_strategy = _resolve_strategy(strategy, origin)
    resolved_hint_level = _resolve_hint_level(hint_level, origin)

    if resolved_status is TeachingStateStatus.ACTIVE and resolved_strategy is None:
        _reject(
            "status 为 ACTIVE 时必须给出 strategy",
            field="strategy",
            value=None,
            allowed=[member.name for member in TeachingStrategy],
            origin=origin,
            reason="正在进行的教学状态不能没有教学策略",
        )

    if resolved_hint_level is not None:
        if resolved_strategy is None:
            _reject(
                "带 hint_level 的状态必须有 strategy",
                field="hint_level",
                value=resolved_hint_level.name,
                allowed=["null"],
                origin=origin,
                reason="没有策略就无法判断提示等级是否合法",
            )
        if not is_hint_level_allowed(resolved_strategy, resolved_hint_level):
            allowed_levels = sorted(
                hint_levels_allowed_for(resolved_strategy), key=lambda member: member.level
            )
            _reject(
                f"策略 {resolved_strategy.name} 不接受提示等级 {resolved_hint_level.name}",
                field="hint_level",
                value=resolved_hint_level.name,
                allowed=["null", *[member.name for member in allowed_levels]],
                origin=origin,
                reason="hint_level 必须与 strategy 合法匹配",
            )

    resolved_failed = _resolve_count(failed_attempts, "failed_attempts", origin)
    resolved_stuck = _resolve_count(stuck_count, "stuck_count", origin)
    resolved_anchor = _resolve_anchor_message_id(anchor_message_id, origin)

    if last_evaluation is not None:
        if not isinstance(last_evaluation, str) or not last_evaluation.strip():
            _reject(
                "last_evaluation 必须是非空字符串或 None",
                field="last_evaluation",
                value=last_evaluation,
                allowed=["null", f"非空、≤{MAX_EVALUATION_CHARS} 字符的字符串"],
                origin=origin,
            )
        if len(last_evaluation) > MAX_EVALUATION_CHARS:
            _reject(
                f"last_evaluation 超过 {MAX_EVALUATION_CHARS} 字符",
                field="last_evaluation",
                value=last_evaluation,
                allowed=["null", f"非空、≤{MAX_EVALUATION_CHARS} 字符的字符串"],
                origin=origin,
            )

    if not isinstance(updated_at, str) or not updated_at.strip():
        _reject(
            "updated_at 必须是非空字符串",
            field="updated_at",
            value=updated_at,
            allowed=["非空字符串"],
            origin=origin,
        )

    return TeachingState(
        session_id=session_id,
        status=resolved_status,
        strategy=resolved_strategy,
        anchor_message_id=resolved_anchor,
        hint_level=resolved_hint_level,
        failed_attempts=resolved_failed,
        stuck_count=resolved_stuck,
        last_evaluation=last_evaluation,
        updated_at=updated_at,
    )


__all__ = ["MAX_EVALUATION_CHARS", "TeachingState", "build_state"]
