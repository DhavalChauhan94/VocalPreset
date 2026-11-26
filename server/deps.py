"""Who is calling: session cookie -> user, guest cookie -> anonymous owner, plus CSRF and role checks.

Cookies (all SameSite=Lax; Secure + __Host- prefix when served over https):
  session  HttpOnly   random 256-bit token; the DB keeps only its SHA-256
  guest    HttpOnly   random token that owns uploads made before signing in
  csrf     readable   double-submit token; the SPA echoes it in X-CSRF-Token on every write
"""
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

from fastapi import Depends, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import get_db
from .models import AuthSession, User
from .security import new_token, same, sha256

SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def cookie_name(base: str) -> str:
    return f"__Host-vp_{base}" if get_settings().https else f"vp_{base}"


def set_cookie(resp: Response, base: str, value: str, max_age: int, http_only: bool = True):
    resp.set_cookie(cookie_name(base), value, max_age=max_age, path="/", secure=get_settings().https,
                    httponly=http_only, samesite="lax")


def clear_cookie(resp: Response, base: str):
    resp.delete_cookie(cookie_name(base), path="/", secure=get_settings().https, samesite="lax")


def now():
    return datetime.now(timezone.utc)


def check_csrf(request: Request):
    """Writes need (1) a same-origin Origin header when the browser sends one, and (2) X-CSRF-Token matching the
    csrf cookie. A foreign site can neither read our cookie nor send the custom header without a CORS preflight,
    which we never allow."""
    if request.method in SAFE_METHODS:
        return
    if request.url.path.startswith("/api/v1/billing/webhook"):    # signed by Razorpay instead
        return
    origin = request.headers.get("origin")
    if origin:
        allowed = {urlparse(get_settings().public_url).netloc, request.headers.get("host", "")}
        if urlparse(origin).netloc not in allowed:
            raise HTTPException(403, "Cross-site request refused.")
    if not same(request.headers.get("x-csrf-token"), request.cookies.get(cookie_name("csrf"))):
        raise HTTPException(403, "Security token missing or expired. Reload the page and try again.")


def ensure_csrf_cookie(request: Request, resp: Response) -> str:
    tok = request.cookies.get(cookie_name("csrf"))
    if not tok or len(tok) < 32:
        tok = new_token()
        set_cookie(resp, "csrf", tok, max_age=60 * 60 * 24 * 30, http_only=False)
    return tok


def _load_session(request: Request, db: Session) -> AuthSession | None:
    raw = request.cookies.get(cookie_name("session"))
    if not raw or len(raw) > 100:
        return None
    s = db.get(AuthSession, sha256(raw))
    if s is None or s.revoked_at is not None:
        return None
    t, cfg = now(), get_settings()
    if s.expires_at <= t or s.last_seen_at <= t - timedelta(hours=cfg.session_idle_hours):
        return None
    if not s.user.is_active:
        return None
    if s.last_seen_at <= t - timedelta(minutes=5):    # don't write on every request
        s.last_seen_at = t
    return s


def optional_user(request: Request, db: Session = Depends(get_db)) -> User | None:
    s = _load_session(request, db)
    request.state.user = s.user if s else None
    return request.state.user


def require_user(user: User | None = Depends(optional_user)) -> User:
    if user is None:
        raise HTTPException(401, "Please sign in to continue.")
    return user


def require_admin(user: User = Depends(require_user)) -> User:
    if user.role != "admin":
        raise HTTPException(403, "Admins only.")       # don't reveal more than that
    return user


def guest_hash(request: Request) -> str | None:
    raw = request.cookies.get(cookie_name("guest"))
    return sha256(raw) if raw and 30 <= len(raw) <= 100 else None


def ensure_guest(request: Request, resp: Response) -> str:
    """Returns the guest hash, minting the cookie on first upload."""
    h = guest_hash(request)
    if h:
        return h
    raw = new_token()
    set_cookie(resp, "guest", raw, max_age=get_settings().guest_take_hours * 3600)
    return sha256(raw)


def owner_filter(user: User | None, ghash: str | None):
    """The only two ways to own a take. Used by every take query (no BOLA)."""
    from .models import Take
    if user is not None:
        return Take.user_id == user.id
    if ghash:
        return (Take.guest_hash == ghash) & Take.user_id.is_(None)
    return Take.id.is_(None)          # matches nothing


def get_owned_take(take_id: str, request: Request, db: Session, user: User | None, for_update=False):
    from .models import Take
    if not (len(take_id) == 32 and all(c in "0123456789abcdef" for c in take_id)):
        raise HTTPException(404, "Take not found.")
    q = select(Take).where(Take.id == take_id, owner_filter(user, guest_hash(request)))
    if for_update:
        q = q.with_for_update()
    t = db.execute(q).scalar_one_or_none()
    if t is None or t.expires_at <= now():
        raise HTTPException(404, "Take not found.")    # same answer for "not yours" and "doesn't exist"
    return t
