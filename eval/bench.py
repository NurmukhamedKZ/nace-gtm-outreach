"""Selection bench: judge the labeled leads with one variant of the code, and compare runs.

    python eval/bench.py --code <repo folder> --name <run> --labels a.csv b.csv ...   [--baseline <run> --noise <run> <run>]
    python eval/bench.py --noise <run> <run>                                          only compare two stored runs

The data names people, so it lives outside the repository, in $EVAL_DIR: base.db (see copy_db.py), key3.json
(the stratum of each lead of the weighted sample), cache/ (GitHub answers) and runs/. GitHub is cached, Drex is not.
Only run.judge decides: the later steps of the pipeline (email, evidence, draft) are not measured.
"""
import argparse
import csv
import hashlib
import json
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = Path(os.environ.get("EVAL_DIR") or "/Users/nurma/vscode_projects/nace-eval")
# ponytail: how many skipped leads there were when 65 of them were sampled (labels3 and 4), an estimate
SKIPPED_POOL = 700


def load_env():
    """The .env next to the bench: a variant folder may not have one."""
    path = ROOT / ".env"
    for line in path.read_text().splitlines() if path.exists() else []:
        key, sep, value = line.partition("=")
        if sep and value.strip() and not key.lstrip().startswith("#"):
            os.environ.setdefault(key.strip().removeprefix("export "), value.strip().strip("\"'"))


# --- GitHub cache ---

def cache_github(github, folder):
    """Replace github.request and github.tarball with versions that remember answers on disk, "gone" ones too.
    Only status and body are stored, never request headers: the token stays out of the cache."""
    folder.mkdir(parents=True, exist_ok=True)
    real_request, real_tarball = github.request, github.tarball

    def entry(*key):
        return folder / hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()

    def save(file, data):
        # an interrupted run must not leave half an answer; two runs side by side each write their own
        part = file.with_suffix(f".{os.getpid()}.part")
        part.write_bytes(data)
        part.replace(file)

    def reply(method, path, status, body=""):
        response = httpx.Response(status, content=body.encode(),
                                  request=httpx.Request(method, "https://api.github.com" + path))
        response.raise_for_status()
        return response

    def request(method, path, **kwargs):
        accept = (kwargs.get("headers") or {}).get("Accept")
        file = entry(method, path, kwargs.get("params"), kwargs.get("json"), accept)
        if file.exists():
            saved = json.loads(file.read_text())
        else:
            try:
                response = real_request(method, path, **kwargs)
                saved = {"status": response.status_code, "body": response.text}
            except Exception as error:
                if not github.is_gone(error):
                    raise
                saved = {"status": error.response.status_code, "body": ""}
            save(file, json.dumps(saved).encode())
        return reply(method, path, saved["status"], saved["body"])

    def tarball(full_name):
        file = entry("TARBALL", full_name)
        gone = file.with_suffix(".gone")
        if gone.exists():
            reply("GET", f"/repos/{full_name}/tarball", int(gone.read_text()))
        if file.exists():
            return file.read_bytes()
        try:
            data = real_tarball(full_name)
        except Exception as error:
            if github.is_gone(error):
                save(gone, str(error.response.status_code).encode())
            raise
        if data:  # None is "too big" or "too slow today": not an answer to keep
            save(file, data)
        return data

    github.request, github.tarball = request, tarball


# --- metrics ---

def read_labels(paths):
    """{lead_id: (login, label)}. A lead in several files gets the label of the last one."""
    labels = {}
    for path in paths:
        with open(path, newline="") as f:
            for line in csv.DictReader(f):
                if (line["label"] or "").strip():  # not labeled yet
                    labels[int(line["lead_id"])] = (line["login"], int(line["label"]))
    return labels


def rank(row):
    """What the lead is ranked by: drex_fit, nothing for a lead that Drex never saw or found no product for."""
    return row["fit"] if row["fit"] is not None and row["product"] not in (None, "none") else 0


def average_precision(items):
    """PR-AUC of (score, label, weight). Equal scores are one step: there is no order among them."""
    good = sum(w for _, label, w in items if label)
    if not good:
        return 0
    total = right = result = 0
    for score in sorted({s for s, _, _ in items}, reverse=True):
        step = [(label, w) for s, label, w in items if s == score]
        new = sum(w for label, w in step if label)
        right += new
        total += sum(w for _, w in step)
        result += new / good * right / total
    return result


def scores(rows, weight):
    chosen = sum(weight(r) for r in rows if r["passed"])
    right = sum(weight(r) for r in rows if r["passed"] and r["label"])
    good = sum(weight(r) for r in rows if r["label"])
    return {"leads": len(rows), "selected": round(chosen, 1), "right": round(right, 1), "good": round(good, 1),
            "precision": right / chosen if chosen else 0, "recall": right / good if good else 0,
            "pr_auc": average_precision([(rank(r), r["label"], weight(r)) for r in rows])}


def metrics(rows):
    """"all": every labeled lead, as is. "weighted": the sample of labels 3 and 4 scaled back to the pool,
    where every queued lead was taken but only some of the skipped ones. Failed leads count in neither."""
    rows = [r for r in rows if not r.get("error")]
    sample = [r for r in rows if r["stratum"]]
    skipped = sum(r["stratum"] == "skipped" for r in sample)
    return {"all": scores(rows, lambda r: 1),
            "weighted": scores(sample, lambda r: SKIPPED_POOL / skipped if r["stratum"] == "skipped" else 1)
            if sample else None}


def shares(rows, field):
    """[value, good, total] per value of `field`, the one that brings most bad leads first."""
    counts = {}
    for r in rows:
        value = counts.setdefault(r.get(field) or "-", [0, 0])
        value[0] += r["label"]
        value[1] += 1
    return sorted(([k, *v] for k, v in counts.items()), key=lambda x: (x[1] - x[2], x[0]))


# --- comparison ---

def paired(base, new):
    """(old row, new row) for the leads judged in both runs, both under the labels of `new`."""
    old = {r["lead_id"]: r for r in base if not r.get("error")}
    return [(old[r["lead_id"]] | {"label": r["label"], "stratum": r["stratum"]}, r)
            for r in new if not r.get("error") and r["lead_id"] in old]


def differing(a, b):
    return [new for old, new in paired(a, b) if old["passed"] != new["passed"]]


def changes(base, new):
    """(fixed, broken): a good lead now passes or a bad one no longer does, and the opposite."""
    changed = differing(base, new)
    return ([r for r in changed if r["passed"] == bool(r["label"])],
            [r for r in changed if r["passed"] != bool(r["label"])])


def verdict(base, new, noise):
    """The acceptance rule: (accept?, [(ok, explanation)])."""
    pairs = paired(base, new)
    before, after = metrics([o for o, _ in pairs])["weighted"], metrics([n for _, n in pairs])["weighted"]
    if not before:
        return False, [(False, "no leads of the weighted sample in both runs")]
    fixed, broken = changes(base, new)
    net = len(fixed) - len(broken)
    judged = {r["lead_id"] for r in base if not r.get("error")}
    lost = sum(1 for r in new if r.get("error") and r["lead_id"] in judged)
    checks = [
        (after["recall"] > before["recall"],
         f"weighted recall {before['recall']:.1%} -> {after['recall']:.1%} (must go up)"),
        (after["precision"] >= before["precision"] - 0.03 - 1e-9,
         f"weighted precision {before['precision']:.1%} -> {after['precision']:.1%} (may drop 3 points at most)"),
        (net >= 2 * noise,
         f"fixed {len(fixed)} - broken {len(broken)} = {net} (needs 2 x noise = {2 * noise})")]
    if lost:  # they are in no metric above: a variant must not gain by crashing on the hard ones
        checks.append((False, f"{lost} leads judged by the baseline failed in this run, run it again"))
    return all(ok for ok, _ in checks), checks


# --- one run ---

def evaluate(code, labels, stratum, base_db, cache):
    """Judge every labeled lead with the code in `code`, on a throwaway copy of the database."""
    # the age filters see the day of the copy, so that a run next week decides the same
    now = datetime.fromtimestamp(base_db.stat().st_mtime, timezone.utc)
    rows, missing, failed_in_a_row = [], [], 0
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp) / "run.db"
        shutil.copy(base_db, copy)
        # whatever the variant connects to, even on import, it is the copy: .env points at production
        os.environ["DATABASE_URL"] = f"file:{copy}"
        os.environ.pop("DATABASE_AUTH_TOKEN", None)
        sys.path.insert(0, str(code / "pipeline"))
        import db
        import github
        import llm
        import rules
        import run

        cache_github(github, cache)
        conn = db.connect(f"file:{copy}")
        cfg = rules.load_config()
        people = run.signals_by_login(conn, cfg)
        repos = {r["full_name"]: dict(r) for r in conn.execute("SELECT * FROM repos").fetchall()}
        pushed = {name: r["pushed_at"] for name, r in repos.items()}
        for number, (lead_id, (login, label)) in enumerate(sorted(labels.items()), 1):
            lead = conn.execute("SELECT * FROM leads WHERE id=?", (lead_id,)).fetchone()
            if not lead or lead["login"].lower() != login.lower():
                missing.append({"lead_id": lead_id, "login": login})
                continue
            login = lead["login"]
            row = {"lead_id": lead_id, "login": login, "repo": lead["repo"], "label": label,
                   "stratum": stratum.get(lead_id), "passed": False, "skip_reason": None, "product": None,
                   "fit": None, "answers": None, "pattern": None, "signal_product": None, "error": None}
            rows.append(row)
            try:
                signals = people.get(login, [])
                best = rules.group(signals, pushed, now)["best"] if signals else None
                repo = repos[best["repo"] if best else lead["repo"]]
                # the order process_lead gives judge: the best signal first
                signals = sorted(signals, reverse=True, key=lambda s: (
                    s is best, rules.WEIGHT[s["strength"]], s["updated_at"] or ""))
                if best:
                    path, text = rules.signal_line(best)
                    match = rules.match_line(cfg, path, text) if path else None
                    row |= {"repo": repo["full_name"], "signal_product": best["product"],
                            "pattern": match[2] if match else f"({best['kind']})"}
                try:
                    person = run.enrich(conn, login, now)
                except Exception as error:
                    if not github.is_gone(error):
                        raise
                    result, fit, passed = {"skip_reason": "gone"}, None, False
                else:
                    result, fit, passed = run.judge(cfg, login, person, repo, signals, db.requested(conn, login), now)
                answers = result.get("answers")
                row |= {"passed": bool(passed), "fit": fit, "skip_reason": result.get("skip_reason"),
                        "answers": answers, "product": answers and answers["product"]["choice"]}
                failed_in_a_row = 0
            except llm.Fatal:
                raise
            except Exception as error:
                conn.rollback()
                row["error"] = f"{type(error).__name__}: {error}"[:300]
                failed_in_a_row += 1
                if failed_in_a_row == 5:
                    sys.exit(f"5 leads in a row failed, stopping. Last: {row['error']}")
            print(f"{number}/{len(labels)} lead {lead_id} label {label} "
                  f"{'ERROR' if row['error'] else 'pass' if row['passed'] else 'skip'} "
                  f"{row['skip_reason'] or row['product'] or ''}", file=sys.stderr, flush=True)
        conn.close()
    return rows, missing, llm.meter["cost"]


# --- command line ---

def load_run(name):
    """A stored run by name ("base-1") or path."""
    for path in (Path(name), EVAL_DIR / name, EVAL_DIR / "runs" / f"{name}.json"):
        if path.is_file():
            return json.loads(path.read_text())
    sys.exit(f"no such run: {name}")


def describe(row):
    drex = "-" if row["fit"] is None else f"{row['fit']:.3f}"
    return (f"  {row['lead_id']:>5} {row['login']} ({row.get('repo')}) label {row['label']}, now "
            f"{'passes' if row['passed'] else 'skipped'}: {row.get('skip_reason') or row['product']}, fit {drex}")


def report(result):
    print(f"\n{result['name']}: {len(result['leads'])} leads, ${result['cost_usd']:.4f}, {result['seconds']:.0f}s")
    print(f"{'':<10}{'leads':>6}{'selected':>10}{'right':>8}{'good':>8}{'precision':>11}{'recall':>8}{'PR-AUC':>8}")
    for name, m in result["metrics"].items():
        if m:
            print(f"{name:<10}{m['leads']:>6}{m['selected']:>10g}{m['right']:>8g}{m['good']:>8g}"
                  f"{m['precision']:>11.1%}{m['recall']:>8.1%}{m['pr_auc']:>8.3f}")
    for title, key in (("best signal's pattern", "by_pattern"), ("best signal's product", "by_product")):
        print(f"\ngood leads by {title}, most bad leads first:")
        for value, good, total in result[key][:10]:
            print(f"  {value:<32}{good:>3} of {total:<4}{good / total:>5.0%}")
    errors = [r for r in result["leads"] if r["error"]]
    for title, items in (("not in base.db", result["missing"]), ("failed, left out of the metrics", errors)):
        if items:
            print(f"\n{title} ({len(items)}):")
            for item in items:
                print(f"  {item['lead_id']:>5} {item['login']} {item.get('error') or ''}")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--code", type=Path, help="repository folder with the variant to run")
    parser.add_argument("--name", help="the run is saved as $EVAL_DIR/runs/<name>.json")
    parser.add_argument("--labels", nargs="+", type=Path, help="CSV files with lead_id,login,label")
    parser.add_argument("--key", type=Path, default=EVAL_DIR / "key3.json", help="lead_id -> queue|skipped")
    parser.add_argument("--baseline", help="run to compare with")
    parser.add_argument("--noise", nargs=2, metavar="RUN", help="two runs of the same code")
    args = parser.parse_args(argv)

    noisy = None
    if args.noise:
        a, b = (load_run(x)["leads"] for x in args.noise)
        noisy = differing(a, b)
    if not args.code:
        if args.baseline:
            parser.error("--baseline compares the run being made: it needs --code")
        if noisy is None:
            parser.error("give --code to run a variant, or --noise to compare two runs")
        print(f"noise: {len(noisy)} of {len(paired(a, b))} leads decided differently")
        print("\n".join(map(describe, noisy)))
        return
    if not (args.name and args.labels):
        parser.error("--code needs --name and --labels")
    target = EVAL_DIR / "runs" / f"{args.name}.json"
    if target.exists():
        sys.exit(f"{target} exists, pick another --name")
    base_db = EVAL_DIR / "base.db"
    if not base_db.is_file():
        sys.exit(f"{base_db} is missing: python eval/copy_db.py")
    code = args.code.resolve()
    if not (code / "pipeline/run.py").is_file():
        sys.exit(f"{code} has no pipeline/run.py")
    baseline = args.baseline and load_run(args.baseline)  # before spending anything
    labels = read_labels(args.labels)
    if not args.key.is_file():
        sys.exit(f"{args.key} is missing: copy private/key3.json there")
    stratum = {int(k): v for k, v in json.loads(args.key.read_text()).items()}
    load_env()
    if not os.environ.get("NACE_API_KEY"):
        sys.exit("NACE_API_KEY is not set: without it the pipeline scores with Haiku, on another budget")

    commit = subprocess.run(["git", "-C", str(code), "describe", "--always", "--dirty"],  # before: it may move
                            capture_output=True, text=True).stdout.strip()
    started = time.monotonic()
    rows, missing, cost = evaluate(code, labels, stratum, base_db, EVAL_DIR / "cache")
    judged = [r for r in rows if not r["error"]]
    result = {"name": args.name, "code": str(code), "commit": commit, "labels": [str(p) for p in args.labels],
              "cost_usd": cost, "seconds": time.monotonic() - started, "metrics": metrics(rows),
              "by_pattern": shares(judged, "pattern"), "by_product": shares(judged, "signal_product"),
              "missing": missing, "leads": rows}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=1))
    report(result)
    print(f"\nsaved {target}")

    if noisy is not None:
        print(f"\nnoise: {len(noisy)} leads")
    if baseline:
        fixed, broken = changes(baseline["leads"], rows)
        print(f"\nagainst {baseline['name']}:")
        for title, items in (("fixed", fixed), ("broken", broken)):
            print(f"{title} ({len(items)}):")
            print("\n".join(map(describe, items)))
        if noisy is None:
            print("\nno verdict: pass --noise <run> <run>")
        else:
            accepted, checks = verdict(baseline["leads"], rows, len(noisy))
            print(f"\n{'ACCEPT' if accepted else 'REJECT'}")
            for ok, why in checks:
                print(f"  {'ok  ' if ok else 'FAIL'} {why}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    main()
