"""Migration 0036 adds the per-user `api_keys` table (issue #966)."""

import importlib.util
import os

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

from models.api_key import ApiKey

_MIGRATION = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
    "alembic", "versions", "0036_api_keys.py",
)

_COLUMNS = {
    "id", "user_id", "name", "key_prefix", "key_hash", "token_version",
    "created_at", "last_used_at", "revoked_at", "expires_at",
}


def _load():
    spec = importlib.util.spec_from_file_location("migration_0036", _MIGRATION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(fn, conn):
    with Operations.context(MigrationContext.configure(conn)):
        fn()


def test_revision_chain_and_length():
    m = _load()
    assert m.revision == "0036_api_keys"
    assert m.down_revision == "0035_next_up_dismissals"
    assert len(m.revision) <= 32


def test_upgrade_creates_table_and_indexes_then_downgrade_drops_them():
    m = _load()
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        _run(m.upgrade, conn)
        insp = sa.inspect(conn)
        assert {c["name"] for c in insp.get_columns("api_keys")} == _COLUMNS
        idx = {i["name"]: i for i in insp.get_indexes("api_keys")}
        assert idx["ix_api_keys_key_hash"]["unique"]
        assert idx["ix_api_keys_key_hash"]["column_names"] == ["key_hash"]
        assert not idx["ix_api_keys_user_id"]["unique"]
        fks = insp.get_foreign_keys("api_keys")
        assert fks[0]["referred_table"] == "users"
        assert fks[0]["options"].get("ondelete") == "CASCADE"

        _run(m.downgrade, conn)
        assert "api_keys" not in sa.inspect(conn).get_table_names()


def test_model_matches_migration():
    cols = {c.name: c for c in ApiKey.__table__.columns}
    # `client_id` arrives in 0037 (test_migration_0037_api_key_client_id.py).
    assert set(cols) == _COLUMNS | {"client_id"}
    nullable = {n for n, c in cols.items() if c.nullable}
    assert nullable == {"last_used_at", "revoked_at", "expires_at", "client_id"}
    assert cols["key_hash"].unique and cols["key_hash"].index
    assert cols["key_hash"].type.length == 64
    assert cols["key_prefix"].type.length == 16
    assert cols["name"].type.length == 100
    assert next(iter(cols["user_id"].foreign_keys)).ondelete == "CASCADE"
