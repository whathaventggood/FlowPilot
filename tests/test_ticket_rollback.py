"""验证写入已执行后，提交前发生异常时能够回滚。"""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, insert, select

from app.models import ProjectMember, Ticket
from app.schemas import TicketResponse


def test_create_rolls_back_on_response_failure(
    client: TestClient,
    ticket_project_id: int,
    db_connection: Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """INSERT 执行后构造响应失败，应撤销新记录。"""

    def fail_response(
        cls: type[TicketResponse],
        value: object,
    ) -> TicketResponse:
        """确认 INSERT 已执行，然后主动制造异常。"""
        assert cls is TicketResponse
        assert isinstance(value, Ticket)
        assert value.id > 0

        stored_id = db_connection.scalar(select(Ticket.id).where(Ticket.id == value.id))
        assert stored_id == value.id

        raise RuntimeError("模拟响应构造失败")

    with monkeypatch.context() as patcher:
        patcher.setattr(
            TicketResponse,
            "model_validate",
            classmethod(fail_response),
        )

        with pytest.raises(RuntimeError, match="模拟响应构造失败"):
            client.post(
                f"/projects/{ticket_project_id}/tickets",
                json={"title": "创建回滚测试"},
            )

    # 此时测试 fixture 尚未结束，检查的是业务事务自身的回滚。
    count = db_connection.scalar(select(func.count()).select_from(Ticket))
    assert count == 0


def test_update_rolls_back_on_response_failure(
    client: TestClient,
    ticket_project_id: int,
    db_connection: Connection,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """UPDATE 执行后构造响应失败，应恢复状态及更新时间。"""
    initial_time = datetime(2020, 1, 1, tzinfo=UTC)

    ticket_id = db_connection.execute(
        insert(Ticket)
        .values(
            project_id=ticket_project_id,
            creator_id=select(ProjectMember.user_id)
            .where(ProjectMember.project_id == ticket_project_id)
            .scalar_subquery(),
            title="状态更新回滚测试",
            status="open",
            created_at=initial_time,
            updated_at=initial_time,
        )
        .returning(Ticket.id)
    ).scalar_one()

    before = client.get(f"/projects/{ticket_project_id}/tickets/{ticket_id}")
    assert before.status_code == 200, before.text

    def fail_response(
        cls: type[TicketResponse],
        value: object,
    ) -> TicketResponse:
        """确认数据库中的状态和时间已改变，再主动失败。"""
        assert cls is TicketResponse
        assert isinstance(value, Ticket)
        assert value.id == ticket_id

        stored_status, stored_updated_at = db_connection.execute(
            select(Ticket.status, Ticket.updated_at).where(Ticket.id == ticket_id)
        ).one()

        assert stored_status == "in_progress"
        assert stored_updated_at > initial_time

        raise RuntimeError("模拟响应构造失败")

    with monkeypatch.context() as patcher:
        patcher.setattr(
            TicketResponse,
            "model_validate",
            classmethod(fail_response),
        )

        with pytest.raises(RuntimeError, match="模拟响应构造失败"):
            client.patch(
                f"/projects/{ticket_project_id}/tickets/{ticket_id}/status",
                json={"status": "in_progress"},
            )

    # 临时替换已恢复，通过新的请求检查回滚后的完整记录。
    after = client.get(f"/projects/{ticket_project_id}/tickets/{ticket_id}")
    assert after.status_code == 200, after.text
    assert after.json() == before.json()
