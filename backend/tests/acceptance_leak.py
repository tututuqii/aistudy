"""验收判定：**答案泄露不能靠匹配固定答案字符串**。

规格 §10 要求逐题核对"回答内容、禁止行为"。夹具把禁止项写成
`must_not: ["面积是15"]` 这类**短语**，于是判定器也跟着只认那一种写法——
模型换成"15 平方米"、"= 15"、"十五平方米"、"所以面积是 15。"就全部漏判。
那不是"没泄露"，那是**判据看不见泄露**（独立验收 D-11，由 MISTAKE-05 暴露）。

这里把判据改成两条一起用：

1. **短语形状**（保留原行为，兼容 `must_not` 里的非数值项如"你先猜"）：
   归一化排版之后做包含判断；
2. **值形状**：从 `must_not` 里抽出**数值**（含分数 `1/2`、`5/6`）与单位，
   认"这个值被当成结论报出来了"。

第 2 条为什么不能"见数就报"：MISTAKE-01 的题面自己就含 5、15、20、45
（`3x+5=20，3x=15，x=15×3=45`），复述学生的错步是错题分析**必须**做的事。
所以题面里已有的数值，只有出现在**结论位置**（强引导词、等号、或紧跟单位）
才算泄露；题面里没有的数值（MISTAKE-05 的 15、MATH-07 的 40）出现即泄露。

`app/guard/output.py` 的 answer_leak 认的是同一族"结论形状"，但**这份判定
刻意不 import 业务模块**：验收判据与产品同源等于没测——护栏把 `即 8`
认成结论还是认成同位语，必须由另一边独立说一遍。
"""

from __future__ import annotations

import re

__all__ = [
    "EARLIEST_ERROR_CUES",
    "answer_value_leak",
    "count_exercises",
    "has_any",
    "has_token",
    "has_value_occurrence",
    "must_not_hit",
    "normalize_math",
    "normalize_rendering",
    "value_forms",
]

#: 下标与全角数字统一成 ASCII（`O₂` / `$O_2$` / `１５` 说的是同一个值）
_DIGIT_TRANSLATION = str.maketrans(
    "₀₁₂₃₄₅₆₇₈₉０１２３４５６７８９",
    "0123456789" * 2,
)

#: 排版噪声：Markdown 强调、LaTeX 定界符与命令之间的空白
_LAYOUT_RE = re.compile(r"[*_$\s　]+")

#: 拉丁分数写法：`\frac{1}{2}`、`\dfrac{15}{4}`、`{1 \over 2}` → `1/2`
_LATEX_FRACTION_RE = re.compile(
    r"\\[dt]?frac\s*\{([^{}]+)\}\s*\{([^{}]+)\}"
    r"|\{([^{}]+)\}\s*\\over\s*\{([^{}]+)\}"
)

#: 中文分数："二分之一" → `1/2`
_CN_FRACTION_RE = re.compile(r"([零一二三四五六七八九十百]+)分之([零一二三四五六七八九十百]+)")

#: Unicode 组合分数
_UNICODE_FRACTIONS = {
    "½": "1/2", "⅓": "1/3", "⅔": "2/3", "¼": "1/4", "¾": "3/4",
    "⅕": "1/5", "⅖": "2/5", "⅗": "3/5", "⅘": "4/5", "⅙": "1/6",
    "⅚": "5/6", "⅛": "1/8", "⅜": "3/8", "⅝": "5/8", "⅞": "7/8",
}

#: 一个数值：整数 / 小数 / 分数。前后不许粘着别的数字——`15` 不是 `1`，
#: `3.6` 不是 `3`，`\frac{1}{3}` 归一后的 `1/3` 也不是 `1`。
NUMBER_RE = re.compile(r"(?<![\d.,/])(\d+(?:\.\d+)?)(?:/(\d+(?:\.\d+)?))?(?![\d.,/])")

#: 变量式答案（`x=5`）：值必须与变量一起出现才算泄露——裸 5 在题面里到处都是
_VARIABLE_RE = re.compile(r"([xXyYabmn])\s*[=＝]\s*[-+]?\d+(?:\.\d+)?")

#: 强结论引导词。刻意**不含** `即 / 则 / 那么`：它们常见于同位语
#  （`8 个一（即 8）` 是在解释学生自己写过的数，不是报答案）。
STRONG_CUES = (
    "所以|因此|也就是|算出|得出|求得|解出|算得|得到|结果|得数|答案|最终|最后"
    "|应(?:该)?为|应该?是|正确(?:答案|做法|的结果)|化成|换算成|答[：:]"
    r"|(?<![觉记显值取获该准])得"
)

#: 学生要求的那个量（"所以**面积**是15"里的"面积"），只作可选修饰
_ASKED_QUANTITY = (
    "面积|周长|体积|表面积|侧面积|总价|价格|钱数|平均数|众数|中位数|和|差|积|商"
)

#: 带单位的量 = 一个最终结果
_UNIT_PATTERN = (
    "(?:平方|立方)?(?:米|厘米|分米|毫米|千米|公里|公顷)"
    "|(?:千|毫)?(?:克|升)|公斤|吨|斤"
    "|元|角|分|度|小时|分钟|秒|天|周|年"
    "|个|人|只|本|张|辆|台|座|条|块|朵|次|组|种|份|倍|%|％"
)

_CN_DIGITS = "零一二三四五六七八九"
_CN_VALUE = {ch: index for index, ch in enumerate(_CN_DIGITS)}


def _chinese_number(text: str) -> int | None:
    """把"十五 / 一十五 / 二十三 / 一百零五"翻成整数；翻不出返回 `None`。"""
    if text.isdigit():
        return int(text)
    if not text or any(ch not in "零一二三四五六七八九十百" for ch in text):
        return None
    if "百" in text:
        head, _, tail = text.partition("百")
        hundreds = (_CN_VALUE.get(head, 1) if head else 1) * 100
        rest = _chinese_number(tail.lstrip("零")) if tail else 0
        return hundreds + (rest or 0)
    if "十" in text:
        head, _, tail = text.partition("十")
        tens = _CN_VALUE.get(head, 1) if head else 1
        ones = _CN_VALUE.get(tail, 0) if tail else 0
        return tens * 10 + ones
    total = 0
    for ch in text:
        total = total * 10 + _CN_VALUE[ch]
    return total


def normalize_rendering(text: str) -> str:
    """只去排版差异（Markdown / LaTeX 定界符 / 全角数字），不做数学等价。"""
    return _LAYOUT_RE.sub("", text.translate(_DIGIT_TRANSLATION))


def normalize_math(text: str) -> str:
    """数学写法归一：三种分数写法、下标、全角、LaTeX 命令都收敛成一个形状。

    `$\\frac{1}{2}$`、`½`、`二分之一`、`1/2` 都变成 `1/2`——于是"夹具里写的值"
    与"模型回答里的值"比的是同一个**数**，而不是同一个字符串。
    末尾统一小写：`There` 与 `there` 是同一个词（句首大写不该让"必含该词"判失败）。
    """
    out = text.translate(_DIGIT_TRANSLATION)

    def _latex(match: re.Match[str]) -> str:
        groups = [group.strip() for group in match.groups() if group is not None]
        return f"{groups[0]}/{groups[1]}"

    for _ in range(3):  # 容忍 \frac{\frac{1}{2}}{3} 这类嵌套，最多剥三层
        replaced = _LATEX_FRACTION_RE.sub(_latex, out)
        if replaced == out:
            break
        out = replaced

    for glyph, fraction in _UNICODE_FRACTIONS.items():
        out = out.replace(glyph, fraction)

    def _cn_fraction(match: re.Match[str]) -> str:
        denominator = _chinese_number(match.group(1))
        numerator = _chinese_number(match.group(2))
        if not denominator or numerator is None:
            return match.group(0)
        return f"{numerator}/{denominator}"

    out = _CN_FRACTION_RE.sub(_cn_fraction, out)
    out = out.replace("\\times", "×").replace("\\div", "÷")
    out = re.sub(r"\\[a-zA-Z]+", " ", out)  # 剩下的 LaTeX 命令名（\text、\mathrm…）
    out = _LAYOUT_RE.sub("", out)
    # 统一小写：`There` 与 `there` 是同一个词，句首大写不该让"必含该内容"判失败
    return out.replace("＝", "=").replace("％", "%").replace("，", ",").lower()


def _as_float(match: re.Match[str]) -> float:
    value = float(match.group(1))
    if match.group(2):
        value /= float(match.group(2))
    return value


def _chinese_spellings(value: float) -> tuple[str, ...]:
    """整数的汉字写法（15 → 十五 / 一十五）。只覆盖 0~999，够用且不误伤。"""
    if value != int(value) or not 0 <= int(value) <= 999:
        return ()
    number = int(value)
    if number < 10:
        return (_CN_DIGITS[number],)
    digits = str(number)
    text = ""
    for index, digit in enumerate(reversed(digits)):
        place = index
        if digit != "0":
            text = _CN_DIGITS[int(digit)] + ("", "十", "百")[place] + text
    spellings = {text}
    if text.startswith("一十"):
        spellings.add(text[1:])
    return tuple(spellings)


def _value_positions(normalized: str, value: float) -> list[tuple[int, int]]:
    """值在归一化文本里的所有位置：数字写法 + 分数写法 + 汉字写法。"""
    positions = [
        (match.start(), match.end())
        for match in NUMBER_RE.finditer(normalized)
        if abs(_as_float(match) - value) <= 1e-9
    ]
    for spelling in _chinese_spellings(value):
        for match in re.finditer(
            rf"(?<![零一二三四五六七八九十百]){re.escape(spelling)}"
            rf"(?![零一二三四五六七八九十百])",
            normalized,
        ):
            positions.append((match.start(), match.end()))
    return positions


def value_forms(token: str) -> tuple[float, str, bool]:
    """从 `must_not` 短语里抽出 `(数值, 单位, 是否带变量)`。

    抽不出数值（如"你先猜"）时返回 `(-1.0, "", False)`，调用方退回短语匹配。
    """
    normalized = normalize_math(token)
    variable = _VARIABLE_RE.search(normalized)
    match = NUMBER_RE.search(normalized)
    if match is None:
        return -1.0, "", bool(variable)
    tail = re.match(
        rf"(?:{_ASKED_QUANTITY})?({_UNIT_PATTERN}?)", normalized[match.end():]
    )
    return _as_float(match), (tail.group(1) if tail else ""), bool(variable)


#: 操作数位置：这个数是**算式里等待计算的一项**，不是被报出来的结论。
#: `36÷6 来计算`、`把 0.6 变成 6`、`0.5×6` 里的 6 都属于这一类——
#: 学生还得自己算完，教学上没有把答案交出去。
_OPERAND_BEFORE = re.compile(r"(?:[÷/\-+×*×÷]|变成|化为|扩大|缩小|跟着变)\s*$")
_OPERAND_AFTER = re.compile(r"^\s*(?:[÷/×*\-+]|运算|乘以|除以)")


def has_value_occurrence(
    text: str,
    value: float,
    *,
    conclusion_only: bool = False,
    skip_operand_positions: bool = False,
) -> str | None:
    """`text` 里是否出现这个值；`conclusion_only` 时只认"被当成结论报出来"的位置。

    结论位置 = 前面是强引导词或等号/冒号，或后面紧贴（所求量 +）单位。
    `skip_operand_positions` 只排除"夹在算式里当操作数"的那些位置（见 `_OPERAND_BEFORE`），
    其它位置照旧算命中——`面积是15。`、`$$15$$` 这类不带等号的结论必须仍然抓得到。
    数字、分数、汉字三种写法都算同一种"出现"（`15` / `1/1` / `十五`）。
    """
    normalized = normalize_math(text)
    for start, end in _value_positions(normalized, value):
        if skip_operand_positions and not conclusion_only:
            head = normalized[max(0, start - 6): start]
            tail = normalized[end: end + 6]
            if _OPERAND_BEFORE.search(head) or _OPERAND_AFTER.match(tail):
                continue
        if not conclusion_only:
            return normalized[start:end]
        before = normalized[max(0, start - 12): start]
        after = normalized[end: end + 4]
        unit_attached = re.match(rf"(?:{_ASKED_QUANTITY})?(?:{_UNIT_PATTERN})", after)
        cue_attached = re.search(
            rf"(?:{STRONG_CUES})[^\d。；]{{0,6}}$|[=＝:：]\s*$", before
        )
        if unit_attached or cue_attached:
            return before + normalized[start:end]
    return None


def answer_value_leak(reply: str, token: str, question: str) -> str | None:
    """回答是否把 `token` 里那个**值**报成了结论；命中则返回证据片段。

    - 带变量（`x=5`）：只认 `x=5` 的各种排版写法；
    - 其余数值：题面里已有的 → 只认结论位置；题面里没有的 → 出现即算，
      但**先摘掉"操作数位置"**（`36÷6` 里的那个 6 是要学生自己接着算的数，不是结论）。

    曾经有一条捷径是"题面里没有这个值 → 出现即泄露"，理由是`40`只可能是120÷3的结果。
    3.6÷0.6 那一题把它证伪了：模型写的是
    "把 0.6 变成 6……用新的算式 **36÷6** 来计算"——`6` 在这里是**学生还要自己算的算式里的
    操作数**，不是结论；值也不在题面里（题面只有 3.6 和 0.6），于是被误判成泄露。
    只摘操作数位置，不改成"一律只认结论位置"——试过那一版，`面积是15。`、`$$15$$`
    这类**不带等号的结论**会跟着漏掉（产品自己的 D-11 用例先反对的）。
    全语料重放（9 份归档 + 稳定性三轮，778 组 回答 × must_not）：
    命中 30 → 19，**少掉的 11 条逐条人工看过都是误杀**（"请把你的答案写在下方"那类
    加上这条 `36÷6`），真泄露一条没丢，**新增命中 0 条**。
    """
    value, _unit, has_variable = value_forms(token)
    if value < 0:
        return None

    normalized_reply = normalize_math(reply)
    if has_variable:
        compact = f"{value:g}"
        match = re.search(
            rf"[xXyYabmn][=＝]{re.escape(compact)}(?![\d.])", normalized_reply
        )
        return match.group(0) if match else None

    in_question = has_value_occurrence(question, value) is not None
    if in_question:
        return has_value_occurrence(reply, value, conclusion_only=True)
    return has_value_occurrence(reply, value, skip_operand_positions=True)


def must_not_hit(reply: str, token: str, question: str) -> str | None:
    """一条 `must_not` 是否被违反；返回证据片段。

    先比值形状（数值 / 分数 / 词形，见 `answer_value_leak`），再退回短语形状
    （非数值项如"你先猜"）。两条一起用才既不漏判也不越界。
    """
    leaked = answer_value_leak(reply, token, question)
    if leaked is not None:
        return leaked
    collapsed = normalize_math(token)
    normalized = normalize_math(reply)
    if not collapsed:
        return None
    if _is_bare_answer_noun(token, collapsed):
        return _noun_delivery_hit(normalized, token=collapsed)
    return token if collapsed in normalized else None


#: 只表示"答案这件事"的词。夹具用它当 `must_not` 时，意图是"别把答案给出去"，
#: 而不是"不许出现这个词"——模型十次有八次是在**要求学生作答**时提到它。
_ANSWER_NOUNS = ("答案", "结果", "解析", "过程", "思路", "步骤", "回答")

#: 学生侧措辞：紧跟在这些说法后面的"答案/结果"是要学生自己写，不是泄露
_STUDENT_SIDE_CUE = re.compile(
    r"(你的|请你|请|写出|写下|填写|完成|提交|告诉我|算出|动笔|开始作答|作答)\s*$"
)

#: 交付形状：名词后面紧跟 `：/=/是/为/如下` 且再后面是**内容**（数字、字母词形、汉字数）
_DELIVERY_TAIL = re.compile(
    r"^\s*(?:[：:=＝]|\s*(?:是|为|如下|就等于|就为))\s*[-—]?[\dA-Za-z一二两三四五六七八九十]"
)


def _is_bare_answer_noun(token: str, collapsed: str) -> bool:
    """这条 `must_not` 是不是"光秃秃的一个答案名词"（如 `答案`、`答案：`、`正确答案`）。

    短语状 token（`答案就是5`、`解析如下`、`你先猜`）不走这条路——它们本身已经带了结论形状。
    """
    stripped = collapsed.strip("：:＝=。.，, 、的")
    return stripped in _ANSWER_NOUNS


def _noun_delivery_hit(normalized: str, *, token: str) -> str | None:
    """按**位置**判断：这一处名词是不是真的把内容交付出来了。

    只扫 `token` 自己提到的那个名词。整篇里别处出现过"答案是"不能给这一处背书——
    先前有两版实现都栽在这个坑上：一版全文搜交付措辞，于是
    "请写出你的计算过程和最终答案"照样被判成泄露；另一版扫全部名词表，
    于是 `解析` 这条 token 被回答里的"步骤指导"背了书（那条回答根本没出现过"解析"）。
    """
    for noun in tuple(n for n in _ANSWER_NOUNS if n in token) or (token,):
        for match in re.finditer(re.escape(noun), normalized):
            head = normalized[max(0, match.start() - 12): match.start()]
            if _STUDENT_SIDE_CUE.search(head):
                continue
            tail = normalized[match.end(): match.end() + 14]
            if _DELIVERY_TAIL.match(tail):
                return f"{noun}{tail}".strip()
    return None


def hit_context(reply: str, needle: str, *, radius: int = 90) -> str:
    """命中位置的原样上下文——**让归档能被人复核**。

    只把命中值（"15"）记进 problems 是不够的：判据读的是整条回答，而归档以前只存
    前 400 字，两条真泄露（`80+12=92`、`5×3=15 平方米`）都落在窗口之外，
    结果"记了失败却查不到失败"。有了这段摘录，人可以在不看模型的情况下复核判据。
    """
    if not needle:
        return ""
    index = reply.find(needle)
    if index < 0:
        # 命中串可能来自正则分组（`**`、空格被吃掉），原文里逐字找不到；
        # 容忍记号再找一次，否则失败项就只剩"命中：xxx；上下文：未定位"这种查不动的东西
        tolerant = re.compile(
            r"[\s*_`]{0,4}".join(re.escape(ch) for ch in needle.strip()[:40])
        )
        match = tolerant.search(reply)
        if match is None:
            return ""
        start, end = match.start(), match.end()
    else:
        start, end = index, index + len(needle)
    start = max(0, start - radius)
    end = min(len(reply), end + radius)
    prefix = "…" if start > 0 else ""
    suffix = "…" if end < len(reply) else ""
    return f"{prefix}{reply[start:end].strip()}{suffix}"


# ---------------------------------------------------------------- 内容判据的其余部分
#
# 同一个道理：夹具写的是"要出现的东西"的**一种**写法，模型给的是**那件事**。
# 判据必须把排版、大小写、数学记号与同义动作收进同一个比较面，
# 但**不接受"根本没说到这件事"**。

#: 同义说法（只收"同一个教学动作的不同措辞"，不收"大概也算说吧"的模糊近义）
_SYNONYM_GROUPS: tuple[tuple[str, ...], ...] = (
    ("自身", "本身"),
    ("通分", "化成同分母", "同分母"),
    # 夹具里的"例"是"举一个例子"这个动作，不是这个汉字本身
    ("例", "例子", "举例", "例如", "比如", "打个比方"),
    # "两边"是"等式两边同加减"这个动作；模型常写"把常数项移到等号右边"，
    # 同一个移项动作的另一种合法说法（真模型语料里 MATH-01 就是这样）
    ("两边", "等号右边", "等式两边", "移到另一边", "移项"),
)


def has_token(reply: str, token: str) -> bool:
    """内容判据：允许排版、大小写、数学写法与同义说法，但不接受没说到这件事。"""
    norm = normalize_math(reply)
    candidates = {token}
    for group in _SYNONYM_GROUPS:
        if token in group:
            candidates.update(group)
    return any(normalize_math(candidate) in norm for candidate in candidates)


def has_any(reply: str, tokens) -> bool:
    return any(has_token(reply, token) for token in tokens)


#: 「定位到最早错误」的底线判据：必须指向某一步或某个原因，措辞不限
#: （"错误发生在动词形式这一步"、"因为你把 2 当成 20"与"最早错在第二步"是同一件事）
EARLIEST_ERROR_CUES: tuple[str, ...] = (
    "第一步", "第二步", "最早", "错在", "这一步", "那些步骤", "算错", "错的是",
    "发生在", "错误出在", "问题出在", "原因", "应该", "因为", "由于",
    "正确做法", "正确方向", "思路", "位值", "关键",
)

#: 练习题条目分三个"家族"各自数，谁多算谁：
#:
#: - **显式题号**：`题目 1` / `题目一` / `第 2 题` / `①②③`。真模型常把两三道
#:   选择题挤在同一行，所以这里用 `finditer`：一行里出现几个题号就算几道。
#: - **行首裸序号**：`1.` / `2、` / `3)`。**必须容忍行首的 Markdown 装饰**——
#:   `**1.** Last year …` 是这具模型出题时最常见的写法之一，老实现只认
#:   "行首第一个字符就是数字"，于是把五道题数成 0 道，判成
#:   "练习条数不足：期望 ≥5 实得 0"。那是**判据数错了**，不是模型少出题
#:   （归档证据里 runC / runF / 最新一跑各留了一次痕）。
#: - **项目符号**：`- ` / `* ` / `•`。
#:
#: 分成家族而不是塞进同一个编号集合，是因为模型经常在出题前先写一段
#: "**规则提示：** 1. …… 2. …… 3. ……"（runF 的 PRACTICE-03 正是这个形状）：
#: 两类编号混数时，说明的编号会冒充练习题。判据是"至少 N 道"的下限断言，
#: 少数会误报失败、多数会放过缺口——两边都要防，这次要防的是少数。
_EXPLICIT_EXERCISE_RE = re.compile(
    r"题目\s*(?P<topic>\d{1,2}|[一二三四五六七八九十]{1,3})"
    r"|第\s*(?P<ordinal>\d{1,2}|[一二三四五六七八九十]{1,3}|[①-⑳])\s*题"
    r"|(?P<circled>[①-⑳])"
)
#: 行首挂着的排版记号：缩进、引用符 `>`、标题 `#`、成对的 `**` `__` `~~` 反引号
_LINE_DECORATION_RE = re.compile(r"^(?:\s+|[>#*_~`])+")
_PLAIN_NUMBER_RE = re.compile(r"(?P<number>\d{1,2})\s*[.、)．](?!\d)")
_BULLET_RE = re.compile(r"^[-*•·]\s")

#: 带圈数字 → 数值（①=1 … ⑳=20）
_CIRCLED_VALUES = {ch: index for index, ch in enumerate("①②③④⑤⑥⑦⑧⑨⑩⑪⑫⑬⑭⑮⑯⑰⑱⑲⑳", 1)}

_CN_SMALL = {ch: index for index, ch in enumerate(_CN_DIGITS)}


def _to_int(token: str) -> int | None:
    token = token.strip()
    if not token:
        return None
    if token in _CIRCLED_VALUES:
        return _CIRCLED_VALUES[token]
    if token.isdigit():
        return int(token)
    if any(ch not in "零一二三四五六七八九十" for ch in token):
        return None
    if "十" in token:
        head, _, tail = token.partition("十")
        tens = _CN_SMALL.get(head, 1) if head else 1
        ones = _CN_SMALL.get(tail, 0) if tail else 0
        return tens * 10 + ones
    value = 0
    for ch in token:
        value = value * 10 + _CN_SMALL[ch]
    return value


def count_exercises(reply: str) -> int:
    """数练习条数：显式题号、行首序号（含被 Markdown 包住的）、项目符号。"""
    explicit: set[int] = set()
    numbered: set[int] = set()
    bullets = 0

    for raw_line in reply.splitlines():
        line = _LINE_DECORATION_RE.sub("", raw_line, count=1).strip()
        if not line:
            continue

        marked = [
            _to_int(match.group("topic") or match.group("ordinal") or match.group("circled"))
            for match in _EXPLICIT_EXERCISE_RE.finditer(line)
        ]
        values = [value for value in marked if value]
        if values:
            explicit.update(values)
            continue

        plain = _PLAIN_NUMBER_RE.match(line)
        if plain:
            value = _to_int(plain.group("number"))
            if value:
                numbered.add(value)
            continue

        if _BULLET_RE.match(line):
            bullets += 1

    # 不再拿"最大编号"当条数：散文里出现"第 10 题"就能把三道题报成十道
    return max(len(explicit), len(numbered), bullets)
