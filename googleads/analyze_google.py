"""구글 광고 성과 → 실제 이익 · 판정 · '승인 대기' 제안 목록.

판정 기준은 네이버 리포트(naverads/analyze.py)와 같습니다.
  실제 이익     = 인정 매출 × (1 − 자연구매%) × (1 − 반품%) × 마진율 − 광고비(부가세 포함 선택)
  손익분기 ROAS = 1 ÷ 마진율

구글에서 다른 점
  - 실제로 친 검색어: 등록 키워드와 다른 검색어에도 광고가 나갑니다. 돈만 쓰고 안 팔린 검색어를 '제외 키워드'로 제안합니다.
  - 구글 자동 입찰 캠페인: 입찰가를 구글이 정하므로 키워드 입찰가 대신 '목표 광고 수익률(tROAS)'이나 예산을 조정합니다.
  - 실적 최대화(PMax) · 쇼핑: 키워드가 없어 캠페인 단위로만 판단합니다.
  - 구매 전환만: 구글 '전환'에 회원가입 · 문의가 섞여 있으면 구매로 분류된 전환만 셉니다.

여기서 만든 제안(proposals)은 광고를 바꾸지 않습니다. 유어팀 홈페이지 운영사 화면에 '승인 대기'로 뜨고,
운영사가 '전 → 후'를 보고 확인을 눌러야 구글 광고에 반영됩니다 (website: cloudflare/src/googleAds.js).
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "naverads"))

import datetime as dt  # noqa: E402

from alerts import SPIKE_BASE_DAYS, planned_rest, usual_days  # noqa: E402
from idle_days import MIN_RUN, halted_days  # noqa: E402
from analyze import Item, Settings, VERDICT_ORDER, evaluate, judge_efficiency, set_verdict, shrink_and_judge  # noqa: E402

MAX_STEP = 0.3            # 입찰가 · 예산은 한 번에 30% 넘게 바꾸지 않음 (홈페이지도 같은 한도로 다시 확인)
TROAS_STEP = 0.15         # 목표 광고 수익률은 한 번에 15% 까지 (크게 바꾸면 구글이 학습을 다시 시작)
BID_FLOOR = 10            # 구글 원화 최소 입찰 단위
NEG_MIN_CLICKS = 15       # 검색어를 제외하자고 하려면 클릭이 이만큼은 있어야
NEG_MIN_COST = 10_000     # 그리고 이만큼은 써야 (몇 천 원짜리 검색어는 지켜봄)
NEG_POOR_RATIO = 0.3      # 팔리긴 해도 실제 ROAS 가 손익분기의 30% 아래면 제외 후보
BUDGET_LOST_MIN = 0.1     # 예산 부족으로 놓친 노출이 10% 넘어야 '예산이 모자람'
MAX_PROPOSALS = 60
TARGET_CPC_SHARE = 0.75   # 목표 클릭 단가 = 클릭당 이익의 75%
WIN_MIN_CONV = 3          # 새 키워드 후보: 구매가 이만큼은 난 검색어만 (한두 건은 우연)
NEG_WORD_MIN_TERMS = 3    # 단어 제외: 그 단어가 든 서로 다른 검색어가 이만큼은 있고
NEG_WORD_MIN_CLICKS = 40  # 합친 클릭이 이만큼은 있고
NEG_WORD_CPA_MULT = 2.0   # 합친 광고비가 구매 1건 비용의 이만큼은 넘어야 (여러 검색어를 한꺼번에 막으므로 하나보다 엄하게)
NEG_WORD_MAX = 5
NEG_CPA_MULT = 1.5        # 구매 0건 검색어를 막으려면, 그 캠페인에서 구매 1건에 드는 광고비의 이만큼은 써야 (평소대로면 1.5건이 났을 돈, 우연히 0건일 확률 약 22%)
LAG_DAYS = 2              # 구매는 클릭 뒤 며칠 늦게 잡힘. 최근 이만큼은 덜 잡힌 비율만큼 키워서 봄 (네이버와 같은 'correct' 방식)
LAG_MIN_CLICKS = 100      # 최근 클릭이 이보다 적으면 보정하지 않음 (표본이 작아 비율이 흔들림)
# 한 번 바꾼 곳은 효과가 나올 때까지 다시 건드리지 않음. 28일 자료는 바꾼 뒤에도 한동안 예전 숫자가 섞여
# 같은 제안이 매일 다시 나오고, 받아들이면 30% 씩 거듭 깎이는 일이 생김. 구글 자동 입찰은 바꾸면 학습을 다시 함.
COOLDOWN_DAYS = {"kw": 14, "troas": 14, "budget": 7, "sched": 14, "dev": 14}
ADD_KW_MAX = 10           # 한 번에 올리는 새 키워드 등록 제안 수
MOVE_SHARE = 0.2          # 예산 옮기기: 줄이는 캠페인 예산의 20% 까지, 받는 캠페인 예산의 30% 까지
DAYS_KO = {"MONDAY": "월요일", "TUESDAY": "화요일", "WEDNESDAY": "수요일", "THURSDAY": "목요일", "FRIDAY": "금요일",
           "SATURDAY": "토요일", "SUNDAY": "일요일"}
DAY_MIN_CLICKS = 80       # 요일 입찰 낮춤: 그 요일 클릭이 이만큼은 (4주면 그 요일이 4번뿐이라 넉넉히)
DAY_CAMP_MIN_CLICKS = 400 # 캠페인 전체 클릭도 이만큼은
DAY_PRIOR_CLICKS = 60     # 요일 수익률을 캠페인 평균 쪽으로 당기는 세기
DAY_BAD_RATIO = 0.65      # 보정한 요일 수익률이 캠페인 평균의 이 비율 아래이고 손익분기 아래면 낮춤
DAY_MAX_PER_CAMP = 2
EXHAUST_SHARE = 0.9       # 예산 소진 시각: 하루 광고비의 90% 를 쓴 시각
EXHAUST_EARLY_HOUR = 19   # 이보다 이르면 '일찍 바닥남'
SPIKE_RATIO = 2.0         # 어제 광고비가 그 전에 광고가 나간 최근 7일 평균의 이 배 이상이면 '광고비 급증'
SPIKE_MIN_COST = 10_000   # 어제 광고비가 이보다 적으면 급증으로 보지 않음 (작은 금액의 흔들림)
STOP_ACTIVE_DAYS = 5      # 직전 7일 중 이만큼 돈이 나간 계정이 어제 0원이면 '광고 멈춤'
LEARN_MIN = 3             # 지난 성적: 같은 종류 변경을 이만큼은 재 봐야 판단
LEARN_WORSE_SHARE = 0.4   # 그중 나빠짐이 이 비율 이상이고 좋아짐보다 많으면 이 계정에서는 폭을 절반으로
AD_MIN_CLICKS = 150       # 광고 문구 끔: 끌 문구도, 견줄 잘 되는 문구도 클릭이 이만큼은
AD_PRIOR_CLICKS = 100     # 문구별 클릭당 매출을 광고그룹 평균 쪽으로 당기는 세기
AD_BAD_RATIO = 0.6        # 보정한 클릭당 매출이 가장 잘 되는 문구의 이 비율 아래이고 손익분기 아래면 끔
AD_BEST_MIN_CONV = 3
DEVICES_KO = {"MOBILE": "모바일", "DESKTOP": "PC", "TABLET": "태블릿"}
DEV_MIN_CLICKS = 100      # 기기 입찰 낮춤: 그 기기 클릭이 이만큼은. 기준(수익률 비율 · 보정 세기)은 요일과 같음
DEV_MAX_PER_CAMP = 1      # 모바일 · PC 를 둘 다 낮추면 결국 전체를 낮춘 셈이라 한 캠페인에 하나만

MANUAL = {"MANUAL_CPC", "ENHANCED_CPC", "MANUAL_CPM", "MANUAL_CPV"}
VALUE_BASED = {"TARGET_ROAS", "MAXIMIZE_CONVERSION_VALUE"}
NO_KEYWORDS = {"PERFORMANCE_MAX", "SHOPPING", "DEMAND_GEN", "DISPLAY", "VIDEO", "SMART", "LOCAL", "APP"}
# 구매가 목적이 아닌 캠페인 (알리기 · 동영상 조회), 구매 이익으로 판단하면 늘 '중단'이 나와 판단하지 않음
AWARENESS_BIDDING = {"TARGET_IMPRESSION_SHARE", "MANUAL_CPM", "MANUAL_CPV", "TARGET_CPM"}

CHANNEL_KO = {"SEARCH": "검색", "PERFORMANCE_MAX": "실적 최대화", "SHOPPING": "쇼핑", "DISPLAY": "디스플레이",
              "VIDEO": "유튜브", "DEMAND_GEN": "디맨드젠", "SMART": "스마트", "LOCAL": "지역", "APP": "앱"}
BIDDING_KO = {"MANUAL_CPC": "수동 입찰", "ENHANCED_CPC": "향상된 수동 입찰", "TARGET_ROAS": "목표 광고 수익률",
              "MAXIMIZE_CONVERSION_VALUE": "전환 가치 극대화", "MAXIMIZE_CONVERSIONS": "전환수 최대화",
              "TARGET_CPA": "목표 전환당 비용", "TARGET_SPEND": "클릭수 최대화", "MAXIMIZE_CLICKS": "클릭수 최대화",
              "TARGET_IMPRESSION_SHARE": "목표 노출 점유율", "MANUAL_CPM": "수동 CPM", "MANUAL_CPV": "수동 CPV"}

OPS = {"bid_down": "입찰가 낮춤", "bid_up": "입찰가 올림", "pause": "키워드 끔", "negative": "제외 키워드 등록",
       "budget_up": "하루 예산 올림", "budget_down": "하루 예산 줄임",
       "troas_up": "목표 광고 수익률 올림", "troas_down": "목표 광고 수익률 낮춤",
       "add_keyword": "새 키워드 등록", "budget_move": "예산 옮기기", "schedule_down": "요일 입찰 낮춤", "device_down": "기기 입찰 낮춤", "negative_word": "제외 단어 등록", "ad_pause": "광고 문구 끔",
       "add_ad": "새 광고 문구 추가"}


# 전 → 후 값의 단위. won · roas 는 숫자(원, 배수 3.5 = 350%), status · text 는 글자
UNIT = {"bid_down": "won", "bid_up": "won", "budget_up": "won", "budget_down": "won",
        "troas_up": "roas", "troas_down": "roas", "pause": "status", "negative": "text",
        "add_keyword": "text", "budget_move": "won", "schedule_down": "mod", "device_down": "mod", "negative_word": "text", "ad_pause": "status", "add_ad": "text"}


def show(unit: str, v) -> str:
    """화면에 보일 값: 1,200원 · 350% · 켜짐."""
    if unit == "won":
        return f"{round(float(v)):,}원"
    if unit == "roas":
        return f"{float(v) * 100:.0f}%"
    if unit == "mod":
        return f"입찰 {float(v) * 100:.0f}%"
    return {"ENABLED": "켜짐", "PAUSED": "꺼짐"}.get(str(v), str(v))


def round_to(v: float, unit: int) -> float:
    return float(round(v / unit) * unit)


def bounded(before: float, factor: float, unit: int, floor: float = 0, limit: float = MAX_STEP) -> float:
    """지금 값 × factor 를 unit 단위로. 반올림해도 ±limit 를 넘지 않게."""
    lo = max(floor, math.ceil(before * (1 - limit) / unit) * unit)
    hi = max(lo, math.floor(before * (1 + limit) / unit) * unit)
    return float(min(hi, max(lo, round_to(before * factor, unit))))


def is_smart(c: dict) -> bool:
    return c.get("bidding", "") not in MANUAL


def margin_ratio(rules: list[dict] | None, default: float, *texts: str) -> float | None:
    """상품별 마진: 글자들 가운데 먼저 맞는 규칙의 (그 마진 ÷ 기본 마진). 안 맞으면 None."""
    if not rules or default <= 0:
        return None
    for t in texts:
        norm = str(t or "").replace(" ", "").lower()
        if not norm:
            continue
        for r in rules:
            m = str(r.get("match", "")).replace(" ", "").lower()
            if m and m in norm and 0 < float(r.get("margin", 0)) <= 100:
                return float(r["margin"]) / default
    return None


def apply_margins(rules, default, campaigns, keywords, terms, *by_campaign, ads=None) -> int:
    """마진이 다른 상품은 매출을 '기본 마진으로 쳤을 때 같은 이익이 나는 매출'로 바꿔 넣음.
    이익 = 매출 × 마진 − 광고비 이므로, 매출 × (그 마진 ÷ 기본 마진) 이면 기본 마진 계산 그대로 맞는 이익이 나옴.
    키워드 · 검색어 · 문구는 자기 글자 → 광고그룹 → 캠페인 이름 순서로, 캠페인은 이름이 안 맞으면 키워드 매출 가중 평균."""
    if not rules:
        return 0
    n = 0
    camp_name = {c["id"]: c.get("name", "") for c in campaigns}
    kw_mix: dict[str, list[float]] = {}
    for k in keywords:
        r = margin_ratio(rules, default, k.get("text"), k.get("adgroup"), k.get("campaign"))
        kw_mix.setdefault(k["campaignId"], [0.0, 0.0])
        kw_mix[k["campaignId"]][0] += k["sales"] * (r or 1.0)
        kw_mix[k["campaignId"]][1] += k["sales"]
        if r:
            k["sales"] *= r
            n += 1
    for t in terms:
        r = margin_ratio(rules, default, t.get("term"), t.get("adgroup"), t.get("campaign"))
        if r:
            t["sales"] *= r
            n += 1
    camp_r: dict[str, float] = {}
    for c in campaigns:
        r = margin_ratio(rules, default, c.get("name"))
        if r is None:
            mix = kw_mix.get(c["id"])
            r = mix[0] / mix[1] if mix and mix[1] > 0 and abs(mix[0] - mix[1]) > 1e-9 else None
        if r:
            camp_r[c["id"]] = r
            c["sales"] *= r
            n += 1
    for rows in by_campaign:
        for x in rows or []:
            if x.get("campaignId") in camp_r:
                x["sales"] *= camp_r[x["campaignId"]]
    for a in ads or []:
        r = margin_ratio(rules, default, a.get("title"), a.get("adgroup"), camp_name.get(a.get("campaignId"), ""))
        if r:
            a["sales"] *= r
    return n


def _apply_purchase(rows: list[dict], purchase: dict[str, dict] | None, key) -> None:
    if purchase is None:
        return
    for r in rows:
        p = purchase.get(key(r)) or {"conv": 0.0, "sales": 0.0}
        r["googleConv"], r["googleSales"] = r["conv"], r["sales"]
        r["conv"], r["sales"] = p["conv"], p["sales"]


def _item(row: dict, *, id: str, name: str, level: str) -> Item:
    it = Item(id=id, name=name, level=level, campaign=row.get("campaign", row.get("name", "")),
              adgroup=row.get("adgroup", ""), campaign_id=row.get("campaignId", row.get("id", "")),
              adgroup_id=row.get("adgroupId", ""))
    it.imp, it.clk, it.cost, it.conv, it.sales = row["imp"], row["clk"], row["cost"], row["conv"], row["sales"]
    it.bid = row.get("bid", 0)
    it.extra["googleSales"] = row.get("googleSales", row["sales"])
    return it


def measured(it: Item) -> float:
    """보정 전 실측 ROAS (화면 · 이유 글에는 실측을, 판정에는 보정값을 씀)."""
    return float(it.extra.get("rawRoas", it.real_roas))


def shrunk(it: Item) -> str:
    raw = measured(it)
    big = abs(raw - it.real_roas) > max(0.05, raw * 0.1)       # 작은 차이는 적지 않음 (읽는 사람만 헷갈림)
    return f" (클릭 {round(it.clk):,}번뿐이라 비슷한 키워드 평균 쪽으로 보정하면 {it.real_roas * 100:.0f}%)" if big else ""


def value_per_click(it: Item, s: Settings) -> float:
    if it.clk <= 0 or it.cost <= 0:
        return 0.0
    return it.real / it.clk * s.margin_for(it) / 100


def lag_factor(daily: list[dict], lag: int = LAG_DAYS) -> dict:
    """최근 lag 일의 '클릭당 매출 ÷ 평소 클릭당 매출'(완성도)을 재서, 기간 전체 매출을 몇 배로 볼지 돌려줌.
    완성도는 0.4~1 로 묶음 (최근에 진짜로 덜 팔렸을 수도 있어 너무 크게 키우지 않음)."""
    info = {"factor": 1.0, "completeness": 1.0, "recentDays": lag}
    if lag <= 0 or len(daily) <= lag:
        return info
    old, new = daily[:-lag], daily[-lag:]
    oc, os_ = sum(d["clk"] for d in old), sum(d["sales"] for d in old)
    rc, rs = sum(d["clk"] for d in new), sum(d["sales"] for d in new)
    if rc < LAG_MIN_CLICKS or oc <= 0 or os_ <= 0:
        return info
    c = max(0.4, min(1.0, (rs / rc) / (os_ / oc)))
    info["completeness"] = round(c, 3)
    info["factor"] = round((os_ + rs / c) / (os_ + rs), 4) if os_ + rs > 0 else 1.0
    return info


TRACK_DAYS = 4            # 전환 추적 고장 의심: 최근 이만큼의 클릭당 매출을 평소와 견줌
TRACK_MIN_CLICKS = 150    # 최근 클릭이 이보다 적으면 판단하지 않음
TRACK_DROP = 0.2          # 평소의 20% 아래로 떨어지면 고장 의심
QS_LOW = 4                # 품질 점수(1~10)가 이 이하면 '낮음'
QS_PARTS_KO = {"ctr": "예상 클릭률", "ad": "광고 관련성", "lp": "방문 페이지 경험"}
QS_FIX = {"ctr": "광고 제목에 검색어를 넣고 혜택 · 가격을 앞에", "ad": "이 키워드만 모은 광고그룹을 따로 만들어 문구를 맞춤",
          "lp": "연결 페이지를 그 상품으로 바로 열리게 하고 모바일 속도를 확인"}
GROW_OPS = {"bid_up", "budget_up", "troas_down", "add_keyword"}
CUT_OPS = {"bid_down", "pause", "negative", "budget_down", "troas_up", "schedule_down", "budget_move", "device_down", "negative_word", "ad_pause"}


def tracking_check(daily: list[dict]) -> dict:
    """클릭은 평소대로 나는데 최근 며칠 매출이 거의 0 이면, 장사가 안 된 게 아니라 구매 추적(태그) · 결제 페이지 고장일 수 있음.
    그 상태로 판단하면 모든 키워드를 '손해'로 보고 깎자고 하게 되므로 알아차려서 멈춤."""
    info = {"suspect": False}
    if len(daily) <= TRACK_DAYS + 7:
        return info
    old, new = daily[:-TRACK_DAYS], daily[-TRACK_DAYS:]
    oc, os_ = sum(d["clk"] for d in old), sum(d["sales"] for d in old)
    rc, rs = sum(d["clk"] for d in new), sum(d["sales"] for d in new)
    if rc < TRACK_MIN_CLICKS or oc <= 0 or os_ <= 0:
        return info
    ratio = (rs / rc) / (os_ / oc)
    info.update(ratio=round(ratio, 3), recentClicks=round(rc), since=new[0]["date"])
    info["suspect"] = ratio < TRACK_DROP
    return info


def fill_days(daily: list[dict], until: str = "") -> list[dict]:
    """구글은 돈도 노출도 0인 날의 줄을 보내지 않음. 첫 날부터 until 까지 빈 날을 0원으로 채움.
    12-24: 이걸 몰라 열흘째 멈춘 계정의 마지막 집행일을 '어제'로 보고 '운영 중'이라고 썼음."""
    if not daily or not until or until <= daily[-1]["date"]:
        last = daily[-1]["date"] if daily else ""
    else:
        last = until
    if not last:
        return daily
    by = {d["date"]: d for d in daily}
    try:
        day, end = dt.date.fromisoformat(min(by)), dt.date.fromisoformat(last)
    except ValueError:
        return daily
    out = []
    while day <= end:
        k = day.isoformat()
        out.append(by.get(k) or {"date": k, "cost": 0.0, "clk": 0.0, "conv": 0.0, "sales": 0.0})
        day += dt.timedelta(days=1)
    return out


def find_alerts(daily: list[dict], why: str = "") -> list[dict]:
    """그날 바로 알아야 하는 일. 어제(마지막 날)를 그 전에 광고가 나간 최근 7일과 견줌. why: 구글이 알려 준 멈춘 까닭.
    각 신호: {"type", "level": "높음"|"주의", "title", "detail"}"""
    out: list[dict] = []
    if len(daily) < 2:
        return out
    y, base = daily[-1], usual_days(daily)
    # '평소'는 광고가 나간 최근 7일 (네이버와 같은 셈). 직전 7일만 보면 일주일 쉬었다 켠 뒤 하루 이틀 치와만 견줘 급증으로 울림
    avg = sum(d["cost"] for d in base) / len(base) if len(base) >= SPIKE_BASE_DAYS else 0
    if avg > 0 and y["cost"] >= SPIKE_MIN_COST and y["cost"] >= avg * SPIKE_RATIO:
        out.append({"type": "spike", "level": "높음", "ratio": round(y["cost"] / avg, 2), "date": y["date"],
                    "title": f"어제 광고비가 평소의 {y['cost'] / avg:.1f}배",
                    "detail": f"어제 {round(y['cost']):,}원 (그 전에 광고가 나간 {len(base)}일 평균 {round(avg):,}원). 예산 · 입찰을 누가 바꿨는지, "
                              "경쟁이 붙었는지 구글 광고 화면에서 확인해 주세요. 그동안 늘리는 제안은 쉬어 갑니다."})
    n = 0
    while n < len(daily) and daily[-1 - n]["cost"] <= 0 and daily[-1 - n].get("clk", 0) <= 0:
        n += 1
    before = daily[max(0, len(daily) - n - 7):len(daily) - n]
    if n and sum(1 for d in before if d["cost"] > 0) >= STOP_ACTIVE_DAYS and not planned_rest(daily, n):      # 주말마다 쉬는 가게에 매주 '멈춤' 메일이 가지 않게
        tail = (f"구글이 알려 준 까닭: {why}." if why else
                "결제 수단 문제, 광고 검토 거절, 캠페인 일시중지나 종료 중 하나일 가능성이 큽니다. 구글 광고 화면의 알림을 확인해 주세요.")
        last = before[-1]["date"]
        out.append({"type": "stopped", "level": "높음", "date": daily[-n]["date"], "days": n, "why": why,       # date = 멈춘 첫날: 같은 멈춤을 매일 다시 메일로 알리지 않게
                    "title": "어제 광고가 한 번도 클릭되지 않았습니다" if n == 1 else f"광고가 {n}일째 나가지 않고 있습니다",
                    "detail": (tail if n == 1 else f"{int(last[5:7])}월 {int(last[8:])}일까지 하루 평균 {round(sum(d['cost'] for d in before) / sum(1 for d in before if d['cost'] > 0)):,}원씩 쓰다가 멈췄습니다. " + tail)
                              + " 일부러 끄신 것이면 그대로 두셔도 됩니다."})
    return out


# 켜져 있는데도 안 나가는 캠페인의 까닭 (campaign.primary_status_reasons). 모르는 값은 적지 않음
WHY_KO = {"CAMPAIGN_PAUSED": "캠페인이 일시중지됨", "CAMPAIGN_ENDED": "캠페인 종료일이 지남", "CAMPAIGN_PENDING": "캠페인 시작일 전",
          "CAMPAIGN_DRAFT": "캠페인이 초안 상태", "BUDGET_MISCONFIGURED": "예산 설정 문제", "BIDDING_STRATEGY_MISCONFIGURED": "입찰 전략 설정 문제",
          "AD_GROUPS_PAUSED": "광고그룹이 모두 꺼짐", "AD_GROUP_ADS_PAUSED": "광고가 모두 꺼짐", "KEYWORDS_PAUSED": "키워드가 모두 꺼짐",
          "NO_AD_GROUPS": "광고그룹이 없음", "NO_AD_GROUP_ADS": "광고가 없음", "NO_KEYWORDS": "키워드가 없음",
          "HAS_ADS_DISAPPROVED": "비승인된 광고가 있음", "MOST_ADS_UNDER_REVIEW": "광고가 아직 검토 중", "HAS_ADS_LIMITED_BY_POLICY": "정책으로 노출이 제한된 광고가 있음"}


def why_stopped(status: list[dict] | None) -> str:
    seen = [WHY_KO[r] for c in status or [] for r in c.get("reasons") or [] if r in WHY_KO]
    return ", ".join(dict.fromkeys(seen))


def low_quality(keywords: list[dict]) -> list[dict]:
    """품질 점수가 낮은 키워드 (광고비 큰 순). 품질 점수가 낮으면 같은 자리에 더 비싼 클릭값을 냄.
    각 줄: {name, campaign, adgroup, qs, cost, weak: ["ctr"|"ad"|"lp", ...]}"""
    out = []
    for k in keywords:
        qs = k.get("qs") or 0
        if not (0 < qs <= QS_LOW) or k["cost"] <= 0:
            continue
        weak = [p for p, v in (k.get("qsParts") or {}).items() if v == "BELOW_AVERAGE"]
        out.append({"name": k["text"], "campaign": k.get("campaign", ""), "adgroup": k.get("adgroup", ""),
                    "qs": round(qs), "cost": round(k["cost"]), "weak": weak})
    return sorted(out, key=lambda x: -x["cost"])


def exhaust_hour(rows: list[dict]) -> int | None:
    """하루 광고비의 90% 를 다 쓰는 시각(그 시간이 끝나는 시, 1~24). 광고비가 없으면 None."""
    total = sum(r["cost"] for r in rows)
    if total <= 0:
        return None
    run = 0.0
    for r in sorted(rows, key=lambda x: x["hour"]):
        run += r["cost"]
        if run >= total * EXHAUST_SHARE:
            return r["hour"] + 1
    return 24


def learn(effects: list[dict] | None) -> dict:
    """변경 종류별 지난 성적 {op: {n, better, worse, careful}}. '비슷'은 판단에서 빼지 않고 n 에 셈."""
    out: dict[str, dict] = {}
    for e in effects or []:
        r = out.setdefault(e.get("op", ""), {"n": 0, "better": 0, "worse": 0})
        r["n"] += 1
        r["better"] += e.get("verdict") == "좋아짐"
        r["worse"] += e.get("verdict") == "나빠짐"
    for r in out.values():
        r["careful"] = r["n"] >= LEARN_MIN and r["worse"] / r["n"] >= LEARN_WORSE_SHARE and r["worse"] > r["better"]
    return out


def cooldown_key(op: str, target: dict) -> str:
    t = target or {}
    if op.startswith("troas"):
        return f"troas:{t.get('campaignId', '')}"
    if op.startswith("budget"):
        return f"budget:{t.get('campaignId', '')}"
    if op == "ad_pause":
        return f"kw:ad{t.get('adgroupId', '')}~{t.get('adId', '')}"
    if op == "add_ad":
        return f"addad:{t.get('adgroupId', '')}"
    if op in ("bid_down", "bid_up", "pause"):
        return f"kw:{t.get('adgroupId', '')}~{t.get('criterionId', '')}"
    if op == "schedule_down":
        return f"sched:{t.get('campaignId', '')}:{t.get('day', '')}"
    if op == "device_down":
        return f"dev:{t.get('campaignId', '')}:{t.get('device', '')}"
    return ""


def cooldown_keys(op: str, target: dict) -> list[str]:
    """예산 옮기기는 두 캠페인 예산을 함께 바꾸므로 둘 다 쉼."""
    if op == "budget_move":
        t = target or {}
        return [f"budget:{t.get('campaignId', '')}", f"budget:{t.get('toCampaignId', '')}"]
    k = cooldown_key(op, target)
    return [k] if k else []


def recent_changes(actions: list[dict] | None, today: dt.date | None) -> dict[str, str]:
    """반영한 변경 중 아직 쉬는 기간인 것: {cooldown_key: 반영한 날}."""
    out: dict[str, str] = {}
    if not actions or not today:
        return out
    for a in actions:
        try:
            done = dt.date.fromisoformat(str(a.get("doneAt", ""))[:10])
        except ValueError:
            continue
        for key in cooldown_keys(str(a.get("op", "")), a.get("target") or {}):
            if (today - done).days < COOLDOWN_DAYS[key.split(":")[0]]:
                out[key] = max(out.get(key, ""), done.isoformat())
    return out


def google_break_even(s: Settings) -> float:
    """구글 화면 기준 손익분기 ROAS. 구글의 목표 광고 수익률은 '구글이 센 전환 가치 ÷ 광고비(부가세 없음)'라,
    우리 손익분기(실제 매출 · 부가세 포함)를 구글 기준으로 바꿔야 합니다."""
    m = s.margin / 100
    keep = (1 - s.organic / 100) * (1 - s.refund / 100)
    return (1 / m) * (1.1 if s.vat else 1) / max(keep, 0.05)


def analyze(campaigns: list[dict], keywords: list[dict], terms: list[dict], daily: list[dict], s: Settings, *,
            since: str = "", until: str = "", days: int = 28, account: dict | None = None,
            purchase: dict | None = None, brand_terms: list[str] | None = None,
            actions: list[dict] | None = None, today: dt.date | None = None,
            history: dict[str, dict] | None = None, weekdays: list[dict] | None = None,
            devices: list[dict] | None = None, ads: list[dict] | None = None,
            effects: list[dict] | None = None, hours: list[dict] | None = None,
            margin_rules: list[dict] | None = None, status: list[dict] | None = None) -> dict:
    """campaigns/keywords/terms/daily: google_api 의 normalize_* 행.
    purchase: {"campaign": {...}, "keyword": {...}, "term": {...}} 구매 전환만의 값 (없으면 구글 '전환' 그대로).
    actions · today: 홈페이지에서 받은 '반영한 변경'. 최근에 바꾼 곳은 쉬는 기간 동안 다시 제안하지 않음.
    history: 판정 기간 바로 앞 4주의 키워드별 {clk, sales} ("광고그룹~키워드" 키). 통계 보정에 반쯤 보탬.
    weekdays: 캠페인 × 요일 성과 (google_api.weekdays). 수동 입찰 검색 캠페인의 안 팔리는 요일 입찰 낮춤에 씀.
    devices: 캠페인 × 기기 성과 (google_api.devices). 같은 방식으로 손해 나는 기기(모바일 · PC) 입찰 낮춤에 씀.
    hours: 캠페인 × 시간대 성과 (google_api.hours). 예산이 일찍 바닥나 놓치는 저녁 시간을 알림.
    effects: 지난번 반영한 변경의 앞뒤 성적 (effects.measure). 이 계정에서 자주 나빠진 종류는 폭을 줄여 제안.
    ads: 광고 문구별 성과 (google_api.ads). 같은 광고그룹에서 클릭은 받는데 못 파는 문구 끄기에 씀.
    margin_rules: 상품별 마진 [{match, margin}]. 그 말이 든 캠페인 · 키워드 · 검색어 · 문구는 그 마진으로 계산."""
    basis = "all"
    if purchase and s.conv_basis != "all" and sum(v["sales"] for v in purchase.get("campaign", {}).values()) > 0:
        basis = "purchase"
        _apply_purchase(campaigns, purchase.get("campaign"), lambda r: r["id"])
        _apply_purchase(keywords, purchase.get("keyword"), lambda r: f"{r['adgroupId']}~{r['criterionId']}")
        _apply_purchase(terms, purchase.get("term"), lambda r: f"{r['campaignId']}|{r['term']}")

    margined = apply_margins(margin_rules, s.margin, campaigns, keywords, terms, weekdays, devices, hours, ads=ads)

    # 전환 지연 보정: 최근 며칠은 구매가 덜 잡혀 있으니, 계정 전체에서 덜 잡힌 비율만큼 매출 · 구매를 키워서 판단
    daily = fill_days(daily, until)
    track = tracking_check(daily)
    lag = lag_factor(daily) if not track["suspect"] else {"factor": 1.0, "completeness": 1.0, "recentDays": LAG_DAYS}
    if lag["factor"] > 1:
        for r in campaigns + keywords + terms:
            r["sales"] *= lag["factor"]
            r["conv"] *= lag["factor"]

    days = max(1, days)
    # 하루 광고비는 '광고가 나간 날'로 나눔. 며칠 통째로 쉰 계정을 28일로 나누면, 예산을 다 쓰는 캠페인도 남기는 것처럼 보여 증액 제안이 빠졌음 (2027-01-02)
    idle = len(halted_days({d["date"]: d["cost"] for d in daily}, since, until)) if since and until and daily else 0
    run_days = max(1, min(days, MIN_RUN), days - idle)
    camp_by_id = {c["id"]: c for c in campaigns}
    camps = [_item(c, id=f"cmp:{c['id']}", name=c["name"], level="campaign") for c in campaigns if c["cost"] > 0 or c["status"] == "ENABLED"]
    kws = [_item(k, id=f"kw:{k['adgroupId']}~{k['criterionId']}", name=k["text"], level="keyword") for k in keywords if k["cost"] > 0]
    has_conv = any(i.sales > 0 for i in camps)
    for it in camps + kws:
        evaluate(it, s)
    for it in kws:
        h = (history or {}).get(it.id[3:])
        if h:
            it.extra["histClk"], it.extra["histSales"] = h.get("clk", 0), h.get("sales", 0)
    if has_conv:
        # 통계 보정: 클릭이 적은 키워드는 같은 광고그룹 · 캠페인 평균 쪽으로 당겨서 판정 (네이버와 같은 방식).
        # 큰 주문 한 건이나 우연한 0건으로 입찰가를 크게 흔들지 않게 함.
        shrink_and_judge(kws, s)
    else:
        judge_efficiency(kws, s)
        for it in camps:
            set_verdict(it, "판단 보류", s, "전환(구매)이 잡히지 않아 캠페인 이익을 판단할 수 없음")
    for it in camps:
        c = camp_by_id[it.id[4:]]
        it.extra.update(channel=c["channel"], bidding=c["bidding"], budget=c["budget"], lostBudget=c["lostBudget"],
                        targetRoas=c["targetRoas"], status=c["status"])
        if c["bidding"] in AWARENESS_BIDDING:
            set_verdict(it, "판단 보류", s, "알리기 · 노출 목적 캠페인이라 구매 이익으로 판단하지 않음")
    for it in kws:
        c = camp_by_id.get(it.campaign_id) or {}
        if is_smart(c):
            it.note = " · ".join(x for x in (it.note, f"{BIDDING_KO.get(c.get('bidding'), '자동 입찰')} 캠페인: 입찰가는 구글이 정함") if x)

    proposals: list[dict] = []

    def propose(op, it_name, target, before, after, reason, *, level, campaign="", adgroup="", per_day=0.0, verdict="", key=""):
        proposals.append({"id": key, "op": op, "label": OPS[op], "unit": UNIT[op], "level": level, "name": it_name,
                          "campaign": campaign, "adgroup": adgroup, "target": target,
                          "before": before, "after": after, "reason": reason,
                          "perDayCost": round(per_day), "verdict": verdict})

    # ── 1. 키워드: 수동 입찰 캠페인은 입찰가, 어느 캠페인이든 손해가 큰 키워드는 끄기 ──
    brand_set = [b.replace(" ", "").lower() for b in (brand_terms or []) if len(b.replace(" ", "")) >= 2]
    kw_rows = {f"kw:{k['adgroupId']}~{k['criterionId']}": k for k in keywords}
    for it in kws:
        k = kw_rows[it.id]
        c = camp_by_id.get(it.campaign_id) or {}
        target = {"campaignId": k["campaignId"], "adgroupId": k["adgroupId"], "criterionId": k["criterionId"]}
        per_day = it.cost / run_days
        if k["status"] != "ENABLED":
            continue
        if it.verdict == "중단 검토" and has_conv:
            propose("pause", it.name, target, "ENABLED", "PAUSED",
                    f"{days}일 동안 광고비 {round(it.cost):,}원, 실제 ROAS {measured(it) * 100:.0f}% (손익분기 {it.be * 100:.0f}%)",
                    level="keyword", campaign=it.campaign, adgroup=it.adgroup, per_day=per_day, verdict=it.verdict, key=f"{it.id}:pause")
            continue
        if is_smart(c) or not k["bid"]:
            continue
        vpc = value_per_click(it, s) * TARGET_CPC_SHARE if has_conv else 0
        if it.verdict == "감액":
            after = bounded(k["bid"], 1 - s.step, 10, BID_FLOOR)
            if vpc and k["bid"] * (1 - MAX_STEP) <= vpc < after:
                after = bounded(k["bid"], vpc / k["bid"], 10, BID_FLOOR)
            if after < k["bid"]:
                why = (f"실제 ROAS {measured(it) * 100:.0f}% 로 손익분기({it.be * 100:.0f}%) 아래" + shrunk(it) if has_conv
                       else (it.note or "같은 그룹보다 비싸게 사는 클릭"))
                propose("bid_down", it.name, target, round(k["bid"]), round(after), why, level="keyword",
                        campaign=it.campaign, adgroup=it.adgroup, per_day=per_day, verdict=it.verdict, key=f"{it.id}:bid_down")
        elif it.verdict == "증액" and has_conv:
            if any(b in it.name.replace(" ", "").lower() for b in brand_set):
                continue          # 업체명 검색: 광고 없이도 찾아올 손님이 많아 수익률이 부풀려 보임, 입찰가를 올리지 않음
            lost = c.get("lostBudget", 0)
            if lost >= BUDGET_LOST_MIN:
                continue          # 예산이 모자란 캠페인은 입찰가를 올려도 클릭이 늘지 않음 → 예산 제안으로
            after = bounded(k["bid"], 1 + s.step, 10, BID_FLOOR)
            if vpc and after > vpc:
                after = math.floor(vpc / 10) * 10
            if after > k["bid"]:
                qs = k.get("qs") or 0
                qs_note = (f". 품질 점수 {round(qs)}점이라, 올리기 전에 광고 문구 · 연결 페이지를 손보면 같은 자리를 더 싸게 삼"
                           if 0 < qs <= QS_LOW else "")
                propose("bid_up", it.name, target, round(k["bid"]), round(after),
                        f"실제 ROAS {measured(it) * 100:.0f}%, 손익분기의 {it.real_roas / it.be:.1f}배" + shrunk(it) + ". 노출을 더 사도 남음" + qs_note,
                        level="keyword", campaign=it.campaign, adgroup=it.adgroup, per_day=per_day, verdict=it.verdict, key=f"{it.id}:bid_up")

    # ── 2. 검색어: 돈만 쓰고 안 팔린 검색어를 제외 키워드로 ──
    own = {k["text"].replace(" ", "").lower() for k in keywords}
    brands = [b.replace(" ", "").lower() for b in (brand_terms or []) if len(b.replace(" ", "")) >= 2]
    waste = []
    by_term: dict[tuple, dict] = {}
    for t in terms:
        if t["status"] in ("EXCLUDED", "ADDED_EXCLUDED"):
            continue
        a = by_term.setdefault((t["campaignId"], t["term"]), {**t, "cost": 0.0, "clk": 0.0, "imp": 0.0, "conv": 0.0, "sales": 0.0})
        for f in ("cost", "clk", "imp", "conv", "sales"):
            a[f] += t[f]
    m = s.margin / 100
    # 구매 1건에 드는 광고비: 그 캠페인 것 (구매 3건 이상일 때), 아니면 계정 전체.
    # 업체명 검색은 아주 싸게 팔려서 계정 평균만 쓰면 일반 검색어를 너무 일찍 막게 됨.
    vat = 1.1 if s.vat else 1
    all_conv = sum(c["conv"] for c in campaigns)
    acct_cpa = sum(c["cost"] for c in campaigns) * vat / all_conv if all_conv >= 1 else 0

    def cpa_of(cid):
        c = camp_by_id.get(cid) or {}
        return c["cost"] * vat / c["conv"] if c.get("conv", 0) >= 3 else acct_cpa
    for (cid, term), t in by_term.items():
        c = camp_by_id.get(cid) or {}
        if c.get("channel") not in ("SEARCH", ""):
            continue
        norm = term.replace(" ", "").lower()
        if norm in own or any(b in norm for b in brands):
            continue        # 내 키워드 · 업체명 검색어는 막지 않음
        cost = t["cost"] * (1.1 if s.vat else 1)
        real = t["sales"] * (1 - s.organic / 100) * (1 - s.refund / 100)
        roas = real / cost if cost else 0
        if t["clk"] < NEG_MIN_CLICKS or cost < NEG_MIN_COST or not has_conv:
            continue
        cpa = cpa_of(cid)
        if real <= 0:
            if cpa and cost < cpa * NEG_CPA_MULT:
                continue      # 평소라면 1~2건 팔렸을 돈도 안 썼음, 더 지켜봄
            why = f"클릭 {round(t['clk'])}번 · 광고비 {round(cost):,}원 동안 구매 0건" + (
                f" (이 캠페인은 구매 1건에 약 {round(cpa):,}원 드는데, 그 {cost / cpa:.1f}배를 씀)" if cpa else "")
        elif roas < (1 / m) * NEG_POOR_RATIO:
            why = f"광고비 {round(cost):,}원에 실제 ROAS {roas * 100:.0f}% (손익분기 {100 / m:.0f}%의 30% 미만)"
        else:
            continue
        waste.append({"term": term, "campaign": t["campaign"], "campaignId": cid, "adgroup": t["adgroup"],
                      "clk": round(t["clk"]), "cost": round(cost), "sales": round(t["sales"]), "reason": why})
        propose("negative", term, {"campaignId": cid, "text": term, "match": "EXACT"}, "", f"[{term}]",
                why, level="term", campaign=t["campaign"], adgroup=t["adgroup"], per_day=cost / run_days,
                verdict="중단 검토", key=f"neg:{cid}|{term}")
        # 자동 적용해도 되는 것: 구매 0건이고 구매 1건 비용의 1.5배 넘게 쓴 검색어 (계정에서 켰을 때만 홈페이지가 적용)
        proposals[-1]["auto"] = real <= 0 and t["conv"] <= 0
    waste.sort(key=lambda x: -x["cost"])

    # 단어 제외: 안 팔리는 검색어에 같은 단어(예: 중고 · 무료)가 되풀이되면, 하나씩 막는 대신 그 단어를 '구문 일치'로 한 번에 막음.
    # 앞으로 새로 생길 '중고 ○○' 검색어도 미리 막힘. 내 키워드 · 업체명에 든 단어는 절대 고르지 않음 (내 광고까지 막힘).
    kw_words = {w.lower() for k in keywords for w in k["text"].split()}
    word_props = []
    if has_conv:
        by_cw: dict[tuple, dict] = {}
        for (cid, term), t in by_term.items():
            c = camp_by_id.get(cid) or {}
            if c.get("channel") not in ("SEARCH", ""):
                continue
            norm = term.replace(" ", "").lower()
            if norm in own or any(b in norm for b in brands):
                continue
            for w in {x.lower() for x in term.split()}:
                if len(w) < 2 or w.isdigit() or w in kw_words or any(w in b or b in w for b in brands):
                    continue
                a = by_cw.setdefault((cid, w), {"terms": [], "cost": 0.0, "clk": 0.0, "sales": 0.0})
                a["terms"].append(term)
                a["cost"] += t["cost"] * vat
                a["clk"] += t["clk"]
                a["sales"] += t["sales"] * (1 - s.organic / 100) * (1 - s.refund / 100)
        covered: set[tuple] = set()
        for (cid, w), a in sorted(by_cw.items(), key=lambda x: -x[1]["cost"]):
            left = [x for x in a["terms"] if (cid, x) not in covered]
            if len(left) < NEG_WORD_MIN_TERMS or len(word_props) >= NEG_WORD_MAX:
                continue
            cpa = cpa_of(cid)
            roas = a["sales"] / a["cost"] if a["cost"] else 0
            if a["clk"] < NEG_WORD_MIN_CLICKS or (cpa and a["cost"] < cpa * NEG_WORD_CPA_MULT) or a["cost"] < NEG_MIN_COST * 2:
                continue
            if roas >= (1 / m) * NEG_POOR_RATIO:
                continue
            covered.update((cid, x) for x in a["terms"])
            c = camp_by_id.get(cid) or {}
            sample = ", ".join(sorted(a["terms"], key=len)[:3])
            why = (f"'{w}' 이 든 검색어 {len(a['terms'])}개 ({sample} 등)에 클릭 {round(a['clk'])}번 · 광고비 {round(a['cost']):,}원, "
                   + (f"실제 ROAS {roas * 100:.0f}%" if a["sales"] > 0 else "구매 0건")
                   + ". 하나씩 막는 대신 이 단어가 들어간 검색어를 모두 막음")
            word_props.append(w)
            propose("negative_word", f"{c.get('name', '')} · {w}", {"campaignId": cid, "text": w, "match": "PHRASE"}, "", w,
                    why, level="term", campaign=c.get("name", ""), per_day=a["cost"] / run_days, verdict="중단 검토", key=f"negw:{cid}|{w}")
        if covered:     # 단어로 막히는 검색어는 따로 막자고 하지 않음
            proposals[:] = [p for p in proposals if not (p["op"] == "negative" and (p["target"]["campaignId"], p["target"]["text"]) in covered)]

    # 잘 팔리는데 키워드로 등록하지 않은 검색어: 키워드로 따로 넣으면 입찰가 · 문구를 그 검색어에 맞출 수 있음
    winners = []
    if has_conv:
        for (cid, term), t in by_term.items():
            c = camp_by_id.get(cid) or {}
            norm = term.replace(" ", "").lower()
            if c.get("channel") not in ("SEARCH", "") or norm in own or any(b in norm for b in brands):
                continue
            cost = t["cost"] * (1.1 if s.vat else 1)
            real = t["sales"] * (1 - s.organic / 100) * (1 - s.refund / 100)
            if cost <= 0 or t["conv"] < WIN_MIN_CONV:
                continue
            roas = real / cost
            if roas * m >= s.up_line:
                winners.append({"term": term, "campaignId": cid, "campaign": t["campaign"], "adgroup": t["adgroup"], "clk": round(t["clk"]),
                                "conv": round(t["conv"], 1), "cost": round(cost), "realRoas": round(roas, 3)})
        winners.sort(key=lambda x: -x["conv"])
    for w in winners[:ADD_KW_MAX]:
        t = by_term[(w["campaignId"], w["term"])]
        if not t.get("adgroupId"):
            continue
        propose("add_keyword", w["term"], {"campaignId": w["campaignId"], "adgroupId": t["adgroupId"], "text": w["term"], "match": "EXACT"},
                "", f"[{w['term']}]",
                f"손님이 실제로 친 검색어로 구매 {w['conv']:g}건, 실제 ROAS {w['realRoas'] * 100:.0f}% (손익분기 {100 / m:.0f}%). "
                "정확히 맞는 키워드로 따로 두면 입찰가 · 문구를 맞출 수 있음 (입찰가는 광고그룹 기본값)",
                level="term", campaign=w["campaign"], adgroup=w["adgroup"], per_day=w["cost"] / run_days, verdict="증액",
                key=f"addkw:{t['adgroupId']}|{w['term']}")

    # ── 3. 캠페인: 예산 · 목표 광고 수익률 ──
    gbe = google_break_even(s)
    for it in camps:
        c = camp_by_id[it.id[4:]]
        if c["status"] != "ENABLED" or not has_conv or it.verdict == "판단 보류":
            continue
        per_day = it.cost / run_days
        ctarget = {"campaignId": c["id"]}
        name = f"{it.name} ({CHANNEL_KO.get(c['channel'], c['channel'])})"
        value_based = c["bidding"] in VALUE_BASED and c["targetRoas"] > 0 and not c["portfolio"]
        if value_based and it.verdict in ("감액", "중단 검토"):
            cur = c["targetRoas"]
            # 손익분기에서 멀수록 크게 (한 번에 15% 까지), 조금 모자라면 8%
            after = round(cur * (1 + (TROAS_STEP if it.real_roas < it.be * s.down_ratio else 0.08)), 2)
            if gbe * 1.1 > after:
                after = round(min(cur * (1 + TROAS_STEP), gbe * 1.1), 2)
            if after > cur:
                propose("troas_up", name, ctarget, cur, after,
                        f"실제 ROAS {it.real_roas * 100:.0f}% 로 손익분기 아래. 목표를 올리면 구글이 덜 남는 클릭을 덜 삼 (광고비가 줄 수 있음)",
                        level="campaign", campaign=it.name, per_day=per_day, verdict=it.verdict, key=f"{it.id}:troas_up")
                continue
        if value_based and it.verdict == "증액" and c["lostBudget"] < BUDGET_LOST_MIN:
            cur = c["targetRoas"]
            after = round(max(cur * 0.9, gbe * 1.3), 2)     # 낮출 때는 10% 씩, 구글 기준 손익분기의 1.3배 밑으로는 안 내림
            if after < cur:
                propose("troas_down", name, ctarget, cur, after,
                        f"실제 ROAS {it.real_roas * 100:.0f}%, 손익분기의 {it.real_roas / it.be:.1f}배. 목표를 조금 낮추면 더 많이 팔 수 있음 (광고비가 늘 수 있음)",
                        level="campaign", campaign=it.name, per_day=per_day, verdict=it.verdict, key=f"{it.id}:troas_down")
                continue
        if c["sharedBudget"] or not c["budget"]:
            continue
        btarget = {"campaignId": c["id"], "budget": c["budgetResource"]}
        limited = c["lostBudget"] >= BUDGET_LOST_MIN or (c["channel"] in NO_KEYWORDS and per_day >= c["budget"] * 0.9)
        if it.verdict == "증액" and limited:
            after = bounded(c["budget"], 1 + s.step, 100)
            propose("budget_up", name, btarget, round(c["budget"]), round(after),
                    f"실제 ROAS {it.real_roas * 100:.0f}% 로 남는 캠페인인데 예산이 모자라 노출 {c['lostBudget'] * 100:.0f}% 를 놓침"
                    if c["lostBudget"] else f"실제 ROAS {it.real_roas * 100:.0f}% 로 남는 캠페인이 매일 예산을 거의 다 씀",
                    level="campaign", campaign=it.name, per_day=per_day, verdict=it.verdict, key=f"{it.id}:budget_up")
        elif it.verdict in ("감액", "중단 검토") and (is_smart(c) or c["channel"] in NO_KEYWORDS):
            after = bounded(c["budget"], 1 - s.step, 100, 1000)
            if after < c["budget"]:
                propose("budget_down", name, btarget, round(c["budget"]), round(after),
                        f"실제 ROAS {it.real_roas * 100:.0f}% 로 손익분기({it.be * 100:.0f}%) 아래. 자동 입찰 캠페인이라 예산으로 줄임",
                        level="campaign", campaign=it.name, per_day=per_day, verdict=it.verdict, key=f"{it.id}:budget_down")

    # ── 4. 예산 옮기기: 손해 보는 캠페인에서 줄인 만큼, 남는데 예산이 모자란 캠페인으로 (전체 광고비는 그대로) ──
    ups = [p for p in proposals if p["op"] == "budget_up"]
    downs = sorted((p for p in proposals if p["op"] == "budget_down"), key=lambda p: -p["perDayCost"])
    for up in sorted(ups, key=lambda p: -p["perDayCost"]):
        if not downs:
            break
        dn = downs.pop(0)
        frm, to = dn["before"], up["before"]
        amount = math.floor(min(frm * MOVE_SHARE, to * MAX_STEP, frm - 1000) / 100) * 100
        if amount < 1000:
            continue
        proposals.remove(up)
        proposals.remove(dn)
        propose("budget_move", f"{dn['campaign']} → {up['campaign']}",
                {"campaignId": dn["target"]["campaignId"], "toCampaignId": up["target"]["campaignId"]}, frm, frm - amount,
                f"손해 보는 '{dn['campaign']}' 하루 예산에서 {amount:,}원을 빼서, 남는데 예산이 모자란 '{up['campaign']}'에 넣음 (전체 광고비는 그대로). "
                f"받는 쪽: {up['reason']}",
                level="campaign", campaign=dn["campaign"], per_day=dn["perDayCost"] + up["perDayCost"], verdict="감액",
                key=f"move:{dn['target']['campaignId']}>{up['target']['campaignId']}")
        proposals[-1]["moveAmount"] = amount
        proposals[-1]["toBefore"], proposals[-1]["toAfter"] = to, to + amount

    # ── 5. 요일 · 기기: 수동 입찰 검색 캠페인에서 늘 안 팔리는 요일 · 기기는 입찰을 낮춤 (구글 '입찰 조정') ──
    seg_specs = [
        (weekdays, "day", DAYS_KO, DAY_MIN_CLICKS, DAY_MAX_PER_CAMP, "schedule_down", "sched",
         lambda lab, r: f"{lab} {max(1, days // 7)}번 동안", "그날만"),
        (devices, "device", DEVICES_KO, DEV_MIN_CLICKS, DEV_MAX_PER_CAMP, "device_down", "dev",
         lambda lab, r: f"{lab}에서 {days}일 동안", f"그 기기만"),
    ]
    for rows_all, field, labels, min_clk, max_n, op, kp, when, only in seg_specs:
        if not (has_conv and rows_all):
            continue
        by_c: dict[str, list[dict]] = {}
        for w in rows_all:
            by_c.setdefault(w["campaignId"], []).append(w)
        for cid, rows in by_c.items():
            c = camp_by_id.get(cid) or {}
            if c.get("status") != "ENABLED" or c.get("channel") != "SEARCH" or c.get("bidding") not in ("MANUAL_CPC", "ENHANCED_CPC"):
                continue
            it = next((i for i in camps if i.id == f"cmp:{cid}"), None)
            if not it or it.clk < DAY_CAMP_MIN_CLICKS or it.real <= 0:
                continue
            # 구매만 세는 기준이면 요일 · 기기 매출도 캠페인의 '구매 ÷ 전체 전환 매출' 비율로 맞춤
            all_sales = sum(r["sales"] for r in rows)
            scale = (it.sales / all_sales) if all_sales > 0 else 1.0
            keep = (1 - s.organic / 100) * (1 - s.refund / 100)
            vat = 1.1 if s.vat else 1
            camp_vpc = it.real / it.clk
            bad = []
            for r in rows:
                if r["clk"] < min_clk or r["cost"] <= 0 or r[field] not in labels:
                    continue
                real = r["sales"] * scale * keep
                vpc = (real + DAY_PRIOR_CLICKS * camp_vpc) / (r["clk"] + DAY_PRIOR_CLICKS)      # 캠페인 평균 쪽으로 보정
                roas = vpc * r["clk"] / (r["cost"] * vat)
                if roas < it.real_roas * DAY_BAD_RATIO and roas < it.be:
                    bad.append((roas, r, real))
            for roas, r, real in sorted(bad, key=lambda x: x[0])[:max_n]:
                mod = 0.7 if roas < it.be * 0.5 else 0.8
                lab = labels[r[field]]
                per_day = r["cost"] * vat / max(1, run_days / 7) if field == "day" else r["cost"] * vat / max(1, run_days)
                propose(op, f"{it.name} · {lab}", {"campaignId": cid, field: r[field]}, 1.0, mod,
                        f"{when(lab, r)} 클릭 {round(r['clk']):,}번 · 광고비 {round(r['cost'] * vat):,}원에 실제 ROAS 약 {roas * 100:.0f}% "
                        f"(이 캠페인 평균 {it.real_roas * 100:.0f}%, 손익분기 {it.be * 100:.0f}%). {only} 입찰을 {100 - mod * 100:.0f}% 낮춤",
                        level="campaign", campaign=it.name, per_day=per_day, verdict="감액",
                        key=f"{kp}:{cid}:{r[field]}")

    # ── 6. 광고 문구: 같은 광고그룹 안에서 클릭은 받는데 못 파는 문구는 끄고, 잘 파는 문구에 노출을 몰아줌 ──
    if has_conv and ads:
        by_g: dict[str, list[dict]] = {}
        for a in ads:
            by_g.setdefault(a["adgroupId"], []).append(a)
        keep_ = (1 - s.organic / 100) * (1 - s.refund / 100)
        vat_ = 1.1 if s.vat else 1
        for gid, rows in by_g.items():
            on = [a for a in rows if a["status"] == "ENABLED"]
            cid = rows[0]["campaignId"]
            c = camp_by_id.get(cid) or {}
            it = next((i for i in camps if i.id == f"cmp:{cid}"), None)
            if len(on) < 2 or c.get("status") != "ENABLED" or c.get("channel") != "SEARCH" or not it:
                continue
            scale = (it.sales / c["sales"]) if c.get("sales") else 1.0     # 구매만 세는 기준이면 그 비율로 맞춤
            g_clk = sum(a["clk"] for a in on)
            if g_clk <= 0:
                continue
            g_vpc = sum(a["sales"] for a in on) * scale * keep_ / g_clk
            def vpc(a):
                return (a["sales"] * scale * keep_ + AD_PRIOR_CLICKS * g_vpc) / (a["clk"] + AD_PRIOR_CLICKS)
            best = max((a for a in on if a["clk"] >= AD_MIN_CLICKS and a["conv"] >= AD_BEST_MIN_CONV), key=vpc, default=None)
            if not best:
                continue
            bad = []
            for a in on:
                if a is best or a["clk"] < AD_MIN_CLICKS or a["cost"] <= 0:
                    continue
                roas = vpc(a) * a["clk"] / (a["cost"] * vat_)
                if vpc(a) < vpc(best) * AD_BAD_RATIO and roas < it.be:
                    bad.append((vpc(a), a, roas))
            for v, a, roas in sorted(bad, key=lambda x: x[0])[:1]:
                propose("ad_pause", f"{a['adgroup']} · {a['title']}", {"campaignId": cid, "adgroupId": gid, "adId": a["adId"]},
                        "ENABLED", "PAUSED",
                        f"같은 광고그룹에서 이 문구는 클릭 {round(a['clk']):,}번에 클릭당 매출 약 {round(v):,}원, "
                        f"'{best['title']}' 은 약 {round(vpc(best)):,}원 (실제 ROAS {roas * 100:.0f}%, 손익분기 {it.be * 100:.0f}%). "
                        f"끄면 잘 파는 문구에 노출이 몰림",
                        level="ad", campaign=it.name, adgroup=a["adgroup"], per_day=a["cost"] * vat_ / max(1, run_days), verdict="중단 검토",
                        key=f"ad:{gid}~{a['adId']}")

    # 예산 소진 시각: 예산 때문에 노출을 놓치는 캠페인이 하루 광고비를 일찍 다 쓰면, 그 뒤 시간(손님이 사는 시간일 수 있음)엔 광고가 안 나감
    exhausted = []
    if hours:
        acct_sales = sum(r["sales"] for r in hours)
        by_h: dict[str, list[dict]] = {}
        for r in hours:
            by_h.setdefault(r["campaignId"], []).append(r)
        for cid, rows in by_h.items():
            c = camp_by_id.get(cid) or {}
            if c.get("status") != "ENABLED" or c.get("lostBudget", 0) < BUDGET_LOST_MIN:
                continue
            h = exhaust_hour(rows)
            if h is None or h > EXHAUST_EARLY_HOUR - 1:
                continue
            late = sum(r["sales"] for r in hours if r["hour"] >= h) / acct_sales if acct_sales > 0 else 0
            exhausted.append({"campaignId": cid, "campaign": c.get("name", ""), "hour": h, "lateShare": round(late, 3)})
            for p in proposals:
                if p["op"] == "budget_up" and p["target"].get("campaignId") == cid:
                    p["reason"] += f". 예산이 보통 {h}시쯤 바닥나, 계정 매출의 {late * 100:.0f}% 가 나는 그 뒤 시간엔 광고가 꺼져 있음"

    # 지난 성적 되먹이기: 이 계정에서 같은 종류 변경이 자주 나빠졌으면, 이번 제안은 바꾸는 폭을 절반으로 (상태 · 글자 제안은 안내만)
    record = learn(effects)
    careful = {op for op, r in record.items() if r["careful"]}
    for p in proposals:
        if p["op"] not in careful:
            continue
        r = record[p["op"]]
        tail = f" · 이 계정에서 지난 같은 제안 {r['n']}건 중 {r['worse']}건이 나빠져"
        if p["unit"] in ("won", "roas", "mod") and p["op"] != "budget_move" and isinstance(p["before"], (int, float)):
            unit = 0.01 if p["unit"] in ("roas", "mod") else (100 if p["op"].startswith("budget") else 10)
            half = p["before"] + (p["after"] - p["before"]) / 2
            half = round(round(half / unit) * unit, 2) if unit < 1 else int(round(half / unit) * unit)
            if half != p["before"]:
                p["after"] = half
                p["reason"] += tail + "바꾸는 폭을 절반으로 줄임"
                p["careful"] = True
                continue
        p["reason"] += tail + " 신중히 보고 적용해 주세요"
        p["careful"] = True
        p["auto"] = False           # 자주 나빠진 종류는 자동 적용하지 않음

    # 구매 추적 고장 의심이면 줄이기 · 끄기 · 막기 제안은 내지 않음 (고친 뒤 다시 판단)
    held = [p for p in proposals if p["op"] in CUT_OPS] if track["suspect"] else []
    if held:
        proposals = [p for p in proposals if p not in held]

    # 어제 광고비가 튀었으면 늘리는 제안은 하루 쉼 (원인을 모른 채 더 쓰게 하지 않음)
    alerts = find_alerts(daily, why_stopped(status))
    spiked = any(a["type"] in ("spike", "stopped") for a in alerts)      # 멈춘 광고에 예산 · 입찰을 올리자고 하지 않음
    paused_grow = [p for p in proposals if p["op"] in GROW_OPS] if spiked else []
    if paused_grow:
        proposals = [p for p in proposals if p not in paused_grow]

    # 쉬는 기간: 최근에 바꾼 곳은 효과가 나올 때까지 다시 제안하지 않음
    resting = recent_changes(actions, today)
    rested = [p for p in proposals if any(k in resting for k in cooldown_keys(p["op"], p["target"]))]
    if rested:
        proposals = [p for p in proposals if p not in rested]

    # 아끼는 제안(줄이기 · 끄기 · 제외)을 먼저, 같은 종류는 광고비가 큰 것부터
    save_first = {"negative": 0, "pause": 0, "bid_down": 1, "budget_down": 1, "troas_up": 1, "schedule_down": 1, "budget_move": 1, "device_down": 1, "negative_word": 0, "ad_pause": 1,
                  "bid_up": 2, "budget_up": 2, "troas_down": 2, "add_keyword": 2}
    proposals.sort(key=lambda p: (save_first[p["op"]], -p["perDayCost"]))
    proposals = proposals[:MAX_PROPOSALS]

    # ── 합계 · 알림 ──
    cost = sum(i.cost for i in camps)
    gsales = sum(i.extra["googleSales"] for i in camps)
    real = sum(i.real for i in camps)
    profit = sum(i.profit for i in camps) if has_conv else 0
    insights = []
    if basis == "purchase":
        mixed = sum(c.get("googleConv", c["conv"]) for c in campaigns) - sum(c["conv"] for c in campaigns)
        if mixed > 0.5:
            insights.append({"type": "conv", "title": "구매가 아닌 전환은 뺐습니다",
                             "detail": f"구글 '전환' {round(mixed):,}건은 회원가입 · 문의 같은 다른 목표라 이익 계산에서 뺐습니다."})
    if margined:
        insights.append({"type": "margin", "title": "상품별 마진을 반영했습니다",
                         "detail": f"규칙 {len(margin_rules)}개가 {margined}곳에 맞았습니다. 마진이 다른 상품은 매출을 기본 마진 {s.margin:g}% 로 쳤을 때 "
                                   "같은 이익이 나도록 환산해 판단했습니다 (그래서 표의 매출이 구글 화면과 다를 수 있음)."})
    if exhausted:
        insights.append({"type": "exhaust", "title": "하루 예산이 일찍 바닥나는 캠페인이 있습니다",
                         "detail": " · ".join(f"{x['campaign']} {x['hour']}시쯤 (그 뒤 시간에 계정 매출 {x['lateShare'] * 100:.0f}%)" for x in exhausted[:5])
                                   + ". 남는 캠페인이면 예산을 올리고, 아니면 입찰을 낮춰 하루 종일 나가게 하는 편이 낫습니다."})
    if careful:
        lines = ", ".join(f"{OPS[op]} {record[op]['worse']}/{record[op]['n']}건" for op in sorted(careful))
        insights.append({"type": "learned", "title": "지난 적용 성적을 반영했습니다",
                         "detail": f"이 계정에서 자주 나빠진 종류({lines} 나빠짐)는 이번 제안의 바꾸는 폭을 절반으로 줄였습니다."})
    lowq = low_quality(keywords)
    if lowq:
        cnt = {p: sum(1 for x in lowq if p in x["weak"]) for p in QS_PARTS_KO}
        top = max(cnt, key=cnt.get) if any(cnt.values()) else ""
        parts = " · ".join(f"{QS_PARTS_KO[p]} 낮음 {n}개" for p, n in cnt.items() if n)
        insights.append({"type": "quality", "title": f"품질 점수가 낮은 키워드 {len(lowq)}개 (광고비 {sum(x['cost'] for x in lowq):,}원)",
                         "detail": "품질 점수(1~10)가 낮으면 같은 자리에 더 비싼 클릭값을 냅니다. "
                                   + (f"{parts}. 가장 많은 원인부터: {QS_FIX[top]}. " if top else "")
                                   + "광고비 큰 순: " + ", ".join(f"{x['name']}({x['qs']}점)" for x in lowq[:5])})
    if track["suspect"]:
        insights.insert(0, {"type": "tracking_drop", "title": "구매가 갑자기 거의 잡히지 않습니다. 구매 추적을 먼저 확인해 주세요",
                            "detail": f"{track['since']} 부터 최근 {TRACK_DAYS}일 클릭은 {track['recentClicks']:,}번으로 평소대로인데, 클릭당 매출이 평소의 "
                                      f"{track['ratio'] * 100:.0f}% 입니다. 구글 태그 · 결제 완료 페이지 · 품절을 확인해 주세요. "
                                      f"잘못된 숫자로 깎지 않도록 줄이기 · 끄기 · 막기 제안 {len(held)}건을 이번에는 내지 않았습니다."})
    if lag["factor"] > 1:
        insights.append({"type": "lag", "title": f"최근 {lag['recentDays']}일 구매가 아직 덜 잡혀 보정했습니다",
                         "detail": f"구매는 클릭 뒤 며칠 늦게 잡힙니다. 최근 {lag['recentDays']}일은 평소의 {lag['completeness'] * 100:.0f}% 만 잡혀 있어, "
                                   f"그만큼을 채워 판단했습니다 (기간 매출 × {lag['factor']:.3f}). 최근 성과를 실제보다 나쁘게 보고 깎는 일을 막습니다."})
    if rested:
        insights.append({"type": "cooldown", "title": f"최근에 바꾼 {len(rested)}곳은 효과를 보는 중이라 쉬어 갑니다",
                         "detail": "바꾼 뒤 입찰가 · 목표 수익률은 2주, 예산은 1주 동안 다시 제안하지 않습니다. 바꾼 효과가 숫자에 나온 뒤 다시 판단합니다: "
                                   + ", ".join(p["name"] for p in rested[:5])})
    if not has_conv:
        insights.append({"type": "tracking", "title": "구매나 문의가 구글에 잡히지 않습니다",
                         "detail": "쇼핑몰은 구매 전환, 상담 · 신청을 받는 곳은 문의 전환이 잡혀야 광고 성과를 판단할 수 있습니다. 지금은 클릭 효율로만 봤습니다."})
    if waste:
        insights.append({"type": "waste", "title": f"돈만 쓰는 검색어 {len(waste)}개 (광고비 {sum(w['cost'] for w in waste):,}원)",
                         "detail": "등록한 키워드와 다른 검색어에도 광고가 나갑니다. 안 팔린 검색어를 제외 키워드로 막는 것을 제안합니다: "
                                   + ", ".join(w["term"] for w in waste[:5])})
    if winners:
        insights.append({"type": "winners", "title": f"잘 팔리는데 키워드로 등록 안 된 검색어 {len(winners)}개",
                         "detail": "손님이 실제로 친 말 중 손익분기를 넉넉히 넘긴 것입니다. 정확히 맞는 키워드로 따로 넣으면 입찰가와 광고 문구를 맞출 수 있습니다: "
                                   + ", ".join(f"{w['term']}(구매 {w['conv']:g}건)" for w in winners[:5])})
    pmax = [i for i in camps if i.extra.get("channel") == "PERFORMANCE_MAX"]
    if pmax:
        insights.append({"type": "pmax", "title": "실적 최대화 캠페인은 캠페인 단위로만 판단합니다",
                         "detail": "구글이 검색 · 유튜브 · 지도 등에 알아서 내보내는 캠페인이라 키워드별 성과가 보이지 않습니다. "
                                   "예산과 목표 광고 수익률로만 조정합니다."})
    portfolio = [c["name"] for c in campaigns if c["portfolio"] and c["status"] == "ENABLED"]
    if portfolio:
        insights.append({"type": "portfolio", "title": "여러 캠페인이 함께 쓰는 입찰 전략은 화면에서 바꿔 주세요",
                         "detail": "포트폴리오 입찰 전략을 쓰는 캠페인은 목표를 바꾸면 다른 캠페인도 같이 바뀌어 자동 제안에서 뺐습니다: "
                                   + ", ".join(portfolio[:5])})

    def rows(items):
        out = []
        for i in sorted(items, key=lambda x: (VERDICT_ORDER.index(x.verdict), -x.cost)):
            d = i.to_dict()
            d["googleSales"] = round(i.extra.get("googleSales", 0))
            for k in ("channel", "bidding", "budget", "lostBudget", "targetRoas", "status"):
                if k in i.extra:
                    d[k] = i.extra[k]
            if "channel" in d:
                d["channelKo"] = CHANNEL_KO.get(d["channel"], d["channel"])
                d["biddingKo"] = BIDDING_KO.get(d["bidding"], d["bidding"])
            out.append(d)
        return out

    daily_out = []
    for d in daily:
        sales = d["sales"]
        c = d["cost"] * (1.1 if s.vat else 1)
        daily_out.append({"date": d["date"], "cost": round(c), "sales": round(sales),
                          "profit": round(sales * (1 - s.organic / 100) * (1 - s.refund / 100) * m - c) if has_conv else 0})

    return {
        "channel": "google",
        "account": account or {},
        "period": {"since": since or (daily[0]["date"] if daily else ""), "until": until or (daily[-1]["date"] if daily else ""), "days": days},
        "mode": "profit" if has_conv else "efficiency",
        "settings": {"margin": s.margin, "organic": s.organic, "vat": s.vat, "minClicks": s.min_clicks,
                     "refund": s.refund, "basis": basis, "step": s.step},
        "lag": lag,
        "tracking": track,
        "held": len(held),
        "alerts": alerts,
        "lowQuality": lowq[:30],
        "heldGrow": len(paused_grow),
        "exhausted": exhausted,
        "marginApplied": margined,
        "learned": {op: r for op, r in record.items()},
        "resting": len(rested),
        "breakEvenRoas": round(1 / m, 3),
        "googleBreakEvenRoas": round(gbe, 3),
        "totals": {"cost": round(cost), "imp": round(sum(i.imp for i in camps)), "clk": round(sum(i.clk for i in camps)),
                   "googleSales": round(gsales), "sales": round(real), "profit": round(profit),
                   "googleRoas": round(gsales / cost, 3) if cost else 0, "realRoas": round(real / cost, 3) if cost else 0},
        "byVerdict": {v: sum(1 for i in kws if i.verdict == v) for v in VERDICT_ORDER},
        "lossCost": round(sum(i.cost for i in kws if i.verdict in ("중단 검토", "감액"))),
        "wasteCost": sum(w["cost"] for w in waste),
        "campaigns": rows(camps),
        "keywords": rows(kws),
        "wasteTerms": waste[:50],
        "winnerTerms": winners[:30],
        "proposals": proposals,
        "insights": insights,
        "daily": daily_out,
    }


# ───────── 구매 추적 점검 (홈페이지 승인 화면의 '구매 추적 점검표') ─────────
# 구글 광고가 '구매'를 세려면: ① 구매 전환 액션이 있고 ② 켜져 있고 ③ 실제로 잡혀야 합니다.
# 홈페이지에 태그가 있는지는 홈페이지가 직접 봅니다(이쪽은 광고 계정 쪽만).
CONV_HOW = {"WEBPAGE": "홈페이지 태그", "WEBPAGE_CODELESS": "홈페이지 태그", "GOOGLE_ANALYTICS_4_PURCHASE": "GA4 구매",
            "GOOGLE_ANALYTICS_4_CUSTOM": "GA4 이벤트", "UPLOAD_CLICKS": "파일 올리기", "UPLOAD_CALLS": "파일 올리기",
            "AD_CALL": "전화", "WEBSITE_CALL": "전화", "CLICK_TO_CALL": "전화", "STORE_SALES": "매장 판매"}
CONV_KIND = {"PURCHASE": "구매", "SUBMIT_LEAD_FORM": "문의", "CONTACT": "문의", "PHONE_CALL_LEAD": "전화", "IMPORTED_LEAD": "문의",
             "SIGNUP": "회원가입", "ADD_TO_CART": "장바구니", "BEGIN_CHECKOUT": "결제 시작", "PAGE_VIEW": "페이지 방문", "BOOK_APPOINTMENT": "예약"}


def conversion_check(cs: dict | None) -> dict | None:
    """conversion_setup 결과 → {status, title, detail, purchase, recent, actions}. 못 읽었으면 None."""
    if not isinstance(cs, dict):
        return None
    acts = [a for a in cs.get("actions") or [] if a.get("status") != "REMOVED"]
    on = [a for a in acts if a.get("status") == "ENABLED"]
    buy = [a for a in on if a.get("category") == "PURCHASE"]
    known = [a for a in buy if a.get("recent") is not None]
    recent = round(sum(a["recent"] for a in known), 1) if known else None
    if not on:
        st, title, detail = "none", "구글 광고에 전환 액션이 하나도 없습니다", "구매가 몇 건인지 구글이 셀 방법이 없습니다. 구매 전환을 만들고 결제 완료 페이지에 태그를 붙여야 합니다."
    elif not buy:
        st, title, detail = "no_purchase", "구매 전환이 없습니다 (다른 전환만 있음)", "문의 · 페이지 방문 같은 전환만 있어 매출을 알 수 없습니다. '구매' 종류의 전환을 하나 만들어 주세요."
        lead = [a for a in on if CONV_KIND.get(a.get("category", "")) in ("문의", "전화", "예약")]
        if lead:
            got = [a["recent"] for a in lead if a.get("recent") is not None]
            title = "구매 전환은 없고 문의 전환이 있습니다" + (" (최근 30일 0건)" if got and not sum(got) else "")
            detail = ("상담 · 신청을 받는 곳이면 문의 전환이 맞습니다. " + ("다만 최근 30일 한 건도 잡히지 않아, 신청을 마쳤을 때 신호가 가는지 확인해 주세요. " if got and not sum(got) else "")
                      + "쇼핑몰이면 '구매' 종류의 전환을 따로 만들어 주세요.")
    elif recent == 0:
        st, title, detail = "silent", "구매 전환은 있는데 최근 30일 동안 한 건도 잡히지 않았습니다", "결제 완료 페이지에 태그가 빠졌거나, 태그는 있는데 구매 신호(이벤트)가 안 나가는 경우가 많습니다."
    else:
        st, title, detail = "ok", "구매 전환이 잡히고 있습니다", ""
    return {"status": st, "title": title, "detail": detail, "trackingStatus": cs.get("status", ""),
            "purchase": len(buy), "recent": recent,
            "actions": [{"name": a.get("name", ""), "category": a.get("category", ""), "kind": CONV_KIND.get(a.get("category", ""), "기타"), "how": CONV_HOW.get(a.get("type", ""), "기타"),
                         "on": a.get("status") == "ENABLED", "primary": bool(a.get("primary")), "recent": a.get("recent")} for a in acts[:12]]}
