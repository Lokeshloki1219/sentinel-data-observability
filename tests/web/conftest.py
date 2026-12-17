import os
import uuid

import pytest
from fastapi.testclient import TestClient

from sentinel.intent.parser import load_intent
from sentinel.memory.store import MemoryStore
from sentinel.observability.store import SentinelStore
from sentinel.web.server import WebSettings, create_app
from tests.helpers import seed_incident

PG = os.getenv("SENTINEL_TEST_PG_URL", "")


def _schema(name: str, drop: bool = False) -> None:
    import psycopg
    with psycopg.connect(PG, autocommit=True) as con:
        con.execute(f'DROP SCHEMA "{name}" CASCADE' if drop else f'CREATE SCHEMA "{name}"')


@pytest.fixture(params=["duckdb"] + (["postgres"] if PG else []))
def store_url(request, tmp_path):
    if request.param == "duckdb":
        yield str(tmp_path / "s.duckdb")
        return
    name = "t_" + uuid.uuid4().hex[:10]
    _schema(name)
    yield f"{PG}{'&' if '?' in PG else '?'}options=-csearch_path%3D{name}"
    _schema(name, drop=True)


@pytest.fixture
def seeded(store_url, tmp_path):
    """(incident, run_id) from a seeded row_drop fault, left in the store."""
    store = SentinelStore(store_url)
    try:
        return seed_incident(store, MemoryStore(str(tmp_path / "chroma")), load_intent("transactions"))
    finally:
        store.close()


@pytest.fixture
def make_client(tmp_path, store_url):
    """A client with Host: localhost and no session; settings_overrides replace WebSettings fields."""
    def make(**settings_overrides):
        fields = dict(accounts_path=tmp_path / "web-users.sqlite", db_url=store_url, static_dir=None)
        fields.update(settings_overrides)
        return TestClient(create_app(WebSettings(**fields)), base_url="http://localhost")
    return make


@pytest.fixture
def app_client(make_client):
    """Signed in through the private link, sending the Origin and X-Sentinel headers every POST needs."""
    client = make_client()
    accounts = client.app.state.accounts
    client.cookies.set(client.app.state.cookie_name, accounts.new_session(None, "link"))
    client.headers.update({"Origin": "http://localhost", "X-Sentinel": "1"})
    return client
