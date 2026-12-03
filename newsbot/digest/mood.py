"""Decides which picks are downbeat, and with that whether the only-after-gloomy slot is shown.

The selection call also returns a gloomy flag per pick, but it is one question among many there and
the model often answers it wrong. Here it is asked on its own, and a headline word list backs it up.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from newsbot.digest.llm import DigestError, JsonModel
from newsbot.digest.select import Pick

log = logging.getLogger(__name__)

MOODS = ("bright", "mixed", "gloomy")

SYSTEM = """You judge the mood of news articles chosen for a daily digest. Give each article one mood:
- bright: nothing dark in it at all. Something built, restored, protected, invented or working well,
  told without a catch, and not about a big corporation.
- mixed: positive on the surface but with a shadow. Good news about a grim subject (disease, deaths,
  extinction, war, disaster, pollution, crime, poverty getting better). Good news that someone objects
  to: "despite concerns", "critics say", "controversial", "but", a certification or deal that
  campaigners oppose. Any story about a big mainstream corporation (big tech, telecoms, carmakers,
  banks, oil), whatever it reports. Politics, regulation and trade disputes.
- gloomy: plainly bad, worrying or doom-laden news.
Judge by the subject and the headline, not by whether the outcome is good. When unsure between
bright and mixed, answer mixed."""

SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "moods": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "article": {"type": "integer"},
                    "mood": {"type": "string", "enum": list(MOODS)},
                },
                "required": ["article", "mood"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["moods"],
    "additionalProperties": False,
}


def gloomy_word(pick: Pick, words: tuple[re.Pattern[str], ...]) -> str:
    """The first word-list pattern found in the pick's headline, or an empty string."""
    for pattern in words:
        match = pattern.search(pick.candidate.title)
        if match:
            return match.group(0)
    return ""


def build_prompt(picks: list[Pick]) -> str:
    lines = [f"Articles ({len(picks)}):"]
    for index, pick in enumerate(picks):
        summary = pick.candidate.summary[:300]
        tail = f" | {summary}" if summary else ""
        lines.append(f"[{index}] ({pick.candidate.source}) {pick.candidate.title}{tail}")
    return "\n".join(lines)


async def mark_gloomy(model: JsonModel, picks: list[Pick], words: tuple[re.Pattern[str], ...]) -> None:
    """Sets gloomy on every pick the word list or the model finds downbeat. Never clears a flag."""
    judged = [pick for pick in picks if not pick.category.only_after_gloomy]
    for pick in judged:
        word = gloomy_word(pick, words)
        if word and not pick.gloomy:
            log.info("digest: %r is gloomy (headline has %r)", pick.candidate.title, word)
            pick.gloomy = True

    # The model's answer only matters when a slot depends on it and the word list has not settled it.
    waiting = any(pick.category.only_after_gloomy for pick in picks)
    if not waiting or not judged or any(pick.gloomy for pick in judged):
        return
    try:
        raw = await model.ask(SYSTEM, build_prompt(judged), SCHEMA)
    except DigestError as exc:
        log.warning("digest: mood check failed (%s)", exc)
        return
    for entry in raw.get("moods") or []:
        index, mood = entry.get("article"), entry.get("mood")
        if isinstance(index, int) and 0 <= index < len(judged) and mood in ("mixed", "gloomy"):
            log.info("digest: %r is gloomy (model says %s)", judged[index].candidate.title, mood)
            judged[index].gloomy = True


def settle(picks: list[Pick]) -> list[Pick]:
    """Drops the only-after-gloomy picks on a day with nothing gloomy before them."""
    if any(pick.gloomy for pick in picks if not pick.category.only_after_gloomy):
        return picks
    return [pick for pick in picks if not pick.category.only_after_gloomy]
