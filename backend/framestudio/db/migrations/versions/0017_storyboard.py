"""Storyboard scenes, and each shot's place in them (M6.1).

Revision ID: 0017_storyboard
Revises: 0016_model_library
Create Date: 2026-11-16
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0017_storyboard"
down_revision = "0016_model_library"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "scenes",
        sa.Column("id", sa.String(length=32), nullable=False),
        sa.Column("project_id", sa.String(length=32), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"],
            ["projects.id"],
            name=op.f("fk_scenes_project_id_projects"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scenes")),
    )
    op.create_index(op.f("ix_scenes_project_id"), "scenes", ["project_id"], unique=False)
    with op.batch_alter_table("shots") as batch:
        batch.add_column(sa.Column("scene_id", sa.String(length=32), nullable=True))
        batch.add_column(sa.Column("position", sa.Integer(), server_default="0", nullable=False))
        batch.add_column(sa.Column("notes", sa.Text(), server_default="", nullable=False))
        batch.add_column(sa.Column("duration", sa.Float(), nullable=True))
        batch.create_index(batch.f("ix_shots_scene_id"), ["scene_id"], unique=False)
        batch.create_foreign_key(
            "fk_shots_scene_id_scenes", "scenes", ["scene_id"], ["id"], ondelete="SET NULL"
        )


def downgrade() -> None:
    with op.batch_alter_table("shots") as batch:
        batch.drop_constraint("fk_shots_scene_id_scenes", type_="foreignkey")
        batch.drop_index(batch.f("ix_shots_scene_id"))
        batch.drop_column("duration")
        batch.drop_column("notes")
        batch.drop_column("position")
        batch.drop_column("scene_id")
    op.drop_index(op.f("ix_scenes_project_id"), table_name="scenes")
    op.drop_table("scenes")
