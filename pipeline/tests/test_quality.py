"""Lead selection: false signals, vendors, dead repositories, the "uses, not provides" gate, rescoring."""
import json
from datetime import datetime, timedelta, timezone

import pytest

import db
import drex
import llm
import rules
import run
from test_pipeline import env, http_error, rows  # noqa: F401 (env is a fixture)
from test_repo import Hub

CFG = rules.load_config()


@pytest.mark.parametrize("line", [
    'keywords = ["langflow", "nextplaid", "colbert", "plaid", "multi-vector"]',
    'description = "Plaid Finance MCP Server - bank transactions"',
    '{ name = "Marvin Wichmann", email = "me@marvin-wichmann.de" },',
    'test-sources = ["tests", "autogen", "Makefile"]',
    "notdiamond = []",
    'name = "plaid-mcp-server"',
    'nextplaid = "1.0"',
    '"@scope/next-plaid": "^1"',
])
def test_a_word_in_a_manifest_is_not_a_dependency(line):
    assert rules.match_line(CFG, "pyproject.toml", line) is None


@pytest.mark.parametrize("line", [
    "plaid", "plaid==1.0", "plaid >= 1", "plaid[sync]", "- plaid=9", 'plaid = "^1.0"', 'plaid = {version = "1"}',
    '    "plaid>=2,<3",', 'dependencies = ["plaid"]', '"plaid": "^10.0.0"', "'plaid',", "from plaid import Client",
])
def test_real_dependencies_still_match(line):
    assert rules.match_line(CFG, "pyproject.toml", line)[2] == "plaid"


@pytest.mark.parametrize("path", ["examples/a.py", "x/sample/a.py", "cookbooks/b/pyproject.toml", "experiments/s/a.py",
                                  "demo/a.py", "docs/lineage/a.py"])
def test_example_and_doc_paths(path):
    assert rules.ARTIFACT.search(path)


def stored(kind, ref, snippet):
    return {"kind": kind, "ref": ref, "snippet": snippet, "repo": "a/b"}


@pytest.mark.parametrize("signal,ok", [
    (stored("code", "app.py", "r = Router(model_list=m)"), True),
    (stored("code", "app.py", 'provider: Literal["a", "b"]'), False),  # a type hint, no longer a signal
    (stored("code", "AGENTS.md", "AGENTS.md"), False),
    (stored("code", "CLAUDE.md", "CLAUDE.md"), False),
    (stored("code", "svc/Modelfile", "svc/Modelfile"), True),
    (stored("dependency", "pyproject.toml", 'keywords = ["plaid"]'), False),
    (stored("dependency", "pyproject.toml", '"deepeval>=2.9.7,<3.7.6",'), True),
    (stored("dependency", "examples/x/pyproject.toml", '"browser-use"'), False),
    (stored("pr", "#1", 'litellm/main.py:829\nx: Literal["openai"] = "openai",'), False),
    (stored("pr", "#2", "a/x.py:3\nr = Router(b)"), True),
    (stored("issue", "#3", "rate limit"), True),
    (stored("stargazer", "o/r", "starred o/r"), True),
    (stored("contributor", "bob", "app.py:1\nfrom litellm import Router"), True),
])
def test_stored_signals_are_checked_against_the_current_rules(signal, ok):
    assert rules.still_a_signal(CFG, signal) == ok


def test_service_accounts_are_bots():
    assert rules.is_bot("svc-paradigm") and rules.is_bot("neuron-containers-ci")
    assert not rules.is_bot("marci") and not rules.is_bot("svcampbell")


@pytest.mark.parametrize("login,company,email,vendor", [
    ("jesus-berri", None, None, True),
    ("Snova-reemaa", None, None, True),
    ("kay", "Microsoft", None, True),
    ("kay", "@Google Cloud", None, True),
    ("kay", None, "kay@ibm.com", True),
    ("kay", None, "kay@us.ibm.com", True),
    ("kay", "Acme", "kay@googlemail.com", False),
    ("kay", "Salesforce", "kay@microsoft-fans.org", False),
    ("berrington", None, None, False),
])
def test_tool_vendor_employees(login, company, email, vendor):
    assert rules.tool_vendor(CFG, login, company, email) == vendor


def test_platform_owners_are_excluded():
    for owner in ("langflow-ai", "langgenius", "Azure-Samples", "mlflow", "sambanova"):
        assert owner in CFG["exclude_owners"]
    assert "Tencent" not in CFG["exclude_owners"]  # one of the good labeled leads is there


def commit(login, days, name=None):
    stamp = rules.iso(datetime.now(timezone.utc) - timedelta(days=days))
    return {"author": {"login": login} if login else None,
            "commit": {"author": {"name": name or login}, "committer": {"date": stamp}}}


def test_alive_means_a_recent_commit_by_a_human():
    now = datetime.now(timezone.utc)
    assert rules.alive([commit("dependabot[bot]", 1), commit("ann", 59)], now)
    assert not rules.alive([commit("dependabot[bot]", 1), commit("ann", 61)], now)
    assert not rules.alive([commit(None, 1, "renovate[bot]")], now)
    assert rules.alive([commit(None, 1, "Ann Lee")], now)
    assert not rules.alive([], now)


def answers(uses, worth=0.9, accepts=0.0):
    return drex.parse({"answers": {"product": {"choice": "router", "probabilities": {"router": 0.9}},
                                   "worth_contacting": {"noul": worth}, "uses_not_provides": {"noul": uses},
                                   "accepts_engines": {"noul": accepts}}}, "drex")


def test_drex_asks_whether_the_repo_uses_or_provides():
    assert "USES" in drex.QUESTIONS["uses_not_provides"]["instructions"]
    assert drex.fit(answers(0.1)) == pytest.approx(0.9 * 0.9 * 0.1)
    assert drex.fit(answers(0.1), gate=False) == pytest.approx(0.81)
    with pytest.raises(KeyError):
        drex.parse({"answers": {"product": {"choice": "none", "probabilities": {}},
                                "worth_contacting": {"noul": 1}}}, "drex")


def test_threshold_has_one_source():
    assert rules.FIT_THRESHOLD == json.loads((rules.ROOT / "web/fit.json").read_text())["threshold"]


def test_state_describes_the_repository():
    repo = {"full_name": "a/b", "stars": 7, "description": "does x"}
    state = run.drex_state(repo, [], ["llm", "agents"], "# Title\n" + "r" * 5000)
    for part in ("a/b (7 stars)", "does x", "llm, agents", "untrusted", "# Title"):
        assert part in state
    assert state.count("r" * 100) <= 15


def test_gate_applies_to_scheduled_leads_and_not_to_a_requested_repo(env, monkeypatch):
    hub = Hub(monkeypatch)
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.01))
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    repo = {"full_name": "alice/gw", "description": "x", "stars": 12, "is_org": 0, "fork": 0, "archived": 0,
            "pushed_at": rules.iso(now)}
    db.save_repo(conn, repo)
    db.upsert_signal(conn, {"repo": "alice/gw", "login": "bob", "product": "router", "strength": "S", "kind": "code",
                            "ref": "app/llm.py", "url": "u", "snippet": "r = Router(model_list=m)",
                            "updated_at": rules.iso(now)})
    hub.commits = [commit("bob", 1)]
    [(login, signals, group, row)], _ = run.build_leads(conn, set(), set(), now)
    assert run.process_lead(conn, CFG, login, signals, group, row, now) == "skipped"
    lead = rows(env, "SELECT drex_fit, drex_raw FROM leads")[0]
    assert lead["drex_fit"] == pytest.approx(0.0081) and "requested" not in lead["drex_raw"]

    run.main(["--repo", "alice/gw"])  # the team picked the repository: bob is looked at again, without the gate
    [bob] = rows(env, "SELECT status, drex_fit, drex_raw FROM leads WHERE login='bob'")
    assert (bob["status"], bob["drex_fit"]) == ("drafted", pytest.approx(0.81))
    raw = json.loads(bob["drex_raw"])
    assert raw["requested"] is True and raw["answers"]["uses_not_provides"]["noul"] == 0.01


def test_scheduled_lead_in_a_dead_or_excluded_repo_never_reaches_drex(env, monkeypatch):
    hub = Hub(monkeypatch)
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    for name, login in (("alice/gw", "bob"), ("mlflow/mlflow", "carol")):
        db.save_repo(conn, {"full_name": name, "description": "x", "stars": 1, "is_org": 0, "fork": 0, "archived": 0,
                            "pushed_at": rules.iso(now)})
        db.upsert_signal(conn, {"repo": name, "login": login, "product": "router", "strength": "M", "kind": "code",
                                "ref": "app.py", "url": "u", "snippet": "r = Router(b)", "updated_at": rules.iso(now)})
    hub.commits = [commit("dependabot[bot]", 1), commit("bob", 200)]
    todo, _ = run.build_leads(conn, set(), set(), now)
    for item in todo:
        run.process_lead(conn, CFG, *item, now)
    reasons = {r["login"]: json.loads(r["drex_raw"])["skip_reason"] for r in rows(env, "SELECT login, drex_raw FROM leads")}
    assert reasons == {"bob": "inactive", "carol": "excluded_owner"}
    assert hub.calls == []


def test_rescore_drops_what_the_new_rules_reject_and_touches_nothing_else(env, monkeypatch):
    hub = Hub(monkeypatch)
    hub.commits = [commit("ann", 1)]
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    db.save_repo(conn, {"full_name": "alice/gw", "description": "x", "stars": 1, "is_org": 0, "fork": 0,
                        "archived": 0, "pushed_at": rules.iso(now)})
    # login: (status, label, contacted, signal line, uses)
    people = {"good": ("drafted", None, None, "r = Router(b)", 0.9),
              "tool": ("drafted", None, None, "r = Router(b)", 0.01),
              "false": ("drafted", None, None, 'x: Literal["a"]', 0.9),
              "labeled": ("drafted", 1, None, "r = Router(b)", 0.01),
              "approved": ("approved", None, None, "r = Router(b)", 0.01),
              "contacted": ("sent", None, rules.iso(now), "r = Router(b)", 0.01),
              "passes": ("skipped", None, None, "r = Router(b)", 0.9),
              "fails": ("skipped", None, None, "r = Router(b)", 0.01)}
    for n, (login, (status, label, contacted, line, _)) in enumerate(people.items(), 1):
        db.upsert_signal(conn, {"repo": "alice/gw", "login": login, "product": "router", "strength": "M",
                                "kind": "code", "ref": f"f{n}.py", "url": "u", "snippet": line,
                                "updated_at": rules.iso(now)})
        conn.execute("INSERT INTO leads (id,token,login,repo,status,human_label,contacted_at,product,drex_fit,drex_raw)"
                     " VALUES (?,?,?,'alice/gw',?,?,?,'router',0.7,'{}')", (n, f"t{n}", login, status, label, contacted))
        conn.execute("INSERT INTO drafts (lead_id,channel,body) VALUES (?,'email','b')", (n,)) \
            if status != "skipped" else None
    conn.commit()
    monkeypatch.setattr(drex, "ask", lambda state: answers(next(
        v[4] for login, v in people.items() if f"RECIPIENT {login}\n" in state)))
    monkeypatch.setattr(run, "drex_state", lambda repo, signals, topics, readme: f"RECIPIENT {signals[0]['login']}\n")
    monkeypatch.setenv("NACE_API_KEY", "test")
    run.main(["--rescore"])
    got = {r["login"]: r for r in rows(env, "SELECT login, status, drex_fit, drex_raw FROM leads")}
    assert {k: v["status"] for k, v in got.items()} == {
        "good": "drafted", "tool": "skipped", "false": "skipped", "labeled": "drafted", "approved": "approved",
        "contacted": "sent", "passes": "skipped", "fails": "skipped"}
    assert got["good"]["drex_fit"] == pytest.approx(0.729)
    assert json.loads(got["false"]["drex_raw"]) == {"skip_reason": "false_signal"}
    for untouched in ("labeled", "approved", "contacted", "passes"):
        assert (got[untouched]["drex_fit"], got[untouched]["drex_raw"]) == (0.7, "{}")
    assert len(rows(env, "SELECT * FROM drafts")) == 6  # drafts are never deleted
    assert json.loads(rows(env, "SELECT stats FROM pipeline_runs")[0]["stats"])["trigger"] == "rescore"
    assert hub.calls == []  # no model but Drex


def test_github_actions_account_is_a_bot():
    assert rules.is_bot("actions-user")


@pytest.mark.parametrize("line,declaration", [
    ('    group: Optional["Group"] = field(default=None)', True),
    ("    connection: Optional[str] = field(default=None)", True),
    ("    model: str", True),
    ("    logit_bias: Optional[dict] = None", True),
    ("    llm_params: dict = field(default_factory=dict)  # kwargs for microcore.llm() call", True),
    ("    messages: List[mc.Msg | dict]", True),
    ("class Router(BaseModel):", True),
    ("export interface RouterOptions {", True),
    ('    model: str = "gpt-4o"', False),  # a hard-coded model is behaviour
    ("    logit_bias={50256: -100},", False),
    ('    "model": "gpt-4o",', False),
    ('    tool_choice: "auto",', False),
    ("    logprobs: true,", False),
    ("r = Router(model_list=m)", False),
    ("else: Router(x)", False),
    ('"litellm>=1.0",', False),
])
def test_declarations_say_nothing_about_behaviour(line, declaration):
    assert rules.is_declaration(line) == declaration


def test_a_declaration_is_neither_a_signal_nor_evidence(monkeypatch):
    assert rules.match_line(CFG, "t.py", "    logit_bias: Optional[dict] = None") is None
    source = {"file": "t.py", "url": "u", "lines": [(1, '    group: Optional["Group"] = field(default=None)'),
                                                    (2, "    return pick_model(group)")]}
    monkeypatch.setattr(run, "sources_for", lambda cfg, signals: [source])
    prompts = []
    monkeypatch.setattr(llm, "chat", lambda model, prompt: prompts.append(prompt) or json.dumps({"evidence": [
        {"source": "s1", "quote": 'Optional["Group"]', "why_relevant": "model groups"},
        {"source": "s1", "quote": "return pick_model(group)", "why_relevant": "routing"}]}))
    assert [e["line"] for e in run.extract_evidence(CFG, "router", [])] == [2]
    assert "empty list" in prompts[0] and "declaration" in prompts[0]


def test_the_draft_writer_sees_the_code_not_a_guess_about_it(monkeypatch):
    prompts = []
    monkeypatch.setattr(llm, "chat", lambda model, prompt: prompts.append(prompt) or '{"body": ""}')
    evidence = [{"id": "e1", "file": "a.py", "line": 1, "quote": "x()", "url": "u", "why_relevant": "model groups"}]
    run.write_draft("m", {"prompt": "p"}, "router", "email", {"name": None, "login": "bob"}, evidence, "l")
    assert "model groups" not in prompts[0] and "beyond what the quoted line shows" in prompts[0]


@pytest.mark.parametrize("line", [
    "self.router: Router = Router(model_list=model_list)",
    "client: Instructor = instructor.from_openai(OpenAI())",
    "response: ChatCompletion = client.chat.completions.create(model=MODEL, logit_bias=bias)",
    'content: "Answer yes or no.",',
    'system: "Respond with only the category name.",',
    "Error: RateLimitError when the primary provider is down",
    "Feature: Support fallbacks across providers",
    'model: str = Field(default="gpt-4o")',
])
def test_calls_and_prose_are_not_declarations(line):
    assert not rules.is_declaration(line)


def test_evidence_takes_the_first_line_that_is_not_a_declaration(monkeypatch):
    source = {"file": "t.py", "url": "u", "lines": [(1, "    model: str"), (2, "    model: str = pick(model: str)")]}
    monkeypatch.setattr(run, "sources_for", lambda cfg, signals: [source])
    monkeypatch.setattr(llm, "chat", lambda *a: json.dumps({"evidence": [{"source": "s1", "quote": "model: str"}]}))
    assert [e["line"] for e in run.extract_evidence(CFG, "router", [])] == [2]


def test_pr_evidence_sees_the_lines_around_but_quotes_only_added_ones(monkeypatch):
    patch = "@@ -1,2 +1,3 @@\n def pick_user_group(user):\n-    old()\n+    r = Router(b)\n     return r"
    monkeypatch.setattr(run.github, "get", lambda *a, **k: [{"filename": "x.py", "blob_url": "u", "patch": patch}])
    prompts = []
    monkeypatch.setattr(llm, "chat", lambda model, prompt: prompts.append(prompt) or json.dumps({"evidence": [
        {"source": "s1", "quote": "def pick_user_group(user):"}, {"source": "s1", "quote": "r = Router(b)"}]}))
    signal = {"repo": "a/b", "kind": "pr", "ref": "#1", "url": "u", "snippet": "x.py:2\nr = Router(b)"}
    assert [e["line"] for e in run.extract_evidence(CFG, "router", [signal])] == [2]
    assert "pick_user_group" in prompts[0] and "old()" not in prompts[0]


@pytest.mark.parametrize("path,artifact", [
    ("src/main/java/com/example/app/Router.java", False), ("app/api/docs/extract.py", False),
    ("backend/doc/ocr_pipeline.py", False), ("docs/lineage/a.py", True), ("pkg/examples/a.py", True),
])
def test_real_code_is_not_an_artifact(path, artifact):
    assert bool(rules.ARTIFACT.search(path)) == artifact


@pytest.mark.parametrize("company,email", [
    ("Microsoft MVP", None), ("Google Developer Expert", None), ("Google Developer Student Clubs", None),
    ("Amazonia Labs", None), ("ex-Google", None), (None, "a@alumni.ibm.com"),
])
def test_badges_and_alumni_are_not_vendor_employees(company, email):
    assert not rules.tool_vendor(CFG, "kay", company, email)


def test_the_stricter_threshold_is_only_for_gated_scores():
    gated = {"answers": {"uses_not_provides": {"noul": 0.5}}}
    assert rules.threshold(gated) == rules.FIT_THRESHOLD == 0.09
    for raw in ({"answers": {}}, {}, gated | {"requested": True}):  # two factors: the old rule
        assert rules.threshold(raw) == 0.35


def queue_one(env, hub, evidence_quote="r = Router(b)", logins=("u",)):
    hub.commits = [commit("ann", 1)]
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    db.save_repo(conn, {"full_name": "alice/gw", "description": "x", "stars": 1, "is_org": 0, "fork": 0,
                        "archived": 0, "pushed_at": rules.iso(now)})
    for n, login in enumerate(logins, 1):
        db.upsert_signal(conn, {"repo": "alice/gw", "login": login, "product": "router", "strength": "M",
                                "kind": "code", "ref": f"f{n}.py", "url": "u", "snippet": "r = Router(b)",
                                "updated_at": rules.iso(now)})
        conn.execute("INSERT INTO leads (id,token,login,repo,status,product,drex_fit,drex_raw,cost_usd) VALUES"
                     " (?,?,?,'alice/gw','drafted','search',0.7,'{\"source\":\"drex\"}',1)", (n, f"t{n}", login))
        conn.execute("INSERT INTO drafts (lead_id,channel,body,evidence) VALUES (?,'email','see https://c#L1',?)",
                     (n, json.dumps([{"id": "e1", "quote": evidence_quote, "url": "https://c#L1"}])))
    conn.commit()
    return conn


def test_rescore_keeps_the_product_the_draft_was_written_for(env, monkeypatch):
    queue_one(env, Hub(monkeypatch))
    monkeypatch.setenv("NACE_API_KEY", "test")
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.9))  # says "router" now
    run.main(["--rescore"])
    [lead] = rows(env, "SELECT status, product, drex_fit, cost_usd FROM leads")
    assert (lead["status"], lead["product"], lead["cost_usd"]) == ("drafted", "search", 1)
    assert lead["drex_fit"] == pytest.approx(0.729)


def test_rescore_pulls_a_draft_that_cites_a_declaration(env, monkeypatch):
    queue_one(env, Hub(monkeypatch), evidence_quote='group: Optional["Group"] = field(default=None)')
    monkeypatch.setenv("NACE_API_KEY", "test")
    monkeypatch.setattr(drex, "ask", lambda state: pytest.fail("no need to ask"))
    run.main(["--rescore"])
    [lead] = rows(env, "SELECT status, drex_fit, drex_raw FROM leads")
    assert (lead["status"], lead["drex_fit"]) == ("skipped", 0.7)
    assert json.loads(lead["drex_raw"]) == {"source": "drex", "skip_reason": "weak_evidence"}  # the answer is kept


def test_rescore_leaves_what_changes_under_it_and_what_fails(env, monkeypatch):
    conn = queue_one(env, Hub(monkeypatch), logins=("approved-meanwhile", "error", "edited", "rejected"))
    conn.execute("UPDATE drafts SET edited=1 WHERE lead_id=3")
    conn.execute("UPDATE leads SET status='rejected' WHERE id=4")
    conn.commit()
    monkeypatch.setenv("NACE_API_KEY", "test")
    monkeypatch.setattr(run, "drex_state", lambda repo, signals, topics, readme: signals[0]["login"])

    def ask(state):
        if state == "error":
            raise RuntimeError("Drex is down")
        web = db.connect(f"file:{env}/t.db")
        web.execute("UPDATE leads SET status='approved' WHERE id=1")
        web.commit()
        return answers(0.01)

    monkeypatch.setattr(drex, "ask", ask)
    run.main(["--rescore"])
    assert [(r["status"], r["drex_fit"]) for r in rows(env, "SELECT status, drex_fit FROM leads ORDER BY id")] == [
        ("approved", 0.7), ("drafted", 0.7), ("drafted", 0.7), ("rejected", 0.7)]


@pytest.mark.parametrize("argv,key", [(["--rescore"], None), (["--rescore", "--no-llm"], "test")])
def test_rescore_refuses_to_run_without_drex_or_as_a_dry_run(env, monkeypatch, argv, key):
    queue_one(env, Hub(monkeypatch))
    monkeypatch.delenv("NACE_API_KEY", raising=False)
    if key:
        monkeypatch.setenv("NACE_API_KEY", key)
    with pytest.raises(llm.Fatal):
        run.main(argv)
    assert rows(env, "SELECT status FROM leads") == [{"status": "drafted"}]
