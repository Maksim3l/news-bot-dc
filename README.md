# news-bot-dc

A Discord bot that reads websites all day and posts one digest each morning.

Every source is polled into a pool and nothing is posted as it appears. Once a day a local model (Ollama) reads everything collected in the last 24 hours and picks at most one article per category (by default "tech and research" and "good news"), or none when nothing is good enough. Each pick gets an article on the same story in the other language linked under it when one exists (`[slo]` and `[eng]`), and the digest ends with a line from The Office that fits the day's picks. By default everything goes out in one post at 08:00; a category can be given its own `post_at`.

A single source can opt into posting every new item live with `post: true`. That is off by default because a busy feed fills a channel with dozens of messages a day.

Feeds, plain HTML pages and JSON endpoints all work. Every setting lives in three local files made from templates: `.env`, `sources.yml` and `digest.yml`.

## Setup

### Ubuntu (recommended)

```bash
git clone https://github.com/Maksim3l/news-bot-dc && cd news-bot-dc
./setup.sh
```

`setup.sh` installs Docker Engine from Docker's apt repository if it is missing and creates your local config files from the templates. It asks for the Discord values below, then starts the bot and Ollama. Running it again keeps existing files and values. Both containers come back on their own after a reboot.

| Template | Your copy | Holds |
| --- | --- | --- |
| `.env.example` | `.env` | Tokens, IDs, paths and runtime knobs |
| `sources.example.yml` | `sources.yml` | Every site the bot reads |
| `digest.example.yml` | `digest.yml` | Daily digest schedule, model and categories |

None of the three is tracked by git.

### Windows

Double-click `setup.cmd`. It checks Docker Desktop (and offers to install it with winget), creates the same three files, asks the same questions and starts both containers. The window stays open at the end so you can read the result. `setup.sh` is Linux only.

### What you need

- Ubuntu or Windows with Docker Desktop, about 28 GB of RAM, so the default model's 25 GB fits while the digest builds, and about 30 GB of free disk for the model.
- A Discord bot token, the channel ID to post in, and optionally your server ID and the bot's application ID. They come from these places:

1. **Bot token**: https://discord.com/developers/applications, **New Application**, give it a name. Open **Bot**, press **Reset Token**, copy it. Discord shows it only once; if you lose it, reset again. Anyone with the token controls the bot, so it only goes in `.env`.
2. **Application ID**: same app, **General Information > Application ID**. Optional; with it the bot logs a ready invite link on startup.
3. **Invite the bot**: **OAuth2 > URL Generator**, scopes `bot` and `applications.commands`, permissions `Send Messages` and `Embed Links`. Open the generated URL and pick your server.
4. **Channel ID and server ID**: in Discord, **User Settings > Advanced > Developer Mode** on. Right-click the channel, **Copy Channel ID**. Right-click the server icon, **Copy Server ID** (optional; slash commands then appear immediately instead of within an hour).

### Without docker

```bash
make setup                 # venv, packages, local config files
# fill in DISCORD_TOKEN and DISCORD_CHANNEL_ID in .env, install Ollama yourself
python -m newsbot
```

No privileged intents have to be enabled. The bot never reads message content.

Check every site without a Discord token:

```bash
docker compose run --rm newsbot python -m newsbot check     # or without docker: python -m newsbot check
```

That prints one line per source, with the newest headline it found or the reason it failed, then the digest schedule.

To see what the digest would pick right now, without posting anything:

```bash
docker compose run --rm newsbot python -m newsbot digest
```

It fetches every source once, fills the pool and prints the picks, English links and quote.

## Adding a site

### From Discord

```
/watch url: https://www.phoronix.com
```

The bot finds the feed behind the page, writes it into `sources.yml` and starts polling it into the digest pool. Add `name:` if you want to override the name.

### By editing sources.yml

```yaml
sources:
  - name: Slo-Tech
    url: https://slo-tech.com/rss
```

Then run `/reload` in Discord, or restart. Two lines is a complete entry, everything else is optional:

| Key | Default | Meaning |
| --- | --- | --- |
| `name` | required | Shown in the digest, must be unique |
| `url` | required | Feed or page URL |
| `type` | `rss` | `rss`, `html` or `json` |
| `interval` | `POLL_INTERVAL` | Seconds between polls |
| `enabled` | `true` | `false` pauses the source without deleting it |
| `filters` | none | `include` and `exclude` lists of regexes |
| `selectors` | none | Required for `html` and `json` |
| `headers` | none | Extra HTTP headers, for example an API key |
| `language` | `en` | `sl` for Slovenian sources; a pick is paired with the same story in the other language (English for `sl`, Slovenian for `en`) |
| `post` | `false` | `true` also posts every new item from this source the moment it appears |

These three only apply to a source with `post: true`:

| Key | Default | Meaning |
| --- | --- | --- |
| `channel` | `DISCORD_CHANNEL_ID` | Channel ID, or a name from the `channels` block |
| `max_items` | `MAX_ITEMS_PER_POLL` | Most posts per poll, the rest follow next tick |
| `color` | derived from the name | Embed colour, for example `"#2b7fff"` |

A `defaults:` block at the top of `sources.yml` applies to every source. `post: true` there turns live posting on for all of them at once, which is what floods a channel.

Channel IDs can be named once and used in `digest.yml` and in `post: true` sources:

```yaml
channels:
  slovenija: 123456789012345678
  tech: 987654321098765432

sources:
  - name: Slo-Tech
    url: https://slo-tech.com/rss
    post: true
    channel: tech
```

### Sites without a feed

Point `item` at each card on the page and read the rest from inside it. A selector ending in `@attr` reads that attribute, a bare selector reads text, and `@attr` alone reads the item element itself. Relative links are resolved against `url`.

```yaml
  - name: Example Blog
    url: https://example.com/news
    type: html
    selectors:
      item: "article.post"
      title: "h2 a"
      link: "h2 a@href"
      summary: "p.excerpt"
      image: "img@src"
      published: "time@datetime"
```

Check the selectors before trusting them:

```bash
python -m newsbot check "Example Blog"
```

### JSON endpoints

Selectors are dotted paths, and `item` points at the list.

```yaml
  - name: Example API
    url: https://example.com/api/posts
    type: json
    selectors:
      item: "data.posts"
      title: "headline"
      link: "permalink"
      published: "published_at"
```

### Filtering

Both lists are case-insensitive regexes matched against title and summary. `exclude` is applied first, then `include` acts as an allowlist.

```yaml
  - name: Slo-Tech
    url: https://slo-tech.com/rss
    filters:
      include:
        - "linux|nvidia|amd"
      exclude:
        - "oglasno sporocilo"
```

### Sites without a usable feed

A Google News search feed works for any site or keyword. The template reads GZS and all Dewesoft mentions this way:

```yaml
  - name: GZS
    url: https://news.google.com/rss/search?q=site:gzs.si&hl=sl&gl=SI&ceid=SI:sl
    language: sl
```

## Daily digest

Collecting uses no model: every fetched item goes into a pool. The model runs once a day inside a fixed window:

| Time (default) | What happens |
| --- | --- |
| `build_at` 05:00 | Model loads, reads the pool, picks every category, finds the other-language links and the quote |
| `build_deadline` 06:30 | Anything still running is stopped; the model is unloaded either way |
| `post_at` 08:00 | Every pick and the quote are posted as one message. No model involved |

A category can set its own `post_at` to go out separately; categories sharing a time go out as one message, and `quote.post_at` says which message carries the quote. Every post time must be at or after `build_deadline`, so the model never runs during the day.

The built digest is stored in `data/`, so a restart between build and post times still posts it, and each post time goes out once. If the bot was off for the whole build window, that day is skipped rather than built during working hours.

The build sends the last `window_hours` of the pool to the model in one request and asks for at most one article per category. Then:

1. A category with `prefer` patterns is filled by a matching article whenever one exists, whatever the model chose. The template makes anything mentioning Dewesoft win the tech slot.
2. Each pick is paired with the same story in the other language: English for a Slovenian pick, Slovenian for an English one. An article from the pool is used if the model found one covering the same story. Otherwise the bot searches Google News in that language and the model checks which result is the same story, or none. The two are labelled `[slo]` and `[eng]`.
3. The model gives theme words and Office lines it remembers. Remembered lines are checked against the full transcript in `assets/office_quotes.csv`; unverified ones are dropped. The verified lines plus the best keyword matches go back to the model, which chooses one, or none when no line connects to the day's articles. The posted quote is always the transcript's text, never the model's.

A category with `only_after_gloomy: true` is dropped unless another pick of the day is downbeat. A pick is downbeat when its headline matches one of the `gloomy_words` regexes in `digest.yml`, or when the model, asked separately about the picks, calls it mixed or gloomy. The template uses it for a "cute" slot that closes the digest on a light story after a gloomy one.

Picked articles are never picked again, and each day posts at most once even across restarts.

### Model

The default is `qwen3.6:35b` on Ollama: 35B parameters, 3B used per token, so it runs on a CPU without a GPU. It needs about 25 GB of RAM during the build and none outside it. The bot unloads it as soon as the build ends.

A day is three to five requests. With `max_candidates: 150` and `summary_chars: 100` the largest prompt is roughly 10k tokens. The bot logs reading and writing speed for every request (`ollama: read N tokens at X tok/s`), so after the first run you can see how much of the 90-minute window the build uses, then trade `max_candidates` and `summary_chars` against it.

`provider: anthropic` with a Claude model ID and `ANTHROPIC_API_KEY` in `.env` runs the same steps through the Claude API instead.

Categories are plain data in `digest.yml`:

```yaml
categories:
  - key: tech
    title: Tech and research
    brief: >
      A notable technology improvement, research result, or new EU rule...
    prefer:
      - "dewe ?soft"
    prefer_note: Anything new about Dewesoft takes this slot.
```

Add, remove or reword categories there and run `/reload`. The rest of the file (time, time zone, model, effort, quality bar, window sizes) is commented in the template.

## Commands

| Command | Who | What it does |
| --- | --- | --- |
| `/sources` | everyone | Lists every configured site |
| `/status` | everyone | Last poll, posts sent and last error per site |
| `/preview name` | everyone | Shows the newest items without posting them |
| `/watch url` | Manage Server | Finds a site's feed and starts watching it |
| `/unwatch name` | Manage Server | Stops watching, optionally forgets its history |
| `/pause name` | Manage Server | Pauses a site, keeps the entry |
| `/resume name` | Manage Server | Resumes a paused site |
| `/pollnow [name]` | Manage Server | Reads one site or all of them into the pool immediately |
| `/reload` | Manage Server | Re-reads `sources.yml` and `digest.yml` from disk |
| `/digest [post] [rebuild]` | Manage Server | Shows today's stored digest only to you (builds it first if there is none); `post:true` posts it, `rebuild:true` runs the model again |

## Settings

Everything in `.env` except the first two values has a working default.

| Variable | Default | Meaning |
| --- | --- | --- |
| `DISCORD_TOKEN` | required | Bot token |
| `DISCORD_CHANNEL_ID` | required unless every source names a channel | Default channel |
| `OLLAMA_URL` | `http://localhost:11434` | Ollama for the digest; docker compose overrides it with its own container |
| `ANTHROPIC_API_KEY` | empty | Only for `provider: anthropic` in `digest.yml` |
| `DISCORD_GUILD_ID` | empty | Set it for instant slash command registration |
| `DISCORD_APPLICATION_ID` | empty | Bot application ID; enables the invite link in the log |
| `SOURCES_FILE` | `sources.yml` | Watch list location |
| `DIGEST_FILE` | `digest.yml` | Digest settings; missing file turns the digest off |
| `DATABASE_PATH` | `data/seen.sqlite3` | Dedupe database |
| `POLL_INTERVAL` | `600` | Default seconds between polls |
| `MAX_ITEMS_PER_POLL` | `5` | Flood guard per source per poll |
| `ANNOUNCE_BACKLOG` | `false` | `true` posts everything a site already has on the first poll |
| `HTTP_TIMEOUT` | `20` | Seconds before a slow site is given up on |
| `RETENTION_DAYS` | `90` | How long a posted item is remembered |
| `USER_AGENT` | a browser-like string | Some sites block the default python agent |
| `LOG_LEVEL` | `INFO` | `DEBUG` prints every poll |

## Behaviour worth knowing

Each source polls on its own timer in its own task. One broken selector or one site returning 503 does not stop the others; failures back off exponentially up to an hour and show up in `/status`.

The rest of this section is about sources with `post: true`.

The first poll of a new site records what already exists and posts nothing, so adding twenty sites does not dump a thousand messages into the channel. Set `ANNOUNCE_BACKLOG=true` if you want the opposite.

Posted items are remembered in SQLite by source and URL, so restarts never repeat a story. Delete `data/seen.sqlite3` to make the bot forget everything, or use `/unwatch name forget:true` for one site.

When a site publishes more than `max_items` between two polls, the oldest are posted first and the rest arrive on the next tick. Nothing is dropped.

## Running in the background

```bash
make docker
```

That copies any missing templates first, then runs `docker compose up -d --build`, which starts two containers:

- `newsbot`, which reads `.env` and mounts `sources.yml`, `digest.yml` and `data/` from the host. Every setting stays local: edit the files, then `/reload` (YAML) or `docker compose restart` (`.env`).
- `ollama`, reachable only by the bot. Models live in the `ollama` volume, so the roughly 23 GB download happens once. On first start the bot asks it to download the configured model; follow it with `docker compose logs -f newsbot`.

On Windows instead of Ubuntu, Docker Desktop gives its VM half the PC's RAM by default. The model needs about 25 GB of that.

Create `sources.yml` and `digest.yml` before the first `docker compose up`. If they are missing, docker creates empty directories with those names and the bot stops with a message saying so.

For systemd instead:

```ini
[Unit]
Description=news-bot-dc
After=network-online.target

[Service]
WorkingDirectory=/opt/news-bot-dc
ExecStart=/opt/news-bot-dc/.venv/bin/python -m newsbot
Restart=always

[Install]
WantedBy=multi-user.target
```

## Layout

```
newsbot/
  config.py       .env and sources.yml into typed settings
  models.py       the Item every fetcher produces
  fetchers/       rss.py, html.py, json_api.py, registered by type name
  filters.py      include and exclude matching
  store.py        SQLite dedupe
  http.py         one shared session
  poller.py       one loop per source: fetch, filter, dedupe, publish
  discovery.py    finds the feed behind a page
  subscribe.py    turns a pasted URL into a source entry
  sourcefile.py   edits sources.yml without losing comments
  render.py       Item to Discord embed
  digest/
    config.py     digest.yml into typed settings
    pool.py       every fetched item, stored for the daily pick
    llm.py        the only module calling a model (Ollama or Claude API)
    select.py     one article per category, preferred patterns enforced
    english.py    the same story in the other language, both directions
    quotes.py     Office transcript search and quote verification
    builder.py    runs the steps in order
    codec.py      stores a built digest until post time
    render.py     digest to Discord embeds or plain text
    scheduler.py  build window and post time
  bot.py          the Discord client
  commands.py     slash commands
  __main__.py     run, check and digest entry points
assets/
  office_quotes.csv   29k lines from the schrute transcript (MIT), rebuilt by tools/build_office_quotes.py
```

Adding a new kind of site means one module in `fetchers/` with a `@register("name")` decorator. Nothing else changes.

## Tests

```bash
pip install pytest pytest-asyncio
pytest -q
```

The suite runs offline; the network is stubbed.
