"""视觉提取器：把一张错题图片变成受校验的结构化结果（V0.6.7）。

接口只有一条
------------

```text
VisionExtractor.extract(image, hint="") -> ExtractionResult
```

`LLMImage` 是 `app.llm.base` 里那个纯数据契约，所以**换掉实现不需要改调用方**：
本地多模态是一条实现，V0.7 的云端兜底会是另一条，`UnavailableVisionExtractor`
则是"两条都没有"时的显式占位。

异常策略与项目别处一致
----------------------

- **上游故障照抛**（`app.llm.errors` 里的 `LLM*`）：连接失败、超时、非 2xx
  都是"这次没识别成"，要让学生知道并重试；
- **结构不对抛 `InvalidExtractionError`**：模型给了我们约定好不接受的形状。
  这里刻意**不做"跳过坏题、留下好题"的部分成功**——那会让"识别出 2 道题"
  与"图里其实有 3 道题、第 3 道解析失败"表现成同一个结果，而错题场景下
  "漏掉一道题"是学生无法察觉的错误。宁可整次失败、明确提示重新上传；
- **`CancelledError` 原样上抛**（客户端断开时不能吞）。

不做的事：不校验图片（那是 `app.vision.images`）、不判断置信度够不够
（那是工作流层与 UI 的事）、不碰数据库、不认识 FastAPI。
"""

from __future__ import annotations

import json
from abc import ABC, abstractmethod
from typing import Any

from app.core.logging import get_logger
from app.llm.base import LLMChatOptions, LLMClient, LLMImage
from app.llm.errors import LLMError
from app.vision.errors import InvalidExtractionError, VisionUnavailableError
from app.vision.models import (
    DEFAULT_LOW_CONFIDENCE_THRESHOLD,
    ExtractedQuestion,
    ExtractionResult,
    build_extracted_question,
    build_extraction_result,
)

__all__ = [
    "EXTRACTION_PROMPT",
    "CloudVisionExtractor",
    "FallbackVisionExtractor",
    "LocalVisionExtractor",
    "UnavailableVisionExtractor",
    "VisionExtractor",
    "build_vision_extractor",
    "parse_extraction_payload",
]

logger = get_logger(__name__)

#: 识别使用的结果来源标识（落库用，排查"这道题为什么讲偏了"要看它）
SOURCE_VISION = "vision_extraction"

#: 识别用的温度：要的是"照着图抄"，不是"发挥"
EXTRACTION_TEMPERATURE = 0.1

#: 单次识别的生成长度上限。多题页面 + 每题的步骤与批改痕迹，
#: 1024 会截断，2048 有余量又不至于让坏输出无限膨胀。
EXTRACTION_MAX_TOKENS = 2048

#: 识别指令。三条要点：
#: 1. 结构写死（配合 `request_json` 的语法约束，实测稳定）；
#: 2. 明确"不要补全、不要推理、不要修正"——4B 模型看到错题会忍不住纠正，
#:    而这一步只要**如实转写**，纠错是后面引导阶段的事；
#: 3. "最早出错的那一步"是 spec 的硬要求，必须在指令里点名。
EXTRACTION_PROMPT = """你是错题识别助手。请阅读图片里的作业内容，只输出一个 JSON 对象。

要求：
1. 一张图里可能有多道题，全部放进 questions 数组；
2. 每道题包含这些字段：
   - question_text：题干原文（题号可以保留）
   - student_steps：学生写的每一步，按从上到下的顺序
   - student_answer：学生最后写的答案；没写就留空字符串
   - teacher_marks：老师的批改痕迹（红叉、批注文字、对勾等）；没有就给空数组
   - suspected_error_step：**最早**出错的那一步原文；看不出错误就留空字符串
   - error_type：错误类型（移项错误 / 计算错误 / 概念混淆 / 抄题错误 /
     单位错误 / 其他）；看不出就留空字符串
   - confidence：你对自己这次识别的把握，0 到 1 之间的小数
3. 只如实转写你在图里看到的内容：不要补全、不要推理、不要替学生改正错误。
4. 不要输出 JSON 以外的任何文字。

输出格式（严格照此结构）：
{"questions":[{"question_text":"","student_steps":[],"student_answer":"",
"teacher_marks":[],"suspected_error_step":"","error_type":"","confidence":0.0}]}"""


class VisionExtractor(ABC):
    """把图片变成结构化识别结果的契约。

    `name` 会进日志与调试信息，便于区分"这次是谁识别的"。
    """

    name: str = "vision_extractor"

    @abstractmethod
    async def extract(self, image: LLMImage, *, hint: str = "") -> ExtractionResult:
        """识别一张图。

        `hint` 是给实现的附加说明（例如"只分析第 2 题"）——本版本的本地实现
        没有用它，但把它放进签名里，V0.7 的云端实现需要时就不必改契约。
        """


def _strip_code_fence(text: str) -> str:
    """剥掉模型偶尔会加的 ```json 围栏。

    `response_format={"type":"json_object"}` 下实测不会出现围栏，
    但换模型或换 llama.cpp 版本时它会冒出来；多这一层不影响正常情况。
    """
    stripped = text.strip()
    if not stripped.startswith("```"):
        return stripped
    first_newline = stripped.find("\n")
    if first_newline == -1:
        return stripped
    body = stripped[first_newline + 1 :]
    closing = body.rfind("```")
    if closing != -1:
        body = body[:closing]
    return body.strip()


def parse_extraction_payload(
    raw: str,
    *,
    source: str = SOURCE_VISION,
    low_confidence_threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
) -> ExtractionResult:
    """把模型返回的原始文本解析成受校验的 `ExtractionResult`。

    单独抽成模块级函数（而不是藏在类里），是为了让"上游给了一段这样的文本，
    我们能得到什么"可以脱离网络直接测——非法 JSON、缺字段、类型错、
    `confidence` 越界这些用例都靠它。
    """
    text = _strip_code_fence(raw or "")
    if not text:
        raise InvalidExtractionError(
            "识别结果为空，需要重新上传或人工确认",
            details={"reason": "empty_payload", "origin": source},
        )

    try:
        data: Any = json.loads(text)
    except ValueError as exc:
        raise InvalidExtractionError(
            "识别结果不是合法的 JSON，需要重新上传或人工确认",
            details={"reason": "invalid_json", "origin": source, "error": str(exc)},
        ) from exc

    if isinstance(data, list):
        # 模型偶尔直接给一个数组，等价接受
        data = {"questions": data}
    if not isinstance(data, dict):
        raise InvalidExtractionError(
            "识别结果的顶层不是 JSON 对象",
            details={"type": type(data).__name__, "origin": source},
        )

    raw_questions = data.get("questions", [])
    if raw_questions is None:
        raw_questions = []
    if not isinstance(raw_questions, list):
        raise InvalidExtractionError(
            "识别结果的 questions 不是数组",
            details={"type": type(raw_questions).__name__, "origin": source},
        )

    questions: list[ExtractedQuestion] = []
    for index, item in enumerate(raw_questions):
        if not isinstance(item, dict):
            raise InvalidExtractionError(
                "识别结果的 questions 里含有非对象成员",
                details={
                    "index": index,
                    "type": type(item).__name__,
                    "origin": source,
                },
            )
        questions.append(
            build_extracted_question(
                question_text=item.get("question_text", ""),
                student_steps=item.get("student_steps", []),
                student_answer=item.get("student_answer", ""),
                teacher_marks=item.get("teacher_marks", []),
                suspected_error_step=item.get("suspected_error_step", ""),
                error_type=item.get("error_type", ""),
                confidence=item.get("confidence", 0.0),
                origin=f"{source}#{index}",
            )
        )

    return build_extraction_result(
        questions,
        source=source,
        low_confidence_threshold=low_confidence_threshold,
    )


class LocalVisionExtractor(VisionExtractor):
    """通过本地 llama-server 的多模态能力识别错题。

    **部署前提**：llama-server 必须用**与主模型匹配的** `--mmproj` 启动，
    否则图片会被静默忽略——这也是为什么启动脚本里 `--image-min-tokens 1024`
    与 `--mmproj` 是绑在一起的（见 `run-qwen3.5-4b-vision.bat` 的注释）。

    它只借 `LLMClient` 这一个既有的可替换接口，不自己发 HTTP。
    """

    name = "local_vision"

    def __init__(
        self,
        client: LLMClient,
        *,
        low_confidence_threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
    ) -> None:
        self._client = client
        self._threshold = float(low_confidence_threshold)

    async def extract(self, image: LLMImage, *, hint: str = "") -> ExtractionResult:
        prompt = EXTRACTION_PROMPT
        extra = (hint or "").strip()
        if extra:
            prompt = f"{prompt}\n\n补充说明：{extra}"

        reply = await self._client.chat(
            prompt,
            options=LLMChatOptions(
                images=(image,),
                request_json=True,
                temperature=EXTRACTION_TEMPERATURE,
                max_tokens=EXTRACTION_MAX_TOKENS,
            ),
        )
        # 只记长度与题数，绝不记录图片内容或回答正文（可能含学生的个人信息）
        result = parse_extraction_payload(
            reply.reply,
            source=SOURCE_VISION,
            low_confidence_threshold=self._threshold,
        )
        logger.info(
            "错题识别完成 | questions=%d | 低置信度=%d | 返回字符=%d",
            len(result.questions),
            len(result.low_confidence_indexes),
            len(reply.reply),
        )
        return result


class CloudVisionExtractor(LocalVisionExtractor):
    """用**云端视觉模型**跑同一条识别指令（V0.7）。

    识别指令与结构化校验完全复用——云端模型拿到的任务和本地一致，
    只是权重不一样。`name` 进日志，用于区分"这次识别是谁做的"。
    """

    name = "cloud_vision"


class FallbackVisionExtractor(VisionExtractor):
    """本地识别**成功了但不合格**时的云端视觉兜底（V0.7）。

    分层分工（与 `app/llm/fallback.py` 的 RoutingLLMClient 不重叠）：

    - **硬失败**（连接不上、超时、返回非法结构）→ 由 `LLMClient` 层的
      路由客户端兜底（带图 + 云端具备视觉能力时）；
    - **软失败**（本层）：本地识别成功返回了，但**一道题都没认出**或
      **存在低置信度题目**——识别"完成"了但质量存疑，值得换云端再试一次。
      两次结果里留更好的那个（非空优先，其次取最低置信度更高者）。

    云端兜底失败时**返回本地结果**而不是报错：本地已经给出了一份诚实的
    观察值，云端失败不该把它毁掉；失败本身进日志（不含图片数据）。
    """

    name = "fallback_vision"

    def __init__(
        self,
        primary: VisionExtractor,
        secondary: VisionExtractor,
        *,
        threshold: float,
    ) -> None:
        self._primary = primary
        self._secondary = secondary
        self._threshold = float(threshold)
        self.last_retry_reason: str | None = None

    @property
    def primary(self) -> VisionExtractor:
        return self._primary

    @property
    def secondary(self) -> VisionExtractor:
        return self._secondary

    def _should_retry(self, result: ExtractionResult) -> tuple[bool, str]:
        if result.is_empty:
            return True, "empty_result"
        if result.low_confidence_indexes:
            return True, "low_confidence"
        return False, ""

    async def extract(self, image: LLMImage, *, hint: str = "") -> ExtractionResult:
        result = await self._primary.extract(image, hint=hint)
        retry, reason = self._should_retry(result)
        if not retry:
            self.last_retry_reason = None
            return result

        logger.info(
            "本地识别质量存疑，尝试云端视觉兜底 | reason=%s | questions=%d",
            reason,
            len(result.questions),
        )
        try:
            second = await self._secondary.extract(image, hint=hint)
        except LLMError:
            # 云端也没成：本地结果是诚实的观察值，不能因为它"质量存疑"就丢掉
            logger.warning("云端视觉兜底失败，保留本地识别结果 | reason=%s", reason)
            self.last_retry_reason = f"{reason}:cloud_failed"
            return result

        better = self._better_of(result, second)
        self.last_retry_reason = reason if better is not result else None
        return better

    def _better_of(
        self, primary: ExtractionResult, second: ExtractionResult
    ) -> ExtractionResult:
        """两次识别里留更好的那个：非空优先，其次最低置信度更高。"""
        if primary.is_empty:
            return second if not second.is_empty else primary
        if second.is_empty:
            return primary
        primary_min = min(q.confidence for q in primary.questions)
        second_min = min(q.confidence for q in second.questions)
        return second if second_min > primary_min else primary


class UnavailableVisionExtractor(VisionExtractor):
    """没有可用视觉通道时的显式占位。

    这不是"忘了实现"，而是一个**有语义的实现**：它让"视觉能力不可用"变成
    一个明确的、可测试的状态（`vision_unavailable` → 前端提示"需要重新上传
    或人工确认识别结果"），而不是让调用方去猜 `None` 是什么意思。

    两个真实用途：

    1. `VISION_ENABLED=false` 时装配它——本机没装 mmproj、或想跑纯文本模式；
    2. V0.7 接入云端兜底后，本地与云端**都**不可用时落到它这里。

    spec 要求的"为将来的统一视觉 fallback 预留接口"就落在
    `VisionExtractor` + 这个类上：将来只需再加一条实现，
    上层（工作流、路由、前端）一行都不用改。
    """

    name = "unavailable"

    def __init__(self, reason: str = "") -> None:
        self._reason = reason.strip()

    @property
    def reason(self) -> str:
        return self._reason

    async def extract(self, image: LLMImage, *, hint: str = "") -> ExtractionResult:
        raise VisionUnavailableError(
            "当前无法识别这张图片，请重新上传，或自己核对并确认下方内容后继续",
            details={"reason": self._reason or "vision_disabled"},
        )


def build_vision_extractor(
    client: LLMClient,
    *,
    enabled: bool = True,
    low_confidence_threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
    cloud_client: LLMClient | None = None,
) -> VisionExtractor:
    """按配置装配视觉提取器。

    `enabled=False` 时给的是 `UnavailableVisionExtractor`——**不是 `None`**，
    这样上层不必处理"提取器可能不存在"这件事，永远只需要 `await extract(...)`。

    `cloud_client` 是**直连云端**的客户端（V0.7）：
    - 传了且声明了视觉能力 → 包一层 `FallbackVisionExtractor`，
      本地识别"一道题都没认出"或"存在低置信度题"时换云端再试一次；
    - 没传 / 未声明视觉能力 → 只用本地（路由层也把带图任务钉在本地，
      两个层次分别兜"硬失败"与"质量存疑"两种不同的失败模式）。
    """
    if not enabled:
        return UnavailableVisionExtractor(reason="vision_disabled")

    primary = LocalVisionExtractor(
        client,
        low_confidence_threshold=low_confidence_threshold,
    )
    if cloud_client is None or not cloud_client.supports_vision:
        return primary

    secondary = CloudVisionExtractor(
        cloud_client,
        low_confidence_threshold=low_confidence_threshold,
    )
    return FallbackVisionExtractor(
        primary,
        secondary,
        threshold=low_confidence_threshold,
    )
