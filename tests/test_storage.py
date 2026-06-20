"""Phase 2 storage tests: schema, insert, dedup, count. All offline."""

from __future__ import annotations

from tweetscan import storage

_REC = {
    "tweet_id": "1",
    "account": "acct",
    "text": "hi",
    "embedded_text": None,
    "timestamp": "2026-06-04",
    "likes": 1,
    "retweets": 0,
    "comments": 0,
    "tweet_url": "https://x.com/acct/status/1",
    "raw": "{}",
    "fetched_at": "2026-06-04T00:00:00+00:00",
}


def test_store_and_dedup(tmp_path) -> None:
    conn = storage.connect(tmp_path / "t.db")
    storage.init_db(conn)

    assert storage.store_tweets(conn, [_REC]) == 1
    # Same tweet_id again -> ignored, zero new.
    assert storage.store_tweets(conn, [_REC]) == 0

    rec2 = {**_REC, "tweet_id": "2"}
    # Mixed batch: only the unseen one counts as new.
    assert storage.store_tweets(conn, [_REC, rec2]) == 1

    assert storage.count_tweets(conn) == 2
    assert storage.count_tweets(conn, "acct") == 2
    assert storage.count_tweets(conn, "nobody") == 0
    conn.close()


def test_store_empty_batch(tmp_path) -> None:
    conn = storage.connect(tmp_path / "t.db")
    storage.init_db(conn)
    assert storage.store_tweets(conn, []) == 0
    conn.close()


def test_connect_creates_parent_dir(tmp_path) -> None:
    nested = tmp_path / "deep" / "dir" / "t.db"
    conn = storage.connect(nested)
    storage.init_db(conn)
    assert nested.parent.is_dir()
    conn.close()


def _verdict(tweet_id: str) -> dict:
    return {
        "tweet_id": tweet_id,
        "score": 5,
        "worth_reading": 1,
        "reason": "r",
        "category": "markets",
        "model": "m",
        "scored_at": "2026-06-04T00:00:00+00:00",
    }


def test_unscored_and_verdicts(tmp_path) -> None:
    conn = storage.connect(tmp_path / "t.db")
    storage.init_db(conn)
    storage.store_tweets(conn, [_REC, {**_REC, "tweet_id": "2"}])

    # Both unscored initially.
    assert len(storage.get_unscored_tweets(conn)) == 2

    assert storage.store_verdict(conn, _verdict("1")) == 1
    # Re-storing same verdict is ignored.
    assert storage.store_verdict(conn, _verdict("1")) == 0

    remaining = storage.get_unscored_tweets(conn)
    assert [r["tweet_id"] for r in remaining] == ["2"]
    assert storage.count_verdicts(conn) == 1

    # limit caps the batch.
    assert len(storage.get_unscored_tweets(conn, limit=0)) == 0
    conn.close()


def test_get_tweets_upsert_and_scored(tmp_path) -> None:
    conn = storage.connect(tmp_path / "t.db")
    storage.init_db(conn)
    storage.store_tweets(conn, [_REC, {**_REC, "tweet_id": "2"}])

    assert len(storage.get_tweets(conn)) == 2

    # upsert overwrites an existing verdict (re-score path).
    storage.store_verdict(conn, _verdict("1"))  # score 5
    storage.upsert_verdict(conn, {**_verdict("1"), "score": 9})
    assert storage.count_verdicts(conn) == 1
    assert storage.get_scored(conn)[0]["score"] == 9

    # filters
    storage.store_verdict(conn, {**_verdict("2"), "score": 3, "worth_reading": 0})
    assert len(storage.get_scored(conn, min_score=5)) == 1
    assert len(storage.get_scored(conn, worth_only=True)) == 1
    conn.close()


def test_digest_candidates_and_mark_sent(tmp_path) -> None:
    conn = storage.connect(tmp_path / "t.db")
    storage.init_db(conn)
    storage.store_tweets(
        conn, [_REC, {**_REC, "tweet_id": "2"}, {**_REC, "tweet_id": "3"}]
    )
    storage.store_verdict(conn, {**_verdict("1"), "score": 8})
    storage.store_verdict(conn, {**_verdict("2"), "score": 7})
    storage.store_verdict(conn, {**_verdict("3"), "score": 4})  # below cutoff

    cands = storage.get_digest_candidates(conn, 7)
    assert {c["tweet_id"] for c in cands} == {"1", "2"}
    assert cands[0]["score"] >= cands[-1]["score"]  # highest first

    assert storage.mark_sent(conn, ["1"], "2026-06-04T00:00:00+00:00") == 1
    assert {c["tweet_id"] for c in storage.get_digest_candidates(conn, 7)} == {"2"}
    # re-marking is idempotent
    assert storage.mark_sent(conn, ["1"], "2026-06-04T00:00:00+00:00") == 0
    # limit caps results
    assert len(storage.get_digest_candidates(conn, 0, limit=1)) == 1
    conn.close()
