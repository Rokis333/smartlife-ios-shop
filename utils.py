from __future__ import annotations

import html
import re
from datetime import datetime, timedelta, timezone
from typing import Any

MSK = timezone(timedelta(hours=3))


def esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=False)


def money(rub: int) -> str:
    rub = int(rub)
    s = f"{rub:,}".replace(",", "\u00a0")
    return f"{s} ₽"


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def to_iso(dt: datetime) -> str:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def format_dt(value: str | None) -> str:
    dt = parse_iso(value)
    if not dt:
        return "—"
    return dt.astimezone(MSK).strftime("%d.%m.%Y %H:%M МСК")


def is_http_url(value: str) -> bool:
    return bool(re.match(r"^https?://[^\s]+$", (value or "").strip(), re.IGNORECASE))


def truncate(text: str, length: int = 60) -> str:
    text = str(text or "")
    return text if len(text) <= length else text[: length - 1].rstrip() + "…"


def chunk_text(text: str, limit: int = 3500) -> list[str]:
    text = (text or "").strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    chunks: list[str] = []
    rest = text
    while len(rest) > limit:
        cut = rest.rfind("\n", 0, limit)
        if cut < limit // 2:
            cut = rest.rfind(" ", 0, limit)
        if cut < limit // 2:
            cut = limit
        piece = rest[:cut].rstrip()
        if piece:
            chunks.append(piece)
        rest = rest[cut:].lstrip("\n ")
    if rest:
        chunks.append(rest)
    return chunks
