"""Conservative retention of metadata on source-bound historical drivers."""

import re

from .historical_view_fields import _text
from .luna_digest_v2_router import detect_page_products

_CONVICTION = {
    "strong": re.compile(r"确定无疑|几乎确定"),
    "moderate": re.compile(r"大概率|较大概率"),
    "hedged": re.compile(r"可能|或有|或将|有望|不排除"),
}


def retained_driver_fields(row, source, *, assessment=None):
    source = _text(source)
    products = set(detect_page_products({"text": source}))
    retained_tags = []
    for tag in row.get("driver_tags") or ():
        surface = _text(tag)
        if not surface or not set(detect_page_products({"text": surface})) <= products:
            continue
        pattern = re.escape(surface)
        if surface[0].isascii() and surface[0].isalnum():
            pattern = r"(?<![A-Za-z0-9])" + pattern
        if surface[-1].isascii() and surface[-1].isalnum():
            pattern += r"(?![A-Za-z0-9])"
        if re.search(pattern, source):
            retained_tags.append(tag)
    assessment = source if assessment is None else _text(assessment)
    evidence = {kind for kind, pattern in _CONVICTION.items() if pattern.search(assessment)}
    conviction = row.get("conviction")
    return {
        "driver_tags": retained_tags,
        "conviction": conviction if evidence == {conviction} else "unknown",
    }
