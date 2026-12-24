"""Bounded, in-memory parsing; source lines and secrets never enter errors."""

import csv
from dataclasses import dataclass, field
import re
from app.services.instagram_import import country


def email_provider(email):
    domain = email.rsplit("@", 1)[-1].lower()
    if domain in {
        "rambler.ru",
        "lenta.ru",
        "autorambler.ru",
        "myrambler.ru",
        "ro.ru",
        "rambler.ua",
    }:
        return "RAMBLER"
    if domain in {
        "outlook.com",
        "hotmail.com",
        "live.com",
        "msn.com",
        "outlook.ru",
        "hotmail.co.uk",
        "live.co.uk",
    }:
        return "MICROSOFT"
    return "UNSUPPORTED"


@dataclass(repr=False)
class ImportRecord:
    row: int
    username: str
    password: str
    email: str
    email_password: str
    provider: str
    geo_country: str | None
    geo_region: str | None = None
    tags: list[str] = field(default_factory=list)


def parse_accounts(data: bytes, filename: str, default_country=None):
    if len(data) > 2 * 1024 * 1024:
        raise ValueError("IMPORT_FILE_TOO_LARGE")
    try:
        source = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("FILE_MUST_BE_UTF8") from None
    fallback = country(default_country)
    lines = [
        (i, line)
        for i, line in enumerate(source.splitlines(), 1)
        if line.strip() and not line.lstrip().startswith("#")
    ]
    if not lines:
        raise ValueError("EMPTY_IMPORT")
    if len(lines) > 5001:
        raise ValueError("TOO_MANY_ACCOUNTS")
    first = lines[0][1]
    is_csv = filename.lower().endswith(".csv")
    names = None
    delimiter = None
    if is_csv:
        delimiter = max(",;|\t", key=first.count)
        try:
            names = [
                s.strip().lower()
                for s in next(csv.reader([first], delimiter=delimiter, strict=True))
            ]
        except csv.Error:
            raise ValueError("CSV_REQUIRED_COLUMNS") from None
        if len(set(names)) != len(names) or not {
            "username",
            "password",
            "email",
            "email_password",
        }.issubset(names):
            raise ValueError("CSV_REQUIRED_COLUMNS")
        lines = lines[1:]
    if len(lines) > 5000:
        raise ValueError("TOO_MANY_ACCOUNTS")
    records, errors, seen = [], [], set()
    for number, line in lines:
        try:
            if names:
                values = next(csv.reader([line], delimiter=delimiter, strict=True))
                if len(values) != len(names):
                    raise ValueError()
                row = dict(zip(names, values))
            else:
                choices = []
                for sep in (":", "|", ";"):
                    values = line.split(sep)
                    if len(values) in (4, 5) and re.fullmatch(
                        r"[^\s@]+@[^\s@]+\.[^\s@]+", values[2].strip()
                    ):
                        choices.append(
                            dict(
                                zip(
                                    (
                                        "username",
                                        "password",
                                        "email",
                                        "email_password",
                                        "geo_country",
                                    ),
                                    values,
                                )
                            )
                        )
                if len(choices) != 1:
                    if any(len(line.split(sep)) == 2 and "@" in line.split(sep)[0] for sep in (":", "|", ";")):
                        raise ValueError("MAILBOX_FORMAT")
                    raise ValueError("INVALID_FORMAT")
                row = choices[0]
            name = row["username"].strip().lstrip("@").lower()
            email = row["email"].strip().lower()
            if not re.fullmatch(r"[a-z0-9._]{2,24}", name) or name.endswith("."):
                raise ValueError("INVALID_USERNAME")
            if not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email) or len(email) > 255:
                raise ValueError("INVALID_EMAIL")
            for key in ("password", "email_password"):
                if (
                    not row[key]
                    or len(row[key]) > 512
                    or any(c in row[key] for c in "\r\n\x00")
                ):
                    raise ValueError("INVALID_PASSWORD" if key == "password" else "INVALID_EMAIL_PASSWORD")
            geo = country(row.get("geo_country") or fallback)
            region = (row.get("geo_region") or "").strip() or None
            if region and len(region) > 120:
                raise ValueError()
            if name in seen:
                errors.append(
                    {
                        "row": number,
                        "code": "DUPLICATE_USERNAME",
                        "status": "INVALID_FORMAT",
                    }
                )
                continue
            seen.add(name)
            records.append(
                ImportRecord(
                    number,
                    name,
                    row["password"],
                    email,
                    row["email_password"],
                    email_provider(email),
                    geo,
                    region,
                    [
                        s.strip()[:80]
                        for s in re.split(r"[;|]", row.get("tags") or "")
                        if s.strip()
                    ][:20],
                )
            )
        except (ValueError, KeyError, csv.Error) as exc:
            code = str(exc) if str(exc) in {"MAILBOX_FORMAT", "INVALID_USERNAME", "INVALID_EMAIL", "INVALID_PASSWORD", "INVALID_EMAIL_PASSWORD", "INVALID_COUNTRY"} else "INVALID_FORMAT"
            errors.append(
                {"row": number, "code": code, "status": "INVALID_FORMAT"}
            )
    return records, errors, len(lines)
