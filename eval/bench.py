"""Selection bench: judge the labeled leads with one variant of the code, and compare runs.

    python eval/bench.py --code <repo folder> --name <run> --labels a.csv b.csv ...   [--baseline <run> --noise <run> <run>]
    python eval/bench.py --noise <run> <run>                                          only compare two stored runs
    --fresh-models              do not read the model cache (to measure how much the models vary)
    --as-of <sample.json>=<day>  the labeling day of a new sample

The data names people, so it lives outside the repository, in $EVAL_DIR: base.db (see copy_db.py), key3.json
(the stratum of each lead of the weighted sample), cache/ (GitHub answers), models/ (Drex and OpenRouter answers,
by request) and runs/. Every lead is judged as of the day it was labeled: its "now", the files and the commit lists
of its repositories. Profiles and the like have no history: they are read as they are and counted in the report.
Two outcomes are measured: "selected" (run.judge says yes) and "queued" (it also gets an email and a line of code
to quote, as in run.process_lead). No letter is written.
"""
import argparse
import csv
import hashlib
import json
import logging
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import unquote

import httpx

ROOT = Path(__file__).resolve().parent.parent
EVAL_DIR = Path(os.environ.get("EVAL_DIR") or "/Users/nurma/vscode_projects/nace-eval")
# ponytail: how many skipped leads there were when 65 of them were sampled (labels3 and 4), an estimate
SKIPPED_POOL = 700
# the day each sample was labeled; a new sample comes with --as-of
SAMPLES = {"leads.json": "2026-12-08", "leads2.json": "2026-12-08",
           "leads3.json": "2026-12-09", "leads4.json": "2026-12-09"}


def load_env():
    """The .env next to the bench: a variant folder may not have one."""
    path = ROOT / ".env"
    for line in path.read_text().splitlines() if path.exists() else []:
        key, sep, value = line.partition("=")
        if sep and value.strip() and not key.lstrip().startswith("#"):
            os.environ.setdefault(key.strip().removeprefix("export "), value.strip().strip("\"'"))


# --- caches ---

def entry(folder, *key):
    return folder / hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()


def save(file, data):
    # an interrupted run must not leave half an answer; two runs side by side each write their own
    part = file.with_suffix(f".{os.getpid()}.part")
    part.write_bytes(data)
    part.replace(file)


def cache_models(llm, folder, fresh=False):
    """Replace llm.post (Drex and OpenRouter both go through it) with a version that remembers answers by
    (url, body). The key is not part of either. With `fresh` nothing is read, and a stored answer stays."""
    folder.mkdir(parents=True, exist_ok=True)
    real = llm.post

    def post(url, key, body):
        file = entry(folder, url, body)
        if not fresh and file.exists():
            data = json.loads(file.read_text())
            # the callers add the price from "usage" to llm.meter: a stored answer costs nothing
            data["usage"] = (data.get("usage") or {}) | {"cost": 0, "input_tokens": 0}
            return data
        data = real(url, key, body)
        if not file.exists() and usable(llm, data):
            save(file, json.dumps(data).encode())
        return data

    llm.post = post


def usable(llm, data):
    """An answer worth repeating forever. Not an error inside a 200, an empty or cut off answer, or prose where
    the pipeline reads JSON: those are a bad moment, and the next run should ask again."""
    if data.get("answers"):
        return True
    choice = (data.get("choices") or [{}])[0]
    if choice.get("finish_reason") == "length":
        return False
    try:
        llm.parse_json((choice.get("message") or {}).get("content") or "")
    except ValueError:
        return False
    return True


def cache_github(github, folder):
    """Replace github.request and github.tarball with versions that remember answers on disk, "gone" ones too.
    Only status and body are stored, never request headers: the token stays out of the cache."""
    folder.mkdir(parents=True, exist_ok=True)
    real_request, real_tarball = github.request, github.tarball

    def reply(method, path, status, body=""):
        response = httpx.Response(status, content=body.encode(),
                                  request=httpx.Request(method, "https://api.github.com" + path))
        response.raise_for_status()
        return response

    def request(method, path, **kwargs):
        accept = (kwargs.get("headers") or {}).get("Accept")
        file = entry(folder, method, path, kwargs.get("params"), kwargs.get("json"), accept)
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
        file = entry(folder, "TARBALL", full_name)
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


# --- GitHub as of the labeling day ---

SIGNAL_LINK = re.compile(r"https://github\.com/([^/]+/[^/]+)/blob/([0-9a-f]{40})/([^#?]*)")


def signal_shas(signals):
    """{(repository, file): commit} from the links of the signals, and {(repository, None): the newest of them}."""
    shas = {}
    for signal in sorted(signals, key=lambda s: s["updated_at"] or ""):
        match = SIGNAL_LINK.match(signal["url"] or "")
        if match:
            repo = match[1].lower()
            shas[repo, unquote(match[3])] = shas[repo, None] = match[2]
    return shas


def pin_github(github, lead):
    """Wrap github.request and github.tarball so that they show repositories as they were for `lead`, which the
    caller fills in: "until" (the end of the labeling day), "shas" (signal_shas) and "unpinned", a list that
    collects the requests that could only be answered with today's data."""
    request, tarball = github.request, github.tarball

    def commit_of(repo, path=None):
        """The commit a signal links to, else the last one of that day, else None."""
        sha = lead["shas"].get((repo.lower(), path)) or lead["shas"].get((repo.lower(), None))
        if sha:
            return sha
        try:
            commits = request("GET", f"/repos/{repo}/commits", params={"until": lead["until"], "per_page": 1}).json()
        except Exception as error:
            if not github.is_gone(error):
                raise
            return None
        return commits[0]["sha"] if commits else None

    def pinned(method, path, **kwargs):
        match = re.match(r"/repos/([^/]+/[^/]+)(.*)", path)
        repo, rest = match.groups() if match else (None, "")
        params = kwargs.get("params") or {}
        if rest == "/commits":
            kwargs["params"] = params | {"until": min(params.get("until") or lead["until"], lead["until"])}
        elif rest.startswith(("/readme", "/contents/")):
            sha = commit_of(repo, unquote(rest.removeprefix("/contents/")))
            if sha:
                kwargs["params"] = {"ref": sha} | params
            else:
                lead["unpinned"].append(path)
        elif rest == "/git/trees/HEAD" and (sha := commit_of(repo)):
            path = f"/repos/{repo}/git/trees/{sha}"
        elif not re.fullmatch(r"/(commits|git/trees|git/blobs|git/commits)/[0-9a-f]{40}", rest):  # those never change
            lead["unpinned"].append(path)
        return request(method, path, **kwargs)

    def pinned_tarball(full_name):
        sha = commit_of(full_name)
        if not sha:
            lead["unpinned"].append(f"/repos/{full_name}/tarball")
            return tarball(full_name)
        # github.tarball takes only a name and appends "/tarball" to it: the "#" cuts that off
        return tarball(f"{full_name}/tarball/{sha}#")

    github.request, github.tarball = pinned, pinned_tarball


# --- the path to the queue ---

def lost_at(run, rules, conn, cfg, person, repo, best, signals, result):
    """The steps of run.process_lead between a lead that passed judge and its draft: None if it gets to the draft,
    else the step that loses it.
    ponytail: suppression and "another lead already has this repository or line" are left out, they depend on the
    order production happened to work in, not on the code being measured."""
    product = result["answers"]["product"]["choice"]
    if run.integrator(cfg, result, repo["full_name"]):  # an issue to the maintainers: no email, as in run.propose
        own = [s for s in signals
               if s["repo"] == repo["full_name"] and s["kind"] in ("code", "dependency", "contributor")]
        return None if run.extract_evidence(cfg, product, own, plug_in=True) else "no_evidence"
    if rules.channel(best, repo["stars"]) == "email" and not (
            person["email"] or run.commit_email(conn, person, signals)):
        return "no_email"
    if run.vendor_staff(cfg, person):
        return "vendor_staff"
    return None if run.extract_evidence(cfg, product, signals) else "no_evidence"


# --- metrics ---

def read_as_of(labels, extra):
    """{lead_id: labeling day} from the sample files next to the labels, and from --as-of <sample>=<day>."""
    samples = {path.parent / name: day for path in labels for name, day in SAMPLES.items()}
    samples = {path: day for path, day in samples.items() if path.is_file()}
    for item in extra:
        path, _, day = item.rpartition("=")
        try:
            date.fromisoformat(day)
        except ValueError:
            path = ""
        if not Path(path).is_file():
            sys.exit(f"--as-of {item}: expected <sample file>=<YYYY-MM-DD>")
        samples[Path(path)] = day
    return {int(lead["lead_id"]): day for path, day in samples.items() for lead in json.loads(path.read_text())}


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


def as_queue(rows):
    """The same rows with "reached the queue" as the decision, for metrics and comparisons."""
    return [r | {"passed": r.get("queued", False)} for r in rows]


def losses(rows):
    """How many good leads there are, how many pass selection and reach the queue, and where the others go."""
    good = [r for r in rows if r["label"] and not r["error"]]
    return {"good": len(good), "selected": sum(r["passed"] for r in good), "queued": sum(r["queued"] for r in good),
            "lost": dict(Counter(r["lost_at"] for r in good if r["lost_at"]))}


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
    """The acceptance rule: (the branch that accepts, "a" or "b", or None; [(ok, explanation)]).
    (a) more of the good leads at about the same precision, or (b) clearly better precision with no good lead less.
    Every check after those two holds for both."""
    pairs = paired(base, new)
    before, after = metrics([o for o, _ in pairs])["weighted"], metrics([n for _, n in pairs])["weighted"]
    if not before:
        return None, [(False, "no leads of the weighted sample in both runs")]
    fixed, broken = changes(base, new)
    net = len(fixed) - len(broken)
    judged = {r["lead_id"] for r in base if not r.get("error")}
    lost = sum(1 for r in new if r.get("error") and r["lead_id"] in judged)
    recall = f"weighted recall {before['recall']:.1%} -> {after['recall']:.1%}"
    precision = f"weighted precision {before['precision']:.1%} -> {after['precision']:.1%}"
    gain = after["precision"] - before["precision"]
    branches = {
        "a": (after["recall"] > before["recall"] and gain >= -0.03 - 1e-9,
              f"(a) {recall} (must go up), {precision} (may drop 3 points at most)"),
        "b": (gain >= 0.03 - 1e-9 and after["recall"] >= before["recall"] - 1e-9,
              f"(b) {precision} (must gain 3 points at least), {recall} (must not drop)")}
    checks = [
        (net >= 2 * noise,
         f"fixed {len(fixed)} - broken {len(broken)} = {net} (needs 2 x noise = {2 * noise})"),
        (net >= 3, f"fixed - broken = {net} (needs 3 at least)")]
    if lost:  # they are in no metric above: a variant must not gain by crashing on the hard ones
        checks.append((False, f"{lost} leads judged by the baseline failed in this run, run it again"))
    branch = next((name for name, (ok, _) in branches.items() if ok), None)
    return branch if all(ok for ok, _ in checks) else None, [*branches.values(), *checks]


# --- one run ---

def evaluate(code, labels, stratum, as_of, base_db, data, fresh=False):
    """Judge every labeled lead with the code in `code`, on a throwaway copy of the database, and follow the ones
    that pass to the queue. The caches are in the folder `data`."""
    rows, missing, failed_in_a_row = [], [], 0
    pin = {"until": None, "shas": {}, "unpinned": [], "failed": []}  # of the lead being judged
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

        cache_github(github, data / "cache")
        pin_github(github, pin)  # on top: the cache keeps the pinned requests
        cache_models(llm, data / "models", fresh)

        def watched(call):
            """usage_sources and extract_evidence swallow a failed download or model call and fall back: remember
            it, or the lead would count as decided on less than the code asked for."""
            def wrapper(*args):
                try:
                    return call(*args)
                except Exception as error:
                    if not github.is_gone(error):
                        pin["failed"].append(f"{type(error).__name__}: {error}")
                    raise
            return wrapper

        github.tarball, llm.post = watched(github.tarball), watched(llm.post)
        conn = db.connect(f"file:{copy}")
        # production added these after a lead passed: the queue path has to find them again
        for p in conn.execute("SELECT login, email, company FROM people WHERE email_source='commit'").fetchall():
            company = None if p["company"] == rules.company(None, p["email"], None) else p["company"]
            conn.execute("UPDATE people SET email=NULL, email_source=NULL, company=? WHERE login=?",
                         (company, p["login"]))
        conn.commit()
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
                   "stratum": stratum.get(lead_id), "as_of": as_of[lead_id], "passed": False, "queued": False,
                   "lost_at": None, "integration": False, "skip_reason": None, "product": None, "fit": None,
                   "answers": None, "pattern": None, "signal_product": None, "unpinned": [], "error": None}
            rows.append(row)
            try:
                signals = people.get(login, [])
                now = datetime.fromisoformat(f"{as_of[lead_id]}T23:59:59+00:00")
                pin.update(until=f"{as_of[lead_id]}T23:59:59Z", shas=signal_shas(signals), unpinned=row["unpinned"],
                           failed=[])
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
                # production writes to such a tool's maintainers even when it fails selection, see report()
                row["integration"] = bool(answers) and bool(run.integrator(cfg, result, repo["full_name"]))
                if passed:
                    row["lost_at"] = lost_at(run, rules, conn, cfg, person, repo, best, signals, result)
                    row["queued"] = row["lost_at"] is None
                if pin["failed"]:
                    raise RuntimeError(f"a call failed and the pipeline went on without it: {pin['failed'][0]}")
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
                  f"{row['skip_reason'] or row['product'] or ''}"
                  f"{' queued' if row['queued'] else ' lost: ' + row['lost_at'] if row['lost_at'] else ''}",
                  file=sys.stderr, flush=True)
        conn.close()
    return rows, missing, llm.meter["cost"]


# --- command line ---

def load_run(name):
    """A stored run by name ("base-pinned-1") or path."""
    for path in (Path(name), EVAL_DIR / name, EVAL_DIR / "runs" / f"{name}.json"):
        if path.is_file():
            result = json.loads(path.read_text())
            if "metrics_queue" not in result:
                sys.exit(f"{name} was made by the old bench (today's data, no queue path): not comparable")
            return result
    sys.exit(f"no such run: {name}")


OUTCOMES = (("selected", lambda rows: rows), ("queued", as_queue))


def describe(row):
    drex = "-" if row["fit"] is None else f"{row['fit']:.3f}"
    return (f"  {row['lead_id']:>5} {row['login']} ({row.get('repo')}) label {row['label']}, now "
            f"{'passes' if row['passed'] else 'skipped'}: "
            f"{row.get('skip_reason') or row.get('lost_at') or row['product']}, fit {drex}")


def report(result):
    print(f"\n{result['name']}: {len(result['leads'])} leads, ${result['cost_usd']:.4f}, {result['seconds']:.0f}s")
    print(f"{'':<18}{'leads':>6}{'chosen':>8}{'right':>8}{'good':>8}{'precision':>11}{'recall':>8}{'PR-AUC':>8}")
    for outcome, key in (("selected", "metrics"), ("queued", "metrics_queue")):
        for name, m in result[key].items():
            if m:  # PR-AUC ranks by drex_fit, it says nothing about the steps after selection
                pr_auc = f"{m['pr_auc']:>8.3f}" if outcome == "selected" else ""
                print(f"{outcome + ', ' + name:<18}{m['leads']:>6}{m['selected']:>8g}{m['right']:>8g}"
                      f"{m['good']:>8g}{m['precision']:>11.1%}{m['recall']:>8.1%}{pr_auc}")
    lost = result["losses"]
    print(f"\ngood leads: {lost['good']}, selected {lost['selected']}, queued {lost['queued']}; lost on the way: "
          + (", ".join(f"{step} {n}" for step, n in sorted(lost["lost"].items())) or "none"))
    aside = [r for r in result["leads"] if r["integration"] and not r["passed"] and not r["error"]]
    print(f"not counted above: {len(aside)} leads ({sum(r['label'] for r in aside)} good) fail selection, "
          "but production would put them in the integrator queue")
    unpinned = [r for r in result["leads"] if r["unpinned"]]
    print(f"requests answered with today's data: {sum(len(r['unpinned']) for r in unpinned)}, "
          f"for {len(unpinned)} leads: {' '.join(str(r['lead_id']) for r in unpinned)}")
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
    parser.add_argument("--fresh-models", action="store_true", help="ask the models again, ignoring their cache")
    parser.add_argument("--as-of", action="append", default=[], metavar="SAMPLE=DAY",
                        help="labeling day of the leads of a sample file")
    args = parser.parse_args(argv)

    noisy = None  # {outcome: the leads decided differently by two runs of the same code}
    if args.noise:
        a, b = (load_run(x)["leads"] for x in args.noise)
        noisy = {outcome: differing(view(a), view(b)) for outcome, view in OUTCOMES}
    if not args.code:
        if args.baseline:
            parser.error("--baseline compares the run being made: it needs --code")
        if noisy is None:
            parser.error("give --code to run a variant, or --noise to compare two runs")
        for outcome, leads in noisy.items():
            print(f"noise, {outcome}: {len(leads)} of {len(paired(a, b))} leads decided differently")
            print("\n".join(map(describe, leads)))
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
    as_of = read_as_of(args.labels, args.as_of)
    undated = sorted(set(labels) - set(as_of))
    if undated:
        sys.exit(f"no labeling day for leads {undated}: pass --as-of <their sample file>=<day>")
    load_env()
    if not os.environ.get("NACE_API_KEY"):
        sys.exit("NACE_API_KEY is not set: without it the pipeline scores with Haiku, on another budget")
    if not os.environ.get("OPENROUTER_API_KEY"):
        sys.exit("OPENROUTER_API_KEY is not set: the evidence step needs it")

    commit = subprocess.run(["git", "-C", str(code), "describe", "--always", "--dirty"],  # before: it may move
                            capture_output=True, text=True).stdout.strip()
    started = time.monotonic()
    rows, missing, cost = evaluate(code, labels, stratum, as_of, base_db, EVAL_DIR, args.fresh_models)
    judged = [r for r in rows if not r["error"]]
    result = {"name": args.name, "code": str(code), "commit": commit, "labels": [str(p) for p in args.labels],
              "fresh_models": args.fresh_models, "cost_usd": cost, "seconds": time.monotonic() - started,
              "metrics": metrics(rows), "metrics_queue": metrics(as_queue(rows)), "losses": losses(rows),
              "by_pattern": shares(judged, "pattern"), "by_product": shares(judged, "signal_product"),
              "missing": missing, "leads": rows}
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(result, indent=1))
    report(result)
    print(f"\nsaved {target}")

    if noisy is not None:
        print("\nnoise: " + ", ".join(f"{outcome} {len(leads)}" for outcome, leads in noisy.items()))
    if not baseline:
        return
    for outcome, view in OUTCOMES:
        old, new = view(baseline["leads"]), view(rows)
        fixed, broken = changes(old, new)
        print(f"\n=== {outcome}, against {baseline['name']}:")
        for title, items in (("fixed", fixed), ("broken", broken)):
            print(f"{title} ({len(items)}):")
            print("\n".join(map(describe, items)))
        if noisy is None:
            print("\nno verdict: pass --noise <run> <run>")
        else:
            branch, checks = verdict(old, new, len(noisy[outcome]))
            print(f"\n{f'ACCEPT by branch ({branch})' if branch else 'REJECT'} ({outcome}); "
                  "one of (a), (b) and all the rest must hold")
            for ok, why in checks:
                print(f"  {'ok  ' if ok else 'FAIL'} {why}")


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    main()
