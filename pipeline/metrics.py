"""Markdown snapshot of the numbers for the report, from the same database the dashboard reads.

    python pipeline/metrics.py [--blind blind_eval_scored.csv]
"""
import argparse
import csv
import json
from pathlib import Path

import db
import rules
import run

MANUAL_MIN = 15  # minutes an SDR spends researching and writing to one lead (same as web Insights)
# the draft model A/B starts here; the reason is in the file, which the dashboard reads too
AB_SINCE = json.loads((rules.ROOT / "web/ab.json").read_text())["since"]

# an issue offering a tool one more engine is not client outreach: out of the funnel (same as web Insights)
CLIENT = "json_extract(l.drex_raw,'$.group') IS NOT 'integration'"
# drafts that a later rescore took out of the queue stay in the table but are not counted
HAS_DRAFT = f"l.status!='skipped' AND {CLIENT} AND EXISTS (SELECT 1 FROM drafts d WHERE d.lead_id=l.id)"
HAS_APPROVAL = f"{CLIENT} AND EXISTS (SELECT 1 FROM events e WHERE e.lead_id=l.id AND e.type='approved')"


def collect(conn):
    def rows(sql):
        return [dict(r) for r in conn.execute(sql).fetchall()]

    def one(sql):
        return conn.execute(sql).fetchone()[0] or 0

    def events(kind, extra=""):
        return one(f"SELECT count(DISTINCT lead_id) FROM events WHERE type='{kind}' {extra}"
                   f" AND lead_id IN (SELECT id FROM leads l WHERE {CLIENT})")

    funnel = [("repos", db.count(conn, "repos")), ("signals", db.count(conn, "signals")),
              ("leads", db.count(conn, "leads")), ("processed", one("SELECT count(*) FROM leads WHERE status<>'new'")),
              ("fit", one(f"SELECT count(*) FROM leads l WHERE status NOT IN ('new','skipped') AND {CLIENT}")),
              ("drafted", one(f"SELECT count(*) FROM leads l WHERE {HAS_DRAFT}")),
              *((kind, events(kind)) for kind in ("approved", "sent", "click", "reply"))]

    # same rule as web/lib/logic.ts confusion(): fit = product is not 'none' and drex_fit >= the threshold
    confusion = dict.fromkeys(("tp", "fp", "fn", "tn", "n", "unreachable"), 0)
    for r in rows("SELECT status, human_label, product, drex_fit, drex_raw FROM leads l WHERE human_label IS NOT NULL"
                  f" AND product IS NOT NULL AND drex_fit IS NOT NULL AND {CLIENT}"):
        fit = r["product"] != "none" and r["drex_fit"] >= rules.threshold(json.loads(r["drex_raw"] or "{}"))
        confusion[("tp" if r["human_label"] else "fp") if fit else ("fn" if r["human_label"] else "tn")] += 1
        confusion["n"] += 1
        confusion["unreachable"] += fit and r["status"] == "skipped"

    runs = {"total": db.count(conn, "pipeline_runs"),
            "failed": one("SELECT count(*) FROM pipeline_runs WHERE error IS NOT NULL"),
            "unfinished": one("SELECT count(*) FROM pipeline_runs WHERE finished_at IS NULL"),  # killed or running
            "cost": one("SELECT sum(cost_usd) FROM pipeline_runs")}
    for r in rows("SELECT stats FROM pipeline_runs"):
        trigger = json.loads(r["stats"] or "{}").get("trigger", "local")
        runs[trigger] = runs.get(trigger, 0) + 1

    return {
        "funnel": funnel,
        # like the dashboard: a lead marked in dry-run and later sent for real is a real send
        "sent_dry_run": events("sent") - events("sent", "AND coalesce(json_extract(meta,'$.dry_run'),0)=0"),
        "confusion": confusion,
        "edited": one(f"SELECT count(*) FROM leads l WHERE {HAS_DRAFT} AND EXISTS"
                      " (SELECT 1 FROM drafts d WHERE d.lead_id=l.id AND d.edited=1)"),
        "reasons": [(r["reason"], r["n"]) for r in rows(
            f"SELECT coalesce(reject_reason,'other') reason, count(*) n FROM leads l WHERE status='rejected'"
            f" AND {CLIENT} GROUP BY 1 ORDER BY n DESC, 1")],
        "cost": one("SELECT sum(cost_usd) FROM leads"),
        "latency_ms": one("SELECT sum(latency_ms) FROM leads"),
        "scorers": [(r["source"], r["n"]) for r in rows(
            "SELECT json_extract(drex_raw,'$.source') source, count(*) n FROM leads"
            " WHERE drex_fit IS NOT NULL AND drex_raw IS NOT NULL GROUP BY 1 ORDER BY n DESC")],  # a lead that failed after scoring has no answer saved
        "models": rows(  # the A/B of the draft step
            "SELECT coalesce(d.model,'—') model, count(*) drafted, avg(d.cost_usd) cost,"
            f" sum({HAS_APPROVAL}) approved, sum(l.status='rejected') rejected, sum(d.edited) edited"
            f" FROM drafts d JOIN leads l ON l.id=d.lead_id WHERE d.created_at>='{AB_SINCE}' AND {CLIENT}"
            " GROUP BY 1 ORDER BY 1"),
        "products": rows(
            f"SELECT coalesce(l.product,'—') product, count(*) leads, sum(l.status='skipped') skipped,"
            f" sum({HAS_DRAFT}) drafted, sum({HAS_APPROVAL}) approved, sum(l.cost_usd) cost"
            " FROM leads l GROUP BY 1 ORDER BY leads DESC, 1"),
        "kinds": rows(
            "SELECT s.kind, count(*) signals, sum(s.strength='S') s, sum(s.strength='M') m, sum(s.strength='W') w,"
            " count(DISTINCT s.login) people,"
            f" count(DISTINCT CASE WHEN {HAS_DRAFT} THEN l.id END) drafted,"
            f" count(DISTINCT CASE WHEN {HAS_APPROVAL} THEN l.id END) approved"
            " FROM signals s LEFT JOIN leads l ON l.login=s.login GROUP BY s.kind ORDER BY signals DESC, 1"),
        "runs": runs,
    }


def pct(n, of):
    return f"{int(n / of * 100 + 0.5)}%" if of else "—"  # rounds half up, like the dashboard


def table(header, rows):
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return "\n".join(lines + ["| " + " | ".join(str(c) for c in row) + " |" for row in rows])


def markdown(m):
    funnel, c, runs = dict(m["funnel"]), m["confusion"], m["runs"]
    drafted, processed = funnel["drafted"], funnel["processed"]

    def per(total, n, form):
        return form.format(total / n) if n else "—"

    previous, steps = None, []
    for name, n in m["funnel"]:
        steps.append((name, n, "" if previous is None or name in ("signals", "leads") else pct(n, previous)))
        previous = n

    sections = [
        ("Funnel", table(["step", "count", "of previous"], steps)
         + f"\n\nSent includes {m['sent_dry_run']} dry-run marks (nothing left the system)."),
        ("Scoring against manual labels", table(["metric", "value"], [
            ("Precision", f"{pct(c['tp'], c['tp'] + c['fp'])} ({c['tp']} / {c['tp'] + c['fp']})"),
            ("Agreement", f"{pct(c['tp'] + c['tn'], c['n'])} ({c['tp'] + c['tn']} / {c['n']})"),
            ("TP / FP / FN / TN", f"{c['tp']} / {c['fp']} / {c['fn']} / {c['tn']}"),
        ]) + f"\n\nFit = product is not \"none\" and drex_fit >= {rules.FIT_THRESHOLD} ({rules.UNGATED_THRESHOLD} for scores without the gate), including {c['unreachable']} skipped for"
             f" reachability. Scored by: {', '.join(f'{s} {n}' for s, n in m['scorers']) or '—'}."),
        ("Drafts", table(["metric", "value"], [
            ("Approval rate", f"{pct(funnel['approved'], drafted)} ({funnel['approved']} / {drafted})"),
            ("Edited", f"{pct(m['edited'], drafted)} ({m['edited']} / {drafted})"),
        ])),
        ("By draft model", (table(["model", "drafts", "generation cost per draft", "approved", "rejected", "edited"], [
            (r["model"], r["drafted"], f"${r['cost']:.4f}",
             *(f"{pct(r[k], r['drafted'])} ({r[k]})" for k in ("approved", "rejected", "edited")))
            for r in m["models"]]) if m["models"] else "No drafts since then yet.") + "\n\nGeneration cost is the draft call alone (with its regeneration), without"
            f" Drex and evidence. Counted since {AB_SINCE} (before that Haiku failed on the token limit)."),
        ("Reject reasons", table(["reason", "leads"], m["reasons"]) if m["reasons"] else "No rejections yet."),
        ("Cost and time", table(["metric", "value"], [
            ("Cost per draft, all included", per(m["cost"], drafted, "${:.4f}")),
            ("Cost per processed lead", per(m["cost"], processed, "${:.4f}")),
            ("Total model cost", f"${m['cost']:.4f}"),
            ("Time per processed lead", per(m["latency_ms"] / 1000, processed, "{:.1f} s")),
            ("Time per draft, all included", per(m["latency_ms"] / 1000, drafted, "{:.1f} s")),
            ("Total model time", f"{m['latency_ms'] / 60000:.1f} min"),
            (f"Manual equivalent (~{MANUAL_MIN} min per draft)", f"{drafted * MANUAL_MIN / 60:.1f} h"),
        ]) + "\n\nTime is model calls only (Drex, Haiku, Sonnet); GitHub requests and rate-limit waits are not in it."),
        ("By product", table(["product", "leads", "skipped", "drafted", "approved", "cost"], [
            (r["product"], r["leads"], r["skipped"], r["drafted"], r["approved"], f"${r['cost']:.4f}")
            for r in m["products"]])),
        ("By signal type", table(["kind", "signals", "S", "M", "W", "people", "drafted", "approved"], [
            tuple(r[k] for k in ("kind", "signals", "s", "m", "w", "people", "drafted", "approved"))
            for r in m["kinds"]]) + "\n\nA person with several kinds of signals counts in each of their rows."),
        ("Pipeline runs", table(["metric", "value"], [
            ("Runs", runs["total"]), ("Failed", runs["failed"]), ("Unfinished (killed or running)", runs["unfinished"]),
            *((f"Triggered by {k}", v) for k, v in runs.items() if k not in ("total", "failed", "unfinished", "cost")),
            ("Model cost across runs", f"${runs['cost']:.4f}"),
        ])),
    ]
    return "# Outreach metrics\n\n" + "\n\n".join(f"## {title}\n\n{body}" for title, body in sections)


def blind(path):
    """{variant: (mean score, number of scores)}. Every column except id and text is one rater."""
    def read(file_path):
        with open(file_path, encoding="utf-8-sig", newline="") as file:
            header = file.readline()
            file.seek(0)
            # spreadsheets in some locales save with ";"
            reader = csv.DictReader(file, delimiter=";" if header.count(";") > header.count(",") else ",")
            columns = reader.fieldnames or []
            if "id" not in columns or len(set(columns)) != len(columns):
                raise SystemExit(f"{file_path}: needs an 'id' column and a different name per rater, got {columns}")
            return list(reader)

    variant = {r["id"]: r["variant"] for r in read(Path(path).with_name("blind_key.csv"))}
    scores = {}
    for row in read(path):
        for column, value in row.items():
            value = (value or "").strip()
            if column in ("id", "text") or not value:
                continue
            if value not in ("1", "2", "3", "4", "5") or row["id"] not in variant:
                raise SystemExit(f"bad score or id: id={row['id']!r} {column}={value!r} (scores are 1-5)")
            scores.setdefault(variant[row["id"]], []).append(int(value))
    return {name: (sum(s) / len(s), len(s)) for name, s in scores.items()}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--blind", help="scored blind_eval CSV (blind_key.csv next to it)")
    args = parser.parse_args()
    run.load_env()
    print(markdown(collect(db.connect())))
    if args.blind:
        print("\n## Blind draft rating (1-5)\n")
        print(table(["variant", "mean", "scores"], [
            (name, f"{mean:.2f}", n) for name, (mean, n) in sorted(blind(args.blind).items())]))


if __name__ == "__main__":
    main()
