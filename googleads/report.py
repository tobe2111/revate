"""구글 리포트 → AI 코멘트 · 기본 요약 · 웹페이지(HTML).

AI 는 네이버 리포트와 같은 연결(naverads/ai.py: API 키 또는 ID 페더레이션)을 씁니다.
AI 를 못 쓰면 규칙으로 만든 기본 요약을 넣습니다.
"""

from __future__ import annotations

import html
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "naverads"))

from analyze import pct, won  # noqa: E402
from analyze_google import show  # noqa: E402

GOOGLE_SYSTEM = """당신은 한국 온라인 광고 대행사의 시니어 퍼포먼스 마케터입니다.
광고주(쇼핑몰·소상공인 사장님)에게 보내는 '구글 광고 코멘트'를 씁니다.

원칙
- 사장님이 바로 이해하도록 쉬운 한국어로. 전문용어(ROAS, 목표 광고 수익률, 실적 최대화 등)는 쓰면 괄호로 한 번 풀어 씁니다.
- 숫자는 주어진 데이터에 있는 것만 씁니다. 지어내지 않습니다.
- 마크다운 기호(**, #, `)와 긴 줄표를 쓰지 않습니다. 목록은 줄 앞에 '- '만 씁니다.
- 매출이 아니라 '실제로 남은 돈(이익)' 기준으로 판단합니다.
- 구글은 등록한 키워드와 다른 검색어에도 광고가 나갑니다. '돈만 쓰는 검색어'가 있으면 제외 키워드로 막자고 권합니다.
- 구글 자동 입찰 캠페인은 입찰가를 구글이 정합니다. 이런 캠페인은 입찰가가 아니라 목표 광고 수익률이나 예산으로 조정한다고 설명합니다.
- 목표 광고 수익률은 크게 바꾸면 구글이 학습을 다시 시작하므로 조금씩 바꾼다고 설명합니다.
- 제안은 담당자가 확인한 뒤 반영합니다. "~를 반영할 예정입니다", "~를 추천드립니다" 처럼 씁니다.
- 형식: 인사 없이 바로 본문. 4~6개의 짧은 문단 또는 글머리표. 마지막 줄은 이번 주 가장 중요한 할 일 1가지.
- '할일순서'가 있으면 그 순서를 따릅니다. 마지막 줄의 '가장 중요한 할 일'은 '할일순서'의 첫 번째입니다.
- '이상신호'가 있으면 첫 문단에 그것부터 씁니다. 광고가 멈췄으면 '운영 중'이라고 쓰지 않습니다.
- '판단방식'이 전환 추적 없음이면 이익·손해를 말하지 말고, 구글 태그(전환 추적) 설정을 권한 뒤 클릭 효율로만 씁니다."""


def margin_known(rep: dict) -> bool:
    return rep["settings"].get("marginConfirmed", True) is not False


KEYS = ("name", "campaign", "cost", "clk", "sales", "googleSales", "profit", "realRoas", "verdict", "note",
        "channelKo", "biddingKo", "lostBudget")


def payload(rep: dict) -> dict:
    money = margin_known(rep) and rep["mode"] == "profit"
    pick = lambda x: {k: x[k] for k in KEYS if k in x and (money or k != "profit")}
    return {
        "판단방식": "실제 이익 기준" if rep["mode"] == "profit" else "전환 추적 없음, 클릭 효율로만 판단",
        **({} if margin_known(rep) else {"마진율_확인전": "마진율을 아직 고객에게 확인하지 않아 25%로 가정한 값입니다. 이익 · 손해 · 손익분기 금액이나 판정을 "
                                      "사실처럼 말하지 말고, 마진율을 알려 달라고 한 번 권하세요."}),
        "이상신호": [{"제목": a["title"], "내용": a["detail"]} for a in rep.get("alerts") or []],
        "기간": rep["period"],
        "설정": rep["settings"],
        "손익분기ROAS": rep["breakEvenRoas"],
        "합계": rep["totals"] if money else {k: v for k, v in rep["totals"].items() if k != "profit"},
        "판정별_키워드수": rep["byVerdict"],
        "손해중인광고비": rep["lossCost"],
        "캠페인": [pick(x) for x in rep["campaigns"][:10]],
        "키워드": [pick(x) for x in rep["keywords"][:15]],
        "돈만쓰는검색어": rep["wasteTerms"][:10],
        "제안": [{"할일": p["label"], "대상": p["name"], "전": show(p["unit"], p["before"]) if p["before"] != "" else "없음",
                "후": show(p["unit"], p["after"]), "이유": p["reason"]} for p in rep["proposals"][:12]],
        "할일순서": [{"할일": x["title"], "이유": x["why"]} for x in rep.get("plan") or []],
        "알림": rep["insights"],
    }


def rule_comment(rep: dict) -> list[str]:
    """AI 없이도 보낼 수 있는 기본 요약."""
    t = rep["totals"]
    lines = [f"- {a['title']}. {a['detail']}" for a in rep.get("alerts") or [] if a.get("type") == "stopped"]
    if rep["mode"] == "profit" and not margin_known(rep):
        lines.append(f"- 최근 {rep['period']['days']}일 구글 광고비 {won(t['cost'])}, 인정 매출 {won(t['sales'])} (실제 ROAS {pct(t['realRoas'])}).")
        lines.append("- 마진율을 확인하기 전이라 남은 돈은 아직 말할 수 없습니다. 마진율이 달라도 결론이 같은 제안만 올렸습니다"
                     + (f" (마진율을 넣으면 볼 제안 {rep['marginHeld']}건은 미룸)." if rep.get("marginHeld") else "."))
    elif rep["mode"] == "profit":
        lines.append(f"- 최근 {rep['period']['days']}일 구글 광고비 {won(t['cost'])}, 인정 매출 {won(t['sales'])} "
                     f"(실제 ROAS {pct(t['realRoas'])}, 손익분기 {pct(rep['breakEvenRoas'])}).")
        lines.append(f"- 실제로 남은 돈: {won(t['profit'])}." if t["profit"] >= 0 else f"- 실제로는 {won(-t['profit'])} 손해입니다.")
    else:
        lines.append("- 구매나 문의가 구글에 잡히지 않아 성과를 판단할 수 없습니다. 구글 태그(전환 추적) 설정을 먼저 권합니다.")
    if rep["wasteTerms"]:
        lines.append(f"- 돈만 쓰는 검색어 {len(rep['wasteTerms'])}개(광고비 {won(rep['wasteCost'])})를 제외 키워드로 막을 예정입니다: "
                     + ", ".join(w["term"] for w in rep["wasteTerms"][:3]))
    for p in [p for p in rep["proposals"] if p["op"] != "negative"][:4]:
        lines.append(f"- {p['label']}: {p['name']} {show(p['unit'], p['before'])} → {show(p['unit'], p['after'])}")
    return lines


def ai_comment(rep: dict) -> str | None:
    try:
        from ai import _ask_text, ai_ready
    except ImportError:          # anthropic 패키지가 없는 곳
        return None
    if not ai_ready():
        return None
    return _ask_text(GOOGLE_SYSTEM, "다음 구글 광고 분석 데이터로 이번 코멘트를 써주세요.", payload(rep))


# ───────── 웹페이지 ─────────
BADGE = {"증액": "#16a34a", "유지": "#2563eb", "감액": "#d97706", "중단 검토": "#dc2626", "판단 보류": "#64748b"}


def _e(x) -> str:
    return html.escape(str(x))


def _table(rows: list[dict], label: str, sub_key: str) -> str:
    body = "".join(
        f"<tr><td>{_e(r['name'])}<div class=sub>{_e(r.get(sub_key, ''))}</div></td>"
        f"<td class=n>{won(r['cost'])}</td><td class=n>{r['clk']:,}</td><td class=n>{won(r['sales'])}</td>"
        f"<td class=n>{pct(r['realRoas'])}</td><td class=n>{won(r['profit'])}</td>"
        f"<td><span class=badge style='background:{BADGE.get(r['verdict'], '#64748b')}'>{_e(r['verdict'])}</span>"
        f"{'<div class=note>' + _e(r['note']) + '</div>' if r.get('note') else ''}</td></tr>"
        for r in rows)
    return (f"<table><thead><tr><th>{label}</th><th>광고비</th><th>클릭</th><th>인정 매출</th>"
            f"<th>실제 ROAS</th><th>실제 이익</th><th>판정</th></tr></thead><tbody>{body}</tbody></table>")


def _setup(rep: dict) -> str:
    """처음 세팅안 (새 업체 · 다시 짜기): 광고그룹 · 키워드 · 시작 입찰가 · 광고 문구."""
    p = rep.get("setupPlan") or {}
    if not p.get("groups"):
        return f"<p class=sub>{_e(p.get('note', ''))}</p>" if p else ""
    out = [f"<p class=sub>키워드 {p.get('keywordCount', 0)}개 · 예상 하루 광고비 {p.get('estDaily', 0):,}원 · 하루 예산 {p.get('budget', 0):,}원. {_e(p.get('note', ''))}</p>"]
    for g in p["groups"]:
        kws = ", ".join(f"{_e(k['keyword'])}({k['bid']:,}원)" for k in g["keywords"][:30])
        out.append(f"<div class=card><b>{_e(g['name'])}</b> · 키워드 {len(g['keywords'])}개 · 예상 하루 {g['estDaily']:,}원<br>{kws}"
                   f"<br><small>제목: {_e(' / '.join(g['headlines']))}<br>설명: {_e(' / '.join(g['descriptions']))}</small></div>")
    return "".join(out)


def _conv(rep: dict) -> str:
    """구매 추적 점검: 구글 광고 쪽 전환 액션 상태."""
    c = rep.get("conversionSetup") or {}
    if not c:
        return ""
    rows = "".join(f"<tr><td>{_e(a['name'])}</td><td>{_e(a['kind'])}</td><td>{_e(a['how'])}</td>"
                   f"<td>{'켜짐' if a['on'] else '꺼짐'}</td><td class=n>{'-' if a['recent'] is None else _e(a['recent'])}</td></tr>" for a in c.get("actions") or [])
    head = f"<p><b>{'✅' if c['status'] == 'ok' else '⚠️'} {_e(c['title'])}</b><br><span class=sub>{_e(c.get('detail', ''))}</span></p>"
    return head + (f"<table><thead><tr><th>전환 이름</th><th>종류</th><th>방식</th><th>상태</th><th>최근 30일</th></tr></thead><tbody>{rows}</tbody></table>" if rows else "")


def _proposals(rep: dict) -> str:
    if not rep["proposals"]:
        return "<p class=sub>이번에는 바꿀 것을 제안하지 않습니다.</p>"
    body = "".join(f"<tr><td><b>{_e(p['label'])}</b></td><td>{_e(p['name'])}<div class=sub>{_e(p['campaign'])}</div></td>"
                   f"<td class=n>{_e(show(p['unit'], p['before']) if p['before'] != '' else '없음')} → <b>{_e(show(p['unit'], p['after']))}</b></td><td>{_e(p['reason'])}</td></tr>"
                   for p in rep["proposals"])
    return ("<table><thead><tr><th>할 일</th><th>대상</th><th>전 → 후</th><th>이유</th></tr></thead>"
            f"<tbody>{body}</tbody></table>")


def build_html(rep: dict, comment_lines: list[str], ai_used: bool) -> str:
    t, acct = rep["totals"], rep.get("account") or {}
    demo = "<div class=demo>연습용 가상 데이터입니다. 실제 광고 성과가 아닙니다.</div>" if acct.get("demo") else ""
    kpis = [("광고비", won(t["cost"]), "부가세 포함" if rep["settings"]["vat"] else ""),
            ("인정 매출", won(t["sales"]), "구매 전환만" if rep["settings"]["basis"] == "purchase" else "구글 전환 전체"),
            ("실제 ROAS", pct(t["realRoas"]), f"손익분기 {pct(rep['breakEvenRoas'])}" if margin_known(rep) else "손익분기는 마진율 확인 뒤"),
            ("실제 이익", won(t["profit"]) if margin_known(rep) else "마진 확인 전", f"마진 {rep['settings']['margin']:g}% 기준")]
    kpi_html = "".join(f"<div class=kpi><div class=k>{a}</div><div class=v>{b}</div><div class=sub>{c}</div></div>"
                       for a, b, c in kpis)
    ins = "".join(f"<li><b>🚨 {_e(a['title'])}</b><br>{_e(a['detail'])}</li>" for a in rep.get("alerts", []))
    ins += "".join(f"<li><b>{_e(i['title'])}</b><br>{_e(i['detail'])}</li>" for i in rep["insights"])
    comment = "<br>".join(_e(x) for x in comment_lines)
    return f"""<!doctype html><html lang=ko><head><meta charset=utf-8>
<meta name=viewport content="width=device-width,initial-scale=1"><title>구글 광고 리포트</title><style>
body{{font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;background:#f8fafc;color:#0f172a;margin:0;padding:24px 16px}}
.wrap{{max-width:1000px;margin:auto}} h1{{font-size:22px;margin:0 0 4px}} h2{{font-size:17px;margin:28px 0 10px}}
.sub{{color:#64748b;font-size:12px}} .note{{color:#b45309;font-size:12px;margin-top:2px}}
.kpis{{display:grid;grid-template-columns:repeat(auto-fit,minmax(180px,1fr));gap:10px;margin:16px 0}}
.kpi,.card{{background:#fff;border:1px solid #e2e8f0;border-radius:12px;padding:14px}}
.k{{color:#64748b;font-size:13px}} .v{{font-size:22px;font-weight:700;margin:4px 0}}
.demo{{background:#fef9c3;border:1px solid #fde047;border-radius:8px;padding:8px 12px;margin:10px 0;font-size:14px}}
.card{{line-height:1.7;font-size:14px}} ul{{padding-left:18px;line-height:1.6;font-size:14px}} li{{margin-bottom:8px}}
table{{width:100%;border-collapse:collapse;background:#fff;font-size:13px;border:1px solid #e2e8f0}}
th,td{{padding:9px 8px;border-bottom:1px solid #f1f5f9;text-align:left;vertical-align:top}} th{{background:#f1f5f9;font-weight:600}}
.n{{text-align:right;white-space:nowrap}} .badge{{color:#fff;border-radius:6px;padding:2px 8px;font-size:12px;white-space:nowrap}}
.scroll{{overflow-x:auto}}
</style></head><body><div class=wrap>
<h1>구글 광고 리포트 · {_e(acct.get('name', ''))}</h1>
<div class=sub>{_e(rep['period']['since'])} ~ {_e(rep['period']['until'])} ({rep['period']['days']}일) · 제안은 담당자가 확인한 뒤에만 광고에 반영됩니다</div>
{demo}<div class=kpis>{kpi_html}</div>
<h2>{'AI 코멘트' if ai_used else '요약'}</h2><div class=card>{comment}</div>
{'<h2>지금 할 일</h2><ol>' + ''.join(f"<li><b>{_e(x['title'])}</b><br>{_e(x['why'])}<br><span class=sub>{_e(x['how'])}</span></li>" for x in rep['plan']) + '</ol>' if rep.get('plan') else ''}
<h2>꼭 볼 것</h2><ul>{ins or '<li>특별한 알림이 없습니다.</li>'}</ul>
{'<h2>처음 세팅안</h2>' + _setup(rep) if rep.get('setupPlan') else ''}
{'<h2>구매 추적 점검</h2>' + _conv(rep) if rep.get('conversionSetup') else ''}
<h2>승인 대기 제안 ({len(rep['proposals'])}건)</h2><div class=scroll>{_proposals(rep)}</div>
<h2>캠페인</h2><div class=scroll>{_table(rep['campaigns'], '캠페인', 'biddingKo')}</div>
<h2>키워드</h2><div class=scroll>{_table(rep['keywords'], '키워드', 'campaign')}</div>
<p class=sub>판정: 실제 ROAS 가 손익분기의 1.3배 이상 증액, 1~1.3배 유지, 0.7~1배 감액, 그 아래 중단 검토. 클릭 {rep['settings']['minClicks']}회 미만은 판단 보류.</p>
</div></body></html>"""
