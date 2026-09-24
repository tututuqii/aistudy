"""学习 Session 接口的自动测试。

覆盖 `V0.4.md` 要求的三个操作与三种失败状态：

```text
不存在 → 404 session_not_found
已结束 → 409 session_finished
不属于当前学生 → 403 session_forbidden
```
"""

from __future__ import annotations

from typing import get_args

import pytest
from fastapi.testclient import TestClient

from app.api.sessions import MAX_TITLE_CHARS, Subject
from app.db.repository import Repository
from app.db.schema import SESSION_SUBJECTS, SUBJECT_LABELS

SESSIONS_PATH = "/api/sessions"


def create_session(
    client: TestClient,
    *,
    subject: str = "math",
    title: str = "",
    headers: dict[str, str] | None = None,
) -> dict:
    """建一段学习并返回响应体（顺带断言基本契约）。"""
    response = client.post(
        SESSIONS_PATH,
        json={"subject": subject, "title": title},
        headers=headers or {},
    )
    assert response.status_code == 201, response.text
    return response.json()


# ------------------------------------------------------------- 创建


def test_create_session_returns_a_complete_payload(client: TestClient) -> None:
    payload = create_session(client, subject="math")

    assert payload["subject"] == "math"
    assert payload["subject_label"] == "数学"
    assert payload["status"] == "active"
    assert payload["message_count"] == 0
    assert payload["ended_at"] is None
    assert payload["id"].startswith("ses-")
    assert payload["created_at"] == payload["updated_at"]
    assert payload["student_id"] == "local"  # 没带请求头时的默认学生


def test_create_session_uses_the_student_header(client: TestClient) -> None:
    payload = create_session(client, headers={"X-Student-Id": "stu-abc"})

    assert payload["student_id"] == "stu-abc"


def test_every_subject_is_accepted_and_labelled(client: TestClient) -> None:
    for subject in SESSION_SUBJECTS:
        payload = create_session(client, subject=subject)

        assert payload["subject"] == subject
        assert payload["subject_label"] == SUBJECT_LABELS[subject]


def test_subject_literal_stays_in_sync_with_schema() -> None:
    """请求模型里的 Literal 与 schema 常量必须一致（两处各写一遍容易走偏）。"""
    assert tuple(get_args(Subject)) == SESSION_SUBJECTS


def test_title_is_kept_and_trimmed(client: TestClient) -> None:
    payload = create_session(client, title="  分数的加减法  ")

    assert payload["title"] == "分数的加减法"


def test_unknown_subject_is_rejected(client: TestClient) -> None:
    response = client.post(SESSIONS_PATH, json={"subject": "physics"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_missing_subject_is_rejected(client: TestClient) -> None:
    response = client.post(SESSIONS_PATH, json={})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_too_long_title_is_rejected(client: TestClient) -> None:
    response = client.post(
        SESSIONS_PATH, json={"subject": "math", "title": "长" * (MAX_TITLE_CHARS + 1)}
    )

    assert response.status_code == 422


@pytest.mark.parametrize("bad_id", ["stu/bad", "stu bad", "stu+plus", "s" * 65])
def test_invalid_student_header_is_rejected(client: TestClient, bad_id: str) -> None:
    """非法标识要明确报错，不能静默改写成别的学生（会被拆成两条记录）。"""
    response = client.post(
        SESSIONS_PATH, json={"subject": "math"}, headers={"X-Student-Id": bad_id}
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_student_id"


def test_blank_student_header_falls_back_to_default(client: TestClient) -> None:
    response = client.post(
        SESSIONS_PATH, json={"subject": "math"}, headers={"X-Student-Id": "   "}
    )

    assert response.status_code == 201
    assert response.json()["student_id"] == "local"


def test_sessions_are_isolated_between_students(client: TestClient) -> None:
    mine = create_session(client, headers={"X-Student-Id": "stu-a"})
    other = create_session(client, headers={"X-Student-Id": "stu-b"})

    assert mine["id"] != other["id"]
    assert client.get(
        f"{SESSIONS_PATH}/{mine['id']}/messages", headers={"X-Student-Id": "stu-b"}
    ).status_code == 403


# ------------------------------------------------------------- 结束


def test_end_session_marks_it_finished(client: TestClient) -> None:
    session = create_session(client)

    response = client.post(f"{SESSIONS_PATH}/{session['id']}/end")

    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "finished"
    assert payload["ended_at"] is not None


def test_ending_twice_is_a_conflict(client: TestClient) -> None:
    session = create_session(client)
    assert client.post(f"{SESSIONS_PATH}/{session['id']}/end").status_code == 200

    response = client.post(f"{SESSIONS_PATH}/{session['id']}/end")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_finished"


def test_ending_an_unknown_session_is_not_found(client: TestClient) -> None:
    response = client.post(f"{SESSIONS_PATH}/ses-does-not-exist/end")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "session_not_found"


def test_ending_someone_elses_session_is_forbidden(client: TestClient) -> None:
    session = create_session(client, headers={"X-Student-Id": "stu-a"})

    response = client.post(
        f"{SESSIONS_PATH}/{session['id']}/end", headers={"X-Student-Id": "stu-b"}
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "session_forbidden"


# ------------------------------------------------------------- 读取记录


def test_new_session_has_no_messages(client: TestClient) -> None:
    session = create_session(client)

    response = client.get(f"{SESSIONS_PATH}/{session['id']}/messages")

    assert response.status_code == 200
    payload = response.json()
    assert payload["messages"] == []
    assert payload["session"]["id"] == session["id"]
    assert payload["session"]["subject_label"] == "数学"


def test_messages_are_returned_in_order_with_roles(
    client: TestClient, repository: Repository
) -> None:
    session = create_session(client)
    repository.append_turn(
        session_id=session["id"],
        user_content="1+1=?",
        assistant_content="等于 2",
        provider="local",
    )

    payload = client.get(f"{SESSIONS_PATH}/{session['id']}/messages").json()

    assert [message["role"] for message in payload["messages"]] == [
        "user",
        "assistant",
    ]
    assert [message["content"] for message in payload["messages"]] == [
        "1+1=?",
        "等于 2",
    ]
    assert payload["messages"][0]["provider"] is None
    assert payload["messages"][1]["provider"] == "local"
    assert payload["session"]["message_count"] == 2


def test_messages_payload_never_contains_reasoning(
    client: TestClient, repository: Repository
) -> None:
    session = create_session(client)
    repository.append_turn(
        session_id=session["id"], user_content="问", assistant_content="答"
    )

    response = client.get(f"{SESSIONS_PATH}/{session['id']}/messages")

    assert "reasoning" not in response.text
    assert "<think" not in response.text
    assert set(response.json()["messages"][0].keys()) == {
        "id",
        "role",
        "content",
        "provider",
        "created_at",
        # V0.6.6 的教学元数据（这轮是直接 append_turn 写的，四项都是 null）
        "question_type",
        "teaching_strategy",
        "hint_level",
        "allow_final_answer",
    }


def test_reading_an_unknown_session_is_not_found(client: TestClient) -> None:
    response = client.get(f"{SESSIONS_PATH}/ses-nope/messages")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "session_not_found"


def test_reading_someone_elses_session_is_forbidden(client: TestClient) -> None:
    session = create_session(client, headers={"X-Student-Id": "stu-a"})

    response = client.get(
        f"{SESSIONS_PATH}/{session['id']}/messages", headers={"X-Student-Id": "stu-b"}
    )

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "session_forbidden"


def test_reading_a_finished_session_is_a_conflict(client: TestClient) -> None:
    """V0.4 对「已结束」的处理在读写上保持一致：一律拒绝。

    本版本没有历史列表入口，结束之后这段记录就不在界面上出现了；
    若将来要允许回看，把 `service.resolve_session(require_active=False)` 打开即可。
    """
    session = create_session(client)
    client.post(f"{SESSIONS_PATH}/{session['id']}/end")

    response = client.get(f"{SESSIONS_PATH}/{session['id']}/messages")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_finished"


# ------------------------------------------------------------- 路由


def test_get_on_sessions_collection_is_not_allowed(client: TestClient) -> None:
    response = client.get(SESSIONS_PATH)

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_session_routes_do_not_shadow_chat_routes(client: TestClient) -> None:
    assert client.get("/api/chat").status_code == 405
    assert client.get("/api/health").status_code == 200


def test_session_errors_carry_request_id(client: TestClient) -> None:
    response = client.get(f"{SESSIONS_PATH}/ses-nope/messages")

    assert response.json()["error"]["request_id"] == response.headers["X-Request-ID"]


# ------------------------------------------------------------- 空 Session 不留痕


def test_startup_purges_the_empty_sessions_left_behind(
    client: TestClient, repository: Repository, make_client
) -> None:
    """后端重启后，运行期间留下的 0 条记录 Session 不再存在。

    这是「0 条记录不保存」的兜底：前端已经把创建时机推迟到第一条消息，
    但「建了记录、第一条就失败」那种空壳仍可能短暂存在，
    所以启动时全库清一次。
    """
    empty = create_session(client, subject="math")
    kept = create_session(client, subject="english")
    repository.append_turn(
        session_id=kept["id"],
        user_content="How are you",
        assistant_content="I am fine",
        provider="local",
    )

    # 同一个库上重新起一个应用 = 重启进程
    with make_client() as restarted:
        restarted_repo: Repository = restarted.app.state.repository
        assert restarted_repo.get_session(empty["id"]) is None
        assert restarted_repo.get_session(kept["id"]) is not None
        assert restarted_repo.count_messages(kept["id"]) == 2
