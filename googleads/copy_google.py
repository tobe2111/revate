"""구글 광고 문구 제안: 약한 광고그룹에 새 반응형 검색 광고(제목 · 설명)를 '승인 대기 제안'으로.

어디에 내나 (광고비 큰 순으로 한 번에 COPY_MAX_GROUPS 곳까지)
  - 이번에 '광고 문구 끔'을 제안한 광고그룹: 끄는 문구 자리를 채울 새 문구
  - 켜진 문구가 하나뿐인 광고그룹: 견줄 대상이 없어 더 나은 문구를 못 찾음
  - 클릭률이 계정 평균의 CTR_WEAK 배 아래인 광고그룹: 검색한 사람이 눌러 보고 싶은 말이 아님
무엇을: AI 가 그 광고그룹의 키워드 · 잘 팔린 검색어 · 지금 문구를 보고 다른 각도의 제목 8~12개 · 설명 3~4개.
  지금 문구와 같은 줄은 빼고, 글자 폭(제목 30칸 · 설명 90칸, 한글 2칸)을 넘는 줄은 자르지 않고 버림.
  AI 가 없으면 내지 않음 (정해진 틀로 찍은 문구는 지금 문구보다 나을 근거가 없음).
구글에 만드는 것은 운영사가 승인한 뒤에만, 홈페이지가 만들고 되돌리기는 그 광고를 지움.
"""

from __future__ import annotations

import json

from setup_google import DESC_W, HEADLINE_W, width

COPY_MAX_GROUPS = 3
COPY_MIN_IMP = 1000       # 판단에 쓸 노출이 이만큼은
CTR_WEAK = 0.6
MAX_RSA = 3               # 구글: 광고그룹 하나에 켜진 반응형 검색 광고 3개까지

COPY_SYSTEM = """당신은 구글 검색 광고 카피라이터입니다. 한 광고그룹의 새 반응형 검색 광고 문구를 씁니다.
- 지금 문구와 다른 각도(혜택 · 신뢰 · 행동 유도 · 지역 · 상황)로, 검색한 사람이 찾는 말(키워드 · 검색어)을 자연스럽게 넣습니다.
- 받은 정보에 없는 사실(가격 · 할인율 · 수상 · 1위 · 최고 · 무료 · 당일 배송 같은 약속)은 쓰지 않습니다.
- 제목은 한글 기준 15자 안쪽, 설명은 45자 안쪽. 느낌표 · 이모지 · 특수문자 반복 금지.
- 제목 8~12개, 설명 3~4개. 서로 겹치지 않게."""
COPY_SCHEMA = {"type": "object", "properties": {
    "headlines": {"type": "array", "items": {"type": "string"}},
    "descriptions": {"type": "array", "items": {"type": "string"}},
    "angle": {"type": "string"}}, "required": ["headlines", "descriptions", "angle"], "additionalProperties": False}


def _ask(system: str, user: str, schema: dict):
    from ai import _ask_json
    return _ask_json(system, user, schema)


def candidates(ads: list[dict], proposals: list[dict]) -> list[dict]:
    """새 문구를 낼 광고그룹. [{adgroupId, campaignId, adgroup, campaign, why, on, finalUrl, cost}]"""
    rsa = [a for a in ads or [] if a.get("rsa", True)]
    on_all = [a for a in rsa if a.get("status") == "ENABLED"]
    imp = sum(a.get("imp", 0) for a in on_all)
    acct_ctr = sum(a.get("clk", 0) for a in on_all) / imp if imp else 0
    pausing = {p["target"].get("adgroupId") for p in proposals or [] if p.get("op") == "ad_pause"}
    by_g: dict[str, list[dict]] = {}
    for a in on_all:
        by_g.setdefault(a["adgroupId"], []).append(a)
    out = []
    for gid, on in by_g.items():
        g_imp = sum(a.get("imp", 0) for a in on)
        g_ctr = sum(a.get("clk", 0) for a in on) / g_imp if g_imp else 0
        url = next((a["finalUrl"] for a in on if a.get("finalUrl")), "")
        if not url:
            continue
        if gid in pausing:
            why = "이번에 끄자고 한 문구 자리를 채울 새 문구"
        elif len(on) >= MAX_RSA:
            continue
        elif g_imp < COPY_MIN_IMP:
            continue
        elif len(on) == 1:
            why = f"켜진 문구가 하나뿐이라 더 나은 문구를 견줘 볼 수 없음 (노출 {round(g_imp):,}번)"
        elif acct_ctr and g_ctr < acct_ctr * CTR_WEAK:
            why = f"클릭률 {g_ctr * 100:.1f}%, 계정 평균 {acct_ctr * 100:.1f}%의 {CTR_WEAK:.0%} 아래"
        else:
            continue
        out.append({"adgroupId": gid, "campaignId": on[0]["campaignId"], "adgroup": on[0].get("adgroup", ""),
                    "campaign": on[0].get("campaign", ""), "why": why, "on": on, "finalUrl": url,
                    "cost": sum(a.get("cost", 0) for a in on)})
    return sorted(out, key=lambda c: -c["cost"])[:COPY_MAX_GROUPS]


def _keep(items, limit: int, avoid: set[str], n: int) -> list[str]:
    out = []
    for x in items or []:
        t = " ".join(str(x).split())
        if not t or width(t) > limit or t in avoid or t in out or "!" in t:
            continue
        out.append(t)
    return out[:n]


def suggest(rep: dict, ads: list[dict], keywords: list[dict], terms: list[dict], ask=_ask) -> list[dict]:
    """add_ad 제안 목록 (리포트 proposals 와 같은 모양)."""
    out = []
    for c in candidates(ads, rep.get("proposals")):
        gid = c["adgroupId"]
        kws = sorted((k for k in keywords or [] if k.get("adgroupId") == gid and k.get("status") == "ENABLED"), key=lambda k: -k.get("clk", 0))[:10]
        sold = sorted((t for t in terms or [] if t.get("adgroupId") == gid and t.get("conv", 0) > 0), key=lambda t: -t.get("sales", 0))[:8]
        heads_now = sorted({h for a in c["on"] for h in a.get("headlines", [])})
        descs_now = sorted({d for a in c["on"] for d in a.get("descriptions", [])})
        best = max(c["on"], key=lambda a: (a.get("sales", 0), a.get("clk", 0)))
        try:
            data = ask(COPY_SYSTEM, json.dumps({
                "캠페인": c["campaign"], "광고그룹": c["adgroup"], "왜": c["why"], "홈페이지": c["finalUrl"],
                "키워드(클릭 많은 순)": [k.get("text", "") for k in kws], "잘 팔린 검색어": [t.get("term", "") for t in sold],
                "지금 제목": heads_now[:20], "지금 설명": descs_now[:8], "가장 잘 되는 문구의 제목": best.get("headlines", [])[:5],
            }, ensure_ascii=False), COPY_SCHEMA)
        except Exception:      # noqa: BLE001, 문구 제안은 없어도 리포트는 냄
            data = None
        if not data:
            continue
        heads = _keep(data.get("headlines"), HEADLINE_W, set(heads_now), 15)
        descs = _keep(data.get("descriptions"), DESC_W, set(descs_now), 4)
        if len(heads) < 3 or len(descs) < 2:
            continue
        out.append({"id": f"addad:{gid}", "op": "add_ad", "label": "새 광고 문구 추가", "unit": "text", "level": "ad",
                    "name": f"{c['adgroup']} · 새 문구", "campaign": c["campaign"], "adgroup": c["adgroup"],
                    "target": {"campaignId": c["campaignId"], "adgroupId": gid, "headlines": heads, "descriptions": descs, "finalUrl": c["finalUrl"]},
                    "before": "", "after": " / ".join(heads[:3]),
                    "reason": f"{c['why']}. {str(data.get('angle', '')).strip()[:80]}".strip(". ") + ". 새 문구는 기존 문구와 함께 돌고, 구글이 잘 되는 조합에 노출을 몰아줌",
                    "perDayCost": 0, "verdict": ""})
    return out
