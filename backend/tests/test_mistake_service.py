"""错题工作流服务的测试（V0.6.7）。

这里跑的是**完整闭环**，但全程 Mock：临时数据库 + 临时图片目录 + 假提取器。
对应 spec 的"状态迁移全部可用 Mock 测试"与"覆盖非法文件、损坏图片、空识别结果、
非法 JSON、低置信度、多题选择、用户修正和确认后进入教学流程"。

服务层不认识 FastAPI、不发 HTTP、不调真模型，所以这一层是"流程正确性"的
主战场——接口层只负责把它翻译成 HTTP。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.db.repository import Repository
from app.llm.base import LLMImage
from app.llm.errors import LLMUnavailableError
from app.mistake.errors import (
    InvalidQuestionSelectionError,
    MistakeStageError,
    MistakeWorkflowNotFoundError,
)
from app.mistake.service import (
    NO_QUESTION_NOTICE,
    SOURCE_MANUAL_CORRECTION,
    MistakeWorkflowService,
    build_mistake_workflow_service,
    _extraction_from_json,
)
from app.mistake.states import MistakeStage
from app.vision.errors import (
    CorruptedImageError,
    InvalidExtractionError,
    ImageTypeNotAllowedError,
)
from app.vision.extractor import VisionExtractor
from app.vision.images import ImageStore
from app.vision.models import build_extracted_question, build_extraction_result
from tests.image_bytes import make_jpeg, make_png, truncate


class FakeExtractor(VisionExtractor):
    """按脚本行事的假提取器：返回预设结果，或抛预设异常。"""

    name = "fake_vision"

    def __init__(
        self,
        result=None,  # type: ignore[no-untyped-def]
        error: BaseException | None = None,
    ) -> None:
        self._result = result
        self._error = error
        self.seen: list[LLMImage] = []

    async def extract(self, image: LLMImage, *, hint: str = ""):  # type: ignore[no-untyped-def]
        self.seen.append(image)
        if self._error is not None:
            raise self._error
        return self._result


def extraction(*questions: dict) -> object:  # type: ignore[type-arg]
    """按 dict 造一份合法识别结果（走真正的契约构造，不绕开校验）。"""
    return build_extraction_result(
        [
            build_extracted_question(
                question_text=item.get("question_text", "1+1=?"),
                student_steps=item.get("student_steps", []),
                student_answer=item.get("student_answer", ""),
                teacher_marks=item.get("teacher_marks", []),
                suspected_error_step=item.get("suspected_error_step", ""),
                error_type=item.get("error_type", ""),
                confidence=item.get("confidence", 0.9),
            )
            for item in (questions or ({"question_text": "1+1=?"},))
        ]
    )


# --------------------------------------------------------------------- 夹具


@pytest.fixture()
def repository(tmp_path: Path) -> Repository:
    repo = Repository(tmp_path / "mistake.db")
    repo.ensure_ready()
    return repo


@pytest.fixture()
def session(repository: Repository):  # type: ignore[no-untyped-def]
    return repository.create_session(student_id="stu-mistake", subject="math")


@pytest.fixture()
def store(tmp_path: Path) -> ImageStore:
    return ImageStore(tmp_path / "images")


@pytest.fixture()
def service(repository: Repository, store: ImageStore) -> MistakeWorkflowService:
    return build_mistake_workflow_service(repository, store, FakeExtractor(extraction()))


def make_service(
    repository: Repository,
    store: ImageStore,
    extractor: VisionExtractor,
    *,
    threshold: float = 0.6,
) -> MistakeWorkflowService:
    return build_mistake_workflow_service(
        repository, store, extractor, low_confidence_threshold=threshold
    )


# --------------------------------------------------------------------- 开始


def test_start_creates_an_awaiting_image_workflow(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)

    assert workflow.session_id == session.id
    assert workflow.stage is MistakeStage.AWAITING_IMAGE
    assert workflow.confirmed is False
    assert workflow.id.startswith("mis")


def test_start_abandons_previous_unfinished_workflows(
    service: MistakeWorkflowService, repository: Repository, session
) -> None:  # type: ignore[no-untyped-def]
    """一个 Session 同时只应有一次进行中的分析，否则"当前这道错题"没有确定含义。"""
    first = service.start(session.id)
    asyncio.run(service.submit_image(first.id, data=make_png()))

    second = service.start(session.id)

    assert service.load(first.id).stage is MistakeStage.ABANDONED
    assert service.load(second.id).stage is MistakeStage.AWAITING_IMAGE


def test_start_does_not_touch_terminal_workflows(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    first = service.start(session.id)
    service.abandon(first.id)

    service.start(session.id)

    assert service.load(first.id).stage is MistakeStage.ABANDONED


def test_load_missing_workflow_is_a_404(service: MistakeWorkflowService) -> None:
    with pytest.raises(MistakeWorkflowNotFoundError) as excinfo:
        service.load("mis-does-not-exist")

    assert excinfo.value.status_code == 404


def test_load_optional_returns_none(service: MistakeWorkflowService) -> None:
    assert service.load_optional("mis-nope") is None


# --------------------------------------------------------------------- 上传与识别


def test_submit_image_moves_to_awaiting_confirmation(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)

    updated = asyncio.run(service.submit_image(workflow.id, data=make_png()))

    assert updated.stage is MistakeStage.AWAITING_CONFIRMATION
    assert updated.extraction is not None
    assert len(updated.extraction.questions) == 1
    assert updated.last_error is None
    # 还是要等学生确认，不能自己往下走
    assert updated.confirmed is False


def test_submit_image_persists_the_extraction(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    """识别结果要落库：刷新页面后能恢复出"刚才识别到了什么"。"""
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))

    reloaded = service.load(workflow.id)

    assert reloaded.extraction is not None
    assert reloaded.extraction.questions[0].question_text == "1+1=?"


def test_submit_image_hands_the_real_bytes_to_the_extractor(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """传给多模态模型的必须是**这张图本身**（base64 解出来等于原始字节）。"""
    extractor = FakeExtractor(extraction())
    service = make_service(repository, store, extractor)
    workflow = service.start(session.id)
    data = make_png(width=12, height=9)

    asyncio.run(service.submit_image(workflow.id, data=data, filename="q.png"))

    import base64

    assert len(extractor.seen) == 1
    image = extractor.seen[0]
    assert image.mime_type == "image/png"
    assert base64.b64decode(image.data_base64) == data


def test_submit_image_keeps_the_uploaded_file_while_waiting_for_confirmation(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    service = make_service(repository, store, FakeExtractor(extraction()))
    workflow = service.start(session.id)

    updated = asyncio.run(service.submit_image(workflow.id, data=make_png()))

    assert updated.image_name is not None
    assert (store.root / updated.image_name).is_file()


def test_submit_image_rejects_illegal_file_without_touching_state(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """学生给错文件是输入问题，不该把"等待确认"打回"等待上传"。"""
    service = make_service(repository, store, FakeExtractor(extraction()))
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))
    before = service.load(workflow.id)

    with pytest.raises(ImageTypeNotAllowedError):
        asyncio.run(
            service.submit_image(workflow.id, data=b"not an image", filename="q.png")
        )

    after = service.load(workflow.id)
    assert after.stage is MistakeStage.AWAITING_CONFIRMATION
    assert after.updated_at == before.updated_at
    assert after.extraction is not None


def test_submit_image_rejects_corrupted_file(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    service = make_service(repository, store, FakeExtractor(extraction()))
    workflow = service.start(session.id)

    with pytest.raises(CorruptedImageError):
        asyncio.run(
            service.submit_image(workflow.id, data=truncate(make_png()), filename="q.png")
        )

    assert service.load(workflow.id).stage is MistakeStage.AWAITING_IMAGE


def test_illegal_file_is_not_written_to_disk(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    service = make_service(repository, store, FakeExtractor(extraction()))
    workflow = service.start(session.id)

    with pytest.raises(ImageTypeNotAllowedError):
        asyncio.run(service.submit_image(workflow.id, data=b"xxxx", filename="q.png"))

    assert not store.root.exists() or list(store.root.iterdir()) == []


def test_upstream_failure_returns_to_awaiting_image_with_a_reason(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """识别失败若不退回，界面会永远停在"正在识别"，学生只能刷新页面。"""
    service = make_service(
        repository, store, FakeExtractor(error=LLMUnavailableError("模型没起来"))
    )
    workflow = service.start(session.id)

    with pytest.raises(LLMUnavailableError):
        asyncio.run(service.submit_image(workflow.id, data=make_png()))

    reloaded = service.load(workflow.id)
    assert reloaded.stage is MistakeStage.AWAITING_IMAGE
    assert reloaded.last_error == "模型没起来"
    assert reloaded.image_name is None


def test_upstream_failure_deletes_the_useless_image(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """已经识别不成的图留在磁盘上只是占地方。"""
    service = make_service(
        repository, store, FakeExtractor(error=LLMUnavailableError("坏了"))
    )
    workflow = service.start(session.id)

    with pytest.raises(LLMUnavailableError):
        asyncio.run(service.submit_image(workflow.id, data=make_png()))

    assert list(store.root.glob("*.png")) == []


def test_invalid_extraction_structure_returns_to_awaiting_image(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """模型给了约定外的结构 = 内部契约被破坏，明确报错并允许重试。"""
    service = make_service(
        repository, store, FakeExtractor(error=InvalidExtractionError("结构不对"))
    )
    workflow = service.start(session.id)

    with pytest.raises(InvalidExtractionError):
        asyncio.run(service.submit_image(workflow.id, data=make_png()))

    assert service.load(workflow.id).stage is MistakeStage.AWAITING_IMAGE


def test_no_question_found_is_a_result_not_a_failure(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """图里没题、拍糊了、拍的不是作业——都是诚实的观察，要 200 + 明确提示。"""
    service = make_service(
        repository, store, FakeExtractor(build_extraction_result([]))
    )
    workflow = service.start(session.id)

    updated = asyncio.run(service.submit_image(workflow.id, data=make_png()))

    assert updated.stage is MistakeStage.AWAITING_IMAGE
    assert updated.last_error == NO_QUESTION_NOTICE
    assert updated.extraction is None
    assert updated.image_name is None
    assert list(store.root.glob("*.png")) == []


def test_low_confidence_indexes_reach_the_caller(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """低置信度要能传到 UI，学生才知道该核对哪一道。"""
    result = extraction(
        {"question_text": "清楚的题", "confidence": 0.95},
        {"question_text": "糊掉的题", "confidence": 0.2},
    )
    service = make_service(repository, store, FakeExtractor(result), threshold=0.6)
    workflow = service.start(session.id)

    updated = asyncio.run(service.submit_image(workflow.id, data=make_png()))

    assert updated.extraction is not None
    assert updated.extraction.low_confidence_indexes == (1,)


def test_swapping_the_image_while_awaiting_confirmation_is_allowed(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """学生觉得识别得不对，可以直接换一张重来，不必先放弃这次分析。"""
    service = make_service(repository, store, FakeExtractor(extraction()))
    workflow = service.start(session.id)
    first = asyncio.run(service.submit_image(workflow.id, data=make_png()))
    first_name = first.image_name

    second = asyncio.run(service.submit_image(workflow.id, data=make_jpeg()))

    assert second.stage is MistakeStage.AWAITING_CONFIRMATION
    assert second.image_name != first_name
    # 旧图不留（一个工作流最多一张图）
    assert first_name is not None
    assert not (store.root / first_name).exists()


def test_submit_image_on_terminal_workflow_is_a_409(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)
    service.abandon(workflow.id)

    with pytest.raises(MistakeStageError) as excinfo:
        asyncio.run(service.submit_image(workflow.id, data=make_png()))

    assert excinfo.value.status_code == 409


def test_submit_image_while_extracting_is_refused(
    service: MistakeWorkflowService, repository: Repository, session
) -> None:  # type: ignore[no-untyped-def]
    """正在识别上一张时不该接收新图——否则两张图的结果会互相覆盖。"""
    workflow = service.start(session.id)
    repository.write_mistake_workflow(
        workflow.id,
        _write(stage=MistakeStage.EXTRACTING.value),
    )

    with pytest.raises(MistakeStageError):
        asyncio.run(service.submit_image(workflow.id, data=make_png()))


def _write(**overrides: object):  # type: ignore[no-untyped-def]
    from app.db.repository import MistakeWorkflowWrite

    payload: dict[str, object] = {
        "stage": MistakeStage.AWAITING_IMAGE.value,
        "image_name": None,
        "image_mime_type": None,
        "image_byte_size": None,
        "image_width": None,
        "image_height": None,
        "extraction_json": None,
        "selected_index": None,
        "confirmed": False,
        "last_error": None,
    }
    payload.update(overrides)
    return MistakeWorkflowWrite(**payload)  # type: ignore[arg-type]


# --------------------------------------------------------------------- 确认


def test_confirm_single_question_needs_no_index(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))

    confirmed = service.confirm(workflow.id)

    assert confirmed.stage is MistakeStage.GUIDING
    assert confirmed.selected_index == 0
    assert confirmed.confirmed is True
    assert confirmed.selected_question is not None


def test_confirm_deletes_the_image(
    service: MistakeWorkflowService, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """引导是纯文本对话，不需要原图——最小生命周期的落点就在这里。"""
    workflow = service.start(session.id)
    uploaded = asyncio.run(service.submit_image(workflow.id, data=make_png()))
    assert uploaded.image_name is not None

    confirmed = service.confirm(workflow.id)

    assert not (store.root / uploaded.image_name).exists()
    # 文件没了，工作流上也不该再留着"有图"的痕迹
    assert confirmed.image_name is None
    assert confirmed.image_info is None
    assert confirmed.to_dict()["image"] is None


def test_confirm_clears_the_image_in_the_database(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    """刷新页面后读到的必须是"没有图"，而不是一个指不到文件的文件名。"""
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))
    service.confirm(workflow.id)

    reloaded = service.load(workflow.id)

    assert reloaded.image_name is None
    assert reloaded.image_info is None


def test_confirm_multi_question_without_index_is_refused(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    """系统不替学生挑题，更不会把整页题连着讲。"""
    result = extraction(
        {"question_text": "第一题"}, {"question_text": "第二题"}
    )
    service = make_service(repository, store, FakeExtractor(result))
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))

    with pytest.raises(InvalidQuestionSelectionError) as excinfo:
        service.confirm(workflow.id)

    assert excinfo.value.status_code == 422
    assert excinfo.value.details["questions"] == 2
    assert service.load(workflow.id).stage is MistakeStage.AWAITING_CONFIRMATION


def test_confirm_multi_question_with_index_selects_only_one(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    result = extraction(
        {"question_text": "第一题"}, {"question_text": "第二题"}
    )
    service = make_service(repository, store, FakeExtractor(result))
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))

    confirmed = service.confirm(workflow.id, selected_index=1)

    assert confirmed.selected_index == 1
    assert confirmed.selected_question is not None
    assert confirmed.selected_question.question_text == "第二题"


def test_confirm_with_out_of_range_index_is_refused(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    result = extraction({"question_text": "第一题"}, {"question_text": "第二题"})
    service = make_service(repository, store, FakeExtractor(result))
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))

    with pytest.raises(InvalidQuestionSelectionError):
        service.confirm(workflow.id, selected_index=5)


def test_confirm_rejects_bool_index(
    repository: Repository, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    result = extraction({"question_text": "第一题"}, {"question_text": "第二题"})
    service = make_service(repository, store, FakeExtractor(result))
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))

    with pytest.raises(InvalidQuestionSelectionError):
        service.confirm(workflow.id, selected_index=True)  # type: ignore[arg-type]


def test_confirm_with_manual_correction_replaces_the_result(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    """学生改的是内容，不是"打补丁"：整体替换，来源记为人工修正。"""
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))

    confirmed = service.confirm(
        workflow.id,
        questions=[
            {
                "question_text": "学生改过的题干",
                "student_steps": ["学生写的第一步"],
                "suspected_error_step": "学生指出的错步",
                "error_type": "计算错误",
                "confidence": 0.5,
            }
        ],
    )

    assert confirmed.extraction is not None
    assert confirmed.extraction.source == SOURCE_MANUAL_CORRECTION
    assert confirmed.extraction.questions[0].question_text == "学生改过的题干"
    assert confirmed.extraction.questions[0].student_steps == ("学生写的第一步",)
    assert confirmed.selected_question is not None
    assert confirmed.selected_question.suspected_error_step == "学生指出的错步"


def test_confirm_correction_is_persisted(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))
    service.confirm(
        workflow.id, questions=[{"question_text": "改过的题干", "confidence": 0.3}]
    )

    reloaded = service.load(workflow.id)

    assert reloaded.extraction is not None
    assert reloaded.extraction.questions[0].question_text == "改过的题干"
    assert reloaded.extraction.source == SOURCE_MANUAL_CORRECTION


def test_confirm_correction_with_malformed_member_is_a_500(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    """输入来自我们自己的前端：字段对不上说明前后端契约脱节，
    不该把责任算到学生头上（学生看到的是"保存失败，请重试"）。"""
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))

    with pytest.raises(InvalidExtractionError) as excinfo:
        service.confirm(workflow.id, questions=[{"question_text": ""}])  # type: ignore[list-item]

    assert excinfo.value.status_code == 500
    assert service.load(workflow.id).stage is MistakeStage.AWAITING_CONFIRMATION


def test_confirm_requires_an_extraction(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)

    with pytest.raises(MistakeStageError) as excinfo:
        service.confirm(workflow.id)

    assert excinfo.value.status_code == 409


def test_confirm_twice_is_refused(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))
    service.confirm(workflow.id)

    with pytest.raises(MistakeStageError):
        service.confirm(workflow.id)


def test_confirm_correction_cannot_escape_the_question_limit(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))

    from app.vision.models import MAX_QUESTIONS

    confirmed = service.confirm(
        workflow.id,
        selected_index=0,
        questions=[
            {"question_text": f"第{i}题", "confidence": 0.9}
            for i in range(MAX_QUESTIONS + 5)
        ],
    )

    assert confirmed.extraction is not None
    assert len(confirmed.extraction.questions) == MAX_QUESTIONS


# --------------------------------------------------------------------- 放弃 / 完成


def test_abandon_from_awaiting_confirmation(
    service: MistakeWorkflowService, store: ImageStore, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)
    uploaded = asyncio.run(service.submit_image(workflow.id, data=make_png()))

    abandoned = service.abandon(workflow.id)

    assert abandoned.stage is MistakeStage.ABANDONED
    assert abandoned.is_terminal is True
    assert uploaded.image_name is not None
    assert not (store.root / uploaded.image_name).exists()


def test_abandon_is_idempotent(service: MistakeWorkflowService, session) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)
    service.abandon(workflow.id)

    again = service.abandon(workflow.id)

    assert again.stage is MistakeStage.ABANDONED


def test_solve_marks_a_guiding_workflow_done(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))
    service.confirm(workflow.id)

    solved = service.solve(workflow.id)

    assert solved.stage is MistakeStage.SOLVED
    assert solved.is_terminal is True


def test_solve_before_confirming_is_refused(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)

    with pytest.raises(MistakeStageError) as excinfo:
        service.solve(workflow.id)

    assert excinfo.value.status_code == 409


def test_solved_workflow_cannot_be_reopened(
    service: MistakeWorkflowService, session
) -> None:  # type: ignore[no-untyped-def]
    """终态没有出口：想再来一道是**新的一次分析**，不是把旧的叫醒。"""
    workflow = service.start(session.id)
    asyncio.run(service.submit_image(workflow.id, data=make_png()))
    service.confirm(workflow.id)
    service.solve(workflow.id)

    with pytest.raises(MistakeStageError):
        service.confirm(workflow.id)
    with pytest.raises(MistakeStageError):
        asyncio.run(service.submit_image(workflow.id, data=make_png()))
    assert service.abandon(workflow.id).stage is MistakeStage.SOLVED


# --------------------------------------------------------------------- 落库健壮性


def test_stored_extraction_survives_a_round_trip() -> None:
    result = extraction(
        {
            "question_text": "3x + 5 = 20",
            "student_steps": ["3x = 20 + 5", "3x = 25"],
            "student_answer": "x = 8.3",
            "teacher_marks": ["第一个等号打叉"],
            "suspected_error_step": "3x = 20 + 5",
            "error_type": "移项错误",
            "confidence": 0.42,
        }
    )

    restored = _extraction_from_json(json.dumps(result.to_dict(), ensure_ascii=False))

    assert restored is not None
    assert restored.to_dict() == result.to_dict()


@pytest.mark.parametrize("raw", [None, "", "  ", "not json", "[1,2,3]", '{"questions":"x"}'])
def test_unreadable_stored_extraction_degrades_to_none(raw: object) -> None:
    """库里的数据可能来自更早的版本或被人手工改过，读回来照样要过校验。"""
    assert _extraction_from_json(raw) is None  # type: ignore[arg-type]


def test_stored_extraction_with_bad_confidence_is_dropped() -> None:
    assert _extraction_from_json('{"questions":[{"question_text":"1+1","confidence":true}]}') is None


def test_stored_extraction_keeps_all_or_nothing() -> None:
    """只丢坏的那一道是**危险**的：`selected_index` 记的是下标，
    少一道就会让"讲这道题"变成"讲另一道题"，学生看不出来。"""
    restored = _extraction_from_json(
        '{"questions":[{"question_text":"1+1","confidence":0.9}, "坏数据"]}'
    )

    assert restored is None


def test_stored_extraction_can_be_dropped_wholesale_for_one_bad_question() -> None:
    restored = _extraction_from_json(
        '{"questions":[{"question_text":"1+1","confidence":0.9},'
        ' {"question_text":"2+2","confidence":"高"}]}'
    )

    assert restored is None


def test_extraction_source_comes_from_the_stored_payload() -> None:
    restored = _extraction_from_json(
        '{"questions":[],"source":"manual_correction"}'
    )

    assert restored is not None
    assert restored.source == SOURCE_MANUAL_CORRECTION


def test_loading_a_workflow_with_a_corrupt_row_does_not_crash(
    service: MistakeWorkflowService, repository: Repository, session
) -> None:  # type: ignore[no-untyped-def]
    """一行坏数据不该把这次分析永久锁死：学生刷新多少次都是 500，
    而他其实只需要重新传一张图。"""
    workflow = service.start(session.id)
    repository.write_mistake_workflow(
        workflow.id,
        _write(
            stage=MistakeStage.AWAITING_CONFIRMATION.value,
            extraction_json="{这不是 JSON",
        ),
    )

    reloaded = service.load(workflow.id)

    assert reloaded.stage is MistakeStage.AWAITING_CONFIRMATION
    assert reloaded.extraction is None


def test_corrupt_row_with_terminal_stage_is_still_recognised(
    service: MistakeWorkflowService, repository: Repository, session
) -> None:  # type: ignore[no-untyped-def]
    workflow = service.start(session.id)
    repository.write_mistake_workflow(
        workflow.id,
        _write(stage=MistakeStage.ABANDONED.value, extraction_json="not json"),
    )

    reloaded = service.load(workflow.id)

    assert reloaded.is_terminal is True


# --------------------------------------------------------------------- 装配


def test_builder_returns_the_service(
    repository: Repository, store: ImageStore
) -> None:
    service = build_mistake_workflow_service(repository, store, FakeExtractor(extraction()))

    assert isinstance(service, MistakeWorkflowService)
    assert service.extractor_name == "fake_vision"
