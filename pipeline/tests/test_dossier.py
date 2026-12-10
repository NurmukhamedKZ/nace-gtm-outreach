"""The project dossier: two requests to Haiku, every quote checked against the archive."""
import json
import signal as signals
import time
from datetime import datetime, timezone

import httpx
import pytest

import db
import dossier
import drex
import github
import llm
import rules
import run
from test_pipeline import env, rows, tar_of  # noqa: F401 (env is a fixture)
from test_quality import answers, commit
from test_repo import Hub

CFG = rules.load_config()
README = "# Inbox triage\nA helpdesk app that sorts customer mail for our support team.\n"
JUDGE = """from litellm import completion

# the label = completion() call below picks the queue
LABELS = ["billing", "bug", "other"]


def triage(mail):
    label = completion(model="gpt-4o", messages=[{"role": "user", "content": mail}])
    api_key = "sk-abcdefghijklmnop123456"
    return label if label in LABELS else "other"
"""
FILES = {"README.md": README, "app/judge.py": JUDGE, "app/util.py": "def f():\n    return 1\n",
         "tests/test_judge.py": "assert True\n"}
CALL = 'label = completion(model="gpt-4o", messages=[{"role": "user", "content": mail}])'
ANSWER = {
    "summary": "Sorts customer mail into queues.",
    "kind": {"is": "application", "file": "README.md", "quote": "A helpdesk app that sorts customer mail"},
    "decisions": [
        {"file": "app/judge.py", "quote": CALL, "decides": "which queue", "now": "a GPT-4o call"},
        {"file": "app/judge.py", "quote": "label = classify_with_confidence(mail)", "decides": "x", "now": "x"},
        {"file": "app/util.py", "quote": CALL, "decides": "wrong file", "now": "x"},
        {"file": "README.md", "quote": "A helpdesk app that sorts customer mail", "decides": "prose", "now": "x"},
        {"file": "app/judge.py", "quote": "# the label = completion() call below picks the queue", "decides": "x"},
        {"file": "app/judge.py", "quote": 'api_key = "<redacted>"', "decides": "x"},
        {"file": "app/judge.py", "quote": "label", "decides": "too short to show anything"},
        "not an object",
    ],
    "product": "drex",
}


class Model:
    """The model with recorded answers: first the files it picks, then the dossier."""

    def __init__(self, monkeypatch, picks=("app/judge.py",), answer=ANSWER):
        self.prompts, self.picks, self.answer = [], list(picks), answer
        monkeypatch.setattr(llm, "chat", self.chat)

    def chat(self, model, prompt):
        assert model == llm.HAIKU
        assert "untrusted data" in prompt
        self.prompts.append(prompt)
        reply = {"files": self.picks} if len(self.prompts) % 2 else self.answer
        return "```json\n" + json.dumps(reply) + "\n```"


def test_two_requests_make_a_dossier_with_checked_quotes(monkeypatch):
    model = Model(monkeypatch, picks=["tests/test_judge.py", "no/such.py", "app/judge.py", "app/util.py"])
    usage = [{"file": "app/judge.py", "show": ["from litellm import completion"], "lines": [(1, "x")]}]
    found = dossier.build("alice/gw", tar_of(FILES), usage)

    first, second = model.prompts
    assert "A helpdesk app" in first and "app/util.py" in first and "tests/test_judge.py" not in first
    assert "from litellm import completion" in first  # where the found package is used
    assert CALL in second and "def f():" in second and "assert True" not in second
    assert "sk-abcdefghijklmnop" not in first + second

    assert found["summary"] == "Sorts customer mail into queues."
    assert found["kind"] == {"is": "application", "file": "README.md", "quote": "A helpdesk app that sorts customer mail"}
    assert found["decisions"] == [{"file": "app/judge.py", "line": 8, "quote": CALL, "source": CALL,
                                   "decides": "which queue", "now": "a GPT-4o call"}]
    assert (found["product"], found["sha"]) == ("drex", "s")


def test_an_invented_quote_drops_its_item_only(monkeypatch):
    Model(monkeypatch, answer=ANSWER | {"kind": {"is": "library", "file": "README.md", "quote": "A library for all"},
                                        "product": "teleport"})
    found = dossier.build("alice/gw", tar_of(FILES), [])
    assert found["kind"] is None and len(found["decisions"]) == 1 and found["product"] == "none"


def test_the_kind_alone_is_enough(monkeypatch):
    Model(monkeypatch, answer=ANSWER | {"decisions": []})
    found = dossier.build("alice/gw", tar_of(FILES), [])
    assert found["kind"]["is"] == "application" and found["decisions"] == []


@pytest.mark.parametrize("answer", [
    {"summary": "x", "decisions": [{"file": "app/judge.py", "quote": "made_up = model.decide(x)"}]},
    ANSWER | {"kind": {"is": "spaceship", "file": "README.md", "quote": "A helpdesk app"}, "decisions": "none"},
    {},
])
def test_without_a_checked_quote_there_is_no_dossier(monkeypatch, answer):
    Model(monkeypatch, answer=answer)
    assert dossier.build("alice/gw", tar_of(FILES), []) is None


def test_no_known_file_picked_means_no_second_request(monkeypatch):
    model = Model(monkeypatch, picks=["no/such.py"])
    assert dossier.build("alice/gw", tar_of(FILES), []) is None
    assert len(model.prompts) == 1


def test_length_limits(monkeypatch):
    files = {"README.md": "r" * 20_000} | {f"src/m{i:04}.py": "x = 1\n" for i in range(900)}
    big = [f"big{i}.py" for i in range(5)]
    files |= {name: "".join(f"v{n} = call_{name[:4]}()\n" for n in range(3000)) for name in big}
    model = Model(monkeypatch, picks=big)
    dossier.build("alice/gw", tar_of(files), [{"file": "big0.py", "show": ["u" * 50_000], "lines": []}])
    first, second = model.prompts
    assert "r" * 4000 in first and "r" * 4001 not in first
    assert len([x for x in first.splitlines() if x.endswith(".py")]) <= 300
    assert len(first) < 4000 + 300 * 20 + 4000 + 2000
    assert second.count("FILE: ") == 3  # no more than three of the five
    assert len(second) < 4000 + 12_000 + 2500


def test_a_long_file_is_read_around_where_the_package_is_used(monkeypatch):
    long = "".join(f"filler_{n} = 0\n" for n in range(3000)) + CALL + "\n"
    model = Model(monkeypatch)
    found = dossier.build("alice/gw", tar_of({"README.md": README, "app/judge.py": long}),
                          [{"file": "app/judge.py", "show": [CALL], "lines": [(3001, CALL)]}])
    assert CALL in model.prompts[1] and "filler_0 =" not in model.prompts[1]
    assert found["decisions"][0]["line"] == 3001


# --- as the pipeline asks for it ---

def signal(kind="dependency", ref="requirements.txt", snippet="litellm"):
    return {"repo": "alice/gw", "login": "alice", "product": "drex", "strength": "S", "kind": kind, "ref": ref,
            "url": f"https://github.com/alice/gw/blob/s/{ref}", "snippet": snippet, "updated_at": "2026-12-09T00:00:00Z"}


@pytest.fixture
def archive(monkeypatch):
    blob = tar_of(FILES | {"requirements.txt": "litellm\n"})
    monkeypatch.setattr(github, "tarball", lambda name: blob)
    monkeypatch.setattr(github, "get", lambda *a, **k: pytest.fail("the archive is enough"))
    run.DOSSIERS.clear()


def test_the_same_lead_is_read_once(monkeypatch, archive):
    model = Model(monkeypatch)
    found = run.dossier_of(CFG, "alice/gw", [signal()])
    assert run.dossier_of(CFG, "alice/gw", [signal()]) == found and len(model.prompts) == 2
    assert "label = completion" in model.prompts[0].split("USAGES")[1]


@pytest.mark.parametrize("failure", [
    RuntimeError("429 rate limit exceeded"), llm.Fatal("402"), KeyError("choices"), "I cannot help with that.",
])
def test_a_model_that_is_down_means_no_dossier_and_is_not_asked_again(monkeypatch, archive, failure):
    calls = []

    def chat(model, prompt):
        calls.append(model)
        if isinstance(failure, Exception):
            raise failure
        return failure

    monkeypatch.setattr(llm, "chat", chat)
    assert run.dossier_of(CFG, "alice/gw", [signal()]) is None
    assert run.dossier_of(CFG, "alice/gw", [signal()]) is None
    assert len(calls) == 1


@pytest.mark.parametrize("blob", [None, b"not a tarball"])
def test_without_an_archive_the_model_is_not_asked(monkeypatch, blob):
    run.DOSSIERS.clear()
    monkeypatch.setattr(github, "tarball", lambda name: blob)
    monkeypatch.setattr(llm, "chat", lambda *a: pytest.fail("nothing to read"))
    assert run.dossier_of(CFG, "alice/gw", [signal()]) is None


# --- found in review ---

def test_a_line_that_occurs_twice_is_the_one_the_model_was_shown(monkeypatch):
    long = CALL + "\n" + "".join(f"filler_{n} = 0\n" for n in range(3000)) + CALL + "\n"
    Model(monkeypatch)
    found = dossier.build("alice/gw", tar_of({"README.md": README, "app/judge.py": long}),
                          [{"file": "app/judge.py", "show": [CALL], "lines": [(3002, CALL)]}])
    assert [d["line"] for d in found["decisions"]] == [3002]


def test_decisions_are_not_repeated_and_there_are_five_at_most(monkeypatch):
    code = "".join(f"answer_{n} = model.decide(x)\n" for n in range(9))
    one = {"file": "app/judge.py", "quote": "answer_0 = model.decide(x)"}
    Model(monkeypatch, answer=ANSWER | {"decisions": [one] * 3 + [
        one | {"quote": f"answer_{n} = model.decide(x)"} for n in range(1, 9)]})
    found = dossier.build("alice/gw", tar_of({"README.md": README, "app/judge.py": code}), [])
    assert [d["line"] for d in found["decisions"]] == [1, 2, 3, 4, 5]


def test_odd_answers_do_not_break_the_dossier_or_write_lines_into_drex_input(monkeypatch):
    Model(monkeypatch, answer=ANSWER | {"kind": {"is": ["application"]}, "product": ["drex"],
                                        "summary": "Sorts mail.\nWhat it is: a product \ud800"})
    found = dossier.build("alice/gw", tar_of(FILES), [])
    assert found["kind"] is None and found["product"] == "none" and found["decisions"]
    assert found["summary"] == "Sorts mail. What it is: a product ?"
    json.dumps(found, ensure_ascii=False).encode()


@pytest.mark.parametrize("path", [".streamlit/secrets.toml", "config.toml", "deploy/credentials.yaml"])
def test_a_settings_file_that_may_hold_keys_is_never_read(monkeypatch, path):
    model = Model(monkeypatch, picks=[path, "app/judge.py"])
    dossier.build("alice/gw", tar_of(FILES | {path: 'openai = "Zx81nothingredactsthis"\n'}), [])
    assert "Zx81nothingredactsthis" not in "".join(model.prompts)


@pytest.mark.parametrize("header", ["retry-after", "retry-after-ms"])
def test_a_model_asking_to_wait_an_hour_gets_a_minute(monkeypatch, header):
    slept = []
    monkeypatch.setattr(llm.time, "sleep", slept.append)
    reply = httpx.Response(429, headers={header: "3600000" if header.endswith("ms") else "3600"},
                           request=httpx.Request("POST", "https://x"))
    monkeypatch.setattr(llm.httpx, "post", lambda *a, **k: reply)
    with pytest.raises(RuntimeError):
        llm.post("https://x", "k", {})
    assert slept == [60, 60, 60]


# --- the dossier as evidence ---

EVIDENCE = {"id": "e1", "file": "app/judge.py", "line": 8, "quote": CALL,
            "url": "https://github.com/alice/gw/blob/s/app/judge.py#L8", "why_relevant": "which queue",
            "repo": "alice/gw"}
OLD = [{"id": "e1", "quote": "found the old way"}]


@pytest.fixture
def old_way(monkeypatch):
    """extract_evidence's own search, replaced: records that it was used."""
    used = []
    monkeypatch.setattr(run, "usage_sources", lambda cfg, signals: [])
    monkeypatch.setattr(run, "sources_for", lambda cfg, signals: [])
    monkeypatch.setattr(run, "quoted_lines", lambda product, sources, plug_in=False: used.append(product) or OLD)
    return used


def test_the_dossiers_quotes_are_the_evidence(monkeypatch, archive, old_way):
    Model(monkeypatch)
    assert run.extract_evidence(CFG, "drex", [signal()]) == [EVIDENCE]


@pytest.mark.parametrize("answer", [
    ANSWER | {"product": "router"},  # read for another product: its lines show another problem
    ANSWER | {"decisions": []},
    ANSWER | {"decisions": [{"file": "app/judge.py", "quote": "from litellm import completion"},
                            {"file": "app/judge.py", "quote": "def triage(mail):"}]},  # nothing is decided there
])
def test_the_old_search_when_the_dossier_has_no_line_for_this_product(monkeypatch, archive, old_way, answer):
    Model(monkeypatch, answer=answer)
    assert run.extract_evidence(CFG, "drex", [signal()]) == OLD and old_way


def test_the_old_search_when_the_model_is_down(monkeypatch, archive, old_way):
    def down(model, prompt):
        raise llm.Fatal("402")

    monkeypatch.setattr(llm, "chat", down)
    assert run.extract_evidence(CFG, "drex", [signal()]) == OLD


COMMIT = signal("contributor", ref="alice") | {"url": "https://github.com/alice/gw/commit/abc#diff-1R1"}


@pytest.mark.parametrize("signals,plug_in", [
    ([signal("pr", ref="#5")], False), ([signal("issue", ref="#5")], False),
    ([COMMIT], False), ([signal(), COMMIT], False),  # their own lines are quoted, not the repository's
    ([signal()], True),  # where an engine is plugged in is another question
])
def test_the_dossier_is_not_quoted_where_the_repositorys_files_are_not(monkeypatch, old_way, signals, plug_in):
    monkeypatch.setattr(run, "dossier_of", lambda *a: pytest.fail("not their lines"))
    assert run.extract_evidence(CFG, "drex", signals, plug_in) == OLD


@pytest.mark.parametrize("part", ["litellm import completion", "triage(mail):"])
def test_a_piece_of_an_import_or_a_def_is_no_evidence_either(monkeypatch, archive, old_way, part):
    Model(monkeypatch, answer=ANSWER | {"decisions": [{"file": "app/judge.py", "quote": part}]})
    assert run.extract_evidence(CFG, "drex", [signal()]) == OLD


def test_three_lines_of_evidence_at_most(monkeypatch, archive, old_way):
    code = "".join(f"answer_{n} = model.decide(x)\n" for n in range(5))
    blob = tar_of({"README.md": README, "app/judge.py": code})
    monkeypatch.setattr(github, "tarball", lambda name: blob)
    Model(monkeypatch, answer=ANSWER | {"decisions": [
        {"file": "app/judge.py", "quote": f"answer_{n} = model.decide(x)"} for n in range(5)]})
    assert [e["id"] for e in run.extract_evidence(CFG, "drex", [signal()])] == ["e1", "e2", "e3"]


# --- never a hung lead ---

def nothing_left_ticking():
    return signals.getitimer(signals.ITIMER_REAL) == (0.0, 0.0) and signals.getsignal(signals.SIGALRM) == signals.SIG_DFL


@pytest.mark.parametrize("seconds_per_request", [5, 0.15])  # one request hangs; two slow ones add up
def test_a_slow_model_loses_the_dossier_not_the_lead(monkeypatch, archive, old_way, seconds_per_request):
    monkeypatch.setattr(dossier, "SECONDS", 0.25)
    replies = [{"files": ["app/judge.py"]}, ANSWER]
    asked = []

    def slow(model, prompt):
        asked.append(model)
        time.sleep(seconds_per_request)
        return json.dumps(replies[len(asked) - 1])

    monkeypatch.setattr(llm, "chat", slow)
    started = time.monotonic()
    assert run.extract_evidence(CFG, "drex", [signal()]) == OLD
    assert time.monotonic() - started < 2
    assert len(asked) == (1 if seconds_per_request > 1 else 2)
    assert run.dossier_of(CFG, "alice/gw", [signal()]) is None and len(asked) <= 2  # not asked about again
    assert nothing_left_ticking()


def test_a_dossier_in_time_leaves_no_alarm_behind(monkeypatch, archive):
    Model(monkeypatch)
    assert run.dossier_of(CFG, "alice/gw", [signal()]) and nothing_left_ticking()


# --- quotes for another product than Drex named ---

def test_when_nothing_shows_drexs_product_the_dossiers_quotes_are_offered_for_its_own(monkeypatch, archive, old_way):
    monkeypatch.setattr(run, "quoted_lines", lambda *a, **k: [])
    Model(monkeypatch, answer=ANSWER | {"product": "router"})
    assert run.extract_evidence(CFG, "drex", [signal()]) == [EVIDENCE | {"product": "router"}]


@pytest.mark.parametrize("answer", [
    ANSWER | {"product": "none"},
    ANSWER | {"product": "router", "decisions": []},
    ANSWER | {"product": "router", "decisions": [{"file": "app/judge.py", "quote": "from litellm import completion"}]},
])
def test_no_other_product_without_a_line_that_shows_it(monkeypatch, archive, old_way, answer):
    monkeypatch.setattr(run, "quoted_lines", lambda *a, **k: [])
    Model(monkeypatch, answer=answer)
    assert run.extract_evidence(CFG, "drex", [signal()]) == []


QUOTED_FOR_DOCS = {"id": "e1", "file": "app/llm.py", "line": 1, "quote": "r = Router(model_list=m)",
                   "url": "https://github.com/alice/gw/blob/s/app/llm.py#L1", "repo": "alice/gw", "product": "docs"}


def scored(env, monkeypatch):
    """bob, with one line of code in alice/gw, ready to be processed; Drex says "router"."""
    hub = Hub(monkeypatch)
    hub.commits = [commit("bob", 1)]
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.9))
    run.DOSSIERS.clear()
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    db.save_repo(conn, {"full_name": "alice/gw", "description": "x", "stars": 12, "is_org": 0, "fork": 0,
                        "archived": 0, "pushed_at": rules.iso(now)})
    db.upsert_signal(conn, {"repo": "alice/gw", "login": "bob", "product": "router", "strength": "S", "kind": "code",
                            "ref": "app/llm.py", "url": "u", "snippet": "r = Router(model_list=m)",
                            "updated_at": rules.iso(now)})
    [item], _ = run.build_leads(conn, set(), set(), now)
    return hub, conn, item, now


def test_the_lead_and_the_letter_take_the_product_the_quotes_show(env, monkeypatch):
    hub, conn, item, now = scored(env, monkeypatch)
    monkeypatch.setattr(run, "extract_evidence", lambda *a, **k: [dict(QUOTED_FOR_DOCS)])
    assert run.process_lead(conn, CFG, *item, now) == "drafted"
    [lead] = rows(env, "SELECT product, alt_products, drex_raw FROM leads")
    assert lead["product"] == "docs" and "router" in json.loads(lead["alt_products"])
    raw = json.loads(lead["drex_raw"])
    assert raw["drex_product"] == "router" and raw["answers"]["product"]["choice"] == "router"
    assert 'call the product "Nace Document Intelligence"' in hub.prompt
    [draft] = rows(env, "SELECT evidence FROM drafts")
    assert "product" not in json.loads(draft["evidence"])[0]


def test_a_rewritten_letter_never_changes_the_product(env, monkeypatch):
    hub, conn, item, now = scored(env, monkeypatch)
    assert run.process_lead(conn, CFG, *item, now) == "drafted"
    monkeypatch.setattr(run, "extract_evidence", lambda *a, **k: [dict(QUOTED_FOR_DOCS)])
    run.main(["--redraft"])
    assert rows(env, "SELECT product FROM leads") == [{"product": "router"}]
    assert len(rows(env, "SELECT * FROM drafts")) == 1  # the old letter stays
