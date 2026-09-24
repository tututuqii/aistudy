"""视觉兜底提取器（`FallbackVisionExtractor`）的测试（V0.7）。

分层分工：**硬失败**（连不上/超时）由 `RoutingLLMClient` 兜；
本层只管"识别**成功了**但质量存疑"——一道题都没认出、或存在低置信度题——
此时换云端再试一次，两次结果里留更好的那个。

对应 spec 的"错题图片识别失败、置信度低或关键信息缺失 → 考虑云端"与
验收项"低置信度图片可以进入视觉 cloud fallback"。
"""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from app.llm.base import LLMImage
from app.llm.errors import LLMError
from app.vision.extractor import (
    CloudVisionExtractor,
    FallbackVisionExtractor,
    LocalVisionExtractor,
    VisionExtractor,
    build_vision_extractor,
)
from app.vision.models import build_extraction_result, build_extracted_question

IMAGE = LLMImage(mime_type="image/png", data_base64="QUJD")


class ScriptedExtractor(VisionExtractor):
    """按脚本返回结果的假提取器（也可让它抛错）。"""

    name = "scripted"

    def __init__(self, results: list[Any]) -> None:
        self._results = list(results)
        self.calls = 0

    async def extract(self, image: LLMImage, *, hint: str = ""):
        self.calls += 1
        item = self._results.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def result_with(confidences: list[float]):  # type: ignore[no-untyped-def]
    return build_extraction_result(
        [
            build_extracted_question(question_text=f"第{i + 1}题", confidence=c)
            for i, c in enumerate(confidences)
        ]
    )


def run(extractor: VisionExtractor) -> Any:
    return asyncio.run(extractor.extract(IMAGE))


# ---------------------------------------------------------------- 不触发兜底


def test_confident_primary_result_is_returned_as_is() -> None:
    """本地识别置信度全部达标：不惊动云端。"""
    primary = ScriptedExtractor([result_with([0.95])])
    secondary = ScriptedExtractor([result_with([0.99])])
    extractor = FallbackVisionExtractor(primary, secondary, threshold=0.6)

    result = run(extractor)

    assert len(result.questions) == 1
    assert result.questions[0].confidence == pytest.approx(0.95)
    assert secondary.calls == 0
    assert extractor.last_retry_reason is None


# ---------------------------------------------------------------- 空结果触发


def test_empty_primary_result_retries_on_the_cloud() -> None:
    """一道题都没认出 → 换云端；云端认出来了就用云端的。"""
    primary = ScriptedExtractor([build_extraction_result([])])
    secondary = ScriptedExtractor([result_with([0.8])])
    extractor = FallbackVisionExtractor(primary, secondary, threshold=0.6)

    result = run(extractor)

    assert len(result.questions) == 1
    assert primary.calls == 1 and secondary.calls == 1
    assert extractor.last_retry_reason == "empty_result"


def test_empty_everywhere_still_returns_an_honest_empty_result() -> None:
    """云端也一无所获：返回诚实的空结果（"没认出题"是结果不是错误）。"""
    primary = ScriptedExtractor([build_extraction_result([])])
    secondary = ScriptedExtractor([build_extraction_result([])])
    extractor = FallbackVisionExtractor(primary, secondary, threshold=0.6)

    result = run(extractor)

    assert result.is_empty is True


# ---------------------------------------------------------------- 低置信度触发


def test_low_confidence_primary_retries_and_keeps_the_better_result() -> None:
    """本地有低置信度题、云端整体把握更高 → 采用云端结果。"""
    primary = ScriptedExtractor([result_with([0.3, 0.9])])
    secondary = ScriptedExtractor([result_with([0.85, 0.9])])
    extractor = FallbackVisionExtractor(primary, secondary, threshold=0.6)

    result = run(extractor)

    assert result.low_confidence_indexes == ()  # 云端结果没有低置信度题
    assert extractor.last_retry_reason == "low_confidence"


def test_cloud_result_that_is_worse_is_discarded() -> None:
    """云端的结果反而更差（最低置信度更低）→ 保留本地结果。"""
    primary = ScriptedExtractor([result_with([0.3, 0.9])])
    secondary = ScriptedExtractor([result_with([0.1, 0.2])])
    extractor = FallbackVisionExtractor(primary, secondary, threshold=0.6)

    result = run(extractor)

    assert result.questions[0].confidence == pytest.approx(0.3)
    assert extractor.last_retry_reason is None  # 没有采用云端结果


# ---------------------------------------------------------------- 云端失败


def test_cloud_failure_keeps_the_honest_local_result() -> None:
    """云端兜底失败：本地结果（哪怕质量存疑）不能被毁掉。"""
    primary = ScriptedExtractor([result_with([0.3])])
    secondary = ScriptedExtractor([LLMError("云端没起来")])
    extractor = FallbackVisionExtractor(primary, secondary, threshold=0.6)

    result = run(extractor)

    assert len(result.questions) == 1
    assert result.questions[0].confidence == pytest.approx(0.3)
    assert extractor.last_retry_reason == "low_confidence:cloud_failed"


# ---------------------------------------------------------------- 装配


def test_builder_returns_plain_local_when_cloud_client_is_missing() -> None:
    client = FakeEngineForBuilder()
    extractor = build_vision_extractor(
        client, enabled=True, low_confidence_threshold=0.6, cloud_client=None
    )

    assert isinstance(extractor, LocalVisionExtractor)
    assert not isinstance(extractor, CloudVisionExtractor)


def test_builder_returns_plain_local_when_cloud_has_no_vision() -> None:
    client = FakeEngineForBuilder()
    cloud = FakeEngineForBuilder(vision_model="")
    extractor = build_vision_extractor(
        client, enabled=True, low_confidence_threshold=0.6, cloud_client=cloud
    )

    assert isinstance(extractor, LocalVisionExtractor)
    assert not isinstance(extractor, CloudVisionExtractor)


def test_builder_wraps_fallback_when_cloud_has_vision() -> None:
    client = FakeEngineForBuilder()
    cloud = FakeEngineForBuilder(vision_model="qwen-vl-max")
    extractor = build_vision_extractor(
        client, enabled=True, low_confidence_threshold=0.6, cloud_client=cloud
    )

    assert isinstance(extractor, FallbackVisionExtractor)
    assert isinstance(extractor.secondary, CloudVisionExtractor)
    assert extractor.secondary.name == "cloud_vision"


def test_builder_still_returns_unavailable_when_disabled() -> None:
    client = FakeEngineForBuilder()
    cloud = FakeEngineForBuilder(vision_model="qwen-vl-max")
    extractor = build_vision_extractor(
        client, enabled=False, low_confidence_threshold=0.6, cloud_client=cloud
    )

    from app.vision.extractor import UnavailableVisionExtractor

    assert isinstance(extractor, UnavailableVisionExtractor)


class FakeEngineForBuilder:
    """只为了喂给 build_vision_extractor 的最小桩（builder 不调它）。

    `supports_vision` 与 CloudLLMClient 同一规则：配了视觉模型才算有。
    """

    provider = "fake"
    model_name = "fake"

    def __init__(self, vision_model: str = "") -> None:
        self._vision_model = vision_model
        self.supports_vision = bool(vision_model.strip())

    async def chat(self, message: str, *, options: Any = None) -> Any:  # pragma: no cover
        raise AssertionError("builder 不应该调模型")

    async def astream(self, message: str, *, options: Any = None) -> Any:  # pragma: no cover
        raise AssertionError("builder 不应该调模型")
        yield

    async def aclose(self) -> None:
        return None
