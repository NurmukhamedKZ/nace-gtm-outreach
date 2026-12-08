"""Pure logic: signal matching, filters, score, draft checks."""
import json
import math
import re
import traceback
from collections import Counter
from datetime import datetime, timedelta, timezone
from itertools import zip_longest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
WEIGHT = {"S": 1.0, "M": 0.6, "W": 0.3}
FREE_MAIL = {"gmail", "googlemail", "outlook", "yahoo", "hotmail", "live", "icloud", "me", "proton",
             "protonmail", "qq", "163", "126", "foxmail"}
MANIFEST = re.compile(r"(requirements[^/]*\.txt|[^/]*\.toml|package\.json|setup\.(py|cfg)|Pipfile|environment\.ya?ml)$")
NOT_CODE = re.compile(r"(\.(md|mdx|rst|txt|lock|svg|snap|sql|reference|csv|tsv)|-lock\.(json|yaml)|\.min\.js)$")


# generated, copied or sample files: a dependency listed there is not the project's own
ARTIFACT = re.compile(r"(^|/)(reports|benchmarks|fixtures|testdata|vendor|node_modules)/", re.I)
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_|_test\.\w+$|\.(test|spec)\.\w+$")
SAMPLE = re.compile(r"(^|/)(examples?|demos?|docs?|cookbook)/", re.I)
CODE = re.compile(r"\.(py|ts|tsx|js|jsx|mjs|go|rs|java|kt|rb|php|cs)$")
AI_PATH = re.compile(r"llm|agent|model|rout|rag|retriev|classif|prompt|chat|extract|ocr|browser|judge|eval|openai|anthropic", re.I)


def load_config():
    return yaml.safe_load((Path(__file__).parent / "signals.yaml").read_text())


def now_utc():
    return datetime.now(timezone.utc)


def iso(moment):
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def age_days(stamp, now):
    return (now - datetime.fromisoformat(stamp)).total_seconds() / 86400


def describe(error):
    """An error for the logs, which are public: type, HTTP status and place, never the message
    (it may carry a login or an email). The full text of a failed run is in pipeline_runs.error."""
    status = getattr(getattr(error, "response", None), "status_code", None)
    here = [f for f in traceback.extract_tb(error.__traceback__) if Path(f.filename).parent == Path(__file__).parent]
    place = f" at {Path(here[-1].filename).name}:{here[-1].lineno}" if here else ""
    return f"{type(error).__name__}{f' {status}' if status else ''}{place}"


# --- matching ---

def find(pattern, text):
    """Smart-case search that does not match inside a longer word ("aml" in "yaml")."""
    flags = 0 if any(c.isupper() for c in pattern) else re.I
    head = r"(?<![A-Za-z])" if pattern[0].isalpha() else ""
    tail = r"(?:s|ing|ed)?(?![A-Za-z])" if pattern[-1].isalpha() else ""
    return re.search(head + re.escape(pattern) + tail, text.replace("'", '"'), flags)


def is_comment(line):
    return line.lstrip().startswith(("#", "//", "/*", "* ", "<!--"))


def dep_match(package, line):
    """A manifest line naming the package, or a Python import of it. Comments do not count."""
    line = re.split(r"(?:^|\s)(?:#|//)", line)[0]  # "# via litellm" is not a dependency
    name = package.lower().replace("_", "-")
    if re.search(rf"(?<![\w@/.-]){re.escape(name)}(?![\w.-])", line.lower().replace("_", "-")):
        return True
    return bool(re.match(rf"\s*(from|import)\s+{re.escape(name.replace('-', '_'))}\b", line, re.I))


def path_match(pattern, path):
    return f"/{pattern}/" in f"/{path}/"


def added_lines(patch):
    """(line number in the new file, text) for every added line of a unified diff."""
    number = 0
    for line in (patch or "").splitlines():
        if line.startswith("@@"):
            number = int(re.search(r"\+(\d+)", line).group(1))
        elif line.startswith("+"):
            yield number, line[1:]
            number += 1
        elif not line.startswith(("-", "\\")):
            number += 1


def match_line(cfg, path, line, own=None):
    """Best (strength, product, pattern) for one line of code, or None. `own` is the repo's own package."""
    if is_comment(line):
        return None
    is_manifest = bool(MANIFEST.search(path))
    if is_manifest and re.match(r'\s*"?(name|description|keywords|summary)"?\s*[=:]', line):
        return None  # "style guidance for notes" is prose, not a dependency
    is_import = line.lstrip().startswith(("import ", "from "))
    if is_manifest or is_import:
        for product, spec in cfg["products"].items():
            for package in spec.get("strong", []):
                if package.lower() != (own or "").lower() and dep_match(package, line):
                    return "S", product, package
    if is_manifest or NOT_CODE.search(path):
        return None
    for product, spec in cfg["products"].items():
        for pattern in spec.get("medium", []):
            if find(pattern, line):
                return "M", product, pattern
    return None


def scan_files(cfg, files, own=None):
    """Strongest signal in the files of a PR (GitHub `pulls/N/files` items). Tests are ignored."""
    code, added = [], []
    for f in files:
        path = f["filename"]
        if TEST_FILE.search(path) or ARTIFACT.search(path):
            continue
        code += [(match_line(cfg, path, text, own), path, number, text)
                 for number, text in added_lines(f.get("patch"))]
        if f.get("status") == "added":  # editing an existing AGENTS.md says nothing about the author
            added += [(("M", product, pattern), path, 1, path) for product, spec in cfg["products"].items()
                      for pattern in spec.get("files", []) if path_match(pattern, path)]
    hits = [h for h in code + added if h[0]]
    if not hits:
        return None
    # max() keeps the first of equals, so a code line wins over a file name
    (strength, product, pattern), path, number, text = max(hits, key=lambda h: WEIGHT[h[0][0]])
    return {"strength": strength, "product": product, "pattern": pattern, "file": path, "line": number,
            "text": text.strip()}


def scan_weak(cfg, text):
    for product, spec in cfg["products"].items():
        for phrase in spec.get("weak", []):
            hit = find(phrase, text)
            if hit:
                return {"strength": "W", "product": product,
                        "text": text[max(0, hit.start() - 100):hit.end() + 200].strip()}
    return None


def code_queries(cfg):
    """Code search queries, interleaved so that a short run still covers every product."""
    per_product = []
    for product, spec in cfg["products"].items():
        queries = []
        for package in spec.get("strong", []):
            manifests = ["package.json"] if package.startswith("@") else ["requirements.txt", "pyproject.toml"]
            queries += [(f'"{package}" filename:{m}', "S", package) for m in manifests]
        for pattern in spec.get("medium", []):
            words = re.sub(r"[^\w.\- ]+", " ", pattern).strip()  # code search ignores punctuation anyway
            queries.append((f'"{words}"', "M", pattern))
        queries += [(f"{'path' if '/' in p else 'filename'}:{p}", "files", p) for p in spec.get("files", [])]
        per_product.append([{"q": q, "level": level, "pattern": pattern, "product": product}
                            for q, level, pattern in queries])
    return [q for group_ in zip_longest(*per_product) for q in group_ if q]


# --- one repository ---

def repo_name(text):
    """owner/name and nothing else: it goes into API paths (same rule as web/lib/logic.ts)."""
    return bool(re.fullmatch(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+", text)) and text.split("/")[1] not in (".", "..")


def pick_files(tree, manifests, code):
    """Which files of a repository tree to read: dependency lists, then the code most likely to call a model."""
    paths = [f["path"] for f in tree if f["type"] == "blob" and f.get("size", 0) < 200_000
             and not (ARTIFACT.search(f["path"]) or TEST_FILE.search(f["path"]) or SAMPLE.search(f["path"]))]

    def depth(path):
        return path.count("/"), path

    # ponytail: a handful of files by name, download the tarball if signals get missed
    return (sorted((p for p in paths if MANIFEST.search(p)), key=depth)[:manifests]
            + sorted((p for p in paths if CODE.search(p) and not MANIFEST.search(p)),
                     key=lambda p: (not AI_PATH.search(p), depth(p)))[:code])


def rank_hits(hits):
    """Strongest first; among equals code before a dependency list, then the product seen most often."""
    often = Counter(h["product"] for h in hits)
    return sorted(hits, reverse=True,
                  key=lambda h: (WEIGHT[h["strength"]], not MANIFEST.search(h["path"]), often[h["product"]]))


# --- filter ---

def is_bot(login, kind=None):
    login = login.lower()
    return kind == "Bot" or login.endswith(("[bot]", "-bot", "-robot")) or \
        login in ("dependabot", "renovate", "web-flow", "claude", "copilot")


def repo_blocked(repo, cfg, now, seed=False):
    """Reason to ignore a repo, or None. Seed repos skip the name and owner rules."""
    if repo["fork"]:
        return "fork"
    if repo["archived"]:
        return "archived"
    if not repo["pushed_at"] or age_days(repo["pushed_at"], now) > 60:
        return "stale"
    if seed:
        return None
    if repo["full_name"].split("/")[0].lower() in {o.lower() for o in cfg["exclude_owners"]}:
        return "excluded_owner"
    text = f"{repo['full_name']} {repo['description'] or ''}".lower()
    if any(find(term, text) for term in cfg["negative"]):
        return "negative"
    return None


# --- people ---

def usable_email(email):
    email = (email or "").strip().lower()
    domain = email.rpartition("@")[2]
    # commits often carry a machine name such as alice@alices-mbp.local
    deliverable = "." in domain and not domain.endswith((".local", ".lan", ".localdomain", ".internal", ".home"))
    return email if "@" in email and "noreply" not in email and deliverable else None


def works_for(company_, email, owner):
    """Does the company field or the email domain name this GitHub owner (berri.ai ~ BerriAI)?"""
    def plain(text):
        return re.sub(r"[^a-z0-9]", "", text.lower())

    return any(plain(value).startswith(plain(owner)) for value in (company_, (email or "").partition("@")[2]) if value)


def company(profile_company, email, org):
    domain = email.split("@")[-1] if email else None
    if domain and domain.split(".")[0] in FREE_MAIL:
        domain = None
    return (profile_company or "").strip().lstrip("@").strip() or domain or org


# --- score ---

def freshness(stamp, now):
    age = age_days(stamp, now)
    return 1.0 if age <= 7 else max(0.3, 1.0 - 0.7 * (age - 7) / 53)


def reach(stars, followers, is_org):
    return min(1.0, 0.4 + 0.15 * math.log10(1 + (stars or 0) + (followers or 0)) + (0.1 if is_org else 0))


def group(signals, pushed_at, now):
    """One person's signals -> best signal, signal_sum, freshness."""
    best = max(signals, key=lambda s: (WEIGHT[s["strength"]], s["updated_at"] or ""))
    # a PR or issue is dated by itself; for code and stars the repo's last push is the activity
    activity = max((s["updated_at"] if s["kind"] in ("pr", "issue") else pushed_at.get(s["repo"]) or s["updated_at"])
                   or iso(now - timedelta(days=60)) for s in signals)
    return {"best": best, "signal_sum": round(sum(WEIGHT[s["strength"]] for s in signals), 2),
            "freshness": freshness(activity, now)}


def channel(best, stars):
    return "github" if best["kind"] in ("issue", "discussion") and (stars or 0) >= 500 else "email"


# --- draft checks ---

def numbers(text):
    return set(re.findall(r"(?<![A-Za-z\d.])\d+(?:[.,]\d+)*", text))


def check_draft(body, claims, evidence, facts, link, channel_):
    """Keep only verifiable claims; list the problems worth one regeneration."""
    sources = {f"fact:{k}" for k in facts} | {f"evidence:{e['id']}" for e in evidence}
    kept = [c for c in claims or [] if isinstance(c, dict) and c.get("source") in sources
            and isinstance(c.get("quote"), str) and c["quote"] and c["quote"] in body]
    text, tracking, code = body, 0, 0
    for url in sorted({e["url"] for e in evidence} | {link}, key=len, reverse=True):  # "#L42" before "#L4"
        if url == link:
            tracking = text.count(url)
        else:
            code += text.count(url)
        text = text.replace(url, " ")
    foreign = "://" in text
    text = re.sub(r"https?://\S+", " ", text)
    # numbers must come from the repository itself, not from Haiku's comments about it
    known = " ".join(map(str, facts.values())) + " " + " ".join(
        f"{e.get('quote')} {e.get('file')} {e.get('line')}" for e in evidence)
    # 0.8 is the fallback threshold from the spec and the default template, not a claim about Nace
    unknown = numbers(text) - numbers(known) - {"0.8"}
    problems = []
    if unknown:
        problems.append(f"numbers that are not in FACTS or EVIDENCE: {', '.join(sorted(unknown))}")
    if re.search(r"#1(?!\d)", text):
        problems.append('never claim "#1"')
    if channel_ == "email" and (tracking != 1 or code != 1 or foreign):
        problems.append("the body needs exactly two links: LINK once and one EVIDENCE url, copied as is")
    if channel_ == "github" and (tracking or code or foreign):
        problems.append("a GitHub comment must not contain links")
    return kept, problems
