"""Sources of signals: seed repos, code and commit search, stargazers, and one repository asked for by the user."""
import base64
import logging
import re
import sys
from datetime import timedelta
from functools import lru_cache
from urllib.parse import quote

import db
import github
import rules

log = logging.getLogger("discover")
SEED_PAGES = 3  # ponytail: at most 300 most recently updated items per seed repo per run, GH Archive for all of them

STARGAZERS = """
query($owner: String!, $name: String!) {
  repository(owner: $owner, name: $name) {
    stargazers(first: 100, orderBy: {field: STARRED_AT, direction: DESC}) {
      edges { starredAt node { login repositories(first: 3, privacy: PUBLIC, ownerAffiliations: OWNER, isFork: false,
          orderBy: {field: PUSHED_AT, direction: DESC}) {
        nodes { nameWithOwner name description stargazerCount pushedAt isArchived } } } }
    }
  }
}"""


COMMITS, BULK = 5, 50

BLAME = """
query($owner: String!, $name: String!, $path: String!, $file: String!) {
  repository(owner: $owner, name: $name) {
    file: object(expression: $file) { ... on Blob { text } }
    defaultBranchRef { target { ... on Commit { blame(path: $path) {
      ranges { startingLine endingLine commit { author { user { login } } } } } } } }
  }
}"""


def line_author(full_name, path, line):
    """Who last wrote the line, by git blame. None if that is not a person we can name (a bot, an unknown email)
    or GitHub does not tell: the caller has its own guess then."""
    owner, name = full_name.split("/")
    try:
        data = github.graphql(BLAME, {"owner": owner, "name": name, "path": path, "file": f"HEAD:{path}"})["repository"]
        rows = list(enumerate(data["file"]["text"].split("\n"), 1))
        # the line itself first: "transformers" is also inside "sentence-transformers". A search fragment may
        # start mid-line, hence the second try
        number = next((n for n, x in rows if x.strip() == line), None) or next(n for n, x in rows if line in x)
        ranges = data["defaultBranchRef"]["target"]["blame"]["ranges"]
        found = next(r for r in ranges if r["startingLine"] <= number <= r["endingLine"])
        login = found["commit"]["author"]["user"]["login"]
    except Exception as error:  # no access, a timeout, a file that moved: never lose the signal over it
        log.info("no blame: %s", rules.describe(error))
        return None
    return None if rules.is_bot(login) else login


def work_files(files):
    """The files of a commit that show its author's work, the likeliest to call a model first, secrets cut out.
    Nothing for a commit of 50+ files."""
    if len(files) > BULK:
        return []
    kept = [{"filename": f["filename"], "status": f.get("status"),
             # one diff line stays one line, whatever separators it holds
             "patch": "\n".join(rules.redact(" ".join(x.splitlines())[:500]) for x in f["patch"].split("\n"))}
            for f in files if f.get("patch") and rules.own_work(f["filename"])]
    kept = [f for f in kept if any(x.strip() for _, x in rules.added_lines(f["patch"]))]
    return sorted(kept, key=lambda f: (not rules.AI_PATH.search(f["filename"]), not rules.CODE.search(f["filename"])))


def read_commit(full_name, sha, listed=None):
    """One commit as `own_commits` returns it, or None: gone, or nothing in it shows its author's work."""
    try:
        data = github.get(f"/repos/{full_name}/commits/{sha}")
    except Exception as error:
        status = getattr(getattr(error, "response", None), "status_code", 0)
        if not (github.is_gone(error) or status >= 500):  # GitHub fails on some very large diffs
            raise
        return None
    kept = work_files(data.get("files") or [])
    if not kept:
        return None
    about = listed or data
    message = about["commit"]["message"].strip().split("\n")[0]
    return {"url": about["html_url"], "date": about["commit"]["committer"]["date"],
            "message": rules.redact(message)[:100], "files": kept}


@lru_cache(maxsize=64)  # `--repo` asks about the same person at discovery, scoring and evidence
def own_commits(full_name, login, first=None):
    """The person's latest commits in the repository, newest first, with only the files that can show their work,
    secrets cut out. Merges and reverts bring back other people's lines. `first` is the sha of the commit that made
    them a lead: it goes in front, however many came after it.
    ponytail: a commit of 50+ files is taken for a move or a vendored tree; a smaller move still counts as theirs."""
    if first:
        latest = own_commits(full_name, login)
        found = next((c for c in latest if c["url"].endswith(f"/{first}")), None) or read_commit(full_name, first)
        return (((found,) if found else ()) + tuple(c for c in latest if c is not found))[:COMMITS]
    try:
        listed = github.get(f"/repos/{full_name}/commits", {"author": login, "per_page": 20})
    except Exception as error:
        if not github.is_gone(error):
            raise
        return ()
    own = [c for c in listed
           if len(c.get("parents") or []) < 2 and not re.match(r"revert\b", c["commit"]["message"], re.I)]
    return tuple(commit for item in own[:COMMITS] if (commit := read_commit(full_name, item["sha"], item)))


def repo_row(data, full_name=None):
    return {"full_name": full_name or data["full_name"], "description": data["description"],
            "stars": data["stargazers_count"], "is_org": int(data["owner"]["type"] == "Organization"),
            "fork": int(data["fork"]), "archived": int(data["archived"]), "pushed_at": data["pushed_at"]}


class Discover:
    def __init__(self, conn, cfg):
        self.conn, self.cfg, self.now = conn, cfg, rules.now_utc()
        self.dirty = set()  # logins with a new or updated signal
        self.errors = self.ok = 0
        self.staff = set()  # owners and members of a seed repo seen in this run
        self._repos = {}

    def repo(self, full_name):
        if full_name not in self._repos:
            data = github.get(f"/repos/{full_name}")
            if data.get("private"):  # a personal token can read private repos, we use public data only
                raise ValueError("repository not found or not public")
            self._repos[full_name] = repo_row(data, full_name)
            db.save_repo(self.conn, self._repos[full_name])
        return self._repos[full_name]

    def add(self, login, **signal):
        if db.blocked(self.conn, login, None, self.now):
            return
        signal["snippet"] = signal["snippet"][:500]
        if db.upsert_signal(self.conn, signal | {"login": login}):
            self.dirty.add(login)

    def each(self, source, items, handle, rotate=False):
        """Process items one by one. A cursor that filters by time moves only if nothing failed;
        a `rotate` cursor just says whose turn it was."""
        self.ok += 1
        failed = False
        for item in items:
            try:
                handle(item)
            except Exception as error:
                log.warning("%s: item failed: %s", source, rules.describe(error))
                failed = failed or not github.is_gone(error)
                self.errors += 1
        if rotate or not failed:
            db.set_cursor(self.conn, source, rules.iso(self.now))

    def source_failed(self, source):
        log.error("%s failed: %s", source, rules.describe(sys.exception()))
        self.errors += 1

    # --- seed repos ---

    def seed(self):
        for full_name in self.cfg["seed_repos"]:
            source = f"repo:{full_name}"
            try:
                if rules.repo_blocked(self.repo(full_name), self.cfg, self.now, seed=True):
                    continue
                since = max(db.get_cursor(self.conn, source), rules.iso(self.now - timedelta(days=60)))
                items = []
                for page in range(1, SEED_PAGES + 1):
                    batch = github.get(f"/repos/{full_name}/issues", {
                        "state": "open", "since": since, "sort": "updated", "direction": "desc",
                        "per_page": 100, "page": page})
                    items += batch
                    if len(batch) < 100:
                        break
                log.info("%s: %s open issues and PRs since %s", full_name, len(items), since)
                self.each(source, items, lambda item: self.seed_item(full_name, item))
            except Exception:
                self.source_failed(source)

    def seed_item(self, full_name, item):
        user = item["user"] or {}
        login = user.get("login")
        if not login or rules.is_bot(login, user.get("type")):
            return
        if item.get("author_association") in ("OWNER", "MEMBER", "COLLABORATOR"):
            self.staff.add(login)
        kind = "pr" if "pull_request" in item else "issue"
        ref = f"#{item['number']}"
        if db.signal_seen(self.conn, full_name, kind, ref, item["updated_at"]):
            return
        if kind == "pr":
            files = github.get(f"/repos/{full_name}/pulls/{item['number']}/files", {"per_page": 100})
            hit = rules.scan_files(self.cfg, files, own=full_name.split("/")[1])
            snippet = hit and f"{hit['file']}:{hit['line']}\n{hit['text']}"
        else:
            hit = rules.scan_weak(self.cfg, f"{item['title']}\n{item['body'] or ''}")
            snippet = hit and f"{item['title']}\n{hit['text']}"
        if hit:
            self.add(login, repo=full_name, product=hit["product"], strength=hit["strength"], kind=kind, ref=ref,
                     url=item["html_url"], snippet=snippet, updated_at=item["updated_at"])

    # --- one repository asked for by the user: core API only, the code search quota is the scheduled run's ---

    def open_items(self, full_name):
        """Up to 30 of the freshest open PRs and 30 issues, handled like a seed repo's."""
        prs, issues = [], []
        for page in range(1, 4):  # ponytail: looks at 300 items at most to find 30 of each
            batch = github.get(f"/repos/{full_name}/issues", {
                "state": "open", "sort": "updated", "direction": "desc", "per_page": 100, "page": page})
            prs += [i for i in batch if "pull_request" in i]
            issues += [i for i in batch if "pull_request" not in i]
            if len(batch) < 100 or min(len(prs), len(issues)) >= 30:
                break
        prs, issues = prs[:30], issues[:30]
        for item in prs + issues:
            try:
                self.seed_item(full_name, item)
            except Exception as error:
                log.warning("open item failed: %s", rules.describe(error))
                self.errors += 1
        return prs, issues

    def hits(self, repo, manifests, code):
        """Signals in the repository's own files, one per file and product, strongest first."""
        full_name, found = repo["full_name"], {}
        try:
            tree = github.get(f"/repos/{full_name}/git/trees/HEAD", {"recursive": 1})["tree"]
        except Exception as error:
            if not github.is_gone(error):
                raise
            return []  # empty repository
        for path in rules.pick_files(tree, manifests, code):
            try:
                data = github.get(f"/repos/{full_name}/contents/{quote(path)}")
                text = base64.b64decode(data["content"]).decode(errors="replace")
            except Exception as error:
                log.warning("repository file failed: %s", rules.describe(error))
                continue
            for number, line in enumerate(text.splitlines(), 1):
                match = rules.match_line(self.cfg, path, line, own=full_name.split("/")[1])
                if match:
                    found.setdefault((path, match[1]), {
                        "strength": match[0], "product": match[1], "path": path, "line": number,
                        "text": line.strip()[:200], "url": f"{data['html_url']}#L{number}"})
        return rules.rank_hits(list(found.values()))

    def own_hits(self, login):
        """(repo, signals) from the person's 3 most recently pushed repositories that are not forks."""
        repos = github.get(f"/users/{login}/repos", {"type": "owner", "sort": "pushed", "per_page": 30})
        for data in [r for r in repos if not r["fork"]][:3]:
            repo = repo_row(data)
            if rules.repo_blocked(repo, self.cfg, self.now):
                continue
            hits = self.hits(repo, 3, 5)
            if hits:
                db.save_repo(self.conn, repo)
                return repo, hits
        return None, []

    def contributor(self, login, repo, hits):
        top = hits[0]
        # signal_sources reads the first two lines back: "path:line", then the text of that line
        snippet = f"{top['path']}:{top['line']}\n{top['text']}" + "".join(
            f"\nalso {h['path']}:{h['line']}: {h['text']}" for h in hits[1:3])
        self.add(login, repo=repo["full_name"], product=top["product"], strength=top["strength"],
                 kind="contributor", ref=login, url=top["url"], snippet=snippet, updated_at=repo["pushed_at"])

    def committer(self, login, repo, commits):
        """A signal from their own added lines: the strongest rule match, else just their newest work, which Drex
        then reads as diffs."""
        name = repo["full_name"].split("/")[1]
        hits = [(hit, c) for c in commits if (hit := rules.scan_files(self.cfg, c["files"], own=name))]
        if hits:
            hit, commit = max(hits, key=lambda h: rules.WEIGHT[h[0]["strength"]])  # the newest of equals
        else:
            commit = commits[0]
            path = commit["files"][0]["filename"]
            number = next(n for n, x in rules.added_lines(commit["files"][0]["patch"]) if x.strip())
            # shown in the dashboard: the commit's message says more than whichever line comes first
            hit = {"strength": "W", "product": "none", "file": path, "line": number,
                   "text": f"commit: {commit['message']}"}
        self.add(login, repo=repo["full_name"], product=hit["product"], strength=hit["strength"], kind="contributor",
                 ref=login, url=f"{rules.diff_url(commit['url'], hit['file'])}R{hit['line']}",
                 snippet=f"{hit['file']}:{hit['line']}\n{hit['text'][:200]}", updated_at=commit["date"])

    # --- code search ---

    def code(self, max_queries):
        queries = rules.code_queries(self.cfg)
        # `search_first` every time, then never-run queries, then the longest-waiting ones: the next slice
        first = self.cfg["search_first"]
        queries.sort(key=lambda q: (q["pattern"] not in first, db.get_cursor(self.conn, f"code:{q['q']}")))
        for query in queries[:max_queries]:
            source = f"code:{query['q']}"
            try:
                items = github.search_code(query["q"])
                log.info("%s: %s hits", source, len(items))
                self.each(source, items, lambda item: self.code_item(query, item), rotate=True)
            except Exception:
                self.source_failed(source)
                db.set_cursor(self.conn, source, rules.iso(self.now))  # do not let it block the other queries

    def code_item(self, query, item):
        full_name, path = item["repository"]["full_name"], item["path"]
        if item["repository"].get("fork") or rules.ARTIFACT.search(path):
            return
        # code search is fuzzy, so check that the pattern is really there
        lines = [line for m in item.get("text_matches", []) for line in m["fragment"].splitlines()]
        pattern, level = query["pattern"], query["level"]
        if level == "S":  # match_line also rejects prose keys and declarations, so a later real line can win
            snippet = next((line for line in lines
                            if rules.dep_match(pattern, line) and rules.match_line(self.cfg, path, line)), None)
        elif level == "M":
            snippet = next((line for line in lines
                            if rules.find(pattern, line) and rules.match_line(self.cfg, path, line)), None)
        else:
            snippet = path if rules.path_match(pattern, path) else None
        if snippet is None:
            return
        repo = self.repo(full_name)
        if rules.repo_blocked(repo, self.cfg, self.now):
            return
        commits = github.get(f"/repos/{full_name}/commits", {"path": path, "per_page": 1})
        if not commits:
            return
        kind, updated = "dependency" if level == "S" else "code", commits[0]["commit"]["committer"]["date"]
        if db.signal_seen(self.conn, full_name, kind, path, updated):
            return
        # whoever wrote the line; else the last to touch the file in an organization, the owner elsewhere
        login = level != "files" and line_author(full_name, path, snippet.strip())
        if not login:
            author = commits[0].get("author") or {}
            login = author.get("login") if repo["is_org"] else full_name.split("/")[0]
            if not login or rules.is_bot(login, author.get("type") if repo["is_org"] else None):
                return
        self.add(login, repo=full_name, product=query["product"], strength="S" if level == "S" else "M",
                 kind=kind, ref=path, url=item["html_url"], snippet=rules.redact(snippet.strip()), updated_at=updated)

    # --- commit search: the pain shows in what people say they fixed ---

    def commits(self):
        # both ends: some commits are dated in the future and would stay on top of the newest-first list
        window = f"{(self.now - timedelta(days=60)).date()}..{self.now.date()}"
        for product, spec in self.cfg["products"].items():
            for phrase in spec.get("commits", []):
                source = f"commits:{phrase}"
                try:
                    items = github.search_commits(f"{phrase} merge:false committer-date:{window}")
                    log.info("%s: %s hits", source, len(items))
                    self.each(source, items, lambda item: self.commit_item(product, item), rotate=True)
                except Exception:
                    self.source_failed(source)

    def commit_item(self, product, item):
        full_name, author = item["repository"]["full_name"], item.get("author") or {}
        login = author.get("login")  # none: the commit's email belongs to no account
        if item["repository"].get("fork") or not login or rules.is_bot(login, author.get("type")) \
                or re.match(r"revert\b", item["commit"]["message"], re.I):
            return
        # once per person and repository: a newer commit is no news and would send the lead to Drex again, and next
        # to a code line already found a commit signal would push that line out of the evidence
        if self.conn.execute("SELECT 1 FROM signals WHERE repo=? AND login=?"
                             " AND kind IN ('code','dependency','contributor')", (full_name, login)).fetchone():
            return
        repo = self.repo(full_name)
        if rules.repo_blocked(repo, self.cfg, self.now) or not self.takes_part(login, full_name):
            return
        data = github.get(f"/repos/{full_name}/commits/{item['sha']}")
        files = work_files(data.get("files") or [])
        if not files:
            return
        path = files[0]["filename"]
        number = next(n for n, x in rules.added_lines(files[0]["patch"]) if x.strip())
        message = rules.redact(item["commit"]["message"].strip().split("\n")[0])[:100]
        # the same shape as a signal from `committer`, so Drex and the draft read the person's own diffs
        self.add(login, repo=full_name, product=product, strength="M", kind="contributor", ref=login,
                 url=f"{rules.diff_url(data['html_url'], path)}R{number}",
                 snippet=f"{path}:{number}\ncommit: {message}", updated_at=data["commit"]["committer"]["date"])

    def takes_part(self, login, full_name):
        """Their own repository, or they are among its human contributors.
        ponytail: the first 100 contributors only, nobody further down the list counts."""
        if login.lower() == full_name.split("/")[0].lower():
            return True
        listed = github.get(f"/repos/{full_name}/contributors", {"per_page": 100})
        return any((u.get("login") or "").lower() == login.lower() and u.get("type") != "Bot" for u in listed)

    # --- stargazers ---

    def stars(self):
        for product, spec in self.cfg["products"].items():
            for target in spec.get("stargazers_of", []):
                source = f"stars:{target}"
                try:
                    owner, name = target.split("/")
                    data = github.graphql(STARGAZERS, {"owner": owner, "name": name})
                    last = db.get_cursor(self.conn, source)
                    edges = [e for e in data["repository"]["stargazers"]["edges"] if e["starredAt"] > last]
                    log.info("%s: %s new stargazers", source, len(edges))
                    self.each(source, edges, lambda edge: self.stargazer(product, target, edge))
                except Exception:
                    self.source_failed(source)

    def stargazer(self, product, target, edge):
        login = edge["node"]["login"]
        if rules.is_bot(login):
            return
        for own in edge["node"]["repositories"]["nodes"]:
            repo = {"full_name": own["nameWithOwner"], "description": own["description"],
                    "stars": own["stargazerCount"], "is_org": 0, "fork": 0, "archived": int(own["isArchived"]),
                    "pushed_at": own["pushedAt"]}
            if own["name"].lower() == login.lower() or rules.repo_blocked(repo, self.cfg, self.now):
                continue  # profile README or an inactive repo
            db.save_repo(self.conn, repo)
            self.add(login, repo=repo["full_name"], product=product, strength="W", kind="stargazer", ref=target,
                     url=f"https://github.com/{repo['full_name']}",
                     snippet=f"starred {target}; own repo: {own['description'] or own['name']}",
                     updated_at=edge["starredAt"])
            return
