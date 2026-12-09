from copy import deepcopy
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
import time
import unittest

from agent.independent_review_v10 import (
    SCHEMA_NAME, output_schema, prepare_review, source_dependencies, validate_review,
)
from agent.luna_digest_v2_contract import page_extraction_schema
from agent.models import ModelOutputError, _strict_schema
from agent.paths import ROOT
from agent.rust_transport import _unix_json_request, rust_transport_health, structured_rust_http


def _rows():
    schema = page_extraction_schema()["properties"]
    fact = dict.fromkeys(schema["facts"]["items"]["required"])
    fact.update(
        kind="observed", subject="铁矿石", metric="库存", metric_category="inventory",
        raw_value_text="10", value="10", unit="万吨", measure_type="level",
        comparison_kind="unknown", source_role="unknown",
        statement="铁矿石库存10万吨。", quote="铁矿石库存10万吨。",
    )
    view = dict.fromkeys(schema["views"]["items"]["required"])
    view.update(
        kind="viewpoint", target_product="铁矿石", stance_type="fundamental_driver", subject="铁矿石需求",
        topic_slot="demand", metric_direction="up", price_implication="unknown", conviction="unknown",
        strategy_action="none", direction="up", price_level="unknown", horizon_bucket="unspecified",
        assertion_role="forecast_or_view", attribution_kind="author", driver_tags=[],
        statement="铁矿石需求有望回升。", quote="铁矿石需求有望回升。",
    )
    rows = []
    for kind, fields in (("fact", fact), ("view", view)):
        rows.append({**fields, "item_type": kind, "item_id": kind + "-1", "page_number": 3,
                     "review_status": "review_required", "diagnostics": [], "evidence": {
                         "page_number": 3, "source_kind": "native_block",
                         "block_ids": ["p3-" + kind],
                         "matched_text": fields["quote"], "bboxes": [[0.1, 0.2, 0.4, 0.3]],
                     }})
    return rows


def _request(rows=None, pages=None):
    return prepare_review(
        _rows() if rows is None else rows,
        [{"page_number": 3, "text": "铁矿石库存10万吨。铁矿石需求有望回升。库存同比仍偏低。"}] if pages is None else pages,
        dependencies={"pdf_sha256": "1" * 64, "route_sha256": "2" * 64, "parent_bundle_sha256": "3" * 64,
                      "rule_sha256": {"projection": "4" * 64}},
        reviewer="gpt-6-luna",
    )


def _response():
    return {
        "decisions": {
            "fact-1": {"decision": "needs_revision", "reason": "比较口径应重审。", "revision_fields": ["comparison_basis_text"]},
            "view-1": {"decision": "verified", "reason": "证据指出需求有望回升。", "revision_fields": []},
        },
        "omissions": [{"item_type": "fact", "page_number": 3, "subject": "库存",
                       "quote": "库存同比仍偏低。", "reason": "段落另有库存同比描述。"}],
    }


def _validate(request, response):
    return validate_review(request, json.dumps(response), expected_request_sha256=request["request_sha256"])


class IndependentReviewV10Test(unittest.TestCase):
    def test_closed_contract_and_exact_full_extraction_fields(self):
        request = _request()
        _strict_schema(request["schema"])
        for row in _rows():
            item = request["context"]["items"][row["item_id"]]
            group = row["item_type"] + "s"
            expected = set(page_extraction_schema()["properties"][group]["items"]["required"])
            self.assertEqual(set(item["extraction"]), expected)
            self.assertEqual(item["evidence"]["bboxes"], row["evidence"]["bboxes"])
            self.assertEqual(item["evidence"]["block_ids"], row["evidence"]["block_ids"])
        checked = _validate(request, _response())
        self.assertEqual(checked["decision_count"], 2)
        self.assertFalse(checked["admission"])
        self.assertEqual(checked["omissions"], _response()["omissions"])
        schema = output_schema({f"fact-{i}": "fact" for i in range(100)})
        self.assertEqual(len(schema["properties"]["decisions"]["required"]), 100)
        self.assertEqual(json.dumps(schema).count("comparison_basis_text"), 1)

    def test_partial_extra_duplicate_keys_and_unpinned_requests_cannot_admit(self):
        request = _request()
        raw = json.dumps(_response())
        duplicate = raw.replace('"view-1":', '"view-1": {"decision": "rejected"}, "view-1":', 1)
        for incomplete in (
            duplicate,
            json.dumps({**_response(), "decisions": {"view-1": _response()["decisions"]["view-1"]}}),
            json.dumps({**_response(), "decisions": {**_response()["decisions"], "unknown": {}}}),
            json.dumps({"decisions": _response()["decisions"]}),
            json.dumps({**_response(), "verified": True}),
            _response(),
        ):
            with self.subTest(response=incomplete):
                with self.assertRaises(ValueError):
                    validate_review(request, incomplete, expected_request_sha256=request["request_sha256"])
        tampered = deepcopy(request)
        tampered["context"]["items"]["view-1"]["evidence"]["bboxes"] = []
        with self.assertRaisesRegex(ValueError, "pinned"):
            validate_review(tampered, raw, expected_request_sha256=request["request_sha256"])
        with self.assertRaisesRegex(ValueError, "pinned"):
            validate_review(request, raw, expected_request_sha256="0" * 64)

    def test_type_specific_revisions_and_independent_omissions(self):
        request = _request()
        for key, fields in (("fact-1", ["horizon_text"]), ("fact-1", []),
                            ("fact-1", ["metric", "metric"]), ("view-1", ["price_direction"])):
            response = _response()
            response["decisions"][key]["revision_fields"] = fields
            with self.subTest(key=key, fields=fields), self.assertRaises(ValueError):
                _validate(request, response)
        response = _response()
        response["decisions"]["view-1"].update(decision="needs_revision", revision_fields=["horizon_text", "price_direction"])
        self.assertEqual(_validate(request, response)["decisions"]["view-1"]["decision"], "needs_revision")
        for omission in (
            {**_response()["omissions"][0], "page_number": 4},
            {**_response()["omissions"][0], "quote": "铁矿石库存10万吨。"},
            {**_response()["omissions"][0], "quote": "原文不存在的引语。"},
            _response()["omissions"][0],
        ):
            response = _response()
            response["omissions"].append(omission)
            with self.subTest(omission=omission), self.assertRaises(ValueError):
                _validate(request, response)

    def test_missing_fields_duplicate_inputs_and_unbound_coordinates_rejected(self):
        for change in ("contract", "bboxes", "duplicate", "unknown_page", "open_diagnostics"):
            rows = _rows()
            if change == "contract":
                del rows[1]["contract"]
            elif change == "bboxes":
                rows[1]["evidence"]["bboxes"] = [[0.1, 0.1, 0.1, 0.2]]
            elif change == "duplicate":
                rows.append(deepcopy(rows[1]))
            elif change == "unknown_page":
                rows[1]["evidence"]["page_number"] = 4
                rows[1]["page_number"] = 4
            else:
                rows[1]["diagnostics"] = ["quote_not_found_on_page"]
            with self.subTest(change=change), self.assertRaises(ValueError):
                _request(rows)

    def test_dependencies_can_be_recomputed_without_reusing_stale_material(self):
        with tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="rr-") as directory:
            paths = [Path(directory) / str(i) for i in range(4)]
            for i, path in enumerate(paths):
                path.write_text(str(i))
            first = source_dependencies(*paths[:3], {"rule": paths[3]})
            same = source_dependencies(*paths[:3], {"rule": paths[3]})
            self.assertEqual(first, same)
            paths[3].write_text("changed rule")
            self.assertNotEqual(first, source_dependencies(*paths[:3], {"rule": paths[3]}))

    def test_multipage_binding_requires_both_page_contexts(self):
        rows = _rows()
        binding = rows[1]["evidence"]
        binding["page_spans"] = [
            {**binding, "quote_fragment": "铁矿石需求"},
            {**binding, "page_number": 4, "block_ids": ["p4-b0"], "quote_fragment": "有望回升。"},
        ]
        pages = [{"page_number": 3, "text": "铁矿石需求"}, {"page_number": 4, "text": "有望回升。"}]
        self.assertEqual(len(_request(rows, pages)["context"]["items"]["view-1"]["evidence"]["page_spans"]), 2)
        with self.assertRaisesRegex(ValueError, "outside"):
            _request(rows, pages[:1])

    @unittest.skipUnless(os.environ.get("IMA_V10_TEST_RUST_BINARY"), "explicit local Rust binary required")
    def test_real_rust_daemon_forwards_schema_to_only_local_fake_gateway(self):
        request = _request()
        _strict_schema(request["schema"])
        response = _response()
        raw = " \n" + json.dumps(response, ensure_ascii=False, indent=2) + "\n "
        observed = []

        class FakeGateway(BaseHTTPRequestHandler):
            def log_message(self, *_args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                observed.append(body)
                event = {"type": "response.completed", "response": {
                    "id": "resp_local_v10", "object": "response", "model": request["reviewer"], "status": "completed",
                    "output": [{"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": raw}]}],
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                }}
                payload = ("event: response.completed\ndata: " + json.dumps(event) + "\n\n").encode()
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)

        with tempfile.TemporaryDirectory(dir=ROOT / "tmp", prefix="r10-") as directory:
            scratch = Path(directory)
            key = scratch / "local.key"
            key.write_text("synthetic-local-transport-test\n")
            key.chmod(0o600)
            sock = scratch / "r.sock"
            gateway = ThreadingHTTPServer(("127.0.0.1", 0), FakeGateway)
            thread = threading.Thread(target=gateway.serve_forever, daemon=True)
            thread.start()
            config = scratch / "daemon.json"
            config.write_text(json.dumps({
                "socket_path": str(sock), "allowed_image_roots": [str(scratch)],
                "gateways": [{"id": "local_v10_test", "base_url": f"http://127.0.0.1:{gateway.server_port}/v1/responses",
                              "key_file": str(key), "max_concurrency": 1, "weight": 1,
                              "timeout_seconds": 5, "no_proxy": True}],
            }))
            daemon = subprocess.Popen(
                [os.environ["IMA_V10_TEST_RUST_BINARY"], "--config", str(config), "--stop-grace", "1"],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            )
            try:
                deadline = time.monotonic() + 4
                while not sock.exists() and daemon.poll() is None and time.monotonic() < deadline:
                    time.sleep(0.025)
                self.assertTrue(sock.exists())
                self.assertEqual(
                    rust_transport_health(sock)["structured_output_contract"], "unique-json-keys-raw-opt-in-v1",
                )
                parsed, metadata = structured_rust_http(
                    request["prompt"], request["schema"], request["reviewer"], root=ROOT,
                    schema_name=SCHEMA_NAME, socket_path=sock, timeout=5, forbid_tools=True,
                    diagnostic_dir=scratch,
                )
                self.assertEqual(parsed, response)
                self.assertEqual(metadata["returned_model"], request["reviewer"])
                self.assertEqual(len(observed), 1)
                fmt = observed[0]["text"]["format"]
                self.assertEqual(fmt["schema"], request["schema"])
                self.assertEqual(fmt["name"], SCHEMA_NAME)
                self.assertTrue(fmt["strict"])
                self.assertEqual(validate_review(request, raw, expected_request_sha256=request["request_sha256"])["decision_count"], 2)
                with self.assertRaisesRegex(ValueError, "Raw JSON"):
                    validate_review(request, parsed, expected_request_sha256=request["request_sha256"])
                body = {
                    "prompt": request["prompt"], "schema": request["schema"], "model": request["reviewer"],
                    "schema_name": SCHEMA_NAME, "include_raw_output": True, "forbid_tools": True,
                }
                status, strict = _unix_json_request(sock, "POST", "/v1/structured", body)
                self.assertEqual(status, 200)
                self.assertEqual(strict["payload"], parsed)
                self.assertEqual(strict["raw_output"].encode(), raw.encode())
                replay = validate_review(request, strict["raw_output"], expected_request_sha256=request["request_sha256"])
                self.assertEqual(replay["raw_response_sha256"], hashlib.sha256(raw.encode()).hexdigest())

                # The current daemon transports JSON; the replay validator enforces completeness.
                raw = json.dumps({**response, "decisions": {"view-1": response["decisions"]["view-1"]}})
                partial, _ = structured_rust_http(
                    request["prompt"], request["schema"], request["reviewer"], root=ROOT,
                    schema_name=SCHEMA_NAME, socket_path=sock, timeout=5, forbid_tools=True,
                    diagnostic_dir=scratch,
                )
                self.assertNotIn("fact-1", partial["decisions"])
                with self.assertRaisesRegex(ValueError, "missing"):
                    validate_review(request, raw, expected_request_sha256=request["request_sha256"])

                ordinary = json.dumps(response)
                for raw in (
                    ordinary.replace('"decisions":', '"decisions": {}, "decisions":', 1),
                    ordinary.replace('"view-1":', r'"view\u002d1": {"decision": "rejected"}, "view-1":', 1),
                    ordinary.replace('"decision": "needs_revision"', '"decision": "rejected", "decision": "needs_revision"', 1),
                ):
                    with self.subTest(raw=raw):
                        status, refused = _unix_json_request(sock, "POST", "/v1/structured", body)
                        self.assertEqual(status, 502)
                        self.assertEqual(refused["diagnostic"]["category"], "invalid_json_output")
                        self.assertEqual(refused["diagnostic"]["error_codes"], ["duplicate_json_key"])
                        self.assertEqual(refused["attempts"], 1)
                        self.assertNotIn("payload", refused)
                        self.assertNotIn("raw_output", refused)
                        with self.assertRaisesRegex(ValueError, "Duplicate response key"):
                            validate_review(request, raw, expected_request_sha256=request["request_sha256"])
                with self.assertRaisesRegex(ModelOutputError, "Invalid synthesis JSON"):
                    structured_rust_http(
                        request["prompt"], request["schema"], request["reviewer"], root=ROOT,
                        schema_name=SCHEMA_NAME, socket_path=sock, timeout=5, forbid_tools=True,
                        diagnostic_dir=scratch,
                    )
                self.assertEqual(len(observed), 7)
                self.assertTrue(all("include_raw_output" not in sent for sent in observed))
            finally:
                daemon.terminate()
                daemon.wait(timeout=5)
                gateway.shutdown()
                gateway.server_close()
                thread.join(timeout=2)


if __name__ == "__main__":
    unittest.main()
