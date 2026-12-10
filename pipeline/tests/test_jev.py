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
