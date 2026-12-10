"""Resolve the report identity, including dated declarations inside a native PDF."""
import json

from . import luna_digest_v2_labels as labels
from .paths import ROOT, write_json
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
    except (OSError, ValueError, RuntimeError):
        return original
    if revised is original or not sha:
        return revised
    if cache_path != labels.AUTHOR_CACHE_PATH:
        if persist_file_cache is not False:
            with labels._AUTHOR_CACHE_LOCK:
                entries = json.loads(cache_path.read_text()) if cache_path.is_file() else {}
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
