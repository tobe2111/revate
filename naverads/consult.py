#!/usr/bin/env python3
"""무료 광고 컨설팅 — 업체가 보낸 네이버 광고 보고서 엑셀로 바로 분석 보고서를 만듭니다.

API 연결 없이, 매일 리포트와 같은 분석 엔진(실제 이익·통계 보정·판정·요일/기기·제외 키워드)을 씁니다.

  python naverads/consult.py --report 키워드보고서.xlsx --margin 25 --name "업체명" --out 결과폴더
     [--terms 검색어보고서.xlsx] [--sales 주문엑셀.xlsx] [--organic 0]

읽는 보고서: 네이버 광고 '다차원 보고서'(키워드 단위, 일자별이면 더 좋음). 열 이름은 조금 달라도 찾아 읽습니다.
  필수: 키워드(또는 광고그룹), 클릭수, 총비용 / 있으면: 캠페인, 광고그룹, 노출수, 전환수, 전환매출액,
        평균노출순위, 일자, PC/모바일, 직접전환매출액
결과: <out>/report.html (업체에 보낼 웹페이지, 인쇄→PDF), <out>/report.md, <out>/analysis.json (숫자 전체)
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import io
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from analyze import TARGET_CPC_SHARE, Item, Settings, analyze, pct, rule_summary, won   # noqa: E402
from insights import JUNK_WORDS, breakdown_rows, segment_insights, weekday_rows        # noqa: E402
from naver_api import to_num                                                            # noqa: E402

# 열 찾기: (이름, [반드시 들어갈 말들], [들어가면 안 되는 말들]) — 위에서부터 처음 맞는 것
COLS = {
    "date": [(["일별"], []), (["일자"], []), (["날짜"], []), (["기간"], [])],
    "campaign": [(["캠페인"], ["id", "유형"])],
    "adgroup": [(["광고그룹"], ["id"])],
    "keyword": [(["키워드"], ["id", "확장"]), (["소재"], ["id", "유형"]), (["상품명"], ["id"])],   # 쇼핑검색은 소재(상품)
    "device": [(["pc", "모바일"], []), (["기기"], [])],
    "media": [(["검색/콘텐츠"], []), (["매체이름"], []), (["매체명"], []), (["매체"], ["코드", "pc", "모바일"])],
    "hour": [(["시간대"], [])],
    "region": [(["지역"], [])],
    "imp": [(["노출수"], [])],
    "clk": [(["클릭수"], [])],
    "cost": [(["총비용"], []), (["광고비"], ["수익률"])],
    "conv": [(["직접전환수"], []), (["전환수"], ["간접", "율", "률"])],
    "sales": [(["직접전환매출"], []), (["전환매출"], ["간접"])],
    "allSales": [(["총전환매출"], []), (["전환매출"], ["직접", "간접"])],
    "rank": [(["평균노출순위"], [])],
}
# 쿠팡 광고 보고서. 쿠팡이 보여주는 매출(총·14일)에는 다른 상품 구매·14일 뒤 귀속이 섞여 부풀려짐(허수).
# 인정 매출은 '직접·14일'(광고한 그 상품이 팔린 것) — 없으면 총 매출을 쓰고 보고서에 적음.
COUPANG_COLS = {
    "date": [(["날짜"], []), (["일자"], [])],
    "campaign": [(["캠페인명"], []), (["캠페인"], ["id"])],
    "adgroup": [(["광고집행", "상품명"], []), (["상품명"], ["전환"]), (["광고그룹"], ["id"])],   # 상품 단위로 묶음
    "keyword": [(["키워드"], ["id"])],
    "device": [(["노출지면"], []), (["지면"], [])],
    "imp": [(["노출수"], [])],
    "clk": [(["클릭수"], [])],
    "cost": [(["광고비"], ["수익률", "비율"])],
    "conv": [(["직접", "주문", "14"], []), (["총", "주문", "14"], [])],
    "sales": [(["직접", "전환매출", "14"], [])],
    "allSales": [(["총", "전환매출", "14"], [])],
    "sales1": [(["직접", "전환매출", "1일"], [])],
}
TERM_COLS = {"term": [(["검색어"], [])], "adgroup": [(["광고그룹"], ["id"])], "campaign": [(["캠페인"], ["id"])],
             "clk": [(["클릭수"], [])], "imp": [(["노출수"], [])], "cost": [(["총비용"], []), (["광고비"], [])]}
SALES_COLS = {"amount": [(["최종", "결제"], []), (["결제금액"], []), (["상품주문금액"], []), (["주문금액"], []), (["매출"], [])],
              "status": [(["주문상태"], []), (["클레임"], [])]}


def num(v) -> float:
    """엑셀 칸의 숫자. '1,234원'·'₩3,000'·'-' 같은 표기도 읽음."""
    if isinstance(v, str):
        v = re.sub(r"[^0-9.eE+\-]", "", v.replace(",", "")) or "0"
        if v in ("-", "+", "."):
            v = "0"
    return to_num(v)


def norm(h) -> str:
    return re.sub(r"\s+", "", str(h or "")).replace("（", "(").replace("）", ")").lower()


def read_rows(path: str) -> list[list]:
    p = Path(path)
    if p.suffix.lower() in (".xlsx", ".xlsm"):
        import openpyxl
        wb = openpyxl.load_workbook(p, read_only=True, data_only=True)
        best: list[list] = []
        for ws in wb.worksheets:                     # 데이터가 가장 많은 시트
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
            if len(rows) > len(best):
                best = rows
        return best
    raw = p.read_bytes()
    for enc in ("utf-8-sig", "cp949"):              # 네이버 CSV 는 EUC-KR 인 경우가 많음
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text = raw.decode("utf-8", "replace")
    sample = text[:4096]
    delim = "\t" if sample.count("\t") > sample.count(",") else ","
    return [r for r in csv.reader(io.StringIO(text), delimiter=delim)]


def find_header(rows: list[list], spec: dict, need: tuple[str, ...]) -> tuple[int, dict[str, int]]:
    """처음 30줄 중 필요한 열이 가장 많이 맞는 줄을 머리글로."""
    best = (-1, {})
    for i, row in enumerate(rows[:30]):
        heads = [norm(h) for h in row]
        found = {}
        for key, rules in spec.items():
            for must, ban in rules:
                j = next((k for k, h in enumerate(heads) if h and all(m in h for m in must)
                          and not any(b in h for b in ban) and k not in found.values()), None)
                if j is not None:
                    found[key] = j
                    break
        if all(n in found for n in need) and len(found) > len(best[1]):
            best = (i, found)
    if best[0] < 0:
        raise SystemExit(f"보고서에서 필요한 열({', '.join(need)})을 찾지 못했습니다. 보고서 종류·단위를 확인해주세요.")
    return best


def to_date(v) -> str:
    if isinstance(v, (dt.date, dt.datetime)):
        return v.strftime("%Y-%m-%d")
    s = str(v or "").strip()
    m = re.match(r"(\d{4})[.\-/년\s]*(\d{1,2})[.\-/월\s]*(\d{1,2})", s) or re.match(r"(\d{4})(\d{2})(\d{2})$", s)
    return f"{m.group(1)}-{int(m.group(2)):02d}-{int(m.group(3)):02d}" if m else ""


def is_total_row(row: list) -> bool:
    """맨 아래 '합계' 줄. 키워드 이름에 '합계'가 들어간 줄(예: '합계 계산기')은 빼지 않음."""
    return any(re.fullmatch(r"(합계|총계|전체|총합계|total|sum)(\s*[:：].*)?", str(c or "").strip(), re.I) for c in row[:5])


def load_report(path) -> dict:
    """보고서 하나 또는 여러 개(기간·기기별로 나눠 받은 경우)를 합쳐 읽음."""
    if isinstance(path, (list, tuple)):
        parts = [load_report(p) for p in path]
        out = parts[0]
        for p in parts[1:]:
            pairs = [(out["items"], p["items"]), (out["daily"], p["daily"])]
            pairs += [(out["segments"].setdefault(kind, {}), seg) for kind, seg in p["segments"].items()]
            for dst_all, src in pairs:
                for k, v in src.items():
                    dst = dst_all.setdefault(k, {kk: 0.0 for kk in v})
                    for kk, vv in v.items():
                        dst[kk] = dst.get(kk, 0.0) + vv
            if p["platform"] != out["platform"]:
                raise SystemExit("네이버 보고서와 쿠팡 보고서를 한 번에 섞을 수 없습니다. 따로 분석해주세요.")
            if p["vatIncluded"] != out["vatIncluded"]:
                raise SystemExit("보고서마다 비용 열의 부가세 포함 여부가 다릅니다. 같은 형식으로 받아주세요.")
            out["columns"] = sorted(set(out["columns"]) | set(p["columns"]))
            out["level"] = "keyword" if "keyword" in out["columns"] else out["level"]
        return out
    rows = read_rows(path)
    coupang = any("전환매출" in norm(h) and "14" in norm(h) for r in rows[:30] for h in r)
    hi, col = find_header(rows, COUPANG_COLS if coupang else COLS, ("clk", "cost"))
    if "keyword" not in col and "adgroup" not in col and "campaign" not in col:
        raise SystemExit("키워드·광고그룹·캠페인 중 하나의 열은 있어야 합니다.")
    vat_included = "vat포함" in norm(rows[hi][col["cost"]])     # 쿠팡 광고비는 보통 부가세 별도
    g = lambda r, k: r[col[k]] if k in col and col[k] < len(r) else None
    items: dict[tuple, dict] = {}
    daily: dict[str, dict] = {}
    segments: dict[str, dict[str, dict]] = {}
    for r in rows[hi + 1:]:
        if not r or is_total_row(r):
            continue
        clk, cost = num(g(r, "clk")), num(g(r, "cost"))
        imp = num(g(r, "imp"))
        if not (clk or cost or imp):
            continue
        sales = num(g(r, "sales")) if "sales" in col else num(g(r, "allSales"))
        rec = {"imp": imp, "clk": clk, "cost": cost, "conv": num(g(r, "conv")), "sales": sales,
               "allSales": num(g(r, "allSales")) if "allSales" in col else sales,
               "rankW": num(g(r, "rank")) * imp, "sales1": num(g(r, "sales1"))}
        camp = str(g(r, "campaign") or "").strip() or "(캠페인 없음)"
        grp = str(g(r, "adgroup") or "").strip() or "(광고그룹 없음)"
        kw = str(g(r, "keyword") or "").strip()
        if coupang and kw in ("", "-"):
            kw = f"{grp} · 비검색 영역"
        key = (camp, grp, kw or grp)
        a = items.setdefault(key, {k: 0.0 for k in rec})
        for k, v in rec.items():
            a[k] += v
        d = to_date(g(r, "date")) if "date" in col else ""
        if d:
            dd = daily.setdefault(d, {"cost": 0.0, "sales": 0.0, "clk": 0.0, "conv": 0.0})
            for k in dd:
                dd[k] += rec[k]
        for kind in ("device", "media", "hour", "region"):
            v = str(g(r, kind) or "").strip()
            if not v or v == "-":
                continue
            if kind == "device" and coupang:
                v = "비검색 영역" if "비검색" in v else "검색 영역" if "검색" in v else v
            if kind == "hour":          # '00시~01시', '0', '00' → '0'
                m = re.match(r"\s*(\d{1,2})", v)
                if not m:
                    continue
                v = str(int(m.group(1)))
            dv = segments.setdefault(kind, {}).setdefault(v, {"salesAmt": 0.0, "clkCnt": 0.0, "ccnt": 0.0, "convAmt": 0.0})
            dv["salesAmt"] += cost; dv["clkCnt"] += clk; dv["ccnt"] += rec["conv"]; dv["convAmt"] += sales
    level = "keyword" if "keyword" in col else "adgroup"
    return {"items": items, "daily": daily, "segments": segments, "level": level, "vatIncluded": vat_included,
            "platform": "coupang" if coupang else "naver", "hasDirect": "sales" in col and "allSales" in col,
            "columns": sorted(col)}


def load_terms(path: str) -> list[dict]:
    rows = read_rows(path)
    hi, col = find_header(rows, TERM_COLS, ("term", "clk"))
    out = []
    for r in rows[hi + 1:]:
        if not r or is_total_row(r):
            continue
        g = lambda k: r[col[k]] if k in col and col[k] < len(r) else None
        term = str(g("term") or "").strip()
        if term:
            out.append({"term": term, "adgroup": str(g("adgroup") or "").strip(), "campaign": str(g("campaign") or "").strip(),
                        "clk": num(g("clk")), "imp": num(g("imp")), "cost": num(g("cost"))})
    return out


def load_sales(path: str) -> dict:
    rows = read_rows(path)
    hi, col = find_header(rows, SALES_COLS, ("amount",))
    total = canceled = 0.0
    for r in rows[hi + 1:]:
        if not r or is_total_row(r):
            continue
        amt = num(r[col["amount"]]) if col["amount"] < len(r) else 0
        total += amt
        st = str(r[col["status"]]) if "status" in col and col["status"] < len(r) else ""
        if re.search(r"취소|반품|환불", st):
            canceled += amt
    return {"total": total, "canceled": canceled}


def is_brand(it, words: list[str]) -> bool:
    text = f"{it.campaign} {it.adgroup}".replace(" ", "")
    kw = it.name.replace(" ", "").lower()
    return "브랜드" in text or any(w and w in kw for w in words)


def brand_split(items, words: list[str]) -> dict | None:
    """브랜드 키워드(업체명 검색)는 광고가 없어도 대부분 샀을 손님이라 계정 ROAS 를 부풀림 — 따로 보여줌."""
    b = [it for it in items if is_brand(it, words)]
    if not b or len(b) == len(items):
        return None
    sum_ = lambda xs, f: sum(getattr(i, f) for i in xs)
    rest = [it for it in items if it not in b]
    rc, rr = sum_(rest, "cost"), sum_(rest, "real")
    return {"keywords": len(b), "cost": round(sum_(b, "cost")), "sales": round(sum_(b, "sales")),
            "restCost": round(rc), "restRoas": round(rr / rc, 3) if rc else 0,
            "restProfit": round(sum_(rest, "profit"))}


def trend(daily: list[dict], s: Settings) -> dict | None:
    """기간 앞쪽 절반 vs 뒤쪽 절반 — 좋아지는 중인지 나빠지는 중인지."""
    if len(daily) < 14:
        return None
    h = len(daily) // 2
    def part(xs):
        c, sa = sum(d["cost"] for d in xs), sum(d["sales"] for d in xs)
        real = sa * (1 - s.organic / 100) * (1 - s.refund / 100)
        return {"since": xs[0]["date"], "until": xs[-1]["date"], "cost": c, "roas": round(real / c, 3) if c else 0}
    return {"first": part(daily[:h]), "second": part(daily[-h:])}


def long_tail(items) -> dict | None:
    """클릭 조금씩, 매출 0 인 키워드가 모여서 쓰는 돈."""
    tail = [it for it in items if it.sales <= 0 and 0 < it.clk < 30]
    cost = sum(it.cost for it in tail)
    total = sum(it.cost for it in items)
    if len(tail) < 5 or not total or cost / total < 0.05:
        return None
    return {"count": len(tail), "cost": round(cost), "share": round(cost / total, 3)}


def rank_premium(items, words: list[str]) -> list[dict]:
    """평균 1~1.5위를 지키느라 비싸게 사는 키워드. 2~3위로 내려도 클릭은 조금 줄고 단가는 크게 줄어드는 경우가 많음."""
    out = []
    for it in items:
        if 0 < it.rank <= 1.5 and it.clk >= 30 and it.profit < 0 and not is_brand(it, words):
            out.append({"name": it.name, "rank": round(it.rank, 1), "cpc": round(it.cost / it.clk), "cost": round(it.cost),
                        "profit": round(it.profit)})
    return sorted(out, key=lambda x: x["profit"])[:5]


def concentration(items) -> dict | None:
    total = sum(it.cost for it in items)
    if len(items) < 10 or not total:
        return None
    top = sorted(items, key=lambda it: -it.cost)[:5]
    return {"top5Share": round(sum(it.cost for it in top) / total, 3), "count": len(items)}


def media_leak(raw: dict[str, dict], s: Settings) -> list[dict]:
    """콘텐츠·파트너 매체(블로그·카페·제휴 사이트 등)에서 돈은 나가는데 전환이 한 건도 없을 때."""
    out = []
    total = sum(to_num(v["salesAmt"]) for v in raw.values()) or 1
    for name, v in raw.items():
        cost = to_num(v["salesAmt"]) * (1.1 if s.vat else 1)
        if to_num(v["convAmt"]) <= 0 and to_num(v["clkCnt"]) >= 30 and to_num(v["salesAmt"]) / total >= 0.03 \
                and re.search(r"콘텐츠|파트너|블로그|카페|제휴|content", name, re.I):
            out.append({"type": "media", "title": f"매체: '{name}'에서 매출 0",
                        "detail": f"클릭 {round(to_num(v['clkCnt'])):,}회, 광고비 {won(cost)}를 썼지만 전환이 없습니다. "
                                  "광고그룹 설정 → 매체에서 빼는 것을 검토하세요."})
    return out


def low_ctr_keywords(items) -> list[dict]:
    """노출은 많은데 클릭이 유난히 적은 키워드 — 광고 문구가 검색 의도와 안 맞거나 순위가 너무 낮음.
    비용은 거의 안 들지만 품질지수를 깎아 다른 키워드 단가까지 올림."""
    imp = sum(it.imp for it in items)
    clk = sum(it.clk for it in items)
    if imp < 5000 or not clk:
        return []
    avg = clk / imp
    out = [{"name": it.name, "group": it.adgroup, "imp": round(it.imp), "ctr": round(it.clk / it.imp, 4),
            "rank": round(it.rank, 1)}
           for it in items if it.imp >= 2000 and it.clk / it.imp < avg * 0.3]
    return sorted(out, key=lambda x: -x["imp"])[:8]


def first_actions(a: dict) -> list[str]:
    """보고서 맨 위 '가장 먼저 할 일' — 돈이 큰 순서로 최대 3개."""
    acts = []   # (금액, 문장)
    if a["mode"] == "efficiency":
        acts.append((10**12, "네이버 전환 추적(프리미엄 로그분석)부터 설치 — 이게 없으면 어떤 키워드가 돈을 버는지 알 수 없습니다"))
    stops = [i for i in a["items"] if i["verdict"] == "중단 검토"]
    if stops:
        acts.append((sum(-i["profit"] for i in stops),
                     f"끄기 검토 키워드 {len(stops)}개 정리 — 같은 기간 손해 약 {won(sum(-i['profit'] for i in stops))}이 사라집니다"))
    downs = [i for i in a["items"] if i["verdict"] == "감액"]
    if downs:
        top = max(downs, key=lambda i: i["cost"])
        acts.append((sum(i["cost"] for i in downs) * 0.2,
                     f"입찰가 낮출 키워드 {len(downs)}개 조정 — 가장 큰 것은 '{top['name']}' (광고비 {won(top['cost'])})"))
    if a.get("negatives"):
        acts.append((sum(n["cost"] for n in a["negatives"]),
                     f"제외 키워드 {len(a['negatives'])}개 등록 — 사지 않을 검색어에 쓴 {won(sum(n['cost'] for n in a['negatives']))}"))
    if a.get("hiddenLoss"):
        acts.append((sum(-h["profit"] for h in a["hiddenLoss"]),
                     f"화면 ROAS 는 좋아 보이지만 실제 손해인 광고 {len(a['hiddenLoss'])}개 손보기 — "
                     f"부풀려진 매출을 빼면 손해 {won(sum(-h['profit'] for h in a['hiddenLoss']))}"))
    if a.get("rankPremium"):
        acts.append((sum(-r["profit"] for r in a["rankPremium"]) * 0.5,
                     f"1위를 고집하는 키워드 {len(a['rankPremium'])}개를 2~3위로 — 1위 프리미엄이 이익을 깎고 있습니다"))
    acts.sort(key=lambda x: -x[0])
    return [t for _, t in acts[:3]]


def consult(report_path, margin: float, *, organic: float = 0, name: str = "", terms_path: str = "",
            sales_path: str = "", brand_words: list[str] | None = None) -> dict:
    if not 0 < margin < 100:
        raise SystemExit("순마진율은 0보다 크고 100보다 작은 % 로 넣어주세요 (예: 25).")
    if not 0 <= organic < 100:
        raise SystemExit("광고 없이도 샀을 구매 비율은 0~99 % 로 넣어주세요.")
    rep = load_report(report_path)
    if not rep["items"]:
        raise SystemExit("보고서에 숫자가 있는 줄이 없습니다. 기간을 넓히거나 '키워드' 단위로 다시 받아주세요.")
    sales_info = load_sales(sales_path) if sales_path else None
    refund = round(sales_info["canceled"] / sales_info["total"] * 100, 1) if sales_info and sales_info["total"] else 0
    s = Settings(margin=margin, organic=organic, refund=refund, vat=not rep["vatIncluded"])
    items = []
    for (camp, grp, kw), a in rep["items"].items():
        it = Item(id=f"{camp}|{grp}|{kw}", name=kw, level=rep["level"], campaign=camp, adgroup=grp,
                  adgroup_id=f"{camp}|{grp}")
        it.imp, it.clk, it.cost, it.conv, it.sales = a["imp"], a["clk"], a["cost"], a["conv"], a["sales"]
        it.rank = a["rankW"] / a["imp"] if a["imp"] else 0
        it.extra["shownSales"] = a["allSales"]
        items.append(it)
    result = analyze(items, s)
    # 적정 클릭 단가 (입찰가 정보가 없으므로 '평균 클릭 단가를 이만큼으로'로 안내)
    for it in result["items"]:
        vpc = it.extra.get("vpc")
        if vpc and it.clk >= 10 and it.verdict == "감액":     # 증액은 '평균 단가 × 몇 배'가 오해를 부름
            it.extra["targetCpc"] = round(vpc * TARGET_CPC_SHARE)
            it.note = (it.note + " · " if it.note else "") + (
                f"적정 클릭 단가 약 {round(vpc * TARGET_CPC_SHARE):,}원 (지금 평균 {round(it.cost / it.clk):,}원)")
    daily = [{"date": d, "cost": round(v["cost"] * (1.1 if s.vat else 1)), "sales": round(v["sales"]),
              "clk": round(v["clk"]), "conv": v["conv"]} for d, v in sorted(rep["daily"].items())]
    insights = []
    if result["mode"] == "profit":
        if len(daily) >= 7:
            insights += segment_insights(weekday_rows(daily, s), "weekday", s)
        for kind, raw in rep["segments"].items():
            shown_kind = "placement" if kind == "device" and rep["platform"] == "coupang" else kind
            found = segment_insights(breakdown_rows(raw, s, shown_kind), shown_kind, s)
            if kind == "media":      # 네이버는 매체별 가중치가 없음 → 광고그룹 '매체 설정'에서 끄기
                for x in found:
                    x["detail"] = re.sub(r"네이버 광고 매체 입찰 가중치를 .*추천합니다\.",
                                         "광고그룹 설정 → 매체에서 이 매체(특히 콘텐츠·파트너 매체)를 빼는 것을 검토하세요.", x["detail"])
                    x["detail"] = re.sub(r"매체 입찰 가중치를 .*올려볼 만합니다\.", "이 매체는 유지하세요.", x["detail"])
            if kind == "region":
                for x in found:
                    x["detail"] = re.sub(r"네이버 광고 지역 입찰 가중치를 .*추천합니다\.",
                                         "광고그룹 설정 → 지역에서 이 지역을 빼거나 따로 낮은 입찰 그룹으로 나누는 것을 검토하세요.", x["detail"])
            insights += found
    if not any(x["type"] == "media" for x in insights) and "media" in rep["segments"]:
        insights += media_leak(rep["segments"]["media"], s)
    low_ctr = low_ctr_keywords(result["items"])
    if rep["platform"] == "coupang":     # 쿠팡에는 요일·지면 입찰 가중치 기능이 없음 → 예산·지면 설정으로 안내
        for x in insights:
            x["detail"] = (x["detail"].replace("네이버 광고 ", "")
                           .replace("추천합니다.", "추천합니다. (쿠팡은 가중치 기능이 없어 그 요일 일 예산을 이 비율로 조정하거나, "
                                    "수동 캠페인에서 지면을 끄는 식으로 적용)")
                           .replace("올려볼 만합니다.", "올려볼 만합니다. (쿠팡은 그 구간 예산을 늘리는 식으로 적용)"))
    negatives = []
    if terms_path:
        registered = {it.name.replace(" ", "") for it in result["items"]}
        group_sales: dict[str, float] = {}
        for it in result["items"]:
            group_sales[it.adgroup] = group_sales.get(it.adgroup, 0) + it.sales
        dead_groups = {g for g, v in group_sales.items() if v <= 0}      # 매출이 한 건도 없는 그룹
        acc: dict[str, dict] = {}
        for t in load_terms(terms_path):
            a = acc.setdefault(t["term"], {"clk": 0.0, "cost": 0.0, "adgroup": t["adgroup"]})
            a["clk"] += t["clk"]; a["cost"] += t["cost"]
        for term, a in acc.items():
            junk = next((w for w in JUNK_WORDS if w in term), None)
            if a["clk"] <= 0 or term.replace(" ", "") in registered:
                continue
            if junk or (a["adgroup"] in dead_groups and a["clk"] >= 5):
                negatives.append({"term": term, "clk": round(a["clk"]), "cost": round(a["cost"] * (1.1 if s.vat else 1)),
                                  "reason": f"'{junk}' 포함" if junk else "매출 0인 광고그룹에서 클릭"})
        negatives.sort(key=lambda x: x["cost"], reverse=True)
        negatives = negatives[:30]
    t = result["totals"]
    words = [w.replace(" ", "").lower() for w in (brand_words or ([name] if name else []))]
    for it in result["items"]:      # 브랜드 검색은 '많이 올리기'가 아니라 '맨 위 지키기'
        if is_brand(it, words) and it.verdict == "증액":
            it.note = (it.note + " · " if it.note else "") + "브랜드 검색 — 1~2위만 지키면 충분, 크게 올려도 새 손님은 거의 안 늘어남"
    stops = [it for it in result["items"] if it.verdict == "중단 검토"]
    shown = sum(it.extra.get("shownSales", 0) for it in result["items"])
    be = result["breakEvenRoas"]
    hidden_loss = [{"name": it.name, "group": it.adgroup, "cost": round(it.cost),
                    "shownRoas": round(it.extra["shownSales"] / it.cost, 3), "realRoas": it.extra.get("rawRoas", round(it.real_roas, 3)),
                    "profit": round(it.profit)}
                   for it in result["items"] if it.cost > 0 and it.profit < 0
                   and it.extra.get("shownSales", 0) / it.cost >= be > it.real_roas]
    out = {"lowCtr": low_ctr if rep["platform"] == "naver" else [], "platform": rep["platform"], "hasDirect": rep["hasDirect"],
           "shownSales": round(shown), "fakeShare": round(1 - t["sales"] / shown, 3) if shown and rep["hasDirect"] else 0,
           "hiddenLoss": sorted(hidden_loss, key=lambda x: x["profit"])[:10],
           "sales1": round(sum(a["sales1"] for a in rep["items"].values())),"brand": brand_split(result["items"], words), "trend": trend(daily, s), "tail": long_tail(result["items"]),
            "rankPremium": rank_premium(result["items"], words) if result["mode"] == "profit" else [],
            "concentration": concentration(result["items"]),
            "stopGain": round(sum(-it.profit for it in stops if it.profit < 0)), "name": name, "settings": {"margin": margin, "organic": organic, "refund": refund, "vatAdded": s.vat,
                                        "directOnly": rep["hasDirect"]},
            "period": {"since": daily[0]["date"], "until": daily[-1]["date"], "days": len(daily)} if daily else None,
            "mode": result["mode"], "totals": t, "byVerdict": result["byVerdict"], "lossCost": result["lossCost"],
            "saving": result["saving"], "breakEvenRoas": result["breakEvenRoas"],
            "summary": rule_summary(result, s, "키워드"), "insights": insights, "negatives": negatives,
            "storeSales": sales_info, "columns": rep["columns"],
            "items": [{**it.to_dict(), **({"targetCpc": it.extra["targetCpc"]} if "targetCpc" in it.extra else {})}
                      for it in result["items"]]}
    out["firstActions"] = first_actions(out)
    return out


def to_markdown(a: dict) -> str:
    t = a["totals"]
    items = a["items"]
    cp = a.get("platform") == "coupang"
    media = "쿠팡" if cp else "네이버"
    L = [f"# {a['name'] or '광고주'} 님 {'쿠팡 광고' if cp else '네이버 검색광고'} 무료 진단", ""]
    if a["period"]:
        L.append(f"기간 {a['period']['since']} ~ {a['period']['until']} ({a['period']['days']}일) · 순마진 {a['settings']['margin']:g}% 기준"
                 + (f" · 반품·취소 {a['settings']['refund']:g}% 반영" if a["settings"]["refund"] else ""))
        L.append("")
    L += ["## 한눈에 보기", ""]
    if a["mode"] == "efficiency":
        L += [f"- 광고비 **{won(t['cost'])}**, 클릭 {t['clk']:,}회",
              "- ⚠️ **전환(구매) 기록이 없어 실제 이익을 계산할 수 없습니다.** 네이버 전환 추적(프리미엄 로그분석) 설치가 가장 먼저입니다.", ""]
    else:
        shown = a.get("shownSales") or t["sales"]
        L += [f"- 광고비 **{won(t['cost'])}** → {media} 화면의 전환매출 {won(shown)} (ROAS {pct(shown / t['cost'] if t['cost'] else 0)})"]
        if a.get("hasDirect") and a.get("fakeShare", 0) > 0.03:
            L.append(f"- 이 중 **광고한 그 상품이 실제로 팔린 매출은 {won(t['sales'])}** — 나머지 {pct(a['fakeShare'])}는 "
                     + ("다른 상품 구매·클릭 후 며칠 지난 구매까지 광고 덕으로 잡힌 '허수'입니다" if cp else
                        "광고를 본 뒤 나중에 다른 경로로 산 '간접 전환'이라 광고 효과로 보기 어렵습니다"))
        elif not cp and not a.get("hasDirect"):
            L.append("- ⚠️ 이 보고서의 전환매출에는 '간접 전환'(광고를 본 뒤 며칠 지나 다른 경로로 산 것)이 섞여 있어 실제보다 좋게 보일 수 "
                     "있습니다. 보고서에 '직접전환매출액' 열을 넣어 다시 받으면 더 정확해집니다.")
        elif cp and not a.get("hasDirect"):
            L.append("- ⚠️ 보고서에 '직접 전환매출' 열이 없어 쿠팡 표시 매출(허수 포함)로 계산했습니다. 실제는 이보다 나쁩니다.")
        L += [
              f"- 손익분기 ROAS는 **{pct(a['breakEvenRoas'])}** (순마진 {a['settings']['margin']:g}% 기준)",
              f"- 광고로 실제 {'남은' if t['profit'] >= 0 else '손해 본'} 돈 **{won(abs(t['profit']))}**",
              f"- 손해 중인 키워드에 쓴 광고비 **{won(a['lossCost'])}**, 추천대로 조정하면 같은 기간 광고비 약 **{won(a['saving'])}** 절약"
              + (f" (그중 끄기 검토만으로 이익 약 {won(a['stopGain'])} 개선)" if a.get("stopGain") else "")]
        if a.get("concentration"):
            c = a["concentration"]
            L.append(f"- 키워드 {c['count']}개 중 **상위 5개가 광고비의 {pct(c['top5Share'])}** — 이 5개만 바로잡아도 결과가 크게 바뀝니다"
                     if c["top5Share"] >= 0.5 else f"- 광고비가 키워드 {c['count']}개에 고르게 퍼져 있습니다 (상위 5개 {pct(c['top5Share'])})")
        L.append("")
        if a.get("storeSales") and a["storeSales"]["total"]:
            ss = a["storeSales"]["total"]
            L += [f"- 같은 기간 실제 결제 {won(ss)} — 네이버 표시 전환매출은 실제 매출의 {pct(t['sales'] / ss)}"
                  + (" (광고 전환매출이 실제보다 큼 → 허수 의심)" if t["sales"] > ss else ""), ""]
    if a.get("hiddenLoss"):
        L += [f"## {media} 화면에선 남는 것 같지만 실제로는 손해", "",
              f"{media} 광고 화면의 ROAS만 보면 손익분기({pct(a['breakEvenRoas'])})를 넘지만, 부풀려진 매출을 빼면 손해인 광고입니다. "
              "가장 놓치기 쉬운 손실입니다.", "",
              "| 광고 | 그룹·상품 | 광고비 | 화면 ROAS | 실제 ROAS | 실제 이익 |", "|---|---|---:|---:|---:|---:|"]
        L += [f"| {h['name']} | {h['group']} | {won(h['cost'])} | {pct(h['shownRoas'])} | {pct(h['realRoas'])} | {won(h['profit'])} |"
              for h in a["hiddenLoss"]] + [""]
    if a.get("firstActions"):
        L += ["## 가장 먼저 할 일", ""] + [f"{n}. **{t}**" for n, t in enumerate(a["firstActions"], 1)] + [""]
    if a.get("brand"):
        b = a["brand"]
        L += ["## 브랜드 키워드를 빼고 보면", "",
              f"- 업체명 검색(브랜드 키워드) {b['keywords']}개: 광고비 {won(b['cost'])}, 전환매출 {won(b['sales'])}. "
              "이 손님들은 이미 업체를 알고 찾아온 분들이라 광고가 없어도 상당수 구매했을 가능성이 큽니다.",
              f"- 브랜드를 뺀 **나머지 광고의 실제 ROAS는 {pct(b['restRoas'])}**, 실제 이익 {won(b['restProfit'])} "
              f"(손익분기 {pct(a['breakEvenRoas'])}). 새 손님을 데려오는 광고의 진짜 성적은 이쪽입니다.", ""]
    if a.get("trend"):
        f, sc = a["trend"]["first"], a["trend"]["second"]
        arrow = "좋아지는 중" if sc["roas"] > f["roas"] * 1.1 else "나빠지는 중" if sc["roas"] < f["roas"] * 0.9 else "비슷함"
        L += ["## 흐름", "",
              f"- 앞쪽 {f['since']}~{f['until']}: 광고비 {won(f['cost'])}, 실제 ROAS {pct(f['roas'])}",
              f"- 뒤쪽 {sc['since']}~{sc['until']}: 광고비 {won(sc['cost'])}, 실제 ROAS {pct(sc['roas'])} → **{arrow}**", ""]
    if a.get("tail"):
        tl = a["tail"]
        L += ["## 자잘하게 새는 돈", "",
              f"- 클릭은 조금씩 나는데 매출이 한 번도 없는 키워드 **{tl['count']}개**가 합쳐서 {won(tl['cost'])} "
              f"(전체 광고비의 {pct(tl['share'])})를 쓰고 있습니다. 하나씩은 작아 보여도 묶으면 큽니다 — 정리 대상입니다.", ""]
    bv = a["byVerdict"]
    L += ["## 판정 요약", "", "| 판정 | 키워드 수 | 광고비 | 실제 이익 |", "|---|---:|---:|---:|"]
    for v in ("중단 검토", "감액", "유지", "증액", "판단 보류"):
        b = bv[v]
        if b["count"]:
            L.append(f"| {v} | {b['count']} | {won(b['cost'])} | {won(b['profit'])} |")
    L.append("")

    def table(title, rows, cols):
        if not rows:
            return
        L.extend([f"## {title}", "", f"| 키워드 | 캠페인 / {'상품' if cp else '그룹'} | 광고비 | 클릭 | 전환매출 | 실제 ROAS | 실제 이익 | 할 일 |",
                  "|---|---|---:|---:|---:|---:|---:|---|"])
        for i in rows[:cols]:
            L.append(f"| {i['name']} | {i['campaign']} / {i['adgroup']} | {won(i['cost'])} | {i['clk']:,} | {won(i['sales'])} | "
                     f"{pct(i.get('rawRoas', i['realRoas']))} | {won(i['profit'])} | {i['action']}{' — ' + i['note'] if i['note'] else ''} |")
        L.append("")
    table("① 새는 돈 — 끄기 검토", [i for i in items if i["verdict"] == "중단 검토"], 15)
    table("② 입찰가를 낮출 키워드", [i for i in items if i["verdict"] == "감액"], 15)
    table("③ 더 키울 키워드", sorted([i for i in items if i["verdict"] == "증액"], key=lambda i: -i["profit"]), 10)
    if a.get("rankPremium"):
        L += ["## 1위를 지키느라 비싸게 사는 키워드", "",
              "평균 1위 근처인데 손해인 키워드입니다. 2~3위로 내리면 클릭은 조금 줄지만 클릭 단가는 크게 내려가는 경우가 많습니다.", "",
              "| 키워드 | 평균 순위 | 클릭 단가 | 광고비 | 실제 이익 |", "|---|---:|---:|---:|---:|"]
        L += [f"| {r['name']} | {r['rank']}위 | {won(r['cpc'])} | {won(r['cost'])} | {won(r['profit'])} |" for r in a["rankPremium"]] + [""]
    if a.get("lowCtr"):
        L += ["## 노출은 많은데 클릭이 거의 없는 키워드", "",
              "돈은 거의 안 들지만, 네이버가 '광고 품질이 낮다'고 보고 품질지수(광고 품질 점수)를 깎습니다. "
              "품질지수가 낮으면 같은 순위에도 클릭 단가가 비싸집니다. 광고 문구에 이 키워드를 넣거나, 맞지 않으면 빼세요.", "",
              "| 키워드 | 그룹 | 노출 | 클릭률 | 평균 순위 |", "|---|---|---:|---:|---:|"]
        L += [f"| {x['name']} | {x['group']} | {x['imp']:,} | {x['ctr'] * 100:.2f}% | {x['rank'] or '-'} |" for x in a["lowCtr"]] + [""]
    if a["insights"]:
        L += [f"## 요일·{'노출 지면' if cp else '기기·매체·시간대'}", ""] + [f"- **{x['title']}** — {x['detail']}" for x in a["insights"]] + [""]
    if a["negatives"]:
        L += ["## 제외 키워드 후보 (실제 검색어)", "", "| 검색어 | 클릭 | 광고비 | 이유 |", "|---|---:|---:|---|"]
        L += [f"| {n['term']} | {n['clk']:,} | {won(n['cost'])} | {n['reason']} |" for n in a["negatives"][:20]] + [""]
    L += ["## 30일 개선 계획", "",
          "1. **1주차** — '끄기 검토' 키워드 정리, 제외 키워드 등록 (바로 새는 돈 차단)",
          "2. **2주차** — '입찰가를 낮출 키워드'를 적정 클릭 단가 쪽으로 한 번에 20~30%씩 조정",
          f"3. **3주차** — 아낀 예산을 '더 키울 키워드'로 옮기고, {'요일별 예산·노출 지면' if cp else '요일·기기 가중치'} 조정",
          "4. **4주차** — 바꾼 키워드의 전후 비교로 효과 확인, 다음 달 기준 정리", ""]
    L += ["## 이 진단의 전제와 한계", "",
          f"- 순마진 {a['settings']['margin']:g}%는 받은 정보 기준입니다. 상품마다 마진이 다르면 결과가 달라집니다.",
          (f"- 인정 매출은 '{'직접 전환·14일' if cp else '직접 전환'}' 기준입니다." if a.get("hasDirect") else
           f"- '전환매출'은 {media}가 광고 덕으로 집계한 매출로, 광고가 없어도 생겼을 구매가 섞여 있을 수 있습니다."),
          "- 클릭이 적은 키워드는 같은 광고그룹 평균 쪽으로 보정해 판단했습니다 (우연한 한두 건에 흔들리지 않게).",
          "- 실제 입찰가 변경은 광고주님 확인 후 진행하며, 한 번에 ±30%, 주 1회를 넘기지 않기를 권합니다.",
          "", "_유어팀 광고 실마진 진단_"]
    return "\n".join(L)


def md_to_html(md: str, title: str) -> str:
    """보고서 마크다운(제목·목록·표·굵게)을 업체에 보낼 한 장짜리 웹페이지로. 브라우저에서 인쇄 → PDF 저장 가능."""
    import html as H
    inline = lambda t: re.sub(r"_(.+)_$", r"<em>\1</em>", re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", H.escape(t)))
    out, rows, in_list = [], [], False
    def flush():
        nonlocal rows
        if rows:
            head, body = rows[0], rows[2:]
            right = [c.strip().endswith(":") for c in rows[1]]
            cell = lambda tag, c, i: f"<{tag}{' class=n' if i < len(right) and right[i] else ''}>{inline(c.strip())}</{tag}>"
            out.append("<div class=t><table><thead><tr>" + "".join(cell("th", c, i) for i, c in enumerate(head))
                       + "</tr></thead><tbody>" + "".join("<tr>" + "".join(cell("td", c, i) for i, c in enumerate(r))
                                                       + "</tr>" for r in body) + "</tbody></table></div>")
            rows = []
    for line in md.splitlines():
        if line.startswith("|"):
            rows.append(line.strip("|").split("|"))
            continue
        flush()
        is_item = bool(re.match(r"^(- |\d+\. )", line))
        if in_list and not is_item:
            out.append("</ul>"); in_list = False
        if line.startswith("# "):
            out.append(f"<h1>{inline(line[2:])}</h1>")
        elif line.startswith("## "):
            out.append(f"<h2>{inline(line[3:])}</h2>")
        elif is_item:
            if not in_list:
                out.append("<ul>"); in_list = True
            out.append(f"<li>{inline(re.sub(r'^(- |\d+\. )', '', line))}</li>")
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
    flush()
    if in_list:
        out.append("</ul>")
    css = ("body{font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;max-width:960px;margin:0 auto;"
           "padding:24px 16px;color:#1a1a1a;background:#fff;line-height:1.6;word-break:keep-all;overflow-wrap:anywhere}h1{font-size:1.6rem}h2{font-size:1.15rem;"
           "margin-top:2rem;border-bottom:2px solid #03c75a;padding-bottom:4px}.t{overflow-x:auto}table{border-collapse:"
           "collapse;width:100%;font-size:.88rem}th,td{border-bottom:1px solid #e5e5e5;padding:6px 8px;text-align:left;"
           "vertical-align:top}th{background:#f6f7f8}.n{text-align:right;white-space:nowrap}strong{color:#0a7a3e}"
           "@media print{body{max-width:none}h2{break-after:avoid}tr{break-inside:avoid}}")
    return (f"<!doctype html><html lang=ko><meta charset=utf-8><meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{H.escape(title)}</title><style>{css}</style><body>{''.join(out)}</body></html>")


def main() -> None:
    ap = argparse.ArgumentParser(description="네이버 광고 보고서로 무료 컨설팅 보고서 만들기")
    ap.add_argument("--report", required=True, nargs="+", help="네이버 다차원 보고서 (키워드 단위) xlsx/csv, 여러 개 가능")
    ap.add_argument("--margin", type=float, required=True, help="순마진율 % (판매가에서 원가·수수료·배송비를 뺀 비율)")
    ap.add_argument("--organic", type=float, default=0, help="광고 없이도 샀을 구매 비율 %")
    ap.add_argument("--name", default="", help="업체명")
    ap.add_argument("--terms", default="", help="검색어 보고서 (선택)")
    ap.add_argument("--sales", default="", help="같은 기간 주문·정산 엑셀 (선택)")
    ap.add_argument("--brand", default="", help="브랜드 키워드로 볼 말 (쉼표로 여러 개, 기본: 업체명)")
    ap.add_argument("--out", default="consult-out", help="결과 폴더")
    a = ap.parse_args()
    res = consult(a.report if len(a.report) > 1 else a.report[0], a.margin, organic=a.organic, name=a.name,
                  terms_path=a.terms, sales_path=a.sales,
                  brand_words=[w.strip() for w in a.brand.split(",") if w.strip()] or None)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "analysis.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    md = to_markdown(res)
    (out / "report.md").write_text(md)
    (out / "report.html").write_text(md_to_html(md, f"{a.name or '광고주'} 네이버 광고 진단"))
    print(f"완료: {out / 'report.html'} (키워드 {len(res['items'])}개, 읽은 열: {', '.join(res['columns'])})")


if __name__ == "__main__":
    main()
