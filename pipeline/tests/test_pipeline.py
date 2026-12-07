import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import db
import drex
import github
import llm
import rules
import run

NOW = datetime(2026, 12, 7, 12, tzinfo=timezone.utc)
CFG = rules.load_config()


def ago(days, now=NOW):
    return rules.iso(now - timedelta(days=days))


def repo(**kw):
    return {"full_name": "acme/app", "description": "LLM gateway", "stars": 10, "is_org": 0,
            "fork": 0, "archived": 0, "pushed_at": ago(1)} | kw


@pytest.fixture
def conn(tmp_path):
    return db.connect(f"file:{tmp_path}/t.db")


# --- filter ---

@pytest.mark.parametrize("meta,reason", [
    (repo(), None),
    (repo(fork=1), "fork"),
    (repo(archived=1), "archived"),
    (repo(pushed_at=ago(61)), "stale"),
    (repo(full_name="acme/rag-tutorial"), "negative"),
    (repo(description="Examples for the LLM course"), "negative"),
    (repo(full_name="acme/awesome-llm"), "negative"),
    (repo(description=None), None),
    (repo(full_name="acme/discourse-bot"), None),
    (repo(full_name="nace-ai/sdk"), "excluded_owner"),
    (repo(full_name="BerriAI/other"), "excluded_owner"),
])
def test_repo_filter(meta, reason):
    assert rules.repo_blocked(meta, CFG, NOW) == reason


def test_seed_repo_is_exempt_from_owner_exclusion():
    assert rules.repo_blocked(repo(full_name="BerriAI/litellm"), CFG, NOW, seed=True) is None


def test_bots():
    assert rules.is_bot("dependabot[bot]")
    assert rules.is_bot("renovate")
    assert rules.is_bot("copilot", "Bot")
    assert not rules.is_bot("alice", "User")
    assert not rules.is_bot("talbot")
    assert rules.is_bot("web-flow", "User")


def test_suppression_and_recent_contact(conn):
    conn.execute("INSERT INTO suppression VALUES ('mallory','login',NULL),('x@y.com','email',NULL),"
                 "('blocked.io','domain',NULL)")
    conn.execute("INSERT INTO people (login,email) VALUES ('old','same@corp.com'),('recent','r@corp.com')")
    conn.execute("INSERT INTO leads (token,login,repo,contacted_at) VALUES ('t1','old','a/b',?),('t2','recent','a/b',?)",
                 (ago(91), ago(10)))
    assert db.blocked(conn, "Mallory", None, NOW)
    assert db.blocked(conn, "bob", "X@Y.com", NOW)
    assert db.blocked(conn, "bob", "a@blocked.io", NOW)
    assert db.blocked(conn, "recent", None, NOW)
    assert db.blocked(conn, "alias", "R@corp.com", NOW)  # same person, other login
    assert not db.blocked(conn, "old", "same@corp.com", NOW)
    assert not db.blocked(conn, "bob", None, NOW)


# --- signal matching ---

@pytest.mark.parametrize("pattern,text,hit", [
    ("aml", "load config.yaml", False),
    ("aml", "run the AML check", True),
    ("Router(", "router = APIRouter()", False),
    ("Router(", "r = Router(model_list=m)", True),
    ("computer_20", '"type": "computer_20250124"', True),
    ("rate limit", "We hit Rate Limiting again", True),
    ("TypeSafe", "a typesafe wrapper", False),
    ('model="gpt-', "completion(model='gpt-5', messages=m)", True),
])
def test_pattern_matching(pattern, text, hit):
    assert bool(rules.find(pattern, text)) is hit


def test_dependency_matching():
    assert rules.dep_match("litellm", "litellm[proxy]>=1.0")
    assert rules.dep_match("llama-parse", "from llama_parse import LlamaParse")
    assert rules.dep_match("@typesafe-ai/sdk", '"@typesafe-ai/sdk": "^1.0"')
    assert not rules.dep_match("langchain", "langchain-openai==1")


def test_scan_pr_files_takes_added_lines_only_and_skips_own_package():
    files = [{"filename": "app/x.py", "patch":
              "@@ -1,2 +10,3 @@\n import os\n-r = Router(a)\n+import litellm\n+r = Router(b)"}]
    hit = rules.scan_files(CFG, files, own="someapp")
    assert (hit["product"], hit["strength"], hit["line"]) == ("router", "S", 11)
    hit = rules.scan_files(CFG, files, own="litellm")  # inside litellm itself `import litellm` means nothing
    assert (hit["strength"], hit["line"], hit["text"]) == ("M", 12, "r = Router(b)")
    assert rules.scan_files(CFG, [{"filename": "README.md", "patch": "@@ -0,0 +1 @@\n+Router(x)"}], "x") is None
    assert rules.scan_files(CFG, [{"filename": "bin.png"}], "x") is None


def test_scan_ignores_tests_and_ranks_code_above_config_files():
    patch = "@@ -0,0 +1 @@\n+r = Router(b)"
    for path in ("tests/unit/x.py", "pkg/test_x.py", "pkg/x_test.go", "web/x.spec.ts"):
        assert rules.scan_files(CFG, [{"filename": path, "patch": patch}], "x") is None
    agents = {"filename": "AGENTS.md", "status": "added"}
    assert rules.scan_files(CFG, [agents], "x")["product"] == "mcp"
    assert rules.scan_files(CFG, [agents | {"status": "modified"}], "x") is None
    assert rules.scan_files(CFG, [agents, {"filename": "z.py", "patch": patch}], "x")["product"] == "router"


def test_code_queries_cover_every_product_early():
    queries = rules.code_queries(CFG)
    assert {q["product"] for q in queries[:len(CFG["products"])]} == set(CFG["products"])


# --- grouping and score ---

def sig(**kw):
    return {"repo": "a/b", "kind": "code", "strength": "M", "product": "router", "updated_at": ago(30)} | kw


def test_group_and_score():
    signals = [sig(), sig(repo="a/c", kind="dependency", strength="S"), sig(kind="issue", strength="W", updated_at=ago(40))]
    g = rules.group(signals, {"a/b": ago(20), "a/c": ago(2)}, NOW)
    assert g["best"]["repo"] == "a/c"
    assert g["signal_sum"] == pytest.approx(1.9)
    assert g["freshness"] == 1.0
    assert rules.freshness(ago(7), NOW) == 1.0
    assert rules.freshness(ago(33.5), NOW) == pytest.approx(0.65)
    assert rules.freshness(ago(200), NOW) == 0.3
    assert rules.reach(0, 0, 0) < rules.reach(500, 20, 0) < rules.reach(500, 20, 1) <= 1.0
    assert rules.reach(None, None, 0) == rules.reach(0, 0, 0)


def test_channel():
    assert rules.channel(sig(kind="issue"), 500) == "github"
    assert rules.channel(sig(kind="issue"), 499) == "email"
    assert rules.channel(sig(kind="pr"), 9000) == "email"


def test_company_and_email():
    assert rules.usable_email("1+a@users.noreply.github.com") is None
    assert rules.usable_email(" A@Corp.IO ") == "a@corp.io"
    assert rules.usable_email(None) is None
    assert rules.company("@Acme ", "a@corp.io", "org") == "Acme"
    assert rules.company(None, "a@corp.io", "org") == "corp.io"
    assert rules.company("", "a@gmail.com", "org") == "org"


# --- Drex ---

def test_parse_drex_fixture():
    raw = json.loads((Path(__file__).parent / "fixtures/drex_response.json").read_text())
    result = drex.parse(raw, "drex")
    assert result["source"] == "drex"
    assert result["answers"]["product"]["choice"] == "router"
    assert result["answers"]["worth_contacting"]["noul"] == 0.93
    assert result["usage"]["input_tokens"] == 500
    assert drex.fit(result) == pytest.approx(0.84 * 0.93)


def test_unknown_choice_is_rejected():
    with pytest.raises(ValueError):
        drex.parse({"answers": {"product": {"choice": "pizza", "probabilities": {}},
                                "worth_contacting": {"noul": 1}}}, "drex")


def test_haiku_fallback_has_the_same_shape(monkeypatch):
    monkeypatch.delenv("NACE_API_KEY", raising=False)
    monkeypatch.setattr(llm, "chat", lambda model, prompt: json.dumps({
        "product": {"choice": "docs", "probabilities": {"docs": 0.8}}, "worth_contacting": {"noul": 0.5}}))
    result = drex.ask("state")
    assert result["source"] == "haiku-fallback"
    assert result["answers"]["product"]["confidence"] == 0.8
    assert drex.fit(result) == pytest.approx(0.4)


# --- templates and claims ---

def test_template_selection(conn):
    assert db.template(conn, "router", "email")["id"] == 1
    conn.execute("INSERT INTO templates (id,product,channel,name,prompt) VALUES (7,'router','email','r','p')")
    assert db.template(conn, "router", "email")["id"] == 7
    assert db.template(conn, "docs", "email")["id"] == 1
    assert db.template(conn, "router", "github")["id"] == 2
    conn.execute("UPDATE templates SET active=0 WHERE channel='email'")
    assert db.template(conn, "router", "email") is None


def test_check_draft():
    facts = {"latency": "median ~171 ms", "price": "$0.03 per 1M tokens"}
    evidence = [{"id": "e1", "line": 42, "quote": 'model="gpt-5"', "url": "https://github.com/a/b/blob/x/r.py#L42"}]
    link = "http://localhost:3000/r/ab12"
    body = f"Line 42 pins gpt-5. Drex answers in ~171 ms, fallback below 0.8. {link}"
    claims = [{"quote": "pins gpt-5", "source": "evidence:e1"}, {"quote": "~171 ms", "source": "fact:latency"},
              {"quote": "not in body", "source": "fact:latency"}, {"quote": "Drex", "source": "fact:made_up"},
              {"quote": "Drex", "source": "evidence:e9"}, "junk"]
    kept, problems = rules.check_draft(body, claims, evidence, facts, link, "email")
    assert [c["source"] for c in kept] == ["evidence:e1", "fact:latency"]
    assert problems == []
    _, problems = rules.check_draft(f"40% cheaper, #1 model. {link}", None, evidence, facts, link, "email")
    assert len(problems) == 2
    _, problems = rules.check_draft("no link here", [], evidence, facts, link, "email")
    assert len(problems) == 1
    assert rules.check_draft("no link here", [], evidence, facts, link, "github")[1] == []


def test_evidence_looks_past_signals_without_code(monkeypatch):
    def get(path, params=None, accept=None):
        name = "x.py" if "/pulls/4/" in path else "tests/test_x.py"
        return [{"filename": name, "blob_url": "https://github.com/a/b/blob/s/x.py", "patch": "@@ -0,0 +1 @@\n+r = Router(b)"}]

    monkeypatch.setattr(github, "get", get)
    monkeypatch.setattr(llm, "chat", lambda *a: pytest.fail("no sources, no model call"))
    signals = [sig(kind="pr", ref=f"#{n}", repo="a/b", url="u", snippet="s") for n in range(1, 5)]
    assert [s["file"] for s in run.sources_for(CFG, signals)] == ["x.py"]
    assert run.extract_evidence(CFG, "router", signals[:3]) == []


# --- rate limits ---

def test_rate_limit_wait():
    assert github.rate_wait(403, {"retry-after": "7"}, "", 100) == 7
    assert github.rate_wait(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "130"}, "", 100) == 31
    assert github.rate_wait(429, {}, "You have exceeded a secondary rate limit", 100) == 60
    assert github.rate_wait(403, {}, "Resource not accessible", 100) is None
    assert github.rate_wait(200, {}, "", 100) is None


# --- whole run, twice ---

class Fakes:
    """GitHub, Drex and OpenRouter with canned answers; counts model calls."""

    def __init__(self, monkeypatch, profile_email="alice@acme.io"):
        self.calls = []
        self.updated = rules.iso(datetime.now(timezone.utc) - timedelta(days=1))
        self.profile_email = profile_email
        self.draft_body = "Hi Alice, saw r = Router(model_list=m). {link}\nP.S. I'm working on a GTM project with Nace."
        monkeypatch.setattr(github, "get", self.get)
        monkeypatch.setattr(drex, "ask", self.drex)
        monkeypatch.setattr(llm, "chat", self.chat)
        monkeypatch.setenv("OPENROUTER_API_KEY", "test")

    def get(self, path, params=None, accept=None):
        if path == "/repos/BerriAI/litellm/issues":
            return [{"number": 5, "title": "Add router", "body": "", "updated_at": self.updated,
                     "html_url": "https://github.com/BerriAI/litellm/pull/5", "pull_request": {},
                     "user": {"login": "alice", "type": "User"}}]
        if path.endswith("/issues"):
            return []
        if path == "/repos/BerriAI/litellm/pulls/5/files":
            return [{"filename": "app.py", "blob_url": "https://github.com/BerriAI/litellm/blob/abc/app.py",
                     "patch": "@@ -0,0 +1 @@\n+r = Router(model_list=m)"}]
        if path == "/repos/BerriAI/litellm/pulls/5/commits":
            return [{"author": {"login": "bob"}, "commit": {"author": {"email": "bob@acme.io"}}},
                    {"author": {"login": "alice"}, "commit": {"author": {"email": "alice@dev.io"}}}]
        if path.startswith("/repos/") and path.count("/") == 3:
            full = path.removeprefix("/repos/")
            return {"full_name": full, "description": "gateway", "stargazers_count": 900, "fork": False,
                    "archived": False, "pushed_at": self.updated, "owner": {"type": "Organization"}}
        if path == "/users/alice":
            return {"login": "alice", "name": "Alice A", "email": self.profile_email, "company": None,
                    "blog": "", "twitter_username": None, "followers": 3}
        if path == "/users/alice/orgs":
            return []
        raise AssertionError(f"unexpected GitHub call {path}")

    def drex(self, state):
        self.calls.append("drex")
        llm.meter["cost"] += 0.001
        return drex.parse(json.loads((Path(__file__).parent / "fixtures/drex_response.json").read_text()), "drex")

    def chat(self, model, prompt):
        self.calls.append(model)
        llm.meter["cost"] += 0.002
        llm.meter["ms"] += 10
        if model == llm.HAIKU:
            return json.dumps({"evidence": [
                {"source": "s1", "quote": "r = Router(model_list=m)", "why_relevant": "routing"},
                {"source": "s1", "quote": "invented code", "why_relevant": "hallucinated"}]})
        link = prompt.split("LINK: ")[1].split()[0]
        body = self.draft_body.replace("{link}", link)
        return "```json\n" + json.dumps({"subject": "router", "body": body,
                                          "claims": [{"quote": "r = Router(model_list=m)", "source": "evidence:e1"}]}) + "\n```"


def rows(tmp_path, sql):
    return [dict(r) for r in db.connect(f"file:{tmp_path}/t.db").execute(sql)]


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setenv("DATABASE_URL", f"file:{tmp_path}/t.db")
    monkeypatch.delenv("PUBLIC_BASE_URL", raising=False)
    return tmp_path


def test_second_run_creates_nothing_and_calls_no_model(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    run.main(["--only", "seed"])
    assert fakes.calls == ["drex", llm.HAIKU, llm.SONNET]
    [lead] = rows(env, "SELECT * FROM leads")
    assert (lead["status"], lead["product"], lead["channel"]) == ("drafted", "router", "email")
    assert lead["cost_usd"] == pytest.approx(0.005)
    assert lead["latency_ms"] == 20
    assert lead["score"] == pytest.approx(0.6 * 0.84 * 0.93 * 1.0 * rules.reach(900, 3, 1))
    assert json.loads(lead["drex_raw"])["answers"]["worth_contacting"]["noul"] == 0.93
    [draft] = rows(env, "SELECT * FROM drafts")
    assert f"http://localhost:3000/r/{lead['token']}" in draft["body"]
    [evidence] = json.loads(draft["evidence"])
    assert (evidence["file"], evidence["line"]) == ("app.py", 1)
    assert evidence["url"] == "https://github.com/BerriAI/litellm/blob/abc/app.py#L1"
    assert draft["cost_usd"] == pytest.approx(0.002)

    fakes.calls.clear()
    run.main(["--only", "seed"])
    assert fakes.calls == []
    for table in ("signals", "leads", "drafts"):
        assert len(rows(env, f"SELECT * FROM {table}")) == 1
    runs = rows(env, "SELECT * FROM pipeline_runs ORDER BY id")
    assert json.loads(runs[0]["stats"])["drafted"] == 1
    assert json.loads(runs[1]["stats"])["signals"] == 0
    assert runs[0]["cost_usd"] == pytest.approx(0.005)
    assert runs[1]["cost_usd"] == 0


def test_no_llm_then_normal_run(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    monkeypatch.delenv("OPENROUTER_API_KEY")
    run.main(["--only", "seed", "--no-llm"])
    assert fakes.calls == []
    [lead] = rows(env, "SELECT * FROM leads")
    assert (lead["status"], lead["score"]) == ("new", None)
    assert rows(env, "SELECT * FROM people")[0]["company"] == "acme.io"
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    run.main(["--only", "seed"])
    assert rows(env, "SELECT status FROM leads") == [{"status": "drafted"}]


def test_commit_email_is_the_leads_own_and_bad_number_regenerates_once(env, monkeypatch):
    fakes = Fakes(monkeypatch, profile_email=None)
    fakes.draft_body = "40% cheaper {link}"
    run.main(["--only", "seed"])
    assert fakes.calls.count(llm.SONNET) == 2
    assert rows(env, "SELECT email, email_source FROM people") == [{"email": "alice@dev.io", "email_source": "commit"}]
    assert rows(env, "SELECT body FROM drafts")[0]["body"].startswith("40% cheaper")


def test_one_failing_lead_stays_new_and_keeps_its_cost(env, monkeypatch):
    fakes = Fakes(monkeypatch)

    def broken(model, prompt):
        llm.meter["cost"] += 0.002
        return "not json"

    monkeypatch.setattr(llm, "chat", broken)
    run.main(["--only", "seed"])
    [lead] = rows(env, "SELECT * FROM leads")
    assert lead["status"] == "new"
    assert lead["cost_usd"] == pytest.approx(0.003)
    stats = json.loads(rows(env, "SELECT stats FROM pipeline_runs")[0]["stats"])
    assert stats["errors"] == 1


def test_suppressed_email_never_reaches_a_model(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    db.connect(f"file:{env}/t.db").execute("INSERT INTO suppression VALUES ('acme.io','domain',NULL)").connection.commit()
    run.main(["--only", "seed"])
    assert fakes.calls == []
    [lead] = rows(env, "SELECT * FROM leads")
    assert lead["status"] == "skipped"
    assert json.loads(lead["drex_raw"])["skip_reason"] == "suppressed"


def test_fatal_error_is_recorded(env, monkeypatch):
    Fakes(monkeypatch)
    monkeypatch.delenv("OPENROUTER_API_KEY")
    with pytest.raises(llm.Fatal):
        run.main(["--only", "seed"])
    assert "OPENROUTER_API_KEY" in rows(env, "SELECT error FROM pipeline_runs")[0]["error"]
