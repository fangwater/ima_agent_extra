"""Bind a product-qualified volatility metric to the owner printed over the option table."""
from decimal import Decimal
import re

from . import option_volatility_state as base
from .historical_option_comparison import _text
from .luna_digest_v2_labels import PRODUCT_CATALOG, PRODUCT_SYNONYMS

VERSION = "option-volatility-reference-state-v2"
REVISION = "revision-projection-v2-option-volatility-state"
REOPENED_REVISION = "revision-projection-v2-reopened-option-volatility-state"
DIAGNOSTIC = base.DIAGNOSTIC
UNPROVED = base.UNPROVED
REPROJECTION_DIAGNOSTIC = base.REPROJECTION_DIAGNOSTIC
REVIEW_REASON = base.REVIEW_REASON
PROOF_KEY = base.PROOF_KEY
KEEP_ROW_PROOF = True
REQUIRE_ORIGINAL_EXTRACTION = True
REQUIRE_ALL_REOPENED_FIELDS = True
DERIVED_NULL_FIELDS = ()

_METRIC = re.compile(
    r"(?P<owner>(?:[A-Z]{1,3})?[\u3400-\u9fff]{0,10}期权)?"
    r"(?:隐含波动率(?:水平|位置|状态|相对(?:年)?均值(?:状态)?)?|相对年平均隐含波动率水平)"
)
_REFERENCE = re.compile(
    r"(?:\(\d+\))?(?:[A-Z]{1,3}\([\u3400-\u9fff]{2,14}期权\))?"
    r"隐含波动率维持在均值(?P<ratio>\d+\.\d+)[上下]方(?:水平)?波动[。.]?"
)


def candidate(row):
    if (row.get("kind") != "observed" or row.get("measure_type") not in {"level", "qualitative_state"}
            or row.get("unit") is not None or row.get("value") is None
            or not _METRIC.fullmatch(_text(row.get("metric")))):
        return False
    claim = _REFERENCE.fullmatch(_text(row.get("quote")))
    value = str(row.get("value"))
    return (claim is not None and claim["ratio"] == row.get("raw_value_text")
            and re.fullmatch(r"\d+(?:\.\d+)?", value) is not None and Decimal(value) == Decimal(claim["ratio"]))


def plausible(row, *, fresh=False):
    return base.eligible_status(row, fresh=fresh) and candidate(row)


def _agrees(row, source):
    name, ticker = source["product"], source["symbol"]
    canonical = PRODUCT_SYNONYMS.get(name, name)
    names = {name}
    if PRODUCT_CATALOG.get(canonical, {}).get("symbol") == ticker:
        names.add(canonical)
    owners = {ticker + "期权"}
    for product in names:
        owners.update((product + "期权", ticker + product + "期权", f"{product}({ticker})期权", f"{ticker}({product}期权)"))
    metric = _METRIC.fullmatch(_text(row["metric"]))
    if not metric or metric["owner"] and metric["owner"] not in owners:
        return False
    subject = _text(row["subject"]).removesuffix("隐含波动率")
    if subject not in owners | names | {f"{product}({ticker})" for product in names}:
        return False
    # A bare commodity subject requires the statement to explicitly name its option.
    options = "|".join(re.escape(text) for text in sorted(owners))
    owner = "(?:" + options + ")" + ("?" if subject in owners else "")
    ratio = re.escape(source["printed_benchmark_ratio"])
    side = source["narrative_side"]
    benchmark = rf"(?:在(?:年)?均值{ratio}|在{ratio}均值)"
    return re.fullmatch(owner + rf"隐含波动率(?:维持)?{benchmark}{side}方(?:水平)?波动",
                        _text(row["statement"]).rstrip("。")) is not None


def proof(row, page, physical, digest, prepared_ref, *, fresh=False):
    if not prepared_ref or not plausible(row, fresh=fresh):
        return None
    return base.prove_reference(row, page, physical, digest, prepared_ref, _agrees, VERSION)


def hold_unproved(facts):
    # Generic metrics can represent either a current reading or a mean. A
    # reference-only quote cannot establish a current reading without its table.
    return [{**row, "review_status": "needs_code_repair", "review_reason": None,
             "diagnostics": [*row["diagnostics"], UNPROVED]}
            if row.get("review_status") == "ready_for_review" and candidate(row) else row for row in facts]
