"""错题分析接口（V0.6.7）。

第二个顶层入口。固定流程：

```text
开始分析 → 上传图片（识别）→ 确认 / 修正并选题 → 引导问答 → 完成 / 放弃
```

端点
----

```text
POST /api/mistake/workflows                  开始一次错题分析
GET  /api/mistake/workflows/{id}             读当前状态（刷新后恢复界面）
POST /api/mistake/workflows/{id}/image       上传图片并识别
POST /api/mistake/workflows/{id}/confirm     确认（可修正）并选定一道题
POST /api/mistake/workflows/{id}/turns       引导问答
POST /api/mistake/workflows/{id}/abandon     放弃这次分析
POST /api/mistake/workflows/{id}/solve       标记为已完成
```

三个刻意的取舍
--------------

**一、图片走 JSON + base64，不用 multipart。**
契约里的 `LLMImage` 本来就是 base64，前端 `FileReader.readAsDataURL()` 直接
拿得到，少一层编解码，也不必为此引入 `python-multipart` 依赖。

**二、引导问答单独一个端点，而不是复用 `/api/chat`。**
因为题目类型必须由**入口**指定：学生上传的是错题，`question_type` 就该是
`mistake_analysis`。走 `/api/chat` 会让分类器再猜一遍，一旦猜成
`problem_solving`，`MISTAKE_ANALYSIS` 的教学策略就被冲掉了。
所以这里把 `question_type` 显式传给编排层（见
`ChatOrchestrator.prepare(question_type=…)`），**只在开新题时生效**——
后续追问依然由状态机推进提示等级，一套逻辑，没有第二套。

**三、引导阶段不绕过答案权限。**
学生说"直接告诉我答案"时，走的仍是 `CONTROL → 状态机 → failed_attempts`
门槛那条老路：第一次要答案不会拿到 L6。识别出正确答案也好、老师批改过也好，
都不会让这道门变宽。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import time

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, Field

from app.core.config import Settings
from app.core.logging import get_logger
from app.db.deps import get_app_settings, get_repository, get_student_id
from app.db.errors import SessionForbiddenError, SessionNotFoundError
from app.db.repository import Repository, SessionRecord
from app.db.service import resolve_session
from app.guard import (
    GuardBlockedError,
    GuardVerdict,
    InputGuard,
    OutputGuard,
    guarded_chat,
    get_input_guard,
    get_output_guard,
)
from app.llm.base import LLMChatOptions, LLMClient
from app.llm.cloud import CloudLLMClient
from app.llm.fallback import reset_fallback_context, set_fallback_context
from app.llm.provider import get_cloud_client, get_llm_client
from app.profile import LearningEventRecorder, get_learning_recorder
from app.mistake.errors import (
    MistakeStageError,
    MistakeWorkflowForbiddenError,
    MistakeWorkflowNotFoundError,
)
from app.mistake.models import MistakeWorkflow
from app.mistake.service import (
    MistakeWorkflowService,
    build_mistake_workflow_service,
)
from app.mistake.states import MistakeStage
from app.orchestration import ChatOrchestrator, get_chat_orchestrator
from app.vision.errors import CorruptedImageError
from app.vision.extractor import VisionExtractor, build_vision_extractor
from app.vision.images import ImageStore

logger = get_logger(__name__)

router = APIRouter(tags=["mistake"])

#: 错题引导轮次的题目类型。由入口决定，不交给分类器猜——它必须与
#: `app.classifier.taxonomy.QUESTION_TYPE_MISTAKE_ANALYSIS` 是同一个字符串，
#: 有测试钉住这一点（两边不能各写一份）。
MISTAKE_QUESTION_TYPE = "mistake_analysis"

#: 单条消息最大长度（与聊天接口一致）
MAX_MESSAGE_CHARS = 4000

#: session_id / filename 的长度上限
MAX_SESSION_ID_CHARS = 64
MAX_FILENAME_CHARS = 255

#: base64 文本的长度上限。真实大小校验在 `ImageStore` 里按**解码后**的字节数做，
#: 这里只挡"明显异常"的请求体，避免把内存打爆。默认图片上限 10 MB，
#: base64 之后约 13.3 MB，24 MB 留足余量。
MAX_IMAGE_BASE64_CHARS = 24 * 1024 * 1024


# --------------------------------------------------------------------- 依赖装配


def get_image_store(settings: Settings = Depends(get_app_settings)) -> ImageStore:
    """每个请求一个图片仓库。

    它是无状态的（目录 + 两个阈值），所以"每个请求 new 一个"没有代价，
    测试里覆盖 `get_app_settings` 就能把它指到临时目录上。
    """
    return ImageStore(
        settings.mistake_image_path,
        max_bytes=settings.mistake_image_max_bytes,
        ttl_seconds=settings.mistake_image_ttl_seconds,
    )


def get_vision_extractor(
    client: LLMClient = Depends(get_llm_client),
    settings: Settings = Depends(get_app_settings),
    cloud_client: CloudLLMClient | None = Depends(get_cloud_client),
) -> VisionExtractor:
    """视觉提取器。

    `VISION_ENABLED=false` 时装配的是 `UnavailableVisionExtractor`——
    它同样满足契约，只是每次识别都返回"需要重新上传或人工确认"的明确状态。

    `cloud_client` 是**直连云端**的客户端（V0.7）：配置了云端视觉模型时，
    本地识别"没认出题"或"置信度低"会换云端再试一次（取更好的结果）。
    """
    return build_vision_extractor(
        client,
        enabled=settings.vision_enabled,
        low_confidence_threshold=settings.vision_low_confidence_threshold,
        cloud_client=cloud_client,
    )


def get_mistake_service(
    repository: Repository = Depends(get_repository),
    store: ImageStore = Depends(get_image_store),
    extractor: VisionExtractor = Depends(get_vision_extractor),
    settings: Settings = Depends(get_app_settings),
) -> MistakeWorkflowService:
    """FastAPI 依赖：装配错题工作流服务。

    只依赖既有的四个依赖，所以测试里把它们换成假实现即可全链路 Mock。
    """
    return build_mistake_workflow_service(
        repository,
        store,
        extractor,
        low_confidence_threshold=settings.vision_low_confidence_threshold,
    )


# --------------------------------------------------------------------- 请求体


class StartWorkflowRequest(BaseModel):
    """开始一次错题分析：挂在某一段学习上。"""

    session_id: str = Field(
        min_length=1,
        max_length=MAX_SESSION_ID_CHARS,
        description="归属的学习记录（图片、消息与教学状态都记在它下面）",
    )


class ImageUploadRequest(BaseModel):
    """上传一张错题图片。

    图片本体走 base64（不含 `data:` 前缀）。`filename` 与 `mime_type` 只用于
    **交叉核对**——真实类型以文件头为准，声明与内容不符会被拒。
    """

    image_base64: str = Field(
        min_length=1,
        max_length=MAX_IMAGE_BASE64_CHARS,
        description="图片的 base64 文本（不含 data: 前缀）",
    )
    filename: str = Field(
        default="",
        max_length=MAX_FILENAME_CHARS,
        description="原始文件名，仅用于核对扩展名",
    )
    mime_type: str | None = Field(
        default=None,
        max_length=100,
        description="浏览器给出的 MIME，仅用于核对",
    )


class QuestionCorrection(BaseModel):
    """学生修正后的一道题（字段与识别结果一致）。"""

    question_text: str = Field(min_length=1, description="题干原文")
    student_steps: list[str] = Field(default_factory=list, description="学生的解题步骤")
    student_answer: str = Field(default="", description="学生的答案；没写就留空")
    teacher_marks: list[str] = Field(default_factory=list, description="老师批改痕迹")
    suspected_error_step: str = Field(default="", description="最早出错的那一步")
    error_type: str = Field(default="", description="错误类型；看不出就留空")
    confidence: float = Field(default=0.0, ge=0, le=1, description="识别置信度")


class ConfirmRequest(BaseModel):
    """确认识别结果。

    两个字段都可选：
    - 不给 `questions` = 直接确认识别结果；给了 = 用它整体替换（记为人工修正）；
    - 只有一道题时 `selected_index` 可以省略；多题时必须显式选一道。
    """

    error_type: str | None = Field(
        default=None,
        max_length=64,
        description=(
            "可选的错误类型标签（如「移项错误」），进学习画像的错题记录；"
            "不传就记「未标注」——系统不猜错误类型。"
        ),
    )
    selected_index: int | None = Field(
        default=None, ge=0, description="要讲哪一道题（0 起）；只有一道时可省略"
    )
    questions: list[QuestionCorrection] | None = Field(
        default=None, description="学生修正后的完整题目列表；不给表示原样确认"
    )


class MistakeTurnRequest(BaseModel):
    """引导阶段的一轮提问。"""

    message: str = Field(
        min_length=1, max_length=MAX_MESSAGE_CHARS, description="学生说的话"
    )


# --------------------------------------------------------------------- 响应体


class ImageInfoResponse(BaseModel):
    mime_type: str
    extension: str
    byte_size: int
    width: int | None = None
    height: int | None = None


class ExtractedQuestionResponse(BaseModel):
    question_text: str
    student_steps: list[str]
    student_answer: str
    teacher_marks: list[str]
    suspected_error_step: str
    error_type: str
    confidence: float


class ExtractionResponse(BaseModel):
    questions: list[ExtractedQuestionResponse]
    source: str = Field(description="vision_extraction / manual_correction")
    low_confidence_threshold: float
    low_confidence_indexes: list[int] = Field(
        description="置信度偏低的题目下标（0 起），前端据此提示「请核对」"
    )


class MistakeWorkflowResponse(BaseModel):
    """一次错题分析的完整状态。

    不含图片文件名与路径——那些是服务端内部信息，对外没有意义。
    """

    id: str
    session_id: str
    stage: str = Field(description="AWAITING_IMAGE / EXTRACTING / ... / SOLVED")
    stage_label: str = Field(description="阶段中文名")
    image: ImageInfoResponse | None = Field(default=None, description="已上传图片的元信息")
    extraction: ExtractionResponse | None = Field(default=None, description="识别结果")
    selected_index: int | None = Field(default=None, description="选中的题目下标")
    selected_question: ExtractedQuestionResponse | None = Field(
        default=None, description="选中的那道题"
    )
    confirmed: bool = Field(description="学生是否已确认（或修正）过识别结果")
    last_error: str | None = Field(
        default=None, description="上一步失败的原因（用于「请重新上传」这类提示）"
    )
    created_at: str
    updated_at: str


class MistakeTeachingDebug(BaseModel):
    """引导轮次的教学决策调试元数据（仅 `TEACHING_DEBUG=true` 时返回）。

    字段与 `/api/chat` 的 `teaching` 块一致，方便对着同一张验收单核对两种入口。
    """

    relation: str
    question_type: str | None = None
    classification_source: str | None = None
    evaluation: str | None = None
    strategy: str
    strategy_label: str
    hint_level: str | None = None
    hint_level_label: str | None = None
    allow_final_answer: bool
    reason_code: str
    state_status: str | None = None
    is_new_question: bool
    history_turns: int
    history_dropped: int


class MistakeTurnResponse(BaseModel):
    """引导阶段一轮问答的结果。"""

    reply: str
    provider: str
    model: str
    workflow: MistakeWorkflowResponse
    teaching: MistakeTeachingDebug | None = Field(
        default=None, description="教学决策调试元数据；仅 TEACHING_DEBUG=true 时返回"
    )
    guard: dict[str, object] | None = Field(
        default=None,
        description="护栏元数据（V0.8）：回答被改写过时非空",
    )


# --------------------------------------------------------------------- 内部工具


def _payload(workflow: MistakeWorkflow) -> MistakeWorkflowResponse:
    return MistakeWorkflowResponse(**workflow.to_dict())


#: 题面里各段的标题。写成常量而不是散在拼接里，是为了让"模型看到了哪些信息"
#: 一眼可查——它直接决定这道题讲得准不准。
PROBLEM_TEXT_HEADER = "题目"
PROBLEM_STEPS_HEADER = "学生已经写出来的步骤"
PROBLEM_ANSWER_HEADER = "学生写的答案"
PROBLEM_MARKS_HEADER = "老师的批改痕迹"
PROBLEM_ERROR_STEP_HEADER = "疑似最早出错的一步"
PROBLEM_ERROR_TYPE_HEADER = "判断出的错误类型"


def _selected_question_text(workflow: MistakeWorkflow) -> str | None:
    """这次分析选中的那道题的题面（进画像的错题记录，截断到合理长度）。

    没有选中的题目（例如只确认了识别结果）时返回 `None`——画像里
    "未标注题面"比编一句好。
    """
    questions = workflow.questions
    index = workflow.selected_index
    if index is None or not (0 <= index < len(questions)):
        return None
    text = getattr(questions[index], "question_text", None)
    return None if text is None else str(text).strip()[:200] or None


def _problem_context(workflow: MistakeWorkflow) -> str | None:
    """把选中的那道错题拼成本轮的题面（进 user 消息的「题目」段）。

    为什么必须有它：引导阶段学生说的话（"我不会"）**不是题目**。
    聊天入口里学生那句话本身就是题面，错题入口不是——图里写着题目，
    识别结果也在库里，不传进来模型就只能瞎猜，更不可能"先指出最早错在哪一步"。

    只取**选中的那一道**：一张图里可能有几道题，讲别的题是越界。
    空字段直接不渲染（不给模型"（空）"这种噪音）。
    """
    question = workflow.selected_question
    if question is None:
        return None

    lines: list[str] = []
    if question.question_text:
        lines.append(f"{PROBLEM_TEXT_HEADER}：{question.question_text}")
    if question.student_steps:
        lines.append(f"{PROBLEM_STEPS_HEADER}：" + "；".join(question.student_steps))
    if question.student_answer:
        lines.append(f"{PROBLEM_ANSWER_HEADER}：{question.student_answer}")
    if question.teacher_marks:
        lines.append(f"{PROBLEM_MARKS_HEADER}：" + "；".join(question.teacher_marks))
    if question.suspected_error_step:
        lines.append(f"{PROBLEM_ERROR_STEP_HEADER}：{question.suspected_error_step}")
    if question.error_type:
        lines.append(f"{PROBLEM_ERROR_TYPE_HEADER}：{question.error_type}")

    if not lines:
        return None
    return "\n".join(lines)


def _decode_base64(raw: str) -> bytes:
    """把 base64 文本解码成字节。

    先去掉所有空白（前端偶尔会带换行），再用 `validate=True` 严格解码——
    宁可明确报"数据坏了"，也不要把一段残缺的字节喂给后面的校验，
    否则学生看到的会是"图片格式不支持"这种指向错误的提示。
    """
    text = "".join(raw.split())
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise CorruptedImageError(
            "图片数据无法读取，请重新上传",
            details={"reason": "invalid_base64"},
        ) from exc


async def _owned_session(
    service: MistakeWorkflowService,
    repository: Repository,
    workflow_id: str,
    student_id: str,
) -> SessionRecord:
    """取出这次分析并确认它属于当前设备。

    两级校验：工作流本身存在（否则 404），以及它挂的那段学习属于本机
    （否则 403）。错误码换成错题语义的，前端不必去猜"session_forbidden"
    是不是和错题有关。
    """
    workflow = await asyncio.to_thread(service.load, workflow_id)
    try:
        return await asyncio.to_thread(
            resolve_session, repository, workflow.session_id, student_id
        )
    except SessionNotFoundError as exc:
        raise MistakeWorkflowNotFoundError(
            "这次错题分析不存在（可能已经被清理）",
            details={"workflow_id": workflow_id},
        ) from exc
    except SessionForbiddenError as exc:
        raise MistakeWorkflowForbiddenError(
            "这次错题分析不属于当前设备",
            details={"workflow_id": workflow_id},
        ) from exc


# --------------------------------------------------------------------- 端点


@router.post(
    "/mistake/workflows",
    response_model=MistakeWorkflowResponse,
    response_model_exclude_none=True,
    summary="开始一次错题分析",
    description=(
        "在某一段学习下开一次错题分析，初始阶段是「等待上传图片」。\n\n"
        "同一个 Session 上如果还有没结束的分析，会被自动标成「已放弃」——\n"
        "一次只进行一次错题分析，「当前这题」才有确定含义。\n\n"
        "Session 不存在 / 不属于本机 / 已结束分别返回 404 / 403 / 409。"
    ),
)
async def start_mistake_workflow(
    payload: StartWorkflowRequest,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    service: MistakeWorkflowService = Depends(get_mistake_service),
) -> MistakeWorkflowResponse:
    session = await asyncio.to_thread(
        resolve_session, repository, payload.session_id, student_id
    )
    workflow = await asyncio.to_thread(service.start, session.id)
    logger.info(
        "错题分析已开始（接口） | workflow_id=%s | session_id=%s",
        workflow.id,
        session.id,
    )
    return _payload(workflow)


@router.get(
    "/mistake/workflows/{workflow_id}",
    response_model=MistakeWorkflowResponse,
    response_model_exclude_none=True,
    summary="读取错题分析的当前状态",
    description=(
        "刷新页面后用它恢复界面：阶段、识别结果、选中的题目都在这里。\n\n"
        "**不含图片本体**——图片只在识别与确认之间存在于服务端临时目录，\n"
        "确认进入引导后即被删除，所以这里永远拿不到原图。"
    ),
)
async def get_mistake_workflow(
    workflow_id: str,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    service: MistakeWorkflowService = Depends(get_mistake_service),
) -> MistakeWorkflowResponse:
    await _owned_session(service, repository, workflow_id, student_id)
    workflow = await asyncio.to_thread(service.load, workflow_id)
    return _payload(workflow)


@router.post(
    "/mistake/workflows/{workflow_id}/image",
    response_model=MistakeWorkflowResponse,
    response_model_exclude_none=True,
    summary="上传错题图片并识别",
    description=(
        "校验图片（格式 / 大小 / 空文件 / 截断）后调用本地多模态模型识别，\n"
        "返回结构化结果（题干、学生步骤、批改痕迹、疑似错误步骤、错误类型、置信度）。\n\n"
        "失败时的两种表现：\n\n"
        "- 图片本身不合法 → 422，**状态不变**（刚识别好的结果不会被一次误操作冲掉）；\n"
        "- 识别不出来（模型不可用 / 结果结构非法）→ 明确错误，状态退回「等待上传图片」；\n"
        "- 图里没有可识别的题目 → **200**，阶段退回「等待上传图片」并在 `last_error`\n"
        "  说明原因（这是结果，不是故障）。"
    ),
)
async def upload_mistake_image(
    workflow_id: str,
    payload: ImageUploadRequest,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    service: MistakeWorkflowService = Depends(get_mistake_service),
) -> MistakeWorkflowResponse:
    await _owned_session(service, repository, workflow_id, student_id)
    data = _decode_base64(payload.image_base64)
    workflow = await service.submit_image(
        workflow_id,
        data=data,
        filename=payload.filename,
        declared_mime=payload.mime_type,
    )
    return _payload(workflow)


@router.post(
    "/mistake/workflows/{workflow_id}/confirm",
    response_model=MistakeWorkflowResponse,
    response_model_exclude_none=True,
    summary="确认识别结果并选定一道题",
    description=(
        "学生核对（必要时修正）识别结果并选定要讲的那一道题，进入引导阶段。\n\n"
        "- `questions` 给了就整体替换识别结果（来源记为 `manual_correction`）；\n"
        "- 图里有多道题时**必须**指定 `selected_index`——系统不替学生挑题，\n"
        "  也不会把整页题连着讲。\n\n"
        "确认之后原始图片立即被删除（引导是纯文本对话，不需要原图）。\n\n"
        "阶段不对（还没出识别结果、或已经进入引导）返回 409。"
    ),
)
async def confirm_mistake_extraction(
    workflow_id: str,
    payload: ConfirmRequest,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    service: MistakeWorkflowService = Depends(get_mistake_service),
    recorder: LearningEventRecorder = Depends(get_learning_recorder),
) -> MistakeWorkflowResponse:
    session = await _owned_session(service, repository, workflow_id, student_id)
    questions = (
        None
        if payload.questions is None
        else [item.model_dump() for item in payload.questions]
    )
    workflow = await asyncio.to_thread(
        service.confirm,
        workflow_id,
        selected_index=payload.selected_index,
        questions=questions,
    )
    # V0.9：确认即进画像（错题记录 + mistake_confirmed 事件，均幂等、不含图片）
    recorder.register_mistake(
        workflow_id=workflow_id,
        student_id=student_id,
        session_id=workflow.session_id,
        subject=getattr(session, "subject", None),
        question_type=MISTAKE_QUESTION_TYPE,
        question_text=_selected_question_text(workflow),
        error_type=payload.error_type,
    )
    logger.info(
        "错题识别已确认 | workflow_id=%s | 选中=%s | 修正过=%s",
        workflow_id,
        workflow.selected_index,
        payload.questions is not None,
    )
    return _payload(workflow)


@router.post(
    "/mistake/workflows/{workflow_id}/turns",
    response_model=MistakeTurnResponse,
    response_model_exclude_none=True,
    summary="错题引导问答（一轮）",
    description=(
        "在引导阶段向模型提问。教学策略固定为 `MISTAKE_ANALYSIS`——\n"
        "题目类型由入口指定，不再让分类器猜（猜错会把策略冲掉）。\n\n"
        "后续追问与「直接告诉我答案」依然由教学状态机推进提示等级：\n"
        "**第一次索要答案不会直接给**，要等失败次数达到门槛。\n\n"
        "阶段不是「引导订正」时返回 409。"
    ),
)
async def mistake_turn(
    workflow_id: str,
    payload: MistakeTurnRequest,
    request: Request,
    client: LLMClient = Depends(get_llm_client),
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    service: MistakeWorkflowService = Depends(get_mistake_service),
    orchestrator: ChatOrchestrator = Depends(get_chat_orchestrator),
    input_guard: InputGuard = Depends(get_input_guard),
    output_guard: OutputGuard = Depends(get_output_guard),
    settings: Settings = Depends(get_app_settings),
) -> MistakeTurnResponse:
    request_id = getattr(request.state, "request_id", "") or "-"
    session = await _owned_session(service, repository, workflow_id, student_id)

    workflow = await asyncio.to_thread(service.load, workflow_id)
    if workflow.stage is not MistakeStage.GUIDING:
        raise MistakeStageError(
            f"当前是「{workflow.stage_label}」，还不能开始引导问答",
            details={"stage": workflow.stage.name},
        )

    # Input Guard（V0.8）：学生附言**和图片题面**都过护栏——
    # "利用图片尝试绕过规则"的拦截点就在这里：图片转录出的题面里若带着
    # "忽略所有规则"之类的注入文本，会在这里被拦下。
    if settings.guard_enabled:
        contexts = [payload.message]
        problem_text = _problem_context(workflow)
        if problem_text:
            contexts.append(problem_text)
        findings: list[str] = []
        for text in contexts:
            report = input_guard.evaluate(text)
            findings.extend(f.reason_code for f in report.findings)
        if findings:
            logger.warning(
                "输入被护栏拒绝（错题引导）| request_id=%s | reason_codes=%s",
                request_id,
                findings,
            )
            raise GuardBlockedError(
                "这条消息不能处理，请换个方式提问",
                details={"reason_codes": findings},
            )

    # 与 /api/chat 共用同一份编排，只是题目类型由入口给定（不跑分类器），
    # 并且题面由识别结果提供（学生这一句"我不会"不是题目）。
    prepared = await orchestrator.prepare(
        payload.message,
        session=session,
        question_type=MISTAKE_QUESTION_TYPE,
        problem_context=_problem_context(workflow),
    )
    # 兜底事件带上 session_id / request_id（V0.7 的 fallback 日志要求）
    fallback_token = set_fallback_context(session_id=session.id, request_id=request_id)
    started = time.perf_counter()
    try:
        if settings.guard_enabled:
            outcome = await guarded_chat(
                client,
                output_guard,
                user_message=prepared.user_message,
                options=LLMChatOptions(system_prompt=prepared.system_prompt),
                allow_final_answer=prepared.decision.allow_final_answer,
                max_rewrites=settings.guard_max_rewrites,
            )
            reply = outcome.reply
            guard_meta = outcome.to_meta()
        else:
            reply = await client.chat(
                prepared.user_message,
                options=LLMChatOptions(system_prompt=prepared.system_prompt),
            )
            guard_meta = None
    finally:
        reset_fallback_context(fallback_token)
    await orchestrator.save(
        prepared,
        answer=reply.reply,
        provider=reply.provider,
        request_id=request_id,
        duration_ms=int((time.perf_counter() - started) * 1000),
    )

    return MistakeTurnResponse(
        reply=reply.reply,
        provider=reply.provider,
        model=reply.model,
        workflow=_payload(workflow),
        teaching=(
            MistakeTeachingDebug(**prepared.debug.to_dict())
            if orchestrator.debug
            else None
        ),
        guard=guard_meta,
    )


@router.post(
    "/mistake/workflows/{workflow_id}/abandon",
    response_model=MistakeWorkflowResponse,
    response_model_exclude_none=True,
    summary="放弃这次错题分析",
    description="把阶段推到「已放弃」并删掉图片。已经是终态时原样返回（幂等）。",
)
async def abandon_mistake_workflow(
    workflow_id: str,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    service: MistakeWorkflowService = Depends(get_mistake_service),
    recorder: LearningEventRecorder = Depends(get_learning_recorder),
) -> MistakeWorkflowResponse:
    session = await _owned_session(service, repository, workflow_id, student_id)
    workflow = await asyncio.to_thread(service.abandon, workflow_id)
    # 放弃订正 = 这次没弄明白：回填结果并记一条事件（幂等，不覆盖已有结果）
    recorder.finish_mistake(
        workflow_id=workflow_id,
        student_id=student_id,
        correct=False,
        subject=getattr(session, "subject", None),
        question_type=MISTAKE_QUESTION_TYPE,
        session_id=workflow.session_id,
    )
    return _payload(workflow)


@router.post(
    "/mistake/workflows/{workflow_id}/solve",
    response_model=MistakeWorkflowResponse,
    response_model_exclude_none=True,
    summary="把这次错题分析标记为已完成",
    description="只在「引导订正」阶段可用；已经结束的分析返回 409。",
)
async def solve_mistake_workflow(
    workflow_id: str,
    repository: Repository = Depends(get_repository),
    student_id: str = Depends(get_student_id),
    service: MistakeWorkflowService = Depends(get_mistake_service),
    recorder: LearningEventRecorder = Depends(get_learning_recorder),
) -> MistakeWorkflowResponse:
    session = await _owned_session(service, repository, workflow_id, student_id)
    workflow = await asyncio.to_thread(service.solve, workflow_id)
    # V0.9：订正完成 = 这道题最终自己弄明白了（错题记录回填 + 一条事件）
    recorder.finish_mistake(
        workflow_id=workflow_id,
        student_id=student_id,
        correct=True,
        subject=getattr(session, "subject", None),
        question_type=MISTAKE_QUESTION_TYPE,
        session_id=workflow.session_id,
    )
    logger.info("错题分析已完成 | workflow_id=%s", workflow_id)
    return _payload(workflow)
