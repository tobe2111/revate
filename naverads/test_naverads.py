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
import math
import os
import re
import socket
import sys
import types
import unittest
import unittest.mock
import urllib.parse
from pathlib import Path
from unittest import mock

# GitHub 실행 환경의 설정값(홈페이지 주소 · 연동 키 · AI 연결 번호 · 실행 종류 등)이 테스트에 섞이면
# 테스트가 진짜 홈페이지 · AI 를 부르고, 로컬에선 통과하는데 GitHub 에서만 실패한다. 테스트는 늘 빈 환경에서.
for _k in [k for k in os.environ if k.startswith(("NAVER_", "DASHBOARD_", "ANTHROPIC_", "ACTIONS_ID_TOKEN_", "SMTP_",
                                                   "META_", "GOOGLE_ADS_", "SMARTSTORE"))] + [
        "REPORT_TO", "MODE", "ONLY", "MONTH", "MONTHLY", "BACKTEST", "FORCE_RESEND", "SHARD", "SHARDS", "AI_MODEL"]:
    os.environ.pop(_k, None)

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


# 시험은 인터넷에 나가지 않음. 12-29: 가짜 계정 하나가 진짜 네이버 서버에 물어보고 있었음(답이 늦거나 끊기면 다시 묻고 쉬느라
# 시험이 몇십 분 걸리고, 아침 리포트 앞의 시험 단계도 함께 늦어짐). 나가려 하면 바로 막고, 다 끝난 뒤 실패로 알림
_NET, _NET_REAL = [], socket.getaddrinfo


def _no_net(host, *a, **k):
    _NET.append(str(host))
    raise RuntimeError("시험 중에는 인터넷에 나가지 않음")


def setUpModule():
    socket.getaddrinfo = _no_net


def tearDownModule():
    socket.getaddrinfo = _NET_REAL
    if _NET:
        raise AssertionError(f"시험이 인터넷에 나가려 함 {len(_NET)}번: {sorted(set(_NET))[:3]}")


class FakeAPI(NaverAds):
    """네이버 API 대신 정해진 데이터를 돌려줍니다."""

    def position_bids_kw(self, cid, targets, device="MOBILE", chunk=50):
        return {k: 300.0 for k in targets}

    def __init__(self):
        super().__init__("k", "s", "1", min_interval=0)
        self.stat_calls = []

    def get(self, path, customer_id=None, **params):
        self.calls += 1
        if path == "/customer-links":
            return [{"clientCustomerId": 111, "clientLoginId": "shop1"}]
        if path == "/ncc/campaigns":
            return [{"nccCampaignId": "cmp-1", "name": "파워링크_일반", "campaignTp": "WEB_SITE",
                     "useDailyBudget": True, "dailyBudget": 20000},
                    {"nccCampaignId": "cmp-2", "name": "쇼핑검색", "campaignTp": "SHOPPING"},
                    {"nccCampaignId": "cmp-x", "name": "삭제됨", "campaignTp": "WEB_SITE", "status": "DELETED"}]
        if path == "/ncc/adgroups":
            return {"cmp-1": [{"nccAdgroupId": "grp-1", "name": "그룹A", "bidAmt": 500}],
                    "cmp-2": [{"nccAdgroupId": "grp-2", "name": "텀블러 상품", "bidAmt": 300}]}[params["nccCampaignId"]]
        if path == "/ncc/keywords":
            return [{"nccKeywordId": "kw-good", "keyword": "유어팀 텀블러", "bidAmt": 700, "useGroupBidAmt": False},
                    {"nccKeywordId": "kw-bad", "keyword": "텀블러", "useGroupBidAmt": True, "nccQi": {"qiGrade": 4}, "adRelevanceScore": 2, "expectedClickScore": 5},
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
        if path == "/ncc/ad-extensions":
            return {"grp-1": [{"type": "POWER_LINK_IMAGE"}]}.get(params.get("ownerId"), [])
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


def _fake_stat_reports(self, cid, report_tp, days, wait=180.0):
    """전환 상세 보고서: kw-good 은 구매 20건(직접 15)·900,000원 + 회원가입 5건, grp-2 는 구매 6건 400,000원.
    통계의 전환 수(kw-good 20, grp-2 6)와 맞도록 날짜마다 나눠 담음 (14일 판정 기간 안 첫날에 몰아 넣음)."""
    self.calls += 1
    self.report_days = getattr(self, "report_days", {})
    self.report_days[report_tp] = days
    if report_tp == "EXPKEYWORD":      # 검색어 보고서: 최근 2일만 데이터
        return {day: (_fake_stat_report(self, cid, report_tp, day) if i < 2 else []) for i, day in enumerate(days)}
    if report_tp != "AD_CONVERSION_DETAIL" or getattr(self, "no_conv_report", False):
        return {}
    first = days[0].replace("-", "")
    # 날짜, 고객, 캠페인, 광고그룹, 키워드, 소재, 채널, 매체, 기기, 전환방식, 전환유형, 전환수, 전환매출
    rows = [
        [first, "1", "cmp-1", "grp-1", "kw-good", "nad-a1", "ch", "27758", "M", "1", "1", "15", "700000"],
        [first, "1", "cmp-1", "grp-1", "kw-good", "nad-a1", "ch", "27758", "M", "2", "1", "5", "200000"],
        [first, "1", "cmp-1", "grp-1", "kw-good", "nad-a1", "ch", "27758", "M", "1", "2", "5", "0"],
        [first, "1", "cmp-2", "grp-2", "-", "nad-p1", "ch", "27758", "M", "1", "1", "6", "400000"],
    ]
    return {day: (rows if i == 0 else []) for i, day in enumerate(days)}   # 나머지 날은 '데이터 없음' 


FakeAPI.stat_reports = _fake_stat_reports


def _fake_performance(self, cid, keyword_id, bids, device="MOBILE"):
    """입찰가가 오를수록 클릭이 늘지만 점점 덜 늘어나는(체감) 가짜 예상치."""
    self.calls += 1
    return [{"bid": b, "clicks": round(400 * (b / 700) ** 0.5), "cost": round(400 * (b / 700) ** 0.5 * b * 0.8),
             "impressions": 10000} for b in bids]


def _fake_breakdown_by_id(self, cid, ids, since, until, breakdown, fields=None):
    self.calls += 1
    # cmp-1: 18시까지만 노출 (예산 소진), cmp-2: 23시까지
    return {"cmp-1": {f"{h:02d}": {"impCnt": 100} for h in range(9, 18)},
            "cmp-2": {f"{h:02d}": {"impCnt": 100} for h in range(9, 24)}}


FakeAPI.performance = _fake_performance
FakeAPI.stats_breakdown_by_id = _fake_breakdown_by_id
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

    def test_prefetch_registers_all_report_types_at_once_and_reuses(self):
        ids = {}

        def h(req, n):
            u, m = req.full_url, req.get_method()
            if m == "POST":
                body = json.loads(req.data)
                jid = len(ids) + 1
                ids[jid] = body["reportTp"]
                return {"reportJobId": jid, "status": "REGIST"}
            if m == "GET" and "/stat-reports/" in u:
                return {"status": "BUILT", "downloadUrl": f"https://api.searchad.naver.com/report-download?j={u.rsplit('/', 1)[1]}"}
            if "report-download" in u:
                return f"{ids[int(u.rsplit('=', 1)[1])]}\tx\n".encode()
            if m == "DELETE":
                return b""
            raise AssertionError(u)
        api = NaverAds("K", "SEC", "9", min_interval=0, opener=self.opener_seq(h))
        from unittest import mock
        with mock.patch("naver_api.time.sleep"):
            api.prefetch_reports("1", {"EXPKEYWORD": ["2026-11-28", "2026-11-29"], "AD_CONVERSION_DETAIL": ["2026-11-29"]})
            posts_before = sum(1 for r in self.seen if r.get_method() == "POST")
            got = api.stat_reports("1", "EXPKEYWORD", ["2026-11-28", "2026-11-29"])
            conv = api.stat_reports("1", "AD_CONVERSION_DETAIL", ["2026-11-29"])
        self.assertEqual(posts_before, 3)                                       # 세 보고서를 한꺼번에 등록
        self.assertEqual(sum(1 for r in self.seen if r.get_method() == "POST"), 3)   # 뒤에서 다시 등록하지 않음
        self.assertEqual(got["2026-11-29"][0][0], "EXPKEYWORD")
        self.assertEqual(conv["2026-11-29"][0][0], "AD_CONVERSION_DETAIL")
        with mock.patch("naver_api.time.sleep"):
            api.stat_reports("1", "EXPKEYWORD", ["2026-11-27"])                # 미리 안 받은 날은 그대로 받음
        self.assertEqual(sum(1 for r in self.seen if r.get_method() == "POST"), 4)

    def test_many_reports_checked_by_one_list_call_over_http(self):
        # 네이버 명세(ncc-report.json): GET /stat-reports → ReportJobResponse 배열
        ids = {}

        def h(req, n):
            u, m = req.full_url, req.get_method()
            path = urllib.parse.urlparse(u).path
            if m == "POST":
                jid = len(ids) + 1
                ids[jid] = json.loads(req.data)["statDt"]
                return {"reportJobId": jid, "status": "REGIST"}
            if m == "GET" and path.endswith("/stat-reports"):
                return [{"reportJobId": j, "status": "BUILT", "statDt": d,
                         "downloadUrl": f"https://api.searchad.naver.com/report-download?j={j}"} for j, d in ids.items()]
            if m == "GET" and "/stat-reports/" in path:
                raise AssertionError("목록으로 봤는데 하나씩 또 물음")
            if "report-download" in u:
                return f"{ids[int(u.rsplit('=', 1)[1])]}\tx\n".encode()
            if m == "DELETE":
                return b""
            raise AssertionError(u)
        api = NaverAds("K", "SEC", "9", min_interval=0, opener=self.opener_seq(h))
        days = [f"2026-11-{d:02d}" for d in range(1, 11)]
        from unittest import mock
        with mock.patch("naver_api.time.sleep"):
            got = api.stat_reports("1", "AD_DETAIL", days)
        self.assertEqual(sorted(got), days)
        self.assertEqual(got["2026-11-03"][0][0], "20261103")
        self.assertEqual(sum(1 for r in self.seen if r.get_method() == "GET" and r.full_url.split("?")[0].endswith("/stat-reports")), 1)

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

    def test_zero_sales_needs_evidence_before_off(self):
        s = Settings(margin=25)
        # 그룹 평균 구매율 1%, 클릭 100번에 구매 0 은 우연일 수 있음(기대 1건) → 그렇다고 적음
        good = Item(id="g", name="g", level="keyword", campaign="c", adgroup="a", clk=2000, cost=200000, sales=2000000, conv=20)
        few = Item(id="f", name="f", level="keyword", campaign="c", adgroup="a", clk=100, cost=10000, sales=0, conv=0)
        analyze([good, few], s)
        self.assertIn(few.verdict, ("중단 검토", "감액"))        # 판정은 시뮬레이션 근거대로 유지
        self.assertIn("우연일 수도", few.note)
        # 클릭 400번(기대 4건)인데 0 이면 끄기 검토
        good2 = Item(id="g", name="g", level="keyword", campaign="c", adgroup="a", clk=2000, cost=200000, sales=2000000, conv=20)
        many = Item(id="m", name="m", level="keyword", campaign="c", adgroup="a", clk=400, cost=40000, sales=0, conv=0)
        analyze([good2, many], s)
        self.assertEqual(many.verdict, "중단 검토")
        self.assertNotIn("우연일 수도", many.note)


class ReportTest(unittest.TestCase):
    def setUp(self):
        self.api = FakeAPI()
        self.rep = build_report(self.api, {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30))

    def test_period(self):
        # 판정은 어제까지 28일 (최근 2일의 전환 지연은 계정 데이터로 보정), 그래프는 14일, 최근 2일은 '집계 중'
        self.assertEqual(self.rep["period"], {"since": "2026-11-02", "until": "2026-11-29", "days": 28, "lagDays": 0})
        self.assertEqual(len(self.rep["daily"]), 14)
        self.assertEqual(self.rep["daily"][-1]["date"], "2026-11-29")
        self.assertEqual([r.get("partial", False) for r in self.rep["daily"][-3:]], [False, True, True])
        self.assertIn("lagCorrection", self.rep)

    def test_items_and_verdicts(self):
        v = {i["id"]: i["verdict"] for i in self.rep["items"]}
        self.assertEqual(v["kw-good"], "감액")          # 900% 로 이익이지만, 입찰가별 예상치상 낮추면 더 남음
        self.assertEqual(v["kw-bad"], "중단 검토")      # 매출 0, 클릭 300
        self.assertEqual(v["kw-small"], "판단 보류")    # 클릭 3
        self.assertEqual(v["grp-2"], "감액")            # 쇼핑: 333%
        self.assertNotIn("kw-none", v)                  # 노출 0 은 제외
        good = next(i for i in self.rep["items"] if i["id"] == "kw-good")
        self.assertIn("이익은 나지만 입찰가를 낮추면 더 남음", good["note"])
        self.assertEqual(good["bid"], 700)
        self.assertEqual(self.rep["items"][0]["id"], "kw-bad")   # 광고비 큰 순

    def test_campaigns_skip_deleted(self):
        self.assertEqual({c["name"] for c in self.rep["campaigns"]}, {"파워링크_일반", "쇼핑검색"})

    def test_suggestions_exclude_existing(self):
        kws = [s["keyword"] for s in self.rep["suggestions"]]
        self.assertEqual(kws, ["텀블러선물", "스텐텀블러"])
        self.assertEqual(self.rep["suggestions"][1]["monthly"], 2005)

    def test_no_margin_hides_provisional_profit(self):
        from mailer import build_text
        from run import alimtalk_lines
        import copy
        rep = copy.deepcopy(self.rep)
        rep["mode"] = "profit"
        rep["settings"]["marginConfirmed"] = False
        html = build_html(rep, "https://x/r/tok", ["a"])
        self.assertIn("마진율 입력 전", html)
        self.assertIn("숫자 하나만 넣으면", html)
        self.assertNotIn("실제 남은 돈", html)
        self.assertNotIn("손해 중인 광고비", html)
        self.assertNotIn("실제 남은 돈", build_text(rep, "https://x", ["a"]))
        self.assertIn("구매 매출", " ".join(alimtalk_lines(rep, ["a"])))
        rep["settings"]["marginConfirmed"] = True
        self.assertIn("실제 남은 돈", build_html(rep, "https://x/r/tok", ["a"]))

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
        self.assertEqual(v, {"a": "감액", "b": "증액", "c": "감액", "d": "판단 보류"})   # b: 클릭률 2.5배 · 싼 클릭 → 증액 (홈페이지가 줄인 만큼만)
        self.assertNotIn("중단 검토", v.values())
        self.assertEqual(res["lossCost"], 0)
        self.assertTrue(all(it.profit == 0 for it in res["items"]))
        text = "\n".join(rule_summary(res, s, "키워드"))
        self.assertIn("전환 추적", text)
        self.assertNotIn("손해", text)

    def test_conversions_without_sales_amount_use_efficiency(self):
        """전환 건수만 있고 매출 금액이 0이면 이익을 못 잼, 예전엔 이익 기준으로 판단해 모든 키워드가 '중단 검토'가 됐음."""
        items = [Item(id=str(i), name=str(i), level="keyword", clk=100, cost=50000, conv=5, sales=0) for i in range(5)]
        res = analyze(items, Settings())
        self.assertEqual(res["mode"], "efficiency")
        self.assertFalse(any(it.verdict == "중단 검토" for it in items))
        self.assertEqual(analyze([Item(id="a", name="a", level="keyword", clk=50, cost=1000, conv=1, sales=30000)], Settings())["mode"], "profit")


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

    def test_empty_balance_says_already_stopped(self):
        """충전금이 바닥나 하루 이틀 멈춘 계정에 '오늘 안에 멈출 수 있습니다'라고 하지 않음 (12-24 한 고객)."""
        from plan import build_plan
        z = self.day(0, conv=0, sales=0, clk=0)
        run = lambda gap, biz: find_alerts([self.day(8000)] * 12 + [z] * gap, has_conversion=False, bizmoney=biz)
        for gap in (1, 2):
            a = run(gap, 611)
            self.assertEqual([(x["type"], x["stoppedDays"]) for x in a], [("balance", gap)])        # '노출 없음'과 겹치지 않음
            p = build_plan({"alerts": a})[0]
            self.assertEqual(p["title"], "비즈머니 충전, 잔액 611원")
            self.assertIn(f"{gap}일째 나가지 않고", p["why"])
        self.assertNotIn("stoppedDays", str(run(1, 20000)))      # 돈이 남았으면 까닭을 단정하지 않음
        self.assertNotIn("stoppedDays", str(run(0, 611)))        # 어제까지 나갔으면 '곧 멈춤'
        self.assertIn("곧 멈춥니다", build_plan({"alerts": run(0, 611)})[0]["why"])

    def test_unknown_stop_points_at_thin_balance(self):
        z = self.day(0, conv=0, sales=0, clk=0)
        run = lambda biz: find_alerts([z] * 14, has_conversion=False, period_cost=87165, period_clk=42, bizmoney=biz)[0]
        self.assertEqual(run(2552)["cause"], "unknown")
        self.assertIn("클릭 1번 값 정도", run(2552)["detail"])
        self.assertIn("순서로 확인", run(500000)["detail"])

    def test_stopped_for_days_keeps_warning(self):
        """멈춘 지 4일째부터 경고가 사라지던 것 (12-23: 멈춘 6곳 중 5곳이 경고 없음)."""
        from plan import build_plan
        z = self.day(0, conv=0, sales=0, clk=0)
        run = lambda gap, **k: find_alerts([self.day(10000)] * (14 - gap) + [z] * gap, has_conversion=False, **k)
        for gap in (3, 4, 10):
            a = run(gap, bizmoney=41)
            self.assertEqual([(x["type"], x["days"], x["cause"]) for x in a], [("stopped", gap, "balance")])   # 잔액 경고와 겹치지 않음
            self.assertEqual(a[0]["level"], "높음" if gap <= 7 else "주의")
        self.assertEqual([a for a in run(2) if a.get("type") == "stopped"], [])                       # 주말 이틀
        off = run(5, bizmoney=500000, ad_kinds={"LOCAL_AD[광고 꺼 둠]": 2, "TEXT_45(꺼짐)(검수)": 1})[0]
        self.assertEqual(off["cause"], "off")
        on = run(5, bizmoney=500000, ad_kinds={"LOCAL_AD": 1, "TEXT_45[광고 꺼 둠]": 2})[0]
        self.assertEqual(on["cause"], "unknown"); self.assertIn("500,000원 남아", on["detail"])
        self.assertIn("14일 넘게", find_alerts([z] * 14, has_conversion=False, period_cost=900)[0]["title"])
        self.assertEqual(find_alerts([z] * 14, has_conversion=False, period_cost=0), [])              # 원래 쉬는 계정
        first = build_plan({"alerts": run(10, bizmoney=41), "setupPlan": {"items": [{"area": "전환 추적", "status": "todo", "title": "t", "impact": 5}]}})
        self.assertEqual((first[0]["kind"], first[0]["title"]), ("money", "비즈머니 충전, 잔액 41원"))
        self.assertEqual(build_plan({"alerts": [on]})[0]["kind"], "resume")
        # 플레이스 · 블로그로 가는 광고: 붙일 수 없는 추적 코드를 할 일로 올리지 않음
        sp = {"items": [{"area": "전환 추적", "status": "todo", "title": "t", "impact": 4}, {"area": "광고 문구", "status": "todo", "title": "u"}]}
        self.assertEqual([x["title"] for x in build_plan({"setupPlan": sp, "tracking": {"status": "platform"}})], ["광고 문구, u"])
        self.assertEqual(len(build_plan({"setupPlan": sp, "tracking": {"status": "missing"}})), 2)

    def test_stopped_account_is_not_a_weekday_problem(self):
        from setup_plan import dark_weekdays
        import datetime as dt
        days = [{"date": (dt.date(2026, 12, 9) + dt.timedelta(days=i)).isoformat(), "cost": 1000 if i < 4 else 0} for i in range(14)]
        self.assertEqual(dark_weekdays(days), [])

    def test_quiet_days_that_are_normal_do_not_alert(self):
        on = {**self.day(20000), "clk": 30}; off = {**self.day(0, conv=0, sales=0), "clk": 0}
        week = [on] * 5 + [off] * 2                                                              # 월~금만 켜는 가게
        self.assertEqual(find_alerts(week * 3 + [on] * 5 + [off], has_conversion=False), [])      # 토요일
        self.assertTrue(find_alerts([on] * 20 + [off], has_conversion=False))                     # 늘 켜는 가게의 하루 0
        tiny = {**self.day(2000), "clk": 1}
        self.assertEqual(find_alerts([tiny] * 20 + [off], has_conversion=False), [])              # 하루 한 번 클릭되는 곳
        self.assertEqual(find_alerts([on] * 14 + [off] * 6 + [on, on], has_conversion=False), []) # 쉬다가 다시 켠 날은 급증이 아님
        self.assertIn("배", find_alerts([on] * 20 + [{**on, "cost": 60000}], has_conversion=False)[0]["title"])
        rare = [{**self.day(10000, conv=0, sales=0), "clk": 10}] * 6 + [{**self.day(10000), "conv": 1, "clk": 10}]
        gap = [{**self.day(10000, conv=0, sales=0), "clk": 10}] * 4
        self.assertEqual(find_alerts(rare * 3 + gap, has_conversion=True), [])                    # 일주일에 한 건 팔리는 곳의 나흘 0건

    def test_pos3_bids(self):
        from types import SimpleNamespace as N
        from collect import pos3_bids

        def it(i, **k):
            return N(**{"id": i, "level": "keyword", "bid": 1000, "cost": 500, "rank": 1.3, "conv": 0, "sales": 0, **k})

        class Api:
            asked = None

            def position_bids(self, cid, targets):
                Api.asked = targets
                return {"nkw-a": 400.0, "nkw-b": 1500.0}
        items = [it("nkw-a"), it("nkw-b"), it("nkw-c", rank=3.0), it("nkw-d", conv=1), it("nkw-e", cost=0), it("grp-1", level="adgroup"), it("nkw-f", rank=0)]
        st = {}
        self.assertEqual(pos3_bids(Api(), "1", items, st), {"nkw-a": 400})
        self.assertEqual(st, {"asked": 2, "got": 2, "cheaper": 1})
        self.assertEqual(Api.asked, {"nkw-a": 3, "nkw-b": 3})
        self.assertEqual(pos3_bids(Api(), "1", []), {})

    def test_ease_top(self):
        from analyze import Settings
        from collect import ease_top

        def it(i, **k):
            x = Item(id=i, name=i, level="keyword", imp=100, clk=8, cost=8000, conv=0, sales=0, bid=1000, rank=1.3)
            x.verdict = "판단 보류"
            x.extra.update(k.pop("extra", {}))
            for a, v in k.items():
                setattr(x, a, v)
            return x

        def run(sold):
            items = [it("a"), it("b"), it("few", clk=4), it("low", rank=3.0), it("brand", extra={"brand": True}), it("before", extra={"soldBefore": True}),
                     it("keep", verdict="유지"), it("noquote"), it("sold", conv=1, sales=sold, verdict="유지")]
            n = ease_top(items, {"a": 400, "b": 950, "few": 400, "low": 400, "brand": 400, "before": 400, "keep": 400, "sold": 400}, Settings())
            return n, {x.id: x.suggested_bid for x in items if x.verdict == "감액"}
        self.assertEqual(run(20000), (2, {"a": 850, "b": 950}))      # 3위 값이 멀면 15%까지만, 가까우면 3위 값으로
        self.assertEqual(run(900000), (0, {}))                       # 매출이 광고비보다 많은 계정은 그대로
        self.assertEqual(run(0), (0, {}))                            # 매출이 안 잡히는 계정은 밑지는지 몰라 그대로

    def test_start_bids(self):
        from collect import start_bids
        asked = {}

        class Api:
            def position_bids_kw(self, cid, targets):
                asked.update(targets)
                return {"가짜말": 423.0}
        c = [{"term": "가짜 말", "adgroupId": "grp-1"}, {"term": "모르는말", "adgroupId": "grp-1"}, {"term": "그룹없음"}]
        self.assertEqual(start_bids(Api(), "1", c), 1)
        self.assertEqual(asked, {"가짜 말": 3, "모르는말": 3})
        self.assertEqual(c[0]["bid"], 420)
        self.assertNotIn("bid", c[1])
        self.assertNotIn("bid", c[2])

    def test_public_text(self):
        import contextlib, io
        import run
        from analyze import public_text
        for t in ("전체 클릭률 1.64%", "광고비 12,300원", "평균 순위 8.0위", "잔액 약 2.3일치", "평소의 3.1배", "노출 1608 클릭 25 전환 3.0"):
            self.assertNotRegex(public_text(t), "[0-9]")
        for t in ("1번째: 분석 완료 (항목 45개, API 245회, AI X) · 걸린 시간 2분", "관리 중인 광고주 17곳", "AI 새 문구 4개 (대상 광고 2개)",
                  "작동 점검 (업체 14곳): 키워드 판단 14/14", "⚠ 멈춤 의심 3일째", "시작, 모드 send, 기준일 2026-12-26", "켜기 전 30주 읽음"):
            self.assertEqual(public_text(t), t)
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run.log("클릭률 9.87%")
            run.log_counts({"heldProfile": "클릭 30+ 2개(36%)", "adProfile": "전체 클릭률 1.64%", "diagnostics": ["성과 메모 클릭 분포: 36%"],
                            "extEffect": [{"verdict": "up", "ctrBefore": .01, "ctrAfter": .02, "days": 14}]}, {"autopilot": True})
        text = re.sub(r"(?m)^\[\d\d:\d\d:\d\d\]", "", out.getvalue())      # 줄 앞의 시각은 뺌 (예전엔 36분 · 36초에 돌면 실패했음)
        for w in ("9.87", "36", "1.64", "2.00"):
            self.assertNotIn(w, text)
        self.assertIn("성과 메모: 1줄", out.getvalue())

    def test_period_days_stays_number(self):
        """기간 일수가 다른 값으로 덮이지 않고, 부가 분석이 코드 오류로 빠지지 않음 (12-27)."""
        from collect import add_baseline, code_faults
        api = FakeAPI()
        rep = build_report(api, {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        p = rep["period"]
        self.assertEqual(p["days"], (dt.date.fromisoformat(p["until"]) - dt.date.fromisoformat(p["since"])).days + 1)
        self.assertEqual(code_faults(rep), [])
        self.assertIn("plan", rep)
        add_baseline(api, rep, "2026-10-01", Settings())
        self.assertIn("baseline", rep)
        bad = {"period": {"days": ["2026-11-01"]}, "diagnostics": ["실행 계획표 실패: TypeError", "지난 기간 성과 실패: NaverAdsError"]}
        self.assertEqual(code_faults(bad), ["실행 계획표 실패: TypeError", "기간 일수가 숫자가 아님"])

    def test_tracking_note(self):
        from alerts import tracking_note
        day = lambda n, conv: {"date": f"2026-11-{n:02d}", "conv": conv, "sales": 0}
        ok = {"status": "ok", "pages": [{"status": 200, "wcs": True}]}
        d = [day(1, 1), day(2, 0), day(3, 0)]
        self.assertEqual(tracking_note(ok, d), "")                                     # 이틀은 늦게 잡히는 것일 수 있음
        got = tracking_note(ok, d + [day(4, 0)])
        self.assertIn("11월 1일이고, 그 뒤 3일은 0건", got); self.assertIn("그대로 있습니다", got)
        halt = lambda n: {**day(n, 0), "cost": 0}
        self.assertEqual(tracking_note(ok, d + [halt(4), halt(5), halt(6)]), "")              # 광고가 멈춘 날은 안 셈
        self.assertIn("광고가 나간 3일은 0건", tracking_note(ok, d + [halt(4), day(5, 0)]))
        self.assertIn("보이지 않는 페이지", tracking_note({"status": "ok", "pages": [{"status": 200, "wcs": False}]}, d + [day(4, 0)]))
        self.assertNotIn("코드", tracking_note({"status": "ok", "pages": [{"status": 0, "wcs": False}]}, d + [day(4, 0)]))      # 못 연 페이지로는 단정 안 함
        self.assertEqual(tracking_note({"status": "missing"}, d + [day(4, 0)]), "")
        self.assertEqual(tracking_note(ok, [day(n, 0) for n in range(1, 9)]), "")

    @staticmethod
    def detail(gid, imp, clk, media="111", dev="M", rank=2):
        return ["d", "1", "cmp", gid, "k", "ad", "bc", "10", "01", media, dev, str(imp), str(clk), "0", str(imp * rank)]

    def test_ctr_drop(self):
        from insights import ctr_drops
        day = lambda n: f"2026-11-{n + 1:02d}"
        base = lambda g="g1": self.detail(g, 500, 15 + 0)
        calm = {day(n): [base(), base("g2")] for n in range(14)}
        self.assertEqual(ctr_drops(calm), [])
        bad = {day(n): [base(), base("g2")] if n < 11 else [self.detail("g1", 500, 5), self.detail("g1", 600, 1, media="222"), base("g2")] for n in range(14)}
        got = ctr_drops(bad, {"g1": "가짜 그룹"})
        self.assertEqual([(x["adgroupId"], x["level"], x["type"]) for x in got], [("g1", "주의", "ctrDrop")])    # '주의'라 자동 운영을 세우지 않음
        self.assertIn("'가짜 그룹' 클릭률이 갑자기 떨어짐 (3.0% → 0.5%)", got[0]["title"])
        for w in ("하루 노출이 2.2배로 늘었는데 클릭은 오히려 줄었습니다", "매체 번호 222", "이 그룹에서만"):
            self.assertIn(w, got[0]["detail"])
        self.assertNotIn("순위", got[0]["detail"])
        low = {day(n): [self.detail("g1", 500, 15) if n < 11 else self.detail("g1", 500, 3, rank=5)] for n in range(14)}
        self.assertIn("2.0위에서 5.0위로", ctr_drops(low)[0]["detail"])
        wild = {day(n): [self.detail("g1", 500, (2, 40)[n % 2] if n < 11 else 6)] for n in range(14)}           # 원래 들쭉날쭉한 그룹
        self.assertEqual(ctr_drops(wild), [])
        tiny = {day(n): [self.detail("g1", 100, 3 if n < 11 else 0)] for n in range(14)}                          # 작은 그룹의 0번
        self.assertEqual(ctr_drops(tiny), [])
        self.assertEqual(ctr_drops({day(n): [base()] for n in range(8)}), [])

    def test_gap_reading(self):
        """0건이 이어질 때: 우연 가능성 · 다른 전환이 잡히는지로 원인을 좁힘."""
        from alerts import gap_reading, tracking_note
        day = lambda n, conv, clk=100: {"date": f"2026-12-{n:02d}", "conv": conv, "sales": conv * 1000, "clk": clk, "cost": 1000}      # noqa: E731
        few = [day(n, 1 if n in (1, 6, 11) else 0) for n in range(1, 16)]                # 첫 전환 뒤 클릭 1000번에 2건 → 넉 날 0건은 흔함
        got = gap_reading(few)
        self.assertIn("0.8건쯤", got)
        self.assertIn("약 45%", got)
        self.assertIn("단정하기는 이릅니다", got)
        many = [day(n, 2 if n <= 11 else 0) for n in range(1, 16)]                       # 하루 2건씩 → 넉 날 0건은 우연이 아님
        self.assertIn("우연으로 보기 어렵습니다", gap_reading(many))
        self.assertNotIn("추적 코드", gap_reading(many))                                  # 다른 전환을 모르면 말하지 않음
        alive = {f"2026-12-{n:02d}": 3.0 for n in range(1, 16)}
        self.assertIn("12건 잡혀 추적 코드는 살아 있습니다. 볼 곳은 결제", gap_reading(many, alive))
        self.assertNotIn("볼 곳은", gap_reading(few, alive))                             # 우연일 수 있으면 고치라고 하지 않음
        dead = {k: (0.0 if k > "2026-12-11" else v) for k, v in alive.items()}
        self.assertIn("전체가 끊겼을 가능성", gap_reading(many, dead))
        self.assertNotIn("추적 코드", gap_reading(many, {}))                              # 원래 다른 전환이 없던 곳
        self.assertEqual(gap_reading([day(n, 0) for n in range(1, 9)]), "")
        self.assertEqual(gap_reading([day(1, 0), day(2, 1), day(3, 1)]), "")
        self.assertIn("살아 있습니다", tracking_note({"status": "ok", "pages": []}, many, alive))

    def test_conv_basis_others(self):
        from collect import ConvBasis
        c = ConvBasis.__new__(ConvBasis)
        c.basis, c.by_date = "purchase", {"2026-12-01": {"all": {"conv": 5.0}, "purchase": {"conv": 2.0}}}
        self.assertEqual(c.others(), {"2026-12-01": 3.0})
        c.basis = "all"
        self.assertIsNone(c.others())

    def test_dry_spell_counts_from_first_conversion(self):
        no = {**self.day(10000, conv=0, sales=0), "clk": 24}; yes = {**self.day(10000), "conv": 3, "clk": 24}
        d = [no] * 18 + [yes] * 5                                                                # 추적을 단 지 닷새
        self.assertEqual(find_alerts(d + [no] * 1, has_conversion=True), [])
        got = find_alerts(d + [no] * 3, has_conversion=True, dry_level="주의")
        self.assertEqual([(x["level"], x["title"]) for x in got], [("주의", "최근 3일 전환 0건")])

    def test_conversions_dried_up(self):
        daily = [{**self.day(10000), "conv": 2, "clk": 20}] * 5 + [{**self.day(10000, conv=0, sales=0), "clk": 20}] * 3
        titles = [x["title"] for x in find_alerts(daily, has_conversion=True)]
        self.assertIn("최근 3일 전환 0건", titles)
        self.assertEqual(find_alerts(daily, has_conversion=False), [])   # 전환 추적 없는 계정은 안 봄

    def test_low_balance_counts_only_running_days(self):
        """주말에 쉬는 계정: 7일 평균이 아니라 광고가 나간 날 기준으로 며칠 남았는지."""
        daily = [self.day(c) for c in (300000, 300000, 300000, 0, 0, 300000, 300000, 300000)]
        a = [x for x in find_alerts(daily, has_conversion=True, bizmoney=180000) if x.get("type") == "balance"][0]
        self.assertEqual((a["avgCost"], a["daysLeft"]), (300000, 0.6))
        self.assertAlmostEqual(a["daysLeft"], 0.6, places=1); self.assertIn("하루치도 안 남음", a["title"])

    def test_place_shops_get_only_their_own_region(self):
        from regions import local_only, own_regions
        mine = ["온천맛집", "아산맛집", "아산파스타", "아산스테이크", "온천파스타", "가게이름"]
        sug = [{"keyword": k} for k in ("식당", "성수맛집", "해운대맛집", "서울역맛집", "아산레스토랑", "아산 데이트")]
        self.assertEqual([s["keyword"] for s in local_only(sug, mine)], ["아산레스토랑", "아산 데이트"])
        self.assertEqual(own_regions(["부평속눈썹", "부평역속눈썹", "부평 가게"]), {"부평"})
        self.assertEqual(own_regions(["아산맛집"] * 10 + ["천안맛집"]), {"아산"})      # 어쩌다 하나 섞인 지역은 빼고
        self.assertEqual(local_only(sug, ["속눈썹펌"]), [])                          # 지역을 모르면 권하지 않음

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

    def test_missed_month_retries_until_7th(self):
        from run import missed_month
        c = {"noMonth": "2026-12"}
        self.assertEqual([missed_month(dt.date(2027, 1, d), c) for d in (1, 2, 7, 8)], [None, (2026, 12), (2026, 12), None])
        self.assertIsNone(missed_month(dt.date(2027, 1, 2), {})); self.assertIsNone(missed_month(dt.date(2027, 1, 2), {"noMonth": "2026-11"}))

    def test_monthly_target(self):
        import run
        from unittest import mock
        with mock.patch.dict("os.environ", {"MONTH": "", "MONTHLY": ""}):
            self.assertEqual(run.monthly_target(dt.date(2026, 12, 1)), (2026, 11))
            self.assertEqual(run.monthly_target(dt.date(2027, 1, 1)), (2026, 12))
            self.assertIsNone(run.monthly_target(dt.date(2026, 12, 2)))
        with mock.patch.dict("os.environ", {"MONTH": "2026-10"}):
            self.assertEqual(run.monthly_target(dt.date(2026, 12, 2)), (2026, 10))

    def test_monthly_proof_vs_before_service(self):
        """월간 보고서 첫 줄, 서비스 시작 전 30일 vs 그 달 (하루 평균, 네이버 표시 기준)."""
        from collect import build_monthly, proof_lines
        from mailer import build_monthly_html
        rep = build_monthly(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), 2026, 2, started_at="2026-01-10")
        self.assertEqual(rep["baseline"]["since"], "2025-12-11")   # 시작 전날까지 30일
        self.assertNotIn("_campaign_ids", rep)
        self.assertTrue(rep["proof"][0].startswith("클릭 1번 비용"))
        self.assertIn("유어팀 운영 전과 비교", build_monthly_html(rep, "https://x"))
        late = build_monthly(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), 2026, 2, started_at="2026-02-10")
        self.assertNotIn("proof", late)                                       # 그 달 안에 시작했으면 비교 안 함
        lines = proof_lines({"mode": "efficiency", "baseline": {"perDay": {"cost": 50000, "clk": 50}},
                             "recentPerDay": {"cost": 48000, "clk": 60}})
        self.assertEqual(lines, ["클릭 1번 비용 1,000원 → 800원 (20% 낮아짐)", "같은 광고비로 받는 클릭 약 25% 더",
                                 "하루 클릭 50번 → 60번 (20% 늘어남)"])

    def test_monthly_report(self):
        from collect import build_monthly
        api = FakeAPI()
        rep = build_monthly(api, {"id": "1", "name": "샵"}, Settings(), 2026, 2)
        self.assertEqual(rep["kind"], "monthly")
        self.assertEqual(rep["month"], "2026-02")
        self.assertEqual(rep["period"], {"since": "2026-02-01", "until": "2026-02-28", "days": 28, "lagDays": 0})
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

    def test_no_email_when_sent_mark_cannot_be_saved(self):
        """'오늘 보냄'을 못 남기면 메일을 보내지 않음, 보낸 뒤 기록이 실패해 예비 실행이 같은 메일을 또 보내던 것."""
        import run
        from unittest import mock
        sent = []

        class FakeDash:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, clients, *_a, **_k):
                return {"added": 0, "clients": {"111": {"enabled": True, "email": "a@b.c", "token": "tok", "margin": 25}}}
            def put_report(self, cid, rep): pass
            def put_monthly(self, cid, m, rep): pass
            def mark_sent(self, cid, day): raise RuntimeError("down")

        class FakeMailer:
            def __init__(self, *a): pass
            def send(self, msg, to): sent.append(msg["Subject"])
            def close(self): pass
        envs = {"MODE": "send", "NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1",
                "DASHBOARD_URL": "u", "DASHBOARD_TOKEN": "t", "SMTP_USER": "u", "SMTP_PASS": "p",
                "REPORT_TO": "", "MONTH": "", "MONTHLY": "", "ONLY": "", "ANTHROPIC_API_KEY": ""}

        class Wed(dt.datetime):
            @classmethod
            def now(cls, tz=None): return dt.datetime(2026, 12, 2, 7, 20, tzinfo=tz)
        with mock.patch.dict("os.environ", envs), mock.patch.object(run, "NaverAds", lambda *a, **k: FakeAPI()), \
                mock.patch.object(run, "Dashboard", FakeDash), mock.patch.object(run, "Mailer", FakeMailer), \
                mock.patch.object(run.dt, "datetime", Wed), mock.patch.object(run.time, "sleep", lambda s: None), \
                mock.patch("builtins.print"):
            try:
                run.main()
            except SystemExit:
                pass
        self.assertEqual([x for x in sent if "님 ·" in x], [])            # 고객 메일은 한 통도 안 나감

    def test_failed_client_is_reported_with_reason(self):
        """권한이 끊겨 '건너뜀'이 된 고객도 까닭과 함께 홈페이지에 알림, 공개 로그에는 번호를 남기지 않음."""
        import run
        from unittest import mock
        got, logs = [], []

        class FakeDash:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, clients, *_a, **_k):
                return {"added": 0, "clients": {"111": {"managed": True}, "98765": {"managed": True}}}
            def put_report(self, cid, rep): pass
            def put_monthly(self, cid, m, rep): pass
            def mark_sent(self, cid, day): pass
            def put_run_summary(self, data): got.append(data)

        class FakeMailer:
            def __init__(self, *a): pass
            def send(self, msg, to): pass
            def close(self): pass
        envs = {"MODE": "send", "NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1",
                "DASHBOARD_URL": "u", "DASHBOARD_TOKEN": "t", "SMTP_USER": "u", "SMTP_PASS": "p",
                "REPORT_TO": "", "MONTH": "", "MONTHLY": "", "ONLY": "", "ANTHROPIC_API_KEY": ""}
        real = run.build_report

        def build(api, client, *a, **k):
            if client["id"] == "98765":
                raise run.NaverAdsError(403, "{}")
            return real(api, client, *a, **k)
        with mock.patch.dict("os.environ", envs), mock.patch.object(run, "NaverAds", lambda *a, **k: FakeAPI()), \
                mock.patch.object(run, "Dashboard", FakeDash), mock.patch.object(run, "Mailer", FakeMailer), \
                mock.patch.object(run, "build_report", build), mock.patch.object(run.time, "sleep", lambda s: None), \
                mock.patch("builtins.print", lambda *a, **k: logs.append(" ".join(map(str, a)))):
            try:
                run.main()
            except SystemExit:
                pass
        self.assertEqual(got[-1]["fails"], [{"id": "98765", "why": "key"}])
        self.assertNotIn("98765", "\n".join(logs))
        self.assertEqual([run.fail_why(x) for x in (run.NaverAdsError(401, ""), run.NaverAdsError(503, ""), TimeoutError(), KeyError("x"))], ["key", "busy", "busy", "other"])

    def test_full_run_with_monthly(self):
        """실행 전체: 주기·월말 보고서가 업로드·메일까지 이어지는지 (가짜 네이버·홈페이지·메일)."""
        import run
        from unittest import mock
        puts, sent, marks = [], [], []

        class FakeDash:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, clients, *_a, **_k):
                return {"added": 0, "clients": {"111": {"enabled": True, "email": "a@b.c", "token": "tok",
                                                         "frequency": "weekly", "margin": 25}}}
            def put_report(self, cid, rep): puts.append(("daily", cid))
            def put_monthly(self, cid, m, rep): puts.append(("monthly", cid, m))
            def mark_sent(self, cid, day): marks.append((cid, day, len(sent)))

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
        self.assertIn("⚠️ 충전금 하루치도 안 남음", sent[0])
        self.assertIn("2026년 11월", sent[1])
        self.assertEqual(marks, [("111", "2026-12-01", 0)])         # '오늘 보냄'은 메일을 보내기 전에 (보낸 메일 0통일 때)


class FullRunAutopilotTest(unittest.TestCase):
    def test_side_calculation_errors_do_not_stop_autopilot(self):
        """곁가지 계산이 모두 코드 오류로 깨져도 리포트가 올라가고 자동 운영이 불림, 무엇이 빠졌는지는 남음 (12-27 사고)."""
        import run
        names = ("save_hourly", "log_diagnostics", "attach_channels", "add_baseline", "weekly_past", "apply_sim_tune", "log_counts", "weekly_lines", "autopilot_stage")
        boom = lambda *a, **k: (_ for _ in ()).throw(TypeError("x"))
        ps = [mock.patch.object(run, n, boom) for n in names]
        for q in ps:
            q.start()
        try:
            rep, logs = self.full_run()
        finally:
            for q in ps:
                q.stop()
        self.assertEqual(sum("곁가지 계산 실패" in l for l in logs), len(names), "\n".join(logs[-20:]))
        self.assertTrue(any("서비스 전 성과 비교 실패: TypeError" in d for d in rep["diagnostics"]))

    def test_autopilot_client_monday_full_run(self):
        """실행 전체를 '자동 운영 + 확장 운영 고객 · 월요일'로 (12-14 사고: 이 조합만 지나는 기록 한 줄이 리포트를 통째로 멈춤)."""
        rep, logs = self.full_run()
        self.assertIn("baseline", rep)
        self.assertFalse([l for l in logs if "곁가지" in l])
        self.assertTrue(any("키워드 판정:" in l for l in logs))

    def full_run(self):
        """실행 전체를 '자동 운영 + 확장 운영 고객 · 월요일'로 (12-14 사고: 이 조합만 지나는 기록 한 줄이 리포트를 통째로 멈춤).
        가짜 네이버 · 홈페이지 · 메일. 리포트가 올라가고, 자동 운영이 불리고, 실패한 고객이 없어야 함."""
        import run
        puts, marks, calls, logs, reps = [], [], [], [], []

        class FakeDash:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, clients, *_a, **_k):
                return {"added": 0, "clients": {"111": {"enabled": False, "managed": True, "token": "tok", "margin": 25,
                                                         "autopilot": True, "autopilotPlus": True, "autopilotOnAt": "2026-12-01", "startedAt": "2026-10-01"}}}
            def put_report(self, cid, rep): puts.append(cid); reps.append(rep)
            def put_monthly(self, cid, m, rep): pass
            def mark_sent(self, cid, day): marks.append(cid)
            def call(self, method, path, body=None):
                calls.append(path)
                return {"ok": True, "done": [], "skipped": "테스트"} if "/autopilot/" in path else {}
            def __getattr__(self, name):           # 그 밖의 연동(문의 · 요약 등)은 비어 있다고 답함
                return lambda *a, **k: {}

        class FakeMailer:
            def __init__(self, *a): pass
            def send(self, msg, to): pass
            def close(self): pass
        envs = {"MODE": "send", "NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1",
                "DASHBOARD_URL": "u", "DASHBOARD_TOKEN": "t", "SMTP_USER": "u", "SMTP_PASS": "p",
                "REPORT_TO": "", "MONTH": "", "MONTHLY": "", "ONLY": "", "ANTHROPIC_API_KEY": ""}

        class Mon(dt.datetime):
            @classmethod
            def now(cls, tz=None): return dt.datetime(2026, 12, 14, 8, 0, tzinfo=tz)
        with mock.patch.dict("os.environ", envs), mock.patch.object(run, "NaverAds", lambda *a, **k: FakeAPI()), \
                mock.patch.object(run, "Dashboard", FakeDash), mock.patch.object(run, "Mailer", FakeMailer), \
                mock.patch.object(run.dt, "datetime", Mon), mock.patch.object(run.time, "sleep", lambda s: None), \
                mock.patch.object(run, "log", lambda m: logs.append(str(m))), mock.patch("builtins.print"):
            try:
                run.main()
            except SystemExit as e:
                self.assertNotEqual(e.code, run.PARTIAL_EXIT, "\n".join(logs[-15:]))
        self.assertEqual(puts, ["111"], "\n".join(logs[-15:]))
        self.assertTrue(any("/autopilot/111/" in c for c in calls))
        self.assertFalse([l for l in logs if "실패 (" in l or ": 실패 " in l], "\n".join(logs[-15:]))
        return reps[0], logs

    def test_search_parts_cover_every_candidate_once(self):
        import sim_search
        c = sim_search.candidates()
        parts = [x for i in range(6) for x in c[i::6]]
        self.assertEqual(sorted(map(str, parts)), sorted(map(str, c)))


class FaultInjectionTest(unittest.TestCase):
    """부품을 하나씩 일부러 고장 내, 보조 계산 하나가 리포트 전체를 멈추지 않는지 봄 (12-27: 곁가지 하나의 오류로 그날 자동 운영이 빠짐).
    CORE = 틀린 채로 광고를 움직이면 안 되어 멈추는 것이 맞는 것. 새 기능이 여기서 걸리면 collect.soft_run 으로 감쌀 것
    (판정 · 합계 · 이상 신호 · 업체명 보호일 때만 CORE 에 더함)."""
    CORE = {"find_alerts", "left_label", "stopped_days", "resting", "planned_rest", "dry_spell",                        # 이상 신호 (자동 운영을 세우는 근거)
            "analyze", "evaluate", "judge", "base_note", "_memo", "longtail_settings", "margin_guess", "margin_proof",
            "verdict_summary", "whole_account", "daily_profit", "period_sum", "judge_efficiency", "set_verdict", "eff_why", "eff_tracked",
            "eff_reason", "eff_note", "mark_sold",
            "aggregate", "parse_conv", "trustworthy", "apply_conv", "lag_correction",         # 매출 · 전환 기준
            "mark_brand", "ambiguous_brand", "brand_name",                                    # 업체명 보호
            "won", "to_num", "quality_grade", "score10", "review_block", "text_of", "is_rsa", "_active", "_fill", "_has_activity",
            "apply_leads", "health", "leads_campaigns", "shrink", "soft_run", "_extras", "build_report"}

    def test_side_parts_never_stop_the_report(self):
        import importlib
        import types
        import collect as C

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
        leads = LeadTrackingTest().data([{"id": "kw-good", "name": "유어팀 텀블러", "visits": 190, "leads": 12, "value": 0},
                                         {"id": "kw-bad", "name": "텀블러", "visits": 280, "leads": 1, "value": 0}])
        cases = {"이익": (FakeAPI, None), "클릭 효율": (NoConv, None), "문의": (NoConv, lambda a, b: json.loads(json.dumps(leads)))}
        mods = [C] + [importlib.import_module(m) for m in ("alerts", "analyze", "insights", "optimize", "leads", "calendar_kr", "plan")]
        seen, targets = set(), []
        for m in mods:
            for n, f in vars(m).items():
                if isinstance(f, types.FunctionType) and n not in self.CORE and (m is C or f.__module__ == m.__name__ and not hasattr(C, n)) and n not in seen:
                    seen.add(n)
                    targets.append((m, n))
        dead = []
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": ""}):
            for label, (api, ld) in cases.items():
                def go():
                    return C.build_report(api(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30), backtest_today=True, leads=ld)
                self.assertTrue(go()["items"])
                for m, n in targets:
                    def boom(*a, **k):
                        raise TypeError("일부러")
                    with mock.patch.object(m, n, boom):
                        try:
                            go()
                        except TypeError:
                            dead.append(f"{label}: {m.__name__}.{n}")
        self.assertEqual(dead, [])

    def test_broken_core_still_stops(self):
        """이상 신호 확인이 고장 난 채로 자동 운영이 도는 일은 없어야 함."""
        import collect as C
        for n in ("find_alerts", "analyze", "mark_brand", "whole_account"):
            with mock.patch.object(C, n, side_effect=TypeError("일부러")), self.assertRaises(TypeError):
                C.build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))


class InsightsTest(unittest.TestCase):
    def setUp(self):
        self.rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))

    def test_breakdowns(self):
        b = self.rep["breakdown"]
        self.assertEqual([r["key"] for r in b["weekday"]], ["월", "화", "수", "목", "금", "토", "일"])
        self.assertEqual({r["key"]: r["roas"] for r in b["device"]}, {"PC": 0.5, "모바일": 8.0})
        self.assertEqual([r["key"] for r in b["hour"]], ["02", "20"])
        titles = [i["title"] for i in self.rep["insights"]]
        self.assertIn("기기: PC는 평균보다 효율이 낮음", titles)
        self.assertIn("시간대: 20~23시는 평균보다 잘 됨", titles)

    def test_segments_compare_to_account_average(self):
        from insights import segment_insights
        s = Settings(margin=25)                       # 손익분기 400%
        # 계정 전체가 손해(평균 ROAS 약 120%)여도 '모든 요일이 손해'라고 하지 않고, 평균보다 유독 나쁜 날만
        day = lambda w, r, n=40: {"key": w, "cost": 100000, "roas": r, "conv": r * n, "sales": r * 100000}
        week = list(zip("월화수목금토일", [1.2, 1.25, 1.15, 1.2, 1.3, 0.5, 1.2]))
        rows = [day(w, r) for w, r in week]
        # 비율이 같아도 구매가 한 주 요일마다 몇 건뿐이면 우연일 수 있어 말하지 않음 (12-30)
        self.assertEqual(segment_insights([day(w, r, 4) for w, r in week], "weekday", s), [])
        out = segment_insights(rows, "weekday", s)
        self.assertEqual(len(out), 1)
        self.assertIn("토요일", out[0]["title"])
        self.assertIn("토요일 50%", out[0]["detail"])           # 가중치 50% (하한)
        # 평균보다 좋아도 손익분기 아래면 '올려라'고 하지 않음
        rows2 = [day("PC", 1.0), day("모바일", 2.0)]
        self.assertTrue(segment_insights(rows2, "device", s))
        self.assertFalse([o for o in segment_insights(rows2, "device", s) if "잘 됨" in o["title"]])

    def test_shopping_products(self):
        self.assertEqual([(p["name"], p["verdict"]) for p in self.rep["shoppingProducts"]],
                         [("보온 텀블러 500ml", "증액"), ("머그컵", "중단 검토")])

    def test_negative_keywords(self):
        terms = {n["term"]: n for n in self.rep["negativeKeywords"]}
        self.assertEqual(set(terms), {"텀블러 무료 나눔", "텀블러 도매"})   # 등록 키워드 '유어팀 텀블러' 는 제외
        self.assertEqual((terms["텀블러 무료 나눔"]["clk"], terms["텀블러 무료 나눔"]["cost"]), (24, 12000))

    def test_ai_search_intent_goes_to_review_not_auto(self):
        import collect
        from unittest import mock
        seen = {}

        def fake(terms, kws, business=""):
            seen["terms"] = terms
            return {"유어팀 텀블러": {"intent": "info", "why": "후기만 찾음"}}
        with mock.patch.object(collect, "classify_search_terms", fake):
            rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=True)
        self.assertNotIn("텀블러 무료 나눔", seen["terms"])           # 규칙으로 이미 잡은 건 AI 에 안 보냄
        got = {n["term"]: n for n in rep["negativeKeywords"]}
        self.assertEqual(got["유어팀 텀블러"]["kind"], "ai")              # 자동 등록(junk) 아님, 사람이 확인
        self.assertIn("정보만 찾는", got["유어팀 텀블러"]["reason"])
        self.assertNotIn("유어팀 텀블러", [p["term"] for p in rep.get("positiveKeywords", [])])

    def test_parse_search_terms_rejects_garbage(self):
        self.assertEqual(parse_search_terms([["x"], ["grp-1", "검색어", "1", "2"]]), [])

    def test_search_terms_read_the_same_column_for_every_row(self):
        """확장 검색(종류 1)이고 노출이 50번 넘는 줄을 '클릭 1번 · 노출 수만큼의 비용'으로 읽던 것."""
        row = lambda term, kind, imp, clk, cost: ["20261223", "1", "cmp-1", "grp-1", term, "27758", "M", str(kind), str(imp), str(clk), str(cost), "120", "0"]
        rows = [row("연남카페", 1, 60, 0, 0), row("연남동케이크", 1, 75, 3, 900), row("연남동카페", 0, 40, 1, 187), row("1004", 1, 80, 0, 0), row("작은말", 1, 0, 0, 0)]
        self.assertEqual([(t["term"], t["imp"], t["clk"], t["cost"]) for t in parse_search_terms(rows)],
                         [("연남카페", 60, 0, 0), ("연남동케이크", 75, 3, 900), ("연남동카페", 40, 1, 187), ("1004", 80, 0, 0)])
        self.assertEqual(parse_search_terms([row("한줄", 1, 60, 3, 900)])[0]["imp"], 60)

    def test_old_korean_page_and_franchise_site(self):
        import collect
        from tracking import check_page, place_only
        import io
        html = "<html><title>::::부동산가나 경매가맹점 홈페이지::::</title><body>" + "경매 상담 " * 2000 + "</body></html>"
        class R(io.BytesIO):
            status = 200
            headers = {"Content-Type": "text/html; charset=EUC-KR"}
        p = check_page("https://a.example.com/home/", lambda req, timeout=0: R(html.encode("euc-kr")), keywords=["경매 상담"])
        self.assertEqual(p["title"], "부동산가나 경매가맹점 홈페이지"); self.assertTrue(p["keywordMatch"])
        self.assertEqual(place_only()["status"], "platform")
        seen = {}
        def fake(terms, kws, brand="", site=""):
            seen["site"] = site
            return {}
        page = {"status": "missing", "summary": "", "pages": [{"url": "https://a.example.com/", "title": p["title"]}]}
        with mock.patch.object(collect, "classify_search_terms", fake), mock.patch.object(collect, "assess", lambda *a, **k: page):
            rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=True)
        self.assertEqual(seen["site"], "부동산가나 경매가맹점 홈페이지")      # AI 가 '가나'을 남의 회사로 보지 않게
        self.assertEqual(rep["tracking"]["status"], "missing")

    def test_low_ctr_ad(self):
        self.assertEqual([a["adId"] for a in self.rep["adCopy"]], ["nad-a2"])
        self.assertEqual(self.rep["adCopy"][0]["suggestions"], [])     # AI 키 없음 → 제안 없음
        self.assertGreaterEqual(self.rep["adCopy"][0]["groupAds"], 2)      # 같은 그룹 문구 수 (자동 운영이 문구를 쌓지 않게)

    def test_sale_before_the_window_is_reported(self):
        """판정 기간엔 없고 바로 앞 4주에 팔린 키워드를 알림 (시험 키워드를 '한 번도 안 팔림'으로 끄지 않게)."""
        from collect import soft_history
        rows = {"a": {"clkCnt": 9, "convAmt": 30000, "ccnt": 1}, "b": {"clkCnt": 9}, "c": {"clkCnt": 9, "convAmt": 30000, "ccnt": 1}, "d": {"clkCnt": 9, "ccnt": 1}}
        api = types.SimpleNamespace(stats=lambda cid, ids, a, b: rows)
        mk = lambda: [Item(id=k, name=k, level="keyword", clk=20, cost=5000, **({"sales": 30000, "conv": 1} if k == "c" else {})) for k in "abcd"]
        buy = types.SimpleNamespace(basis="purchase", window={"total": {"purchase": {"sales": 50}, "all": {"sales": 100}}})      # 'd' 는 장바구니 같은 다른 전환일 수 있음
        for conv, want in ((None, "ad"), (buy, "a")):
            items = mk()
            soft_history(api, "1", items, dt.date(2026, 11, 1), conv, [])
            self.assertEqual("".join(i.id for i in items if i.to_dict().get("soldBefore")), want)

    def test_blocked_groups_do_not_hold_copy_places(self):
        """노출이 큰 그룹들이 막혀 있어도(겨루는 중 · 문구 많음 · 자리 참) 뒤의 그룹이 새 문구 차례를 받음."""
        from insights import copy_targets
        cands = [{"adId": f"a{i}", "adgroupId": f"g{i}", "full": i == 2} for i in range(9)] + [{"adId": "b8", "adgroupId": "g8", "full": False}]
        pick = lambda rest: [c["adId"] for c in copy_targets(cands, lambda c: c["full"], {"g3": 4}, rest)]
        self.assertEqual(pick({"g0", "g1"}), ["a4", "a5", "a6", "a7", "a8", "a2"])
        self.assertEqual(pick({f"g{i}" for i in range(9)}), ["a0", "a1", "a2", "a3", "a4", "a5"])      # 모두 막혔으면 예전 순서 그대로
        s = Settings.from_dict({"restGroups": {"copy": ["g1"], "ext": None}})
        self.assertEqual((s.rest_copy, s.rest_ext), (frozenset({"g1"}), frozenset()))
        self.assertEqual(Settings.from_dict({"restGroups": "x"}).rest_ext, frozenset())

    def test_blocked_groups_do_not_hold_extension_places(self):
        from insights import ext_targets
        miss, ids = {k: ["promo"] for k in "가나다라마바"}, {"가": {"g1", "g9"}, "나": {"g2"}, "다": {"g3"}, "라": {"g4"}, "마": {"g5"}}
        readable = set("가나다라마바") - {"다"}
        self.assertEqual(ext_targets(miss, readable, ids, {"g2"}), ["라", "마", "가"])
        self.assertEqual(ext_targets(miss, readable, ids), ["나", "라", "마"])
        self.assertEqual(ext_targets({}, readable, ids), [])

    def test_paused_ads_do_not_win_ab_test(self):
        # 꺼 둔 문구(nad-a1)가 '이긴 문구'가 되어 켜져 있는 하나뿐인 문구를 끄라고 하면 그 광고그룹 광고가 멈춤
        def rep(off, extra=0, tp="TEXT_45"):
            class Api(FakeAPI):
                def ads(self, cid, gid):
                    rows = [dict(a) for a in super().ads(cid, gid)]
                    if gid == "grp-1":
                        rows += [{**rows[0], "nccAdId": f"nad-old{i}", "userLock": True} for i in range(extra)]
                        for a in rows:
                            a["type"] = tp
                            if tp == "RSA_AD":
                                a["assets"] = [{"linkType": k, "assetData": {"text": a["ad"][f]}} for k, f in (("HEADLINE", "headline"), ("DESCRIPTION", "description"))]
                    for a in rows:
                        if a["nccAdId"] in off:
                            a["userLock"] = True
                    return rows
            return build_report(Api(), {"id": "1", "name": "샵"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=False)
        self.assertEqual([t["loserAdId"] for t in rep([]).get("adTests", [])], ["nad-a2"])
        self.assertEqual(rep(["nad-a1"]).get("adTests", []), [])
        # 꺼 둔 문구는 '겨루는 문구 수'에는 안 들어가지만, 네이버 자리(단일형 5 · 반응형 3)는 차지함
        a = rep([], extra=2)["adCopy"][0]
        self.assertEqual((a["groupAds"], a["slotsFull"]), (2, False))
        self.assertTrue(rep([], extra=3)["adCopy"][0]["slotsFull"])
        self.assertTrue(rep([], extra=1, tp="RSA_AD")["adCopy"][0]["slotsFull"])

    def test_lost_headlines_reach_the_copy_writer(self):
        """네이버에 꺼진 채 남은 문구 · 홈페이지가 알려 준 지운 문구가 AI 글쓰기까지 전달됨."""
        from unittest import mock
        import collect

        class Api(FakeAPI):
            def ads(self, cid, gid):
                rows = [dict(a) for a in super().ads(cid, gid)]
                return rows + [{**rows[0], "nccAdId": "nad-lost", "userLock": True, "ad": {**rows[0]["ad"], "headline": "꺼진 제목"}}] if gid == "grp-1" else rows
        got = []
        with mock.patch.object(collect, "suggest_ad_copy", lambda cands, winners=None: got.extend(cands) or {}):
            build_report(Api(), {"id": "1", "name": "샵"}, Settings(margin=25, tried_copy={"grp-1": ["지운 제목"]}), dt.date(2026, 11, 30), use_ai=True, creative_ai=True)
        c = next(x for x in got if x["adgroupId"] == "grp-1")
        self.assertEqual(c["tried"], ["꺼진 제목", "지운 제목"])
        self.assertIn(c["headline"], c["used"])

    def test_one_odd_cell_does_not_stop_the_whole_report(self):
        # 이름 칸이 비거나, 목록에 빈 줄이 섞이거나, 같은 줄이 두 번 와도 리포트는 나가고 숫자는 그대로
        from naver_api import tidy

        def odd(path, rows):
            rows = [dict(x) for x in rows]
            for x in rows[:1]:
                x.update({k: None for k in ("name", "status", "statusReason", "type") if k in x or k == "status"})
            return tidy(path, rows + [None, "x", {}, {"name": "번호 없는 줄"}] + rows[:1])

        class Api(FakeAPI):
            def get(self, path, customer_id=None, **params):
                v = super().get(path, customer_id, **params)
                if path == "/stats":
                    return tidy(path, {"data": [None, {"id": None, "clkCnt": 5}] + v["data"]})
                return odd(path, v) if isinstance(v, list) and path.startswith("/ncc/") else v
        run = lambda api: build_report(api, {"id": "1", "name": "샵"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=False)
        a, b = run(FakeAPI()), run(Api())
        self.assertEqual(a["totals"], b["totals"])
        self.assertEqual([(i["id"], i["verdict"]) for i in a["items"]], [(i["id"], i["verdict"]) for i in b["items"]])

    def test_tidy(self):
        from naver_api import NaverAdsError, tidy
        self.assertEqual(tidy("/ncc/keywords", [{"nccKeywordId": "k1", "keyword": 365, "nccQi": "x", "bidAmt": float("nan"), "a": None}]),
                         [{"nccKeywordId": "k1", "keyword": "365"}])
        self.assertEqual(tidy("/ncc/targets", [{"targetTp": "TIME", "target": [{"a": 1}]}]), [{"targetTp": "TIME", "target": [{"a": 1}]}])
        self.assertEqual(tidy("/keywordstool", {"keywordList": None}), {})
        self.assertIsNone(tidy("/ncc/campaigns", None))
        for path, v in (("/ncc/campaigns", {"error": 1}), ("/ncc/keywords", "x"), ("/stats", {"data": "x"})):      # 빈 계정으로 잘못 보지 않게 오류로
            with self.assertRaises(NaverAdsError):
                tidy(path, v)

    def test_estimate_outside_asked_bids_is_ignored(self):
        class Api(FakeAPI):
            def performance(self, cid, keyword_id, bids, device="MOBILE"):
                return super().performance(cid, keyword_id, bids, device) + [
                    {"bid": 5.0, "clicks": 1e6, "cost": 0.0, "impressions": 1}, {"bid": 1e12, "clicks": 1e9, "cost": 0.0, "impressions": 1}]
        run = lambda api: build_report(api, {"id": "1", "name": "샵"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=False)
        bid = lambda r: [(i["id"], i["suggestedBid"]) for i in r["items"]]
        self.assertEqual(bid(run(Api())), bid(run(FakeAPI())))

    def test_report_tells_switched_off_keywords_and_budgets(self):
        # 홈페이지가 '꺼진 키워드는 건드리지 않기' · '사람이 직접 바꾼 예산 알아보기'에 씀
        first = {}

        class Api(FakeAPI):
            def campaigns(self, cid):
                rows = [dict(c) for c in super().campaigns(cid)]
                rows[0].update(useDailyBudget=True, dailyBudget=30000)
                first["camp"] = rows[0]["nccCampaignId"]
                for c in rows[1:]:
                    c.update(useDailyBudget=False, dailyBudget=99999)
                return rows

            def keywords(self, cid, gid):
                rows = [dict(k) for k in super().keywords(cid, gid)]
                if rows and "kw" not in first:
                    first["kw"] = rows[0]["nccKeywordId"]
                for k in rows:
                    if k["nccKeywordId"] == first.get("kw"):
                        k["userLock"] = True
                return rows
        rep = build_report(Api(), {"id": "1", "name": "샵"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=False)
        self.assertEqual(rep["campBudgets"], {first["camp"]: 30000})
        self.assertEqual([i["id"] for i in rep["items"] if i.get("kwOff")], [first["kw"]])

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

    def test_ad_copy_never_repeats_live_or_lost_headline(self):
        """이미 켜져 있는 제목 · 겨뤄서 진 제목은 AI 에게 알려 주고, 그래도 또 쓰면 버림."""
        import types
        from unittest import mock
        import ai
        from collect import known_heads
        ads = [{"adId": "nad-1", "adgroupId": "g1", "headline": "스텐 텀블러", "off": ["각인 텀블러", "스텐 텀블러"]},
               {"adId": "nad-2", "adgroupId": "g1", "headline": "스텐컵", "headlines": ["스텐컵", "선물 텀블러"]},
               {"adId": "nad-3", "adgroupId": "g2", "headline": "다른 그룹"}]
        used, tried = known_heads(ads[0], ads, {"g1": ["보온 텀블러", "각인텀블러!"], "g2": ["남의 것"]})
        self.assertEqual(used, ["스텐 텀블러", "스텐컵", "선물 텀블러"])
        self.assertEqual(sorted(ai.same_text(t) for t in tried), ["각인텀블러", "보온텀블러"])
        out = json.dumps({"ads": [{"adId": "nad-1", "suggestions": [{"headline": h, "description": "스텐 텀블러입니다"} for h in
                         ("선물텀블러", "보온 텀블러!", "매일 쓰는 텀블러", "매일쓰는 텀블러")]}]})
        asked = []
        fake = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(
            create=lambda **kw: asked.append(kw["messages"][0]["content"]) or types.SimpleNamespace(
                stop_reason="end_turn", content=[types.SimpleNamespace(type="text", text=out)]))))
        cand = {**ads[0], "campaign": "c", "adgroup": "g", "description": "d", "ctr": 0.01, "groupCtr": 0.03, "used": used, "tried": tried}
        with mock.patch.dict("os.environ", {"ANTHROPIC_API_KEY": "x"}), mock.patch("anthropic.Anthropic", return_value=fake):
            res = ai.suggest_ad_copy([cand])
        self.assertEqual([x["headline"] for x in res["nad-1"]], ["매일 쓰는 텀블러"])
        self.assertIn("전에 졌거나 끈 제목", asked[0])
        self.assertIn("보온 텀블러", asked[0])
        s = Settings.from_dict({"restGroups": {"tried": {"g1": ["가", None, 3, " "], "g2": "x"}}})
        self.assertEqual(s.tried_copy, {"g1": ["가"]})
        self.assertEqual(Settings.from_dict({"restGroups": {"tried": ["x"]}}).tried_copy, {})


class ChannelsTest(unittest.TestCase):
    """메타·구글·스마트스토어, 가짜 서버 응답으로 (실제 키 없이)."""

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
                             {"productOrder": {"totalPaymentAmount": 200000, "productOrderStatus": "RETURNED"},
                              "order": {"paymentDate": "2026-11-17T10:00:00.0+09:00"}}]})]
        rep = self.base_report()
        apps = json.dumps({"111": {"clientId": "cid", "clientSecret": "$2a$04$abcdefghijklmnopqrstuu"}})
        with mock.patch.dict("os.environ", {"SMARTSTORE_APPS": apps, "META_ACCESS_TOKEN": ""}):
            channels.attach(rep, {}, Settings(), self.opener(routes))
        st = rep["store"]
        self.assertEqual(st["totals"], {"orders": 2, "sales": 500000, "canceled": 200000})
        self.assertEqual(st["cancelRate"], 0.4)
        self.assertIn("취소·반품 40%", [i["title"] for i in rep["insights"]])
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


class ConversionBasisTest(unittest.TestCase):
    def rep(self, basis, **flags):
        api = FakeAPI()
        for k, v in flags.items():
            setattr(api, k, v)
        return api, build_report(api, {"id": "1", "name": "샵"}, Settings.from_dict({"convBasis": basis}),
                                 dt.date(2026, 11, 30))

    def test_purchase_only(self):
        api, rep = self.rep("purchase")
        self.assertEqual(rep["convBasis"]["basis"], "purchase")
        good = next(i for i in rep["items"] if i["id"] == "kw-good")
        self.assertEqual((good["conv"], good["sales"]), (20, 900000))       # 회원가입 5건은 빠짐
        self.assertEqual(api.report_days["AD_CONVERSION_DETAIL"][0], "2026-11-02")
        self.assertEqual(api.report_days["AD_CONVERSION_DETAIL"][-1], "2026-11-29")
        self.assertEqual(api.report_days["EXPKEYWORD"], [f"2026-11-{d}" for d in range(29, 22, -1)])   # 최근 7일

    def test_direct_purchase_only(self):
        _, rep = self.rep("purchase_direct")
        good = next(i for i in rep["items"] if i["id"] == "kw-good")
        self.assertEqual((good["conv"], good["sales"]), (15, 700000))

    def test_all(self):
        _, rep = self.rep("all")
        self.assertEqual(rep["convBasis"]["basis"], "all")

    def test_untrustworthy_report_falls_back(self):
        _, rep = self.rep("purchase", no_conv_report=True)
        self.assertEqual(rep["convBasis"]["basis"], "all")
        self.assertTrue(any("통계와 맞지 않음" in d for d in rep["diagnostics"]))

    def test_parse_rows(self):
        from conversions import aggregate, parse_rows
        rows = parse_rows([["20261101", "1", "cmp-1", "grp-1", "nkw-1", "nad-1", "x", "1", "1", "2", "3000"],
                           ["20261101", "1", "cmp-1", "grp-1", "nkw-1", "nad-1", "x", "2", "join", "1", "0"],
                           ["쓰레기"]])
        agg = aggregate(rows)
        self.assertEqual(agg["by_id"]["nkw-1"]["purchase"], {"conv": 2, "sales": 3000})
        self.assertEqual(agg["by_id"]["nkw-1"]["all"]["conv"], 3)
        self.assertIn("2026-11-01", agg["by_date"])


class ShrinkageTest(unittest.TestCase):
    def test_small_sample_pulled_to_group(self):
        s = Settings(margin=25, min_clicks=10)
        lucky = Item(id="lucky", name="운좋은", level="keyword", campaign="c", adgroup="g", clk=12, cost=6000, sales=60000)
        big = Item(id="big", name="큰", level="keyword", campaign="c", adgroup="g", clk=500, cost=250000, sales=500000)
        res = analyze([lucky, big], s)
        v = {i.id: i for i in res["items"]}
        self.assertEqual(v["lucky"].extra["rawRoas"], 10.0)                 # 실측 1000%
        self.assertLess(v["lucky"].real_roas, 4.0)                          # 그룹 평균(약 220%) 쪽으로 당겨짐
        self.assertNotEqual(v["lucky"].verdict, "증액")
        self.assertIn("표본 보정", v["lucky"].note)
        self.assertAlmostEqual(v["big"].real_roas, 2.0, delta=0.1)          # 클릭 많으면 거의 그대로

    def test_refund_and_product_margin(self):
        s = Settings.from_dict({"margin": 25, "refundRate": 10, "productMargins": {"보온 텀블러": 40}})
        p = evaluate(Item(id="p", name="보온 텀블러 500ml", level="product", clk=100, cost=10000, sales=100000), s)
        self.assertAlmostEqual(p.real, 90000)
        self.assertAlmostEqual(p.profit, 90000 * 0.4 - 10000)
        k = evaluate(Item(id="k", name="보온 텀블러", level="keyword", clk=100, cost=10000, sales=100000), s)
        self.assertAlmostEqual(k.profit, 90000 * 0.25 - 10000)          # 키워드는 기본 마진


class BidSuggestionTest(unittest.TestCase):
    def test_suggested_bids(self):
        api = FakeAPI()
        rep = build_report(api, {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        good = next(i for i in rep["items"] if i["id"] == "kw-good")       # 입찰가 700
        # 가짜 '입찰가별 예상'은 낮출수록 클릭당 이익이 커지는 모양 → 최적화가 490원(−30%)을 고름
        self.assertEqual(good["suggestedBid"], 490)
        self.assertIn("예상 이익이 가장 큰 입찰가", good["note"])
        self.assertEqual(good["action"], "입찰가 700원 → 490원")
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


class OptimizeTest(unittest.TestCase):
    def rep(self, **conf):
        api = FakeAPI()
        return api, build_report(api, {"id": "1", "name": "샵"}, Settings.from_dict(conf), dt.date(2026, 11, 30),
                                 backtest_today=True)

    def test_bid_optimizer_picks_max_profit_in_verdict_direction(self):
        from optimize import optimize_bids

        class Api:
            def performance(self, cid, kid, bids, device="MOBILE"):
                return [{"bid": b, "clicks": 100 + (b - 1000) * 0.5, "cost": (100 + (b - 1000) * 0.5) * b * 0.6,
                         "impressions": 0} for b in bids]
        s = Settings()
        # 클릭당 이익 = ROAS 8 × 클릭당 비용 600 × 마진 25% = 1,200원 → 입찰가를 올리는 게 이익
        up = Item(id="u", name="u", level="keyword", bid=1000, clk=100, cost=60000, verdict="증액", real_roas=8.0)
        down = Item(id="d", name="d", level="keyword", bid=1000, clk=100, cost=60000, verdict="감액", real_roas=2.0)
        optimize_bids(Api(), "1", [up, down], s, [])
        self.assertEqual(up.suggested_bid, 1300)
        self.assertIn("예상 이익이 가장 큰 입찰가", up.note)
        self.assertEqual(up.extra["maxCpc"], 1200)
        self.assertLess(down.suggested_bid, 1000)

    def test_quality_budget_positive_abtest(self):
        _, rep = self.rep()
        self.assertEqual([q["name"] for q in rep["lowQuality"]], ["텀블러"])
        b = rep["budgetLimited"]
        self.assertEqual((b[0]["campaign"], b[0]["stopHour"]), ("파워링크_일반", 18))
        types = {i["type"] for i in rep["insights"]}
        self.assertTrue({"quality", "budget"} <= types)
        self.assertEqual([p["term"] for p in rep.get("positiveKeywords", [])], [])   # 좋은 그룹 아님 → 없음
        self.assertEqual(rep["adTests"][0]["loser"], "텀블러 판매")
        self.assertGreater(rep["adTests"][0]["confidence"], 0.95)
        self.assertIn("summary", rep["backtest"])

    def test_positive_candidates(self):
        from optimize import positive_candidates
        terms = [{"adgroup": "grp-1", "term": "스텐 텀블러 각인", "imp": 100, "clk": 10, "cost": 5000},
                 {"adgroup": "grp-1", "term": "유어팀 텀블러", "imp": 900, "clk": 30, "cost": 9000},
                 {"adgroup": "grp-1", "term": "텀블러 싸게", "imp": 1000, "clk": 6, "cost": 3000}]
        items = [{"name": "유어팀 텀블러", "level": "keyword", "adgroup": "그룹A", "adgroupId": "grp-1", "verdict": "증액"}]
        out = positive_candidates(terms, items, {"grp-1": ("캠페인", "그룹A")})
        self.assertEqual([o["term"] for o in out], ["스텐 텀블러 각인"])     # 등록됨·클릭률 낮음 제외
        # 다른 캠페인의 같은 이름 광고그룹(grp-9 '그룹A')이 '잘 되는 그룹'으로 섞이지 않음
        terms9 = [{**t, "adgroup": "grp-9"} for t in terms]
        self.assertEqual(positive_candidates(terms9, items, {"grp-9": ("다른 캠페인", "그룹A")}), [])

    def test_positive_candidates_skip_junk_words(self):
        from optimize import positive_candidates
        terms = [{"adgroup": "grp-1", "term": "텀블러 무료", "imp": 100, "clk": 20, "cost": 5000},
                 {"adgroup": "grp-1", "term": "텀블러 각인", "imp": 100, "clk": 20, "cost": 5000}]
        items = [{"name": "텀블러", "level": "keyword", "adgroup": "그룹A", "adgroupId": "grp-1", "verdict": "증액"}]
        out = positive_candidates(terms, items, {"grp-1": ("캠페인", "그룹A")})
        self.assertEqual([o["term"] for o in out], ["텀블러 각인"])

    def test_hour_blocks_make_hour_advice_possible(self):
        from insights import hour_blocks, segment_insights
        s = Settings(margin=40, vat=False)
        rows = []
        for h in range(24):      # 한 시간은 광고비의 약 4%, 혼자서는 8% 기준을 못 넘음
            night = h < 4
            rows.append({"key": f"{h:02d}", "cost": 10000, "clk": 100, "conv": 0 if night else 10,
                         "sales": 0 if night else 60000})
        self.assertEqual(segment_insights([{**r, "roas": r["sales"] / r["cost"]} for r in rows], "hour", s), [])
        blocks = hour_blocks(rows, s)
        self.assertEqual([b["key"] for b in blocks], ["0~3", "4~7", "8~11", "12~15", "16~19", "20~23"])
        out = segment_insights(blocks, "hourblock", s)
        self.assertEqual(out[0]["type"], "hour")
        self.assertIn("0~3시", out[0]["title"])
        self.assertIn("낮음", out[0]["title"])

    def test_low_quality_names_the_cause(self):
        from optimize import low_quality
        def kw(i, name, imp, clk, qi, gid="g1"):
            return Item(id=i, name=name, level="keyword", adgroup_id=gid, imp=imp, clk=clk, cost=5000, extra={"qi": qi})
        items = [kw("k1", "원목 침대", 1000, 5, 2), kw("k2", "침대", 1000, 50, 6), kw("k3", "수납 침대", 1000, 40, 2),
                 kw("k4", "저상 침대", 1000, 40, 3, "g2")]
        ads = [{"adgroupId": "g1", "headline": "원목침대 · 수납침대 할인", "description": ""},
               {"adgroupId": "g2", "headline": "침대 특가", "description": "오늘만"}]
        got = {r["id"]: r for r in low_quality(items, ads)}
        self.assertEqual(set(got), {"k1", "k3", "k4"})
        self.assertEqual(got["k1"]["cause"], "ctr")         # 문구에는 있는데 덜 눌림
        self.assertEqual(got["k3"]["cause"], "landing")     # 문구도 있고 잘 눌림 → 랜딩 페이지
        self.assertEqual(got["k4"]["cause"], "copy")        # 광고 문구에 키워드가 없음
        self.assertEqual(low_quality([kw("k5", "저상 침대", 1000, 40, 3, "g3")],
                                     [{"adgroupId": "g3", "headline": "{keyword:침대} 특가"}])[0]["cause"], "landing")

    def test_review_blocked_items_are_reported(self):
        from optimize import review_audit, review_block
        self.assertEqual(review_block({"status": "ELIGIBLE", "statusReason": "ELIGIBLE"}), "")
        self.assertEqual(review_block({"inspectStatus": "REJECTED"}), "검수 보류")
        self.assertEqual(review_block({"statusReason": "KEYWORD_REJECTED"}), "검수 보류")
        self.assertEqual(review_block({"inspectStatus": "REJECTED", "userLock": True}), "")   # 직접 끈 건 제외
        for why, want in (("AD_DISAPPROVED", "검수 보류"), ("KEYWORD_DISAPPROVED", "검수 보류"), ("AD_UNDER_REVIEW", ""), ("BUSINESS_CHANNEL_UNDER_REVIEW", "")):
            self.assertEqual(review_block({"status": "PAUSED", "statusReason": why}), want, why)
        self.assertEqual(review_audit([]), [])
        out = review_audit([{"kind": "keyword", "name": "원목침대", "adgroup": "침대"},
                            {"kind": "ad", "name": "nad-1", "adgroup": "소파"}])
        self.assertIn("2개", out[0]["title"])
        self.assertIn("원목침대", out[0]["detail"])
        self.assertIn("소파", out[0]["detail"])

    def test_disapproved_ads_reach_the_customer(self):
        """반려된 문구 · 품절 상품을 실제 리포트까지, 꺼 둔 것은 빼고 (12-24 실제 고객)."""
        import collect
        class Api(FakeAPI):
            def ads(self, cid, gid):
                rows = [dict(a) for a in super().ads(cid, gid)]
                for a in rows:
                    a.update(status="PAUSED", statusReason="AD_ABNORMAL_INTERLOCK" if "SHOPPING" in str(a.get("type", "")).upper() else "AD_DISAPPROVED")
                return rows
        rep = collect.build_report(Api(), {"id": "1", "name": "샵"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=False)
        titles = " / ".join(x["title"] for x in rep["insights"])
        self.assertIn("네이버 검수에서 막혀", titles)
        self.assertIn("상품 연결이 끊겨", titles)
        self.assertEqual(rep["setupPlan"]["items"][0]["area"], "광고 심사")
        self.assertTrue(rep["offAds"]["review"]["items"] and rep["offAds"]["unlinked"]["items"])      # 고칠 수 있게 전체 목록도

    def test_off_ads_full_list(self):
        from optimize import off_ads, review_audit
        goods = [{"kind": "product", "name": f"나무 의자  {i}번 아주 긴 이름의 거실용 상품", "adgroup": "g"} for i in range(23)]
        out = off_ads(goods + [{"kind": "ad", "name": "nad-1", "adgroup": "소파"}] * 2, ["책상", "책상"])
        self.assertEqual((out["review"]["total"], len(out["review"]["items"])), (25, 24))
        self.assertEqual(out["review"]["items"][-1], {"kind": "ad", "name": "", "adgroup": "소파", "n": 2})      # 문구는 번호 대신 광고그룹
        self.assertEqual(out["unlinked"], {"total": 2, "items": [{"kind": "product", "name": "책상", "n": 2}]})
        self.assertEqual(off_ads([], []), {})
        self.assertIn("나무 의자 0번 아주 긴 이름의 거실…", review_audit(goods)[0]["detail"])      # 잘린 이름은 잘렸다고 보이게

    def test_words_fit_the_customer(self):
        from analyze import rule_summary
        from calendar_kr import season_signal
        from insights import topic
        self.assertEqual([topic(w) for w in ("화요일", "16~19시", "PC")], ["화요일은", "16~19시는", "PC는"])
        res = {"mode": "efficiency", "items": [], "totals": {"cost": 1000, "clk": 10, "conv": 0, "sales": 0}, "byVerdict": {}, "saving": 0, "lossCost": 0}
        self.assertIn("스마트플레이스", " ".join(rule_summary({**res, "tracking": {"status": "platform"}}, Settings())))
        self.assertIn("설정하면", " ".join(rule_summary(res, Settings())))
        def api(before, after):
            return type("A", (), {"stats": lambda self, c, i, a, b: {"c": {"clkCnt": before if a < "2025-12-20" else after}}})()
        day = dt.date(2026, 12, 24)
        self.assertIsNone(season_signal(api(1000, 2500), "1", ["c"], day))        # +400%: 작년에 광고를 늘린 것
        self.assertIsNone(season_signal(api(40, 30), "1", ["c"], day))            # 클릭이 너무 적음
        self.assertAlmostEqual(season_signal(api(1000, 750), "1", ["c"], day)["next14"], 0.5)

    def test_negative_candidates_are_careful(self):
        from insights import negative_candidates
        s = Settings(margin=40, vat=False)
        names = {"g1": ("c", "침대"), "g2": ("c", "중고침대")}
        def kw(name, gid, verdict, cost):
            return {"name": name, "level": "keyword", "adgroup": names[gid][1], "adgroupId": gid, "verdict": verdict, "cost": cost}
        # g1: 광고비 대부분이 잘 되는 키워드, 감액 키워드 하나 있다고 '나쁜 그룹'이 아님
        items = [kw("원목침대", "g1", "증액", 90000), kw("철제침대", "g1", "감액", 10000),
                 kw("중고침대", "g2", "감액", 50000), kw("침대매트", "g2", "중단 검토", 50000)]
        terms = [{"adgroup": "g1", "term": "침대 프레임 추천", "imp": 100, "clk": 5, "cost": 3000},
                 {"adgroup": "g2", "term": "원목침대 퀸", "imp": 100, "clk": 5, "cost": 3000},     # 잘 되는 키워드 포함
                 {"adgroup": "g2", "term": "침대 쿠션", "imp": 100, "clk": 5, "cost": 3000},
                 {"adgroup": "g2", "term": "중고 침대 매입", "imp": 100, "clk": 5, "cost": 3000},   # 업체가 '중고'를 삼
                 {"adgroup": "g1", "term": "침대 무료 나눔", "imp": 100, "clk": 2, "cost": 1000}]
        got = {n["term"]: n for n in negative_candidates(terms, items, names, s)}
        self.assertEqual(set(got), {"침대 쿠션", "침대 무료 나눔", "중고 침대 매입"})
        self.assertEqual(got["침대 무료 나눔"]["kind"], "review")     # 잘 되는 그룹(g1)이라 자동으로 막지 않고 사람이 봄
        # 나쁜 그룹의 '무료' 검색어는 자동 등록 대상, '무료배송'은 사려는 사람이라 대상 아님
        more = [{"adgroup": "g2", "term": "침대 무료 나눔", "imp": 100, "clk": 2, "cost": 1000},
                {"adgroup": "g2", "term": "원목침대 무료배송", "imp": 100, "clk": 1, "cost": 500}]
        got2 = {(n["adgroup"], n["term"]): n for n in negative_candidates(more, items, names, s)}
        self.assertEqual(got2[("중고침대", "침대 무료 나눔")]["kind"], "junk")
        self.assertNotIn(("중고침대", "원목침대 무료배송"), got2)
        self.assertEqual(got["침대 쿠션"]["kind"], "review")
        self.assertEqual(got["중고 침대 매입"]["kind"], "review")      # '중고'는 업체가 사는 말 → 자동 등록 대상(junk)이 아님

    def test_cafe_is_not_told_to_block_its_own_customers(self):
        """클릭 효율로만 판단하는 계정: '감액'은 클릭이 비싸다는 뜻일 뿐, 잘 눌린 검색어를 막으라고 하지 않음 (12-23 실제 고객)."""
        from insights import negative_candidates
        items = [{"name": "연남동디저트카페", "level": "keyword", "adgroup": "G", "adgroupId": "g", "verdict": "감액", "cost": 16000}]
        terms = [{"adgroup": "g", "term": t, "imp": 100, "clk": 7, "cost": 800} for t in ("연남카페", "연남동케이크", "카페 알바 구인")]
        names = {"g": ("C", "G")}
        self.assertIn("연남카페", {x["term"] for x in negative_candidates(terms, items, names, Settings())})
        got = {x["term"] for x in negative_candidates(terms, items, names, Settings(), by_result=False)}
        self.assertFalse(got & {"연남카페", "연남동케이크"})
        self.assertIn("카페 알바 구인", got)                              # 일자리 찾는 말은 그대로 후보
        from plan import build_plan
        ai = [{"term": "연남감성술집", "cost": 400, "kind": "ai"}]
        self.assertIn("후보 1개 확인", build_plan({"negativeKeywords": ai})[0]["title"])
        self.assertIn("1개 등록", build_plan({"negativeKeywords": [{**ai[0], "kind": "junk"}]})[0]["title"])

    def test_place_groups_are_not_told_to_add_powerlink_extensions(self):
        from types import SimpleNamespace
        from optimize import extension_audit
        from setup_plan import setup_plan
        api = SimpleNamespace(ad_extensions=lambda c, g: [])
        items = [Item(id=i, name=i, level="adgroup", adgroup=i, adgroup_id=i, cost=1000) for i in ("place", "power")]
        info = {}
        out = extension_audit(api, "1", items, info, {"place"})
        self.assertIn("1개", out[0]["title"]); self.assertNotIn("place", out[0]["detail"]); self.assertFalse(info["placeOnly"])
        self.assertEqual(extension_audit(api, "1", items[:1], info, {"place"}), []); self.assertTrue(info["placeOnly"])
        row = next(x for x in setup_plan({"client": {"name": "가게"}, "insights": [], "extPlaceOnly": True})["items"] if x["area"] == "확장소재")
        self.assertEqual(row["status"], "info"); self.assertIn("스마트플레이스", row["action"])

    def test_ab_tests_keep_loser_that_sells_more(self):
        from optimize import ab_tests
        win = {"adId": "nad-w", "adgroupId": "g1", "adgroup": "g", "campaign": "c", "headline": "자극적 제목",
               "imp": 10000, "clk": 500, "conv": 2, "sales": 100000}
        lose = {"adId": "nad-l", "adgroupId": "g1", "adgroup": "g", "campaign": "c", "headline": "정직한 제목",
                "imp": 10000, "clk": 300, "conv": 6, "sales": 400000}
        self.assertEqual(ab_tests([win, lose]), [])                     # 덜 눌려도 더 팔면 끄지 않음
        poor = {**lose, "conv": 1, "sales": 30000}
        self.assertEqual([x["loserAdId"] for x in ab_tests([win, poor])], ["nad-l"])
        nosale = {**lose, "conv": 0, "sales": 0}
        self.assertEqual([x["loserAdId"] for x in ab_tests([win, nosale])], ["nad-l"])

    def test_silent_keywords(self):
        from optimize import silent_audit
        kw = lambda i: Item(id=f"nkw-{i}", name=f"키워드{i}", level="keyword", adgroup="그룹")
        self.assertEqual(silent_audit([kw(i) for i in range(4)]), [])        # 몇 개는 흔함, 말하지 않음
        out = silent_audit([kw(i) for i in range(7)])
        self.assertIn("7개", out[0]["title"])
        self.assertIn("키워드0", out[0]["detail"])

    def test_competition_alert(self):
        from optimize import competition_alert
        def kw(name, clk, cost, rank, h_clk, h_cost, h_rank, verdict="유지"):
            return Item(id=name, name=name, level="keyword", clk=clk, cost=cost, rank=rank, verdict=verdict,
                        extra={"histClk": h_clk, "histCost": h_cost, "histRank": h_rank})
        items = [kw("경쟁", 100, 60000, 4.0, 100, 50000, 2.0),        # 클릭당 500→600, 2위→4위
                 kw("내가내림", 100, 40000, 4.0, 100, 50000, 2.0),    # 비용도 내려감 → 내 조정
                 kw("내가올림", 100, 60000, 1.5, 100, 50000, 2.0),    # 순위 오름 → 내 조정
                 kw("적음", 10, 6000, 4.0, 10, 5000, 2.0)]           # 클릭 적음 → 판단 안 함
        out = competition_alert(items)
        self.assertEqual(len(out), 1)
        self.assertIn("1개", out[0]["title"])
        self.assertIn("'경쟁' 2.0위→4.0위", out[0]["detail"])
        self.assertEqual(competition_alert([items[1], items[2]]), [])

    def test_ab_tests_compare_only_the_days_both_ran(self):
        """새 문구의 며칠과 기존 문구의 4주를 비교하지 않음 · 7일 전에는 판정하지 않음 · 모두 끄라고 하지 않음."""
        from optimize import AB_LINE, ab_tests, ab_windows
        until = dt.date(2026, 11, 30)
        ad = lambda i, reg, imp=9000, clk=300: {"adId": i, "adgroupId": "g1", "adgroup": "g", "campaign": "c", "headline": i, "imp": imp, "clk": clk, "regTm": reg}
        asked = []

        def fetch(clicks):
            return lambda ids, start: asked.append((ids, start)) or {i: {"impCnt": 6000, "clkCnt": clicks[i]} for i in ids}
        old, new = ad("old", "2025-01-01T00:00:00.000Z", 28000, 1400), ad("new", "2026-11-14T16:00:00.000Z", 6000, 180)      # 한국 시간 11-15 등록
        run = lambda ads, clicks: ab_tests(ads, until, ab_windows(ads, until, fetch(clicks)))
        # 4주 통산으로는 5.0% 대 3.0% 라 '새 문구가 졌음'이지만, 함께 나간 11-16 부터는 둘 다 3% 안팎
        self.assertEqual([t["loserAdId"] for t in ab_tests([old, new])], ["new"])
        self.assertEqual(run([old, new], {"old": 185, "new": 180}), [])
        self.assertEqual(asked, [(["new", "old"], "2026-11-16")])
        t = run([old, new], {"old": 300, "new": 180})[0]
        self.assertEqual((t["loserAdId"], t["winnerCtr"], t["loserCtr"]), ("new", 0.05, 0.03))
        self.assertGreater(t["confidence"], 0.95)
        # 함께 나간 지 7일이 안 되면 묻지도 판정하지도 않음 · 등록일을 모르면 최근 12주
        asked.clear()
        self.assertEqual(run([old, ad("new", "2026-11-26T00:00:00.000Z")], {"old": 600, "new": 60}), [])
        self.assertEqual(asked, [])
        run([old, ad("new", "")], {"old": 180, "new": 180})
        self.assertEqual(asked[0][1], "2026-09-08")
        # 한 번 볼 때의 95%(z 1.96)를 겨우 넘는 차이는 아직 모르는 것 (매일 보면 똑같은 문구도 네 번에 한 번 넘음)
        self.assertEqual(ab_tests([ad("a", "", 6000, 240), ad("b", "", 6000, 195)]), [])
        self.assertGreater(AB_LINE[3], AB_LINE[2])
        # 기간이 달라 돌고 돌며 지는 경우: 그 그룹의 문구를 모두 끄지 않음
        three = [ad("a", ""), ad("b", "2026-10-01T00:00:00Z"), ad("c", "2026-11-01T00:00:00Z")]
        w = {"2026-10-02": {"a": (9000, 450), "b": (9000, 250), "c": (0, 0)}, "2026-11-02": {"a": (9000, 100), "b": (9000, 450), "c": (9000, 270)}}
        win = {k: {i: {"imp": n, "clk": c, "conv": 0, "sales": 0} for i, (n, c) in v.items()} for k, v in w.items()}
        self.assertLess(len(ab_tests(three, until, win)), 3)

    def test_rehearsal_says_whether_ad_dates_were_read(self):
        from insights import ad_profile
        from rehearsal import reg_read
        ads = [{"adgroupId": "g", "imp": 10, "clk": 1, "regTm": r} for r in ("2026-01-01T00:00:00Z", "")]
        self.assertEqual([reg_read(ad_profile(x, 0, True)) for x in (ads, ads[:1], ads[1:])], ["일부", "모두", "없음"])
        self.assertEqual((reg_read(""), reg_read(None)), ("", ""))

    def test_ab_loser_must_also_lose_week_by_week(self):
        import datetime as dt
        from optimize import ab_tests, ab_windows
        until = dt.date(2026, 11, 29)
        ads = [{"adId": i, "adgroupId": "g", "adgroup": "g", "campaign": "c", "headline": i, "imp": 1, "clk": 0, "regTm": "2026-11-01T00:00:00Z"} for i in ("old", "new")]
        def judge(weeks):      # weeks: 오래된 주부터 {adId: (노출, 클릭)}, 함께 나간 4주
            calls = []
            def fetch(ids, a, b=until.isoformat()):
                lo, hi = ((until - dt.date.fromisoformat(x)).days for x in (b, a))
                if b != until.isoformat() or hi - lo == 6:
                    calls.append((a, b))
                w = [weeks[3 - k] for k in range(4) if lo <= k * 7 and k * 7 + 6 <= hi]
                return {i: {"impCnt": sum(x[i][0] for x in w), "clkCnt": sum(x[i][1] for x in w)} for i in ids}
            out = ab_tests(ads, until, ab_windows(ads, until, fetch), fetch)
            return [t["loserAdId"] for t in out], calls
        # 두 문구는 매주 클릭률이 똑같음: 클릭률이 낮은 앞 두 주에는 old 가, 높은 뒤 두 주에는 new 가 많이 나갔을 뿐
        same = [{"old": (4000, 80), "new": (1000, 20)}] * 2 + [{"old": (1000, 40), "new": (4000, 160)}] * 2
        lost, calls = judge(same)
        self.assertEqual(lost, [])
        self.assertEqual(calls, [("2026-11-23", "2026-11-29"), ("2026-11-16", "2026-11-22"), ("2026-11-09", "2026-11-15"), ("2026-11-02", "2026-11-08")])
        pooled = [{**a, "imp": sum(w[a["adId"]][0] for w in same), "clk": sum(w[a["adId"]][1] for w in same)} for a in ads]
        self.assertEqual([t["loserAdId"] for t in ab_tests(pooled)], ["old"])      # 합친 숫자로만 보면 졌다고 나옴
        # 매주 정말로 덜 눌린 문구는 그대로 짐
        self.assertEqual(judge([{"old": (2500, 60), "new": (2500, 100)}] * 4)[0], ["old"])
        # 진 문구가 없으면 더 묻지 않음
        self.assertEqual(judge([{"old": (2500, 100), "new": (2500, 100)}] * 4), ([], []))

    def test_ab_tests_rarely_kill_an_equal_ad(self):
        """똑같은 두 문구를 6주 동안 매일 판정: 예전 기준은 셋에 하나꼴로 하나를 껐음."""
        import random
        from optimize import ab_tests
        rng, killed = random.Random(3), 0
        for _ in range(150):
            n, x = 0, [0.0, 0.0]
            for day in range(1, 43):
                n += 700
                x = [v + max(0.0, rng.gauss(21, math.sqrt(21))) for v in x]
                if day >= 7 and ab_tests([{"adId": i, "adgroupId": "g", "adgroup": "g", "campaign": "c", "headline": i, "imp": n, "clk": v} for i, v in zip("ab", x)]):
                    killed += 1
                    break
        self.assertLess(killed / 150, 0.08)

    def test_ab_tests_do_not_mix_same_named_groups(self):
        from optimize import ab_tests
        ads = [{"adId": "a", "adgroup": "기본 그룹", "adgroupId": "grp-1", "campaign": "c1", "headline": "A", "imp": 5000, "clk": 300},
               {"adId": "b", "adgroup": "기본 그룹", "adgroupId": "grp-2", "campaign": "c2", "headline": "B", "imp": 5000, "clk": 50}]
        self.assertEqual(ab_tests(ads), [])          # 서로 다른 그룹이라 비교하지 않음

    def test_experiment_assignment_stable(self):
        from optimize import assign_experiment
        mk = lambda: [Item(id=f"k{i}", name=f"k{i}", level="keyword", verdict="감액") for i in range(20)]
        a, b = mk(), mk()
        ea, eb = assign_experiment(a, "c1"), assign_experiment(b, "c1")
        self.assertEqual([i.extra["experiment"] for i in a], [i.extra["experiment"] for i in b])
        self.assertEqual(ea["test"] + ea["control"], 20)
        self.assertGreater(min(ea["test"], ea["control"]), 3)
        self.assertIsNone(assign_experiment(mk()[:5], "c1"))
        _, rep = self.rep(experiment=True)
        self.assertNotIn("experiment", rep)          # 가짜 계정은 감액·증액 키워드가 10개 미만


class SimulationTest(unittest.TestCase):
    """가상 시장에서 12주: 추천을 따르면 그대로 두는 것보다 이익이 늘어야 함 (빠른 점검용, 시드 1개)."""

    def test_ours_beats_baseline(self):
        import simulate
        base = simulate.run(1, "baseline")["profit"]
        ours = simulate.run(1, "ours")["profit"]
        best = simulate.run(1, "oracle")["profit"]
        self.assertGreater(ours, base)
        self.assertLessEqual(ours, best * 1.05)


class ReviewFixesTest(unittest.TestCase):
    """코드 검토에서 나온 버그들이 다시 생기지 않게."""

    def test_signup_only_account_keeps_all_conversions(self):
        class SignupOnly(FakeAPI):
            def stat_reports(self, cid, report_tp, days, wait=180.0):
                if report_tp != "AD_CONVERSION_DETAIL":
                    return {d: [] for d in days}
                first = days[0].replace("-", "")
                rows = [[first, "1", "cmp-1", "grp-1", "kw-good", "nad-a1", "ch", "1", "M", "1", "2", "20", "900000"],
                        [first, "1", "cmp-2", "grp-2", "-", "nad-p1", "ch", "1", "M", "1", "2", "6", "400000"]]
                return {d: (rows if i == 0 else []) for i, d in enumerate(days)}
        rep = build_report(SignupOnly(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        self.assertEqual(rep["convBasis"]["basis"], "all")
        self.assertEqual(rep["mode"], "profit")
        self.assertTrue(any("다른 종류 전환만" in d for d in rep["diagnostics"]))

    def test_summaries_match_final_verdicts(self):
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        counts = {}
        for it in rep["items"]:
            counts[it["verdict"]] = counts.get(it["verdict"], 0) + 1
        self.assertEqual({k: v["count"] for k, v in rep["byVerdict"].items() if v["count"]}, counts)
        self.assertIn("naverShown", rep)
        self.assertTrue(rep["summary"])

    def test_notes_follow_final_verdict(self):
        s = Settings(margin=25)
        it = Item(id="k", name="k", level="keyword", campaign="c", adgroup="g", clk=35, cost=10000, sales=60000, rank=5)
        other = Item(id="o", name="o", level="keyword", campaign="c", adgroup="g", clk=2000, cost=1_000_000, sales=1_500_000)
        res = analyze([it, other], s)
        k = next(i for i in res["items"] if i.id == "k")
        self.assertNotEqual(k.verdict, "증액")
        self.assertNotIn("순위 올릴 여지", k.note)                 # 옛 판정(증액)의 메모가 남지 않음

    def test_saving_uses_tuned_step(self):
        s = Settings(margin=25, step=0.1)
        res = analyze([Item(id="a", name="a", level="keyword", clk=100, cost=10000, sales=30000)], s)   # 감액
        self.assertEqual(res["byVerdict"]["감액"]["count"], 1)
        self.assertEqual(res["saving"], 1000)

    def test_missing_report_day_is_not_zero_sales(self):
        from collect import ConvBasis

        class Api:
            def stat_reports(self, cid, tp, days, wait=180.0):
                return {d: [] for d in days[:-1]}             # 어제 보고서는 아직 못 받음
        cb = ConvBasis(Api(), "1", Settings(), dt.date(2026, 11, 1), dt.date(2026, 11, 28), dt.date(2026, 11, 29),
                       "daily", [])
        cb.basis = "purchase"
        cb.by_date = {}
        self.assertEqual(cb.for_date("2026-11-29", 3, 50000), (3, 50000))   # 통계 그대로
        self.assertEqual(cb.for_date("2026-11-28", 3, 50000), (0.0, 0.0))   # 받은 날인데 구매 없음 → 0

    def test_partial_days_do_not_trigger_dry_alert(self):
        day = lambda cost, conv, partial=False: {"date": "d", "cost": cost, "conv": conv, "sales": conv * 10000,
                                                 "clk": 10, **({"partial": True} if partial else {})}
        daily = [day(10000, 1)] * 6 + [day(10000, 0), day(10000, 0, True), day(10000, 0, True)]
        self.assertEqual([a for a in find_alerts(daily, has_conversion=True) if "전환 0건" in a["title"]], [])

    def test_budget_compares_without_vat(self):
        from optimize import budget_exhaustion
        camps = [{"nccCampaignId": "c", "name": "c", "useDailyBudget": True, "dailyBudget": 10000}]
        hourly = {"c": {f"{h:02d}": {"impCnt": 1} for h in range(9, 17)}}
        self.assertEqual(budget_exhaustion(camps, hourly, {"c": 8500}, {}), [])        # 85% 사용 → 아직 아님
        self.assertEqual(len(budget_exhaustion(camps, hourly, {"c": 9500}, {})), 1)
        self.assertFalse(budget_exhaustion(camps, hourly, {"c": 9500}, {})[0]["steady"])            # 7일 자료 없음
        self.assertFalse(budget_exhaustion(camps, hourly, {"c": 9500}, {}, {"c": 4000})[0]["steady"])  # 어제만 반짝
        self.assertTrue(budget_exhaustion(camps, hourly, {"c": 9500}, {}, {"c": 9000})[0]["steady"])   # 늘 모자람

    def test_no_noop_bid_suggestion(self):
        from collect import suggest_bids

        class Api:
            def position_bids(self, *a, **k): return {}
        it = Item(id="k", name="k", level="keyword", bid=70, clk=5, cost=350, verdict="감액")
        suggest_bids(Api(), "1", [it], Settings())
        self.assertEqual(it.suggested_bid, 0)
        self.assertNotIn("70원 → 70원", it.action)

    def test_text_mail_efficiency_has_no_profit(self):
        rep = {"client": {"name": "샵"}, "period": {"since": "a", "until": "b"}, "mode": "efficiency",
               "totals": {"cost": 1000, "profit": 0}}
        self.assertNotIn("실제 남은 돈", build_text(rep, "https://x", ["a"]))

    def test_failure_log_has_no_error_body(self):
        import run
        from unittest import mock
        from naver_api import NaverAdsError

        class Boom(FakeAPI):
            def campaigns(self, cid):
                raise NaverAdsError(400, '{"customerId":"9999999","msg":"비밀 업체명"}')
        printed = []
        envs = {"MODE": "dry-run", "NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1", "ONLY": "",
                "MONTH": "", "MONTHLY": "", "ANTHROPIC_API_KEY": "", "SMARTSTORE_APPS": ""}
        with mock.patch.dict("os.environ", envs), mock.patch.object(run, "NaverAds", lambda *a, **k: Boom()), \
                mock.patch("builtins.print", side_effect=lambda *a, **k: printed.append(" ".join(map(str, a)))):
            with self.assertRaises(SystemExit):          # 모든 고객이 실패하면 실행 자체를 실패로 끝냄 (의도)
                run.main()
        out = "\n".join(printed)
        self.assertIn("실패 (NaverAdsError 400", out)
        self.assertNotIn("9999999", out)
        self.assertNotIn("비밀 업체명", out)


class FuzzTest(unittest.TestCase):
    """네이버 응답에 빈 값·'-'·'NaN'·음수·터무니없이 큰 값·이상한 이름이 섞여도 멈추지 않고,
    리포트에 NaN·음수 클릭·말이 안 되는 입찰가가 나오지 않아야 함 (무작위 300가지)."""

    def test_messy_api_data(self):
        import random
        junk_vals = [None, "", "-", "< 10", "1,234", "abc", 0, -5, 1e12, float("nan"), "NaN", "  7 ", 3.5, True]

        class Fuzz(FakeAPI):
            def __init__(self, r):
                super().__init__()
                self.r = r

            def get(self, path, customer_id=None, **params):
                res = super().get(path, customer_id, **params)
                r = self.r
                j = lambda v: r.choice(junk_vals) if r.random() < 0.3 else v
                if path == "/stats" and isinstance(res, dict):
                    for row in res.get("data", []):
                        for k in [k for k in row if k != "id"]:
                            row[k] = j(row[k])
                if path in ("/ncc/keywords", "/ncc/adgroups") and isinstance(res, list):
                    for o in res:
                        if r.random() < 0.3:
                            o["bidAmt"] = r.choice(junk_vals)
                        if "keyword" in o and r.random() < 0.2:
                            o["keyword"] = r.choice(["", "<script>x</script>", "a" * 300])
                if path == "/billing/bizmoney":
                    return {"bizmoney": r.choice(junk_vals)}
                return res
        for seed in range(300):
            r = random.Random(seed)
            conf = {"margin": r.choice([25, 1, 100, 0, "x", None]), "refundRate": r.choice([None, 0, 80, 99]),
                    "convBasis": r.choice(["purchase", "all", "weird"]), "minClicks": r.choice([30, 1, 0])}
            api = Fuzz(r)
            api.no_conv_report = r.random() < 0.5
            rep = build_report(api, {"id": "1", "name": "샵"}, Settings.from_dict(conf), dt.date(2026, 11, 30))
            json.dumps(rep, allow_nan=False)
            for it in rep["items"]:
                self.assertGreaterEqual(it["clk"], 0)
                self.assertGreaterEqual(it["cost"], 0)
                if it.get("suggestedBid"):
                    self.assertGreaterEqual(it["suggestedBid"], 70)
            build_html(rep, "https://x", rep["summary"])

    def test_to_num_rejects_garbage(self):
        for v in (float("nan"), float("inf"), "NaN", -3, 1e15, True, "x"):
            self.assertEqual(to_num(v), 0.0)
        self.assertEqual(to_num(" 1,200 "), 1200.0)


class AccountsTest(unittest.TestCase):
    """대행사 키 하나 / 광고 계정마다 키 / 둘 다."""

    def make(self, linked):
        made = []

        class Api(FakeAPI):
            def __init__(self, key, sec, cid):
                super().__init__()
                self.key, self.cid = key, cid
                made.append(self)

            def clients(self):
                return linked
        return Api, made

    def test_agency_key_with_clients(self):
        from accounts import load_accounts
        Api, made = self.make([{"id": "111", "name": "샵1", "loginId": "s1"}])
        acc = load_accounts({"NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "9"}, make=Api)
        self.assertEqual([c["id"] for c in acc.clients], ["111"])
        self.assertIs(acc.api_for("111"), made[0])

    def test_empty_links_means_own_account(self):
        from accounts import load_accounts
        Api, _ = self.make([])
        acc = load_accounts({"NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "2345678"}, make=Api)
        self.assertEqual([c["id"] for c in acc.clients], ["2345678"])
        self.assertTrue(any("하나만" in n for n in acc.notes))

    def test_per_account_keys(self):
        from accounts import load_accounts
        Api, made = self.make([])
        raw = json.dumps([{"name": "가게A", "customerId": "111", "apiKey": "ka", "secret": "sa"},
                          {"name": "가게B", "customerId": "222", "apiKey": "kb", "secret": "sb"},
                          {"name": "빠짐", "customerId": "333"}])
        acc = load_accounts({"NAVER_ACCOUNTS": raw}, make=Api)
        self.assertEqual([(c["id"], c["name"]) for c in acc.clients], [("111", "가게A"), ("222", "가게B")])
        self.assertEqual(acc.api_for("222").key, "kb")
        self.assertTrue(any("3번째" in n for n in acc.notes))
        self.assertNotIn("sb", " ".join(acc.notes))                    # 키 값은 남기지 않음

    def test_both_and_bad_json(self):
        from accounts import load_accounts
        Api, made = self.make([{"id": "111", "name": "", "loginId": ""}])
        acc = load_accounts({"NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "9",
                             "NAVER_ACCOUNTS": json.dumps([{"name": "가게A", "customerId": "111", "apiKey": "ka", "secret": "sa"}])},
                            make=Api)
        self.assertEqual([(c["id"], c["name"]) for c in acc.clients], [("111", "가게A")])
        self.assertEqual(acc.api_for("111").key, "ka")                 # 계정 키가 우선
        self.assertTrue(load_accounts({"NAVER_ACCOUNTS": "[깨짐", "NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s",
                                       "NAVER_CUSTOMER_ID": "9"}, make=Api).notes)
        with self.assertRaises(SystemExit):
            load_accounts({}, make=Api)


class WatchTest(unittest.TestCase):
    def test_resting(self):
        import watch
        import run
        self.assertTrue(run.resting_now({"resting": True}, {"daily": [{"cost": 900}, {"cost": 0}]}))
        self.assertTrue(run.resting_now({"resting": True}, {}))
        self.assertFalse(run.resting_now({"resting": True}, {"daily": [{"cost": 0}, {"cost": 900}]}))      # 어제 다시 켬
        self.assertFalse(run.resting_now({}, {"daily": [{"cost": 0}]}))
        al = [{"type": t} for t in ("spike", "stopped", "balance")]
        kinds = lambda conf, live: [a["type"] for a in watch.unless_resting(conf, live, al)]
        self.assertEqual(kinds({"resting": True}, {"cost": 0}), ["spike"])
        self.assertEqual(kinds({"resting": True}, {}), ["spike"])
        self.assertEqual(kinds({"resting": True}, {"cost": 500}), ["spike", "stopped", "balance"])      # 다시 켠 날
        self.assertEqual(kinds({}, {"cost": 0}), ["spike", "stopped", "balance"])

    def api(self, today_cost, today_clk, biz=1_000_000):
        class Api(FakeAPI):
            def stats_breakdown(self, cid, ids, since, until, breakdown, fields=None):
                # 지난 7일 합계: 매시간 7,000원·7클릭 → 하루 평균 시간당 1,000원·1클릭
                return {f"{h:02d}": {"salesAmt": 7000, "clkCnt": 7} for h in range(24)}

            def stats(self, cid, ids, since, until, fields=None, chunk=100):
                if since == until == "2026-11-30":
                    return {"cmp-1": {"salesAmt": today_cost, "clkCnt": today_clk}}
                return super().stats(cid, ids, since, until)

            def bizmoney(self, cid):
                return biz
        return Api()

    def now(self, h):
        from run import KST
        return dt.datetime(2026, 11, 30, h, 10, tzinfo=KST)

    def test_spike_stopped_balance(self):
        import watch
        a = watch.check_client(self.api(40000, 10), "1", self.now(15))     # 평소 15시까지 15,000원
        self.assertEqual([x["type"] for x in a], ["spike"])
        a = watch.check_client(self.api(0, 0), "1", self.now(22))          # 평소 22시까지 22클릭
        self.assertEqual([x["type"] for x in a], ["stopped"])
        a = watch.check_client(self.api(5000, 5, biz=5000), "1", self.now(10))
        self.assertEqual([x["type"] for x in a], ["balance"])                 # 하루 24,000원의 절반 미만
        self.assertEqual(watch.check_client(self.api(5000, 5), "1", self.now(10)), [])

    def test_unreadable_numbers_are_not_zero(self):
        """네이버가 이상한 값을 주면 '충전금 0원' · '클릭 0' 긴급 알림을 내지 않음. 정말 0이면 그대로 알림. 평소 값이 깨져도 점검은 계속."""
        import watch
        for v, want in [("-", None), ("", None), ([], None), (True, None), (None, None), (0, 0), ("1,200", 1200), (-5, 0)]:
            n = NaverAds("k", "s", "1"); n.get = lambda *a, **k: {"bizmoney": v}
            self.assertEqual(n.bizmoney("1"), want, v)
        prof = {"days": 14, "until": "2026-11-29", "hour": {str(h): {"salesAmt": 14000, "clkCnt": 28} for h in range(24)}}

        def kinds(*rows, p=prof):
            api, left = self.hourly_api({}), list(rows)
            api.stats = lambda *a, **k: left.pop(0) if len(left) > 1 else left[0]
            return [x["type"] for x in watch.check_client(api, "1", self.now(22), p)]
        zero, ok = {"cmp-1": {"salesAmt": 0, "clkCnt": 0}}, {"cmp-1": {"salesAmt": 9000, "clkCnt": 9}}
        self.assertEqual(kinds(zero), ["stopped"])
        self.assertEqual(kinds({}), ["stopped"])                                       # 두 번 물어도 아무것도 없으면 정말 안 나간 것
        self.assertEqual(kinds({}, ok), [])                                            # 한 번 빈 답을 준 것
        self.assertEqual(kinds({"cmp-1": {"salesAmt": 9000}}), [])
        self.assertEqual(kinds({"cmp-1": {"salesAmt": 0, "clkCnt": "-"}}), [])
        for bad in [{**prof, "days": "가", "off": 3, "offWeekdays": "x"}, {**prof, "hour": {**prof["hour"], "3": None, "4": {"salesAmt": []}}}]:
            self.assertEqual(kinds(zero, p=bad), ["stopped"])
        for bad in [{**prof, "hour": 3}, [], "x", {"hour": {"1": 2}}]:
            self.assertEqual(kinds(zero, p=bad), [])
        # 평소 시간대가 일부만 온 날: 하루 전체와 맞춰 보고, 정말 많이 쓴 날만 급증으로 알림
        part = {"days": 14, "until": "2026-11-29", "hour": {str(h): {"salesAmt": 14000, "clkCnt": 14} for h in range(6)}}      # 실제 하루 24,000원 중 6,000원만

        def spike(today, p):
            api = self.hourly_api({})
            api.stats = lambda cid, ids, since, until, *a, **k: {"cmp-1": {"salesAmt": today if since == "2026-11-30" else 24000, "clkCnt": 9}}
            return [x["type"] for x in watch.check_client(api, "1", self.now(22), p)]
        self.assertEqual(spike(22000, part), [])
        self.assertEqual(spike(60000, part), ["spike"])
        w = [{"id": "a", "avg": 100}, {"id": "b", "avg": 100}]
        self.assertEqual(watch.runaway_candidates(w, {"a": {"salesAmt": 9000, "ccnt": "-"}, "b": {"salesAmt": 9000, "ccnt": 0}}), [{"id": "b", "today": 9000, "conv": 0}])

    def test_live_balance_goes_to_website(self):
        """1시간마다 읽은 잔액 · 오늘 광고비를 콘솔에 넘김. 꺼 둔 고객은 잔액만, 넘기기에 실패해도 점검은 계속."""
        import watch
        live = {}
        watch.check_client(self.api(5000, 5, biz=30000), "1", self.now(10), None, live)
        self.assertEqual(live, {"biz": 30000, "cost": 5000})
        off = self.api(0, 0, biz=700); off.campaigns = lambda cid: []
        live = {}
        self.assertEqual(watch.check_client(off, "1", self.now(10), None, live), []); self.assertEqual(live, {"biz": 700, "idle": True})
        sent = []

        class Dash:
            def call(self, *a): sent.append(a)

        class Down:
            def call(self, *a): raise RuntimeError("x")
        watch.send_live(Dash(), {"1": live, "2": {}}); watch.send_live(Dash(), {"2": {}}); watch.send_live(Down(), {"1": live})
        self.assertEqual(sent, [("PUT", "/ads/api/live", {"rows": {"1": {"biz": 700}}})])

    def hourly_api(self, hourly, today_clk=0, biz=1_000_000):
        class Api(FakeAPI):
            def stats_breakdown(self, cid, ids, since, until, breakdown, fields=None):
                return hourly

            def stats(self, cid, ids, since, until, fields=None, chunk=100):
                if since == until == "2026-11-30":
                    return {"cmp-1": {"salesAmt": 0, "clkCnt": today_clk}}
                return super().stats(cid, ids, since, until)

            def bizmoney(self, cid):
                return biz
        return Api()

    def test_empty_hourly_falls_back_to_morning_profile(self):
        # 네이버 /stats 시간대 나눔이 비면(12월 모든 계정) 급증 · 클릭 0 경보가 조용히 꺼져 있었음 → 아침 리포트 값으로
        import watch
        prof = {"days": 14, "until": "2026-11-29", "hour": {str(h): {"salesAmt": 14000, "clkCnt": 14} for h in range(24)}}
        api = self.hourly_api({})
        api.stats = lambda cid, ids, since, until, fields=None, chunk=100: {"cmp-1": {"salesAmt": 40000 if since == "2026-11-30" else 24000, "clkCnt": 10}}
        self.assertEqual(watch.check_client(api, "1", self.now(15)), [])                       # 평소 값이 없고 하루 평균의 2배도 아니면 조용히
        self.assertEqual([x["type"] for x in watch.check_client(api, "1", self.now(15), prof)], ["spike"])
        old = dict(prof, until="2026-11-20")                                                     # 오래된 값은 쓰지 않음
        self.assertEqual(watch.check_client(api, "1", self.now(15), old), [])
        stopped = self.hourly_api({})
        self.assertEqual([x["type"] for x in watch.check_client(stopped, "1", self.now(22), prof)], ["stopped"])

    def test_profile_run_days_and_off_weekday(self):
        # 14일 중 5일만 광고가 나간 곳: 하루 평균은 5일로 (12-25, 예전엔 14 · 7로 나눠 급증 · 잔액이 거짓으로 울림)
        import watch
        prof = {"days": 14, "runDays": 5, "until": "2026-11-29", "hour": {str(h): {"salesAmt": 7000, "clkCnt": 14} for h in range(24)}}
        api = self.hourly_api({})
        api.stats = lambda cid, ids, since, until, fields=None, chunk=100: {"cmp-1": {"salesAmt": 25000 if since == "2026-11-30" else 12000, "clkCnt": 10}}
        self.assertEqual(watch.check_client(api, "1", self.now(15), prof), [])                                     # 평소 15시까지 21,000원
        self.assertEqual([x["type"] for x in watch.check_client(api, "1", self.now(15), {**prof, "runDays": 14})], ["spike"])
        full = {**prof, "runDays": 14, "hour": {str(h): {"salesAmt": 14000, "clkCnt": 14} for h in range(24)}}     # 하루 24,000원
        quiet = lambda biz: [x["type"] for x in watch.check_client(self.hourly_api({}, today_clk=5, biz=biz), "1", self.now(15), full)]
        self.assertEqual(quiet(14000), [])                       # 절반(12,000원) 넘게 남음, 예전엔 14일 합을 7로 나눠 울렸음
        self.assertEqual(quiet(11000), ["balance"])
        ny = self.now(15).replace(year=2027, month=1, day=1)
        hol = {**full, "until": "2026-12-31", "hour": {str(h): {"salesAmt": 14000, "clkCnt": 140} for h in range(24)}}
        api = self.hourly_api({})
        api.stats = lambda *a, **k: {"cmp-1": {"salesAmt": 0, "clkCnt": 0}}
        self.assertEqual(watch.check_client(api, "1", ny, {**hol, "offWeekdays": [5, 6]}), [])      # 주말에 쉬는 가게의 신정
        a = watch.check_client(api, "1", ny, hol)                                                    # 늘 켜는 가게: 알리되 공휴일이라고 말함
        self.assertEqual([x["type"] for x in a], ["stopped"]); self.assertIn("신정", a[0]["detail"])
        off = {**full, "offWeekdays": [0]}                        # 2026-11-30 은 월요일
        self.assertEqual(watch.check_client(self.hourly_api({}), "1", self.now(22), off), [])

    def test_hours_turned_off_are_not_usual(self):
        import watch
        # 아침 광고(0~11시)를 며칠 전에 끈 곳: 13시에 클릭 0 은 정상, 켜 둔 시간이 쌓인 밤의 0 은 여전히 알림
        prof = {"days": 14, "runDays": 14, "until": "2026-11-29", "hour": {str(h): {"salesAmt": 14000, "clkCnt": 28} for h in range(24)}}
        off = {**prof, "off": list(range(12))}
        kinds = lambda h, p, **k: [x["type"] for x in watch.check_client(self.hourly_api({}, **k), "1", self.now(h), p)]
        self.assertEqual(kinds(13, prof), ["stopped"])
        self.assertEqual(kinds(13, off), [])
        self.assertEqual(kinds(23, {**prof, "off": [0, 1]}), ["stopped"])
        self.assertEqual(kinds(13, prof, today_clk=5, biz=11000), ["balance"])      # 하루 24,000원의 절반이 안 됨
        self.assertEqual(kinds(13, off, today_clk=5, biz=11000), [])                # 끈 뒤로는 하루 12,000원
        api = self.hourly_api({})
        api.stats = lambda *a, **k: {"cmp-1": {"salesAmt": 25000, "clkCnt": 10}}
        self.assertEqual(watch.check_client(api, "1", self.now(15), off), watch.check_client(api, "1", self.now(15), prof))      # 급증 기준은 그대로

    def test_stopped_alert_says_yesterday_started_late(self):
        import watch, insights
        idx = {"camphour": {"2026-11-28": {"c": {"9": {"impCnt": 5}}}, "2026-11-29": {"c": {"9": {"impCnt": 0}, "14": {"impCnt": 7}}, "d": {"18": {"impCnt": 3}}}}}
        self.assertEqual(insights.last_start(idx, "2026-11-29"), 14)
        self.assertIsNone(insights.last_start(idx, "2026-11-27"))
        prof = {"days": 14, "runDays": 14, "until": "2026-11-29", "hour": {str(h): {"salesAmt": 14000, "clkCnt": 28} for h in range(24)}}
        text = lambda h, **k: [x["detail"] for x in watch.check_client(self.hourly_api({}), "1", self.now(h), {**prof, **k}) if x["type"] == "stopped"]
        self.assertIn("어제도 14시에야", text(14, lastStart=14)[0])          # 알림은 그대로, 단서만 붙임
        for h, k in [(18, {"lastStart": 14}), (14, {"lastStart": 0}), (14, {}), (14, {"lastStart": 14, "until": "2026-11-28"})]:
            self.assertEqual(len(text(h, **k)), 1)
            self.assertNotIn("어제도", text(h, **k)[0])

    def test_profiles_file_roundtrip(self):
        import watch, run, tempfile
        d = tempfile.mkdtemp()
        path = os.path.join(d, "hourly-profile-0.json")
        with mock.patch.dict(os.environ, {"HOURLY_PROFILE_FILE": path, "DASHBOARD_TOKEN": "열쇠"}):
            run.save_hourly("1", {"days": 14, "until": "2026-11-29", "hour": {"9": {"salesAmt": 1, "clkCnt": 1}}})
            run.save_hourly("2", {"days": 14, "until": "2026-11-29", "hour": {}})
            run.save_hourly("3", None)
            got = watch.load_profiles(os.path.join(d, "hourly-profile-*.json"))
            self.assertEqual(sorted(got), ["1", "2"])
            self.assertNotIn(b"salesAmt", Path(path).read_bytes())            # 캐시로 넘어가는 파일은 잠겨 있음
        with mock.patch.dict(os.environ, {"DASHBOARD_TOKEN": "바뀐 열쇠"}):
            self.assertEqual(watch.load_profiles(os.path.join(d, "hourly-profile-*.json")), {})     # 못 열면 처음 도는 날처럼

    def test_spending_without_usual_hours(self):
        """평소 시간대 값이 없어도: 2주 쉬던 계정이 돈을 쓰면 알리고, 나가던 계정은 하루 평균의 2배부터 급증."""
        import watch

        def kinds(today, by_day, prof=None):
            api, calls = self.hourly_api({}), []
            def stats(cid, ids, since, until, fields=None, chunk=100):
                calls.append(since)
                if since == "2026-11-30":
                    return {"cmp-1": {"salesAmt": today, "clkCnt": 5}}
                return {"cmp-1": {"salesAmt": sum(v for d, v in by_day.items() if since <= d <= until), "clkCnt": 1}}
            api.stats = stats
            a = watch.check_client(api, "1", self.now(15), prof)
            return [(x["type"], x["level"]) for x in a], len(calls)

        self.assertEqual(kinds(30000, {})[0], [("restart", "주의")])                               # 고객에게는 안 감
        self.assertEqual(kinds(30000, {"2026-11-10": 90000})[0], [("restart", "주의")])            # 2주보다 옛날은 셈하지 않음
        self.assertEqual(kinds(19000, {}), ([], 1))                                                # 적은 돈이면 더 묻지도 않음
        usual = {"2026-11-29": 20000, "2026-11-27": 30000}
        self.assertEqual(kinds(50000, usual)[0], [("spike", "높음")])                              # 쉰 날은 평균에서 뺌
        self.assertEqual(kinds(49000, usual)[0], [])
        self.assertEqual(kinds(90000, {"2026-11-29": 20000})[0], [])                               # 하루치만으로 판단 안 함
        self.assertEqual(kinds(90000, {"2026-11-18": 20000})[0], [])
        prof = {"days": 14, "until": "2026-11-29", "hour": {str(h): {"salesAmt": 70000, "clkCnt": 14} for h in range(24)}}
        self.assertEqual(kinds(50000, {}, prof), ([], 1))                                          # 평소 값이 있으면 예전 그대로

    def test_single_client_rerun_keeps_the_others(self):
        """한 고객만 다시 분석해도 같은 묶음의 다른 고객 값이 남음. 일주일 지난 값은 버리고, 두 파일에 있으면 새것을 씀."""
        import watch, run, tempfile
        d = tempfile.mkdtemp()
        path = lambda n: os.path.join(d, f"hourly-profile-{n}.json")
        v = lambda day: {"days": 14, "until": day, "hour": {"9": {"salesAmt": 1, "clkCnt": 1}}}
        with open(path(0), "w") as f:
            json.dump({"1": v("2026-11-28"), "2": v("2026-11-29"), "9": v("2026-11-01")}, f)
        with open(path(1), "w") as f:
            json.dump({"2": v("2026-11-20")}, f)
        with mock.patch.dict(os.environ, {"HOURLY_PROFILE_FILE": path(0), "DASHBOARD_TOKEN": "열쇠"}):      # 잠그기 전에 저장된 옛 파일도 이어받음
            run.save_hourly("1", v("2026-11-29"))
            got = watch.load_profiles(os.path.join(d, "hourly-profile-*.json"))
        self.assertEqual({k: x["until"] for k, x in got.items()}, {"1": "2026-11-29", "2": "2026-11-29"})

    def test_workflow_restores_profiles_before_the_run(self):
        """실행 전에 앞의 값을 이어받는 단계가 작업 파일에 있어야 위의 합치기가 뜻이 있음."""
        import run
        yml = os.path.join(os.path.dirname(os.path.abspath(run.__file__)), "..", ".github", "workflows", "naver-ads-report.yml")
        if not os.path.exists(yml):
            self.skipTest("naverads 폴더만 떼어 돌릴 때는 작업 파일이 없음")
        with open(yml, encoding="utf-8") as f:
            text = f.read()
        self.assertLess(text.index("평소 시간대 값 이어받기"), text.index(" python naverads/run.py\n"))

    def test_private_inputs_are_not_printed_by_workflows(self):
        """손으로 실행할 때 적는 고객 번호 · 광고 문구를 env 나 명령에 그대로 쓰면 공개 기록에 찍힘."""
        folder = Path(__file__).resolve().parent.parent / ".github" / "workflows"
        if not folder.exists():
            self.skipTest("naverads 폴더만 떼어 돌릴 때는 작업 파일이 없음")
        for name, keys in (("naver-ads-report", "only"), ("google-ads", "account"), ("meta-ad-create", "adset|page|link|headline|message|image_url")):
            text = (folder / f"{name}.yml").read_text(encoding="utf-8")
            self.assertNotRegex(text, rf"(?m)^\s*[A-Z_]+: \$\{{\{{[^}}]*inputs\.({keys})\b", name)

    def test_unreadable_hours_do_not_raise_stopped(self):
        # 시간대를 못 읽으면 하루 전체 클릭이 0시로 모여 새벽 1시마다 '클릭 0' 알림이 같은 곳에 매일 가던 것
        import watch
        for keys in (["합계"], [""], ["0", "합계"]):
            hourly = {k: {"salesAmt": 70000, "clkCnt": 500} for k in keys}
            for h in (1, 3, 15):
                a = watch.check_client(self.hourly_api(hourly), "1", self.now(h))
                self.assertNotIn("stopped", [x["type"] for x in a], (keys, h))
                self.assertNotIn("spike", [x["type"] for x in a], (keys, h))
        a = watch.check_client(self.hourly_api({"합계": {"salesAmt": 70000, "clkCnt": 500}}, biz=1000), "1", self.now(15))
        self.assertEqual([x["type"] for x in a], ["balance"])             # 잔액 점검은 시간대와 상관없이 그대로

    def test_one_am_is_too_early_for_stopped(self):
        # 0시에 평소 클릭이 많아도 1시엔 성과가 아직 안 쌓였을 수 있음 → 비교하지 않음, 2시부터 0시 몫과 비교
        import watch
        hourly = {f"{h:02d}": {"salesAmt": 70000, "clkCnt": 210} for h in range(24)}   # 시간당 평균 30클릭
        self.assertEqual(watch.check_client(self.hourly_api(hourly), "1", self.now(1)), [])
        a = watch.check_client(self.hourly_api(hourly), "1", self.now(2))
        self.assertEqual([x["type"] for x in a], ["stopped"])
        self.assertIn("평소 1시까지 클릭이 30번", a[0]["detail"])

    def test_night_off_schedule_is_not_stopped(self):
        # 밤(22시 ~ 다음 날 9시)에 광고를 꺼 두는 곳: 새벽엔 평소 클릭도 0이라 알림 없음, 낮에 0이면 알림
        import watch
        hourly = {str(h): {"salesAmt": 70000, "clkCnt": 210 if 9 <= h < 22 else 0} for h in range(24)}
        for h in (1, 3, 7, 9):
            self.assertEqual(watch.check_client(self.hourly_api(hourly), "1", self.now(h)), [], h)
        a = watch.check_client(self.hourly_api(hourly), "1", self.now(11))
        self.assertEqual([x["type"] for x in a], ["stopped"])

    def test_hour_of(self):
        import watch
        self.assertEqual([watch.hour_of(k) for k in ("00", "7", " 13 ", "23시", "24", "합계", "", "-1", "1.5")],
                         [0, 7, 13, 23, None, None, None, None, None])

    def test_dedupe_same_day(self):
        import tempfile
        from unittest import mock
        import watch
        sent = []

        class D:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, c, *_a, **_k):
                return {"clients": {"111": {"enabled": True, "email": "a@b.c", "token": "t", "name": "샵"}}}

        class M:
            def __init__(self, *a): pass
            def send(self, msg, to): sent.append((msg["Subject"], to))
            def close(self): pass
        api = self.api(40000, 10)
        with tempfile.TemporaryDirectory() as tmp:
            env = {"NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1", "DASHBOARD_URL": "u",
                   "DASHBOARD_TOKEN": "t", "SMTP_USER": "u", "SMTP_PASS": "p", "REPORT_TO": "me@x.com",
                   "WATCH_STATE": f"{tmp}/s.json"}
            class Now(dt.datetime):
                @classmethod
                def now(cls, tz=None): return dt.datetime(2026, 11, 30, 15, 10, tzinfo=tz)
            with mock.patch.dict("os.environ", env), mock.patch.object(watch, "NaverAds", lambda *a, **k: api), \
                    mock.patch.object(watch, "Dashboard", D), mock.patch.object(watch, "Mailer", M), \
                    mock.patch.object(watch.dt, "datetime", Now), mock.patch("builtins.print"):
                watch.main()
                watch.main()                                                  # 한 시간 뒤 다시 돌아도
        self.assertEqual(len(sent), 2)                                        # 대표 1통 + 고객 1통, 두 번째는 안 보냄
        self.assertIn("긴급 알림", sent[0][0])
        self.assertEqual(sent[1][1], ["a@b.c"])


class StabilityTest(unittest.TestCase):
    """메일 서버 거절 · 실행 멈춤을 조용히 넘기지 않기 (2026-12-08 ~ 09 긴급 알림 · 결과 메일이 사라진 일)."""

    def test_temporary_mail_errors(self):
        import smtplib
        from mailer import temporary
        self.assertTrue(temporary(smtplib.SMTPDataError(451, b"try later")))
        self.assertTrue(temporary(smtplib.SMTPServerDisconnected("x")))
        self.assertTrue(temporary(TimeoutError()))
        self.assertFalse(temporary(smtplib.SMTPDataError(550, b"daily limit")))
        self.assertFalse(temporary(smtplib.SMTPAuthenticationError(535, b"bad")))
        self.assertFalse(temporary(smtplib.SMTPRecipientsRefused({})))

    def test_mailer_retries_once_on_temporary_error(self):
        import smtplib
        from mailer import Mailer, message
        calls = []

        class S:
            def __init__(self, fail):
                self.fail = fail
            def send_message(self, *a, **k):
                calls.append(1)
                if self.fail:
                    raise self.fail
            def quit(self): pass

        m = Mailer("u", "p")
        servers = iter([S(smtplib.SMTPDataError(421, b"later")), S(None)])
        with mock.patch.object(Mailer, "_connect", lambda self: setattr(self, "smtp", next(servers))):
            m.send(message("a@b.c", "s", "<p>x</p>", "x"), ["a@b.c"], retry_wait=0)
        self.assertEqual(len(calls), 2)
        m2 = Mailer("u", "p")
        with mock.patch.object(Mailer, "_connect", lambda self: setattr(self, "smtp", S(smtplib.SMTPDataError(550, b"no")))):
            with self.assertRaises(smtplib.SMTPDataError):
                m2.send(message("a@b.c", "s", "<p>x</p>", "x"), ["a@b.c"], retry_wait=0)

    def test_watch_resends_alert_after_mail_failure(self):
        import smtplib
        import tempfile
        import watch
        sent, fail = [], [True]

        class D:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, c, *_a, **_k):
                return {"clients": {"111": {"managed": True, "enabled": False, "token": "t", "name": "샵"}}}

        class M:
            def __init__(self, *a): pass
            def send(self, msg, to):
                if fail[0]:
                    raise smtplib.SMTPDataError(550, b"limit")
                sent.append(msg["Subject"])
            def close(self): pass
        api = WatchTest().api(40000, 10)
        with tempfile.TemporaryDirectory() as tmp:
            env = {"NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1", "DASHBOARD_URL": "u",
                   "DASHBOARD_TOKEN": "t", "SMTP_USER": "u", "SMTP_PASS": "p", "REPORT_TO": "me@x.com",
                   "WATCH_STATE": f"{tmp}/s.json", "GITHUB_STEP_SUMMARY": f"{tmp}/sum.md"}

            class Now(dt.datetime):
                @classmethod
                def now(cls, tz=None): return dt.datetime(2026, 11, 30, 15, 10, tzinfo=tz)
            with mock.patch.dict("os.environ", env), mock.patch.object(watch, "NaverAds", lambda *a, **k: api), \
                    mock.patch.object(watch, "Dashboard", D), mock.patch.object(watch, "Mailer", M), \
                    mock.patch.object(watch.dt, "datetime", Now), mock.patch("builtins.print"):
                with self.assertRaises(SystemExit) as cm:          # 메일 실패 → 실행을 실패로 (조용히 성공 아님)
                    watch.main()
                self.assertIn("문제", str(cm.exception.code))
                import vault
                self.assertEqual(vault.read(f"{tmp}/s.json", "watch"), ({"2026-11-30": []}, "ok"))   # 못 보낸 알림은 '보냄'으로 적지 않음
                self.assertIn("못 보냄", Path(f"{tmp}/sum.md").read_text())
                fail[0] = False
                watch.main()                                       # 다음 시간: 다시 보냄
                watch.main()                                       # 그다음: 이미 보냄
        self.assertEqual(len(sent), 1)
        self.assertIn("긴급 알림", sent[0])

    def test_watch_fails_when_most_clients_cannot_be_checked(self):
        import tempfile
        import watch

        class D:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, c, *_a, **_k):
                return {"clients": {"111": {"managed": True, "token": "t", "name": "샵"}}}

        class Broken(FakeAPI):
            def campaigns(self, cid):
                raise RuntimeError("down")
        with tempfile.TemporaryDirectory() as tmp:
            env = {"NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1", "DASHBOARD_URL": "u",
                   "DASHBOARD_TOKEN": "t", "SMTP_USER": "u", "SMTP_PASS": "p", "WATCH_STATE": f"{tmp}/s.json"}
            with mock.patch.dict("os.environ", env), mock.patch.object(watch, "NaverAds", lambda *a, **k: Broken()), \
                    mock.patch.object(watch, "Dashboard", D), mock.patch("builtins.print"):
                with self.assertRaises(SystemExit) as cm:
                    watch.main()
        self.assertIn("1곳 중 1곳", str(cm.exception.code))

    def test_summarize_fails_when_result_mail_fails(self):
        import smtplib
        import tempfile
        import run

        class M:
            def __init__(self, *a): pass
            def send(self, *a): raise smtplib.SMTPDataError(550, b"limit")
            def close(self): pass
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ads-summary-0.txt").write_text("묶음 1/1, 3곳")
            env = {"MODE": "send", "REPORT_TO": "me@x.com", "SMTP_USER": "u", "SMTP_PASS": "p", "SHARDS": "1"}
            with mock.patch.dict(os.environ, env), mock.patch.object(run, "Mailer", M), mock.patch("builtins.print"):
                with self.assertRaises(SystemExit):
                    run.summarize(d)

    def run_(self, i, created, status="completed", conclusion="success"):
        return {"id": i, "created_at": created, "status": status, "conclusion": conclusion}

    def test_health_report_checks(self):
        import health
        now = dt.datetime(2026, 12, 12, 10, 40, tzinfo=health.KST)
        ok_jobs = [{"name": "plan", "conclusion": "success"}, {"name": "report (0)", "conclusion": "success"},
                   {"name": "report (1)", "conclusion": "success"}, {"name": "finish", "conclusion": "success"}]
        jobs = {1: ok_jobs}
        today = [self.run_(1, "2026-12-11T23:00:12Z")]
        self.assertEqual(health.report_problems(now, today, jobs.get), {})
        # 어제 것만 있음 → 오늘 안 돎
        self.assertIn("report_missing", health.report_problems(now, [self.run_(0, "2026-12-10T23:00:00Z")], lambda i: ok_jobs))
        # 점검(check)만 돌고 리포트 작업은 건너뜀 → 안 돈 것
        chk = [{"name": "check", "conclusion": "success"}, {"name": "report", "conclusion": "skipped"}]
        self.assertIn("report_missing", health.report_problems(now, today, lambda i: chk))
        # 아직 도는 중이면 기다림
        self.assertEqual(health.report_problems(now, [self.run_(1, "2026-12-11T23:00:12Z", "in_progress", None)],
                                                lambda i: []), {})
        # 묶음 하나 실패 · 결과 메일 실패
        bad = [{"name": "report (0)", "conclusion": "failure"}, {"name": "report (1)", "conclusion": "success"},
               {"name": "finish", "conclusion": "failure"}]
        p = health.report_problems(now, today, lambda i: bad)
        self.assertIn("2개 중 1개", p["report_failed"])
        self.assertIn("finish_failed", p)
        # 9시 예비 실행이 실패한 묶음을 다시 해 성공 → 최신 실행 기준으로 문제 없음
        jobs = {1: bad[:2], 2: ok_jobs}
        later = [self.run_(1, "2026-12-11T23:00:12Z", conclusion="failure"), self.run_(2, "2026-12-12T00:30:00Z")]
        self.assertNotIn("report_failed", health.report_problems(now, later, jobs.get))
        # 8시 실행이 끝나기 전(9시)엔 판단하지 않음
        self.assertEqual(health.report_problems(dt.datetime(2026, 12, 12, 9, 0, tzinfo=health.KST), [], jobs.get), {})

    def test_health_media_checks(self):
        """구글 · 메타 아침 분석이 안 돌거나 실패해도 아무에게도 안 알리던 것 (12-31)."""
        import health
        now = dt.datetime(2026, 12, 12, 10, 40, tzinfo=health.KST)
        f = lambda rs, t=now: health.media_problems(t, "구글", "google", rs)
        ok, bad = self.run_(1, "2026-12-11T22:40:20Z"), self.run_(1, "2026-12-11T22:40:20Z", conclusion="failure")
        self.assertEqual(f([ok]), {})
        self.assertEqual(list(f([self.run_(0, "2026-12-11T02:58:00Z")])), ["google_missing"])      # 어제 것만
        self.assertEqual(list(f([bad])), ["google_failed"])
        self.assertEqual(f([bad, self.run_(2, "2026-12-12T01:00:00Z")]), {})                       # 예비 실행이 성공
        self.assertEqual(f([bad, self.run_(2, "2026-12-12T01:30:00Z", "in_progress", None)]), {})   # 다시 하는 중이면 기다림
        self.assertEqual(f([], dt.datetime(2026, 12, 12, 9, 0, tzinfo=health.KST)), {})

    def test_health_watch_checks(self):
        import health
        now = dt.datetime(2026, 12, 12, 18, 40, tzinfo=health.KST)
        hourly = [self.run_(i, f"2026-12-12T0{i}:10:10Z") for i in range(0, 10)]     # 09:10 ~ 18:10 KST
        self.assertEqual(health.watch_problems(now, hourly), {})
        p = health.watch_problems(now, hourly[:5])                                   # 마지막이 13:10 KST
        self.assertIn("5시간째", p["watch_gap"])
        self.assertIn("24시간 넘게", health.watch_problems(now, [])["watch_gap"])
        hourly[3]["conclusion"] = "failure"
        self.assertIn("1번 실패", health.watch_problems(now, hourly)["watch_failed"])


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

    def test_no_sales_actions_are_not_counted(self):
        # 매출 0 → 0 인 감액은 광고비만 줄어 '이익'이 늘어 보임, 성공으로 세지 않음 (기준이 세게 깎는 쪽으로 밀리지 않게)
        blind = [{"action": "bid_down", "before": {"profitPerDay": -1000, "salesPerDay": 0},
                  "after": {"profitPerDay": -400, "salesPerDay": 0}}] * 9
        self.assertIsNone(tune(None, blind, blind))
        sold = [{"action": "bid_down", "before": {"profitPerDay": -1000, "salesPerDay": 3000},
                 "after": {"profitPerDay": 0, "salesPerDay": 3000}}] * 5
        self.assertEqual(tune(None, sold, blind)["downRatio"], 0.75)

    def test_quality_uses_new_naver_scores_not_dead_grade(self):
        """12-24 실제 계정: 옛 등급은 543개 모두 4, 새 점수(1~10)만 뜻이 있음"""
        from optimize import quality_grade
        self.assertEqual(quality_grade({"nccQi": {"qiGrade": 4}, "adRelevanceScore": 2, "expectedClickScore": 9}), 2)
        self.assertEqual(quality_grade({"adRelevanceScore": 8}), 8)
        for bad in ({"nccQi": {"qiGrade": 1}}, {}, {"adRelevanceScore": None, "expectedClickScore": 0}, {"adRelevanceScore": "3"}):
            self.assertIsNone(quality_grade(bad))

    def test_auto_tune_stays_off_whatever_mail_switch(self):
        """이득이 확인되지 않은 기준 다듬기는 메일 스위치와 상관없이 적용하지 않음. 조치 목록은 주간 보고용으로 그대로 돌려줌."""
        import run
        put = []

        class D:
            def actions(self, since):
                return [{"customerId": "1", "action": "bid_down", "doneAt": f"2026-10-0{n}",
                         "before": {"profitPerDay": -9, "salesPerDay": 1, "costPerDay": 9}, "after": {"profitPerDay": 5, "salesPerDay": 9, "costPerDay": 3}}
                        for n in range(1, 8)]

            def put_tuning(self, cid, t):
                put.append(cid)
        for enabled in (True, False):
            got = run.auto_tune(D(), {"1": {"enabled": enabled, "managed": True}}, dt.date(2026, 12, 24))
            self.assertEqual(len(got), 7)
        self.assertEqual(put, [])
        from unittest import mock
        with mock.patch.object(run, "AUTO_TUNE", True):      # 다시 켜면 메일을 끈 업체도 대상
            run.auto_tune(D(), {"1": {"enabled": False, "managed": True}}, dt.date(2026, 12, 24))
        self.assertEqual(put, ["1"])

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

    def test_place_and_blog_pages_cannot_have_tracking_code(self):
        """플레이스 · 블로그로 가는 광고에 '추적 코드를 설치하세요 · 전화 버튼이 없어요'라고 하지 않음 (12-23: 추적 없음 10곳 중 8곳)."""
        from setup_plan import setup_plan

        class Resp(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): pass
        opener = lambda req, timeout: Resp(b"<html>" + b"x" * 3000)
        place, blog, own = "https://map.naver.com/p/entry/place/1", "https://blog.naver.com/a", "http://shop.kr/"
        r = assess([place, blog], None, False, opener)
        self.assertEqual(r["status"], "platform")
        self.assertIn("플레이스 · 블로그", r["summary"])
        self.assertTrue(all(p["ok"] and not p["notes"] for p in r["pages"]))
        self.assertEqual(r["landing"]["checked"], 0)
        rows = setup_plan({"mode": "efficiency", "tracking": r, "client": {"name": "가게"}, "insights": []})["items"]
        self.assertFalse(any(x["area"] == "광고 페이지" for x in rows))
        t = next(x for x in rows if x["area"] == "전환 추적")
        self.assertIn("붙일 수 없습니다", t["action"])
        self.assertNotIn("프리미엄 로그분석", t["action"])
        self.assertEqual(assess([place, own], None, False, opener)["status"], "missing")     # 내 홈페이지도 있으면 거기엔 설치
        self.assertEqual(assess([place], None, True, opener)["status"], "ok")
        self.assertEqual(assess(["https://map.naver.com.evil.kr/"], None, False, opener)["status"], "missing")

    def test_landing_contact_and_keyword_check(self):
        """광고 페이지에 연락 수단(전화 · 폼 · 카톡)이 있는지, 광고 키워드 내용이 보이는지."""
        from tracking import keyword_match, page_text
        from setup_plan import setup_plan
        pad = "<p>" + "가" * 2100 + "</p>"

        class Resp(io.BytesIO):
            status = 200
            def __enter__(self): return self
            def __exit__(self, *a): pass
        pages = {"https://a.kr/": f'<h1>강남 피부과 상담</h1><a href="tel:0212345678">전화</a>{pad}'.encode(),
                 "https://b.kr/": f'<h1>회사 소개</h1><form><input></form>{pad}'.encode(),
                 "https://c.kr/": f'<h1>회사 소개</h1>{pad}'.encode(),
                 "https://d.kr/": b'<div id="app"></div>'}                    # 스크립트로 그리는 페이지, 판단 안 함
        opener = lambda req, timeout: Resp(pages[req.full_url])
        kw = {u: ["강남피부과추천"] for u in pages}
        r = assess(list(pages), kw, False, opener)
        by = {p["url"]: p for p in r["pages"]}
        self.assertEqual((by["https://a.kr/"]["contact"], by["https://a.kr/"]["keywordMatch"]), (["tel"], True))
        self.assertEqual((by["https://b.kr/"]["contact"], by["https://b.kr/"]["keywordMatch"]), (["form"], False))
        self.assertEqual(by["https://c.kr/"]["contact"], [])
        self.assertNotIn("contact", by["https://d.kr/"])
        self.assertEqual(r["landing"], {"checked": 4, "noContact": 1, "noTel": 1, "offTopic": 2})
        self.assertTrue(keyword_match(page_text("<b>강남</b> 피부과"), "강남피부과추천"))
        rows = setup_plan({"tracking": r, "client": {"name": "가게"}, "insights": []})["items"]
        lp = next(x for x in rows if x["area"] == "광고 페이지")
        self.assertEqual((lp["status"], lp["impact"]), ("todo", 5))
        self.assertIn("연락 버튼이 없는 페이지 1곳", lp["title"])

    def test_landing_order_puts_costly_pages_first(self):
        from collect import landing_order
        items = [Item(id="1", name="싼말", level="keyword", adgroup_id="g1", cost=100),
                 Item(id="2", name="비싼말", level="keyword", adgroup_id="g2", cost=9000)]
        order, kws = landing_order(["https://x/1", "https://x/2"], [("https://x/1", "g1"), ("https://x/2", "g2")], items)
        self.assertEqual(order, ["https://x/2", "https://x/1"])
        self.assertEqual(kws["https://x/2"], ["비싼말"])

    def test_baseline(self):
        from collect import add_baseline
        api = FakeAPI()
        rep = build_report(api, {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        add_baseline(api, rep, "2026-11-01", Settings())
        self.assertEqual(rep["baseline"]["since"], "2026-10-02")
        self.assertEqual(rep["baseline"]["until"], "2026-10-31")
        self.assertEqual(rep["baseline"]["perDay"]["cost"], round(421500 / 30))
        self.assertEqual(rep["recentPerDay"]["cost"], round(421500 / 28))
        fresh = build_report(api, {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        add_baseline(api, fresh, "2026-11-25", Settings())                      # 시작 14일 전이면 비교 안 함
        self.assertNotIn("baseline", fresh)
        add_baseline(api, fresh, "엉망", Settings())


class ConsultTest(unittest.TestCase):
    """업체가 보낸 엑셀·CSV 보고서로 컨설팅 보고서 만들기."""

    def _csv(self, tmp, name, rows, enc="cp949"):
        import csv as _csv
        path = Path(tmp) / name
        with open(path, "w", encoding=enc, newline="") as f:
            _csv.writer(f).writerows(rows)
        return str(path)

    def _report_rows(self):
        rows = [["키워드 보고서(2026.11.01.~2026.11.14.)"], [],
                ["캠페인", "광고그룹", "키워드", "일별", "PC/모바일 매체", "노출수", "클릭수", "클릭률(%)",
                 "총비용(VAT포함,원)", "전환수", "전환율(%)", "전환매출액(원)", "평균노출순위"]]
        for d in range(14):
            day = f"2026.11.{d + 1:02d}."
            rows.append(["파워링크", "침대", "원목침대", day, "모바일", 500, 20, 4, 22000, 1, 5, 60000, 2.0])
            rows.append(["파워링크", "침대", "침대 공짜", day, "PC", 300, 15, 5, 16500, 0, 0, 0, 3.0])
            rows.append(["브랜드", "브랜드", "우리가구", day, "모바일", 100, 10, 10, 1100, 1, 10, 70000, 1.0])
        rows.append(["합계", "", "", "", "", 0, 999, 0, 99999999, 0, 0, 0, 0])
        return rows

    def test_reads_naver_csv_and_judges(self):
        import tempfile
        from consult import consult, to_markdown
        with tempfile.TemporaryDirectory() as tmp:
            rep = self._csv(tmp, "r.csv", self._report_rows())
            terms = self._csv(tmp, "t.csv", [["검색어", "캠페인", "광고그룹", "클릭수", "총비용(VAT포함,원)"],
                                             ["침대 중고", "파워링크", "침대", 7, 7700],
                                             ["원목침대 퀸", "파워링크", "침대", 9, 9900]])
            res = consult(rep, 25, name="테스트", terms_path=terms)
        self.assertEqual(res["period"]["days"], 14)
        self.assertFalse(res["settings"]["vatAdded"])                       # 'VAT포함' 열이면 부가세를 또 붙이지 않음
        self.assertEqual(res["totals"]["cost"], 14 * (22000 + 16500 + 1100))  # 합계 줄은 빠짐
        by = {i["name"]: i for i in res["items"]}
        self.assertIn(by["침대 공짜"]["verdict"], ("중단 검토", "감액"))
        self.assertEqual(by["우리가구"]["verdict"], "증액")
        self.assertEqual([n["term"] for n in res["negatives"]], ["침대 중고"])   # 잘 되는 긴 검색어는 제외하지 않음
        md = to_markdown(res)
        self.assertIn("테스트 님", md)
        self.assertIn("손익분기 ROAS", md)

    def test_no_conversion_is_efficiency_mode(self):
        import tempfile
        from consult import consult, to_markdown
        rows = [r[:9] for r in self._report_rows()]       # 전환 열 없음
        with tempfile.TemporaryDirectory() as tmp:
            res = consult(self._csv(tmp, "r.csv", rows, enc="utf-8-sig"), 30)
        self.assertEqual(res["mode"], "efficiency")
        self.assertIn("전환 추적", to_markdown(res))

    def test_store_sales_sets_refund(self):
        import tempfile
        from consult import consult
        with tempfile.TemporaryDirectory() as tmp:
            sales = self._csv(tmp, "s.csv", [["주문번호", "주문상태", "최종 상품별 총 주문금액"],
                                             ["1", "구매확정", 90000], ["2", "취소완료", 10000]])
            res = consult(self._csv(tmp, "r.csv", self._report_rows()), 25, sales_path=sales)
        self.assertEqual(res["settings"]["refund"], 10.0)
        self.assertEqual(res["storeSales"]["total"], 100000)

    def test_brand_trend_html_and_messy_numbers(self):
        import tempfile
        from consult import consult, md_to_html, num, to_markdown
        self.assertEqual(num("₩3,000"), 3000)
        self.assertEqual(num("1,234원"), 1234)
        self.assertEqual(num("-"), 0)
        rows = self._report_rows()
        rows = rows[:3] + [[*r[:8], f"{r[8]:,}원", *r[9:]] if len(r) > 8 else r for r in rows[3:]]   # '22,000원' 표기
        with tempfile.TemporaryDirectory() as tmp:
            res = consult(self._csv(tmp, "r.csv", rows), 25, name="우리가구")
        self.assertEqual(res["totals"]["cost"], 14 * (22000 + 16500 + 1100))
        self.assertEqual(res["brand"]["keywords"], 1)                 # 캠페인 이름 '브랜드' + 업체명 키워드
        self.assertLess(res["brand"]["restRoas"], res["totals"]["realRoas"])
        self.assertIsNotNone(res["trend"])
        page = md_to_html(to_markdown(res), "진단 <테스트>")
        self.assertIn("<table>", page)
        self.assertIn("진단 &lt;테스트&gt;", page)
        self.assertNotIn("**", page)

    def test_multiple_reports_are_merged(self):
        import tempfile
        from consult import consult
        rows = self._report_rows()
        head, body = rows[:3], rows[3:-1]
        with tempfile.TemporaryDirectory() as tmp:
            a = self._csv(tmp, "a.csv", head + body[:21])
            b = self._csv(tmp, "b.csv", head + body[21:])
            whole = consult(self._csv(tmp, "w.csv", rows), 25)
            split = consult([a, b], 25)
        self.assertEqual(split["totals"], whole["totals"])
        self.assertEqual(split["period"], whole["period"])

    def test_rank_premium_first_actions_and_total_row(self):
        import tempfile
        from consult import consult, is_total_row, to_markdown
        self.assertTrue(is_total_row(["합계", "", ""]))
        self.assertTrue(is_total_row(["총계: 30일"]))
        self.assertFalse(is_total_row(["파워링크", "계산기", "합계 계산기"]))
        rows = self._report_rows()[:-1]
        for d in range(14):     # 평균 1위, 클릭 단가 비싸고 손해
            rows.append(["파워링크", "침대", "킹사이즈침대", f"2026.11.{d + 1:02d}.", "모바일", 400, 10, 2, 30000, 1, 10, 50000, 1.0])
        with tempfile.TemporaryDirectory() as tmp:
            res = consult(self._csv(tmp, "r.csv", rows), 25, name="우리가구")
        self.assertIn("킹사이즈침대", [r["name"] for r in res["rankPremium"]])
        self.assertNotIn("우리가구", [r["name"] for r in res["rankPremium"]])   # 브랜드는 1위가 정상
        self.assertTrue(1 <= len(res["firstActions"]) <= 3)
        md = to_markdown(res)
        self.assertIn("가장 먼저 할 일", md)
        self.assertIn("1위를 지키느라", md)

    def test_shopping_report_uses_product_column(self):
        import tempfile
        from consult import consult
        rows = [["캠페인", "광고그룹", "소재", "노출수", "클릭수", "총비용(VAT포함,원)", "전환수", "전환매출액(원)"],
                ["쇼핑", "침대", "원목 퀸 침대 A", 3000, 80, 40000, 2, 300000],
                ["쇼핑", "침대", "원목 퀸 침대 B", 2000, 60, 30000, 0, 0]]
        with tempfile.TemporaryDirectory() as tmp:
            res = consult(self._csv(tmp, "s.csv", rows), 25)
        self.assertEqual(sorted(i["name"] for i in res["items"]), ["원목 퀸 침대 A", "원목 퀸 침대 B"])

    def test_coupang_report_removes_fake_sales(self):
        import tempfile
        from consult import consult, to_markdown
        rows = [["날짜", "캠페인명", "광고집행 상품명", "광고 노출 지면", "키워드", "노출수", "클릭수", "광고비",
                 "총 주문수(14일)", "직접 주문수(14일)", "총 전환매출액(14일)", "직접 전환매출액(14일)", "직접 전환매출액(1일)"]]
        for d in range(14):
            day = f"202611{d + 1:02d}"
            # 화면 ROAS 는 높지만(다른 상품 구매) 그 상품은 거의 안 팔림
            rows.append([day, "캠1", "매트리스", "비검색 영역", "-", 4000, 50, 10000, 2, 0, 100000, 0, 0])
            rows.append([day, "캠1", "침대", "검색 영역", "원목침대", 2000, 30, 9000, 2, 2, 120000, 120000, 100000])
        with tempfile.TemporaryDirectory() as tmp:
            res = consult(self._csv(tmp, "c.csv", rows), 20)
        self.assertEqual(res["platform"], "coupang")
        self.assertTrue(res["settings"]["vatAdded"])                     # 쿠팡 광고비는 부가세 별도
        self.assertEqual(res["shownSales"], 14 * 220000)
        self.assertEqual(res["totals"]["sales"], 14 * 120000)            # 인정 매출 = 직접·14일
        self.assertAlmostEqual(res["fakeShare"], 1 - 120 / 220, places=3)
        names = [h["name"] for h in res["hiddenLoss"]]
        self.assertIn("매트리스 · 비검색 영역", names)
        md = to_markdown(res)
        self.assertIn("쿠팡 광고 무료 진단", md)
        self.assertIn("허수", md)
        self.assertNotIn("네이버", md)

    def test_naver_media_hour_and_low_ctr(self):
        import tempfile
        from consult import consult, to_markdown
        rows = [["캠페인", "광고그룹", "키워드", "일별", "매체이름", "시간대", "노출수", "클릭수", "총비용(VAT포함,원)",
                 "전환수", "전환매출액(원)", "평균노출순위"]]
        for d in range(14):
            day = f"2026.11.{d + 1:02d}."
            rows.append(["파워링크", "침대", "원목침대", day, "네이버 통합검색", "10시~11시", 800, 30, 30000, 2, 200000, 2.0])
            rows.append(["파워링크", "침대", "원목침대", day, "콘텐츠 매체 - 블로그", "21시~22시", 900, 12, 9000, 0, 0, 3.0])
            rows.append(["파워링크", "침대", "침대", day, "네이버 통합검색", "10시~11시", 3000, 2, 1000, 0, 0, 8.0])
        with tempfile.TemporaryDirectory() as tmp:
            res = consult(self._csv(tmp, "m.csv", rows), 25)
        kinds = {x["type"] for x in res["insights"]}
        self.assertIn("media", kinds)
        self.assertIn("hour", kinds)
        media = next(x for x in res["insights"] if x["type"] == "media")
        self.assertIn("콘텐츠 매체", media["title"] + media["detail"])
        self.assertIn("매체에서", media["detail"])
        self.assertEqual([x["name"] for x in res["lowCtr"]], ["침대"])
        self.assertIn("품질 점수", to_markdown(res))

    def _gfa_rows(self):
        rows = [["일자", "캠페인", "광고그룹", "소재", "연령", "성별", "노출", "클릭", "총비용",
                 "클릭 후 전환수", "클릭 후 전환매출", "조회 후 전환매출"]]
        for d in range(14):
            day = f"2026-11-{d + 1:02d}"
            rows.append([day, "ADVoost 쇼핑", "자동", "침대 이미지A", "25-34", "여성", 20000, 120, 30000, 2, 220000, 300000])
            rows.append([day, "리타겟팅", "방문자", "매트리스 영상", "45-54", "남성", 15000, 80, 25000, 0, 0, 400000])
        return rows

    def test_gfa_click_through_only(self):
        import tempfile
        from consult import consult, to_markdown
        with tempfile.TemporaryDirectory() as tmp:
            res = consult(self._csv(tmp, "g.csv", self._gfa_rows()), 25)
        self.assertEqual(res["platform"], "gfa")
        self.assertEqual(res["totals"]["sales"], 14 * 220000)                  # 인정 = 클릭 후 전환만
        self.assertEqual(res["shownSales"], 14 * (220000 + 300000 + 400000))  # 화면 = 클릭 후 + 조회 후
        self.assertEqual({x["type"] for x in res["types"]}, {"ADVoost", "GFA"})
        by = {i["name"]: i for i in res["items"]}
        self.assertIn(by["매트리스 영상"]["verdict"], ("중단 검토", "감액"))
        self.assertIn("소재", by["매트리스 영상"]["action"] + by["매트리스 영상"]["action"].replace("입찰가", "소재"))
        self.assertIn("매트리스 영상", [h["name"] for h in res["hiddenLoss"]])   # 조회 후 전환 때문에 좋아 보였던 소재
        md = to_markdown(res)
        self.assertIn("조회 후 전환", md)
        self.assertIn("ADVoost", md)
        self.assertNotIn("입찰 가중치", md)                                    # GFA 엔 가중치가 없음

    def test_naver_ad_types_and_combined_channels(self):
        import tempfile
        from consult import combined_markdown, consult_many
        rows = self._report_rows()[:-1]
        rows[2].append("캠페인유형")
        for r in rows[3:]:
            r.append("쇼핑검색" if r[2] == "침대 공짜" else "파워링크")
        with tempfile.TemporaryDirectory() as tmp:
            n = self._csv(tmp, "n.csv", rows)
            g = self._csv(tmp, "g.csv", self._gfa_rows())
            res = consult_many([g, n], 25, name="우리가구")
        self.assertEqual([r["platform"] for r in res], ["naver", "gfa"])
        self.assertEqual({x["type"] for x in res[0]["types"]}, {"파워링크", "쇼핑검색"})
        md = combined_markdown(res)
        self.assertIn("채널별 한눈에", md)
        self.assertIn("## 우리가구 님 네이버 검색광고 무료 진단", md)
        self.assertIn("쇼핑검색은 키워드를 직접 고르지 않아", md)

    def test_gfa_prefers_purchase_completed_sales(self):
        import tempfile
        from consult import consult, to_markdown
        rows = [["일자", "캠페인", "광고그룹", "소재", "노출", "클릭", "총비용", "총 전환매출액",
                 "구매완료 전환수", "구매완료 전환매출액", "장바구니 전환 매출액"]]
        for d in range(10):
            rows.append([f"2026-11-{d + 1:02d}", "신규", "관심사", "배너A", 10000, 100, 20000, 500000, 1, 100000, 400000])
        with tempfile.TemporaryDirectory() as tmp:
            res = consult(self._csv(tmp, "g.csv", rows), 25)
        self.assertEqual(res["platform"], "gfa")
        self.assertEqual(res["totals"]["sales"], 10 * 100000)       # 장바구니 금액은 매출 아님
        self.assertEqual(res["shownSales"], 10 * 500000)
        self.assertEqual(res["salesBasis"], "구매완료 전환매출액")
        md = to_markdown(res)
        self.assertIn("장바구니", md)
        self.assertIn("'구매완료 전환매출액' 열 기준", md)
        only_total = [r[:8] for r in rows]
        with tempfile.TemporaryDirectory() as tmp:
            res2 = consult(self._csv(tmp, "g2.csv", only_total), 25)
        self.assertIn("구매완료 전환매출액'을 추가해", to_markdown(res2))

    def test_names_cannot_break_tables(self):
        import tempfile
        from consult import consult, to_markdown
        rows = self._report_rows()
        for r in rows[3:-1]:
            if r[2] == "침대 공짜":
                r[2] = "침대|공짜\n특가"
        with tempfile.TemporaryDirectory() as tmp:
            md = to_markdown(consult(self._csv(tmp, "r.csv", rows), 25))
        for line in md.splitlines():
            if line.startswith("| 침대"):
                self.assertEqual(line.count("|"), 9)          # 8칸 표, 칸이 밀리지 않음

    def test_fuzz_messy_reports_never_crash(self):
        """제멋대로 생긴 보고서 150개, 설명하는 오류(SystemExit)로 멈추거나 분석되거나, 둘 중 하나여야 함."""
        import random
        import tempfile
        from consult import combined_markdown, consult_many, md_to_html
        heads = {"nav": ["캠페인", "광고그룹", "키워드", "일별", "PC/모바일 매체", "매체이름", "시간대", "캠페인유형",
                         "노출수", "클릭수", "총비용(VAT포함,원)", "전환수", "전환매출액(원)", "직접전환매출액(원)", "평균노출순위"],
                 "gfa": ["일자", "캠페인", "광고그룹", "소재", "연령", "성별", "게재위치", "노출", "클릭", "총비용",
                         "총 전환매출액", "구매완료 전환매출액", "장바구니 전환 매출액", "조회 후 전환매출"],
                 "cp": ["날짜", "캠페인명", "광고집행 상품명", "광고 노출 지면", "키워드", "노출수", "클릭수", "광고비",
                        "총 전환매출액(14일)", "직접 전환매출액(14일)"]}
        junk = ["", "-", "NaN", "1e300", -5, "1,234원", "침대|중고", "합계 계산기", "00시~01시", "2026.11.03.", None]
        with tempfile.TemporaryDirectory() as tmp:
            for seed in range(150):
                rnd = random.Random(seed)
                kind = rnd.choice(sorted(heads))
                cols = [c for c in heads[kind] if rnd.random() < 0.7]
                rows = [cols] + [[rnd.choice(junk + [rnd.randint(0, 9999)]) for _ in cols] for _ in range(rnd.randint(0, 30))]
                path = self._csv(tmp, f"{seed}.csv", [["" if c is None else c for c in r] for r in rows], enc="utf-8")
                try:
                    res = consult_many([path], 25)
                    md_to_html(combined_markdown(res), "t")
                    for r in res:
                        self.assertLess(abs(r["totals"]["cost"]), 1e13)
                except SystemExit:
                    pass

    def test_fuzz_broken_naver_answers(self):
        """네이버 답에 이상한 줄(빈 값 · 다른 모양 · 번호 없음)이 섞여도 리포트는 나옴. 통째로 못 쓰는 답만 네이버 오류로 (다시 받음)."""
        import random
        from naver_api import NaverAdsError
        junk = [None, "", 0, -1, "-", "NaN", "1,234", [], {}, True, "가"]
        paths = ["/ncc/campaigns", "/ncc/adgroups", "/ncc/keywords", "/stats", "/ncc/ads", "/billing/bizmoney", "/ncc/ad-extensions", "/keywordstool"]

        def mess(x, r, p):
            if isinstance(x, dict):
                return {k: (r.choice(junk) if r.random() < p / 2 else mess(v, r, p)) for k, v in x.items() if r.random() > p / 2}
            if isinstance(x, list):
                return [mess(v, r, p) for v in x if r.random() > p] + ([r.choice([None, {}, "x", []])] if r.random() < p else [])
            return x

        class Api(FakeAPI):
            def get(self, path, customer_id=None, **k):
                try:
                    d = FakeAPI.get(self, path, customer_id, **k)
                except KeyError:          # 지어낸 번호
                    d = []
                return mess(d, self.r, self.p) if path in self.bad else d
        made = 0
        for seed in range(80):
            r = random.Random(seed)
            api = Api()
            api.r, api.p, api.bad = r, r.choice([0.05, 0.15, 0.4]), r.sample(paths, r.choice([1, 2]))
            try:
                rep = build_report(api, {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=False)
            except NaverAdsError:
                continue
            made += 1
            json.dumps(rep, ensure_ascii=False, allow_nan=False)
            wrong = [d for d in rep.get("diagnostics") or [] if re.search(r"(Type|Key|Attribute|Value|Index)Error", str(d))]
            self.assertEqual(wrong, [], f"{seed} {api.bad}")
        self.assertGreater(made, 60)

    def test_clean_rows(self):
        from naver_api import NaverAdsError, clean_rows
        ok = {"nccKeywordId": "nkw-1", "keyword": "가"}
        self.assertEqual(clean_rows([None, ok, {"keyword": "번호 없음"}, "x"], "nccKeywordId"), [ok])
        self.assertEqual(clean_rows([{**ok, "keyword": 123, "nccQi": None}], "nccKeywordId"), [{**ok, "keyword": "123", "nccQi": {}}])
        self.assertEqual(clean_rows(None, "nccKeywordId"), [])
        with self.assertRaises(NaverAdsError):      # 전부 못 쓰는 답은 '광고 없음'이 아니라 오류
            clean_rows([None, {}], "nccKeywordId")

    def test_review_fixes(self):
        """독립 검토에서 확인된 7가지, 다시 생기지 않게."""
        import tempfile
        from consult import consult, find_header, COLS, GFA_COLS, to_markdown
        # 2. 네이버: 장바구니 열을 구매로 잡지 않음
        h = [["장바구니 전환수", "구매완료 전환수", "장바구니 전환매출액", "구매완료 전환매출액", "클릭수", "총비용"]]
        _, col = find_header(h, COLS, ("clk", "cost"))
        self.assertEqual((col["conv"], col["sales"]), (1, 3))
        self.assertNotIn("allSales", col)
        # 3. GFA: 평균클릭비용을 클릭으로 잡지 않음
        _, col = find_header([["노출", "평균클릭비용(VAT포함,원)", "클릭", "총 비용"]], GFA_COLS, ("clk", "cost"))
        self.assertEqual(col["clk"], 2)
        with tempfile.TemporaryDirectory() as tmp:
            # 4. 쿠팡 화면 ROAS 는 부가세 전 비용 기준 → 화면 420%(손익분기 400% 넘음)인데 실제 손해면 '숨은 손실'
            cp = [["날짜", "캠페인명", "광고집행 상품명", "키워드", "노출수", "클릭수", "광고비",
                   "총 전환매출액(14일)", "직접 전환매출액(14일)"]]
            cp += [[f"202611{d + 1:02d}", "c", "상품", "kw", 1000, 50, 10000, 42000, 20000] for d in range(10)]
            r = consult(self._csv(tmp, "c.csv", cp), 25)
            self.assertIn("화면 ROAS 420%", to_markdown(r))
            self.assertEqual([x["name"] for x in r["hiddenLoss"]], ["kw"])
            # 5. 실제 결제와 비교는 화면 매출로
            nav = [["캠페인", "키워드", "클릭수", "총비용(VAT포함,원)", "직접전환매출액", "총전환매출액"],
                   ["c", "k", 100, 100000, 300000, 1000000]]
            st = self._csv(tmp, "s.csv", [["주문상태", "결제금액"], ["구매확정", 800000]])
            md = to_markdown(consult(self._csv(tmp, "n.csv", nav), 25, sales_path=st))
            self.assertIn("실제 결제의 125%", md)
            self.assertIn("허수 확실", md)
            # 6. '기간' 이 범위면 1일로 보지 않음
            rng = [["기간", "키워드", "클릭수", "총비용", "전환매출액"], ["2024.01.01 ~ 2024.01.31", "k", 100, 50000, 300000]]
            r = consult(self._csv(tmp, "p.csv", rng), 25)
            self.assertEqual(r["period"], {"since": "2024-01-01", "until": "2024-01-31", "days": 31})
            self.assertIsNone(r["trend"])
            # 7. 전환 추적이 없으면 '매체에서 매출 0' 경고를 내지 않음
            ef = [["매체이름", "키워드", "클릭수", "총비용"], ["콘텐츠 매체 블로그", "k", 50, 30000], ["네이버 통합검색", "j", 50, 30000]]
            r = consult(self._csv(tmp, "e.csv", ef), 25)
            self.assertEqual(r["mode"], "efficiency")
            self.assertFalse([x for x in r["insights"] if x["type"] == "media"])
            # 1. 매출 열 구성이 다른 파일은 섞지 않음
            a = self._csv(tmp, "a.csv", [["키워드", "클릭수", "총비용", "직접전환매출액", "총전환매출액"], ["k", 10, 1000, 100, 500]])
            b = self._csv(tmp, "b.csv", [["키워드", "클릭수", "총비용", "전환매출액"], ["k", 10, 1000, 500]])
            with self.assertRaises(SystemExit) as e:
                consult([a, b], 25)
            self.assertIn("매출 열 구성", str(e.exception))

    def test_before_after_compare(self):
        import tempfile
        from consult import compare, compare_markdown, consult
        before = self._report_rows()
        after = [r for r in self._report_rows()[:-1] if len(r) < 3 or r[2] != "침대 공짜"]   # 손해 키워드를 끔
        after = after[:3] + after[3:3 + 2 * 7]                                                  # 7일치만 (기간 길이 다름)
        with tempfile.TemporaryDirectory() as tmp:
            b = consult(self._csv(tmp, "b.csv", before), 25)
            a = consult(self._csv(tmp, "a.csv", after), 25)
        c = compare(b, a)
        self.assertEqual((c["daysBefore"], c["daysAfter"]), (14, 7))
        self.assertEqual(c["before"]["cost"], 22000 + 16500 + 1100)        # 하루 평균으로 맞춤
        self.assertEqual(c["after"]["cost"], 22000 + 1100)
        self.assertEqual([x["name"] for x in c["stopped"]], ["침대 공짜"])
        self.assertGreater(c["deltaProfitPerDay"], 0)
        md = compare_markdown(c)
        self.assertIn("늘었습니다", md)
        self.assertIn("(끔)", md)
        self.assertEqual(c["untouched"]["count"], 2)        # 그대로인 두 키워드 = 바깥 변화 기준
        self.assertIn("조정 효과", md)

    def test_coupang_target_roas_converts_break_even_to_screen_terms(self):
        import tempfile
        from consult import consult, to_markdown
        rows = [["날짜", "캠페인명", "광고집행 상품명", "키워드", "노출수", "클릭수", "광고비", "총 전환매출액(14일)", "직접 전환매출액(14일)"]]
        for d in range(14):
            # 화면 ROAS 600% (= 60,000/10,000), 그중 실제(직접)는 절반 → 실제 ROAS 300%/1.1
            rows.append([f"202611{d + 1:02d}", "매출최적화", "침대", "kw", 2000, 40, 10000, 60000, 30000])
        with tempfile.TemporaryDirectory() as tmp:
            r = consult(self._csv(tmp, "c.csv", rows), 20)
        t = r["targetRoas"][0]
        # 손익분기 500% × 부가세 1.1 ÷ 실제 비율 0.5 × 여유 1.1 = 1,210%
        self.assertAlmostEqual(t["targetRoas"], 5 * 1.1 / 0.5 * 1.1, places=2)
        self.assertTrue(t["below"])                       # 지금 화면 600% < 목표 1,210%
        md = to_markdown(r)
        self.assertIn("목표 광고수익률", md)
        self.assertIn("1,210%", md)
        with tempfile.TemporaryDirectory() as tmp:
            g = consult(self._csv(tmp, "c.csv", rows), 20, goal="growth")
        self.assertAlmostEqual(g["targetRoas"][0]["targetRoas"], 5 * 1.1 / 0.5, places=2)   # 성장 목표는 손익분기선

    def test_missing_columns_explains(self):
        import tempfile
        from consult import consult
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(SystemExit) as e:
                consult(self._csv(tmp, "r.csv", [["이름", "값"], ["a", 1]]), 25)
        self.assertIn("열", str(e.exception))
        with tempfile.TemporaryDirectory() as tmp:
            for bad in (0, -5, 100):
                with self.assertRaises(SystemExit):
                    consult(self._csv(tmp, "r.csv", self._report_rows()), bad)
            with self.assertRaises(SystemExit) as e:
                consult(self._csv(tmp, "h.csv", self._report_rows()[:3]), 25)
            self.assertIn("숫자가 있는 줄", str(e.exception))

class ReviewFix2Test(unittest.TestCase):
    """매일 리포트 엔진 독립 검토에서 확인된 문제, 다시 생기지 않게."""

    def test_bid_never_exceeds_30_percent_after_rounding(self):
        from analyze import bid_in_range
        for bid in range(70, 3000, 10):
            for f in (0.5, 0.7, 0.8, 0.95, 1.05, 1.2, 1.3, 1.6):
                v = bid_in_range(bid, f)
                self.assertEqual(v % 10, 0)
                self.assertGreaterEqual(v, 70)
                if bid * 0.7 >= 70:
                    self.assertLessEqual(v, bid * 1.3 + 1e-9, (bid, f, v))
                    self.assertGreaterEqual(v, bid * 0.7 - 1e-9, (bid, f, v))
        self.assertEqual(bid_in_range(90, 1.3), 110)
        self.assertEqual(bid_in_range(120, 0.7), 90)

    def test_tune_keeps_learning_with_steady_volume(self):
        def act(action, b, a, day):
            return {"action": action, "before": {"profitPerDay": b}, "after": {"profitPerDay": a},
                    "doneAt": f"2026-{day // 28 + 1:02d}-{day % 28 + 1:02d}"}
        first = [act("bid_down", -1000, 0, d) for d in range(5)]
        t = tune(None, first, [])
        self.assertEqual(t["basis"]["lastDoneAt"], first[-1]["doneAt"])
        self.assertIsNone(tune(t, first, []))                                   # 같은 근거로 또 조정 안 함
        window = first[2:] + [act("bid_down", -1000, 0, d) for d in range(5, 10)]   # 창이 밀려 건수는 그대로
        t2 = tune(t, window, [])
        self.assertIsNotNone(t2)                                                 # 새 조치 5건 → 다시 배움
        self.assertGreater(t2["downRatio"], t["downRatio"])
        pooled = tune(None, [], [act("bid_down", -1000, 0, d) for d in range(60)])
        mine = [act("bid_down", -1000, 0, d) for d in range(60, 80)]
        self.assertIsNotNone(tune(pooled, mine, []))                              # 전체 기준 뒤에도 내 조치로 배움



class ConnectionCheckTest(unittest.TestCase):
    """키를 넣은 뒤 돌리는 연결 점검, 아무것도 바꾸지 않고 ✅/❌ 와 고칠 방법을 알려줌."""
    ENV = {"NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1"}

    def test_missing_settings_are_listed_with_how_to(self):
        from check import FAIL, check_secrets, render
        rows = check_secrets({"DASHBOARD_URL": "https://homepage.ur-team.com"})
        bad = [r for r in rows if r[0] == FAIL]
        self.assertTrue(any("DASHBOARD_TOKEN" in r[1] and "/super/ads" in r[2] for r in bad))
        self.assertTrue(any("workers.dev" in r[2] for r in bad))
        self.assertIn("고칠 것", render(rows))

    def test_naver_ok_path_reads_only(self):
        from check import FAIL, check_naver

        class Api(FakeAPI):
            def __init__(self, *a):
                super().__init__()

            def stat_reports(self, cid, tp, days, wait=180.0):
                return {}

            def request(self, method, path, *a, **k):
                if method != "GET":
                    raise AssertionError("점검은 읽기만 해야 함")
                return super().request(method, path, *a, **k)
        rows = check_naver(self.ENV, make=Api, today=dt.date(2026, 11, 30))
        self.assertFalse([r for r in rows if r[0] == FAIL], rows)
        self.assertTrue(any("캠페인" in r[1] for r in rows))
        text = "\n".join(r[2] for r in rows)
        self.assertNotIn("shop1", text)          # 고객 정보 안 적음

    def test_wrong_key_explains_fix(self):
        from check import FAIL, check_naver
        from naver_api import NaverAdsError

        class Bad(FakeAPI):
            def __init__(self, *a):
                super().__init__()

            def clients(self):
                raise NaverAdsError(401, "secret-ish body")
        rows = check_naver(self.ENV, make=Bad)
        self.assertEqual(rows[0][0], FAIL)
        self.assertIn("SA API 사용 관리", rows[0][2])
        self.assertNotIn("secret-ish", rows[0][2])


class HistoryTest(unittest.TestCase):
    """앞 기간의 클릭당 매출을 반쯤 보태 표본이 적은 키워드를 덜 잘못 판정."""

    def test_history_rescues_unlucky_keyword(self):
        s = Settings(margin=25)
        def mk(**extra):
            good = Item(id="g", name="g", level="keyword", campaign="c", adgroup="a", clk=1000, cost=100000,
                        sales=500000, conv=5)
            unlucky = Item(id="u", name="u", level="keyword", campaign="c", adgroup="a", clk=60, cost=6000,
                           sales=0, conv=0, extra=dict(extra))
            analyze([good, unlucky], s)
            return unlucky
        self.assertEqual(mk().verdict, "중단 검토")                                   # 이번 4주만 보면 끄기
        u = mk(histClk=120, histSales=120000)                                         # 앞 4주엔 잘 팔림
        self.assertIn(u.verdict, ("유지", "증액", "감액"))
        self.assertEqual(u.profit, -6000)                                              # 보여주는 이익은 이번 기간 그대로

    def test_zero_sales_now_never_raises_even_with_good_history(self):
        s = Settings(margin=25)
        good = Item(id="g", name="g", level="keyword", campaign="c", adgroup="a", clk=1000, cost=100000, sales=500000, conv=5)
        zero = Item(id="z", name="z", level="keyword", campaign="c", adgroup="a", clk=200, cost=100000, sales=0, conv=0,
                    extra={"histClk": 300, "histSales": 3000000})
        analyze([good, zero], s)
        self.assertEqual(zero.verdict, "유지")                 # 보정으로 좋아 보여도 '증액' 은 아님
        self.assertIn("품절", zero.note)
        other = Item(id="o", name="o", level="keyword", campaign="c", adgroup="a", clk=200, cost=100000, sales=0, conv=0)
        analyze([Item(id="g2", name="g", level="keyword", campaign="c", adgroup="a", clk=1000, cost=100000, sales=500000, conv=5), other], s)
        self.assertNotIn("품절", other.note)                    # 다른 키워드로 메모가 새지 않음

    def test_report_attaches_previous_period(self):
        api = FakeAPI()
        rep = build_report(api, {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30))
        self.assertTrue(rep["items"])
        self.assertFalse([d for d in rep.get("diagnostics", []) if "지난 기간" in d])


class StructureAuditTest(unittest.TestCase):
    def test_finds_common_structure_problems(self):
        from optimize import structure_audit
        kw = lambda n, g, cost=1000: Item(id=f"{n}{g}", name=n, level="keyword", adgroup=g, adgroup_id=g, cost=cost)
        items = [kw("원목침대", "g1"), kw("원목 침대", "g2"), kw("매트리스", "g1")] + [kw(f"k{i}", "big") for i in range(101)]
        ads = [{"adId": "a1", "adgroup": "g1", "adgroupId": "g1", "imp": 5000, "clk": 50},
               {"adId": "a2", "adgroup": "g2", "adgroupId": "g2", "imp": 3000, "clk": 30},
               {"adId": "a3", "adgroup": "g2", "adgroupId": "g2", "imp": 3000, "clk": 20}]
        camps = [{"name": "무제한", "useDailyBudget": False}, {"name": "예산있음", "useDailyBudget": True, "dailyBudget": 10000},
                 {"name": "지움", "status": "DELETED"}]
        titles = " / ".join(x["title"] for x in structure_audit(items, ads, camps))
        self.assertIn("같은 키워드가 여러 광고그룹에 1개", titles)      # 띄어쓰기만 다른 것도 같은 키워드
        self.assertIn("문구가 하나뿐인 광고그룹 1개", titles)
        self.assertIn("하루 예산이 없는 캠페인 1개", titles)
        self.assertIn("100개 넘는 광고그룹 1개", titles)
        self.assertEqual(structure_audit([kw("a", "g1")], [], [{"name": "x", "useDailyBudget": True}]), [])

    def test_daily_report_includes_structure(self):
        rep = build_report(FakeAPI(), {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30))
        self.assertFalse([d for d in rep.get("diagnostics", []) if "계정 구조" in d])


class AutopilotCallTest(unittest.TestCase):
    def test_learning_from_efficiency_accounts_only_makes_it_stricter(self):
        import analyze
        from run import apply_learning
        old = analyze.EFF_DOWN_MIN_CLICKS, analyze.EFF_GROUP_POOL, analyze.EFF_UP
        try:
            self.assertEqual(apply_learning({"1": {}}, {"effDownStrict": False}), "")
            self.assertEqual((analyze.EFF_DOWN_MIN_CLICKS, analyze.EFF_GROUP_POOL, analyze.EFF_UP), old)
            self.assertIn("엄격", apply_learning({"1": {}}, {"effDownStrict": True, "effUpOff": True}))
            self.assertEqual((analyze.EFF_DOWN_MIN_CLICKS, analyze.EFF_GROUP_POOL, analyze.EFF_UP), (0, 0, False))
        finally:
            analyze.EFF_DOWN_MIN_CLICKS, analyze.EFF_GROUP_POOL, analyze.EFF_UP = old

    def test_weekly_past_stops_where_ads_were_off_and_ends_before_autopilot(self):
        from collect import weekly_past
        calls = []

        class Api:
            def campaigns(self, cid):
                return [{"nccCampaignId": "c1"}]

            def stats(self, cid, ids, a, b):
                calls.append((a, b))
                return {"c1": {"salesAmt": 1000 * len(calls), "clkCnt": 5, "ccnt": 1, "convAmt": 9000}} if len(calls) < 4 else {}
        got = weekly_past(Api(), "1", "2026-12-07", dt.date(2026, 12, 24))
        self.assertEqual(calls[0], ("2026-11-30", "2026-12-06"))
        self.assertEqual(got, [[3300, 5, 1, 9000], [2200, 5, 1, 9000], [1100, 5, 1, 9000]])      # 오래된 주부터, 부가세 포함
        self.assertEqual(weekly_past(Api(), "1", "", dt.date(2026, 12, 24)), [])

    def test_extensions_are_counted_apart_from_new_ads(self):
        from run import run_autopilot

        class Dash:
            def call(self, method, path, body=None):
                return {"ok": True, "done": [{"op": "add_ad"}, {"op": "add_ext"}, {"op": "add_ext"}] if path.endswith("/copy") else []}
        line = run_autopilot(Dash(), "111")
        self.assertIn("AI 새 문구 추가 1개, 확장소재 등록 2개", line)

    def test_calls_each_task_and_summarises(self):
        from run import run_autopilot
        calls = []

        class Dash:
            def call(self, method, path, body=None):
                task = path.rsplit("/", 1)[1]
                again = task == "bids" and path in calls          # 두 번째 부름: 남은 4개는 7일 잠금 등으로 오늘 못 바꿈
                calls.append(path)
                return {"ok": True, "done": [] if again else [{"name": "x"}] * {"undo": 0, "bids": 3, "abtest": 1, "negatives": 2}.get(task, 0),
                        **({"remaining": 4} if task == "bids" else {})}
        line = run_autopilot(Dash(), "111")
        self.assertEqual(calls, [f"/ads/api/autopilot/111/{t}" for t in ("undo", "bids", "bids", "abtest", "negatives", "shift", "copy", "expand", "budget")])
        self.assertIn("입찰가 조정 3개", line)
        self.assertIn("제외 키워드 등록 2개", line)
        self.assertIn("4개는 다음 실행", line)
        self.assertNotIn("되돌림", line.split("(")[0].replace("되돌릴", ""))

    def test_broken_task_is_retried_once_and_reported(self):
        """도중에 끊긴 일은 한 번 더 하고, 그래도 안 되면 '바꿀 것 없음'이 아니라 못 한 일로 남김."""
        import run
        calls = []

        class Dash:
            def call(self, method, path, body=None):
                t = path.rsplit("/", 1)[1]
                calls.append(t)
                if t == "copy" and calls.count("copy") == 1:
                    return {"ok": False, "fault": True, "retry": True, "error": "코드 오류로 끊김 (TypeError)", "done": []}
                if t == "copy":
                    return {"ok": True, "done": [{"op": "add_ad"}]}
                if t == "expand":
                    return {"ok": False, "fault": True, "retry": False, "error": "코드 오류로 끊김 (TypeError)", "done": []}
                if t == "budget":
                    raise RuntimeError("HTTP 500")
                return {"ok": True, "done": []}
        faults, logs = [], []
        with mock.patch.object(run, "log", lambda m: logs.append(m)), mock.patch.object(run.time, "sleep", lambda s: None):
            line = run.run_autopilot(Dash(), "1", faults)
        self.assertIn("AI 새 문구 추가 1개", line)
        self.assertEqual((calls.count("copy"), calls.count("expand")), (2, 1))
        self.assertEqual(len(faults), 2)
        self.assertTrue(faults[0].startswith("새 키워드"))
        self.assertTrue(any("⚠ 오류: 코드 오류로 끊김" in x for x in logs))

    def test_idle_bids_logs_why(self):
        # 아무것도 안 바꾼 날, 판정 개수 · 이유가 실행 기록에 남아 '왜 빈손인지'를 바로 앎
        import io, contextlib
        from run import run_autopilot

        class Dash:
            def call(self, method, path, body=None):
                if path.endswith("/bids"):
                    return {"ok": True, "done": [], "planned": {"up": 0, "down": 0},
                            "skipped": [{"name": "입찰가", "reason": "증액 · 감액 판정이 난 키워드가 없음 (모두 유지 · 판단 보류)"}]}
                return {"ok": True, "done": []}
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            run_autopilot(Dash(), "1")
        self.assertIn("판정 올림 0개 · 내림 0개", out.getvalue())
        self.assertIn("판정이 난 키워드가 없음", out.getvalue())

    def test_bids_called_again_while_work_remains(self):
        from run import run_autopilot
        left = [40]

        class Dash:
            def call(self, method, path, body=None):
                if not path.endswith("/bids"):
                    return {"ok": True, "done": []}
                n = min(15, left[0]); left[0] -= n
                return {"ok": True, "done": [{"name": "x"}] * n, "remaining": left[0]}
        line = run_autopilot(Dash(), "1")
        self.assertIn("입찰가 조정 40개", line)          # 15 + 15 + 10
        self.assertEqual(left[0], 0)

        class Stuck:                                      # 남았다는데 아무것도 못 바꾸면 더 부르지 않음
            def __init__(self): self.n = 0
            def call(self, method, path, body=None):
                if path.endswith("/bids"):
                    self.n += 1
                return {"ok": True, "done": [], "remaining": 9}
        s = Stuck(); run_autopilot(s, "1")
        self.assertEqual(s.n, 1)

    def test_hot_day_stops_everything(self):
        from run import run_autopilot

        class Dash:
            def call(self, method, path, body=None):
                return {"ok": True, "skipped": "이상 신호가 있어 오늘은 바꾸지 않음", "done": []}
        self.assertIn("이상 신호", run_autopilot(Dash(), "1"))

    def test_nothing_done_is_silent(self):
        from run import run_autopilot

        class Dash:
            def call(self, method, path, body=None):
                return {"ok": True, "done": []}
        self.assertEqual(run_autopilot(Dash(), "1"), "")


class GoalTest(unittest.TestCase):
    """고객 목표: 이익 최대(기본) / 매출 성장(손익분기까지 키움)."""

    def test_settings_and_verdict(self):
        self.assertEqual(Settings.from_dict({}).goal, "profit")
        self.assertEqual(Settings.from_dict({"goal": "growth"}).goal, "growth")
        self.assertEqual(Settings.from_dict({"goal": "엉뚱"}).goal, "profit")
        mk = lambda: Item(id="x", name="x", level="keyword", clk=100, cost=10000, sales=46000)   # 손익분기의 1.15배
        self.assertEqual(evaluate(mk(), Settings(margin=25)).verdict, "유지")
        self.assertEqual(evaluate(mk(), Settings(margin=25, goal="growth")).verdict, "증액")

    def test_optimizer_growth_buys_more_clicks_without_loss(self):
        from optimize import optimize_bids

        class Api(FakeAPI):
            def performance(self, cid, kid, bids, device="MOBILE"):
                # 입찰가가 오를수록 클릭은 늘고 클릭당 비용도 오름
                return [{"bid": b, "clicks": b / 10, "cost": (b / 10) * b * 0.8} for b in bids]
        def run(goal):
            it = Item(id="k", name="k", level="keyword", clk=200, cost=200000, sales=900000, conv=8, bid=1000)
            s = Settings(margin=25, goal=goal)
            evaluate(it, s)
            it.extra["vpc"] = 0
            optimize_bids(Api(), "1", [it], s, [])
            return it.suggested_bid or it.bid
        self.assertGreater(run("growth"), run("profit"))


class WeeklyMarketerTest(unittest.TestCase):
    def test_weekly_lines(self):
        from run import weekly_lines
        today = dt.date(2026, 11, 30)
        acts = [{"customerId": "1", "action": "bid_down", "doneAt": "2026-11-27T01:00:00Z", "before": {}, "after": None},
                {"customerId": "1", "action": "negative", "doneAt": "2026-11-28T01:00:00Z", "before": {}, "after": None},
                {"customerId": "1", "action": "bid_down", "doneAt": "2026-10-01T01:00:00Z",
                 "before": {"costPerDay": 5000, "profitPerDay": -1000}, "after": {"costPerDay": 3000, "profitPerDay": 500}},
                {"customerId": "2", "action": "off", "doneAt": "2026-11-29T01:00:00Z", "before": {}, "after": None}]
        acts.append({"customerId": "1", "action": "bid_up", "doneAt": "2026-11-22T22:21:00Z", "before": {}, "after": None})  # 지난 월요일 07:21 KST
        acts.append({"customerId": "1", "itemId": "k", "action": "bid_up", "doneAt": "2026-10-01T00:00:00Z",
                     "before": {"costPerDay": 0, "profitPerDay": 1000}, "after": {"costPerDay": 0, "profitPerDay": 3000}})
        acts.append({"customerId": "1", "itemId": "k", "action": "bid_up", "doneAt": "2026-10-08T00:00:00Z",
                     "before": {"costPerDay": 0, "profitPerDay": 2000}, "after": {"costPerDay": 0, "profitPerDay": 3000}})
        lines = weekly_lines(acts, "1", today)
        self.assertIn("지난 7일 조치 3개", lines[0])                     # 한국 시간 월요일 조치 포함
        self.assertIn("입찰가 낮춤 1", lines[0])
        self.assertIn("하루 이익 +3,500원", lines[1])                    # 1,500 + (같은 항목 k 는 처음 기준 한 번: 2,000)
        self.assertIn("105,000원 더 남음", lines[1])
        self.assertIn("2,000원 절약", lines[1])
        self.assertEqual(weekly_lines(acts, "9", today), [])


class AdCopyInputTest(unittest.TestCase):
    def test_winners_and_keywords_reach_the_prompt(self):
        import ai
        from insights import winning_ads
        ads = [{"adId": "a", "headline": "원목침대 특가", "description": "d", "imp": 5000, "clk": 250},
               {"adId": "b", "headline": "침대", "description": "d", "imp": 5000, "clk": 50},
               {"adId": "c", "headline": "적음", "description": "d", "imp": 10, "clk": 9}]
        w = winning_ads(ads)
        self.assertEqual([x["adId"] for x in w], ["a", "b"])               # 노출 적은 건 제외, 클릭률 순
        seen = {}

        class Fake:
            class beta:
                class messages:
                    @staticmethod
                    def create(**kw):
                        seen.update(kw)
                        class R:
                            stop_reason = "end_turn"
                            content = [type("B", (), {"type": "text", "text": '{"ads": []}'})()]
                        return R()
        import types, os
        fake_mod = types.SimpleNamespace(Anthropic=lambda: Fake)
        old = sys.modules.get("anthropic"); sys.modules["anthropic"] = fake_mod
        os.environ["ANTHROPIC_API_KEY"] = "x"
        try:
            ai.suggest_ad_copy([{"adId": "b", "campaign": "c", "adgroup": "g", "headline": "침대", "description": "d",
                                 "ctr": 0.01, "groupCtr": 0.03, "keywords": ["원목침대"]}], w)
        finally:
            del os.environ["ANTHROPIC_API_KEY"]
            if old is not None:
                sys.modules["anthropic"] = old
            else:
                del sys.modules["anthropic"]
        content = seen["messages"][0]["content"]
        self.assertIn("주요 키워드", content)
        self.assertIn("잘 눌린 문구", content)
        self.assertIn("원목침대 특가", content)


class DashboardKeysTest(unittest.TestCase):
    """홈페이지 고객 설정에 저장한 광고 계정 키를 자동 실행이 받아 씀 (GitHub 에 JSON 을 넣지 않아도 됨)."""

    def test_website_keys_take_priority_and_add_accounts(self):
        from accounts import load_accounts
        made = []

        class Api(FakeAPI):
            def __init__(self, k, s, cid):
                super().__init__()
                made.append((k, cid))
        env = {"NAVER_ACCOUNTS": json.dumps([{"name": "A", "customerId": "111", "apiKey": "gh-key", "secret": "gh-sec"}])}
        extra = [{"customerId": "111", "name": "A", "apiKey": "web-key", "secret": "web-sec"},
                 {"customerId": "222", "name": "B", "apiKey": "web-key2", "secret": "web-sec2"}]
        acc = load_accounts(env, make=Api, extra=extra)
        self.assertEqual(sorted(c["id"] for c in acc.clients), ["111", "222"])
        self.assertIn(("web-key", "111"), made)            # 같은 계정이면 홈페이지 키
        self.assertNotIn(("gh-key", "111"), made)
        acc2 = load_accounts({}, make=Api, extra=extra)      # GitHub 키가 하나도 없어도 됨
        self.assertEqual(len(acc2.clients), 2)

    def test_dashboard_accounts_fetch(self):
        import accounts as A

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False
        seen = {}

        def fake(req, timeout=0):
            seen["auth"] = req.get_header("Authorization")
            seen["url"] = req.full_url
            return Resp(json.dumps({"accounts": [{"customerId": "1", "name": "x", "apiKey": "k", "secret": "s"}]}).encode())
        old = A.urllib.request.urlopen
        A.urllib.request.urlopen = fake
        try:
            got, note = A.dashboard_accounts({"DASHBOARD_URL": "https://site/", "DASHBOARD_TOKEN": "tok"})
            self.assertEqual((len(got), note), (1, ""))
            self.assertEqual(seen["url"], "https://site/ads/api/credentials")
            self.assertEqual(seen["auth"], "Bearer tok")
            A.urllib.request.urlopen = lambda *a, **k: (_ for _ in ()).throw(OSError("down"))
            got, note = A.dashboard_accounts({"DASHBOARD_URL": "https://site", "DASHBOARD_TOKEN": "tok"})
            self.assertEqual(got, [])
            self.assertIn("못 가져옴", note)
            self.assertNotIn("tok", note)
        finally:
            A.urllib.request.urlopen = old
        self.assertEqual(A.dashboard_accounts({})[0], [])
        self.assertIn("DASHBOARD", A.dashboard_accounts({})[1])     # 연동 설정이 빠지면 문제로 남김 (조용한 '할 일 없음' 아님)


class NaverAuditTest(unittest.TestCase):
    def test_extension_audit(self):
        from optimize import extension_audit
        items = [Item(id="k1", name="a", level="keyword", adgroup="그룹A", adgroup_id="g-none", cost=50000),
                 Item(id="k2", name="b", level="keyword", adgroup="그룹B", adgroup_id="g-one", cost=40000),
                 Item(id="k3", name="c", level="keyword", adgroup="그룹C", adgroup_id="g-full", cost=30000),
                 Item(id="k4", name="d", level="keyword", adgroup="작은그룹", adgroup_id="g-tiny", cost=100)]

        class Api:
            calls = []
            def ad_extensions(self, cid, gid):
                self.calls.append(gid)
                return {"g-one": [{"type": "SUB_LINKS"}], "g-full": [{"type": "SUB_LINKS"}, {"type": "POWER_LINK_IMAGE"}],
                        "g-none": [{"type": "PHONE", "status": "DELETED"}]}.get(gid, [])
        api = Api()
        info = {}
        out = extension_audit(api, "1", items, info)
        self.assertEqual(info["noPromo"], ["그룹A", "그룹B", "그룹C"])      # 이미지 · 서브링크 두 종류가 있어도 홍보문구가 없으면 대상
        self.assertEqual(info["missing"]["그룹C"], ["promo", "titles", "extras"])
        self.assertIn("홍보문구 없는 곳 3곳", info["profile"])
        titles = " / ".join(x["title"] for x in out)
        self.assertIn("하나도 없는 광고그룹 1개", titles)          # 지운 것만 있으면 없는 것
        self.assertIn("한 종류뿐인 광고그룹 1개", titles)
        self.assertNotIn("g-tiny", api.calls)                       # 광고비 적은 그룹은 확인 안 함

    def test_budget_how_matches_why(self):
        """'예산을 늘리기보다 입찰가부터' 라고 하면서 방법에 '하루 예산 수정'을 적지 않음."""
        from plan import build_plan
        how = lambda d: next(o for o in build_plan({"period": {"days": 28}, "totals": {"cost": 280000, "clk": 700}, "budgetLimited": [{"campaignId": "c", "title": "예산이 일찍 바닥남", "detail": d}]}) if o["kind"] == "budget")["howText"]
        self.assertIn("하루 예산은 그대로", how("예산을 늘리기보다 입찰가부터 정리하세요."))
        self.assertIn("하루 예산 수정", how("하루 예산을 늘리는 것을 추천합니다."))

    def test_small_effect_not_headlined(self):
        """광고비의 3%도 안 되는 효과는 제목에 내세우지 않고, 아끼는 것뿐이면 '+' 로 말하지 않음. 몇백 원짜리 낮추기는 할 일로 내지 않음."""
        import datetime as dt
        from mailer import headline, subject_line
        from plan import build_plan
        rep = lambda save, **kw: {"mode": "efficiency", "period": {"days": 30}, "totals": {"cost": 600000, "clk": 900}, "plan": [{"saveDay": save, "title": "낮추기"}], **kw}
        self.assertNotIn("한 달", headline(rep(500))); self.assertNotIn("한 달", subject_line(rep(500), "가게", dt.date(2026, 12, 1)))
        self.assertIn("한 달 광고비를 약 3만 원 줄일", headline(rep(1000))); self.assertNotIn("+", subject_line(rep(1000), "가게", dt.date(2026, 12, 1)))
        it = lambda i, cost, sales: {"id": i, "level": "keyword", "name": i, "adgroup": "g", "campaign": "c", "verdict": "감액", "cost": cost, "clk": 50, "sales": sales, "bid": 100, "suggestedBid": 80}
        p = build_plan({"mode": "efficiency", "period": {"days": 28}, "totals": {"cost": 100000, "clk": 100}, "items": [it("k1", 90000, 56000), it("k2", 300, 0)]})
        downs = {o["id"]: o for o in p if o["kind"] == "down"}
        self.assertEqual(list(downs), ["down:k1"]); self.assertEqual(downs["down:k1"]["salesDay"], 2000)

    def test_big_money_first(self):
        """2~3일치 남은 충전금은 할 일 맨 위, 광고비 대부분이 새는 확장 검색은 작은 세팅보다 위 (12-26 실제 고객)."""
        from plan import build_plan
        from optimize import brand_audit
        setup = {"items": [{"area": "광고 문구", "status": "todo", "title": "문구 하나뿐", "impact": 3}, {"area": "전환 추적", "status": "todo", "title": "추적 없음", "impact": 5}]}
        def plan(cost, **kw):
            return build_plan({"period": {"days": 28}, "totals": {"cost": 280000, "clk": 700}, "setupPlan": setup,
                               "expansion": {"title": "확장 검색", "detail": "", "cost": cost, "terms": [{"term": "a"}]}, **kw})
        order = lambda c: [o["id"].split(":")[0] + o["title"][-3:] for o in plan(c)]
        self.assertLess(next(i for i, x in enumerate(order(56000)) if x.startswith("exp")), next(i for i, x in enumerate(order(56000)) if x.endswith("하나뿐")))
        self.assertGreater(next(i for i, x in enumerate(order(5000)) if x.startswith("exp")), next(i for i, x in enumerate(order(5000)) if x.endswith("하나뿐")))
        self.assertTrue(all("weigh" not in o for o in plan(56000)))
        p = plan(56000, alerts=[{"type": "balance", "daysLeft": 2.6, "bizmoney": 57000, "avgCost": 22000}])
        self.assertEqual(p[0]["id"], "money:bizmoney"); self.assertIn("2~3일 안에", p[0]["why"])
        kws = [Item(id="1", name="책 인쇄", level="keyword")]
        self.assertIn("상호가 다르면", brand_audit(kws, "가나상사", "다라인쇄 캠페인 명함 잘하는 곳")[0]["detail"])
        self.assertNotIn("상호가 다르면", brand_audit(kws, "가나상사", "가나 상사 파워링크")[0]["detail"])

    def test_brand_audit(self):
        from optimize import brand_audit
        kws = [Item(id="1", name="원목 침대", level="keyword"), Item(id="2", name="매트리스", level="keyword")]
        self.assertIn("업체명 키워드", brand_audit(kws, "우리가구")[0]["title"])
        self.assertEqual(brand_audit(kws + [Item(id="3", name="우리 가구", level="keyword")], "우리가구"), [])
        self.assertEqual(brand_audit(kws, "1234567"), [])         # 이름 대신 번호뿐이면 판단 안 함


class OwnNameTest(unittest.TestCase):
    """내 가게 이름을 검색한 손님을 막으라고 하지 않음 (이름이 로그인 아이디로만 등록된 고객)."""
    def test_is_own(self):
        from place import is_own, short_name
        n = ["가나본스테이크&파스타 바다호점"]
        for t in ("가나본스테이크", "바다호 가나본스테이크", "가나본 스테이크 예약"):
            self.assertTrue(is_own(t, n), t)
        for t in ("바다호좋은아침", "바다호 파스타 만드는 법", "바다호점심"):
            self.assertFalse(is_own(t, n), t)
        self.assertTrue(is_own("가나치과", ["서초가나치과"])); self.assertFalse(is_own("서초", ["서초가나치과"]))
        self.assertFalse(is_own("다라법무법인", ["법무법인 마바 경매"])); self.assertTrue(is_own("마바경매", ["법무법인 마바 경매"]))
        self.assertFalse(is_own("아무말", [])); self.assertEqual(short_name(n[0]), "가나본스테이크")

    def test_report_never_flags_own_name(self):
        import collect
        def fake(terms, kws, brand="", site=""): return {t: {"intent": "unrelated", "why": "다른 가게"} for t in terms}
        for own, hit in (([], True), (["유어팀"], False)):
            with mock.patch.object(collect, "classify_search_terms", fake), mock.patch.object(collect, "place_names", lambda *a, _o=own: _o):
                rep = build_report(FakeAPI(), {"id": "1", "name": "abc0512"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=True)
            got = [n["term"] for n in rep.get("negativeKeywords", []) if n["kind"] == "ai"]
            self.assertEqual("유어팀 텀블러" in got, hit); self.assertEqual(bool(rep.get("brandUnknown")), hit); self.assertEqual(rep.get("placeNames"), own or None)

    def test_site_name(self):
        """등록된 이름과 광고 페이지의 상호가 다른 고객: 그 상호도 내 이름이고, 업체명 키워드도 그 이름으로 권함."""
        from optimize import brand_audit
        from place import is_own, site_name
        p = lambda *t: [{"title": x} for x in t]
        self.assertEqual(site_name(p("가나래빗 인쇄 제본 ｜ 바다시 간편 견적")), "가나래빗")
        self.assertEqual(site_name(p("프리미엄 현판 - 다라사인", "다라사인", "A4 게시판 - 다라사인")), "다라사인")
        self.assertEqual(site_name(p("바다시 제본 전문"), ["바다시제본", "바다시인쇄", "바다시책자"]), "")
        self.assertEqual(site_name([{"title": "가나카페", "platform": "블로그"}, {"url": "x"}]), ""); self.assertEqual(site_name(None), "")
        self.assertTrue(is_own("가나래빗 후기", ["내일상사", "가나래빗"]))
        kws = [Item(id="1", name="제본", level="keyword")]
        self.assertIn("'가나래빗' 처럼", brand_audit(kws, "내일상사", "제본 잘하는 곳", "가나래빗")[0]["detail"])
        self.assertIn("'내일상사' 처럼", brand_audit(kws, "내일상사", "내일상사 제본", "가나래빗")[0]["detail"])
        self.assertEqual(brand_audit(kws + [Item(id="2", name="가나래빗", level="keyword")], "내일상사", "제본", "가나래빗"), [])

    def test_place_names(self):
        from place import place_ids, place_names
        import io
        self.assertEqual(place_ids(["http://map.naver.com/v5/entry/place/1234567", "https://map.naver.com/p/entry/place/1234567?x=1", "https://map.naver.com.evil.kr/place/7654321", "https://a.kr/1234567"]), ["1234567"])

        class Ch:
            def channels(self, cid): return [{"channelTp": "SITE", "name": "홈페이지"}, {"channelTp": "PLACE", "name": "가나카페"}]

        class Broken:
            def channels(self, cid): raise NaverAdsError(500, "x")
        self.assertEqual(place_names(Ch(), "1", []), ["가나카페"])
        op = lambda req, timeout: io.BytesIO('<meta property="og:title" content="가나&amp;다라 : 네이버"/>'.encode())
        self.assertEqual(place_names(Broken(), "1", ["https://map.naver.com/p/entry/place/1234567"], op), ["가나&다라"])
        def down(req, timeout): raise OSError("x")
        self.assertEqual(place_names(Broken(), "1", ["https://map.naver.com/p/entry/place/1234567"], down), [])


class HaltIsNotWeekdayTest(unittest.TestCase):
    """한동안 멈췄다가 다시 켠 것을 '이 요일엔 늘 안 나감'으로 말하지 않음."""
    def days(self, costs, start=dt.date(2026, 12, 14)):      # 월요일부터
        return [{"date": (start + dt.timedelta(days=i)).isoformat(), "cost": c, "clk": 1 if c else 0} for i, c in enumerate(costs)]

    def test_halt(self):
        from setup_plan import dark_weekdays, off_weekdays
        halt = self.days([0] * 11 + [500, 900, 300])
        self.assertEqual(dark_weekdays(halt), []); self.assertEqual(off_weekdays(halt), [])
        self.assertEqual(dark_weekdays(self.days([9] + [0] * 7 + [9, 9, 9, 9, 9, 9])), [])
        week = [9, 9, 9, 9, 9, 0, 0]
        self.assertEqual(dark_weekdays(self.days(week * 2)), ["토", "일"])
        self.assertEqual(dark_weekdays(self.days(week * 2 + [0] * 9 + [9, 9, 9, 0, 0])), ["토", "일"])      # 멈춘 뒤에도 주말은 그대로
        self.assertEqual(off_weekdays(self.days([0, 0, 0, 0, 0, 9, 9] * 2)), [0, 1, 2, 3, 4])      # 주말에만 하는 가게
        late = self.days((week * 2)[1:] + [9], dt.date(2026, 12, 15))
        for d in late[-2:]:
            d["partial"] = True
        self.assertEqual(dark_weekdays(late), ["토", "일"])      # 전환이 덜 잡힌 날도 광고비는 다 잡힘

    def test_auto_channel_name(self):
        from place import place_names
        class Api:
            def __init__(self, *n): self.n = n
            def channels(self, cid): return [{"channelTp": "PLACE", "name": x} for x in self.n]
        self.assertEqual(place_names(Api("퀵스타트_비즈채널#1", "가나래쉬 부평점"), "1", []), ["가나래쉬 부평점"])
        self.assertEqual(place_names(Api("퀵스타트_비즈채널#1"), "1", []), [])


class PublicHolidayTest(unittest.TestCase):
    """공휴일에 쉬는 것을 광고 사고로 알리지 않음."""
    def days(self, start, clicks):
        return [{"date": (start + dt.timedelta(days=i)).isoformat(), "cost": c * 1000, "clk": c, "conv": 0, "sales": 0} for i, c in enumerate(clicks)]

    def test_calendar(self):
        from calendar_kr import day_off
        for d, n in (("2026-12-25", "크리스마스"), ("2027-01-01", "신정"), ("2027-02-06", "설날"), ("2027-02-08", "설날"), ("2027-02-09", "설날 대체공휴일"),
                     ("2027-08-16", "광복절 대체공휴일"), ("2027-10-11", "한글날 대체공휴일"), ("2027-07-19", "제헌절 대체공휴일"), ("2027-05-03", "노동절 대체공휴일"), ("2027-06-07", ""), ("2027-01-04", ""), ("2027-02-10", ""), ("", "")):
            self.assertEqual(day_off(d), n, d)

    def test_seven_substitutes_in_2027(self):
        from calendar_kr import _red_days
        self.assertEqual(sum("대체" in n for n in _red_days(2027).values()), 7)      # 2027년 월력요항과 같은 수

    def test_new_year_long_weekend(self):
        wk, mon = [50] * 5 + [0, 0], dt.date(2026, 12, 21)
        closer = self.days(mon, wk + [50] * 4 + [0, 0, 0])                       # 1/1(금) · 토 · 일 쉼 → 1/4 아침
        self.assertEqual(find_alerts(closer, has_conversion=False), [])
        self.assertEqual(find_alerts(closer[:-2], has_conversion=False), [])     # 1/2 아침
        out = find_alerts(closer, has_conversion=False, bizmoney=100)
        self.assertEqual([a["type"] for a in out], ["balance"])                  # 충전금이 바닥이면 쉬는 날이어도 알림
        late = self.days(mon, wk + [50] * 4 + [0, 0, 0, 0])                      # 월요일에도 안 나감 → 진짜 멈춤
        self.assertEqual([a["type"] for a in find_alerts(late, has_conversion=False)], ["stopped"])
        always = self.days(mon, [50] * 11 + [0])                                 # 늘 켜는 가게의 1/1: 알리되 공휴일이라고 말해 줌
        self.assertIn("신정", find_alerts(always, has_conversion=False)[0]["detail"])
        self.assertEqual([a["type"] for a in find_alerts(self.days(mon, [50] * 11 + [0, 0, 0]), has_conversion=False)], ["stopped"])

    def test_always_on_shop_stopped_through_seollal(self):
        d = self.days(dt.date(2027, 1, 11), [50] * 26 + [0] * 4)          # 2/6 ~ 2/9 내내 0원, 늘 켜던 가게
        for n in (3, 4):
            a = find_alerts(d[:26 + n], has_conversion=False)
            self.assertEqual([x["type"] for x in a], ["stopped"], n)
            self.assertIn("공휴일(설날)이 있었습니다", a[0]["detail"])
        from alerts import rest_note
        self.assertIsNone(rest_note(d))

    def test_rest_note_and_summary(self):
        from alerts import rest_note, holiday_hint
        from analyze import now_lines
        wk, mon = [50] * 5 + [0, 0], dt.date(2026, 12, 21)
        d = self.days(mon, wk + [50] * 4 + [0, 0, 0])
        self.assertEqual(rest_note(d), {"days": 3, "why": "공휴일(신정)과 늘 쉬던 요일"})
        self.assertIsNone(rest_note(d[:-1])); self.assertIsNone(rest_note(self.days(mon, wk + [50] * 4 + [0] * 4)))
        self.assertIn("신정)과 늘 쉬던 요일이라 지금은 광고가 3일째 쉬는 중", now_lines([], None, ["x"], 0, rest_note(d))[0])
        s = self.days(dt.date(2027, 1, 27), [50] * 14)                    # 2/3 ~ 2/9: 설날(월) · 대체공휴일(화)
        self.assertEqual(holiday_hint(s), "설날"); self.assertEqual(holiday_hint(s[:7]), "")
        w = {"this": {"cost": 60, "clk": 60}, "prev": {"cost": 100, "clk": 100}}
        self.assertIn("공휴일(설날)이 끼어", " ".join(now_lines([], w, ["x"], 0, None, "설날")))
        self.assertNotIn("공휴일", " ".join(now_lines([], {**w, "this": w["prev"]}, ["x"], 0, None, "설날")))

    def test_not_a_weekday_habit(self):
        from setup_plan import off_weekdays
        d = self.days(dt.date(2026, 12, 21), [50] * 4 + [0, 0, 0] + [50] * 4 + [0, 0, 0])      # 금요일이 두 번 다 공휴일
        self.assertEqual(off_weekdays(d), [5, 6])


class BrandKeywordTest(unittest.TestCase):
    """업체명 키워드 등록을 버튼 한 번으로."""
    class Api:
        def related_keywords(self, cid, hints):
            return [{"relKeyword": "다른말", "monthlyPcQcCnt": 9, "monthlyMobileQcCnt": 9},
                    {"relKeyword": hints[0], "monthlyPcQcCnt": 100, "monthlyMobileQcCnt": 5000}]

        def position_bids_kw(self, cid, targets):
            return {k: 123 * p for k, p in targets.items()}

    def kws(self):
        return [Item(id="1", name="명함", level="keyword", adgroup="작은", adgroup_id="grp-1", campaign="가", cost=10),
                Item(id="2", name="제본", level="keyword", adgroup="큰", adgroup_id="grp-2", campaign="나", cost=900)]

    def test_candidate(self):
        from collect import brand_keyword
        self.assertEqual(brand_keyword(self.Api(), "1", self.kws(), "가나래빗 신정호점"),
                         {"term": "가나래빗", "adgroupId": "grp-2", "adgroup": "큰", "campaign": "나", "clk": 0, "cost": 0, "source": "brand", "monthly": 5100, "bid": 120})
        self.assertIsNone(brand_keyword(self.Api(), "1", [], "가나래빗"))
        self.assertEqual(brand_keyword(object(), "1", self.kws(), "가나래빗")["term"], "가나래빗")      # 네이버가 답을 안 줘도 버튼은 나옴

    def test_only_when_sure(self):
        from optimize import brand_audit
        self.assertEqual(brand_audit(self.kws(), "내일상사", "제본", "")[0]["brand"], "")
        self.assertEqual(brand_audit(self.kws(), "내일상사", "제본", "가나래빗")[0]["brand"], "가나래빗")

    def test_button(self):
        from plan import build_plan
        rep = {"items": [], "totals": {}, "period": {"days": 28}, "setupPlan": {"items": [{"area": "브랜드 키워드", "status": "todo", "title": "업체명 키워드가 등록돼 있지 않음", "action": "", "impact": 2}]}}
        row = lambda r: next(o for o in build_plan(r) if o["title"] == "업체명 키워드 등록하기")
        self.assertNotIn("apply", row(rep))
        got = row({**rep, "brandKeyword": {"term": "가나래빗", "adgroupId": "grp-2", "monthly": 40}})
        self.assertEqual(got["apply"], [{"op": "add_keyword", "id": "pos:grp-2|가나래빗", "label": "'가나래빗' 등록"}])
        self.assertIn("'가나래빗'은 네이버에서 한 달에 약 40번", got["why"]); self.assertNotIn("흔한 말", got["why"])
        self.assertIn("흔한 말", row({**rep, "brandKeyword": {"term": "내일", "adgroupId": "grp-2", "monthly": 90000}})["why"])


class MergeSameTest(unittest.TestCase):
    """이름만 다른 같은 일을 두 줄로 시키지 않음."""
    def plan(self, **kw):
        from plan import build_plan
        base = {"mode": "efficiency", "client": {"name": "가나카페"}, "period": {"days": 28}, "totals": {"cost": 280_000, "clk": 500, "sales": 0}, "items": [], "settings": {"margin": 25}}
        return build_plan({**base, **kw})

    def ex(self, cost, waste):
        return {"share": 0.7, "cost": cost, "wasteCost": waste, "groups": 1, "terms": [{"term": "바다동카페", "cost": 900, "clk": 5}, {"term": "바다동빵집", "cost": 500, "clk": 3}],
                "title": "확장 검색을 켠 광고그룹에서 광고비의 70%가 등록 안 한 검색어로 나감", "detail": "자세히"}
    NEG = [{"term": "카페창업", "cost": 7_000, "clk": 9, "kind": "ai"}]
    POS = [{"term": "가나카페", "clk": 7, "cost": 700}, {"term": "바다동카페", "clk": 5, "cost": 900}]

    def test_leak_goes_into_block_list(self):
        p = self.plan(expansion=self.ex(10_000, 7_000), negativeKeywords=self.NEG)
        self.assertEqual(len(p), 1); self.assertTrue(p[0]["id"].startswith("neg:")); self.assertIn("70%", p[0]["why"]); self.assertNotIn("weigh", p[0])

    def test_mostly_good_words_are_not_called_junk(self):
        p = self.plan(expansion=self.ex(100_000, 7_000), negativeKeywords=self.NEG)
        self.assertEqual({o["id"][:4] for o in p}, {"neg:", "exp:"})
        self.assertIn("골라 키워드로 등록", next(o["title"] for o in p if o["id"].startswith("exp:")))

    def test_new_keywords_take_in_expansion_and_brand(self):
        setup = {"items": [{"area": "브랜드 키워드", "status": "todo", "title": "업체명 키워드가 등록돼 있지 않음", "action": "하세요", "impact": 2}]}
        p = self.plan(expansion=self.ex(100_000, 0), positiveKeywords=self.POS, setupPlan=setup)
        self.assertEqual(len(p), 1); w = p[0]["why"]
        self.assertIn("바다동빵집", w); self.assertIn("'가나카페'는 우리 이름", w)
        p = self.plan(expansion=self.ex(100_000, 500), positiveKeywords=self.POS, negativeKeywords=[{"term": "바다동빵집", "cost": 500, "clk": 3, "kind": "ai"}])
        self.assertNotIn("바다동빵집", next(o["why"] for o in p if o["id"].startswith("add:")))      # 막을 말을 등록하라고 하지 않음
        p = self.plan(positiveKeywords=self.POS[1:], setupPlan=setup)
        self.assertEqual(len(p), 2)                      # 새 키워드에 우리 이름이 없으면 업체명 등록은 따로 남음


class RedoMonthTest(unittest.TestCase):
    def test_old_month_is_rebuilt_without_mail(self):
        """숫자가 빠진 채 저장된 달은 정한 날에만 다시 만들고, 메일 없이 저장만. 합계는 캠페인 합과 같음."""
        from run import redo_month, send_monthly
        self.assertEqual(redo_month(dt.date(2026, 12, 26)), (2026, 11))
        self.assertIsNone(redo_month(dt.date(2026, 12, 28))); self.assertIsNone(redo_month(dt.date(2027, 1, 1)))
        saved = {}

        class Dash:
            url = "https://x"
            def put_monthly(self, cid, month, rep): saved[month] = rep

        class Mail:
            def send(self, *a, **k): raise AssertionError("메일을 보내면 안 됨")
        out = send_monthly(Dash(), Mail(), FakeAPI(), {"id": "1", "name": "샵"}, {"token": "t"}, Settings(), (2026, 11), [], todos=[{"title": "할 일"}])
        self.assertIn("저장", out); rep = saved["2026-11"]; self.assertEqual(rep["next"], [{"title": "할 일"}])
        self.assertGreaterEqual(rep["totals"]["cost"] + 1, sum(c["cost"] for c in rep["campaigns"]))


class MonthLinesTest(unittest.TestCase):
    def rep(self, **kw):
        daily = [{"date": f"2026-12-{d:02d}", "cost": 10_000 if d <= 20 else 0} for d in range(1, 32)]
        return {"month": "2026-12", "mode": "efficiency", "totals": {"cost": 200_000, "clk": 400, "conv": 0, "sales": 0, "profit": 0}, "period": {"days": 31}, "daily": daily,
                "campaigns": [{"id": "cmp-a001-06-000000000000001", "name": "가게", "cost": 200_000, "clk": 400, "profit": 0}],
                "items": [{"level": "keyword", "name": "꽃집", "clk": 30, "cost": 9_000}], "prevMonth": {"month": "2026-11", "days": 30, "cost": 240_000, "clk": 600}, **kw}

    def test_place_customer(self):
        """플레이스 고객에게 붙일 수 없는 전환 추적을 권하지 않고, 멈춘 날과 전달 비교를 말함."""
        from monthly import month_lines
        s = "\n".join(month_lines(self.rep(), ["광고비 200,000원.", "이 계정은 네이버 전환 추적이 설정되어 있지 않아 ..."]))
        for x in ("12월에 광고비 200,000원으로 손님이 400번", "31일 중 20일만", "12월 20일이 마지막", "35% 줄고", "400원에서 500원으로 25% 올랐습니다", "쉰 날의 몫", "꽃집(30번)", "스마트플레이스"):
            self.assertIn(x, s)
        self.assertNotIn("전환 추적", s)

    def test_planned_rest_is_not_a_problem(self):
        """주말마다 쉬는 가게에 '31일 중 22일만'이라고 하지 않음."""
        from monthly import month_lines
        day = lambda d, on: {"date": f"2026-12-{d:02d}", "cost": 10_000 if on else 0}
        wk = lambda d: dt.date(2026, 12, d).weekday() < 5
        s = "\n".join(month_lines(self.rep(daily=[day(d, wk(d) and d != 25) for d in range(1, 32)]), []))
        self.assertIn("늘 쉬는 토 · 일요일과 공휴일을 빼고 매일 광고가 나갔습니다 (22일).", s); self.assertNotIn("일만", s); self.assertNotIn("쉰 날의 몫", s)
        s = "\n".join(month_lines(self.rep(daily=[day(d, wk(d) and d not in (25, 28, 29, 30, 31)) for d in range(1, 32)]), []))
        self.assertIn("늘 쉬는 토 · 일요일과 공휴일을 뺀 22일 중 18일만 광고가 나갔습니다. 12월 24일이 마지막", s)

    def test_settle(self):
        from mailer import build_monthly_html, build_monthly_text
        from monthly import settle_note
        from run import redo_month
        sold = {"totals": {"conv": 3}}
        self.assertEqual(settle_note(sold, (2026, 12), dt.date(2027, 1, 1)), {"settleOn": "2027-01-08"})
        self.assertEqual(settle_note(sold, (2027, 1), dt.date(2027, 2, 8)), {"settledOn": "2027-02-08"})
        self.assertEqual(settle_note({"totals": {"conv": 0}}, (2026, 12), dt.date(2027, 1, 1)), {})
        self.assertEqual([redo_month(dt.date(2027, 1, d), 3) for d in (7, 8, 9, 10)], [None, (2026, 12), (2026, 12), None])
        self.assertIsNone(redo_month(dt.date(2027, 1, 8), 0))
        r = self.rep(client={"name": "가게"}, settings={"margin": 25}, summary=["첫 줄"], settleOn="2027-01-08"); r["period"].update(since="2026-12-01", until="2026-12-31")
        for f in (build_monthly_html, build_monthly_text):
            self.assertIn("1월 8일에 숫자를 한 번 더", f(r, "https://x.kr")); self.assertNotIn("한 번 더 맞춰", f({**r, "settleOn": ""}, "https://x.kr"))

    def test_next_todos(self):
        """월간 보고서 끝에 '다음 달에 먼저 할 일'. 바로 지난달 보고서에만 붙음."""
        from mailer import build_monthly_html, build_monthly_text
        from monthly import next_todos
        daily = {"plan": [{"title": f"할 일 {i}", "why": "까닭", "how": "auto" if i == 2 else "manual", "apply": [1]} for i in range(1, 7)]}
        got = next_todos(daily, (2026, 12), dt.date(2027, 1, 1))
        self.assertEqual([x["title"] for x in got], ["할 일 1", "할 일 2", "할 일 3", "할 일 4"]); self.assertNotIn("apply", got[0])
        self.assertEqual(next_todos(daily, (2026, 11), dt.date(2027, 1, 1)), []); self.assertEqual(next_todos(None, (2026, 12), dt.date(2027, 1, 1)), [])
        r = self.rep(client={"name": "가게"}, settings={"margin": 25}, summary=["첫 줄"], next=got, autopilot=True)
        r["period"].update(since="2026-12-01", until="2026-12-31"); h = build_monthly_html(r, "https://x.kr")
        self.assertIn("다음 달에 먼저 할 일", h); self.assertEqual(h.count("자동 운영이 알아서"), 1); self.assertIn("4. 할 일 4", build_monthly_text(r, "https://x.kr"))
        self.assertNotIn("다음 달에 먼저", build_monthly_html({**r, "next": []}, "https://x.kr"))

    def test_mail_has_no_zero_sales_row(self):
        from mailer import build_monthly_html
        r = self.rep(client={"name": "가게"}, settings={"margin": 25}, summary=["첫 줄", "둘째 줄입니다"])
        r["period"].update(since="2026-12-01", until="2026-12-31"); h = build_monthly_html(r, "https://x.kr")
        self.assertNotIn("전환매출", h); self.assertNotIn("마진", h); self.assertIn("둘째 줄입니다", h); self.assertIn("400회", h)

    def test_website_customer_zero_month_and_profit(self):
        from monthly import month_lines
        web = self.rep(campaigns=[{"id": "cmp-a001-01-000000000000001", "cost": 200_000}])
        self.assertIn("전환 추적을 붙이면", month_lines(web, [])[-1])
        self.assertIn("스마트플레이스", month_lines(web, [], {"status": "platform"})[-1])
        zero = month_lines(self.rep(totals={"cost": 0, "clk": 0}, mode="profit"), ["광고비 0원 (ROAS 0%)."])
        self.assertEqual(zero[0], "12월에는 광고가 나가지 않았습니다. 전달에는 240,000원을 썼습니다."); self.assertNotIn("ROAS", "".join(zero))
        prof = month_lines(self.rep(mode="profit"), ["첫 줄", "이익 줄"])
        self.assertEqual((prof[0], prof[-1]), ("첫 줄", "이익 줄")); self.assertEqual(len(prof), 4)
        few = month_lines(self.rep(prevMonth={"days": 30, "cost": 100, "clk": 2}), [])
        self.assertNotIn("전달과", "".join(few))


class LowBalanceWordsTest(unittest.TestCase):
    def test_words(self):
        """'약 0.0일치' 대신 말로, 요약 맨 앞에도 충전 이야기."""
        from alerts import left_label
        from analyze import now_lines
        self.assertEqual([left_label(x) for x in (0, 0.4, 2.55)], ["거의 없음", "하루치도 안 남음", "약 2.5일치"])
        w = {"this": {"cost": 1000, "clk": 40}, "prev": {"cost": 1000, "clk": 40}}
        s = now_lines([{"type": "balance", "title": "충전금(비즈머니)이 바닥남, 잔액 0원", "detail": "충전하면 다시 나갑니다. 가장 많이 변한 캠페인: 'x'"}], w, ["광고비 5원."], 28)
        self.assertEqual(s[0], "충전금(비즈머니)이 바닥남, 잔액 0원. 충전하면 다시 나갑니다.")
        self.assertEqual(s[1], "최근 28일 광고비 5원."); self.assertIn("최근 7일", s[2])


# 아침 리포트는 naverads 폴더만 내려받음 (sparse-checkout). 영업 메일 폴더를 보는 시험은 전체를 받은 검사에서만 돎
HAS_OUTREACH = os.path.isdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "outreach"))


class HolidayTableTest(unittest.TestCase):
    """해마다 바뀌는 음력 명절 표와, 그 달력을 같이 쓰는 영업 메일 발송."""

    def test_lunar(self):
        import calendar_kr as c
        self.assertEqual(c.day_off("2028-01-28"), "설날")          # 2028년 설은 1월 27일 (중국은 26일)
        self.assertEqual(c.day_off("2028-01-25"), "")
        year = dt.date.today().year
        self.assertIn(year + 1, c.LUNAR, "내년 설날 · 부처님오신날 · 추석을 calendar_kr.LUNAR 에 추가하세요")

    @unittest.skipUnless(HAS_OUTREACH, "광고 폴더만 내려받은 실행 (아침 리포트)")
    def test_outreach_checkout(self):
        """발송 작업은 필요한 폴더만 내려받음. 달력 폴더가 빠지면 발송이 시작도 못 함."""
        y = open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".github", "workflows", "outreach.yml")).read()
        self.assertRegex(y, r"sparse-checkout: \|[^\n]*\n\s+outreach\n\s+naverads\n")

    @unittest.skipUnless(HAS_OUTREACH, "광고 폴더만 내려받은 실행 (아침 리포트)")
    def test_outreach_rests(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("outreach_send", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "outreach", "send.py"))
        m = importlib.util.module_from_spec(spec)
        sys.modules["outreach_send"] = m
        spec.loader.exec_module(m)
        for d in ("2027-01-01", "2027-02-08", "2027-02-09", "2027-03-01", "2027-05-03", "2027-09-14", "2027-09-16", "2027-01-02", "2026-11-27"):
            self.assertTrue(m.rest_day(dt.date.fromisoformat(d)), d)
        for d in ("2027-01-04", "2027-02-05", "2027-02-10", "2027-05-14"):
            self.assertEqual(m.rest_day(dt.date.fromisoformat(d)), "", d)

    @unittest.skipUnless(HAS_OUTREACH, "광고 폴더만 내려받은 실행 (아침 리포트)")
    def test_outreach_errors_hide_addresses(self):
        """메일 서버 오류 원문에는 받는 분 주소가 있음: 공개 기록에는 종류 · 번호 · 아는 말만. 주간 건강 점검이 찾는 말은 남음."""
        import importlib.util
        import smtplib
        spec = importlib.util.spec_from_file_location("outreach_send2", os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "outreach", "send.py"))
        m = importlib.util.module_from_spec(spec)
        sys.modules["outreach_send2"] = m
        spec.loader.exec_module(m)
        self.assertEqual(m.public_error(smtplib.SMTPDataError(454, b"4.7.1 <someone@shop.example>: Relay access denied")), "SMTPDataError 454 4.7.1 relay access denied")
        self.assertEqual(m.public_error(smtplib.SMTPRecipientsRefused({"someone@shop.example": (550, b"5.1.1 <someone@shop.example> User unknown")})),
                         "SMTPRecipientsRefused 550 5.1.1 user unknown")
        self.assertIn("sending limit exceeded", m.public_error(smtplib.SMTPDataError(550, b"5.4.5 Daily user sending limit exceeded. someone@shop.example")))
        self.assertEqual(m.public_error(TimeoutError("someone@shop.example")), "TimeoutError")
        src = Path(m.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(src, r"log\([^\n]*str\(e\)")


if __name__ == "__main__":
    unittest.main()


class AgencyKeyFromDashboardTest(unittest.TestCase):
    def test_agency_key_from_website_used_when_github_has_none(self):
        from accounts import load_accounts
        made = []

        class Fake:
            def __init__(self, k, s, m):
                made.append((k, m))
            def clients(self):
                return [{"id": "777", "name": "고객", "loginId": ""}]
        acc = load_accounts({}, make=Fake, extra=[{"agency": True, "customerId": "999", "apiKey": "AK", "secret": "SK"}])
        self.assertEqual(made, [("AK", "999")])
        self.assertEqual([c["id"] for c in acc.clients], ["777"])
        # GitHub 에 대행사 키가 있으면 그쪽이 우선 (기존 설정을 바꾸지 않음)
        made.clear()
        load_accounts({"NAVER_API_KEY": "GK", "NAVER_SECRET_KEY": "GS", "NAVER_CUSTOMER_ID": "111"}, make=Fake,
                      extra=[{"agency": True, "customerId": "999", "apiKey": "AK", "secret": "SK"}])
        self.assertEqual(made, [("GK", "111")])


class AiMarketingOpsTest(unittest.TestCase):
    """AI 마케팅 운영 1~5, AI 는 가짜로 바꿔 '우리 쪽 거르기 · 연결'만 확인."""

    def test_1_ai_keywords_kept_only_with_search_volume(self):
        import collect
        from unittest import mock
        items = [Item(id="k1", name="원목침대", level="keyword", adgroup="침대", adgroup_id="grp-1", campaign="c",
                      verdict="증액", profit=50000),
                 Item(id="k2", name="철제침대", level="keyword", adgroup="침대2", adgroup_id="grp-2", campaign="c",
                      verdict="중단 검토", profit=-9000)]

        class Api:
            def related_keywords(self, cid, hints):
                vol = {"원목침대퀸": ("1,200", "3,400"), "원목침대싱글": ("< 10", "< 10")}
                return [{"relKeyword": h, "monthlyPcQcCnt": vol[h][0], "monthlyMobileQcCnt": vol[h][1]} for h in hints if h in vol]
        sent = {}

        def fake(groups, existing, business=""):
            sent["groups"] = groups
            return [{"adgroupId": "grp-1", "keyword": "원목침대퀸"}, {"adgroupId": "grp-1", "keyword": "원목침대싱글"},
                    {"adgroupId": "grp-1", "keyword": "침대단점"}]
        with mock.patch.object(collect, "suggest_keywords", fake):
            out = collect.ai_keywords(Api(), "1", items, [], "샵", {"침대단점": {"intent": "info"}})
        self.assertEqual([g["adgroupId"] for g in sent["groups"]], ["grp-1"])       # 잘 되는 그룹만 AI 에 보냄
        self.assertEqual([(k["term"], k["source"]) for k in out], [("원목침대퀸", "ai")])  # 검색수 없는 것 · 정보 탐색은 버림
        self.assertGreater(out[0]["monthly"], 1000)

    def test_ai_keywords_use_naver_related_terms_without_profit(self):
        """전환 추적이 없어 이익이 0 이어도 클릭 많은 그룹을 고르고, 네이버 연관 검색어를 AI 에 보여 줌."""
        import collect
        from unittest import mock
        items = [Item(id="k1", name="강남피부과", level="keyword", adgroup="피부", adgroup_id="g-big", campaign="c",
                      verdict="유지", clk=300, cost=90000),
                 Item(id="k2", name="역삼피부과", level="keyword", adgroup="피부2", adgroup_id="g-small", campaign="c",
                      verdict="유지", clk=10, cost=3000)]
        calls = []

        class Api:
            def related_keywords(self, cid, hints):
                calls.append(list(hints))
                if hints == ["강남피부과"]:
                    return [{"relKeyword": "강남피부과추천", "monthlyPcQcCnt": "800", "monthlyMobileQcCnt": "2,200", "compIdx": "중간"},
                            {"relKeyword": "강남피부과", "monthlyPcQcCnt": "9000", "monthlyMobileQcCnt": "9000"},
                            {"relKeyword": "피부과알바", "monthlyPcQcCnt": "< 10", "monthlyMobileQcCnt": "< 10"}]
                return []
        sent = {}

        def fake(groups, existing, business=""):
            sent["groups"] = groups
            return [{"adgroupId": "g-big", "keyword": "강남피부과추천"}]
        with mock.patch.object(collect, "AI_KW_GROUPS", 1), mock.patch.object(collect, "suggest_keywords", fake):
            out = collect.ai_keywords(Api(), "1", items, [], "", {})
        self.assertEqual([g["adgroupId"] for g in sent["groups"]], ["g-big"])          # 클릭 많은 그룹
        self.assertEqual(sent["groups"][0]["네이버연관검색어"], [{"keyword": "강남피부과추천", "월검색수": 3000}])  # 등록된 것 · 검색 적은 것 뺌
        self.assertEqual(calls, [["강남피부과"]])                                       # 연관 검색어에서 고른 건 다시 안 물어봄
        self.assertEqual((out[0]["term"], out[0]["monthly"], out[0]["comp"]), ("강남피부과추천", 3000, "중간"))

    def test_comment_payload_has_setting_material(self):
        """AI 코멘트가 '무엇을 어떻게' 바꿀지 말할 재료, 데이터 충분도 · 점검표 할 일 · 비용 큰 키워드 · 후보 키워드."""
        import ai
        rep = {"mode": "efficiency", "period": {"days": 14}, "settings": {}, "breakEvenRoas": 3, "yesterday": {},
               "totals": {"clk": 120, "cost": 50000}, "byVerdict": {}, "lossCost": 0, "saving": 0,
               "items": [{"level": "keyword", "name": "꽃배달", "adgroup": "꽃", "cost": 40000, "clk": 80, "imp": 4000,
                          "rank": 1.2, "bid": 700, "suggestedBid": 500, "verdict": "감액", "note": "1위 유지 비용 큼"},
                         {"level": "keyword", "name": "꽃집", "adgroup": "꽃", "cost": 100, "clk": 1, "imp": 50, "verdict": "판단 보류"}],
               "setupPlan": {"items": [{"area": "예산", "status": "todo", "title": "하루 예산이 없는 캠페인", "action": "예산 잡기"},
                                       {"area": "x", "status": "ok", "title": "됨"}]},
               "positiveKeywords": [{"term": "꽃배달당일", "adgroup": "꽃", "monthly": 900, "source": "ai"}],
               "breakdown": {"device": [{"key": "PC", "cost": 10000, "clk": 20}]}}
        p = ai._payload(rep)
        self.assertEqual(p["데이터충분도"], {"기간일수": 14, "총클릭": 120, "판단된키워드수": 1, "판단보류키워드수": 1})
        self.assertEqual([r["title"] for r in p["세팅점검표_할일"]], ["하루 예산이 없는 캠페인"])
        top = p["광고비큰키워드"][0]
        self.assertEqual((top["키워드"], top["클릭률%"], top["클릭당비용"], top["제안입찰가"]), ("꽃배달", 2.0, 500, 500))
        self.assertEqual(p["새키워드후보"][0]["term"], "꽃배달당일")
        self.assertEqual(p["기기별"], [{"key": "PC", "cost": 10000, "clk": 20}])

    def test_ai_keyword_filter_drops_unknown_groups_and_existing(self):
        import ai
        from unittest import mock
        data = {"keywords": [{"adgroupId": "grp-1", "keyword": "원목 침대 퀸"}, {"adgroupId": "grp-x", "keyword": "남의그룹"},
                             {"adgroupId": "grp-1", "keyword": "원목침대"}]}
        with mock.patch.object(ai, "_ask_json", lambda *a, **k: data):
            got = ai.suggest_keywords([{"adgroupId": "grp-1"}], {"원목침대"})
        self.assertEqual(got, [{"adgroupId": "grp-1", "keyword": "원목침대퀸"}])

    def test_3_extension_ideas_respect_length_limits(self):
        import ai
        from unittest import mock
        data = {"groups": [{"adgroup": "침대", "promo": ["원목 그대로", "이건 너무 길어서 열네 글자를 넘는 홍보문구"],
                            "sublinks": ["신상품", "베스트상품모음"]}, {"adgroup": "모르는그룹", "promo": ["x"], "sublinks": []}]}
        with mock.patch.object(ai, "_ask_json", lambda *a, **k: data):
            got = ai.extension_ideas([{"adgroup": "침대", "headline": "h", "description": "d", "keywords": []}])
        self.assertEqual(got, [{"adgroup": "침대", "promo": ["원목 그대로"], "sublinks": ["신상품"]}])

    def test_extension_effect(self):
        # 단 날 앞뒤를 같은 길이로 비교 · 다른 그룹의 변화는 뺌 · 순위가 달라졌거나 적으면 단정하지 않음
        from optimize import _kst_day, extension_effect
        self.assertEqual(_kst_day("2026-12-23T23:10:00.000Z"), "2026-12-24")
        self.assertEqual(_kst_day(None), "")
        until = dt.date(2027, 1, 12)
        added = {"g": {"name": "침대", "days": {"홍보문구": "2026-12-24", "추가제목": "2026-12-24"}}, "c": {"name": "대조", "days": {}}}

        def run(before, after, c1=(10000, 200), ranks=(4, 4), end=until, wobble=0, first="2026-01-01"):
            calls = []

            class Api:
                def stats(self, cid, ids, a, b):
                    calls.append((a, b))
                    if a < first:
                        return {}
                    late = a >= "2026-12-25"
                    row = lambda t, r=0: {"impCnt": t[0], "clkCnt": t[1], "avgRnk": r}
                    # 과거: wobble 만큼 2주마다 오르내림
                    k = (dt.date(2026, 12, 25) - dt.date.fromisoformat(a)).days // 7 % 4 < 2
                    g = after if late else before if a >= "2026-12-10" else (before[0], before[1] + (wobble if k else 0))
                    return {"g": row(g, ranks[1 if late else 0]), "c": row(c1 if late else (10000, 200))}
            return extension_effect(Api(), "1", added, end), calls
        got, calls = run((10000, 150), (10000, 260))
        self.assertEqual(calls[:2], [("2026-12-10", "2026-12-23"), ("2026-12-25", "2027-01-07")])
        self.assertEqual((got[0]["verdict"], got[0]["days"], got[0]["kinds"]), ("up", 14, ["추가제목", "홍보문구"]))
        self.assertEqual(run((10000, 150), (10000, 260), c1=(10000, 350))[0][0]["verdict"], "unclear")   # 다들 올랐으면 확장소재 덕이 아님
        self.assertEqual(run((10000, 150), (10000, 260), wobble=120)[0][0]["verdict"], "unclear")        # 평소에도 그만큼 흔들리던 그룹
        self.assertEqual(run((10000, 150), (10000, 260), first="2026-12-01")[0][0]["verdict"], "unclear")   # 과거를 모르면 단정하지 않음
        self.assertEqual(run((10000, 260), (10000, 150))[0][0]["verdict"], "down")
        self.assertEqual(run((10000, 150), (10000, 260), ranks=(5, 3))[0][0]["verdict"], "rank")
        self.assertEqual(run((300, 4), (300, 9))[0][0]["verdict"], "few")
        self.assertEqual(run((1, 1), (1, 1), end=dt.date(2027, 1, 6))[0], [])                            # 2주가 안 됐으면 재지 않음

    def test_extension_ideas_only_what_is_missing(self):
        import ai
        from unittest import mock
        g = {"adgroup": "침대", "promo": ["원목 그대로"], "titles": ["원목 침대", "퀸 원목 침대", "침대 · 원목", "50% 할인 침대"],
             "extras": ["원목으로 만들어 침실에 두기 좋은 침대입니다.", "가" * 46], "sublinks": []}
        brief = {"adgroup": "침대", "headline": "원목 침대", "description": "퀸 사이즈", "keywords": []}
        with mock.patch.object(ai, "_ask_json", lambda *a, **k: {"groups": [g]}):
            some = ai.extension_ideas([{**brief, "missing": ["titles", "extras"]}])
            only = ai.extension_ideas([{**brief, "missing": ["promo"]}])
        self.assertEqual(some, [{"adgroup": "침대", "promo": [], "sublinks": [], "titles": ["퀸 원목 침대"], "extras": ["원목으로 만들어 침실에 두기 좋은 침대입니다."]}])
        self.assertEqual(only, [{"adgroup": "침대", "promo": ["원목 그대로"], "sublinks": []}])

    def test_rejected_promotion_counts_as_missing(self):
        # 반려된 홍보문구만 있는 그룹은 '홍보문구 없음': 새 초안을 만들 대상
        from types import SimpleNamespace
        import optimize
        items = [SimpleNamespace(adgroup_id="grp-1", adgroup="침대", level="keyword", cost=100)]
        for kind, status, want in (("PROMOTION", "REJECTED", ["침대"]), ("PROMOTION", "APPROVED", []), ("DESCRIPTION", "UNDER_REVIEW", []),
                                   ("DESCRIPTION", "REJECTED", ["침대"]), ("HEADLINE", "APPROVED", ["침대"])):
            info: dict = {}
            optimize.extension_audit(SimpleNamespace(ad_extensions=lambda c, g: [{"type": kind, "status": "PAUSED", "inspectStatus": status}]), "1", items, info)
            self.assertEqual(info["noPromo"], want, status)

    def test_refusals_stay_in_the_log_even_when_something_worked(self):
        import run
        from unittest import mock
        no = "네이버가 요청을 거절했습니다: Invalid ad extension type · 원목침대 는 안 됩니다. (코드 4003) 직접 등록해 주세요."
        self.assertEqual(run._public_reason(no), "네이버 거절: Invalid ad extension type (코드 4003)")      # 키워드가 섞일 수 있는 말은 공개 기록에 안 남김
        self.assertNotIn("원목", run._public_reason("네이버가 요청을 거절했습니다: 원목침대 중복. (코드 3)"))
        self.assertEqual(run._public_reason("한도 1,000원에 도달"), "한도 #원에 도달")

        class Dash:
            def call(self, m, path, *a):
                return {"ok": True, "done": [{"name": "새 문구"}], "skipped": [{"name": "g", "reason": no}]} if path.endswith("/copy") else {"ok": True, "done": [], "skipped": []}
        lines: list[str] = []
        with mock.patch.object(run, "log", lines.append):
            run.run_autopilot(Dash(), "1")
        self.assertTrue(any("거절:copy" in x and "4003" in x for x in lines), lines)

    def test_made_up_claims_never_reach_the_ad(self):
        # 사람 확인 없이 나가는 문구: 업체가 쓴 글에 없는 약속 · 숫자가 있으면 버림
        import ai
        from unittest import mock
        facts = ["원목 침대 10% 할인", "퀸 · 킹 사이즈, 무료배송"]
        for ok in ("원목 침대 할인 중", "10% 할인 원목침대", "무료 배송 퀸 침대", "아늑한 원목 침대", "2인용 원목 침대"):
            self.assertEqual(ai.made_up(ok, facts, ["2인용침대"]), [], ok)
        for bad in ("20% 할인", "최고의 침대", "판매 1위 침대", "무료 상담", "당일 출발", "최저가 침대", "정품 원목", "10만원 할인", "쿠폰 증정"):
            self.assertTrue(ai.made_up(bad, facts, ["2인용침대"]), bad)
        self.assertTrue(ai.made_up("특가 침대", ["원목 침대"], ["침대특가"]))       # 키워드에 있다고 사실은 아님
        data = {"groups": [{"adgroup": "침대", "promo": ["전 상품 50% 할인", "원목 · 퀸", "원목 그대로", "퀸 사이즈"], "sublinks": ["무료상담", "신상품"]}]}
        with mock.patch.object(ai, "_ask_json", lambda *a, **k: data):
            got = ai.extension_ideas([{"adgroup": "침대", "headline": "원목 침대", "description": "퀸 사이즈", "keywords": []}])
        self.assertEqual(got, [{"adgroup": "침대", "promo": ["원목 그대로", "퀸 사이즈"], "sublinks": ["신상품"]}])

    def test_4_weekly_memo_blocks_made_up_numbers(self):
        import ai
        from unittest import mock

        class Resp:
            def __init__(self, text): self.stop_reason, self.content = "end_turn", [type("B", (), {"type": "text", "text": text})()]
        replies = iter([Resp("1. 광고비 999,999원을 줄이세요"), Resp("1. 랜딩 페이지를 고치세요")])

        class Client:
            class beta:
                class messages:
                    @staticmethod
                    def create(**k): return next(replies)
        fake_mod = type("M", (), {"Anthropic": staticmethod(lambda: Client())})
        with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "x"}), mock.patch.dict(sys.modules, {"anthropic": fake_mod}):
            memo = ai.weekly_memo({"totals": {"cost": 120000}})
        self.assertEqual(memo, "1. 랜딩 페이지를 고치세요")                  # 데이터에 없는 숫자는 다시 쓰게 함

    def test_5_alert_causes_names_the_campaign(self):
        import collect

        class Api:
            def stats(self, cid, ids, since, until):
                if since == until:     # 어제
                    return {"cmp-1": {"salesAmt": 90000, "clkCnt": 150}, "cmp-2": {"salesAmt": 10000, "clkCnt": 20}}
                return {"cmp-1": {"salesAmt": 70000, "clkCnt": 140}, "cmp-2": {"salesAmt": 70000, "clkCnt": 140}}
        alerts = [{"level": "높음", "title": "어제 광고비가 평소의 5배", "detail": "확인해보세요."}]
        collect.alert_causes(Api(), "1", alerts, {"cmp-1": "침대", "cmp-2": "소파"}, dt.date(2026, 11, 29),
                             Settings(margin=25, vat=False), use_ai=False)
        self.assertIn("'침대' 어제 90,000원 (평소 하루 10,000원)", alerts[0]["detail"])
        self.assertEqual(alerts[0]["campaigns"][0]["캠페인"], "침대")


class ReportListPollTest(unittest.TestCase):
    def _api(self, list_reply):
        from naverads.naver_api import NaverAds
        api = NaverAds("k", "s", "0", min_interval=0)
        state = {"n": 0}
        calls = []
        def req(method, path, customer_id=None, params=None, body=None, retries=4):
            calls.append((method, path))
            if method == "POST":
                state["n"] += 1
                return {"reportJobId": state["n"]}
            if path == "/stat-reports":
                return list_reply(state["n"])
            if method == "GET":
                return {"reportJobId": int(path.rsplit("/", 1)[1]), "status": "BUILT", "downloadUrl": "u"}
            return None
        api.request = req
        api._download = lambda cid, url: [["row"]]
        return api, calls

    def test_one_list_call_instead_of_one_per_report(self):
        api, calls = self._api(lambda n: [{"reportJobId": i, "status": "BUILT", "downloadUrl": "u"} for i in range(1, n + 1)])
        got = api._run_report_jobs("9", [("AD_DETAIL", f"2026-12-{d:02d}") for d in range(1, 11)], 30)
        self.assertEqual(len(got), 10)
        self.assertEqual(sum(1 for m, p in calls if m == "GET" and p != "/stat-reports"), 0)

    def test_falls_back_when_list_is_useless(self):
        api, calls = self._api(lambda n: [])
        got = api._run_report_jobs("9", [("AD_DETAIL", f"2026-12-{d:02d}") for d in range(1, 11)], 30)
        self.assertEqual(len(got), 10)                       # 보고서를 잃지 않음


class LongTailMinClicksTest(unittest.TestCase):
    def _items(self, clicks):
        from analyze import Item
        return [Item(id=f"k{i}", name=f"키워드{i}", level="keyword", campaign="c", adgroup="g",
                     cost=c * 300.0, clk=float(c), imp=c * 20.0, conv=c / 20, sales=c / 20 * 40000)
                for i, c in enumerate(clicks)]

    def test_scattered_account_judges_from_20_clicks(self):
        from analyze import analyze, Settings
        res = analyze(self._items([25, 24, 22, 200]), Settings(margin=30, margin_confirmed=True))
        thin = [it for it in res["items"] if it.clk == 25][0]
        self.assertNotEqual(thin.verdict, "판단 보류")
        self.assertTrue(thin.extra.get("longTail"))

    def test_concentrated_account_keeps_30(self):
        from analyze import analyze, Settings
        res = analyze(self._items([25, 500, 600]), Settings(margin=30, margin_confirmed=True))
        self.assertFalse(any(it.extra.get("longTail") for it in res["items"]))

    def test_owner_setting_wins(self):
        from analyze import analyze, Settings
        res = analyze(self._items([25, 24, 22, 200]), Settings(margin=30, margin_confirmed=True, min_clicks=40))
        self.assertFalse(any(it.extra.get("longTail") for it in res["items"]))


class SimGateTest(unittest.TestCase):
    def test_flags_only_material_sure_losses(self):
        import sim_gate as G
        scen, m = next(iter(G.SCENARIOS)), next(iter(G.MARKETS))
        base = {scen: {m: {str(i): 1_000_000 for i in range(1, 9)}}}
        worse = {scen: {m: {str(i): 1_000_000 - 300_000 - i * 1000 for i in range(1, 9)}}}   # −30만 안팎
        tiny = {scen: {m: {str(i): 1_000_000 - 5_000 for i in range(1, 9)}}}                 # −0.5만
        self.assertEqual(G.compare(base, worse)[1], [f"{scen} {m}"])
        self.assertEqual(G.compare(base, tiny)[1], [])
        self.assertEqual(G.compare(base, base)[1], [])

    def test_baseline_covers_every_scenario(self):
        import json, sim_gate as G
        b = json.loads(G.BASELINE.read_text())
        for scen in G.SCENARIOS:
            for m in G.MARKETS:
                self.assertGreaterEqual(len(b[scen][m]), 3, (scen, m))


class RehearsalTest(unittest.TestCase):
    def test_picks_autopilot_clients_first_then_a_few_others(self):
        import rehearsal as R
        clients = [{"id": str(i), "name": "x", "loginId": ""} for i in range(6)]
        configs = {"0": {"managed": True}, "1": {"managed": True, "autopilot": True}, "2": {"managed": False, "autopilot": True},
                   "3": {"managed": True}, "4": {"managed": True}, "5": {"managed": True}}
        self.assertEqual([c["id"] for c in R.pick(clients, configs)], ["1", "0", "3"])   # 관리 안 하는 고객은 빼고, 자동 운영 먼저 + 2곳

    def test_skips_without_secrets(self):
        import rehearsal as R
        from unittest import mock
        with mock.patch.dict(os.environ, {"DASHBOARD_URL": "", "DASHBOARD_TOKEN": ""}):
            self.assertEqual(R.main(), 0)


class ShapeProbeSkipTest(unittest.TestCase):
    def test_probe_skipped_after_naver_rejects_breakdown(self):
        src = (Path(__file__).with_name("collect.py")).read_text()
        self.assertIn("if bdk in NaverAds.unsupported_breakdowns:", src)       # 거절된 나눔은 다시 묻지 않음


class ReportStoreTest(unittest.TestCase):
    def setUp(self):
        import naver_api as N
        N.REPORT_STORE.clear()

    def test_sealed_file_roundtrip_and_wrong_key(self):
        import tempfile, os, datetime as dt, naver_api as N
        N.REPORT_STORE.update({"9|AD_DETAIL|2026-11-01": [["a", "b"]], "9|AD_DETAIL|2026-01-01": [["old"]]})
        p = os.path.join(tempfile.mkdtemp(), "s.bin")
        self.assertEqual(N.save_report_store(p, "열쇠", dt.date(2026, 12, 21)), 1)   # 75일보다 오래된 날은 버림
        blob = open(p, "rb").read()
        self.assertNotIn(b"AD_DETAIL", blob)                                         # 암호화돼 있어 그대로 못 읽음
        N.REPORT_STORE.clear()
        self.assertEqual(N.load_report_store(p, "다른 열쇠"), 0)
        self.assertEqual(N.load_report_store(p, "열쇠"), 1)
        self.assertEqual(N.REPORT_STORE["9|AD_DETAIL|2026-11-01"], [["a", "b"]])

    def test_old_days_come_from_store_recent_days_are_fetched(self):
        import naver_api as N
        api = N.NaverAds("k", "s", "0", min_interval=0)
        old, new = "2020-01-01", "2999-01-01"
        N.REPORT_STORE[N._store_key("9", "AD_DETAIL", old)] = [["kept"]]
        asked = []
        api._run_report_jobs_net = lambda cid, wanted, wait: asked.append(list(wanted)) or {w: [["net"]] for w in wanted}
        got = api._run_report_jobs("9", [("AD_DETAIL", old), ("AD_DETAIL", new)], 30)
        self.assertEqual(asked, [[("AD_DETAIL", new)]])                               # 보관함에 있는 날은 다시 신청 안 함
        self.assertEqual(got[("AD_DETAIL", old)], [["kept"]])
        self.assertNotIn(N._store_key("9", "AD_DETAIL", new), N.REPORT_STORE)        # 최근 날은 보관하지 않음
        api._run_report_jobs("9", [("AD_DETAIL", "2020-01-02")], 30)
        self.assertIn(N._store_key("9", "AD_DETAIL", "2020-01-02"), N.REPORT_STORE)   # 지난날 새로 받은 것은 보관


class VaultTest(unittest.TestCase):
    """실행 사이에 넘기는 파일은 잠가서 저장, 못 열면 처음처럼. 공개 기록에는 고객 숫자 · 문구를 남기지 않음."""

    def setUp(self):
        import tempfile
        self.dir = Path(tempfile.mkdtemp())
        p = mock.patch.dict(os.environ, {"DASHBOARD_TOKEN": "열쇠"})
        p.start()
        self.addCleanup(p.stop)

    def test_states(self):
        import vault
        f = self.dir / "x.json"
        self.assertEqual(vault.read(f, "a"), (None, "new"))
        self.assertTrue(vault.write(f, {"값": 12345}, "a"))
        self.assertNotIn(b"12345", f.read_bytes())
        self.assertEqual(vault.read(f, "a"), ({"값": 12345}, "ok"))
        self.assertEqual(vault.read(f, "b"), (None, "bad"))                       # 파일 종류마다 열쇠가 다름
        blob = bytearray(f.read_bytes())
        blob[-1] ^= 1
        f.write_bytes(bytes(blob))
        self.assertEqual(vault.read(f, "a"), (None, "bad"))                       # 누가 고친 파일
        for junk in (b"", b"{broken", b"zzz"):
            f.write_bytes(junk)
            self.assertEqual(vault.read(f, "a"), (None, "bad"))

    def test_old_plain_file_is_locked_or_removed(self):
        import vault
        f = self.dir / "x.json"
        f.write_text('{"1": 2}')
        vault.relock(f, "a")
        self.assertFalse(f.read_bytes().startswith(b"{"))
        self.assertEqual(vault.read(f, "a"), ({"1": 2}, "ok"))
        f.write_text('{"1": 2}')
        with mock.patch.dict(os.environ, {"DASHBOARD_TOKEN": ""}):
            self.assertFalse(vault.write(f, {"1": 2}, "a"))
        self.assertFalse(f.exists())                                              # 열쇠가 없으면 잠기지 않은 채 다시 올라가지 않음

    def watch_run(self, state: bytes) -> list[str]:
        import watch
        sent: list[str] = []

        class D:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, c, *_a, **_k):
                return {"clients": {"111": {"enabled": True, "email": "a@b.c", "token": "t", "name": "샵"}}}

        class M:
            def __init__(self, *a): pass
            def send(self, msg, to): sent.append(to[0])
            def close(self): pass

        class Now(dt.datetime):
            @classmethod
            def now(cls, tz=None): return dt.datetime(2026, 11, 30, 15, 10, tzinfo=tz)
        f = self.dir / "s.json"
        f.write_bytes(state)
        env = {"NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1", "DASHBOARD_URL": "u",
               "SMTP_USER": "u", "SMTP_PASS": "p", "REPORT_TO": "me@x.com", "WATCH_STATE": str(f)}
        with mock.patch.dict(os.environ, env), mock.patch.object(watch, "NaverAds", lambda *a, **k: WatchTest().api(40000, 10)), \
                mock.patch.object(watch, "Dashboard", D), mock.patch.object(watch, "Mailer", M), \
                mock.patch.object(watch.dt, "datetime", Now), mock.patch("builtins.print"):
            watch.main()
            watch.main()
        self.assertNotIn(b"111", f.read_bytes())                                  # 고객 번호가 캐시에 그대로 남지 않음
        return sent

    def test_unreadable_alert_record_never_mails_the_client_twice(self):
        self.assertEqual(self.watch_run(b"NRS1" + b"x" * 80), ["me@x.com"])       # 누구에게 보냈는지 모르면 고객에겐 안 보냄
        old = json.dumps({"2026-11-30": ["111:spike", "111:spike:client"]}).encode()
        self.assertEqual(self.watch_run(old), [])                                 # 잠그기 전 기록은 그대로 이어받아 다시 안 보냄

    def test_result_file_keeps_details_for_the_mail_only(self):
        import contextlib
        import run
        line, secret = "1번째: 대시보드 갱신", "⛔ 자동 브레이크: 어제 98765원"
        f = self.dir / "ads-summary-0.txt"
        run.write_summary_file(str(f), f"{line} · {secret}", line)
        self.assertNotIn(b"98765", f.read_bytes())
        mails = []

        class M:
            def __init__(self, *a): pass
            def send(self, msg, to): mails.append(msg.get_body(("plain",)).get_content())
            def close(self): pass
        out = io.StringIO()
        env = {"MODE": "send", "REPORT_TO": "me@x.com", "SMTP_USER": "u", "SMTP_PASS": "p", "SHARDS": "1", "DASHBOARD_URL": ""}
        with mock.patch.dict(os.environ, env), mock.patch.object(run, "Mailer", M), contextlib.redirect_stdout(out):
            run.summarize(str(self.dir))
        self.assertIn(secret, mails[0])
        self.assertIn(line, out.getvalue())
        self.assertNotIn("98765", out.getvalue())
        with mock.patch.dict(os.environ, {**env, "DASHBOARD_TOKEN": "다른 열쇠", "MODE": "test"}), contextlib.redirect_stdout(out):
            run.summarize(str(self.dir))
        self.assertIn("묶음 1 의 결과 파일을 열지 못했습니다", out.getvalue())

    def test_public_texts(self):
        import rehearsal
        import run
        import vault
        self.assertEqual(run.public_parts("메일 1통 · 알림톡 안 보냄(번호 (없음) 1) · 월간 보고서 저장", "⛔ 자동 브레이크: 9원"),
                         ("메일 1통 · 알림톡 안 보냄 · 월간 보고서 저장", "⛔ 자동 브레이크로 멈춤"))
        self.assertEqual(run._public_reason("'원목 침대' 문구가 이미 있음, 1,200원"), "'…' 문구가 이미 있음, #원")
        self.assertEqual(rehearsal.told({"why": ["“특가 침대” 중복"], "error": None, "shape": "x"}, "why", "error"), "'…' 중복")
        try:
            raise RuntimeError("고객 1234 오류")
        except RuntimeError as e:
            self.assertRegex(vault.public_trace(e), r"^오류로 멈춤: RuntimeError \(test_naverads\.py:\d+\)$")


class BaselineContractTest(unittest.TestCase):
    """홈페이지 ads.js 의 baselineFromReport 조건과 같은지 (값을 바꾸면 두 곳을 같이 고치라는 알림)."""
    def test_same_numbers_as_site(self):
        import analyze as A
        self.assertEqual((A.SITE_BASELINE_MIN_COST, A.SITE_BASELINE_MIN_CONV, A.BASELINE_MIN, A.BASELINE_MAX), (100_000, 5, 100.0, 1500.0))

    def test_every_profit_report_without_margin_can_get_a_site_baseline(self):
        # 마진을 모르는 계정이 '이익' 리포트를 내면 홈페이지가 반드시 기준선을 잡을 수 있어야 함 (아니면 자동 운영이 멈춤)
        from analyze import analyze
        import itertools
        for cost, conv, roas in itertools.product((50_000, 150_000), (2, 6), (50, 300, 3000)):
            items = [Item(id=f"k{i}", name=f"키워드{i}", level="keyword", campaign="c", adgroup="g", cost=cost / 4,
                          clk=50.0, imp=900.0, conv=conv / 4, sales=cost / 4 * roas / 100) for i in range(4)]
            s = Settings.from_dict({"margin": 25})
            s.margin_confirmed = False
            res = analyze(items, s)
            if res["mode"] == "profit":
                site_ok = cost >= 100_000 and conv >= 5 and 100 <= roas <= 1500
                self.assertTrue(site_ok, (cost, conv, roas))


class NoBaselineModeTest(unittest.TestCase):
    def _items(self, sales):
        return [Item(id=f"k{i}", name=f"키워드{i}", level="keyword", campaign="c", adgroup="g",
                     cost=15000.0, clk=40.0, imp=800.0, conv=1.0, sales=sales) for i in range(8)]

    def test_unknown_margin_and_low_roas_stays_efficiency(self):
        from analyze import analyze
        s = Settings.from_dict({"margin": 25})
        s.margin_confirmed = False                                     # 마진을 모르고 기준선도 아직 없음
        res = analyze(self._items(5000.0), s)                          # ROAS 33%
        self.assertEqual(res["mode"], "efficiency")
        self.assertTrue(all(it.extra.get("noBaseline") for it in res["items"]))

    def test_profit_when_margin_known_or_baseline_possible(self):
        from analyze import analyze
        self.assertEqual(analyze(self._items(5000.0), Settings.from_dict({"margin": 25}))["mode"], "profit")   # 마진을 앎
        s = Settings.from_dict({"margin": 25})
        s.margin_confirmed = False
        self.assertEqual(analyze(self._items(30000.0), s)["mode"], "profit")                                    # ROAS 200% · 12만원 · 8건, 기준선 가능


class SoldKeepTest(unittest.TestCase):
    """효율 기준이어도 전환이 잡히면: 값을 하는 키워드는 안 내리고, '전환 추적 없음'이라고 말하지 않음 (12-22 한 고객)."""
    def _items(self, sales, n=8):
        base = [Item(id=f"nkw-{i}", name=f"키워드{i}", level="keyword", campaign="c", adgroup="g", adgroup_id="grp-1",
                     cost=10000.0, clk=100.0, imp=2000.0) for i in range(n)]
        pricey = Item(id="nkw-x", name="비싼클릭", level="keyword", campaign="c", adgroup="g", adgroup_id="grp-1",
                      cost=40000.0, clk=100.0, imp=8000.0, conv=3.0 if sales else 0.0, sales=float(sales), bid=500)
        return base + [pricey]

    def _run(self, sales):
        import analyze as A
        s = Settings.from_dict({"margin": 25})
        s.margin_confirmed = False
        with unittest.mock.patch.object(A, "PROFIT_MIN_CONV", 5), unittest.mock.patch.object(A, "PROFIT_MIN_KEYWORDS", 1):
            res = A.analyze(self._items(sales), s)
        return s, res, next(i for i in res["items"] if i.id == "nkw-x")

    def test_worth_it_is_kept_but_barely_sold_is_cut(self):
        self.assertEqual(self._run(0)[2].verdict, "감액")            # 안 팔림
        self.assertEqual(self._run(30000)[2].verdict, "감액")        # 팔렸지만 광고비만 못함: 보호하지 않음
        _, res, x = self._run(600000)
        self.assertEqual(res["mode"], "efficiency")
        self.assertEqual(x.verdict, "유지")
        self.assertIn("전환 3건", x.note)

    def test_intent_and_bid_estimate_respect_sales(self):
        from analyze import apply_intent
        from optimize import efficiency_bids
        s, res, x = self._run(600000)
        apply_intent(res["items"], {"비싼클릭": 5}, s)
        self.assertEqual(x.verdict, "유지")

        class Api:
            def performance(self, cid, kid, bids, dev):
                return [{"bid": b, "clicks": 100 + n, "cost": 10000 * (n + 1)} for n, b in enumerate(sorted(bids))]
        efficiency_bids(Api(), "1", res["items"], s, [])
        self.assertEqual(x.verdict, "유지")
        x.extra.pop("soldKeep")
        efficiency_bids(Api(), "1", res["items"], s, [])
        self.assertEqual(x.verdict, "감액")                           # 표시가 없으면 원래대로 내림

    def test_words(self):
        from analyze import eff_tracked, rule_summary
        s, res, _ = self._run(600000)
        self.assertEqual(res["effReason"], "fewConv")
        self.assertTrue(eff_tracked(res))
        text = " ".join(rule_summary(res, s)) + " ".join(i.note for i in res["items"])
        self.assertNotIn("전환 추적이 없", text)
        self.assertNotIn("설정되어 있지 않아", text)
        s, res, _ = self._run(0)
        self.assertEqual(res["effReason"], "noTracking")
        self.assertFalse(eff_tracked(res))
        self.assertIn("전환 추적", " ".join(rule_summary(res, s)))
        self.assertFalse(eff_tracked({"mode": "efficiency"}))         # 옛 리포트


class SimSearchTest(unittest.TestCase):
    def test_candidates_move_current_values_one_step(self):
        import analyze as A, sim_search as SS
        cs = SS.candidates()
        self.assertGreaterEqual(len(cs), 10)
        self.assertTrue(all(len(c) == 1 for c in cs))
        for c in cs:
            (k, v), = c.items()
            cur = getattr(A.Settings(), k[2:]) if k.startswith("s_") else getattr(A, k)
            self.assertNotEqual(v, cur)

    def test_override_runs_and_restores(self):
        import analyze as A, sim_gate as G
        before = A.TARGET_CPC_SHARE
        scen, m = next(iter(G.SCENARIOS)), next(iter(G.MARKETS))
        G._one((scen, m, 1, {"TARGET_CPC_SHARE": 0.5, "s_min_clicks": 25}))
        self.assertEqual(A.TARGET_CPC_SHARE, before)
        self.assertEqual(A.Settings.from_dict({}).min_clicks, A.Settings().min_clicks)


class TopCallsTest(unittest.TestCase):
    def test_top_three(self):
        from naverads.run import top_calls
        self.assertEqual(top_calls({"stats": 300, "keywords": 40, "stat-reports": 200, "ads": 5}),
                         " · 많이 부른 곳 stats 300 · stat-reports 200 · keywords 40")
        self.assertEqual(top_calls({}), "")


class IdleReportTest(unittest.TestCase):
    def test_idle_account_asks_naver_nothing(self):
        from naverads.naver_api import NaverAds
        api = NaverAds("k", "s", "0", min_interval=0)
        api._run_report_jobs = lambda *a, **k: self.fail("노출 없는 계정인데 보고서를 등록함")
        api.mark_reports_empty("9", {"EXPKEYWORD": ["2026-12-19", "2026-12-18"]})
        self.assertEqual(api.stat_reports("9", "EXPKEYWORD", ["2026-12-19", "2026-12-18"]), {"2026-12-19": [], "2026-12-18": []})
        got = []
        api._run_report_jobs = lambda cid, wanted, wait: got.append(wanted) or {}
        api.stat_reports("9", "EXPKEYWORD", ["2026-12-17"])          # 표시하지 않은 날은 그대로 물음
        self.assertEqual(got, [[("EXPKEYWORD", "2026-12-17")]])


class ReportPollTest(unittest.TestCase):
    def test_polls_slower_after_a_minute(self):
        from naverads.naver_api import report_poll_s
        self.assertEqual(report_poll_s(0), 5.0)
        self.assertEqual(report_poll_s(59), 5.0)
        self.assertEqual(report_poll_s(61), 10.0)


class ElapsedLabelTest(unittest.TestCase):
    def test_reads_like_speech(self):
        from naverads.run import elapsed_label
        self.assertEqual(elapsed_label(45), "45초")
        self.assertEqual(elapsed_label(180), "3분")
        self.assertEqual(elapsed_label(3900), "1시간 5분")
        self.assertEqual(elapsed_label(-3), "0초")


class ShardTest(unittest.TestCase):
    def test_shards_cover_everyone_once_and_stay_stable(self):
        from run import pick_shard, shard_of
        clients = [{"id": str(i)} for i in (5, 100, 12, 7, 3001, 44, 9)]
        parts = [pick_shard(clients, i, 3) for i in range(3)]
        ids = sorted(c["id"] for p in parts for c in p)
        self.assertEqual(ids, sorted(c["id"] for c in clients))          # 빠짐도 겹침도 없음
        self.assertEqual({c["id"] for c in pick_shard(list(reversed(clients)), 1, 3)}, {c["id"] for c in parts[1]})
        # 다른 고객이 빠지거나 더해져도 이 고객의 묶음은 그대로 (07:20 / 08:20 사이에 고객을 켜고 꺼도 겹치지 않음)
        where = lambda cl, cid: next(i for i in range(3) if any(c["id"] == cid for c in pick_shard(cl, i, 3)))
        before = {c["id"]: where(clients, c["id"]) for c in clients}
        fewer = [c for c in clients if c["id"] != "12"] + [{"id": "8"}]
        self.assertTrue(all(where(fewer, c["id"]) == before[c["id"]] for c in fewer if c["id"] in before))
        self.assertEqual(shard_of({"SHARD": "2", "SHARDS": "4"}), (2, 4))
        self.assertEqual(shard_of({"SHARD": "9", "SHARDS": "4"}), (0, 1))   # 잘못된 값 → 나누지 않음
        self.assertEqual(shard_of({}), (0, 1))
        self.assertEqual(pick_shard(clients, 0, 1), clients)

    def test_summarize_joins_shard_results(self):
        import tempfile
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest import mock
        from run import summarize
        with tempfile.TemporaryDirectory() as d:
            Path(d, "a").mkdir(); Path(d, "b").mkdir()
            Path(d, "a", "ads-summary-0.txt").write_text("묶음 1/2, 3곳")
            Path(d, "b", "ads-summary-1.txt").write_text("묶음 2/2, 2곳")
            buf = StringIO()
            with redirect_stdout(buf), mock.patch.dict(os.environ, {"MODE": "test", "REPORT_TO": ""}):
                summarize(d)
        self.assertIn("묶음 1/2", buf.getvalue())
        self.assertIn("묶음 2/2", buf.getvalue())


class PulseTest(unittest.TestCase):
    def run_summary(self, reply):
        import tempfile
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest import mock
        import run
        with tempfile.TemporaryDirectory() as d:
            Path(d, "ads-summary-0.txt").write_text("묶음 1/1, 3곳")
            buf = StringIO()
            with redirect_stdout(buf), mock.patch.object(run.Dashboard, "call", side_effect=reply), \
                    mock.patch.dict(os.environ, {"MODE": "test", "REPORT_TO": "", "SHARDS": "1", "DASHBOARD_URL": "https://x.test", "DASHBOARD_TOKEN": "t"}):
                run.summarize(d)
        return buf.getvalue()

    def test_summary_tells_silent_features_every_morning(self):
        """12-25: 이 줄을 넣는 수정이 실패했는데 모르고 '매일 기록한다'고 알림 → 실제로 찍히는지 시험으로 지킴"""
        out = self.run_summary([{"pulse": {"clients": 9, "dead": ["새 문구"], "list": [{"name": "새 문구", "n": 0, "of": 1}, {"name": "진단", "n": 9, "of": 9}]}}])
        self.assertIn("작동 점검 (업체 9곳): ⚠ 한 곳도 안 나옴: 새 문구", out)
        self.assertIn("진단 9/9", out)
        self.assertIn("한 곳에서도 결과가 안 나온 기능: 새 문구", out)
        ok = self.run_summary([{"pulse": {"clients": 9, "dead": [], "list": []}}])
        self.assertIn("조용히 멈춘 기능 없음", ok)
        self.assertNotIn("결과가 안 나온 기능", ok)
        self.assertNotIn("사라", ok)
        part = self.run_summary([{"pulse": {"clients": 9, "dead": [], "list": [], "dropped": [{"name": "계절 흐름", "usual": 8, "left": 4}]}}])
        self.assertIn("⚠ 일부 업체에서 사라짐: 계절 흐름 8곳 → 4곳", part)
        self.assertIn("일부 업체에서 사라진 기능: 계절 흐름 8곳 → 4곳", part)
        bad = self.run_summary(OSError("x"))
        self.assertIn("작동 점검 실패 (OSError)", bad)
        self.assertIn("묶음 1/1", bad)            # 점검이 실패해도 결과는 그대로

    def test_workflow_gives_the_summary_step_its_token(self):
        y = (Path(__file__).parent.parent / ".github/workflows/naver-ads-report.yml")
        if y.exists():
            step = y.read_text().split("결과 메일 한 통", 1)[1].split("run: python", 1)[0]
            self.assertIn("DASHBOARD_TOKEN", step)


class AutopilotHeldTest(unittest.TestCase):
    def test_guard_held_actions_are_reported(self):
        from run import run_autopilot

        class Dash:
            def call(self, method, path, body=None):
                if path.endswith("/bids"):
                    return {"ok": True, "done": [{"name": "a"}],
                            "skipped": [{"name": "b", "reason": "증가 한도", "guard": True}, {"name": "c", "reason": "7일"}]}
                return {"ok": True, "done": []}
        line = run_autopilot(Dash(), "1")
        self.assertIn("입찰가 조정 1개", line)
        self.assertIn("한도에 걸려 멈춘 조치 1개", line)

        class OnlyHeld:
            def call(self, method, path, body=None):
                return {"ok": True, "done": [], "skipped": [{"name": "b", "guard": True}]} if path.endswith("/budget") else {"ok": True, "done": []}
        self.assertIn("멈춘 조치 1개", run_autopilot(OnlyHeld(), "1"))


class IndependentReviewFixesTest(unittest.TestCase):
    def test_revoked_agency_key_does_not_stop_clients_with_own_keys(self):
        from naver_api import NaverAdsError
        from accounts import load_accounts

        class Fake:
            def __init__(self, k, s, m): self.k = k
            def clients(self):
                if self.k == "AGENCY":
                    raise NaverAdsError(401, "denied")
                return []
        env = {"NAVER_API_KEY": "AGENCY", "NAVER_SECRET_KEY": "S", "NAVER_CUSTOMER_ID": "999"}
        acc = load_accounts(env, make=Fake, extra=[{"customerId": "777", "name": "자기키", "apiKey": "OWN-KEY-1", "secret": "OWN-SEC-1"}])
        self.assertEqual([c["id"] for c in acc.clients], ["777"])
        self.assertTrue(any("고객별 키가 있는 곳만" in n for n in acc.notes))
        with self.assertRaises(NaverAdsError):                 # 고객별 키도 없으면 그대로 멈춤
            load_accounts(env, make=Fake)

    def test_failure_counted_not_by_text(self):
        src = Path(__file__).with_name("run.py").read_text()
        self.assertIn("if targets and (failed or failed_partial):", src)   # 한 곳이라도 실패하면 예비 실행이 그 고객만 다시
        self.assertNotIn('all("실패" in r for r in results)', src)


class StickyControlAndSentTest(unittest.TestCase):
    def test_control_tag_only_on_recommended_and_stable(self):
        from optimize import assign_experiment
        items = [Item(id=f"nkw-{i}", name=str(i), level="keyword", verdict="감액" if i < 12 else "유지") for i in range(20)]
        assign_experiment(items, "c1")
        self.assertTrue(all("experiment" not in it.extra for it in items[12:]))       # 추천 대상이 아닌 키워드엔 표시 안 함
        again = [Item(id=f"nkw-{i}", name=str(i), level="keyword", verdict="증액") for i in range(12)]
        assign_experiment(again, "c1")
        self.assertEqual([i.extra["experiment"] for i in items[:12]], [i.extra["experiment"] for i in again])   # 같은 키워드는 같은 쪽

    def test_run_skips_clients_already_sent_today(self):
        src = Path(__file__).with_name("run.py").read_text()
        self.assertIn('conf.get("sentOn") == today.isoformat()', src)
        self.assertIn("mark_sent_safely(dash, client[\"id\"], today.isoformat())", src)


class ThirdReviewFixesTest(unittest.TestCase):
    def _summ(self, files: dict, result: str):
        import tempfile
        from contextlib import redirect_stdout
        from io import StringIO
        from unittest import mock
        from run import summarize
        with tempfile.TemporaryDirectory() as d:
            for name, text in files.items():
                Path(d, name).write_text(text)
            buf = StringIO()
            with redirect_stdout(buf), mock.patch.dict(os.environ, {"MODE": "test", "REPORT_TO": "", "SHARDS": "4", "REPORT_RESULT": result}):
                summarize(d)
        return buf.getvalue()

    def test_missing_shard_is_reported(self):
        out = self._summ({"ads-summary-0.txt": "묶음 1/4, 3곳", "ads-summary-1.txt": "묶음 2/4, 2곳"}, "failure")
        self.assertIn("묶음 3, 4 의 결과가 없습니다", out)
        self.assertIn("모을 결과가 없습니다", self._summ({}, "skipped"))   # 점검(check) 등으로 묶음이 아예 안 돈 경우는 메일 없이

    def test_backup_run_with_everything_sent_sends_no_mail(self):
        files = {f"ads-summary-{i}.txt": f"묶음 {i + 1}/4, 오늘은 이미 보냄 (예약 실행이 건너뜀)" for i in range(4)}
        self.assertNotIn("묶음 1/4", self._summ(files, "success"))

    def test_partial_failure_exit_does_not_send_crash_mail(self):
        src = Path(__file__).with_name("run.py").read_text()
        self.assertIn("sys.exit(PARTIAL_EXIT)", src)
        self.assertIn("e.code not in (0, None, PARTIAL_EXIT)", src)
        self.assertIn('conf.get("autopilot") and not force', src)   # 다시 보내기는 메일만, 계정은 또 안 바꿈

    def test_guard_held_counted_once_per_item(self):
        from run import run_autopilot

        class Dash:
            def call(self, method, path, body=None):
                if path.endswith("/bids"):
                    return {"ok": True, "done": [{"name": "x"}], "remaining": 3,
                            "skipped": [{"name": "같은것", "guard": True}]}
                return {"ok": True, "done": []}
        self.assertIn("멈춘 조치 1개", run_autopilot(Dash(), "1"))   # 6번 불러도 같은 항목은 1개

    def test_conv_fallback_flag(self):
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(margin=25), dt.date(2026, 11, 30))
        self.assertIn(rep["convBasis"].get("fallback", ""), ("", "failed", "nodata"))


class ClientTimeBudgetTest(unittest.TestCase):
    def test_no_more_calls_after_deadline(self):
        from naver_api import NaverAdsError
        import time as _t
        calls = []

        def opener(req, timeout):
            calls.append(req.full_url)
            raise AssertionError("부르면 안 됨")
        api = NaverAds("K", "S", "1", min_interval=0, opener=opener)
        api.deadline = _t.time() - 1
        with self.assertRaises(NaverAdsError) as cm:
            api.campaigns("1")
        self.assertEqual(cm.exception.status, 0)
        self.assertEqual(calls, [])                 # 시간이 다 된 계정은 네이버를 더 부르지 않고 바로 다음 고객으로
        api.deadline = None
        self.assertIn("CLIENT_BUDGET_S", Path(__file__).with_name("run.py").read_text())


class FederationTest(unittest.TestCase):
    """AI 연결, 키 없이 GitHub 출입증(ID 페더레이션)으로."""

    FED = {"ANTHROPIC_FEDERATION_RULE_ID": "fdrl_x", "ANTHROPIC_ORGANIZATION_ID": "00000000-0000-0000-0000-000000000000",
           "ACTIONS_ID_TOKEN_REQUEST_URL": "https://gh.example/token?x=1", "ACTIONS_ID_TOKEN_REQUEST_TOKEN": "t",
           "ANTHROPIC_API_KEY": ""}

    def setUp(self):
        import ai
        ai._fed_client = None

    def test_1_ready_without_key(self):
        import ai
        with mock.patch.dict(os.environ, self.FED):
            self.assertTrue(ai.federation_ready())
            self.assertTrue(ai.ai_ready())
        half = dict(self.FED, ANTHROPIC_ORGANIZATION_ID="")
        with mock.patch.dict(os.environ, half):
            self.assertFalse(ai.ai_ready())

    def test_2_fresh_github_token_each_exchange(self):
        """GitHub 출입증은 한 번만 쓸 수 있으므로 교환할 때마다 새로 받아야 합니다."""
        import ai
        seen = []

        class R:
            def __init__(self, req): seen.append(req)
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, *a): return json.dumps({"value": f"jwt{len(seen)}"}).encode()

        with mock.patch.dict(os.environ, self.FED), mock.patch("urllib.request.urlopen", lambda req, timeout: R(req)):
            self.assertEqual(ai.github_identity_token(), "jwt1")
            self.assertEqual(ai.github_identity_token(), "jwt2")
        self.assertIn("&audience=https%3A%2F%2Fapi.anthropic.com", seen[0].full_url)
        self.assertEqual(seen[0].get_header("Authorization"), "Bearer t")

    def test_3_client_uses_federation_and_key_wins(self):
        import ai
        made = []
        fake = types.SimpleNamespace(
            Anthropic=lambda **kw: made.append(kw) or object(),
            WorkloadIdentityCredentials=lambda **kw: ("creds", kw))
        with mock.patch.dict(os.environ, self.FED), mock.patch.dict(sys.modules, {"anthropic": fake}):
            c1, c2 = ai.client(), ai.client()
            self.assertIs(c1, c2)                      # 한 번 만든 연결을 다시 씀 (SDK 가 만료 전에 알아서 갱신)
            creds = made[0]["credentials"]
            self.assertEqual(creds[1]["federation_rule_id"], "fdrl_x")
            self.assertIs(creds[1]["identity_token_provider"], ai.github_identity_token)
            self.assertIsNone(creds[1]["workspace_id"])
        made.clear()
        ai._fed_client = None
        with mock.patch.dict(os.environ, dict(self.FED, ANTHROPIC_API_KEY="sk")), \
                mock.patch.dict(sys.modules, {"anthropic": fake}):
            ai.client()
            self.assertEqual(made, [{}])               # 키가 있으면 키

    def test_4_check_explains_half_setup(self):
        from check import FAIL, WARN, check_ai
        env = {"ANTHROPIC_FEDERATION_RULE_ID": "fdrl_x", "ANTHROPIC_ORGANIZATION_ID": "", "ANTHROPIC_API_KEY": ""}
        with mock.patch.dict(os.environ, env):
            rows = check_ai(env)
        self.assertEqual(rows[0][0], FAIL)
        self.assertIn("ANTHROPIC_ORGANIZATION_ID", rows[0][2])
        empty = {k: "" for k in env}
        with mock.patch.dict(os.environ, empty):
            self.assertEqual(check_ai(empty)[0][0], WARN)


class ManualClientTest(unittest.TestCase):
    """홈페이지 '고객 추가'로 넣은(네이버 목록에 없는) 광고 계정도 발송을 켜면 대행사 키로 처리."""

    def test_manual_enabled_client_runs_with_agency_key(self):
        import run
        puts = []

        class FakeDash:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, clients, *_a, **_k):
                return {"added": 0, "clients": {"1248759": {"enabled": True, "email": "", "token": "tok", "name": "직접추가",
                                                             "frequency": "daily", "margin": 25},
                                                 "555": {"enabled": False, "token": "t2"}}}
            def put_report(self, cid, rep): puts.append(cid)
            def put_monthly(self, *a): pass
            def mark_sent(self, *a): pass
            def __getattr__(self, n): return lambda *a, **k: {}

        class FakeMailer:
            def __init__(self, *a): pass
            def send(self, *a): pass
            def close(self): pass

        envs = {"MODE": "send", "NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1",
                "DASHBOARD_URL": "u", "DASHBOARD_TOKEN": "t", "SMTP_USER": "u", "SMTP_PASS": "p",
                "REPORT_TO": "", "MONTH": "", "MONTHLY": "", "ONLY": "", "ANTHROPIC_API_KEY": "", "SHARDS": "", "SHARD": ""}
        with mock.patch.dict("os.environ", envs), mock.patch.object(run, "NaverAds", lambda *a, **k: FakeAPI()), \
                mock.patch.object(run, "dashboard_accounts", lambda *a, **k: ([], "")), \
                mock.patch.object(run, "Dashboard", FakeDash), mock.patch.object(run, "Mailer", FakeMailer), \
                mock.patch.object(run.time, "sleep", lambda s: None), mock.patch("builtins.print"):
            try:
                run.main()
            except SystemExit:
                pass
        self.assertIn("1248759", puts)
        self.assertNotIn("555", puts)


class SimTuneTest(unittest.TestCase):
    """과거 데이터 시뮬레이션 학습: 지난 10주 실제 숫자로 기준을 시험해 고름 (보지 않은 최근 2주에서도 나아야)."""

    def _api(self, n=30, roas=3.2):
        class Api:
            calls = 0
            def stats(self, cid, ids, since, until, **k):
                Api.calls += 1
                return {i: {"impCnt": 1000, "clkCnt": 50, "salesAmt": 10000, "ccnt": 3, "convAmt": 10000 * roas} for i in ids}
        return Api()

    def _items(self, n=30):
        from analyze import Item
        return [Item(id=f"k{i}", name=f"키워드{i}", level="keyword", campaign="c", adgroup="g") for i in range(n)]

    def test_learns_stricter_stop_line_when_weak_keywords_keep_losing(self):
        from optimize import sim_tune
        api = self._api()
        out = sim_tune(api, "1", self._items(), Settings(margin=25), dt.date(2026, 12, 7))
        self.assertEqual(api.calls, 5)                               # 14일 × 5 기간
        self.assertGreaterEqual(out["judged"], 20)
        self.assertGreater(out["best"]["downRatio"], 0.7)           # 손익분기 80% 키워드가 계속 손해 → 중단선을 올림
        # 손익분기 80% 키워드를 실제로 '중단'으로 바꾸는 가장 가까운 기준 (0.75 로는 판정이 안 바뀜)
        self.assertEqual(out["suggest"], {"upRatio": 1.3, "downRatio": 0.85})
        self.assertIn("시뮬레이션", out["summary"])

    def test_does_not_drift_to_aggressive_raise_when_efficiency_is_moderate(self):
        """효율이 손익분기의 1.2배인 키워드: 지금은 '유지'. 증액선을 낮춰 '증액'으로 바꾸면 수확 체감으로 손해 → 증액선을 안 낮춤."""
        from optimize import _sim_gain
        s = Settings(margin=25)
        mid = evaluate(Item(id="k", name="k", level="keyword", clk=50, cost=10000, sales=48000), s)   # 손익분기의 1.2배
        strong = evaluate(Item(id="k", name="k", level="keyword", clk=50, cost=10000, sales=64000), s)  # 1.6배
        self.assertLess(_sim_gain("증액", mid, 0.2), 0)          # 더 써도 늘어나는 몫은 덜 효율적 → 손해
        self.assertGreater(_sim_gain("증액", strong, 0.2), 0)
        self.assertGreater(_sim_gain("감액", mid, 0.2), 0)       # 같은 이유로 조금 줄이면 이득

    def test_backtest_reuses_prefetched_periods(self):
        from optimize import backtest, fetch_periods
        api = self._api()
        items = self._items()
        st = fetch_periods(api, "1", items, dt.date(2026, 12, 7))
        n = api.calls
        bt = backtest(api, "1", items, Settings(margin=25), dt.date(2026, 12, 7), stats=st)
        self.assertEqual(api.calls, n)                              # 같은 기간을 다시 부르지 않음
        self.assertEqual(bt["stopPrecision"], None if not bt["windows"][0]["stop"]["n"] else bt["stopPrecision"])

    def test_keeps_settings_when_too_little_data(self):
        from optimize import sim_tune
        out = sim_tune(self._api(), "1", self._items(5), Settings(margin=25), dt.date(2026, 12, 7))
        self.assertIsNone(out["suggest"])

    def test_apply_respects_action_based_tuning(self):
        import run
        saved = []
        dash = types.SimpleNamespace(put_tuning=lambda cid, t: saved.append(t))
        sim = {"suggest": {"upRatio": 1.3, "downRatio": 0.75}, "judged": 90, "best": {"gain": 1}}
        conf = {"tuning": {}}
        self.assertTrue(run.apply_sim_tune(dash, "1", conf, sim))
        self.assertEqual(saved[-1]["downRatio"], 0.75)
        self.assertEqual(saved[-1]["basis"]["source"], "sim")
        self.assertEqual(saved[-1]["step"], 0.2)                    # 홈페이지가 요구하는 세 값이 다 있음
        # 실제 조치 결과로 다듬은 기준이 있으면 시뮬레이션이 덮어쓰지 않음
        conf2 = {"tuning": {"downRatio": 0.6, "basis": {"scope": "이 고객사", "n": 9}}}
        self.assertFalse(run.apply_sim_tune(dash, "1", conf2, sim))
        self.assertEqual(len(saved), 1)


class NothingEnabledTest(unittest.TestCase):
    def test_no_enabled_accounts_is_not_an_error(self):
        from accounts import nothing_enabled
        self.assertTrue(nothing_enabled({}, [], ""))
        self.assertFalse(nothing_enabled({}, [], "홈페이지에 저장한 계정 키를 못 가져옴 (HTTP 401)"))   # 연결 실패는 오류
        self.assertFalse(nothing_enabled({"NAVER_API_KEY": "k"}, [], ""))
        self.assertFalse(nothing_enabled({}, [{"customerId": "1"}], ""))

    def test_http_status_in_note(self):
        import urllib.error
        from accounts import dashboard_accounts
        def boom(*a, **k):
            raise urllib.error.HTTPError("u", 401, "x", {}, None)
        with mock.patch("urllib.request.urlopen", boom):
            _, note = dashboard_accounts({"DASHBOARD_URL": "https://s", "DASHBOARD_TOKEN": "t"})
        self.assertIn("HTTP 401", note)
        self.assertIn("새로 발급", note)


class TestModeAllClientsTest(unittest.TestCase):
    """시험 실행은 발송 꺼진 고객도 처리 (메일은 REPORT_TO 로만), 실제 발송(send)은 켠 고객만."""

    def _run(self, mode):
        import run
        puts, mails, urls = [], [], []

        class FakeDash:
            url = "https://site"
            def __init__(self, *a): pass
            def sync_clients(self, clients, *_a, **_k):
                return {"added": 0, "clients": {"111": {"enabled": False, "email": "boss@x.kr", "token": "t", "margin": 25},
                                                 "222": {"enabled": False, "email": "", "token": "t2", "margin": 25, "name": "직접"}}}
            def put_report(self, cid, rep): puts.append(cid)
            def __getattr__(self, n): return lambda *a, **k: {}

        class FakeMailer:
            def __init__(self, *a): pass
            def send(self, msg, to): mails.append(to)
            def close(self): pass

        def fake_web(env=None, everyone=False):
            urls.append(everyone)
            return [], ""
        envs = {"MODE": mode, "NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "1", "DASHBOARD_URL": "u",
                "DASHBOARD_TOKEN": "t", "SMTP_USER": "u", "SMTP_PASS": "p", "REPORT_TO": "me@ur.kr"}
        with mock.patch.dict(os.environ, envs), mock.patch.object(run, "NaverAds", lambda *a, **k: FakeAPI()), \
                mock.patch.object(run, "dashboard_accounts", fake_web), mock.patch.object(run, "Dashboard", FakeDash), \
                mock.patch.object(run, "Mailer", FakeMailer), mock.patch.object(run.time, "sleep", lambda s: None), mock.patch("builtins.print"):
            try:
                run.main()
            except SystemExit:
                pass
        return puts, mails, urls

    def test_test_mode_covers_disabled_clients_mail_only_to_operator(self):
        puts, mails, urls = self._run("test")
        self.assertEqual(sorted(puts), ["111", "222"])
        self.assertTrue(mails and all(m == ["me@ur.kr"] for m in mails))
        self.assertEqual(urls, [True])

    def test_send_mode_only_enabled(self):
        puts, mails, urls = self._run("send")
        self.assertEqual(puts, [])
        self.assertEqual(urls, [False])


class StatsSkipUnsupportedTest(unittest.TestCase):
    """성과 조회를 지원하지 않는 대상이 하나 섞이면 네이버가 요청 전체를 400(11001)으로 거절 → 그 대상만 빼고 계속."""

    def _api(self, bad=("cmp-bad",), all_bad=False):
        from naver_api import NaverAds, NaverAdsError
        api = NaverAds("k", "s", "1")
        calls = []
        def fake(cid, **p):
            ids = p["ids"].split(",")
            calls.append(ids)
            if all_bad or any(i in bad for i in ids):
                raise NaverAdsError(400, '{"code":11001,"title":"x"}', "GET /stats")
            return {"data": [{"id": i, "clkCnt": 1} for i in ids]}
        api._stats_call = fake
        return api, calls

    def test_skips_only_the_bad_id_and_remembers(self):
        api, calls = self._api()
        ids = [f"cmp-{i}" for i in range(6)] + ["cmp-bad"]
        out = api.stats("1", ids, "2026-11-01", "2026-11-14")
        self.assertEqual(sorted(out), sorted(ids[:-1]))
        self.assertEqual(api.bad_stat_ids, {("", "cmp-bad")})
        n = len(calls)
        api.stats("1", ids, "2026-11-15", "2026-11-28")            # 다음 조회는 빼고 한 번에
        self.assertEqual(len(calls), n + 1)
        self.assertNotIn("cmp-bad", calls[-1])

    def test_bad_id_does_not_turn_off_conv_amt(self):
        from naver_api import NaverAds, NaverAdsError
        api = NaverAds("k", "s", "1")
        def get(path, cid, **p):
            if "cmp-bad" in p["ids"]:
                raise NaverAdsError(400, '{"code":11001}', "GET /stats")
            return {"data": [{"id": i} for i in p["ids"].split(",")]}
        api.get = get
        api.stats("1", ["cmp-1", "cmp-bad"], "2026-11-01", "2026-11-14")
        self.assertFalse(api.no_conv_amt)                  # 대상 탓 400 으로 전환매출을 끄지 않음

    def test_other_400_not_bisected(self):
        from naver_api import NaverAdsError
        api, calls = self._api(all_bad=True)
        def fake(cid, **p):
            calls.append(1)
            raise NaverAdsError(400, '{"code":11002}', "GET /stats")
        api._stats_call = fake
        with self.assertRaises(NaverAdsError):
            api.stats("1", [f"c{i}" for i in range(100)], "2026-11-01", "2026-11-14")
        self.assertEqual(len(calls), 1)                      # 요청 자체 문제면 나눠 묻지 않음

    def test_request_problem_still_raises(self):
        from naver_api import NaverAdsError
        api, _ = self._api(all_bad=True)
        with self.assertRaises(NaverAdsError):
            api.stats("1", ["cmp-1", "cmp-2"], "2026-11-01", "2026-11-14")


class PlainTextTest(unittest.TestCase):
    def test_markdown_symbols_removed(self):
        from ai import plain_text
        src = "- **판단 한계:** 전환 추적이 없습니다.\n## 요약\n* __단체 예약__ 캠페인은 `136원`\n- 클릭 *많음*"
        out = plain_text(src)
        self.assertNotIn("*", out)
        self.assertNotIn("#", out)
        self.assertNotIn("`", out)
        self.assertNotIn("__", out)
        self.assertIn("- 판단 한계: 전환 추적이 없습니다.", out)
        self.assertIn("- 단체 예약 캠페인은 136원", out)

    def test_mail_strips_old_comments_too(self):
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        self.assertNotIn("**", build_html(rep, "https://x", ["- **굵게** 쓴 글"]))
        self.assertNotIn("**", build_text(rep, "https://x", ["- **굵게** 쓴 글"]))


class SetupPlanTest(unittest.TestCase):
    def test_scorecard_in_daily_report_with_local_items(self):
        rep = build_report(FakeAPI(), {"id": "1", "name": "나무만화 이대점"}, Settings(), dt.date(2026, 11, 30))
        p = rep["setupPlan"]
        self.assertTrue(p["local"])
        areas = {i["area"]: i for i in p["items"]}
        self.assertIn("지역", areas)                                   # 매장형만
        self.assertEqual(areas["확장소재"]["status"], "todo")
        self.assertIn("전화번호", areas["확장소재"]["action"])           # 매장형 확장소재 안내
        self.assertEqual(p["items"][0]["status"], "todo")              # 고칠 것부터
        self.assertLessEqual(p["score"], p["total"])

    def test_efficiency_mode_puts_tracking_first(self):
        from setup_plan import setup_plan, is_local
        p = setup_plan({"mode": "efficiency", "client": {"name": "온라인몰"}, "insights": [], "breakdown": {}})
        self.assertEqual(p["items"][0]["area"], "전환 추적")
        self.assertFalse(p["local"])
        self.assertTrue(is_local("가나원 제주중문점"))
        self.assertTrue(is_local("법무법인 가나"))


class ProbeShapeTest(unittest.TestCase):
    def test_shape_keeps_keys_and_codes_but_no_values(self):
        from probe import shape
        sh = shape({"name": "나무만화 이대점", "phone": "01012345678", "adgroupType": "WEB_SITE", "status": "ELIGIBLE",
                    "pcNetworkBidWeight": 100, "brand": "NIKE", "url": "https://shop.kr",
                    "targets": [{"targetTp": "TIME_WEEKLY_TARGET", "target": {"mon": [1, 0]}}]})
        txt = json.dumps(sh, ensure_ascii=False)
        for secret in ("나무만화", "01012345678", "NIKE", "shop.kr"):
            self.assertNotIn(secret, txt)
        self.assertIn("CODE:WEB_SITE", txt)
        self.assertIn("CODE:TIME_WEEKLY_TARGET", txt)
        self.assertIn("pcNetworkBidWeight", txt)


class SetupDraftTest(unittest.TestCase):
    class Api:
        def related_keywords(self, cid, hints):
            return [{"relKeyword": "이대만화카페", "monthlyPcQcCnt": 120, "monthlyMobileQcCnt": 880, "compIdx": "중간"},
                    {"relKeyword": "만화카페", "monthlyPcQcCnt": 2000, "monthlyMobileQcCnt": 9000, "compIdx": "높음"},
                    {"relKeyword": "강아지분양", "monthlyPcQcCnt": 500, "monthlyMobileQcCnt": 500, "compIdx": "높음"},
                    {"relKeyword": "이대카페", "monthlyPcQcCnt": 5, "monthlyMobileQcCnt": 10, "compIdx": "낮음"}]
        def position_bids_kw(self, cid, t):
            return {k: 900 for k in t}

    def test_draft_filters_groups_and_fits_budget(self):
        from plan_setup import build_setup_draft
        d = build_setup_draft(self.Api(), "1", {"business": "만화카페", "region": "이대", "budget": 200}, {"만화카페"})
        kws = [k["keyword"] for g in d["groups"] for k in g["keywords"]]
        self.assertEqual(kws, ["이대만화카페"])                 # 엉뚱한 말 · 검색 적은 말 · 이미 있는 말은 뺌
        self.assertLess(d["groups"][0]["keywords"][0]["bid"], 900)   # 하루 예산에 맞춰 입찰가를 낮춤
        self.assertTrue(d["groups"][0]["keywords"][0]["local"])

    def test_no_business_no_draft(self):
        from plan_setup import build_setup_draft
        self.assertIsNone(build_setup_draft(self.Api(), "1", {"business": ""}, set()))


class NumcheckKoreanTest(unittest.TestCase):
    def test_compound_amounts_and_derived_values_pass_invented_fail(self):
        from numcheck import unknown_numbers
        data = {"cost": 148170, "clk": 2694, "imp": 53028, "daily": [{"cost": 5000}, {"cost": 11000}], "camp": {"cost": 11167, "clk": 82}}
        ok = "클릭률은 약 5%, 클릭 한 번에 약 55원, 클릭당 약 136원, 하루 5천~1만 1천 원대."
        self.assertEqual(unknown_numbers(ok, data), [])
        self.assertEqual(unknown_numbers("지어낸 999,999원", data), ["999,999원"])

    def test_invented_counts_fail(self):
        """'문의 47건'처럼 원 · % 가 없는 숫자는 지어내도 통과했음 (12-31)."""
        from numcheck import unknown_numbers
        data = {"기간": {"days": 30}, "합계": {"clk": 2694, "imp": 53028, "leads": 12, "cost": 470000}, "일별": [{"clk": 40, "cost": 47}, {"clk": 61, "cost": 88}, {"clk": 38, "cost": 1200}]}
        ok = ("클릭 2,694번, 약 2,700번, 노출 5만 3천 회, 문의 12건, 하루 평균 클릭 90번, 최근 이틀 클릭 99번, 어제보다 23번 적습니다. "
              "클릭 30번이 모이면 판단합니다. 전환 50건 이상이면 좋습니다. 주 2회 확인, 10번째 줄, 15회차, 문의 1건.")
        self.assertEqual(unknown_numbers(ok, data), [])
        self.assertEqual(unknown_numbers("문의가 47건, 클릭이 1,200번, 방문 88명입니다. 문의 13건", data), ["47건", "1,200번", "88명", "13건"])
        self.assertEqual(unknown_numbers("문의 40건", data), ["40건"], "클릭 수를 문의 수로 잘못 쓴 것도 걸림")

    def test_month_report_wording(self):
        """구글 · 메타 월간 자료(영어 칸 이름)에서도 맞는 말은 통과, 지어낸 말은 걸림."""
        from numcheck import unknown_numbers
        data = {"period": {"days": 31}, "totals": {"cost": 900000, "imp": 60000, "clk": 3100, "conv": 155}, "prevMonth": {"days": 30, "cost": 800000, "imp": 50000, "clk": 2700, "conv": 90}}
        ok = ("하루 평균 클릭은 100번, 지난달 하루 평균 클릭은 90번입니다. 클릭이 지난달보다 400번, 구매가 65건 늘었습니다. "
              "광고를 누른 100명 중 5명이 샀습니다. 광고가 100번 보이면 5번 누릅니다.")
        self.assertEqual(unknown_numbers(ok, data), [])
        self.assertEqual(unknown_numbers("누른 100명 중 23명이 샀습니다. 클릭이 600번 늘었습니다. 구매 88건", data), ["100명 중 23명", "600번", "88건"])

    def test_our_own_summary_passes(self):
        """규칙으로 쓴 요약(모든 숫자가 진짜)이 걸리면 검사가 너무 까다로운 것."""
        from numcheck import unknown_numbers
        import ai
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        self.assertEqual(unknown_numbers("\n".join(map(str, rep.get("summary") or [])), ai._payload(rep)), [])

    def test_comment_kept_without_unverified_lines(self):
        import ai
        calls = []
        class Resp:
            stop_reason = "end_turn"
            def __init__(self, t): self.content = [types.SimpleNamespace(type="text", text=t)]
        text = "- 광고비 148,170원\n- 클릭 2,694번\n- 노출 53,028번\n- 지어낸 999,999원"
        fake = types.SimpleNamespace(beta=types.SimpleNamespace(messages=types.SimpleNamespace(
            create=lambda **k: calls.append(1) or Resp(text))))
        rep = {"totals": {"cost": 148170, "clk": 2694, "imp": 53028}}
        with mock.patch.object(ai, "ai_ready", lambda: True), mock.patch.object(ai, "client", lambda: fake), \
                mock.patch.object(ai, "_payload", lambda r: r), mock.patch("builtins.print"):
            out = ai.write_comment(rep)
        self.assertEqual(len(calls), 2)
        self.assertIn("148,170원", out)
        self.assertNotIn("999,999", out)


class EfficiencyGroupBaselineTest(unittest.TestCase):
    def test_generic_keywords_compared_within_their_group_not_against_cheap_brand(self):
        from analyze import judge_efficiency
        s = Settings(min_clicks=10)
        def kw(i, g, clk, imp, cost):
            return Item(id=f"k{i}", name=f"k{i}", level="keyword", adgroup_id=g, clk=clk, imp=imp, cost=cost)
        brand = [kw(i, "brand", 200, 2000, 200 * 50) for i in range(3)]                # 클릭당 50원
        generic = [kw(10, "gen", 50, 2000, 50 * 400), kw(11, "gen", 50, 2000, 50 * 420), kw(12, "gen", 50, 2100, 50 * 900)]
        judge_efficiency(brand + generic, s)
        v = {it.id: it.verdict for it in brand + generic}
        self.assertEqual(v["k10"], "유지")               # 계정 평균(싼 브랜드 포함)으로는 '비쌈'이지만 같은 그룹 안에서는 보통
        self.assertEqual(v["k12"], "감액")               # 같은 그룹 평균보다 1.5배 넘게 비싸고 클릭률도 낮음
        self.assertIn("같은 그룹", generic[2].note)


class IntentScoreTest(unittest.TestCase):
    def test_low_intent_cut_high_intent_protected(self):
        from analyze import apply_intent, judge_efficiency
        s = Settings(min_clicks=10)
        a = Item(id="a", name="만화카페뜻", level="keyword", adgroup_id="g", clk=50, imp=1000, cost=50 * 250)
        b = Item(id="b", name="이대만화카페", level="keyword", adgroup_id="g", clk=50, imp=3000, cost=50 * 400)
        c = Item(id="c", name="만화카페", level="keyword", adgroup_id="g", clk=50, imp=1500, cost=50 * 120)
        judge_efficiency([a, b, c], s)
        self.assertEqual(b.verdict, "감액")                       # 효율만 보면 비싼 클릭
        out = apply_intent([a, b, c], {"만화카페뜻": 10, "이대만화카페": 92, "만화카페": 55}, s)
        self.assertEqual(a.verdict, "감액")                       # 의도 약함 → 감액
        self.assertEqual(b.verdict, "유지")                       # 의도 강함 → 비싸도 지킴
        self.assertEqual(c.verdict, "유지")
        self.assertEqual(out["scored"], 3)
        self.assertGreater(out["lowShare"], 0)
        self.assertEqual(b.to_dict().get("intent"), 92)

    def test_high_intent_cut_is_halved_when_bid_known(self):
        from analyze import apply_intent, judge_efficiency
        s = Settings(min_clicks=10)
        b = Item(id="b", name="이대만화카페", level="keyword", adgroup_id="g", clk=50, imp=3000, cost=50 * 400, bid=1000)
        others = [Item(id=x, name=x, level="keyword", adgroup_id="g", clk=50, imp=1500, cost=50 * 120) for x in ("x", "y")]
        judge_efficiency([b, *others], s)
        self.assertEqual(b.verdict, "감액")
        apply_intent([b, *others], {"이대만화카페": 92}, s)
        self.assertEqual(b.verdict, "감액")                       # 의도 강함 → 줄이되 폭은 절반 (−20% → −10%)
        self.assertEqual(b.suggested_bid, 900)
        b2 = Item(id="b", name="이대만화카페", level="keyword", adgroup_id="g", clk=50, imp=3000, cost=50 * 400, bid=1000)
        b2.verdict, b2.suggested_bid = "감액", 600                # 가성비 입찰가가 600원을 권했으면 → 800원
        apply_intent([b2], {"이대만화카페": 92}, s)
        self.assertEqual(b2.suggested_bid, 800)

    def test_setup_plan_flags_low_intent_spend(self):
        from setup_plan import setup_plan
        p = setup_plan({"mode": "efficiency", "client": {"name": "샵"}, "insights": [], "breakdown": {},
                        "intent": {"scored": 10, "lowShare": 0.3}})
        row = next(i for i in p["items"] if i["area"] == "검색 의도")
        self.assertEqual(row["status"], "todo")
        self.assertIn("30%", row["title"])


class IndustrySeedTest(unittest.TestCase):
    def test_new_client_starts_from_peer_median(self):
        from industry import category, industry_seeds
        self.assertEqual(category("나무만화 이대점", "만화카페"), "카페·디저트")
        self.assertEqual(category("법무법인 가나 경매"), "법률·전문")
        sim = lambda u, d: {"upRatio": u, "downRatio": d, "step": 0.2, "basis": {"source": "sim"}}
        cfg = {"1": {"name": "A카페", "tuning": sim(1.4, 0.75), "enabled": True},
               "2": {"name": "B카페", "tuning": sim(1.2, 0.85), "enabled": True},
               "3": {"name": "C카페", "tuning": None, "enabled": True},
               "4": {"name": "D골프", "tuning": None, "enabled": True}}
        seeds = industry_seeds(cfg)
        self.assertEqual(set(seeds), {"3"})                         # 같은 업종 2곳 이상일 때만, 골프는 없음
        self.assertEqual(seeds["3"]["upRatio"], 1.3)
        self.assertEqual(seeds["3"]["basis"]["source"], "industry")

    def test_sim_can_replace_industry_seed(self):
        import run
        saved = []
        dash = types.SimpleNamespace(put_tuning=lambda cid, t: saved.append(t))
        conf = {"tuning": {"upRatio": 1.3, "downRatio": 0.7, "step": 0.2, "basis": {"source": "industry"}}}
        self.assertTrue(run.apply_sim_tune(dash, "1", conf, {"suggest": {"upRatio": 1.4, "downRatio": 0.7}, "judged": 50}))


class DemandForecastTest(unittest.TestCase):
    """네이버 데이터랩 검색 수요: 키워드 하나씩, 지난 2년이 같은 쪽일 때만, 튀는 숫자는 거름."""
    DAY = dt.date(2026, 12, 2)                                             # 수요일, 끝난 주는 11-29(일)까지
    ENV = {"NAVER_DATALAB_ID": "hid-1234", "NAVER_DATALAB_SECRET": "hsec-5678", "NAVER_DATALAB_HUB": "1"}

    @staticmethod
    def weeks(last=1.0, before=1.0, base=50.0):
        """112주. last · before: 1년 전 · 2년 전 이맘때 다음 4주의 배수."""
        v = [base] * 112
        for back, x in ((52, last), (104, before)):
            for k in range(112 - back, 116 - back):
                v[k] = base * x
        return v

    def opener(self, table, seen=None):
        first = dt.date(2026, 11, 29) - dt.timedelta(days=112 * 7 - 1)

        def call(req, timeout=0):
            body = json.loads(req.data.decode())
            if seen is not None:
                seen.append({"url": req.full_url, "headers": {k.lower(): v for k, v in req.header_items()}, "body": body})
            res = mock.MagicMock()
            res.__enter__.return_value.read.return_value = json.dumps({"results": [
                {"title": g["groupName"], "data": [{"period": (first + dt.timedelta(weeks=n)).isoformat(), "ratio": v}
                                                   for n, v in enumerate(table[g["keywords"][0]]) if v > 0]}
                for g in body["keywordGroups"]]}).encode()
            return res
        return call

    def ask(self, table, items, env=None):
        from demand import demand_for
        with mock.patch.dict(os.environ, env or self.ENV):
            return demand_for({"items": [{"level": "keyword", **i} for i in items]}, self.DAY, self.opener(table))

    def test_each_keyword_on_its_own_and_weighted_by_cost(self):
        d = self.ask({"우산": self.weeks(1.5, 1.4), "부채": self.weeks(0.6, 0.5)}, [{"name": "우산", "cost": 300}, {"name": "부채", "cost": 100}])
        by = {r["name"]: r for r in d["keywords"]}
        self.assertEqual(by["우산"]["next4"], 0.4)                          # 두 해 중 작은 쪽
        self.assertEqual(by["부채"]["next4"], -0.4)
        self.assertEqual(d["next4"], 0.2)                                  # (0.4×300 - 0.4×100) ÷ 400
        self.assertIn("늘 키워드: '우산' +40%", d["advice"]); self.assertIn("줄 키워드: '부채' -40%", d["advice"])
        self.assertNotIn("\u2014", d["advice"])

    def test_one_year_only_is_not_a_season(self):
        d = self.ask({"a": self.weeks(1.8, 0.9)}, [{"name": "a", "cost": 1}])
        self.assertEqual(d["next4"], 0.0); self.assertNotIn("advice", d)

    def test_spikes_shaky_and_empty_are_held_and_never_widen_the_limit(self):
        import random
        r = random.Random(7)
        shaky = [r.choice([1, 2, 3, 6]) * x for x in self.weeks(1.5, 1.5, 1.0)]
        empty = [0.0] * 60 + [50.0] * 52                                   # 2년 전 자료 없음
        d = self.ask({"뜀": self.weeks(4, 4), "적음": shaky, "빔": empty, "정상": self.weeks(1.5, 1.5)},
                     [{"name": "뜀", "cost": 30}, {"name": "적음", "cost": 30}, {"name": "빔", "cost": 30}, {"name": "정상", "cost": 10}])
        held = {x["name"]: x.get("held") for x in d["keywords"]}
        self.assertEqual(held, {"뜀": "갑자기 뜀", "적음": "검색이 적어 흔들림", "빔": "자료 부족", "정상": None})
        self.assertIsNone(d["next4"]); self.assertEqual(d["cover"], 0.1)    # 믿을 만한 몫이 절반이 안 됨 → 한도에 안 씀
        self.assertIn("'정상' +50%", d["advice"])                           # 키워드 안내는 함

    def test_brand_left_out_and_same_keyword_merged(self):
        seen, table = [], {f"k{n}": self.weeks() for n in range(12)}
        from demand import demand_for
        items = [{"level": "keyword", "name": f"k{n}", "cost": 100 - n} for n in range(12)]
        items += [{"level": "keyword", "name": "우리가게", "cost": 999, "brand": True}, {"level": "keyword", "name": "k11", "cost": 500},
                  {"level": "product", "name": "상품", "cost": 999}, {"level": "keyword", "name": "안씀", "cost": 0}]
        with mock.patch.dict(os.environ, self.ENV):
            d = demand_for({"items": items}, self.DAY, self.opener(table, seen))
        self.assertEqual([len(x["body"]["keywordGroups"]) for x in seen], [5, 5])          # 한 번에 5개까지
        self.assertEqual([r["name"] for r in d["keywords"]], ["k11"] + [f"k{n}" for n in range(9)])

    def test_unfinished_week_left_out_and_days_line_up(self):
        from demand import fetch_series
        for day in (dt.date(2026, 11, 30), dt.date(2026, 12, 2), dt.date(2026, 12, 6)):   # 월 · 수 · 일
            seen = []
            with mock.patch.dict(os.environ, self.ENV):
                got = fetch_series(["a"], day, self.opener({"a": [0.0] * 111 + [42.5]}, seen))
            self.assertEqual(seen[0]["body"]["endDate"], "2026-11-29"); self.assertEqual(seen[0]["body"]["timeUnit"], "week")
            self.assertEqual(dt.date.fromisoformat(seen[0]["body"]["startDate"]).weekday(), 0)
            self.assertEqual(got["a"][-2:], [0.0, 42.5]); self.assertEqual(len(got["a"]), 112)

    def test_no_key_no_call(self):
        from demand import fetch_series, demand_for
        with mock.patch.dict(os.environ, {"NAVER_DATALAB_ID": "", "NAVER_DATALAB_SECRET": ""}):
            self.assertEqual(fetch_series(["a"], self.DAY, opener=lambda *a, **k: 1 / 0), {})
            self.assertIsNone(demand_for({"items": [{"level": "keyword", "name": "a", "cost": 1}]}, self.DAY, lambda *a, **k: 1 / 0))
        with mock.patch.dict(os.environ, self.ENV):
            self.assertIsNone(demand_for({"items": []}, self.DAY, lambda *a, **k: 1 / 0))

    def test_new_and_old_key_use_their_own_address(self):
        from demand import fetch_series
        seen = []
        with mock.patch.dict(os.environ, self.ENV):
            fetch_series(["a"], self.DAY, self.opener({"a": self.weeks()}, seen))
            os.environ.pop("NAVER_DATALAB_HUB")
            fetch_series(["a"], self.DAY, self.opener({"a": self.weeks()}, seen))
        new, old = seen
        self.assertEqual(new["url"], "https://naverapihub.apigw.ntruss.com/search-trend/v1/search")
        self.assertEqual((new["headers"]["x-ncp-apigw-api-key-id"], new["headers"]["x-ncp-apigw-api-key"]), ("hid-1234", "hsec-5678"))
        self.assertNotIn("x-naver-client-id", new["headers"])
        self.assertEqual(old["url"], "https://openapi.naver.com/v1/datalab/search")
        self.assertEqual(old["headers"]["x-naver-client-id"], "hid-1234")

    def test_check_line_says_only_whether_the_key_works(self):
        from demand import check_line
        ok = self.opener({"우산": self.weeks(), "텀블러": self.weeks()})
        no = mock.Mock(side_effect=urllib.error.HTTPError("u", 401, "x", None, None))
        with mock.patch.dict(os.environ, self.ENV):
            self.assertEqual(check_line(self.DAY, ok), "검색 수요 열쇠(새 방식): 통함, 112주치 받음")
            self.assertEqual(check_line(self.DAY, no), "검색 수요 열쇠(새 방식): 안 통함 (HTTPError 401)")
            for line in (check_line(self.DAY, ok), check_line(self.DAY, no)):
                self.assertNotIn("hid-1234", line); self.assertNotIn("hsec-5678", line)
        with mock.patch.dict(os.environ, {"NAVER_DATALAB_ID": ""}):
            self.assertEqual(check_line(self.DAY, no), "검색 수요 열쇠: 없음")


class TargetRoasTest(unittest.TestCase):
    def test_target_roas_tightens_but_never_stops_profitable(self):
        s = Settings(margin=40, min_clicks=10, target_roas=500)        # 손익분기 250%, 목표 500%
        def kw(roas):
            return evaluate(Item(id="k", name="k", level="keyword", clk=50, cost=100000, sales=100000 * roas), s)
        self.assertEqual(kw(3.0).verdict, "감액")      # 300%: 이익은 나지만 목표 미달 → 감액 (중단 아님)
        self.assertEqual(kw(4.8).verdict, "유지")      # 목표의 90% 이상
        self.assertEqual(kw(5.5).verdict, "증액")      # 손익분기 1.3배 이상 + 목표 이상
        self.assertEqual(Settings.from_dict({"targetRoas": 500}).target_roas, 500)
        none = Settings(margin=40, min_clicks=10)
        self.assertEqual(evaluate(Item(id="k", name="k", level="keyword", clk=50, cost=100000, sales=300000), none).verdict, "유지")


class LeadTrackingTest(unittest.TestCase):
    """우리 문의 추적(홈페이지 코드)의 키워드별 문의 → 판단."""

    @staticmethod
    def kw(id_, name, clk, cost, gid="grp-1"):
        return Item(id=id_, name=name, level="keyword", campaign="c", adgroup="g", clk=clk, cost=cost, imp=clk * 20,
                    campaign_id="cmp-1", adgroup_id=gid)

    def data(self, rows):
        return {"installed": True, "lastSeen": "2026-11-30T01:00:00Z",
                "total": {"visits": 100, "adVisits": 90, "leads": sum(r["leads"] for r in rows), "adLeads": sum(r["leads"] for r in rows),
                          "byType": {"call": 5, "form": 7}},
                "keywords": rows, "queries": [{"q": "신촌 만화카페", "visits": 10, "leads": 3}],
                "daily": [{"date": "2026-11-29", "visits": 10, "leads": 2, "adLeads": 2}]}

    def items(self):
        return [self.kw("nkw-cheap", "신촌 만화카페", 200, 100000), self.kw("nkw-dear", "만화카페", 300, 300000),
                self.kw("nkw-zero", "만화책", 250, 150000), self.kw("nkw-x", "보드게임 카페", 5, 3000)]

    def test_implied_value_judges_keywords_by_cost_per_lead(self):
        from leads import apply_leads
        items = self.items()
        info = apply_leads(items, self.data([
            {"id": "nkw-cheap", "adgroupId": "grp-1", "name": "신촌 만화카페", "visits": 180, "leads": 10, "value": 0},
            {"id": "", "adgroupId": "grp-1", "name": "만화 카페", "visits": 250, "leads": 2, "value": 0},   # ID 없음 → 글자로 붙임
            {"id": "nkw-gone", "name": "없는 키워드", "visits": 3, "leads": 1, "value": 0}]), 0, 25)
        self.assertTrue(info["used"] and info["implied"])
        self.assertEqual((info["matched"], info["unmatched"]), (12, 1))
        self.assertEqual(items[1].extra["leads"], 2)
        self.assertEqual(items[0].extra["cpl"], 10000)
        r = analyze(items, Settings(margin=25))
        v = {it.id: it.verdict for it in r["items"]}
        self.assertEqual(v["nkw-cheap"], "증액")       # 평균보다 문의를 싸게 받음
        self.assertIn(v["nkw-dear"], ("감액", "중단 검토"))
        self.assertIn(v["nkw-zero"], ("감액", "중단 검토"))   # 클릭 250번에 문의 0
        self.assertEqual(v["nkw-x"], "판단 보류")

    def test_known_lead_value_gives_real_profit(self):
        from leads import apply_leads
        items = self.items()
        info = apply_leads(items, self.data([{"id": "nkw-cheap", "name": "신촌 만화카페", "visits": 400, "leads": 10, "value": 0}]), 50000, 25)
        self.assertTrue(info["used"])
        self.assertFalse(info["implied"])
        self.assertEqual(items[0].sales, 500000)

    def test_few_leads_or_naver_tracking_only_attach_numbers(self):
        from leads import apply_leads
        items = self.items()
        info = apply_leads(items, self.data([{"id": "nkw-cheap", "name": "x", "visits": 5, "leads": 2, "value": 0}]), 0, 25)
        self.assertFalse(info["used"])
        self.assertIn("적습니다", info["note"])
        self.assertEqual(items[0].conv, 0)
        self.assertEqual(items[0].extra["leads"], 2)
        items = self.items()
        items[0].conv, items[0].sales = 3, 90000      # 네이버 전환 추적이 있는 계정
        info = apply_leads(items, self.data([{"id": "nkw-dear", "name": "x", "visits": 5, "leads": 9, "value": 0}]), 0, 25)
        self.assertFalse(info["used"])
        self.assertTrue(info["naverConv"])
        self.assertEqual(items[1].sales, 0)
        self.assertIsNone(apply_leads(items, {"installed": False}, 0, 25))

    def test_build_report_uses_leads_when_naver_has_no_conversions(self):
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
        asked = []

        def fetch(since, until):
            asked.append((since, until))
            return self.data([{"id": "kw-good", "name": "유어팀 텀블러", "visits": 80, "leads": 12, "value": 0},
                              {"id": "kw-bad", "name": "텀블러", "visits": 90, "leads": 1, "value": 0}])
        rep = build_report(NoConv(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30), leads=fetch)
        self.assertEqual(rep["mode"], "leads")
        self.assertEqual(asked[0][0], rep["period"]["since"])
        self.assertEqual(rep["totals"]["profit"], 0)
        self.assertEqual(rep["lossCost"], 0)
        self.assertTrue(rep["leads"]["used"])
        self.assertIn("비즈머니", rep["summary"][0]); self.assertIn("문의", rep["summary"][1])      # 충전 이야기가 먼저, 그다음 문의
        good = next(i for i in rep["items"] if i["id"] == "kw-good")
        self.assertEqual(good["leads"], 12)
        self.assertEqual(good["verdict"], "증액")
        self.assertIn("leads", rep["daily"][-1])
        self.assertFalse(any(i.get("type") == "tracking" for i in rep.get("insights", [])))
        html = build_html(rep, "https://x", ["a"])
        self.assertIn("광고로 온 문의", html)
        self.assertNotIn("실제 남은 돈", build_text(rep, "https://x", ["a"]))
        from ai import _payload
        p = _payload(rep)
        self.assertIn("문의 추적", p["판단방식"])
        self.assertFalse(any("sales" in x for v in p.values() if isinstance(v, list) for x in v if isinstance(x, dict) and "verdict" in x))

    def test_failed_lead_fetch_does_not_break_report(self):
        def boom(a, b):
            raise RuntimeError("down")
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30), leads=boom)
        self.assertIn("문의 추적 읽기 실패: RuntimeError", rep["diagnostics"])
        self.assertEqual(rep["mode"], "profit")

    def test_settings_lead_value(self):
        self.assertEqual(Settings.from_dict({"leadValue": 30000}).lead_value, 30000)
        self.assertEqual(Settings.from_dict({"leadValue": -5}).lead_value, 0)


class LeadSetupPlanTest(unittest.TestCase):
    def test_scorecard_counts_our_lead_tracking(self):
        from setup_plan import setup_plan
        base = {"mode": "leads", "items": [], "insights": [], "campaigns": [], "totals": {"cost": 0, "clk": 0}}
        row = lambda rep: next(r for r in setup_plan(rep)["items"] if r["area"] == "전환 추적")
        self.assertEqual(row({**base, "leads": {"used": True, "implied": True, "installed": True}})["status"], "ok")
        r = row({**base, "mode": "efficiency", "leads": {"used": False, "installed": True, "note": "자동 추적 URL 파라미터"}})
        self.assertEqual(r["status"], "todo")
        self.assertIn("문의 추적 코드는 붙었지만", r["title"])


class LeadWinsHealthTest(unittest.TestCase):
    kw = staticmethod(LeadTrackingTest.kw)

    def data(self, rows, **extra):
        return {**LeadTrackingTest().data(rows), **extra}

    def test_contract_records_set_lead_value_and_per_keyword_quality(self):
        from leads import apply_leads
        items = [self.kw("nkw-a", "a", 200, 100000), self.kw("nkw-b", "b", 200, 100000)]
        wins = {"leads": 60, "marked": 40, "won": 8, "priced": 8, "value": 4000000,
                "keywords": {"nkw-a": {"leads": 30, "marked": 20, "won": 8, "priced": 8, "value": 4000000},
                             "nkw-b": {"leads": 30, "marked": 20, "won": 0, "priced": 0, "value": 0}}}
        info = apply_leads(items, self.data([{"id": "nkw-a", "name": "a", "visits": 150, "leads": 5, "value": 0},
                                             {"id": "nkw-b", "name": "b", "visits": 150, "leads": 5, "value": 0}], wins=wins), 0, 25)
        self.assertEqual(info["valueSource"], "wins")
        self.assertFalse(info["implied"])
        self.assertEqual(info["perLead"], 100000)
        self.assertEqual(info["wins"]["rate"], 0.2)
        self.assertGreater(items[0].sales, items[1].sales)     # 계약이 나는 키워드가 더 값짐
        self.assertEqual(items[0].extra["won"], 8)
        r = analyze(items, Settings(margin=25))
        self.assertEqual(r["mode"], "profit")

    def test_few_wins_keep_manual_or_implied(self):
        from leads import apply_leads
        items = [self.kw("nkw-a", "a", 200, 100000)]
        info = apply_leads(items, self.data([{"id": "nkw-a", "name": "a", "visits": 150, "leads": 5, "value": 0}],
                                            wins={"leads": 5, "marked": 5, "won": 1, "priced": 1, "value": 100000}), 0, 25)
        self.assertEqual(info["valueSource"], "implied")

    def test_health_alerts(self):
        from leads import health
        now = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
        stale = health({"lastSeen": "2026-11-26T00:00:00Z", "total": {}}, 500, now)
        self.assertEqual(stale[0]["level"], "높음")
        self.assertIn("5일째", stale[0]["title"])
        fresh = "2026-11-30T23:00:00Z"
        self.assertIn("자동 추적", health({"lastSeen": fresh, "total": {"adVisits": 0, "naverVisits": 40}}, 500, now)[0]["detail"])
        self.assertIn("적게", health({"lastSeen": fresh, "total": {"adVisits": 20, "naverVisits": 5}}, 500, now)[0]["title"])
        self.assertEqual(health({"lastSeen": fresh, "total": {"adVisits": 200, "naverVisits": 5}}, 500, now), [])
        self.assertEqual(health({"lastSeen": fresh, "total": {"adVisits": 0}}, 50, now), [])   # 클릭이 적으면 판단 안 함

    def test_negative_queries_from_lead_tracking(self):
        from leads import negative_queries
        items = [self.kw("nkw-a", "a", 100, 50000, "grp-1")]
        info = {"used": True, "total": {"adVisits": 100, "adLeads": 10},
                "_queries": [{"q": "무료 만화", "adgroupId": "grp-1", "visits": 30, "leads": 0},
                             {"q": "만화카페 가격", "adgroupId": "grp-1", "visits": 30, "leads": 4},
                             {"q": "드문 검색어", "adgroupId": "grp-1", "visits": 5, "leads": 0},
                             {"q": "이미 후보", "adgroupId": "grp-1", "visits": 40, "leads": 0}]}
        out = negative_queries(info, items, {"grp-1": ("캠", "그룹")}, {"이미후보"})
        self.assertEqual([o["term"] for o in out], ["무료 만화"])
        self.assertEqual(out[0]["kind"], "lead")
        self.assertEqual(out[0]["cost"], 15000)     # 방문 30 × 그룹 클릭당 500원
        self.assertEqual(negative_queries({**info, "used": False}, items, {"grp-1": ("캠", "그룹")}, set()), [])


class LeadSegmentsTest(unittest.TestCase):
    def test_hour_blocks_with_cost_but_no_leads(self):
        from leads import segment_leads
        hours = [0] * 24
        for h in (10, 11, 14, 15, 19, 20):
            hours[h] = 3
        rows = [{"key": f"{h:02d}", "cost": 10000} for h in range(24)]
        out = segment_leads({"byHour": hours}, {"hour": rows})
        titles = " ".join(o["title"] for o in out)
        self.assertIn("0~3시", titles)
        self.assertIn("광고비만 쓰고 문의 0건", titles)
        self.assertEqual(rows[10]["leads"], 3)
        self.assertEqual(segment_leads({"byHour": [0] * 23 + [5]}, {"hour": rows}), [])   # 문의가 적으면 말하지 않음

    def test_device_cost_per_lead(self):
        from leads import segment_leads
        rows = [{"key": "PC", "cost": 200000}, {"key": "모바일", "cost": 200000}]
        out = segment_leads({"byDevice": {"m": {"leads": 20}, "p": {"leads": 5}}}, {"device": rows})
        self.assertEqual(out[0]["type"], "device")
        self.assertIn("PC 문의가 4.0배 비쌈", out[0]["title"])
        self.assertIn("50%", out[0]["detail"])
        self.assertEqual(rows[0]["leads"], 5)
        zero = segment_leads({"byDevice": {"m": {"leads": 12}, "p": {"leads": 0}}}, {"device": rows})
        self.assertIn("문의 0건", zero[0]["title"])

    def test_monday_mail_asks_to_mark_contracts_and_monthly_shows_leads(self):
        from mailer import build_monthly_html
        rep = build_report(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        rep["leads"] = {"askMark": True, "unmarked": 4, "matched": 9, "cpl": 12000}
        self.assertIn("4건</b>이 아직 계약 여부", build_html(rep, "https://x", ["a"]))
        mrep = {**rep, "month": "2026-11", "prevMonth": {}, "mode": "leads"}
        html = build_monthly_html(mrep, "https://x")
        self.assertIn("광고로 온 문의 <b>9건</b>", html)
        self.assertNotIn("전환 추적이 설정되지 않아", html)



class LeadReviewFixesTest(unittest.TestCase):
    """독립 검토에서 나온 것들."""
    kw = staticmethod(LeadTrackingTest.kw)
    data = LeadWinsHealthTest.data

    def test_unmarked_and_unpriced_do_not_drag_value_down(self):
        from leads import apply_leads
        items = [self.kw("nkw-a", "a", 100, 100000)]
        # 문의 50건 중 12건만 표시 · 계약 3건 중 금액은 2건만 적음 → 평균 계약 금액 300,000 × 계약률 3/12
        wins = {"leads": 50, "marked": 12, "won": 3, "priced": 2, "value": 600000, "keywords": {}}
        info = apply_leads(items, self.data([{"id": "nkw-a", "name": "a", "visits": 90, "leads": 5, "value": 0}], wins=wins), 0, 25)
        self.assertEqual(info["valueSource"], "wins")
        self.assertEqual(info["perLead"], 75000)

    def test_buy_value_from_site_is_not_trusted_for_judgement(self):
        from leads import apply_leads
        items = [self.kw("nkw-a", "a", 100, 100000)]
        apply_leads(items, self.data([{"id": "nkw-a", "name": "a", "visits": 90, "leads": 3, "value": 99000000}]), 20000, 25)
        self.assertEqual(items[0].sales, 60000)

    def test_groups_landing_on_untracked_pages_are_held(self):
        from leads import apply_leads
        items = [self.kw("nkw-a", "a", 200, 100000, "grp-1"), self.kw("nkw-b", "b", 300, 200000, "grp-2")]
        info = apply_leads(items, self.data([{"id": "nkw-a", "name": "a", "visits": 180, "leads": 6, "value": 0},
                                             {"id": "nkw-b", "name": "b", "visits": 10, "leads": 0, "value": 0}]), 0, 25)
        self.assertTrue(items[1].extra.get("untracked"))
        self.assertFalse(items[0].extra.get("untracked"))
        self.assertEqual(info["untrackedGroups"], 1)
        self.assertEqual(info["cpl"], round(100000 / 6))     # 못 세는 그룹의 광고비는 문의당 비용에서 뺌

    def test_lead_valued_profit_account_hides_daily_profit_and_holds_shopping(self):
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
        d = LeadTrackingTest().data([{"id": "kw-good", "name": "유어팀 텀블러", "visits": 190, "leads": 12, "value": 0},
                                     {"id": "kw-bad", "name": "텀블러", "visits": 280, "leads": 1, "value": 0}])
        rep = build_report(NoConv(), {"id": "1", "name": "샵"}, Settings(lead_value=50000), dt.date(2026, 11, 30), leads=lambda a, b: d)
        self.assertEqual(rep["mode"], "profit")
        self.assertTrue(all(r["profit"] == 0 for r in rep["daily"]))
        self.assertTrue(all(p["verdict"] == "판단 보류" for p in rep.get("shoppingProducts", []) if p.get("cost")))
        from collect import naver_profit
        self.assertFalse(naver_profit(rep))
        html = build_html({**rep, "mode": "leads"}, "https://x", ["a"])
        self.assertIn("문의 ", html)


class LinkBaseTest(unittest.TestCase):
    def test_customer_links_use_public_address_when_set(self):
        from run import link_base
        from watch import _base
        dash = types.SimpleNamespace(url="https://website.example.workers.dev")
        with mock.patch.dict(os.environ, {"REPORT_LINK_BASE": "https://ads.ur-team.com/"}):
            self.assertEqual(link_base(dash), "https://ads.ur-team.com")
            self.assertEqual(_base(dash), "https://ads.ur-team.com")
        with mock.patch.dict(os.environ, {"REPORT_LINK_BASE": "javascript:alert(1)"}):
            self.assertEqual(link_base(dash), dash.url)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("REPORT_LINK_BASE", None)
            self.assertEqual(link_base(dash), dash.url)


class LeadBidOptimizerTest(unittest.TestCase):
    def test_leads_mode_note_talks_about_inquiries_not_profit(self):
        from optimize import optimize_bids

        class Api:
            def performance(self, cid, kid, bids, device="MOBILE"):
                return [{"bid": b, "clicks": 100 + (b - 1000) * 0.5, "cost": (100 + (b - 1000) * 0.5) * b * 0.6, "impressions": 0} for b in bids]
        up = Item(id="u", name="u", level="keyword", bid=1000, clk=100, cost=60000, verdict="증액", real_roas=8.0)
        optimize_bids(Api(), "1", [up], Settings(), [], leads=True)
        self.assertEqual(up.suggested_bid, 1300)
        self.assertIn("문의", up.note)
        self.assertNotIn("이익", up.note)

    def test_build_report_runs_optimizer_in_leads_mode(self):
        calls = []
        orig = T_optimize = __import__("collect").optimize_bids
        def spy(api, cid, items, s, diag, leads=False):
            calls.append(leads)
            return 0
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
        d = LeadTrackingTest().data([{"id": "kw-good", "name": "유어팀 텀블러", "visits": 190, "leads": 12, "value": 0},
                                     {"id": "kw-bad", "name": "텀블러", "visits": 280, "leads": 1, "value": 0}])
        with mock.patch("collect.optimize_bids", spy):
            rep = build_report(NoConv(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30), leads=lambda a, b: d)
        self.assertEqual(rep["mode"], "leads")
        self.assertEqual(calls, [True])


class BudgetShiftTest(unittest.TestCase):
    def test_moves_budget_from_losing_to_capped_winner(self):
        from optimize import budget_shift
        camps = [{"nccCampaignId": "cmp-w", "useDailyBudget": True, "dailyBudget": 30000},
                 {"nccCampaignId": "cmp-l", "useDailyBudget": True, "dailyBudget": 50000}]
        limited = [{"campaignId": "cmp-w", "campaign": "잘됨", "budget": 30000, "stopHour": 17, "verdict": "증액", "steady": True}]
        lose = Item(id="cmp-l", name="안됨", level="campaign", cost=28 * 40000, verdict="중단 검토", real_roas=1.2)
        win = Item(id="cmp-w", name="잘됨", level="campaign", cost=28 * 30000, verdict="증액", real_roas=9)
        out = budget_shift(limited, [lose, win], camps, 28, "profit")
        self.assertEqual(len(out), 1)
        self.assertEqual((out[0]["from"], out[0]["to"], out[0]["amount"], out[0]["cut"]), ("안됨", "잘됨", 5000, 15000))   # 4만 쓰던 곳을 3.5만으로
        self.assertIn("120%", out[0]["detail"])
        self.assertEqual(budget_shift(limited, [lose, win], camps, 28, "efficiency"), [])      # 이익 · 문의를 모르면 안 함
        self.assertEqual(budget_shift([{**limited[0], "steady": False}], [lose, win], camps, 28, "profit"), [])   # 하루 반짝 소진이면 안 함
        # 예산을 다 쓰는 곳은 줄인 만큼 그대로, 반만 쓰는 곳은 줄여도 아끼는 돈이 없어 옮기지 않음, 최근에 이미 줄어든 곳도
        full = budget_shift(limited, [lose, win], camps, 28, "profit", {"cmp-l": 52000})
        self.assertEqual((full[0]["amount"], full[0]["cut"]), (9000, 9000))
        self.assertEqual(budget_shift(limited, [lose, win], camps, 28, "profit", {"cmp-l": 25000}), [])
        self.assertEqual(budget_shift(limited, [lose, win], camps, 28, "profit", {}), [])


class LeadPositiveQueryTest(unittest.TestCase):
    def test_queries_that_brought_leads_become_keyword_candidates(self):
        from leads import lead_positive_queries
        items = [LeadTrackingTest.kw("nkw-a", "만화카페", 100, 50000, "grp-1")]
        info = {"_queries": [{"q": "신촌 만화카페 추천", "adgroupId": "grp-1", "visits": 12, "leads": 3},
                             {"q": "만화카페", "adgroupId": "grp-1", "visits": 50, "leads": 5},          # 이미 키워드
                             {"q": "만화카페 가격", "adgroupId": "grp-1", "visits": 9, "leads": 1},       # 문의 1건은 우연일 수 있음
                             {"q": "다른 그룹", "adgroupId": "grp-x", "visits": 9, "leads": 4}]}          # 모르는 광고그룹
        out = lead_positive_queries(info, items, {"grp-1": ("캠", "그룹")}, set())
        self.assertEqual([o["term"] for o in out], ["신촌 만화카페 추천"])
        self.assertEqual((out[0]["leads"], out[0]["adgroupId"]), (3, "grp-1"))


class RepeatClickTest(unittest.TestCase):
    def test_repeat_clicks_raise_alert_with_cost_estimate(self):
        from leads import health
        now = dt.datetime(2026, 12, 1, tzinfo=dt.timezone.utc)
        info = {"lastSeen": "2026-11-30T23:00:00Z", "total": {"adVisits": 200, "naverVisits": 0},
                "repeat": {"visits": 24, "sources": 3, "days": ["2026-11-28", "2026-11-29"]}}
        a = health(info, 500, now, kw_cost=250000)
        r = [x for x in a if "반복" in x["title"]][0]
        self.assertIn("24회", r["title"])
        self.assertIn("12,000원", r["detail"])          # 24회 × 클릭당 500원
        self.assertIn("2026-11-28", r["detail"])
        few = {**info, "repeat": {"visits": 6, "sources": 1, "days": []}}
        self.assertFalse([x for x in health(few, 500, now, kw_cost=250000) if "반복" in x["title"]])


class ReviewFixes2Test(unittest.TestCase):
    def test_lead_keyword_candidates_are_marked_for_human_check(self):
        from leads import lead_positive_queries
        items = [LeadTrackingTest.kw("nkw-a", "a", 100, 50000, "grp-1")]
        out = lead_positive_queries({"_queries": [{"q": "대출", "adgroupId": "grp-1", "visits": 3, "leads": 2}]}, items, {"grp-1": ("c", "g")}, set())
        self.assertEqual(out[0]["kind"], "lead")

    def test_small_shift_does_not_use_up_the_donor(self):
        from optimize import budget_shift
        camps = [{"nccCampaignId": "w1", "useDailyBudget": True, "dailyBudget": 5000},
                 {"nccCampaignId": "w2", "useDailyBudget": True, "dailyBudget": 40000},
                 {"nccCampaignId": "l", "useDailyBudget": True, "dailyBudget": 50000}]
        lim = [{"campaignId": "w1", "campaign": "작은", "budget": 5000, "stopHour": 15, "verdict": "증액", "steady": True},
               {"campaignId": "w2", "campaign": "큰", "budget": 40000, "stopHour": 15, "verdict": "증액", "steady": True}]
        lose = Item(id="l", name="안됨", level="campaign", cost=28 * 40000, verdict="중단 검토", real_roas=1)
        out = budget_shift(lim, [lose], camps, 28, "profit")
        self.assertEqual([o["to"] for o in out], ["큰"])

    def test_untracked_items_are_flagged_for_autopilot(self):
        it = LeadTrackingTest.kw("nkw-a", "a", 100, 50000)
        it.extra["untracked"] = True
        self.assertTrue(it.to_dict()["untracked"])

    def test_monthly_compare_hides_sales_rows_when_prev_unknown(self):
        from mailer import compare_table
        html = compare_table({"cost": 100, "clk": 10, "sales": 500, "profit": 50}, {"cost": 90, "clk": 9, "sales": None, "profit": None}, "11월", "10월", False)
        self.assertIn(">-</td>", html)
        self.assertNotIn("0원</td>", html.split("전환매출")[1].split("</tr>")[0])


class BrandNameTest(unittest.TestCase):
    def test_login_ids_are_not_brands(self):
        from optimize import brand_name, brand_audit
        for n in ("abc0512", "shop_1", "abc.def", "myshop", "a@b.kr"):
            self.assertEqual(brand_name(n), "", n)
        for n in ("나무만화 이대점", "IKEA", "유어팀", "Cafe Mori"):
            self.assertEqual(brand_name(n), n)
        items = [Item(id="k", name="텀블러", level="keyword")]
        self.assertEqual(brand_audit(items, brand_name("abc0512")), [])

    def test_report_marks_unknown_brand_and_scorecard_says_so(self):
        rep = build_report(FakeAPI(), {"id": "1", "name": "abc0512"}, Settings(), dt.date(2026, 11, 30))
        self.assertTrue(rep.get("brandUnknown"))
        self.assertFalse(any("abc0512" in str(i.get("detail", "")) for i in rep.get("insights", [])))
        row = next(r for r in rep["setupPlan"]["items"] if r["area"] == "브랜드 키워드")
        self.assertEqual(row["status"], "info")
        self.assertIn("표시 이름", row["action"])


class ActionPlanTest(unittest.TestCase):
    """실행 계획표, 흩어진 제안을 기대 효과 큰 순 할 일로."""

    def _rep(self, **kw):
        rep = {"mode": "efficiency", "period": {"days": 10}, "settings": {"minClicks": 20, "step": 0.2},
               "totals": {"cost": 100000, "clk": 200},
               "items": [{"level": "keyword", "id": "k1", "name": "비싼말", "adgroup": "g", "cost": 50000, "clk": 70,
                          "bid": 1000, "suggestedBid": 600, "verdict": "감액", "rank": 1.1},
                         {"level": "keyword", "id": "k2", "name": "버릴말", "adgroup": "g", "cost": 9000, "clk": 5, "verdict": "중단 검토"}],
               "negativeKeywords": [{"term": "무료", "cost": 3000, "clk": 6}]}
        rep.update(kw)
        return rep

    def test_plan_sorted_by_effect_with_confidence(self):
        from plan import build_plan
        p = build_plan(self._rep())
        self.assertEqual([x["kind"] for x in p], ["down", "stop", "neg"])   # 끄기 900원/일 × 확실도 낮음 0.5 > 제외 429원/일
        down = p[0]
        self.assertEqual(down["title"], "'비싼말' (g) 입찰가 1,000원 → 600원")
        self.assertEqual(down["saveDay"], 1200)                     # 5,000원/일 × 40% × 0.6
        self.assertEqual(down["confidence"], "높음")                # 클릭 70 = 기준 20의 3배 이상
        self.assertEqual(down["effect"], "한 달 약 36,000원 절약 (어림)")
        self.assertEqual(p[2]["saveDay"], 429)                      # 7일 3,000원
        self.assertEqual(p[1]["confidence"], "낮음")                # 클릭 5번

    def test_efficiency_account_gets_cpc_segment_advice(self):
        from plan import build_plan
        rep = self._rep(items=[], negativeKeywords=[], breakdown={"device": [{"key": "PC", "cost": 60000, "clk": 40},
                                                                            {"key": "모바일", "cost": 40000, "clk": 160}]})
        p = build_plan(rep)
        self.assertEqual(len(p), 1)
        self.assertTrue(p[0]["title"].startswith("기기 'PC' 입찰 가중치"))
        self.assertIn("클릭 1번에 1,500원", p[0]["why"])

    def test_setup_todo_rises_without_money(self):
        from plan import build_plan
        rep = self._rep(items=[], negativeKeywords=[],
                        setupPlan={"items": [{"area": "전환 추적", "status": "todo", "title": "전환 추적이 없어", "action": "설치", "impact": 5}]})
        p = build_plan(rep)
        self.assertEqual((p[0]["kind"], p[0]["howText"]), ("setup", "설치"))

    def test_mail_shows_plan_and_pending_days(self):
        from mailer import build_html
        from run import carry_plan
        rep = self._rep(client={"name": "가게"}, yesterday={"cost": 0, "clk": 0, "sales": 0}, saving=0, lossCost=0,
                        period={"since": "a", "until": "b", "days": 10}, settings={"margin": 30, "minClicks": 20})
        rep["totals"].update({"profit": 0, "sales": 0, "roas": 0})
        rep["items"] = [{**it, "campaign": "c", "action": "", "profit": 0} for it in rep["items"]]
        from plan import build_plan
        rep["plan"] = build_plan(rep)
        carry_plan(rep, {rep["plan"][0]["id"]: {"firstSeen": "2026-11-20", "pendingDays": 5}})
        html = build_html(rep, "https://x", ["코멘트"])
        self.assertIn("이번에 할 일 (효과 큰 순)", html)
        self.assertIn("5일째 대기", html)
        self.assertIn("한 달 약 36,000원 절약 (어림)", html)


class EfficiencyBidTest(unittest.TestCase):
    """전환 추적 없는 계정의 가성비 입찰가, 한계 클릭 단가가 평균의 1.5배를 넘기 직전."""

    def _run(self, est, bid=1000, clk=100, cost=50000, pc=False):
        from optimize import efficiency_bids
        it = Item(id="k", name="꽃배달", level="keyword", adgroup="g", adgroup_id="g1", campaign="c",
                  bid=bid, clk=clk, cost=cost, verdict="유지")

        class Api:
            def performance(self, cid, kid, bids, device="MOBILE"):
                asked.append(device)
                return [{"bid": b, **est[b]} for b in bids if b in est]
        asked = []
        self.asked = asked
        if pc:
            it.extra["device"] = "PC"
        diag = []
        n = efficiency_bids(Api(), "1", [it], Settings(vat=False, min_clicks=30), diag)
        return n, it

    def test_lowers_bid_past_the_knee(self):
        # 평균 클릭 단가 500원. 850→1000원 구간에서 클릭 1번 더 받는 데 1,500원(>750원) → 850원이 가성비 지점
        est = {700: {"clicks": 80, "cost": 32000}, 850: {"clicks": 95, "cost": 40000}, 1000: {"clicks": 100, "cost": 47500},
               1150: {"clicks": 103, "cost": 55000}, 1300: {"clicks": 104, "cost": 60000}}
        n, it = self._run(est)
        self.assertEqual((n, it.verdict, it.suggested_bid), (1, "감액", 850))
        self.assertIn("낮추면 광고비는 약", it.note)
        self.assertIn("광고비는 약 16% 줄고", it.note)
        self.assertTrue(it.to_dict()["bidOnly"])      # 키워드가 나쁜 게 아니라 입찰가만 높음

    def test_raises_when_extra_clicks_are_cheap(self):
        est = {700: {"clicks": 60, "cost": 25000}, 850: {"clicks": 80, "cost": 33000}, 1000: {"clicks": 100, "cost": 42000},
               1150: {"clicks": 130, "cost": 54000}, 1300: {"clicks": 135, "cost": 62000}}
        n, it = self._run(est, cost=42000)
        self.assertEqual((n, it.verdict, it.suggested_bid), (1, "증액", 1150))   # 1000→1150: 클릭 1번 400원 < 평균 420원

    def test_asks_estimate_for_the_device_with_most_clicks(self):
        est = {700: {"clicks": 80, "cost": 32000}, 850: {"clicks": 95, "cost": 40000}, 1000: {"clicks": 100, "cost": 47500}}
        self._run(est, pc=True)
        self.assertEqual(self.asked, ["PC"])

    def test_never_raises_a_keyword_already_judged_down(self):
        from optimize import efficiency_bids
        est = {700: {"clicks": 60, "cost": 25000}, 850: {"clicks": 80, "cost": 33000}, 1000: {"clicks": 100, "cost": 42000},
               1150: {"clicks": 130, "cost": 54000}, 1300: {"clicks": 135, "cost": 62000}}
        it = Item(id="k", name="무료견적방법", level="keyword", adgroup="g", adgroup_id="g1", campaign="c",
                  bid=1000, clk=100, cost=42000, verdict="감액")              # 검색 의도가 낮아 이미 '감액'

        class Api:
            def performance(self, cid, kid, bids, device="MOBILE"):
                return [{"bid": b, **est[b]} for b in bids if b in est]
        efficiency_bids(Api(), "1", [it], Settings(vat=False, min_clicks=30), [])
        self.assertEqual(it.verdict, "감액")                                 # 예상치가 좋아도 올리지 않음
        self.assertNotIn("bidOnly", it.to_dict())

    def test_keeps_bid_when_already_at_knee(self):
        est = {700: {"clicks": 80, "cost": 32000}, 850: {"clicks": 95, "cost": 40000}, 1000: {"clicks": 100, "cost": 47000},
               1150: {"clicks": 101, "cost": 52000}, 1300: {"clicks": 102, "cost": 57000}}
        n, it = self._run(est, bid=850, cost=40000, clk=95)
        self.assertEqual((n, it.verdict), (0, "유지"))


class DeviceWeightPlanTest(unittest.TestCase):
    def test_device_weight_plan_carries_apply_targets(self):
        from plan import build_plan
        rep = {"mode": "efficiency", "period": {"days": 10}, "settings": {"minClicks": 20}, "totals": {"cost": 100000, "clk": 200},
               "items": [{"level": "keyword", "id": "k1", "name": "a", "adgroup": "큰그룹", "adgroupId": "grp-big", "cost": 9000, "clk": 30, "verdict": "유지"},
                         {"level": "keyword", "id": "k2", "name": "b", "adgroup": "작은그룹", "adgroupId": "grp-small", "cost": 100, "clk": 2, "verdict": "유지"}],
               "breakdown": {"device": [{"key": "PC", "cost": 60000, "clk": 40}, {"key": "모바일", "cost": 40000, "clk": 160}]}}
        row = next(x for x in build_plan(rep) if x["kind"] == "segment")
        self.assertIn("70%", row["title"])                                 # 한 번에 30% 넘게는 안 내림
        self.assertEqual([a["id"] for a in row["apply"]], ["dev:grp-big|PC|70", "dev:grp-small|PC|70"])
        self.assertEqual(row["apply"][0]["op"], "device_weight")
        self.assertEqual(row["saveDay"], round(60000 / 10 * 0.3 * 0.6))   # 버튼이 닿는 그룹이 광고비 전부, 몫 100%


class ShapeProbeTest(unittest.TestCase):
    def test_records_only_key_names(self):
        from collect import shape_probe

        class Api:
            def get(self, path, cid, **p):
                return [{"targetTp": "TIME_WEEKLY_TARGET", "target": {"mon": [{"hour": 3, "weight": 80}]}}]

            def ad_extensions(self, cid, gid):
                return [{"type": "HEADLINE", "adExtension": '{"headline": "비밀 문구"}'}, {"type": "IMAGE", "adExtension": {}}]
        out = shape_probe(Api(), "1", [Item(id="k", name="a", level="keyword", adgroup_id="grp-1", cost=10)])
        self.assertEqual(out, ["모양 TIME_WEEKLY_TARGET target={mon:[{hour:int,weight:int}]}", "모양 확장소재 HEADLINE adExtension={headline:str}"])
        self.assertNotIn("비밀", " ".join(out))                          # 값은 남기지 않음


class PacingTest(unittest.TestCase):
    def test_pricey_morning_block_gets_lowered_so_budget_lasts(self):
        from optimize import pacing_plan
        hours = {str(h): {"salesAmt": 3000, "clkCnt": 10} for h in range(0, 18)}
        for h in (8, 9, 10, 11):
            hours[str(h)] = {"salesAmt": 9000, "clkCnt": 10}             # 아침 4시간이 클릭당 900원, 평균의 2배 넘음
        p = pacing_plan(hours, 18)
        self.assertEqual((p["from"], p["to"], p["weight"]), (8, 11, 50))
        self.assertEqual(p["freed"], 18000)
        self.assertIn("8~11시", p["text"])

    def test_falls_back_to_night_when_no_pricey_block(self):
        from optimize import pacing_plan
        hours = {str(h): {"salesAmt": 3000, "clkCnt": 10} for h in range(0, 16)}
        p = pacing_plan(hours, 16)
        self.assertEqual(p["from"], 0)
        self.assertIn("새벽", p["text"])


class SplitPlanTest(unittest.TestCase):
    def test_mixed_group_gets_concrete_split(self):
        from optimize import split_plan
        names = [("강남피부과", 9000), ("강남피부과추천", 5000), ("강남피부과잘하는곳", 4000),
                 ("여드름치료", 8000), ("여드름치료비용", 6000), ("여드름흉터치료", 3000), ("기타", 100)]
        kws = [Item(id=str(i), name=n, level="keyword", adgroup="피부", adgroup_id="grp-1", cost=c) for i, (n, c) in enumerate(names)]
        sp = split_plan(kws)
        self.assertEqual([p["keywords"][0] for p in sp["parts"]], ["강남피부과", "여드름치료"])
        self.assertIn("'피부' →", sp["text"])

    def test_coherent_group_not_split(self):
        from optimize import split_plan
        kws = [Item(id=str(i), name=n, level="keyword", adgroup="g", adgroup_id="grp-2", cost=1000)
               for i, n in enumerate(["원목침대", "원목침대퀸", "원목침대추천", "원목침대가격", "원목침대싱글", "원목침대프레임"])]
        self.assertIsNone(split_plan(kws))


class SearchTermWindowTest(unittest.TestCase):
    def test_plan_and_collect_agree(self):
        import collect, plan
        self.assertEqual(collect.SEARCH_TERM_DAYS, plan.SEARCH_TERM_DAYS)
        self.assertGreaterEqual(collect.SEARCH_TERM_DAYS, 7)


class ExpansionAuditTest(unittest.TestCase):
    def test_flags_expanded_spend_that_performs_worse(self):
        from collect import expansion_audit
        items = [Item(id="k", name="강남피부과", level="keyword", adgroup="g", adgroup_id="grp-1")]
        terms = [{"adgroup": "grp-1", "term": "강남피부과", "imp": 1000, "clk": 50, "cost": 25000},
                 {"adgroup": "grp-1", "term": "피부과 알바", "imp": 2000, "clk": 20, "cost": 20000},
                 {"adgroup": "grp-1", "term": "피부 좋아지는 법", "imp": 1500, "clk": 10, "cost": 9000},
                 {"adgroup": "grp-2", "term": "엉뚱", "imp": 999, "clk": 9, "cost": 99999}]       # 확장 검색 꺼진 그룹은 안 셈
        ex = expansion_audit(terms, items, {"grp-1"}, {"grp-1": ("c", "피부")}, Settings(vat=False))
        self.assertEqual(ex["cost"], 29000)
        self.assertIn("광고비의 54%가 등록 안 한 검색어로 나감", ex["title"])
        self.assertIn("클릭률", ex["detail"])
        self.assertEqual(ex["terms"][0]["term"], "피부과 알바")

    def test_setup_title_does_not_repeat_the_area(self):
        import plan
        t = lambda area, title: plan.build_plan({"mode": "efficiency", "items": [], "setupPlan": {"items": [{"area": area, "status": "todo", "title": title}]}})[0]["title"]
        self.assertEqual(t("전환 추적", "전환 추적 코드를 다시 확인"), "전환 추적 코드를 다시 확인")
        self.assertEqual(t("시간대", "새벽 광고비가 11%입니다"), "시간대, 새벽 광고비가 11%입니다")

    def test_setup_todo_says_what_to_do(self):
        """할 일 제목은 '무엇이 문제'가 아니라 '무엇을 하면 되는지', 문제는 이유 칸에. id 는 그대로(며칠째 안 했는지 세야 함)."""
        import plan
        def one(area, title):
            r = plan.build_plan({"mode": "efficiency", "items": [], "setupPlan": {"items": [{"area": area, "status": "todo", "title": title, "action": "방법"}]}})[0]
            self.assertEqual((r["id"], r["howText"]), (f"setup:{area}:{title}", "방법"))
            return r["title"], r["why"]
        self.assertEqual(one("기기별 입찰", "모바일 클릭이 PC보다 2.4배 비쌉니다"), ("모바일 입찰가 낮추기", "모바일 클릭이 PC보다 2.4배 비쌉니다"))
        self.assertEqual(one("전환 추적", "전환 추적이 없어 이익을 못 잽니다 (클릭 효율로만 판단)")[0], "구매 · 문의를 세는 추적 코드 달기")
        self.assertEqual(one("광고 페이지", "연락 버튼이 없는 페이지 2곳 · 전화 걸기 버튼이 없는 페이지 1곳")[0], "광고 페이지에 연락 버튼 달기 (2곳) · 광고 페이지에 전화 걸기 버튼 달기 (1곳)")
        self.assertEqual(one("광고 요일", "토 · 일요일에는 광고가 나가지 않습니다 (기간 내 그 요일 모두 광고비 0원)")[0], "토·일요일 광고 설정 확인하기")
        self.assertEqual(one("시간대", "처음 보는 말"), ("시간대, 처음 보는 말", ""))
        self.assertEqual([plan._segment_title(x) for x in ("요일: 화요일은 평균보다 효율이 낮음", "기기: PC는 평균보다 잘 됨", "다른 말")], ["화요일 입찰가 낮추기", "PC 입찰가 높이기", "다른 말"])
        b = lambda d: plan.build_plan({"mode": "efficiency", "items": [], "budgetLimited": [{"campaignId": "c", "campaign": "가", "stopHour": 21, "title": "x", "detail": d}]})[0]
        self.assertEqual(b("예산을 늘리는 것을 추천합니다.")["title"], "'가' 하루 예산 늘리기")
        self.assertEqual((b("예산을 늘리기보다 정리하세요.")["title"], b("늘리기보다")["why"][:15]), ("'가' 입찰가 낮춰 하루 예산 오래 쓰기", "예산이 21시쯤 바닥납니다."))

    def test_totals_cover_the_whole_account(self):
        """확장 검색 · 꺼진 키워드에서 나간 돈도 합계에."""
        from collect import whole_account
        camp = [Item(id="c", name="c", level="campaign", cost=200000, clk=500, imp=30000)]
        r = {"mode": "efficiency", "items": [], "totals": {"cost": 40000, "clk": 150, "imp": 20000, "sales": 0, "real": 0, "conv": 0, "profit": 0}}
        whole_account(r, camp, Settings())
        self.assertEqual((r["totals"]["cost"], r["totals"]["clk"], r["totals"]["profit"]), (200000, 500, 0))
        self.assertEqual(r["offKeyword"], {"cost": 160000, "clk": 350})
        from analyze import rule_summary
        self.assertIn("160,000원(80%)", rule_summary(r, Settings())[1])
        same = {"mode": "efficiency", "items": [], "totals": {"cost": 200000, "clk": 500, "imp": 30000, "sales": 0, "real": 0, "conv": 0, "profit": 0}}
        whole_account(same, camp, Settings())
        self.assertNotIn("offKeyword", same)
        # 이익 계정: 빠졌던 광고비와 매출을 함께 더함
        s = Settings(margin=30)
        p = {"mode": "profit", "items": [], "totals": {"cost": 100000, "clk": 100, "imp": 1000, "sales": 500000, "real": 500000, "conv": 5, "profit": 50000}}
        c2 = [Item(id="c", name="c", level="campaign", cost=150000, clk=160, imp=2000, sales=600000, conv=6)]
        c2[0].real = 600000
        whole_account(p, c2, s)
        self.assertEqual((p["totals"]["cost"], p["totals"]["profit"], p["totals"]["conv"]), (150000, 30000, 6))
        # 문의로 이익을 재는 계정은 셀 수 없는 매출을 손해로 보지 않음
        q = {"mode": "profit", "items": [], "totals": {"cost": 100000, "clk": 100, "imp": 1000, "sales": 500000, "real": 500000, "conv": 5, "profit": 50000}}
        whole_account(q, c2, s, by_leads=True)
        self.assertEqual((q["totals"]["profit"], q["offKeyword"]["cost"]), (50000, 50000))

    def test_summary_says_state_first(self):
        from analyze import now_lines
        base = ["광고비 100원.", "입찰가를 낮출 키워드 1개"]
        out = now_lines([{"type": "stopped", "title": "광고가 12일째 멈춰 있습니다", "detail": "충전하세요."}], None, base)
        self.assertEqual(out[0], "광고가 12일째 멈춰 있습니다. 충전하세요.")
        self.assertNotIn("입찰가를 낮출 키워드 1개", out)
        out = now_lines([], {"this": {"cost": 30000, "clk": 500}, "prev": {"cost": 60000, "clk": 1000}}, base)
        self.assertEqual(out[1], "최근 7일 클릭은 500회로 그 전 7일(1,000회)보다 50% 줄었고, 광고비는 30,000원으로 50% 줄었습니다.")
        self.assertIn("과 비슷하고, 광고비는 100원으로 비슷합니다.", now_lines([], {"this": {"cost": 100, "clk": 100}, "prev": {"cost": 100, "clk": 100}}, base)[1])
        off = now_lines([], {"this": {"cost": 100, "clk": 100}, "prev": {"cost": 100, "clk": 100}}, ["광고비 100원.", "이 중 50원"], 28)
        self.assertEqual((off[0], off[1]), ("최근 28일 광고비 100원.", "이 중 50원"))
        self.assertEqual(now_lines([], {"this": {"cost": 5, "clk": 1}, "prev": {"cost": 5, "clk": 2}}, base), base)

    def test_plan_does_not_promise_clicks_already_coming(self):
        import plan
        rep = {"mode": "efficiency", "period": {"days": 28}, "totals": {"cost": 40000, "clk": 195}, "items": [],
               "positiveKeywords": [{"term": "경매정보", "source": "terms", "clk": 84, "costDays": 7}]}
        p = plan.build_plan(rep)[0]
        self.assertEqual((p["clicksDay"], p["effect"]), (0, ""))
        self.assertIn("지금 하루 약 12번 클릭", p["why"])
        self.assertNotIn("nowDay", p)

    def test_plan_groups_same_quality_fix(self):
        import plan
        q = lambda i, name, cost, fix="문구 어디에도 이 키워드가 없습니다": {"id": i, "name": name, "cost": cost, "qi": 2, "fix": fix}
        rep = {"mode": "efficiency", "period": {"days": 28}, "totals": {"cost": 60000, "clk": 100}, "items": [],
               "lowQuality": [q("a", "제본", 9000), q("b", "현수막", 6000), q("c", "명함", 5000, "페이지를 확인하세요"), q("d", "커피", 77)]}
        p = [o for o in plan.build_plan(rep) if o["kind"] == "quality"]
        self.assertEqual(len(p), 2)
        self.assertEqual(p[0]["title"], "키워드 2개 네이버 품질 점수 올리기: 제본 2점, 현수막 2점")
        self.assertIn("15,000원", p[0]["why"])
        self.assertIn("이 키워드들이 없습니다", p[0]["why"])
        rep["lowQuality"] = rep["lowQuality"][3:]
        rep["setupPlan"] = {"items": [{"area": "키워드 구조", "status": "todo", "title": "네이버 품질 점수가 낮은 키워드 1개"}]}
        self.assertEqual(plan.build_plan(rep), [])                 # 77원짜리는 점검표 이름으로도 올리지 않음
        self.assertEqual(p[1]["id"], "qi:c")
        self.assertNotIn("커피", str(p))

    def test_plan_estimates_stay_modest(self):
        import plan
        rep = {"mode": "efficiency", "period": {"days": 28}, "totals": {"cost": 595212, "clk": 669}, "items": [],
               "positiveKeywords": [{"term": "명함제작", "source": "ai", "monthly": 202980}],
               "negativeKeywords": [{"term": "강남", "kind": "ai", "cost": 65}]}
        p = plan.build_plan(rep)
        self.assertEqual([o["kind"] for o in p], ["add"])                    # 65원짜리 확인은 할 일로 내지 않음
        self.assertLess(p[0]["clicksDay"] * 30, 669 * 0.35)
        rep["negativeKeywords"][0]["cost"] = 6500
        self.assertIn("neg", [o["kind"] for o in plan.build_plan(rep)])

    def test_region_first_name_is_not_a_brand_keyword(self):
        from optimize import brand_audit
        kws = [Item(id=str(i), name="부평" + w, level="keyword") for i, w in enumerate(("속눈썹", "속눈썹펌", "역속눈썹", "눈썹", "네일"))]
        self.assertTrue(brand_audit(kws, "부평 가나래쉬"))
        self.assertEqual(brand_audit(kws + [Item(id="9", name="가나래쉬 부평", level="keyword"), Item(id="8", name="부평가나래쉬", level="keyword")], "부평 가나래쉬"), [])

    def test_silent_account_summary(self):
        from analyze import rule_summary
        out = rule_summary({"mode": "efficiency", "totals": {"cost": 0, "clk": 0, "conv": 0, "sales": 0}, "items": []}, Settings())
        self.assertEqual(len(out), 1)
        self.assertIn("클릭이 없습니다", out[0])

    def test_no_profit_claim_without_margin(self):
        rep = lambda s: build_report(FakeAPI(), {"id": "111", "name": "샵1"}, s, dt.date(2026, 11, 30))
        notes = lambda s: " ".join(i.get("note") or "" for i in rep(s)["items"])
        self.assertIn("더 남음", notes(Settings(margin=25)))
        n = notes(Settings(margin=25, margin_confirmed=False))
        self.assertNotIn("더 남음", n)
        self.assertIn("마진율을 넣은 뒤 판단", n)       # 임시 마진으로만 나온 결론은 거둠

    def test_good_searches_are_not_called_waste(self):
        import plan
        from collect import expansion_audit
        terms = [{"adgroup": "g1", "term": "가나헤어", "imp": 100, "clk": 7, "cost": 5572},
                 {"adgroup": "g1", "term": "가발 만드는 법", "imp": 100, "clk": 3, "cost": 3000}]
        run = lambda bad: expansion_audit(terms, [], {"g1"}, {"g1": ("c", "가발")}, Settings(vat=False), bad=bad)
        ex = run({"가발 만드는 법"})
        self.assertEqual(ex["wasteCost"], 3000)
        self.assertIn("막을 말 예) 가발 만드는 법.", ex["detail"])
        self.assertIn("많이 들어온 말 예) 가나헤어.", ex["detail"])
        ok = run(set())
        self.assertNotIn("막을 말", ok["detail"])
        kinds = [[o["kind"] for o in plan.build_plan({"mode": "efficiency", "items": [], "expansion": x})] for x in ({**ex, "wasteCost": 6000}, ex, ok)]
        self.assertEqual(kinds, [["neg"], ["add"], ["add"]])       # 막을 말이 절반 넘을 때만 '막기', 35% 면 골라 등록하기
        why = plan.build_plan({"mode": "efficiency", "items": [], "expansion": ex})[0]["why"]
        self.assertNotIn("막", why); self.assertIn("가나헤어", why)

    def test_stopped_account_is_not_told_to_change_bids(self):
        import plan
        rep = {"mode": "efficiency", "period": {"days": 28}, "items": [
                   {"level": "keyword", "id": "k", "name": "속눈썹", "adgroup": "g", "campaign": "c", "verdict": "감액", "cost": 9000, "clk": 40, "bid": 1000, "suggestedBid": 700}],
               "setupPlan": {"items": [{"area": "기기별 입찰", "status": "todo", "title": "모바일이 비쌈"},
                                       {"area": "전환 추적", "status": "todo", "title": "추적 없음", "impact": 5}]}}
        self.assertIn("down", [o["kind"] for o in plan.build_plan(rep)])
        p = plan.build_plan({**rep, "alerts": [{"type": "stopped", "cause": "balance", "title": "멈춤", "detail": "충전", "bizmoney": 0}]})
        self.assertEqual([o["title"] for o in p], ["비즈머니 충전, 잔액 0원", "전환 추적, 추적 없음"])
        self.assertNotIn("manual", [o["howText"] for o in p])

    def test_quiet_when_expansion_does_as_well(self):
        from collect import expansion_audit
        items = [Item(id="k", name="꽃배달", level="keyword", adgroup="g", adgroup_id="grp-1")]
        terms = [{"adgroup": "grp-1", "term": "꽃배달", "imp": 1000, "clk": 50, "cost": 25000},
                 {"adgroup": "grp-1", "term": "꽃배달 당일", "imp": 1000, "clk": 50, "cost": 25000}]
        self.assertIsNone(expansion_audit(terms, items, {"grp-1"}, {}, Settings(vat=False)))


class ReachTest(unittest.TestCase):
    def test_weak_signs_are_not_called_facts(self):
        """클릭 몇 번 차이 · 전환 몇 건 없음은 우연일 수 있음 (12-30)."""
        from consult import media_leak
        from insights import low_ctr_ads
        ad = lambda i, imp, clk: {"adId": i, "adgroup": "g", "imp": imp, "clk": clk}
        few = low_ctr_ads([ad("a", 1000, 2), ad("b", 1000, 6), ad("c", 1000, 6)])
        self.assertEqual([(x["adId"], x["sure"]) for x in few], [("a", False)])          # 새 문구는 시험해 보되 단정하지 않음
        many = low_ctr_ads([ad("a", 20000, 40), ad("b", 20000, 120), ad("c", 20000, 120)])
        self.assertEqual([(x["adId"], x["sure"]) for x in many], [("a", True)])
        row = lambda clk, conv: {"salesAmt": clk * 500, "clkCnt": clk, "ccnt": conv, "convAmt": conv * 50000}
        s = Settings(margin=40)
        self.assertEqual(media_leak({"네이버 통합검색": row(1000, 10), "콘텐츠 블로그": row(60, 0)}, s), [])
        self.assertEqual(len(media_leak({"네이버 통합검색": row(1000, 10), "콘텐츠 블로그": row(450, 0)}, s)), 1)

    def test_halted_days_are_not_averaged_in(self):
        from collect import halted_count, proof_lines
        days = lambda on: [{"date": f"2026-11-{d:02d}", "cost": 1000 if d in on else 0, "clk": 1 if d in on else 0} for d in range(1, 15)]
        self.assertEqual(halted_count(days(range(1, 15)), "2026-11-01", "2026-11-14"), 0)
        self.assertEqual(halted_count(days([d for d in range(1, 15) if d % 7 not in (0, 6)]), "2026-11-01", "2026-11-14"), 0)      # 주말 쉼은 평소 모습
        self.assertEqual(halted_count(days(range(1, 10)), "2026-11-01", "2026-11-14"), 5)
        self.assertEqual(halted_count(days(range(1, 10))[:9], "2026-11-01", "2026-11-14"), 5)      # 멈춘 날의 줄이 아예 없어도
        self.assertEqual(halted_count([], "2026-11-01", "2026-11-14"), 0)                          # 날짜별 자료가 없으면 모름
        lines = proof_lines({"mode": "efficiency", "baseline": {"perDay": {"cost": 50000, "clk": 50}},
                             "recentPerDay": {"cost": 30000, "clk": 32}, "recentHalted": 5})
        self.assertIn("5일은 광고가 멈춰", lines[-1])

    def test_good_keyword_seen_by_few_searchers(self):
        from collect import impression_share
        items = [Item(id="k1", name="강남 꽃집", level="keyword", adgroup="g", adgroup_id="grp-1", imp=1000, clk=50, cost=50000, rank=5.2, verdict="유지"),
                 Item(id="k2", name="꽃바구니", level="keyword", adgroup="g", adgroup_id="grp-1", imp=9000, clk=90, cost=40000, verdict="유지"),
                 Item(id="k3", name="장미", level="keyword", adgroup="g", adgroup_id="grp-1", imp=100, clk=1, cost=900, verdict="감액")]

        class Api:
            def related_keywords(self, cid, hints):
                v = {"강남꽃집": ("1,000", "9,000"), "꽃바구니": ("5,000", "15,000")}
                return [{"relKeyword": h.replace(" ", ""), "monthlyPcQcCnt": v[h.replace(" ", "")][0], "monthlyMobileQcCnt": v[h.replace(" ", "")][1]}
                        for h in hints if h.replace(" ", "") in v]
        out = impression_share(Api(), "1", items, 14)
        self.assertEqual([r["name"] for r in out], ["강남 꽃집"])          # 꽃바구니는 클릭률이 그룹 평균보다 낮음 · 장미는 감액
        self.assertEqual(out[0]["share"], round(1000 / 14 * 30 / 10000, 3))     # 약 21%
        self.assertGreater(out[0]["clicksDay"], 0)


class PlanConsistencyTest(unittest.TestCase):
    def test_no_quality_advice_for_a_keyword_we_say_to_stop(self):
        from plan import build_plan
        rep = {"mode": "profit", "period": {"days": 10}, "settings": {"minClicks": 20}, "totals": {"cost": 1, "clk": 1},
               "items": [{"level": "keyword", "id": "k1", "name": "a", "adgroup": "g", "cost": 9000, "clk": 80, "verdict": "중단 검토", "profit": -9000}],
               "lowQuality": [{"id": "k1", "name": "a", "qi": 2, "cost": 9000, "fix": "문구"}]}
        self.assertEqual([p["kind"] for p in build_plan(rep)], ["stop"])

    def test_brand_check_ignores_shop_suffix(self):
        from optimize import brand_audit
        kws = [Item(id="1", name="유어팀 텀블러", level="keyword")]
        self.assertEqual(brand_audit(kws, "유어팀 텀블러샵"), [])
        self.assertEqual(brand_audit(kws, "유어팀"), [])
        self.assertTrue(brand_audit([Item(id="2", name="텀블러", level="keyword")], "유어팀 텀블러샵"))


class BrandGuardTest(unittest.TestCase):
    def test_brand_keyword_below_top_is_not_lowered_and_gets_one_plan_line(self):
        from optimize import brand_guard
        from plan import build_plan
        it = Item(id="b", name="유어팀 텀블러", level="keyword", rank=4.2)
        it.extra["brand"] = True
        self.assertTrue(brand_guard(it))
        top = Item(id="c", name="유어팀", level="keyword", rank=1.1)
        top.extra["brand"] = True
        self.assertFalse(brand_guard(top))                                    # 이미 1위권이면 평소대로
        rep = {"mode": "efficiency", "period": {"days": 10}, "settings": {"minClicks": 20}, "totals": {"cost": 1, "clk": 1},
               "items": [{"level": "keyword", "id": "b", "name": "유어팀 텀블러", "adgroup": "g", "cost": 5000, "clk": 50, "imp": 900,
                          "rank": 4.2, "verdict": "유지", "brand": True}]}
        p = build_plan(rep)
        self.assertEqual([x["id"] for x in p], ["brand:b"])
        self.assertIn("1위 지키기", p[0]["title"])


class BudgetWordingTest(unittest.TestCase):
    def test_untracked_account_campaigns_are_never_stop(self):
        """매출을 세지 못하는 계정: 매출 0원을 손해로 보고 캠페인을 '중단 검토'라 하지 않음 (자동 운영이 예산을 줄이는 근거가 됨)."""
        class NoConv(FakeAPI):
            def stats(self, *a, **k):
                return {i: {**v, "ccnt": 0, "convAmt": 0} for i, v in super().stats(*a, **k).items()}
        rep = build_report(NoConv(), {"id": "1", "name": "샵"}, Settings(), dt.date(2026, 11, 30))
        self.assertEqual(rep["mode"], "efficiency")
        self.assertTrue(rep["campaigns"])
        self.assertEqual({c["verdict"] for c in rep["campaigns"]}, {"판단 보류"})

    def test_month_headline_tells_cost_with_clicks(self):
        """광고비를 더 써서 늘어난 클릭을 잘된 것처럼만 말하지 않음."""
        from mailer import _man, build_monthly_text, month_headline, monthly_subject
        def rep(cost, clk, pcost=100000, pclk=100):
            return {"mode": "efficiency", "month": "2026-11", "client": {"name": "지어낸가게"}, "period": {"days": 30}, "totals": {"cost": cost, "clk": clk, "sales": 0},
                    "prevMonth": {"month": "2026-10", "days": 30, "cost": pcost, "clk": pclk}}
        up = rep(200000, 160)
        self.assertTrue(month_headline(up).endswith("광고비는 100% 늘고 클릭은 60% 늘었습니다."), month_headline(up))
        self.assertTrue(monthly_subject(up, "지어낸가게").endswith("광고비 +100% · 클릭 +60%"))
        self.assertTrue(monthly_subject(rep(120000, 160), "지어낸가게").endswith("11월 · 클릭 +60%"))      # 클릭이 더 많이 늘었으면 제목은 짧게
        self.assertTrue(monthly_subject(rep(130000, 80), "지어낸가게").endswith("광고비 +30% · 클릭 -20%"))
        self.assertTrue(month_headline(rep(102000, 370)).endswith("지난달보다 클릭이 3.7배로 늘었습니다."))
        self.assertNotIn("지난달", month_headline(rep(200000, 160, 5000, 3)))                             # 전달 클릭이 몇 번뿐
        self.assertNotIn("전환매출", build_monthly_text(up, "https://x"))
        self.assertEqual(_man(16_550_000), "1,655만 원")

    def test_month_first_line_in_plain_words(self):
        from monthly import month_lines
        rep = {"mode": "profit", "month": "2026-11", "totals": {"cost": 100000, "clk": 50, "sales": 270000}, "daily": []}
        out = month_lines(rep, ["광고비 100,000원, 네이버 표시 전환매출 270,000원 (ROAS 270%).", "다음"])
        self.assertEqual(out, ["11월에 광고비 100,000원으로 매출 270,000원이 잡혔습니다 (광고비의 2.7배).", "다음"])

    def test_efficiency_account_never_talks_about_profit(self):
        from optimize import budget_exhaustion
        camps = [{"nccCampaignId": "c1", "name": "캠", "useDailyBudget": True, "dailyBudget": 10000}]
        hourly = {"c1": {str(h): {"impCnt": 10, "salesAmt": 600, "clkCnt": 2} for h in range(0, 17)}}
        for mode, bad in (("efficiency", "이익"), ("leads", "이익")):
            out = budget_exhaustion(camps, hourly, {"c1": 10000}, {"c1": "감액"}, {"c1": 9500}, mode)
            self.assertNotIn(bad, out[0]["detail"])
        self.assertIn("이익이 나지 않는", budget_exhaustion(camps, hourly, {"c1": 10000}, {"c1": "감액"}, {"c1": 9500})[0]["detail"])


class MoneySafetyEngineTest(unittest.TestCase):
    """독립 검토에서 재현된 '돈 잃는' 판단들이 다시 생기지 않게."""

    def test_leads_vat_does_not_mark_average_keywords_down(self):
        from leads import apply_leads
        items = [Item(id=f"nkw-{i}", name=f"k{i}", level="keyword", clk=100, cost=10000, adgroup_id="grp-1") for i in range(4)]
        data = {"installed": True, "keywords": [{"id": f"nkw-{i}", "leads": 2, "visits": 60} for i in range(4)], "total": {"adLeads": 8, "leads": 8}}
        info = apply_leads(items, data, 0, 25.0, vat=True)
        self.assertTrue(info and info.get("used"))
        analyze(items, Settings(vat=True, margin=25.0))
        self.assertTrue(all(it.verdict == "유지" for it in items), [it.verdict for it in items])

    def test_tiny_sample_never_raises(self):
        it = Item(id="a", name="a", level="keyword", clk=5, cost=2500, conv=1, sales=300000)
        analyze([it, Item(id="b", name="b", level="keyword", clk=500, cost=250000, conv=10, sales=1000000)], Settings(min_clicks=30))
        self.assertNotEqual(it.verdict, "증액")

    def test_junk_words_do_not_block_buying_terms(self):
        from insights import junk_hit
        for term in ("따뜻한이불", "뜻깊은선물", "중고등수학학원", "재택근무의자", "케이크만들기키트", "무료주차한의원".replace("무료주차", " ")):
            self.assertFalse(any(junk_hit(w, term.lower()) for w in ("뜻", "중고", "재택", "만들기", "무료")), term)
        self.assertTrue(junk_hit("뜻", "텀블러 뜻"))
        self.assertTrue(junk_hit("중고", "중고 텀블러"))
        self.assertTrue(junk_hit("재택", "재택 부업"))

    def test_brand_keyword_below_top_not_left_at_down(self):
        from collect import mark_brand
        it = Item(id="b", name="유어팀 텀블러", level="keyword", rank=2.4, verdict="감액", suggested_bid=700, bid=1000)
        mark_brand([it], "유어팀 텀블러샵")
        self.assertEqual((it.verdict, it.suggested_bid), ("유지", 0))

    def test_no_forced_raise_when_target_cpc_is_lower(self):
        from collect import suggest_bids
        it = Item(id="k", name="k", level="keyword", bid=1000, clk=100, cost=100000, verdict="증액")
        it.extra["vpc"] = 800               # 목표 클릭 단가 600원 < 지금 1,000원

        class Api:
            def position_bids(self, *a, **k): return {}
        suggest_bids(Api(), "1", [it], Settings())
        self.assertEqual(it.verdict, "유지")

    def test_optimizer_respects_target_roas(self):
        from optimize import optimize_bids
        it = Item(id="k", name="k", level="keyword", bid=500, clk=200, cost=100000, verdict="감액", real_roas=4.2, profit=10000)

        class Api:
            def performance(self, cid, kid, bids, device="MOBILE"):
                return [{"bid": b, "clicks": b / 2, "cost": b * b / 20} for b in bids]
        optimize_bids(Api(), "1", [it], Settings(target_roas=500), [])
        self.assertNotEqual(it.verdict, "증액")


class KeywordExpansionSafetyTest(unittest.TestCase):
    def test_ai_keywords_skip_losing_groups_and_too_broad_terms(self):
        import collect
        from unittest import mock
        items = [Item(id="a", name="꽃", level="keyword", adgroup="좋음", adgroup_id="grp-g", campaign="c", verdict="유지", clk=50, cost=1000),
                 Item(id="b", name="꽃집", level="keyword", adgroup="나쁨", adgroup_id="grp-b", campaign="c", verdict="유지", clk=90, cost=1000),
                 Item(id="c", name="꽃다발", level="keyword", adgroup="나쁨", adgroup_id="grp-b", campaign="c", verdict="감액", clk=10, cost=9000)]

        class Api:
            def related_keywords(self, cid, hints):
                v = {"꽃배달": "900", "꽃": "990000", "꽃무료나눔": "5000"}
                return [{"relKeyword": h, "monthlyPcQcCnt": v.get(h, "0"), "monthlyMobileQcCnt": "0"} for h in hints]
        sent = {}

        def fake(groups, existing, business=""):
            sent["g"] = [g["adgroupId"] for g in groups]
            return [{"adgroupId": "grp-g", "keyword": "꽃배달"}, {"adgroupId": "grp-g", "keyword": "꽃무료나눔"}]
        with mock.patch.object(collect, "suggest_keywords", fake):
            out = collect.ai_keywords(Api(), "1", items, [], "", {})
        self.assertEqual(sent["g"], ["grp-g"])                               # 광고비 대부분이 감액인 그룹은 빼고
        self.assertEqual([k["term"] for k in out], ["꽃배달"])                 # '나눔' 같은 말은 시험 등록 안 함

    def test_positive_candidates_need_mostly_good_group(self):
        from optimize import positive_candidates
        terms = [{"adgroup": "grp-1", "term": "텀블러 각인", "imp": 100, "clk": 20, "cost": 5000}]
        items = [{"name": "a", "level": "keyword", "adgroupId": "grp-1", "adgroup": "g", "verdict": "유지", "cost": 1000},
                 {"name": "b", "level": "keyword", "adgroupId": "grp-1", "adgroup": "g", "verdict": "중단 검토", "cost": 9000}]
        self.assertEqual(positive_candidates(terms, items, {"grp-1": ("c", "g")}), [])


class AuditNumbersAndLeadsTest(unittest.TestCase):
    def test_fake_leads_beyond_naver_clicks_are_dropped_and_flagged(self):
        from leads import apply_leads
        items = [Item(id="nkw-v", name="v", level="keyword", clk=10, cost=5000, adgroup_id="grp-1"),
                 Item(id="nkw-o", name="o", level="keyword", clk=200, cost=50000, adgroup_id="grp-1")]
        data = {"installed": True, "keywords": [{"id": "nkw-v", "leads": 100, "visits": 100}, {"id": "nkw-o", "leads": 3, "visits": 150}],
                "total": {"adLeads": 103}}
        info = apply_leads(items, data, 0, 25.0)
        self.assertEqual(items[0].extra["leads"], 5)                      # 클릭 10번이면 문의는 5건까지만 믿음
        self.assertTrue(info["suspect"])
        self.assertFalse(info["used"])                                    # 가짜 의심 → 판단에 안 씀
        self.assertIn("가짜 신호", info["note"])

    def test_stop_row_counts_money_once_and_group_ids_change_with_content(self):
        from plan import build_plan
        rep = {"mode": "profit", "period": {"days": 14}, "settings": {"minClicks": 20}, "totals": {"cost": 1, "clk": 1},
               "items": [{"level": "keyword", "id": "k", "name": "k", "adgroup": "g", "cost": 140000, "clk": 80, "verdict": "중단 검토", "profit": -140000}],
               "negativeKeywords": [{"term": "a", "cost": 700}]}
        p = build_plan(rep)
        stop = next(x for x in p if x["kind"] == "stop")
        self.assertEqual((stop["saveDay"], stop["gainDay"]), (0, 10000))
        neg1 = next(x for x in p if x["kind"] == "neg")["id"]
        rep["negativeKeywords"] = [{"term": "b", "cost": 700}]
        self.assertNotEqual(neg1, next(x for x in build_plan(rep) if x["kind"] == "neg")["id"])

    def test_weekly_lines_do_not_claim_profit_without_tracking(self):
        from run import weekly_lines
        acts = [{"customerId": "1", "itemId": "k", "action": "bid_down", "doneAt": "2026-11-28T00:00:00Z",
                 "before": {"costPerDay": 10000, "profitPerDay": -10000}, "after": {"costPerDay": 6000, "profitPerDay": -6000}}]
        out = " ".join(weekly_lines(acts, "1", dt.date(2026, 11, 30), "efficiency"))
        self.assertNotIn("이익", out)
        self.assertIn("4,000원 절약", out)

    def test_month_compare_uses_per_day_when_lengths_differ(self):
        from mailer import compare_table
        html = compare_table({"cost": 280000, "clk": 280, "sales": 0}, {"cost": 310000, "clk": 310, "sales": 0}, "2월", "1월", True, (28, 31))
        self.assertIn("하루 평균", html)
        self.assertIn("10,000원", html)
        self.assertNotIn("▼", html.split("광고비")[1].split("</tr>")[0])   # 같은 하루 광고비면 줄었다고 하지 않음


class RestPlanTest(unittest.TestCase):
    def test_tells_operator_only_at_the_right_times(self):
        import watch
        plan = {"from": "2020-01-01", "to": "2020-01-04T08:30"}
        def kinds(day, hhmm, **live):
            got = watch.rest_plan_alerts(plan, dt.datetime.fromisoformat(f"{day}T{hhmm}:00+09:00"), live)
            self.assertTrue(all(a["level"] != "높음" for a in got))      # '높음'만 고객 메일로 감
            return [a["type"] for a in got]
        self.assertEqual(kinds("2019-12-31", "10:10", cost=500), [])
        self.assertEqual(kinds("2019-12-31", "21:10", cost=500), ["rest_off"])
        self.assertEqual(kinds("2020-01-02", "10:10", cost=500), ["rest_leak"])
        self.assertEqual(kinds("2020-01-02", "10:10", idle=True), [])
        self.assertEqual(kinds("2020-01-04", "06:10", idle=True), [])
        self.assertEqual(kinds("2020-01-04", "07:10", idle=True), ["rest_on"])
        self.assertEqual(kinds("2020-01-04", "09:10", idle=True), ["rest_late"])
        self.assertEqual(kinds("2020-01-04", "09:10", cost=0), [])          # 막 켜서 아직 0원
        self.assertEqual(kinds("2020-01-04", "11:10", cost=0), ["rest_late"])
        self.assertEqual(kinds("2020-01-04", "11:10", cost=900), [])
        self.assertEqual(kinds("2020-01-04", "11:10"), [])                  # 못 읽음
        self.assertEqual(kinds("2020-01-09", "11:10", idle=True), [])
        self.assertEqual(watch.rest_plan_alerts(None, dt.datetime(2020, 1, 1), {}), [])

    def test_idle_when_every_campaign_is_off(self):
        import watch
        class Api:
            def bizmoney(self, cid): return 5000
            def campaigns(self, cid): return [{"nccCampaignId": "c", "userLock": True}]
        live = {}
        self.assertEqual(watch.check_client(Api(), "1", dt.datetime(2020, 1, 4, 9), None, live), [])
        self.assertTrue(live["idle"])


class WatchPausedTest(unittest.TestCase):
    def test_paused_campaigns_are_not_watched(self):
        import watch
        seen = {}

        class Api:
            def campaigns(self, cid):
                return [{"nccCampaignId": "cmp-a", "status": "PAUSED"}, {"nccCampaignId": "cmp-b", "userLock": True},
                        {"nccCampaignId": "cmp-c", "status": "ELIGIBLE"}]

            def stats_breakdown(self, cid, ids, *a, **k):
                seen["ids"] = list(ids)
                return {}

            def __getattr__(self, n):
                return lambda *a, **k: {}
        try:
            watch.check_client(Api(), "1", dt.datetime(2026, 12, 2, 15, 0))
        except Exception:
            pass
        self.assertEqual(seen.get("ids"), ["cmp-c"])


class EmptyAccountTest(unittest.TestCase):
    def test_empty_account_is_not_reported_as_all_good(self):
        from setup_plan import setup_plan
        p = setup_plan({"itemCount": 0, "totals": {"cost": 0}, "period": {"days": 28}, "client": {"name": "x"}})
        self.assertEqual([r["area"] for r in p["items"]], ["광고 데이터"])
        self.assertEqual(p["items"][0]["status"], "todo")
        self.assertNotEqual(analyze([], Settings())["mode"], "profit")


class DeviceSetupTest(unittest.TestCase):
    def test_reads_weights_and_pc_mobile_target(self):
        from collect import device_setting, device_summary
        g1 = {"name": "a", "pcNetworkBidWeight": 100, "mobileNetworkBidWeight": 70,
              "targets": [{"targetTp": "PC_MOBILE_TARGET", "target": {"pc": True, "mobile": False}}]}
        g2 = {"name": "b", "pcNetworkBidWeight": 100, "mobileNetworkBidWeight": 100}
        d = device_summary([device_setting(g1, "c"), device_setting(g2, "c")])
        self.assertEqual((d["groups"], d["mobileOff"], d["pcOff"], d["mobileLow"], d["known"]), (2, 1, 0, 0, True))
        self.assertEqual(d["list"][0]["mobileOn"], False)
        from insights import breakdown_rows
        rows = breakdown_rows({"P": {"impCnt": 900, "clkCnt": 9, "salesAmt": 900}, "M": {"impCnt": 0, "clkCnt": 0, "salesAmt": 0}}, Settings(vat=False), "device")
        self.assertEqual({r["key"]: r["imp"] for r in rows}, {"PC": 900, "모바일": 0})


class ConsoleNumberAndHourlyTest(unittest.TestCase):
    def test_console_number_suffix_is_not_part_of_brand(self):
        from optimize import brand_name
        self.assertEqual(brand_name("가나상사2"), "가나상사")
        self.assertEqual(brand_name("가나상사 (2)"), "가나상사")
        self.assertEqual(brand_name("7번가피자"), "7번가피자")

    def test_unreadable_hourly_data_does_not_claim_budget_ran_out(self):
        from optimize import budget_exhaustion
        camps = [{"nccCampaignId": "c1", "name": "쇼핑", "useDailyBudget": True, "dailyBudget": 250000}]
        hourly = {"c1": {"00~01": {"impCnt": 900, "salesAmt": 250000, "clkCnt": 90}}}     # 시간대를 못 읽어 전부 0시로 모임
        self.assertEqual(budget_exhaustion(camps, hourly, {"c1": 250000}, {"c1": "유지"}, {"c1": 240000}), [])


class PlanStepsTest(unittest.TestCase):
    def test_rows_carry_where_steps_and_caution(self):
        from plan import build_plan
        rep = {"mode": "profit", "period": {"days": 28}, "settings": {"minClicks": 20}, "totals": {"cost": 1, "clk": 1},
               "items": [{"level": "keyword", "id": "k", "name": "현수막", "campaign": "C", "adgroup": "G", "cost": 90000, "clk": 60,
                          "bid": 1000, "suggestedBid": 700, "verdict": "감액"}],
               "shoppingProducts": [{"id": "nad-1", "name": "큰상품", "campaign": "쇼핑", "adgroup": "주요", "cost": 2800000, "clk": 750,
                                     "sales": 3700000, "verdict": "중단 검토"},
                                    {"id": "nad-2", "name": "잘팔림", "campaign": "쇼핑", "adgroup": "주요", "cost": 170000, "clk": 60,
                                     "sales": 2000000, "verdict": "증액"}]}
        p = {x["id"]: x for x in build_plan(rep)}
        self.assertIn("입찰가를 1,000원에서 700원으로 바꾸기", p["down:k"]["steps"])
        self.assertIn("광고그룹 'G'", p["down:k"]["where"])
        self.assertIn("끄지는 마세요", p["shopdown:nad-1"]["caution"])
        self.assertIn("10~20% 높게", p["shopup:nad-2"]["steps"])


class MarginUnconfirmedTest(unittest.TestCase):
    def test_selling_keyword_is_not_stopped_before_margin(self):
        from analyze import Settings, Item, judge
        s = Settings.from_dict({"margin": 25, "minClicks": 20, "marginConfirmed": False})
        it = Item(level="keyword", id="k", name="가나", campaign="C", cost=100000, clk=60, sales=100000)
        it.real = 100000; it.real_roas = 1.0; it.be = 4.0
        self.assertEqual(judge(it, s), "감액")
        s2 = Settings.from_dict({"margin": 25, "minClicks": 20})
        self.assertEqual(judge(it, s2), "중단 검토")
        it.real = 0
        self.assertEqual(judge(it, s), "중단 검토")      # 하나도 안 팔리면 마진과 상관없음


class MarginProofTest(unittest.TestCase):
    """마진율을 모르는 계정: 임시 25% 가 아니라 15~60% 어디서나 맞는 결론만 남김 (12-24 한 고객: 광고비의 3.4배를 판 키워드를 낮추라고 함)."""

    def _it(self, roas, verdict, clk=60, **kw):
        from analyze import Item
        it = Item(level="keyword", id="k", name="가나", campaign="C", cost=100000, clk=clk, sales=100000 * roas, conv=10, bid=1000, **kw)
        it.real, it.real_roas, it.be, it.verdict, it.suggested_bid = 100000 * roas, roas, 4.0, verdict, 700
        return it

    def test_only_margin_independent_verdicts_stay(self):
        from analyze import Settings, margin_guess, margin_proof
        s = Settings.from_dict({"margin": 25, "minClicks": 20, "marginConfirmed": False})
        loss, sells, grow_no, grow_yes, zero, few = items = [
            self._it(0.94, "감액"), self._it(3.4, "감액"), self._it(6.0, "증액"), self._it(12.0, "증액"),
            self._it(0, "중단 검토"), self._it(0, "감액", clk=5)]
        self.assertEqual(margin_proof(items, s), 2)
        self.assertEqual([i.verdict for i in items], ["감액", "유지", "유지", "증액", "중단 검토", "판단 보류"])
        self.assertIn("60%로 넉넉히", loss.note)
        self.assertEqual((sells.suggested_bid, few.suggested_bid, loss.suggested_bid), (0, 0, 700))
        self.assertTrue(sells.to_dict()["marginHeld"])
        self.assertNotIn("marginHeld", few.to_dict())
        self.assertTrue(margin_guess(s, "profit"))
        self.assertFalse(margin_guess(s, "leads"))
        self.assertFalse(margin_guess(Settings.from_dict({"margin": 25}), "profit"))
        base = Settings.from_dict({"margin": 25, "marginConfirmed": False, "marginUnknown": True, "baselineRoas": 300})
        self.assertFalse(margin_guess(base, "profit"))      # 시작 전 성과로 판단하는 계정은 그대로

    def test_shown_numbers_must_agree(self):
        """보정한 효율로는 손해여도 화면에 보이는 실제 판매가 60% 마진에서 남으면 '손해'라 하지 않음 (아크릴현판제작 2.94배)."""
        from analyze import Settings, margin_proof
        it = self._it(2.94, "감액"); it.real_roas = 1.66
        margin_proof([it], Settings.from_dict({"margin": 25, "minClicks": 20, "marginConfirmed": False}))
        self.assertEqual(it.verdict, "유지")

    def test_summary_and_plan_make_no_profit_claim(self):
        from analyze import Settings, margin_proof, rule_summary
        from plan import build_plan
        s = Settings.from_dict({"margin": 25, "minClicks": 20, "marginConfirmed": False})
        items = [self._it(3.4, "감액"), self._it(12.0, "증액")]
        items[1].profit, items[1].suggested_bid = 200000, 1200
        margin_proof(items, s)
        tot = {"cost": 200000, "sales": 1540000, "roas": 7.7, "real": 1540000, "profit": 185000, "clk": 120}
        text = " ".join(rule_summary({"mode": "profit", "totals": tot, "items": items, "breakEvenRoas": 4}, s, "키워드"))
        self.assertIn("결론이 달라지는 키워드 1개", text)
        rep = {"mode": "profit", "period": {"days": 28}, "settings": {"marginConfirmed": False}, "totals": tot, "items": [i.to_dict() for i in items]}
        plan = [p for p in build_plan(rep) if p["kind"] in ("up", "down")]
        self.assertEqual([p["kind"] for p in plan], ["up"])
        self.assertEqual(plan[0]["gainDay"], 0)
        self.assertNotIn("남은 돈", plan[0]["why"])

    def test_mail_for_untracked_and_stopped(self):
        from mailer import build_html, build_text, headline, subject_line
        day = dt.date(2026, 12, 24)
        rep = {"mode": "efficiency", "effReason": "noTracking", "client": {"name": "샵"}, "settings": {"margin": 25}, "items": [], "saving": 0, "lossCost": 0,
               "period": {"since": "2026-11-26", "until": "2026-12-23", "days": 28}, "tracking": {"status": "platform"},
               "totals": {"cost": 280000, "sales": 0, "profit": 0, "clk": 700, "imp": 9000}, "yesterday": {"cost": 0, "sales": 0, "clk": 0},
               "weekly": {"this": {"cost": 70000, "clk": 170}, "prev": {}}, "alerts": [], "plan": []}
        h = build_html(rep, "https://x", ["첫 줄"])
        for bad in ("마진 25%", "전환매출", "설정 안 됨", "약 0원"):
            self.assertNotIn(bad, h)
        for good in ("클릭 효율 기준", "셀 수 없음", "최근 7일 광고비", "70,000원"):
            self.assertIn(good, h)
        self.assertIn("아직 못 셈", build_html({**rep, "tracking": {"status": "missing"}}, "https://x", []))
        # 멈춘 고객: 제목 · 첫 줄이 멈췄다는 말, 같은 글이 두 번 나오지 않음, '몇만 원 줄이기'는 권하지 않음
        off = {**rep, "plan": [{"title": "낮추기", "why": "", "confidence": "높음", "saveDay": 5000, "gainDay": 0}],
               "alerts": [{"type": "stopped", "level": "주의", "days": 14, "title": "광고가 14일 넘게 멈춰 있습니다", "detail": "충전하면 다시 나갑니다."}]}
        self.assertEqual(subject_line(off, "샵", day), "[광고 리포트 ⚠️ 광고 14일 넘게 멈춤] 샵 님 · 12월 24일")
        self.assertEqual(headline(off), "광고가 14일 넘게 멈춰 있습니다. 다시 켜는 것이 먼저입니다.")
        lines = ["광고가 14일 넘게 멈춰 있습니다. 충전하면 다시 나갑니다.", "다른 말"]
        self.assertEqual(build_html(off, "https://x", lines).count("충전하면 다시 나갑니다."), 1)
        self.assertEqual(build_text(off, "https://x", lines).count("충전하면 다시 나갑니다."), 1)
        self.assertNotIn("오늘의 코멘트", build_html(off, "https://x", lines[:1]))
        al = lambda **a: subject_line({**rep, "alerts": [{"level": "높음", "detail": "", **a}]}, "샵", day)
        self.assertIn("⚠️ 충전금 약 2.8일치 남음]", al(type="balance", title="x", daysLeft=2.8))
        self.assertIn("⚠️ 광고 1일째 멈춤]", al(type="balance", title="충전금이 바닥나", daysLeft=0, stoppedDays=1))
        self.assertIn("⚠️ 어제 광고비가 평소의 2.5배]", al(title="어제 광고비가 평소의 2.5배"))
        self.assertIn("⚠️ 확인 필요]", al(title="아주 긴 캠페인 이름이 들어간 경고라서 제목에 못 넣음"))

    def test_subject_says_ad_cost_not_gain(self):
        from mailer import subject_line
        rep = {"mode": "profit", "settings": {"marginConfirmed": False}, "plan": [{"saveDay": 1000, "gainDay": 0}]}
        self.assertTrue(subject_line(rep, "샵", dt.date(2026, 12, 24)).endswith("한 달 광고비 약 3만 원 줄이기"))


class BaselineModeTest(unittest.TestCase):
    """마진율을 모르는 고객, 시작 전 실제 ROAS 를 기준선으로 판단"""
    def _it(self, real, cost=100000, clk=60):
        from analyze import Item
        it = Item(level="keyword", id="k", name="가나", campaign="C", cost=cost, clk=clk, sales=real)
        return it

    def test_settings_use_baseline_as_breakeven(self):
        from analyze import Settings
        s = Settings.from_dict({"margin": 25, "marginConfirmed": False, "marginUnknown": True, "baselineRoas": 400})
        self.assertEqual(s.baseline_roas, 400)
        self.assertAlmostEqual(s.margin, 25.0)
        s = Settings.from_dict({"margin": 25, "marginConfirmed": False, "marginUnknown": True, "baselineRoas": 250})
        self.assertAlmostEqual(s.margin, 40.0)
        # 마진을 확인했으면 기준선은 쓰지 않음 · 기준선이 너무 낮으면 쓰지 않음
        self.assertEqual(Settings.from_dict({"margin": 30, "marginConfirmed": True, "marginUnknown": True, "baselineRoas": 250}).baseline_roas, 0)
        self.assertEqual(Settings.from_dict({"marginConfirmed": False, "marginUnknown": True, "baselineRoas": 10}).baseline_roas, 0)

    def test_judge_against_baseline(self):
        from analyze import Settings, evaluate
        s = Settings.from_dict({"minClicks": 20, "marginConfirmed": False, "marginUnknown": True, "baselineRoas": 300})
        self.assertEqual(evaluate(self._it(600000), s).verdict, "증액")     # 기준선의 2배
        self.assertEqual(evaluate(self._it(320000), s).verdict, "유지")     # 기준선 근처
        self.assertEqual(evaluate(self._it(150000), s).verdict, "감액")     # 기준선의 절반, 팔리긴 하니 끄지 않고 낮춤
        self.assertEqual(evaluate(self._it(0), s).verdict, "중단 검토")     # 클릭 충분한데 하나도 안 팔림

    def test_summary_mentions_baseline_not_profit(self):
        from analyze import Settings, Item, analyze, rule_summary
        s = Settings.from_dict({"minClicks": 20, "marginConfirmed": False, "marginUnknown": True, "baselineRoas": 300})
        res = analyze([Item(level="keyword", id="k", name="가나", campaign="C", cost=100000, clk=60, sales=400000)], s)
        txt = " ".join(rule_summary(res, s))
        self.assertIn("기준선", txt)
        self.assertNotIn("남은 돈은", txt)


class FirstClientAuditTest(unittest.TestCase):
    """첫 고객 점검에서 나온 것들"""
    def test_one_big_order_does_not_raise(self):
        from analyze import Settings, Item, evaluate
        s = Settings.from_dict({"margin": 30, "minClicks": 30})
        it = Item(level="keyword", id="k", name="가나", campaign="C", cost=100000, clk=35, sales=3000000, conv=1)
        self.assertEqual(evaluate(it, s).verdict, "유지")
        it = Item(level="keyword", id="k", name="가나", campaign="C", cost=100000, clk=35, sales=3000000, conv=4)
        self.assertEqual(evaluate(it, s).verdict, "증액")

    def test_baseline_mode_keeps_near_average(self):
        from analyze import Settings, Item, evaluate
        s = Settings.from_dict({"minClicks": 20, "marginConfirmed": False, "marginUnknown": True, "baselineRoas": 400})
        it = Item(level="keyword", id="k", name="가나", campaign="C", cost=100000, clk=60, sales=300000, conv=5)   # 기준선의 0.75배
        self.assertEqual(evaluate(it, s).verdict, "유지")
        self.assertEqual(Settings.from_dict({"marginConfirmed": False, "marginUnknown": True, "baselineRoas": 2000}).baseline_roas, 0)
        self.assertEqual(Settings.from_dict({"marginConfirmed": False, "marginUnknown": True, "baselineRoas": 60}).baseline_roas, 0)

    def test_brand_terms_and_release(self):
        from analyze import Item
        from collect import mark_brand
        a = Item(level="keyword", id="a", name="스타라이트", campaign="C", cost=360000, clk=400, sales=0)
        b = Item(level="keyword", id="b", name="스타라이트 간판", campaign="C", cost=30000, clk=40, sales=0)
        c = Item(level="keyword", id="c", name="스타라이트 영화", campaign="C", cost=30000, clk=40, sales=0)
        mark_brand([a, b, c], "스타라이트")
        self.assertFalse(a.extra.get("brand"))       # 클릭 400번에 매출 0, 보호 풂
        self.assertTrue(b.extra.get("brand"))
        for it in (a, b, c):
            it.extra.pop("brand", None)
        mark_brand([a, b, c], "스타라이트", ["스타라이트간판"])
        self.assertTrue(b.extra.get("brand"))
        self.assertFalse(c.extra.get("brand"))       # 직접 지정했으면 그것만
        b.extra.pop("brand", None)
        mark_brand([b], "스타라이트", [])
        self.assertFalse(b.extra.get("brand"))       # '없음'

    def test_company_form_stripped_and_product_margin_order(self):
        from optimize import brand_name
        from analyze import Settings, Item
        self.assertEqual(brand_name("(주)스타라이트"), "스타라이트")
        self.assertEqual(brand_name("주식회사 스타라이트"), "스타라이트")
        s = Settings.from_dict({"productMargins": {"텀블러": 50, "텀블러 세트": 20}})
        it = Item(level="product", id="p", name="텀블러 세트 2개입", campaign="C")
        self.assertEqual(s.margin_for(it), 20)


class FirstClientAudit2Test(unittest.TestCase):
    def test_placeholder_conversion_value_uses_efficiency(self):
        from analyze import Settings, Item, analyze
        s = Settings.from_dict({"margin": 30, "minClicks": 20})
        items = [Item(level="keyword", id=f"k{i}", name=f"키워드{i}", campaign="C", cost=50000, clk=60, sales=2, conv=2) for i in range(3)]
        self.assertEqual(analyze(items, s)["mode"], "efficiency")      # 전환 1건에 1원, 실제 매출 아님
        items = [Item(level="keyword", id=f"k{i}", name=f"키워드{i}", campaign="C", cost=50000, clk=60, sales=90000, conv=2) for i in range(3)]
        self.assertEqual(analyze(items, s)["mode"], "profit")

    def test_free_in_any_order_is_buyer(self):
        from analyze import Settings
        from insights import negative_candidates
        items = [{"name": "임플란트", "level": "keyword", "adgroup": "G", "adgroupId": "g", "verdict": "중단 검토", "cost": 10000}]
        terms = [{"adgroup": "g", "term": t, "imp": 10, "clk": 5, "cost": 3000} for t in ("임플란트 상담무료", "간판 견적 무료", "당근 케이크 맛집", "무료 다운로드")]
        got = {x["term"]: x for x in negative_candidates(terms, items, {"g": ("C", "G")}, Settings())}
        for t in ("임플란트 상담무료", "간판 견적 무료", "당근 케이크 맛집"):
            self.assertNotEqual(got.get(t, {}).get("kind"), "junk", t)
        self.assertEqual(got["무료 다운로드"]["kind"], "junk")

    def test_calibrate_rate_ignores_off(self):
        import calibrate
        self.assertNotIn("off", calibrate.RATE_CUT_ACTIONS)


class AutopilotStageTest(unittest.TestCase):
    def test_stage(self):
        import datetime as dt
        from run import autopilot_stage
        on = {"autopilotOnAt": "2026-12-01"}
        self.assertEqual(autopilot_stage(on, dt.date(2026, 12, 1)), "warm1")
        self.assertEqual(autopilot_stage(on, dt.date(2026, 12, 14)), "warm14")
        self.assertEqual(autopilot_stage(on, dt.date(2026, 12, 15)), "start")
        self.assertEqual(autopilot_stage(on, dt.date(2026, 12, 16)), "")
        self.assertEqual(autopilot_stage({}, dt.date(2026, 12, 16)), "")

    def test_stage_tracked_is_one_week(self):
        """매출 · 문의가 잡히는 계정은 홈페이지가 7일만 지켜봄. 메일이 8일째에도 '늘리지 않습니다'라고 하던 것."""
        import datetime as dt
        from run import autopilot_stage
        on = {"autopilotOnAt": "2026-12-01"}
        for mode in ("profit", "leads"):
            self.assertEqual(autopilot_stage(on, dt.date(2026, 12, 7), mode), "warm7")
            self.assertEqual(autopilot_stage(on, dt.date(2026, 12, 8), mode), "start")
            self.assertEqual(autopilot_stage(on, dt.date(2026, 12, 9), mode), "")
        self.assertEqual(autopilot_stage(on, dt.date(2026, 12, 14), "efficiency"), "warm14")
        self.assertEqual(autopilot_stage({**on, "autopilotWarmEarly": True}, dt.date(2026, 12, 2), "profit"), "")

    def test_no_undo_button_promised(self):
        """고객이 직접 못 되돌리는 조치도 있음(한도 · 제외 키워드 등). 메일이 무조건 '버튼 하나로 되돌릴 수 있다'고 하지 않게."""
        here = Path(__file__).parent
        for f in ("mailer.py", "run.py"):
            self.assertNotIn("버튼 하나로 되돌릴", (here / f).read_text())


class AmbiguousBrandTest(unittest.TestCase):
    def test_flag_any_client(self):
        from analyze import Item
        from collect import ambiguous_brand
        kws = [Item(level="keyword", id="a", name="스타라이트", campaign="C", cost=300000, clk=300, sales=0),
               Item(level="keyword", id="b", name="스타라이트 영화", campaign="C", cost=50000, clk=60, sales=0)]
        self.assertIsNotNone(ambiguous_brand(kws, "스타라이트", None))
        self.assertIsNone(ambiguous_brand(kws, "스타라이트", ["스타라이트간판"]))        # 직접 지정했으면 안 띄움
        ok = [Item(level="keyword", id="a", name="유어팀 간판", campaign="C", cost=300000, clk=300, sales=900000)]
        self.assertIsNone(ambiguous_brand(ok, "유어팀", None))                       # 상호 검색이 잘 팔리면 정상

    def test_name_collision_terms_are_review_or_junk(self):
        from insights import JUNK_WORDS
        for w in ("영화", "다시보기", "줄거리"):
            self.assertIn(w, JUNK_WORDS)


class AutoBrakeLineTest(unittest.TestCase):
    def test_brake_message_reaches_mail(self):
        from run import run_autopilot
        class D:
            def call(self, m, p):
                return {"ok": True, "skipped": "자동 브레이크: 최근 3일 하루 광고비가 늘어 오늘은 바꾸지 않음", "done": []} if p.endswith("/bids") else {"ok": True, "done": []}
        line = run_autopilot(D(), "1")
        self.assertIn("자동 브레이크", line)


class SignalRestLogTest(unittest.TestCase):
    def test_rest_day_reason_is_logged_without_numbers(self):
        """이상 신호로 쉰 날도 실행 기록에 이유가 남고, 숫자는 가려짐."""
        import run
        from unittest import mock
        class D:
            def call(self, m, p):
                return {"ok": True, "skipped": "이상 신호가 있어 오늘은 바꾸지 않음 (어제 광고비가 평소의 3.1배)", "done": []}
        with mock.patch.object(run, "log") as lg:
            self.assertIn("이상 신호", run.run_autopilot(D(), "1"))
        text = " ".join(str(c.args[0]) for c in lg.call_args_list)
        self.assertIn("광고비가 평소의 #", text)
        self.assertNotIn("3.1", text)


class SplitRowsTest(unittest.TestCase):
    def test_both_shapes(self):
        from naver_api import _split_rows
        self.assertEqual(_split_rows({"id": "c", "breakdowns": [{"name": "P", "clkCnt": 3}]}, "pcMblTp")[0][0], "P")
        self.assertEqual(_split_rows({"id": "c", "breakdowns": [{"value": "13", "clkCnt": 3}]}, "hh24")[0][0], "13")
        self.assertEqual(_split_rows({"id": "c", "pcMblTp": "M", "clkCnt": 3}, "pcMblTp")[0][0], "M")
        self.assertEqual(_split_rows({"id": "c", "clkCnt": 3}, "hh24"), [])


class BizmoneyPlanTest(unittest.TestCase):
    def test_low_balance_is_first(self):
        from plan import build_plan
        from alerts import find_alerts
        daily = [{"date": f"2026-11-{d:02d}", "cost": 100000, "clk": 30, "conv": 1, "sales": 300000} for d in range(1, 15)]
        al = find_alerts(daily, has_conversion=True, bizmoney=50000)
        rep = {"mode": "profit", "period": {"days": 14}, "settings": {"minClicks": 20}, "totals": {"cost": 1, "clk": 1}, "alerts": al,
               "items": [{"level": "keyword", "id": "k", "name": "가나", "campaign": "C", "adgroup": "G", "cost": 900000, "clk": 600,
                          "bid": 1000, "suggestedBid": 700, "verdict": "감액"}]}
        p = build_plan(rep)
        self.assertEqual(p[0]["kind"], "money")
        self.assertIn("오늘 안에", p[0]["why"])
        self.assertNotIn("urgent", p[0])


class DarkWeekdayTest(unittest.TestCase):
    def test_weekend_zero(self):
        import datetime as dt
        from setup_plan import dark_weekdays
        start = dt.date(2026, 11, 2)   # 월요일
        daily = [{"date": (start + dt.timedelta(days=i)).isoformat(),
                  "cost": 0 if (start + dt.timedelta(days=i)).weekday() >= 5 else 100000} for i in range(21)]
        self.assertEqual(dark_weekdays(daily), ["토", "일"])
        self.assertEqual(dark_weekdays([{**d, "cost": 1000} for d in daily]), [])
        self.assertEqual(dark_weekdays([{**d, "cost": 0} for d in daily]), [])


class AgencyOwnerTest(unittest.TestCase):
    def test_agency_login_from_links(self):
        from accounts import load_accounts
        from naver_api import NaverAds

        class Stub(NaverAds):
            def get(self, path, customer_id=None, **params):
                return [{"clientCustomerId": 11, "clientLoginId": "가나", "managerLoginId": "agency1", "managerCustomerId": 99}]
        acc = load_accounts({"NAVER_API_KEY": "k", "NAVER_SECRET_KEY": "s", "NAVER_CUSTOMER_ID": "99"}, make=Stub)
        self.assertEqual(acc.agency["loginId"], "agency1")
        self.assertEqual(acc.agency["customerId"], "99")


class TopRankTest(unittest.TestCase):
    def test_no_raise_when_always_first(self):
        from analyze import Settings, Item
        from collect import suggest_bids
        s = Settings.from_dict({"margin": 30, "minClicks": 20})
        it = Item(level="keyword", id="nkw-1", name="가나", campaign="C", cost=100000, clk=200, sales=900000, bid=500, rank=1.0)
        it.verdict = "증액"; it.extra["vpc"] = 900

        class NoApi:
            def position_bids(self, *a, **k):
                return {}
        suggest_bids(NoApi(), "1", [it], s)
        self.assertEqual(it.verdict, "유지")
        self.assertIn("1.0위", it.note)


class ZeroTargetsWarnTest(unittest.TestCase):
    """분석할 계정이 0곳인 날은 조용히 끝내지 않고 결과 메일에 경고 (첫 묶음만, 같은 경고가 네 번 오지 않게)."""

    def test_first_shard_writes_warning(self):
        import tempfile
        import run as R
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "s.txt")
            with mock.patch.dict(os.environ, {"SUMMARY_FILE": p, "SHARD": "0", "SHARDS": "4", "DASHBOARD_URL": "", "DASHBOARD_TOKEN": ""}):
                R.report_zero(dt.date(2026, 12, 6))
            self.assertIn("0곳", open(p).read())
            q = os.path.join(d, "t.txt")
            with mock.patch.dict(os.environ, {"SUMMARY_FILE": q, "SHARD": "2", "SHARDS": "4", "DASHBOARD_URL": "", "DASHBOARD_TOKEN": ""}):
                R.report_zero(dt.date(2026, 12, 6))
            self.assertFalse(os.path.exists(q))


class RunawayTest(unittest.TestCase):
    """1시간마다: 오늘 광고비가 있는 키워드만 홈페이지로 넘김 (3배 · 전환 0 판단은 홈페이지가 다시 함)."""

    def test_candidates(self):
        from watch import runaway_candidates
        watch = [{"id": "nkw-1", "avg": 1000}, {"id": "nkw-2", "avg": 1000}]
        out = runaway_candidates(watch, {"nkw-1": {"salesAmt": 12000, "ccnt": 0}, "nkw-2": {"salesAmt": 0}})
        self.assertEqual(out, [{"id": "nkw-1", "today": 12000, "conv": 0.0}])


class MarketCalendarTest(unittest.TestCase):
    """시장 달력: 공휴일 · 기념일 · 작년 같은 때(이 계정)의 다음 2주 수요."""

    def test_events(self):
        from calendar_kr import events_of, upcoming, last_year_date
        names = {n for n, _ in events_of(2026)}
        for n in ("설날", "추석", "어린이날", "빼빼로데이", "블랙프라이데이", "크리스마스"):
            self.assertIn(n, names)
        self.assertEqual(dict(events_of(2026))["블랙프라이데이"], dt.date(2026, 11, 27))
        self.assertIn("크리스마스", [n for n, _ in upcoming(dt.date(2026, 12, 20))])
        self.assertEqual(last_year_date("추석", dt.date(2026, 9, 25)), dt.date(2025, 10, 6))

    def test_season_signal(self):
        from calendar_kr import season_signal

        class Api:
            def stats(self, cid, ids, a, b):
                d0, d1 = dt.date.fromisoformat(a), dt.date.fromisoformat(b)
                days = (d1 - d0).days + 1
                # 작년 12월 중순부터 매출이 2배 (성수기) · 크리스마스 앞뒤는 3배
                per = lambda d: 30000 if dt.date(2025, 12, 24) <= d <= dt.date(2025, 12, 26) else 20000 if d >= dt.date(2025, 12, 13) else 10000
                return {"c": {"convAmt": sum(per(d0 + dt.timedelta(days=i)) for i in range(days))}}
        s = season_signal(Api(), "1", ["c"], dt.date(2026, 12, 15))
        self.assertGreater(s["next14"], 0.5)
        self.assertIn("성수기", s["advice"])
        self.assertTrue(any(e["name"] == "크리스마스" and e["lift"] > 0.3 for e in s["events"]))
        self.assertIsNone(season_signal(type("A", (), {"stats": lambda *a: {}})(), "1", ["c"], dt.date(2026, 12, 15)))


class LearningTest(unittest.TestCase):
    """업체 간 학습: 홈페이지가 준 조정값을 이번 실행의 판단 기준에 더함 (범위 안으로)."""

    def test_apply(self):
        from run import apply_learning
        confs = {"1": {"tuning": {"upRatio": 1.3, "downRatio": 0.7, "step": 0.2}}, "2": {}}
        self.assertIn("증액", apply_learning(confs, {"upAdj": 0.1, "downAdj": -0.05}))
        self.assertEqual(confs["1"]["tuning"]["upRatio"], 1.4)
        self.assertEqual(confs["2"]["tuning"]["downRatio"], 0.65)
        self.assertEqual(apply_learning(confs, {"upAdj": 0, "downAdj": 0}), "")
        self.assertEqual(apply_learning(confs, None), "")


class LandingScoreTest(unittest.TestCase):
    """광고 페이지별 성적, 계정 평균 전환율의 절반도 안 되는 페이지를 광고비 큰 순으로."""

    def test_scores(self):
        from collect import landing_scores
        from analyze import Item
        items = [Item(id="k1", name="a", level="keyword", adgroup_id="g1", cost=100000, clk=400, conv=2),
                 Item(id="k2", name="b", level="keyword", adgroup_id="g2", cost=100000, clk=400, conv=20)]
        out = landing_scores([("https://a.kr/bad", "g1"), ("https://a.kr/good", "g2")], items)
        self.assertEqual([x["url"] for x in out], ["https://a.kr/bad"])
        self.assertEqual(landing_scores([("u", "g1")], [Item(id="k", name="a", level="keyword", adgroup_id="g1", cost=1, clk=10, conv=0)]), [])


class ReviewFixTest(unittest.TestCase):
    """검토 반영: 시장 달력은 같은 단위로만 비교 · 블랙프라이데이 날짜 · 시간대 배분안."""

    def test_same_unit(self):
        from calendar_kr import season_signal

        class Api:
            def stats(self, cid, ids, a, b):
                d0 = dt.date.fromisoformat(a)
                # 작년 기준 기간엔 매출이 있고, 다음 2주엔 클릭만 (매출 0), 예전엔 매출 ÷ 클릭으로 −99.7%
                if d0 < dt.date(2025, 12, 1):
                    return {"c": {"convAmt": 280000, "clkCnt": 280}}
                return {"c": {"convAmt": 0, "clkCnt": 140}}
        s = season_signal(Api(), "1", ["c"], dt.date(2026, 11, 30))
        self.assertEqual(s["metric"], "매출")
        self.assertEqual(s["next14"], -1.0)          # 같은 단위(매출)로 보면 진짜로 0 → −100%

    def test_black_friday(self):
        from calendar_kr import events_of
        self.assertEqual(dict(events_of(2030))["블랙프라이데이"], dt.date(2030, 11, 29))
        self.assertEqual(dict(events_of(2026))["블랙프라이데이"], dt.date(2026, 11, 27))


class SiteDownTest(unittest.TestCase):
    def test_site_down_vs_key_problem(self):
        import watch
        self.assertTrue(watch.site_down("홈페이지에 저장한 계정 키를 못 가져옴 (HTTP 500)"))
        self.assertTrue(watch.site_down("홈페이지에 저장한 계정 키를 못 가져옴 (URLError)"))
        self.assertFalse(watch.site_down("홈페이지에 저장한 계정 키를 못 가져옴 (HTTP 401), 연동 키"))
        self.assertFalse(watch.site_down(""))

    def test_alert_skips_without_mail_settings(self):
        import watch, datetime as dt
        from unittest import mock
        with mock.patch.dict(os.environ, {"REPORT_TO": "", "SMTP_USER": ""}):
            watch.alert_site_down("x (HTTP 500)", dt.datetime(2026, 12, 7, 2))    # 메일 설정 없으면 조용히 넘어감


class DetailBreakdownTest(unittest.TestCase):
    # 네이버 AD_DETAIL 줄: 날짜, 광고주, 캠페인, 그룹, 키워드, 소재, 비즈채널, 시간, 지역, 매체, PC/모바일, 노출, 클릭, 비용, 순위합, 조회
    AD = {"2026-12-06": [
        ["20261206", "1", "cmp-1", "grp-1", "nkw-a", "nad-1", "bsn-1", "9", "11", "27758", "M", "100", "10", "5000", "300", "0"],
        ["20261206", "1", "cmp-1", "grp-1", "nkw-a", "nad-1", "bsn-1", "21", "11", "27758", "P", "50", "2", "1200", "100", "0"],
        ["20261206", "1", "cmp-2", "grp-2", "nkw-b", "nad-2", "bsn-1", "9", "11", "27758", "M", "40", "4", "800", "80", "0"],
        ["garbage"]]}
    CONV = {"2026-12-06": [["20261206", "1", "cmp-1", "grp-1", "nkw-a", "nad-1", "bsn-1", "9", "11", "27758", "M", "1", "1", "2", "60000"]]}

    def test_hour_and_device_totals(self):
        from insights import detail_breakdown
        h, d, ok, bad = detail_breakdown(self.AD, self.CONV)
        self.assertEqual((ok, bad), (3, 1))
        self.assertEqual(h["9"]["clkCnt"], 14)
        self.assertEqual(h["9"]["salesAmt"], 5800)
        self.assertEqual(h["9"]["ccnt"], 2)
        self.assertEqual(h["9"]["convAmt"], 60000)
        self.assertEqual(d["P"]["clkCnt"], 2)
        self.assertEqual(d["M"]["impCnt"], 140)

    def test_column_order_shift_still_read(self):
        from insights import detail_breakdown
        shifted = {"d": [["20261206", "1", "cmp-1", "grp-1", "nkw-a", "nad-1", "bsn-1", "x", "13", "11", "27758", "P", "7", "3", "900"]]}
        h, d, ok, _ = detail_breakdown(shifted)
        self.assertEqual(ok, 1)
        self.assertEqual(h["13"]["clkCnt"], 3)
        self.assertEqual(d["P"]["salesAmt"], 900)

    def test_spike_day_says_why(self):
        from insights import spike_days
        base = {f"2026-11-{d:02d}": {"a": [1000 + d * 10, 10 + d % 3, 20000 + d * 100]} for d in range(1, 21)}
        one = lambda *v: spike_days({**base, "2026-11-25": {"a": list(v)}})
        self.assertEqual(spike_days(base), [])
        self.assertEqual(one(1000, 12, 40000), [])                     # 2배는 평소 흔들림
        seen = one(6000, 62, 130000)[0]                                 # 많이 보여서 많이 눌림: 의심 아님
        self.assertEqual((seen["why"], seen["odd"], seen["date"]), ("seen", False, "2026-11-25"))
        self.assertEqual(one(1000, 60, 130000)[0]["why"], "odd")        # 보인 것은 그대로인데 눌림만 5배
        self.assertEqual(one(1000, 12, 130000)[0]["why"], "price")      # 클릭 1번이 비쌌던 날
        self.assertFalse(one(200, 9, 130000)[0]["odd"])                  # 클릭 9번으로는 의심하지 않음
        new = spike_days({**base, "2026-11-25": {"a": [1000, 11, 21000], "b": [900, 80, 130000]}})[0]
        self.assertEqual((new["why"], new["newCamps"]), ("new", ["b"]))  # 처음 켠 캠페인은 견줄 평소가 없음

    def test_spike_report_reads_that_day_and_keeps_old_days(self):
        import collect as C
        import naver_api as N
        class Api:
            asked = 0
            def stats(self, cid, ids, a, b):
                Api.asked += 1
                hot = a == "2020-02-02"
                return {"c": {"impCnt": 900, "clkCnt": 60 if hot else 10, "salesAmt": 100000 if hot else 10000}}
            def stat_reports(self, cid, tp, days):
                return {d: [["x", "1", "c", "g", k, "ad", "b", h, "11", "1", "M", "50", n, c] for k, h, n, c in
                            ((("nkw-1", "14", "50", "90000"), ("-", "9", "10", "10000")) if d == "2020-02-02" else
                             tuple(("nkw-1", str(h), "2", "2000") for h in range(8, 20)))] for d in days}
        keep = dict(N.REPORT_STORE); N.REPORT_STORE.clear()
        try:
            run = lambda: C.spike_report(Api(), "9", {"c": "캠"}, {"nkw-1": "기장", "g": "쇼핑 그룹"}, dt.date(2020, 3, 1), True, {"c": 200000})
            (x,), guard = run()
            n = Api.asked
            run()
            self.assertEqual(Api.asked, n)                              # 지난날은 다시 묻지 않음
        finally:
            N.REPORT_STORE.clear(); N.REPORT_STORE.update(keep)
        self.assertEqual((x["date"], x["cost"], x["why"]), ("2020-02-02", 110000, "odd"))
        self.assertEqual(x["hours"], {"14": [50, 99000], "9": [10, 11000]})
        self.assertEqual([k["name"] for k in x["keys"]], ["기장", "쇼핑 그룹"])
        self.assertEqual(x["burst"], {"hour": 14, "clk": 50, "cost": 99000, "keys": ["기장"]})
        self.assertEqual(guard, [{"budget": 200000, "top": 10000, "to": 20000, "name": "캠"}])      # 튄 날은 빼고 평소 가장 많이 쓴 날의 1.5배

    def test_budget_guard_only_when_far_above_usual(self):
        from insights import budget_guard
        days = {f"d{i}": {"a": [100, 5, 20000 + i * 1000], "b": [10, 1, 500]} for i in range(10)}
        self.assertEqual(budget_guard(days, {"a": 60000}), [])                       # 여유가 두 배가 안 되면 그대로
        self.assertEqual([(x["id"], x["to"]) for x in budget_guard(days, {"a": 200000, "b": 30000})], [("a", 50000), ("b", 10000)])
        self.assertEqual(budget_guard({k: days[k] for k in ("d1", "d2")}, {"a": 200000}), [])      # 이틀로는 평소를 모름

    def test_spike_after_a_week_off_compares_with_days_before(self):
        from alerts import find_alerts, usual_days
        run, off = {"cost": 20000, "clk": 6}, {"cost": 0, "clk": 0}
        rows = [run] * 5 + [off] * 7 + [{"cost": 11000, "clk": 5}]
        self.assertFalse([a for a in find_alerts(rows + [{"cost": 32000, "clk": 7}], has_conversion=False) if "배" in a["title"]])
        self.assertIn("4.3배", find_alerts(rows + [{"cost": 80000, "clk": 20}], has_conversion=False)[0]["title"])      # 진짜 급증은 그대로 잡음
        self.assertEqual(len(usual_days(rows + [run])), 6)
        self.assertFalse([a for a in find_alerts([off] * 12 + [run, {"cost": 90000, "clk": 9}], has_conversion=False) if "배" in a["title"]])   # 하루치로는 평소를 모름

    def test_clicks_packed_in_one_hour(self):
        from insights import click_burst
        day = lambda **h: {k[1:]: [100, n, n * 1000] for k, n in h.items()}
        self.assertEqual(click_burst(day(h11=1, h16=6, h22=1, h23=1), {}), {"hour": 16, "clk": 6, "cost": 6000})
        self.assertIsNone(click_burst(day(h11=1, h16=4), {}))                                      # 4번은 우연일 수 있음
        self.assertIsNone(click_burst(day(h9=2, h10=2, h11=3, h14=3, h16=5, h20=3, h21=2), {}))    # 하루에 고루 눌린 날
        self.assertIsNone(click_burst(day(h11=1, h16=6, h22=1, h23=1), {"16": 200, "11": 40}))     # 원래 그 시간에 손님이 몰리는 가게

    def test_run_times_tells_when_each_campaign_ran(self):
        from insights import detail_index, run_times
        row = lambda h, imp, cost, c="cmp-1": ["x", "1", c, "grp-1", "nkw-a", "nad-1", "bsn-1", str(h), "11", "27758", "P", str(imp), "1", str(cost)]
        ix = detail_index({"2026-12-04": [row(9, 100, 1000), row(20, 30, 500)],      # 금
                           "2026-12-05": [],                                          # 토: 보고서는 있고 노출 0
                           "2026-12-07": [row(9, 80, 900), row(16, 20, 100)]})        # 월 (일요일 보고서는 못 받음)
        r = run_times(ix, {"cmp-1": "쇼핑", "cmp-2": "안 나간 것"}, {"cmp-1": 2000})
        self.assertEqual([x["name"] for x in r["rows"]], ["쇼핑"])
        c = r["rows"][0]
        self.assertEqual(c["weekday"], [100, None, None, None, 130, 0, None])          # 노출 0번(토)과 모름(일)을 나눔
        self.assertEqual((c["budget"], c["ranDays"], c["dayCost"]), (2000, 2, 1250))
        self.assertEqual(c["hours"][9], [180, 2, 1900])
        self.assertEqual(c["last"], {"date": "2026-12-07", "hours": {9: 80, 16: 20}})   # 시간 설정을 바꾼 다음 날 바로 확인
        self.assertIsNone(run_times({"kwdev": {}, "camphour": {}, "days": []}, {"cmp-1": "쇼핑"}, {}))

    def test_hours_turned_off_get_no_bid_advice(self):
        from insights import off_hours, live_hours, run_times
        from leads import segment_leads
        from plan import build_plan
        cell = lambda n: {"impCnt": n, "clkCnt": 1, "salesAmt": n}
        day = lambda *hs, c="c1": {c: {str(h): cell(20) for h in hs}}
        old = {f"2026-12-{d:02d}": day(9, 12, 20, 21) for d in range(1, 6)}
        new = {f"2026-12-{d:02d}": day(9, 12) for d in (6, 7, 8)}
        ix = {"camphour": {**old, **new}, "days": sorted({**old, **new})}
        self.assertEqual(off_hours(ix), [20, 21])
        self.assertEqual(run_times(ix, {"c1": "쇼핑"}, {})["rows"][0]["off"], [20, 21])
        self.assertEqual(off_hours({"camphour": {**old, "2026-12-06": day(9), "2026-12-07": day(9)}}), [])      # 이틀째는 아직 모름
        self.assertEqual(off_hours({"camphour": new}), [])                                                    # 견줄 앞 자료가 없음
        both = {d: {**v, **day(20, 21, c="c2")} for d, v in ix["camphour"].items()}
        self.assertEqual(off_hours({"camphour": both}), [])                                                   # 다른 캠페인이 그 시간에 나감
        self.assertEqual(off_hours({"camphour": both}, "c1"), [20, 21])
        rare = {d: {"c1": {**v["c1"], **({"3": cell(1)} if d < "2026-12-06" else {})}} for d, v in ix["camphour"].items()}
        self.assertNotIn(3, off_hours({"camphour": rare}))                                                    # 원래 드문 새벽
        self.assertEqual([r["key"] for r in live_hours([{"key": "09"}, {"key": "20"}], [20])], ["09"])
        rows = lambda: [{"key": f"{h:02d}", "cost": 10000, "clk": 100 if h < 20 else 10, "conv": 0, "sales": 0, "roas": 0, "profit": 0} for h in (9, 12, 20)]
        rep = {"mode": "efficiency", "period": {"days": 28}, "totals": {"cost": 30000, "clk": 210}, "items": [], "breakdown": {"hour": rows()}}
        ids = lambda r: [p["id"] for p in build_plan(r) if p["id"].startswith("cpc:hour")]
        self.assertEqual(ids(rep), ["cpc:hour:20~23시"])
        self.assertEqual(ids({**rep, "offHours": [20, 21]}), [])
        lead = {"byHour": [0] * 9 + [10] + [0] * 2 + [10] + [0] * 11}
        self.assertIn("20~23시", segment_leads(lead, {"hour": rows()})[0]["title"])
        self.assertFalse(any("20~23시" in x["title"] for x in segment_leads(lead, {"hour": rows()}, [20, 21])))

    def test_weekday_rows_count_impressions(self):
        from insights import weekday_rows
        rows = weekday_rows([{"date": "2026-12-04", "cost": 10, "clk": 1, "sales": 0, "imp": 70},
                             {"date": "2026-12-05", "cost": 0, "clk": 0, "sales": 0, "imp": 0}], Settings())
        self.assertEqual({r["key"]: r["imp"] for r in rows}["금"], 70)

    def test_timed_stop_is_not_budget_exhaustion(self):
        from optimize import budget_exhaustion
        hrs = lambda end, cost: {"c1": {str(h): {"impCnt": 10, "salesAmt": cost / (end - 8)} for h in range(9, end + 1)}}
        camp = [{"nccCampaignId": "c1", "name": "쇼핑", "useDailyBudget": True, "dailyBudget": 1000}]
        run = lambda past: budget_exhaustion(camp, hrs(16, 950), {"c1": 950}, {"c1": "증액"}, {"c1": 900}, "profit", past)
        self.assertEqual(len(run(None)), 1)
        self.assertEqual(run({f"2026-12-0{d}": hrs(16, 500) for d in (1, 2, 3)}), [])       # 돈이 남아도 늘 16시대까지
        old = {f"2026-12-0{d}": hrs(22, 500) for d in (1, 2, 3)}
        self.assertEqual(len(run(old)), 1)                                                  # 남은 날은 밤까지 나감 = 진짜 소진
        self.assertEqual(run({**{f"2026-12-0{d}": hrs(16, 500) for d in (4, 5, 6)}, **old}), [])   # 바꾼 지 사흘이면 알아봄

    def test_budget_just_lowered_or_schedule_just_set(self):
        from optimize import budget_exhaustion, budget_shift
        from plan import build_plan
        hrs = lambda end, cost: {"c1": {str(h): {"impCnt": 10, "salesAmt": cost / (end - 8)} for h in range(9, end + 1)}}
        camp = [{"nccCampaignId": "c1", "name": "쇼핑", "useDailyBudget": True, "dailyBudget": 1000}]
        run = lambda past, spent=950, avg=900: budget_exhaustion(camp, hrs(16, spent), {"c1": spent}, {"c1": "증액"}, {"c1": avg}, "profit", past)
        days = lambda *xs: {f"2026-12-{i + 1:02d}": hrs(*x) for i, x in enumerate(xs)}
        self.assertEqual(run(None, 1300), [])                                   # 어제 쓴 돈이 지금 예산보다 훨씬 많음 = 그 뒤에 낮춘 것
        self.assertEqual(len(run(None, 1100)), 1)                               # 네이버가 조금 넘겨 쓴 것은 소진
        self.assertFalse(run(None, 950, 1300)[0]["steady"])                     # 낮추기 전 돈이 섞인 평균으로 '늘 모자람'이라 하지 않음
        self.assertTrue(run(None)[0]["steady"])
        first = run(days(*[(22, 900)] * 5, (16, 950)))[0]                       # 이틀 전까지 밤까지 나감
        self.assertTrue(first["once"] and not first["steady"])
        self.assertIn("노출 시간을 새로 정하셨다면 정상", first["detail"])
        self.assertNotIn("추천합니다", first["detail"])
        self.assertEqual([p for p in build_plan({"budgetLimited": [first]}) if p.get("id", "").startswith("budget:")], [])
        self.assertEqual(run(days((22, 900), (16, 950), (16, 850), (16, 960))), [])     # 나흘째 같은 시각, 돈이 남은 날도 있음 = 시간 설정
        real = run(days((16, 950), (16, 970), (16, 960), (16, 990)))                # 같은 시각이어도 날마다 다 씀 = 진짜 소진
        self.assertTrue(real[0]["steady"])
        self.assertEqual(len(run(days((15, 950), (17, 850), (16, 960)))), 1)     # 멈추는 시각이 날마다 다름 = 진짜 소진

    def test_index_keyword_device_and_campaign_hours(self):
        from insights import detail_index
        ix = detail_index(self.AD)
        self.assertEqual(ix["kwdev"]["nkw-a"]["M"]["clkCnt"], 10)
        self.assertEqual(ix["kwdev"]["nkw-a"]["P"]["clkCnt"], 2)
        self.assertEqual(ix["camphour"]["2026-12-06"]["cmp-1"]["21"]["salesAmt"], 1200)


class NoEmDashTest(unittest.TestCase):
    def test_ai_text_has_no_long_dash(self):
        from ai import plain_text
        self.assertEqual(plain_text("텀블러 끄기, 한 달 21만 원"), "텀블러 끄기, 한 달 21만 원")
        self.assertNotIn("—", plain_text("가—나"))


def _footer_follows_autopilot(self):
    from mailer import build_html
    self.assertIn("자동 운영이 켜져 있어", build_html(self.rep, "https://x/r/a", [], autopilot=True))
    self.assertIn("자동 운영이 꺼져 있어", build_html(self.rep, "https://x/r/a", []))


ReportTest.test_footer_follows_autopilot = _footer_follows_autopilot


class CreativeAiOnlyForPlusTest(unittest.TestCase):
    def test_no_copy_keyword_ext_ai_without_plus(self):
        # 확장 운영이 꺼진 업체는 AI 새 문구 · 새 키워드 찾기 · 홍보 문구를 부르지 않음 (AI 비용)
        import collect
        called = []
        orig = (collect.suggest_ad_copy, collect.ai_keywords)
        collect.suggest_ad_copy = lambda *a, **k: called.append("copy") or {}
        collect.ai_keywords = lambda *a, **k: called.append("kw") or []
        try:
            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
                build_report(FakeAPI(), {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30), creative_ai=False)
            self.assertEqual(called, [])
            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
                build_report(FakeAPI(), {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30), creative_ai=True)
            self.assertIn("kw", called)                     # 켜진 업체는 그대로 부름
        finally:
            collect.suggest_ad_copy, collect.ai_keywords = orig


class NoShadowedConstantsTest(unittest.TestCase):
    def test_search_term_classifier_uses_its_own_prompt(self):
        # 12-01 ~ 12-12: 검색 의도 점수의 설정이 같은 이름으로 검색어 분류 설정을 덮어써, 분류가 늘 빈 결과였음
        import ai
        self.assertIn("buy", ai.INTENT_SYSTEM)
        self.assertIn("terms", ai.INTENT_SCHEMA["properties"])
        self.assertIn("items", ai.SCORE_SCHEMA["properties"])

    def test_no_module_level_name_assigned_twice(self):
        # 같은 이름을 모듈 맨 위에서 두 번 정하면 앞의 것이 조용히 사라짐 (위 사고), 모든 파일에서 막음
        import ast, glob
        here = os.path.dirname(os.path.abspath(__file__))
        for path in glob.glob(os.path.join(here, "*.py")):
            if os.path.basename(path).startswith("test_"):
                continue
            tree = ast.parse(open(path, encoding="utf-8").read())
            seen: dict[str, int] = {}
            for node in tree.body:
                names = []
                if isinstance(node, ast.Assign):
                    names = [t.id for t in node.targets if isinstance(t, ast.Name)]
                elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value is not None:
                    names = [node.target.id]
                elif isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                    names = [node.name]
                for n in names:
                    if n.isupper() or isinstance(node, (ast.FunctionDef, ast.ClassDef)):
                        self.assertNotIn(n, seen, f"{os.path.basename(path)}: '{n}' 를 {seen.get(n)}줄과 {node.lineno}줄에서 두 번 정함")
                        seen[n] = node.lineno


class AiCacheTest(unittest.TestCase):
    def test_scores_and_terms_not_asked_twice(self):
        import ai, tempfile
        path = os.path.join(tempfile.mkdtemp(), "c.json")
        asked = []

        def fake_json(system, user, schema, effort="low"):
            kws = json.loads(user.split("키워드: ", 1)[1])
            asked.append(list(kws))
            return {"items": [{"keyword": k, "score": 80} for k in kws]}
        with mock.patch.dict(os.environ, {"AI_CACHE_FILE": path, "DASHBOARD_TOKEN": "열쇠"}), mock.patch.object(ai, "_ask_json", fake_json), \
                mock.patch.object(ai, "_cache", None):
            self.assertEqual(ai.intent_scores(["침대", "매트리스"], "샵"), {"침대": 80, "매트리스": 80})
            self.assertEqual(ai.intent_scores(["침대", "소파"], "샵"), {"침대": 80, "소파": 80})
            self.assertEqual(asked, [["침대", "매트리스"], ["소파"]])      # 침대는 다시 묻지 않음
            ai.cache_save()
            ai._cache = None                                               # 다음 날 실행처럼 파일에서 다시 읽음
            self.assertEqual(ai.intent_scores(["매트리스"], "샵"), {"매트리스": 80})
            self.assertEqual(len(asked), 2)
            self.assertEqual(ai.intent_scores(["침대"], "다른샵"), {"침대": 80})   # 업체가 다르면 따로 물음
            self.assertEqual(len(asked), 3)

    def test_search_terms_cached_including_buy(self):
        import ai, tempfile
        path = os.path.join(tempfile.mkdtemp(), "c.json")
        calls = []

        class Resp:
            def __init__(self, terms):
                self.stop_reason = "end_turn"
                self.content = [type("B", (), {"type": "text", "text": json.dumps({"terms": [
                    {"term": t, "intent": "info" if "단점" in t else "buy", "why": "정보"} for t in terms]})})()]

        class Msgs:
            def create(self, **kw):
                terms = json.loads(kw["messages"][0]["content"].split("\n", 1)[1])["검색어"]
                calls.append(terms)
                return Resp(terms)
        fake = type("C", (), {"beta": type("B", (), {"messages": Msgs()})()})()
        with mock.patch.dict(os.environ, {"AI_CACHE_FILE": path}), mock.patch.object(ai, "_cache", None), \
                mock.patch.object(ai, "ai_ready", lambda: True), mock.patch.object(ai, "client", lambda: fake), \
                mock.patch.dict(sys.modules, {"anthropic": types.ModuleType("anthropic")}):
            self.assertEqual(set(ai.classify_search_terms(["침대 단점", "침대 가격"], ["침대"], "샵")), {"침대 단점"})
            self.assertEqual(set(ai.classify_search_terms(["침대 단점", "침대 가격", "침대 추천"], ["침대"], "샵")), {"침대 단점"})
            self.assertEqual(calls, [["침대 단점", "침대 가격"], ["침대 추천"]])   # 사려는 검색어(가격)도 다시 묻지 않음


class AiSchemaContractTest(unittest.TestCase):
    """AI 에 보낸 '답 형식'(schema)대로 답이 오면, 읽는 쪽이 그것을 실제로 읽어 내는지 기능마다 확인.
    12-01~12-12 검색어 분류가 '형식'과 '읽는 칸 이름'이 어긋나 매일 빈손이던 사고를 모든 AI 기능에서 막음."""
    VALUES = {"adId": "nad-1", "adgroupId": "grp-1", "adgroup": "그룹", "term": "침대 단점", "keyword": "침대추천",
              "headline": "원목 침대", "description": "튼튼한 원목 침대", "intent": "info", "why": "정보", "score": 80}

    @classmethod
    def sample(cls, schema, name=""):
        t = schema.get("type")
        if t == "object":
            return {k: cls.sample(v, k) for k, v in schema.get("properties", {}).items()}
        if t == "array":
            items = schema.get("items", {})
            if items.get("type") == "string":
                return ["짧은문구"]
            return [cls.sample(items, name)]
        if "enum" in schema:
            return cls.VALUES.get(name) if cls.VALUES.get(name) in schema["enum"] else schema["enum"][0]
        return cls.VALUES.get(name, 1 if t == "integer" else "짧은")

    def fake_client(self):
        test = self

        class Msgs:
            def create(self, **kw):
                schema = kw["output_config"]["format"]["schema"]
                body = json.dumps(test.sample(schema), ensure_ascii=False)
                return type("R", (), {"stop_reason": "end_turn", "content": [type("B", (), {"type": "text", "text": body})()]})()
        return type("C", (), {"beta": type("B", (), {"messages": Msgs()})()})()

    def test_every_json_ai_function_reads_its_own_schema(self):
        import ai
        cases = {
            "광고 문구": lambda: ai.suggest_ad_copy([{"adId": "nad-1", "campaign": "c", "adgroup": "그룹", "headline": "h",
                                                     "description": "d", "ctr": 0.01, "groupCtr": 0.02}]),
            "검색어 분류": lambda: ai.classify_search_terms(["침대 단점"], ["침대"], "샵"),
            "새 키워드": lambda: ai.suggest_keywords([{"adgroupId": "grp-1", "adgroup": "그룹"}], set(), "샵"),
            "홍보 문구": lambda: ai.extension_ideas([{"adgroup": "그룹"}]),
            "검색 의도 점수": lambda: ai.intent_scores(["침대추천"], "샵"),
        }
        with mock.patch.object(ai, "ai_ready", lambda: True), mock.patch.object(ai, "client", self.fake_client), \
                mock.patch.object(ai, "_cache", {}), mock.patch.dict(os.environ, {"AI_CACHE_FILE": ""}), \
                mock.patch.dict(sys.modules, {"anthropic": types.ModuleType("anthropic")}):
            for name, call in cases.items():
                with self.subTest(name):
                    self.assertTrue(call(), f"{name}: 형식대로 온 답을 읽지 못함 (형식과 읽는 칸 이름이 어긋남)")


class BreakdownUnsupportedTest(unittest.TestCase):
    def test_rejected_breakdown_not_asked_again_this_run(self):
        # 한 계정에서 네이버가 시간대 나눔을 거절하면, 이번 실행의 나머지 계정은 묻지 않고 상세 보고서로 (나눠 묻기 최대 40번 × 3 절약)
        from naver_api import NaverAds, NaverAdsError
        calls = []

        class Api(NaverAds):
            def __init__(self):
                pass

            def _stats_rows(self, cid, part, **params):
                calls.append(cid)
                raise NaverAdsError(400, "11001", "지원 안 함")
        saved = set(NaverAds.unsupported_breakdowns)
        NaverAds.unsupported_breakdowns.clear()
        try:
            api = Api()
            api.bad_stat_ids = set()
            api.no_conv_amt = False
            # 첫 거절도 실패로 올리지 않고 빈 결과 (상세 보고서가 대신 채움, '부가 분석 실패' 가짜 줄 없음)
            self.assertEqual(api.stats_breakdown("1", ["cmp-1"], "2026-11-01", "2026-11-28", "hh24"), {})
            self.assertEqual(api.stats_breakdown("2", ["cmp-2"], "2026-11-01", "2026-11-28", "hh24"), {})
            self.assertEqual(api.stats_breakdown_by_id("2", ["nkw-1"], "2026-11-01", "2026-11-28", "hh24"), {})
            self.assertEqual(calls, ["1"])
        finally:
            NaverAds.unsupported_breakdowns.clear()
            NaverAds.unsupported_breakdowns.update(saved)


class VerdictCountsTest(unittest.TestCase):
    def test_counts_and_never_raises(self):
        from run import verdict_counts
        rep = {"items": [{"id": "nkw-1", "verdict": "유지"}, {"id": "nkw-2", "verdict": "유지"},
                         {"id": "nkw-3", "verdict": "판단 보류"}, {"id": "grp-1", "verdict": "감액"}]}
        self.assertEqual(verdict_counts(rep), "유지 2 · 판단 보류 1")
        self.assertEqual(verdict_counts({"items": [object(), None]}), "키워드 없음")   # 12-14 사고: 모양이 달라도 멈추지 않음
        self.assertEqual(verdict_counts({}), "키워드 없음")

    def test_real_report_shape(self):
        # 실제 build_report 결과로도 돌려 봄 (테스트가 진짜 모양을 쓰지 않아 12-14 사고를 못 잡았음)
        from run import verdict_counts
        rep = build_report(FakeAPI(), {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30), use_ai=False)
        self.assertNotIn("실패", verdict_counts(rep))


class EffBacktestTest(unittest.TestCase):
    def test_counts_by_threshold_and_restores_setting(self):
        # 전환 추적 없는 계정: 최소 클릭 기준별로 '판정 → 다음 2주 적중'을 실제 숫자로 셈 (판단 기준은 건드리지 않음)
        import analyze, random
        from optimize import eff_backtest
        rng = random.Random(1)
        items = []
        for g in range(3):
            for k in range(8):
                it = Item(id=f"nkw-{g}-{k}", name="k", level="keyword", campaign="c", adgroup=f"g{g}")
                it.adgroup_id = f"grp-{g}"
                items.append(it)
        stats = []
        for _ in range(5):
            d = {}
            for it in items:
                clk = rng.randint(2, 25)
                cpc = 1600 if it.id.endswith("0") else 500            # 늘 비싼 키워드 → 감액이 다음 2주에도 맞아야
                imp = clk * (60 if it.id.endswith("0") else 30)               # 비싼 키워드는 클릭률도 낮음
                d[it.id] = {"impCnt": imp, "clkCnt": clk, "salesAmt": clk * cpc, "avgRnk": 3}
            stats.append(d)
        before = analyze.EFF_MIN_CLICKS
        r = eff_backtest(items, Settings(), stats)
        self.assertEqual(analyze.EFF_MIN_CLICKS, before)
        self.assertEqual(list(r), ["30", "20", "15", "10", "5"])
        self.assertGreaterEqual(r["5"]["judged"], r["30"]["judged"])       # 기준을 낮추면 판정이 늘어남
        self.assertGreater(r["10"]["down"], 0)
        self.assertEqual(r["10"]["down_ok"], r["10"]["down"])              # 늘 비싼 키워드는 다음 기간에도 비쌈
        self.assertIsNone(eff_backtest(items, Settings(), None))


class IntentLowHeldTest(unittest.TestCase):
    def test_low_intent_cuts_even_when_held_but_needs_a_few_clicks(self):
        # 클릭이 적어 '판단 보류'인 키워드도 검색 의도가 약하고 비싸게 사면 감액 (클릭 5번 이상). 의도가 강하거나 싸면 그대로
        from analyze import apply_intent, INTENT_LOW_MIN_CLICKS
        s = Settings(min_clicks=30)

        def kw(name, clk, cost, verdict="판단 보류"):
            it = Item(id=f"nkw-{name}", name=name, level="keyword", campaign="c")
            it.clk, it.cost, it.verdict, it.bid = clk, cost, verdict, 500
            return it
        a, b, c, d = kw("무료 도안", 8, 8000), kw("침대 가격", 8, 8000), kw("뜻", 3, 3000), kw("싼말", 8, 2000)
        base = kw("기준", 200, 100000, "유지")                       # 계정 평균 클릭당 약 500원
        apply_intent([a, b, c, d, base], {"무료 도안": 10, "침대 가격": 90, "뜻": 10, "싼말": 10}, s)
        self.assertEqual(INTENT_LOW_MIN_CLICKS, 5)
        self.assertEqual(a.verdict, "감액")          # 의도 약함 · 클릭 8 · 비쌈
        self.assertEqual(b.verdict, "판단 보류")     # 의도 강함
        self.assertEqual(c.verdict, "판단 보류")     # 클릭 3번은 너무 적음
        self.assertEqual(d.verdict, "판단 보류")     # 싸게 사는 클릭


class EffDownThinTest(unittest.TestCase):
    def test_expensive_thin_keyword_cut_from_20_clicks_but_never_raised(self):
        # 클릭이 30번 안 돼 '판단 보류'였던 키워드도, 20번 넘고 비싸게 사는데 덜 눌리면 감액. 좋아 보여도 올리지는 않음
        from analyze import judge_efficiency, EFF_DOWN_MIN_CLICKS
        s = Settings(min_clicks=30, margin=30)

        def kw(i, clk, imp, cost):
            it = Item(id=f"nkw-{i}", name=f"k{i}", level="keyword", campaign="c", adgroup="g", adgroup_id="grp-1")
            it.clk, it.imp, it.cost, it.bid = clk, imp, cost, 500
            return it
        base = [kw(f"b{n}", 100, 2000, 50000) for n in range(3)]     # 그룹 평균 클릭당 500원 · 클릭률 5%
        dear, cheap, few = kw("dear", 22, 1000, 22000), kw("cheap", 22, 200, 4400), kw("few", 15, 1000, 15000)
        judge_efficiency(base + [dear, cheap, few], s)
        self.assertEqual(EFF_DOWN_MIN_CLICKS, 20)
        self.assertEqual(dear.verdict, "감액")          # 클릭당 1,000원 · 클릭률 2.2%
        self.assertEqual(cheap.verdict, "판단 보류")    # 싸고 잘 눌려도 증액은 30번부터
        self.assertEqual(few.verdict, "판단 보류")      # 15번은 너무 적음


class BidOnlyTest(unittest.TestCase):
    def test_top_seat_is_not_a_bad_keyword(self):
        # 같은 '감액'이라도 1위 자리값(입찰가만 낮추면 됨)과 비싸고 덜 눌리는 것(나쁜 키워드)을 구분해 홈페이지로 보냄
        from analyze import apply_intent, judge_efficiency
        s = Settings(min_clicks=30, margin=30)

        def kw(i, imp, cost, rank):
            it = Item(id=f"nkw-{i}", name=i, level="keyword", campaign="c", adgroup="g", adgroup_id="grp-1")
            it.clk, it.imp, it.cost, it.rank = 100, imp, cost, rank
            return it
        base = [kw(f"b{n}", 2000, 50000, 3) for n in range(4)]
        top, bad = kw("top", 1000, 65000, 1.2), kw("bad", 4000, 100000, 1.2)
        items = base + [top, bad]
        judge_efficiency(items, s)
        self.assertEqual((top.verdict, top.to_dict().get("bidOnly")), ("감액", True))
        self.assertEqual((bad.verdict, bad.to_dict().get("bidOnly")), ("감액", None))
        apply_intent(items, {"top": 10}, s)
        self.assertNotIn("bidOnly", top.to_dict())      # 정보만 찾는 검색어면 입찰가만의 문제가 아님


class EffGroupPoolTest(unittest.TestCase):
    def test_thin_keywords_judged_together_by_adgroup(self):
        # 하나씩은 클릭이 적어 판단 보류지만, 같은 광고그룹끼리 묶으면 30번이 넘고 비싸게 사는데 덜 눌림 → 묶음 전체 감액
        from analyze import judge_efficiency, EFF_GROUP_POOL
        s = Settings(min_clicks=30, margin=30)

        def kw(i, clk, imp, cost, gid):
            it = Item(id=f"nkw-{i}", name=f"k{i}", level="keyword", campaign="c", adgroup=gid, adgroup_id=gid)
            it.clk, it.imp, it.cost, it.bid = clk, imp, cost, 500
            return it
        base = [kw(f"b{n}", 100, 2000, 50000, "grp-a") for n in range(3)]           # 계정 평균 클릭당 약 500원 · 클릭률 5%
        dear = [kw(f"d{n}", 8, 400, 8000, "grp-d") for n in range(4)]               # 묶으면 32번 · 클릭당 1,000원 · 2%
        cheap = [kw(f"c{n}", 8, 100, 2400, "grp-c") for n in range(4)]              # 싸고 잘 눌림
        tiny = [kw("t1", 2, 100, 4000, "grp-t"), kw("t2", 2, 100, 4000, "grp-t")]   # 클릭 2번은 묶음에도 안 넣음
        judge_efficiency(base + dear + cheap + tiny, s)
        self.assertEqual(EFF_GROUP_POOL, 3)
        self.assertEqual({k.verdict for k in dear}, {"감액"})
        self.assertEqual({k.verdict for k in cheap}, {"판단 보류"})
        self.assertEqual({k.verdict for k in tiny}, {"판단 보류"})


class RankTableTest(unittest.TestCase):
    def test_rank_table_answers_with_conversions_not_rank(self):
        # '1위로 올려 주세요'에 순위가 아니라 전환으로 답하는 표: 1 · 2 · 3위 입찰가, 예상 클릭 · 광고비 · 클릭률 · 전환 · 전환당 비용
        from optimize import rank_table

        class Api:
            def position_bids(self, cid, targets, device="MOBILE", chunk=50):
                p = next(iter(targets.values()))
                return {k: {1: 1000, 2: 1100, 3: 600}[p] for k in targets}     # 1위 < 2위 로 뒤집힌 예상치

            def performance(self, cid, kid, bids, device="MOBILE"):
                return [{"bid": b, "clicks": b * 0.1, "cost": b * b * 0.1 * 0.8, "impressions": 10000} for b in bids]
        it = Item(id="nkw-1", name="잔디", level="keyword", clk=100, cost=50000, conv=4, bid=500, rank=3.2)
        out = rank_table(Api(), "1", [it], Settings(margin=30, vat=False), [], has_conv=True)
        self.assertEqual(len(out), 1)
        r = out[0]
        self.assertEqual([x["label"] for x in r["rows"]], ["1위", "2위", "3위"])
        self.assertEqual(r["rows"][0]["bid"], r["rows"][1]["bid"])            # 1위는 2위보다 싸지 않게
        self.assertEqual(r["now"]["bid"], 500)
        self.assertIsNotNone(r["rows"][0]["conv"])
        self.assertIn("전환", r["say"])
        out2 = rank_table(Api(), "1", [it], Settings(margin=30, vat=False), [], has_conv=False)
        self.assertIsNone(out2[0]["rows"][0]["conv"])                          # 전환 추적이 없으면 전환을 지어내지 않음
        self.assertIn("클릭", out2[0]["say"])


class CtrDiagTest(unittest.TestCase):
    def test_separates_copy_problem_from_low_rank(self):
        # 순위가 낮아 덜 눌리는 것(입찰가 문제)과, 순위에 비해서도 덜 눌리는 것(문구 · 연관성 문제)을 가름
        from optimize import ctr_diagnosis

        def kw(i, rank, imp, ctr):
            return Item(id=f"nkw-{i}", name=f"k{i}", level="keyword", rank=rank, imp=imp, clk=round(imp * ctr), cost=imp)
        normal = [kw(f"n{r}{j}", r, 2000, 0.06 * r ** -0.8) for r in (1, 2, 3, 5, 8) for j in range(3)]
        bad = kw("bad", 1.0, 3000, 0.02)               # 1위인데 2% (1위 보통 6%)
        deep = kw("deep", 8.0, 3000, 0.06 * 8 ** -0.8)  # 8위라 낮을 뿐, 그 순위로는 보통
        star = kw("star", 5.0, 3000, 0.05)              # 5위인데 5% (5위 보통 1.7%)
        out = ctr_diagnosis(normal + [bad, deep, star])
        self.assertEqual([x["name"] for x in out["low"]], ["kbad"])
        self.assertEqual([x["name"] for x in out["high"]], ["kstar"])
        self.assertIn("kdeep", [x["name"] for x in out["rankOnly"]])
        self.assertAlmostEqual(out["curve"]["1"], 0.06, delta=0.01)


class WeakGroupTest(unittest.TestCase):
    def test_weak_group_is_rank_adjusted(self):
        # 문구 하나뿐인 그룹: 1위인데 덜 눌리면 '문구 문제'로 잡고, 8위라 덜 눌리는 그룹은 잡지 않음
        from optimize import weak_groups

        def kw(i, gid, rank, imp, ctr):
            return Item(id=f"nkw-{i}", name=f"k{i}", level="keyword", adgroup_id=gid, rank=rank, imp=imp, clk=round(imp * ctr), cost=imp)
        base = [kw(f"n{r}{j}", f"grp-n{r}", r, 2000, 0.06 * r ** -0.8) for r in (1, 2, 3, 5, 8) for j in range(3)]
        top_bad = [kw("b1", "grp-bad", 1.0, 3000, 0.02), kw("b2", "grp-bad", 1.2, 2000, 0.025)]
        deep = [kw("d1", "grp-deep", 8.0, 3000, 0.06 * 8 ** -0.8)]
        out = weak_groups(base + top_bad + deep)
        self.assertIn("grp-bad", out)
        self.assertIn("kb1", out["grp-bad"])
        self.assertNotIn("grp-deep", out)
        self.assertFalse([g for g in out if g.startswith("grp-n")])


class LenientExpandTest(unittest.TestCase):
    def test_held_accounts_still_get_new_keyword_candidates(self):
        # 전환 추적 없이 키워드가 모두 '판단 보류'인 계정(스타라이트): 예전엔 '잘 되는 그룹'이 없어 새 키워드 후보가 0개였음
        from optimize import positive_candidates
        items = [{"name": f"k{i}", "level": "keyword", "adgroupId": "grp-a", "adgroup": "grp-a", "verdict": "판단 보류", "cost": 1000} for i in range(5)]
        items += [{"name": "bad", "level": "keyword", "adgroupId": "grp-b", "adgroup": "grp-b", "verdict": "감액", "cost": 9000}]
        terms = [{"adgroup": g, "term": t, "imp": 100, "clk": 8, "cost": 800} for g, t in (("grp-a", "잔디 시공"), ("grp-b", "잔디 가격"))]
        names = {"grp-a": ("c", "A"), "grp-b": ("c", "B")}
        self.assertEqual(positive_candidates(terms, items, names), [])
        got = positive_candidates(terms, items, names, lenient=True)
        self.assertEqual([x["term"] for x in got], ["잔디 시공"])          # 줄이라는 판정이 많은 그룹(B)은 여전히 빼


class FewConvTest(unittest.TestCase):
    def test_few_sales_on_many_keywords_stay_efficiency(self):
        # 스타라이트 12-19: 키워드 264개에 전환 몇 건이 잡히자 이익 기준으로 바뀌어 '중단 검토'가 나오고 자동 운영이 통째로 멈췄음
        from analyze import analyze
        s = Settings(margin=30)

        def kw(i, conv=0, sales=0):
            it = Item(id=f"nkw-{i}", name=f"k{i}", level="keyword", campaign="c", adgroup="g", adgroup_id="grp-1")
            it.clk, it.imp, it.cost, it.conv, it.sales = 40, 1000, 20000, conv, sales
            return it
        few = [kw(i) for i in range(40)] + [kw("s", 2, 100000)]
        self.assertEqual(analyze(few, s)["mode"], "efficiency")
        self.assertFalse([i for i in few if i.verdict == "중단 검토"])
        many = [kw(i) for i in range(40)] + [kw(f"s{j}", 2, 100000) for j in range(3)]
        self.assertEqual(analyze(many, s)["mode"], "profit")             # 전환 6건이면 이익 기준
        small = [kw(i) for i in range(5)] + [kw("s", 1, 100000)]
        self.assertEqual(analyze(small, s)["mode"], "profit")            # 작은 계정은 그대로


class DashRedirectTest(unittest.TestCase):
    def test_follows_moved_site_with_same_method_only_to_ur_team(self):
        # 12-14 밤 홈페이지가 새 주소로 옮겨 옛 주소가 301 을 돌려주자, POST 가 GET 으로 바뀌어 405 로 리포트 · 감지가 멈춤
        import dashhttp
        h = dashhttp._Keep()
        req = urllib.request.Request("https://website.example.workers.dev/ads/api/clients", data=b'{"a":1}', method="POST",
                                     headers={"Authorization": "Bearer k", "Content-Type": "application/json"})
        nr = h.redirect_request(req, None, 301, "Moved", {}, "https://app.ur-team.com/ads/api/clients")
        self.assertEqual(nr.get_method(), "POST")                       # 방식 · 내용 · 연동 키를 그대로
        self.assertEqual(nr.data, b'{"a":1}')
        self.assertEqual(dict(nr.header_items()).get("Authorization"), "Bearer k")
        self.assertIsNone(h.redirect_request(req, None, 301, "Moved", {}, "https://evil.example.com/x"))   # 다른 곳엔 키를 안 보냄
        self.assertIsNone(h.redirect_request(req, None, 301, "Moved", {}, "http://app.ur-team.com/x"))     # https 만
        self.assertTrue(dashhttp.trusted("https://ur-team.com/a") and not dashhttp.trusted("https://ur-team.com.evil.io/a"))


class MailHeadlineTest(unittest.TestCase):
    """받은편지함에서 열기 전에 보이는 것: 제목 · 미리보기 한 줄 · 본문 맨 위 결론 (대시보드 맨 위 줄과 같은 숫자)."""

    def setUp(self):
        self.rep = build_report(FakeAPI(), {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30))

    def test_short_won(self):
        from mailer import _man
        self.assertEqual([_man(v) for v in (9_500, 30_107, 421_500, 1_300_000, -96_500)],
                         ["9,500원", "3만 원", "42만 원", "130만 원", "-9.7만 원"])

    def test_plan_month_matches_dashboard(self):
        from mailer import plan_month
        want = round(sum(max(x.get("saveDay") or 0, x.get("gainDay") or 0) for x in self.rep["plan"]) * 30)
        self.assertEqual(plan_month(self.rep), want)

    def test_subject_carries_effect(self):
        from mailer import subject_line, plan_month, _man
        s = subject_line(self.rep, "샵1", dt.date(2026, 12, 1))
        self.assertTrue(s.startswith("[광고 리포트"))
        self.assertIn("샵1 님 · 12월 01일", s)
        self.assertIn(f"한 달 +{_man(plan_month(self.rep))}", s)
        self.assertIn("주간 광고 리포트", subject_line(self.rep, "샵1", dt.date(2026, 12, 1), weekly=True))
        empty = {**self.rep, "plan": [], "alerts": []}
        self.assertEqual(subject_line(empty, "샵1", dt.date(2026, 12, 1)), "[광고 리포트] 샵1 님 · 12월 01일")

    def test_headline_in_preview_body_and_text(self):
        from mailer import headline
        h = headline(self.rep)
        self.assertRegex(h, r"^광고비 .+으로 매출 .+\. 할 일 [1-5]개만 하면 한 달 약 .+ 더 남습니다\.$")
        html_ = build_html(self.rep, "https://x/r/tok", ["a"])
        import html as _h
        self.assertEqual(html_.count(_h.escape(h)), 2, "미리보기(숨김) 한 번 + 본문 맨 위 한 번")
        self.assertLess(html_.index("display:none"), html_.index("max-width:600px"), "미리보기는 본문보다 앞에")
        self.assertIn(h, build_text(self.rep, "https://x", ["a"]))
        self.assertNotIn("—", h)

    def test_headline_without_margin_or_plan(self):
        from mailer import headline
        nm = {**self.rep, "settings": {**self.rep["settings"], "marginConfirmed": False}}
        self.assertTrue(headline(nm).endswith("줄일 수 있습니다."))      # 마진율을 모르면 '이득'이 아니라 줄어드는 광고비로
        self.assertNotIn("효과가", headline(nm))
        self.assertTrue(headline({**self.rep, "plan": []}).endswith("오늘은 바꿀 것이 없습니다."))
        lead = {**self.rep, "mode": "leads", "leads": {"matched": 7, "cpl": 1000}}
        self.assertIn("문의 7건", headline(lead))


class MonthlyMailHeadlineTest(unittest.TestCase):
    """월간 메일: 지난달과 견준 결론 한 줄 (하루 평균 · 이익을 모르면 매출로 · 손해 달끼리는 비율을 말하지 않음)."""

    def rep(self, **kw):
        base = {"month": "2026-02", "mode": "profit", "settings": {"margin": 25, "marginConfirmed": True},
                "period": {"days": 28}, "totals": {"cost": 400_000, "clk": 900, "sales": 1_400_000, "profit": 56_000},
                "prevMonth": {"month": "2026-01", "days": 31, "cost": 450_000, "clk": 1000, "sales": 1_300_000, "profit": 31_000}}
        base.update(kw)
        return base

    def test_profit_up_per_day(self):
        from mailer import month_headline, monthly_subject
        r = self.rep()       # 하루 평균 2,000원 vs 1,000원 → 100% 늘어남 (합계로 보면 81%)
        self.assertEqual(month_headline(r), "2월 광고비 40만 원으로 매출 140만 원, 지난달보다 남은 돈이 100% 늘었습니다.")
        self.assertEqual(monthly_subject(r, "샵"), "[월간 광고 보고서] 샵 님 · 2026년 2월 · 남은 돈 +100%")

    def test_no_margin_uses_sales_and_loss_says_no_ratio(self):
        from mailer import month_headline, monthly_subject
        nm = self.rep(settings={"margin": 25, "marginConfirmed": False})
        self.assertIn("지난달보다 매출이", month_headline(nm))
        loss = self.rep(totals={"cost": 400_000, "clk": 900, "sales": 1_000_000, "profit": -10_000})
        self.assertEqual(month_headline(loss), "2월 광고비 40만 원으로 매출 100만 원.")
        self.assertEqual(monthly_subject(loss, "샵"), "[월간 광고 보고서] 샵 님 · 2026년 2월")
        first = self.rep(prevMonth={})
        self.assertEqual(monthly_subject(first, "샵"), "[월간 광고 보고서] 샵 님 · 2026년 2월")

    def test_leads_and_clicks(self):
        from mailer import month_headline
        self.assertTrue(month_headline(self.rep(mode="leads", leads={"matched": 12, "cpl": 3000})).startswith("2월 광고비 40만 원으로 문의 12건"))
        self.assertIn("지난달보다 클릭이", month_headline(self.rep(mode="efficiency", totals={"cost": 400_000, "clk": 1200, "sales": 0, "profit": 0})))
        self.assertTrue(month_headline(self.rep(mode="efficiency")).endswith("하루 평균으로 지난달과 비슷합니다."))

    def test_in_mail(self):
        from collect import build_monthly
        from mailer import build_monthly_html, build_monthly_text, month_headline
        r = build_monthly(FakeAPI(), {"id": "1", "name": "샵"}, Settings(), 2026, 2)
        import html as _h
        self.assertEqual(build_monthly_html(r, "https://x").count(_h.escape(month_headline(r))), 2)
        self.assertIn(month_headline(r), build_monthly_text(r, "https://x"))


class LossDeltaTest(unittest.TestCase):
    def test_turnaround_not_percent(self):
        from mailer import _delta, month_headline, monthly_subject
        self.assertIn("흑자 전환", _delta(3333, -645))
        self.assertIn("적자 전환", _delta(-10, 500))
        self.assertIn("손해 줄어듦", _delta(-100, -500))
        self.assertNotIn("%", _delta(3333, -645))
        self.assertIn("▲ 100%", _delta(200, 100))
        r = MonthlyMailHeadlineTest().rep(prevMonth={"month": "2026-01", "days": 31, "cost": 1, "clk": 1, "sales": 1, "profit": -20_000})
        self.assertTrue(month_headline(r).endswith("지난달 손해에서 이번 달 흑자로 돌아섰습니다."))
        self.assertTrue(monthly_subject(r, "샵").endswith(" · 흑자 전환"))


class AutoOfferMailTest(unittest.TestCase):
    """자동 운영이 꺼진 고객의 아침 메일: '이 중 N개는 켜면 알아서' + 설정의 운영 방식 칸으로 가는 링크."""

    def setUp(self):
        self.rep = build_report(FakeAPI(), {"id": "111", "name": "샵1"}, Settings(margin=25), dt.date(2026, 11, 30))

    def test_offer_when_off(self):
        n = sum(1 for x in self.rep["plan"][:5] if x.get("how") == "auto")
        self.assertGreater(n, 0)
        h = build_html(self.rep, "https://x/ads/r/tok", ["a"])
        self.assertIn(f"위 할 일 중 {n}개는 자동 운영을 켜면 알아서 합니다", h)
        self.assertIn('href="https://x/ads/r/tok/setup?from=mail#mode"', h)

    def test_stop_link_only_for_customer_mail(self):
        from mailer import message, stop_url
        u = stop_url("https://x/ads/r/tok")
        self.assertEqual(u, "https://x/ads/r/tok/mail")
        m = message("a@b.c", "s", build_html(self.rep, "https://x/ads/r/tok", ["a"]), "글", u)
        h = m.get_body(("html",)).get_content()
        self.assertEqual(m["List-Unsubscribe"], f"<{u}>")
        self.assertEqual(h.count("메일 그만 받기"), 1)
        self.assertLess(h.index("메일 그만 받기"), h.index("</body>"))
        self.assertIn(u, m.get_body(("plain",)).get_content())
        self.assertIn(u, message("a@b.c", "s", "<p>x</p>", "x", u).get_body(("html",)).get_content())   # 긴급 알림처럼 틀이 없는 메일
        own = message("a@b.c", "s", "<p>x</p>", "x")                                                      # 운영사에게 가는 메일
        self.assertIsNone(own["List-Unsubscribe"])
        self.assertNotIn("그만 받기", own.as_string())

    def test_outbox_sends_and_reports_each(self):
        import smtplib
        from outbox import plain, send_all
        box = [{"id": i, "to": f"u{i}@x.kr", "subject": "제목", "html": '<p>안녕</p><a href="https://x/a?b=1&amp;c=2">그만</a>'} for i in (1, 2, 3)]
        done, out = [], []

        class Dash:
            def call(self, method, path, body=None):
                if path.endswith("/claim"):
                    r, box[:] = list(box), []
                    return {"mails": r}
                done.append(body)

        class M:
            def send(self, msg, to):
                if to == ["u2@x.kr"]:
                    raise smtplib.SMTPRecipientsRefused({"u2@x.kr": (550, b"no")})
                if to == ["u3@x.kr"]:
                    raise smtplib.SMTPServerDisconnected("x")
                out.append(msg)
        self.assertEqual(send_all(Dash(), M()), (1, 2))
        self.assertEqual([(d["ok"], d["final"]) for d in done], [(True, False), (False, True), (False, False)])
        self.assertEqual(out[0]["To"], "u1@x.kr")
        self.assertIn("그만 (https://x/a?b=1&c=2)", plain('<p>안녕</p><a href="https://x/a?b=1&amp;c=2">그만</a>'))

    def test_stopped_customer_gets_no_mail(self):
        from run import customer_emails
        self.assertEqual(customer_emails({"email": "a@b.c; d@e.f", "enabled": True}), ["a@b.c", "d@e.f"])
        self.assertEqual(customer_emails({"email": "a@b.c", "enabled": False}), [])

    def test_no_offer_when_on_or_nothing_auto(self):
        self.assertNotIn("자동 운영 켜기", build_html(self.rep, "https://x", ["a"], autopilot=True))
        manual = {**self.rep, "plan": [{**x, "how": "manual"} for x in self.rep["plan"]]}
        self.assertNotIn("자동 운영 켜기", build_html(manual, "https://x", ["a"]))


class HeldProfileTest(unittest.TestCase):
    """'판단 보류'가 많은 까닭 기록: 개수 · 비율만, 이름 · 금액은 없음."""

    def test_bands_and_privacy(self):
        from analyze import held_profile
        from analyze import Item
        a = Item(id="nkw-1", level="keyword", name="비밀키워드", clk=12, imp=100, cost=7_777, conv=1, sales=50_000)
        b = Item(id="nkw-2", level="keyword", name="다른비밀", clk=2, imp=100, cost=2_223)
        for x, h in ((a, 20), (b, 1)):
            x.level, x.adgroup_id = "keyword", "g1"
            x.extra["histClk"] = h
        t = held_profile([a, b])
        self.assertIn("10~19 1개(78%)", t)
        self.assertIn("8주 합치면 30+ 1개(78%)", t)
        self.assertIn("클릭 30+ 광고그룹 0/1곳(0%)", t)
        self.assertIn("팔린 키워드 1개(78%)", t)
        for secret in ("비밀", "7,777", "7777", "50000"):
            self.assertNotIn(secret, t)
        self.assertEqual(held_profile([]), "광고비를 쓴 키워드 없음")

    def test_dry_line_in_summary(self):
        from analyze import Item, rule_summary
        def go(clk_dry):
            a = Item(id="nkw-1", level="keyword", name="안팔림", clk=clk_dry, imp=2000, cost=50_000)
            b = Item(id="nkw-2", level="keyword", name="팔림", clk=100, imp=2000, cost=50_000, conv=4, sales=40_000)
            res = analyze([a, b], Settings(margin=25, margin_confirmed=False))
            self.assertEqual(res["mode"], "efficiency")
            return " ".join(rule_summary(res, Settings(margin=25), "키워드"))
        self.assertIn("안팔림", go(40)); self.assertIn("우연일 수 있습니다", go(40))
        self.assertIn("팔렸어야 할 클릭 수라", go(2000))
        self.assertNotIn("아직 판매가 없습니다", go(10))

    def test_new_keywords_buy_intent_first(self):
        from collect import buy_first
        mk = lambda: [{"term": "넓은말", "monthly": 9000}, {"term": "뜻", "monthly": 8000}, {"term": "가격", "monthly": 300}, {"term": "예약", "monthly": 700}]
        with mock.patch("ai.intent_scores", return_value={"넓은말": 50, "뜻": 10, "가격": 90, "예약": 75}):
            self.assertEqual([c["term"] for c in buy_first(mk(), "")], ["예약", "가격", "넓은말", "뜻"])
        for bad in ({"return_value": {}}, {"side_effect": RuntimeError}):      # 점수를 못 받으면 예전 순서 그대로
            with mock.patch("ai.intent_scores", **bad):
                self.assertEqual([c["term"] for c in buy_first(mk(), "")], ["넓은말", "뜻", "예약", "가격"])

    def test_spend_profile(self):
        from analyze import spend_profile
        rep = {"totals": {"cost": 1000, "sales": 500}, "items": [{"id": "nkw-1", "cost": 300, "clk": 40, "verdict": "유지", "sales": 100}, {"id": "grp-1", "cost": 700, "verdict": "감액", "sales": 400}],
               "shoppingProducts": [{"id": "nad-1", "cost": 650, "verdict": "감액", "sales": 400}]}
        p = spend_profile(rep)
        self.assertIn("키워드 1개 30%", p); self.assertIn("광고그룹 1개 70%", p); self.assertIn("쇼핑 상품 1개 65% (매출의 80%", p)
        self.assertEqual(spend_profile({}), "광고비 없음")

    def test_responsive_ad_text(self):
        """반응형(RSA_AD): 제목 · 설명이 assets 에 있음, 검수에서 막힌 것은 뺌"""
        from collect import text_of
        from optimize import quality_fix
        def asset(kind, text, st="ELIGIBLE"):
            return {"linkType": kind, "assetType": "TEXT", "assetData": {"text": text}, "inspectStatus": st}
        rsa = {"type": "RSA_AD", "ad": {"pc": {"final": "https://x"}}, "assets": [asset("HEADLINE", "막힘", "REJECTED"), asset("HEADLINE", "원목 침대"),
               asset("HEADLINE", "퀸 침대"), asset("DESCRIPTION", "튼튼한 원목 침대를 만나 보세요")]}
        t = text_of(rsa)
        self.assertEqual((t["headline"], t["headlines"], len(t["descriptions"])), ("원목 침대", ["원목 침대", "퀸 침대"], 1))
        self.assertEqual(text_of({"type": "TEXT_45", "ad": {"headline": "a", "description": "b"}}), {"headline": "a", "description": "b"})
        for bad in ({}, {"ad": None, "assets": None}, {"assets": [None, {"assetData": "x"}]}, {"type": "LOCAL_AD", "ad": {"description": "d"}}):
            self.assertEqual(text_of(bad), {})
        it = Item(id="nkw-1", name="퀸침대", level="keyword", imp=10, clk=1)
        self.assertNotEqual(quality_fix(it, [t], 0.1)[0], "copy")          # 두 번째 제목에 키워드가 있음

    def test_ad_profile(self):
        from insights import ad_profile
        ads = [{"adgroupId": "a", "imp": 1500, "clk": 30}, {"adgroupId": "b", "imp": 250, "clk": 0}, {"adgroupId": "b", "imp": 250, "clk": 0}]
        p = ad_profile(ads, 1, True)
        assert "광고 3개 · 등록일 읽음 0개 · 광고그룹 2곳 · 문구 하나뿐인 그룹 1곳(노출의 75%)" in p and "1,000 넘는 광고 1개" in p and "1.50%" in p
        assert "노출 없음" in ad_profile([{"adgroupId": "a"}], 0, False)

    def test_exposure_and_trials(self):
        from analyze import exposure_profile, trial_profile
        items = [{"level": "keyword", "name": "비밀 하나", "adgroupId": "g1", "imp": 300, "clk": 0, "rank": 8.0, "cost": 0},
                 {"level": "keyword", "name": "비밀둘", "adgroupId": "g1", "imp": 700, "clk": 10, "rank": 2.0, "cost": 9_000, "conv": 1}]
        t = exposure_profile(items)
        self.assertIn("클릭 0번 1개 = 노출의 30%", t); self.assertIn("200+ 1개", t); self.assertIn("6위 밖 1개", t)
        acts = [{"customerId": 1, "action": "add_keyword", "applied": True, "itemId": f"pos:g1|{n}", "doneAt": d}
                for n, d in (("비밀하나", "2026-11-20T00:00:00Z"), ("비밀 둘", "2026-12-20T00:00:00Z"), ("비밀셋", "2026-12-20T00:00:00Z"))]
        r = trial_profile(acts, "1", items, "2026-12-22")
        self.assertIn("등록 3개 (3주 지남 1개) · 노출됨 2개 · 클릭 남 1개 · 팔림 1개 · 켜져 있던 날 기준 하루 광고비의 ", r)
        old = [{"level": "keyword", "name": "옛것", "adgroupId": "g9", "cost": 28_000}]      # 하루 1,000원 쓰는 계정에서 사흘에 300원 쓴 새 키워드
        new = [{"level": "keyword", "name": "비밀둘", "adgroupId": "g1", "cost": 300, "clk": 1}]
        self.assertIn("하루 광고비의 10%", trial_profile(acts[1:2], "1", old + new, "2026-12-24"))
        self.assertNotIn("비밀", t + r); self.assertNotIn("9000", t + r)
        self.assertEqual(trial_profile([], "1", items, "2026-12-22"), "시험 등록한 새 키워드 없음")
