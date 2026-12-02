"""Opt-in, full masking for past transcript excerpts (#162765)."""

import pytest

from agent.redact import redact_sensitive_text, redact_transcript_excerpt


@pytest.mark.parametrize(("template", "secret"), [
    ("run {} tomorrow", "abcd0123" * 4),
    ("run {} tomorrow", "QmFzZTY0" * 5),
    ("use token: {} tomorrow", "tok-123-xyz"),
    ("the password is {} tomorrow", "Xk9-synthetic"),
    ("use password={} tomorrow", "hunter2pass"),
    ("use DB_PASSWORD={} tomorrow", "dbpass77"),
    ('client_secret: "{}" tomorrow', "two words with spaces"),
    ("Bearer {} tomorrow", "Ab2+/def"),
    ("Basic {} tomorrow", "Ab2+/def"),
    ("Authorization: Bearer {} tomorrow", "opaque.bearer.value-42"),
    ("{} tomorrow", "eyJ" + "a" * 8 + "." + "b" * 8 + "."),
    ("{} tomorrow", "pk_" + "live_" + "a" * 10),
    ("{} tomorrow", "sk_" + "live_" + "a" * 12),
    ("prefix-{} tomorrow", "sk-" + "ant-api03-" + "AbCdEfGhIjKl" * 2),
    ("{} tomorrow", "gh" + "p_" + "a1B2" * 9),
    ("{} tomorrow", "github" + "_pat_" + "Z9y8" * 8),
    ("{} tomorrow", "xo" + "xb-1234567890-" + "abcdefghij"),
    ("{} tomorrow", "AK" + "IA" + "ABCDEFGHIJKLMNOP"),
    ("go to https://me:{}@db.example tomorrow", "urlpass99"),
])
def test_transcript_masks_credentials_and_keeps_surrounding_text(template, secret):
    result = redact_transcript_excerpt(template.format(secret))
    assert secret not in result
    assert "tomorrow" in result
    assert redact_transcript_excerpt(result) == result


def test_complete_and_truncated_pem():
    begin, end = "-----BEGIN RSA PRIVATE KEY-----", "-----END RSA PRIVATE KEY-----"
    assert redact_transcript_excerpt(f"above {begin}\nsecret line\n{end} below") == "above [REDACTED] below"
    assert redact_transcript_excerpt(f"above {begin}\nsecret line\nmore") == "above [REDACTED]"


def test_transcript_profile_is_opt_in_and_keeps_ordinary_text():
    commit = "10abcdef" * 5
    assert redact_sensitive_text(commit, force=True) == commit
    assert redact_transcript_excerpt(commit) == "[REDACTED]"
    text = "Tomorrow, check /opt/data/kanban/app and the fresh docs."
    assert redact_transcript_excerpt(text) == text



def test_transcript_keeps_the_callers_phone_policy():
    phone = "+1" + "2025550199"
    assert phone not in redact_transcript_excerpt("Signal: " + phone)
    assert phone in redact_transcript_excerpt("Signal: " + phone, keep_phone_numbers=True)


def test_transcript_redacts_registered_exact_values_before_shapes(monkeypatch):
    from agent import redact
    value = "first " + "abcdef01" * 4 + " final"
    monkeypatch.setattr(redact, "redact_registered_vault_values",
                        lambda text: text.replace(value, "[REDACTED]"))
    assert redact_transcript_excerpt(value) == "[REDACTED]"


@pytest.mark.parametrize("text", [
    r'use password: "private\"tail" tomorrow',
    r"use password: 'private\'tail' tomorrow",
    'token: "private\\',
])
def test_quoted_secret_with_escaped_or_missing_delimiter(text):
    result = redact_transcript_excerpt(text)
    assert "private" not in result and "tail" not in result
    if "tomorrow" in text:
        assert "tomorrow" in result


@pytest.mark.parametrize("newline", ["\r\n", "\r", "\n"])
@pytest.mark.parametrize("quote", ["'", '"'])
def test_truncated_quoted_value_stops_at_line_boundary(newline, quote):
    before, after = "first: ", "next line stays readable"
    excerpt = before + "token: " + quote + "private tail\\" + newline + after
    result = redact_transcript_excerpt(excerpt)
    assert "private" not in result and "tail" not in result
    assert result.startswith(before)
    assert result.endswith(newline + after)
