"""The whole sign-in, the way a chat goes through it: registration, the password page, tokens, a call to the server."""
import asyncio
import base64
import hashlib
from urllib.parse import parse_qs, urlsplit

import httpx2 as httpx  # comes with mcp
import pytest
from mcp.server.transport_security import TransportSecuritySettings

from bot_control.auth import Gate
from bot_control.engine import Engine
from bot_control.server import build
from tests.test_engine import CONFIG, fake

URL, BACK, PASSWORD = "https://bot.example.com", "https://claude.ai/api/mcp/auth_callback", "correct horse battery"
VERIFIER = "v" * 50
CHALLENGE = base64.urlsafe_b64encode(hashlib.sha256(VERIFIER.encode()).digest()).rstrip(b"=").decode()
HELLO = {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {
    "protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}


def visit(tmp_path, scenario, now=lambda: 1_800_000_000.0, password=PASSWORD):
    async def work():
        gate = Gate(tmp_path / "state.auth", password, URL, CONFIG["server"]["chats"], now)
        app = build(Engine(CONFIG, fake()), "panel-secret", gate).streamable_http_app(
            stateless_http=True, host="0.0.0.0", transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False))
        async with app.router.lifespan_context(app), httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=URL) as web:
            return await scenario(web, gate)
    return asyncio.run(work())


async def register(web, back=BACK):
    return await web.post("/register", json={"redirect_uris": [back], "token_endpoint_auth_method": "none",
                                             "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]})


async def open_page(web, client_id, **extra):
    asked = await web.get("/authorize", params={"client_id": client_id, "redirect_uri": BACK, "response_type": "code", "state": "s1",
                                                "code_challenge": CHALLENGE, "code_challenge_method": "S256", "resource": URL + "/mcp", **extra})
    return asked.headers["location"]


async def sign_in(web, password=PASSWORD):
    client_id = (await register(web)).json()["client_id"]
    back = await web.post(await open_page(web, client_id), data={"password": password})
    got = parse_qs(urlsplit(back.headers["location"]).query)
    assert back.headers["location"].startswith(BACK) and got["state"] == ["s1"]
    form = {"grant_type": "authorization_code", "client_id": client_id, "code": got["code"][0], "redirect_uri": BACK, "code_verifier": VERIFIER}
    return form, (await web.post("/token", data=form)).json()


async def hello(web, token=None):
    headers = {"Accept": "application/json, text/event-stream", **({"Authorization": f"Bearer {token}"} if token else {})}
    return await web.post("/mcp", json=HELLO, headers=headers)


def test_chat_signs_in_and_refreshes(tmp_path):
    async def scenario(web, gate):
        closed = await hello(web)
        assert closed.status_code == 401
        card = (await web.get(closed.headers["www-authenticate"].split('resource_metadata="')[1].split('"')[0])).json()
        assert card["resource"] == URL + "/mcp" and card["authorization_servers"] == [URL]
        about = (await web.get("/.well-known/oauth-authorization-server")).json()
        assert about["issuer"] == URL and about["registration_endpoint"] and "S256" in about["code_challenge_methods_supported"]

        form, tokens = await sign_in(web)
        opened = await hello(web, tokens["access_token"])
        assert opened.status_code == 200 and "Sales Bot Control" in opened.text
        assert (await web.post("/token", data=form)).status_code == 400  # a code works once
        again = {"grant_type": "refresh_token", "client_id": form["client_id"], "refresh_token": tokens["refresh_token"]}
        fresh = await web.post("/token", data=again)
        assert (await hello(web, fresh.json()["access_token"])).status_code == 200
        assert (await web.post("/token", data=again)).json()["error"] == "invalid_grant"  # so does a refresh token
        disk = (tmp_path / "state.auth").read_text()
        assert not any(x in disk for x in (PASSWORD, tokens["access_token"], fresh.json()["refresh_token"]))
        return fresh.json()["access_token"]

    token = visit(tmp_path, scenario)
    status = lambda **kw: visit(tmp_path, lambda web, gate: hello(web, token), **kw).status_code
    assert status() == 200  # a restart doesn't sign anyone out
    assert status(now=lambda: 1_800_000_000.0 + 3601) == 401
    assert status(password="another long password") == 401  # a new password does


def test_strangers_stay_out(tmp_path):
    async def scenario(web, gate):
        for back in ("https://evil.example/cb", "https://claude.ai.evil.example/cb", "http://claude.ai/cb"):
            assert (await register(web, back)).status_code == 400
        client_id = (await register(web)).json()["client_id"]
        assert "error=invalid_target" in await open_page(web, client_id, resource="https://other.example/mcp")
        page = await open_page(web, client_id)
        shown = await web.get(page)
        assert "<b>claude.ai</b>" in shown.text and shown.headers["x-frame-options"] == "DENY"
        assert (await web.get("/login?ticket=made-up")).status_code == 400
        for _ in range(10):
            assert (await web.post(page, data={"password": "guess"})).status_code == 403
        assert (await web.post(page, data={"password": PASSWORD})).status_code == 429  # even the right one has to wait
    visit(tmp_path, scenario)


def test_server_refuses_weak_settings(tmp_path):
    for password, url in (("short", URL), (PASSWORD, "http://bot.example.com"), (PASSWORD, URL + "/bot")):
        with pytest.raises(SystemExit):
            Gate(tmp_path / "x.auth", password, url, [])
