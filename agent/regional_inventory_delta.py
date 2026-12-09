"""Validate an absolute inventory change calculated from source-backed regional levels."""
from . import inventory_endpoint_change as paper
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS
from .luna_digest_v2_router import normalize_binding_text
from .printed_endpoint_decimal import VerifiedInventoryEndpoints

VERSION = "regional-inventory-endpoints-v1"
REVISION = "revision-projection-v1-regional-inventory-endpoints"
REOPENED_REVISION = None
DIAGNOSTIC = paper.DIAGNOSTIC
UNPROVED = "regional_inventory_endpoints_unproved"
REPROJECTION_DIAGNOSTIC = "regional_inventory_endpoints_reprojection_differs"
REVIEW_REASON = "regional_inventory_endpoints_awaiting_independent_review"
PROOF_KEY = "regional_inventory_endpoints_proof"
KEEP_ROW_PROOF = True
REQUIRE_ORIGINAL_EXTRACTION = True
REQUIRE_DIAGNOSTIC_FREE = True
DERIVED_NULL_FIELDS = ()
plausible = paper.candidate


def proof(row, page, physical, digest, prepared_ref):
    source = paper.prove(row, page, physical)
    if not source:
        return None
    # Each region is explicitly linked to the printed product in this paragraph.
    # In particular the city name 无锡 is not evidence of an additional product 锡.
    product = PRODUCT_SYNONYMS.get(source["product"], source["product"])
    if product not in PRODUCT_CATALOG or row.get("canonical_product") not in {None, product}:
        return None
    return {"rule_version": VERSION, "rule": "signed_change_from_two_printed_levels",
            "inventory_endpoints": source, "evidence": row["evidence"],
            "fields": {"kind": "derived", "raw_value_text": source["raw_endpoint_text"],
                       "comparison_basis_text": source["start"]["anchor"]["text"]},
            "normalization": {"canonical_product": product, "region": normalize_binding_text(source["region"]["text"]),
                              "series_candidate_key": None}}


def validator_options(fields, digest, evidence):
    source = evidence["inventory_endpoints"]
    return {"verified_inventory_endpoints": VerifiedInventoryEndpoints(digest, source["page_number"], fields, source)}
