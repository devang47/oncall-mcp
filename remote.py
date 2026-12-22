"""Remote entry point: Streamable HTTP at /mcp, behind GitHub OAuth and a username allowlist."""

import json
import logging
import os
import time

import uvicorn
from fastmcp import FastMCP, settings
from fastmcp.server.auth import AccessToken
from fastmcp.server.auth.providers.github import GitHubProvider
from fastmcp.server.dependencies import get_access_token
from fastmcp.server.middleware import Middleware
from fastmcp.server.middleware.rate_limiting import RateLimitingMiddleware
from mcp.server.auth.provider import AuthorizeError, RegistrationError, TokenError
from mcp.server.transport_security import RequestBodyLimitMiddleware
from mcp.shared.auth import OAuthToken
from starlette.middleware import Middleware as ASGIMiddleware
from starlette.responses import PlainTextResponse

from server import mcp, redact

audit = logging.getLogger("oncall.audit")

DAY = 24 * 3600
MIN_FREE_DISK = 300_000_000  # bytes kept back for people who are already signed in
MIN_FREE_INODES = 10_000
MAX_REGISTRATION = 4_000  # bytes; real clients send about 500
# Anyone can register a client, so without this an attacker could have sign-in codes sent to their own site
# after one careless click on Approve. Add a client's callback here if it isn't covered.
REDIRECT_URIS = [
    "http://localhost:*",
    "http://127.0.0.1:*",
    "https://claude.ai/api/mcp/auth_callback",
    "https://claude.com/api/mcp/auth_callback",
    "cursor://anysphere.cursor-mcp/oauth/callback",
]


class AllowlistedGitHub(GitHubProvider):
    """GitHub sign-in proves who you are; the allowlist decides whether you get in."""

    # ponytail: matches logins, which GitHub can reassign after a rename; switch to numeric user IDs for a bigger team.
    def __init__(self, *, allowed_users: set[str], **kwargs):
        super().__init__(**kwargs)
        self.allowed_users = {u.lower() for u in allowed_users}

    # Registering and starting a sign-in are open to the whole internet, and both write to the volume.
    # ponytail: a flood can still block new sign-ins, though not existing users; add per-IP limits at the edge if so.
    async def register_client(self, client_info):
        if len(client_info.model_dump_json(exclude_none=True)) > MAX_REGISTRATION:
            raise RegistrationError("invalid_client_metadata", "Client metadata is too large")
        if disk_is_low():
            raise RegistrationError("invalid_client_metadata", "Server storage is full; try again later")
        await super().register_client(client_info)

    async def authorize(self, client, params):
        if disk_is_low():
            raise AuthorizeError("temporarily_unavailable", "Server storage is full; try again later")
        return await super().authorize(client, params)

    async def load_access_token(self, token: str) -> AccessToken | None:
        # Runs on every HTTP request, so removing a user takes effect on the next deploy, not at token expiry.
        access = await super().load_access_token(token)
        login = str(access.claims.get("login") or "").lower() if access else ""
        return access if login in self.allowed_users else None

    async def exchange_authorization_code(self, client, authorization_code):
        return await self._admit(await super().exchange_authorization_code(client, authorization_code))

    async def exchange_refresh_token(self, client, refresh_token, scopes):
        return await self._admit(await super().exchange_refresh_token(client, refresh_token, scopes))

    async def _admit(self, issued: OAuthToken) -> OAuthToken:
        # load_access_token already blocks outsiders; refusing here too gives them an error instead of a login loop.
        if await self.load_access_token(issued.access_token) is None:
            access = await super().load_access_token(issued.access_token)
            login = access.claims.get("login") if access else None
            audit.info(json.dumps({"event": "sign_in_refused", "user": login}))
            raise TokenError("invalid_grant", f"GitHub account {login or '(unverified)'} is not on the allowlist")
        return issued


def disk_is_low() -> bool:
    fs = os.statvfs(settings.home)
    # Each record is a small file, so a small volume runs out of inodes long before bytes. f_files is 0 if unlimited.
    return fs.f_bavail * fs.f_frsize < MIN_FREE_DISK or 0 < fs.f_files and fs.f_favail < MIN_FREE_INODES


def current_user(_context=None) -> str:
    token = get_access_token()
    return str(token.claims.get("login")) if token else "anonymous"


class AuditLog(Middleware):
    """One JSON line per tool call: who, what, how long, and whether it worked."""

    async def on_call_tool(self, context, call_next):
        start, ok = time.perf_counter(), False
        # Redact plain text, not JSON: escaped quotes (token=\"x\") hide secrets from the patterns.
        # Cap the input too, since the patterns go quadratic on huge strings.
        args = " ".join(f"{k}={v}" for k, v in (context.message.arguments or {}).items())[:2000]
        try:
            result = await call_next(context)
            ok = True
            return result
        finally:
            audit.info(json.dumps({
                "event": "tool_call", "user": current_user(), "tool": context.message.name,
                "args": redact(args)[:500],
                "ok": ok, "ms": round((time.perf_counter() - start) * 1000),
            }))


async def health(_request):
    return PlainTextResponse("ok")


def build_app(auth: GitHubProvider):
    # Wrap the stdio server instead of changing it, so its other users don't inherit the audit log and rate limit.
    app = FastMCP(mcp.name, instructions=mcp.instructions)
    app.mount(mcp)
    app.add_middleware(AuditLog())  # outermost, so rate-limited calls are logged too
    app.add_middleware(RateLimitingMiddleware(max_requests_per_second=2, burst_capacity=20, get_client_id=current_user))
    app.custom_route("/health", methods=["GET"])(health)
    # Stateless: no session to lose when the machine restarts or scales to zero.
    # Body cap: /register is open to anyone and writes to disk, and the default limit is 4 MB.
    return app.http_app(auth=auth, stateless_http=True, middleware=[ASGIMiddleware(RequestBodyLimitMiddleware, 64_000)])


def auth_from_env() -> AllowlistedGitHub:
    """Fail closed: refuse to start on the network unless auth is fully configured."""
    names = ("GITHUB_CLIENT_ID", "GITHUB_CLIENT_SECRET", "BASE_URL", "ALLOWED_GITHUB_USERS")
    env = {n: os.environ.get(n, "").strip() for n in names}
    users = {u.strip() for u in env["ALLOWED_GITHUB_USERS"].split(",") if u.strip()}
    missing = [n for n in names if not env[n]]
    if missing or not users:
        raise SystemExit(f"refusing to start without auth; set: {', '.join(missing or ['ALLOWED_GITHUB_USERS'])}")
    return AllowlistedGitHub(
        allowed_users=users,
        client_id=env["GITHUB_CLIENT_ID"],
        client_secret=env["GITHUB_CLIENT_SECRET"],
        base_url=env["BASE_URL"],
        required_scopes=["read:user"],  # least privilege; the provider's default asks for write access to the profile
        cache_ttl_seconds=300,
        allowed_client_redirect_uris=REDIRECT_URIS,
        fastmcp_access_token_expiry_seconds=30 * DAY,  # the default is a year
        client_registration_ttl_seconds=90 * DAY,  # renewed at each sign-in; the default keeps them forever
    )


if __name__ == "__main__":
    logging.basicConfig(format="%(message)s")  # not INFO: httpx would log every query URL, unredacted
    audit.setLevel(logging.INFO)
    uvicorn.run(
        build_app(auth_from_env()),
        host="0.0.0.0",
        port=int(os.environ.get("PORT", "8080")),
        forwarded_allow_ips="*",  # behind a TLS proxy; otherwise the /mcp/ -> /mcp redirect downgrades to http
        access_log=False,  # OAuth callback URLs carry sign-in codes
    )
