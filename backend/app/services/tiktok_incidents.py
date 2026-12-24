"""Pause new auth attempts on matching failures across independent resources."""
from collections import defaultdict
from datetime import UTC, datetime, timedelta
from sqlalchemy import select, text
from app.core.config import settings
from app.db.tiktok_onboarding_models import TikTokAuthJob, TikTokOnboardingAccount, TikTokPlatformIncident
from app.db.onboarding_models import OnboardingProxy
from app.services.onboarding_geo import utc

# Credential errors, unknown UI and individual security checks are not
# evidence of a platform outage.
SIGNALS = {"AUTH_RATE_LIMITED", "PASSWORD_RATE_LIMITED", "OTP_RATE_LIMITED",
           "NETWORK_TIMEOUT", "AUTH_TIMEOUT", "EMAIL_VERIFICATION_FAILED",
           "SESSION_COMMIT_UNCONFIRMED"}


async def guard_lock(session, user_id):
    if session.get_bind().dialect.name == "postgresql":
        await session.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                              {"key": "tiktok-incident:" + str(user_id)})


async def current(session, user_id):
    now = datetime.now(UTC)
    incident = await session.scalar(select(TikTokPlatformIncident).where(
        TikTokPlatformIncident.user_id == user_id,
        TikTokPlatformIncident.status == "OPEN",
    ).order_by(TikTokPlatformIncident.detected_at.desc()).limit(1))
    if incident and utc(incident.expires_at) > now:
        return incident
    return None


def public(incident):
    if not incident:
        return None
    return {"id": str(incident.id), "code": "PLATFORM_INCIDENT_SUSPECTED",
            "errorCode": incident.error_code, "detectedAt": incident.detected_at,
            "expiresAt": incident.expires_at, "evidence": incident.evidence}


async def detect(session, user_id):
    await guard_lock(session, user_id)
    if incident := await current(session, user_id):
        return incident
    now = datetime.now(UTC)
    after = now - timedelta(seconds=settings.tiktok_incident_window_sec)
    previous = await session.scalar(select(TikTokPlatformIncident).where(
        TikTokPlatformIncident.user_id == user_id,
    ).order_by(TikTokPlatformIncident.detected_at.desc()).limit(1))
    if previous:
        # A manual resume/expired circuit must not reopen on the same samples.
        after = max(after, utc(previous.resumed_at or previous.expires_at))
    rows = (await session.execute(select(
        TikTokAuthJob.last_error_code, TikTokAuthJob.account_id,
        TikTokAuthJob.device_id, TikTokAuthJob.proxy_id, OnboardingProxy.real_ip,
        TikTokOnboardingAccount.account_geo_country,
    ).join(TikTokOnboardingAccount, TikTokOnboardingAccount.id == TikTokAuthJob.account_id)
      .join(OnboardingProxy, OnboardingProxy.id == TikTokAuthJob.proxy_id)
      .where(TikTokAuthJob.user_id == user_id, TikTokAuthJob.finished_at > after,
             TikTokAuthJob.last_error_code.in_(SIGNALS)))).all()
    groups = defaultdict(list)
    for row in rows:
        groups[row[0]].append(row)
    for error, samples in groups.items():
        counts = {
            "accounts": len({r[1] for r in samples}),
            "devices": len({r[2] for r in samples}),
            "proxies": len({r[4] for r in samples if r[4]}),
            "countries": len({r[5] for r in samples if r[5]}),
        }
        if counts["accounts"] < settings.tiktok_incident_min_accounts or min(
            counts["devices"], counts["proxies"], counts["countries"]
        ) < 2:
            continue
        incident = TikTokPlatformIncident(
            user_id=user_id, error_code=error, status="OPEN", detected_at=now,
            expires_at=now + timedelta(seconds=settings.tiktok_incident_pause_sec),
            evidence=counts)
        session.add(incident)
        await session.flush()
        return incident
    return None


async def resume(session, user_id):
    await guard_lock(session, user_id)
    incident = await current(session, user_id)
    if incident:
        incident.status = "RESUMED"
        incident.resumed_at = datetime.now(UTC)
    return incident
