"""Local YouTube pilot using a separate PostgreSQL database and media folder.

Run from backend: .venv/Scripts/python.exe tools/youtube_pilot.py
Reads the API key from backend/.env; never copies it into source or reports.
"""

import asyncio
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import settings
from sqlalchemy.engine import make_url

settings.database_url = make_url(settings.database_url).set(
    database="autopost_youtube_pilot").render_as_string(hide_password=False)
settings.storage_path = Path(__file__).resolve().parents[1] / "storage" / "youtube-pilot"
settings.log_dir = settings.storage_path / "logs"
settings.posting_enabled = False
settings.monitoring_enabled = False
settings.warmup_activity_enabled = False
settings.vmos_warmup_enabled = False
settings.vmos_publishing_enabled = False
settings.cookie_secure = False
settings.role = "all"
settings.scheduler_enabled = True
os.environ["FFMPEG_PRESET"] = "ultrafast"

if __name__ == "__main__":
    if sys.platform == "win32":
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    import uvicorn

    uvicorn.run("app.main:app", host="127.0.0.1", port=8000, log_level="warning")
