"""账户注册的正常、冲突、非法输入和事务回滚测试。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, select

from app.models import User
from app.schemas import UserResponse
from app.security import verify_password


def _assert_email_unused(connection: Connection, email: str) -> None:
    """拒绝覆盖测试专用邮箱已有的数据。"""
    existing = connection.execute(select(User.id).where(User.email == email)).first()
    assert existing is None, "测试专用邮箱已存在，请先排查残留数据"


@pytest.mark.parametrize(
    "password",
    [
        "a" * 15,
        "a" * 128,
        "  FlowPilot-register-2026!  ",
    ],
)
def test_register_stores_hash_and_returns_public_fields(
    client: TestClient,
    db_connection: Connection,
    password: str,
) -> None:
    """接受合法长度及含空格密码，只返回公开字段并保存有效哈希。"""
    email = "register-success@example.com"
    _assert_email_unused(db_connection, email)

    response = client.post(
        "/auth/register",
        json={"email": "Register-Success@EXAMPLE.COM", "password": password},
    )
    assert response.status_code == 201
    data = response.json()
    assert set(data) == {"id", "email", "created_at"}

    returned = UserResponse.model_validate(data)
    assert returned.id > 0
    assert returned.email == email
    assert returned.created_at.utcoffset() is not None

    row = (
        db_connection.execute(
            select(User.email, User.password_hash, User.created_at).where(
                User.id == returned.id
            )
        )
        .mappings()
        .one()
    )

    assert row["email"] == email
    assert row["created_at"] == returned.created_at
    assert row["password_hash"] != password
    assert verify_password(password, row["password_hash"]) is True

    if password != password.strip():
        assert verify_password(password.strip(), row["password_hash"]) is False


@pytest.mark.parametrize(
    "repeated_email",
    ["register-conflict@example.com", "Register-Conflict@EXAMPLE.COM"],
)
def test_duplicate_registration_preserves_original_user(
    client: TestClient,
    db_connection: Connection,
    repeated_email: str,
) -> None:
    """规范化后邮箱相同即冲突，原账户和密码哈希不能被覆盖。"""
    email = "register-conflict@example.com"
    _assert_email_unused(db_connection, email)

    created = client.post(
        "/auth/register",
        json={"email": email, "password": "Original-password-2026!"},
    )
    assert created.status_code == 201

    statement = select(User.id, User.email, User.password_hash, User.created_at).where(
        User.email == email
    )
    before = dict(db_connection.execute(statement).mappings().one())

    repeated = client.post(
        "/auth/register",
        json={"email": repeated_email, "password": "Different-password-2026!"},
    )
    assert repeated.status_code == 409
    assert repeated.json() == {"detail": "邮箱已被注册"}

    after = dict(db_connection.execute(statement).mappings().one())
    assert after == before

    count = db_connection.scalar(
        select(func.count()).select_from(User).where(User.email == email)
    )
    assert count == 1


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {
            "email": "not-an-email",
            "password": "Invalid-request-password!",
        },
        {"email": "register-invalid@example.com", "password": "a" * 14},
        {"email": "register-invalid@example.com", "password": "a" * 129},
        {"email": "register-invalid@example.com", "password": " " * 15},
        {"email": "register-invalid@example.com", "password": 123},
        {
            "email": "register-invalid@example.com",
            "password": "Invalid-request-password!",
            "id": 999,
        },
        {
            "email": "register-invalid@example.com",
            "password": "Invalid-request-password!",
            "password_hash": "must-not-be-stored",
        },
        {
            "email": "register-invalid@example.com",
            "password": "Invalid-request-password!",
            "role": "owner",
        },
    ],
)
def test_invalid_registration_does_not_insert_or_echo_input(
    client: TestClient,
    db_connection: Connection,
    payload: dict[str, object],
) -> None:
    """非法注册不落库，错误响应只包含固定提示。"""
    count_statement = select(func.count()).select_from(User)
    before = db_connection.scalar(count_statement)

    response = client.post("/auth/register", json=payload)

    assert response.status_code == 422
    assert response.json() == {"detail": "注册参数不合法"}
    assert db_connection.scalar(count_statement) == before


def test_invalid_json_does_not_echo_password(
    client: TestClient,
    db_connection: Connection,
) -> None:
    """JSON 解析失败时也不能把请求正文或密码放入错误响应。"""
    count_statement = select(func.count()).select_from(User)
    before = db_connection.scalar(count_statement)

    response = client.post(
        "/auth/register",
        content='{"password":"Malformed-json-password!",',
        headers={"Content-Type": "application/json"},
    )

    assert response.status_code == 422
    assert response.json() == {"detail": "注册参数不合法"}
    assert db_connection.scalar(count_statement) == before


def test_registration_rolls_back_on_response_failure(
    client: TestClient,
    db_connection: Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """确认 INSERT 已执行后制造响应构造失败，验证业务事务回滚。"""
    email = "register-rollback@example.com"
    _assert_email_unused(db_connection, email)

    def fail_response(
        cls: type[UserResponse],
        value: object,
    ) -> UserResponse:
        """先确认用户已写入当前事务，再制造异常。"""
        assert cls is UserResponse
        assert isinstance(value, User)
        assert value.id > 0

        stored_id = db_connection.scalar(select(User.id).where(User.email == email))
        assert stored_id == value.id
        raise RuntimeError("模拟注册响应构造失败")

    with monkeypatch.context() as patcher:
        patcher.setattr(
            UserResponse,
            "model_validate",
            classmethod(fail_response),
        )

        with pytest.raises(RuntimeError, match="模拟注册响应构造失败"):
            client.post(
                "/auth/register",
                json={"email": email, "password": "Rollback-password-2026!"},
            )

    # fixture 尚未结束，不能用最终清理代替业务回滚验证。
    remaining = db_connection.scalar(
        select(func.count()).select_from(User).where(User.email == email)
    )
    assert remaining == 0
