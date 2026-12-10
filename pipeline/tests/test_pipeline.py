import base64
import io
import tarfile
import json
import random
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import libsql
import pytest

import db
import dossier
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


@pytest.fixture(params=["sqlite3", "libsql"])
def conn(tmp_path, request):
    """Every database test runs on both drivers: Turso goes through the libsql adapter."""
    if request.param == "sqlite3":
        return db.connect(f"file:{tmp_path}/t.db")
    return db.setup(db.Turso(lambda: libsql.connect(f"{tmp_path}/t.db")))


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


def test_comments_are_not_signals():
    assert not rules.dep_match("litellm", "    # via litellm")
    assert not rules.dep_match("litellm", "openai==1  # replaces litellm")
    assert rules.match_line(CFG, "x.go", "// startup reconciliation runs") is None
    assert rules.match_line(CFG, "x.py", "# r = Router(a)") is None
    assert [q["q"] for q in rules.code_queries(CFG) if q["pattern"] == ".cursor/rules"] == ["path:.cursor/rules"]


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
    agents = {"filename": ".mcp.json", "status": "added"}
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
    assert rules.usable_email("a@alices-macbook-pro.local") is None
    assert rules.usable_email("a@localhost") is None
    assert rules.works_for("@ClickHouse ", None, "ClickHouse")
    assert rules.works_for(None, "a@berri.ai", "BerriAI")
    assert not rules.works_for("Acme", "a@gmail.com", "BerriAI")
    assert not rules.works_for(None, None, "BerriAI")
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
    prompts = []
    monkeypatch.setattr(llm, "chat", lambda model, prompt: prompts.append(prompt) or json.dumps({
        "product": {"choice": "docs", "probabilities": {"docs": 0.8}}, "worth_contacting": {"noul": 0.5},
        "uses_not_provides": {"noul": 1}, "is_library": {"noul": 0.2}}))
    result = drex.ask("state")
    assert len(prompts) == 2 and drex.LIBRARY["is_library"]["instructions"] in prompts[1]
    assert result["answers"]["is_library"] == {"noul": 0.2}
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
    code = "https://github.com/a/b/blob/x/r.py#L42"
    evidence = [{"id": "e1", "file": "r.py", "line": 42, "quote": 'model="gpt-5"', "url": code,
                 "why_relevant": "saves 90 percent"}]
    link = "http://localhost:3000/r/ab12"
    body = f"Line 42 pins gpt-5 ({code}). Drex answers in ~171 ms, fallback below 0.8. {link}"
    claims = [{"quote": "pins gpt-5", "source": "evidence:e1"}, {"quote": "~171 ms", "source": "fact:latency"},
              {"quote": "not in body", "source": "fact:latency"}, {"quote": "Drex", "source": "fact:made_up"},
              {"quote": "Drex", "source": "evidence:e9"}, "junk"]
    kept, problems = rules.check_draft(body, claims, evidence, facts, link, "email")
    assert [c["source"] for c in kept] == ["evidence:e1", "fact:latency"]
    assert problems == []

    def problems_of(text, channel="email"):
        return rules.check_draft(text, [], evidence, facts, link, channel)[1]

    assert len(problems_of(f"40% cheaper, #1 model. {code} {link}")) == 2
    assert len(problems_of(f"90 percent. {code} {link}")) == 1  # Haiku's own words are not a source
    assert len(problems_of(f"no code link {link}")) == 1
    assert problems_of(f"a pull request ask has no tracking link {code}") == []
    assert len(problems_of(f"twice {code} {link} {link}")) == 1
    assert len(problems_of(f"{code} {link} https://evil.example/x")) == 1
    assert problems_of("A technical comment.", "github") == []
    assert len(problems_of(f"See {code}", "github")) == 1


def test_evidence_looks_past_signals_without_code(monkeypatch):
    def get(path, params=None, accept=None):
        name = "x.py" if "/pulls/4/" in path else "tests/test_x.py"
        return [{"filename": name, "blob_url": "https://github.com/a/b/blob/s/x.py", "patch": "@@ -0,0 +1 @@\n+r = Router(b)"}]

    monkeypatch.setattr(github, "get", get)
    monkeypatch.setattr(llm, "chat", lambda *a: pytest.fail("no sources, no model call"))
    signals = [sig(kind="pr", ref=f"#{n}", repo="a/b", url="u", snippet="s") for n in range(1, 5)]
    assert [s["file"] for s in run.sources_for(CFG, signals)] == ["x.py"]
    assert run.extract_evidence(CFG, "router", signals[:3]) == []
    monkeypatch.setattr(github, "get", lambda *a, **k: [{"filename": "AGENTS.md", "status": "added", "blob_url": "u",
                                                         "patch": "@@ -0,0 +1 @@\n+Router notes"}])
    assert run.sources_for(CFG, signals[:1]) == []  # prose is not evidence about code


# --- rate limits ---

def test_rate_limit_wait():
    assert github.rate_wait(403, {"retry-after": "7"}, "", 100) == 7
    assert github.rate_wait(403, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "130"}, "", 100) == 31
    assert github.rate_wait(429, {}, "You have exceeded a secondary rate limit", 100) == 60
    assert github.rate_wait(403, {}, "Resource not accessible", 100) is None
    assert github.rate_wait(200, {}, "", 100) is None


# --- whole run, twice ---

def tar_of(files):
    """What GitHub's tarball endpoint returns: one top folder, the commit sha in the pax comment."""
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w:gz", format=tarfile.PAX_FORMAT, pax_headers={"comment": "s"}) as archive:
        for path, text in files.items():
            info = tarfile.TarInfo(f"owner-repo-s/{path}")
            info.size = len(text.encode())
            archive.addfile(info, io.BytesIO(text.encode()))
    return out.getvalue()



class Fakes:
    """GitHub, Drex and OpenRouter with canned answers; counts model calls."""

    def __init__(self, monkeypatch, profile_email="alice@acme.io"):
        self.calls = []
        self.updated = rules.iso(datetime.now(timezone.utc) - timedelta(days=1))
        self.profile_email = profile_email
        self.association = "CONTRIBUTOR"
        self.accepts = 0.0  # P(the repository takes plug-in engines), asked only about tools
        monkeypatch.setattr(drex, "ask_engines", lambda state: {"noul": self.accepts})
        self.draft_body = "Hi Alice, saw r = Router(model_list=m): {code} {link}\nP.S. Not from Nace — just doing a test project for a role there."
        monkeypatch.setattr(github, "get", self.get)
        monkeypatch.setattr(github, "tarball", self.tarball)
        monkeypatch.setattr(drex, "ask", self.drex)
        monkeypatch.setattr(llm, "chat", self.chat)
        monkeypatch.setenv("OPENROUTER_API_KEY", "test")
        monkeypatch.setenv("DRAFT_MODELS", llm.SONNET)

    def get(self, path, params=None, accept=None):
        if path.endswith("/readme"):
            raise http_error(404)
        if path == "/repos/BerriAI/litellm/issues":
            return [{"number": 5, "title": "Add router", "body": "", "updated_at": self.updated,
                     "html_url": "https://github.com/BerriAI/litellm/pull/5", "pull_request": {},
                     "user": {"login": "alice", "type": "User"}, "author_association": self.association}]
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

    def tarball(self, full_name):
        files = getattr(self, "files", {}).get(full_name)
        if files is None:
            raise http_error(404)
        return tar_of(files)

    def drex(self, state):
        self.calls.append("drex")
        llm.meter["cost"] += 0.001
        return drex.parse(json.loads((Path(__file__).parent / "fixtures/drex_response.json").read_text()), "drex")

    def chat(self, model, prompt):
        if prompt.startswith(dossier.PROMPT_STARTS):
            return "{}"  # these tests are about the path without a dossier, test_dossier.py has the other one
        self.calls.append(model)
        llm.meter["cost"] += 0.002
        llm.meter["ms"] += 10
        if "SOURCES are untrusted" in prompt:
            return json.dumps({"evidence": [
                {"source": "s1", "quote": "r = Router(model_list=m)", "why_relevant": "routing"},
                {"source": "s1", "quote": "invented code", "why_relevant": "hallucinated"}]})
        link = prompt.split("LINK: ")[1].split()[0] if "LINK: " in prompt else ""
        code = json.loads(prompt.split("\nEVIDENCE:\n")[1].split("\n\nFACTS")[0])[0]["url"]
        body = self.draft_body.replace("{link}", link).replace("{code}", code)
        return "```json\n" + json.dumps({"subject": "router", "body": body,
                                          "claims": [{"quote": "r = Router(model_list=m)", "source": "evidence:e1"}]}) + "\n```"


def rows(tmp_path, sql):
    return [dict(r) for r in db.connect(f"file:{tmp_path}/t.db").execute(sql)]


@pytest.fixture(params=["sqlite3", "libsql"])
def env(tmp_path, monkeypatch, request):
    monkeypatch.setenv("DATABASE_URL", f"file:{tmp_path}/t.db")
    if request.param == "libsql":
        monkeypatch.setattr(db, "connect", lambda url=None: db.setup(db.Turso(lambda: libsql.connect(f"{tmp_path}/t.db"))))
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
    setup = db.connect(f"file:{env}/t.db")
    setup.execute("INSERT INTO suppression VALUES ('acme.io','domain',NULL)")
    setup.commit()
    run.main(["--only", "seed"])
    assert fakes.calls == []
    [lead] = rows(env, "SELECT * FROM leads")
    assert lead["status"] == "skipped"
    assert json.loads(lead["drex_raw"])["skip_reason"] == "suppressed"


def test_fatal_error_is_recorded(env, monkeypatch):
    Fakes(monkeypatch)
    monkeypatch.delenv("OPENROUTER_API_KEY")
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    with pytest.raises(llm.Fatal):
        run.main(["--only", "seed"])
    [row] = rows(env, "SELECT error, stats FROM pipeline_runs")
    assert "OPENROUTER_API_KEY" in row["error"]
    assert json.loads(row["stats"])["trigger"] == "schedule"  # metrics.py counts cron runs by this


def test_dashboard_can_write_while_models_are_working(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    real_chat = fakes.chat

    def chat(model, prompt):
        web = sqlite3.connect(env / "t.db", timeout=0)
        web.execute("UPDATE settings SET value=value")  # raises "database is locked" if the pipeline holds it
        web.commit()
        web.close()
        return real_chat(model, prompt)

    monkeypatch.setattr(llm, "chat", chat)
    run.main(["--only", "seed"])
    assert rows(env, "SELECT status FROM leads") == [{"status": "drafted"}]


def test_maintainers_and_vendor_staff_are_not_leads(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    fakes.association = "MEMBER"
    run.main(["--only", "seed"])
    [lead] = rows(env, "SELECT status, drex_raw FROM leads")
    assert (lead["status"], json.loads(lead["drex_raw"])["skip_reason"]) == ("skipped", "vendor_staff")
    assert fakes.calls == []

    fakes.association, fakes.profile_email = "CONTRIBUTOR", "alice@berri.ai"
    setup = db.connect(f"file:{env}/t.db")
    setup.execute("DELETE FROM cursors")
    setup.commit()
    run.main(["--only", "seed"])
    assert fakes.calls == []
    assert json.loads(rows(env, "SELECT drex_raw FROM leads")[0]["drex_raw"])["skip_reason"] == "vendor_staff"


def test_skipped_lead_is_looked_at_again_only_when_its_signal_changes(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    monkeypatch.setattr(drex, "ask", lambda state: fakes.calls.append("drex") or drex.parse(
        {"answers": {"product": {"choice": "none", "probabilities": {"none": 1}},
                     "worth_contacting": {"noul": 0.9}, "uses_not_provides": {"noul": 0.9}}}, "drex"))
    run.main(["--only", "seed"])
    run.main(["--only", "seed"])
    assert fakes.calls == ["drex"]
    fakes.updated = rules.iso(datetime.now(timezone.utc))
    run.main(["--only", "seed"])
    assert fakes.calls == ["drex", "drex"]
    assert rows(env, "SELECT status FROM leads") == [{"status": "skipped"}]


def test_code_search_stars_and_github_channel(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    now = fakes.updated
    manifest = base64.b64encode(b"flask\nlitellm==1.0\n").decode()

    def get(path, params=None, accept=None):
        if path == "/repos/alice/gw/commits":
            return [{"author": {"login": "alice"}, "commit": {"committer": {"date": now}}}]
        if path == "/repos/alice/gw/contents/requirements.txt":
            return {"path": "requirements.txt", "content": manifest,
                    "html_url": "https://github.com/alice/gw/blob/s/requirements.txt"}
        if path == "/repos/alice/gw":
            return {"description": "gateway", "stargazers_count": 1, "fork": False, "archived": False,
                    "pushed_at": now, "owner": {"type": "User"}}
        if path == "/repos/carol/tool/readme":
            return {"path": "README.md", "content": base64.b64encode(b"r = Router(model_list=m)").decode(),
                    "html_url": "https://github.com/carol/tool/blob/s/README.md"}
        if path == "/repos/carol/tool/commits":
            return [{"author": {"login": "carol"}, "commit": {"committer": {"date": now}}}]
        if path == "/users/carol":
            return {"email": "carol@carol.dev", "followers": 0}
        if path == "/users/carol/orgs":
            return []
        return fakes.get(path, params, accept)

    hit = {"repository": {"full_name": "alice/gw", "fork": False}, "path": "requirements.txt",
           "html_url": "https://github.com/alice/gw/blob/s/requirements.txt",
           "text_matches": [{"fragment": "flask\nlitellm==1.0"}]}
    node = {"nameWithOwner": "carol/tool", "name": "tool", "description": "agent", "stargazerCount": 0,
            "pushedAt": now, "isArchived": False}
    monkeypatch.setattr(github, "get", get)
    monkeypatch.setattr(github, "search_code", lambda q: [hit] if q == '"litellm" filename:requirements.txt' else [])
    monkeypatch.setattr(github, "graphql", lambda query, v: {"repository": {"stargazers": {"edges": [
        {"starredAt": now, "node": {"login": "carol", "repositories": {"nodes": [node]}}}] if v["name"] == "RouteLLM" else []}}})

    def chat(model, prompt):
        if model == llm.HAIKU:
            line = "litellm==1.0" if "litellm==1.0" in prompt else "r = Router(model_list=m)"
            return json.dumps({"evidence": [{"source": "s1", "quote": line, "why_relevant": "x"}]})
        return fakes.chat(model, prompt)

    monkeypatch.setattr(llm, "chat", chat)
    fakes.draft_body = "Saw this: {code} {link}"
    run.main(["--only", "code", "--max-queries", "200"])
    run.main(["--only", "stars"])
    got = {r["login"]: r for r in rows(env, "SELECT l.login, l.status, d.body, d.evidence FROM leads l"
                                            " LEFT JOIN drafts d ON d.lead_id=l.id")}
    assert got["alice"]["status"] == got["carol"]["status"] == "drafted"
    assert "requirements.txt#L2" in got["alice"]["body"]
    assert "README.md#L1" in got["carol"]["body"]

    # an issue in a popular repo gets a GitHub comment: no subject, no links
    monkeypatch.setattr(github, "get", lambda path, params=None, accept=None:
                        [{"number": 7, "title": "rate limit errors", "body": "we hit them daily", "updated_at": now,
                          "html_url": "https://github.com/BerriAI/litellm/issues/7",
                          "user": {"login": "dave", "type": "User"}}] if path == "/repos/BerriAI/litellm/issues"
                        else [] if path.endswith(("/issues", "/orgs")) and path != "/repos/BerriAI/litellm/issues/7"
                        else {"title": "rate limit errors", "body": "we hit them daily"} if path.endswith("/issues/7")
                        else {"followers": 0} if path == "/users/dave" else fakes.get(path, params, accept))
    monkeypatch.setattr(llm, "chat", lambda model, prompt: json.dumps(
        {"evidence": [{"source": "s1", "quote": "we hit them daily", "why_relevant": "x"}]} if model == llm.HAIKU
        else {"subject": "no", "body": "Try routing around it.", "claims": []}))
    run.main(["--only", "seed"])
    [row] = rows(env, "SELECT d.channel, d.subject, d.target_url FROM drafts d JOIN leads l ON l.id=d.lead_id"
                      " WHERE l.login='dave'")
    assert row == {"channel": "github", "subject": None, "target_url": "https://github.com/BerriAI/litellm/issues/7"}


def http_error(status):
    request = httpx.Request("GET", "https://api.github.com/x")
    return httpx.HTTPStatusError(str(status), request=request, response=httpx.Response(status, request=request))


def test_a_gone_file_does_not_fail_the_lead(monkeypatch):
    def get(path, params=None, accept=None):
        if path.endswith("gone.py"):
            raise http_error(404)
        return {"path": "b.py", "content": base64.b64encode(b"x").decode(), "html_url": "u"}

    monkeypatch.setattr(github, "get", get)
    signals = [sig(ref="gone.py", snippet="x", url="u"), sig(ref="b.py", snippet="x", url="u")]
    assert [s["file"] for s in run.sources_for(CFG, signals)] == ["b.py"]


def test_failed_code_query_still_rotates(env, monkeypatch):
    Fakes(monkeypatch)
    monkeypatch.setattr(github, "search_code", lambda q: [{}])  # every item is broken
    run.main(["--only", "code", "--max-queries", "1", "--no-llm"])
    assert len(rows(env, "SELECT * FROM cursors")) == 1


def test_run_fails_loudly_when_everything_fails(env, monkeypatch):
    Fakes(monkeypatch)
    monkeypatch.setattr(github, "get", lambda *a, **k: (_ for _ in ()).throw(http_error(401)))
    with pytest.raises(RuntimeError):
        run.main(["--only", "seed"])
    assert "every GitHub source failed" in rows(env, "SELECT error FROM pipeline_runs")[0]["error"]


def test_run_stops_after_five_failed_leads_in_a_row(env, monkeypatch):
    Fakes(monkeypatch)
    conn = db.connect(f"file:{env}/t.db")
    db.save_repo(conn, repo(pushed_at=rules.iso(datetime.now(timezone.utc))))
    for n in range(8):
        db.upsert_signal(conn, sig(repo="acme/app", ref=f"f{n}", login=f"u{n}", url="u", snippet="r = Router(b)",
                                   updated_at=rules.iso(datetime.now(timezone.utc))))
    tried = []
    monkeypatch.setattr(run, "process_lead", lambda *a: tried.append(1) or 1 / 0)
    monkeypatch.setattr(github, "search_code", lambda q: [])
    with pytest.raises(RuntimeError):
        run.main(["--only", "code", "--max-queries", "1"])
    assert len(tried) == 5


@pytest.mark.parametrize("status,error", [(401, llm.Fatal), (402, llm.Fatal), (403, RuntimeError), (400, RuntimeError)])
def test_model_api_errors(monkeypatch, status, error):
    monkeypatch.setattr(httpx, "post", lambda *a, **k: httpx.Response(status, text="no"))
    with pytest.raises(error) as caught:
        llm.post("https://x", "k", {})
    assert type(caught.value) is error


def test_libsql_rows_behave_like_sqlite_rows(tmp_path):
    conn = db.setup(db.Turso(lambda: libsql.connect(f"{tmp_path}/t.db")))
    conn.execute("INSERT INTO suppression VALUES (:value,:kind,:reason)",
                 {"reason": "r:x", "kind": "login", "value": "a", "unused": 1})
    row = conn.execute("SELECT * FROM suppression WHERE value=:value", {"value": "a"}).fetchone()
    assert (row[0], row["kind"], dict(row)["reason"]) == ("a", "login", "r:x")
    assert [r["value"] for r in conn.execute("SELECT value FROM suppression")] == ["a"]
    assert dict(conn.execute("SELECT value, kind FROM suppression").fetchall()) == {"a": "login"}
    assert conn.execute("SELECT 1 FROM suppression WHERE value='nobody'").fetchone() is None
    conn.rollback()
    assert db.count(conn, "suppression") == 0


def test_build_leads_never_holds_a_transaction_over_two_people(env):
    """Turso kills a transaction after a few seconds: one person's writes per commit."""
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    db.save_repo(conn, repo(pushed_at=rules.iso(now)))
    for n in range(3):
        db.upsert_signal(conn, sig(repo="acme/app", ref=f"f{n}", login=f"u{n}", url="u", snippet="r = Router(b)",
                                   updated_at=rules.iso(now)))

    class Spy:
        open_writes = most = writes = 0

        def execute(self, sql, params=()):
            if not sql.startswith("SELECT"):
                self.writes += 1
                self.open_writes += 1
                self.most = max(self.most, self.open_writes)
            return conn.execute(sql, params)

        def commit(self):
            self.open_writes = 0
            conn.commit()

    spy = Spy()
    todo, set_aside = run.build_leads(spy, {"u0", "u1", "u2"}, {"u1"}, now)
    assert (len(todo), set_aside, spy.most) == (2, 1, 2)  # staff: insert and status in one commit

    # nothing changed: the waiting leads are not rewritten (each write is a network round trip)
    spy.writes = 0
    todo, _ = run.build_leads(spy, set(), set(), now)
    assert (len(todo), spy.writes) == (2, 0)


def test_turso_reconnects_after_a_dead_stream():
    class Dead:
        def fail(self, *args):
            raise ValueError("stream not found")

        execute = commit = rollback = executescript = fail

    class Alive:
        def execute(self, sql, params):
            class Cursor:
                lastrowid, description = 0, (("one",),)

                def fetchone(self):
                    return (1,)

            return Cursor()

        def commit(self):
            pass

    opened = iter([Dead(), Alive()])
    conn = db.Turso(lambda: next(opened))
    with pytest.raises(ValueError):
        conn.execute("SELECT 1")
    assert conn.execute("SELECT 1").fetchone()["one"] == 1


def test_a_killed_run_keeps_its_trigger(env, monkeypatch):
    Fakes(monkeypatch)
    monkeypatch.setenv("GITHUB_EVENT_NAME", "schedule")
    seen = []
    monkeypatch.setattr(run, "pipeline", lambda conn, args, stats: seen.extend(
        r[0] for r in conn.execute("SELECT stats FROM pipeline_runs").fetchall()))
    run.main(["--only", "seed"])
    assert json.loads(seen[0])["trigger"] == "schedule"  # written before the work, a timeout cannot lose it


# --- Actions logs are public: they must never name a person ---

def named_error():
    """The messages of real errors carry URLs, and URLs carry logins."""
    request = httpx.Request("GET", "https://api.github.com/users/alice")
    return httpx.HTTPStatusError("500 for alice@acme.io at /users/alice", request=request,
                                 response=httpx.Response(500, request=request))


def raise_named(*args, **kwargs):
    raise named_error()


@pytest.mark.parametrize("broken", [None, "lead", "item", "source", "gone_source_file"])
def test_logs_never_name_a_person(env, monkeypatch, caplog, broken):
    fakes = Fakes(monkeypatch)
    caplog.set_level("DEBUG")
    if broken == "lead":
        monkeypatch.setattr(drex, "ask", raise_named)
    if broken == "item":
        monkeypatch.setattr(run.Discover, "seed_item", raise_named)
    if broken == "source":
        monkeypatch.setattr(run.Discover, "seed_item", lambda *a: None)
        monkeypatch.setattr(github, "get", raise_named)
        monkeypatch.setattr(run.Discover, "repo", raise_named)
    if broken == "gone_source_file":
        monkeypatch.setattr(run, "signal_sources", lambda *a: (_ for _ in ()).throw(http_error(404)))
    try:
        run.main(["--only", "seed"])
    except RuntimeError:
        assert broken == "source"
    assert caplog.records
    for secret in ("alice", "acme.io"):
        assert secret not in caplog.text.lower()
    if broken == "lead":
        assert "lead 1 failed: HTTPStatusError 500" in caplog.text
    if broken is None:
        assert "lead 1: drafted" in caplog.text


def test_a_crash_prints_no_traceback_or_message(env, monkeypatch):
    monkeypatch.setattr(run, "main", raise_named)
    with pytest.raises(SystemExit) as stop:
        run.cli([])
    assert "HTTPStatusError 500" in str(stop.value.code) and "alice" not in str(stop.value.code)
    monkeypatch.setattr(run, "main", lambda argv: (_ for _ in ()).throw(llm.Fatal("https://x -> 402: user alice")))
    with pytest.raises(SystemExit) as stop:
        run.cli([])
    assert "https://x -> 402" in str(stop.value.code) and "alice" not in str(stop.value.code)


def test_rate_limit_warning_hides_the_path(monkeypatch, caplog):
    answers = iter([httpx.Response(429, headers={"retry-after": "0"}), httpx.Response(200, json={})])

    class Client:
        def request(self, method, path, **kwargs):
            response = next(answers)
            response.request = httpx.Request(method, "https://api.github.com" + path)
            return response

    monkeypatch.setattr(github, "client", Client)
    github.request("GET", "/users/alice/orgs")
    assert "waiting" in caplog.text and "alice" not in caplog.text


# --- A/B of the draft model ---

def test_draft_model_is_a_coin_flip(monkeypatch):
    monkeypatch.delenv("DRAFT_MODELS", raising=False)
    random.seed(7)
    first = [run.draft_model() for _ in range(1000)]
    random.seed(7)
    assert [run.draft_model() for _ in range(1000)] == first
    assert set(first) == {llm.SONNET, llm.HAIKU}
    assert 450 < first.count(llm.SONNET) < 550
    monkeypatch.setenv("DRAFT_MODELS", "")  # an unset variable in a workflow arrives empty
    assert run.draft_model() in (llm.SONNET, llm.HAIKU)
    monkeypatch.setenv("DRAFT_MODELS", " a/one , ")
    assert run.draft_model() == "a/one"


def test_regeneration_uses_the_same_model_and_it_is_recorded(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    monkeypatch.setenv("DRAFT_MODELS", llm.HAIKU)
    fakes.draft_body = "We are 42x faster: {code} {link}"  # unknown number: one regeneration
    run.main(["--only", "seed"])
    assert fakes.calls == ["drex", llm.HAIKU, llm.HAIKU, llm.HAIKU]  # evidence, draft, draft again
    assert rows(env, "SELECT model FROM drafts") == [{"model": llm.HAIKU}]


def test_regeneration_keeps_the_picked_model(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    picks = iter([llm.HAIKU, llm.SONNET])
    monkeypatch.setattr(run, "draft_model", lambda: next(picks))
    fakes.draft_body = "We are 42x faster: {code} {link}"
    run.main(["--only", "seed"])
    assert fakes.calls[2:] == [llm.HAIKU, llm.HAIKU]


def test_models_get_room_to_reason_and_still_answer(monkeypatch):
    """Haiku 5.5 reasons by default; with a 2000 token cap it spent all of them and answered nothing."""
    sent = []
    monkeypatch.setenv("OPENROUTER_API_KEY", "test")
    monkeypatch.setattr(llm, "post", lambda url, key, body: sent.append(body) or
                        {"choices": [{"message": {"content": "{}"}}], "usage": {"cost": 0}})
    llm.chat(llm.HAIKU, "x")
    assert sent[0]["max_tokens"] >= 8000


# --- build artifacts and vendored code say nothing about the project ---

@pytest.mark.parametrize("path,artifact", [
    ("reports/mixed-200/run/realworld-requirements.txt", True),
    ("eval/Benchmarks/requirements.txt", True),
    ("tests/fixtures/app.py", True),
    ("pkg/testdata/x.py", True),
    ("vendor/lib/router.py", True),
    ("web/node_modules/x/package.json", True),
    ("requirements.txt", False),
    ("src/reports.py", False),
    ("src/vendor_api/client.py", False),
])
def test_artifact_paths(path, artifact):
    assert bool(rules.ARTIFACT.search(path)) == artifact
    files = [{"filename": path, "patch": "@@ -0,0 +1 @@\n+from litellm import Router"}]
    if artifact:
        assert rules.scan_files(CFG, files) is None


def test_code_search_and_stored_signals_skip_artifacts(env, monkeypatch):
    fakes = Fakes(monkeypatch)
    monkeypatch.setattr(github, "search_code", lambda q: [
        {"repository": {"full_name": "alice/gw", "fork": False}, "path": "reports/requirements.txt",
         "html_url": "u", "text_matches": [{"fragment": "litellm==1.0"}]}])
    run.main(["--only", "code", "--max-queries", "1", "--no-llm"])
    assert rows(env, "SELECT * FROM signals") == []

    conn = db.connect(f"file:{env}/t.db")  # found before the rule existed
    now = datetime.now(timezone.utc)
    db.save_repo(conn, repo(pushed_at=rules.iso(now)))
    db.upsert_signal(conn, sig(repo="acme/app", kind="dependency", ref="reports/requirements.txt", login="old",
                               url="u", snippet="s", updated_at=rules.iso(now)))
    todo, _ = run.build_leads(conn, set(), set(), now)
    assert todo == [] and fakes.calls == []
