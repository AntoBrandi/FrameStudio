"""Director sessions, messages and tool calls (M6.2).

Revision ID: 0018_director
Revises: 0017_storyboard
Create Date: 2026-11-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0018_director"
down_revision = "0017_storyboard"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "director_sessions",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=True),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("model", sa.String(length=160), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("budget_usd", sa.Float(), nullable=False),
        sa.Column("budget_gpu_minutes", sa.Float(), nullable=False),
        sa.Column("auto_approve", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("summary", sa.Text(), server_default="", nullable=False),
        sa.Column("summary_seq", sa.Integer(), server_default="0", nullable=False),
        sa.Column("archived", sa.Boolean(), server_default="0", nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_director_sessions_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_director_sessions")),
    )
    op.create_index(
        op.f("ix_director_sessions_project_id"), "director_sessions", ["project_id"], unique=False
    )
    op.create_table(
        "director_messages",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("seq", sa.Integer(), nullable=False),
        sa.Column("role", sa.String(length=16), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("parts", sa.JSON(), nullable=False),
        sa.Column("native", sa.JSON(), nullable=False),
        sa.Column("model", sa.String(length=160), nullable=True),
        sa.Column("stop_reason", sa.String(length=16), nullable=True),
        sa.Column("usage", sa.JSON(), nullable=False),
        sa.Column("cost_usd", sa.Float(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["director_sessions.id"],
            name=op.f("fk_director_messages_session_id_director_sessions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_director_messages")),
        sa.UniqueConstraint("session_id", "seq", name=op.f("uq_director_messages_session_id")),
    )
    op.create_index(
        op.f("ix_director_messages_session_id"), "director_messages", ["session_id"], unique=False
    )
    op.create_table(
        "director_tool_calls",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("session_id", sa.String(length=32), nullable=False),
        sa.Column("message_id", sa.String(length=32), nullable=False),
        sa.Column("call_id", sa.String(length=128), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=64), nullable=False),
        sa.Column("arguments", sa.JSON(), nullable=False),
        sa.Column("permission", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("result", sa.JSON(), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("images", sa.JSON(), nullable=False),
        sa.Column("estimate", sa.JSON(), nullable=True),
        sa.Column("cost_usd", sa.Float(), nullable=False),
        sa.Column("gpu_seconds", sa.Float(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("finished_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["message_id"],
            ["director_messages.id"],
            name=op.f("fk_director_tool_calls_message_id_director_messages"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["director_sessions.id"],
            name=op.f("fk_director_tool_calls_session_id_director_sessions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_director_tool_calls")),
    )
    op.create_index(
        op.f("ix_director_tool_calls_session_id"),
        "director_tool_calls",
        ["session_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_director_tool_calls_message_id"),
        "director_tool_calls",
        ["message_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_table("director_tool_calls")
    op.drop_table("director_messages")
    op.drop_table("director_sessions")
