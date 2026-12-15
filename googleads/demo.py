"""연습용 가상 구글 광고 성과.

구글 개발자 토큰이 승인되기 전에는 실제 광고주 계정을 볼 수 없고, 테스트 계정은 광고가 나가지 않아 숫자가 0입니다.
그래서 흔한 상황을 담은 가상 쇼핑몰 데이터로 리포트 · 승인 화면 전체를 미리 확인합니다.
  - 잘 되는데 예산이 모자란 검색 캠페인 (예산 올림)
  - 수동 입찰 키워드: 잘 되는 것(입찰가 올림), 손해(입찰가 낮춤), 클릭만 많고 안 팔림(끄기)
  - 돈만 쓰는 검색어 '무료 · 중고 · 만들기' (제외 키워드)
  - 손익분기 아래인 '목표 광고 수익률' 캠페인 (목표 올림)
  - 실적 최대화(PMax) 캠페인 (캠페인 단위로만)
  - 회원가입 전환이 섞인 계정 (구매만 따로 셈)
숫자는 매번 똑같이 나오도록 고정된 씨앗(seed)으로 만듭니다.
"""

from __future__ import annotations

import datetime as dt
import json
import random

AOV = 48_000   # 평균 주문 금액 (원)

# 캠페인: (번호, 이름, 채널, 입찰 방식, 목표 수익률, 하루 예산, 예산 부족으로 놓친 노출, 클릭당 비용, 하루 클릭, 구매율, 회원가입 전환 비율)
CAMPAIGNS = [
    ("101", "검색_브랜드", "SEARCH", "MANUAL_CPC", 0, 30_000, 0.0, 250, 90, 0.09, 0.3),
    ("102", "검색_일반키워드", "SEARCH", "MANUAL_CPC", 0, 120_000, 0.05, 620, 160, 0.022, 0.4),
    ("103", "검색_선물_목표수익률", "SEARCH", "TARGET_ROAS", 3.5, 80_000, 0.02, 700, 105, 0.012, 0.2),
    ("104", "실적최대화_전체상품", "PERFORMANCE_MAX", "MAXIMIZE_CONVERSION_VALUE", 4.0, 100_000, 0.0, 380, 250, 0.03, 0.1),
    ("105", "검색_시즌특가", "SEARCH", "MAXIMIZE_CONVERSION_VALUE", 0, 50_000, 0.35, 450, 108, 0.04, 0.1),
]

# 키워드 (캠페인, 광고그룹, 키워드, 일치 유형, 입찰가, 클릭 비중, 구매율 배수)
KEYWORDS = [
    ("101", "브랜드", "유어몰", "EXACT", 300, 0.7, 1.2),
    ("101", "브랜드", "유어몰 쿠폰", "PHRASE", 280, 0.3, 0.6),
    ("102", "텀블러", "보온 텀블러", "PHRASE", 700, 0.30, 1.6),
    ("102", "텀블러", "텀블러 추천", "BROAD", 650, 0.25, 0.25),
    ("102", "텀블러", "스텐 텀블러 대용량", "PHRASE", 600, 0.15, 1.2),
    ("102", "머그컵", "머그컵", "BROAD", 680, 0.20, 0.0),
    ("102", "머그컵", "예쁜 머그컵", "PHRASE", 520, 0.10, 0.9),
    ("103", "선물", "집들이 선물", "PHRASE", 0, 0.6, 0.7),
    ("103", "선물", "커플 선물", "BROAD", 0, 0.4, 0.4),
    ("105", "특가", "텀블러 특가", "PHRASE", 0, 1.0, 1.0),
]

# 품질 점수가 낮은 키워드 (키워드: (점수, 낮은 부분)). 나머지는 7점 · 모두 보통
LOW_QS = {"텀블러 추천": (3, ("ctr", "ad")), "머그컵": (4, ("lp",)), "스텐 텀블러 대용량": (4, ("ad",))}
QS_FIELD = {"ctr": "ctr", "ad": "ad", "lp": "lp"}

# 실제로 친 검색어 (캠페인, 광고그룹, 검색어, 28일 클릭, 구매 수)
TERMS = [
    ("102", "텀블러", "텀블러 무료 나눔", 48, 0),
    ("102", "텀블러", "중고 텀블러", 80, 0),
    ("102", "머그컵", "중고 머그컵", 34, 0),
    ("102", "텀블러", "중고 보온병 싸게", 28, 0),
    ("102", "머그컵", "머그컵 만들기", 110, 0),
    ("102", "텀블러", "보온 텀블러 500ml", 120, 9),
    ("102", "텀블러", "텀블러 세척 방법", 22, 0),
    ("103", "선물", "집들이 선물 추천", 90, 2),
    ("101", "브랜드", "유어몰", 1500, 210),
    ("102", "머그컵", "머그컵", 70, 1),
]


def generate(until: dt.date | None = None, days: int = 28, seed: int = 11) -> dict:
    """{campaigns, keywords, terms, daily, purchase, account}: google_api 의 normalize_* 와 같은 모양."""
    rnd = random.Random(seed)
    until = until or (dt.date.today() - dt.timedelta(days=1))
    start = until - dt.timedelta(days=days - 1)
    campaigns, purchase_c = [], {}
    daily: dict[str, dict] = {}
    for cid, name, ch, bid, troas, budget, lost, cpc, clk_day, cvr, signup in CAMPAIGNS:
        clk = cost = buys = val = 0.0
        for n in range(days):
            d = (start + dt.timedelta(days=n)).isoformat()
            c = clk_day * rnd.uniform(0.85, 1.15)
            k = c * cpc * rnd.uniform(0.9, 1.1)
            if ch == "PERFORMANCE_MAX" or lost >= 0.1:
                k = min(k, budget * rnd.uniform(0.95, 1.02))
            b = c * cvr * rnd.uniform(0.7, 1.3)
            v = b * AOV * rnd.uniform(0.9, 1.1)
            clk += c; cost += k; buys += b; val += v
            a = daily.setdefault(d, {"date": d, "cost": 0.0, "clk": 0.0, "conv": 0.0, "sales": 0.0})
            a["cost"] += k; a["clk"] += c; a["conv"] += b; a["sales"] += v
        campaigns.append({
            "id": cid, "name": name, "status": "ENABLED", "channel": ch, "bidding": bid, "portfolio": False,
            "targetRoas": troas, "targetCpa": 0.0, "budgetResource": f"customers/1234567890/campaignBudgets/9{cid}",
            "budget": float(budget), "sharedBudget": False, "lostBudget": lost, "impShare": 0.6,
            "cost": round(cost), "imp": round(clk * 18), "clk": round(clk),
            "conv": round(buys * (1 + signup), 1), "sales": round(val), })
        purchase_c[cid] = {"conv": round(buys, 1), "sales": round(val)}

    cby = {c["id"]: c for c in campaigns}
    keywords, purchase_k = [], {}
    for i, (cid, grp, text, match, bid, share, mult) in enumerate(KEYWORDS):
        c = cby[cid]
        gid = f"20{cid}{sum(map(ord, grp)) % 97:02d}"
        crit = str(3000 + i)
        clk = c["clk"] * share
        cost = c["cost"] * share * (bid / max(1, CAMPAIGNS[[x[0] for x in CAMPAIGNS].index(cid)][7]) if bid else 1)
        cvr = CAMPAIGNS[[x[0] for x in CAMPAIGNS].index(cid)][9] * mult
        buys = clk * cvr
        val = buys * AOV
        keywords.append({"campaignId": cid, "campaign": c["name"], "adgroupId": gid, "adgroup": grp, "criterionId": crit,
                         "text": text, "match": match, "status": "ENABLED", "bid": float(bid or 0), "ownBid": bool(bid),
                         "qs": float(LOW_QS.get(text, (7,))[0]),
                         "qsParts": {p: ("BELOW_AVERAGE" if p in LOW_QS.get(text, (7, ()))[1] else "AVERAGE") for p in QS_FIELD},
                         "cost": round(cost), "imp": round(clk * 18), "clk": round(clk),
                         "conv": round(buys * 1.3, 1), "sales": round(val)})
        purchase_k[f"{gid}~{crit}"] = {"conv": round(buys, 1), "sales": round(val)}

    terms, purchase_t = [], {}
    for cid, grp, term, clk, buys in TERMS:
        c = cby[cid]
        cpc = c["cost"] / c["clk"]
        gid = f"20{cid}{sum(map(ord, grp)) % 97:02d}"
        terms.append({"campaignId": cid, "campaign": c["name"], "adgroupId": gid, "adgroup": grp, "term": term,
                      "status": "NONE", "cost": round(clk * cpc), "imp": clk * 15, "clk": clk,
                      "conv": buys + (2 if buys == 0 and clk > 40 else 0), "sales": round(buys * AOV)})
        purchase_t[f"{cid}|{term}"] = {"conv": buys, "sales": round(buys * AOV)}

    account = {"id": "123-456-7890", "name": "연습용 가상 쇼핑몰 (구글)", "currency": "KRW", "demo": True}
    # 캠페인 × 요일: 일반 키워드 캠페인(102)은 일요일에 거의 안 팔림 (요일 입찰 낮춤 제안 예시)
    weekdays = []
    days_en = ["MONDAY", "TUESDAY", "WEDNESDAY", "THURSDAY", "FRIDAY", "SATURDAY", "SUNDAY"]
    for c in campaigns:
        for i, dname in enumerate(days_en):
            sales_w = 0.15 if (c["id"] == "102" and dname == "SUNDAY") else 1.0
            share = 1 / 7
            weekdays.append({"campaignId": c["id"], "day": dname, "cost": round(c["cost"] * share), "clk": round(c["clk"] * share),
                             "conv": round(c["conv"] * share * sales_w, 1), "sales": round(c["sales"] * share * sales_w * 7 / (6 + (0.15 if c["id"] == "102" else 1)))})
    # 캠페인 × 기기: 일반 키워드 캠페인(102)은 PC 에서 거의 안 팔림 (기기 입찰 낮춤 제안 예시)
    devices = []
    for c in campaigns:
        pc_w = 0.15 if c["id"] == "102" else 1.0
        for dev, share in (("MOBILE", 0.7), ("DESKTOP", 0.3)):
            w = pc_w if dev == "DESKTOP" else 1.0
            norm = 0.7 + 0.3 * pc_w
            devices.append({"campaignId": c["id"], "device": dev, "cost": round(c["cost"] * share), "clk": round(c["clk"] * share),
                            "conv": round(c["conv"] * share * w / norm, 1), "sales": round(c["sales"] * share * w / norm)})
    # 광고그룹 × 광고 문구: 광고그룹마다 문구 2개. '텀블러' 광고그룹의 두 번째 문구는 클릭은 받는데 거의 못 팜
    ads, by_g = [], {}
    for k in keywords:
        a = by_g.setdefault(k["adgroupId"], {"campaignId": k["campaignId"], "campaign": k["campaign"], "adgroup": k["adgroup"],
                                             "cost": 0.0, "clk": 0.0, "conv": 0.0, "sales": 0.0})
        for f in ("cost", "clk", "conv", "sales"):
            a[f] += k[f]
    for n, (gid, a) in enumerate(sorted(by_g.items())):
        weak = a["adgroup"] == "텀블러" and a["campaignId"] == "102"
        for j, (title, share, sw) in enumerate(((f"{a['adgroup']} 오늘 출발", 0.55, 0.92 if weak else 1.0),
                                                 (f"{a['adgroup']} 최저가 모음", 0.45, 0.1 if weak else 1.0))):
            ads.append({"campaignId": a["campaignId"], "campaign": a["campaign"], "adgroupId": gid, "adgroup": a["adgroup"],
                        "adId": str(7000 + n * 2 + j), "status": "ENABLED", "title": title, "rsa": True,
                        "headlines": [title, f"{a['adgroup']} 모음"], "descriptions": [f"{a['adgroup']}, 오늘 주문하면 내일 출발합니다."],
                        "finalUrl": "https://shop.example.com/",
                        "cost": round(a["cost"] * share), "imp": round(a["clk"] * share * 18), "clk": round(a["clk"] * share),
                        "conv": round(a["conv"] * share * sw / (0.55 * (0.92 if weak else 1) + 0.45 * (0.1 if weak else 1)), 1),
                        "sales": round(a["sales"] * share * sw / (0.55 * (0.92 if weak else 1) + 0.45 * (0.1 if weak else 1)))})
    # 캠페인 × 시간대: 예산이 모자란 '시즌특가'(105)는 오후 3시쯤 하루 예산을 다 씀. 손님은 저녁에도 삼
    hours = []
    shape = [0.2, 0.1, 0.1, 0.1, 0.1, 0.2, 0.4, 0.7, 1.0, 1.1, 1.2, 1.2, 1.3, 1.2, 1.1, 1.1, 1.2, 1.3, 1.5, 1.7, 1.8, 1.6, 1.0, 0.5]
    for c in campaigns:
        cut = 15 if c["id"] == "105" else 24
        w_cost = [x if h < cut else 0.0 for h, x in enumerate(shape)]
        for h in range(24):
            hours.append({"campaignId": c["id"], "hour": h, "cost": round(c["cost"] * w_cost[h] / sum(w_cost)),
                          "clk": round(c["clk"] * w_cost[h] / sum(w_cost)),
                          "conv": round(c["conv"] * w_cost[h] / sum(w_cost), 1), "sales": round(c["sales"] * w_cost[h] / sum(w_cost))})
    return {"campaigns": campaigns, "keywords": keywords, "terms": terms, "weekdays": weekdays, "devices": devices, "ads": ads, "hours": hours,
            "daily": [{k: (round(v, 1) if isinstance(v, float) else v) for k, v in d.items()} for d in sorted(daily.values(), key=lambda x: x["date"])],
            "purchase": {"campaign": purchase_c, "keyword": purchase_k, "term": purchase_t},
            "account": account, "since": start.isoformat(), "until": until.isoformat(), "days": days}


def effects(today: dt.date) -> list[dict]:
    """연습 화면용 가짜 '적용 효과' 3줄 (effects.measure 와 같은 모양)."""
    done = (today - dt.timedelta(days=16)).isoformat() + "T01:00:00+00:00"
    row = lambda i, op, label, name, frm, to, b, a, v: {   # noqa: E731
        "actionId": i, "op": op, "label": label, "name": name, "from": frm, "to": to, "doneAt": done, "days": 14,
        "before": b, "after": a, "verdict": v}
    return [
        row(1, "bid_down", "입찰가 낮춤", "텀블러", "700", "560",
            {"cost": 182000, "clk": 260, "conv": 3, "sales": 210000, "profit": -119000},
            {"cost": 121000, "clk": 205, "conv": 3, "sales": 205000, "profit": -59500}, "좋아짐"),
        row(2, "negative", "제외 키워드 등록", "중고 텀블러", "", "[중고 텀블러]",
            {"cost": 41000, "clk": 58, "conv": 0, "sales": 0, "profit": -41000},
            {"cost": 0, "clk": 0, "conv": 0, "sales": 0, "profit": 0}, "좋아짐"),
        row(3, "budget_up", "하루 예산 올림", "브랜드_검색", "50000", "60000",
            {"cost": 610000, "clk": 1400, "conv": 52, "sales": 3100000, "profit": 320000},
            {"cost": 690000, "clk": 1580, "conv": 55, "sales": 3240000, "profit": 282000}, "비슷"),
    ]


# 처음 세팅안 연습용: 구글 키워드 도구가 돌려주는 모양 (새로 맡은 '강남 치과'를 가정)
SETUP_BRIEF = {"business": "치과", "region": "강남", "url": "https://example.com", "budget": 50000}
SETUP_IDEAS = [
    {"keyword": "강남 치과", "monthly": 9000, "comp": "HIGH", "low": 1200, "high": 5200},
    {"keyword": "강남역 치과", "monthly": 3000, "comp": "HIGH", "low": 900, "high": 3900},
    {"keyword": "강남 임플란트 치과", "monthly": 1200, "comp": "HIGH", "low": 2500, "high": 9000},
    {"keyword": "치과 임플란트", "monthly": 20000, "comp": "HIGH", "low": 2000, "high": 9000},
    {"keyword": "치과 스케일링", "monthly": 6000, "comp": "MEDIUM", "low": 600, "high": 2500},
    {"keyword": "치과 추천", "monthly": 4000, "comp": "MEDIUM", "low": 700, "high": 2800},
]


class SetupIdeas:
    """setup_google.build_setup 에 넣는 가짜 키워드 도구."""
    def keyword_ideas(self, cid, seeds, url=""):
        return [dict(x) for x in SETUP_IDEAS]


# 구매 추적 점검 예시: 구매 전환은 있는데 GA4 쪽은 최근 30일 0건
CONVERSION_SETUP = {"status": "CONVERSION_TRACKING_MANAGED_BY_SELF", "actions": [
    {"id": "11", "name": "구매 완료 (홈페이지 태그)", "status": "ENABLED", "category": "PURCHASE", "type": "WEBPAGE", "primary": True, "recent": 42.0},
    {"id": "12", "name": "GA4 purchase", "status": "ENABLED", "category": "PURCHASE", "type": "GOOGLE_ANALYTICS_4_PURCHASE", "primary": False, "recent": 0.0},
    {"id": "13", "name": "상담 신청", "status": "ENABLED", "category": "SUBMIT_LEAD_FORM", "type": "WEBPAGE", "primary": False, "recent": 7.0},
]}


def copy_ask(system, user, schema):
    """광고 문구 제안용 가짜 AI (가상 리포트에서 모양을 보여 주기 위함)."""
    g = json.loads(user).get("광고그룹", "상품")
    return {"headlines": [f"{g} 골라 담기", f"매일 쓰는 {g}", f"{g} 선물 포장", f"{g} 색상별 모음", f"{g} 후기 확인"],
            "descriptions": [f"쓰임새에 맞는 {g}, 비교해 보고 고르세요.", f"{g} 상세 사진과 크기를 한눈에 확인하세요."],
            "angle": "가격 대신 고르는 즐거움 · 선물 쪽으로"}
