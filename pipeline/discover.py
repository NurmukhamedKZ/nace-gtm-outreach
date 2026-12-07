"""Three sources of signals: seed repos, code search, stargazers."""
import logging
import sys
from datetime import timedelta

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
            self._repos[full_name] = {
                "full_name": full_name, "description": data["description"], "stars": data["stargazers_count"],
                "is_org": int(data["owner"]["type"] == "Organization"), "fork": int(data["fork"]),
                "archived": int(data["archived"]), "pushed_at": data["pushed_at"]}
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

    # --- code search ---

    def code(self, max_queries):
        queries = rules.code_queries(self.cfg)
        # never-run queries first, then the longest-waiting ones: each run takes the next slice
        queries.sort(key=lambda q: db.get_cursor(self.conn, f"code:{q['q']}"))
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
        if level == "S":
            snippet = next((line for line in lines if rules.dep_match(pattern, line)), None)
        elif level == "M":
            snippet = next((line for line in lines if not rules.is_comment(line) and rules.find(pattern, line)), None)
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
        author = commits[0].get("author") or {}
        login = author.get("login") if repo["is_org"] else full_name.split("/")[0]
        if not login or rules.is_bot(login, author.get("type") if repo["is_org"] else None):
            return
        self.add(login, repo=full_name, product=query["product"], strength="S" if level == "S" else "M",
                 kind="dependency" if level == "S" else "code", ref=path, url=item["html_url"],
                 snippet=snippet.strip(), updated_at=commits[0]["commit"]["committer"]["date"])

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
