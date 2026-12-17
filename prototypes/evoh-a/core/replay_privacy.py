"""Minimize persisted replay metadata, without changing live HTTP traffic.

Keep this standalone-package policy in conformance with scripts/publication_privacy.py.
"""
from __future__ import annotations

from typing import Mapping

_MEDIA_TYPES = frozenset({"application/json", "text/event-stream", "text/plain",
                          "application/problem+json", "application/octet-stream"})


def public_response_headers(headers: Mapping[str, str]) -> dict[str, str]:
    result: dict[str, str] = {}
    for key, value in headers.items():
        if key.strip().lower() != "content-type":
            continue
        if "content-type" in result or not isinstance(value, str) or any(c in value for c in "\r\n\x00"):
            raise ValueError("Invalid replay content-type")
        pieces = [piece.strip().lower() for piece in value.split(";")]
        if pieces[0] not in _MEDIA_TYPES:
            raise ValueError("Unapproved replay content-type")
        charset = any(piece.replace('"', '').replace("'", "").replace(" ", "") in {
            "charset=utf-8", "charset=utf8", "charset=us-ascii",
        } for piece in pieces[1:])
        result["content-type"] = pieces[0] + ("; charset=utf-8" if charset else "")
    return result
