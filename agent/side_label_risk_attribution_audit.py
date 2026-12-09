"""Audit report-level signatures for side-label risks with unresolved attribution."""

import argparse
import re
from collections import Counter
from pathlib import Path

import pymupdf

from .historical_quote_claim_identity import _stage_outputs
from .historical_reported_physical_side import _receipt
from .historical_view_fields import _text
from .luna_digest_v2_store import compute_run_id
from .numbered_risk_product_scope import _paper_lines
from .paths import ROOT, local_path, read_json, sha256, write_json
from .side_label_risk_scope import _product

LEGACY_VERSION = "side-label-risk-attribution-audit-v1"
VERSION = "side-label-risk-attribution-audit-v2"
_PERSON = r"(?:[\u4e00-\u9fff]{2,4})"
_SIGNED = re.compile(rf"(?P<institute>[^·：:]{{2,18}}研究所)[·•](?P<person>{_PERSON})")
_DATE = r"20\d\d[-./]\d{1,2}[-./]\d{1,2}"
_TEAM = re.compile(rf"(?P<team>[^：:]{{2,20}}研究所[^：:]{{2,10}}(?:策略组|研究组))(?P<date>{_DATE})?")
_CONSULT = re.compile(r"(?:投资咨询从业资格号|投资咨询证号)[:：]Z\d{7,9}")
_ROLE = re.compile(r"(?:作者|分析师|联系人|研究助理|审核|复核)[:：](?P<name>[\u4e00-\u9fff]{0,4})")


def _vertical(before, after, *, gap=.09):
    a, b = before["bbox"], after["bbox"]
    return abs(a[0] - b[0]) <= .005 and 0 <= b[1] - a[3] <= gap


def _personal_declaration(lines, index):
    """Recognize a signed report which explicitly disclaims the firm's opinion."""
    section = lines[index:index + 4]
    if len(section) != 4 or section[-1]["text"] != "免责声明":
        return None
    if not all(_vertical(before, after, gap=.025) for before, after in zip(section, section[1:])):
        return None
    body = section[1]["text"] + section[2]["text"]
    if not body.startswith("作者具有中国期货业协会授予的期货投资咨询执业资格"):
        return None
    declaration = ("。本报告仅反映作者的不同设想、见解及分析方法。"
                   "本报告所载的观点并不代表本公司或任何其附属或联营公司的立场，特此声明。")
    return section[1:3] if body.endswith(declaration) else None


def _signed_cover(cover, paper, target, version):
    signatures = [(line, match) for line in cover if (match := _SIGNED.fullmatch(line["text"]))]
    credentials = [line for line in cover if _CONSULT.fullmatch(line["text"])]
    if len(signatures) != 1 or len(credentials) != 1 or any(_ROLE.match(line["text"]) for line in cover):
        return None
    (line, match), = signatures
    credential, = credentials
    headings = [item for item in cover if item["bbox"][3] < line["bbox"][1] and _product(item["text"])]
    products = {_product(item["text"]) for item in headings}
    if len(headings) != len(products) or target not in products or not _vertical(line, credential):
        return None
    declarations = []
    for number, lines in enumerate(paper[1:], start=2):
        for i, item in enumerate(lines[:-1]):
            if item["text"] != "分析师声明":
                continue
            clause = lines[i + 1]
            if version == LEGACY_VERSION:
                attributed = "反映了作者的研究观点" in clause["text"]
            else:
                heading_height = item["bbox"][3] - item["bbox"][1]
                attributed = (_vertical(item, clause, gap=1.5 * heading_height)
                              and clause["text"].startswith("作者具有中国期货业协会授予的期货投资咨询执业资格")
                              and "，本报告清晰准确地反映了作者的研究观点，" in clause["text"])
            if attributed:
                declarations.append({"page_number": number, "heading": item, "author_clause": clause})
            elif version == VERSION and (clauses := _personal_declaration(lines, i)):
                declarations.append({"page_number": number, "heading": item, "author_and_institution_lines": clauses})
    if len(declarations) != 1:
        return None
    return {"scope": "signed_report", "page_number": 1, "signature": line, "analyst": match["person"],
            "institute": match["institute"], "credential": credential,
            "product_headings": headings, "declaration": declarations[0]}


def _role_column(cover, label):
    a = label["bbox"]
    possibilities = []
    for line in cover:
        b = line["bbox"]
        if (not re.fullmatch(_PERSON, line["text"]) or not .005 < b[0] - a[2] < .08
                or not 0 <= a[1] - b[1] <= .05):
            continue
        qualifications = [item for item in cover if _CONSULT.fullmatch(item["text"])
                          and _vertical(line, item, gap=.06)]
        if len(qualifications) == 1:
            possibilities.append({"label": label, "name": line, "credential": qualifications[0]})
    return possibilities[0] if len(possibilities) == 1 else None


def _team_cover(cover, paper, target):
    teams = [(line, match) for line in cover if (match := _TEAM.fullmatch(line["text"]))]
    analyst_labels = [line for line in cover if line["text"] == "分析师："]
    contact_labels = [line for line in cover if line["text"] == "联系人："]
    if (len(teams) != 1 or len(analyst_labels) != 1 or len(contact_labels) != 1
            or len([line for line in cover if _ROLE.match(line["text"])]) != 2):
        return None
    (team_line, team_match), = teams
    date_anchor = team_line
    if not team_match["date"]:
        box = team_line["bbox"]
        dates = [line for line in cover if re.fullmatch(_DATE, line["text"])
                 and 0 <= line["bbox"][0] - box[2] <= .16 and abs(line["bbox"][1] - box[1]) <= .005]
        if len(dates) != 1:
            return None
        date_anchor, = dates
    analyst = _role_column(cover, analyst_labels[0])
    contact = _role_column(cover, contact_labels[0])
    if (not analyst or not contact or analyst["name"] == contact["name"]
            or not team_line["bbox"][3] < min(analyst["label"]["bbox"][1], contact["label"]["bbox"][1])):
        return None
    headings = [{"page_number": number, **line} for number, lines in enumerate(paper[1:], start=2)
                for line in lines if line["bbox"][1] < .09 and _product(line["text"])]
    products = {_product(line["text"]) for line in headings}
    if target not in products or len(products) < 2:
        return None
    return {"scope": "team_report", "page_number": 1, "signature": team_line, "team": team_match["team"],
            "date_anchor": date_anchor, "analyst": analyst, "contact": contact, "product_headings": headings}


def classify(attribution, target, number, paper, *, version=VERSION):
    """Classify report-level evidence without changing or admitting a risk claim."""
    if version not in (LEGACY_VERSION, VERSION):
        raise ValueError("Unsupported report signature audit version")
    if not paper or not all(paper) or not 1 < number <= len(paper):
        return "native_page_coverage_incomplete", None
    cover = paper[0]
    if any(_ROLE.match(line["text"]) or _SIGNED.fullmatch(line["text"])
           for lines in paper[1:] for line in lines):
        return "other_signature_or_role_present", None
    if not any(_product(line["text"]) == target and line["bbox"][1] < .09 for line in paper[number - 1]):
        return "risk_title_unproved", None
    label = _text(attribution)
    if proof := _signed_cover(cover, paper, target, version):
        if label in {proof["analyst"], proof["signature"]["text"]}:
            return "matches_unique_report_signatory", proof
        if version == VERSION and label:
            credits = [line for line in paper[number - 1] if line["bbox"][1] > .75
                       and line["text"] in {"资料来源：" + label, "数据来源：" + label}]
            if len(credits) == 1:
                proof["matching_page_source_credit"] = {"page_number": number, **credits[0]}
        return "signed_report_with_institutional_or_other_attribution", proof
    if proof := _team_cover(cover, paper, target):
        if label == proof["contact"]["name"]["text"]:
            return "contact_is_not_analyst", proof
        if label == proof["analyst"]["name"]["text"]:
            return "team_report_analyst_without_section_signature", proof
        if label == proof["team"]:
            return "matches_collective_report_signature", proof
        return "team_report_with_truncated_or_other_attribution", proof
    return "layout_unproved", None


def audit(census, *, version=VERSION):
    entries = []
    for row in census["entries"]:
        if row["status"] != "proved" or not row.get("attribution_name"):
            continue
        parent_path, route_path = local_path(row["bundle_path"]), local_path(row["route_path"])
        parent = read_json(parent_path)
        pdf = local_path(parent["pdf_path"])
        iid, number, source_hash = row["item_id"], row["page_number"], row["pdf_sha256"]
        if (sha256(parent_path) != row["bundle_sha256"] or compute_run_id(parent) != row["run_id"]
                or sha256(route_path) != row["route_sha256"] or sha256(pdf) != source_hash):
            raise ValueError("Archive identity differs from the risk census")
        original, = (view for view in parent["views"] if view["item_id"] == iid)
        stages = _stage_outputs(route_path, source_hash, {iid})
        if _receipt(stages.get(iid, ()), original) != row["receipt"]:
            raise ValueError("Original extraction receipt differs from the risk census")
        with pymupdf.open(pdf) as document:
            paper = [_paper_lines(p) for p in document]
        result, proof = classify(original["attribution_name"], row["target_product"], number, paper, version=version)
        entries.append({**row, "attribution_result": result, "report_byline_proof": proof,
                        "scanned_native_pages": len(paper), "admission": False})
    return {"version": version, "counts": dict(Counter(row["attribution_result"] for row in entries)),
            "entries": entries, "model_calls": 0, "ocr": 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("census", type=Path)
    parser.add_argument("--version", choices=(LEGACY_VERSION, VERSION), default=VERSION)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    out = args.out.resolve()
    if not out.is_relative_to(ROOT.resolve()):
        parser.error("Output must be inside the physical project root")
    result = audit(read_json(local_path(args.census)), version=args.version)
    write_json(out, {**result, "census_sha256": sha256(local_path(args.census))})
    print(result["counts"], sha256(out))


if __name__ == "__main__":
    main()
