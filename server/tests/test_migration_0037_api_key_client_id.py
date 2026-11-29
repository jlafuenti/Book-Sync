"""Migration 0037 adds `api_keys.client_id` (Play on speaker)."""

import importlib.util
import os

import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations

_VERSIONS = os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "alembic", "versions",
)


def _load(name):
    spec = importlib.util.spec_from_file_location(name[:14], os.path.join(_VERSIONS, name))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _run(fn, conn):
    with Operations.context(MigrationContext.configure(conn)):
        fn()


def _columns(conn):
    return {c["name"]: c for c in sa.inspect(conn).get_columns("api_keys")}


def test_revision_chain_and_length():
    m = _load("0037_api_key_client_id.py")
    assert m.revision == "0037_api_key_client_id"
    assert m.down_revision == "0036_api_keys"
    assert len(m.revision) <= 32


def test_upgrade_adds_a_nullable_column_and_downgrade_removes_it():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY)"))
        _run(_load("0036_api_keys.py").upgrade, conn)
        m = _load("0037_api_key_client_id.py")

        _run(m.upgrade, conn)
        col = _columns(conn)["client_id"]
        assert col["nullable"] is True
        assert col["type"].length == 200

        _run(m.downgrade, conn)
        assert "client_id" not in _columns(conn)
