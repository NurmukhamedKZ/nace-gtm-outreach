"""Copy the production database into $EVAL_DIR/base.db for the bench. Only SELECTs are sent to it.

    python eval/copy_db.py
"""
import os
import sqlite3
import sys

import bench


def copy(source, target_path, schema):
    """Every table of the schema, row by row. Returns {table: rows}."""
    part = target_path.with_suffix(".part")
    part.unlink(missing_ok=True)
    target = sqlite3.connect(part)
    target.executescript(schema)
    counts = {}
    for (table,) in target.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        cursor = source.execute(f"SELECT * FROM {table}")
        columns = [c[0] for c in cursor.description]
        rows = cursor.fetchall()
        target.execute(f"DELETE FROM {table}")  # the schema seeds templates and settings
        target.executemany(f"INSERT INTO {table} ({','.join(columns)}) VALUES ({','.join('?' * len(columns))})", rows)
        counts[table] = len(rows)
    target.commit()
    target.close()
    part.replace(target_path)
    return counts


def main():
    path = bench.EVAL_DIR / "base.db"
    if path.exists():
        sys.exit(f"{path} exists: stored runs were made on it, delete it by hand to copy again")
    bench.load_env()
    url = os.environ.get("DATABASE_URL", "")
    if not url.startswith("libsql://"):
        sys.exit("DATABASE_URL in .env is not a Turso database")
    import libsql  # not db.connect: it applies the schema, which writes

    source = libsql.connect(url, auth_token=os.environ.get("DATABASE_AUTH_TOKEN", ""))
    path.parent.mkdir(parents=True, exist_ok=True)
    counts = copy(source, path, (bench.ROOT / "db/schema.sql").read_text())
    print(f"{path}: " + ", ".join(f"{table} {n}" for table, n in counts.items()))


if __name__ == "__main__":
    main()
