"""Owner-scoped source authentication, separate from publication accounts."""
import json
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from pydantic import SecretStr
from sqlalchemy import select

from app.core.config import settings
from app.core.crypto import decrypt
from app.db.onboarding_models import CredentialSecret
from app.services.studio_import_http import ImportDownloadError

CONNECTION_KIND = "YOUTUBE_SOURCE_CONNECTION"


@dataclass(frozen=True)
class YoutubeSourceConnection:
    browser_profile: Path
    proxy: SecretStr = field(default_factory=lambda: SecretStr(""), repr=False)


def unavailable():
    return ImportDownloadError(
        "YOUTUBE_SOURCE_SESSION_UNAVAILABLE",
        "Подключение YouTube для получения исходников требует повторного входа. Сохранённые ролики доступны",
    )


async def for_owner(session, owner_id):
    owner = uuid.UUID(str(owner_id))
    record = await session.scalar(
        select(CredentialSecret)
        .where(CredentialSecret.user_id == owner, CredentialSecret.kind == CONNECTION_KIND)
        .order_by(CredentialSecret.created_at.desc(), CredentialSecret.id.desc())
        .limit(1)
    )
    if record is None:
        return None
    try:
        data = json.loads(decrypt(record.ciphertext))
        if data.get("version") != 1 or data.get("enabled") is not True:
            raise ValueError()
        configured = settings.youtube_source_sessions_path.strip()
        if not configured:
            raise ValueError()
        root = Path(configured).resolve(strict=True)
        directory = root / str(owner)
        profile = directory / "profile"
        if directory.is_symlink() or profile.is_symlink():
            raise ValueError()
        profile = profile.resolve(strict=True)
        if not profile.is_relative_to(root) or not profile.is_dir():
            raise ValueError()
        default = profile / "Default"
        if default.is_symlink() or (default / "Network").is_symlink() or not any(
            p.is_file() and not p.is_symlink() and p.resolve().is_relative_to(profile)
            for p in (default / "Cookies", default / "Network" / "Cookies")
        ):
            raise ValueError()
        proxy = data.get("proxy", "")
        if not isinstance(proxy, str):
            raise ValueError()
        return YoutubeSourceConnection(profile, SecretStr(proxy))
    except Exception:
        # Never disclose decrypted credentials, filesystem details or Google data.
        raise unavailable() from None
