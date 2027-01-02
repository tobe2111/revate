"""구글 광고 리포트 테스트 (실제 구글 접속 없이 가짜 응답으로).

실행:  python -m unittest googleads/test_googleads.py   (저장소 최상위에서)
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from unittest import mock
from pathlib import Path

for _k in [k for k in os.environ if k.startswith(("GOOGLE_ADS_", "ANTHROPIC_", "ACTIONS_ID_TOKEN_", "GITHUB_", "DASHBOARD_"))]:
    os.environ.pop(_k, None)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "naverads"))


def _load(name: str, file: str):
    """metaads · naverads 에도 run.py · demo.py · report.py 가 있어 이름이 겹침, 파일 경로로 불러옴."""
    spec = importlib.util.spec_from_file_location(name, HERE / file)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gapi = _load("g_api", "google_api.py")
ga = _load("g_analyze", "analyze_google.py")
gdemo = _load("g_demo", "demo.py")
sys.modules["analyze_google"] = ga
greport = _load("g_report", "report.py")
from analyze import Settings  # noqa: E402


class FakeResp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def demo_report(margin=35, **kw):
    g = gdemo.generate(until=dt.date(2026, 12, 12))
    return ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], Settings.from_dict({"margin": margin, **kw}),
                      since=g["since"], until=g["until"], days=g["days"], account=g["account"], purchase=g["purchase"])


class AnalyzeTest(unittest.TestCase):
    def test_demo_has_every_kind_of_proposal(self):
        rep = demo_report()
        ops = {p["op"] for p in rep["proposals"]}
        for op in ("pause", "negative", "bid_down", "bid_up", "budget_up", "troas_up"):
            self.assertIn(op, ops)
        self.assertEqual(rep["settings"]["basis"], "purchase")
        self.assertTrue(any(i["type"] == "conv" for i in rep["insights"]), "회원가입 전환을 뺐다고 알림")

    def test_bids_and_budgets_move_at_most_30_percent(self):
        for p in demo_report()["proposals"]:
            if p["unit"] == "won":
                self.assertLessEqual(abs(p["after"] / p["before"] - 1), 0.3 + 1e-9, p)
            if p["unit"] == "roas":
                self.assertLessEqual(abs(p["after"] / p["before"] - 1), 0.15 + 1e-6, p)

    def test_smart_bidding_keywords_get_no_bid_change(self):
        rep = demo_report()
        smart = {c["name"] for c in rep["campaigns"] if c["bidding"] not in ga.MANUAL}
        for p in rep["proposals"]:
            if p["op"] in ("bid_up", "bid_down"):
                self.assertNotIn(p["campaign"], smart, "자동 입찰 캠페인 키워드는 입찰가를 바꾸지 않음")

    def test_negative_never_blocks_own_keyword_or_brand(self):
        rep = demo_report(brandTerms=None)
        negs = {p["name"] for p in rep["proposals"] if p["op"] == "negative"}
        self.assertIn("머그컵 만들기", negs)
        self.assertNotIn("유어몰", negs)          # 등록 키워드와 같은 검색어
        self.assertNotIn("머그컵", negs)
        g = gdemo.generate(until=dt.date(2026, 12, 12))
        rep2 = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], Settings.from_dict({"margin": 35}),
                          days=28, purchase=g["purchase"], brand_terms=["텀블러"])
        self.assertFalse([p for p in rep2["proposals"] if p["op"] == "negative" and "텀블러" in p["name"]])

    def test_no_conversion_tracking_means_no_pause_or_negatives(self):
        g = gdemo.generate(until=dt.date(2026, 12, 12))
        for rows in (g["campaigns"], g["keywords"], g["terms"]):
            for r in rows:
                r["conv"] = r["sales"] = 0
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], Settings.from_dict({"margin": 35}), days=28)
        self.assertEqual(rep["mode"], "efficiency")
        self.assertFalse([p for p in rep["proposals"] if p["op"] in ("pause", "negative", "bid_up", "budget_up")])
        self.assertTrue(any(i["type"] == "tracking" for i in rep["insights"]))

    def test_shared_budget_and_portfolio_are_left_alone(self):
        g = gdemo.generate(until=dt.date(2026, 12, 12))
        for c in g["campaigns"]:
            c["sharedBudget"] = True
            c["portfolio"] = True
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], Settings.from_dict({"margin": 35}),
                         days=28, purchase=g["purchase"])
        self.assertFalse([p for p in rep["proposals"] if p["op"].startswith(("budget", "troas"))])
        self.assertTrue(any(i["type"] == "portfolio" for i in rep["insights"]))

    def test_report_html_and_rule_comment(self):
        rep = demo_report()
        lines = greport.rule_comment(rep)
        self.assertTrue(lines)
        page = greport.build_html(rep, lines, False)
        self.assertIn("승인 대기 제안", page)
        self.assertIn("가상 데이터", page)
        self.assertNotIn("—", page)
        self.assertNotIn("—", "\n".join(lines))


class ApiTest(unittest.TestCase):
    def test_keyword_quality_parts(self):
        k = gapi.normalize_keyword({"adGroupCriterion": {"criterionId": "1", "keyword": {"text": "a"},
                                    "qualityInfo": {"qualityScore": 3, "searchPredictedCtr": "BELOW_AVERAGE",
                                                    "creativeQualityScore": "AVERAGE", "postClickQualityScore": "ABOVE_AVERAGE"}},
                                    "metrics": {}})
        self.assertEqual(k["qs"], 3)
        self.assertEqual(k["qsParts"], {"ctr": "BELOW_AVERAGE", "ad": "AVERAGE", "lp": "ABOVE_AVERAGE"})

    def opener(self, responses, calls):
        def _open(req, timeout=0):
            calls.append(req)
            r = responses.pop(0)
            if isinstance(r, Exception):
                raise r
            return FakeResp(json.dumps(r).encode())
        return _open

    def test_search_pages_headers_and_normalize(self):
        calls = []
        responses = [{"access_token": "at", "expires_in": 3600},
                     {"results": [{"campaign": {"id": "1", "name": "c", "status": "ENABLED", "advertisingChannelType": "SEARCH",
                                                "biddingStrategyType": "TARGET_ROAS", "targetRoas": {"targetRoas": 3.5}},
                                   "campaignBudget": {"resourceName": "b", "amountMicros": "50000000000"},
                                   "metrics": {"costMicros": "1500000000", "clicks": "10", "conversionsValue": 30000.0}}],
                      "nextPageToken": "p2"},
                     {"results": []}]
        api = gapi.GoogleAds("dev", "cid", "sec", "ref", "111-222-3333", opener=self.opener(responses, calls))
        rows = api.campaigns("123-456-7890", "2026-11-01", "2026-11-28")
        self.assertEqual(rows[0]["cost"], 1500.0)
        self.assertEqual(rows[0]["budget"], 50000.0)
        self.assertEqual(rows[0]["targetRoas"], 3.5)
        self.assertIn("/customers/1234567890/googleAds:search", calls[1].full_url)
        self.assertEqual(calls[1].get_header("Login-customer-id"), "1112223333")
        self.assertEqual(calls[1].get_header("Developer-token"), "dev")
        self.assertEqual(json.loads(calls[2].data)["pageToken"], "p2")

    def test_keyword_ideas_request(self):
        calls = []
        responses = [{"access_token": "at"}, {"results": [{"text": "강남 치과", "keywordIdeaMetrics": {
            "avgMonthlySearches": "9000", "competition": "HIGH", "lowTopOfPageBidMicros": "1200000000", "highTopOfPageBidMicros": "5200000000"}}]}]
        api = gapi.GoogleAds("dev", "cid", "sec", "ref", opener=self.opener(responses, calls))
        rows = api.keyword_ideas("123-456-7890", ["치과", "강남 치과"], "https://ex.com")
        self.assertEqual(rows, [{"keyword": "강남 치과", "monthly": 9000, "comp": "HIGH", "low": 1200.0, "high": 5200.0}])
        self.assertIn("/customers/1234567890:generateKeywordIdeas", calls[1].full_url)
        body = json.loads(calls[1].data)
        self.assertEqual(body["keywordAndUrlSeed"], {"url": "https://ex.com", "keywords": ["치과", "강남 치과"]})
        self.assertEqual(body["language"], "languageConstants/1012")
        self.assertEqual(body["geoTargetConstants"], ["geoTargetConstants/2410"])

    def test_conversion_setup_request(self):
        calls = []
        responses = [{"access_token": "at"},
                     {"results": [{"customer": {"conversionTrackingSetting": {"conversionTrackingStatus": "CONVERSION_TRACKING_MANAGED_BY_SELF"}}}]},
                     {"results": [{"conversionAction": {"id": "7", "name": "구매", "status": "ENABLED", "category": "PURCHASE", "type": "WEBPAGE", "primaryForGoal": True}},
                                  {"conversionAction": {"id": "8", "name": "문의", "status": "ENABLED", "category": "SUBMIT_LEAD_FORM", "type": "WEBPAGE"}}]},
                     {"results": [{"segments": {"conversionAction": "customers/1/conversionActions/7"}, "metrics": {"allConversions": 3}},
                                  {"segments": {"conversionAction": "customers/1/conversionActions/7"}, "metrics": {"allConversions": 2.5}}]}]
        api = gapi.GoogleAds("dev", "cid", "sec", "ref", opener=self.opener(responses, calls))
        cs = api.conversion_setup("123-456-7890")
        self.assertEqual(cs["status"], "CONVERSION_TRACKING_MANAGED_BY_SELF")
        self.assertEqual(cs["actions"][0], {"id": "7", "name": "구매", "status": "ENABLED", "category": "PURCHASE", "type": "WEBPAGE", "primary": True, "recent": 5.5})
        self.assertEqual(cs["actions"][1]["recent"], 0.0)
        self.assertIn("FROM conversion_action", json.loads(calls[2].data)["query"])

    def test_error_hint(self):
        body = json.dumps({"error": {"code": 403, "message": "x", "details": [{"errors": [{"errorCode": {"authorizationError": "DEVELOPER_TOKEN_NOT_APPROVED"}, "message": "m"}]}]}}).encode()
        err = urllib.error.HTTPError("u", 403, "x", {}, io.BytesIO(body))
        api = gapi.GoogleAds("dev", "cid", "sec", "ref", opener=self.opener([{"access_token": "at"}, err], []))
        with self.assertRaises(gapi.GoogleAdsError) as cm:
            api.accessible()
        self.assertEqual(cm.exception.code, "DEVELOPER_TOKEN_NOT_APPROVED")
        self.assertIn("테스트", cm.exception.hint)

    def test_no_developer_token_needed(self):
        # 구글이 2026-09-09 에 개발자 토큰을 없앴다: 비어 있어도 준비된 것으로 보고, 머리글에도 싣지 않는다
        calls = []
        api = gapi.GoogleAds("", "cid", "sec", "ref", opener=self.opener([{"access_token": "at"}, {"resourceNames": []}], calls))
        self.assertEqual(api.missing(), [])
        api.accessible()
        self.assertIsNone(calls[1].get_header("Developer-token"))
        self.assertEqual(gapi.GoogleAds("", "", "", "").missing(),
                         ["GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN"])

    def test_cloud_project_not_approved_hint(self):
        body = json.dumps({"error": {"code": 403, "message": "x", "details": [{"errors": [{"errorCode": {"authorizationError": "CLOUD_PROJECT_NOT_APPROVED_FOR_PRODUCTION"}, "message": "m"}]}]}}).encode()
        err = urllib.error.HTTPError("u", 403, "x", {}, io.BytesIO(body))
        api = gapi.GoogleAds("", "cid", "sec", "ref", opener=self.opener([{"access_token": "at"}, err], []))
        with self.assertRaises(gapi.GoogleAdsError) as cm:
            api.accessible()
        self.assertIn("Explorer", cm.exception.hint)

    def test_expired_refresh_token(self):
        body = json.dumps({"error": "invalid_grant", "error_description": "expired"}).encode()
        err = urllib.error.HTTPError("u", 400, "x", {}, io.BytesIO(body))
        api = gapi.GoogleAds("dev", "cid", "sec", "ref", opener=self.opener([err], []))
        with self.assertRaises(gapi.GoogleAdsError) as cm:
            api.access_token()
        self.assertIn("7일", cm.exception.hint)


class RunTest(unittest.TestCase):
    def test_demo_writes_files(self):
        run = _load("g_run", "run.py")
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(run.main(["demo", "--out", d]), 0)
            rep = json.loads((Path(d) / "report.json").read_text(encoding="utf-8"))
            self.assertEqual(rep["channel"], "google")
            self.assertTrue(rep["generatedAt"])
            self.assertTrue((Path(d) / "report.html").exists())

    def test_backup_schedule_skips_accounts_done_today(self):
        """홈페이지가 아침에 돌린 뒤 몇 시간 늦게 도는 GitHub 예약이 같은 계정을 또 분석하지 않음."""
        import datetime as dt
        import os
        from unittest import mock
        run = _load("g_run_done", "run.py")
        now = dt.datetime(2026, 12, 25, 3, 0, tzinfo=dt.timezone.utc)          # 한국 낮 12시
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
            self.assertTrue(run.done_today({"reportAt": "2026-12-24 22:45:00"}, now))         # 한국 25일 07:45
            self.assertFalse(run.done_today({"reportAt": "2026-12-24 03:00:00"}, now))        # 어제 낮
            self.assertFalse(run.done_today({"reportAt": ""}, now))
            self.assertFalse(run.done_today({}, now))
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
            self.assertFalse(run.done_today({"reportAt": "2026-12-24 22:45:00"}, now))        # 직접 시작한 실행은 늘 분석

    def test_failed_account_tells_why(self):
        """계정 하나가 실패하면 까닭을 홈페이지에 남기고, 다른 계정은 그대로 분석 (12-31)."""
        from unittest import mock
        run = _load("g_run_fail", "run.py")
        got, up = [], []

        class Dash:
            def accounts(self): return [{"customerId": c} for c in ("100-000-0001", "100-000-0002", "100-000-0003")]
            def credentials(self): return {k: "x" for k in ("GOOGLE_ADS_CLIENT_ID", "GOOGLE_ADS_CLIENT_SECRET", "GOOGLE_ADS_REFRESH_TOKEN", "GOOGLE_ADS_DEVELOPER_TOKEN", "GOOGLE_ADS_LOGIN_CUSTOMER_ID")}
            def actions(self, cid): return []
            def put_report(self, cid, rep): up.append(cid); return {"ok": True}
            def put_fail(self, cid, why, code): got.append((cid[-1], why, code))

        def build(api, cid, *a, **k):
            if cid.endswith("1"):
                raise run.GoogleAdsError(403, "CUSTOMER_NOT_ENABLED", "")
            if cid.endswith("2"):
                raise KeyError("x")
            return {"proposals": [], "alerts": []}
        run.Dashboard.from_env = classmethod(lambda cls: Dash())
        with mock.patch.object(run, "build", build), mock.patch.object(run, "add_effects", lambda *a: None), mock.patch.object(run, "measure_effects", lambda *a: []), \
                mock.patch.object(run, "add_monthly", lambda *a: False):
            self.assertEqual(run.main(["sync"]), 0)
        self.assertEqual((got, up), ([("1", "off", "CUSTOMER_NOT_ENABLED"), ("2", "other", "KeyError")], ["100-000-0003"]))
        run.tell_fail(Dash(), "1", run.GoogleAdsError(503, "503", ""))
        run.tell_fail(object(), "1", ValueError())           # 예전 홈페이지여도 멈추지 않음
        self.assertEqual(got[-1][1], "busy")

    def test_sync_without_keys_skips_quietly(self):
        run = _load("g_run2", "run.py")

        class Dash:
            def accounts(self):
                return [{"customerId": "123-456-7890", "settings": {"margin": 30}}]

            def credentials(self):
                return {}
        run.Dashboard.from_env = classmethod(lambda cls: Dash())
        self.assertEqual(run.main(["sync"]), 0)


class MarginUnknown(unittest.TestCase):
    def test_only_margin_proof_proposals(self):
        import datetime as dt
        run = _load("g_run_margin", "run.py")
        rule_comment = greport.rule_comment
        g = gdemo.generate(until=dt.date(2026, 12, 23))
        def go(d):
            return run.analyze_safe(g["campaigns"], g["keywords"], g["terms"], g["daily"], run.settings_of(d), since=g["since"], until=g["until"],
                                    days=g["days"], purchase=g["purchase"], weekdays=g["weekdays"], devices=g["devices"], ads=g["ads"], hours=g["hours"])
        known, unknown = go({"margin": 25}), go({"margin": 25, "marginConfirmed": False})
        self.assertNotIn("marginHeld", known)
        a, b = {p["id"] for p in known["proposals"]}, {p["id"] for p in unknown["proposals"]}
        self.assertLess(len(b), len(a))
        self.assertGreater(unknown["marginHeld"], 0)
        self.assertNotIn("kw:2010229~3003:pause", b)           # 마진을 모르면 끄기 대신 입찰가만 낮춤
        self.assertIn("kw:2010229~3003:bid_down", b)
        self.assertIn("kw:2010277~3005:pause", b)              # 구매 0건 키워드는 마진과 상관없이 끔
        self.assertNotIn("kw:2010381~3008:pause", b)           # 마진 60% 면 끌 일이 아님
        self.assertFalse(any("cmp:105" in x for x in b))       # 마진에 따라 올림 · 줄임이 뒤집히는 예산
        up = next(p for p in unknown["proposals"] if p["id"] == "kw:2010145~3001:bid_up")
        self.assertEqual(up["after"], 290)                     # 늘릴 때는 빠듯한 마진으로 계산한 값
        text = " ".join(rule_comment(unknown))
        self.assertNotIn("실제로 남은 돈", text)
        self.assertNotIn("손해입니다", text)

class RestDayTest(unittest.TestCase):
    """늘 쉬는 요일 · 주말에 쉬는 가게의 공휴일은 멈춤이 아니고, 연휴 뒤 다시 켜진 날은 급증이 아님."""
    def types(self, clicks):
        import datetime as dt
        d0 = dt.date(2026, 12, 14)
        return [a["type"] for a in ga.find_alerts([{"date": (d0 + dt.timedelta(days=i)).isoformat(), "cost": c * 1000, "clk": c} for i, c in enumerate(clicks)])]

    def test_rest_days(self):
        wk = [30] * 5 + [0, 0]                                             # 2026-12-14 월요일부터
        self.assertEqual(self.types(wk + [30] * 5 + [0]), [])                 # 토요일
        self.assertEqual(self.types(wk * 2 + [30] * 4 + [0, 0, 0]), [])       # 1/1(금) · 토 · 일
        self.assertEqual(self.types(wk * 2 + [30] * 4 + [0, 0, 0, 0]), ["stopped"])      # 월요일에도 안 나감
        self.assertEqual(self.types(wk * 2 + [30] * 2 + [0]), ["stopped"])    # 평일에 멈춤
        self.assertEqual(self.types([30] * 18 + [0]), ["stopped"])            # 주말에도 켜던 가게의 1/1 은 알림
        self.assertEqual(self.types([30] * 14 + [0] * 5 + [30]), [])          # 닷새 쉬고 다시 켠 날
        self.assertEqual(self.types([30] * 14 + [0] * 5 + [90]), ["spike"])   # 진짜 급증은 그대로
        self.assertEqual(self.types([30] * 14 + [0] * 7 + [10, 30]), [])      # 일주일 쉬고 켠 이튿날: 첫날 조금 나간 것과만 견주지 않음
        self.assertEqual(self.types([30] * 14 + [0] * 7 + [10, 90]), ["spike"])
        self.assertEqual(self.types([10, 30]), [])                            # 막 시작한 계정은 '평소'를 모름


class PublicLogTest(unittest.TestCase):
    def test_kind_only_in_public_log(self):
        run = _load("g_run_public", "run.py")
        from google_api import HINTS, GoogleAdsError
        al = {"type": "stopped", "title": "광고가 19일째 나가지 않고 있습니다"}
        known, other = GoogleAdsError(401, "UNAUTHENTICATED", "x"), GoogleAdsError(400, "OTHER", "customer 123-456-7890 '이름'")
        with mock.patch.object(run, "CI", True):
            self.assertEqual(run.alert_line(al), "🚨 이상 신호: 광고 멈춤")
            self.assertEqual(run.hint(known), HINTS["UNAUTHENTICATED"])
            self.assertNotIn("123", run.hint(other))
        with mock.patch.object(run, "CI", False):
            self.assertIn("19일", run.alert_line(al))
            self.assertIn("123", run.hint(other))


if __name__ == "__main__":
    unittest.main()


geff = _load("g_effects", "effects.py")


class EffectsTest(unittest.TestCase):
    class FakeApi:
        rest = ()

        def __init__(self):
            self.queries = []

        def daily(self, cid, since, until):
            days = (dt.date.fromisoformat(since) + dt.timedelta(days=i) for i in range((dt.date.fromisoformat(until) - dt.date.fromisoformat(since)).days + 1))
            return [{"date": d.isoformat(), "cost": 0 if d.isoformat() in self.rest else 5000} for d in days]

        def search(self, cid, q):
            self.queries.append(q)
            before = "'2026-11-17' AND '2026-11-30'" in q
            if "PURCHASE" in q:
                return [{"metrics": {"conversions": 2 if before else 3, "conversionsValue": 100000 if before else 150000}}]
            if "search_term_view" in q:
                return [{"metrics": {"costMicros": str((30000 if before else 0) * 1_000_000), "clicks": 20 if before else 0}}]
            return [{"metrics": {"costMicros": str((80000 if before else 50000) * 1_000_000), "clicks": 100 if before else 70,
                                 "conversions": 9, "conversionsValue": 999999}}]

    def test_windows_need_7_days_and_cap_14(self):
        today = dt.date(2026, 12, 16)
        self.assertIsNone(geff.windows("2026-12-10T03:00:00Z", today))        # 5일밖에 안 지남
        w = geff.windows("2026-12-01T03:00:00Z", today)
        self.assertEqual(w, ("2026-11-17", "2026-11-30", "2026-12-02", "2026-12-15", 14))
        self.assertIsNone(geff.windows("엉망", today))

    def test_measure_keyword_and_negative(self):
        api = self.FakeApi()
        s = Settings(margin=40)
        acts = [{"id": 1, "op": "bid_down", "label": "입찰가 낮춤", "name": "텀블러", "before": "700", "after": "560", "doneAt": "2026-12-01T03:00:00Z",
                 "target": {"campaignId": "102", "adgroupId": "55", "criterionId": "66"}},
                {"id": 2, "op": "negative", "label": "제외 키워드 등록", "name": "중고 텀블러", "doneAt": "2026-12-01T03:00:00Z",
                 "target": {"campaignId": "102", "text": "중고' OR 1=1"}},
                {"id": 3, "op": "bid_down", "doneAt": "2026-12-14T03:00:00Z", "target": {"campaignId": "1", "adgroupId": "2", "criterionId": "3"}}]
        eff = geff.measure(api, "1234567890", acts, s, dt.date(2026, 12, 16))
        self.assertEqual(len(eff), 2)                     # 3번은 아직 7일이 안 됨
        kw = eff[0]
        self.assertEqual(kw["before"]["sales"], 100000)   # 구매 전환만 (전체 999999 아님)
        self.assertEqual(kw["after"]["profit"], round(150000 * 0.4 - 50000))
        self.assertEqual(kw["verdict"], "좋아짐")
        self.assertEqual(eff[1]["verdict"], "좋아짐")
        self.assertTrue(any("\\'" in q for q in api.queries), "검색어의 작은따옴표는 막아서 넣는다")
        sm = geff.summarize(eff)
        self.assertEqual(sm["measured"], 2)
        self.assertEqual(sm["negSaved"], 30000)
        self.assertEqual(sm["profitGain"], (150000 * 0.4 - 50000) - (100000 * 0.4 - 80000))


class MarketTest(unittest.TestCase):
    """시장 보정: 계정 전체가 같이 오른 만큼은 내 변경의 공이 아님."""

    class Api:
        rest = ()

        def daily(self, cid, since, until):
            days = (dt.date.fromisoformat(since) + dt.timedelta(days=i) for i in range((dt.date.fromisoformat(until) - dt.date.fromisoformat(since)).days + 1))
            return [{"date": d.isoformat(), "cost": 0 if d.isoformat() in self.rest else 5000} for d in days]

        def search(self, cid, q):
            before = "'2026-11-17' AND '2026-11-30'" in q
            acct = "FROM customer" in q
            if "PURCHASE" in q:
                v = (1_000_000 if before else 1_500_000) if acct else (100000 if before else 140000)
                return [{"metrics": {"conversions": 1, "conversionsValue": v}}]
            cost = (500000 if before else 550000) if acct else 50000
            return [{"metrics": {"costMicros": str(cost * 1_000_000), "clicks": 1000 if acct else 100}}]

    def test_rest_days_are_left_out(self):
        """바꾼 뒤 5일을 쉬었으면 앞 기간도 나간 날수(9일)만큼만 쳐서 견줌. 너무 오래 쉬었으면 아직 말하지 않음."""
        acts = [{"id": 1, "op": "budget_up", "doneAt": "2026-12-01T03:00:00Z", "target": {"campaignId": "102"}}]
        api = self.Api()
        api.rest = {f"2026-12-{d:02d}" for d in range(5, 10)}
        e = geff.measure(api, "1", acts, Settings(margin=40), dt.date(2026, 12, 16))[0]
        self.assertEqual((e["days"], e["halted"], e["before"]["sales"]), (9, 5, round(100000 * 9 / 14)))
        api.rest = {f"2026-12-{d:02d}" for d in range(3, 13)}
        self.assertEqual(geff.measure(api, "1", acts, Settings(margin=40), dt.date(2026, 12, 16)), [])

    def test_market_rise_is_not_my_credit(self):
        s = Settings(margin=40)
        acts = [{"id": 1, "op": "budget_up", "doneAt": "2026-12-01T03:00:00Z", "target": {"campaignId": "102"}}]
        e = geff.measure(self.Api(), "1", acts, s, dt.date(2026, 12, 16))[0]
        # 나머지 계정 매출: 90만 → 136만 (×1.511). 바꾼 캠페인은 10만 → 14만 (×1.4) 로 시장보다 덜 오름
        self.assertTrue(e["market"]["used"])
        self.assertAlmostEqual(e["market"]["sales"], 1.511, places=3)
        self.assertEqual(e["baseline"]["sales"], round(100000 * 1.511))
        self.assertLess(e["gain"], e["after"]["profit"] - e["before"]["profit"])     # 보정 전보다 공이 작음
        self.assertEqual(geff.summarize([e])["profitGain"], e["gain"])
        # 나머지 계정이 너무 작으면 보정하지 않음
        self.assertFalse(geff.market({"cost": 1000, "sales": 1, "clk": 1}, {"cost": 1, "sales": 1, "clk": 1},
                                     {"cost": 0, "sales": 0, "clk": 0}, {"cost": 0, "sales": 0, "clk": 0})["used"])


class LogicTest(unittest.TestCase):
    """성과를 지키는 규칙: 전환 지연 보정 · 쉬는 기간 · 검색어 제외 근거 · 통계 보정."""

    def _g(self):
        return gdemo.generate(until=dt.date(2026, 12, 12))

    def test_lag_factor_fills_recent_days_only_when_enough_clicks(self):
        old = [{"clk": 100, "sales": 100000}] * 10
        info = ga.lag_factor(old + [{"clk": 100, "sales": 50000}] * 2)
        self.assertEqual(info["completeness"], 0.5)
        self.assertGreater(info["factor"], 1)
        self.assertEqual(ga.lag_factor(old + [{"clk": 20, "sales": 0}] * 2)["factor"], 1.0)   # 최근 클릭 40번: 보정 안 함
        self.assertEqual(ga.lag_factor(old + [{"clk": 100, "sales": 0}] * 2)["completeness"], 0.4)   # 0.4 아래로는 안 내림

    def test_recently_changed_items_rest(self):
        g = self._g()
        s = Settings.from_dict({"margin": 35})
        base = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        p = next(p for p in base["proposals"] if p["op"] in ("bid_down", "pause"))
        acts = [{"op": "bid_down", "target": p["target"], "doneAt": "2026-12-05T01:00:00Z"}]
        g = self._g()
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"],
                         actions=acts, today=dt.date(2026, 12, 13))
        self.assertNotIn(p["id"], {x["id"] for x in rep["proposals"]})
        self.assertEqual(rep["resting"], 1)
        self.assertTrue(any(i["type"] == "cooldown" for i in rep["insights"]))
        g = self._g()       # 14일이 지나면 다시 판단
        rep2 = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"],
                          actions=acts, today=dt.date(2026, 12, 19))
        self.assertIn(p["id"], {x["id"] for x in rep2["proposals"]})

    def test_zero_sale_term_needs_enough_spend_before_blocking(self):
        rep = demo_report(brandTerms=None)
        negs = {p["name"]: p for p in rep["proposals"] if p["op"] == "negative"}
        self.assertIn("머그컵 만들기", negs)               # 캠페인 구매 1건 값의 1.5배 넘게 쓰고 0건
        self.assertIn("배를 씀", negs["머그컵 만들기"]["reason"])
        self.assertNotIn("텀블러 세척 방법", negs)          # 1건 값도 안 씀, 더 지켜봄


    def test_brand_keyword_bid_never_raised(self):
        g = self._g()
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], Settings.from_dict({"margin": 35}),
                         days=28, purchase=g["purchase"], brand_terms=["유어몰"])
        self.assertFalse([p for p in rep["proposals"] if p["op"] == "bid_up" and "유어몰" in p["name"]])

    def test_few_clicks_big_order_is_pulled_toward_average(self):
        g = self._g()
        k = next(k for k in g["keywords"] if k["text"] == "예쁜 머그컵")
        key = f"{k['adgroupId']}~{k['criterionId']}"
        k["clk"], k["cost"] = 35, 35 * 600
        g["purchase"]["keyword"][key] = {"conv": 3, "sales": 900000}
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], Settings.from_dict({"margin": 35}),
                         days=28, purchase=g["purchase"])
        row = next(r for r in rep["keywords"] if r["name"] == "예쁜 머그컵")
        self.assertLess(row["realRoas"], row["rawRoas"] * 0.7)     # 큰 주문 몇 건에 휘둘리지 않음

    def test_history_steadies_small_keywords_and_winners_listed(self):
        g = self._g()
        k = next(k for k in g["keywords"] if k["text"] == "예쁜 머그컵")
        key = f"{k['adgroupId']}~{k['criterionId']}"
        k["clk"], k["cost"] = 35, 35 * 600
        g["purchase"]["keyword"][key] = {"conv": 3, "sales": 900000}
        s = Settings.from_dict({"margin": 35})
        no_h = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        g2 = self._g()
        k2 = next(k for k in g2["keywords"] if k["text"] == "예쁜 머그컵")
        k2["clk"], k2["cost"] = 35, 35 * 600
        g2["purchase"]["keyword"][key] = {"conv": 3, "sales": 900000}
        with_h = ga.analyze(g2["campaigns"], g2["keywords"], g2["terms"], g2["daily"], s, days=28, purchase=g2["purchase"],
                            history={key: {"clk": 400, "sales": 400 * 300}})     # 앞 4주엔 클릭당 300원어치만 팔림
        roas = lambda r: next(x for x in r["keywords"] if x["name"] == "예쁜 머그컵")["realRoas"]
        self.assertLess(roas(with_h), roas(no_h))
        rep = demo_report()
        self.assertIn("보온 텀블러 500ml", [w["term"] for w in rep["winnerTerms"]])
        self.assertTrue(any(i["type"] == "winners" for i in rep["insights"]))

    def test_keyword_history_reads_purchase_and_survives_errors(self):
        run = _load("g_run3", "run.py")

        class Api:
            def keywords(self, cid, a, b):
                self.span = (a, b)
                return [{"adgroupId": "1", "criterionId": "2", "clk": 50, "sales": 9999}, {"adgroupId": "1", "criterionId": "3", "clk": 0, "sales": 0}]

            def purchase_values(self, cid, a, b, lvl):
                return {"1~2": {"conv": 2, "sales": 4000}}
        api = Api()
        h = run.keyword_history(api, "1234567890", dt.date(2026, 11, 15), True)
        self.assertEqual(h, {"1~2": {"clk": 50, "sales": 4000}})
        self.assertEqual(api.span, ("2026-10-18", "2026-11-14"))

        class Bad(Api):
            def keywords(self, *a):
                raise run.GoogleAdsError(403, "PERMISSION_DENIED", "x")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(run.keyword_history(Bad(), "1", dt.date(2026, 11, 15), False), {})

    def test_new_kinds_add_keyword_schedule_and_budget_move(self):
        g = self._g()
        s = Settings.from_dict({"margin": 35})
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"], weekdays=g["weekdays"])
        by = {p["op"]: p for p in rep["proposals"]}
        add = by["add_keyword"]
        self.assertEqual(add["target"]["text"], "보온 텀블러 500ml")
        self.assertTrue(add["target"]["adgroupId"])
        sch = by["schedule_down"]
        self.assertEqual(sch["target"], {"campaignId": "102", "day": "SUNDAY"})
        self.assertLess(sch["after"], 1.0)
        self.assertGreaterEqual(sch["after"], 0.7)
        self.assertEqual(ga.show("mod", 0.8), "입찰 80%")
        # 자동 입찰 캠페인(105)은 요일 입찰 조정을 쓰지 않음
        self.assertFalse([p for p in rep["proposals"] if p["op"] == "schedule_down" and p["target"]["campaignId"] != "102"])
        # 예산 옮기기: 손해 보는 자동 입찰 캠페인과 예산 모자란 남는 캠페인이 같이 있으면 짝지음
        g = self._g()
        for c in g["campaigns"]:
            if c["id"] == "103":
                c["bidding"], c["targetRoas"] = "MAXIMIZE_CONVERSIONS", 0     # 목표 수익률이 없으면 예산으로 줄임
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        mv = [p for p in rep["proposals"] if p["op"] == "budget_move"]
        self.assertEqual(len(mv), 1)
        self.assertEqual(mv[0]["target"], {"campaignId": "103", "toCampaignId": "105"})
        self.assertEqual(mv[0]["before"] - mv[0]["after"], mv[0]["moveAmount"])
        self.assertEqual(mv[0]["toAfter"] - mv[0]["toBefore"], mv[0]["moveAmount"])
        self.assertLessEqual(mv[0]["moveAmount"], mv[0]["toBefore"] * 0.3)
        self.assertFalse([p for p in rep["proposals"] if p["op"] in ("budget_up", "budget_down")
                          and p["target"]["campaignId"] in ("103", "105")])
        # 쉬는 기간: 옮긴 뒤엔 두 캠페인 모두 1주 쉼
        acts = [{"op": "budget_move", "target": mv[0]["target"], "doneAt": "2026-12-10"}]
        self.assertIn("budget:105", ga.recent_changes(acts, dt.date(2026, 12, 13)))

    def test_effects_scope_for_new_kinds(self):
        self.assertEqual(geff.scope({"op": "schedule_down", "target": {"campaignId": "7", "day": "SUNDAY"}})[0], "campaign")
        self.assertIn("IN (7, 9)", geff.scope({"op": "budget_move", "target": {"campaignId": "7", "toCampaignId": "9"}})[1])
        self.assertIn("'a\\'b'", geff.scope({"op": "add_keyword", "target": {"campaignId": "7", "text": "a'b"}})[1])

    def test_tracking_break_holds_cuts(self):
        g = self._g()
        for d in g["daily"][-4:]:
            d["sales"], d["conv"] = 0, 0          # 클릭은 그대로, 최근 4일 매출 0 (태그 고장)
        s = Settings.from_dict({"margin": 35})
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"], weekdays=g["weekdays"])
        self.assertTrue(rep["tracking"]["suspect"])
        self.assertGreater(rep["held"], 0)
        self.assertFalse([p for p in rep["proposals"] if p["op"] in ga.CUT_OPS])
        self.assertEqual(rep["insights"][0]["type"], "tracking_drop")
        # 평소대로면 의심하지 않음
        self.assertFalse(ga.tracking_check(self._g()["daily"])["suspect"])

    def test_device_down(self):
        g = self._g()
        s = Settings.from_dict({"margin": 35})
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"],
                         weekdays=g["weekdays"], devices=g["devices"])
        dev = [p for p in rep["proposals"] if p["op"] == "device_down"]
        self.assertEqual([p["target"] for p in dev], [{"campaignId": "102", "device": "DESKTOP"}])   # 잘 팔리는 모바일은 그대로
        self.assertTrue(0.7 <= dev[0]["after"] < 1.0)
        self.assertIn("PC에서", dev[0]["reason"] if "reason" in dev[0] else str(dev[0]))
        self.assertEqual(ga.cooldown_key("device_down", dev[0]["target"]), "dev:102:DESKTOP")
        self.assertEqual(geff.scope({"op": "device_down", "target": {"campaignId": "7", "device": "MOBILE"}})[0], "campaign")
        # 기기 자료가 없으면 제안 없음
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        self.assertFalse([p for p in rep["proposals"] if p["op"] == "device_down"])

    def test_negative_word_groups_waste_terms(self):
        g = self._g()
        s = Settings.from_dict({"margin": 35})
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        nw = [p for p in rep["proposals"] if p["op"] == "negative_word"]
        self.assertEqual([p["target"] for p in nw], [{"campaignId": "102", "text": "중고", "match": "PHRASE"}])
        self.assertIn("검색어 3개", nw[0]["reason"])
        # '중고' 가 든 검색어는 따로 막자고 하지 않음, 다른 손해 검색어는 그대로
        neg = [p["target"]["text"] for p in rep["proposals"] if p["op"] == "negative"]
        self.assertFalse([t for t in neg if "중고" in t])
        # 내 키워드에 든 단어(텀블러 · 머그컵)는 고르지 않음
        self.assertFalse([p for p in nw if p["target"]["text"] in ("텀블러", "머그컵")])
        self.assertEqual(geff.scope({"op": "negative_word", "target": {"campaignId": "7", "text": "중고"}})[0], "search_term_view")
        self.assertEqual(geff.judge("negative_word", {"cost": 100}, {"cost": 10}, 0, 0), "좋아짐")

    def test_ad_pause_weak_copy_only(self):
        g = self._g()
        s = Settings.from_dict({"margin": 35})
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"], ads=g["ads"])
        ap = [p for p in rep["proposals"] if p["op"] == "ad_pause"]
        self.assertEqual(len(ap), 1)                       # 비슷하게 파는 다른 광고그룹 문구는 그대로
        self.assertEqual(ap[0]["name"], "텀블러 · 텀블러 최저가 모음")
        self.assertEqual((ap[0]["before"], ap[0]["after"]), ("ENABLED", "PAUSED"))
        # 켜진 문구가 하나뿐이면 끄지 않음 (광고그룹이 멈춤)
        gid = ap[0]["target"]["adgroupId"]
        for a in g["ads"]:
            if a["adgroupId"] == gid and a["adId"] != ap[0]["target"]["adId"]:
                a["status"] = "PAUSED"
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"], ads=g["ads"])
        self.assertFalse([p for p in rep["proposals"] if p["op"] == "ad_pause"])
        self.assertTrue(ga.cooldown_key("ad_pause", ap[0]["target"]).startswith("kw:ad"))
        self.assertEqual(geff.scope({"op": "ad_pause", "target": {"campaignId": "7", "adgroupId": "8", "adId": "9"}}), ("ad_group", "ad_group.id = 8"))

    def test_learn_from_past_effects_halves_step(self):
        g = self._g()
        s = Settings.from_dict({"margin": 35})
        base = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        bd = next(p for p in base["proposals"] if p["op"] == "bid_down")
        past = [{"op": "bid_down", "verdict": v} for v in ("나빠짐", "나빠짐", "비슷", "좋아짐")]
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"], effects=past)
        bd2 = next(p for p in rep["proposals"] if p["id"] == bd["id"])
        self.assertLess(bd["after"], bd2["after"])                     # 덜 낮춤
        self.assertLess(bd2["after"], bd2["before"])                   # 그래도 방향은 같음
        self.assertIn("절반", bd2["reason"])
        self.assertTrue(any(i["type"] == "learned" for i in rep["insights"]))
        self.assertTrue(rep["learned"]["bid_down"]["careful"])
        # 나빠짐이 적으면 그대로
        ok = [{"op": "bid_down", "verdict": v} for v in ("나빠짐", "좋아짐", "좋아짐", "비슷")]
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"], effects=ok)
        self.assertEqual(next(p for p in rep["proposals"] if p["id"] == bd["id"])["after"], bd["after"])
        self.assertFalse(ga.learn([{"op": "pause", "verdict": "나빠짐"}] * 2)["pause"]["careful"])     # 2건으로는 판단 안 함

    def test_spike_alert_pauses_grow(self):
        g = self._g()
        s = Settings.from_dict({"margin": 35})
        calm = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        self.assertEqual(calm["alerts"], [])
        self.assertTrue([p for p in calm["proposals"] if p["op"] in ga.GROW_OPS])
        g["daily"][-1]["cost"] *= 3                    # 어제 광고비가 평소의 3배
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        self.assertEqual([a["type"] for a in rep["alerts"]], ["spike"])
        self.assertIn("배", rep["alerts"][0]["title"])
        self.assertFalse([p for p in rep["proposals"] if p["op"] in ga.GROW_OPS])     # 늘리는 제안은 쉼
        self.assertGreater(rep["heldGrow"], 0)
        self.assertTrue([p for p in rep["proposals"] if p["op"] in ga.CUT_OPS])        # 아끼는 제안은 그대로

    def test_low_quality_keywords(self):
        g = self._g()
        s = Settings.from_dict({"margin": 35})
        for k in g["keywords"]:
            if k["text"] == "유어몰 쿠폰":
                k["qs"] = 3.0                          # 잘 팔려 입찰을 올리자는 키워드인데 품질 점수가 낮음
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        names = [x["name"] for x in rep["lowQuality"]]
        self.assertEqual(names[0], "텀블러 추천")                       # 광고비 큰 순
        self.assertIn("머그컵", names)
        self.assertNotIn("보온 텀블러", names)                          # 7점은 빼고
        self.assertEqual(rep["lowQuality"][0]["weak"], ["ctr", "ad"])
        q = next(i for i in rep["insights"] if i["type"] == "quality")
        self.assertIn("광고 관련성 낮음 2개", q["detail"])
        self.assertIn("광고그룹을 따로", q["detail"])                    # 가장 많은 원인의 처방
        up = next(p for p in rep["proposals"] if p["op"] == "bid_up" and p["name"] == "유어몰 쿠폰")
        self.assertIn("품질 점수 3점", up["reason"])
        other = next(p for p in rep["proposals"] if p["op"] == "bid_up" and p["name"] == "유어몰")
        self.assertNotIn("품질 점수", other["reason"])
        self.assertEqual(ga.low_quality([{"text": "x", "qs": 0, "cost": 9}]), [])       # 점수 없음(0)은 판단 안 함

    def test_stopped_alert(self):
        daily = [{"date": f"2026-12-{d:02d}", "cost": 50_000, "clk": 100, "conv": 1, "sales": 90_000} for d in range(1, 9)]
        daily[-1].update(cost=0, clk=0, conv=0, sales=0)
        self.assertEqual([a["type"] for a in ga.find_alerts(daily)], ["stopped"])
        daily[-1].update(cost=9_000)                    # 작은 금액은 급증으로 보지 않음
        daily[:-1] = [dict(d, cost=1_000) for d in daily[:-1]]
        self.assertEqual(ga.find_alerts(daily), [])
        self.assertEqual(ga.find_alerts(daily[-1:]), [])

    def test_stopped_for_days_when_google_sends_no_rows(self):
        """12-24 실제 계정: 12-13 뒤로 멈췄는데 구글이 0원인 날을 안 보내 '운영 중'이라고 썼음."""
        g = self._g()
        daily = [{"date": f"2026-12-{d:02d}", "cost": 70_000, "clk": 100, "conv": 0, "sales": 0} for d in range(1, 14)]
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], daily, Settings.from_dict({"margin": 25}), until="2026-12-23",
                         status=[{"reasons": ["CAMPAIGN_ENDED", "NEW_UNKNOWN"]}])
        a = rep["alerts"][0]
        self.assertEqual((a["type"], a["days"], a["date"]), ("stopped", 10, "2026-12-14"))
        self.assertIn("10일째", a["title"])
        self.assertIn("12월 13일까지 하루 평균 70,000원", a["detail"])
        self.assertIn("구글이 알려 준 까닭: 캠페인 종료일이 지남.", a["detail"])
        self.assertEqual(a["why"], "캠페인 종료일이 지남")
        self.assertEqual(len(rep["daily"]), 23)
        self.assertFalse([p for p in rep["proposals"] if p["op"] in ga.GROW_OPS])          # 멈춘 광고에 늘리자고 하지 않음
        self.assertIn("10일째", greport.rule_comment(rep)[0])
        self.assertEqual(greport.payload(rep)["이상신호"][0]["제목"], a["title"])

    def test_lead_conversion_is_not_called_missing_purchase(self):
        c = ga.conversion_check({"actions": [{"name": "신청", "status": "ENABLED", "category": "SUBMIT_LEAD_FORM", "recent": 0}]})
        self.assertIn("최근 30일 0건", c["title"])
        self.assertIn("문의 전환이 맞습니다", c["detail"])

    def test_budget_exhaust_hour(self):
        g = self._g()
        s = Settings.from_dict({"margin": 35})
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"], hours=g["hours"])
        self.assertEqual([(x["campaignId"], x["hour"]) for x in rep["exhausted"]], [("105", 15)])
        up = next(p for p in rep["proposals"] if p["op"] == "budget_up")
        self.assertIn("15시쯤 바닥나", up["reason"])
        self.assertTrue(any(i["type"] == "exhaust" for i in rep["insights"]))
        self.assertEqual(ga.exhaust_hour([{"hour": h, "cost": 1} for h in range(24)]), 22)     # 고르게 쓰면 밤까지
        self.assertIsNone(ga.exhaust_hour([{"hour": 3, "cost": 0}]))

    def test_full_budget_is_seen_after_rest_week(self):
        """한 주 통째로 쉰 계정: 나간 날에 예산을 다 쓰는 쇼핑 캠페인은 '예산을 다 씀'으로 봐야 (28일로 나누면 75%만 쓴 것처럼 보임)."""
        def go(rest):
            g = self._g()
            c = next(x for x in g["campaigns"] if str(x["id"]) == "105")
            days = [d["date"] for d in g["daily"]][-28:]
            c.update(channel="SHOPPING", lostBudget=0.0, budget=c["cost"] / (28 - rest) / 0.95, bidding="MANUAL_CPC", targetRoas=0)
            daily = [d for d in g["daily"] if d["date"] not in days[8:8 + rest]]      # 구글은 안 나간 날의 줄을 보내지 않음
            rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], daily, Settings.from_dict({"margin": 35}), days=28, purchase=g["purchase"], since=days[0], until=days[-1])
            return next((p for p in rep["proposals"] if p["op"] == "budget_up" and p["target"]["campaignId"] == "105"), None)
        self.assertIn("예산을 거의 다 씀", go(0)["reason"])
        up = go(7)
        self.assertIsNotNone(up)
        self.assertAlmostEqual(up["perDayCost"] / up["before"], 0.95, places=1)


class DryRunTest(unittest.TestCase):
    def test_dry_run_reports_each_query_and_writes_nothing(self):
        run = _load("g_run4", "run.py")
        g = gdemo.generate(until=dt.date.today() - dt.timedelta(days=1))

        class Api:
            calls = []

            def __getattr__(self, name):
                def f(*a, **k):
                    self.calls.append(name)
                    if name == "ads":
                        raise run.GoogleAdsError(400, "INVALID_ARGUMENT", "x")
                    if name == "account":
                        return g["account"] | {"test": False}
                    if name == "purchase_values":
                        return g["purchase"][a[3]]
                    if name == "search":
                        return []
                    return g.get({"keywords": "keywords", "search_terms": "terms", "daily": "daily", "campaigns": "campaigns",
                                  "weekdays": "weekdays", "devices": "devices", "hours": "hours"}.get(name, ""), [])
                return f
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            ok = run.dry_run(Api(), "1234567890")
        text = out.getvalue()
        self.assertFalse(ok)                                   # 문구 질문 하나가 실패하면 알림
        self.assertIn("❌ 광고 문구별 성과 실패", text)
        self.assertIn("✅ 시간대별 성과", text)
        self.assertIn("시험 분석: 제안", text)
        self.assertIn("아무것도 바꾸지 않았습니다", text)
        self.assertFalse([c for c in Api.calls if c in ("mutate", "call")])

    def _g(self):
        return gdemo.generate(until=dt.date(2026, 12, 12))

    def test_margin_rules_and_auto_flag(self):
        s = Settings.from_dict({"margin": 35})
        g = self._g()
        base = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"])
        # 구매 0건에 돈만 쓴 검색어 제외는 자동 적용 표시, 그 밖은 아님
        negs = [p for p in base["proposals"] if p["op"] == "negative"]
        self.assertTrue(negs and all(p.get("auto") is True for p in negs))
        self.assertFalse([p for p in base["proposals"] if p.get("auto") and p["op"] != "negative"])
        # 머그컵 마진이 70% 면 머그컵 키워드는 덜 손해 → '머그컵' 끄기 제안이 사라지거나 약해짐
        g = self._g()
        rules = [{"match": "머그컵", "margin": 70}]
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"], margin_rules=rules)
        self.assertGreater(rep["marginApplied"], 0)
        self.assertTrue(any(i["type"] == "margin" for i in rep["insights"]))
        kb = {k["name"]: k for k in base["keywords"]}
        kr = {k["name"]: k for k in rep["keywords"]}
        self.assertAlmostEqual(kr["예쁜 머그컵"]["sales"], kb["예쁜 머그컵"]["sales"] * 2, delta=2)
        self.assertEqual(kr["보온 텀블러"]["sales"], kb["보온 텀블러"]["sales"])        # 규칙 밖은 그대로
        self.assertEqual(ga.margin_ratio(rules, 35, "머그잔"), None)
        self.assertEqual(ga.margin_ratio(rules, 35, "예쁜머그컵"), 2.0)
        # 자주 나빠진 종류는 자동 표시를 뗌
        g = self._g()
        rep = ga.analyze(g["campaigns"], g["keywords"], g["terms"], g["daily"], s, days=28, purchase=g["purchase"],
                         effects=[{"op": "negative", "verdict": "나빠짐"}] * 3)
        self.assertFalse([p for p in rep["proposals"] if p.get("auto")])


gsetup = _load("g_setup", "setup_google.py")


class FakeIdeas:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    def keyword_ideas(self, cid, seeds, url=""):
        self.calls.append((cid, list(seeds), url))
        return self.rows


IDEAS = [
    {"keyword": "강남 치과", "monthly": 9000, "comp": "HIGH", "low": 1200, "high": 5200},
    {"keyword": "강남역 치과", "monthly": 3000, "comp": "HIGH", "low": 900, "high": 3900},
    {"keyword": "치과 임플란트", "monthly": 20000, "comp": "HIGH", "low": 2000, "high": 9000},
    {"keyword": "치과 추천", "monthly": 4000, "comp": "MEDIUM", "low": 0, "high": 0},
    {"keyword": "치과", "monthly": 50000, "comp": "HIGH", "low": 800, "high": 3000},
    {"keyword": "강아지 미용", "monthly": 8000, "comp": "LOW", "low": 300, "high": 900},     # 업종 · 지역 낱말 없음
    {"keyword": "치과 야간진료", "monthly": 5, "comp": "LOW", "low": 300, "high": 900},     # 검색수 적음
]


class SetupTest(unittest.TestCase):
    def test_width_counts_korean_as_two(self):
        self.assertEqual(gsetup.width("abc"), 3)
        self.assertEqual(gsetup.width("치과"), 4)
        self.assertEqual(gsetup.fit("가" * 20, 30), "가" * 15)
        self.assertEqual(gsetup.fit("  강남   치과 ", 30), "강남 치과")

    def test_build_setup_without_ai(self):
        api = FakeIdeas(IDEAS)
        plan = gsetup.build_setup(api, "123", {"business": "치과", "region": "강남", "url": "https://ex.com"}, existing={"치과"})
        self.assertEqual(api.calls[0][1][:2], ["치과", "강남 치과"])
        self.assertEqual(api.calls[0][2], "https://ex.com")
        names = [k["keyword"] for g in plan["groups"] for k in g["keywords"]]
        self.assertNotIn("치과", names)                      # 이미 계정에 있음
        self.assertNotIn("강아지 미용", names)
        self.assertNotIn("치과 야간진료", names)
        self.assertEqual(plan["groups"][0]["name"], "지역 키워드")
        self.assertEqual([k["keyword"] for k in plan["groups"][0]["keywords"]], ["강남 치과", "강남역 치과"])
        for g in plan["groups"]:
            self.assertGreaterEqual(len(g["headlines"]), 3)
            self.assertGreaterEqual(len(g["descriptions"]), 2)
            self.assertTrue(all(gsetup.width(h) <= 30 for h in g["headlines"]))
            self.assertTrue(all(gsetup.width(d) <= 90 for d in g["descriptions"]))
            self.assertEqual(len(set(g["headlines"])), len(g["headlines"]))
        k = plan["groups"][0]["keywords"][0]
        self.assertEqual(k["bid"], 2200)                    # 1200 + (5200-1200)*0.25
        no_bid = next(k for g in plan["groups"] for k in g["keywords"] if k["keyword"] == "치과 추천")
        self.assertEqual(no_bid["bid"], gsetup.DEFAULT_BID)
        self.assertGreater(plan["estDaily"], 0)
        self.assertNotIn("—", json.dumps(plan, ensure_ascii=False))

    def test_budget_lowers_bids_and_local_less(self):
        full = gsetup.build_setup(FakeIdeas([dict(x) for x in IDEAS]), "1", {"business": "치과", "region": "강남", "url": "u"})
        cut = gsetup.build_setup(FakeIdeas([dict(x) for x in IDEAS]), "1", {"business": "치과", "region": "강남", "url": "u", "budget": 30000})
        self.assertLess(cut["estDaily"], full["estDaily"])
        self.assertEqual(cut["budget"], 30000)
        bid = lambda p, w: next(k["bid"] for g in p["groups"] for k in g["keywords"] if k["keyword"] == w)
        self.assertGreater(bid(cut, "강남 치과") / bid(full, "강남 치과"), bid(cut, "치과 임플란트") / bid(full, "치과 임플란트"))

    def test_no_url_and_no_keywords(self):
        p = gsetup.build_setup(FakeIdeas(IDEAS), "1", {"business": "치과", "region": "강남"})
        self.assertIn("홈페이지 주소가 없어", p["note"])
        self.assertEqual(gsetup.build_setup(FakeIdeas([]), "1", {"business": "치과"})["groups"], [])
        self.assertIsNone(gsetup.build_setup(FakeIdeas(IDEAS), "1", {"business": " "}))

    def test_setup_due(self):
        run = _load("g_run_setup", "run.py")
        today = dt.date(2026, 12, 15)
        live = [{"cost": 100, "status": "ENABLED"}]
        self.assertFalse(run.setup_due(None, [], today))
        self.assertFalse(run.setup_due({"business": ""}, [], today))
        self.assertTrue(run.setup_due({"business": "치과"}, [], today))                         # 캠페인 없는 새 계정
        self.assertTrue(run.setup_due({"business": "치과", "at": "2026-12-13"}, live, today))   # 다시 짜기, 요청 직후
        self.assertFalse(run.setup_due({"business": "치과", "at": "2026-12-01"}, live, today))


class ConversionCheckTest(unittest.TestCase):
    def act(self, **k):
        return {"id": "1", "name": "x", "status": "ENABLED", "category": "PURCHASE", "type": "WEBPAGE", "primary": True, "recent": 3.0, **k}

    def test_states(self):
        self.assertIsNone(ga.conversion_check(None))
        self.assertEqual(ga.conversion_check({"actions": []})["status"], "none")
        self.assertEqual(ga.conversion_check({"actions": [self.act(status="PAUSED")]})["status"], "none")
        self.assertEqual(ga.conversion_check({"actions": [self.act(category="SUBMIT_LEAD_FORM")]})["status"], "no_purchase")
        silent = ga.conversion_check({"actions": [self.act(recent=0.0)]})
        self.assertEqual(silent["status"], "silent")
        self.assertIn("결제 완료", silent["detail"])
        ok = ga.conversion_check({"actions": [self.act(), self.act(type="GOOGLE_ANALYTICS_4_PURCHASE", recent=0.0)]})
        self.assertEqual((ok["status"], ok["purchase"], ok["recent"]), ("ok", 2, 3.0))
        self.assertEqual(ok["actions"][1]["how"], "GA4 구매")
        # 최근 수를 못 읽었으면 '안 잡힘'으로 단정하지 않음
        self.assertEqual(ga.conversion_check({"actions": [self.act(recent=None)]})["status"], "ok")

    def test_demo_and_report(self):
        c = ga.conversion_check(gdemo.CONVERSION_SETUP)
        self.assertEqual(c["status"], "ok")
        html = greport._conv({"conversionSetup": c})
        self.assertIn("문의", html)
        self.assertIn("GA4 구매", html)
        self.assertNotIn("\u2014", html)


cg = _load("copy_google", "copy_google.py")
grun = _load("g_run_copy", "run.py")


class CopyTest(unittest.TestCase):
    def ad(self, gid, aid, clk, imp, **k):
        return {"campaignId": "1", "campaign": "캠", "adgroupId": gid, "adgroup": f"그룹{gid}", "adId": aid, "status": "ENABLED", "rsa": True,
                "headlines": ["지금 제목"], "descriptions": ["지금 설명입니다."], "finalUrl": "https://ex.com/", "cost": clk * 100.0,
                "imp": imp, "clk": clk, "conv": 0, "sales": 0, **k}

    def ask(self, system, user, schema):
        self.seen = json.loads(user)
        return {"headlines": ["지금 제목", "새 제목 하나", "새 제목 둘", "새 제목 셋", "가" * 16, "느낌표!"],
                "descriptions": ["새 설명 하나입니다.", "새 설명 둘입니다.", "지금 설명입니다."], "angle": "신뢰"}

    def test_candidates(self):
        ads = [self.ad("10", "1", 300, 3000),                                    # 문구 하나뿐 → 후보
               self.ad("20", "2", 30, 3000), self.ad("20", "3", 30, 3000),      # 클릭률 1% (평균보다 많이 낮음) → 후보
               self.ad("30", "4", 300, 3000), self.ad("30", "5", 300, 3000), self.ad("30", "6", 300, 3000),   # 이미 3개 → 빼기
               self.ad("40", "7", 5, 200),                                      # 노출이 적음 → 빼기
               self.ad("50", "8", 300, 3000, finalUrl="")]                      # 연결 페이지 없음 → 빼기
        got = {c["adgroupId"]: c["why"] for c in cg.candidates(ads, [])}
        self.assertEqual(set(got), {"10", "20"})
        self.assertIn("하나뿐", got["10"])
        self.assertIn("클릭률", got["20"])
        # 끄자고 한 광고그룹은 3개여도 후보
        got = cg.candidates(ads, [{"op": "ad_pause", "target": {"adgroupId": "30"}}])
        self.assertIn("30", {c["adgroupId"] for c in got})
        self.assertLessEqual(len(got), cg.COPY_MAX_GROUPS)

    def test_suggest_filters_and_shape(self):
        ads = [self.ad("10", "1", 300, 3000)]
        kws = [{"adgroupId": "10", "status": "ENABLED", "text": "강남 치과", "clk": 100}]
        terms = [{"adgroupId": "10", "term": "강남 치과 임플란트", "conv": 2, "sales": 100000}]
        out = cg.suggest({"proposals": []}, ads, kws, terms, ask=self.ask)
        self.assertEqual(len(out), 1)
        p = out[0]
        self.assertEqual((p["op"], p["id"], p["unit"]), ("add_ad", "addad:10", "text"))
        t = p["target"]
        self.assertEqual(t["headlines"], ["새 제목 하나", "새 제목 둘", "새 제목 셋"], "지금 문구 · 너무 긴 줄 · 느낌표는 버림 (자르지 않음)")
        self.assertEqual(t["descriptions"], ["새 설명 하나입니다.", "새 설명 둘입니다."])
        self.assertEqual(t["finalUrl"], "https://ex.com/")
        self.assertIn("강남 치과", self.seen["키워드(클릭 많은 순)"])
        self.assertIn("강남 치과 임플란트", self.seen["잘 팔린 검색어"])
        self.assertNotIn("—", p["reason"])
        # AI 가 없거나 줄이 모자라면 내지 않음
        self.assertEqual(cg.suggest({"proposals": []}, ads, kws, terms, ask=lambda *a: None), [])
        self.assertEqual(cg.suggest({"proposals": []}, ads, kws, terms, ask=lambda *a: {"headlines": ["하나"], "descriptions": ["둘", "셋"], "angle": ""}), [])

    def test_add_copy_rests_recent_group(self):
        ads = [self.ad("10", "1", 300, 3000)]
        rep = {"proposals": []}
        today = dt.date(2026, 12, 15)
        with contextlib.redirect_stdout(io.StringIO()):
            grun.add_copy(rep, ads, [], [], [{"op": "add_ad", "target": {"adgroupId": "10"}, "doneAt": "2026-12-10T00:00:00Z"}], today, ask=self.ask)
        self.assertEqual(rep["proposals"], [], "14일 안에 새 문구를 넣은 광고그룹은 쉼")
        with contextlib.redirect_stdout(io.StringIO()):
            grun.add_copy(rep, ads, [], [], [{"op": "add_ad", "target": {"adgroupId": "10"}, "doneAt": "2026-11-20T00:00:00Z"}], today, ask=self.ask)
        self.assertEqual(len(rep["proposals"]), 1)
        self.assertEqual(ga.cooldown_key("add_ad", {"adgroupId": "10"}), "addad:10")

    def test_normalize_ad_reads_copy(self):
        r = {"campaign": {"id": "1"}, "adGroup": {"id": "2"}, "adGroupAd": {"status": "ENABLED", "ad": {"id": "3", "finalUrls": ["https://ex.com/a"],
             "responsiveSearchAd": {"headlines": [{"text": "제목A"}], "descriptions": [{"text": "설명A"}]}}}, "metrics": {}}
        a = gapi.normalize_ad(r)
        self.assertEqual((a["headlines"], a["descriptions"], a["finalUrl"], a["rsa"]), (["제목A"], ["설명A"], "https://ex.com/a", True))


class MonthTest(unittest.TestCase):
    """월간 보고서: 지어낸 자료로."""

    def setUp(self):
        import month_google
        self.mg = month_google
        self.now = gdemo.generate(until=dt.date(2026, 12, 31), days=31)
        self.old = gdemo.generate(until=dt.date(2026, 11, 30), days=30, seed=5)
        self.plan = [{"id": "margin", "title": "마진율 알려 주기"},
                     {"id": "tag", "title": "태그 달기", "why": "왜", "how": "코드를 붙입니다. 붙인 뒤 '구매 추적 점검표'에서 확인합니다."}]

    def make(self, now=None, old=None, **kw):
        s = Settings.from_dict({"margin": 35, "marginConfirmed": True, **kw})
        return self.mg.build("2026-12", now or self.now, self.old if old is None else old, s, daily=self.now["daily"], plan=self.plan)

    def test_settle(self):
        d, f = dt.date, self.mg.settle
        def m(conv=3, ym="2026-12"):
            return {"month": ym, "totals": {"conv": conv}, "next": ["새"]}
        self.assertEqual(f(m(), d(2027, 1, 1), ["전"]), {**m(), "settleOn": "2027-01-08"})
        self.assertEqual(f(m(), d(2027, 1, 8), ["전"]), {**m(), "next": ["전"], "settledOn": "2027-01-08"})
        self.assertEqual(f(m(), d(2027, 1, 20))["next"], ["새"])            # 늦게 처음 만든 것
        self.assertEqual(f(m(0), d(2027, 1, 1)), m(0))                     # 셀 것이 없으면 바뀔 숫자도 없음
        self.assertEqual(f(m(ym="2027-02"), d(2027, 3, 1))["settleOn"], "2027-03-08")

    def test_due(self):
        d = dt.date
        self.assertEqual(self.mg.due(d(2027, 1, 1), ""), "2026-12")
        self.assertEqual(self.mg.due(d(2027, 1, 8), "2026-12"), "2026-12")
        self.assertEqual(self.mg.due(d(2027, 1, 9), "2026-12"), "2026-12")
        for day in (2, 7, 10):
            self.assertIsNone(self.mg.due(d(2027, 1, day), "2026-12"), "이미 드린 보고서를 날마다 바꾸지 않음")
        self.assertEqual(self.mg.due(d(2027, 1, 20), "2026-11"), "2026-12")

    def test_numbers_are_google_raw(self):
        m = self.make()
        self.assertEqual((m["month"], m["period"]["days"], m["prevMonth"]["month"], m["prevMonth"]["days"]), ("2026-12", 31, "2026-11", 30))
        buy = self.now["purchase"]["campaign"].values()
        self.assertEqual(m["totals"]["sales"], round(sum(x["sales"] for x in buy)))
        self.assertGreater(m["totals"]["other"], 0)
        self.assertEqual(m["basis"], "purchase")
        self.assertTrue(m["good"] and m["weak"] and m["words"])
        self.assertEqual([x["title"] for x in m["next"]], ["태그 달기"])
        self.assertNotIn("점검표", m["next"][0]["how"])
        self.assertNotIn("35", json.dumps(m["settings"]))

    def test_no_profit_until_margin_known(self):
        m = self.make(marginConfirmed=False)
        self.assertNotIn("profit", m["totals"])
        self.assertNotIn("profit", m["prevMonth"])
        self.assertEqual(m["weak"], [])
        self.assertNotRegex(" ".join(m["summary"]), "남았습니다|손해")

    def test_no_purchase_month_never_claims_profit(self):
        """구매가 0건이라 '전환 전체'로 물러난 달: 문의 금액을 매출로 보고 이익을 말하지 않고, 전달 구매와도 견주지 않음."""
        m = self.make(now={**self.now, "purchase": {"campaign": {}, "keyword": {}, "term": {}}})
        self.assertEqual(m["basis"], "all")
        self.assertNotIn("profit", m["totals"])
        self.assertNotIn("sales", m["prevMonth"])
        self.assertIsNone(m["cause"])

    def test_nothing_spent_and_first_month(self):
        self.assertIsNone(self.make(now={**self.now, "campaigns": [{**c, "cost": 0} for c in self.now["campaigns"]]}))
        m = self.mg.build("2026-12", self.now, None, Settings.from_dict({"margin": 35}))
        self.assertIsNone(m["prevMonth"])
        self.assertNotIn("지난달", " ".join(m["summary"]))

    def test_rested_month_says_so(self):
        """쉰 달을 '광고비가 줄었습니다'로만 말하지 않음. 안 나간 날이 자료에 아예 없어도 0원으로 셈."""
        day = lambda y, m, n, c: [{"date": f"{y}-{m:02d}-{i:02d}", "cost": c} for i in range(1, n + 1)]      # noqa: E731
        s = Settings.from_dict({"margin": 35, "marginConfirmed": True})
        go = lambda now, old: self.mg.build("2026-12", self.now, {**self.old, "daily": old}, s, daily=now)    # noqa: E731
        m = go(day(2026, 12, 12, 9000), day(2026, 11, 30, 9000))
        text = " ".join(m["summary"])
        self.assertEqual((m["run"]["ran"], m["run"]["rested"], m["prevMonth"]["run"]["ran"]), (12, True, 30))
        self.assertIn("31일 중 12일만 광고가 나갔습니다. 12월 12일이 마지막", text)
        self.assertIn("결제 수단", text)
        self.assertEqual(([len(m["daily"])], m["daily"][-1]), ([31], {"date": "2026-12-31", "cost": 0}))
        self.assertNotIn("비즈머니", text)
        self.assertIn("광고가 나간 날만 견주면 하루 평균 광고비는", text)
        full = go(day(2026, 12, 31, 9000), day(2026, 11, 30, 9000))
        self.assertEqual(full["run"]["line"], "")
        self.assertNotIn("나간 날만", " ".join(full["summary"]))
        self.assertNotIn("run", go([], []), "하루별 자료를 못 읽었으면 말하지 않음")

    def test_spend_line(self):
        from idle_days import spend_line
        run = lambda n, r: {"ran": n, "rested": r}      # noqa: E731
        old = {"cost": 300000, "days": 30}
        self.assertEqual(spend_line(100000, 30, run(10, True), {**old, "run": run(30, False)}), "광고가 나간 날만 견주면 하루 평균 광고비는 지난달과 비슷합니다.")
        self.assertIn("67% 줄었습니다. 줄어든 데에는 광고가 쉰 날의 몫", spend_line(100000, 30, run(10, True), old))
        self.assertEqual(spend_line(300000, 30, run(30, False), {"cost": 100000, "days": 30, "run": run(10, True)}), "광고가 나간 날만 견주면 하루 평균 광고비는 지난달과 비슷합니다.")
        self.assertEqual(spend_line(150000, 30, run(30, False), {**old, "run": run(30, False)}), "하루 평균 광고비는 지난달보다 50% 줄었습니다.")

    def test_cause(self):
        c = self.mg.cause
        base = {"cost": 100000, "clk": 1000, "conv": 50}
        self.assertEqual(c({**base, "cost": 150000}, base, "구매")["main"], "cpc")
        r = c({**base, "conv": 30}, base, "구매")
        self.assertEqual((r["main"], r["worse"]), ("rate", True))
        self.assertIn("줄었습니다", r["why"])
        self.assertFalse(c({**base, "conv": 90}, base, "구매")["worse"])
        self.assertIsNone(c({**base, "conv": 5}, base, "구매"))
        self.assertIsNone(c({**base, "conv": 51}, base, "구매"))

    def test_sync_is_soft(self):
        from unittest import mock
        run = _load("g_run_month", "run.py")
        dash, s, day = mock.Mock(), Settings.from_dict({"margin": 35}), dt.date(2027, 1, 1)
        dash.put_monthly.return_value = {"ok": True}

        class Api:
            def __init__(self, g, o):
                self.g, self.o = g, o

            def campaigns(self, cid, a, b):
                return (self.g if a == "2026-12-01" else self.o)["campaigns"]

            def keywords(self, *a):
                raise RuntimeError("못 읽음")

            def search_terms(self, *a):
                return self.g["terms"]

            def daily(self, *a):
                return self.g["daily"]

            def purchase_values(self, cid, a, b, lvl):
                return (self.g if a == "2026-12-01" else self.o)["purchase"][lvl]
        api = Api(self.now, self.old)
        self.assertTrue(run.add_monthly(api, dash, "1", {"month": ""}, s, {}, day))
        self.assertEqual(dash.put_monthly.call_args[0][:2], ("1", "2026-12"))
        dash.put_monthly.reset_mock()
        self.assertFalse(run.add_monthly(api, dash, "1", {}, s, {}, day))                         # 홈페이지가 아직 받지 못하는 판
        self.assertFalse(run.add_monthly(api, dash, "1", {"month": "2026-12"}, s, {}, dt.date(2027, 1, 7)))
        sent = [{"title": "이미 드린 할 일", "why": "", "how": ""}]
        self.assertTrue(run.add_monthly(api, dash, "1", {"month": "2026-12", "monthNext": sent}, s, {}, dt.date(2027, 1, 8)))
        m = dash.put_monthly.call_args[0][2]
        self.assertEqual((m["next"], m["settledOn"]), (sent, "2027-01-08"))
        self.assertTrue(run.add_monthly(api, dash, "1", {"month": "2026-11", "monthNext": sent}, s, {}, dt.date(2027, 1, 8)))
        self.assertNotEqual(dash.put_monthly.call_args[0][2]["next"], sent, "앞선 달의 할 일을 옮겨 오지 않음")
        dash.put_monthly.reset_mock()
        api.purchase_values = mock.Mock(side_effect=RuntimeError("x"))
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertFalse(run.add_monthly(api, dash, "1", {"month": ""}, s, {}, day))          # 구매를 못 읽으면 만들지 않음
        dash.put_monthly.assert_not_called()
