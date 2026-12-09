"""Check successive review archives against their worklists and the published field-level evidence."""
import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256 as hash_bytes
import json
import sqlite3
import zlib

from .independent_review_v10 import _hash
from .paths import local_path, read_json, relative, sha256, write_json


def _items(request):
    if _hash({k: v for k, v in request.items() if k != "request_sha256"}) != request["request_sha256"]:
        raise ValueError("Archived review request checksum differs")
    context = request["context"]
    pages = {page["page_number"]: page for page in context["pages"]}
    if len(pages) != len(context["pages"]):
        raise ValueError("Review request contains duplicate source pages")
    digest = context["source"]["pdf_sha256"]
    return {(digest, item["item_type"] + "s", key): (item, pages, request["version"])
            for key, item in context["items"].items()}


def _archive(folder):
    database = folder / "packets.sqlite"
    worklist = folder / "worklist.sqlite"
    summary, snapshot = read_json(folder / "summary.json"), read_json(folder / "snapshot.json")
    if (summary["blocked"] or sha256(database) != summary["sha256"] or sha256(worklist) != snapshot["sha256"]):
        raise ValueError("Incomplete or changed review archive")
    rows, versions = {}, Counter()
    with closing(sqlite3.connect(f"file:{worklist}?mode=ro", uri=True)) as work:
        captured = set(work.execute("SELECT pdf_sha,kind,iid FROM items"))
    with closing(sqlite3.connect(f"file:{database}?mode=ro", uri=True)) as db:
        for key, packed in db.execute("SELECT id,compressed_json FROM requests"):
            request = json.loads(zlib.decompress(packed))["request"]
            members = _items(request)
            if request["request_sha256"] != key or rows.keys() & members.keys():
                raise ValueError("Duplicate or misidentified review material")
            rows.update(members)
            versions[request["version"]] += 1
    if (rows.keys() != captured or len(rows) != summary["packet_items"] or sum(versions.values()) != summary["packets"]):
        raise ValueError("Review requests and frozen PostgreSQL worklist differ")
    return rows, versions, snapshot, summary


def _original_image(record, page, packet):
    if "option_volatility_reference_source" in record:
        return record["option_volatility_reference_source"]["original_render"]["sha256"]
    from . import regional_inventory_endpoints_review
    import pymupdf

    evidence = record.get(regional_inventory_endpoints_review.SOURCE_KEY)
    source_pdf = local_path(packet["pdf"])
    if (not evidence or evidence["original_pdf_sha256"] != packet["request"]["context"]["source"]["pdf_sha256"]
            or sha256(source_pdf) != evidence["original_pdf_sha256"] or evidence["delta"]["printed"] is not False):
        raise ValueError("Calculated inventory change lacks its original report")
    with pymupdf.open(source_pdf) as document:
        physical = document[page["page_number"] - 1]
        image = physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")
    return hash_bytes(image).hexdigest()


def audit(prior_release, release, selected_index):
    previous, _, _, prior_summary = _archive(prior_release / "review-final")
    current, versions, snapshot, summary = _archive(release / "review-final")
    prior_index = read_json(prior_release / "final-review-index.json")
    if prior_index["packets_sha256"] != prior_summary["sha256"] or prior_index["items"] != len(previous):
        raise ValueError("Previous archive differs from published index")
    selected = read_json(selected_index)
    if selected["source"] != "production_sql" or selected["errors"]:
        raise ValueError("Expected complete readback from production facts")
    added = {}
    review_versions = set()
    for entry in selected["requests"]:
        path = local_path(entry["path"])
        packet = read_json(path)
        request = packet["request"]
        members = _items(request)
        if (request["request_sha256"] != entry["id"] or sha256(path) != entry["sha256"]
                or members.keys() & added.keys() or {iid for _, _, iid in members} != set(entry["item_ids"])):
            raise ValueError("Selected request and published receipt differ")
        for record, pages, _ in members.values():
            page = pages[record["evidence"]["page_number"]]
            original = _original_image(record, page, packet)
            if page["image_sha256"] != original or sha256(local_path(packet["images"][str(page["page_number"])])) != original:
                raise ValueError("Selected page differs from its original PDF render")
        added.update(members)
        review_versions.add(request["version"])
    if (len(added) != selected["review_items"] or previous.keys() & added.keys()
            or current.keys() != previous.keys() | added.keys() or any(current[k] != v for k, v in added.items())):
        raise ValueError("Current requests do not match previous scope plus the selected facts")
    new_pages = {(digest, n, _hash(p)) for (digest, _, _), (_, pages, _) in added.items() for n, p in pages.items()}
    shared = 0
    for key, (item, pages, version) in previous.items():
        new_item, replacements, new_version = current[key]
        if new_item != item or pages.keys() != replacements.keys():
            raise ValueError("A previously pending item or its page membership changed")
        if pages == replacements and version == new_version:
            continue
        if new_version not in review_versions:
            raise ValueError("Unexpected review policy change on a previously pending item")
        for n, page in pages.items():
            replacement = replacements[n]
            if ((key[0], n, _hash(replacement)) not in new_pages
                    or {**page, "image_sha256": replacement["image_sha256"]} != replacement):
                raise ValueError("Changed review image is not the selected original scan of the same page")
        shared += 1
    selected_key = "selected_option_items" if review_versions == {"independent-review-v10.11"} else "selected_facts"
    result = {"archive": relative(release / "review-final"), "packets_sha256": summary["sha256"],
              "source_worklist_sha256": snapshot["sha256"], "snapshot": snapshot["transaction_at"],
              "items": len(current), "packets": summary["packets"], "request_versions": dict(versions),
              "original_page_images": summary["original_page_images"], "blocked": 0,
              "previous_packets_sha256": prior_summary["sha256"], "previous_items": len(previous),
              "previous_items_sharing_new_original_scan": shared, selected_key: len(added),
              "selected_production_index": relative(selected_index), "selected_index_sha256": sha256(selected_index),
              "model_calls": 0, "production_writes": 0, "independent_decisions": 0}
    write_json(release / "final-review-index.json", result)
    print(f"Confirmed {len(current)} review items, including {len(added)} new facts")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("previous_release")
    parser.add_argument("release")
    parser.add_argument("production_index")
    args = parser.parse_args()
    audit(local_path(args.previous_release, must_exist=False), local_path(args.release, must_exist=False),
          local_path(args.production_index))


if __name__ == "__main__":
    main()
