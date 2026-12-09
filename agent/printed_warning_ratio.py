"""Read a dimensionless policy threshold separately from the measured ratio in the same sentence."""
from decimal import Decimal
import re

from .historical_view_fields import _proof, _text

VERSION = "printed-warning-ratio-v1"
REVISION = "revision-projection-v1-printed-warning-ratio"
PROOF_KEY = "printed_warning_ratio_proof"
DIAGNOSTIC = "invalid_decimal_value"
REVIEW_REASON = "printed_warning_threshold_ratio_pending_review"
REPROJECTION_DIAGNOSTIC = "printed_warning_ratio_reprojection_required"
UNPROVED = "warning_ratio_metric_or_comparator_unproved"
REQUIRE_ORIGINAL_EXTRACTION = True
REQUIRE_DIAGNOSTIC_FREE = True
KEEP_ROW_PROOF = True
DERIVED_NULL_FIELDS = ()

_NUMBER = r"(?:0|[1-9]\d*)(?:\.\d+)?"
_RATIO = re.compile(rf"(?P<n>{_NUMBER})[:：]1")
_THRESHOLD = r"(?:一|二|三)级预警线"
_MOVEMENT = r"(?:(?:已|仍|远|持续|显著|明显){0,3})(?:跌破|低于|高于|突破)"
_COMPARISON = re.compile(rf"(?P<comparison>{_MOVEMENT})(?P<ratio>{_NUMBER}[:：]1)的?(?P<label>{_THRESHOLD})")
_OBSERVATION = re.compile(
    rf"(?P<owner>猪粮比(?:价)?)(?:已跌至约|跌至约|回升至|降至|为|约为)?(?P<level>{_NUMBER})"
    rf"(?:[（(]\d{{1,2}}-\d{{1,2}}[，,]环比[+−-]?{_NUMBER}%[）)])?"
    r"(?:虽持续回升|[，,]维持下降趋势[，,]且|[，,]降至年内最低[，,]且|[，,]较上周略有回升[，,]但|[、，,])?"
)


def plausible(row):
    return (row.get("review_status") == "needs_code_repair" and row.get("diagnostics") == [DIAGNOSTIC]
            and row.get("kind") == "observed" and row.get("measure_type") == "level"
            and row.get("metric_category") == "policy" and row.get("subject") in {"生猪", "猪粮比", "猪粮比价"}
            and re.fullmatch(rf"(?:猪粮比(?:价)?)?{_THRESHOLD}", _text(row.get("metric")))
            and _RATIO.fullmatch(_text(row.get("raw_value_text"))) and row.get("unit") in {None, ":1", "：1"}
            and row.get("comparison_kind") in {None, "unknown"} and not row.get("comparison_basis_text")
            and row.get("source_role") in {None, "unknown"}
            and not any(row.get(k) for k in ("asof", "period_text", "source_name", "region", "price_basis")))


def decision(row, evidence, page):
    if (not plausible(row) or row.get("page_number") != page.get("page_number")
            or _text(row.get("value")) != _text(row["raw_value_text"])):
        return None
    bound = _proof(row, page, evidence)
    if not bound or bound != evidence or bound.get("source_kind") != "native_block":
        return None
    quote = _text(row.get("quote"))
    qualified = _COMPARISON.fullmatch(quote) or _COMPARISON.fullmatch(quote.removeprefix("猪粮比"))
    # The extraction may omit a leading adverb but must include the full condition and threshold label.
    if (not qualified or qualified["ratio"] != _text(row["raw_value_text"])
            or not _text(row["metric"]).endswith(qualified["label"])):
        return None
    body = _text(bound["matched_text"])
    clauses = [part for part in re.split(r"[。；;！？]", body) if quote in part]
    if len(clauses) != 1:
        return None
    source = clauses[0]
    m = _OBSERVATION.match(source)
    comp = _COMPARISON.match(source[m.end():]) if m else None
    if (not comp or not comp.group().endswith(qualified.group()) or source.count(qualified["ratio"]) != 1
            or source[m.end() + comp.end():] not in {"", "，行业亏损严重", ",行业亏损严重"}):
        return None
    number = _RATIO.fullmatch(qualified["ratio"])["n"]
    # A value on the wrong side makes the printed comparison internally inconsistent.
    observed, threshold = Decimal(m["level"]), Decimal(number)
    lower = comp["comparison"].endswith(("跌破", "低于"))
    if not (observed < threshold if lower else observed > threshold):
        return None
    statement = _text(row["statement"]).removesuffix("。")
    if statement not in {m["owner"] + qualified["label"] + "为" + qualified["ratio"],
                         m["owner"] + qualified.group(), m["owner"] + comp.group()}:
        return None
    return {"rule_version": VERSION, "fields": {"value": number}, "source_span": source,
            "threshold_label": qualified["label"], "printed_threshold": qualified["ratio"],
            "separate_observed_level": m["level"], "ratio_owner": m["owner"], "comparison": comp.group(),
            "require_verbatim_crop": True, "evidence": evidence}
