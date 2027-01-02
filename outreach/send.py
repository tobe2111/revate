#!/usr/bin/env python3
"""유어팀 제휴 제안 메일, 매일 자동 발송 (토큰 없이 코드로만 동작).

GitHub Actions 가 매일 아침 실행합니다.
  1) jiwon@ur-team.com 메일함에서 '수신거부' 회신과 반송 메일을 찾아 시트의 "수신거부" 탭에 등록
  2) 시트(Apps Script)에서 오늘 보낼 대상 목록을 받아옴
  3) 구글 워크스페이스(jiwon@ur-team.com) 메일 서버로 1명에게 1통씩 발송
     (받는 사람에게는 자기 주소만 보임 · SPF/DKIM/DMARC 인증 통과 · 보낸편지함에 자동 저장)
  4) 10통마다 시트에 결과 기록, 끝나면 보고 메일 1통

필요한 환경변수 (GitHub → Settings → Secrets and variables → Actions)
  SHEET_API_URL    Apps Script 웹 앱 주소
  SHEET_API_TOKEN  Apps Script setup() 이 만들어 준 토큰
  SMTP_USER        jiwon@ur-team.com
  SMTP_PASS        jiwon@ur-team.com 구글 계정의 앱 비밀번호(16자리)
  REPORT_TO        결과 보고를 받을 주소
선택
  MODE             send(기본) | dry-run(대상만 확인) | test(REPORT_TO 로 3통, 서버 확인용)
                   | seed(SEED_TO 주소들로 본문A·B·후속 메일을 1통씩, 받은편지함/스팸 위치 확인용)
  SEED_TO          seed 때 받을 주소들(쉼표로 구분, GitHub Secret). 비우면 REPORT_TO
  DAILY_LIMIT      숫자를 넣으면 아래 워밍업 일정 대신 이 값 사용
  WARMUP_START     워밍업 시작일(YYYY-MM-DD). 비우면 코드의 WARMUP_START 사용

공개 저장소이므로 로그에는 받는 사람 주소·업체명을 남기지 않습니다(개수만).
"""

from __future__ import annotations

import datetime as dt
import email
import hashlib
import email.header
import email.utils
import email.policy
import imaplib
import json
import os
import random
import re
import smtplib
import ssl
import sys
import time
import urllib.parse
import urllib.request
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime, make_msgid, parseaddr
from html import escape as html_escape
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parent.parent / "naverads"))
from calendar_kr import day_off   # noqa: E402

HERE = Path(__file__).resolve().parent
KST = dt.timezone(dt.timedelta(hours=9))

# ───────── 설정 ─────────
# 보내는 주소 = GitHub Secret SMTP_USER. 도메인에 따라 메일 서버·워밍업 일정이 정해짐.
# 보내는 주소: SMTP_FROM 이 있으면 그것(Daum 처럼 접속 아이디와 메일 주소가 다른 경우), 없으면 SMTP_USER
FROM_ADDR = (os.environ.get("SMTP_FROM") or os.environ.get("SMTP_USER") or "jiwon@ur-team.com").strip().lower()
FROM_DOMAIN = FROM_ADDR.rpartition("@")[2]
FROM_NAME = "정지원(유어팀)"
# 링크 꼬리표(구글 애널리틱스에서 메일로 들어온 방문 구분): 보내는 계정별로 이름이 다름
UTM_SOURCE = FROM_DOMAIN.split(".")[0].replace("-", "")   # ur-team.com → urteam, urdeal.kr → urdeal
OWN_DOMAINS = ("ur-team.com", "urdeal.kr")   # 우리 회사 주소(답장으로 세지 않음)
# 도메인별 메일 서버 (없으면 구글)
MAIL_SERVERS = {
    "urdeal.kr": ("smtp.daum.net", "imap.daum.net"),   # Daum 스마트워크
}
# 도메인별 워밍업 (새 도메인은 아주 적게 시작). 없으면 아래 WARMUP_START/STEPS
DOMAIN_WARMUP = {
    # 12/8: Daum(urdeal.kr)에 비중 → 첫날부터 100통, 이후 조금씩 증가
    "urdeal.kr": ("2026-12-09", [(1, 100), (1, 150), (1, 200), (2, 300), (1, 400)]),
}
SUBJECT = "[제휴] 네이버 광고 AI 관리 운영 제안"   # 12/8: 제목에서 "12% 환급" 제외(스팸 필터 대응)
# 같은 메일이 대량으로 반복되지 않게 제목·첫 문단을 번갈아 씀 ({{NAME}} = 업체명, 없으면 1번 제목)
SUBJECTS = [
    SUBJECT,
    "[제안] AI가 24시간 관리하는 네이버 광고 운영 안내",   # 12/13: 페이백 제외, AI 마케팅만
]
OPENINGS = [
    "불경기에 광고비 부담이 크신 요즘, 같은 예산으로 더 좋은 성과를 내실 수 있는 방법이 있어 메일 드립니다.",
    "네이버 광고를 운영 중이신 것 같아, AI로 광고를 더 촘촘하게 관리하는 방법을 안내드리고자 메일 드립니다.",
    "광고비는 그대로 쓰시면서 새는 광고비는 줄이고 성과는 높이는 방법이 있어 연락드렸습니다.",
    "네이버 광고 대행사 이관을 고민해 보신 적이 있으시다면 한번 봐주셨으면 해서 메일 드립니다.",
]
SMTP_HOST, IMAP_HOST = MAIL_SERVERS.get(FROM_DOMAIN, ("smtp.gmail.com", "imap.gmail.com"))
SMTP_PORT, IMAP_PORT = 465, 993
SAVE_SENT_COPY = SMTP_HOST != "smtp.gmail.com"   # Daum 등: 보낸 메일을 보낸편지함에 직접 저장

# 워밍업: 시작일로부터 몇 주째인지에 따라 하루 발송 수가 정해짐 (하루 기준)
# (몇 주 동안, 하루 몇 통) 순서. 마지막 줄 이후로는 마지막 값 유지.
# 구글 워크스페이스 계정 1개의 하루 발송 한도는 약 2,000통이라 최종 1,950통.
WARMUP_START = "2026-12-07"   # 12/8: 구글이 일부 메일을 스팸으로 막아 500통 상향 취소, 원래 일정(100통부터)으로 복귀
# 12/8: 구글 계정은 하루 20통으로 고정 (평가판 한도 대응, Daum 계정에 비중).
#       다시 늘릴 때는 아래 GOOGLE_FIXED 줄을 지우면 원래 일정(WARMUP_STEPS)으로 돌아감
GOOGLE_FIXED = [(1, 20)]
WARMUP_STEPS = [
    (1, 100),    # 1주차
    (1, 150),    # 2주차
    (1, 200),    # 3주차
    (2, 300),    # 4~5주차
    (2, 500),    # 6~7주차
    (2, 750),    # 8~9주차
    (2, 1000),   # 10~11주차
    (2, 1500),   # 12~13주차
    (1, 1950),   # 14주차부터 계속
]

# 자동 예약 실행은 평일(월~금)에만. 공휴일(설 · 추석 연휴와 대체공휴일 포함)은 광고 쪽 달력(naverads/calendar_kr.py)을 같이 씀.
# 아래에는 그 밖에 쉬고 싶은 날과 임시공휴일만 "YYYY-MM-DD" 로 추가
OFF_DATES = {
    "2026-11-27",  # 요청: 이날은 보내지 않음
}


def rest_day(d: dt.date) -> str:
    """자동 발송을 쉬는 날이면 까닭, 아니면 ''."""
    if d.weekday() >= 5:
        return "주말"
    if d.isoformat() in OFF_DATES:
        return "쉬기로 한 날"
    return day_off(d)


MAX_DELAY = 60.0                # 메일 사이 평균 쉬는 시간(초) 상한, 적게 보내는 날은 띄엄띄엄
# 하루 발송을 이 시간 안에 끝냄. 보내는 계정이 2개면 차례로 돌아서 GitHub 5시간 제한 안에 들도록 계정별로 나눔(SEND_WINDOW_MIN)
SEND_WINDOW_SEC = float(os.environ.get("SEND_WINDOW_MIN") or 240) * 60
STOP_AFTER_SEC = SEND_WINDOW_SEC * 1.12   # 이 시간이 지나면 남은 건 다음 날로 넘기고 보고
RECORD_EVERY = 10               # 몇 통마다 시트에 기록할지
RECONNECT_EVERY = 50            # 몇 통마다 메일 서버에 다시 접속할지
MAX_CONSECUTIVE_ERRORS = 3      # 연속 오류가 이만큼 나면 그날은 중단
UNSUB_LOOKBACK_DAYS = 14        # 수신거부·반송·답장 확인할 기간
STATS_DAYS = 14                 # 조합별 반응을 셀 기간

# ───────── 안전장치 (계정 정지·평판 하락 예방) ─────────
# 최근 SAFETY_WINDOW_DAYS 일 동안 보낸 메일 대비 반송·수신거부 비율이 기준을 넘으면 그날은 보내지 않고 보고만 함.
# 잠깐 끄려면 GitHub Variables 에 SAFETY_OFF=1
SAFETY_WINDOW_DAYS = 7
SAFETY_MIN_SENT = 300           # 이만큼은 보내 본 뒤부터 비율을 따짐 (너무 적으면 몇 건에도 비율이 크게 흔들림)
BOUNCE_LIMIT = 0.05             # 반송 5% 초과 → 멈춤 (주소 목록 품질 문제, 계속 보내면 평판 하락)
UNSUB_LIMIT = 0.01              # 수신거부 회신 1% 초과 → 멈춤 (스팸 신고도 비슷하게 늘고 있다는 신호)
RUN_FAIL_LIMIT = 0.10           # 발송 중 즉시 거절 10% 초과(50통 이후) → 그날 중단
REPLY_SUBJECT_KEYS = ("제휴", "운영 제안", "광고비 절감 제안", "10% 환급 제안", "12% 환급 제안", "페이백 제안", "네이버 광고", "운영 안내")   # 우리 메일에 대한 답장으로 볼 제목
UNSUB_WORDS = ("수신거부", "수신 거부", "거부합니다", "보내지 마", "unsubscribe")

# ───────── 후속 메일 (첫 메일에 반응이 없는 곳에 한 번만 짧게 다시) ─────────
FOLLOWUP_AFTER_DAYS = 3         # 첫 메일 후 며칠 지나면 보낼지
FOLLOWUP_MAX_DAYS = 10          # 이보다 오래된 첫 메일에는 보내지 않음
FOLLOWUP_FROM = "2026-12-08"    # 이 날짜 이후 첫 메일만 대상 (고객사 제외 목록이 들어간 뒤부터)
# 12/30 요청: 전에 한 번이라도 보낸 곳에는 다시 보내지 않음 → 후속 메일 끔(0). 되돌리려면 1.0
FOLLOWUP_SHARE = 0.0            # 후속 메일은 새 업체 발송량과 별도. 하루 최대 (새 업체 한도 × 이 값)통
FOLLOWUP_TEXT = """안녕하세요, 대표님.
유어팀 정지원입니다.

바쁘신 와중에 다시 연락드리게 되어 죄송합니다.
며칠 전 네이버 광고 AI 관리 관련 제안 메일을 드렸는데, 혹시 확인해 보셨을까 하여 짧게 한 번 더 인사드립니다.

유어팀은 AI가 네이버 광고를 24시간 자동으로 관리합니다.
매일 모든 키워드와 입찰가를 실제로 남는 돈 기준으로 다시 조정하고, 광고에 이상이 생기면 1시간 안에 감지해 바로 대응합니다.
사람이 월 1~2회 점검하는 방식보다 훨씬 촘촘하게 관리되기 때문에, 같은 예산으로 새는 광고비는 줄이고 성과는 높일 수 있습니다.
처음 2주는 추천만 드리니 부담 없이 시작하실 수 있습니다.

자세한 내용: https://ur-team.com/marketing/ai-marketing/?utm_source={SRC}&utm_medium=email&utm_campaign=partner_outreach&utm_content=followup

관심이 있으시면 편하실 때 이 메일에 회신 주세요. 자세히 안내해 드리겠습니다.

감사합니다.

정지원 드림

유어팀코퍼레이션 | 대표 정지원
010-4504-6300 | {FROM}

더 이상 메일을 원하지 않으시면 '수신거부'라고 회신해 주세요. 다시 연락드리지 않겠습니다."""


def log(msg: str) -> None:
    print(f"[{dt.datetime.now(KST):%H:%M:%S}] {msg}", flush=True)


FREE_MAIL = ("naver.com", "gmail.com", "daum.net", "hanmail.net", "nate.com", "kakao.com", "hotmail.com", "outlook.com")
# 주간 건강 점검(ops/outreach_health.py)이 기록에서 찾는 말은 그대로 남김
ERR_WORDS = ("sending limit exceeded", "relay access denied", "storage", "quota", "too many", "rate", "spam", "blocked",
             "authentication", "user unknown", "does not exist", "mx host")


def public_error(e: BaseException) -> str:
    """공개 기록에 남길 메일 오류: 종류 · 번호 · 아는 말만. 서버가 보낸 원문에는 받는 분 주소가 들어 있음."""
    s = str(e)
    code = getattr(e, "smtp_code", None)
    if not isinstance(code, int):
        m = re.search(r"\((\d{3}), b", s)
        code = int(m[1]) if m else ""
    detail = re.search(r"(?<![\d.])[245]\.\d{1,3}\.\d{1,3}(?![\d.])", s)
    words = [w for w in ERR_WORDS if re.search(rf"\b{re.escape(w)}\b", s.lower())]
    return " ".join(str(x) for x in (type(e).__name__, code, detail[0] if detail else "", ", ".join(words)) if x != "")


def env(name: str, required: bool = True, default: str = "") -> str:
    v = os.environ.get(name, "").strip()
    if required and not v:
        sys.exit(f"환경변수 {name} 가 비어 있습니다. GitHub Secrets 설정을 확인하세요.")
    return v or default


def today_limit(today: dt.date) -> int:
    override = os.environ.get("DAILY_LIMIT", "").strip()
    if override.isdigit():
        return int(override)
    start_s, steps = DOMAIN_WARMUP.get(FROM_DOMAIN, (WARMUP_START, globals().get("GOOGLE_FIXED") or WARMUP_STEPS))
    start = dt.date.fromisoformat(os.environ.get("WARMUP_START", "").strip() or start_s)
    week = max((today - start).days, 0) // 7
    for weeks, n in steps:
        if week < weeks:
            return n
        week -= weeks
    return steps[-1][1]


def delay_range(count: int) -> tuple[float, float]:
    """하루 발송 수에 맞춰 메일 사이 간격을 정함 (평균의 0.5~1.5배 사이에서 무작위)."""
    avg = min(MAX_DELAY, SEND_WINDOW_SEC / max(count, 1))
    return (avg * 0.5, avg * 1.5)


# ───────── 시트(Apps Script) 연결 ─────────
class Sheet:
    def __init__(self, url: str, token: str):
        self.url, self.token = url, token

    def _call(self, action: str, params: dict | None = None, body: dict | None = None) -> dict:
        q = {"action": action, "token": self.token, **(params or {})}
        full = self.url + ("&" if "?" in self.url else "?") + urllib.parse.urlencode(q)
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(full, data=data, headers={"Content-Type": "application/json"})
        for attempt in range(4):
            try:
                with urllib.request.urlopen(req, timeout=300) as r:
                    res = json.loads(r.read().decode())
                if not res.get("ok"):
                    raise RuntimeError(res.get("error", "unknown error"))
                return res
            except Exception as e:  # noqa: BLE001
                if attempt == 3:
                    raise
                log(f"시트 연결 재시도({attempt + 1}): {e}")
                time.sleep(5 * (attempt + 1))
        raise AssertionError

    def targets(self, limit: int) -> dict:
        return self._call("targets", {"limit": limit})

    def record(self, rows: list[dict]) -> None:
        if rows:
            self._call("record", body={"rows": rows})

    def suppress(self, items: list[dict]) -> int:
        if not items:
            return 0
        return self._call("suppress", body={"items": items}).get("added", 0)


# ───────── 메일 만들기 ─────────
def html_to_text(html: str) -> str:
    t = re.sub(r"\s*\n\s*", "", html)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</tr>|</ol>|</div>|<div[^>]*>", "\n", t)
    t = re.sub(r"(?i)<li[^>]*>", "· ", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = t.replace("&amp;", "&").replace("&nbsp;", " ")
    # 주소 끝을 분명히 해서, 줄바꿈을 지우는 메일 프로그램·보안 검사기가 뒤 글자(=== 등)를 주소에 붙이지 않게 함
    t = re.sub(r"(https?://[^\s<>]+)", r"<\1>", t)
    return re.sub(r"\n{3,}", "\n\n", t).strip()


def clean_name(name: str) -> str:
    """메일에 넣을 업체명 다듬기: 괄호 속 영문·법인 표기를 빼서 사람이 쓴 것처럼.
    예) 주식회사에이치제이인터내셔널(HJInternationalCo.LTD.) → 에이치제이인터내셔널"""
    n = re.sub(r"\s+", " ", (name or "")).strip()
    n = re.sub(r"\s*[\(\[（【][^)\]）】]*[\)\]）】]\s*", " ", n)        # 괄호 내용
    if re.search(r"[,，|/]", n):                                    # 광고 문구가 섞인 이름: "점 제거, 별내한가온한방병원" → 마지막 조각
        n = re.split(r"[,，|/]", n)[-1]
    n = re.sub(r"주식회사|유한회사|유한책임회사|농업회사법인|영농조합법인|㈜|\(주\)|\(유\)", " ", n)
    n = re.sub(r"\b(co\.?,?\s*ltd\.?|inc\.?|corp\.?|llc)\b", " ", n, flags=re.I)
    n = re.sub(r"\s+", " ", n).strip(" -_.,·")
    return n if 1 < len(n) <= 20 else ""


def personalize(template: str, name: str, is_html: bool) -> str:
    """첫 줄 '안녕하세요 {업체명} 담당자님', 업체명이 없거나 이상하면 '안녕하세요 담당자님'."""
    name = clean_name(name)
    if not name:
        return template.replace("{{NAME}} ", "").replace("{{NAME}}", "")
    return template.replace("{{NAME}}", html_escape(name) if is_html else name)


# 본문 A/B 비교: 받는 주소로 정해짐(같은 곳은 늘 같은 본문, 전체로는 반반). 제목·첫 문단 고르기와는 따로 섞임.
# 12/8부터 글자만 있는 본문 C 하나로 발송 (꾸밈 HTML 메일이 구글 스팸 필터에 걸려서). A·B 파일은 기록용으로 남겨 둠.
BODY_FILES = [("C", "template_c.txt")]   # .txt = 글자만 있는 메일, .html = 꾸밈 메일


def body_of(to_addr: str) -> int:
    h = hashlib.md5(to_addr.strip().lower().encode()).digest()
    return h[0] % len(BODY_FILES)


def variant_of(to_addr: str) -> tuple[int, int]:
    """받는 주소로 정해지는 (제목 번호, 첫 문단 번호). 같은 곳은 늘 같은 조합, 전체로는 고르게 섞임."""
    h = sum(ord(c) for c in to_addr.strip().lower())
    return h % len(SUBJECTS), (h // len(SUBJECTS)) % len(OPENINGS)


KEYWORD_OPENING = ("네이버에서 '{kw}' 키워드로 파워링크 광고를 하고 계셔서, "
                   "광고 최적화와 예산 절약 전략을 함께 드릴 수 있을 것 같아 연락드렸습니다.")


def clean_keyword(kw: str) -> str:
    """파워링크 시트의 노출 키워드. 이상하면 빈 값(→ 일반 첫 문단 사용)."""
    kw = re.sub(r"\s+", " ", str(kw or "")).strip(" '\"")
    if not (1 < len(kw) <= 20) or re.search(r"[<>{}@/\\]|https?:", kw):
        return ""
    return kw


def pick_variant(to_addr: str, name: str, kw: str = "") -> tuple[str, str, str]:
    """(제목, 첫 문단, 조합 이름 예: '제목2·문단3'). 키워드가 있으면 키워드 맞춤 첫 문단('제목2·키워드')."""
    si, oi = variant_of(to_addr)
    kw = clean_keyword(kw)
    clean = clean_name(name)
    subj = SUBJECTS[si]
    if "{{NAME}}" in subj:
        if clean:
            subj = subj.replace("{{NAME}}", clean)
        else:
            si, subj = 0, SUBJECTS[0]
    if kw:
        return subj, KEYWORD_OPENING.format(kw=kw), f"제목{si + 1}·키워드"
    return subj, OPENINGS[oi], f"제목{si + 1}·문단{oi + 1}"


def build_message(to_addr: str, html: str, text: str, name: str = "", subject: str | None = None,
                  kw: str = "") -> EmailMessage:
    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = Address(FROM_NAME, addr_spec=FROM_ADDR)
    msg["To"] = to_addr                      # 받는 사람은 항상 1명
    auto_subject, opening, label = pick_variant(to_addr, name, kw)
    msg["X-UT-Variant"] = ("kw" if label.endswith("키워드") else "op") + ";" + BODY_FILES[body_of(to_addr)][0]
    text = text.replace("{{OPENING}}", opening).replace("{{FROM}}", FROM_ADDR).replace("{{SRC}}", UTM_SOURCE)
    msg["Subject"] = subject or auto_subject
    msg["Date"] = format_datetime(dt.datetime.now(KST))
    msg["Message-ID"] = make_msgid(domain=FROM_ADDR.split("@")[1])
    msg["Reply-To"] = FROM_ADDR
    unsub = urllib.parse.quote("수신거부")
    msg["List-Unsubscribe"] = f"<mailto:{FROM_ADDR}?subject={unsub}>"
    msg.set_content(personalize(text, name, False))
    if html:   # 꾸밈 메일일 때만 HTML 버전을 붙임 (글자 메일은 text/plain 하나)
        html = html.replace("{{OPENING}}", html_escape(opening, quote=False))
        msg.add_alternative(personalize(html, name, True), subtype="html")
    return msg


def build_followup(to_addr: str, orig_subject: str, orig_msgid: str) -> EmailMessage:
    """첫 메일과 같은 대화로 묶이는 짧은 글자 메일 (꾸밈·링크 없음 → 기본 받은편지함에 들어갈 가능성↑)."""
    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = Address(FROM_NAME, addr_spec=FROM_ADDR)
    msg["To"] = to_addr
    subj = re.sub(r"^\s*(re\s*:\s*)+", "", orig_subject, flags=re.I)
    msg["Subject"] = "Re: " + subj
    msg["Date"] = format_datetime(dt.datetime.now(KST))
    msg["Message-ID"] = make_msgid(domain=FROM_ADDR.split("@")[1])
    if orig_msgid:
        msg["In-Reply-To"] = orig_msgid
        msg["References"] = orig_msgid
    msg["Reply-To"] = FROM_ADDR
    msg["X-UT-Followup"] = "1"
    msg.set_content(FOLLOWUP_TEXT.replace("{FROM}", FROM_ADDR).replace("{SRC}", UTM_SOURCE))
    return msg


# ───────── 받는 주소 점검(메일 서버가 있는 도메인인지) ─────────
COMMON_DOMAINS = {"naver.com", "gmail.com", "daum.net", "hanmail.net", "nate.com", "kakao.com",
                  "hotmail.com", "outlook.com", "icloud.com", "yahoo.com", "korea.kr"}
_domain_cache: dict[str, bool] = {}


def _doh(name: str, rtype: str) -> dict | None:
    url = f"https://dns.google/resolve?name={urllib.parse.quote(name)}&type={rtype}"
    try:
        with urllib.request.urlopen(url, timeout=8) as r:
            return json.loads(r.read().decode())
    except Exception:
        return None


def domain_accepts_mail(addr: str) -> bool:
    """도메인에 메일 서버(MX, 없으면 A)가 없으면 False. 확인 자체가 안 되면 True(보냄)."""
    d = addr.rsplit("@", 1)[-1].lower().strip(".")
    if d in COMMON_DOMAINS:
        return True
    if d in _domain_cache:
        return _domain_cache[d]
    ok = True
    mx = _doh(d, "MX")
    if mx is not None:
        if mx.get("Status") == 3:                      # 도메인이 없음
            ok = False
        elif mx.get("Status") == 0:
            answers = [a for a in mx.get("Answer", []) if a.get("type") == 15]
            if answers:
                ok = not all(a.get("data", "").strip() in ("0 .", "0") for a in answers)   # null MX = 메일 안 받음
            else:
                a = _doh(d, "A")
                ok = a is None or bool([x for x in a.get("Answer", []) if x.get("type") == 1])
    _domain_cache[d] = ok
    return ok


# 영업 메일을 보내면 안 되는 주소: 개인정보·보안 담당 창구, 공공기관·해외 정부 도메인
BAD_LOCAL_RE = re.compile(r"^(privacy|security|abuse|accessibility|dpo|legal|noreply|no-reply|donotreply|"
                          r"cyberprivacy|postmaster|mailer-daemon|report|tax|finance|account|accounting|"
                          r"ir|hr|recruit|careers?)([._-].*)?$", re.I)
BAD_DOMAIN_RE2 = re.compile(r"(\.go\.kr|\.gov(\.[a-z]{2})?|\.mil(\.[a-z]{2})?|\.ac\.kr|\.edu|"
                            r"\.re\.kr|kisa\.or\.kr|kait\.or\.kr|bill36524\.com)$", re.I)
FOREIGN_TLD_RE = re.compile(r"\.(qa|cn|jp|ru|de|fr|uk|ph|vn|th|id|in|sg|hk|tw|au|ca|br)$", re.I)


def unsuitable_address(addr: str) -> str:
    """영업 메일 대상이 아닌 주소면 이유를, 괜찮으면 빈 문자열."""
    local, _, dom = addr.strip().lower().rpartition("@")
    if BAD_LOCAL_RE.match(local):
        return "담당 창구 주소(개인정보·보안·세무 등)"
    if BAD_DOMAIN_RE2.search(dom):
        return "공공기관·학교·세금계산서 서비스 주소"
    if FOREIGN_TLD_RE.search(dom):
        return "해외 주소"
    return ""


def drop_already_mailed(targets: list[dict], prior_checked: bool) -> tuple[list[dict], str]:
    """전에 보낸 곳을 뺀 대상과, 오늘 보내면 안 되는 까닭(없으면 '')을 돌려줌.
    'R행번호' 는 예전 발송 명단에서 온 곳이라 언제나 뺌.
    시트 코드가 예전 발송 명단과 대조했다는 표시(priorSentExcluded)를 주지 않으면 겹치는지 알 수 없으므로 아무 데도 보내지 않음."""
    if not prior_checked:
        return [], "예전 발송 명단과 대조하지 못해 보내지 않음 (시트 Apps Script 새 버전 배포 필요)"
    return [t for t in targets if not re.match(r"R\d+$", str(t.get("id", "")))], ""


# ───────── 구글 메일 서버 ─────────
class Mailer:
    def __init__(self, user: str, password: str):
        self.user, self.password = user, password
        self.smtp: smtplib.SMTP_SSL | None = None
        self.count = 0

    def connect(self) -> None:
        self.close()
        for attempt in range(4):
            try:
                self.smtp = smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ssl.create_default_context(), timeout=60)
                break
            except (TimeoutError, OSError) as e:
                if attempt == 3:
                    raise
                log(f"메일 서버 접속 재시도({attempt + 1}): {type(e).__name__}")
                time.sleep(20 * (attempt + 1))
        self.smtp.login(self.user, self.password)
        self.count = 0

    def close(self) -> None:
        if self.smtp:
            try:
                self.smtp.quit()
            except Exception:  # noqa: BLE001
                pass
        self.smtp = None

    def send(self, msg: EmailMessage, to_addr: str) -> None:
        if self.smtp is None or self.count >= RECONNECT_EVERY:
            self.connect()
        try:
            self.smtp.send_message(msg, from_addr=FROM_ADDR, to_addrs=[to_addr])
        except smtplib.SMTPServerDisconnected:
            self.connect()
            self.smtp.send_message(msg, from_addr=FROM_ADDR, to_addrs=[to_addr])
        self.count += 1
        if SAVE_SENT_COPY:
            self.save_copy(msg)

    def save_copy(self, msg: EmailMessage) -> None:
        """구글과 달리 Daum은 프로그램으로 보낸 메일을 보낸편지함에 저장하지 않음 → 직접 넣어 둠.
        (후속 메일 대상·안전장치·중복 방지가 보낸편지함을 보고 판단하기 때문)"""
        try:
            imap = getattr(self, "imap", None)
            if imap is None:
                imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
                imap.login(self.user, self.password)
                self.imap, self.sent_box = imap, sent_folder(imap)
            imap.append(self.sent_box, "\\Seen", imaplib.Time2Internaldate(time.time()), msg.as_bytes())
        except Exception as e:  # noqa: BLE001  (저장 실패해도 발송은 계속)
            self.imap = None
            if not getattr(self, "copy_warned", False):
                log(f"보낸편지함 저장 실패(발송은 계속): {type(e).__name__}")
                self.copy_warned = True


def is_fatal(err: Exception) -> bool:
    """하루 한도·인증 문제처럼 계속 보내면 안 되는 오류인지."""
    s = str(err).lower()
    if isinstance(err, smtplib.SMTPAuthenticationError):
        return True
    # 받는 쪽 회사 메일 서버가 없거나 주소가 없는 경우 → 그 업체만 실패로 기록하고 계속
    if any(k in s for k in ("4.4.4", "mx host", "5.1.1", "no such user", "user unknown", "does not exist")):
        return False
    return is_sender_auth_error(err) or any(
        k in s for k in ("quota", "limit", "exceed", "too many", "rate", "spam", "blocked", "421", "454"))


def is_sender_auth_error(err: Exception) -> bool:
    """보내는 도메인 인증(SPF/DKIM/DMARC) 문제, 받는 업체 탓이 아니므로 즉시 중단하고 기록하지 않음."""
    s = str(err).lower()
    return any(k in s for k in ("5.7.26", "5.7.25", "5.7.27", "unauthenticated", "spf", "dkim", "dmarc"))


# ───────── 수신거부·반송 찾기 (jiwon@ur-team.com 메일함) ─────────
def decode_header(v: str | None) -> str:
    if not v:
        return ""
    try:
        return str(email.header.make_header(email.header.decode_header(v)))
    except Exception:  # noqa: BLE001
        return v


def body_text(m: email.message.Message, limit: int = 20000) -> str:
    parts = []
    for p in m.walk():
        if p.get_content_maintype() == "multipart":
            continue
        ctype = p.get_content_type()
        if ctype == "message/delivery-status":
            parts.append(str(p))
        elif ctype.startswith("text/"):
            try:
                payload = p.get_payload(decode=True) or b""
                parts.append(payload.decode(p.get_content_charset() or "utf-8", "replace"))
            except Exception:  # noqa: BLE001
                pass
    return "\n".join(parts)[:limit]


def is_temporary_delay(subj: str, text: str) -> bool:
    """전송 지연(재시도 중) 안내인지. 최종 실패(Failure, 5.x.x)는 False."""
    s = subj.lower()
    if "(delay)" in s or "delayed" in s or "지연" in subj:
        return True
    t = text.lower()
    if re.search(r"(?im)^action:\s*failed", t) or re.search(r"(?im)^status:\s*5\.", t):
        return False
    return bool(re.search(r"(?im)^action:\s*delayed", t) or "will retry" in t or "일시적인 문제" in text
                or "다시 전송합니다" in text or re.search(r"(?im)^status:\s*4\.", t))


def scan_mailbox(user: str, password: str) -> list[dict]:
    items: list[dict] = []
    since = (dt.datetime.now(KST) - dt.timedelta(days=UNSUB_LOOKBACK_DAYS)).strftime("%d-%b-%Y")
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        imap.login(user, password)
        imap.select("INBOX", readonly=True)
        typ, data = imap.search(None, "SINCE", since)
        ids = data[0].split() if typ == "OK" and data and data[0] else []
        for mid in ids[-1500:]:
            typ, hd = imap.fetch(mid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE)])")
            if typ != "OK" or not hd or not isinstance(hd[0], tuple):
                continue
            h = email.message_from_bytes(hd[0][1])
            frm = parseaddr(decode_header(h.get("From")))[1].lower()
            subj = decode_header(h.get("Subject"))
            try:
                when = email.utils.parsedate_to_datetime(h.get("Date"))
                recent = (dt.datetime.now(dt.timezone.utc) - when).days < SAFETY_WINDOW_DAYS
            except Exception:  # noqa: BLE001
                recent = True
            bounce = frm.startswith(("mailer-daemon", "postmaster")) or "delivery status" in subj.lower() \
                or "undeliver" in subj.lower() or "반송" in subj or "전송 실패" in subj
            is_re = bool(re.match(r"^\s*(re|회신|답장|답변)\s*[:：]", subj, re.I))
            reply = (any(k in subj for k in REPLY_SUBJECT_KEYS) or is_re
                     or any(w in subj for w in UNSUB_WORDS))
            if not (bounce or reply):
                continue
            typ, full = imap.fetch(mid, "(BODY.PEEK[])")
            if typ != "OK" or not full or not isinstance(full[0], tuple):
                continue
            m = email.message_from_bytes(full[0][1])
            text = body_text(m)
            if bounce and is_temporary_delay(subj, text):
                continue   # '일시적인 문제, 나중에 다시 보냄' 안내, 아직 실패가 아니므로 반송으로 세지 않음
            if bounce:
                found = re.findall(r"(?im)^(?:final|original)-recipient:\s*rfc822;\s*<?([^\s>]+@[^\s>]+)>?", text)
                if not found:
                    found = re.findall(r"<([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})>", text)[:1]
                for e in found:
                    if e.lower() != FROM_ADDR:
                        items.append({"email": e.lower(), "reason": "반송", "recent": recent})
            elif frm and frm != FROM_ADDR and (any(w in subj for w in UNSUB_WORDS) or
                                               any(w in text[:3000] for w in UNSUB_WORDS)):
                items.append({"email": frm, "reason": "수신거부 회신", "recent": recent})
            elif frm and frm != FROM_ADDR and not frm.endswith(tuple("@" + d for d in OWN_DOMAINS)):
                items.append({"email": frm, "reason": "답장", "recent": recent})
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
    return items


def sent_recipients(user: str, password: str, days: int) -> dict[str, tuple[int, bool, str]]:
    """보낸편지함에서 최근 days 일 동안 우리 제휴 메일을 받은 주소
    → (실제로 받은 제목 번호(0부터), 키워드 맞춤 여부, 본문 'A'/'B'/''(비교 시작 전))."""
    since = (dt.datetime.now(KST) - dt.timedelta(days=days)).strftime("%d-%b-%Y")
    out: dict[str, tuple[int, bool, str]] = {}
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        imap.login(user, password)
        imap.select(sent_folder(imap), readonly=True)
        typ, data = imap.search(None, "SINCE", since)
        ids = data[0].split() if typ == "OK" and data and data[0] else []
        for i in range(0, len(ids), 500):
            typ, rows = imap.fetch(b",".join(ids[i:i + 500]), "(BODY.PEEK[HEADER.FIELDS (TO SUBJECT X-UT-VARIANT X-UT-FOLLOWUP)])")
            for r in rows or []:
                if not isinstance(r, tuple):
                    continue
                h = email.message_from_bytes(r[1])
                if h.get("X-UT-Followup"):
                    continue   # 후속 메일은 조합 통계에서 뺌
                subj = decode_header(h.get("Subject"))
                if any(k in subj for k in REPLY_SUBJECT_KEYS) and "보고" not in subj:
                    to = parseaddr(decode_header(h.get("To")))[1].lower()
                    if to:
                        var = (h.get("X-UT-Variant") or "").strip().split(";")
                        out[to] = (1 if ("페이백" in subj or "운영 안내" in subj) else 0, var[0] == "kw",   # 제목1=AI 관리 운영 제안(12/8까지는 환급 제안) · 제목2=페이백
                                   var[1] if len(var) > 1 else "")
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
    return out


def variant_report(sent: dict[str, tuple[int, bool, str]], found: list[dict]) -> str:
    """제목·첫 문단 조합별 보낸 수 · 답장 수 · 수신거부 수 (최근 STATS_DAYS 일)."""
    sent_set = set(sent)
    key = lambda a: (sent[a][0], -1 if sent[a][1] else variant_of(a)[1])  # noqa: E731  실제 받은 제목 · 첫 문단(-1=키워드)
    stats: dict[tuple[int, int], list[int]] = {}
    for a in sent_set:
        stats.setdefault(key(a), [0, 0, 0])[0] += 1
    seen: set[tuple[str, str]] = set()
    for f in found:
        if f["email"] not in sent_set or (f["email"], f["reason"]) in seen:
            continue
        seen.add((f["email"], f["reason"]))
        if f["reason"] == "답장":
            stats[key(f["email"])][1] += 1
        elif f["reason"] == "수신거부 회신":
            stats[key(f["email"])][2] += 1
    if not stats:
        return ""
    # 본문 A/B 비교표(맨 위)
    body: dict[str, list[int]] = {}
    for a in sent_set:
        if sent[a][2]:
            body.setdefault(sent[a][2], [0, 0, 0])[0] += 1
    seen_b: set[tuple[str, str]] = set()
    for f in found:
        b = sent.get(f["email"], (0, False, ""))[2]
        if not b or (f["email"], f["reason"]) in seen_b:
            continue
        seen_b.add((f["email"], f["reason"]))
        if f["reason"] == "답장":
            body[b][1] += 1
        elif f["reason"] == "수신거부 회신":
            body[b][2] += 1
    lines = []
    if body:
        lines += [f"[본문 A/B 비교, 최근 {STATS_DAYS}일] (A=이전 본문, B=AI 강조 본문)",
                  "본문 | 보낸 곳 | 관심 답장 | 답장률 | 수신거부 | 수신거부율"]
        for b in sorted(body):
            n, r, u = body[b]
            lines.append(f"본문{b} | {n} | {r} | {r / max(n, 1):.2%} | {u} | {u / max(n, 1):.2%}")
        lines.append("※ 본문별로 1,000곳 이상 보낸 뒤에 비교하세요. 그 전에는 우연에 따른 차이가 큽니다.")
        lines.append("")
    lines += [f"[제목·첫 문단 조합별 반응, 최근 {STATS_DAYS}일]",
             "조합 | 보낸 곳 | 답장 | 답장률 | 수신거부"]
    for (si, oi), (n, r, u) in sorted(stats.items(), key=lambda x: -(x[1][1] / max(x[1][0], 1))):
        lines.append(f"제목{si + 1}·{'키워드' if oi < 0 else f'문단{oi + 1}'} | {n} | {r} | {r / max(n, 1):.1%} | {u}")
    lines.append("(제목1=[제휴] 네이버 광고 AI 관리 운영 제안(12/8까지는 …광고비 10~12% 환급 제안) / 제목2=[제안] AI가 24시간 관리하는 네이버 광고 운영 안내(12/12까지는 …페이백 제안의 건))")
    return "\n".join(lines)


def sent_folder(imap: imaplib.IMAP4_SSL) -> str:
    typ, data = imap.list()
    for raw in data or []:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        m = re.search(r'\(([^)]*)\) "[^"]*" (.+)$', line)
        if m and "\\Sent" in m.group(1):
            return m.group(2).strip()
    # 표시가 없는 메일 서버(Daum 등): 이름으로 찾기 ('보낸편지함'의 IMAP 표기 포함)
    for raw in data or []:
        line = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw)
        m = re.search(r'\(([^)]*)\) "[^"]*" (.+)$', line)
        name = m.group(2).strip() if m else ""
        if re.search(r"sent|&vPSwuNO4ycDVaA-", name, re.I):
            return name
    raise RuntimeError("보낸편지함을 찾지 못함")


def count_sent(user: str, password: str, days: int) -> int:
    """보낸편지함에서 최근 days 일 동안 보낸 메일 수."""
    since = (dt.datetime.now(KST) - dt.timedelta(days=days)).strftime("%d-%b-%Y")
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        imap.login(user, password)
        folder = sent_folder(imap)
        imap.select(folder, readonly=True)
        typ, data = imap.search(None, "SINCE", since)
        return len(data[0].split()) if typ == "OK" and data and data[0] else 0
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass


def followup_targets(user: str, password: str, found: list[dict]) -> list[dict]:
    """보낸편지함에서 후속 메일을 보낼 곳: 첫 메일 후 FOLLOWUP_AFTER_DAYS~FOLLOWUP_MAX_DAYS 일 지났고,
    답장·수신거부·반송이 없고(같은 회사 도메인에서 온 답장 포함), 아직 후속 메일을 안 보낸 곳. 오래된 것부터."""
    now = dt.datetime.now(KST)
    since = max(now - dt.timedelta(days=FOLLOWUP_MAX_DAYS + 7),
                dt.datetime.fromisoformat(FOLLOWUP_FROM).replace(tzinfo=KST))
    start = dt.datetime.fromisoformat(FOLLOWUP_FROM).replace(tzinfo=KST)
    firsts: dict[str, dict] = {}
    done: set[str] = set()
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        imap.login(user, password)
        imap.select(sent_folder(imap), readonly=True)
        typ, data = imap.search(None, "SINCE", since.strftime("%d-%b-%Y"))
        ids = data[0].split() if typ == "OK" and data and data[0] else []
        for i in range(0, len(ids), 500):
            typ, rows = imap.fetch(b",".join(ids[i:i + 500]),
                                   "(BODY.PEEK[HEADER.FIELDS (TO SUBJECT DATE MESSAGE-ID X-UT-VARIANT X-UT-FOLLOWUP)])")
            for r in rows or []:
                if not isinstance(r, tuple):
                    continue
                h = email.message_from_bytes(r[1])
                to = parseaddr(decode_header(h.get("To")))[1].lower()
                if not to:
                    continue
                if h.get("X-UT-Followup"):
                    done.add(to)
                    continue
                if not h.get("X-UT-Variant"):
                    continue   # 보고·테스트 등 제휴 첫 메일이 아닌 것
                try:
                    when = email.utils.parsedate_to_datetime(h.get("Date")).astimezone(KST)
                except Exception:  # noqa: BLE001
                    continue
                if to not in firsts or when < firsts[to]["when"]:
                    firsts[to] = {"email": to, "when": when, "subject": decode_header(h.get("Subject")),
                                  "msgid": (h.get("Message-ID") or "").strip()}
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
    reacted = {f["email"] for f in found}
    reacted_doms = {e.rpartition("@")[2] for e in reacted} - COMMON_DOMAINS
    out = []
    for to, f in firsts.items():
        age = (now - f["when"]).days
        if f["when"] < start or age < FOLLOWUP_AFTER_DAYS or age > FOLLOWUP_MAX_DAYS:
            continue
        if to in done or to in reacted or to.rpartition("@")[2] in reacted_doms or unsuitable_address(to):
            continue
        out.append(f)
    return sorted(out, key=lambda x: x["when"])


def reply_list(found: list[dict], days: int = 3) -> str:
    """보고 메일에만 넣는 최근 답장 목록 (공개 로그에는 남기지 않음)."""
    rs = [f for f in found if f["reason"] in ("답장", "수신거부 회신")]
    if not rs:
        return f"[최근 {UNSUB_LOOKBACK_DAYS}일 jiwon 메일함에 온 답장] 없음"
    seen, lines = set(), [f"[최근 {UNSUB_LOOKBACK_DAYS}일 jiwon 메일함에 온 답장] {len(rs)}건, jiwon 메일함에서 확인하세요"]
    for f in rs:
        if (f["email"], f["reason"]) in seen:
            continue
        seen.add((f["email"], f["reason"]))
        lines.append(f"· {f['reason']}: {f['email']}")
    return "\n".join(lines)


def safety_check(found: list[dict], sent: int) -> str:
    """반송·수신거부 비율이 기준을 넘으면 멈춤 사유를, 괜찮으면 빈 문자열을 돌려줌."""
    bounces = {f["email"] for f in found if f.get("recent") and f["reason"] == "반송"}
    unsubs = {f["email"] for f in found if f.get("recent") and f["reason"] == "수신거부 회신"}
    if sent < SAFETY_MIN_SENT:
        log(f"안전장치: 최근 {SAFETY_WINDOW_DAYS}일 발송 {sent}통 (기준 {SAFETY_MIN_SENT}통 미만이라 비율 확인 생략)")
        return ""
    br, ur = len(bounces) / sent, len(unsubs) / sent
    log(f"안전장치: 최근 {SAFETY_WINDOW_DAYS}일 발송 {sent}통 · 반송 {len(bounces)}건({br:.1%}) · 수신거부 {len(unsubs)}건({ur:.1%})")
    if br > BOUNCE_LIMIT:
        return (f"반송 비율 {br:.1%} (기준 {BOUNCE_LIMIT:.0%} 초과), 없는 주소가 많습니다. "
                "대상 목록을 정리한 뒤 다시 켜세요.")
    if ur > UNSUB_LIMIT:
        return (f"수신거부 비율 {ur:.1%} (기준 {UNSUB_LIMIT:.0%} 초과), 받는 분들의 거부가 많습니다. "
                "발송량을 줄이거나 내용을 바꾼 뒤 다시 켜세요.")
    return ""


def send_report(user: str, password: str, report_to: str, subject: str, body: str) -> None:
    try:
        rep = EmailMessage(policy=email.policy.SMTP)
        rep["From"] = Address(FROM_NAME, addr_spec=FROM_ADDR)
        rep["To"] = report_to
        rep["Subject"] = subject
        rep["Date"] = format_datetime(dt.datetime.now(KST))
        rep["Message-ID"] = make_msgid(domain=FROM_ADDR.split("@")[1])
        rep.set_content(body)
        m2 = Mailer(user, password)
        m2.send(rep, report_to)
        m2.close()
    except Exception as e:  # noqa: BLE001
        log(f"보고 메일 실패: {type(e).__name__}")


def write_summary(text: str) -> None:
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary_file:
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write("## 제휴 제안 메일 발송 결과\n\n```\n" + text + "\n```\n")


# ───────── 실행 ─────────
def main() -> None:
    mode = env("MODE", required=False, default="send").lower()
    today_kst = dt.datetime.now(KST).date()
    if mode == "send" and os.environ.get("TRIGGER") == "schedule" and (
            rest_day(today_kst)):
        log(f"오늘({today_kst})은 쉬는 날({rest_day(today_kst)})이라 자동 발송을 하지 않습니다.")
        return
    smtp_user, smtp_pass = env("SMTP_USER"), env("SMTP_PASS")
    report_to = env("REPORT_TO")
    bodies = []
    for _, fn in BODY_FILES:
        h = (HERE / fn).read_text(encoding="utf-8")
        bodies.append((None, h.strip() + "\n") if fn.endswith(".txt") else (h, html_to_text(h)))
    html, text = bodies[0]
    today = dt.datetime.now(KST).date()

    if mode == "test":
        # 매번 새로 접속해 3통을 보내 접속·인증이 안정적인지 확인
        results = []
        for n in range(1, 4):
            mailer = Mailer(smtp_user, smtp_pass)
            try:
                bh, bt = bodies[(n - 1) % len(bodies)]
                tmsg = build_message(report_to, bh, bt, "테스트업체")
                mailer.send(tmsg, report_to)
                results.append(f"{n}번째: 성공")
            except Exception as e:  # noqa: BLE001
                ip = re.search(r"ip: \[([0-9.]+)\]", str(e))
                results.append(f"{n}번째: 실패 ({public_error(e)}{' / 서버 ' + ip.group(1) if ip else ''})")
            finally:
                mailer.close()
            if n < 3:
                time.sleep(15)
        for r in results:
            log(r)
        log("테스트 메일은 REPORT_TO 로만 보냈고, 시트에는 기록하지 않았습니다.")
        if any("실패" in r for r in results):
            sys.exit(1)
        return

    if mode == "seed":
        # 받은편지함 위치 확인: 주소마다 본문A·본문B·후속 메일을 실제와 똑같이 1통씩
        seeds = [a.strip() for a in os.environ.get("SEED_TO", "").split(",") if "@" in a] or [report_to]
        n_ok = 0
        mailer = Mailer(smtp_user, smtp_pass)
        try:
            for a in seeds:
                for bi, (bh, bt) in enumerate(bodies):
                    m = build_message(a, bh, bt, "테스트업체", kw="테스트키워드")
                    m.replace_header("Subject", f"{m['Subject']} [{BODY_FILES[bi][0]}]")
                    mailer.send(m, a)
                    n_ok += 1
                    time.sleep(20)
                mailer.send(build_followup(a, SUBJECT, ""), a)
                n_ok += 1
                time.sleep(20)
        finally:
            mailer.close()
        log(f"시험 발송 {len(seeds)}개 주소 · {n_ok}통 완료. 각 메일함에서 기본/프로모션/업데이트/스팸 중 어디 있는지 확인하세요.")
        return

    sheet = Sheet(env("SHEET_API_URL"), env("SHEET_API_TOKEN"))

    # 1) 수신거부·반송 반영
    found: list[dict] = []
    try:
        found = scan_mailbox(smtp_user, smtp_pass)
        added = sheet.suppress([f for f in found if f["reason"] != "답장"]) if mode == "send" else 0
        log(f"수신거부·반송 확인: 찾은 {len(found)}건, 새로 등록 {added}건")
    except Exception as e:  # noqa: BLE001
        log(f"수신거부 확인은 건너뜀(발송은 계속): {type(e).__name__}")

    # 1-2) 안전장치: 반송·수신거부 비율이 높으면 오늘은 보내지 않음
    if os.environ.get("SAFETY_OFF", "").strip() != "1":
        try:
            halt = safety_check(found, count_sent(smtp_user, smtp_pass, SAFETY_WINDOW_DAYS))
        except Exception as e:  # noqa: BLE001
            halt = ""
            log(f"안전장치 확인은 건너뜀(발송은 계속): {type(e).__name__}")
        if halt:
            body = (f"날짜: {today}\n오늘은 발송하지 않았습니다.\n\n멈춘 이유: {halt}\n\n"
                    "계정 정지와 도메인 평판 하락을 막기 위한 자동 안전장치입니다.\n"
                    "다음 날에도 비율이 내려가지 않으면 계속 멈춰 있습니다.\n"
                    "그래도 보내려면 GitHub Variables 에 SAFETY_OFF=1 을 넣으세요(권장하지 않음).")
            log(body.replace("\n", " | "))
            if mode == "send":
                send_report(smtp_user, smtp_pass, report_to, f"[자동발송 멈춤] {today} 안전장치 작동 ({FROM_ADDR})", body)
            write_summary(body)
            return

    # 2) 대상 받아오기
    limit = today_limit(today)
    # 주소 점검에서 빠지는 곳을 채우려고 조금 넉넉히 받아옴(보내는 건 limit 통까지만)
    res = sheet.targets(limit + max(5, limit // 7) if limit else 0)
    targets, remaining = res["targets"], res["remaining"]
    log(f"오늘 목표 {limit}통 · 받아온 대상 {len(targets)}곳 · 남은 전체 대상 {remaining}곳")
    if "resendRemaining" in res:
        log(f"  └ 최우선(파워링크 광고주) {res.get('priorityRemaining', 0)}곳 · 파트너 풀 {res.get('poolRemaining', 0)}곳 · 예전 발송 명단 대조 {'함' if res.get('priorSentExcluded') else '못 함'}")
    # 12/30 요청: 전에 보낸 곳에는 다시 보내지 않음
    targets, held = drop_already_mailed(targets, bool(res.get("priorSentExcluded")))
    if held:
        log(held)
    fups: list[dict] = []
    if FOLLOWUP_SHARE > 0:
        try:
            fups = followup_targets(smtp_user, smtp_pass, found)
        except Exception as e:  # noqa: BLE001
            log(f"후속 메일 대상 확인은 건너뜀: {type(e).__name__}")
    fup_cap = int(limit * FOLLOWUP_SHARE)
    log(f"후속 메일 대상 {len(fups)}곳 (오늘 최대 {fup_cap}통)")
    if mode == "dry-run":
        doms: dict[str, int] = {}
        for t in targets:
            d = t["email"].split("@")[1].lower()
            d = d if d in FREE_MAIL else "회사 주소"       # 회사 도메인은 어느 업체인지 알 수 있음
            doms[d] = doms.get(d, 0) + 1
        log("대상 메일 종류(상위): " + ", ".join(f"{d} {n}" for d, n in sorted(doms.items(), key=lambda x: -x[1])[:8]))
        pri = [t for t in targets if str(t.get("id", "")).startswith("P")]
        kws = [t for t in pri if t.get("kw")]
        log(f"[배포 확인] 파워링크 업체 {len(pri)}곳 · 그중 키워드 있음 {len(kws)}곳"
            + (" → 시트 연결 코드 최신 버전 배포됨" if kws else
               (" → 키워드가 안 넘어옴: Apps Script 새 버전 배포 필요" if pri else " → 파워링크 업체가 없음(우선 발송 코드 배포 전이거나 다 보냄)")))
        log("dry-run 이라 발송하지 않았습니다.")
        return

    # 3) 1통씩 발송
    mailer = Mailer(smtp_user, smtp_pass)
    started = time.time()
    pending: list[dict] = []
    ok = fail = 0
    consecutive = 0
    stop_reason = held         # 보고 메일용 (서버가 보낸 원문)
    stop_open = held           # 공개 기록용 (주소 없이)
    gap = delay_range(min(limit, len(targets)) + min(fup_cap, len(fups)))
    skipped = 0
    fup_ok = 0
    for f in fups[:fup_cap]:
        if stop_reason or time.time() - started > STOP_AFTER_SEC:
            break
        try:
            mailer.send(build_followup(f["email"], f["subject"], f["msgid"]), f["email"])
            fup_ok += 1
            consecutive = 0
        except (smtplib.SMTPException, OSError) as e:
            consecutive += 1
            if is_fatal(e) and (consecutive >= MAX_CONSECUTIVE_ERRORS or isinstance(e, smtplib.SMTPAuthenticationError)
                                or is_sender_auth_error(e)):
                stop_reason = f"메일 서버 한도/인증 오류로 중단: {str(e)[:200]}"
                stop_open = f"메일 서버 한도/인증 오류로 중단: {public_error(e)}"
                break
            mailer.close()
        time.sleep(random.uniform(*gap))
    if fup_ok:
        log(f"후속 메일 {fup_ok}통 보냄")
    for i, t in enumerate(targets, 1):
        if stop_reason:
            break
        if ok >= limit:
            break
        why = unsuitable_address(t["email"])
        if why:
            ts = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M")
            pending.append({**t, "ts": ts, "result": f"건너뜀: {why}", "ok": False})
            skipped += 1
            continue
        if not domain_accepts_mail(t["email"]):
            ts = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M")
            pending.append({**t, "ts": ts, "result": "건너뜀: 메일 서버 없는 주소", "ok": False})
            skipped += 1
            continue
        if time.time() - started > STOP_AFTER_SEC:
            stop_reason = stop_open = f"시간 제한으로 {ok}통 보내고 멈춤 (남은 곳은 다음 날 발송)"
            break
        ts = dt.datetime.now(KST).strftime("%Y-%m-%d %H:%M")
        try:
            bh, bt = bodies[body_of(t["email"])]
            msg = build_message(t["email"], bh, bt, t.get("name", ""), kw=t.get("kw", ""))
            mailer.send(msg, t["email"])
            label = f"본문{BODY_FILES[body_of(t['email'])][0]}·" + pick_variant(t["email"], t.get("name", ""), t.get("kw", ""))[2]
            pending.append({**t, "ts": ts, "result": f"보냄 ({label})", "ok": True})
            ok += 1
            consecutive = 0
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError, smtplib.SMTPSenderRefused,
                smtplib.SMTPException, OSError) as e:
            consecutive += 1
            if is_fatal(e):
                # 한도·인증 문제: 이 업체는 기록하지 않음(다음 날 다시 보냄)
                log(f"{i}번째에서 서버 오류: {public_error(e)}")
                if (consecutive >= MAX_CONSECUTIVE_ERRORS or isinstance(e, smtplib.SMTPAuthenticationError)
                        or is_sender_auth_error(e)):
                    stop_reason = f"메일 서버 한도/인증 오류로 중단: {str(e)[:200]}"
                    stop_open = f"메일 서버 한도/인증 오류로 중단: {public_error(e)}"
                    break
                mailer.close()
                time.sleep(30)
                continue
            pending.append({**t, "ts": ts, "result": f"실패: {str(e)[:150]}", "ok": False})
            fail += 1
            if consecutive >= MAX_CONSECUTIVE_ERRORS * 3:
                stop_reason = f"연속 실패가 많아 중단: {str(e)[:200]}"
                stop_open = f"연속 실패가 많아 중단: {public_error(e)}"
                break
        tried = ok + fail
        if tried >= 50 and fail / tried > RUN_FAIL_LIMIT:
            stop_reason = stop_open = f"즉시 거절 비율 {fail / tried:.0%} (기준 {RUN_FAIL_LIMIT:.0%} 초과)로 중단"
            break
        if len(pending) >= RECORD_EVERY:
            sheet.record(pending)
            pending = []
        if i % 50 == 0:
            log(f"진행 {i}/{len(targets)} (성공 {ok}, 실패 {fail})")
        if i < len(targets) and ok < limit:
            time.sleep(random.uniform(*gap))
    sheet.record(pending)
    mailer.close()

    minutes = (time.time() - started) / 60
    left = max(remaining - ok - fail - skipped, 0)
    summary = (
        f"날짜: {today}\n오늘 새 업체 목표: {limit}통 (후속 메일은 별도)\n"
        f"새 업체 성공: {ok}통\n실패: {fail}통\n후속 메일(첫 메일 {FOLLOWUP_AFTER_DAYS}일 뒤 무응답 업체): {fup_ok}통\n"
        f"건너뜀(메일 서버 없음·부적합 주소): {skipped}곳\n"
        f"걸린 시간: 약 {minutes:.0f}분\n남은 대상: 약 {left}곳\n"
        + (f"중단 사유: {stop_reason}\n" if stop_reason else "")
        + "\n자세한 내역은 시트의 '자동발송_로그' 탭을 확인하세요."
    )
    try:
        vr = variant_report(sent_recipients(smtp_user, smtp_pass, STATS_DAYS), found)
        if vr:
            summary += "\n\n" + vr
    except Exception as e:  # noqa: BLE001
        log(f"조합별 반응 집계는 건너뜀: {type(e).__name__}")
    open_summary = summary.replace(f"중단 사유: {stop_reason}\n", f"중단 사유: {stop_open}\n") if stop_reason else summary
    log(open_summary.replace("\n", " | "))

    # 4) 보고 메일
    send_report(smtp_user, smtp_pass, report_to, f"[자동발송 보고] {today} 제휴 제안 메일 결과 ({FROM_ADDR})",
                summary + "\n\n" + reply_list(found))
    write_summary(open_summary)
    if stop_reason and ok == 0 and fup_ok == 0:
        sys.exit(1)


if __name__ == "__main__":
    try:
        main()
    except (smtplib.SMTPException, imaplib.IMAP4.error) as e:
        sys.exit(f"메일 서버 오류로 멈춤: {public_error(e)}")      # 오류 원문에 받는 분 주소가 있어 공개 기록에는 종류만
