"""备份的接口、调度与命令行（V1.0）。

覆盖三件事：

1. 备份接口全部要求家长身份，且**没有** HTTP 恢复口子（恢复必须停服务，
   所以它是命令行动作——这条边界要钉住，否则以后有人"顺手"加一个）；
2. 备份/清理失败**不能**把学生的问答带崩；
3. 启动时的补跑与关停：关机的家用车一周没开机，起服务时应当立刻补一份。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.backup.store import BackupStore
from app.core.config import Settings
from app.db.repository import Repository
from tests.test_chat_api import FakeLLMClient
from app.llm.provider import get_llm_client

PASSWORD = "beifen-mima-2026"


@pytest.fixture()
def backup_settings(test_settings: Settings) -> Settings:
    return test_settings.model_copy(
        update={"admin_password": PASSWORD, "backup_enabled": True}
    )


@pytest.fixture()
def parent(client: TestClient, test_settings: Settings) -> TestClient:
    client.app.state.settings = test_settings.model_copy(update={"admin_password": PASSWORD})
    from app.admin.service import AdminAuthService

    client.app.state.admin_auth = AdminAuthService(
        repository=client.app.state.repository, settings=client.app.state.settings
    )
    client.app.state.admin_auth.bootstrap_from_env()
    return client


@pytest.fixture()
def headers(parent: TestClient) -> dict[str, str]:
    response = parent.post("/api/admin/login", json={"password": PASSWORD})
    return {"X-Admin-Token": response.json()["token"]}


def _seed(repository: Repository) -> None:
    session = repository.create_session(student_id="stu-api", subject="math")
    repository.append_turn(
        session_id=session.id,
        user_content="apple 是什么意思",
        assistant_content="apple 的意思是“苹果”。",
        provider="local",
    )


# ---------------------------------------------------------------- 鉴权


@pytest.mark.parametrize(
    "path", ["/api/admin/backups", "/api/admin/backups/app-20260101-000000.db/verify"]
)
def test_backup_routes_require_the_parent_token(parent: TestClient, path: str) -> None:
    assert parent.get(path).status_code == 401


def test_creating_a_backup_requires_the_parent_token(parent: TestClient) -> None:
    assert parent.post("/api/admin/backups").status_code == 401


def test_there_is_no_http_restore_route(client: TestClient) -> None:
    """恢复必须停服务做，所以它只能是命令行。

    加了 HTTP 恢复口子，就等于允许"服务正连着这个库的时候把库换掉"——
    下一次写库会把恢复成果盖掉，而接口刚刚返回了"成功"。
    """
    paths = client.app.openapi()["paths"]

    assert not any("restore" in path for path in paths)


# ---------------------------------------------------------------- 接口行为


def test_manual_backup_is_listed_and_verified(
    parent: TestClient, headers: dict[str, str], repository: Repository
) -> None:
    _seed(repository)

    created = parent.post("/api/admin/backups", headers=headers).json()

    assert created["ok"] is True, created
    # 一个回合两行（一问一答）
    listing = parent.get("/api/admin/backups", headers=headers).json()
    assert [item["name"] for item in listing["backups"]] == [created["name"]]
    assert listing["backups"][0]["verified"] is True
    assert listing["restore_hint"]
    assert "app.backup restore" in listing["restore_hint"]

    verified = parent.get(
        f"/api/admin/backups/{created['name']}/verify", headers=headers
    ).json()
    assert verified["ok"] is True
    assert verified["row_counts"]["messages"] == 2


def test_backup_response_never_leaks_paths_or_secrets(
    parent: TestClient, headers: dict[str, str], repository: Repository, test_settings: Settings
) -> None:
    """备份接口返回的是文件名与结论，不是"这台机器的目录结构"。"""
    _seed(repository)
    parent.post("/api/admin/backups", headers=headers)

    body = parent.get("/api/admin/backups", headers=headers).text

    assert PASSWORD not in body
    assert str(test_settings.deepseek_api_key or "sk-") not in body
    assert str(Path(test_settings.database_file).parent) not in body


def test_a_bad_backup_name_is_rejected_not_executed(
    parent: TestClient, headers: dict[str, str]
) -> None:
    for name in ("..%5C..%5Capp.db", "app.db", "notes.txt", "%2E%2E/app.db"):
        response = parent.get(
            f"/api/admin/backups/{name}/verify", headers=headers
        )
        assert response.status_code in (400, 404, 422), name


def test_backup_failure_does_not_break_the_chat(
    parent: TestClient, headers: dict[str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    """磁盘写不进去是备份的问题，不该让学生的问答变成 500。"""

    async def _override():
        yield FakeLLMClient(reply="1 + 1 = 2")

    parent.app.dependency_overrides[get_llm_client] = _override

    def explode(*args: Any, **kwargs: Any) -> None:
        raise OSError("磁盘不可用")

    monkeypatch.setattr(BackupStore, "create", explode)

    failed = parent.post("/api/admin/backups", headers=headers).json()
    assert failed["ok"] is False and "磁盘不可用" in failed["error"]

    answer = parent.post("/api/chat", json={"message": "1+1=?"})
    assert answer.status_code == 200
    assert answer.json()["reply"] == "1 + 1 = 2"


# ---------------------------------------------------------------- 调度与启动


def test_startup_backs_up_when_the_newest_is_overdue(
    make_client: Any, backup_settings: Settings
) -> None:
    """家里那台机器经常关着：开机起服务时先补一份，而不是再等一个间隔。"""
    store = BackupStore(
        backup_dir=backup_settings.backup_path,
        source_db=backup_settings.database_file,
        retention_days=backup_settings.backup_retention_days,
    )
    Repository(store.source_db).ensure_ready()
    created = store.create()
    old = time.time() - 3 * 24 * 3600
    os.utime(store.root / created.name, (old, old))

    with make_client(backup_settings) as started:
        # 启动补跑跑在 lifespan 起的那个 asyncio 任务里，**不阻塞服务开始接请求**，
        # 所以必须等它落盘。早先这里直接读一次列表数个数，在整机满载跑全套时会
        # 在"备份还没写完"的那一刻读到旧列表而误报（V1.0 是稳定性版本，
        # 这种时序抖动必须消掉）。
        items = wait_for_backup(started, _login(started), exclude=created.name)

    names = [item["name"] for item in items]
    # 断言"补跑发生了"，不是"目录里恰好两份"：同一秒内的第二份会带 -1 后缀。
    assert any(name != created.name for name in names), (
        f"最新一份已过期 3 天，启动时应当立刻补一份，目录里只有 {names}"
    )
    assert created.name in names, "补跑不该把上一份备份删掉（仍在 14 天保留期内）"
    assert all(item["verified"] for item in items), "每一份备份都必须通过校验"


def wait_for_backup(
    client: TestClient,
    headers: dict[str, str],
    *,
    exclude: str,
    tries: float = 8.0,
) -> list[dict[str, Any]]:
    """轮询等到"除 exclude 之外又多出一份备份"落盘，超时则返回最后一次列表。"""
    deadline = time.time() + tries
    items: list[dict[str, Any]] = []
    while time.time() < deadline:
        items = client.get("/api/admin/backups", headers=headers).json()["backups"]
        if any(item["name"] != exclude for item in items):
            return items
        time.sleep(0.05)
    return items


def test_startup_skips_the_catch_up_when_a_recent_backup_exists(
    make_client: Any, backup_settings: Settings
) -> None:
    Repository(backup_settings.database_file).ensure_ready()
    store = BackupStore(
        backup_dir=backup_settings.backup_path,
        source_db=backup_settings.database_file,
        retention_days=backup_settings.backup_retention_days,
    )
    store.ensure_ready()
    recent = store.create()

    with make_client(backup_settings) as started:
        names = [item["name"] for item in started.get("/api/admin/backups", headers=_login(started)).json()["backups"]]

    assert names == [recent.name], "最新一份还在间隔内，启动时不该再备一次"


def test_scheduler_status_is_reported(make_client: Any, backup_settings: Settings) -> None:
    with make_client(backup_settings) as started:
        payload = started.get("/api/admin/backups", headers=_login(started)).json()

    assert payload["enabled"] is True
    assert payload["status"]["running"] is True
    assert payload["status"]["retention_days"] == backup_settings.backup_retention_days
    assert payload["status"]["last_error"] is None


def test_disabled_backup_is_stated_plainly(make_client: Any, backup_settings: Settings) -> None:
    """自动备份关掉时必须看得见——静默没有副本比报错更危险。"""
    settings = backup_settings.model_copy(update={"backup_enabled": False})
    with make_client(settings) as started:
        payload = started.get("/api/admin/backups", headers=_login(started)).json()

    assert payload["enabled"] is False
    assert payload["status"] is None
    assert payload["backups"] == []


def _login(client: TestClient) -> dict[str, str]:
    response = client.post("/api/admin/login", json={"password": PASSWORD})
    assert response.status_code == 200, response.text
    return {"X-Admin-Token": response.json()["token"]}


# ---------------------------------------------------------------- 命令行


def test_cli_list_create_and_verify(backup_settings: Settings, capsys: pytest.CaptureFixture) -> None:
    from app.backup.__main__ import main

    Repository(backup_settings.database_file).ensure_ready()

    assert main(["create", "--backup-dir", str(backup_settings.backup_path),
                 "--database", str(backup_settings.database_file)]) == 0
    created = json.loads(_json_block(capsys))
    assert created["ok"] if "ok" in created else True
    name = created["created"]

    assert main(["verify", name, "--backup-dir", str(backup_settings.backup_path),
                 "--database", str(backup_settings.database_file)]) == 0
    report = json.loads(_json_block(capsys))
    assert report["ok"] is True

    assert main(["list", "--backup-dir", str(backup_settings.backup_path),
                 "--database", str(backup_settings.database_file)]) == 0
    listed = json.loads(_json_block(capsys))
    assert [item["name"] for item in listed["backups"]] == [name]


def test_cli_restore_refuses_a_foreign_name(backup_settings: Settings, capsys: pytest.CaptureFixture) -> None:
    from app.backup.__main__ import main

    Repository(backup_settings.database_file).ensure_ready()

    assert main(
        ["restore", "app.db", "--backup-dir", str(backup_settings.backup_path),
         "--database", str(backup_settings.database_file)]
    ) == 1
    assert "失败" in capsys.readouterr().err


def test_cli_purge_reports_what_it_removed(backup_settings: Settings, capsys: pytest.CaptureFixture) -> None:
    from app.backup.__main__ import main

    Repository(backup_settings.database_file).ensure_ready()
    main(["create", "--backup-dir", str(backup_settings.backup_path),
          "--database", str(backup_settings.database_file)])
    capsys.readouterr()

    assert main(
        ["purge", "--backup-dir", str(backup_settings.backup_path),
         "--database", str(backup_settings.database_file)]
    ) == 0
    payload = json.loads(_json_block(capsys))
    assert payload["removed"] == []
    assert payload["retention_days"] == backup_settings.backup_retention_days


def _json_block(capsys: pytest.CaptureFixture) -> str:
    """CLI 输出里挑出 JSON 那一段（可能有中文提示行在前）。"""
    out = capsys.readouterr().out
    start = out.index("{")
    depth = 0
    for index, char in enumerate(out[start:], start):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return out[start : index + 1]
    raise AssertionError(f"CLI 没有输出 JSON：{out!r}")
