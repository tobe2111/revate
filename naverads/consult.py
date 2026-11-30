#!/usr/bin/env python3
"""무료 광고 컨설팅 — 업체가 보낸 네이버 광고 보고서 엑셀로 바로 분석 보고서를 만듭니다.

API 연결 없이, 매일 리포트와 같은 분석 엔진(실제 이익·통계 보정·판정·요일/기기·제외 키워드)을 씁니다.

  python naverads/consult.py --report 키워드보고서.xlsx --margin 25 --name "업체명" --out 결과폴더
     [--terms 검색어보고서.xlsx] [--sales 주문엑셀.xlsx] [--organic 0]

읽는 보고서: 네이버 광고 '다차원 보고서'(키워드 단위, 일자별이면 더 좋음). 열 이름은 조금 달라도 찾아 읽습니다.
  필수: 키워드(또는 광고그룹), 클릭수, 총비용 / 있으면: 캠페인, 광고그룹, 노출수, 전환수, 전환매출액,
        평균노출순위, 일자, PC/모바일, 직접전환매출액
결과: <out>/report.md (업체에 보여줄 보고서), <out>/analysis.json (숫자 전체)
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
    "keyword": [(["키워드"], ["id", "확장"])],
    "device": [(["pc", "모바일"], []), (["기기"], []), (["매체"], ["코드"])],
    "imp": [(["노출수"], [])],
    "clk": [(["클릭수"], [])],
    "cost": [(["총비용"], []), (["광고비"], ["수익률"])],
    "conv": [(["직접전환수"], []), (["전환수"], ["간접", "율", "률"])],
    "sales": [(["직접전환매출"], []), (["전환매출"], ["간접"])],
    "allSales": [(["총전환매출"], []), (["전환매출"], ["직접", "간접"])],
    "rank": [(["평균노출순위"], [])],
}
TERM_COLS = {"term": [(["검색어"], [])], "adgroup": [(["광고그룹"], ["id"])], "campaign": [(["캠페인"], ["id"])],
             "clk": [(["클릭수"], [])], "imp": [(["노출수"], [])], "cost": [(["총비용"], []), (["광고비"], [])]}
SALES_COLS = {"amount": [(["최종", "결제"], []), (["결제금액"], []), (["상품주문금액"], []), (["주문금액"], []), (["매출"], [])],
              "status": [(["주문상태"], []), (["클레임"], [])]}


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
    return any(re.search(r"합계|총계|^전체$", str(c or "").strip()) for c in row[:4])


def load_report(path: str) -> dict:
    rows = read_rows(path)
    hi, col = find_header(rows, COLS, ("clk", "cost"))
    if "keyword" not in col and "adgroup" not in col and "campaign" not in col:
        raise SystemExit("키워드·광고그룹·캠페인 중 하나의 열은 있어야 합니다.")
    vat_included = "vat포함" in norm(rows[hi][col["cost"]])
    g = lambda r, k: r[col[k]] if k in col and col[k] < len(r) else None
    items: dict[tuple, dict] = {}
    daily: dict[str, dict] = {}
    device: dict[str, dict] = {}
    for r in rows[hi + 1:]:
        if not r or is_total_row(r):
            continue
        clk, cost = to_num(g(r, "clk")), to_num(g(r, "cost"))
        imp = to_num(g(r, "imp"))
        if not (clk or cost or imp):
            continue
        sales = to_num(g(r, "sales")) if "sales" in col else to_num(g(r, "allSales"))
        rec = {"imp": imp, "clk": clk, "cost": cost, "conv": to_num(g(r, "conv")), "sales": sales,
               "allSales": to_num(g(r, "allSales")) if "allSales" in col else sales,
               "rankW": to_num(g(r, "rank")) * imp}
        camp = str(g(r, "campaign") or "").strip() or "(캠페인 없음)"
        grp = str(g(r, "adgroup") or "").strip() or "(광고그룹 없음)"
        kw = str(g(r, "keyword") or "").strip()
        key = (camp, grp, kw or grp)
        a = items.setdefault(key, {k: 0.0 for k in rec})
        for k, v in rec.items():
            a[k] += v
        d = to_date(g(r, "date")) if "date" in col else ""
        if d:
            dd = daily.setdefault(d, {"cost": 0.0, "sales": 0.0, "clk": 0.0, "conv": 0.0})
            for k in dd:
                dd[k] += rec[k]
        dev = str(g(r, "device") or "").strip()
        if dev:
            dv = device.setdefault(dev, {"salesAmt": 0.0, "clkCnt": 0.0, "ccnt": 0.0, "convAmt": 0.0})
            dv["salesAmt"] += cost; dv["clkCnt"] += clk; dv["ccnt"] += rec["conv"]; dv["convAmt"] += sales
    level = "keyword" if "keyword" in col else "adgroup"
    return {"items": items, "daily": daily, "device": device, "level": level, "vatIncluded": vat_included,
            "directOnly": "sales" in col and "직접" in norm(rows[hi][col["sales"]]), "columns": sorted(col)}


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
                        "clk": to_num(g("clk")), "imp": to_num(g("imp")), "cost": to_num(g("cost"))})
    return out


def load_sales(path: str) -> dict:
    rows = read_rows(path)
    hi, col = find_header(rows, SALES_COLS, ("amount",))
    total = canceled = 0.0
    for r in rows[hi + 1:]:
        if not r or is_total_row(r):
            continue
        amt = to_num(r[col["amount"]]) if col["amount"] < len(r) else 0
        total += amt
        st = str(r[col["status"]]) if "status" in col and col["status"] < len(r) else ""
        if re.search(r"취소|반품|환불", st):
            canceled += amt
    return {"total": total, "canceled": canceled}


def consult(report_path: str, margin: float, *, organic: float = 0, name: str = "", terms_path: str = "",
            sales_path: str = "") -> dict:
    rep = load_report(report_path)
    sales_info = load_sales(sales_path) if sales_path else None
    refund = round(sales_info["canceled"] / sales_info["total"] * 100, 1) if sales_info and sales_info["total"] else 0
    s = Settings(margin=margin, organic=organic, refund=refund, vat=not rep["vatIncluded"])
    items = []
    for (camp, grp, kw), a in rep["items"].items():
        it = Item(id=f"{camp}|{grp}|{kw}", name=kw, level=rep["level"], campaign=camp, adgroup=grp,
                  adgroup_id=f"{camp}|{grp}")
        it.imp, it.clk, it.cost, it.conv, it.sales = a["imp"], a["clk"], a["cost"], a["conv"], a["sales"]
        it.rank = a["rankW"] / a["imp"] if a["imp"] else 0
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
        if rep["device"]:
            insights += segment_insights(breakdown_rows(rep["device"], s, "device"), "device", s)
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
    return {"name": name, "settings": {"margin": margin, "organic": organic, "refund": refund, "vatAdded": s.vat,
                                        "directOnly": rep["directOnly"]},
            "period": {"since": daily[0]["date"], "until": daily[-1]["date"], "days": len(daily)} if daily else None,
            "mode": result["mode"], "totals": t, "byVerdict": result["byVerdict"], "lossCost": result["lossCost"],
            "saving": result["saving"], "breakEvenRoas": result["breakEvenRoas"],
            "summary": rule_summary(result, s, "키워드"), "insights": insights, "negatives": negatives,
            "storeSales": sales_info, "columns": rep["columns"],
            "items": [{**it.to_dict(), **({"targetCpc": it.extra["targetCpc"]} if "targetCpc" in it.extra else {})}
                      for it in result["items"]]}


def to_markdown(a: dict) -> str:
    t = a["totals"]
    items = a["items"]
    L = [f"# {a['name'] or '광고주'} 님 네이버 검색광고 무료 진단", ""]
    if a["period"]:
        L.append(f"기간 {a['period']['since']} ~ {a['period']['until']} ({a['period']['days']}일) · 순마진 {a['settings']['margin']:g}% 기준"
                 + (f" · 반품·취소 {a['settings']['refund']:g}% 반영" if a["settings"]["refund"] else ""))
        L.append("")
    L += ["## 한눈에 보기", ""]
    if a["mode"] == "efficiency":
        L += [f"- 광고비 **{won(t['cost'])}**, 클릭 {t['clk']:,}회",
              "- ⚠️ **전환(구매) 기록이 없어 실제 이익을 계산할 수 없습니다.** 네이버 전환 추적(프리미엄 로그분석) 설치가 가장 먼저입니다.", ""]
    else:
        L += [f"- 광고비 **{won(t['cost'])}** → 네이버 표시 전환매출 {won(t['sales'])} (ROAS {pct(t['roas'])})",
              f"- 손익분기 ROAS는 **{pct(a['breakEvenRoas'])}** (순마진 {a['settings']['margin']:g}% 기준)",
              f"- 광고로 실제 {'남은' if t['profit'] >= 0 else '손해 본'} 돈 **{won(abs(t['profit']))}**",
              f"- 손해 중인 키워드에 쓴 광고비 **{won(a['lossCost'])}**, 추천대로 조정하면 같은 기간 약 **{won(a['saving'])}** 절약", ""]
        if a.get("storeSales") and a["storeSales"]["total"]:
            ss = a["storeSales"]["total"]
            L += [f"- 같은 기간 실제 결제 {won(ss)} — 네이버 표시 전환매출은 실제 매출의 {pct(t['sales'] / ss)}"
                  + (" (광고 전환매출이 실제보다 큼 → 허수 의심)" if t["sales"] > ss else ""), ""]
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
        L.extend([f"## {title}", "", "| 키워드 | 캠페인 / 그룹 | 광고비 | 클릭 | 전환매출 | 실제 ROAS | 실제 이익 | 할 일 |",
                  "|---|---|---:|---:|---:|---:|---:|---|"])
        for i in rows[:cols]:
            L.append(f"| {i['name']} | {i['campaign']} / {i['adgroup']} | {won(i['cost'])} | {i['clk']:,} | {won(i['sales'])} | "
                     f"{pct(i['realRoas'])} | {won(i['profit'])} | {i['action']}{' — ' + i['note'] if i['note'] else ''} |")
        L.append("")
    table("① 새는 돈 — 끄기 검토", [i for i in items if i["verdict"] == "중단 검토"], 15)
    table("② 입찰가를 낮출 키워드", [i for i in items if i["verdict"] == "감액"], 15)
    table("③ 더 키울 키워드", sorted([i for i in items if i["verdict"] == "증액"], key=lambda i: -i["profit"]), 10)
    if a["insights"]:
        L += ["## 요일·기기", ""] + [f"- **{x['title']}** — {x['detail']}" for x in a["insights"]] + [""]
    if a["negatives"]:
        L += ["## 제외 키워드 후보 (실제 검색어)", "", "| 검색어 | 클릭 | 광고비 | 이유 |", "|---|---:|---:|---|"]
        L += [f"| {n['term']} | {n['clk']:,} | {won(n['cost'])} | {n['reason']} |" for n in a["negatives"][:20]] + [""]
    L += ["## 30일 개선 계획", "",
          "1. **1주차** — '끄기 검토' 키워드 정리, 제외 키워드 등록 (바로 새는 돈 차단)",
          "2. **2주차** — '입찰가를 낮출 키워드'를 적정 클릭 단가 쪽으로 한 번에 20~30%씩 조정",
          "3. **3주차** — 아낀 예산을 '더 키울 키워드'로 옮기고, 요일·기기 가중치 조정",
          "4. **4주차** — 바꾼 키워드의 전후 비교로 효과 확인, 다음 달 기준 정리", ""]
    L += ["## 이 진단의 전제와 한계", "",
          f"- 순마진 {a['settings']['margin']:g}%는 받은 정보 기준입니다. 상품마다 마진이 다르면 결과가 달라집니다.",
          "- '전환매출'은 네이버가 광고 덕으로 집계한 매출로, 광고가 없어도 생겼을 구매가 섞여 있을 수 있습니다.",
          "- 클릭이 적은 키워드는 같은 광고그룹 평균 쪽으로 보정해 판단했습니다 (우연한 한두 건에 흔들리지 않게).",
          "- 실제 입찰가 변경은 광고주님 확인 후 진행하며, 한 번에 ±30%, 주 1회를 넘기지 않기를 권합니다.",
          "", "_유어팀 광고 실마진 진단_"]
    return "\n".join(L)


def main() -> None:
    ap = argparse.ArgumentParser(description="네이버 광고 보고서로 무료 컨설팅 보고서 만들기")
    ap.add_argument("--report", required=True, help="네이버 다차원 보고서 (키워드 단위) xlsx/csv")
    ap.add_argument("--margin", type=float, required=True, help="순마진율 % (판매가에서 원가·수수료·배송비를 뺀 비율)")
    ap.add_argument("--organic", type=float, default=0, help="광고 없이도 샀을 구매 비율 %")
    ap.add_argument("--name", default="", help="업체명")
    ap.add_argument("--terms", default="", help="검색어 보고서 (선택)")
    ap.add_argument("--sales", default="", help="같은 기간 주문·정산 엑셀 (선택)")
    ap.add_argument("--out", default="consult-out", help="결과 폴더")
    a = ap.parse_args()
    res = consult(a.report, a.margin, organic=a.organic, name=a.name, terms_path=a.terms, sales_path=a.sales)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "analysis.json").write_text(json.dumps(res, ensure_ascii=False, indent=1))
    (out / "report.md").write_text(to_markdown(res))
    print(f"완료: {out / 'report.md'} (키워드 {len(res['items'])}개, 읽은 열: {', '.join(res['columns'])})")


if __name__ == "__main__":
    main()
