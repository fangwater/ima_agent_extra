"""Derive printed-analyst evidence for a set of publication years. No model or OCR calls.

    python -m agent.run_printed_analysts data/agent_improvements/<run> --years 2024 2025 2026

Reads the database, source PDFs and cached OCR; writes only the artifact directory, which
``agent.import_printed_analysts`` loads.
"""

import argparse
import gzip
import json
import multiprocessing as mp
import os
import random
import re
from collections import Counter, defaultdict
from pathlib import Path

import psycopg
import pymupdf
from psycopg.rows import dict_row

from . import printed_analysts as pa
from .paths import ROOT

SERIES = (  # institution, title fragment, binding
    ("国泰君安期货", "商品研究晨报", "head"), ("国泰君安期货", "所长早读", "head"), ("银河期货", "能化早报", "tail"), ("银河期货", "早盘观察", "tail"),
    ("南华期货", "早评", "group"), ("南华期货", "早市观点汇总", "group"), ("五矿期货", "文字早评", "note"), ("广发期货", "日报", "page"), ("中泰期货", "晨会纪要", "table"),
    ("建信期货", "", "role"), ("华宝期货", "", "role"), ("五矿期货", "", "role"),
)
_SPLIT = re.compile(r"[，,、 ;；]+")
_STATE = {}


def series_of(report):
    if not report["name"] or report["status"] != "resolved":  # an unversioned signer proves nothing
        for institution, fragment, method in SERIES:
            if report["institution"] == institution and fragment in report["title"]:
                return method
    return None


def read_pages(path, sha, only=None):
    with pymupdf.open(ROOT / path) as doc:
        count = len(doc)
        wanted = range(count) if only is None else sorted({i for i in only(count) if 0 <= i < count})
        pages = []
        for i in wanted:
            text = doc[i].get_text()
            pages.append((text, doc[i].get_text("words") if pa._CODE.search(text) else []))
    if sum(len(pa.squeeze(t)) for t, _ in pages) >= 200:
        return pages, False
    for cached in sorted((ROOT / "artifacts" / sha / "parse").glob("*/prepared.json")):
        prepared = json.loads(cached.read_text(encoding="utf-8"))["pages"]
        scanned = {p["page_number"]: pa.ocr_page(p.get("ocr", {}).get("lines", [])) for p in prepared}
        if any(text for text, _ in scanned.values()):
            return [scanned.get(i + 1, ("", [])) for i in range(count)], True
    return pages, False


def _learn(report):
    try:
        pages, scanned = read_pages(report["path"], report["sha"], lambda n: (0, n - 2, n - 1))
    except (RuntimeError, OSError, ValueError, KeyError):
        return report["institution"], []
    pairs = pa.sole_pairs(pages, [n for n in _SPLIT.split(report["listed"] or "") if n])
    for text, words in pages:
        if pa._CODE.search(text):
            if scanned:  # normalised coordinates -> points, the unit the layout rule expects
                words = [(w[0] * 595, w[1] * 842, w[2] * 595, w[3] * 842, re.sub(r"(?:首席|资深|高级)?(?:分析师|研究员)$", "", w[4]))
                         for w in words]
            pairs |= pa.learn_pairs(text, words, _STATE["authors"].get(report["institution"], set()))
    return report["institution"], sorted(pairs)


def _roster(report):
    try:
        pages, scanned = read_pages(report["path"], report["sha"])
        own = _STATE["owned"].get(report["institution"], frozenset()) if scanned else frozenset()
        listed = [n for n in dict.fromkeys(_SPLIT.split(report["listed"] or "")) if n]
        if report["name"] and not listed:
            listed = [report["name"]]
        result = pa.roster(pages, _STATE["directory"], listed, own)
        if pa.plausible_name(report["name"], listed) and result["status"] not in ("complete", "team", "sections"):
            # Keep an unversioned legacy signer, but only with credentials proven to be theirs.
            mine = [c for c in map(pa.canonical_code, report["cert"].split("/"))
                    if _STATE["directory"].get(c) == report["name"]]
            result = {"status": "complete", "people": [{"name": report["name"], "codes": mine, "page": 0}],
                      "unknown": [], "confirmed_by": "legacy"}
    except (RuntimeError, OSError, ValueError, KeyError) as error:
        return report["sha"], {"status": "error", "people": [], "error": str(error)[:200]}
    return report["sha"], {**result, "scanned": scanned}


def _bind(job):
    report, method, views = job
    directory = _STATE["directory"]
    try:
        pages, _ = read_pages(report["path"], report["sha"])
    except (RuntimeError, OSError, ValueError, KeyError):
        return [(report["run"], v["item"], method, None, "error", v["product"]) for v in views]
    texts = [text for text, _ in pages]
    if method == "head":
        sections = pa.head_sections(texts, directory)
        bind = lambda v: pa.bind_head(texts, v, sections)
    elif method == "tail":
        bind = lambda v: pa.bind_tail(texts, v, directory)
    elif method == "group":
        bind = lambda v: pa.bind_group(texts, v, directory)
    elif method == "note" and any(pa._NOTE.search(pa.squeeze(t)) for t in texts):
        bind = lambda v: pa.bind_note(texts, v, directory)
    elif method == "page":
        own = _STATE["owned"].get(report["institution"], frozenset())
        bind = lambda v: pa.bind_page(pages, v, directory, own)
    else:
        rows = (next((r for t in texts[:-3:-1] if (r := pa.duty_table(t, directory))), [])
                if method == "table" else pa.duties(texts[0], directory) if texts else [])
        bind = lambda v: pa.bind_duty(v, rows)
    return [(report["run"], v["item"], method, *bind(v), v["product"]) for v in views]


def fetch_reports(conn, years):
    return conn.execute("""
        SELECT l.run_id run,l.pdf_sha256 sha,l.pdf_path path,l.title,coalesce(nullif(i.institution,''),ri.institution,'') institution,
               coalesce(btrim(i.analyst_name),'') name,coalesce(i.analyst_cert,'') cert,
               coalesce(i.byline_evidence->>'status','') status,i.publish_date date,
               (SELECT nullif(btrim(r.metadata->>'author'),'') FROM ima_reports.reports r
                WHERE r.sha256=l.pdf_sha256 AND r.metadata ? 'author'
                ORDER BY r.source_available_at DESC NULLS LAST,r.first_seen_at DESC LIMIT 1) listed
        FROM ima_reports.digest_v2_latest_runs l
        JOIN ima_reports.digest_v2_report_identities i USING (pdf_sha256)
        LEFT JOIN ima_reports.report_print_institutions ri USING (pdf_sha256)
        WHERE left(i.publish_date,4)=ANY(%s) ORDER BY l.pdf_sha256""", (years,)).fetchall()


def fetch_codes(conn):
    rows = conn.execute("""
        SELECT code,analyst_name name,trusted,count(*) n FROM (
            SELECT unnest(string_to_array(analyst_cert,'/')) code,analyst_name,
                   (byline_evidence->>'status'='resolved' AND identity_version IS NOT NULL) IS TRUE trusted
            FROM ima_reports.digest_v2_report_identities
            WHERE analyst_cert IS NOT NULL AND analyst_name<>'') x GROUP BY 1,2,3""").fetchall()
    signed = pa.build_directory([(r["code"], r["name"], r["n"]) for r in rows if r["trusted"]])
    legacy = pa.build_directory([(r["code"], r["name"], r["n"]) for r in rows if not r["trusted"]], minimum=1)
    return signed, legacy


def dump(path, value):
    with gzip.open(path, "wt", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--years", nargs="+", required=True)
    parser.add_argument("--workers", type=int, default=12)
    parser.add_argument("--limit", type=int, help="deterministic sample size per stage, for trials")
    opt = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    pymupdf.TOOLS.mupdf_display_errors(False)
    target = ROOT / opt.directory
    target.mkdir(parents=True, exist_ok=True)
    context = mp.get_context("fork")
    rng = random.Random(20261222)
    trim = lambda rows: rng.sample(rows, min(opt.limit, len(rows))) if opt.limit else rows

    with psycopg.connect("", row_factory=dict_row) as conn:
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        reports = fetch_reports(conn, opt.years)
        signed, legacy = fetch_codes(conn)
        jobs = trim([(r, m) for r in reports if (m := series_of(r))])
        by_run = defaultdict(list)
        for start in range(0, len(jobs), 2000):
            for v in conn.execute("""SELECT run_id,item_id item,page_number page,target_product product,quote
                    FROM ima_reports.digest_v2_views WHERE run_id=ANY(%s) AND attribution_kind='author'
                    AND review_status IN ('verified','code_validated')""",
                                  ([r["run"] for r, _ in jobs[start:start + 2000]],)):
                by_run[v["run_id"]].append(v)
    print("reports", len(reports), "series", Counter(m for _, m in jobs), flush=True)

    # 1. Credential owners.
    listed = defaultdict(Counter)
    for r in reports:
        listed[r["institution"]].update(_SPLIT.split(r["listed"] or ""))
    _STATE["authors"] = {i: {n for n, c in names.items() if c >= 3 and re.fullmatch(r"[\u4e00-\u9fff]{2,4}", n)}
                         for i, names in listed.items()}
    groups = defaultdict(list)
    for r in reports:
        if not r["name"]:
            groups[r["institution"], r["date"][:4]].append(r)
    sample = [r for g in groups.values() for r in g[:20 if opt.limit else 400]]
    # Reports arrive ordered by content hash, so the sample is stable between runs.
    seen, places = Counter(), Counter()
    with context.Pool(opt.workers) as pool:
        for institution, pairs in pool.imap_unordered(_learn, sample, 8):
            seen.update(map(tuple, pairs))
            places.update((c, n, institution) for c, n in pairs)
    layout = pa.build_directory([(c, n, k) for (c, n), k in seen.items()], minimum=5,
                                catalogued=sum(listed.values(), Counter()))
    known = {n for names in listed.values() for n, c in names.items() if c >= 3}
    signed = {c: n for c, n in signed.items() if pa.plausible_name(n, known)}  # 经济学硕士 -> not a person
    known |= set(signed.values())
    layout = {c: n for c, n in layout.items() if pa.plausible_name(n, known)}
    directory, disputed = pa.merge_directories(signed, layout, known)
    owned = defaultdict(set)  # institution -> codes proven there
    for r in reports:
        if r["status"] == "resolved" and r["cert"]:
            owned[r["institution"]].update(pa.canonical_code(c) for c in r["cert"].split("/"))
    for (code, name, institution), n in places.items():
        if n >= 5 and directory.get(code) == name:
            owned[institution].add(code)
    _STATE["owned"] = {i: frozenset(c for c in codes if c in directory) for i, codes in owned.items()}
    _STATE["directory"] = directory
    credentials = [{"code": c, "name": n, "documents": seen[c, n],
                    "institutions": {i: k for (cc, nn, i), k in places.items() if (cc, nn) == (c, n) and i},
                    "replaces": legacy.get(c) if legacy.get(c) != n else None}
                   for c, n in sorted(layout.items()) if directory.get(c) == n and signed.get(c) != n]
    (target / "credentials.json").write_text(json.dumps(credentials, ensure_ascii=False, indent=1))
    (target / "directory.json").write_text(json.dumps(directory, ensure_ascii=False, sort_keys=True))
    print("directory", len(directory), "learned", len(credentials), "disputed", sorted(disputed), flush=True)

    # 2. Report rosters, wherever the current answer is a truncated list, a team, or nothing.
    replaced = {(c["code"], c["replaces"]) for c in credentials if c["replaces"]}
    chosen = []
    for r in reports:
        count = len([x for x in _SPLIT.split(r["listed"] or "") if x])
        guessed = r["status"] not in ("multiple", "team", "section_or_roster")
        if r["name"]:
            wrong = any((pa.canonical_code(c), r["name"]) in replaced for c in r["cert"].split("/"))
            # Signatures parsed before versioning were never checked against their layout.
            if wrong or r["status"] != "resolved":
                chosen.append((r, True))
        else:
            chosen.append((r, guessed and count >= 3))
    replaces_guess = {r["sha"]: flag for r, flag in chosen}
    with context.Pool(opt.workers) as pool:
        rosters = dict(pool.imap_unordered(_roster, trim([r for r, _ in chosen]), 8))
    for sha, result in rosters.items():
        result["replaces_guess"] = replaces_guess[sha]
    dump(target / "rosters.json.gz", rosters)
    print("rosters", Counter((v["status"], v.get("scanned"), v["replaces_guess"]) for v in rosters.values()), flush=True)

    # 3. Product sections and printed duties.
    with context.Pool(opt.workers) as pool:
        views = [x for part in pool.imap_unordered(
            _bind, [(r, m, by_run[r["run"]]) for r, m in jobs if by_run[r["run"]]], 4) for x in part]
    dump(target / "views.json.gz", views)
    print("views", Counter((x[2], x[4]) for x in views).most_common(), flush=True)


if __name__ == "__main__":
    main()
