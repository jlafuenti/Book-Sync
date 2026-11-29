"""Per-user switch for Play on speaker

Adds `users.speakers_enabled`: whether this person has turned on "Play on
speaker" (Music Assistant) for their own account. Off by default, and off for
every existing account: NOT NULL with a false server default, so the upgrade
fills existing rows with false and nobody is opted in by a deploy.

Additive DDL only: one column, portable to SQLite as written.

Revision ID: 0038_user_speakers_enabled
Revises: 0037_api_key_client_id
Create Date: 2026-11-29

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# NOTE: keep this at or under 32 chars — see 0002_conflict_resolution.py.
revision: str = "0038_user_speakers_enabled"
down_revision: Union[str, None] = "0037_api_key_client_id"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("speakers_enabled", sa.Boolean(), nullable=False, server_default=sa.false()),
    )


def downgrade() -> None:
    # batch mode: SQLite cannot drop a column in place on older versions.
    with op.batch_alter_table("users") as batch:
        batch.drop_column("speakers_enabled")
