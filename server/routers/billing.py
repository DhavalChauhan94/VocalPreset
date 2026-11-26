"""/api/v1/billing: rupee credit packs via Razorpay (orders API + checkout.js).

Money rules:
  * prices live in the DB in paise; the client only ever sends a plan id, never an amount
  * credits are granted only after the HMAC signature checks out (checkout callback or signed webhook)
  * granting is idempotent: one payment id can credit once, however many times callbacks arrive
Without VP_RAZORPAY_* keys the paywall still lists the packs, and admins can grant credits by hand.
"""
import hashlib
import hmac
import json

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import ratelimit
from ..audit import audit, log
from ..config import get_settings
from ..db import get_db
from ..deps import now, require_user
from ..models import CreditLedger, Payment, Plan, User
from ..security import client_ip

router = APIRouter(prefix="/billing", tags=["billing"])
RZP = "https://api.razorpay.com/v1"


@router.get("/plans")
def plans(db: Session = Depends(get_db)):
    s = get_settings()
    rows = db.execute(select(Plan).where(Plan.active).order_by(Plan.sort)).scalars()
    return {"currency": s.currency, "payments_enabled": s.payments_enabled,
            "plans": [{"id": p.id, "name": p.name, "credits": p.credits, "price_paise": p.price_paise} for p in rows]}


class OrderIn(BaseModel):
    plan_id: str = Field(min_length=1, max_length=32)


@router.post("/orders")
def create_order(body: OrderIn, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    s = get_settings()
    if not s.payments_enabled:
        raise HTTPException(503, "Online payment isn't switched on yet. Contact us to buy credits.")
    ratelimit.enforce(f"order:{user.id}", 10, 3600, "payment attempts")
    plan = db.get(Plan, body.plan_id)
    if plan is None or not plan.active:
        raise HTTPException(404, "Unknown pack.")
    try:
        r = httpx.post(f"{RZP}/orders", auth=(s.razorpay_key_id, s.razorpay_key_secret), timeout=15, json={
            "amount": plan.price_paise, "currency": s.currency, "receipt": f"vp-{user.id.hex[:20]}",
            "notes": {"user_id": str(user.id), "plan_id": plan.id}})
        r.raise_for_status()
        order = r.json()
    except Exception:
        log.exception("razorpay order failed")
        raise HTTPException(502, "Couldn't start the payment. Try again in a minute.")
    db.add(Payment(order_id=order["id"], user_id=user.id, plan_id=plan.id, amount_paise=plan.price_paise,
                   credits=plan.credits))
    audit(db, "order_created", user.id, client_ip(request), order=order["id"], plan=plan.id)
    return {"order_id": order["id"], "amount": plan.price_paise, "currency": s.currency, "key_id": s.razorpay_key_id,
            "name": "VocalPreset", "description": plan.name, "prefill": {"email": user.email, "name": user.name or ""}}


def _grant(db: Session, order_id: str, payment_id: str, source: str, ip: str | None = None) -> Payment | None:
    pay = db.execute(select(Payment).where(Payment.order_id == order_id).with_for_update()).scalar_one_or_none()
    if pay is None:
        return None
    if pay.status == "paid":
        return pay                                  # already credited: idempotent
    u = db.execute(select(User).where(User.id == pay.user_id).with_for_update()).scalar_one()
    pay.status, pay.payment_id, pay.paid_at = "paid", payment_id, now()
    u.credits += pay.credits
    db.add(CreditLedger(user_id=u.id, delta=pay.credits, reason="purchase", ref=payment_id))
    audit(db, "payment_captured", u.id, ip, order=order_id, payment=payment_id, credits=pay.credits, via=source)
    return pay


class VerifyIn(BaseModel):
    razorpay_order_id: str = Field(max_length=64)
    razorpay_payment_id: str = Field(max_length=64)
    razorpay_signature: str = Field(max_length=128)


@router.post("/verify")
def verify(body: VerifyIn, request: Request, user: User = Depends(require_user), db: Session = Depends(get_db)):
    s = get_settings()
    if not s.payments_enabled:
        raise HTTPException(503)
    ratelimit.enforce(f"verify:{user.id}", 20, 3600, "attempts")
    want = hmac.new(s.razorpay_key_secret.encode(), f"{body.razorpay_order_id}|{body.razorpay_payment_id}".encode(),
                    hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, body.razorpay_signature):
        audit(db, "payment_bad_signature", user.id, client_ip(request), order=body.razorpay_order_id)
        raise HTTPException(400, "Payment couldn't be verified.")
    pay = db.get(Payment, body.razorpay_order_id)
    if pay is None or pay.user_id != user.id:
        raise HTTPException(404, "Unknown order.")
    _grant(db, body.razorpay_order_id, body.razorpay_payment_id, "checkout", client_ip(request))
    db.flush()
    return {"ok": True, "credits": db.get(User, user.id).credits}


@router.post("/webhook")
async def webhook(request: Request, db: Session = Depends(get_db)):
    """Razorpay -> us, for payments whose browser tab closed before /verify. Signed with the webhook secret."""
    s = get_settings()
    if not s.razorpay_webhook_secret:
        raise HTTPException(404)
    raw = await request.body()
    if len(raw) > 1_000_000:
        raise HTTPException(413)
    want = hmac.new(s.razorpay_webhook_secret.encode(), raw, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, request.headers.get("x-razorpay-signature", "")):
        raise HTTPException(400)
    ev = json.loads(raw)
    if ev.get("event") in ("payment.captured", "order.paid"):
        p = ev.get("payload", {}).get("payment", {}).get("entity", {})
        if p.get("order_id") and p.get("id"):
            _grant(db, p["order_id"], p["id"], "webhook")
    return {"ok": True}


@router.get("/history")
def history(user: User = Depends(require_user), db: Session = Depends(get_db)):
    rows = db.execute(select(CreditLedger).where(CreditLedger.user_id == user.id)
                      .order_by(CreditLedger.created_at.desc()).limit(100)).scalars()
    return {"entries": [{"delta": r.delta, "reason": r.reason, "at": r.created_at.isoformat()} for r in rows]}
