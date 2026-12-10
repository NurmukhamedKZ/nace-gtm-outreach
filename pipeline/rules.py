"""Pure logic: signal matching, filters, score, draft checks."""
import hashlib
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
_FIT = json.loads((ROOT / "web/fit.json").read_text())  # the dashboard reads the same file
FIT_THRESHOLD, UNGATED_THRESHOLD = _FIT["threshold"], _FIT["ungated_threshold"]
WEIGHT = {"S": 1.0, "M": 0.6, "W": 0.3}
FREE_MAIL = {"gmail", "googlemail", "outlook", "yahoo", "hotmail", "live", "icloud", "me", "proton",
             "protonmail", "qq", "163", "126", "foxmail"}
MANIFEST = re.compile(r"(requirements[^/]*\.txt|[^/]*\.toml|package\.json|setup\.(py|cfg)|Pipfile|environment\.ya?ml)$")
NOT_CODE = re.compile(r"(\.(md|mdx|rst|txt|lock|svg|snap|sql|reference|csv|tsv)|-lock\.(json|yaml)|\.min\.js)$")


# generated, copied, sample or experimental files: a dependency listed there is not what the project runs
ARTIFACT = re.compile(r"(^|/)(reports|benchmarks|fixtures|testdata|vendor|node_modules|(?<!com/)examples?|samples?"
                      r"|cookbooks?|experiments?|demos?)/|^docs?/", re.I)  # deeper "docs/" is often document code
# "name: Type" with an optional default, or the head of a class or interface
_TYPE = r"""(?:"[A-Z]\w*"|[A-Za-z_][\w.]*)(?:\[[^=]*\])?"""
DECLARATION = re.compile(
    r"""^\s*(?:(?:(?:self\.|public |private |readonly )*\w+\??\s*:\s*"""
    r"""(?="?[A-Z]|(?:str|int|float|bool|bytes|dict|list|set|tuple|object)\b|[a-z_]\w*\.[A-Z])"""
    + _TYPE + r"(?:\s*\|\s*" + _TYPE + r")*(?:\s*=(?P<default>.*?))?[,;{]?\s*$)"
    r"|class\s+\w+|(?:export\s+)?(?:interface|type)\s+\w+)")
EMPTY_DEFAULT = re.compile(r"""\s*(?:None|null|True|False|\d+|\[\]|\{\}|""|''|(?:\w+\.)?[Ff]ield\([^"']*\))?\s*""")
TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_|_test\.\w+$|\.(test|spec)\.\w+$")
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


def is_declaration(line):
    """Declaring a field or type tells what may be stored, not what the code does. A call or a named value as the
    default (model: str = "gpt-4o", router: Router = Router(...)) does count."""
    match = DECLARATION.match(re.split(r"\s+(?:#|//)", line)[0])
    return bool(match) and bool(EMPTY_DEFAULT.fullmatch(match["default"] or ""))


def dep_match(package, line):
    """A manifest line declaring the package, or a Python import of it.
    Comments, prose, author names and look-alikes ("NextPlaid") do not count."""
    line = re.split(r"(?:^|\s)(?:#|//)", line)[0]  # "# via litellm" is not a dependency
    name = re.escape(package.lower().replace("_", "-"))
    declared = (rf"^\s*(?:-\s+)?{name}(?=\[|\s*(?:[<>!~;@,]|==|=(?!\s*\[)|$))"  # requirements, conda, poetry
                rf"|[\"']{name}(?=\[|[\"']|\s*[<>=!~;@])")                      # lists, package.json, setup.py
    if re.search(declared, line.lower().replace("_", "-")):
        return True
    module = re.escape(package.lower().replace("-", "_"))
    return bool(re.match(rf"\s*(from|import)\s+{module}\b", line, re.I))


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
    if is_manifest and re.match(r'\s*\{?\s*"?(name|description|keywords|summary|authors|maintainers|test-sources'
                                r'|testpaths|packages|include|exclude)"?\s*[=:]', line):
        return None  # these keys list words, not dependencies
    is_import = line.lstrip().startswith(("import ", "from "))
    if is_manifest or is_import:
        for product, spec in cfg["products"].items():
            for package in spec.get("strong", []):
                if package.lower() != (own or "").lower() and dep_match(package, line):
                    return "S", product, package
    if is_manifest or NOT_CODE.search(path) or is_declaration(line):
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


def from_commit(signal):
    """A contributor signal taken from the person's own commit, not from the repository's files."""
    return signal["kind"] == "contributor" and bool(
        re.match(r"https://github\.com/[^/]+/[^/]+/commit/", signal["url"] or ""))


def commit_sha(signal):
    """The commit a contributor signal was taken from, or None."""
    match = from_commit(signal) and re.search(r"/commit/(\w+)", signal["url"])
    return match[1] if match else None


def still_a_signal(cfg, signal):
    """Would today's rules still record this stored signal? Issues and stars do not rest on a line of code."""
    if from_commit(signal):
        return True  # their own work, with or without a rule match: Drex reads the diffs
    if signal["kind"] == "contributor" and signal["repo"].split("/")[0].lower() != signal["login"].lower():
        return False  # a line of somebody else's files, not necessarily written by this contributor
    path, line = signal_line(signal)
    if path is None:
        return True
    if ARTIFACT.search(path):
        return False
    if any(path_match(p, path) for spec in cfg["products"].values() for p in spec.get("files", [])):
        return True
    return bool(match_line(cfg, path, line))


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
            if paired := cfg["searched_with"].get(pattern):
                terms = " ".join(f'"{term}"' for term in (words, paired.get("also")) if term)
                queries.append((f"{terms} language:{paired['language']}", "M", pattern))
                continue
            languages = [" language:python", " language:typescript"] if pattern in cfg["code_only"] else [""]
            queries += [(f'"{words}"{language}', "M", pattern) for language in languages]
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
             and not (ARTIFACT.search(f["path"]) or TEST_FILE.search(f["path"]))]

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


# --- one person's commits ---

def own_work(path):
    """A file of a commit that can say what its author works on. Code and dependency lists only: configuration
    files hold unquoted keys that redact() does not see."""
    return not (TEST_FILE.search(path) or ARTIFACT.search(path)) and bool(MANIFEST.search(path) or CODE.search(path))


def diff_url(commit_url, path):
    """The file inside the commit's page; add "R<n>" for line n of the new version."""
    return f"{commit_url}#diff-{hashlib.sha256(path.encode()).hexdigest()}"


def commit_context(commits, budget=6000):
    """Messages, paths and added lines of the commits, for Drex. Every commit gets an equal share."""
    parts = []
    for commit in commits:
        text = f"commit {commit['date'][:10]}: {commit['message']}\n"
        text += f"files: {', '.join(f['filename'] for f in commit['files'])[:300]}\n"
        for f in commit["files"]:
            added = "\n".join(x for _, x in added_lines(f["patch"]) if x.strip() and not is_comment(x))
            text += f"--- {f['filename']}\n{added[:700]}\n"
        parts.append(text[:budget // len(commits) - 1])
    return "\n".join(parts)


# --- code context: where the found thing is really used ---

IMPORT_NAMES = {"faiss-cpu": "faiss", "marker-pdf": "marker", "amazon-textract": "textract", "guardrails-ai": "guardrails",
                "llama-cpp-python": "llama_cpp", "python-quickbooks": "quickbooks", "google-cloud-documentai": "documentai"}


def signal_line(signal):
    """(path, line of code) behind a signal that rests on one, as discovery stored it."""
    kind, snippet = signal["kind"], signal["snippet"] or ""
    if kind in ("code", "dependency"):
        return signal["ref"], snippet
    if kind in ("pr", "contributor"):  # "path:line", then the text
        head, _, rest = snippet.partition("\n")
        return head.rpartition(":")[0], rest.split("\n")[0]
    return None, None


def wanted(cfg, signals):
    """What to look for in the code: ("S", package) and ("M", pattern) behind the signals, or,
    for a signal without a line (stargazer, config file), everything of its product."""
    found = set()
    for signal in signals:
        path, line = signal_line(signal)
        match = match_line(cfg, path, line) if path else None
        if match:
            found.add((match[0], match[2]))
    if not found:
        for signal in signals:
            spec = cfg["products"].get(signal["product"], {})
            found |= {("S", p) for p in spec.get("strong", [])} | {("M", p) for p in spec.get("medium", [])}
    return sorted(found)


SECRET = re.compile(r"""(?i)((?:key|token|secret|passw(?:or)?d)\w*["']?\s*[:=]\s*["'])[^"'\s]{8,}"""
                    r"""|(\bbearer\s+)[\w.~+/=-]{16,}"""
                    r"""|(://[^/\s:@"']+:)[^@/\s"']+(?=@)"""  # postgres://user:password@host
                    r"""|\b(?:sk-|sk_live_|sk_test_|ghp_|github_pat_|hf_|tvly-|gsk_|AKIA|xox[bp]-|AIza|eyJ)[\w.-]{12,}""")
SECRET_NAME = re.compile(r"(?i)api_?key|secret|passw|(?:access|auth)_?token")


def redact(line):
    """Public code sometimes carries a real key: it must not travel on into models, the database or a letter."""
    line = SECRET.sub(lambda m: (m[1] or m[2] or m[3] or "") + "<redacted>", line)
    if SECRET_NAME.search(line):  # os.getenv("API_KEY", "the-real-one-9f3a...")
        line = re.sub(r"""(["'])(?=[^"'\s]*\d)[^"'\s]{16,}\1""", r"\1<redacted>\1", line)
    return line


def imported(lines, i):
    """(names bound by the import at line i, the lines it spans): also multi-line and require() imports."""
    start = end = i
    if lines[i].lstrip().startswith("}"):  # the last line of a multi-line JS import
        while start > 0 and i - start < 30 and "{" not in lines[start]:
            start -= 1
    elif lines[i].rstrip().endswith("("):
        while end < len(lines) - 1 and end - i < 30 and ")" not in lines[end]:
            end += 1
    text = " ".join(re.split(r"\s#|\s//", x[:500])[0] for x in lines[start:end + 1])
    clause = re.search(r"(?:const|let|var)\s+(.+?)=\s*(?:await\s+)?(?:require|import)\(", text) \
        or re.search(r"\bimport\b\s*(.+?)(?:\bfrom\b|$)", text)
    words = [re.findall(r"\w+", part) for part in (clause[1].split(",") if clause else [])]
    return {w[-1] for w in words if w}, range(start, end + 1)  # "A as B" binds B


def needles(patterns):
    """A plain word of each pattern, lower case: a file without any of them need not go through the regexes."""
    return {max(re.findall(r"\w+", IMPORT_NAMES.get(p, p).replace("-", " ")), key=len).lower() for _, p in patterns}


def usages(lines, patterns):
    """(indexes of the lines that use one of the patterns, True if more than an import was found)."""
    names, imports, spans, used = set(), [], set(), []
    packages = [IMPORT_NAMES.get(p, p) for level, p in patterns if level == "S"]
    # a minified or generated line would only slow the regexes down
    code = [(i, line) for i, line in enumerate(lines) if len(line) <= 500 and not is_comment(line)]
    for i, line in code:
        for package in packages:
            if package.startswith("@"):
                hit = re.search(rf"""(?:from\s+|require\(|import\()\s*["']{re.escape(package)}""", line)
            else:
                module = "[._]".join(map(re.escape, re.split(r"[-_]", package)))
                hit = re.match(rf"""\s*(?:from\s+{module}\b|import\s+{module}\b|from\s+[\w.]+\s+import\s+{module}\b)""",
                               line, re.I) or re.search(rf"""(?:from\s+|require\()["']{re.escape(package)}["'/]""", line)
            if hit:
                bound, span = imported(lines, i)
                names |= bound
                spans |= set(span)
                imports.append(i)
    bound = re.compile(rf"\b(?:{'|'.join(map(re.escape, names))})\b") if names else None
    for i, line in code:
        if i in spans or line.lstrip().startswith(("import ", "from ")) or is_declaration(line):
            continue
        if (bound and bound.search(line)) or any(level == "M" and find(p, line) for level, p in patterns):
            used.append(i)
    return (used, True) if used else (imports, False)


def fragment(lines, indexes, budget):
    """The code around up to three usages, as (line number, text), within `budget` characters."""
    keep = sorted({j for i in indexes[:3] for j in range(max(0, i - 8), min(len(lines), i + 14))})
    out, size = [], 0
    for j in keep:
        text = lines[j][:200]
        size += len(text) + 1
        if size > budget:
            break
        out.append((j + 1, text))
    return out


# --- filter ---

def is_bot(login, kind=None):
    """Bots and service accounts."""
    login = login.lower()
    return kind == "Bot" or login.startswith("svc-") or login.endswith(("[bot]", "-bot", "-robot", "-ci")) or \
        login in ("dependabot", "renovate", "web-flow", "claude", "copilot", "actions-user")


def excluded_owner(cfg, full_name):
    return full_name.split("/")[0].lower() in {o.lower() for o in cfg["exclude_owners"]}


def alive(commits, now):
    """A human committed to the default branch in the last 90 days (newest first, as GitHub lists them).
    pushed_at is no proof: dependabot branches move it too."""
    for commit in commits:
        author = commit.get("author") or {}
        if not is_bot(author.get("login") or commit["commit"]["author"]["name"] or "", author.get("type")):
            return age_days(commit["commit"]["committer"]["date"], now) <= 90
    return False  # ponytail: a repo whose last 50 commits are all bots counts as dead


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
    if excluded_owner(cfg, repo["full_name"]):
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


def tool_vendor(cfg, login, company_, email):
    """Works for a vendor of competing tools: by company, email domain or a login tag such as "-berri"."""
    login = login.lower()
    if any(login.startswith(t) if t.endswith("-") else login.endswith(t) for t in cfg["vendor_login_tags"]):
        return True
    name = (company_ or "").lower().lstrip("@ ")
    domain = (email or "").partition("@")[2].lower().split(".")[:-1]  # "googlemail" is not "google"
    badge = r"\b(mvp|expert|student|ambassador|alumni|alumnus|ex)\b"  # "Google Developer Expert" works elsewhere
    if re.search(badge, name) or "alumni" in domain:
        return False
    return any(re.match(rf"{re.escape(vendor)}(?![a-z])", name) or vendor in domain for vendor in cfg["vendors"])


# A project that says it runs on the user's machine is not offered a cloud API. Topics, and only the opening of the
# README (a "run locally" line further down is a setup step, not what the project is).
# ponytail: phrase list, no model, misses projects that never say it; a separate Drex call (not a fourth question in
# the same one, it shifts the other answers) if the misses show up in labeling.
LOCAL_TOPICS = {"local-first", "offline-first", "on-device", "air-gapped", "local-llm"}
LOCAL_README = re.compile(
    r"(100%|fully|completely|entirely|purely)\s+(local|offline|on-device)"
    r"|local-first|offline-first|\bno cloud\b|(works|runs|run)\s+(entirely\s+)?offline|air-gapped|on-device"
    r"|never\s+leaves?\s+your\s+(machine|device|computer|laptop)|without\s+(any\s+)?(cloud|internet|api keys?)",
    re.IGNORECASE)


def local_only(topics, readme):
    """Does the project say it works without a cloud?"""
    return bool(LOCAL_TOPICS & {t.lower() for t in topics or []} or LOCAL_README.search((readme or "")[:2500]))


def company(profile_company, email, org):
    domain = email.split("@")[-1] if email else None
    if domain and domain.split(".")[0] in FREE_MAIL:
        domain = None
    return (profile_company or "").strip().lstrip("@").strip() or domain or org


# --- score ---

def freshness(stamp, now):
    age = age_days(stamp, now)
    return 1.0 if age <= 7 else max(0.3, 1.0 - 0.7 * (age - 7) / 53)


def threshold(drex_raw):
    """The bar for drex_fit. Three factors multiplied give much smaller numbers than two, which is what older stored
    scores have: from before the gate existed, or, for a requested repository and an issue author, from before it
    counted for them (no "gated" mark). Same rule as web/lib/logic.ts."""
    marked = drex_raw.get("requested") or drex_raw.get("issue_author")
    gated = "uses_not_provides" in (drex_raw.get("answers") or {}) and (drex_raw.get("gated") or not marked)
    return FIT_THRESHOLD if gated else UNGATED_THRESHOLD


def reach(stars, followers, is_org):
    return min(1.0, 0.4 + 0.15 * math.log10(1 + (stars or 0) + (followers or 0)) + (0.1 if is_org else 0))


def group(signals, pushed_at, now):
    """One person's signals -> best signal, signal_sum, freshness."""
    best = max(signals, key=lambda s: (WEIGHT[s["strength"]], s["updated_at"] or ""))
    # a PR or issue is dated by itself; for code and stars the repo's last push is the activity
    activity = max((s["updated_at"] if s["kind"] in ("pr", "issue") or from_commit(s)
                    else pushed_at.get(s["repo"]) or s["updated_at"])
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
    for e in evidence:  # a commit message may be quoted whole, its numbers back nothing else
        text = text.replace(e.get("commit") or "\0", " ")
    text = re.sub(r"https?://\S+", " ", text)
    # numbers must come from the repository itself, not from Haiku's comments about it
    known = " ".join(map(str, facts.values())) + " " + " ".join(
        f"{e.get('quote')} {e.get('file')} {e.get('line')}" for e in evidence)
    # 0.8 is the fallback threshold from the spec and the default template, not a claim about Nace
    unknown = numbers(text) - numbers(known) - {"0.8"}
    problems = []
    if unknown:
        problems.append(f"numbers that are not in FACTS or EVIDENCE: {', '.join(sorted(unknown))}")
    # "the e2 call": our own numbering of the evidence means nothing to the reader
    quoted = " ".join(str(e.get("quote")) for e in evidence)
    if any(re.search(rf"\b{e['id']}\b", text) and e["id"] not in quoted for e in evidence):
        problems.append("never mention the evidence ids (e1, e2): name the file or quote the line instead")
    if re.search(r"#1(?!\d)", text):
        problems.append('never claim "#1"')
    if channel_ == "email" and (tracking > 1 or code != 1 or foreign):  # an ask for a pull request carries no LINK
        problems.append("the body needs one EVIDENCE url, copied as is, and LINK at most once")
    if channel_ == "github" and (tracking or code or foreign):
        problems.append("a GitHub comment must not contain links")
    return kept, problems
