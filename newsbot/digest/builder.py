"""Runs one digest: pool -> selection -> other-language links -> quote. Knows nothing about Discord."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date, datetime, time

import aiohttp

from newsbot.digest.config import DigestConfig
from newsbot.digest.english import Counterpart, find_counterpart
from newsbot.digest.llm import DigestError, JsonModel
from newsbot.digest.mood import mark_gloomy, settle
from newsbot.digest.pool import CandidatePool
from newsbot.digest.quotes import Quote, QuoteBook, pick_quote
from newsbot.digest.select import Pick, select

log = logging.getLogger(__name__)


@dataclass(slots=True)
class DigestEntry:
    pick: Pick
    counterpart: Counterpart | None = None


@dataclass(slots=True)
class Digest:
    day: date
    considered: int
    entries: list[DigestEntry] = field(default_factory=list)
    quote: Quote | None = None
    quote_at: time | None = None

    @property
    def empty(self) -> bool:
        return not self.entries

    def edition(self, slot: time) -> "Digest":
        """The part of the digest posted at one time: its categories, plus the quote if it goes then."""
        part = Digest(day=self.day, considered=self.considered)
        part.entries = [entry for entry in self.entries if entry.pick.category.post_at == slot]
        part.quote = self.quote if self.quote and self.quote_at == slot else None
        part.quote_at = self.quote_at
        return part


class DigestBuilder:
    def __init__(
        self,
        config: DigestConfig,
        pool: CandidatePool,
        model: JsonModel,
        session: aiohttp.ClientSession,
    ) -> None:
        self.config = config
        self._pool = pool
        self._model = model
        self._session = session
        self._book: QuoteBook | None = None

    def today(self) -> date:
        return datetime.now(self.config.timezone).date()

    async def build(self) -> Digest:
        try:
            return await self._build()
        finally:
            release = getattr(self._model, "release", None)
            if release is not None:
                await release()

    async def _build(self) -> Digest:
        candidates = await asyncio.to_thread(self._pool.recent, self.config.window_hours)
        selection, listed = await select(self._model, candidates, self.config)
        digest = Digest(day=self.today(), considered=len(listed), quote_at=self.config.quote.post_at)

        await mark_gloomy(self._model, selection.picks, self.config.gloomy_words)
        selection.picks = settle(selection.picks)

        for pick in selection.picks:
            log.info(
                "digest: %s%s -> %r (%s)",
                pick.category.key, " [gloomy]" if pick.gloomy else "", pick.candidate.title, pick.reason,
            )
            counterpart = None
            try:
                counterpart = await find_counterpart(self._model, self._session, pick, self.config)
            except DigestError as exc:
                log.warning("digest: other-language match failed for %r (%s)", pick.candidate.title, exc)
            digest.entries.append(DigestEntry(pick=pick, counterpart=counterpart))

        if digest.entries and self.config.quote.enabled:
            try:
                book = await self._quote_book()
                digest.quote = await pick_quote(
                    self._model,
                    book,
                    selection.picks,
                    selection.quote_keywords,
                    selection.remembered_quotes,
                    self.config.quote.shortlist,
                )
                if digest.quote:
                    log.info("digest: quote %r (%s)", digest.quote.line.text, digest.quote.why)
            except DigestError as exc:
                log.warning("digest: quote step failed (%s)", exc)
        return digest

    def mark_posted(self, digest: Digest, slots: list[str]) -> None:
        day = digest.day.isoformat()
        self._pool.mark_picked([entry.pick.candidate.fingerprint for entry in digest.entries], day)
        for slot in slots:
            self._pool.mark_slot_posted(day, slot)

    async def _quote_book(self) -> QuoteBook:
        if self._book is None:
            self._book = await asyncio.to_thread(QuoteBook.load, self.config.quote.dataset)
        return self._book
