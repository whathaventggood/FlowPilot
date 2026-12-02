"""用真实身份和跨项目反例检查工单访问边界。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, insert, select

from app.models import Project, ProjectMember, Ticket, User
from app.tokens import create_access_token


@pytest.mark.parametrize(
    "role,expected",
    [("owner", 201), ("member", 201), ("read_only", 403), ("outsider", 404)],
)
def test_create_requires_target_project_role(
    client: TestClient,
    db_connection: Connection,
    ticket_project_id: int,
    role: str,
    expected: int,
) -> None:
    """其他项目owner不能借其身份在目标项目越权写入。"""
    other = db_connection.execute(
        insert(Project).values(name="另一个项目").returning(Project.id)
    ).scalar_one()
    user = db_connection.execute(
        insert(User)
        .values(email="other-ticket-role@example.com", password_hash="unused")
        .returning(User.id)
    ).scalar_one()
    db_connection.execute(
        insert(ProjectMember).values(project_id=other, user_id=user, role="owner")
    )
    if role != "outsider":
        db_connection.execute(
            insert(ProjectMember).values(
                project_id=ticket_project_id, user_id=user, role=role
            )
        )
    response = client.post(
        f"/projects/{ticket_project_id}/tickets",
        headers={"Authorization": "Bearer " + create_access_token(user)},
        json={"title": "跨项目创建"},
    )
    assert response.status_code == expected
    count = db_connection.scalar(select(func.count()).select_from(Ticket))
    assert count == (1 if expected == 201 else 0)
    if expected == 201:
        assert response.json()["project_id"] == ticket_project_id
        assert response.json()["creator_id"] == user


@pytest.mark.parametrize(
    "role,expected", [("member", 200), ("read_only", 403), ("outsider", 404)]
)
def test_read_and_update_role_matrix(
    client: TestClient,
    db_connection: Connection,
    ticket_project_id: int,
    role: str,
    expected: int,
) -> None:
    """只读成员可查询而不能改状态，失败不得污染数据库。"""
    base = f"/projects/{ticket_project_id}/tickets"
    ticket = client.post(base, json={"title": "权限状态矩阵"}).json()
    uid = db_connection.execute(
        insert(User)
        .values(email="read-role@example.com", password_hash="unused")
        .returning(User.id)
    ).scalar_one()
    if role != "outsider":
        db_connection.execute(
            insert(ProjectMember).values(
                project_id=ticket_project_id, user_id=uid, role=role
            )
        )
    headers = {"Authorization": "Bearer " + create_access_token(uid)}
    assert client.get(base + f"/{ticket['id']}", headers=headers).status_code == (
        404 if role == "outsider" else 200
    )
    before = db_connection.execute(
        select(Ticket.status, Ticket.updated_at).where(Ticket.id == ticket["id"])
    ).one()
    response = client.patch(
        base + f"/{ticket['id']}/status",
        headers=headers,
        json={"status": "in_progress"},
    )
    assert response.status_code == expected
    after = db_connection.execute(
        select(Ticket.status, Ticket.updated_at).where(Ticket.id == ticket["id"])
    ).one()
    if expected != 200:
        assert after == before


def test_cross_project_ids_and_pagination(
    client: TestClient, db_connection: Connection, ticket_project_id: int
) -> None:
    """同时加入两项目，也不能将项目A工单套在项目B路径读取或更新。"""
    uid = db_connection.scalar(
        select(ProjectMember.user_id).where(
            ProjectMember.project_id == ticket_project_id
        )
    )
    other = db_connection.execute(
        insert(Project).values(name="可见的第二项目").returning(Project.id)
    ).scalar_one()
    db_connection.execute(
        insert(ProjectMember).values(project_id=other, user_id=uid, role="owner")
    )
    hidden = client.post(
        f"/projects/{other}/tickets",
        json={"title": "更早的同词工单", "description": "needle"},
    ).json()
    root = f"/projects/{ticket_project_id}/tickets"
    first = client.post(
        root, json={"title": "同词工单1", "description": "needle"}
    ).json()
    client.post(root, json={"title": "同词工单2", "description": "different"})
    assert (
        client.get(root, params={"keyword": "同词", "limit": 1}).json()[0]["id"]
        == first["id"]
    )
    assert [
        x["id"]
        for x in client.get(root, params={"description_keyword": "needle"}).json()
    ] == [first["id"]]
    assert client.get(root + f"/{hidden['id']}").status_code == 404
    assert (
        client.patch(
            root + f"/{hidden['id']}/status", json={"status": "in_progress"}
        ).status_code
        == 404
    )
    assert (
        db_connection.scalar(select(Ticket.status).where(Ticket.id == hidden["id"]))
        == "open"
    )


@pytest.mark.parametrize(
    "path",
    [
        "/tickets",
        "/tickets/1",
        "/tickets/validate",
        "/practice/tickets",
        "/practice/tickets/1",
    ],
)
def test_legacy_routes_are_not_mounted(client: TestClient, path: str) -> None:
    """历史路由对有/无凭据的请求均不再提供读写能力。"""
    assert client.get(path).status_code == 404
    assert client.post(path, json={"title": "禁止旧写入口"}).status_code == 404


def test_anonymous_and_forged_identity(
    client: TestClient, db_connection: Connection, ticket_project_id: int
) -> None:
    """拒绝无身份请求和客户端伪造的创建者。"""
    root = f"/projects/{ticket_project_id}/tickets"
    token = client.headers.pop("Authorization")
    assert client.post(root, json={"title": "匿名"}).status_code == 401
    assert client.get(root).status_code == 401
    client.headers["Authorization"] = token
    assert (
        client.post(root, json={"title": "伪造", "creator_id": 999}).status_code == 422
    )
    assert db_connection.scalar(select(func.count()).select_from(Ticket)) == 0


def test_legacy_unowned_rows_remain_hidden(
    client: TestClient, db_connection: Connection, ticket_project_id: int
) -> None:
    """不为历史工单编造创建者，项目接口不能返回无归属记录。"""
    tid = db_connection.execute(
        insert(Ticket).values(title="历史无归属").returning(Ticket.id)
    ).scalar_one()
    root = f"/projects/{ticket_project_id}/tickets"
    assert client.get(root).json() == []
    assert client.get(root + f"/{tid}").status_code == 404
