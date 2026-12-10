"""Repeat source-bound lithium supply ceilings from archival first responses."""

import pymupdf

from .historical_named_supply_price_support import extraction_receipt
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .luna_digest_v2_store import compute_run_id
from .printed_lithium_supply_ceiling import correct, prove
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-printed-lithium-supply-ceiling"


def project(path, parent_run, issue, ids):
    path=local_path(path)
    parent=read_json(path)
    originals={row["item_id"]:row for row in parent["views"]}
    if (compute_run_id(parent)!=parent_run or not ids or len(set(ids))!=len(ids)
            or len(originals)!=len(parent["views"]) or not set(ids)<=originals.keys()):
        raise ValueError("Lithium supply ceiling parent or selected item identity differs")
    pdf=local_path(parent["pdf_path"])
    digest=parent["pdf_sha256"]
    if sha256(pdf)!=digest:
        raise ValueError("Lithium supply ceiling original PDF differs")
    archive=_archived_route(path,parent)
    if not archive:
        return None,dict.fromkeys(ids,"original_extraction_route_missing")
    route_path,route,route_hash=archive
    _,edition=adapt_route(route,pdf,parent)
    pages,_=build_pages_from_route(route)
    active=set(edition["active_pages"])-{page["page_number"] for old in (route,parent) for page in old.get("skipped_pages",())}
    edits,proofs,rejected={},{},{}
    with PYMUPDF_LOCK,pymupdf.open(pdf) as doc:
        for iid in sorted(ids):
            row=originals[iid]
            n=row["page_number"]
            proof=prove(row,pages[n],doc,active,day=issue) if n in pages else None
            if not proof:
                rejected[iid]="visible_lithium_ceiling_or_neighbor_qualification_unproved"
                continue
            receipt=extraction_receipt(row,route_path,digest,proof,active)
            if not receipt:
                rejected[iid]="unique_first_extraction_unproved"
                continue
            edits[iid]=correct(row,proof)
            proofs[iid]={"source":proof,"first_extraction":receipt}
    if not edits:
        return None,rejected
    meta={"rule_version":VERSION,"issue":issue,"parent_run":parent_run,"parent_bundle":relative(path),
          "parent_sha256":sha256(path),"pdf_sha256":digest,"route_path":relative(route_path),
          "route_sha256":route_hash,"edition_scope":edition,"item_ids":sorted(edits),"fact_ids":[],
          "proofs":proofs,"proofs_sha256":_fingerprint(proofs)}
    return complete_view_successor(parent,meta,edits),rejected


def replay(child):
    meta=child["revision_projection"]
    expected,rejected=project(meta["parent_bundle"],meta["parent_run"],meta["issue"],meta["item_ids"])
    if rejected or expected!=child:
        raise ValueError("Lithium supply ceiling replay differs from original sources")
    return expected
