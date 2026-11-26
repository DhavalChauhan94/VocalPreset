"""/api/v1/auth: sign-up, login, logout, email verification, password reset, Google sign-in.

Brute force (OWASP Authentication cheat sheet):
  * per-IP throttle on every auth endpoint (Redis, shared across workers)
  * per-account lock after VP_LOGIN_MAX_FAILURES wrong passwords; each further lock doubles, capped at 24 h
  * one generic message for wrong email / wrong password / locked, and equal timing (dummy hash for unknown emails)
  * the session token rotates on every login (no session fixation); password change/reset revokes all sessions
"""
from datetime import timedelta
from urllib.parse import urlencode

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import RedirectResponse
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .. import ratelimit
from ..audit import audit, mask_email
from ..config import get_settings
from ..db import get_db
from ..deps import (clear_cookie, cookie_name, ensure_csrf_cookie, guest_hash, now, optional_user, require_user,
                    set_cookie)
from ..mail import send
from ..models import AuthSession, EmailToken, Take, User
from ..security import (client_ip, hash_password, needs_rehash, new_token, password_problem, sha256,
                        verify_password)

router = APIRouter(prefix="/auth", tags=["auth"])
BAD_LOGIN = "Email or password is incorrect."


class SignupIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)
    name: str | None = Field(default=None, max_length=80)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=256)


class EmailIn(BaseModel):
    email: EmailStr


class ResetIn(BaseModel):
    token: str = Field(min_length=20, max_length=100)
    password: str = Field(min_length=1, max_length=256)


class TokenIn(BaseModel):
    token: str = Field(min_length=20, max_length=100)


class ChangePasswordIn(BaseModel):
    current_password: str = Field(min_length=1, max_length=256)
    new_password: str = Field(min_length=1, max_length=256)


def me_json(u: User | None) -> dict:
    if u is None:
        return {"user": None}
    s = get_settings()
    return {"user": {"id": str(u.id), "email": u.email, "name": u.name, "role": u.role,
                     "email_verified": u.email_verified_at is not None, "credits": u.credits,
                     "free_left": max(0, s.free_processes - u.free_used), "has_password": u.password_hash is not None}}


def _throttle_ip(request: Request, action: str, limit: int, window: int):
    ratelimit.enforce(f"{action}:ip:{client_ip(request)}", limit, window, "attempts")


def start_session(db: Session, request: Request, resp: Response, user: User):
    """New random token every login (rotation), and the guest's uploads move to the account."""
    s = get_settings()
    raw = new_token()
    t = now()
    db.add(AuthSession(token_hash=sha256(raw), user_id=user.id, csrf_token=new_token(), created_at=t,
                       last_seen_at=t, expires_at=t + timedelta(days=s.session_days), ip=client_ip(request),
                       user_agent=(request.headers.get("user-agent") or "")[:300]))
    old = request.cookies.get(cookie_name("session"))
    if old:
        db.execute(update(AuthSession).where(AuthSession.token_hash == sha256(old)).values(revoked_at=t))
    set_cookie(resp, "session", raw, max_age=s.session_days * 86400)
    # fresh CSRF token on privilege change
    set_cookie(resp, "csrf", new_token(), max_age=60 * 60 * 24 * 30, http_only=False)
    g = guest_hash(request)
    if g:
        db.execute(update(Take).where(Take.guest_hash == g, Take.user_id.is_(None))
                   .values(user_id=user.id, guest_hash=None, expires_at=t + timedelta(days=s.user_take_days)))
        clear_cookie(resp, "guest")
    user.last_login_at = t


def _revoke_all(db: Session, user_id):
    db.execute(update(AuthSession).where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
               .values(revoked_at=now()))


def _find(db: Session, email: str) -> User | None:
    return db.execute(select(User).where(func.lower(User.email) == email.lower())).scalar_one_or_none()


def _email_token(db: Session, user: User, purpose: str, hours: int) -> str:
    raw = new_token()
    db.add(EmailToken(token_hash=sha256(raw), user_id=user.id, purpose=purpose, expires_at=now() + timedelta(hours=hours)))
    return raw


def _send_verify(db: Session, user: User):
    raw = _email_token(db, user, "verify", 48)
    link = f"{get_settings().public_url}/?verify={raw}"
    send(user.email, "Confirm your VocalPreset email",
         f"Hi{(' ' + user.name) if user.name else ''},\n\nConfirm your email to use your free mix:\n{link}\n\n"
         "The link works for 48 hours. If you didn't sign up, ignore this email.")


@router.get("/me")
def me(request: Request, response: Response, user: User | None = Depends(optional_user)):
    """Also hands out the CSRF cookie, so call it once on page load."""
    ensure_csrf_cookie(request, response)
    s = get_settings()
    return {**me_json(user), "google_enabled": s.google_enabled, "payments_enabled": s.payments_enabled}


@router.post("/signup", status_code=201)
def signup(body: SignupIn, request: Request, response: Response, db: Session = Depends(get_db)):
    _throttle_ip(request, "signup", 5, 3600)
    email = body.email.strip().lower()
    if (p := password_problem(body.password, email)):
        raise HTTPException(422, p)
    existing = _find(db, email)
    if existing is not None:
        # Don't reveal that the email is registered: behave like a success and tell the owner by email instead.
        send(existing.email, "Someone tried to sign up with your email",
             "Someone (maybe you) tried to create a VocalPreset account with this email. "
             "If it was you, just log in or reset your password.")
        audit(db, "signup_existing", existing.id, client_ip(request))
        return {"ok": True, "verify_sent": True, **me_json(None)}
    u = User(email=email, name=(body.name or "").strip() or None, password_hash=hash_password(body.password))
    db.add(u)
    db.flush()
    _send_verify(db, u)
    start_session(db, request, response, u)
    audit(db, "signup", u.id, client_ip(request), email=mask_email(email))
    return {"ok": True, "verify_sent": True, **me_json(u)}


@router.post("/login")
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)):
    s, ip = get_settings(), client_ip(request)
    _throttle_ip(request, "login", s.login_ip_per_15min, 900)
    ratelimit.enforce(f"login:acct:{sha256(body.email.lower())}", 20, 900, "attempts")   # spread-out IPs
    u = _find(db, body.email)
    ok = verify_password(u.password_hash if u else None, body.password)        # same work either way
    if u is not None and u.locked_until and u.locked_until > now():
        audit(db, "login_locked", u.id, ip)
        db.commit()
        raise HTTPException(401, BAD_LOGIN)
    if not ok or u is None or not u.is_active:
        if u is not None:
            u.failed_logins += 1
            if u.failed_logins >= s.login_max_failures:
                mins = min(s.login_lock_minutes * (2 ** u.lock_count), 24 * 60)
                u.locked_until, u.failed_logins, u.lock_count = now() + timedelta(minutes=mins), 0, u.lock_count + 1
                audit(db, "account_locked", u.id, ip, minutes=mins)
                send(u.email, "VocalPreset: sign-in paused",
                     f"There were several wrong passwords for your account, so sign-in is paused for {mins} minutes. "
                     "If this wasn't you, reset your password.")
            audit(db, "login_failed", u.id, ip)
        else:
            audit(db, "login_failed_unknown", None, ip, email=mask_email(body.email))
        db.commit()                      # keep the failure count even though we raise
        raise HTTPException(401, BAD_LOGIN)
    u.failed_logins, u.lock_count, u.locked_until = 0, 0, None
    if needs_rehash(u.password_hash):
        u.password_hash = hash_password(body.password)
    start_session(db, request, response, u)
    audit(db, "login", u.id, ip)
    return me_json(u)


@router.post("/logout")
def logout(request: Request, response: Response, db: Session = Depends(get_db)):
    raw = request.cookies.get(cookie_name("session"))
    if raw:
        db.execute(update(AuthSession).where(AuthSession.token_hash == sha256(raw)).values(revoked_at=now()))
    clear_cookie(response, "session")
    return {"ok": True}


@router.post("/logout-all")
def logout_all(response: Response, user: User = Depends(require_user), db: Session = Depends(get_db)):
    _revoke_all(db, user.id)
    clear_cookie(response, "session")
    return {"ok": True}


@router.post("/verify-email")
def verify_email(body: TokenIn, request: Request, db: Session = Depends(get_db)):
    _throttle_ip(request, "verify", 20, 3600)
    tok = db.get(EmailToken, sha256(body.token))
    if tok is None or tok.purpose != "verify" or tok.used_at or tok.expires_at <= now():
        raise HTTPException(400, "This link is invalid or has expired.")
    tok.used_at = now()
    u = db.get(User, tok.user_id)
    u.email_verified_at = u.email_verified_at or now()
    audit(db, "email_verified", u.id, client_ip(request))
    return {"ok": True}


@router.post("/resend-verification")
def resend_verification(request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    ratelimit.enforce(f"resend:{user.id}", 3, 3600, "emails")
    if user.email_verified_at is None:
        _send_verify(db, user)
    return {"ok": True}


@router.post("/forgot-password")
def forgot_password(body: EmailIn, request: Request, db: Session = Depends(get_db)):
    _throttle_ip(request, "forgot", 5, 3600)
    u = _find(db, body.email)
    if u is not None and u.is_active:
        ratelimit.enforce(f"forgot:acct:{u.id}", 3, 3600, "emails")
        raw = _email_token(db, u, "reset", 1)
        send(u.email, "Reset your VocalPreset password",
             f"Reset your password here (works for 1 hour, once):\n{get_settings().public_url}/?reset={raw}\n\n"
             "If you didn't ask for this, ignore this email; your password stays the same.")
        audit(db, "reset_requested", u.id, client_ip(request))
    return {"ok": True}           # same answer whether or not the email exists


@router.post("/reset-password")
def reset_password(body: ResetIn, request: Request, db: Session = Depends(get_db)):
    _throttle_ip(request, "reset", 10, 3600)
    tok = db.get(EmailToken, sha256(body.token))
    if tok is None or tok.purpose != "reset" or tok.used_at or tok.expires_at <= now():
        raise HTTPException(400, "This link is invalid or has expired.")
    u = db.get(User, tok.user_id)
    if (p := password_problem(body.password, u.email)):
        raise HTTPException(422, p)
    tok.used_at = now()
    u.password_hash = hash_password(body.password)
    u.failed_logins, u.lock_count, u.locked_until = 0, 0, None
    u.email_verified_at = u.email_verified_at or now()     # they proved they read the inbox
    _revoke_all(db, u.id)
    audit(db, "password_reset", u.id, client_ip(request))
    return {"ok": True}


@router.post("/change-password")
def change_password(body: ChangePasswordIn, request: Request, response: Response,
                    user: User = Depends(require_user), db: Session = Depends(get_db)):
    ratelimit.enforce(f"chpw:{user.id}", 5, 900, "attempts")
    if not verify_password(user.password_hash, body.current_password):
        raise HTTPException(401, "Current password is incorrect.")
    if (p := password_problem(body.new_password, user.email)):
        raise HTTPException(422, p)
    user.password_hash = hash_password(body.new_password)
    _revoke_all(db, user.id)
    start_session(db, request, response, user)
    audit(db, "password_changed", user.id, client_ip(request))
    return {"ok": True}


# ---------- Google sign-in (OpenID Connect, authorization code + PKCE) ----------

GOOGLE_AUTH = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN = "https://oauth2.googleapis.com/token"
GOOGLE_JWKS = "https://www.googleapis.com/oauth2/v3/certs"


def _redirect_uri():
    return f"{get_settings().public_url}/api/v1/auth/google/callback"


@router.get("/google/start")
def google_start(request: Request):
    s = get_settings()
    if not s.google_enabled:
        raise HTTPException(404, "Google sign-in isn't set up.")
    _throttle_ip(request, "google", 30, 900)
    import base64
    import hashlib
    from itsdangerous import URLSafeTimedSerializer
    state, nonce, verifier = new_token(), new_token(), new_token(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    q = urlencode({"client_id": s.google_client_id, "redirect_uri": _redirect_uri(), "response_type": "code",
                   "scope": "openid email profile", "state": state, "nonce": nonce, "prompt": "select_account",
                   "code_challenge": challenge, "code_challenge_method": "S256"})
    resp = RedirectResponse(f"{GOOGLE_AUTH}?{q}", status_code=302)
    signed = URLSafeTimedSerializer(s.secret_key, salt="google-oauth").dumps(
        {"state": state, "nonce": nonce, "verifier": verifier})
    set_cookie(resp, "oauth", signed, max_age=600)
    return resp


@router.get("/google/callback")
def google_callback(request: Request, code: str = "", state: str = "", db: Session = Depends(get_db)):
    from authlib.jose import JsonWebKey, jwt
    from itsdangerous import BadSignature, URLSafeTimedSerializer
    s = get_settings()
    if not s.google_enabled:
        raise HTTPException(404)
    _throttle_ip(request, "google", 30, 900)
    fail = RedirectResponse("/?auth_error=google", status_code=302)
    try:
        saved = URLSafeTimedSerializer(s.secret_key, salt="google-oauth").loads(
            request.cookies.get(cookie_name("oauth"), ""), max_age=600)
    except BadSignature:
        return fail
    if not code or not state or not saved or saved["state"] != state:
        return fail
    try:
        tok = httpx.post(GOOGLE_TOKEN, timeout=10, data={
            "code": code, "client_id": s.google_client_id, "client_secret": s.google_client_secret,
            "redirect_uri": _redirect_uri(), "grant_type": "authorization_code", "code_verifier": saved["verifier"]})
        tok.raise_for_status()
        keys = JsonWebKey.import_key_set(httpx.get(GOOGLE_JWKS, timeout=10).json())
        claims = jwt.decode(tok.json()["id_token"], keys, claims_options={
            "iss": {"essential": True, "values": ["https://accounts.google.com", "accounts.google.com"]},
            "aud": {"essential": True, "value": s.google_client_id},
            "nonce": {"essential": True, "value": saved["nonce"]}})
        claims.validate(leeway=60)
    except Exception:
        return fail
    if not claims.get("email_verified") or not claims.get("email"):
        return fail
    sub, email = str(claims["sub"]), claims["email"].lower()
    u = db.execute(select(User).where(User.google_sub == sub)).scalar_one_or_none() or _find(db, email)
    if u is None:
        u = User(email=email, name=(claims.get("name") or "")[:80] or None, google_sub=sub, email_verified_at=now())
        db.add(u)
        db.flush()
        audit(db, "signup_google", u.id, client_ip(request), email=mask_email(email))
    else:
        if not u.is_active:
            return fail
        u.google_sub = u.google_sub or sub
        u.email_verified_at = u.email_verified_at or now()
    resp = RedirectResponse("/?signed_in=1", status_code=302)
    start_session(db, request, resp, u)
    clear_cookie(resp, "oauth")
    audit(db, "login_google", u.id, client_ip(request))
    return resp
