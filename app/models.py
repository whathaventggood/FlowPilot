"""正式业务表的 SQLAlchemy 模型定义。"""

from datetime import datetime

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    ForeignKeyConstraint,
    Identity,
    Index,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    """数据库模型的公共基类，集中保存表结构信息。"""


class Ticket(Base):
    """正式工单表，保存工单内容、状态和时间。

    Notes:
        数据库约束在迁移实际建表后生效。
        状态约束只限制允许保存的值，状态迁移规则由后续业务逻辑检查。
        updated_at 在创建时初始化，后续更新接口需要显式更新它。
    """

    __tablename__ = "tickets"

    __table_args__ = (
        UniqueConstraint("id", "project_id", name="uq_tickets_id_project"),
        Index("ix_tickets_project_status_id", "project_id", "status", "id"),
        # 即使绕过 HTTP 接口直接写库，也应拒绝空字符串或纯空白标题。
        CheckConstraint(
            "title ~ '[^[:space:]]'",  # 整个条件要求 title 至少包含一个非空白字符
            name="ck_tickets_title_not_blank",
        ),
        CheckConstraint(
            "char_length(description) <= 2000",
            name="ck_tickets_description_length",
        ),
        CheckConstraint(
            "status in ('open', 'in_progress', 'resolved', 'closed')",
            name="ck_tickets_status",
        ),
    )

    id: Mapped[int] = mapped_column(
        Identity(),  # 声明由数据库自动生成编号
        primary_key=True,
    )
    project_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "projects.id",
            name="fk_tickets_project",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    creator_id: Mapped[int | None] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_tickets_creator",
            ondelete="RESTRICT",
        ),
        nullable=True,
    )
    title: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(
        Text,
        nullable=False,
        server_default=text("''"),
    )
    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        server_default=text("'open'"),
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class User(Base):
    """用户账户表，保存登录标识、密码哈希和创建时间。

    Notes:
        email 的唯一性由数据库约束保证。
        邮箱格式校验和规范化由后续注册业务处理。
        password_hash 保存完整哈希，不保存明文密码。
        用户在不同项目中的角色由后续成员关系表达。
    """

    __tablename__ = "users"

    __table_args__ = (UniqueConstraint("email", name="uq_users_email"),)

    id: Mapped[int] = mapped_column(
        Identity(),
        primary_key=True,
    )
    email: Mapped[str] = mapped_column(
        String(254),
        nullable=False,
    )
    password_hash: Mapped[str] = mapped_column(
        Text,
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class Project(Base):
    """研发项目，作为工单和成员权限的隔离范围。"""

    __tablename__ = "projects"

    __table_args__ = (
        CheckConstraint(
            "name ~ '[^[:space:]]'",
            name="ck_projects_name_not_blank",
        ),
    )

    id: Mapped[int] = mapped_column(
        Identity(),
        primary_key=True,
    )
    name: Mapped[str] = mapped_column(
        String(100),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class ProjectMember(Base):
    """用户在项目中的成员关系和角色。

    Notes:
        项目编号与用户编号共同构成主键，禁止重复成员关系。
        外键保证引用对象存在；仍被引用的用户或项目不能直接删除。
        角色约束仅限制可保存的值，不代表接口已完成权限检查。
        创建项目时自动建立 owner 关系，由后续业务事务保证。
    """

    __tablename__ = "project_members"

    __table_args__ = (
        CheckConstraint(
            "role in ('owner', 'member', 'read_only')",
            name="ck_project_members_role",
        ),
    )

    project_id: Mapped[int] = mapped_column(
        ForeignKey(
            "projects.id",
            name="fk_project_members_project",
            ondelete="RESTRICT",
        ),
        primary_key=True,
    )
    user_id: Mapped[int] = mapped_column(
        ForeignKey(
            "users.id",
            name="fk_project_members_user",
            ondelete="RESTRICT",
        ),
        primary_key=True,
    )
    role: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
    )


class BuildLog(Base):
    """工单关联的不可变日志，复合外键阻止跨项目关联。"""

    __tablename__ = "build_logs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["ticket_id", "project_id"],
            ["tickets.id", "tickets.project_id"],
            name="fk_build_logs_ticket_project",
            ondelete="RESTRICT",
        ),
        CheckConstraint("char_length(content) BETWEEN 1 AND 30000", name="ck_log_size"),
        Index("ix_build_logs_ticket", "project_id", "ticket_id", "id"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(nullable=False)
    ticket_id: Mapped[int] = mapped_column(nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class Document(Base):
    """按项目、标题与版本保存不可变文档，不从客户端 URL 抓取内容。"""

    __tablename__ = "documents"
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="uq_documents_id_project"),
        UniqueConstraint("project_id", "title", "version", name="uq_document_version"),
        CheckConstraint("title ~ '[^[:space:]]'", name="ck_documents_title"),
        CheckConstraint(
            "char_length(content) BETWEEN 1 AND 50000", name="ck_document_size"
        ),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="RESTRICT")
    )
    title: Mapped[str] = mapped_column(String(100))
    version: Mapped[str] = mapped_column(String(40))
    content: Mapped[str] = mapped_column(Text)
    checksum: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class DocumentChunk(Base):
    """带位置和稳定编号的文档片段，用于检索与引用。"""

    __tablename__ = "document_chunks"
    __table_args__ = (
        ForeignKeyConstraint(
            ["document_id", "project_id"],
            ["documents.id", "documents.project_id"],
            name="fk_chunks_document_project",
            ondelete="CASCADE",
        ),
        UniqueConstraint("document_id", "ordinal", name="uq_chunk_ordinal"),
        CheckConstraint(
            "ordinal >= 0 AND start_offset >= 0 AND end_offset > start_offset",
            name="ck_chunk_position",
        ),
        CheckConstraint("char_length(content) BETWEEN 1 AND 800", name="ck_chunk_size"),
        Index("ix_chunks_project_id", "project_id", "id"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(nullable=False)
    document_id: Mapped[int] = mapped_column(nullable=False)
    ordinal: Mapped[int] = mapped_column(nullable=False)
    start_offset: Mapped[int] = mapped_column(nullable=False)
    end_offset: Mapped[int] = mapped_column(nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)


class DiagnosisRun(Base):
    """诊断运行及最终结构化结果，运行中断不自动重试。"""

    __tablename__ = "diagnosis_runs"
    __table_args__ = (
        UniqueConstraint("id", "project_id", name="uq_runs_id_project"),
        ForeignKeyConstraint(
            ["ticket_id", "project_id"],
            ["tickets.id", "tickets.project_id"],
            name="fk_runs_ticket_project",
            ondelete="RESTRICT",
        ),
        CheckConstraint(
            "status IN ('running','succeeded','failed','timed_out','step_limit')",
            name="ck_run_status",
        ),
        CheckConstraint(
            "(status = 'succeeded' AND report IS NOT NULL AND finished_at IS NOT NULL) "
            "OR (status <> 'succeeded' AND report IS NULL)",
            name="ck_run_report",
        ),
        Index("ix_runs_project_ticket_id", "project_id", "ticket_id", "id"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(nullable=False)
    ticket_id: Mapped[int] = mapped_column(nullable=False)
    initiator_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="RESTRICT")
    )
    status: Mapped[str] = mapped_column(String(20), server_default="running")
    model_backend: Mapped[str] = mapped_column(String(20))
    model_name: Mapped[str] = mapped_column(String(100))
    max_steps: Mapped[int] = mapped_column(nullable=False)
    timeout_seconds: Mapped[int] = mapped_column(nullable=False)
    report: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True), nullable=True)
    evidence: Mapped[list[dict]] = mapped_column(JSONB, default=list)
    error_code: Mapped[str | None] = mapped_column(String(40), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ToolCall(Base):
    """逐次持久化的工具轨迹，错误参数不保存原始不可信文本。"""

    __tablename__ = "tool_calls"
    __table_args__ = (
        ForeignKeyConstraint(
            ["run_id", "project_id"],
            ["diagnosis_runs.id", "diagnosis_runs.project_id"],
            name="fk_calls_run_project",
            ondelete="RESTRICT",
        ),
        UniqueConstraint("run_id", "ordinal", name="uq_tool_call_ordinal"),
        CheckConstraint("status IN ('succeeded','failed')", name="ck_call_status"),
    )

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    run_id: Mapped[int] = mapped_column(nullable=False)
    project_id: Mapped[int] = mapped_column(nullable=False)
    ordinal: Mapped[int] = mapped_column(nullable=False)
    tool_call_id: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(64))
    arguments: Mapped[dict] = mapped_column(JSONB)
    result: Mapped[dict] = mapped_column(JSONB)
    status: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class AuditEvent(Base):
    """与项目业务写入同事务保存的审计，不记录密码、令牌或日志正文。"""

    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_project_id", "project_id", "id"),)

    id: Mapped[int] = mapped_column(Identity(), primary_key=True)
    project_id: Mapped[int] = mapped_column(
        ForeignKey("projects.id", ondelete="RESTRICT")
    )
    actor_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    event_type: Mapped[str] = mapped_column(String(64))
    resource_type: Mapped[str] = mapped_column(String(32))
    resource_id: Mapped[int] = mapped_column(nullable=False)
    details: Mapped[dict] = mapped_column(JSONB, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
