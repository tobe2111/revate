"""연습용 가상 메타 광고 성과.

메타 샌드박스(연습용) 광고 계정은 광고가 실제로 나가지 않아 성과 숫자가 없습니다.
그래서 리포트 전체를 미리 돌려볼 수 있게, 실제 쇼핑몰에서 흔히 보이는 상황을 담은 가상 데이터를 만듭니다.
  - 잘 되는 영상 소재 (증액 후보)
  - 처음엔 좋았지만 같은 사람에게 너무 자주 보여 지친 이미지 소재 (소재 교체)
  - 클릭은 많은데 안 팔리는 카드뉴스 (중단 검토)
  - '보기만 하고 산' 구매가 많은 리타겟팅 (메타 숫자가 부풀려진 예)
  - 막 시작해 데이터가 적은 소재 (판단 보류)
숫자는 매번 똑같이 나오도록 고정된 씨앗(seed)으로 만듭니다.
"""

from __future__ import annotations

import datetime as dt
import random

AOV = 55_000   # 평균 주문 금액 (원)

# (캠페인, 광고세트, 광고, 하루 광고비, 노출당 비용(CPM), 처음 클릭률, 클릭→구매율, 보기만 하고 산 구매(클릭 구매 대비), 피로 여부, 시작일(28일 중))
PROFILES = [
    ("봄 신상 판매", "관심사_2030여성", "영상_착용샷_15초", 60_000, 9_000, 0.018, 0.060, 0.25, False, 0),
    ("봄 신상 판매", "관심사_2030여성", "이미지_20%할인", 50_000, 8_000, 0.022, 0.050, 0.30, True, 0),
    ("봄 신상 판매", "관심사_4050여성", "카드뉴스_사이즈팁", 35_000, 7_500, 0.016, 0.006, 0.20, False, 0),
    ("봄 신상 판매", "리타겟팅_장바구니", "장바구니_리마인드", 25_000, 14_000, 0.020, 0.065, 1.40, False, 0),
    ("어드밴티지+ 쇼핑", "어드밴티지+_전체", "카탈로그_자동", 70_000, 8_500, 0.012, 0.035, 0.45, False, 0),
    ("봄 신상 판매", "관심사_2030여성", "영상_사이즈비교", 45_000, 8_500, 0.020, 0.090, 0.60, False, 14),
    ("어드밴티지+ 쇼핑", "어드밴티지+_전체", "UGC_고객후기", 6_000, 8_500, 0.017, 0.020, 0.30, False, 26),
    ("브랜드 알리기", "넓은타겟_전국", "브랜드영상_30초", 40_000, 4_000, 0.010, 0.000, 0.00, False, 0),
]

# 상담 신청(잠재 고객 양식) 광고: (캠페인, 광고세트, 광고, 하루 광고비, CPM, 클릭률, 클릭→신청율)
LEAD_PROFILES = [
    ("상담 신청 받기", "관심사_인테리어", "상담폼_무료견적", 30_000, 7_000, 0.015, 0.12),
    ("상담 신청 받기", "관심사_인테리어", "상담폼_시공사례", 25_000, 7_000, 0.014, 0.09),
    ("상담 신청 받기", "유사타겟_기존고객", "상담폼_이벤트경품", 25_000, 9_000, 0.020, 0.025),
]


def _id(prefix: str, name: str) -> str:
    return prefix + str(sum(map(ord, name)) * 7919)     # 이름으로 정해지는 가짜 번호 (매번 같음)


def generate(until: dt.date | None = None, days: int = 28, seed: int = 7) -> tuple[list[dict], list[dict], list[dict], dict]:
    """(하루별 행, 최근 7일 합계 행, 그 전 7일 합계 행, 계정 정보) — meta_api.normalize 와 같은 형식."""
    rnd = random.Random(seed)
    until = until or (dt.date.today() - dt.timedelta(days=1))
    start = until - dt.timedelta(days=days - 1)
    daily: list[dict] = []
    for camp, adset, ad, budget, cpm, ctr0, cvr, view_ratio, tired, first in PROFILES:
        for n in range(first, days):
            day = start + dt.timedelta(days=n)
            spend = budget * rnd.uniform(0.85, 1.1)
            imp = spend / cpm * 1000
            age = n - first
            ctr = ctr0 * (max(0.45, 1 - 0.035 * max(0, age - 8)) if tired else rnd.uniform(0.9, 1.1))
            clicks = imp * ctr
            buys = clicks * cvr * rnd.uniform(0.7, 1.3)
            view_buys = buys * view_ratio * rnd.uniform(0.8, 1.2)
            freq = (1.2 + 0.11 * age) if tired else (1.3 + 0.015 * age)
            daily.append({
                "date": day.isoformat(), "campaign_id": _id("c", camp), "campaign": camp,
                "objective": "OUTCOME_AWARENESS" if camp.startswith("브랜드") else "OUTCOME_SALES",
                "adset_id": _id("s", adset), "adset": adset, "ad_id": _id("a", ad), "ad": ad,
                "spend": round(spend), "imp": round(imp), "reach": round(imp / freq), "freq": round(freq, 2),
                "link_clk": round(clicks), "conv_click": round(buys, 1), "conv_view": round(view_buys, 1),
                "value_click": round(buys * AOV * rnd.uniform(0.9, 1.1)),
                "value_view": round(view_buys * AOV * rnd.uniform(0.9, 1.1)),
                "lead_click": 0, "lead_view": 0,
                "landing": round(clicks * 0.78), "cart": round(clicks * 0.78 * 0.16 * (0.6 if n >= days - 7 else 1)), "checkout": round(buys * 1.7),
            })
    for camp, adset, ad, budget, cpm, ctr, lead_rate in LEAD_PROFILES:
        for n in range(days):
            day = start + dt.timedelta(days=n)
            spend = budget * rnd.uniform(0.85, 1.1)
            imp = spend / cpm * 1000
            clicks = imp * ctr * rnd.uniform(0.9, 1.1)
            leads = clicks * lead_rate * rnd.uniform(0.7, 1.3)
            freq = 1.3 + 0.015 * n
            daily.append({
                "date": day.isoformat(), "campaign_id": _id("c", camp), "campaign": camp, "objective": "OUTCOME_LEADS",
                "adset_id": _id("s", adset), "adset": adset, "ad_id": _id("a", ad), "ad": ad,
                "spend": round(spend), "imp": round(imp), "reach": round(imp / freq), "freq": round(freq, 2),
                "link_clk": round(clicks), "conv_click": 0, "conv_view": 0, "value_click": 0, "value_view": 0,
                "lead_click": round(leads), "lead_view": 0,
            })

    def window(lo: int, hi: int) -> list[dict]:
        first_day = (start + dt.timedelta(days=lo)).isoformat()
        last_day = (start + dt.timedelta(days=hi - 1)).isoformat()
        agg: dict[str, dict] = {}
        for r in daily:
            if first_day <= r["date"] <= last_day:
                a = agg.setdefault(r["ad_id"], {**r, "spend": 0, "imp": 0, "link_clk": 0, "conv_click": 0,
                                               "conv_view": 0, "value_click": 0, "value_view": 0,
                                               "lead_click": 0, "lead_view": 0, "freq": 0})
                for k in ("spend", "imp", "link_clk", "conv_click", "conv_view", "value_click", "value_view",
                          "lead_click", "lead_view"):
                    a[k] += r[k]
                a["freq"] = max(a["freq"], r["freq"])      # 7일 빈도 ≈ 그 주 가장 높은 날 수준
        for a in agg.values():
            a["reach"] = round(a["imp"] / a["freq"]) if a["freq"] else 0
            a["date"] = first_day
        return list(agg.values())

    account = {"id": "act_demo", "name": "연습용 가상 쇼핑몰", "currency": "KRW", "demo": True}
    return daily, window(days - 7, days), window(days - 14, days - 7), account


# 리포트 머리의 '광고하는 페이지' 예시 (가상)
PAGES = [{"id": "page_demo", "name": "연습용 가상 쇼핑몰", "followers": 12840, "managed": True}]


# 새 소재 문구 예시 (가상, copy_ideas.make 모양)
IDEAS = {"why": "지금 소재가 지쳐 바꿀 때가 됐습니다.", "from": ["영상_착용샷_15초"], "ideas": [
    {"angle": "입는 장면", "headline": "출근도 주말도 이 셔츠 하나로", "body": "구김이 적은 셔츠라 가방에 넣었다 꺼내도 그대로 입습니다. 사이즈표를 보고 내 사이즈를 확인해 보세요.",
     "scene": "첫 3초: 가방에서 셔츠를 꺼내 한 번 털어 입는 모습. 이어서 사무실과 카페에서 입은 모습."},
    {"angle": "고르는 걱정", "headline": "사이즈 고르기 어려우셨죠", "body": "키와 평소 사이즈별로 입은 모습을 한 장에 모았습니다. 나와 비슷한 사람의 사진을 보고 골라 보세요.",
     "scene": "키가 다른 두세 사람이 같은 셔츠를 입고 나란히 선 사진."}]}


def expert(daily: list[dict]) -> dict:
    """전문가 진단용 가상 자료: 학습 상태 · 소재 등급 · 노출 위치 · 나이 성별 (diagnose.diagnose 의 인자 모양)."""
    camps: dict[str, dict] = {}
    for r in daily:
        c = camps.setdefault(r["campaign_id"], {**r, **{k: 0 for k in SUMS}})
        for k in SUMS:
            c[k] += r[k]

    def split(keys, parts):
        return [{**c, **{k: c[k] * w for k in SUMS}, **{k: c[k] * w * lift for k in SUMS if k.startswith(("conv", "value", "lead"))}, **dict(zip(keys, names))}
                for c in camps.values() for *names, w, lift in parts]
    return {
        "states": [{"id": _id("s", n), "effective_status": "ACTIVE", "learning_stage_info": {"status": st}} for n, st in
                   (("관심사_2030여성", "SUCCESS"), ("관심사_4050여성", "FAIL"), ("리타겟팅_장바구니", "FAIL"), ("어드밴티지+_전체", "SUCCESS"))],
        "ranks": [{"ad_id": _id("a", "카드뉴스_사이즈팁"), "impressions": 30000, "quality_ranking": "AVERAGE", "engagement_rate_ranking": "AVERAGE",
                   "conversion_rate_ranking": "BELOW_AVERAGE_20"}],
        "place": split(("publisher_platform", "platform_position"), (("instagram", "instagram_reels", 0.42, 1.2), ("instagram", "feed", 0.28, 1.0),
                       ("instagram", "instagram_stories", 0.16, 0.8), ("facebook", "feed", 0.14, 0.7))),
        "people": split(("age", "gender"), (("25-34", "female", 0.45, 1.25), ("35-44", "female", 0.30, 1.0), ("45-54", "female", 0.15, 0.6), ("25-34", "male", 0.10, 0.5))),
    }


def creative(rep: dict) -> tuple[list[dict], list[dict]]:
    """소재 성적표용 가상 자료: 이름에 '영상 · 릴스'가 있으면 영상으로 봄 (creatives.build 의 뒤 두 인자)."""
    views, made = [], []
    old = (dt.date.today() - dt.timedelta(days=41)).isoformat()
    rates = ((0.31, 0.34), (0.12, 0.30), (0.24, 0.11), (0.23, 0.28))
    n = 0
    for a in rep["ads"]:
        video = any(w in a["name"] for w in ("영상", "릴스"))
        v = {"ad_id": a["id"], "impressions": a["imp"], "inline_link_clicks": a["clk"]}
        if video:
            hook, hold = rates[n % len(rates)]
            n += 1
            v["actions"] = [{"action_type": "video_view", "value": round(a["imp"] * hook)}]
            v["video_thruplay_watched_actions"] = [{"action_type": "video_view", "value": round(a["imp"] * hook * hold)}]
        views.append(v)
        made.append({"id": a["id"], "created_time": old, "creative": {"object_type": "VIDEO"} if video else
                     {"object_story_spec": {"link_data": {"child_attachments": [{}]} if "카드" in a["name"] else {}}, "object_type": "PHOTO"}})
    return views, made


SUMS = ("spend", "imp", "reach", "link_clk", "conv_click", "conv_view", "value_click", "value_view", "lead_click", "lead_view")
