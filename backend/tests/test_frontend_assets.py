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

from app.db.schema import SESSION_SUBJECTS

FRONTEND_DIR = Path(__file__).resolve().parents[2] / "frontend"

#: 匹配 `<script src="x">` / `<link href="x">` 里的本地资源。
#:
#: 只认这两类标签：`<a href>` 是**页面链接**（指向路由 —— 例如 V0.9 的
#: `/dashboard` 家长后台），不是磁盘上的静态文件；把它们一起收进来会把
#: 正常链接误判成"缺失资源"（V0.9 踩过）。
_ASSET_RE = re.compile(
    r'<script[^>]*\ssrc\s*=\s*"([^"]+)"|<link[^>]*\shref\s*=\s*"([^"]+)"'
)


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
        for match in _ASSET_RE.findall(html)
        for asset in match
        if asset and not asset.startswith(("http://", "https://", "//", "data:"))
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


# ------------------------------------------------------------- V0.4 会话 UI


def test_index_has_the_session_controls() -> None:
    """「开始学习」「结束本次学习」这些元素不能被误删（app.js 直接按 id 取）。"""
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")

    for element_id in (
        'id="session-bar"',
        'id="session-text"',
        'id="start-session"',
        'id="end-session"',
        'id="subject-picker"',
        'id="welcome-note"',
    ):
        assert element_id in html, f"index.html 缺少 {element_id}"


def test_subject_picker_offers_all_four_subjects() -> None:
    """科目按钮必须与后端 SESSION_SUBJECTS 一一对应，否则点了会 422。"""
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")

    for subject in SESSION_SUBJECTS:
        assert f'data-subject="{subject}"' in html, f"缺少科目按钮：{subject}"


def test_app_script_calls_the_session_endpoints() -> None:
    """三个 Session 接口都必须在脚本里被调用到（否则界面上的按钮是死的）。"""
    script = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")

    assert "/api/sessions" in script
    assert "/end" in script
    assert "/messages" in script


def test_app_script_sends_the_student_header_and_session_id() -> None:
    """持续对不上这两个字段，V0.4 的落库与恢复就完全不生效。"""
    script = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")

    assert "X-Student-Id" in script
    assert "session_id" in script
    assert "aiStudy.sessionId" in script
    assert "aiStudy.studentId" in script


# ------------------------------------------------------------- 空记录不留痕


def _function_body(script: str, name: str) -> str:
    """按大括号配对取出 `name` 的函数体。

    只做文本检查够用；这些函数体里没有带大括号的字符串字面量。
    """
    start = script.index("function " + name)
    opening = script.index("{", start)
    depth = 0
    for index in range(opening, len(script)):
        char = script[index]
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return script[opening : index + 1]
    raise AssertionError(f"没有找到 {name} 的函数体")


def test_app_script_delays_session_creation_until_the_first_message() -> None:
    """「开始学习」不许立刻建后端记录。

    守的是「0 条记录不保存」：选了科目但一条都没问的时候，数据库里不该留下
    这段学习的空壳（否则刷新页面还会恢复出一段空白对话）。
    """
    script = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")

    begin = _function_body(script, "beginStudy")
    assert "pendingSubject" in begin, "beginStudy 应该把科目先放内存里"
    assert "createSessionRequest" not in begin, "beginStudy 不该创建 Session"
    assert "writeStored" not in begin, "beginStudy 不该写本地记录"

    ensure = _function_body(script, "ensureSessionId")
    assert "createSessionRequest" in ensure, "真正的创建应该发生在发第一条消息时"
    assert "adoptSession" in ensure

    # 发送流程必须在发请求之前拿到 session id
    send = _function_body(script, "sendMessage")
    assert "ensureSessionId" in send
    assert "pendingSubject" in send


def test_app_script_only_remembers_a_session_after_it_has_content() -> None:
    """`session_id` 只在第一个回合落库之后才写 localStorage。"""
    script = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")

    adopt = _function_body(script, "adoptSession")
    assert "writeStored" not in adopt, "刚建完记录时还不该写本地 id"

    persist = _function_body(script, "persistSessionId")
    assert "writeStored" in persist

    note = _function_body(script, "noteSavedTurn")
    assert "persistSessionId" in note, "落库之后才允许记住这段学习"


def test_restore_skips_a_session_without_any_message() -> None:
    """兜底：万一本地留下了 0 条记录的 id，刷新时也不该恢复成空白对话。"""
    script = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")

    restore = _function_body(script, "restoreSession")
    assert "payload.messages" in restore
    assert "dropSession" in restore


def test_session_bar_never_says_zero_saved() -> None:
    """会话条要么说「还没保存任何内容」，要么说「已保存 N 条」，不说 0 条。"""
    script = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")
    styles = (FRONTEND_DIR / "styles.css").read_text(encoding="utf-8")

    assert "已保存 0 条" not in script
    assert "还没有保存任何内容" in script
    assert "准备学习" in script
    # 只选了科目时的样式也要有，否则会话条看起来和未开始一样
    assert '.session-bar[data-state="pending"]' in styles


# ---------------------------------------------------------------- V1.0 家长入口


def test_student_page_does_not_advertise_the_parent_dashboard() -> None:
    """学生页面上不该出现"家长后台"这个入口（V1.0 验收项：学生不能直接进入后台）。

    数据本身要令牌才读得到（`test_admin_auth.py` 钉住），但**入口挂在学生屏幕上**
    就等于告诉孩子"点这里去翻家长的东西"。家长从地址栏打开 `/dashboard`。
    """
    html = (FRONTEND_DIR / "index.html").read_text(encoding="utf-8")
    script = (FRONTEND_DIR / "app.js").read_text(encoding="utf-8")

    assert "/dashboard" not in html, "学生端页面不得链接到家长后台"
    assert "家长后台" not in html
    assert "/dashboard" not in script


def test_dashboard_page_gates_everything_behind_the_admin_token() -> None:
    """后台页面自己带着登录门；令牌放 sessionStorage，不放 Cookie / localStorage。"""
    html = (FRONTEND_DIR / "dashboard.html").read_text(encoding="utf-8")
    script = (FRONTEND_DIR / "dashboard.js").read_text(encoding="utf-8")

    assert 'id="gate"' in html and "家长登录" in html
    assert "sessionStorage" in script
    assert "X-Admin-Token" in script
    # 令牌绝不能进 localStorage：那会跨标签页、跨会话长期留着
    assert "localStorage.setItem(ADMIN_TOKEN_KEY" not in script
    assert 'localStorage.setItem("aiStudy.adminToken' not in script
    # 后台内容整体在 #panel 里，未登录时不显示
    assert 'id="panel" hidden' in html
    # 表单控件全部由接口返回的元数据渲染：页面里不该出现任何一项的键名清单
    assert "settingsItems" in script and "item.choices" in script
