"""Resolve the report identity, including dated declarations inside a native PDF."""
import json

from . import luna_digest_v2_labels as labels
from .paths import ROOT, write_json
from .dated_ocr_author_card import PUBLISHER as CARD_PUBLISHER, prove as prove_ocr_card, resolve as resolve_ocr_card
from .byline_credentials import identity_cache_versions
from .interior_report_byline import enrich


def extract_report_identity(pdf_path, sha, *, title=None, db_publishers=None, products=None, filename_date=None,
                            cache_path=labels.AUTHOR_CACHE_PATH, conn=None, persist_file_cache=None,
                            source_available_at=None, source_sha=None):
    original = labels.extract_report_identity(
        pdf_path, sha, title=title, db_publishers=db_publishers, products=products, filename_date=filename_date,
        cache_path=cache_path, conn=conn, persist_file_cache=persist_file_cache,
        source_available_at=source_available_at, source_sha=source_sha)
    try:
        revised = enrich(original, pdf_path, source_sha or sha, products, title)
        evidence = revised.get("byline_evidence") or {}
        if (revised.get("institution") == CARD_PUBLISHER and revised.get("analyst_name")
                and revised.get("analyst_cert") and evidence.get("parse_key")):
            card = prove_ocr_card(pdf_path, source_sha or sha, title, revised["analyst_name"],
                                  revised["analyst_cert"], evidence["parse_key"])
            if card and evidence.get("report_card") != card:
                revised = {**revised, "byline_evidence": {**evidence, "report_card": card}}
        elif (revised.get("institution") == CARD_PUBLISHER and revised.get("author_display") == CARD_PUBLISHER
              and not revised.get("analyst_name") and not revised.get("analyst_cert")
              and revised.get("byline_status") in (None, "unresolved")
              and evidence.get("status") in (None, "unresolved") and not evidence.get("signatures")):
            recovered = resolve_ocr_card(pdf_path, source_sha or sha, title)
            if recovered:
                name, cert, proof = recovered
                revised = {**revised, "analyst_name": name, "analyst_cert": cert,
                           "author_display": CARD_PUBLISHER + " · " + name, "byline_status": "resolved",
                           "identity_version": identity_cache_versions(products)[1], "byline_evidence": proof}
    except (OSError, ValueError, RuntimeError, TypeError, KeyError, IndexError):
        return original
    if revised is original or not sha:
        return revised
    if cache_path != labels.AUTHOR_CACHE_PATH:
        if persist_file_cache is not False:
            with labels._AUTHOR_CACHE_LOCK:
                try:
                    entries = json.loads(cache_path.read_text())
                except (OSError, ValueError):
                    entries = {}
                entries[sha] = revised
                write_json(cache_path, entries, temp_dir=ROOT / "tmp")
    else:
        with labels._AUTHOR_CACHE_LOCK:
            cache = labels._ensure_author_cache_locked(cache_path)
            cache[sha] = revised
            labels._index_cert_entry(revised["institution"], revised["analyst_cert"])
            if persist_file_cache and conn is None:
                write_json(cache_path, cache, temp_dir=ROOT / "tmp")
        if conn is not None:
            pub_date, source = labels.resolve_publish_date(
                revised.get("doc_report_date"), revised.get("pdf_created_at"), filename_date)
            labels.upsert_report_identity_db(conn, sha, revised, publish_date=pub_date, publish_date_source=source,
                                             source_available_at=source_available_at)
    return revised
