"""正式接口测试的数据库隔离与客户端配置。"""

import re
from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, select, text
from sqlalchemy.orm import Session

from app.db import database_url, engine, get_session
from app.main import app
from app.models import Ticket

# 未明确选择测试库时直接停止，不自动切库，也不清理开发数据。
_test_database_pattern = re.compile(r"flowpilot_(?:test|verify_[a-f0-9]{12})\Z")
if not _test_database_pattern.fullmatch(database_url.database or ""):
    raise pytest.UsageError(
        "测试只允许连接 flowpilot_test 或校验脚本新建的隔离库。请使用："
        "FLOWPILOT_DB_NAME=flowpilot_test python -m pytest"
    )


@pytest.fixture
def db_connection() -> Iterator[Connection]:
    """提供测试连接，测试结束后回滚本次测试的全部修改。"""
    with engine.connect() as connection:
        transaction = connection.begin()

        try:
            actual_database = connection.scalar(text("select current_database()"))
            if actual_database != database_url.database:
                pytest.fail("实际连接的数据库与已确认的测试库不一致")

            existing_count = connection.scalar(select(func.count()).select_from(Ticket))
            if existing_count != 0:
                pytest.fail(
                    "测试库 tickets 表不是空表，请先排查残留数据；"
                    "测试不会自动删除已有记录"
                )

            yield connection
        finally:
            transaction.rollback()


@pytest.fixture
def client(db_connection: Connection) -> Iterator[TestClient]:
    """提供连接真实测试库的客户端，每个请求创建独立会话。"""

    def override_get_session() -> Iterator[Session]:
        """让请求事务使用保存点，不提交测试的外层事务。"""
        with Session(
            bind=db_connection,
            join_transaction_mode="create_savepoint",
        ) as session:
            yield session

    original_overrides = app.dependency_overrides.copy()
    app.dependency_overrides[get_session] = override_get_session

    try:
        with TestClient(app) as test_client:
            yield test_client
    finally:
        # 恢复原配置，避免依赖替换影响其他测试。
        app.dependency_overrides.clear()
        app.dependency_overrides.update(original_overrides)


@pytest.fixture
def ticket_project_id(
    client: TestClient, db_connection: Connection, monkeypatch: pytest.MonkeyPatch
) -> int:
    """为工单回归提供真实身份和owner项目；不绕过认证或对象授权。"""
    from sqlalchemy import insert

    from app.models import Project, ProjectMember, User
    from app.tokens import create_access_token

    monkeypatch.setenv("FLOWPILOT_JWT_SECRET", "baseline-ticket-test-key-" * 3)
    user_id = db_connection.execute(
        insert(User)
        .values(email="ticket-scope@example.com", password_hash="not-used-for-login")
        .returning(User.id)
    ).scalar_one()
    project_id = db_connection.execute(
        insert(Project).values(name="工单测试范围").returning(Project.id)
    ).scalar_one()
    db_connection.execute(
        insert(ProjectMember).values(
            project_id=project_id, user_id=user_id, role="owner"
        )
    )
    client.headers["Authorization"] = "Bearer " + create_access_token(user_id)
    return project_id
