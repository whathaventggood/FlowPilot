"""项目创建及基于成员关系的项目读取接口。"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from psycopg.errors import ForeignKeyViolation, UniqueViolation
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.db import get_session
from app.dependencies import get_current_user
from app.models import Project, ProjectMember, User
from app.schemas import (
    ProjectCreateRequest,
    ProjectMemberAddRequest,
    ProjectMemberResponse,
    ProjectResponse,
    UserResponse,
)
from app.services.access import audit

router = APIRouter(tags=["projects"])


@router.post("/projects", status_code=201, response_model=ProjectResponse)
def create_project(
    payload: ProjectCreateRequest,
    current_user: Annotated[UserResponse, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
) -> ProjectResponse:
    """创建项目，并在同一事务中将创建者加入为 owner。

    Args:
        payload: 已校验的项目名称。
        current_user: 服务端认证得到的用户身份快照。
        session: 当前请求使用的数据库会话。

    Returns:
        事务提交成功后的项目公开信息。

    Notes:
        任一写入、响应构造或提交失败，都不能返回创建成功。
        项目审计与业务写入共同提交或回滚。
    """
    with session.begin():
        project = Project(name=payload.name)
        session.add(project)

        # 先执行项目 INSERT，取得数据库生成的编号。
        session.flush()

        member = ProjectMember(
            project_id=project.id,
            user_id=current_user.id,
            role="owner",
        )
        session.add(member)

        session.flush()
        session.refresh(project)
        audit(
            session,
            project.id,
            current_user.id,
            "project.created",
            "project",
            project.id,
        )
        response = ProjectResponse.model_validate(project)

    return response


@router.get("/projects", response_model=list[ProjectResponse])
def list_projects(
    current_user: Annotated[UserResponse, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ProjectResponse]:
    """按编号升序分页返回当前用户加入的项目。

    Args:
        current_user: 服务端认证得到的用户身份快照。
        session: 当前请求使用的数据库会话。
        limit: 最多返回的项目数，范围为 1～100。
        offset: 在可见项目中跳过的记录数，必须非负。

    Returns:
        当前页的可见项目，没有匹配项目时返回空列表。

    Notes:
        三种成员角色均允许读取。
        权限过滤在数据库中执行，先过滤，再排序和分页。
    """
    with session.begin():
        statement = (
            select(Project)
            .join(
                ProjectMember,
                ProjectMember.project_id == Project.id,
            )
            .where(ProjectMember.user_id == current_user.id)
            .order_by(Project.id)
            .limit(limit)
            .offset(offset)
        )
        projects = session.scalars(statement).all()

        # 在读事务结束前构造响应，避免后续访问 ORM 属性触发查询。
        response = [ProjectResponse.model_validate(project) for project in projects]

    return response


@router.get("/projects/{project_id}", response_model=ProjectResponse)
def get_project(
    project_id: Annotated[int, Path(gt=0, le=2_147_483_647)],
    current_user: Annotated[UserResponse, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
) -> ProjectResponse:
    """读取当前用户加入的指定项目。

    Args:
        project_id: 正整数项目编号，不超过数据库 integer 正数上限。
        current_user: 服务端认证得到的用户身份快照。
        session: 当前请求使用的数据库会话。

    Returns:
        当前用户可见的项目公开信息。

    Raises:
        HTTPException: 项目不存在或用户不是成员时统一返回 404。

    Notes:
        查询同时限定项目编号与当前用户，不单独暴露项目存在性。
    """
    with session.begin():
        statement = (
            select(Project)
            .join(
                ProjectMember,
                ProjectMember.project_id == Project.id,
            )
            .where(
                Project.id == project_id,
                ProjectMember.user_id == current_user.id,
            )
        )
        project = session.scalar(statement)

        if project is None:
            raise HTTPException(
                status_code=404,
                detail="项目不存在或无权访问",
            )

        response = ProjectResponse.model_validate(project)

    return response


@router.post(
    "/projects/{project_id}/members",
    status_code=201,
    response_model=ProjectMemberResponse,
)
def add_project_member(
    project_id: Annotated[int, Path(gt=0, le=2_147_483_647)],
    payload: ProjectMemberAddRequest,
    current_user: Annotated[UserResponse, Depends(get_current_user)],
    session: Annotated[Session, Depends(get_session)],
) -> ProjectMemberResponse:
    """由项目 owner 添加已有用户为普通或只读成员。

    Args:
        project_id: 项目编号。
        payload: 目标用户编号及允许授予的角色。
        current_user: 服务端认证得到的执行者身份。
        session: 当前请求使用的数据库会话。

    Returns:
        提交成功后的项目成员关系。

    Raises:
        HTTPException: 无项目可见性或项目不存在时返回 404；
            非 owner 返回 403；目标用户不存在返回 404；
            重复成员关系返回 409。
        IntegrityError: 其他数据库完整性错误继续抛出。

    Notes:
        权限检查与成员写入位于同一业务事务。
        锁定执行者的成员行，防止检查角色后该行被并发修改或删除。
        审计与成员写入处于同一事务。
    """
    try:
        with session.begin():
            statement = (
                select(ProjectMember)
                .where(
                    ProjectMember.project_id == project_id,
                    ProjectMember.user_id == current_user.id,
                )
                .with_for_update()
            )
            actor_membership = session.scalar(statement)

            # 外键保证成员关系对应的项目存在；无关系时不暴露项目存在性。
            if actor_membership is None:
                raise HTTPException(
                    status_code=404,
                    detail="项目不存在或无权访问",
                )

            if actor_membership.role != "owner":
                raise HTTPException(
                    status_code=403,
                    detail="只有项目 owner 可以添加成员",
                )

            # 先检查执行者权限，再检查目标用户，避免向非成员暴露用户信息。
            target_user = session.get(User, payload.user_id)
            if target_user is None:
                raise HTTPException(
                    status_code=404,
                    detail="目标用户不存在",
                )

            member = ProjectMember(
                project_id=project_id,
                user_id=payload.user_id,
                role=payload.role,
            )
            session.add(member)
            session.flush()
            session.refresh(member)
            audit(
                session,
                project_id,
                current_user.id,
                "member.added",
                "user",
                member.user_id,
                {"role": member.role},
            )
            response = ProjectMemberResponse.model_validate(member)

    except IntegrityError as exc:
        original_error = exc.orig

        if (
            isinstance(original_error, UniqueViolation)
            and original_error.diag.constraint_name == "project_members_pkey"
        ):
            raise HTTPException(
                status_code=409,
                detail="该用户已是项目成员",
            ) from None

        # 兼顾目标用户在查询后、成员插入前被其他事务删除的情况。
        if (
            isinstance(original_error, ForeignKeyViolation)
            and original_error.diag.constraint_name == "fk_project_members_user"
        ):
            raise HTTPException(
                status_code=404,
                detail="目标用户不存在",
            ) from None

        raise

    return response
