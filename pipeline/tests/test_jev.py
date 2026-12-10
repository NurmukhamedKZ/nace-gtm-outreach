"""The line that calls or installs Jev is evidence when nothing else was found."""
import base64

import pytest

import github
import rules
import run

CFG = rules.load_config()
SDK = '    "@typesafe-ai/sdk": "^0.7.0",'
PACKAGE = '{\n  "dependencies": {\n' + SDK + '\n    "react": "^19.0.0"\n  }\n}\n'


def signal(ref="package.json", snippet=SDK, kind="dependency"):
    return {"repo": "alice/gw", "login": "alice", "product": "drex", "strength": "S", "kind": kind, "ref": ref,
            "url": f"https://github.com/alice/gw/blob/s/{ref}", "snippet": snippet.strip(), "updated_at": "2026-12-09"}


def entry(quote=SDK.strip(), line=3, file="package.json"):
    return {"id": "e1", "file": file, "line": line, "quote": quote,
            "url": f"https://github.com/alice/gw/blob/s/{file}#L{line}",
            "why_relevant": "already uses Jev, whose API Drex is compatible with"}


@pytest.fixture
def files(monkeypatch):
    """The repository's files; no model finds a line in them and there is no dossier."""
    held = {"package.json": PACKAGE}

    def get(path, params=None):
        name = path.removeprefix("/repos/alice/gw/contents/")
        return {"path": name, "html_url": f"https://github.com/alice/gw/blob/s/{name}",
                "content": base64.b64encode(held[name].encode()).decode()}

    monkeypatch.setattr(github, "get", get)
    monkeypatch.setattr(run, "usage_sources", lambda cfg, signals: [])
    monkeypatch.setattr(run, "dossier_evidence", lambda cfg, signals: (None, []))
    monkeypatch.setattr(run, "quoted_lines", lambda product, sources, plug_in=False: [])
    return held


def test_the_jev_dependency_is_evidence_when_nothing_else_is(files):
    assert run.extract_evidence(CFG, "drex", [signal()]) == [entry()]
    assert run.extract_evidence(CFG, "drex_open", [signal()]) == [entry()]


@pytest.mark.parametrize("line", ['url = os.getenv("TYPESAFE_BASE_URL")', 'BASE = "https://api.typesafe.ai/v1"',
                                  'key = os.environ["TYPESAFE_API_KEY"]'])
def test_so_is_a_line_that_calls_jev(files, line):
    files["app/config.py"] = f"import os\n{line}\n"
    assert run.extract_evidence(CFG, "drex", [signal("app/config.py", line, "code")]) == [
        entry(line, 2, "app/config.py")]


def test_under_another_product_it_offers_drex(files):
    assert run.extract_evidence(CFG, "browser", [signal()]) == [entry() | {"product": "drex"}]


def test_another_package_is_not_evidence_by_itself(files):
    files["package.json"] = '{\n  "litellm": "^1.0.0"\n}\n'
    assert run.extract_evidence(CFG, "router", [signal(snippet='"litellm": "^1.0.0"')]) == []


def test_it_is_the_last_resort(files, monkeypatch):
    found = [{"id": "e1", "quote": "found by the model"}]
    monkeypatch.setattr(run, "quoted_lines", lambda *a, **k: found)
    assert run.extract_evidence(CFG, "drex", [signal()]) == found
    monkeypatch.setattr(run, "quoted_lines", lambda *a, **k: [])
    monkeypatch.setattr(run, "dossier_evidence", lambda cfg, signals: ("docs", found))
    assert run.extract_evidence(CFG, "drex", [signal()]) == [found[0] | {"product": "docs"}]


@pytest.mark.parametrize("text", [
    '{\n  "react": "^19.0.0"\n}\n',                                    # the dependency was removed
    '{\n  "@typesafe-ai/sdk-mock-of-something": "1"\n}\n',             # another package
])
def test_the_line_must_still_be_there(files, text):
    files["package.json"] = text
    assert run.extract_evidence(CFG, "drex", [signal()]) == []


def test_a_line_with_a_key_in_it_is_never_quoted(files):
    line = 'TYPESAFE_API_KEY = "sk-abcdefghijklmnop123456"'
    files["app/config.py"] = line + "\n"
    assert run.extract_evidence(CFG, "drex", [signal("app/config.py", line, "code")]) == []


def test_not_where_an_engine_is_plugged_in(files):
    assert run.extract_evidence(CFG, "drex", [signal()], plug_in=True) == []


KEY = "a8f3k2m9q7x1b5n4c6v0z2"


@pytest.mark.parametrize("file,line", [
    # settings files: values come without quotes, redact() does not see them
    (".env", f"TYPESAFE_API_KEY={KEY}"),
    (".env.example", "TYPESAFE_API_KEY="),
    ("docker-compose.yml", f"      - TYPESAFE_API_KEY={KEY}"),
    ("Dockerfile", f"ENV TYPESAFE_API_KEY {KEY}"),
    ("config.toml", 'typesafe_base_url = "https://api.typesafe.ai"'),
    # code that carries a key in a form redact() misses
    ("app/c.py", f'URL = "https://api.typesafe.ai/v1?key={KEY}"'),
    ("app/c.py", 'os.environ["TYPESAFE_API_KEY"] = "abcdefghijklmnopqrstuvwx"'),
    ("run.js", 'fetch("https://api.typesafe.ai", {headers: {"x-api-key": "550e8400-e29b-41d4-a716"}})'),
])
def test_a_key_in_any_form_is_never_quoted(monkeypatch, files, file, line):
    added = {"filename": file, "blob_url": f"https://github.com/alice/gw/blob/s/{file}", "patch": f"@@ -0,0 +1 @@\n+{line}"}
    monkeypatch.setattr(github, "get", lambda path, params=None: [added])
    pr = signal("#5", f"{file}:1\n{line}", "pr") | {"snippet": f"{file}:1\n{line}"}
    assert run.extract_evidence(CFG, "drex", [pr]) == []


def test_the_line_of_a_pull_request_is_quoted(monkeypatch, files):
    added = {"filename": "package.json", "blob_url": "https://github.com/alice/gw/blob/s/package.json",
             "patch": f"@@ -0,0 +3 @@\n+{SDK}"}
    monkeypatch.setattr(github, "get", lambda path, params=None: [added])
    pr = signal("#5", f"package.json:3\n{SDK.strip()}", "pr")
    assert run.extract_evidence(CFG, "drex", [pr]) == [entry()]
