import os
import sqlite3
from datetime import timedelta

import rules


def connect(url=None):
    url = url or os.environ.get("DATABASE_URL") or "file:local.db"
    if not url.startswith("file:"):
        raise ValueError("only file: DATABASE_URL is supported for now (Turso comes with T3)")
    conn = sqlite3.connect(url.removeprefix("file:"), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.executescript((rules.ROOT / "db/schema.sql").read_text())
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


def template(conn, product, channel):
    return conn.execute("SELECT * FROM templates WHERE active=1 AND channel=? AND product IN (?, '*')"
                        " ORDER BY product='*', updated_at DESC, id DESC LIMIT 1", (channel, product)).fetchone()
