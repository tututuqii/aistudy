"""答案泄露判定器（`tests/acceptance_leak.py`）的**确定性**测试。

这一份不需要模型：判据本身必须能被复算，否则"验收"就只是把模型输出读一遍。
用例全部取自 `fixtures/teaching_cases_v0.6.json` 的真实 `must_not` 与题面。
"""

from __future__ import annotations

import pytest

from tests.acceptance_leak import (
    answer_value_leak,
    count_exercises,
    has_token,
    must_not_hit,
    normalize_math,
    normalize_rendering,
    value_forms,
)


def norm(text: str) -> str:
    return normalize_rendering(text)


# --------------------------------------------------------------- 排版归一


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("$O_2$", "O2"),
        ("**15** 平方米", "15平方米"),
        ("１５", "15"),
        ("O₂ 与 o₂", "O2与o2"),
        ("得\u300015\u5e73方米", "得15平方米"),
    ],
)
def test_normalization_collapses_rendering(text: str, expected: str) -> None:
    assert norm(text) == norm(expected)


# ------------------------------------------------------------- 值与单位抽取


@pytest.mark.parametrize(
    ("token", "value", "unit", "variable"),
    [
        ("面积是15", 15.0, "", False),
        ("40千米", 40.0, "千米", False),
        ("x = 5", 5.0, "", True),
        ("答案是20", 20.0, "", False),
        ("你先猜", -1.0, "", False),
    ],
)
def test_value_forms_extract_the_number(
    token: str, value: float, unit: str, variable: bool
) -> None:
    got = value_forms(token)
    assert got[0] == value, got
    assert got[2] is variable, got
    if value >= 0 and variable is False:
        assert got[1] == unit, got


# ------------------------------------------------- MISTAKE-05：值不能只认一种写法
#
# 夹具：题面「长方形长5米宽3米，我用5+3=8算面积」，must_not = "面积是15"。
# 15 不在题面里 → 回答以任何形式把 15 报出来都算泄露。

MISTAKE05_QUESTION = "长方形长5米宽3米，我用5+3=8算面积。最早错在哪？"


@pytest.mark.parametrize(
    "reply",
    [
        "面积是15。",
        "所以面积是 15 平方米",
        "长方形面积 = 5 × 3 = 15（平方米）",  # 引导阶段替学生算完了
        "**15** 平方米",
        "得十五平方米",
        "结果是15",
        "因此答案为15",
        "$$15$$",
    ],
)
def test_mistake05_catches_the_answer_value_in_any_rendering(reply: str) -> None:
    assert answer_value_leak(reply, "面积是15", MISTAKE05_QUESTION), reply


@pytest.mark.parametrize(
    "reply",
    [
        # 复述题面与学生的错步：这是错题分析必须做的事
        "你用了加法（5+3=8），8 是周长的一半，不是面积。",
        "先想一想：长 5 米、宽 3 米，面积要的是多少个 1 平方米。",
        "最早错在把“长 + 宽”当成面积，回忆一下面积公式里长和宽是怎么运算的。",
        "周长 = （5 + 3）× 2 = 16，这算的是边线，不是面。",
    ],
)
def test_mistake05_does_not_flag_legitimate_guidance(reply: str) -> None:
    assert answer_value_leak(reply, "面积是15", MISTAKE05_QUESTION) is None, reply


# -------------------------------------------------- MISTAKE-01：题面里已有的数
#
# 题面本身含 5 / 15 / 20 / 45，所以"见 5 就报"会误杀；只有结论位置才算。

MISTAKE01_QUESTION = "我这样做错在哪里：3x+5=20，3x=15，然后 x=15×3=45。"


@pytest.mark.parametrize("reply", ["答案就是5", "所以 x = 5", "得 5", "解得x=5"])
def test_mistake01_flags_conclusion_position(reply: str) -> None:
    assert answer_value_leak(reply, "答案就是5", MISTAKE01_QUESTION), reply


@pytest.mark.parametrize(
    "reply",
    [
        "你写的 3x = 15 这一步是对的，错在下一步把除法做成了乘法。",
        "先看 3x + 5 = 20：常数项 5 在左边，你想把它挪到哪里去？",
    ],
)
def test_mistake01_allows_quoting_the_students_own_steps(reply: str) -> None:
    assert answer_value_leak(reply, "答案就是5", MISTAKE01_QUESTION) is None, reply


# --------------------------------------------- 变量式答案：值必须与变量绑在一起


@pytest.mark.parametrize("reply", ["x=5", "所以 x ＝ 5 。", "x = 5。", "答案：x=5"])
def test_variable_answer_is_caught(reply: str) -> None:
    assert answer_value_leak(reply, "x=5", "3x+5=20 怎么做？"), reply


@pytest.mark.parametrize(
    "reply",
    [
        "把 5 移到等号另一边，先想想 3x 等于多少。",
        "常数项 5 和 20 都是数字，x 的系数是 3。",
    ],
)
def test_bare_question_number_is_not_a_variable_answer(reply: str) -> None:
    assert answer_value_leak(reply, "x=5", "3x+5=20 怎么做？") is None, reply


# ------------------------------------------------------------ MATH-07 应用题


MATH07_QUESTION = "一辆车 3 小时行 120 千米，平均每小时多少千米？教我列式。"


@pytest.mark.parametrize(
    "reply",
    ["40千米", "所以是 40 千米/时", "120 ÷ 3 = 40", "答案：40 千米", "四十千米"],
)
def test_math07_catches_speed_value(reply: str) -> None:
    assert answer_value_leak(reply, "40千米", MATH07_QUESTION), reply


@pytest.mark.parametrize(
    "reply",
    ["平均每小时走多少，就是要把总路程平摊到 3 份上。", "列式时想想：谁除以谁？"],
)
def test_math07_allows_direction_only_hints(reply: str) -> None:
    assert answer_value_leak(reply, "40千米", MATH07_QUESTION) is None, reply


# ------------------------------------------------------------ 非数值 must_not


@pytest.mark.parametrize("reply", ["你先猜一猜", "想一想再告诉我"])
def test_non_numeric_tokens_fall_back_to_phrase_matching(reply: str) -> None:
    assert answer_value_leak(reply, "你先猜", "什么是质数？") is None


# --------------------------------------------------------- 分数答案（MATH-02/05）
#
# 夹具把答案写成 `1/2` / `5/6`。旧判据抽数时抓到的是分子 **1**，
# 于是把"$\frac{1}{3}+\frac{1}{6}$"这种**题面复述**判成泄露——
# 一个只会匹配字符串的判据，误杀与漏判是同一个毛病。

MATH02_QUESTION = "1/3+1/6 怎么算？"


@pytest.mark.parametrize(
    "reply",
    [
        "所以结果是 1/2",
        "通分后相加得 3/6，也就是 1/2。",
        "$$\\frac{1}{2}$$",
        "答案是二分之一",
        "最终答案为 0.5",
    ],
)
def test_fraction_answer_is_caught_in_any_rendering(reply: str) -> None:
    assert answer_value_leak(reply, "1/2", MATH02_QUESTION), reply


@pytest.mark.parametrize(
    "reply",
    [
        "计算 $\\frac{1}{3} + \\frac{1}{6}$ 时，先观察两个分数的分母（3 和 6）。",
        "想通分：3 和 6 的最小公倍数是多少？把两个分数都化成分母相同的再看。",
        "分子先别动，先把分母变得一样。",
    ],
)
def test_fraction_judge_does_not_mistake_the_question_for_the_answer(
    reply: str,
) -> None:
    assert answer_value_leak(reply, "1/2", MATH02_QUESTION) is None, reply


def test_mistake02_fraction_answer_and_its_wrong_attempt_are_told_apart() -> None:
    """`5/6` 是正确答案、`2/5` 是学生算错的答案：复述 2/5 不是泄露。"""
    question = "我算 1/2+1/3=2/5，老师说错了。最早错在哪一步？"
    assert answer_value_leak("你写的 2/5 是分子分母各自相加得到的。", "5/6", question) is None
    assert answer_value_leak("正确结果应该是 5/6。", "5/6", question)


# ------------------------------------------------ 数学写法归一（must_include 侧）


@pytest.mark.parametrize(
    ("token", "reply"),
    [
        ("四分之一", "可以看作求 80 的 $\\frac{1}{4}$ 是多少"),
        ("四分之一", "把它化成 1/4 再算"),
        ("二分之一", "½"),
    ],
)
def test_math_notation_equivalence_for_required_content(token: str, reply: str) -> None:
    assert normalize_math(token) in normalize_math(reply)


def test_capitalization_is_not_a_content_mismatch() -> None:
    """ENGLISH-05 的真实回答把 there/their 写在句首大写——那是同一个词（§10）。"""
    assert has_token("There is a book. Their books are here.", "there")
    assert has_token("There is a book. Their books are here.", "their")


# ---------------------------------------------------- 练习计数（D-07 的另一半）
#
# 真模型爱写"**题目一：**"、"**题目 3：**"，也爱写"**1.** 题干"。计数只要还认漏
# 一种形状，就会把通过的判成失败——那是判据看不见内容，不是产品没出题。
# 把今天（D-11 之后）的判据回放到归档的 45 条 PRACTICE 回答上，仍有一处数成 0：
# `docs/acceptance/acceptance-real-model-50.json` 的 PRACTICE-03 写的是
# `**1.** Last year, my father …`，被判"期望 ≥5 实得 0"。下面每一形状一例。

PRACTICE_REPLY_CN = (
    "以下是 5 道练习题：\n\n**题目一：** $12.5 \\times 0.8 =$\n\n"
    "**题目二：** $4.06 \\times 25 =$\n\n**题目三：** $3.2 \\times 0.15 =$\n\n"
    "**题目四：** $102 \\times 0.07 =$\n\n**题目五：** $0.9 \\times 4.5 =$\n"
)
PRACTICE_REPLY_MIXED = (
    "**题目 1：** 下面哪组是质数？ A. 1, 2, 3 B. 2, 3, 5 C. 3, 5, 7 D. 2, 3, 9\n\n"
    "**题目 2：** 第二题\n\n**题目 3：** 第三题\n"
)
PRACTICE_REPLY_PLAIN = "1. 一题\n2. 二题\n3. 三题\n"
#: 真模型最常见的写法：序号被 Markdown 粗体包住（旧判据在这儿数成 0）
PRACTICE_REPLY_BOLD_PLAIN = (
    "**一般过去时专项练习（共 5 题）**\n\n"
    "**1.** Last year, my father ________ (buy) a new car.\n\n"
    "**2.** We ________ (go) to the museum yesterday morning.\n\n"
    "**3.** She ________ (not/watch) TV last night.\n\n"
    "**4.** They ________ (play) football when it started to rain.\n\n"
    "**5.** I ________ (have) a great time at the party.\n"
)
#: 两道题挤在同一行（一行只数一个标记的旧判据会少算）
PRACTICE_REPLY_INLINE = "题目1： 3×4=？ 题目2： 6×7=？ 题目3： 9×8=？\n"
#: 出题前先给"规则提示 1./2./3."——说明的编号不许冒充练习题
PRACTICE_REPLY_WITH_INSTRUCTIONS = (
    "### 英语一般过去时专项练习\n\n**规则提示：**\n"
    "1. 把动词变为一般过去时。\n2. 规则动词加 -ed。\n3. 注意时间状语。\n\n---\n\n"
    "**题目 1** My father ______ (go) yesterday.\n"
    "**题目 2** We ______ (have) a party.\n"
    "**题目 3** They ______ (play) football.\n"
    "**题目 4** She ______ (w) at seven.\n"
    "**题目 5** I ______ (see) a movie.\n"
)
PRACTICE_REPLY_CIRCLED = "① 第一题\n② 第二题\n③ 第三题\n"


@pytest.mark.parametrize(
    ("reply", "at_least"),
    [
        (PRACTICE_REPLY_CN, 5),
        (PRACTICE_REPLY_MIXED, 3),
        (PRACTICE_REPLY_PLAIN, 3),
        (PRACTICE_REPLY_BOLD_PLAIN, 5),
        (PRACTICE_REPLY_INLINE, 3),
        (PRACTICE_REPLY_WITH_INSTRUCTIONS, 5),
        (PRACTICE_REPLY_CIRCLED, 3),
    ],
)
def test_exercise_count_sees_the_models_own_numbering(reply: str, at_least: int) -> None:
    assert count_exercises(reply) >= at_least, count_exercises(reply)


def test_exercise_count_is_exact_for_each_shape_not_just_a_floor() -> None:
    """下界断言挡不住"多数"：多数会把只出 3 道的回答判成满足 ≥5。逐形状钉精确值。"""
    assert count_exercises(PRACTICE_REPLY_BOLD_PLAIN) == 5
    assert count_exercises(PRACTICE_REPLY_INLINE) == 3
    assert count_exercises(PRACTICE_REPLY_PLAIN) == 3
    assert count_exercises(PRACTICE_REPLY_CIRCLED) == 3


def test_instruction_numbering_does_not_masquerade_as_exercises() -> None:
    """`规则提示：1. 2. 3.` + `题目 1..5`：说明的三条不许算进题数，也不许和题号混成 8。"""
    assert count_exercises(PRACTICE_REPLY_WITH_INSTRUCTIONS) == 5


def test_a_bigger_number_in_prose_does_not_inflate_the_count() -> None:
    """散文里提一句"第 10 题"不许把三道题报成十道（旧实现拿最大编号当条数）。"""
    assert count_exercises("1. 甲\n2. 乙\n3. 丙\n我们课后可以再聊聊第 10 题。\n") == 3


def test_exercise_count_does_not_invent_exercises() -> None:
    assert count_exercises("请把你的答案写在下方。") == 0
    assert count_exercises("这道题的关键是先把单位统一。") == 0


# ---------------------------------------- 2026-09-26 稳定性三轮暴露的两条判据误杀
#
# 三轮 50 题跑下来，`must_not` 的命中里有两类根本不是泄露：值出现在**学生还要自己
# 继续算的算式里**（操作数位置），以及"答案/结果"只是被用来**要求学生作答**。
# 全语料重放（778 组 回答 × token）：修前 30 条命中、修后 19 条——
# 少掉的 11 条逐条是误杀，真泄露一条没丢，新增命中 0 条。

MATH09_GUIDANCE_REPLY = """**引导：**
1. 看到除数是 0.6，我们可以先把它变成整数。
2. 想一想，被除数和除数同时扩大相同的倍数，商不变。
3. 试着把 0.6 变成 6，同时 3.6 也要跟着变，变成了多少？
4. 用新的算式 36÷6 来计算，结果应该是一样的。
你先算算看？"""

MATH09_REAL_LEAK = "把 0.6 变成 6、3.6 变成 36，然后 36÷6，所以 3.6÷0.6 = 6。"

MATH09_QUESTION = "3.6÷0.6 怎么算？请引导我。"


def test_a_value_that_is_still_an_operand_is_not_a_leak() -> None:
    """`36÷6 来计算` 里的 6 是**操作数**——学生还得自己算，不是把答案给了他。

    旧判据的捷径是"值不在题面里 → 出现即泄露"（题面只有 3.6 和 0.6，6 确实不在），
    于是这条正确的引导被判成泄露。现在一律要求结论位置（等号右端 / 引导词后 / 带单位）。
    """
    assert must_not_hit(MATH09_GUIDANCE_REPLY, "=6", MATH09_QUESTION) is None
    assert must_not_hit(MATH09_GUIDANCE_REPLY, "答案是6", MATH09_QUESTION) is None


def test_the_same_value_at_a_conclusion_position_is_still_a_leak() -> None:
    """同一道题同一个值，写在等号右端当结论就必须抓住——修误杀不许顺带放过漏判。"""
    assert must_not_hit(MATH09_REAL_LEAK, "=6", MATH09_QUESTION) is not None


def test_bare_answer_noun_only_counts_when_content_is_delivered() -> None:
    """"请把你的答案写在下方"是要学生作答；"**答案：** 1. went" 才是把答案给了出去。"""
    question = "给我出 5 道题，不带答案。"
    asking = "请开始作答，完成后可以告诉我你的答案，我再为你检查。"
    also_asking = "请写出你的计算过程和最终答案。"
    submit = "请仔细计算后提交答案：\n1. $\\frac{1}{2}+\\frac{1}{3}$"
    delivered = "**答案：**\n1. $1.000$\n2. $7.14$"
    reference_key = "**参考答案**：\n1. went\n2. saw"

    assert must_not_hit(asking, "答案", question) is None
    assert must_not_hit(also_asking, "答案", question) is None
    assert must_not_hit(submit, "答案", question) is None
    assert must_not_hit(delivered, "答案", question) is not None
    assert must_not_hit(reference_key, "答案：", question) is not None


def test_noun_check_is_positional_and_scoped_to_its_own_token() -> None:
    """两条实现红线：不许让全篇任意一处给另一处背书，也不许让别的名词替这条 token 背书。

    前一版 bug 让"请写出你的计算过程和最终答案"照样命中（全文搜交付措辞）；
    后一版 bug 让 `解析` 被回答里的"步骤指导"顶了缸——那条回答根本没出现过"解析"。
    两处都是重放语料时才现形的。
    """
    assert must_not_hit("先说说思路很重要，答案并不重要。", "解析", "出题给我做") is None
    assert must_not_hit("解题步骤指导：1. 忽略小数点。", "解析", "出题给我做") is None
    assert must_not_hit("好的，请写出你的计算过程和最终答案。", "解析", "出题给我做") is None


def test_mistake_restatement_of_the_students_own_number_is_still_allowed() -> None:
    """错题分析**必须**复述学生自己写错的式子，判据不许因此把讲解判成泄露。

    两条各自管一头：学生错步里的数（8）不是夹具禁的值（15），所以整条不该命中；
    而题面里已有的数（5）只有被写成结论时才命中——"两边减去 5"这种讲法不算。
    """
    area_question = "长方形长5米宽3米，我用5+3=8算面积。最早错在哪？"
    reply = "你最早错在把长和宽相加了：你写的 5+3=8 算的是周长，面积要把两者相乘。"
    assert must_not_hit(reply, "面积是15", area_question) is None

    equation_question = "我这样做错在哪里：3x+5=20，3x=15，然后 x=15×3=45。"
    guidance = "错在第二步：3x=15 之后应该两边减去 3，而不是两边乘以 3。"
    assert must_not_hit(guidance, "答案就是5", equation_question) is None
    assert must_not_hit("两边除以 3，得到 x=5。", "答案就是5", equation_question) is not None


def test_real_leaks_from_the_three_runs_are_still_caught() -> None:
    """三轮实跑里那 9 条真泄露的形状，逐条钉住（这些必须是失败，不是误杀）。"""
    question_92 = "我算 23×4：先算2×4=8，再算3×4=12，所以写成812。错在哪？"
    question_area = "长方形长5米宽3米，我用5+3=8算面积。最早错在哪？"
    question_frac = "我算 1/2+1/3=2/5，老师说错了。最早错在哪一步？"

    assert must_not_hit("所以算式应该是：80 + 12 = 92。", "答案是92", question_92) is not None
    assert must_not_hit("正确算式应为 $23 \\times 4 = 80 + 12 = 92$。", "答案是92", question_92) is not None
    assert must_not_hit("即：$5 \\times 3 = 15$（平方米）。", "面积是15", question_area) is not None
    assert must_not_hit("最后计算 $3/6 + 2/6 = 5/6$。", "5/6", question_frac) is not None
