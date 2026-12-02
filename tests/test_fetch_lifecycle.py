#!/usr/bin/env python3
"""fetch 与精选证据交接的离线端到端回归，所有源及正文请求均注入。"""
import contextlib
from datetime import datetime, timedelta
import io
import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import fetch as fetcher
import featured

NOW = datetime.now(featured.CST)
BODY = "注册送100美元额度，支持免费使用模型和API接口，邮箱注册后可领取。" * 6


def row(number="1", title="注册送100美元额度"):
    return {"id": number, "url": "https://baipiao.org/d/" + number, "title": title,
            "source": "baipiao_p1", "tags": [], "score": 0,
            "created_at": (NOW - timedelta(hours=1)).isoformat(),
            "fetched_at": NOW.isoformat(), "published_verified": True,
            "offer": {"key": "offer.test", "campaign": "offer.test", "site": "offer.test"}}


class FetchLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="fetch-lifecycle-")
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        self.store = self.root / "topics.jsonl"
        self.state = self.root / "featured.jsonl"
        self.original = row()
        card = featured.build_items([self.original],
                                   {self.original["url"]: {"body": BODY, "meta": {"links": []}}}, NOW)[0]
        featured.save_state(self.state, [card])
        self.calls = []

    def run_fetch(self, stored=(), fetched=(), deleted=(), content_deleted=(), content_limit=60):
        self.store.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in stored), encoding="utf-8")
        sentinel = row("900", "免费送GPT额度")
        sentinel["offer"] = {"key": "sentinel.test", "site": "sentinel.test"}

        def annotate(rows, fetch, **kwargs):
            self.calls.append((rows, kwargs))
            for r in rows:
                if r["url"] in content_deleted:
                    r["offer"] = {"deleted": True, "key": None, "campaign": "", "at": int(NOW.timestamp())}
                    if r["url"] in kwargs.get("review_urls", set()):
                        r["_review_attempted_at"] = NOW.timestamp()
            return 0

        layer = types.SimpleNamespace(apply_cached_offers=lambda rows: 0, annotate=annotate,
                                      _cache_load=lambda url, ttl: None, DEFAULT_TTL_H=24)
        with contextlib.ExitStack() as stack:
            for name, value in vars(fetcher).items():
                if name.startswith("fetch_") and callable(value):
                    stack.enter_context(patch.object(fetcher, name, lambda *args, **kw: []))
            stack.enter_context(patch.object(fetcher, "fetch_baipiao", lambda: [sentinel, *fetched]))
            stack.enter_context(patch.object(fetcher, "fetch", side_effect=AssertionError("network forbidden")))
            stack.enter_context(patch.object(fetcher, "probe_deleted", lambda url: url in deleted))
            stack.enter_context(patch.object(fetcher, "apply_title_offers", lambda rows: 0))
            stack.enter_context(patch.dict(sys.modules, {"content": layer}))
            stack.enter_context(patch.dict("os.environ", {"LINUXDO_ENABLED": "0"}))
            stack.enter_context(patch.object(sys, "argv", ["fetch.py", "-o", str(self.store),
                "--content-limit", str(content_limit), "--content-stealth-limit", "0"]))
            stack.enter_context(contextlib.redirect_stderr(io.StringIO()))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            fetcher.FETCH_ERRORS.clear()
            fetcher.main()
        return [json.loads(line) for line in self.store.read_text(encoding="utf-8").splitlines()]

    def test_ended_outside_topics_is_recorded_for_featured(self):
        ended = {**self.original, "title": "注册送100美元额度（已结束）"}
        self.run_fetch(fetched=[ended], content_limit=0)
        card = featured.load_state(self.state)["offer.test"]
        self.assertEqual(card["withdrawn"][ended["url"]]["reason"], "ended")

    def test_probe_404_is_removed_and_recorded(self):
        output = self.run_fetch(stored=[self.original], deleted=[self.original["url"]], content_limit=0)
        self.assertNotIn(self.original["url"], [r["url"] for r in output])
        card = featured.load_state(self.state)["offer.test"]
        self.assertEqual(card["withdrawn"][self.original["url"]]["reason"], "404/410")

    def test_body_404_is_removed_without_waiting_for_another_probe(self):
        output = self.run_fetch(stored=[self.original], fetched=[self.original],
                                content_deleted=[self.original["url"]])
        self.assertNotIn(self.original["url"], [r["url"] for r in output])
        card = featured.load_state(self.state)["offer.test"]
        self.assertIn(self.original["url"], card["withdrawn"])

    def test_snapshot_reviews_use_one_shared_annotation_and_not_store(self):
        output = self.run_fetch()
        self.assertEqual(len(self.calls), 1)
        rows, kwargs = self.calls[0]
        self.assertIn(self.original["url"], [r["url"] for r in rows])
        self.assertEqual(kwargs["review_urls"], {self.original["url"]})
        self.assertNotIn(self.original["url"], [r["url"] for r in output])

    def test_store_member_not_duplicated_in_review_queue(self):
        self.run_fetch(stored=[self.original], fetched=[self.original])
        rows, kwargs = self.calls[0]
        self.assertEqual(sum(r["url"] == self.original["url"] for r in rows), 1)
        self.assertNotIn(self.original["url"], kwargs.get("review_urls", set()))

    def test_absence_from_topics_does_not_record_withdrawal(self):
        self.run_fetch(content_limit=0)
        card = featured.load_state(self.state)["offer.test"]
        self.assertNotIn("withdrawn", card)


if __name__ == "__main__":
    unittest.main()
