"""错题工作流的数据契约（V0.6.7）。

这是**唯一**允许构造 `MistakeWorkflow` 的地方。与教学包同一个思路：
取值全在这里校验，构造出来的对象才允许往下游走——这样"阶段是枚举外的值"
"确认了却一道题都没识别到"这类矛盾在边界上就被挡住，而不是等到 UI 上表现成
一个说不清的状态。
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Any

from app.mistake.errors import InvalidQuestionSelectionError, MistakeError
from app.mistake.states import (
    MISTAKE_STAGE_LABELS,
    TERMINAL_MISTAKE_STAGES,
    MistakeStage,
)
from app.vision.errors import InvalidExtractionError
from app.vision.models import ExtractionResult
from app.vision.images import ImageInfo

__all__ = [
    "MistakeWorkflow",
    "build_workflow",
]


def _require_id(value: Any, *, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise MistakeError(
            f"工作流的 {field} 必须是非空字符串",
            details={"field": field, "type": type(value).__name__},
        )
    return value.strip()


def _require_bool(value: Any, *, field: str) -> bool:
    """必须是**真布尔**。

    单独挡一下：`confirmed=1` 会被 `bool()` 静默接受，而"确认过没有"决定了
    能不能进入引导，这里不能含糊。
    """
    if not isinstance(value, bool):
        raise MistakeError(
            f"工作流的 {field} 必须是布尔值",
            details={"field": field, "type": type(value).__name__},
        )
    return value


@dataclass(frozen=True)
class MistakeWorkflow:
    """一次错题分析的完整状态。

    `image_name` 是服务端生成的文件名，**不进 `to_dict()`**：它只用于
    `ImageStore` 删文件，对外暴露没有意义，还多一条可被利用的路径线索。
    """

    id: str
    session_id: str
    stage: MistakeStage
    image_name: str | None
    image_info: ImageInfo | None
    extraction: ExtractionResult | None
    selected_index: int | None
    confirmed: bool
    last_error: str | None
    created_at: str
    updated_at: str

    # ------------------------------------------------------------ 只读视图

    @property
    def stage_label(self) -> str:
        return MISTAKE_STAGE_LABELS[self.stage]

    @property
    def is_terminal(self) -> bool:
        return self.stage in TERMINAL_MISTAKE_STAGES

    @property
    def questions(self) -> tuple[Any, ...]:
        return () if self.extraction is None else self.extraction.questions

    @property
    def selected_question(self):  # type: ignore[no-untyped-def]
        """当前选中的那道题；还没选题时为 `None`。"""
        if self.selected_index is None or self.extraction is None:
            return None
        return self.extraction.questions[self.selected_index]

    # ------------------------------------------------------------ 迁移辅助

    def moved_to(
        self,
        stage: MistakeStage,
        *,
        updated_at: str,
        **changes: Any,
    ) -> "MistakeWorkflow":
        """派生一个"迁到某个阶段"的新对象。

        只做对象层面的替换，**不校验迁移合法性**——那是 `advance_stage()` 的
        职责，服务层会先调它。这样职责不重叠：迁移表管"能不能走"，
        这里只管"走完之后长什么样"。
        """
        return replace(self, stage=stage, updated_at=updated_at, **changes)

    # ------------------------------------------------------------ 序列化

    def to_dict(self) -> dict[str, Any]:
        selected = self.selected_question
        return {
            "id": self.id,
            "session_id": self.session_id,
            "stage": self.stage.name,
            "stage_label": self.stage_label,
            "image": None if self.image_info is None else self.image_info.to_dict(),
            "extraction": None if self.extraction is None else self.extraction.to_dict(),
            "selected_index": self.selected_index,
            "selected_question": None if selected is None else selected.to_dict(),
            "confirmed": self.confirmed,
            "last_error": self.last_error,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


def build_workflow(
    *,
    id: str,
    session_id: str,
    stage: Any = MistakeStage.AWAITING_IMAGE,
    image_name: Any = None,
    image_info: Any = None,
    extraction: Any = None,
    selected_index: Any = None,
    confirmed: Any = False,
    last_error: Any = None,
    created_at: str,
    updated_at: str,
) -> MistakeWorkflow:
    """唯一构造入口。"""
    if not isinstance(stage, MistakeStage):
        raise MistakeError(
            "工作流的 stage 不是合法阶段",
            details={"stage": getattr(stage, "name", repr(stage))},
        )

    if (image_name is None) != (image_info is None):
        raise MistakeError(
            "工作流的图片信息不完整（文件名与元信息必须同时存在）",
            details={
                "has_name": image_name is not None,
                "has_info": image_info is not None,
            },
        )
    if image_info is not None and not isinstance(image_info, ImageInfo):
        raise MistakeError(
            "工作流的 image_info 类型不对",
            details={"type": type(image_info).__name__},
        )
    if image_name is not None:
        image_name = _require_id(image_name, field="image_name")

    if extraction is not None and not isinstance(extraction, ExtractionResult):
        raise InvalidExtractionError(
            "工作流的 extraction 不是受校验的识别结果",
            details={"type": type(extraction).__name__},
        )

    if selected_index is not None:
        if isinstance(selected_index, bool) or not isinstance(selected_index, int):
            raise InvalidQuestionSelectionError(
                "选题下标必须是整数",
                details={"type": type(selected_index).__name__},
            )
        if selected_index < 0:
            raise InvalidQuestionSelectionError(
                "选题下标不能为负数", details={"selected_index": selected_index}
            )
        if extraction is not None and selected_index >= len(extraction.questions):
            raise InvalidQuestionSelectionError(
                "选题下标超出了识别到的题目数量",
                details={
                    "selected_index": selected_index,
                    "questions": len(extraction.questions),
                },
            )

    if last_error is not None and not isinstance(last_error, str):
        raise MistakeError(
            "工作流的 last_error 必须是字符串或 None",
            details={"type": type(last_error).__name__},
        )
    if isinstance(last_error, str):
        last_error = last_error.strip() or None

    return MistakeWorkflow(
        id=_require_id(id, field="id"),
        session_id=_require_id(session_id, field="session_id"),
        stage=stage,
        image_name=image_name,
        image_info=image_info,
        extraction=extraction,
        selected_index=selected_index,
        confirmed=_require_bool(confirmed, field="confirmed"),
        last_error=last_error,
        created_at=_require_id(created_at, field="created_at"),
        updated_at=_require_id(updated_at, field="updated_at"),
    )
