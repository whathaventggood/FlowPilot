"""正式工单状态迁移及非法请求的集成测试。"""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, insert, select

from app.models import ProjectMember, Ticket
from app.schemas import TicketResponse

INITIAL_TIME = datetime(2020, 1, 1, tzinfo=UTC)


def _insert_ticket(connection: Connection, status: str, ticket_project_id: int) -> int:
    """准备指定状态的工单，固定旧时间以检查更新时间是否改变。"""
    statement = (
        insert(Ticket)
        .values(
            project_id=ticket_project_id,
            creator_id=select(ProjectMember.user_id)
            .where(ProjectMember.project_id == ticket_project_id)
            .scalar_subquery(),
            title="状态迁移测试",
            description="由测试准备的初始数据",
            status=status,
            created_at=INITIAL_TIME,
            updated_at=INITIAL_TIME,
        )
        .returning(Ticket.id)
    )
    return connection.execute(statement).scalar_one()


def _read_ticket(
    client: TestClient, ticket_project_id: int, ticket_id: int
) -> TicketResponse:
    """通过详情接口取得工单快照。"""
    response = client.get(f"/projects/{ticket_project_id}/tickets/{ticket_id}")
    assert response.status_code == 200, response.text
    return TicketResponse.model_validate(response.json())


@pytest.mark.parametrize(
    ("source", "target", "expected_status"),
    [
        ("open", "open", 409),
        ("open", "in_progress", 200),
        ("open", "resolved", 409),
        ("open", "closed", 409),
        ("in_progress", "open", 409),
        ("in_progress", "in_progress", 409),
        ("in_progress", "resolved", 200),
        ("in_progress", "closed", 409),
        ("resolved", "open", 409),
        ("resolved", "in_progress", 200),
        ("resolved", "resolved", 409),
        ("resolved", "closed", 200),
        ("closed", "open", 409),
        ("closed", "in_progress", 409),
        ("closed", "resolved", 409),
        ("closed", "closed", 409),
    ],
)
def test_status_transition_matrix(
    client: TestClient,
    ticket_project_id: int,
    db_connection: Connection,
    source: str,
    target: str,
    expected_status: int,
) -> None:
    """覆盖全部状态组合，核对成功结果及失败后的数据不变性。"""
    ticket_id = _insert_ticket(db_connection, source, ticket_project_id)
    before = _read_ticket(client, ticket_project_id, ticket_id)

    response = client.patch(
        f"/projects/{ticket_project_id}/tickets/{ticket_id}/status",
        json={"status": target},
    )
    assert response.status_code == expected_status, response.text

    # 重新发请求读取，避免只相信 PATCH 返回的数据。
    after = _read_ticket(client, ticket_project_id, ticket_id)

    if expected_status == 200:
        returned = TicketResponse.model_validate(response.json())
        assert returned == after
        assert after.status == target
        assert after.updated_at > before.updated_at

        # 修改状态不得顺带改变内容、ID 或创建时间。
        assert after.model_dump(exclude={"status", "updated_at"}) == before.model_dump(
            exclude={"status", "updated_at"}
        )
    else:
        assert response.json() == {"detail": f"不允许从 {source} 变更为 {target}"}
        # 完整比较，包含 status、updated_at 和其他字段。
        assert after == before


@pytest.mark.parametrize(
    ("path_id", "payload", "expected_status"),
    [
        pytest.param(
            "existing",
            {"status": "unknown"},
            422,
            id="invalid-status",
        ),
        pytest.param(
            "existing",
            {},
            422,
            id="missing-status",
        ),
        pytest.param(
            "existing",
            {"status": "in_progress", "title": "不能顺带修改标题"},
            422,
            id="extra-field",
        ),
        pytest.param(
            "2147483647",
            {"status": "in_progress"},
            404,
            id="missing-ticket",
        ),
        pytest.param(
            "0",
            {"status": "in_progress"},
            422,
            id="zero-id",
        ),
        pytest.param(
            "abc",
            {"status": "in_progress"},
            422,
            id="non-integer-id",
        ),
    ],
)
def test_invalid_status_request_preserves_ticket(
    client: TestClient,
    ticket_project_id: int,
    db_connection: Connection,
    path_id: str,
    payload: dict[str, str],
    expected_status: int,
) -> None:
    """非法请求不能修改已经存在的工单。"""
    ticket_id = _insert_ticket(db_connection, "open", ticket_project_id)
    before = _read_ticket(client, ticket_project_id, ticket_id)

    requested_id = str(ticket_id) if path_id == "existing" else path_id
    response = client.patch(
        f"/projects/{ticket_project_id}/tickets/{requested_id}/status",
        json=payload,
    )
    assert response.status_code == expected_status, response.text

    after = _read_ticket(client, ticket_project_id, ticket_id)
    assert after == before
