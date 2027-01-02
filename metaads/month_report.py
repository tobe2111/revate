"""메타 월간 보고서 자료: 한 달을 통째로 다시 읽어, 지난달과 견주고, 왜 그랬는지와 다음 달 할 일까지.

광고주에게 그대로 드리는 문서라 마진율 · 내부 판정 기준은 싣지 않음. 마진율을 모르면 남은 돈도 말하지 않음.
구매는 광고를 누르고 7일 뒤까지 잡히므로, 다음 달 8일에 한 번 더 만들어 숫자를 맞춤 (네이버 · 구글과 같은 날).
"""

from __future__ import annotations

import calendar
import datetime as dt

import diagnose as dg
from analyze_meta import analyze
from idle_days import fill_days, month_run, spend_line
from report import MONTH_SYSTEM, lead_only, won

SETTLE_DAY = 8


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
    if m["totals"].get("conv") or m["totals"].get("leads"):
        m.update({"settledOn": today.isoformat()} if today >= on else {"settleOn": on.isoformat()})
    return m


def totals(rep: dict) -> dict:
    t = rep["totals"]
    return {**{k: t[k] for k in ("cost", "imp", "clk", "sales", "profit", "realRoas", "buyCost", "leadCost")},
            "conv": round(sum(a["conv"] for a in rep["ads"] if not a.get("isLead"))),
            "leads": round((rep.get("leads") or {}).get("count", 0)), "cpl": (rep.get("leads") or {}).get("cpl")}


def _row(a: dict, known: bool) -> dict:
    out = {k: a.get(k) for k in ("name", "adgroup", "campaign", "cost", "clk", "conv", "sales", "realRoas", "ctr", "leads", "cpl", "isLead")}
    return {**out, "profit": a["profit"]} if known and not a.get("isLead") else out


def pick(rep: dict, known: bool) -> tuple[list[dict], list[dict]]:
    """잘된 소재 · 아쉬운 소재 (3개씩). 마진율을 모르면 아쉬운 쪽은 판단하지 않음."""
    ads = [a for a in rep["ads"] if a["cost"] > 0]
    def score(a):       # 신청 광고는 1건 비용이 쌀수록, 구매 광고는 광고비 대비 매출이 클수록
        return -(a.get("cpl") or 9e9) if a.get("isLead") else a["realRoas"]
    good = []
    for lead in (False, True):
        same = sorted((a for a in ads if bool(a.get("isLead")) == lead and (a.get("leads") if lead else a["conv"]) and
                       (a["verdict"] in ("증액", "유지") or (not known and not lead))), key=score, reverse=True)
        good += same[:3]
    floor = sum(a["cost"] for a in ads) * dg.MIN_SHARE        # 거의 안 쓴 소재를 아쉬웠다고 하지 않음
    weak = sorted((a for a in ads if a["cost"] >= floor and a["verdict"] in ("중단 검토", "감액") and (known or a.get("isLead"))), key=lambda a: -a["cost"])
    good = sorted(good, key=lambda a: -a["cost"])[:4]
    return [_row(a, known) for a in good], [_row(a, known) for a in weak[:3]]


FIRST = {"cpm": "노출 단가부터 낮추기", "ctr": "새 소재부터 넣기", "cvr": "누른 뒤 화면부터 점검하기"}


def next_todos(c: dict | None, todo) -> list[dict]:
    """다음 달 할 일: 한 달 비용이 오른 가장 큰 원인을 맨 앞에. 최근 7일로 본 원인(cause)은 기간이 달라 뺌."""
    head = [{"title": FIRST[c["main"]], "why": "이번 달 1건 비용이 오른 가장 큰 원인입니다.", "how": dg.cause_text(c)["how"]}] if c and c.get("worse") else []
    return (head + [{k: x[k] for k in ("title", "why", "how")} for x in todo if x.get("type") not in ("cause", "health")])[:4]


def summary(m: dict) -> list[str]:
    """AI 없이도 쓰는 요약."""
    t, p, known = m["totals"], m.get("prevMonth"), m["settings"]["marginConfirmed"]
    out = [f"한 달 동안 광고비 {won(t['cost'])}으로 {t['clk']:,}번 클릭을 받았습니다."]
    if m["mode"] == "profit" and not lead_only(t):
        out.append(f"광고로 생긴 매출은 {won(t['sales'])}이고, 구매는 {t['conv']:,}건입니다.")
        if known:
            out.append(f"원가와 광고비를 빼고 {won(t['profit'])}이 남았습니다." if t["profit"] >= 0 else f"원가와 광고비를 빼면 {won(-t['profit'])} 손해였습니다.")
    if t["leads"]:
        out.append(f"상담 신청은 {t['leads']:,}건, 1건에 {won(t['cpl'] or 0)}이 들었습니다.")
    if (m.get("run") or {}).get("line"):
        out.append(m["run"]["line"])
    if p and p["cost"]:
        out.append(spend_line(t["cost"], m["period"]["days"], m.get("run"), p))
    if m.get("gaps"):
        out.append("구매나 상담 신청이 기록되지 않은 날이 있어, 실제 결과는 이보다 많았을 수 있습니다.")
    if m.get("cause"):
        out.append(m["cause"]["title"] + ". " + m["cause"]["why"])
    return out


def build(ym: str, daily: list[dict], now: list[dict], old: list[dict], s, *, basis: str = "click", account: dict | None = None,
          place=(), people=(), todo=(), old_costs: dict | None = None) -> dict | None:
    """daily: 그 달 하루별 행, now/old: 그 달 · 전달 합계 행 (광고별), old_costs: 전달 하루별 광고비."""
    if not daily:
        return None
    a, b = span(ym)
    rep = analyze(daily, [], [], s, basis=basis, since=a.isoformat(), until=b.isoformat(), account=account)
    tr = rep.get("tracking") or {}
    gaps = list(tr.get("gaps") or []) + ([{"since": tr["since"], "until": b.isoformat(), "lead": bool(tr.get("lead"))}] if tr.get("suspect") and not tr.get("ratio") else [])
    known, days = bool(s.margin_confirmed), (b - a).days + 1
    rep["period"]["days"] = days
    d = dg.diagnose(rep, now, old, place=place, people=people, basis=basis, vat=s.vat)
    if gaps:                # 기록이 빠진 달을 지난달과 견주면 '누른 뒤 화면이 나빠졌다'는 틀린 원인이 나옴
        d["cause"] = None
    prev = None
    if old:
        before = analyze(old, [], [], s, basis=basis, find_gaps=False)
        pa, pb = span(last_month(a))
        prev = {"month": pa.strftime("%Y-%m"), "days": (pb - pa).days + 1, **totals(before)}
        before_run = month_run(old_costs or {}, pa, pb)
        prev.update({"run": before_run} if before_run else {})
    costs: dict[str, float] = {}
    for x in daily:
        costs[x["date"]] = costs.get(x["date"], 0) + x["spend"]
    ran = month_run(costs, a, b)
    good, weak = pick(rep, known)
    m = {"channel": "meta", "month": ym, "period": rep["period"], "mode": rep["mode"], "kind": d["kind"], "currency": (account or {}).get("currency") or "KRW", "settings": {"marginConfirmed": known},
         "totals": totals(rep), "prevMonth": prev, "daily": [{k: x[k] for k in ("date", "cost", "sales", "leads", "profit")} for x in rep["daily"]],
         "good": good, "weak": weak, "gaps": gaps, "cause": dg.cause_text(d["cause"], "지난달"), "place": d["place"], "people": d["people"],
         "placeNote": d["placeNote"], "peopleNote": d["peopleNote"], "next": next_todos(d["cause"], todo)}
    if not known:       # 광고주에게 가는 자료에 가정한 마진으로 낸 이익이 섞이지 않게 자료에서부터 뺌
        for x in [m["totals"], *m["daily"], *([prev] if prev else [])]:
            x.pop("profit", None)
    if ran:
        m["run"] = ran
        m["daily"] = fill_days(m["daily"], costs, a, b, {"cost": 0, "sales": 0, "leads": 0, **({"profit": 0} if known else {})})
    m["summary"] = summary(m)
    return m


def finish(m: dict) -> dict:
    text = None
    try:
        from ai import _ask_text, ai_ready
        if ai_ready():
            text = _ask_text(MONTH_SYSTEM, "다음 한 달 자료로 월간 보고서의 '한 달 요약'을 써주세요.", {k: v for k, v in m.items() if k != "daily"})
    except ImportError:
        pass
    m["aiComment"] = text or ""
    print("  월간 요약: " + ("AI 글" if text else "정해진 틀의 글 (AI 글 없음)"), flush=True)
    m["generatedAt"] = dt.datetime.now(dt.timezone.utc).isoformat()
    return m


def fetch(api, acct: str, ym: str, s, basis: str, account: dict, todo) -> dict | None:
    a, b = span(ym)
    pa, pb = span(last_month(a))
    daily = api.daily_ad_rows(acct, a.isoformat(), b.isoformat())
    if not daily:
        return None

    def soft(f, *x):        # 견주는 자료는 못 읽어도 보고서는 만듦
        try:
            return f(*x)
        except Exception:   # noqa: BLE001
            return []
    spent = soft(api.daily_spend, acct, pa.isoformat(), pb.isoformat())
    return build(ym, daily, api.window_ad_rows(acct, a.isoformat(), b.isoformat()), soft(api.window_ad_rows, acct, pa.isoformat(), pb.isoformat()),
                 s, basis=basis, account=account, todo=todo, old_costs=spent if isinstance(spent, dict) else None,
                 place=soft(api.segment_rows, acct, a.isoformat(), b.isoformat(), "publisher_platform,platform_position"),
                 people=soft(api.segment_rows, acct, a.isoformat(), b.isoformat(), "age,gender"))
