"""Security audit trail + app logging. Never log passwords, tokens, cookies or full emails."""
import logging
import sys

from sqlalchemy.orm import Session

from .models import AuditLog

log = logging.getLogger("vp")


def setup_logging():
    h = logging.StreamHandler(sys.stdout)
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s %(message)s"))
    root = logging.getLogger("vp")
    if not root.handlers:
        root.addHandler(h)
    root.setLevel(logging.INFO)


def mask_email(e: str | None) -> str:
    if not e or "@" not in e:
        return "?"
    name, dom = e.split("@", 1)
    return f"{name[:2]}***@{dom}"


def audit(db: Session, action: str, user_id=None, ip: str | None = None, **detail):
    db.add(AuditLog(action=action, user_id=user_id, ip=ip, detail=detail))
    log.info("audit %s user=%s ip=%s", action, user_id, ip)
