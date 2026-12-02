"""项目管理、日志、知识库与审计接口。"""

from hashlib import sha256
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query, Response
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.api.tickets import CurrentUser, Database, ResourceId
from app.models import (
    AuditEvent,
    BuildLog,
    Document,
    DocumentChunk,
    Project,
    ProjectMember,
)
from app.schemas import (
    ProjectCreateRequest,
    ProjectMemberAddRequest,
    ProjectMemberResponse,
    ProjectResponse,
)
from app.schemas_agent import (
    AuditRead,
    DocumentCreate,
    DocumentDetail,
    DocumentRead,
    LogCreate,
    LogRead,
    SearchHit,
)
from app.services.access import audit, require_member, require_ticket
from app.services.knowledge import search_knowledge, split_document

router = APIRouter(tags=["resources"])


@router.patch("/projects/{project_id}", response_model=ProjectResponse)
def rename_project(
    project_id: ResourceId,
    payload: ProjectCreateRequest,
    current_user: CurrentUser,
    session: Database,
) -> ProjectResponse:
    """仅owner可修改项目名称，并记录同事务审计。"""
    with session.begin():
        require_member(session, project_id, current_user.id, owner=True)
        project = session.get(Project, project_id)
        project.name = payload.name
        session.flush()
        audit(
            session,
            project_id,
            current_user.id,
            "project.renamed",
            "project",
            project_id,
        )
        response = ProjectResponse.model_validate(project)
    return response


@router.get(
    "/projects/{project_id}/members", response_model=list[ProjectMemberResponse]
)
def list_members(
    project_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ProjectMemberResponse]:
    """成员可分页查看本项目成员关系。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        rows = session.scalars(
            select(ProjectMember)
            .where(ProjectMember.project_id == project_id)
            .order_by(ProjectMember.user_id)
            .limit(limit)
            .offset(offset)
        ).all()
        response = [ProjectMemberResponse.model_validate(row) for row in rows]
    return response


@router.patch(
    "/projects/{project_id}/members/{user_id}", response_model=ProjectMemberResponse
)
def change_role(
    project_id: ResourceId,
    user_id: ResourceId,
    payload: ProjectMemberAddRequest,
    current_user: CurrentUser,
    session: Database,
) -> ProjectMemberResponse:
    """owner修改普通成员角色；不允许修改或授予owner。"""
    if user_id != payload.user_id:
        raise HTTPException(422, "路径与正文用户不一致")
    with session.begin():
        require_member(session, project_id, current_user.id, owner=True)
        member = session.get(ProjectMember, (project_id, user_id), with_for_update=True)
        if member is None:
            raise HTTPException(404, "成员不存在")
        if member.role == "owner":
            raise HTTPException(409, "不能修改owner角色")
        old = member.role
        member.role = payload.role
        session.flush()
        audit(
            session,
            project_id,
            current_user.id,
            "member.role_changed",
            "user",
            user_id,
            {"from": old, "to": member.role},
        )
        response = ProjectMemberResponse.model_validate(member)
    return response


@router.delete("/projects/{project_id}/members/{user_id}", status_code=204)
def remove_member(
    project_id: ResourceId,
    user_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
) -> Response:
    """owner移除普通成员；owner关系不可删除，避免无管理员项目。"""
    with session.begin():
        require_member(session, project_id, current_user.id, owner=True)
        member = session.get(ProjectMember, (project_id, user_id), with_for_update=True)
        if member is None:
            raise HTTPException(404, "成员不存在")
        if member.role == "owner":
            raise HTTPException(409, "不能移除owner")
        session.delete(member)
        audit(session, project_id, current_user.id, "member.removed", "user", user_id)
    return Response(status_code=204)


@router.post(
    "/projects/{project_id}/tickets/{ticket_id}/logs",
    status_code=201,
    response_model=LogRead,
)
def add_log(
    project_id: ResourceId,
    ticket_id: ResourceId,
    payload: LogCreate,
    current_user: CurrentUser,
    session: Database,
) -> LogRead:
    """添加不可变日志，复合外键同时保证工单与项目归属。"""
    with session.begin():
        require_member(session, project_id, current_user.id, write=True)
        require_ticket(session, project_id, ticket_id)
        row = BuildLog(
            project_id=project_id, ticket_id=ticket_id, content=payload.content
        )
        session.add(row)
        session.flush()
        audit(session, project_id, current_user.id, "log.created", "log", row.id)
        response = LogRead.model_validate(row)
    return response


@router.get(
    "/projects/{project_id}/tickets/{ticket_id}/logs", response_model=list[LogRead]
)
def list_logs(
    project_id: ResourceId,
    ticket_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[LogRead]:
    """分页读取本项目指定工单的日志。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        require_ticket(session, project_id, ticket_id)
        rows = session.scalars(
            select(BuildLog)
            .where(BuildLog.project_id == project_id, BuildLog.ticket_id == ticket_id)
            .order_by(BuildLog.id)
            .limit(limit)
            .offset(offset)
        ).all()
        response = [LogRead.model_validate(row) for row in rows]
    return response


@router.post(
    "/projects/{project_id}/documents", status_code=201, response_model=DocumentRead
)
def import_document(
    project_id: ResourceId,
    payload: DocumentCreate,
    current_user: CurrentUser,
    session: Database,
) -> DocumentRead:
    """在一个事务内导入文档版本、分块和审计；重复版本返回409。"""
    try:
        with session.begin():
            require_member(session, project_id, current_user.id, write=True)
            row = Document(
                project_id=project_id,
                **payload.model_dump(),
                checksum=sha256(payload.content.encode()).hexdigest(),
            )
            session.add(row)
            session.flush()
            for ordinal, (start, end, content) in enumerate(
                split_document(payload.content)
            ):
                session.add(
                    DocumentChunk(
                        project_id=project_id,
                        document_id=row.id,
                        ordinal=ordinal,
                        start_offset=start,
                        end_offset=end,
                        content=content,
                    )
                )
            session.flush()
            audit(
                session,
                project_id,
                current_user.id,
                "document.imported",
                "document",
                row.id,
                {"version": row.version},
            )
            response = DocumentRead.model_validate(row)
    except IntegrityError as exc:
        if (
            getattr(exc.orig, "sqlstate", None) == "23505"
            and exc.orig.diag.constraint_name == "uq_document_version"
        ):
            raise HTTPException(409, "文档版本已存在，请使用新版本") from None
        raise
    return response


@router.get("/projects/{project_id}/documents", response_model=list[DocumentRead])
def list_documents(
    project_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[DocumentRead]:
    """按项目分页读取文档版本元数据。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        rows = session.scalars(
            select(Document)
            .where(Document.project_id == project_id)
            .order_by(Document.id)
            .limit(limit)
            .offset(offset)
        ).all()
        response = [DocumentRead.model_validate(row) for row in rows]
    return response


@router.get(
    "/projects/{project_id}/documents/{document_id}", response_model=DocumentDetail
)
def get_document(
    project_id: ResourceId,
    document_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
) -> DocumentDetail:
    """读取指定版本原文，拒绝项目编号错配。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        row = session.scalar(
            select(Document).where(
                Document.project_id == project_id, Document.id == document_id
            )
        )
        if row is None:
            raise HTTPException(404, "文档不存在")
        response = DocumentDetail.model_validate(row)
    return response


@router.get("/projects/{project_id}/knowledge/search", response_model=list[SearchHit])
def search_documents(
    project_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
    query: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=5)] = 3,
) -> list[SearchHit]:
    """返回项目内匹配片段与可核对的版本、位置。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        response = search_knowledge(session, project_id, query, limit)
    return response


@router.get("/projects/{project_id}/audit-events", response_model=list[AuditRead])
def list_audit(
    project_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[AuditRead]:
    """owner可分页检查项目写入记录；不返回密码或日志正文。"""
    with session.begin():
        require_member(session, project_id, current_user.id, owner=True)
        rows = session.scalars(
            select(AuditEvent)
            .where(AuditEvent.project_id == project_id)
            .order_by(AuditEvent.id)
            .limit(limit)
            .offset(offset)
        ).all()
        response = [AuditRead.model_validate(row) for row in rows]
    return response
