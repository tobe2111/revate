"""구글 첫 세팅안: 새로 맡은 업체(또는 다시 짜려는 계정)의 구글 검색 광고를 처음부터 설계.

입력(운영사가 계정 설정에 적음): 업종 · 지역 · 홈페이지 · 하루 예산(선택).
1) 구글 키워드 도구로 연관 키워드 · 월간 검색수 · 1페이지 상단 입찰가를 모음 (씨앗 = 업종 낱말 · 지역+업종 · 홈페이지)
2) 업종 · 지역 낱말이 든 것만, 검색수 적은 것은 빼고, 이미 계정에 있는 것도 뺌
3) AI 가 주제별 광고그룹으로 묶고 그룹마다 반응형 검색 광고의 제목 · 설명 (AI 가 없으면 '지역 / 일반'과 정해진 문구)
4) 상단 입찰가 '낮음' 쪽에서 시작 입찰가, 하루 예산 안에 들도록 함께 낮춤
구글에 만드는 것은 운영사가 승인한 뒤에만, 그것도 '꺼진 상태'로 (홈페이지가 사람이 확인한 뒤 켬).
"""

from __future__ import annotations

import json
import re

MIN_MONTHLY = 20          # 한 달 검색수가 이보다 적으면 뺌
MAX_KEYWORDS = 100
EST_CTR = 0.03            # 예상 클릭률 (검색 광고 상단, 보수적으로)
BID_MIN, BID_MAX = 100, 5000
DEFAULT_BID = 500         # 키워드 도구가 입찰가를 주지 않을 때
HEADLINE_W, DESC_W = 30, 90       # 구글 글자 폭 (한글 · 한자 · 전각은 2칸)
HEADLINES, DESCS = 5, 2


def width(text: str) -> int:
    """구글 광고 글자 수 세는 법: 한글 같은 넓은 글자는 2칸."""
    return sum(2 if ord(ch) >= 0x1100 and not (0xFF61 <= ord(ch) <= 0xFFDC) else 1 for ch in str(text))


def fit(text: str, limit: int) -> str:
    out, w = "", 0
    for ch in re.sub(r"\s+", " ", str(text or "")).strip():
        cw = width(ch)
        if w + cw > limit:
            break
        out, w = out + ch, w + cw
    return out.strip()


def _tokens(text: str) -> list[str]:
    return [t for t in re.split(r"[\s,·/]+", str(text or "")) if len(t) >= 2]


def collect_keywords(api, cid: str, business: str, region: str, url: str, existing: set[str]) -> list[dict]:
    biz, reg = _tokens(business), _tokens(region)
    seeds = list(dict.fromkeys(biz + [f"{r} {b}" for r in reg for b in biz]))[:20]
    rows: dict[str, dict] = {}
    for r in api.keyword_ideas(cid, seeds, url) or []:
        k = re.sub(r"\s+", " ", r["keyword"]).strip()
        key = k.replace(" ", "").lower()
        if not k or key in existing or key in rows:
            continue
        rows[key] = {**r, "keyword": k}
    words = [w.lower() for w in biz + reg]
    picked = [r for r in rows.values() if r["monthly"] >= MIN_MONTHLY and any(w in r["keyword"].replace(" ", "").lower() for w in words)]
    for r in picked:
        r["local"] = any(w.lower() in r["keyword"].replace(" ", "").lower() for w in reg)
    picked.sort(key=lambda r: (not r["local"], -r["monthly"]))
    return picked[:MAX_KEYWORDS]


PLAN_SYSTEM = """당신은 구글 검색 광고 세팅 전문가입니다. 받은 키워드만으로 광고그룹을 설계합니다.
- 검색 의도가 같은 키워드끼리 한 그룹 (그룹당 3~20개). 지역+업종 키워드는 지역끼리 묶습니다.
- 그룹마다 반응형 검색 광고 제목 5개(각 한글 15자 이하, 서로 다르게)와 설명 2개(각 한글 45자 이하).
- 업종 · 지역 · 홈페이지 정보에 있는 사실만 씁니다. 할인 · 1위 · 최고 · 무료 같은 확인 안 된 주장은 쓰지 않습니다.
- 마크다운 기호를 쓰지 않습니다. 받은 키워드 글자를 바꾸지 않습니다."""
PLAN_SCHEMA = {"type": "object", "properties": {"groups": {"type": "array", "items": {"type": "object", "properties": {
    "name": {"type": "string"}, "keywords": {"type": "array", "items": {"type": "string"}},
    "headlines": {"type": "array", "items": {"type": "string"}}, "descriptions": {"type": "array", "items": {"type": "string"}}},
    "required": ["name", "keywords", "headlines", "descriptions"], "additionalProperties": False}}},
    "required": ["groups"], "additionalProperties": False}


def default_copy(business: str, region: str, group: str = "") -> tuple[list[str], list[str]]:
    """AI 가 없을 때 쓰는 사실만 담은 문구 (제목 3개 이상 · 설명 2개 이상이어야 구글이 받음)."""
    b, r = business.strip() or "상담", region.strip()
    heads = [f"{r} {b}".strip(), b, f"{b} 상담 안내", f"{b} 예약 · 문의", f"{group}".strip()]
    descs = [f"{(r + ' ') if r else ''}{b}, 홈페이지에서 자세한 안내를 확인하세요.",
             f"{b} 문의는 홈페이지에서 편하게 남겨 주세요."]
    return clean_heads(heads), clean_descs(descs)


def clean_heads(heads: list[str]) -> list[str]:
    out = []
    for h in heads:
        t = fit(h, HEADLINE_W)
        if t and t not in out:
            out.append(t)
    return out[:15]


def clean_descs(descs: list[str]) -> list[str]:
    out = []
    for d in descs:
        t = fit(d, DESC_W)
        if t and t not in out:
            out.append(t)
    return out[:4]


def group_keywords(kws: list[dict], business: str, region: str, url: str) -> list[dict]:
    try:
        from ai import _ask_json, plain_text
        data = _ask_json(PLAN_SYSTEM, json.dumps({"업종": business, "지역": region, "홈페이지": url,
                                                  "키워드": [{"k": k["keyword"], "월검색": k["monthly"]} for k in kws]}, ensure_ascii=False),
                         PLAN_SCHEMA)
    except Exception:      # noqa: BLE001, AI 가 없어도 세팅안은 냄
        data, plain_text = None, (lambda x: x)
    known = {k["keyword"] for k in kws}
    groups, used = [], set()
    for g in (data or {}).get("groups", []):
        ks = [k for k in g.get("keywords", []) if k in known and k not in used]
        if not ks:
            continue
        used.update(ks)
        name = plain_text(str(g.get("name", "")))[:30] or "그룹"
        heads = clean_heads([plain_text(str(x)) for x in g.get("headlines", [])])
        descs = clean_descs([plain_text(str(x)) for x in g.get("descriptions", [])])
        dh, dd = default_copy(business, region, name)
        heads = clean_heads(heads + dh) if len(heads) < 3 else heads
        descs = clean_descs(descs + dd) if len(descs) < 2 else descs
        groups.append({"name": name, "keywords": ks, "headlines": heads[:HEADLINES + 2], "descriptions": descs[:DESCS + 1]})
    rest = [k["keyword"] for k in kws if k["keyword"] not in used]
    if rest:       # AI 가 없거나 빠뜨린 키워드, 지역 / 일반으로 단순히
        loc = [k for k in rest if any(k == x["keyword"] and x["local"] for x in kws)]
        gen = [k for k in rest if k not in loc]
        for name, ks in (("지역 키워드", loc), ("일반 키워드", gen)):
            if ks:
                h, d = default_copy(business, region)
                groups.append({"name": name, "keywords": ks, "headlines": h, "descriptions": d})
    return groups


def start_bid(k: dict) -> int:
    """1페이지 상단 입찰가 '낮음'과 '높음' 사이 아래쪽에서 시작 (1위 싸움은 비쌈)."""
    lo, hi = k.get("low") or 0, k.get("high") or 0
    b = lo + (hi - lo) * 0.25 if lo and hi else lo or hi or DEFAULT_BID
    return int(min(BID_MAX, max(BID_MIN, round(b / 10) * 10)))


def est_daily(k: dict) -> int:
    return round(k["monthly"] / 30 * EST_CTR * k["bid"] * 0.8)


def build_setup(api, cid: str, brief: dict, existing: set[str] | None = None) -> dict | None:
    business, region = str(brief.get("business", "")).strip(), str(brief.get("region", "")).strip()
    url = str(brief.get("url", "")).strip()
    if not business:
        return None
    kws = collect_keywords(api, cid, business, region, url, existing or set())
    base = {"brief": brief, "url": url, "channel": "google"}
    if not kws:
        return {**base, "groups": [], "note": "검색수가 있는 연관 키워드를 찾지 못했습니다. 업종을 더 일반적인 말로 적어 주세요."}
    for k in kws:
        k["bid"] = start_bid(k)
        k["estDaily"] = est_daily(k)
    # 하루 예산이 있으면 그 안에 들도록 입찰가를 함께 낮춤 (지역 키워드는 덜 낮춤, 살 사람일 가능성이 높음)
    try:
        budget = int(float(brief.get("budget") or 0))
    except (TypeError, ValueError):
        budget = 0
    total = sum(k["estDaily"] for k in kws)
    if budget and total > budget:
        f = max(0.4, budget / total)
        for k in kws:
            k["bid"] = int(max(BID_MIN, round(k["bid"] * (min(1.0, f * 1.2) if k["local"] else f) / 10) * 10))
            k["estDaily"] = est_daily(k)
    by = {k["keyword"]: k for k in kws}
    groups = group_keywords(kws, business, region, url)
    for g in groups:
        g["keywords"] = [{x: by[k][x] for x in ("keyword", "monthly", "comp", "bid", "estDaily", "local")} for k in g["keywords"] if k in by]
        g["bid"] = round(sum(k["bid"] for k in g["keywords"]) / len(g["keywords"]) / 10) * 10 if g["keywords"] else DEFAULT_BID
        g["estDaily"] = sum(k["estDaily"] for k in g["keywords"])
    groups = [g for g in groups if g["keywords"]]
    est = sum(g["estDaily"] for g in groups)
    return {**base, "groups": groups, "keywordCount": sum(len(g["keywords"]) for g in groups), "estDaily": est,
            "budget": budget or max(10_000, round(est / 1000) * 1000),
            "campaignName": f"{business} 검색 (세팅안)"[:60],
            "note": ("예상 광고비는 클릭률 3% · 상단 입찰가 아래쪽 기준의 어림값입니다. "
                     "구글에는 꺼진 상태로 만들고, 확인한 뒤 켭니다. 켠 뒤 2주는 하루 예산 안에서 지켜보며 조정합니다.")
                    + ("" if url else " 홈페이지 주소가 없어 광고 문구는 만들 수 없습니다. 계정 설정에 홈페이지를 넣어 주세요.")}
