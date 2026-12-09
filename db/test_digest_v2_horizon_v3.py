"""Throwaway PG16 regression for query-time horizon v3 decisions."""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
PG_BIN = Path("/mnt/nvme-raid0-28t/apps/pgsql16/bin")
try:
    import psycopg
    import pymupdf
except ImportError:
    psycopg = None


@unittest.skipUnless((PG_BIN / "initdb").exists() and psycopg, "PG16 or psycopg unavailable")
class HorizonV3Tests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cluster = Path(tempfile.mkdtemp(dir=ROOT / "tmp", prefix="pgt-horizon-v2-"))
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

    @classmethod
    def tearDownClass(cls):
        subprocess.run([PG_BIN / "pg_ctl", "-D", cls.cluster / "data", "-m", "immediate", "stop"],
                       capture_output=True)
        shutil.rmtree(cls.cluster, ignore_errors=True)

    def project(self, quote, *, statement=None, **fields):
        record = {"quote": quote, "statement": statement or quote, "horizon_bucket": "unspecified",
                  "review_status": "verified", "page_number": 1,
                  "evidence": {"matched_text": quote, "page_number": 1}, "target_product": "铜",
                  "stance_type": "price_outlook", "assertion_role": "forecast_or_view",
                  "attribution_kind": "author", **fields}
        with psycopg.connect(self.dsn) as con:
            return con.execute(
                "SELECT ima_reports.digest_v2_horizon_v1(v), ima_reports.digest_v2_horizon_v3(v) "
                "FROM jsonb_populate_record(NULL::ima_reports.digest_v2_views, %s) v",
                (json.dumps(record, ensure_ascii=False),),
            ).fetchone()

    def test_current_week_observation_vs_forecast(self):
        old, new = self.project("◆本周铜库存环比下降。", stance_type="fundamental_driver",
                                topic_slot="inventory")
        self.assertEqual(old["time_reference_role"], "unspecified")
        self.assertEqual(new, {"horizon_group": "unspecified", "time_reference_role": "lookback",
                               "time_reference_text": "本周", "time_granularity": "week"})
        for quote in ("预计本周铜库存或下降。", "本周铜库存计划下降。", "本周铜库存下降，下周或回升。",
                      "本周五铜库存下降。", "本周铜库存较上周下降。"):
            with self.subTest(quote=quote):
                self.assertNotEqual(self.project(quote)[1]["time_reference_role"], "lookback")
        for fields in ({"stance_type": "price_outlook", "topic_slot": "price"},
                       {"stance_type": "trading_strategy", "topic_slot": "price"},
                       {"stance_type": "risk_watch", "topic_slot": "risk"}):
            with self.subTest(fields=fields):
                self.assertNotEqual(self.project("◆本周铜库存环比下降。", **fields)[1]["time_reference_role"],
                                    "lookback")

    def test_direct_price_outlook_and_negative_context(self):
        for quote, statement, marker, granularity in (
            ("短期铜价震荡为主。", "短期铜价以震荡为主。", "短期", "unspecified"),
            ("预计本周铜价格震荡为主。", "预计本周铜价格以震荡为主。", "本周", "week"),
        ):
            with self.subTest(quote=quote):
                old, new = self.project(quote, statement=statement)
                self.assertEqual(old["horizon_group"], "unspecified")
                self.assertEqual(new["horizon_group"], "short_term")
                self.assertEqual(new["time_reference_role"], "outlook")
                self.assertEqual(new["time_reference_text"], marker)
                self.assertEqual(new["time_granularity"], granularity)
        for quote, fields in (
            ("短期铜价震荡为主。", {"target_product": "铝"}),
            ("短期铜价震荡为主。", {"review_status": "needs_revision"}),
            ("短期铜价震荡为主。", {"evidence": {"matched_text": "其他引文", "page_number": 1}}),
            ("上周铜价震荡为主。", {}),
            ("短期铜价震荡为主，长期走强。", {}),
            ("预计本周五铜价震荡为主。", {}),
            ("短期铜价震荡为主。", {"horizon_text": "长期"}),
        ):
            with self.subTest(quote=quote, fields=fields):
                self.assertEqual(self.project(quote, **fields)[1]["horizon_group"], "unspecified")

    def test_v1_decisions_remain_unchanged(self):
        old, new = self.project("预计本周铜价震荡。", horizon_bucket="daily")
        self.assertEqual(old, new)
        old, new = self.project("上周铜价探底回升。", stance_type="fundamental_driver",
                                assertion_role="monitoring")
        self.assertEqual(old, new)

    def test_optional_original_pdf_hashes_and_claims(self):
        from agent.paths import sha256

        cases = (
            ("55e2b1db1d64f438ac953fe5082cd6e76f99c0646afb1118b976bd67f665a098",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2025-08/2025-08-15/f21bfaa70e6674502d418749be33bae4.pdf",
             1, "短期铝价震荡为主。", "短期铝价以震荡为主。", "铝", "outlook"),
            ("0d3ef3d10fd377237a2b1613553e6664d2fad72037f3a6100a75d07dd5fa2bfa",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2025-04/2025-04-16/8558508dac39030524a2f954a58bec31.pdf",
             3, "预计本周甲醇价格震荡为主。", "预计本周甲醇价格以震荡为主。", "甲醇", "outlook"),
            ("8e88260a22859064ed45131258081643056694ac81c00f5154cf7d29b8e14c54",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2025-09/2025-09-29/66841687018963cbe753bdd9ced8e542.pdf",
             1, "本周国内纯碱企业库存大幅下行，国庆节前贸易商补库行为依旧持续。",
             "本周纯碱企业库存大幅下降，节前贸易商补库仍在持续。", "纯碱", "lookback"),
            ("7cba0caa62c4c1bed275ef7455697ecb19a67d6382bc655ac0293e306494acc1",
             "data/hibor/futures-reports-realtime-20250101-20261231/files/2025-04/2025-04-27/321d12fb177607eaec788ce742e938b6.pdf",
             32, "本周新增几套装置检修，产量环比减少\n。", "本周新增装置检修，烧碱产量环比减少。",
             "烧碱", "lookback"),
        )
        if not all((ROOT / row[1]).is_file() for row in cases):
            self.skipTest("Optional original PDF archive is not installed")
        for digest, path, number, quote, statement, product, role in cases:
            with self.subTest(digest=digest[:12]):
                pdf = ROOT / path
                self.assertEqual(sha256(pdf), digest)
                with pymupdf.open(pdf) as document:
                    source = document[number - 1].get_text("text")
                self.assertIn("".join(quote.split()), "".join(source.split()))
                _, projected = self.project(quote, statement=statement,
                                            target_product=product,
                                            stance_type="price_outlook" if role == "outlook" else "fundamental_driver",
                                            topic_slot="price" if role == "outlook" else
                                            ("supply" if product == "烧碱" else "inventory"))
                self.assertEqual(projected["time_reference_role"], role)


if __name__ == "__main__":
    unittest.main()
