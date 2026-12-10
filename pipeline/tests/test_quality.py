"""Lead selection: false signals, vendors, dead repositories, the "uses, not provides" gate, rescoring."""
import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import db
import drex
import github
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
    return {"kind": kind, "ref": ref, "snippet": snippet, "repo": "a/b", "url": None, "login": "a"}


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
    (stored("contributor", "a", "app.py:1\nfrom litellm import Router"), True),  # their own repository
    # a line of somebody else's files, handed to a contributor by an earlier analysis
    (stored("contributor", "bob", "app.py:1\nfrom litellm import Router") | {"login": "bob"}, False),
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
    for days, expected in ((59, True), (61, True), (89, True), (91, False)):
        assert rules.alive([commit("dependabot[bot]", 1), commit("ann", days)], now) == expected, days
    assert not rules.alive([commit(None, 1, "renovate[bot]")], now)
    assert rules.alive([commit(None, 1, "Ann Lee")], now)
    assert not rules.alive([], now)


def answers(uses, worth=0.9, product="router"):
    return drex.parse({"answers": {"product": {"choice": product, "probabilities": {product: 0.9}},
                                   "worth_contacting": {"noul": worth}, "uses_not_provides": {"noul": uses}}}, "drex")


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


@pytest.mark.parametrize("kind,requested", [("code", False), ("code", True), ("issue", False), ("issue", True)])
@pytest.mark.parametrize("uses,passes", [(0.01, False), (0.2, True)])  # 0.0081 and 0.162 against the one bar, 0.09
def test_the_gate_and_its_threshold_apply_to_everyone(monkeypatch, kind, requested, uses, passes):
    hub = Hub(monkeypatch)
    hub.commits = [commit("ann", 1)]
    monkeypatch.setattr(drex, "ask", lambda state: answers(uses))
    monkeypatch.setattr(drex, "ask_engines", lambda state: {"noul": 0.1})
    repo = {"full_name": "alice/gw", "description": "x", "stars": 1, "is_org": 0}
    signal = {"repo": "alice/gw", "login": "bob", "product": "router", "strength": "S", "kind": kind, "ref": "#5",
              "url": "u", "snippet": "r = Router(model_list=m)", "updated_at": rules.iso(datetime.now(timezone.utc))}
    result, fit, passed = run.judge(CFG, "bob", {"company": None, "email": None}, repo, [signal], requested,
                                    datetime.now(timezone.utc))
    assert (fit, passed) == (pytest.approx(0.81 * uses), passes)
    # the marks stay: the dashboard and drex.candidate() read them
    assert (result.get("requested", False), result.get("issue_author", False)) == (requested, kind == "issue")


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


def test_the_stricter_threshold_is_only_for_two_factor_scores():
    gated = {"answers": {"uses_not_provides": {"noul": 0.5}}}
    marks = ({"requested": True}, {"issue_author": True})
    for raw in (gated, *(gated | mark | {"gated": True} for mark in marks)):
        assert rules.threshold(raw) == rules.FIT_THRESHOLD == 0.09
    # stored before the gate existed, or before it counted for the marked ones
    for raw in ({"answers": {}}, {}, *(gated | mark for mark in marks)):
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


# --- evidence from where the thing is used ---

def test_usages_are_where_the_imported_names_are_called():
    code = ["from litellm import Router, completion as ask", "", "# Router is great", "def f():",
            "    return ask(model=m)", "r = Router(x)"]
    assert rules.usages(code, [("S", "litellm")]) == ([4, 5], True)
    assert rules.usages(code[:2], [("S", "litellm")]) == ([0], False)
    assert rules.usages(["import faiss", "i = faiss.IndexFlatL2(8)"], [("S", "faiss-cpu")]) == ([1], True)
    assert rules.usages(['import { T } from "@typesafe-ai/sdk"', "new T()"], [("S", "@typesafe-ai/sdk")]) == ([1], True)
    assert rules.usages(["from google.cloud import documentai", "documentai.Client()"],
                        [("S", "google-cloud-documentai")]) == ([1], True)
    assert rules.usages(["x = litellm_like()"], [("S", "litellm")]) == ([], False)
    for code in (["from litellm import (", "    Router,", ")", "Router(x)"],
                 ["from litellm import completion  # noqa: F401", "completion(m)"]):
        assert rules.usages(code, [("S", "litellm")]) == ([len(code) - 1], True)
    for code in (["import {", "  T,", '} from "@typesafe-ai/sdk"', "new T()"],
                 ['const { T } = require("@typesafe-ai/sdk")', "new T()"]):
        assert rules.usages(code, [("S", "@typesafe-ai/sdk")]) == ([len(code) - 1], True)
    assert rules.usages(["import litellm", "x" * 600 + " litellm.completion()"], [("S", "litellm")]) == ([0], False)


def test_what_to_look_for_comes_from_the_signal_line():
    dependency = {"kind": "dependency", "ref": "pyproject.toml", "snippet": '"litellm>=1",', "product": "router"}
    assert rules.wanted(CFG, [dependency]) == [("S", "litellm")]
    star = {"kind": "stargazer", "ref": "o/r", "snippet": "starred", "product": "router"}
    assert ("S", "litellm") in rules.wanted(CFG, [star])


@pytest.mark.parametrize("line", ['completion(api_key="abcdef1234567890")', "KEY = 'sk-proj-abcdefghijklmnop'",
                                  '"password": "hunter2hunter2",', "client(AKIAABCDEFGHIJKLMNOP)",
                                  'API_KEY = os.getenv("K", "abcdef1234567890abcdef")',
                                  'headers = {"Authorization": "Bearer abcdef1234567890abcdef"}',
                                  "login(hf_abcdefghijklmnop)", 'url = "postgres://bob:hunter2@db/x"',
                                  "stripe(sk_live_abcdefghijklmnop)", "t = tvly-abcdefghijklmnop"])
def test_keys_in_public_code_are_not_passed_on(line):
    assert "<redacted>" in rules.redact(line)
    assert not re.search("abcdef|hunter2|ABCDEF", rules.redact(line))


def test_ordinary_code_is_not_redacted():
    for line in ('completion(model="gpt-4o", max_tokens=100)', "key = os.environ['OPENAI_API_KEY']",
                 'completion(model="claude-sonnet-4-5-20250929", max_tokens=9)', 'url = "https://host:8080/v1"'):
        assert rules.redact(line) == line


DEPENDENCY = {"repo": "a/b", "kind": "dependency", "ref": "requirements.txt", "snippet": "litellm", "product": "router",
              "strength": "S", "url": "u"}
USING = {"requirements.txt": "litellm\n", "svc/worker.py": "from litellm import completion\n\ncompletion(model=m)\n"
         'completion(api_key="sk-abcdefghijklmnop")\n',
         "tests/test_x.py": "from litellm import completion\ncompletion()\n", "other.py": "print(1)\n"}


def picks(monkeypatch, *quotes):
    """Haiku that quotes the first of `quotes` present in the sources it is shown; records the prompts."""
    prompts = []

    def chat(model, prompt):
        prompts.append(prompt)
        found = next((q for q in quotes if q in prompt.split("SOURCE s1", 1)[1]), None)
        return json.dumps({"evidence": [{"source": "s1", "quote": found}] if found else []})

    monkeypatch.setattr(llm, "chat", chat)
    return prompts


def test_evidence_comes_from_the_file_that_uses_the_package(monkeypatch):
    Hub(monkeypatch).files = {"a/b": USING}
    monkeypatch.setattr(run, "dossier_of", lambda *a: None)  # this is the search without it
    prompts = picks(monkeypatch, "completion(model=m)")
    [found] = run.extract_evidence(CFG, "router", [DEPENDENCY])
    assert (found["file"], found["line"], found["repo"]) == ("svc/worker.py", 3, "a/b")
    assert found["url"] == "https://github.com/a/b/blob/s/svc/worker.py#L3"
    assert len(prompts) == 1 and "tests/test_x.py" not in prompts[0]
    assert "sk-abcdefghijklmnop" not in prompts[0] and "<redacted>" in prompts[0]
    picks(monkeypatch, 'completion(api_key="<redacted>")')  # a line with a hidden key is never quoted
    assert [e["file"] for e in run.extract_evidence(CFG, "router", [DEPENDENCY])] == []


@pytest.mark.parametrize("archive", [None, b"not a tarball", "403", "nothing uses it"])
def test_evidence_falls_back_when_the_usages_cannot_be_read(monkeypatch, archive):
    hub = Hub(monkeypatch)
    hub.files = {"a/b": USING if archive != "nothing uses it" else {"requirements.txt": "litellm\n"}}
    if archive in (None, b"not a tarball"):
        monkeypatch.setattr(run.github, "tarball", lambda name: archive)
    if archive == "403":
        def limited(name):
            raise http_error(403)
        monkeypatch.setattr(run.github, "tarball", limited)
    picks(monkeypatch, "completion(model=m)", "litellm")
    [found] = run.extract_evidence(CFG, "router", [DEPENDENCY])
    assert found["file"] == "requirements.txt" and "repo" not in found


@pytest.mark.parametrize("first", ['{"evidence": []}', "I cannot help with that", '{"evidence": null}', ""])
def test_evidence_falls_back_when_the_model_gives_nothing_for_the_usages(monkeypatch, first):
    Hub(monkeypatch).files = {"a/b": USING}
    monkeypatch.setattr(run, "dossier_of", lambda *a: None)
    replies = [first, json.dumps({"evidence": [{"source": "s1", "quote": "litellm"}]})]
    monkeypatch.setattr(llm, "chat", lambda *a: replies.pop(0))
    [found] = run.extract_evidence(CFG, "router", [DEPENDENCY])
    assert found["file"] == "requirements.txt" and replies == []


@pytest.mark.parametrize("kind", ["pr", "issue"])
def test_the_authors_own_diff_or_issue_stays_the_source(monkeypatch, kind):
    monkeypatch.setattr(run.github, "tarball", lambda name: pytest.fail("their own text is the source"))
    own = DEPENDENCY | {"kind": kind, "ref": "#1"}
    assert run.usage_sources(CFG, [own, DEPENDENCY | {"kind": "contributor", "snippet": "a.py:1\nimport litellm"}]) == []


def test_every_catalog_pattern_survives_the_word_check():
    for spec in CFG["products"].values():
        for level, key in (("S", "strong"), ("M", "medium")):
            for pattern in spec.get(key, []):
                assert rules.needles([(level, pattern)]) != {""}
    assert rules.needles([("S", "browser-use"), ("S", "@typesafe-ai/sdk")]) == {"browser", "typesafe"}


def test_an_unfinished_import_is_not_quoted(monkeypatch):
    Hub(monkeypatch).files = {"a/b": {"w.py": "from litellm import (\n    completion,\n)\ncompletion(m)\n"}}
    [source] = run.usage_sources(CFG, [DEPENDENCY])
    assert [text for _, text in source["lines"]] == ["    completion,", ")", "completion(m)"]


def test_the_draft_writer_may_not_claim_nace_numbers_as_its_own(monkeypatch):
    prompts = []
    monkeypatch.setattr(llm, "chat", lambda model, prompt: prompts.append(prompt) or '{"body": ""}')
    run.write_draft("m", {"prompt": "p"}, "drex", "email", {"name": "A", "login": "a"}, [], "https://l")
    assert "never present them as something the sender measured or saw" in prompts[0]


def test_a_huge_download_is_given_up(monkeypatch):
    transport = httpx.MockTransport(lambda request: httpx.Response(200, content=b"x" * 100))
    monkeypatch.setattr(github, "client", lambda: httpx.Client(transport=transport, base_url="https://api.github.com"))
    assert github.tarball.__wrapped__("a/b") == b"x" * 100
    monkeypatch.setattr(github, "MAX_TARBALL", 10)
    assert github.tarball.__wrapped__("a/b") is None


def test_a_letter_about_repository_code_does_not_call_it_theirs(env, monkeypatch):
    hub = Hub(monkeypatch)
    hub.commits = [commit("bob", 1)]
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    db.save_repo(conn, {"full_name": "alice/gw", "description": "x", "stars": 1, "is_org": 1, "fork": 0,
                        "archived": 0, "pushed_at": rules.iso(now)})
    db.upsert_signal(conn, {"repo": "alice/gw", "login": "bob", "product": "router", "strength": "S",
                            "kind": "dependency", "ref": "requirements.txt", "url": "u", "snippet": "litellm",
                            "updated_at": rules.iso(now)})
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.9))
    [item], _ = run.build_leads(conn, set(), set(), now)
    assert run.process_lead(conn, CFG, *item, now) == "drafted"
    assert 'never "your code"' in hub.prompt
    assert "blob/s/app/llm.py#L2" in rows(env, "SELECT evidence FROM drafts")[0]["evidence"]


def test_database_select_is_not_a_choice_signal():
    cfg = rules.load_config()
    for line in ('query := db.WithContext(ctx).Select("id")', "const rows = await supabase.from('t').select()",
                 "stmt = select(User).where(User.id == 1)"):
        assert not rules.match_line(cfg, "internal/dao/file.go", line), line


@pytest.mark.parametrize("topics,readme,expected", [
    (["local-first"], "", True),
    ([], "# notes\n100% local assistant, your notes never leave your machine.", True),
    ([], "Works offline, no cloud needed.", True),
    ([], "# api\nRun locally with docker compose, then call the hosted API.", False),  # a setup step, not the pitch
    ([], "x" * 3000 + " fully local", False),  # only the opening of the README counts
    (["llm", "agents"], "An agent that triages issues with a cloud model.", False),
    (None, None, False),
])
def test_local_only_projects_are_not_offered_a_cloud_api(topics, readme, expected):
    assert rules.local_only(topics, readme) is expected


# a letter as the writer answered it for the open weights prompt
OPEN_LETTER = ("Hi bob, in alice/gw: {code}\nDrex 2.0 has open weights (nace-ai/drex-v2.0) and picks among the options"
               " you give it.\nThe weights on Hugging Face: {link}\nIf you'd rather not hear from me, just say so.\n"
               "P.S. Not from Nace \u2014 just doing a test project for a role there.")


def local_lead(env, monkeypatch, product, topics=("local-first",), uses=0.9, requested=False, template=None):
    hub = Hub(monkeypatch)
    hub.commits = [commit("bob", 1)]
    hub.draft_body = OPEN_LETTER
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    db.save_repo(conn, {"full_name": "alice/gw", "description": "x", "stars": 1, "is_org": 1, "fork": 0,
                        "archived": 0, "pushed_at": rules.iso(now)})
    db.upsert_signal(conn, {"repo": "alice/gw", "login": "bob", "product": "drex", "strength": "S",
                            "kind": "dependency", "ref": "requirements.txt", "url": "u", "snippet": "litellm",
                            "updated_at": rules.iso(now)})
    monkeypatch.setattr(run, "about", lambda full_name: (list(topics), ""))
    monkeypatch.setattr(db, "requested", lambda conn, login: requested)
    if template:
        conn.execute("INSERT INTO templates (id,product,channel,name,prompt) VALUES (9,'drex_open','email','n',?)",
                     (template,))
        conn.commit()
    monkeypatch.setattr(drex, "ask", lambda state: answers(uses, product=product))
    [item], _ = run.build_leads(conn, set(), set(), now)
    status = run.process_lead(conn, CFG, *item, now)
    [lead] = rows(env, "SELECT status, product, drex_raw FROM leads")
    return hub, status, lead["product"], json.loads(lead["drex_raw"])


def test_a_local_project_with_a_choice_task_is_offered_the_open_weights(env, monkeypatch):
    hub, status, product, raw = local_lead(env, monkeypatch, "drex")
    assert (status, product, raw["local_only"]) == ("drafted", "drex_open", True)
    assert raw["answers"]["product"]["choice"] == "drex"  # what Drex said stays as it said it
    [draft] = rows(env, "SELECT body, template_id FROM drafts")
    assert "open weights" in draft["body"] and "/r/" in draft["body"] and draft["template_id"] is None
    assert 'call the product "Drex 2.0 (open weights)"' in hub.prompt
    facts = hub.prompt.split("\n\nFACTS:\n")[1].split("\n\nReply with JSON")[0]
    assert [line.split(":")[0] for line in facts.splitlines()] == ["open_weights", "confidence"]
    assert "$5" not in hub.prompt and "has used Nace Drex" not in hub.prompt
    assert "State no experience with any product" in hub.prompt


def test_the_queued_open_weights_letter_can_be_written_again(env, monkeypatch):
    hub, *_ = local_lead(env, monkeypatch, "drex")
    hub.prompt = ""
    run.main(["--redraft"])
    assert len(rows(env, "SELECT * FROM drafts")) == 2
    assert "open_weights:" in hub.prompt and "free_credits:" not in hub.prompt


@pytest.mark.parametrize("product", ["docs", "search", "router", "finance", "browser"])
def test_a_local_project_with_any_other_task_is_skipped(env, monkeypatch, product):
    _, status, stored, raw = local_lead(env, monkeypatch, product)
    assert (status, stored, raw["skip_reason"]) == ("skipped", None, "local_only")
    assert raw["answers"]["product"]["choice"] == product
    assert rows(env, "SELECT drex_fit FROM leads") == [{"drex_fit": None}]
    assert not rows(env, "SELECT * FROM drafts")


def test_a_project_that_is_not_local_gets_the_usual_letter(env, monkeypatch):
    hub, status, product, raw = local_lead(env, monkeypatch, "drex", topics=())
    assert (status, product) == ("drafted", "drex")
    assert "local_only" not in raw and "free_credits:" in hub.prompt


def test_a_requested_repository_gets_the_usual_letter_even_when_local(env, monkeypatch):
    hub, status, product, raw = local_lead(env, monkeypatch, "drex", requested=True)
    assert (status, product) == ("drafted", "drex") and "local_only" not in raw


def test_an_open_weights_template_from_the_dashboard_is_used(env, monkeypatch):
    hub, *_ = local_lead(env, monkeypatch, "drex", template="MY OWN PROMPT")
    assert hub.prompt.startswith("MY OWN PROMPT") and "free_credits:" not in hub.prompt
    assert rows(env, "SELECT template_id FROM drafts") == [{"template_id": 9}]


def test_a_local_tool_is_not_offered_to_maintainers_as_an_engine(env, monkeypatch):
    _, status, _, raw = local_lead(env, monkeypatch, "drex", uses=0.01)
    assert status == "skipped" and "group" not in raw and "accepts_engines" not in raw["answers"]


@pytest.mark.parametrize("before,after", [("drex", "skipped"), ("drex_open", "drafted")])
def test_rescore_keeps_no_cloud_letter_to_a_local_project(env, monkeypatch, before, after):
    local_lead(env, monkeypatch, "drex")
    conn = db.connect(f"file:{env}/t.db")
    conn.execute("UPDATE leads SET product=?", (before,))
    conn.commit()
    monkeypatch.setenv("NACE_API_KEY", "test")
    run.main(["--rescore"])
    assert rows(env, "SELECT status FROM leads") == [{"status": after}]


@pytest.mark.parametrize("product,uses,kind,passes", [
    ("none", 0.8, "dependency", True),    # Drex sees no task: a Jev user has one
    ("drex", 0.8, "dependency", True),    # below the bar, same
    ("none", 0.2, "dependency", False),   # a tool built on Jev is not a client
    ("none", 0.8, "issue", False),        # an issue author is judged by what they wrote
])
def test_a_jev_user_passes_whatever_drex_says(monkeypatch, product, uses, kind, passes):
    hub = Hub(monkeypatch)
    hub.commits = [commit("ann", 1)]
    monkeypatch.setattr(drex, "ask", lambda state: answers(uses, worth=0.05, product=product))
    monkeypatch.setattr(drex, "ask_engines", lambda state: {"noul": 0.1})
    repo = {"full_name": "alice/gw", "description": "x", "stars": 1, "is_org": 0}
    signal = {"repo": "alice/gw", "login": "bob", "product": "drex", "strength": "S", "kind": kind,
              "ref": "package.json", "url": "https://github.com/alice/gw/blob/s/package.json",
              "snippet": '"@typesafe-ai/sdk": "^0.7.0",', "updated_at": rules.iso(datetime.now(timezone.utc))}
    result, fit, passed = run.judge(CFG, "bob", {"company": None, "email": None}, repo, [signal], False,
                                    datetime.now(timezone.utc))
    assert passed == passes
    if passes:
        assert result["answers"]["product"]["choice"] == "drex" and result["drex_product"] == product
        assert fit == pytest.approx(drex.fit(result))  # scored as the product it now has


@pytest.mark.parametrize("snippet,local", [('"@typesafe-ai/sdk": "^0.7.0",', False), ('"litellm": "^1.0.0",', True)])
def test_a_jev_user_is_not_local_only(monkeypatch, snippet, local):
    hub = Hub(monkeypatch)
    hub.commits = [commit("ann", 1)]
    monkeypatch.setattr(run, "about", lambda full_name: (["local-first"], ""))
    monkeypatch.setattr(drex, "ask", lambda state: answers(0.8, product="router"))
    monkeypatch.setattr(drex, "ask_engines", lambda state: {"noul": 0.1})
    repo = {"full_name": "alice/gw", "description": "x", "stars": 1, "is_org": 0}
    signal = {"repo": "alice/gw", "login": "bob", "product": "drex", "strength": "S", "kind": "dependency",
              "ref": "package.json", "url": "https://github.com/alice/gw/blob/s/package.json",
              "snippet": snippet, "updated_at": rules.iso(datetime.now(timezone.utc))}
    result, _, _ = run.judge(CFG, "bob", {"company": None, "email": None}, repo, [signal], False,
                             datetime.now(timezone.utc))
    # a Jev user calls a cloud API, whatever the README says
    assert ("local_only" in result, result.get("skip_reason") == "local_only") == (local, local)
