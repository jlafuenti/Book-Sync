"""
An API key reaches the allow-list and nothing else, across the whole app (#966).

The allow-list in ``routers.auth.API_KEY_ALLOWED_ROUTES`` is fail-closed: a key
is refused on any route that is not on it. This walks every route the real app
serves and sends a key to each authenticated one that is not on the list, so a
route added later is denied by default and this test says so if it is not.

Routes that take no credential at all (login, refresh, health, registration
mode) are skipped: a key sent there is never read, and they answer a stranger
the same.
"""

import re

import pytest
import pytest_asyncio
from fastapi.routing import APIRoute, iter_route_contexts
from httpx import ASGITransport, AsyncClient

from config import settings
from routers import auth

SCOPE_DENIED = "api_key_scope"


@pytest.fixture(scope="module", autouse=True)
def _app_data_dir_for_main_import(tmp_path_factory):
    """Importing `main` creates `$APP_DATA_DIR/logs` at module scope; see
    `test_openapi_export.py`."""
    original = settings.app_data_dir
    settings.app_data_dir = str(tmp_path_factory.mktemp("app_data"))
    yield
    settings.app_data_dir = original


def _app():
    pytest.importorskip("audible")  # routers.import_sources needs it
    from main import app

    return app


def _authenticators():
    from routers import files

    return {auth.get_current_user, files.get_user_for_cover, files.get_user_for_audiobook}


def _authenticated(dependant, calls) -> bool:
    for sub in dependant.dependencies:
        if sub.call in calls or _authenticated(sub, calls):
            return True
    return False


def _routes():
    """(method, full path template, APIRoute) for every route the app serves."""
    out = []
    for ctx in iter_route_contexts(_app().routes):
        route = ctx.original_route
        if not isinstance(route, APIRoute):
            continue
        for method in sorted(ctx.methods or ()):
            out.append((method, ctx.path_format, route))
    return out


def _concrete(template: str) -> str:
    return re.sub(r"\{[^}]+\}", "1", template)


@pytest_asyncio.fixture
async def key_client(make_user):
    from database import async_session
    from models.api_key import ApiKey
    from rate_limit import limiter

    user = await make_user(username="sweeper", role="superadmin")
    key = auth.generate_api_key()
    async with async_session() as s:
        s.add(ApiKey(user_id=user.id, name="sweep", key_prefix=key[:12],
                     key_hash=auth.hash_api_key(key), token_version=user.token_version))
        await s.commit()

    limiter.enabled = False
    transport = ASGITransport(app=_app())
    async with AsyncClient(
        transport=transport, base_url="http://test",
        headers={"Authorization": f"Bearer {key}"},
    ) as c:
        yield c


def test_every_allow_listed_route_exists():
    """A renamed route must not leave a dead entry that a later route could
    quietly inherit."""
    served = {(m, p) for m, p, _ in _routes()}
    missing = sorted(auth.API_KEY_ALLOWED_ROUTES - served)
    assert not missing, f"allow-listed but not served: {missing}"


def test_the_sweep_is_not_vacuous():
    calls = _authenticators()
    denied = [r for r in _routes()
              if (r[0], r[1]) not in auth.API_KEY_ALLOWED_ROUTES
              and _authenticated(r[2].dependant, calls)]
    assert len(denied) > 100


async def test_a_key_is_refused_on_every_route_off_the_allow_list(key_client):
    calls = _authenticators()
    wrong = []
    checked = 0
    for method, template, route in _routes():
        if (method, template) in auth.API_KEY_ALLOWED_ROUTES:
            continue
        if not _authenticated(route.dependant, calls):
            continue
        checked += 1
        r = await key_client.request(method, _concrete(template))
        detail = None
        try:
            detail = r.json().get("detail")
        except Exception:
            pass
        if r.status_code != 403 or detail != SCOPE_DENIED:
            wrong.append(f"{method} {template} -> {r.status_code} {detail!r}")
    assert checked > 100
    assert not wrong, "an API key reached routes off the allow-list:\n" + "\n".join(wrong)
