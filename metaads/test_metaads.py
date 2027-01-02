"""메타 광고 리포트 테스트 (실제 메타 접속 없이 가짜 응답으로).

실행:  python -m unittest metaads/test_metaads.py   (저장소 최상위에서)
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

for _k in [k for k in os.environ if k.startswith(("META_", "ANTHROPIC_", "ACTIONS_ID_TOKEN_", "GITHUB_"))]:
    os.environ.pop(_k, None)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "naverads"))

import demo                                                    # noqa: E402
import importlib.util                                          # noqa: E402

# naverads 에도 run.py 가 있어 이름이 겹침 — 파일 경로로 불러옴
_spec = importlib.util.spec_from_file_location("meta_run", HERE / "run.py")
run = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(run)
from analyze import Settings                                   # noqa: E402
from analyze_meta import analyze, budget_moves, fatigue       # noqa: E402
from analyze import Item                                       # noqa: E402
from meta_api import MetaAds, MetaAdsError, normalize, split_windows   # noqa: E402
from report import build_html, payload, rule_comment          # noqa: E402
import apply as applier                                        # noqa: E402
import copy_ideas as ci                                        # noqa: E402
import diagnose as dg                                          # noqa: E402
import blocked                                                 # noqa: E402
import journey as jn                                           # noqa: E402
import restart as rs                                           # noqa: E402
import month_report as mr                                      # noqa: E402
import datetime as dt                                          # noqa: E402


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener_of(*responses, seen=None):
    """차례대로 응답. dict → 200, (code, dict) → HTTP 오류."""
    queue = list(responses)

    def op(req, timeout=0):
        assert req.get_header("Authorization", "").startswith("Bearer ")
        if seen is not None:
            seen.append(req.full_url)
        r = queue.pop(0)
        if isinstance(r, tuple):
            raise urllib.error.HTTPError(req.full_url, r[0], "err", {}, io.BytesIO(json.dumps(r[1]).encode()))
        return _Resp(json.dumps(r).encode())
    return op


def row(**kw):
    base = {"date": "2026-11-01", "campaign_id": "c1", "campaign": "캠페인", "objective": "OUTCOME_SALES",
            "adset_id": "s1", "adset": "세트", "ad_id": "a1", "ad": "소재", "spend": 10000, "imp": 1000,
            "reach": 800, "freq": 1.25, "link_clk": 20, "conv_click": 0, "conv_view": 0, "value_click": 0, "value_view": 0}
    base.update(kw)
    return base


class ApiTest(unittest.TestCase):
    def test_split_windows_click_and_view(self):
        acts = [{"action_type": "link_click", "value": "50"},
                {"action_type": "omni_purchase", "value": "5", "7d_click": "3", "1d_view": "2"},
                {"action_type": "purchase", "value": "5", "7d_click": "3", "1d_view": "2"}]
        self.assertEqual(split_windows(acts), (3.0, 2.0))     # 같은 구매를 두 번 세지 않음
        self.assertEqual(split_windows([{"action_type": "purchase", "value": "4"}]), (4.0, 0.0))
        self.assertEqual(split_windows(None), (0.0, 0.0))

    def test_normalize(self):
        r = normalize({"date_start": "2026-11-01", "ad_id": "9", "ad_name": "A", "spend": "1234.5",
                       "inline_link_clicks": "10", "objective": "OUTCOME_SALES",
                       "actions": [{"action_type": "omni_purchase", "7d_click": "2", "1d_view": "1"}],
                       "action_values": [{"action_type": "omni_purchase", "7d_click": "90000", "1d_view": "45000"}]})
        self.assertEqual((r["spend"], r["link_clk"], r["conv_click"], r["value_view"]), (1234.5, 10, 2, 45000))

    def test_paging_and_appsecret_proof(self):
        seen = []
        nxt = "https://graph.facebook.com/v27.0/act_1/insights?after=x&access_token=t"
        api = MetaAds("t", app_secret="s", opener=opener_of(
            {"data": [{"ad_id": "1"}], "paging": {"next": nxt}}, {"data": [{"ad_id": "2"}]}, seen=seen))
        rows = api.daily_ad_rows("1", "2026-11-01", "2026-11-28")
        self.assertEqual([r["ad_id"] for r in rows], ["1", "2"])
        q = urllib.parse.parse_qs(urllib.parse.urlparse(seen[0]).query)
        self.assertNotIn("access_token", q)          # 토큰은 주소에 넣지 않음
        self.assertIn("/act_1/insights", seen[0])
        self.assertEqual(q["level"], ["ad"])
        self.assertIn("appsecret_proof", q)
        self.assertEqual(json.loads(q["action_attribution_windows"][0]), ["7d_click", "1d_view"])

    def test_retry_on_rate_limit(self):
        sleeps = []
        api = MetaAds("t", sleep=sleeps.append, opener=opener_of(
            (400, {"error": {"code": 17, "message": "limit"}}), {"id": "1", "name": "x"}))
        self.assertEqual(api.me()["id"], "1")
        self.assertEqual(len(sleeps), 1)

    def test_token_error_has_hint(self):
        api = MetaAds("t", opener=opener_of((400, {"error": {"code": 190, "message": "expired"}})))
        with self.assertRaises(MetaAdsError) as cm:
            api.me()
        self.assertEqual(cm.exception.code, 190)
        self.assertIn("토큰", cm.exception.hint)

    def test_empty_token_rejected(self):
        with self.assertRaises(MetaAdsError):
            MetaAds("")


class AnalyzeTest(unittest.TestCase):
    def setUp(self):
        self.s = Settings.from_dict({"margin": 30, "vat": True})
        d, r, p, a = demo.generate()
        self.rep = analyze(d, r, p, self.s, account=a)
        self.ads = {x["name"]: x for x in self.rep["ads"]}

    def test_view_through_excluded(self):
        t = self.rep["totals"]
        self.assertGreater(t["metaSales"], t["sales"])
        self.assertEqual(t["metaSales"], t["clickSales"] + t["viewSales"])
        self.assertTrue(any(i["type"] == "view" for i in self.rep["insights"]))

    def test_tracking_break_holds_cuts(self):
        self.assertFalse(self.rep["tracking"]["suspect"])
        d, r, p, a = demo.generate()
        last = sorted({x["date"] for x in d})[-4:]
        for x in d:
            if x["date"] in last:
                x["value_click"] = x["value_view"] = 0      # 클릭은 그대로, 최근 4일 구매 0 (픽셀 고장)
                x["conv_click"] = x["conv_view"] = 0
        rep = analyze(d, r, p, self.s, account=a)
        self.assertTrue(rep["tracking"]["suspect"])
        self.assertGreater(rep["held"], 0)
        self.assertEqual(rep["insights"][0]["type"], "tracking_drop")
        buys = [x for x in rep["ads"] + rep["adsets"] if not x.get("isLead")]
        self.assertFalse([x for x in buys if x["verdict"] in ("감액", "중단 검토")])

    def test_spike_alert_holds_increase(self):
        self.assertEqual(self.rep["alerts"], [])
        d, r, p, a = demo.generate()
        last = max(x["date"] for x in d)
        for x in d:
            if x["date"] == last:
                x["spend"] *= 3                             # 어제 광고비가 평소의 3배
        rep = analyze(d, r, p, self.s, account=a)
        self.assertEqual([x["type"] for x in rep["alerts"]], ["spike"])
        self.assertGreater(rep["heldGrow"], 0)
        self.assertFalse([x for x in rep["ads"] + rep["adsets"] if x["verdict"] == "증액"])
        self.assertTrue([x for x in rep["ads"] + rep["adsets"] if x["verdict"] in ("감액", "중단 검토")])   # 줄이기는 그대로
        self.assertFalse([m for m in rep["budgetMoves"]])                                                    # 옮겨 받을 곳도 없음

    def test_stopped_alert_counts_missing_day_as_zero(self):
        from analyze_meta import find_alerts
        rows = [{"date": f"2026-12-{k:02d}", "spend": 30_000, "link_clk": 50} for k in range(1, 9)]
        self.assertEqual(find_alerts(rows, "2026-12-08"), [])
        self.assertEqual([x["type"] for x in find_alerts(rows, "2026-12-09")], ["stopped"])   # 어제 행이 아예 없음 = 0원
        a = find_alerts(rows, "2026-12-18")[0]                                                # 열흘째여도 계속 알림
        self.assertEqual((a["days"], a["date"]), (10, "2026-12-09"))
        self.assertIn("12월 8일까지 하루 평균 30,000원", a["detail"])
        self.assertEqual(find_alerts(rows[:1], ""), [])

    def test_basis_all_counts_view(self):
        d, r, p, a = demo.generate()
        rep = analyze(d, r, p, self.s, basis="all", account=a)
        self.assertAlmostEqual(rep["totals"]["sales"], rep["totals"]["metaSales"], delta=5)

    def test_verdicts(self):
        self.assertEqual(self.ads["영상_착용샷_15초"]["verdict"], "증액")
        self.assertEqual(self.ads["카드뉴스_사이즈팁"]["verdict"], "중단 검토")
        self.assertEqual(self.ads["UGC_고객후기"]["verdict"], "판단 보류")
        self.assertNotIn("입찰가", " ".join(x["action"] for x in self.rep["ads"] + self.rep["adsets"]))

    def test_awareness_campaign_not_judged_on_sales(self):
        brand = self.ads["브랜드영상_30초"]
        self.assertEqual(brand["verdict"], "판단 보류")
        self.assertIn("목적", brand["note"])

    def test_fatigued_creative_not_raised(self):
        img = self.ads["이미지_20%할인"]
        self.assertEqual(img["fatigue"]["level"], "교체")
        self.assertNotEqual(img["verdict"], "증액")
        self.assertIn("교체", img["action"])
        self.assertEqual([f["name"] for f in self.rep["fatigue"]], ["이미지_20%할인"])

    def test_budget_moves_capped(self):
        sets = {x["name"]: x for x in self.rep["adsets"]}
        moved = {}
        for m in self.rep["budgetMoves"]:
            moved[m["to"]] = moved.get(m["to"], 0) + m["perDay"]
        for name, amt in moved.items():
            self.assertLessEqual(amt, sets[name]["cost"] / self.rep["period"]["days"] * 0.2 + 100)

    def test_budget_moves_unit(self):
        win = Item(id="w", name="W", level="adset"); win.cost = 280000; win.verdict = "증액"; win.real_roas = 5
        lose = Item(id="l", name="L", level="adset"); lose.cost = 140000; lose.verdict = "중단 검토"
        moves, saved = budget_moves([win, lose], 28, 0.2)
        self.assertEqual(moves, [{"from": "L", "to": "W", "perDay": 2000}])
        self.assertEqual(saved, 3000)

    def test_fatigue_rules(self):
        prior = {"imp": 10000, "link_clk": 200, "reach": 5000, "freq": 2}
        self.assertEqual(fatigue({"imp": 10000, "link_clk": 120, "reach": 3000, "freq": 3.3}, prior)["level"], "교체")
        self.assertIsNone(fatigue({"imp": 10000, "link_clk": 190, "reach": 3000, "freq": 3.3}, prior))
        self.assertIsNone(fatigue({"imp": 500, "link_clk": 1, "reach": 100, "freq": 5}, prior))   # 노출 적음
        self.assertEqual(fatigue({"imp": 10000, "link_clk": 190, "reach": 2000, "freq": 5}, prior)["level"], "주의")

    def test_no_conversion_tracking(self):
        daily = [row(ad_id=f"a{i}", ad=f"소재{i}", link_clk=40 + i, spend=20000 * (i + 1)) for i in range(3)]
        rep = analyze(daily, [], [], self.s)
        self.assertEqual(rep["mode"], "efficiency")
        self.assertEqual(rep["totals"]["profit"], 0)
        self.assertIn("픽셀", " ".join(rule_comment(rep)))

    def test_report_page_and_payload(self):
        page = build_html(self.rep, rule_comment(self.rep), False)
        self.assertIn("가상 데이터", page)
        self.assertIn("보기만 하고", page)
        json.dumps(payload(self.rep), ensure_ascii=False)       # AI 에 보낼 수 있는 형태


class LeadTest(unittest.TestCase):
    def setUp(self):
        self.s = Settings.from_dict({"margin": 30, "vat": True})
        self.data = demo.generate()

    def run_with(self, **conf):
        d, r, p, a = self.data
        return analyze(d, r, p, Settings.from_dict({"margin": 30, "vat": True, **conf}), account=a)

    def test_lead_actions_parsed(self):
        r = normalize({"actions": [{"action_type": "lead", "7d_click": "4", "1d_view": "1"},
                                   {"action_type": "onsite_conversion.lead_grouped", "7d_click": "4"}]})
        self.assertEqual((r["lead_click"], r["lead_view"], r["conv_click"]), (4, 1, 0))   # 신청을 구매로 세지 않음

    def test_lead_ads_judged_by_cost_per_lead(self):
        rep = self.run_with()
        ads = {x["name"]: x for x in rep["ads"]}
        self.assertEqual(ads["상담폼_무료견적"]["verdict"], "증액")          # 싸게 받는 소재
        self.assertEqual(ads["상담폼_이벤트경품"]["verdict"], "중단 검토")    # 건당 비용이 평균의 3배
        self.assertTrue(all(ads[n].get("cpl") for n in ("상담폼_무료견적", "상담폼_시공사례", "상담폼_이벤트경품")))
        self.assertEqual(rep["leads"]["valueSource"], "implied")
        self.assertTrue(any(i["type"] == "leads" for i in rep["insights"]))

    def test_guessed_lead_value_not_in_profit(self):
        rep = self.run_with()
        t = rep["totals"]
        self.assertEqual(t["leadProfit"], 0)
        self.assertAlmostEqual(t["cost"], t["buyCost"] + t["leadCost"], delta=1)   # 반올림
        buy = [x for x in rep["ads"] if not x.get("isLead")]
        self.assertAlmostEqual(t["profit"], sum(x["profit"] for x in buy), delta=len(buy))

    def test_known_lead_value(self):
        rep = self.run_with(leadValue=40000)
        self.assertEqual(rep["leads"]["valueSource"], "manual")
        self.assertGreater(rep["totals"]["leadProfit"], 0)
        self.assertIn("상담폼_시공사례", [x["name"] for x in rep["ads"] if x["verdict"] == "증액"])

    def test_budget_never_crosses_lead_and_purchase(self):
        rep = self.run_with()
        kind = {x["name"]: bool(x.get("isLead")) for x in rep["adsets"]}
        for m in rep["budgetMoves"]:
            self.assertEqual(kind[m["from"]], kind[m["to"]])

    def test_page_hides_guessed_money(self):
        rep = self.run_with()
        page = build_html(rep, rule_comment(rep), False)
        self.assertIn("건당 비용으로 비교", page)
        self.assertIn("상담 신청", page)


class RunTest(unittest.TestCase):
    def test_demo_writes_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(run.main(["demo", "--out", tmp]), 0)
            self.assertTrue((Path(tmp) / "report.html").exists())
            rep = json.loads((Path(tmp) / "report.json").read_text(encoding="utf-8"))
            self.assertTrue(rep["comment"])

    def test_check_without_token(self):
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("META_ACCESS_TOKEN", None)
            self.assertEqual(run.main(["check"]), 1)

    def test_report_empty_sandbox_account(self):
        fake = mock.MagicMock()
        fake.account.return_value = {"id": "act_1", "name": "Sandbox"}
        fake.daily_ad_rows.return_value = []
        fake.window_ad_rows.return_value = []
        with mock.patch.object(run.MetaAds, "from_env", return_value=fake):
            self.assertEqual(run.main(["report", "--account", "1"]), 0)


class PageTest(unittest.TestCase):
    def test_page_calls(self):
        seen = []
        api = MetaAds("t", opener=opener_of(
            {"data": [{"id": "p1", "name": "가게"}]},
            {"data": [{"id": "p1", "name": "가게"}]},
            {"id": "p1", "name": "가게", "followers_count": 1234}, seen=seen))
        self.assertEqual(api.managed_pages()[0]["id"], "p1")
        self.assertEqual(api.promoted_pages("123")[0]["id"], "p1")
        self.assertEqual(api.page_info("p1")["followers_count"], 1234)
        self.assertIn("/me/accounts?", seen[0])
        self.assertIn("/act_123/promote_pages?", seen[1])
        self.assertIn("/p1?", seen[2])
        self.assertIn("followers_count", urllib.parse.unquote(seen[2]))

    def test_account_pages_and_report_line(self):
        fake = mock.MagicMock()
        fake.promoted_pages.return_value = [{"id": "p1", "name": "가게"}]
        fake.managed_pages.return_value = [{"id": "p1"}]
        fake.page_info.return_value = {"id": "p1", "name": "가게", "followers_count": 1234}
        pages = run.account_pages(fake, "1")
        self.assertEqual(pages, [{"id": "p1", "name": "가게", "followers": 1234, "managed": True}])
        daily, recent, prior, acct = demo.generate(until=dt.date(2026, 11, 30))
        rep = analyze(daily, recent, prior, Settings.from_dict({}), account=acct)
        rep["pages"] = pages
        page = build_html(rep, ["요약"], False)
        self.assertIn("광고하는 페이지: 가게 (팔로워 1,234명)", page)
        self.assertEqual(payload(rep)["광고하는페이지"], [{"이름": "가게", "팔로워": 1234}])

    def test_page_failure_does_not_break_report(self):
        fake = mock.MagicMock()
        fake.promoted_pages.side_effect = MetaAdsError("no", 200)
        self.assertEqual(run.account_pages(fake, "1"), [])

    def test_check_reads_pages(self):
        fake = mock.MagicMock()
        fake.ad_accounts.return_value = []
        fake.managed_pages.return_value = [{"id": "p1", "name": "가게"}]
        fake.page_info.return_value = {"id": "p1", "name": "가게", "fan_count": 5}
        with mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": "t"}), \
                mock.patch.object(run.MetaAds, "from_env", return_value=fake):
            self.assertEqual(run.main(["check"]), 0)
        fake.managed_pages.assert_called_once()
        fake.page_info.assert_called_once_with("p1")

    def test_check_falls_back_to_visible_account(self):
        fake = mock.MagicMock()
        fake.ad_accounts.return_value = [{"id": "act_9", "account_status": 2}, {"id": "act_7", "account_status": 1}]
        fake.account.return_value = {"id": "act_7", "account_status": 1, "currency": "KRW"}
        fake.window_ad_rows.return_value = []
        fake.managed_pages.return_value = []
        fake.promoted_pages.side_effect = lambda a: [{"id": "p1"}] if a == "act_9" else []
        fake.page_info.return_value = {"id": "p1", "fan_count": 5}
        with mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": "t", "META_AD_ACCOUNT_ID": "111"}), \
                mock.patch.object(run.MetaAds, "from_env", return_value=fake):
            self.assertEqual(run.main(["check"]), 0)
        fake.account.assert_called_once_with("act_7")
        fake.page_info.assert_called_once_with("p1")

    def test_warmup_reads_only(self):
        fake = mock.MagicMock()
        fake.ad_accounts.return_value = [{"id": "act_7"}]
        with mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": "t"}), \
                mock.patch.object(run.MetaAds, "from_env", return_value=fake), \
                mock.patch.object(run.time, "sleep"):
            self.assertEqual(run.main(["warmup", "--calls", "9", "--interval", "0"]), 0)
        self.assertEqual(fake.me.call_count + fake.account.call_count + fake.get.call_count, 9)
        fake.post.assert_not_called()


class HealthTest(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 13, tzinfo=dt.timezone.utc)
    OK = {"account_status": 1, "spend_cap": "0", "amount_spent": "500", "currency": "KRW"}

    def ad(self, i, state, updated="2026-12-01T00:00:00+0000", **kw):
        return {"id": i, "name": f"광고{i}", "status": "ACTIVE", "effective_status": state, "updated_time": updated, **kw}

    def titles(self, info=None, ads=(), **kw):
        return [x["title"] for x in blocked.find({**self.OK, **(info or {})}, list(ads), now=self.NOW, **kw)]

    def test_account(self):
        self.assertEqual(self.titles(), [])
        self.assertIn("결제 문제", self.titles({"account_status": 3})[0])
        cap = {"spend_cap": "1000000", "amount_spent": "700000"}
        self.assertIn("약 3일치", self.titles(cap, per_day=100000)[0])
        self.assertIn("하루치도 안", self.titles({**cap, "amount_spent": "950000"}, per_day=100000)[0])
        self.assertEqual(self.titles(cap, per_day=10000), [])
        self.assertIn("다 썼습니다", self.titles({**cap, "amount_spent": "1000000"})[0])

    def test_ads(self):
        why = {"ad_review_feedback": {"global": {"Personal Attributes": "설명"}}}
        got = blocked.find(self.OK, [self.ad("1", "DISAPPROVED", **why), self.ad("2", "DISAPPROVED", "2025-01-01T00:00:00+0000"),
                                    {**self.ad("3", "DISAPPROVED"), "status": "PAUSED"}], now=self.NOW)
        self.assertEqual(got[0]["title"], "메타가 거절한 광고 1개")          # 옛날 것 · 사람이 끈 것은 뺌
        self.assertIn("Personal Attributes", got[0]["why"])
        self.assertIn("2개", self.titles(ads=[self.ad("1", "DISAPPROVED"), self.ad("2", "DISAPPROVED", "2025-01-01T00:00:00+0000")], spent_ids=["2"])[0])
        self.assertEqual(self.titles(ads=[self.ad("4", "PENDING_REVIEW", "2026-12-12T12:00:00+0000")]), [])
        self.assertIn("검토 중", self.titles(ads=[self.ad("4", "PENDING_REVIEW", "2026-12-10T00:00:00+0000")])[0])
        self.assertIn("한도 초과", blocked.find(self.OK, [self.ad("5", "WITH_ISSUES", issues_info=[{"error_summary": "한도 초과"}])], now=self.NOW)[0]["why"])

    def test_attach(self):
        rep = {"diagnosis": {"todo": [{"type": "goal", "title": "기존"}]}, "alerts": [{"type": "stopped", "detail": "멈춤."}, {"type": "spike", "detail": "급증."}]}
        found = blocked.find({**self.OK, "account_status": 3}, [self.ad("1", "DISAPPROVED")], now=self.NOW)
        blocked.attach(rep, found)
        self.assertEqual([x["type"] for x in rep["diagnosis"]["todo"]], ["health", "health", "goal"])
        self.assertIn("결제 문제", rep["alerts"][0]["detail"])
        self.assertEqual(rep["alerts"][1]["detail"], "급증.")
        self.assertEqual([x["title"] for x in mr.next_todos(None, [{"why": "", "how": "", **x} for x in rep["diagnosis"]["todo"]])], ["기존"])     # 월간 보고서에는 그날 고칠 일을 넣지 않음

    def test_never_blocks_report(self):
        api = mock.MagicMock()
        api.blocked_ads.side_effect = MetaAdsError("x", 100)
        rep = {"diagnosis": {"todo": []}, "alerts": []}
        run.add_health(api, "1", rep, {**self.OK, "account_status": 3}, [])
        self.assertEqual(len(rep["diagnosis"]["todo"]), 1)
        api.window_ad_rows.return_value, api.pixels.return_value = [], []
        self.assertEqual(len(rs.fetch(api, "1", self.OK)["checks"]), 2)
        api.blocked_ads.side_effect, api.blocked_ads.return_value = None, [self.ad("1", "DISAPPROVED", dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S+0000"))]
        self.assertIn("거절", rs.fetch(api, "1", self.OK)["checks"][-1]["title"])


class ApplyTest(unittest.TestCase):
    NOW = dt.datetime(2026, 12, 13, tzinfo=dt.timezone.utc)
    OLD = "2026-11-01T00:00:00+0000"

    def live(self, i, budget=10000, status="ACTIVE", updated=None):
        return {"id": i, "status": status, "effective_status": status, "daily_budget": str(budget) if budget else None,
                "updated_time": updated or self.OLD}

    def rep(self, *sets, ads=()):
        return {"adsets": [{"id": i, "name": i, "verdict": v, "realRoas": r} for i, v, r in sets],
                "ads": [{"id": i, "name": i, "verdict": v, "adgroupId": g} for i, v, g in ads]}

    def test_rules(self):
        rep = self.rep(("up", "증액", 5), ("down", "감액", 2), ("stop", "중단 검토", 1), ("keep", "유지", 3),
                       ads=[("a1", "중단 검토", "keep"), ("a2", "중단 검토", "stop")])
        live = {i: self.live(i) for i in ("up", "down", "stop", "keep", "a1", "a2")}
        plan = {x["id"]: x for x in applier.build_plan(rep, live, now=self.NOW)}
        self.assertEqual(plan["up"]["after"]["daily_budget"], 12000)
        self.assertEqual(plan["down"]["after"]["daily_budget"], 8000)
        self.assertEqual(plan["stop"]["after"], {"status": "PAUSED"})
        self.assertEqual(plan["a1"]["after"], {"status": "PAUSED"})
        self.assertNotIn("keep", plan)
        self.assertNotIn("a2", plan)          # 세트를 끄면 그 안의 소재는 따로 안 건드림

    def test_safety_skips(self):
        rep = self.rep(("paused", "감액", 1), ("fresh", "감액", 1), ("cbo", "감액", 1), ("tiny", "감액", 1),
                       ("gone", "감액", 1))
        live = {"paused": self.live("paused", status="PAUSED"),
                "fresh": self.live("fresh", updated="2026-12-12T00:00:00+0000"),
                "cbo": self.live("cbo", budget=0), "tiny": self.live("tiny", budget=1500)}
        plan = {x["id"]: x for x in applier.build_plan(rep, live, now=self.NOW, min_budget=1336)}
        self.assertTrue(all(x["skip"] for x in plan.values()))
        self.assertIn("켜져 있지 않음", plan["paused"]["skip"])
        self.assertIn("3일", plan["fresh"]["skip"])
        self.assertIn("CBO", plan["cbo"]["skip"])
        self.assertIn("최소", plan["tiny"]["skip"])
        self.assertIn("찾을 수 없음", plan["gone"]["skip"])

    def _cbo(self, verdict="감액", sets=(("s1", "유지"), ("s2", "유지")), budget=50000, **live):
        rep = {"adsets": [{"id": i, "name": i, "verdict": v, "realRoas": 1, "campaignId": "c1"} for i, v in sets], "ads": [],
               "campaigns": [{"id": "c1", "name": "캠페인", "verdict": verdict, "realRoas": 2, "campaignId": "c1"}]}
        now = {"c1": self.live("c1", budget=budget), **{i: self.live(i, budget=0) for i, _ in sets}, **live}
        return {x["id"]: x for x in applier.build_plan(rep, now, now=self.NOW, min_budget=1500)}

    def test_campaign_budget(self):
        """예산이 캠페인에 걸려 있으면 캠페인 성과로 캠페인 예산을 조절하고, 캠페인은 끄지 않음."""
        down = self._cbo()["c1"]
        self.assertEqual((down["kind"], down["level"], down["after"]), ("budget", "campaign", {"daily_budget": 40000}))
        self.assertEqual(self._cbo("중단 검토")["c1"]["after"], {"daily_budget": 40000})
        up = self._cbo("증액")["c1"]                                                  # 줄인 돈이 없으면 전체의 10%까지만: 20% 대신 10%
        self.assertEqual((up["skip"], up["after"]), (None, {"daily_budget": 55000}))
        self.assertIn("+10%", up["why"])
        self.assertNotIn("c1", self._cbo("유지"))
        self.assertNotIn("c1", self._cbo(budget=0))                                   # 광고세트 예산이면 캠페인은 건드리지 않음
        self.assertIn("캠페인 단위", self._cbo(sets=(("s1", "감액"),))["s1"]["skip"])
        both = self._cbo(sets=(("s1", "중단 검토"), ("s2", "유지")))                   # 손해 세트를 끄는 날은 예산을 같이 바꾸지 않음
        self.assertEqual(both["s1"]["after"], {"status": "PAUSED"})
        self.assertIn("끄고", both["c1"]["skip"])
        self.assertIn("3일", self._cbo(s1=self.live("s1", budget=0, updated="2026-12-12T00:00:00+0000"))["c1"]["skip"])
        self.assertIn("학습", self._cbo(s1={**self.live("s1", budget=0), "learning_stage_info": {"status": "LEARNING"}})["c1"]["skip"])
        gone = {"id": "s", "status": "PAUSED", "effective_status": "PAUSED"}
        self.assertIn("모두 꺼져", self._cbo(s1=gone, s2=gone)["c1"]["skip"])            # 이미 멈춘 캠페인의 예산을 계속 줄이지 않음
        self.assertIsNone(self._cbo(s1=gone)["c1"]["skip"])
        self.assertIn("최소", self._cbo(budget=3600)["c1"]["skip"])                    # 2,900원은 켜진 세트 2개의 최소(3,000원)보다 적음

    def test_moves_skip_campaign_budget(self):
        rep = {"adsets": [{"name": "a", "campaignId": "c1"}, {"name": "b", "campaignId": "c2"}, {"name": "c", "campaignId": "c2"}],
               "budgetMoves": [{"from": "b", "to": "a", "perDay": 5000}, {"from": "b", "to": "c", "perDay": 3000}],
               "insights": [{"type": "budget", "detail": "x"}, {"type": "view", "detail": "y"}]}
        applier.fit_moves(rep, {"c1": {"daily_budget": "1000"}, "c2": {}})
        self.assertEqual([m["to"] for m in rep["budgetMoves"]], ["c"])
        self.assertEqual(rep["insights"][0]["detail"], "b → c 하루 3,000원")
        applier.fit_moves(rep, {"c2": {"daily_budget": "1000"}})
        self.assertEqual([i["type"] for i in rep["insights"]], ["view"])

    def test_campaign_rows(self):
        """캠페인 합계는 광고세트 합계와 같고, 보류 · 멈춤 건수를 부풀리지 않음."""
        d, r, p, _ = demo.generate(until=dt.date(2026, 12, 12))
        rep = analyze(d, r, p, Settings(margin=50))
        self.assertAlmostEqual(sum(c["cost"] for c in rep["campaigns"]), sum(a["cost"] for a in rep["adsets"]), delta=10)
        self.assertEqual({c["id"] for c in rep["campaigns"]}, {a["campaignId"] for a in rep["adsets"]})
        self.assertTrue(all(c["level"] == "campaign" and not c["adgroup"] for c in rep["campaigns"]))

    def test_increase_capped_and_max_changes(self):
        sets = [(f"u{i}", "증액", 9 - i) for i in range(6)]
        live = {i: self.live(i, budget=100000) for i, _, _ in sets}
        plan = applier.build_plan(self.rep(*sets), live, now=self.NOW)
        ok = [x for x in plan if not x["skip"]]
        # 전체 60만의 10% = 6만 → +2만짜리 3건만, 수익률 높은 순
        self.assertEqual([x["id"] for x in ok], ["u0", "u1", "u2"])
        plan = applier.build_plan(self.rep(*[(f"d{i}", "감액", 1) for i in range(12)]),
                                  {f"d{i}": self.live(f"d{i}") for i in range(12)}, now=self.NOW, max_changes=10)
        self.assertEqual(sum(1 for x in plan if not x["skip"]), 10)

    def test_execute_and_undo(self):
        live = {"up": self.live("up"), "stop": self.live("stop")}
        plan = applier.build_plan(self.rep(("up", "증액", 5), ("stop", "중단 검토", 1)), live, now=self.NOW)
        api = mock.MagicMock()
        api.set_daily_budget.side_effect = [None, MetaAdsError("x", 100)]
        log = applier.execute(api, plan)
        self.assertEqual(len(log), 2)
        api.set_status.assert_called_once_with("stop", "PAUSED")
        api.set_daily_budget.assert_called_once_with("up", 12000)
        out = applier.undo(api, log)
        api.set_status.assert_called_with("stop", "ACTIVE")
        self.assertEqual(out[0], "되돌림: stop")
        self.assertIn("되돌리기 실패: up", out[-1])     # 한 건 실패해도 나머지는 되돌림
        api.set_daily_budget.assert_called_with("up", 10000)

    def test_write_calls_are_post_with_header_token(self):
        seen = []

        def op(req, timeout=0):
            seen.append((req.get_method(), req.full_url, req.data))
            assert req.get_header("Authorization") == "Bearer tok"
            return _Resp(b'{"success": true}')
        api = MetaAds("tok", opener=op)
        api.set_daily_budget("123", 12000)
        api.set_status("123", "PAUSED")
        self.assertEqual(seen[0][0], "POST")
        self.assertIn(b"daily_budget=12000", seen[0][2])
        self.assertNotIn("tok", seen[0][1] + seen[0][2].decode())
        with self.assertRaises(MetaAdsError):
            api.set_status("123", "DELETED")

    def test_apply_needs_yes_and_respects_off(self):
        fake = mock.MagicMock()
        with mock.patch.object(run.MetaAds, "from_env", return_value=fake):
            self.assertEqual(run.main(["apply", "--account", "1"]), 1)
            self.assertEqual(run.main(["apply", "--account", "1", "--yes", "--apply-mode", "off"]), 1)
        fake.set_status.assert_not_called()
        fake.set_daily_budget.assert_not_called()

    def test_plan_page(self):
        daily, recent, prior, acct = demo.generate()
        rep = analyze(daily, recent, prior, Settings(), account=acct)
        live = {a["id"]: self.live(a["id"]) for a in rep["adsets"] + rep["ads"]}
        rep["plan"], rep["applyMode"] = applier.build_plan(rep, live, now=self.NOW), "approve"
        page = build_html(rep, ["요약"], False)
        self.assertIn("적용할 변경", page)
        self.assertIn("확인 버튼", page)


class MarginUnknown(unittest.TestCase):
    """마진율을 확인하지 않은 계정: 마진과 상관없이 맞는 제안만, 이익은 말하지 않음."""
    def _rep(self, **kw):
        daily, recent, prior, acct = demo.generate(until=dt.date(2026, 12, 23))
        return analyze(daily, recent, prior, Settings(vat=True, **kw), account=acct)

    def test_only_margin_proof(self):
        down = ("감액", "중단 검토")
        verd = lambda rep: {x["id"]: x["verdict"] for x in rep["ads"] + rep["adsets"]}
        known, unknown = self._rep(margin=30), self._rep(margin=30, margin_confirmed=False)
        self.assertEqual(known["marginHeld"], 0)
        self.assertGreater(unknown["marginHeld"], 0)
        low, high = verd(self._rep(margin=15)), verd(self._rep(margin=60))
        leads = {x["id"] for x in unknown["ads"] + unknown["adsets"] if x.get("isLead")}
        for k, v in verd(unknown).items():
            if k in leads:
                continue
            if v == "증액":
                self.assertEqual(low[k], "증액", k)
            if v in down:
                self.assertIn(high[k], down, k)
        for text in (" ".join(rule_comment(unknown)), build_html(unknown, [], False)):
            self.assertNotIn("실제로 남은 돈", text)
            self.assertNotIn("손해입니다", text)
        self.assertIn("마진 확인 전", build_html(unknown, [], False))
        self.assertNotIn("profit", payload(unknown)["합계"])
        self.assertTrue(all("profit" not in x for x in payload(unknown)["소재"]))
        self.assertIn("profit", payload(known)["합계"])

    def test_effect_verdict_waits_for_margin(self):
        import effects
        b, a = {"cost": 100000, "sales": 300000, "clk": 300}, {"cost": 150000, "sales": 480000, "clk": 420}
        self.assertEqual(effects.judge("budget", b, a, Settings(margin=60), True)[1], "좋아짐")
        self.assertEqual(effects.judge("budget", b, a, Settings(margin=30, margin_confirmed=False), True)[1], "판단 보류")

    def test_sync_sends_found_even_without_accounts(self):
        got = []

        class Dash:
            def accounts(self):
                return []

            def credentials(self):
                return {"META_ACCESS_TOKEN": "tok"}

            def put_found(self, rows):
                got.append(rows)
        rows = [{"id": "act_1234567", "name": "가게", "account_status": 1, "currency": "KRW"}]
        with mock.patch.object(run.Dashboard, "from_env", return_value=Dash()), \
             mock.patch.object(MetaAds, "ad_accounts", return_value=rows), \
             mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": ""}), contextlib_redirect():
            self.assertEqual(run.cmd_sync(_parse(["sync"])), 0)
        self.assertEqual(got, [[{"id": "1234567", "name": "가게", "status": 1, "currency": "KRW"}]])

    def test_sync_marks_idle_account(self):
        idle, reports = [], []

        class Dash:
            def accounts(self):
                return [{"accountId": "1234567"}, {"accountId": "2345678"}]

            def credentials(self):
                return {"META_ACCESS_TOKEN": "tok"}

            def put_found(self, rows):
                pass

            def put_idle(self, acct, start=None):
                idle.append(acct)
                if acct == "1234567":
                    raise RuntimeError("옛 홈페이지")

            def put_report(self, acct, rep):
                reports.append(acct)
        with mock.patch.object(run.Dashboard, "from_env", return_value=Dash()), \
             mock.patch.object(MetaAds, "ad_accounts", return_value=[]), \
             mock.patch.object(run, "fetch_report", return_value=(None, {})), \
             mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": ""}), contextlib_redirect():
            self.assertEqual(run.cmd_sync(_parse(["sync"])), 0, "표시를 못 남겨도 실패가 아님")
        self.assertEqual((idle, reports), (["1234567", "2345678"], []))

    def test_idle_account_still_gets_last_month(self):
        """이달 초에 멈춰 리포트는 없어도, 지난달에 쓴 돈의 결산은 만들고 8일에 다시 맞춤 (01-01)."""
        put, asked = [], []

        class Dash:
            def accounts(self):
                return [{"accountId": "1234567", "month": "", "startAt": dt.datetime.now(dt.timezone.utc).isoformat()}]

            def credentials(self): return {"META_ACCESS_TOKEN": "tok"}
            def put_found(self, rows): pass
            def put_idle(self, acct, start=None): pass

            def put_monthly(self, acct, ym, m):
                put.append((acct, ym))
                return {"ok": True}
        out = io.StringIO()
        with mock.patch.object(run.Dashboard, "from_env", return_value=Dash()), mock.patch.object(MetaAds, "ad_accounts", return_value=[]), \
             mock.patch.object(run, "fetch_report", return_value=(None, {"currency": "KRW"})), \
             mock.patch.object(run.month_report, "fetch", side_effect=lambda api, acct, ym, s, basis, account, todo: asked.append((account, todo)) or {"month": ym, "totals": {}, "next": []}), \
             mock.patch.object(run.month_report, "finish", side_effect=lambda m: m), \
             mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": "", "GITHUB_STEP_SUMMARY": ""}), contextlib.redirect_stdout(out):
            self.assertEqual(run.cmd_sync(_parse(["sync"])), 0)
        self.assertEqual(put, [("1234567", mr.last_month(dt.date.today()))])
        self.assertEqual(asked, [({"currency": "KRW"}, [])])
        self.assertIn("쉬는 계정 1곳 · 월간 보고서 1곳", out.getvalue())

    def test_public_log_has_alert_kind_only(self):
        al = {"type": "spike", "title": "어제 광고비가 평소의 3.4배"}
        with mock.patch.object(run, "CI", True):
            self.assertEqual(run.alert_line(al), "🚨 이상 신호: 광고비 급증")
            self.assertEqual(run.alert_line({"type": "new", "title": "9원"}), "🚨 이상 신호: 확인 필요")
        with mock.patch.object(run, "CI", False):
            self.assertIn("3.4배", run.alert_line(al))

    def test_ad_accounts_active(self):
        rows = [{"id": "act_1", "insights": {"data": [{"spend": "12.5"}]}}, {"id": "act_2"}, {"id": "act_3", "insights": {"data": [{"spend": "0"}]}}]
        api = MetaAds("t")
        with mock.patch.object(api, "pages", return_value=iter(rows)):
            self.assertEqual([(r["id"], r["active"], "insights" in r) for r in api.ad_accounts()], [("act_1", True, False), ("act_2", False, False), ("act_3", False, False)])
        with mock.patch.object(api, "pages", side_effect=[MetaAdsError("x", 100), iter([{"id": "act_1"}])]):
            self.assertEqual(api.ad_accounts(), [{"id": "act_1"}], "성과를 못 읽으면 목록만")
        with mock.patch.object(api, "pages", side_effect=MetaAdsError("x", 190)), self.assertRaises(MetaAdsError):
            api.ad_accounts()


class JourneyTest(unittest.TestCase):
    """누른 뒤 어디서 빠지는지 · 새 소재 판정."""

    @staticmethod
    def days(n=28, ad="1", start=0, **kw):
        d0 = dt.date(2026, 11, 1)
        return [_row(ad=ad, **{k: (v(i) if callable(v) else v) for k, v in kw.items()}) | {"date": (d0 + dt.timedelta(days=i)).isoformat()} for i in range(start, n)]

    def test_funnel(self):
        ok = dict(clk=100, landing=80, cart=20, checkout=10, conv=5)
        f = jn.funnel(self.days(**ok))
        self.assertEqual(([s["n"] for s in f["steps"]], f["todo"]), ([2800, 2240, 560, 280, 140], None))
        bad = jn.funnel(self.days(**{**ok, "cart": lambda i: 8 if i >= 21 else 20, "checkout": 8}))
        self.assertIn("장바구니에 담지 않는", bad["todo"]["title"])
        self.assertIn("25.0%에서 최근 7일 10.0%", bad["todo"]["why"])
        slow = jn.funnel(self.days(**{**ok, "landing": 40}))
        self.assertIn("40%만", slow["todo"]["title"])
        self.assertEqual(jn.funnel(self.days(clk=100, conv=5)), {}, "도착 기록이 없으면 말하지 않음")
        self.assertEqual([s["key"] for s in jn.funnel(self.days(clk=100, landing=80, conv=5))["steps"]], ["link_clk", "landing", "conv_click"])
        mixed = self.days(**ok) + self.days(ad="2", start=21, clk=500, landing=400, cart=2, checkout=0, conv=0)
        self.assertIsNone(jn.funnel(mixed)["todo"], "새 광고가 섞인 것을 홈페이지 탓으로 돌리지 않음")

    def test_trials(self):
        old = self.days(spend=100000, conv=5)
        t = lambda **kw: jn.trials(old + self.days(ad="2", start=14, **kw), "2026-11-01", set())      # noqa: E731
        self.assertEqual(t(spend=50000, conv=6)[0]["state"], "win")
        self.assertEqual(t(spend=50000, conv=0)[0]["state"], "lose")
        w = t(spend=5000, conv=0)[0]
        self.assertEqual((w["state"], w["cpr"], w["days"]), ("wait", None, 14))
        self.assertIn("143,000원 더", w["note"])      # 2만원 × 10건 - 7만원, 부가세 포함
        self.assertIn("뚜렷한 차이가 없습니다", t(spend=50000, conv=2.5)[0]["note"])
        self.assertEqual(jn.trials(old, "2026-11-01", set()), [], "처음부터 있던 소재는 시험이 아님")
        self.assertEqual(jn.trials(self.days(ad="2", start=14), "2026-11-01", set()), [], "견줄 소재가 없으면 말하지 않음")
        tests = [{"id": "2", "state": "wait"}, {"id": "3", "state": "lose"}, {"id": "4", "state": "win"}]
        self.assertEqual([x["id"] for x in jn.agree(tests, [{"id": "2", "verdict": "중단 검토"}, {"id": "3", "verdict": "증액"}, {"id": "4", "verdict": "유지"}])], ["4"])

    def test_steps_are_read_and_used(self):
        r = normalize({"actions": [{"action_type": "landing_page_view", "value": "9", "7d_click": "8", "1d_view": "1"}, {"action_type": "omni_add_to_cart", "value": "3"}]})
        self.assertEqual((r["landing"], r["cart"], r["checkout"]), (8, 3, 0))
        d, rec, pri, acct = demo.generate(until=dt.date(2026, 12, 28))
        rep = analyze(d, rec, pri, Settings(margin=40), account=acct)
        x = dg.diagnose(rep, rec, pri, daily=d)
        self.assertEqual((len(x["funnel"]), x["trials"][0]["state"]), (5, "win"))
        rep["diagnosis"] = x
        self.assertEqual(payload(rep)["전문가진단"]["새소재시험"][0]["판정"], "이김")
        self.assertEqual(dg.diagnose({**rep, "tracking": {"suspect": True}}, rec, pri, daily=d)["trials"], [], "추적 고장이면 판정하지 않음")


class BetterResultsTest(unittest.TestCase):
    """새 소재 문구 · 다시 시작 계획 · 목표 점검."""

    def test_goal(self):
        rep = {"totals": {"sales": 100}, "adsets": [{"id": "1", "name": "가", "cost": 300, "verdict": "감액"}, {"id": "2", "name": "나", "cost": 700, "verdict": "유지"}]}
        st = lambda i, g: {"id": i, "effective_status": "ACTIVE", "optimization_goal": g}      # noqa: E731
        got = dg.goal_todo(rep, [st("1", "LINK_CLICKS"), st("2", "OFFSITE_CONVERSIONS")], "sale")
        self.assertIn("30%", got["why"])
        self.assertIn("구매가 아니라", got["title"])
        self.assertIsNone(dg.goal_todo(rep, [st("2", "LINK_CLICKS")], "sale"), "잘되는 세트는 건드리지 않음")
        self.assertIsNone(dg.goal_todo({**rep, "totals": {"sales": 0}}, [st("1", "LINK_CLICKS")], "sale"), "구매가 안 잡히면 말하지 않음")
        self.assertIn("신청으로는", dg.goal_todo({**rep, "leads": {"count": 3}}, [st("1", "LINK_CLICKS")], "lead")["why"])

    def test_ideas_only_use_facts(self):
        good = [{"title": "구김 적은 셔츠", "body": "39,000원 셔츠. 사이즈표를 확인하세요."}]
        idea = lambda h, b: {"angle": "장면", "headline": h, "body": b, "scene": "셔츠를 턴다"}      # noqa: E731
        ask = lambda *a: {"ideas": [idea("출근 셔츠", "39,000원 셔츠입니다."), idea("50% 할인 셔츠", "지금 사세요."), idea("셔츠", "무료 배송입니다."), idea("가" * 41, "셔츠")]}      # noqa: E731
        with contextlib_redirect():
            self.assertEqual([x["headline"] for x in ci.write(good, [], ask)], ["출근 셔츠"])
        self.assertEqual(ci.write([], [], ask), [])

    def test_ideas_flow(self):
        rep = {"ads": [{"id": "1", "name": "가", "cost": 9, "verdict": "증액", "conv": 9}, {"id": "2", "name": "나", "cost": 9, "verdict": "유지", "conv": 20},
                       {"id": "3", "name": "다", "cost": 9, "verdict": "중단 검토"}], "fatigue": [{"name": "나"}]}
        good, bad, why = ci.pick(rep)
        self.assertEqual(([a["id"] for a in good], [a["id"] for a in bad]), (["2", "1"], ["3"]))
        self.assertIn("지쳐", why)
        api = mock.Mock()
        api.pages.return_value = iter([{"id": "2", "creative": {"object_story_spec": {"link_data": {"name": "셔츠", "message": "편한 셔츠"}}}},
                                       {"id": "1", "creative": {"asset_feed_spec": {"titles": [{"text": "바지"}], "bodies": [{"text": "편한 바지"}]}}}])
        ask = lambda *a: {"ideas": [{"angle": "a", "headline": "편한 셔츠", "body": "셔츠입니다.", "scene": "s"}]}      # noqa: E731
        got = ci.make(api, "1", good, bad, why, ask=ask)
        self.assertEqual((got["from"], len(got["ideas"])), (["나", "가"], 1))
        now = dt.datetime.now(dt.timezone.utc)
        self.assertEqual(ci.make(api, "1", good, bad, why, at=now.isoformat()), {"keep": True}, "일주일 안이면 다시 쓰지 않음")
        self.assertFalse(ci.fresh((now - dt.timedelta(days=8)).isoformat()))
        rep2 = {}
        with mock.patch.object(run.copy_ideas, "pick", side_effect=ValueError), contextlib_redirect():
            run.add_ideas(api, "1", rep2)
        self.assertEqual(rep2["ideas"], {"keep": True}, "실패해도 지난 제안은 남김")

    def test_restart_plan(self):
        now = dt.datetime(2026, 12, 20, tzinfo=dt.timezone.utc)
        rows = [_row(ad="1", conv=10), _row(ad="2", conv=40), _row(ad="3", conv=2)]
        px = [{"last_fired_time": "2026-12-19T10:00:00+0900"}]
        p = rs.plan({"account_status": 1, "currency": "KRW"}, rows, px, now=now)
        self.assertEqual([x["id"] for x in p["best"]], ["2", "1"], "적게 팔린 소재는 빼고 싼 순서")
        self.assertTrue(all(c["ok"] for c in p["checks"]))
        self.assertAlmostEqual(p["budget"]["perDay"], p["budget"]["cpr"] * 50 / 7, delta=600)
        bad = rs.plan({"account_status": 3}, [], [], now=now)
        self.assertEqual(([c["ok"] for c in bad["checks"]], bad["best"], bad["budget"]), ([False, False], [], None))
        self.assertIn("요즘", rs.checks({"account_status": 1}, [{"last_fired_time": "2026-10-01T10:00:00+0900"}], "sale", now)[1]["title"])
        self.assertEqual(len(rs.checks({"account_status": 1}, None, "sale", now)), 1, "못 읽은 것은 없다고 하지 않음")
        api = mock.Mock()
        api.window_ad_rows.return_value, api.pixels.side_effect, api.pages.return_value = rows, MetaAdsError("x", 200), iter([])
        with contextlib_redirect():
            got = run.restart_plan(api, "1", {"account_status": 1}, {}, _parse(["sync"]))
            self.assertEqual((len(got["best"]), got["ideas"]), (2, None))
            self.assertIsNone(run.restart_plan(api, "1", {}, {"startAt": got["at"]}, _parse(["sync"])))
            api.window_ad_rows.side_effect = MetaAdsError("x", 17)
            self.assertIsNone(run.restart_plan(api, "1", {}, {}, _parse(["sync"])))


class RaiseProofTest(unittest.TestCase):
    """구매 몇 건이 우연히 몰린 것만으로 예산을 늘리지 않음. 같은 효율이라도 건수가 쌓이면 늘림."""

    def verdicts(self, n, **kw):
        # 구매 1건에 광고비 1만 원 · 매출 5만 원 · 마진 40% → 손익분기의 2배
        rep = analyze([_row(spend=n * 10000, clk=n * 20, conv=n)], [], [], Settings(margin=40, **kw))
        return rep["adsets"][0]["verdict"], rep["campaigns"][0]["verdict"], rep["ads"][0]["verdict"]

    def test_few_sales_wait(self):
        self.assertEqual(self.verdicts(5), ("유지", "유지", "증액"))      # 소재의 '증액'은 비슷한 소재를 더 만들라는 뜻이라 그대로
        self.assertEqual(self.verdicts(20), ("증액", "증액", "증액"))

    def test_growth_goal_keeps(self):
        self.assertEqual(self.verdicts(5, goal="growth")[0], "증액")


class StopProofTest(unittest.TestCase):
    """본전인 광고도 운이 나쁘면 이만큼 덜 팔릴 수 있으면 끄지 않고 예산만 줄임. 구매 1건 5만 원 · 마진 40% → 본전은 2만 원."""

    def new_set(self, spend, conv, **kw):
        rows = [_row(ad="1", adset="s1", spend=300000, conv=30), _row(ad="2", adset="s2", spend=spend, clk=100, conv=conv)]
        rep = analyze(rows, [], [], Settings(margin=40, **kw))
        x = next(a for a in rep["adsets"] if a["id"] == "s2")
        return x["verdict"], next(a for a in rep["ads"] if a["id"] == "2")["verdict"], x["note"]

    def test_no_sales_yet(self):
        v = self.new_set(30000, 0)          # 본전의 1.5배를 쓰고 0건: 흔한 일
        self.assertEqual(v[:2], ("감액", "감액"))
        self.assertIn("우연", v[2])
        self.assertEqual(self.new_set(50000, 0)[:2], ("중단 검토", "중단 검토"))      # 2.5배를 쓰고도 0건

    def test_few_sales(self):
        self.assertEqual(self.new_set(60000, 1)[0], "감액")        # 본전이면 3건, 1건은 다섯 번에 한 번꼴
        self.assertEqual(self.new_set(400000, 10)[0], "중단 검토")  # 본전이면 20건인데 10건

    def test_organic_counts(self):
        # 광고 없이도 팔릴 몫을 빼면 1건의 값이 낮아져 본전에 구매가 더 필요함 → 같은 광고비 · 0건이면 더 일찍 끔
        self.assertEqual(self.new_set(40000, 0)[0], "감액")
        self.assertEqual(self.new_set(40000, 0, organic=30)[0], "중단 검토")


class MixedSetTest(unittest.TestCase):
    """좋은 소재와 나쁜 소재가 한 세트에 섞인 경우 (구매 1건 5만 원 · 마진 40% → 본전 2만 원)."""

    def rep(self, bad_until=28, good_conv=3, bad_conv=0, bad_spend=60000, **kw):
        rows = []
        for d in range(1, 29):
            day = f"2026-11-{d:02d}"
            rows.append(_row(ad="1", date=day, spend=30000, clk=60, conv=good_conv))
            if d <= bad_until:
                rows.append(_row(ad="2", date=day, spend=bad_spend, clk=120, conv=bad_conv))
        return analyze(rows, [], [], Settings(margin=40, **kw), until="2026-11-28")

    def test_bad_ad_does_not_stop_the_set(self):
        r = self.rep()
        self.assertEqual({a["id"]: a["verdict"] for a in r["ads"]}, {"1": "증액", "2": "중단 검토"})
        self.assertEqual((r["adsets"][0]["verdict"], r["campaigns"][0]["verdict"]), ("유지", "유지"))      # 통째로 끄지도, 끄면서 늘리지도 않음
        self.assertEqual(r["adsets"][0]["cost"], 28 * 90000)        # 화면 숫자는 전체 그대로
        live = {i: {"id": i, "name": i, "status": "ACTIVE", "effective_status": "ACTIVE", "daily_budget": "90000" if i == "s1" else None} for i in ("s1", "1", "2", "c1")}
        plan = applier.build_plan(r, live)
        self.assertEqual([(x["level"], x["kind"], x["id"]) for x in plan if not x["skip"]], [("ad", "pause", "2")])

    def test_ad_already_off(self):
        r = self.rep(bad_until=20)
        self.assertEqual(r["adsets"][0]["verdict"], "증액")
        self.assertIn("꺼진 소재는 빼고", r["adsets"][0]["note"])
        self.assertAlmostEqual(r["adsets"][0]["runRoas"], 5.0)
        self.assertEqual(self.rep(bad_until=26)["adsets"][0]["verdict"], "유지")      # 어제까지 나간 소재는 아직 켜진 것으로 봄

    def test_all_bad_stops_the_set(self):
        r = self.rep(good_conv=0, bad_conv=1)
        self.assertEqual(r["adsets"][0]["verdict"], "중단 검토")

    def test_margin_unknown_keeps_old_way(self):
        r = self.rep(margin_confirmed=False)
        self.assertNotIn("증액", [a["verdict"] for a in r["adsets"]])


class RecentDropTest(unittest.TestCase):
    """28일 평균에 가려진 최근 손해 (구매 1건 5만 원 · 마진 40% → 본전 2만 원, 하루 6만 원이면 본전 3건)."""

    def rep(self, now, other_now=6, days=10, **kw):
        rows = []
        for d in range(1, 29):
            day, late = f"2026-11-{d:02d}", d > 28 - days
            rows.append(_row(ad="1", adset="s1", date=day, spend=60000, clk=100, conv=now if late else 6))
            rows.append(_row(ad="2", adset="s2", date=day, spend=60000, clk=100, conv=other_now if late else 6))
        r = analyze(rows, [], [], Settings(margin=40, **kw), until="2026-11-28")
        return {a["id"]: a for k in ("adsets", "ads") for a in r[k]}

    def test_only_this_one_dropped(self):
        r = self.rep(1)
        self.assertEqual((r["s1"]["verdict"], r["1"]["verdict"], r["s2"]["verdict"]), ("중단 검토", "중단 검토", "증액"))
        self.assertGreater(r["s1"]["realRoas"], 2.5)      # 전체 평균은 아직 이익
        self.assertIn("최근 10일", r["s1"]["note"])

    def test_everything_dropped(self):
        r = self.rep(1, other_now=1)
        self.assertNotIn("최근 10일", " ".join(x["note"] for x in r.values()))       # 비수기일 수 있어 전체 기간으로만 판단
        self.assertNotIn("중단 검토", [x["verdict"] for x in r.values()])

    def test_others_dropped_by_a_third(self):
        # 평소 6건이던 다른 광고가 4건: 평소에 최근 10일을 섞으면 '그대로'로 보여 비수기에 광고를 끄게 됨
        self.assertNotIn("최근 10일", " ".join(x["note"] for x in self.rep(1, other_now=4).values()))
        self.assertEqual(self.rep(1, other_now=5)["s1"]["verdict"], "중단 검토")

    def test_mild_or_steady(self):
        self.assertEqual(self.rep(2)["s1"]["verdict"], "감액")
        self.assertEqual(self.rep(4)["s1"]["verdict"], "증액")        # 덜 팔려도 아직 이익
        self.assertEqual(self.rep(0, days=1)["s1"]["verdict"], "증액")      # 하루 안 팔린 것으로는 바꾸지 않음

    def test_margin_unknown(self):
        self.assertNotIn("중단 검토", [x["verdict"] for x in self.rep(1, margin_confirmed=False).values()])


class RestDayTest(unittest.TestCase):
    """늘 쉬는 요일 · 주말에 쉬는 가게의 공휴일은 멈춤이 아니고, 연휴 뒤 다시 켜진 날은 급증이 아님."""
    def types(self, clicks):
        import datetime as dt
        from analyze_meta import find_alerts
        day = lambda i: (dt.date(2026, 12, 14) + dt.timedelta(days=i)).isoformat()
        rows = [{"date": day(i), "spend": c * 1000, "link_clk": c} for i, c in enumerate(clicks) if c]        # 0원인 날은 행이 없음
        return [a["type"] for a in find_alerts(rows, day(len(clicks) - 1))]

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


class LeadOnlyAccount(unittest.TestCase):
    """상담 신청만 받는 계정 · 클릭만 사는 계정에 맞는 말을 하는지 (가상 숫자)."""
    T = {"cost": 300000, "sales": 0, "metaSales": 0, "leadCost": 300000, "realRoas": 0, "profit": 0, "viewSales": 0}

    def rep(self, **k):
        return {"mode": "profit", "period": {"days": 28}, "totals": self.T, "leads": {"count": 20, "cost": 300000, "cpl": 15000}, "budgetMoves": [], "fatigue": [], "ads": [],
                "settings": {"marginConfirmed": False}, "adsets": [{"id": "1", "name": "세트", "campaign": "상담", "cost": 300000, "verdict": "유지", "isLead": True, "leads": 20}], **k}

    def test_comment_has_no_zero_sales(self):
        from report import rule_comment
        text = "\n".join(rule_comment(self.rep()))
        self.assertIn("상담 신청 20건", text)
        self.assertNotIn("매출", text)
        self.assertIn("아직 없습니다", "\n".join(rule_comment(self.rep(mode="efficiency", leads={"count": 0, "cost": 300000, "cpl": 0}))))
        self.assertIn("매출 0원", "\n".join(rule_comment(self.rep(totals={**self.T, "leadCost": 0}, leads=None))), "판매 광고가 안 팔린 것은 그대로 말함")

    def test_month_summary(self):
        import month_report
        m = {"mode": "profit", "settings": {"marginConfirmed": False}, "period": {"days": 31}, "totals": {**self.T, "clk": 400, "conv": 0, "leads": 20, "cpl": 15000}}
        text = " ".join(month_report.summary(m))
        self.assertIn("상담 신청은 20건", text)
        self.assertNotIn("매출", text)

    def test_learning_advice_fits_goal(self):
        import diagnose as dg
        st = lambda goal: [{"id": "1", "effective_status": "ACTIVE", "optimization_goal": goal, "learning_stage_info": {"status": "FAIL"}}]     # noqa: E731
        how = dg.learning_todo(dg.learning(self.rep(), st("LEAD_GENERATION"), 28))["how"]
        self.assertIn("신청", how)
        self.assertNotIn("장바구니", how)
        self.assertEqual(dg.learning(self.rep(), st("LINK_CLICKS"), 28), [], "클릭이 목표인 세트에는 말하지 않음")

    def test_blind_click_account(self):
        import diagnose as dg
        st = [{"id": "1", "effective_status": "ACTIVE", "optimization_goal": "LINK_CLICKS"}]
        self.assertEqual(dg.blind_todo(self.rep(leads=None), st)["type"], "goal")
        self.assertIsNone(dg.blind_todo(self.rep(), st), "신청이 잡히는 계정은 goal_todo 가 말함")
        self.assertIsNone(dg.blind_todo(self.rep(leads=None, adsets=[{"id": "1", "name": "세트", "cost": 6}]), st), "거의 안 쓴 계정")


class TrackingGap(unittest.TestCase):
    """구매(신청)가 며칠 잡히지 않다가 고쳐진 계정: 그 날들 때문에 멀쩡한 광고를 줄이지 않는지 (가상 숫자)."""
    UNTIL = dt.date(2026, 3, 29)

    def rows(self, gap=(), lead=False, per=4):
        out = []
        for k in range(28):
            d = (self.UNTIL - dt.timedelta(days=27 - k)).isoformat()
            for ad in ("1", "2"):
                n = 0 if k in gap else per
                r = {"date": d, "campaign_id": "9", "campaign": "가상", "adset_id": "s" + ad, "adset": "세트" + ad, "ad_id": ad, "ad": "소재" + ad,
                     "objective": "OUTCOME_LEADS" if lead else "OUTCOME_SALES", "spend": 50000, "imp": 6000, "reach": 5000, "freq": 1.2, "link_clk": 100,
                     "conv_click": 0 if lead else n, "conv_view": 0, "value_click": 0 if lead else n * 45000, "value_view": 0, "lead_click": n if lead else 0, "lead_view": 0}
                out.append(r)
        return out

    def run_it(self, **k):
        return analyze(self.rows(**k), [], [], Settings(margin=40, lead_value=45000), since="2026-03-02", until=self.UNTIL.isoformat())

    def test_closed_gap_is_left_out(self):
        base, rep = self.run_it(), self.run_it(gap=range(10, 20))
        self.assertEqual(base["tracking"]["gaps"], [])
        self.assertEqual(rep["tracking"]["gaps"], [{"since": "2026-03-12", "until": "2026-03-21", "days": 10, "lead": False}])
        self.assertFalse(rep["tracking"]["suspect"])
        # 빠진 날만큼 구매 기록이 적어 '늘리기'는 미룰 수 있어도(raise_proof), 줄이라고 하지는 않음
        self.assertEqual({a["verdict"] for a in base["adsets"]}, {"증액"})
        self.assertEqual({a["verdict"] for a in rep["adsets"]}, {"유지"})
        old = analyze(self.rows(gap=range(10, 20)), [], [], Settings(margin=40), until=self.UNTIL.isoformat(), find_gaps=False)
        self.assertTrue([a for a in old["adsets"] if a["verdict"] in ("감액", "중단 검토")], "빼지 않으면 손해로 보임")
        self.assertEqual(rep["totals"]["cost"], base["totals"]["cost"], "실제로 쓴 돈은 그대로")
        self.assertTrue(any(i["type"] == "tracking_gap" for i in rep["insights"]))

    def test_open_gap_alerts(self):
        for lead in (False, True):
            rep = self.run_it(gap=(25, 26, 27), lead=lead)
            self.assertTrue(rep["tracking"]["suspect"])
            self.assertEqual(rep["tracking"]["lead"], lead)
            al = [a for a in rep["alerts"] if a["type"] == "tracking"]
            self.assertEqual((al[0]["level"], al[0]["date"]), ("높음", "2026-03-27"))
            self.assertIn("신청" if lead else "구매", al[0]["title"])

    def test_rare_results_are_not_a_gap(self):
        from analyze_meta import blind_runs
        rare = [{"date": f"2026-03-{d:02d}", "link_clk": 50, "conv_click": 1 if d % 6 == 0 else 0} for d in range(1, 29)]
        self.assertEqual(blind_runs(rare, False), [], "원래 드문 계정의 0건은 고장이 아님")

    def test_effects_skip_gap(self):
        import effects
        class Api:      # noqa: E306
            def object_window(self, *a, **k):
                return {"cost": 100000, "sales": 500000, "clk": 100}
        acts = [{"id": 1, "objId": "5", "kind": "budget", "doneAt": "2026-03-15T00:00:00Z"}]
        run = lambda b: effects.measure(Api(), acts, Settings(margin=40), True, dt.date(2026, 3, 30), blind=b)[1]["measured"]     # noqa: E731
        self.assertEqual((run([]), run([{"since": "2026-03-20", "until": "2026-03-22"}])), (1, 0))

    def test_effects_leave_out_rest_days(self):
        """예산을 늘린 뒤 가게가 5일 쉬면: 쉰 날을 빼고 하루끼리 견줘 '나빠짐'이 아니어야. 쉬던 때와 견준 '좋아짐'도 마찬가지."""
        import effects
        act = [{"id": 1, "objId": "5", "kind": "budget", "doneAt": "2026-03-15T00:00:00Z"}]

        def go(rest, per=(50000, 50000)):
            class Api:
                def object_window(self, _o, a, b, **k):
                    days = [d for d in (dt.date.fromisoformat(a) + dt.timedelta(days=i) for i in range(14)) if d.isoformat() <= b and d.isoformat() not in rest]
                    return {"cost": 10000.0 * len(days), "sales": float(per[a > "2026-03-15"]) * len(days), "clk": 10.0 * len(days), "leads": 0.0, "objective": "OUTCOME_SALES"}
            costs = lambda a, b: {d.isoformat(): 10000.0 for d in (dt.date.fromisoformat(a) + dt.timedelta(days=i) for i in range(60)) if d.isoformat() <= b and d.isoformat() not in rest}     # noqa: E731
            m = lambda c: effects.measure(Api(), act, Settings(margin=40, vat=True), True, dt.date(2026, 3, 30), costs=c)[0]      # noqa: E731
            return m(None), m(costs)
        after, before = {f"2026-03-{d}" for d in range(20, 25)}, {f"2026-03-{d:02d}" for d in range(5, 10)}
        old, new = go(after)
        self.assertEqual((old[0]["verdict"], new[0]["verdict"], new[0]["days"], new[0]["halted"], new[0]["gain"]), ("나빠짐", "비슷", 9, 5, 0))
        old, new = go(before)
        self.assertEqual((old[0]["verdict"], new[0]["verdict"], new[0]["days"]), ("좋아짐", "비슷", 14))
        self.assertEqual(go(after, (50000, 20000))[1][0]["verdict"], "나빠짐", "정말 나빠진 것은 그대로 잡음")
        self.assertEqual(go({f"2026-03-{d}" for d in range(18, 28)})[1], [], "열흘을 쉬어 견줄 날이 모자라면 아직 말하지 않음")
        self.assertNotIn("halted", go({"2026-03-21", "2026-03-22"})[1][0], "주말 이틀은 평소 모습")
        from idle_days import halted_days
        self.assertEqual(halted_days({"2026-03-01": 1, "2026-03-05": 1}, "2026-03-01", "2026-03-07"), {"2026-03-02", "2026-03-03", "2026-03-04"})

    def test_effects_wait_when_daily_spend_fails(self):
        class Api:
            def daily_spend(self, *a):
                raise run.MetaAdsError("x", 1)

        class Dash:
            def actions(self, acct):
                return [{"id": 7, "objId": "5", "kind": "budget", "doneAt": "2026-12-05T01:00:00Z"}]
        rep = {"mode": "profit"}
        with contextlib_redirect():
            run.add_effects(Api(), Dash(), "1", rep, _parse(["sync"]), today=dt.date(2026, 12, 20))
        self.assertNotIn("effects", rep)

    def test_daily_spend_reads_account_level(self):
        import meta_api
        api = meta_api.MetaAds.__new__(meta_api.MetaAds)
        seen = []
        api.pages = lambda path, params: seen.append((path, params)) or [{"date_start": "2026-03-01", "spend": "1200"}]
        self.assertEqual(api.daily_spend("1", "2026-03-01", "2026-03-02"), {"2026-03-01": 1200.0})
        self.assertEqual((seen[0][0], seen[0][1]["level"], seen[0][1]["time_increment"]), ("act_1/insights", "account", 1))

    def test_diagnosis_with_gap_and_quiet_account(self):
        import diagnose as dg
        rep = self.run_it(gap=range(10, 20))
        self.assertIsNone(dg.diagnose(rep, self.rows(), self.rows(), daily=self.rows(gap=range(10, 20)))["cause"])
        self.assertTrue(dg.quiet({"totals": {"cost": 6}}))
        self.assertTrue(dg.quiet({"totals": {"cost": 900000}, "alerts": [{"type": "stopped"}]}))
        self.assertFalse(dg.quiet({"totals": {"cost": 900000}}))

    def test_month_tells_the_gap(self):
        now = [_row(ad="1", conv=20), _row(ad="2", conv=20, adset="s2")]
        make = lambda **k: mr.build("2026-03", self.rows(**k), now, [_row(ad="1", conv=50)], Settings(margin=40, lead_value=45000))      # noqa: E731
        ok, m = make(), make(gap=range(5, 12))
        self.assertEqual((ok["gaps"], [g["days"] for g in m["gaps"]]), ([], [7]))
        self.assertIsNotNone(ok["cause"])
        self.assertIsNone(m["cause"], "기록이 빠진 달은 원인을 말하지 않음")
        self.assertEqual(m["totals"]["cost"], ok["totals"]["cost"], "쓴 돈은 그대로")
        self.assertIn("기록되지 않은", " ".join(m["summary"]))
        self.assertNotIn("기록되지 않은", " ".join(ok["summary"]))

if __name__ == "__main__":
    unittest.main()


class TokenFallbackTest(unittest.TestCase):
    """GitHub 의 토큰이 만료되면 홈페이지 열쇠 칸의 토큰을 씀."""

    def pick(self, code, site):
        class Dash:
            def credentials(self):
                return site

        def me(api):
            if code:
                raise run.MetaAdsError("x", code=code)
            return {"id": "1"}
        with mock.patch.object(MetaAds, "me", me), contextlib_redirect(), \
             mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": "old", "META_APP_SECRET": "s1"}):
            return run.meta_from(Dash()).token

    def test_fallback(self):
        self.assertEqual(self.pick(0, {"META_ACCESS_TOKEN": "new"}), "old")
        self.assertEqual(self.pick(190, {"META_ACCESS_TOKEN": "new"}), "new")
        self.assertEqual(self.pick(190, {}), "old")
        self.assertEqual(self.pick(17, {"META_ACCESS_TOKEN": "new"}), "old")      # 호출 한도는 만료가 아님


def _row(ad="1", spend=100000, imp=100000, clk=1000, conv=20, lead=0, obj="OUTCOME_SALES", adset="s1", camp="c1", **kw):
    return {"date": "2026-11-01", "campaign_id": camp, "campaign": camp, "adset_id": adset, "adset": adset, "ad_id": ad, "ad": "소재" + ad, "objective": obj,
            "spend": spend, "imp": imp, "reach": imp, "freq": 1.0, "link_clk": clk, "conv_click": conv, "conv_view": 0, "value_click": conv * 50000,
            "value_view": 0, "lead_click": lead, "lead_view": 0, **kw}


class DiagnoseTest(unittest.TestCase):
    """왜 그런지: 숫자가 충분할 때만, 움직인 것 하나를 짚음."""

    def test_each_cause(self):
        base = [_row()]
        for now, main in (([_row(imp=60000, clk=600, conv=12)], "cpm"), ([_row(clk=500, conv=10)], "ctr"), ([_row(conv=11)], "cvr")):
            c = dg.cause(now, base)
            self.assertEqual((c["main"], c["worse"]), (main, True))
        self.assertAlmostEqual(dg.cause([_row(conv=10)], base)["change"], 1.0)
        good = dg.cause([_row(conv=40)], base)
        self.assertFalse(good["worse"])
        self.assertIn("50% 내렸습니다 (5,500원 → 2,750원)", dg.cause_text(good)["title"])       # 부가세 포함

    def test_small_or_flat_says_nothing(self):
        self.assertIsNone(dg.cause([_row(conv=9)], [_row()]))
        self.assertIsNone(dg.cause([], [_row()]))
        self.assertIsNone(dg.cause_text(dg.cause([_row(conv=19)], [_row()])))

    def test_mixed_objectives_are_kept_apart(self):
        rows = [_row(), _row(ad="2", conv=0, obj="OUTCOME_AWARENESS", spend=9e6), _row(ad="3", conv=0, lead=30, obj="OUTCOME_LEADS", camp="c2")]
        rep = analyze(rows, [], [], Settings(margin=40))
        self.assertEqual([r["ad_id"] for r in dg.rows_of(rows, rep, "sale")], ["1"])
        self.assertEqual([r["ad_id"] for r in dg.rows_of(rows, rep, "lead")], ["3"])
        place = [{**r, "publisher_platform": "instagram", "platform_position": "feed"} for r in rows]
        self.assertEqual([r["ad_id"] for r in dg.segment_rows(place, rep, "sale")], ["1"])
        self.assertEqual([r["ad_id"] for r in dg.segment_rows(place, rep, "lead")], ["3"])

    def test_learning_quality_solo(self):
        rows = [_row(ad="1", adset="s1"), _row(ad="2", adset="s2"), _row(ad="3", adset="s3")]
        rep = analyze(rows, [], [], Settings(margin=40))
        states = [{"id": "s1", "effective_status": "ACTIVE", "learning_stage_info": {"status": "FAIL"}},
                  {"id": "s2", "effective_status": "ACTIVE", "learning_stage_info": {"status": "FAIL"}},
                  {"id": "s3", "effective_status": "PAUSED", "learning_stage_info": {"status": "FAIL"}}]
        ranks = [{"ad_id": "1", "impressions": "400", "quality_ranking": "BELOW_AVERAGE_10"},
                 {"ad_id": "2", "impressions": "9000", "quality_ranking": "BELOW_AVERAGE_35", "conversion_rate_ranking": "UNKNOWN"}]
        d = dg.diagnose(rep, rows, rows, states=states, ranks=ranks)
        kinds = {x["type"]: x for x in d["todo"]}
        self.assertIn("2개", kinds["learning"]["title"])
        self.assertIn("합치면", kinds["learning"]["how"])
        rep["adsets"][0]["verdict"] = "중단 검토"
        self.assertNotIn(rep["adsets"][0]["id"], [x["id"] for x in dg.learning(rep, states, 28)], "손해 나는 세트는 결과를 더 모으라고 하지 않음")
        self.assertEqual([x["id"] for x in d["quality"]], ["2"], "노출 500 미만은 등급을 믿지 않음")
        self.assertIn("3개", kinds["solo"]["title"])
        self.assertNotIn("cause", kinds)

    def test_tracking_suspect_hides_cause(self):
        rows, old = [_row(conv=10)], [_row(conv=40)]
        rep = analyze(rows, [], [], Settings(margin=40))
        self.assertTrue(dg.diagnose(rep, rows, old)["cause"]["worse"])
        rep["tracking"] = {"suspect": True}
        self.assertIsNone(dg.diagnose(rep, rows, old)["cause"])

    def test_one_failed_read_keeps_report(self):
        rows = [_row()]
        rep = analyze(rows, [], [], Settings(margin=40))
        api = mock.Mock()
        api.adset_states.side_effect = MetaAdsError("x", 200)
        api.ad_rankings.return_value = []
        api.segment_rows.side_effect = lambda a, s, u, b: [{**_row(), "publisher_platform": "instagram", "platform_position": "instagram_reels", "age": "25-34", "gender": "female"}]
        with contextlib_redirect():
            run.add_diagnosis(api, "1", rep, rows, rows, run.periods(dt.date(2026, 12, 13)), _parse(["sync"]))
        self.assertEqual(rep["diagnosis"]["place"][0]["name"], "인스타그램 릴스")
        self.assertEqual(rep["diagnosis"]["people"][0]["name"], "여성 25-34세")
        self.assertIn("100%", rep["diagnosis"]["placeNote"])
        self.assertIn("전문가진단", payload(rep))

    def test_learning_set_budget_untouched(self):
        rep = {"adsets": [{"id": "1", "name": "a", "verdict": "증액", "realRoas": 5}, {"id": "2", "name": "b", "verdict": "중단 검토", "realRoas": 0}], "ads": []}
        live = {i: {"id": i, "status": "ACTIVE", "effective_status": "ACTIVE", "daily_budget": "10000", "learning_stage_info": {"status": "LEARNING"}} for i in "12"}
        plan = {x["id"]: x for x in applier.build_plan(rep, live)}
        self.assertIn("학습 중", plan["1"]["skip"])
        self.assertIsNone(plan["2"]["skip"], "계속 손해인 세트를 끄는 것은 그대로")


class MonthTest(unittest.TestCase):
    def test_due(self):
        d = dt.date
        self.assertEqual(mr.due(d(2026, 12, 20), ""), "2026-11")
        self.assertIsNone(mr.due(d(2026, 12, 20), "2026-11"))
        self.assertEqual(mr.due(d(2026, 12, 8), "2026-11"), "2026-11", "숫자를 다시 맞추는 날")
        for day in (2, 7, 10):
            self.assertIsNone(mr.due(d(2026, 12, day), "2026-11"), "이미 드린 보고서를 날마다 바꾸지 않음")
        self.assertEqual(mr.due(d(2027, 1, 9), "2026-11"), "2026-12")
        self.assertEqual(mr.span("2028-02")[1].day, 29)

    def build(self, known=True):
        s = Settings(margin=40)
        s.margin_confirmed = known
        now = [_row(ad="1", conv=20), _row(ad="2", conv=1, adset="s2")]
        return mr.build("2026-11", now, now, [_row(ad="1", conv=50)], s, todo=[{"type": "solo", "title": "t", "why": "w", "how": "h"}])

    def test_build(self):
        m = self.build()
        self.assertEqual((m["month"], m["period"]["days"], m["prevMonth"]["month"], m["prevMonth"]["days"]), ("2026-11", 30, "2026-10", 31))
        self.assertEqual(m["totals"]["conv"], 21)
        self.assertEqual([x["name"] for x in m["good"]], ["소재1"])
        self.assertEqual([x["name"] for x in m["weak"]], ["소재2"])
        self.assertIn("지난달", m["cause"]["why"])
        self.assertEqual([x["title"] for x in m["next"]], ["누른 뒤 화면부터 점검하기", "t"], "비용이 오른 원인이 맨 앞")
        self.assertNotIn("margin", json.dumps(m["settings"]).replace("marginConfirmed", ""), "마진율은 광고주 자료에 싣지 않음")
        self.assertIsNone(mr.build("2026-11", [], [], [], Settings()))

    def test_unknown_margin_has_no_profit_anywhere(self):
        m = self.build(False)
        self.assertNotIn("profit", json.dumps({k: v for k, v in m.items() if k != "mode"}))
        self.assertFalse(any("남았" in x or "손해" in x for x in m["summary"]))
        self.assertEqual(m["weak"], [])

    def test_sync_monthly_only_when_due_and_safe(self):
        dash, api = mock.Mock(), mock.Mock()
        dash.put_monthly.return_value = {"ok": True}
        api.daily_ad_rows.return_value = [_row()]
        api.window_ad_rows.return_value = [_row()]
        api.segment_rows.side_effect = MetaAdsError("x", 200)
        a, day = _parse(["sync"]), dt.date(2026, 12, 20)
        with contextlib_redirect(), mock.patch("ai.ai_ready", return_value=False):
            self.assertTrue(run.add_monthly(api, dash, "1", {}, {}, a, day))
            self.assertEqual(dash.put_monthly.call_args[0][:2], ("1", "2026-11"))
            self.assertFalse(run.add_monthly(api, dash, "1", {}, {"month": "2026-11"}, a, day))
            sent = [{"title": "이미 드린 할 일", "why": "", "how": ""}]
            for x, on, key in ((sent, dt.date(2026, 12, 8), "settledOn"), (None, dt.date(2026, 12, 1), "settleOn")):
                self.assertTrue(run.add_monthly(api, dash, "1", {}, {"month": "2026-11" if x else "", "monthNext": x}, a, on))
                m = dash.put_monthly.call_args[0][2]
                self.assertEqual((m["next"] == sent, m[key]), (bool(x), "2026-12-08"))
            api.daily_ad_rows.side_effect = MetaAdsError("x", 17)
            self.assertFalse(run.add_monthly(api, dash, "1", {}, {}, a, day))


class SyncTest(unittest.TestCase):
    """홈페이지에 등록된 계정마다 분석 → 적용 목록(plan)까지 만들어 홈페이지로 올림 (바꾸지 않음)."""

    def test_args_for_uses_site_settings(self):
        a = run.args_for(_parse(["sync"]), {"margin": 45, "organic": 10, "minClicks": 50, "vat": False, "leadValue": 30000, "basis": "all"})
        self.assertEqual((a.margin, a.organic, a.min_clicks, a.no_vat, a.lead_value, a.basis), (45.0, 10.0, 50, True, 30000.0, "all"))
        self.assertEqual(run.args_for(_parse(["sync"]), {}).basis, "click")

    def test_sync_puts_report_with_plan(self):
        puts = []
        daily, recent, prior, acct = demo.generate(until=dt.date.today() - dt.timedelta(days=1))

        class Dash:
            def accounts(self):
                return [{"accountId": "1234567", "managed": True, "settings": {"margin": 40}}, {"accountId": "7654321", "managed": False}]

            def credentials(self):
                return {"META_ACCESS_TOKEN": "tok"}

            def put_found(self, rows):
                pass

            def put_report(self, acct_id, rep):
                puts.append((acct_id, rep))
                return {"ok": True, "plan": sum(1 for x in rep["plan"] if not x["skip"])}

        def fake_fetch(api, acct_id, a):
            self.assertEqual(a.margin, 40.0)
            return run.analyze(daily, recent, prior, run.settings(a), basis=a.basis, account=acct), {"id": "act_1234567", "currency": "KRW"}

        with mock.patch.object(run.Dashboard, "from_env", return_value=Dash()), \
             mock.patch.object(run, "fetch_report", side_effect=fake_fetch), \
             mock.patch.object(run, "make_plan", side_effect=lambda api, rep, info, a: run.demo_plan(rep)), \
             mock.patch.object(MetaAds, "ad_accounts", return_value=[]), \
             mock.patch.object(run, "ai_comment", return_value=""), \
             mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": ""}), \
             contextlib_redirect():
            self.assertEqual(run.cmd_sync(_parse(["sync"])), 0)
        self.assertEqual([p[0] for p in puts], ["1234567"], "분석 꺼진 계정은 건너뜀")
        rep = puts[0][1]
        self.assertEqual(rep["channel"], "meta")
        self.assertTrue(rep["plan"])
        self.assertTrue(rep["comment"])
        self.assertIn("generatedAt", rep)
        for x in rep["plan"]:
            self.assertRegex(x["id"], r"^\d{5,25}$", "홈페이지는 숫자 번호만 받음")
            if not x["skip"] and x["kind"] == "budget":
                self.assertLessEqual(abs(x["after"]["daily_budget"] - x["before"]["daily_budget"]), x["before"]["daily_budget"] * 0.21)

    def test_backup_schedule_skips_accounts_done_today(self):
        """홈페이지가 아침에 돌린 뒤 몇 시간 늦게 도는 GitHub 예약이 같은 계정을 또 분석하지 않음."""
        self.assertTrue(callable(run.done_today))
        now = dt.datetime(2026, 12, 25, 3, 0, tzinfo=dt.timezone.utc)          # 한국 낮 12시
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
            self.assertTrue(run.done_today({"reportAt": "2026-12-24 22:45:00"}, now))         # 한국 25일 07:45
            self.assertFalse(run.done_today({"reportAt": "2026-12-24 03:00:00"}, now))        # 어제 낮
            self.assertFalse(run.done_today({"reportAt": ""}, now))
            self.assertFalse(run.done_today({}, now))
        with mock.patch.dict(os.environ, {"GITHUB_EVENT_NAME": "workflow_dispatch"}):
            self.assertFalse(run.done_today({"reportAt": "2026-12-24 22:45:00"}, now))        # 직접 시작한 실행은 늘 분석

    def test_failed_account_tells_why(self):
        got = []

        class Dash:
            def put_fail(self, acct, why, code): got.append((why, code))
        E = run.MetaAdsError
        for e in (E("", 190), E("", 200), E("", 100, 33), E("", 100), E("", 17), E("", 0, 0, 503), KeyError("x"), TimeoutError()):
            run.tell_fail(Dash(), "1", e)
        self.assertEqual([w for w, _ in got], ["login", "key", "key", "other", "busy", "busy", "other", "busy"])
        self.assertEqual(got[6][1], "KeyError")
        run.tell_fail(object(), "1", KeyError("x"))          # 못 남겨도 멈추지 않음

    def test_sync_without_dashboard_or_token(self):
        with mock.patch.object(run.Dashboard, "from_env", return_value=None), contextlib_redirect():
            self.assertEqual(run.cmd_sync(_parse(["sync"])), 1)

        class Dash:
            def accounts(self):
                return [{"accountId": "1234567"}]

            def credentials(self):
                return {}
        with mock.patch.object(run.Dashboard, "from_env", return_value=Dash()), mock.patch.dict(os.environ, {"META_ACCESS_TOKEN": ""}), contextlib_redirect():
            self.assertEqual(run.cmd_sync(_parse(["sync"])), 0)

    def test_dashboard_paths(self):
        calls = []

        class R:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self.body

        def opener(req, timeout=60):
            calls.append((req.get_method(), req.full_url, req.get_header("Authorization")))
            return R(b'{"ok": true, "accounts": []}')
        d = run.Dashboard("https://site.example/", "tk", opener=opener)
        d.accounts()
        d.put_report("act_1234567", {"channel": "meta"})
        self.assertEqual(calls[0][:2], ("GET", "https://site.example/ads/api/meta/accounts"))
        self.assertEqual(calls[1][:2], ("PUT", "https://site.example/ads/api/meta/reports/1234567"))
        self.assertEqual(calls[1][2], "Bearer tk")


def _parse(argv):
    """run.main 의 인자 해석만 (실행하지 않음)."""
    with mock.patch.dict(run.main.__globals__, {}):
        captured = {}

        def grab(a):
            captured["a"] = a
            return 0
        fns = {k: grab for k in ("cmd_demo", "cmd_check", "cmd_report", "cmd_plan", "cmd_undo", "cmd_sandbox_test", "cmd_warmup", "cmd_sync")}
        with mock.patch.multiple(run, **fns):
            run.main(argv)
        return captured["a"]


def contextlib_redirect():
    import contextlib
    return contextlib.redirect_stdout(io.StringIO())


class EffectsTest(unittest.TestCase):
    def test_windows_and_judge(self):
        import effects
        today = dt.date(2026, 12, 20)
        self.assertIsNone(effects.windows("2026-12-15T01:00:00Z", today), "7일이 안 되면 안 잼")
        w = effects.windows("2026-12-05T01:00:00Z", today)
        self.assertEqual(w, ("2026-11-21", "2026-12-04", "2026-12-06", "2026-12-19", 14))
        s = run.settings(_parse(["sync"]))
        s.margin, s.vat = 40.0, False
        # 이익 모드: 예산 올린 뒤 매출이 광고비보다 덜 늘면 '나빠짐'
        g, v = effects.judge("budget", {"cost": 100000, "sales": 400000, "clk": 300}, {"cost": 120000, "sales": 410000, "clk": 330}, s, True)
        self.assertEqual(v, "나빠짐")
        self.assertLess(g, 0)
        g, v = effects.judge("pause", {"cost": 50000, "sales": 0, "clk": 100}, {"cost": 0, "sales": 0, "clk": 0}, s, True)
        self.assertEqual((g, v), (50000, "좋아짐"))
        # 구매가 안 잡히는 계정: 예산은 클릭당 광고비로
        g, v = effects.judge("budget", {"cost": 100000, "sales": 0, "clk": 1000}, {"cost": 120000, "sales": 0, "clk": 1000}, s, False)
        self.assertEqual(v, "나빠짐")
        self.assertEqual(effects.judge("budget", {"cost": 100000, "sales": 0, "clk": 1000}, {"cost": 120000, "sales": 0, "clk": 1150}, s, False)[1], "비슷")

    def test_lead_ads_count_leads(self):
        """상담 신청 광고: 신청이 늘었으면 '좋아짐'. 예전엔 신청을 세지 않아 늘리면 늘 '나빠짐'이라 자동 운영이 되돌렸음."""
        import effects
        act = [{"id": 1, "objId": "5", "kind": "budget", "doneAt": "2026-03-15T00:00:00Z"}]

        class Api:
            obj = "OUTCOME_LEADS"
            n = (20, 26)

            def object_window(self, _o, since, *a, **k):
                i = since > "2026-03-15"
                return {"cost": [100000, 110000][i], "sales": 0.0, "clk": 300, "leads": self.n[i], "objective": self.obj}
        go = lambda api, v=60000: effects.measure(api, act, Settings(margin=40, vat=True), True, dt.date(2026, 3, 30), per_lead=v)[0]      # noqa: E731
        e = go(Api())[0]
        self.assertEqual((e["verdict"], e["lead"], e["before"]["leads"], e["after"]["leads"]), ("좋아짐", True, 20, 26))
        self.assertEqual(e["gain"], round(6 * 60000 * 0.4 - 10000 * 1.1))
        api = Api(); api.n = (20, 20)      # noqa: E702
        self.assertEqual(go(api)[0]["verdict"], "나빠짐")
        api = Api(); api.obj = "OUTCOME_SALES"      # noqa: E702
        self.assertTrue(go(api)[0]["lead"], "목적이 달라도 신청만 들어오면 신청 광고")
        self.assertEqual(go(Api(), 0), [], "신청 1건 가치를 모르면 말하지 않음")
        # 20 → 26건은 우연히도 나는 차이, 200 → 260건은 아님. 판정은 그대로 두고 표시만
        self.assertTrue(go(Api())[0]["luck"])
        api = Api(); api.n = (200, 260)      # noqa: E702
        self.assertEqual((go(api)[0]["verdict"], "luck" in go(api)[0]), ("좋아짐", False))

    def test_luck_on_purchases(self):
        import effects
        s = Settings(margin=40, vat=False)
        w = lambda n, cost: {"cost": cost, "sales": n * 50000, "conv": n, "clk": 300}      # noqa: E731
        act = lambda kind: [{"id": 1, "objId": "5", "kind": kind, "doneAt": "2026-03-15T00:00:00Z"}]      # noqa: E731

        class Api:
            def __init__(self, b, a): self.r = (b, a)      # noqa: E704
            def object_window(self, _o, since, *a, **k): return dict(self.r[since > "2026-03-15"], leads=0, objective="OUTCOME_SALES")      # noqa: E704
        go = lambda b, a, kind="budget", prof=True: effects.measure(Api(b, a), act(kind), s, prof, dt.date(2026, 3, 30))[0][0]      # noqa: E731
        self.assertTrue(go(w(30, 300000), w(26, 330000))["luck"])
        self.assertNotIn("luck", go(w(60, 300000), w(20, 330000)))
        self.assertNotIn("luck", go(w(5, 300000), w(0, 0), "pause"), "끈 것은 안 쓴 돈이라 그대로")
        self.assertNotIn("luck", go(w(30, 300000), w(30, 300000)), "비슷은 그대로")
        self.assertNotIn("luck", go(w(30, 300000), w(26, 390000), prof=False))

    def test_object_window_reads_leads(self):
        import meta_api
        cls = next(c for c in vars(meta_api).values() if isinstance(c, type) and hasattr(c, "object_window"))
        api = cls.__new__(cls)
        api.pages = lambda *a, **k: [{"spend": "100", "inline_link_clicks": "9", "objective": "OUTCOME_LEADS", "actions": [{"action_type": "lead", "value": "5", "7d_click": "4", "1d_view": "1"}]}]
        self.assertEqual((api.object_window("1", "a", "b")["leads"], api.object_window("1", "a", "b", "all")["leads"]), (4, 5))

    def test_sync_adds_effects_from_site_actions(self):
        import effects
        calls = []

        class Api:
            def object_window(self, obj, since, until, basis="click"):
                calls.append((obj, since, until))
                return {"cost": 90000.0, "sales": 400000.0, "clk": 300.0} if since < "2026-12-05" else {"cost": 108000.0, "sales": 380000.0, "clk": 320.0}

            def daily_spend(self, acct, since, until):
                return {f"2026-{m}-{d:02d}": 9000.0 for m, last in (("11", 30), ("12", 19)) for d in range(1, last + 1)}

        class Dash:
            def actions(self, acct):
                return [{"id": 7, "objId": "23850011", "kind": "budget", "level": "adset", "name": "세트", "before": 10000, "after": 12000, "doneAt": "2026-12-05T01:00:00Z"},
                        {"id": 8, "objId": "23850012", "kind": "pause", "level": "ad", "name": "새것", "before": "ACTIVE", "after": "PAUSED", "doneAt": "2026-12-18T01:00:00Z"}]
        rep = {"mode": "profit"}
        a = _parse(["sync"])
        with contextlib_redirect():
            run.add_effects(Api(), Dash(), "1234567", rep, a, today=dt.date(2026, 12, 20))
        self.assertEqual(len(rep["effects"]), 1, "7일 안 된 변경은 아직 안 잼")
        e = rep["effects"][0]
        self.assertEqual((e["actionId"], e["from"], e["to"], e["days"], e["verdict"]), (7, 10000, 12000, 14, "나빠짐"))
        self.assertEqual(calls[0], ("23850011", "2026-11-21", "2026-12-04"))
        self.assertEqual(rep["effectsSummary"]["worse"], 1)
        # 홈페이지가 기록을 못 주면 조용히 건너뜀
        class Bad:
            def actions(self, acct):
                raise RuntimeError("x")
        r2 = {"mode": "profit"}
        run.add_effects(Api(), Bad(), "1", r2, a, today=dt.date(2026, 12, 20))
        self.assertNotIn("effects", r2)
        self.assertTrue(effects.MAX_DAYS == 14)

    def test_dashboard_actions_path(self):
        calls = []

        class R:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b'{"actions": [{"id": 1}]}'

        def opener(req, timeout=60):
            calls.append((req.get_method(), req.full_url))
            return R()
        d = run.Dashboard("https://site.example/", "tk", opener=opener)
        self.assertEqual(d.actions("act_1234567"), [{"id": 1}])
        self.assertEqual(calls[0], ("GET", "https://site.example/ads/api/meta/actions/1234567"))


class CreativeScore(unittest.TestCase):
    """소재 성적표 (creatives.py)."""

    @staticmethod
    def ad(i, cost=100_000, leads=0, verdict="유지", lead=True):
        return {"id": str(i), "name": f"소재{i}", "adgroup": "묶음", "cost": cost, "leads": leads, "conv": 0, "sales": 0, "verdict": verdict, "isLead": lead}

    @staticmethod
    def view(i, v3, thru, clk=100, imp=10_000):
        return {"ad_id": str(i), "impressions": str(imp), "inline_link_clicks": str(clk), "actions": [{"action_type": "video_view", "value": str(v3)}, {"action_type": "like", "value": "999"}],
                "video_thruplay_watched_actions": [{"action_type": "video_view", "value": str(thru)}]}

    def build(self, ads, views, made, today="2026-06-30"):
        import datetime as dt
        import creatives as cr
        return cr.build({"totals": {"sales": 0}, "leads": {"count": 1}, "ads": ads}, views, made, dt.date.fromisoformat(today))

    def test_모양을_가르고_모르면_말하지_않음(self):
        import creatives as cr
        self.assertEqual([cr.shape(x) for x in ({"asset_feed_spec": {"titles": []}}, {"object_story_spec": {"template_data": {}}}, {"object_type": "VIDEO"},
                          {"object_story_spec": {"link_data": {"child_attachments": [{}]}}}, {"object_story_spec": {"link_data": {"name": "a"}}}, {"object_type": "SHARE"}, None)],
                         ["자동 조합", "", "영상", "여러 장", "사진", "", ""])
        self.assertEqual(cr.shape({"object_type": "SHARE"}, 0.2), "영상")

    def test_영상은_이_계정의_다른_영상과_견줌(self):
        made = [{"id": str(i), "created_time": "2026-06-20T00:00:00+0900", "creative": {"object_type": "VIDEO"}} for i in range(1, 6)]
        c = self.build([self.ad(i, verdict="유지" if i == 1 else "중단 검토") for i in range(1, 6)],
                       [self.view(1, 1000, 300), self.view(2, 2500, 250), self.view(3, 2500, 750, clk=20), self.view(4, 2500, 750), self.view(5, 4000, 1200)], made)
        got = {v["name"]: v for v in c["videos"]}
        self.assertEqual([got[f"소재{i}"]["state"] for i in range(1, 6)], ["hook", "hold", "ask", "ok", "good"])
        self.assertIn("결과는 좋으니", got["소재1"]["note"])
        self.assertNotIn("결과는 좋으니", got["소재2"]["note"])
        two = self.build([self.ad(1), self.ad(2)], [self.view(1, 100, 1), self.view(2, 5000, 4000)], made)
        self.assertEqual(([v["state"] for v in two["videos"]], two["peers"]), (["ok", "ok"], False))
        few = self.build([self.ad(1)], [self.view(1, 100, 10, imp=500)], made)
        self.assertEqual(few["videos"], [], "노출이 적으면 비율을 말하지 않음")

    def test_모양_비교와_새_소재_공백(self):
        import creatives as cr
        made = [{"id": "1", "created_time": "2026-05-01T00:00:00+0900", "creative": {"object_type": "VIDEO"}}, {"id": "2", "created_time": "2026-05-20T00:00:00+0900", "creative": {"object_type": "PHOTO"}}]
        c = self.build([self.ad(1, 200_000, 20), self.ad(2, 300_000, 15)], [], made)
        self.assertEqual((c["best"], c["newest"]), ({"name": "영상", "than": "사진", "times": 2.0}, 41))
        t = cr.todo(c)
        self.assertEqual([x["type"] for x in t], ["supply", "format"])
        self.assertIn("영상 소재로 2~3개", t[0]["how"])
        self.assertIsNone(self.build([self.ad(1, 200_000, 20), self.ad(2, 300_000, 9)], [], made)["best"], "결과가 적으면 낫다고 하지 않음")
        self.assertIsNone(self.build([self.ad(1, leads=20), self.ad(3)], [], made)["newest"], "만든 날을 모르는 소재가 있으면 말하지 않음")
        self.assertEqual(cr.todo(None), [])
        self.assertIsNone(self.build([self.ad(9)], [], []))

    def test_실패해도_진단은_그대로(self):
        rep = {"diagnosis": {"todo": [{"type": "goal"}]}}
        with mock.patch.object(run, "summary") as say:
            run.add_creatives(rep, [], [])
        self.assertEqual((rep, say.call_count), ({"diagnosis": {"todo": [{"type": "goal"}]}}, 1))

    def test_가상_리포트에_실림(self):
        daily, recent, prior, acct = demo.generate()
        rep = analyze(daily, recent, prior, Settings(), account=acct)
        rep["diagnosis"] = dg.diagnose(rep, recent, prior, daily=daily)
        run.add_creatives(rep, *demo.creative(rep))
        self.assertTrue(rep["diagnosis"]["creative"]["formats"])
        self.assertIn("supply", [x["type"] for x in rep["diagnosis"]["todo"]])
        self.assertNotIn("—", json.dumps(rep["diagnosis"]["creative"], ensure_ascii=False))
