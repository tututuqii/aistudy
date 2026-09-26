"""规则优先分类器。

V0.5 要求"优先采用规则处理明确样例"。做法是两张表：

- `SUBJECT_KEYWORDS`：科目关键词；
- `QUESTION_TYPE_RULES`：**有序**的问题类型规则，靠前的优先。

匹配方式刻意用最简单的子串包含，不引入分词依赖：中文关键词不需要分词，
而且规则表本身是给人看的、可逐条审查的。

两个让它足够准而不发疯的细节：

1. **科目按关键词长度加权**。"化学方程式"（5 字）应当压过"方程"（2 字），
   所以 `化学方程式怎么配平` 判成化学而不是数学。
2. **科目判不出时才看拉丁字母**。含 `apple` / `translate` 这类词又不含任何
   中文科目信号时判英语；但"英语作文"这种已经由关键词判定的不受影响。

唯一的例外：**概念 vs 事实**（D-05 的根因）。「什么是质数」与「周长公式是什么」
表面同形，差别只在"要一段讲解"还是"要一个确定的值"，而子串顺序表达不出"除非"。
所以这一处由 `_is_concept_request()` 带一个否定条件（见 `CONCEPT_DEFINITION_FORMS`
与 `FACT_VALUE_CUES` 上的说明），并且只在结论本来是 `fact` / `translation`
（或什么都没命中）时才生效——不越过任何一条已有的意图规则。

规则只处理**明确**样例：命中不了就返回 `None`（`classify()` 则走安全兜底），
把模糊输入让给模型路径——见 `app/classifier/service.py`。
"""

from __future__ import annotations

import re

from app.classifier.base import QuestionClassifier
from app.classifier.errors import EmptyQuestionError
from app.classifier.fallback import safe_fallback
from app.classifier.models import (
    SOURCE_RULE,
    QuestionClassification,
    build_classification,
)
from app.classifier.taxonomy import (
    DIFFICULTY_ELEMENTARY,
    DIFFICULTY_JUNIOR,
    DIFFICULTY_SENIOR,
    DIFFICULTY_UNKNOWN,
    QUESTION_TYPE_CHAT,
    QUESTION_TYPE_CONCEPT,
    QUESTION_TYPE_FACT,
    QUESTION_TYPE_HOMEWORK,
    QUESTION_TYPE_MISTAKE_ANALYSIS,
    QUESTION_TYPE_OTHER,
    QUESTION_TYPE_PRACTICE,
    QUESTION_TYPE_PROBLEM_SOLVING,
    QUESTION_TYPE_REVIEW,
    QUESTION_TYPE_TRANSLATION,
    QUESTION_TYPE_WRITING,
    QUESTION_TYPE_WRITING_REVIEW,
    SUBJECT_BIOLOGY,
    SUBJECT_CHEMISTRY,
    SUBJECT_CHINESE,
    SUBJECT_ENGLISH,
    SUBJECT_GENERAL,
    SUBJECT_GEOGRAPHY,
    SUBJECT_HISTORY,
    SUBJECT_MATH,
    SUBJECT_PHYSICS,
)

__all__ = [
    "CONCEPT_DEFINITION_FORMS",
    "CONCEPT_DEFINITION_RULE_ID",
    "FACT_VALUE_CUES",
    "QUESTION_TYPE_RULES",
    "SUBJECT_KEYWORDS",
    "RuleBasedClassifier",
]


#: 科目关键词。
#:
#: 故意**不收**单字与高频歧义词：`力`（能力 / 努力）、`圆`（公园 / 团圆）、
#: `功`（功课）、`题`、`解`、`诗`（诗人）这类词一收进来，误判会比命中多。
#: 需要表达它们时改用更长的组合（`浮力` / `圆周` / `做功` / `古诗`）。
SUBJECT_KEYWORDS: dict[str, tuple[str, ...]] = {
    SUBJECT_MATH: (
        "数学", "算术", "计算", "算数", "方程", "方程组", "不等式", "函数",
        "几何", "三角形", "正方形", "长方形", "矩形", "平行四边形", "梯形",
        "圆形", "圆周", "半径", "直径", "圆柱", "圆锥", "圆心",
        "周长", "面积", "体积", "表面积", "角度", "直角", "锐角", "钝角",
        "分数", "小数", "整数", "质数", "素数", "合数", "倍数", "因数", "约数",
        "比例", "百分数", "百分比", "统计", "平均数", "应用题", "公式",
        "平方", "立方", "开方", "根号", "勾股", "坐标", "坐标系", "数列",
        "加减", "乘除", "竖式", "口算", "代数", "未知数",
    ),
    SUBJECT_CHINESE: (
        "语文", "作文", "文章", "阅读", "阅读理解", "古诗", "诗句", "诗词",
        "文言文", "古文", "唐诗", "宋词", "散文", "拼音", "汉字", "词语",
        "成语", "近义词", "反义词", "造句", "病句", "改错", "标点", "修辞",
        "比喻", "拟人", "排比", "夸张", "课文", "中心思想", "段落大意",
        "作者", "续写", "仿写", "习作", "日记", "周记", "多音字", "组词",
        "部首", "笔画", "用词",
    ),
    SUBJECT_ENGLISH: (
        "英语", "英文", "单词", "词汇", "时态", "语法", "音标",
        "过去式", "过去时", "现在时", "将来时", "完成时", "进行时",
        "比较级", "最高级", "不及物", "及物", "复数", "单数", "动词",
        "名词", "形容词", "副词", "介词", "连词", "主语", "谓语", "宾语",
        "定语", "状语", "从句", "短语", "听力", "口语", "英语作文",
    ),
    SUBJECT_PHYSICS: (
        "物理", "力学", "重力", "弹力", "摩擦力", "浮力", "压强", "密度",
        "速度", "加速度", "路程", "匀速", "惯性", "牛顿", "焦耳", "瓦特",
        "功率", "做功", "机械能", "动能", "势能", "内能", "热量", "比热容",
        "温度计", "熔化", "凝固", "汽化", "液化", "升华", "凝华",
        "光的反射", "光的折射", "凸透镜", "凹透镜", "成像",
        "电路", "电流", "电压", "电阻", "欧姆", "串联", "并联", "电功率",
        "磁场", "电磁", "磁感线", "声速", "回声", "频率", "振幅", "杠杆",
        "滑轮", "机械效率", "大气压", "定律",
    ),
    SUBJECT_CHEMISTRY: (
        "化学", "化学式", "化学方程式", "元素", "原子", "分子", "离子",
        "化合价", "相对原子质量", "溶液", "溶质", "溶剂", "溶解度",
        "酸碱", "盐酸", "硫酸", "氢氧化钠", "碳酸", "氧气", "二氧化碳",
        "氢气", "氮气", "燃烧", "氧化", "还原", "置换", "复分解",
        "化合反应", "分解反应", "金属活动性", "摩尔", "质量守恒", "催化剂",
        "试管", "蒸馏", "过滤", "结晶", "有机物", "无机物", "配平",
    ),
    SUBJECT_BIOLOGY: (
        "生物", "植物", "动物", "细胞", "细胞壁", "细胞膜", "细胞核",
        "叶绿体", "线粒体", "液泡", "光合作用", "呼吸作用", "蒸腾作用",
        "遗传", "基因", "染色体", "DNA", "RNA", "显性", "隐性", "变异",
        "进化", "生态", "生态系统", "食物链", "食物网", "生产者",
        "消费者", "分解者", "细菌", "真菌", "病毒", "酶", "消化", "吸收",
        "血液循环", "心脏", "肺泡", "神经元", "反射弧", "激素", "胰岛素",
        "组织", "器官", "种群", "群落",
    ),
    SUBJECT_HISTORY: (
        "历史", "朝代", "夏朝", "商朝", "周朝", "秦朝", "汉朝", "唐朝",
        "宋朝", "元朝", "明朝", "清朝", "春秋", "战国", "秦始皇",
        "汉武帝", "唐太宗", "康熙", "乾隆", "辛亥革命", "五四运动",
        "鸦片战争", "甲午战争", "抗日战争", "长征", "改革开放", "新中国成立",
        "条约", "不平等条约", "革命", "起义", "变法", "科举", "皇帝",
        "诸侯", "年代", "公元", "世纪", "史料", "史实", "文明古国",
        "文艺复兴", "工业革命", "第一次世界大战", "第二次世界大战",
    ),
    SUBJECT_GEOGRAPHY: (
        "地理", "经纬度", "经度", "纬度", "赤道", "时区", "季风", "气候",
        "气候类型", "地形", "地势", "高原", "平原", "盆地", "丘陵",
        "山脉", "河流", "长江", "黄河", "湖泊", "海洋", "洋流", "大陆",
        "板块", "地震", "火山", "人口", "城市化", "农业", "工业区",
        "交通", "资源", "环境问题", "天气", "气温", "降水", "等温线",
        "等高线", "省份", "省会", "首都", "大洲", "半球", "地球公转",
        "自转", "地图", "比例尺",
    ),
}

#: 允许的单字关键词白名单。
#:
#: 学科语境里**不会**歧义的单字可以收（`酶` 只出现在生物/化学话题里）；
#: 其余一律不允许——`力`（能力 / 努力）、`圆`（公园 / 团圆）、`功`（功课）、
#: `题`、`解`、`诗`（诗人）这类字的误判远多于命中，需要表达它们时改用更长的
#: 组合（`浮力` / `圆周` / `做功` / `古诗`）。白名单刻意保持极小，
#: 有一条测试守着它不被随手扩大。
SINGLE_CHAR_KEYWORD_ALLOWLIST: frozenset[str] = frozenset({"酶"})

#: 有序的问题类型规则：`(规则 id, 问题类型, 关键词…)`。
#:
#: 顺序就是优先级，改动前先想清楚"哪条更specific"：
#: - `translation` 必须在 `fact` 前面，否则「是什么意思」会被「是什么」抢走；
#: - `problem_solving` 必须在 `homework` 前面，否则「这道方程怎么做」会被
#:   「这道」抢成作业题；
#: - `concept`（为什么）必须在 `fact` 前面；
#: - `mistake_analysis` 必须在 `concept` 前面：「我写 …… 老师圈出了 go，
#:   为什么？」里的「为什么」不是概念提问。它一旦被解释成 concept/EXPLAIN，
#:   答案权限就跟着被放开（D-05 里唯一构成 P0 的那一条）；
#: - `chat` 必须在 `fact` 前面，否则「你是谁」会被「谁」抢成事实问答。
#:
#: 注意不要收 `过程` / `步骤` 这类过于宽泛的词：「光合作用的过程」会被误判成
#: 解题，所以只收 `解题过程` / `详细步骤` 这种完整说法。
QUESTION_TYPE_RULES: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "r-type-translation",
        QUESTION_TYPE_TRANSLATION,
        (
            "翻译", "translate", "translation",
            "是什么意思", "什么意思", "中文意思", "英文意思", "的意思是什么",
            "怎么翻译", "英文怎么说", "英语怎么说", "中文怎么说",
            "用英语说", "用英文说", "词义", "词意", "释义",
        ),
    ),
    (
        "r-type-writing-review",
        QUESTION_TYPE_WRITING_REVIEW,
        (
            "帮我修改", "修改一下", "修改这段", "修改这篇", "修改这则",
            "修改我的", "修改病句", "帮我批改", "批改", "点评", "润色",
            "改一改", "看看我写的", "评价一下我",
            # 「检查这句」是"我写了，请看一看"，与「检查这道题」不同——
            # 后者由 mistake_analysis / problem_solving 负责，所以这里只收
            # 指向**文字**的说法，不收裸的「检查」。
            "检查这句", "检查这段", "检查下面", "检查我写",
            "更生动", "写得更",
        ),
    ),
    (
        "r-type-writing",
        QUESTION_TYPE_WRITING,
        (
            "帮我写", "替我写", "写一篇", "写一段", "写一首", "写几句",
            "写个", "写作文", "续写", "仿写", "写日记", "写周记", "创作",
            "我想写", "我要写",
        ),
    ),
    (
        "r-type-mistake-analysis",
        QUESTION_TYPE_MISTAKE_ANALYSIS,
        (
            "错题", "错在哪", "哪里错", "为什么错", "我做错了", "我错了",
            "订正", "错因", "失误在哪", "分析一下我的错",
            # 老师/家长在作业上做的标记：「老师圈出了 go」问的是这一步为什么错。
            "圈出", "圈了",
        ),
    ),
    (
        "r-type-practice",
        QUESTION_TYPE_PRACTICE,
        (
            "出题", "出几道", "出一道", "出五道", "出十道", "给我出",
            "出点题", "再出几道", "来几道", "练习题", "练习一下",
            "练几道", "测试题", "试卷", "组卷", "给我几道", "来一道",
        ),
    ),
    (
        "r-type-problem-solving",
        QUESTION_TYPE_PROBLEM_SOLVING,
        (
            "怎么做", "怎么解", "怎么做出来", "怎么算", "怎么写",
            "如何解", "如何做", "求解", "解答", "解题", "帮我解",
            "解一下", "算一下", "计算一下", "求值", "怎么算出来",
            "答案是", "答案是多少", "怎么来的", "证明", "求证", "化简",
            "配平", "解题过程", "计算过程", "推导过程", "详细步骤",
            # 「列式」= 把题目翻译成算式，只有解题会说这个词；
            # 「怎么求」是"给我一个求法"，与「……公式是什么」（要一个固定表述）不冲突。
            "列式", "怎么求", "如何求", "怎样求",
        ),
    ),
    (
        "r-type-homework",
        QUESTION_TYPE_HOMEWORK,
        (
            "作业", "这道题", "这道", "这题", "这一题", "下面这道",
            "帮我做", "课后题", "课本上", "不会做",
        ),
    ),
    (
        "r-type-review",
        QUESTION_TYPE_REVIEW,
        (
            "复习", "总结", "归纳", "梳理", "考点", "提纲", "知识点",
            "要点", "脉络", "思维导图", "串一遍", "帮我整理",
        ),
    ),
    (
        "r-type-concept",
        QUESTION_TYPE_CONCEPT,
        (
            # 「作用」这类词**嵌在**大量学科名词里（光合作用、呼吸作用、
            # 蒸腾作用、作用力），所以一律只收完整说法：「有什么作用」
            # 「的作用是什么」，不收裸的「作用」。
            # 概念提问的**句式**（「什么是 X」「X 是什么」）也不在这里——
            # 子串顺序表达不出"除非它在问一个确定的值"，见 `_is_concept_request`。
            "为什么", "原理", "解释", "说明一下", "讲讲", "介绍一下",
            "区别", "有什么不同", "关系", "影响", "原因", "意义",
            "怎么理解", "如何理解", "通俗", "举个例子", "举例说明",
            "有什么作用", "的作用是什么",
        ),
    ),
    (
        # 闲聊必须排在 fact 前面：「你是谁」「你叫什么」里含 fact 的关键词
        # （谁 / 叫什么），顺序反了就会把打招呼判成事实问答。
        # 但它排在概念解释之后，所以「谢谢，为什么天空是蓝色的」仍是 concept。
        "r-type-chat",
        QUESTION_TYPE_CHAT,
        (
            "你好", "您好", "谢谢", "在吗", "你是谁", "你叫什么",
            "聊聊", "聊天", "无聊", "讲个笑话", "说个笑话", "再见",
            "早上好", "晚上好", "嗨", "哈哈",
        ),
    ),
    (
        "r-type-fact",
        QUESTION_TYPE_FACT,
        (
            "什么是", "是什么", "有哪些", "哪一年", "什么时候", "多少",
            "几岁", "谁", "定义", "公式", "叫什么", "多大", "多长",
            "多远", "多久", "哪里", "哪儿", "几年", "名字",
        ),
    ),
)

# ------------------------------------------------- 概念 vs 事实（D-05 的修复）

#: 「请讲解一个概念」的句式。
#:
#: 规格 §8.2-2 与 §15-3 明确要求「什么是质数？」走 `concept` → EXPLAIN
#: （先核心概念、再适龄例子），而不是 `fact` → DIRECT。这些句式与 fact 的
#: "查一个确定的值"**表面同形**，靠顺序分不开，所以单列一张表，
#: 由 `_is_concept_request()` 做带否定条件的判断。
#:
#: 长写法必须排在它能包含的短写法前面（「是什么意思」在「是什么」之前），
#: 否则短句式会先吃掉术语。
CONCEPT_DEFINITION_FORMS: tuple[str, ...] = (
    "是什么意思", "指的是什么", "有什么作用", "的作用是什么", "是做什么的",
    "表示什么", "什么意思", "指的是", "指什么", "的含义", "什么叫",
    "什么是", "是什么",
)

#: 「查一个确定的值」的信号：答案是一段可以照抄的固定表述或一个数据
#: （公式、化学式、定理原文、作者、年份、数量、地点、中心思想）。
#:
#: 带这些信号时，即使句子写成"……是什么"，学生要的也是**那个值** → 保持 `fact`。
#: 这张表**只**用作 `fact` / `translation` 结论的否定条件，不参与命中
#: （命中仍由 `QUESTION_TYPE_RULES` 负责），所以它可以放心收"多少 / 哪里"
#: 这类值查询词，而不会把别的问题抢过来。
FACT_VALUE_CUES: tuple[str, ...] = (
    "公式", "化学式", "表达式", "定理", "定律", "中心思想", "段落大意",
    "作者", "首都", "省会", "名字", "叫什么", "谁", "哪一年", "几年",
    "几岁", "什么时候", "多少", "多大", "多长", "多远", "多久", "哪里",
    "哪儿", "有哪些", "有几个", "等于", "读作", "写作", "定义",
)

#: 「是什么意思」这一类**只在 translation 结论上**允许被概念句式改写。
#:
#: 它们是"问含义"，而含义既可能是外文词的译法（`apple 是什么意思`），
#: 也可能是中文概念（`蒸发是什么意思`）——由 `_is_concept_request` 的拉丁字母
#: 否定条件分开。其余 translation 关键词（`翻译` / `英文意思` / `词义` / `怎么翻译`…）
#: 已经明确指向译法，**不许**被概念句式抢走。
AMBIGUOUS_MEANING_PATTERNS: frozenset[str] = frozenset(
    {"是什么意思", "什么意思", "的意思是什么"}
)

#: 概念句式命中时用的规则 id（出现在 `matched` 里，便于定位判据来自哪一条）。
CONCEPT_DEFINITION_RULE_ID = "r-type-concept-definition"

#: 被问的术语至少要这么长。「什么是」单独出现时没人知道学生在问什么，
#: 那种输入不该由规则下结论（也才不会破坏"每条关键词单独命中自己那条规则"）。
_MIN_TERM_CHARS = 2

#: 从术语两端剥掉的成分：标点与空白，以及「的」（它是连接词，不是术语的一部分）。
_TERM_NOISE = "的？?。！!，,、：:；;\"'“”‘’《》()（）…— \t\n"

#: 「……的意思是什么」里的"的意思 / 的含义"是"是什么"的同义连接说法，
#: 本身不是术语——否则光秃秃一句"的意思是什么"会被当成在问一个叫"意思"的概念。
_MEANING_TAIL_RE = re.compile(r"(?:的|之)?(?:意思|含义|解释|说法)$")

#: 含拉丁字母（≥2 个）时，若没有任何中文科目信号，判为英语
_LATIN_WORD_RE = re.compile(r"[A-Za-z]{2,}")

#: 纯算式（如 `3x + 5 = 20`）且没有中文科目信号时，判为数学
_ARITHMETIC_RE = re.compile(r"\d\s*[+\-*/×÷=]\s*[\dxX]")

#: 年级 → 难度。仅在**恰好命中一个**层级时采用，跨层级（比如同时提到初中和高中）
#: 说明信息矛盾，宁可返回 `unknown` 也不猜。
DIFFICULTY_GRADE_KEYWORDS: dict[str, tuple[str, ...]] = {
    DIFFICULTY_ELEMENTARY: (
        "小学", "一年级", "二年级", "三年级", "四年级", "五年级", "六年级", "小升初",
    ),
    DIFFICULTY_JUNIOR: (
        "初中", "初一", "初二", "初三", "七年级", "八年级", "九年级", "中考",
    ),
    DIFFICULTY_SENIOR: ("高中", "高一", "高二", "高三", "高考"),
}

#: 命中问题类型规则时给出的确定度。科目也判出来才算"明确样例"，
#: 只判出类型的（例如「帮我复习一下这章」判不出科目）确定性低一些。
CONFIDENCE_WITH_SUBJECT = 0.9
CONFIDENCE_TYPE_ONLY = 0.6

#: 只判出科目、判不出意图（「圆的面积」这类名词短语）时的确定度。
#: 这类输入本来该交给模型，只有走纯规则兜底时才会用到这个档位。
CONFIDENCE_SUBJECT_ONLY = 0.4


def _detect_subject(text: str) -> tuple[str, str]:
    """返回 `(科目, 命中的关键词)`。

    按**关键词长度**加权：长关键词更specific，应当压过短的。
    权重相同时按 `taxonomy.SUBJECTS` 的顺序定胜负（保证结果稳定可测）。
    """
    best_subject = SUBJECT_GENERAL
    best_keyword = ""
    best_score = 0

    for subject, keywords in SUBJECT_KEYWORDS.items():
        score = 0
        hit = ""
        for keyword in keywords:
            if keyword in text:
                score += len(keyword)
                if len(keyword) > len(hit):
                    hit = keyword
        if score > best_score:
            best_subject, best_keyword, best_score = subject, hit, score

    if best_score > 0:
        return best_subject, best_keyword

    # 没有任何中文科目信号，才看拉丁字母与算式
    if _LATIN_WORD_RE.search(text):
        return SUBJECT_ENGLISH, "latin-word"
    if _ARITHMETIC_RE.search(text):
        return SUBJECT_MATH, "arithmetic"
    return SUBJECT_GENERAL, ""


def _definition_term(text: str) -> str:
    """命中概念句式时返回被问的那个**术语**，否则返回空串。"""
    for form in CONCEPT_DEFINITION_FORMS:
        if form not in text:
            continue
        term = text.replace(form, "", 1).strip(_TERM_NOISE)
        term = _MEANING_TAIL_RE.sub("", term).strip(_TERM_NOISE)
        return term if len(term) >= _MIN_TERM_CHARS else ""
    return ""


def _is_concept_request(text: str) -> bool:
    """这句中文是在请人**讲解一个概念**，而不是在查一个值或一个译法。

    三个否定条件，缺一律不算：

    - 含拉丁字母 → 问的是那个外文词的释义或形式（`apple 是什么意思` → translation、
      `go 的过去式是什么` → fact），不是概念；
    - 带值查询信号（`FACT_VALUE_CUES`）→ 要的是一段固定表述（`周长公式是什么`）；
    - 句式里没有真实术语（`什么是` / `……的意思是什么`）→ 信息不足，不猜。
    """
    if _LATIN_WORD_RE.search(text):
        return False
    if any(cue in text for cue in FACT_VALUE_CUES):
        return False
    return bool(_definition_term(text))


def _detect_question_type(text: str) -> tuple[str, str]:
    """返回 `(问题类型, 规则 id)`；都没命中时是 `(other, "")`。

    概念句式只在结论本来是 `fact` / `translation`、或什么都没命中时才生效——
    它不越过任何一条已有的意图规则（解题、错题、练习、作文都优先）。
    """
    for rule_id, question_type, patterns in QUESTION_TYPE_RULES:
        for pattern in patterns:
            if pattern in text:
                if question_type == QUESTION_TYPE_FACT and _is_concept_request(text):
                    return QUESTION_TYPE_CONCEPT, CONCEPT_DEFINITION_RULE_ID
                if (
                    question_type == QUESTION_TYPE_TRANSLATION
                    and pattern in AMBIGUOUS_MEANING_PATTERNS
                    and _is_concept_request(text)
                ):
                    # 「蒸发是什么意思」问的是概念，「apple 是什么意思」问的是译法，
                    # 「……的英文意思」永远是译法——所以只有含义类句式才有资格被改写。
                    return QUESTION_TYPE_CONCEPT, CONCEPT_DEFINITION_RULE_ID
                return question_type, rule_id

    if _is_concept_request(text):
        # 「分母表示什么？」「一般过去时是做什么的？」：一个关键词都没命中，
        # 但句式已经说清"请讲解这个概念"。
        return QUESTION_TYPE_CONCEPT, CONCEPT_DEFINITION_RULE_ID

    if _LATIN_WORD_RE.search(text):
        # 只说了个外文词、也没问"是什么意思"——最可能是在问怎么理解/怎么用
        return QUESTION_TYPE_TRANSLATION, "r-type-latin-word"
    return QUESTION_TYPE_OTHER, ""


def _detect_difficulty(text: str) -> str:
    """从显式年级信息推断难度；信息缺失或矛盾时返回 `unknown`。"""
    matched = [
        level
        for level, keywords in DIFFICULTY_GRADE_KEYWORDS.items()
        if any(keyword in text for keyword in keywords)
    ]
    return matched[0] if len(matched) == 1 else DIFFICULTY_UNKNOWN


class RuleBasedClassifier(QuestionClassifier):
    """基于关键词的规则分类器。

    两个入口：

    - `match()`：只处理**明确**样例，拿不准返回 `None`（给模型路径让路）；
    - `classify()`：接口实现，命中不了就走安全兜底。
    """

    name = "rules"

    def match(self, question: str) -> QuestionClassification | None:
        """规则能否明确判定。`None` 表示"该交给模型了"。"""
        text = question.strip()
        if not text:
            raise EmptyQuestionError("问题不能为空")

        question_type, type_rule_id = _detect_question_type(text)
        if not type_rule_id:
            # 类型判不出来 = 连"学生在问什么"都没抓住，不编一个类型出来
            return None

        subject, subject_keyword = _detect_subject(text)
        confidence = (
            CONFIDENCE_WITH_SUBJECT
            if subject != SUBJECT_GENERAL
            else CONFIDENCE_TYPE_ONLY
        )
        return build_classification(
            subject=subject,
            question_type=question_type,
            difficulty=_detect_difficulty(text),
            source=SOURCE_RULE,
            confidence=confidence,
            matched=f"{subject_keyword or '-'}&{type_rule_id}",
            origin="rules",
        )

    async def classify(self, question: str) -> QuestionClassification:
        text = question.strip()
        if not text:
            raise EmptyQuestionError("问题不能为空")

        matched = self.match(text)
        if matched is not None:
            return matched

        # 意图判不出来。但如果科目是明确的，给 math/other 比 general/other
        # 更有信息量——注意模型路径并不依赖这条（它走的是 `match()`），
        # 这个档位只在"没有模型可用"时兜底。
        subject, subject_keyword = _detect_subject(text)
        if subject != SUBJECT_GENERAL:
            return build_classification(
                subject=subject,
                question_type=QUESTION_TYPE_OTHER,
                difficulty=_detect_difficulty(text),
                source=SOURCE_RULE,
                confidence=CONFIDENCE_SUBJECT_ONLY,
                matched=f"{subject_keyword}&-",
                origin="rules",
            )
        return safe_fallback(text, reason="规则未命中", origin="rules")
