"""真实PostgreSQL上的MVP闭环、授权、审计与失败反例。"""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Connection, func, insert, select, update
from sqlalchemy.exc import IntegrityError

from app.agent.models import MockModel, ModelError
from app.agent.protocol import FunctionCall, ModelToolCall, ModelTurn
from app.models import (
    AuditEvent,
    BuildLog,
    DiagnosisRun,
    DocumentChunk,
    Project,
    ProjectMember,
    ToolCall,
    User,
)
from app.tokens import create_access_token


@pytest.fixture(autouse=True)
def mock_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    """测试始终使用合成模型，绝不读取真实模型配置发起费用。"""
    monkeypatch.setenv("FLOWPILOT_LLM_BACKEND", "mock")


@pytest.fixture
def case(client: TestClient, ticket_project_id: int) -> dict[str, int | str]:
    """通过API准备可复现的依赖构建故障。"""
    root = f"/projects/{ticket_project_id}"
    r = client.post(
        root + "/tickets",
        json={"title": "CI依赖构建失败", "description": "安装requests后启动失败"},
    )
    assert r.status_code == 201, r.text
    tid = r.json()["id"]
    r = client.post(
        root + f"/tickets/{tid}/logs",
        json={
            "content": "Traceback: ModuleNotFoundError: No module named 'requests'\nCI failed"
        },
    )
    assert r.status_code == 201, r.text
    lid = r.json()["id"]
    r = client.post(
        root + "/documents",
        json={
            "title": "依赖排障",
            "version": "2026.1",
            "content": "ModuleNotFoundError requests dependency: check requirements.txt and pip install in the same virtualenv.\n核查构建环境和依赖锁定版本。",
        },
    )
    assert r.status_code == 201, r.text
    return {
        "project_id": ticket_project_id,
        "ticket_id": tid,
        "log_id": lid,
        "document_id": r.json()["id"],
        "root": root,
    }


def test_full_diagnosis_and_history(
    client: TestClient, db_connection: Connection, case: dict
) -> None:
    """完整闭环读取三类证据，保存报告、逐次工具轨迹与审计。"""
    root = case["root"]
    result = client.post(root + f"/tickets/{case['ticket_id']}/diagnoses")
    assert result.status_code == 201, result.text
    run = result.json()
    assert run["status"] == "succeeded", run
    assert run["model_backend"] == "mock"
    assert not run["report"]["insufficient_evidence"]
    observed = {e["evidence_id"]: e for e in run["evidence"]}
    for cite in run["report"]["citations"]:
        assert cite["quote"] in observed[cite["evidence_id"]]["content"]
    assert {observed[c["evidence_id"]]["kind"] for c in run["report"]["citations"]} == {
        "ticket",
        "log",
        "chunk",
    }
    assert client.get(root + f"/runs/{run['id']}").json() == run
    assert client.get(
        root + "/runs", params={"ticket_id": case["ticket_id"]}
    ).json() == [run]
    calls = client.get(root + f"/runs/{run['id']}/tool-calls").json()
    assert [c["name"] for c in calls] == [
        "get_ticket",
        "get_build_logs",
        "search_knowledge",
    ]
    assert all(c["status"] == "succeeded" for c in calls)
    assert (
        db_connection.scalar(
            select(DiagnosisRun.status).where(DiagnosisRun.id == run["id"])
        )
        == "succeeded"
    )
    audit = client.get(root + "/audit-events").json()
    assert {
        "ticket.created",
        "log.created",
        "document.imported",
        "diagnosis.started",
        "diagnosis.finished",
    } <= {e["event_type"] for e in audit}
    assert "requests" not in json.dumps(audit)


def test_document_position_version_and_duplicate(
    client: TestClient, db_connection: Connection, case: dict
) -> None:
    root = case["root"]
    detail = client.get(root + f"/documents/{case['document_id']}").json()
    chunks = db_connection.execute(
        select(
            DocumentChunk.start_offset, DocumentChunk.end_offset, DocumentChunk.content
        ).where(DocumentChunk.document_id == detail["id"])
    ).all()
    assert all(detail["content"][a:b] == content for a, b, content in chunks)
    response = client.post(
        root + "/documents",
        json={
            "title": detail["title"],
            "version": detail["version"],
            "content": "重复版本禁止覆盖",
        },
    )
    assert response.status_code == 409
    assert client.get(root + f"/documents/{detail['id']}").json() == detail
    assert (
        client.get(root + "/knowledge/search", params={"query": "requests"}).json()[0][
            "evidence"
        ]["version"]
        == "2026.1"
    )
    assert (
        client.get(root + "/knowledge/search", params={"query": "不存在zzzzzz"}).json()
        == []
    )


def test_cross_project_resources_are_invisible(
    client: TestClient, db_connection: Connection, case: dict
) -> None:
    uid = db_connection.scalar(
        select(ProjectMember.user_id).where(
            ProjectMember.project_id == case["project_id"]
        )
    )
    other = db_connection.execute(
        insert(Project).values(name="另一个可见项目").returning(Project.id)
    ).scalar_one()
    db_connection.execute(
        insert(ProjectMember).values(project_id=other, user_id=uid, role="owner")
    )
    root = f"/projects/{other}"
    assert (
        client.get(root + "/knowledge/search", params={"query": "requests"}).json()
        == []
    )
    assert client.get(root + f"/documents/{case['document_id']}").status_code == 404
    assert (
        client.post(
            root + f"/tickets/{case['ticket_id']}/logs", json={"content": "拒绝错配"}
        ).status_code
        == 404
    )
    run = client.post(case["root"] + f"/tickets/{case['ticket_id']}/diagnoses").json()
    assert client.get(root + f"/runs/{run['id']}").status_code == 404
    assert client.get(root + f"/runs/{run['id']}/tool-calls").status_code == 404
    assert client.get(root + "/runs").json() == []
    with pytest.raises(IntegrityError) as caught, db_connection.begin_nested():
        db_connection.execute(
            insert(BuildLog).values(
                project_id=other, ticket_id=case["ticket_id"], content="DB也禁止错配"
            )
        )
    assert caught.value.orig.sqlstate == "23503"


def test_read_only_roles_and_owner_management(
    client: TestClient, db_connection: Connection, case: dict
) -> None:
    root = case["root"]
    uid = db_connection.execute(
        insert(User)
        .values(email="mvp-readonly@example.com", password_hash="unused")
        .returning(User.id)
    ).scalar_one()
    assert (
        client.post(
            root + "/members", json={"user_id": uid, "role": "read_only"}
        ).status_code
        == 201
    )
    headers = {"Authorization": "Bearer " + create_access_token(uid)}
    for path in (
        "/documents",
        "/runs",
        f"/tickets/{case['ticket_id']}/logs",
        "/members",
    ):
        assert client.get(root + path, headers=headers).status_code == 200
    assert (
        client.post(
            root + "/documents",
            headers=headers,
            json={"title": "不可写", "content": "x"},
        ).status_code
        == 403
    )
    assert (
        client.post(
            root + f"/tickets/{case['ticket_id']}/diagnoses", headers=headers
        ).status_code
        == 403
    )
    assert (
        client.post(
            root + f"/tickets/{case['ticket_id']}/logs",
            headers=headers,
            json={"content": "x"},
        ).status_code
        == 403
    )
    assert (
        client.patch(root, headers=headers, json={"name": "不可改"}).status_code == 403
    )
    assert (
        client.patch(
            root + f"/members/{uid}",
            headers=headers,
            json={"user_id": uid, "role": "member"},
        ).status_code
        == 403
    )
    assert (
        client.patch(
            root + f"/members/{uid}", json={"user_id": uid, "role": "member"}
        ).status_code
        == 200
    )
    assert client.delete(root + f"/members/{uid}").status_code == 204
    assert client.get(root + "/documents", headers=headers).status_code == 404
    owner = db_connection.scalar(
        select(ProjectMember.user_id).where(
            ProjectMember.project_id == case["project_id"]
        )
    )
    assert client.delete(root + f"/members/{owner}").status_code == 409
    assert client.patch(root, json={"name": "新的项目名"}).status_code == 200


def test_log_write_and_audit_rollback_together(
    client: TestClient,
    db_connection: Connection,
    case: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    before = db_connection.scalar(select(func.count()).select_from(BuildLog))
    before_audit = db_connection.scalar(select(func.count()).select_from(AuditEvent))
    from app.api import resources

    original = resources.audit

    def fail(*args, **kwargs):
        original(*args, **kwargs)
        assert (
            db_connection.scalar(select(func.count()).select_from(BuildLog))
            == before + 1
        )
        assert (
            db_connection.scalar(select(func.count()).select_from(AuditEvent))
            == before_audit + 1
        )
        raise RuntimeError("已落库后故障")

    monkeypatch.setattr(resources, "audit", fail)
    with pytest.raises(RuntimeError, match="已落库后故障"):
        client.post(
            case["root"] + f"/tickets/{case['ticket_id']}/logs",
            json={"content": "不应提交"},
        )
    assert db_connection.scalar(select(func.count()).select_from(BuildLog)) == before
    assert (
        db_connection.scalar(select(func.count()).select_from(AuditEvent))
        == before_audit
    )


def test_insufficient_evidence_explicit(
    client: TestClient, ticket_project_id: int
) -> None:
    root = f"/projects/{ticket_project_id}"
    tid = client.post(root + "/tickets", json={"title": "只有工单没有日志"}).json()[
        "id"
    ]
    run = client.post(root + f"/tickets/{tid}/diagnoses").json()
    assert run["status"] == "succeeded", run
    assert run["report"]["insufficient_evidence"]


@pytest.mark.parametrize(
    "scenario,expected_status,expected_code",
    [
        ("forged", "failed", "invalid_report"),
        ("error", "failed", "model_http_error"),
        ("loop", "step_limit", "max_steps_exceeded"),
        ("timeout", "timed_out", "deadline_exceeded"),
        ("injection", "step_limit", "max_steps_exceeded"),
    ],
)
def test_model_failure_limits_and_injection(
    client: TestClient,
    db_connection: Connection,
    case: dict,
    monkeypatch: pytest.MonkeyPatch,
    scenario: str,
    expected_status: str,
    expected_code: str,
) -> None:
    """任意模型输出不能绕过工具白名单、预算或证据校验。"""
    from app.api import diagnoses

    class BadModel(MockModel):
        def __init__(self):
            self.count = 0

        async def complete(self, messages, tools):
            self.count += 1
            if scenario == "error":
                raise ModelError("model_http_error")
            if scenario == "timeout":
                await asyncio.sleep(2)
            if scenario in {"loop", "injection"}:
                return ModelTurn(
                    tool_calls=[
                        ModelToolCall(
                            id=f"bad-{self.count}",
                            function=FunctionCall(
                                name="get_ticket"
                                if scenario == "loop"
                                else "run_shell",
                                arguments=json.dumps({"ticket_id": case["ticket_id"]}),
                            ),
                        )
                    ]
                )
            turn = await super().complete(messages, tools)
            if turn.content:
                report = json.loads(turn.content)
                report["citations"][0]["evidence_id"] = "chunk:999999"
                turn.content = json.dumps(report)
            return turn

    monkeypatch.setattr(diagnoses, "get_model", BadModel)
    if scenario == "timeout":
        monkeypatch.setattr(diagnoses, "TIMEOUT_SECONDS", 1)
    run = client.post(case["root"] + f"/tickets/{case['ticket_id']}/diagnoses").json()
    assert (run["status"], run["error_code"]) == (expected_status, expected_code), run
    assert run["report"] is None
    assert (
        db_connection.scalar(
            select(DiagnosisRun.status).where(DiagnosisRun.id == run["id"])
        )
        == expected_status
    )
    if scenario == "injection":
        rows = client.get(case["root"] + f"/runs/{run['id']}/tool-calls").json()
        assert len(rows) == 5
        assert all(r["result"]["error_code"] == "unknown_tool" for r in rows)
        assert db_connection.scalar(select(func.count()).select_from(BuildLog)) == 1


def test_tool_reauthorizes_after_revocation(
    client: TestClient,
    db_connection: Connection,
    case: dict,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """取到一次证据后撤销成员，下次工具和最终结果均不能继续访问。"""
    from app.api import diagnoses

    class RevokedModel(MockModel):
        async def complete(self, messages, tools):
            if any(m["role"] == "tool" for m in messages):
                db_connection.execute(
                    update(ProjectMember)
                    .where(ProjectMember.project_id == case["project_id"])
                    .values(role="read_only")
                )
            return await super().complete(messages, tools)

    monkeypatch.setattr(diagnoses, "get_model", RevokedModel)
    response = client.post(case["root"] + f"/tickets/{case['ticket_id']}/diagnoses")
    assert response.status_code == 403
    run = db_connection.execute(
        select(DiagnosisRun.status, DiagnosisRun.report, DiagnosisRun.error_code)
    ).one()
    assert tuple(run) == ("failed", None, "access_revoked")
    result = db_connection.scalar(
        select(ToolCall.result).order_by(ToolCall.ordinal.desc()).limit(1)
    )
    assert result["error_code"] == "permission_or_resource_denied"


@pytest.mark.parametrize(
    "arguments", ["not-json", '{"ticket_id":true}', '{"ticket_id":1,"project_id":2}']
)
def test_tool_arguments_are_validated(
    client: TestClient, case: dict, monkeypatch: pytest.MonkeyPatch, arguments: str
) -> None:
    from app.api import diagnoses

    class InvalidModel(MockModel):
        def __init__(self):
            self.count = 0

        async def complete(self, messages, tools):
            self.count += 1
            return ModelTurn(
                tool_calls=[
                    ModelToolCall(
                        id=str(self.count),
                        function=FunctionCall(name="get_ticket", arguments=arguments),
                    )
                ]
            )

    monkeypatch.setattr(diagnoses, "get_model", InvalidModel)
    run = client.post(case["root"] + f"/tickets/{case['ticket_id']}/diagnoses").json()
    assert run["status"] == "step_limit"
    calls = client.get(case["root"] + f"/runs/{run['id']}/tool-calls").json()
    assert all(
        c["result"]["error_code"] == "invalid_arguments" and c["arguments"] == {}
        for c in calls
    )


def test_tool_cannot_switch_ticket(
    client: TestClient, case: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同项目另一个合法工单也不能替换当前诊断绑定的工单。"""
    from app.api import diagnoses

    other = client.post(
        case["root"] + "/tickets", json={"title": "同项目其他工单"}
    ).json()["id"]

    class OtherTicketModel(MockModel):
        async def complete(self, messages, tools):
            return ModelTurn(
                tool_calls=[
                    ModelToolCall(
                        id="switch-ticket",
                        function=FunctionCall(
                            name="get_ticket",
                            arguments=json.dumps({"ticket_id": other}),
                        ),
                    )
                ]
            )

    monkeypatch.setattr(diagnoses, "get_model", OtherTicketModel)
    run = client.post(case["root"] + f"/tickets/{case['ticket_id']}/diagnoses").json()
    assert run["status"] == "failed" and run["error_code"] == "tool_access_denied"
    assert run["evidence"] == []
    calls = client.get(case["root"] + f"/runs/{run['id']}/tool-calls").json()
    assert calls[0]["result"]["error_code"] == "ticket_scope_denied"
