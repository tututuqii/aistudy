"""错题工作流服务（V0.6.7）：把"一次错题分析"从上传带到引导。

它是**领域层**：不写 SQL（那是 `app.db.repository`）、不碰 HTTP
（那是 `app.api.mistake`）、不认识 FastAPI。

六个操作
--------

```text
start(session_id)                     建一次分析，进入 AWAITING_IMAGE
load(workflow_id)                     读当前状态
submit_image(id, data=…)              存图 → 识别 → 等待确认（失败则退回等待上传）
confirm(id, selected_index=…, …)      确认 / 修正 / 选题 → 进入 GUIDING
abandon(id)                           放弃（幂等）
solve(id)                             标为已完成
```

三条刻意的设计
--------------

**一、先存图、再进 `EXTRACTING`。**
图片本身不合法（格式/大小/截断）是学生输入问题，这时**一个字段都不该改**——
否则一次误操作会把"等待确认"的状态打回"等待上传"，学生刚识别好的结果就没了。
所以校验失败时状态原地不动，只有真正开始识别了才落到 `EXTRACTING`。

**二、识别失败一定要退回 `AWAITING_IMAGE`。**
`EXTRACTING` 是唯一可能"卡住"的阶段（要跑一次几十分钟级的多模态推理）。
失败时若不退回去，界面会永远停在"正在识别"，学生只能刷新页面。
退回时顺手删掉刚存的图——它已经没用了，留着只是占地方。

**三、"没识别到题目"不是错误，是一个结果。**
图里没有题、拍糊了、拍的根本不是作业——这些都是**诚实的观察**。
这时返回 `AWAITING_IMAGE` + `last_error` 说明原因（HTTP 200），
而不是抛一个 500。前端据此提示"请换一张更清晰的照片"。
真正的故障（模型不可用、结果结构非法）才走异常。

引导阶段不在这里实现
--------------------

进入 `GUIDING` 之后，"该怎么讲这道错题"完全交给教学引擎：用
`TeachingStrategy.MISTAKE_ANALYSIS` 建教学状态，之后由既有的状态机推进提示等级、
由既有的编译器产出 Prompt。**没有第二套状态机**，这个服务也不参与教学决策。
"""

from __future__ import annotations

import asyncio
import json

from app.core.logging import get_logger
from app.db.repository import (
    MistakeWorkflowRecord,
    MistakeWorkflowWrite,
    Repository,
)
from app.llm.base import LLMImage
from app.mistake.errors import (
    InvalidQuestionSelectionError,
    MistakeStageError,
    MistakeWorkflowNotFoundError,
)
from app.mistake.models import MistakeWorkflow, build_workflow
from app.mistake.states import MistakeStage, advance_stage, can_accept_image
from app.vision.errors import InvalidExtractionError
from app.vision.extractor import SOURCE_VISION, VisionExtractor
from app.vision.images import ALLOWED_MIME_TYPES, ImageInfo, ImageStore
from app.vision.models import (
    DEFAULT_LOW_CONFIDENCE_THRESHOLD,
    ExtractionResult,
    build_extracted_question,
    build_extraction_result,
)

__all__ = [
    "SOURCE_MANUAL_CORRECTION",
    "MistakeWorkflowService",
    "build_mistake_workflow_service",
]

logger = get_logger(__name__)

#: 学生改过识别结果后的来源标识
SOURCE_MANUAL_CORRECTION = "manual_correction"

#: "没识别到题目"给学生看的话。措辞里给了下一步动作，避免只说"失败"。
NO_QUESTION_NOTICE = "没有在这张图里认出题目。换一张更清晰、光线更好的照片再试一次。"


def _extraction_to_json(result: ExtractionResult) -> str:
    """把识别结果序列化成一个 JSON 字符串存进库里。

    用 `ensure_ascii=False`：中文原样存，`sqlite3` 命令行里直接看得懂，
    排查"这道题识别成什么样"时不用再解码一遍。
    """
    return json.dumps(result.to_dict(), ensure_ascii=False)


def _extraction_from_json(raw: str | None) -> ExtractionResult | None:
    """从库里读回识别结果。

    读回来的内容**同样过一次构造校验**：库里的数据可能来自更早的版本，
    或者被人手工改过，不能因为"是自己写的"就跳过校验。

    **读不合法时整份按"没有结果"处理，而不是抛异常、也不是跳过坏成员。**
    两条理由：

    - 抛异常会让一行坏数据把这次分析永久锁死——学生刷新多少次都是 500，
      而他其实只需要重新传一张图；读库失败应当是"降级"而不是"崩溃"；
    - 更不能只丢掉坏的那一道题：`selected_index` 记的是**下标**，
      少一道题就会让下标整体前移，"讲这道题"变成"讲另一道题"——
      这种错学生根本看不出来。所以要么整份可用，要么整份不要。
    """
    if not raw:
        return None
    try:
        data = json.loads(raw)
    except ValueError:
        logger.warning("库里存的识别结果不是合法 JSON，按没有结果处理")
        return None
    if not isinstance(data, dict):
        logger.warning("库里存的识别结果不是对象，按没有结果处理")
        return None

    raw_questions = data.get("questions")
    if not isinstance(raw_questions, list):
        logger.warning("库里存的识别结果缺少 questions 数组，按没有结果处理")
        return None

    questions = []
    for index, item in enumerate(raw_questions):
        if not isinstance(item, dict):
            logger.warning(
                "库里存的识别结果第 %d 项不是对象，整份按没有结果处理", index
            )
            return None
        try:
            questions.append(
                build_extracted_question(
                    question_text=item.get("question_text", ""),
                    student_steps=item.get("student_steps", []),
                    student_answer=item.get("student_answer", ""),
                    teacher_marks=item.get("teacher_marks", []),
                    suspected_error_step=item.get("suspected_error_step", ""),
                    error_type=item.get("error_type", ""),
                    confidence=item.get("confidence", 0.0),
                    origin=f"stored#{index}",
                )
            )
        except InvalidExtractionError:
            logger.warning(
                "库里存的识别结果第 %d 项不合法，整份按没有结果处理", index
            )
            return None

    try:
        return build_extraction_result(
            questions,
            source=data.get("source") or SOURCE_VISION,
            low_confidence_threshold=data.get(
                "low_confidence_threshold", DEFAULT_LOW_CONFIDENCE_THRESHOLD
            ),
        )
    except InvalidExtractionError:
        logger.warning("库里存的识别结果不合法（顶层字段），整份按没有结果处理")
        return None


def _image_info_of(record: MistakeWorkflowRecord) -> ImageInfo | None:
    """从库行还原图片元信息；字段不齐时返回 `None`（当作没传过图）。"""
    if not record.image_name:
        return None
    mime = record.image_mime_type or ""
    if mime not in ALLOWED_MIME_TYPES:
        logger.warning("库里的图片 MIME 不在白名单内：%r", mime)
        return None
    return ImageInfo(
        mime_type=mime,
        extension=ALLOWED_MIME_TYPES[mime],
        byte_size=int(record.image_byte_size or 0),
        width=record.image_width,
        height=record.image_height,
    )


def _to_contract(record: MistakeWorkflowRecord) -> MistakeWorkflow:
    """把数据层的一行翻译成领域契约对象。"""
    return build_workflow(
        id=record.id,
        session_id=record.session_id,
        stage=MistakeStage[record.stage],
        image_name=record.image_name,
        image_info=_image_info_of(record),
        extraction=_extraction_from_json(record.extraction_json),
        selected_index=record.selected_index,
        confirmed=bool(record.confirmed),
        last_error=record.last_error,
        created_at=record.created_at,
        updated_at=record.updated_at,
    )


def _write_for(workflow: MistakeWorkflow) -> MistakeWorkflowWrite:
    """把领域对象翻译成"要写进库的那一行"。"""
    info = workflow.image_info
    return MistakeWorkflowWrite(
        stage=workflow.stage.name,
        image_name=workflow.image_name,
        image_mime_type=None if info is None else info.mime_type,
        image_byte_size=None if info is None else info.byte_size,
        image_width=None if info is None else info.width,
        image_height=None if info is None else info.height,
        extraction_json=(
            None
            if workflow.extraction is None
            else _extraction_to_json(workflow.extraction)
        ),
        selected_index=workflow.selected_index,
        confirmed=workflow.confirmed,
        last_error=workflow.last_error,
    )


class MistakeWorkflowService:
    """错题分析的读、写与阶段推进。

    依赖全部从构造函数注入：临时数据库 + 临时图片目录 + 假提取器，
    就足以把整条流程跑完，不需要真实模型、真实网络。
    """

    def __init__(
        self,
        repository: Repository,
        store: ImageStore,
        extractor: VisionExtractor,
        *,
        low_confidence_threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
    ) -> None:
        self._repository = repository
        self._store = store
        self._extractor = extractor
        self._threshold = float(low_confidence_threshold)

    @property
    def extractor_name(self) -> str:
        """当前提取器的实现标识（日志与健康检查用）。"""
        return self._extractor.name

    # ------------------------------------------------------------ 读

    def load(self, workflow_id: str) -> MistakeWorkflow:
        """读一次分析；不存在时抛 404。"""
        record = self._repository.get_mistake_workflow(workflow_id)
        if record is None:
            raise MistakeWorkflowNotFoundError(
                "这次错题分析不存在（可能已经被清理）",
                details={"workflow_id": workflow_id},
            )
        return _to_contract(record)

    def load_optional(self, workflow_id: str) -> MistakeWorkflow | None:
        record = self._repository.get_mistake_workflow(workflow_id)
        return None if record is None else _to_contract(record)

    # ------------------------------------------------------------ 写

    def start(self, session_id: str) -> MistakeWorkflow:
        """开一次新的错题分析。

        先把该 Session 上还没结束的分析标成 `ABANDONED`：一个 Session 同时
        只应该有一次进行中的错题分析，否则"当前这道错题"就没有确定含义了
        （教学状态也是这么处理的——同时只有一个 `ACTIVE`）。
        """
        abandoned = self._repository.abandon_unfinished_mistake_workflows(session_id)
        if abandoned:
            logger.info(
                "已放弃同 Session 上未完成的错题分析 %d 个 | session_id=%s",
                abandoned,
                session_id,
            )
        record = self._repository.create_mistake_workflow(session_id)
        logger.info(
            "错题分析已开始 | workflow_id=%s | session_id=%s", record.id, session_id
        )
        return _to_contract(record)

    def _persist(self, workflow: MistakeWorkflow) -> MistakeWorkflow:
        record = self._repository.write_mistake_workflow(
            workflow.id, _write_for(workflow)
        )
        return _to_contract(record)

    def _move(
        self,
        workflow: MistakeWorkflow,
        target: MistakeStage,
        **changes: object,
    ) -> MistakeWorkflow:
        """校验迁移并落库。非法的迁移会在 `advance_stage` 里抛 500。"""
        advance_stage(workflow.stage, target)
        updated_at = self._repository.now()
        moved = workflow.moved_to(target, updated_at=updated_at, **changes)
        return self._persist(moved)

    # ------------------------------------------------------------ 上传 + 识别

    async def submit_image(
        self,
        workflow_id: str,
        *,
        data: bytes,
        filename: str = "",
        declared_mime: str | None = None,
    ) -> MistakeWorkflow:
        """上传一张图并识别。

        顺序见模块文档：**存图 → 进 EXTRACTING → 识别**。任何一步失败都保证
        状态可解释（要么原地不动，要么退回 `AWAITING_IMAGE`）。
        """
        workflow = self.load(workflow_id)

        if workflow.is_terminal:
            raise MistakeStageError(
                f"这次错题分析已经{workflow.stage_label}，不能再上传图片",
                details={"stage": workflow.stage.name},
            )
        if not can_accept_image(workflow.stage):
            raise MistakeStageError(
                "正在识别上一张图片，请等它出结果；要换图请稍后再试",
                details={"stage": workflow.stage.name},
            )

        # 1) 存图。不合法会抛 422/…，此时状态一个字段都没动。
        stored = await asyncio.to_thread(
            self._store.save,
            workflow_id,
            data,
            filename=filename,
            declared_mime=declared_mime,
        )
        # 换图：把上一张删掉，避免一个工作流堆多张图（最小生命周期）
        self._discard_previous_image(workflow, keep=stored.name)

        working = workflow.moved_to(
            workflow.stage,
            updated_at=workflow.updated_at,
            image_name=stored.name,
            image_info=stored.info,
            last_error=None,
            selected_index=None,
            confirmed=False,
        )
        working = self._move(working, MistakeStage.EXTRACTING)

        # 2) 识别。上游故障照抛（状态已落回等待上传），"没识别到"则正常返回。
        image = LLMImage(
            mime_type=stored.info.mime_type,
            data_base64=await asyncio.to_thread(self._encode_base64, stored.name),
        )

        try:
            result = await self._extractor.extract(image)
        except Exception as exc:  # noqa: BLE001 - 要按类型决定"退回"还是"上抛"
            if isinstance(exc, asyncio.CancelledError):
                # 客户端断开：不能吞，也不能把状态改掉（下次请求会重新走）
                raise
            self._cleanup_after_failure(working, stored.name)
            # 注意传的是 `working`（阶段已是 EXTRACTING）而不是 `workflow`：
            # 回退迁移必须从**库里当前的阶段**出发，否则会撞上"原地迁移"这种非法迁移。
            self._back_to_awaiting_image(working, stored.name, exc)
            raise

        if result.is_empty:
            # "没识别到题目"是结果不是故障：退回等待上传，附上原因（HTTP 200）
            self._store.delete(stored.name)
            logger.info(
                "错题识别没有认出题目 | workflow_id=%s", workflow_id
            )
            return self._move(
                working,
                MistakeStage.AWAITING_IMAGE,
                image_name=None,
                image_info=None,
                extraction=None,
                selected_index=None,
                confirmed=False,
                last_error=NO_QUESTION_NOTICE,
            )

        return self._move(
            working,
            MistakeStage.AWAITING_CONFIRMATION,
            extraction=result,
            last_error=None,
        )

    def _encode_base64(self, name: str) -> str:
        """把已落盘的图片读成 base64（在子线程里做，不阻塞事件循环）。"""
        import base64

        return base64.b64encode(self._store.read(name)).decode("ascii")

    def _discard_previous_image(self, workflow: MistakeWorkflow, *, keep: str) -> None:
        if workflow.image_name and workflow.image_name != keep:
            self._store.delete(workflow.image_name)

    def _cleanup_after_failure(self, workflow: MistakeWorkflow, name: str) -> None:
        if workflow.image_name == name:
            self._store.delete(name)

    def _back_to_awaiting_image(
        self,
        workflow: MistakeWorkflow,
        image_name: str,
        exc: BaseException,
    ) -> None:
        """识别失败后把状态退回"等待上传"，并记下原因。

        这里**吞掉**了落库异常：识别本身已经失败了，抛出的应该是那个原始原因
        （学生要看到"识别不了"），而不是"状态写不回去"这种附带问题。
        """
        notice = getattr(exc, "message", None) or str(exc) or "识别失败，请重新上传"
        try:
            self._move(
                workflow,
                MistakeStage.AWAITING_IMAGE,
                image_name=None,
                image_info=None,
                extraction=None,
                selected_index=None,
                confirmed=False,
                last_error=str(notice),
            )
        except Exception:  # pragma: no cover - 落库失败时的兜底日志
            logger.exception("识别失败后回退状态也失败了 | workflow_id=%s", workflow.id)

    # ------------------------------------------------------------ 确认 / 修正

    def confirm(
        self,
        workflow_id: str,
        *,
        selected_index: int | None = None,
        questions: list[dict[str, object]] | None = None,
    ) -> MistakeWorkflow:
        """学生确认（可以带修正）并选定一道题，进入引导。

        - `questions` 给了就用它**整体替换**识别结果（来源记为
          `manual_correction`）——学生改的是内容，不是"打补丁"，
          整体替换才不会出现"一半新一半旧"的混合结果；
        - `selected_index` 在只有一道题时可以省略；多题时必须显式给出，
          系统不替学生挑题，更不会把整页题连着讲。

        确认之后原图**立即删除**，并把工作流上的图片信息一并清掉：
        引导是纯文本对话，原图不再参与任何后续环节。留着一个"库里说有图、
        磁盘上已经没有"的半状态，只会让下次读出来的人去猜。
        """
        workflow = self.load(workflow_id)

        if workflow.stage is not MistakeStage.AWAITING_CONFIRMATION:
            raise MistakeStageError(
                f"当前是「{workflow.stage_label}」，还不能确认识别结果",
                details={"stage": workflow.stage.name},
            )
        if workflow.extraction is None:
            raise MistakeStageError(
                "还没有识别结果可以确认",
                details={"stage": workflow.stage.name},
            )

        extraction = workflow.extraction
        if questions is not None:
            extraction = self._build_corrected(questions)

        index = self._resolve_selection(selected_index, extraction)

        confirmed = self._move(
            workflow,
            MistakeStage.GUIDING,
            extraction=extraction,
            selected_index=index,
            confirmed=True,
            last_error=None,
            image_name=None,
            image_info=None,
        )
        self._store.delete_for_workflow(workflow_id)
        return confirmed

    def _build_corrected(
        self, questions: list[dict[str, object]]
    ) -> ExtractionResult:
        """把学生修正后的内容重新走一遍契约校验。

        校验失败时抛的 `InvalidExtractionError` 是 500——因为这时**输入来自
        我们自己的前端**，字段类型都对不上说明前端与后端的契约脱节了，
        不该把责任算到学生头上（学生看到的是"保存失败，请重试"）。
        """
        items = []
        for index, item in enumerate(questions):
            if not isinstance(item, dict):
                raise InvalidExtractionError(
                    "修正后的题目不是对象",
                    details={"index": index, "type": type(item).__name__},
                )
            items.append(
                build_extracted_question(
                    question_text=item.get("question_text", ""),
                    student_steps=item.get("student_steps", []),
                    student_answer=item.get("student_answer", ""),
                    teacher_marks=item.get("teacher_marks", []),
                    suspected_error_step=item.get("suspected_error_step", ""),
                    error_type=item.get("error_type", ""),
                    confidence=item.get("confidence", 0.0),
                    origin=f"{SOURCE_MANUAL_CORRECTION}#{index}",
                )
            )
        return build_extraction_result(
            items,
            source=SOURCE_MANUAL_CORRECTION,
            low_confidence_threshold=self._threshold,
        )

    @staticmethod
    def _resolve_selection(
        selected_index: int | None, extraction: ExtractionResult
    ) -> int:
        """定下要讲哪一道题。"""
        total = len(extraction.questions)
        if total == 0:  # pragma: no cover - confirm 里已挡，防御性保留
            raise MistakeStageError("没有可选的题目")

        if selected_index is None:
            if total == 1:
                return 0
            raise InvalidQuestionSelectionError(
                "这张图里有好几道题，请先选一道要讲的",
                details={"questions": total},
            )

        if isinstance(selected_index, bool) or not isinstance(selected_index, int):
            raise InvalidQuestionSelectionError(
                "选题下标必须是整数",
                details={"type": type(selected_index).__name__},
            )
        if not (0 <= selected_index < total):
            raise InvalidQuestionSelectionError(
                "选题下标超出了识别到的题目数量",
                details={"selected_index": selected_index, "questions": total},
            )
        return selected_index

    # ------------------------------------------------------------ 收尾

    def abandon(self, workflow_id: str) -> MistakeWorkflow:
        """放弃这次分析（幂等），并删掉图片。

        图片信息一并清掉——文件已经不在了，库里不能再留一个
        "有图"的假话，否则下次读出来的人要去猜它在哪。
        """
        workflow = self.load(workflow_id)
        if workflow.is_terminal:
            return workflow

        abandoned = self._move(
            workflow,
            MistakeStage.ABANDONED,
            image_name=None,
            image_info=None,
        )
        self._store.delete_for_workflow(workflow_id)
        return abandoned

    def solve(self, workflow_id: str) -> MistakeWorkflow:
        """把正在引导的分析标为已完成（图片信息与文件同样一并清掉）。"""
        workflow = self.load(workflow_id)
        if workflow.stage is not MistakeStage.GUIDING:
            raise MistakeStageError(
                f"当前是「{workflow.stage_label}」，不能标记完成",
                details={"stage": workflow.stage.name},
            )
        solved = self._move(
            workflow,
            MistakeStage.SOLVED,
            image_name=None,
            image_info=None,
        )
        self._store.delete_for_workflow(workflow_id)
        return solved


def build_mistake_workflow_service(
    repository: Repository,
    store: ImageStore,
    extractor: VisionExtractor,
    *,
    low_confidence_threshold: float = DEFAULT_LOW_CONFIDENCE_THRESHOLD,
) -> MistakeWorkflowService:
    """装配默认的错题工作流服务。"""
    return MistakeWorkflowService(
        repository,
        store,
        extractor,
        low_confidence_threshold=low_confidence_threshold,
    )
