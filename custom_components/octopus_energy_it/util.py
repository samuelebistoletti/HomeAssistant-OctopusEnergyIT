"""Small parsing and log-masking helpers shared by the whole integration."""

from __future__ import annotations

from datetime import datetime
import math
import re
from typing import Any
from urllib.parse import urlsplit

from homeassistant.util import dt as dt_util


def to_float(value: Any) -> float | None:
    """Return *value* as a float, None when it is missing or not a number.

    Accepts the decimal strings of the API and the comma decimals of the
    public tariff page. "NaN" and "Infinity" are not numbers: NaN is not
    even equal to itself, so it reads as a change at every comparison.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(str(value).replace(",", "."))
    except ValueError:
        return None
    return number if math.isfinite(number) else None


def parse_utc(value: Any) -> datetime | None:
    """Return an API timestamp as a UTC datetime, None if missing or invalid."""
    if not isinstance(value, str) or not value:
        return None
    parsed = dt_util.parse_datetime(value)
    return dt_util.as_utc(parsed) if parsed is not None else None


def mask(value: Any) -> str:
    """Return *value* for a log line, with only its last 4 characters readable.

    Account numbers, PODs and PDRs identify a customer and logs end up in
    public bug reports: a log line shows just enough to tell two apart.
    """
    text = "" if value is None else str(value)
    return f"***{text[-4:]}" if len(text) > 4 else "***"


def mask_all(values: Any) -> list[str]:
    """Return every item of *values* masked, for a log line."""
    return [mask(value) for value in values or []]


def web_url(value: Any, *, schemes: tuple[str, ...] = ("https",)) -> str | None:
    """Return *value* when it is a URL with a host and one of *schemes*, else None.

    A link that comes from an API answer ends up in a redirect or in front
    of the user: only a real web address is passed on.
    """
    if not isinstance(value, str):
        return None
    url = value.strip()
    # urlsplit drops tabs and line breaks before it reads the URL: the text
    # checked would not be the text returned.
    if any(char.isspace() or not char.isprintable() for char in url):
        return None
    try:
        parts = urlsplit(url)
    except ValueError:
        return None
    if parts.scheme.lower() not in schemes or not parts.hostname:
        return None
    return url


async def read_capped(response: Any, limit: int) -> bytes | None:
    """Return the body of an aiohttp *response*, None if it is over *limit* bytes.

    ``response.text()`` and ``response.json()`` read whatever the server
    sends: a body is read in chunks instead, and given up one byte past the
    limit.
    """
    chunks: list[bytes] = []
    left = limit + 1
    while left > 0 and (chunk := await response.content.read(left)):
        chunks.append(chunk)
        left -= len(chunk)
    return None if left <= 0 else b"".join(chunks)


# Punctuation that Markdown or HTML reads as markup, and the one that makes
# a bare address a link ("https://x", "www.x", "a@x").
_MARKUP = re.compile(r"([\\`*_{}\[\]()<>#+|!~&.:@])")


def plain_text(value: Any, limit: int = 40) -> str:
    """Return *value* as one short line that Markdown shows as written.

    For a text of an API answer placed in a message of the frontend (a repair
    description is Markdown): line breaks and control characters become
    spaces, the text is cut to *limit* characters, and the punctuation that
    would make a link (also from a bare address), an image or a tag is
    escaped.
    """
    return _MARKUP.sub(r"\\\1", one_line(value, limit))


def one_line(value: Any, limit: int = 40) -> str:
    """Return *value* as one short line of printable text.

    For a text of an API answer shown as plain text, such as a device name
    in an entity name: line breaks and control characters become spaces and
    the text is cut to *limit* characters.
    """
    text = "" if value is None else str(value)
    text = " ".join(
        "".join(char if char.isprintable() else " " for char in text).split()
    )
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text
