"""
다음 메일(jiwon@ur-team.com)에서 세금계산서 메일을 찾아, 정산 사이트용 앱스 스크립트에 저장합니다.

- 국세청 메일 제목: "리스터코퍼레이션 (호자 인터내셔널->리스터코퍼레이션)"  → 발행 회사 = 화살표 앞
- 팝빌 등 메일 제목: "[애드서포터]에서 전자세금계산서가 발행 되었습니다."  → 발행 회사 = 대괄호 안
- 메일 본문·첨부에서 공급가액/세액을 읽어 함께 저장 → 정산 사이트에서 정산액과 자동 대조
- 저장 후 앱스 스크립트의 daily(재안내·요약 메일, 하루 1번)를 호출
- 저장소가 공개라서 실행 기록(로그)에는 회사 이름·금액을 남기지 않고 개수만 남깁니다.

환경 변수
  SMTP_USER / SMTP_PASS   다음 메일 아이디 / 앱 비밀번호 (제휴 메일 발송과 같은 값)
  MAILER_URL              정산 사이트 [메일 자동 발송]에 넣은 앱스 스크립트 웹 앱 주소
  MAILER_SECRET           그 앱스 스크립트의 SECRET 비밀번호
  DAYS                    최근 며칠치를 볼지 (기본 60)
"""
from __future__ import annotations

import datetime as dt
import email
import imaplib
import json
import os
import re
import sys
import urllib.request
from email.header import decode_header as _decode_header
from email.utils import parsedate_to_datetime

IMAP_HOST, IMAP_PORT = "imap.daum.net", 993
KST = dt.timezone(dt.timedelta(hours=9))

NTS_SENDER = re.compile(r"국세청|hometax|nts\.go\.kr", re.I)
NTS_SUBJECT = re.compile(r"\s\((.+?)\s*->")                       # (발행회사->받는회사)
ETAX_SUBJECT = re.compile(r"\[([^\[\]]+)\]\s*에서\s*전자\s*\(?세금\)?\s*계산서")  # [회사]에서 전자세금계산서
XML_SUPPLY = re.compile(r"<(?:\w+:)?ChargeTotalAmount>\s*([\d.]+)\s*<", re.I)
XML_TAX = re.compile(r"<(?:\w+:)?TaxTotalAmount>\s*([\d.]+)\s*<", re.I)
NUM = re.compile(r"(?<![\d.])\d{1,3}(?:,\d{3})+(?![\d,])|(?<![\d.,])\d{4,}(?![\d,])")
SKIP_FLAGS = ("\\Sent", "\\Trash", "\\Junk", "\\Drafts")


def decode(v: str | None) -> str:
    if not v:
        return ""
    out = []
    for part, enc in _decode_header(v):
        if isinstance(part, bytes):
            out.append(part.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(part)
    return "".join(out)


def issuers_from(sender: str, subject: str) -> list[str]:
    names: list[str] = []
    if NTS_SENDER.search(sender):
        names += [m.strip() for m in NTS_SUBJECT.findall(" " + subject)]
    names += [m.strip() for m in ETAX_SUBJECT.findall(subject)]
    return [n for n in names if len(n.replace(" ", "")) >= 2]


def message_texts(msg: email.message.Message) -> list[str]:
    """본문(텍스트·HTML)과 HTML/XML 첨부의 글자들."""
    texts = []
    for part in msg.walk():
        ctype = part.get_content_type()
        name = (part.get_filename() or "").lower()
        if part.is_multipart():
            continue
        if not (ctype.startswith("text/") or ctype in ("application/xml",) or name.endswith((".htm", ".html", ".xml"))):
            continue
        try:
            raw = part.get_payload(decode=True) or b""
        except Exception:
            continue
        charset = part.get_content_charset() or ""
        for enc in [charset, "utf-8", "euc-kr", "cp949"]:
            if not enc:
                continue
            try:
                texts.append(raw.decode(enc))
                break
            except Exception:
                continue
    return texts


def parse_amount(texts: list[str]) -> dict | None:
    """공급가액·세액 찾기. 1) XML 표준 항목  2) 나란히 있는 두 숫자 중 뒤 숫자가 앞 숫자의 10%인 쌍."""
    for t in texts:
        s, x = XML_SUPPLY.search(t), XML_TAX.search(t)
        if s and x:
            supply, tax = int(float(s.group(1))), int(float(x.group(1)))
            if supply > 0:
                return {"supply": supply, "tax": tax, "total": supply + tax}
    for t in texts:
        plain = re.sub(r"<[^>]+>", " ", t)
        plain = re.sub(r"&nbsp;|&#160;", " ", plain)
        nums = [int(m.group(0).replace(",", "")) for m in NUM.finditer(plain)]
        for a, b in zip(nums, nums[1:]):
            if a >= 1000 and abs(b - a * 0.1) <= 1:
                return {"supply": a, "tax": b, "total": a + b}
    return None


def folders(imap: imaplib.IMAP4_SSL) -> list[str]:
    typ, data = imap.list()
    result = []
    for raw in data or []:
        line = raw.decode(errors="replace") if isinstance(raw, bytes) else str(raw)
        flags = line[line.find("(") + 1:line.find(")")]
        if any(f in flags for f in SKIP_FLAGS) or "\\Noselect" in flags:
            continue
        m = re.search(r'"([^"]*)"\s*$', line) or re.search(r"\s(\S+)\s*$", line)
        if m:
            result.append(m.group(1))
    return result or ["INBOX"]


def scan(user: str, password: str, days: int) -> list[dict]:
    since = (dt.date.today() - dt.timedelta(days=days)).strftime("%d-%b-%Y")
    found: dict[str, dict] = {}
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        imap.login(user, password)
        for box in folders(imap):
            typ, _ = imap.select('"' + box + '"', readonly=True)
            if typ != "OK":
                continue
            typ, data = imap.search(None, "SINCE", since)
            ids = (data[0] or b"").split() if typ == "OK" else []
            for i in range(0, len(ids), 200):
                chunk = b",".join(ids[i:i + 200]).decode()
                typ, rows = imap.fetch(chunk, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
                for row in rows or []:
                    if not isinstance(row, tuple):
                        continue
                    msg = email.message_from_bytes(row[1])
                    names = issuers_from(decode(msg.get("From")), decode(msg.get("Subject")))
                    if not names:
                        continue
                    try:
                        when = parsedate_to_datetime(msg.get("Date")).astimezone(KST)
                    except Exception:
                        when = dt.datetime.now(KST)
                    day = when.strftime("%Y/%m/%d")
                    amount = None
                    head = row[0].decode(errors="replace") if isinstance(row[0], bytes) else str(row[0])
                    mid = head.split()[0]
                    try:
                        t2, full = imap.fetch(mid, "(BODY.PEEK[])")
                        for fr in full or []:
                            if isinstance(fr, tuple):
                                amount = parse_amount(message_texts(email.message_from_bytes(fr[1])))
                                break
                    except Exception:
                        amount = None
                    for n in names:
                        item = {"issuer": n, "date": day}
                        if amount and len(names) == 1:
                            item.update(amount)
                        found[n + "|" + day] = item
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return list(found.values())


def post(url: str, payload: dict) -> dict:
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "text/plain;charset=utf-8"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as res:   # 앱스 스크립트는 302로 결과 주소를 돌려줌 → 자동으로 따라감
        return json.loads(res.read().decode("utf-8"))


def main() -> None:
    url = os.environ.get("MAILER_URL", "").strip()
    secret = os.environ.get("MAILER_SECRET", "").strip()
    user = os.environ.get("SMTP_USER", "").strip()
    password = os.environ.get("SMTP_PASS", "").strip()
    if not (url and secret):
        print("MAILER_URL / MAILER_SECRET 이 아직 등록되지 않아 건너뜁니다.")
        return
    if not (user and password):
        sys.exit("SMTP_USER / SMTP_PASS (다음 메일 로그인 정보)가 없습니다.")

    invoices = scan(user, password, int(os.environ.get("DAYS", "60") or 60))
    res = post(url, {"secret": secret, "action": "saveInvoices", "invoices": invoices})
    if not res.get("ok"):
        sys.exit("앱스 스크립트 저장 실패: " + str(res.get("error")))
    with_amount = sum(1 for v in invoices if v.get("supply"))
    # 재안내·요약 메일 (앱스 스크립트가 하루 1번만 실제로 보냄). 옛날 코드면 알 수 없는 요청 → 무시
    daily_note = ""
    try:
        d = post(url, {"secret": secret, "action": "daily"})
        if d.get("ok") and not d.get("skipped"):
            daily_note = f" · 오늘 요약 메일 보냄 (재안내 {d.get('reminded', 0)}건)"
        elif not d.get("ok"):
            daily_note = " · 요약 메일: 앱스 스크립트 코드 업데이트 필요"
    except Exception as e:
        daily_note = f" · 요약 메일 호출 실패({type(e).__name__})"
    # 공개 저장소라서 회사 이름·금액은 남기지 않고 개수만 기록
    msg = (f"계산서 메일 {len(invoices)}건 확인 (금액 읽음 {with_amount}건) · 새로 저장 {res.get('added', 0)}건 · "
           f"보관 중 {res.get('total', 0)}건{daily_note}")
    print(msg)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(msg + "\n")


if __name__ == "__main__":
    main()
