"""项目内工单接口，认证、对象权限和状态检查均在服务端完成。"""

from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import get_session
from app.dependencies import get_current_user
from app.models import Ticket
from app.schemas import (
    TicketCreateRequest,
    TicketResponse,
    TicketStatusUpdateRequest,
    UserResponse,
)
from app.services.access import audit, require_member, require_ticket

router = APIRouter(prefix="/projects/{project_id}/tickets", tags=["tickets"])
ResourceId = Annotated[int, Path(gt=0, le=2_147_483_647)]
CurrentUser = Annotated[UserResponse, Depends(get_current_user)]
Database = Annotated[Session, Depends(get_session)]
ALLOWED_STATUS_TRANSITIONS: dict[str, set[str]] = {
    "open": {"in_progress"},
    "in_progress": {"resolved"},
    "resolved": {"in_progress", "closed"},
    "closed": set(),
}


@router.post("", status_code=201, response_model=TicketResponse)
def create_ticket(
    project_id: ResourceId,
    payload: TicketCreateRequest,
    current_user: CurrentUser,
    session: Database,
) -> TicketResponse:
    """在已授权项目创建工单，归属与创建者仅由服务端指定。"""
    with session.begin():
        require_member(session, project_id, current_user.id, write=True)
        ticket = Ticket(
            project_id=project_id,
            creator_id=current_user.id,
            title=payload.title,
            description=payload.description,
        )
        session.add(ticket)
        session.flush()
        session.refresh(ticket)
        audit(
            session, project_id, current_user.id, "ticket.created", "ticket", ticket.id
        )
        response = TicketResponse.model_validate(ticket)
    return response


@router.get("", response_model=list[TicketResponse])
def list_tickets(
    project_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    keyword: Annotated[str, Query(max_length=100)] = "",
    description_keyword: Annotated[str, Query(max_length=100)] = "",
    status: Annotated[
        Literal["open", "in_progress", "resolved", "closed"] | None, Query()
    ] = None,
) -> list[TicketResponse]:
    """先限定项目与过滤条件，再进行稳定排序和分页。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        statement = select(Ticket).where(Ticket.project_id == project_id)
        if keyword:
            statement = statement.where(Ticket.title.contains(keyword, autoescape=True))
        if description_keyword:
            statement = statement.where(
                Ticket.description.contains(description_keyword, autoescape=True)
            )
        if status is not None:
            statement = statement.where(Ticket.status == status)
        tickets = session.scalars(
            statement.order_by(Ticket.id).limit(limit).offset(offset)
        ).all()
        response = [TicketResponse.model_validate(ticket) for ticket in tickets]
    return response


@router.get("/{ticket_id}", response_model=TicketResponse)
def get_ticket(
    project_id: ResourceId,
    ticket_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
) -> TicketResponse:
    """成员可读取本项目工单；项目与工单错配统一返回404。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        response = TicketResponse.model_validate(
            require_ticket(session, project_id, ticket_id)
        )
    return response


@router.patch("/{ticket_id}/status", response_model=TicketResponse)
def update_ticket_status(
    project_id: ResourceId,
    ticket_id: ResourceId,
    payload: TicketStatusUpdateRequest,
    current_user: CurrentUser,
    session: Database,
) -> TicketResponse:
    """锁定成员与工单，在同一事务检查权限、旧状态并完成更新。"""
    with session.begin():
        require_member(session, project_id, current_user.id, write=True)
        ticket = require_ticket(session, project_id, ticket_id, lock=True)
        if payload.status not in ALLOWED_STATUS_TRANSITIONS[ticket.status]:
            raise HTTPException(
                409, f"不允许从 {ticket.status} 变更为 {payload.status}"
            )
        previous_status = ticket.status
        ticket.status = payload.status
        ticket.updated_at = func.now()
        session.flush()
        session.refresh(ticket)
        audit(
            session,
            project_id,
            current_user.id,
            "ticket.status_changed",
            "ticket",
            ticket.id,
            {"from": previous_status, "to": payload.status},
        )
        response = TicketResponse.model_validate(ticket)
    return response
