"""模型适配层使用内存HTTP传输验证协议，不访问外部模型。"""

import asyncio

import httpx2
import pytest

from app.agent.models import CompatibleModel, ModelError
from app.agent.protocol import FunctionCall, ModelToolCall, ModelTurn, ToolResult
from app.agent.runner import run_agent
from app.services.knowledge import split_document


@pytest.mark.parametrize("content", [200, 401, 302, "bad_json", "large"])
def test_compatible_wire_protocol(
    monkeypatch: pytest.MonkeyPatch, content: object
) -> None:
    monkeypatch.setenv("FLOWPILOT_LLM_MODEL", "test-model")
    monkeypatch.setenv("FLOWPILOT_LLM_API_KEY", "dummy-not-a-real-key")
    monkeypatch.setenv("FLOWPILOT_LLM_BASE_URL", "https://example.invalid/v1")
    native = httpx2.AsyncClient

    def handler(request):
        assert request.url.path == "/v1/chat/completions"
        assert request.headers["Authorization"] == "Bearer dummy-not-a-real-key"
        if content == 200:
            return httpx2.Response(
                200,
                json={
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "{}",
                                "tool_calls": None,
                            }
                        }
                    ]
                },
            )
        if content == "bad_json":
            return httpx2.Response(200, content=b"not-json")
        if content == "large":
            return httpx2.Response(200, content=b"x" * 1_000_001)
        return httpx2.Response(content, content=b"must-not-leak-provider-secret")

    monkeypatch.setattr(
        httpx2,
        "AsyncClient",
        lambda **kw: native(transport=httpx2.MockTransport(handler), **kw),
    )
    model = CompatibleModel()
    if content == 200:
        turn = asyncio.run(model.complete([], []))
        assert turn.content == "{}" and turn.tool_calls == []
    else:
        with pytest.raises(ModelError) as error:
            asyncio.run(model.complete([], []))
        assert "secret" not in str(error.value)


def test_chunk_offsets_cover_document() -> None:
    content = "依赖abc\n" * 450
    chunks = split_document(content)
    assert chunks[0][0] == 0 and chunks[-1][1] == len(content)
    assert all(content[a:b] == piece and len(piece) <= 800 for a, b, piece in chunks)
    assert all(chunks[i][1] - chunks[i + 1][0] == 100 for i in range(len(chunks) - 1))


def test_tool_budget_rejects_before_dispatch() -> None:
    class Model:
        backend = "mock"
        name = "budget"

        async def complete(self, messages, tools):
            return ModelTurn(
                tool_calls=[
                    ModelToolCall(
                        id=str(i),
                        function=FunctionCall(
                            name="get_ticket", arguments='{"ticket_id":1}'
                        ),
                    )
                    for i in range(8)
                ]
            )

    called = []

    def execute(call):
        called.append(call)
        return ToolResult(ok=True)

    run = asyncio.run(run_agent(Model(), 1, execute, max_tool_calls=2))
    assert run.status == "step_limit" and run.error_code == "tool_call_limit"
    assert called == []


@pytest.mark.parametrize(
    "variant",
    [
        "unknown_source",
        "fabricated_quote",
        "only_whitespace",
        "missing_ticket",
        "incomplete_sources",
    ],
)
def test_report_reference_invariants(variant: str) -> None:
    from app.agent.runner import validate_report
    from app.schemas_agent import Evidence

    sources = [
        Evidence(
            evidence_id="ticket:1",
            kind="ticket",
            source_id=1,
            content="ticket actual evidence",
        ),
        Evidence(
            evidence_id="log:2", kind="log", source_id=2, content="log actual evidence"
        ),
    ]
    data = {
        "summary": "建议人工核查",
        "probable_causes": ["证据不足"],
        "next_steps": ["补充文档"],
        "citations": [{"evidence_id": "ticket:1", "quote": "actual evidence"}],
        "insufficient_evidence": True,
    }
    if variant == "unknown_source":
        data["citations"][0]["evidence_id"] = "ticket:99"
    elif variant == "fabricated_quote":
        data["citations"][0]["quote"] = "never present in original"
    elif variant == "only_whitespace":
        data["citations"][0]["quote"] = "    "
    elif variant == "missing_ticket":
        data["citations"][0]["evidence_id"] = "log:2"
    else:
        data["insufficient_evidence"] = False
    import json

    with pytest.raises(ValueError):
        validate_report(json.dumps(data), sources)
