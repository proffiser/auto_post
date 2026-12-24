import re
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, TZPATH
from functools import lru_cache
from pathlib import Path
from importlib import resources
from typing import Literal
from pydantic import Field, SecretStr, field_validator, model_validator
from app.schemas.common import CamelModel
from app.services.instagram_import import country

Policy = Literal["STRICT", "COUNTRY_ONLY", "FLEXIBLE"]


@lru_cache
def timezone_countries():
    raw = None
    for folder in TZPATH:
        path = Path(folder) / "zone.tab"
        if path.is_file():
            raw = path.read_text(encoding="utf-8")
            break
    if raw is None:
        try:
            raw = (
                resources.files("tzdata.zoneinfo")
                .joinpath("zone.tab")
                .read_text(encoding="utf-8")
            )
        except (ModuleNotFoundError, FileNotFoundError):
            return {}
    result = {}
    for line in raw.splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 3:
            result[parts[2]] = set(parts[0].split(","))
    return result


class GeoProfileInput(CamelModel):
    name: str = Field(min_length=1, max_length=120)
    country: str
    region: str | None = Field(None, max_length=120)
    city: str | None = Field(None, max_length=120)
    timezone: str = Field(max_length=64)
    locale: str = Field(pattern=r"^[a-z]{2,3}[-_][A-Z]{2}$")
    gps_lat: float = Field(ge=-90, le=90, allow_inf_nan=False)
    gps_lon: float = Field(ge=-180, le=180, allow_inf_nan=False)

    @field_validator("country")
    @classmethod
    def valid_country(cls, value):
        result = country(value)
        if not result:
            raise ValueError("COUNTRY_REQUIRED")
        return result

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError):
            raise ValueError("INVALID_TIMEZONE") from None
        return value

    @model_validator(mode="after")
    def coherent_environment(self):
        if self.country not in timezone_countries().get(self.timezone, set()):
            raise ValueError("TIMEZONE_COUNTRY_MISMATCH")
        if self.locale.replace("_", "-").split("-")[-1] != self.country:
            raise ValueError("LOCALE_COUNTRY_MISMATCH")
        # A coarse contradiction guard, not a reverse-geocoding claim. Exact
        # coordinates are still compared with observed device GPS at precheck.
        bounds = {
            "US": (18, 73, -180, -60),
            "DE": (47, 56, 5, 16),
            "FR": (41, 52, -6, 10),
            "GB": (49, 62, -9, 3),
            "CA": (41, 84, -142, -52),
            "AU": (-45, -9, 110, 155),
        }
        if self.country in bounds:
            lo, hi, left, right = bounds[self.country]
            if not lo <= self.gps_lat <= hi or not left <= self.gps_lon <= right:
                raise ValueError("GPS_COUNTRY_MISMATCH")
        return self


class ProxyInput(CamelModel):
    name: str = Field(min_length=1, max_length=120)
    url: SecretStr
    provider: str = Field("", max_length=80)
    declared_country: str | None = None
    declared_region: str | None = Field(None, max_length=120)
    declared_city: str | None = Field(None, max_length=120)
    sharing_policy: Literal["EXCLUSIVE_ACCOUNT", "EXCLUSIVE_DEVICE", "SHARED"] = (
        "EXCLUSIVE_DEVICE"
    )

    @field_validator("declared_country")
    @classmethod
    def valid_country(cls, value):
        return country(value)


class DevicePatch(CamelModel):
    proxy_scope: Literal["DEVICE", "APP_INSTANCE"] | None = None
    geo_profile_id: str | None = None
    proxy_id: str | None = None
    account_capacity: int | None = Field(None, ge=1, le=50)


class AppInstanceInput(CamelModel):
    package_name: str = Field(
        min_length=3,
        max_length=160,
        pattern=r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z0-9_]+)+$",
    )
    android_user_id: int = Field(0, ge=0, le=10000)
    clone_index: int = Field(0, ge=0, le=1000)


class BatchAction(CamelModel):
    placement_mode: Literal["BALANCED", "FILL_DEVICES", "MANUAL"] = "BALANCED"
    action: Literal["assign", "start"] = "assign"


class AccountAction(CamelModel):
    action: Literal["start", "retry", "continue", "disable", "unassign"]
    reason: str = Field("OPERATOR_ACTION", min_length=1, max_length=100)
    confirm_move: bool = False


class ManualAssignment(CamelModel):
    device_id: str
    app_instance_id: str
    proxy_id: str


class AccountGeoPatch(CamelModel):
    country: str | None = None
    region: str | None = Field(None, max_length=120)
    city: str | None = Field(None, max_length=120)
    geo_policy: Policy = "COUNTRY_ONLY"
    allowed_countries: list[str] = Field(default_factory=list, max_length=30)
    onboarding_mode: Literal["AUTO", "ASSISTED", "MANUAL"] = "AUTO"

    @field_validator("country")
    @classmethod
    def valid_country(cls, value):
        return country(value)

    @field_validator("allowed_countries")
    @classmethod
    def valid_allowed(cls, value):
        return list(dict.fromkeys(country(v) for v in value if country(v)))


class CredentialPatch(CamelModel):
    password: SecretStr | None = None
    totp_secret: SecretStr | None = None
