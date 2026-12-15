"""하루 한 통 보고 모음: 지난 24시간 동안 메일함에 온 자동 보고 메일을 한 통으로 묶어 보냄.

- 읽는 곳: SMTP_USER 계정 메일함(IMAP, 읽기 전용으로 엶). 고객 메일은 건드리지 않고, 아래 규칙에 맞는 자동 보고만 고름.
- 보내는 곳: REPORT_TO(워크플로에서 DIGEST_TO 가 있으면 그 주소). 고객에게는 아무것도 보내지 않음.
- 급한 알림(광고 자동화 고장, 결제 문제 등)은 원래대로 따로 오고, 모음에는 "따로 온 급한 알림 N건"으로만 적음.
- DIGEST_ARCHIVE=on 일 때만, 모음에 담긴 원래 메일을 받은편지함에서 빼고 '보고모음' 라벨로 옮김(지우지 않음).
- 공개 저장소라 실행 기록(로그)에는 숫자만 남기고 메일 내용은 남기지 않음.
"""

from __future__ import annotations

import datetime as dt
import email
import email.header
import email.utils
import html
import imaplib
import os
import re
import sys
from email.message import Message

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from common import KST, log, mail  # noqa: E402

IMAP_HOST, IMAP_PORT = "imap.gmail.com", 993
ARCHIVE_LABEL = "보고모음"
MAX_LINES = 4      # 메일 한 통에서 가져올 요약 줄 수
MAX_CHARS = 140    # 요약 한 줄 최대 길이

# (분류 이름, 보낸 사람에 들어갈 글자, 제목에 들어갈 글자, 급한 알림인지)
# 위에서부터 처음 맞는 규칙 하나만 씀. 보낸 사람이나 제목 중 적힌 것이 모두 맞아야 함.
RULES: list[tuple[str, str, str, bool]] = [
    ("광고 자동화 고장", "", "[광고 자동화 점검]", True),
    ("결제 문제", "tosspayments", "", True),
    ("광고 긴급 알림", "", "[광고 긴급 알림]", os.environ.get("DIGEST_URGENT_ADS", "separate") == "separate"),
    ("유어딜", "no-reply@urdeal.kr", "", False),
    ("유어딜", "", "[유어딜 주간 보고]", False),
    ("유어딜", "", "[유어딜 아침 보고", False),
    ("광고 리포트", "", "[광고 리포트 결과]", False),
    ("제휴 제안 메일", "", "[자동발송 보고]", False),
    ("검색 노출 점검", "", "[검색 노출", False),
]
SECTION_ORDER = ["유어딜", "광고 리포트", "광고 긴급 알림", "제휴 제안 메일", "검색 노출 점검"]


def decode(value: str | None) -> str:
    if not value:
        return ""
    parts = []
    for text, charset in email.header.decode_header(value):
        if isinstance(text, bytes):
            parts.append(text.decode(charset or "utf-8", errors="replace"))
        else:
            parts.append(text)
    return re.sub(r"\s+", " ", "".join(parts)).strip()


def classify(sender: str, subject: str) -> tuple[str, bool] | None:
    s, t = sender.lower(), subject
    for name, need_from, need_subject, urgent in RULES:
        if need_from and need_from not in s:
            continue
        if need_subject and need_subject not in t:
            continue
        return name, urgent
    return None


def body_text(msg: Message) -> str:
    plain, rich = None, None
    for part in msg.walk() if msg.is_multipart() else [msg]:
        if part.get_content_maintype() == "multipart" or part.get_filename():
            continue
        ctype = part.get_content_type()
        try:
            raw = part.get_payload(decode=True) or b""
            text = raw.decode(part.get_content_charset() or "utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            continue
        if ctype == "text/plain" and plain is None:
            plain = text
        elif ctype == "text/html" and rich is None:
            rich = text
    if plain and plain.strip():
        return plain
    if rich:
        rich = re.sub(r"(?is)<(script|style).*?</\1>", " ", rich)
        rich = re.sub(r"(?i)<br\s*/?>|</(p|div|tr|li|h\d)>", "\n", rich)
        return html.unescape(re.sub(r"<[^>]+>", " ", rich))
    return ""


def summary_lines(text: str, subject: str) -> list[str]:
    """본문 앞쪽에서 의미 있는 줄 몇 개. 주소 · 인사말 · 제목 반복 · 구분선은 뺌."""
    out: list[str] = []
    for line in text.splitlines():
        line = re.sub(r"\s+", " ", line).strip(" \t-•·*>|")
        if len(line) < 4 or "http" in line or "@" in line:
            continue
        if re.fullmatch(r"[=\-_─━·.\s]+", line) or line in subject:
            continue
        if re.match(r"^(안녕하세요|대표님|감사합니다|이 메일은|수신 거부|unsubscribe)", line, re.I):
            continue
        out.append(line if len(line) <= MAX_CHARS else line[: MAX_CHARS - 1] + "…")
        if len(out) >= MAX_LINES:
            break
    return out


def all_mail_folder(imap: imaplib.IMAP4_SSL) -> str:
    typ, data = imap.list()
    for row in data or []:
        line = row.decode(errors="replace") if isinstance(row, bytes) else str(row)
        if "\\All" in line:
            return line.rsplit(' "/" ', 1)[-1].strip()
    return "INBOX"


def collect(user: str, password: str, now: dt.datetime, hours: int = 24) -> list[dict]:
    since = now - dt.timedelta(hours=hours)
    items: list[dict] = []
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        imap.login(user, password)
        imap.select(all_mail_folder(imap), readonly=True)
        typ, data = imap.uid("SEARCH", None, "SINCE", (since - dt.timedelta(days=1)).strftime("%d-%b-%Y"))
        uids = (data[0] or b"").split() if typ == "OK" else []
        seen: set[str] = set()
        for uid in uids:
            typ, rows = imap.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)])")
            if typ != "OK" or not rows or not isinstance(rows[0], tuple):
                continue
            head = email.message_from_bytes(rows[0][1])
            sender, subject = decode(head.get("From")), decode(head.get("Subject"))
            kind = classify(sender, subject)
            if not kind:
                continue
            try:
                sent = email.utils.parsedate_to_datetime(head.get("Date"))
            except Exception:  # noqa: BLE001
                continue
            if sent.tzinfo is None:
                sent = sent.replace(tzinfo=dt.timezone.utc)
            mid = (head.get("Message-ID") or "").strip() or f"uid-{uid.decode()}"
            if sent < since or mid in seen:
                continue
            seen.add(mid)
            typ, rows = imap.uid("FETCH", uid, "(BODY.PEEK[])")
            text = ""
            if typ == "OK" and rows and isinstance(rows[0], tuple):
                text = body_text(email.message_from_bytes(rows[0][1]))
            items.append({
                "uid": uid, "mid": mid, "section": kind[0], "urgent": kind[1],
                "subject": subject, "at": sent.astimezone(KST), "lines": summary_lines(text, subject),
            })
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
    items.sort(key=lambda x: x["at"])
    return items


def build(items: list[dict], now: dt.datetime) -> tuple[str, str]:
    normal = [i for i in items if not i["urgent"]]
    urgent = [i for i in items if i["urgent"]]
    subject = f"[하루 보고 모음] {now:%m-%d} · 보고 {len(normal)}통" + (f" · 따로 온 급한 알림 {len(urgent)}건" if urgent else "")
    out = [f"지난 24시간({now - dt.timedelta(hours=24):%m-%d %H:%M} ~ {now:%m-%d %H:%M}) 자동 보고 모음입니다.", ""]
    if urgent:
        out.append("■ 따로 보내 드린 급한 알림")
        for i in urgent:
            out.append(f"  - {i['at']:%m-%d %H:%M} {i['subject']}")
        out.append("")
    sections = SECTION_ORDER + sorted({i["section"] for i in normal} - set(SECTION_ORDER))
    for name in sections:
        group = [i for i in normal if i["section"] == name]
        if not group:
            continue
        out.append(f"■ {name} ({len(group)}통)")
        if name == "광고 긴급 알림" and len(group) > 3:
            out.append(f"  하루 동안 {len(group)}번 왔습니다. 마지막 알림 내용:")
            group = group[-1:]
        for i in group:
            out.append(f"  ▸ {i['at']:%m-%d %H:%M} {i['subject']}")
            out.extend(f"     {line}" for line in i["lines"])
        out.append("")
    if not normal and not urgent:
        out.append("지난 24시간 동안 온 자동 보고가 없습니다.")
    out.append("원래 메일은 지우지 않았습니다. 자세한 내용은 메일함에서 제목으로 찾으시면 됩니다.")
    return subject, "\n".join(out)


def imap_name(name: str) -> str:
    """메일함 이름을 IMAP 이 받는 모양(수정 UTF-7, RFC 3501)으로, 따옴표까지. 한글 라벨을 그대로 보내면 imaplib 가 멈춤 (12-16)."""
    import base64
    out, buf = [], []

    def flush():
        if buf:
            b = base64.b64encode("".join(buf).encode("utf-16-be")).decode().rstrip("=").replace("/", ",")
            out.append(f"&{b}-")
            buf.clear()
    for ch in name:
        if 0x20 <= ord(ch) <= 0x7E:
            flush()
            out.append("&-" if ch == "&" else ch)
        else:
            buf.append(ch)
    flush()
    return '"' + "".join(out).replace("\\", "\\\\").replace('"', '\\"') + '"'


def archive(user: str, password: str, items: list[dict]) -> int:
    """모음에 담은(급하지 않은) 원래 메일을 받은편지함에서 빼고 라벨을 붙임. 메일 자체는 지우지 않음."""
    mids = {i["mid"] for i in items if not i["urgent"]}
    if not mids:
        return 0
    moved = 0
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT)
    try:
        imap.login(user, password)
        label = imap_name(ARCHIVE_LABEL)
        imap.create(label)  # 이미 있으면 오류 응답만 오고 넘어감
        if imap.select("INBOX")[0] != "OK":
            return 0
        typ, data = imap.uid("SEARCH", None, "SINCE", (dt.datetime.now(KST) - dt.timedelta(days=2)).strftime("%d-%b-%Y"))
        for uid in (data[0] or b"").split() if typ == "OK" else []:
            typ, rows = imap.uid("FETCH", uid, "(BODY.PEEK[HEADER.FIELDS (MESSAGE-ID)])")
            if typ != "OK" or not rows or not isinstance(rows[0], tuple):
                continue
            mid = (email.message_from_bytes(rows[0][1]).get("Message-ID") or "").strip()
            if mid in mids and imap.uid("COPY", uid, label)[0] == "OK":
                imap.uid("STORE", uid, "+FLAGS", r"(\Deleted)")  # Gmail: 받은편지함에서만 빠짐(보관)
                moved += 1
        imap.expunge()
    finally:
        try:
            imap.logout()
        except Exception:  # noqa: BLE001
            pass
    return moved


def main() -> None:
    user, pw = os.environ.get("SMTP_USER", "").strip(), os.environ.get("SMTP_PASS", "")
    if not (user and pw):
        sys.exit("메일 설정(SMTP_USER · SMTP_PASS)이 없어 보고 모음을 만들 수 없습니다")
    now = dt.datetime.now(KST)
    items = collect(user, pw, now)
    normal = sum(1 for i in items if not i["urgent"])
    log(f"모은 보고 {normal}통 · 급한 알림 {len(items) - normal}건")
    subject, text = build(items, now)
    if os.environ.get("DIGEST_DRY_RUN", "on") == "on":
        log("시험 실행이라 메일을 보내지 않았습니다 (내용은 공개 기록에 남기지 않음)")
        return
    mail(subject, text)
    if os.environ.get("DIGEST_ARCHIVE", "off") == "on":
        try:      # 모음 메일은 이미 보냈으니, 정리가 실패해도 실행 전체를 실패로 만들지 않음 (원래 메일은 받은편지함에 그대로)
            log(f"받은편지함에서 '{ARCHIVE_LABEL}' 라벨로 옮긴 원래 메일 {archive(user, pw, items)}통")
        except Exception as e:  # noqa: BLE001
            log(f"원래 메일 정리 실패 ({type(e).__name__}), 받은편지함에 그대로 둠")


if __name__ == "__main__":
    main()
