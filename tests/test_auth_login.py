"""验证登录凭据、令牌内容、非法输入和密钥配置失败。"""

from datetime import UTC, datetime

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, select

from app.models import User
from app.tokens import create_access_token

# 仅用于测试，不能复制到开发或生产配置。
TEST_SIGNING_KEY = "ab" * 32


@pytest.fixture(autouse=True)
def configure_test_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """当前文件的测试使用独立密钥，不依赖真实本地签名密钥。"""
    monkeypatch.setenv("FLOWPILOT_JWT_SECRET", TEST_SIGNING_KEY)


def _register_user(
    client: TestClient,
    connection: Connection,
) -> int:
    """创建当前测试使用的账户，不覆盖已有数据。"""
    email = "login-user@example.com"
    existing = connection.execute(select(User.id).where(User.email == email)).first()
    assert existing is None, "测试专用邮箱已存在，请先排查残留数据"

    response = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": "  FlowPilot-login-password!  ",
        },
    )
    assert response.status_code == 201
    return response.json()["id"]


def test_login_returns_valid_access_token(
    client: TestClient,
    db_connection: Connection,
) -> None:
    """验证邮箱规范化、密码原文、签名及令牌有效期。"""
    user_id = _register_user(client, db_connection)
    before = int(datetime.now(UTC).timestamp())

    response = client.post(
        "/auth/login",
        json={
            "email": "Login-User@EXAMPLE.COM",
            "password": "  FlowPilot-login-password!  ",
        },
    )
    after = int(datetime.now(UTC).timestamp())

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"

    data = response.json()
    assert set(data) == {"access_token", "token_type"}
    assert data["token_type"] == "bearer"

    # 固定允许的算法，真正验证签名、有效期、签发方和使用方。
    claims = jwt.decode(
        data["access_token"],
        TEST_SIGNING_KEY,
        algorithms=["HS256"],
        issuer="flowpilot",
        audience="flowpilot-api",
        options={"require": ["sub", "iat", "exp", "iss", "aud"]},
    )
    assert set(claims) == {"sub", "iat", "exp", "iss", "aud"}
    assert claims["sub"] == str(user_id)
    assert before <= claims["iat"] <= after
    assert claims["exp"] - claims["iat"] == 30 * 60


@pytest.mark.parametrize(
    "email",
    ["login-user@example.com", "login-missing@example.com"],
)
def test_invalid_credentials_return_same_error(
    client: TestClient,
    db_connection: Connection,
    email: str,
) -> None:
    """账户不存在和密码错误返回相同结果，不修改原账户。"""
    _register_user(client, db_connection)

    statement = select(User.id, User.email, User.password_hash, User.created_at).where(
        User.email == "login-user@example.com"
    )
    before = dict(db_connection.execute(statement).mappings().one())

    response = client.post(
        "/auth/login",
        json={"email": email, "password": "Wrong-password-2026!"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "邮箱或密码错误"}
    assert response.headers["WWW-Authenticate"] == "Bearer"
    assert dict(db_connection.execute(statement).mappings().one()) == before


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"email": "invalid-email", "password": "Login-invalid-password!"},
        {"email": "login-user@example.com", "password": 123},
        {"email": "login-user@example.com", "password": "a" * 129},
        {
            "email": "login-user@example.com",
            "password": "Login-invalid-password!",
            "role": "owner",
        },
    ],
)
def test_invalid_login_does_not_echo_input_or_write_users(
    client: TestClient,
    db_connection: Connection,
    payload: dict[str, object],
) -> None:
    """非法登录返回固定提示，不产生用户记录。"""
    statement = select(func.count()).select_from(User)
    before = db_connection.scalar(statement)

    response = client.post("/auth/login", json=payload)

    assert response.status_code == 422
    assert response.json() == {"detail": "登录参数不合法"}
    assert db_connection.scalar(statement) == before


def test_invalid_login_json_does_not_echo_password(
    client: TestClient,
) -> None:
    """JSON 解析失败时也不回显原始密码。"""
    response = client.post(
        "/auth/login",
        content='{"password":"Login-malformed-password!",',
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 422
    assert response.json() == {"detail": "登录参数不合法"}


@pytest.mark.parametrize("signing_key", [None, "short-key"])
def test_invalid_signing_key_prevents_token_creation(
    monkeypatch: pytest.MonkeyPatch,
    signing_key: str | None,
) -> None:
    """密钥缺失或过短时拒绝签发，不能退回到默认密钥。"""
    if signing_key is None:
        monkeypatch.delenv("FLOWPILOT_JWT_SECRET", raising=False)
    else:
        monkeypatch.setenv("FLOWPILOT_JWT_SECRET", signing_key)

    with pytest.raises(RuntimeError, match="FLOWPILOT_JWT_SECRET"):
        create_access_token(1)
