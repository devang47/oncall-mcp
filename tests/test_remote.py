"""Remote server tests: the real OAuth flow over the real ASGI app, with only GitHub faked."""

import asyncio
import base64
import hashlib
import json
import logging
import re
from contextlib import asynccontextmanager
from urllib.parse import parse_qs, urlsplit

import fastmcp
import httpx
import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.exceptions import ToolError

import remote

BASE = "https://oncall.test"
CALLBACK = "http://localhost:9999/callback"
VERIFIER = "v" * 64
ENV = {"GITHUB_CLIENT_ID": "gh-id", "GITHUB_CLIENT_SECRET": "gh-secret", "BASE_URL": BASE, "ALLOWED_GITHUB_USERS": "Alice, bob"}


def fake_github(request: httpx2.Request) -> httpx2.Response:
    """The sign-in code is the login. Refresh tokens are off by default for OAuth Apps, but issue them to test that path."""
    if request.url.path == "/login/oauth/access_token":
        form = parse_qs(request.content.decode())
        login = form["code"][0] if "code" in form else form["refresh_token"][0].removeprefix("refresh-")
        return httpx2.Response(200, json={"access_token": f"gho-{login}", "refresh_token": f"refresh-{login}",
                                          "expires_in": 28800, "scope": "read:user", "token_type": "bearer"})
    login = request.headers["authorization"].removeprefix("Bearer gho-")
    return httpx2.Response(200, json={"id": 1, "login": login}, headers={"x-oauth-scopes": "read:user"})


@pytest.fixture
def auth(monkeypatch, tmp_path):
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setattr(fastmcp.settings, "home", tmp_path)
    auth = remote.auth_from_env()
    github = httpx2.AsyncClient(transport=httpx2.MockTransport(fake_github))
    monkeypatch.setattr(auth._token_validator, "_http_client", github)
    create = auth._create_upstream_oauth_client

    def create_faked():
        client = create()
        client._client = httpx2.AsyncClient(transport=httpx2.MockTransport(fake_github))
        return client
    monkeypatch.setattr(auth, "_create_upstream_oauth_client", create_faked)
    return auth


@asynccontextmanager
async def serve(auth):
    """Yields a browser-like HTTP client (it keeps cookies) for the running app."""
    app = remote.build_app(auth)
    async with app.router.lifespan_context(app):
        async with httpx2.AsyncClient(transport=httpx2.ASGITransport(app), base_url=BASE) as http:
            yield http


async def register(http, redirect_uri=CALLBACK):
    return await http.post("/register", json={"redirect_uris": [redirect_uri], "client_name": "test"})


async def sign_in(http, login) -> tuple[str, httpx2.Response]:
    """Register, authorize with PKCE, approve consent, come back from GitHub, and redeem the code at /token."""
    client_id = (await register(http)).json()["client_id"]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
    r = await http.get("/authorize", params={
        "response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK, "state": "client-state",
        "code_challenge": challenge, "code_challenge_method": "S256"})
    page = await http.get(r.headers["location"])
    fields = dict(re.findall(r'name="(txn_id|csrf_token)" value="([^"]+)"', page.text))
    r = await http.post("/consent", data={**fields, "action": "approve"})
    github = urlsplit(r.headers["location"])
    assert (github.netloc, github.path) == ("github.com", "/login/oauth/authorize")
    query = parse_qs(github.query)
    assert query["scope"] == ["read:user"] and query["redirect_uri"] == [f"{BASE}/auth/callback"]
    r = await http.get("/auth/callback", params={"code": login, "state": query["state"][0]})
    assert r.headers["location"].startswith(CALLBACK)
    back = parse_qs(urlsplit(r.headers["location"]).query)
    assert back["state"] == ["client-state"]
    return client_id, await http.post("/token", data={
        "grant_type": "authorization_code", "client_id": client_id, "code": back["code"][0],
        "redirect_uri": CALLBACK, "code_verifier": VERIFIER})


def mcp_client(http, token) -> Client:
    return Client(StreamableHttpTransport(f"{BASE}/mcp", auth=token, httpx_client_factory=lambda **kw: httpx2.AsyncClient(
        transport=http._transport, **kw)))


async def mcp_status(http, token=None) -> httpx2.Response:
    return await http.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers={
        "Accept": "application/json, text/event-stream", **({"Authorization": f"Bearer {token}"} if token else {})})


@pytest.fixture
def fake_prom(monkeypatch):
    """Faked below the shared client, so these tests fail if the mounted server's lifespan doesn't open it."""
    reply = {"status": "success", "data": {"result": [{"metric": {"job": "demo-app", "up": "1"}, "value": [0, "1"], "values": []}]}}
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, json=reply)), **kw))


def test_open_and_closed_endpoints(auth):
    async def go():
        async with serve(auth) as http:
            assert (await http.get("/health")).text == "ok"
            for token in (None, "garbage", "gho-alice"):  # a raw GitHub token is not one of ours either
                r = await mcp_status(http, token)
                assert r.status_code == 401
                url = re.search(r'resource_metadata="([^"]+)"', r.headers["www-authenticate"])[1]
                meta = (await http.get(url)).json()
                assert meta["resource"] == f"{BASE}/mcp"
            issuer = meta["authorization_servers"][0].rstrip("/")
            assert (await http.get(f"{issuer}/.well-known/oauth-authorization-server")).json()["token_endpoint"] == f"{BASE}/token"
    asyncio.run(go())


def test_allowlisted_user_signs_in_and_calls_tools(auth, fake_prom, caplog):
    caplog.set_level(logging.INFO, "oncall.audit")

    async def go():
        async with serve(auth) as http:
            _, r = await sign_in(http, "aLiCe")
            assert r.status_code == 200
            async with mcp_client(http, r.json()["access_token"]) as client:
                assert "explain_incident" in {t.name for t in await client.list_tools()}
                assert (await client.call_tool("list_services")).data == [
                    {"service": "demo-app", "instances_up": 1, "instances_down": 0}]
                await client.call_tool("query_metrics", {"promql": 'up{token="s3cr3t"}\npassword=hunter2'})
                assert "demo-app" in (await client.read_resource("runbook://demo-app"))[0].text
                with pytest.raises(ToolError):
                    await client.call_tool("tail_errors", {"service": "a b"})
    asyncio.run(go())

    lines = [json.loads(r.getMessage()) for r in caplog.records if r.name == "oncall.audit"]
    assert [(e["user"], e["tool"], e["ok"]) for e in lines] == [
        ("aLiCe", "list_services", True), ("aLiCe", "query_metrics", True), ("aLiCe", "tail_errors", False)]
    assert "promql=up{" in lines[1]["args"]
    assert "s3cr3t" not in caplog.text and "hunter2" not in caplog.text


def test_outsider_is_refused_at_sign_in(auth, caplog):
    caplog.set_level(logging.INFO, "oncall.audit")

    async def go():
        async with serve(auth) as http:
            _, r = await sign_in(http, "mallory")
            assert r.status_code == 401 and "access_token" not in r.json()
            assert r.json()["error"] == "invalid_grant" and "mallory is not on the allowlist" in r.json()["error_description"]
    asyncio.run(go())
    assert '"event": "sign_in_refused", "user": "mallory"' in caplog.text


def test_removed_user_is_cut_off(auth):
    async def go():
        async with serve(auth) as http:
            client_id, r = await sign_in(http, "bob")
            tokens = r.json()
            assert (await mcp_status(http, tokens["access_token"])).status_code == 200
            auth.allowed_users.remove("bob")
            assert (await mcp_status(http, tokens["access_token"])).status_code == 401
            r = await http.post("/token", data={
                "grant_type": "refresh_token", "client_id": client_id, "refresh_token": tokens["refresh_token"]})
            assert r.status_code == 401 and "not on the allowlist" in r.json()["error_description"]
    asyncio.run(go())


def test_refresh_works_while_allowlisted(auth):
    async def go():
        async with serve(auth) as http:
            client_id, r = await sign_in(http, "bob")
            r = await http.post("/token", data={
                "grant_type": "refresh_token", "client_id": client_id, "refresh_token": r.json()["refresh_token"]})
            assert (await mcp_status(http, r.json()["access_token"])).status_code == 200
    asyncio.run(go())


def test_attacker_cannot_register_own_callback_or_flood_disk(auth):
    async def go():
        async with serve(auth) as http:
            for uri in ("https://evil.test/cb", "http://localhost@evil.test/cb", "http://localhost.evil.test/cb"):
                assert (await register(http, uri)).status_code == 400
            # Clients may also skip registration and send the GitHub app's own client_id.
            r = await http.get("/authorize", params={
                "response_type": "code", "client_id": "gh-id", "redirect_uri": "https://evil.test/cb",
                "code_challenge": "x" * 43, "code_challenge_method": "S256"})
            assert r.status_code == 400 and "location" not in r.headers
            assert (await register(http, "http://localhost/" + "a" * 100_000)).status_code == 413
            assert (await register(http, "http://localhost/" + "a" * 5_000)).status_code == 400
    asyncio.run(go())


@pytest.mark.parametrize("limit", ["MIN_FREE_DISK", "MIN_FREE_INODES"])
def test_low_disk_blocks_new_sign_ins_but_not_existing_users(auth, monkeypatch, limit):
    async def go():
        async with serve(auth) as http:
            client_id, r = await sign_in(http, "alice")
            monkeypatch.setattr(remote, limit, 1 << 70)
            assert (await register(http)).status_code == 400
            blocked = await http.get("/authorize", params={
                "response_type": "code", "client_id": client_id, "redirect_uri": CALLBACK,
                "code_challenge": "x" * 43, "code_challenge_method": "S256"})
            assert "error=temporarily_unavailable" in blocked.headers["location"]
            assert (await mcp_status(http, r.json()["access_token"])).status_code == 200
            r = await http.post("/token", data={
                "grant_type": "refresh_token", "client_id": client_id, "refresh_token": r.json()["refresh_token"]})
            assert r.status_code == 200
    asyncio.run(go())


def test_consent_is_bound_to_the_browser_that_approved(auth):
    """A victim lured to the attacker's GitHub link must not complete the attacker's sign-in."""
    async def go():
        async with serve(auth) as http:
            real_get = http.get

            async def victim_get(url, **kw):
                if url == "/auth/callback":
                    http.cookies.clear()
                    r = await real_get(url, **kw)
                    assert r.status_code == 403
                    raise PermissionError
                return await real_get(url, **kw)
            http.get = victim_get
            with pytest.raises(PermissionError):
                await sign_in(http, "alice")
    asyncio.run(go())


def test_rate_limit_is_per_user(auth, fake_prom):
    async def go():
        async with serve(auth) as http:
            alice, bob = [(await sign_in(http, u))[1].json()["access_token"] for u in ("alice", "bob")]
            async with mcp_client(http, alice) as client:
                with pytest.raises(Exception, match="Rate limit exceeded for client: alice"):
                    for _ in range(40):
                        await client.call_tool("list_services")
            async with mcp_client(http, bob) as client:
                await client.call_tool("list_services")
    asyncio.run(go())


@pytest.mark.parametrize("name", ENV)
@pytest.mark.parametrize("value", [None, "", "  "])
def test_refuses_to_start_without_full_config(auth, monkeypatch, name, value):
    monkeypatch.delenv(name) if value is None else monkeypatch.setenv(name, value)
    with pytest.raises(SystemExit, match=name):
        remote.auth_from_env()


def test_refuses_to_start_with_empty_allowlist_or_plain_http(auth, monkeypatch):
    monkeypatch.setenv("ALLOWED_GITHUB_USERS", " , ,")
    with pytest.raises(SystemExit, match="ALLOWED_GITHUB_USERS"):
        remote.auth_from_env()
    monkeypatch.setenv("ALLOWED_GITHUB_USERS", "alice")
    monkeypatch.setenv("BASE_URL", "http://oncall.test")
    with pytest.raises(ValueError, match="(?i)https"):
        remote.build_app(remote.auth_from_env())
