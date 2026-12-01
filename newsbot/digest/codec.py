"""Digest to JSON and back, so a digest built at dawn survives a restart before it is posted."""

from __future__ import annotations

import json
from datetime import date, datetime, time
from typing import Any

from newsbot.digest.builder import Digest, DigestEntry
from newsbot.digest.config import DigestConfig
from newsbot.digest.english import Counterpart
from newsbot.digest.pool import Candidate
from newsbot.digest.quotes import Line, Quote
from newsbot.digest.select import Pick


def dump(digest: Digest) -> str:
    entries = []
    for entry in digest.entries:
        candidate = entry.pick.candidate
        entries.append({
            "category": entry.pick.category.key,
            "reason": entry.pick.reason,
            "candidate": {
                "fingerprint": candidate.fingerprint,
                "source": candidate.source,
                "language": candidate.language,
                "title": candidate.title,
                "url": candidate.url,
                "summary": candidate.summary,
                "published": candidate.published.isoformat() if candidate.published else None,
            },
            "counterpart": (
                {
                    "title": entry.counterpart.title, "url": entry.counterpart.url,
                    "source": entry.counterpart.source, "language": entry.counterpart.language,
                }
                if entry.counterpart else None
            ),
        })
    quote = None
    if digest.quote:
        line = digest.quote.line
        quote = {
            "season": line.season, "episode": line.episode, "episode_name": line.episode_name,
            "character": line.character, "text": line.text, "why": digest.quote.why,
        }
    return json.dumps({"day": digest.day.isoformat(), "considered": digest.considered, "entries": entries, "quote": quote})


def slot_key(slot: time) -> str:
    return slot.strftime("%H:%M")


def load(payload: str, config: DigestConfig) -> Digest:
    """Entries whose category was removed from digest.yml since the build are dropped."""
    raw: dict[str, Any] = json.loads(payload)
    # The quote follows the current config, so moving its time in digest.yml applies to a stored digest too.
    digest = Digest(day=date.fromisoformat(raw["day"]), considered=int(raw["considered"]), quote_at=config.quote.post_at)
    for entry in raw["entries"]:
        category = config.category(entry["category"])
        if category is None:
            continue
        c = entry["candidate"]
        candidate = Candidate(
            fingerprint=c["fingerprint"], source=c["source"], language=c["language"], title=c["title"],
            url=c["url"], summary=c["summary"],
            published=datetime.fromisoformat(c["published"]) if c["published"] else None,
        )
        stored = entry.get("counterpart") or entry.get("english")  # "english": digests built before both directions
        counterpart = Counterpart(**stored) if stored else None
        digest.entries.append(DigestEntry(pick=Pick(category, candidate, entry["reason"]), counterpart=counterpart))
    if raw["quote"]:
        q = raw["quote"]
        line = Line(q["season"], q["episode"], q["episode_name"], q["character"], q["text"])
        digest.quote = Quote(line=line, why=q["why"])
    return digest
