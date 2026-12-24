"""Reuse the owner's existing Nerra proxies; countries come from checked exit IPs."""

import asyncio
from datetime import UTC, datetime, timedelta
from urllib.parse import urlsplit, unquote

from sqlalchemy import select
from app.core.config import settings
from app.core.crypto import encrypt
from app.db.models import Account, User
from app.db.onboarding_models import OnboardingProxy, CredentialSecret
from app.services import proxies
from app.services.onboarding_geo import proxy_url, probe_proxy, utc, OnboardingError


def parsed_proxy(raw):
    parsed = urlsplit(proxies.normalize(raw) or "")
    if (
        parsed.scheme not in {"http", "https", "socks5", "socks5h"}
        or not parsed.hostname
        or not parsed.port
    ):
        raise ValueError("INVALID_PROXY")
    username, password = unquote(parsed.username or ""), unquote(parsed.password or "")
    if len(parsed.hostname) > 255 or len(username) > 512 or len(password) > 512:
        raise ValueError("INVALID_PROXY")
    return parsed, (parsed.hostname.casefold(), parsed.port, username, password)


async def sync_account_proxies(session, user_id, force=False):
    # Serialize imports with manual proxy creation and account placement.
    await session.execute(select(User.id).where(User.id == user_id).with_for_update())
    pool = list(
        await session.scalars(
            select(OnboardingProxy).where(OnboardingProxy.user_id == user_id)
        )
    )
    known = {}
    for row in pool:
        try:
            _, key = parsed_proxy(await proxy_url(session, row))
            known[key] = row
        except (ValueError, proxies.ProxyFormatError, OnboardingError):
            continue
    existing = await session.scalars(
        select(Account.proxy)
        .where(Account.user_id == user_id, Account.proxy.is_not(None))
        .distinct()
    )
    for raw in existing:
        try:
            parsed, key = parsed_proxy(raw)
        except (ValueError, proxies.ProxyFormatError):
            continue
        if key in known:
            continue
        row = OnboardingProxy(
            user_id=user_id,
            name=f"Nerra {parsed.hostname}:{parsed.port}"[:120],
            host=parsed.hostname,
            port=parsed.port,
            proxy_type=parsed.scheme,
            provider="NERRA",
            sharing_policy="EXCLUSIVE_DEVICE",
        )
        for field, value, kind in (
            ("username_secret_id", key[2], "PROXY_USERNAME"),
            ("password_secret_id", key[3], "PROXY_PASSWORD"),
        ):
            if value:
                secret = CredentialSecret(
                    user_id=user_id, kind=kind, ciphertext=encrypt(value)
                )
                session.add(secret)
                await session.flush()
                setattr(row, field, secret.id)
        session.add(row)
        pool.append(row)
        known[key] = row
    await session.flush()
    cutoff = datetime.now(UTC) - timedelta(
        seconds=settings.instagram_proxy_check_ttl_sec
    )
    prepared = []
    for row in pool:
        if not force and row.last_checked_at and utc(row.last_checked_at) > cutoff:
            continue
        try:
            url = await proxy_url(session, row)
        except OnboardingError:
            row.status = "UNAVAILABLE"
            row.last_checked_at = datetime.now(UTC)
            continue
        prepared.append((row, url))
    concurrency = asyncio.Semaphore(4)

    async def inspect(row, url):
        async with concurrency:
            await probe_proxy(row, url)

    await asyncio.gather(*(inspect(row, url) for row, url in prepared))
    await session.flush()
