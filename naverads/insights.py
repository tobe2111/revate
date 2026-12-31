"""'더 아낄 수 있는 곳' 찾기, 요일·시간대·기기·검색어·광고 문구.

모든 판단은 '실제 이익' 기준(전환 추적이 있는 계정)입니다. 전환 추적이 없는 계정은
요일·시간대·기기 손익을 말하지 않고, 검색어·문구처럼 클릭 효율로 볼 수 있는 것만 봅니다.
"""

from __future__ import annotations

import datetime as dt
import math
from statistics import NormalDist

from analyze import Settings, pct, won
from calendar_kr import day_off
from naver_api import to_num

WEEKDAYS = ["월", "화", "수", "목", "금", "토", "일"]
DEVICE_NAMES = {"P": "PC", "PC": "PC", "M": "모바일", "MOBILE": "모바일", "MO": "모바일"}
MIN_SHARE = 0.08          # 전체 광고비의 8% 이상 쓰는 구간만 말함
# 사려는 사람이 아닐 가능성이 큰 검색어 (제외 키워드 후보)
JUNK_WORDS = ("무료", "공짜", "중고", "알바", "구인", "채용", "하는법", "하는 법", "만드는법", "만들기", "뜻",
              "도안", "diy", "DIY", "부업", "나눔", "당근", "이벤트 당첨", "재택", "버리는", "폐기",
              # 상호가 작품 · 노래 이름과 겹칠 때 들어오는 검색 (예: '스타라이트 영화'). 업체가 이 말을 키워드로 쓰면 빠짐
              "영화", "드라마", "다시보기", "줄거리", "결말", "출연진", "가사", "ost", "OST", "웹툰", "몇부작")


def _row(key: str, cost: float, clk: float, conv: float, sales: float, s: Settings, imp: float = 0) -> dict:
    cost_v = cost * (1.1 if s.vat else 1)
    real = sales * (1 - s.organic / 100) * (1 - s.refund / 100)     # 키워드 이익 계산과 같은 기준
    return {"key": key, "cost": round(cost_v), "clk": round(clk), "conv": round(conv, 1), "sales": round(sales),
            "profit": round(real * s.margin / 100 - cost_v), "roas": round(real / cost_v, 3) if cost_v else 0, "imp": round(imp)}


def weekday_rows(daily: list[dict], s: Settings) -> list[dict]:
    """일별 추이(이미 부가세 반영)로 요일별 합계. API 추가 호출 없음."""
    acc = {w: [0.0, 0.0, 0.0, 0.0, 0.0] for w in WEEKDAYS}
    for d in daily:
        w = WEEKDAYS[dt.date.fromisoformat(d["date"]).weekday()]
        cost_raw = d["cost"] / (1.1 if s.vat else 1)
        for i, v in enumerate((cost_raw, d.get("clk", 0), d.get("conv", 0), d.get("sales", 0), d.get("imp") or 0)):
            acc[w][i] += v
    return [_row(w, *acc[w][:4], s, acc[w][4]) for w in WEEKDAYS]


def breakdown_rows(raw: dict[str, dict], s: Settings, kind: str) -> list[dict]:
    rows = []
    for key, v in raw.items():
        if kind == "device":
            key = DEVICE_NAMES.get(str(key).upper(), str(key))
        elif kind == "hour":
            key = f"{int(to_num(key)):02d}"
        rows.append(_row(key, to_num(v.get("salesAmt")), to_num(v.get("clkCnt")), to_num(v.get("ccnt")),
                         to_num(v.get("convAmt")), s, to_num(v.get("impCnt"))))
    merged: dict[str, dict] = {}
    for r in rows:   # 같은 이름(예: 'P' 와 'PC')은 합침
        m = merged.setdefault(r["key"], {"key": r["key"], "cost": 0, "clk": 0, "conv": 0, "sales": 0, "imp": 0})
        for k in ("cost", "clk", "conv", "sales", "imp"):
            m[k] += r[k]
    out = [_row(m["key"], m["cost"] / (1.1 if s.vat else 1), m["clk"], m["conv"], m["sales"], s, m["imp"])
           for m in merged.values()]
    return sorted(out, key=lambda r: r["key"])


HOUR_BLOCK = 4            # 한 시간씩은 광고비가 작아 판단이 안 됨 → 4시간씩 묶어서 봄 (0~3시, 4~7시 …)


def hour_blocks(rows: list[dict], s: Settings) -> list[dict]:
    """시간대 줄(breakdown_rows 결과)을 4시간 묶음으로. 하루 24시간을 한 시간씩 보면 한 칸이 광고비의 4% 남짓이라
    '8% 이상 쓰는 구간만 말함' 기준을 거의 못 넘어 시간대 제안이 사실상 안 나왔습니다."""
    acc: dict[int, list[float]] = {}
    for r in rows:
        b = int(to_num(r["key"])) // HOUR_BLOCK
        a = acc.setdefault(b, [0.0, 0.0, 0.0, 0.0])
        for i, k in enumerate(("cost", "clk", "conv", "sales")):
            a[i] += r[k]
    return [_row(f"{b * HOUR_BLOCK}~{b * HOUR_BLOCK + HOUR_BLOCK - 1}", a[0] / (1.1 if s.vat else 1), a[1], a[2], a[3], s)
            for b, a in sorted(acc.items())]


SEG_ERROR = 0.05          # 구간이 모두 똑같은 계정에서 '다르다'고 잘못 말할 확률 (한 종류 전체로)
SEG_BASKET = 1.36         # 구매 한 건의 금액이 제각각이라 더 흔들리는 몫 (1 + 0.6²)


def segment_sure(r: dict, cost: float, conv: float, sales: float, n: int) -> bool:
    """이 구간의 매출이 '광고비 몫만큼'에서 우연이라 보기 어려울 만큼 벗어났나. 구간이 여럿이면(요일 7개) 그만큼 엄하게."""
    if cost <= 0 or conv <= 0 or sales <= 0 or n < 2:
        return False
    share = r["cost"] / cost
    sd = sales / conv * math.sqrt(conv * share * (1 - share) * SEG_BASKET)
    line = NormalDist().inv_cdf(1 - SEG_ERROR / (2 * n))
    return sd > 0 and abs(r["sales"] - share * sales) / sd >= line


def segment_insights(rows: list[dict], kind: str, s: Settings) -> list[dict]:
    """계정 평균보다 확실히 나쁜/좋은 구간을 입찰 가중치 제안으로.
    (손익분기와 비교하면 계정 전체가 손해일 때 '모든 요일이 손해'처럼 쓸모없는 말이 나오므로, 계정 평균과 비교.
     올리는 쪽은 그 구간이 손익분기도 넘을 때만.) 구매 건수를 감안해 우연이라 보기 어려울 때만 말함: 예전엔 비율만 봐서, 요일이 모두 똑같아도
    한 달 구매 30건인 계정의 99%에서 '○요일은 효율이 낮음'이 나왔음 (12-30 모의 시험). 가중치는 '구간 ROAS ÷ 평균 ROAS' 를 50~150% 로 자른 값."""
    total = sum(r["cost"] for r in rows)
    if total <= 0 or len(rows) < 2:
        return []
    avg = sum(r["roas"] * r["cost"] for r in rows) / total
    if avg <= 0:
        return []
    be = 1 / (s.margin / 100)
    label = {"weekday": "요일", "hour": "시간대", "hourblock": "시간대", "device": "기기", "placement": "노출 지면", "media": "매체", "region": "지역", "age": "연령", "gender": "성별"}[kind]
    fmt = (lambda k: f"{k}요일") if kind == "weekday" else (lambda k: f"{k}시") if kind in ("hour", "hourblock") else (lambda k: k)
    weight = lambda r: round(max(0.5, min(1.5, r["roas"] / avg)) * 100)
    rows = [{"conv": 0, "sales": 0, **r} for r in rows]
    conv, sales = sum(r["conv"] for r in rows), sum(r["sales"] for r in rows)
    sure = [r for r in rows if segment_sure(r, total, conv, sales, len(rows))]
    bad = [r for r in sure if r["cost"] / total >= MIN_SHARE and r["roas"] < avg * 0.7]
    good = [r for r in sure if r["cost"] / total >= MIN_SHARE and r["roas"] >= avg * 1.3 and r["roas"] >= be]
    out = []
    kind = "hour" if kind == "hourblock" else kind      # 화면·메일은 '시간대' 한 종류로 다룸
    if bad:
        names = ", ".join(fmt(r["key"]) for r in bad[:6])
        out.append({"type": kind, "title": f"{label}: {topic(names)} 평균보다 효율이 낮음",
                    "detail": f"이 구간 실제 ROAS {', '.join(pct(r['roas']) for r in bad[:6])} (계정 평균 {pct(avg)}). "
                              f"네이버 광고 {label} 입찰 가중치를 "
                              + ", ".join(f"{fmt(r['key'])} {weight(r)}%" for r in bad[:6]) + " 정도로 낮추는 것을 추천합니다.",
                    "weights": {str(r["key"]): weight(r) for r in bad[:6]}})
    if good:
        names = ", ".join(fmt(r["key"]) for r in good[:6])
        out.append({"type": kind, "title": f"{label}: {topic(names)} 평균보다 잘 됨",
                    "detail": f"실제 ROAS {', '.join(pct(r['roas']) for r in good[:6])} (계정 평균 {pct(avg)}, 손익분기 {pct(be)} 이상). "
                              f"{label} 입찰 가중치를 " + ", ".join(f"{fmt(r['key'])} {weight(r)}%" for r in good[:6])
                              + " 정도로 올려볼 만합니다.",
                    "weights": {str(r["key"]): weight(r) for r in good[:6]}})
    return out


def topic(word: str) -> str:
    """받침에 맞춰 '화요일은' · '16~19시는'. 한글로 끝나지 않으면 '는' (PC는)."""
    c = ord(word[-1]) - 0xAC00 if word else -1
    return word + ("은" if 0 <= c < 11172 and c % 28 else "는")


def _term_row(cols: list[str]) -> tuple[int, int, int] | None:
    """(광고그룹 칸, 검색어 칸, 숫자가 시작될 수 있는 첫 칸). 기기 칸(P · M)이 있으면 그 뒤부터가 숫자."""
    gi = next((i for i, c in enumerate(cols) if c.startswith("grp-")), -1)
    if gi < 0:
        return None
    dev = next((i for i in range(gi + 2, len(cols)) if cols[i].strip().upper() in ("P", "M")), -1)
    term_i = next((i for i in range(gi + 1, len(cols))
                   if cols[i].strip() and not cols[i].replace(".", "").replace("-", "").isdigit()
                   and not cols[i].startswith(("nad-", "nkw-"))), -1)
    if dev >= 0 and (term_i < 0 or term_i >= dev):
        term_i = gi + 1                       # '1004' 처럼 숫자뿐인 검색어
    return (gi, term_i, max(term_i, dev) + 1) if term_i >= 0 else None


def parse_search_terms(rows: list[list[str]]) -> list[dict]:
    """EXPKEYWORD(검색어 보고서) TSV 줄 → [{adgroup, term, imp, clk, cost}].
    네이버 순서: 날짜 · 고객 · 캠페인 · 광고그룹 · 검색어 · 매체 · 기기 · 검색어 종류(0/1) · 노출 · 클릭 · 비용 …
    칸 위치는 줄마다 따로 찾지 않고 보고서 전체에서 가장 잘 맞는 한 곳으로 정함. 줄마다 찾으면 확장 검색(종류 1) · 노출 50번이 넘는 줄에서
    '매체 번호 · 1 · 노출'을 '노출 · 클릭 · 비용'으로 잘못 읽어 클릭률이 0.0%로, 노출 수가 광고비로 나왔음 (12-24)."""
    parsed = [(cols, at) for cols in rows if (at := _term_row(cols))]

    def triple(cols, c):
        cells = [x.strip() for x in cols[c:c + 3]]
        if len(cells) < 3 or not all(x.replace(".", "", 1).isdigit() for x in cells):
            return None
        imp, clk, cost = (to_num(x) for x in cells)
        # 네이버 최소 클릭 단가 50원 이상, 클릭이 없으면 비용도 없음
        fits = imp >= clk and cost >= clk * 50 and (clk > 0 or cost == 0)
        return (imp, clk, cost) if fits else None

    score: dict[int, int] = {}
    for cols, (_, _, start) in parsed:
        for c in range(start, len(cols) - 2):
            t = triple(cols, c)
            if t and t[0] > 0:
                score[c] = score.get(c, 0) + 1
    if not score:
        return []
    col = min(score, key=lambda c: (-score[c], c))
    out = []
    for cols, (gi, term_i, _) in parsed:
        t = triple(cols, col)
        if t and t[0] > 0:
            out.append({"adgroup": cols[gi], "term": cols[term_i].strip(), "imp": t[0], "clk": t[1], "cost": t[2]})
    return out


# 단어가 다른 말 속에 들어 있을 뿐인 경우, '따뜻한'의 '뜻', '중고등'의 '중고', '재택근무 의자'의 '재택',
# '케이크 만들기 키트'의 '만들기' 는 사려는 사람의 말이라 막으면 안 됨
JUNK_FALSE = {
    "뜻": ("따뜻", "뜻깊", "뜻밖"),
    "중고": ("중고등", "중고생"),
    "재택": ("재택근무",),
    "만들기": ("키트", "재료", "세트", "클래스", "체험"),
    "나눔": ("나눔고딕",),
    "당근": ("케이크", "라페", "주스", "맛집", "카페", "베이커리"),   # 음식 · 가게 맥락의 당근은 중고 거래(당근마켓)가 아님
}


def junk_hit(word: str, low: str) -> bool:
    w = word.lower()
    if w not in low:
        return False
    if any(x in low for x in JUNK_FALSE.get(w, ())):
        return False
    if w == "뜻":                      # 한 글자, 끝에 오거나 '뜻이 · 뜻은 · 뜻풀이'일 때만
        return low.rstrip().endswith("뜻") or any(x in low for x in ("뜻이", "뜻은", "뜻풀이", " 뜻"))
    return True


# '무료'가 들어가도 사려는 사람의 말, 제외 키워드 판단 전에 지움
BUYER_PHRASES = ("무료주차", "무료 주차", "무료배송", "무료 배송", "무료체험", "무료 체험", "무료견적", "무료 견적", "무료상담", "무료 상담", "무료설치", "무료 설치",
                 "무료반품", "무료 반품", "무료교환", "무료 교환")


BUYER_ROOTS = ("배송", "주차", "체험", "견적", "상담", "설치", "반품", "교환", "시공", "방문")


def negative_candidates(terms: list[dict], items: list[dict], group_names: dict[str, tuple[str, str]],
                        s: Settings, by_result: bool = True) -> list[dict]:
    """제외 키워드 후보: ① 사려는 사람이 아닐 가능성이 큰 단어가 든 검색어
    ② 성과가 나쁜(중단 검토·감액) 광고그룹에서 돈을 쓴 검색어 중 등록 키워드와 다른 것.
    by_result=False (클릭 효율로만 판단하는 계정)면 ②를 하지 않음: 이때의 '감액'은 안 팔린다는 뜻이 아니라 클릭이 비싸다는 뜻이라,
    잘 눌린 검색어를 막게 됨 (12-23: 연남동 카페에 '연남카페' · '연남동케이크'를 막으라고 했음). 뜻이 다른 말은 AI 가 따로 찾음."""
    acc: dict[tuple[str, str], dict] = {}
    for t in terms:
        k = (t["adgroup"], t["term"])
        a = acc.setdefault(k, {"imp": 0, "clk": 0, "cost": 0})
        for f in ("imp", "clk", "cost"):
            a[f] += t[f]
    keywords = {i["name"].replace(" ", "") for i in items if i["level"] == "keyword"}
    kw_text = " ".join(i["name"].lower() for i in items if i["level"] == "keyword")
    # 업체가 일부러 사는 말은 '살 사람 아님'이 아님, 중고 매장의 '중고', DIY 키트 판매처의 '만들기' 등
    junk_words = [w for w in JUNK_WORDS if w.lower() not in kw_text]
    # 광고그룹은 이름이 아니라 ID 로 (다른 캠페인의 같은 이름 '기본 그룹'이 섞이지 않게).
    # '나쁜 그룹' = 그 그룹 광고비의 절반 넘게가 감액·중단 검토 키워드에서 나감 (키워드 하나만 감액이어도 나쁜 그룹으로 보던 것을 고침)
    g_cost: dict[str, list[float]] = {}
    for i in items:
        if i["level"] != "keyword":
            continue
        g = g_cost.setdefault(i.get("adgroupId") or i["adgroup"], [0.0, 0.0])
        g[0] += i.get("cost", 0)
        if i["verdict"] in ("중단 검토", "감액"):
            g[1] += i.get("cost", 0)
    bad_groups = {gid for gid, (tot, bad) in g_cost.items() if tot > 0 and bad / tot > 0.5}
    good_groups = {gid for gid, (tot, bad) in g_cost.items() if tot > 0 and bad / tot < 0.5}
    good_kw = [i["name"].replace(" ", "").lower() for i in items
               if i["level"] == "keyword" and i["verdict"] in ("증액", "유지")]
    out = []
    for (gid, term), a in acc.items():
        if a["clk"] <= 0:
            continue
        camp, gname = group_names.get(gid, ("", ""))
        low = term.lower()
        for ok_phrase in BUYER_PHRASES:          # '무료배송' 의 '무료'는 사려는 사람
            low = low.replace(ok_phrase, " ")
        # 순서가 바뀐 꼴('배송비 무료' · '상담무료' · '견적 무료')도 사려는 사람, 같은 검색어에 이 말이 있으면 '무료'를 지움
        if "무료" in low and any(r in low for r in BUYER_ROOTS):
            low = low.replace("무료", " ")
        junk = next((w for w in junk_words if junk_hit(w, low)), None)
        reason, kind = None, ""
        squashed = term.replace(" ", "").lower()
        if junk:
            # 잘 되는 그룹(광고비 절반 넘게가 증액·유지)에서는 자동으로 막지 않고 사람이 봄
            # 자동 등록(junk)은 '손해 쪽' 그룹에서만, 잘 되는 그룹 · 반반 · 표에 없는 그룹은 사람이 봄
            reason, kind = f"'{junk}'(이)가 들어간 검색어, 살 사람이 아닐 가능성이 큼", ("junk" if gid in bad_groups else "review")
        elif by_result and gid in bad_groups and squashed not in keywords and a["clk"] >= 3 \
                and not any(k and k in squashed for k in good_kw):   # 잘 되는 키워드가 들어간 검색어는 막지 않음
            reason, kind = "성과가 나쁜 광고그룹에서 등록하지 않은 검색어로 클릭이 남 (검색어별 구매 수는 네이버가 주지 않아 사람이 확인)", "review"
        if reason:
            cost = a["cost"] * (1.1 if s.vat else 1)
            out.append({"term": term, "campaign": camp, "adgroup": gname, "adgroupId": gid, "cost": round(cost),
                        "clk": round(a["clk"]), "reason": reason, "kind": kind})
    out.sort(key=lambda x: x["cost"], reverse=True)
    return out[:30]


MAX_GROUP_ADS = 4      # 홈페이지 자동 운영과 같은 값: 문구가 이만큼 있는 그룹에는 더 넣지 않음


def copy_targets(cands: list[dict], full, n_ads: dict[str, int], rest=frozenset(), limit: int = 6) -> list[dict]:
    """새 문구를 쓸 광고 고르기: 지금 넣을 수 있는 그룹 먼저, 그다음 자리가 다 찬 그룹, 겨루는 중 · 문구가 이미 많은 그룹 · 같은 그룹의 둘째는 맨 뒤.
    예전엔 노출 큰 순으로 5개를 자른 뒤 막힌 곳을 걸러, 큰 그룹들이 막혀 있으면 뒤의 그룹은 영영 새 문구를 못 받았음 (12-28)."""
    seen: set[str] = set()
    ranked = []
    for c in cands:
        g = c.get("adgroupId") or c.get("adgroup") or ""
        ranked.append((2 if g in seen or g in rest or n_ads.get(c.get("adgroupId", ""), 0) >= MAX_GROUP_ADS else 1 if full(c) else 0, c))
        seen.add(g)
    return [c for _, c in sorted(ranked, key=lambda x: x[0])][:limit]


def ext_targets(missing: dict, readable: set, ids: dict[str, set], rest=frozenset(), limit: int = 3) -> list[str]:
    """홍보문구를 쓸 그룹(광고비 큰 순). 이름이 같은 그룹이 여럿이라 어디에 달지 모르는 곳 · 최근 등록이 안 된 곳은 맨 뒤로."""
    stuck = lambda g: len(ids.get(g) or ()) != 1 or bool(ids[g] & set(rest))
    return sorted((g for g in missing if g in readable), key=stuck)[:limit]


LOW_CTR_Z = 2.5           # 문구가 '확실히' 덜 눌린다고 말할 때 (optimize.CTR_Z 와 같음)


def low_ctr_ads(ads: list[dict], min_imp: int = 1000, limit: int | None = 5) -> list[dict]:
    """같은 광고그룹(없으면 계정) 평균보다 클릭률이 30% 이상 낮은 문구 광고 = 새 문구를 시험해 볼 곳.
    sure = 우연이라 보기 어려울 만큼 낮음. 클릭률 0.5%에 노출 1,000번이면 똑같은 문구 셋인데도 59%에서 하나가 걸려
    (12-30 모의 시험) '클릭률이 낮다'는 말은 sure 일 때만 함."""
    by_group: dict[str, list[dict]] = {}
    for a in ads:
        by_group.setdefault(a.get("adgroupId") or a["adgroup"], []).append(a)
    tot_imp = sum(a["imp"] for a in ads)
    acct_ctr = sum(a["clk"] for a in ads) / tot_imp if tot_imp else 0
    out = []
    for group in by_group.values():
        g_imp = sum(a["imp"] for a in group)
        g_ctr = sum(a["clk"] for a in group) / g_imp if g_imp else 0
        base = g_ctr if len(group) > 1 else acct_ctr
        for a in group:
            ctr = a["clk"] / a["imp"] if a["imp"] else 0
            if a["imp"] >= min_imp and base and ctr < base * 0.7:
                ex = a["imp"] * base
                out.append({**a, "ctr": round(ctr, 4), "groupCtr": round(base, 4), "sure": (a["clk"] - ex) / math.sqrt(ex) <= -LOW_CTR_Z})
    out.sort(key=lambda a: a["imp"], reverse=True)
    return out[:limit]


def ad_profile(ads: list[dict], weak: int, curve_ok: bool) -> str:
    """새 문구를 써 볼 대상이 왜 있고 없는지 (개수 · 비율만). 12-21 한 고객: 월요일인데 '대상 광고 0개'라 새 문구가 하나도 안 나감."""
    groups: dict[str, list[float]] = {}
    for a in ads:
        groups.setdefault(a.get("adgroupId") or a.get("adgroup") or "", []).append(a.get("imp") or 0)
    tot = sum(sum(v) for v in groups.values())
    if not tot:
        return f"광고 {len(ads)}개 · 노출 없음"
    one = [sum(v) for v in groups.values() if len(v) == 1]
    top = max(sum(v) for v in groups.values())
    clk = sum(a.get("clk") or 0 for a in ads)
    return (f"광고 {len(ads)}개 · 등록일 읽음 {sum(1 for a in ads if a.get('regTm'))}개 · 광고그룹 {len(groups)}곳 · 문구 하나뿐인 그룹 {len(one)}곳(노출의 {sum(one) / tot * 100:.0f}%) · "
            f"노출 1,000 넘는 광고 {sum(1 for a in ads if (a.get('imp') or 0) >= 1000)}개 · 가장 큰 그룹이 노출의 {top / tot * 100:.0f}% · "
            f"전체 클릭률 {clk / tot * 100:.2f}% · 순위별 기준 {'있음' if curve_ok else '없음'} · 약한 그룹 {weak}곳")


def winning_ads(ads: list[dict], min_imp: int = 1000, limit: int = 5) -> list[dict]:
    """이 계정에서 가장 잘 눌린 문구 (노출이 충분한 것 중 클릭률 높은 순), AI 가 새 문구를 쓸 때 참고."""
    rows = [{**a, "ctr": a["clk"] / a["imp"]} for a in ads if a.get("imp", 0) >= min_imp and a.get("headline")]
    rows.sort(key=lambda a: -a["ctr"])
    return rows[:limit]



# ---------- 시간대 · 기기: 상세 보고서(StatReport AD_DETAIL)에서 ----------
# /stats 의 breakdown(hh24 · pcMblTp)이 모든 계정에서 빈 응답이라(2026-12 실행 기록 13번 모두 '첫줄=없음')
# 시간대 · 기기 칸이 늘 비었음 → 하루치 상세 보고서의 줄마다 있는 '시간 · PC/모바일' 칸을 모아 같은 모양으로 만듦.
# 열 순서(네이버 문서): 날짜, 광고주, 캠페인, 광고그룹, 키워드, 소재, 비즈채널, 시간, 지역, 매체, PC/모바일, 노출, 클릭, 비용, …
# 앞쪽 칸이 늘거나 줄어도 읽히게: 'P'·'M' 칸을 PC/모바일로, 그 세 칸 앞을 시간으로, 그 뒤 세 칸을 노출·클릭·비용으로.
def _detail_cols(cols: list[str]) -> tuple[int, int] | None:
    if len(cols) > 13 and cols[10].strip() in ("P", "M") and cols[7].strip().isdigit() and 0 <= int(cols[7]) <= 23:
        return 7, 10
    dev = next((i for i, c in enumerate(cols) if i >= 6 and c.strip() in ("P", "M")), -1)
    if dev < 0:
        return None
    hr = dev - 3                      # 시간 · 지역 · 매체 · PC/모바일 순서는 그대로 (지역 코드도 작은 숫자라 '아무 0~23 칸'으로 찾으면 틀림)
    return (hr, dev) if hr >= 6 and cols[hr].strip().isdigit() and 0 <= int(cols[hr]) <= 23 else None


def detail_breakdown(ad_days: dict[str, list[list[str]]], conv_days: dict[str, list[list[str]]] | None = None
                     ) -> tuple[dict[str, dict], dict[str, dict], int, int]:
    """→ (시간대 {시: 합계}, 기기 {P|M: 합계}, 읽은 줄, 못 읽은 줄). 합계 칸은 stats_breakdown 과 같음
    (impCnt · clkCnt · salesAmt(=광고비) · ccnt · convAmt)."""
    hour: dict[str, dict] = {}
    dev: dict[str, dict] = {}
    ok = bad = 0

    def acc(d, k):
        return d.setdefault(k, {"impCnt": 0.0, "clkCnt": 0.0, "salesAmt": 0.0, "ccnt": 0.0, "convAmt": 0.0})

    for rows in (ad_days or {}).values():
        for cols in rows:
            pos = _detail_cols(cols)
            if not pos or len(cols) < pos[1] + 4:
                bad += 1
                continue
            h, d = pos
            imp, clk, cost = (to_num(cols[d + i]) for i in (1, 2, 3))
            ok += 1
            for a in (acc(hour, str(int(cols[h]))), acc(dev, cols[d].strip())):
                a["impCnt"] += imp; a["clkCnt"] += clk; a["salesAmt"] += cost
    for rows in (conv_days or {}).values():
        for cols in rows:
            pos = _detail_cols(cols)
            if not pos or len(cols) < 4:
                continue
            h, d = pos
            cnt, sales = to_num(cols[-2]), to_num(cols[-1])
            for a in (acc(hour, str(int(cols[h]))), acc(dev, cols[d].strip())):
                a["ccnt"] += cnt; a["convAmt"] += sales
    return hour, dev, ok, bad


def detail_index(ad_days: dict[str, list[list[str]]]) -> dict:
    """상세 보고서 → 키워드별 기기 클릭 {kw: {P|M: {clkCnt}}} · 날짜별 캠페인 시간대 {날짜: {캠페인: {시: {salesAmt, clkCnt, impCnt}}}}.
    /stats 의 id 별 나눔(키워드 기기 · 예산 소진 시간대)도 비어 있어서 같은 보고서로 채움."""
    kw: dict[str, dict] = {}
    camp: dict[str, dict] = {}
    for day, rows in (ad_days or {}).items():
        for cols in rows:
            pos = _detail_cols(cols)
            if not pos or len(cols) < pos[1] + 4:
                continue
            h, d = pos
            imp, clk, cost = (to_num(cols[d + i]) for i in (1, 2, 3))
            c_id, k_id, dv = cols[2].strip(), cols[4].strip(), cols[d].strip()
            if k_id and k_id != "-":
                a = kw.setdefault(k_id, {}).setdefault(dv, {"clkCnt": 0.0})
                a["clkCnt"] += clk
            if c_id:
                a = camp.setdefault(day, {}).setdefault(c_id, {}).setdefault(str(int(cols[h])), {"salesAmt": 0.0, "clkCnt": 0.0, "impCnt": 0.0})
                a["salesAmt"] += cost; a["clkCnt"] += clk; a["impCnt"] += imp
    return {"kwdev": kw, "camphour": camp, "days": sorted(ad_days or {})}


OFF_DAYS = 3              # 최근 이만큼 나간 날 내내 0번이면 지금은 안 나가는 시간으로 봄
OFF_MIN_IMP = 10          # 평소대로면 그동안 이만큼은 노출됐어야 (원래 드문 새벽의 0번은 우연)


def off_hours(index: dict, cid: str | None = None) -> list[int]:
    """전에는 나갔는데 최근 사흘(나간 날) 내내 노출이 0번인 시간. cid 가 없으면 계정 전체.
    12-30: 시간대 제안은 2주 치를 합쳐 봐서, 며칠 전에 꺼 둔 저녁에도 '입찰을 올리세요 · 내리세요'가 2주 동안 계속 나올 뻔함."""
    days = []
    for _, camps in sorted((index.get("camphour") or {}).items()):
        hs: dict[int, float] = {}
        for k, v in camps.items():
            if cid is None or k == cid:
                for h, x in v.items():
                    hs[int(h)] = hs.get(int(h), 0) + to_num(x.get("impCnt"))
        if sum(hs.values()) > 0:
            days.append(hs)
    old, new = days[:-OFF_DAYS], days[-OFF_DAYS:]
    if len(old) < OFF_DAYS:
        return []
    return [h for h in range(24) if not any(d.get(h) for d in new)
            and sum(d.get(h, 0) for d in old) / len(old) * OFF_DAYS >= OFF_MIN_IMP]


def last_start(index: dict, until: str) -> int | None:
    """어제(until) 광고가 처음 나간 시간. 어제 보고서가 없거나 안 나갔으면 None(모름)."""
    camps = (index.get("camphour") or {}).get(until) or {}
    hs = [int(h) for v in camps.values() for h, x in v.items() if to_num(x.get("impCnt")) > 0]
    return min(hs) if hs else None


def live_hours(rows: list[dict], off: list[int] | None) -> list[dict]:
    """시간대 제안에 쓸 줄: 지금은 안 나가는 시간을 뺌 (표에는 그대로 보여 줌)."""
    return [r for r in rows if int(to_num(r["key"])) not in off] if off else rows


def run_times(index: dict, names: dict[str, str], budgets: dict[str, float]) -> dict | None:
    """캠페인마다 실제로 언제 나갔나: 요일별 · 시간별 노출, 하루 예산, 가장 최근 날의 시간별 노출.
    12-30 한 고객이 '주말에 나가나요? 5시 뒤에는요? 하루 예산은요?'를 물었는데 리포트 한곳에서 답할 수 없었음.
    설정이 아니라 결과를 셈. 보고서를 못 받은 날은 0번이 아니라 '모름'(요일 칸 None). 돈은 하루 예산과 같은 기준(부가세 별도)."""
    days, by_day = index.get("days") or [], index.get("camphour") or {}
    rows = []
    for cid, name in names.items():
        week: list[int | None] = [None] * 7
        hours: dict[int, list[float]] = {}
        ran, cost, last = 0, 0.0, None
        for day in days:
            w = dt.date.fromisoformat(day).weekday()
            hs = (by_day.get(day) or {}).get(cid) or {}
            imp = sum(v["impCnt"] for v in hs.values())
            week[w] = (week[w] or 0) + round(imp)
            if imp <= 0:
                continue
            ran += 1
            cost += sum(v["salesAmt"] for v in hs.values())
            last = {"date": day, "hours": {int(h): round(v["impCnt"]) for h, v in hs.items() if v["impCnt"] > 0}}
            for h, v in hs.items():
                a = hours.setdefault(int(h), [0.0, 0.0, 0.0])
                for i, k in enumerate(("impCnt", "clkCnt", "salesAmt")):
                    a[i] += v[k]
        if ran:
            rows.append({"id": cid, "name": name, "budget": round(budgets.get(cid) or 0), "ranDays": ran, "dayCost": round(cost / ran),
                         "weekday": week, "hours": {h: [round(x) for x in hours[h]] for h in sorted(hours)}, "last": last,
                         **({"off": off} if (off := off_hours(index, cid)) else {})})
    rows.sort(key=lambda r: -r["dayCost"] * r["ranDays"])
    return {"since": days[0], "until": days[-1], "days": len(days), "rows": rows[:12]} if rows else None


SPIKE_X = 2.5             # 평소(나간 날의 가운데 값)의 이만큼 넘게 쓴 날
SPIKE_MIN_WON = 30000     # 그리고 평소보다 이만큼은 더 쓴 날 (작은 계정의 몇천 원 차이는 뺌)
SPIKE_MIN_DAYS = 7        # 견줄 '나간 날'이 이만큼은 있어야
SPIKE_CLK = 15            # 클릭이 이보다 적은 날은 눌린 비율로 의심하지 않음 (우연으로도 흔들림)


def spike_days(by_day: dict[str, dict[str, list[float]]], limit: int = 3) -> list[dict]:
    """유난히 돈이 많이 나간 날과 그 까닭: 많이 보여서인지, 보인 것에 비해 많이 눌려서인지, 클릭 1번이 비싸서인지.
    by_day = {날짜: {캠페인: [노출, 클릭, 광고비]}}. 12-31 한 고객: '저 날만 왜 많이 나갔나, 누가 일부러 눌렀나'를 물음.
    누가 눌렀는지는 네이버가 알려 주지 않음 → '의심할 신호가 있나'까지만 말함. 눌린 비율은 캠페인마다 원래 달라 캠페인별로 견줌."""
    from statistics import median
    tot = {d: [sum(v[i] for v in c.values()) for i in range(3)] for d, c in by_day.items()}
    ran = sorted(d for d, t in tot.items() if t[2] > 0)
    if len(ran) < SPIKE_MIN_DAYS + 1:
        return []
    mid = median(tot[d][2] for d in ran)
    hot = [d for d in ran if tot[d][2] >= mid * SPIKE_X and tot[d][2] - mid >= SPIKE_MIN_WON]
    usual = [d for d in ran if d not in hot]
    if not hot or len(usual) < SPIKE_MIN_DAYS:
        return []
    n = len(usual)
    u = [sum(tot[d][i] for d in usual) / n for i in range(3)]
    base: dict[str, list[float]] = {}
    for d in usual:
        for c, v in by_day[d].items():
            b = base.setdefault(c, [0.0, 0.0])
            b[0] += v[0]; b[1] += v[1]
    # 날마다 원래 흔들리는 폭: 평소 날들의 실제 클릭이 예상에서 벗어난 정도 (1 = 우연만큼)
    exp = lambda d: sum(v[0] * base[c][1] / base[c][0] for c, v in by_day[d].items() if base.get(c) and base[c][0] > 0)
    seen = lambda d: sum(v[1] for c, v in by_day[d].items() if base.get(c) and base[c][0] > 0)
    dev = [(seen(d) - e) ** 2 / e for d in usual if (e := exp(d)) >= 1]
    phi = max(1.0, sum(dev) / len(dev)) if dev else 1.0
    out = []
    for d in sorted(hot, key=lambda x: -tot[x][2])[:limit]:
        imp, clk, cost = tot[d]
        e, got = exp(d), seen(d)
        odd = got >= SPIKE_CLK and got >= max(e, 0.5) * 2 and (got - e) / (max(e, 1) * phi) ** 0.5 >= 3
        new = [c for c, v in by_day[d].items() if v[2] >= cost * 0.3 and not (base.get(c) or [0])[0]]
        out.append({"date": d, "imp": round(imp), "clk": round(clk), "cost": cost, "usual": {"imp": round(u[0]), "clk": round(u[1], 1), "cost": u[2]},
                    "expClk": round(e, 1), "newCamps": new, "odd": odd,
                    "why": "new" if new else "odd" if odd else "seen" if u[0] and imp >= u[0] * 1.5 else "price" if clk and u[1] and cost / clk >= u[2] / u[1] * 1.5 else "clicks"})
    return out


def day_detail(rows: list[list[str]]) -> dict:
    """그날 상세 보고서 → 시간 · 기기 · 키워드(없으면 광고그룹)별 [노출, 클릭, 광고비(부가세 별도)]."""
    out: dict[str, dict] = {"hours": {}, "device": {}, "keys": {}, "hourKeys": {}}
    for cols in rows:
        pos = _detail_cols(cols)
        if not pos or len(cols) < pos[1] + 4:
            continue
        h, d = pos
        kw = cols[4].strip()
        key, hr = kw if kw and kw != "-" else cols[3].strip(), str(int(cols[h]))
        for part, k in (("hours", hr), ("device", cols[d].strip()), ("keys", key), ("hourKeys", (hr, key))):
            a = out[part].setdefault(k, [0.0, 0.0, 0.0])
            for i in range(3):
                a[i] += to_num(cols[d + 1 + i])
    return out


GUARD_ROOM = 1.5          # 평소 가장 많이 쓴 날보다 이만큼 여유를 둠 (평소 손님은 막지 않게)


def budget_guard(usual: dict[str, dict[str, list[float]]], budgets: dict[str, float]) -> list[dict]:
    """하루 예산이 평소 가장 많이 쓴 날보다 훨씬 커서, 한 번 튀면 그대로 새는 캠페인과 권하는 예산 (모두 부가세 별도).
    usual = 튀지 않은 날들의 {날짜: {캠페인: [노출, 클릭, 광고비]}}. 나간 날이 적으면 '평소'를 몰라 말하지 않음."""
    import math
    out = []
    for cid, b in budgets.items():
        costs = [c[cid][2] for c in usual.values() if cid in c and c[cid][2] > 0]
        if len(costs) < SPIKE_MIN_DAYS or b <= 0:
            continue
        top = max(costs)
        to = math.ceil(max(top * GUARD_ROOM, 10000) / 10000) * 10000
        if b >= to * 2:
            out.append({"id": cid, "budget": round(b), "top": round(top), "to": to})
    return sorted(out, key=lambda x: x["to"] - x["budget"])[:5]


BURST_CLK = 5             # 한 시간에 이만큼은 눌려야 '몰렸다'고 봄
BURST_P = 0.0001          # 우연으로 이렇게 몰릴 확률이 이보다 작아야 (한 사람이 1~3번 누르는 가짜 자료 4천 번: 헛울림 1%대, 실제 두 사례는 모두 잡힘)


def click_burst(hours: dict[str, list[float]], usual: dict[str, float]) -> dict | None:
    """클릭이 한 시간에 몰렸나. hours = 그날 {시: [노출, 클릭, 광고비]}, usual = 평소 {시: 클릭}.
    12-31: 하루 클릭이 9번뿐이라 눌린 비율로는 의심하지 않은 날도 6번이 한 시간에 몰려 있었음 → 리포트가 '신호가 보이지 않는다'고 잘못 말함."""
    from math import comb
    n = round(sum(v[1] for v in hours.values()))
    if n < BURST_CLK:
        return None
    h, v = max(hours.items(), key=lambda kv: (kv[1][1], kv[1][2]))
    k = round(v[1])
    if k < BURST_CLK:
        return None
    p = max(1 / 24, (usual.get(h, 0) + 1) / (sum(usual.values()) + 24))      # 원래 손님이 많은 시간이면 몰려도 이상하지 않음
    by_chance = sum(comb(n, i) * p ** i * (1 - p) ** (n - i) for i in range(k, n + 1)) * 24
    return {"hour": int(h), "clk": k, "cost": v[2]} if by_chance < BURST_P else None


CTR_DROP_DAYS = 3         # 최근 며칠을 그 앞과 비교하나
CTR_DROP_Z = 2.7          # 날마다 원래 흔들리는 폭까지 감안해 이만큼 벗어나야
                          # (흔들림이 며칠 이어지는 가짜 자료 3천 번: 그룹 하나가 하루에 헛울릴 확률 1% 안팎. 3.0 은 실제 사례를 놓침)
CTR_DROP_RATIO = 0.6      # 그리고 평소의 60% 아래로 떨어져야
CTR_DROP_MIN = 10         # 평소대로면 최근 사흘에 이만큼은 눌렸어야 (작은 그룹의 0번은 사고가 아님)


def ctr_drops(ad_days: dict[str, list[list[str]]], names: dict[str, str] | None = None) -> list[dict]:
    """갑자기 클릭률이 떨어진 광고그룹과 그 까닭 (상세 보고서만 씀, 네이버를 더 부르지 않음).
    12-26 한 고객: 노출이 가장 많은 그룹의 클릭률이 사흘 새 3분의 1이 됐는데 아무 알림이 없어 사람이 손으로 찾음."""
    days = [d for d in sorted(ad_days or {}) if not day_off(d)]      # 공휴일은 찾는 사람부터 달라 견주지 않음 (성탄절 하루 때문에 '떨어짐'으로 나온 적 있음)
    if len(days) < CTR_DROP_DAYS + 7:
        return []
    recent = set(days[-CTR_DROP_DAYS:])
    n1, n0 = len(recent), len(days) - len(recent)
    g_day: dict[str, dict[str, list[float]]] = {}
    seg: dict[str, dict[tuple[str, str], list[float]]] = {}       # {그룹: {(기기|매체, 값): [전노출, 전클릭, 뒤노출, 뒤클릭]}}
    rank: dict[str, list[float]] = {}                              # {그룹: [전 순위합, 전 노출, 뒤 순위합, 뒤 노출]}
    for day in days:
        for cols in ad_days[day]:
            pos = _detail_cols(cols)
            if not pos or len(cols) < pos[1] + 4:
                continue
            d, gid = pos[1], cols[3].strip()
            imp, clk = to_num(cols[d + 1]), to_num(cols[d + 2])
            a = g_day.setdefault(gid, {}).setdefault(day, [0.0, 0.0])
            a[0] += imp; a[1] += clk
            k = 2 if day in recent else 0
            for key in (("dev", cols[d].strip()), ("media", cols[d - 1].strip())):
                s = seg.setdefault(gid, {}).setdefault(key, [0.0] * 4)
                s[k] += imp; s[k + 1] += clk
            rs = to_num(cols[d + 4]) if len(cols) > d + 4 else 0
            if rs > 0 and imp:
                r = rank.setdefault(gid, [0.0] * 4)
                r[k] += rs; r[k + 1] += imp

    def split(gid):
        v = g_day[gid]
        f = lambda ds, i: sum(v[x][i] for x in ds if x in v)
        old = [x for x in days if x not in recent]
        return f(old, 0), f(old, 1), f(recent, 0), f(recent, 1)

    tot = {g: split(g) for g in g_day}
    out = []
    for gid, (i0, k0, i1, k1) in tot.items():
        if not i0 or not i1 or k0 < 30:
            continue
        p = k0 / i0
        if p * i1 < CTR_DROP_MIN or k1 / i1 > p * CTR_DROP_RATIO or p >= 1:
            continue
        # 날마다 원래 얼마나 흔들리나: 1이면 순수한 우연, 크면 원래 들쭉날쭉한 그룹이라 더 엄하게
        old = [g_day[gid][x] for x in days if x not in recent and g_day[gid].get(x, [0])[0] > 0]
        phi = max(1.0, sum((k - p * i) ** 2 / (p * (1 - p) * i) for i, k in old) / max(1, len(old) - 1))
        z = math.log((max(k1, 0.5) / i1) / p) / math.sqrt(phi * (1 / max(k1, 0.5) + 1 / k0))
        if z > -CTR_DROP_Z:
            continue
        why = []
        r = rank.get(gid)
        if r and r[1] and r[3] and r[2] / r[3] - r[0] / r[1] >= 0.7:
            why.append(f"평균 순위가 {r[0] / r[1]:.1f}위에서 {r[2] / r[3]:.1f}위로 밀렸습니다")
        vol, clicks = (i1 / n1) / (i0 / n0), (k1 / n1) / (k0 / n0)
        if vol >= 1.4:
            why.append(f"하루 노출이 {vol:.1f}배로 늘었는데 클릭은 " + ("그만큼 늘지 않았습니다" if clicks > 0.9 else "오히려 줄었습니다"))
            # 늘어난 노출의 대부분이 한 곳에서 왔으면 그곳을 짚어 줌
            grow = {k: s[2] / n1 - s[0] / n0 for k, s in seg[gid].items() if k[0] == "media"}
            up = i1 / n1 - i0 / n0
            m = max(grow, key=grow.get, default=None)
            if m and grow[m] >= up * 0.7:
                s = seg[gid][m]
                why.append(f"늘어난 노출의 대부분이 매체 번호 {m[1]} 에서 나왔고, 그곳 클릭률은 {s[3] / s[2] * 100:.1f}%입니다")
        devs = {k[1]: s for k, s in seg[gid].items() if k[0] == "dev" and s[0] and s[2] and s[1] >= 10}
        lost = {k: s[1] / s[0] * s[2] - s[3] for k, s in devs.items()}
        if len(devs) == 2 and sum(lost.values()) > 0:
            w = max(lost, key=lost.get)
            if lost[w] >= sum(lost.values()) * 0.85:
                why.append(f"주로 {'휴대폰' if w == 'M' else 'PC'}에서 떨어졌습니다")
        o0, c0, o1, c1 = (sum(t[j] for g, t in tot.items() if g != gid) for j in range(4))
        if min(c0, c1) >= 15:
            rest = (c1 / o1) / (c0 / o0)
            why.append("다른 광고그룹은 그대로라 이 그룹에서만 생긴 일입니다" if rest > 0.85 else
                       "다른 광고그룹도 함께 떨어져 연휴 · 수요 변화일 수 있습니다" if rest < 0.7 else "")
        why = [x for x in why if x]
        out.append({"type": "ctrDrop", "level": "주의", "adgroupId": gid,
                    "title": f"'{(names or {}).get(gid) or '광고그룹'}' 클릭률이 갑자기 떨어짐 ({p * 100:.1f}% → {k1 / i1 * 100:.1f}%)",
                    "detail": f"최근 {n1}일을 그 앞 {n0}일과 비교했습니다. " + "".join(x + ". " for x in why)
                              + "네이버에서 그 광고가 어떻게 보이는지(사진 · 문구 · 영업 상태)와 최근 경쟁사 변화를 확인해 보세요.",
                    "ctrBefore": round(p, 4), "ctrAfter": round(k1 / i1, 4), "missing": round(p * i1 - k1)})
    return sorted(out, key=lambda x: -x["missing"])[:3]
