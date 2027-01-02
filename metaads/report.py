"""메타 리포트 → AI 코멘트 · 기본 요약 · 웹페이지(HTML).

AI 는 네이버 리포트와 같은 연결(naverads/ai.py: API 키 또는 ID 페더레이션)을 씁니다.
AI 를 못 쓰면 규칙으로 만든 기본 요약을 넣습니다.
"""

from __future__ import annotations

import html
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "naverads"))

from analyze import pct, won  # noqa: E402

META_SYSTEM = """당신은 한국 온라인 광고 대행사의 시니어 퍼포먼스 마케터입니다.
광고주(쇼핑몰·소상공인 사장님)에게 보내는 '메타(인스타그램·페이스북) 광고 코멘트'를 씁니다.

원칙
- 사장님이 바로 이해하도록 쉬운 한국어로. 전문용어(ROAS, CTR, 빈도 등)는 쓰면 괄호로 한 번 풀어 씁니다.
- 숫자는 주어진 데이터에 있는 것만 씁니다. 지어내지 않습니다.
- 마크다운 기호(**, #, `)를 쓰지 않습니다. 목록은 줄 앞에 '- '만 씁니다.
- 매출이 아니라 '실제로 남은 돈(이익)' 기준으로 판단합니다.
- 메타 화면의 매출에는 광고를 '보기만 하고' 산 구매가 섞여 있습니다. 이 리포트는 '누르고 산' 구매만 인정했다는 점을 필요하면 짧게 설명합니다.
- 판단 단위는 광고(소재)와 광고세트입니다. 예산은 광고세트에 걸려 있으니 예산 이야기는 광고세트 이름으로 합니다.
- 지친 소재(같은 사람에게 너무 자주 보여 클릭률이 떨어진 소재)가 있으면 '같은 메시지, 새 이미지·영상'으로 교체를 권합니다.
- 메타는 예산을 한 번에 크게 바꾸면 학습이 다시 시작되므로, 늘리거나 줄일 때 20% 이내로 나눠서 하라고 권합니다.
- 코멘트는 제안으로 씁니다. "~를 추천드립니다", "~를 검토해보세요" 처럼. (실제 적용은 고객사가 고른 방식대로 별도로 합니다)
- 형식: 인사 없이 바로 본문. 4~6개의 짧은 문단 또는 글머리표. 마지막 줄은 이번 주 가장 중요한 할 일 1가지.
- '이상신호'가 있으면 첫 문단과 마지막 할 일에 그것부터 씁니다. 광고가 멈췄으면 '운영 중'이라고 쓰지 않습니다.
- '상담신청'이 있으면 그 광고는 구매가 아니라 신청 건수와 신청 1건당 비용(건당 비용)으로 말합니다. 신청 1건 가치가 '추정'이면
  이익 금액은 말하지 말고, 평균보다 싸게 · 비싸게 받는 소재로 비교합니다. 계약률과 계약 금액을 알려 주면 이익까지 계산할 수 있다고 한 번만 권합니다.
- '전문가진단'의 '할일'이 있으면 그 원인과 방법을 우선해서 씁니다. 거기 없는 원인을 지어내지 않습니다. '새소재시험'이 '더 보기'인 소재는 끄거나 늘리라고 하지 않습니다. 원인이 비어 있으면 원인을 추측하지 않습니다.
- 노출 위치 · 나이별 평균 비용이 비싸다는 이유만으로 그 위치 · 나이를 빼라고 권하지 않습니다 (메타가 다음 1건이 싼 곳으로 알아서 나눕니다).
- '판단방식'이 전환 추적 없음이면 이익·손해를 말하지 말고, 메타 픽셀·전환 API 설정을 권한 뒤 클릭 효율로만 씁니다."""

MONTH_SYSTEM = """당신은 한국 온라인 광고 대행사의 시니어 퍼포먼스 마케터입니다.
광고주(쇼핑몰 · 소상공인 사장님)에게 드리는 메타(인스타그램 · 페이스북) 월간 보고서의 '한 달 요약'을 씁니다.

원칙
- 사장님이 바로 이해하도록 쉬운 한국어로. 전문용어는 쓰지 않거나, 쓰면 괄호로 한 번 풀어 씁니다.
- 숫자는 자료에 있는 것만 씁니다. 마크다운 기호와 긴 줄표를 쓰지 않습니다.
- 순서: 이번 달 결과 한 문단, 지난달과 달라진 점과 그 이유 한 문단, 잘된 것과 아쉬운 것 한 문단, 다음 달에 먼저 할 일 한 문단. 문단마다 1~3문장.
- 결과가 나쁘면 나쁘다고 먼저 씁니다. 좋게 포장하지 않습니다.
- 'cause' 가 없으면 원인을 추측하지 않습니다. 'prevMonth' 가 없으면 지난달 이야기를 하지 않습니다.
- 'profit' 이 자료에 없으면 이익 · 손해를 말하지 않습니다 (marginConfirmed 가 false 인 경우).
- 'gaps' 가 있으면 그 기간에 구매(lead 가 true 면 상담 신청)가 기록되지 않아 실제 결과는 더 많았을 수 있다고 밝히고, 결과가 줄어든 것을 광고 탓으로 쓰지 않습니다.
- 'run' 의 'line' 이 있으면 광고가 며칠만 나갔는지를 결과와 함께 밝히고, 지난달보다 줄어든 숫자를 광고가 나빠진 탓으로 쓰지 않습니다. 'ran' 은 광고가 나간 날 수이며, 'prevMonth' 의 'run' 은 지난달 것입니다.
- 'next' 가 비어 있으면 지금 설정을 유지하며 지켜본다고 씁니다.
- 노출 위치 · 나이의 평균 비용만 보고 빼자고 하지 않습니다.
- 인사말 없이 본문만."""

KEYS = ("name", "adgroup", "cost", "clk", "sales", "metaSales", "profit", "realRoas", "ctr", "leads", "cpl", "verdict", "note")


def margin_known(rep: dict) -> bool:
    return rep["settings"].get("marginConfirmed", True) is not False


def payload(rep: dict) -> dict:
    known = margin_known(rep)
    pick = lambda x: {k: x[k] for k in KEYS if k in x and (known or k != "profit")}
    return {
        **({} if known else {"마진율_확인전": "마진율을 아직 고객에게 확인하지 않아 30%로 가정한 값입니다. 이익 · 손해 · 손익분기 금액이나 판정을 말하지 말고, 마진율을 알려 주면 정확해진다고만 쓰세요."}),
        "판단방식": "실제 이익 기준 (누르고 산 구매만 인정)" if rep["mode"] == "profit" else "전환 추적 없음 — 클릭 효율로만 판단",
        "이상신호": [{"제목": a["title"], "내용": a["detail"]} for a in rep.get("alerts") or []],
        "기간": rep["period"],
        "설정": rep["settings"],
        "손익분기ROAS": rep["breakEvenRoas"] if known else None,
        "합계": rep["totals"] if known else {k: v for k, v in rep["totals"].items() if k not in ("profit", "leadProfit")},
        "판정별_소재수": rep["byVerdict"],
        "손해중인광고비": rep["lossCost"],
        "하루절약가능액": rep["saving"],
        "광고세트": [pick(x) for x in rep["adsets"][:10]],
        "소재": [pick(x) for x in rep["ads"][:15]],
        "지친소재": rep["fatigue"],
        "상담신청": ({**rep["leads"], "신청1건가치": "직접 입력" if rep["leads"]["valueSource"] == "manual" else "추정(평균 신청 단가 기준)"}
                    if rep.get("leads") else None),
        "예산옮기기": rep["budgetMoves"],
        "전문가진단": ({"할일": dx["todo"], "좋아진원인": dx["good"], "많이팔린자리": dx["placeNote"], "많이팔린사람": dx["peopleNote"],
                    "새소재시험": [{"소재": t["name"], "판정": {"win": "이김", "lose": "짐", "wait": "더 보기"}[t["state"]], "설명": t["note"]} for t in dx.get("trials") or []]}
                  if (dx := rep.get("diagnosis")) else None),
        "알림": rep["insights"],
        "광고하는페이지": [{"이름": p.get("name", ""), "팔로워": p.get("followers", 0)} for p in rep.get("pages") or []],
    }


def lead_only(t: dict) -> bool:
    """상담 신청을 받으려고 광고하는 계정: '매출 0원 · 수익률 0%'는 사실이 아니라 세지 않은 것이라 말하지 않음."""
    return bool(t["cost"]) and not t["sales"] and not t.get("metaSales") and t.get("leadCost", 0) >= t["cost"] / 2


def rule_comment(rep: dict) -> list[str]:
    """AI 없이도 보낼 수 있는 기본 요약."""
    t = rep["totals"]
    lines = []
    if lead_only(t):
        lines.append(f"- 최근 {rep['period']['days']}일 메타 광고비 {won(t['cost'])}.")
    elif rep["mode"] == "profit":
        lines.append(f"- 최근 {rep['period']['days']}일 메타 광고비 {won(t['cost'])}, 누르고 산 매출 {won(t['sales'])} "
                     f"(실제 ROAS {pct(t['realRoas'])}" + (f", 손익분기 {pct(rep['breakEvenRoas'])})." if margin_known(rep) else ")."))
        if not margin_known(rep):
            lines.append("- 마진율을 아직 넣지 않아 이익은 말씀드리지 않고, 마진율과 상관없이 맞는 제안만 올립니다"
                         + (f" (마진율을 넣으면 볼 판단 {rep['marginHeld']}건은 미룸)." if rep.get("marginHeld") else "."))
        else:
            lines.append(f"- 실제로 남은 돈: {won(t['profit'])}." if t["profit"] >= 0 else f"- 실제로는 {won(-t['profit'])} 손해입니다.")
        if t["viewSales"]:
            lines.append(f"- 메타 화면 매출 {won(t['metaSales'])} 중 {won(t['viewSales'])}은 '보기만 하고 산' 구매라 빼고 계산했습니다.")
    else:
        lines.append("- 구매 전환이 잡히지 않아 이익을 계산할 수 없습니다. 메타 픽셀·전환 API 설정을 먼저 권합니다.")
    ld = rep.get("leads")
    if ld and not ld["count"]:
        lines.append(f"- 상담 신청은 아직 없습니다 (신청 광고비 {won(ld['cost'])}).")
    elif ld:
        lines.append(f"- 상담 신청 {round(ld['count']):,}건, 신청 1건당 {won(ld['cpl'])} (신청 광고비 {won(ld['cost'])}).")
    for m in rep["budgetMoves"][:3]:
        lines.append(f"- 예산 옮기기: {m['from']} → {m['to']} 하루 {won(m['perDay'])}.")
    for f in rep["fatigue"][:3]:
        lines.append(f"- 지친 소재 '{f['name']}': 새 이미지·영상으로 교체를 권합니다.")
    stop = [a["name"] for a in rep["ads"] if a["verdict"] == "중단 검토"][:3]
    if stop:
        lines.append("- 끄기 검토: " + ", ".join(stop))
    return lines


def ai_comment(rep: dict) -> str | None:
    try:
        from ai import _ask_text, ai_ready
    except ImportError:          # anthropic 패키지가 없는 곳
        return None
    if not ai_ready():
        return None
    return _ask_text(META_SYSTEM, "다음 메타 광고 분석 데이터로 이번 코멘트를 써주세요.", payload(rep))


# ───────── 웹페이지 ─────────
BADGE = {"증액": "#16a34a", "유지": "#2563eb", "감액": "#d97706", "중단 검토": "#dc2626", "판단 보류": "#64748b"}


def _e(x) -> str:
    return html.escape(str(x))


def _note(r: dict) -> str:
    return f"<div class=note>{_e(r['note'])}</div>" if r.get("note") else ""


def _result(r: dict) -> str:
    if r.get("isLead"):
        cpl = f"<div class=sub>건당 {won(r['cpl'])}</div>" if r.get("cpl") else ""
        return f"신청 {round(r.get('leads', 0)):,}건{cpl}"
    return f"{won(r['sales'])}<div class=sub>메타 표시 {won(r.get('metaSales', r['sales']))}</div>"


def _money(r: dict, guessed: bool, known: bool = True) -> str:
    """신청 가치를 추정했으면 신청 광고의 ROAS · 이익은 진짜 돈이 아니라 '—' (판정은 건당 비용 비교로 함)."""
    if r.get("isLead") and guessed:
        return "<td class=n>—</td><td class=n>—<div class=sub>건당 비용으로 비교</div></td>"
    return f"<td class=n>{pct(r['realRoas'])}</td><td class=n>{won(r['profit']) if known else '-'}</td>"


def _table(rows: list[dict], label: str, guessed: bool = False, known: bool = True) -> str:
    body = "".join(
        f"<tr><td>{_e(r['name'])}<div class=sub>{_e(r.get('adgroup', '')) if r['level'] == 'ad' else _e(r.get('campaign', ''))}</div></td>"
        f"<td class=n>{won(r['cost'])}</td><td class=n>{r['clk']:,}</td><td class=n>{_result(r)}</td>"
        f"{_money(r, guessed, known)}"
        f"<td><span class=badge style='background:{BADGE.get(r['verdict'], '#64748b')}'>{_e(r['verdict'])}</span>"
        f"<div class=sub>{_e(r['action'])}</div>{_note(r)}</td></tr>"
        for r in rows)
    return (f"<table><thead><tr><th>{label}</th><th>광고비</th><th>링크 클릭</th><th>인정 매출 · 신청</th>"
            f"<th>실제 ROAS</th><th>실제 이익</th><th>판정</th></tr></thead><tbody>{body}</tbody></table>")


MODE_TEXT = {"approve": "담당자가 확인 버튼을 눌러야 적용", "auto": "매일 자동 적용", "off": "제안만 (적용 안 함)"}


def _plan(rep: dict) -> str:
    plan = rep.get("plan")
    if plan is None:
        return ""
    if not plan:
        return "<h2>적용할 변경</h2><div class=card>오늘은 바꿀 것이 없습니다.</div>"
    state = "적용함" if rep.get("applied") else "아직 적용 안 함"
    rows = []
    for x in plan:
        what = {"campaign": "캠페인", "adset": "광고세트"}.get(x["level"], "소재")
        if x["skip"]:
            change, res = "-", f"<span class=sub>건너뜀: {_e(x['skip'])}</span>"
        elif x["kind"] == "pause":
            change, res = "켜짐 → <b>꺼짐</b>", _e(x.get("result", state))
        else:
            b, a = x["before"]["daily_budget"], x["after"]["daily_budget"]
            change, res = f"하루 {b:,} → <b>{a:,}</b>", _e(x.get("result", state))
        rows.append(f"<tr><td>{_e(x['name'])}<div class=sub>{what}</div></td><td>{_e(x['why'])}</td>"
                    f"<td class=n>{change}</td><td>{res}</td></tr>")
    return (f"<h2>적용할 변경 · {_e(MODE_TEXT.get(rep.get('applyMode'), ''))}</h2>"
            "<div class=scroll><table><thead><tr><th>대상</th><th>이유</th><th>변경</th><th>결과</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table></div>"
            "<p class=sub>안전장치: 켜져 있는 것만 · 최근 3일 안에 바뀐 것은 기다림 · 예산은 한 번에 20% 이내 · "
            "한 번에 10건까지 · 바꾸기 전 값을 기록해 되돌릴 수 있음.</p>")


def _pages(rep: dict) -> str:
    """광고하는 페이지 줄 (pages_read_engagement 로 읽은 이름 · 팔로워 수)."""
    pages = rep.get("pages") or []
    if not pages:
        return ""
    items = " · ".join(f"{_e(p.get('name', ''))} (팔로워 {int(p.get('followers') or 0):,}명)" for p in pages)
    return f"<div class=sub>광고하는 페이지: {items}</div>"


def build_html(rep: dict, comment_lines: list[str], ai_used: bool) -> str:
    t, acct = rep["totals"], rep.get("account") or {}
    demo = "<div class=demo>연습용 가상 데이터입니다. 실제 광고 성과가 아닙니다.</div>" if acct.get("demo") else ""
    ld = rep.get("leads")
    guessed = bool(ld and ld["valueSource"] != "manual")
    kpis = [("광고비", won(t["cost"]), "부가세 포함" if rep["settings"]["vat"] else "")]
    if t.get("buyCost", t["cost"]) > 0:
        kpis += [("인정 매출", won(t["sales"]), "광고를 누르고 산 구매"),
                 ("실제 ROAS", pct(t["realRoas"]), "구매 광고만 · " + (f"손익분기 {pct(rep['breakEvenRoas'])}" if margin_known(rep) else "손익분기는 마진율 확인 뒤"))]
    if ld:
        kpis.append(("상담 신청", f"{round(ld['count']):,}건", f"건당 {won(ld['cpl'])}"))
    kpis.append(("실제 이익", won(t["profit"]) if margin_known(rep) else "마진 확인 전",
                 f"마진 {rep['settings']['margin']:g}% 기준" + (" · 신청 가치 추정이라 신청 광고는 제외" if ld and ld["valueSource"] != "manual" else "")))
    kpi_html = "".join(f"<div class=kpi><div class=k>{a}</div><div class=v>{b}</div><div class=sub>{c}</div></div>"
                       for a, b, c in kpis)
    gap = ""
    if t["viewSales"]:
        gap = (f"<div class=box><b>메타 화면 매출 {won(t['metaSales'])} (ROAS {pct(t['metaRoas'])})</b> 중 "
               f"<b>{won(t['viewSales'])}</b>({pct(t['viewShare'])})는 광고를 <b>보기만 하고</b> 산 구매입니다. "
               "광고가 없어도 샀을 사람이 섞여 있어 이 리포트에서는 뺐습니다.</div>")
    ins = "".join(f"<li><b>🚨 {_e(a['title'])}</b><br>{_e(a['detail'])}</li>" for a in rep.get("alerts", []))
    ins += "".join(f"<li><b>{_e(i['title'])}</b><br>{_e(i['detail'])}</li>" for i in rep["insights"])
    comment = "<br>".join(_e(x) for x in comment_lines)
    return f"""<!doctype html><html lang=ko><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>메타 광고 리포트</title><style>
body{{font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;background:#f8fafc;color:#0f172a;margin:0;padding:24px 16px}}
.wrap{{max-width:1000px;margin:auto}} h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:17px;margin:28px 0 10px}}
.sub{{color:#64748b;font-size:12px}} .note{{color:#b45309;font-size:12px;margin-top:2px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px;margin:16px 0}}
.kpi,.box,.card{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:14px}}
.k{{color:#64748b;font-size:13px}} .v{{font-size:22px;font-weight:700;margin:4px 0}}
.box{{background:#fff7ed;border-color:#fed7aa;font-size:14px;line-height:1.6}}
.demo{{background:#fef9c3;border:1px solid #fde047;border-radius:8px;padding:8px 12px;margin:10px 0;font-size:14px}}
.card{{line-height:1.7;font-size:14px}} ul{{padding-left:18px;line-height:1.6;font-size:14px}} li{{margin-bottom:8px}}
table{{width:100%;border-collapse:collapse;background:#fff;font-size:13px;border:1px solid #e2e8f0;border-radius:12px;overflow:hidden}}
th,td{{padding:9px 8px;border-bottom:1px solid #f1f5f9;text-align:left;vertical-align:top}} th{{background:#f1f5f9;font-weight:600}}
.n{{text-align:right;white-space:nowrap}} .badge{{color:#fff;border-radius:6px;padding:2px 8px;font-size:12px;white-space:nowrap}}
.scroll{{overflow-x:auto}}
</style></head><body><div class=wrap>
<h1>메타 광고 리포트 · {_e(acct.get('name', ''))}</h1>
{_pages(rep)}<div class=sub>{_e(rep['period']['since'])} ~ {_e(rep['period']['until'])} ({rep['period']['days']}일) · {'제안 + 적용' if rep.get('plan') is not None else '광고 설정은 바꾸지 않고 추천만 합니다'}</div>
{demo}<div class=kpis>{kpi_html}</div>{gap}
<h2>{'AI 코멘트' if ai_used else '요약'}</h2><div class=card>{comment}</div>
<h2>꼭 볼 것</h2><ul>{ins or '<li>특별한 알림이 없습니다.</li>'}</ul>
{_plan(rep)}
<h2>광고세트 (예산 단위)</h2><div class=scroll>{_table(rep['adsets'], '광고세트', guessed, margin_known(rep))}</div>
<h2>광고 소재</h2><div class=scroll>{_table(rep['ads'], '소재', guessed, margin_known(rep))}</div>
<p class=sub>판정: 실제 ROAS 가 손익분기의 1.3배 이상 증액, 1~1.3배 유지, 0.7~1배 감액, 그 아래 중단 검토. 결과가 적어 우연일 수 있으면 증액 대신 유지, 중단 검토 대신 감액. 링크 클릭 {rep['settings']['minClicks']}회 미만은 판단 보류.</p>
</div></body></html>"""
