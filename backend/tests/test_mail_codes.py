from datetime import UTC, datetime, timedelta

import pytest

from app.services.mail_codes import extract, select_code
from app.services.onboarding_geo import OnboardingError


SINCE = datetime(2026, 11, 10, tzinfo=UTC)


def message(subject="123456 is your verification code", body=None):
    return {
        "receivedDateTime": (SINCE + timedelta(seconds=10)).isoformat(),
        "from": {"emailAddress": {"address": "noreply@account.tiktok.com"}},
        "toRecipients": [{"emailAddress": {"address": "sample@example.test"}}],
        "subject": subject,
        "body": {"content": body or "TikTok verification code 123456. Postal code 654321."},
    }


def test_verified_subject_code_is_not_confused_with_a_footer_number():
    assert extract(message(), "TIKTOK", "sample@example.test", SINCE)[0] == "123456"


def test_subject_code_wins_over_unrelated_codes_in_a_conversation_pane():
    row = message(body="TikTok code 654321. Earlier verification code 111111.")
    assert extract(row, "TIKTOK", "sample@example.test", SINCE)[0] == "123456"


def test_ambiguous_subject_and_body_do_not_pick_a_random_code():
    row = message(subject="TikTok codes 123456 and 654321",
                  body="Verification code 123456 or code 654321")
    assert extract(row, "TIKTOK", "sample@example.test", SINCE) is None


@pytest.mark.parametrize("field", ["sender", "recipient", "time"])
def test_subject_preference_preserves_sender_recipient_and_time_checks(field):
    row = message()
    if field == "sender":
        row["from"]["emailAddress"]["address"] = "sender@example.test"
    elif field == "recipient":
        row["toRecipients"][0]["emailAddress"]["address"] = "another@example.test"
    else:
        row["receivedDateTime"] = (SINCE - timedelta(seconds=1)).isoformat()
    assert extract(row, "TIKTOK", "sample@example.test", SINCE) is None


def test_different_fresh_messages_still_require_disambiguation():
    rows = [message(), message(subject="654321 is your TikTok verification code")]
    with pytest.raises(OnboardingError, match="OTP_AMBIGUOUS"):
        select_code(rows, "TIKTOK", "sample@example.test", SINCE)


def test_raw_message_body_is_used_instead_of_stale_conversation_text():
    from app.services.mail_codes import from_headers
    raw = ("Received: by mailbox; Tue, 10 Nov 2026 12:00:00 +0000\n"
           "Message-ID: <fixture@example.test>\n"
           "From: no-reply@tiktok.com\nTo: sample@example.test\n"
           "Subject: TikTok verification\nContent-Type: text/plain; charset=utf-8\n\n"
           "TikTok verification code 555555")
    result = from_headers(raw, "Old TikTok verification code 222222")
    assert result["id"] == "<fixture@example.test>"
    assert extract(result, "TIKTOK", "sample@example.test", SINCE)[0] == "555555"
