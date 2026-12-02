"""mvp logs knowledge diagnoses and audit

Revision ID: a8561e28a4fc
Revises: 9dbf1e6ad9ba
Create Date: 2026-12-01 08:57:12.597690

"""

from collections.abc import Sequence

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "a8561e28a4fc"
down_revision: str | Sequence[str] | None = "9dbf1e6ad9ba"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Upgrade schema."""
    # 先建立被复合外键引用的唯一约束，再建日志与运行表。
    op.create_unique_constraint(
        "uq_tickets_id_project", "tickets", ["id", "project_id"]
    )
    op.create_table(
        "audit_events",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("resource_type", sa.String(length=32), nullable=False),
        sa.Column("resource_id", sa.Integer(), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(["actor_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_audit_project_id", "audit_events", ["project_id", "id"], unique=False
    )
    op.create_table(
        "documents",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=100), nullable=False),
        sa.Column("version", sa.String(length=40), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("checksum", sa.String(length=64), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("title ~ '[^[:space:]]'", name="ck_documents_title"),
        sa.CheckConstraint(
            "char_length(content) BETWEEN 1 AND 50000", name="ck_document_size"
        ),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "project_id", name="uq_documents_id_project"),
        sa.UniqueConstraint(
            "project_id", "title", "version", name="uq_document_version"
        ),
    )
    op.create_table(
        "build_logs",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "char_length(content) BETWEEN 1 AND 30000", name="ck_log_size"
        ),
        sa.ForeignKeyConstraint(
            ["ticket_id", "project_id"],
            ["tickets.id", "tickets.project_id"],
            name="fk_build_logs_ticket_project",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_build_logs_ticket",
        "build_logs",
        ["project_id", "ticket_id", "id"],
        unique=False,
    )
    op.create_table(
        "diagnosis_runs",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("ticket_id", sa.Integer(), nullable=False),
        sa.Column("initiator_id", sa.Integer(), nullable=False),
        sa.Column(
            "status", sa.String(length=20), server_default="running", nullable=False
        ),
        sa.Column("model_backend", sa.String(length=20), nullable=False),
        sa.Column("model_name", sa.String(length=100), nullable=False),
        sa.Column("max_steps", sa.Integer(), nullable=False),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False),
        sa.Column("report", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("evidence", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("error_code", sa.String(length=40), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "(status = 'succeeded' AND report IS NOT NULL AND finished_at IS NOT NULL) OR (status <> 'succeeded' AND report IS NULL)",
            name="ck_run_report",
        ),
        sa.CheckConstraint(
            "status IN ('running','succeeded','failed','timed_out','step_limit')",
            name="ck_run_status",
        ),
        sa.ForeignKeyConstraint(["initiator_id"], ["users.id"], ondelete="RESTRICT"),
        sa.ForeignKeyConstraint(
            ["ticket_id", "project_id"],
            ["tickets.id", "tickets.project_id"],
            name="fk_runs_ticket_project",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("id", "project_id", name="uq_runs_id_project"),
    )
    op.create_index(
        "ix_runs_project_ticket_id",
        "diagnosis_runs",
        ["project_id", "ticket_id", "id"],
        unique=False,
    )
    op.create_table(
        "document_chunks",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("document_id", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("start_offset", sa.Integer(), nullable=False),
        sa.Column("end_offset", sa.Integer(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.CheckConstraint(
            "char_length(content) BETWEEN 1 AND 800", name="ck_chunk_size"
        ),
        sa.CheckConstraint(
            "ordinal >= 0 AND start_offset >= 0 AND end_offset > start_offset",
            name="ck_chunk_position",
        ),
        sa.ForeignKeyConstraint(
            ["document_id", "project_id"],
            ["documents.id", "documents.project_id"],
            name="fk_chunks_document_project",
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("document_id", "ordinal", name="uq_chunk_ordinal"),
    )
    op.create_index(
        "ix_chunks_project_id", "document_chunks", ["project_id", "id"], unique=False
    )
    op.create_table(
        "tool_calls",
        sa.Column("id", sa.Integer(), sa.Identity(always=False), nullable=False),
        sa.Column("run_id", sa.Integer(), nullable=False),
        sa.Column("project_id", sa.Integer(), nullable=False),
        sa.Column("ordinal", sa.Integer(), nullable=False),
        sa.Column("tool_call_id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("arguments", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("result", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("status IN ('succeeded','failed')", name="ck_call_status"),
        sa.ForeignKeyConstraint(
            ["run_id", "project_id"],
            ["diagnosis_runs.id", "diagnosis_runs.project_id"],
            name="fk_calls_run_project",
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_id", "ordinal", name="uq_tool_call_ordinal"),
    )
    op.create_index(
        "ix_tickets_project_status_id",
        "tickets",
        ["project_id", "status", "id"],
        unique=False,
    )
    # ### end Alembic commands ###


def downgrade() -> None:
    """Downgrade schema."""
    # ### commands auto generated by Alembic - please adjust! ###
    op.drop_index("ix_tickets_project_status_id", table_name="tickets")
    op.drop_table("tool_calls")
    op.drop_index("ix_chunks_project_id", table_name="document_chunks")
    op.drop_table("document_chunks")
    op.drop_index("ix_runs_project_ticket_id", table_name="diagnosis_runs")
    op.drop_table("diagnosis_runs")
    op.drop_index("ix_build_logs_ticket", table_name="build_logs")
    op.drop_table("build_logs")
    op.drop_table("documents")
    op.drop_index("ix_audit_project_id", table_name="audit_events")
    op.drop_table("audit_events")
    op.drop_constraint("uq_tickets_id_project", "tickets", type_="unique")
    # ### end Alembic commands ###
