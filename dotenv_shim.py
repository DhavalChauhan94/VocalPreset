"""The audio modules (keys.py, analysis.py) read plain env vars at import time. Map our VP_* settings onto them
before anything imports those modules, so one .env configures everything."""
import os

from server.config import get_settings


def load_env():
    s = get_settings()
    if s.key_service_url:
        os.environ.setdefault("KEY_SERVICE_URL", s.key_service_url)
    if s.phantom_cmd:
        os.environ.setdefault("PHANTOM_CMD", s.phantom_cmd)
    os.environ.setdefault("PHANTOM_NO_TELEMETRY", "1")


load_env()
