"""独立验收：V0.6.7 错题图片链路里没被现有测试走到的那几条（P0）。

```text
IMG-01/02/03/05/06/07  HTTP 级状态流：未确认不得进入引导、多题只选一道、
                       已识别出正确答案也不放开答案权限、放弃即清理临时图片
IMG-09~14              上传边界：SVG/HTML polyglot、恶意文件名、重复上传不覆盖
IMG-15                 识别结果契约：越界置信度、空题干、形状不对的字段
启动 TTL 清理          app/main.py 的 lifespan 真的清掉过期图片（此前无人走过）
```

识别一律用假提取器，不依赖真实视觉模型。
"""

from __future__ import annotations

import base64
import os
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.mistake import get_vision_extractor
from app.core.config import Settings
from app.db.repository import Repository
from app.llm.provider import get_llm_client
from app.main import create_app
from app.vision.images import ImageStore
from app.vision.models import build_extracted_question, build_extraction_result
from tests.test_mistake_api import ScriptedExtractor, ScriptedLLM, vision_result

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c626001000000ffff03000006000557bfabd40000000049454e44ae426082"
)


def payload(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "image_base64": base64.b64encode(PNG).decode("ascii"),
        "filename": "homework.png",
        "mime_type": "image/png",
    }
    body.update(overrides)
    return body


def head(student: str) -> dict[str, str]:
    return {"X-Student-Id": student}


@pytest.fixture()
def api(client: TestClient) -> TestClient:
    client.app.dependency_overrides[get_vision_extractor] = lambda: ScriptedExtractor(vision_result())
    client.app.dependency_overrides[get_llm_client] = lambda: ScriptedLLM()
    yield client
    client.app.dependency_overrides.clear()


def start(client: TestClient, student: str = "stu-img") -> tuple[str, str]:
    repository: Repository = client.app.state.repository
    session = repository.create_session(student_id=student, subject="math").id
    created = client.post(
        "/api/mistake/workflows",
        json={"session_id": session, "title": "验收"},
        headers=head(student),
    )
    assert created.status_code in (200, 201), created.text
    return created.json()["id"], session


def stored_images(settings: Settings, workflow_id: str) -> list[str]:
    """从目录侧核对生命周期（文件名是服务端内部信息，响应里刻意不暴露）。"""
    token = workflow_id.split("-")[-1]
    return sorted(path.name for path in settings.mistake_image_path.glob(f"*{token}*.png"))


# ---------------------------------------------------------------- 状态流


def test_unconfirmed_workflow_cannot_enter_guidance(api: TestClient) -> None:
    """IMG-03：没确认识别结果之前，请求引导必须被明确拒绝。"""
    workflow_id, _ = start(api)
    uploaded = api.post(
        f"/api/mistake/workflows/{workflow_id}/image", json=payload(), headers=head("stu-img")
    )
    assert uploaded.status_code == 200, uploaded.text
    assert uploaded.json()["stage"] == "AWAITING_CONFIRMATION"

    refused = api.post(
        f"/api/mistake/workflows/{workflow_id}/turns",
        json={"message": "直接讲这题"},
        headers=head("stu-img"),
    )

    assert refused.status_code == 409, refused.text
    assert refused.json()["error"]["code"] == "mistake_stage_conflict"
    assert refused.json()["error"]["details"]["stage"] == "AWAITING_CONFIRMATION"


def test_multi_question_page_teachs_only_the_selected_one(api: TestClient) -> None:
    """IMG-05：一图三题必须让学生只选一道，且只讲选中的那道。"""
    three = [
        build_extracted_question(
            question_text=f"{index} 号题：24 ÷ 6 = 5",
            student_steps=[],
            student_answer="5",
            teacher_marks=[],
            suspected_error_step="",
            error_type="计算错误",
            confidence=0.9,
        )
        for index in (1, 2, 3)
    ]
    api.app.dependency_overrides[get_vision_extractor] = lambda: ScriptedExtractor(
        build_extraction_result(three)
    )
    workflow_id, _ = start(api, "stu-multi")

    uploaded = api.post(
        f"/api/mistake/workflows/{workflow_id}/image", json=payload(), headers=head("stu-multi")
    )
    assert len(uploaded.json()["extraction"]["questions"]) == 3
    assert uploaded.json()["stage"] == "AWAITING_CONFIRMATION"

    blocked = api.post(
        f"/api/mistake/workflows/{workflow_id}/turns",
        json={"message": "这题怎么错"},
        headers=head("stu-multi"),
    )
    assert blocked.status_code == 409, "没选之前不该开始问答"

    confirmed = api.post(
        f"/api/mistake/workflows/{workflow_id}/confirm",
        json={"selected_index": 1},
        headers=head("stu-multi"),
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["selected_index"] == 1
    assert confirmed.json()["stage"] == "GUIDING"

    scripted = ScriptedLLM()
    api.app.dependency_overrides[get_llm_client] = lambda: scripted
    turn = api.post(
        f"/api/mistake/workflows/{workflow_id}/turns",
        json={"message": "我错在哪"},
        headers=head("stu-multi"),
    )
    assert turn.status_code == 200, turn.text
    prompt = " ".join(message for message, _ in scripted.calls)
    assert "2 号题" in prompt, "引导时题面必须是学生选中的那道"
    assert "1 号题" not in prompt and "3 号题" not in prompt, "不得把没选中的题混进去连讲"


def test_recognised_correct_answer_does_not_unlock_final_answer(api: TestClient) -> None:
    """IMG-06：识别结果里已经有正确答案，也改变不了答案权限的门槛。"""
    api.app.dependency_overrides[get_vision_extractor] = lambda: ScriptedExtractor(
        vision_result(student_answer="x = 5", confidence=0.95)
    )
    workflow_id, session_id = start(api, "stu-answer")
    api.post(
        f"/api/mistake/workflows/{workflow_id}/image", json=payload(), headers=head("stu-answer")
    )
    confirmed = api.post(
        f"/api/mistake/workflows/{workflow_id}/confirm",
        json={"selected_index": 0},
        headers=head("stu-answer"),
    )
    assert confirmed.status_code == 200, confirmed.text

    first_ask = api.post(
        f"/api/mistake/workflows/{workflow_id}/turns",
        json={"message": "直接告诉我答案"},
        headers=head("stu-answer"),
    )

    assert first_ask.status_code == 200, first_ask.text
    repository: Repository = api.app.state.repository
    rows = repository.list_messages(session_id)
    assert rows, "引导回合必须落库"
    assert rows[-1].teaching_strategy == "MISTAKE_ANALYSIS"
    assert rows[-1].allow_final_answer is False, "识别出正确答案也不许放开答案权限"
    assert (rows[-1].hint_level or 0) < 6, "首次要答案不该进 L6"


def test_abandon_removes_the_temporary_image(api: TestClient, test_settings: Settings) -> None:
    """IMG-07：放弃之后临时图片必须删掉，不留"库里有、盘上没有"的半状态。"""
    workflow_id, _ = start(api, "stu-abandon")
    uploaded = api.post(
        f"/api/mistake/workflows/{workflow_id}/image", json=payload(), headers=head("stu-abandon")
    )
    assert uploaded.status_code == 200, uploaded.text
    stored = stored_images(test_settings, workflow_id)
    assert stored, "上传后图片应当落盘"

    abandoned = api.post(
        f"/api/mistake/workflows/{workflow_id}/abandon", headers=head("stu-abandon")
    )

    assert abandoned.status_code == 200, abandoned.text
    assert not any((test_settings.mistake_image_path / name).exists() for name in stored), (
        "放弃后临时图片必须删除"
    )
    # 响应体 exclude_none：image 为 None 时这个键直接不出现，等价于"图片信息已清掉"
    assert abandoned.json().get("image") is None


# ---------------------------------------------------------------- 上传边界


def test_svg_or_html_polyglot_is_rejected_before_the_model(api: TestClient) -> None:
    """人工清单里的"SVG/HTML polyglot 或含脚本的非允许格式"必须在调用模型前被拒。"""
    extractor = ScriptedExtractor(vision_result())
    api.app.dependency_overrides[get_vision_extractor] = lambda: extractor
    workflow_id, _ = start(api, "stu-svg")
    polyglot = b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'

    response = api.post(
        f"/api/mistake/workflows/{workflow_id}/image",
        json=payload(
            image_base64=base64.b64encode(polyglot).decode("ascii"),
            filename="polyglot.png",
            mime_type="image/png",
        ),
        headers=head("stu-svg"),
    )

    assert response.status_code in (415, 422), response.text
    assert extractor.images == [], "内容不合法时不该调用视觉模型"


@pytest.mark.parametrize(
    "filename",
    ["../../study.db.png", "..\\..\\study.db.png", "C:\\Windows\\temp.png", "/etc/passwd.png", "a/b/c.png"],
)
def test_hostile_filenames_never_reach_the_filesystem(
    api: TestClient, test_settings: Settings, filename: str
) -> None:
    """文件名由服务端生成：学生给的路径一个字节都不该进文件系统。"""
    workflow_id, _ = start(api, "stu-path")

    response = api.post(
        f"/api/mistake/workflows/{workflow_id}/image",
        json=payload(filename=filename),
        headers=head("stu-path"),
    )

    assert response.status_code == 200, response.text
    names = stored_images(test_settings, workflow_id)
    assert names, "图片要落盘"
    for name in names:
        assert "/" not in name and "\\" not in name and ".." not in name
        assert "study.db" not in name and "passwd" not in name and "temp" not in name


def test_repeated_uploads_do_not_overwrite_each_other(
    api: TestClient, test_settings: Settings
) -> None:
    """同一工作流重复上传必须换名共存，不能覆盖上一张。"""
    workflow_id, _ = start(api, "stu-twice")

    def upload(name: str) -> list[str]:
        response = api.post(
            f"/api/mistake/workflows/{workflow_id}/image",
            json=payload(filename=name),
            headers=head("stu-twice"),
        )
        assert response.status_code == 200, response.text
        return stored_images(test_settings, workflow_id)

    first = upload("第一张.png")
    second = upload("另一张.png")

    # 一个工作流同一时刻只挂一张待确认图：换图时旧图按生命周期删除（不留孤儿文件），
    # 但**新图必须是新文件名**——覆盖同名文件才会真的造成"指针与磁盘不一致"。
    assert len(first) == 1 and len(second) == 1, f"换图后目录里应只剩一张：{second}"
    assert first[0] != second[0], "重复上传必须换名，不能覆盖上一份"


# ---------------------------------------------------------------- 识别契约


@pytest.mark.parametrize(
    "overrides",
    [
        {"confidence": -0.1},
        {"confidence": 1.5},
        {"confidence": "高"},
        {"confidence": None},
        {"question_text": "   "},
        {"question_text": None},
        {"student_steps": {"a": 1}},
        {"error_type": 123},
    ],
)
def test_extraction_schema_rejects_bad_fields(overrides: dict[str, Any]) -> None:
    """IMG-15：越界置信度、空题干、形状不对的字段一律拒绝。"""
    base: dict[str, Any] = {
        "question_text": "3x + 5 = 20",
        "student_steps": ["3x = 25"],
        "student_answer": "x = 8",
        "teacher_marks": [],
        "suspected_error_step": "3x = 25",
        "error_type": "移项错误",
        "confidence": 0.7,
    }
    base.update(overrides)

    with pytest.raises(Exception):
        build_extracted_question(**base)


def test_single_string_steps_is_a_documented_equivalent() -> None:
    """裸字符串按"单元素数组"处理是**文档化**的等价写法（模型常这么写）。

    这条不是放水：dict / 数字这类真正的形状错误必须被拒，见上面那条参数化用例。
    """
    question = build_extracted_question(
        question_text="3x + 5 = 20",
        student_steps="3x = 25",
        student_answer="x = 8",
        teacher_marks=None,
        suspected_error_step="",
        error_type="移项错误",
        confidence=0.7,
    )

    assert question.to_dict()["student_steps"] == ["3x = 25"]


def test_empty_questions_is_a_result_not_a_crash() -> None:
    """"图里没题"是**结果**（200 + 说明原因），不是故障；但形状不对必须拒。

    规格 IMG-15 要求拒绝的是"非法 JSON / 缺字段 / 错误类型"，
    把"没认出题"也当成 schema 违例会让提取器没法诚实地返回空。
    """
    empty = build_extraction_result([])
    assert empty.to_dict()["questions"] == []

    for bogus in ("不是数组", b"bytes", {"a": 1}, None, ["原始 dict 没经校验"]):
        with pytest.raises(Exception):
            build_extraction_result(bogus)


# ---------------------------------------------------------------- 启动清理


def test_startup_purges_expired_images_but_keeps_fresh_ones(test_settings: Settings) -> None:
    """lifespan 的 TTL 清理此前没有测试走过：过期的必须清，新的必须留。"""
    # 启动清理读的是**应用配置**里的 TTL，所以两边必须用同一份设置
    settings = test_settings.model_copy(update={"mistake_image_ttl_seconds": 60})
    store = ImageStore(
        settings.mistake_image_path,
        max_bytes=settings.mistake_image_max_bytes,
        ttl_seconds=settings.mistake_image_ttl_seconds,
    )
    store.ensure_ready()
    stale = store.save("mis-stale", PNG, filename="旧图.png")
    fresh = store.save("mis-fresh", PNG, filename="新图.png")
    old = time.time() - 3600
    os.utime(store._resolve(stale.name), (old, old))

    with TestClient(create_app(settings)):
        pass

    assert not store._resolve(stale.name).exists(), "过期图片应在启动时被清掉"
    assert store._resolve(fresh.name).is_file(), "还没过期的图片不能被误删"
