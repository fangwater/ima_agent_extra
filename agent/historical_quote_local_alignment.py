"""Bounded, audit-only alignment to existing source sentences and columns."""

from collections import Counter, defaultdict
from difflib import SequenceMatcher
import re

from .luna_digest_v2_router import normalize_binding_text
from .quote_claim_recovery import _ESCAPED_BREAK

VERSION = "historical-quote-local-alignment-v1"
_SENTENCE = re.compile(r"[。！？；!?;]|(?<!\d)\.(?!\d)")
_AMOUNT = re.compile(r"(?<![A-Za-z0-9.])(?P<value>[+-]?\d+(?:\.\d+)?)"
                     r"(?P<unit>个百分点|万吨|亿吨|万桶/日|元/吨|元/公斤|元/头|美元/吨|手|张|吨|%|％)")
_QUALIFIER = re.compile(r"假设|如果|一旦|除非|并未|尚未|不及|不宜|不会|不再|预计|预期|可能|有望|上升|增加|上涨|下跌|下降|减少|环比|同比|至少|不足|超过|约|若")
_WORD = re.compile(r"[\u3400-\u9fffA-Za-z0-9]+")
_CAP = 24


def normalized(text):
    return normalize_binding_text(_ESCAPED_BREAK.sub("", text or ""))


def _grams(text):
    return {part[i:i + 3] for part in _WORD.findall(text) for i in range(len(part) - 2)}


def _amounts(text):
    # Chinese characters bind directly to numbers; an ASCII word or a decimal point may not.
    return {(m["value"].removeprefix("+"), m["unit"].replace("％", "%")) for m in _AMOUNT.finditer(text)}


def _difference(left, right):
    before, after = _amounts(left), _amounts(right)
    change = {value for value, unit in before if any(other != value and actual == unit for other, actual in after)
              and (value, unit) not in after}
    unit_drift = {unit for value, unit in before if any(other == value and actual != unit for other, actual in after)
                  and (value, unit) not in after}
    asked, evidenced = set(_QUALIFIER.findall(left)), set(_QUALIFIER.findall(right))
    return sorted(change), sorted(unit_drift), sorted(asked - evidenced), sorted(evidenced - asked)


class LocalAlignmentIndex:
    def __init__(self, sentences):
        self.sentences = list(sentences)
        self.postings = defaultdict(list)
        self.texts = []
        for i, sentence in enumerate(self.sentences):
            text = normalized(sentence["text"])
            self.texts.append(text)
            for gram in _grams(text):
                self.postings[gram].append(i)

    def locate(self, row, active_pages):
        quote = normalized(row.get("quote"))
        statement = normalized(row.get("statement"))
        grams = _grams(quote)
        statement_grams = _grams(statement)
        if len(grams) < 3:
            return {"outcome": "insufficient_lexical_anchor"}
        if not self.sentences:
            return {"outcome": "no_archived_sentence_geometry"}
        votes = Counter()
        for gram in sorted(grams | statement_grams):
            for i in self.postings.get(gram, ()):
                votes[i] += 3 if gram in grams else 1
        rank = [(i, n) for i, n in votes.most_common() if n >= 6]
        found = []
        owner = normalized(row.get("subject"))
        for i, anchors in rank[:_CAP]:
            target = self.texts[i]
            sentence = self.sentences[i]
            quoted = quote.rstrip("。！？；")
            target = target.rstrip("。！？；")
            if not target or not quoted:
                continue
            scorer = SequenceMatcher(None, quoted, target, autojunk=False)
            blocks = scorer.get_matching_blocks()[:-1]
            support = sum(b.size for b in blocks) / len(quoted)
            if support < .65 or not blocks or max(b.size for b in blocks) < min(8, len(quoted) // 2):
                continue
            start, end = blocks[0].b, blocks[-1].b + blocks[-1].size
            aligned = target[start:end]
            if len(aligned) > len(quoted) * 1.6:
                continue
            amounts, units, qualifiers, additional = _difference(quoted, aligned)
            statement_amounts, statement_units, _, _ = _difference(statement, target)
            typed_amount = str(row["value"]) + row["unit"] if row.get("value") is not None and row.get("unit") else ""
            typed_amounts, typed_units, _, _ = _difference(typed_amount, target)
            if amounts:
                relation = "amount_conflict"
            elif units:
                relation = "unit_conflict"
            elif qualifiers or additional:
                relation = "qualifier_conflict"
            elif quoted in target:
                relation = "literal_in_context"
            elif target in quoted:
                relation = "truncated_source"
            elif _grams(quoted) and len(_grams(quoted) & _grams(target))/len(_grams(quoted)) > .72 and support < .88:
                relation = "possible_reordering"
            else:
                relation = "excerpt_or_rephrasing"
            found.append({**sentence, "active_edition": sentence["page_number"] in active_pages,
                          "relation": relation, "support": round(support, 4), "lexical_votes": anchors,
                          "aligned_normalized_text": aligned, "subject_explicit": bool(owner and owner in target),
                          "conflicting_values": amounts, "conflicting_units": units,
                          "statement_conflicting_values": statement_amounts, "statement_conflicting_units": statement_units,
                          "typed_conflicting_values": typed_amounts, "typed_conflicting_units": typed_units,
                          "context_only_qualifiers": sorted(set(_QUALIFIER.findall(target)) -
                                                            set(_QUALIFIER.findall(aligned))),
                          "unmatched_quote_qualifiers": qualifiers, "source_only_qualifiers": additional})
        found.sort(key=lambda x: (-x["support"], -x["lexical_votes"], x["page_number"], x["source_unit"]))
        if not found:
            return {"outcome": "no_bounded_local_alignment", "eligible_anchor_units": len(rank)}
        best = found[0]
        peers = [hit for hit in found if best["support"] - hit["support"] < .08]
        outcome = "multiple_local_candidates" if len(peers) > 1 or len(rank) > _CAP else best["relation"]
        return {"outcome": outcome, "eligible_anchor_units": len(rank), "candidates": found,
                "alignment_budget_exhausted": len(rank) > _CAP}
