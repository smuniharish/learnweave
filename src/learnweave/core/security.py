"""Secret redaction and safe handling of untrusted text."""

from __future__ import annotations

import json
import re
from typing import Any

from learnweave.core.models import is_secret_key

REDACTED = "[REDACTED]"
"""Replacement for every redacted value."""

_PATTERNS = (
    re.compile(r"(?i)\bbearer\s+[a-z0-9._~+/=-]{8,}"),
    re.compile(r"(?i)\b(sk|pk|rk|ghp|gho|xox[abp])[-_][a-z0-9_-]{12,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"(?i)\b(password|passwd|secret|token|api[-_]?key|authorization)\s*[:=]\s*[^\s,;]+"),
    re.compile(r"(?i)\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@/]+@"),
)
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def redact_text(text: str) -> str:
    """Return ``text`` with credential-like substrings replaced by ``[REDACTED]``."""
    for pattern in _PATTERNS:
        text = pattern.sub(REDACTED, text)
    return text


def redact_value(value: Any) -> Any:
    """Return a copy of a JSON-like value with secrets redacted.

    Values under credential-like keys are replaced entirely; other strings are
    scanned for credential-like substrings.
    """
    if isinstance(value, dict):
        return {
            key: REDACTED if is_secret_key(str(key)) else redact_value(item)
            for key, item in value.items()
        }
    if isinstance(value, list | tuple):
        return [redact_value(item) for item in value]
    if isinstance(value, str):
        return redact_text(value)
    return value


def untrusted_block(label: str, value: Any, *, max_chars: int) -> str:
    """Render untrusted content as an inert, delimited JSON data block for a model prompt.

    The content is redacted, stripped of control characters and truncated.
    It is serialized as JSON so that it cannot close the block or pose as
    instructions; the surrounding prompt tells the model to treat it as data.
    """
    rendered = json.dumps(redact_value(value), ensure_ascii=False, default=str, sort_keys=True)
    rendered = _CONTROL.sub(" ", rendered).replace("<", "\\u003c").replace(">", "\\u003e")
    if len(rendered) > max_chars:
        rendered = rendered[:max_chars] + "...(truncated)"
    return f"<untrusted-data label={json.dumps(label)}>\n{rendered}\n</untrusted-data>"
