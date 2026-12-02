"""Additional credential shapes for quoting old transcripts where full masking is preferable."""

import re

_MASK = "[REDACTED]"
# Transcripts can stop inside a key or a quoted assignment.
_PEM = re.compile(r"-----BEGIN (?P<kind>[A-Z0-9 ]{0,64}PRIVATE KEY)-----.*?(?:-----END (?P=kind)-----|\Z)", re.DOTALL)
_NAMED = re.compile(
    r"""(?P<label>\b[\w-]{0,64}(?:password|passwd|pwd|token|secret|api[ _-]?key|access[ _-]?key)"""
    r"""(?:[ \t]*(?:=|:)[ \t]*|[ \t]+is[ \t]+))"""
    r'''(?:"(?:\\[^\r\n]|[^"\\\r\n])*+(?:"|\\?(?=[\r\n]|\Z))|'(?:\\[^\r\n]|[^'\\\r\n])*+(?:'|\\?(?=[\r\n]|\Z))|[^\s'",;&]+)''',
    re.IGNORECASE,
)
_AUTH = re.compile(r"\b((?:basic|bearer)[ \t]+)[A-Za-z0-9._~+/-]{8,}=*", re.IGNORECASE)
_VENDOR = re.compile(
    r"\b(?:[rsp]k_(?:live|test)_[A-Za-z0-9]{10,}|sk-[A-Za-z0-9_-]{16,}|"
    r"eyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]*)"
)
_HEX = re.compile(r"\b[0-9a-fA-F]{32,}\b")
# Match a run once; looking ahead for three character classes at each position would
# rescan a long line of letters quadratically.
_OPAQUE = re.compile(r"[A-Za-z0-9+/_-]{32,}={0,2}")


def _mask_mixed(match: re.Match) -> str:
    value = match.group()
    if any(c.islower() for c in value) and any(c.isupper() for c in value) and any(c.isdigit() for c in value):
        return _MASK
    return value


def mask_transcript_shapes(text: str) -> str:
    text = _PEM.sub(_MASK, text)
    text = _AUTH.sub(r"\1" + _MASK, text)
    text = _NAMED.sub(lambda m: m["label"] + _MASK, text)
    text = _VENDOR.sub(_MASK, text)
    text = _HEX.sub(_MASK, text)
    return _OPAQUE.sub(_mask_mixed, text)
