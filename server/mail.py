"""Outgoing email. With no VP_SMTP_URL (local), messages are written to out/mail/ so links can be tested by hand."""
import logging
import os
import smtplib
import ssl
import time
from email.message import EmailMessage
from urllib.parse import unquote, urlparse

from .config import get_settings

log = logging.getLogger("vp.mail")


def mail_dir():
    base = get_settings().data_dir or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "out")
    return os.path.join(base, "mail")


def send(to: str, subject: str, body: str):
    s = get_settings()
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = s.mail_from, to, subject
    msg.set_content(body)
    if not s.smtp_url:
        os.makedirs(mail_dir(), mode=0o700, exist_ok=True)
        path = os.path.join(mail_dir(), f"{int(time.time() * 1000)}-{os.urandom(3).hex()}.eml")
        with open(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600), "w") as f:
            f.write(msg.as_string())
        log.info("mail written to %s (no SMTP configured)", path)
        return
    u = urlparse(s.smtp_url)                 # smtp+starttls://user:pass@host:587  or  smtps://user:pass@host:465
    ctx = ssl.create_default_context()
    if u.scheme == "smtps":
        srv = smtplib.SMTP_SSL(u.hostname, u.port or 465, context=ctx, timeout=15)
    else:
        srv = smtplib.SMTP(u.hostname, u.port or 587, timeout=15)
        srv.starttls(context=ctx)
    with srv:
        if u.username:
            srv.login(unquote(u.username), unquote(u.password or ""))
        srv.send_message(msg)
