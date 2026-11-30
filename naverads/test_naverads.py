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

from alerts import find_alerts                                        # noqa: E402
from analyze import Item, Settings, analyze, evaluate, rule_summary  # noqa: E402
from collect import build_report                                      # noqa: E402
from mailer import build_html, build_text                             # noqa: E402
from naver_api import NaverAds, signature, to_num                     # noqa: E402
from numcheck import unknown_numbers                                  # noqa: E402
from insights import parse_search_terms                               # noqa: E402
from calibrate import tune                                            # noqa: E402
from tracking import assess                                           # noqa: E402
import urllib.error                                                   # noqa: E402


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
            if params.get("breakdown") == "hh24":
                return {"data": [{"id": "cmp-1", "breakdowns": [
                    {"name": "02", "salesAmt": 100000, "clkCnt": 100, "ccnt": 0, "convAmt": 0},
                    {"name": "20", "salesAmt": 150000, "clkCnt": 300, "ccnt": 20, "convAmt": 900000}]}]}
            if params.get("breakdown") == "pcMblTp":
                return {"data": [{"id": "cmp-1", "pcMblTp": "P", "salesAmt": 200000, "clkCnt": 300, "ccnt": 2, "convAmt": 100000},
                                 {"id": "cmp-1", "pcMblTp": "M", "salesAmt": 100000, "clkCnt": 200, "ccnt": 18, "convAmt": 800000}]}
            one_day = tr["since"] == tr["until"]
            k = 1 / 14 if one_day else 1
            table = {
                "kw-good": dict(impCnt=5000, clkCnt=200, salesAmt=100000, ccnt=20, convAmt=900000, avgRnk=4.2),
                "kw-bad": dict(impCnt=9000, clkCnt=300, salesAmt=200000, ccnt=0, convAmt=0, avgRnk=1.5),
                "kw-small": dict(impCnt=100, clkCnt=3, salesAmt=1500, ccnt=0, convAmt=0, avgRnk=6),
                "grp-2": dict(impCnt=20000, clkCnt=400, salesAmt=120000, ccnt=6, convAmt=400000, avgRnk=0),
                "cmp-1": dict(impCnt=14100, clkCnt=503, salesAmt=301500, ccnt=20, convAmt=900000),
                "cmp-2": dict(impCnt=20000, clkCnt=400, salesAmt=120000, ccnt=6, convAmt=400000),
                "nad-a1": dict(impCnt=5000, clkCnt=250),
                "nad-a2": dict(impCnt=4000, clkCnt=40),
                "nad-p1": dict(impCnt=12000, clkCnt=300, salesAmt=60000, ccnt=6, convAmt=400000),
                "nad-p2": dict(impCnt=8000, clkCnt=100, salesAmt=60000, ccnt=0, convAmt=0),
            }
            return {"data": [{"id": i, **{f: v * k for f, v in table[i].items()}} for i in ids if i in table]}
        if path == "/ncc/ads":
            return {"grp-1": [{"nccAdId": "nad-a1", "type": "TEXT_45", "ad": {"headline": "유어팀 텀블러", "description": "스텐 텀블러 각인 가능"}},
                              {"nccAdId": "nad-a2", "type": "TEXT_45", "ad": {"headline": "텀블러 판매", "description": "텀블러 팝니다"}}],
                    "grp-2": [{"nccAdId": "nad-p1", "type": "SHOPPING_PRODUCT_AD", "referenceData": {"productName": "보온 텀블러 500ml"}},
                              {"nccAdId": "nad-p2", "type": "SHOPPING_PRODUCT_AD", "referenceData": {"productName": "머그컵"}}]
                    }[params["nccAdgroupId"]]
        if path == "/billing/bizmoney":
            return {"bizmoney": 15000}
        if path == "/keywordstool":
            return {"keywordList": [
                {"relKeyword": "유어팀텀블러", "monthlyPcQcCnt": 100, "monthlyMobileQcCnt": 900},
                {"relKeyword": "스텐텀블러", "monthlyPcQcCnt": "< 10", "monthlyMobileQcCnt": 2000, "compIdx": "높음"},
                {"relKeyword": "텀블러선물", "monthlyPcQcCnt": 500, "monthlyMobileQcCnt": 4500, "compIdx": "중간"},
            ]}
        raise AssertionError(path)


def _fake_stat_report(self, cid, report_tp, day, wait=60.0):
    self.calls += 1
    # 날짜, 고객, 캠페인, 광고그룹, 검색어, 매체코드, 기기, 노출, 클릭, 비용
    return [["20261129", "1", "cmp-1", "grp-1", "텀블러 무료 나눔", "27758", "M", "300", "12", "6000"],
            ["20261129", "1", "cmp-1", "grp-1", "텀블러 도매", "27758", "P", "200", "5", "4000"],
            ["20261129", "1", "cmp-1", "grp-1", "유어팀 텀블러", "27758", "M", "900", "60", "30000"],
            ["깨진 줄"]]


FakeAPI.stat_report = _fake_stat_report
FakeAPI.position_bids = lambda self, cid, targets, device="MOBILE", chunk=50: (
    setattr(self, "pos_targets", targets) or {k: 900 for k in targets})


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


class OfficialSampleTest(unittest.TestCase):
    """네이버 공식 예제(naver/searchad-apidoc)와 맞춘 부분."""

    def opener_seq(self, handler):
        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass
        seen = self.seen = []

        def op(req, timeout):
            seen.append(req)
            out = handler(req, len(seen))
            if isinstance(out, Exception):
                raise out
            return Resp(out if isinstance(out, bytes) else json.dumps(out).encode())
        return op

    def test_stat_report_flow(self):
        def h(req, n):
            u = req.full_url
            if req.get_method() == "POST":
                return {"reportJobId": 7, "status": "REGIST"}
            if u.endswith("/stat-reports/7") and req.get_method() == "GET":
                return {"status": "WAITING"} if n == 2 else {"status": "BUILT", "downloadUrl": "https://api.searchad.naver.com/report-download?authtoken=x"}
            if "report-download" in u:
                return "20261129\t1\tcmp-1\tgrp-1\t검색어\t1\tM\t10\t2\t300\n".encode()
            if req.get_method() == "DELETE":
                return b""
            raise AssertionError(u)
        api = NaverAds("K", "SEC", "9", min_interval=0, opener=self.opener_seq(h))
        from unittest import mock
        with mock.patch("naver_api.time.sleep"):
            rows = api.stat_report("123", "EXPKEYWORD", "2026-11-29")
        self.assertEqual(json.loads(self.seen[0].data), {"reportTp": "EXPKEYWORD", "statDt": "20261129"})
        dl = next(r for r in self.seen if "report-download" in r.full_url)
        hd = dict(dl.header_items())
        self.assertEqual(hd["X-signature"], signature("SEC", hd["X-timestamp"], "GET", "/report-download"))
        self.assertEqual(rows[0][4], "검색어")

    def test_stats_sends_all_days_and_falls_back_without_conv_amt(self):
        import urllib.error

        def h(req, n):
            q = urllib.parse.parse_qs(urllib.parse.urlparse(req.full_url).query)
            self.assertEqual(q["timeIncrement"], ["allDays"])
            if "convAmt" in q["fields"][0]:
                return urllib.error.HTTPError(req.full_url, 400, "bad", {}, io.BytesIO(b'{"code":11001}'))
            return {"data": [{"id": "a", "salesAmt": 100}]}
        api = NaverAds("K", "S", "9", min_interval=0, opener=self.opener_seq(h))
        res = api.stats("1", ["a"], "2026-11-01", "2026-11-02")
        self.assertEqual(res["a"]["salesAmt"], 100)
        self.assertTrue(api.no_conv_amt)
        api.stats("1", ["a"], "2026-11-01", "2026-11-02")       # 다음부터는 처음부터 빼고 부름
        self.assertEqual(len(self.seen), 3)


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


class EfficiencyModeTest(unittest.TestCase):
    """전환 추적이 없는 계정은 증액·중단 없이 효율로만 판단."""

    def test_no_conversion_account(self):
        s = Settings(margin=25, min_clicks=30)
        items = [
            Item(id="a", name="비싼", level="keyword", imp=10000, clk=100, cost=200000, rank=3),   # 클릭당 2000, CTR 1%
            Item(id="b", name="싼", level="keyword", imp=2000, clk=100, cost=50000, rank=3),       # 클릭당 500, CTR 5%
            Item(id="c", name="1위", level="keyword", imp=3000, clk=100, cost=150000, rank=1.1),   # 클릭당 1500 (평균 약 1330)
            Item(id="d", name="적음", level="keyword", imp=100, clk=5, cost=5000),
        ]
        res = analyze(items, s)
        self.assertEqual(res["mode"], "efficiency")
        v = {it.id: it.verdict for it in res["items"]}
        self.assertEqual(v, {"a": "감액", "b": "유지", "c": "감액", "d": "판단 보류"})
        self.assertNotIn("중단 검토", v.values())
        self.assertEqual(res["lossCost"], 0)
        self.assertTrue(all(it.profit == 0 for it in res["items"]))
        text = "\n".join(rule_summary(res, s, "키워드"))
        self.assertIn("전환 추적", text)
        self.assertNotIn("손해", text)

    def test_with_conversion_stays_profit_mode(self):
        res = analyze([Item(id="a", name="a", level="keyword", clk=50, cost=1000, conv=1, sales=0)], Settings())
        self.assertEqual(res["mode"], "profit")


class AlertTest(unittest.TestCase):
    def day(self, cost, conv=1, sales=10000, clk=10):
        return {"date": "d", "cost": cost, "conv": conv, "sales": sales, "clk": clk}

    def test_spike(self):
        daily = [self.day(10000)] * 7 + [self.day(30000)]
        a = find_alerts(daily, has_conversion=True)
        self.assertEqual(len(a), 1)
        self.assertIn("3.0배", a[0]["title"])

    def test_small_spike_ignored(self):
        self.assertEqual(find_alerts([self.day(1000)] * 7 + [self.day(5000)], has_conversion=True), [])

    def test_stopped(self):
        daily = [self.day(10000)] * 7 + [self.day(0, conv=0, sales=0, clk=0)]
        titles = [x["title"] for x in find_alerts(daily, has_conversion=True)]
        self.assertTrue(any("노출·클릭되지 않음" in t for t in titles))

    def test_conversions_dried_up(self):
        daily = [self.day(10000)] * 5 + [self.day(10000, conv=0, sales=0)] * 3
        titles = [x["title"] for x in find_alerts(daily, has_conversion=True)]
        self.assertIn("최근 3일 전환 0건", titles)
        self.assertEqual(find_alerts(daily, has_conversion=False), [])   # 전환 추적 없는 계정은 안 봄

    def test_low_balance(self):
        daily = [self.day(10000)] * 8
        a = find_alerts(daily, has_conversion=True, bizmoney=5000)
        self.assertEqual(a[0]["level"], "높음")
        self.assertEqual(find_alerts(daily, has_conversion=True, bizmoney=25000)[0]["level"], "주의")
        self.assertEqual(find_alerts(daily, has_conversion=True, bizmoney=100000), [])
        self.assertEqual(find_alerts(daily, has_conversion=True, bizmoney=None), [])

    def test_report_has_alerts_and_mail_shows_them(self):
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        self.assertEqual(rep["mode"], "profit")
        self.assertTrue(any("비즈머니" in a["title"] for a in rep["alerts"]))   # 가짜 잔액 15,000원
        self.assertIn("비즈머니", build_html(rep, "https://x", ["a"]))
        self.assertIn("비즈머니", build_text(rep, "https://x", ["a"]))


class NumberCheckTest(unittest.TestCase):
    data = {"합계": {"cost": 421500, "sales": 1300000, "roas": 3.084}, "손익분기ROAS": 4.0, "어제": {"cost": 30107}}

    def test_accepts_real_numbers(self):
        text = ("광고비 421,500원, 전환매출 약 130만 원으로 ROAS 308%입니다. 손익분기 400%보다 낮습니다. "
                "어제는 3만 원을 썼습니다. 입찰가를 20% 낮추세요.")
        self.assertEqual(unknown_numbers(text, self.data), [])

    def test_flags_made_up_numbers(self):
        bad = unknown_numbers("광고비 999,000원, ROAS 512%입니다.", self.data)
        self.assertEqual(bad, ["999,000원", "512%"])

    def test_difference_allowed(self):
        self.assertEqual(unknown_numbers("매출이 광고비보다 878,500원 많습니다.", self.data), [])


class AICommentTest(unittest.TestCase):
    """실제 API 대신 가짜 클라이언트로 '틀린 숫자 → 다시 쓰기' 흐름을 확인."""

    def run_with(self, replies):
        import types
        from unittest import mock
        import ai
        calls = []

        class Block:
            def __init__(self, t): self.type, self.text = "text", t

        def create(**kw):
            calls.append(kw["messages"])
            return types.SimpleNamespace(stop_reason="end_turn", content=[Block(replies[len(calls) - 1])])

        fake = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(create=create)))
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "x"}), \
                mock.patch("anthropic.Anthropic", return_value=fake):
            return ai.write_comment(rep), calls

    def test_good_first_try(self):
        text, calls = self.run_with(["좋습니다. 입찰가를 20% 낮추세요."])
        self.assertEqual(len(calls), 1)
        self.assertTrue(text.startswith("좋습니다"))

    def test_retry_then_ok(self):
        text, calls = self.run_with(["광고비 7,777,777원", "광고비는 데이터대로 확인하세요."])
        self.assertEqual(len(calls), 2)
        self.assertIn("7,777,777원", calls[1][-1]["content"])
        self.assertEqual(text, "광고비는 데이터대로 확인하세요.")

    def test_still_wrong_falls_back(self):
        text, _ = self.run_with(["광고비 7,777,777원", "광고비 8,888,888원"])
        self.assertIsNone(text)


class FrequencyMonthlyTest(unittest.TestCase):
    def test_mail_day(self):
        import run
        mon, tue = dt.date(2026, 11, 30), dt.date(2026, 12, 1)
        high = [{"level": "높음"}]
        self.assertTrue(run.is_mail_day("daily", tue, []))
        self.assertTrue(run.is_mail_day("weekly", mon, []))
        self.assertFalse(run.is_mail_day("weekly", tue, []))
        self.assertTrue(run.is_mail_day("weekly", tue, high))        # 급한 신호는 바로
        self.assertFalse(run.is_mail_day("monthly", mon, [{"level": "주의"}]))
        self.assertTrue(run.is_mail_day("monthly", tue, high))
        self.assertTrue(run.is_mail_day("이상한값", tue, []))

    def test_monthly_target(self):
        import run
        from unittest import mock
        with mock.patch.dict("os.environ", {"MONTH": "", "MONTHLY": ""}):
            self.assertEqual(run.monthly_target(dt.date(2026, 12, 1)), (2026, 11))
            self.assertEqual(run.monthly_target(dt.date(2027, 1, 1)), (2026, 12))
            self.assertIsNone(run.monthly_target(dt.date(2026, 12, 2)))
        with mock.patch.dict("os.environ", {"MONTH": "2026-10"}):
            self.assertEqual(run.monthly_target(dt.date(2026, 12, 2)), (2026, 10))

    def test_monthly_report(self):
        from collect import build_monthly
        api = FakeAPI()
        rep = build_monthly(api, {"id": "1", "name": "샵"}, Settings(), 2026, 2)
        self.assertEqual(rep["kind"], "monthly")
        self.assertEqual(rep["month"], "2026-02")
        self.assertEqual(rep["period"], {"since": "2026-02-01", "until": "2026-02-28", "days": 28})
        self.assertEqual(len(rep["daily"]), 28)
        self.assertEqual(rep["prevMonth"]["month"], "2026-01")
        self.assertGreater(rep["prevMonth"]["cost"], 0)
        self.assertEqual(rep["alerts"], [])
        self.assertNotIn("_campaign_ids", rep)
        ranges = [tr for _, tr in api.stat_calls]
        self.assertIn({"since": "2026-01-01", "until": "2026-01-31"}, ranges)
        from mailer import build_monthly_html, build_monthly_text
        self.assertIn("2026년 2월", build_monthly_html(rep, "https://x/m"))
        self.assertIn("<https://x/m>", build_monthly_text(rep, "https://x/m"))

    def test_weekly_compare_in_mail(self):
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        self.assertEqual(set(rep["weekly"]), {"this", "prev"})
        self.assertIn("지난주와 비교", build_html(rep, "https://x", ["a"], "weekly"))
        self.assertNotIn("지난주와 비교", build_html(rep, "https://x", ["a"]))

    def test_full_run_with_monthly(self):
        """실행 전체: 주기·월말 보고서가 업로드·메일까지 이어지는지 (가짜 네이버·홈페이지·메일)."""
        import run
        from unittest import mock
        puts, sent = [], []

        class FakeDash:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, clients):
                return {"added": 0, "clients": {"111": {"enabled": True, "email": "a@b.c", "token": "tok",
                                                         "frequency": "weekly", "margin": 25}}}
            def put_report(self, cid, rep): puts.append(("daily", cid))
            def put_monthly(self, cid, m, rep): puts.append(("monthly", cid, m))

        class FakeMailer:
            def __init__(self, *a): pass
            def send(self, msg, to): sent.append(msg["Subject"])
            def close(self): pass

        envs = {"MODE": "send", "NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1",
                "DASHBOARD_URL": "u", "DASHBOARD_TOKEN": "t", "SMTP_USER": "u", "SMTP_PASS": "p",
                "REPORT_TO": "", "MONTH": "", "MONTHLY": "", "ONLY": "", "ANTHROPIC_API_KEY": ""}
        class Tue(dt.datetime):
            @classmethod
            def now(cls, tz=None): return dt.datetime(2026, 12, 1, 7, 20, tzinfo=tz)
        with mock.patch.dict("os.environ", envs), mock.patch.object(run, "NaverAds", lambda *a, **k: FakeAPI()), \
                mock.patch.object(run, "Dashboard", FakeDash), mock.patch.object(run, "Mailer", FakeMailer), \
                mock.patch.object(run.dt, "datetime", Tue), mock.patch.object(run.time, "sleep", lambda s: None), \
                mock.patch("builtins.print"):
            run.main()
        self.assertEqual(puts, [("daily", "111"), ("monthly", "111", "2026-11")])
        # 12/1(화): 주간 고객은 평소엔 안 보내지만 가짜 계정 비즈머니 잔액 부족(높음)이라 바로 보냄 + 월간 보고서
        self.assertEqual(len(sent), 2)
        self.assertIn("확인 필요", sent[0])
        self.assertIn("2026년 11월", sent[1])


class InsightsTest(unittest.TestCase):
    def setUp(self):
        self.rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))

    def test_breakdowns(self):
        b = self.rep["breakdown"]
        self.assertEqual([r["key"] for r in b["weekday"]], ["월", "화", "수", "목", "금", "토", "일"])
        self.assertEqual({r["key"]: r["roas"] for r in b["device"]}, {"PC": 0.5, "모바일": 8.0})
        self.assertEqual([r["key"] for r in b["hour"]], ["02", "20"])
        titles = [i["title"] for i in self.rep["insights"]]
        self.assertIn("기기 손해 구간: PC", titles)
        self.assertIn("시간대 잘 되는 구간: 20시", titles)

    def test_shopping_products(self):
        self.assertEqual([(p["name"], p["verdict"]) for p in self.rep["shoppingProducts"]],
                         [("보온 텀블러 500ml", "증액"), ("머그컵", "중단 검토")])

    def test_negative_keywords(self):
        terms = {n["term"]: n for n in self.rep["negativeKeywords"]}
        self.assertEqual(set(terms), {"텀블러 무료 나눔", "텀블러 도매"})   # 등록 키워드 '유어팀 텀블러' 는 제외
        self.assertEqual((terms["텀블러 무료 나눔"]["clk"], terms["텀블러 무료 나눔"]["cost"]), (24, 12000))

    def test_parse_search_terms_rejects_garbage(self):
        self.assertEqual(parse_search_terms([["x"], ["grp-1", "검색어", "1", "2"]]), [])

    def test_low_ctr_ad(self):
        self.assertEqual([a["adId"] for a in self.rep["adCopy"]], ["nad-a2"])
        self.assertEqual(self.rep["adCopy"][0]["suggestions"], [])     # AI 키 없음 → 제안 없음

    def test_efficiency_account_has_no_profit_insights(self):
        class NoConv(FakeAPI):
            def get(self, path, customer_id=None, **params):
                res = super().get(path, customer_id, **params)
                if path == "/stats":
                    for row in res.get("data", []):
                        for k in ("ccnt", "convAmt"):
                            row.pop(k, None)
                        for sub in row.get("breakdowns", []):
                            sub["ccnt"] = sub["convAmt"] = 0
                return res
        rep = build_report(NoConv(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        self.assertEqual(rep["mode"], "efficiency")
        self.assertFalse([i for i in rep["insights"] if i["type"] in ("device", "hour", "weekday")])

    def test_failed_extra_does_not_break_report(self):
        class Broken(FakeAPI):
            def stats_breakdown(self, *a, **k):
                raise RuntimeError("boom")
        rep = build_report(Broken(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        self.assertIn("시간대 분석 실패: RuntimeError", rep["diagnostics"])
        self.assertTrue(rep["items"])

    def test_ad_copy_ai_length_filter(self):
        import types
        from unittest import mock
        import ai
        out = json.dumps({"ads": [{"adId": "nad-a2", "suggestions": [
            {"headline": "스텐 텀블러 판매", "description": "각인 가능한 스텐 텀블러"},
            {"headline": "아주아주아주아주아주긴제목입니다요", "description": "x"}]},
            {"adId": "모르는광고", "suggestions": [{"headline": "a", "description": "b"}]}]})
        fake = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(
            create=lambda **kw: types.SimpleNamespace(stop_reason="end_turn",
                                                      content=[types.SimpleNamespace(type="text", text=out)]))))
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "x"}), mock.patch("anthropic.Anthropic", return_value=fake):
            res = ai.suggest_ad_copy([{"adId": "nad-a2", "campaign": "c", "adgroup": "g", "headline": "h",
                                       "description": "d", "ctr": 0.01, "groupCtr": 0.03}])
        self.assertEqual(res, {"nad-a2": [{"headline": "스텐 텀블러 판매", "description": "각인 가능한 스텐 텀블러"}]})


class ChannelsTest(unittest.TestCase):
    """메타·구글·스마트스토어 — 가짜 서버 응답으로 (실제 키 없이)."""

    def opener(self, routes):
        seen = self.seen = []

        class Resp(io.BytesIO):
            def __enter__(self): return self
            def __exit__(self, *a): pass

        def op(req, timeout):
            seen.append((req.get_method(), req.full_url, dict(req.header_items()), req.data))
            for prefix, body in routes:
                if req.full_url.startswith(prefix):
                    return Resp(json.dumps(body(req) if callable(body) else body).encode())
            raise AssertionError(req.full_url)
        return op

    def base_report(self):
        return {"client": {"id": "111", "name": "샵"}, "period": {"since": "2026-11-16", "until": "2026-11-17"},
                "totals": {"cost": 100000, "sales": 900000}}

    def test_nothing_configured(self):
        from unittest import mock
        import channels
        rep = self.base_report()
        with mock.patch.dict("os.environ", {"META_ACCESS_TOKEN": "", "SMARTSTORE_APPS": ""}):
            channels.attach(rep, {"metaAccountId": "123"}, Settings(), self.opener([]))
        self.assertNotIn("channels", rep)
        self.assertNotIn("store", rep)

    def test_meta(self):
        from unittest import mock
        import channels
        page2 = "https://graph.facebook.com/next-page"
        routes = [(page2, {"data": [{"date_start": "2026-11-17", "campaign_name": "리타겟", "spend": "50000",
                                     "clicks": "100", "impressions": "9000",
                                     "actions": [{"action_type": "omni_purchase", "value": "2"},
                                                 {"action_type": "purchase", "value": "2"}],
                                     "action_values": [{"action_type": "omni_purchase", "value": "60000"}]}]}),
                  ("https://graph.facebook.com/", {"data": [{"date_start": "2026-11-16", "campaign_name": "리타겟",
                                                             "spend": "50000", "clicks": "100", "impressions": "9000"}],
                                                   "paging": {"next": page2}})]
        rep = self.base_report()
        with mock.patch.dict("os.environ", {"META_ACCESS_TOKEN": "tok", "SMARTSTORE_APPS": ""}):
            channels.attach(rep, {"metaAccountId": "123"}, Settings(margin=25), self.opener(routes))
        m = rep["channels"]["meta"]
        self.assertEqual(m["totals"]["cost"], 100000)
        self.assertEqual(m["totals"]["conv"], 2)          # omni_purchase 와 purchase 를 두 번 세지 않음
        self.assertEqual(m["totals"]["sales"], 60000)
        self.assertEqual(len(m["daily"]), 2)
        self.assertIn("act_123/insights", self.seen[0][1])
        self.assertTrue(any(i["title"] == "메타 광고가 손해 구간" for i in rep["insights"]))

    def test_google(self):
        from unittest import mock
        import channels
        routes = [("https://oauth2.googleapis.com/token", {"access_token": "at"}),
                  ("https://googleads.googleapis.com/", [{"results": [
                      {"campaign": {"name": "검색"}, "segments": {"date": "2026-11-16"},
                       "metrics": {"costMicros": "30000000000", "clicks": "50", "impressions": "1000",
                                   "conversions": 3.0, "conversionsValue": 300000.0}}]}])]
        env = {"GOOGLE_ADS_DEVELOPER_TOKEN": "dev", "GOOGLE_ADS_CLIENT_ID": "c", "GOOGLE_ADS_CLIENT_SECRET": "s",
               "GOOGLE_ADS_REFRESH_TOKEN": "r", "GOOGLE_ADS_LOGIN_CUSTOMER_ID": "123-456-7890",
               "META_ACCESS_TOKEN": "", "SMARTSTORE_APPS": ""}
        rep = self.base_report()
        with mock.patch.dict("os.environ", env):
            channels.attach(rep, {"googleCustomerId": "111-222-3333"}, Settings(), self.opener(routes))
        g = rep["channels"]["google"]
        self.assertEqual(g["totals"]["cost"], 30000)
        self.assertEqual(g["campaigns"][0]["verdict"], "증액")   # ROAS 1000% (손익분기 400%)
        method, url, headers, body = self.seen[1]
        self.assertIn("/customers/1112223333/googleAds:searchStream", url)
        self.assertEqual(headers["Login-customer-id"], "1234567890")
        self.assertIn("BETWEEN '2026-11-16' AND '2026-11-17'", json.loads(body)["query"])

    def test_store(self):
        from unittest import mock
        import channels
        calls = {"n": 0}

        def statuses(req):
            calls["n"] += 1
            return {"data": {"lastChangeStatuses": [{"productOrderId": f"po{calls['n']}"}]}}
        routes = [("https://api.commerce.naver.com/external/v1/oauth2/token", {"access_token": "at"}),
                  ("https://api.commerce.naver.com/external/v1/pay-order/seller/product-orders/last-changed", statuses),
                  ("https://api.commerce.naver.com/external/v1/pay-order/seller/product-orders/query",
                   {"data": [{"productOrder": {"totalPaymentAmount": 300000}, "order": {"paymentDate": "2026-11-16T10:00:00.0+09:00"}},
                             {"productOrder": {"totalPaymentAmount": 200000}, "order": {"paymentDate": "2026-11-17T10:00:00.0+09:00"}}]})]
        rep = self.base_report()
        apps = json.dumps({"111": {"clientId": "cid", "clientSecret": "$2a$04$abcdefghijklmnopqrstuu"}})
        with mock.patch.dict("os.environ", {"SMARTSTORE_APPS": apps, "META_ACCESS_TOKEN": ""}):
            channels.attach(rep, {}, Settings(), self.opener(routes))
        st = rep["store"]
        self.assertEqual(st["totals"], {"orders": 2, "sales": 500000})
        self.assertEqual(st["adShare"], 0.2)
        titles = [i["title"] for i in rep["insights"]]
        self.assertIn("네이버 광고 전환매출이 실제 스토어 매출보다 큼", titles)
        token_req = self.seen[0]
        self.assertIn(b"client_secret_sign=", token_req[3])

    def test_failure_is_soft(self):
        from unittest import mock
        import channels
        rep = self.base_report()
        with mock.patch.dict("os.environ", {"META_ACCESS_TOKEN": "tok", "SMARTSTORE_APPS": "{깨짐"}):
            channels.attach(rep, {"metaAccountId": "1"}, Settings(), self.opener([]))
        self.assertIn("메타 수집 실패: AssertionError", rep["diagnostics"])
        self.assertIn("SMARTSTORE_APPS 형식 오류", rep["diagnostics"])


class AlimtalkTest(unittest.TestCase):
    def test_rules(self):
        import run
        sent = []

        class D:
            def __init__(self, res): self.res = res
            def notify(self, cid, p): sent.append(p); return self.res
        on = {"alimtalk": True, "phone": "01012345678"}
        self.assertEqual(run.send_alimtalk(D({"ok": True}), "1", on, "send", "daily", "t", ["a"], "l"), " · 알림톡")
        self.assertEqual(run.send_alimtalk(D({"ok": False, "reason": "template_not_configured"}), "1", on, "send",
                                           "daily", "t", ["a"], "l"), " · 알림톡 안 보냄(template_not_configured)")
        self.assertEqual(run.send_alimtalk(D({"ok": True}), "1", on, "test", "daily", "t", ["a"], "l"), "")
        self.assertEqual(run.send_alimtalk(D({"ok": True}), "1", {"alimtalk": True}, "send", "daily", "t", ["a"], "l"), "")
        self.assertEqual(len(sent), 2)

    def test_lines_short(self):
        import run
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        lines = run.alimtalk_lines(rep, ["코멘트 첫 줄" * 30, "둘째"])
        self.assertTrue(lines[0].startswith("⚠️"))
        self.assertLessEqual(len(lines), 5)
        self.assertTrue(all(len(l) <= 120 for l in lines))


class BidSuggestionTest(unittest.TestCase):
    def test_suggested_bids(self):
        api = FakeAPI()
        rep = build_report(api, {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        good = next(i for i in rep["items"] if i["id"] == "kw-good")       # 증액, 평균 4.2위, 입찰가 700
        self.assertEqual(api.pos_targets, {"kw-good": 2})
        self.assertEqual(good["suggestedBid"], 900)                        # 2위 예상 900원 (+30% 이내 910)
        self.assertIn("2위 예상 입찰가 900원", good["note"])
        self.assertEqual(good["action"], "입찰가 700원 → 900원")
        bad = next(i for i in rep["items"] if i["id"] == "kw-bad")         # 중단 검토 → 입찰가 추천 없음
        self.assertEqual(bad["suggestedBid"], 0)

    def test_caps_and_fallback(self):
        from collect import suggest_bids

        class Api:
            def position_bids(self, cid, targets, device="MOBILE"):
                return {"a": 100, "b": 5000}
        s = Settings()
        a = Item(id="a", name="a", level="keyword", bid=1000, rank=1.2, verdict="감액")
        b = Item(id="b", name="b", level="keyword", bid=1000, rank=6, verdict="증액")
        c = Item(id="c", name="c", level="keyword", bid=1000, rank=3, verdict="감액")
        suggest_bids(Api(), "1", [a, b, c], s)
        self.assertEqual(a.suggested_bid, 700)      # 예상 100원이지만 한 번에 −30% 까지만
        self.assertEqual(b.suggested_bid, 1300)     # 예상 5000원이지만 +30% 까지만
        self.assertEqual(c.suggested_bid, 800)      # 예상치 없음 → 조정폭 20%


class EffectivenessTest(unittest.TestCase):
    """승인형 적용에 필요한 번호, 전환 추적 점검, 성과 증명, 기준값 자동 조정."""

    def test_items_carry_ids_for_apply(self):
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        kw = next(i for i in rep["items"] if i["id"] == "kw-bad")
        self.assertEqual((kw["campaignId"], kw["adgroupId"], kw["useGroupBid"]), ("cmp-1", "grp-1", True))
        prod = next(p for p in rep["shoppingProducts"] if p["id"] == "nad-p2")
        self.assertEqual(prod["adgroupId"], "grp-2")

    def test_tuned_settings_change_verdicts(self):
        s = Settings.from_dict({"tuning": {"upRatio": 1.1, "downRatio": 0.8, "step": 0.25}})
        self.assertEqual((s.up_ratio, s.down_ratio, s.step), (1.1, 0.8, 0.25))
        it = evaluate(Item(id="x", name="x", level="keyword", clk=100, cost=10000, sales=46000), s)   # 460% ≥ 400%×1.1
        self.assertEqual(it.verdict, "증액")
        self.assertEqual(it.action, "입찰가·예산 +25% 올리기")
        bad = Settings.from_dict({"tuning": {"upRatio": 9, "downRatio": "x"}})
        self.assertEqual((bad.up_ratio, bad.down_ratio), (1.3, 0.7))

    def act(self, action, before, after):
        return {"action": action, "before": {"profitPerDay": before}, "after": {"profitPerDay": after}}

    def test_tune_rules(self):
        good_cuts = [self.act("bid_down", -1000, 0)] * 5
        t = tune(None, good_cuts, [])
        self.assertEqual((t["downRatio"], t["step"], t["upRatio"]), (0.75, 0.25, 1.3))
        self.assertEqual(t["basis"]["scope"], "이 고객사")
        bad_ups = [self.act("bid_up", 1000, 500)] * 5
        self.assertEqual(tune(None, bad_ups, [])["upRatio"], 1.4)
        self.assertIsNone(tune(None, good_cuts[:3], []))                       # 근거 부족
        self.assertEqual(tune(None, good_cuts[:3], good_cuts)["basis"]["scope"], "전체 고객사")
        self.assertIsNone(tune(t, good_cuts, []))                              # 같은 근거로 또 조정 안 함
        self.assertIsNone(tune(None, [{"action": "bid_down", "before": {}, "after": None}] * 9, []))
        edge = tune({"downRatio": 0.85, "step": 0.3, "upRatio": 1.3}, good_cuts, [])
        self.assertIsNone(edge)                                                # 범위 끝이면 그대로

    def test_tracking_pages(self):
        class Resp(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): pass
        pages = {"https://shop.example.com/a": b'<meta name="viewport"><script src="//wcs.naver.net/wcslog.js"></script>',
                 "http://old.example.com/": b"<html>no script</html>"}

        def opener(req, timeout):
            if req.full_url in pages:
                return Resp(pages[req.full_url])
            raise urllib.error.HTTPError(req.full_url, 404, "nf", {}, None)
        urls = ["https://shop.example.com/a", "https://shop.example.com/a/", "http://old.example.com/",
                "https://gone.example.com/", "https://smartstore.naver.com/x", "javascript:void(0)"]
        r = assess(urls, has_conversion=False, opener=opener)
        self.assertEqual(len(r["pages"]), 4)                                   # 같은 주소·이상한 주소 제외
        self.assertEqual(r["status"], "broken")                               # 공통 스크립트 있는 페이지가 있음
        by = {p["url"]: p for p in r["pages"]}
        self.assertTrue(by["https://shop.example.com/a"]["ok"])
        self.assertTrue(any("https 가 아님" in n for n in by["http://old.example.com/"]["notes"]))
        self.assertEqual(by["https://gone.example.com/"]["status"], 404)
        self.assertTrue(by["https://smartstore.naver.com/x"]["smartstore"])
        self.assertIn("오류가 나는 광고 페이지가 1곳", r["summary"])
        self.assertEqual(assess(["http://old.example.com/"], False, opener)["status"], "missing")
        self.assertEqual(assess(["http://old.example.com/"], True, opener)["status"], "ok")
        self.assertEqual(assess([], True)["status"], "unknown")

    def test_baseline(self):
        from collect import add_baseline
        api = FakeAPI()
        rep = build_report(api, {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        add_baseline(api, rep, "2026-11-01", Settings())
        self.assertEqual(rep["baseline"]["since"], "2026-10-02")
        self.assertEqual(rep["baseline"]["until"], "2026-10-31")
        self.assertEqual(rep["baseline"]["perDay"]["cost"], round(421500 / 30))
        self.assertEqual(rep["recentPerDay"]["cost"], round(421500 / 14))
        fresh = build_report(api, {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        add_baseline(api, fresh, "2026-11-25", Settings())                      # 시작 14일 전이면 비교 안 함
        self.assertNotIn("baseline", fresh)
        add_baseline(api, fresh, "엉망", Settings())


if __name__ == "__main__":
    unittest.main()
