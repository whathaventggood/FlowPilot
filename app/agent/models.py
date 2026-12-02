"""模拟模型与OpenAI兼容Chat Completions适配；默认不联网。"""

import json
import os
import re
from urllib.parse import urlsplit

import httpx2
from pydantic import ValidationError

from app.agent.protocol import FunctionCall, ModelToolCall, ModelTurn
from app.schemas_agent import Citation, DiagnosisReport, Evidence


class ModelError(RuntimeError):
    """向外仅暴露安全分类，不保存供应商响应或密钥。"""


class MockModel:
    """确定性的合成演示模型，不冒充真实LLM诊断质量。"""

    backend = "mock"
    name = "deterministic-v1"

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelTurn:
        """依次取工单、日志和知识，最后生成引用报告。"""
        task = json.loads(messages[1]["content"])
        results = [json.loads(x["content"]) for x in messages if x["role"] == "tool"]
        if len(results) == 0:
            name, args = "get_ticket", {"ticket_id": task["ticket_id"]}
        elif len(results) == 1:
            name, args = "get_build_logs", {"ticket_id": task["ticket_id"]}
        elif len(results) == 2:
            logs = " ".join(
                e["content"]
                for r in results
                for e in r["evidence"]
                if e["kind"] == "log"
            )
            errors = re.findall(
                r"ModuleNotFoundError|ImportError|requests|dependency|requirements|timeout|connection|pip",
                logs,
                re.I,
            )
            name, args = (
                "search_knowledge",
                {
                    "query": " ".join(dict.fromkeys(errors))[:180] or "构建 依赖 故障",
                    "limit": 3,
                },
            )
        else:
            evidence = [
                Evidence.model_validate(e) for r in results for e in r["evidence"]
            ]
            selected = [
                next(
                    (
                        e
                        for e in evidence
                        if e.kind == kind and len(e.content.strip()) >= 4
                    ),
                    None,
                )
                for kind in ("ticket", "log", "chunk")
            ]
            insufficient = any(e is None for e in selected)
            report = DiagnosisReport(
                summary="模拟诊断：根据工单、构建日志与项目文档核对失败线索。",
                probable_causes=["证据不足，需要补充日志或匹配文档。"]
                if insufficient
                else ["日志与知识片段提示依赖或构建配置问题，具体原因需人工复核。"],
                next_steps=[
                    "对照引用原文，核查失败环境与对应版本配置；建议不自动执行。"
                ],
                citations=[
                    Citation(evidence_id=e.evidence_id, quote=e.content[:150])
                    for e in selected
                    if e
                ],
                insufficient_evidence=insufficient,
            )
            return ModelTurn(content=report.model_dump_json())
        return ModelTurn(
            tool_calls=[
                ModelToolCall(
                    id=f"mock-{len(results) + 1}",
                    function=FunctionCall(
                        name=name, arguments=json.dumps(args, ensure_ascii=False)
                    ),
                )
            ]
        )


class CompatibleModel:
    """仅使用管理员固定配置的HTTPS模型端点，禁止重定向和环境代理。"""

    backend = "compatible"

    def __init__(self) -> None:
        """读取配置；构造对象不产生模型请求或费用。"""
        self.name = os.getenv("FLOWPILOT_LLM_MODEL", "")
        self.key = os.getenv("FLOWPILOT_LLM_API_KEY", "")
        self.url = (
            os.getenv("FLOWPILOT_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
            + "/chat/completions"
        )
        parsed = urlsplit(self.url)
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.query
            or parsed.fragment
            or not self.key
            or not self.name
            or len(self.name) > 100
        ):
            raise ModelError("model_configuration")

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelTurn:
        """限制网络时间和响应体积；不记录HTTP错误正文。"""
        try:
            async with httpx2.AsyncClient(
                timeout=10, follow_redirects=False, trust_env=False
            ) as client:
                async with client.stream(
                    "POST",
                    self.url,
                    headers={"Authorization": "Bearer " + self.key},
                    json={
                        "model": self.name,
                        "messages": messages,
                        "tools": tools,
                        "max_tokens": 1500,
                    },
                ) as response:
                    if response.status_code != 200:
                        raise ModelError("model_http_error")
                    data = bytearray()
                    async for part in response.aiter_bytes():
                        data.extend(part)
                        if len(data) > 1_000_000:
                            raise ModelError("model_response_limit")
            body = json.loads(data)
            return ModelTurn.model_validate(body["choices"][0]["message"])
        except (
            httpx2.HTTPError,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            ValidationError,
        ):
            raise ModelError("model_protocol_error") from None


def get_model() -> MockModel | CompatibleModel:
    """只有显式配置compatible才允许真实模型接入。"""
    backend = os.getenv("FLOWPILOT_LLM_BACKEND", "mock")
    if backend == "mock":
        return MockModel()
    if backend == "compatible":
        return CompatibleModel()
    raise ModelError("model_configuration")
