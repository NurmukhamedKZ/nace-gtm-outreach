"""Blind rating set: N of our email drafts plus a plain template for the same people, shuffled.

    python pipeline/export_blind.py N   # writes blind_eval.csv (give to raters) and blind_key.csv (keep)

Raters add one column each with scores 1-5, then: python pipeline/metrics.py --blind blind_eval_scored.csv
"""
import argparse
import csv
import os
import random
import re
from pathlib import Path

import db
import run

BASELINE = """Subject: Try Nace Drex

Hi {first_name},

Check out Nace Drex, a fast and affordable decision model for classification, routing and tool selection. \
You get $5 free credits on signup: {link}

Let me know what you think.

P.S. I'm working on a GTM project with Nace."""


def export(conn, n, folder):
    eval_path, key_path = Path(folder) / "blind_eval.csv", Path(folder) / "blind_key.csv"
    if key_path.exists():
        raise SystemExit(f"{key_path} exists: move the previous evaluation away first")
    drafts = conn.execute(
        "SELECT d.subject, d.body, l.token, l.login, p.name FROM drafts d JOIN leads l ON l.id=d.lead_id"
        " LEFT JOIN people p ON p.login=l.login WHERE d.channel='email' AND d.edited=0 ORDER BY d.id").fetchall()
    if not drafts:
        raise SystemExit("no unedited email drafts yet")
    items = []
    for d in random.sample(drafts, min(n, len(drafts))):
        # raters may click: /r/preview redirects without logging a click on a real lead
        own = f"/r/{d['token']}"
        found = re.search(r"https?://[^\s)\"]*" + re.escape(own), d["body"])
        base = os.environ.get("PUBLIC_BASE_URL") or "http://localhost:3000"
        link = (found[0] if found else base.rstrip("/") + own).replace(own, "/r/preview")
        items.append((f"Subject: {d['subject']}\n\n{d['body'].replace(own, '/r/preview')}", "ours"))
        first_name = ((d["name"] or "").split() or [d["login"]])[0]
        items.append((BASELINE.format(first_name=first_name, link=link), "baseline"))
    random.shuffle(items)
    for path, header, column in ((eval_path, "text", 0), (key_path, "variant", 1)):
        with open(path, "w", encoding="utf-8-sig", newline="") as file:
            out = csv.writer(file)
            out.writerow(["id", header])
            out.writerows((number, item[column]) for number, item in enumerate(items, 1))
    return len(items)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("n", type=int, help="how many of our drafts to include")
    args = parser.parse_args()
    run.load_env()
    print(f"wrote {export(db.connect(), args.n, '.')} texts to blind_eval.csv, answers in blind_key.csv")
