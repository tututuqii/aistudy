"""教学决策的数据契约（V0.6.1）。

`TeachingDecision` 就是 V0.6.1 要求的那份固定结构：

```json
{
  "strategy": "GUIDED_PROBLEM_SOLVING",
  "hint_level": "L1_DIRECTION",
  "allow_final_answer": false,
  "reason_code": "guided_problem_solving"
}
```

三条关键约定：

- `hint_level` **可以为空**（JSON 里是 `null`）：像 `DIRECT` / `EXPLAIN` 这种
  "直接给出所需内容"的策略就不携带提示等级；
- 非空时它必须与 `strategy` **合法匹配**（`taxonomy.ALLOWED_HINT_LEVELS`），
  非法组合直接拒绝，不会"自动纠正"；
- `allow_final_answer` 必须是**布尔**。本版本**刻意不**把它与 `hint_level`
  绑定——"什么时候才允许给完整答案"是 V0.6.4 状态机的策略，V0.6.1 只保证类型。

所有构造都必须经过 `build_decision()`：它在唯一的地方校验枚举与组合合法性，
所以不可能出现一份"边界外"的决策在系统里流动。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NoReturn

from app.teaching.errors import InvalidTeachingDecisionError
from app.teaching.taxonomy import (
    HINT_LEVELS,
    STRATEGIES,
    HintLevel,
    TeachingStrategy,
    hint_level_label,
    hint_levels_allowed_for,
    is_hint_level_allowed,
    strategy_label,
)

#: `reason_code` 的长度上限：它是个"码"，不是一句话
MAX_REASON_CODE_CHARS = 64


@dataclass(frozen=True)
class TeachingDecision:
    """一个回合的教学决策（不可变）。"""

    #: 本回合打算怎么教
    strategy: TeachingStrategy
    #: 提示等级；`None` 表示本策略不涉及提示等级
    hint_level: HintLevel | None
    #: 是否允许给出最终答案
    allow_final_answer: bool
    #: 决策原因码（可追踪；取值由各版本自行定义）
    reason_code: str

    def to_dict(self) -> dict[str, Any]:
        """序列化。键与取值都是**稳定**的。

        - `strategy` / `hint_level` 输出**成员名**（`"DIRECT"` / `"L1_DIRECTION"`），
          不输出中文名、不输出等级数字：这样 `build_decision(**payload)` 能直接回环。
        - `hint_level` 为空时输出 `None`（JSON `null`），不会省略这个键。

        中文名请用 `taxonomy.strategy_label()` / `taxonomy.hint_level_label()`
        现取，不塞进契约本身。
        """
        return {
            "strategy": self.strategy.name,
            "hint_level": self.hint_level.name if self.hint_level is not None else None,
            "allow_final_answer": self.allow_final_answer,
            "reason_code": self.reason_code,
        }

    @property
    def strategy_label(self) -> str:
        """策略中文名（展示用）。"""
        return strategy_label(self.strategy)

    @property
    def hint_level_label(self) -> str | None:
        """提示等级中文名（展示用）；为空时为 `None`。"""
        return hint_level_label(self.hint_level)

    @property
    def hint_level_number(self) -> int | None:
        """提示等级号（0～6）；为空时为 `None`。"""
        return None if self.hint_level is None else self.hint_level.level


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
    raise InvalidTeachingDecisionError(message, details=details)


def _resolve_strategy(value: object, origin: str) -> TeachingStrategy:
    """把成员或规范成员名字符串解析成 `TeachingStrategy`；其余一律拒绝。"""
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
        allowed=[member.name for member in STRATEGIES],
        origin=origin,
        reason="只接受 TeachingStrategy 成员或规范成员名字符串",
    )


def _resolve_hint_level(value: object, origin: str) -> HintLevel | None:
    """把成员 / 规范成员名字符串 / `None` 解析成 `HintLevel | None`。

    刻意**不接受裸整数**：契约里的 `hint_level` 是枚举，数值请走
    `HintLevel.from_level()`，这样"0～6"的边界只有一处判定。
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
        allowed=["null", *[member.name for member in HINT_LEVELS]],
        origin=origin,
        reason="只接受 HintLevel 成员、规范成员名字符串或 None；整数请用 HintLevel.from_level()",
    )


def build_decision(
    *,
    strategy: object,
    hint_level: object = None,
    allow_final_answer: object,
    reason_code: object,
    origin: str = "",
) -> TeachingDecision:
    """校验并构造教学决策。**唯一**的构造入口。

    - `strategy`：`TeachingStrategy` 成员，或规范成员名字符串（如 `"DIRECT"`）；
    - `hint_level`：`None`（允许），或 `HintLevel` 成员 / 成员名字符串
      （如 `"L1_DIRECTION"`）。非 `None` 时必须落在
      `ALLOWED_HINT_LEVELS[strategy]` 里，否则抛 `InvalidTeachingDecisionError`；
    - `allow_final_answer`：必须是**布尔**。`"true"` / `1` / `None` 都不接受——
      契约要求的是布尔，不是"能当布尔用的东西"；
    - `reason_code`：非空、不含空白、不超过 `MAX_REASON_CODE_CHARS` 的字符串；
    - `origin`：只用于把"是谁构造的"带进错误详情，方便定位，不参与校验。
    """
    resolved_strategy = _resolve_strategy(strategy, origin)
    resolved_hint_level = _resolve_hint_level(hint_level, origin)

    if not is_hint_level_allowed(resolved_strategy, resolved_hint_level):
        allowed_levels = sorted(hint_levels_allowed_for(resolved_strategy), key=lambda m: m.level)
        _reject(
            f"策略 {resolved_strategy.name} 不接受提示等级 "
            f"{resolved_hint_level.name if resolved_hint_level else None}",
            field="hint_level",
            value=resolved_hint_level.name if resolved_hint_level else None,
            allowed=["null", *[member.name for member in allowed_levels]],
            origin=origin,
            reason="hint_level 必须与 strategy 合法匹配",
        )

    if not isinstance(allow_final_answer, bool):
        _reject(
            "allow_final_answer 必须是布尔值",
            field="allow_final_answer",
            value=allow_final_answer,
            allowed=["true", "false"],
            origin=origin,
        )

    if not isinstance(reason_code, str):
        _reject(
            "reason_code 必须是字符串",
            field="reason_code",
            value=reason_code,
            allowed=[f"非空、无空白、≤{MAX_REASON_CODE_CHARS} 字符的字符串"],
            origin=origin,
        )
    if not reason_code.strip():
        _reject(
            "reason_code 不能为空",
            field="reason_code",
            value=reason_code,
            allowed=[f"非空、无空白、≤{MAX_REASON_CODE_CHARS} 字符的字符串"],
            origin=origin,
        )
    if reason_code != reason_code.strip():
        _reject(
            "reason_code 不能有首尾空白",
            field="reason_code",
            value=reason_code,
            allowed=[f"非空、无空白、≤{MAX_REASON_CODE_CHARS} 字符的字符串"],
            origin=origin,
        )
    if any(character.isspace() for character in reason_code):
        _reject(
            "reason_code 不能含空白字符",
            field="reason_code",
            value=reason_code,
            allowed=[f"非空、无空白、≤{MAX_REASON_CODE_CHARS} 字符的字符串"],
            origin=origin,
        )
    if len(reason_code) > MAX_REASON_CODE_CHARS:
        _reject(
            f"reason_code 超过 {MAX_REASON_CODE_CHARS} 字符",
            field="reason_code",
            value=reason_code,
            allowed=[f"非空、无空白、≤{MAX_REASON_CODE_CHARS} 字符的字符串"],
            origin=origin,
        )

    return TeachingDecision(
        strategy=resolved_strategy,
        hint_level=resolved_hint_level,
        allow_final_answer=allow_final_answer,
        reason_code=reason_code,
    )


__all__ = ["MAX_REASON_CODE_CHARS", "TeachingDecision", "build_decision"]
