"""Remember which client an API key is used by

Adds `api_keys.client_id`: the `device_id` the client using a key last named on
a position write. For the Music Assistant provider that is
`music-assistant:<provider instance id>`, and it is what lets "Play on speaker"
tell which provider instance belongs to which account after another device has
written the position since.

Additive DDL only: one nullable column, portable to SQLite as written.

Revision ID: 0037_api_key_client_id
Revises: 0036_api_keys
Create Date: 2026-11-29

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

# NOTE: keep this at or under 32 chars — see 0002_conflict_resolution.py.
revision: str = "0037_api_key_client_id"
down_revision: Union[str, None] = "0036_api_keys"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("client_id", sa.String(length=200), nullable=True))


def downgrade() -> None:
    op.drop_column("api_keys", "client_id")
