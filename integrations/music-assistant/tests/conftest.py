"""Shared fixtures: a fake Tandem server and an aiohttp session pointed at it."""

from __future__ import annotations

import sys
from collections.abc import AsyncIterator
from pathlib import Path

import aiohttp
import pytest
from aiohttp.test_utils import TestServer

from fake_tandem import API_KEY, FakeTandem

TESTS_DIR = Path(__file__).parent

# Music Assistant is not on PyPI, so the glue tests run against tests/ma_stub, a
# minimal copy of the server classes the provider touches. A real install wins.
try:
    import music_assistant  # noqa: F401
except ImportError:
    sys.path.insert(0, str(TESTS_DIR / "ma_stub"))


@pytest.fixture
def tandem() -> FakeTandem:
    return FakeTandem()


@pytest.fixture
async def tandem_server(tandem: FakeTandem) -> AsyncIterator[TestServer]:
    server = TestServer(tandem.app())
    await server.start_server()
    try:
        yield server
    finally:
        await server.close()


@pytest.fixture
def base_url(tandem_server: TestServer) -> str:
    return str(tandem_server.make_url("")).rstrip("/")


@pytest.fixture
async def http_session() -> AsyncIterator[aiohttp.ClientSession]:
    async with aiohttp.ClientSession() as session:
        yield session


@pytest.fixture
def api_key() -> str:
    return API_KEY
