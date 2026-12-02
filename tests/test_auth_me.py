"""验证 Bearer 身份认证、令牌声明和用户存在性。"""

from datetime import UTC, datetime

import jwt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, delete, select

from app.models import User
from app.schemas import UserResponse

TEST_SIGNING_KEY = "ab" * 32


@pytest.fixture(autouse=True)
def configure_test_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """使用独立测试密钥，不依赖或修改真实开发密钥。"""
    monkeypatch.setenv("FLOWPILOT_JWT_SECRET", TEST_SIGNING_KEY)


@pytest.fixture
def logged_in_user(
    client: TestClient,
    db_connection: Connection,
) -> tuple[UserResponse, str]:
    """通过真实注册和登录接口准备用户及其令牌。"""
    email = "auth-me-user@example.com"
    existing = db_connection.execute(select(User.id).where(User.email == email)).first()
    assert existing is None, "测试专用邮箱已存在，请先排查残留数据"

    payload = {
        "email": email,
        "password": "FlowPilot-auth-me-password!",
    }
    registered = client.post("/auth/register", json=payload)
    assert registered.status_code == 201
    user = UserResponse.model_validate(registered.json())

    logged_in = client.post("/auth/login", json=payload)
    assert logged_in.status_code == 200

    return user, logged_in.json()["access_token"]


def _valid_claims(user_id: int) -> dict[str, str | int]:
    """为真实测试用户构造有效声明，供失败测试只改变一个条件。"""
    now = int(datetime.now(UTC).timestamp())
    return {
        "sub": str(user_id),
        "iat": now,
        "exp": now + 1800,
        "iss": "flowpilot",
        "aud": "flowpilot-api",
    }


def test_register_login_and_read_current_user(
    client: TestClient,
    logged_in_user: tuple[UserResponse, str],
) -> None:
    """通过注册、登录和携带令牌查询完成身份闭环。"""
    user, token = logged_in_user

    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 200
    assert response.headers["Cache-Control"] == "no-store"
    assert response.json() == user.model_dump(mode="json")
    assert set(response.json()) == {"id", "email", "created_at"}


@pytest.mark.parametrize(
    "authorization",
    [None, "Basic abc", "Bearer", "Bearer not-a-jwt"],
)
def test_missing_or_malformed_credentials_return_401(
    client: TestClient,
    authorization: str | None,
) -> None:
    """缺失、错误认证类型和损坏令牌返回相同的认证失败。"""
    headers = {} if authorization is None else {"Authorization": authorization}
    response = client.get("/auth/me", headers=headers)

    assert response.status_code == 401
    assert response.json() == {"detail": "身份凭据无效或已过期"}
    assert response.headers["WWW-Authenticate"] == "Bearer"


@pytest.mark.parametrize(
    ("claim_name", "invalid_value"),
    [
        ("exp", 0),
        ("iss", "other-service"),
        ("aud", "other-api"),
        ("sub", "not-a-number"),
        ("sub", "2147483648"),
        ("sub", 1),
        ("iat", 4_102_444_800),
    ],
)
def test_invalid_claims_are_rejected(
    client: TestClient,
    logged_in_user: tuple[UserResponse, str],
    claim_name: str,
    invalid_value: str | int,
) -> None:
    """真实用户对应的令牌声明不合法时也必须拒绝。"""
    user, _ = logged_in_user
    claims = _valid_claims(user.id)
    claims[claim_name] = invalid_value

    token = jwt.encode(claims, TEST_SIGNING_KEY, algorithm="HS256")
    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "身份凭据无效或已过期"}


@pytest.mark.parametrize("claim_name", ["sub", "iat", "exp", "iss", "aud"])
def test_required_claim_cannot_be_missing(
    client: TestClient,
    logged_in_user: tuple[UserResponse, str],
    claim_name: str,
) -> None:
    """即使签名正确，也不能接受缺失必需声明的令牌。"""
    user, _ = logged_in_user
    claims = _valid_claims(user.id)
    del claims[claim_name]

    token = jwt.encode(claims, TEST_SIGNING_KEY, algorithm="HS256")
    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "身份凭据无效或已过期"}


@pytest.mark.parametrize(
    ("signing_key", "algorithm"),
    [
        ("cd" * 32, "HS256"),
        (TEST_SIGNING_KEY, "HS384"),
    ],
)
def test_wrong_key_or_disallowed_algorithm_is_rejected(
    client: TestClient,
    logged_in_user: tuple[UserResponse, str],
    signing_key: str,
    algorithm: str,
) -> None:
    """拒绝错误密钥签名以及服务端未允许的算法。"""
    user, _ = logged_in_user
    token = jwt.encode(
        _valid_claims(user.id),
        signing_key,
        algorithm=algorithm,
    )

    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "身份凭据无效或已过期"}


def test_deleted_user_cannot_use_existing_token(
    client: TestClient,
    db_connection: Connection,
    logged_in_user: tuple[UserResponse, str],
) -> None:
    """用户删除后，尚未过期的原令牌也不能通过认证。"""
    user, token = logged_in_user

    # 只删除本次测试创建的用户，最终仍由测试外层事务统一回滚。
    db_connection.execute(delete(User).where(User.id == user.id))

    response = client.get(
        "/auth/me",
        headers={"Authorization": f"Bearer {token}"},
    )

    assert response.status_code == 401
    assert response.json() == {"detail": "身份凭据无效或已过期"}


def test_missing_server_key_is_not_reported_as_bad_credentials(
    client: TestClient,
    logged_in_user: tuple[UserResponse, str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """服务端配置错误应继续抛出，不能冒充用户认证失败。"""
    _, token = logged_in_user
    monkeypatch.delenv("FLOWPILOT_JWT_SECRET", raising=False)

    with pytest.raises(RuntimeError, match="FLOWPILOT_JWT_SECRET"):
        client.get(
            "/auth/me",
            headers={"Authorization": f"Bearer {token}"},
        )
