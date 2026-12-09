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
