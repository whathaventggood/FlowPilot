"""同步诊断发起与运行历史；模型调用位于短事务之间。"""

import asyncio
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, HTTPException, Query
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.agent.models import ModelError, get_model
from app.agent.runner import AgentOutcome, run_agent
from app.agent.tools import ToolExecutor
from app.api.tickets import CurrentUser, Database, ResourceId
from app.models import DiagnosisRun, ToolCall
from app.schemas_agent import RunRead, ToolCallRead
from app.services.access import audit, require_member, require_ticket

router = APIRouter(tags=["diagnoses"])
MAX_STEPS = 5
TIMEOUT_SECONDS = 30


@router.post(
    "/projects/{project_id}/tickets/{ticket_id}/diagnoses",
    status_code=201,
    response_model=RunRead,
)
def diagnose(
    project_id: ResourceId,
    ticket_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
) -> RunRead:
    """保存运行，执行只读Agent，再原子保存结果与审计。

    Notes:
        进程崩溃可能留下running；MVP不自动恢复、不自动重试模型。
        业务资源只读。每个工具短事务重新授权，外部模型期间不持有事务。
    """
    with session.begin():
        require_member(session, project_id, current_user.id, write=True)
        require_ticket(session, project_id, ticket_id)
        try:
            model = get_model()
        except ModelError:
            raise HTTPException(503, "模型配置不可用") from None
        run = DiagnosisRun(
            project_id=project_id,
            ticket_id=ticket_id,
            initiator_id=current_user.id,
            model_backend=model.backend,
            model_name=model.name,
            status="running",
            max_steps=MAX_STEPS,
            timeout_seconds=TIMEOUT_SECONDS,
            evidence=[],
        )
        session.add(run)
        session.flush()
        run_id = run.id
        audit(session, project_id, current_user.id, "diagnosis.started", "run", run_id)
    executor = ToolExecutor(session, project_id, ticket_id, current_user.id, run_id)
    try:
        result = asyncio.run(
            run_agent(
                model,
                ticket_id,
                executor.execute,
                max_steps=MAX_STEPS,
                timeout_seconds=TIMEOUT_SECONDS,
            )
        )
    except SQLAlchemyError:
        # 保存失败只能继续报错；不能返回成功报告掩盖数据库故障。
        session.rollback()
        result = AgentOutcome(status="failed", error_code="database_error")
    with session.begin():
        run = session.get(DiagnosisRun, run_id, with_for_update=True)
        access_error = None
        try:
            require_member(session, project_id, current_user.id, write=True)
        except HTTPException as exc:
            access_error = exc
            result = AgentOutcome(status="failed", error_code="access_revoked")
        run.status = result.status
        run.report = result.report.model_dump(mode="json") if result.report else None
        run.evidence = [e.model_dump(mode="json") for e in result.evidence]
        run.error_code = result.error_code
        run.finished_at = datetime.now(UTC)
        audit(
            session,
            project_id,
            current_user.id,
            "diagnosis.finished",
            "run",
            run_id,
            {"status": result.status},
        )
        session.flush()
        response = RunRead.model_validate(run)
    if access_error:
        raise access_error
    return response


@router.get("/projects/{project_id}/runs", response_model=list[RunRead])
def list_runs(
    project_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
    ticket_id: Annotated[int | None, Query(gt=0, le=2147483647)] = None,
) -> list[RunRead]:
    """按项目和可选工单过滤诊断历史，先过滤后分页。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        query = select(DiagnosisRun).where(DiagnosisRun.project_id == project_id)
        if ticket_id is not None:
            require_ticket(session, project_id, ticket_id)
            query = query.where(DiagnosisRun.ticket_id == ticket_id)
        rows = session.scalars(
            query.order_by(DiagnosisRun.id).limit(limit).offset(offset)
        ).all()
        response = [RunRead.model_validate(row) for row in rows]
    return response


@router.get("/projects/{project_id}/runs/{run_id}", response_model=RunRead)
def get_run(
    project_id: ResourceId,
    run_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
) -> RunRead:
    """成员查询项目内运行，不暴露其他项目存在性。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        run = session.scalar(
            select(DiagnosisRun).where(
                DiagnosisRun.project_id == project_id, DiagnosisRun.id == run_id
            )
        )
        if run is None:
            raise HTTPException(404, "诊断不存在")
        response = RunRead.model_validate(run)
    return response


@router.get(
    "/projects/{project_id}/runs/{run_id}/tool-calls", response_model=list[ToolCallRead]
)
def get_tool_calls(
    project_id: ResourceId,
    run_id: ResourceId,
    current_user: CurrentUser,
    session: Database,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[ToolCallRead]:
    """查看受相同项目权限保护的逐次工具轨迹。"""
    with session.begin():
        require_member(session, project_id, current_user.id)
        if (
            session.scalar(
                select(DiagnosisRun.id).where(
                    DiagnosisRun.id == run_id, DiagnosisRun.project_id == project_id
                )
            )
            is None
        ):
            raise HTTPException(404, "诊断不存在")
        rows = session.scalars(
            select(ToolCall)
            .where(ToolCall.project_id == project_id, ToolCall.run_id == run_id)
            .order_by(ToolCall.ordinal)
            .limit(limit)
            .offset(offset)
        ).all()
        response = [ToolCallRead.model_validate(row) for row in rows]
    return response
