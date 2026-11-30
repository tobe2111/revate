"""전환 종류 구분 — 네이버 '전환 수'에는 구매·회원가입·장바구니 등이 섞여 있어 구매만 골라냅니다.

전환 상세 보고서(StatReport AD_CONVERSION_DETAIL)의 줄마다
  날짜 … 캠페인ID · 광고그룹ID · 키워드ID · 소재ID … 전환 방식(직접/간접) · 전환 유형 · 전환 수 · 전환 매출
이 들어 있습니다. 열 순서는 문서·시기마다 달라질 수 있어 다음처럼 읽습니다.
  - cmp-/grp-/nkw-/nad- 로 시작하는 칸을 ID 로
  - 마지막 두 숫자 칸을 '전환 수', '전환 매출'로
  - 그 앞 두 칸을 '전환 방식', '전환 유형'으로 (숫자 코드 또는 영문 이름)
읽은 합계가 네이버 통계의 전환 수와 크게 다르면(형식이 바뀐 것) 쓰지 않습니다.
"""

from __future__ import annotations

from naver_api import to_num

PURCHASE = {"1", "purchase", "구매", "구매완료"}
DIRECT = {"1", "direct", "직접"}
BASES = ("all", "purchase", "purchase_direct")
BASIS_NAMES = {"all": "모든 전환", "purchase": "구매 전환만", "purchase_direct": "직접 구매 전환만"}


def parse_rows(rows: list[list[str]]) -> list[dict]:
    out = []
    for cols in rows:
        ids = {}
        last_id = -1
        for i, c in enumerate(cols):
            for pre, key in (("cmp-", "campaign"), ("grp-", "adgroup"), ("nkw-", "keyword"), ("nad-", "ad")):
                if c.startswith(pre):
                    ids[key] = c
                    last_id = i
        if "campaign" not in ids or len(cols) < last_id + 5:
            continue
        # 키워드 칸은 광고그룹 ID 바로 다음 (접두어가 바뀌어도 읽도록). '-' 면 키워드 없음(쇼핑 등)
        gi = cols.index(ids["adgroup"]) if "adgroup" in ids else -1
        if "keyword" not in ids and 0 <= gi < len(cols) - 1:
            nxt = cols[gi + 1].strip()
            if nxt and nxt != "-" and not nxt.startswith(("nad-", "cmp-", "grp-")) and not nxt.isdigit():
                ids["keyword"] = nxt
        tail = cols[-4:]
        method, ctype = tail[0].strip().lower(), tail[1].strip().lower()
        count, sales = to_num(tail[2]), to_num(tail[3])
        if count < 0 or sales < 0:
            continue
        out.append({**ids, "date": cols[0].strip(), "method": method, "type": ctype, "conv": count, "sales": sales})
    return out


def aggregate(parsed: list[dict]) -> dict:
    """{'by_id': {id: {basis: {conv, sales}}}, 'by_date': {YYYY-MM-DD: {basis: {...}}}, 'total': {basis: {...}}}"""
    def bucket():
        return {b: {"conv": 0.0, "sales": 0.0} for b in BASES}

    by_id: dict[str, dict] = {}
    by_date: dict[str, dict] = {}
    total = bucket()
    for r in parsed:
        bases = ["all"]
        if r["type"] in PURCHASE:
            bases.append("purchase")
            if r["method"] in DIRECT:
                bases.append("purchase_direct")
        d = r["date"]
        date = f"{d[:4]}-{d[4:6]}-{d[6:8]}" if len(d) == 8 and d.isdigit() else d
        targets = [by_id.setdefault(r[k], bucket()) for k in ("campaign", "adgroup", "keyword", "ad") if r.get(k)]
        targets += [by_date.setdefault(date, bucket()), total]
        for t in targets:
            for b in bases:
                t[b]["conv"] += r["conv"]
                t[b]["sales"] += r["sales"]
    return {"by_id": by_id, "by_date": by_date, "total": total}


def trustworthy(agg: dict, stats_conv_total: float) -> bool:
    """보고서에서 읽은 전체 전환 수가 통계의 전환 수와 ±30% 안이면 믿고 씁니다."""
    got = agg["total"]["all"]["conv"]
    if stats_conv_total <= 0:
        return got == 0
    return 0.7 <= got / stats_conv_total <= 1.3


def apply(items, agg: dict, basis: str) -> int:
    """items(Item 목록)의 conv·sales 를 고른 기준(구매만 등)으로 바꿉니다. 바뀐 개수."""
    n = 0
    for it in items:
        rec = agg["by_id"].get(it.id)
        it.conv = rec[basis]["conv"] if rec else 0.0
        it.sales = rec[basis]["sales"] if rec else 0.0
        n += 1
    return n
