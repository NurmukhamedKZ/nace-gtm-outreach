"""One line of code, one letter; issue authors are users of the tool; every GitHub comment discloses the Nace tie."""
import json
from datetime import datetime, timezone

import pytest

import db
import drex
import github
import rules
import run
from test_pipeline import env, rows  # noqa: F401 (env is a fixture)
from test_quality import CFG, answers, commit
from test_repo import APP, Hub


def entry(repo="alice/gw", sha="abc", path="app.py", line=2, quote="r = Router(b)"):
    return {"id": "e1", "file": path, "line": line, "quote": quote,
            "url": f"https://github.com/{repo}/blob/{sha}/{path}" + (f"#L{line}" if line else "")}


@pytest.mark.parametrize("status,cited,new,kept", [
    ("drafted", entry(), entry(sha="def"), False),                 # another commit, the same line
    ("approved", entry(), entry(line=9), False),                   # the line moved, the quote did not
    ("sent", entry(), entry(quote="Router(b)"), False),            # a shorter quote of the same line
    ("replied", entry(repo="Alice/GW"), entry(), False),
    ("drafted", entry(), entry(path="b.py"), True),
    ("drafted", entry(), entry(repo="bob/gw"), True),
    ("drafted", entry(), entry(line=9, quote="other()"), True),
    ("skipped", entry(), entry(), True),                           # that letter will never go out
    ("rejected", entry(), entry(), True),
    ("drafted", entry(line=None, quote="it fails"), entry(line=None, quote="it hangs"), True),
])
def test_a_line_another_letter_cites_is_dropped(tmp_path, status, cited, new, kept):
    conn = db.connect(f"file:{tmp_path}/t.db")
    conn.execute("INSERT INTO leads (id,token,login,repo,status) VALUES (1,'a','a','alice/gw',?)", (status,))
    conn.execute("INSERT INTO drafts (lead_id,channel,body,evidence) VALUES (1,'email','b',?)", (json.dumps([cited]),))
    assert run.fresh_evidence(conn, 2, [new]) == ([new] if kept else [])
    assert run.fresh_evidence(conn, 1, [new]) == [new]  # a lead's own older draft never blocks it


def test_one_line_of_code_one_letter(env, monkeypatch):
    hub = Hub(monkeypatch)
    hub.mine["bob"] = hub.mine["alice"]  # both added the same line of app/llm.py
    run.main(["--repo", "alice/gw"])
    got = {r["login"]: r for r in rows(env, "SELECT login, status, drex_raw FROM leads")}
    assert sorted(r["status"] for r in got.values()) == ["drafted", "skipped"]
    [skipped] = [r for r in got.values() if r["status"] == "skipped"]
    assert json.loads(skipped["drex_raw"])["skip_reason"] == "duplicate_evidence"
    assert len(rows(env, "SELECT * FROM drafts")) == 1
    assert hub.calls.count("anthropic/claude-sonnet-5.5") == 1  # the second letter is never asked for


def signal(kind, ref="#5", repo="alice/gw", login="bob"):
    return {"repo": repo, "login": login, "product": "router", "strength": "M", "kind": kind, "ref": ref,
            "url": f"https://github.com/{repo}/issues/5", "snippet": "r = Router(model_list=m)",
            "updated_at": rules.iso(datetime.now(timezone.utc))}


@pytest.mark.parametrize("kind,issue", [("issue", True), ("discussion", True), ("code", False), ("pr", False)])
def test_an_issue_author_is_a_user_of_the_tool(monkeypatch, kind, issue):
    hub = Hub(monkeypatch)
    hub.commits = [commit("ann", 1)]
    asked = []
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.01))
    monkeypatch.setattr(drex, "ask_engines", lambda state: asked.append(state) or {"noul": 0.9})
    repo = {"full_name": "alice/gw", "description": "x", "stars": 1, "is_org": 0}
    result, fit, passed = run.judge(CFG, "bob", {"company": None, "email": None}, repo, [signal(kind)], False,
                                    datetime.now(timezone.utc))
    assert result.get("issue_author", False) == issue
    assert (fit, passed) == ((pytest.approx(0.81), True) if issue else (pytest.approx(0.0081), False))
    assert rules.threshold(result) == (rules.UNGATED_THRESHOLD if issue else rules.FIT_THRESHOLD)
    assert drex.integration(result) == (not issue) and len(asked) == (0 if issue else 1)


def test_a_github_comment_says_who_is_writing(env, monkeypatch):
    hub = Hub(monkeypatch)
    hub.draft_body = "@octocat, routing is one option."  # the model forgot the disclosure and pings someone
    hub.commits = [commit("ann", 1)]
    get = hub.get
    monkeypatch.setattr(github, "get", lambda path, params=None, accept=None:
                        {"title": "429s", "body": APP} if path.endswith("/issues/5") else get(path, params, accept))
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.01))
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    db.save_repo(conn, {"full_name": "alice/gw", "description": "x", "stars": 900, "is_org": 0, "fork": 0,
                        "archived": 0, "pushed_at": rules.iso(now)})
    db.upsert_signal(conn, signal("issue"))
    [item], _ = run.build_leads(conn, set(), set(), now)
    assert run.process_lead(conn, CFG, *item, now) == "drafted"
    [draft] = rows(env, "SELECT channel, body FROM drafts")
    assert draft["channel"] == "github"
    assert draft["body"] == "`@octocat`, routing is one option.\n\nP.S. Not from Nace — just doing a test project for a role there."


def test_a_disclosure_is_not_repeated(env, monkeypatch):
    hub = Hub(monkeypatch)
    hub.draft_body = "One option. P.S. Not from Nace — just doing a test project for a role there."
    template = {"prompt": "Write."}
    evidence = [entry()]
    draft = run.write_draft("m", template, "router", "github", {"name": "n"}, evidence, "http://x/r/t")
    assert draft["body"].count("test project for a role there") == 1


def test_evidence_ids_never_reach_the_reader():
    evidence = [{"id": "e2", "quote": "rpm_dict={}", "url": "https://github.com/o/r/issues/1"}]
    def problems(body):
        return rules.check_draft(body, [], evidence, {}, "https://x/r/t", "github")[1]
    assert any("evidence ids" in p for p in problems("The e2 call looks like a good test."))
    assert not problems("The second snippet looks like a good test.")


def test_a_letter_is_told_what_the_project_is(monkeypatch):
    seen = []
    monkeypatch.setattr(run.llm, "chat", lambda model, prompt: seen.append(prompt) or '{"body": ""}')
    template = {"prompt": "Write about {product}."}
    evidence = [{"id": "e1", "quote": "x()", "url": "https://github.com/o/r#L1"}]
    run.write_draft("m", template, "docs", "email", {"name": "N", "login": "n"}, evidence, "https://x/r/t",
                    project="o/r: a document capture product")
    assert "<project>\no/r: a document capture product\n</project>" in seen[-1]
    assert "pull request adding Nace Document Intelligence" in seen[-1]
    run.write_draft("m", template, "docs", "email", {"name": "N", "login": "n"}, evidence, "https://x/r/t")
    assert "<project>" not in seen[-1]
