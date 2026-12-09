import os
import sqlite3
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import bench
import copy_db
import github


def answer(status, body=None):
    request = httpx.Request("GET", "https://api.github.com/x")
    response = httpx.Response(status, json=body, request=request)
    response.raise_for_status()
    return response


@pytest.fixture
def cached(tmp_path, monkeypatch):
    """github with the cache on top of a fake network; `calls` is what reached it."""
    calls = []
    replies = {"/users/a": (200, {"login": "a"}), "/users/gone": (404, {}), "/users/down": (500, {})}

    def request(method, path, **kwargs):
        calls.append((method, path))
        return answer(*replies[path])

    def tarball(full_name):
        calls.append(("TARBALL", full_name))
        if full_name == "o/gone":
            answer(404)
        return None if full_name == "o/huge" else b"bytes"

    monkeypatch.setattr(github, "request", request)
    monkeypatch.setattr(github, "tarball", tarball)
    bench.cache_github(github, tmp_path)
    return calls


def test_miss_asks_and_writes_hit_does_not(cached, tmp_path):
    assert github.get("/users/a") == {"login": "a"}
    assert github.get("/users/a") == {"login": "a"}
    assert len(cached) == 1 and len(list(tmp_path.iterdir())) == 1
    github.get("/users/a", {"per_page": 1})  # other parameters, other answer
    assert len(cached) == 2


def test_gone_is_cached(cached):
    for _ in range(2):
        with pytest.raises(httpx.HTTPStatusError) as raised:
            github.get("/users/gone")
        assert github.is_gone(raised.value)
    assert len(cached) == 1


def test_a_passing_failure_is_not_cached(cached):
    for _ in range(2):
        with pytest.raises(httpx.HTTPStatusError):
            github.get("/users/down")
    assert len(cached) == 2


def test_tarball_cached_gone_as_well_but_not_a_failed_download(cached):
    assert [github.tarball("o/r"), github.tarball("o/r")] == [b"bytes", b"bytes"]
    assert len(cached) == 1
    # None means too big or just too slow this time: ask again
    assert [github.tarball("o/huge"), github.tarball("o/huge")] == [None, None]
    assert len(cached) == 3
    for _ in range(2):
        with pytest.raises(httpx.HTTPStatusError) as raised:
            github.tarball("o/gone")
        assert github.is_gone(raised.value)
    assert len(cached) == 4


def test_later_labels_file_wins_and_blank_label_is_ignored(tmp_path):
    (tmp_path / "a.csv").write_text("lead_id,login,repo,label\n1,a,o/r,0\n2,b,o/r,1\n")
    (tmp_path / "b.csv").write_text("lead_id,login,repo,label,alive\n1,a,o/r,1,yes\n2,b,o/r,,no\n")
    assert bench.read_labels([tmp_path / "a.csv", tmp_path / "b.csv"]) == {1: ("a", 1), 2: ("b", 1)}


def row(lead_id, label, passed, stratum=None, fit=0.5, error=None):
    return {"lead_id": lead_id, "login": f"u{lead_id}", "label": label, "passed": passed, "stratum": stratum,
            "fit": fit, "product": "drex", "error": error}


def test_weighted_metrics():
    rows = [row(1, 1, True, "queue"), row(2, 0, True, "queue"),
            row(3, 1, False, "skipped"), row(4, 0, False, "skipped"),
            row(5, 1, True), row(6, 1, False, error="boom")]
    scores = bench.metrics(rows)
    assert (scores["all"]["leads"], scores["all"]["selected"], scores["all"]["right"]) == (5, 3, 2)
    assert scores["all"]["precision"] == pytest.approx(2 / 3)
    assert scores["all"]["recall"] == pytest.approx(2 / 3)
    weighted = scores["weighted"]  # only the sample; a skipped lead stands for 700 / 2 leads
    assert weighted["leads"] == 4
    assert weighted["precision"] == pytest.approx(0.5)
    assert weighted["recall"] == pytest.approx(1 / 351)
    assert bench.metrics([row(1, 1, True)])["weighted"] is None


def test_average_precision():
    assert bench.average_precision([(0.9, 1, 1), (0.8, 0, 1), (0.7, 1, 1)]) == pytest.approx((1 + 2 / 3) / 2)
    assert bench.average_precision([(0.5, 1, 1), (0.5, 0, 1)]) == pytest.approx(0.5)  # a tie has no order
    assert bench.average_precision([(0.9, 0, 1), (0.1, 1, 3)]) == pytest.approx(0.75)
    assert bench.average_precision([(0.9, 0, 1)]) == 0


def test_no_product_ranks_last():
    assert bench.rank({"fit": 0.9, "product": "none"}) == 0
    assert bench.rank({"fit": None, "product": None}) == 0
    assert bench.rank({"fit": 0.2, "product": "docs"}) == 0.2


BASE = [row(1, 1, True, "queue"), row(2, 0, True, "queue"), row(3, 1, False, "skipped"), row(4, 0, False, "skipped")]


def test_changes_say_who_got_better_and_worse():
    new = [row(1, 1, False, "queue"), row(2, 0, False, "queue"), row(3, 1, True, "skipped"),
           row(4, 0, False, "skipped", error="boom"), row(9, 1, True)]
    fixed, broken = bench.changes(BASE, new)
    assert [r["lead_id"] for r in fixed] == [2, 3]
    assert [r["lead_id"] for r in broken] == [1]
    assert [r["lead_id"] for r in bench.differing(BASE, new)] == [1, 2, 3]


def test_accept_when_recall_up_precision_kept_and_gain_beats_noise():
    new = [row(1, 1, True, "queue"), row(2, 0, False, "queue"), row(3, 1, True, "skipped"),
           row(4, 0, False, "skipped")]
    assert bench.verdict(BASE, new, noise=1)[0]
    accepted, checks = bench.verdict(BASE, new, noise=2)  # 2 fixed - 0 broken < 4
    assert not accepted and [ok for ok, _ in checks] == [True, True, False]


def test_reject_when_precision_drops():
    worse = [row(1, 1, True, "queue"), row(2, 0, True, "queue"), row(3, 1, False, "skipped"),
             row(4, 0, True, "skipped")]
    accepted, checks = bench.verdict(BASE, worse, noise=0)
    assert not accepted and [ok for ok, _ in checks] == [False, False, False]


def queued(good_passed, bad_passed):
    return ([row(i, 1, i <= good_passed, "queue") for i in range(1, 12)]
            + [row(100 + i, 0, i <= bad_passed, "queue") for i in range(1, 16)])


def test_precision_may_drop_three_points_and_no_more():
    base = queued(10, 10)  # 50%
    assert bench.verdict(base, queued(11, 12), noise=0)[1][1][0]      # 47.8%
    assert not bench.verdict(base, queued(11, 13), noise=0)[1][1][0]  # 45.8%


def test_reject_a_variant_that_fails_on_leads_the_baseline_judged():
    new = [row(1, 1, True, "queue", error="KeyError"), row(2, 0, False, "queue"), row(3, 1, True, "skipped"),
           row(4, 0, False, "skipped")]
    accepted, checks = bench.verdict(BASE, new, noise=0)
    assert not accepted and "failed" in checks[-1][1]


def test_a_run_only_sees_a_copy_of_the_database(tmp_path, monkeypatch):
    import db
    import run

    base = tmp_path / "base.db"
    conn = db.connect(f"file:{base}")
    conn.execute("INSERT INTO repos (full_name, stars) VALUES ('o/r', 1)")
    conn.execute("INSERT INTO people (login) VALUES ('a')")
    conn.execute("INSERT INTO leads (id, token, login, repo) VALUES (1, 't', 'a', 'o/r')")
    for ref, strength in (("weak", "W"), ("strong", "S")):
        conn.execute("INSERT INTO signals (repo, login, product, strength, kind, ref) VALUES"
                     " ('o/r', 'a', 'drex', ?, 'issue', ?)", (strength, ref))
    conn.commit()
    conn.close()
    before = base.read_bytes()
    seen = {}

    def judge(cfg, login, person, repo, signals, requested, now):
        seen.update(url=os.environ["DATABASE_URL"], token=os.environ.get("DATABASE_AUTH_TOKEN"),
                    first=signals[0]["ref"])
        writer = db.connect()  # what a careless variant would do
        writer.execute("DELETE FROM leads")
        writer.commit()
        return {"skip_reason": "inactive"}, None, False

    monkeypatch.setenv("DATABASE_URL", "libsql://production")
    monkeypatch.setenv("DATABASE_AUTH_TOKEN", "secret")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(github, "request", github.request)  # evaluate() wraps them, put them back afterwards
    monkeypatch.setattr(github, "tarball", github.tarball)
    monkeypatch.setattr(run, "judge", judge)
    rows, missing, _ = bench.evaluate(bench.ROOT, {1: ("a", 1), 7: ("nobody", 0)}, {1: "queue"}, base,
                                      tmp_path / "cache")
    assert seen["url"].startswith("file:") and seen["url"] != f"file:{base}"
    assert seen["token"] is None and seen["first"] == "strong"
    assert base.read_bytes() == before
    assert [(r["lead_id"], r["skip_reason"], r["error"]) for r in rows] == [(1, "inactive", None)]
    assert missing == [{"lead_id": 7, "login": "nobody"}]


def test_copy_takes_every_row_and_drops_the_seeded_ones(tmp_path):
    schema = (bench.ROOT / "db/schema.sql").read_text()
    source = sqlite3.connect(":memory:")
    source.executescript(schema)
    source.execute("UPDATE settings SET value='live' WHERE key='mode'")
    source.execute("DELETE FROM templates WHERE id=2")
    source.execute("INSERT INTO people (login, name) VALUES ('a', 'A')")
    counts = copy_db.copy(source, tmp_path / "base.db", schema)
    target = sqlite3.connect(tmp_path / "base.db")
    assert target.execute("SELECT value FROM settings").fetchall() == [("live",)]
    assert target.execute("SELECT id FROM templates").fetchall() == [(1,)]
    assert counts["people"] == 1
