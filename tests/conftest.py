"""Tests run against their own database (vocalpreset_test), Redis db 12 and a temp data folder, so they can never
touch real accounts or a running server's files. Set before anything imports the app."""
import os
import re
import tempfile

_env = {}
for line in open(os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")):
    m = re.match(r"^(VP_[A-Z_]+)=(.*)$", line.strip())
    if m:
        _env[m.group(1)] = m.group(2)
os.environ.update({
    "VP_ENV": "test",
    "VP_SECRET_KEY": _env["VP_SECRET_KEY"],
    "VP_DATABASE_URL": _env["VP_DATABASE_URL"].rsplit("/", 1)[0] + "/vocalpreset_test",
    "VP_MIGRATION_DATABASE_URL": _env["VP_MIGRATION_DATABASE_URL"].rsplit("/", 1)[0] + "/vocalpreset_test",
    "VP_REDIS_URL": "redis://127.0.0.1:6379/12",
    "VP_DATA_DIR": tempfile.mkdtemp(prefix="vp-test-"),
    "VP_PUBLIC_URL": "http://testserver",
    "VP_SMTP_URL": "", "VP_GOOGLE_CLIENT_ID": "", "VP_RAZORPAY_KEY_ID": "",
    "KEY_SERVICE_URL": "http://127.0.0.1:9/detect-key",
})

import pytest  # noqa: E402
from sqlalchemy import create_engine, text  # noqa: E402

_owner = create_engine(os.environ["VP_MIGRATION_DATABASE_URL"])


@pytest.fixture(autouse=True)
def clean_state():
    """Empty tables (as the owner role: the app role isn't allowed to TRUNCATE) and rate-limit counters."""
    with _owner.begin() as c:
        c.execute(text("TRUNCATE vp.audit_log, vp.credit_ledger, vp.payments, vp.email_tokens, vp.sessions, "
                       "vp.takes, vp.users RESTART IDENTITY CASCADE"))
    from server import pipeline, ratelimit
    ratelimit.reset_all()
    pipeline.LIVE.clear()
    pipeline.RESTORING.clear()
    yield
