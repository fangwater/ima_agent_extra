"""Inventory possible visible placements of an exact quote from a chapter divider."""

from .chapter_divider_visibility import _cover_context, _text
from .divider_risk_exclusions import ARTWORK, HEADINGS
from .historical_character_quote_binding import OriginalCharacterIndex, _indexed, _matched_spans
from .historical_quote_locator import _indexed_text
from .luna_digest_v2_router import normalize_binding_text
from .native_line_visibility import native_line_visibility
from .prepare import _bbox

VERSION = "hidden-divider-quote-scope-v1"
_MINIMUM_LITERAL_LENGTH = 12


class DividerQuoteScope:
    def __init__(self, original, active_pages, routed, page_cache=None):
        self.original = original
        self.index = OriginalCharacterIndex(original)
        self.proofs = {}
        self.page_cache = {} if page_cache is None else page_cache
        self.native = {}
        self.ocr = {}
        self.active = sorted(active_pages)
        for number in self.active:
            page = original[number - 1]
            native = page.get_text()
            self.native[number] = (_text(page.get_texttrace()), normalize_binding_text(native),
                                   normalize_binding_text(page.get_text(sort=True)), _indexed(native)[0])
            lines = (routed.get(number, {}).get("ocr") or {}).get("lines") or []
            text = "".join(line["text"] for line in lines if not line.get("overlaps_native"))
            self.ocr[number] = normalize_binding_text(text)

    def _find_visible(self, number, quote):
        page = self.original[number - 1]
        candidates = []
        checked = set()
        for index in self.index.pages[number - 1][2]:
            _, text, _, _, _, safe = index
            if not safe:
                continue
            start = text.find(quote)
            while start >= 0:
                _, _, spans = _matched_spans(index, start, start + len(quote))
                anchors = [{
                    "text": _indexed_text([line["raw"]])[0].strip(),
                    "bbox": _bbox(line["bbox"], page),
                } for line, _, _, _ in spans]
                key = tuple((anchor["text"], tuple(anchor["bbox"])) for anchor in anchors)
                if anchors and key not in checked:
                    if all(native_line_visibility(page, anchors)):
                        candidates.append(anchors)
                    checked.add(key)
                start = text.find(quote, start + 1)
        return candidates

    def locate(self, quote, *, minimum_length=_MINIMUM_LITERAL_LENGTH):
        key = quote, minimum_length
        if key in self.proofs:
            return self.proofs[key]
        literal = normalize_binding_text(quote)
        normalized = _indexed(quote)[0]
        if len(literal) < minimum_length or len(normalized) < minimum_length:
            return None
        literal = literal.rstrip("。？；！，")
        normalized = normalized.rstrip("。?!,;")
        hidden_hits, alternatives = [], []
        for number in self.active:
            text_match = any(literal in text for text in self.native[number][:3])
            chain_match = normalized in self.native[number][3] or any(
                normalized in chain[1] for chain in self.index.pages[number - 1][2]
            )
            ocr_match = literal in self.ocr[number]
            if not (text_match or chain_match or ocr_match):
                continue
            context_key = ("cover", number)
            if context_key not in self.page_cache:
                self.page_cache[context_key] = _cover_context(self.original[number - 1], ARTWORK, HEADINGS)
            context = self.page_cache[context_key]
            if not ocr_match and context and literal in context[1]:
                hidden_hits.append(number)
                continue
            alternatives.append({
                "page_number": number, "native_match": text_match or chain_match, "cached_ocr_match": ocr_match,
                "visible_native_anchors": self._find_visible(number, normalized),
            })
        result = {"rule_version": VERSION, "hidden_native_matches": hidden_hits, "alternate_matches": alternatives}
        self.proofs[key] = result
        return result
