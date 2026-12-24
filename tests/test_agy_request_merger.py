from concurrent.futures import ThreadPoolExecutor
import json
import threading
import unittest

from unittest.mock import patch

from agent import agy_request_merger as m
from agent.models import structured_cli
from agent.luna_digest_v2_runner import MULTI_PAGE_VIEWS_ONLY_PROMPT


def prompt(name, pages=(1, 2), extra=""):
    body = {"pages": [{"page_number": n, "blocks": [{"text": f"{name}-{n}"}]} for n in pages]}
    return MULTI_PAGE_VIEWS_ONLY_PROMPT.replace(m.MARK, extra + m.MARK) + json.dumps(body, ensure_ascii=False)


def echo(calls):
    """Reply with one view per page quoting that page, plus uneven token counts."""
    def send(text, schema, model, **options):
        calls.append((text, options))
        pages = m.split_prompt(text)[1]
        return ({"pages": [{"page_number": p["page_number"], "views": [{"quote": p["blocks"][0]["text"]}]} for p in pages]},
                {"usage": {"input_tokens": 101, "output_tokens": 7}, "returned_model": model})
    return send


def run(merger, send, prompts):
    def one(text):
        try:
            return merger.call(send, text, {"type": "object"}, "gemini-helium-high", reasoning_effort="high", timeout=300)
        except Exception as exc:  # noqa: BLE001
            return exc
    with ThreadPoolExecutor(len(prompts)) as pool:
        return list(pool.map(one, prompts))


class Failure(RuntimeError):
    def __init__(self, category):
        super().__init__(category)
        self.diagnostic = {"category": category}


class RequestMergerTest(unittest.TestCase):
    def test_each_report_gets_only_its_own_pages_back(self):
        calls = []
        prompts = [prompt("铜", (3, 4)), prompt("锌", (3,), "row_product rule\n"), prompt("铝", (9, 1)), prompt("镍")]
        results = run(m.RequestMerger(2, max_wait=5), echo(calls), prompts)
        self.assertEqual(len(calls), 2)
        for (payload, meta), name, pages in zip(results, "铜锌铝镍", [(3, 4), (3,), (9, 1), (1, 2)]):
            self.assertEqual([(p["page_number"], p["views"][0]["quote"]) for p in payload["pages"]],
                             [(n, f"{name}-{n}") for n in pages])
            self.assertEqual(meta["merged_request"]["reports"], 2)
        self.assertEqual(sum(meta["usage"]["input_tokens"] for _, meta in results), 202)
        self.assertEqual(sum(meta["usage"]["output_tokens"] for _, meta in results), 14)
        for text, options in calls:
            self.assertNotIn(m.SINGLE, text)
            self.assertIn(m.RULE, text)
            self.assertEqual(options["timeout"], 900)
        self.assertEqual(sum("row_product rule" in text for text, _ in calls), 1)

    def test_lone_report_goes_out_unchanged_after_the_wait(self):
        calls = []
        [(payload, meta)] = run(m.RequestMerger(4, max_wait=0.05), echo(calls), [prompt("铜")])
        self.assertEqual([c[0] for c in calls], [prompt("铜")])
        self.assertNotIn("merged_request", meta)
        self.assertEqual(len(payload["pages"]), 2)

    def test_malformed_merged_reply_is_retried_once_per_report(self):
        for bad in (Failure("invalid_json_output"), None):
            calls, good = [], echo([])

            def send(text, schema, model, **options):
                calls.append(text)
                if m.RULE not in text:
                    return good(text, schema, model, **options)
                if bad:
                    raise bad
                return {"pages": [{"page_number": 99, "views": []}]}, {}

            results = run(m.RequestMerger(2, max_wait=5), send, [prompt("铜"), prompt("锌")])
            self.assertEqual(len(calls), 3)
            self.assertEqual(results[0][0]["pages"][0]["views"][0]["quote"], "铜-1")
            self.assertEqual(results[1][0]["pages"][0]["views"][0]["quote"], "锌-1")

    def test_quota_and_timeout_reach_every_report_without_extra_requests(self):
        for category in ("quota_exceeded", "timeout"):
            calls = []

            def send(text, *_args, **_options):
                calls.append(text)
                raise Failure(category)

            results = run(m.RequestMerger(2, max_wait=5), send, [prompt("铜"), prompt("锌")])
            self.assertEqual([str(r) for r in results], [category] * 2)
            self.assertEqual(len(calls), 1)

    def test_other_prompts_and_images_are_not_merged(self):
        self.assertTrue(m.RequestMerger.accepts(prompt("铜"), None))
        self.assertFalse(m.RequestMerger.accepts(prompt("铜"), ["a.png"]))
        self.assertFalse(m.RequestMerger.accepts("Input JSON follows:\n{}", None))

    def test_claude_backend_uses_the_configured_merger(self):
        calls = []
        self.addCleanup(m.configure, 0)
        with patch("agent.claude_transport.structured_claude", echo(calls)):
            for size, requests in ((0, 2), (2, 1)):
                calls.clear()
                m.configure(size)
                with ThreadPoolExecutor(2) as pool:
                    results = list(pool.map(lambda text: structured_cli(
                        text, {"type": "object"}, "claude-sonnet-5-6", backend="claude", reasoning_effort="medium"),
                        [prompt("铜"), prompt("锌")]))
                self.assertEqual(len(calls), requests)
                self.assertEqual([r[0]["pages"][1]["views"][0]["quote"] for r in results], ["铜-2", "锌-2"])

    def test_many_reports_all_return(self):
        lock, sizes = threading.Lock(), []
        base = echo([])

        def send(text, *args, **options):
            with lock:
                sizes.append(len({p.get("report_id") for p in m.split_prompt(text)[1]}))
            return base(text, *args, **options)

        prompts = [prompt(f"报告{i}") for i in range(33)]
        results = run(m.RequestMerger(4, max_wait=0.3), send, prompts)
        self.assertEqual([r[0]["pages"][0]["views"][0]["quote"] for r in results], [f"报告{i}-1" for i in range(33)])
        self.assertEqual(sum(sizes), 33)


if __name__ == "__main__":
    unittest.main()
