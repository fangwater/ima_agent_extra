"""Preview bylines from SHA-verified PDFs, then apply an immutable preview with compare-and-swap."""

import argparse
import hashlib
import json
import os
import re
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from datetime import date
from pathlib import Path

import psycopg
import pymupdf
from psycopg.rows import tuple_row
from psycopg.types.json import Jsonb

from .dated_ocr_author_card import PUBLISHER as CARD_PUBLISHER, prove as prove_ocr_card, resolve as resolve_ocr_card
from .byline_credentials import assess, cache_suffix, checked_certificate, current_index, identity_cache_versions
from .luna_digest_v2_labels import _clean_person_name, preserve_unresolved_byline
from .interior_report_byline import VERSION as INTERIOR_VERSION, enrich as interior_identity
from .legacy_byline_roles import (
    legacy_role_clearable, non_author_source_role, possible_author_evidence,
)
from .ocr_byline import OCR_VERSION, resolve_cached_ocr
from .ocr_single_credential_byline import VERSION as SCANNED_SINGLE_S_VERSION
from .paths import ROOT, local_path, sha256
from .printed_author_appendix import prove as prove_author_appendix
from .report_byline import BYLINE_VERSION, has_middle_signature, resolve_byline


_PRINTED_DUAL_RULES = {
    "author_joined_dual", "department_dual_credentials", "commitment_dual_credentials",
}


def printed_dual_improvement(result):
    """Keep historical changes within the corrected, source-proven layouts."""
    if result["status"] != "ready" or result["old"] == result["new"]:
        return False
    old_name, old_cert, _ = result["old"]
    name, cert, _ = result["new"]
    check = result.get("credential_check") or {}
    printed_cert = check.get("printed_cert")
    if not name or not printed_cert:
        return False
    # Other legacy personal identities and qualifications require separate
    # review. An old name clipped into its credential label can be repaired.
    if old_name and old_name != name and (
        old_name not in {name + "从", name + "咨"}
        or set((old_cert or "").split("/")) - set(printed_cert.split("/"))
    ):
        return False
    if old_name == name and old_cert and not set(old_cert.split("/")) <= set((cert or "").split("/")):
        return False
    if old_name == name and set((old_cert or "").split("/")) == set((cert or "").split("/")):
        return False
    return any(signature.get("rule") in _PRINTED_DUAL_RULES
               and signature.get("name") == name
               and set(signature["codes"]) == set(printed_cert.split("/"))
               for signature in result.get("signatures", []))


def inspect(row, *, version=BYLINE_VERSION):
    sha, path, products, inst, name, cert, display, old_version, views, *extra = row
    title = extra[0] if extra else ""
    check_legacy_role = bool(extra[1]) if len(extra) > 1 else False
    index = current_index()
    native_version, ocr_version, _ = identity_cache_versions(products, index, native_version=version)
    result = {
        "sha": sha,
        "version": version,
        "old_version": old_version,
        "source_version": native_version,
        "views": views,
        "institution": inst,
        "old": [name, cert, display],
        **({"run_id": extra[2]} if len(extra) > 2 and extra[2] else {}),
    }
    try:
        raw = local_path(path).read_bytes()
        if hashlib.sha256(raw).hexdigest() != sha:
            return dict(result, status="sha_mismatch")
        with pymupdf.open(stream=raw, filetype="pdf") as doc:
            n_pages = len(doc)
            numbers = list(dict.fromkeys([0, min(1, n_pages - 1), n_pages - 1]))
            if n_pages >= 4 and has_middle_signature(doc[n_pages - 2].get_text("text")):
                numbers = list(dict.fromkeys([0, 1, n_pages - 2, n_pages - 1]))
            pages = [doc[i].get_text("text") for i in numbers]
            all_page_texts = [doc[i].get_text("text") for i in range(n_pages)] if check_legacy_role else []
        if not any(p.strip() for p in pages):
            recovered = resolve_cached_ocr(sha, n_pages, _clean_person_name)
            if not recovered and inst == CARD_PUBLISHER and not name and not cert:
                recovered = resolve_ocr_card(path, sha, title)
            if recovered:
                person, qualification, proof = recovered
                qualification = checked_certificate(person, qualification, proof, index)
                author = f"{inst} · {person}" if inst else person
                card = (prove_ocr_card(path, sha, title, person, qualification, proof.get("parse_key"))
                        if inst == CARD_PUBLISHER and not name and not cert else None)
                return dict(
                    result,
                    status="ready",
                    source_version=ocr_version,
                    byline_status="resolved",
                    new=[person, qualification, author],
                    ocr_evidence=proof,
                    **({"card_proof": card, "pdf_path": path, "title": title} if card else {}),
                )
            return dict(result, status="no_text")
        evidence = []
        decision = {}
        person, qualification, team = resolve_byline(
            pages, products, _clean_person_name, evidence=evidence, decision=decision, version=version
        )
        result["signatures"] = [
            {
                "page": numbers[item["source_index"]] + 1,
                **{key: value for key, value in item.items() if key != "source_index"},
            }
            for item in evidence
        ]
        result["byline_status"] = decision["status"]
        qualification = checked_certificate(person, qualification, result, index)
        if check_legacy_role:
            role_proof = non_author_source_role(name, title, pages, [i + 1 for i in numbers])
            if role_proof:
                result["legacy_source_role"] = role_proof
                result["legacy_role_clearable"] = legacy_role_clearable(name, role_proof, all_page_texts)
                if author_risk := possible_author_evidence(all_page_texts):
                    result["possible_author_evidence"] = author_risk
                if result["legacy_role_clearable"] and cert:
                    result["unlinked_legacy_credential"] = cert
        if preserve_unresolved_byline(
            {"analyst_name": name},
            {"identity_version": version, "byline_status": decision["status"]},
        ) and not result.get("legacy_role_clearable"):
            return dict(result, status="unconfirmed_legacy")
        signature = person or team
        author = (
            f"{inst} · {signature}"
            if inst and signature
            else inst or signature or "未知机构"
        )
        result["new"] = [person, qualification, author]
        result["pages"] = [i + 1 for i in numbers]
        if version == BYLINE_VERSION and not name and not cert and not person and not qualification:
            base = {"institution": inst, "analyst_name": person, "analyst_cert": qualification, "author_display": author,
                    "byline_evidence": {"status": decision.get("status"), "signatures": result["signatures"]}}
            revised = interior_identity(base, path, sha, products, title)
            if revised is not base:
                proof = revised["byline_evidence"]
                result.update(new=[revised[k] for k in ("analyst_name","analyst_cert","author_display")],
                              source_version=revised["identity_version"], byline_status=proof["status"],
                              signatures=proof["signatures"], pages=proof["pages"], credential_check=proof["credential_check"],
                              source_proof=proof, pdf_path=path, products=products, title=title)
        return dict(result, status="ready")
    except (OSError, ValueError, RuntimeError, IndexError) as exc:
        return dict(result, status=type(exc).__name__)


def bind_appendix(result, path):
    """Anchor a signed appendix to the same report before admitting a historical backfill."""
    if result.get("status") != "ready" or result.get("old", [])[:2] != [None, None]:
        return None
    name, cert, _ = result["new"]
    if not name or not cert or result["institution"] != "宝城期货":
        return None
    path = local_path(path)
    if sha256(path) != result["sha"]:
        raise ValueError("Appendix source PDF changed")
    with pymupdf.open(path) as doc:
        return prove_author_appendix(doc, name, cert)


def _explicit_dual_credentials(result):
    if result["status"] != "ready":
        return False
    name, cert, _ = result["new"]
    check = result.get("credential_check") or result.get("ocr_evidence", {}).get("credential_check") or {}
    cert = check.get("printed_cert", cert)
    old_name, old_cert, _ = result["old"]
    if not name or not cert:
        return False
    codes = set(cert.split("/"))
    if len(codes) != 2 or (old_cert and not set(old_cert.split("/")) <= codes):
        return False
    if old_name and name != old_name and not (
        result["old_version"] is None and old_cert == cert and check.get("status") == "corroborated"
    ):
        return False
    for signature in result.get("signatures", []):
        if (signature.get("rule") == "explicit_dual_credentials" and
                signature["name"] == name and set(signature["codes"]) == codes):
            return True
    return any(page.get("rule") == "explicit_dual_credentials" and set(page["codes"]) == codes
               for page in result.get("ocr_evidence", {}).get("pages", []))


def preview(path, workers, sample, updated_since=None, year=None, explicit_dual_credentials_only=False,
            credential_boundary_only=False, team_signature_only=False, phone_dual_only=False,
            joined_labeled_only=False, legacy_role_only=False, institute_consultant_only=False,
            cover_dual_only=False, middle_signature_only=False, institution=None,
            printed_dual_only=False, research_cover_only=False, author_appendix_only=False, dated_ocr_card_only=False):
    query = """
        SELECT r.pdf_sha256,r.pdf_path,r.products,i.institution,i.analyst_name,i.analyst_cert,
               i.author_display,i.identity_version,r.views_total,r.title,r.run_id
        FROM ima_reports.digest_v2_latest_runs r
        JOIN ima_reports.digest_v2_report_identities i USING(pdf_sha256)
        WHERE (i.identity_version IS NULL OR i.identity_version NOT IN (%s || '/' || array_to_json(ARRAY(
                SELECT DISTINCT p COLLATE "C" FROM unnest(r.products) p ORDER BY 1))::text || %s,%s,%s))
    """
    index = current_index()
    suffix = cache_suffix(index)
    params = [BYLINE_VERSION, suffix, OCR_VERSION + suffix, SCANNED_SINGLE_S_VERSION + suffix]
    if year is not None:
        query += " AND r.report_date >= %s AND r.report_date < %s"
        params.extend((date(year, 1, 1), date(year + 1, 1, 1)))
    if sample:
        query += " AND left(r.pdf_sha256,2) = '00'"
    if explicit_dual_credentials_only:
        query += """ AND (i.identity_version IS NULL OR nullif(i.analyst_name,'') IS NULL
            OR coalesce(i.analyst_cert,'') NOT LIKE '%%/%%'
            OR string_to_array(i.analyst_cert,'/') && %s::text[])"""
        disputed_codes = {code for code, names in index["codes"].items() if len(names) > 1}
        for pair in index["combinations"].values():
            result = assess(pair["name"], pair["f"] + "/" + pair["z"], index)
            disputed_codes.update(conflict["code"] for conflict in result["conflicts"])
        params.append(sorted(disputed_codes))
    if credential_boundary_only:
        query += """ AND i.analyst_name IS NOT NULL AND i.analyst_cert IS NULL
            AND i.byline_evidence->>'status'='resolved'
            AND EXISTS (
                SELECT 1 FROM jsonb_array_elements(coalesce(i.byline_evidence->'signatures','[]'::jsonb)) sig,
                    jsonb_array_elements_text(coalesce(sig->'codes','[]'::jsonb)) code
                WHERE sig->>'name'=i.analyst_name
                GROUP BY sig->>'name'
                HAVING count(DISTINCT code) > count(DISTINCT left(code,1))
            )"""
    if team_signature_only:
        query += " AND i.analyst_name IS NULL AND i.byline_evidence->>'status'='unresolved'"
    if phone_dual_only:
        query += " AND i.analyst_name IS NULL AND i.byline_evidence->>'status'='unresolved'"
    if joined_labeled_only:
        query += " AND i.analyst_name IS NOT NULL AND i.byline_evidence IS NULL"
    if legacy_role_only:
        query += " AND i.analyst_name IS NOT NULL AND i.byline_evidence IS NULL"
    if institute_consultant_only:
        query += " AND i.analyst_name IS NOT NULL AND i.byline_evidence IS NULL"
    if cover_dual_only:
        query += " AND i.analyst_name IS NOT NULL AND i.byline_evidence IS NULL"
    if middle_signature_only:
        query += " AND i.analyst_name IS NOT NULL AND i.byline_evidence IS NULL"
    if printed_dual_only:
        query += """ AND (nullif(i.analyst_name,'') IS NULL OR nullif(i.analyst_cert,'') IS NULL
                           OR right(i.analyst_name,1) IN ('从','咨')
                           OR i.analyst_cert NOT LIKE '%%/%%')"""
    if dated_ocr_card_only:
        query += " AND i.institution=%s AND i.analyst_name IS NULL AND i.analyst_cert IS NULL"
        params.append(CARD_PUBLISHER)
    if author_appendix_only:
        query += " AND i.institution='宝城期货' AND i.analyst_name IS NULL AND i.analyst_cert IS NULL"
    if research_cover_only:
        query += """ AND (nullif(i.analyst_name,'') IS NULL OR nullif(i.analyst_cert,'') IS NULL)"""
    if institution:
        query += " AND i.institution=%s"
        params.append(institution)
    if updated_since:
        query += " AND i.updated_at >= %s::timestamptz"
        params.append(updated_since)
    with psycopg.connect("") as conn:
        rows = [(*row[:-1], legacy_role_only, row[-1])
                for row in conn.execute(query + " ORDER BY r.pdf_sha256", params).fetchall()]
    counts = Counter()
    partial = path.with_name(path.name + ".partial")
    if path.exists():
        raise FileExistsError(path)
    with (
        partial.open("x", encoding="utf-8") as out,
        ProcessPoolExecutor(max_workers=workers) as pool,
    ):
        for row, result in zip(rows, pool.map(inspect, rows, chunksize=8)):
            if dated_ocr_card_only and result["status"] == "ready" and not result.get("card_proof"):
                result["status"] = "outside_dated_ocr_author_card_scope"
            if author_appendix_only:
                proof = bind_appendix(result, row[1])
                if proof:
                    result.update(appendix_proof=proof, pdf_path=row[1])
                elif result.get("status") == "ready":
                    result["status"] = "outside_author_appendix_scope"
            if research_cover_only and result["status"] == "ready":
                old_name, old_cert, _ = result["old"]
                name, cert, _ = result["new"]
                proved = any(s.get("rule") in {"bilingual_research_cover", "quant_research_cover"}
                             and s.get("name") == name and set((cert or "").split("/")) <= set(s["codes"])
                             for s in result.get("signatures", []))
                if not cert or not proved or old_cert or (old_name and old_name != name):
                    result["status"] = "outside_research_cover_scope"
            if printed_dual_only and result["status"] == "ready" and not printed_dual_improvement(result):
                result["status"] = "outside_printed_dual_scope"
            if explicit_dual_credentials_only and result["status"] == "ready" and not _explicit_dual_credentials(result):
                result["status"] = "outside_dual_credential_scope"
            if credential_boundary_only and result["status"] == "ready":
                old_name = result["old"][0]
                new_name, new_cert, _ = result["new"]
                if new_name != old_name or not new_cert:
                    result["status"] = "outside_credential_boundary_scope"
            if team_signature_only and result["status"] == "ready":
                if result.get("byline_status") != "team" or result["new"][2] == result["old"][2]:
                    result["status"] = "outside_team_signature_scope"
            if phone_dual_only and result["status"] == "ready":
                if not any(s.get("rule") == "phone_dual_credentials" and s.get("name") == result["new"][0]
                           for s in result.get("signatures", [])):
                    result["status"] = "outside_phone_dual_scope"
            if joined_labeled_only and result["status"] == "ready":
                if (result["new"][0] == result["old"][0] or
                        not any(s.get("rule") == "joined_labeled_credential" and s.get("name") == result["new"][0]
                                for s in result.get("signatures", []))):
                    result["status"] = "outside_joined_labeled_scope"
            if legacy_role_only and result["status"] == "ready":
                if (not result.get("legacy_role_clearable") or result["new"][0] == result["old"][0]):
                    result["status"] = "outside_legacy_role_scope"
            if institute_consultant_only and result["status"] == "ready":
                if (result["new"][0] == result["old"][0] or
                        not any(s.get("rule") == "institute_consultant" and s.get("name") == result["new"][0]
                                for s in result.get("signatures", []))):
                    result["status"] = "outside_institute_consultant_scope"
            if cover_dual_only and result["status"] == "ready":
                if (result["new"][0] == result["old"][0] or
                        not any(s.get("rule") in {"center_dual_credentials", "joined_name_dual_credentials"}
                                and s.get("name") == result["new"][0] for s in result.get("signatures", []))):
                    result["status"] = "outside_cover_dual_scope"
            if middle_signature_only and result["status"] == "ready":
                if (result["new"][0] == result["old"][0] or
                        not any(s.get("name") == result["new"][0] and
                                s.get("signature_text", "").startswith("姓名：") and
                                s.get("page") not in result.get("pages", [])[:2] and
                                s.get("page") != result.get("pages", [])[-1]
                                for s in result.get("signatures", []))):
                    result["status"] = "outside_middle_signature_scope"
            counts[result["status"]] += 1
            out.write(json.dumps(result, ensure_ascii=False) + "\n")
        out.flush()
        os.fsync(out.fileno())
    partial.rename(path)
    print(len(rows), dict(counts), flush=True)


def refresh_displays(conn):
    # The per-day caches denormalize bylines into both the event and report arrays.
    # Only edit the two identity keys, preserving all quotes, scores and timestamps.
    conn.execute(
        """CREATE TEMP TABLE display_patch ON COMMIT DROP AS
        SELECT p.sha,p.n,p.d FROM patch p JOIN ima_reports.digest_v2_report_identities i
        ON i.pdf_sha256=p.sha WHERE (i.analyst_name,i.author_display,i.identity_version)
        IS NOT DISTINCT FROM (p.n,p.d,p.new_v) AND (p.n,p.d) IS DISTINCT FROM (p.old_n,p.old_d)""",
    )
    conn.execute("CREATE UNIQUE INDEX ON display_patch(sha)")
    conn.execute("ANALYZE display_patch")
    with conn.cursor(row_factory=tuple_row) as cursor:
        if not cursor.execute("SELECT EXISTS(SELECT 1 FROM display_patch)").fetchone()[0]:
            return
    conn.execute("""CREATE FUNCTION pg_temp.patch_displays(items jsonb) RETURNS jsonb
        LANGUAGE sql STABLE AS $$
        SELECT coalesce(jsonb_agg(CASE WHEN p.sha IS NULL THEN a.item ELSE
            a.item || jsonb_build_object('analyst_name',p.n,'author_display',p.d)
        END ORDER BY a.pos),'[]'::jsonb)
        FROM jsonb_array_elements(items) WITH ORDINALITY a(item,pos)
        LEFT JOIN display_patch p ON p.sha=a.item->>'pdf_sha256' $$""")
    conn.execute("""CREATE TEMP TABLE changed_days ON COMMIT DROP AS
        SELECT DISTINCT e.product,e.report_date,e.status_scope
        FROM ima_reports.digest_v2_product_day_events e, unnest(e.report_shas) r(sha)
        JOIN display_patch p ON p.sha=r.sha""")
    conn.execute("""UPDATE ima_reports.digest_v2_product_day_events e SET
        report_events=pg_temp.patch_displays(e.report_events),
        reports=pg_temp.patch_displays(e.reports), updated_at=now()
        FROM changed_days k WHERE (e.product,e.report_date,e.status_scope)=(k.product,k.report_date,k.status_scope)""")
    conn.execute("""UPDATE ima_reports.digest_v2_product_day_summary s SET
        quant_summary=jsonb_set(s.quant_summary,'{authors}',(
            SELECT coalesce(jsonb_agg(name ORDER BY name COLLATE "C"),'[]'::jsonb)
            FROM (SELECT DISTINCT item->>'author_display' AS name FROM jsonb_array_elements(e.reports) item
                  WHERE nullif(item->>'author_display','') IS NOT NULL) authors)),
        updated_at=now() FROM changed_days k JOIN ima_reports.digest_v2_product_day_events e
        USING(product,report_date,status_scope) WHERE (s.product,s.report_date,s.status_scope)=(k.product,k.report_date,k.status_scope)""")


def _unreadable_signature_cleanup(row):
    old_name, old_cert, old_display = row["old"]
    institution = row["institution"]
    signatures = row.get("signatures", [])
    return bool(
        institution and old_name and re.fullmatch(r"第{2,4}", old_name)
        and old_cert is None and old_display == f"{institution} · {old_name}"
        and row["new"] == [None, None, institution]
        and row.get("byline_status") == "unreadable_signature"
        and signatures and all(
            s.get("rule") == "unreadable_signature" and not s.get("name")
            and re.fullmatch(r"[0-9a-f]{64}", s.get("crop_sha256") or "")
            and len(s.get("bbox_points") or []) == 4
            for s in signatures
        )
    )


def apply(path, *, unreadable_signatures_only=False, require_all=False):
    index = current_index()
    suffix = cache_suffix(index)
    with psycopg.connect("") as conn, path.open(encoding="utf-8") as source:
        conn.execute("""CREATE TEMP TABLE patch(
            sha text PRIMARY KEY, inst text, old_n text, old_c text, old_d text, old_v text,
            n text, c text, d text, new_v text, proof jsonb, expected_run text) ON COMMIT DROP""")
        with conn.cursor().copy("COPY patch FROM STDIN") as sink:
            for line in source:
                r = json.loads(line)
                if r["version"] != BYLINE_VERSION:
                    raise ValueError("Preview version differs from current parser")
                if r["status"] == "ready":
                    if unreadable_signatures_only and not _unreadable_signature_cleanup(r):
                        raise ValueError("Unreadable-signature preview lacks source proof or changes a valid attribution")
                    if not unreadable_signatures_only and r.get("byline_status") == "unreadable_signature":
                        raise ValueError("Apply unreadable signatures using their dedicated CAS scope")
                    if not r["source_version"].endswith(suffix):
                        raise ValueError("Credential reference has changed; regenerate the preview")
                    ocr_proof = r.get("ocr_evidence")
                    if card := r.get("card_proof"):
                        if (r["institution"] != CARD_PUBLISHER or not ocr_proof
                                or prove_ocr_card(r["pdf_path"], r["sha"], r["title"], *r["new"][:2],
                                                  ocr_proof["parse_key"]) != card):
                            raise ValueError("Dated OCR author card does not match its original PDF")
                        ocr_proof = {**ocr_proof, "report_card": card}
                    appendix = None
                    if frozen := r.get("appendix_proof"):
                        appendix = bind_appendix(r, r["pdf_path"])
                        # The v1 receipt bound the first cover line. V2 independently requotes
                        # the entire cover referral and preserves the original visible crop.
                        if not appendix or any(appendix[k] != v for k, v in frozen.items()
                                               if k not in {"cover", "rule_version"}):
                            raise ValueError("Printed appendix no longer supports the frozen author")
                        if frozen.get("rule_version") == "referred-author-appendix-v1":
                            if frozen["cover"] != appendix["cover"][:len(frozen["cover"])]:
                                raise ValueError("Printed appendix cover changed")
                        elif frozen != appendix:
                            raise ValueError("Printed appendix cover changed")
                    interior = None
                    if r["source_version"].startswith(INTERIOR_VERSION + "/"):
                        base = dict(zip(("analyst_name","analyst_cert","author_display"), r["old"]))
                        base["institution"] = r["institution"]
                        revised = interior_identity(base, r["pdf_path"], r["sha"], r["products"], r["title"])
                        interior = revised.get("byline_evidence")
                        if (not interior or interior != r.get("source_proof") or revised["identity_version"] != r["source_version"]
                                or [revised[k] for k in ("analyst_name","analyst_cert","author_display")] != r["new"]):
                            raise ValueError("Interior declaration preview no longer matches its native PDF")
                    sink.write_row(
                        (
                            r["sha"],
                            r["institution"],
                            *r["old"],
                            r["old_version"],
                            *r["new"],
                            r.get("source_version", BYLINE_VERSION),
                            Jsonb(
                                interior or ocr_proof
                                or {
                                    "pages": r.get("pages"),
                                    "status": r.get("byline_status"),
                                    "signatures": r.get("signatures", []),
                                    **({"appendix_proof": appendix} if appendix else {}),
                                    **({"legacy_source_role": r["legacy_source_role"]} if "legacy_source_role" in r else {}),
                                    **({"unlinked_legacy_credential": r["unlinked_legacy_credential"]} if "unlinked_legacy_credential" in r else {}),
                                    **({"credential_check": r["credential_check"]} if "credential_check" in r else {}),
                                }
                            ),
                            r.get("run_id"),
                        )
                    )
        conn.execute("ANALYZE patch")
        conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('ima_reports.digest_v2.scale_rebuild'))"
        )
        # Older previews identify only the immutable PDF. New previews also pin the
        # current run so a replacement during screening cannot change the affected views.
        changed_heads = conn.execute("""
            DELETE FROM patch p WHERE p.expected_run IS NOT NULL AND NOT EXISTS (
                SELECT 1 FROM ima_reports.digest_v2_latest_runs l
                WHERE l.pdf_sha256=p.sha AND l.run_id=p.expected_run)
        """).rowcount
        if require_all and changed_heads:
            raise ValueError(f"{changed_heads} report heads differ from the frozen preview")
        count = conn.execute(
            """
            UPDATE ima_reports.digest_v2_report_identities i
            SET analyst_name=p.n, analyst_cert=p.c, author_display=p.d, identity_version=p.new_v, byline_evidence=p.proof, updated_at=now()
            FROM patch p JOIN ima_reports.digest_v2_latest_runs r ON r.pdf_sha256=p.sha
            WHERE (p.new_v = %s OR p.new_v = (CASE WHEN p.proof->>'rule_version' = %s
                    THEN %s || '/' || %s ELSE %s END) || '/' || array_to_json(ARRAY(
                SELECT DISTINCT prod COLLATE "C" FROM unnest(r.products) prod ORDER BY 1))::text || %s)
                AND p.sha=i.pdf_sha256 AND
                (i.institution,i.analyst_name,i.analyst_cert,i.author_display,i.identity_version)
                IS NOT DISTINCT FROM (p.inst,p.old_n,p.old_c,p.old_d,p.old_v)
                AND i.identity_version IS DISTINCT FROM p.new_v
                AND (NOT %s OR (
                    i.analyst_name ~ '^第{2,4}$'
                    AND i.analyst_cert IS NULL AND p.n IS NULL AND p.c IS NULL AND p.d = i.institution
                    AND i.byline_evidence->>'status' = 'resolved'
                    AND jsonb_typeof(i.byline_evidence->'signatures') = 'array'
                    AND EXISTS (
                        SELECT 1 FROM jsonb_array_elements(
                            CASE WHEN jsonb_typeof(i.byline_evidence->'signatures') = 'array'
                                 THEN i.byline_evidence->'signatures' ELSE '[]'::jsonb END
                        ) s
                        WHERE s->>'name' = i.analyst_name
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM jsonb_array_elements(
                            CASE WHEN jsonb_typeof(i.byline_evidence->'signatures') = 'array'
                                 THEN i.byline_evidence->'signatures' ELSE '[]'::jsonb END
                        ) s
                        WHERE nullif(s->>'name','') IS DISTINCT FROM i.analyst_name
                    )
                ))
        """,
            (OCR_VERSION + suffix, INTERIOR_VERSION, INTERIOR_VERSION, BYLINE_VERSION, BYLINE_VERSION, suffix, unreadable_signatures_only),
        ).rowcount
        if count:
            refresh_displays(conn)
        stale = conn.execute(
            """SELECT count(*) FROM patch p LEFT JOIN ima_reports.digest_v2_report_identities i
            ON i.pdf_sha256=p.sha WHERE (i.identity_version,i.institution,i.analyst_name,i.analyst_cert,i.author_display)
            IS DISTINCT FROM (p.new_v,p.inst,p.n,p.c,p.d)""",
        ).fetchone()[0]
        stale += changed_heads
        if require_all and stale:
            raise ValueError(f"{stale} byline identities differ from the frozen preview")
    print(f"applied={count} concurrent_differences={stale}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--preview", type=Path)
    mode.add_argument("--apply", type=Path)
    mode.add_argument("--apply-unreadable-signatures", type=Path)
    parser.add_argument("--workers", type=int, default=16)
    parser.add_argument("--require-all", action="store_true", help="Roll back an apply with concurrent differences")
    parser.add_argument("--year", type=int, help="Limit the preview by report date")
    parser.add_argument(
        "--explicit-dual-credentials-only", action="store_true",
        help="Preview incomplete or unversioned identities with both labeled credentials in one signature",
    )
    parser.add_argument(
        "--credential-boundary-only", action="store_true",
        help="Preview resolved names with duplicate credential prefixes; publish only source-bound cert recovery",
    )
    parser.add_argument(
        "--team-signature-only", action="store_true",
        help="Preview unresolved identities; publish only newly recognized PDF team signatures",
    )
    parser.add_argument(
        "--phone-dual-only", action="store_true",
        help="Preview unresolved identities; publish only printed phone plus dual-credential signatures",
    )
    parser.add_argument(
        "--joined-labeled-only", action="store_true",
        help="Preview unproven legacy names; publish only names with joined role and credential labels",
    )
    parser.add_argument(
        "--legacy-role-only", action="store_true",
        help="Preview unproven legacy names; clear only source-proven non-author headings",
    )
    parser.add_argument(
        "--institute-consultant-only", action="store_true",
        help="Preview unproven legacy names; publish only research-institute person plus adjacent consultant certificate",
    )
    parser.add_argument(
        "--cover-dual-only", action="store_true",
        help="Preview unproven legacy names; publish only source-bound research-center or joined-name dual signatures",
    )
    parser.add_argument(
        "--middle-signature-only", action="store_true",
        help="Preview unproven legacy names; publish only source-bound penultimate personal signatures",
    )
    parser.add_argument("--dated-ocr-card-only", action="store_true",
                        help="Require a matching printed title, date and signed dual-credential card in cached OCR")
    parser.add_argument("--author-appendix-only", action="store_true",
                        help="Require a printed cover referral, unique appendix signer and author declaration")
    parser.add_argument("--institution", help="Limit preview to an institution for source auditing")
    parser.add_argument(
        "--research-cover-only", action="store_true",
        help="Preview new names or missing credentials proved by a research cover signature",
    )
    parser.add_argument(
        "--printed-dual-only", action="store_true",
        help="Preview only newly proven department, joined-author or author-commitment F/Z signatures",
    )
    parser.add_argument(
        "--sample", action="store_true", help="preview a deterministic 1/256 sample"
    )
    parser.add_argument(
        "--updated-since",
        help="Limit preview to identities updated since this timestamp",
    )
    args = parser.parse_args()
    os.environ.setdefault("PGSERVICEFILE", str(ROOT / "postgresql/pg_service.conf"))
    os.environ.setdefault("PGSERVICE", "ima_reports")
    path = local_path(
        args.preview or args.apply or args.apply_unreadable_signatures,
        must_exist=bool(args.apply or args.apply_unreadable_signatures),
    )
    if args.preview:
        if args.require_all:
            parser.error("--require-all applies to an update")
        if sum((args.explicit_dual_credentials_only, args.credential_boundary_only,
                args.team_signature_only, args.phone_dual_only, args.joined_labeled_only,
                args.legacy_role_only, args.institute_consultant_only, args.cover_dual_only,
                args.middle_signature_only, args.printed_dual_only, args.research_cover_only, args.author_appendix_only, args.dated_ocr_card_only)) > 1:
            parser.error("Choose one byline repair scope")
        preview(path, args.workers, args.sample, args.updated_since, args.year,
                args.explicit_dual_credentials_only, args.credential_boundary_only,
                args.team_signature_only, args.phone_dual_only, args.joined_labeled_only,
                args.legacy_role_only, args.institute_consultant_only,
                args.cover_dual_only, args.middle_signature_only, args.institution,
                args.printed_dual_only, args.research_cover_only, args.author_appendix_only, args.dated_ocr_card_only)
    else:
        if (args.explicit_dual_credentials_only or args.credential_boundary_only or
                args.team_signature_only or args.phone_dual_only or args.joined_labeled_only or
                args.legacy_role_only or args.institute_consultant_only or
                args.cover_dual_only or args.middle_signature_only or args.institution or args.printed_dual_only or
                args.research_cover_only or args.author_appendix_only or args.dated_ocr_card_only):
            parser.error("Scope options apply to --preview")
        apply(path, unreadable_signatures_only=bool(args.apply_unreadable_signatures), require_all=args.require_all)


if __name__ == "__main__":
    main()
