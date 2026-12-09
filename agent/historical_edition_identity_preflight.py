"""Read-only census of archived edition blocks with native report-identity anchors."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import date
import json
from pathlib import Path
import re
import unicodedata

import pymupdf

from agent.paths import local_path, sha256
from agent.raster_masthead_date import read_cover

ROOT = Path("tmp")
INPUT = ROOT / "historical-edition-blocked-v8.json"
OUTPUT = ROOT / "historical-edition-identity-preflight-raster-v1.json"
DATE = re.compile(r"(?<!\d)(20\d{2})\s*(?:年|[-/.])\s*(\d{1,2})\s*(?:月|[-/.])\s*(\d{1,2})(?:日)?(?![\d%])")
ISSUE = re.compile(r"(?:发布日期|报告日期|刊期|日期|发布)[:：]?")
TITLE = re.compile(r"日报|日评|快报|周报|周评|月报|月评|期货早报|晨报|早盘观察|早盘提示|早评|专题|研究报告|深度报告")
FOOTER = re.compile(r"(?<![\d/.])(?:第\s*)?(\d{1,3})\s*(?:/|／|页\s*共|of)\s*(\d{1,3})(?:\s*页)?(?![\d/.-])", re.I)
SHORT_FOOTER = re.compile(r"^\s*(?:第\s*(\d{1,3})\s*页|[-–—]\s*(\d{1,3})\s*[-–—])\s*$")
BODY = re.compile(r"截至|截止|当地时间|累计|同比|环比|上涨|下跌|报收|收盘|监测|统计|万吨|元/吨|美元|合约价格|数据来源")
CN = re.compile(r"[\u4e00-\u9fff]")


def clean(value):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", value)).strip("\ufeff")


def native_lines(page):
    width, height = page.rect.width, page.rect.height
    return [
        {"text": "".join(span["text"] for span in line["spans"]).strip(),
         "box": [round(value / (height if index % 2 else width), 6)
                 for index, value in enumerate(line["bbox"])]}
        for block in page.get_text("dict", flags=pymupdf.TEXTFLAGS_DICT & ~pymupdf.TEXT_PRESERVE_IMAGES)["blocks"]
        for line in block.get("lines", ())
        if line["bbox"][1] < 0.40 * height or line["bbox"][3] > 0.90 * height
    ]


def title_strings(lines, maximum=.34):
    values = {}
    for line in lines:
        if line["box"][1] >= maximum:
            continue
        value = clean(line["text"])
        value = re.sub(r"星期[一二三四五六日天]|周[一二三四五六日天]", "", DATE.sub("", value)).strip("：:|")
        if (
            4 <= len(value) <= 64 and len(CN.findall(value)) >= 4
            and TITLE.search(value) and not BODY.search(value) and not re.search(r"\d{4,}", value)
            and not re.fullmatch(r"(?:期货|市场|商品|每日|行业|期权|证券)?(?:研究|咨询|研发)?报告", value)
        ):
            values[value] = line
    return values


def dates_from_header(lines, maximum, titles):
    values = defaultdict(list)
    for line in lines:
        if line["box"][1] >= maximum:
            continue
        value = clean(line["text"])
        if BODY.search(value) or len(DATE.findall(value)) != 1:
            continue
        match = DATE.search(value)
        before, after = value[:match.start()], value[match.end():]
        residue = re.sub(r"星期[一二三四五六日天]|周[一二三四五六日天]|[（()）:：|]", "", before + after)
        simple = (not residue or ISSUE.fullmatch(residue)) and any(
            abs(line["box"][1] - title_line["box"][1]) <= .040
            for title_line in titles.values()
        )
        attached_title = any(
            title == residue or (len(title) >= 7 and residue.startswith(title))
            for title in titles
        )
        if not simple and not attached_title:
            continue
        try:
            stamp = date(*(int(part) for part in match.groups())).isoformat()
        except ValueError:
            continue
        values[stamp].append(line)
    return values


def footer_lines(lines, expected, length):
    marks = []
    for line in lines:
        if line["box"][3] <= .90:
            continue
        for m in FOOTER.finditer(line["text"]):
            page, total = map(int, m.groups())
            if page == expected and total == length:
                marks.append({"line": line, "kind": "fraction", "total": total,
                              "style": clean(line["text"][:m.start()]+line["text"][m.end():])})
        m = SHORT_FOOTER.fullmatch(line["text"])
        if m and int(m[1] or m[2]) == expected:
            marks.append({"line": line, "kind": "short", "total": None, "style": "第页" if m[1] else "--"})
    if len(marks) == 1:
        return marks[0]
    return None


def footer_signature(lines):
    return {
        text for line in lines if line["box"][3] >= .90
        if 6 <= len(text := clean(line["text"])) <= 95 and len(CN.findall(text)) >= 6
        and not BODY.search(text) and not DATE.search(text)
    }


def repeated_layout(cover_lines, target_lines, cover_titles, target_titles):
    header = set(cover_titles) & set(target_titles)
    return bool(header or footer_signature(cover_lines) & footer_signature(target_lines))


def pagination_proof(lines, stamps, issue, target, titles):
    count = len(lines)
    marks = [footer_lines(page, i, count) for i, page in enumerate(lines, 1)]
    if any(mark is None for mark in marks) or len({mark["kind"] for mark in marks}) != 1:
        return None
    target_mark = marks[target - 1]
    ymin = min(mark["line"]["box"][3] for mark in marks)
    ymax = max(mark["line"]["box"][3] for mark in marks)
    if ymax - ymin > .040:
        return None
    if any(set(values) - {issue} for values in stamps[1:]):
        return None
    if target_mark["kind"] == "short":
        if len({mark["style"] for mark in marks}) != 1 or not repeated_layout(
            lines[0], lines[target - 1], titles[0], titles[target - 1],
        ):
            return None
    return {"kind": "continuous_printed_pagination", "count": count,
            "markers": [mark["line"] for mark in marks], "page_number": target}


def inspect(pair):
    pdf_name, group = pair
    first = group[0]
    by_page = defaultdict(list)
    for item in group:
        by_page[item["page_number"]].append(item)
    result = []
    try:
        path = local_path(pdf_name)
        with pymupdf.open(path) as doc:
            if any(n < 2 or n > len(doc) for n in by_page):
                raise ValueError("Archived blocked page outside original PDF")
            lines = [native_lines(pg) for pg in doc]
            titles = list(map(title_strings, lines))
            top_titles = [titles[0], *(title_strings(slice_, .115) for slice_ in lines[1:])]
            stamps = [dates_from_header(page, .37 if i == 0 else .115, top_titles[i])
                      for i, page in enumerate(lines)]
            raster = None if stamps[0] else read_cover(doc[0])
            if raster:
                if sha256(path) != first["pdf_sha256"]:
                    raise ValueError("PDF checksum differs from frozen snapshot")
                title = raster["title"]
                title_line = {"text": title["text"], "box": title["bbox"]}
                titles[0][title["text"][:-1]] = title_line
                stamps[0][raster["date"]] = [title_line]
            possible = stamps[0]
            actual_digest = None
            issue = next(iter(possible)) if len(possible) == 1 else None
            for number, items in by_page.items():
                reason = "no_unique_cover_issue_and_title"
                proof = None
                target_stamps = stamps[number - 1]
                full_titles = {title for title in titles[0].keys() & top_titles[number - 1].keys() if len(title) >= 6}
                if any(item["reason"] == "historical_daily_compilation_tail" for item in items):
                    reason = "explicit_archived_older_edition_exclusion"
                elif issue and first.get("report_date") and first["report_date"] != issue:
                    reason = "cover_issue_conflicts_with_catalog"
                elif issue and titles[0]:
                    if set(target_stamps) - {issue}:
                        reason = "conflicting_dated_target_header"
                    elif issue in target_stamps and len(full_titles) == 1:
                        title = full_titles.pop()
                        proof = {"kind": "same_full_title_and_issue",
                                 "cover_title": titles[0][title], "page_title": top_titles[number - 1][title],
                                 "page_issue": target_stamps[issue]}
                    else:
                        proof = pagination_proof(lines, stamps, issue, number, titles)
                        reason = "no_exact_header_pair_or_continuous_pagination"
                if proof:
                    actual_digest = actual_digest or sha256(path)
                    if actual_digest != first["pdf_sha256"]:
                        raise ValueError("PDF checksum differs from frozen snapshot")
                    proof.update({"issue": issue, "cover_issue": possible[issue],
                                  "cover_titles": list(titles[0].values())})
                    reason = proof["kind"]
                result.append({"pdf_sha256": first["pdf_sha256"], "report": path.name, "page_number": number,
                               "items": [{"item_id": item["item_id"], "run_id": item["run_id"],
                                          "kind": item["kind"], "original_reason": item["reason"]} for item in items],
                               "disposition": reason, "proof": proof,
                               **({"printed_cover_issue": raster} if raster else {})})
    except (ValueError, RuntimeError, OSError) as error:
        return [{"pdf_sha256":first["pdf_sha256"],"report":Path(pdf_name).name,"page_number":number,
                 "items":[{"item_id":item["item_id"],"run_id":item["run_id"],"kind":item["kind"],
                           "original_reason":item["reason"]} for item in items],
                 "disposition":"source_error","error":str(error),"proof":None} for number,items in by_page.items()]
    return result


def main(source=INPUT, output=OUTPUT, worker_count=12):
    candidates = json.loads(source.read_text())
    reports = defaultdict(list)
    for item in candidates:
        reports[item["pdf_path"]].append(item)
    statuses = Counter()
    item_counts = Counter()
    records = []
    with ProcessPoolExecutor(max_workers=worker_count) as workers:
        for index, result in enumerate(workers.map(inspect, reports.items(), chunksize=8), 1):
            for row in result:
                statuses[row["disposition"]] += 1
                item_counts[row["disposition"]] += len(row["items"])
                records.append(row)
            if index % 500 == 0:
                print(index, dict(statuses), flush=True)
    print(len(reports), len(records), len(candidates), dict(statuses), dict(item_counts), flush=True)
    output.write_text(json.dumps({
        "scope": "v8 frozen blocked-item receipts", "reports": len(reports),
        "page_counts": dict(statuses), "item_counts": dict(item_counts), "records": records,
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--input", type=Path, default=INPUT)
    cli.add_argument("--output", type=Path, default=OUTPUT)
    cli.add_argument("--workers", type=int, default=12)
    arguments = cli.parse_args()
    main(arguments.input, arguments.output, arguments.workers)
