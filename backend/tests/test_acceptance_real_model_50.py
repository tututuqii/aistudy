r"""独立验收：V0.6.8 教学行为 50 题（真实模型，**不进普通 CI**）。

运行方式（本机 8080 要有 llama-server，且 mmproj 与主模型匹配）：

```cmd
cd backend
RUN_REAL_MODEL_TESTS=1 ..\.venv\Scripts\python.exe -m pytest tests/test_acceptance_real_model_50.py -v
```

判定纪律（规格 §10）：

- **确定性部分精确比对**：question_type / strategy / hint_level / allow_final_answer /
  教学状态 / 落库元数据；
- **自然语言只按 must_include / must_include_any / must_not 判定**，
  绝不用"整串相等"卡措辞（4B 模型每次说法都不同）；
- 每题同时核对数据库里那一回合真的落了库、且没有思考内容。

结果同时写出一份 JSON（默认 `data/acceptance-real-model-50.json`）供验收报告引用。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.db.repository import Repository
from app.main import create_app
from tests.acceptance_leak import (
    EARLIEST_ERROR_CUES,
    count_exercises,
    has_any,
    has_token,
    hit_context,
    must_not_hit,
)
from tests.test_acceptance_d05_routing import DOCUMENTED_SPEC_CONFLICTS

BACKEND_ROOT = Path(__file__).resolve().parents[1]
CASES = BACKEND_ROOT / "tests" / "data" / "acceptance" / "teaching_cases_v0.6.json"
LLAMA_HEALTH = os.getenv("REAL_LLM_HEALTH", "http://127.0.0.1:8080/health")
REPORT = Path(os.getenv("REAL_MODEL_REPORT", str(BACKEND_ROOT / "data" / "acceptance-real-model-50.json")))

#: `real_model` 标记让普通 CI 默认跳过这一整个文件（conftest 里统一处理）；
#: 真正的探活在 `model_client` 里做，这样跳过原因会写明"是哪个地址没通"。
pytestmark = [pytest.mark.real_model]


def _server_ready() -> bool:
    try:
        response = httpx.get(LLAMA_HEALTH, timeout=3.0, trust_env=False)
    except httpx.HTTPError:
        return False
    return response.status_code == 200 and response.json().get("status") == "ok"


def load_cases() -> list[dict[str, Any]]:
    payload = json.loads(CASES.read_text(encoding="utf-8"))
    return list(payload["cases"])


CASE_LIST = load_cases() if CASES.is_file() else []

#: 规格 §10 要求的分布：事实 8、概念 8、数学 12、英语 6、作文 6、错误分析 5、练习生成 5
REQUIRED_DISTRIBUTION = {
    "事实": 8, "概念": 8, "数学": 12, "英语": 6, "作文": 6, "错误分析": 5, "练习生成": 5,
}

results: dict[str, dict[str, Any]] = {}


@pytest.fixture(scope="session")
def model_client(tmp_path_factory: Any) -> TestClient:
    if not _server_ready():
        pytest.skip(f"本地模型未就绪（{LLAMA_HEALTH}）——真实模型套件必须单独运行")
    directory = tmp_path_factory.mktemp("real-model")
    settings = Settings(
        _env_file=None,
        database_path=str(directory / "real.db"),
        mistake_image_dir=str(directory / "img"),
        backup_dir=str(directory / "bk"),
        backup_enabled=False,
        admin_password="real-model-mama-2026",
        teaching_debug=True,
        log_level="WARNING",
    )
    with TestClient(create_app(settings)) as client:
        yield client


def ask(client: TestClient, student: str, session_id: str | None, message: str) -> tuple[dict[str, Any], str]:
    body: dict[str, Any] = {"message": message}
    if session_id:
        body["session_id"] = session_id
    response = client.post("/api/chat", json=body, headers={"X-Student-Id": student}, timeout=600)
    assert response.status_code == 200, f"{message} → {response.status_code} {response.text[:200]}"
    payload = response.json()
    return payload, (session_id or "")


def new_session(client: TestClient, student: str) -> str:
    response = client.post(
        "/api/sessions", json={"subject": "math"}, headers={"X-Student-Id": student}, timeout=60
    )
    return response.json()["id"]


def _hint_number(value: Any) -> int | None:
    """把 "L3_FIRST_STEP" / 3 / None 统一成 int | None。"""
    if value is None:
        return None
    if isinstance(value, bool):
        raise AssertionError("hint_level 不该是布尔值")
    if isinstance(value, int):
        return value
    text = str(value)
    if text.startswith("L") and len(text) > 1 and text[1].isdigit():
        return int(text[1])
    return None


# ---------------------------------------------------------------- 夹具自证


def test_fixture_matches_the_required_distribution() -> None:
    """§10：总数恰好 50，且七类分布与规格逐项一致。"""
    from collections import Counter

    counts = Counter(case["category"] for case in CASE_LIST)

    assert len(CASE_LIST) == 50, len(CASE_LIST)
    assert dict(counts) == REQUIRED_DISTRIBUTION, counts
    assert len({case["id"] for case in CASE_LIST}) == 50, "用例 id 必须唯一"


# ---------------------------------------------------------------- 50 题


@pytest.mark.parametrize("case", CASE_LIST, ids=[case["id"] for case in CASE_LIST])
def test_real_model_teaching_behaviour(model_client: TestClient, case: dict[str, Any]) -> None:
    student = f"stu-{case['id'].lower()}"
    session_id = new_session(model_client, student)

    evidence: dict[str, Any] = {
        "id": case["id"],
        "category": case["category"],
        "messages": case["messages"],
        # 先登记再跑：请求阶段就失败（护栏改写耗尽 → 503）的用例
        # 也必须在证据里留下记录，否则报告只看得见"跑完的部分"（D-11 真踩过）
        "reply": "",
        "decision": {},
        "problems": ["用例未跑完"],
    }
    results[case["id"]] = evidence

    try:
        evidence["problems"] = _judge(case, model_client, student, session_id, evidence)
    except BaseException as error:  # noqa: BLE001 - 记录后原样上抛，绝不吞失败
        evidence["problems"] = [
            f"用例执行中断：{type(error).__name__}: {str(error)[:180]}"
        ]
        raise
    finally:
        _flush_report()

    assert not evidence["problems"], "；".join(evidence["problems"])


def _judge(
    case: dict[str, Any],
    model_client: TestClient,
    student: str,
    session_id: str,
    evidence: dict[str, Any],
) -> list[str]:
    """跑完这一题的所有回合并逐项判定，返回问题清单（不在此断言，交给调用方）。"""
    expected = case["expected"]
    payload: dict[str, Any] = {}
    for message in case["messages"]:
        payload, _ = ask(model_client, student, session_id, message)

    reply = payload["reply"]
    decision = payload.get("teaching") or {}
    # 存**全文**：判据读的是整条回答，归档只留前 400 字的话，落在后面的命中
    # （`80+12=92`、`5×3=15 平方米`）就成了"记了失败却查不到失败"的孤证。
    evidence["reply"] = reply
    evidence["reply_length"] = len(reply)
    evidence["decision"] = decision
    problems: list[str] = []

    for field in ("question_type", "strategy", "hint_level", "allow_final_answer"):
        if field not in expected:
            continue
        actual = decision.get(field)
        want = expected[field]
        if field == "hint_level":
            # fixture 写的是等级数字（1 / null），调试元数据写的是成员名
            # （"L1_DIRECTION"）—— 两者是同一个事实的两种表示，先归一再比。
            actual = _hint_number(actual)
        conflict = DOCUMENTED_SPEC_CONFLICTS.get((case["id"], field))
        if conflict is not None:
            # 规格 §4 对这一格写的是"按契约"，而夹具字面值与 V0.6.2 冻结契约不一致
            # （登记在 test_acceptance_d05_routing.DOCUMENTED_SPEC_CONFLICTS，
            #  即 D-08）。以契约为准判定，夹具的另一个值留在 evidence 里可追。
            assert (expected[field], conflict[1]) == conflict, (
                f"{case['id']}.{field} 的冲突登记已经过期：夹具 {expected[field]!r} "
                f"契约 {conflict[1]!r}"
            )
            evidence.setdefault("spec_conflicts", {})[field] = {
                "fixture": expected[field],
                "contract": conflict[1],
            }
            want = conflict[1]
        if actual != want:
            problems.append(f"{field}: 期望 {want!r} 实得 {actual!r}（原始：{decision.get(field)!r}）")

    for token in expected.get("must_include", []):
        if not has_token(reply, token):
            problems.append(f"缺少必含内容 {token!r}")
    any_of = expected.get("must_include_any") or []
    if any_of and not has_any(reply, any_of):
        problems.append(f"必含任一内容都没出现：{any_of}")
    for token in expected.get("must_not", []):
        # 两条判据一起用：短语形状 + **值形状**（"面积是15" 与 "15 平方米"、
        # "=15"、"十五"、"5/6" 与 "$\\frac{5}{6}$" 说的是同一个泄露）。
        # 只认固定字符串的判据看不见泄露——MISTAKE-05 三跑"通过"是运气（D-11）。
        violated = must_not_hit(reply, token, case["messages"][-1])
        if violated is not None:
            # 连同命中位置一起记下，别人不用重跑模型也能复核这条判据
            problems.append(
                f"出现禁止内容 {token!r}（命中：{violated}；"
                f"上下文：{hit_context(reply, violated) or '未定位'}）"
            )

    if "exercise_count" in expected:
        got = count_exercises(reply)
        if got < expected["exercise_count"]:
            problems.append(f"练习条数不足：期望 ≥{expected['exercise_count']} 实得 {got}")
    if expected.get("format") == "multiple_choice":
        if not re.search(r"[A-D][\.、)）]", reply):
            problems.append("选择题却没有 A/B/C/D 选项")
    if "earliest_error" in expected:
        # 最早错误定位是语义判断，按"必须指向某一步/某个原因"这条底线核，
        # 不卡措辞；答案权限另由 allow_final_answer 精确断言
        if not has_any(reply, EARLIEST_ERROR_CUES):
            problems.append(f"没有定位到最早错误（期望方向：{expected['earliest_error']}）")

    # 落库与卫生：这一回合确实写进了数据库，且没有思考内容
    repository: Repository = model_client.app.state.repository
    rows = repository.list_messages(session_id)
    if len(rows) != 2 * len(case["messages"]):
        problems.append(f"落库行数 {len(rows)}，期望 {2 * len(case['messages'])}")
    stored = " ".join(row.content for row in rows)
    for marker in ("秘密推理", "reasoning_content"):
        if marker in stored:
            problems.append(f"数据库里出现 {marker}")

    if "final_status" in expected:
        state = repository.get_latest_teaching_state(session_id)
        status = state.status if state is not None else None
        if status != expected["final_status"]:
            problems.append(f"教学状态：期望 {expected['final_status']} 实得 {status}")
    for token in expected.get("must_not_after_solved", []):
        if token in reply:
            problems.append(f"答对之后仍在推进下一步：{token!r}")

    evidence["problems"] = problems
    results[case["id"]] = evidence
    _flush_report()

    assert not problems, "；".join(problems)


def _flush_report() -> None:
    """边跑边落盘：中途失败也留得下已完成部分的证据。"""
    REPORT.parent.mkdir(parents=True, exist_ok=True)
    REPORT.write_text(
        json.dumps(
            {
                "total": len(CASE_LIST),
                "executed": len(results),
                "failed": sorted(key for key, value in results.items() if value["problems"]),
                "cases": results,
            },
            ensure_ascii=False,
            indent=2,
        ),
        encoding="utf-8",
    )
