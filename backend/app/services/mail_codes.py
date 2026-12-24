"""OTP extraction uses delivery time, exact recipient and platform sender domains."""

import html
import re
from datetime import datetime
from email import policy
from email.parser import Parser
from email.utils import getaddresses, parsedate_to_datetime
from app.services.account_mail import CODE_RE, CONTEXT_RE
from app.services.onboarding_geo import OnboardingError, utc

DOMAINS = {"TIKTOK": "tiktok.com", "INSTAGRAM": "instagram.com"}


def from_headers(headers, body):
    parsed = Parser(policy=policy.default).parsestr(headers)
    part = parsed.get_body(preferencelist=("plain", "html"))
    if part and (source_body := part.get_content()):
        # View message source contains the exact MIME body; prefer that over
        # a conversation pane which may include earlier verification codes.
        body = str(source_body)
    delivery = None
    # Date can be sender-controlled. Use the receiving server's topmost trace.
    for value in parsed.get_all("Received", []):
        try:
            delivery = parsedate_to_datetime(str(value).rsplit(";", 1)[1].strip())
        except (IndexError, ValueError, TypeError):
            continue
        break
    if not delivery or delivery.tzinfo is None:
        raise OnboardingError("MAIL_MESSAGE_TIME_UNVERIFIED")
    senders = getaddresses(parsed.get_all("From", []))
    return {
        "id": str(parsed.get("Message-ID") or ""),
        "receivedDateTime": delivery.isoformat(),
        "from": {
            "emailAddress": {"address": senders[0][1] if len(senders) == 1 else ""}
        },
        "toRecipients": [
            {"emailAddress": {"address": value}}
            for _, value in getaddresses(parsed.get_all("To", []))
        ],
        "subject": str(parsed.get("Subject", "")),
        "body": {"content": body},
    }


def extract(message, platform, recipient, since):
    domain = DOMAINS.get(platform)
    if not domain:
        raise OnboardingError("MAIL_PLATFORM_UNSUPPORTED")
    try:
        received = datetime.fromisoformat(
            message["receivedDateTime"].replace("Z", "+00:00")
        )
        if received.tzinfo is None or received <= utc(since):
            return None
    except (ValueError, KeyError, TypeError):
        return None
    sender = (
        (((message.get("from") or {}).get("emailAddress") or {}).get("address") or "")
        .casefold()
        .rsplit("@", 1)[-1]
    )
    if sender != domain and not sender.endswith("." + domain):
        return None
    recipients = {
        ((r.get("emailAddress") or {}).get("address") or "").casefold()
        for r in message.get("toRecipients") or []
    }
    if recipient.casefold() not in recipients:
        return None
    text = html.unescape(
        re.sub(
            r"<[^>]*>",
            " ",
            (message.get("subject") or "")
            + " "
            + ((message.get("body") or {}).get("content") or ""),
        )
    )
    if platform.casefold() not in text.casefold():
        return None
    # The subject belongs to these exact verified headers. Outlook can expose
    # extra numbers (postal addresses or earlier messages) in the body pane.
    subject = html.unescape(message.get("subject") or "")
    subject_codes = {match.group() for match in CODE_RE.finditer(subject)}
    if len(subject_codes) == 1 and CONTEXT_RE.search(subject):
        return subject_codes.pop(), received
    candidates = list(CODE_RE.finditer(text))
    contextual = {
        m.group()
        for m in candidates
        if CONTEXT_RE.search(text[max(0, m.start() - 55) : m.end() + 55])
    }
    values = {m.group() for m in candidates}
    if len(values) == 1:
        return values.pop(), received
    if len(contextual) == 1:
        return contextual.pop(), received
    return None


def select_code(messages, platform, recipient, since):
    matches = [
        found
        for message in messages
        if (found := extract(message, platform, recipient, since))
    ]
    if not matches:
        return None
    newest = max(stamp for _, stamp in matches)
    latest = [(code, stamp) for code, stamp in matches if stamp == newest]
    if len({code for code, _ in latest}) > 1:
        raise OnboardingError("OTP_AMBIGUOUS")
    return latest[0]
