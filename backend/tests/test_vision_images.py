"""图片校验与临时存储的测试（V0.6.7）。

对应 spec 的"只接受允许的图片格式和合理大小；验证 MIME、扩展名、空文件和损坏文件"
与"图片存储采用最小必要生命周期，路径和访问权限必须安全"。

全部是纯函数级测试：不碰数据库、不碰模型、不碰网络。
"""

from __future__ import annotations

import os
import time
from pathlib import Path

import pytest

from app.vision.errors import (
    CorruptedImageError,
    EmptyImageError,
    ImageTooLargeError,
    ImageTypeNotAllowedError,
    VisionError,
)
from app.vision.images import (
    ALLOWED_EXTENSIONS,
    ALLOWED_MIME_TYPES,
    DEFAULT_MAX_IMAGE_BYTES,
    ImageStore,
    inspect_image,
)
from tests.image_bytes import (
    JPEG_BYTES,
    WEBP_BYTES,
    make_jpeg,
    make_png,
    make_png_with_size_field,
    make_webp,
    truncate,
)

# --------------------------------------------------------------------- 合格图片


def test_png_is_accepted_and_dimensions_are_read() -> None:
    """真的 PNG 必须通过，并且宽高是从 IHDR 里读出来的，不是猜的。"""
    info = inspect_image(make_png(width=64, height=48), filename="q.png")

    assert info.mime_type == "image/png"
    assert info.extension == ".png"
    assert (info.width, info.height) == (64, 48)
    assert info.byte_size == len(make_png(width=64, height=48))


def test_jpeg_is_accepted() -> None:
    info = inspect_image(make_jpeg(), filename="photo.jpg")

    assert info.mime_type == "image/jpeg"
    assert info.extension == ".jpg"
    # 本机校验 JPEG 只看首尾，尺寸交给模型；这里不该凭空编一个尺寸出来
    assert info.width is None and info.height is None


def test_webp_is_accepted() -> None:
    info = inspect_image(make_webp(), filename="shot.webp")

    assert info.mime_type == "image/webp"
    assert info.extension == ".webp"


def test_jpeg_alias_extension_and_mime_are_treated_as_jpeg() -> None:
    """.jpeg 与 image/jpg 都是常见写法，归一之后不该被判成"不一致"。"""
    info = inspect_image(make_jpeg(), filename="photo.JPEG", declared_mime="image/jpg")

    assert info.mime_type == "image/jpeg"


def test_no_filename_and_no_mime_is_allowed() -> None:
    """文件名与 MIME 都是可选线索：一个都没给，就只按内容判。"""
    info = inspect_image(make_png())

    assert info.mime_type == "image/png"


@pytest.mark.parametrize("suffix", sorted(ALLOWED_EXTENSIONS))
def test_every_allowed_extension_maps_to_an_allowed_mime(suffix: str) -> None:
    """白名单两张表必须自洽：允许的扩展名都得落在允许的 MIME 里。"""
    assert ALLOWED_EXTENSIONS[suffix] in ALLOWED_MIME_TYPES


# --------------------------------------------------------------------- 空与超大


def test_empty_bytes_rejected() -> None:
    with pytest.raises(EmptyImageError) as excinfo:
        inspect_image(b"", filename="empty.png")

    assert excinfo.value.status_code == 422
    assert excinfo.value.details["byte_size"] == 0


def test_whitespace_only_rejected() -> None:
    """只有空白字符也算空文件——学生传了个"看起来有内容"的空白文件不该蒙混过关。"""
    with pytest.raises(EmptyImageError):
        inspect_image(b" \r\n\t\x00\x00", filename="blank.png")


def test_too_large_rejected() -> None:
    oversized = b"\x89PNG\r\n\x1a\n" + b"\x00" * DEFAULT_MAX_IMAGE_BYTES

    with pytest.raises(ImageTooLargeError) as excinfo:
        inspect_image(oversized, filename="big.png", max_bytes=DEFAULT_MAX_IMAGE_BYTES)

    assert excinfo.value.status_code == 422
    assert excinfo.value.details["max_bytes"] == DEFAULT_MAX_IMAGE_BYTES


def test_size_limit_is_respected_when_configured_lower() -> None:
    """上限是配置项：调小之后小图也会被拒——说明它真的在按传入值判。"""
    with pytest.raises(ImageTooLargeError):
        inspect_image(make_png(), filename="q.png", max_bytes=16)


# --------------------------------------------------------------------- 类型不对


def test_non_image_content_rejected() -> None:
    not_an_image = "这是一个文本文件，不是图片。".encode("utf-8") * 3

    with pytest.raises(ImageTypeNotAllowedError) as excinfo:
        inspect_image(not_an_image, filename="note.png")

    assert excinfo.value.status_code == 422


def test_gif_content_rejected() -> None:
    """GIF 是合法图片，但**不在本版本白名单里**（模型侧不支持），必须拒。"""
    gif = b"GIF89a" + b"\x00" * 64

    with pytest.raises(ImageTypeNotAllowedError):
        inspect_image(gif, filename="anim.gif")


def test_unknown_extension_rejected_before_sniffing() -> None:
    with pytest.raises(ImageTypeNotAllowedError) as excinfo:
        inspect_image(make_png(), filename="q.bmp")

    assert excinfo.value.details["extension"] == ".bmp"


def test_declared_mime_conflicting_with_content_rejected() -> None:
    """声明 PNG、内容却是 JPEG——典型的改名或选错文件，必须拒。"""
    with pytest.raises(ImageTypeNotAllowedError) as excinfo:
        inspect_image(make_jpeg(), filename="q.png", declared_mime="image/png")

    assert excinfo.value.details["declared_mime"] == "image/png"
    assert excinfo.value.details["actual_mime"] == "image/jpeg"


def test_declared_non_image_mime_rejected() -> None:
    with pytest.raises(ImageTypeNotAllowedError) as excinfo:
        inspect_image(make_png(), filename="q.png", declared_mime="text/plain")

    assert excinfo.value.details["declared_mime"] == "text/plain"


def test_declared_mime_with_parameters_is_normalized() -> None:
    """浏览器有时会给 `image/png;charset=utf-8`，参数不该让它变成"不一致"。"""
    info = inspect_image(
        make_png(), filename="q.png", declared_mime="IMAGE/PNG; charset=utf-8"
    )

    assert info.mime_type == "image/png"


# --------------------------------------------------------------------- 损坏图片


def test_truncated_png_rejected() -> None:
    """PNG 必须以 IEND 收尾：被截断的图少的就是它。"""
    with pytest.raises(CorruptedImageError) as excinfo:
        inspect_image(truncate(make_png(), 12), filename="q.png")

    assert excinfo.value.details["reason"] == "missing_iend"
    assert excinfo.value.status_code == 422


def test_png_without_ihdr_rejected() -> None:
    """伪造一个 PNG 头、后面直接跟 IEND：结构不完整，必须拒。"""
    forged = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20 + b"\x00\x00\x00\x00IEND\xaeB`\x82"

    with pytest.raises(CorruptedImageError) as excinfo:
        inspect_image(forged, filename="q.png")

    assert excinfo.value.details["reason"] == "missing_ihdr"


@pytest.mark.parametrize("size", [(0, 30), (30, 0)])
def test_png_with_zero_dimension_rejected(size: tuple[int, int]) -> None:
    with pytest.raises(CorruptedImageError) as excinfo:
        inspect_image(
            make_png_with_size_field(size[0], size[1]), filename="q.png"
        )

    assert excinfo.value.details["reason"] == "zero_dimension"


def test_png_without_iend_and_ihdr_reports_missing_iend_first() -> None:
    """校验顺序是"从便宜到贵"：先看收尾，再看 IHDR——顺序本身也要钉住。"""
    with pytest.raises(CorruptedImageError) as excinfo:
        inspect_image(
            make_png_with_size_field(10, 10, keep_iend=False), filename="q.png"
        )

    assert excinfo.value.details["reason"] == "missing_iend"


def test_truncated_jpeg_rejected() -> None:
    with pytest.raises(CorruptedImageError) as excinfo:
        inspect_image(truncate(make_jpeg(), 2), filename="photo.jpg")

    assert excinfo.value.details["reason"] == "missing_eoi"


def test_truncated_webp_rejected() -> None:
    with pytest.raises(CorruptedImageError) as excinfo:
        inspect_image(truncate(make_webp(), 16), filename="shot.webp")

    assert excinfo.value.details["reason"] == "truncated_riff"


def test_every_vision_error_carries_a_code_and_an_http_status() -> None:
    """错误必须能被接口层直接翻译成响应，不能是裸 `Exception`。"""
    cases = [
        (b"", "a.png"),
        (b"not an image at all", "a.png"),
        (truncate(make_png(), 12), "a.png"),
    ]
    for data, name in cases:
        with pytest.raises(VisionError) as excinfo:
            inspect_image(data, filename=name)
        assert isinstance(excinfo.value.code, str) and excinfo.value.code
        assert 400 <= excinfo.value.status_code < 600


# --------------------------------------------------------------------- 存储


@pytest.fixture()
def store(tmp_path: Path) -> ImageStore:
    return ImageStore(tmp_path / "images")


def test_save_writes_file_inside_root(store: ImageStore) -> None:
    stored = store.save("wf-1", make_png(width=8, height=6), filename="q.png")

    assert stored.path.is_file()
    assert stored.path.parent == store.root.resolve()
    assert stored.name.startswith("wf-1-")
    assert stored.name.endswith(".png")
    assert stored.info.mime_type == "image/png"
    assert store.read(stored.name) == make_png(width=8, height=6)


def test_saved_name_uses_canonical_extension(store: ImageStore) -> None:
    """`.JPEG` / `image/jpg` 这些等价写法归一之后，落盘用的是规范扩展名 `.jpg`。"""
    stored = store.save(
        "wf-1", make_jpeg(), filename="photo.JPEG", declared_mime="image/jpg"
    )

    assert stored.name.endswith(".jpg")


def test_store_rejects_mismatched_declared_mime(store: ImageStore) -> None:
    """存储层同样要拦"声明与内容不符"，不能只在 `inspect_image` 里拦。"""
    with pytest.raises(ImageTypeNotAllowedError):
        store.save("wf-1", make_png(), filename="q.png", declared_mime="image/jpeg")


def test_save_generates_a_fresh_name_each_time(store: ImageStore) -> None:
    """同一个工作流连传两次，文件不能被覆盖（旧图要留着给"换一张图"回滚）。"""
    first = store.save("wf-1", make_png())
    second = store.save("wf-1", make_png())

    assert first.name != second.name
    assert first.path.is_file() and second.path.is_file()


@pytest.mark.parametrize(
    "workflow_id",
    ["../../etc/passwd", "..\\..\\windows\\system32", "/absolute/path", "工作流/一号"],
)
def test_malicious_workflow_id_cannot_escape_root(
    store: ImageStore, workflow_id: str
) -> None:
    """工作流 id 来自 URL，必须当成不可信输入：落盘只能落在存储根目录里。"""
    stored = store.save(workflow_id, make_png())
    root = store.root.resolve()

    assert stored.path.parent == root
    assert stored.path.is_file()
    assert stored.name.endswith(".png")
    # 文件名里不该残留任何路径分隔符
    assert "/" not in stored.name and "\\" not in stored.name


def test_empty_workflow_id_still_produces_a_safe_name(store: ImageStore) -> None:
    stored = store.save("", make_png())

    assert stored.path.parent == store.root.resolve()
    assert stored.name.endswith(".png")


def test_save_writes_nothing_when_validation_fails(store: ImageStore) -> None:
    """校验失败时**一个字节都不该写**：磁盘上不能留下半成品。"""
    with pytest.raises(ImageTypeNotAllowedError):
        store.save("wf-1", b"totally not an image", filename="q.png")

    assert not store.root.exists() or list(store.root.iterdir()) == []


def test_delete_missing_file_returns_false(store: ImageStore) -> None:
    assert store.delete("wf-1-deadbeef.png") is False


def test_delete_removes_the_file(store: ImageStore) -> None:
    stored = store.save("wf-1", make_png())

    assert store.delete(stored.name) is True
    assert not stored.path.exists()


def test_delete_refuses_to_escape_root(store: ImageStore, tmp_path: Path) -> None:
    """即使有人从库里读回一个恶意名字再拼路径，这一层也要拦住。"""
    outside = tmp_path / "outside.png"
    outside.write_bytes(make_png())

    with pytest.raises(ImageTypeNotAllowedError) as excinfo:
        store.delete("../outside.png")

    assert excinfo.value.details["reason"] == "path_outside_store"
    assert outside.is_file()


def test_delete_for_workflow_only_touches_that_workflow(store: ImageStore) -> None:
    """按前缀删：既清干净自己，也不误删别的分析。"""
    first = store.save("wf-1", make_png())
    second = store.save("wf-1", make_jpeg())
    other = store.save("wf-2", make_png())

    removed = store.delete_for_workflow("wf-1")

    assert removed == 2
    assert not first.path.exists() and not second.path.exists()
    assert other.path.is_file()


def test_delete_for_workflow_is_idempotent(store: ImageStore) -> None:
    store.save("wf-1", make_png())

    assert store.delete_for_workflow("wf-1") == 1
    assert store.delete_for_workflow("wf-1") == 0


def test_delete_for_workflow_does_not_cross_workflows_with_shared_prefix(
    store: ImageStore,
) -> None:
    """`wf-1` 与 `wf-12` 前缀相同——删除必须按 `wf-1-` 这个更精确的前缀走。"""
    keep = store.save("wf-12", make_png())
    store.save("wf-1", make_png())

    store.delete_for_workflow("wf-1")

    assert keep.path.is_file()


def test_purge_expired_keeps_fresh_files(store: ImageStore) -> None:
    fresh = store.save("wf-1", make_png())

    assert store.purge_expired() == 0
    assert fresh.path.is_file()


def test_purge_expired_removes_old_files(store: ImageStore) -> None:
    """TTL 是"学生上传后直接关掉页面"的兜底：到点必须清掉。"""
    store.ensure_ready()
    stale = store.root / "wf-old-0123456789abcdef.png"
    stale.write_bytes(make_png())

    ancient = time.time() - 10_000
    os.utime(stale, (ancient, ancient))

    assert store.purge_expired() == 1
    assert not stale.exists()


def test_purge_expired_ignores_directories(store: ImageStore) -> None:
    store.ensure_ready()
    nested = store.root / "subdir"
    nested.mkdir()

    assert store.purge_expired() == 0
    assert nested.is_dir()


def test_store_root_is_exposed_read_only_path(tmp_path: Path) -> None:
    store = ImageStore(tmp_path / "images")

    assert store.root == tmp_path / "images"
    assert store.max_bytes == DEFAULT_MAX_IMAGE_BYTES


def test_jpeg_and_webp_bytes_round_trip_through_the_store(store: ImageStore) -> None:
    """内嵌的真样本也要能落盘读回——否则"接受"只发生在校验层。"""
    jpeg = store.save("wf-1", make_jpeg(), filename="a.jpg", declared_mime="image/jpeg")
    webp = store.save("wf-1", make_webp(), filename="a.webp", declared_mime="image/webp")

    assert store.read(jpeg.name) == JPEG_BYTES
    assert store.read(webp.name) == WEBP_BYTES
