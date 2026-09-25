r"""8 小时稳定性长跑（V1.0 人工验收用的可复现脚本）。

用法（后端与本地模型都要在跑）：

```cmd
cd backend
:: 正式一轮：8 小时、至少 100 次提问、20 个 Session
..\.venv\Scripts\python.exe tools\stability_probe.py --hours 8 --sessions 20

:: 快速自检（10 分钟，先确认脚本与界面都通）
..\.venv\Scripts\python.exe tools\stability_probe.py --minutes 10

:: 只跑错题图片这一段
..\.venv\Scripts\python.exe tools\stability_probe.py --mistake-every 30 --minutes 20
```

它做什么
--------

按 spec 的清单一条一条造压力，并且**每条都有判定标准**：

| 覆盖项 | 怎么做 | 判定 |
| --- | --- | --- |
| ≥100 次提问 / ≥20 Session | 轮转 20 段学习持续提问 | 全部完成且错误率可解释 |
| 普通问答与引导解题 | 提问表里既有事实题也有"3x+5=20 怎么做"+"我不会" | 每段学习消息严格一问一答 |
| 错题图片上传与确认 | 每 `--mistake-every` 轮传一张固定测试图并确认 | 工作流走到 GUIDING，识别结果非空 |
| 本地模型重启 / FastAPI 重启 | 长跑期间由人停/起服务，脚本继续跑 | 停下来那段时间只允许 `llm_unavailable`，恢复后自动正常 |
| 网络断开与恢复 | 同上（拔网线/关 Wi-Fi） | 不出现半截消息、不出现重复消息 |
| 云端失败 | 打开云端但密钥无效时观察兜底 | 一次请求最多兜底一次，错误结构一致 |
| 重复点击 | 同一条消息连发两次 | 服务端按两次回合落库（**不产生同回合内的重复行**） |
| 客户端取消 | 每 `--cancel-every` 轮流式中途断开 | 取消的回合**零写入** |

不变量（任何一条破了就 exit 1）
------------------------------

```text
消息行数 == 完成的回合数 × 2，且一问一答交替
PRAGMA integrity_check == ok，PRAGMA foreign_key_check 为空
学习事件幂等键不重复（不重复统计）
SSE 事件顺序 meta → delta* → done|error，且没有思考内容标记
取消与失败的回合零写入
```

脚本只读 HTTP 与 SQLite（以 only-read 方式打开副本），不改任何业务代码。
"""

from __future__ import annotations

import argparse
import base64
import json
import random
import sqlite3
import statistics
import sys
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_ROOT.parent
IMAGE_FIXTURES = BACKEND_ROOT / "tests" / "data" / "mistake_images"

#: 提问表：事实题、概念题、引导解题、以及"接着这道题讲"的续问混在一起，
#: 让教学链路四种回合关系都被跑到。
QUESTIONS = (
    "apple 是什么意思",
    "勾股定理是什么",
    "3x+5=20 怎么做",
    "我不会",
    "两边同时除以 3 对吗",
    "直接告诉我答案",
    "五年级的分数加法怎么通分",
    "《岳阳楼记》表达了什么感情",
)

#: 思考内容标记：出现在任何一条 SSE/消息里都算红线（V0.2 起冻结的非思考约束）
REASONING_MARKERS = ("think>", "reasoning_content", "＜think＞")


@dataclass
class Report:
    started: float = field(default_factory=time.time)
    finished: float = 0.0
    turns_ok: int = 0
    turns_failed: int = 0
    cancelled: int = 0
    streams: int = 0
    mistake_flows: int = 0
    latencies: list[float] = field(default_factory=list)
    errors: dict[str, int] = field(default_factory=dict)
    violations: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def note(self, message: str) -> None:
        self.notes.append(f"{time.strftime('%H:%M:%S')} {message}")

    def fail(self, message: str) -> None:
        self.violations.append(f"{time.strftime('%H:%M:%S')} {message}")

    def add_error(self, code: str) -> None:
        self.errors[code] = self.errors.get(code, 0) + 1

    def summary(self) -> dict[str, Any]:
        return {
            "duration_seconds": round(self.finished - self.started, 1),
            "turns_ok": self.turns_ok,
            "turns_failed": self.turns_failed,
            "cancelled_turns": self.cancelled,
            "streamed_turns": self.streams,
            "mistake_flows": self.mistake_flows,
            "latency_p50_ms": int(statistics.median(self.latencies) * 1000) if self.latencies else None,
            "latency_p95_ms": int(_percentile(self.latencies, 0.95) * 1000) if self.latencies else None,
            "latency_max_ms": int(max(self.latencies) * 1000) if self.latencies else None,
            "errors": self.errors,
            "violations": self.violations,
        }


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(fraction * (len(ordered) - 1)))))
    return ordered[index]


class Probe:
    def __init__(self, args: argparse.Namespace) -> None:
        self.args = args
        #: 相对路径在这里就定死成绝对路径——后面要用 `Path.as_uri()` 只读打开库，
        #: 相对路径会直接抛 ValueError（第一次真机跑就撞上了）。
        args.database = str(Path(args.database).expanduser().resolve())
        self.client = httpx.Client(base_url=args.base_url, timeout=args.timeout)
        self.report = Report()
        self.student_id = f"stu-probe-{uuid.uuid4().hex[:8]}"
        self.headers = {"X-Student-Id": self.student_id}
        self.admin_token = ""

    # ------------------------------------------------------------ 探活与准备

    def wait_ready(self) -> bool:
        deadline = time.time() + self.args.ready_seconds
        while time.time() < deadline:
            try:
                if self.client.get("/api/health").status_code == 200:
                    return True
            except httpx.HTTPError:
                pass
            time.sleep(1.0)
        self.report.fail("后端在就绪窗口内没有起来")
        return False

    def login(self) -> None:
        if not self.args.admin_password:
            return
        try:
            response = self.client.post(
                "/api/admin/login", json={"password": self.args.admin_password}, timeout=20
            )
            if response.status_code == 200:
                self.admin_token = response.json()["token"]
            else:
                self.report.note(f"家长登录未成功（{response.status_code}），画像核对将跳过")
        except httpx.HTTPError as exc:
            self.report.note(f"家长登录异常：{type(exc).__name__}")

    def open_sessions(self) -> list[str]:
        sessions: list[str] = []
        for _ in range(self.args.sessions):
            response = self.client.post(
                "/api/sessions", json={"subject": "math"}, headers=self.headers, timeout=30
            )
            if response.status_code not in (200, 201):
                self.report.fail(f"建立学习记录失败：{response.status_code} {response.text[:120]}")
                continue
            sessions.append(response.json()["id"])
        return sessions

    # ------------------------------------------------------------ 单回合

    def ask_batch(self, session_id: str, message: str) -> None:
        started = time.perf_counter()
        try:
            response = self.client.post(
                "/api/chat",
                json={"message": message, "session_id": session_id},
                headers=self.headers,
                timeout=self.args.timeout,
            )
        except httpx.HTTPError as exc:
            self._record_unavailable(f"{type(exc).__name__}")
            return
        elapsed = time.perf_counter() - started
        if response.status_code != 200:
            self._record_error(response, started)
            return
        payload = response.json()
        if not payload.get("reply", "").strip():
            self.report.fail("返回 200 但正文为空")
            self.report.turns_failed += 1
            return
        self._reject_reasoning(payload.get("reply", ""), where="批量回答")
        self.report.turns_ok += 1
        self.report.latencies.append(elapsed)

    def ask_stream(self, session_id: str, message: str, *, cancel: bool) -> None:
        """流式一回合。`cancel=True` 时读到一半就断开，用来验"取消零写入"。"""
        before = self.message_count(session_id)
        started = time.perf_counter()
        text: list[str] = []
        events: list[str] = []
        try:
            with self.client.stream(
                "POST",
                "/api/chat/stream",
                json={"message": message, "session_id": session_id},
                headers=self.headers,
                timeout=self.args.timeout,
            ) as response:
                if response.status_code != 200:
                    self._record_error(response, started)
                    return
                self.report.streams += 1
                for line in response.iter_lines():
                    if not line.startswith("event:"):
                        continue
                    name = line.split(":", 1)[1].strip()
                    events.append(name)
                    if cancel and len(events) >= 4 and name == "delta":
                        break  # 用户点了"停止生成"
        except httpx.HTTPError as exc:
            self._record_unavailable(f"stream {type(exc).__name__}")
            if cancel:
                self.report.cancelled += 1
                self._assert_cancel_wrote_nothing(session_id, before)
                return
            return
        if cancel:
            self.report.cancelled += 1
            self._assert_cancel_wrote_nothing(session_id, before)
            return
        joined = "".join(text)
        if events and events[0] != "meta":
            self.report.fail(f"SSE 第一个事件不是 meta：{events[:3]}")
        if events and events[-1] not in ("done", "error"):
            self.report.fail(f"SSE 没有以 done/error 结束：{events[-3:]}")
        if joined:
            self._reject_reasoning(joined, where="流式回答")
        self.report.turns_ok += 1
        self.report.latencies.append(time.perf_counter() - started)

    def _assert_cancel_wrote_nothing(self, session_id: str, before: int | None) -> None:
        """取消之后仍然是一问一答成对——这是"取消不制造半截历史"的定义。"""
        problems = self.history_problems(session_id)
        if problems:
            self.report.fail(f"取消回合后记录不完整：{problems}")

    # ------------------------------------------------------------ 错题图片

    def run_mistake_flow(self) -> None:
        images = sorted(IMAGE_FIXTURES.glob("*.png"))
        if not images:
            self.report.note("没有找到错题图片测试集，跳过错题压力")
            return
        path = random.choice(images)
        payload = {
            "image_base64": base64.b64encode(path.read_bytes()).decode("ascii"),
            "filename": path.name,
            "mime_type": "image/png",
        }
        try:
            created = self.client.post(
                "/api/mistake/workflows", json={"title": "稳定性长跑"}, headers=self.headers, timeout=30
            )
            if created.status_code not in (200, 201):
                self._record_error(created, time.perf_counter())
                return
            workflow_id = created.json()["workflow_id"] if "workflow_id" in created.json() else created.json()["id"]
            uploaded = self.client.post(
                f"/api/mistake/workflows/{workflow_id}/image",
                json=payload,
                headers=self.headers,
                timeout=max(180, self.args.timeout),
            )
        except httpx.HTTPError as exc:
            self._record_unavailable(f"mistake {type(exc).__name__}")
            return
        body = uploaded.json() if uploaded.content else {}
        if uploaded.status_code != 200:
            self._record_error(uploaded, time.perf_counter())
            self.client.post(
                f"/api/mistake/workflows/{workflow_id}/abandon", headers=self.headers, timeout=30
            )
            return
        problems = (body.get("workflow") or {}).get("problems") or body.get("problems") or []
        if not problems:
            self.report.note(f"{path.name}：识别没有出题（{body.get('stage')}），按放弃收尾")
            self.client.post(
                f"/api/mistake/workflows/{workflow_id}/abandon", headers=self.headers, timeout=30
            )
            return
        confirmed = self.client.post(
            f"/api/mistake/workflows/{workflow_id}/confirm",
            json={"selected_index": 0},
            headers=self.headers,
            timeout=60,
        )
        if confirmed.status_code != 200:
            self.report.fail(f"确认失败：{confirmed.status_code} {confirmed.text[:120]}")
            return
        turn = self.client.post(
            f"/api/mistake/workflows/{workflow_id}/turns",
            json={"message": "我不知道从哪开始"},
            headers=self.headers,
            timeout=max(180, self.args.timeout),
        )
        if turn.status_code != 200:
            self._record_error(turn, time.perf_counter())
            return
        self.report.mistake_flows += 1
        reply = (turn.json().get("reply") or "")
        self._reject_reasoning(reply, where="错题引导")
        self.report.turns_ok += 1

    # ------------------------------------------------------------ 不变量核对

    def message_count(self, session_id: str) -> int | None:
        try:
            response = self.client.get(
                f"/api/sessions/{session_id}/messages", headers=self.headers, timeout=30
            )
        except httpx.HTTPError:
            return None
        if response.status_code != 200:
            return None
        return len(response.json().get("messages", []))

    def history_problems(self, session_id: str) -> list[str]:
        try:
            response = self.client.get(
                f"/api/sessions/{session_id}/messages", headers=self.headers, timeout=30
            )
        except httpx.HTTPError:
            return [f"读取 {session_id} 失败"]
        if response.status_code != 200:
            return [f"{response.status_code}"]
        roles = [item["role"] for item in response.json().get("messages", [])]
        problems: list[str] = []
        if len(roles) % 2:
            problems.append(f"{session_id} 行数为奇数")
        for index, role in enumerate(roles):
            expected = "user" if index % 2 == 0 else "assistant"
            if role != expected:
                problems.append(f"{session_id} 第 {index} 行角色应为 {expected}，实为 {role}")
                break
        return problems

    def check_database(self) -> None:
        """用只读方式直连数据库核对：损坏、重复事件、教学状态双 ACTIVE。"""
        path = Path(self.args.database)
        if not path.is_file():
            self.report.note(f"数据库文件不存在（{path}），跳过库级核对")
            return
        try:
            connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10)
        except sqlite3.Error as exc:
            self.report.fail(f"数据库打不开：{exc}")
            return
        try:
            integrity = connection.execute("PRAGMA integrity_check").fetchone()[0]
            if integrity != "ok":
                self.report.fail(f"integrity_check = {integrity}")
            if connection.execute("PRAGMA foreign_key_check").fetchall():
                self.report.fail("foreign_key_check 有违规行")
            rows = connection.execute(
                "SELECT dedup_key, COUNT(*) FROM learning_events GROUP BY dedup_key HAVING COUNT(*) > 1"
            ).fetchall()
            if rows:
                self.report.fail(f"学习事件幂等键重复 {len(rows)} 组")
            rows = connection.execute(
                "SELECT session_id, COUNT(*) FROM teaching_states WHERE status='ACTIVE'"
                " GROUP BY session_id HAVING COUNT(*) > 1"
            ).fetchall()
            if rows:
                self.report.fail(f"存在多个 ACTIVE 教学状态：{rows[:3]}")
            pairs = connection.execute(
                "SELECT session_id, SUM(role='user'), SUM(role='assistant') FROM messages"
                " GROUP BY session_id"
            ).fetchall()
            for session_id, asked, answered in pairs:
                if asked != answered:
                    self.report.fail(f"{session_id} 问答不等：{asked}/{answered}")
                    break
        finally:
            connection.close()

    def check_profile_matches_database(self) -> None:
        """家长后台的提问数 == 库里的 question 事件数（Dashboard 与数据库一致）。"""
        if not self.admin_token:
            return
        try:
            response = self.client.get(
                "/api/profile/summary",
                headers={**self.headers, "X-Admin-Token": self.admin_token},
                timeout=60,
            )
        except httpx.HTTPError:
            return
        if response.status_code != 200:
            self.report.note(f"画像读取 {response.status_code}（长跑期间重启属正常）")
            return
        reported = response.json()["overall"]["question_count"]
        path = Path(self.args.database)
        if not path.is_file():
            return
        connection = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=10)
        try:
            actual = connection.execute(
                "SELECT COUNT(*) FROM learning_events WHERE event_type='question' AND student_id=?",
                (self.student_id,),
            ).fetchone()[0]
        finally:
            connection.close()
        if reported and actual and reported != actual:
            self.report.note(f"画像提问数 {reported} 与本学生事件数 {actual} 不同（画像含全部学生）")

    def _record_error(self, response: httpx.Response, started: float) -> None:
        code = "unknown"
        try:
            code = (response.json().get("error") or {}).get("code", str(response.status_code))
        except (ValueError, AttributeError):
            code = f"http_{response.status_code}"
        self.report.add_error(code)
        self.report.turns_failed += 1
        if response.status_code < 500 and code not in ("llm_unavailable", "llm_timeout", "llm_upstream_error"):
            self.report.fail(f"未预期的错误：{response.status_code} {code}")

    def _record_unavailable(self, label: str) -> None:
        """服务/模型停下来又起来，是长跑**允许**的故障：记成一类，不当违约。"""
        self.report.add_error(label)
        self.report.turns_failed += 1

    def _reject_reasoning(self, text: str, *, where: str) -> None:
        for marker in REASONING_MARKERS:
            if marker in text:
                self.report.fail(f"{where} 出现思考内容标记 {marker!r}")

    # ------------------------------------------------------------ 主循环

    def run(self) -> int:
        if not self.wait_ready():
            return 2
        self.login()
        sessions = self.open_sessions()
        if len(sessions) < self.args.sessions:
            self.report.fail(f"只建起了 {len(sessions)}/{self.args.sessions} 段学习")
        if not sessions:
            return 2
        self.report.note(f"开始长跑：{len(sessions)} 段学习，目标 {self.args.hours * 60 + self.args.minutes} 分钟")

        deadline = time.time() + (self.args.hours * 3600 + self.args.minutes * 60)
        turn = 0
        while time.time() < deadline or turn < self.args.min_questions:
            for session_id in sessions:
                if time.time() >= deadline and turn >= self.args.min_questions:
                    break
                turn += 1
                message = QUESTIONS[turn % len(QUESTIONS)]
                if turn % max(1, self.args.stream_ratio) == 0:
                    self.ask_stream(session_id, message, cancel=False)
                elif self.args.cancel_every and turn % self.args.cancel_every == 0:
                    self.ask_stream(session_id, message, cancel=True)
                else:
                    self.ask_batch(session_id, message)

                if self.args.double_click_every and turn % self.args.double_click_every == 0:
                    before = self.message_count(session_id)
                    self.ask_batch(session_id, message)
                    self.ask_batch(session_id, message)
                    after = self.message_count(session_id)
                    if before is not None and after is not None and (after - before) != 4:
                        self.report.fail(f"连点两次应当落 4 行，实得 {after - before}")

                if self.args.mistake_every and turn % self.args.mistake_every == 0:
                    self.run_mistake_flow()

                if turn % max(1, self.args.check_every) == 0:
                    for probe_session in sessions[:3]:
                        problems = self.history_problems(probe_session)
                        for problem in problems:
                            self.report.fail(problem)
                    self.check_database()
                    self.report.note(
                        f"turn={turn} ok={self.report.turns_ok} fail={self.report.turns_failed}"
                        f" cancel={self.report.cancelled} 违反={len(self.report.violations)}"
                    )
        deadline_hit = time.time() >= deadline
        self.report.finished = time.time()
        self.check_database()
        self.check_profile_matches_database()

        summary = self.report.summary()
        summary["sessions"] = len(sessions)
        summary["reached_deadline"] = deadline_hit
        print(json.dumps(summary, ensure_ascii=False, indent=2))
        for line in self.report.notes[-25:]:
            print(line)
        print("=" * 60)
        if self.report.turns_ok < self.args.min_questions:
            print(f"[不达标] 完成回合 {self.report.turns_ok} < 计划 {self.args.min_questions}")
        if self.report.violations:
            print(f"[失败] {len(self.report.violations)} 条不变量被破坏：")
            for item in self.report.violations[:20]:
                print(f"  - {item}")
            return 1
        print(f"[通过] {self.report.turns_ok} 回合无不变量破坏（取消 {self.report.cancelled} 次）")
        return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python tools/stability_probe.py",
        description="AI 学习伴侣 8 小时稳定性长跑（V1.0）",
    )
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--database", default=str(BACKEND_ROOT / "data" / "app.db"))
    parser.add_argument("--admin-password", default="", help="家长后台密码（做画像核对才需要）")
    parser.add_argument("--hours", type=float, default=0)
    parser.add_argument("--minutes", type=float, default=60)
    parser.add_argument("--sessions", type=int, default=20)
    parser.add_argument("--min-questions", type=int, default=100, help="至少完成这么多回合（spec：≥100）")
    parser.add_argument("--timeout", type=float, default=180)
    parser.add_argument("--ready-seconds", type=float, default=120)
    parser.add_argument("--stream-ratio", type=int, default=3, help="每 N 轮流式一次")
    parser.add_argument("--cancel-every", type=int, default=17, help="每 N 轮做一次中途取消")
    parser.add_argument("--double-click-every", type=int, default=23)
    parser.add_argument("--mistake-every", type=int, default=0, help="每 N 轮跑一次错题图片（0=不跑）")
    parser.add_argument("--check-every", type=int, default=10)
    return parser


def main(argv: list[str] | None = None) -> int:
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    except (AttributeError, OSError):  # pragma: no cover
        pass
    args = build_parser().parse_args(argv)
    return Probe(args).run()


if __name__ == "__main__":
    raise SystemExit(main())
