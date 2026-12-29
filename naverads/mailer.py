"""고객사별 아침 리포트 메일 (구글 워크스페이스 메일 서버 jiwon@ur-team.com, 제휴 메일과 같은 계정)."""

from __future__ import annotations

import html
import smtplib
import ssl
import time
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid

from analyze import eff_tracked, eff_why, pct, won


def _no_margin(report: dict) -> bool:
    """이익 기준 계정인데 마진율을 고객에게 아직 받지 않음, 임시 마진(기본 25%)으로 낸 이익 · 손해 금액은 내세우지 않음."""
    return report.get("mode") == "profit" and (report.get("settings") or {}).get("marginConfirmed") is False


def _sales_line(report: dict) -> str:
    t = report["totals"]
    x = t["sales"] / t["cost"] if t.get("cost") else 0
    return f"구매 매출 {won(t['sales'])} (광고비의 {x:.1f}배)"

def _man(v: float) -> str:
    """큰 돈은 '42만 원'처럼 짧게 (제목 · 미리보기 한 줄용). 1만 원 아래는 원 단위 그대로."""
    v = round(v or 0)
    a = abs(v)
    if a < 10_000:
        return won(v)
    m = a / 10_000
    s = f"{m:,.0f}" if m >= 10 else f"{m:.1f}".rstrip("0").rstrip(".")
    return f"{'-' if v < 0 else ''}{s}만 원"


def plan_month(report: dict) -> int:
    """할 일을 모두 하면 한 달에 더 남거나 아끼는 돈 (어림). 대시보드 '모두 하면 한 달 약 …'과 같은 셈."""
    return round(sum(max(x.get("saveDay") or 0, x.get("gainDay") or 0) for x in (report.get("plan") or [])) * 30)


HEAD_SHARE = 0.03      # 한 달 광고비의 이 몫보다 작은 효과는 제목 · 결론 줄에 내세우지 않음 (63만 원 쓰는 곳에 '한 달 +1만 원'). ads-report.js 의 BIG 과 같게


def head_month(report: dict) -> int:
    """결론 줄에 내세울 만한 한 달 효과, 작으면 0."""
    m, days = plan_month(report), max((report.get("period") or {}).get("days") or 14, 1)
    return m if m >= max(10_000, (report.get("totals") or {}).get("cost", 0) / days * 30 * HEAD_SHARE) else 0


def only_cuts(report: dict) -> bool:
    """효과가 모두 '광고비를 덜 쓰는 것'인지, 더 버는 것이 아니므로 '+' 로 말하지 않음."""
    return _no_margin(report) or (report.get("mode") in ("efficiency", "leads") and not any(x.get("gainDay") for x in report.get("plan") or []))


def halt_alert(report: dict) -> dict | None:
    """광고가 지금 멈춰 있다는 경고. 이때는 할 일보다 다시 켜는 것이 먼저."""
    return next((a for a in report.get("alerts") or [] if a.get("type") == "stopped" or a.get("stoppedDays")), None)


def alert_tag(report: dict) -> str:
    """제목에 붙일 짧은 말: 무엇을 확인해야 하는지 열지 않아도 보이게. 경고가 없으면 ''."""
    alerts = report.get("alerts") or []
    halt = halt_alert(report)
    if halt:
        n = int(halt.get("stoppedDays") or halt.get("days") or 0)
        return f"광고 {n}일{' 넘게' if '넘게' in str(halt.get('title') or '') else '째'} 멈춤" if n else "광고 멈춤"
    low = next((a for a in alerts if a.get("type") == "balance"), None)
    if low:
        d = float(low.get("daysLeft") or 0)
        return "충전금 하루치도 안 남음" if d < 1 else f"충전금 약 {d:.1f}일치 남음".replace(".0일", "일")
    t = str((alerts[0] if alerts else {}).get("title") or "")
    return "" if not alerts else t if 0 < len(t) <= 22 else "확인 필요"


def _basis(report: dict) -> str:
    """무엇을 기준으로 본 리포트인지. 마진을 쓰지 않은 리포트에 '마진 25% 기준'이라 하지 않음."""
    mode = report.get("mode")
    if mode == "efficiency":
        return "클릭 효율 기준"
    if mode == "leads":
        return "문의 기준"
    return "마진율 입력 전" if _no_margin(report) else f"마진 {report['settings']['margin']:g}% 기준"


def _track_kpi(report: dict) -> str:
    """전환을 못 세는 고객의 칸. 네이버 플레이스 · 블로그로 바로 가는 광고는 설정을 해도 셀 수 없으므로 '설정 안 됨'이라 하지 않음."""
    if (report.get("tracking") or {}).get("status") == "platform":
        return _kpi("전화 · 예약", "셀 수 없음", "플레이스 · 블로그로 바로 가는 광고")
    return _kpi("구매 · 문의", "아직 못 셈", "추적 코드를 넣으면 셀 수 있음", "#d97706")


def _save_kpi(report: dict) -> str:
    """아낄 돈이 없으면 '약 0원' 대신 최근 7일에 쓴 돈."""
    if round(report.get("saving") or 0) > 0:
        return _kpi("아낄 수 있는 돈", "약 " + won(report["saving"]), "비싼 클릭 입찰가를 낮추면")
    w = (report.get("weekly") or {}).get("this") or {}
    if w.get("cost"):
        return _kpi("최근 7일 광고비", won(w["cost"]), f"클릭 {round(w.get('clk') or 0):,}회")
    t = report["totals"]
    return _kpi("광고를 누른 횟수", f"{round(t.get('clk') or 0):,}회", f"노출 {round(t.get('imp') or 0):,}회")


def _fresh_lines(report: dict, lines: list[str]) -> list[str]:
    """위 경고 상자에 이미 나온 말로 시작하는 코멘트는 빼고 (같은 글이 두 번 나오지 않게)."""
    titles = [str(a.get("title") or "") for a in report.get("alerts") or []]
    return [x for x in lines if not any(t and x.strip().startswith(t) for t in titles)]


def headline(report: dict) -> str:
    """메일을 열기 전 받은편지함에서 보이는 결론 한 줄: 무엇을 썼고 무엇이 났고, 할 일을 하면 얼마가 달라지는지."""
    t = report.get("totals") or {}
    mode = report.get("mode")
    li = report.get("leads") if mode == "leads" else None
    if li:
        got = f"광고비 {_man(t.get('cost', 0))}으로 문의 {li.get('matched', 0):,}건"
    elif mode == "efficiency":
        got = f"광고비 {_man(t.get('cost', 0))}으로 클릭 {t.get('clk', 0):,}번"
    else:
        got = f"광고비 {_man(t.get('cost', 0))}으로 매출 {_man(t.get('sales', 0))}"
    halt = halt_alert(report)
    if halt:      # 멈춘 광고에 '클릭 748번, 할 일 1개'로 시작하면 잘 나가는 줄 앎
        return f"{str(halt.get('title') or '광고가 멈춰 있습니다').rstrip('.')}. 다시 켜는 것이 먼저입니다."
    plan = report.get("plan") or []
    n = min(5, sum(1 for x in plan if max(x.get("saveDay") or 0, x.get("gainDay") or 0) > 0))  # 대시보드 맨 위 줄과 같은 셈
    m = head_month(report)
    if n and m:
        if only_cuts(report):      # 광고비를 덜 쓰는 만큼 매출도 줄 수 있음, 마진율을 모르면 '이득'이라 하지 않음
            return f"{got}. 할 일 {n}개만 하면 한 달 광고비를 약 {_man(m)} 줄일 수 있습니다."
        verb = "효과가 납니다" if mode in ("efficiency", "leads") else "더 남습니다"
        return f"{got}. 할 일 {n}개만 하면 한 달 약 {_man(m)} {verb}."
    if plan:
        n = len(plan)
        return f"{got}. 오늘 할 일 {n}개가 있습니다."
    return f"{got}. 오늘은 바꿀 것이 없습니다."


def subject_line(report: dict, name: str, day, weekly: bool = False) -> str:
    """메일 제목. 날짜만 있던 제목에 '얼마가 달라지는지'를 붙여, 열지 않아도 오늘 볼 이유가 보이게."""
    tag = alert_tag(report)
    kind = "주간 광고 리포트" if weekly else "광고 리포트"
    m = 0 if halt_alert(report) else head_month(report)      # 멈춘 고객에게는 다시 켜는 것이 먼저
    tail = "" if not m else f" · 한 달 광고비 약 {_man(m)} 줄이기" if only_cuts(report) else f" · 할 일 하면 한 달 +{_man(m)}"
    return f"[{kind}{f' ⚠️ {tag}' if tag else ''}] {name} 님 · {day:%m월 %d일}{tail}"


FROM_ADDR = "jiwon@ur-team.com"
FROM_NAME = "유어팀 광고리포트"
SMTP_HOST, SMTP_PORT = "smtp.gmail.com", 465

COLORS = {"증액": "#166534", "유지": "#075985", "감액": "#92400e", "중단 검토": "#991b1b", "판단 보류": "#475569"}
BG = {"증액": "#dcfce7", "유지": "#e0f2fe", "감액": "#fef3c7", "중단 검토": "#fee2e2", "판단 보류": "#f1f5f9"}


def _e(s) -> str:
    return html.escape(str(s or ""))


def _kpi(title: str, value: str, sub: str, color: str = "#0f172a") -> str:
    return (f'<td style="padding:14px 16px;background:#ffffff;border:1px solid #dfe3e8;border-radius:4px;width:50%">'
            f'<div style="font-size:12px;color:#646b75">{title}</div>'
            f'<div style="font-size:20px;font-weight:600;letter-spacing:-0.02em;color:{color};margin-top:4px">{value}</div>'
            f'<div style="font-size:12px;color:#646b75;margin-top:4px">{sub}</div></td>')


def _delta(now: float, before: float, good_up: bool = True) -> str:
    if not before:
        return '<span style="color:#646b75">-</span>'
    if before < 0 or now < 0:       # 손해가 낀 비교는 비율이 뜻이 없다 (-645원 → 3,333원을 '617%'라 하면 오해)
        if before < 0 <= now:
            return '<span style="color:#0b7a3b;font-weight:600">흑자 전환</span>'
        if now < 0 <= before:
            return '<span style="color:#c0262d;font-weight:600">적자 전환</span>'
        return '<span style="color:#646b75">손해 ' + ("줄어듦" if now > before else "늘어남") + "</span>"
    r = (now - before) / abs(before)
    if round(abs(r) * 100) == 0:
        return '<span style="color:#646b75">같음</span>'
    up = r >= 0
    color = "#0b7a3b" if up == good_up else "#c0262d"
    return f'<span style="color:{color};font-weight:600">{"▲" if up else "▼"} {abs(r) * 100:.0f}%</span>'


def compare_table(this: dict, prev: dict, this_label: str, prev_label: str, efficiency: bool,
                  days: tuple[int, int] | None = None) -> str:
    """days=(이번 일수, 지난 일수)가 다르면 하루 평균으로 견줌 (2월 28일 vs 1월 31일을 합계로 견주면 같은 하루 광고비도 '▼10%')."""
    if days and days[0] and days[1] and days[0] != days[1]:
        per = lambda d, n: {k: (v / n if isinstance(v, (int, float)) and v is not None else v) for k, v in d.items()}
        this, prev = per(this, days[0]), per(prev, days[1])
        this_label, prev_label = this_label + " 하루 평균", prev_label + " 하루 평균"
    rows = [("광고비", "cost", False, won), ("클릭", "clk", True, lambda v: f"{v:.1f}회" if 0 < v < 10 and v != round(v) else f"{round(v):,}회")]
    if not efficiency or this.get("sales") or prev.get("sales"):      # 추적이 없는 고객에게 '전환매출 0원'은 안 팔렸다는 말로 읽힘
        rows.append(("전환매출", "sales", True, won))
    if not efficiency:
        rows.append(("실제 남은 돈", "profit", True, won))
    td = 'style="padding:7px 6px;border-top:1px solid #dfe3e8;text-align:right"'
    body = "".join(
        f'<tr><td style="padding:7px 6px;border-top:1px solid #dfe3e8">{name}</td>'
        f'<td {td}>{"-" if prev.get(k, 0) is None else fmt(prev.get(k, 0))}</td><td {td}><b>{fmt(this.get(k, 0))}</b></td>'
        f'<td {td}>{_delta(this.get(k, 0), prev.get(k) or 0, good)}</td></tr>'
        for name, k, good, fmt in rows)
    return (f'<table style="width:100%;border-collapse:collapse;font-size:13px;margin-top:8px">'
            f'<tr style="color:#646b75;font-size:12px"><td></td><td style="text-align:right;padding:0 6px">{prev_label}</td>'
            f'<td style="text-align:right;padding:0 6px">{this_label}</td><td style="text-align:right;padding:0 6px">변화</td></tr>'
            f'{body}</table>')


def _auto_offer(plan: list[dict], link: str) -> str:
    """자동 운영이 꺼진 고객에게: 위 할 일 중 몇 개는 켜면 알아서 한다는 것을, 바로 켜는 곳(설정 · 운영 방식 칸) 링크와 함께.
    할 일을 직접 할 시간이 없는 사장님이 '그럼 맡기자'를 메일 안에서 고를 수 있게. 자동으로 할 수 있는 할 일이 없으면 안 그림."""
    n = sum(1 for x in plan if x.get("how") == "auto")
    if not n:
        return ""
    return (f'<div style="margin-top:16px;padding:14px 16px;border-radius:4px;background:#eef2fd;font-size:13px;color:#0f1216;line-height:1.6">'
            f'<b>위 할 일 중 {n}개는 자동 운영을 켜면 알아서 합니다.</b> '
            f'정해 둔 광고비 한도 안에서만 움직이고, 바꾼 것은 모두 리포트의 조치 기록에 남고, 거기서 되돌리거나 담당자에게 말씀하시면 됩니다. '
            f'<a href="{_e(link)}/setup?from=mail#mode" style="color:#0f36b8;font-weight:600">자동 운영 켜기</a></div>')


def build_html(report: dict, link: str, comment_lines: list[str], variant: str = "daily", autopilot: bool = False) -> str:
    t, y = report["totals"], report["yesterday"]
    prof_color = "#059669" if t["profit"] >= 0 else "#dc2626"
    actions = [it for it in report["items"] if it["verdict"] in ("중단 검토", "감액", "증액")][:6]
    mode = report.get("mode")
    # 추천 조치 줄의 숫자 칸, 이익을 모르는 계정에 '이익'을 쓰지 않음 (문의 기준은 문의 수, 효율 기준은 클릭당 비용)
    cell = ((lambda it: f'문의 {it.get("leads", 0):,}건') if mode == "leads"
            else (lambda it: f'클릭당 {won(it["cost"] / it["clk"] if it.get("clk") else 0)}') if mode == "efficiency"
            else (lambda it: won(it["profit"])))
    rows = "".join(
        f'<tr><td style="padding:8px 6px;border-top:1px solid #dfe3e8">{_e(it["name"])}'
        f'<div style="font-size:11px;color:#646b75">{_e(it["campaign"])}</div></td>'
        f'<td style="padding:8px 6px;border-top:1px solid #dfe3e8;text-align:right;white-space:nowrap">{cell(it)}</td>'
        f'<td style="padding:8px 6px;border-top:1px solid #dfe3e8;white-space:nowrap">'
        f'<span style="font-size:11px;font-weight:700;padding:2px 6px;border-radius:2px;background:{BG[it["verdict"]]};color:{COLORS[it["verdict"]]}">{it["verdict"]}</span>'
        f'<div style="font-size:11px;color:#64748b">{_e(it["action"])}</div></td></tr>'
        for it in actions)
    plan = (report.get("plan") or [])[:5]
    if plan:                     # 실행 계획표가 있으면 '추천 조치'를 기대 효과 큰 순 할 일로 바꿔 보여 줌
        rows = "".join(
            f'<tr><td style="padding:10px 6px;border-top:1px solid #dfe3e8;vertical-align:top;width:22px;color:#1747e6;font-weight:700">{i}</td>'
            f'<td style="padding:10px 6px;border-top:1px solid #dfe3e8">'
            f'<div style="font-weight:600">{_e(x["title"])}</div>'
            + (f'<div style="font-size:12px;color:#646b75;margin-top:2px">{_e(x["why"])}</div>' if x.get("why") else "")
            + f'<div style="font-size:12px;margin-top:4px">'
            + (f'<b style="color:#059669">{_e(x["effect"])}</b> · ' if x.get("effect") else "")
            + f'확실도 {_e(x["confidence"])} · {"자동 운영 가능" if x.get("how") == "auto" else "직접 설정"}'
            + (f' · <span style="color:#c0262d">{x["pendingDays"]}일째 대기</span>' if (x.get("pendingDays") or 0) >= 3 else "")
            + "</div></td></tr>"
            for i, x in enumerate(plan, 1))
    from ai import plain_text      # 예전에 저장된 코멘트 · 다른 경로로 온 글도 기호 없이
    comment = "".join(f'<p style="margin:0 0 8px">{_e(plain_text(l))}</p>' for l in _fresh_lines(report, comment_lines) if l.strip())
    alerts = "".join(
        f'<div style="background:#ffffff;border:1px solid #dfe3e8;border-left:3px solid {"#c0262d" if a["level"] == "높음" else "#d08a00"};border-radius:4px;padding:12px 14px;margin-top:8px">'
        f'<div style="font-weight:600;font-size:14px;color:{"#c0262d" if a["level"] == "높음" else "#9a5b00"}">⚠️ {_e(a["title"])}</div>'
        f'<div style="font-size:13px;color:#353b44;margin-top:4px">{_e(a["detail"])}</div></div>'
        for a in report.get("alerts", []))
    efficiency = report.get("mode") in ("efficiency", "leads")
    nm = _no_margin(report)
    li = report.get("leads") if report.get("mode") == "leads" else None
    p = report["period"]
    return f"""<!doctype html><html><body style="margin:0;background:#f4f5f7;font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;color:#0f1216">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent">{_e(headline(report))}&#8199;&#65279;&#847;&#8199;&#65279;&#847;&#8199;&#65279;&#847;&#8199;&#65279;&#847;</div>
<div style="max-width:600px;margin:0 auto;padding:24px 12px">
 <div style="background:#ffffff;border:1px solid #dfe3e8;border-radius:4px;padding:28px 24px">
  <div style="font-size:13px;color:#1747e6;font-weight:600">유어팀 {'주간 ' if variant == 'weekly' else ''}광고 리포트</div>
  <h1 style="font-size:21px;font-weight:600;letter-spacing:-0.02em;margin:6px 0 4px">{_e(report['client']['name'])} 님 네이버 광고 현황</h1>
  <div style="font-size:12px;color:#646b75">{p['since']} ~ {p['until']} ({p['days']}일) · {_basis(report)}</div>
  <p style="font-size:16px;font-weight:600;line-height:1.55;letter-spacing:-0.01em;margin:14px 0 0;color:#0f1216">{_e(headline(report))}</p>
  <table style="width:100%;border-spacing:8px;margin:16px -8px 0"><tr>
   {_kpi('어제 광고비', won(y['cost']), f"클릭 {y['clk']:,}회" + (f" · 전환매출 {won(y['sales'])}" if not efficiency or y.get('sales') or eff_tracked(report) else ""))}
   {_kpi(f"{p['days']}일 광고비", won(t['cost']), f"클릭당 {won(t['cost'] / t['clk'] if t['clk'] else 0)}") if efficiency else _kpi(f"{p['days']}일 광고로 생긴 구매 매출", won(t['sales']), f"광고비 {won(t['cost'])} · 마진율을 넣으면 이익 계산") if nm else _kpi(f"{p['days']}일 실제 남은 돈", won(t['profit']), f"광고비 {won(t['cost'])}", prof_color)}
  </tr><tr>
   {_kpi('광고로 온 문의', f"{li['matched']:,}건", f"문의 1건에 {won(li['cpl'])} (전화 · 카톡 · 신청)") if li else _kpi('광고로 생긴 매출', won(t['sales']), f"{eff_why(report)} 이익 대신 클릭 효율로 판단") if eff_tracked(report) else _track_kpi(report) if efficiency else _kpi('네이버 표시 ROAS', pct((report.get('naverShown') or t)['roas']), f"전환매출 {won((report.get('naverShown') or t)['sales'])}")}
   {_save_kpi(report) if efficiency or nm else _kpi('손해 중인 광고비', won(report['lossCost']), f"아낄 수 있는 돈 약 {won(report['saving'])}", '#dc2626' if report['lossCost'] else '#0f172a')}
  </tr></table>
  {f'<div style="margin-top:16px">{alerts}</div>' if alerts else ''}
  {(f'<div style="margin-top:16px;padding:12px 14px;border-radius:4px;background:#fffbeb;border-left:3px solid #d08a00;font-size:13px;color:#78350f">'
    f'마진율(팔고 나서 실제로 남는 비율)을 넣어 주시면 광고로 실제 얼마가 남는지까지 계산해 드립니다. '
    f'<a href="{_e(link)}" style="color:#78350f;font-weight:600">리포트 화면</a> 위쪽 칸에 숫자 하나만 넣으면 됩니다.</div>') if nm else ''}
  {(f'<div style="margin-top:16px;padding:12px 14px;border-radius:4px;background:#eef2fd;font-size:13px;color:#0f36b8">'
    f'📝 지난 30일 문의 중 <b>{report["leads"]["unmarked"]:,}건</b>이 아직 계약 여부가 표시되지 않았습니다. '
    f'리포트의 "최근 문의"에서 <b>계약됨 / 아님</b>을 눌러 주시면, 계약이 나는 키워드에 광고비를 더 쓰도록 판단합니다.</div>')
   if (report.get("leads") or {}).get("askMark") else ''}
  {('<h2 style="font-size:15px;font-weight:600;margin:20px 0 0">📊 지난주와 비교</h2>' + compare_table(report["weekly"]["this"], report["weekly"]["prev"], "이번 주(최근 7일)", "지난주", efficiency or nm)) if variant == "weekly" and report.get("weekly") else ''}
  {f'''<h2 style="font-size:15px;font-weight:600;margin:20px 0 8px">💡 오늘의 코멘트</h2>
  <div style="font-size:14px;line-height:1.7;color:#334155">{comment}</div>''' if comment else ''}
  {f'<h2 style="font-size:15px;font-weight:600;margin:20px 0 4px">{"이번에 할 일 (효과 큰 순)" if plan else "추천 조치"}</h2><table style="width:100%;border-collapse:collapse;font-size:13px">{rows}</table>' if rows else ''}
  {_auto_offer(plan, link) if not autopilot else ''}
  <div style="text-align:center;margin:24px 0 4px">
   <a href="{_e(link)}" style="display:inline-block;background:#1747e6;color:#ffffff;text-decoration:none;font-weight:600;padding:13px 26px;border-radius:4px">전체 대시보드 보기</a>
  </div>
  <div style="font-size:11px;color:#646b75;text-align:center">{"자동 운영이 켜져 있어 입찰가 · 끄기 · 제외 키워드 등은 정해진 한도 안에서 알아서 바뀝니다. 바뀐 것은 모두 대시보드 조치 기록에 남고, 거기서 되돌리거나 담당자에게 말씀하시면 됩니다." if autopilot else "자동 운영이 꺼져 있어 광고 설정은 자동으로 바뀌지 않습니다. 할 일은 직접 하시거나 담당자에게 맡기시면 됩니다."}</div>
 </div>
</div></body></html>"""


def _month_change(report: dict) -> tuple[str, float] | None:
    """그 달과 전달을 하루 평균으로 견준 가장 중요한 숫자 하나: (이름, 변화율). 이익을 아는 계정은 '남은 돈', 아니면 문의 · 매출 · 클릭."""
    t, pm = report.get("totals") or {}, report.get("prevMonth") or {}
    d1, d0 = (report.get("period") or {}).get("days") or 0, pm.get("days") or 0
    if not pm or not d1 or not d0:
        return None
    mode = report.get("mode")
    if mode == "profit" and not _no_margin(report):
        key, name = "profit", "남은 돈"
    elif mode == "efficiency":
        key, name = "clk", "클릭"
    else:
        key, name = "sales", "매출"
    now, before = (t.get(key) or 0) / d1, (pm.get(key) or 0) / d0
    if key == "clk" and (pm.get("clk") or 0) < 20:      # 전달 클릭이 몇 번뿐이면 비율이 뜻이 없음
        return None
    if before <= 0 or (key == "profit" and now <= 0):   # 손해 → 손해처럼 비율이 뜻이 없는 경우는 비율을 말하지 않음
        return None
    return name, (now - before) / before


def _month_cost(report: dict) -> float:
    """광고비가 전달보다 (하루 평균) 얼마나 늘고 줄었는지. 5% 안쪽이거나 견줄 수 없으면 0."""
    t, pm = report.get("totals") or {}, report.get("prevMonth") or {}
    d1, d0 = (report.get("period") or {}).get("days") or 0, pm.get("days") or 0
    if not (d1 and d0) or (pm.get("cost") or 0) <= 0:
        return 0.0
    c = ((t.get("cost") or 0) / d1) / (pm["cost"] / d0) - 1
    return c if abs(c) >= 0.05 else 0.0


def _grew(x: float) -> str:
    """0.31 → '31% 늘었습니다' · 2.72 → '3.7배로 늘었습니다' (두 배가 훌쩍 넘으면 %가 잘 안 읽힘)."""
    return f"{1 + x:.1f}배로 늘었습니다" if x >= 1.2 else f"{abs(x):.0%} {'늘었습니다' if x > 0 else '줄었습니다'}"


def _signed(x: float) -> str:
    return f"{1 + x:.1f}배" if x >= 1.2 else f"{'+' if x > 0 else '-'}{abs(x):.0%}"


def month_headline(report: dict) -> str:
    """월간 메일 결론 한 줄 (받은편지함 미리보기 · 본문 맨 위)."""
    t = report.get("totals") or {}
    m = int(str(report.get("month", "0-0")).split("-")[1] or 0)
    li = report.get("leads") or {}
    if report.get("mode") == "leads" and li.get("matched") is not None:
        got = f"{m}월 광고비 {_man(t.get('cost', 0))}으로 문의 {li.get('matched', 0):,}건"
    elif report.get("mode") == "efficiency":
        got = f"{m}월 광고비 {_man(t.get('cost', 0))}으로 클릭 {t.get('clk', 0):,}번"
    else:
        got = f"{m}월 광고비 {_man(t.get('cost', 0))}으로 매출 {_man(t.get('sales', 0))}"
    pm, prof = report.get("prevMonth") or {}, report.get("mode") == "profit" and not _no_margin(report)
    if prof and pm and (pm.get("profit") or 0) < 0 < (t.get("profit") or 0):
        return f"{got}, 지난달 손해에서 이번 달 흑자로 돌아섰습니다."
    ch = _month_change(report)
    if not ch or round(abs(ch[1]) * 100) == 0:
        return got + "." if not ch else f"{got}, 하루 평균으로 지난달과 비슷합니다."
    # 클릭 · 매출은 광고비를 더 쓰면 늘어남. 광고비가 함께 움직였으면 그것부터 말해야 잘된 것처럼 읽히지 않음 ('남은 돈'은 광고비를 이미 뺀 숫자)
    c = 0.0 if ch[0] == "남은 돈" else _month_cost(report)
    if c:
        return f"{got}. 하루 평균으로 지난달보다 광고비는 {_grew(c)[:-4]}고 {ch[0]}은 {_grew(ch[1])}."
    return f"{got}, 지난달보다 {ch[0]}이 {_grew(ch[1])}."


def monthly_subject(report: dict, name: str) -> str:
    y, m = str(report.get("month", "0-0")).split("-")
    ch = _month_change(report)
    tail = f" · {ch[0]} {_signed(ch[1])}" if ch and round(abs(ch[1]) * 100) else ""
    if tail and ch[0] != "남은 돈" and _month_cost(report) > max(ch[1], 0):      # 광고비가 더 많이 늘었으면 제목에도 함께
        tail = f" · 광고비 {_signed(_month_cost(report))}{tail}"
    pm, t = report.get("prevMonth") or {}, report.get("totals") or {}
    if report.get("mode") == "profit" and not _no_margin(report) and pm and (pm.get("profit") or 0) < 0 < (t.get("profit") or 0):
        tail = " · 흑자 전환"
    return f"[월간 광고 보고서] {name} 님 · {int(y)}년 {int(m)}월{tail}"


def next_html(report: dict) -> str:
    """월간 메일의 '다음 달에 먼저 할 일'."""
    rows = "".join(
        f'<div style="font-size:14px;line-height:1.55;margin-top:10px"><b>{i}. {_e(x["title"])}</b>'
        + (f'<div style="font-size:12px;color:#646b75">{_e(x["why"])}</div>' if x.get("why") else "")
        + f'<div style="font-size:12px;color:#646b75">{_e(x["effect"]) + " · " if x.get("effect") else ""}'
        + ("자동 운영이 알아서 합니다" if x.get("how") == "auto" and report.get("autopilot") else "담당자와 상의해 진행합니다") + "</div></div>"
        for i, x in enumerate(report.get("next") or [], 1))
    return f'<h2 style="font-size:15px;font-weight:600;margin:20px 0 0">다음 달에 먼저 할 일</h2>{rows}' if rows else ""


def settle_words(report: dict) -> str:
    on = str(report.get("settleOn") or "")
    return f"월말에 광고를 누른 손님의 구매는 며칠 뒤에도 잡힙니다. {int(on[5:7])}월 {int(on[8:10])}일에 숫자를 한 번 더 맞춰 보고서 화면에 올려 드립니다." if on else ""


def build_monthly_html(report: dict, link: str) -> str:
    t, pm = report["totals"], report.get("prevMonth") or {}
    nm = _no_margin(report)
    efficiency = report.get("mode") in ("efficiency", "leads") or nm   # 마진율 입력 전이면 이익 칸을 비움
    li = report.get("leads") or {}
    this = {"cost": t["cost"], "clk": t["clk"], "sales": t["sales"], "profit": t["profit"]}
    y, m = report["month"].split("-")
    py, pmm = (pm.get("month") or "-").split("-") if pm.get("month") else ("", "")
    camps = "".join(
        f'<tr><td style="padding:7px 6px;border-top:1px solid #dfe3e8">{_e(c["name"])}</td>'
        f'<td style="padding:7px 6px;border-top:1px solid #dfe3e8;text-align:right">{won(c["cost"])}</td>'
        f'<td style="padding:7px 6px;border-top:1px solid #dfe3e8;text-align:right">{f'{round(c.get("clk") or 0):,}회' if efficiency else won(c["profit"])}</td></tr>'
        for c in report.get("campaigns", [])[:5])
    return f"""<!doctype html><html><body style="margin:0;background:#f4f5f7;font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;color:#0f1216">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent">{_e(month_headline(report))}&#8199;&#65279;&#847;&#8199;&#65279;&#847;&#8199;&#65279;&#847;</div>
<div style="max-width:600px;margin:0 auto;padding:24px 12px"><div style="background:#ffffff;border:1px solid #dfe3e8;border-radius:4px;padding:28px 24px">
 <div style="font-size:13px;color:#1747e6;font-weight:600">유어팀 월간 광고 보고서</div>
 <h1 style="font-size:21px;font-weight:600;letter-spacing:-0.02em;margin:6px 0 4px">{_e(report['client']['name'])} 님 {int(y)}년 {int(m)}월 네이버 광고 결산</h1>
 <div style="font-size:12px;color:#646b75">{report['period']['since']} ~ {report['period']['until']} {'' if report.get("mode") in ("efficiency", "leads") else '· 마진율 입력 전' if nm else f"· 마진 {report['settings']['margin']:g}% 기준"}</div>
 <p style="font-size:16px;font-weight:600;line-height:1.55;letter-spacing:-0.01em;margin:14px 0 0;color:#0f1216">{_e(month_headline(report))}</p>
 {"".join(f'<p style="font-size:14px;line-height:1.6;margin:8px 0 0;color:#333a44">{_e(x)}</p>' for x in (report.get("summary") or [])[1:8])}
 {(f'<div style="margin-top:16px;padding:14px 16px;border-radius:4px;background:#eef2fd;color:#0f36b8">'
    f'<div style="font-weight:600;font-size:14px">유어팀 운영 전과 비교 (하루 평균)</div>'
    + "".join(f'<div style="font-size:14px;margin-top:4px">· {_e(l)}</div>' for l in report["proof"])
    + f'<div style="font-size:11px;color:#646b75;margin-top:6px">서비스 시작 전 30일과 견준 단순 비교입니다. 계절 · 광고비 변화가 함께 섞여 있습니다.</div></div>')
   if report.get("proof") else ''}
 {compare_table(this, pm, f"{int(m)}월", f"{int(pmm)}월" if pmm else "지난달", efficiency,
                (report["period"].get("days") or 0, pm.get("days") or 0))}
 {(f'<p style="font-size:14px;margin-top:12px">📞 광고로 온 문의 <b>{li["matched"]:,}건</b> · 문의 1건에 <b>{won(li["cpl"])}</b> (전화 · 카톡 · 상담 신청)</p>') if li.get("matched") else ''}
 {'<p style="font-size:13px;color:#d97706;margin-top:12px">' + eff_why(report) + ' 이익은 계산하지 않았습니다.</p>' if report.get("mode") == "efficiency" and eff_tracked(report) else ''}
 {f'<h2 style="font-size:15px;font-weight:600;margin:20px 0 0">{"캠페인별" if len(report.get("campaigns") or []) <= 5 else "캠페인 상위 5개"}</h2><table style="width:100%;border-collapse:collapse;font-size:13px"><tr style="color:#646b75;font-size:12px"><td></td><td style="text-align:right;padding:0 6px">광고비</td><td style="text-align:right;padding:0 6px">{"클릭" if efficiency else "실제 이익"}</td></tr>{camps}</table>' if camps else ''}
 {next_html(report)}
 {f'<p style="font-size:13px;line-height:1.6;color:#646b75;margin-top:16px">{_e(settle_words(report))}</p>' if settle_words(report) else ''}
 <div style="text-align:center;margin:24px 0 4px">
  <a href="{_e(link)}" style="display:inline-block;background:#1747e6;color:#ffffff;text-decoration:none;font-weight:600;padding:13px 26px;border-radius:4px">월간 보고서 보기 · PDF 저장</a>
 </div>
 <div style="font-size:11px;color:#646b75;text-align:center">보고서 화면에서 'PDF로 저장'을 누르면 파일로 보관할 수 있습니다.</div>
</div></div></body></html>"""


def build_monthly_text(report: dict, link: str) -> str:
    t = report["totals"]
    return (f"[유어팀 월간 광고 보고서] {report['client']['name']} 님 {report['month']}\n{month_headline(report)}\n"
            f"광고비 {won(t['cost'])}"
            # 추적이 없는 고객에게 '전환매출 0원'은 안 팔렸다는 말로 읽힘
            + (f" / 전환매출 {won(t['sales'])}" if t.get("sales") and not _no_margin(report) else "")
            + (f" / 클릭 {t.get('clk') or 0:,}번" if report.get("mode") in ("efficiency", "leads") else f" / {_sales_line(report)}" if _no_margin(report) else f" / 실제 남은 돈 {won(t['profit'])}")
            + (f" / 광고로 온 문의 {report['leads']['matched']:,}건" if report.get("leads") else "")
            + ("\n\n다음 달에 먼저 할 일\n" + "\n".join(f"{i}. {x['title']}" for i, x in enumerate(report["next"], 1)) if report.get("next") else "")
            + (f"\n\n{settle_words(report)}" if settle_words(report) else "")
            + f"\n\n월간 보고서(PDF 저장): <{link}>\n")


def build_text(report: dict, link: str, comment_lines: list[str]) -> str:
    from ai import plain_text
    t = report["totals"]
    alert_lines = [f"⚠️ {a['title']}, {a['detail']}" for a in report.get("alerts", [])]
    return "\n".join([
        f"[유어팀 광고 리포트] {report['client']['name']} 님", *alert_lines,
        headline(report),
        f"기간 {report['period']['since']} ~ {report['period']['until']}",
        f"광고비 {won(t['cost'])}" + (f" / 광고로 온 문의 {report['leads']['matched']:,}건" if report.get("mode") == "leads" and report.get("leads")
                                     else "" if report.get("mode") == "efficiency" else f" / {_sales_line(report)}" if _no_margin(report) else f" / 실제 남은 돈 {won(t['profit'])}"),
        "", *[plain_text(l) for l in _fresh_lines(report, comment_lines)], "", f"전체 대시보드: <{link}>", "",
    ])


def stop_url(link: str) -> str:
    """고객 리포트 주소(…/ads/r/토큰) → '메일 그만 받기' 화면. 여는 것만으로는 꺼지지 않고 단추를 눌러야 꺼짐."""
    return link.rstrip("/") + "/mail"


def message(to_addr: str, subject: str, html_body: str, text_body: str, stop: str = "") -> EmailMessage:
    """stop = '그만 받기' 주소 (고객에게 가는 메일만). 본문 맨 아래와 메일 앱의 '수신 거부' 자리에 같이 넣음."""
    msg = EmailMessage()
    if stop:
        msg["List-Unsubscribe"] = f"<{stop}>"
        foot = ('<div style="font-size:12px;color:#646b75;text-align:center;padding:14px 0">이 메일을 더 받고 싶지 않으시면 '
                f'<a href="{_e(stop)}" style="color:#646b75;text-decoration:underline">메일 그만 받기</a></div>')
        html_body = html_body.replace("</body>", foot + "</body>", 1) if "</body>" in html_body else html_body + foot
        text_body = text_body.rstrip("\n") + f"\n\n메일 그만 받기: <{stop}>\n"
    msg["From"] = Address(FROM_NAME, addr_spec=FROM_ADDR)
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = format_datetime(__import__("datetime").datetime.now().astimezone())
    msg["Message-ID"] = make_msgid(domain=FROM_ADDR.split("@")[1])
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    return msg


def temporary(e: BaseException) -> bool:
    """다시 보내 볼 만한 오류: 연결 끊김 · 네트워크 오류 · 메일 서버의 4xx('잠시 뒤 다시').
    받는 주소 거절 · 로그인 실패 · 5xx(하루 한도 초과 등)는 다시 해도 같음."""
    if isinstance(e, smtplib.SMTPServerDisconnected):
        return True
    if isinstance(e, smtplib.SMTPResponseException):
        return 400 <= (e.smtp_code or 0) < 500
    if isinstance(e, smtplib.SMTPException):
        return False
    return isinstance(e, OSError)


class Mailer:
    def __init__(self, user: str, password: str):
        self.user, self.password = user, password
        self.smtp: smtplib.SMTP_SSL | None = None

    def _connect(self):
        for attempt in range(4):
            try:
                self.smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ssl.create_default_context(), timeout=60)
                self.smtp.login(self.user, self.password)
                return
            except (OSError, smtplib.SMTPConnectError):
                if attempt == 3:
                    raise
                time.sleep(5 * (attempt + 1))

    def send(self, msg: EmailMessage, to_addrs: list[str], retry_wait: float = 20):
        """보내기. 연결이 끊기거나 메일 서버가 '잠시 뒤 다시'(4xx)라고 하면 다시 접속해 한 번 더.
        2026-12-08 ~ 09 메일 서버가 거절(SMTPDataError)해 긴급 알림 · 결과 메일이 한 번에 사라졌음.
        영구 거절(5xx, 하루 발송 한도 등)은 다시 해도 같으므로 바로 밖으로 알림 (부른 쪽이 기록 · 재시도)."""
        if not self.smtp:
            self._connect()
        try:
            self.smtp.send_message(msg, from_addr=FROM_ADDR, to_addrs=to_addrs)
        except OSError as e:                      # smtplib 오류도 모두 OSError
            if not temporary(e):
                raise
            self.close()
            time.sleep(retry_wait)
            self._connect()
            self.smtp.send_message(msg, from_addr=FROM_ADDR, to_addrs=to_addrs)

    def close(self):
        if self.smtp:
            try:
                self.smtp.quit()
            except Exception:
                pass
            self.smtp = None
