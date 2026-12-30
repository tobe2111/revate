"""성과를 올리는 계산들, 이익이 가장 큰 입찰가, 예산 소진, 품질 점수, 잘 되는 검색어,
광고 문구 A/B 판정, 효과 검증 실험, 과거 데이터 검증(백테스트).
모두 추천만 합니다. 실제 반영은 운영사가 '적용' 버튼으로."""

from __future__ import annotations

import datetime as dt
import hashlib
import math

from analyze import Item, Settings, bid_in_range, ctr_curve, evaluate, pct, set_verdict, won
from insights import JUNK_WORDS
from naver_api import NaverAdsError, to_num

BID_GRID = (0.7, 0.85, 1.0, 1.15, 1.3)
MAX_BID_OPT = 60          # 고객사당 입찰가 최적화할 키워드 수 (호출 수 제한)
LOW_QI = 3                # 네이버 품질 점수(연관성 · 예상 클릭, 각 1~10) 이 이하면 낮음
BUDGET_STEADY_SHARE = 0.8  # 최근 7일 하루 평균이 예산의 이 비율 이상이면 '늘 모자람'
BUDGET_CHANGED = 1.2       # 쓴 돈이 지금 예산의 이 배를 넘으면 그 사이 예산을 낮춘 것 (네이버가 조금 넘겨 쓰는 것은 봐줌)
BUDGET_STOP_HOUR = 21     # 이 시각 전에 광고가 멈췄으면 '예산 소진'



# ───────── 1. 이익이 가장 큰 입찰가 ─────────
def value_per_click(it: Item, s: Settings) -> float:
    """클릭 1번이 벌어오는 이익(마진 기준) = 보정된 클릭당 인정 매출 × 마진.
    이 값이 '손해 보지 않는 최대 클릭 단가'입니다."""
    if it.clk <= 0 or it.cost <= 0:
        return 0.0
    real_per_click = it.real_roas * it.cost / it.clk          # 보정된 ROAS 기준
    return real_per_click * s.margin_for(it) / 100


SMOOTH_ESTIMATES = False   # 곡선(거듭제곱) 다듬기, 시뮬레이션에서 계단형 시장에 손해라 끔
NEIGHBOR_AVG = False       # 이웃 입찰가끼리 평균
MIN_GAIN_SHARE = 0.0       # 예상 이익이 지금보다 이 비율 이상 클 때만 바꿈


def smooth(rows: list[dict]) -> list[dict]:
    """네이버 입찰가별 예상치는 입찰가마다 따로 들쭉날쭉하므로, 매끈한 곡선으로 다듬은 뒤 고릅니다.
    클릭 = A × 입찰가^c (로그-로그 직선, c 는 0~2), 클릭당 비용 = r × 입찰가 (평균 비율)."""
    pts = [(math.log(e["bid"]), math.log(e["clicks"])) for e in rows if e["bid"] > 0 and e["clicks"] > 0]
    ratios = [e["cost"] / e["clicks"] / e["bid"] for e in rows if e["clicks"] > 0 and e["bid"] > 0]
    if len(pts) < 3 or not ratios:
        return rows
    mx = sum(x for x, _ in pts) / len(pts)
    my = sum(y for _, y in pts) / len(pts)
    var = sum((x - mx) ** 2 for x, _ in pts)
    c = sum((x - mx) * (y - my) for x, y in pts) / var if var else 0.0
    c = max(0.0, min(2.0, c))
    a = my - c * mx
    r = sorted(ratios)[len(ratios) // 2]                  # 중앙값 (튀는 값에 덜 흔들림)
    out = []
    for e in rows:
        clicks = math.exp(a + c * math.log(e["bid"]))
        out.append({**e, "clicks": clicks, "cost": clicks * r * e["bid"]})
    return out


def neighbor_avg(rows: list[dict]) -> list[dict]:
    """곡선 모양을 가정하지 않고, 입찰가 순으로 이웃 세 점의 평균으로 다듬음 (양 끝은 두 점)."""
    rows = sorted(rows, key=lambda e: e["bid"])
    out = []
    for i, e in enumerate(rows):
        win = rows[max(0, i - 1):i + 2]
        out.append({**e, "clicks": sum(w["clicks"] for w in win) / len(win),
                    "cost": sum(w["cost"] / w["clicks"] if w["clicks"] else 0 for w in win) / len(win)
                    * (sum(w["clicks"] for w in win) / len(win))})
    return out


TOP_RANK = 1.05            # 평균 순위가 이 이하(늘 1위)면 올리지 않음. 시뮬레이션(시장 2종 × 6개): 이익 +7.3%,
                           # 못 본 계정 12개 × 2: +3.2%. '1위 최저가를 찾아 조금씩 내리기'는 오히려 −13% 라 하지 않음


KEEP_AT_BEST = True        # 예상치로 지금이 최적이면 앞 단계 추천을 거두고 '유지' (가상 계정 80개: 이익 +3.5%)


def optimize_bids(api, cid: str, items: list[Item], s: Settings, diagnostics: list[str], leads: bool = False) -> int:
    """입찰가별 예상 클릭·비용(네이버 추정)으로 '예상 이익 = 클릭 × 클릭당 이익 − 비용'이 가장 큰 입찰가를 고릅니다.
    한 번에 ±30% 안에서만. 고른 개수를 돌려줍니다."""
    cands = sorted([it for it in items if it.level == "keyword" and it.bid > 0 and it.clk >= 10
                    and it.verdict in ("증액", "유지", "감액")], key=lambda i: i.cost, reverse=True)[:MAX_BID_OPT]
    n = 0
    for it in cands:
        vpc = value_per_click(it, s)
        if vpc <= 0:
            continue
        bids = sorted({int(bid_in_range(it.bid, g)) for g in BID_GRID})
        try:
            est = api.performance(cid, it.id, bids, it.extra.get("device") or "MOBILE")
        except NaverAdsError:
            continue
        # 물어본 범위(±30%) 밖의 입찰가가 섞여 오면 버림: 추천 입찰가가 5원 · 1조 원이 될 수 있었음 (12-30, 이상한 자료 시험)
        rows = [e for e in est if bids[0] <= e["bid"] <= bids[-1] and e["clicks"] >= 0]
        if len(rows) < 3:
            continue
        if SMOOTH_ESTIMATES:
            rows = smooth(rows)
        if NEIGHBOR_AVG:
            rows = neighbor_avg(rows)
        vat = 1.1 if s.vat else 1
        profit = lambda e: e["clicks"] * vpc - e["cost"] * vat      # 고르는 식과 보여주는 식을 같게 (부가세 포함)
        if it.profit < 0:
            # 지금 손해 중인 키워드는 네이버 예상치가 '올려라'라고 해도 올리지 않음 (예상치 오차로 손해를 키우지 않게)
            rows = [e for e in rows if e["bid"] <= it.bid * 1.01] or rows
        if s.growth or leads:
            # 매출 성장 · 문의 기준: 손해 보지 않는(예상 이익 ≥ 0 = 문의를 계정 평균 단가 안에서 받는) 입찰가 중 클릭이 가장 많은 것.
            # 문의를 받는 업종은 '남는 돈'보다 '감당할 수 있는 단가 안에서 문의 수'가 목표라서. 없으면 이익이 가장 큰 것
            ok = [e for e in rows if profit(e) >= 0]
            best = max(ok, key=lambda e: (e["clicks"], profit(e))) if ok else max(rows, key=profit)
        else:
            best = max(rows, key=profit)
        cur = min(rows, key=lambda e: abs(e["bid"] - it.bid))
        gain = profit(best) - profit(cur)
        it.extra["maxCpc"] = round(vpc)
        grow = s.growth or leads
        if (KEEP_AT_BEST and best["bid"] == cur["bid"] and abs(cur["bid"] - it.bid) / it.bid < 0.05 and not grow
                and it.verdict in ("증액", "감액") and it.suggested_bid and it.profit >= 0
                and not (s.target_roas and it.real_roas < s.target_roas / 100 * 0.9)):   # 고객 목표 ROAS 로 낮추는 중이면 그대로
            # 네이버 예상치로 보면 지금 입찰가가 이미 가장 남음, 앞 단계의 대략 규칙(목표 클릭 단가 등)이 낸 추천은 거둠
            set_verdict(it, "유지", s, f"네이버 예상치로 보면 지금 입찰가가 가장 남음 (손익분기 클릭 단가 {won(vpc)})")
            it.suggested_bid = 0
            it.action = s.action_text("유지")
            continue
        if (abs(best["bid"] - it.bid) / it.bid >= 0.05 and (gain > 0 or (grow and profit(best) >= 0
                                                                        and best["clicks"] > cur["clicks"]))
                and (grow or gain >= MIN_GAIN_SHARE * abs(profit(cur)))
                and best["bid"] != it.bid):
            # 판정 이름을 실제로 움직일 방향에 맞춤 (이익이 나도 낮추면 더 남으면 '감액')
            up = best["bid"] > it.bid
            if not up and brand_guard(it):
                continue
            if up and TOP_RANK and it.rank and it.rank <= TOP_RANK:
                continue                # 이미 늘 1위, 더 올려도 클릭은 그대로이고 클릭 단가만 오름 (예상치 오차로 올리라고 나와도)
            if up and s.target_roas and it.real_roas < s.target_roas / 100:
                continue                # 고객이 정한 목표 ROAS 아래인 키워드는 '더 남는다'는 예상이 있어도 올리지 않음
            notes = []
            known = s.margin_confirmed      # 마진율을 받지 않은 계정에 '57만원 더 남음'처럼 이익 금액을 단정하지 않음
            if not up and it.verdict in ("증액", "유지") and it.profit >= 0 and not leads and known:
                notes.append("이익은 나지만 입찰가를 낮추면 더 남음")
            if leads:
                # 문의 기준 계정, 이익 금액은 가상의 값이라 말하지 않고, 문의를 계정 평균 단가 안에서 받는 최대 클릭 단가만 알려 줌
                notes.append(f"문의를 계정 평균 문의당 비용 안에서 가장 많이 받는 입찰가 (네이버 추정 기준, 이 키워드의 최대 클릭 단가 {won(vpc)})")
            elif s.growth:
                notes.append(f"손해 없이 클릭이 가장 많은 입찰가 (매출 성장 목표 · 네이버 추정 기준, 손익분기 클릭 단가 {won(vpc)})")
            elif not known:
                base = "시작 전 성과를 기준으로 보면" if s.baseline_roas else f"마진율을 {s.margin:g}%로 가정하면"
                notes.append(f"{base} 클릭 1번에 {won(vpc)}까지가 알맞음 (네이버 추정 기준)" + ("" if s.baseline_roas else ", 실제 마진율을 넣으면 정확해집니다"))
            else:
                notes.append(f"예상 이익이 가장 큰 입찰가 (네이버 추정 기준 약 {won(gain)} 더 남음, 손익분기 클릭 단가 {won(vpc)})")
            set_verdict(it, "증액" if up else "감액", s, *notes)      # 앞선 '3위 예상…' 같은 메모는 버리고 새로 씀
            it.suggested_bid = best["bid"]
            it.action = f"입찰가 {round(it.bid):,}원 → {round(best['bid']):,}원"
            it.extra["optimized"] = True
            n += 1
    if cands and not n:
        diagnostics.append("입찰가 최적화: 네이버 예상치로 바꿀 만한 키워드 없음")
    return n


BRAND_TOP = 1.5            # 업체명 키워드는 평균 순위가 이보다 아래면 입찰가를 더 내리지 않음


def brand_guard(it: Item) -> bool:
    """업체명을 검색한 손님은 이미 사려는 사람, 1~2위 밖으로 밀리면 경쟁사가 내 이름 검색에서 손님을 가져감.
    그래서 이미 1.5위보다 아래인 업체명 키워드는 '내리면 더 남는다'는 예상이 나와도 내리지 않음."""
    if it.extra.get("brand") and it.rank and it.rank > BRAND_TOP:
        it.extra["brandHold"] = True
        return True
    return False


KNEE = 1.5                 # 클릭 1번을 '더' 받는 데 드는 비용이 평균 클릭 단가의 이 배수를 넘으면 거기서 멈춤
KNEE_UP = 1.0              # 올리는 쪽은 더 엄격하게, 늘어나는 클릭이 평균보다 싸게 들어올 때만


def efficiency_bids(api, cid: str, items: list[Item], s: Settings, diagnostics: list[str]) -> int:
    """전환 추적이 없는 계정의 입찰가, 사람 마케터가 말하는 '가성비 지점'.
    네이버 입찰가별 예상 클릭 · 비용으로, 입찰가를 한 칸 올릴 때 '늘어나는 클릭 1번의 값'(한계 클릭 단가)을 봅니다.
    같은 광고그룹(없으면 계정) 평균 클릭 단가의 1.5배를 넘기 직전까지가 가성비 지점, 그 위는 순위 몇 칸에 돈만 더 냄.
    지금 입찰가가 그보다 높으면 낮추고(절약), 늘어나는 클릭이 평균보다 싸게 들어오면 올림(같은 돈으로 손님 더).
    이익을 모르므로 손해 · 이익은 말하지 않고 클릭과 광고비로만 말합니다."""
    grp: dict[str, list[float]] = {}
    for it in items:
        if it.level == "keyword" and it.clk > 0:
            g = grp.setdefault(it.adgroup_id, [0.0, 0.0])
            g[0] += it.cost; g[1] += it.clk
    acct_clk = sum(g[1] for g in grp.values())
    acct_cpc = sum(g[0] for g in grp.values()) / acct_clk if acct_clk else 0
    cands = sorted([it for it in items if it.level == "keyword" and it.bid > 0 and it.clk >= 10
                    and it.verdict in ("유지", "감액")], key=lambda i: i.cost, reverse=True)[:MAX_BID_OPT]
    vat = 1.1 if s.vat else 1
    from analyze import eff_note
    why = eff_note(items)
    n = 0
    for it in cands:
        g = grp.get(it.adgroup_id)
        avg = g[0] / g[1] if g and g[1] >= s.min_clicks * 3 else acct_cpc       # 그룹 클릭이 충분할 때만 그룹 기준
        if avg <= 0:
            continue
        bids = sorted({int(bid_in_range(it.bid, x)) for x in BID_GRID})
        try:
            est = api.performance(cid, it.id, bids, it.extra.get("device") or "MOBILE")
        except NaverAdsError:
            continue
        rows = sorted((e for e in est if bids[0] <= e["bid"] <= bids[-1] and e["clicks"] >= 0), key=lambda e: e["bid"])
        if len(rows) < 3:
            continue
        best = rows[0]
        for prev, e in zip(rows, rows[1:]):
            dc, dk = (e["cost"] - prev["cost"]) * vat, e["clicks"] - prev["clicks"]
            if dk <= 0:
                if dc > 0:
                    break              # 돈만 더 들고 클릭은 그대로, 여기서 멈춤
                continue
            limit = KNEE_UP if e["bid"] > it.bid else KNEE
            if dc / dk > avg * limit:
                break
            best = e
        cur = min(rows, key=lambda e: abs(e["bid"] - it.bid))
        if best["bid"] == it.bid or abs(best["bid"] - it.bid) / it.bid < 0.05:
            continue
        up = best["bid"] > it.bid
        if not up and (brand_guard(it) or it.extra.get("soldKeep")):
            continue           # 업체명 · 실제로 팔린 키워드는 클릭 값만 보고 내리지 않음
        if up and it.verdict != "유지":
            continue           # 앞선 판단(검색 의도 낮음 · 비싼 클릭)이 '감액'이면 예상치가 좋아도 올리지 않음
        dk, dc = best["clicks"] - cur["clicks"], (best["cost"] - cur["cost"]) * vat
        if up and dk <= 0:
            continue
        if not up and dc >= 0:
            continue
        if it.verdict == "유지":
            it.extra["bidOnly"] = True      # 키워드가 좋다 · 나쁘다가 아니라 입찰가만 한 칸 높음(낮음): 시험 키워드라도 끌 이유가 아니고, 학습 채점에서도 뺌
        it.verdict = "증액" if up else "감액"
        it.action = f"입찰가 {round(it.bid):,}원 → {round(best['bid']):,}원"
        it.suggested_bid = best["bid"]
        it.extra["optimized"] = True
        pc = lambda a, b: round(abs(a - b) / b * 100) if b else 0
        it.note = (f"지금 입찰가에서는 클릭을 1번 더 받는 데 평균({won(avg)})의 {KNEE:g}배 넘게 듭니다. "
                   f"낮추면 광고비는 약 {pc(best['cost'], cur['cost'])}% 줄고 클릭은 "
                   + (f"약 {pc(best['clicks'], cur['clicks'])}% 줄어듭니다 (네이버 추정)" if pc(best['clicks'], cur['clicks']) >= 1 else "거의 그대로입니다 (네이버 추정)")
                   if not up else
                   f"올리면 늘어나는 클릭이 평균({won(avg)})보다 쌉니다. "
                   f"클릭은 약 {pc(best['clicks'], cur['clicks'])}%, 광고비는 약 {pc(best['cost'], cur['cost'])}% 늘어납니다 (네이버 추정)") \
            + f" · {why} 클릭 값과 클릭률로만 판단"
        n += 1
    if cands and not n:
        diagnostics.append("가성비 입찰가: 네이버 예상치로 바꿀 만한 키워드 없음")
    return n


RANK_TABLE_N = 15          # 순위별 예상표를 만들 키워드 수 (광고비 큰 순서, 네이버 예상치 호출 수)
RANK_TABLE_POS = (1, 2, 3)
RANK_PRIOR_CLICKS = 30     # 키워드 전환율을 계정 평균 쪽으로 당기는 세기 (클릭이 적은 키워드가 우연한 전환에 휘둘리지 않게)


def rank_table(api, cid: str, items: list[Item], s: Settings, diagnostics: list[str], has_conv: bool) -> list[dict]:
    """'1위가 좋은가'를 순위가 아니라 전환 · 클릭률로 답하는 표. 광고비 큰 키워드마다 1 · 2 · 3위에 필요한 예상 입찰가와,
    그 입찰가에서의 네이버 예상 클릭 · 광고비 · 클릭률(한 달), 그리고 이 키워드의 전환율(계정 평균으로 보정)로 본 예상 전환.
    고객이 '1위로 올려 달라'고 할 때 1위가 전환을 얼마나 더 주는지, 전환 1건이 얼마나 비싸지는지 숫자로 보여 주기 위함.
    입찰가는 바꾸지 않음 (판단은 앞 단계 그대로)."""
    kws = sorted([it for it in items if it.level == "keyword" and it.bid > 0 and it.clk > 0],
                 key=lambda i: i.cost, reverse=True)[:RANK_TABLE_N]
    if not kws:
        return []
    pos_bid: dict[str, dict[int, float]] = {}
    for p in RANK_TABLE_POS:
        try:
            got = api.position_bids(cid, {it.id: p for it in kws})
        except NaverAdsError:
            continue
        for kid, b in got.items():
            pos_bid.setdefault(kid, {})[p] = b
    if not pos_bid:
        diagnostics.append("순위별 예상표: 네이버 순위별 예상 입찰가를 받지 못함")
        return []
    clk_t = sum(i.clk for i in items if i.level == "keyword")
    acct_cvr = sum(i.conv for i in items if i.level == "keyword") / clk_t if clk_t else 0
    vat = 1.1 if s.vat else 1
    out = []
    for it in kws:
        pb = pos_bid.get(it.id) or {}
        if len(pb) < 2:
            continue
        r10 = lambda b: int(max(70, round(b / 10) * 10))
        # 예상치는 순위마다 따로 틀려 1위 < 2위 처럼 뒤집힐 수 있음, 위 순위는 아래 순위보다 싸지 않게 맞춤
        want, floor = {}, 0
        for p in sorted(pb, reverse=True):
            floor = max(floor, pb[p])
            want[p] = r10(floor)
        cur_bid = r10(it.bid)
        bids = sorted(set(want.values()) | {cur_bid})
        try:
            est = {int(e["bid"]): e for e in api.performance(cid, it.id, bids, it.extra.get("device") or "MOBILE") if e["bid"] > 0}
        except NaverAdsError:
            continue
        hi_clk = hi_cost = 0.0           # 입찰가가 높은데 클릭 · 광고비가 더 적게 나오는 예상치는 아래 입찰가 값으로 맞춤
        for b in sorted(est):
            e = est[b]
            hi_clk, hi_cost = max(hi_clk, e["clicks"]), max(hi_cost, e["cost"])
            est[b] = {**e, "clicks": hi_clk, "cost": hi_cost}
        cvr = (it.conv + RANK_PRIOR_CLICKS * acct_cvr) / (it.clk + RANK_PRIOR_CLICKS) if has_conv else 0

        def row(label, bid):
            e = est.get(bid)
            if not e:
                return None
            clk, cost, imp = e["clicks"], e["cost"] * vat, e["impressions"]
            conv = clk * cvr if has_conv else None
            return {"label": label, "bid": bid, "clk": round(clk), "cost": round(cost),
                    "ctr": round(clk / imp, 4) if imp else None,
                    "conv": round(conv, 1) if conv is not None else None,
                    "cpa": round(cost / conv) if conv else None}
        rows = [r for r in (row(f"{p}위", want[p]) for p in sorted(want)) if r]
        now = row("지금", cur_bid)
        if not now or len(rows) < 2:
            continue
        top, base = rows[0], now
        if cur_bid >= top["bid"] * 0.95:
            say = (f"1위 예상 입찰가({won(top['bid'])})보다 {round((cur_bid / top['bid'] - 1) * 100)}% 높게 걸려 있음, "
                   "네이버는 실제 클릭 비용을 아래 순위 광고에 맞춰 받지만 경쟁이 붙으면 그만큼 비싸질 수 있음"
                   if cur_bid > top["bid"] * 1.2 and top["clk"] >= base["clk"] * 0.9 else "지금 입찰가로 이미 1위 근처")
        elif has_conv and base["conv"] and top["conv"] is not None:
            extra_conv = top["conv"] - base["conv"]
            extra_cost = top["cost"] - base["cost"]
            if extra_conv > 0.05 and extra_cost > 0:
                say = f"1위로 올리면 한 달 전환 약 {extra_conv:.1f}건 더, 늘어나는 광고비로 보면 전환 1건에 {won(extra_cost / extra_conv)}"
            elif extra_cost > 0:
                say = f"1위로 올려도 전환은 거의 그대로, 광고비만 한 달 약 {won(extra_cost)} 더"
            else:
                say = "지금 입찰가로 이미 1위 근처"
        else:
            dk, dc = top["clk"] - base["clk"], top["cost"] - base["cost"]
            say = (f"1위로 올리면 한 달 클릭 약 {dk:,}번 더, 늘어나는 클릭 1번에 {won(dc / dk)}" if dk > 0 and dc > 0
                   else f"1위로 올려도 클릭은 거의 그대로, 광고비만 한 달 약 {won(dc)} 더" if dc > 0 else "지금 입찰가로 이미 1위 근처")
        out.append({"id": it.id, "name": it.name, "rank": round(it.rank, 1) if it.rank else None, "bid": cur_bid,
                    "suggested": int(it.suggested_bid) if it.suggested_bid else None, "now": now, "rows": rows, "say": say})
    return out


CTR_MIN_IMP = 300          # 노출이 이만큼은 있어야 클릭률을 말함
CTR_MIN_EXP = 5            # 순위만큼 됐다면 나왔을 클릭이 이만큼은 돼야
CTR_Z = 2.5                # 우연으로 보기 어려운 정도 (클릭 수의 표준편차 몇 배)
CTR_LIST = 8


def ctr_diagnosis(items: list[Item]) -> dict | None:
    """클릭률이 낮은 이유를 가름: 순위가 낮아서인가(입찰가 문제), 순위에 비해서도 낮은가(문구 · 키워드 연관성 문제).
    순위가 낮으면 원래 덜 눌리므로, 계정의 '순위별 보통 클릭률'과 비교해 그 순위에서 기대되는 클릭보다 확실히 적은 키워드만 '문구 문제'로.
    반대로 순위에 비해 확실히 많이 눌리는 키워드는 찾는 사람이 원하는 광고(위로 올릴 만한 후보). 입찰가는 바꾸지 않음."""
    fit = ctr_curve(items)
    if not fit:
        return None
    c, e = fit
    exp_ctr = lambda r: c * max(1.0, r) ** -e
    kws = [it for it in items if it.level == "keyword" and it.imp >= CTR_MIN_IMP and it.rank]
    tot_i = sum(it.imp for it in kws)
    acct = sum(it.clk for it in kws) / tot_i if tot_i else 0
    low, high, rank_only = [], [], []
    for it in kws:
        ex = it.imp * exp_ctr(it.rank)
        if ex < CTR_MIN_EXP:
            continue
        z = (it.clk - ex) / math.sqrt(ex)
        row = {"id": it.id, "name": it.name, "adgroup": it.adgroup, "rank": round(it.rank, 1), "imp": round(it.imp),
               "clk": round(it.clk), "ctr": round(it.clk / it.imp, 4), "exp": round(ex / it.imp, 4),
               "ratio": round(it.clk / ex, 2), "cost": round(it.cost)}
        if z <= -CTR_Z and it.clk <= ex * 0.6:
            low.append(row)
        elif z >= CTR_Z and it.clk >= ex * 1.5:
            high.append(row)
        elif 0.75 <= it.clk / ex <= 1.35 and acct and it.clk / it.imp < acct * 0.7 and it.rank > 3:
            rank_only.append(row)
    if not (low or high or rank_only):
        return None
    top = lambda xs: sorted(xs, key=lambda x: -x["cost"])[:CTR_LIST]
    return {"low": top(low), "high": top(high), "rankOnly": top(rank_only),
            "curve": {str(r): round(exp_ctr(r), 4) for r in (1, 2, 3, 5)}}


def weak_groups(items: list[Item]) -> dict[str, list[str]]:
    """순위를 감안해도 덜 눌리는 광고그룹 {광고그룹 id: [덜 눌리는 키워드]}. 그룹 키워드들이 '그 순위의 보통 클릭률'만큼
    눌렸다면 나왔을 클릭보다 확실히 적은 그룹 = 문구가 검색어와 안 맞는 그룹. 문구 하나뿐인 그룹을 계정 평균 클릭률과 비교하면
    순위가 낮은 그룹만 걸리고(순위 탓), 1위인데 문구가 나쁜 그룹은 빠졌음."""
    fit = ctr_curve(items)
    if not fit:
        return {}
    c, e = fit
    acc: dict[str, list] = {}
    for it in items:
        if it.level == "keyword" and it.adgroup_id and it.imp > 0 and it.rank:
            ex = it.imp * c * max(1.0, it.rank) ** -e
            a = acc.setdefault(it.adgroup_id, [0.0, 0.0, []])
            a[0] += ex; a[1] += it.clk
            if it.imp >= CTR_MIN_IMP and ex >= CTR_MIN_EXP and it.clk <= ex * 0.6:
                a[2].append((it.cost, it.name))
    out = {}
    for gid, (ex, clk, low) in acc.items():
        if ex >= CTR_MIN_EXP * 2 and (clk - ex) / math.sqrt(ex) <= -CTR_Z and clk <= ex * 0.7:
            out[gid] = [n for _, n in sorted(low, reverse=True)[:3]]
    return out


# ───────── 2. 예산 소진 ─────────
SCHED_DAYS = 3        # 돈이 남았는데도 같은 시각에 멈춘 날이 이만큼이면 시간 설정으로 봄


def timed_stop(cid: str, budget: float, last: int, past: dict[str, dict] | None) -> bool:
    """돈이 남은 날(예산의 80% 미만)에도 늘 이 시각까지만 나갔으면, 예산이 떨어진 게 아니라 일부러 시간을 정해 둔 것.
    12-30 한 고객이 '오후 5시 뒤에는 끄기'를 부탁함: 그대로면 매일 '예산이 17시쯤 바닥남'이라 하고 예산 올리기까지 권함."""
    days = day_ends(cid, past)
    ends = [e for e, cost in days if cost < budget * 0.8]
    # 최근 것부터: 설정을 바꾸기 전 날이 섞여도 바꾼 뒤 사흘이면 알아봄
    if len(ends) >= SCHED_DAYS and all(e <= last for e in ends[-SCHED_DAYS:]):
        return True
    # 예산이 빠듯해 거의 다 쓰는 곳: 어제까지 나흘이 똑같은 시각에 끝났고, 그중 돈이 남은 날(90% 미만)이 있으면 시간 설정
    near = days[-SCHED_DAYS:]
    return len(near) >= SCHED_DAYS and all(e == last for e, _ in near) and any(cost < budget * 0.9 for _, cost in near)


def day_ends(cid: str, past: dict[str, dict] | None) -> list[tuple[int, float]]:
    """지난 날마다 (마지막으로 노출된 시각, 그날 광고비), 오래된 날부터. 쉰 날 · 시간대를 못 읽은 날은 뺌."""
    out = []
    for _, camps in sorted((past or {}).items()):
        hs = {int(to_num(h)): v for h, v in (camps.get(cid) or {}).items() if to_num(v.get("impCnt")) > 0}
        if len(hs) >= 3:
            out.append((max(hs), sum(to_num(v.get("salesAmt")) for v in hs.values())))
    return out


def stopped_first_time(cid: str, past: dict[str, dict] | None) -> bool:
    """최근 7번 나간 날의 절반 넘게 밤까지 나갔는지. 그렇다면 어제 일찍 멈춘 것은 '늘 모자람'이 아니라 하루 일이거나 새로 정한 노출 시간."""
    ends = [e for e, _ in day_ends(cid, past)[-7:]]
    return len(ends) >= SCHED_DAYS and sum(e >= BUDGET_STOP_HOUR for e in ends) * 2 > len(ends)


def budget_exhaustion(campaigns: list[dict], hourly: dict[str, dict[str, dict]], yesterday_cost: dict[str, float],
                      camp_verdict: dict[str, str], week_avg: dict[str, float] | None = None, mode: str = "profit",
                      past: dict[str, dict] | None = None) -> list[dict]:
    """어제 예산이 저녁 전에 바닥난 캠페인. steady = 최근 7일 하루 평균도 예산의 80% 이상 (하루 반짝이 아니라 늘 모자람).
    자동 운영은 steady 인 것만 예산을 올림, 휴일 하루 몰린 것으로 예산을 영영 올리지 않게."""
    out = []
    for c in campaigns:
        cid = c.get("nccCampaignId")
        budget = to_num(c.get("dailyBudget"))
        if not c.get("useDailyBudget") or budget <= 0 or cid not in hourly:
            continue
        hours = sorted(int(to_num(h)) for h, v in hourly[cid].items() if to_num(v.get("impCnt")) > 0)
        # 시간대 구분값을 못 읽으면 모든 줄이 0시로 모여 '1시쯤 바닥남'처럼 틀린 말을 함, 3개 시간대 넘게 읽혀야 판단
        if len(set(hours)) < 3:
            continue
        last = hours[-1]
        spent = yesterday_cost.get(cid, 0)
        # 어제 쓴 돈이 지금 예산을 훌쩍 넘으면 그 뒤에 예산을 낮춘 것: '하루 예산 20만원 중 25만원 사용'처럼 틀린 말을 하지 않게
        if spent > budget * BUDGET_CHANGED:
            continue
        if spent >= budget * 0.9 and last < BUDGET_STOP_HOUR and not timed_stop(cid, budget, last, past):
            v = camp_verdict.get(cid, "")
            if mode == "efficiency":      # 이익을 모름, 이익 · 손해를 말하지 않고 클릭 효율로
                rec = "매출을 세지 않아 광고비를 더 써도 남는지 알 수 없습니다. 예산을 늘리기보다 입찰가를 조금 낮추고 엉뚱한 검색어를 빼면 같은 돈으로 더 늦게까지 나갑니다."
            elif mode == "leads":
                rec = ("문의가 계정 평균 단가 안에서 나는 캠페인이라 하루 예산을 늘리는 것을 추천합니다." if v in ("증액", "유지")
                       else "문의에 비해 광고비가 많이 드는 캠페인이라 예산을 늘리기보다 키워드부터 정리하세요.")
            else:
                rec = ("이 캠페인은 이익이 나고 있어 하루 예산을 늘리는 것을 추천합니다." if v in ("증액", "유지")
                       else "이익이 나지 않는 캠페인이라 예산을 늘리기보다 키워드부터 정리하세요.")
            avg = (week_avg or {}).get(cid)
            first = stopped_first_time(cid, past)
            if first:                     # 하루만 보고 예산을 올리라고 하지 않음
                rec = ("그 전 며칠은 밤까지 나갔습니다. 노출 시간을 새로 정하셨다면 정상이니 그대로 두셔도 되고, 아니라면 며칠 더 이어지는지 본 뒤 판단하세요.")
            # 평균이 지금 예산을 훌쩍 넘으면 예산을 낮추기 전의 돈이 섞인 것이라 '늘 모자람'의 근거가 못 됨
            steady = avg is not None and budget * BUDGET_STEADY_SHARE <= avg <= budget * BUDGET_CHANGED and not first
            pace = pacing_plan(hourly[cid], last + 1)
            out.append({"campaignId": cid, "campaign": c.get("name", ""), "budget": round(budget),
                        "spent": round(spent), "stopHour": last + 1, "verdict": v, "steady": steady,
                        "weekAvg": round(avg) if avg is not None else None,
                        "title": f"'{c.get('name', '')}' 예산이 {last + 1}시쯤 바닥남",
                        "detail": f"하루 예산 {won(budget)} 중 {won(spent)} 사용 후 {last + 1}시 이후 광고가 꺼졌습니다. "
                                  + (rec if first else f"저녁 시간 손님을 놓치고 있습니다. {rec}" + (f" {pace['text']}" if pace else "")),
                        **({"once": True} if first else {"pacing": pace} if pace else {})})
    return out


PACE_CPC = 1.3             # 평균보다 클릭 단가가 이만큼 비싼 4시간 묶음을 줄일 후보로
PACE_WEIGHT = 50           # 줄일 시간대에 권하는 입찰 가중치(%)


def pacing_plan(hours: dict[str, dict], stop_hour: int) -> dict | None:
    """예산이 저녁 전에 바닥나는 캠페인, 같은 예산으로 늦게까지 돌게 하는 시간대 배분안.
    멈추기 전 시간을 4시간씩 묶어, 클릭 단가가 가장 비싼 묶음(없으면 새벽 0~5시)의 입찰 가중치를 50%로 낮추면
    그 시간에 쓰던 돈의 절반쯤이 남아 저녁까지 광고가 돔. 몇 시간 더 도는지는 지금 시간당 광고비로 어림."""
    rows = {int(to_num(h)): (to_num(v.get("salesAmt")), to_num(v.get("clkCnt"))) for h, v in hours.items()}
    run = {h: x for h, x in rows.items() if h < stop_hour and x[0] > 0}
    if not run:
        return None
    cost, clk = sum(c for c, _ in run.values()), sum(k for _, k in run.values())
    if cost <= 0:
        return None
    avg = cost / clk if clk else 0
    blocks = []
    for b in range(0, stop_hour, 4):
        hs = [h for h in run if b <= h < b + 4]
        c, k = sum(run[h][0] for h in hs), sum(run[h][1] for h in hs)
        if c > 0:
            blocks.append((b, c, k))
    pricey = [x for x in blocks if x[2] and avg and x[1] / x[2] >= avg * PACE_CPC and x[1] / cost >= 0.08]
    pick = max(pricey, key=lambda x: x[1] / x[2]) if pricey else next((x for x in blocks if x[0] == 0 and x[1] / cost >= 0.08), None)
    if not pick:
        return None
    b, c, k = pick
    freed = c * (1 - PACE_WEIGHT / 100)
    per_hour = cost / max(1, len(run))
    more = freed / per_hour if per_hour else 0
    why = f"클릭 1번에 {won(c / k)} (평균 {won(avg)})으로 비싼" if pricey else "손님이 적은 새벽"
    return {"from": b, "to": b + 3, "weight": PACE_WEIGHT, "freed": round(freed), "moreHours": round(more, 1),
            "text": f"시간대 배분안: {why} {b}~{b + 3}시에 {won(c)}을 씁니다. 이 시간 입찰 가중치를 {PACE_WEIGHT}%로 낮추면 "
                    f"하루 약 {won(freed)}이 남아 저녁에 약 {more:.0f}시간 더 광고가 돕니다 (같은 예산)."}


# ───────── 2-1. 예산 옮기기 ─────────
SHIFT_CUT = 0.3            # 줄이는 캠페인 예산은 한 번에 이만큼까지만 (급격히 끊지 않게)
SHIFT_MIN = 3000           # 하루 이만큼도 안 되는 이동은 말하지 않음


def budget_shift(limited: list[dict], camp_items: list, campaigns: list[dict], days: int, mode: str,
                 week_avg: dict[str, float] | None = None) -> list[dict]:
    """총 광고비는 그대로 두고, 손해 나는(감액 · 중단 검토) 캠페인 하루 예산 일부를,
    늘 예산이 모자라는 잘 되는(증액 · 유지) 캠페인으로 옮기는 추천. 이익 또는 문의를 아는 계정만.
    amount = 옮기는 금액(받는 쪽이 더 쓸 돈 = 주는 쪽이 실제로 덜 쓸 돈), cut = 주는 쪽 하루 예산을 줄이는 금액.
    예산을 다 쓰지 않는 캠페인은 예산을 조금 줄여도 아끼는 돈이 없으므로, 안 쓰던 몫까지 함께 줄여야 총 광고비가 그대로임 (12-28)."""
    if mode not in ("profit", "leads") or not limited or not camp_items:
        return []
    budget = {c.get("nccCampaignId"): to_num(c.get("dailyBudget")) for c in campaigns if c.get("useDailyBudget")}
    winners = [x for x in limited if x.get("steady") and x.get("verdict") in ("증액", "유지")]
    donors = sorted([c for c in camp_items if c.verdict in ("중단 검토", "감액") and budget.get(c.id, 0) > 0 and c.cost > 0],
                    key=lambda c: (c.verdict != "중단 검토", c.real_roas))
    out = []
    for w in winners:
        if not donors:
            break
        d = donors[0]
        # 최근 7일 하루 광고비(예산과 같은 기준, 부가세 빼고), 없으면 기간 평균. 최근에 이미 끄거나 줄인 몫을 또 옮기지 않게
        per_day = min(budget[d.id], week_avg.get(d.id, 0) if week_avg is not None else d.cost / max(1, days))
        idle = budget[d.id] - per_day                       # 안 쓰고 남기는 예산, 이만큼은 줄여도 아끼는 돈이 0원
        amount = int(min(budget[d.id] * SHIFT_CUT - idle, per_day * SHIFT_CUT * 1.5, w["budget"] * SHIFT_CUT) // 1000 * 1000)
        if amount < SHIFT_MIN:
            continue          # 이 짝은 너무 작음, 줄일 쪽은 다음 캠페인을 위해 남겨 둠
        cut = int(-(-(idle + amount) // 100) * 100)
        donors.pop(0)
        why_from = (f"광고비에 비해 문의가 적게 나는 캠페인" if mode == "leads"
                    else f"실제 ROAS {round(d.real_roas * 100)}%로 손해 나는 캠페인")
        out.append({"from": d.name, "fromId": d.id, "to": w["campaign"], "toId": w["campaignId"], "amount": amount, "cut": cut,
                    "title": f"예산 옮기기: '{d.name}' → '{w['campaign']}' 하루 {won(amount)}",
                    "detail": f"'{w['campaign']}'는 잘 되는데 최근 7일 내내 예산이 모자라 {w['stopHour']}시쯤 광고가 꺼집니다. "
                              f"'{d.name}'은 {why_from}입니다. 총 광고비는 그대로 두고 '{d.name}' 하루 예산을 {won(cut)} 줄이고"
                              + (f"(안 쓰고 남던 예산을 빼면 실제로 {won(amount)} 덜 씀) " if cut - amount >= 1000 else " ")
                              + f"'{w['campaign']}'에 {won(amount)} 더하는 것을 추천합니다 (한 번에 30% 안에서만)."})
    return out


# ───────── 3. 네이버 품질 점수 ─────────
# 옛 품질지수(nccQi.qiGrade)는 네이버가 파워링크 제공을 끝내 모든 키워드가 기본값 4로만 옴 (12-24 실제 계정 9곳 543개 전부 4 → 이 진단이
# 몇 달째 한 번도 안 나왔음). 대신 키워드에 새로 오는 두 점수(adRelevanceScore 연관성 · expectedClickScore 예상 클릭, 1~10)를 씀.
# 최근 노출이 없는 키워드는 점수가 안 옴. 점수가 입찰가 · 순위에 얼마나 드는지는 네이버가 밝히지 않아 아낄 돈은 계산하지 않음.
def score10(v) -> int | None:
    return int(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and 1 <= v <= 10 else None


def quality_grade(k: dict) -> int | None:
    """두 점수 가운데 낮은 쪽. 새 점수가 없으면 None (옛 등급은 믿을 수 없어 쓰지 않음)."""
    got = [x for x in (score10(k.get("adRelevanceScore")), score10(k.get("expectedClickScore"))) if x]
    return min(got) if got else None


QI_LOW_CTR = 0.7          # 같은 광고그룹 키워드 평균 클릭률의 이 비율 미만이면 '덜 눌림'


def _squash(text: str) -> str:
    return str(text or "").replace(" ", "").lower()


def quality_fix(it: Item, group_ads: list[dict], group_ctr: float) -> tuple[str, str]:
    """품질 점수가 낮은 이유를 가장 흔한 순서로 짚습니다 → (원인 코드, 고칠 방법).
    네이버 품질 점수는 '키워드 ↔ 광고 문구 ↔ 랜딩 페이지'가 얼마나 맞는지와 클릭률로 매겨집니다."""
    kw = _squash(it.name)
    texts = [str(t) for a in group_ads for t in [a.get("headline", ""), a.get("description", ""), *a.get("headlines", []), *a.get("descriptions", [])]]
    if group_ads and kw and not any(kw in _squash(t) or "{keyword" in t.lower() for t in texts):
        return "copy", "이 광고그룹의 광고 문구 어디에도 이 키워드가 없습니다, 제목에 키워드를 넣거나 '키워드 삽입' 기능을 쓰세요"
    ctr = it.clk / it.imp if it.imp else 0
    if it.imp >= 100 and group_ctr > 0 and ctr < group_ctr * QI_LOW_CTR:
        return "ctr", (f"같은 광고그룹 키워드보다 덜 눌립니다(클릭률 {ctr * 100:.2f}% / 그룹 {group_ctr * 100:.2f}%), "
                       "이 키워드만 새 광고그룹으로 빼서 딱 맞는 문구를 붙이세요")
    return "landing", "문구와 클릭률은 괜찮습니다, 광고를 누르면 가는 페이지가 이 키워드 내용과 맞는지 확인하세요"


def low_quality(items: list[Item], text_ads: list[dict] | None = None) -> list[dict]:
    ads_by_group: dict[str, list[dict]] = {}
    for a in text_ads or []:
        ads_by_group.setdefault(a.get("adgroupId", ""), []).append(a)
    grp: dict[str, list[float]] = {}
    for it in items:
        if it.level == "keyword":
            g = grp.setdefault(it.adgroup_id, [0.0, 0.0])
            g[0] += it.imp; g[1] += it.clk
    rows = [it for it in items if it.level == "keyword" and isinstance(it.extra.get("qi"), (int, float))
            and it.extra["qi"] <= LOW_QI and it.cost > 0]
    rows.sort(key=lambda i: i.cost, reverse=True)
    out = []
    for it in rows[:20]:
        g_imp, g_clk = grp.get(it.adgroup_id, (0.0, 0.0))
        cause, fix = quality_fix(it, ads_by_group.get(it.adgroup_id, []), g_clk / g_imp if g_imp else 0)
        out.append({"id": it.id, "name": it.name, "campaign": it.campaign, "adgroup": it.adgroup, "adgroupId": it.adgroup_id, "qi": it.extra["qi"],
                    "relScore": it.extra.get("relScore"), "clkScore": it.extra.get("clkScore"),
                    "cost": round(it.cost), "clk": round(it.clk), "cause": cause, "fix": fix})
    return out


# ───────── 4. 잘 되는 검색어 → 새 키워드 후보 ─────────
def positive_candidates(terms: list[dict], items: list[dict], group_names: dict[str, tuple[str, str]], lenient: bool = False) -> list[dict]:
    """잘 되는(증액·유지) 광고그룹에서 클릭률이 그룹 평균 이상인데 아직 키워드로 등록하지 않은 검색어.
    (네이버는 검색어별 구매 수를 주지 않아 클릭 기준이며, 등록 후 성과를 따로 보게 됩니다.)"""
    registered = {i["name"].replace(" ", "") for i in items if i["level"] == "keyword"}
    kw_text = " ".join(i["name"].lower() for i in items if i["level"] == "keyword")
    junk_words = [w for w in JUNK_WORDS if w.lower() not in kw_text]     # 업체가 일부러 사는 말은 빼지 않음
    # 잘 되는 그룹 = 그 그룹 광고비의 절반 넘게가 증액 · 유지 키워드 (키워드 하나만 유지여도 '잘 되는 그룹'으로 보던 것을 고침)
    gc: dict[str, list[float]] = {}
    for i in items:
        if i["level"] == "keyword":
            a = gc.setdefault(i.get("adgroupId") or i["adgroup"], [0.0, 0.0, 0.0, 0.0])   # 광고비 · 좋은 광고비 · 개수 · 좋은 개수
            ok = i["verdict"] in ("증액", "유지")
            a[0] += i.get("cost", 0) or 0
            a[1] += (i.get("cost", 0) or 0) if ok else 0
            a[2] += 1
            a[3] += 1 if ok else 0
    good_groups = {g for g, (t, okc, n, okn) in gc.items() if (okc / t > 0.5 if t > 0 else okn / n > 0.5)}
    if lenient:
        # 전환 추적이 없고 클릭이 흩어진 계정(한 고객 12-17: 키워드 262개 중 260개 '판단 보류'): 증액 · 유지가 거의 없어
        # '잘 되는 그룹'이 하나도 안 나와 새 키워드 후보가 영영 없었음. 줄이라고 판정된(감액 · 중단 검토) 광고비가 절반 미만인 그룹이면 됨
        bad: dict[str, float] = {}
        for i in items:
            if i["level"] == "keyword" and i["verdict"] in ("감액", "중단 검토"):
                k = i.get("adgroupId") or i["adgroup"]
                bad[k] = bad.get(k, 0) + (i.get("cost", 0) or 0)
        good_groups |= {g for g, (t, *_r) in gc.items() if t > 0 and bad.get(g, 0) / t < 0.5}
    acc: dict[tuple[str, str], list[float]] = {}
    grp: dict[str, list[float]] = {}
    for t in terms:
        a = acc.setdefault((t["adgroup"], t["term"]), [0.0, 0.0, 0.0])
        g = grp.setdefault(t["adgroup"], [0.0, 0.0])
        a[0] += t["imp"]; a[1] += t["clk"]; a[2] += t["cost"]
        g[0] += t["imp"]; g[1] += t["clk"]
    out = []
    for (gid, term), (imp, clk, cost) in acc.items():
        camp, gname = group_names.get(gid, ("", ""))
        if gid not in good_groups or term.replace(" ", "") in registered or clk < 5 \
                or any(w.lower() in term.lower() for w in junk_words):      # '무료'·'알바' 같은 말은 키워드로 사지 않음
            continue
        g_imp, g_clk = grp[gid]
        if imp and g_imp and clk / imp >= g_clk / g_imp:
            out.append({"term": term, "campaign": camp, "adgroup": gname, "adgroupId": gid, "clk": round(clk),
                        "cost": round(cost), "ctr": round(clk / imp, 4)})
    out.sort(key=lambda x: x["clk"], reverse=True)
    return out[:20]


# ───────── 5. 광고 문구 A/B 판정 ─────────
def _sells_better(lose: dict, win: dict) -> bool:
    """진 문구가 노출 1회당 매출(없으면 전환 수)이 이긴 문구 이상이면 True. 전환이 하나도 없으면 비교 안 함."""
    key = "sales" if (lose.get("sales") or win.get("sales")) else "conv"
    lv, wv = lose.get(key) or 0, win.get(key) or 0
    if not lv:
        return False
    return lv / lose["imp"] >= wv / win["imp"]


AB_DAYS, AB_MIN_DAYS, AB_MIN_IMP, AB_READS = 84, 7, 500, 12
# 판정 기준선 (그룹의 문구 수별). 한 번만 볼 때의 95% 는 1.96 이지만, 매일 들여다보고 문구도 여럿이면 우연히 넘는 날이 생김.
# 똑같은 문구끼리 28일 겨루게 한 시험: 1.96 이면 2개일 때 21~28%, 4개일 때 57% 가 '졌다'며 꺼졌음 → 이 선이면 3~4% (12-30)
AB_LINE = {2: 2.8, 3: 3.0}
AB_LINE_MANY = 3.2


def ab_start(ad: dict, until: dt.date) -> str:
    """이 문구의 성적을 셀 첫날: 등록 다음 날, 오래된 문구 · 등록일을 모르는 문구는 최근 12주."""
    cap, day = until - dt.timedelta(days=AB_DAYS - 1), _kst_day(ad.get("regTm") or "")
    return max(cap, dt.date.fromisoformat(day) + dt.timedelta(days=1)).isoformat() if day else cap.isoformat()


def ab_windows(ads: list[dict], until: dt.date, fetch) -> dict[str, dict[str, dict]]:
    """{시작일: {adId: 성적}}. 두 문구는 '함께 나간 기간'만 비교: 예전엔 새 문구의 며칠과 기존 문구의 4주를 비교해 계절 · 순위 변화가 섞였음 (12-30).
    fetch(ids, 시작일) → 네이버 성과. 시작일이 많으면 늦은 것부터 12번까지만 (나머지는 그 뒤에 비교)."""
    need: dict[str, set] = {}
    for rows in _ab_groups(ads):
        for a in rows:
            for b in rows:
                if a is not b:
                    need.setdefault(max(ab_start(a, until), ab_start(b, until)), set()).update((a["adId"], b["adId"]))
    last = (until - dt.timedelta(days=AB_MIN_DAYS - 1)).isoformat()
    out = {}
    for start in sorted((x for x in need if x <= last), reverse=True)[:AB_READS]:
        got = fetch(sorted(need[start]), start) or {}
        out[start] = {i: {"imp": to_num(r.get("impCnt")), "clk": to_num(r.get("clkCnt")), "conv": to_num(r.get("ccnt")), "sales": to_num(r.get("convAmt"))}
                      for i, r in got.items() if isinstance(r, dict)}
    return out


def ab_week_z(win: str, lose: str, start: str, until: dt.date, week) -> float:
    """주마다 따로 견준 차이를 합친 z (코크란 · 맨텔 · 헨젤). start 뒤의 온전한 7일 토막만, 토막은 until 에서 거꾸로 셈. 셀 것이 모자라면 0.
    week(첫날, 끝날) → {adId: 네이버 성과}."""
    d = v = 0.0
    imps = [0.0, 0.0]
    end = until
    while (first := end - dt.timedelta(days=6)).isoformat() >= start:
        got = week(first.isoformat(), end.isoformat()) or {}
        a, b = got.get(win) or {}, got.get(lose) or {}
        n1, n2, m = to_num(a.get("impCnt")), to_num(b.get("impCnt")), to_num(a.get("clkCnt")) + to_num(b.get("clkCnt"))
        n = n1 + n2
        if n1 > 0 and n2 > 0 and n > 1:
            d += to_num(a.get("clkCnt")) - m * n1 / n
            v += n1 * n2 * m * max(0.0, n - m) / (n * n * (n - 1))
        imps = [imps[0] + n1, imps[1] + n2]
        end = first - dt.timedelta(days=1)
    return d / math.sqrt(v) if v > 0 and min(imps) >= AB_MIN_IMP else 0.0


def _ab_groups(ads: list[dict]) -> list[list[dict]]:
    by: dict[str, list[dict]] = {}
    for a in ads:
        if a.get("imp", 0) > 0:
            by.setdefault(a.get("adgroupId") or a["adgroup"], []).append(a)
    return [rows for rows in by.values() if len(rows) >= 2]


def ab_tests(ads: list[dict], until: dt.date | None = None, windows: dict | None = None, fetch_week=None) -> list[dict]:
    """같은 광고그룹의 문구끼리, 함께 나간 기간의 클릭률을 비교 (두 비율 z 검정, 기준은 AB_LINE). 확실히 진 문구는 끄기 추천.
    windows(ab_windows 의 결과)가 없으면 ads 에 든 성적을 그대로 비교.
    fetch_week(ids, 첫날, 끝날)을 주면 주마다 따로 견줘도 졌을 때만 진 것으로 봄 (12-30): 네이버가 두 문구를 보여 주는 몫이 바뀌는 때에
    순위 · 연휴로 클릭률까지 움직이면, 합친 숫자에서는 똑같은 문구도 짐. 모의 시험(하루 노출 1000 · 8주)에서 순위가 한 번 바뀌면 12.5% → 3.4%."""
    out, found = [], []
    for rows in _ab_groups(ads):
        line = AB_LINE.get(len(rows), AB_LINE_MANY)
        beaten: dict[str, list] = {}
        for lose in rows:
            for win in rows:
                if win is lose:
                    continue
                w, l = win, lose
                if windows is not None:
                    got = windows.get(max(ab_start(win, until), ab_start(lose, until))) or {}
                    w, l = got.get(win["adId"]), got.get(lose["adId"])
                    if not w or not l:
                        continue
                n1, n2, x1, x2 = w["imp"], l["imp"], w["clk"], l["clk"]
                if min(n1, n2) < AB_MIN_IMP:
                    continue
                p = (x1 + x2) / (n1 + n2)
                se = math.sqrt(p * (1 - p) * (1 / n1 + 1 / n2)) if 0 < p < 1 else 0
                z = (x1 / n1 - x2 / n2) / se if se else 0
                # 클릭률만 보면 '눌리기만 하고 안 팔리는' 자극적인 문구가 이김. 진 문구가 노출당 전환(매출)이
                # 같거나 더 많으면 끄지 않음, 목표는 클릭이 아니라 이익.
                if z >= line and not _sells_better(l, w):
                    beaten.setdefault(lose["adId"], []).append((x1 / n1, x2 / n2, z, win, lose))
        for lost in beaten.values():
            # 이긴 문구가 살아남는 것이어야 함: 기간이 서로 달라 돌고 돌며 지면 그룹의 문구가 모두 꺼질 수 있음
            alive = [x for x in lost if x[3]["adId"] not in beaten]
            if alive:
                found.append((line, sorted(alive, key=lambda x: -x[0])))
    if fetch_week and until and found:
        ids = sorted({x[k]["adId"] for _, alive in found for x in alive for k in (3, 4)})
        memo: dict[str, dict] = {}

        def week(a: str, b: str) -> dict:      # 겨룬 문구를 한 번에 물어 주마다 한 번, 많아도 12번
            if a not in memo:
                memo[a] = fetch_week(ids, a, b) or {}
            return memo[a]
        found = [(line, [x for x in alive if ab_week_z(x[3]["adId"], x[4]["adId"], max(ab_start(x[3], until), ab_start(x[4], until)), until, week) >= line])
                 for line, alive in found]
    for line, alive in found:
        for r1, r2, z, win, lose in alive[:1]:
            out.append({"adgroup": win["adgroup"], "adgroupId": win.get("adgroupId", ""), "campaign": win["campaign"], "winner": win["headline"],
                        "winnerCtr": round(r1, 4), "loserAdId": lose["adId"], "loser": lose["headline"], "loserCtr": round(r2, 4),
                        "confidence": round(min(0.999, 0.5 * (1 + math.erf((z - line + 1.645) / math.sqrt(2)))), 3),      # 여러 번 본 것을 감안한 확실도 (기준선 = 95%)
                        "action": "진 문구 끄고, 이긴 문구를 바탕으로 새 문구 1개 추가"})
    return out


# ───────── 6. 효과 검증 실험 ─────────
def assign_experiment(items: list[Item], client_id: str) -> dict | None:
    """감액·증액 추천 키워드를 반으로 나눠 '실험군(추천대로 적용)'과 '대조군(그대로 둠)'을 정합니다.
    키워드 ID 로 정해지므로 매일 같은 쪽에 남습니다. 10개 미만이면 하지 않음."""
    cands = [it for it in items if it.level == "keyword" and it.verdict in ("감액", "증액")]
    if len(cands) < 10:
        return None
    n = {"test": 0, "control": 0}
    # 추천 대상(감액·증액)에만 표시, 모든 키워드에 붙이면 거의 모든 광고그룹이 '대조군 있음'이 돼 자동 운영이 대부분 멈추고
    # 실험 비교도 흐려짐. 판정이 바뀐 뒤의 보호는 홈페이지가 '실험 시작 때 저장한 대조군'으로 함
    for it in cands:
        h = int(hashlib.sha256(f"{client_id}:{it.id}".encode()).hexdigest(), 16)
        g = "test" if h % 2 == 0 else "control"
        it.extra["experiment"] = g
        n[g] += 1
        if g == "control":
            it.note = (it.note + " · " if it.note else "") + "실험 대조군, 비교를 위해 그대로 둡니다"
    return {**n, "note": "실험군만 추천대로 바꾸고 2주 뒤 대조군과 비교하면 추천의 실제 효과를 알 수 있습니다."}


# ───────── 7. 과거 데이터 검증 (백테스트) ─────────
def sim_periods(today: dt.date) -> list[tuple[str, str]]:
    """지난 10주를 14일씩 5토막 (오래된 것부터). 끝은 3일 전, 전환이 늦게 잡히는 것 피함. backtest 와 sim_tune 이 함께 씀."""
    end = today - dt.timedelta(days=3)
    out = []
    for k in range(SIM_PERIODS - 1, -1, -1):
        until = end - dt.timedelta(days=SIM_DAYS * k)
        out.append(((until - dt.timedelta(days=SIM_DAYS - 1)).isoformat(), until.isoformat()))
    return out


def fetch_periods(api, cid: str, items: list[Item], today: dt.date) -> list[dict] | None:
    """5토막의 키워드 · 광고그룹 성과를 한 번만 받아 둠 (월요일에 같은 기간을 두 번 부르지 않게)."""
    ids = [it.id for it in items if it.level in ("keyword", "adgroup")]
    if not ids:
        return None
    try:
        return [api.stats(cid, ids, a, b) for a, b in sim_periods(today)]
    except NaverAdsError:
        return None


def backtest(api, cid: str, items: list[Item], s: Settings, today: dt.date, stats: list[dict] | None = None) -> dict | None:
    """'그때 이 기준으로 판정했다면 다음 2주에 맞았을까?' 를 두 구간에서 봅니다.
    - 중단 검토로 판정한 키워드가 다음 2주에도 손해였으면 적중
    - 증액으로 판정한 키워드가 다음 2주에도 손익분기 이상이었으면 적중
    (전환 상세 보고서 없이 '모든 전환' 기준이라 실제보다 약간 후하게 나올 수 있음)"""
    ids = [it.id for it in items if it.level in ("keyword", "adgroup")]
    if not ids:
        return None
    meta = {it.id: it for it in items}
    end = today - dt.timedelta(days=3)
    windows = []
    for k in (2, 1):          # [판정 14일] → [결과 14일]
        out_until = end - dt.timedelta(days=14 * (k - 1))
        out_since = out_until - dt.timedelta(days=13)
        v_until = out_since - dt.timedelta(days=1)
        v_since = v_until - dt.timedelta(days=13)
        if stats and len(stats) == SIM_PERIODS:     # 미리 받은 5토막: [-1]=최근 14일, [-2]=그 앞 … (기간이 같음)
            vs, os_ = stats[-1 - k], stats[-k]
        else:
            try:
                vs = api.stats(cid, ids, v_since.isoformat(), v_until.isoformat())
                os_ = api.stats(cid, ids, out_since.isoformat(), out_until.isoformat())
            except NaverAdsError:
                return None
        stop = up = stop_ok = up_ok = 0
        for i in ids:
            if i not in vs or i not in os_:
                continue
            base = meta[i]
            a = _item_from(base, vs[i], s)
            b = _item_from(base, os_[i], s)
            if a.verdict == "중단 검토":
                stop += 1
                stop_ok += b.profit < 0 or b.cost == 0
            elif a.verdict == "증액":
                up += 1
                up_ok += b.real_roas >= b.be
        windows.append({"verdict": f"{v_since.isoformat()}~{v_until.isoformat()}",
                        "outcome": f"{out_since.isoformat()}~{out_until.isoformat()}",
                        "stop": {"n": stop, "correct": stop_ok}, "up": {"n": up, "correct": up_ok}})
    sn = sum(w["stop"]["n"] for w in windows)
    un = sum(w["up"]["n"] for w in windows)
    sc = sum(w["stop"]["correct"] for w in windows)
    uc = sum(w["up"]["correct"] for w in windows)
    parts = []
    if sn:
        parts.append(f"'중단 검토' 추천 {sn}건 중 {sc}건({pct(sc / sn)})이 다음 2주에도 손해")
    if un:
        parts.append(f"'증액' 추천 {un}건 중 {uc}건({pct(uc / un)})이 다음 2주에도 이익")
    return {"windows": windows, "stopPrecision": round(sc / sn, 3) if sn else None,
            "upPrecision": round(uc / un, 3) if un else None,
            "summary": ("지난 4주 기준 검증: " + ", ".join(parts)) if parts else "검증할 만한 추천이 없었습니다."}


# ───────── 효율 모드 실제 계정 검증 (전환 추적 없는 계정) ─────────
# '그때 이 최소 클릭 기준으로 판정했다면 다음 2주에도 맞았을까?'를 실제 숫자로. 판정은 지금처럼 28일(14일 × 2),
# 결과는 그다음 14일. 감액(비싼 클릭)이 다음 2주에도 같은 그룹 평균보다 비쌌으면 적중, 증액(효율 좋은 클릭)이
# 다음 2주에도 클릭률은 평균 이상 · 클릭당 비용은 평균 이하였으면 적중. 결과 기간 클릭이 EFF_BT_MIN_OUT 보다 적으면 셈하지 않음.
EFF_BT_THRESHOLDS = (30, 20, 15, 10, 5)
EFF_BT_MIN_OUT = 3


def _sum_rows(*rows) -> dict:
    out = {"impCnt": 0.0, "clkCnt": 0.0, "salesAmt": 0.0, "ccnt": 0.0, "convAmt": 0.0}
    rk = 0.0
    for r in rows:
        if not r:
            continue
        for k in out:
            out[k] += to_num(r.get(k))
        rk += to_num(r.get("avgRnk")) * to_num(r.get("impCnt"))
    out["avgRnk"] = rk / out["impCnt"] if out["impCnt"] else 0
    return out


def eff_backtest(items: list[Item], s: Settings, stats: list[dict] | None) -> dict | None:
    import dataclasses
    """{기준: {판정 수 · 감액 n/적중 · 증액 n/적중}}, 5토막(14일) 성과로 3쌍을 봄. 실패하면 None."""
    import analyze as an
    if not stats or len(stats) < 3:
        return None
    meta = {it.id: it for it in items if it.level == "keyword" and it.adgroup_id}

    def build(rowmap):
        xs = []
        for i, base in meta.items():
            r = rowmap.get(i)
            if not r:
                continue
            it = Item(id=i, name=base.name, level="keyword", campaign=base.campaign, adgroup=base.adgroup)
            it.adgroup_id = base.adgroup_id
            it.imp, it.clk, it.cost = to_num(r.get("impCnt")), to_num(r.get("clkCnt")), to_num(r.get("salesAmt"))
            it.rank = to_num(r.get("avgRnk"))
            xs.append(it)
        return xs

    def group_avg(xs):
        g: dict[str, list[float]] = {}
        for x in xs:
            a = g.setdefault(x.adgroup_id, [0.0, 0.0, 0.0])
            a[0] += x.cost; a[1] += x.clk; a[2] += x.imp
        return {k: (c / k_ if k_ else 0, k_ / i_ if i_ else 0) for k, (c, k_, i_) in g.items()}

    res: dict[str, dict] = {}
    saved = an.EFF_MIN_CLICKS
    try:
        for t in EFF_BT_THRESHOLDS:
            acc = {"judged": 0, "down": 0, "down_ok": 0, "up": 0, "up_ok": 0}
            for k in range(len(stats) - 2):
                judge_rows = {i: _sum_rows(stats[k].get(i), stats[k + 1].get(i)) for i in meta}
                xs = build(judge_rows)
                an.EFF_MIN_CLICKS = t
                an.judge_efficiency(xs, dataclasses.replace(s, min_clicks=max(t, 1)))
                outs = {x.id: x for x in build(stats[k + 2])}
                avg = group_avg(list(outs.values()))
                for x in xs:
                    if x.verdict not in ("감액", "증액"):
                        continue
                    acc["judged"] += 1
                    o = outs.get(x.id)
                    if not o or o.clk < EFF_BT_MIN_OUT:
                        continue
                    cpc, ctr = (o.cost / o.clk, o.clk / o.imp if o.imp else 0)
                    g_cpc, g_ctr = avg.get(o.adgroup_id, (0, 0))
                    if x.verdict == "감액":
                        acc["down"] += 1
                        acc["down_ok"] += bool(g_cpc and cpc > g_cpc)
                    else:
                        acc["up"] += 1
                        acc["up_ok"] += bool(g_cpc and cpc <= g_cpc and ctr >= g_ctr)
            res[str(t)] = acc
    finally:
        an.EFF_MIN_CLICKS = saved
    return res


# ───────── 과거 데이터 시뮬레이션 학습 ─────────
# '그때 이 기준(증액선 · 중단선)으로 판정하고 따랐다면 다음 2주 이익이 얼마나 달라졌을까?'를 지난 10주 실제 숫자로
# 여러 기준에 대해 계산해, 이 광고주에게 더 맞는 기준을 고릅니다. 조치 결과가 쌓이기 전(첫 주)부터 학습할 수 있게.
# - 판정 14일 → 결과 14일 쌍 4개. 앞의 3쌍으로 고르고, 가장 최근 1쌍(보지 않은 기간)에서도 나아야 채택 (과적합 방지)
# - 따랐을 때의 이익 변화(단순 모형): 중단 → 결과 기간 손익을 없앰(−이익) · 감액/증액 → 조정폭의 절반만큼 손익이 줄거나 늚
# - 한 번에 한 칸만 움직임 (증액선 0.1 · 중단선 0.05), 범위는 calibrate 와 같음
SIM_DAYS = 14
SIM_PERIODS = 5
SIM_UP = (1.1, 1.2, 1.3, 1.4, 1.5, 1.6)
SIM_DOWN = (0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 0.85)
SIM_MIN_JUDGED = 20       # 판정(중단 · 감액 · 증액)이 이만큼은 있어야 믿음
SIM_MIN_GAIN = 30000      # 지금 기준보다 이만큼(원, 학습 6주 합계) 이상 나아야 바꿈
SIM_MIN_GAIN_SHARE = 0.03 # … 그리고 학습 기간 광고비의 3% 이상
SIM_MIN_HOLD = 10         # 검증(최근 2주)에서도 판정이 이만큼은 있어야
SIM_MARGINAL = 0.7        # 입찰을 바꿀 때 늘거나 주는 광고비의 효율 = 평균 효율의 70% (수확 체감)


def _sim_gain(verdict: str, outcome: Item, step: float) -> float:
    """그 판정을 따랐을 때 결과 기간 이익이 얼마나 달라졌을까 (원).
    r = 결과 기간의 손익분기 대비 효율. 늘리거나 줄이는 몫의 광고비는 평균보다 덜 효율적(×0.7)이라고 봄,
    그래서 증액은 효율이 손익분기의 1.43배를 넘어야 이득, 감액은 그 아래면 이득."""
    if outcome.cost <= 0:
        return 0.0
    r = outcome.real_roas / outcome.be if outcome.be else 0.0
    if verdict == "중단 검토":
        return -outcome.profit
    if verdict == "감액":
        return step * outcome.cost * (1 - SIM_MARGINAL * r)
    if verdict == "증액":
        return step * outcome.cost * (SIM_MARGINAL * r - 1)
    return 0.0


def sim_tune(api, cid: str, items: list[Item], s: Settings, today: dt.date, stats: list[dict] | None = None) -> dict | None:
    """지난 10주로 기준 후보를 시험. {"suggest": {upRatio, downRatio} 또는 None, ...}, 데이터가 모자라면 None."""
    import dataclasses
    base = {it.id: it for it in items if it.level in ("keyword", "adgroup")}
    if not base:
        return None
    periods = sim_periods(today)
    if stats is None:
        stats = fetch_periods(api, cid, items, today)
    if not stats or len(stats) != SIM_PERIODS:
        return None
    outcome = [{i: _item_from(base[i], st[i], s) for i in base if i in st} for st in stats]
    spend = sum(it.cost for k in range(1, SIM_PERIODS - 1) for it in outcome[k].values())   # 학습 결과 기간 광고비

    def score(u: float, d: float, pairs: range) -> tuple[float, int]:
        cand = dataclasses.replace(s, up_ratio=u, down_ratio=d)
        gain, judged = 0.0, 0
        for k in pairs:
            for i, st in stats[k].items():
                if i not in base or i not in outcome[k + 1]:
                    continue
                v = _item_from(base[i], st, cand).verdict
                if v in ("중단 검토", "감액", "증액"):
                    judged += 1
                    gain += _sim_gain(v, outcome[k + 1][i], s.step)
        return gain, judged

    learn, hold = range(0, SIM_PERIODS - 2), range(SIM_PERIODS - 2, SIM_PERIODS - 1)
    cur = (round(s.up_ratio, 2), round(s.down_ratio, 2))
    cur_gain, judged = score(*cur, learn)
    out = {"periods": [f"{a}~{b}" for a, b in periods], "judged": judged,
           "current": {"upRatio": cur[0], "downRatio": cur[1], "gain": round(cur_gain)}, "suggest": None}
    if judged < SIM_MIN_JUDGED:
        out["summary"] = f"과거 데이터 시뮬레이션: 판정할 키워드가 {judged}개뿐이라 기준을 그대로 둡니다 (최소 {SIM_MIN_JUDGED}개)."
        return out

    # 이익이 같으면 지금 기준에 가까운 쪽 (판정에 영향이 없는 기준은 움직이지 않게)
    def dist(c: tuple[float, float]) -> float:
        return abs(c[0] - cur[0]) / 0.1 + abs(c[1] - cur[1]) / 0.05
    best, best_gain = cur, cur_gain
    for u in SIM_UP:
        for d in SIM_DOWN:
            g, _ = score(u, d, learn)
            if g > best_gain + 1e-6 or (abs(g - best_gain) <= 1e-6 and dist((u, d)) < dist(best)):
                best, best_gain = (u, d), g
    out["best"] = {"upRatio": best[0], "downRatio": best[1], "gain": round(best_gain)}

    # 실제로 바꿀 값 = 고른 방향으로 한 칸. 그 '한 칸'이 학습 기간과 보지 않은 최근 2주 모두에서 나아야 채택
    def toward(c: float, b: float, stepv: float, lo: float, hi: float) -> float:
        return round(min(hi, max(lo, c + (stepv if b > c else -stepv if b < c else 0))), 2)
    if best == cur:
        out["summary"] = "과거 데이터 시뮬레이션: 지금 기준이 이 광고주에게 가장 잘 맞습니다."
        return out
    # 고른 방향으로 한 칸씩 가 보며, 판정이 실제로 달라져 이익이 충분히 나는 '가장 가까운' 기준을 씀
    # (한 칸으로는 아무 판정도 안 바뀌면 다음 칸, 필요한 만큼만 움직임)
    need = max(SIM_MIN_GAIN, SIM_MIN_GAIN_SHARE * spend)
    nxt, nxt_gain, c = cur, cur_gain, cur
    while c != best:
        c = (toward(c[0], best[0], 0.1, 1.1, 1.6), toward(c[1], best[1], 0.05, 0.5, 0.85))
        g, _ = score(*c, learn)
        if g - cur_gain >= need:
            nxt, nxt_gain = c, g
            break
    if nxt == cur:
        out["summary"] = "과거 데이터 시뮬레이션: 다른 기준과 차이가 작아 지금 기준을 그대로 둡니다."
        return out
    h_cur, _ = score(*cur, hold)
    h_new, h_n = score(*nxt, hold)
    out["holdout"] = {"current": round(h_cur), "next": round(h_new), "judged": h_n}
    if h_n < SIM_MIN_HOLD or h_new <= h_cur:
        out["summary"] = "과거 데이터 시뮬레이션: 더 나은 기준 후보가 있었지만 최근 2주에서 확인되지 않아 그대로 둡니다."
        return out
    out["suggest"] = {"upRatio": nxt[0], "downRatio": nxt[1]}
    out["summary"] = (f"과거 데이터 시뮬레이션: 증액선 {cur[0]}→{nxt[0]}배 · 중단선 {cur[1]}→{nxt[1]}배로 바꾸면 "
                      f"지난 6주 이익이 약 {won(nxt_gain - cur_gain)} 더 났을 것으로 계산되고, 최근 2주에서도 확인돼 기준을 조정합니다.")
    return out


def _item_from(base: Item, st: dict, s: Settings) -> Item:
    it = Item(id=base.id, name=base.name, level=base.level, campaign=base.campaign, adgroup=base.adgroup)
    it.imp, it.clk, it.cost = to_num(st.get("impCnt")), to_num(st.get("clkCnt")), to_num(st.get("salesAmt"))
    it.conv, it.sales = to_num(st.get("ccnt")), to_num(st.get("convAmt"))
    return evaluate(it, s)


# ───────── 계정 구조 점검 ─────────
BIG_GROUP = 100           # 한 광고그룹에 활동 키워드가 이보다 많으면 나누기 권함
SINGLE_AD_MIN_IMP = 1000  # 문구가 하나뿐인 광고그룹 중 노출이 이 이상인 곳만 (비교할 가치가 있는 곳)


EXT_CHECK_GROUPS = 15     # 광고비 큰 광고그룹부터 이만큼만 확장소재를 확인 (호출 수)
EXT_MIN_SHARE = 0.03      # 계정 광고비의 3% 이상 쓰는 그룹만


EXT_TEXT_KINDS = {"DESCRIPTION": "홍보문구", "PROMOTION": "홍보문구", "HEADLINE": "추가제목", "DESCRIPTION_EXTRA": "추가설명"}
EXT_EFFECT_DAYS = 14      # 등록 앞뒤로 비교할 날 수. 늘리지 않음 (28일로 보면 그 사이 다른 변화가 섞여 헛판정이 더 많았음)
# 실제 계정 14곳에서 아무것도 달지 않은 날을 단 날인 척 넣어 보니(12-23), 클릭 수만으로 따진 기준(1.96)은 헛판정이 26% (28일이면 43%).
# 클릭률은 원래 주마다 크게 흔들림. 그 그룹 · 계정이 과거에 흔들린 폭(아래 8주)으로 나누고 2.5 를 넘을 때만 말하면 4.5%
EXT_EFFECT_PAST = range(3, 11)   # 등록일보다 몇 주 앞을 볼지 (비교 기간과 겹치지 않게 3주 전부터)
EXT_EFFECT_PAST_MIN = 5
EXT_EFFECT_Z = 2.5
EXT_EFFECT_RANK = 0.5     # 평균 순위가 이보다 많이 달라졌으면 확장소재 덕인지 말하지 않음


def _kst_day(iso) -> str:
    """네이버 시각(UTC) → 한국 날짜. 못 읽으면 빈 글자."""
    try:
        d = dt.datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
    except ValueError:
        return ""
    return ((d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)) + dt.timedelta(hours=9)).date().isoformat()


def extension_effect(api, cid: str, added: dict, until: dt.date) -> list[dict]:
    """확장소재를 단 광고그룹의 클릭률이 정말 올랐나: 단 날 앞뒤 14일을 비교.
    그 사이 달지 않은 다른 큰 그룹의 변화(계절 · 수요)를 빼고, 평소 흔들리는 폭보다 확실히 클 때만 올랐다 · 내렸다고 말함."""
    def when(a):
        return [dt.date.fromisoformat(d) for d in (a.get("days") or {}).values()]
    n, day = EXT_EFFECT_DAYS, lambda k: dt.timedelta(days=k)
    memo: dict = {}

    def stats(x, y):
        if (x, y) not in memo:
            memo[(x, y)] = api.stats(cid, list(added), x.isoformat(), y.isoformat())
        return memo[(x, y)]

    def compare(gid, d0):
        """(앞뒤 숫자, 상태, 로그 차이, 표준오차). 상태가 ok 일 때만 뒤 둘이 있음."""
        bef, aft = stats(d0 - day(n), d0 - day(1)), stats(d0 + day(1), d0 + day(n))
        ctrl = [g for g, x in added.items() if g != gid and not any(d0 - day(n) <= d <= d0 + day(n) for d in when(x))]

        def tot(st, ids):
            return tuple(sum(to_num((st.get(i) or {}).get(f)) for i in ids) for f in ("impCnt", "clkCnt"))
        (i0, c0), (i1, c1), (oi0, oc0), (oi1, oc1) = tot(bef, [gid]), tot(aft, [gid]), tot(bef, ctrl), tot(aft, ctrl)
        r0, r1 = (to_num((st.get(gid) or {}).get("avgRnk")) for st in (bef, aft))
        nums = (i0, c0, i1, c1, r0, r1)
        if min(c0, c1) < 10 or not i0 or not i1:
            return nums, "few", 0.0, 0.0
        if r0 and r1 and abs(r1 - r0) > EXT_EFFECT_RANK:
            return nums, "rank", 0.0, 0.0
        diff, var = math.log((c1 / i1) / (c0 / i0)), 1 / c0 + 1 / c1
        if min(oc0, oc1) >= 30:
            diff -= math.log((oc1 / oi1) / (oc0 / oi0))
            var += 1 / oc0 + 1 / oc1
        return nums, "ok", diff, math.sqrt(var)

    out = []
    for gid, a in added.items():
        starts = [d for d in when(a) if n <= (until - d).days <= 60]
        if not starts:
            continue
        d0 = min(starts)
        (i0, c0, i1, c1, r0, r1), state, diff, se = compare(gid, d0)
        if not i0 or not i1:
            continue
        row = {"adgroup": a["name"], "adgroupId": gid, "since": d0.isoformat(), "days": n,
               "kinds": sorted(k for k, d in a["days"].items() if d0 <= dt.date.fromisoformat(d) <= d0 + day(n)),
               "ctrBefore": round(c0 / i0, 4), "ctrAfter": round(c1 / i1, 4), "rankBefore": round(r0, 1), "rankAfter": round(r1, 1), "verdict": state}
        if state == "ok":
            past = {g: [d / e for st, d, e in (compare(g, d0 - day(7 * w))[1:] for w in EXT_EFFECT_PAST) if st == "ok"] for g in added}
            row["verdict"], row["lift"] = "unclear", round(math.exp(diff) - 1, 3)
            if len(past[gid]) >= EXT_EFFECT_PAST_MIN:      # 평소 흔들림을 모르면 단정하지 않음
                def spread(zs):
                    return math.sqrt(sum(z * z for z in zs) / len(zs))
                z = diff / se / max(1.0, spread(past[gid]), spread([z for zs in past.values() for z in zs]))
                row["verdict"] = "up" if z >= EXT_EFFECT_Z else "down" if z <= -EXT_EFFECT_Z else "unclear"
        out.append(row)
    return out


def extension_audit(api, cid: str, items: list[Item], info: dict | None = None, place_groups: set[str] = frozenset()) -> list[dict]:
    """확장소재(이미지 · 서브링크 · 가격 · 홍보문구 · 전화 등)가 없거나 1종뿐인 큰 광고그룹.
    확장소재를 붙이면 광고가 크게 보여 같은 순위에서도 클릭률이 오르고, 품질 점수에도 도움이 됨.
    info 를 주면 noPromo(홍보문구가 빠진 그룹 이름, 광고비 큰 순) · added(종류마다 단 날) · profile(종류별 개수)을 담아 줌.
    플레이스 광고그룹(place_groups)은 파워링크용 확장소재를 붙일 수 없어(업종별 인기메뉴 · 뷰티스타일 등만) 보지 않음."""
    total = sum(it.cost for it in items) or 1
    by: dict[str, list] = {}
    for it in items:
        if it.adgroup_id and it.level in ("keyword", "adgroup"):
            by.setdefault(it.adgroup_id, [it.adgroup, 0.0])[1] += it.cost
    big = sorted(((gid, n, c) for gid, (n, c) in by.items() if c / total >= EXT_MIN_SHARE), key=lambda x: -x[2])[:EXT_CHECK_GROUPS]
    if info is not None:
        info["placeOnly"] = bool(big) and all(gid in place_groups for gid, _, _ in big)
    big = [b for b in big if b[0] not in place_groups]
    none, thin = [], []
    no_promo: list[str] = []
    missing: dict[str, list[str]] = {}
    added: dict[str, dict] = {}
    dated = [0, 0]
    seen: dict[str, int] = {}
    for gid, name, cost in big:
        try:
            exts = api.ad_extensions(cid, gid)
        except Exception:  # noqa: BLE001, 확인 못 한 그룹은 말하지 않음
            continue
        kinds = {str(e.get("type", "")).upper() for e in exts if isinstance(e, dict) and str(e.get("status", "")).upper() != "DELETED"
                 and not review_block(e)}       # 검수에서 반려된 것은 나가지 않으니 '있음'이 아님
        (none if not kinds else thin if len(kinds) == 1 else []).append((name, cost))
        for k in kinds or {"없음"}:
            seen[k] = seen.get(k, 0) + 1
        if not kinds & {"DESCRIPTION", "PROMOTION"}:   # 파워링크 홍보문구 = DESCRIPTION, 쇼핑검색 = PROMOTION.      # 홍보문구 초안(AI)은 이미 홍보문구가 있는 그룹엔 만들지 않음 (홈페이지가 매주 헛시도하지 않게)
            no_promo.append(name)
        # 글자로 된 확장소재를 언제 달았는지 (등록 전후 클릭률 비교용). 끈 것 · 반려된 것은 뺌
        days: dict[str, str] = {}
        for e in exts:
            if not isinstance(e, dict):
                continue
            day = _kst_day(e.get("regTm"))
            dated[0] += bool(day)
            dated[1] += 1
            k = EXT_TEXT_KINDS.get(str(e.get("type", "")).upper())
            if k and day and not e.get("userLock") and not review_block(e) and str(e.get("status", "")).upper() != "DELETED":
                days[k] = min(day, days.get(k, day))
        added[gid] = {"name": name, "days": days}
        lack = (["promo"] if not kinds & {"DESCRIPTION", "PROMOTION"} else []) + [f for t, f in (("HEADLINE", "titles"), ("DESCRIPTION_EXTRA", "extras")) if t not in kinds]
        if lack:
            missing[name] = lack
    out = []
    if info is not None:
        info["noPromo"] = no_promo
        info["added"] = added
        info["missing"] = missing       # {그룹 이름: 빠진 종류} (광고비 큰 순), AI 초안을 쓸 대상
        info["profile"] = f"큰 광고그룹 {len(big)}곳 · 등록일 읽음 {dated[0]}/{dated[1]} · 홍보문구 없는 곳 {len(no_promo)}곳 · " + " · ".join(f"{k} {n}" for k, n in sorted(seen.items(), key=lambda t: -t[1]))
    if none:
        out.append({"type": "structure", "title": f"확장소재가 하나도 없는 광고그룹 {len(none)}개",
                    "detail": "광고비가 큰 그룹인데 이미지 · 서브링크 · 가격 · 홍보문구 같은 확장소재가 없습니다. 붙이면 광고가 크게 보여 "
                              "같은 순위에서도 더 많이 눌리고, 네이버 품질 점수에도 도움이 됩니다. 예) "
                              + ", ".join(n for n, _ in none[:5])})
    if thin:
        out.append({"type": "structure", "title": f"확장소재가 한 종류뿐인 광고그룹 {len(thin)}개",
                    "detail": "2~3종류(예: 파워링크 이미지 + 서브링크 + 홍보문구)를 함께 쓰면 노출 면적이 커집니다. 예) "
                              + ", ".join(n for n, _ in thin[:5])})
    return out


def brand_name(name: str) -> str:
    """고객 이름이 실제 상호인지. 표시 이름을 따로 정하지 않은 고객은 네이버 로그인 아이디(예: abc0512)가 이름 자리에 들어와 있음,
    그걸 업체명으로 착각해 '업체명 키워드가 없다'고 하거나 AI 에 상호로 넘기지 않게, 아이디처럼 생긴 이름은 비움."""
    import re as _re
    n = str(name or "").strip()
    if not n:
        return ""
    # 회사 형태 표기는 상호가 아님, '(주)가나' · '주식회사 가나' → '가나'
    n = _re.sub(r"\(주\)|㈜|주식회사|유한회사|\(유\)", " ", n).strip()
    if not n:
        return ""
    if not n.isascii():
        # 콘솔에서 같은 업체를 구분하려 붙인 번호('가나상사2' · '가나상사 (2)')는 상호가 아님, 떼고 봄
        n = _re.sub(r"\s*[\(\[]?\d{1,2}[\)\]]?$", "", n).strip() or n
    ascii_id = all(ord(ch) < 128 for ch in n) and " " not in n
    if ascii_id and (any(ch.isdigit() for ch in n) or "_" in n or "." in n or "@" in n or n == n.lower()):
        return ""
    return n


BRAND_SUFFIXES = ("공식스토어", "스마트스토어", "쇼핑몰", "스토어", "공식", "샵", "몰", "점", "본점")


def brand_audit(items: list[Item], brand: str, seen: str | None = None, site: str = "") -> list[dict]:
    """업체명(브랜드) 키워드가 없으면, 경쟁사가 내 이름으로 광고해 손님을 가져갈 수 있음. 브랜드 키워드는 싸고 전환이 좋음.
    seen: 캠페인 · 광고그룹 이름과 광고 문구. 거기 없는 이름이면 실제 광고하는 상호가 다를 수 있음 (12-26 한 고객: 등록된 이름과 다른 브랜드를 광고).
    site: 광고 페이지 제목에 적힌 상호 (place.site_name)."""
    b = "".join(ch for ch in str(brand or "").lower() if ch.isalnum())
    if len(b) < 2 or b.isdigit():
        return []
    # 표시 이름에 붙는 꼬리말(샵 · 몰 · 스토어 · 공식 …)은 떼고 봄, '유어팀 텀블러샵' 이면 '유어팀텀블러' 가 들어간 키워드로 충분
    core = b
    for suf in BRAND_SUFFIXES:
        if core.endswith(suf) and len(core) - len(suf) >= 2:
            core = core[: -len(suf)]
            break
    first = "".join(ch for ch in str(brand).split()[0].lower() if ch.isalnum()) if str(brand).split() else ""
    kws = [it for it in items if it.level == "keyword"]
    names = [it.name.replace(" ", "").lower() for it in kws]
    # '부평 가나래쉬'처럼 첫 낱말이 지역 · 업종이면 '부평속눈썹'도 업체명으로 보여 놓침: 키워드 절반 이상이 그 말로 시작하면 상호로 보지 않음
    heads = sum(1 for n in names if first and n.startswith(first))
    own = len(first) >= 2 and not (first != b and heads >= 5 and heads * 2 >= len(names))
    if not kws or any(b in n or core in n or (own and n.startswith(first)) for n in names):
        return []
    ads = None if seen is None else "".join(ch for ch in seen.lower() if ch.isalnum())
    other = ads is not None and core not in ads and not (len(first) >= 2 and first in ads)
    if other and site and site != brand:          # 등록된 이름은 광고 어디에도 없고 광고 페이지에는 다른 상호가 있음 → 손님이 아는 그 이름으로 봄
        return brand_audit(items, site)
    return [{"type": "structure", "title": "업체명 키워드가 등록돼 있지 않음", "brand": "" if other else brand,      # 실제 상호가 확실할 때만 (버튼으로 등록할 말)
             "detail": f"'{brand}' 처럼 업체명을 검색한 손님은 이미 사려는 사람입니다. 업체명 키워드가 없으면 경쟁사가 그 검색에 "
                       "광고를 띄워 손님을 가져갈 수 있습니다. 업체명 · 상호 · 대표 상품명 키워드를 낮은 입찰가로 등록하는 것을 추천합니다."
                       + (f" 광고 문구와 캠페인 이름에 '{brand}'이(가) 보이지 않습니다. 광고하는 상호가 다르면 그 이름의 키워드가 있는지 확인해 주세요." if other else "")}]


def review_block(obj: dict) -> str:
    """네이버 검수에서 막혀 노출되지 않는 키워드·소재인지. 사용자가 직접 끈 것(userLock)은 빼고 봅니다.
    필드 이름·값은 네이버가 바꿀 수 있어 글자가 들어 있는지만 넓게 봅니다. 네이버 문서: AD_DISAPPROVED = 소재 보류 · 반려,
    KEYWORD_DISAPPROVED = 키워드 보류 (12-24: 'REJECT'만 찾아 실제 고객의 반려 광고를 하나도 못 알렸음)."""
    if obj.get("userLock"):
        return ""
    s = " ".join(str(obj.get(k, "")) for k in ("inspectStatus", "statusReason")).upper()
    return "검수 보류" if any(w in s for w in ("REJECT", "AD_DISAPPROVED", "KEYWORD_DISAPPROVED", "AD_EXTENSION_DISAPPROVED")) else ""


OFF_LIST_MAX = 100        # 목록이 아주 긴 계정에서도 리포트가 무거워지지 않게


def _short(names: list[str], n: int, size: int = 20) -> str:
    """같은 이름은 한 번만, 긴 이름은 잘랐다는 표시(…)를 붙여 보기로."""
    clean = dict.fromkeys(" ".join(str(x).split()) for x in names)
    return ", ".join(x if len(x) <= size else x[:size].rstrip(" ,") + "…" for x in [c for c in clean if c][:n])


def off_ads(blocked: list[dict], unlinked: list[str]) -> dict:
    """나가지 않는 광고 전체 목록 (제안 글에는 보기 몇 개만 있어, 고객이 하나씩 찾아 고칠 수 없었음)."""
    out: dict = {}
    for key, rows in (("review", [{"kind": b["kind"], "name": "" if b["kind"] == "ad" else b["name"], "adgroup": b["adgroup"]} for b in blocked]),
                      ("unlinked", [{"kind": "product", "name": n} for n in unlinked])):
        seen: dict = {}
        for r in rows:
            k = (r["kind"], r["name"], r.get("adgroup", ""))
            if k in seen:
                seen[k]["n"] = seen[k].get("n", 1) + 1
            else:
                seen[k] = dict(r)
        if rows:
            out[key] = {"total": len(rows), "items": list(seen.values())[:OFF_LIST_MAX]}
    return out


def review_audit(blocked: list[dict]) -> list[dict]:
    """검수 보류로 광고가 안 나가는 키워드·소재. 광고비가 0이라 다른 점검에는 안 잡히는 사각지대."""
    if not blocked:
        return []
    kws = [b for b in blocked if b["kind"] == "keyword"]
    ads = [b for b in blocked if b["kind"] == "ad"]
    goods = [b for b in blocked if b["kind"] == "product"]
    parts = []
    if goods:
        parts.append(f"쇼핑 상품 {len(goods)}개 (예: {_short([b['name'] for b in goods], 3)})")
    if kws:
        parts.append(f"키워드 {len(kws)}개 (예: {', '.join(b['name'] for b in kws[:5])})")
    if ads:
        parts.append(f"광고 문구 {len(ads)}개 (광고그룹: {', '.join(sorted({b['adgroup'] for b in ads})[:5])})")
    return [{"type": "structure", "title": f"네이버 검수에서 막혀 노출되지 않는 항목 {len(blocked)}개",
             "detail": " · ".join(parts) + ". 등록은 돼 있지만 광고가 나가지 않습니다. 네이버 광고 관리 화면에서 "
                       "'검수 보류' 사유를 확인하고 문구나 연결 페이지를 고친 뒤 다시 검수를 요청하세요."}]


def unlinked_audit(goods: list[str]) -> list[dict]:
    """쇼핑 상품 연동이 끊긴 광고 (AD_ABNORMAL_INTERLOCK, 네이버 답변: 품절 상품도 포함)."""
    if not goods:
        return []
    return [{"type": "structure", "title": f"품절이거나 상품 연결이 끊겨 쉬는 쇼핑 광고 {len(goods)}개",
             "detail": f"예) {_short(goods, 3)}. 네이버 쇼핑에서 품절이거나 상품 정보 연결이 끊기면 광고가 나가지 않습니다. "
                       "다시 팔 상품이면 재고와 상품 상태를 확인하고, 안 팔 상품이면 광고를 꺼서 정리하세요."}]


COMP_MIN_CLK = 20         # 두 기간 모두 클릭이 이 이상인 키워드만 (우연한 흔들림 제외)
COMP_CPC_UP = 1.15        # 클릭당 비용이 15% 넘게 오르고
COMP_RANK_DROP = 1.0      # 평균 순위가 1칸 넘게 밀렸으면 '경쟁이 세짐'


def competition_alert(items: list[Item]) -> list[dict]:
    """경쟁사가 들어왔거나 입찰가를 올린 키워드: 클릭당 비용은 올랐는데 순위는 밀림.
    (내가 입찰가를 내리면 비용도 내려가고, 올리면 순위가 오르므로 '비용↑ + 순위↓'는 내 조정으로는 잘 안 생김)"""
    hit = []
    for it in items:
        e = it.extra
        h_clk, h_cost, h_rank = e.get("histClk") or 0, e.get("histCost") or 0, e.get("histRank") or 0
        if it.level != "keyword" or it.clk < COMP_MIN_CLK or h_clk < COMP_MIN_CLK or not (it.rank and h_rank):
            continue
        cpc, h_cpc = it.cost / it.clk, h_cost / h_clk
        if h_cpc > 0 and cpc >= h_cpc * COMP_CPC_UP and it.rank - h_rank > COMP_RANK_DROP:
            hit.append((it, cpc / h_cpc, h_rank))
    if not hit:
        return []
    hit.sort(key=lambda x: -x[0].cost)
    ex = ", ".join(f"'{it.name}' {h:.1f}위→{it.rank:.1f}위 (클릭당 +{(r - 1) * 100:.0f}%)" for it, r, h in hit[:3])
    good = sum(1 for it, _, _ in hit if it.verdict in ("증액", "유지"))
    return [{"type": "competition", "title": f"경쟁이 세진 키워드 {len(hit)}개",
             "detail": f"클릭당 비용은 올랐는데 순위는 밀렸습니다, 경쟁사가 새로 들어왔거나 입찰가를 올린 신호입니다. 예) {ex}. "
                       + (f"그중 {good}개는 아직 이익이 나니 순위를 지킬 가치가 있습니다(입찰가는 매주 이익 기준으로 자동 조정). " if good else "")
                       + "이익이 안 나는 키워드는 무리해서 따라가지 마세요."}]


SILENT_MIN = 5            # 노출 0 키워드가 이만큼 넘을 때만 알림 (한두 개는 흔함)


def silent_audit(silent: list[Item]) -> list[dict]:
    """4주 동안 켜져 있는데 한 번도 노출되지 않은 키워드. 검색하는 사람이 거의 없거나, 입찰가가 최소 노출선 아래.
    광고비는 0이라 손해는 없지만 계정이 지저분해지고, 놓친 기회(입찰가가 너무 낮은 좋은 키워드)일 수 있음."""
    if len(silent) < SILENT_MIN:
        return []
    groups = sorted({it.adgroup for it in silent})
    return [{"type": "structure", "title": f"4주 동안 한 번도 노출되지 않은 키워드 {len(silent)}개",
             "detail": f"예) {', '.join(it.name for it in silent[:5])} (광고그룹: {', '.join(groups[:3])}). "
                       "검색하는 사람이 거의 없거나 입찰가가 최소 노출선보다 낮은 경우입니다. 꼭 필요한 말이면 입찰가를 확인하고, "
                       "아니면 정리하세요, 키워드가 적고 깔끔해야 문구가 키워드와 잘 맞아 품질 점수도 오릅니다."}]


def structure_audit(items: list[Item], text_ads: list[dict], campaigns: list[dict]) -> list[dict]:
    """성과 숫자와 별개로 계정 '짜임새'의 흔한 문제. 실제 계정에서 자주 보이고 고치기 쉬운 것만."""
    out = []
    # 1) 같은 키워드가 여러 광고그룹에, 내 광고끼리 경매에서 겹침 (네이버는 그중 하나만 노출)
    by_kw: dict[str, list[Item]] = {}
    for it in items:
        if it.level == "keyword" and it.cost > 0:
            by_kw.setdefault(it.name.replace(" ", "").lower(), []).append(it)
    dups = sorted([v for v in by_kw.values() if len({i.adgroup_id or i.adgroup for i in v}) >= 2],
                  key=lambda v: -sum(i.cost for i in v))
    if dups:
        ex = ", ".join(f"'{v[0].name}'({len(v)}곳)" for v in dups[:5])
        out.append({"type": "structure", "title": f"같은 키워드가 여러 광고그룹에 {len(dups)}개",
                    "detail": f"예) {ex}. 네이버는 같은 검색에 내 광고를 하나만 보여주므로, 의도한 게 아니면 성과 좋은 한 곳에만 "
                              "두세요. 그래야 판단과 입찰가 조정이 한 곳에 모입니다."})
    # 2) 문구가 하나뿐인 광고그룹, 어떤 문구가 더 잘 눌리는지 비교할 수 없음
    ads_by: dict[str, list[dict]] = {}
    for a in text_ads or []:
        ads_by.setdefault(a.get("adgroupId") or a.get("adgroup", ""), []).append(a)
    single = [v[0] for v in ads_by.values() if len(v) == 1 and v[0].get("imp", 0) >= SINGLE_AD_MIN_IMP]
    if single:
        out.append({"type": "structure", "title": f"광고 문구가 하나뿐인 광고그룹 {len(single)}개",
                    "detail": "문구를 2~3개 두면 매일 리포트가 더 잘 눌리는 문구를 골라 드립니다 (클릭률이 오르면 같은 순위도 싸집니다). 예) "
                              + ", ".join(sorted({a.get("adgroup", "") for a in single})[:5])})
    # 3) 하루 예산이 없는 캠페인, 클릭 단가가 갑자기 오르면 하루에 많이 나갈 수 있음
    open_ = [c for c in campaigns or [] if str(c.get("status", "")).upper() not in ("DELETED", "PAUSED")
             and not c.get("useDailyBudget") and not c.get("userLock")]
    if open_:
        out.append({"type": "structure", "title": f"하루 예산이 없는 캠페인 {len(open_)}개",
                    "detail": "예산 한도가 없으면 경쟁이 심한 날 광고비가 크게 나갈 수 있습니다. 평소 하루 광고비의 1.5배 정도로 "
                              "한도를 두는 것을 추천합니다. 예) " + ", ".join(str(c.get("name", "")) for c in open_[:5])})
    # 4) 키워드가 너무 많은 광고그룹, 문구가 키워드와 안 맞아 품질 점수가 떨어지기 쉬움
    per_group: dict[str, list[Item]] = {}
    for it in items:
        if it.level == "keyword":
            per_group.setdefault(it.adgroup_id or it.adgroup, []).append(it)
    big = [v for v in per_group.values() if len(v) > BIG_GROUP]
    if big:
        out.append({"type": "structure", "title": f"키워드가 {BIG_GROUP}개 넘는 광고그룹 {len(big)}개",
                    "detail": "한 그룹에 키워드가 많으면 광고 문구가 검색어와 덜 맞아 품질 점수가 떨어지기 쉽습니다. 뜻이 비슷한 "
                              "키워드끼리 20~50개 정도로 나누는 것을 추천합니다. 예) " + ", ".join(v[0].adgroup for v in big[:5])})
    # 5) 뜻이 다른 키워드가 섞인 광고그룹, 구체적인 쪼개기 안 (묶음 · 키워드 · 광고비)
    splits = []
    for v in per_group.values():
        sp = split_plan(v)
        if sp:
            splits.append(sp)
    splits.sort(key=lambda x: -x["cost"])
    if splits:
        out.append({"type": "structure", "title": f"뜻이 다른 키워드가 섞인 광고그룹 {len(splits)}개",
                    "detail": " / ".join(x["text"] for x in splits[:3])
                              + ", 묶음마다 광고그룹을 따로 만들고, 제목에 그 묶음의 핵심어를 넣으세요. "
                                "검색어와 문구가 맞으면 더 잘 눌리고 네이버 품질 점수에도 도움이 됩니다.",
                    "splits": splits[:5]})
    return out


SPLIT_MIN_KW = 6           # 이보다 키워드가 적은 그룹은 나누지 않음
SPLIT_SIM = 0.25           # 글자쌍이 이만큼 겹치면 같은 뜻 묶음
SPLIT_SHARE = 0.2          # 묶음마다 그룹 광고비의 이 비율 이상일 때만 (작은 곁가지로 쪼개지 않게)


def _bg(t: str) -> set[str]:
    t = t.replace(" ", "").lower()
    return {t[i:i + 2] for i in range(len(t) - 1)} or {t}


def split_plan(kws: list[Item]) -> dict | None:
    """광고비 큰 키워드부터 글자쌍(바이그램) 겹침으로 뜻 묶음을 만듦. 묶음이 둘 이상이고 저마다 광고비 20% 이상이면 나누기 안."""
    xs = [k for k in sorted(kws, key=lambda i: -i.cost) if k.cost > 0]
    if len(xs) < SPLIT_MIN_KW:
        return None
    total = sum(k.cost for k in xs)
    clusters: list[dict] = []
    for k in xs:
        b = _bg(k.name)
        best = max(clusters, key=lambda c: len(b & c["bg"]) / len(b | c["bg"]), default=None)
        if best and len(b & best["bg"]) / len(b | best["bg"]) >= SPLIT_SIM:
            best["kws"].append(k)
            best["bg"] |= b
        else:
            clusters.append({"kws": [k], "bg": set(b)})
    big = [c for c in clusters if len(c["kws"]) >= 2 and sum(k.cost for k in c["kws"]) / total >= SPLIT_SHARE]
    if len(big) < 2:
        return None
    parts = [{"keywords": [k.name for k in c["kws"][:6]], "cost": round(sum(k.cost for k in c["kws"]))} for c in big[:4]]
    text = f"'{xs[0].adgroup}' → " + " ".join(f"{'①②③④'[i]} {'·'.join(p['keywords'][:4])} (광고비 {won(p['cost'])})" for i, p in enumerate(parts))
    return {"adgroup": xs[0].adgroup, "adgroupId": xs[0].adgroup_id, "cost": round(total), "parts": parts, "text": text}

