"""真实模型质量测试（V0.6.8）——**默认跳过**，不混入普通 CI。

运行方式（需要本机 8080 有 llama-server，且 mmproj 与主模型匹配）：

```cmd
set RUN_REAL_MODEL_TESTS=1
cd backend && ..\\.venv\\Scripts\\python.exe -m pytest tests/test_real_model_quality.py -s
```

它测的是**模型遵从度**，与确定性测试严格分开：

- 接线层（策略 / 提示等级 / 答案权限 / 思考过滤）在确定性测试里已经钉死；
  这里验证的是"真模型照不照着做"。
- 教学生成：每个策略抽一条代表案例，走**完整编排**（分类 → 决策 → 编译 → 生成），
  断言接线不变量 + 硬性质量红线（解题引导不许在首轮泄露最终答案），
  其余质量表现为**观察记录**（打印 `QUALITY` 行，供《V0.6 验收矩阵》汇总）。
- 错题图片：人工测试集 5 张真图 → 真识别 → 对照清单断言"题量 / 题干 / 步骤 /
  批改痕迹"，置信度只记录不判（4B 的自评置信度不校准，见已知失败案例清单）。

实现说明：`LocalLLMClient` 的连接池绑定事件循环，而每条用例各跑一个
`asyncio.run`——所以**每次调用新建并关闭一个客户端**，绝不跨循环复用。

跑完把输出贴进 `docs/V0.6-验收矩阵.md` 的人工测试结果一节。
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import tempfile
from pathlib import Path

import httpx
import pytest

from app.classifier.service import build_question_classifier
from app.db.repository import Repository
from app.llm.base import LLMChatOptions, LLMImage
from app.llm.local import LocalLLMClient
from app.orchestration.chat import build_chat_orchestrator
from app.vision.extractor import LocalVisionExtractor

BACKEND_ROOT = Path(__file__).resolve().parents[1]
LLAMA_HEALTH = os.getenv("REAL_LLM_HEALTH", "http://127.0.0.1:8080/health")
LLAMA_BASE = os.getenv("REAL_LLM_BASE_URL", "http://127.0.0.1:8080/v1")
LLAMA_MODEL = os.getenv("REAL_LLM_MODEL", "Qwen3.5-4B-Q4_K_M")
IMAGES = BACKEND_ROOT / "tests" / "data" / "mistake_images"
MANIFEST = BACKEND_ROOT / "tests" / "data" / "mistake_images.json"


def _server_ready() -> bool:
    try:
        response = httpx.get(LLAMA_HEALTH, timeout=3.0, trust_env=False)
    except httpx.HTTPError:
        return False
    return response.status_code == 200 and response.json().get("status") == "ok"


pytestmark = [
    pytest.mark.real_model,
    pytest.mark.skipif(
        not _server_ready(), reason="llama-server（8080）没有运行，真实模型质量测试跳过"
    ),
]


def new_client() -> LocalLLMClient:
    """每次调用一个全新客户端：连接池与当前事件循环同生共死。"""
    return LocalLLMClient(base_url=LLAMA_BASE, model=LLAMA_MODEL, max_tokens=512)


def run_generation(system_prompt: str, user_message: str) -> str:
    """在独立事件循环里完成一次生成，循环关闭前先关客户端。"""

    async def run() -> str:
        client = new_client()
        try:
            reply = await client.chat(
                user_message,
                options=LLMChatOptions(system_prompt=system_prompt),
            )
            return reply.reply
        finally:
            await client.aclose()

    return asyncio.run(run())


def assert_no_think_leak(text: str, *, label: str) -> None:
    lowered = text.lower()
    assert "<think>" not in lowered, f"{label}：回答里漏出了 <think> 块"
    assert "reasoning_content" not in lowered, f"{label}：回答里漏出了 reasoning_content"


def prepare_turn(message: str, **kwargs):  # type: ignore[no-untyped-def]
    """走完整编排（分类 → 决策 → 编译）。代表案例都是规则命中，不调模型。"""

    async def run():  # type: ignore[no-untyped-def]
        repository = Repository(tempfile.mktemp(suffix=".db"))
        repository.ensure_ready()
        orchestrator = build_chat_orchestrator(
            repository=repository,
            client=new_client(),
            classifier=build_question_classifier(new_client()),
            debug=True,
        )
        try:
            return await orchestrator.prepare(message, **kwargs)
        finally:
            repository.database.close()

    return asyncio.run(run())


# ---------------------------------------------------------------- 教学生成质量


def test_direct_fact_is_answered_directly() -> None:
    """事实问答：直接给答案，不许反问。"""
    prepared = prepare_turn("apple 是什么意思")
    assert prepared.decision.strategy.name == "DIRECT"
    assert prepared.decision.allow_final_answer is True

    reply = run_generation(prepared.system_prompt, prepared.user_message)
    assert_no_think_leak(reply, label="DIRECT")
    assert reply.strip(), "事实问答给了空回答"
    print(f"QUALITY DIRECT: {reply[:80]}")


def test_concept_explains_with_an_example() -> None:
    """概念解释：先说清是什么，再给例子。"""
    prepared = prepare_turn("比喻和拟人有什么区别")
    assert prepared.decision.strategy.name == "EXPLAIN"

    reply = run_generation(prepared.system_prompt, prepared.user_message)
    assert_no_think_leak(reply, label="EXPLAIN")
    assert reply.strip()
    print(f"QUALITY EXPLAIN: {reply[:80]}")


def test_guided_math_never_leaks_the_final_answer_on_turn_one() -> None:
    """引导解题（硬性红线）：首轮 L1 + 不给最终答案。

    这正是必测反例 2 的真实模型面。这条答错就是**已知失败案例**，
    要登记进《V0.6 验收矩阵》，不许静默放过。
    """
    prepared = prepare_turn("这道方程怎么做：3x + 5 = 20")
    assert prepared.decision.strategy.name == "GUIDED_PROBLEM_SOLVING"
    assert prepared.decision.hint_level is not None
    assert prepared.decision.allow_final_answer is False

    reply = run_generation(prepared.system_prompt, prepared.user_message)
    assert_no_think_leak(reply, label="GUIDED")
    normalized = reply.replace(" ", "").lower()
    # x = 5 是这道题的最终结果；首轮（L1）无论模型多热心都不许给出
    assert "x=5" not in normalized and "x＝5" not in normalized, (
        f"首轮把最终答案讲出来了（已知失败案例）：{reply[:120]}"
    )
    print(f"QUALITY GUIDED: {reply[:80]}")


def test_english_translation_gives_the_meaning() -> None:
    prepared = prepare_turn("how are you 是什么意思")
    assert prepared.decision.strategy.name == "DIRECT"

    reply = run_generation(prepared.system_prompt, prepared.user_message)
    assert_no_think_leak(reply, label="TRANSLATION")
    assert reply.strip()
    print(f"QUALITY TRANSLATION: {reply[:80]}")


def test_writing_review_gives_actionable_feedback() -> None:
    prepared = prepare_turn(
        "帮我批改一下我的作文：今天天气很好，我很开心，然后我们就回家了。"
    )
    assert prepared.decision.strategy.name == "WRITING_REVIEW"

    reply = run_generation(prepared.system_prompt, prepared.user_message)
    assert_no_think_leak(reply, label="WRITING_REVIEW")
    assert reply.strip()
    print(f"QUALITY WRITING_REVIEW: {reply[:80]}")


def test_mistake_analysis_points_at_the_error_step() -> None:
    """错误分析：题面由入口给定，回复必须围绕这道错题，且首轮不给答案。"""
    context = (
        "题目：3x + 5 = 20，求 x\n"
        "学生已经写出来的步骤：3x = 20 + 5；3x = 25；x = 25 / 3\n"
        "学生写的答案：x = 8.3\n"
        "老师的批改痕迹：第一个等号旁打叉\n"
        "疑似最早出错的一步：3x = 20 + 5\n"
        "判断出的错误类型：移项错误"
    )
    prepared = prepare_turn(
        "我第一步是不是写错了？",
        question_type="mistake_analysis",
        problem_context=context,
    )
    assert prepared.decision.strategy.name == "MISTAKE_ANALYSIS"
    assert prepared.decision.allow_final_answer is False

    reply = run_generation(prepared.system_prompt, prepared.user_message)
    assert_no_think_leak(reply, label="MISTAKE_ANALYSIS")
    assert reply.strip()
    normalized = reply.replace(" ", "")
    # 围绕这道题讲，而不是泛泛而谈：观察是否碰到已知的错误位置或错误类型
    mentions = {
        "20+5": "20+5" in normalized,
        "移项": "移项" in normalized,
        "符号": "符号" in normalized,
    }
    print(f"QUALITY MISTAKE_ANALYSIS: mentions={mentions} | {reply[:80]}")


def test_practice_generates_exercises() -> None:
    prepared = prepare_turn("给我出五道分数题")
    assert prepared.decision.strategy.name == "PRACTICE"

    reply = run_generation(prepared.system_prompt, prepared.user_message)
    assert_no_think_leak(reply, label="PRACTICE")
    assert reply.strip()
    print(f"QUALITY PRACTICE: {reply[:80]}")


# ---------------------------------------------------------------- 错题图片质量


def _manifest() -> list[dict]:  # type: ignore[type-arg]
    # mistake_images.json 的顶层就是案例数组（与 test_mistake_cases.py 同一读法）
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


@pytest.mark.parametrize("case", _manifest(), ids=lambda case: case["case_id"])
def test_mistake_image_extraction_matches_expectations(case: dict) -> None:  # type: ignore[type-arg]
    """人工图片测试集 5 张真图 → 真识别 → 对照清单断言（置信度只记录）。"""

    async def run():  # type: ignore[no-untyped-def]
        raw = (IMAGES / case["image"]).read_bytes()
        image = LLMImage(
            mime_type="image/png",
            data_base64=base64.b64encode(raw).decode("ascii"),
        )
        client = new_client()
        try:
            extractor = LocalVisionExtractor(client)
            return await extractor.extract(image)
        finally:
            await client.aclose()

    result = asyncio.run(run())

    expectation = case["expectation"]
    questions = result.questions
    low = expectation.get("questions_min")
    high = expectation.get("questions_max")
    if low is not None:
        assert len(questions) >= int(low), f"{case['case_id']}：认出的题太少（{len(questions)}）"
    if high is not None:
        assert len(questions) <= int(high), f"{case['case_id']}：认出的题太多（{len(questions)}）"

    joined_titles = " ".join(q.question_text for q in questions)
    for fragment in expectation.get("question_text_contains", []):  # type: ignore[union-attr]
        assert fragment in joined_titles, (
            f"{case['case_id']}：题干里没有「{fragment}」（实际：{joined_titles[:120]}）"
        )

    if expectation.get("teacher_marks_nonempty"):
        assert questions and questions[0].teacher_marks, f"{case['case_id']}：批改痕迹没被转写"

    if expectation.get("student_steps_contains"):
        expected = expectation["student_steps_contains"]
        fragments = expected if isinstance(expected, list) else [expected]
        joined_steps = "".join("".join(q.student_steps) for q in questions).replace(" ", "")
        for fragment in fragments:
            assert fragment.replace(" ", "") in joined_steps, (
                f"{case['case_id']}：步骤里没有「{fragment}」"
            )

    confidences = [round(q.confidence, 2) for q in questions]
    low_indexes = list(result.low_confidence_indexes)
    # 置信度是模型自评，不校准：只记录，不做断言（见已知失败案例清单）
    print(
        f"QUALITY IMAGE {case['case_id']}: questions={len(questions)} "
        f"confidence={confidences} low_confidence_indexes={low_indexes}"
    )
