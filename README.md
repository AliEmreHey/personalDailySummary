# tweetscan

Scrape selected X/Twitter accounts, score each tweet's importance with an LLM,
and deliver a digest of what matters to Telegram.

Built in small, independently verifiable phases. Every phase ends with working
code, passing tests, and updated docs, so debugging stays localized and the
next session can pick up cleanly.

> This is a personal project. It uses an unofficial scraper against X's
> internal endpoints (see [Scope and risks](#scope-and-risks)). The git repo is
> local only - it is never pushed to any remote.

## Status

| Phase | Goal | State |
|-------|------|-------|
| 0 | Environment, repo skeleton, config, smoke test | **done** |
| 1 | Scweet setup + verified live connection | **done** |
| 2 | Account selection + tweet fetch into SQLite | **done** |
| 3 | LLM importance filter (Claude CLI / Codex / DeepSeek) | **done** |
| 4 | Telegram digest bot | **done** |
| 5+ | Scheduling, proxies/multi-account, dashboards (agile) | future |

All four phases are done, merged, and live-verified. The full pipeline runs end
to end: `tweets` -> `score` -> `digest` (one command: `.\execute.ps1`).

See `LLM-summary.md` for the detailed working state for the next session/agent.

## Stack

- **Python 3.12** (pinned via `.python-version`; Scweet is tested on 3.9-3.12)
- **uv** for env + dependency management
- **pydantic-settings** for typed config from `.env`
- **SQLite** for tweet + verdict storage (from Phase 2)
- **Scweet 5.x** for scraping (from Phase 1) - cookie-based auth, no API key
- **pytest** for tests

## Setup

Requires [uv](https://docs.astral.sh/uv/) installed.

```bash
# 1. Install dependencies into a local .venv (uv fetches Python 3.12 if needed)
uv sync

# 2. Create your local env file from the template
cp .env.example .env        # PowerShell: Copy-Item .env.example .env
# Fill in secrets as you need each feature: AUTH_TOKEN (fetch), SCORE_PROVIDER
# + any key (score), TELEGRAM_BOT_TOKEN/TELEGRAM_CHAT_ID (digest). See sections below.
```

## Verify Phase 0

Two checks, both should pass:

```bash
uv run tweetscan      # prints a health summary ending in "OK"
uv run pytest         # all smoke tests green
```

`uv run tweetscan` confirms the package, config loader, and environment are
wired correctly. `uv run pytest` confirms it programmatically.

## Fetch and store tweets (Phase 2)

Needs `AUTH_TOKEN` in `.env`. Fetches recent tweets for the configured accounts
and stores them in `data/tweetscan.db`, deduped by tweet id.

```bash
uv run tweetscan tweets                  # configured accounts, default limit
uv run tweetscan tweets --limit 10       # 10 per account
uv run tweetscan tweets Polymarket nasa  # explicit handles, override config
```

- Target accounts default to `config.Settings.accounts` (currently `Polymarket`,
  `PolymarketMoney`, `demarkesports`); override per-run with positional handles
  or via `ACCOUNTS` in `.env`.
- `--limit` defaults to `fetch_limit` (20) and is clamped to `fetch_limit_max`
  (200) so a typo cannot trigger a huge scrape.
- Rate limits (`daily_tweets_limit`, `requests_per_min`, `min_delay_s`, ...) are
  in config and passed to Scweet; counts persist per account in
  `data/scweet_state.db`.
- Re-running is safe: already-stored tweets are skipped (reported as `dup`).

Limitation: each run pulls the latest N and dedups - it is not cursor-based
incremental, so if an account posts more than N tweets between runs, the oldest
of that gap are missed. Raise `--limit` or run more often. True resume can come
later (Scweet supports it).

## Score tweets (Phase 3)

Scores stored tweets that have no verdict yet and saves
`{score 0-10, worth_reading, reason, category}` to the `verdicts` table.

```bash
uv run tweetscan score                 # score up to score_batch_limit (50) unscored
uv run tweetscan score --limit 5       # score at most 5 this run
uv run tweetscan score --rescore       # re-score already-scored tweets (after criteria edits)
uv run tweetscan scores                # read-only: list verdicts (--min N, --worth-only)
```

Three providers, selected by `SCORE_PROVIDER` in `.env`, all behind a `Scorer`
interface in `scoring.py` (adding a provider is one class, no CLI/storage change):

- **`deepseek`** (recommended): DeepSeek HTTP API (OpenAI-compatible). Needs
  `DEEPSEEK_API_KEY`. **Fast** (~1-2s/tweet) and cheap. Model defaults to
  `deepseek-v4-flash`.
- **`claude_cli`** (config default): shells out to your local `claude` binary
  with `--json-schema`. Uses your Claude subscription - **no API key**. Needs
  `claude` installed and logged in. Slow (~15s/tweet, it's an agent).
- **`codex_cli`**: shells out to `codex exec` with `--output-schema`. Uses your
  ChatGPT subscription - **no API key**. Prompt fed via stdin (Windows `.cmd`
  safe). Slowest (~2 min/tweet - reasoning agent); fine for one-offs only.

Other notes:
- Importance guidance is `config.importance_criteria` - edit to retune scoring.
- Per-account rubrics: `config.criteria_overrides` maps a handle to its own
  criteria (e.g. `@demarkesports` uses a Turkish-football rubric); accounts not
  listed fall back to `importance_criteria`. Each tweet is scored by its
  account's rubric.
- Already-scored tweets are skipped; re-running only scores new ones.

## Send a digest to Telegram (Phase 4)

Sends the high-score, not-yet-sent tweets to your Telegram chat and records
them so they are never sent twice.

```bash
uv run tweetscan digest --dry-run   # compose + print, send nothing (no token needed)
uv run tweetscan digest             # send to Telegram, then mark delivered
```

Setup (`.env`):
- `TELEGRAM_BOT_TOKEN` from @BotFather (reusing an old bot is fine; `/revoke` ->
  `/token` for a fresh token if the old one may be exposed).
- `TELEGRAM_CHAT_ID` - message your bot, or use `@userinfobot` for your numeric id.

Notes:
- **Per-account threshold**: a tweet enters the digest when its score >= that
  account's bar. Default bar is `digest_min_score` (7); `config.digest_min_score_overrides`
  lowers it per account (e.g. `demarkesports` -> 5, since football scores lower).
  `--min N` forces one bar across all accounts for a one-off run.
- **Drains fully**: one `digest` run sends the entire queue, in batches of
  `digest_max_items` (20) - so `execute.ps1`/`execute.sh` deliver everything in
  one shot, no manual repeats. Newest/highest first.
- **Long messages are auto-split** to respect Telegram's 4096-char limit.
- Text is link-free (URLs stripped) and HTML entities decoded for readability.
- Send-only (no polling), HTTPS POST - isolated in `notify.py`.
- Delivery is deduped via a `sent` table, so re-running only sends new picks.

## Run the whole pipeline

`execute.ps1` runs all three steps with per-step exit-code checks:

```powershell
.\execute.ps1     # fetch -> score -> digest
```

The scoring backend comes from `SCORE_PROVIDER` in `.env`. Scoring is the slow
step (one LLM call per new tweet) - with `deepseek` it is fast; with the CLI
agents (`claude_cli`/`codex_cli`) a large backlog can take many minutes.

## Deploy on a schedule

To run automatically (e.g. 2-3x/day), the recommended host is a **Raspberry Pi**
(always-on, residential IP = safest for X). Full guide, Docker files, and cron
setup: **[docs/raspberry-pi.md](docs/raspberry-pi.md)**.

Key points: on any headless host scoring must be `SCORE_PROVIDER=deepseek` (the
CLI agents need a local subscription login); `data/` must be a persistent volume;
and run as a cron-triggered batch (`docker compose run --rm pipeline`), not a
daemon. `Dockerfile` / `compose.yaml` / `execute.sh` are included.

## X authentication (Phase 1 onward)

Scweet 3.x+ dropped username/password login - X's anti-automation defenses make
scripted login unreliable. It authenticates with the **`auth_token` cookie**
from a logged-in session instead.

To get it (do this with your dummy account, not a personal one):

1. Log into x.com in a browser with the dummy account.
2. Open DevTools (F12) -> **Application** tab -> **Cookies** -> `https://x.com`.
3. Copy the value of the **`auth_token`** cookie.
4. Put it in `.env` as `AUTH_TOKEN=...`. Scweet derives the `ct0` CSRF token itself.

`.env` is gitignored. This token grants full session access to that account -
keep it secret and never commit it.

## Project structure

```
.
|- src/tweetscan/
|  |- __init__.py     # package + __version__
|  |- config.py       # pydantic-settings config from .env (foundation, no internal deps)
|  |- logsetup.py     # shared setup_logging(); every entry point calls it once
|  |- scraper.py      # Scweet wrapper: build_client, check_connection, fetch_profile_tweets
|  |- storage.py      # SQLite: tweets + verdicts + sent (store/dedup/query)
|  |- scoring.py      # LLM scorer behind a provider interface (DeepSeek / Claude CLI / Codex CLI)
|  |- notify.py       # Telegram transport (send_message, auto-splits, retries), isolated
|  |- digest.py       # compose + per-account selection from scored tweets (pure)
|  |- runlock.py      # single-instance lock (no overlapping runs)
|  |- cli.py          # `tweetscan` CLI: health/status/check/tweets/score/scores/digest
|- tests/
|  |- test_smoke.py     # Phase 0: package + config + health
|  |- test_scraper.py   # Phase 1: wrapper + check exit-code mapping (offline)
|  |- test_logsetup.py  # logging setup
|  |- test_storage.py   # store + dedup + verdicts + sent (offline)
|  |- test_fetch.py     # normalize + clamp + tweets (incl. per-account skip)
|  |- test_scoring.py   # Verdict + 3 providers + score (incl. retry/circuit-breaker)
|  |- test_digest.py    # compose + select + telegram (incl. chunking/retry/drain)
|  |- test_runlock.py   # single-instance lock
|  |- test_alerts.py    # failure alerts + heartbeat
|  |- test_status.py    # stats + status command
|- execute.ps1        # one-command pipeline (Windows): fetch -> score -> digest
|- execute.sh         # same pipeline for Linux / the container
|- Dockerfile         # arm64/amd64 batch image (run-to-completion)
|- compose.yaml       # `docker compose run --rm pipeline`
|- docs/
|  |- raspberry-pi.md # deployment + scheduling guide
|- .env.example       # config template (copy to .env)
|- pyproject.toml     # project + deps (uv)
|- .python-version    # pinned 3.12
|- README.md
|- LLM-summary.md     # working state for the next session/agent
```

## Architecture and conventions

Layered so new phases plug in without touching existing ones:

```
config.py + logsetup.py        (settings, logging - foundation)
        ^
scraper.py  storage.py  scoring.py  notify.py  digest.py   (one concern each)
   (X I/O)   (SQLite)   (LLM score) (Telegram)  (compose)
        ^
     cli.py        (wires them; one subcommand per capability)
```

- **No upward imports**: `config` depends on nothing internal; `cli` is the only
  thing that wires pieces together. Keep it that way.
- **One config surface**: all tunables live in `config.Settings` (from `.env`).
  Do not read env vars directly elsewhere.
- **Logging**: get a logger with `logging.getLogger(__name__)` and log. Never
  call `basicConfig` outside `logsetup.py`; entry points call `setup_logging()`.
- **Scweet stays behind `scraper.py`**: nothing else imports `Scweet` directly,
  so a library change or swap is contained to one module.
- **Heavy imports are lazy**: `cli` imports Scweet/openai/CLIs only inside the
  command that needs them, so `health` and `--help` stay instant.
- **Scorer providers** are pluggable: implement `score_text(text, criteria) -> Verdict`
  and add a branch in `scoring.build_scorer`. Nothing else changes.
- **Per-account config**: `criteria_overrides` (rubric) and `digest_min_score_overrides`
  (threshold) key off the account handle, so finance and football are judged
  and filtered differently without code changes.

## Scope and risks

- **X Terms of Service**: scraping X is against its ToS and risks account
  suspension. A dedicated dummy account limits the blast radius - that is a
  deliberate choice, not an endorsement.
- **Brittleness**: Scweet calls undocumented X endpoints and can break on any
  platform change. The Scweet version is pinned; breakage is expected
  occasionally and handled per phase.
- **Rate limits**: roughly hundreds to a few thousand tweets/day per account.
  Always pass an explicit `limit`.
- **Secrets**: the `auth_token` lives only in `.env` (gitignored).
