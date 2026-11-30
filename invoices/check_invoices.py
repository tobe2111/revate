"""
다음 메일(jiwon@ur-team.com)에서 세금계산서 메일을 찾아, 정산 사이트용 앱스 스크립트에 저장합니다.

- 국세청 메일 제목: "리스터코퍼레이션 (호자 인터내셔널->리스터코퍼레이션)"  → 발행 회사 = 화살표 앞
- 팝빌 등 메일 제목: "[애드서포터]에서 전자세금계산서가 발행 되었습니다."  → 발행 회사 = 대괄호 안
- 저장소가 공개라서 실행 기록(로그)에는 회사 이름을 남기지 않고 개수만 남깁니다.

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
                    for n in names:
                        found[n + "|" + day] = {"issuer": n, "date": day}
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
    # 공개 저장소라서 회사 이름은 남기지 않고 개수만 기록
    msg = f"계산서 메일 {len(invoices)}건 확인 · 새로 저장 {res.get('added', 0)}건 · 보관 중 {res.get('total', 0)}건"
    print(msg)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(msg + "\n")


if __name__ == "__main__":
    main()
