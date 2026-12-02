"""日志、知识与诊断的明确数据契约。"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Input(BaseModel):
    """拒绝客户端未声明字段。"""

    model_config = ConfigDict(extra="forbid")


class LogCreate(Input):
    """接收手工提交的文本，不访问URL或任意文件。"""

    content: str = Field(min_length=1, max_length=30000)


class LogRead(BaseModel):
    """日志的公开快照。"""

    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    ticket_id: int
    content: str
    created_at: datetime


class DocumentCreate(Input):
    """同一标题和版本不可覆盖，导入新版本保留旧证据。"""

    title: str = Field(min_length=1, max_length=100)
    version: str = Field(default="1", min_length=1, max_length=40)
    content: str = Field(min_length=1, max_length=50000)

    @field_validator("title", "version", "content")
    @classmethod
    def not_blank(cls, value: str) -> str:
        """拒绝全空白属性。"""
        if not value.strip():
            raise ValueError("不能全部为空白")
        return value


class DocumentRead(BaseModel):
    """文档元数据。"""

    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    title: str
    version: str
    checksum: str
    created_at: datetime


class DocumentDetail(DocumentRead):
    """含原文的文档详情。"""

    content: str


class Evidence(Input):
    """由服务端工具产生的证据快照。"""

    evidence_id: str = Field(max_length=64)
    kind: Literal["ticket", "log", "chunk"]
    source_id: int
    content: str = Field(min_length=1, max_length=30000)
    document_id: int | None = None
    version: str | None = None
    start_offset: int | None = None
    end_offset: int | None = None


class SearchHit(BaseModel):
    """片段、原文引用与文本得分。"""

    evidence: Evidence
    score: int
    title: str


class Citation(Input):
    """引用必须匹配本次工具实际返回的原文。"""

    evidence_id: str = Field(min_length=1, max_length=64)
    quote: str = Field(min_length=4, max_length=300)


class DiagnosisReport(Input):
    """模型的结构化报告，仍须服务端校验引用。"""

    summary: str = Field(min_length=1, max_length=1000)
    probable_causes: list[str] = Field(min_length=1, max_length=5)
    next_steps: list[str] = Field(min_length=1, max_length=5)
    citations: list[Citation] = Field(min_length=1, max_length=8)
    insufficient_evidence: bool

    @field_validator("probable_causes", "next_steps")
    @classmethod
    def validate_items(cls, values: list[str]) -> list[str]:
        """限制每项建议的体积。"""
        if any(not x.strip() or len(x) > 1000 for x in values):
            raise ValueError("建议长度必须为1～1000非空字符")
        return values


class RunRead(BaseModel):
    """诊断状态与经过校验的报告。"""

    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    ticket_id: int
    initiator_id: int
    status: Literal["running", "succeeded", "failed", "timed_out", "step_limit"]
    model_backend: str
    model_name: str
    max_steps: int
    timeout_seconds: int
    report: DiagnosisReport | None
    evidence: list[Evidence]
    error_code: str | None
    created_at: datetime
    finished_at: datetime | None


class ToolCallRead(BaseModel):
    """工具调用轨迹；无模型密钥或原始无效参数。"""

    model_config = ConfigDict(from_attributes=True)
    id: int
    run_id: int
    ordinal: int
    tool_call_id: str
    name: str
    arguments: dict[str, str | int]
    result: dict
    status: Literal["succeeded", "failed"]
    created_at: datetime


class AuditRead(BaseModel):
    """项目业务审计。"""

    model_config = ConfigDict(from_attributes=True)
    id: int
    project_id: int
    actor_id: int
    event_type: str
    resource_type: str
    resource_id: int
    details: dict[str, str | int]
    created_at: datetime
