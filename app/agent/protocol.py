"""模型消息、工具调用与执行结果协议。"""

from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas_agent import Evidence


class FunctionCall(BaseModel):
    """模型请求执行的函数及JSON参数文本。"""

    name: str = Field(min_length=1, max_length=64)
    arguments: str = Field(max_length=2048)


class ModelToolCall(BaseModel):
    """受限的Tool Calling数据。"""

    id: str = Field(min_length=1, max_length=64)
    type: Literal["function"] = "function"
    function: FunctionCall


class ModelTurn(BaseModel):
    """适配层统一输出；供应商额外字段不进入执行器。"""

    role: Literal["assistant"] = "assistant"
    content: str | None = Field(default=None, max_length=20000)
    tool_calls: list[ModelToolCall] = Field(default_factory=list, max_length=8)

    @field_validator("tool_calls", mode="before")
    @classmethod
    def normalize_calls(cls, value: object) -> object:
        """兼容供应商最终消息的null工具列表。"""
        return [] if value is None else value


class ToolResult(BaseModel):
    """工具执行结果，仅服务端产生证据和错误码。"""

    model_config = ConfigDict(extra="forbid")
    ok: bool
    evidence: list[Evidence] = Field(default_factory=list, max_length=5)
    error_code: str | None = None


class ChatModel(Protocol):
    """可替换的模型接口。"""

    backend: str
    name: str

    async def complete(self, messages: list[dict], tools: list[dict]) -> ModelTurn:
        """发起一次模型请求，不直接执行工具。"""
        ...
