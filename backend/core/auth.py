"""Lightweight HMAC-SHA256 dashboard authentication (zero extra dependencies)."""

from __future__ import annotations

import hashlib
import hmac
import time


def verify_password(candidate: str, expected: str) -> bool:
    """Constant-time password comparison."""
    return hmac.compare_digest(candidate.encode("utf-8"), expected.encode("utf-8"))


def issue_token(secret: str, ttl_seconds: int) -> str:
    """Issue a signed bearer token valid for ttl_seconds."""
    expires_at = int(time.time()) + ttl_seconds
    payload = str(expires_at)
    sig = hmac.new(secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def verify_token(token: str, secret: str) -> bool:
    """Verify token signature and expiration using constant-time comparison."""
    if not token or "." not in token:
        return False
    parts = token.split(".", 1)
    if len(parts) != 2:
        return False
    payload, sig = parts
    if not payload.isdigit():
        return False
    if int(payload) <= int(time.time()):
        return False
    expected_sig = hmac.new(
        secret.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(sig, expected_sig)
