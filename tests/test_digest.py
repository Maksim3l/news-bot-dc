from __future__ import annotations

import re
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from newsbot.config import ConfigError, Settings
from newsbot.digest import english as english_module
from newsbot.digest import codec
from newsbot.digest.builder import DigestBuilder
from newsbot.digest.config import Category, DigestConfig, OllamaSettings, QuoteSettings, load_digest
from newsbot.digest.pool import CandidatePool
from newsbot.digest.quotes import Line, QuoteBook
from newsbot.digest.render import build_digest_embeds, digest_text
from newsbot.digest.scheduler import DayState, next_step
from newsbot.digest.mood import mark_gloomy, settle
from newsbot.digest.select import build_prompt, parse_selection, shortlist
from newsbot.models import Item

REPOSITORY_ROOT = Path(__file__).resolve().parent.parent
NOW = datetime.now(timezone.utc)


class FakeModel:
    """Answers each ask() with the next canned reply and records the prompts it was given."""

    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies = list(replies)
        self.prompts: list[str] = []

    async def ask(self, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
        self.prompts.append(prompt)
        return self.replies.pop(0)


def make_config(**overrides: Any) -> DigestConfig:
    values: dict[str, Any] = dict(
        enabled=True,
        channel_id=1,
        build_at=time(5, 0),
        build_deadline=time(6, 30),
        timezone=ZoneInfo("Europe/Ljubljana"),
        provider="ollama",
        model="qwen3.6:35b",
        effort="medium",
        refusal_fallback=False,
        window_hours=24,
        max_age_hours=48,
        max_candidates=400,
        summary_chars=100,
        keep_days=14,
        post_when_empty=False,
        quality_bar="",
        categories=[
            Category(
                "tech", "Tech", "tech news", post_at=time(12, 0),
                prefer=(re.compile("dewe ?soft", re.I),), prefer_note="Dewesoft wins",
            ),
            Category("good_news", "Good news", "climate and good news", post_at=time(8, 0)),
        ],
        quote=QuoteSettings(post_at=time(12, 0)),
    )
    values.update(overrides)
    return DigestConfig(**values)


def item(source: str, title: str, hours_ago: float = 1, summary: str = "") -> Item:
    return Item(
        source=source,
        title=title,
        url=f"https://example.com/{abs(hash(title))}",
        summary=summary,
        published=NOW - timedelta(hours=hours_ago),
    )


@pytest.fixture
async def aiohttp_server_factory():
    """A stand-in Ollama: records request bodies and answers like the real API."""
    from aiohttp import web
    from aiohttp.test_utils import TestServer

    servers: list[TestServer] = []

    async def factory(seen: list, models: list[str], done_reason: str = "stop") -> TestServer:
        async def tags(request: web.Request) -> web.Response:
            return web.json_response({"models": [{"name": name} for name in models]})

        async def record(request: web.Request) -> web.Response:
            body = await request.json()
            seen.append((request.path, body))
            if request.path == "/api/chat":
                return web.json_response({
                    "message": {"content": '{"ok": true}'}, "done_reason": done_reason,
                    "prompt_eval_count": 100, "prompt_eval_duration": 10**9, "eval_count": 5, "eval_duration": 10**9,
                })
            return web.json_response({"status": "success"})

        app = web.Application()
        app.router.add_get("/api/tags", tags)
        for path in ("/api/chat", "/api/pull", "/api/generate"):
            app.router.add_post(path, record)
        server = TestServer(app)
        await server.start_server()
        servers.append(server)
        return server

    yield factory
    for server in servers:
        await server.close()


@pytest.fixture
def pool(tmp_path: Path) -> CandidatePool:
    return CandidatePool(tmp_path / "seen.sqlite3")


def fill(pool: CandidatePool) -> None:
    pool.add([item("Slo-Tech", "Nova baterija podvoji domet", 3)], "sl", 48)
    pool.add(
        [
            item("Hacker News", "New battery doubles EV range", 2),
            item("Positive News", "Wolves return to the Alps", 1),
            item("Ars", "Old story", 100),
        ],
        "en",
        48,
    )


# --- pool -------------------------------------------------------------------


def test_pool_skips_old_items_and_duplicates(pool: CandidatePool) -> None:
    fill(pool)
    assert pool.add([item("Hacker News", "New battery doubles EV range", 2)], "en", 48) == 0
    titles = [c.title for c in pool.recent(24)]
    assert "Old story" not in titles
    assert titles[0] == "Wolves return to the Alps"  # newest first


def test_picked_items_never_come_back(pool: CandidatePool) -> None:
    fill(pool)
    wolves = next(c for c in pool.recent(24) if "Wolves" in c.title)
    pool.mark_picked([wolves.fingerprint], "2026-11-05")
    assert all("Wolves" not in c.title for c in pool.recent(24))


def test_built_and_posted_are_tracked_per_day_and_slot(pool: CandidatePool) -> None:
    assert pool.built_payload("2026-11-05") is None and pool.posted_slots("2026-11-05") == set()
    pool.save_built("2026-11-05", "{}")
    pool.mark_slot_posted("2026-11-05", "08:00")
    pool.mark_slot_posted("2026-11-05", "08:00")
    assert pool.posted_slots("2026-11-05") == {"08:00"}
    assert pool.built_payload("2026-11-05") == "{}"


# --- selection ----------------------------------------------------------------


def test_prompt_lists_language_source_and_preferred_flag(pool: CandidatePool) -> None:
    pool.add([item("GNews", "Dewesoft opens a new plant", 1)], "en", 48)
    prompt = build_prompt(pool.recent(24), make_config())
    assert "(en, GNews," in prompt
    assert "PREFERRED for tech" in prompt
    assert "PRIORITY: Dewesoft wins" in prompt


def test_parse_selection_maps_ids_and_respects_none(pool: CandidatePool) -> None:
    fill(pool)
    candidates = pool.recent(24)
    battery_sl = next(i for i, c in enumerate(candidates) if c.language == "sl")
    battery_en = next(i for i, c in enumerate(candidates) if c.title.startswith("New battery"))
    raw = {
        "picks": [
            {"category": "tech", "candidate_id": battery_sl, "reason": "Doubles range.", "other_language_query": "battery range", "other_language_candidate_id": battery_en},
            {"category": "good_news", "candidate_id": -1, "reason": "", "other_language_query": "", "other_language_candidate_id": -1},
        ],
        "quote_keywords": ["battery"],
        "remembered_quotes": [],
    }
    selection = parse_selection(raw, candidates, make_config())

    assert [p.category.key for p in selection.picks] == ["tech"]
    assert selection.picks[0].candidate.language == "sl"
    assert selection.picks[0].other_candidate.title == "New battery doubles EV range"


def test_same_article_cannot_fill_two_slots(pool: CandidatePool) -> None:
    fill(pool)
    candidates = pool.recent(24)
    raw = {
        "picks": [
            {"category": "tech", "candidate_id": 0, "reason": "a", "other_language_query": "", "other_language_candidate_id": -1},
            {"category": "good_news", "candidate_id": 0, "reason": "b", "other_language_query": "", "other_language_candidate_id": -1},
        ],
        "quote_keywords": [],
        "remembered_quotes": [],
    }
    assert len(parse_selection(raw, candidates, make_config()).picks) == 1


def test_preferred_item_wins_even_if_the_model_chose_otherwise(pool: CandidatePool) -> None:
    fill(pool)
    pool.add([item("Dewesoft news (sl)", "DEWESoft predstavil nov sistem", 5)], "sl", 48)
    candidates = pool.recent(24)
    other = next(i for i, c in enumerate(candidates) if c.title.startswith("New battery"))
    raw = {
        "picks": [{"category": "tech", "candidate_id": other, "reason": "battery", "other_language_query": "x", "other_language_candidate_id": -1}],
        "quote_keywords": [],
        "remembered_quotes": [],
    }
    pick = parse_selection(raw, candidates, make_config()).picks[0]

    assert pick.candidate.title == "DEWESoft predstavil nov sistem"
    assert pick.reason == "Dewesoft wins"


@pytest.mark.parametrize(("gloomy", "expected"), [(True, ["tech", "cute"]), (False, ["tech"])])
def test_cute_slot_only_follows_a_gloomy_pick(pool: CandidatePool, gloomy: bool, expected: list[str]) -> None:
    fill(pool)
    candidates = pool.recent(24)
    config = make_config(categories=[
        Category("tech", "Tech", "tech news"),
        Category("cute", "And to finish", "something sweet", only_after_gloomy=True),
    ])
    raw = {
        "picks": [
            {"category": "tech", "candidate_id": 1, "gloomy": gloomy, "reason": "a", "other_language_query": "", "other_language_candidate_id": -1},
            {"category": "cute", "candidate_id": 0, "gloomy": False, "reason": "b", "other_language_query": "", "other_language_candidate_id": -1},
        ],
        "quote_keywords": [],
        "remembered_quotes": [],
    }
    assert "ONLY AFTER GLOOMY" in build_prompt(candidates, config)
    assert [p.category.key for p in settle(parse_selection(raw, candidates, config).picks)] == expected


def cute_selection(pool: CandidatePool, title: str) -> list[Any]:
    pool.add([item("Mongabay", title, 1), item("Local", "Village bakes a giant pancake", 2)], "en", 48)
    candidates = pool.recent(24)
    config = make_config(categories=[
        Category("good_news", "Good news", "good news"),
        Category("cute", "And to finish", "something sweet", only_after_gloomy=True),
    ])
    raw = {
        "picks": [
            {"category": "good_news", "candidate_id": 0, "gloomy": False, "reason": "a", "other_language_query": "", "other_language_candidate_id": -1},
            {"category": "cute", "candidate_id": 1, "gloomy": False, "reason": "b", "other_language_query": "", "other_language_candidate_id": -1},
        ],
        "quote_keywords": [],
        "remembered_quotes": [],
    }
    return parse_selection(raw, candidates, config).picks


WORDS = (re.compile(r"\bdespite\b|\bconcerns?\b", re.I),)


async def test_headline_word_makes_a_pick_gloomy_without_asking_the_model(pool: CandidatePool) -> None:
    picks = cute_selection(pool, "Krill fishery receives certification despite concerns")
    model = FakeModel()
    await mark_gloomy(model, picks, WORDS)

    assert model.prompts == []
    assert [p.category.key for p in settle(picks)] == ["good_news", "cute"]


@pytest.mark.parametrize(("mood", "expected"), [("mixed", ["good_news", "cute"]), ("bright", ["good_news"])])
async def test_model_mood_decides_when_no_word_matches(pool: CandidatePool, mood: str, expected: list[str]) -> None:
    picks = cute_selection(pool, "Measles cases halve in a decade")
    model = FakeModel({"moods": [{"article": 0, "mood": mood}]})
    await mark_gloomy(model, picks, WORDS)

    assert "Measles cases halve" in model.prompts[0] and "pancake" not in model.prompts[0]
    assert [p.category.key for p in settle(picks)] == expected


def test_shortlist_keeps_preferred_items_past_the_cap(pool: CandidatePool) -> None:
    fill(pool)
    pool.add([item("GNews", "Dewesoft news", 40)], "en", 48)
    listed = shortlist(pool.recent(24 * 3), make_config(max_candidates=1))
    assert [c.title for c in listed] == ["Dewesoft news"]


# --- quotes -------------------------------------------------------------------


@pytest.fixture
def book() -> QuoteBook:
    return QuoteBook([
        Line(3, 21, "Product Recall", "Dwight", "Identity theft is not a joke, Jim! Millions of families suffer every year!"),
        Line(4, 1, "Fun Run", "Michael", "I'm not superstitious, but... I'm... I am a little-stitious."),
        Line(5, 2, "Example", "Pam", "The batteries in the remote are dead again."),
    ])


def test_remembered_quote_resolves_to_the_real_line(book: QuoteBook) -> None:
    line = book.verify("Identity theft is not a joke, Jim!")
    assert line is not None and line.character == "Dwight"
    assert book.verify("Global warming is my favourite holiday") is None


def test_search_matches_plurals(book: QuoteBook) -> None:
    assert book.search(["battery"], 5)[0].character == "Pam"


def test_shipped_dataset_loads() -> None:
    book = QuoteBook.load(REPOSITORY_ROOT / "assets" / "office_quotes.csv")
    assert len(book.lines) > 20000
    assert book.verify("Bears. Beets. Battlestar Galactica.") is not None


# --- end to end -----------------------------------------------------------------


async def test_build_runs_selection_english_search_and_quote(
    pool: CandidatePool, book: QuoteBook, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pool.add([item("Slo-Tech", "Nova baterija podvoji domet", 3, summary="Celica zdrzi tisoc polnjenj.")], "sl", 48)
    pool.add([item("Positive News", "Wolves return to the Alps", 1)], "en", 48)
    candidates = pool.recent(24)
    sl = next(i for i, c in enumerate(candidates) if c.language == "sl")
    en = next(i for i, c in enumerate(candidates) if c.language == "en")

    search_feed = b"""<?xml version="1.0"?><rss version="2.0"><channel>
      <item><title>Unrelated - Reuters</title><link>https://reuters.example/a</link></item>
      <item><title>Slovenian battery doubles range - Electrek</title><link>https://electrek.example/b</link></item>
    </channel></rss>"""
    searched: list[str] = []

    async def fake_download(session, url, headers=None, label=None) -> bytes:
        searched.append(url)
        return search_feed

    monkeypatch.setattr(english_module, "download", fake_download)
    model = FakeModel(
        {
            "picks": [
                {"category": "tech", "candidate_id": sl, "reason": "Range doubles.", "other_language_query": "Slovenian battery range", "other_language_candidate_id": -1},
                {"category": "good_news", "candidate_id": en, "reason": "Wolves are back.", "other_language_query": "volkovi Alpe", "other_language_candidate_id": -1},
            ],
            "quote_keywords": ["battery"],
            "remembered_quotes": ["Identity theft is not a joke, Jim!"],
        },
        {"match": 1},
        {"match": -1},
        {"line": 0, "why": "Because."},
    )
    builder = DigestBuilder(make_config(), pool, model, session=None)
    builder._book = book
    released: list[bool] = []

    async def release() -> None:
        released.append(True)

    model.release = release
    digest = await builder.build()
    assert released == [True]  # model unloaded after the build

    assert [e.pick.category.key for e in digest.entries] == ["tech", "good_news"]
    assert "Slovenian+battery+range" in searched[0]
    assert digest.entries[0].counterpart.url == "https://electrek.example/b"
    assert digest.entries[0].counterpart.source == "Electrek"
    assert "volkovi+Alpe" in searched[1] and "hl=sl" in searched[1]  # English pick is searched in Slovenian
    assert digest.entries[1].counterpart is None  # no Slovenian article on the same story
    assert digest.quote.line.character == "Dwight"  # verified remembered line comes first
    embeds = build_digest_embeds(digest)
    assert len(embeds) == 3
    assert embeds[0].title.startswith("[slo] ") and embeds[0].fields[0].name == "[eng]"
    assert not embeds[1].title.startswith("[")  # no counterpart, no tag
    assert embeds[0].description == "Celica zdrzi tisoc polnjenj."  # the feed's summary, not the model's reason
    assert embeds[1].description is None and "Wolves are back." not in digest_text(digest)
    assert "Wolves return to the Alps" in digest_text(digest)

    morning, noon = digest.edition(time(8, 0)), digest.edition(time(12, 0))
    assert [e.pick.category.key for e in morning.entries] == ["good_news"] and morning.quote is None
    assert [e.pick.category.key for e in noon.entries] == ["tech"] and noon.quote is not None

    builder.mark_posted(digest, ["08:00", "12:00"])
    assert pool.recent(24) == []
    assert pool.posted_slots(digest.day.isoformat()) == {"08:00", "12:00"}

    restored = codec.load(codec.dump(digest), make_config())
    assert codec.dump(restored) == codec.dump(digest)


async def test_listed_counterpart_is_checked_before_it_is_linked(
    pool: CandidatePool, monkeypatch: pytest.MonkeyPatch
) -> None:
    pool.add([item("TechNode", "BYD secures permit for Level 3 driving tests", 1)], "en", 48)
    pool.add([item("24ur", "Doncic s trojnim dvojckom", 2)], "sl", 48)
    candidates = pool.recent(24)
    en = next(i for i, c in enumerate(candidates) if c.language == "en")
    sl = next(i for i, c in enumerate(candidates) if c.language == "sl")
    raw = {
        "picks": [{"category": "tech", "candidate_id": en, "gloomy": False, "reason": "a", "other_language_query": "BYD dovoljenje", "other_language_candidate_id": sl}],
        "quote_keywords": [],
        "remembered_quotes": [],
    }
    config = make_config()
    pick = parse_selection(raw, candidates, config).picks[0]
    assert pick.other_candidate is not None

    async def no_results(session, url, headers=None, label=None) -> bytes:
        return b"""<?xml version="1.0"?><rss version="2.0"><channel></channel></rss>"""

    monkeypatch.setattr(english_module, "download", no_results)
    wrong = await english_module.find_counterpart(FakeModel({"match": -1}), None, pick, config)
    right = await english_module.find_counterpart(FakeModel({"match": 0}), None, pick, config)

    assert wrong is None
    assert right is not None and right.title == "Doncic s trojnim dvojckom"


async def test_empty_pool_makes_no_model_call(pool: CandidatePool) -> None:
    model = FakeModel()
    digest = await DigestBuilder(make_config(), pool, model, session=None).build()
    assert digest.empty and model.prompts == []


# --- config and schedule --------------------------------------------------------


def test_digest_template_parses(settings: Settings) -> None:
    settings.sources_file = REPOSITORY_ROOT / "sources.example.yml"
    settings.digest_file = REPOSITORY_ROOT / "digest.example.yml"
    config = load_digest(settings)

    assert [c.key for c in config.categories] == ["tech", "good_news", "cute"]
    assert [c.only_after_gloomy for c in config.categories] == [False, False, True]
    assert any(word.search("certification despite concerns") for word in config.gloomy_words)
    assert any(word.search("Huawei 5G wins award") for word in config.gloomy_words)
    assert not any(word.search("Beavers return to a restored Slovenian wetland") for word in config.gloomy_words)
    assert config.post_times == [time(8)]  # one post a day
    assert config.category("tech").prefer[0].search("New from DEWESoft")
    assert config.provider == "ollama" and config.refusal_fallback is False
    assert (config.build_at, config.build_deadline) == (time(5), time(6, 30))
    assert config.quote.post_at == time(8)
    assert config.channel_id == settings.default_channel_id


def test_ollama_url_from_env_wins(settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.sources_file = REPOSITORY_ROOT / "sources.example.yml"
    settings.digest_file = REPOSITORY_ROOT / "digest.example.yml"
    monkeypatch.setenv("OLLAMA_URL", "http://ollama:11434/")
    assert load_digest(settings).ollama.url == "http://ollama:11434"


def test_times_out_of_order_are_rejected(settings: Settings) -> None:
    settings.sources_file = REPOSITORY_ROOT / "sources.example.yml"
    settings.digest_file.write_text(
        'build_at: "07:00"\nbuild_deadline: "06:30"\ncategories:\n  - key: a\n    brief: b\n', encoding="utf-8"
    )
    with pytest.raises(ConfigError, match="in order"):
        load_digest(settings)


def test_digest_rejects_category_without_brief(settings: Settings) -> None:
    settings.sources_file = REPOSITORY_ROOT / "sources.example.yml"
    settings.digest_file.write_text("categories:\n  - key: tech\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="brief"):
        load_digest(settings)


def test_missing_mounted_file_explains_the_directory_case(settings: Settings) -> None:
    settings.digest_file.mkdir()
    settings.sources_file = REPOSITORY_ROOT / "sources.example.yml"
    with pytest.raises(ConfigError, match="is a directory"):
        load_digest(settings)


def clock(hour: int, minute: int = 0, day: int = 5, month: int = 11) -> datetime:
    return datetime(2026, month, day, hour, minute, tzinfo=ZoneInfo("Europe/Ljubljana"))


FRESH = DayState(built=False)
BUILT = DayState(built=True)
MORNING_DONE = DayState(built=True, posted={time(8)})
DONE = DayState(built=True, posted={time(8), time(12)})


def test_waits_for_build_window_then_builds() -> None:
    config = make_config()
    assert next_step(config, clock(4), FRESH).seconds == 3600
    assert next_step(config, clock(5, 10), FRESH).action == "build"


def test_missed_build_window_skips_the_day() -> None:
    step = next_step(make_config(), clock(6, 30), FRESH)
    assert step.action == "wait" and step.seconds == 22.5 * 3600  # to 05:00 tomorrow


def test_built_digest_posts_each_slot_at_its_time() -> None:
    config = make_config()
    assert next_step(config, clock(6), BUILT).seconds == 2 * 3600
    step = next_step(config, clock(8), BUILT)
    assert (step.action, step.slot) == ("post", time(8))
    assert next_step(config, clock(9), MORNING_DONE).seconds == 3 * 3600
    step = next_step(config, clock(12, 1), MORNING_DONE)
    assert (step.action, step.slot) == ("post", time(12))


def test_late_start_posts_missed_slots_in_order() -> None:
    step = next_step(make_config(), clock(13), BUILT)  # bot was down at 08:00 and 12:00
    assert (step.action, step.slot) == ("post", time(8))


def test_posted_day_waits_for_tomorrow_across_dst() -> None:
    # Clocks go forward overnight on 29 March 2026 in Ljubljana: 05:00 is 20 real hours from 08:00.
    assert next_step(make_config(), clock(8, day=28, month=3), DONE).seconds == 20 * 3600


# --- ollama ---------------------------------------------------------------------


async def test_ollama_model_sends_schema_and_unloads(aiohttp_server_factory) -> None:
    import aiohttp

    from newsbot.digest.llm import OllamaJsonModel

    seen: list[tuple[str, dict]] = []
    server = await aiohttp_server_factory(seen, models=["qwen3.6:35b"])
    config = make_config(ollama=OllamaSettings(url=str(server.make_url("")).rstrip("/"), num_thread=8))
    async with aiohttp.ClientSession() as session:
        model = OllamaJsonModel(config, session)
        await model.ensure_model()
        reply = await model.ask("sys", "prompt", {"type": "object"})
        await model.release()

    assert reply == {"ok": True}
    chat = next(body for path, body in seen if path == "/api/chat")
    assert chat["format"] == {"type": "object"} and chat["stream"] is False and chat["think"] is False
    assert chat["options"] == {"temperature": 0, "num_ctx": 16384, "num_thread": 8}
    assert ("/api/generate", {"model": "qwen3.6:35b", "keep_alive": 0}) in seen
    assert all(path != "/api/pull" for path, _ in seen)  # already present


async def test_ollama_pulls_missing_model_and_reports_truncation(aiohttp_server_factory) -> None:
    import aiohttp

    from newsbot.digest.llm import DigestError, OllamaJsonModel

    seen: list[tuple[str, dict]] = []
    server = await aiohttp_server_factory(seen, models=[], done_reason="length")
    config = make_config(ollama=OllamaSettings(url=str(server.make_url("")).rstrip("/")))
    async with aiohttp.ClientSession() as session:
        model = OllamaJsonModel(config, session)
        await model.ensure_model()
        with pytest.raises(DigestError, match="num_ctx"):
            await model.ask("sys", "prompt", {"type": "object"})
    assert ("/api/pull", {"model": "qwen3.6:35b", "stream": False}) in seen


async def test_build_still_running_at_deadline_is_stopped() -> None:
    import asyncio

    from newsbot.digest.scheduler import DailyScheduler

    finished: list[bool] = []

    async def slow_build() -> None:
        await asyncio.sleep(5)
        finished.append(True)

    async def nothing(*_args) -> None:
        return None

    scheduler = DailyScheduler(make_config(), nothing, slow_build, nothing)
    # 50 ms before the 06:30 deadline
    await scheduler._run_build(clock(6, 29) + timedelta(seconds=59.95))
    assert finished == []


def test_quote_defaults_to_the_last_post_and_posts_cannot_precede_the_deadline(settings: Settings) -> None:
    settings.sources_file = REPOSITORY_ROOT / "sources.example.yml"
    settings.digest_file.write_text(
        "categories:\n"
        "  - {key: a, brief: b, post_at: '08:00'}\n"
        "  - {key: c, brief: d, post_at: '12:30'}\n",
        encoding="utf-8",
    )
    assert load_digest(settings).quote.post_at == time(12, 30)

    settings.digest_file.write_text("categories:\n  - {key: a, brief: b, post_at: '06:00'}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="earliest post_at"):
        load_digest(settings)
