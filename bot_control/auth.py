"""Sign-in for the app on a server: one company, one password. The chat opens our page, the person types
the password, the chat gets a token. This is the standard MCP sign-in (OAuth 2.1), so Claude and ChatGPT need nothing extra."""
from __future__ import annotations

import hashlib
import hmac
import html
import json
import os
import secrets
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from mcp.server.auth.provider import (AccessToken, AuthorizationCode, AuthorizationParams, AuthorizeError, RefreshToken,
                                      RegistrationError, construct_redirect_uri)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from starlette.requests import Request
from starlette.responses import HTMLResponse, RedirectResponse, Response

SCOPE = "bot"
HOUR, DAY = 3600, 86400
LOOPBACK = ("localhost", "127.0.0.1", "[::1]", "::1")

PAGE = """<!DOCTYPE html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Sales Bot Control</title><style>
:root{{color-scheme:light dark}}body{{margin:0;min-height:100vh;display:grid;place-items:center;font:15px/1.5 system-ui,sans-serif}}
form{{width:min(340px,calc(100vw - 32px))}}h1{{font-size:20px;margin:0 0 6px}}p{{margin:0 0 16px;opacity:.75}}.bad{{color:#dc2626;opacity:1}}
input,button{{width:100%;box-sizing:border-box;min-height:44px;border-radius:8px;border:1px solid #8886;padding:0 12px;font:inherit}}
button{{margin-top:10px;background:CanvasText;color:Canvas;font-weight:500;cursor:pointer}}</style>
<form method="post"><h1>Sales Bot Control</h1><p><b>{host}</b> wants to connect to your sales bot.</p>{problem}
<input type="password" name="password" aria-label="Password" placeholder="Password" autocomplete="current-password" autofocus required>
<button>Connect</button></form></html>"""


def hashed(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


class Gate:
    """The OAuth provider the MCP SDK asks. Only hashes of tokens reach the disk."""

    def __init__(self, path: Path, password: str, url: str, chats: list[str], now=time.time):
        if len(password) < 12:
            raise SystemExit("BOT_CONTROL_PASSWORD must be at least 12 characters long.")
        parts = urlsplit(url)
        if not parts.hostname or (parts.scheme != "https" and parts.hostname not in LOOPBACK) or parts.path.strip("/"):
            raise SystemExit("BOT_CONTROL_URL must look like https://bot.example.com, without a path.")
        self.path, self.url, self.chats, self.now = path, url.rstrip("/"), chats, now
        self.resource = self.url + "/mcp"
        self.newcomers: dict[str, OAuthClientInformationFull] = {}  # registered, but nobody has signed in yet
        self.tickets: dict[str, tuple[str, AuthorizationParams, float]] = {}  # open sign-in pages
        self.codes: dict[str, AuthorizationCode] = {}
        self.misses: deque[float] = deque()
        saved = json.loads(path.read_text("utf-8")) if path.exists() else {}
        salt = saved.get("salt") or secrets.token_hex(16)
        self.lock = self.stretch(password, salt)
        if saved.get("lock") != self.lock:
            saved = {}  # a new password signs everyone out
        self.data = {"clients": {}, "access": {}, "refresh": {}, **saved, "salt": salt, "lock": self.lock}
        self.save()

    @staticmethod
    def stretch(password: str, salt: str) -> str:
        return hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2 ** 14, r=8, p=1).hex()

    def settings(self) -> AuthSettings:
        return AuthSettings(issuer_url=self.url, resource_server_url=self.resource, validate_token_resource=True,
                            required_scopes=[SCOPE], revocation_options=RevocationOptions(enabled=True),
                            client_registration_options=ClientRegistrationOptions(enabled=True, default_scopes=[SCOPE]))

    def save(self):
        now = self.now()
        for kind in ("access", "refresh"):
            self.data[kind] = {k: x for k, x in self.data[kind].items() if x["expires_at"] > now}
        used = {x["client_id"] for x in self.data["refresh"].values()}
        self.data["clients"] = {k: x for k, x in self.data["clients"].items() if k in used}
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(".auth.tmp")
        with open(os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
            json.dump(self.data, file)
        os.replace(part, self.path)

    # --- chats introduce themselves ---

    def welcome(self, uri) -> bool:
        """Only known chats: otherwise a stranger could send the manager a sign-in link that hands the token to the stranger."""
        parts = urlsplit(str(uri))
        return (parts.scheme == "https" and parts.hostname in self.chats) or (parts.scheme == "http" and parts.hostname in LOOPBACK)

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        saved = self.data["clients"].get(client_id)
        return OAuthClientInformationFull.model_validate(saved) if saved else self.newcomers.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        if not client_info.redirect_uris or not all(self.welcome(x) for x in client_info.redirect_uris):
            raise RegistrationError("invalid_redirect_uri", "This chat is not in the chats list of settings.toml.")
        client_info.scope = " ".join(dict.fromkeys([SCOPE, *(client_info.scope or "").split()]))
        while len(self.newcomers) >= 500:  # anyone can knock, so the queue has a limit
            self.newcomers.pop(next(iter(self.newcomers)))
        self.newcomers[client_info.client_id] = client_info

    # --- the person signs in ---

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        if params.resource and params.resource.rstrip("/") not in (self.resource, self.url):
            raise AuthorizeError("invalid_target", "This server can't issue tokens for another address.")
        self.tickets = {k: x for k, x in list(self.tickets.items())[-500:] if x[2] > self.now()}
        ticket = secrets.token_urlsafe(32)
        self.tickets[ticket] = (client.client_id, params, self.now() + 600)
        return f"{self.url}/login?ticket={ticket}"

    async def login(self, request: Request) -> Response:
        ticket = request.query_params.get("ticket", "")
        client_id, params, until = self.tickets.get(ticket, (None, None, 0))
        client = await self.get_client(client_id) if client_id and until > self.now() else None
        if not client:
            return self.page("Sales Bot Control", "This page has expired. Go back to the chat and connect again.", 400)
        host = urlsplit(str(params.redirect_uri)).netloc
        if request.method == "GET":
            return self.page(host)
        while self.misses and self.misses[0] < self.now() - 900:
            self.misses.popleft()
        if len(self.misses) >= 10:
            return self.page(host, "Too many wrong passwords. Try again in 15 minutes.", 429)
        given = str((await request.form()).get("password", ""))[:200]
        if not hmac.compare_digest(self.stretch(given, self.data["salt"]), self.lock):
            self.misses.append(self.now())
            return self.page(host, "Wrong password.", 403)
        del self.tickets[ticket]
        code = secrets.token_urlsafe(32)
        self.codes = {k: x for k, x in self.codes.items() if x.expires_at > self.now()}
        self.codes[code] = AuthorizationCode(
            code=code, scopes=[SCOPE], expires_at=self.now() + 300, client_id=client_id, code_challenge=params.code_challenge,
            redirect_uri=params.redirect_uri, redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly, resource=self.resource)
        return RedirectResponse(construct_redirect_uri(str(params.redirect_uri), code=code, state=params.state), 302, {"Cache-Control": "no-store"})

    @staticmethod
    def page(host: str, problem: str = "", status: int = 200) -> HTMLResponse:
        body = PAGE.format(host=html.escape(host), problem=f'<p class="bad" role="alert">{html.escape(problem)}</p>' if problem else "")
        return HTMLResponse(body, status, {"Cache-Control": "no-store", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
                                           "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"})

    # --- tokens ---

    def issue(self, client: OAuthClientInformationFull) -> OAuthToken:
        access, refresh, now = secrets.token_urlsafe(32), secrets.token_urlsafe(32), int(self.now())
        self.newcomers.pop(client.client_id, None)
        self.data["clients"][client.client_id] = client.model_dump(mode="json", exclude_none=True)
        card = {"client_id": client.client_id, "scopes": [SCOPE], "resource": self.resource}
        self.data["access"][hashed(access)] = {**card, "expires_at": now + HOUR}
        self.data["refresh"][hashed(refresh)] = {**card, "expires_at": now + 60 * DAY}
        self.save()
        return OAuthToken(access_token=access, token_type="Bearer", expires_in=HOUR, refresh_token=refresh, scope=SCOPE)

    def look_up(self, kind: str, token: str) -> dict | None:
        card = self.data[kind].get(hashed(token))
        return card if card and card["expires_at"] > self.now() else None

    async def load_authorization_code(self, client: OAuthClientInformationFull, authorization_code: str) -> AuthorizationCode | None:
        code = self.codes.get(authorization_code)
        return code if code and code.client_id == client.client_id else None

    async def exchange_authorization_code(self, client: OAuthClientInformationFull, authorization_code: AuthorizationCode) -> OAuthToken:
        del self.codes[authorization_code.code]  # a code works once
        return self.issue(client)

    async def load_refresh_token(self, client: OAuthClientInformationFull, refresh_token: str) -> RefreshToken | None:
        card = self.look_up("refresh", refresh_token)
        return RefreshToken(token=refresh_token, **card) if card and card["client_id"] == client.client_id else None

    async def exchange_refresh_token(self, client: OAuthClientInformationFull, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        del self.data["refresh"][hashed(refresh_token.token)]
        return self.issue(client)

    async def load_access_token(self, token: str) -> AccessToken | None:
        card = self.look_up("access", token)
        return AccessToken(token=token, **card) if card else None

    async def revoke_token(self, token: AccessToken | RefreshToken) -> None:
        for kind in ("access", "refresh"):  # disconnecting the chat ends all its tokens
            self.data[kind] = {k: x for k, x in self.data[kind].items() if x["client_id"] != token.client_id}
        self.save()
