"""키워드 없는 캠페인이 나간 곳 · 태그가 조용한지. 실행: python3 -m unittest googleads/test_places.py"""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from google_api import GoogleAds  # noqa: E402
from places import add_landing, add_places  # noqa: E402


def rep(channel="DEMAND_GEN", view=0, lead=0, clk=21407, bidding="TARGET_SPEND"):
    acts = [{"name": "신청", "kind": "문의", "on": True, "recent": lead}]
    if view is not None:
        acts.append({"name": "페이지 조회", "kind": "페이지 방문", "on": True, "recent": view})
    return {"totals": {"clk": clk}, "insights": [{"type": "tracking"}], "conversionSetup": {"actions": acts},
            "campaigns": [{"campaignId": "1", "name": "캠", "channel": channel, "bidding": bidding, "cost": 100000, "clk": clk, "conv": 0}]}


PLACES = [{"campaignId": "1", "network": "CONTENT", "cost": 60000, "clk": 600, "conv": 0},
          {"campaignId": "1", "network": "YOUTUBE", "cost": 40000, "clk": 0, "conv": 0},
          {"campaignId": "2", "network": "GMAIL", "cost": 9, "clk": 1, "conv": 0}]
DEV = [{"campaignId": "1", "device": "MOBILE", "cost": 100000, "clk": 600, "conv": 0}]
types = lambda r: [i["type"] for i in r["insights"]]


class PlacesTest(unittest.TestCase):
    def test_places_text(self):
        r = rep(view=5)
        add_places(r, PLACES, DEV)
        d = next(i["detail"] for i in r["insights"] if i["type"] == "places")
        self.assertIn("제휴 앱 · 사이트 60% (클릭 600번, 한 번에 100원)", d)
        self.assertIn("유튜브 40% (클릭 없음)", d)
        self.assertIn("휴대폰 100%", d)
        self.assertIn("실수로 누른", d)
        self.assertNotIn("Gmail", d)
        self.assertEqual(r["places"][0]["places"][0]["key"], "CONTENT")

    def test_silent_tag_first_and_no_bidding_advice(self):
        r = rep()
        add_places(r, None, None)
        self.assertEqual(types(r), ["tag_silent", "tracking"])

    def test_not_silent_when_unknown_or_few_clicks(self):
        for kw in ({"view": None}, {"view": 3}, {"clk": 500}, {"lead": 2}, {"lead": None}):
            r = rep(**kw)
            add_places(r, None, None)
            self.assertNotIn("tag_silent", types(r), kw)

    def test_click_bidding_only_when_zero_is_known(self):
        for kw, want in (({"view": 9}, True), ({"view": 9, "lead": 2}, False), ({"view": 9, "lead": None}, False),
                         ({"view": 9, "bidding": "MAXIMIZE_CONVERSIONS"}, False), ({"view": 9, "channel": "SEARCH"}, False)):
            r = rep(**kw)
            add_places(r, PLACES, DEV)
            self.assertEqual("click_bidding" in types(r), want, kw)

    def test_landing_biggest_cost_first(self):
        r = {}
        ad = lambda u, c: {"finalUrl": u, "cost": c, "clk": 1}
        add_landing(r, [ad("https://a.kr/", 10), ad("https://b.kr/x", 8), ad("https://b.kr/x", 7), ad("", 99)])
        self.assertEqual([x["url"] for x in r["landing"]], ["https://b.kr/x", "https://a.kr/"])
        r = {}
        add_landing(r, None)
        self.assertNotIn("landing", r)

    def test_api_sums_by_network(self):
        api = GoogleAds.__new__(GoogleAds)
        row = {"campaign": {"id": 1}, "segments": {"adNetworkType": "DISCOVER"}, "metrics": {"costMicros": "5000000", "clicks": "2"}}
        api.search = lambda cid, q: [row, row]
        self.assertEqual(api.places("1", "a", "b"), [{"campaignId": "1", "network": "DISCOVER", "cost": 10.0, "clk": 4.0, "conv": 0.0}])


if __name__ == "__main__":
    unittest.main()
