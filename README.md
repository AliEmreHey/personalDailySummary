# tweetscan

A small, opinionated pipeline that watches a curated list of X/Twitter accounts,
lets an LLM rate each post by importance, and delivers a clean Telegram digest
of what actually matters - so you never doom-scroll for one good signal again.

> **This repository is public. Secrets stay local.** All credentials
> (`auth_token`, API keys, Telegram tokens) live in `.env`, and the runtime
> database lives in `data/` - both are gitignored and must never be committed.
> Local-only notes live in files matched by the gitignore. Treat anything you
> commit as world-readable, because it is.

## What it does

- **Scrapes** recent tweets from configured accounts via [Scweet](https://github.com/Altimis/Scweet) (cookie auth, no API key needed) and stores them in SQLite, deduped by tweet id.
- **Scores** every new tweet 0-10 for importance with one of three pluggable LLM backends: DeepSeek API, Claude CLI, or Codex CLI. Per-account scoring rubrics keep finance, football, and general news judged on their own terms.
- **Delivers** the high-scoring picks to a Telegram chat as a digest - drained in one shot, link-free, auto-split for length, and deduped so each tweet is sent at most once.

One command runs the whole pipeline (`fetch -> score -> digest`); one cron entry on any always-on box keeps it ticking.

## Stack

- Python 3.12 (pinned; Scweet supports 3.9-3.12)
- [uv](https://docs.astral.sh/uv/) for env + deps
- pydantic-settings for typed `.env` config
- SQLite for storage
- Scweet 5.x for scraping
- pytest (78 tests, one live-gated skip)

## Setup

```bash
git clone git@github.com:AliEmreHey/personalDailySummary.git tweetscan
cd tweetscan
uv sync                                # installs Python 3.12 + deps into .venv
cp .env.example .env                   # PowerShell: Copy-Item .env.example .env
# Fill .env with the secrets you need (see Configuration below).
```

Verify the install:

```bash
uv run tweetscan      # health summary, exits with "OK"
uv run pytest         # all 78 tests green (one live test gated by env var)
```

## Configuration

Every tunable lives in `config.Settings` and is read from `.env`. Minimum required per feature:

| Feature                                | Required in `.env`                                   |
|----------------------------------------|------------------------------------------------------|
| Fetch tweets                           | `AUTH_TOKEN`                                         |
| Score with DeepSeek                    | `SCORE_PROVIDER=deepseek` + `DEEPSEEK_API_KEY`       |
| Score with Claude/Codex (subscription) | `SCORE_PROVIDER=claude_cli` *or* `codex_cli`         |
| Send Telegram digest                   | `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID`            |

See `.env.example` for every knob, each commented.

## Usage

```bash
# Fetch
uv run tweetscan tweets                     # configured accounts, default limit
uv run tweetscan tweets --limit 10
uv run tweetscan tweets Polymarket NASA     # explicit handles override config

# Score
uv run tweetscan score                      # score up to score_batch_limit (50) unscored
uv run tweetscan score --rescore            # re-score everything (after editing criteria)
uv run tweetscan scores --min 7             # read-only: list verdicts >= 7
uv run tweetscan scores --worth-only

# Digest
uv run tweetscan digest --dry-run           # compose and print, send nothing
uv run tweetscan digest                     # send to Telegram, mark delivered

# Whole pipeline
./execute.sh        # Linux / macOS:  fetch -> score -> digest
.\execute.ps1       # Windows
```

Operational commands: `health`, `status` (DB counts + current provider), `check` (live Scweet ping).

### Fetching

- Targets default to `config.Settings.accounts`; override per-run with positional handles, or set `ACCOUNTS` in `.env` as a JSON list.
- `--limit` defaults to `fetch_limit` (20) and is clamped to `fetch_limit_max` (200) so a typo cannot trigger a huge scrape.
- Re-runs are safe - known tweet ids are skipped (reported as `dup`).
- Limitation: each run pulls the latest N and dedups, so it is not cursor-based incremental. If an account posts more than N between runs, the oldest of that gap are missed. Raise `--limit` or run more often.

### Scoring

Three backends, selected by `SCORE_PROVIDER`. All implement the same `Scorer` interface in `scoring.py`, so swapping is one line in `.env`:

| Provider     | Speed         | Needs                                           |
|--------------|---------------|-------------------------------------------------|
| `deepseek`   | ~1-2 s/tweet  | `DEEPSEEK_API_KEY`                              |
| `claude_cli` | ~15 s/tweet   | local `claude` binary, logged into Anthropic    |
| `codex_cli`  | ~2 min/tweet  | local `codex` binary, logged into ChatGPT       |

For headless deploys, use `deepseek` - the CLI agents need a local subscription session.

The base rubric is `importance_criteria` in `config.py`. Per-account rubrics live in `criteria_overrides` (for example, `demarkesports` uses a Turkish-football rubric, `bosunatiklama` uses a Turkish-news rubric); accounts not listed fall back to the default. Edit the rubrics in place and re-run `score --rescore` to re-rate the back catalog with the new prompts.

The model returns a typed `Verdict`:

```json
{"score": 10, "worth_reading": true, "reason": "Massive geopolitical shock; immediately spikes oil and roils markets.", "category": "geopolitics"}
```

### Digesting

- A tweet enters the digest when its score >= that account's threshold. Default bar is `digest_min_score` (7); `digest_min_score_overrides` lowers it per-account (e.g. football -> 5, since football scores lower on a strict rubric).
- One run drains the entire queue in batches of `digest_max_items` (20), newest/highest first.
- Long messages auto-split at Telegram's 4096-char cap.
- URLs stripped, HTML entities decoded for readability.
- Delivery is deduped via a `sent` table - re-running sends only new picks.

`--min N` forces a single bar across all accounts for one-off runs.

## X authentication

Scweet 3.x+ dropped username/password login; X's anti-automation defenses broke it. The library now authenticates with the `auth_token` cookie from a logged-in browser session.

Use a **dummy account**, not your personal one:

1. Log into x.com in a browser with the dummy account.
2. DevTools (F12) -> **Application** tab -> **Cookies** -> `https://x.com`.
3. Copy the value of the `auth_token` cookie.
4. Paste it into `.env` as `AUTH_TOKEN=...`. Scweet derives the `ct0` CSRF token itself.

This token grants full session access to that account - keep it secret and never commit it. `.env` is gitignored; do not paste it into issues, screenshots, gists, or chats either.

## Deployment

Bundled `Dockerfile` + `compose.yaml` produce an arm64/amd64 batch image. The
image is run-to-completion, not a daemon - schedule it with cron, systemd
timers, or anything else that fires periodic processes:

```bash
docker compose run --rm pipeline    # one full fetch -> score -> digest cycle
```

A Raspberry Pi (always-on, residential IP, low power) makes a comfortable host. `data/` must be a persistent volume so the SQLite DB and Scweet state survive container restarts. On any headless host, use `SCORE_PROVIDER=deepseek` - the CLI agents need a local subscription session and will not work in a container.

## Architecture

Layered so new features plug in without touching existing ones:

```
config.py + logsetup.py             (settings, logging - foundation)
        ^
scraper.py  storage.py  scoring.py  notify.py  digest.py
   (X I/O)   (SQLite)   (LLM)       (Telegram)  (compose)
        ^
     cli.py             (wires them; one subcommand per capability)
```

Design rules that keep additions clean:

- **No upward imports.** `config` depends on nothing internal; `cli` is the only thing that wires pieces together.
- **One config surface.** All tunables live in `config.Settings`. Never read env vars elsewhere.
- **Logging.** `logging.getLogger(__name__)` to log; only `logsetup.py` configures.
- **Scweet isolation.** Only `scraper.py` imports Scweet, so a library swap stays in one file.
- **Lazy imports.** `cli` loads Scweet/openai/CLIs only inside the command that needs them - `health` and `--help` stay instant.
- **Pluggable scorers.** Implement `score_text(text, criteria) -> Verdict` and add a branch to `scoring.build_scorer`. Nothing else changes - storage, CLI, and digest stay untouched.
- **Per-account config.** `criteria_overrides` (rubric) and `digest_min_score_overrides` (threshold) key off the account handle, so finance, football, and news are judged and filtered differently with zero code changes.

## Reliability

- **Single-instance lock** (`runlock.py`) prevents overlapping fetch/score/digest runs.
- **Scoring retries** with backoff on transient errors; a circuit breaker aborts after N consecutive failures (`SCORE_FAIL_FAST`).
- **Per-account fetch isolation** - one bad handle does not abort the rest.
- **Telegram retry** on 429 and transient network errors.
- **Failure alerts** to Telegram when a scheduled run dies (`ALERT_ON_FAILURE`, on by default); optional `DIGEST_HEARTBEAT` pings on quiet runs so you know cron is alive.
- **Exit codes**: `0` ok, `1` general, `8` config error, `9` already running.

`uv run tweetscan status` prints stored tweet count, scored count, sent count, last run timestamp, and active provider.

## Scope and risks

- **X Terms of Service.** Scraping X is against its ToS and risks account suspension. Using a dedicated dummy account limits blast radius - that is harm reduction, not an endorsement.
- **Brittleness.** Scweet calls undocumented X endpoints and can break on any platform change. The Scweet version is pinned; expect occasional breakage.
- **Rate limits.** Hundreds to a few thousand tweets/day per account, ballpark. Always pass an explicit `--limit`.
- **Secrets stay local.** `.env` and `data/` are gitignored. Never commit them, never paste them into a public surface. Treat the `auth_token` and the Telegram bot token like passwords - because they are.
