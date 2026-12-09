"""Recover selected dates and comparison roles in a continued native return table."""

from datetime import date
import re

from .historical_comparison_structure import _contains, _number, physical_grids
from .historical_percentage_change import text

VERSION = "historical-comparison-table-continuation-v1"
REOPENED_VERSION = "historical-comparison-table-continuation-v2"
_FREQUENCY = "comparison_frequency_not_explicit"
_HEADINGS = {
    "日度涨跌幅": {"日涨跌幅", "日度涨跌幅"},
    "周度涨跌幅": {"周涨跌幅", "周度涨跌幅"},
    "月度涨跌幅": {"月涨跌幅", "月度涨跌幅"},
    "季度涨跌幅": {"季涨跌幅", "季度涨跌幅"},
    "今年涨跌幅": {"今年涨跌幅"},
}
SCREEN_METRICS = (*_HEADINGS, "现价")
_ON_PAGE = re.compile(r"图表(\d+)[:：].*(?:涨跌|涨跌幅)$")
_ISO_DAY = re.compile(r"20\d{2}-\d{2}-\d{2}")


def plausible(row, *, include_reviewed=False):
    proof = row.get("evidence") or {}
    return_field = row.get("metric") in _HEADINGS and row.get("measure_type") == "relative_change" and row.get("unit") == "%"
    level_field = ((include_reviewed or row.get("review_status") == "ready_for_review")
                   and row.get("metric") == "现价" and row.get("measure_type") == "level")
    return (
        (_FREQUENCY in (row.get("diagnostics") or ()) or row.get("review_status") == "ready_for_review"
         or include_reviewed and row.get("review_status") in {"verified", "needs_revision"})
        and proof.get("source_kind") == "visual_table_image" and (return_field or level_field)
        and row.get("kind") == "observed" and row.get("page_number", 0) > 1
        and row.get("asof") == row.get("period_text") and bool(_ISO_DAY.fullmatch(row.get("asof") or ""))
        and len(proof.get("bboxes") or ()) == 1 and proof["bboxes"][0][1] < .15
    )


def _cell_text(cell):
    return text(cell["text"]) if cell else ""


def _caption(grid):
    return next((cell for cell in grid[0] if _ON_PAGE.fullmatch(_cell_text(cell))), None)


def _header(grid):
    if len(grid) < 5 or not (caption := _caption(grid)):
        return None
    cells = [cell for line in grid[1:4] for cell in line if _cell_text(cell)]
    dates = [cell for cell in cells if _ISO_DAY.fullmatch(_cell_text(cell))]
    owner = [cell for cell in cells if _cell_text(cell) in {"行业", "品种"}]
    level = [cell for cell in cells if _cell_text(cell) == "现价"]
    changes = [cell for cell in cells if _cell_text(cell).removesuffix("(%)").endswith("涨跌幅")]
    if len(dates) != 1 or len(owner) != 1 or len(level) != 1 or len(changes) < 4:
        return None
    try:
        date.fromisoformat(_cell_text(dates[0]))
    except ValueError:
        return None
    return caption, dates[0], (owner[0], level[0], *changes)


def _aligned(first, second):
    return all(abs(first["bbox"][i] - second["bbox"][i]) <= .001 for i in (0, 2))


def _same_columns(line, columns):
    row = [cell for cell in line if _cell_text(cell)]
    if len(row) != len(columns) or not all(_aligned(a, b) for a, b in zip(row, columns)):
        return None
    if _number(_cell_text(row[0])) is not None or any(_number(_cell_text(cell)) is None for cell in row[1:]):
        return None
    return row


def _continued_rows(grid, columns):
    owners = [cell for line in grid for cell in line if cell and _aligned(cell, columns[0]) and _cell_text(cell)]
    result = []
    for line in grid:
        populated = [cell for cell in line if _cell_text(cell)]
        values = [cell for cell in populated if _number(_cell_text(cell)) is not None]
        if not values:
            if any(cell not in owners and not _cell_text(cell).startswith("资料来源:") for cell in populated):
                return []
            continue
        if len(values) != len(columns) - 1 or not all(_aligned(a, b) for a, b in zip(values, columns[1:])):
            return []
        upper, lower = values[0]["bbox"][1::2]
        aligned_owners = [cell for cell in owners if cell["bbox"][1] <= upper and cell["bbox"][3] >= lower]
        if len(aligned_owners) != 1:
            return []
        result.append([aligned_owners[0], *values])
    return result


def decision(row, previous_grids, current_grids, *, include_reviewed=False):
    """Return fields only when an isolated continuation retains an entire column grid."""
    if not plausible(row, include_reviewed=include_reviewed) or not previous_grids or len(current_grids) < 2:
        return None
    previous = previous_grids[-1]
    continuation, following = current_grids[:2]
    prior_head, next_head = _header(previous), _header(following)
    if not prior_head or not next_head:
        return None
    caption, prior_date, columns = prior_head
    later_caption, later_date, _ = next_head
    if (int(_ON_PAGE.fullmatch(_cell_text(caption))[1]) + 1 != int(_ON_PAGE.fullmatch(_cell_text(later_caption))[1])
            or _cell_text(later_date) != row["asof"] or _cell_text(prior_date) == row["asof"]
            or _cell_text(columns[0]) != "行业"):
        return None
    previous_data = [_same_columns(line, columns) for line in previous[4:]]
    if not previous_data or not previous_data[-1] or previous_data[-1][0]["bbox"][3] < .85:
        return None
    # The leading category cell may be merged on either side of the break.
    mapped = _continued_rows(continuation, columns)
    if len(mapped) < 3 or mapped[0][0]["bbox"][1] > .15:
        return None
    if any(abs(prior[0]["bbox"][3] - following[0]["bbox"][1]) > .001
           for prior, following in zip(mapped, mapped[1:])):
        return None
    archived_box, = row["evidence"]["bboxes"]
    if not all(_contains(archived_box, row_cells[0]["bbox"]) for row_cells in mapped):
        return None
    level = row.get("metric") == "现价"
    headings = {"现价"} if level else _HEADINGS[row["metric"]]
    indexes = [
        index for index, cell in enumerate(columns)
        if _cell_text(cell).removesuffix("(%)") in headings
    ]
    if len(indexes) != 1:
        return None
    ci = indexes[0]
    if not level and not _cell_text(columns[ci]).endswith("(%)"):
        return None
    quote = text(row.get("quote")).split("|")
    value = _number(row.get("value"))
    if (len(quote) != 3 or quote[:2] != [text(row.get("subject")), row["metric"]]
            or value is None or _number(quote[2]) != value or _number(row.get("raw_value_text")) != value):
        return None
    hits = [
        (owner, cells[ci]) for cells in mapped for owner in cells[:1]
        if _cell_text(owner) == quote[0] and _number(_cell_text(cells[ci])) == value
        and _contains(archived_box, cells[ci]["bbox"])
    ]
    if len(hits) != 1:
        return None
    owner, scalar = hits[0]
    day = _cell_text(prior_date)
    statement_suffix = f" {row['subject'].strip()} {row['metric'].strip()}: {row['raw_value_text'].strip()}"
    if row.get("unit"):
        statement_suffix += f" ({row['unit']})"
    if row.get("statement") != f"[{row['asof']}]" + statement_suffix:
        return None
    fields = {"asof": day, "period_text": day, "statement": f"[{day}]" + statement_suffix}
    if row["metric"] == "今年涨跌幅" and row.get("comparison_kind") == "yoy" and not row.get("comparison_basis_text"):
        fields.update(comparison_kind="unknown", comparison_basis_text=None)
    return {
        "rule_version": REOPENED_VERSION if row.get("review_status") in {"verified", "needs_revision"} else VERSION,
        "fields": fields,
        "diagnostics": row["diagnostics"],
        "evidence": [
            {"page_number": row["page_number"] - 1, "date": prior_date, "heading": columns[ci], "caption": caption},
            {"page_number": row["page_number"], "owner": owner, "scalar": scalar, "other_table_date": later_date,
             "other_table_caption": later_caption},
        ],
    }


def document_grids(previous, current):
    """Recrop the two pages directly from their PDF drawing grids."""
    return physical_grids(previous), physical_grids(current)
