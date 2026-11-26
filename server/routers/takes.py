"""/api/v1/takes and /api/v1/files: upload -> analyse -> (key) -> fix -> mix, plus downloads.

Access rules (checked on every call, never trusted from the client):
  * a take belongs to one user, or to one guest cookie until that guest signs in (then it moves to the account)
  * someone else's take answers 404, exactly like a take that doesn't exist (no ID probing)
  * Fix (the paid step) needs a signed-in account with a confirmed email; the first process is free,
    after that each new take costs one credit. Re-mixing a take already paid for is free.
"""
import os
import re
import uuid

from fastapi import APIRouter, Depends, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from typing import Literal
from urllib.parse import quote

import engine
import fixer

from .. import pipeline as P
from .. import ratelimit
from ..audit import audit
from ..config import get_settings
from ..db import get_db, session_scope
from ..deps import ensure_guest, get_owned_take, guest_hash, now, optional_user, owner_filter, require_user
from ..models import CreditLedger, Plan, Take, User
from ..security import client_ip

router = APIRouter(tags=["takes"])
KEY_RE = re.compile(r"^[A-G]#? (major|minor)$")


def _save_upload(up: UploadFile, final_path: str):
    """Stream to disk with a hard cap (Content-Length can lie). Files are 0600, outside any served folder."""
    cap = get_settings().max_upload_mb * 1024 * 1024
    n = 0
    fd = os.open(final_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            while chunk := up.file.read(1 << 20):
                n += len(chunk)
                if n > cap:
                    raise HTTPException(413, f"File over {get_settings().max_upload_mb} MB.")
                f.write(chunk)
        if n == 0:
            raise HTTPException(422, "That file is empty.")
    except BaseException:
        P._unlink(final_path)
        raise


def _ext(filename: str | None) -> str:
    e = os.path.splitext(filename or "")[1].lower()
    return e if e in P.MEDIA_EXT else ".bin"          # ffmpeg sniffs the content; the name is only a hint


def _limits(request: Request, user: User | None):
    ip = client_ip(request)
    if user is None:
        ratelimit.enforce(f"upload:ip:{ip}", 6, 3600, "uploads")
    else:
        ratelimit.enforce(f"upload:user:{user.id}", 40, 3600, "uploads")
        ratelimit.enforce(f"upload:ip:{ip}:auth", 80, 3600, "uploads")


@router.get("/sounds")
def sounds():
    out = []
    for sid, meta in engine.SOUNDS.items():
        p = engine.load_sound(sid)
        live = [s for s in p["chain"] if s["enabled"]]
        out.append({"id": sid, **meta, "chain": [s["plugin"] for s in live],
                    "skipped": [s["plugin"] for s in live if s["type"] == "unknown"],
                    "autotune": any(s["type"] == "pitcher" for s in live)})
    return {"sounds": out, "parts": list(engine.ROLE)}


@router.get("/ir/{style}.wav")
def reverb_ir(style: str):
    if style not in fixer.REVERB_STYLES:
        raise HTTPException(404)
    return FileResponse(os.path.join(fixer.IR_DIR, f"{style}.wav"), media_type="audio/wav",
                        headers={"Cache-Control": "public, max-age=86400"})


@router.post("/takes", status_code=201)
def create_take(request: Request, response: Response, vocal: UploadFile = File(...),
                user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    _limits(request, user)
    g = None if user else ensure_guest(request, response)
    active = db.scalar(select(func.count()).select_from(Take).where(
        owner_filter(user, g), Take.status == "analysing"))
    if active >= (3 if user else 1):
        raise HTTPException(429, "Wait for your current upload to finish analysing.")
    tid = uuid.uuid4().hex                              # 128-bit, unguessable
    path = os.path.join(P.TAKES, f"{tid}_in{_ext(vocal.filename)}")
    _save_upload(vocal, path)
    state = {"id": tid, "input": path, "title": P.title_of(vocal.filename), "status": "analysing",
             "stage": "Listening to your take", "slot": None, "t0": __import__("time").time()}
    db.add(Take(id=tid, user_id=user.id if user else None, guest_hash=g, title=state["title"], status="analysing",
                state=state, expires_at=P.expiry(user)))
    db.commit()
    P.LIVE[tid] = state
    if user is not None:
        P.start_restore_if_needed(tid)
    P.LIGHT.submit(P.analyse_take, tid)
    return {"id": tid}


@router.get("/takes")
def list_takes(user: User = Depends(require_user), db: Session = Depends(get_db)):
    rows = db.execute(select(Take).where(Take.user_id == user.id, Take.expires_at > now())
                      .order_by(Take.created_at.desc()).limit(50)).scalars()
    return {"takes": [{"id": t.id, "title": t.title, "status": t.status, "charged": t.charged,
                       "created_at": t.created_at.isoformat(), "expires_at": t.expires_at.isoformat()} for t in rows]}


@router.get("/takes/{tid}")
def get_take(tid: str, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    row = get_owned_take(tid, request, db, user)
    t = P.load(tid, row)
    if t is None:
        raise HTTPException(404, "Take not found.")
    return {**P.public_view(t), "charged": row.charged}


@router.delete("/takes/{tid}")
def delete_take(tid: str, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    row = get_owned_take(tid, request, db, user)
    if row.status in ("fixing", "mixing") or P.rechecking(tid):
        raise HTTPException(409, "Wait until this take finishes processing.")
    db.delete(row)
    db.commit()
    P.LIVE.pop(tid, None)
    P.RESTORING.pop(tid, None)
    P._restore_claimed.discard(tid)
    P.delete_files(tid)
    return {"ok": True}


@router.post("/takes/{tid}/key")
def take_key(tid: str, request: Request, beat: UploadFile | None = File(None),
             user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    row = get_owned_take(tid, request, db, user)
    ratelimit.enforce(f"key:{user.id if user else client_ip(request)}", 20, 3600, "key detections")
    t = P.load(tid, row)
    if t is None or t.get("status") not in ("analysed", "done"):
        raise HTTPException(409, "Wait for the analysis to finish.")
    if beat is not None and beat.filename:
        path = os.path.join(P.TAKES, f"{tid}_beat{_ext(beat.filename)}")
        P._unlink(path)
        _save_upload(beat, path)
        t["beat"] = path
    try:
        return P.detect_key(tid)
    except ValueError as e:      # silent audio / no sung notes: a message written for people
        raise HTTPException(422, str(e)[:200])


class FixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    autotune: Literal["off", "light", "medium", "heavy"] = "off"
    key: str | None = Field(default=None, max_length=10)
    style: Literal["rap", "melodic", "pop"] = fixer.DEFAULT_STYLE


def _paywall(db: Session) -> dict:
    plans = db.execute(select(Plan).where(Plan.active).order_by(Plan.sort)).scalars()
    return {"code": "payment_required", "message": "You've used your free mix. Pick a pack to keep going.",
            "currency": get_settings().currency,
            "plans": [{"id": p.id, "name": p.name, "credits": p.credits, "price_paise": p.price_paise} for p in plans]}


def _refund(tid: str, user_id):
    """Called by the worker if the render fails: give back what Fix took."""
    with session_scope() as db:
        take = db.execute(select(Take).where(Take.id == tid).with_for_update()).scalar_one_or_none()
        u = db.execute(select(User).where(User.id == user_id).with_for_update()).scalar_one_or_none()
        if take is None or u is None or take.charged not in ("free", "credit"):
            return
        if take.charged == "credit":
            u.credits += 1
            db.add(CreditLedger(user_id=u.id, delta=1, reason="refund", ref=tid))
        else:
            u.free_used = max(0, u.free_used - 1)
            db.add(CreditLedger(user_id=u.id, delta=0, reason="free_refund", ref=tid))
        take.charged = None


@router.post("/takes/{tid}/fix")
def take_fix(tid: str, req: FixRequest, request: Request, user: User = Depends(require_user),
             db: Session = Depends(get_db)):
    ratelimit.enforce(f"fix:{user.id}", 15, 3600, "mixes")
    if req.key is not None and not KEY_RE.match(req.key):
        raise HTTPException(422, 'key must look like "A minor" or "F# major"')
    u = db.execute(select(User).where(User.id == user.id).with_for_update()).scalar_one()   # serialise charging
    row = get_owned_take(tid, request, db, u, for_update=True)
    t = P.load(tid, row)
    if t is None or "plan" not in t or t.get("status") not in ("analysed", "done", "error"):
        raise HTTPException(409, "Wait for the analysis to finish.")
    busy = db.scalar(select(func.count()).select_from(Take).where(Take.user_id == u.id, Take.status == "fixing"))
    # a mix that's playable but still re-checking holds a heavy worker: it counts toward "one mix at a time"
    busy = busy or any(P.rechecking(i) for i in db.scalars(select(Take.id).where(Take.user_id == u.id, Take.status == "done")))
    if busy:
        raise HTTPException(429, "One mix at a time: wait for your current mix to finish.")

    s = get_settings()
    charge = row.charged
    new_charge = charge is None
    if new_charge:
        if u.role == "admin":
            charge = "admin"
        elif u.free_used < s.free_processes:
            if u.email_verified_at is None:
                raise HTTPException(403, detail={"code": "email_unverified",
                                                 "message": "Confirm your email first: we sent you a link."})
            u.free_used += 1
            charge = "free"
            db.add(CreditLedger(user_id=u.id, delta=0, reason="free", ref=tid))
        elif u.credits > 0:
            u.credits -= 1
            charge = "credit"
            db.add(CreditLedger(user_id=u.id, delta=-1, reason="use", ref=tid))
        else:
            raise HTTPException(402, detail=_paywall(db))
        row.charged = charge
        audit(db, "take_charged", u.id, client_ip(request), take=tid, how=charge)

    for k in ("analysis_after", "analysis_after_error", "score_after", "fixed", "error", "key"):
        t.pop(k, None)
    t.update(status="fixing", stage="Waiting for a free mixing slot", t_fix=__import__("time").time(),
             autotune=req.autotune, style=req.style, style_label=fixer.STYLES[req.style]["label"])
    row.status, row.state = "fixing", P._jsonable(t)
    db.commit()
    P.start_restore_if_needed(tid, prestart=False)
    on_fail = (lambda: _refund(tid, u.id)) if new_charge and charge in ("free", "credit") else None
    try:
        P.submit_heavy(P.fix_take, tid, req.autotune, req.key, req.style, on_fail)
    except P.Busy:
        if on_fail:
            on_fail()
        t.update(status="analysed", stage="Analysed")
        P.save(tid)
        raise HTTPException(503, "The studio is busy right now. You weren't charged; try again in a minute.",
                            headers={"Retry-After": "60"})
    return {"id": tid, "charged": charge}


class MixRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    mix: float | None = Field(default=None, ge=0, le=1)
    reverb: float | None = Field(default=None, ge=0, le=1)
    reverb_style: str | None = Field(default=None, max_length=20)
    delay: float | None = Field(default=None, ge=0, le=1)
    delay_style: str | None = Field(default=None, max_length=20)
    feedback: float | None = Field(default=None, ge=0, le=1)
    width: float | None = Field(default=None, ge=0, le=2)
    mod: float | None = Field(default=None, ge=0, le=1)
    brightness: float | None = Field(default=None, ge=-1, le=1)
    warmth: float | None = Field(default=None, ge=-1, le=1)
    reset: bool = False


@router.post("/takes/{tid}/mix")
def take_mix(tid: str, req: MixRequest, request: Request, user: User = Depends(require_user),
             db: Session = Depends(get_db)):
    ratelimit.enforce(f"mix:{user.id}", 60, 3600, "exports")
    row = get_owned_take(tid, request, db, user)
    t = P.load(tid, row)
    if t is None or t.get("status") not in ("done", "mixing") or "duck" not in t or not row.charged:
        raise HTTPException(409, "Fix the take first.")
    style = t.get("style")
    s = fixer.settings(style=style) if req.reset else fixer.settings(
        {**t.get("settings", {}), **req.model_dump(exclude_none=True, exclude={"reset"})}, style)   # clamps + validates
    version = t.get("mix_version", 0) + 1
    t.update(status="mixing", stage="Exporting your mix", mix_version=version, mix_error=None)
    try:
        P.submit_heavy(P.mix_take, tid, version, s)
    except P.Busy:
        t.update(status="done", stage="Done")
        raise HTTPException(503, "The studio is busy right now; try again in a minute.", headers={"Retry-After": "60"})
    return {"version": version, "settings": s}


@router.get("/files/{name}")
def file(name: str, request: Request, user: User | None = Depends(optional_user), db: Session = Depends(get_db)):
    m = P.SERVABLE.match(name)
    if not m:
        raise HTTPException(404)
    tid = m.group(1) or m.group(4)
    row = get_owned_take(tid, request, db, user)            # only the owner can download, even with the URL
    is_render = "_raw" not in name
    if is_render and not row.charged:          # renders are what people pay for
        raise HTTPException(404)
    path = os.path.join(P.OUT, name)
    if not os.path.isfile(path):
        raise HTTPException(404)
    ext = name.rsplit(".", 1)[1]
    t = P.load(tid, row) or {}
    nice = P.download_name(t, ext) if ext in ("mp3", "wav") and is_render and "style" in t else f"vocalpreset-{name}"
    disp = f"attachment; filename=\"{nice}\"; filename*=utf-8''{quote(nice)}"
    return FileResponse(path, media_type=P.MIME[ext],
                        headers={"Content-Disposition": disp, "Cache-Control": "private, no-store"})
