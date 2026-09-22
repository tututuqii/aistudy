"""思考内容过滤的自动测试。

覆盖两条路径：

- `strip_reasoning()`：整段过滤（非流式）；
- `StreamingReasoningFilter`：增量过滤（流式 SSE）。

最关键的一组是 `test_streaming_matches_batch_for_every_chunk_size`：把同一段文本
按**所有可能的切法**喂进增量过滤器，结果必须与整段过滤一致。标签被切在相邻两段
之间是流式最容易出事的地方，必须用穷举切法来证明它不会漏。
"""

from __future__ import annotations

import pytest

from app.llm.reasoning import StreamingReasoningFilter, strip_reasoning

# ------------------------------------------------------------------ 整段过滤


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("普通回答没有思考", "普通回答没有思考"),
        ("", ""),
        ("<think>思考</think>答案", "答案"),
        ("<thinking>思考</thinking>答案", "答案"),
        ("<THINK>思考</THINK>答案", "答案"),
        ("<Think>思考</Think>答案", "答案"),
        ("前言<think>思考</think>结论", "前言结论"),
        ("<think>思考</think>", ""),
        ("<think>没闭合的思考", ""),
        ("答案<think>没闭合的思考", "答案"),
        ("a < b 是数学不等式", "a < b 是数学不等式"),
        ("<think>一</think>中<think>二</think>间", "中间"),
        ("<thinking>一</thinking><think>二</think>只剩我", "只剩我"),
        # 只有闭标签不算思考块，应当原样保留
        ("</think>孤立的闭标签", "</think>孤立的闭标签"),
    ],
)
def test_strip_reasoning(raw: str, expected: str) -> None:
    assert strip_reasoning(raw) == expected


# ------------------------------------------------------------------ 增量过滤


def feed_in_chunks(text: str, size: int) -> tuple[str, bool]:
    """按固定长度切片喂入，返回 (累计输出, 结束时是否仍在思考块内)。"""
    reasoning_filter = StreamingReasoningFilter()
    out: list[str] = []
    for start in range(0, len(text), size):
        out.append(reasoning_filter.feed(text[start : start + size]))
    out.append(reasoning_filter.flush())
    return "".join(out), reasoning_filter.in_think


def test_plain_text_passes_through_immediately() -> None:
    reasoning_filter = StreamingReasoningFilter()

    assert reasoning_filter.feed("勾股定理") == "勾股定理"
    assert reasoning_filter.feed("是指") == "是指"
    assert reasoning_filter.flush() == ""


def test_complete_think_block_split_across_chunks_is_removed() -> None:
    reasoning_filter = StreamingReasoningFilter()

    # 开标签被切成两半
    assert reasoning_filter.feed("<thi") == ""
    assert reasoning_filter.feed("nk>我在思考") == ""
    assert reasoning_filter.feed("</thi") == ""
    assert reasoning_filter.feed("nk>答案是 2") == "答案是 2"
    assert reasoning_filter.flush() == ""


def test_no_think_content_leaks_at_any_boundary() -> None:
    """穷举切法：标签无论切在哪里都不能让思考内容漏出去。"""
    raw = "开头<think>内部思考内容</think>结尾"
    leaked = []

    for size in range(1, len(raw) + 1):
        output, still_in_think = feed_in_chunks(raw, size)
        if "思考" in output or still_in_think:
            leaked.append((size, output))

    assert leaked == [], f"以下切片长度会泄漏思考内容：{leaked}"


@pytest.mark.parametrize(
    "raw",
    [
        "无思考",
        "<think>思考</think>答案",
        "<thinking>思考</thinking>答案",
        "前言<think>思考</think>结论",
        "<think>没闭合的思考",
        "答案<think>没闭合的思考",
        "a < b 是数学不等式",
        "结尾是一个孤立的小于号 <",
        "半截标签 <thi",
        "半截闭标签 <think>思考</thi",
        "<think>一</think>中<think>二</think>间",
        "<THINK>大写</THINK>答案",
        "</think>孤立的闭标签",
        "多字节中文😀。<think>思考😀</think>答案😀",
    ],
)
def test_streaming_matches_batch_for_every_chunk_size(raw: str) -> None:
    """对每一种切片长度，流式结果都必须等于整段过滤结果。"""
    expected = strip_reasoning(raw)

    for size in range(1, len(raw) + 2):
        output, still_in_think = feed_in_chunks(raw, size)
        assert output.strip() == expected, f"切片长度 {size} 结果不一致"
        if still_in_think:
            # 结束时仍在思考块内是合法状态（未闭合的思考块），但只可能发生在
            # 原文确实出现过开标签的情况下
            assert "<think" in raw.lower() or "<thinking" in raw.lower()


def test_unclosed_think_block_swallows_everything_after_it() -> None:
    reasoning_filter = StreamingReasoningFilter()

    assert reasoning_filter.feed("答案") == "答案"
    assert reasoning_filter.feed("<think>开始跑偏") == ""
    assert reasoning_filter.feed("越跑越远") == ""
    assert reasoning_filter.flush() == ""
    assert reasoning_filter.in_think is True


def test_trailing_partial_tag_is_released_on_flush() -> None:
    """流结束时残留的"半截标签"是正文，必须吐出来，不能被吞掉。"""
    reasoning_filter = StreamingReasoningFilter()

    assert reasoning_filter.feed("答案是 <") == "答案是 "
    assert reasoning_filter.flush() == "<"


def test_less_than_sign_mid_text_is_not_held_back() -> None:
    reasoning_filter = StreamingReasoningFilter()

    assert reasoning_filter.feed("如果 a < b") == "如果 a < b"


def test_empty_chunks_are_ignored() -> None:
    reasoning_filter = StreamingReasoningFilter()

    assert reasoning_filter.feed("") == ""
    assert reasoning_filter.feed("答案") == "答案"
    assert reasoning_filter.feed("") == ""
    assert reasoning_filter.flush() == ""


def test_flush_is_idempotent() -> None:
    """`feed()` 已经把正文全部下发了，`flush()` 不应重复吐出。"""
    reasoning_filter = StreamingReasoningFilter()

    assert reasoning_filter.feed("答案") == "答案"
    assert reasoning_filter.flush() == ""
    assert reasoning_filter.flush() == ""
