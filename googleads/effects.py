"""적용 효과: 사람이 승인해 구글 광고에 반영한 변경이 실제로 도움이 됐는지, 바꾼 날 앞뒤를 같은 길이로 비교.

- 키워드 입찰가 · 끄기 → 그 키워드의 성과
- 예산 · 목표 광고 수익률 → 그 캠페인의 성과
- 제외 키워드 → 막은 검색어에 쓰던 돈 (그 캠페인 안에서)

비교는 '바꾸기 전 N일' 대 '바꾼 뒤 N일' (N = 바꾼 뒤 지난 날수, 최대 14일, 7일이 안 됐으면 아직 안 잼).
같은 길이라 합계를 그대로 견줄 수 있습니다.

계정 광고가 3일 넘게 통째로 멈춘 날(쉬는 기간 · 결제 문제)은 빼고, 광고가 나간 날끼리 견줍니다 (naverads/idle_days.py).

시장 보정: 같은 기간 '손대지 않은 나머지 계정'이 얼마나 오르내렸는지를 재서, 그만큼은 내 변경의 공 · 탓이
아니라고 봅니다. 예) 연말에 계정 전체 매출이 30% 올랐으면, 바꾼 캠페인도 바꾸기 전 매출 × 1.3 을 '그냥 뒀으면'
값으로 놓고 견줍니다. 나머지 계정이 너무 작거나 비율이 극단적이면 보정하지 않습니다.
"""
from __future__ import annotations

import datetime as dt
import sys
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1] / "naverads"))
from idle_days import halted_days, share, span  # noqa: E402

MIN_DAYS = 7
MAX_DAYS = 14
MAX_ACTIONS = 30
KEYWORD_OPS = ("bid_down", "bid_up", "pause")
NEG_OPS = ("negative", "negative_word")
MARKET_MIN_COST = 50_000      # 나머지 계정 광고비가 이보다 적으면 시장 보정을 하지 않음
MARKET_CLAMP = (0.5, 2.0)      # 보정 비율은 이 범위로 묶음
CAMPAIGN_OPS = ("budget_up", "budget_down", "troas_up", "troas_down")


def _digits(v) -> str:
    return "".join(ch for ch in str(v or "") if ch.isdigit())


def _q(text: str) -> str:
    """GAQL 문자열 안전하게: 작은따옴표 · 역슬래시를 막는다."""
    return str(text).replace("\\", "\\\\").replace("'", "\\'")


def windows(done_at: str, today: dt.date) -> tuple[str, str, str, str, int] | None:
    """(전 시작, 전 끝, 후 시작, 후 끝, 날수). 바꾼 날 자체는 반쯤 섞여 양쪽에서 뺀다."""
    try:
        done = dt.datetime.fromisoformat(str(done_at).replace("Z", "+00:00"))
    except ValueError:
        return None
    d = (done + dt.timedelta(hours=9)).date()          # 한국 날짜
    last = today - dt.timedelta(days=1)                # 어제까지 (오늘 치는 집계 중)
    n = min(MAX_DAYS, (last - d).days)
    if n < MIN_DAYS:
        return None
    return ((d - dt.timedelta(days=n)).isoformat(), (d - dt.timedelta(days=1)).isoformat(),
            (d + dt.timedelta(days=1)).isoformat(), (d + dt.timedelta(days=n)).isoformat(), n)


def _sum(api, cid: str, frm: str, where: str, since: str, until: str, purchase: bool) -> dict:
    base = f"FROM {frm} WHERE {where + ' AND ' if where else ''}segments.date BETWEEN '{since}' AND '{until}'"
    out = {"cost": 0.0, "clk": 0.0, "sales": 0.0, "conv": 0.0}
    for r in api.search(cid, f"SELECT metrics.cost_micros, metrics.clicks, metrics.conversions, metrics.conversions_value {base}"):
        m = r.get("metrics") or {}
        out["cost"] += float(m.get("costMicros") or 0) / 1_000_000
        out["clk"] += float(m.get("clicks") or 0)
        if not purchase:
            out["conv"] += float(m.get("conversions") or 0)
            out["sales"] += float(m.get("conversionsValue") or 0)
    if purchase:
        for r in api.search(cid, f"SELECT metrics.conversions, metrics.conversions_value {base} "
                                 "AND segments.conversion_action_category = 'PURCHASE'"):
            m = r.get("metrics") or {}
            out["conv"] += float(m.get("conversions") or 0)
            out["sales"] += float(m.get("conversionsValue") or 0)
    return out


def scope(action: dict) -> tuple[str, str] | None:
    """(FROM, WHERE) 또는 None."""
    op, t = action.get("op", ""), action.get("target") or {}
    camp = _digits(t.get("campaignId"))
    if op in KEYWORD_OPS:
        ag, cr = _digits(t.get("adgroupId")), _digits(t.get("criterionId"))
        if ag and cr:
            return "keyword_view", f"ad_group.id = {ag} AND ad_group_criterion.criterion_id = {cr}"
    elif op in CAMPAIGN_OPS and camp:
        return "campaign", f"campaign.id = {camp}"
    elif op in ("ad_pause", "add_ad") and _digits(t.get("adgroupId")):
        return "ad_group", f"ad_group.id = {_digits(t.get('adgroupId'))}"      # 문구 하나가 아니라 광고그룹 전체 이익으로 봄
    elif op in ("schedule_down", "device_down") and camp:
        return "campaign", f"campaign.id = {camp}"
    elif op == "budget_move" and camp and _digits(t.get("toCampaignId")):
        return "campaign", f"campaign.id IN ({camp}, {_digits(t.get('toCampaignId'))})"     # 두 캠페인 합쳐서 봄
    elif op == "add_keyword" and camp and str(t.get("text") or "").strip():
        return "search_term_view", f"campaign.id = {camp} AND search_term_view.search_term = '{_q(str(t['text']).strip())}'"
    elif op == "negative_word" and camp and str(t.get("text") or "").strip():
        return "search_term_view", f"campaign.id = {camp} AND search_term_view.search_term LIKE '%{_q(str(t['text']).strip()).replace("%", "").replace("_", "")}%'"
    elif op == "negative" and camp and str(t.get("text") or "").strip():
        return "search_term_view", f"campaign.id = {camp} AND search_term_view.search_term = '{_q(str(t['text']).strip())}'"
    return None


def profit(x: dict, s) -> float:
    cost = x["cost"] * (1.1 if s.vat else 1)
    return x["sales"] * (1 - s.organic / 100) * (1 - s.refund / 100) * (s.margin / 100) - cost


def judge(op: str, before: dict, after: dict, pb: float, pa: float) -> str:
    """좋아짐 · 나빠짐 · 비슷. 기준은 실제 이익. 제외 키워드는 막은 검색어에 쓰던 돈이 줄었는지."""
    if op in NEG_OPS:
        return "좋아짐" if after["cost"] < before["cost"] * 0.5 else "비슷"
    gap = pa - pb
    scale = max(abs(pb), before["cost"], 10000.0)
    if gap > scale * 0.1:
        return "좋아짐"
    if gap < -scale * 0.1:
        return "나빠짐"
    return "비슷"


def market(total_b: dict, total_a: dict, item_b: dict, item_a: dict) -> dict:
    """나머지 계정(전체 − 바꾼 곳)의 전 → 후 비율. 못 재면 1."""
    lo, hi = MARKET_CLAMP
    out = {"cost": 1.0, "sales": 1.0, "clk": 1.0, "used": False}
    rb = {k: total_b[k] - item_b[k] for k in ("cost", "sales", "clk")}
    ra = {k: total_a[k] - item_a[k] for k in ("cost", "sales", "clk")}
    if rb["cost"] < MARKET_MIN_COST or rb["sales"] <= 0 or rb["clk"] <= 0:
        return out
    for k in ("cost", "sales", "clk"):
        out[k] = round(min(hi, max(lo, ra[k] / rb[k])), 3)
    out["used"] = True
    return out


def measure(api, cid: str, actions: list[dict], s, today: dt.date, purchase: bool = True) -> list[dict]:
    out = []
    totals: dict[tuple, dict] = {}

    def total(a, b):
        if (a, b) not in totals:
            totals[(a, b)] = _sum(api, cid, "customer", "", a, b, purchase)
        return totals[(a, b)]
    sp = span([w for w in (windows(a.get("doneAt", ""), today) for a in actions[:MAX_ACTIONS]) if w])
    halted = halted_days({str(r["date"]): float(r["cost"]) for r in api.daily(cid, *sp)}, *sp) if sp else set()
    for a in actions[:MAX_ACTIONS]:
        w = windows(a.get("doneAt", ""), today)
        sc = scope(a)
        if not w or not sc:
            continue
        sh = share(halted, w)
        if sh is None:      # 쉰 날을 빼면 견줄 날이 모자람
            continue
        b0, b1, a0, a1, _ = w
        k0, n, skipped = sh
        before = {k: v * k0 for k, v in _sum(api, cid, sc[0], sc[1], b0, b1, purchase).items()}
        after = _sum(api, cid, sc[0], sc[1], a0, a1, purchase)
        mk = market({k: v * k0 for k, v in total(b0, b1).items()}, total(a0, a1), before, after) if a.get("op") not in NEG_OPS else {"cost": 1.0, "sales": 1.0, "clk": 1.0, "used": False}
        base = {"cost": before["cost"] * mk["cost"], "sales": before["sales"] * mk["sales"], "clk": before["clk"] * mk["clk"],
                "conv": before["conv"] * mk["sales"]}
        pb, pa, p0 = profit(base, s), profit(after, s), profit(before, s)
        out.append({
            "actionId": a.get("id"), "op": a.get("op"), "label": a.get("label", ""), "name": a.get("name", ""),
            "from": a.get("before", ""), "to": a.get("after", ""), "doneAt": a.get("doneAt", ""), "days": n, **({"halted": skipped} if skipped else {}),
            "before": {k: round(v) for k, v in before.items()} | {"profit": round(p0)},
            "after": {k: round(v) for k, v in after.items()} | {"profit": round(pa)},
            "baseline": {k: round(v) for k, v in base.items()} | {"profit": round(pb)},     # 그냥 뒀으면 (시장 보정)
            "market": mk, "gain": round(pa - pb),
            "verdict": judge(a.get("op", ""), base if mk["used"] else before, after, pb, pa),
        })
    return out


def summarize(effects: list[dict]) -> dict:
    """화면 · 메일 맨 위 한 줄: 잰 변경 수, 좋아짐 수, 이익 차이 합(제외 키워드는 아낀 광고비)."""
    gain = sum(e.get("gain", e["after"]["profit"] - e["before"]["profit"]) for e in effects if e["op"] not in NEG_OPS)
    saved = sum(max(0, e["before"]["cost"] - e["after"]["cost"]) for e in effects if e["op"] in NEG_OPS)
    return {"measured": len(effects), "better": sum(1 for e in effects if e["verdict"] == "좋아짐"),
            "worse": sum(1 for e in effects if e["verdict"] == "나빠짐"), "profitGain": round(gain), "negSaved": round(saved)}
