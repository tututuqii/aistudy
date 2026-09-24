"""错题分析工作流（V0.6.7）：第二个顶层入口的领域层。

这一层管什么
------------

```text
一次图片错题分析走到的阶段  →  states.py
这次分析的数据长什么样      →  models.py
上传 / 识别 / 确认 / 放弃    →  service.py
出错怎么表达                →  errors.py
```

它**不认识图片本身**（校验与存储归 `app.vision`），**不认识教学决策**
（引导阶段的策略、提示等级、Prompt 全归 `app.teaching`），
也不碰 HTTP 与 SQL。

与教学引擎的接缝只有一个
------------------------

进入 `GUIDING` 之后用 `TeachingStrategy.MISTAKE_ANALYSIS` 建一次教学状态，
此后完全交给既有的状态机与编译器——**没有第二套状态机**。
这样"错题模式"与"学习问答"在"怎么教"上不可能出现两套行为。
"""

from app.mistake.errors import (
    InvalidMistakeTransitionError,
    InvalidQuestionSelectionError,
    MistakeError,
    MistakeStageError,
    MistakeWorkflowForbiddenError,
    MistakeWorkflowNotFoundError,
)
from app.mistake.models import MistakeWorkflow, build_workflow
from app.mistake.service import (
    NO_QUESTION_NOTICE,
    SOURCE_MANUAL_CORRECTION,
    MistakeWorkflowService,
    build_mistake_workflow_service,
)
from app.mistake.states import (
    ALLOWED_MISTAKE_TRANSITIONS,
    MISTAKE_STAGE_LABELS,
    TERMINAL_MISTAKE_STAGES,
    MistakeStage,
    advance_stage,
    can_accept_image,
)

__all__ = [
    "ALLOWED_MISTAKE_TRANSITIONS",
    "MISTAKE_STAGE_LABELS",
    "NO_QUESTION_NOTICE",
    "SOURCE_MANUAL_CORRECTION",
    "TERMINAL_MISTAKE_STAGES",
    "InvalidMistakeTransitionError",
    "InvalidQuestionSelectionError",
    "MistakeError",
    "MistakeStage",
    "MistakeStageError",
    "MistakeWorkflow",
    "MistakeWorkflowForbiddenError",
    "MistakeWorkflowNotFoundError",
    "MistakeWorkflowService",
    "advance_stage",
    "build_mistake_workflow_service",
    "build_workflow",
    "can_accept_image",
]
