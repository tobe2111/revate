"""네이버 광고 리포트 테스트 (실제 네이버 접속 없이 가짜 응답으로).

실행:  python -m unittest naverads/test_naverads.py   (저장소 최상위에서)
"""

from __future__ import annotations

import base64
import datetime as dt
import hashlib
import hmac
import io
import json
import sys
import unittest
import urllib.parse
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from analyze import Item, Settings, analyze, evaluate, rule_summary  # noqa: E402
from collect import build_report                                      # noqa: E402
from mailer import build_html, build_text                             # noqa: E402
from naver_api import NaverAds, signature, to_num                     # noqa: E402


class FakeAPI(NaverAds):
    """네이버 API 대신 정해진 데이터를 돌려줍니다."""

    def __init__(self):
        super().__init__("k", "s", "1", min_interval=0)
        self.stat_calls = []

    def get(self, path, customer_id=None, **params):
        self.calls += 1
        if path == "/customer-links":
            return [{"clientCustomerId": 111, "clientLoginId": "shop1"}]
        if path == "/ncc/campaigns":
            return [{"nccCampaignId": "cmp-1", "name": "파워링크_일반", "campaignTp": "WEB_SITE"},
                    {"nccCampaignId": "cmp-2", "name": "쇼핑검색", "campaignTp": "SHOPPING"},
                    {"nccCampaignId": "cmp-x", "name": "삭제됨", "campaignTp": "WEB_SITE", "status": "DELETED"}]
        if path == "/ncc/adgroups":
            return {"cmp-1": [{"nccAdgroupId": "grp-1", "name": "그룹A", "bidAmt": 500}],
                    "cmp-2": [{"nccAdgroupId": "grp-2", "name": "텀블러 상품", "bidAmt": 300}]}[params["nccCampaignId"]]
        if path == "/ncc/keywords":
            return [{"nccKeywordId": "kw-good", "keyword": "유어팀 텀블러", "bidAmt": 700, "useGroupBidAmt": False},
                    {"nccKeywordId": "kw-bad", "keyword": "텀블러", "useGroupBidAmt": True},
                    {"nccKeywordId": "kw-small", "keyword": "텀블러 각인"},
                    {"nccKeywordId": "kw-none", "keyword": "안쓰는 키워드"}]
        if path == "/stats":
            ids = params["ids"].split(",")
            tr = params["timeRange"]
            self.stat_calls.append((ids, tr))
            one_day = tr["since"] == tr["until"]
            k = 1 / 14 if one_day else 1
            table = {
                "kw-good": dict(impCnt=5000, clkCnt=200, salesAmt=100000, ccnt=20, convAmt=900000, avgRnk=4.2),
                "kw-bad": dict(impCnt=9000, clkCnt=300, salesAmt=200000, ccnt=0, convAmt=0, avgRnk=1.5),
                "kw-small": dict(impCnt=100, clkCnt=3, salesAmt=1500, ccnt=0, convAmt=0, avgRnk=6),
                "grp-2": dict(impCnt=20000, clkCnt=400, salesAmt=120000, ccnt=6, convAmt=400000, avgRnk=0),
                "cmp-1": dict(impCnt=14100, clkCnt=503, salesAmt=301500, ccnt=20, convAmt=900000),
                "cmp-2": dict(impCnt=20000, clkCnt=400, salesAmt=120000, ccnt=6, convAmt=400000),
            }
            return {"data": [{"id": i, **{f: v * k for f, v in table[i].items()}} for i in ids if i in table]}
        if path == "/keywordstool":
            return {"keywordList": [
                {"relKeyword": "유어팀텀블러", "monthlyPcQcCnt": 100, "monthlyMobileQcCnt": 900},
                {"relKeyword": "스텐텀블러", "monthlyPcQcCnt": "< 10", "monthlyMobileQcCnt": 2000, "compIdx": "높음"},
                {"relKeyword": "텀블러선물", "monthlyPcQcCnt": 500, "monthlyMobileQcCnt": 4500, "compIdx": "중간"},
            ]}
        raise AssertionError(path)


class SignatureTest(unittest.TestCase):
    def test_signature_matches_hmac(self):
        expect = base64.b64encode(hmac.new(b"secret", b"1700000000000.GET./ncc/campaigns", hashlib.sha256).digest()).decode()
        self.assertEqual(signature("secret", "1700000000000", "GET", "/ncc/campaigns"), expect)

    def test_request_headers_and_query(self):
        seen = {}

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass

        def opener(req, timeout):
            seen["url"], seen["headers"] = req.full_url, dict(req.header_items())
            return Resp(b'{"data": []}')

        api = NaverAds("KEY", "SEC", "999", min_interval=0, opener=opener)
        api.stats("123", ["a", "b"], "2026-11-01", "2026-11-14")
        q = urllib.parse.parse_qs(urllib.parse.urlparse(seen["url"]).query)
        self.assertEqual(q["ids"], ["a,b"])
        self.assertEqual(json.loads(q["timeRange"][0]), {"since": "2026-11-01", "until": "2026-11-14"})
        self.assertEqual(seen["headers"]["X-customer"], "123")
        ts = seen["headers"]["X-timestamp"]
        self.assertEqual(seen["headers"]["X-signature"], signature("SEC", ts, "GET", "/stats"))

    def test_to_num(self):
        self.assertEqual(to_num("< 10"), 5.0)
        self.assertEqual(to_num("1,200"), 1200.0)
        self.assertEqual(to_num(None), 0.0)


class AnalyzeTest(unittest.TestCase):
    def item(self, **kw):
        return Item(id="x", name="x", level="keyword", **kw)

    def test_verdicts(self):
        s = Settings(margin=25)            # 손익분기 ROAS 400%
        self.assertEqual(evaluate(self.item(clk=100, cost=10000, sales=60000), s).verdict, "증액")   # 600%
        self.assertEqual(evaluate(self.item(clk=100, cost=10000, sales=45000), s).verdict, "유지")   # 450%
        self.assertEqual(evaluate(self.item(clk=100, cost=10000, sales=30000), s).verdict, "감액")   # 300%
        self.assertEqual(evaluate(self.item(clk=100, cost=10000, sales=10000), s).verdict, "중단 검토")
        self.assertEqual(evaluate(self.item(clk=100, cost=10000, sales=0), s).verdict, "중단 검토")
        self.assertEqual(evaluate(self.item(clk=5, cost=1000, sales=0), s).verdict, "판단 보류")
        self.assertEqual(evaluate(self.item(clk=0, cost=0), s).verdict, "판단 보류")

    def test_profit_vat_and_organic(self):
        it = evaluate(self.item(clk=50, cost=10000, sales=100000), Settings(margin=20, organic=10, vat=True))
        self.assertAlmostEqual(it.cost, 11000)
        self.assertAlmostEqual(it.real, 90000)
        self.assertAlmostEqual(it.profit, 90000 * 0.2 - 11000)

    def test_settings_from_dict_rejects_bad_values(self):
        s = Settings.from_dict({"margin": "abc", "organic": 200, "minClicks": "50", "vat": 1})
        self.assertEqual((s.margin, s.organic, s.min_clicks, s.vat), (25.0, 0.0, 50, True))

    def test_summary(self):
        s = Settings(margin=25)
        items = [self.item(clk=100, cost=10000, sales=0), self.item(clk=100, cost=10000, sales=60000)]
        res = analyze(items, s)
        self.assertEqual(res["byVerdict"]["중단 검토"]["count"], 1)
        self.assertEqual(res["saving"], 10000)
        text = "\n".join(rule_summary(res, s, "키워드"))
        self.assertIn("끄기를 검토할 키워드 1개", text)


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.rep = build_report(self.api, {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30))

    def test_period(self):
        self.assertEqual(self.rep["period"], {"since": "2026-11-16", "until": "2026-11-29", "days": 14})
        self.assertEqual(len(self.rep["daily"]), 14)

    def test_items_and_verdicts(self):
        v = {i["id"]: i["verdict"] for i in self.rep["items"]}
        self.assertEqual(v["kw-good"], "증액")          # 900%
        self.assertEqual(v["kw-bad"], "중단 검토")      # 매출 0, 클릭 300
        self.assertEqual(v["kw-small"], "판단 보류")    # 클릭 3
        self.assertEqual(v["grp-2"], "감액")            # 쇼핑: 333%
        self.assertNotIn("kw-none", v)                  # 노출 0 은 제외
        good = next(i for i in self.rep["items"] if i["id"] == "kw-good")
        self.assertIn("순위 올릴 여지", good["note"])
        self.assertEqual(good["bid"], 700)
        self.assertEqual(self.rep["items"][0]["id"], "kw-bad")   # 광고비 큰 순

    def test_campaigns_skip_deleted(self):
        self.assertEqual({c["name"] for c in self.rep["campaigns"]}, {"파워링크_일반", "쇼핑검색"})

    def test_suggestions_exclude_existing(self):
        kws = [s["keyword"] for s in self.rep["suggestions"]]
        self.assertEqual(kws, ["텀블러선물", "스텐텀블러"])
        self.assertEqual(self.rep["suggestions"][1]["monthly"], 2005)

    def test_report_is_json_and_mail_renders(self):
        json.dumps(self.rep, ensure_ascii=False)
        html = build_html(self.rep, "https://x/r/tok", ["첫 줄 <b>", "둘째"])
        self.assertIn("&lt;b&gt;", html)            # 코멘트는 이스케이프
        self.assertIn("https://x/r/tok", html)
        self.assertIn("<https://x/r/tok>", build_text(self.rep, "https://x/r/tok", ["a"]))


if __name__ == "__main__":
    unittest.main()
