"""
Test setup.

* Uses a separate database: DATABASE_URL from .env with "_test" appended to the db name
  (or TEST_DATABASE_URL). It is dropped, recreated and migrated at the start of every run,
  so your development data is never touched.
* Every test starts with empty tables.
* Redis is not needed: tests mint access tokens directly instead of logging in.

Run:  .venv\\Scripts\\python -m pytest
"""
import asyncio
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def _test_database_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        env_file = (ROOT / ".env").read_text(encoding="utf-8")
        match = re.search(r"^DATABASE_URL=(\S+)", env_file, re.MULTILINE)
        if not match:
            raise RuntimeError("DATABASE_URL not found in .env; set TEST_DATABASE_URL")
        base, _, name = match.group(1).rpartition("/")
        url = f"{base}/{name.split('?')[0]}_test"
    if not url.rpartition("/")[2].endswith("_test"):
        raise RuntimeError(f"Refusing to run tests against a database whose name doesn't end in _test: {url}")
    return url


TEST_DATABASE_URL = _test_database_url()
os.environ["DATABASE_URL"] = TEST_DATABASE_URL  # must happen before the app (and its engine) is imported


def _recreate_database() -> None:
    import asyncpg

    server, _, db_name = TEST_DATABASE_URL.replace("postgresql+asyncpg://", "postgresql://").rpartition("/")

    async def run():
        conn = await asyncpg.connect(f"{server}/postgres")
        try:
            await conn.execute(f'DROP DATABASE IF EXISTS "{db_name}" WITH (FORCE)')
            await conn.execute(f'CREATE DATABASE "{db_name}"')
        finally:
            await conn.close()

    asyncio.run(run())


def pytest_sessionstart(session):
    _recreate_database()
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head"],
        cwd=ROOT, env={**os.environ, "DATABASE_URL": TEST_DATABASE_URL}, capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"Migrations failed:\n{result.stdout}\n{result.stderr}")


@pytest.fixture(scope="session")
def app():
    from app.main import app as fastapi_app

    return fastapi_app


@pytest.fixture(scope="session", autouse=True)
async def _engine(app):
    from app.shared.database import engine

    yield engine
    await engine.dispose()


@pytest.fixture(autouse=True)
async def _clean_tables(_engine):
    from sqlalchemy import text

    from app.shared.database import Base

    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    async with _engine.begin() as conn:
        await conn.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
    yield


@pytest.fixture(autouse=True)
def _fast_password_hashing(monkeypatch):
    """Argon2 is deliberately slow; tests never log in with these passwords."""
    monkeypatch.setattr("app.modules.users.service.hash_password", lambda _: "test-hash")


@pytest.fixture
async def client(app):
    import httpx

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c


@pytest.fixture
async def api(client):
    from tests.helpers import Api

    api = Api(client)
    await api.bootstrap_super_admin()
    return api
