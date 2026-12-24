"""One person, several printed credentials: map each signature to one lasting credential.

    python -m agent.printed_identities data/agent_improvements/<run> --years 2024 2025 2026

Research houses reprint old or copied signature templates, so the same analyst can sign with two
codes, or with a colleague's. A name at an institution is mapped to its earliest own credential when
the PDFs prove it: the code belongs to a colleague (template copy), or both signatures print the
same e-mail or mobile number, or both cover the same product. Anything else stays separate.
A code already published for a person (``analyst_published_codes``) outranks every rule while it is
still their own: downstream users key on it, whatever older or additional reports turn up later.
No model calls. Writes ``aliases.json``.
"""

import argparse
import gzip
import json
import multiprocessing as mp
import os
import re
from collections import Counter, defaultdict
from pathlib import Path

import psycopg
import pymupdf
from psycopg.rows import dict_row

from . import printed_analysts as pa
from .paths import ROOT
from .run_printed_analysts import fetch_reports, read_pages

VERSION = "printed-identities-v2"
SAMPLE = 12
_EMAIL = re.compile(r"([A-Za-z][A-Za-z0-9._-]{2,})@[A-Za-z0-9-]+\.")
_MOBILE = re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")


def contacts(text, codes):
    """E-mail names and mobile numbers printed beside one of the codes."""
    found = set()
    for m in pa._CODE.finditer(text):
        if pa.canonical_code(m[0]) in codes:
            near = text[max(0, m.start() - 160):m.start()] + " " + text[m.end():m.end() + 160]
            found |= {re.sub(r"(?:_qh)?\d*$", "", e.lower()) for e in _EMAIL.findall(near)}
            found |= set(_MOBILE.findall(near))
    return {f for f in found if len(f) >= 5}


def primary(codes):
    codes = [pa.canonical_code(c) for c in codes]
    return min(codes, key=lambda c: (c[0] != "Z", c)) if codes else None


def alias_groups(signatures, directory, published=None):
    """signatures: (institution, name, codes, date, key). Yield people printed with several codes.

    published: {(institution, name): code} of the IDs downstream already uses.
    Yields (institution, name, canonical code, {other code: keys}, keys of the canonical code).
    """
    seen, pairs = defaultdict(lambda: defaultdict(list)), defaultdict(Counter)
    for institution, name, codes, day, key in signatures:
        codes = [pa.canonical_code(c) for c in codes if pa._CODE.fullmatch(c)]
        kinds = [c[0] for c in codes]
        if kinds.count("Z") > 1 or kinds.count("F") > 1 or not codes:
            continue
        if sorted(kinds) == ["F", "Z"]:
            pairs[institution, name, min(codes)][max(codes)] += 1
        seen[institution, name][primary(codes)].append((day, key))
    for (institution, name), by_code in sorted(seen.items()):
        for code in [c for c in by_code if c[0] == "F"]:  # the same credential pair, printed in part
            if pairs[institution, name, code]:
                by_code[pairs[institution, name, code].most_common(1)[0][0]] += by_code.pop(code)
        own = [c for c in by_code if directory.get(c, name) == name]
        if len(by_code) < 2 or not own:
            continue
        # Never build an identity on a one-off misprint or on a code whose owner is unknown.
        usual = max(len(by_code[c]) for c in own)
        lasting = (published or {}).get((institution, name))
        first = min(own, key=lambda c: (c != lasting, c not in directory, c[0] != "Z",
                                        len(by_code[c]) * 10 < usual, min(by_code[c])[0], c))
        yield institution, name, first, {c: v for c, v in by_code.items() if c != first}, by_code[first]


def _contacts_of(job):
    path, sha, codes = job
    try:
        pages, _ = read_pages(path, sha)
    except (RuntimeError, OSError, ValueError, KeyError):
        return set()
    return contacts("\n".join(re.sub(r"[^\S\n]+", "", text) for text, _ in pages), codes)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory", type=Path)
    parser.add_argument("--years", nargs="+", required=True)
    parser.add_argument("--workers", type=int, default=48)
    opt = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    pymupdf.TOOLS.mupdf_display_errors(False)
    target = ROOT / opt.directory
    rosters = json.loads(gzip.open(target / "rosters.json.gz", "rt", encoding="utf-8").read())
    directory = json.loads((target / "directory.json").read_text())
    with psycopg.connect("", row_factory=dict_row) as conn:
        reports = fetch_reports(conn, opt.years)
        signatures, solo, every = [], {}, {r["sha"]: r["run"] for r in reports}
        for r in reports:
            if r["sha"] in rosters:
                signatures += [(r["institution"], p["name"], p["codes"], r["date"], r["sha"])
                               for p in rosters[r["sha"]]["people"]]
            elif r["name"] and r["cert"]:
                signatures.append((r["institution"], r["name"], r["cert"].split("/"), r["date"], r["sha"]))
                solo[r["sha"]] = r
        conn.execute((ROOT / "db/analyst_print_schema.sql").read_text())
        published = {(r["institution"], r["name"]): r["code"] for r in conn.execute(
            "SELECT institution, name, code FROM ima_reports.analyst_published_codes")}
        groups = [g for g in alias_groups(signatures, directory, published) if g[0]]
        jobs, runs = {}, {}
        for institution, name, first, others, keys in groups:
            for code, found in {first: keys, **others}.items():
                chosen = sorted({k for _, k in found if k in solo})
                chosen = chosen[::max(1, len(chosen) // SAMPLE)][:SAMPLE]
                jobs[institution, name, code] = chosen
                runs[institution, name, code] = [every[k] for _, k in found]
        products = defaultdict(set)
        for row in conn.execute("""SELECT DISTINCT run_id run,target_product product FROM ima_reports.digest_v2_views
                WHERE run_id=ANY(%s) AND target_product IS NOT NULL AND attribution_kind='author'""",
                                (sorted({r for v in runs.values() for r in v}),)):
            products[row["run"]].add(row["product"])
    flat = [(key, (solo[s]["path"], s, {pa.canonical_code(c) for c in solo[s]["cert"].split("/")}))
            for key, shas in jobs.items() for s in shas]
    reach = defaultdict(set)
    with mp.get_context("fork").Pool(opt.workers) as pool:
        for (key, _), found in zip(flat, pool.imap(_contacts_of, [job for _, job in flat], 4)):
            reach[key] |= found
    aliases, separate = [], []
    for institution, name, first, others, keys in groups:
        a = (institution, name, first)
        covered = {p for r in runs[a] for p in products[r]}
        for code, found in others.items():
            b = (institution, name, code)
            same = reach[a] & reach[b]
            topics = covered & {p for r in runs[b] for p in products[r]}
            proof = ("colleague" if directory.get(code, name) != name else
                     "contact" if same else "product" if topics else None)
            row = {"institution": institution, "name": name, "code": code, "canonical": first,
                   "reports": len(found), "canonical_reports": len(keys), "proof": proof,
                   "detail": directory.get(code) if proof == "colleague" else None}
            (aliases if proof else separate).append(row)
    (target / "aliases.json").write_text(json.dumps(aliases, ensure_ascii=False, indent=1))
    print("aliases", len(aliases), Counter(a["proof"] for a in aliases), "kept separate", len(separate))
    for row in aliases + separate:
        print(*(row[k] for k in ("institution", "name", "code", "canonical", "reports", "canonical_reports", "proof", "detail")))


if __name__ == "__main__":
    main()
