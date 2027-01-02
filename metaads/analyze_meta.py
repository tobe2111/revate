"""메타 광고 성과 → 실제 이익 · 판정 · 소재 피로도 · 예산 옮기기 제안.

판정 기준은 네이버 리포트(naverads/analyze.py)와 같습니다.
  실제 이익     = 인정 매출 × (1 − 자연구매%) × 마진율 − 광고비(부가세 포함)
  손익분기 ROAS = 1 ÷ 마진율
메타에서 다른 점
  - 인정 매출: 기본은 '광고를 누르고 7일 안에 산 것'만. 메타 화면 매출에는 '보기만 하고 산 것'이 섞여 있음.
  - 판단 단위: 광고(소재) · 광고세트. 예산은 광고세트(또는 캠페인)에 걸려 있어 예산 제안은 광고세트 기준.
  - 소재 피로도: 같은 사람에게 너무 자주 보여서 클릭률이 떨어지는 소재를 찾아 교체를 권함.
"""

from __future__ import annotations

import copy
import datetime as dt
import math
import sys
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "naverads"))

from alerts import SPIKE_BASE_DAYS, planned_rest, usual_days  # noqa: E402
from analyze import Item, Settings, evaluate, judge, judge_efficiency, set_verdict, VERDICT_ORDER  # noqa: E402

FATIGUE_FREQ = 2.5        # 최근 7일에 한 사람이 평균 2.5번 넘게 봤고
FATIGUE_CTR_DROP = 0.25   # 클릭률이 그 전 7일보다 25% 넘게 떨어졌으면 → 소재 피로
HIGH_FREQ = 4.0           # 클릭률은 버텨도 7일 빈도가 이만큼이면 주의
MIN_WINDOW_IMP = 2000     # 노출이 이보다 적으면 피로도 판단 안 함
MARGIN_LOW, MARGIN_HIGH = 15.0, 60.0      # 마진율을 모를 때 빠듯하게 · 후하게 잡아 보는 값 (구글과 같은 기준)
BUDGET_STEP_MAX = 0.2     # 메타는 예산을 한 번에 20% 넘게 바꾸면 학습이 다시 시작될 수 있음
# 가상 새 광고세트 8,000개 × 60일: 본전 이상인 광고를 우연 때문에 끄는 일이 20~34% → 3~8% 로 줄고 이익도 늘었음 (2027-01-02)
# 지쳐 가는 광고: 28일 평균은 좋아 보여도 최근 DROP_DAYS 일이 뚜렷한 손해면 먼저 줄이고, 아주 뚜렷하면 끔 (다른 광고는 그대로일 때만).
# 가상 광고세트 6,000개 × 90일 × 2번: 지치는 광고가 많으면 이익 약 +4%, 지치지 않으면 그대로 (2027-01-02)
DROP_DAYS = 10
DROP_STOP_CHANCE = 0.01   # 본전인 광고가 우연히 이만큼 덜 팔릴 확률이 이보다 작고
DROP_OTHERS = 0.75        # 같은 기간 다른 광고는 평소의 이만큼은 팔렸을 때만 봄 (다 같이 떨어졌으면 비수기 · 추적 문제일 수 있고, 줄인 예산은 되찾기 어려움)
STOP_CHANCE = 0.1         # 본전인 광고가 우연히 이만큼 덜 팔릴 확률이 이보다 작을 때만 끔
VIEW_SHARE_WARN = 0.3     # 구매 중 '보기만 하고 산 것' 비율이 이 이상이면 알림
# 구매가 목적이 아닌 캠페인 (인지도 · 도달 · 동영상 조회 · 참여) — 구매로 이익을 따지면 늘 '중단'이 나와 판단하지 않음
NON_SALES = {"OUTCOME_AWARENESS", "BRAND_AWARENESS", "REACH", "VIDEO_VIEWS", "OUTCOME_ENGAGEMENT",
             "POST_ENGAGEMENT", "PAGE_LIKES", "EVENT_RESPONSES"}
# 상담 신청(잠재 고객)이 목적인 캠페인 — 구매가 아니라 신청 건수 · 신청 1건당 비용으로 판단
LEAD_OBJECTIVES = {"OUTCOME_LEADS", "LEAD_GENERATION"}
# 메타는 입찰가보다 예산으로 조절 — 할 일 문구를 메타에 맞게. 예산은 광고세트에, 소재는 비중으로.
ACTION = {
    "adset": {"증액": "하루 예산 +{p}% (한 번에 20% 이내)", "유지": "지금처럼 유지", "감액": "하루 예산 −{p}%",
              "중단 검토": "광고세트 끄기 검토", "판단 보류": "데이터가 더 쌓이면 판단"},
    "campaign": {"증액": "캠페인 하루 예산 +{p}% (한 번에 20% 이내)", "유지": "지금처럼 유지", "감액": "캠페인 하루 예산 −{p}%",
                 "중단 검토": "캠페인 예산을 줄이고 안의 광고세트를 확인", "판단 보류": "데이터가 더 쌓이면 판단"},
    "ad": {"증액": "잘 되는 소재 — 비슷한 소재를 더 만들기", "유지": "지금처럼 유지", "감액": "같은 세트의 더 나은 소재에 밀리는지 확인",
           "중단 검토": "이 소재 끄기 검토", "판단 보류": "데이터가 더 쌓이면 판단"},
}


def _ctr(x: dict) -> float:
    return x["link_clk"] / x["imp"] if x.get("imp") else 0.0


def _item(key: str, name: str, level: str, rows: list[dict], basis: str) -> Item:
    it = Item(id=key, name=name, level=level, campaign=rows[0]["campaign"], adgroup=rows[0]["adset"],
              campaign_id=rows[0]["campaign_id"], adgroup_id=rows[0]["adset_id"])
    it.extra["objective"] = rows[0].get("objective", "")
    view_conv = view_val = lead_c = lead_v = 0.0
    for r in rows:
        it.cost += r["spend"]; it.imp += r["imp"]; it.clk += r["link_clk"]
        it.conv += r["conv_click"]; it.sales += r["value_click"]
        view_conv += r["conv_view"]; view_val += r["value_view"]
        lead_c += r.get("lead_click", 0); lead_v += r.get("lead_view", 0)
    it.extra["leadCount"] = lead_c + (lead_v if basis == "all" else 0)
    if basis == "all":
        it.conv += view_conv; it.sales += view_val
    it.extra.update(metaSales=it.sales + (0 if basis == "all" else view_val),
                    viewSales=view_val, viewConv=view_conv,
                    ctr=round(it.clk / it.imp, 4) if it.imp else 0)
    return it


GONE_DAYS = 3             # 이만큼 한 번도 안 나간 소재는 꺼진 것으로 봄


def still_running(daily: list[dict]) -> set:
    """최근 GONE_DAYS 일에 한 번이라도 나간 소재 번호. 꺼졌거나 메타가 더는 내보내지 않는 소재는 빠짐."""
    last = max((r["date"] for r in daily), default="")
    if not last:
        return set()
    since = (dt.date.fromisoformat(last) - dt.timedelta(days=GONE_DAYS - 1)).isoformat()
    return {r["ad_id"] for r in daily if r["date"] >= since and (r["imp"] > 0 or r["spend"] > 0)}


def split_running(groups: dict[str, list[dict]], on: set, name: str, level: str, basis: str) -> tuple[list[Item], dict]:
    """(판단할 항목들, {번호: 전체 숫자 항목}). 꺼졌거나 이번에 끌 소재가 섞인 세트 · 캠페인은 계속 나갈 소재(on)의
    성과로만 판단: 나쁜 소재의 손해 때문에 좋은 소재까지 줄이거나 통째로 끄지 않게. 모두 나쁘면 전체로 판단. 화면의 숫자는 전체 그대로(whole)."""
    items, whole = [], {}
    for k, v in groups.items():
        live = [r for r in v if r["ad_id"] in on]
        if live and len(live) < len(v):
            whole[k] = _item(k, v[0][name], level, v, basis)
        items.append(_item(k, v[0][name], level, live or v, basis))
    return items, whole


TRACK_DAYS = 4            # 구매 추적 고장 의심: 최근 이만큼의 클릭당 매출을 평소와 견줌 (구글과 같은 기준)
TRACK_MIN_CLICKS = 150
TRACK_DROP = 0.2


def tracking_check(daily: list[dict], basis: str = "click") -> dict:
    """클릭은 평소대로인데 최근 며칠 구매 매출이 거의 0 이면, 장사가 아니라 픽셀 · 결제 페이지 고장일 수 있음.
    그 상태로 판단하면 모든 광고를 '손해'로 보고 줄이자고 하게 되므로 알아차려서 멈춤. 상담 신청 광고는 보지 않음."""
    by: dict[str, list[float]] = {}
    for r in daily:
        d = by.setdefault(r["date"], [0.0, 0.0])
        d[0] += r["link_clk"]
        d[1] += r["value_click"] + (r["value_view"] if basis == "all" else 0)
    days = [by[k] for k in sorted(by)]
    info = {"suspect": False}
    if len(days) <= TRACK_DAYS + 7:
        return info
    old, new = days[:-TRACK_DAYS], days[-TRACK_DAYS:]
    oc, os_ = sum(x[0] for x in old), sum(x[1] for x in old)
    rc, rs = sum(x[0] for x in new), sum(x[1] for x in new)
    if rc < TRACK_MIN_CLICKS or oc <= 0 or os_ <= 0:
        return info
    ratio = (rs / rc) / (os_ / oc)
    info.update(ratio=round(ratio, 3), recentClicks=round(rc), since=sorted(by)[-TRACK_DAYS], suspect=ratio < TRACK_DROP)
    return info


GAP_DAYS = 3              # 클릭은 있는데 결과가 이만큼 이어서 0건이고
GAP_EXPECT = 8            # 평소대로면 이만큼은 나왔어야 하면 '잡히지 않은 기간' (우연히 0건일 확률 0.03%)


def blind_runs(rows: list[dict], lead: bool, basis: str = "click") -> list[dict]:
    """구매(신청)가 아예 잡히지 않은 기간 [{since, until, days, clicks, open}]. open = 어제까지 이어짐.
    고친 뒤에도 그 날들이 28일 안에 남아 멀쩡한 광고가 손해로 보이므로, 판단에서 빼려고 찾음."""
    k = "lead" if lead else "conv"
    by: dict[str, list[float]] = {}
    for r in rows:
        d = by.setdefault(r["date"], [0.0, 0.0])
        d[0] += r["link_clk"]
        d[1] += r.get(f"{k}_click", 0) + (r.get(f"{k}_view", 0) if basis == "all" else 0)
    days = [(d, *by[d]) for d in sorted(by) if by[d][0] > 0]
    total, clicks = sum(x[2] for x in days), sum(x[1] for x in days)
    out, run = [], []
    for x in [*days, None]:
        if x and x[2] <= 0:
            run.append(x)
            continue
        c = sum(y[1] for y in run)
        if len(run) >= GAP_DAYS and clicks > c and c * total / (clicks - c) >= GAP_EXPECT:
            out.append({"since": run[0][0], "until": run[-1][0], "days": len(run), "clicks": round(c), "open": x is None})
        run = []
    return out


def _day(iso: str) -> str:
    return f"{int(iso[5:7])}월 {int(iso[8:10])}일"


SPIKE_RATIO = 2.0         # 어제 광고비가 그 전에 광고가 나간 최근 7일 평균의 이 배 이상이면 '광고비 급증' (구글 · 네이버와 같은 기준)
SPIKE_MIN_COST = 10_000   # 작은 금액의 흔들림은 무시
STOP_ACTIVE_DAYS = 5      # 직전 7일 중 이만큼 돈이 나간 계정이 어제 0원이면 '광고 멈춤'


def find_alerts(daily: list[dict], until: str = "") -> list[dict]:
    """그날 바로 알아야 하는 일. 메타는 돈이 안 나간 날은 행이 아예 없어서, 날짜를 채워 0원으로 봄."""
    by: dict[str, list[float]] = {}
    for r in daily:
        d = by.setdefault(r["date"], [0.0, 0.0])
        d[0] += r["spend"]
        d[1] += r.get("link_clk", 0)
    last = until or max(by, default="")
    if not last or len(by) < 2:
        return []
    try:
        y_day = dt.date.fromisoformat(last)
    except ValueError:
        return []
    y = by.get(last, [0.0, 0.0])
    # '평소'는 광고가 나간 최근 7일 (구글 · 네이버와 같은 셈). 직전 7일만 보면 일주일 쉬었다 켠 뒤 하루 이틀 치와만 견줘 급증으로 울림
    base = usual_days([{"date": k, "cost": v[0]} for k, v in sorted(by.items()) if k < last] + [{"date": last, "cost": y[0]}])
    avg = sum(d["cost"] for d in base) / len(base) if len(base) >= SPIKE_BASE_DAYS else 0
    out: list[dict] = []
    if avg > 0 and y[0] >= SPIKE_MIN_COST and y[0] >= avg * SPIKE_RATIO:
        out.append({"type": "spike", "level": "높음", "ratio": round(y[0] / avg, 2), "date": last,
                    "title": f"어제 광고비가 평소의 {y[0] / avg:.1f}배",
                    "detail": f"어제 {round(y[0]):,}원 (그 전에 광고가 나간 {len(base)}일 평균 {round(avg):,}원). 예산 · 입찰을 누가 바꿨는지 메타 광고 관리자의 "
                              "'기록'에서 확인해 주세요. 그동안 예산을 늘리는 판단은 '유지'로 쉬어 갑니다."})
    n, first = 0, min(by)                        # 며칠째 0원인지. 첫날만 보면 다음 날부터 조용해짐 (구글에서 실제로 열흘 놓침)
    at = lambda k: by.get((y_day - dt.timedelta(days=k)).isoformat(), [0.0, 0.0])      # noqa: E731
    while (y_day - dt.timedelta(days=n)).isoformat() >= first and not any(v > 0 for v in at(n)):
        n += 1
    before = [at(n + k) for k in range(7)]
    days = [{"date": (y_day - dt.timedelta(days=k)).isoformat(), "cost": at(k)[0], "clk": at(k)[1]}
            for k in range((y_day - dt.date.fromisoformat(first)).days, -1, -1)]
    if n and sum(1 for x in before if x[0] > 0) >= STOP_ACTIVE_DAYS and not planned_rest(days, n):      # 늘 쉬는 요일 · 공휴일에 쉰 것은 멈춤이 아님
        end = y_day - dt.timedelta(days=n)
        out.append({"type": "stopped", "level": "높음", "date": (end + dt.timedelta(days=1)).isoformat(), "days": n,
                    "title": "어제 광고가 한 번도 집행되지 않았습니다" if n == 1 else f"광고가 {n}일째 나가지 않고 있습니다",
                    "detail": ("" if n == 1 else f"{end.month}월 {end.day}일까지 하루 평균 {round(sum(x[0] for x in before) / sum(1 for x in before if x[0] > 0)):,}원씩 쓰다가 멈췄습니다. ") +
                              "결제 수단 문제, 광고 검토 거절, 광고세트 꺼짐 중 하나일 가능성이 큽니다. 메타 광고 관리자의 알림을 확인해 주세요."})
    return out


def is_lead(it: Item) -> bool:
    """상담 신청 광고인지: 캠페인 목적이 '잠재 고객'이거나, 구매는 없고 신청만 있음."""
    if it.extra.get("objective") in LEAD_OBJECTIVES:
        return True
    return it.conv <= 0 and it.sales <= 0 and it.extra.get("leadCount", 0) > 0


def apply_leads(ads: list[Item], sets: list[Item], s: Settings) -> dict | None:
    """신청 광고는 신청 1건을 돈으로 바꿔 이익 판단에 넣음 (네이버 문의 추적과 같은 방식).
    신청 1건 가치(매출 기준)를 알려 주면 그 값, 모르면 '평균 신청 단가에서 손익분기'가 되는 값 —
    그러면 평균보다 싸게 받는 소재가 증액, 비싸게 받는 소재가 감액으로 나옴."""
    lead_ads = [i for i in ads if is_lead(i)]
    if not lead_ads:
        return None
    vat = 1.1 if s.vat else 1.0
    n_all = sum(i.extra["leadCount"] for i in lead_ads)
    cost_all = sum(i.cost for i in lead_ads) * vat
    per_lead, source = float(s.lead_value or 0), "manual"
    if per_lead <= 0:
        per_lead = (cost_all / n_all) / (s.margin / 100) if n_all else 0
        source = "implied"
    for it in lead_ads + [x for x in sets if is_lead(x)]:
        n = it.extra["leadCount"]
        it.conv, it.sales = n, n * per_lead
        it.extra["leads"] = round(n, 1)
        it.extra["isLead"] = True
    return {"count": round(n_all, 1), "cost": round(cost_all), "cpl": round(cost_all / n_all) if n_all else 0,
            "perLead": round(per_lead), "valueSource": source, "ads": len(lead_ads)}


def margin_proof(it: Item, s: Settings) -> bool:
    """마진율을 고객에게 확인하지 않은 계정: 15% 로 잡아도 늘릴 만한 것만 늘리고, 60% 로 잡아도 손해인 것만 줄임.
    아니면 '유지'로 바꾸고 False (30% 가정만 믿고 예산을 바꾸지 않게)."""
    down = ("감액", "중단 검토")
    if it.verdict == "증액":
        ok = judge(replace(it, be=100 / MARGIN_LOW), s) == "증액"
    elif it.verdict in down:
        ok = judge(replace(it, be=100 / MARGIN_HIGH), s) in down
    else:
        return True
    if not ok:
        set_verdict(it, "유지", s, "마진율에 따라 결론이 달라져, 마진율을 넣은 뒤 판단")
    return ok


def raise_proof(it: Item, s: Settings) -> bool:
    """구매 몇 건이 우연히 몰린 달에 예산을 늘리지 않음: 구매 n건에서 우연의 폭(√n건)을 빼고도 늘릴 기준을 넘을 때만.
    아니면 '유지'로 바꾸고 False. 매출 성장이 목표인 고객은 덜 남겨도 키우기로 한 것이라 그대로 둠.
    가상 광고세트 6,000개 × 90일에서 예산을 늘려 얻는 이익이 포화 정도와 상관없이 예전보다 같거나 나았음. 기준 자체를 1.5배로
    올리는 안은 손익분기의 1.7배쯤 버는 광고까지 막아 모의 운영에서 손해라 쓰지 않음 (2027-01-02)"""
    if it.verdict != "증액" or s.growth or it.conv <= 0:
        return True
    if it.real_roas / it.be * (1 - min(1.0, it.conv ** -0.5)) >= s.up_line:
        return True
    set_verdict(it, "유지", s, "잘되고 있지만 우연히 좋았던 기간일 수 있어, 결과가 더 쌓인 뒤에 늘림")
    return False


def at_most(n: float, mean: float) -> float:
    """평균 mean 건 팔릴 광고가 우연히 n건 이하로 팔릴 확률 (푸아송)."""
    return sum(math.exp(k * math.log(mean) - mean - math.lgamma(k + 1)) for k in range(int(n) + 1)) if mean > 0 else 1.0


def stop_proof(it: Item, s: Settings, per_conv: float) -> bool:
    """본전인 광고도 운이 나쁘면 이만큼 덜 팔릴 수 있으면 끄지 않고 '감액'으로 바꾸고 False. 한 번 끄면 다시 배울 기회가 없음.
    per_conv: 같은 종류 광고의 결과 1건 평균 매출 (아직 한 건도 없는 광고에 씀). 0건이면 본전에 필요한 광고비의 2.3배를 쓴 뒤에 끔."""
    if it.verdict != "중단 검토":
        return True
    value = (it.sales / it.conv if it.conv > 0 and it.sales > 0 else per_conv) * (1 - s.organic / 100) * (1 - s.refund / 100)
    if value <= 0 or at_most(it.conv, it.cost * it.be / value) < STOP_CHANCE:
        return True
    set_verdict(it, "감액", s, "손해로 보이지만 아직 결과가 적어 우연일 수 있음, 끄지 않고 더 지켜봄")
    return False


def prove_stops(items: list[Item], ads: list[Item], s: Settings) -> None:
    for lead in (False, True):
        same = [i for i in ads if bool(i.extra.get("isLead")) == lead]
        n = sum(i.conv for i in same)
        for it in items:
            if bool(it.extra.get("isLead")) == lead:
                stop_proof(it, s, sum(i.sales for i in same) / n if n else 0)


def recent_drop(items: list[Item], rows_of, ads: list[Item], daily: list[dict], s: Settings, basis: str) -> None:
    """최근 DROP_DAYS 일만 따로 봐서, 평균에 가려진 손해를 찾음. rows_of(it): 그 항목을 판단하는 데 쓴 날짜별 행."""
    last = max((r["date"] for r in daily), default="")
    if not last or not s.margin_confirmed:
        return
    since = (dt.date.fromisoformat(last) - dt.timedelta(days=DROP_DAYS - 1)).isoformat()
    lead_of = {i.id: bool(i.extra.get("isLead")) for i in ads}
    keep = (1 - s.organic / 100) * (1 - s.refund / 100)

    def total(rows, lead):      # (결과 수, 광고비)
        kind = "lead" if lead else "conv"
        return (sum(r.get(kind + "_click", 0) + (r.get(kind + "_view", 0) if basis == "all" else 0) for r in rows),
                sum(r["spend"] for r in rows) * (1.1 if s.vat else 1.0))

    for it in items:
        if it.verdict not in ("증액", "유지", "감액") or it.conv <= 0 or it.sales <= 0:
            continue
        lead, mine = bool(it.extra.get("isLead")), rows_of(it)
        n, cost = total([r for r in mine if r["date"] >= since], lead)
        need = cost * it.be / (it.sales / it.conv * keep) if keep > 0 else 0      # 본전이려면 팔렸어야 할 건수
        if n >= need or at_most(n, need) >= STOP_CHANCE:
            continue
        ids = {r["ad_id"] for r in mine}
        rest = [r for r in daily if r["ad_id"] not in ids and lead_of.get(r["ad_id"]) == lead]
        n_all, c_all = total([r for r in rest if r["date"] < since], lead)      # 평소 = 최근을 뺀 앞 기간 (섞으면 다 같이 떨어진 것이 가려짐)
        n_new, c_new = total([r for r in rest if r["date"] >= since], lead)
        usual = n_all / c_all * c_new if c_all else 0
        if usual < 5 or n_new < usual * DROP_OTHERS:      # 다 같이 떨어졌거나 견줄 광고가 없으면 전체 기간으로만 판단
            continue
        if n < need * s.down_ratio and at_most(n, need) < DROP_STOP_CHANCE:
            set_verdict(it, "중단 검토", s, f"다른 광고는 그대로인데 최근 {DROP_DAYS}일 성과만 크게 떨어져 손해")
        else:
            set_verdict(it, "감액", s, f"전체 기간은 괜찮아 보여도 최근 {DROP_DAYS}일은 손해" if it.verdict != "감액" else it.note)


def losing_ads(ads: list[Item], by_ad: dict[str, list[dict]], daily: list[dict], s: Settings, basis: str) -> set:
    """이번에 끄라고 할 소재 번호 (ads 는 건드리지 않음). 세트는 이 소재들을 뺀 나머지로 판단."""
    ads = copy.deepcopy(ads)
    apply_leads(ads, [], s)
    if not any(i.conv > 0 or i.sales > 0 for i in ads):
        return set()
    for it in ads:
        evaluate(it, s)
    prove_stops(ads, ads, s)
    recent_drop(ads, lambda it: by_ad[it.id], ads, daily, s, basis)
    return {i.id for i in ads if i.verdict == "중단 검토"}


def fatigue(recent: dict | None, prior: dict | None) -> dict | None:
    """최근 7일 vs 그 전 7일. 피로면 {freq, ctrBefore, ctrNow, level} 반환."""
    if not recent or recent["imp"] < MIN_WINDOW_IMP:
        return None
    freq = recent.get("freq") or (recent["imp"] / recent["reach"] if recent.get("reach") else 0)
    now = _ctr(recent)
    if prior and prior["imp"] >= MIN_WINDOW_IMP:
        before = _ctr(prior)
        if freq >= FATIGUE_FREQ and before > 0 and now <= before * (1 - FATIGUE_CTR_DROP):
            return {"level": "교체", "freq": round(freq, 1), "ctrBefore": round(before, 4), "ctrNow": round(now, 4)}
    if freq >= HIGH_FREQ:
        return {"level": "주의", "freq": round(freq, 1), "ctrBefore": None, "ctrNow": round(now, 4)}
    return None


def budget_moves(adsets: list[Item], days: int, step: float) -> tuple[list[dict], float]:
    """손해 광고세트에서 뺀 하루 예산을 잘 되는 세트로 (한 세트에 +20% 까지). 남는 돈은 '아끼기'."""
    step = min(step, BUDGET_STEP_MAX)
    days = max(days, 1)
    give = []
    for a in adsets:
        per_day = a.cost / days
        if a.verdict == "중단 검토":
            give.append([a, per_day])
        elif a.verdict == "감액":
            give.append([a, per_day * step])
    take = [[a, a.cost / days * step] for a in sorted(
        (x for x in adsets if x.verdict == "증액"), key=lambda x: x.real_roas, reverse=True)]
    moves = []
    for g in give:
        for t in take:
            amt = min(g[1], t[1])
            if amt < 1000:      # 하루 천 원 미만은 제안하지 않음
                continue
            moves.append({"from": g[0].name, "to": t[0].name, "perDay": round(amt, -2)})
            g[1] -= amt; t[1] -= amt
    saved = sum(g[1] for g in give)
    return moves, round(saved, -2)


def analyze(daily: list[dict], recent: list[dict], prior: list[dict], s: Settings, *,
            basis: str = "click", since: str = "", until: str = "", account: dict | None = None, find_gaps: bool = True) -> dict:
    """daily: 광고별·하루별 행, recent/prior: 광고별 최근 7일 / 그 전 7일 합계 행 (meta_api.normalize 형식)."""
    every = list(daily)
    by_ad: dict[str, list[dict]] = {}
    by_set: dict[str, list[dict]] = {}
    by_camp: dict[str, list[dict]] = {}
    days_seen = set()
    for r in daily:
        by_ad.setdefault(r["ad_id"], []).append(r)
        by_set.setdefault(r["adset_id"], []).append(r)
        if r.get("campaign_id"):
            by_camp.setdefault(r["campaign_id"], []).append(r)
        days_seen.add(r["date"])
    ads = [_item(k, v[0]["ad"], "ad", v, basis) for k, v in by_ad.items()]
    running = still_running(daily)
    losing = losing_ads(ads, by_ad, daily, s, basis) & running
    on = running - losing
    cleaning = {k for g in (by_set, by_camp) for k, v in g.items() if any(r["ad_id"] in losing for r in v) and any(r["ad_id"] in on for r in v)}
    sets, whole_sets = split_running(by_set, on, "adset", "adset", basis)
    camps, whole_camps = split_running(by_camp, on, "campaign", "campaign", basis)     # 예산을 캠페인에 건 경우의 판단 단위
    whole = [*whole_sets.values(), *whole_camps.values()]
    for c in camps + list(whole_camps.values()):
        c.adgroup = c.adgroup_id = ""
    lead_info = apply_leads(ads, sets + camps + whole, s)
    has_conv = any(i.conv > 0 or i.sales > 0 for i in ads)
    for it in ads + sets + camps:
        evaluate(it, s)
        if it.extra.get("isLead"):
            n = it.extra["leads"]
            it.extra["cpl"] = round(it.cost / n) if n else None      # evaluate 뒤라 부가세 포함
            if lead_info and lead_info["valueSource"] == "implied":
                it.note = " · ".join(x for x in (it.note, "신청 1건 가치를 몰라 평균 신청 단가와 비교") if x)
    margin_held = 0
    if has_conv and not s.margin_confirmed:
        implied = bool(lead_info and lead_info["valueSource"] == "implied")     # 평균 신청 단가끼리 견주는 것은 마진과 상관없음
        held_items = [it for it in ads + sets + camps if not (implied and it.extra.get("isLead")) and not margin_proof(it, s)]
        margin_held = sum(1 for it in held_items if it.level != "campaign")      # 건수는 지금처럼 광고세트 · 소재만 셈
    if has_conv:
        prove_stops(ads + sets + camps, ads, s)
        groups = {"ad": by_ad, "adset": by_set, "campaign": by_camp}

        def judged(it):
            rows = groups[it.level][it.id]
            return rows if it.level == "ad" else [r for r in rows if r["ad_id"] in on] or rows

        recent_drop(ads + sets + camps, judged, ads, daily, s, basis)
        for it in sets + camps:
            if not (it.extra.get("isLead") and lead_info and lead_info["valueSource"] == "implied"):      # 평균 단가끼리 견주는 것은 이익을 모름
                raise_proof(it, s)
            if it.verdict == "증액" and it.id in cleaning:
                set_verdict(it, "유지", s, "안의 손해 나는 소재부터 끄고, 그 결과를 본 뒤 늘림")
    if not has_conv:
        judge_efficiency(ads, s)
        judge_efficiency(sets, s)
        judge_efficiency(camps, s)
    for it in ads + sets + camps:
        if it.extra.get("objective") in NON_SALES:
            set_verdict(it, "판단 보류", s, "구매가 목적이 아닌 캠페인(인지도·도달 등)이라 구매 이익으로 판단하지 않음")

    rmap = {r["ad_id"]: r for r in recent}
    pmap = {r["ad_id"]: r for r in prior}
    tired = []
    for it in ads:
        f = fatigue(rmap.get(it.id), pmap.get(it.id))
        if not f:
            continue
        it.extra["fatigue"] = f
        if f["level"] == "교체":
            tired.append(it)
            note = (f"소재 피로: 7일 동안 1명이 평균 {f['freq']}번 봄, 클릭률 "
                    f"{f['ctrBefore'] * 100:.2f}% → {f['ctrNow'] * 100:.2f}% · 새 소재로 교체 권장")
            # 지친 소재에 돈을 더 넣으면 같은 사람에게 더 자주 보일 뿐 — 증액 대신 유지 + 교체
            set_verdict(it, "유지" if it.verdict == "증액" else it.verdict, s, note)
        else:
            it.note = " · ".join(x for x in (it.note, f"7일 빈도 {f['freq']}회 — 피로 조짐 지켜보기") if x)

    # 구매 추적 고장 의심이면 구매 광고의 '줄이기 · 끄기' 판단을 보류 (고친 뒤 다시 판단). 예산 옮기기도 이 판정을 따라 멈춤
    track = tracking_check(daily, basis) if has_conv else {"suspect": False}
    lead_ad = {i.id for i in ads if i.extra.get("isLead")}
    off_ad = {i.id for i in ads if i.extra.get("objective") in NON_SALES}
    gaps = []
    for lead in (False, True) if find_gaps else ():
        gaps += [{**g, "lead": lead} for g in blind_runs([r for r in daily if (r["ad_id"] in lead_ad) == lead and r["ad_id"] not in off_ad], lead, basis)]
    now_blind = next((g for g in gaps if g["open"]), None)
    if now_blind and not track["suspect"]:
        track = {"suspect": True, "ratio": 0, "recentClicks": now_blind["clicks"], "since": now_blind["since"]}
    if track["suspect"]:
        track.update(lead=bool(now_blind and now_blind["lead"]), **({"since": now_blind["since"], "recentClicks": now_blind["clicks"]} if now_blind else {}))
    gaps = [g for g in gaps if not g["open"]]
    track["gaps"] = [{k: g[k] for k in ("since", "until", "days", "lead")} for g in gaps]
    what = "상담 신청" if track.get("lead") else "구매"
    held = 0
    if track["suspect"]:
        for it in ads + sets + camps:
            if bool(it.extra.get("isLead")) == track["lead"] and it.verdict in ("감액", "중단 검토"):
                set_verdict(it, "판단 보류", s, f"{what}이 갑자기 거의 잡히지 않아 추적 고장일 수 있음, 고친 뒤 다시 판단".replace("구매이", "구매가"))
                held += it.level != "campaign"

    # 어제 광고비가 튀었으면 늘리는 판단은 '유지'로 쉼 (원인을 모른 채 더 쓰게 하지 않음). 줄이기 판단은 그대로
    alerts = find_alerts(daily, until)
    held_grow = 0
    if alerts:
        why = "어제 광고비가 평소보다 크게 튀어, 원인을 확인할 때까지 늘리지 않음" if any(a["type"] == "spike" for a in alerts) else "광고가 멈춰 있어, 다시 나갈 때까지 늘리지 않음"
        for it in ads + sets + camps:
            if it.verdict == "증액":
                set_verdict(it, "유지", s, why)
                held_grow += it.level != "campaign"

    for it in whole:
        evaluate(it, s)
    for group, full in ((sets, whole_sets), (camps, whole_camps)):
        for i, it in enumerate(group):
            w = full.get(it.id)
            if w:
                old = w.verdict
                w.verdict, w.note = it.verdict, it.note
                if old != it.verdict:
                    w.note = " · ".join(x for x in (it.note, "손해 나는 소재만 끄고, 남는 소재의 성과로 판단" if it.id in cleaning else "꺼진 소재는 빼고 지금 나가는 소재의 성과로 판단") if x)
                w.extra.update(runRoas=round(it.real_roas, 4), **({"cpl": round(w.cost / w.extra["leads"])} if w.extra.get("leads") else {}))
                group[i] = w

    pstep = round(min(s.step, BUDGET_STEP_MAX) * 100)
    for it in ads + sets + camps:
        it.action = ACTION[it.level][it.verdict].format(p=pstep)
    for it in tired:
        it.action = "같은 메시지, 새 이미지·영상으로 교체"

    days = len(days_seen) or 1
    # 쇼핑(구매) 세트와 상담 신청 세트는 돈의 잣대가 달라(신청 가치는 추정일 수 있음) 같은 종류끼리만 옮김
    moves, saved = budget_moves([x for x in sets if not x.extra.get("isLead")], days, s.step)
    m2, s2 = budget_moves([x for x in sets if x.extra.get("isLead")], days, s.step)
    moves, saved = moves + m2, saved + s2

    cost = sum(i.cost for i in ads)
    # 머리 숫자(ROAS · 이익)는 구매 광고만. 신청 광고는 따로 (신청 가치를 추정했을 땐 이익에 넣지 않음)
    buy_ads = [i for i in ads if not i.extra.get("isLead")]
    lead_ads = [i for i in ads if i.extra.get("isLead")]
    buy_cost = sum(i.cost for i in buy_ads)
    meta_sales = sum(i.extra["metaSales"] for i in ads)
    view_sales = sum(i.extra["viewSales"] for i in ads)
    click_sales = meta_sales - view_sales
    real = sum(i.real for i in buy_ads)
    profit = sum(i.profit for i in buy_ads) if has_conv else 0
    lead_profit = sum(i.profit for i in lead_ads) if lead_info and lead_info["valueSource"] == "manual" else 0
    loss_cost = sum(i.cost for i in ads if i.verdict in ("중단 검토", "감액"))
    view_share = view_sales / meta_sales if meta_sales else 0

    insights = []
    if track["suspect"]:
        if track["lead"]:
            title = "상담 신청이 갑자기 잡히지 않습니다. 신청서와 픽셀을 먼저 확인해 주세요"
            detail = (f"{_day(track['since'])}부터 클릭은 {track['recentClicks']:,}번 있었는데 신청이 0건입니다. 휴대폰으로 직접 신청해 보고, "
                      "신청서 오류 · 알림 번호 · 메타 픽셀을 확인해 주세요.")
        else:
            title = "구매가 갑자기 거의 잡히지 않습니다. 픽셀 · 결제 페이지를 먼저 확인해 주세요"
            detail = (f"{_day(track['since'])}부터 클릭은 {track['recentClicks']:,}번으로 평소대로인데, " +
                      ("구매가 0건입니다. " if not track["ratio"] else f"클릭당 매출이 평소의 {track['ratio'] * 100:.0f}% 입니다. ") +
                      "직접 주문해 보고, 메타 픽셀 · 전환 API · 결제 완료 페이지 · 품절을 확인해 주세요.")
        hold = f" 잘못된 숫자로 줄이지 않도록 줄이기 · 끄기 판단 {held}건을 보류했습니다." if held else ""
        insights.append({"type": "tracking_drop", "title": title, "detail": detail + hold})
        alerts.append({"type": "tracking", "level": "높음", "date": track["since"], "title": title, "detail": detail})
    for g in gaps:
        insights.append({"type": "tracking_gap", "title": f"{_day(g['since'])}부터 {g['days']}일 동안 {'상담 신청이' if g['lead'] else '구매가'} 잡히지 않았습니다",
                         "detail": "그 기간에 클릭은 평소처럼 있었습니다. 광고가 나빠진 것이 아니라 기록이 빠진 것으로 보여, 광고마다의 판단에서는 그 날들을 뺐습니다. "
                                   "위의 합계에는 들어 있어 실제보다 나빠 보일 수 있습니다."})
    if has_conv and view_share >= VIEW_SHARE_WARN:
        insights.append({"type": "view", "title": f"메타 매출의 {round(view_share * 100)}%는 '보기만 하고 산' 구매",
                         "detail": "광고를 누르지 않고 보기만 한 뒤 하루 안에 산 구매도 메타는 광고 덕으로 셉니다. "
                                   "광고가 없어도 샀을 사람이 많이 섞여 있을 수 있어, 이 리포트는 '누르고 산' 구매만 인정했습니다."})
    if lead_info:
        ranked = sorted((i for i in ads if i.extra.get("isLead") and i.extra.get("cpl")), key=lambda i: i.extra["cpl"])
        best = f" 가장 싸게 받는 소재는 '{ranked[0].name}'(건당 {ranked[0].extra['cpl']:,}원)" if ranked else ""
        worst = (f", 가장 비싼 소재는 '{ranked[-1].name}'(건당 {ranked[-1].extra['cpl']:,}원)입니다."
                 if len(ranked) > 1 else "입니다." if ranked else "")
        tail = ("" if lead_info["valueSource"] == "manual" else
                " 신청 1건이 평균 얼마의 매출이 되는지(계약률 × 계약 금액) 알려 주시면 실제 이익까지 계산합니다.")
        insights.append({"type": "leads", "title": f"상담 신청 {round(lead_info['count']):,}건 · 건당 {lead_info['cpl']:,}원" if lead_info["count"] else "아직 상담 신청이 없습니다",
                         "detail": (best + worst + tail).strip() if lead_info["count"] else
                                   "막 시작했다면 며칠은 지켜봐 주세요. 사흘 넘게 0건이면 직접 신청해 보고, 메타에 잡히는지부터 확인하세요."})
    if tired:
        insights.append({"type": "fatigue", "title": f"지친 소재 {len(tired)}개",
                         "detail": "같은 사람에게 너무 자주 보여 클릭률이 떨어졌습니다. 같은 메시지를 새 이미지·영상으로 바꿔 보세요: "
                                   + ", ".join(t.name for t in tired[:5])})
    if moves:
        insights.append({"type": "budget", "title": "예산 옮기기 제안",
                         "detail": " / ".join(f"{m['from']} → {m['to']} 하루 {round(m['perDay']):,}원" for m in moves[:5])})
    if saved >= 1000:
        insights.append({"type": "saving", "title": f"하루 {round(saved):,}원 아끼기 가능",
                         "detail": "손해 나는 광고세트의 예산을 줄이고, 옮길 곳이 없는 만큼은 그냥 아끼는 것을 권합니다."})

    def rows(items):
        out = []
        for i in sorted(items, key=lambda x: (VERDICT_ORDER.index(x.verdict), -x.cost)):
            d = i.to_dict()
            d.update({k: i.extra[k] for k in ("runRoas", "metaSales", "viewSales", "ctr", "fatigue", "isLead") if k in i.extra})
            d["metaSales"] = round(d.get("metaSales", 0))
            d["viewSales"] = round(d.get("viewSales", 0))
            out.append(d)
        return out

    by_day: dict[str, dict] = {}
    lead_ids = {i.id for i in lead_ads}
    for r in daily:
        d = by_day.setdefault(r["date"], {"date": r["date"], "cost": 0.0, "buyCost": 0.0, "sales": 0.0,
                                          "metaSales": 0.0, "leads": 0.0})
        d["cost"] += r["spend"]
        if r["ad_id"] in lead_ids:
            d["leads"] += r.get("lead_click", 0) + (r.get("lead_view", 0) if basis == "all" else 0)
            continue
        d["buyCost"] += r["spend"]
        d["sales"] += r["value_click"] + (r["value_view"] if basis == "all" else 0)
        d["metaSales"] += r["value_click"] + r["value_view"]
    m = s.margin / 100
    daily_out = [{"date": k, "cost": round(v["cost"] * (1.1 if s.vat else 1)), "sales": round(v["sales"]),
                  "metaSales": round(v["metaSales"]), "leads": round(v["leads"]),
                  "profit": round(v["sales"] * (1 - s.organic / 100) * (1 - s.refund / 100) * m
                                  - v["buyCost"] * (1.1 if s.vat else 1)) if has_conv else 0}
                 for k, v in sorted(by_day.items())]

    out = {
        "channel": "meta",
        "account": account or {},
        "period": {"since": since or min(days_seen, default=""), "until": until or max(days_seen, default=""),
                   "days": days},
        "mode": "profit" if has_conv else "efficiency",
        "settings": {"margin": s.margin, "organic": s.organic, "vat": s.vat, "minClicks": s.min_clicks,
                     "basis": basis, "marginConfirmed": s.margin_confirmed},
        "breakEvenRoas": round(1 / m, 3),
        "totals": {"cost": round(cost), "imp": round(sum(i.imp for i in ads)), "clk": round(sum(i.clk for i in ads)),
                   "metaSales": round(meta_sales), "clickSales": round(click_sales), "viewSales": round(view_sales),
                   "sales": round(real), "conv": round(sum(i.conv for i in ads if not i.extra.get("isLead"))), "profit": round(profit + lead_profit), "buyCost": round(buy_cost),
                   "leadCost": round(cost - buy_cost), "leadProfit": round(lead_profit),
                   "metaRoas": round(meta_sales / buy_cost, 3) if buy_cost else 0,
                   "realRoas": round(real / buy_cost, 3) if buy_cost else 0,
                   "viewShare": round(view_share, 3)},
        "leads": lead_info,
        "byVerdict": {v: sum(1 for i in ads if i.verdict == v) for v in VERDICT_ORDER},
        "lossCost": round(loss_cost),
        "saving": round(saved),
        "ads": rows(ads),
        "adsets": rows(sets),
        "campaigns": rows(camps),
        "budgetMoves": moves,
        "fatigue": [{"name": t.name, "adset": t.adgroup, **t.extra["fatigue"]} for t in tired],
        "insights": insights,
        "tracking": track,
        "held": held,
        "alerts": alerts,
        "heldGrow": held_grow,
        "marginHeld": margin_held,
        "daily": daily_out,
    }
    if gaps and not track["suspect"]:
        # 광고마다의 판단은 잡히지 않은 날을 빼고 다시. 합계 · 날짜별 표는 실제로 쓴 돈이라 그대로
        gone = {(d, g["lead"]) for g in gaps for d in {r["date"] for r in every} if g["since"] <= d <= g["until"]}
        keep = [r for r in every if (r["date"], r["ad_id"] in lead_ad) not in gone]
        clean = analyze(keep, recent, prior, s, basis=basis, since=since, until=until, account=account, find_gaps=False)
        for k in ("ads", "adsets", "campaigns"):
            seen = {x["id"] for x in clean[k]}
            lost = [{**x, "verdict": "판단 보류", "note": "결과가 잡히지 않던 기간에만 나간 광고라 판단하지 않음"} for x in out[k] if x["id"] not in seen]
            out[k] = clean[k] + lost
        out.update({k: clean[k] for k in ("budgetMoves", "fatigue", "byVerdict", "lossCost", "saving", "held", "heldGrow", "marginHeld")})
        out["insights"] = [i for i in out["insights"] if i["type"] not in ("budget", "saving", "fatigue")] + [i for i in clean["insights"] if i["type"] in ("budget", "saving", "fatigue")]
    return out
