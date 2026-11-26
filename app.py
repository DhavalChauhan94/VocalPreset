"""Entry point: `uvicorn app:app`. The application lives in server/ (see server/main.py and ARCHITECTURE.md)."""
import os

from dotenv_shim import load_env  # noqa: F401  (side effect: settings for the audio modules)

from server.main import app  # noqa: E402,F401
from server.pipeline import (OUT, TAKES, LIVE, download_name as _download_name, ffmp3 as _ffmp3,  # noqa: E402,F401
                             title_of as _title)
