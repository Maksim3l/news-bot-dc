"""Finds coverage of a picked story in the other language: English for a Slovenian pick, Slovenian for an English one."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote_plus

import aiohttp

from newsbot.config import SourceConfig
from newsbot.digest.config import DigestConfig
from newsbot.digest.llm import JsonModel
from newsbot.digest.select import Pick, other_language
from newsbot.fetchers import get_fetcher
from newsbot.http import FetchError, download
from newsbot.models import Item

log = logging.getLogger(__name__)

SYSTEM = """You match news stories across languages. You get one article and a numbered list of search
results in another language. Return the number of the result that reports the same specific story or
event, or -1 if none does. Same topic is not enough: it must be the same news."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {"match": {"type": "integer"}},
    "required": ["match"],
    "additionalProperties": False,
}


@dataclass(slots=True)
class Counterpart:
    title: str
    url: str
    source: str
    language: str = "en"


async def search(session: aiohttp.ClientSession, query: str, language: str, config: DigestConfig) -> list[Item]:
    template = config.english.search_url if language == "en" else config.english.local_search_url
    url = template.format(query=quote_plus(query))
    label = f"{language} search"
    body = await download(session, url, label=label)
    items = await get_fetcher("rss")(SourceConfig(name=label, url=url), body)
    return items[: config.english.results]


def _prompt(pick: Pick, results: list[Item], language: str) -> str:
    story = pick.candidate
    lines = [
        f"Article ({story.language}, {story.source}): {story.title} | {story.summary[:400]}",
        "",
        f"Search results ({language}):",
    ]
    lines += [f"[{index}] {item.title}" for index, item in enumerate(results)]
    return "\n".join(lines)


async def _match(model: JsonModel, pick: Pick, results: list[Item], language: str) -> int | None:
    """Index of the result that reports the pick's story, or None."""
    raw = await model.ask(SYSTEM, _prompt(pick, results, language), SCHEMA)
    index = raw.get("match") if isinstance(raw, dict) else None
    if not isinstance(index, int) or not 0 <= index < len(results):
        return None
    return index


async def find_counterpart(
    model: JsonModel, session: aiohttp.ClientSession, pick: Pick, config: DigestConfig
) -> Counterpart | None:
    if not config.english.enabled:
        return None
    language = other_language(pick.candidate.language, config.english.local_language)
    if pick.other_candidate is not None:
        # The selection call names this article in passing and is sometimes wrong, so it is checked.
        found = pick.other_candidate
        listed = Item(source=found.source, title=found.title, url=found.url, summary=found.summary)
        if await _match(model, pick, [listed], language) == 0:
            return Counterpart(title=found.title, url=found.url, source=found.source, language=found.language)
        log.info("digest: %r is not the same story as %r, searching instead", found.title, pick.candidate.title)

    try:
        results = await search(session, pick.other_query or pick.candidate.title, language, config)
    except FetchError as exc:
        log.warning("digest: %s search failed for %r (%s)", language, pick.other_query, exc)
        return None
    if not results:
        return None

    index = await _match(model, pick, results, language)
    if index is None:
        return None
    match = results[index]
    title, _, publisher = match.title.rpartition(" - ")  # Google News titles end in " - Publisher"
    return Counterpart(title=title or match.title, url=match.url, source=publisher or "Google News", language=language)
