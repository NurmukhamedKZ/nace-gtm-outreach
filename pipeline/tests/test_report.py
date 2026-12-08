import csv
import json

import libsql
import pytest

import db
import export_blind
import metrics

SONNET, HAIKU = "anthropic/claude-sonnet-5.5", "anthropic/claude-haiku-5.5"
AFTER = "2026-12-08T00:00:00Z"  # a run started after metrics.AB_SINCE


@pytest.fixture(params=["sqlite3", "libsql"])
def conn(tmp_path, request):
    conn = (db.connect(f"file:{tmp_path}/t.db") if request.param == "sqlite3"
            else db.setup(db.Turso(lambda: libsql.connect(f"{tmp_path}/t.db"))))
    conn.execute("INSERT INTO repos (full_name) VALUES ('a/one'), ('a/two')")
    conn.execute("INSERT INTO people (login,name) VALUES ('ann','Ann Lee'), ('bob',NULL)")
    leads = [  # id, login, product, drex_fit, status, human_label, reject_reason, cost, latency
        (1, "ann", "router", 0.8, "approved", 1, None, 0.02, 4000),
        (2, "bob", "router", 0.5, "rejected", 0, "bad_tone", 0.02, 2000),
        (3, "cat", "none", 0.9, "skipped", 1, None, 0.001, 300),
        (4, "dan", "docs", 0.01, "skipped", 0, None, 0.001, 300),
        (5, "eve", None, None, "new", None, None, 0, 0),
        (6, "fay", "docs", 0.7, "skipped", 1, None, 0.001, 300),  # fit, but unreachable
    ]
    for lead in leads:
        conn.execute("INSERT INTO leads (id,login,product,drex_fit,status,human_label,reject_reason,cost_usd,"
                     "latency_ms,token,repo) VALUES (?,?,?,?,?,?,?,?,?,?,'a/one')", (*lead, f"tok{lead[0]}"))
    for lead_id, edited, model, cost in ((1, 0, SONNET, 0.012), (2, 1, HAIKU, 0.002)):
        conn.execute("INSERT INTO drafts (lead_id,channel,subject,body,edited,model,cost_usd,created_at)"
                     " VALUES (?,'email','Your router',?,?,?,?,?)",
                     (lead_id, f"Personal text http://x.app/r/tok{lead_id}", edited, model, cost, AFTER))
    # written before the token-limit fix: part of the funnel, not of the A/B
    conn.execute("INSERT INTO drafts (lead_id,channel,subject,body,model,cost_usd,created_at)"
                 " VALUES (1,'email','Old','Old text http://x.app/r/tok1',?,9,'2026-12-07T19:14:00Z')", (SONNET,))
    for kind, ref, login, strength in (("pr", "#1", "ann", "M"), ("pr", "#2", "bob", "S"), ("issue", "#3", "ann", "W"),
                                       ("dependency", "r.txt", "eve", "S")):
        conn.execute("INSERT INTO signals (repo,login,product,strength,kind,ref) VALUES ('a/one',?,'router',?,?,?)",
                     (login, strength, kind, ref))
    for lead_id, kind, meta in ((1, "approved", None), (1, "sent", '{"dry_run": true}'), (1, "click", None),
                                (1, "click", None), (2, "rejected", None),
                                (2, "sent", '{"dry_run": true}'), (2, "sent", None)):  # dry-run, later for real
        conn.execute("INSERT INTO events (lead_id,type,at,meta) VALUES (?,?,'2026-12-07',?)", (lead_id, kind, meta))
    done = "2026-12-07T00:05:00Z"
    for trigger, error, finished in (("schedule", None, done), ("schedule", "boom", done), (None, None, done),
                                     ("schedule", None, None)):  # killed by the job timeout
        conn.execute("INSERT INTO pipeline_runs (started_at,stats,cost_usd,error,finished_at)"
                     " VALUES ('2026-12-07T00:00:00Z',?,0.5,?,?)",
                     (json.dumps({"trigger": trigger} if trigger else {}), error, finished))
    conn.commit()
    return conn


def test_numbers(conn):
    m = metrics.collect(conn)
    assert m["funnel"] == [("repos", 2), ("signals", 4), ("leads", 6), ("processed", 5), ("fit", 2), ("drafted", 2),
                           ("approved", 1), ("sent", 2), ("click", 1), ("reply", 0)]
    assert m["sent_dry_run"] == 1
    # fit = product != 'none' and drex_fit >= the threshold: ann, bob, fay
    assert m["confusion"] == {"tp": 2, "fp": 1, "fn": 1, "tn": 1, "n": 5, "unreachable": 1}
    assert m["edited"] == 1
    assert m["reasons"] == [("bad_tone", 1)]
    assert m["cost"] == pytest.approx(0.043)
    assert m["latency_ms"] == 6900
    assert m["runs"] == {"total": 4, "failed": 1, "unfinished": 1, "schedule": 3, "local": 1,
                         "cost": pytest.approx(2.0)}
    kinds = {r["kind"]: (r["signals"], r["s"], r["people"], r["drafted"], r["approved"]) for r in m["kinds"]}
    assert kinds == {"pr": (2, 1, 2, 2, 1), "issue": (1, 0, 1, 1, 1), "dependency": (1, 1, 1, 0, 0)}
    products = {r["product"]: (r["leads"], r["drafted"], r["approved"]) for r in m["products"]}
    assert products == {"router": (2, 2, 1), "none": (1, 0, 0), "docs": (2, 0, 0), "—": (1, 0, 0)}


def test_markdown(conn):
    text = metrics.markdown(metrics.collect(conn))
    assert f"| {SONNET} | 1 | $0.0120 | 100% (1) | 0% (0) | 0% (0) |" in text
    assert f"| {HAIKU} | 1 | $0.0020 | 0% (0) | 100% (1) | 100% (1) |" in text
    assert "| Precision | 67% (2 / 3) |" in text
    assert "| Agreement | 60% (3 / 5) |" in text
    assert "| Cost per draft, all included | $0.0215 |" in text  # skipped leads' cost counts too
    assert "| Cost per processed lead | $0.0086 |" in text
    assert "| Time per processed lead | 1.4 s |" in text
    assert "| Manual equivalent (~15 min per draft) | 0.5 h |" in text


def test_empty_database(tmp_path):
    text = metrics.markdown(metrics.collect(db.connect(f"file:{tmp_path}/empty.db")))
    assert "| Precision | — (0 / 0) |" in text
    assert "| Cost per draft, all included | — |" in text


def read(path):
    with open(path, encoding="utf-8-sig", newline="") as file:
        return list(csv.DictReader(file))


def add_drafts(conn, models):
    """One more unedited email draft per model name, on new leads 10, 11, ..."""
    conn.execute("UPDATE drafts SET edited=0")
    for number, model in enumerate(models, 10):
        conn.execute("INSERT INTO leads (id,token,login,repo,status) VALUES (?,?,?,'a/one','drafted')",
                     (number, f"tok{number}", f"user{number}"))
        conn.execute("INSERT INTO drafts (lead_id,channel,subject,body,model,created_at) VALUES (?,'email','S',?,?,?)",
                     (number, f"Text http://x.app/r/tok{number}", model, AFTER))
    conn.commit()


def test_blind_export_and_scores(conn, tmp_path):
    add_drafts(conn, [SONNET, SONNET, HAIKU])  # 3 sonnet and 2 haiku drafts in total
    export_blind.export(conn, 5, tmp_path)
    texts, key = read(tmp_path / "blind_eval.csv"), read(tmp_path / "blind_key.csv")
    assert list(texts[0]) == ["id", "text"] and list(key[0]) == ["id", "variant"]
    variants = [r["variant"] for r in key]
    assert {v: variants.count(v) for v in variants} == {SONNET: 2, HAIKU: 2, "baseline": 2}  # equal parts
    assert [r["id"] for r in texts] == [r["id"] for r in key] == [str(n) for n in range(1, 7)]
    assert all("/r/preview" in r["text"] and "/r/tok" not in r["text"] for r in texts)  # raters must not log clicks
    assert not any("Old text" in r["text"] for r in texts)
    variant = {r["id"]: r["variant"] for r in key}
    assert all("Check out Nace Drex" in r["text"] for r in texts if variant[r["id"]] == "baseline")
    with pytest.raises(SystemExit):  # never overwrite the key of a running evaluation
        export_blind.export(conn, 5, tmp_path)

    scored = tmp_path / "blind_eval_scored.csv"
    marks = {SONNET: (5, 4), HAIKU: (3, ""), "baseline": (1, 2)}
    with open(scored, "w", encoding="utf-8-sig", newline="") as file:
        out = csv.writer(file)
        out.writerow(["id", "text", "rater1", "rater2"])
        for r in texts:
            out.writerow([r["id"], r["text"], *marks[variant[r["id"]]]])
    assert metrics.blind(scored) == {SONNET: (4.5, 4), HAIKU: (3.0, 2), "baseline": (1.5, 4)}
    scored.write_text(scored.read_text(encoding="utf-8-sig").replace(",5,4", ",9,4"), encoding="utf-8")
    with pytest.raises(SystemExit):  # a score outside 1-5 is a typo, not data
        metrics.blind(scored)


def test_baseline_greets_by_first_name_or_login(conn, tmp_path):
    conn.execute("UPDATE drafts SET edited=0")
    export_blind.export(conn, 5, tmp_path)
    greetings = "".join(r["text"] for r in read(tmp_path / "blind_eval.csv") if "Check out Nace Drex" in r["text"])
    assert "Hi Ann," in greetings or "Hi bob," in greetings


def test_blind_file_saved_by_a_spreadsheet(tmp_path):
    (tmp_path / "blind_key.csv").write_text("id,variant\n1,ours\n")
    scored = tmp_path / "blind_eval_scored.csv"
    scored.write_text('id;text;anna;ben\n1;"Subject: a, b";4;5\n')  # Excel in a Russian locale
    assert metrics.blind(scored) == {"ours": (4.5, 2)}
    scored.write_text("id,text,score,score\n1,x,4,5\n")
    with pytest.raises(SystemExit):  # one rater would silently disappear
        metrics.blind(scored)


def test_blind_skips_edited_drafts(conn, tmp_path):
    export_blind.export(conn, 5, tmp_path)
    assert [r["variant"] for r in read(tmp_path / "blind_key.csv") if r["variant"] != "baseline"] == [SONNET]
    assert len(read(tmp_path / "blind_key.csv")) == 2  # bob's draft was edited by hand


def test_a_failed_lead_without_a_saved_answer_and_an_empty_ab(conn):
    conn.execute("""UPDATE leads SET drex_raw='{"source": "drex"}' WHERE id=1""")  # the others have none
    conn.execute("DELETE FROM drafts")
    text = metrics.markdown(metrics.collect(conn))
    assert "Scored by: drex 1." in text
    assert "No drafts since then yet." in text
