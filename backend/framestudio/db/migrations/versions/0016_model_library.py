"""Local model library: installs, files on disk, accepted licenses (M3.4).

Revision ID: 0016_model_library
Revises: 0015_shots
Create Date: 2026-11-14
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0016_model_library"
down_revision = "0015_shots"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "model_installs",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("model_id", sa.String(length=80), nullable=False),
        sa.Column("variant_id", sa.String(length=80), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("bytes_total", sa.BigInteger(), nullable=False),
        sa.Column("bytes_done", sa.BigInteger(), nullable=False),
        sa.Column("error_code", sa.String(length=32), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("job_id", sa.String(length=32), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Column("installed_at", sa.DateTime(), nullable=True),
        sa.Column("verified_at", sa.DateTime(), nullable=True),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_model_installs_job_id_jobs"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_model_installs")),
        sa.UniqueConstraint("model_id", "variant_id", name=op.f("uq_model_installs_model_id")),
    )
    op.create_table(
        "model_files",
        sa.Column("file_id", sa.String(length=80), nullable=False),
        sa.Column("rel_path", sa.String(length=400), nullable=False),
        sa.Column("bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("file_id", name=op.f("pk_model_files")),
    )
    op.create_table(
        "license_acceptances",
        sa.Column("license_id", sa.String(length=80), nullable=False),
        sa.Column("accepted_at", sa.DateTime(), nullable=False),
        sa.PrimaryKeyConstraint("license_id", name=op.f("pk_license_acceptances")),
    )


def downgrade() -> None:
    op.drop_table("license_acceptances")
    op.drop_table("model_files")
    op.drop_table("model_installs")
