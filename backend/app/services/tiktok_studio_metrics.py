"""Opt-in, encrypted browser sessions for read-only TikTok Studio metrics."""
from dataclasses import replace
from datetime import UTC, datetime
import json

from app.core.crypto import decrypt, encrypt
from app.services import tiktok_publisher

SESSION_KEY = "tiktok_studio_metrics"


class StudioSessionError(ValueError):
    pass


def _state(value):
    if not isinstance(value, dict) or not isinstance(value.get("cookies"), list):
        raise StudioSessionError("STUDIO_SESSION_INVALID")
    cookies = [c for c in value["cookies"] if isinstance(c, dict)
               and isinstance(c.get("domain"), str)
               and (c["domain"].lstrip(".") == "tiktok.com"
                    or c["domain"].endswith(".tiktok.com"))]
    now = datetime.now(UTC).timestamp()
    if not any(c.get("name") == "sessionid" and isinstance(c.get("value"), str) and c["value"]
               and (c.get("expires", -1) == -1 or isinstance(c.get("expires"), (int, float))
                    and c["expires"] > now) for c in cookies):
        raise StudioSessionError("STUDIO_SESSION_EXPIRED")
    # Cookie values never leave this service's server-side callers.
    return {"cookies": cookies, "origins": []}


def configured(account) -> bool:
    return SESSION_KEY in (account.session_data or {})


def load_session(account):
    envelope = (account.session_data or {}).get(SESSION_KEY)
    if envelope is None:
        return None
    try:
        value = json.loads(decrypt(envelope["ciphertext"]))
        if (value["account_id"] != str(account.id) or value["user_id"] != str(account.user_id)
                or value["login"].casefold() != account.login.casefold()):
            raise StudioSessionError("STUDIO_SESSION_OWNER_MISMATCH")
        return _state(value["state"])
    except StudioSessionError:
        raise
    except (KeyError, TypeError, ValueError, RuntimeError, AttributeError) as exc:
        raise StudioSessionError("STUDIO_SESSION_INVALID") from exc


def save_session(account, state, *, verified_video_ids):
    ids = sorted(set(str(i) for i in verified_video_ids))
    if not ids or any(not i.isdigit() or not 15 <= len(i) <= 20 for i in ids):
        raise StudioSessionError("STUDIO_OWNER_PROOF_REQUIRED")
    value = {"account_id": str(account.id), "user_id": str(account.user_id),
             "login": account.login, "state": _state(state), "verified_video_ids": ids}
    account.session_data = {**(account.session_data or {}), SESSION_KEY: {
        "ciphertext": encrypt(json.dumps(value)), "verified_at": datetime.now(UTC).isoformat(),
    }}


async def collect(reader, state):
    # This profile is separate from both public readers and publishing sessions.
    # The existing reader only checks saved auth and opens the Studio list.
    credentials = replace(reader, id="studio-metrics-" + reader.id, password="",
                          totp_secret=None, session_data=_state(state))
    return await tiktok_publisher.collect_studio_stats(credentials)
