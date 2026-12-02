"""验证项目列表、详情权限隔离及权限过滤后的分页。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, insert, select, update

from app.models import Project, ProjectMember, User
from app.schemas import ProjectResponse

PROJECT_PREFIX = "项目读取验收-"


@pytest.fixture(autouse=True)
def configure_test_signing_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """使用独立测试密钥。"""
    monkeypatch.setenv("FLOWPILOT_JWT_SECRET", "ab" * 32)


def _create_account(
    client: TestClient,
    connection: Connection,
    email: str,
) -> tuple[int, dict[str, str]]:
    """通过真实注册和登录准备账户，不替换认证依赖。"""
    existing = connection.execute(select(User.id).where(User.email == email)).first()
    assert existing is None, "测试专用邮箱已存在，请先排查残留数据"

    payload = {
        "email": email,
        "password": "FlowPilot-project-read-test!",
    }

    registered = client.post("/auth/register", json=payload)
    assert registered.status_code == 201

    logged_in = client.post("/auth/login", json=payload)
    assert logged_in.status_code == 200

    return registered.json()["id"], {
        "Authorization": f"Bearer {logged_in.json()['access_token']}",
    }


@pytest.fixture
def project_scene(
    client: TestClient,
    db_connection: Connection,
) -> tuple[dict[str, str], dict[str, str], list[ProjectResponse]]:
    """准备甲乙两个用户和 A/B/C 三个项目，返回甲乙请求头及项目列表。"""
    names = [f"{PROJECT_PREFIX}{letter}" for letter in ("A", "B", "C")]
    existing = db_connection.execute(
        select(Project.id).where(Project.name.in_(names))
    ).first()
    assert existing is None, "测试专用项目已存在，请先排查残留数据"

    a_id, a_headers = _create_account(
        client, db_connection, "project-read-a@example.com"
    )
    _, b_headers = _create_account(client, db_connection, "project-read-b@example.com")

    created: dict[str, ProjectResponse] = {}

    # 先创建甲不可见的 B，确保分页测试能发现先分页再过滤的错误。
    for letter, headers in [
        ("B", b_headers),
        ("A", a_headers),
        ("C", b_headers),
    ]:
        response = client.post(
            "/projects",
            json={"name": f"{PROJECT_PREFIX}{letter}"},
            headers=headers,
        )
        assert response.status_code == 201
        created[letter] = ProjectResponse.model_validate(response.json())

    # 甲在 C 中为只读成员；乙通过创建接口已经成为 C 的 owner。
    db_connection.execute(
        insert(ProjectMember).values(
            project_id=created["C"].id,
            user_id=a_id,
            role="read_only",
        )
    )

    assert created["B"].id < created["A"].id < created["C"].id
    return (
        a_headers,
        b_headers,
        [
            created["A"],
            created["B"],
            created["C"],
        ],
    )


def test_each_user_sees_only_joined_projects(
    client: TestClient,
    project_scene: tuple[dict[str, str], dict[str, str], list[ProjectResponse]],
) -> None:
    """甲只能看到 A/C，乙只能看到 B/C，owner 可以读取项目详情。"""
    a_headers, b_headers, projects = project_scene
    project_a, project_b, project_c = projects

    for headers, expected in [
        (a_headers, [project_a, project_c]),
        (b_headers, [project_b, project_c]),
    ]:
        response = client.get("/projects", headers=headers)
        assert response.status_code == 200
        assert response.json() == [
            project.model_dump(mode="json") for project in expected
        ]

    detail = client.get(
        f"/projects/{project_a.id}",
        headers=a_headers,
    )
    assert detail.status_code == 200
    assert detail.json() == project_a.model_dump(mode="json")


def test_permission_filter_runs_before_pagination(
    client: TestClient,
    project_scene: tuple[dict[str, str], dict[str, str], list[ProjectResponse]],
) -> None:
    """甲不可见的 B 排在最前面，但不能占用甲的分页位置。"""
    a_headers, _, projects = project_scene
    project_a, _, project_c = projects

    cases = [
        ({"limit": 1, "offset": 0}, [project_a.id]),
        ({"limit": 1, "offset": 1}, [project_c.id]),
        ({"limit": 1, "offset": 2}, []),
        ({"offset": 999}, []),
    ]
    for params, expected_ids in cases:
        response = client.get(
            "/projects",
            params=params,
            headers=a_headers,
        )
        assert response.status_code == 200
        assert [item["id"] for item in response.json()] == expected_ids


@pytest.mark.parametrize("role", ["member", "read_only"])
def test_member_and_read_only_can_read(
    client: TestClient,
    db_connection: Connection,
    project_scene: tuple[dict[str, str], dict[str, str], list[ProjectResponse]],
    role: str,
) -> None:
    """普通成员和只读成员均可读取列表和详情。"""
    a_headers, _, projects = project_scene
    project_a, _, project_c = projects

    a_id = db_connection.execute(
        select(User.id).where(User.email == "project-read-a@example.com")
    ).scalar_one()
    db_connection.execute(
        update(ProjectMember)
        .where(
            ProjectMember.project_id == project_c.id,
            ProjectMember.user_id == a_id,
        )
        .values(role=role)
    )

    detail = client.get(
        f"/projects/{project_c.id}",
        headers=a_headers,
    )
    assert detail.status_code == 200
    assert detail.json() == project_c.model_dump(mode="json")

    listing = client.get("/projects", headers=a_headers)
    assert listing.status_code == 200
    assert [item["id"] for item in listing.json()] == [
        project_a.id,
        project_c.id,
    ]


def test_forbidden_and_missing_project_return_same_404(
    client: TestClient,
    db_connection: Connection,
    project_scene: tuple[dict[str, str], dict[str, str], list[ProjectResponse]],
) -> None:
    """拒绝访问真实存在的他人项目，不泄露存在性，也不修改业务数据。"""
    a_headers, _, projects = project_scene
    _, project_b, _ = projects

    max_id = db_connection.execute(select(func.max(Project.id))).scalar_one()
    assert max_id is not None and max_id < 2_147_483_647
    missing_id = max_id + 1

    project_statement = select(Project.id, Project.name, Project.created_at).order_by(
        Project.id
    )
    member_statement = select(
        ProjectMember.project_id,
        ProjectMember.user_id,
        ProjectMember.role,
        ProjectMember.created_at,
    ).order_by(ProjectMember.project_id, ProjectMember.user_id)

    before_projects = db_connection.execute(project_statement).all()
    before_members = db_connection.execute(member_statement).all()

    for project_id in [project_b.id, missing_id]:
        response = client.get(
            f"/projects/{project_id}",
            headers=a_headers,
        )
        assert response.status_code == 404
        assert response.json() == {"detail": "项目不存在或无权访问"}

    assert db_connection.execute(project_statement).all() == before_projects
    assert db_connection.execute(member_statement).all() == before_members


def test_user_without_membership_gets_empty_list(
    client: TestClient,
    db_connection: Connection,
    project_scene: tuple[dict[str, str], dict[str, str], list[ProjectResponse]],
) -> None:
    """即使数据库已有项目，未加入任何项目的用户仍得到空列表。"""
    _, b_headers, _ = project_scene
    visible_to_b = client.get("/projects", headers=b_headers)
    assert visible_to_b.status_code == 200
    assert visible_to_b.json() != []

    _, empty_headers = _create_account(
        client, db_connection, "project-read-empty@example.com"
    )
    response = client.get("/projects", headers=empty_headers)

    assert response.status_code == 200
    assert response.json() == []


@pytest.mark.parametrize("path", ["/projects", "/projects/1"])
def test_project_reads_require_authentication(
    client: TestClient,
    path: str,
) -> None:
    """项目列表和详情都必须先认证。"""
    response = client.get(path)
    assert response.status_code == 401


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
        {"limit": "abc"},
    ],
)
def test_invalid_project_pagination(
    client: TestClient,
    project_scene: tuple[dict[str, str], dict[str, str], list[ProjectResponse]],
    params: dict[str, int | str],
) -> None:
    """非法分页参数返回 422。"""
    a_headers, _, _ = project_scene
    response = client.get(
        "/projects",
        params=params,
        headers=a_headers,
    )
    assert response.status_code == 422


@pytest.mark.parametrize("project_id", ["0", "-1", "abc", "2147483648"])
def test_invalid_project_id(
    client: TestClient,
    project_scene: tuple[dict[str, str], dict[str, str], list[ProjectResponse]],
    project_id: str,
) -> None:
    """非法编号在查询数据库项目之前被请求校验拒绝。"""
    a_headers, _, _ = project_scene
    response = client.get(
        f"/projects/{project_id}",
        headers=a_headers,
    )
    assert response.status_code == 422
