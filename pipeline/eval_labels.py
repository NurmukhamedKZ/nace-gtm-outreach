"""Precision and recall of lead selection against hand labels (lead_id,login,repo,label,...). Writes no leads.

    python pipeline/eval_labels.py labels.csv

"before" is the decision stored in the database, so run it ahead of `run.py --rescore`.
"""
import csv
import json
import logging
import sys

import db
import llm
import rules
import run

OLD_THRESHOLD = rules.UNGATED_THRESHOLD  # the rule the stored decisions were made with


def line(name, picked, labels):
    tp = sum(1 for lead, yes in picked.items() if yes and labels[lead])
    chosen, good = sum(picked.values()), sum(labels[lead] for lead in picked)
    return (f"{name:<22} selected {chosen:>2}  right {tp:>2} of {good}"
            f"  precision {tp / chosen if chosen else 0:>4.0%}  recall {tp / good if good else 0:>4.0%}")


def main(path):
    run.load_env()
    conn = db.connect()
    cfg = rules.load_config()
    now = rules.now_utc()
    people = run.signals_by_login(conn, cfg)
    repos = {r["full_name"]: dict(r) for r in conn.execute("SELECT * FROM repos").fetchall()}
    pushed = {name: r["pushed_at"] for name, r in repos.items()}
    labels, before, scores, after = {}, {}, {}, {}
    with open(path, newline="") as f:
        for row in csv.DictReader(f):
            lead = conn.execute("SELECT * FROM leads WHERE id=?", (row["lead_id"],)).fetchone()
            key = lead["id"]
            labels[key] = int(row["label"])
            before[key] = bool(lead["product"] not in (None, "none") and (lead["drex_fit"] or 0) >= OLD_THRESHOLD)
            signals = sorted(people.get(lead["login"], []), reverse=True,
                             key=lambda s: (rules.WEIGHT[s["strength"]], s["updated_at"] or ""))
            repo = repos[rules.group(signals, pushed, now)["best"]["repo"] if signals else lead["repo"]]
            person = run.enrich(conn, lead["login"], now)
            result, drex_fit, after[key] = run.judge(cfg, lead["login"], person, repo, signals, False, now)
            product = result.get("answers", {}).get("product", {}).get("choice")
            scores[key] = drex_fit if product not in (None, "none") else None
            uses = result.get("answers", {}).get("uses_not_provides", {}).get("noul")
            print(f"lead {key:>4} label {labels[key]}  {result.get('skip_reason') or product:<16}"
                  f" fit {'-' if drex_fit is None else format(drex_fit, '.3f'):<6}"
                  f" uses {'-' if uses is None else format(float(uses), '.2f')}")

    def picked(threshold):
        return {key: fit is not None and fit >= threshold for key, fit in scores.items()}

    print("\n" + line(f"before (>= {OLD_THRESHOLD})", before, labels))
    print(line("after (current rules)", after, labels))  # the bar differs by lead: rules.threshold()
    print("\nthreshold sweep on these labels (training data, not a measurement):")
    for threshold in (0.01, 0.02, 0.03, 0.05, 0.08, 0.09, 0.1, 0.15, 0.2, 0.25, 0.3, 0.35, 0.4, 0.5):
        print(line(f"  >= {threshold}", picked(threshold), labels))
    print(f"\ncost ${llm.meter['cost']:.4f}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    main(sys.argv[1])
