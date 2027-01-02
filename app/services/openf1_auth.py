"""Optional server-only OpenF1 OAuth. Never persist credentials in race caches."""
import asyncio
import os
import time

import httpx

from app.services.source_budget import rate_limited, wait_turn

_lock = asyncio.Lock()
_access = None
_refresh_at = 0.0
_HOST = "api.openf1.org"


async def access_token():
    global _access, _refresh_at
    static = (os.getenv("OPENF1_ACCESS_TOKEN") or os.getenv("OPENF1_API_KEY") or "").strip()
    if static:
        return static
    username, password = os.getenv("OPENF1_USERNAME"), os.getenv("OPENF1_PASSWORD")
    if not username or not password:
        return None
    async with _lock:
        if time.monotonic() < _refresh_at:
            return _access
        _access = None
        await wait_turn(_HOST)
        _refresh_at = time.monotonic() + 60
        try:
            async with httpx.AsyncClient(timeout=6, follow_redirects=False) as client:
                response = await client.post(f"https://{_HOST}/token", data={"username": username, "password": password})
            if response.status_code == 429:
                await rate_limited(_HOST, response.headers.get("Retry-After"))
            if response.status_code != 200:
                return None
            body = response.json()
            token, lifetime = body["access_token"], int(body["expires_in"])
            if isinstance(token, str) and token and lifetime > 0:
                _access = token
                _refresh_at = time.monotonic() + lifetime - min(60, lifetime * .1)
        except (httpx.HTTPError, ValueError, TypeError, KeyError, OverflowError):
            return None
        return _access


def invalidate(token):
    global _refresh_at
    if token and token == _access:
        _refresh_at = 0.0
