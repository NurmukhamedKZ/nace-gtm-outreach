import os
import re
import sqlite3
from datetime import timedelta

import rules


class Row(tuple):
    """sqlite3.Row for libsql: row[0], row["name"], dict(row)."""

    def __new__(cls, names, values):
        row = super().__new__(cls, values)
        row.names = names
        return row

    def __getitem__(self, key):
        return super().__getitem__(self.names.index(key) if isinstance(key, str) else key)

    def keys(self):
        return list(self.names)


class Result:
    def __init__(self, cursor):
        self.cursor, self.lastrowid = cursor, cursor.lastrowid
        self.names = [column[0] for column in cursor.description or ()]

    def fetchone(self):
        values = self.cursor.fetchone()
        return None if values is None else Row(self.names, values)

    def fetchall(self):
        return [Row(self.names, values) for values in self.cursor.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class Turso:
    """The part of the sqlite3 API the pipeline uses, on top of a libsql connection
    (which has no row_factory, no named parameters and no cursor iteration).
    Turso drops a transaction that stays open for a few seconds, so commit right after writing."""

    def __init__(self, open_connection):
        self.open = open_connection
        self.conn = open_connection()

    def _call(self, method, *args):
        try:
            return getattr(self.conn, method)(*args)
        except Exception:
            self.rollback()
            raise

    def rollback(self):
        try:
            self.conn.rollback()
        except Exception:  # an expired stream fails every later call, only a new connection helps
            self.conn = self.open()

    def commit(self):
        self._call("commit")

    def executescript(self, script):
        self._call("executescript", script)

    def execute(self, sql, params=()):
        if isinstance(params, dict):  # ":name" -> "?"; our SQL has no colons inside literals when it takes a dict
            params = [params[name] for name in re.findall(r":(\w+)", sql)]
            sql = re.sub(r":\w+", "?", sql)
        return Result(self._call("execute", sql, tuple(params)))


def connect(url=None):
    url = url or os.environ.get("DATABASE_URL") or "file:local.db"
    if url.startswith("libsql://"):
        import libsql  # only Turso needs it

        token = os.environ.get("DATABASE_AUTH_TOKEN", "")
        # ponytail: libsql has no request timeout, a hung call lasts until the job's 45 min limit; HTTP API if it bites
        return setup(Turso(lambda: libsql.connect(url, auth_token=token)))
    if not url.startswith("file:"):
        raise ValueError("DATABASE_URL must start with file: or libsql://")
    conn = sqlite3.connect(url.removeprefix("file:"), timeout=30)
    conn.row_factory = sqlite3.Row
    return setup(conn)


def setup(conn):
    conn.executescript((rules.ROOT / "db/schema.sql").read_text())
    conn.commit()
    return conn


def count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


def get_cursor(conn, source):
    row = conn.execute("SELECT last_run_at FROM cursors WHERE source=?", (source,)).fetchone()
    return row[0] if row else ""


def set_cursor(conn, source, stamp):
    conn.execute("INSERT OR REPLACE INTO cursors VALUES (?,?)", (source, stamp))
    conn.commit()


def save_repo(conn, repo):
    conn.execute("INSERT OR REPLACE INTO repos (full_name,description,stars,is_org,fork,archived,pushed_at)"
                 " VALUES (:full_name,:description,:stars,:is_org,:fork,:archived,:pushed_at)", repo)
    conn.commit()


def signal_seen(conn, repo, kind, ref, updated_at):
    return bool(conn.execute("SELECT 1 FROM signals WHERE repo=? AND kind=? AND ref=? AND updated_at=?",
                             (repo, kind, ref, updated_at)).fetchone())


def upsert_signal(conn, signal):
    """True if the signal is new, was updated on GitHub or got stronger."""
    old = conn.execute("SELECT strength, updated_at FROM signals WHERE repo=:repo AND kind=:kind AND ref=:ref",
                       signal).fetchone()
    if old and old["updated_at"] == signal["updated_at"] and \
            rules.WEIGHT[signal["strength"]] <= rules.WEIGHT[old["strength"]]:
        return False
    conn.execute(
        "INSERT INTO signals (repo,login,product,strength,kind,ref,url,snippet,updated_at)"
        " VALUES (:repo,:login,:product,:strength,:kind,:ref,:url,:snippet,:updated_at)"
        " ON CONFLICT(repo,kind,ref) DO UPDATE SET login=excluded.login, product=excluded.product,"
        " strength=excluded.strength, url=excluded.url, snippet=excluded.snippet, updated_at=excluded.updated_at",
        signal)
    conn.commit()
    return True


def blocked(conn, login, email, now):
    """Suppressed (login, email or domain), or contacted in the last 90 days under this login or email."""
    login, email = login.lower(), (email or "").lower()
    domain = email.split("@")[-1] if email else ""
    if conn.execute("SELECT 1 FROM suppression WHERE (kind='login' AND lower(value)=?)"
                    " OR (kind='email' AND lower(value)=?) OR (kind='domain' AND lower(value)=?)",
                    (login, email, domain)).fetchone():
        return True
    return bool(conn.execute(
        "SELECT 1 FROM leads l LEFT JOIN people p ON p.login=l.login WHERE l.contacted_at > ?"
        " AND (lower(l.login)=? OR (? != '' AND lower(p.email)=?))",
        (rules.iso(now - timedelta(days=90)), login, email, email)).fetchone())


def requested(conn, login):
    """Is this person among those collected for a repository the team asked to analyze?"""
    return bool(conn.execute("SELECT 1 FROM repo_requests q, json_each(q.stats,'$.logins') j WHERE j.value=? LIMIT 1",
                             (login,)).fetchone())


def template(conn, product, channel):
    return conn.execute("SELECT * FROM templates WHERE active=1 AND channel=? AND product IN (?, '*')"
                        " ORDER BY product='*', updated_at DESC, id DESC LIMIT 1", (channel, product)).fetchone()
