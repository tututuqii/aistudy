"""错题分析接口的端到端行为（V0.6.7）。

第二个顶层入口的对外口子。全部用假提取器 + 假模型客户端跑通整条链：
不依赖真实模型、真实网络，但**接口语义、阶段约束与错误码都是真的**。

这里同时钉住 spec 的三条硬要求：

- 引导轮次的策略必须由**入口**固定为 `MISTAKE_ANALYSIS`（分类器不参与）；
- 识别出的题面必须真的送进模型（否则"先指出最早错在哪一步"无从谈起）；
- 识别出了正确答案、老师批改过，都**不能**绕过答案权限。
"""

from __future__ import annotations

import base64
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.mistake import get_vision_extractor
from app.llm.base import (
    LLMChatOptions,
    LLMClient,
    LLMImage,
    LLMReply,
    LLMStreamDelta,
)
from app.llm.provider import get_llm_client
from app.vision.extractor import VisionExtractor
from app.vision.models import build_extracted_question, build_extraction_result
from tests.image_bytes import make_png

BASE = "/api/mistake/workflows"


# --------------------------------------------------------------------- 假实现


class ScriptedExtractor(VisionExtractor):
    """按预设返回识别结果的假提取器；记录收到的图片。"""

    name = "scripted_vision"

    def __init__(self, result: Any, error: BaseException | None = None) -> None:
        self._result = result
        self._error = error
        self.images: list[LLMImage] = []

    async def extract(self, image: LLMImage, *, hint: str = "") -> Any:
        self.images.append(image)
        if self._error is not None:
            raise self._error
        return self._result


class ScriptedLLM(LLMClient):
    """按提示词内容分发的假模型：判定器、评估器、生成各答各的。"""

    provider = "fake"
    model_name = "fake-model"

    def __init__(self, reply: str = "我们先看第一步。") -> None:
        self._reply = reply
        self.calls: list[tuple[str, LLMChatOptions | None]] = []

    async def chat(
        self, message: str, *, options: LLMChatOptions | None = None
    ) -> LLMReply:
        self.calls.append((message, options))
        if "对话关系判定器" in message:
            return LLMReply(
                reply='{"relation": "FOLLOW_UP"}', provider=self.provider, model=self.model_name
            )
        if "学生回答评估器" in message:
            return LLMReply(
                reply='{"status": "STUCK"}', provider=self.provider, model=self.model_name
            )
        return LLMReply(reply=self._reply, provider=self.provider, model=self.model_name)

    async def astream(  # type: ignore[override]
        self, message: str, *, options: LLMChatOptions | None = None
    ):
        raise NotImplementedError("错题引导只用一次性调用")
        yield LLMStreamDelta()  # pragma: no cover


def vision_result(**overrides: Any):  # type: ignore[no-untyped-def]
    question = {
        "question_text": "3x + 5 = 20，求 x",
        "student_steps": ["3x = 20 + 5", "3x = 25", "x = 25 / 3"],
        "student_answer": "x = 8.3",
        "teacher_marks": ["第一个等号旁打叉"],
        "suspected_error_step": "3x = 20 + 5",
        "error_type": "移项错误",
        "confidence": 0.55,
    }
    question.update(overrides)
    return build_extraction_result([build_extracted_question(**question)])


@pytest.fixture()
def scripted_llm() -> ScriptedLLM:
    return ScriptedLLM()


@pytest.fixture()
def api(
    client: TestClient,
    scripted_llm: ScriptedLLM,
) -> TestClient:
    """带假提取器与假模型的接口。"""
    client.app.dependency_overrides[get_vision_extractor] = lambda: ScriptedExtractor(
        vision_result()
    )
    client.app.dependency_overrides[get_llm_client] = lambda: scripted_llm
    yield client
    client.app.dependency_overrides.clear()


# --------------------------------------------------------------------- 流程工具


def create_session(client: TestClient, headers: dict[str, str], subject: str = "math") -> str:
    response = client.post("/api/sessions", json={"subject": subject}, headers=headers)
    assert response.status_code == 201
    return response.json()["id"]


def start_workflow(api: TestClient, headers: dict[str, str], session_id: str) -> dict[str, Any]:
    response = api.post(BASE, json={"session_id": session_id}, headers=headers)
    assert response.status_code == 200, response.text
    return response.json()


def upload_image(
    api: TestClient,
    headers: dict[str, str],
    workflow_id: str,
    *,
    data: bytes | None = None,
    filename: str = "q.png",
    mime: str = "image/png",
) -> Any:
    payload = {
        "image_base64": base64.b64encode(data if data is not None else make_png()).decode(),
        "filename": filename,
        "mime_type": mime,
    }
    return api.post(f"{BASE}/{workflow_id}/image", json=payload, headers=headers)


def take_to_guiding(api: TestClient, headers: dict[str, str]) -> tuple[str, dict[str, Any]]:
    """开一段学习 → 建工作流 → 传图 → 确认，直接走到引导阶段。"""
    session_id = create_session(api, headers)
    workflow = start_workflow(api, headers, session_id)
    uploaded = upload_image(api, headers, workflow["id"])
    assert uploaded.status_code == 200, uploaded.text
    confirmed = api.post(f"{BASE}/{workflow['id']}/confirm", json={}, headers=headers)
    assert confirmed.status_code == 200, confirmed.text
    return session_id, confirmed.json()


def last_messages(repository: Any, session_id: str) -> list[Any]:  # type: ignore[no-untyped-def]
    return repository.list_messages(session_id)


# --------------------------------------------------------------------- 开始


def test_start_returns_an_awaiting_image_workflow(api: TestClient, student_headers: Callable[..., dict[str, str]]) -> None:
    session_id = create_session(api, student_headers())

    payload = start_workflow(api, student_headers(), session_id)

    assert payload["stage"] == "AWAITING_IMAGE"
    assert payload["stage_label"] == "等待上传图片"
    assert payload["session_id"] == session_id
    assert payload["confirmed"] is False
    assert payload["id"].startswith("mis")
    # 服务端内部信息不该出现在响应里
    assert "image_name" not in payload


def test_start_unknown_session_is_404(api: TestClient, student_headers: Callable[..., dict[str, str]]) -> None:
    response = api.post(BASE, json={"session_id": "ses-nope"}, headers=student_headers())

    assert response.status_code == 404
    # 学生这一步的动作是"开始"，缺的是学习记录本身——沿用 db 层的语义码
    assert response.json()["error"]["code"] == "session_not_found"


def test_start_other_students_session_is_403(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers("stu-owner"))

    response = api.post(
        BASE, json={"session_id": session_id}, headers=student_headers("stu-other")
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "session_forbidden"


def test_start_without_session_id_is_422(api: TestClient, student_headers: Callable[..., dict[str, str]]) -> None:
    response = api.post(BASE, json={}, headers=student_headers())

    assert response.status_code == 422


def test_start_replaces_the_previous_unfinished_workflow(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    first = start_workflow(api, student_headers(), session_id)
    upload_image(api, student_headers(), first["id"])

    second = start_workflow(api, student_headers(), session_id)

    assert second["id"] != first["id"]
    reloaded = api.get(f"{BASE}/{first['id']}", headers=student_headers())
    assert reloaded.json()["stage"] == "ABANDONED"


# --------------------------------------------------------------------- 读取


def test_get_returns_the_current_state(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)

    response = api.get(f"{BASE}/{workflow['id']}", headers=student_headers())

    assert response.status_code == 200
    assert response.json()["stage"] == "AWAITING_IMAGE"


def test_get_unknown_workflow_is_404(api: TestClient, student_headers: Callable[..., dict[str, str]]) -> None:
    response = api.get(f"{BASE}/mis-nope", headers=student_headers())

    assert response.status_code == 404


def test_get_other_students_workflow_is_403(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers("stu-owner"))
    workflow = start_workflow(api, student_headers("stu-owner"), session_id)

    response = api.get(f"{BASE}/{workflow['id']}", headers=student_headers("stu-other"))

    assert response.status_code == 403


# --------------------------------------------------------------------- 上传识别


def test_upload_returns_the_structured_extraction(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)

    response = upload_image(api, student_headers(), workflow["id"])

    assert response.status_code == 200
    payload = response.json()
    assert payload["stage"] == "AWAITING_CONFIRMATION"
    assert payload["confirmed"] is False
    extraction = payload["extraction"]
    assert extraction["source"] == "vision_extraction"
    question = extraction["questions"][0]
    assert question["question_text"] == "3x + 5 = 20，求 x"
    assert question["student_steps"] == ["3x = 20 + 5", "3x = 25", "x = 25 / 3"]
    assert question["suspected_error_step"] == "3x = 20 + 5"
    assert question["error_type"] == "移项错误"
    # 0.55 < 0.6：低置信度要标出来，前端才知道该提示"请核对"
    assert extraction["low_confidence_indexes"] == [0]


def test_upload_invalid_base64_is_422(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)

    response = api.post(
        f"{BASE}/{workflow['id']}/image",
        json={"image_base64": "这不是 base64!!"},
        headers=student_headers(),
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "corrupted_image"
    # 状态一个字段都没动：还是等待上传，原识别结果不被冲掉
    reloaded = api.get(f"{BASE}/{workflow['id']}", headers=student_headers())
    assert reloaded.json()["stage"] == "AWAITING_IMAGE"


def test_upload_non_image_is_422(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)

    response = upload_image(
        api,
        student_headers(),
        workflow["id"],
        data="完全不是图片".encode("utf-8"),
        filename="q.png",
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "image_type_not_allowed"


def test_upload_too_large_is_422(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)
    big = b"\x89PNG\r\n\x1a\n" + b"\x00" * (10 * 1024 * 1024)

    response = upload_image(api, student_headers(), workflow["id"], data=big)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "image_too_large"


def test_upload_empty_base64_is_422(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)

    response = api.post(
        f"{BASE}/{workflow['id']}/image", json={"image_base64": ""}, headers=student_headers()
    )

    assert response.status_code == 422


def test_upload_without_any_question_is_200_with_a_notice(
    client: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    """"图里没题"是结果不是故障：退回等待上传并说明原因。"""
    client.app.dependency_overrides[get_vision_extractor] = lambda: ScriptedExtractor(
        build_extraction_result([])
    )
    try:
        session_id = create_session(client, student_headers())
        workflow = start_workflow(client, student_headers(), session_id)

        response = upload_image(client, student_headers(), workflow["id"])
    finally:
        client.app.dependency_overrides.clear()

    assert response.status_code == 200
    payload = response.json()
    assert payload["stage"] == "AWAITING_IMAGE"
    assert payload.get("extraction") is None
    assert payload["last_error"]
    assert "重新" in payload["last_error"] or "清晰" in payload["last_error"]


def test_upload_when_vision_is_unavailable_is_503(
    client: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    """"没有视觉通道"必须是一个明确的状态，而不是悄悄返回空结果。"""
    from app.vision.extractor import UnavailableVisionExtractor

    client.app.dependency_overrides[get_vision_extractor] = lambda: UnavailableVisionExtractor()
    try:
        session_id = create_session(client, student_headers())
        workflow = start_workflow(client, student_headers(), session_id)

        response = upload_image(client, student_headers(), workflow["id"])
    finally:
        client.app.dependency_overrides.clear()

    assert response.status_code == 503
    error = response.json()["error"]
    assert error["code"] == "vision_unavailable"
    assert "重新上传" in error["message"]
    # 状态退回等待上传：学生可以马上重试
    reloaded = client.get(f"{BASE}/{workflow['id']}", headers=student_headers())
    assert reloaded.json()["stage"] == "AWAITING_IMAGE"


def test_upload_after_terminal_stage_is_409(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)
    api.post(f"{BASE}/{workflow['id']}/abandon", headers=student_headers())

    response = upload_image(api, student_headers(), workflow["id"])

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "mistake_stage_conflict"


def test_upload_needs_the_same_student(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers("stu-owner"))
    workflow = start_workflow(api, student_headers("stu-owner"), session_id)

    response = upload_image(api, student_headers("stu-other"), workflow["id"])

    assert response.status_code == 403


# --------------------------------------------------------------------- 确认


def test_confirm_single_question_without_index(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)
    upload_image(api, student_headers(), workflow["id"])

    response = api.post(f"{BASE}/{workflow['id']}/confirm", json={}, headers=student_headers())

    assert response.status_code == 200
    payload = response.json()
    assert payload["stage"] == "GUIDING"
    assert payload["confirmed"] is True
    assert payload["selected_index"] == 0
    assert payload["selected_question"]["question_text"] == "3x + 5 = 20，求 x"
    # 确认之后原图就不在了
    assert payload.get("image") is None


def test_confirm_multi_question_requires_an_index(
    client: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    """"系统不替学生挑题，更不会把整页题连着讲"。"""
    two = build_extraction_result(
        [
            build_extracted_question(question_text="第一题", confidence=0.9),
            build_extracted_question(question_text="第二题", confidence=0.9),
        ]
    )
    client.app.dependency_overrides[get_vision_extractor] = lambda: ScriptedExtractor(two)
    try:
        session_id = create_session(client, student_headers())
        workflow = start_workflow(client, student_headers(), session_id)
        upload_image(client, student_headers(), workflow["id"])

        response = client.post(
            f"{BASE}/{workflow['id']}/confirm", json={}, headers=student_headers()
        )
    finally:
        client.app.dependency_overrides.clear()

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "invalid_question_selection"
    reloaded = client.get(f"{BASE}/{workflow['id']}", headers=student_headers())
    assert reloaded.json()["stage"] == "AWAITING_CONFIRMATION"


def test_confirm_multi_question_with_index_selects_that_one(
    client: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    two = build_extraction_result(
        [
            build_extracted_question(question_text="第一题", confidence=0.9),
            build_extracted_question(question_text="第二题", confidence=0.9),
        ]
    )
    client.app.dependency_overrides[get_vision_extractor] = lambda: ScriptedExtractor(two)
    try:
        session_id = create_session(client, student_headers())
        workflow = start_workflow(client, student_headers(), session_id)
        upload_image(client, student_headers(), workflow["id"])

        response = client.post(
            f"{BASE}/{workflow['id']}/confirm",
            json={"selected_index": 1},
            headers=student_headers(),
        )
    finally:
        client.app.dependency_overrides.clear()

    assert response.status_code == 200
    assert response.json()["selected_question"]["question_text"] == "第二题"


def test_confirm_out_of_range_index_is_422(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)
    upload_image(api, student_headers(), workflow["id"])

    response = api.post(
        f"{BASE}/{workflow['id']}/confirm",
        json={"selected_index": 9},
        headers=student_headers(),
    )

    assert response.status_code == 422


def test_confirm_with_correction_uses_the_corrected_text(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)
    upload_image(api, student_headers(), workflow["id"])

    response = api.post(
        f"{BASE}/{workflow['id']}/confirm",
        json={
            "questions": [
                {
                    "question_text": "学生改过的题干：4x + 5 = 20",
                    "suspected_error_step": "学生自己指出的那一步",
                    "confidence": 0.8,
                }
            ]
        },
        headers=student_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["extraction"]["source"] == "manual_correction"
    assert payload["selected_question"]["question_text"] == "学生改过的题干：4x + 5 = 20"
    assert payload["selected_question"]["suspected_error_step"] == "学生自己指出的那一步"


def test_confirm_correction_with_empty_text_is_500(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    """输入来自我们自己的前端：字段对不上是契约脱节（500），不是学生的错。"""
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)
    upload_image(api, student_headers(), workflow["id"])

    response = api.post(
        f"{BASE}/{workflow['id']}/confirm",
        json={"questions": [{"question_text": "  "}]},
        headers=student_headers(),
    )

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "invalid_extraction"


def test_confirm_before_any_extraction_is_409(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)

    response = api.post(f"{BASE}/{workflow['id']}/confirm", json={}, headers=student_headers())

    assert response.status_code == 409


def test_confirm_twice_is_409(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    start_workflow(api, student_headers(), session_id)
    _, confirmed = take_to_guiding(api, student_headers())

    response = api.post(f"{BASE}/{confirmed['id']}/confirm", json={}, headers=student_headers())

    assert response.status_code == 409


# --------------------------------------------------------------------- 引导问答


def test_turn_before_confirming_is_409(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)

    response = api.post(
        f"{BASE}/{workflow['id']}/turns", json={"message": "我不知道"}, headers=student_headers()
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "mistake_stage_conflict"


def test_turn_returns_the_reply_and_the_workflow(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    _, confirmed = take_to_guiding(api, student_headers())

    response = api.post(
        f"{BASE}/{confirmed['id']}/turns",
        json={"message": "我不知道从哪开始"},
        headers=student_headers(),
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["reply"] == "我们先看第一步。"
    assert payload["provider"] == "fake"
    assert payload["workflow"]["stage"] == "GUIDING"


def test_turn_saves_the_message_and_the_teaching_metadata(
    api: TestClient, student_headers: Callable[..., dict[str, str]], repository: Any
) -> None:
    session_id, confirmed = take_to_guiding(api, student_headers())

    api.post(
        f"{BASE}/{confirmed['id']}/turns",
        json={"message": "我不知道从哪开始"},
        headers=student_headers(),
    )

    messages = last_messages(repository, session_id)
    assert [m.role for m in messages] == ["user", "assistant"]
    for message in messages:
        # 策略由**入口**固定，不经过分类器
        assert message.teaching_strategy == "MISTAKE_ANALYSIS"
        assert message.question_type == "mistake_analysis"
        assert message.allow_final_answer is False


def test_turn_sends_the_recognised_problem_to_the_model(
    api: TestClient, student_headers: Callable[..., dict[str, str]], scripted_llm: ScriptedLLM
) -> None:
    """学生说"我不会"不是题目：题面必须由识别结果承担，
    否则模型根本不知道要讲哪道题，更谈不上"先指出最早错在哪一步"。"""
    _, confirmed = take_to_guiding(api, student_headers())

    api.post(
        f"{BASE}/{confirmed['id']}/turns",
        json={"message": "我不知道从哪开始"},
        headers=student_headers(),
    )

    generation = [
        message
        for message, _ in scripted_llm.calls
        if "判定器" not in message and "评估器" not in message
    ]
    assert len(generation) == 1
    sent = generation[0]
    assert "3x + 5 = 20，求 x" in sent
    assert "3x = 20 + 5" in sent
    assert "移项错误" in sent
    # 学生这一条原样在后面，没有被题面顶掉
    assert "我不知道从哪开始" in sent


def test_turn_followup_advances_the_hint_level(
    api: TestClient, student_headers: Callable[..., dict[str, str]], repository: Any
) -> None:
    """第二轮起由状态机推进提示等级——同一套状态机，没有第二套。"""
    session_id, confirmed = take_to_guiding(api, student_headers())

    api.post(
        f"{BASE}/{confirmed['id']}/turns",
        json={"message": "我不知道从哪开始"},
        headers=student_headers(),
    )
    api.post(
        f"{BASE}/{confirmed['id']}/turns",
        json={"message": "还是没懂，能再提示一点吗"},
        headers=student_headers(),
    )

    messages = last_messages(repository, session_id)
    strategies = {m.teaching_strategy for m in messages}
    assert strategies == {"MISTAKE_ANALYSIS"}
    # 追问（评估为 STUCK）之后提示等级不再停留在第一档
    hint_levels = [m.hint_level for m in messages if m.role == "assistant"]
    assert hint_levels[-1] is not None and hint_levels[-1] > 1


def test_asking_for_the_answer_does_not_unlock_it(
    api: TestClient, student_headers: Callable[..., dict[str, str]], repository: Any
) -> None:
    """spec："不因为识别到了正确答案就绕过答案权限"。
    第一次索要答案必须仍然拿不到（failed_attempts 没到门槛）。"""
    session_id, confirmed = take_to_guiding(api, student_headers())

    response = api.post(
        f"{BASE}/{confirmed['id']}/turns",
        json={"message": "直接告诉我答案"},
        headers=student_headers(),
    )

    assert response.status_code == 200
    messages = last_messages(repository, session_id)
    assert messages[-1].allow_final_answer is False
    assert messages[-1].teaching_strategy == "MISTAKE_ANALYSIS"


def test_unknown_workflow_turn_is_404(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    response = api.post(
        f"{BASE}/mis-nope/turns", json={"message": "我不知道"}, headers=student_headers()
    )

    assert response.status_code == 404


# --------------------------------------------------------------------- 放弃与完成


def test_abandon_moves_to_terminal_and_deletes_the_image(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)
    upload_image(api, student_headers(), workflow["id"])

    response = api.post(f"{BASE}/{workflow['id']}/abandon", headers=student_headers())

    assert response.status_code == 200
    assert response.json()["stage"] == "ABANDONED"
    assert response.json().get("image") is None


def test_abandon_is_idempotent(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)

    first = api.post(f"{BASE}/{workflow['id']}/abandon", headers=student_headers())
    second = api.post(f"{BASE}/{workflow['id']}/abandon", headers=student_headers())

    assert first.status_code == 200 and second.status_code == 200
    assert second.json()["stage"] == "ABANDONED"


def test_solve_requires_the_guiding_stage(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)

    response = api.post(f"{BASE}/{workflow['id']}/solve", headers=student_headers())

    assert response.status_code == 409


def test_solve_marks_the_analysis_done(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    _, confirmed = take_to_guiding(api, student_headers())

    response = api.post(f"{BASE}/{confirmed['id']}/solve", headers=student_headers())

    assert response.status_code == 200
    assert response.json()["stage"] == "SOLVED"


# --------------------------------------------------------------------- 通用契约


def test_error_envelope_and_request_id_are_consistent(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    response = api.get(f"{BASE}/mis-nope", headers=student_headers())

    assert response.status_code == 404
    body = response.json()
    assert set(body) == {"error"}
    error = body["error"]
    assert set(error) == {"code", "message", "details", "request_id"}
    assert response.headers.get("X-Request-ID") == error["request_id"]
    assert error["request_id"]


def test_images_never_leak_into_any_response(
    api: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    """上传 → 识别 → 确认的全链路响应里都不该出现服务端文件名。"""
    session_id = create_session(api, student_headers())
    workflow = start_workflow(api, student_headers(), session_id)
    upload_image(api, student_headers(), workflow["id"])
    api.post(f"{BASE}/{workflow['id']}/confirm", json={}, headers=student_headers())

    for path in (
        f"{BASE}/{workflow['id']}",
        f"{BASE}/{workflow['id']}/abandon",
    ):
        response = api.post(path, headers=student_headers()) if path.endswith("abandon") else api.get(
            path, headers=student_headers()
        )
        assert "image_name" not in response.text
