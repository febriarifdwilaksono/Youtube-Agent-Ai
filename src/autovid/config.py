"""Runtime configuration read from environment variables (.env)."""
from __future__ import annotations

import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _load_dotenv(path: Path) -> None:
    """Read .env when running without Docker (Docker passes it via env_file)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_dotenv(ROOT / ".env")


def _int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, default))
    except (TypeError, ValueError):
        return default


DATA_DIR = Path(os.getenv("AUTOVID_DATA_DIR") or ROOT / "data")
DB_PATH = DATA_DIR / "autovid.db"
WORK_DIR = DATA_DIR / "work"          # per-job temporary files
OUTPUT_DIR = DATA_DIR / "output"      # finished MP4s
MUSIC_DIR = DATA_DIR / "music"        # optional royalty-free background tracks (*.mp3)
SECRET_KEY_FILE = DATA_DIR / ".secret.key"

DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "")
MAX_CONCURRENT_JOBS = max(1, _int("MAX_CONCURRENT_JOBS", 2))
KEEP_VIDEOS_DAYS = max(0, _int("KEEP_VIDEOS_DAYS", 3))
KEEP_LOGS_DAYS = max(1, _int("KEEP_LOGS_DAYS", 30))
OAUTH_REDIRECT_URI = os.getenv("OAUTH_REDIRECT_URI", "http://localhost:8501")

MAX_JOB_ATTEMPTS = 3
SCHEDULER_TICK_SECONDS = 60
# A posting slot missed for longer than this (e.g. the PC was off) is skipped
# instead of producing a burst of videos when the app comes back.
MISSED_SLOT_GRACE_MINUTES = 120

for _d in (DATA_DIR, WORK_DIR, OUTPUT_DIR, MUSIC_DIR):
    _d.mkdir(parents=True, exist_ok=True)
