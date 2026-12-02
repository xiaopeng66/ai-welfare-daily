#!/usr/bin/env python3
"""精选的单位、时间、撤稿与复核回归；不访问网络或生产数据。"""
import copy
import json
import os
from datetime import datetime, timedelta
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import featured

NOW = datetime(2026, 12, 2, 10, 0, tzinfo=featured.CST)
BODY = "注册送100美元额度，支持免费使用模型和API接口，邮箱注册后可领取。" * 6


def row(key="offer.test", number="1", age=1):
    return {"id": number, "url": f"https://baipiao.org/d/{number}",
            "title": "注册送100美元额度", "source": "baipiao_p1", "tags": [],
            "created_at": (NOW - timedelta(days=age)).isoformat(),
            "offer": {"key": key, "campaign": key, "site": key}}


def cache_for(*rows):
    return {r["url"]: {"body": BODY, "meta": {"links": []}} for r in rows}


def make_card(item=None):
    item = item or row()
    return featured.build_items([item], cache_for(item), NOW)[0]


class AmountAndDeadlineTests(unittest.TestCase):
    def test_equivalent_small_token_units(self):
        values = [featured.amount_of("免费送" + amount + "额度")
                  for amount in ("500K token", "50万token", "0.5M token", "0.005亿token")]
        self.assertTrue(all(v == values[0] for v in values), values)
        self.assertEqual(values[0][1], "500K")

    def test_token_boundaries(self):
        for amount, expected in (("1K token", "1K"), ("100K token", "100K"),
                                 ("1000K token", "1M"), ("1000000K token", "1B"),
                                 ("0.00001亿token", "1K")):
            with self.subTest(amount=amount):
                self.assertEqual(featured.amount_of("免费送" + amount)[1], expected)

    def test_afternoon_and_noon(self):
        for text, hour in (("截止12月3日下午3:00", 15), ("12月3日下午3:00截止", 15),
                           ("明天下午3:00截止", 15), ("明天上午12:00截止", 0),
                           ("明天下午12:00截止", 12), ("明天晚上8:30开奖", 20)):
            with self.subTest(text=text):
                label, stamp = featured.deadline_of(text, NOW)
                self.assertIsNotNone(stamp)
                resolved = datetime.fromtimestamp(stamp, featured.CST)
                self.assertEqual((resolved.year, resolved.month, resolved.day, resolved.hour),
                                 (2026, 12, 3, hour))
                self.assertEqual(label, "开奖" if "开奖" in text else "截止")

    def test_invalid_dates_are_unknown(self):
        for text in ("截止2月30日", "明天25:00开奖", "截止13月1日", "截止12月3日23:99",
                     "截止0号", "截止2026年2月29日", "限时999999999999999999999999天"):
            with self.subTest(text=text):
                self.assertIsNone(featured.deadline_of(text, NOW)[1])

    def test_midnight_and_explicit_year(self):
        self.assertEqual(featured.deadline_of("开奖时间为今天晚上0:00", NOW)[1],
                         datetime(2026, 12, 3, tzinfo=featured.CST).timestamp())
        self.assertEqual(featured.deadline_of("截止2027年1月3日下午3:00", NOW)[1],
                         datetime(2027, 1, 3, 15, tzinfo=featured.CST).timestamp())

    def test_past_month_day_does_not_silently_roll_a_year(self):
        posted = datetime(2026, 11, 26, 10, tzinfo=featured.CST)
        self.assertEqual(featured.deadline_of("11月18日24:00截止", posted)[1],
                         datetime(2026, 11, 19, tzinfo=featured.CST).timestamp())
        self.assertEqual(featured.deadline_of("11月16日12:00截止", posted)[1],
                         datetime(2026, 11, 16, 12, tzinfo=featured.CST).timestamp())
        self.assertEqual(featured.deadline_of("截止18号", posted)[1],
                         datetime(2026, 11, 18, 23, 59, tzinfo=featured.CST).timestamp())
        self.assertEqual(featured.deadline_of("1月3日12:00截止", NOW)[1],
                         datetime(2027, 1, 3, 12, tzinfo=featured.CST).timestamp())

    def test_deadline_follows_the_selected_offer(self):
        offer = row()
        cache = {offer["url"]: {"body": (
            "其他福利截止12月1日12:00。\n"
            "本次注册送100美元，截止12月3日15:00。\n" + BODY
        )}}
        cards = featured.build_items([offer], cache, NOW)
        self.assertEqual(len(cards), 1, featured.REJECT_REASON)
        deadline = datetime(2026, 12, 3, 15, tzinfo=featured.CST)
        self.assertEqual(cards[0]["f"]["deadline"], deadline.timestamp())
        self.assertEqual(featured.build_items([offer], cache, deadline), [])
        self.assertEqual(featured.REJECT_REASON.get("offer.test"), "限时已过")

    def test_conflicting_deadlines_without_an_amount_link_are_unknown(self):
        text = "注册送100美元。\n活动甲截止12月1日12:00。\n活动乙截止12月3日15:00。"
        self.assertIsNone(featured.deadline_of(text, NOW)[1])

    def test_bad_date_does_not_break_other_cards(self):
        good, bad = row(), row("bad.test", "2")
        bad["title"] += "，截止2月30日"
        items = featured.build_items([good, bad], cache_for(good, bad), NOW)
        self.assertEqual({it["key"] for it in items}, {"offer.test", "bad.test"})
        self.assertIsNone(next(it for it in items if it["key"] == "bad.test")["f"]["deadline"])

    def test_one_parser_exception_preserves_other_cards(self):
        good, bad = row(), row("bad.test", "2")
        bad["title"] = "坏卡注册免费送100美元"
        original = featured.summarize

        def summarize(body, title, entry=""):
            if title.startswith("坏卡"):
                raise ValueError("injected parser failure")
            return original(body, title, entry)

        with patch.object(featured, "summarize", side_effect=summarize):
            items = featured.build_items([good, bad], cache_for(good, bad), NOW)
        self.assertEqual([it["key"] for it in items], ["offer.test"])
        self.assertNotIn("bad.test", featured.PASSED)
        self.assertEqual(featured.REJECT_REASON.get("bad.test"), "解析异常")


class LifecycleTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory(prefix="featured-lifecycle-")
        self.addCleanup(self.directory.cleanup)
        self.path = Path(self.directory.name) / "featured.jsonl"

    def save(self, card):
        featured.save_state(self.path, [card])

    def test_deleted_offer_cannot_rebuild_from_old_cache(self):
        r = row()
        card = make_card(r)
        self.save(card)
        r["offer"] = {"deleted": True, "key": None, "campaign": ""}
        payload, stats = featured.update([r], cache_for(r), self.path, NOW)
        self.assertEqual(payload, [])
        self.assertEqual(stats["pruned"], 1)

    def test_withdrawal_survives_separate_fetch_generate_processes(self):
        r = row()
        card = make_card(r)
        self.save(card)
        featured.record_evidence(self.path, {r["url"]: "ended"}, now=NOW)
        payload, stats = featured.update([], cache_for(r), self.path, NOW)
        self.assertEqual(payload, [])
        self.assertEqual(stats["pruned"], 1)

    def test_reselect_keeps_original_listing_day(self):
        r, replacement = row(), row(number="2")
        card = make_card(r)
        listed = (NOW - timedelta(days=4)).date().isoformat()
        card["listed_iso"] = listed
        self.save(card)
        featured.record_evidence(self.path, {r["url"]: "404/410"}, now=NOW)
        payload, _ = featured.update([replacement], cache_for(r, replacement), self.path, NOW)
        saved = featured.load_state(self.path)["offer.test"]
        self.assertEqual(payload[0]["url"], replacement["url"])
        self.assertEqual((saved["listed_iso"], saved["left"], saved["f"]["listed_iso"]),
                         (listed, 11, listed))
        self.assertIn(r["url"], saved["withdrawn"])
        self.assertNotIn("withdrawn", payload[0])
        self.assertNotIn("review_checks", payload[0])

    def test_window_eviction_and_missing_cache_are_not_withdrawal(self):
        card = make_card()
        self.save(card)
        payload, stats = featured.update([], {}, self.path, NOW)
        self.assertEqual(len(payload), 1)
        self.assertEqual(stats["pruned"], 0)

    def test_changed_identity_with_no_body_does_not_withdraw_card(self):
        original = row()
        card = make_card(original)
        for provisional in (True, False):
            with self.subTest(provisional=provisional):
                self.save(card)
                original["offer"] = {"key": "title-alias.test", "provisional": provisional}

                payload, stats = featured.update([original], {}, self.path, NOW)

                self.assertEqual([(it["key"], it["url"]) for it in payload],
                                 [("offer.test", original["url"])])
                self.assertEqual(stats["pruned"], 0)

    def test_rejected_member_does_not_disqualify_unreviewed_original(self):
        original, member = row(), row(number="2")
        member.update(url="https://nextbuf.com/t/2", source="nextbuf_首页", title="普通站点介绍")
        self.save(featured.build_items([original, member], cache_for(original), NOW)[0])

        payload, stats = featured.update([], {member["url"]: {"body": "普通站点介绍"}}, self.path, NOW)

        self.assertEqual([it["url"] for it in payload], [original["url"]])
        self.assertEqual((stats["pruned"], stats["missing"]), (0, 1))

    def test_withdrawn_original_skips_expired_higher_ranked_replacement(self):
        original, expired, valid = row(), row(number="2"), row(number="3")
        expired["title"] = "注册送500美元，截止12月1日12:00"
        self.save(make_card(original))
        featured.record_evidence(self.path, {original["url"]: "ended"}, now=NOW)

        payload, _ = featured.update([expired, valid], cache_for(expired, valid), self.path, NOW)

        self.assertEqual([it["url"] for it in payload], [valid["url"]])

    def test_kept_legacy_card_embeds_its_original_listing_day(self):
        card = make_card()
        listed = (NOW - timedelta(days=14)).date().isoformat()
        card["listed_iso"] = listed
        card["f"].pop("listed_iso", None)
        self.save(card)
        payload, stats = featured.update([], {}, self.path, NOW)
        self.assertEqual(stats["kept"], 1)
        self.assertEqual(payload[0]["f"]["listed_iso"], listed)
        self.assertEqual(payload[0]["f"]["left"], 1)

    def test_stale_disk_cache_does_not_rejudge_existing_card(self):
        r = row()
        card = make_card(r)
        self.save(card)
        r["title"] = "普通站点介绍"
        cache_dir = Path(self.directory.name) / "cache"
        cache_dir.mkdir()
        cache_path = cache_dir / "stale.json"
        cache_path.write_text(json.dumps({
            "url": r["url"],
            "body": "普通站点介绍",
            "meta": {"links": []},
        }), encoding="utf-8")
        stale_at = NOW.timestamp() - 25 * 3600
        os.utime(cache_path, (stale_at, stale_at))

        payload, stats = featured.update([r], cache_dir, self.path, NOW)

        self.assertEqual(len(payload), 1)
        self.assertEqual(payload[0]["amount"], card["amount"])
        self.assertEqual((stats["kept"], stats["pruned"], stats["missing"]), (1, 0, 1))

    def test_no_evidence_does_not_create_or_rewrite_state(self):
        featured.record_evidence(self.path, {}, now=NOW)
        self.assertFalse(self.path.exists())
        self.save(make_card())
        original = self.path.read_bytes()
        featured.record_evidence(self.path, {"https://baipiao.org/d/unknown": "ended"}, now=NOW)
        self.assertEqual(self.path.read_bytes(), original)

    def test_withdrawn_member_removed_from_expansion(self):
        a, b = row(), row(number="2")
        card = featured.build_items([a, b], cache_for(a, b), NOW)[0]
        self.save(card)
        removed = b if card["url"] == a["url"] else a
        featured.record_evidence(self.path, {removed["url"]: "ended"}, now=NOW)
        payload, _ = featured.update([a, b], cache_for(a, b), self.path, NOW)
        self.assertEqual(payload[0]["f"]["n"], 1)
        self.assertNotIn(removed["url"], [m["u"] for m in payload[0]["dupsList"]])

    def test_stored_cross_source_member_can_replace_withdrawn_champion(self):
        a, b = row(), row(number="2", age=2)
        b["source"] = "nextbuf_首页"
        b["url"] = "https://nextbuf.com/t/2"
        card = featured.build_items([a, b], cache_for(a, b), NOW)[0]
        self.assertEqual(card["url"], a["url"])
        self.save(card)
        featured.record_evidence(self.path, {a["url"]: "ended"}, now=NOW)
        state = featured.load_state(self.path)
        reviews = featured.review_candidates(state, [], NOW)
        self.assertEqual([r["url"] for r in reviews], [b["url"]])
        reviews[0]["_review_attempted_at"] = NOW.timestamp()
        reviews[0]["offer"] = {**reviews[0]["offer"], "at": int(NOW.timestamp())}
        featured.record_evidence(self.path, reviews=reviews, now=NOW)
        payload, _ = featured.update([], cache_for(a, b), self.path, NOW)
        self.assertEqual((payload[0]["url"], payload[0]["source"]), (b["url"], b["source"]))

    def test_candidate_statistics_are_disjoint(self):
        good, bad, missing = row(), row("bad.test", "2"), row("missing.test", "3")
        cache = cache_for(good, bad)
        cache[bad["url"]]["body"] = "普通站点介绍"
        bad["title"] = "普通站点介绍"
        payload, stats = featured.update([good, bad, missing], cache, self.path, NOW)
        self.assertEqual(len(payload), 1)
        self.assertEqual(stats["candidates"], 3)
        self.assertEqual((stats["passed"], stats["rejected"], stats["missing"], stats["errors"]),
                         (1, 1, 1, 0))

    def test_review_candidates_cover_off_window_members(self):
        champion, member = row(), row(number="2", age=2)
        member["source"] = "nextbuf_首页"
        member["url"] = "https://nextbuf.com/t/2"
        card = featured.build_items([champion, member], cache_for(champion, member), NOW)[0]
        state = {card["key"]: card}

        pending = featured.review_candidates(state, [champion], NOW)
        self.assertEqual([r["url"] for r in pending], [member["url"]])
        self.assertEqual(featured.review_candidates(state, [], NOW, cache_fresh=lambda u: True), [])
        pending = featured.review_candidates(state, [], NOW)
        self.assertEqual({r["url"] for r in pending}, {champion["url"], member["url"]})

        card["withdrawn"] = {champion["url"]: {"reason": "ended", "at": NOW.timestamp()}}
        pending = featured.review_candidates(state, [], NOW)
        self.assertEqual([r["url"] for r in pending], [member["url"]])

    def test_review_failure_cooldown_and_rotation_metadata(self):
        r = row()
        card = make_card(r)
        self.save(card)
        review = featured.review_candidates({card["key"]: card}, [], NOW)[0]
        review["_review_attempted_at"] = NOW.timestamp()
        featured.record_evidence(self.path, reviews=[review], now=NOW)
        state = featured.load_state(self.path)
        self.assertEqual(featured.review_candidates(state, [], NOW + timedelta(minutes=30)), [])
        pending = featured.review_candidates(state, [], NOW + timedelta(hours=2))
        self.assertEqual(pending[0]["_review_due_at"], NOW.timestamp())
        payload, _ = featured.update([], {}, self.path, NOW)
        self.assertNotIn("review_checks", payload[0])

    def test_expired_cards_not_reviewed(self):
        card = make_card()
        card["listed_iso"] = (NOW - timedelta(days=15)).date().isoformat()
        self.assertEqual(featured.review_candidates({card["key"]: card}, [], NOW), [])


if __name__ == "__main__":
    unittest.main()
