"""Passwords, tokens, client IP. Follows the OWASP Password Storage and Session Management cheat sheets."""
import hashlib
import hmac
import ipaddress
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Request

from .config import get_settings

# Argon2id, above the OWASP floor (19 MiB, t=2, p=1): 46 MiB, t=2, p=1  (~60 ms on a laptop core).
_ph = PasswordHasher(time_cost=2, memory_cost=46 * 1024, parallelism=1, hash_len=32, salt_len=16)
# Verified when the email doesn't exist, so a wrong email and a wrong password take the same time.
_DUMMY_HASH = _ph.hash(secrets.token_urlsafe(16))

PASSWORD_MIN, PASSWORD_MAX = 10, 128
_COMMON = {"password12", "password123", "1234567890", "qwertyuiop", "iloveyou12", "password1234", "12345678910",
           "qwerty12345", "admin12345", "welcome123", "letmein1234", "abcdefghij", "0987654321", "1q2w3e4r5t"}


def password_problem(pw: str, email: str = "") -> str | None:
    """NIST 800-63B style: length matters, composition rules don't. Returns why it's refused, or None."""
    if len(pw) < PASSWORD_MIN:
        return f"Use at least {PASSWORD_MIN} characters."
    if len(pw) > PASSWORD_MAX:
        return f"Use at most {PASSWORD_MAX} characters."
    low = pw.lower()
    if low in _COMMON or len(set(low)) < 4:
        return "That password is too easy to guess."
    if email and email.split("@")[0].lower() in low and len(email.split("@")[0]) >= 4:
        return "Don't use your email name in the password."
    return None


def hash_password(pw: str) -> str:
    return _ph.hash(pw)


def verify_password(stored: str | None, pw: str) -> bool:
    try:
        return _ph.verify(stored or _DUMMY_HASH, pw) and stored is not None
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(stored: str) -> bool:
    try:
        return _ph.check_needs_rehash(stored)
    except InvalidHashError:
        return False


def new_token(nbytes: int = 32) -> str:
    return secrets.token_urlsafe(nbytes)


def sha256(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def same(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a, b)


def client_ip(request: Request) -> str:
    """The real client IP. X-Forwarded-For is only believed when we sit behind our own proxy (VP_TRUST_PROXY)."""
    ip = request.client.host if request.client else "0.0.0.0"
    if get_settings().trust_proxy:
        fwd = request.headers.get("x-forwarded-for", "")
        if fwd:
            ip = fwd.split(",")[0].strip()
    try:
        return str(ipaddress.ip_address(ip))
    except ValueError:
        return "0.0.0.0"
