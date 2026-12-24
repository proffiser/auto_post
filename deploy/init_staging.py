"""Create independent staging application secrets once.

Run as root on the server after creating /opt/autopost-stage. The generated
Application keys do not enter Git.
"""

from __future__ import annotations

import base64
import os
import secrets
from pathlib import Path


STAGE_DIR = Path("/opt/autopost-stage")
ENV_FILE = STAGE_DIR / ".env"


def create_exclusive(path: Path, content: str, mode: int) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(content)


def main() -> None:
    if not STAGE_DIR.is_dir():
        raise SystemExit(f"Missing staging directory: {STAGE_DIR}")
    if ENV_FILE.exists():
        raise SystemExit("Staging secrets already exist; refusing to replace them")

    db_password = secrets.token_urlsafe(36)
    secret_key = secrets.token_urlsafe(48)
    fernet_key = base64.urlsafe_b64encode(os.urandom(32)).decode("ascii")
    create_exclusive(
        ENV_FILE,
        "\n".join(
            (
                "STAGE_DB_USER=autopost_stage",
                "STAGE_DB_NAME=autopost_stage",
                f"STAGE_DB_PASSWORD={db_password}",
                "STAGE_FRONTEND_PORT=8091",
                f"SECRET_KEY={secret_key}",
                f"FERNET_KEY={fernet_key}",
                "STAGE_POSTING_ENABLED=false",
                "STAGE_WARMUP_ENABLED=false",
                "STAGE_MONITORING_ENABLED=false",
                "STAGE_TELEGRAM_BOT_TOKEN=",
                "STAGE_POSTMYPOST_TOKEN=",
                "SCHEDULER_ENABLED=true",
                "",
            )
        ),
        0o600,
    )


if __name__ == "__main__":
    main()
