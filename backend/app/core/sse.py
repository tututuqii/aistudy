"""SSE（Server-Sent Events）事件编码。

V0.3 的流式聊天只用四种事件，事件名固定，不允许出现其他名字：

```text
meta   一次，流开始后立即发送，携带本次使用的 provider / model
delta  零到多次，每次都带一段新增的最终回答正文
done   一次，正常结束时发送，带字数 / 结束原因 / 耗时
error  零或一次，出错时发送（此时不再发 done）
```

编码遵循 SSE 规范，每个事件以空行结束：

```text
event: delta
data: {"text":"勾"}

```

`data` 一律是**单行** JSON：`json.dumps` 会把换行转义成 `\\n`，所以前端不需要
处理 SSE 规范里的多行 data 拼接。中文不转义成 `\\uXXXX`（配合 UTF-8 传输更省流量）。
"""

from __future__ import annotations

import json
from typing import Any

#: 允许的事件名。多一个都不行——前端只认这四个。
SSE_EVENTS: tuple[str, ...] = ("meta", "delta", "done", "error")

#: SSE 响应的媒体类型（Starlette 会自动补 `; charset=utf-8`）
SSE_MEDIA_TYPE = "text/event-stream"


def sse_event(event: str, data: dict[str, Any] | None = None) -> str:
    """把一个事件编码成符合 SSE 规范的字符串。

    `data` 为 `None` 或空字典时只发事件名，不带 data 字段。
    """
    if event not in SSE_EVENTS:
        raise ValueError(f"未定义的事件名：{event!r}，允许的是 {', '.join(SSE_EVENTS)}")
    if not data:
        return f"event: {event}\n\n"
    payload = json.dumps(data, ensure_ascii=False, default=str)
    return f"event: {event}\ndata: {payload}\n\n"
