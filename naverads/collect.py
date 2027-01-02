"""한 광고주 계정의 최근 성과를 모아 보고서(dict)를 만듭니다."""

from __future__ import annotations

import datetime as dt
import json

from alerts import usual_days, find_alerts, holiday_hint, rest_note, tracking_note
from ai import (same_text, classify_search_terms, explain_alert, extension_ideas, suggest_ad_copy,
                suggest_keywords)
from analyze import (TARGET_CPC_SHARE, Item, bid_in_range, Settings, analyze, evaluate, has_conversion_data, judge_efficiency, margin_guess, margin_proof, now_lines, rule_summary, set_verdict, shrink_and_judge,
                     verdict_summary, won)
from insights import (JUNK_WORDS, junk_hit, winning_ads, breakdown_rows, copy_targets, ext_targets, low_ctr_ads, ad_profile, negative_candidates, parse_search_terms,
                      segment_insights, weekday_rows, hour_blocks, detail_breakdown, detail_index, run_times, last_start, off_hours, live_hours, ctr_drops, spike_days, day_detail, click_burst, budget_guard)
from conversions import BASIS_NAMES, aggregate, parse_rows as parse_conv, trustworthy
from conversions import apply as apply_conv
from naver_api import NaverAds, NaverAdsError, to_num
from optimize import TOP_RANK  # noqa: E402
from place import is_own, place_names, short_name, site_name
from optimize import (quality_grade, score10, competition_alert, silent_audit, review_audit, unlinked_audit, off_ads, review_block, extension_audit, brand_audit, structure_audit, ab_tests, ab_windows, assign_experiment, backtest, budget_exhaustion, fetch_periods, sim_tune, low_quality, optimize_bids,
                      positive_candidates, brand_name)
from tracking import assess, place_only
from regions import local_only
from setup_plan import off_weekdays, setup_plan

PLACE_AD_TYPES = {"LOCAL_AD", "PLACE_AD", "ADVOOST_PLACE_AD"}      # 플레이스 광고 소재
KEYWORD_CAMPAIGN_TYPES = {"WEB_SITE", "POWER_CONTENTS", "BRAND_SEARCH", "PLACE"}
HISTORY_DAYS = 28         # 판정 기간 바로 앞 기간, '클릭 1번이 버는 돈'만 반쯤 믿고 보탬 (입찰가와 무관한 값이라)

PAST_WEEKS = 30           # 성적표가 '평소 흔들리는 폭'을 아는 데 쓰는 지난 주 수 (12-24: 아무 일 없어도 4주 이익이 보통 76% 다르게 나옴)


def weekly_past(api, cid: str, on: str, today: dt.date, vat: bool = True, weeks: int = PAST_WEEKS) -> list[list[int]]:
    """자동 운영을 켜기 전 주별 [광고비, 클릭, 전환, 매출] (오래된 주부터). 홈페이지 성적표(ads.js pastSwing)가 '좋아졌다'를 우연과 가르는 데 씀."""
    try:
        end = dt.date.fromisoformat(str(on or "")[:10]) - dt.timedelta(days=1)
    except ValueError:
        return []
    end, out = min(end, today - dt.timedelta(days=3)), []
    ids = [c["nccCampaignId"] for c in api.campaigns(cid) if c.get("nccCampaignId")]
    for w in range(weeks if ids else 0):
        e = end - dt.timedelta(days=7 * w)
        try:
            st = api.stats(cid, ids, (e - dt.timedelta(days=6)).isoformat(), e.isoformat())
        except NaverAdsError:
            break                       # 더 오래된 자료는 네이버가 안 줌
        t = [sum(to_num((v or {}).get(f)) for v in st.values()) for f in ("salesAmt", "clkCnt", "ccnt", "convAmt")]
        if not any(t):
            break                       # 광고를 하지 않던 때는 '평소'가 아님
        out.append([round(t[0] * (1.1 if vat else 1)), round(t[1]), round(t[2]), round(t[3])])
    return out[::-1]

PERIOD_DAYS = 28          # 판정에 쓰는 기간. 시뮬레이션에서 14·21·28·42일 중 28일이 가장 안정적 (SIMULATION.md)
CHART_DAYS = 14           # 일별 그래프·어제·주간 비교에 쓰는 기간
LAG_DAYS = 2              # 전환이 늦게 잡히는 최근 일수
# 전환 지연을 다루는 방법 (시뮬레이션으로 비교해 'correct' 를 기본으로 정함, naverads/SIMULATION.md)
#   correct: 최근 2일도 쓰되, 그 계정에서 최근 며칠 클릭당 매출이 평소보다 덜 잡힌 비율만큼 보정
#   exclude: 최근 2일을 판정에서 뺌   none: 아무것도 안 함
LAG_MODE = "correct"
EXT_IDEA_GROUPS = 3       # AI 확장소재 문구를 쓸 광고그룹 수
AI_KW_GROUPS = 8          # AI 키워드 발굴에 보낼 광고그룹 수
AI_KW_REL_PER_GROUP = 25  # 그룹마다 AI 에 보여 줄 네이버 연관 검색어 수 (검색수 많은 순)
AI_KW_MAX_MONTHLY = 50000 # 이보다 많이 검색되는 넓은 말은 시험 등록하지 않음 (돈이 크게 샘)
AI_KW_MAX = 20            # 리포트에 올릴 새 키워드 후보 최대 수
AI_KW_MIN_MONTHLY = 50    # 네이버 키워드 도구 월간 검색수(PC+모바일)가 이 이상인 제안만
AI_KW_EST_CTR = 0.02      # 새 키워드 하루 광고비 어림에 쓰는 클릭률 (보수적으로 높게)
NEW_KW_POSITION = 3        # 새 키워드 시험을 시작할 목표 순위 (1위 자리는 비싸 몇 번 눌리면 시험 돈이 끝남)
AI_KW_FALLBACK_CPC = 500  # 그룹 클릭 단가를 모를 때
BUDGET_WEEK = 7           # 예산이 '늘 모자란지' 볼 최근 일수
SPIKE_LOOK = 45           # '유난히 많이 나간 날'을 찾아볼 최근 일수
DETAIL_DAYS = 14          # 시간대 · 기기를 상세 보고서로 볼 최근 일수 (/stats 나눔이 비어서, insights.detail_breakdown)
SEARCH_TERM_DAYS = 7      # 검색어 보고서를 볼 최근 일수 (3일이면 작은 계정은 클릭 5번 넘는 검색어가 거의 없어 새 · 제외 키워드 후보가 안 나왔음)
TABLE_LIMIT = 300         # 보고서에 담을 최대 줄 수 (광고비 큰 순)


def _active(obj: dict) -> bool:
    return str(obj.get("status", "")).upper() not in {"DELETED"} and not obj.get("delFlag")


AD_SLOTS = (5, 3)         # 네이버 한도: 광고그룹당 문구는 단일형 5개 · 반응형 3개 (네이버 광고 도움말 305 · 315번)


def is_rsa(a: dict) -> bool:
    return "RSA" in str(a.get("type", "")).upper()


def slots_full(slots: list[int] | None, rsa: bool) -> bool:
    """그 광고그룹에 같은 종류의 문구를 더 등록할 자리가 없는지 (꺼 둔 것도 지우기 전에는 자리를 차지)."""
    return bool(slots) and slots[bool(rsa)] >= AD_SLOTS[bool(rsa)]


def text_of(a: dict) -> dict:
    """문구 광고의 제목 · 설명. 단일형(TEXT_45)은 ad 안에, 반응형(RSA_AD)은 assets 에 제목 3~15개 · 설명 2~4개로 들어 있음.
    12-22 한 고객: 파워링크 광고 6개가 모두 반응형이라 문구 분석 · 새 문구 · 품질지수 원인이 하나도 돌지 않았음."""
    ad = a.get("ad") if isinstance(a.get("ad"), dict) else {}
    heads, descs = [], []
    for s in a.get("assets") if isinstance(a.get("assets"), list) else []:
        if not isinstance(s, dict) or "REJECT" in str(s.get("inspectStatus", "")).upper():
            continue
        t = str((s.get("assetData") or {}).get("text") or "").strip() if isinstance(s.get("assetData"), dict) else ""
        if t and "HEADLINE" in str(s.get("linkType", "")).upper():
            heads.append(t)
        elif t and "DESCRIPTION" in str(s.get("linkType", "")).upper():
            descs.append(t)
    head = ad.get("headline") or (heads[0] if heads else "")
    if not head:
        return {}
    out = {"headline": head, "description": ad.get("description") or (descs[0] if descs else "")}
    if heads:
        out |= {"headlines": heads, "descriptions": descs}
    return out


def _fill(item: Item, st: dict | None) -> Item:
    st = st or {}
    item.imp = to_num(st.get("impCnt"))
    item.clk = to_num(st.get("clkCnt"))
    item.cost = to_num(st.get("salesAmt"))
    item.conv = to_num(st.get("ccnt"))
    item.sales = to_num(st.get("convAmt"))
    item.rank = to_num(st.get("avgRnk"))
    return item


def _has_activity(it: Item) -> bool:
    return it.cost > 0 or it.imp > 0


OFF_KEYWORD_MIN = 0.01      # 캠페인 합계와 이만큼도 안 다르면 반올림 차이로 봄


def whole_account(result: dict, camp_items: list[Item], s: Settings, by_leads: bool = False) -> None:
    """합계를 '계정에서 실제로 나간 돈'으로. 키워드 합계에는 확장 검색(등록 안 한 말로 들어온 클릭)과 꺼진 키워드에서 쓴 돈이 빠짐
    (12-25: 확장 검색이 많은 계정은 실제의 5분의 1로 보였음). 키워드별 판정은 그대로."""
    t = result["totals"]
    rest = {k: max(0, sum(getattr(c, k) for c in camp_items) - (t.get(k) or 0)) for k in ("cost", "clk", "imp", "sales", "real", "conv")}
    if rest["cost"] <= (t.get("cost") or 0) * OFF_KEYWORD_MIN or rest["cost"] < 1:
        return
    result["offKeyword"] = {"cost": round(rest["cost"]), "clk": round(rest["clk"])}
    if by_leads:
        if result["mode"] == "profit":      # 문의는 키워드로만 셈, 셀 수 없는 매출을 0원으로 보고 손해라 하지 않게 합계는 그대로
            return
        rest["sales"] = rest["real"] = rest["conv"] = 0
    for k in ("cost", "clk", "imp", "sales", "real"):
        t[k] = round((t.get(k) or 0) + rest[k])
    t["conv"] = round((t.get("conv") or 0) + rest["conv"], 1)
    if result["mode"] == "profit":
        t["profit"] = round((t.get("profit") or 0) + rest["real"] * s.margin / 100 - rest["cost"])
    t["roas"], t["realRoas"] = round(t["sales"] / t["cost"], 3), round(t["real"] / t["cost"], 3)


def daily_profit(cost: float, sales: float, s: Settings) -> float:
    cost = cost * (1.1 if s.vat else 1)
    return sales * (1 - s.organic / 100) * (1 - s.refund / 100) * (s.margin / 100) - cost


def lag_correction(api, cid: str, camp_ids: list[str], since: dt.date, until: dt.date, recent: int, conv) -> dict:
    """최근 며칠은 전환이 덜 잡혀 있으므로, 그 계정에서 '최근 클릭당 매출 ÷ 평소 클릭당 매출'(완성도)을 재서
    최근 매출을 그만큼 키운 것으로 봅니다. 계정 전체 배율(factor)을 돌려줌. 클릭이 적으면 보정하지 않음."""
    r_start = until - dt.timedelta(days=recent - 1)
    old_end = r_start - dt.timedelta(days=1)
    o = api.stats(cid, camp_ids, since.isoformat(), old_end.isoformat())
    r = api.stats(cid, camp_ids, r_start.isoformat(), until.isoformat())
    oc = sum(to_num(v.get("clkCnt")) for v in o.values())
    rc = sum(to_num(v.get("clkCnt")) for v in r.values())
    if conv.basis != "all":
        days_of = lambda a, b: [(a + dt.timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]
        os_ = sum(conv.by_date.get(x, {}).get(conv.basis, {}).get("sales", 0) for x in days_of(since, old_end))
        rs = sum(conv.by_date.get(x, {}).get(conv.basis, {}).get("sales", 0) for x in days_of(r_start, until))
    else:
        os_ = sum(to_num(v.get("convAmt")) for v in o.values())
        rs = sum(to_num(v.get("convAmt")) for v in r.values())
    info = {"factor": 1.0, "completeness": 1.0, "recentDays": recent}
    if rc < 100 or oc <= 0 or os_ <= 0:
        return info
    c = max(0.4, min(1.0, (rs / rc) / (os_ / oc)))
    info["completeness"] = round(c, 3)
    info["factor"] = round((os_ + rs / c) / (os_ + rs), 4) if os_ + rs > 0 else 1.0
    return info


class ConvBasis:
    """구매 전환만(또는 직접 구매만) 인정. 전환 상세 보고서를 못 받거나 합계가 안 맞으면 '모든 전환' 그대로."""

    def __init__(self, api, cid, s: Settings, since, until, last_day, kind, diagnostics):
        self.basis = "all"
        self.fallback = ""            # 'failed' = 구매만 보려 했는데 자료를 못 받아 모든 전환으로 계산 · 'nodata' = 원래 구매 전환 없음
        self.window = None
        self.by_date = {}
        if s.conv_basis == "all" or kind != "daily":
            return
        try:
            days = [(since + dt.timedelta(days=i)).isoformat() for i in range((last_day - since).days + 1)]
            reports = api.stat_reports(cid, "AD_CONVERSION_DETAIL", days)
        except Exception as e:  # noqa: BLE001
            diagnostics.append(f"전환 상세 보고서 실패: {type(e).__name__}, 모든 전환 기준으로 판단")
            self.fallback = "failed"
            return
        rows = [r for rows in reports.values() for r in parse_conv(rows)]
        lo, hi = since.strftime("%Y%m%d"), until.strftime("%Y%m%d")
        self._window = aggregate([r for r in rows if lo <= r["date"].replace("-", "") <= hi])
        self._all = aggregate(rows)
        self._want = s.conv_basis
        self._diag = diagnostics
        self._days_ok = len(reports) >= len(days) - 1
        self._got_days = set(reports)          # 보고서를 받은 날 (빈 보고서 = 그날 전환 없음 포함)

    def apply_items(self, items) -> None:
        if not hasattr(self, "_want"):
            return
        if self.window is None:
            stats_total = sum(it.conv for it in items)
            if not self._days_ok or not trustworthy(self._window, stats_total):
                self._diag.append(f"전환 상세 보고서가 통계와 맞지 않음(보고서 {self._window['total']['all']['conv']:.0f}건 "
                                  f"vs 통계 {stats_total:.0f}건), 모든 전환 기준으로 판단")
                self.fallback = "failed"      # 홈페이지가 이 날은 광고비를 늘리는 조치를 하지 않음
                del self._want
                return
            tot = self._window["total"]
            if tot[self._want]["conv"] == 0 and tot["all"]["conv"] > 0:
                # 구매 전환이 하나도 없고 다른 전환(회원가입·상담 신청 등)만 있는 계정, '구매만'으로 보면 전부 0이 됨
                self._diag.append("구매 전환이 없고 다른 종류 전환만 있는 계정, 모든 전환 기준으로 판단")
                self.fallback = "nodata"      # 원래 그런 계정, 자료 실패가 아님
                # 단 쇼핑 상품 광고가 있는 계정(물건을 파는 곳)이 구매 0 이면 구매 전환이 깨졌을 가능성이 큼,
                # 장바구니 · 회원가입 금액으로 증액하지 않게 '의심'으로 (홈페이지가 광고비를 늘리는 조치를 쉼)
                if any(getattr(it, "level", "") == "product" for it in items):
                    self.fallback = "suspect"
                    self._diag.append("쇼핑 상품을 파는 계정인데 구매 전환이 0, 구매 전환 설정을 확인해 주세요 (그때까지 광고비를 늘리지 않음)")
                del self._want
                return
            self.window = self._window
            self.basis = self._want
            self.by_date = self._all["by_date"]
        apply_conv(items, self.window, self.basis)

    def for_date(self, date: str, conv: float, sales: float) -> tuple[float, float]:
        if self.basis == "all":
            return conv, sales
        if date not in self._got_days:         # 그날 보고서를 못 받음(집계 중 등), 0원으로 만들지 않고 통계 그대로
            return conv, sales
        rec = self.by_date.get(date)
        return (rec[self.basis]["conv"], rec[self.basis]["sales"]) if rec else (0.0, 0.0)


    def others(self) -> dict[str, float] | None:
        """{날짜: 구매가 아닌 전환 수}. 구매만 골라 세는 계정에서만 (아니면 None = 모름)."""
        if self.basis == "all" or not self.by_date:
            return None
        return {d: max(0.0, b["all"]["conv"] - b["purchase"]["conv"]) for d, b in self.by_date.items()}


def period_sum(rows: list[dict]) -> dict:
    keys = ("cost", "sales", "clk", "conv", "profit")
    return {k: round(sum(r.get(k, 0) for r in rows), 1 if k == "conv" else None) for k in keys}


def month_range(year: int, month: int) -> tuple[dt.date, dt.date]:
    first = dt.date(year, month, 1)
    nxt = dt.date(year + (month == 12), month % 12 + 1, 1)
    return first, nxt - dt.timedelta(days=1)


def previous_month(today: dt.date) -> tuple[int, int]:
    last = today.replace(day=1) - dt.timedelta(days=1)
    return last.year, last.month


def naver_profit(report: dict) -> bool:
    """날짜별 · 서비스 전후 '이익'을 네이버 전환매출로 계산해도 되는가.
    문의 추적으로 판단하는 계정(네이버 전환 없음)은 날짜별 매출이 네이버에 없어 이익이 '광고비만큼 손해'로 잘못 보임."""
    li = report.get("leads") or {}
    return report.get("mode") == "profit" and not (li.get("used") and not li.get("naverConv"))


# 네이버가 늦거나 자료가 없어서가 아니라 우리 코드가 틀렸을 때 나는 오류들. 부가 분석은 실패해도 리포트가 나가게 감싸 두어 조용히 넘어가므로 따로 찾음
CODE_ERRORS = ("TypeError", "NameError", "UnboundLocalError", "AttributeError", "KeyError", "IndexError")


def code_faults(report: dict) -> list[str]:
    """리포트가 만들어지긴 했지만 코드가 틀린 흔적. 합치기 전 리허설이 이것으로 막음
    (12-27: 기간 일수가 날짜 목록으로 덮여 실행 계획표가 모두 빠지고 한 곳은 리포트가 통째로 실패했는데, 리허설은 '문제 없음'이었음)."""
    out = [str(x)[:80] for x in report.get("diagnostics") or [] if "실패" in str(x) and any(e in str(x) for e in CODE_ERRORS)]
    n = (report.get("period") or {}).get("days")
    if type(n) is not int or n < 1:
        out.append("기간 일수가 숫자가 아님")
    return out


HALT_DAYS = 3             # 광고비가 이만큼 이어서 0원이면 '멈춘 날' (홈페이지 STOP_DAYS 와 같음). 주말 이틀 쉬는 것은 평소 모습이라 세지 않음


def halted_count(daily: list[dict], since: str, until: str) -> int:
    """기간 가운데 광고가 통째로 멈춘 날 수 (사흘 넘게 이어진 0원). 멈춘 날까지 넣어 하루 평균을 내면 실제보다 적어 보임."""
    ran = {d.get("date") for d in daily if to_num(d.get("cost")) > 0 or to_num(d.get("clk")) > 0}
    if not ran:
        return 0
    out = run = 0
    day, end = dt.date.fromisoformat(since), dt.date.fromisoformat(until)
    while day <= end:
        if day.isoformat() in ran:
            run = 0
        else:
            run += 1
            out += HALT_DAYS if run == HALT_DAYS else 1 if run > HALT_DAYS else 0
        day += dt.timedelta(days=1)
    return out


def add_baseline(api: NaverAds, report: dict, started_at: str, s: Settings) -> None:
    """성과 증명: 서비스 시작 전 30일 하루 평균 vs 최근 기간 하루 평균."""
    try:
        start = dt.date.fromisoformat(str(started_at)[:10])
    except ValueError:
        return
    ids = report.get("_campaign_ids") or []
    p = report["period"]
    t = report["totals"]
    days = max(1, p["days"])
    # 서비스 전 기준값과 같은 기준으로 비교: 둘 다 '네이버 표시'(모든 전환, 지연 보정 없음) 숫자
    ns = report.get("naverShown") or {"cost": t["cost"], "sales": t["sales"], "clk": t["clk"]}
    report["recentPerDay"] = {k: round(ns[k] / days) for k in ("cost", "sales", "clk")}
    off = halted_count(report.get("daily") or [], p["since"], p["until"]) if p.get("since") and p.get("until") else 0
    if off:
        report["recentHalted"] = off
    raw_cost = ns["cost"] / (1.1 if s.vat else 1)
    report["recentPerDay"]["profit"] = (0 if not naver_profit(report)
                                        else round(daily_profit(raw_cost, ns["sales"], s) / days))
    if not ids or start > dt.date.fromisoformat(p["since"]):
        # 시작한 지 아직 14일이 안 됐으면 비교하지 않음 (같은 기간이 섞임)
        return
    until = start - dt.timedelta(days=1)
    since = until - dt.timedelta(days=29)
    st = api.stats(report["client"]["id"], ids, since.isoformat(), until.isoformat())
    cost = sum(to_num(v.get("salesAmt")) for v in st.values())
    sales = sum(to_num(v.get("convAmt")) for v in st.values())
    clk = sum(to_num(v.get("clkCnt")) for v in st.values())
    report["baseline"] = {
        "since": since.isoformat(), "until": until.isoformat(), "days": 30,
        "perDay": {"cost": round(cost * (1.1 if s.vat else 1) / 30), "sales": round(sales / 30), "clk": round(clk / 30),
                   "profit": 0 if not naver_profit(report) else round(daily_profit(cost, sales, s) / 30)},
    }


def proof_lines(report: dict) -> list[str]:
    """서비스 시작 전 30일 vs 최근(또는 그 달) 하루 평균, 재계약 · 영업에 쓰는 한 줄 증명.
    둘 다 '네이버 표시' 숫자(모든 전환, 지연 보정 없음)로 같은 기준. 계절 · 광고비 변화가 섞인 단순 비교임을 함께 적음."""
    b, r = (report.get("baseline") or {}).get("perDay"), report.get("recentPerDay")
    if not b or not r or not b.get("clk") or not r.get("clk"):
        return []
    cpc_b, cpc_r = b["cost"] / b["clk"], r["cost"] / r["clk"]
    out = []
    if cpc_b > 0:
        ch = (cpc_r - cpc_b) / cpc_b
        out.append(f"클릭 1번 비용 {won(cpc_b)} → {won(cpc_r)} ({abs(ch):.0%} {'낮아짐' if ch < 0 else '높아짐'})")
        if ch < -0.03:
            out.append(f"같은 광고비로 받는 클릭 약 {cpc_b / cpc_r - 1:.0%} 더")
    ck = (r["clk"] - b["clk"]) / b["clk"]
    out.append(f"하루 클릭 {b['clk']:,}번 → {r['clk']:,}번 ({abs(ck):.0%} {'늘어남' if ck >= 0 else '줄어듦'})")
    if report.get("recentHalted"):
        out.append(f"이 기간 중 {report['recentHalted']}일은 광고가 멈춰 있어 하루 클릭이 실제보다 적게 나옵니다")
    if naver_profit(report) and b.get("sales") is not None and b["cost"] and r["cost"]:
        vf = 1.1 if (report.get("settings") or {}).get("vat") else 1      # 네이버 화면과 같게 부가세 빼고
        rb, rr = b["sales"] / b["cost"] * vf, r["sales"] / r["cost"] * vf
        out.append(f"네이버 표시 ROAS {rb:.0%} → {rr:.0%}")
    return out


def build_monthly(api: NaverAds, client: dict, s: Settings, year: int, month: int, leads=None, started_at: str = "", tracking: dict | None = None) -> dict:
    """지난달 한 달 보고서 (월말 보고서용). 전달과 비교 숫자도 담습니다."""
    since, until = month_range(year, month)
    rep = build_report(api, client, s, until + dt.timedelta(days=1), since=since, until=until, kind="monthly", leads=leads)
    py, pm = (year - 1, 12) if month == 1 else (year, month - 1)
    ps, pu = month_range(py, pm)
    ids = rep.pop("_campaign_ids")
    pst = api.stats(client["id"], ids, ps.isoformat(), pu.isoformat()) if ids else {}
    cost = sum(to_num(v.get("salesAmt")) for v in pst.values())
    sales = sum(to_num(v.get("convAmt")) for v in pst.values())
    rep["prevMonth"] = {
        "month": f"{py}-{pm:02d}", "days": (pu - ps).days + 1,
        "cost": round(cost * (1.1 if s.vat else 1)), "sales": round(sales),
        "clk": round(sum(to_num(v.get("clkCnt")) for v in pst.values())),
        "conv": round(sum(to_num(v.get("ccnt")) for v in pst.values()), 1),
        "profit": 0 if not naver_profit(rep) else round(daily_profit(cost, sales, s)),
    }
    li = rep.get("leads") or {}
    if li.get("used") and not li.get("naverConv"):
        # 이번 달 매출 · 이익은 문의 추적 기준인데 지난달은 네이버 기준(0), 견주면 '0원 → X원'으로 오해. 그 두 줄은 비교하지 않음
        rep["prevMonth"]["sales"] = rep["prevMonth"]["profit"] = None
    rep["month"] = f"{year}-{month:02d}"
    from monthly import month_lines
    rep["summary"] = month_lines(rep, rep.get("summary") or [], tracking)
    if started_at and ids:              # 서비스 전 30일 vs 그 달, 월간 보고서 첫 줄의 증명
        rep["_campaign_ids"] = ids
        try:
            add_baseline(api, rep, started_at, s)
        except NaverAdsError:
            pass
        rep.pop("_campaign_ids", None)
        if proof_lines(rep):
            rep["proof"] = proof_lines(rep)
    return rep



def suggest_bids(api: NaverAds, cid: str, items: list[Item], s: Settings) -> None:
    """감액·증액 키워드에 구체적인 추천 입찰가를 붙입니다 (한 번에 ±30% 를 넘지 않음).
    1~2위인데 감액 → 3위에 필요한 예상 입찰가, 4위 아래인데 증액 → 2칸 위 순위의 예상 입찰가.
    예상치를 못 받으면 지금 입찰가 ± 조정폭."""
    cands = [it for it in items if it.level == "keyword" and it.bid > 0 and it.verdict in ("감액", "증액")]
    targets = {}
    for it in cands:
        if it.verdict == "감액" and it.rank and it.rank <= 2:
            targets[it.id] = 3
        elif it.verdict == "증액" and it.rank and it.rank > 3:
            targets[it.id] = max(1, round(it.rank) - 2)
    est = {}
    if targets:
        try:
            est = api.position_bids(cid, targets)
        except NaverAdsError:
            est = {}
    for it in cands:
        lo, hi = it.bid * 0.7, it.bid * 1.3
        vpc = it.extra.get("vpc")
        if vpc and it.clk >= 10 and it.cost > 0:
            # 공식: 목표 클릭 단가 = 클릭당 이익 × 75%. 지금 클릭 단가와의 비율만큼 입찰가를 옮김 (판정 방향, ±30%)
            cur_cpc = it.cost / it.clk
            target = vpc * s.cpc_share
            f = target / cur_cpc
            if it.verdict == "증액" and TOP_RANK and it.rank and it.rank <= TOP_RANK:
                set_verdict(it, "유지", s, f"이미 평균 {it.rank:.1f}위, 더 올려도 클릭은 늘지 않고 클릭 단가만 오름")
                continue
            if it.verdict == "증액" and f < 1.0:
                # 목표 클릭 단가가 지금보다 낮으면 올릴 근거가 없음, 예전엔 그래도 최소 +5% 올렸음
                set_verdict(it, "유지", s, "보정한 판단은 '증액'이지만 남는 돈 기준 목표 클릭 단가가 지금보다 낮아 올리지 않음")
                continue
            f = max(0.7, min(0.95, f)) if it.verdict == "감액" else max(1.05, min(1.3, f))
            it.suggested_bid = bid_in_range(it.bid, f)
            it.note = (it.note + " · " if it.note else "") + (
                f"클릭당 남는 돈 약 {round(vpc):,}원 → 목표 클릭 단가 {round(target):,}원 (지금 {round(cur_cpc):,}원)")
            continue
        if it.id in est:
            target = est[it.id]
            if it.verdict == "감액" and target < it.bid:
                it.suggested_bid = bid_in_range(it.bid, max(lo, target) / it.bid)
                it.note = (it.note + " · " if it.note else "") + f"3위 예상 입찰가 {round(target):,}원 (지금 {round(it.bid):,}원)"
                continue
            if it.verdict == "증액" and target > it.bid:
                it.suggested_bid = bid_in_range(it.bid, min(hi, target) / it.bid)
                it.note = (it.note + " · " if it.note else "") + f"{targets[it.id]}위 예상 입찰가 {round(target):,}원"
                continue
        step = s.step if it.verdict == "증액" else -s.step
        it.suggested_bid = bid_in_range(it.bid, 1 + step)
    for it in cands:
        if it.suggested_bid and round(it.suggested_bid) == round(it.bid):
            it.suggested_bid = 0          # '80원 → 80원' 처럼 바뀌지 않는 추천은 내지 않음 (최소 입찰가 등)
        if it.suggested_bid:
            it.action = f"입찰가 {round(it.bid):,}원 → {round(it.suggested_bid):,}원"


def spike_report(api, cid: str, camp_name: dict[str, str], names: dict[str, str], last_day: dt.date, vat: bool, budgets: dict[str, float] | None = None) -> tuple[list[dict], list[dict]]:
    """유난히 돈이 많이 나간 날을 찾아 그날의 시간 · 키워드 · 기기까지 (리포트에서만 봄, 실행 기록에는 아무 숫자도 안 남김)."""
    import naver_api as NA
    m, by_day = 1.1 if vat else 1.0, {}
    for i in range(SPIKE_LOOK):
        day = (last_day - dt.timedelta(days=i)).isoformat()
        key = NA._store_key(cid, "DAYSUM", day)
        rows = NA.REPORT_STORE.get(key)          # 지난날 숫자는 바뀌지 않음, 첫날만 묻고 그 뒤로는 보관함에서
        if rows is None:
            rows = [[k, to_num(v.get("impCnt")), to_num(v.get("clkCnt")), to_num(v.get("salesAmt"))]
                    for k, v in api.stats(cid, list(camp_name), day, day).items()]
            if day <= NA._store_cutoff():
                NA.REPORT_STORE[key] = rows
        by_day[day] = {r[0]: [r[1], r[2], r[3]] for r in rows}
    every = spike_days(by_day, limit=SPIKE_LOOK)
    out = every[:3]
    guard = budget_guard({d: c for d, c in by_day.items() if d not in {x["date"] for x in every}}, budgets or {}) if out else []
    for g in guard:
        g["name"] = camp_name.get(g.pop("id"), "")
    got = api.stat_reports(cid, "AD_DETAIL", [x["date"] for x in out]) if out else {}
    hot, usual_h = {x["date"] for x in out}, {}          # 평소 시간대별 클릭 (최근 2주, 많이 나간 날은 뺌)
    if out:
        recent = [d for i in range(DETAIL_DAYS) if (d := (last_day - dt.timedelta(days=i)).isoformat()) not in hot]
        for rows in api.stat_reports(cid, "AD_DETAIL", recent).values():
            for h, v in day_detail(rows)["hours"].items():
                usual_h[h] = usual_h.get(h, 0) + v[1]

    def name_of(k: str) -> str:
        if not names.get(k) and k.startswith("nkw-"):          # 지금은 없거나 꺼진 키워드, 한 번만 물어봄
            try:
                names[k] = (api.get(f"/ncc/keywords/{k}", cid) or {}).get("keyword")
            except NaverAdsError:
                pass
            names[k] = names.get(k) or "지금은 지워진 키워드"
        return names.get(k) or "지금은 지워진 키워드"
    for x in out:
        x["cost"] = round(x["cost"] * m)
        x["usual"]["cost"] = round(x["usual"]["cost"] * m)
        x["newCamps"] = [camp_name.get(c, "") for c in x["newCamps"]]
        det = day_detail(got.get(x["date"]) or [])
        if not det["hours"]:
            continue                             # 보고서를 못 받은 날: 까닭만 보여 줌
        x["hours"] = {h: [round(v[1]), round(v[2] * m)] for h, v in det["hours"].items() if v[1]}
        x["device"] = {k: [round(v[1]), round(v[2] * m)] for k, v in det["device"].items()}
        x["keys"] = []
        for k, v in sorted(det["keys"].items(), key=lambda kv: -kv[1][2])[:8]:
            if v[1] <= 0:
                continue
            x["keys"].append({"name": name_of(k), "imp": round(v[0]), "clk": round(v[1]), "cost": round(v[2] * m)})
        b = click_burst(det["hours"], usual_h)
        if b:
            top = sorted(((k, v) for (h, k), v in det["hourKeys"].items() if h == str(b["hour"]) and v[1] > 0), key=lambda kv: -kv[1][2])[:5]
            x["burst"] = {**b, "cost": round(b["cost"] * m), "keys": [name_of(k) for k, _ in top]}
    return out, guard


def _detail_index(api, cid, until_date: dt.date) -> dict:
    """상세 보고서(AD_DETAIL) 색인, 미리 받아 둔 것을 씀(진짜 네이버 연결에서만, 아니면 빈 것)."""
    if type(api).stat_reports is not NaverAds.stat_reports:
        return {"kwdev": {}, "camphour": {}, "days": []}
    memo = api.__dict__.setdefault("_detail_index", {})
    if (cid, until_date) not in memo:
        days = [(until_date - dt.timedelta(days=i)).isoformat() for i in range(DETAIL_DAYS)]
        memo[(cid, until_date)] = detail_index(api.stat_reports(cid, "AD_DETAIL", days))
    return memo[(cid, until_date)]


def soft_run(diagnostics: list[str], label: str, fn, default=None):
    """보조 분석 하나. 틀려도 그것만 빼고 리포트는 나감. 판정 · 합계 · 이상 신호 · 업체명 보호처럼
    틀린 채로 자동 운영이 움직이면 안 되는 것은 여기 넣지 않음 (멈추고 다시 도는 것이 맞음, 시험의 CORE 목록)."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001
        diagnostics.append(f"{label} 실패: {type(e).__name__}")
        return default


def heads_of(t: dict) -> list[str]:
    return [h for h in (t.get("headlines") or [t.get("headline", "")]) if h]


def known_heads(c: dict, text_ads: list[dict], tried: dict) -> tuple[list[str], list[str]]:
    """그 광고그룹에서 (지금 켜져 있는 제목들, 전에 써 봤지만 지금은 안 쓰는 제목들: 진 것 · 끈 것 · 반려 · 지운 것)."""
    gid = c.get("adgroupId", "")
    now = list(dict.fromkeys(h for a in [c, *(a for a in text_ads if gid and a.get("adgroupId") == gid)] for h in heads_of(a)))
    live = {same_text(h) for h in now}
    return now, list({same_text(h): h for h in [*c.get("off", []), *tried.get(gid, [])] if same_text(h) not in live}.values())


def _extras(api, cid, s, result, daily, camp_name, group_names, product_items, text_ads,
            since: str, until: str, until_date: dt.date, use_ai: bool, diagnostics: list[str],
            campaigns: list[dict] | None = None, conv=None, camp_items=None, do_backtest: bool = False,
            today: dt.date | None = None, lag_info: dict | None = None, brand: str = "",
            blocked: list[dict] | None = None, silent: list[Item] | None = None, exp_groups: set[str] | None = None,
            creative_ai: bool = True, place_groups: set[str] | None = None, site: str = "", own: list[str] | None = None, shop: str = "",
            unlinked: list[str] | None = None) -> dict:
    """요일·시간대·기기 / 쇼핑 상품 / 광고 문구 / 제외 키워드. 하나가 실패해도 나머지는 계속."""
    profit_mode = result["mode"] == "profit"
    insights: list[dict] = []
    out: dict = {"insights": insights}

    def soft(label, fn):
        return soft_run(diagnostics, label, fn)

    # 요일(일별 추이로) · 시간대 · 기기
    breakdown = {"weekday": soft("요일 분석", lambda: weekday_rows(daily, s)) or []}
    # 시간대·기기 통계는 '모든 전환'·보정 전 값, 키워드 판단과 같은 기준이 되도록 계정 전체 비율로 맞춤
    seg_scale = 1.0
    if conv is not None and conv.basis != "all" and conv.window:
        tot = conv.window["total"]
        seg_scale = tot[conv.basis]["sales"] / tot["all"]["sales"] if tot["all"]["sales"] else 1.0
    if lag_info and lag_info["factor"] > 1:
        seg_scale *= lag_info["factor"]

    def scaled(raw: dict) -> dict:
        return {k: {**v, "convAmt": to_num(v.get("convAmt")) * seg_scale, "ccnt": to_num(v.get("ccnt")) * seg_scale}
                for k, v in raw.items()} if seg_scale != 1.0 else raw
    if camp_name:
        hour = soft("시간대 분석", lambda: api.stats_breakdown(cid, list(camp_name), since, until, "hh24"))
        if hour:
            breakdown["hour"] = soft("시간대 표", lambda: breakdown_rows(scaled(hour), s, "hour")) or []
        dev = soft("기기 분석", lambda: api.stats_breakdown(cid, list(camp_name), since, until, "pcMblTp"))
        if dev:
            breakdown["device"] = soft("기기 표", lambda: breakdown_rows(scaled(dev), s, "device")) or []
    # /stats 나눔이 비면(지금은 모든 계정) 하루치 상세 보고서의 시간 · PC/모바일 칸으로 (진짜 네이버 연결에서만)
    if camp_name and (not breakdown.get("hour") or not breakdown.get("device")) \
            and type(api).stat_reports is NaverAds.stat_reports:
        def from_detail():
            days = [(until_date - dt.timedelta(days=i)).isoformat() for i in range(DETAIL_DAYS)]
            ad = api.stat_reports(cid, "AD_DETAIL", days)
            cv = api.stat_reports(cid, "AD_CONVERSION_DETAIL", days) if conv is not None and conv.basis != "all" else {}
            r = detail_breakdown(ad, cv)
            if r[3] > r[2]:          # 못 읽은 줄이 더 많으면 첫 줄의 '모양'만 남김 (값 대신 형식: 숫자 n · id · P/M · 글자 s)
                first = next((row for rows in ad.values() for row in rows), [])
                fmt = ["P/M" if c.strip() in ("P", "M") else "n" if c.strip().replace(".", "").isdigit()
                       else "id" if "-" in c else "s" for c in first]
                diagnostics.append(f"모양 AD_DETAIL 열 {len(first)}개 = {','.join(fmt)}")
            return r
        got = soft("시간대 · 기기 상세 보고서", from_detail)
        if got:
            h, dv, ok, bad = got
            diagnostics.append(f"모양 나눔 상세 보고서 줄 {ok} · 못 읽음 {bad}")
            # 칸을 바로 읽었는지 스스로 확인: 보고서에서 센 클릭 합 ÷ 같은 기간 실제 클릭 합 (1 근처여야 맞음)
            days = {(until_date - dt.timedelta(days=i)).isoformat() for i in range(DETAIL_DAYS)}
            real = sum(to_num(d.get("clk")) for d in daily if d.get("date") in days)
            got_clk = sum(to_num(v.get("clkCnt")) for v in dv.values())
            if real > 0:
                ratio = got_clk / real
                diagnostics.append(f"모양 상세 보고서 클릭 맞춤 {ratio:.2f}")
                if not 0.8 <= ratio <= 1.25:      # 칸을 잘못 읽은 것, 틀린 숫자로 판단하지 않게 버림
                    h, dv = {}, {}
            if h:
                # 1시간 감지가 '평소 이 시간까지 광고비 · 클릭'을 재는 데 씀 (그쪽의 /stats 시간대 나눔도 비어서, 아침 리포트가 넘겨줌)
                ran = [x for x in daily if x.get("date") in days and (x.get("cost") or x.get("clk"))]
                out["hourlyRaw"] = {"days": DETAIL_DAYS, "until": until_date.isoformat(),
                                    "runDays": len(ran), "offWeekdays": off_weekdays([x for x in daily if x.get("date") in days]),      # 광고가 나간 날 수 · 2주 내내 쉰 요일
                                    "hour": {k: {"salesAmt": round(v.get("salesAmt", 0)), "clkCnt": round(v.get("clkCnt", 0))} for k, v in h.items()}}
                rt = soft("노출 시간표", lambda: run_times(_detail_index(api, cid, until_date), camp_name,
                                                      {c["nccCampaignId"]: to_num(c.get("dailyBudget")) for c in campaigns or [] if c.get("useDailyBudget")}))
                if rt:
                    out["runTimes"] = rt
                start = soft("어제 처음 나간 시간", lambda: last_start(_detail_index(api, cid, until_date), until_date.isoformat()))
                if start is not None:
                    out["hourlyRaw"]["lastStart"] = start
                off = soft("꺼 둔 시간", lambda: off_hours(_detail_index(api, cid, until_date)))
                if off:
                    out["offHours"] = off
                    out["hourlyRaw"]["off"] = off      # 1시간 감시도 '평소'에서 뺌
            if h and not breakdown.get("hour"):
                breakdown["hour"] = breakdown_rows(scaled(h), s, "hour")
            if dv and not breakdown.get("device"):
                breakdown["device"] = breakdown_rows(scaled(dv), s, "device")
    out["breakdown"] = breakdown
    # 시간대 · 기기 나눔이 비었으면 네이버가 준 모양을 남김 (키 이름 · 구분값 형식만, 숫자 값은 _keys 가 형식으로 바꿈)
    if camp_name and (not breakdown.get("hour") or not breakdown.get("device")):
        for bdk in ("hh24", "pcMblTp"):
            if bdk in NaverAds.unsupported_breakdowns:
                # 이번 실행에서 이미 네이버가 거절한 나눔(400), 다시 물으면 매일 모든 고객에 '모양 실패' 줄만 남음 (12-21)
                diagnostics.append(f"모양 나눔 {bdk}: 네이버가 이 나눔 조회를 받지 않음, 상세 보고서로 대신 (보고서가 늦으면 이번엔 빔)")
                continue
            first = soft(f"{bdk} 모양", lambda bdk=bdk: api.breakdown_shape(cid, list(camp_name), since, until, bdk)) or []
            diagnostics.append(f"모양 나눔 {bdk} 첫줄={_keys(first[0]) if first else '없음'}")
    # 키워드마다 클릭이 많은 기기, 입찰가 예상치(네이버 추정)를 그 기기 기준으로 물어봄 (PC 손님이 많은 키워드를 휴대폰 기준으로 재지 않게)
    top_kw = [it for it in sorted(result["items"], key=lambda i: -i.cost) if it.level == "keyword" and it.bid > 0][:100]
    if top_kw:
        kdev = soft("키워드 기기 분석", lambda: api.stats_breakdown_by_id(cid, [i.id for i in top_kw], since, until, "pcMblTp")) or {}
        if not kdev:          # /stats 나눔이 비면 상세 보고서로
            kdev = (soft("키워드 기기 상세 보고서", lambda: _detail_index(api, cid, until_date)) or {}).get("kwdev") or {}
        for it in top_kw:
            rows = kdev.get(it.id) or {}
            pc = sum(to_num(v.get("clkCnt")) for k, v in rows.items() if str(k).upper() in ("P", "PC"))
            mo = sum(to_num(v.get("clkCnt")) for k, v in rows.items() if str(k).upper() in ("M", "MO", "MOBILE"))
            if pc + mo > 0:
                it.extra["device"] = "PC" if pc > mo else "MOBILE"
    if profit_mode:
        for k in ("device", "weekday", "hour"):
            if breakdown.get(k):
                insights += soft("기기 · 요일 · 시간대 제안", lambda: segment_insights(hour_blocks(live_hours(breakdown[k], out.get("offHours")), s), "hourblock", s) if k == "hour"
                                 else segment_insights(breakdown[k], k, s)) or []
        # 요일 · 시간대 입찰 가중치 배분안 (자동 적용은 네이버 요일·시간 설정 모양을 실제 계정에서 확인한 뒤, 지금은 추천)
        plan = {}
        for x in insights:
            if x.get("type") in ("weekday", "hour", "hourblock") and isinstance(x.get("weights"), dict):
                plan.setdefault("hour" if x["type"] == "hourblock" else x["type"], {}).update(x["weights"])
        if plan:
            out["schedulePlan"] = plan

    # 추천 입찰가: 감액·증액 키워드마다 구체적인 금액
    soft("추천 입찰가", lambda: suggest_bids(api, cid, result["items"], s))

    # 쇼핑 상품별
    if product_items:
        def products():
            pst = api.stats(cid, [p.id for p in product_items], since, until)
            items = [it for it in (_fill(p, pst.get(p.id)) for p in product_items) if _has_activity(it)]
            if conv is not None:
                conv.apply_items(items)
            if lag_info and lag_info["factor"] > 1:      # 키워드·캠페인과 같은 보정 (최근 며칠 늦게 잡히는 전환)
                for it in items:
                    it.sales *= lag_info["factor"]
                    it.conv *= lag_info["factor"]
            for it in items:
                evaluate(it, s)
            if not profit_mode:
                judge_efficiency(items, s)
            else:   # 키워드와 같은 통계 보정, 클릭 몇 번에 우연히 안 팔린 상품을 '중단 검토'로 보지 않게 (자동 운영이 끄는 근거)
                shrink_and_judge(items, s)
            if margin_guess(s, result["mode"]):
                margin_proof(items, s)
            items.sort(key=lambda it: it.cost, reverse=True)
            return items
        prods = soft("쇼핑 상품 분석", products) or []
        out["shoppingProducts"] = [p.to_dict() for p in prods[:200]]
        losers = [p for p in prods if p.verdict == "중단 검토"]
        if losers:
            insights.append({"type": "shopping", "title": f"손해 보는 쇼핑 상품 {len(losers)}개",
                             "detail": f"광고비 {won(sum(p.cost for p in losers))} · 예) "
                                       + ", ".join(p.name for p in losers[:3])})

    # 광고 문구
    if text_ads:
        def copy():
            ast = api.stats(cid, [a["adId"] for a in text_ads], since, until)
            for a in text_ads:
                a["imp"] = to_num((ast.get(a["adId"]) or {}).get("impCnt"))
                a["clk"] = to_num((ast.get(a["adId"]) or {}).get("clkCnt"))
                a["conv"] = to_num((ast.get(a["adId"]) or {}).get("ccnt"))
                a["sales"] = to_num((ast.get(a["adId"]) or {}).get("convAmt"))
            cands = low_ctr_ads(text_ads, limit=None)      # 자르기는 막힌 그룹을 뒤로 보낸 다음에 (copy_targets)
            # 순위를 감안한 판단: 문구 하나뿐인 그룹은 계정 평균과 비교해 순위 낮은 그룹만 걸렸음 → 순위 탓이면 빼고,
            # 순위를 감안해도 덜 눌리는 그룹(문구가 검색어와 안 맞음)은 그 그룹의 대표 문구를 넣음 (optimize.weak_groups)
            from optimize import ctr_curve, weak_groups
            weak = soft("문구 · 연관성 약한 광고그룹", lambda: weak_groups(result["items"])) or {}
            curve_ok = bool(soft("순위별 클릭률", lambda: ctr_curve(result["items"])))
            out["adProfile"] = soft("광고 문구 분포", lambda: ad_profile(text_ads, len(weak), curve_ok)) or ""
            n_ads: dict[str, int] = {}
            for a in text_ads:
                n_ads[a.get("adgroupId", "")] = n_ads.get(a.get("adgroupId", ""), 0) + 1
            if curve_ok:     # 순위별 보통 클릭률을 알 때만 '순위 탓' 문구를 뺌 (모르면 예전 기준 그대로)
                cands = [c for c in cands if n_ads.get(c.get("adgroupId", ""), 0) > 1 or c.get("adgroupId") in weak]
                have = {c.get("adgroupId") for c in cands}
                for gid in sorted(weak, key=lambda g: -sum(to_num(a["imp"]) for a in text_ads if a.get("adgroupId") == g)):
                    grp = [a for a in text_ads if a.get("adgroupId") == gid and a.get("imp", 0) > 0]
                    if gid in have or not grp:
                        continue
                    a = max(grp, key=lambda x: x["imp"])
                    ctr = a["clk"] / a["imp"] if a["imp"] else 0
                    cands.append({**a, "ctr": round(ctr, 4), "groupCtr": round(ctr, 4), "weak": True, "sure": True})
            cands = copy_targets(cands, lambda c: slots_full(c.get("slots"), c.get("rsa")), n_ads, s.rest_copy)
            # 문구를 더 잘 쓰게: 그 광고그룹에서 클릭이 많은 키워드(제목에 넣으면 품질지수↑)와 이 계정에서 잘 눌린 문구.
            # 순위에 비해 덜 눌리는 키워드가 있으면 그 키워드를 먼저 (문구에 그 말이 없어 안 눌리는 경우가 많음)
            kws: dict[str, list] = {}
            for it in result["items"]:
                if it.level == "keyword" and it.adgroup_id:
                    kws.setdefault(it.adgroup_id, []).append(it)
            for c in cands:
                top = [i.name for i in sorted(kws.get(c.get("adgroupId", ""), []), key=lambda i: -i.clk)]
                low = weak.get(c.get("adgroupId", ""), [])
                c["keywords"] = (low + [n for n in top if n not in low])[:3]
                c["used"], c["tried"] = known_heads(c, text_ads, s.tried_copy)
            winners = winning_ads(text_ads)
            # AI 새 문구는 확장 운영이 켜진 업체만 (직접 운영하지 않는 업체는 아무도 쓰지 않아 AI 비용만 나감, 사용자 결정 12-12)
            sugg = suggest_ad_copy([c for c in cands if not slots_full(c.get("slots"), c.get("rsa"))], winners) if use_ai and creative_ai else {}
            per_group: dict[str, int] = {}
            for a in text_ads:
                per_group[a.get("adgroupId", "")] = per_group.get(a.get("adgroupId", ""), 0) + 1
            return [{k: c.get(k, "") for k in ("adId", "adgroupId", "campaign", "adgroup", "headline", "description", "ctr", "groupCtr")}
                    | ({"why": "순위를 감안해도 이 광고그룹 키워드가 덜 눌림: " + ", ".join(weak.get(c.get("adgroupId", ""), [])[:3])} if c.get("weak") else {})
                    | {"suggestions": sugg.get(c["adId"], []), "groupAds": per_group.get(c.get("adgroupId", ""), 0),
                       "slotsFull": slots_full(c.get("slots"), c.get("rsa")), "sure": bool(c.get("sure"))}
                    for c in cands]
        ad_copy = soft("광고 문구 분석", copy) or []
        if ad_copy:
            out["adCopy"] = ad_copy
            low = [a for a in ad_copy if a.get("sure")]
            insights.append({"type": "adcopy", "title": f"클릭률이 낮은 광고 문구 {len(low)}개",
                             "detail": "다른 광고보다 확실히 덜 눌립니다. 새 문구 제안을 확인해보세요."} if low else
                            {"type": "adcopy", "title": f"새 문구를 시험해 볼 광고 {len(ad_copy)}개",
                             "detail": "덜 눌리는 편이지만 아직 노출이 적어 우연일 수 있습니다. 지금 문구는 그대로 두고 새 문구를 함께 띄워 비교해 보세요."})

    # 검색어 → 제외 키워드 후보 (어제·그제 검색어 보고서)
    terms: list[dict] = []

    def negatives():
        days = [(until_date - dt.timedelta(days=b)).isoformat() for b in range(SEARCH_TERM_DAYS)]
        raw = 0
        for rows in api.stat_reports(cid, "EXPKEYWORD", days).values():
            raw += len(rows)
            terms.extend(parse_search_terms(rows))
        if not terms:            # 빈 것(플레이스만 하는 곳 · 멈춘 곳은 정상)과 못 읽은 것(고쳐야 할 일)을 나눠 적음
            diagnostics.append(f"검색어 보고서 {raw}줄을 받았지만 형식을 읽지 못함" if raw else "검색어 보고서에 줄이 없음 (플레이스만 하거나 광고가 멈춘 계정은 정상)")
        items = [it.to_dict() for it in result["items"]]
        return negative_candidates(terms, items, group_names, s, by_result=result["mode"] != "efficiency")
    neg = soft("검색어 분석", lambda: [n for n in negatives() or [] if n.get("kind") != "review" or not is_own(n["term"], own)]) or []
    # AI 가 검색어 '뜻'을 읽어 사려는 사람이 아닌 것(정보 탐색 · 다른 뜻)을 찾음, 정해진 단어 목록으로는 못 잡는 것.
    # 제외 키워드 후보에 '사람이 확인'(kind=ai)으로만 올리고 자동 등록하지 않음. 새 키워드 후보에서는 뺌.
    ai_flag: dict[str, dict] = {}
    if terms and use_ai:
        def intents():
            spent: dict[str, float] = {}
            for x in terms:
                spent[x["term"]] = spent.get(x["term"], 0) + x["cost"]
            already = {n["term"] for n in neg}
            cands = [k for k, v in sorted(spent.items(), key=lambda kv: -kv[1]) if v > 0 and k not in already]
            kws = [it.name for it in sorted(result["items"], key=lambda i: -i.cost) if it.level == "keyword"]
            return classify_search_terms(cands, kws, brand, **({"site": site} if site else {}))
        # 내 가게 이름을 검색한 손님은 막지 않음. 이 확인이 실패하면 후보를 내지 않음 (잘못 막는 쪽이 더 큰 손해)
        ai_flag = soft("검색어 뜻 분석", lambda: {k: v for k, v in (intents() or {}).items() if not is_own(k, own)}) or {}
        if ai_flag:
            acc: dict[tuple[str, str], list[float]] = {}
            for x in terms:
                if x["term"] in ai_flag:
                    a = acc.setdefault((x["adgroup"], x["term"]), [0.0, 0.0])
                    a[0] += x["cost"]; a[1] += x["clk"]
            for (gid, term), (cost, clk) in sorted(acc.items(), key=lambda kv: -kv[1][0]):
                if clk <= 0:
                    continue
                camp, gname = group_names.get(gid, ("", ""))
                f = ai_flag[term]
                neg.append({"term": term, "campaign": camp, "adgroup": gname, "adgroupId": gid,
                            "cost": round(cost * (1.1 if s.vat else 1)), "clk": round(clk), "kind": "ai",
                            "reason": f"AI 판단: {'정보만 찾는 검색어' if f['intent'] == 'info' else '광고주 상품과 다른 뜻'}"
                                      f" ({f['why']}), 사람이 확인"})
    if terms:
        pos = soft("새 키워드 후보", lambda: positive_candidates(terms, [it.to_dict() for it in result["items"]], group_names, lenient=result["mode"] == "efficiency")) or []
        blocked_terms = {n["term"] for n in neg}
        pos = [{**p, "costDays": SEARCH_TERM_DAYS} for p in pos if p["term"] not in ai_flag and p["term"] not in blocked_terms]   # 제외 후보와 겹치지 않게   # cost 는 최근 며칠치, 하루 광고비 어림에 씀
        if pos:
            out["positiveKeywords"] = pos
            insights.append({"type": "expand", "title": f"새 키워드로 등록해볼 검색어 {len(pos)}개",
                             "detail": "잘 되는 광고그룹에서 클릭이 잘 나는데 아직 키워드로 등록하지 않은 검색어입니다. "
                                       f"예) {', '.join(p['term'] for p in pos[:3])}"})
    # 확장 검색 · AI 확장이 켜진 광고그룹이 등록 안 한 검색어에 쓰는 돈, 사람 마케터가 꼭 보는 새는 곳
    if terms and exp_groups:
        ex = soft("확장 검색 점검", lambda: expansion_audit(terms, result["items"], exp_groups, group_names, s,
                                                             bad={n["term"] for n in neg} | set(ai_flag)))
        if ex:
            out["expansion"] = ex
            insights.append({"type": "structure", "title": ex["title"], "detail": ex["detail"]})
    # 노출 점유율, 잘 되는 키워드가 실제 검색의 몇 %에만 보이는지 (입찰가 · 예산에 막혀 놓치는 손님)
    reach = soft("노출 점유율", lambda: impression_share(api, cid, result["items"], max(1, (until_date - dt.date.fromisoformat(since)).days + 1
                                                                                         - halted_count(daily, since, until_date.isoformat()))))
    if reach:
        out["reach"] = reach
        insights.append({"type": "reach", "title": f"검색의 일부에만 보이는 잘 되는 키워드 {len(reach)}개",
                         "detail": " / ".join(f"'{r['name']}' 월 검색 {r['monthly']:,}회 중 약 {r['share']:.0%}에만 노출" for r in reach[:3])
                                   + ", 입찰가(순위)나 예산에 막혀 손님을 놓치고 있습니다."})
    # AI 새 키워드 발굴, 잘 되는 광고그룹마다 AI 가 제안 → 네이버 키워드 도구로 월간 검색수 확인된 것만 → 새 키워드 후보 뒤에 붙임
    # (자동 운영은 기존 규칙대로 3주 시험 · 안 팔리면 끔 · 동시에 15개까지)
    if use_ai and creative_ai:            # 새 키워드는 확장 운영만 등록하므로, 켜진 업체만 AI 로 찾음
        ai_kw = soft("AI 키워드 발굴", lambda: ai_keywords(api, cid, result["items"], text_ads, brand, ai_flag, lenient=result["mode"] == "efficiency")) or []
        if ai_kw:
            out["aiKeywords"] = ai_kw
            have = {p["term"] for p in out.get("positiveKeywords", [])}
            out["positiveKeywords"] = out.get("positiveKeywords", []) + [k for k in ai_kw if k["term"] not in have]
            insights.append({"type": "expand", "title": f"AI 가 찾은 새 키워드 {len(ai_kw)}개",
                             "detail": "잘 되는 광고그룹의 상품을 살 사람이 검색할 만한 말을 AI 가 제안하고, 네이버 키워드 도구로 "
                                       f"검색수를 확인한 것만 골랐습니다. 예) {', '.join(k['term'] + f'(월 {k['monthly']:,}회)' for k in ai_kw[:3])}"})
    if out.get("positiveKeywords"):
        soft("새 키워드 시작 입찰가", lambda: start_bids(api, cid, out["positiveKeywords"]))
    # 시험 키워드는 확장 운영 업체에만 있으므로 그 업체만 조회
    p3_stat: dict = {}
    p3 = soft("3위 예상 입찰가", lambda: pos3_bids(api, cid, result["items"], p3_stat)) if use_ai and creative_ai else None
    if p3_stat:
        out["pos3Stat"] = p3_stat
    if p3:
        out["pos3Bids"] = p3
    if neg:
        out["negativeKeywords"] = neg
        only_ai = all(n.get("kind") == "ai" for n in neg)
        insights.append({"type": "negative", "title": f"제외 키워드 후보 {len(neg)}개",
                         "detail": f"살 사람이 아닐 {'수 있는' if only_ai else '가능성이 큰'} 검색어로 {won(sum(n['cost'] for n in neg))}이 나갔습니다. "
                                   f"예) {', '.join(n['term'] for n in neg[:3])}"})
    # 광고 문구 A/B (같은 그룹 문구끼리 클릭률 비교)
    if text_ads and all("imp" in a for a in text_ads):
        tests = soft("문구 승패", lambda: ab_tests(text_ads, until_date, ab_windows(text_ads, until_date, lambda ids, start: api.stats(cid, ids, start, until)),
                                                   fetch_week=lambda ids, a, b: api.stats(cid, ids, a, b)))
        if tests:
            out["adTests"] = tests
            insights.append({"type": "adcopy", "title": f"확실히 덜 눌리는 문구 {len(tests)}개",
                             "detail": "같은 광고그룹의 다른 문구보다 클릭률이 낮다는 것이 통계적으로 확실합니다(95%). "
                                       "진 문구를 끄고 새 문구를 시험해보세요."})

    # 클릭률 진단: 순위 탓인가, 문구 · 키워드 연관성 탓인가
    from optimize import ctr_diagnosis
    cd = soft("클릭률 진단", lambda: ctr_diagnosis(result["items"]))
    if cd and text_ads:
        # 덜 눌리는 키워드가 그 광고그룹 문구(제목 · 설명) 어디에도 없으면 그게 가장 흔한 원인 (네이버는 검색어와 같은 말을 굵게 보여 줌)
        from optimize import _squash
        by_g: dict[str, list[dict]] = {}
        for a in text_ads:
            by_g.setdefault(a.get("adgroupId", ""), []).append(a)
        gid_of = {it.id: it.adgroup_id for it in result["items"]}
        for x in cd["low"]:
            ads = by_g.get(gid_of.get(x["id"], ""), [])
            kw = _squash(x["name"])
            if ads and kw and not any(kw in _squash(a.get("headline", "")) or kw in _squash(a.get("description", ""))
                                      or "{keyword" in str(a.get("headline", "")).lower() for a in ads):
                x["fix"] = "문구에 이 키워드가 없음, 제목에 넣기"
    if cd:
        out["ctrDiag"] = cd
        if cd["low"]:
            insights.append({"type": "ctr", "title": f"순위에 비해 덜 눌리는 키워드 {len(cd['low'])}개",
                             "detail": "같은 순위의 다른 키워드보다 확실히 덜 눌립니다. 입찰가를 올려도 잘 안 눌리니, "
                                       "광고 문구에 이 키워드를 넣거나 더 맞는 광고그룹으로 옮기는 것이 먼저입니다: "
                                       + ", ".join(x["name"] for x in cd["low"][:3])})

    # 품질지수
    lq = soft("품질 점수", lambda: low_quality(result["items"], text_ads))
    if lq:
        out["lowQuality"] = lq
        insights.append({"type": "quality", "title": f"네이버 품질 점수가 낮은 키워드 {len(lq)}개",
                         "detail": "네이버가 검색어와 광고가 덜 맞거나 덜 눌릴 것으로 보는 키워드입니다(10점 중 3점 이하). "
                                   + " / ".join(f"{q['name']}: {q['fix']}" for q in lq[:2])
                                   + f" (낮은 키워드 광고비 합계 {won(sum(q['cost'] for q in lq))})"})

    # 이익이 가장 큰 입찰가 (네이버 입찰가별 예상 성과)
    # 문의 기준(leads) 계정도 입찰가 최적화, 클릭 1번의 값 = 그 키워드의 문의율 × 계정 평균 문의당 비용(가상의 문의 가치)
    mark_brand(result["items"], brand, s.brand_terms)
    amb = ambiguous_brand(result["items"], brand, s.brand_terms)
    if amb:
        insights.append(amb)
        out["brandAmbiguous"] = True
    if profit_mode or result["mode"] == "leads":
        soft("입찰가 최적화", lambda: optimize_bids(api, cid, result["items"], s, diagnostics, leads=result["mode"] == "leads"))
    elif result["mode"] == "efficiency":
        from optimize import efficiency_bids
        soft("가성비 입찰가", lambda: efficiency_bids(api, cid, result["items"], s, diagnostics))
        if p3:
            p3_stat["eased"] = soft("비싼 자리 낮추기", lambda: ease_top(result["items"], p3, s)) or 0
    # 순위별 예상표: '1위가 좋은가'를 전환 · 클릭률로 답함 (입찰가는 바꾸지 않음)
    from optimize import rank_table
    rt = soft("순위별 예상표", lambda: rank_table(api, cid, result["items"], s, diagnostics, has_conv=result["mode"] != "efficiency"))
    if rt:
        out["rankTable"] = rt

    # 예산 소진
    if campaigns:
        week = None

        def budget():
            ids = [c["nccCampaignId"] for c in campaigns if c.get("useDailyBudget")]
            if not ids:
                return []
            day = until_date.isoformat()
            hourly = api.stats_breakdown_by_id(cid, ids, day, day, "hh24")
            if not hourly:    # /stats 나눔이 비면 그날 상세 보고서의 캠페인 · 시간 칸으로
                ch = (_detail_index(api, cid, until_date).get("camphour") or {}).get(day) or {}
                hourly = {k: v for k, v in ch.items() if k in ids}
            ycost = {k: to_num(v.get("salesAmt"))        # 하루 예산과 같은 기준(부가세 빼고)으로 비교
                     for k, v in api.stats(cid, ids, day, day).items()}
            wk = (until_date - dt.timedelta(days=BUDGET_WEEK - 1)).isoformat()
            nonlocal week
            week = {k: to_num(v.get("salesAmt")) / BUDGET_WEEK for k, v in api.stats(cid, ids, wk, day).items()}
            verdicts = {c.id: c.verdict for c in (camp_items or [])}
            past = {k: v for k, v in (_detail_index(api, cid, until_date).get("camphour") or {}).items() if k < day}
            return budget_exhaustion(campaigns, hourly, ycost, verdicts, week, result["mode"], past)
        b = soft("예산 소진 확인", budget) or []
        if b:
            out["budgetLimited"] = b
            insights += [{"type": "budget", "title": x["title"], "detail": x["detail"]} for x in b]
            from optimize import budget_shift
            days_n = (dt.date.fromisoformat(until) - dt.date.fromisoformat(since)).days + 1
            sh = soft("예산 옮기기", lambda: budget_shift(b, camp_items or [], campaigns, days_n, result["mode"], week))
            if sh:
                out["budgetShift"] = sh
                insights[:0] = [{"type": "budget", "title": x["title"], "detail": x["detail"]} for x in sh]

    # 시장 달력, 작년 같은 때(이 계정)의 다음 2주 수요 · 다가오는 공휴일 · 기념일 (홈페이지 자동 운영이 늘리는 한도에 씀)
    if today and camp_name:
        from calendar_kr import season_signal
        sea = soft("시장 달력", lambda: season_signal(api, cid, list(camp_name), today))
        if sea:
            out["season"] = sea
            for t in ([sea["advice"]] if sea.get("advice") else []) + (sea.get("eventAdvice") or []):
                insights.append({"type": "budget", "title": "시장 달력", "detail": t})

    # 계정 구조 (중복 키워드 · 문구 하나뿐 · 예산 없음 · 너무 큰 광고그룹)
    struct = soft("계정 구조 점검", lambda: structure_audit(result["items"], text_ads, campaigns or [])) or []
    ext_info: dict = {}
    struct += soft("확장소재 점검", lambda: extension_audit(api, cid, result["items"], ext_info, place_groups or set())) or []
    out["extProfile"] = ext_info.get("profile", "")
    if ext_info.get("placeOnly"):
        out["extPlaceOnly"] = True
    from optimize import extension_effect
    eff = soft("확장소재 효과", lambda: extension_effect(api, cid, ext_info.get("added") or {}, until_date))
    if eff:
        out["extEffect"] = eff
    shapes = soft("설정 모양 확인", lambda: shape_probe(api, cid, result["items"])) or []
    diagnostics.extend(shapes)
    struct += soft("업체명 키워드 점검", lambda: brand_audit(list(result["items"]) + list(silent or []), brand,
                                                               " ".join([*camp_name.values(), *(a.get("adgroup") or "" for a in text_ads), *(str(a.get(k) or "") for a in text_ads for k in ("headline", "description"))]), site=shop)) or []
    bk = next((x["brand"] for x in struct if x.get("brand")), "")
    if bk and not any(is_own(p["term"], [bk]) for p in out.get("positiveKeywords") or []):      # 손님이 이미 검색한 이름이 새 키워드 후보에 있으면 그쪽 버튼으로
        got = soft("업체명 키워드 준비", lambda: brand_keyword(api, cid, result["items"], bk))
        if got:
            out["brandKeyword"] = got
    struct = [*(soft("검수 안내", lambda: review_audit(blocked or [])) or []), *(soft("품절 안내", lambda: unlinked_audit(unlinked or [])) or []), *struct]      # 노출 자체가 안 되는 문제가 가장 급함
    struct += soft("노출 0 점검", lambda: silent_audit(silent or [])) or []
    struct += soft("경쟁 변화", lambda: competition_alert(result["items"])) or []
    # 홍보문구 · 추가제목 · 추가설명 중 하나라도 빠진 큰 그룹 모두. 예전엔 확장소재가 0 · 1종류인 그룹만 봐서, 이미지 + 서브링크만 있는 그룹은 영영 빠졌음.
    # 문구를 읽을 수 있는 그룹만 고른 뒤 자르기 (파워링크가 아닌 그룹이 자리를 차지하지 않게)
    readable = {a.get("adgroup") for a in text_ads}
    # 못 다는 곳은 맨 뒤로 (큰 그룹 3곳이 막혀 있으면 뒤의 그룹이 영영 차례를 못 받았음, 12-28)
    gid: dict[str, set] = {}
    for it in result["items"]:
        if it.adgroup and getattr(it, "adgroup_id", ""):
            gid.setdefault(it.adgroup, set()).add(it.adgroup_id)
    ext_groups = soft("홍보문구 쓸 그룹", lambda: ext_targets(ext_info.get("missing", {}), readable, gid, s.rest_ext, EXT_IDEA_GROUPS)) or []
    if use_ai and creative_ai and ext_groups:   # 홍보 문구(확장소재)도 확장 운영이 켜진 업체만
        def ext():
            brief = []
            for name in ext_groups:
                ad = next((a for a in text_ads if a.get("adgroup") == name), None)
                kws = [it.name for it in result["items"] if it.level == "keyword" and it.adgroup == name][:8]
                if ad:
                    brief.append({"adgroup": name, "headline": ad.get("headline", ""), "description": ad.get("description", ""), "keywords": kws, "missing": ext_info["missing"][name],
                                  **({"headlines": ad["headlines"][:15], "descriptions": ad.get("descriptions", [])[:4]} if ad.get("headlines") else {})})
            return extension_ideas(brief)
        ideas = soft("AI 확장소재 문구", ext) or []
        # 홈페이지가 홍보문구를 바로 등록할 수 있게 광고그룹 번호를 붙임 (이름이 같은 그룹이 여럿이면 붙이지 않음, 엉뚱한 그룹에 달지 않게)
        for x in ideas:
            ids = gid.get(x["adgroup"]) or set()
            if len(ids) == 1:
                x["adgroupId"] = next(iter(ids))
        if ideas:
            out["extensionIdeas"] = ideas
    if struct:
        out["structure"] = struct
        insights += struct

    # 효과 검증 실험
    if s.experiment:
        exp = assign_experiment(result["items"], cid)
        if exp:
            out["experiment"] = exp
            # 리포트 표는 300줄로 잘리므로 대조군 목록은 따로 전부 보냄 (홈페이지가 그 광고그룹 · 캠페인도 지킴)
            out["experimentControl"] = [{"id": it.id, "adgroupId": it.adgroup_id, "campaignId": it.campaign_id}
                                        for it in result["items"] if it.extra.get("experiment") == "control"]

    # 전환 추적 없는 계정: 최소 클릭 기준별 판정이 다음 2주에도 맞았는지 실제 숫자로 (매일, 업체당 네이버 호출 몇 번)
    periods = None
    if today and result.get("mode") == "efficiency":
        from optimize import eff_backtest
        periods = soft("과거 성과 받기", lambda: fetch_periods(api, cid, result["items"], today))
        eb = soft("효율 판단 검증", lambda: eff_backtest(result["items"], s, periods)) if periods else None
        if eb:
            out["effBacktest"] = eb
    # 과거 데이터 검증 (주 1회)
    if do_backtest and today:
        if periods is None:
            periods = soft("과거 성과 받기", lambda: fetch_periods(api, cid, result["items"], today))   # 한 번 받아 둘이 함께 씀
        bt = soft("과거 데이터 검증", lambda: backtest(api, cid, result["items"], s, today, stats=periods))
        if bt:
            out["backtest"] = bt
        sim = soft("과거 데이터 시뮬레이션", lambda: sim_tune(api, cid, result["items"], s, today, stats=periods) if periods else None)
        if sim:
            out["simTune"] = sim
    return out


def _keys(v, depth=0) -> str:
    """값은 빼고 구조(키 이름)만, 운영사 점검 메모용."""
    if isinstance(v, str) and v[:1] in "{[":
        try:
            v = json.loads(v)
        except ValueError:
            return "str"
    if isinstance(v, dict) and depth < 4:
        return "{" + ",".join(f"{k}:{_keys(x, depth + 1)}" for k, x in sorted(v.items())[:12]) + "}"
    if isinstance(v, list):
        return "[" + (_keys(v[0], depth + 1) if v else "") + "]"
    return type(v).__name__


def shape_probe(api, cid, items) -> list[str]:
    """시간대 입찰 가중치 · 확장소재를 자동으로 바꾸려면 네이버가 주는 정확한 모양이 필요한데 공개 명세에 없음.
    광고비가 가장 큰 광고그룹 하나에서 그 모양(키 이름만, 값 없음)을 읽어 운영사 점검 메모에 남김."""
    cost: dict[str, float] = {}
    for it in items:
        if it.adgroup_id and it.adgroup_id.startswith("grp-"):
            cost[it.adgroup_id] = cost.get(it.adgroup_id, 0) + it.cost
    if not cost:
        return []
    gid = max(cost, key=cost.get)
    out = []
    for t in api.get("/ncc/targets", cid, ownerId=gid, types="PC_MOBILE_TARGET") or []:
        if isinstance(t, dict) and t.get("targetTp") == "PC_MOBILE_TARGET":
            out.append(f"모양 PC_MOBILE_TARGET target={_keys(t.get('target'))}")
            break
    for t in api.get("/ncc/targets", cid, ownerId=gid, types="TIME_WEEKLY_TARGET") or []:
        if isinstance(t, dict) and t.get("targetTp") == "TIME_WEEKLY_TARGET":
            out.append(f"모양 TIME_WEEKLY_TARGET target={_keys(t.get('target'))}")
            break
    # 요일 · 시간 설정이 위 이름으로 안 나오는 계정이 있음, 종류를 거르지 않고 받아 '어떤 설정 종류가 있는지'(이름 · 키만) 남김
    try:
        if any("TIME_WEEKLY_TARGET" in x for x in out):
            raise StopIteration
        allt = api.get("/ncc/targets", cid, ownerId=gid) or []
        tps = sorted({str(t.get("targetTp")) for t in allt if isinstance(t, dict) and t.get("targetTp")})
        if tps:
            out.append(f"모양 설정 종류={','.join(tps)[:200]}")
        for t in allt:
            if isinstance(t, dict) and "TIME" in str(t.get("targetTp", "")).upper():
                tg = t.get("target")
                first = tg[0] if isinstance(tg, list) and tg else tg
                out.append(f"모양 {t.get('targetTp')} target={_keys(tg)} 첫칸={_keys(first) if isinstance(first, dict) else type(first).__name__}")
                break
    except (StopIteration, Exception):  # noqa: BLE001, 이미 찾았거나, 모양 확인은 실패해도 리포트는 계속
        pass
    seen = set()
    for e in api.ad_extensions(cid, gid) or []:
        tp = str((e or {}).get("type", ""))
        if tp and tp not in seen and tp in ("HEADLINE", "DESCRIPTION", "DESCRIPTION_EXTRA", "SUB_LINKS", "PROMOTION", "PHONE"):
            seen.add(tp)
            out.append(f"모양 확장소재 {tp} adExtension={_keys(e.get('adExtension'))}")
    # 쇼핑 상품 광고의 입찰가 자리, 홈페이지가 adAttr.bidAmt 로 바꾸는데 공개 예제에 없어 실제 모양을 남김 (읽기만)
    shop = max((it for it in items if it.level == "adgroup" and it.adgroup_id), key=lambda i: i.cost, default=None)
    if shop:
        for a in api.ads(cid, shop.adgroup_id) or []:
            if isinstance(a, dict) and a.get("adAttr") is not None:
                out.append(f"모양 쇼핑상품 type={a.get('type', '')} adAttr={_keys(a.get('adAttr'))}")
                break
    return out


REACH_TOP = 30            # 노출 점유율을 볼 키워드 수 (광고비 큰 순)
REACH_LOW = 0.3           # 월 검색의 이 비율 미만에만 보이면 '놓침'
REACH_TARGET = 0.5        # 올렸을 때 어림에 쓰는 목표 노출 비율
REACH_MIN_MONTHLY = 300   # 월 검색이 이보다 적으면 말하지 않음


def impression_share(api, cid, items, days: int) -> list[dict]:
    """판단이 '유지' · '증액'이고 클릭률이 그룹 평균 이상인 키워드 중, 네이버 월간 검색수 대비 노출이 30% 미만인 것.
    (노출 ÷ 일수 × 30 ÷ 월 검색수, 어림. 네이버 검색수는 지난 한 달 기준이라 계절이 바뀌면 흔들림)"""
    kws = sorted([i for i in items if i.level == "keyword" and i.imp > 0 and i.verdict in ("유지", "증액")],
                 key=lambda i: -i.cost)[:REACH_TOP]
    if not kws:
        return []
    g: dict[str, list[float]] = {}
    for i in items:
        if i.level == "keyword" and i.adgroup_id:
            a = g.setdefault(i.adgroup_id, [0.0, 0.0]); a[0] += i.imp; a[1] += i.clk
    vol: dict[str, float] = {}
    for n in range(0, len(kws), 5):
        for r in api.related_keywords(cid, [k.name for k in kws[n:n + 5]]):
            vol[str(r.get("relKeyword", "")).replace(" ", "").lower()] = to_num(r.get("monthlyPcQcCnt")) + to_num(r.get("monthlyMobileQcCnt"))
    out = []
    for k in kws:
        monthly = vol.get(k.name.replace(" ", "").lower(), 0)
        if monthly < REACH_MIN_MONTHLY:
            continue
        share = k.imp / days * 30 / monthly
        gi, gc = g.get(k.adgroup_id, [0, 0])
        ctr, gctr = (k.clk / k.imp if k.imp else 0), (gc / gi if gi else 0)
        if share < REACH_LOW and ctr >= gctr:
            more = (REACH_TARGET - share) * monthly / 30 * ctr          # 목표 노출까지 올렸을 때 하루 더 올 클릭 (어림)
            k.extra["reach"] = round(share, 3)
            out.append({"id": k.id, "name": k.name, "adgroup": k.adgroup, "monthly": round(monthly), "share": round(share, 3),
                        "ctr": round(ctr, 4), "rank": round(k.rank, 1), "clicksDay": round(more, 1)})
    return sorted(out, key=lambda r: -r["clicksDay"])[:10]


EXP_SHARE = 0.3            # 확장 검색 그룹 검색어 광고비 중 등록 안 한 말이 이만큼 넘으면
EXP_MIN_COST = 5000        # 그리고 최근 며칠 그 돈이 이만큼 넘으면 말함


def expansion_audit(terms: list[dict], items, exp_groups: set[str], group_names: dict, s, bad: set[str] = frozenset()) -> dict | None:
    """확장 검색 · AI 확장이 켜진 광고그룹에서, 등록하지 않은 검색어로 나간 돈이 크고 등록 키워드보다 효율이 나쁘면 알림.
    (등록 키워드와 같은 검색어 = 정확히 산 말, 나머지 = 네이버가 넓혀서 붙인 말)
    bad = 제외 후보 · AI 가 살 사람이 아니라고 본 말. 나머지를 '새는 돈'이라 하지 않음 (가게 이름 · 지역 맛집처럼 좋은 말이 많음)"""
    reg: dict[str, set[str]] = {}
    for it in items:
        if it.level == "keyword" and it.adgroup_id:
            reg.setdefault(it.adgroup_id, set()).add(it.name.replace(" ", "").lower())
    vat = 1.1 if s.vat else 1
    agg = {"in": [0.0, 0.0, 0.0], "out": [0.0, 0.0, 0.0]}      # 노출 · 클릭 · 비용
    by_term: dict[str, list[float]] = {}
    groups: set[str] = set()
    for t in terms:
        gid = t["adgroup"]
        if gid not in exp_groups:
            continue
        k = "in" if t["term"].replace(" ", "").lower() in reg.get(gid, set()) else "out"
        a = agg[k]
        a[0] += t["imp"]; a[1] += t["clk"]; a[2] += t["cost"] * vat
        if k == "out" and t["cost"] > 0:
            b = by_term.setdefault(t["term"], [0.0, 0.0])
            b[0] += t["cost"] * vat; b[1] += t["clk"]
            groups.add(gid)
    tot = agg["in"][2] + agg["out"][2]
    if tot <= 0 or agg["out"][2] < EXP_MIN_COST or agg["out"][2] / tot < EXP_SHARE:
        return None
    ctr = lambda a: a[1] / a[0] if a[0] else 0
    cpc = lambda a: a[2] / a[1] if a[1] else 0
    worse = []
    if agg["in"][1] > 0:
        if ctr(agg["out"]) < ctr(agg["in"]) * 0.7:
            worse.append(f"클릭률 {ctr(agg['out']):.1%} (등록 키워드 {ctr(agg['in']):.1%})")
        if cpc(agg["out"]) > cpc(agg["in"]) * 1.3:
            worse.append(f"클릭 1번 {won(cpc(agg['out']))} (등록 키워드 {won(cpc(agg['in']))})")
    if agg["in"][1] > 0 and not worse:
        return None                     # 넓힌 말도 등록 키워드만큼 잘 되면 그대로 둠
    top = sorted(by_term.items(), key=lambda kv: -kv[1][0])[:5]
    names = [group_names.get(g, ("", g))[1] for g in list(groups)[:3]]
    share = agg["out"][2] / tot
    waste = sorted(((k, v) for k, v in by_term.items() if k in bad), key=lambda kv: -kv[1][0])
    good = [k for k, _ in sorted(by_term.items(), key=lambda kv: -kv[1][0]) if k not in bad][:3]
    todo = (f"막을 말 예) {', '.join(k for k, _ in waste[:3])}. " if waste else "") + (
        f"많이 들어온 말 예) {', '.join(good)}. 우리 손님이 찾을 말이면 키워드로 등록해 입찰가를 따로 정하세요. " if good else "")
    return {"share": round(share, 3), "cost": round(agg["out"][2]), "wasteCost": round(sum(v[0] for _, v in waste)), "groups": len(groups),
            "terms": [{"term": k, "cost": round(v[0]), "clk": round(v[1])} for k, v in top],
            "title": f"확장 검색을 켠 광고그룹에서 광고비의 {share:.0%}가 등록 안 한 검색어로 나감",      # 계정 전체의 비율이 아님
            "detail": f"확장 검색 · AI 확장이 켜진 광고그룹({', '.join(names)}{' 등' if len(groups) > 3 else ''})에서 등록하지 않은 검색어로 "
                      f"{won(agg['out'][2])}이 나갔습니다" + (f", {', '.join(worse)}" if worse else "") + ". "
                      + todo + ("엉뚱한 말은 제외 키워드로 막고, 그래도 계속 들어오면 광고그룹 설정에서 확장 검색을 끄는 것을 검토하세요."
                                if waste else "엉뚱한 말이 보이면 그때 제외 키워드로 막으세요.")}


BRAND_RELEASE_CLICKS = 100   # 업체명이 든 키워드라도 클릭을 이만큼 받고 매출 · 문의가 0이면 보호하지 않음 (상호가 흔한 말 · 작품명일 때)


def ambiguous_brand(items, brand: str, terms: list | None) -> dict | None:
    """상호가 흔한 말 · 작품명과 겹치는지: 운영사가 업체명 키워드를 직접 지정하지 않았는데, 상호가 든 키워드가
    클릭을 많이 받고도 매출 · 문의가 거의 없으면, 다른 뜻으로 찾는 사람이 누르고 있을 가능성. 모든 업체에 똑같이 적용."""
    if terms is not None:
        return None
    b = "".join(ch for ch in str(brand or "").lower() if ch.isalnum())
    if len(b) < 2:
        return None
    hits = [it for it in items if it.level == "keyword" and b in it.name.replace(" ", "").lower()]
    clk = sum(it.clk for it in hits)
    sold = sum(1 for it in hits if it.real > 0 or it.sales > 0 or (it.extra.get("leads") or 0) > 0)
    cost = sum(it.cost for it in hits)
    if clk < 50 or sold > max(0, len(hits) // 4):
        return None
    return {"type": "brand", "title": "업체명이 흔한 말이거나 다른 뜻과 겹칠 수 있음",
            "detail": f"업체명이 든 키워드 {len(hits)}개가 클릭 {round(clk):,}번(광고비 {round(cost):,}원)을 받았는데 매출 · 문의가 거의 없습니다. "
                      "업체명을 다른 뜻(작품 · 노래 · 일반 단어)으로 찾는 사람이 누르고 있을 수 있습니다. 운영 콘솔의 '업체명 키워드'에 "
                      "진짜 상호 검색어(예: 상호 + 업종 · 지역)만 적어 주시면, 그것만 보호하고 나머지는 성과대로 판단합니다."}


def mark_brand(items, brand: str, terms: list | None = None) -> None:
    """업체명이 들어간 키워드 표시, 입찰가 최적화가 이미 1~2위 밖인 업체명 키워드를 더 내리지 않게.
    terms: 운영사가 직접 적은 업체명 키워드(있으면 그것만, [] 면 보호 안 함)."""
    from optimize import BRAND_SUFFIXES
    if terms is not None:
        cores = [t for t in terms if len(t) >= 2]
    else:
        b = "".join(ch for ch in str(brand or "").lower() if ch.isalnum())
        if len(b) < 2:
            return
        cores = [next((b[:-len(x)] for x in BRAND_SUFFIXES if b.endswith(x) and len(b) - len(x) >= 2), b)]
    if not cores:
        return
    for it in items:
        if it.clk >= BRAND_RELEASE_CLICKS and it.real <= 0 and it.sales <= 0 and not (it.extra.get("leads") or 0):
            continue
        if it.level == "keyword" and any(core in it.name.replace(" ", "").lower() for core in cores):
            it.extra["brand"] = True
            # 이미 1~2위 밖인 업체명 키워드의 '감액'(규칙 · 순위 줄이기)은 '유지'로, 내 이름 검색을 경쟁사에 내주지 않게
            if it.verdict == "감액" and it.rank and it.rank > 1.5:
                it.verdict = "유지"
                it.suggested_bid = 0
                it.action = "입찰가 유지 (업체명 키워드, 1위 지키기)"
                it.note = (it.note + " · " if it.note else "") + f"업체명 키워드라 평균 {it.rank:.1f}위에서 더 내리지 않음"


def device_setting(g: dict, campaign: str) -> dict:
    """광고그룹의 PC · 모바일 노출 설정, 입찰 비율(10~500%, 네이버 명세)과 노출 매체 대상(PC_MOBILE_TARGET, 있으면)."""
    pcw, mow = to_num(g.get("pcNetworkBidWeight")) or 100, to_num(g.get("mobileNetworkBidWeight")) or 100
    pc_on = mo_on = None
    for t in g.get("targets") or []:
        if isinstance(t, dict) and str(t.get("targetTp", "")).upper() == "PC_MOBILE_TARGET":
            tv = t.get("target")
            if isinstance(tv, str):
                try:
                    tv = json.loads(tv)
                except ValueError:
                    tv = None
            if isinstance(tv, dict):
                low = {str(k).lower(): v for k, v in tv.items()}
                pc_on = bool(low["pc"]) if "pc" in low else pc_on
                mo_on = bool(low["mobile"]) if "mobile" in low else mo_on
    return {"name": g.get("name", ""), "campaign": campaign, "pc": round(pcw), "mobile": round(mow),
            "pcOn": pc_on, "mobileOn": mo_on, "off": bool(g.get("userLock"))}


def device_summary(groups: list[dict]) -> dict:
    """계정 전체 PC · 모바일 노출 설정 요약, '모바일에도 나가나?'를 설정으로 답함 (실제 노출은 기기별 성과로)."""
    live = [g for g in groups if not g["off"]]
    mo_off = [g for g in live if g["mobileOn"] is False]
    pc_off = [g for g in live if g["pcOn"] is False]
    mo_low = [g for g in live if g["mobileOn"] is not False and g["mobile"] < 100]
    return {"groups": len(live), "mobileOff": len(mo_off), "pcOff": len(pc_off), "mobileLow": len(mo_low),
            "known": any(g["mobileOn"] is not None for g in live),
            "list": [{k: g[k] for k in ("name", "campaign", "pc", "mobile", "pcOn", "mobileOn")} for g in live[:30]]}


def landing_order(urls: list[str], by_group: list[tuple[str, str]], items) -> tuple[list[str], dict[str, list[str]]]:
    """광고 페이지를 그 페이지로 보내는 광고그룹의 광고비 큰 순으로 세우고, 페이지마다 광고비 큰 키워드 3개를 붙임
    (점검은 앞 몇 곳만 하므로, 돈이 가장 많이 가는 페이지가 빠지지 않게)."""
    gcost: dict[str, float] = {}
    gkw: dict[str, list] = {}
    for it in items:
        if it.level == "keyword" and it.adgroup_id:
            gcost[it.adgroup_id] = gcost.get(it.adgroup_id, 0) + it.cost
            gkw.setdefault(it.adgroup_id, []).append(it)
    ucost: dict[str, float] = {}
    kws: dict[str, list[str]] = {}
    for u, gid in by_group:
        ucost[u] = ucost.get(u, 0) + gcost.get(gid, 0)
        top = [i.name for i in sorted(gkw.get(gid, []), key=lambda i: -i.cost)[:3]]
        kws[u] = list(dict.fromkeys(kws.get(u, []) + top))[:5]
    order = sorted(dict.fromkeys(urls), key=lambda u: -ucost.get(u, 0))
    return order, kws


PAGE_MIN_CLICKS = 100      # 페이지 성적을 말하려면 그 페이지로 간 클릭이 이만큼은 있어야
PAGE_BAD_RATIO = 0.5       # 계정 평균 전환율의 이 비율 미만이면 '페이지가 판매를 막고 있음'


def landing_scores(by_group: list[tuple[str, str]], items) -> list[dict]:
    """광고 페이지별 성적: 그 페이지로 보내는 광고그룹의 광고비 · 클릭 · 전환을 모아, 계정 평균보다 전환율이 확실히 낮은 페이지를
    광고비 큰 순으로. 입찰가를 아무리 맞춰도 들어간 페이지에서 안 사면 소용없음, 고치면 판매가 늘 페이지."""
    g: dict[str, list[float]] = {}
    for it in items:
        if it.level == "keyword" and it.adgroup_id:
            a = g.setdefault(it.adgroup_id, [0.0, 0.0, 0.0])
            a[0] += it.cost; a[1] += it.clk; a[2] += it.conv
    pages: dict[str, list[float]] = {}
    seen: set[tuple[str, str]] = set()
    for u, gid in by_group:
        if (u, gid) in seen or gid not in g:
            continue
        seen.add((u, gid))
        p = pages.setdefault(u, [0.0, 0.0, 0.0])
        for i in range(3):
            p[i] += g[gid][i]
    tot_clk = sum(v[1] for v in g.values()); tot_conv = sum(v[2] for v in g.values())
    if tot_clk <= 0 or tot_conv <= 0:
        return []
    avg = tot_conv / tot_clk
    out = []
    for u, (cost, clk, conv) in pages.items():
        if clk >= PAGE_MIN_CLICKS and conv / clk < avg * PAGE_BAD_RATIO:
            out.append({"url": u, "cost": round(cost), "clk": round(clk), "conv": round(conv, 1),
                        "cvr": round(conv / clk, 4), "avgCvr": round(avg, 4)})
    return sorted(out, key=lambda x: -x["cost"])[:5]


def ai_keywords(api, cid, items, text_ads, brand, ai_flag, lenient: bool = False) -> list[dict]:
    """광고그룹마다 새 키워드 후보: 네이버 키워드 도구의 연관 검색어(실제 검색수 있음)를 AI 에 보여 주고
    그 그룹 상품을 살 사람의 말만 고르게 + AI 가 직접 떠올린 말 → 검색수 확인된 것만 새 키워드 후보 모양으로.
    예전에는 '이익 큰 그룹'만 골랐는데, 전환 추적이 없는 계정은 이익이 전부 0 이라 그룹 고르기가 사실상 무작위였고
    AI 가 상상만으로 제안해 검색수 확인에서 대부분 떨어졌음."""
    profit_mode = any(i.profit for i in items)
    score: dict[str, float] = {}
    good: set[str] = set()
    for it in items:
        if it.level != "keyword" or not it.adgroup_id or it.verdict == "중단 검토":
            continue
        score[it.adgroup_id] = score.get(it.adgroup_id, 0) + (it.profit if profit_mode else it.clk)
        if it.verdict in ("증액", "유지"):
            good.add(it.adgroup_id)
    # 잘 되는 그룹(유지 · 증액 키워드가 광고비의 절반 넘게)에만, 손해 쪽 그룹에 새 키워드를 더하면 손해만 넓어짐
    gcost: dict[str, list[float]] = {}
    for it in items:
        if it.level == "keyword" and it.adgroup_id:
            a = gcost.setdefault(it.adgroup_id, [0.0, 0.0])
            a[0] += it.cost
            if it.verdict in ("증액", "유지"):
                a[1] += it.cost
    healthy = {g for g, (t, ok) in gcost.items() if t <= 0 or ok / t > 0.5}
    if lenient:
        # 전환 추적 없이 클릭이 흩어진 계정: '판단 보류'가 대부분이라 증액 · 유지 그룹이 없음 → 줄이라는 판정이 절반 미만인 그룹이면 됨
        bad: dict[str, float] = {}
        for it in items:
            if it.level == "keyword" and it.adgroup_id and it.verdict in ("감액", "중단 검토"):
                bad[it.adgroup_id] = bad.get(it.adgroup_id, 0) + it.cost
            if it.level == "keyword" and it.adgroup_id and it.verdict == "판단 보류" and it.clk > 0:
                good.add(it.adgroup_id)
        healthy |= {g for g, (t, _ok) in gcost.items() if t > 0 and bad.get(g, 0) / t < 0.5}
    gids = sorted((g for g in score if g in good and g in healthy), key=lambda g: -score[g])[:AI_KW_GROUPS]
    groups: dict[str, dict] = {}
    for gid in gids:
        mine = sorted((i for i in items if i.level == "keyword" and i.adgroup_id == gid), key=lambda i: -i.clk)
        groups[gid] = {"adgroupId": gid, "campaign": mine[0].campaign, "adgroup": mine[0].adgroup,
                       "keywords": [i.name for i in mine[:10]]}
    picked = list(groups.values())
    if not picked:
        return []
    for g in picked:
        ad = next((a for a in text_ads if a.get("adgroupId") == g["adgroupId"]), None)
        if ad:
            g["headline"], g["description"] = ad.get("headline", ""), ad.get("description", "")
    existing = {it.name.replace(" ", "").lower() for it in items if it.level == "keyword"}
    vol: dict[str, float] = {}
    comp: dict[str, str] = {}

    def remember(rows):
        for r in rows:
            k = str(r.get("relKeyword", "")).replace(" ", "")
            if k:
                vol[k] = to_num(r.get("monthlyPcQcCnt")) + to_num(r.get("monthlyMobileQcCnt"))
                comp[k] = str(r.get("compIdx") or "")
    # 1) 그룹의 클릭 많은 키워드 5개로 네이버 연관 검색어를 받아 둠 (실제로 검색되는 말 + 검색수)
    for g in picked:
        try:
            rows = api.related_keywords(cid, g["keywords"][:5])
        except Exception:  # noqa: BLE001, 한 그룹 실패해도 나머지는 진행
            rows = []
        remember(rows)
        rel = [(str(r.get("relKeyword", "")).replace(" ", "")) for r in rows]
        rel = [k for k in dict.fromkeys(rel) if k and k.lower() not in existing and vol.get(k, 0) >= AI_KW_MIN_MONTHLY]
        g["네이버연관검색어"] = [{"keyword": k, "월검색수": round(vol[k])} for k in sorted(rel, key=lambda k: -vol[k])[:AI_KW_REL_PER_GROUP]]
    cands = [c for c in suggest_keywords(picked, existing, brand) if c["keyword"] not in ai_flag]
    if not cands:
        return []
    # 2) AI 가 직접 떠올린 말은 검색수를 따로 확인
    missing = [c["keyword"] for c in cands if c["keyword"] not in vol]
    for i in range(0, len(missing), 5):                  # 키워드 도구는 한 번에 힌트 5개
        remember(api.related_keywords(cid, missing[i:i + 5]))
    meta = {g["adgroupId"]: g for g in picked}
    # 등록하면 하루에 얼마나 쓸지 어림 (자동 운영의 광고비 한도용): 월 검색수/30 × 클릭률 2% × 그 그룹 평균 클릭 단가
    cpc: dict[str, float] = {}
    for gid in meta:
        cost = sum(i.cost for i in items if i.adgroup_id == gid)
        clk = sum(i.clk for i in items if i.adgroup_id == gid)
        cpc[gid] = cost / clk if clk else AI_KW_FALLBACK_CPC
    out = [{"term": c["keyword"], "adgroupId": c["adgroupId"], "campaign": meta[c["adgroupId"]]["campaign"],
            "adgroup": meta[c["adgroupId"]]["adgroup"], "clk": 0, "cost": 0, "source": "ai", "monthly": round(vol[c["keyword"]]),
            **({"comp": comp[c["keyword"]]} if comp.get(c["keyword"]) else {}),
            "estDaily": round(vol[c["keyword"]] / 30 * AI_KW_EST_CTR * cpc[c["adgroupId"]])}
           for c in cands if AI_KW_MIN_MONTHLY <= vol.get(c["keyword"], 0) <= AI_KW_MAX_MONTHLY
           and not any(junk_hit(w, c["keyword"].lower()) for w in JUNK_WORDS)]
    return buy_first(out, brand)[:AI_KW_MAX]


def start_bids(api, cid: str, cands: list[dict]) -> int:
    """새 키워드 후보마다 네이버의 3위 예상 입찰가(모바일)를 'bid' 로 붙임. 붙인 개수를 돌려줌.
    홈페이지는 이 값과 광고그룹 기본 입찰가 중 낮은 쪽으로 시작하므로 지금보다 비싸게 시작하는 일은 없음.
    12-26: 그룹 기본 입찰가로 넣은 새 키워드가 1위에 붙어, 클릭 몇 번에 시험할 돈을 다 써 다른 후보가 기다렸음."""
    terms = {p["term"]: NEW_KW_POSITION for p in cands if p.get("term") and p.get("adgroupId")}
    got = {k.replace(" ", ""): v for k, v in (api.position_bids_kw(cid, terms) if terms else {}).items()}
    n = 0
    for p in cands:
        b = got.get(str(p.get("term") or "").replace(" ", "")) if p.get("adgroupId") else None
        if b:
            p["bid"], n = int(round(b / 10) * 10), n + 1
    return n


def brand_keyword(api, cid: str, items: list[Item], brand: str) -> dict | None:
    """업체명 키워드를 버튼 한 번으로 등록할 수 있게: 등록할 말 · 넣을 광고그룹(광고비가 가장 큰 곳) · 1위 예상 입찰가 · 월 검색수.
    자동 운영의 새 키워드 후보에는 넣지 않음: '내일' 처럼 흔한 말과 같은 상호는 다른 뜻으로 찾는 사람이 누르므로 사람이 보고 정함."""
    term = short_name(brand)
    groups: dict[str, list] = {}
    for i in items:
        if i.level == "keyword" and i.adgroup_id:
            g = groups.setdefault(i.adgroup_id, [0.0, 0.0, i])
            g[0] += i.cost
            g[1] += i.imp
    if len(term) < 2 or not groups:
        return None
    gid, (_, _, one) = max(groups.items(), key=lambda kv: (kv[1][0], kv[1][1]))
    out = {"term": term, "adgroupId": gid, "adgroup": one.adgroup, "campaign": one.campaign, "clk": 0, "cost": 0, "source": "brand"}
    try:
        for r in api.related_keywords(cid, [term]) or []:
            if str(r.get("relKeyword", "")).replace(" ", "").lower() == term:
                out["monthly"] = round(to_num(r.get("monthlyPcQcCnt")) + to_num(r.get("monthlyMobileQcCnt")))
                break
    except Exception:  # noqa: BLE001, 검색수 · 입찰가는 있으면 좋은 것
        pass
    try:
        bid = next(iter((api.position_bids_kw(cid, {term: 1}) or {}).values()), 0)
        if bid > 0:
            out["bid"] = int(round(bid / 10) * 10)
    except Exception:  # noqa: BLE001
        pass
    return out


def pos3_bids(api, cid: str, items: list[Item], stat: dict | None = None) -> dict[str, int]:
    """1~2위에 있는데 아직 전환이 없는 키워드의 3위 예상 입찰가 {키워드 번호: 원}, 광고비 큰 50개까지.
    홈페이지가 비싼 자리의 '시험 중인 새 키워드'를 이 값 쪽으로 낮추고, 밑지는 계정의 기존 키워드는 ease_top 이 씀."""
    top = sorted((i for i in items if i.level == "keyword" and i.bid > 0 and i.cost > 0 and 0 < i.rank <= 2 and not i.conv and not i.sales),
                 key=lambda i: -i.cost)[:50]
    got = api.position_bids(cid, {i.id: NEW_KW_POSITION for i in top}) if top else {}
    out = {i.id: round(got[i.id]) for i in top if 0 < got.get(i.id, 0) < i.bid}
    if stat is not None:      # 개수만: 네이버가 답을 안 준 것인지, 답은 왔는데 지금보다 비싼 것인지 가르려고
        stat.update(asked=len(top), got=sum(1 for i in top if got.get(i.id, 0) > 0), cheaper=len(out))
    return out


EASE_CLICKS, EASE_STEP = 5, 0.15      # 클릭이 이만큼 있고 · 한 주에 이만큼까지만


def ease_top(items: list[Item], pos3: dict[str, int], s: Settings) -> int:
    """매출이 광고비보다 적은 계정(효율 기준)에서, 비싼 1~2위에 있는데 전환이 없는 '판단 보류' 키워드를 3위 쪽으로 조금 낮춤.
    잘 되는 계정에 쓰면 오히려 나빠지는 곳이 있어 계정 전체가 밑질 때만 함 (SIMULATION.md 2027-01-02). 바꾼 개수를 돌려줌."""
    kw = [i for i in items if i.level == "keyword"]
    cost, sales = sum(i.cost for i in kw), sum(i.sales for i in kw)
    if not 0 < sales < cost:      # 매출이 아예 안 잡히면 밑지는지 알 수 없음
        return 0
    n = 0
    for it in kw:
        x = it.extra
        if it.verdict != "판단 보류" or it.clk < EASE_CLICKS or it.conv or it.sales or not 0 < it.rank <= 2 or it.bid <= 0 \
                or any(x.get(k) for k in ("brand", "untracked", "soldKeep", "soldBefore")):
            continue
        nb = max(70, round(max(pos3.get(it.id) or it.bid, it.bid * (1 - EASE_STEP)) / 10) * 10)
        if nb >= it.bid:
            continue
        set_verdict(it, "감액", s, f"{it.rank:.1f}위에 있는데 아직 전환이 없음, 3위 예상 입찰가 {pos3[it.id]:,}원 쪽으로 조금만 낮춤")
        it.suggested_bid = nb
        it.action = f"입찰가 {round(it.bid):,}원 → {nb:,}원"
        n += 1
    return n


def buy_first(cands: list[dict], brand: str) -> list[dict]:
    """새 키워드 후보 순서: 살 마음이 큰 말(AI 의도 점수 70 이상 → 40 이상 → 그 아래)부터, 같은 칸 안에서는 검색 많은 순.
    자동 운영은 줄인 광고비 안에서 앞에서부터 하루 몇 개만 등록하는데, 예전엔 검색량 순서뿐이라 자리를 넓은 말이 먼저 가져갔음.
    12-22 실측(전환 있는 계정 1곳 · 90일): 70점 이상 전환율 1.00% · 40~69점 0.42%, 팔린 키워드가 2개뿐이라 방향만 참고 → 광고비가 늘지 않는 '순서'에만 씀.
    점수를 못 받으면 예전처럼 검색량 순."""
    from ai import intent_scores
    from analyze import intent_band
    try:
        sc = intent_scores([c["term"] for c in cands], brand) if cands else {}
    except Exception:  # noqa: BLE001, 순서만 못 정할 뿐 후보는 그대로
        sc = {}
    for c in cands:
        if c["term"] in sc:
            c["intent"] = sc[c["term"]]
    band = lambda c: intent_band(c.get("intent")) if c.get("intent") is not None else 1      # noqa: E731, 점수 없는 말은 가운데
    return sorted(cands, key=lambda c: (-band(c), -c["monthly"]))


def alert_causes(api, cid, alerts, camp_name, yday: dt.date, s, use_ai: bool, daily: list[dict] | None = None) -> None:
    """'높음' 경고가 뜬 날: 캠페인별 어제 vs 그 전에 광고가 나간 최근 7일 평균을 비교해 가장 많이 변한 곳을 경고에 붙이고(숫자),
    AI 가 있으면 그 표를 보고 가능한 원인과 확인할 것을 덧붙임(aiNote)."""
    ids = list(camp_name)
    y = api.stats(cid, ids, yday.isoformat(), yday.isoformat())
    base = usual_days(daily or [])          # 쉰 날까지 나누면 '평소 하루 0원'이 되어 원인 설명이 틀림 (12-31)
    n_base, since = (len(base), base[0]["date"]) if base else (7, (yday - dt.timedelta(days=7)).isoformat())
    w = api.stats(cid, ids, since, (yday - dt.timedelta(days=1)).isoformat())
    vat = 1.1 if s.vat else 1
    rows = []
    for k in ids:
        yc, wc = to_num((y.get(k) or {}).get("salesAmt")) * vat, to_num((w.get(k) or {}).get("salesAmt")) * vat / n_base
        if yc or wc:
            rows.append({"캠페인": camp_name[k], "어제 광고비": round(yc), "평소 하루 광고비": round(wc),
                         "어제 클릭": round(to_num((y.get(k) or {}).get("clkCnt"))),
                         "평소 하루 클릭": round(to_num((w.get(k) or {}).get("clkCnt")) / n_base)})
    rows.sort(key=lambda r: -abs(r["어제 광고비"] - r["평소 하루 광고비"]))
    rows = rows[:5]
    if not rows:
        return
    top = rows[0]
    alerts = [a for a in alerts if a.get("type") != "stopped"]      # 며칠째 멈춘 것은 '어제와 비교'로 설명할 일이 아님
    line = f" 가장 많이 변한 캠페인: '{top['캠페인']}' 어제 {won(top['어제 광고비'])} (평소 하루 {won(top['평소 하루 광고비'])})."
    for a in alerts:
        if a.get("level") == "높음":
            a["detail"] = a.get("detail", "") + line
            a["campaigns"] = rows
    if use_ai:
        note = explain_alert({"경고": [{"제목": a["title"], "설명": a.get("detail", "")} for a in alerts if a.get("level") == "높음"],
                              "캠페인별 비교": rows})
        if note:
            for a in alerts:
                if a.get("level") == "높음":
                    a["aiNote"] = note
                    break


def soft_history(api, cid, items, since: dt.date, conv, diagnostics: list[str]) -> None:
    """판정 기간 바로 앞 4주의 클릭·매출을 붙임. 클릭당 매출은 입찰가가 바뀌어도 거의 그대로라,
    표본이 적어 우연히 나빠 보이는 키워드를 덜 잘못 판정하게 함 (광고비·입찰가 판단에는 안 씀).
    전환 상세 보고서 기준(구매만)이면 그 계정의 구매/전체 매출 비율로 맞춤. 실패해도 그냥 넘어감."""
    h_until = since - dt.timedelta(days=1)
    h_since = h_until - dt.timedelta(days=HISTORY_DAYS - 1)
    try:
        hst = api.stats(cid, [i.id for i in items], h_since.isoformat(), h_until.isoformat())
    except Exception as e:  # noqa: BLE001
        diagnostics.append(f"지난 기간 성과 실패: {type(e).__name__}")
        return
    scale = 1.0
    if conv is not None and conv.basis != "all" and conv.window:
        tot = conv.window["total"]
        scale = tot[conv.basis]["sales"] / tot["all"]["sales"] if tot["all"]["sales"] else 1.0
    for it in items:
        v = hst.get(it.id)
        if v:
            it.extra["histClk"] = to_num(v.get("clkCnt"))
            it.extra["histSales"] = to_num(v.get("convAmt")) * scale
            # 이번 기간엔 없지만 앞 4주에 팔림: 자동 운영이 시험 키워드를 '한 번도 안 팔렸다'며 끄지 않게 홈페이지에 알림
            # 12-29: 등록 초기에 팔린 키워드도 그 판매가 기간 밖으로 밀려나는 날 꺼졌음 (이어 돌리기 시험에서 발견)
            if it.sales <= 0 and it.conv <= 0 and (it.extra["histSales"] > 0 or (to_num(v.get("ccnt")) > 0 and (conv is None or conv.basis == "all"))):
                it.extra["soldBefore"] = True
            it.extra["histRank"] = to_num(v.get("avgRnk"))
            it.extra["histCost"] = to_num(v.get("salesAmt"))
            it.extra["histImp"] = to_num(v.get("impCnt"))


def build_report(api: NaverAds, client: dict, s: Settings, today: dt.date, *,
                 since: dt.date | None = None, until: dt.date | None = None, kind: str = "daily",
                 use_ai: bool = True, backtest_today: bool = False, leads=None, creative_ai: bool = True) -> dict:
    """kind=daily: 어제까지 14일 (매일 리포트) / kind=monthly: since~until 기간 (월말 보고서)."""
    cid = client["id"]
    # 전환은 클릭 뒤 며칠 늦게 잡히므로, 매일 리포트의 '판정'은 최근 LAG_DAYS 일을 빼고 봅니다.
    # (일별 추이·어제 숫자는 어제까지 그대로 보여주고, 아직 덜 잡힌 날은 partial 로 표시)
    fresh = kind == "daily" and until is None
    lag = LAG_DAYS if (fresh and LAG_MODE == "exclude") else 0
    recent_days = LAG_DAYS if (fresh and LAG_MODE == "correct") else 0
    last_day = until or today - dt.timedelta(days=1)
    until = last_day - dt.timedelta(days=lag)
    since = since or until - dt.timedelta(days=PERIOD_DAYS - 1)
    days = (until - since).days + 1
    daily_since = since if kind == "monthly" else last_day - dt.timedelta(days=CHART_DAYS - 1)
    d = lambda x: x.isoformat()

    campaigns = [c for c in api.campaigns(cid) if _active(c)]
    camp_name = {c["nccCampaignId"]: c.get("name", "") for c in campaigns}

    # 광고그룹·키워드 구조
    kw_items: list[Item] = []
    group_items: list[Item] = []
    existing_kw: set[str] = set()
    group_names: dict[str, tuple[str, str]] = {}
    product_items: list[Item] = []
    text_ads: list[dict] = []
    off_heads: dict[str, list[str]] = {}
    ad_slots: dict[str, list[int]] = {}   # 광고그룹마다 문구가 차지한 자리 [단일형, 반응형] (꺼 둔 것 · 검수 보류도 자리를 차지함)
    landing_urls: list[str] = []
    exp_groups: set[str] = set()
    place_groups: set[str] = set()       # 플레이스 광고그룹 (파워링크용 확장소재를 붙일 수 없음)
    device_groups: list[dict] = []       # 광고그룹마다 PC · 모바일 노출 설정 (입찰 비율 · 노출 매체)
    landing_group: list[tuple[str, str]] = []   # (페이지 주소, 광고그룹), 광고비 큰 페이지부터 점검하고, 그 그룹 키워드가 페이지에 있는지 봄
    ads_failed = False
    ad_kinds: dict[str, int] = {}        # 소재 종류별 개수 (문구 분석이 못 읽는 종류가 있는지)
    ad_shape: dict[str, str] = {}        # 못 읽는 종류의 모양 (칸 이름만, 내용 없음)
    diagnostics: list[str] = []
    unlinked: list[str] = []           # 품절 · 연동 끊긴 쇼핑 상품
    live_groups: set[str] = set()      # 나갈 수 있는 소재가 하나라도 있는 광고그룹
    blocked: list[dict] = []           # 네이버 검수 보류로 노출 안 되는 키워드·소재
    for c in campaigns:
        keyword_type = c.get("campaignTp") in KEYWORD_CAMPAIGN_TYPES
        for g in api.adgroups(cid, c["nccCampaignId"]):
            if not _active(g):
                continue
            gname = g.get("name", "")
            group_names[g["nccAdgroupId"]] = (camp_name[c["nccCampaignId"]], gname)
            if c.get("campaignTp") == "PLACE":
                place_groups.add(g["nccAdgroupId"])
            if keyword_type:
                dv = soft_run(diagnostics, "기기 설정 읽기", lambda: device_setting(g, camp_name[c["nccCampaignId"]]))
                if dv:
                    device_groups.append(dv)
            if g.get("useExpSearch") in (True, 1, "1") or g.get("aiAdsOptIn") in (True, 1, "1"):
                exp_groups.add(g["nccAdgroupId"])     # 확장 검색 · AI 확장(등록 안 한 검색어에도 광고가 뜸)
            if kind == "daily":
                try:
                    for a in api.ads(cid, g["nccAdgroupId"]):
                        if str(a.get("type") or "").upper() in PLACE_AD_TYPES:
                            place_groups.add(g["nccAdgroupId"])
                        kind_ = str(a.get("type") or "?") + ("" if _active(a) else "(꺼짐)") + ("(검수)" if review_block(a) else "")
                        lock = "·".join(n for n, o in (("캠페인", c), ("그룹", g), ("광고", a)) if o.get("userLock"))
                        kind_ += f"[{lock} 꺼 둠]" if lock else "" if str(a.get("status", "")).upper() in ("", "ELIGIBLE") else f"[{a.get('statusReason') or a.get('status')}]"
                        ad_kinds[kind_] = ad_kinds.get(kind_, 0) + 1
                        if "SHOPPING" not in str(a.get("type", "")).upper() and not text_of(a):
                            ad_shape.setdefault(str(a.get("type") or "?"), f"ad={_keys(a.get('ad'))} assets={_keys(a.get('assets'))} 칸={','.join(sorted(map(str, a)))}")
                        # 끈 문구(겨뤄서 진 것 포함) · 반려된 문구의 제목: AI 가 같은 문구를 또 쓰지 않게 (12-30)
                        if (a.get("userLock") or review_block(a)) and text_of(a):
                            off_heads.setdefault(g["nccAdgroupId"], []).extend(heads_of(text_of(a)))
                        if not _active(a):
                            continue
                        ad, ref = a.get("ad") or {}, a.get("referenceData") or {}
                        shop = "SHOPPING" in str(a.get("type", "")).upper()
                        pname = ref.get("productName") or ad.get("productName") or a.get("nccAdId", "")
                        if shop and not lock and "AD_ABNORMAL_INTERLOCK" in str(a.get("statusReason", "")).upper():
                            unlinked.append(pname)
                        if not shop and text_of(a):
                            ad_slots.setdefault(g["nccAdgroupId"], [0, 0])[is_rsa(a)] += 1
                        if review_block(a):
                            if not lock:          # 캠페인 · 그룹을 꺼 둔 것은 어차피 안 나가니 알리지 않음
                                blocked.append({"kind": "product" if shop else "ad", "name": pname, "adgroup": gname, "adgroupId": g["nccAdgroupId"]})
                            if not shop:          # 상품은 반려 전에 쓴 광고비가 있을 수 있어 성과 표에는 남김
                                continue
                        elif not lock:
                            live_groups.add(g["nccAdgroupId"])
                        for dev in ("pc", "mobile"):          # 광고가 연결된 페이지 (전환 추적 · 연락 수단 점검용)
                            if isinstance(ad.get(dev), dict) and ad[dev].get("final"):
                                landing_urls.append(ad[dev]["final"])
                                landing_group.append((ad[dev]["final"], g["nccAdgroupId"]))
                        if shop:
                            product_items.append(Item(
                                id=a["nccAdId"], name=pname,
                                level="product", campaign=camp_name[c["nccCampaignId"]], adgroup=gname,
                                campaign_id=c["nccCampaignId"], adgroup_id=g["nccAdgroupId"]))
                        elif text_of(a) and not lock:
                            # 꺼 둔 문구는 비교하지 않음. 예전엔 꺼 둔 문구가 '이긴 문구'가 되면 켜져 있는 하나뿐인 문구를 끄라고 판단해
                            # 그 광고그룹 광고가 통째로 멈출 수 있었고, 이미 끈 문구가 문구 수를 채워 새 문구 시험도 멈췄음 (12-28)
                            text_ads.append({"adId": a["nccAdId"], "campaign": camp_name[c["nccCampaignId"]],
                                             "adgroup": gname, "adgroupId": g["nccAdgroupId"], "rsa": is_rsa(a), "regTm": str(a.get("regTm") or ""), **text_of(a)})
                except NaverAdsError:
                    ads_failed = True
            kws = [k for k in api.keywords(cid, g["nccAdgroupId"]) if _active(k)] if keyword_type else []
            if kws:
                for k in kws:
                    existing_kw.add(k.get("keyword", "").replace(" ", ""))
                    if review_block(k) and not (g.get("userLock") or c.get("userLock")):
                        blocked.append({"kind": "keyword", "name": k.get("keyword", ""), "adgroup": gname})
                    kw_items.append(Item(
                        id=k["nccKeywordId"], name=k.get("keyword", ""), level="keyword",
                        campaign=camp_name[c["nccCampaignId"]], adgroup=gname,
                        bid=to_num(g.get("bidAmt") if k.get("useGroupBidAmt") else k.get("bidAmt")),
                        campaign_id=c["nccCampaignId"], adgroup_id=g["nccAdgroupId"],
                        use_group_bid=bool(k.get("useGroupBidAmt")),
                        extra={"qi": quality_grade(k), "relScore": score10(k.get("adRelevanceScore")), "clkScore": score10(k.get("expectedClickScore")),
                               # 사람이 일부러 끈 것(키워드 · 그룹 · 캠페인)과 검수 보류는 '노출 0' 점검에서 뺌
                               "off": bool(k.get("userLock") or g.get("userLock") or c.get("userLock") or review_block(k)),
                               # 키워드 자체를 꺼 둔 것: 자동 운영이 입찰가를 바꾸지 않고, 사람이 다시 켠 것을 알아봄
                               **({"kwOff": True} if k.get("userLock") else {}),
                               "regTm": str(k.get("regTm") or "")[:10]},
                    ))
            else:   # 쇼핑검색 등 키워드가 없는 광고그룹은 그룹 단위로 판단
                group_items.append(Item(id=g["nccAdgroupId"], name=gname, level="adgroup",
                                        campaign=camp_name[c["nccCampaignId"]], adgroup=gname,
                                        bid=to_num(g.get("bidAmt")), campaign_id=c["nccCampaignId"],
                                        adgroup_id=g["nccAdgroupId"]))

    # 기간 성과
    targets = kw_items + group_items
    st = api.stats(cid, [i.id for i in targets], d(since), d(until)) if targets else {}
    filled = [_fill(i, st.get(i.id)) for i in targets]
    items = [it for it in filled if _has_activity(it)]
    # 기간 내내 한 번도 노출되지 않은 키워드 (기간 시작 전에 등록됐고, 켜져 있는데도)
    silent = [it for it in filled if it.level == "keyword" and not _has_activity(it) and not it.extra.get("off")
              and (not it.extra.get("regTm") or it.extra["regTm"] < d(since))]
    # 광고 문구가 모두 반려된 그룹의 키워드는 '검색이 없어서'가 아니라 문구 때문에 안 나감 (심사 안내로 따로 알림)
    dead = {b["adgroupId"] for b in blocked if b.get("adgroupId")} - live_groups
    silent = [it for it in silent if it.adgroup_id not in dead]
    # 전환 상세 · 검색어 보고서를 한꺼번에 등록해 한 번에 기다림 (종류마다 따로 기다리던 시간 절약).
    # 진짜 네이버 연결에서만 (시뮬레이션 · 테스트용 가짜는 stat_reports 를 직접 흉내 냄)
    if kind == "daily" and type(api).stat_reports is NaverAds.stat_reports:
        # 신청 순서 = 네이버가 만드는 순서(먼저 신청한 것이 먼저 나옴). 판단에 가장 중요한 전환 상세를 맨 앞에, 최근 날부터.
        # (예전엔 맨 뒤라 8분 안에 못 받는 일이 잦았고, 하루라도 빠지면 '구매만' 기준을 못 써 그날 광고비 늘리기를 쉼)
        specs: dict[str, list[str]] = {}
        if s.conv_basis != "all":
            specs["AD_CONVERSION_DETAIL"] = [(last_day - dt.timedelta(days=b)).isoformat() for b in range((last_day - since).days + 1)]
        specs["EXPKEYWORD"] = [(last_day - dt.timedelta(days=b)).isoformat() for b in range(SEARCH_TERM_DAYS)]
        specs["AD_DETAIL"] = [(last_day - dt.timedelta(days=b)).isoformat() for b in range(DETAIL_DAYS)]
        try:
            if items:
                api.prefetch_reports(cid, specs)
            else:
                # 12-20: 기간 내내 노출이 하나도 없는 계정도 보고서 수십 개를 등록하고 기다려 고객 한 곳에 11분 · API 440회.
                # 노출이 없으면 같은 기간의 검색어 · 전환 상세 보고서도 비어 있으니 묻지 않음
                api.mark_reports_empty(cid, specs)
        except Exception as e:  # noqa: BLE001, 미리 받기가 실패하면 원래대로 하나씩 받음
            diagnostics.append(f"보고서 미리 받기 실패: {type(e).__name__}")
    conv = ConvBasis(api, cid, s, since, until, last_day, kind, diagnostics)
    conv.apply_items(items)
    lag_info = None
    if recent_days and camp_name:
        lag_info = lag_correction(api, cid, list(camp_name), since, until, recent_days, conv)
        if lag_info["factor"] > 1:
            for it in items:
                it.sales *= lag_info["factor"]
                it.conv *= lag_info["factor"]
    if kind == "daily" and HISTORY_DAYS and items:
        soft_run(diagnostics, "지난 기간 성과", lambda: soft_history(api, cid, items, since, conv, diagnostics))
    # 우리 문의 추적 (홈페이지 코드), 네이버 전환 추적이 없으면 문의를 전환으로 씀 (leads.py)
    lead_info = None
    if leads:
        try:
            from leads import apply_leads
            lead_info = apply_leads(items, leads(d(since), d(until)), s.lead_value, s.margin, vat=s.vat)
        except Exception as e:  # noqa: BLE001, 문의 추적이 리포트를 막지 않게
            diagnostics.append(f"문의 추적 읽기 실패: {type(e).__name__}")
    if lead_info and lead_info.get("suspect"):
        diagnostics.append(f"문의 추적: 네이버 클릭보다 문의 · 방문이 비정상적으로 많음, 가짜 신호 의심, 판단에 안 씀 (버린 문의 {lead_info.get('capped', 0)}건)")
    result = analyze(items, s)
    if result["mode"] == "efficiency" and any(it.extra.get("noBaseline") for it in items):
        diagnostics.append("마진율을 모르고 매출이 아직 광고비보다 적어 '시작 전 매출 효율' 기준선을 잡을 수 없음, 기준선이 잡힐 만큼 팔릴 때까지 클릭 효율로 판단"
                           " (마진율을 넣으면 바로 이익 기준)")
    elif result["mode"] == "efficiency" and any(it.extra.get("fewConv") for it in items):
        diagnostics.append("전환이 막 잡히기 시작함, 판단 기간 전환이 몇 건 더 쌓일 때까지 클릭 효율로 판단")
    elif result["mode"] == "efficiency" and any(it.conv > 0 for it in items):
        diagnostics.append("전환 건수는 잡히는데 매출 금액이 0, 이익을 못 재 클릭 효율로 판단함. 전환 스크립트에 금액(value)을 넣어야 이익 판단이 됨")
    lead_mode = bool(lead_info and lead_info["used"] and lead_info["implied"] and result["mode"] == "profit")
    if lead_mode:
        result["mode"] = "leads"
    if lead_info and lead_info["used"]:
        # 문의 추적은 키워드 광고로 들어온 손님만 셈, 쇼핑검색 등 키워드 없는 광고는 문의 0 이 '안 팔림'이 아니라 '못 셈'
        from analyze import set_verdict
        for it in result["items"]:
            if it.level != "keyword" and it.cost > 0:
                set_verdict(it, "판단 보류", s, "문의 추적은 키워드 광고만 셉니다")
            elif it.extra.get("untracked") and it.cost > 0:
                set_verdict(it, "판단 보류", s, "이 광고그룹은 추적 코드가 없는 페이지로 가는 것 같음 (클릭 대비 잡힌 방문이 너무 적음)")
        result.update(verdict_summary(result["items"], s, result["mode"]))
    if kind == "daily" and use_ai and result.get("mode") == "efficiency":
        # 전환 추적이 없으면 AI 가 검색 의도로 '손님이 될 클릭'을 가늠해 판단을 다듬음 (광고비 큰 키워드부터)
        try:
            from ai import intent_scores
            from analyze import apply_intent
            top = sorted((it for it in result["items"] if it.level == "keyword" and it.cost > 0), key=lambda it: -it.cost)[:150]
            sc = intent_scores([it.name for it in top], brand_name(client.get("name", "")))
            if sc:
                result["intent"] = apply_intent(result["items"], sc, s)
        except Exception as e:  # noqa: BLE001
            diagnostics.append(f"검색 의도 점수 실패: {type(e).__name__}")

    # 캠페인별
    cst = api.stats(cid, list(camp_name), d(since), d(until)) if camp_name else {}
    camp_items = [_fill(Item(id=k, name=v, level="campaign", campaign=v), cst.get(k)) for k, v in camp_name.items()]
    conv.apply_items(camp_items)
    if lead_info and lead_info["used"]:
        from leads import leads_campaigns
        leads_campaigns(camp_items, result["items"])
    if lag_info and lag_info["factor"] > 1:
        for c in camp_items:
            c.sales *= lag_info["factor"]
            c.conv *= lag_info["factor"]
    camp_items = [evaluate(c, s) for c in camp_items]
    whole_account(result, camp_items, s, bool(lead_info and lead_info["used"]))
    if result["mode"] == "efficiency":
        # 매출을 세지 못하는 계정: 매출 0원을 '손해'로 보아 모든 캠페인이 '중단 검토'가 되고, 자동 운영이 예산까지 줄일 수 있었음
        from analyze import eff_why, set_verdict
        for c in camp_items:
            set_verdict(c, "판단 보류", s, eff_why(result) + " 캠페인 전체의 이익은 판단하지 않음")
    if margin_guess(s, result["mode"]):
        margin_proof(camp_items, s)
    if lead_info and lead_info["used"]:
        from analyze import set_verdict
        kw_camps = {it.campaign_id for it in result["items"] if it.level == "keyword"}
        # 광고비의 30% 넘게가 추적 코드 없는 페이지로 가는 캠페인은 '손해'가 아니라 '못 셈', 판단 보류 (예산 옮기기의 줄일 쪽에서도 빠짐)
        blind_cost: dict[str, float] = {}
        kw_cost: dict[str, float] = {}
        for it in result["items"]:
            if it.level == "keyword":
                kw_cost[it.campaign_id] = kw_cost.get(it.campaign_id, 0) + it.cost
                if it.extra.get("untracked"):
                    blind_cost[it.campaign_id] = blind_cost.get(it.campaign_id, 0) + it.cost
        for c in camp_items:
            if c.id not in kw_camps and c.cost > 0:
                set_verdict(c, "판단 보류", s, "문의 추적은 키워드 광고만 셉니다")
            elif kw_cost.get(c.id) and blind_cost.get(c.id, 0) > kw_cost[c.id] * 0.3:
                set_verdict(c, "판단 보류", s, "광고비 상당 부분이 추적 코드 없는 페이지로 감, 문의를 다 세지 못함")
    camp_items = sorted([c for c in camp_items if _has_activity(c)], key=lambda c: c.cost, reverse=True)

    # 일별 추이 (캠페인 합계)
    daily = []
    for i in range((last_day - daily_since).days + 1):
        day = daily_since + dt.timedelta(days=i)
        ds = api.stats(cid, list(camp_name), d(day), d(day)) if camp_name else {}
        cost = sum(to_num(v.get("salesAmt")) for v in ds.values())
        sales = sum(to_num(v.get("convAmt")) for v in ds.values())
        clk = sum(to_num(v.get("clkCnt")) for v in ds.values())
        imp = sum(to_num(v.get("impCnt")) for v in ds.values())
        conv_n = sum(to_num(v.get("ccnt")) for v in ds.values())
        conv_n, sales = conv.for_date(d(day), conv_n, sales)
        daily.append({"date": d(day), "cost": round(cost * (1.1 if s.vat else 1)), "sales": round(sales),
                      "clk": round(clk), "imp": round(imp), "conv": round(conv_n, 1), "profit": round(daily_profit(cost, sales, s)),
                      **({"partial": True} if day > last_day - dt.timedelta(days=LAG_DAYS) and kind == "daily" else {})})
    yesterday = daily[-1] if daily else {"cost": 0, "sales": 0, "clk": 0, "profit": 0}

    # 새 키워드 추천: 잘 되는 키워드를 힌트로 연관 키워드 조회
    suggestions = []
    hints = [it.name for it in sorted(result["items"], key=lambda x: x.real, reverse=True)
             if it.level == "keyword" and it.verdict in ("증액", "유지")][:3] if kind == "daily" else []
    if hints:
        try:
            for r in api.related_keywords(cid, hints):
                kw = r.get("relKeyword", "")
                if not kw or kw.replace(" ", "") in existing_kw:
                    continue
                vol = to_num(r.get("monthlyPcQcCnt")) + to_num(r.get("monthlyMobileQcCnt"))
                suggestions.append({"keyword": kw, "monthly": round(vol), "comp": r.get("compIdx", "")})
        except Exception:     # 추천은 실패해도 보고서는 보냄
            suggestions = []
        if any(c.get("campaignTp") == "PLACE" for c in campaigns):      # 찾아가는 가게: 다른 지역 · 전국 검색어는 권하지 않음
            suggestions = local_only(suggestions, [*existing_kw, client.get("name", "")])
        suggestions.sort(key=lambda x: x["monthly"], reverse=True)
        suggestions = suggestions[:10]

    alerts = (find_alerts(daily, has_conversion=result["mode"] == "profit" or any(x.get("conv") or x["sales"] for x in daily),
                          # 클릭 효율로 판단하는 계정은 전환이 끊겨도 자동 운영을 세우지 않고 알리기만 (예전엔 알리지도 않았음)
                          dry_level="높음" if result["mode"] == "profit" else "주의", bizmoney=api.bizmoney(cid),
                          period_cost=result["totals"]["cost"], ad_kinds=ad_kinds,
                          period_clk=result["totals"]["clk"])
              if kind == "daily" else [])
    if lead_info:
        from leads import health
        kws = [it for it in result["items"] if it.level == "keyword"]
        alerts.extend(health(lead_info, sum(it.clk for it in kws), kw_cost=sum(it.cost for it in kws)))
    if kind == "daily" and type(api).stat_reports is NaverAds.stat_reports:
        try:                              # 미리 받아 둔 상세 보고서로만 (네이버를 더 부르지 않음)
            detail_days = [(last_day - dt.timedelta(days=i)).isoformat() for i in range(DETAIL_DAYS)]      # 'days'(판정 기간 일수)를 덮어쓰지 않게 (12-27)
            alerts.extend(ctr_drops(api.stat_reports(cid, "AD_DETAIL", detail_days), {g: n for g, (_, n) in group_names.items()}))
        except Exception as e:  # noqa: BLE001
            diagnostics.append(f"클릭률 급락 확인 실패: {type(e).__name__}")
    spikes = guard = None
    if kind == "daily" and camp_name and type(api).stat_reports is NaverAds.stat_reports:
        spikes, guard = soft_run(diagnostics, "많이 나간 날", lambda: spike_report(
            api, cid, camp_name, {**{g: n for g, (_, n) in group_names.items()}, **{it.id: it.name for it in items}}, last_day, s.vat,
            {c["nccCampaignId"]: to_num(c.get("dailyBudget")) for c in campaigns if c.get("useDailyBudget")}), (None, None))
    if any(a.get("level") == "높음" for a in alerts) and camp_name and daily:
        try:
            alert_causes(api, cid, alerts, camp_name, dt.date.fromisoformat(daily[-1]["date"]), s, use_ai, daily)
        except Exception as e:  # noqa: BLE001, 원인 추리가 실패해도 경고는 그대로 나감
            diagnostics.append(f"경고 원인 분석 실패: {type(e).__name__}")
    lead_based = bool(lead_info and lead_info["used"] and not lead_info["naverConv"])
    if result["mode"] in ("efficiency", "leads") or lead_based:   # 날짜별 이익을 모르는 계정은 일별 이익도 표시하지 않음
        for row in daily:
            row["profit"] = 0
    if lead_info:
        by_day = {r.get("date"): r for r in lead_info.get("daily") or []}
        for row in daily:
            row["leads"] = int((by_day.get(row["date"]) or {}).get("adLeads") or 0)
    # 주간 비교: 최근 7일 vs 그 전 7일
    # 최근 이틀은 전환이 덜 잡혀 있으므로 계정 완성도만큼 보정해서 비교 (안 하면 '이번 주'가 늘 매출 감소로 보임)
    comp = (lag_info or {}).get("completeness") or 1.0

    def adj(rows):
        out = []
        for r in rows:
            if r.get("partial") and comp < 1:
                sales = r["sales"] / comp
                out.append({**r, "sales": sales, "conv": r.get("conv", 0) / comp,
                            "profit": 0 if result["mode"] in ("efficiency", "leads") or lead_based
                            else daily_profit(r["cost"] / (1.1 if s.vat else 1), sales, s)})
            else:
                out.append(r)
        return out
    weekly = ({"this": period_sum(adj(daily[-7:])), "prev": period_sum(daily[-14:-7])}
              if kind == "daily" and len(daily) >= 14 else None)

    extra = {}
    if kind == "daily":
        for a in text_ads:
            a["slots"] = ad_slots.get(a["adgroupId"])
            a["off"] = off_heads.get(a["adgroupId"], [])
        if ads_failed:
            diagnostics.append("소재 목록 일부를 못 가져옴")
        tracking: dict = {}
        try:
            tracking = assess(*landing_order(landing_urls, landing_group, result["items"]),
                                       result["mode"] == "profit" or has_conversion_data(result["items"]))
            shown = {k for k in ad_kinds if "[" not in k}
            if not tracking.get("pages") and shown and shown <= PLACE_AD_TYPES:
                tracking = place_only()
            tn = tracking_note(tracking, daily, conv.others())
            if tn:
                tracking["summary"] = tn + (" " + tracking["summary"].split("동작하고 있습니다.", 1)[-1].strip()).rstrip()
        except Exception as e:  # noqa: BLE001
            diagnostics.append(f"전환 추적 점검 실패: {type(e).__name__}")
        named = brand_name(client.get("name", ""))
        places = soft_run(diagnostics, "가게 이름 확인", lambda: place_names(api, cid, landing_urls)) or []
        short = soft_run(diagnostics, "가게 이름 줄이기", lambda: short_name(places[0])) if places else ""
        shop = soft_run(diagnostics, "광고 페이지 상호", lambda: site_name(tracking.get("pages"), [i.name for i in result["items"] if i.level == "keyword"])) or ""
        extra = _extras(api, cid, s, result, daily, camp_name, group_names, product_items, text_ads,
                        d(since), d(until), last_day, use_ai, diagnostics, campaigns=campaigns, conv=conv,
                        camp_items=camp_items, do_backtest=backtest_today, today=today, lag_info=lag_info,
                        brand=named or (short or ""), own=[n for n in (named, *places, shop, *(s.brand_terms or [])) if n], shop=shop,
                        blocked=blocked, silent=silent, exp_groups=exp_groups,
                        creative_ai=creative_ai, place_groups=place_groups, unlinked=unlinked,
                        site=" / ".join(dict.fromkeys([*places, *(p["title"] for p in tracking.get("pages") or [] if p.get("title"))]))[:200])
        if places:
            extra["placeNames"] = places
        if shop:
            extra["siteName"] = shop
        off = soft_run(diagnostics, "안 나가는 광고 목록", lambda: off_ads(blocked, unlinked))
        if off:
            extra["offAds"] = off
        extra["adKinds"] = " · ".join(f"{k} {n}개" for k, n in sorted(ad_kinds.items(), key=lambda x: -x[1])) or "없음"
        if ad_shape:       # 문구 분석이 못 읽는 소재가 있음 (칸 이름만)
            extra["adShape"] = " / ".join(f"{k}: {v}" for k, v in ad_shape.items())[:3000]
        if tracking:
            extra["tracking"] = tracking
        try:
            ls = landing_scores(landing_group, result["items"])
            if ls:
                extra["landingScores"] = ls
                extra.setdefault("insights", []).extend({
                    "type": "landing", "title": "광고 페이지가 판매를 막고 있음",
                    "detail": f"{x['url'][:80]}, 이 페이지로 간 클릭 {x['clk']:,}번(광고비 {won(x['cost'])})의 전환율이 "
                              f"{x['cvr'] * 100:.1f}%로 계정 평균 {x['avgCvr'] * 100:.1f}%의 절반도 안 됩니다. 입찰가보다 페이지를 고치는 게 먼저입니다 "
                              "(첫 화면에 키워드에 맞는 상품 · 가격 · 연락 버튼, 휴대폰에서 빠르게)."} for x in ls)
        except Exception as e:  # noqa: BLE001
            diagnostics.append(f"페이지 성적 실패: {type(e).__name__}")
        if lead_info and lead_info["used"]:
            # 쇼핑검색 상품은 문의 추적이 못 셈, '안 팔림'으로 판단해 자동 운영이 끄지 않게
            for p in extra.get("shoppingProducts") or []:
                if p.get("cost"):
                    p["verdict"], p["action"] = "판단 보류", s.action_text("판단 보류")
                    p["note"] = "문의 추적은 키워드 광고만 셉니다"
        if lead_info:
            from leads import segment_leads
            seg = soft_run(diagnostics, "문의 시간대", lambda: segment_leads(lead_info, extra.get("breakdown") or {}, extra.get("offHours")))
            if seg:
                extra.setdefault("insights", []).extend(seg)
            # 월요일 리포트에 '계약 표시 안 한 문의', 표시가 쌓여야 문의 가치를 실제 기록으로 계산할 수 있음
            if today.weekday() == 0 and lead_info.get("unmarked"):
                lead_info["askMark"] = True
            from leads import lead_positive_queries
            have_pos = {p["term"].replace(" ", "") for p in extra.get("positiveKeywords") or []}
            lp = soft_run(diagnostics, "문의 난 검색어", lambda: lead_positive_queries(lead_info, result["items"], group_names, have_pos))
            if lp:
                extra["positiveKeywords"] = lp + (extra.get("positiveKeywords") or [])
                extra.setdefault("insights", []).insert(0, {
                    "type": "expand", "title": f"문의가 난 검색어 {len(lp)}개를 키워드로 등록",
                    "detail": "손님이 이 말로 검색해 광고로 들어와 실제로 문의했습니다. 아직 키워드로 등록되지 않아 입찰가를 따로 걸 수 없습니다. "
                              f"예) {', '.join(p['term'] + f'(문의 {p['leads']}건)' for p in lp[:3])}"})
            from leads import negative_queries
            have = {n["term"].replace(" ", "") for n in extra.get("negativeKeywords") or []}
            nq = soft_run(diagnostics, "문의 없는 검색어", lambda: negative_queries(lead_info, result["items"], group_names, have))
            if nq:
                extra["negativeKeywords"] = (extra.get("negativeKeywords") or []) + nq
                extra.setdefault("insights", []).append({
                    "type": "negative", "title": f"문의 없이 돈만 쓰는 검색어 {len(nq)}개",
                    "detail": "광고로 여러 번 들어왔지만 전화 · 카톡 · 신청이 한 번도 없었던 검색어입니다. 제외 키워드로 막는 것을 검토해 주세요. "
                              f"예) {', '.join(n['term'] for n in nq[:3])}"})
        if any(a.get("type") == "stopped" for a in alerts):     # 멈춘 광고에 '성수기라 광고비를 더' · '노출 없는 키워드 정리'는 맞지 않음, 다시 켜는 게 먼저
            extra["insights"] = [x for x in extra.get("insights") or [] if x.get("title") != "시장 달력" and "한 번도 노출되지 않은 키워드" not in x.get("title", "")]
        tr = extra.get("tracking") or {}
        if tr.get("status") in ("missing", "broken") and not lead_info:   # 우리 문의 추적이 돌고 있으면 '미설치' 경고는 뺌
            extra.setdefault("insights", []).insert(0, {
                "type": "tracking", "title": "전환 추적 " + ("미설치" if tr["status"] == "missing" else "점검 필요"),
                "detail": tr["summary"]})

    if getattr(api, "no_conv_amt", False):
        diagnostics.append("네이버가 전환매출(convAmt)을 주지 않아 매출 기준 판단이 제한됨, API 필드 확인 필요")
    if margin_guess(s, result["mode"]):       # 임시 마진으로만 나온 결론은 거두고, 마진율과 상관없이 맞는 것만 남김
        margin_proof(result["items"], s)
    # 입찰가 최적화 등으로 판정이 바뀌었을 수 있으니 판정별 합계·아낄 돈을 마지막 판정으로 다시 셈
    result.update(verdict_summary(result["items"], s, result["mode"]))
    # 네이버 광고시스템 화면과 같은 숫자 (모든 전환, 지연 보정 없음), '네이버 표시'는 이것으로
    raw_cost = sum(to_num(v.get("salesAmt")) for v in cst.values()) * (1.1 if s.vat else 1)
    raw_sales = sum(to_num(v.get("convAmt")) for v in cst.values())
    naver_shown = {"cost": round(raw_cost), "sales": round(raw_sales),
                   "clk": round(sum(to_num(v.get("clkCnt")) for v in cst.values())),
                   # 네이버 광고시스템 화면의 ROAS 는 부가세 빼고 계산, 화면 숫자와 같게 (광고비 칸은 다른 표와 같은 기준 그대로)
                   "roas": round(raw_sales / (raw_cost / (1.1 if s.vat else 1)), 3) if raw_cost else 0}
    summary = soft_run(diagnostics, "요약 글", lambda: rule_summary({**result, "naverShown": naver_shown, "tracking": extra.get("tracking")}, s, "키워드"), [])   # 잘리기 전 전체 키워드로
    if lead_mode:
        from leads import summary_lines
        from analyze import won
        summary = soft_run(diagnostics, "문의 요약 글", lambda: summary_lines(result, lead_info, won), [])
        # 문의 1건 가치를 모를 때의 '이익'은 비교용 가상 숫자라 바깥에 내보내지 않음 (판정에만 씀)
        result["totals"].update({"profit": 0, "real": 0, "sales": 0, "realRoas": 0, "roas": 0})
    rest = soft_run(diagnostics, "쉬는 날", lambda: rest_note(daily)) if kind == "daily" and not any(a.get("type") == "balance" for a in alerts) else None
    if kind == "daily":
        red = soft_run(diagnostics, "공휴일", lambda: holiday_hint(daily), "")
        summary = soft_run(diagnostics, "요약 첫 줄", lambda: now_lines(alerts, weekly, summary, days, rest, red), summary)
    all_items: list[Item] = result.pop("items")
    # 운영사 콘솔의 점검 메모에만 남김 (실행 기록은 누구나 볼 수 있어 성과 숫자를 찍지 않음). 콘솔은 앞 20줄만 보관하므로 맨 앞에
    memo = [("클릭 분포", result.get("heldProfile")), ("문구 분포", extra.get("adProfile"))] if kind == "daily" else []
    diagnostics[:0] = [f"성과 메모 {k}: {v}" for k, v in memo if v]
    dsum = soft_run(diagnostics, "기기 설정 요약", lambda: device_summary(device_groups)) if device_groups else None
    rep = {
        **extra,
        "diagnostics": diagnostics,
        "naverShown": naver_shown,
        "summary": summary,
        "client": {"id": cid, "name": client.get("name", "")},
        **({"brandUnknown": True} if not brand_name(client.get("name", "")) and not extra.get("placeNames") else {}),
        "generatedAt": dt.datetime.now(dt.timezone(dt.timedelta(hours=9))).isoformat(timespec="minutes"),
        "kind": kind,
        "period": {"since": d(since), "until": d(until), "days": days, "lagDays": lag},
        "convBasis": {"basis": conv.basis, "name": BASIS_NAMES[conv.basis], **({"fallback": conv.fallback} if conv.fallback else {})},
        **({"lagCorrection": lag_info} if lag_info else {}),
        **({"leads": {k: v for k, v in lead_info.items() if not k.startswith("_")}} if lead_info else {}),
        "settings": {"margin": s.margin, "marginConfirmed": s.margin_confirmed, "baselineRoas": s.baseline_roas, "organic": s.organic, "minClicks": s.min_clicks, "vat": s.vat,
                     "upRatio": s.up_ratio, "downRatio": s.down_ratio, "step": s.step, "goal": s.goal, "targetRoas": s.target_roas},
        **result,
        "itemCount": len(all_items),
        **({"deviceSetup": dsum} if dsum else {}),
        "items": [it.to_dict() for it in all_items[:TABLE_LIMIT]],
        "campaigns": [c.to_dict() for c in camp_items],
        # 홈페이지가 어제 것과 견줘 '사람이 직접 바꾼 예산'을 알아봄 (그 캠페인은 4주 동안 자동으로 바꾸지 않음)
        "campBudgets": {c["nccCampaignId"]: round(to_num(c.get("dailyBudget"))) for c in campaigns
                        if c.get("useDailyBudget") and to_num(c.get("dailyBudget")) > 0},
        "daily": daily,
        **({"budgetGuard": guard} if guard else {}),     # 그런 날의 피해를 막을 하루 예산
        **({"spikeDays": spikes} if spikes else {}),      # 유난히 돈이 많이 나간 날과 까닭
        **({"rest": rest} if rest else {}),      # 원래 쉬는 날이라 0원인 것, 홈페이지가 '멈춤'으로 세지 않게
        "yesterday": yesterday,
        "suggestions": suggestions,
        "alerts": alerts,
        "hints": hints,
        "weekly": weekly,
        "_campaign_ids": list(camp_name),      # 내부용 (업로드 전에 뺌)
    }
    if kind == "daily":
        try:
            rep["setupPlan"] = setup_plan(rep)
        except Exception as e:  # noqa: BLE001, 점검표가 리포트를 막지 않게
            diagnostics.append(f"세팅 점검표 실패: {type(e).__name__}")
        try:
            from plan import build_plan
            rep["plan"] = [{**p, "firstSeen": today.isoformat()} for p in build_plan(rep)]   # 홈페이지가 어제 것과 맞춰 '며칠째'를 이어 붙임
        except Exception as e:  # noqa: BLE001, 계획표가 리포트를 막지 않게
            diagnostics.append(f"실행 계획표 실패: {type(e).__name__}")
    return rep
