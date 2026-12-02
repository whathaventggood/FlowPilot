"""验证项目创建、owner 身份来源及多表事务回滚。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, select
from sqlalchemy.exc import IntegrityError

from app.api import projects as projects_api
from app.models import Project, ProjectMember, User
from app.schemas import ProjectResponse, UserResponse

PROJECT_NAME = "项目创建接口验收"


@pytest.fixture(autouse=True)
def configure_test_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """使用独立测试密钥。"""
    monkeypatch.setenv("FLOWPILOT_JWT_SECRET", "ab" * 32)


@pytest.fixture
def authenticated_user(
    client: TestClient,
    db_connection: Connection,
) -> tuple[UserResponse, dict[str, str]]:
    """通过注册和登录准备真实认证身份，不替换认证依赖。"""
    email = "project-create-user@example.com"

    existing = db_connection.execute(select(User.id).where(User.email == email)).first()
    assert existing is None, "测试专用邮箱已存在，请先排查残留数据"

    payload = {
        "email": email,
        "password": "FlowPilot-project-create-test!",
    }

    registered = client.post("/auth/register", json=payload)
    assert registered.status_code == 201
    user = UserResponse.model_validate(registered.json())

    logged_in = client.post("/auth/login", json=payload)
    assert logged_in.status_code == 200

    headers = {
        "Authorization": f"Bearer {logged_in.json()['access_token']}",
    }
    return user, headers


def _counts(connection: Connection) -> tuple[int, int]:
    """读取项目和成员总数，比较前后变化而不假定表为空。"""
    projects = connection.execute(
        select(func.count()).select_from(Project)
    ).scalar_one()
    members = connection.execute(
        select(func.count()).select_from(ProjectMember)
    ).scalar_one()
    return projects, members


def test_create_project_adds_authenticated_user_as_owner(
    client: TestClient,
    db_connection: Connection,
    authenticated_user: tuple[UserResponse, dict[str, str]],
) -> None:
    """项目创建后，数据库中有且仅新增一条对应的 owner 关系。"""
    user, headers = authenticated_user
    before_projects, before_members = _counts(db_connection)

    response = client.post(
        "/projects",
        json={"name": PROJECT_NAME},
        headers=headers,
    )
    assert response.status_code == 201

    returned = ProjectResponse.model_validate(response.json())
    assert returned.id > 0
    assert returned.name == PROJECT_NAME
    assert returned.created_at.utcoffset() is not None

    stored = (
        db_connection.execute(
            select(Project.name, Project.created_at).where(Project.id == returned.id)
        )
        .mappings()
        .one()
    )
    assert stored["name"] == returned.name
    assert stored["created_at"] == returned.created_at

    members = db_connection.execute(
        select(ProjectMember.user_id, ProjectMember.role).where(
            ProjectMember.project_id == returned.id
        )
    ).all()
    assert [tuple(row) for row in members] == [(user.id, "owner")]

    assert _counts(db_connection) == (
        before_projects + 1,
        before_members + 1,
    )


def test_unauthenticated_request_does_not_create_project(
    client: TestClient,
    db_connection: Connection,
) -> None:
    """未登录请求返回 401，不产生项目或成员记录。"""
    before = _counts(db_connection)

    response = client.post("/projects", json={"name": PROJECT_NAME})

    assert response.status_code == 401
    assert _counts(db_connection) == before


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"name": ""},
        {"name": " \t\n"},
        {"name": "字" * 101},
        {"name": PROJECT_NAME, "owner_id": 999},
        {"name": PROJECT_NAME, "role": "owner"},
        {"name": PROJECT_NAME, "id": 999},
    ],
)
def test_invalid_project_request_does_not_write(
    client: TestClient,
    db_connection: Connection,
    authenticated_user: tuple[UserResponse, dict[str, str]],
    payload: dict[str, object],
) -> None:
    """非法名称和客户端指定内部字段均返回 422，不写入任何业务记录。"""
    _, headers = authenticated_user
    before = _counts(db_connection)

    response = client.post("/projects", json=payload, headers=headers)

    assert response.status_code == 422
    assert _counts(db_connection) == before


def test_member_insert_failure_rolls_back_project(
    client: TestClient,
    db_connection: Connection,
    authenticated_user: tuple[UserResponse, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """项目 INSERT 已执行后，成员写入失败应撤销项目。"""
    _, headers = authenticated_user
    before = _counts(db_connection)

    def invalid_member(
        *,
        project_id: int,
        user_id: int,
        role: str,
    ) -> ProjectMember:
        """确认项目已写入，再用非法角色制造真实数据库约束错误。"""
        assert role == "owner"
        stored_id = db_connection.scalar(
            select(Project.id).where(Project.id == project_id)
        )
        assert stored_id == project_id

        return ProjectMember(
            project_id=project_id,
            user_id=user_id,
            role="admin",
        )

    with monkeypatch.context() as patcher:
        patcher.setattr(projects_api, "ProjectMember", invalid_member)

        with pytest.raises(IntegrityError) as error_info:
            client.post(
                "/projects",
                json={"name": PROJECT_NAME},
                headers=headers,
            )

    assert error_info.value.orig.sqlstate == "23514"
    assert error_info.value.orig.diag.constraint_name == "ck_project_members_role"
    assert _counts(db_connection) == before


def test_response_failure_rolls_back_project_and_member(
    client: TestClient,
    db_connection: Connection,
    authenticated_user: tuple[UserResponse, dict[str, str]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """两次 INSERT 已执行后，响应构造失败应同时撤销项目与成员。"""
    user, headers = authenticated_user
    before = _counts(db_connection)

    def fail_response(
        cls: type[ProjectResponse],
        value: object,
    ) -> ProjectResponse:
        """先核对数据库中的项目和 owner，再制造异常。"""
        assert cls is ProjectResponse
        assert isinstance(value, Project)

        stored_id = db_connection.scalar(
            select(Project.id).where(Project.id == value.id)
        )
        assert stored_id == value.id

        stored_role = db_connection.scalar(
            select(ProjectMember.role).where(
                ProjectMember.project_id == value.id,
                ProjectMember.user_id == user.id,
            )
        )
        assert stored_role == "owner"

        raise RuntimeError("模拟项目响应构造失败")

    with monkeypatch.context() as patcher:
        patcher.setattr(
            ProjectResponse,
            "model_validate",
            classmethod(fail_response),
        )

        with pytest.raises(RuntimeError, match="模拟项目响应构造失败"):
            client.post(
                "/projects",
                json={"name": PROJECT_NAME},
                headers=headers,
            )

    # 此时 fixture 尚未清理，验证的是业务事务自身的回滚。
    assert _counts(db_connection) == before
