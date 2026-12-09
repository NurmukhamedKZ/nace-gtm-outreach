"""The integration group: a tool with plug-in engines gets one issue proposing Nace as one more of them."""
import json
from datetime import datetime, timezone

import pytest

import db
import drex
import metrics
import rules
import run
from test_pipeline import env, rows  # noqa: F401 (env is a fixture)
from test_quality import CFG, answers, commit
from test_repo import APP, Hub

ISSUE = "app/llm.py picks the router. Would you accept a PR adding Drex Router as one more option?"
URL = "https://github.com/alice/gw/issues/new"


def judged(uses, accepts, worth=0.9):
    result = answers(uses, worth)
    result["answers"]["accepts_engines"] = {"noul": accepts}
    return result


def test_the_main_drex_request_is_the_measured_one(monkeypatch):
    """docs/eval.md describes this request: one more question in it shifts the other answers."""
    bodies = []
    replies = answers(0.9)["answers"] | {"is_library": {"noul": 0.99}, "accepts_engines": {"noul": 0.7}}

    def post(url, key, body):
        bodies.append(body)
        return {"answers": {name: replies[name] for name in body["questions"]}, "usage": {"input_tokens": 1}}

    monkeypatch.setattr(run.llm, "post", post)
    monkeypatch.setenv("NACE_API_KEY", "test")
    result = drex.ask("state")
    assert drex.ask_engines("state") == {"noul": 0.7}
    assert [list(b["questions"]) for b in bodies] == [
        ["product", "worth_contacting", "uses_not_provides"], ["is_library"], ["accepts_engines"]]
    assert {b["state"] for b in bodies} == {"state"}
    assert result["answers"]["is_library"] == {"noul": 0.99}
    assert drex.fit(result) == drex.fit(answers(0.9))  # written down only


def test_a_malformed_is_library_answer_fails_the_call(monkeypatch):
    replies = answers(0.9)["answers"] | {"is_library": {"noul": "maybe"}}
    monkeypatch.setattr(run.llm, "post", lambda url, key, body: {
        "answers": {name: replies[name] for name in body["questions"]}, "usage": {"input_tokens": 1}})
    monkeypatch.setenv("NACE_API_KEY", "test")
    with pytest.raises(ValueError):
        drex.ask("state")


def test_the_haiku_fallback_answers_the_integration_question(monkeypatch):
    monkeypatch.delenv("NACE_API_KEY", raising=False)
    monkeypatch.setattr(run.llm, "chat", lambda model, prompt: '{"accepts_engines": {"noul": 0.6}}')
    assert drex.ask_engines("state") == {"noul": 0.6}


@pytest.mark.parametrize("uses,worth,requested,asked", [
    (0.1, 0.9, False, 1), (0.5, 0.9, False, 0), (0.1, 0.3, False, 0), (0.1, 0.9, True, 0)])
def test_only_a_candidate_is_asked_the_second_question(env, monkeypatch, uses, worth, requested, asked):
    hub = Hub(monkeypatch)
    hub.commits = [commit("ann", 1)]
    calls = []
    monkeypatch.setattr(drex, "ask", lambda state: answers(uses, worth))
    monkeypatch.setattr(drex, "ask_engines", lambda state: calls.append(state) or {"noul": 0.9})
    repo = {"full_name": "alice/gw", "description": "x", "stars": 1, "is_org": 0}
    signals = [{"repo": "alice/gw", "login": "bob", "product": "router", "strength": "M", "kind": "code",
                "ref": "app.py", "snippet": "r = Router(b)"}]
    person = {"company": None, "email": None}
    result, _, _ = run.judge(CFG, "bob", person, repo, signals, requested, datetime.now(timezone.utc))
    assert len(calls) == asked and drex.integration(result) == bool(asked)


@pytest.mark.parametrize("result,group", [
    (judged(0.1, 0.8), True),
    (judged(0.4, 0.5), True),  # passes the client bar too (0.32 >= 0.09): still an integration
    (judged(0.1, 0.4), False),
    (judged(0.5, 0.9), False),
    (judged(0.1, 0.9, worth=0.3), False),  # 0.27 < 0.35
    (judged(0.1, 0.9) | {"requested": True}, False),
    (answers(0.1), False),  # never asked
])
def test_who_is_an_integrator(result, group):
    assert drex.integration(result) == group


def test_nothing_to_integrate_without_a_product():
    result = judged(0.1, 0.9)
    result["answers"]["product"] = {"choice": "none", "probabilities": {"none": 0.99}}
    assert not drex.integration(result)


def setup(env, hub, logins):
    """Each login has one signal in alice/gw, none has a public or commit email."""
    hub.commits = [commit("ann", 1)]
    hub.emails = {}
    hub.draft_body = ISSUE
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    db.save_repo(conn, {"full_name": "alice/gw", "description": "x", "stars": 12, "is_org": 0, "fork": 0,
                        "archived": 0, "pushed_at": rules.iso(now)})
    for n, login in enumerate(logins, 1):
        hub.files["alice/gw"][f"f{n}.py"] = APP
        db.upsert_signal(conn, {"repo": "alice/gw", "login": login, "product": "router", "strength": "M",
                                "kind": "code", "ref": f"f{n}.py", "url": "u", "snippet": "r = Router(model_list=m)",
                                "updated_at": rules.iso(now)})
    return conn, now


def test_a_tool_gets_one_issue_and_needs_no_email(env, monkeypatch):
    hub = Hub(monkeypatch)
    conn, now = setup(env, hub, ["bob", "cat"])
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.1))
    hub.accepts = 0.9
    todo, _ = run.build_leads(conn, set(), set(), now)
    assert [run.process_lead(conn, CFG, *item, now) for item in todo] == ["drafted", "skipped"]

    first, second = rows(env, "SELECT status, channel, drex_fit, drex_raw FROM leads ORDER BY status")
    assert json.loads(first["drex_raw"])["group"] == "integration" and first["channel"] == "github"
    assert first["drex_fit"] == pytest.approx(0.081)  # the client score stays as it is
    assert json.loads(second["drex_raw"])["skip_reason"] == "duplicate_repo"
    [draft] = rows(env, "SELECT channel, target_url, subject, body, template_id, evidence FROM drafts")
    assert (draft["channel"], draft["target_url"], draft["subject"], draft["template_id"]) == ("github", URL, None, None)
    assert "://" not in draft["body"]
    assert draft["body"].endswith("P.S. Not from Nace — just doing a test project for a role there.")  # added when the model forgets
    assert "accept a PR" in hub.prompt and "maintainers of alice/gw" in hub.prompt
    assert "having tried" not in hub.prompt  # the client wrapper allows "I tried Drex": not in a public issue
    assert "Suggest adding Drex Router as one more" in hub.prompt  # the name, not the internal key
    assert json.loads(draft["evidence"])[0]["file"].endswith(".py")


@pytest.mark.parametrize("link", ["https://nace.ai", "www.nace.ai", "[here](//nace.ai)"])
def test_a_link_in_the_issue_means_no_issue(env, monkeypatch, link):
    hub = Hub(monkeypatch)
    conn, now = setup(env, hub, ["bob"])
    hub.draft_body = f"{ISSUE} {link}"
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.1))
    hub.accepts = 0.9
    [item], _ = run.build_leads(conn, set(), set(), now)
    assert run.process_lead(conn, CFG, *item, now) == "skipped"
    assert rows(env, "SELECT * FROM drafts") == []


def test_the_backfill_moves_only_integrators_and_rescore_leaves_them_alone(env, monkeypatch):
    hub = Hub(monkeypatch)
    # login: (status, label, score, uses stored, product stored, accepts now)
    people = {"best": ("drafted", None, 9, 0.1, "router", 0.9),
              "next": ("drafted", None, 8, 0.1, "router", 0.9),     # same repository: duplicate
              "plain": ("drafted", None, 7, 0.1, "router", 0.1),    # not an integrator: stays as it was
              "labeled": ("drafted", 1, 10, 0.1, "router", 0.9),
              "approved": ("approved", None, 10, 0.1, "router", 0.9),
              "client": ("drafted", None, 10, 0.9, "router", 0.9),  # uses tools: not even asked
              "none": ("skipped", None, 10, 0.1, "none", 0.9)}
    conn, _ = setup(env, hub, people)
    for n, (login, (status, label, score, uses, product, _)) in enumerate(people.items(), 1):
        raw = json.dumps({"answers": {"uses_not_provides": {"noul": uses}}, "role": {"rank": 7, "commits": 3}})
        conn.execute("INSERT INTO leads (id,token,login,repo,status,human_label,score,product,drex_fit,drex_raw,channel)"
                     " VALUES (?,?,?,'alice/gw',?,?,?,?,0.7,?,'email')",
                     (n, f"t{n}", login, status, label, score, product, raw))
        conn.execute("INSERT INTO drafts (lead_id,channel,body) VALUES (?,'email','b')", (n,))
    conn.commit()
    asked = []

    monkeypatch.setattr(drex, "ask", lambda state: asked.append(state.split()[1]) or answers(0.1))
    monkeypatch.setattr(drex, "ask_engines", lambda state: {"noul": people[state.split()[1]][5]})
    monkeypatch.setattr(run, "drex_state", lambda repo, signals, topics, readme: f"RECIPIENT {signals[0]['login']}\n")
    monkeypatch.setenv("NACE_API_KEY", "test")
    run.main(["--integrations"])

    def snapshot():
        return {r["login"]: r for r in rows(env, "SELECT login, status, channel, drex_fit, drex_raw FROM leads")}

    got = snapshot()
    assert asked == ["best", "next", "plain"]
    assert (got["best"]["status"], got["best"]["channel"]) == ("drafted", "github")
    assert json.loads(got["best"]["drex_raw"])["group"] == "integration"
    assert json.loads(got["best"]["drex_raw"])["role"] == {"rank": 7, "commits": 3}  # --integrations keeps it
    assert got["next"]["status"] == "skipped"
    assert json.loads(got["next"]["drex_raw"])["skip_reason"] == "duplicate_repo"
    for login in ("plain", "labeled", "approved", "client", "none"):
        assert (got[login]["status"], got[login]["channel"], got[login]["drex_fit"]) == (people[login][0], "email", 0.7)
    assert [d["target_url"] for d in rows(env, "SELECT * FROM drafts WHERE channel='github'")] == [URL]
    stats = json.loads(rows(env, "SELECT stats FROM pipeline_runs")[0]["stats"])
    assert (stats["trigger"], stats["checked"], stats["drafted"]) == ("integrations", 3, 1)

    asked.clear()
    run.main(["--integrations"])  # a second pass writes nothing new
    assert "best" not in asked and len(rows(env, "SELECT * FROM drafts WHERE channel='github'")) == 1

    asked.clear()
    monkeypatch.setattr(drex, "ask", lambda state: asked.append(state.split()[1]) or answers(0.01))
    run.main(["--rescore"])
    assert "best" not in asked and snapshot()["best"] == got["best"]
    assert "group" not in snapshot()["plain"]["drex_raw"]  # rescore never creates integrators


@pytest.mark.parametrize("product,fact", [("drex", "confidence"), ("router", "product_router"),
                                          ("docs", "product_docs"), ("search", "product_search"),
                                          ("browser", "product_browser"), ("finance", "product_finance")])
def test_the_writer_gets_the_facts_of_its_own_product_only(env, monkeypatch, product, fact):
    """With all of them the Drex issues described Drex Router."""
    hub = Hub(monkeypatch)
    conn, now = setup(env, hub, ["bob"])
    [item], _ = run.build_leads(conn, set(), set(), now)
    assert run.propose(conn, CFG, product, item[1], "alice/gw", now)[0]
    facts = hub.prompt.split("\n\nFACTS:\n")[1].split("\n\nReply")[0]
    assert [line.split(":")[0] for line in facts.splitlines()] == [fact]
    assert "not the Drex" not in facts  # a note for the writer that ended up in an issue


def test_the_issue_notifies_nobody(env, monkeypatch):
    hub = Hub(monkeypatch)
    conn, now = setup(env, hub, ["bob"])
    hub.draft_body = "cc @octocat, package.json lists @playwright/mcp and `@scope/x`, mail a@b.io"
    [item], _ = run.build_leads(conn, set(), set(), now)
    signals = item[1]
    proposal, _ = run.propose(conn, CFG, "router", signals, "alice/gw", now)
    assert proposal["draft"]["body"].startswith(
        "cc `@octocat`, package.json lists `@playwright/mcp` and `@scope/x`, mail a@b.io")


def test_only_code_in_the_repository_itself_can_be_cited(env, monkeypatch):
    """An open PR is not merged, an issue is anyone's text, another repository is not theirs."""
    hub = Hub(monkeypatch)
    conn, now = setup(env, hub, [])
    signals = [{"repo": "alice/gw", "kind": "pr", "ref": "#1"}, {"repo": "alice/gw", "kind": "issue", "ref": "#2"},
               {"repo": "alice/gw", "kind": "stargazer", "ref": "o/r"}, {"repo": "other/x", "kind": "code", "ref": "a.py"}]
    assert run.propose(conn, CFG, "router", signals, "alice/gw", now) == (None, "no_evidence")
    assert hub.calls == []


def test_a_suppressed_owner_gets_no_issue(env, monkeypatch):
    hub = Hub(monkeypatch)
    conn, now = setup(env, hub, ["bob"])
    conn.execute("INSERT INTO suppression VALUES ('alice','login','x')")
    conn.commit()
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.1))
    hub.accepts = 0.9
    [item], _ = run.build_leads(conn, set(), set(), now)
    assert run.process_lead(conn, CFG, *item, now) == "skipped"
    assert rows(env, "SELECT * FROM drafts") == []


def test_an_excluded_owner_stays_on_the_client_path():
    result = judged(0.1, 0.9)
    assert run.integrator(CFG, result, "alice/gw")
    assert not run.integrator(CFG, result, "BerriAI/litellm")  # a seed repository, so not disqualified earlier


def test_one_proposal_per_repository_even_side_by_side(env, monkeypatch):
    conn, now = setup(env, Hub(monkeypatch), [])
    conn.execute("INSERT INTO leads (id,token,login,repo) VALUES (1,'a','a','alice/gw'), (2,'b','b','alice/gw')")
    draft = {"subject": None, "body": "b", "claims": []}
    args = ("github", None, draft, URL, [], "m", {"cost": 0, "ms": 0})
    assert run.save_draft(conn, 1, now, *args)
    assert not run.save_draft(conn, 2, now, *args)
    thread = ("github", None, draft, "https://github.com/alice/gw/issues/5", [], "m", {"cost": 0, "ms": 0})
    assert run.save_draft(conn, 1, now, *thread) and run.save_draft(conn, 2, now, *thread)  # comments are not limited


def test_the_backfill_yields_to_the_dashboard_and_to_suppression(env, monkeypatch):
    hub = Hub(monkeypatch)
    conn, _ = setup(env, hub, ["bob", "cat"])
    raw = json.dumps({"answers": {"uses_not_provides": {"noul": 0.1}}})
    for n, login in ((1, "bob"), (2, "cat")):
        conn.execute("INSERT INTO leads (id,token,login,repo,status,score,product,drex_fit,drex_raw) VALUES"
                     " (?,?,?,'alice/gw','drafted',1,'router',0.7,?)", (n, login, login, raw))
    conn.execute("INSERT INTO suppression VALUES ('cat','login','x')")
    conn.commit()
    monkeypatch.setenv("NACE_API_KEY", "test")
    asked = []
    monkeypatch.setattr(drex, "ask", lambda state: asked.append(state) or answers(0.1))
    hub.accepts = 0.9
    write = run.write_draft

    def approved_meanwhile(*args, **kwargs):
        other = db.connect(f"file:{env}/t.db")
        other.execute("UPDATE leads SET status='approved' WHERE id=1")
        other.commit()
        return write(*args, **kwargs)

    monkeypatch.setattr(run, "write_draft", approved_meanwhile)
    run.main(["--integrations"])
    assert len(asked) == 1  # the suppressed lead never reaches a model
    assert rows(env, "SELECT * FROM drafts") == []
    assert [(r["status"], r["drex_raw"]) for r in rows(env, "SELECT * FROM leads ORDER BY id")] == [
        ("approved", raw), ("drafted", raw)]


def test_the_backfill_needs_drex(env, monkeypatch):
    Hub(monkeypatch)
    monkeypatch.delenv("NACE_API_KEY", raising=False)
    with pytest.raises(run.llm.Fatal):
        run.main(["--integrations"])


def test_metrics_do_not_count_integration_drafts(tmp_path):
    conn = db.connect(f"file:{tmp_path}/m.db")
    for n, raw in ((1, "{}"), (2, '{"group":"integration"}')):
        conn.execute("INSERT INTO leads (id,token,login,repo,product,status,drex_raw,reject_reason,drex_fit,human_label)"
                     " VALUES (?,?,?,'a/b','router','rejected',?,'bad_tone',0.9,1)", (n, f"t{n}", f"u{n}", raw))
        conn.execute("INSERT INTO drafts (lead_id,channel,body,model,edited,created_at) VALUES"
                     " (?,'email','b','m',1,'2099-01-01')", (n,))
        for kind in ("approved", "sent", "click", "reply"):
            conn.execute("INSERT INTO events (lead_id,type,at) VALUES (?,?,'2026-12-08')", (n, kind))
        conn.execute("INSERT INTO signals (repo,login,product,strength,kind,ref) VALUES ('a/b',?,'router','S','pr',?)",
                     (f"u{n}", f"#{n}"))
    conn.commit()
    m = metrics.collect(conn)
    funnel = dict(m["funnel"])
    assert funnel["leads"] == 2
    assert m["confusion"]["n"] == 1
    assert [funnel[k] for k in ("fit", "drafted", "approved", "sent", "click", "reply")] == [1] * 6
    assert (m["edited"], m["reasons"], m["models"][0]["drafted"]) == (1, [("bad_tone", 1)], 1)
    assert (m["products"][0]["drafted"], m["products"][0]["approved"]) == (1, 1)
    assert (m["kinds"][0]["drafted"], m["kinds"][0]["approved"]) == (1, 1)
