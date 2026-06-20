"""tweetscan command-line entry point.

Subcommands:
- ``health`` (default): Phase 0 wiring check - env, config, package. No network.
- ``check``: Phase 1 live check - hits X via Scweet and confirms real data
  comes back. Needs AUTH_TOKEN in .env.
- ``tweets``: Phase 2 - fetch recent tweets for the configured accounts and
  store them in SQLite (deduped). Needs AUTH_TOKEN in .env.
- ``score``: Phase 3 - score stored tweets with the configured LLM provider
  (claude_cli by default, or deepseek) and save verdicts. ``--rescore`` re-runs
  on already-scored tweets (for tuning the criteria).
- ``scores``: list stored verdicts (read-only) for reviewing/tuning.
- ``status``: show DB location, counts, and last activity (read-only) - handy to
  confirm state persists across runs (e.g. a mounted Docker volume).
- ``digest``: Phase 4 - send a digest of high-score, unsent tweets to Telegram
  (``--dry-run`` to preview without sending). Needs TELEGRAM_* in .env.

Run with ``uv run tweetscan [subcommand]``.
"""

from __future__ import annotations

import argparse
import logging
import sys

from pydantic import ValidationError

from tweetscan import __version__
from tweetscan.config import get_settings
from tweetscan.logsetup import setup_logging

log = logging.getLogger(__name__)

# Exit codes (so the one-command check is scriptable).
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_NO_TOKEN = 2
EXIT_AUTH = 3
EXIT_RATE_LIMIT = 4
EXIT_SCWEET = 5
EXIT_NO_API_KEY = 6
EXIT_NO_TELEGRAM = 7
EXIT_CONFIG = 8
EXIT_LOCKED = 9

# Commands that write the DB - guarded by a single-instance lock.
_LOCKED_COMMANDS = {"tweets", "score", "digest"}


def cmd_health(_args: argparse.Namespace) -> int:
    """Print a health summary. No network."""
    settings = get_settings()
    auth_state = "yes" if settings.auth_token else "no (needed for `check`)"

    print("tweetscan health check")
    print(f"  version        : {__version__}")
    print(f"  python         : {sys.version.split()[0]}")
    print(f"  data_dir       : {settings.data_dir}")
    print(f"  db_path        : {settings.db_path}")
    print(f"  log_level      : {settings.log_level}")
    print(f"  auth_token set : {auth_state}")
    print("OK")
    return EXIT_OK


def _scweet_error_exit(e: Exception) -> int:
    """Map a Scweet/wrapper exception to an exit code, printing a reason to stderr.

    Shared by every command that talks to X, so error handling stays consistent.
    """
    # Imported lazily so commands that never touch X do not pay the import.
    from Scweet import AuthError, RateLimitError, ScweetError

    from tweetscan.scraper import MissingAuthToken

    if isinstance(e, MissingAuthToken):
        print(f"FAIL: {e}", file=sys.stderr)
        return EXIT_NO_TOKEN
    if isinstance(e, AuthError):
        print(
            f"FAIL: authentication rejected - token invalid or expired. ({e})\n"
            "      Get a fresh auth_token, and note Scweet benches a rejected account "
            "for 30 days - delete data/scweet_state.db to reset.",
            file=sys.stderr,
        )
        return EXIT_AUTH
    if isinstance(e, RateLimitError):
        print(f"FAIL: rate limited by X - wait and retry. ({e})", file=sys.stderr)
        return EXIT_RATE_LIMIT
    if isinstance(e, ScweetError):
        print(f"FAIL: Scweet error ({type(e).__name__}): {e}", file=sys.stderr)
        return EXIT_SCWEET
    print(f"FAIL: unexpected error ({type(e).__name__}): {e}", file=sys.stderr)
    return EXIT_ERROR


def cmd_check(args: argparse.Namespace) -> int:
    """Live Scweet check: fetch one public account's info and report."""
    from tweetscan.scraper import check_connection

    handle = args.handle
    print(f"Checking Scweet connection by fetching @{handle} ...", flush=True)
    try:
        info = check_connection(handle)
    except Exception as e:  # noqa: BLE001 - mapped to a specific exit code
        return _scweet_error_exit(e)

    # Show a few common fields if present, without assuming the exact schema.
    name = info.get("name") or info.get("username") or info.get("screen_name")
    followers = info.get("followers_count") or info.get("followers")
    print("OK - live data received.")
    print(f"  handle    : @{handle}")
    if name:
        print(f"  name      : {name}")
    if followers is not None:
        print(f"  followers : {followers}")
    print(f"  fields    : {sorted(info.keys())}")
    return EXIT_OK


def cmd_tweets(args: argparse.Namespace) -> int:
    """Fetch recent tweets for each account and store them (deduped)."""
    from tweetscan import scraper, storage

    settings = get_settings()
    handles = args.handles or settings.accounts
    if not handles:
        print("FAIL: no accounts given and none configured.", file=sys.stderr)
        return EXIT_ERROR

    # Errors that affect the whole session abort the run; an error on a single
    # account (e.g. a suspended/renamed handle) just skips that account.
    from Scweet import AccountPoolExhausted, AuthError, RateLimitError

    from tweetscan.scraper import MissingAuthToken

    abort_errors = (MissingAuthToken, AuthError, RateLimitError, AccountPoolExhausted)

    conn = storage.connect(settings.db_path)
    storage.init_db(conn)
    total_new = skipped = 0
    for handle in handles:
        try:
            records = scraper.fetch_profile_tweets(handle, limit=args.limit, settings=settings)
        except abort_errors as e:  # session-wide problem - stop the run
            conn.close()
            return _scweet_error_exit(e)
        except Exception as e:  # noqa: BLE001 - account-specific - skip, keep going
            skipped += 1
            log.warning("skipping @%s: %s: %s", handle, type(e).__name__, e)
            print(f"  @{handle}: skipped ({type(e).__name__})")
            continue
        new = storage.store_tweets(conn, records)
        total_new += new
        print(f"  @{handle}: fetched {len(records)}, new {new}, dup {len(records) - new}")

    total = storage.count_tweets(conn)
    conn.close()
    tail = f", {skipped} account(s) skipped" if skipped else ""
    print(f"OK - {total_new} new tweets stored ({total} total){tail} at {settings.db_path}")
    return EXIT_OK


def cmd_score(args: argparse.Namespace) -> int:
    """Score unscored stored tweets with the LLM and save verdicts."""
    from tweetscan import scoring, storage

    settings = get_settings()
    limit = args.limit if args.limit is not None else settings.score_batch_limit

    conn = storage.connect(settings.db_path)
    storage.init_db(conn)
    if args.rescore:
        pending = storage.get_tweets(conn, limit=limit)
        save = storage.upsert_verdict  # overwrite existing verdicts
    else:
        pending = storage.get_unscored_tweets(conn, limit=limit)
        save = storage.store_verdict  # skip already-scored
    if not pending:
        conn.close()
        print("OK - nothing to score.")
        return EXIT_OK

    try:
        scorer = scoring.build_scorer(settings)
    except scoring.MissingApiKey as e:
        conn.close()
        print(f"FAIL: {e}", file=sys.stderr)
        return EXIT_NO_API_KEY
    except ValueError as e:  # unknown SCORE_PROVIDER
        conn.close()
        print(f"FAIL: {e}", file=sys.stderr)
        return EXIT_CONFIG

    print(f"Scoring {len(pending)} tweet(s) with {scorer.model} ...", flush=True)
    scored = failed = skipped_empty = 0
    consecutive_fail = 0
    for tw in pending:
        text = (tw.get("text") or tw.get("embedded_text") or "").strip()
        if not text:  # media-only tweet - nothing to score, do not waste a call
            skipped_empty += 1
            continue
        criteria = scoring.resolve_criteria(tw.get("account", ""), settings)
        try:
            verdict = scoring.score_with_retry(
                scorer, text, criteria, settings.score_retries, settings.score_retry_delay_s
            )
        except Exception as e:  # noqa: BLE001 - bad output or exhausted retries: skip this tweet
            failed += 1
            consecutive_fail += 1
            log.warning("scoring failed for %s: %s: %s", tw["tweet_id"], type(e).__name__, e)
            # Many failures in a row = a systemic problem (bad key/model/quota,
            # provider down). Stop instead of grinding through the whole batch.
            if consecutive_fail >= settings.score_fail_fast:
                conn.close()
                print(
                    f"FAIL: scoring failed {consecutive_fail}x in a row - likely a "
                    f"provider/key/model problem. Last: {type(e).__name__}: {e}",
                    file=sys.stderr,
                )
                return EXIT_ERROR
            continue
        consecutive_fail = 0
        save(conn, scoring.verdict_record(tw["tweet_id"], verdict, scorer.model))
        scored += 1
        print(
            f"  score={verdict.score:>2} worth={str(verdict.worth_reading):5} "
            f"[{verdict.category}] {verdict.reason[:70]}"
        )

    total = storage.count_verdicts(conn)
    conn.close()
    extra = f", {skipped_empty} empty skipped" if skipped_empty else ""
    print(f"OK - scored {scored}, failed {failed}{extra}, {total} verdicts total")
    return EXIT_OK


def cmd_scores(args: argparse.Namespace) -> int:
    """Print scored tweets (highest first) for reviewing/tuning. Read-only."""
    from tweetscan import storage

    settings = get_settings()
    conn = storage.connect(settings.db_path)
    storage.init_db(conn)
    rows = storage.get_scored(conn, min_score=args.min, worth_only=args.worth_only)
    conn.close()

    if not rows:
        print("no scored tweets (run `tweetscan score`).")
        return EXIT_OK
    for r in rows:
        print(f"  [{r['score']:>2}] worth={str(bool(r['worth_reading'])):5} {r['category']}  @{r['account']}")
        print(f"       {(r['text'] or '')[:100]}")
        print(f"       why: {(r['reason'] or '')[:100]}")
    print(f"({len(rows)} shown)")
    return EXIT_OK


def cmd_digest(args: argparse.Namespace) -> int:
    """Compose a digest of unsent high-score tweets and send it to Telegram."""
    from datetime import datetime, timezone

    from tweetscan import digest, notify, storage

    settings = get_settings()
    generated_at = datetime.now().strftime("%Y-%m-%d %H:%M")

    conn = storage.connect(settings.db_path)
    storage.init_db(conn)

    # Dry run: preview the next batch only - no send, no mark, no loop.
    if args.dry_run:
        candidates = digest.select_for_digest(
            storage.get_unsent_scored(conn), settings, override_min=args.min
        )
        conn.close()
        if not candidates:
            print("OK - nothing queued.")
            return EXIT_OK
        print("--- DRY RUN (nothing sent, nothing marked) ---\n")
        print(digest.compose_digest(candidates, generated_at))
        print(f"\n--- {len(candidates)} tweet(s) in this batch; re-run without --dry-run to drain all ---")
        return EXIT_OK

    # Real run: keep sending batches until the whole queue is drained, so one
    # invocation fully delivers (no leftover backlog to chase manually).
    total_sent = batches = 0
    max_batches = 50  # safety stop (50 x digest_max_items)
    while batches < max_batches:
        candidates = digest.select_for_digest(
            storage.get_unsent_scored(conn), settings, override_min=args.min
        )
        if not candidates:
            break
        message = digest.compose_digest(candidates, generated_at)
        try:
            notify.send_message(message, settings)
        except notify.MissingTelegramConfig as e:
            conn.close()
            print(f"FAIL: {e}", file=sys.stderr)
            return EXIT_NO_TELEGRAM
        except notify.TelegramError as e:
            conn.close()
            print(f"FAIL: telegram send failed: {e}", file=sys.stderr)
            return EXIT_ERROR
        storage.mark_sent(
            conn, [c["tweet_id"] for c in candidates], datetime.now(timezone.utc).isoformat()
        )
        total_sent += len(candidates)
        batches += 1

    conn.close()
    if total_sent == 0:
        print("OK - no new tweets above threshold to send.")
        if settings.digest_heartbeat:
            try:
                notify.send_message(f"tweetscan: no new items at {generated_at}", settings)
            except Exception as e:  # noqa: BLE001 - heartbeat is best-effort
                log.warning("heartbeat send failed: %s", e)
    else:
        print(f"OK - sent {total_sent} tweet(s) in {batches} batch(es); queue drained.")
    return EXIT_OK


def cmd_status(args: argparse.Namespace) -> int:
    """Show DB location, counts, and last activity. Read-only.

    Useful to confirm the data persists across runs (e.g. that a Docker volume
    is actually mounted - counts and 'last fetch' should grow, not reset).
    """
    from tweetscan import digest, storage

    settings = get_settings()
    db = settings.db_path
    existed = db.exists()

    conn = storage.connect(db)
    storage.init_db(conn)
    s = storage.stats(conn)
    queued = len(digest.select_for_digest(storage.get_unsent_scored(conn), settings))
    conn.close()

    print("tweetscan status")
    print(f"  db             : {db}")
    print(f"  db existed     : {'yes' if existed else 'NO (first run, or volume not mounted)'}")
    print(f"  accounts       : {', '.join(settings.accounts)}")
    print(f"  score provider : {settings.score_provider}")
    print(f"  tweets         : {s['tweets']}")
    print(f"  scored         : {s['verdicts']} (unscored {s['tweets'] - s['verdicts']})")
    print(f"  sent           : {s['sent']}")
    print(f"  digest queued  : {queued}")
    print(f"  last fetch     : {s['last_fetched_at'] or '-'}")
    print(f"  last score     : {s['last_scored_at'] or '-'}")
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="tweetscan", description="tweetscan CLI")
    sub = parser.add_subparsers(dest="command")

    p_health = sub.add_parser("health", help="check env/config wiring (no network)")
    p_health.set_defaults(func=cmd_health)

    p_status = sub.add_parser("status", help="show DB location, counts, last activity (read-only)")
    p_status.set_defaults(func=cmd_status)

    p_check = sub.add_parser("check", help="live Scweet connection check (needs AUTH_TOKEN)")
    p_check.add_argument(
        "--handle",
        default="elonmusk",
        help="public account handle to fetch (default: elonmusk)",
    )
    p_check.set_defaults(func=cmd_check)

    p_tweets = sub.add_parser("tweets", help="fetch + store tweets for accounts (needs AUTH_TOKEN)")
    p_tweets.add_argument(
        "handles",
        nargs="*",
        help="handles to fetch (default: accounts from config)",
    )
    p_tweets.add_argument(
        "--limit",
        type=int,
        default=None,
        help="tweets per account (default: config fetch_limit; clamped to fetch_limit_max)",
    )
    p_tweets.set_defaults(func=cmd_tweets)

    p_score = sub.add_parser("score", help="score stored tweets with the configured LLM")
    p_score.add_argument(
        "--limit",
        type=int,
        default=None,
        help="max tweets to score this run (default: config score_batch_limit)",
    )
    p_score.add_argument(
        "--rescore",
        action="store_true",
        help="re-score tweets that already have a verdict (overwrites them)",
    )
    p_score.set_defaults(func=cmd_score)

    p_scores = sub.add_parser("scores", help="list scored tweets (review/tune), read-only")
    p_scores.add_argument("--min", type=int, default=None, help="only show score >= MIN")
    p_scores.add_argument(
        "--worth-only", action="store_true", help="only show worth_reading=true"
    )
    p_scores.set_defaults(func=cmd_scores)

    p_digest = sub.add_parser("digest", help="send a digest of high-score tweets to Telegram")
    p_digest.add_argument(
        "--min",
        type=int,
        default=None,
        help="force one min score for all accounts (default: per-account thresholds)",
    )
    p_digest.add_argument(
        "--dry-run", action="store_true", help="compose and print, do not send or mark"
    )
    p_digest.set_defaults(func=cmd_digest)

    return parser


def _maybe_alert(settings, message: str) -> None:
    """Best-effort Telegram alert on a failed run. Never raises."""
    if not settings.alert_on_failure:
        return
    if not (settings.telegram_bot_token and settings.telegram_chat_id):
        return  # nothing to alert through
    try:
        from tweetscan import notify

        notify.send_message(f"tweetscan ALERT: {message}", settings)
    except Exception as e:  # noqa: BLE001 - alerting must never crash the run
        log.warning("failure alert could not be sent: %s", e)


def main(argv: list[str] | None = None) -> int:
    # Windows consoles default to cp1252; tweet text is arbitrary Unicode.
    # Force UTF-8 so printing tweets/verdicts never crashes on encoding.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8")
        except (AttributeError, ValueError):
            pass

    parser = build_parser()
    args = parser.parse_args(argv)

    # Surface a bad .env (wrong types, etc.) as a clean config error, not a traceback.
    try:
        settings = get_settings()
    except ValidationError as e:
        print(f"FAIL: configuration error in .env: {e}", file=sys.stderr)
        return EXIT_CONFIG

    setup_logging()
    # No subcommand -> default to health (preserves Phase 0 behavior).
    if not getattr(args, "func", None):
        return cmd_health(args)

    command = getattr(args, "command", None)
    try:
        if command in _LOCKED_COMMANDS:
            # Serialize DB-writing commands so overlapping runs cannot collide.
            from tweetscan.runlock import AlreadyRunning, single_instance

            try:
                with single_instance(settings.data_dir / ".tweetscan.lock"):
                    rc = args.func(args)
            except AlreadyRunning as e:
                print(f"FAIL: {e}", file=sys.stderr)
                return EXIT_LOCKED  # benign skip, not a failure worth alerting
        else:
            rc = args.func(args)
    except Exception as e:  # noqa: BLE001 - last resort: alert + clean exit, no traceback
        log.exception("unhandled error in %s", command)
        print(f"FAIL: unexpected error ({type(e).__name__}): {e}", file=sys.stderr)
        _maybe_alert(settings, f"{command or 'run'} crashed: {type(e).__name__}: {e}")
        return EXIT_ERROR

    # Alert on a failed run - but not on success, a lock-skip, or missing telegram.
    if rc not in (EXIT_OK, EXIT_LOCKED, EXIT_NO_TELEGRAM):
        _maybe_alert(settings, f"{command or 'run'} failed (exit {rc})")
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
