from app.core.logging import _redact_ai_secrets,_ensure_module


def test_ai_keys_never_reach_log_message(ai_db):
    message='transport test-only-isolated-key and sk-fixture0123456789abcdef'
    assert _redact_ai_secrets(message)=='transport [REDACTED] and [REDACTED]'
    record={'extra':{},'name':'app.services.ai_gateway','message':message}
    assert _ensure_module(record) and 'test-only-isolated-key' not in record['message']
