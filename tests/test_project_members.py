"""验证项目成员添加权限、重复冲突和业务事务回滚。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, insert, select

from app.models import Project, ProjectMember, User
from app.schemas import ProjectMemberResponse

PROJECT_NAME = "成员添加接口验收"


@pytest.fixture(autouse=True)
def configure_test_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """使用独立测试密钥。"""
    monkeypatch.setenv("FLOWPILOT_JWT_SECRET", "ab" * 32)


def _create_account(
    client: TestClient,
    connection: Connection,
    email: str,
) -> tuple[int, dict[str, str]]:
    """通过真实注册和登录准备账户。"""
    existing = connection.execute(select(User.id).where(User.email == email)).first()
    assert existing is None, "测试专用邮箱已存在，请先排查残留数据"

    payload = {
        "email": email,
        "password": "FlowPilot-project-member-test!",
    }
    registered = client.post("/auth/register", json=payload)
    assert registered.status_code == 201

    logged_in = client.post("/auth/login", json=payload)
    assert logged_in.status_code == 200

    return registered.json()["id"], {
        "Authorization": f"Bearer {logged_in.json()['access_token']}",
    }


@pytest.fixture
def membership_scene(
    client: TestClient,
    db_connection: Connection,
) -> tuple[dict[str, str], dict[str, str], int, int]:
    """返回 owner 请求头、目标用户请求头、项目编号和目标用户编号。"""
    existing = db_connection.execute(
        select(Project.id).where(Project.name == PROJECT_NAME)
    ).first()
    assert existing is None, "测试专用项目已存在，请先排查残留数据"

    _, owner_headers = _create_account(
        client, db_connection, "project-member-owner@example.com"
    )
    target_id, target_headers = _create_account(
        client, db_connection, "project-member-target@example.com"
    )

    created = client.post(
        "/projects",
        json={"name": PROJECT_NAME},
        headers=owner_headers,
    )
    assert created.status_code == 201

    return owner_headers, target_headers, created.json()["id"], target_id


def _member_count(connection: Connection, project_id: int) -> int:
    """读取指定项目的成员数量。"""
    return connection.execute(
        select(func.count())
        .select_from(ProjectMember)
        .where(ProjectMember.project_id == project_id)
    ).scalar_one()


@pytest.mark.parametrize("requested_role", [None, "read_only"])
def test_owner_adds_member_and_grants_project_visibility(
    client: TestClient,
    db_connection: Connection,
    membership_scene: tuple[dict[str, str], dict[str, str], int, int],
    requested_role: str | None,
) -> None:
    """owner 可添加默认普通成员或只读成员，新成员随即获得项目可见性。"""
    owner_headers, target_headers, project_id, target_id = membership_scene
    payload: dict[str, int | str] = {"user_id": target_id}
    if requested_role is not None:
        payload["role"] = requested_role

    response = client.post(
        f"/projects/{project_id}/members",
        json=payload,
        headers=owner_headers,
    )
    assert response.status_code == 201

    returned = ProjectMemberResponse.model_validate(response.json())
    assert returned.project_id == project_id
    assert returned.user_id == target_id
    assert returned.role == (requested_role or "member")
    assert returned.created_at.utcoffset() is not None
    assert _member_count(db_connection, project_id) == 2

    stored = (
        db_connection.execute(
            select(
                ProjectMember.project_id,
                ProjectMember.user_id,
                ProjectMember.role,
                ProjectMember.created_at,
            ).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == target_id,
            )
        )
        .mappings()
        .one()
    )
    assert dict(stored) == returned.model_dump()

    detail = client.get(
        f"/projects/{project_id}",
        headers=target_headers,
    )
    assert detail.status_code == 200

    listing = client.get("/projects", headers=target_headers)
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [project_id]


@pytest.mark.parametrize("actor_role", ["member", "read_only"])
def test_non_owner_member_cannot_add_another_user(
    client: TestClient,
    db_connection: Connection,
    membership_scene: tuple[dict[str, str], dict[str, str], int, int],
    actor_role: str,
) -> None:
    """普通和只读成员可见项目，但不能管理成员。"""
    _, actor_headers, project_id, actor_id = membership_scene

    db_connection.execute(
        insert(ProjectMember).values(
            project_id=project_id,
            user_id=actor_id,
            role=actor_role,
        )
    )
    candidate_id, _ = _create_account(
        client, db_connection, "project-member-other@example.com"
    )
    before = _member_count(db_connection, project_id)

    response = client.post(
        f"/projects/{project_id}/members",
        json={"user_id": candidate_id},
        headers=actor_headers,
    )

    assert response.status_code == 403
    assert response.json() == {"detail": "只有项目 owner 可以添加成员"}
    assert _member_count(db_connection, project_id) == before

    stored_role = db_connection.scalar(
        select(ProjectMember.role).where(
            ProjectMember.project_id == project_id,
            ProjectMember.user_id == actor_id,
        )
    )
    assert stored_role == actor_role


def test_outsider_cannot_join_project_by_adding_self(
    client: TestClient,
    db_connection: Connection,
    membership_scene: tuple[dict[str, str], dict[str, str], int, int],
) -> None:
    """非成员即使知道真实项目编号，也不能把自己加入项目。"""
    _, outsider_headers, project_id, outsider_id = membership_scene
    before = _member_count(db_connection, project_id)

    response = client.post(
        f"/projects/{project_id}/members",
        json={"user_id": outsider_id},
        headers=outsider_headers,
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "项目不存在或无权访问"}
    assert _member_count(db_connection, project_id) == before


def test_duplicate_addition_does_not_overwrite_role(
    client: TestClient,
    db_connection: Connection,
    membership_scene: tuple[dict[str, str], dict[str, str], int, int],
) -> None:
    """重复添加返回 409，不能借添加接口覆盖原角色或创建时间。"""
    owner_headers, _, project_id, target_id = membership_scene
    path = f"/projects/{project_id}/members"

    created = client.post(
        path,
        json={"user_id": target_id, "role": "read_only"},
        headers=owner_headers,
    )
    assert created.status_code == 201

    repeated = client.post(
        path,
        json={"user_id": target_id, "role": "member"},
        headers=owner_headers,
    )
    assert repeated.status_code == 409
    assert repeated.json() == {"detail": "该用户已是项目成员"}

    stored = (
        db_connection.execute(
            select(
                ProjectMember.project_id,
                ProjectMember.user_id,
                ProjectMember.role,
                ProjectMember.created_at,
            ).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == target_id,
            )
        )
        .mappings()
        .one()
    )

    assert (
        ProjectMemberResponse.model_validate(dict(stored)).model_dump(mode="json")
        == created.json()
    )
    assert _member_count(db_connection, project_id) == 2


def test_owner_cannot_add_missing_user(
    client: TestClient,
    db_connection: Connection,
    membership_scene: tuple[dict[str, str], dict[str, str], int, int],
) -> None:
    """目标用户不存在时返回 404，不新增成员。"""
    owner_headers, _, project_id, _ = membership_scene
    max_id = db_connection.execute(select(func.max(User.id))).scalar_one()
    assert max_id is not None and max_id < 2_147_483_647
    before = _member_count(db_connection, project_id)

    response = client.post(
        f"/projects/{project_id}/members",
        json={"user_id": max_id + 1},
        headers=owner_headers,
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "目标用户不存在"}
    assert _member_count(db_connection, project_id) == before


def test_missing_project_returns_same_visibility_error(
    client: TestClient,
    db_connection: Connection,
    membership_scene: tuple[dict[str, str], dict[str, str], int, int],
) -> None:
    """不存在项目与无项目可见性使用相同的对外响应。"""
    owner_headers, _, project_id, target_id = membership_scene
    max_id = db_connection.execute(select(func.max(Project.id))).scalar_one()
    assert max_id is not None and max_id < 2_147_483_647
    before = _member_count(db_connection, project_id)

    response = client.post(
        f"/projects/{max_id + 1}/members",
        json={"user_id": target_id},
        headers=owner_headers,
    )

    assert response.status_code == 404
    assert response.json() == {"detail": "项目不存在或无权访问"}
    assert _member_count(db_connection, project_id) == before


def test_member_addition_requires_authentication(
    client: TestClient,
    db_connection: Connection,
    membership_scene: tuple[dict[str, str], dict[str, str], int, int],
) -> None:
    """未登录请求不能添加成员。"""
    _, _, project_id, target_id = membership_scene
    before = _member_count(db_connection, project_id)

    response = client.post(
        f"/projects/{project_id}/members",
        json={"user_id": target_id},
    )

    assert response.status_code == 401
    assert _member_count(db_connection, project_id) == before


@pytest.mark.parametrize(
    "override",
    [
        {"role": "owner"},
        {"role": "admin"},
        {"user_id": 0},
        {"user_id": 2_147_483_648},
        {"actor_id": 999},
    ],
)
def test_invalid_member_request_does_not_write(
    client: TestClient,
    db_connection: Connection,
    membership_scene: tuple[dict[str, str], dict[str, str], int, int],
    override: dict[str, int | str],
) -> None:
    """拒绝非法角色、非法编号和客户端指定执行者等额外字段。"""
    owner_headers, _, project_id, target_id = membership_scene
    before = _member_count(db_connection, project_id)

    payload: dict[str, int | str] = {
        "user_id": target_id,
        "role": "member",
    }
    payload.update(override)

    response = client.post(
        f"/projects/{project_id}/members",
        json=payload,
        headers=owner_headers,
    )

    assert response.status_code == 422
    assert _member_count(db_connection, project_id) == before


def test_response_failure_rolls_back_member_addition(
    client: TestClient,
    db_connection: Connection,
    membership_scene: tuple[dict[str, str], dict[str, str], int, int],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成员 INSERT 已执行后，响应构造失败应回滚本次添加。"""
    owner_headers, _, project_id, target_id = membership_scene
    before = _member_count(db_connection, project_id)

    def fail_response(
        cls: type[ProjectMemberResponse],
        value: object,
    ) -> ProjectMemberResponse:
        """确认新成员已写入当前事务后，再制造异常。"""
        assert cls is ProjectMemberResponse
        assert isinstance(value, ProjectMember)
        assert value.project_id == project_id
        assert value.user_id == target_id

        stored_role = db_connection.scalar(
            select(ProjectMember.role).where(
                ProjectMember.project_id == project_id,
                ProjectMember.user_id == target_id,
            )
        )
        assert stored_role == "member"
        raise RuntimeError("模拟成员响应构造失败")

    with monkeypatch.context() as patcher:
        patcher.setattr(
            ProjectMemberResponse,
            "model_validate",
            classmethod(fail_response),
        )

        with pytest.raises(RuntimeError, match="模拟成员响应构造失败"):
            client.post(
                f"/projects/{project_id}/members",
                json={"user_id": target_id},
                headers=owner_headers,
            )

    # fixture 尚未清理，检查业务事务自身是否撤销了本次写入。
    assert _member_count(db_connection, project_id) == before
