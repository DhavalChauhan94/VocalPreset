"""Security and business rules of the HTTP API: CSRF, brute force, sessions, ownership (BOLA), free/paid gate,
admin role, rate limits, payments. Each test states the attack or rule it pins down."""
import hashlib
import hmac
import json

import pytest

from server import pipeline as P
from server.config import get_settings

from .helpers import Browser, fake_pipeline, last_link, make_admin, verify

PW = "a long good password"


# ---------- CSRF / origin ----------

def test_writes_need_the_csrf_token():
    b = Browser()
    r = b.c.post("/api/v1/auth/login", json={"email": "a@b.co", "password": "x"})          # no header
    assert r.status_code == 403


def test_cross_site_origin_is_refused():
    b = Browser()
    r = b.post("/api/v1/auth/login", json={"email": "a@b.co", "password": "x"}, headers={"origin": "https://evil.example"})
    assert r.status_code == 403


def test_unknown_host_header_is_refused():
    assert Browser().get("/api/v1/health", headers={"host": "evil.example"}).status_code == 400


# ---------- sign-up / passwords ----------

@pytest.mark.parametrize("pw", ["short", "aaaaaaaaaaaa", "password123", "mysingerx12345"])
def test_weak_passwords_are_refused(pw):
    r = Browser().signup("mysingerx@example.com", password=pw)
    assert r.status_code == 422


def test_passwords_are_stored_as_argon2id_never_plain():
    from sqlalchemy import select
    from server.db import session_scope
    from server.models import User
    Browser().signup("hash@example.com")
    with session_scope() as db:
        h = db.execute(select(User.password_hash)).scalar_one()
    assert h.startswith("$argon2id$") and PW not in h


def test_signup_does_not_reveal_registered_emails():
    Browser().signup("taken@example.com")
    r = Browser().signup("TAKEN@example.com")
    assert r.status_code == 201 and r.json()["user"] is None        # looks like success, nobody signed in


def test_session_cookie_is_httponly_and_samesite():
    b = Browser()
    r = b.signup("cookie@example.com")
    sc = [h for h in r.headers.get_list("set-cookie") if h.startswith("vp_session=")][0].lower()
    assert "httponly" in sc and "samesite=lax" in sc


# ---------- brute force ----------

def test_account_locks_after_repeated_wrong_passwords():
    Browser().signup("victim@example.com")
    attacker = Browser()
    for _ in range(get_settings().login_max_failures):
        assert attacker.login("victim@example.com", "wrong password 123").status_code == 401
    r = attacker.login("victim@example.com", PW)                    # right password, still locked
    assert r.status_code == 401 and r.json()["detail"] == "Email or password is incorrect."


def test_same_message_for_unknown_email_and_wrong_password():
    Browser().signup("real@example.com")
    a = Browser().login("real@example.com", "wrong password 123").json()
    b = Browser().login("ghost@example.com", "wrong password 123").json()
    assert a == b


def test_login_attempts_are_throttled_per_ip():
    b = Browser()
    codes = [b.login(f"u{i}@example.com", "wrong password 123").status_code for i in range(get_settings().login_ip_per_15min + 2)]
    assert codes[-1] == 429


def test_signup_is_throttled_per_ip():
    b = Browser()
    codes = [b.signup(f"spam{i}@example.com").status_code for i in range(7)]
    assert 429 in codes


def test_lockout_and_failures_are_audited():
    from sqlalchemy import select
    from server.db import session_scope
    from server.models import AuditLog
    Browser().signup("aud@example.com")
    for _ in range(5):
        Browser().login("aud@example.com", "wrong password 123")
    with session_scope() as db:
        acts = [a for (a,) in db.execute(select(AuditLog.action))]
    assert "account_locked" in acts and "login_failed" in acts


# ---------- sessions ----------

def test_logout_revokes_the_session_server_side():
    b = Browser()
    b.signup("out@example.com")
    stolen = b.c.cookies.get("vp_session")
    b.post("/api/v1/auth/logout")
    thief = Browser()
    thief.c.cookies.set("vp_session", stolen)
    assert thief.me() is None


def test_password_reset_is_single_use_and_ends_other_sessions():
    b = Browser()
    b.signup("reset@example.com")
    Browser().post("/api/v1/auth/forgot-password", json={"email": "reset@example.com"})
    tok = last_link("reset@example.com", "reset")
    other = Browser()
    assert other.post("/api/v1/auth/reset-password", json={"token": tok, "password": "a brand new password"}).status_code == 200
    assert other.post("/api/v1/auth/reset-password", json={"token": tok, "password": "another new password"}).status_code == 400
    assert b.me() is None                                            # old session revoked
    assert Browser().login("reset@example.com", "a brand new password").status_code == 200


def test_forgot_password_does_not_reveal_accounts():
    assert Browser().post("/api/v1/auth/forgot-password", json={"email": "nobody@example.com"}).json() == {"ok": True}


# ---------- ownership (BOLA) ----------

def test_someone_elses_take_is_invisible(monkeypatch):
    fake_pipeline(monkeypatch)
    alice, mallory = Browser(), Browser()
    alice.signup("alice@example.com")
    mallory.signup("mallory@example.com")
    tid = alice.upload().json()["id"]
    assert alice.get(f"/api/v1/takes/{tid}").status_code == 200
    assert mallory.get(f"/api/v1/takes/{tid}").status_code == 404
    assert mallory.get(f"/api/v1/files/{tid}_raw.mp3").status_code == 404
    assert mallory.request("DELETE", f"/api/v1/takes/{tid}").status_code == 404
    assert mallory.post(f"/api/v1/takes/{tid}/fix", json={}).status_code == 404


def test_guests_only_see_their_own_uploads(monkeypatch):
    fake_pipeline(monkeypatch)
    g1, g2 = Browser(), Browser()
    tid = g1.upload().json()["id"]
    assert g1.get(f"/api/v1/takes/{tid}").status_code == 200
    assert g2.get(f"/api/v1/takes/{tid}").status_code == 404


def test_take_ids_are_unguessable(monkeypatch):
    fake_pipeline(monkeypatch)
    tid = Browser().upload().json()["id"]
    assert len(tid) == 32 and int(tid, 16)                            # 128 random bits


def test_server_paths_never_reach_the_client(monkeypatch):
    fake_pipeline(monkeypatch)
    b = Browser()
    tid = b.upload().json()["id"]
    body = b.get(f"/api/v1/takes/{tid}").text
    assert "input" not in json.loads(body) and P.TAKES not in body


# ---------- the free / paid gate ----------

def test_guest_must_sign_in_to_fix(monkeypatch):
    fake_pipeline(monkeypatch)
    g = Browser()
    tid = g.upload().json()["id"]
    assert g.post(f"/api/v1/takes/{tid}/fix", json={"style": "pop"}).status_code == 401


def test_guest_upload_moves_into_the_new_account(monkeypatch):
    fake_pipeline(monkeypatch)
    g = Browser()
    tid = g.upload().json()["id"]
    g.signup("newbie@example.com")
    assert g.get(f"/api/v1/takes/{tid}").status_code == 200
    assert [t["id"] for t in g.get("/api/v1/takes").json()["takes"]] == [tid]


def test_first_mix_free_after_email_confirmed_then_paywall(monkeypatch):
    ran = fake_pipeline(monkeypatch)
    b = Browser()
    b.signup("singer@example.com")
    t1 = b.upload().json()["id"]
    r = b.post(f"/api/v1/takes/{t1}/fix", json={"style": "pop"})
    assert r.status_code == 403 and r.json()["detail"]["code"] == "email_unverified"
    verify(b, "singer@example.com")
    assert b.post(f"/api/v1/takes/{t1}/fix", json={"style": "pop"}).json()["charged"] == "free"
    assert ran and ran[-1][0] == "fix_take"
    P.LIVE[t1].update(status="done"); P.save(t1)
    assert b.post(f"/api/v1/takes/{t1}/fix", json={"style": "rap"}).json()["charged"] == "free"   # re-fix: no charge
    P.LIVE[t1].update(status="done"); P.save(t1)
    t2 = b.upload().json()["id"]
    r = b.post(f"/api/v1/takes/{t2}/fix", json={"style": "pop"})
    assert r.status_code == 402
    d = r.json()["detail"]
    assert d["code"] == "payment_required" and d["currency"] == "INR" and d["plans"][0]["price_paise"] > 0


def test_credits_pay_for_a_mix_and_a_failed_mix_refunds(monkeypatch):
    fake_pipeline(monkeypatch)
    admin, b = Browser(), Browser()
    admin.signup("boss@example.com"); make_admin("boss@example.com")
    b.signup("payer@example.com"); verify(b, "payer@example.com")
    uid = b.me()["id"]
    assert admin.post(f"/api/v1/admin/users/{uid}/credits", json={"credits": 1}).status_code == 200
    b.post(f"/api/v1/takes/{b.upload().json()['id']}/fix", json={})      # uses the free one
    for tid in list(P.LIVE):
        P.LIVE[tid].update(status="done"); P.save(tid)
    t = b.upload().json()["id"]
    assert b.post(f"/api/v1/takes/{t}/fix", json={}).json()["charged"] == "credit"
    assert b.me()["credits"] == 0
    from server.routers.takes import _refund
    _refund(t, __import__("uuid").UUID(uid))
    assert b.me()["credits"] == 1


def test_client_cannot_smuggle_fields(monkeypatch):
    fake_pipeline(monkeypatch)
    b = Browser()
    b.signup("smuggle@example.com"); verify(b, "smuggle@example.com")
    tid = b.upload().json()["id"]
    assert b.post(f"/api/v1/takes/{tid}/fix", json={"style": "pop", "charged": "admin"}).status_code == 422


def test_admin_mixes_are_free(monkeypatch):
    fake_pipeline(monkeypatch)
    a = Browser()
    a.signup("admin2@example.com"); make_admin("admin2@example.com")
    tid = a.upload().json()["id"]
    assert a.post(f"/api/v1/takes/{tid}/fix", json={}).json()["charged"] == "admin"


def test_renders_need_payment_before_download(monkeypatch):
    fake_pipeline(monkeypatch)
    b = Browser()
    b.signup("dl@example.com")
    tid = b.upload().json()["id"]
    open(f"{P.OUT}/{tid}.mp3", "wb").write(b"ID3")
    assert b.get(f"/api/v1/files/{tid}.mp3").status_code == 404      # not charged yet


# ---------- admin ----------

def test_admin_routes_refuse_normal_users():
    b = Browser()
    b.signup("plain@example.com")
    for path in ("/api/v1/admin/stats", "/api/v1/admin/users", "/api/v1/admin/audit"):
        assert b.get(path).status_code == 403
    assert Browser().get("/api/v1/admin/users").status_code == 401


def test_admin_cannot_demote_themselves():
    a = Browser()
    a.signup("root@example.com"); make_admin("root@example.com")
    assert a.request("PATCH", f"/api/v1/admin/users/{a.me()['id']}", json={"role": "user"}).status_code == 400


def test_disabling_a_user_ends_their_sessions():
    a, u = Browser(), Browser()
    a.signup("root2@example.com"); make_admin("root2@example.com")
    u.signup("bad@example.com")
    a.request("PATCH", f"/api/v1/admin/users/{u.me()['id']}", json={"is_active": False})
    assert u.me() is None


# ---------- payments ----------

def _enable_payments(monkeypatch):
    s = get_settings()
    monkeypatch.setattr(s, "razorpay_key_id", "rzp_test_x")
    monkeypatch.setattr(s, "razorpay_key_secret", "secret_x")
    monkeypatch.setattr(s, "razorpay_webhook_secret", "whsec_x")


def _order(user_id, order_id="order_1"):
    from server.db import session_scope
    from server.models import Payment
    with session_scope() as db:
        db.add(Payment(order_id=order_id, user_id=user_id, plan_id="pack5", amount_paise=19900, credits=5))


def test_forged_payment_signature_grants_nothing(monkeypatch):
    _enable_payments(monkeypatch)
    b = Browser()
    b.signup("buyer@example.com")
    _order(b.me()["id"])
    r = b.post("/api/v1/billing/verify", json={"razorpay_order_id": "order_1", "razorpay_payment_id": "pay_1",
                                               "razorpay_signature": "0" * 64})
    assert r.status_code == 400 and b.me()["credits"] == 0


def test_valid_payment_credits_exactly_once(monkeypatch):
    _enable_payments(monkeypatch)
    b = Browser()
    b.signup("buyer2@example.com")
    _order(b.me()["id"])
    sig = hmac.new(b"secret_x", b"order_1|pay_1", hashlib.sha256).hexdigest()
    body = {"razorpay_order_id": "order_1", "razorpay_payment_id": "pay_1", "razorpay_signature": sig}
    assert b.post("/api/v1/billing/verify", json=body).status_code == 200
    assert b.post("/api/v1/billing/verify", json=body).status_code == 200      # replay
    ev = json.dumps({"event": "payment.captured", "payload": {"payment": {"entity": {"order_id": "order_1", "id": "pay_1"}}}}).encode()
    wsig = hmac.new(b"whsec_x", ev, hashlib.sha256).hexdigest()
    assert b.c.post("/api/v1/billing/webhook", content=ev, headers={"x-razorpay-signature": wsig}).status_code == 200
    assert b.me()["credits"] == 5


def test_webhook_rejects_bad_signature(monkeypatch):
    _enable_payments(monkeypatch)
    assert Browser().c.post("/api/v1/billing/webhook", content=b"{}", headers={"x-razorpay-signature": "bad"}).status_code == 400


def test_someone_else_cannot_claim_my_order(monkeypatch):
    _enable_payments(monkeypatch)
    owner, thief = Browser(), Browser()
    owner.signup("owner@example.com"); thief.signup("thief@example.com")
    _order(owner.me()["id"])
    sig = hmac.new(b"secret_x", b"order_1|pay_1", hashlib.sha256).hexdigest()
    r = thief.post("/api/v1/billing/verify", json={"razorpay_order_id": "order_1", "razorpay_payment_id": "pay_1",
                                                   "razorpay_signature": sig})
    assert r.status_code == 404 and thief.me()["credits"] == 0


# ---------- transport / headers / misc ----------

def test_security_headers_on_every_response():
    h = Browser().get("/api/v1/health").headers
    assert h["x-content-type-options"] == "nosniff" and h["x-frame-options"] == "DENY"
    assert "frame-ancestors 'none'" in h["content-security-policy"] and h["cache-control"] == "no-store"


def test_errors_never_leak_internals(monkeypatch):
    b = Browser()
    r = b.get("/api/v1/takes/" + "z" * 32)
    assert r.status_code == 404 and "Traceback" not in r.text


def test_validation_errors_are_short():
    r = Browser().post("/api/v1/auth/login", json={"email": "not-an-email", "password": "x"})
    assert r.status_code == 422 and r.json()["detail"] == "Some fields are invalid."


def test_unknown_api_routes_are_json_404():
    r = Browser().get("/api/v1/nope")
    assert r.status_code == 404 and r.headers["content-type"].startswith("application/json")


def test_csp_allows_only_the_font_hosts_the_pages_use():
    csp = Browser().get("/api/v1/health").headers["content-security-policy"]
    style = next(d for d in csp.split("; ") if d.startswith("style-src"))
    font = next(d for d in csp.split("; ") if d.startswith("font-src"))
    assert "https://api.fontshare.com" in style and "https://fonts.googleapis.com" in style
    assert "https://cdn.fontshare.com" in font and "https://fonts.gstatic.com" in font
    assert "*" not in style and "*" not in font          # never a wildcard font/style host
