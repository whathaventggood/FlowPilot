"""集中执行项目对象权限，调用方负责业务事务。"""

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import AuditEvent, ProjectMember, Ticket


def require_member(
    session: Session,
    project_id: int,
    user_id: int,
    *,
    write: bool = False,
    owner: bool = False,
    lock: bool = False,
) -> ProjectMember:
    """检查目标项目的成员关系，写入时将角色锁定到事务结束。"""
    statement = select(ProjectMember).where(
        ProjectMember.project_id == project_id, ProjectMember.user_id == user_id
    )
    if lock or write or owner:
        statement = statement.with_for_update()
    member = session.scalar(statement)
    if member is None:
        raise HTTPException(404, "项目不存在或无权访问")
    if (write and member.role == "read_only") or (owner and member.role != "owner"):
        raise HTTPException(403, "项目角色不允许此操作")
    return member


def require_ticket(
    session: Session, project_id: int, ticket_id: int, *, lock: bool = False
) -> Ticket:
    """只在已授权项目内读取工单，拒绝项目与工单编号错配。"""
    statement = select(Ticket).where(
        Ticket.project_id == project_id, Ticket.id == ticket_id
    )
    if lock:
        statement = statement.with_for_update()
    ticket = session.scalar(statement)
    if ticket is None:
        raise HTTPException(404, "工单不存在")
    return ticket


def audit(
    session: Session,
    project_id: int,
    actor_id: int,
    event_type: str,
    resource_type: str,
    resource_id: int,
    details: dict[str, str | int] | None = None,
) -> None:
    """加入当前事务，调用方 flush/commit 失败时与业务写入共同回滚。"""
    session.add(
        AuditEvent(
            project_id=project_id,
            actor_id=actor_id,
            event_type=event_type,
            resource_type=resource_type,
            resource_id=resource_id,
            details=details or {},
        )
    )
    session.flush()
