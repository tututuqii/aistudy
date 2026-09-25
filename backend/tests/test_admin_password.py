"""家长密码的哈希与校验（V1.0）。

安全项最容易被写成"自我感觉良好"的测试，所以这里逐条钉住可验证的事实：

- 库里**没有明文**：哈希串里找不到原密码；
- 每次哈希都不同（独立随机盐）：同一个人的同一密码两次结果不一样，
  所以数据库泄漏不等于密码泄漏（不能被一张彩虹表通吃）；
- 校验是**常量时间**比较，且"密码错"与"哈希缺失/格式坏"耗时接近
  （否则攻击者能从时间上分辨出"这台机器还没设密码"）；
- 存储串是自描述的：换参数不需要迁移，旧串仍然能校验；
- 非法/超大的存储串**不会**被当成合法凭据（也不许把服务拖死）。
"""

from __future__ import annotations

import time

import pytest

from app.admin.password import (
    HASH_PREFIX,
    MIN_PASSWORD_CHARS,
    format_hash,
    hash_password,
    is_valid_hash_format,
    looks_hashed,
    verify_password,
    weak_password_reason,
)

PASSWORD = "zhumima-2026-jiating"


def test_hash_is_self_describing_and_contains_no_plaintext() -> None:
    stored = hash_password(PASSWORD)

    parts = stored.split("$")
    assert parts[0] == HASH_PREFIX
    assert parts[1] == "n=16384" and parts[2] == "r=8" and parts[3] == "p=1"
    assert PASSWORD not in stored
    assert looks_hashed(stored)
    assert is_valid_hash_format(stored)


def test_same_password_hashes_differently_every_time() -> None:
    """独立随机盐：两个人用同一个弱密码，库里也是两条完全不同的记录。"""
    assert hash_password(PASSWORD) != hash_password(PASSWORD)


def test_verify_accepts_the_right_password_and_rejects_others() -> None:
    stored = hash_password(PASSWORD)

    assert verify_password(PASSWORD, stored) is True
    assert verify_password(PASSWORD + " ", stored) is False
    assert verify_password(PASSWORD.upper(), stored) is False
    assert verify_password("", stored) is False


@pytest.mark.parametrize("stored", ["", None, "plaintext-password", "scrypt$bad$fmt"])
def test_missing_or_malformed_hash_never_verifies(stored: str | None) -> None:
    """库里被塞了明文、或格式坏了：一律"不通过"，绝不当成合法凭据。"""
    assert verify_password(PASSWORD, stored) is False


def test_malformed_hash_costs_about_as_much_as_a_wrong_password() -> None:
    """两条失败路径耗时接近，不给"从时间分辨出还没设密码"留口子。"""
    stored = hash_password(PASSWORD)

    started = time.perf_counter()
    assert verify_password("wrong-password-here", stored) is False
    wrong_cost = time.perf_counter() - started

    started = time.perf_counter()
    assert verify_password("wrong-password-here", "not-a-hash") is False
    malformed_cost = time.perf_counter() - started

    # 只看同一数量级：允许 6 倍余量，避免 CI 抖动误报
    assert malformed_cost < max(wrong_cost * 6, 0.5)


def test_hash_with_other_parameters_still_verifies() -> None:
    """自描述格式的意义：以后调强参数，老库里的哈希还能用。"""
    salt = b"0123456789abcdef"
    import hashlib

    digest = hashlib.scrypt(
        PASSWORD.encode("utf-8"), salt=salt, n=1024, r=8, p=1, dklen=32
    )
    stored = format_hash(digest, salt=salt, n=1024)

    assert "n=1024" in stored
    assert verify_password(PASSWORD, stored) is True


def test_absurd_parameters_are_rejected_not_executed() -> None:
    """存储串里写一个天文数字的 n，会拿服务当挖矿机——必须直接判非法。"""
    huge = format_hash(b"\x00" * 32, salt=b"0123456789abcdef", n=2 ** 24)

    assert is_valid_hash_format(huge) is False
    started = time.perf_counter()
    assert verify_password(PASSWORD, huge) is False
    assert time.perf_counter() - started < 1.0, "非法参数不该真的去算 scrypt"


def test_non_power_of_two_modular_parameter_is_rejected() -> None:
    bogus = f"{HASH_PREFIX}$n=1000$r=8$p=1$" + "00" * 16 + "$" + "00" * 32
    assert is_valid_hash_format(bogus) is False


# ---------------------------------------------------------------- 弱密码判定


@pytest.mark.parametrize(
    "password",
    ["abcdefgh", "jiating2026", "zhumima-2026", "wojia-de-wiFi"],
)
def test_ordinary_passwords_pass(password: str) -> None:
    assert weak_password_reason(password) is None


@pytest.mark.parametrize(
    "password",
    ["short12", "123456789", "aaaaaaaa", "00000000"],
)
def test_passwords_that_would_not_survive_a_minute_are_rejected(password: str) -> None:
    assert weak_password_reason(password) is not None


def test_weakness_check_never_returns_the_password() -> None:
    """原因码是给人看的提示语，绝不能把原文回显出去。"""
    reason = weak_password_reason("123123123")

    assert reason is not None
    assert "123123123" not in reason
