"""메타 광고 리포트 테스트 (실제 메타 접속 없이 가짜 응답으로).

실행:  python -m unittest metaads/test_metaads.py   (저장소 최상위에서)
"""

from __future__ import annotations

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
        nxt = "https://graph.facebook.com/v26.0/act_1/insights?after=x&access_token=t"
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


if __name__ == "__main__":
    unittest.main()
