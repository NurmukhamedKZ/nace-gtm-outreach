"""Thin GitHub client: auth, timeouts, rate limit waits."""
import logging
import os
import subprocess
import time
from functools import cache, lru_cache

import httpx

log = logging.getLogger("github")
_last_code_search = 0.0


@cache
def client():
    token = os.environ.get("GH_TOKEN") or subprocess.run(
        ["gh", "auth", "token"], capture_output=True, text=True, check=True).stdout.strip()
    return httpx.Client(base_url="https://api.github.com", timeout=30, follow_redirects=True, headers={
        "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "outreach-pipeline",
        "Accept": "application/vnd.github+json"})


def rate_wait(status, headers, text, now):
    """Seconds to wait before retrying a 403/429, or None if it is not a rate limit."""
    if status not in (403, 429):
        return None
    if "retry-after" in headers:
        return int(headers["retry-after"])
    if headers.get("x-ratelimit-remaining") == "0":
        return max(0, int(headers.get("x-ratelimit-reset", now)) - int(now)) + 1
    return 60 if "rate limit" in text.lower() else None


def is_gone(error):
    """Deleted, blocked or unreadable for good: retrying will not help."""
    return isinstance(error, httpx.HTTPStatusError) and error.response.status_code in (404, 409, 410, 422, 451)


def request(method, path, **kwargs):
    for attempt in range(4):
        try:
            response = client().request(method, path, **kwargs)
        except httpx.TransportError:
            if attempt == 3:
                raise
            time.sleep(2 ** attempt)
            continue
        wait = rate_wait(response.status_code, response.headers, response.text, time.time())
        if wait is None and response.status_code >= 500:
            wait = 2 ** attempt
        if wait is None or attempt == 3:
            break
        # only the first path segment: the rest names people and repositories, and the logs are public
        log.warning("%s /%s -> %s, waiting %ss", method, path.split("/")[1], response.status_code, wait)
        time.sleep(wait)
    response.raise_for_status()
    return response


def get(path, params=None, accept=None):
    response = request("GET", path, params=params, headers={"Accept": accept} if accept else None)
    return [] if response.status_code == 204 else response.json()  # 204: contributors of an empty repository


MAX_TARBALL = 40_000_000


@lru_cache(maxsize=1)  # `--repo` judges many people of one repository in a row
def tarball(full_name):
    """The default branch as .tar.gz bytes, or None if it is too big or slow to download for one lead.
    ponytail: no rate limit retry here, a failed lead is retried by the next run."""
    started, data = time.monotonic(), bytearray()
    with client().stream("GET", f"/repos/{full_name}/tarball") as response:
        response.raise_for_status()
        for chunk in response.iter_bytes():
            data += chunk
            if len(data) > MAX_TARBALL or time.monotonic() - started > 60:
                return None
    return bytes(data)


def search_code(query):
    global _last_code_search
    time.sleep(max(0.0, _last_code_search + 6.5 - time.monotonic()))  # 10 requests per minute
    _last_code_search = time.monotonic()
    return get("/search/code", {"q": query, "per_page": 30}, "application/vnd.github.text-match+json")["items"]


def search_commits(query):
    """The newest first. 30 requests per minute, shared with the other searches except code."""
    return get("/search/commits", {"q": query, "sort": "committer-date", "order": "desc", "per_page": 30})["items"]


def graphql(query, variables):
    body = request("POST", "/graphql", json={"query": query, "variables": variables}).json()
    if not body.get("data"):
        raise RuntimeError(f"GraphQL: {body.get('errors')}")
    return body["data"]
