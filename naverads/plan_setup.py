"""세팅안 — 새로 맡은 업체(또는 다시 짜려는 계정)의 파워링크를 처음부터 설계.

입력(운영사가 고객 설정에 적음): 업종 · 지역 · 홈페이지(선택) · 하루 예산(선택).
1) 네이버 키워드 도구로 연관 키워드와 월간 검색수를 모음 (힌트 = 업종 낱말 · 지역+업종)
2) 업종 · 지역 낱말이 들어간 것만, 검색수 적은 것은 빼고, 이미 계정에 있는 것도 뺌
3) AI 가 주제별 광고그룹으로 묶고 그룹마다 제목 · 설명 문구 (없으면 '지역 / 일반'으로 단순히 나눔)
4) 3위 예상 입찰가(모바일)로 키워드마다 시작 입찰가와 예상 하루 광고비
성과를 위한 원칙: 검색 의도가 뚜렷한 '지역+업종' 키워드를 먼저(매장형), 검색수만 큰 넓은 말은 낮은 입찰로,
하루 예산 안에 들도록 입찰가를 줄여 맞춤. 네이버에 만드는 것은 운영사가 승인한 뒤에만.
"""

from __future__ import annotations

import json
import re

from naver_api import to_num

MIN_MONTHLY = 30          # 한 달 검색수가 이보다 적으면 뺌
MAX_KEYWORDS = 120
EST_CTR = 0.02            # 예상 클릭률 (보수적으로)
START_POSITION = 3        # 시작 목표 순위 — 1위 싸움은 비싸고, 3위 안팎이 클릭당 효율이 좋음
BID_MIN, BID_MAX = 70, 3000


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[\s,·/]+", str(text or "")) if len(t) >= 2]


def collect_keywords(api, cid: str, business: str, region: str, existing: set[str]) -> list[dict]:
    biz, reg = _tokens(business), _tokens(region)
    hints = list(dict.fromkeys(biz + [r + b for r in reg for b in biz]))[:15]
    rows: dict[str, dict] = {}
    for i in range(0, len(hints), 5):
        for r in api.related_keywords(cid, hints[i:i + 5]) or []:
            k = str(r.get("relKeyword", "")).replace(" ", "")
            if not k or k.lower() in existing or k in rows:
                continue
            pc, mo = to_num(r.get("monthlyPcQcCnt")), to_num(r.get("monthlyMobileQcCnt"))   # '< 10' 은 0
            rows[k] = {"keyword": k, "monthly": int(pc + mo), "comp": str(r.get("compIdx", ""))}
    words = [w.lower() for w in biz + reg]
    picked = [r for r in rows.values() if r["monthly"] >= MIN_MONTHLY and any(w in r["keyword"].lower() for w in words)]
    for r in picked:
        r["local"] = any(w.lower() in r["keyword"].lower() for w in reg)
    picked.sort(key=lambda r: (not r["local"], -r["monthly"]))
    return picked[:MAX_KEYWORDS]


PLAN_SYSTEM = """당신은 네이버 파워링크 세팅 전문가입니다. 받은 키워드만으로 광고그룹을 설계합니다.
- 검색 의도가 같은 키워드끼리 한 그룹 (그룹당 5~25개). 지역+업종 키워드는 지역끼리 묶습니다.
- 그룹마다 제목 15자 이하, 설명 45자 이하. 업종 · 지역 정보에 있는 사실만 씁니다 (할인 · 1위 · 무료 같은 주장 금지).
- 마크다운 기호를 쓰지 않습니다. 받은 키워드 글자를 바꾸지 않습니다."""
PLAN_SCHEMA = {"type": "object", "properties": {"groups": {"type": "array", "items": {"type": "object", "properties": {
    "name": {"type": "string"}, "keywords": {"type": "array", "items": {"type": "string"}},
    "headline": {"type": "string"}, "description": {"type": "string"}},
    "required": ["name", "keywords", "headline", "description"], "additionalProperties": False}}},
    "required": ["groups"], "additionalProperties": False}


def group_keywords(kws: list[dict], business: str, region: str) -> list[dict]:
    from ai import _ask_json, plain_text
    known = {k["keyword"] for k in kws}
    data = _ask_json(PLAN_SYSTEM, json.dumps({"업종": business, "지역": region,
                                              "키워드": [{"k": k["keyword"], "월검색": k["monthly"]} for k in kws]}, ensure_ascii=False),
                     PLAN_SCHEMA)
    groups, used = [], set()
    for g in (data or {}).get("groups", []):
        ks = [k for k in g.get("keywords", []) if k in known and k not in used]
        if not ks:
            continue
        used.update(ks)
        groups.append({"name": plain_text(str(g.get("name", "")))[:30] or "그룹", "keywords": ks,
                       "headline": plain_text(str(g.get("headline", "")))[:15], "description": plain_text(str(g.get("description", "")))[:45]})
    rest = [k["keyword"] for k in kws if k["keyword"] not in used]
    if rest:       # AI 가 없거나 빠뜨린 키워드 — 지역 / 일반으로 단순히
        loc = [k for k in rest if any(k == x["keyword"] and x["local"] for x in kws)]
        gen = [k for k in rest if k not in loc]
        for name, ks in (("지역 키워드", loc), ("일반 키워드", gen)):
            if ks:
                groups.append({"name": name, "keywords": ks, "headline": "", "description": ""})
    return groups


def build_setup_draft(api, cid: str, brief: dict, existing: set[str]) -> dict | None:
    business, region = str(brief.get("business", "")).strip(), str(brief.get("region", "")).strip()
    if not business:
        return None
    kws = collect_keywords(api, cid, business, region, existing)
    if not kws:
        return {"brief": brief, "groups": [], "note": "검색수가 있는 연관 키워드를 찾지 못했습니다. 업종을 더 일반적인 말로 적어 주세요."}
    bids = {}
    try:
        bids = api.position_bids_kw(cid, {k["keyword"]: START_POSITION for k in kws})
    except Exception:  # noqa: BLE001 — 예상 입찰가를 못 받아도 세팅안은 냄
        pass
    by = {k["keyword"]: k for k in kws}
    for k in kws:
        b = bids.get(k["keyword"]) or 0
        k["bid"] = int(min(BID_MAX, max(BID_MIN, round(b / 10) * 10))) if b else None
        k["estDaily"] = round(k["monthly"] / 30 * EST_CTR * (k["bid"] or 0) * 0.8)
    # 하루 예산이 있으면 그 안에 들도록 입찰가를 함께 낮춤 (지역 키워드는 덜 낮춤 — 전환 가능성이 높음)
    budget = to_num(brief.get("budget"))
    total = sum(k["estDaily"] for k in kws)
    if budget and total > budget:
        f = max(0.4, budget / total)
        for k in kws:
            if k["bid"]:
                k["bid"] = int(max(BID_MIN, round(k["bid"] * (min(1.0, f * 1.2) if k["local"] else f) / 10) * 10))
                k["estDaily"] = round(k["monthly"] / 30 * EST_CTR * k["bid"] * 0.8)
    groups = group_keywords(kws, business, region)
    for g in groups:
        g["keywords"] = [by[k] for k in g["keywords"] if k in by]
        g["estDaily"] = sum(k["estDaily"] for k in g["keywords"])
    return {"brief": brief, "groups": groups, "keywordCount": len(kws),
            "estDaily": sum(g["estDaily"] for g in groups), "position": START_POSITION,
            "note": "예상 광고비는 클릭률 2% · 3위 입찰가 기준의 어림값입니다. 승인 후 2주는 하루 예산 안에서 지켜보며 조정합니다."}
