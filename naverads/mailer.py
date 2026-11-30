"""고객사별 아침 리포트 메일 (다음 메일 서버, 제휴 메일과 같은 계정)."""

from __future__ import annotations

import html
import smtplib
import ssl
import time
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid

from analyze import pct, won

FROM_ADDR = "jiwon@ur-team.com"
FROM_NAME = "유어팀 광고리포트"
SMTP_HOST, SMTP_PORT = "smtp.daum.net", 465

COLORS = {"증액": "#166534", "유지": "#075985", "감액": "#92400e", "중단 검토": "#991b1b", "판단 보류": "#475569"}
BG = {"증액": "#dcfce7", "유지": "#e0f2fe", "감액": "#fef3c7", "중단 검토": "#fee2e2", "판단 보류": "#f1f5f9"}


def _e(s) -> str:
    return html.escape(str(s or ""))


def _kpi(title: str, value: str, sub: str, color: str = "#0f172a") -> str:
    return (f'<td style="padding:12px;background:#f8fafc;border-radius:10px;width:50%">'
            f'<div style="font-size:12px;color:#94a3b8">{title}</div>'
            f'<div style="font-size:20px;font-weight:700;color:{color};margin-top:2px">{value}</div>'
            f'<div style="font-size:12px;color:#64748b;margin-top:2px">{sub}</div></td>')


def build_html(report: dict, link: str, comment_lines: list[str]) -> str:
    t, y = report["totals"], report["yesterday"]
    prof_color = "#059669" if t["profit"] >= 0 else "#dc2626"
    actions = [it for it in report["items"] if it["verdict"] in ("중단 검토", "감액", "증액")][:6]
    rows = "".join(
        f'<tr><td style="padding:8px 6px;border-top:1px solid #f1f5f9">{_e(it["name"])}'
        f'<div style="font-size:11px;color:#94a3b8">{_e(it["campaign"])}</div></td>'
        f'<td style="padding:8px 6px;border-top:1px solid #f1f5f9;text-align:right;white-space:nowrap">{won(it["profit"])}</td>'
        f'<td style="padding:8px 6px;border-top:1px solid #f1f5f9;white-space:nowrap">'
        f'<span style="font-size:11px;font-weight:700;padding:2px 6px;border-radius:4px;background:{BG[it["verdict"]]};color:{COLORS[it["verdict"]]}">{it["verdict"]}</span>'
        f'<div style="font-size:11px;color:#64748b">{_e(it["action"])}</div></td></tr>'
        for it in actions)
    comment = "".join(f'<p style="margin:0 0 8px">{_e(l)}</p>' for l in comment_lines if l.strip())
    alerts = "".join(
        f'<div style="background:{"#fee2e2" if a["level"] == "높음" else "#fef3c7"};border-radius:10px;padding:10px 12px;margin-top:8px">'
        f'<div style="font-weight:700;font-size:14px;color:{"#991b1b" if a["level"] == "높음" else "#92400e"}">⚠️ {_e(a["title"])}</div>'
        f'<div style="font-size:13px;color:#475569;margin-top:2px">{_e(a["detail"])}</div></div>'
        for a in report.get("alerts", []))
    efficiency = report.get("mode") == "efficiency"
    p = report["period"]
    return f"""<!doctype html><html><body style="margin:0;background:#f1f5f9;font-family:-apple-system,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;color:#1e293b">
<div style="max-width:600px;margin:0 auto;padding:24px 12px">
 <div style="background:#fff;border-radius:16px;padding:24px">
  <div style="font-size:12px;color:#10b981;font-weight:700">유어팀 광고 리포트</div>
  <h1 style="font-size:20px;margin:4px 0 2px">{_e(report['client']['name'])} 님 네이버 광고 현황</h1>
  <div style="font-size:12px;color:#94a3b8">{p['since']} ~ {p['until']} ({p['days']}일) · 마진 {report['settings']['margin']:g}% 기준</div>
  <table style="width:100%;border-spacing:8px;margin:16px -8px 0"><tr>
   {_kpi('어제 광고비', won(y['cost']), f"클릭 {y['clk']:,}회 · 전환매출 {won(y['sales'])}")}
   {_kpi(f"{p['days']}일 광고비", won(t['cost']), f"클릭당 {won(t['cost'] / t['clk'] if t['clk'] else 0)}") if efficiency else _kpi(f"{p['days']}일 실제 남은 돈", won(t['profit']), f"광고비 {won(t['cost'])}", prof_color)}
  </tr><tr>
   {_kpi('전환 추적', '설정 안 됨', '이익 계산 불가 · 효율로만 판단', '#d97706') if efficiency else _kpi('네이버 표시 ROAS', pct(t['roas']), f"전환매출 {won(t['sales'])}")}
   {_kpi('아낄 수 있는 돈', '약 ' + won(report['saving']), '비싼 클릭 입찰가를 낮추면') if efficiency else _kpi('손해 중인 광고비', won(report['lossCost']), f"아낄 수 있는 돈 약 {won(report['saving'])}", '#dc2626' if report['lossCost'] else '#0f172a')}
  </tr></table>
  {f'<div style="margin-top:16px">{alerts}</div>' if alerts else ''}
  <h2 style="font-size:15px;margin:20px 0 8px">💡 오늘의 코멘트</h2>
  <div style="font-size:14px;line-height:1.7;color:#334155">{comment}</div>
  {f'<h2 style="font-size:15px;margin:20px 0 4px">추천 조치</h2><table style="width:100%;border-collapse:collapse;font-size:13px">{rows}</table>' if rows else ''}
  <div style="text-align:center;margin:24px 0 4px">
   <a href="{_e(link)}" style="display:inline-block;background:#10b981;color:#fff;text-decoration:none;font-weight:700;padding:12px 24px;border-radius:10px">전체 대시보드 보기</a>
  </div>
  <div style="font-size:11px;color:#94a3b8;text-align:center">광고 설정은 자동으로 바뀌지 않습니다. 추천 조치는 담당자와 상의 후 반영됩니다.</div>
 </div>
</div></body></html>"""


def build_text(report: dict, link: str, comment_lines: list[str]) -> str:
    t = report["totals"]
    alert_lines = [f"⚠️ {a['title']} — {a['detail']}" for a in report.get("alerts", [])]
    return "\n".join([
        f"[유어팀 광고 리포트] {report['client']['name']} 님", *alert_lines,
        f"기간 {report['period']['since']} ~ {report['period']['until']}",
        f"광고비 {won(t['cost'])} / 실제 남은 돈 {won(t['profit'])}",
        "", *comment_lines, "", f"전체 대시보드: <{link}>", "",
    ])


def message(to_addr: str, subject: str, html_body: str, text_body: str) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = Address(FROM_NAME, addr_spec=FROM_ADDR)
    msg["To"] = to_addr
    msg["Subject"] = subject
    msg["Date"] = format_datetime(__import__("datetime").datetime.now().astimezone())
    msg["Message-ID"] = make_msgid(domain=FROM_ADDR.split("@")[1])
    msg.set_content(text_body)
    msg.add_alternative(html_body, subtype="html")
    return msg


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

    def send(self, msg: EmailMessage, to_addrs: list[str]):
        if not self.smtp:
            self._connect()
        try:
            self.smtp.send_message(msg, from_addr=FROM_ADDR, to_addrs=to_addrs)
        except smtplib.SMTPServerDisconnected:
            self._connect()
            self.smtp.send_message(msg, from_addr=FROM_ADDR, to_addrs=to_addrs)

    def close(self):
        if self.smtp:
            try:
                self.smtp.quit()
            except Exception:
                pass
