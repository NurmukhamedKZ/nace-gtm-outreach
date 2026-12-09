"""Where leads come from: Jev users, pain in code and in commits, and who wrote the line."""
import httpx
import pytest

import db
import drex
import github
import rules
import run
from discover import Discover, own_commits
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


def test_a_commit_does_not_replace_the_code_line_already_found(conn, monkeypatch):
    # with a commit signal the evidence is taken from commits only, so the line we have would be dropped
    db.upsert_signal(conn, {"repo": "alice/gw", "login": "alice", "product": "drex", "strength": "M", "kind": "code",
                            "ref": "app/llm.py", "url": "u", "snippet": "reply with only", "updated_at": "2026-12-01T00:00:00Z"})
    hub = CommitHub(monkeypatch, [found_commit()])
    Discover(conn, CFG).commits()
    assert not hub.paths and [s["kind"] for s in signals(conn)] == ["code"]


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


# --- the person: who wrote the line ---

MANIFEST_TEXT = "flask\nopenai\nlitellm==1.0\n"
HIT = {"repository": {"full_name": "acme/gw", "fork": False}, "path": "requirements.txt",
       "html_url": "https://github.com/acme/gw/blob/s/requirements.txt",
       "text_matches": [{"fragment": "openai\nlitellm==1.0"}]}
LITELLM = {"q": "q", "level": "S", "pattern": "litellm", "product": "router"}


def blame(user, text=MANIFEST_TEXT):
    """GraphQL's answer (recorded shape): lines 1-2 are the founder's, line 3 is `user`'s."""
    return {"repository": {"file": {"text": text}, "defaultBranchRef": {"target": {"blame": {"ranges": [
        {"startingLine": 1, "endingLine": 2, "commit": {"author": {"user": {"login": "founder"}}}},
        {"startingLine": 3, "endingLine": 3, "commit": {"author": {"user": user and {"login": user}}}}]}}}}}


def code_hit(conn, monkeypatch, answer, owner="Organization", last="bob", query=LITELLM, hit=HIT):
    asked = []

    def graphql(q, variables):
        asked.append(variables)
        if isinstance(answer, Exception):
            raise answer
        return answer

    def get(path, params=None, accept=None):
        if path.endswith("/commits"):
            return [{"author": {"login": last, "type": "Bot" if last.endswith("[bot]") else "User"},
                     "commit": {"committer": {"date": "2026-12-08T22:27:16Z"}}}]
        return {"full_name": "acme/gw", "description": "gateway", "stargazers_count": 3, "fork": False,
                "archived": False, "pushed_at": rules.iso(rules.now_utc()), "owner": {"type": owner}}

    monkeypatch.setattr(github, "graphql", graphql)
    monkeypatch.setattr(github, "get", get)
    found = Discover(conn, CFG)
    found.code_item(query, hit)
    return [s["login"] for s in signals(conn)], asked


@pytest.mark.parametrize("owner", ["Organization", "User"])
def test_the_lead_is_whoever_wrote_the_line(conn, monkeypatch, owner):
    logins, asked = code_hit(conn, monkeypatch, blame("dana"), owner)
    assert logins == ["dana"]
    assert asked == [{"owner": "acme", "name": "gw", "path": "requirements.txt", "file": "HEAD:requirements.txt"}]


@pytest.mark.parametrize("answer", [
    blame("renovate[bot]"),
    blame("release-bot"),
    blame(None),                                  # the email belongs to no account
    blame("dana", text="flask\n"),                # the file changed since GitHub indexed it
    {"repository": {"file": None, "defaultBranchRef": None}},
    RuntimeError("GraphQL: Resource not accessible"),
    httpx.ReadTimeout("slow"),
])
@pytest.mark.parametrize("owner,before", [("Organization", "bob"), ("User", "acme")])
def test_without_a_human_author_the_lead_is_who_it_was(conn, monkeypatch, answer, owner, before):
    assert code_hit(conn, monkeypatch, answer, owner)[0] == [before]


def test_a_bot_touched_the_file_last_but_a_person_wrote_the_line(conn, monkeypatch):
    assert code_hit(conn, monkeypatch, blame("dana"), last="dependabot[bot]")[0] == ["dana"]


def test_a_file_name_signal_has_no_line_to_blame(conn, monkeypatch):
    hit = HIT | {"path": ".mcp.json", "text_matches": []}
    query = {"q": "q", "level": "files", "pattern": ".mcp.json", "product": "mcp"}
    assert code_hit(conn, monkeypatch, blame("dana"), query=query, hit=hit) == (["bob"], [])


def test_blame_is_asked_once_per_signal(conn, monkeypatch):
    assert len(code_hit(conn, monkeypatch, blame("dana"))[1]) == 1
    assert code_hit(conn, monkeypatch, blame("dana"))[1] == []


def test_the_draft_does_not_call_the_repository_theirs():
    signal = {"repo": "Acme/gw", "kind": "dependency", "url": "u"}
    quoted = [{"id": "e1", "url": "https://github.com/Acme/gw/blob/s/requirements.txt#L3"}]
    assert 'say "in Acme/gw", never "your code"' in run.authorship_note("dana", [signal], quoted)
    assert run.authorship_note("acme", [signal], quoted) == ""


def test_lines_from_their_own_repository_are_not_put_into_another():
    signals = [{"repo": "dana/app", "kind": "code", "url": "u"}, {"repo": "acme/gw", "kind": "code", "url": "u"}]
    own = [{"id": "e1", "url": "https://github.com/dana/app/blob/s/a.py#L3"}]
    assert run.authorship_note("dana", signals, own) == ""


@pytest.mark.parametrize("text", [
    "sentence-transformers\nflask\ntransformers\n",   # a longer name holds the shorter one
    "# transformers is below\nflask\n  transformers\n",
])
def test_blame_takes_the_line_itself_not_one_that_contains_it(conn, monkeypatch, text):
    hit = HIT | {"text_matches": [{"fragment": "transformers"}]}
    query = {"q": "q", "level": "S", "pattern": "transformers", "product": "drex"}
    assert code_hit(conn, monkeypatch, blame("dana", text), query=query, hit=hit)[0] == ["dana"]


def test_a_key_in_the_found_line_is_not_stored(conn, monkeypatch):
    line = 'TYPESAFE_API_KEY = "ts-live-9f3a8b2c1d4e5f60"'
    hit = HIT | {"path": "app/config.py", "text_matches": [{"fragment": line}]}
    query = {"q": "q", "level": "M", "pattern": "TYPESAFE_API_KEY", "product": "drex"}
    assert code_hit(conn, monkeypatch, blame("dana", f"a\nb\n{line}\n"), query=query, hit=hit)[0] == ["dana"]
    assert signals(conn)[0]["snippet"] == 'TYPESAFE_API_KEY = "<redacted>"'


def test_the_email_is_the_line_authors_own_from_the_repository_of_the_signal(conn, monkeypatch):
    asked = []

    def get(path, params=None, accept=None):
        asked.append((path, params["author"]))
        return [{"author": {"login": "bob"}, "commit": {"author": {"email": "bob@bob.dev"}}},
                {"author": {"login": "Dana"}, "commit": {"author": {"email": "1+dana@users.noreply.github.com"}}},
                {"author": {"login": "Dana"}, "commit": {"author": {"email": "dana@dana.dev"}}}]

    monkeypatch.setattr(github, "get", get)
    person = {"login": "dana", "company": None}
    assert run.commit_email(conn, person, [{"repo": "acme/gw", "kind": "dependency", "ref": "requirements.txt"}]) \
        == "dana@dana.dev"
    assert asked == [("/repos/acme/gw/commits", "dana")]


# --- the commit that made the lead is the one read ---

@pytest.mark.parametrize("listed_too", [False, True])
def test_the_commit_that_made_the_lead_is_read_even_when_newer_ones_hide_it(monkeypatch, listed_too):
    def commit(sha, added):
        return {"sha": sha, "parents": [{}], "html_url": f"https://github.com/alice/gw/commit/{sha}",
                "commit": {"message": f"work {sha}", "committer": {"date": "2026-12-09T00:00:00Z"}},
                "files": [{"filename": f"app/{sha}.py", "status": "modified", "patch": f"@@ -0,0 +1 @@\n+{added}"}]}

    pain = commit("abc123", "retry(parse)")
    newer = [commit(f"ffff{i}", "r = Router(model_list=m)") for i in range(6)]  # these match a rule, `pain` none
    listed = newer[:2] + [pain] + newer[2:] if listed_too else newer
    asked = []

    def get(path, params=None, accept=None):
        asked.append(path)
        if path.endswith("/commits"):
            return listed
        return next(c for c in newer + [pain] if c["sha"] == path.rsplit("/", 1)[1])

    class Stop(Exception):
        pass

    def ask(state):
        asked.append(state)
        raise Stop

    own_commits.cache_clear()
    monkeypatch.setattr(github, "get", get)
    monkeypatch.setattr(run, "disqualified", lambda *a: None)
    monkeypatch.setattr(run, "about", lambda name: ([], ""))
    monkeypatch.setattr(drex, "ask", ask)
    signal = {"repo": "alice/gw", "login": "alice", "kind": "contributor", "ref": "alice", "product": "drex",
              "strength": "M", "url": f"{rules.diff_url(pain['html_url'], 'app/abc123.py')}R1",
              "snippet": "app/abc123.py:1\ncommit: work abc123", "updated_at": "2026-12-09T00:00:00Z"}

    assert run.sources_for(CFG, [signal])[0]["file"] == "app/abc123.py"  # what the letter may quote
    with pytest.raises(Stop):
        run.judge(CFG, "alice", {}, {"full_name": "alice/gw", "stars": 1, "description": ""}, [signal], False, None)
    assert "retry(parse)" in asked[-1]                                   # what Drex reads
    assert [c["message"] for c in own_commits("alice/gw", "alice", "abc123")][:2] == ["work abc123", "work ffff0"]
    assert len(own_commits("alice/gw", "alice", "abc123")) == 5
    assert asked.count("/repos/alice/gw/commits/ffff0") == 1             # the latest ones are not fetched twice


# --- structured output with a fixed set of choices ---

CHOICE = [
    ("app/route.py", "    .with_structured_output(RouteDecision)", ".with_structured_output(",
     '".with_structured_output" "Literal" language:python'),
    ("src/router.ts", '    .withStructuredOutput(z.object({ route: z.enum(["ask", "jury"]) }))', ".withStructuredOutput(",
     '".withStructuredOutput" "z.enum" language:typescript'),
    ("app/actions.ts", "    const { object } = await generateObject({", "await generateObject(",
     '"await generateObject" "z.enum" language:typescript'),
    ("src/decide.ts", "    output: Output.choice({ options: Object.keys(options) }),", "Output.choice(",
     '"Output.choice" language:typescript'),
]


@pytest.mark.parametrize("path,line,pattern,query", CHOICE)
def test_output_limited_to_choices_is_a_signal(path, line, pattern, query):
    assert rules.match_line(CFG, path, line) == ("M", "drex", pattern)
    assert [q["q"] for q in rules.code_queries(CFG) if q["pattern"] == pattern] == [query]


@pytest.mark.parametrize("path,line", [
    ("llm.py", "    def with_structured_output(self, schema, **kwargs):"),     # a wrapper, not a use
    ("src/output.ts", "export function withStructuredOutput(result: CallToolResult) {"),
    ("src/zod.ts", "function generateObject(zodObject: ZodObject): string {"),
    ("env.ts", '    NODE_ENV: z.enum(["development", "production", "test"]),'),
    ("README.md", "const { object } = await generateObject({"),
])
def test_what_only_looks_like_a_choice_is_no_signal(path, line):
    assert rules.match_line(CFG, path, line) is None
