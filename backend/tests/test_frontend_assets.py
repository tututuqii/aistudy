"""前端静态资源完整性测试。

前端是**零构建步骤**的纯静态页面，JS 里的语法错误不会在 Python 侧暴露出来，
唯一的表现是页面静默降级（例如 Markdown 完全没生效），很容易被忽略。

真实案例：`frontend/markdown.js` 的文档注释里写了 `-/*/+`，其中的 `*/`
把块注释提前结束掉，整个文件语法错误、`window.AIStudyMarkdown` 变成 undefined，
`app.js` 于是回退到纯文本渲染——页面看着能用，只是格式全丢了。
`node --check` 能在一秒内抓到这种问题。

本机没有 node 时这些用例会自动跳过，不会让测试套件在别人的机器上失败。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path

import pytest

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"

#: 匹配 `<script src="x">` / `<link href="x">` 里的本地资源
_ASSET_RE = re.compile(r'(?:src|href)\s*=\s*"([^"]+)"')


def _find_node() -> str | None:
    """找一个可用的 node：先看 PATH，再看常见安装位置。"""
    found = shutil.which("node") or shutil.which("node.exe")
    if found:
        return found

    candidates: list[Path] = []
    for key in ("ProgramFiles", "ProgramFiles(x86)"):
        base = os.environ.get(key)
        if base:
            candidates.append(Path(base) / "nodejs" / "node.exe")
    # 本机 WorkBuddy 自带的 node（仅作兜底，找不到就跳过）
    managed = Path.home() / ".workbuddy" / "binaries" / "node" / "versions"
    if managed.is_dir():
        candidates.extend(sorted(managed.glob("*/node.exe")))

    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return None


NODE = _find_node()


def test_frontend_directory_exists() -> None:
    assert FRONTEND_DIR.is_dir()
    assert (FRONTEND_DIR / "index.html").is_file()


def test_assets_referenced_by_index_all_exist() -> None:
    """index.html 里引用的本地资源必须真实存在，否则页面会缺样式或缺脚本。"""
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    referenced = [
        asset
        for asset in _ASSET_RE.findall(html)
        if not asset.startswith(("http://", "https://", "//", "data:"))
    ]

    assert referenced, "index.html 里没有引用任何本地资源，检查一下解析逻辑"

    for asset in referenced:
        target = FRONTEND_DIR / asset.lstrip("/")
        assert target.is_file(), f"index.html 引用了不存在的资源：{asset}"


def test_markdown_script_is_loaded_before_app_script() -> None:
    """`markdown.js` 必须在 `app.js` 之前加载，否则渲染器还没就绪。"""
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")

    assert "markdown.js" in html, "index.html 没有引入 markdown.js"
    assert html.index("markdown.js") < html.index("app.js")


@pytest.mark.skipif(NODE is None, reason="本机没有 node，跳过 JS 语法检查")
@pytest.mark.parametrize("script", sorted(p.name for p in FRONTEND_DIR.glob("*.js")))
def test_javascript_files_have_valid_syntax(script: str) -> None:
    """用 node 做语法检查，兜住"注释提前结束"这类静默错误。"""
    result = subprocess.run(
        [NODE, "--check", script],
        cwd=str(FRONTEND_DIR),
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == 0, f"{script} 语法错误：\n{result.stdout}\n{result.stderr}"
