"""Keep explicitly quarterly changes out of day, week and month comparison buckets."""

from decimal import Decimal, InvalidOperation
import re
from unicodedata import normalize

from .fact_projection_policy import QUARTERLY_COMPARISON as VERSION

_FREQUENCIES = {"mom", "wow", "dod"}
_PERIOD = re.compile(r"(?:20\d{2}年)?(?:第?[一二三四1-4]季度|[Qq][1-4])")
_PERIOD_END = re.compile(r"季末|季度末")
_MONTH = re.compile(r"\d{1,2}月|月度|较上月|较前月|上个月|月环比")
_NONCURRENT = re.compile(r"前[一二三四1-4]季度|截至|年内累计|年初以来|累计")
_DELIMITERS = re.compile(r"[；;。!?！？|]|(?<!\d)\.(?!\d)")
_NUMBER = r"[+\-]?\d+(?:\.\d+)?"
_FREQUENCY_LABEL = r"(?:季度|季)?环比"
_RATE = re.compile(
    rf"(?P<label>{_FREQUENCY_LABEL})(?:约|小幅|大幅|微幅|微)?"
    rf"(?P<verb>增长|增加|上涨|上升|上行|回升|增|升|涨|下降|减少|下跌|回落|降|减|跌)?"
    rf"(?P<value>{_NUMBER})%"
)
_GDP = re.compile(
    rf"(?P<label>季度环比|季环比)(?:增速|增长率)?(?:大幅|小幅)?"
    rf"(?:由(?P<previous>{_NUMBER})%)?(?:上修至|下修至|修正为|上调至|下调至|为|增长)"
    rf"(?P<current>{_NUMBER})%"
)
_EXPLICIT = re.compile(r"季度环比|季环比")
_YOY_CONTINUATION = re.compile(rf"同比(?:增长|增加|下降|减少|增|降|上升|下跌){_NUMBER}%[、,]?")
_DOWN = {"下降", "减少", "下跌", "回落", "降", "减", "跌"}
_UP = {"增长", "增加", "上涨", "上升", "上行", "回升", "增", "升", "涨"}
_PERIOD_CUES = frozenset("一二三四1234")
_METRIC_TERMS = {
    "产量": ("产量", "生产量"), "销量": ("销量", "发售量"),
    "供应量": ("供应量", "外运", "供给量"), "海运量": ("海运量",),
    "外运": ("外运",), "发运": ("发运",), "库存": ("库存",), "收入": ("收入",),
    "价格": ("价格", "报价", "均价"), "成本": ("成本",), "净购金": ("净购金",),
    "资本投入": ("投入的资本", "资本投入", "资本支出"), "存栏": ("存栏",),
}


def _text(text):
    return re.sub(r"\s+", "", normalize("NFKC", text or "")).replace("−", "-")


def _number(value):
    if value is None:
        return None
    try:
        result = Decimal(str(value).removesuffix("%"))
        return result if result.is_finite() else None
    except InvalidOperation:
        return None


def _period_key(surface):
    text = _text(surface)
    match = _PERIOD.fullmatch(text)
    if not match:
        return None
    digit = text[text.index("季") - 1] if "季" in text else text[-1]
    if digit not in _PERIOD_CUES:
        return None
    quarter = "一二三四".index(digit) + 1 if digit in "一二三四" else int(digit)
    year = text[:4] if len(text) >= 5 and text[4] == "年" else None
    return (quarter, year)


def _same_period(stored, printed):
    given, actual = _period_key(stored), _period_key(printed)
    return given and actual and given[0] == actual[0] and (not all((given[1], actual[1])) or given[1] == actual[1])


def _named_scope(row, clause):
    subject = _text(row.get("subject"))
    metric = _text(row.get("metric"))
    if ("GDP" in metric.upper() or "GDP" in subject.upper()) and "GDP" in clause.upper():
        if clause.startswith("美"):
            return subject.startswith("美国")
        return subject == "美国" and "美国" in clause
    clause = _PERIOD.sub("", clause)
    constrained = [labels for token, labels in _METRIC_TERMS.items() if token in metric]
    if constrained and not all(any(label in clause for label in labels) for labels in constrained):
        return False
    if len(subject) >= 3 and subject in clause:
        return True
    if len(subject) < 2:
        return False
    # Strip an explicitly carried institution prefix from a relational subject.
    if "统计的" in subject:
        subject = subject.rsplit("统计的", 1)[1]
    named = re.sub(r"^(?:20\d{2}年)?第?[一二三四1-4]季度", "", metric)
    named = re.sub(r"(?:环比)?(?:变化|增幅|降幅|涨幅|变动)$", "", named)
    return len(subject) >= 3 and subject in clause or (
        len(named) >= 4 and named in clause and subject in named
    )


def _rate_candidate(clause, quote, value, row):
    matches = [match for match in _RATE.finditer(clause) if match[0] in quote]
    if len(matches) == 1:
        m = matches[0]
        amount = _number(m["value"])
        if (
            amount is None or amount == 0
            or m["verb"] in _UP and amount < 0
            or m["verb"] in _DOWN and m["value"].startswith("+")
        ):
            return None
        signed = -abs(amount) if m["verb"] in _DOWN else amount
        if signed == value and m[0] in quote:
            return m, m["label"], None
    if match := _GDP.search(clause):
        if "GDP" not in clause.upper() or match[0] not in quote:
            return None
        previous = "此前值" in _text(row.get("metric"))
        which = "previous" if previous else "current"
        if match[which] and _number(match[which]) == value:
            return match, match["label"], which
    return None


def comparison_proof(row, evidence, *, strict_fields=True):
    """Bind a numeric quarterly delta to one statement, one measure, and its source quote."""
    if (
        row.get("comparison_kind") not in _FREQUENCIES or row.get("measure_type") != "relative_change"
        or row.get("unit") != "%" or not isinstance(evidence, dict)
        or evidence.get("page_number") != row.get("page_number")
    ):
        return None
    quote = _text(row.get("quote")).rstrip(".。!?！？;；")
    source = _text(evidence.get("matched_text"))
    value = _number(row.get("value"))
    if not quote or source.count(quote) != 1 or value is None:
        return None
    clauses = [clause for clause in _DELIMITERS.split(source) if quote in clause]
    if len(clauses) != 1:
        return None
    clause, = clauses
    result = _rate_candidate(clause, quote, value, row)
    if not result:
        return None
    match, literal, revision_role = result
    before = clause[:match.start()]
    periods = list(_PERIOD.finditer(before))
    if len(periods) != 1 or not _named_scope(row, before):
        return None
    period, = periods
    local = before[period.end():]
    if (
        len(local) > 120 or _MONTH.search(local) or _NONCURRENT.search(before)
        or _PERIOD_END.search(before) or re.search(r"同期|环比", local)
        or ("," in local and (tail := local.rsplit(",", 1)[1]) not in {"", "且", "并"}
            and not _YOY_CONTINUATION.fullmatch(tail))
    ):
        return None
    basis = _text(row.get("comparison_basis_text"))
    conflicts = []
    if row.get("period_text") and not _same_period(row["period_text"], period[0]):
        conflicts.append("period_text")
    if basis and (basis not in clause or _MONTH.search(basis)):
        conflicts.append("comparison_basis_text")
    raw = _number(_text(row.get("raw_value_text")))
    if raw is not None and abs(raw) != abs(value):
        conflicts.append("raw_value_text")
    if strict_fields and conflicts:
        return None
    return {
        "comparison_literal": literal, "printed_period": period[0], "numeric_carrier": match[0],
        "quoted_source": quote, "bound_clause": clause, "bound_assertion": clause[:match.end()],
        "printed_frequency": "quarterly" if _EXPLICIT.fullmatch(literal) else "unspecified",
        "named_reference_period": None, "conflicting_fields": conflicts,
        **({"revision_value_role": revision_role} if revision_role else {}),
    }


def fresh_comparison_fields(row, evidence):
    proof = comparison_proof(row, evidence, strict_fields=False)
    if not proof:
        return None
    # The extraction enum has no qoq value. Keep the printed comparison
    # basis, and leave the code frequency unassigned.
    fields = {"comparison_kind": "unknown"}
    if not row.get("comparison_basis_text"):
        fields["comparison_basis_text"] = proof["comparison_literal"]
    return fields, proof


def printed_quarterly_header(text):
    normalized = _text(text).strip(":：")
    if match := re.fullmatch(r"(季度环比|季环比)(?:\(\%\)|%)?", normalized):
        return match[1]
    return None
