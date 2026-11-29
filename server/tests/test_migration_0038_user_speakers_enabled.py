"""Migration 0038 adds `users.speakers_enabled` (Play on speaker, per user).

Off for everyone: the column is NOT NULL with a false server default, so every
existing account comes out of the upgrade disabled and has to opt in.
"""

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
    return {c["name"]: c for c in sa.inspect(conn).get_columns("users")}


def test_revision_chain_and_length():
    m = _load("0038_user_speakers_enabled.py")
    assert m.revision == "0038_user_speakers_enabled"
    assert m.down_revision == "0037_api_key_client_id"
    assert len(m.revision) <= 32


def test_upgrade_leaves_existing_users_disabled_and_downgrade_removes_it():
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        conn.execute(sa.text("CREATE TABLE users (id INTEGER PRIMARY KEY, username VARCHAR(50))"))
        conn.execute(sa.text("INSERT INTO users (id, username) VALUES (1, 'axis'), (2, 'bartleby')"))
        m = _load("0038_user_speakers_enabled.py")

        _run(m.upgrade, conn)
        col = _columns(conn)["speakers_enabled"]
        assert col["nullable"] is False
        values = conn.execute(sa.text("SELECT speakers_enabled FROM users ORDER BY id")).scalars().all()
        assert [bool(v) for v in values] == [False, False]
        # A raw insert that does not name the column is off too.
        conn.execute(sa.text("INSERT INTO users (id, username) VALUES (3, 'copyist')"))
        assert not conn.execute(sa.text("SELECT speakers_enabled FROM users WHERE id = 3")).scalar_one()

        _run(m.downgrade, conn)
        assert "speakers_enabled" not in _columns(conn)


def test_the_model_defaults_to_off():
    from models.user import User

    col = User.__table__.c.speakers_enabled
    assert col.nullable is False
    assert col.server_default is not None
    assert col.default.arg is False
