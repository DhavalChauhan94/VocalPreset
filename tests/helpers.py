"""Test helpers: a browser-like client (cookies + CSRF header) and a fake, instant analysis step."""
import glob
import os
import re

from fastapi.testclient import TestClient

import app
from server import pipeline as P
from server.mail import mail_dir


class Browser:
    def __init__(self):
        self.c = TestClient(app.app)
        self.c.get("/api/v1/auth/me")

    @property
    def csrf(self):
        return self.c.cookies.get("vp_csrf")

    def get(self, path, **kw):
        return self.c.get(path, **kw)

    def post(self, path, json=None, files=None, headers=None, **kw):
        h = {"x-csrf-token": self.csrf or "", **(headers or {})}
        return self.c.post(path, json=json, files=files, headers=h, **kw)

    def request(self, method, path, **kw):
        h = {"x-csrf-token": self.csrf or "", **kw.pop("headers", {})}
        return self.c.request(method, path, headers=h, **kw)

    def signup(self, email, password="a long good password", name=None):
        return self.post("/api/v1/auth/signup", json={"email": email, "password": password, "name": name})

    def login(self, email, password="a long good password"):
        return self.post("/api/v1/auth/login", json={"email": email, "password": password})

    def me(self):
        return self.get("/api/v1/auth/me").json()["user"]

    def upload(self, data=b"RIFF fake audio"):
        return self.post("/api/v1/takes", files={"vocal": ("Recording (154).wav", data, "audio/wav")})


def last_link(email, kind="verify"):
    for f in sorted(glob.glob(os.path.join(mail_dir(), "*.eml")), reverse=True):
        body = open(f).read()
        if f"To: {email}" in body and (m := re.search(kind + r"=([A-Za-z0-9_-]+)", body)):
            return m.group(1)
    raise AssertionError(f"no {kind} mail for {email}")


def fake_pipeline(monkeypatch):
    """Analysis finishes instantly; heavy renders are recorded, not run (the audio code has its own tests)."""
    def analyse(tid):
        P.LIVE[tid].update(status="analysed", stage="Analysed", plan=[{"id": "x", "label": "x"}])
        P.save(tid)
    ran = []
    monkeypatch.setattr(P, "analyse_take", analyse)
    monkeypatch.setattr(P, "start_restore_if_needed", lambda tid, prestart=True: None)

    class Inline:
        @staticmethod
        def submit(fn, *a):
            fn(*a)
    monkeypatch.setattr(P, "LIGHT", Inline)
    monkeypatch.setattr(P, "submit_heavy", lambda fn, *a: ran.append((fn.__name__, a)))
    return ran


def make_admin(email):
    from sqlalchemy import update
    from server.db import session_scope
    from server.models import User
    with session_scope() as db:
        db.execute(update(User).where(User.email == email).values(role="admin"))


def verify(b: Browser, email):
    assert b.post("/api/v1/auth/verify-email", json={"token": last_link(email)}).status_code == 200
