"""Prove a single author signed a priced or physical opinion in its original product section."""

import re

import pymupdf

from .cached_view_evidence import load_cached_view_pages
from .historical_character_quote_binding import OriginalCharacterIndex
from .historical_direction_origin import audit_report
from .historical_edition_identity_preflight import dates_from_header, native_lines, title_strings
from .historical_view_fields import _proof
from .history_claim_projection import _archived_route
from .luna_digest_v2_labels import _clean_person_name, compute_view_score
from .luna_digest_v2_router import normalize_binding_text as text
from .luna_digest_v2_store import compute_run_id
from .paths import local_path, read_json, relative, sanitize_pg_value, sha256
from .prepare import _bbox
from .price_read_protection import price_evidence_hold
from .section_bylines import TAIL_VERSION as VERSION, _HEADER, _SIGNATURE, _SINGLE
from .view_driver_cells import _ROW_TARGETS

_OPINION = {"【策略观点】", "【观点总结】", "【市场观点】", "【策略建议】", "【观点】"}
_UNASSIGNED = {"", "unknown", "未知"}
_QUOTED_SOURCE = re.compile(r"^(?:据|资料来源|数据来源|转引|据悉|报告称|市场传言|\d*[:：])")
_NATIVE_FLAGS = pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES
_PENDING = {"needs_code_repair", "review_required", "needs_revision"}
_NATIVES = {"native_block", "native_adjacent_blocks", "native_multi_blocks"}
_ARCHIVE_FIELDS = (
    "item_id", "kind", "stance_type", "page_number", "target_product",
    "quote", "statement", "evidence", "review_status", "review_reason",
    "attribution_kind", "attribution_name", "diagnostics", "price_direction", "price_implication",
)


def eligible(row):
    evidence = row.get("evidence") or {}
    return (row.get("review_status") in _PENDING and row.get("attribution_kind") == "author"
            and not row.get("section_byline_v1") and row.get("report_date")
            and _surface_target(row.get("target_product") or "") is not None
            and evidence.get("page_number") == row.get("page_number")
            and evidence.get("source_kind") in _NATIVES and bool(evidence.get("bboxes")))


def _surface_target(value):
    return _ROW_TARGETS.get(text(value).casefold()) or {"股指":"股指期货","国债":"国债期货"}.get(text(value))


def _physical(page):
    lines=[]
    for block in page.get_text('dict',flags=_NATIVE_FLAGS)['blocks']:
        for ln in block.get('lines',()):
            label=text(''.join(span['text'] for span in ln['spans']))
            if label:
                lines.append({'text':label,'bbox':_bbox(ln['bbox'],page),'page':page.number+1})
    return sorted(lines,key=lambda line:(line['bbox'][1],line['bbox'][0]))


def _geometry_sections(doc):
    sections=[]
    current=None
    previous=None
    for page in doc:
        for line in _physical(page):
            label=line['text']
            box=line['bbox']
            if box[1]<.07 or box[3]>.925:
                continue
            if label in _HEADER:
                same_header=(previous and previous['page']==line['page']
                             and 0<box[1]-previous['bbox'][3]<.065
                             and abs(box[0]-previous['bbox'][0])<.018)
                product=_surface_target(previous['text']) if same_header else None
                current={'product':product,'heading':previous,'first_label':line,'opinion_label':None,
                         'opinion_lines':[]} if product else None
            elif _SIGNATURE.match(label):
                m=_SINGLE.fullmatch(label)
                if current and m and current['opinion_lines'] and _clean_person_name(m[1])==m[1]:
                    last=current['opinion_lines'][-1]
                    if (last['page']==line['page'] and 0<=box[1]-last['bbox'][3]<.04
                            and abs(box[0]-current['first_label']['bbox'][0])<.018):
                        sections.append({**current,'name':m[1],'cert':m[2],'signature':line})
                current=None
            elif current and label in _OPINION:
                current['opinion_label']=line
                current['opinion_lines']=[]
            elif current and current['opinion_label']:
                current['opinion_lines'].append(line)
            previous=line
    return sections


def _issue(doc,section,claim,day):
    nset={1,section['heading']['page'],section['opinion_label']['page'],section['signature']['page'],claim}
    header={}
    for n in sorted(nset):
        lines=native_lines(doc[n-1])
        maximum=.21 if n==1 else .10
        titles=title_strings(lines,maximum)
        dates=dates_from_header(lines,maximum,titles)
        if set(dates)!={day} or len(dates[day])!=1:
            return None
        header[n]=(titles,dates[day][0])
    shared=set.intersection(*(set(t) for t,_ in header.values()))
    if len(shared)!=1:
        return None
    title,=shared
    return {str(n):{'title':title,'title_box':t[title]['box'],'issue_text':d['text'],'issue_box':d['box']} for n,(t,d) in header.items()}


def prove_pdf_sections(doc, rows):
    byline_sections=_geometry_sections(doc)
    prelim=[]
    for v in rows:
        q=text(v['quote'])
        if len(q)<12 or _QUOTED_SOURCE.match(q) or q not in text(v['evidence'].get('matched_text') or ''):
            continue
        n=v['page_number']
        matches=[]
        for s in byline_sections:
            if s['product']!=_surface_target(v['target_product']) or not s['opinion_label']['page']<=n<=s['signature']['page']:
                continue
            named=text(v['attribution_name'] or '')
            if named not in _UNASSIGNED|{s['name'],v['institution'],(v['institution'] or '')+'研究院',(v['institution'] or '')+'研究所'}:
                continue
            body=[line for line in s['opinion_lines'] if line['page']==n]
            bodytext=''.join(line['text'] for line in body)
            if bodytext.count(q)!=1:
                continue
            stamp=_issue(doc,s,n,v['report_date'])
            if stamp:
                matches.append((s,body,stamp))
        if len(matches)==1:
            prelim.append((v,*matches[0]))
    if not prelim:
        return []
    idx=OriginalCharacterIndex(doc)
    complete=[]
    for v,s,body,issue in prelim:
        located=idx.locate(v['quote'],{v['page_number']})
        if located['outcome']!='original_character_location':
            continue
        physical=located['evidence']
        if text(physical['matched_text'])!=text(v['quote']):
            continue
        covered=lambda outer,inner: all(outer[i]-.0009<=inner[i] for i in (0,1)) and all(inner[i]<=outer[i]+.0009 for i in (2,3))
        if any(not any(covered(archived,box) for archived in v['evidence']['bboxes']) for box in physical['bboxes']):
            continue
        if any(not any(covered(line['bbox'],box) for line in body) for box in physical['bboxes']):
            continue
        complete.append((v,{k:val for k,val in s.items() if k!='opinion_lines'},issue,physical))
    return complete


def _scope_record(row, section, issue, physical, trace, source, archived_view):
    annotation = {
        "version": VERSION, "name": section["name"], "cert": section["cert"], "product": section["product"],
        "signature_page": section["signature"]["page"], "signature": section["signature"]["text"],
        "signature_bbox": section["signature"]["bbox"], "heading_page": section["heading"]["page"],
        "pdf_sha256": row["pdf_sha256"], "printed_issue": row["report_date"],
    }
    result = {**archived_view, "section_byline_v1": annotation}
    if (compute_view_score(result) != compute_view_score(archived_view)
            or price_evidence_hold(result) != price_evidence_hold(archived_view)):
        raise ValueError("Section annotation would affect price evidence or score")
    return {
        "run_id": row["run_id"], "pdf_sha256": row["pdf_sha256"], "item_id": row["item_id"],
        "report_date": row["report_date"], "institution": row["institution"], "before": {k: row.get(k) for k in _ARCHIVE_FIELDS},
        "annotation": annotation, "source": source, "section": section, "physical_quote": physical,
        "printed_issue": issue, "extraction_receipt": trace, "effective_price_hold": price_evidence_hold(archived_view),
        "view_score": compute_view_score(archived_view)[0], "review_status": row["review_status"],
    }


def prove_archived_report(rows):
    """Return a replayable section-only annotation, with no change to the parent bundle."""
    rows = [row for row in rows if eligible(row)]
    if not rows:
        return []
    first = rows[0]
    report_keys = ("run_id", "pdf_sha256", "pdf_path", "bundle_path", "report_date")
    if any(row[k] != first[k] for row in rows for k in report_keys):
        raise ValueError("Section signer evidence spans different reports or dates")
    pdf = local_path(first["pdf_path"])
    with pymupdf.open(pdf) as doc:
        candidate_pages = {page for row in rows for page in
                           range(max(1, row["page_number"] - 1), min(len(doc), row["page_number"] + 1) + 1)}
        if not any(_SIGNATURE.match(line.strip()) for page in candidate_pages
                   for line in doc[page - 1].get_text().splitlines()):
            return []
        proved = prove_pdf_sections(doc, rows)
    if not proved:
        return []
    digest = sha256(pdf)
    path = local_path(first["bundle_path"])
    parent = read_json(path)
    if digest != first["pdf_sha256"] or parent["pdf_sha256"] != digest or compute_run_id(parent) != first["run_id"]:
        raise ValueError("Section signer parent or original PDF differs")
    archived = _archived_route(path, parent)
    if not archived:
        return []
    route_path, route, route_sha = archived
    skipped = {s["page_number"] for artifact in (parent, route) for s in artifact.get("skipped_pages", ())}
    pages = load_cached_view_pages(route_path, digest, page_numbers={v["page_number"] for v, *_ in proved})
    selected = []
    for row, section, issue, physical in proved:
        page = row["page_number"]
        if skipped & {page, section["signature"]["page"], section["heading"]["page"]}:
            continue
        if page in pages and _proof(row, pages[page], row["evidence"]):
            selected.append((row, section, issue, physical))
    if not selected:
        return []
    archived_views = {v["item_id"]: v for v in parent["views"]}
    traces = {entry["item_id"]: entry for entry in audit_report(
        [{**v, "source_kind": v["evidence"]["source_kind"]} for v, *_ in selected]
    )}
    source = {"pdf_path": relative(pdf), "bundle_path": relative(path), "bundle_sha256": sha256(path),
              "route_path": relative(route_path), "route_sha256": route_sha}
    results = []
    for view, section, issue, physical in selected:
        iid = view["item_id"]
        original = archived_views[iid]
        if any(sanitize_pg_value(original.get(key)) != view.get(key) for key in _ARCHIVE_FIELDS):
            raise ValueError("Section signer inputs differ between the latest report and archived claim")
        record = traces[iid]
        if (record["stage_errors"] or len(record["matches"]) != 1
                or any(set(fields) & {"target_product", "quote"} for fields in record["matches"][0]["changed_fields"].values())):
            continue
        results.append(_scope_record(view, section, issue, physical, record["matches"][0], source, original))
    return results


def read_protection_ready(conn):
    row = conn.execute(
        """SELECT pg_get_viewdef(to_regclass('ima_reports.digest_v2_analyst_credits'), true) AS definition"""
    ).fetchone()
    return bool(row and VERSION in (row["definition"] or ""))


def from_ordinary_bundle(path, bundle, run_id, report_date, institution):
    """Use the same source proof on a frozen fresh-run archive before SQL publication."""
    rows = [{**row, "report_date": report_date, "institution": institution, "run_id": run_id,
             "pdf_sha256": bundle["pdf_sha256"], "pdf_path": bundle["pdf_path"], "bundle_path": relative(path)}
            for row in bundle["views"]]
    return {record["item_id"]: record["annotation"] for record in prove_archived_report(rows)}
