"""家长配置项的唯一词表（V1.0）。

配置页面上能改的就这几项，spec 逐项列明：

```text
学生姓名与年级
云模型启用或关闭
每日最大云端调用次数
默认回答长度
教学严格程度：宽松 / 标准 / 严格
```

这里定义的是**键名、取值集合、中文标签与校验**——数据库里存的是这里规范化后的
字符串，接口上回的也是这里的键。别处（前端、路由、测试）都从这里取，
不再各自抄一份可选值。

三档"教学严格程度"的取值直接取自 `app.teaching.taxonomy.TeachingStrictness`：
本模块只是把它列成下拉框能用的形式，**不**再定义一遍成员名。

家长密码的哈希也存在配置表里（`ADMIN_PASSWORD_HASH_KEY`），但它不是一个
"可以给家长看的配置项"，所以刻意**不在** `SETTING_SPECS` 里——
读它要走 `app.admin.service`，不会从配置接口的响应里漏出去。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.teaching.taxonomy import (
    TEACHING_STRICTNESS_LABELS,
    TeachingStrictness,
    strictness_label,
)

__all__ = [
    "ADMIN_PASSWORD_HASH_KEY",
    "ANSWER_LENGTH_LABELS",
    "ANSWER_LENGTH_MAX_TOKENS",
    "SETTING_SPECS",
    "STUDENT_GRADE_LABELS",
    "SettingKind",
    "SettingSpec",
    "normalize_setting",
    "settings_keys",
    "student_grade_options",
    "strictness_options",
    "answer_length_options",
]

#: 家长密码哈希在配置表里的键（**不是**配置项，见模块文档）
ADMIN_PASSWORD_HASH_KEY = "admin_password_hash"


# ---------------------------------------------------------------- 年级

#: 年级代码 → 中文名。代码才是存进数据库的东西（中文标签会改，代码不会）。
STUDENT_GRADE_LABELS: dict[str, str] = {
    "grade5": "小学五年级",
    "grade6": "小学六年级",
    "grade7": "初中一年级",
    "grade8": "初中二年级",
    "grade9": "初中三年级",
    "grade10": "高中一年级",
    "grade11": "高中二年级",
    "grade12": "高中三年级",
}


# ---------------------------------------------------------------- 回答长度

#: 默认回答长度 → 单次生成的 token 上限。
#:
#: `None`（标准）表示**不覆盖** `LOCAL_LLM_MAX_TOKENS`——它是 V0.1 起就冻结的
#: 默认值，"标准"就应该是"什么都没改"。另外两档是明确的收紧与放宽：
#: 中文约 1 token ≈ 1.5 字，512 ≈ 750 字、1600 ≈ 2400 字。
ANSWER_LENGTH_MAX_TOKENS: dict[str, int | None] = {
    "short": 512,
    "standard": None,
    "long": 1600,
}

ANSWER_LENGTH_LABELS: dict[str, str] = {
    "short": "简短",
    "standard": "标准",
    "long": "详细",
}


# ---------------------------------------------------------------- 配置项定义


class SettingKind:
    """配置项的四种取值形态。校验与归一化按它分派。"""

    TEXT = "text"
    CHOICE = "choice"
    BOOL = "bool"
    INT = "int"


@dataclass(frozen=True)
class SettingSpec:
    """一个配置项：键名、形态、可选值、默认值与上限。

    `secret` 只是"这一项永远不该出现在响应里"的记号；本表里没有 secret 项
    （密码哈希不在这张表里），保留这个字段是为了以后加 token 类配置时不踩坑。
    """

    key: str
    kind: str
    label: str
    default: str
    choices: dict[str, str] | None = None
    maximum: int | None = None
    minimum: int = 0
    max_chars: int = 40
    secret: bool = False

    def to_dict(self) -> dict[str, object]:
        """给配置页面用的自描述结构（页面据此渲染控件，不抄第二份可选值）。"""
        payload: dict[str, object] = {
            "key": self.key,
            "label": self.label,
            "kind": self.kind,
            "default": self.default,
        }
        if self.choices is not None:
            payload["choices"] = [{"value": v, "label": l} for v, l in self.choices.items()]
        if self.kind == SettingKind.INT:
            payload["minimum"] = self.minimum
            payload["maximum"] = self.maximum
        if self.kind == SettingKind.TEXT:
            payload["max_chars"] = self.max_chars
        return payload


def _strictness_choices() -> dict[str, str]:
    """严格程度下拉框的取值：成员名（小写）→ 中文名。

    键用**小写成员名**，与配置项里其它取值（`short` / `standard`）风格一致；
    交给教学包前再 `upper()` 回成员名（`app/admin/runtime.py`）。
    """
    return {member.name.lower(): strictness_label(member) for member in TeachingStrictness}


#: 配置页面上的全部配置项，顺序即页面顺序。
SETTING_SPECS: tuple[SettingSpec, ...] = (
    SettingSpec(
        key="student_display_name",
        kind=SettingKind.TEXT,
        label="学生姓名",
        default="",
        max_chars=20,
    ),
    SettingSpec(
        key="student_grade",
        kind=SettingKind.CHOICE,
        label="年级",
        default="",
        choices={"": "未设置", **STUDENT_GRADE_LABELS},
    ),
    SettingSpec(
        key="cloud_enabled",
        kind=SettingKind.BOOL,
        label="云模型（本地失败时兜底）",
        default="false",
    ),
    SettingSpec(
        key="cloud_daily_call_limit",
        kind=SettingKind.INT,
        label="每日最大云端调用次数",
        default="200",
        minimum=0,
        maximum=1000,
    ),
    SettingSpec(
        key="answer_length",
        kind=SettingKind.CHOICE,
        label="默认回答长度",
        default="standard",
        choices=ANSWER_LENGTH_LABELS,
    ),
    SettingSpec(
        key="teaching_strictness",
        kind=SettingKind.CHOICE,
        label="教学严格程度",
        default=TeachingStrictness.STANDARD.name.lower(),
        choices=_strictness_choices(),
    ),
)

#: 键名 → 定义，校验与默认值都从这张表取
SETTING_SPECS_BY_KEY: dict[str, SettingSpec] = {spec.key: spec for spec in SETTING_SPECS}


def settings_keys() -> tuple[str, ...]:
    """全部配置项的键名（页面与接口共用，避免两边各列一份清单）。"""
    return tuple(spec.key for spec in SETTING_SPECS)


def normalize_setting(key: str, value: object) -> str:
    """把一个外来取值规范成"要存进数据库的字符串"。

    校验失败抛 `app.admin.errors.InvalidSettingError`（422）——**不**回落默认值：
    把"家长填错了"变成"配置静默没生效"是最糟的降级，页面会显示已保存成功。
    """
    from app.admin.errors import InvalidSettingError

    spec = SETTING_SPECS_BY_KEY.get(key)
    if spec is None:
        raise InvalidSettingError(
            "不认识这个配置项", details={"key": key, "allowed": list(settings_keys())}
        )
    if isinstance(value, bool):
        raw = "true" if value else "false"
    elif isinstance(value, int):
        raw = str(value)
    elif isinstance(value, str):
        raw = value.strip()
    else:
        raise InvalidSettingError(
            "配置项的取值类型不支持",
            details={"key": key, "type": type(value).__name__},
        )

    if spec.kind == SettingKind.BOOL:
        lowered = raw.lower()
        if lowered not in ("true", "false"):
            raise InvalidSettingError(
                "这一项只能是 true 或 false", details={"key": key, "value": raw}
            )
        return lowered

    if spec.kind == SettingKind.INT:
        try:
            number = int(raw)
        except ValueError as exc:
            raise InvalidSettingError(
                "这一项必须是整数", details={"key": key, "value": raw}
            ) from exc
        if number < spec.minimum or (spec.maximum is not None and number > spec.maximum):
            raise InvalidSettingError(
                "这一项超出了允许范围",
                details={"key": key, "value": number, "minimum": spec.minimum,
                         "maximum": spec.maximum},
            )
        return str(number)

    if spec.kind == SettingKind.TEXT:
        if len(raw) > spec.max_chars:
            raise InvalidSettingError(
                "这一项太长了",
                details={"key": key, "max_chars": spec.max_chars, "length": len(raw)},
            )
        return raw

    # CHOICE：空串是否合法取决于这一项的可选值里有没有它（年级 = "未设置"）
    if spec.choices is None or raw not in spec.choices:
        raise InvalidSettingError(
            "这一项的取值不在允许列表里",
            details={"key": key, "value": raw, "allowed": list(spec.choices or {})},
        )
    return raw


def student_grade_options() -> list[dict[str, str]]:
    """年级选项（供接口与页面自描述）。"""
    return [{"value": value, "label": label} for value, label in STUDENT_GRADE_LABELS.items()]


def answer_length_options() -> list[dict[str, str]]:
    """回答长度选项。"""
    return [{"value": v, "label": l} for v, l in ANSWER_LENGTH_LABELS.items()]


def strictness_options() -> list[dict[str, str]]:
    """教学严格程度选项。"""
    return [
        {"value": member.name.lower(), "label": TEACHING_STRICTNESS_LABELS[member]}
        for member in TeachingStrictness
    ]
