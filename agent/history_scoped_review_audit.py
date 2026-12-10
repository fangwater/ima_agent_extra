"""Reconcile the full review worklist with each scoped production request."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256 as hash_bytes
from pathlib import Path
import re
import subprocess

import pymupdf

from agent.history_release_review_readback import _archive, _items
from agent.paths import ROOT, local_path, read_json, relative, sha256, write_json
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


def dependency_refresh(path):
    if path is None:
        return None
    proof = read_json(path)
    before, after = (proof[key] for key in ("before_commit", "after_commit"))
    names = proof["files"]
    if (before == after or not all(re.fullmatch(r"[0-9a-f]{40}", commit) for commit in (before, after))
            or not names or len(names) != len(set(names))
            or any(Path(name).name != name or Path(name).suffix != ".py" for name in names)
            or proof["scope_key"] != "product_scope_source" or proof["expected_items"] < 1):
        raise ValueError(f"Invalid review dependency refresh proof: {path}")
    changes = {}
    for name in names:
        digests = []
        for commit in (before, after):
            data = subprocess.run(["git", "show", f"{commit}:agent/{name}"], cwd=ROOT,
                                  check=True, capture_output=True).stdout
            digests.append(hash_bytes(data).hexdigest())
        if digests[0] == digests[1]:
            raise ValueError(f"Refresh proof names unchanged dependency: {name}")
        if sha256(ROOT / "agent" / name) != digests[1]:
            raise ValueError(f"Running review dependency differs from approved revision: {name}")
        changes[name] = digests
    from agent.history_release_replays import _check_bundle

    source = local_path(proof["source_manifest"])
    if sha256(source) != proof["source_manifest_sha256"]:
        raise ValueError("Refresh source manifest differs")
    runs = read_json(source)["runs"]
    items = {(entry["pdf_sha256"], "views", iid) for entry in runs for iid in entry["item_ids"]}
    if len(items) != proof["expected_items"]:
        raise ValueError("Refresh source manifest does not cover the pinned count")
    for entry in runs:
        _check_bundle({**entry, "run_id": entry["child_run"]})
    return {**proof, "changes": changes, "sha256": sha256(path), "replayed_reports": len(runs)}, items


def exact_dependency_refresh(item, after, proof):
    if not proof:
        return False
    key = proof["scope_key"]
    scope = item.get(key)
    if not scope:
        return False
    previous = scope.get("rule_sha256", {})
    if any(previous.get(name) != digests[0] for name, digests in proof["changes"].items()):
        return False
    refreshed = {**previous, **{name: digests[1] for name, digests in proof["changes"].items()}}
    return after == {**item, key: {**scope, "rule_sha256": refreshed}}


def main(previous, release, paths, permit_shared_pages=False, dependency_refresh_path=None):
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
    dependencies, expected_refresh = dependency_refresh(dependency_refresh_path) or (None, set())
    refreshed_items = set()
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
        assert pages == new_pages
        if item != after:
            assert key in expected_refresh and exact_dependency_refresh(item, after, dependencies), key
            assert version == new_version
            refreshed_items.add(key)
        if version != new_version:
            assert permit_shared_pages and new_version in scoped_versions
            assert all((key[0], number) in scoped_pages for number in pages)
            old_updates.append({"pdf_sha256": key[0], "item_id": key[2], "from": version, "to": new_version})
    if refreshed_items != expected_refresh:
        raise ValueError("Review dependency refresh did not cover the exact replayed items")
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
        **({"dependency_refresh": {**dependencies, "items": len(refreshed_items)}} if dependencies else {}),
        "model_calls": 0, "production_writes": 0, "independent_decisions": 0})
    print(len(latest), len(selected), len(evidence), flush=True)


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("previous", type=lambda path: local_path(path, must_exist=False))
    p.add_argument("release", type=lambda path: local_path(path, must_exist=False))
    p.add_argument("indexes", type=local_path, nargs="*")
    p.add_argument("--permit-shared-pages", action="store_true")
    p.add_argument("--dependency-refresh", type=local_path)
    a = p.parse_args()
    main(a.previous, a.release, a.indexes, a.permit_shared_pages, a.dependency_refresh)
