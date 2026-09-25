"""家长后台接口与"不重复统计"的验收测试（V0.9）。

覆盖两件事：

1. **口径一致性（spec 验收项）**：把固定测试数据灌进真库，再走 HTTP 读
   `/api/profile/summary`，数字必须与人工计数逐项一致——和纯函数层用的
   是同一份期望值；
2. **不重复统计**：重复上报同一个回合 / 失败请求 / 空 Session 清理 /
   幂等回填，都不得把同一个学习行为算两遍。
"""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.db.repository import Repository
from app.profile import LearningEventRecorder
from app.profile.models import build_learning_event
from tests.learning_events import load_fixture

def seed_fixture(repository: Repository) -> None:
    """把固定测试数据灌进真库（走与线上相同的写入入口）。

    fixture 里的 `ses-a` 等只是**逻辑**会话名，入库时用真实生成的 id
    （Session id 由仓库统一生成，测试不绕过它）；个数与归属保持不变，
    所以统计口径不受影响。
    """
    data = load_fixture()
    student_id = data["student_id"]
    id_map: dict[str, str] = {}
    for fixture_session in data["sessions"]:
        created = repository.create_session(student_id=student_id, subject="")
        id_map[fixture_session] = created.id
    for payload in data["events"]:
        event = build_learning_event(
            student_id=student_id,
            **{
                **{k: v for k, v in payload.items() if k != "id"},
                "event_id": payload["id"],
                "session_id": id_map[payload["session_id"]],
            },
        )
        repository.record_learning_event(event)
    for payload in data["mistakes"]:
        repository.record_mistake(
            mistake_id=payload["id"],
            workflow_id=payload["workflow_id"],
            student_id=student_id,
            session_id=id_map[payload["session_id"]],
            subject=payload["subject"],
            knowledge_point=payload["knowledge_point"],
            error_type=payload["error_type"],
            question_text=payload["question_text"],
        )
        if payload["final_correct"] is not None:
            repository.finish_mistake(
                workflow_id=payload["workflow_id"],
                final_correct=bool(payload["final_correct"]),
                hint_level=payload["hint_level"],
            )

def read_summary(
    client: TestClient, student_id: str, admin_headers: dict[str, str]
) -> dict[str, Any]:
    """读画像概览。V1.0 起这是家长后台的数据，必须带家长令牌。"""
    response = client.get(
        "/api/profile/summary",
        headers={"X-Student-Id": student_id, **admin_headers},
    )
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------- 口径一致性

def test_summary_matches_hand_counted_fixture(
    client: TestClient, repository: Repository, admin_headers: dict[str, str]) -> None:
    """spec 验收项：数据库里手工计算的数必须与 Dashboard 完全一致。"""
    seed_fixture(repository)
    expected = load_fixture()["expected"]

    payload = read_summary(client, load_fixture()["student_id"], admin_headers)

    assert payload["today"]["study_seconds"] == expected["today"]["study_seconds"]
    assert payload["today"]["session_count"] == expected["today"]["session_count"]
    assert payload["today"]["question_count"] == expected["today"]["question_count"]

    overall = payload["overall"]
    assert overall["session_count"] == expected["overall"]["session_count"]
    assert overall["question_count"] == expected["overall"]["question_count"]
    assert overall["attempt_count"] == expected["overall"]["attempt_count"]
    assert {
        item["key"]: item["count"] for item in overall["subject_counts"]
    } == expected["overall"]["subject_counts"]
    assert {
        item["key"]: item["count"] for item in overall["hint_distribution"]
    } == expected["overall"]["hint_distribution"]
    assert (
        overall["independent_completion"]
        == expected["overall"]["independent_completion"]
    )
    assert payload["weak_knowledge_points"] == expected["weak_knowledge_points"]
    assert payload["repeated_errors"] == expected["repeated_errors"]

def test_summary_is_empty_but_valid_for_a_new_student(client: TestClient, admin_headers: dict[str, str]) -> None:
    payload = read_summary(client, "stu-brand-new", admin_headers)

    assert payload["today"]["study_seconds"] == 0
    assert payload["today"]["active_window"] is None
    assert payload["overall"]["question_count"] == 0
    assert payload["overall"]["independent_completion"]["rate"] is None
    assert payload["weak_knowledge_points"] == []
    assert payload["definitions"]  # 口径说明永远跟着数字一起返回


# ---------------------------------------------------------------- 不重复统计

def test_reporting_the_same_turn_twice_counts_once(client: TestClient, admin_headers: dict[str, str]) -> None:
    """重复上报同一个回合（重复的 done 事件）只算一次。"""
    repository: Repository = client.app.state.repository
    session = repository.create_session(student_id="stu-dup", subject="math")
    recorder = LearningEventRecorder(repository)

    for _ in range(3):
        recorder.record_turn(
            student_id="stu-dup",
            assistant_message_id=42,
            session_id=session.id,
            subject="math",
            question_type="problem_solving",
            hint_level=1,
            evaluation_success=False,
            duration_ms=60000,
        )

    payload = read_summary(client, "stu-dup", admin_headers)
    assert payload["overall"]["question_count"] == 1
    assert payload["overall"]["attempt_count"] == 1
    assert payload["today"]["study_seconds"] == 60

def test_failed_request_adds_nothing(client: TestClient, admin_headers: dict[str, str]) -> None:
    """模型失败（请求没成）不得留下任何统计。"""
    from app.llm.errors import LLMUnavailableError
    from app.llm.provider import get_llm_client
    from tests.test_llm_fallback import FakeEngine  # 复用现成的假引擎

    session = client.post(
        "/api/sessions", json={"subject": "math"}, headers={"X-Student-Id": "stu-fail"}
    ).json()
    fake = FakeEngine(
        provider="local", model="qwen", chat_error=LLMUnavailableError("挂了")
    )

    async def _override():  # type: ignore[no-untyped-def]
        try:
            yield fake
        finally:
            await fake.aclose()

    client.app.dependency_overrides[get_llm_client] = _override

    response = client.post(
        "/api/chat",
        json={"message": "这道作业题不会做", "session_id": session["id"]},
        headers={"X-Student-Id": "stu-fail"},
    )
    assert response.status_code == 503

    payload = read_summary(client, "stu-fail", admin_headers)
    assert payload["overall"]["question_count"] == 0
    assert payload["overall"]["event_count"] == 0

def test_purging_empty_sessions_does_not_change_the_numbers(
    client: TestClient, repository: Repository, admin_headers: dict[str, str]) -> None:
    """清掉 0 条消息的 Session（启动时的动作）不影响统计，也不会造成重复。

    注意口径：事件与会话是外键级联的，所以**只有**"有消息的会话"才会留下事件；
    0 条消息的会话本来就没有事件可丢——这正是"清理不会改变数字"的原因。
    """
    session = repository.create_session(student_id="stu-purge", subject="math")
    repository.append_turn(
        session_id=session.id,
        user_content="这道作业题不会做",
        assistant_content="先想一想常数项往哪边移。",
        provider="local",
    )
    recorder = LearningEventRecorder(repository)
    recorder.record_turn(
        student_id="stu-purge",
        assistant_message_id=1,
        session_id=session.id,
        subject="math",
        question_type="problem_solving",
        hint_level=1,
        duration_ms=60000,
    )
    before = read_summary(client, "stu-purge", admin_headers)

    repository.create_session(student_id="stu-purge", subject="")  # 空会话
    removed = repository.purge_empty_sessions()
    after = read_summary(client, "stu-purge", admin_headers)

    assert removed >= 1
    assert before["overall"] == after["overall"]
    assert before["today"] == after["today"]

def test_mistake_outcome_is_recorded_once(client: TestClient) -> None:
    """错题结果回填幂等：第二次调用不覆盖第一次判定。"""
    repository: Repository = client.app.state.repository
    recorder = LearningEventRecorder(repository)
    recorder.register_mistake(
        workflow_id="wf-dup",
        student_id="stu-dup2",
        subject="math",
        question_type="mistake_analysis",
        question_text="3x + 5 = 20",
        error_type="移项错误",
    )

    assert recorder._repository.finish_mistake(workflow_id="wf-dup", final_correct=True)  # noqa: SLF001
    assert not recorder._repository.finish_mistake(workflow_id="wf-dup", final_correct=False)  # noqa: SLF001

    mistakes = repository.list_mistakes(student_id="stu-dup2")
    assert len(mistakes) == 1
    assert mistakes[0].final_correct is True

def test_recorded_subject_falls_back_to_the_session_subject(
    client: TestClient, repository: Repository, admin_headers: dict[str, str]) -> None:
    """分类器没判出科目时，画像用**会话科目**兜底（否则知识点全是「未标注」）。

    "3x + 5 = 20 怎么做" 是规则命中（题型 = 解题），但规则没提到科目；
    学生开学习记录时选的 `math` 是确定信息——不回落只会让画像变糊。
    """
    from app.llm.provider import get_llm_client
    from tests.test_llm_fallback import FakeEngine

    fake = FakeEngine(provider="local", model="qwen", reply="先想一想常数项往哪边移。")

    async def _override():  # type: ignore[no-untyped-def]
        try:
            yield fake
        finally:
            await fake.aclose()

    client.app.dependency_overrides[get_llm_client] = _override
    headers = {"X-Student-Id": "stu-subject"}
    session_id = client.post(
        "/api/sessions", json={"subject": "math"}, headers=headers
    ).json()["id"]
    response = client.post(
        "/api/chat",
        json={"message": "3x + 5 = 20 怎么做", "session_id": session_id},
        headers=headers,
    )
    assert response.status_code == 200, response.text

    events = repository.list_learning_events(student_id="stu-subject")
    assert events, "回合落库后应当有学习事件"
    assert events[0].subject == "math"
    assert events[0].knowledge_point == "数学·解题方法"
    payload = read_summary(client, "stu-subject", admin_headers)
    assert payload["overall"]["subject_counts"][0]["label"] == "数学"

def test_follow_up_attempt_inherits_the_knowledge_point(
    client: TestClient, repository: Repository, admin_headers: dict[str, str]) -> None:
    """续问（不跑分类器 → 题型为 None）继承本会话最近的知识点。

    否则「这一轮仍在讲同一道题」的作答会掉进「未标注」，薄弱知识点就成了摆设。
    """
    session = repository.create_session(student_id="stu-follow", subject="math")
    recorder = LearningEventRecorder(repository)
    recorder.record_turn(
        student_id="stu-follow",
        assistant_message_id=1,
        session_id=session.id,
        subject="math",
        question_type="problem_solving",
        hint_level=1,
        duration_ms=1000,
    )
    recorder.record_turn(
        student_id="stu-follow",
        assistant_message_id=2,
        session_id=session.id,
        subject="math",
        question_type=None,  # 续问：题型未知
        hint_level=2,
        evaluation_success=False,
        duration_ms=1000,
    )

    events = repository.list_learning_events(student_id="stu-follow")
    assert [event.knowledge_point for event in events] == ["数学·解题方法"] * 3
    payload = read_summary(client, "stu-follow", admin_headers)
    assert payload["weak_knowledge_points"][0]["label"] == "数学·解题方法"
    assert payload["weak_knowledge_points"][0]["failures"] == 1

def test_recorder_never_speaks_up_when_the_write_fails(
    repository: Repository, monkeypatch: pytest.MonkeyPatch
) -> None:
    """画像写入失败只记日志：学生的对话不受影响（这是刻意的取舍）。"""

    def boom(event: Any) -> bool:  # type: ignore[no-untyped-def]
        raise RuntimeError("磁盘炸了")

    monkeypatch.setattr(repository, "record_learning_event", boom)
    recorder = LearningEventRecorder(repository)

    recorder.record_turn(
        student_id="stu-x",
        assistant_message_id=1,
        session_id=None,
        subject="math",
        question_type="problem_solving",
        hint_level=1,
    )  # 不抛异常即为通过

def test_unknown_knowledge_point_dimension_falls_back_to_unlabeled(
    client: TestClient, admin_headers: dict[str, str]) -> None:
    """未知科目/题型不编造知识点，明确进「未标注」桶。"""
    repository: Repository = client.app.state.repository
    recorder = LearningEventRecorder(repository)

    recorder.record_turn(
        student_id="stu-unlabeled",
        assistant_message_id=7,
        session_id=None,
        subject="未知科目",
        question_type="未知题型",
        hint_level=1,
        evaluation_success=False,
        duration_ms=1000,
    )

    payload = read_summary(client, "stu-unlabeled", admin_headers)
    assert payload["weak_knowledge_points"][0]["label"] == "未标注"
    # 科目缺失 → 「unlabeled」桶；科目"有值但没在词表里" → 原样成桶（不静默丢，
    # 也不假装它等于"未标注"）。两种都由确定性映射决定，没有猜测成分。
    assert payload["overall"]["subject_counts"][0]["key"] == "未知科目"
    assert payload["overall"]["subject_counts"][0]["label"] == "未知科目"


# ---------------------------------------------------------------- 次级查看

def test_sessions_and_messages_are_readable_for_parents(
    client: TestClient, admin_headers: dict[str, str]
) -> None:
    repository: Repository = client.app.state.repository
    session = repository.create_session(student_id="stu-parent", subject="math")
    repository.append_turn(
        session_id=session.id,
        user_content="3x + 5 = 20 怎么做",
        assistant_content="先想一想把常数项移到另一边。",
        provider="local",
    )

    listing = client.get(
        "/api/profile/sessions", headers={"X-Student-Id": "stu-parent", **admin_headers}
    )
    assert listing.status_code == 200
    items = listing.json()["sessions"]
    assert items and items[0]["message_count"] == 2

    messages = client.get(
        f"/api/profile/sessions/{session.id}/messages", headers=admin_headers
    )
    assert messages.status_code == 200
    body = messages.json()
    assert [m["role"] for m in body["messages"]] == ["user", "assistant"]
    assert body["messages"][1]["content"] == "先想一想把常数项移到另一边。"


def test_profile_data_is_not_readable_without_the_admin_token(
    client: TestClient,
) -> None:
    """V1.0 的核心一条：学生不能直接读家长后台的数据。

    小学生背下 `/api/profile/summary` 这个 URL 是完全可能的——所以这条路必须
    在**没有家长令牌时一个数字都不给**，而不是"界面不显示"就算了。
    """
    for path in (
        "/api/profile/summary",
        "/api/profile/sessions",
        "/api/profile/sessions/ses-whatever/messages",
    ):
        response = client.get(path, headers={"X-Student-Id": "stu-parent"})
        assert response.status_code == 401, path
        assert response.json()["error"]["code"] == "admin_unauthorized", path
        assert "summary" not in response.json()["error"]  # 不泄漏任何统计


def test_dashboard_page_is_served(client: TestClient) -> None:
    response = client.get("/dashboard")

    assert response.status_code == 200
    assert "家长后台" in response.text

def test_dashboard_page_can_be_turned_off(test_settings: Any, make_client: Any) -> None:
    settings = test_settings.model_copy(update={"serve_frontend": False})
    with make_client(settings) as isolated:
        assert isolated.get("/dashboard").status_code == 404


# ---------------------------------------------------------------- 错题流程（走 HTTP）

def _start_and_confirm_mistake(client: TestClient, student_id: str, error_type: str) -> str:
    """上传 → 确认识别结果，返回 workflow_id（供确认之后的用例继续走）。"""
    import base64
    import json as _json

    from app.llm.provider import get_llm_client
    from tests.image_bytes import make_png
    from tests.test_llm_fallback import FakeEngine

    extraction = _json.dumps(
        {"questions": [{"question_text": "3x + 5 = 20", "confidence": 0.9}]},
        ensure_ascii=False,
    )
    fake = FakeEngine(provider="local", model="qwen", reply=extraction)

    async def _override():  # type: ignore[no-untyped-def]
        try:
            yield fake
        finally:
            await fake.aclose()

    client.app.dependency_overrides[get_llm_client] = _override
    headers = {"X-Student-Id": student_id}
    session_id = client.post(
        "/api/sessions", json={"subject": "math"}, headers=headers
    ).json()["id"]
    workflow = client.post(
        "/api/mistake/workflows", json={"session_id": session_id}, headers=headers
    ).json()
    upload = client.post(
        f"/api/mistake/workflows/{workflow['id']}/image",
        json={
            "image_base64": base64.b64encode(make_png()).decode(),
            "filename": "q.png",
            "mime_type": "image/png",
        },
        headers=headers,
    )
    assert upload.status_code == 200, upload.text
    confirmed = client.post(
        f"/api/mistake/workflows/{workflow['id']}/confirm",
        json={"selected_index": 0, "error_type": error_type},
        headers=headers,
    )
    assert confirmed.status_code == 200, confirmed.text
    return workflow["id"]

def test_mistake_flow_feeds_the_profile(client: TestClient, repository: Repository, admin_headers: dict[str, str]) -> None:
    """上传 → 确认 → 订正完成：画像里留下可核对的一行（不含图片）。"""
    workflow_id = _start_and_confirm_mistake(client, "stu-mistake", "移项错误")

    during = read_summary(client, "stu-mistake", admin_headers)
    mistakes = repository.list_mistakes(student_id="stu-mistake")
    assert len(mistakes) == 1
    assert mistakes[0].error_type == "移项错误"
    assert mistakes[0].question_text == "3x + 5 = 20"
    assert mistakes[0].final_correct is None  # 还没订正完
    assert mistakes[0].knowledge_point == "数学·错题订正"
    assert any(
        item["label"] == "数学·错题订正" for item in during["weak_knowledge_points"]
    )

    solved = client.post(
        f"/api/mistake/workflows/{workflow_id}/solve",
        headers={"X-Student-Id": "stu-mistake"},
    )
    assert solved.status_code == 200, solved.text

    after = read_summary(client, "stu-mistake", admin_headers)
    mistakes = repository.list_mistakes(student_id="stu-mistake")
    assert mistakes[0].final_correct is True
    assert after["overall"]["event_count"] > during["overall"]["event_count"]

def test_abandoning_a_mistake_records_it_as_not_correct(
    client: TestClient, repository: Repository
) -> None:
    """放弃订正 = 这次没弄明白：记为未订正成功（幂等，不覆盖已有结果）。"""
    workflow_id = _start_and_confirm_mistake(client, "stu-abandon", "计算错误")

    response = client.post(
        f"/api/mistake/workflows/{workflow_id}/abandon",
        headers={"X-Student-Id": "stu-abandon"},
    )

    assert response.status_code == 200, response.text
    mistakes = repository.list_mistakes(student_id="stu-abandon")
    assert len(mistakes) == 1
    assert mistakes[0].final_correct is False


# ---------------------------------------------------------------- 迁移

def test_schema_v5_tables_exist(repository: Repository) -> None:
    tables = repository.database.table_names()

    for name in ("learning_events", "knowledge_points", "mistakes"):
        assert name in tables
    # V1.0 追加迁移 6（app_settings），版本号跟着往前走
    assert "app_settings" in tables
    assert repository.database.schema_version() == 6

def test_events_are_removed_with_their_session(client: TestClient, admin_headers: dict[str, str]) -> None:
    """Session 删除时事件随之外键级联——不会留下无从归属的统计。"""
    repository: Repository = client.app.state.repository
    session = repository.create_session(student_id="stu-cascade", subject="math")
    recorder = LearningEventRecorder(repository)
    recorder.record_turn(
        student_id="stu-cascade",
        assistant_message_id=99,
        session_id=session.id,
        subject="math",
        question_type="problem_solving",
        hint_level=1,
    )
    assert read_summary(client, "stu-cascade", admin_headers)["overall"]["question_count"] == 1

    with repository.database.connect() as connection:
        connection.execute("DELETE FROM sessions WHERE id = ?", (session.id,))
        connection.commit()

    assert read_summary(client, "stu-cascade", admin_headers)["overall"]["question_count"] == 0

