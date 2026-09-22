"""思考内容过滤。

`00_GLOBAL.md` 硬性要求：Qwen3.5-4B 的思考内容**不得展示、流式返回、写入消息历史
或进入日志**。非思考模式的开关在 `app/llm/local.py` 的请求参数里（实测有效），
但那是"上游配合"，本模块是**不依赖上游配合的第二道防线**：即使模型照样吐出了
`<think>` 块，也会在这里被剥掉。

两个入口：

- `strip_reasoning(text)`：整段文本一次性过滤，用于非流式响应。
- `StreamingReasoningFilter`：增量过滤，用于 SSE 流式响应。

流式的难点是**标签可能被切在相邻两段增量之间**（例如 `<thi` 与 `nk>答案`），
所以过滤器必须暂存"可能是标签开头"的尾巴，不能一收到就下发。
"""

from __future__ import annotations

import re

#: 开标签与对应闭标签。`<think>` 与 `<thinking>` 两种写法都要认。
OPEN_TAGS: tuple[str, ...] = ("<think>", "<thinking>")
CLOSE_TAGS: tuple[str, ...] = ("</think>", "</thinking>")

_THINK_BLOCK_RE = re.compile(
    r"<think(?:ing)?>.*?</think(?:ing)?>", re.IGNORECASE | re.DOTALL
)
_THINK_OPEN_RE = re.compile(r"<think(?:ing)?>", re.IGNORECASE)

#: 需要为跨段标签匹配保留的最大尾部长度
_MAX_TAG_LEN = max(len(tag) for tag in OPEN_TAGS + CLOSE_TAGS)


def strip_reasoning(text: str) -> str:
    """剥掉 `<think>…</think>` 块，只留最终回答。

    - 已闭合的思考块整段删除；
    - 未闭合的思考块（生成被截断）从标签处截断——标签之后的内容都还在思考里；
    - 同时兼容 `<thinking>` 写法与任意大小写。
    """
    if not text:
        return ""
    cleaned = _THINK_BLOCK_RE.sub("", text)
    opened = _THINK_OPEN_RE.search(cleaned)
    if opened is not None:
        cleaned = cleaned[: opened.start()]
    return cleaned.strip()


def _find_earliest(lowered: str, tags: tuple[str, ...]) -> tuple[int, int]:
    """在已转小写的文本里找最早出现的标签，返回 (位置, 标签长度)。

    没找到时返回 `(-1, 0)`。`<think>` 不会误匹配 `<thinking>`（第 6 个字符
    一个是 `>`、一个是 `i`），所以两个标签可以安全地一起找。
    """
    best_index = -1
    best_length = 0
    for tag in tags:
        index = lowered.find(tag)
        if index >= 0 and (best_index < 0 or index < best_index):
            best_index = index
            best_length = len(tag)
    return best_index, best_length


def _trailing_prefix_len(text: str) -> int:
    """返回 `text` 末尾这段"可能是开标签前缀"的长度，0 表示末尾是普通文本。

    例如 `"答案<thi"` 返回 4（`<thi` 可能是 `<think>` 的开头），
    而 `"a < b"` 返回 0（`< b` 不可能是标签）。
    """
    index = text.rfind("<")
    if index < 0:
        return 0
    candidate = text[index:].lower()
    for tag in OPEN_TAGS:
        if tag.startswith(candidate) and len(candidate) < len(tag):
            return len(candidate)
    return 0


class StreamingReasoningFilter:
    """增量过滤思考内容。

    用法：每个上游增量调用 `feed()`，拿到可以安全下发的正文（可能为空字符串）；
    流结束后调用 `flush()` 取回残留正文。`feed()` 的返回值在整条流上按顺序拼接，
    应当等于 `strip_reasoning()` 对完整回答的处理结果。

    实现要点：

    - 未闭合的思考块在 `flush()` 时整段丢弃（与非流式行为一致）；
    - 只保留"可能构成标签"的尾巴，正文部分不缓冲，避免首字延迟；
    - 不区分大小写。
    """

    __slots__ = ("_pending", "_in_think")

    def __init__(self) -> None:
        self._pending = ""
        self._in_think = False

    @property
    def in_think(self) -> bool:
        """当前是否处于思考块内部（供测试与排查使用）。"""
        return self._in_think

    def feed(self, chunk: str) -> str:
        """喂入一段增量，返回可安全下发的正文。"""
        if not chunk:
            return ""

        self._pending += chunk
        out: list[str] = []

        while True:
            lowered = self._pending.lower()

            if self._in_think:
                index, tag_length = _find_earliest(lowered, CLOSE_TAGS)
                if index < 0:
                    # 闭标签还没出现（也可能被切在下一段里），只留可能跨界的那点尾巴
                    keep = _MAX_TAG_LEN - 1
                    if len(self._pending) > keep:
                        self._pending = self._pending[-keep:]
                    break
                self._pending = self._pending[index + tag_length :]
                self._in_think = False
                continue

            index, tag_length = _find_earliest(lowered, OPEN_TAGS)
            if index >= 0:
                # 标签之前的正文是安全的，先下发
                out.append(self._pending[:index])
                self._pending = self._pending[index + tag_length :]
                self._in_think = True
                continue

            keep = _trailing_prefix_len(self._pending)
            if keep > 0:
                cutoff = len(self._pending) - keep
                out.append(self._pending[:cutoff])
                self._pending = self._pending[cutoff:]
                break

            out.append(self._pending)
            self._pending = ""
            break

        return "".join(out)

    def flush(self) -> str:
        """流结束时调用，返回残留正文；未闭合的思考块整段丢弃。"""
        if self._in_think:
            self._pending = ""
            return ""
        tail = self._pending
        self._pending = ""
        return tail
