"""구글 '지금 할 일' (plan_google.py). 이름 · 숫자는 모두 지어낸 것."""
import datetime as dt
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from google_api import GoogleAds          # noqa: E402
from plan_google import build_plan, end_day      # noqa: E402

TODAY = dt.date(2026, 3, 20)


def rep(**kw):
    return {"mode": "efficiency", "settings": {}, "totals": {"clk": 5000}, "alerts": [], "insights": [],
            "campaigns": [{"campaignId": "1", "name": "봄 행사", "cost": 100, "bidding": "TARGET_SPEND"}], **kw}


STOP = {"type": "stopped", "title": "광고가 5일째 나가지 않고 있습니다", "why": "캠페인 종료일이 지남"}


class PlanTest(unittest.TestCase):
    ids = staticmethod(lambda r: [x["id"] for x in build_plan(r, TODAY)])

    def test_tag_comes_before_restarting_and_bidding(self):
        r = rep(alerts=[STOP], insights=[{"type": "tag_silent"}, {"type": "tracking"}], ends=[{"id": "1", "name": "봄 행사", "end": "2026-03-15 23:59:59"}],
                landing=[{"url": "https://example.com/a", "cost": 10}],
                policy=[{"status": "APPROVED_LIMITED", "topics": ["HEALTH_IN_PERSONALIZED_ADS"]}])
        p = build_plan(r, TODAY)
        self.assertEqual([x["id"] for x in p], ["tag", "ended", "policy:limited", "bidding"])
        self.assertIn("다시 켜기 전에", p[0]["why"])
        self.assertIn("https://example.com/a", p[0]["how"])
        self.assertIn("3월 15일", p[1]["why"])
        self.assertIn("문구를 고쳐도 풀리지 않습니다", p[2]["how"])
        self.assertEqual(p[0]["covers"], ["tag_silent", "tracking"])
        self.assertTrue(all(x["title"] and x["why"] and x["how"] and "\u2014" not in str(x) for x in p))

    def test_ending_soon_is_told_in_advance(self):
        end = lambda d: [{"id": "1", "name": "봄 행사", "end": f"{d} 23:59:59"}]
        self.assertEqual(self.ids(rep(ends=end("2026-03-25"))), ["ending:1"])
        self.assertIn("5일 뒤", build_plan(rep(ends=end("2026-03-25")), TODAY)[0]["title"])
        self.assertIn("오늘", build_plan(rep(ends=end("2026-03-20")), TODAY)[0]["title"])
        self.assertEqual(self.ids(rep(ends=end("2026-04-25"))), [])
        self.assertEqual(self.ids(rep(ends=[{"id": "9", "name": "안 쓰는 것", "end": "2026-03-21 23:59:59"}])), [])      # 돈을 안 쓰는 캠페인
        self.assertIsNone(end_day("2037-12-30 23:59:59"))
        self.assertIsNone(end_day(""))

    def test_stopped_without_known_reason(self):
        self.assertEqual(self.ids(rep(alerts=[STOP])), ["stopped"])
        limited = [{"status": "APPROVED_LIMITED", "topics": []}]
        self.assertEqual(self.ids(rep(alerts=[STOP], policy=limited)), ["stopped", "policy:limited"])      # 제한은 멈춘 까닭이 아닐 수 있음
        p = build_plan(rep(alerts=[STOP], policy=[{"status": "DISAPPROVED", "topics": ["NEW_POLICY"]}]), TODAY)
        self.assertEqual([x["id"] for x in p], ["policy:bad"])
        self.assertIn("NEW_POLICY", p[0]["why"])      # 모르는 정책은 구글이 적은 그대로

    def test_nothing_to_do(self):
        self.assertEqual(build_plan(rep(), TODAY), [])
        self.assertEqual(self.ids(rep(mode="profit", settings={"marginConfirmed": False})), ["margin"])

    def test_reads_ends_and_policy(self):
        api = GoogleAds("", "a", "b", "c")
        api.search = lambda cid, q: ([{"campaign": {"id": 1, "name": "가", "endDateTime": "2026-03-15 23:59:59"}}] if "end_date_time" in q else
                                     [{"campaign": {"name": "가"}, "adGroupAd": {"policySummary": {"approvalStatus": s, "policyTopicEntries": [{"topic": "CLICKBAIT", "type": "LIMITED"}]}}}
                                      for s in ("APPROVED", "APPROVED_LIMITED", "DISAPPROVED")])
        self.assertEqual(api.campaign_ends("1"), [{"id": "1", "name": "가", "end": "2026-03-15 23:59:59"}])
        self.assertEqual([(a["status"], a["topics"]) for a in api.ad_policy("1")], [("APPROVED_LIMITED", ["CLICKBAIT"]), ("DISAPPROVED", ["CLICKBAIT"])])


if __name__ == "__main__":
    unittest.main()
