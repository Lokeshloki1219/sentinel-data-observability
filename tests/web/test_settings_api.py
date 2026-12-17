import pytest

from sentinel.config import config
from sentinel.reasoning.ping import ping_provider, safe_base_url

KEY = "sk-test-FAKEKEY1234"


@pytest.fixture
def llm(monkeypatch):
    monkeypatch.setattr(config, "LLM_PROVIDER", "claude")
    monkeypatch.setattr(config, "LLM_API_KEY", KEY)
    monkeypatch.setattr(config, "LLM_MODEL", "m1")
    monkeypatch.setattr(config, "LLM_BASE_URL", "")


def test_settings_need_sign_in(make_client):
    assert make_client().get("/api/settings/ai").status_code == 401


def test_settings_never_show_key(app_client, llm):
    r = app_client.get("/api/settings/ai")
    assert r.json() == {"provider": "claude", "model": "m1", "base_url": "", "key_set": True}
    for i in range(len(KEY) - 3):
        assert KEY[i:i + 4] not in r.text


def test_base_url_without_credentials(app_client, llm, monkeypatch):
    assert safe_base_url("http://u:p@host:11434/v1?api-key=x#frag") == "http://host:11434/v1"
    assert safe_base_url("") == "" and safe_base_url("http://[bad") == "" and safe_base_url("nonsense") == ""
    monkeypatch.setattr(config, "LLM_BASE_URL", "http://u:p@host:11434/v1?api-key=x")
    assert app_client.get("/api/settings/ai").json()["base_url"] == "http://host:11434/v1"


class _Err(Exception):
    def __init__(self, status=None):
        super().__init__(f"boom {KEY} http://u:p@h/")
        self.status_code = status


class _Timeout(_Err):
    pass


class _ConnectError(_Err):
    pass


class _Client:
    def __init__(self, exc=None):
        self.exc, self.calls = exc, []
        self.models = self

    def retrieve(self, model, **kw):
        self.calls.append(model)
        if self.exc:
            raise self.exc

    get = retrieve


def _use(monkeypatch, client):
    import sentinel.reasoning.ping as ping
    monkeypatch.setattr(ping, "_client_and_model", lambda: (client, "m1"))


@pytest.mark.parametrize("exc,expected", [
    (None, ("works", 200)),
    (_Err(401), ("key_refused", 401)),
    (_Err(403), ("key_refused", 403)),
    (_Err(404), ("model_not_found", 404)),
    (_Err(500), ("error", 500)),
    (_ConnectError(), ("unreachable", None)),
    (_Timeout(), ("timeout", None)),
    (ConnectionError("x"), ("unreachable", None)),
    (TimeoutError("x"), ("timeout", None)),
])
def test_ping_categories(llm, monkeypatch, caplog, exc, expected):
    client = _Client(exc)
    _use(monkeypatch, client)
    with caplog.at_level("DEBUG"):
        assert ping_provider() == expected
    assert KEY not in caplog.text and "u:p" not in caplog.text
    assert client.calls == ["m1"]


def test_ping_no_key_or_no_provider(monkeypatch, llm):
    monkeypatch.setattr(config, "LLM_API_KEY", "")
    monkeypatch.setattr(config, "ANTHROPIC_API_KEY", "")
    assert ping_provider() == ("key_refused", None)  # key required but missing
    monkeypatch.setattr(config, "LLM_PROVIDER", "none")
    assert ping_provider() == ("error", None)  # nothing to test


def test_ping_builds_client_like_the_reporter(monkeypatch, llm):
    import sentinel.reasoning.ping as ping

    class R:
        _client, _model = _Client(), "from-reporter"
    monkeypatch.setattr(ping, "make_reporter", lambda: R)
    assert ping._client_and_model()[1] == "from-reporter"


def test_test_connection_rate_limited(app_client, monkeypatch):
    import sentinel.web.api_settings as mod
    monkeypatch.setattr(mod, "ping_provider", lambda: ("error", None))
    first = app_client.post("/api/settings/ai/test")
    assert first.status_code == 200 and first.json() == {"result": "error", "status": None}  # errors count
    second = app_client.post("/api/settings/ai/test")
    assert second.status_code == 429 and second.json() == {"error": "Try again in a minute."}
    clock = mod.time.monotonic() + 61
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock)
    assert app_client.post("/api/settings/ai/test").status_code == 200


def test_test_connection_needs_sign_in_and_headers(make_client, app_client):
    assert make_client().post("/api/settings/ai/test").status_code == 403  # no Origin/X-Sentinel
    c = make_client()
    c.headers.update({"Origin": "http://localhost", "X-Sentinel": "1"})
    assert c.post("/api/settings/ai/test").status_code == 401
