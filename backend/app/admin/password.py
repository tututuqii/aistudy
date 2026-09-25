"""家长密码的哈希与校验（V1.0）。

只用标准库 `hashlib.scrypt`：它是 Python 自带的**内存困难**口令哈希函数
（RFC 7914 推荐的构造），不需要引入 `bcrypt` / `passlib` 这类新依赖
——`00_GLOBAL.md` 冻结了"单体后端 + 不引入新基础设施"，为一个家庭后台
加一个原生依赖不值得。

存储格式（自描述，换参数不用迁移）：

```text
scrypt$n=16384$r=8$p=1$<盐 hex>$<哈希 hex>
```

三条纪律：

1. **明文密码不落库、不落日志、不进错误响应**。这个模块只接受字符串、
   只返回哈希串或布尔值，调用方拿不到任何"原文回显"的口子。
2. 每个密码一个**独立随机盐**（`secrets.token_bytes`），所以两个人用同一个
   弱密码，数据库里也是两条完全不同的记录。
3. 比较走 `hmac.compare_digest`（常量时间），不给"猜对前缀就更早返回"留下时序侧信道。
   密码不对与"格式不对/没设置"两条路径**都做一次 scrypt**，让两者耗时接近——
   否则攻击者能从响应时间分辨出"这台机器还没设密码"。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

__all__ = [
    "HASH_DELIMITER",
    "HASH_PREFIX",
    "MIN_PASSWORD_CHARS",
    "format_hash",
    "hash_password",
    "is_valid_hash_format",
    "looks_hashed",
    "verify_password",
    "weak_password_reason",
]

#: 新密码的最低长度。家庭场景刻意不要求"大小写+数字+符号"——那种规则
#: 的实测结果是便签纸贴在屏幕上。8 位是一句"别用 123456"的提醒。
MIN_PASSWORD_CHARS = 8

HASH_PREFIX = "scrypt"
HASH_DELIMITER = "$"

#: scrypt 参数。n=2^14 在 2026 年的家用手机/笔记本上是 30～80 ms 量级：
#: 登录一次完全无感，暴力枚举每一次的代价则被抬高了三个数量级。
#: 内存约 16 MB（128 * r * N 字节）。
_PARAM_N = 16384
_PARAM_R = 8
_PARAM_P = 1
_SALT_BYTES = 16
_HASH_BYTES = 32

#: 校验时允许出现的最大参数（防止有人在存储串里塞一个 n=2^22 把服务拖死）。
_MAX_N = 2 ** 18
_MAX_HASH_BYTES = 64

#: 密码不对时用来"陪跑一次 scrypt"的固定假哈希：让"没设密码/格式坏了"
#: 与"密码错了"的耗时接近。
_DUMMY_HASH = (
    f"{HASH_PREFIX}{HASH_DELIMITER}n={_PARAM_N}{HASH_DELIMITER}r={_PARAM_R}"
    f"{HASH_DELIMITER}p={_PARAM_P}{HASH_DELIMITER}"
    f"{secrets.token_hex(_SALT_BYTES)}{HASH_DELIMITER}"
    f"{secrets.token_hex(_HASH_BYTES)}"
)


def _scrypt(password: str, *, salt: bytes, n: int, r: int, p: int, length: int) -> bytes:
    return hashlib.scrypt(
        password.encode("utf-8"), salt=salt, n=n, r=r, p=p, dklen=length, maxmem=128 * r * n * 2
    )


def format_hash(
    digest: bytes, *, salt: bytes, n: int = _PARAM_N, r: int = _PARAM_R, p: int = _PARAM_P
) -> str:
    """把哈希结果拼成自描述串（也给测试与工具复用）。"""
    return HASH_DELIMITER.join(
        (HASH_PREFIX, f"n={n}", f"r={r}", f"p={p}", salt.hex(), digest.hex())
    )


def hash_password(password: str) -> str:
    """给一个明文密码算出要存进数据库的字符串。

    调用方**只**能把返回值写库；不要把它塞进日志、响应或异常。
    """
    salt = secrets.token_bytes(_SALT_BYTES)
    digest = _scrypt(password, salt=salt, n=_PARAM_N, r=_PARAM_R, p=_PARAM_P, length=_HASH_BYTES)
    return format_hash(digest, salt=salt)


def looks_hashed(value: str) -> bool:
    """这个字符串看起来像不像本模块产出的哈希（用于识别"库里被塞了明文"）。"""
    return value.startswith(f"{HASH_PREFIX}{HASH_DELIMITER}")


def is_valid_hash_format(value: str) -> bool:
    """哈希串结构是否合法（段数、参数、hex 长度都在范围内）。"""
    parts = value.split(HASH_DELIMITER)
    if len(parts) != 6 or parts[0] != HASH_PREFIX:
        return False
    params: dict[str, int] = {}
    for part in parts[1:4]:
        name, _, raw = part.partition("=")
        if name not in ("n", "r", "p") or not raw.isdigit():
            return False
        params[name] = int(raw)
    if params["n"] < 2 or params["n"] > _MAX_N or params["n"] & (params["n"] - 1):
        return False
    if not 1 <= params["r"] <= 16 or not 1 <= params["p"] <= 16:
        return False
    try:
        salt = bytes.fromhex(parts[4])
        digest = bytes.fromhex(parts[5])
    except ValueError:
        return False
    return 8 <= len(salt) <= 64 and 16 <= len(digest) <= _MAX_HASH_BYTES


def _parse(value: str) -> tuple[int, int, int, bytes, bytes] | None:
    """拆出 (n, r, p, salt, digest)；结构非法时返回 `None`（**不抛**）。"""
    if not is_valid_hash_format(value):
        return None
    parts = value.split(HASH_DELIMITER)
    n = int(parts[1].partition("=")[2])
    r = int(parts[2].partition("=")[2])
    p = int(parts[3].partition("=")[2])
    return n, r, p, bytes.fromhex(parts[4]), bytes.fromhex(parts[5])


def verify_password(password: str, stored_hash: str | None) -> bool:
    """校验密码。`stored_hash` 为空或格式非法时一律返回 `False`。

    两条路径耗时接近：非法/缺失时也对 `_DUMMY_HASH` 算一次 scrypt 再返回 False，
    避免"这台机器还没设密码"从响应时间上被区分出来。
    """
    parsed = _parse(stored_hash) if stored_hash else None
    if parsed is None:
        _scrypt(
            password or "",
            salt=bytes(_SALT_BYTES),
            n=_PARAM_N,
            r=_PARAM_R,
            p=_PARAM_P,
            length=_HASH_BYTES,
        )
        return False
    n, r, p, salt, digest = parsed
    candidate = _scrypt(password or "", salt=salt, n=n, r=r, p=p, length=len(digest))
    return hmac.compare_digest(candidate, digest)


def weak_password_reason(password: str) -> str | None:
    """密码太弱时返回原因码（中文，给页面直接显示）；合格返回 `None`。

    只挡三类真正会出事的形态：太短、纯重复、纯数字。
    刻意**不**做"必须包含符号"这类要求——它只让密码被写到便签上。
    """
    if len(password) < MIN_PASSWORD_CHARS:
        return f"至少 {MIN_PASSWORD_CHARS} 位"
    if password.isdigit():
        return "不要使用纯数字（生日、手机号都算）"
    if len(set(password)) < 3:
        return "字符过于单一"
    return None
