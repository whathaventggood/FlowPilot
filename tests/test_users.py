"""验证真实 PostgreSQL 中的用户表默认值和邮箱唯一约束。"""

from datetime import datetime

import pytest
from sqlalchemy import Connection, func, insert, select
from sqlalchemy.exc import IntegrityError

from app.models import User
from app.security import hash_password, verify_password


def test_create_user_with_database_defaults(
    db_connection: Connection,
) -> None:
    """插入用户后读回数据，验证数据库生成的编号、时间及保存内容。"""
    email = "user-defaults@example.com"
    password = "FlowPilot-user-test-2026!"
    password_hash = hash_password(password)

    # 不覆盖已有数据；专用邮箱被占用时，先排查测试环境。
    existing = db_connection.execute(select(User.id).where(User.email == email)).first()
    assert existing is None, "测试专用邮箱已存在，请先排查残留数据"

    statement = (
        insert(User).values(email=email, password_hash=password_hash).returning(User.id)
    )
    user_id = db_connection.execute(statement).scalar_one()

    # 重新 SELECT，检查实际保存的数据，而不是只相信输入参数。
    row = (
        db_connection.execute(
            select(
                User.id,
                User.email,
                User.password_hash,
                User.created_at,
            ).where(User.id == user_id)
        )
        .mappings()
        .one()
    )

    assert user_id > 0
    assert row["email"] == email
    assert row["password_hash"] == password_hash
    assert row["password_hash"] != password
    assert verify_password(password, row["password_hash"]) is True

    created_at = row["created_at"]
    assert isinstance(created_at, datetime)
    assert created_at.utcoffset() is not None


def test_duplicate_email_is_rejected(
    db_connection: Connection,
) -> None:
    """重复邮箱插入失败后，第一条用户仍保留且没有新增重复记录。"""
    email = "user-duplicate@example.com"
    password_hash = hash_password("FlowPilot-duplicate-test-2026!")

    existing = db_connection.execute(select(User.id).where(User.email == email)).first()
    assert existing is None, "测试专用邮箱已存在，请先排查残留数据"

    first_user_id = db_connection.execute(
        insert(User).values(email=email, password_hash=password_hash).returning(User.id)
    ).scalar_one()

    # 错误先穿过内层上下文，触发保存点回滚，再由 pytest 捕获。
    with pytest.raises(IntegrityError) as error_info:
        with db_connection.begin_nested():
            db_connection.execute(
                insert(User).values(
                    email=email,
                    password_hash=password_hash,
                )
            )

    original_error = error_info.value.orig
    assert original_error.sqlstate == "23505"
    assert original_error.diag.constraint_name == "uq_users_email"

    # 此时 fixture 尚未清理，验证的是保存点回滚后的实际状态。
    count = db_connection.scalar(
        select(func.count()).select_from(User).where(User.email == email)
    )
    assert count == 1

    remaining = (
        db_connection.execute(
            select(User.id, User.password_hash).where(User.email == email)
        )
        .mappings()
        .one()
    )

    assert remaining["id"] == first_user_id
    assert remaining["password_hash"] == password_hash
