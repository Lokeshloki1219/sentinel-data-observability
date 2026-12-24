import json

from fastapi.routing import APIRoute

from sentinel.observability.store import SentinelStore
from sentinel.schemas import AuditEvent
from sentinel.web.server import CSP

PW = "correct horse battery"
POST = {"Origin": "http://localhost", "X-Sentinel": "1"}


def _link(client):
    return client.app.state.accounts.new_link_key()


def test_every_api_route_needs_a_session(make_client):
    client = make_client()
    paths = [(r.path, m) for r in client.app.routes if isinstance(r, APIRoute) and r.path.startswith("/api/")
             and r.path != "/api/sign-in" for m in r.methods]
    assert {"/api/me", "/api/sign-out", "/api/me/name"} <= {p for p, _ in paths}
    for path, method in paths:
        res = client.request(method, path, headers=POST)
        assert res.status_code == 401 and res.json() == {"error": "Sign in first."}, (method, path)


def test_key_link_redirects_and_sets_cookie(make_client):
    client = make_client()
    key = _link(client)
    res = client.get("/", params={"key": key}, follow_redirects=False)
    assert res.status_code == 302 and res.headers["location"] == "/" and "key=" not in res.headers["location"]
    cookie = res.headers["set-cookie"]
    assert "sentinel_session=" in cookie and "HttpOnly" in cookie and "samesite=strict" in cookie.lower()
    assert res.headers["referrer-policy"] == "no-referrer"
    assert client.get("/api/me").json() == {"name": None, "mode": "link"}


def test_wrong_or_old_key_gets_nothing(make_client):
    client = make_client()
    old = _link(client)
    new = _link(client)
    for key in ("nope", old, ""):
        res = client.get("/", params={"key": key}, follow_redirects=False)
        assert res.status_code == 403 and "set-cookie" not in res.headers and "error" in res.json()
    assert client.get("/", params={"key": new}, follow_redirects=False).status_code == 302


def test_link_stops_once_an_account_exists(make_client):
    client = make_client()
    key = _link(client)
    client.app.state.accounts.add_user("ana", PW)
    assert client.get("/", params={"key": key}, follow_redirects=False).status_code == 403


def test_sign_in_makes_a_new_session_id(make_client):
    client = make_client()
    accounts = client.app.state.accounts
    accounts.add_user("ana", PW)
    before = accounts.new_session("ana", "accounts")  # a session id the browser already holds
    res = client.post("/api/sign-in", json={"name": "ana", "password": PW},
                      headers={**POST, "Cookie": f"sentinel_session={before}"})
    after = res.cookies["sentinel_session"]
    assert res.status_code == 200 and res.json() == {"name": "ana"} and after != before
    assert accounts.session(before) is None and accounts.session(after).name == "ana"
    assert client.get("/api/me").json() == {"name": "ana", "mode": "accounts"}
    assert client.post("/api/sign-out", headers=POST).status_code == 200
    assert client.get("/api/me").status_code == 401


def test_cookie_secure_with_public_url(make_client):
    client = make_client(public_url="https://s.example")
    client.app.state.accounts.add_user("ana", PW)
    res = client.post("/api/sign-in", json={"name": "ana", "password": PW},
                      headers={"Origin": "https://s.example", "X-Sentinel": "1"})
    cookie = res.headers["set-cookie"]
    assert cookie.startswith("__Host-sentinel_session=") and "Secure" in cookie and "Path=/" in cookie


def test_wrong_host_origin_or_header_is_403(app_client):
    assert app_client.get("/api/me", headers={"Host": "evil.example"}).status_code == 403
    assert app_client.post("/api/sign-out", headers={"Origin": "http://evil.example"}).status_code == 403
    assert app_client.post("/api/sign-out", headers={"X-Sentinel": "0"}).status_code == 403
    assert app_client.post("/api/sign-out", headers={"Origin": ""}).status_code == 403
    on_8000 = {"Host": "localhost:8000"}  # same host, another port is another origin
    assert app_client.post("/api/sign-out", headers={**on_8000, "Origin": "http://localhost:9999"}).status_code == 403
    assert app_client.post("/api/sign-out", headers={**on_8000, "Origin": "http://localhost"}).status_code == 403
    assert app_client.post("/api/sign-out", headers={**on_8000, "Origin": "https://localhost:8000"}).status_code == 403
    assert app_client.post("/api/sign-out").status_code == 200  # the client's default headers are right


def test_origin_forms_that_match(app_client):
    assert app_client.post("/api/sign-out", headers={"Origin": "HTTP://LOCALHOST:80"}).status_code == 200
    app_client.cookies.set(app_client.app.state.cookie_name, app_client.app.state.accounts.new_session(None, "link"))
    ok = {"Host": "localhost:8000", "Origin": "http://localhost:8000"}
    assert app_client.post("/api/sign-out", headers=ok).status_code == 200


def test_sign_in_422_does_not_echo_password(make_client):
    res = make_client().post("/api/sign-in", json={"name": 5, "password": "hunter2hunter2"}, headers=POST)
    assert res.status_code == 422 and "hunter2" not in res.text and res.json() == {"error": "Invalid fields: name"}


def test_lone_surrogates_are_a_failed_sign_in_not_a_500(make_client):
    client = make_client()
    client.app.state.accounts.add_user("ana", PW)
    for body in ({"name": "ana", "password": "\ud800"}, {"name": "\ud800", "password": PW}):
        raw = json.dumps(body)  # ensure_ascii keeps the lone surrogate as an escape
        res = client.post("/api/sign-in", content=raw, headers={**POST, "Content-Type": "application/json"})
        assert res.status_code in (401, 422) and list(res.json()) == ["error"]
    assert client.get("/?key=%ED%A0%80", follow_redirects=False).status_code == 403


def test_unknown_and_known_names_same_message(make_client):
    client = make_client()
    client.app.state.accounts.add_user("ana", PW)
    a = client.post("/api/sign-in", json={"name": "ana", "password": "wrong password!!"}, headers=POST)
    b = client.post("/api/sign-in", json={"name": "nobody", "password": "wrong password!!"}, headers=POST)
    assert a.status_code == b.status_code == 401 and a.json() == b.json()


def test_link_session_sets_its_name(app_client):
    assert app_client.post("/api/me/name", json={"name": "Bad Name"}).json() == {
        "error": "Use 1-64 lowercase letters, digits, dot, dash or underscore."}
    assert app_client.post("/api/me/name", json={"name": "ana"}).json() == {"name": "ana"}
    assert app_client.get("/api/me").json() == {"name": "ana", "mode": "link"}


def test_security_headers_present(app_client):
    res = app_client.get("/api/me")
    assert res.headers["content-security-policy"] == CSP and "frame-ancestors 'none'" in CSP
    assert res.headers["cache-control"] == "no-store" and res.headers["referrer-policy"] == "no-referrer"
    assert app_client.get("/nowhere").headers["content-security-policy"] == CSP  # also on errors
    assert app_client.get("/api/me", headers={"Host": "evil.example"}).headers["content-security-policy"] == CSP


def test_static_never_leaves_its_folder(make_client, tmp_path):
    static = tmp_path / "site" / "static"
    static.mkdir(parents=True)
    (static / "index.html").write_text("<p>spa</p>")
    (static / "app.js").write_text("js")
    (tmp_path / "site" / "secret.txt").write_text("SECRET")
    client = make_client(static_dir=static)
    assert client.get("/").text == "<p>spa</p>" and client.get("/app.js").text == "js"
    assert client.get("/some/page").text == "<p>spa</p>"
    for url in ("/..%2f..%2fpyproject.toml", "/../pyproject.toml", "/..%2fsecret.txt", "/%2e%2e/secret.txt"):
        res = client.get(url)
        assert "SECRET" not in res.text and "[project]" not in res.text
    assert client.get("/api/unknown").status_code == 404


def test_failed_sign_ins_are_audited(make_client, store_url):
    client = make_client()
    accounts = client.app.state.accounts
    accounts.add_user("ana", PW)
    accounts.flush_events(SentinelStore(":memory:"))  # drop the account-setup entries
    client.post("/api/sign-in", json={"name": "ana", "password": "wrong password!!"}, headers=POST)
    store = SentinelStore(store_url)
    try:
        assert accounts.flush_events(store) == 1
        (row,) = [r for r in store.get_audit_chain() if AuditEvent.sign_in_failed.value in r["detail"]]
        assert "wrong password" not in row["detail"] and "ana" in row["detail"]
    finally:
        store.close()


def test_crashes_and_bad_hosts_still_carry_security_headers(make_client, caplog):
    from fastapi.testclient import TestClient

    app = make_client().app

    @app.get("/api/boom")
    async def boom():
        raise RuntimeError("secret detail")

    app.router.routes.insert(0, app.router.routes.pop())  # ahead of the catch-all page route

    client = TestClient(app, base_url="http://localhost", raise_server_exceptions=False)
    res = client.get("/api/boom?key=secretvalue")
    assert res.status_code == 500 and res.json() == {"error": "Something went wrong."} and "secret" not in res.text
    assert res.headers["content-security-policy"] == CSP and res.headers["referrer-policy"] == "no-referrer"
    assert res.headers["cache-control"] == "no-store"
    bad = client.get("/api/me", headers={"Host": "["})
    assert bad.status_code == 403 and bad.headers["content-security-policy"] == CSP
    (record,) = [r for r in caplog.records if r.levelname == "ERROR" and r.exc_info]
    assert isinstance(record.exc_info[1], RuntimeError) and "/api/boom" in caplog.text
    assert "secretvalue" not in caplog.text


def test_key_on_any_page_redirects_or_is_refused(make_client):
    client = make_client()
    key = _link(client)
    res = client.get("/index.html", params={"key": key}, follow_redirects=False)
    assert res.status_code == 302 and res.headers["location"] == "/"
    assert "sentinel_session=" in res.headers["set-cookie"]
    bad = client.get("/anything", params={"key": "bad"}, follow_redirects=False)
    assert bad.status_code == 403 and "set-cookie" not in bad.headers


def _audit(store_url, accounts, event):
    store = SentinelStore(store_url)
    try:
        accounts.flush_events(store)
        return [r["detail"] for r in store.get_audit_chain() if event.value in r["detail"]]
    finally:
        store.close()


def test_successful_sign_in_is_audited_with_the_account_name(make_client, store_url):
    client = make_client()
    accounts = client.app.state.accounts
    accounts.add_user("ana", PW)
    accounts.flush_events(SentinelStore(":memory:"))
    assert client.post("/api/sign-in", json={"name": "ana", "password": PW}, headers=POST).status_code == 200
    (detail,) = _audit(store_url, accounts, AuditEvent.signed_in)
    assert "ana" in detail


def test_a_typed_non_account_name_never_reaches_the_audit_log(make_client, store_url):
    client = make_client()
    accounts = client.app.state.accounts
    accounts.add_user("ana", PW)
    for typed in ("Hunter2 My Real Password!", "ana"):
        client.post("/api/sign-in", json={"name": typed, "password": "wrong password!!"}, headers=POST)
    rows = _audit(store_url, accounts, AuditEvent.sign_in_failed)
    assert len(rows) == 1 and "Hunter2" not in rows[0] and '"count":2' in rows[0] and "ana" in rows[0]


def test_sign_in_floods_stay_bounded(make_client, store_url):
    client = make_client()
    accounts = client.app.state.accounts
    accounts.add_user("ana", PW)
    accounts.flush_events(SentinelStore(":memory:"))
    big = client.post("/api/sign-in", json={"name": "x" * 65, "password": "p"}, headers=POST)
    assert big.status_code == 422 and "xxxx" not in big.text
    for _ in range(30):
        accounts.record_sign_in_failure("nobody", "1.2.3.4")
    assert len(accounts._pending) == 1
    for i in range(7):
        accounts.record_event(AuditEvent.mode_changed, {"i": i})
    assert accounts.flush_events(SentinelStore(":memory:"), limit=3) == 3


def test_rotating_hosts_stay_under_the_cap_and_names_are_summarised(make_client, store_url):
    accounts = make_client().app.state.accounts
    for n in ("ana", "bob", "cy", "di", "ed"):
        accounts.add_user(n, PW)
    accounts.flush_events(SentinelStore(":memory:"))
    for i in range(1500):
        accounts.record_sign_in_failure("not an account", f"2001:db8::{i}")
    assert len(accounts._pending) <= 1001 and accounts._pending["(other clients)"]["count"] == 500
    accounts._pending.clear()
    for n in ("ana", "bob", "cy", "di", "ed", "ed", "junk!"):
        accounts.record_sign_in_failure(n, "1.1.1.1")
    store = SentinelStore(store_url)
    try:
        assert accounts.flush_events(store) == 1
        (row,) = [r["detail"] for r in store.get_audit_chain() if AuditEvent.sign_in_failed.value in r["detail"]]
        assert "ana, bob, cy (+2)" in row and "junk" not in row and '"count":7' in row
    finally:
        store.close()


def test_passwords_sent_at_the_same_time_do_not_skip_the_wait(make_client):
    import asyncio

    import httpx
    app = make_client().app
    app.state.accounts.add_user("ana", PW)
    app.state.accounts.add_user("bob", PW)

    async def go():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://localhost", headers=POST) as c:
            def try_(name, password):
                return c.post("/api/sign-in", json={"name": name, "password": password})
            together = await asyncio.gather(*[try_("ana", f"wrong guess {i:04}") for i in range(20)], try_("bob", PW))
            return [r.status_code for r in together], (await try_("ana", PW)).status_code
    (*guesses, bob), after = asyncio.run(go())
    assert sorted(guesses) == [401] + [429] * 19  # one try at a time for one name and address
    assert bob == 200 and after == 200            # others, and the next single try, still get in
