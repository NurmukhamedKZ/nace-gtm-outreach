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


@pytest.mark.parametrize("result,group", [
    (answers(0.1, accepts=0.8), True),
    (answers(0.4, accepts=0.5), True),  # passes the client bar too (0.32 >= 0.09): still an integration
    (answers(0.1, accepts=0.4), False),
    (answers(0.5, accepts=0.9), False),
    (answers(0.1, worth=0.3, accepts=0.9), False),  # 0.27 < 0.35
    (answers(0.1, accepts=0.9) | {"requested": True}, False),
])
def test_who_is_an_integrator(result, group):
    assert drex.integration(result) == group


def test_nothing_to_integrate_without_a_product():
    result = answers(0.1, accepts=0.9)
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
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.1, accepts=0.9))
    todo, _ = run.build_leads(conn, set(), set(), now)
    assert [run.process_lead(conn, CFG, *item, now) for item in todo] == ["drafted", "skipped"]

    first, second = rows(env, "SELECT status, channel, drex_fit, drex_raw FROM leads ORDER BY status")
    assert json.loads(first["drex_raw"])["group"] == "integration" and first["channel"] == "github"
    assert first["drex_fit"] == pytest.approx(0.081)  # the client score stays as it is
    assert json.loads(second["drex_raw"])["skip_reason"] == "duplicate_repo"
    [draft] = rows(env, "SELECT channel, target_url, subject, body, template_id, evidence FROM drafts")
    assert (draft["channel"], draft["target_url"], draft["subject"], draft["template_id"]) == ("github", URL, None, None)
    assert "://" not in draft["body"]
    assert draft["body"].endswith("P.S. I'm working on a GTM project with Nace.")  # added when the model forgets
    assert "accept a PR" in hub.prompt and "maintainers of alice/gw" in hub.prompt
    assert json.loads(draft["evidence"])[0]["file"].endswith(".py")


def test_a_link_in_the_issue_means_no_issue(env, monkeypatch):
    hub = Hub(monkeypatch)
    conn, now = setup(env, hub, ["bob"])
    hub.draft_body = ISSUE + " https://nace.ai"
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.1, accepts=0.9))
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
        raw = json.dumps({"answers": {"uses_not_provides": {"noul": uses}}})
        conn.execute("INSERT INTO leads (id,token,login,repo,status,human_label,score,product,drex_fit,drex_raw,channel)"
                     " VALUES (?,?,?,'alice/gw',?,?,?,?,0.7,?,'email')",
                     (n, f"t{n}", login, status, label, score, product, raw))
        conn.execute("INSERT INTO drafts (lead_id,channel,body) VALUES (?,'email','b')", (n,))
    conn.commit()
    asked = []

    def ask(state):
        login = state.split()[1]
        asked.append(login)
        return answers(0.1, accepts=people[login][5])

    monkeypatch.setattr(drex, "ask", ask)
    monkeypatch.setattr(run, "drex_state", lambda repo, signals, topics, readme: f"RECIPIENT {signals[0]['login']}\n")
    monkeypatch.setenv("NACE_API_KEY", "test")
    run.main(["--integrations"])

    def snapshot():
        return {r["login"]: r for r in rows(env, "SELECT login, status, channel, drex_fit, drex_raw FROM leads")}

    got = snapshot()
    assert asked == ["best", "next", "plain"]
    assert (got["best"]["status"], got["best"]["channel"]) == ("drafted", "github")
    assert json.loads(got["best"]["drex_raw"])["group"] == "integration"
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


def test_the_backfill_needs_drex(env, monkeypatch):
    Hub(monkeypatch)
    monkeypatch.delenv("NACE_API_KEY", raising=False)
    with pytest.raises(run.llm.Fatal):
        run.main(["--integrations"])


def test_metrics_do_not_count_integration_drafts(tmp_path):
    conn = db.connect(f"file:{tmp_path}/m.db")
    for n, raw in ((1, "{}"), (2, '{"group":"integration"}')):
        conn.execute("INSERT INTO leads (id,token,login,repo,product,status,drex_raw,reject_reason) VALUES"
                     " (?,?,?,'a/b','router','rejected',?,'bad_tone')", (n, f"t{n}", f"u{n}", raw))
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
    assert [funnel[k] for k in ("fit", "drafted", "approved", "sent", "click", "reply")] == [1] * 6
    assert (m["edited"], m["reasons"], m["models"][0]["drafted"]) == (1, [("bad_tone", 1)], 1)
    assert (m["products"][0]["drafted"], m["products"][0]["approved"]) == (1, 1)
    assert (m["kinds"][0]["drafted"], m["kinds"][0]["approved"]) == (1, 1)
