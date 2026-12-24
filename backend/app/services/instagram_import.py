"""In-memory TXT/CSV parsing. Errors contain row numbers, never source rows."""

import base64
import csv
from dataclasses import dataclass, field
import io
import re

COUNTRIES = set(
    "AD AE AF AG AI AL AM AO AQ AR AS AT AU AW AX AZ BA BB BD BE BF BG BH BI BJ BL BM BN BO BQ BR BS BT BV BW BY BZ CA CC CD CF CG CH CI CK CL CM CN CO CR CU CV CW CX CY CZ DE DJ DK DM DO DZ EC EE EG EH ER ES ET FI FJ FK FM FO FR GA GB GD GE GF GG GH GI GL GM GN GP GQ GR GS GT GU GW GY HK HM HN HR HT HU ID IE IL IM IN IO IQ IR IS IT JE JM JO JP KE KG KH KI KM KN KP KR KW KY KZ LA LB LC LI LK LR LS LT LU LV LY MA MC MD ME MF MG MH MK ML MM MN MO MP MQ MR MS MT MU MV MW MX MY MZ NA NC NE NF NG NI NL NO NP NR NU NZ OM PA PE PF PG PH PK PL PM PN PR PS PT PW PY QA RE RO RS RU RW SA SB SC SD SE SG SH SI SJ SK SL SM SN SO SR SS ST SV SX SY SZ TC TD TF TG TH TJ TK TL TM TN TO TR TT TV TW TZ UA UG UM US UY UZ VA VC VE VG VI VN VU WF WS YE YT ZA ZM ZW".split()
)


def country(value):
    code = (value or "").strip().upper()
    if code == "UK":
        code = "GB"
    if code and code not in COUNTRIES:
        raise ValueError("INVALID_COUNTRY")
    return code or None


def clean_totp(value):
    secret = re.sub(r"[\s-]", "", value or "").upper().rstrip("=")
    if not 16 <= len(secret) <= 128 or not re.fullmatch(r"[A-Z2-7]+", secret):
        raise ValueError("INVALID_TOTP_SECRET")
    try:
        if len(base64.b32decode(secret + "=" * ((8 - len(secret) % 8) % 8))) < 10:
            raise ValueError()
    except Exception:
        raise ValueError("INVALID_TOTP_SECRET") from None
    return secret


@dataclass(repr=False)
class ImportRecord:
    row: int
    username: str
    password: str
    totp_secret: str
    geo_country: str | None = None
    geo_region: str | None = None
    geo_city: str | None = None
    email: str | None = None
    tags: list[str] = field(default_factory=list)


def parse_accounts(data: bytes, filename: str, default_country: str | None = None):
    if len(data) > 2 * 1024 * 1024:
        raise ValueError("IMPORT_FILE_TOO_LARGE")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("FILE_MUST_BE_UTF8") from None
    fallback = country(default_country)
    lines = [
        (i, line)
        for i, line in enumerate(text.splitlines(), 1)
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not lines:
        raise ValueError("EMPTY_IMPORT")
    first = lines[0][1]
    csv_mode = filename.lower().endswith(".csv") or (
        "username" in first.casefold() and "password" in first.casefold()
    )
    errors = []
    records = []
    seen = set()
    total = 0
    if csv_mode:
        delimiter = max((",", ";", "|", ":"), key=first.count)
        reader = csv.DictReader(io.StringIO(text), delimiter=delimiter, strict=True)
        names = [(v or "").strip().casefold() for v in (reader.fieldnames or [])]
        if len(set(names)) != len(names) or not {
            "username",
            "password",
            "totp_secret",
        }.issubset(names):
            raise ValueError("CSV_REQUIRED_COLUMNS")
        reader.fieldnames = names

        def csv_rows():
            try:
                for row in reader:
                    yield reader.line_num, row
            except csv.Error:
                raise ValueError("INVALID_CSV") from None

        rows = csv_rows()
    else:

        def txt_rows():
            for number, line in lines:
                candidates = []
                failures = []
                for sep in ("|", ";", ":"):
                    parts = line.split(sep)
                    if len(parts) == 2 and "@" in parts[0]:
                        failures.append("MAILBOX_FORMAT")
                        continue
                    if len(parts) in (3, 4):
                        if "@" in parts[2]:
                            failures.append("INSTAGRAM_TOTP_REQUIRED")
                            continue
                        row = dict(
                            zip(
                                ("username", "password", "totp_secret", "geo_country"),
                                parts,
                            )
                        )
                    elif len(parts) in (5, 6):
                        # Mailbox credentials are not needed for TOTP onboarding.
                        # Recognize the field but never retain its password.
                        if (
                            not re.fullmatch(
                                r"[^\s@]+@[^\s@]+\.[^\s@]+", parts[2].strip()
                            )
                            or not parts[3]
                        ):
                            continue
                        row = dict(
                            zip(
                                (
                                    "username",
                                    "password",
                                    "email",
                                    "totp_secret",
                                    "geo_country",
                                ),
                                parts[:3] + parts[4:],
                            )
                        )
                    else:
                        continue
                    try:
                        clean_totp(row["totp_secret"])
                        country(row.get("geo_country"))
                    except ValueError as exc:
                        failures.append(str(exc))
                        continue
                    candidates.append(row)
                yield number, (
                    candidates[0]
                    if len(candidates) == 1
                    else {"_parse_error": failures[0]}
                    if not candidates and failures
                    else {}
                )

        rows = txt_rows()
    for number, row in rows:
        total += 1
        if total > 5000:
            raise ValueError("TOO_MANY_ACCOUNTS")
        try:
            if row.get("_parse_error"):
                raise ValueError(row["_parse_error"])
            if not row or None in row:
                raise ValueError("INVALID_FORMAT")
            username = (row.get("username") or "").strip().lstrip("@").lower()
            if not re.fullmatch(r"[a-z0-9._]{1,30}", username):
                raise ValueError("INVALID_USERNAME")
            password = row.get("password") or ""
            if (
                not password
                or len(password) > 512
                or any(c in password for c in "\r\n\x00")
            ):
                raise ValueError("INVALID_PASSWORD")
            secret = clean_totp(row.get("totp_secret"))
            geo = country(row.get("geo_country") or fallback)
            if username in seen:
                raise ValueError("DUPLICATE_USERNAME")
            seen.add(username)
            region = (row.get("geo_region") or "").strip() or None
            city = (row.get("geo_city") or "").strip() or None
            email = (row.get("email") or "").strip() or None
            if (
                (region and len(region) > 120)
                or (city and len(city) > 120)
                or (email and len(email) > 255)
            ):
                raise ValueError("FIELD_TOO_LONG")
            records.append(
                ImportRecord(
                    number,
                    username,
                    password,
                    secret,
                    geo,
                    region,
                    city,
                    email,
                    [
                        v.strip()[:80]
                        for v in re.split(r"[|;]", row.get("tags") or "")
                        if v.strip()
                    ][:20],
                )
            )
        except ValueError as exc:
            errors.append({"row": number, "code": str(exc)})
    return records, errors, total
