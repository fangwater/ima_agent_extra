"""Bind a weekly inventory change to one commodity in a printed list of changes."""

from collections import defaultdict
import re

from .fact_claim_recovery import _text
from .historical_fact_fields import _matches_scalar, _number
from .historical_native_fact_revision import native_source_crops
from .luna_digest_v2_fact_norm import _products
from .luna_digest_v2_router import bind_quote_to_page

VERSION = "printed-weekly-inventory-list-v1"
REVISION = "revision-projection-v1-weekly-inventory-list"
DIAGNOSTIC = "comparison_frequency_not_explicit"
REVIEW_REASON = "weekly_inventory_comparison_awaiting_independent_review"
REPROJECTION_DIAGNOSTIC = "weekly_inventory_fields_require_reprojection"
UNPROVED = "weekly_inventory_owner_period_or_scalar_unproved"
OVERLAP = "weekly_inventory_same_report_claim_overlap"
PROOF_KEY = "weekly_inventory_list_proof"
REQUIRE_DIAGNOSTIC_FREE = True
REQUIRE_ORIGINAL_EXTRACTION = True
NEEDS_REPORT_PAGES = True
DERIVED_NULL_FIELDS = ()

_PERIOD = r"最新一周|本周|当周"
_WEEK_LABELS = {"最新一周", "本周", "当周"}
_AMOUNT = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
_UNITS = r"万吨|吨|万桶|桶|万重箱|重箱"
_CLAUSE = re.compile(
    rf"(?P<owner>[\u4e00-\u9fff]{{1,16}})库存(?:量)?(?:为|现为)(?P<level>{_AMOUNT})(?P<level_unit>{_UNITS})"
    rf"[，,](?P<change>较上周(?P<verb>上升|增加|下降|减少)(?P<amount>{_AMOUNT})(?P<unit>{_UNITS}))"
)
_HEAD = re.compile(rf"^(?:库存方面[，,：:]|周度库存[：:])?(?P<period>{_PERIOD})[，,：:]?")
_METRIC = re.compile(r"(?P<owner>[\u4e00-\u9fff]{1,16}?)?库存(?:量)?(?:变化|变动)?$")


def _declared_owner(row):
    metric = _METRIC.fullmatch(_text(row.get("metric")))
    subject = _text(row.get("subject"))
    if not metric:
        return None
    named = metric["owner"]
    if subject == "周度库存":
        return named
    if subject and (not named or named == subject):
        return subject
    return None


def _comparison_scope(row):
    owner = _declared_owner(row)
    if (
        row.get("kind") != "observed" or row.get("metric_category") != "inventory"
        or row.get("measure_type") != "absolute_change" or row.get("comparison_kind") != "wow"
        or row.get("period_text") not in _WEEK_LABELS
        or not owner or _products(owner) != {row.get("canonical_product")}
    ):
        return None
    return owner


def plausible(row, *, fresh=False):
    status, diagnostics = row.get("review_status"), row.get("diagnostics")
    pending = status == "needs_code_repair" and diagnostics == [DIAGNOSTIC]
    new = fresh and status == "ready_for_review" and diagnostics == []
    evidence = row.get("evidence") or {}
    return (
        bool(pending or new) and _comparison_scope(row) is not None and row.get("comparison_basis_text") == "较上周"
        and not any(row.get(k) for k in ("source_name", "asof", "region", "price_basis"))
        and row.get("source_role") in {None, "unknown"} and "较上周" in _text(row.get("quote"))
        and evidence.get("source_kind") == "native_block" and bool(evidence.get("matched_text"))
    )


def overlaps(facts):
    """Keep report-local copies pending even if one bound quote is on another page."""
    groups = defaultdict(list)
    for row in facts:
        owner = _declared_owner(row)
        week = row.get("period_text")
        explicit_week = "较上周" in _text(row.get("quote"))
        if (
            not owner or row.get("kind") != "observed" or row.get("metric_category") != "inventory"
            or row.get("measure_type") != "absolute_change" or week is not None and week not in _WEEK_LABELS
            or row.get("comparison_kind") != "wow" and not explicit_week
            or week is None and not explicit_week
        ):
            continue
        movement = _number(row.get("value"))
        if movement is not None:
            # All accepted week labels are report-relative. Preserve candidates
            # where the archive cannot establish that the observations differ.
            groups[owner, movement, _text(row.get("unit"))].append(row)
    return {
        row["item_id"]: sorted(peer["item_id"] for peer in group if peer["item_id"] != row["item_id"])
        for group in groups.values() if len(group) > 1 for row in group
    }


def _listed_change(sentence, row):
    head = _HEAD.match(sentence)
    if not head or head["period"] != row["period_text"]:
        return None
    parts = re.split(r"[；;]", sentence[head.end():])
    if len(parts) < 2:
        return None
    clauses = [_CLAUSE.fullmatch(part) for part in parts]
    if any(not m or m["level_unit"] != m["unit"] or _number(m["amount"]) <= 0
           or m["verb"] in {"增加", "上升"} and _number(m["amount"]) > _number(m["level"]) for m in clauses):
        return None
    if len({m["owner"] for m in clauses}) != len(clauses):
        return None
    quote = _text(row["quote"]).removesuffix("。")
    # There must be one occurrence of the actual extraction quote. Matching
    # only the commodity in its generated statement can borrow a neighbor's number.
    matches = [m for m in clauses if m["change"] in quote and quote in (head["period"] + m[0])]
    if len(matches) != 1 or sentence.count(quote) != 1:
        return None
    m, = matches
    owner = m["owner"]
    if _comparison_scope(row) != owner:
        return None
    statements = {head["period"] + owner + stem + m["change"] for stem in ("库存", "库存量")}
    statements.add(head["period"] + m[0])
    if _text(row.get("statement")).removesuffix("。") not in statements:
        return None
    sign = 1 if m["verb"] in {"增加", "上升"} else -1
    if not _matches_scalar(row, m["amount"], m["unit"], sign=sign):
        return None
    return {"commodity": owner, "period": head["period"], "printed_change": m["change"],
            "printed_level": m["level"] + m["level_unit"], "entry": m[0]}


def _locations(row):
    return [(span, entry) for span in re.findall(r"[^。！？!?]+。", row["evidence"]["matched_text"])
            if (entry := _listed_change(_text(span).removesuffix("。"), row))]


def hold_overlap(row, peer_ids):
    if row["review_status"] != "ready_for_review" or len(_locations(row)) != 1:
        return row
    return {**row, "review_status": "needs_code_repair", "review_reason": None, "diagnostics": [OVERLAP],
            PROOF_KEY: {"rule_version": VERSION, "overlapping_item_ids": peer_ids, "admission": False}}


def proof(row, page, pdf_page, digest, prepared_ref=None, *, pages=None, fresh=False):
    if (not plausible(row, fresh=fresh) or page["page_number"] != row["page_number"]
            or pdf_page.number + 1 != row["page_number"]):
        return None
    evidence = row["evidence"]
    if bind_quote_to_page(row["quote"], page) != evidence:
        return None
    matches = _locations(row)
    if len(matches) != 1:
        return None
    literal, entry = matches[0]
    bound = bind_quote_to_page(literal, page)
    if not bound or bound != evidence or _text(pdf_page.get_text()).count(_text(literal)) != 1:
        return None
    result = {"rule_version": VERSION, "fields": {}, "rule": "weekly_inventory_list_comparison",
              "source_span": literal, "evidence": bound, "original_evidence": evidence, "metadata_anchors": [],
              **entry}
    crops = native_source_crops(pdf_page.parent, result, pages or {page["page_number"]: page})
    return {**result, "native_crops": crops} if crops else None
