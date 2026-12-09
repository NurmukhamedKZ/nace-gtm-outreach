"""Where leads come from: Jev users, pain in code and in commits, and who wrote the line."""
import pytest

import db
import github
import rules
from discover import Discover
from test_pipeline import CFG, conn  # noqa: F401 (conn is a fixture)

JEV = ["@typesafe-ai/sdk", "TYPESAFE_BASE_URL", "TYPESAFE_API_KEY", "api.typesafe.ai"]


# --- Jev users ---

@pytest.mark.parametrize("line", [
    'client = OpenAI(base_url="https://api.typesafe.ai/v1")',
    "  const res = await fetch('https://api.typesafe.ai/v1/systemone', {",
])
def test_a_call_to_jev_is_a_signal(line):
    assert rules.match_line(CFG, "app/client.py", line) == ("M", "drex", "api.typesafe.ai")


def test_jev_in_prose_is_no_signal():
    assert rules.match_line(CFG, "README.md", "Send requests to https://api.typesafe.ai/v1") is None
    assert rules.match_line(CFG, "app.py", "# https://api.typesafe.ai/v1") is None


def test_every_run_searches_for_jev_users_first(conn, monkeypatch):
    asked = []
    monkeypatch.setattr(github, "search_code", lambda q: asked.append(q) or [])
    jev = [q["q"] for q in rules.code_queries(CFG) if q["pattern"] in JEV]
    for q in jev:
        db.set_cursor(conn, f"code:{q}", "2999-01-01T00:00:00Z")  # they ran last, every other query waits longer
    Discover(conn, CFG).code(len(jev) + 3)
    assert sorted(asked[:len(jev)]) == sorted(jev)
    assert len(asked) == len(jev) + 3


def test_code_only_patterns_are_searched_in_code_files_not_in_readmes():
    queries = [q["q"] for q in rules.code_queries(CFG) if q["pattern"] == "api.typesafe.ai"]
    assert queries == ['"api.typesafe.ai" language:python', '"api.typesafe.ai" language:typescript']


# --- pain in code: a model made to pick an option, the answer parsed by hand ---

@pytest.mark.parametrize("path,line,pattern", [
    ("agent.py", '"content": "Classify the request. Reply with ONLY the category word, nothing else."', "reply with only"),
    ("src/dispatch.ts", "  'Respond with EXACTLY one of these two formats:',", "respond with exactly one of"),
    ("flow/auto_review.py", "Reply with exactly one of these and stop after the closing brace:", "reply with exactly one of"),
])
def test_pain_in_code_is_a_signal(path, line, pattern):
    assert rules.match_line(CFG, path, line) == ("M", "drex", pattern)
    assert [q["q"] for q in rules.code_queries(CFG) if q["pattern"] == pattern] == [
        f'"{pattern}" language:python', f'"{pattern}" language:typescript']


@pytest.mark.parametrize("path,line", [
    ("README.md", "Reply with ONLY the category name."),
    ("docs/PROMPTS.md", "Respond with EXACTLY one of these two formats:"),
    ("app.py", "# the model should reply with only the label"),
    # rejected: in code search these are argument checks and docstrings, not prompts
    ("hosts.py", 'raise ValueError("model_id must be one of the following: a, b")'),
    ("pc/media_session.cc", "nodes respond with just the headers"),
    ("providers.py", "answers could be interpreted in one of the following categories"),
])
def test_what_only_looks_like_pain_is_no_signal(path, line):
    assert rules.match_line(CFG, path, line) is None


# --- pain in commits ---

def found_commit(full_name="alice/gw", login="alice", message="Retry when the LLM returns invalid JSON", **repository):
    """One item as /search/commits answers it (recorded shape, made-up names)."""
    return {"sha": "abc123", "html_url": f"https://github.com/{full_name}/commit/abc123",
            "author": login and {"login": login, "type": "Bot" if login.endswith("[bot]") else "User"},
            "repository": {"full_name": full_name, "fork": False, "private": False} | repository,
            "commit": {"message": f"{message}\n\nThe parser fell over.",
                       "committer": {"date": "2026-12-09T05:27:16.000+07:00"}},
            "parents": [{}]}


class CommitHub:
    def __init__(self, monkeypatch, items, files=("README.md", "app/parse.py"), description="gateway"):
        self.asked, self.paths, self.items, self.files, self.description = [], [], items, files, description
        monkeypatch.setattr(github, "search_commits", self.search)
        monkeypatch.setattr(github, "get", self.get)

    def search(self, query):
        self.asked.append(query)
        return self.items if query.startswith('"invalid JSON"') else []

    def get(self, path, params=None, accept=None):
        self.paths.append(path)
        parts = path.strip("/").split("/")
        full_name = "/".join(parts[1:3])
        if parts[3:] == ["contributors"]:
            return [{"login": "carol", "type": "User"}, {"login": "Dan", "type": "User"}]
        if parts[3:] == ["commits", "abc123"]:
            return {"html_url": f"https://github.com/{full_name}/commit/abc123",
                    "commit": {"committer": {"date": "2026-12-08T22:27:16Z"}},
                    "files": [{"filename": f, "status": "modified", "patch": "@@ -1,2 +7,3 @@\n ctx\n+retry(parse)"}
                              for f in self.files]}
        if len(parts) == 3:
            return {"full_name": full_name, "description": self.description, "stargazers_count": 3, "fork": False,
                    "archived": False, "pushed_at": rules.iso(rules.now_utc()), "owner": {"type": "User"}}
        raise AssertionError(path)


def signals(conn):
    return [dict(r) for r in conn.execute("SELECT * FROM signals ORDER BY id")]


def test_a_commit_about_the_pain_makes_its_author_a_lead(conn, monkeypatch):
    hub = CommitHub(monkeypatch, [found_commit()])
    found = Discover(conn, CFG)
    found.commits()
    [signal] = signals(conn)
    assert (signal["login"], signal["repo"], signal["kind"], signal["ref"]) == ("alice", "alice/gw", "contributor", "alice")
    assert (signal["strength"], signal["product"]) == ("M", "drex")
    assert signal["url"].startswith("https://github.com/alice/gw/commit/abc123#diff-")
    assert signal["url"].endswith("R8")
    assert signal["snippet"] == "app/parse.py:8\ncommit: Retry when the LLM returns invalid JSON"
    assert signal["updated_at"] == "2026-12-08T22:27:16Z"
    assert rules.from_commit(signal) and rules.still_a_signal(CFG, signal)
    assert found.dirty == {"alice"} and not found.errors
    phrases = [p for spec in CFG["products"].values() for p in spec.get("commits", [])]
    assert len(hub.asked) == len(phrases) == 5
    assert all(" merge:false committer-date:" in q and ".." in q for q in hub.asked)


def test_a_known_author_is_not_looked_at_again(conn, monkeypatch):
    hub = CommitHub(monkeypatch, [found_commit()])
    Discover(conn, CFG).commits()
    hub.paths.clear()
    newer = found_commit(message="LLM sent invalid JSON again")
    newer["sha"] = "def456"
    hub.items = [newer]
    found = Discover(conn, CFG)
    found.commits()
    assert not hub.paths and not found.dirty and len(signals(conn)) == 1


@pytest.mark.parametrize("login,leads", [("dan", ["dan"]), ("mallory", [])])
def test_in_somebody_elses_repository_only_a_contributor_counts(conn, monkeypatch, login, leads):
    CommitHub(monkeypatch, [found_commit("acme/gw", login)])
    Discover(conn, CFG).commits()
    assert [s["login"] for s in signals(conn)] == leads


@pytest.mark.parametrize("item,options", [
    (found_commit(fork=True), {}),
    (found_commit(login="dependabot[bot]"), {}),
    (found_commit(login="claude"), {}),
    (found_commit(login=None), {}),                              # the email belongs to no account
    (found_commit(message='Revert "Retry on invalid JSON"'), {}),
    (found_commit(), {"description": "an LLM tutorial"}),        # rules.repo_blocked
    (found_commit(), {"files": ("README.md", "tests/test_parse.py")}),  # no code of the app in it
])
def test_commits_that_make_no_lead(conn, monkeypatch, item, options):
    CommitHub(monkeypatch, [item], **options)
    found = Discover(conn, CFG)
    found.commits()
    assert signals(conn) == [] and not found.errors
