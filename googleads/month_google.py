"""구글 월간 보고서 자료: 지난 한 달을 통째로 다시 읽어 전달과 견주고, 다음 달 할 일까지.

광고주에게 그대로 드리는 문서라 마진율 · 내부 판정 기준은 싣지 않음. 마진율을 모르면 남은 돈도 말하지 않음.
구매는 광고를 누른 뒤 며칠 늦게 잡히므로, 다음 달 8일에 한 번 더 만들어 숫자를 맞춤 (네이버 · 메타와 같은 날).
"""

from __future__ import annotations

import calendar
import copy
import datetime as dt

from analyze_google import analyze
from idle_days import fill_days, month_run, spend_line

SETTLE_DAY = 8
SAME = 0.05            # 이보다 작은 차이는 '비슷'
MIN_CONV = 10          # 두 달 다 이만큼은 잡혀야 1건 비용이 왜 달라졌는지 말함
MIN_SHARE = 0.03       # 거의 안 쓴 키워드를 아쉬웠다고 하지 않음
AIM_CONSOLE = "점검표"  # 운영사 화면을 가리키는 문장은 광고주 문서에서 뺌

MONTH_SYSTEM = """당신은 한국 온라인 광고 대행사의 시니어 퍼포먼스 마케터입니다.
광고주(쇼핑몰 · 소상공인 사장님)에게 드리는 구글 광고 월간 보고서의 '한 달 요약'을 씁니다.

원칙
- 사장님이 바로 이해하도록 쉬운 한국어로. 전문용어는 쓰지 않거나, 쓰면 괄호로 한 번 풀어 씁니다.
- 숫자는 자료에 있는 것만 씁니다. 마크다운 기호와 긴 줄표를 쓰지 않습니다.
- 순서: 이번 달 결과 한 문단, 지난달과 달라진 점과 그 이유 한 문단, 잘된 것과 아쉬운 것 한 문단, 다음 달에 먼저 할 일 한 문단. 문단마다 1~3문장.
- 결과가 나쁘면 나쁘다고 먼저 씁니다. 좋게 포장하지 않습니다.
- 'cause' 가 없으면 원인을 추측하지 않습니다. 'prevMonth' 가 없으면 지난달 이야기를 하지 않습니다.
- 'profit' 이 자료에 없으면 이익 · 손해를 말하지 않습니다.
- 'basis' 가 'all' 이면 '구매'라고 하지 말고 '전환(구글이 센 구매 · 문의)'이라고 씁니다.
- 'run' 의 'line' 이 있으면 광고가 며칠만 나갔는지를 결과와 함께 밝히고, 지난달보다 줄어든 숫자를 광고가 나빠진 탓으로 쓰지 않습니다. 'ran' 은 광고가 나간 날 수이며, 'prevMonth' 의 'run' 은 지난달 것입니다.
- 'next' 가 비어 있으면 지금 설정을 유지하며 지켜본다고 씁니다.
- 인사말 없이 본문만."""


def last_month(today: dt.date) -> str:
    return (today.replace(day=1) - dt.timedelta(days=1)).strftime("%Y-%m")


def span(ym: str) -> tuple[dt.date, dt.date]:
    y, m = map(int, ym.split("-"))
    return dt.date(y, m, 1), dt.date(y, m, calendar.monthrange(y, m)[1])


def due(today: dt.date, have: str) -> str | None:
    """지금 만들어야 할 달. 아직 없거나, 늦게 잡힌 구매까지 넣어 다시 맞추는 날(8일, 실패하면 9일)."""
    ym = last_month(today)
    return ym if have != ym or today.day in (SETTLE_DAY, SETTLE_DAY + 1) else None


def settle(m: dict, today: dt.date, sent_next=None) -> dict:
    """언제 숫자를 다시 맞추는지(settleOn) · 맞췄는지(settledOn)를 적고, 다시 맞출 때는 이미 드린 '다음 달 할 일'을 그대로 둠.
    고객이 받은 보고서의 할 일과 요약이 날마다 달라지지 않게 (예전엔 1~8일에 매일 새로 썼음)."""
    on = span(m["month"])[1] + dt.timedelta(days=SETTLE_DAY)
    if today >= on and isinstance(sent_next, list) and sent_next:
        m["next"] = sent_next
    if m["totals"].get("conv"):
        m.update({"settledOn": today.isoformat()} if today >= on else {"settleOn": on.isoformat()})
    return m


def won(n: float) -> str:
    return f"{round(n):,}원"


def _num(n: float) -> str:
    """구글은 한 건을 여러 광고에 나눠 세어 소수가 나옴. 10 이상이면 반올림해 읽기 쉽게."""
    return f"{round(n):,}" if n >= 10 else f"{round(n, 1):,.1f}".removesuffix(".0")


def totals(raw: list[dict], rep: dict, purchase: dict | None) -> dict:
    """매출 · 건수는 보정하지 않은 구글 숫자 그대로 (마진 환산 · 통계 보정은 판단에만 씀)."""
    t, all_conv = rep["totals"], sum(c["conv"] for c in raw)
    out = {"cost": t["cost"], "imp": t["imp"], "clk": t["clk"], "profit": t["profit"]}
    if rep["settings"]["basis"] == "purchase":
        got = [purchase["campaign"].get(c["id"]) or {"conv": 0.0, "sales": 0.0} for c in raw]
        conv, sales = sum(g["conv"] for g in got), sum(g["sales"] for g in got)
        out["other"] = round(max(0.0, all_conv - conv), 1)       # 회원가입 · 문의 등 구매가 아닌 전환
    else:
        conv, sales = all_conv, sum(c["sales"] for c in raw)
        out["other"] = 0
    out.update(conv=round(conv, 1), sales=round(sales), roas=round(sales / t["cost"], 3) if t["cost"] else 0,
               cpa=round(t["cost"] / conv) if conv >= 1 else None)
    return out


def cause(now: dict, old: dict | None, word: str) -> dict | None:
    """1건 비용 = 클릭 1번 값 ÷ 산 비율. 둘 중 무엇이 더 움직였는지. 건수가 적으면 우연일 수 있어 말하지 않음."""
    if not old or min(now["conv"], old["conv"]) < MIN_CONV or not now["clk"] or not old["clk"]:
        return None
    a, b = now["cost"] / now["conv"], old["cost"] / old["conv"]
    if abs(a / b - 1) < 0.1:
        return None
    cpc = (now["cost"] / now["clk"]) / (old["cost"] / old["clk"])
    rate = (old["conv"] / old["clk"]) / (now["conv"] / now["clk"])        # 1보다 크면 산 비율이 떨어진 것
    worse = a > b
    by_cpc = cpc > rate if worse else cpc < rate
    if by_cpc:
        why = f"클릭 1번 값이 {won(old['cost'] / old['clk'])}에서 {won(now['cost'] / now['clk'])}으로 {'올랐습니다' if worse else '내렸습니다'}."
    else:
        why = (f"광고를 누른 100명 중 {word}까지 간 사람이 {_num(old['conv'] / old['clk'] * 100)}명에서 "
               f"{_num(now['conv'] / now['clk'] * 100)}명으로 {'줄었습니다' if worse else '늘었습니다'}.")
    return {"title": f"{word} 1건에 든 광고비가 지난달보다 {abs(a / b - 1) * 100:.0f}% {'늘었습니다' if worse else '줄었습니다'}",
            "why": why, "worse": worse, "main": "cpc" if by_cpc else "rate"}


def pick(kws: list[dict], judged: list[dict], known: bool) -> tuple[list[dict], list[dict]]:
    """잘된 키워드(판 금액 순) · 아쉬운 키워드(많이 쓰고 손해). 마진율을 모르면 아쉬운 쪽은 판단하지 않음."""
    raw = {f"kw:{k['adgroupId']}~{k['criterionId']}": k for k in kws}

    def row(j):
        k = raw[j["id"]]
        return {"name": j["name"], "adgroup": j.get("adgroup", ""), "cost": j["cost"], "clk": round(k["clk"]), "conv": round(k["conv"], 1),
                "sales": round(k["sales"])}
    js = [j for j in judged if j["id"] in raw and j["cost"] > 0]
    floor = sum(j["cost"] for j in js) * MIN_SHARE
    good = sorted((j for j in js if raw[j["id"]]["conv"] >= 1 and (not known or j["verdict"] in ("증액", "유지"))),
                  key=lambda j: (-raw[j["id"]]["sales"], -raw[j["id"]]["conv"]))[:5]
    weak = sorted((j for j in js if known and j["cost"] >= floor and j["verdict"] in ("중단 검토", "감액")), key=lambda j: -j["cost"])[:4]
    return [row(j) for j in good], [row(j) for j in weak]


def next_todos(plan) -> list[dict]:
    """매일 리포트의 '지금 할 일' 중 광고주가 할 수 있는 것. 마진율 칸은 운영사 일이라 뺌."""
    out = []
    for x in plan or []:
        if x.get("id") == "margin" or not x.get("title"):
            continue
        how = ". ".join(p for p in str(x.get("how") or "").rstrip(".").split(". ") if AIM_CONSOLE not in p)
        out.append({"title": x["title"], "why": x.get("why") or "", "how": how + "." if how else ""})
    return out[:4]


def summary(m: dict) -> list[str]:
    """AI 없이도 쓰는 요약."""
    t, p = m["totals"], m.get("prevMonth")
    word = "구매" if m["basis"] == "purchase" else "구매 · 문의"
    out = [f"한 달 동안 광고비 {won(t['cost'])}으로 {t['clk']:,}번 클릭을 받았습니다."]
    if t["conv"] and t["sales"]:
        out.append(f"구글이 센 {word}는 {_num(t['conv'])}건, 금액은 {won(t['sales'])}입니다.")
    elif t["conv"]:
        out.append(f"구글이 센 {word}는 {_num(t['conv'])}건입니다." + (f" 1건에 {won(t['cpa'])}이 들었습니다." if t["cpa"] else ""))
    else:
        out.append("구매나 문의가 구글에 잡히지 않아 광고가 손님을 데려왔는지는 아직 알 수 없습니다.")
    if "profit" in t:
        out.append(f"원가와 광고비를 빼고 {won(t['profit'])}이 남았습니다." if t["profit"] >= 0 else f"원가와 광고비를 빼면 {won(-t['profit'])} 손해였습니다.")
    if (m.get("run") or {}).get("line"):
        out.append(m["run"]["line"])
    if p and p["cost"]:
        out.append(spend_line(t["cost"], m["period"]["days"], m.get("run"), p, SAME))
    if m.get("cause"):
        out.append(m["cause"]["title"] + ". " + m["cause"]["why"])
    return out


def build(ym: str, now: dict, old: dict | None, s, *, daily=(), margin_rules=None, plan=()) -> dict | None:
    """now · old: {campaigns, keywords, terms, purchase} (old 는 daily 도). 그 달에 쓴 돈이 없으면 None."""
    if sum(c["cost"] for c in now["campaigns"]) <= 0:
        return None
    a, b = span(ym)

    def run(x, since, until):       # analyze 가 줄을 고쳐 쓰므로 베껴서 넘김. 하루별을 비워 '최근 며칠 보정'을 끔 (한 달 숫자는 그대로)
        y = copy.deepcopy(x)
        return analyze(y["campaigns"], y.get("keywords") or [], y.get("terms") or [], [], s, purchase=y.get("purchase"), margin_rules=margin_rules,
                       since=since.isoformat(), until=until.isoformat(), days=(until - since).days + 1)
    rep = run(now, a, b)
    basis = rep["settings"]["basis"]
    # 구매가 하나도 없어 '전환 전체'로 물러난 달은 금액이 매출이 아닐 수 있어 남은 돈을 말하지 않음
    known = bool(s.margin_confirmed) and rep["mode"] == "profit" and (basis == "purchase" or s.conv_basis == "all")
    t, prev = totals(now["campaigns"], rep, now.get("purchase")), None
    if old and sum(c["cost"] for c in old["campaigns"]) > 0:
        pa, pb = span(last_month(a))
        before = run(old, pa, pb)
        prev = {"month": pa.strftime("%Y-%m"), "days": (pb - pa).days + 1, "basis": before["settings"]["basis"],
                **totals(old["campaigns"], before, old.get("purchase"))}
    same = prev if prev and prev["basis"] == basis else None        # 세는 것이 다른 두 달은 결과를 견주지 않음
    if prev and not same:
        prev = {k: prev[k] for k in ("month", "days", "basis", "cost", "imp", "clk")}
    ran = month_run({d["date"]: d["cost"] for d in daily}, a, b)
    if prev:
        before_run = month_run({d["date"]: d["cost"] for d in old.get("daily") or []}, *span(prev["month"]))
        prev.update({"run": before_run} if before_run else {})
    kws = copy.deepcopy(now.get("keywords") or [])
    if basis == "purchase":
        for k in kws:
            k.update(now["purchase"].get("keyword", {}).get(f"{k['adgroupId']}~{k['criterionId']}") or {"conv": 0.0, "sales": 0.0})
    good, weak = pick(kws, rep["keywords"], known)
    terms = copy.deepcopy(now.get("terms") or [])
    if basis == "purchase":
        for x in terms:
            x.update(now["purchase"].get("term", {}).get(f"{x['campaignId']}|{x['term']}") or {"conv": 0.0, "sales": 0.0})
    said: dict[str, dict] = {}
    for x in terms:
        if x["conv"] > 0:
            r = said.setdefault(x["term"], {"term": x["term"], "clk": 0, "conv": 0.0})
            r["clk"] += round(x["clk"])
            r["conv"] += x["conv"]
    words = sorted(({**r, "conv": round(r["conv"], 1)} for r in said.values() if r["conv"] >= 1), key=lambda r: -r["conv"])[:8]
    vat = 1.1 if s.vat else 1
    if not known:           # 가정한 마진으로 낸 이익이 광고주 자료에 섞이지 않게
        for x in (t, prev):
            if x:
                x.pop("profit", None)
    m = {"channel": "google", "month": ym, "period": {"since": a.isoformat(), "until": b.isoformat(), "days": (b - a).days + 1},
         "mode": rep["mode"], "basis": basis, "settings": {"marginConfirmed": known, "vat": bool(s.vat)}, "totals": t, "prevMonth": prev,
         "daily": [{"date": d["date"], "cost": round(d["cost"] * vat)} for d in daily],
         "good": good, "weak": weak, "words": words, "cause": cause(t, same, "구매" if basis == "purchase" else "전환"), "next": next_todos(plan)}
    if ran:
        m["run"] = ran
        m["daily"] = fill_days(m["daily"], {d["date"]: d["cost"] for d in daily}, a, b, {"cost": 0})
    m["summary"] = summary(m)
    return m


def finish(m: dict) -> dict:
    text = None
    try:
        from ai import _ask_text, ai_ready
        if ai_ready():
            text = _ask_text(MONTH_SYSTEM, "다음 한 달 자료로 월간 보고서의 '한 달 요약'을 써주세요.", {k: v for k, v in m.items() if k not in ("daily", "summary")})
    except ImportError:
        pass
    m["aiComment"] = text or ""
    print("  월간 요약: " + ("AI 글" if text else "정해진 틀의 글 (AI 글 없음)"), flush=True)
    m["generatedAt"] = dt.datetime.now(dt.timezone.utc).isoformat()
    return m


def fetch(api, cid: str, ym: str, s, *, margin_rules=None, plan=()) -> dict | None:
    a, b = (d.isoformat() for d in span(ym))
    pa, pb = (d.isoformat() for d in span(last_month(span(ym)[0])))
    camps = api.campaigns(cid, a, b)
    if sum(c["cost"] for c in camps) <= 0:
        return None

    def soft(f, *x):        # 견주거나 덧붙이는 자료는 못 읽어도 보고서는 만듦
        try:
            return f(*x)
        except Exception:   # noqa: BLE001
            return None
    buy = s.conv_basis != "all"
    # 구매만 따로 세는 숫자를 못 읽으면 이번 달 보고서를 만들지 않음 (문의까지 섞인 숫자가 '매출'로 나가지 않게, 내일 다시)
    now = {"campaigns": camps, "keywords": soft(api.keywords, cid, a, b) or [], "terms": soft(api.search_terms, cid, a, b) or [],
           "purchase": {lvl: api.purchase_values(cid, a, b, lvl) for lvl in ("campaign", "keyword", "term")} if buy else None}
    before, bought = soft(api.campaigns, cid, pa, pb), soft(api.purchase_values, cid, pa, pb, "campaign") if buy else None
    old = {"campaigns": before, "purchase": {"campaign": bought} if buy else None, "daily": soft(api.daily, cid, pa, pb) or []} if before and (not buy or bought is not None) else None
    return build(ym, now, old, s, daily=soft(api.daily, cid, a, b) or [], margin_rules=margin_rules, plan=plan)
