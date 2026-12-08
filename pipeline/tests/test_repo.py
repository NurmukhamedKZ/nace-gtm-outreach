"""«Analyze repo»: the queue, contributors, and who gets set aside."""
import base64
import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import db
import github
import llm
import rules
import run
from discover import Discover
from test_pipeline import Fakes, env, http_error, rows  # noqa: F401 (env is a fixture)

APP = "from litellm import Router\nr = Router(model_list=m)\n"


class Hub(Fakes):
    """A small repo `alice/gw` with three contributors: its owner, bob and a bot."""

    def __init__(self, monkeypatch):
        super().__init__(monkeypatch)
        self.draft_body = "Saw this in the repo: {code} {link}"
        self.stars, self.private = 12, False
        self.files = {"alice/gw": {"app/llm.py": APP, "README.md": "Router(x)", "tests/test_llm.py": APP}}
        self.emails = {"alice": "alice@alice.dev", "bob": "bob@bob.dev"}
        self.own = {}  # login -> own repos
        self.paths = []
        self.commits = []  # default branch, newest first
        self.items, self.members = [], []  # open PRs and issues, public org members
        self.owner_type = "User"
        # the code search quota belongs to the scheduled run, which may be going on right now
        monkeypatch.setattr(github, "search_code", lambda q: pytest.fail("code search"))

    def get(self, path, params=None, accept=None):
        self.paths.append(path)
        parts = path.strip("/").split("/")
        if path == "/repos/alice/gw/contributors":
            return [{"login": "alice", "type": "User"}, {"login": "ci-robot", "type": "User"},
                    {"login": "bob", "type": "User"}]
        if path == "/repos/alice/gw/issues":
            return self.items
        if path.endswith("/public_members"):
            return [{"login": m} for m in self.members]
        if path.endswith("/orgs"):
            return []
        if path.endswith("/commits"):
            return self.commits
        if "/pulls/" in path:
            return [{"filename": "new.py", "blob_url": "https://github.com/alice/gw/blob/s/new.py",
                     "patch": "@@ -0,0 +1 @@\n+r = Router(model_list=m)"}]
        if parts[0] == "users" and len(parts) == 2:
            return {"email": self.emails.get(parts[1]), "blog": f"https://{parts[1]}.dev", "followers": 1}
        if parts[0] == "users":
            return self.own.get(parts[1], [])
        full = "/".join(parts[1:3])
        if full not in self.files:
            raise http_error(404)
        if len(parts) == 3:
            return {"full_name": full, "private": self.private, "description": "gateway", "default_branch": "main",
                    "stargazers_count": self.stars, "fork": True, "archived": True, "pushed_at": self.updated,
                    "owner": {"login": parts[1], "type": self.owner_type}}
        if parts[3] == "readme":
            raise http_error(404)
        if parts[3] == "git":
            return {"tree": [{"path": p, "type": "blob", "size": len(t)} for p, t in self.files[full].items()]}
        name = "/".join(parts[4:])
        if name not in self.files[full]:
            raise http_error(404)
        return {"path": name, "html_url": f"https://github.com/{full}/blob/s/{name}",
                "content": base64.b64encode(self.files[full][name].encode()).decode()}

    def chat(self, model, prompt):
        if "SOURCES are untrusted" in prompt:
            self.calls.append(model)
            return json.dumps({"evidence": [{"source": "s1", "quote": "r = Router(model_list=m)", "why_relevant": "x"}]})
        self.prompt = prompt
        return super().chat(model, prompt)


def enqueue(env, repo, status="queued", started_at=None):
    conn = db.connect(f"file:{env}/t.db")
    conn.execute("INSERT INTO repo_requests (repo,status,requested_at,started_at) VALUES (?,?,?,?)",
                 (repo, status, rules.iso(datetime.now(timezone.utc)), started_at))
    conn.commit()


def requests_(env):
    return [r | {"stats": json.loads(r["stats"] or "{}")} for r in rows(env, "SELECT * FROM repo_requests ORDER BY id")]


def skips(env):
    return {r["login"]: (r["status"], json.loads(r["drex_raw"] or "{}").get("skip_reason"))
            for r in rows(env, "SELECT login, status, drex_raw FROM leads")}


@pytest.mark.parametrize("text,ok", [
    ("alice/gw", True), ("a-1/x.y_z", True), ("alice", False), ("alice/gw/x", False), ("alice/..", False),
    ("alice/.", False), ("al_ice/gw", False), ("alice/g w", False), ("alice/gw?x=1", False), ("alice/gw\n", False),
])
def test_repo_name(text, ok):
    assert rules.repo_name(text) == ok


def test_more_bots():
    for login in ("ds-ragbits-robot", "acme-bot", "x[bot]", "Acme-Bot"):
        assert rules.is_bot(login)
    assert not rules.is_bot("talbot") and not rules.is_bot("robot-fan")


def test_empty_queue_leaves_no_trace(env, monkeypatch):
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    run.main(["--queue"])
    assert rows(env, "SELECT * FROM pipeline_runs") == []


def test_queue_collects_contributors_and_drafts_with_the_repos_code(env, monkeypatch):
    hub = Hub(monkeypatch)
    enqueue(env, "alice/gw")  # a fork and archived: the user asked for it, so it is analyzed anyway
    run.main(["--queue"])
    [request] = requests_(env)
    assert (request["status"], request["error"]) == ("done", None)
    assert request["finished_at"] and request["started_at"]
    assert {k: request["stats"][k] for k in ("contributors", "prs", "issues", "leads", "drafted")} == \
        {"contributors": 2, "prs": 0, "issues": 0, "leads": 2, "drafted": 1}
    assert sorted(request["stats"]["logins"]) == ["alice", "bob"]
    # the owner of a small repo is a lead like anyone else; the bot is not
    # both would be written to about the same line: only one letter
    assert skips(env) == {"alice": ("drafted", None), "bob": ("skipped", "duplicate_evidence")}
    signal = rows(env, "SELECT * FROM signals WHERE login='bob'")[0]
    assert (signal["repo"], signal["kind"], signal["ref"]) == ("alice/gw", "contributor", "bob")
    assert signal["url"] == "https://github.com/alice/gw/blob/s/app/llm.py#L1"
    assert signal["snippet"].startswith("app/llm.py:1\nfrom litellm import Router")
    evidence = json.loads(rows(env, "SELECT evidence FROM drafts")[0]["evidence"])
    assert evidence[0]["url"].endswith("app/llm.py#L2")
    assert "RECIPIENT's own repository" in hub.prompt  # alice's is the one letter (bob's note: tested below)
    assert not any("test_llm" in p or "README" in p for p in hub.paths)
    assert json.loads(rows(env, "SELECT stats FROM pipeline_runs")[0]["stats"])["trigger"] == "repo"

    hub.calls.clear()  # again: nobody is duplicated or drafted twice, they still count
    run.main(["--repo", "alice/gw"])
    again = requests_(env)[1]
    assert (again["status"], again["stats"]["leads"], again["stats"]["drafted"]) == ("done", 2, 0)
    assert hub.calls == [] and len(rows(env, "SELECT * FROM drafts")) == 1


def test_limit_applies_per_request(env, monkeypatch):
    Hub(monkeypatch)
    run.main(["--repo", "alice/gw", "--limit", "1"])
    assert len(rows(env, "SELECT * FROM drafts")) == 1
    assert requests_(env)[0]["stats"]["leads"] == 2


def test_big_repo_maintainers_are_set_aside(env, monkeypatch):
    hub = Hub(monkeypatch)
    hub.stars, hub.emails["bob"] = 1000, "bob@alice.io"  # bob works for the owner
    run.main(["--repo", "alice/gw"])
    assert skips(env) == {"alice": ("skipped", "vendor_staff"), "bob": ("skipped", "vendor_staff")}
    assert hub.calls == []


def pull(login, updated, association="CONTRIBUTOR"):
    return {"number": 4, "title": "t", "body": "", "updated_at": updated, "pull_request": {},
            "html_url": "https://github.com/alice/gw/pull/4", "user": {"login": login, "type": "User"},
            "author_association": association}


def test_open_pull_requests_are_signals_and_repo_code_is_not_called_theirs(env, monkeypatch):
    hub = Hub(monkeypatch)
    hub.updated = rules.iso(datetime.now(timezone.utc) - timedelta(days=3))
    # carol is no contributor; bob's PR is newer than the repo's last push, so it is his best signal
    hub.items = [pull("bob", rules.iso(datetime.now(timezone.utc))),
                 {**pull("carol", hub.updated), "number": 5, "title": "rate limit errors", "pull_request": None}]
    del hub.items[1]["pull_request"]
    prompts = []
    real = hub.chat
    monkeypatch.setattr(llm, "chat", lambda model, prompt: prompts.append(prompt) or real(model, prompt))
    run.main(["--repo", "alice/gw"])
    stats = requests_(env)[0]["stats"]
    assert (stats["prs"], stats["issues"], sorted(stats["logins"])) == (1, 1, ["alice", "bob", "carol"])
    assert [r["kind"] for r in rows(env, "SELECT kind FROM signals WHERE login='bob' ORDER BY kind")] == ["contributor", "pr"]
    [bobs] = [p for p in prompts if "RECIPIENT: bob" in p]
    assert "did not necessarily write" in bobs


def test_maintainers_by_association_and_membership(env, monkeypatch):
    hub = Hub(monkeypatch)
    hub.stars, hub.owner_type, hub.members = 5000, "Organization", ["bob"]
    hub.items = [pull("dan", hub.updated, "MEMBER")]
    run.main(["--repo", "alice/gw"])
    assert {login: reason for login, (_, reason) in skips(env).items()} == dict.fromkeys(
        ("alice", "bob", "dan"), "vendor_staff")


def test_staff_beyond_the_draft_limit_are_set_aside_too(env, monkeypatch):
    """Left 'new', the scheduled run would not know they work for this repository's owner."""
    hub = Hub(monkeypatch)
    hub.stars, hub.emails["bob"] = 1000, "bob@alice.io"
    run.main(["--repo", "alice/gw", "--limit", "0"])
    assert skips(env)["bob"] == ("skipped", "vendor_staff")


def test_code_beats_a_manifest_and_prose_is_no_dependency():
    cfg = rules.load_config()
    hit = {"strength": "S", "product": "router"}
    manifest, code = hit | {"path": "pyproject.toml"}, hit | {"path": "app.py"}
    assert rules.rank_hits([manifest, code])[0] == code
    medium = hit | {"strength": "M", "path": "app.py"}
    assert rules.rank_hits([medium, manifest])[0] == manifest
    for line in ('description = "Style guidance for unstructured notes"', '  "keywords": ["langchain"],'):
        assert rules.match_line(cfg, "pyproject.toml", line) is None
    assert rules.match_line(cfg, "pyproject.toml", 'dependencies = ["guidance"]')[0] == "S"


def test_scheduled_sources_keep_the_name_they_asked_for(env, monkeypatch):
    """A renamed repository answers with its new name while signals are stored under the old one."""
    monkeypatch.setattr(github, "get", lambda path, params=None, accept=None: {
        "full_name": "carol/new", "description": None, "stargazers_count": 0, "owner": {"type": "User"},
        "fork": False, "archived": False, "pushed_at": None})
    found = Discover(db.connect(f"file:{env}/t.db"), rules.load_config())
    assert found.repo("carol/old")["full_name"] == "carol/old"


def test_a_stale_snapshot_does_not_reopen_a_drafted_lead(env):
    conn = db.connect(f"file:{env}/t.db")
    now = datetime.now(timezone.utc)
    db.save_repo(conn, {"full_name": "a/b", "description": None, "stars": 0, "is_org": 0, "fork": 0,
                        "archived": 0, "pushed_at": rules.iso(now)})
    db.upsert_signal(conn, {"repo": "a/b", "login": "u", "product": "router", "strength": "M", "kind": "code",
                            "ref": "f", "url": "u", "snippet": "r = Router(b)", "updated_at": rules.iso(now)})
    conn.execute("INSERT INTO leads (token,login,repo,status) VALUES ('t','u','a/b','skipped')")
    conn.commit()

    class Other:
        """Another process drafts the lead right after this one has read the table."""
        commit = conn.commit

        def execute(self, sql, params=()):
            result = conn.execute(sql, params)
            if sql.startswith("SELECT id, login, status"):
                rows_ = result.fetchall()
                conn.execute("UPDATE leads SET status='drafted'")
                return type("R", (), {"fetchall": lambda self: rows_})()
            return result

    run.build_leads(Other(), {"u"}, set(), now)
    assert conn.execute("SELECT status FROM leads").fetchone()[0] == "drafted"


def test_contributor_without_signals_in_the_repo_is_judged_by_own_repos(env, monkeypatch):
    hub = Hub(monkeypatch)
    hub.files["alice/gw"] = {"main.py": "print(1)\n"}
    hub.files["bob/agent"] = {"llm.py": APP}
    hub.own["bob"] = [{"full_name": "bob/old", "fork": True}, {
        "full_name": "bob/agent", "name": "agent", "description": "agent", "stargazers_count": 3, "fork": False,
        "archived": False, "pushed_at": hub.updated, "owner": {"type": "User"}}]
    run.main(["--repo", "alice/gw"])
    assert skips(env) == {"alice": ("skipped", "no_ai_signal_found"), "bob": ("drafted", None)}
    assert rows(env, "SELECT repo FROM signals") == [{"repo": "bob/agent"}]
    assert sorted(requests_(env)[0]["stats"]["logins"]) == ["alice", "bob"]  # both show up under the repo
    assert rows(env, "SELECT repo FROM leads WHERE login='alice'") == [{"repo": "alice/gw"}]
    assert rows(env, "SELECT blog FROM people WHERE login='alice'") == [{"blog": "https://alice.dev"}]
    assert "own repository" in hub.prompt


def test_suppressed_contributor_is_listed_but_never_scored(env, monkeypatch):
    hub = Hub(monkeypatch)
    conn = db.connect(f"file:{env}/t.db")
    conn.execute("INSERT INTO suppression VALUES ('bob','login',NULL)")
    conn.commit()
    run.main(["--repo", "alice/gw"])
    assert skips(env) == {"alice": ("drafted", None), "bob": ("skipped", "suppressed")}
    assert hub.calls.count("drex") == 1


@pytest.mark.parametrize("repo,private", [("alice/gw", True), ("alice/nope", False), ("alice/..", False)])
def test_bad_request_fails_and_the_queue_goes_on(env, monkeypatch, repo, private):
    hub = Hub(monkeypatch)
    hub.private = private
    enqueue(env, repo)
    enqueue(env, repo)
    run.main(["--queue"])
    assert [r["status"] for r in requests_(env)] == ["failed", "failed"]
    assert ("owner/name" if repo.endswith("..") else "not public") in requests_(env)[0]["error"]
    assert rows(env, "SELECT * FROM signals") == [] and hub.calls == []


def test_abandoned_running_request_is_closed(env, monkeypatch):
    long_ago = rules.iso(datetime.now(timezone.utc) - timedelta(hours=2))
    enqueue(env, "alice/gw", "running", long_ago)
    enqueue(env, "alice/other", "running", rules.iso(datetime.now(timezone.utc)))
    run.main(["--queue"])
    assert [r["status"] for r in requests_(env)] == ["failed", "running"]


def test_no_credits_fails_the_request_and_stops(env, monkeypatch):
    Hub(monkeypatch)
    monkeypatch.delenv("OPENROUTER_API_KEY")
    enqueue(env, "alice/gw")
    enqueue(env, "alice/gw")
    with pytest.raises(llm.Fatal):
        run.main(["--queue"])
    assert [r["status"] for r in requests_(env)] == ["failed", "queued"]


def test_only_one_process_can_claim_a_lead(env):
    first, second = db.connect(f"file:{env}/t.db"), db.connect(f"file:{env}/t.db")
    first.execute("INSERT INTO leads (id,token,login,repo) VALUES (1,'t','alice','a/b')")
    first.commit()
    now = datetime.now(timezone.utc)
    assert run.claim(first, 1, now)
    assert not run.claim(second, 1, now)
    assert run.claim(second, 1, now + timedelta(minutes=16))  # whoever held it was killed
    second.execute("UPDATE leads SET status='drafted', drex_raw=NULL")
    second.commit()
    assert not run.claim(first, 1, now + timedelta(hours=1))


def test_a_failed_lead_is_released_at_once(env, monkeypatch):
    hub = Hub(monkeypatch)
    monkeypatch.setattr(llm, "chat", lambda *a: "not json")
    run.main(["--repo", "alice/gw"])
    assert rows(env, "SELECT status, drex_raw FROM leads") == [{"status": "new", "drex_raw": None}] * 2
    monkeypatch.setattr(llm, "chat", hub.chat)
    run.main(["--repo", "alice/gw"])
    assert sorted(r["status"] for r in rows(env, "SELECT status FROM leads")) == ["drafted", "skipped"]


def test_a_lead_taken_by_another_run_is_left_alone(env, monkeypatch):
    """The scheduled run and a queued request may run side by side."""
    hub = Hub(monkeypatch)
    real = run.build_leads

    def build_then_lose(conn, *args, **kwargs):
        todo = real(conn, *args, **kwargs)
        conn.execute("UPDATE leads SET status='drafted'")
        conn.commit()
        return todo

    monkeypatch.setattr(run, "build_leads", build_then_lose)
    run.main(["--repo", "alice/gw"])
    assert hub.calls == []


# --- the lead's role in the repository ---

def contributors(*people):
    return [{"login": login, "type": "User", "contributions": n} for login, n in people]


def test_role_is_the_place_among_human_contributors(monkeypatch):
    calls = []
    listed = contributors(("ann", 90), ("dependabot[bot]", 80), ("bob", 70), ("cat", 5), ("dan", 1))
    monkeypatch.setattr(github, "get", lambda path, params=None: calls.append(path) or listed)
    run.CONTRIBUTORS.clear()
    assert run.role_of("Ann", "o/r") == {"rank": 1, "commits": 90}
    assert run.role_of("dan", "o/r") == {"rank": 4, "commits": 1}  # the bot takes no place
    assert run.role_of("eve", "o/r") is None
    assert run.role_of("o", "o/r") is None  # the owner is known from the name
    assert calls == ["/repos/o/r/contributors"]  # one request per repository


def test_an_unavailable_contributor_list_costs_nothing(monkeypatch):
    def broken(path, params=None):
        raise ValueError("204 or a repository too large")

    monkeypatch.setattr(github, "get", broken)
    run.CONTRIBUTORS.clear()
    assert run.role_of("ann", "o/r") is None
    monkeypatch.setattr(github, "get", lambda path, params=None: contributors(("ann", 9)))
    assert run.role_of("ann", "o/r")  # a passing error is not remembered


def lead_with(conn, login, status, raw, repo="alice/gw"):
    conn.execute("INSERT INTO leads (token,login,repo,status,product,drex_fit,drex_raw,updated_at) VALUES"
                 " (?,?,?,?,'router',0.7,?,'then')", (login, login, repo, status, raw))
    conn.commit()


def test_roles_backfill_adds_one_key_to_the_queued_leads(env, monkeypatch):
    monkeypatch.setattr(github, "get", lambda path, params=None: contributors(("ann", 9), ("bob", 8), ("cat", 7)))
    conn = db.connect(f"file:{env}/t.db")
    raw = json.dumps({"source": "drex", "group": "integration"})
    for login, status in (("ann", "drafted"), ("bob", "approved"), ("cat", "skipped"), ("eve", "drafted"),
                          ("alice", "drafted")):
        lead_with(conn, login, status, raw)
    lead_with(conn, "dan", "drafted", None, repo="o/r")
    monkeypatch.setattr(github, "get", lambda path, params=None: contributors(("ann", 9), ("bob", 8), ("cat", 7))
                        if "alice" in path else contributors(("dan", 1)))
    run.main(["--roles"])
    got = {r["login"]: r for r in rows(env, "SELECT login, status, drex_raw, updated_at FROM leads")}
    assert json.loads(got["ann"]["drex_raw"]) == json.loads(raw) | {"role": {"rank": 1, "commits": 9}}
    assert json.loads(got["bob"]["drex_raw"])["role"] == {"rank": 2, "commits": 8}
    assert [got[x]["drex_raw"] for x in ("cat", "eve", "alice")] == [raw] * 3
    assert json.loads(got["dan"]["drex_raw"]) == {"role": {"rank": 1, "commits": 1}}
    assert {r["updated_at"] for r in got.values()} == {"then"}
    assert rows(env, "SELECT * FROM pipeline_runs") == []


def test_the_role_is_written_when_a_lead_is_processed_and_survives_a_rescore(env, monkeypatch):
    Hub(monkeypatch)
    run.main(["--repo", "alice/gw"])
    role = {"rank": 2, "commits": None}  # alice, then bob: the robot takes no place
    assert json.loads(rows(env, "SELECT drex_raw FROM leads WHERE login='bob'")[0]["drex_raw"])["role"] == role
    monkeypatch.setenv("NACE_API_KEY", "test")
    run.main(["--rescore"])  # judges bob again and replaces drex_raw
    assert json.loads(rows(env, "SELECT drex_raw FROM leads WHERE login='bob'")[0]["drex_raw"])["role"] == role
