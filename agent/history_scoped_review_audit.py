"""Reconcile the full review worklist with each scoped production request."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256 as hash_bytes

import pymupdf

from agent.history_release_review_readback import _archive, _items
from agent.paths import local_path, read_json, relative, sha256, write_json
from agent.prepare import _encode_png_with_sha, _pixels


def render_original(packet, physical, number):
    selected = packet["request"]["context"]["items"]
    scans = [item["scanned_daily_comment_source"]["layout"]["original_render"]
             for item in selected.values()
             if item.get("scanned_daily_comment_source", {}).get("page_number") == number]
    charts = {iid for iid, item in selected.items()
              if item.get("position_outlook_grid_source", {}).get("page_number") == number}
    if charts:
        from agent.position_outlook_grid_review import _receipt

        bundle = read_json(local_path(packet["bundle"]))
        proofs = [_receipt(row)["source_proof"]["frozen_roi"] for row in bundle["views"] if row["item_id"] in charts]
        assert len(proofs) == len(charts) and all(proof == proofs[0] for proof in proofs)
        proof = proofs[0]
        dpi = proof["dpi"]
        image, digest, size = _encode_png_with_sha(_pixels(physical, dpi, [0, 0, 1, 1]), dpi)
        assert digest == proof["sha256"] and list(size) == proof["size"]
        return image
    if scans:
        assert all(scan == scans[0] for scan in scans)
        scan = scans[0]
        dpi = scan["dpi"]
        image, digest, size = _encode_png_with_sha(_pixels(physical, dpi), dpi)
        assert digest == scan["sha256"] and list(size) == scan["pixels"]
        return image
    return physical.get_pixmap(matrix=pymupdf.Matrix(1.5, 1.5), alpha=False).tobytes("png")


def scoped_source_index(path):
    source = read_json(path)
    if source["errors"]:
        raise ValueError(f"Scope packet index has errors: {path}")
    if source.get("source") == "production_sql":
        return source, {}
    if "source" in source or path.name != "production-review-packet-index.json":
        raise ValueError(f"Unrecognized production packet index: {path}")
    receipt_path = path.with_name("production-readback.json")
    receipt = read_json(receipt_path)
    records = {record["child_run"]: record for record in receipt["records"]}
    if (receipt["packet_index_sha256"] != sha256(path) or len(records) != receipt["reports"]
            or len(records) != source["reports"] or receipt["review_required"] != source["review_items"]
            or not all(record["idempotent"] and not record["needs_evidence"] for record in records.values())):
        raise ValueError(f"Packet index differs from its production readback: {path}")
    selected_by_run = {}
    normalized = []
    for ref in source["requests"]:
        run = ref["run_id"]
        record = records[run]
        members = selected_by_run.setdefault(run, set())
        if len(ref["items"]) != len(set(ref["items"])) or members.intersection(ref["items"]):
            raise ValueError(f"Duplicate source packet membership: {run}")
        members.update(ref["items"])
        normalized.append({"id": ref["request_sha256"], "path": ref["path"], "sha256": ref["sha256"],
                           "item_ids": ref["items"], "bundle_sha256": record["bundle_sha256"], "run": run,
                           "pdf_sha256": record["pdf_sha256"]})
    if (selected_by_run.keys() != records.keys() or any(
        selected_by_run[run] != {change["iid"] for change in record["changes"]}
        or len(selected_by_run[run]) != record["packet_ready"] for run, record in records.items()
    )):
        raise ValueError(f"Packet members differ from their production readback: {path}")
    return {**source, "requests": normalized}, {"linked_production_receipt_sha256": sha256(receipt_path)}


def main(previous, release, paths, permit_shared_pages=False):
    prior, _, _, previous_summary = _archive(previous / "review-final")
    latest, versions, snapshot, summary = _archive(release / "review-final")
    previous_index = read_json(previous / "final-review-index.json")
    assert previous_index["packets_sha256"] == previous_summary["sha256"] and previous_index["items"] == len(prior)
    selected = {}
    scoped = {}
    evidence = set()
    source_hashes = {}
    for path in paths:
        source, provenance = scoped_source_index(path)
        total = 0
        for receipt in source["requests"]:
            packet_path = local_path(receipt["path"])
            packet = read_json(packet_path)
            request = packet["request"]
            items = _items(request)
            assert not selected.keys() & items.keys()
            assert {k[2] for k in items} == set(receipt["item_ids"])
            assert request["request_sha256"] == receipt["id"] and sha256(packet_path) == receipt["sha256"]
            original = local_path(packet["pdf"])
            digest = request["context"]["source"]["pdf_sha256"]
            if "bundle_sha256" in receipt:
                from agent.luna_digest_v2_store import compute_run_id

                bundle = local_path(packet["bundle"])
                assert (sha256(bundle) == receipt["bundle_sha256"] and digest == receipt["pdf_sha256"]
                        and compute_run_id(read_json(bundle)) == receipt["run"])
            if original not in source_hashes:
                source_hashes[original] = sha256(original)
            assert source_hashes[original] == digest
            pages_to_render = []
            for page in request["context"]["pages"]:
                number, expected = page["page_number"], page["image_sha256"]
                assert sha256(local_path(packet["images"][str(number)])) == expected
                if (digest, number, expected) not in evidence:
                    pages_to_render.append((number, expected))
            if pages_to_render:
                with pymupdf.open(original) as document:
                    for number, expected in pages_to_render:
                        raw = render_original(packet, document[number - 1], number)
                        assert hash_bytes(raw).hexdigest() == expected
                        evidence.add((digest, number, expected))
            total += len(items)
            selected.update(items)
        assert total == source["review_items"]
        scoped[relative(path)] = {"sha256": sha256(path), "items": total, **provenance}
    assert not selected.keys() & prior.keys()
    assert latest.keys() == prior.keys() | selected.keys()
    scoped_versions = {version for _, _, version in selected.values()}
    scoped_pages = {(key[0], number) for key, (_, pages, _) in selected.items() for number in pages}
    prior_images = {(key[0], number, page["image_sha256"]) for key, (_, pages, _) in prior.items()
                    for number, page in pages.items()}
    prior_page_versions = {(key[0], number, page["image_sha256"], version)
                           for key, (_, pages, version) in prior.items()
                           for number, page in pages.items()}
    old_updates = []
    new_updates = []
    new_version_updates = []
    for key, (item, pages, version) in selected.items():
        after, new_pages, new_version = latest[key]
        assert item == after and pages.keys() == new_pages.keys()
        if version != new_version:
            assert permit_shared_pages and all(
                (key[0], number, page["image_sha256"], new_version) in prior_page_versions
                for number, page in new_pages.items()
            ), (key, version, new_version)
            new_version_updates.append({"pdf_sha256": key[0], "item_id": key[2],
                                        "selected": version, "existing_original": new_version})
        for number, page in pages.items():
            if page == new_pages[number]:
                continue
            replacement = new_pages[number]["image_sha256"]
            assert permit_shared_pages and (key[0], number, replacement) in prior_images
            assert {**page, "image_sha256": replacement} == new_pages[number]
            new_updates.append({"pdf_sha256": key[0], "item_id": key[2], "page_number": number,
                                "selected_image": page["image_sha256"], "existing_original_image": replacement})
    for key, (item, pages, version) in prior.items():
        after, new_pages, new_version = latest[key]
        assert item == after and pages == new_pages
        if version != new_version:
            assert permit_shared_pages and new_version in scoped_versions
            assert all((key[0], number) in scoped_pages for number in pages)
            old_updates.append({"pdf_sha256": key[0], "item_id": key[2], "from": version, "to": new_version})
    write_json(release / "final-review-index.json", {"archive": relative(release / "review-final"),
        "packets_sha256": summary["sha256"], "source_worklist_sha256": snapshot["sha256"],
        "snapshot": snapshot["transaction_at"], "items": len(latest), "packets": summary["packets"],
        "request_versions": dict(versions), "original_page_images": summary["original_page_images"],
        "blocked": summary["blocked"], "previous_packets_sha256": previous_summary["sha256"],
        "previous_items": len(prior), "selected_items_by_type": dict(Counter(key[1] for key in selected)),
        "selected_original_page_images": len(evidence),
        "production_indexes": scoped, "existing_item_packet_version_changes": old_updates,
        "selected_item_prior_original_images_reused": new_updates,
        "selected_item_prior_packet_versions_reused": new_version_updates,
        "model_calls": 0, "production_writes": 0, "independent_decisions": 0})
    print(len(latest), len(selected), len(evidence), flush=True)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("previous", type=lambda path: local_path(path, must_exist=False))
    p.add_argument("release", type=lambda path: local_path(path, must_exist=False))
    p.add_argument("indexes", type=local_path, nargs="*")
    p.add_argument("--permit-shared-pages", action="store_true")
    a = p.parse_args()
    main(a.previous, a.release, a.indexes, a.permit_shared_pages)
