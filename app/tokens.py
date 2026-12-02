"""生成短期访问令牌，签名密钥仅从本地环境读取。"""

import os
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path

import jwt
from dotenv import load_dotenv
from jwt.exceptions import InvalidTokenError

load_dotenv(Path(__file__).resolve().parents[1] / ".env")

ACCESS_TOKEN_EXPIRE_MINUTES = 30
TOKEN_ALGORITHM = "HS256"
TOKEN_ISSUER = "flowpilot"
TOKEN_AUDIENCE = "flowpilot-api"


def _get_signing_key() -> str:
    """读取签名密钥；配置缺失或长度不足时拒绝签发令牌。

    Raises:
        RuntimeError: 未配置至少 32 字节的签名密钥。

    Notes:
        长度检查不能保证随机性，实际密钥使用安全随机工具生成。
        不提供默认密钥，避免配置错误时仍签发可被伪造的令牌。
    """
    signing_key = os.getenv("FLOWPILOT_JWT_SECRET", "")
    if len(signing_key.encode("utf-8")) < 32:
        raise RuntimeError("FLOWPILOT_JWT_SECRET 未配置或长度不足")
    return signing_key


def create_access_token(user_id: int) -> str:
    """为通过密码验证的用户签发短期访问令牌。

    Args:
        user_id: 已通过身份校验的数据库用户编号，必须为正整数。

    Returns:
        使用服务端密钥签名的 JWT 字符串。

    Raises:
        ValueError: 用户编号不是正整数。
        RuntimeError: 签名密钥配置无效。

    Notes:
        仅放入身份与有效期信息，不放入密码、哈希或项目角色。
        项目权限后续仍由服务端查询和检查。
    """
    if user_id <= 0:
        raise ValueError("用户编号必须为正整数")

    now = datetime.now(UTC)
    expires_at = now + timedelta(minutes=ACCESS_TOKEN_EXPIRE_MINUTES)

    claims: dict[str, str | int] = {
        "sub": str(user_id),
        "iat": int(now.timestamp()),
        "exp": int(expires_at.timestamp()),
        "iss": TOKEN_ISSUER,
        "aud": TOKEN_AUDIENCE,
    }
    return jwt.encode(
        claims,
        _get_signing_key(),
        algorithm=TOKEN_ALGORITHM,
    )


def read_access_token(token: str) -> int:
    """验证访问令牌，并返回可信的用户编号。

    Args:
        token: 从 Bearer 请求头提取的 JWT 字符串。

    Returns:
        签名和声明验证通过后的正整数用户编号。

    Raises:
        InvalidTokenError: 签名、有效期、声明或用户编号不合法。
        RuntimeError: 服务端签名密钥配置无效。

    Notes:
        必须先验证签名和声明，再使用用户编号查询数据库。
        当前用户表使用 PostgreSQL integer，编号不能超出其正数范围。
    """
    claims = jwt.decode(
        token,
        _get_signing_key(),
        algorithms=[TOKEN_ALGORITHM],
        issuer=TOKEN_ISSUER,
        audience=TOKEN_AUDIENCE,
        options={"require": ["sub", "iat", "exp", "iss", "aud"]},
    )

    subject = claims.get("sub")

    # 只接受最多十位的正整数文本，避免非法或超大编号进入数据库查询。
    if (
        not isinstance(subject, str)
        or re.fullmatch(r"[1-9][0-9]{0,9}", subject) is None
    ):
        raise InvalidTokenError("令牌用户编号不合法")

    user_id = int(subject)
    if user_id > 2_147_483_647:
        raise InvalidTokenError("令牌用户编号超出范围")

    return user_id
