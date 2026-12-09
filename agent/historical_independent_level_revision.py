"""Construct and replay immutable revisions for independently proved levels."""

from collections import defaultdict

import pymupdf

from .historical_independent_level_fields import VERSION as LEVEL_RULE, native_level_page, prove_level_fields
from .history_claim_projection import _archived_route, _fingerprint, adapt_route
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-independent-level-fields"
_PRIOR_PROJECTIONS = {"revision_projection", "history_claim_projection", "page_field_projection",
                      "report_edition_projection", "view_recovery_projection", "non_price_projection"}


def project_independent_levels(path, parent_run, products, item_ids):
    """Build a pending-review child with no changes to already admitted rows."""
    path = local_path(path)
    parent = read_json(path)
    selected = set(item_ids)
    if not selected or len(selected) != len(item_ids) or compute_run_id(parent) != parent_run:
        raise ValueError("Independent level projection requires the pinned parent and distinct item IDs")
    pdf = local_path(parent["pdf_path"])
    digest = sha256(pdf)
    if digest != parent["pdf_sha256"]:
        raise ValueError("Independent level original PDF checksum differs")
    archived = _archived_route(path, parent)
    if not archived:
        raise ValueError("Independent level archived route missing")
    route_path, route, route_sha = archived
    _, edition = adapt_route(route, pdf, parent)
    by_page = defaultdict(list)
    for row in parent["facts"]:
        if row["item_id"] in selected:
            by_page[row["page_number"]].append(row)
    if sum(map(len, by_page.values())) != len(selected) or set(by_page)-set(edition["active_pages"]):
        raise ValueError("Independent level selection differs from the archived edition")
    products = sorted(set(products or ()))
    changes = {}
    with PYMUPDF_LOCK, pymupdf.open(pdf) as doc:
        if len(doc) != parent["page_count"]:
            raise ValueError("Independent level original physical page count differs")
        pages = {n:native_level_page(doc,n,products) for n in {1,*by_page}}
        for number, group in sorted(by_page.items()):
            for row in group:
                reason, candidate = prove_level_fields(row,pages[number],pages,doc[number-1],siblings=parent["facts"])
                if candidate is None:
                    raise ValueError(f"Independent source level no longer validates: {row['item_id']} {reason}")
                changes[row["item_id"]] = candidate
    meta = {
        "rule_version":VERSION,"level_rule_version":LEVEL_RULE,
        "parent_run":parent_run,"parent_bundle":relative(path),"parent_sha256":sha256(path),
        "pdf_sha256":digest,"route_path":relative(route_path),"route_sha256":route_sha,
        "edition_scope":edition,"products":products,"fact_ids":sorted(changes),"item_ids":[],
    }
    needs_repair = [row for row in parent.get("repair_needed", ()) if row["item_id"] not in changes]
    return {
        **{key:value for key,value in parent.items() if key not in _PRIOR_PROJECTIONS},
        "version":f"{parent['version']}+{VERSION}.{_fingerprint(meta)[:16]}","revision_projection":meta,
        "facts":[changes.get(row["item_id"],row) for row in parent["facts"]],
        "repair_needed":needs_repair,"counts":{**parent["counts"],"repair_needed":len(needs_repair)},
        "usage":{**{key:0 for key,value in parent.get("usage",{}).items() if type(value) is int},
                 "source_extraction_usage":parent.get("usage",{})},
    }


def replay_independent_levels(bundle):
    meta = bundle["revision_projection"]
    expected = project_independent_levels(meta["parent_bundle"],meta["parent_run"],meta["products"],meta["fact_ids"])
    if expected != bundle:
        raise ValueError("Independent level successor differs from immutable replay")
    return expected
