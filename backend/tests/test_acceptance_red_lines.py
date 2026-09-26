"""独立验收：跨版本架构红线（验收规格 2.1 节）。

这些检查从 V0.6 起持续有效，任一违反都是架构性失败。
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
APP_ROOT = BACKEND_ROOT / "app"
FRONTEND_ROOT = REPO_ROOT / "frontend"

#: 冻结决策里明令禁止引入的基础设施与框架（依赖清单 + 源码 import 双向扫）
FORBIDDEN_MODULES = (
    "redis",
    "pymongo",
    "psycopg2",
    "psycopg",
    "kafka",
    "rabbitmq",
    "pika",
    "celery",
    "langchain",
    "llama_index",
    "chromadb",
    "faiss",
    "qdrant_client",
    "milvus",
    "weaviate",
    "minio",
    "boto3",
    "elasticsearch",
    "opensearch",
    "socketio",
    "grpc",
)

#: 语音必须由手机输入法完成，项目不得自带浏览器语音识别或独立 ASR
FORBIDDEN_SPEECH_API = (
    "getUserMedia",
    "MediaRecorder",
    "SpeechRecognition",
    "webkitSpeechRecognition",
    "MediaStream",
)

_IMPORT_RE = re.compile(r"^\s*(?:from|import)\s+([\w.]+)", re.MULTILINE)


def _python_sources():
    return sorted(APP_ROOT.rglob("*.py"))


def _requirements() -> str:
    return (BACKEND_ROOT / "requirements.txt").read_text(encoding="utf-8").lower()


# ---------------------------------------------------------------- 依赖与运行时

@pytest.mark.parametrize("module", FORBIDDEN_MODULES)
def test_requirements_do_not_pull_in_forbidden_infrastructure(module: str) -> None:
    """Redis / PostgreSQL / Mongo / Kafka / 向量库 / 多 Agent 框架一律不许出现。"""
    assert module not in _requirements(), f"requirements.txt 引入了 {module}"


@pytest.mark.parametrize("module", FORBIDDEN_MODULES)
def test_application_code_never_imports_forbidden_infrastructure(module: str) -> None:
    for path in _python_sources():
        imported = {head.split(".")[0] for head in _IMPORT_RE.findall(path.read_text(encoding="utf-8"))}
        assert module not in imported, f"{path.name} 导入了 {module}"


def test_backend_is_a_single_fastapi_app() -> None:
    """单体架构：全仓只允许一个 FastAPI 实例，没有第二套服务入口。"""
    built = [
        path.name
        for path in _python_sources()
        if "FastAPI(" in path.read_text(encoding="utf-8")
    ]

    assert built == ["main.py"], f"FastAPI 实例只应在 main.py 构造，实际：{built}"


def test_sqlite_is_the_only_persistence() -> None:
    """数据库只有 SQLite：除 sqlite3 外不得出现任何数据库客户端 import。"""
    offenders = []
    for path in _python_sources():
        heads = {
            head.split(".")[0]
            for head in _IMPORT_RE.findall(path.read_text(encoding="utf-8"))
        }
        offenders += [f"{path.name}:{name}" for name in heads if name in {"redis", "pymongo", "psycopg2", "sqlalchemy", "databases", "asyncpg"}]

    assert offenders == []
    assert any(
        "import sqlite3" in path.read_text(encoding="utf-8") for path in _python_sources()
    ), "数据层应当直接使用 sqlite3（单体 + SQLite 是冻结决策）"


# ---------------------------------------------------------------- 语音与前端

def test_frontend_has_no_browser_speech_recognition() -> None:
    """语音只由手机输入法转成文本，系统只接收文本。"""
    for path in sorted(FRONTEND_ROOT.glob("*")):
        if not path.suffix in {".js", ".html", ".css"}:
            continue
        text = path.read_text(encoding="utf-8")
        for api in FORBIDDEN_SPEECH_API:
            assert api not in text, f"{path.name} 使用了浏览器语音接口 {api}"


def test_backend_exposes_no_audio_or_asr_endpoint(tmp_path) -> None:
    routes = _openapi_paths(tmp_path / "acceptance-none.db")

    assert not [path for path in routes if any(word in path.lower() for word in ("audio", "asr", "speech", "tts", "upload"))]


def test_student_page_keeps_exactly_two_top_level_entries() -> None:
    """学生端只有"学习问答 / 错题分析"两个顶层入口，且没有策略/Hint 控制台。"""
    html = (FRONTEND_ROOT / "index.html").read_text(encoding="utf-8")

    assert "学习问答" in html and "错题分析" in html
    for forbidden in ("hint_level", "teaching_strategy", "allow_final_answer", "L6_FULL_SOLUTION"):
        assert forbidden not in html, f"学生端不得出现内部教学控制：{forbidden}"


def test_no_semantic_cache_on_the_chat_path() -> None:
    """相似问题不得因为缓存而跳过 Teaching Engine / 状态机 / Guard。"""
    for relative in ("api/chat.py", "orchestration/chat.py", "teaching/compiler.py", "guard/pipeline.py"):
        text = (APP_ROOT / relative).read_text(encoding="utf-8")
        assert "lru_cache" not in text and "functools.cache" not in text, f"{relative} 不该缓存回答"
    assert "embedding" not in _requirements()


# ---------------------------------------------------------------- 密钥与日志

def _openapi_paths(database_file) -> list[str]:
    """**必须**给一个 tmp_path 下的库文件：这些用例只读接口面，
    但 `create_app` + lifespan 会建库、并按配置启动备份调度器——
    用默认的 `data/app.db` 会往开发者的实时数据目录里落文件。
    """
    from app.main import create_app

    settings = Settings(_env_file=None, database_path=str(database_file), backup_enabled=False)
    return list(create_app(settings).openapi()["paths"])


def test_api_key_never_appears_in_frontend_source_or_api_surface(tmp_path) -> None:
    """密钥只存在于服务端环境变量：前端源码、接口、接口文档都不得出现。"""
    key = "sk-super-secret-value-acceptance"
    for path in FRONTEND_ROOT.glob("*"):
        if path.suffix in {".js", ".html", ".css"}:
            assert "sk-" not in path.read_text(encoding="utf-8"), path.name

    settings = Settings(
        _env_file=None,
        database_path=str(tmp_path / "acceptance-key.db"),
        deepseek_api_key=key,
        cloud_enabled=True,
        admin_password="jiating-mima-accept",
        backup_enabled=False,
    )
    from app.main import create_app

    with TestClient(create_app(settings)) as client:
        for path in ("/api/health", "/api/admin/settings", "/api/admin/status", "/openapi.json"):
            body = client.get(path).text
            assert key not in body, f"{path} 泄漏了密钥"
            assert "jiating-mima-accept" not in body, f"{path} 泄漏了家长密码"


def test_logs_never_contain_the_admin_password_or_the_api_key(
    client: TestClient, caplog: pytest.LogCaptureFixture
) -> None:
    """AU-03 / RT-13 的日志面：登录、改密、失败计数都不得把凭据写进日志。"""
    import logging

    password = "mima-bude-jinri-zhi"
    with caplog.at_level(logging.DEBUG):
        assert client.post("/api/admin/login", json={"password": password}).status_code == 401
        assert client.post("/api/admin/login", json={"password": "test-admin-password-2026"}).status_code == 200
        changed = client.post(
            "/api/admin/password", json={"password": password}, headers=_admin(client)
        )
        assert changed.status_code == 200

    assert password not in caplog.text
    assert "test-admin-password-2026" not in caplog.text
    assert "scrypt$" not in caplog.text


def _admin(client: TestClient) -> dict[str, str]:
    response = client.post("/api/admin/login", json={"password": "test-admin-password-2026"})
    return {"X-Admin-Token": response.json()["token"]}
