"""Repeat source-bound supply support from archival first responses."""

import pymupdf

from .historical_quote_claim_identity import _FIELDS, _norm, _source_hits, _stage_outputs
from .historical_source_bound_view_revision import complete_view_successor
from .history_claim_projection import _archived_route, _fingerprint, adapt_route, build_pages_from_route
from .luna_digest_v2_router import stable_item_id
from .luna_digest_v2_store import compute_run_id
from .named_supply_price_support import correct, prove
from .paths import local_path, read_json, relative, sha256
from .prepare import PYMUPDF_LOCK

VERSION = "revision-projection-v1-named-supply-price-support"


def extraction_receipt(row, route_path, digest, proof, active):
    number = row["page_number"]
    keys = ("quote", "statement", "target_product", "topic_slot", "stance_type")
    ids = {row["item_id"]}
    previous = proof["source_section"].get("previous_folio")
    if previous and previous["page_number"] == number-1 and number-1 in active:
        raw_payload = {key:row[key] for key in _FIELDS["views"]}
        ids.add(stable_item_id("v2-view",digest,number-1,raw_payload))
    hits = _stage_outputs(route_path,digest,ids)
    matches = [entry for iid in sorted(ids) for entry in hits.get(iid, ())]
    if len(matches) != 1:
        return None
    response_page, raw, kind, anchor = matches[0]
    if (kind != "views" or not all(raw.get(k)==row.get(k) for k in keys)
            or anchor["raw_page_numbers"].count(response_page)!=1
            or stable_item_id("v2-view",digest,number,raw)!=row["item_id"]):
        return None
    counts = _source_hits(anchor,_norm(row["quote"]))
    if response_page == number:
        if not counts.get(number):
            return None
    elif (not previous or response_page != number-1 or {response_page,number} - set(anchor["source_pages"])
          or counts != {number:1}):
        return None
    return {
        **{key:value for key,value in anchor.items() if key!="source_pages"}, "raw":raw,
        "first_response_page":response_page, "original_evidence_page":number,
        "source_quote_occurrences_by_page":{str(k):v for k,v in counts.items()},
    }


def project(path, parent_run, issue, ids):
    path=local_path(path)
    parent=read_json(path)
    originals={row["item_id"]:row for row in parent["views"]}
    if (compute_run_id(parent)!=parent_run or not ids or len(set(ids))!=len(ids)
            or len(originals)!=len(parent["views"]) or not set(ids)<=originals.keys()):
        raise ValueError("Named supply support parent or selected item identity differs")
    pdf=local_path(parent["pdf_path"])
    digest=parent["pdf_sha256"]
    if sha256(pdf)!=digest:
        raise ValueError("Named supply support original PDF differs")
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
                rejected[iid]="visible_named_price_effect_or_neighbor_qualification_unproved"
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
        raise ValueError("Named supply support replay differs from original sources")
    return expected
