import base64
import json
import os
import sqlite3
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "pipeline"))
import bench
import copy_db
import drex
import github
import llm
import rules
import run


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


BETTER = [row(1, 1, True, "queue"), row(2, 0, False, "queue"), row(3, 1, True, "skipped"),
          row(4, 0, False, "skipped")]


def passed(checks):
    """[branch (a), branch (b), beats noise, three leads at least]"""
    return [ok for ok, _ in checks]


def test_accept_when_recall_up_precision_kept_and_gain_beats_noise():
    base, new = BASE + [row(5, 0, True)], BETTER + [row(5, 0, False)]  # 3 fixed
    assert bench.verdict(base, new, noise=1)[0] == "a"
    branch, checks = bench.verdict(base, new, noise=2)  # 3 fixed - 0 broken < 4
    assert branch is None and passed(checks)[2:] == [False, True]


def test_reject_a_gain_of_less_than_three_leads_even_without_noise():
    branch, checks = bench.verdict(BASE, BETTER, noise=0)  # 2 fixed
    assert branch is None and passed(checks) == [True, True, True, False]


def test_reject_when_precision_drops():
    worse = [row(1, 1, True, "queue"), row(2, 0, True, "queue"), row(3, 1, False, "skipped"),
             row(4, 0, True, "skipped")]
    branch, checks = bench.verdict(BASE, worse, noise=0)
    assert branch is None and passed(checks) == [False, False, False, False]


def queued(good_passed, bad_passed, good=11, bad=15):
    return ([row(i, 1, i <= good_passed, "queue") for i in range(1, good + 1)]
            + [row(100 + i, 0, i <= bad_passed, "queue") for i in range(1, bad + 1)])


def sixty(good_passed, bad_passed):
    return queued(good_passed, bad_passed, good=60, bad=60)


def test_a_recall_gain_may_cost_three_points_of_precision_and_no_more():
    base = sixty(46, 46)  # 50%
    assert bench.verdict(base, sixty(47, 53), noise=0)[1][0][0]      # exactly 47%
    assert not bench.verdict(base, sixty(47, 54), noise=0)[1][0][0]  # 46.5%


def test_accept_by_precision_alone_from_exactly_three_points():
    base = sixty(47, 53)  # 47%
    assert bench.verdict(base, sixty(47, 47), noise=0)[0] == "b"     # exactly 50%, same recall, 6 fixed
    branch, checks = bench.verdict(base, sixty(47, 48), noise=0)     # 49.5%
    assert branch is None and passed(checks) == [False, False, True, True]


def test_precision_alone_does_not_pay_for_a_lost_good_lead():
    branch, checks = bench.verdict(sixty(47, 53), sixty(46, 30), noise=0)
    assert branch is None and passed(checks) == [False, False, True, True]


def test_the_precision_branch_must_beat_the_noise_too():
    branch, checks = bench.verdict(sixty(47, 53), sixty(47, 47), noise=4)  # 6 fixed < 8
    assert branch is None and passed(checks) == [False, True, False, True]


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
                    first=signals[0]["ref"], now=now.isoformat())
        writer = db.connect()  # what a careless variant would do
        writer.execute("DELETE FROM leads")
        writer.commit()
        return {"skip_reason": "inactive"}, None, False

    monkeypatch.setenv("DATABASE_URL", "libsql://production")
    monkeypatch.setenv("DATABASE_AUTH_TOKEN", "secret")
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(github, "request", github.request)  # evaluate() wraps them, put them back afterwards
    monkeypatch.setattr(github, "tarball", github.tarball)
    monkeypatch.setattr(llm, "post", llm.post)
    monkeypatch.setattr(run, "judge", judge)
    rows, missing, _ = bench.evaluate(bench.ROOT, {1: ("a", 1), 7: ("nobody", 0)}, {1: "queue"},
                                      {1: "2026-12-08", 7: "2026-12-08"}, base, tmp_path)
    assert seen["url"].startswith("file:") and seen["url"] != f"file:{base}"
    assert seen["token"] is None and seen["first"] == "strong"
    assert seen["now"] == "2026-12-08T23:59:59+00:00"  # the labeling day of this lead, not today
    assert base.read_bytes() == before
    assert [(r["lead_id"], r["skip_reason"], r["error"]) for r in rows] == [(1, "inactive", None)]
    assert missing == [{"lead_id": 7, "login": "nobody"}]


def test_a_run_pins_each_lead_finds_its_email_again_and_follows_it_to_the_queue(tmp_path, monkeypatch):
    import db

    base = tmp_path / "base.db"
    conn = db.connect(f"file:{base}")
    conn.execute("INSERT INTO repos (full_name, stars) VALUES ('o/r', 1)")
    for number, login in enumerate("abc", 1):
        conn.execute("INSERT INTO leads (id, token, login, repo) VALUES (?, ?, ?, 'o/r')", (number, login, login))
        conn.execute("INSERT INTO signals (repo, login, product, strength, kind, ref) VALUES"
                     " ('o/r', ?, 'drex', 'S', 'issue', ?)", (login, f"#{number}"))
    # "a" got email and company from a commit, "c" had both in the profile
    conn.execute("INSERT INTO people (login, email, email_source, company) VALUES ('a', 'a@corp.io', 'commit', 'corp.io')")
    conn.execute("INSERT INTO people (login) VALUES ('b')")
    conn.execute("INSERT INTO people (login, email, email_source) VALUES ('c', 'c@corp.io', 'profile')")
    conn.commit()
    conn.close()
    asked, seen = [], {}

    def request(method, path, **kwargs):
        asked.append((path, kwargs.get("params")))
        return answer(200, [])

    def broken_tarball(full_name):
        raise RuntimeError("connection reset")

    def judge(cfg, login, person, repo, signals, requested, now):
        seen[login] = (person["email"], person["company"])
        if login == "b":  # a tool with plug-in engines: not selected, production still writes to it
            return answers(uses=0.05, engines=0.9), 0.04, False
        if login == "c":
            try:
                github.tarball("o/r")  # what usage_sources does: swallow and carry on
            except Exception:
                pass
        return answers(), 0.7, True

    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.setattr(github, "request", request)
    monkeypatch.setattr(github, "tarball", broken_tarball)
    monkeypatch.setattr(llm, "post", llm.post)
    monkeypatch.setattr(run, "judge", judge)
    monkeypatch.setattr(run, "extract_evidence", lambda *a, **k: ["a line"])
    rows, _, _ = bench.evaluate(bench.ROOT, {1: ("a", 1), 2: ("b", 1), 3: ("c", 1)}, {},
                                {1: "2026-12-08", 2: "2026-12-09", 3: "2026-12-09"}, base, tmp_path)
    a, b, c = rows
    assert seen["a"] == (None, None) and seen["c"] == ("c@corp.io", None)
    assert (a["passed"], a["queued"], a["lost_at"], a["integration"]) == (True, False, "no_email", False)
    assert ("/repos/o/r/commits", {"author": "a", "per_page": 20, "until": "2026-12-08T23:59:59Z"}) in asked
    assert (b["passed"], b["queued"], b["integration"]) == (False, False, True)
    assert "connection reset" in c["error"] and not a["error"]
    assert (tmp_path / "models").is_dir()  # the model cache is on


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


# --- model cache ---

@pytest.fixture
def models(tmp_path, monkeypatch):
    """llm.post with the cache on top of a fake network; returns (what reached it, switch to fresh)."""
    calls = []

    def post(url, key, body):
        calls.append(body)
        if "systemone" in url:
            return {"answers": {"n": len(calls)}, "usage": {"input_tokens": 1_000_000}}
        prompt = body["messages"][0]["content"]
        content = {"mute": "", "refuse": "I cannot help with that.", "cut": '{"n": 0}'}.get(
            prompt, f'{{"n": {len(calls)}}}')
        return {"choices": [{"message": {"content": content}, "finish_reason": "length" if prompt == "cut" else "stop"}],
                "usage": {"cost": 0.5}}

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-secret")
    monkeypatch.setitem(llm.meter, "cost", 0.0)

    def install(fresh=False):
        monkeypatch.setattr(llm, "post", post)
        bench.cache_models(llm, tmp_path, fresh)

    install()
    return calls, install


def test_model_hit_does_not_ask_and_costs_nothing(models, tmp_path):
    calls, _ = models
    assert [llm.chat("m", "p"), llm.chat("m", "p")] == ['{"n": 1}', '{"n": 1}']
    assert len(calls) == 1 and llm.meter["cost"] == 0.5
    assert llm.chat("m", "another prompt") == '{"n": 2}'  # changed input, a real request
    for _ in range(2):  # Drex goes through the same door and is billed by its tokens
        assert drex.system_one("nace-secret", "state", {})["answers"] == {"n": 3}
    assert len(calls) == 3 and llm.meter["cost"] == pytest.approx(1.04)
    assert not any("secret" in f.read_text() for f in tmp_path.iterdir())


@pytest.mark.parametrize("prompt", ["mute", "refuse", "cut"])
def test_an_unusable_model_answer_is_not_cached(models, prompt):
    calls, _ = models
    llm.chat("m", prompt)
    llm.chat("m", prompt)
    assert len(calls) == 2


def test_fresh_models_ask_again_and_leave_the_stored_answer(models):
    calls, install = models
    llm.chat("m", "p")
    install(fresh=True)
    assert [llm.chat("m", "p"), llm.chat("m", "p")] == ['{"n": 2}', '{"n": 3}']
    assert llm.meter["cost"] == 1.5
    install()
    assert llm.chat("m", "p") == '{"n": 1}' and len(calls) == 3


# --- GitHub as of the labeling day ---

SHA, LAST = "a" * 40, "b" * 40
UNTIL = "2026-12-08T23:59:59Z"


@pytest.fixture
def pinned(monkeypatch):
    """github pinned to a lead with one signal link; `calls` is what the layer below was asked for."""
    calls = []

    def request(method, path, **kwargs):
        calls.append((path, kwargs.get("params")))
        if path == "/repos/o/empty/commits":
            return answer(200, [])
        return answer(200, [{"sha": LAST}] if path.endswith("/commits") else {})

    monkeypatch.setattr(github, "request", request)
    monkeypatch.setattr(github, "tarball", lambda name: calls.append(("TARBALL", name)))
    signals = [{"url": f"https://github.com/O/R/blob/{SHA}/src/my%20file.py#L3", "updated_at": "2026-12-01"},
               {"url": "https://github.com/o/other/blob/main/x.py", "updated_at": "2026-12-01"}]
    lead = {"until": UNTIL, "shas": bench.signal_shas(signals), "unpinned": []}
    bench.pin_github(github, lead)
    return calls, lead


def test_repository_content_is_read_at_the_commit_of_the_signal(pinned):
    calls, lead = pinned
    github.get("/repos/o/r/readme")
    github.get("/repos/o/r/contents/src/my%20file.py")
    github.get("/repos/o/r/git/trees/HEAD", {"recursive": 1})
    github.tarball("o/r")
    assert calls == [("/repos/o/r/readme", {"ref": SHA}), ("/repos/o/r/contents/src/my%20file.py", {"ref": SHA}),
                     (f"/repos/o/r/git/trees/{SHA}", {"recursive": 1}), ("TARBALL", f"o/r/tarball/{SHA}#")]
    assert lead["unpinned"] == []


def test_each_file_gets_the_commit_of_its_own_signal():
    shas = bench.signal_shas([{"url": f"https://github.com/o/r/blob/{SHA}/a.py", "updated_at": "2026-12-01"},
                              {"url": f"https://github.com/o/r/blob/{LAST}/b.py", "updated_at": "2026-12-02"}])
    assert (shas["o/r", "a.py"], shas["o/r", "b.py"], shas["o/r", None]) == (SHA, LAST, LAST)


def test_without_a_signal_link_the_last_commit_of_that_day_is_used(pinned):
    calls, lead = pinned
    github.get("/repos/o/other/readme")
    assert calls == [("/repos/o/other/commits", {"until": UNTIL, "per_page": 1}),
                     ("/repos/o/other/readme", {"ref": LAST})]
    assert lead["unpinned"] == []


def test_commit_lists_end_on_that_day_and_one_commit_stays_as_it_is(pinned):
    calls, lead = pinned
    github.get("/repos/o/r/commits", {"author": "a", "per_page": 20})
    github.get("/repos/o/r/commits", {"until": "2026-01-01T00:00:00Z"})
    github.get(f"/repos/o/r/commits/{LAST}")
    assert calls == [("/repos/o/r/commits", {"author": "a", "per_page": 20, "until": UNTIL}),
                     ("/repos/o/r/commits", {"until": "2026-01-01T00:00:00Z"}),
                     (f"/repos/o/r/commits/{LAST}", None)]
    assert lead["unpinned"] == []


def test_what_cannot_be_pinned_is_asked_as_is_and_marked(pinned):
    calls, lead = pinned
    paths = ["/users/a", "/users/a/orgs", "/repos/o/r", "/repos/o/r/contributors", "/repos/o/r/issues/1",
             "/repos/o/r/pulls/1/commits", "/search/code"]
    for path in paths:
        github.get(path)
    github.get("/repos/o/empty/readme")  # no commit that old
    github.tarball("o/empty")
    assert lead["unpinned"] == paths + ["/repos/o/empty/readme", "/repos/o/empty/tarball"]
    assert ("TARBALL", "o/empty") in calls


def test_the_pinned_tarball_name_reaches_the_right_url(monkeypatch):
    asked = []

    def handler(request):
        asked.append(request.url.raw_path)
        return httpx.Response(200, content=b"bytes")

    client = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(github, "client", lambda: client)
    monkeypatch.setattr(github, "tarball", github.tarball.__wrapped__)
    bench.pin_github(github, {"until": UNTIL, "shas": {("o/r", None): SHA}, "unpinned": []})
    assert github.tarball("o/r") == b"bytes"
    assert asked == [f"/repos/o/r/tarball/{SHA}".encode()]


# --- the path to the queue ---

LINE = 'model = pick_label(["spam", "ham"])'


def answers(uses=0.9, engines=None):
    found = {"product": {"choice": "drex", "probabilities": {"drex": 0.9}},
             "worth_contacting": {"noul": 0.9}, "uses_not_provides": {"noul": uses}}
    return {"answers": found | ({"accepts_engines": {"noul": engines}} if engines is not None else {})}


@pytest.fixture
def queue(tmp_path, monkeypatch):
    """A lead that passed judge, with GitHub and the model answering from a record."""
    import db

    monkeypatch.setenv("OPENROUTER_API_KEY", "k")
    recorded = {"commits": [], "quote": LINE}

    def get(path, params=None, accept=None):
        if path.endswith("/commits"):
            return recorded["commits"]
        return {"path": "app.py", "html_url": f"https://github.com/o/r/blob/{SHA}/app.py",
                "content": base64.b64encode(LINE.encode()).decode()}

    def post(url, key, body):
        found = [{"source": "s1", "quote": recorded["quote"]}] if recorded["quote"] else []
        return {"choices": [{"message": {"content": json.dumps({"evidence": found})}}]}

    monkeypatch.setattr(github, "get", get)
    monkeypatch.setattr(github, "tarball", lambda name: None)
    monkeypatch.setattr(llm, "post", post)
    conn = db.connect(f"file:{tmp_path / 'q.db'}")
    signal = {"repo": "o/r", "login": "a", "kind": "code", "ref": "app.py", "snippet": LINE, "product": "drex",
              "strength": "S", "url": f"https://github.com/o/r/blob/{SHA}/app.py", "updated_at": "2026-12-01"}
    person = {"login": "a", "email": None, "company": None}
    def walk(result=answers()):
        return bench.lost_at(run, rules, conn, rules.load_config(), dict(person),
                             {"full_name": "o/r", "stars": 10}, signal, [signal], result)

    return recorded, person, walk


def test_a_lead_without_an_email_is_lost_there(queue):
    recorded, person, walk = queue
    assert walk() == "no_email"
    recorded["commits"] = [{"author": {"login": "a"}, "commit": {"author": {"email": "a@example.org"}}}]
    assert walk() is None  # found in their commits, and there is a line to quote
    person["email"] = "a@example.org"
    recorded["commits"] = []
    assert walk() is None


def test_a_lead_without_a_line_to_quote_is_lost_at_evidence(queue):
    recorded, person, walk = queue
    person["email"], recorded["quote"] = "a@example.org", None
    assert walk() == "no_evidence"
    recorded["quote"] = "a line the model made up"
    assert walk() == "no_evidence"


def test_a_vendor_employee_is_lost_after_the_email(queue):
    recorded, person, walk = queue
    person |= {"email": "a@example.org", "company": rules.load_config()["seed_repos"][0].split("/")[0]}
    assert walk() == "vendor_staff"


def test_an_integrator_needs_a_line_but_no_email(queue):
    recorded, person, walk = queue
    integrator = answers(uses=0.05, engines=0.9)
    assert walk(integrator) is None
    recorded["quote"] = None
    assert walk(integrator) == "no_evidence"


def test_queue_metrics_and_losses_of_good_leads():
    rows = [row(1, 1, True, "queue") | {"queued": True, "lost_at": None},
            row(2, 1, True, "queue") | {"queued": False, "lost_at": "no_email"},
            row(3, 0, True, "queue") | {"queued": False, "lost_at": "no_evidence"},
            row(4, 1, False, "skipped") | {"queued": False, "lost_at": None}]
    assert bench.metrics(rows)["all"]["right"] == 2
    assert bench.metrics(bench.as_queue(rows))["all"]["right"] == 1
    assert bench.losses(rows) == {"good": 3, "selected": 2, "queued": 1, "lost": {"no_email": 1}}


# --- the labeling day ---

def test_each_lead_gets_the_day_of_its_sample(tmp_path):
    (tmp_path / "leads.json").write_text('[{"lead_id": 1}]')
    (tmp_path / "leads3.json").write_text('[{"lead_id": 2}]')
    (tmp_path / "new.json").write_text('[{"lead_id": 3}, {"lead_id": 1}]')
    labels = [tmp_path / "labels.csv"]
    assert bench.read_as_of(labels, []) == {1: "2026-12-08", 2: "2026-12-09"}
    assert bench.read_as_of(labels, [f"{tmp_path / 'new.json'}=2026-12-12"]) == {
        1: "2026-12-12", 2: "2026-12-09", 3: "2026-12-12"}
    for bad in (f"{tmp_path / 'nothing.json'}=2026-12-12", f"{tmp_path / 'new.json'}=soon", "new.json"):
        with pytest.raises(SystemExit):
            bench.read_as_of(labels, [bad])
