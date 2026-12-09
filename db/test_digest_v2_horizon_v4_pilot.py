"""Independent PG16 regression for the source-date-bound v4 pilot."""

import json
from datetime import date
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest
from unittest.mock import Mock, patch

import psycopg
from psycopg.rows import dict_row
import pymupdf

ROOT = Path(__file__).resolve().parents[1]
PG_BIN = Path("/mnt/nvme-raid0-28t/apps/pgsql16/bin")


class HorizonPreviewTests(unittest.TestCase):
    def test_counts_only_missing_overrides_as_new(self):
        from agent.horizon_v4_overlay import INDEPENDENT_ISSUE_RULE
        from agent.repair_horizon_issue_dates import freeze_preview

        day = "2025-12-25"
        claims = [{"item_id": i, "evidence_sha256": "e", "horizon_info": {"time_reference_role": "outlook"}}
                  for i in ("new", "existing", "different_source")]
        decision = {"status": "proved", "rule_version": INDEPENDENT_ISSUE_RULE, "source_date": day,
                    "source_proof": {"page": 1}, "rows": claims}
        report = {"run_id": "r", "pdf_sha256": "p", "decision": decision}
        stored = dict(claims[1], pdf_sha256="p", source_pdf_sha256="p", source_date=day,
                      source_date_evidence={"page": 1}, source_date_basis="pdf_first_page_header",
                      rule_version=INDEPENDENT_ISSUE_RULE)
        conn = Mock()
        conn.execute.return_value.fetchall.return_value = [stored, {**stored, "item_id": "different_source",
                                                                    "source_pdf_sha256": "other"}]
        with patch("agent.repair_horizon_issue_dates._freeze", return_value=[report]):
            counts = freeze_preview(conn)["preview_counts"]
        self.assertEqual(counts, {"eligible_overrides": 3, "new_overrides": 1, "already_present": 1, "conflicts": 1})


@unittest.skipUnless((PG_BIN / "initdb").exists(), "PG16 unavailable")
class HorizonV4PilotTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = Path(tempfile.mkdtemp(dir=ROOT / "tmp", prefix="pgt-horizon-v4-"))
        with socket.socket() as sock:
            sock.bind(("127.0.0.1", 0))
            cls.port = sock.getsockname()[1]
        env = {**os.environ, "TZ": "UTC"}
        subprocess.run([PG_BIN / "initdb", "-D", cls.cluster / "data", "-A", "trust",
                        "-U", "tester", "--no-sync"], check=True, capture_output=True, env=env)
        subprocess.run([PG_BIN / "pg_ctl", "-D", cls.cluster / "data", "-l", cls.cluster / "log",
                        "-w", "-o", f"-k {cls.cluster} -c listen_addresses='' -p {cls.port} -c fsync=off",
                        "start"], check=True, capture_output=True, env=env)
        subprocess.run([PG_BIN / "createdb", "-h", cls.cluster, "-p", str(cls.port),
                        "-U", "tester", "ima_reports"], check=True, capture_output=True, env=env)
        cls.dsn = f"host={cls.cluster} port={cls.port} user=tester dbname=ima_reports"
        with psycopg.connect(cls.dsn, autocommit=True) as con:
            for name in ("db/schema.sql", "db/digest_v2_schema.sql"):
                con.execute((ROOT / name).read_text())
            migration = (ROOT / "db/digest_v2_horizon_v3.sql").read_text()
            function, index_and_view = migration.split("CREATE INDEX CONCURRENTLY", 1)
            index, view = index_and_view.split("CREATE OR REPLACE VIEW", 1)
            con.execute(function)
            con.execute("CREATE INDEX CONCURRENTLY" + index)
            con.execute("CREATE OR REPLACE VIEW" + view)
            con.execute((ROOT / "db/digest_v2_horizon_v4_pilot.sql").read_text())
            con.execute((ROOT / "db/digest_v2_horizon_v4.sql").read_text())
            con.execute("CREATE TABLE ima_reports.digest_v2_report_identities "
                        "(pdf_sha256 text PRIMARY KEY, doc_report_date date, "
                        "publish_date text,publish_date_source text,source_available_at timestamptz)")

    @classmethod
    def tearDownClass(cls):
        subprocess.run([PG_BIN / "pg_ctl", "-D", cls.cluster / "data", "-m", "immediate", "stop"],
                       capture_output=True)
        shutil.rmtree(cls.cluster, ignore_errors=True)

    def project(self, quote, statement, source_horizon, source_date, **fields):
        row = {"quote": quote, "statement": statement, "horizon_text": source_horizon,
               "horizon_bucket": "daily", "review_status": "code_validated",
               "page_number": 1, "evidence": {"matched_text": quote, "page_number": 1},
               "target_product": "锡", "contract": "SN2607", "stance_type": "price_outlook",
               "assertion_role": "forecast_or_view", "attribution_kind": "author", **fields}
        with psycopg.connect(self.dsn) as con:
            return con.execute(
                "SELECT ima_reports.digest_v2_horizon_v4(v,%s::date) "
                "FROM jsonb_populate_record(NULL::ima_reports.digest_v2_views,%s) v",
                (source_date, json.dumps(row, ensure_ascii=False)),
            ).fetchone()[0]

    def test_same_day_and_next_day_but_not_past_or_distant(self):
        quote = "预期，6月11日，锡期货主力合约SN2607大概率将宽幅震荡。"
        statement = "6月11日锡期货SN2607合约大概率宽幅震荡。"
        for source_date, expected in (("2026-06-11", "outlook"),
                                      ("2026-06-10", "outlook"),
                                      ("2026-06-12", "unspecified"),
                                      ("2026-05-30", "unspecified")):
            with self.subTest(source_date=source_date):
                result = self.project(quote, statement, "6月11日", source_date)
                self.assertEqual(result["time_reference_role"], expected)
                if expected == "outlook":
                    self.assertEqual((result["horizon_group"], result["time_granularity"]),
                                     ("short_term", "day"))

    def test_source_and_role_counterexamples(self):
        quote = "预期，6月11日，锡期货主力合约SN2607大概率将宽幅震荡。"
        statement = "6月11日锡期货SN2607合约大概率宽幅震荡。"
        cases = ({"condition_text": "若库存回升"},
                 {"evidence": {"matched_text": "其他引文", "page_number": 1}},
                 {"attribution_kind": "external"},
                 {"stance_type": "historical_recap"},
                 {"target_product": "铜", "contract": "CU2607"},
                 {"horizon_text": "6月12日"},
                 {"review_status": "needs_revision"})
        for fields in cases:
            with self.subTest(fields=fields):
                self.assertEqual(self.project(quote, statement, "6月11日", "2026-06-11", **fields)
                                 ["time_reference_role"], "unspecified")
        for quote, statement in (
            ("预期，6月11日，铜需求上升，锡期货主力合约SN2607大概率将宽幅震荡。",
             "6月11日锡期货SN2607合约大概率宽幅震荡。"),
            ("预期，6月11日，锡期货主力合约SN2607若库存回升则大概率宽幅震荡。",
             "6月11日锡期货SN2607合约大概率宽幅震荡。"),
        ):
            with self.subTest(quote=quote):
                self.assertEqual(self.project(quote, statement, "6月11日", "2026-06-11")
                                 ["time_reference_role"], "unspecified")

    def test_original_pdf_quotes_and_hashes(self):
        from agent.paths import sha256
        from agent.horizon_source_date import first_page_issue_date
        cases = (
            ("cb55c677ca65185221e122d9852385a32f086c88d6e60242839162780b703d41",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-06/2026-06-11/a1c11a62dd1532e32fc35d4d04f26265.pdf",
             17, "预期，6 月11 日，锡期货主力合约SN2607 大概率将宽幅震荡", "2026-06-11"),
            ("117575e47c78e50af5e816c0e020118976de8de2eb9ec57b6acb63ff1d0a1768",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-09/2026-09-17/f3a5d5fb2a5f5f196eb1aaae6c47192c.pdf",
             5, "预期，9 月16 日，股指期货新主力合约大概率将偏弱震荡", "2026-09-17"),
        )
        if not all((ROOT / x[1]).is_file() for x in cases):
            self.skipTest("Original PDF archive not installed")
        for digest, path, page_number, quote, issue_date in cases:
            with self.subTest(digest=digest[:12]):
                pdf = ROOT / path
                self.assertEqual(sha256(pdf), digest)
                with pymupdf.open(pdf) as doc:
                    self.assertIn("".join(quote.split()),
                                  "".join(doc[page_number - 1].get_text().split()))
                parsed, proof = first_page_issue_date(pdf)
                self.assertEqual(parsed.isoformat(), issue_date)
                self.assertEqual(proof["page"], 1)

    def test_narrative_date_is_not_issue_date(self):
        from agent.horizon_source_date import first_page_issue_date
        pdf = self.cluster / "narrative-date.pdf"
        doc = pymupdf.open()
        page = doc.new_page()
        page.insert_text((50, 80), "2026-06-11 market data as of 2026-06-10")
        doc.save(pdf)
        doc.close()
        self.assertEqual(first_page_issue_date(pdf), (None, None))

    def test_real_issue_date_disambiguates_old_prediction_and_resume_notice(self):
        from agent.horizon_source_date import independently_verified_issue_date
        from agent.paths import sha256

        cases = (
            ("2025-12/2025-12-25/613afda39fb0274d1e22f44823e513dd.pdf",
             "7637ea16c91628c2a3390c5304ef599923b5f09fe469b15b657dbd4042cce6a1",
             date(2025, 12, 25), date(2025, 12, 23), "other_forecast_date"),
            ("2026-02/2026-02-05/143f75f3a73c8af56312ee75d1f8c891.pdf",
             "a07a519148cb228fedd7df53ede611bb6e2e2799f3fc838c23311a927b5e13df",
             date(2026, 2, 5), date(2026, 3, 9), "pause_notice_resume_date"),
        )
        base = ROOT / "data/hibor/futures-reports-realtime-20250101-20261231/files"
        if not all((base / relative).is_file() for relative, *_ in cases):
            self.skipTest("Original PDF archive not installed")
        for relative, expected_sha, catalog, legacy, role in cases:
            with self.subTest(relative=relative):
                source = base / relative
                self.assertEqual(sha256(source), expected_sha)
                result = independently_verified_issue_date(source, catalog, legacy, "doc_report_date")
                self.assertEqual(result["issue_date"], catalog.isoformat())
                self.assertEqual({b["role"] for b in result["legacy_date_source_blocks"]}, {role})
                self.assertLess(result["header"]["bbox"][1], 0.2)
                self.assertIsNone(independently_verified_issue_date(source, catalog, legacy, "manual_review"))
                self.assertIsNone(independently_verified_issue_date(source, legacy, catalog, "doc_report_date"))

    def test_sparse_refresh_on_import_and_reimport(self):
        from agent.horizon_v4_overlay import refresh_horizon_v4_overrides
        from agent.paths import sha256
        pdf = ROOT / "data/hibor/futures-reports-realtime-20250101-20261231/files/2026-06/2026-06-11/a1c11a62dd1532e32fc35d4d04f26265.pdf"
        if not pdf.is_file():
            self.skipTest("Original PDF archive not installed")
        digest = sha256(pdf)
        quote = "预期，6 月11 日，锡期货主力合约SN2607 大概率将宽幅震荡，支撑位396300 和390000 元/吨，阻力\n位404800 和410000 元/吨。"
        with psycopg.connect(self.dsn, row_factory=dict_row) as con:
            con.execute("INSERT INTO ima_reports.files(sha256,byte_size) VALUES (%s,%s)",
                        (digest, pdf.stat().st_size))
            con.execute("INSERT INTO ima_reports.storage_roots(name,directory) VALUES ('test',%s)",
                        (str(ROOT),))
            con.execute("""INSERT INTO ima_reports.reports
                (source_media_id,source_media_ids,title,report_date,exchange_folder,
                 storage_root_name,relative_path,sha256,manifest_generated_at)
                VALUES ('test',ARRAY['test'],'20260611_国泰君安_行情前瞻.pdf',
                        '2026-06-11','test','test',%s,%s,now())""",
                        (str(pdf.relative_to(ROOT)), digest))
            con.execute("""INSERT INTO ima_reports.digest_v2_runs
                (run_id,pdf_sha256,pdf_path,runner_version,model,page_count,admission_mode,bundle_path)
                VALUES ('test-run',%s,%s,'test','test',20,'partial_item_level','test')""",
                        (digest, str(pdf.relative_to(ROOT))))
            con.execute("""INSERT INTO ima_reports.digest_v2_views
                (run_id,item_id,pdf_sha256,page_number,kind,subject,topic_slot,direction,
                 price_level,assertion_role,attribution_kind,statement,quote,evidence,
                 review_status,target_product,stance_type,horizon_bucket,horizon_text,contract)
                VALUES ('test-run','tin',%s,17,'forecast','锡期货SN2607合约','price','range',
                        'unknown','forecast_or_view','author',%s,%s,%s,
                        'code_validated','锡','price_outlook','daily','6 月11 日','SN2607')""",
                        (digest, "6月11日锡期货SN2607合约大概率宽幅震荡。", quote,
                         json.dumps({"matched_text": quote, "page_number": 17}, ensure_ascii=False)))
            got = refresh_horizon_v4_overrides(con, digest, "test-run")
            self.assertEqual((got["status"], got["count"]), ("refreshed", 1))
            override = con.execute("SELECT horizon_info,source_pdf_sha256,evidence_sha256 "
                                   "FROM ima_reports.digest_v2_horizon_v4_overrides").fetchone()
            self.assertEqual(override["horizon_info"]["time_granularity"], "day")
            self.assertEqual(override["source_pdf_sha256"], digest)
            self.assertEqual(len(override["evidence_sha256"]), 64)
            con.execute("UPDATE ima_reports.digest_v2_views SET quote=%s WHERE run_id='test-run'",
                        ("预期，6月10日，锡期货主力合约SN2607大概率将宽幅震荡。",))
            self.assertEqual(refresh_horizon_v4_overrides(con, digest, "test-run")["count"], 0)
            self.assertEqual(con.execute("SELECT count(*) AS n FROM ima_reports.digest_v2_horizon_v4_overrides")
                             .fetchone()["n"], 0)
            wrong_quote = "预期，6月11日，锡期货主力合约SN2607大概率将暴涨。"
            con.execute("UPDATE ima_reports.digest_v2_views SET quote=%s,evidence=%s WHERE run_id='test-run'",
                        (wrong_quote, json.dumps({"matched_text": wrong_quote, "page_number": 17})))
            self.assertEqual(refresh_horizon_v4_overrides(con, digest, "test-run")["status"],
                             "source_quote_unmatched")
            con.execute("UPDATE ima_reports.digest_v2_views SET quote='锡价震荡。' WHERE run_id='test-run'")
            with patch("agent.horizon_v4_overlay.sha256", side_effect=AssertionError("no PDF hash")):
                self.assertEqual(refresh_horizon_v4_overrides(con, digest, "test-run")["status"],
                                 "no_candidates")


if __name__ == "__main__":
    unittest.main()
