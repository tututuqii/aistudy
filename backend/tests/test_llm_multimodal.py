"""多模态请求体的测试（V0.6.7）。

图片能力只通过**既有的** `LLMClient` 接口进来（不新增第二条发 HTTP 的路），
所以这里要同时钉住两件事：

1. 带图时 user 消息是「文字 + 图片」数组，走 OpenAI 兼容的 data URI；
2. **不带图时行为一个字节都不变**——分类器、教学链、普通聊天都走纯文本，
   它们的请求体不能因为这次改动而漂移。
"""

from __future__ import annotations

import pytest

from app.llm.base import LLMChatOptions, LLMImage
from app.llm.local import LocalLLMClient


def a_client() -> LocalLLMClient:
    return LocalLLMClient(
        base_url="http://127.0.0.1:8080/v1",
        model="Qwen3.5-4B-Q4_K_M",
        max_tokens=512,
        temperature=0.7,
    )


def an_image(mime: str = "image/png", data: str = "QUJD") -> LLMImage:
    return LLMImage(mime_type=mime, data_base64=data)


# --------------------------------------------------------------------- 契约


def test_images_default_to_empty() -> None:
    """默认无图——既有调用方一个字都不用改。"""
    assert LLMChatOptions().images == ()


def test_data_uri_format_matches_the_openai_compatible_protocol() -> None:
    assert an_image().data_uri == "data:image/png;base64,QUJD"


def test_image_contract_is_frozen() -> None:
    image = an_image()

    with pytest.raises(Exception):
        image.mime_type = "image/jpeg"  # type: ignore[misc]


def test_options_are_frozen() -> None:
    options = LLMChatOptions(images=(an_image(),))

    with pytest.raises(Exception):
        options.images = ()  # type: ignore[misc]


# --------------------------------------------------------------------- 纯文本不变


def test_plain_message_stays_a_string() -> None:
    payload = a_client().build_payload("你好")

    assert payload["messages"] == [{"role": "user", "content": "你好"}]


def test_plain_message_with_system_prompt_puts_system_first() -> None:
    payload = a_client().build_payload("你好", options=LLMChatOptions(system_prompt="你是老师"))

    assert payload["messages"][0] == {"role": "system", "content": "你是老师"}
    assert payload["messages"][1] == {"role": "user", "content": "你好"}


def test_empty_images_tuple_is_the_same_as_no_options() -> None:
    """显式传一个空元组也必须走字符串分支。"""
    client = a_client()

    with_empty = client.build_payload("你好", options=LLMChatOptions(images=()))
    without = client.build_payload("你好")

    assert with_empty == without


# --------------------------------------------------------------------- 带图


def test_image_turns_user_content_into_a_parts_array() -> None:
    payload = a_client().build_payload("看图", options=LLMChatOptions(images=(an_image(),)))

    message = payload["messages"][-1]
    assert message["role"] == "user"
    assert isinstance(message["content"], list)
    assert message["content"][0] == {"type": "text", "text": "看图"}
    assert message["content"][1] == {
        "type": "image_url",
        "image_url": {"url": "data:image/png;base64,QUJD"},
    }


def test_text_part_always_comes_before_the_images() -> None:
    """与 llama-server 的多模态模板一致：先文字、后图片。"""
    payload = a_client().build_payload(
        "看图",
        options=LLMChatOptions(images=(an_image(), an_image(mime="image/jpeg"))),
    )

    types = [part["type"] for part in payload["messages"][-1]["content"]]
    assert types == ["text", "image_url", "image_url"]


def test_system_prompt_still_precedes_the_multimodal_user_message() -> None:
    payload = a_client().build_payload(
        "看图",
        options=LLMChatOptions(system_prompt="你是老师", images=(an_image(),)),
    )

    assert payload["messages"][0]["role"] == "system"
    assert payload["messages"][1]["role"] == "user"


def test_empty_text_is_kept_as_a_text_part() -> None:
    """提取器的提示词永远非空，但空文字也不该让请求变成"只有图片"这种非法形状。"""
    payload = a_client().build_payload("", options=LLMChatOptions(images=(an_image(),)))

    assert payload["messages"][-1]["content"][0] == {"type": "text", "text": ""}


def test_images_use_data_uri_so_no_external_url_is_needed() -> None:
    """本机不暴露文件服务，所以图片必须内嵌成 data URI。"""
    payload = a_client().build_payload("看图", options=LLMChatOptions(images=(an_image(),)))

    url = payload["messages"][-1]["content"][1]["image_url"]["url"]
    assert url.startswith("data:image/png;base64,")


# --------------------------------------------------------------------- 非思考与 JSON


@pytest.mark.parametrize("with_image", [False, True])
def test_thinking_is_disabled_in_both_shapes(with_image: bool) -> None:
    """非思考是**全局**约束：加了图片之后这条不能丢。"""
    options = LLMChatOptions(images=(an_image(),) if with_image else ())

    payload = a_client().build_payload("你好", options=options)

    assert payload["chat_template_kwargs"] == {"enable_thinking": False}
    assert payload["reasoning_effort"] == "none"


def test_request_json_adds_response_format_even_with_images() -> None:
    """识别走的就是"带图 + 强制 JSON"这个组合，必须能共存。"""
    options = LLMChatOptions(images=(an_image(),), request_json=True)

    payload = a_client().build_payload("识别", options=options)

    assert payload["response_format"] == {"type": "json_object"}


def test_response_format_absent_when_not_requested() -> None:
    payload = a_client().build_payload("你好", options=LLMChatOptions(images=(an_image(),)))

    assert "response_format" not in payload


@pytest.mark.parametrize("with_image", [False, True])
def test_per_call_overrides_apply_in_both_shapes(with_image: bool) -> None:
    options = LLMChatOptions(
        images=(an_image(),) if with_image else (),
        temperature=0.1,
        max_tokens=2048,
    )

    payload = a_client().build_payload("你好", options=options)

    assert payload["temperature"] == pytest.approx(0.1)
    assert payload["max_tokens"] == 2048


def test_stream_flag_is_independent_of_images() -> None:
    payload = a_client().build_payload(
        "看图", stream=True, options=LLMChatOptions(images=(an_image(),))
    )

    assert payload["stream"] is True
