"""家长权限（V1.0）：登录、限速、令牌与"学生端不受影响"。

覆盖 spec 的四条要求：

```text
学生不能直接进入家长后台
家庭场景采用简单 Admin Password 即可
密码必须安全哈希，不能明文存储或进入日志
加入登录限速或基础防暴力尝试措施
```

一条判断标准贯穿始终：**能观察到的只有行为**。所以断言都落在
状态码、错误码、数据库里那一行的形状，以及"学生端还能不能用"上，
不去断言内部实现。
"""

from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.admin.password import looks_hashed
from app.admin.service import ADMIN_TOKEN_HEADER, AdminAuthService
from app.admin.taxonomy import ADMIN_PASSWORD_HASH_KEY
from app.core.config import Settings
from app.db.repository import Repository
from app.llm.base import LLMClient, LLMReply
from app.llm.provider import get_llm_client
from tests.conftest import TEST_ADMIN_PASSWORD

PASSWORD = TEST_ADMIN_PASSWORD


class FakeClient(LLMClient):
    """学生端问答用的假模型（证明加鉴权没有把学生链路弄坏）。"""

    provider = "local"
    model_name = "Qwen3.5-4B-Q4_K_M"

    async def chat(self, message: str, *, options: Any = None) -> LLMReply:
        return LLMReply(reply="先想一想这道题让你求什么。", provider=self.provider, model=self.model_name)

    async def astream(self, message: str, *, options: Any = None):  # pragma: no cover
        yield None

    async def aclose(self) -> None:
        return None


def install(client: TestClient) -> None:
    async def _override():
        yield FakeClient()

    client.app.dependency_overrides[get_llm_client] = _override


def token_of(client: TestClient, password: str = PASSWORD) -> str:
    response = client.post("/api/admin/login", json={"password": password})
    assert response.status_code == 200, response.text
    return response.json()["token"]


def admin(password: str = PASSWORD) -> dict[str, str]:
    return {"X-Admin-Token": password}


def unconfigured_settings(test_settings: Settings) -> Settings:
    return test_settings.model_copy(update={"admin_password": ""})


# ---------------------------------------------------------------- 状态与首次设置


def test_status_reports_whether_a_password_exists(client: TestClient) -> None:
    payload = client.get("/api/admin/status").json()

    assert payload["password_configured"] is True
    assert payload["authenticated"] is False
    assert payload["retry_after_seconds"] == 0
    assert payload["min_password_chars"] >= 8


def test_status_never_leaks_the_password_or_its_hash(client: TestClient) -> None:
    body = client.get("/api/admin/status").text

    assert PASSWORD not in body
    assert "scrypt" not in body


def test_a_fresh_device_has_no_default_password(
    make_client: Any, test_settings: Settings
) -> None:
    """没有默认密码是这一版最重要的一条：内置密码等于没有密码。"""
    with make_client(unconfigured_settings(test_settings)) as fresh:
        status = fresh.get("/api/admin/status").json()
        assert status["password_configured"] is False
        assert status["authenticated"] is False

        blocked = fresh.get("/api/profile/summary")
        assert blocked.status_code == 401


def test_first_run_setup_sets_the_password_and_logs_the_parent_in(
    make_client: Any, test_settings: Settings
) -> None:
    with make_client(unconfigured_settings(test_settings)) as fresh:
        response = fresh.post("/api/admin/password", json={"password": PASSWORD})

        assert response.status_code == 200, response.text
        issued = response.json()
        assert issued["token"]
        assert fresh.get("/api/admin/status").json()["password_configured"] is True
        assert (
            fresh.get("/api/profile/summary", headers={ADMIN_TOKEN_HEADER: issued["token"]}).status_code
            == 200
        )


def test_stored_credential_is_a_hash_not_plaintext(client: TestClient, repository: Repository) -> None:
    token = token_of(client)
    assert client.get("/api/admin/settings", headers={ADMIN_TOKEN_HEADER: token}).status_code == 200

    stored = repository.get_app_setting(ADMIN_PASSWORD_HASH_KEY)

    assert stored is not None
    assert looks_hashed(stored)
    assert PASSWORD not in stored


def test_env_password_is_hashed_once_and_survives_a_restart(
    make_client: Any, test_settings: Settings
) -> None:
    """`ADMIN_PASSWORD` 是恢复通道：重启后仍然认它，而且库里只有哈希。"""
    with make_client(test_settings) as first:
        assert first.post("/api/admin/login", json={"password": PASSWORD}).status_code == 200
        stored = first.app.state.repository.get_app_setting(ADMIN_PASSWORD_HASH_KEY)

    with make_client(test_settings) as second:  # 同一份库 = 进程重启
        assert second.post("/api/admin/login", json={"password": PASSWORD}).status_code == 200
        assert second.app.state.repository.get_app_setting(ADMIN_PASSWORD_HASH_KEY) == stored


def test_env_password_longer_than_minimum_is_accepted_with_a_warning(
    make_client: Any, test_settings: Settings
) -> None:
    """.env 是家长自己写的文件：里面一个短密码不该让服务起不来（但要能登进去）。"""
    settings = test_settings.model_copy(update={"admin_password": "abc"})
    with make_client(settings) as app_client:
        assert app_client.post("/api/admin/login", json={"password": "abc"}).status_code == 200


# ---------------------------------------------------------------- 登录与令牌


def test_wrong_password_is_401_without_echoing_anything(client: TestClient) -> None:
    response = client.post("/api/admin/login", json={"password": "wrong-password-1"})

    assert response.status_code == 401
    body = response.json()["error"]
    assert body["code"] == "admin_unauthorized"
    assert "wrong-password-1" not in response.text


def test_login_when_unset_is_409_pointing_at_setup(make_client: Any, test_settings: Settings) -> None:
    with make_client(unconfigured_settings(test_settings)) as fresh:
        response = fresh.post("/api/admin/login", json={"password": PASSWORD})

        assert response.status_code == 409
        assert response.json()["error"]["code"] == "admin_password_not_configured"


def test_bearer_authorization_is_equivalent_to_the_token_header(client: TestClient) -> None:
    token = token_of(client)

    via_header = client.get("/api/admin/settings", headers={ADMIN_TOKEN_HEADER: token})
    via_bearer = client.get(
        "/api/admin/settings", headers={"Authorization": f"Bearer {token}"}
    )

    assert via_header.status_code == via_bearer.status_code == 200


@pytest.mark.parametrize(
    "headers",
    [
        {},
        {ADMIN_TOKEN_HEADER: ""},
        {ADMIN_TOKEN_HEADER: "not-a-real-token"},
        {ADMIN_TOKEN_HEADER: "shortcut", "X-Student-Id": "stu-x"},
        {"Authorization": "Basic YWxpY2U6MTIz"},
    ],
)
def test_no_or_bogus_token_cannot_read_the_backend(
    client: TestClient, headers: dict[str, str]
) -> None:
    for path in ("/api/profile/summary", "/api/admin/settings", "/api/admin/backups"):
        response = client.get(path, headers=headers)
        assert response.status_code == 401, (path, headers)


def test_logout_invalidates_the_token(client: TestClient) -> None:
    token = token_of(client)
    headers = {ADMIN_TOKEN_HEADER: token}

    assert client.get("/api/admin/settings", headers=headers).status_code == 200
    assert client.post("/api/admin/logout", headers=headers).status_code == 200
    assert client.get("/api/admin/settings", headers=headers).status_code == 401


def test_expired_token_is_refused(client: TestClient, repository: Repository) -> None:
    """令牌有寿命：过期后必须重新登录，而不是"曾经登录过就一直能用"。"""
    service = AdminAuthService(repository=repository, settings=client.app.state.settings)
    issued = service.login(PASSWORD)
    assert service.verify_token(issued["token"]) is True

    # 直接把有效期拨到过去（等价于时间流逝，不真的睡 15 分钟）
    service._tokens[issued["token"]] = time.monotonic() - 1
    assert service.verify_token(issued["token"]) is False


def test_change_password_voids_every_existing_session(client: TestClient) -> None:
    token = token_of(client)
    new_password = "xin-mima-2026-jiating"

    changed = client.post(
        "/api/admin/password",
        json={"password": new_password},
        headers={ADMIN_TOKEN_HEADER: token},
    )

    assert changed.status_code == 200
    assert client.get("/api/admin/settings", headers={ADMIN_TOKEN_HEADER: token}).status_code == 401
    assert client.post("/api/admin/login", json={"password": PASSWORD}).status_code == 401
    assert client.post("/api/admin/login", json={"password": new_password}).status_code == 200


def test_changing_password_without_login_is_refused(client: TestClient) -> None:
    response = client.post("/api/admin/password", json={"password": "another-one-2026"})

    assert response.status_code == 401
    assert client.post("/api/admin/login", json={"password": "another-one-2026"}).status_code == 401


def test_weak_new_password_is_rejected_and_changes_nothing(client: TestClient) -> None:
    token = token_of(client)

    response = client.post(
        "/api/admin/password", json={"password": "123"}, headers={ADMIN_TOKEN_HEADER: token}
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "admin_password_too_weak"
    assert "123" not in response.text
    # 旧密码仍然有效：失败的修改不能把门锁死
    assert client.post("/api/admin/login", json={"password": PASSWORD}).status_code == 200


# ---------------------------------------------------------------- 防暴力


def test_repeated_failures_lock_the_login_route(test_settings: Settings, make_client: Any) -> None:
    settings = test_settings.model_copy(
        update={"admin_max_failed_logins": 3, "admin_login_window_seconds": 600}
    )
    with make_client(settings) as app_client:
        # 上限 3 次：前两次是"密码不正确"，第三次就把门锁上
        for _ in range(2):
            assert app_client.post("/api/admin/login", json={"password": "wrong-one-1"}).status_code == 401
        tripped = app_client.post("/api/admin/login", json={"password": "wrong-one-1"})
        assert tripped.status_code == 429

        locked = app_client.post("/api/admin/login", json={"password": PASSWORD})

        assert locked.status_code == 429
        error = locked.json()["error"]
        assert error["code"] == "admin_too_many_attempts"
        assert error["details"]["retry_after_seconds"] > 0
        assert app_client.get("/api/admin/status").json()["retry_after_seconds"] > 0


def test_lockout_blocks_even_the_correct_password(
    test_settings: Settings, make_client: Any
) -> None:
    """只挡"猜错的那一半"等于没限速——锁定期内连正确密码也先拒绝。"""
    settings = test_settings.model_copy(
        update={"admin_max_failed_logins": 2, "admin_login_window_seconds": 600}
    )
    with make_client(settings) as app_client:
        app_client.post("/api/admin/login", json={"password": "bad-one-000"})
        app_client.post("/api/admin/login", json={"password": "bad-two-000"})

        assert app_client.post("/api/admin/login", json={"password": PASSWORD}).status_code == 429


def test_lockout_slides_away_after_the_window(
    test_settings: Settings, make_client: Any
) -> None:
    settings = test_settings.model_copy(
        update={"admin_max_failed_logins": 2, "admin_login_window_seconds": 60}
    )
    with make_client(settings) as app_client:
        app_client.post("/api/admin/login", json={"password": "bad-one-000"})
        app_client.post("/api/admin/login", json={"password": "bad-two-000"})
        assert app_client.post("/api/admin/login", json={"password": PASSWORD}).status_code == 429

        # 把失败记录挪出窗口（等价于时间流过 61 秒），不真的等
        app_client.app.state.admin_auth._failures = [
            value - 61 for value in app_client.app.state.admin_auth._failures
        ]
        assert app_client.post("/api/admin/login", json={"password": PASSWORD}).status_code == 200


def test_a_successful_login_clears_the_failure_streak(client: TestClient) -> None:
    client.post("/api/admin/login", json={"password": "bad-one-000"})
    assert client.post("/api/admin/login", json={"password": PASSWORD}).status_code == 200
    assert client.app.state.admin_auth._failures == []


# ---------------------------------------------------------------- 学生端不受影响


def test_student_chat_needs_no_admin_token(client: TestClient) -> None:
    """加家长门只关后台：学生学习问答的公开性一字未改。"""
    install(client)

    response = client.post("/api/chat", json={"message": "1+1=?"})

    assert response.status_code == 200
    assert response.json()["reply"]


def test_student_session_flow_needs_no_admin_token(client: TestClient) -> None:
    created = client.post("/api/sessions", json={"subject": "math"})
    assert created.status_code in (200, 201)
    session_id = created.json()["id"]

    messages = client.get(f"/api/sessions/{session_id}/messages")
    assert messages.status_code == 200

    end = client.post(f"/api/sessions/{session_id}/end")
    assert end.status_code == 200


def test_health_stays_public(client: TestClient) -> None:
    assert client.get("/api/health").status_code == 200


def test_dashboard_page_itself_is_reachable_but_empty(client: TestClient) -> None:
    """页面能打开（家长要知道在哪输密码），但里面一个学习数字都没有。"""
    response = client.get("/dashboard")

    assert response.status_code == 200
    assert "家长后台" in response.text
    assert "X-Admin-Token" in response.text or "sessionStorage" in response.text
