"""initial schema: jobs, gallery_groups, log_entries, mj_credits

Revision ID: 0001
Revises:
Create Date: 2026-07-14

"""
from alembic import op
import sqlalchemy as sa

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "jobs",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("created_at", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="queued"),
        sa.Column("name", sa.String(), server_default=""),
        sa.Column("description", sa.String(), server_default=""),
        sa.Column("settings", sa.JSON(), nullable=True),
        sa.Column("raw_text", sa.Text(), server_default=""),
        sa.Column("all_prompts", sa.JSON(), nullable=True),
        sa.Column("total", sa.Integer(), server_default="0"),
        sa.Column("done", sa.Integer(), server_default="0"),
        sa.Column("stopped_reason", sa.String(), server_default=""),
        sa.Column("celery_task_id", sa.String(), nullable=True),
    )

    op.create_table(
        "gallery_groups",
        sa.Column("id", sa.String(), primary_key=True),
        sa.Column("prompt", sa.Text(), server_default=""),
        sa.Column("date", sa.String(), nullable=False),
        sa.Column("attachment_url", sa.String(), server_default=""),
        sa.Column("grid_message_id", sa.String(), server_default=""),
        sa.Column("discord_deleted", sa.Boolean(), server_default=sa.false()),
        sa.Column("preview_expired", sa.Boolean(), server_default=sa.false()),
        sa.Column("thumbnails", sa.JSON(), nullable=True),
    )

    op.create_table(
        "log_entries",
        sa.Column("id", sa.Integer(), primary_key=True, autoincrement=True),
        sa.Column("msg", sa.Text(), nullable=False),
        sa.Column("level", sa.String(), server_default="info"),
        sa.Column("time", sa.String(), nullable=False),
        sa.Column("date", sa.String(), nullable=False),
    )

    op.create_table(
        "mj_credits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("fast_hours", sa.Float(), nullable=True),
        sa.Column("relax_hours", sa.Float(), nullable=True),
        sa.Column("plan", sa.String(), server_default=""),
        sa.Column("mode", sa.String(), server_default="fast"),
        sa.Column("last_updated", sa.String(), nullable=True),
        sa.Column("jobs_since_set", sa.Integer(), server_default="0"),
    )


def downgrade():
    op.drop_table("mj_credits")
    op.drop_table("log_entries")
    op.drop_table("gallery_groups")
    op.drop_table("jobs")
