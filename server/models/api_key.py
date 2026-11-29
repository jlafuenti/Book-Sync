"""
Per-user API keys, shown in the web as "Connected apps" (issue #966).

A key is how a headless client -- a Music Assistant provider, a script -- that
cannot do the interactive login authenticates as one user. It is sent as
``Authorization: Bearer tandem_...`` and reaches only the short list of routes
in ``routers.auth.API_KEY_ALLOWED_ROUTES``: the library read, audio and cover
streaming, and that user's positions. Everything else answers 403.

The row stores no key. ``key_hash`` is the SHA-256 of the whole key, which is
enough because the key is 256 bits of randomness rather than something a person
chose: there is nothing to guess, so a slow hash buys nothing and would cost a
bcrypt verify on every audio range request. A leaked copy of this table cannot
be turned back into a working key.

``token_version`` is the user's value when the key was made. A key whose value
no longer matches is dead, so password change, admin reset and
``logout-all`` -- the account-wide kill switch -- end every key as well as every
session. A per-device ``logout`` does not touch it.
"""

from datetime import datetime
from typing import Optional

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from database import Base
from utils import utcnow


class ApiKey(Base):
    """One API key of one user."""

    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    # CASCADE at the database level, and deliberately no ORM relationship: the
    # same decision, and the same reasoning, as `refresh_tokens` -- deleting an
    # account must not be blocked by its keys, and a key must never outlive the
    # user it authenticates.
    user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # What the user called it ("Music Assistant in the kitchen").
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    # The first characters of the key, for telling keys apart in a list. Not
    # secret: it is the fixed `tandem_` plus a few random characters.
    key_prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    # SHA-256 hex of the whole key. The lookup is by this column alone.
    key_hash: Mapped[str] = mapped_column(
        String(64), unique=True, nullable=False, index=True
    )
    token_version: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime, default=utcnow, nullable=False
    )
    # Written at most every few minutes, not on every request: an audio stream
    # is a run of range requests, and each one would otherwise be a write.
    last_used_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    # Revoked keys are kept, not deleted, so the audit trail's "key 7" still
    # names a row.
    revoked_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # Chosen when the key is made (issue #966): NULL never expires. A key past
    # this is refused like a revoked one, but stays listed so its owner can see
    # why an app stopped working.
    expires_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)

    # The `device_id` the client using this key last named on a position write
    # ("music-assistant:<provider instance id>" for the Music Assistant
    # provider). A position record only remembers its *last* writer, so this
    # is what still says, after a phone has written since, which Music
    # Assistant provider instance belongs to this account ("Play on speaker",
    # services/music_assistant.linked_instance_ids). Client-supplied, so it is
    # a hint about the key's own account and never grants anything by itself.
    client_id: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)

    def __repr__(self) -> str:
        return (
            f"<ApiKey(id={self.id}, user={self.user_id}, name={self.name!r}, "
            f"revoked={self.revoked_at is not None})>"
        )
