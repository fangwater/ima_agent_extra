"""Reject a stale admission correction when new reviews appeared after screening."""

from .historical_scoped_patch_review import _scope_sources
from .paths import ROOT, local_path, read_json, sha256


def check_live_scope(conn, meta, parent, *, lock):
    pdf = meta["pdf_sha256"]
    scope_path = local_path(meta["scope_path"])
    if sha256(scope_path) != meta["scope_sha256"]:
        raise ValueError("Frozen scoped patch review scope changed before publication")
    scope = read_json(scope_path)
    known = {local_path(ref["path"]):ref for ref in scope["registered_bundles"]}
    known_runs = {(ref["run_id"], path) for path, ref in known.items()}
    for row in conn.execute("SELECT run_id, bundle_path FROM ima_reports.digest_v2_runs WHERE pdf_sha256=%s", (pdf,)):
        if (row["run_id"], local_path(row["bundle_path"])) not in known_runs:
            raise ValueError("A new report run requires the scoped patch selection to be screened again")
    # A detached run can have a signed review even when it has never been imported.
    roots = (ROOT / "data/digest_v2", ROOT / "data/digest_v2/daily")
    for base in roots:
        if not base.is_dir():
            continue
        for jobs in base.iterdir():
            if jobs.name.startswith(("luna-digest-v2", "digest-v2-")):
                other = jobs / pdf
                if (other / "bundle.json" not in known
                        and ((other / "bundle.json").is_file() or any(other.glob("stages/review-batch-*")))):
                    raise ValueError("A new alternate run requires the scoped patch selection to be screened again")
    for path, ref in known.items():
        if sorted(p.name for p in path.parent.glob("stages/review-batch-*")) != ref["ordinary_stages"]:
            raise ValueError("The report has additional or missing review stages since historical screening")
    if lock:
        conn.execute("LOCK TABLE ima_reports.analysis_reviews IN SHARE MODE")
    operators = {row["entity_id"] for row in conn.execute("SELECT DISTINCT entity_id FROM ima_reports.analysis_reviews")}
    if operators - set(scope["operator_target_ids"]):
        previous = {proof["original_item_id"] for proof in meta["proofs"].values()}
        if previous & operators:
            raise ValueError("The original patched claim has a newer operator decision")
        _scope_sources({**scope, "operator_target_ids": sorted(operators)}, pdf,
                       local_path(meta["parent_bundle"]), parent, set(meta["item_ids"]))
