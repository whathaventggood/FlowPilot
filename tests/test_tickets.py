"""正式工单创建、详情、筛选和分页的集成测试。"""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, select

from app.models import Ticket
from app.schemas import TicketResponse


def test_create_ticket_and_read_back(
    client: TestClient,
    ticket_project_id: int,
    db_connection: Connection,
) -> None:
    """创建后通过详情接口和数据库查询核对保存结果。"""
    response = client.post(
        f"/projects/{ticket_project_id}/tickets",
        json={"title": "自动化创建验收"},
    )
    assert response.status_code == 201, response.text

    ticket = TicketResponse.model_validate(response.json())
    assert ticket.id > 0
    assert ticket.title == "自动化创建验收"
    assert ticket.description == ""
    assert ticket.status == "open"
    assert ticket.created_at == ticket.updated_at

    detail = client.get(f"/projects/{ticket_project_id}/tickets/{ticket.id}")
    assert detail.status_code == 200, detail.text
    assert detail.json() == response.json()

    # 直接查询数据库，避免只检查接口回显。
    row = db_connection.execute(
        select(Ticket.title, Ticket.status).where(Ticket.id == ticket.id)
    ).one()
    assert tuple(row) == ("自动化创建验收", "open")


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param({}, id="missing-title"),
        pytest.param({"title": ""}, id="empty-title"),
        pytest.param({"title": " \t\n"}, id="blank-title"),
        pytest.param({"title": "字" * 101}, id="long-title"),
        pytest.param(
            {"title": "描述超长", "description": "字" * 2001},
            id="long-description",
        ),
        pytest.param(
            {"title": "禁止指定状态", "status": "closed"},
            id="extra-status",
        ),
    ],
)
def test_invalid_create_does_not_insert(
    client: TestClient,
    ticket_project_id: int,
    db_connection: Connection,
    payload: dict[str, str],
) -> None:
    """非法创建请求返回 422，并且没有新增数据库记录。"""
    response = client.post(f"/projects/{ticket_project_id}/tickets", json=payload)
    assert response.status_code == 422, response.text

    count = db_connection.scalar(select(func.count()).select_from(Ticket))
    assert count == 0


@pytest.mark.parametrize(
    ("ticket_id", "expected_status"),
    [
        ("0", 422),
        ("abc", 422),
        ("2147483647", 404),
    ],
)
def test_invalid_or_missing_detail(
    client: TestClient,
    ticket_project_id: int,
    ticket_id: str,
    expected_status: int,
) -> None:
    """区分非法 ID 与合法但不存在的 ID。"""
    response = client.get(f"/projects/{ticket_project_id}/tickets/{ticket_id}")
    assert response.status_code == expected_status, response.text

    if expected_status == 404:
        assert response.json() == {"detail": "工单不存在"}


def test_empty_list_returns_success(client: TestClient, ticket_project_id: int) -> None:
    """没有工单时，列表接口返回 200 和空列表。"""
    response = client.get(f"/projects/{ticket_project_id}/tickets")
    assert response.status_code == 200, response.text
    assert response.json() == []


def test_list_filters_and_pagination(
    client: TestClient, ticket_project_id: int
) -> None:
    """验证标题筛选、状态筛选、字面匹配和筛选后分页。"""
    created_ids: list[int] = []

    samples = [
        ("普通工单", "描述包含分页，但标题没有"),
        ("分页工单A", ""),
        ("分页工单B", ""),
    ]

    for title, description in samples:
        response = client.post(
            f"/projects/{ticket_project_id}/tickets",
            json={"title": title, "description": description},
        )
        assert response.status_code == 201, response.text

        ticket = TicketResponse.model_validate(response.json())
        created_ids.append(ticket.id)

    cases: list[tuple[dict[str, str | int], list[int]]] = [
        (
            {"limit": 1, "offset": 0},
            [created_ids[0]],
        ),
        (
            {
                "keyword": "分页",
                "status": "open",
                "limit": 1,
                "offset": 0,
            },
            [created_ids[1]],
        ),
        (
            {
                "keyword": "分页",
                "status": "open",
                "limit": 1,
                "offset": 1,
            },
            [created_ids[2]],
        ),
        ({"keyword": "分页", "offset": 2}, []),
        ({"status": "open"}, created_ids),
        ({"status": "closed"}, []),
        ({"keyword": "不存在的标题XYZ"}, []),
        ({"keyword": "%"}, []),
        ({"keyword": "_"}, []),
        ({"offset": 999999}, []),
    ]

    for params, expected_ids in cases:
        response = client.get(f"/projects/{ticket_project_id}/tickets", params=params)
        assert response.status_code == 200, response.text

        tickets = [TicketResponse.model_validate(item) for item in response.json()]
        assert [ticket.id for ticket in tickets] == expected_ids, params


@pytest.mark.parametrize(
    "params",
    [
        pytest.param({"limit": 0}, id="zero-limit"),
        pytest.param({"limit": 101}, id="large-limit"),
        pytest.param({"offset": -1}, id="negative-offset"),
        pytest.param({"status": "unknown"}, id="invalid-status"),
        pytest.param({"keyword": "字" * 101}, id="long-keyword"),
    ],
)
def test_invalid_list_parameters(
    client: TestClient,
    ticket_project_id: int,
    params: dict[str, str | int],
) -> None:
    """非法列表参数应被请求校验拒绝。"""
    response = client.get(f"/projects/{ticket_project_id}/tickets", params=params)
    assert response.status_code == 422, response.text
