"""Optional per-phone limits for installations without managed device records."""
import json
import os


def phone_capacity(pad_code: str) -> int:
    try:
        limits = json.loads(os.environ.get("VMOS_ACCOUNT_CAPACITY_OVERRIDES", "{}"))
    except ValueError:
        raise RuntimeError("Invalid VMOS_ACCOUNT_CAPACITY_OVERRIDES") from None
    if not isinstance(limits, dict) or any(
        not isinstance(key, str) or not key or type(value) is not int or not 1 <= value <= 20
        for key, value in limits.items()
    ):
        raise RuntimeError("Invalid VMOS_ACCOUNT_CAPACITY_OVERRIDES")
    return limits.get(pad_code, 3)
