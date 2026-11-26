"""/api/v1/admin: admins only (role checked server-side on every route). Every change is audited.
The first admin is made from the command line (python -m server.cli create-admin), never through the API."""
import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select, update
from sqlalchemy.orm import Session

from .. import pipeline as P
from ..audit import audit
from ..db import get_db
from ..deps import now, require_admin
from ..models import AuditLog, AuthSession, CreditLedger, Payment, Plan, Take, User
from ..security import client_ip

router = APIRouter(prefix="/admin", tags=["admin"], dependencies=[Depends(require_admin)])


def _user(u: User) -> dict:
    return {"id": str(u.id), "email": u.email, "name": u.name, "role": u.role, "is_active": u.is_active,
            "email_verified": u.email_verified_at is not None, "credits": u.credits, "free_used": u.free_used,
            "google": u.google_sub is not None, "locked": bool(u.locked_until and u.locked_until > now()),
            "created_at": u.created_at.isoformat(),
            "last_login_at": u.last_login_at.isoformat() if u.last_login_at else None}


@router.get("/stats")
def stats(db: Session = Depends(get_db)):
    paid = db.scalar(select(func.coalesce(func.sum(Payment.amount_paise), 0)).where(Payment.status == "paid"))
    return {"users": db.scalar(select(func.count()).select_from(User)),
            "takes": db.scalar(select(func.count()).select_from(Take)),
            "mixes_charged": db.scalar(select(func.count()).select_from(Take).where(Take.charged.is_not(None))),
            "revenue_paise": int(paid), "queue_depth": P.queue_depth()}


@router.get("/users")
def users(q: str = Query("", max_length=100), page: int = Query(1, ge=1, le=10_000), db: Session = Depends(get_db)):
    stmt = select(User)
    if q:
        like = f"%{q.lower()}%"        # bound parameter, not string-built SQL
        stmt = stmt.where(or_(func.lower(User.email).like(like), func.lower(User.name).like(like)))
    rows = db.execute(stmt.order_by(User.created_at.desc()).offset((page - 1) * 50).limit(50)).scalars()
    return {"users": [_user(u) for u in rows], "page": page}


class UserPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    role: Literal["user", "admin"] | None = None
    is_active: bool | None = None
    unlock: bool = False


@router.patch("/users/{user_id}")
def patch_user(user_id: uuid.UUID, body: UserPatch, request: Request, admin: User = Depends(require_admin),
               db: Session = Depends(get_db)):
    u = db.get(User, user_id)
    if u is None:
        raise HTTPException(404)
    if u.id == admin.id and (body.role == "user" or body.is_active is False):
        raise HTTPException(400, "You can't demote or disable your own account.")
    changes = body.model_dump(exclude_none=True)
    if body.role is not None:
        u.role = body.role
    if body.is_active is not None:
        u.is_active = body.is_active
        if not body.is_active:
            db.execute(update(AuthSession).where(AuthSession.user_id == u.id).values(revoked_at=now()))
    if body.unlock:
        u.locked_until, u.failed_logins, u.lock_count = None, 0, 0
    audit(db, "admin_user_changed", admin.id, client_ip(request), target=str(u.id), changes=changes)
    return _user(u)


class GrantIn(BaseModel):
    credits: int = Field(ge=-1000, le=1000)
    note: str = Field(default="", max_length=60)


@router.post("/users/{user_id}/credits")
def grant(user_id: uuid.UUID, body: GrantIn, request: Request, admin: User = Depends(require_admin),
          db: Session = Depends(get_db)):
    u = db.execute(select(User).where(User.id == user_id).with_for_update()).scalar_one_or_none()
    if u is None:
        raise HTTPException(404)
    if u.credits + body.credits < 0:
        raise HTTPException(400, "That would make credits negative.")
    u.credits += body.credits
    db.add(CreditLedger(user_id=u.id, delta=body.credits, reason="admin_grant", ref=body.note or str(admin.id)[:32]))
    audit(db, "admin_credits", admin.id, client_ip(request), target=str(u.id), delta=body.credits)
    return _user(u)


@router.get("/takes")
def takes(page: int = Query(1, ge=1, le=10_000), db: Session = Depends(get_db)):
    rows = db.execute(select(Take).order_by(Take.created_at.desc()).offset((page - 1) * 50).limit(50)).scalars()
    return {"takes": [{"id": t.id, "user_id": str(t.user_id) if t.user_id else None, "title": t.title,
                       "status": t.status, "charged": t.charged, "created_at": t.created_at.isoformat()} for t in rows]}


@router.get("/payments")
def payments(page: int = Query(1, ge=1, le=10_000), db: Session = Depends(get_db)):
    rows = db.execute(select(Payment).order_by(Payment.created_at.desc()).offset((page - 1) * 50).limit(50)).scalars()
    return {"payments": [{"order_id": p.order_id, "user_id": str(p.user_id), "plan_id": p.plan_id,
                          "amount_paise": p.amount_paise, "credits": p.credits, "status": p.status,
                          "created_at": p.created_at.isoformat()} for p in rows]}


@router.get("/audit")
def audit_log(page: int = Query(1, ge=1, le=10_000), db: Session = Depends(get_db)):
    rows = db.execute(select(AuditLog).order_by(AuditLog.at.desc()).offset((page - 1) * 100).limit(100)).scalars()
    return {"events": [{"at": a.at.isoformat(), "action": a.action, "user_id": str(a.user_id) if a.user_id else None,
                        "ip": str(a.ip) if a.ip else None, "detail": a.detail} for a in rows]}


class PlanIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: str = Field(pattern=r"^[a-z0-9_-]{1,32}$")
    name: str = Field(min_length=1, max_length=40)
    credits: int = Field(ge=1, le=1000)
    price_paise: int = Field(ge=100, le=10_000_000)      # Rs 1 .. Rs 1,00,000
    active: bool = True
    sort: int = Field(default=0, ge=0, le=1000)


@router.get("/plans")
def list_plans(db: Session = Depends(get_db)):
    return {"plans": [{"id": p.id, "name": p.name, "credits": p.credits, "price_paise": p.price_paise,
                       "active": p.active, "sort": p.sort} for p in db.execute(select(Plan).order_by(Plan.sort)).scalars()]}


@router.put("/plans")
def upsert_plan(body: PlanIn, request: Request, admin: User = Depends(require_admin), db: Session = Depends(get_db)):
    p = db.get(Plan, body.id) or Plan(id=body.id)
    for k, v in body.model_dump().items():
        setattr(p, k, v)
    db.add(p)
    audit(db, "admin_plan_saved", admin.id, client_ip(request), plan=body.model_dump())
    return {"ok": True}
