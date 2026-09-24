"""教学状态接口（`POST /api/sessions/{id}/teaching/reset`）的端到端行为（V0.6.3）。

这是 V0.6.3 唯一的对外口子，所以这里把"它是什么、它不是什么"都钉住：

- 它是 `ACTIVE → ABANDONED → IDLE`，幂等；
- 它不动消息、不动 Session 状态、不影响任何既有接口；
- 非法 Session（不存在 / 别人的 / 已结束）沿用 `app.db.service` 那一套错误码。

不调用真实模型：本接口只读写教学状态，装配出来的判定器一次都不会被用到。
"""

from __future__ import annotations

from collections.abc import Callable

from fastapi.testclient import TestClient

from app.db.repository import Repository

RESET_PATH = "/api/sessions/{session_id}/teaching/reset"


def create_session(client: TestClient, headers: dict[str, str], subject: str = "math") -> str:
    response = client.post("/api/sessions", json={"subject": subject}, headers=headers)
    assert response.status_code == 201
    return response.json()["id"]


def start_active_state(
    repository: Repository,
    session_id: str,
    *,
    strategy: str = "GUIDED_PROBLEM_SOLVING",
    hint_level: int | None = 1,
) -> None:
    repository.push_teaching_state(
        session_id=session_id,
        status="ACTIVE",
        strategy=strategy,
        hint_level=hint_level,
    )


def teaching_rows(repository: Repository, session_id: str) -> list[tuple[str, str | None]]:
    with repository.database.connect() as connection:
        rows = connection.execute(
            "SELECT status, strategy FROM teaching_states WHERE session_id = ? ORDER BY id",
            (session_id,),
        ).fetchall()
    return [(row["status"], row["strategy"]) for row in rows]


# ------------------------------------------------------------------ 正常路径


def test_reset_returns_idle_for_a_fresh_session(
    client: TestClient, repository: Repository, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(client, student_headers())
    response = client.post(
        RESET_PATH.format(session_id=session_id), headers=student_headers()
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["session_id"] == session_id
    assert payload["status"] == "IDLE"
    assert payload["status_label"] == "空闲"
    assert payload["strategy"] is None
    assert payload["hint_level"] is None
    assert payload["anchor_message_id"] is None
    assert payload["failed_attempts"] == 0
    assert payload["stuck_count"] == 0
    assert payload["last_evaluation"] is None
    assert payload["updated_at"]


def test_reset_moves_active_to_abandoned_then_idle(
    client: TestClient, repository: Repository, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(client, student_headers())
    start_active_state(repository, session_id)

    response = client.post(
        RESET_PATH.format(session_id=session_id), headers=student_headers()
    )
    assert response.status_code == 200
    assert response.json()["status"] == "IDLE"

    assert teaching_rows(repository, session_id) == [
        ("ABANDONED", "GUIDED_PROBLEM_SOLVING"),
        ("IDLE", None),
    ]
    assert repository.get_active_teaching_state(session_id) is None


def test_reset_is_idempotent(
    client: TestClient, repository: Repository, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(client, student_headers())
    start_active_state(repository, session_id)

    first = client.post(RESET_PATH.format(session_id=session_id), headers=student_headers())
    rows_after_first = teaching_rows(repository, session_id)
    second = client.post(RESET_PATH.format(session_id=session_id), headers=student_headers())

    assert first.status_code == 200
    assert second.status_code == 200
    assert second.json()["status"] == "IDLE"
    assert teaching_rows(repository, session_id) == rows_after_first


def test_reset_response_carries_the_whole_contract(
    client: TestClient, repository: Repository, student_headers: Callable[..., dict[str, str]]
) -> None:
    """响应字段 = V0.6.3 契约的 9 个字段 + 4 个展示用中文名/等级号。"""
    session_id = create_session(client, student_headers())
    start_active_state(repository, session_id, strategy="MISTAKE_ANALYSIS", hint_level=2)

    payload = client.post(
        RESET_PATH.format(session_id=session_id), headers=student_headers()
    ).json()
    assert set(payload) == {
        "session_id",
        "status",
        "strategy",
        "anchor_message_id",
        "hint_level",
        "failed_attempts",
        "stuck_count",
        "last_evaluation",
        "updated_at",
        "status_label",
        "strategy_label",
        "hint_level_label",
        "hint_level_number",
    }


# ------------------------------------------------------------------ reset 不碰别的东西


def test_reset_does_not_touch_messages_or_the_session(
    client: TestClient, repository: Repository, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(client, student_headers())
    user_message, _assistant = repository.append_turn(
        session_id=session_id,
        user_content="3x+5=20 怎么做",
        assistant_content="先看两边同时减 5。",
    )
    start_active_state(repository, session_id)
    before = repository.get_session(session_id)

    client.post(RESET_PATH.format(session_id=session_id), headers=student_headers())

    messages = repository.list_messages(session_id)
    assert [message.id for message in messages] == [user_message.id, user_message.id + 1]
    after = repository.get_session(session_id)
    assert after is not None
    assert (after.status, after.ended_at) == (before.status, before.ended_at)
    assert after.updated_at == before.updated_at, "reset 不改写 Session 记录"


def test_reset_keeps_the_session_listable(
    client: TestClient, repository: Repository, student_headers: Callable[..., dict[str, str]]
) -> None:
    """reset 之后消息接口仍然照常工作——教学状态与聊天记录互不干扰。"""
    session_id = create_session(client, student_headers())
    repository.append_turn(
        session_id=session_id, user_content="你好", assistant_content="你好呀。"
    )
    start_active_state(repository, session_id)

    client.post(RESET_PATH.format(session_id=session_id), headers=student_headers())
    listing = client.get(
        f"/api/sessions/{session_id}/messages", headers=student_headers()
    )
    assert listing.status_code == 200
    assert len(listing.json()["messages"]) == 2


# ------------------------------------------------------------------ 非法 Session


def test_reset_unknown_session_is_404(
    client: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    response = client.post(
        RESET_PATH.format(session_id="ses-does-not-exist"), headers=student_headers()
    )
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "session_not_found"


def test_reset_foreign_session_is_403(
    client: TestClient, repository: Repository, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(client, student_headers("stu-owner"))
    start_active_state(repository, session_id)

    response = client.post(
        RESET_PATH.format(session_id=session_id), headers=student_headers("stu-other")
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "session_forbidden"
    # 归属校验先于任何写入：别人的教学状态纹丝不动
    assert repository.get_active_teaching_state(session_id) is not None


def test_reset_finished_session_is_409(
    client: TestClient, repository: Repository, student_headers: Callable[..., dict[str, str]]
) -> None:
    session_id = create_session(client, student_headers())
    start_active_state(repository, session_id)
    ended = client.post(f"/api/sessions/{session_id}/end", headers=student_headers())
    assert ended.status_code == 200

    response = client.post(
        RESET_PATH.format(session_id=session_id), headers=student_headers()
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "session_finished"


def test_reset_with_invalid_student_header_is_400(
    client: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    response = client.post(
        "/api/sessions/ses-whatever/teaching/reset",
        headers={"X-Student-Id": "bad id!"},
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "invalid_student_id"


def test_unknown_teaching_path_uses_the_unified_404(
    client: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    """教学包没有别的口子：其他 teaching 子路径一律标准 404。"""
    for path in (
        "/api/teaching",
        "/api/sessions/ses-x/teaching",
        "/api/sessions/ses-x/teaching/state",
        "/api/teaching/reset",
    ):
        response = client.post(path, headers=student_headers())
        assert response.status_code == 404, path
        if response.headers.get("content-type", "").startswith("application/json"):
            assert response.json()["error"]["code"] in {"not_found", "http_error"}


def test_reset_rejects_get(
    client: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    response = client.get(
        RESET_PATH.format(session_id="ses-x"), headers=student_headers()
    )
    assert response.status_code == 405


# ------------------------------------------------------------------ 错误响应结构


def test_error_response_keeps_the_unified_shape(
    client: TestClient, student_headers: Callable[..., dict[str, str]]
) -> None:
    response = client.post(
        RESET_PATH.format(session_id="ses-missing"), headers=student_headers()
    )
    assert response.status_code == 404
    error = response.json()["error"]
    assert set(error) == {"code", "message", "details", "request_id"}
    assert response.headers["X-Request-ID"] == error["request_id"]
    assert error["details"]["session_id"] == "ses-missing"
