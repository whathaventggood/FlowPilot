"""工具白名单、参数校验、绑定项目上下文与逐次授权。"""

from dataclasses import dataclass

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.protocol import ModelToolCall, ToolResult
from app.models import BuildLog, ToolCall
from app.schemas_agent import Evidence
from app.services.access import require_member, require_ticket
from app.services.knowledge import search_knowledge


class TicketArgs(BaseModel):
    """不允许模型传入项目/用户身份，只能读当前诊断工单。"""

    model_config = ConfigDict(extra="forbid")
    ticket_id: int = Field(gt=0, le=2147483647, strict=True)


class SearchArgs(BaseModel):
    """限制搜索长度与返回数量。"""

    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=200)
    limit: int = Field(default=3, ge=1, le=5, strict=True)


@dataclass(frozen=True)
class ToolSpec:
    """工具描述与参数类型，工具名只从注册表查找。"""

    description: str
    arguments_type: type[BaseModel]


REGISTRY: dict[str, ToolSpec] = {
    "get_ticket": ToolSpec("读取当前诊断工单，返回ticket证据。", TicketArgs),
    "get_build_logs": ToolSpec(
        "读取当前工单最新3条日志末尾4000字符，返回log证据。", TicketArgs
    ),
    "search_knowledge": ToolSpec("检索当前项目的知识片段，返回chunk证据。", SearchArgs),
}


def tool_definitions() -> list[dict]:
    """由同一参数模型生成JSON Schema，避免描述与执行校验漂移。"""
    return [
        {
            "type": "function",
            "function": {
                "name": name,
                "description": spec.description,
                "parameters": spec.arguments_type.model_json_schema(),
            },
        }
        for name, spec in REGISTRY.items()
    ]


class ToolExecutor:
    """短事务中检查权限、读取数据与保存轨迹，不等待外部模型。"""

    def __init__(
        self,
        session: Session,
        project_id: int,
        ticket_id: int,
        user_id: int,
        run_id: int,
    ) -> None:
        """执行范围来自已认证请求，不接受模型覆盖。"""
        self.session = session
        self.project_id = project_id
        self.ticket_id = ticket_id
        self.user_id = user_id
        self.run_id = run_id
        self.ordinal = 0

    def execute(self, call: ModelToolCall) -> ToolResult:
        """每次执行重新读成员角色，保存成功或失败的安全结果。"""
        args: BaseModel | None = None
        error = None
        spec = REGISTRY.get(call.function.name)
        if spec is None:
            error = "unknown_tool"
        else:
            try:
                args = spec.arguments_type.model_validate_json(call.function.arguments)
            except (ValueError, ValidationError):
                error = "invalid_arguments"
        with self.session.begin():
            try:
                require_member(self.session, self.project_id, self.user_id, write=True)
                if error:
                    result = ToolResult(ok=False, error_code=error)
                else:
                    result = self._read(call.function.name, args)
            except HTTPException:
                result = ToolResult(
                    ok=False, error_code="permission_or_resource_denied"
                )
            self.ordinal += 1
            self.session.add(
                ToolCall(
                    run_id=self.run_id,
                    project_id=self.project_id,
                    ordinal=self.ordinal,
                    tool_call_id=call.id,
                    name=call.function.name,
                    arguments=args.model_dump() if args else {},
                    result=result.model_dump(mode="json"),
                    status="succeeded" if result.ok else "failed",
                )
            )
            self.session.flush()
        return result

    def _read(self, name: str, args: BaseModel) -> ToolResult:
        """只分发白名单内只读函数，不eval、不访问任意URL或shell。"""
        if isinstance(args, TicketArgs):
            if args.ticket_id != self.ticket_id:
                return ToolResult(ok=False, error_code="ticket_scope_denied")
            ticket = require_ticket(self.session, self.project_id, self.ticket_id)
            if name == "get_ticket":
                return ToolResult(
                    ok=True,
                    evidence=[
                        Evidence(
                            evidence_id=f"ticket:{ticket.id}",
                            kind="ticket",
                            source_id=ticket.id,
                            content=f"标题：{ticket.title}\n描述：{ticket.description}\n状态：{ticket.status}",
                        )
                    ],
                )
            logs = self.session.scalars(
                select(BuildLog)
                .where(
                    BuildLog.project_id == self.project_id,
                    BuildLog.ticket_id == self.ticket_id,
                )
                .order_by(BuildLog.id.desc())
                .limit(3)
            ).all()
            return ToolResult(
                ok=True,
                evidence=[
                    Evidence(
                        evidence_id=f"log:{row.id}",
                        kind="log",
                        source_id=row.id,
                        content=row.content[-4000:],
                    )
                    for row in logs
                ],
            )
        if isinstance(args, SearchArgs) and name == "search_knowledge":
            return ToolResult(
                ok=True,
                evidence=[
                    hit.evidence
                    for hit in search_knowledge(
                        self.session, self.project_id, args.query, args.limit
                    )
                ],
            )
        return ToolResult(ok=False, error_code="invalid_arguments")
