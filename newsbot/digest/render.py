"""Digest to Discord embeds, and to plain text for the command-line dry run."""

from __future__ import annotations

import discord

from newsbot.digest.builder import Digest
from newsbot.digest.pool import Candidate

QUOTE_COLOUR = discord.Colour(0x8a9ba8)
PICK_COLOURS = (0x2b7fff, 0x2ecc71, 0xe67e22, 0x9b59b6)
DESCRIPTION_LIMIT = 1000
BLURB_LIMIT = 300


def blurb(candidate: Candidate) -> str:
    """The text under a pick's headline: the article's own summary from its feed.

    Never the model's sentence, which can describe a different article from the list.
    Empty when the feed gave no summary or only repeated the headline (Google News does).
    """
    text = " ".join(candidate.summary.split())
    if not text or text.casefold().startswith(candidate.title.casefold()[:60]):
        return ""
    if len(text) <= BLURB_LIMIT:
        return text
    return text[:BLURB_LIMIT].rsplit(" ", 1)[0].rstrip(".,;:") + "..."


def digest_heading(digest: Digest) -> str:
    return f"**Daily digest, {digest.day.day} {digest.day:%b %Y}**"


def language_tag(language: str) -> str:
    """Short label on an article shown in two languages: sl -> slo, en -> eng."""
    return {"sl": "slo", "en": "eng"}.get(language, language)


def build_digest_embeds(digest: Digest) -> list[discord.Embed]:
    embeds = []
    for index, entry in enumerate(digest.entries):
        pick = entry.pick
        tag = f"[{language_tag(pick.candidate.language)}] " if entry.counterpart else ""
        embed = discord.Embed(
            title=f"{tag}{pick.candidate.title}"[:256],
            url=pick.candidate.url or None,
            description=blurb(pick.candidate) or None,
            colour=discord.Colour(PICK_COLOURS[index % len(PICK_COLOURS)]),
        )
        embed.set_author(name=pick.category.title[:256])
        other = entry.counterpart
        if other:
            embed.add_field(
                name=f"[{language_tag(other.language)}]",
                value=f"[{other.title[:200]}]({other.url}) ({other.source})"[:1024],
                inline=False,
            )
        embed.set_footer(text=pick.candidate.source)
        embeds.append(embed)

    if digest.quote:
        line = digest.quote.line
        embed = discord.Embed(
            title="Quote of the day",
            description=f"> {line.text}\n\n{line.credit}"[:DESCRIPTION_LIMIT],
            colour=QUOTE_COLOUR,
        )
        if digest.quote.why:
            embed.set_footer(text=digest.quote.why[:2048])
        embeds.append(embed)
    return embeds


def digest_text(digest: Digest) -> str:
    lines = [f"Daily digest {digest.day.isoformat()} ({digest.considered} articles considered)", ""]
    if digest.empty:
        lines.append("Nothing cleared the bar.")
    for entry in digest.entries:
        pick = entry.pick
        other = entry.counterpart
        tag = f"[{language_tag(pick.candidate.language)}] " if other else ""
        heading = f"[{pick.category.post_at:%H:%M} {pick.category.title}]"
        lines += [f"{heading} {tag}{pick.candidate.title}", f"  {pick.candidate.url}"]
        if blurb(pick.candidate):
            lines.append(f"  {blurb(pick.candidate)}")
        if other:
            lines.append(f"  [{language_tag(other.language)}] {other.title} ({other.source}) {other.url}")
        lines.append("")
    if digest.quote:
        lines += [f'"{digest.quote.line.text}"', f"  {digest.quote.line.credit}", f"  {digest.quote.why}"]
    return "\n".join(lines)
