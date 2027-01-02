"""
jiwon@ur-team.com 메일함(구글 워크스페이스)에서 세금계산서 메일을 찾아, 정산 사이트용 앱스 스크립트에 저장합니다.

- 국세청 메일 제목: "리스터코퍼레이션 (호자 인터내셔널->리스터코퍼레이션)"  → 발행 회사 = 화살표 앞
- 팝빌 등 메일 제목: "[애드서포터]에서 전자세금계산서가 발행 되었습니다."  → 발행 회사 = 대괄호 안
- 메일 본문·첨부에서 공급가액/세액을 읽어 함께 저장 → 정산 사이트에서 정산액과 자동 대조
  · 국세청 메일은 금액이 '보안메일' 첨부(NTS_eTaxInvoice.html)에 암호화돼 있어서,
    브라우저(Playwright)로 첨부를 열고 사업자등록번호를 넣어 사람이 보는 것과 똑같이 읽음
- 저장 후 앱스 스크립트의 daily(재안내·요약 메일, 하루 1번)를 호출
- 보낸 곳 확인: 보낸 사람 이름 · 제목은 누구나 지어낼 수 있어, 메일 서버(구글)가 남긴 인증 결과로 보낸 도메인이 진짜인 메일만 봄.
  보안메일 첨부를 브라우저로 여는 것은 국세청 도메인에서 온 것만, 국세청 밖으로의 접속은 막고 엶
- 저장소가 공개라서 실행 기록(로그)에는 회사 이름·금액을 남기지 않고 개수만 남깁니다.

환경 변수
  SMTP_USER / SMTP_PASS   jiwon@ur-team.com / 구글 앱 비밀번호 (제휴 메일 발송과 같은 값)
  MAILER_URL              정산 사이트 [메일 자동 발송]에 넣은 앱스 스크립트 웹 앱 주소
  MAILER_SECRET           그 앱스 스크립트의 SECRET 비밀번호
  DAYS                    최근 며칠치를 볼지 (기본 60)
  INVOICE_SENDERS         (선택) 국세청 말고 세금계산서 메일을 받을 발행 서비스의 메일 도메인, 쉼표로 여러 개. 비우면 보낸 곳이 확인된 메일은 모두 봄
  BIZ_NO                  리스터코퍼레이션 사업자등록번호 10자리 (국세청 '보안메일' 첨부를 열어 금액을 읽을 때 사용)
"""
from __future__ import annotations

import datetime as dt
import email
import imaplib
import json
import os
import re
import sys
import time
import urllib.request
from email.header import decode_header as _decode_header
from email.utils import getaddresses, parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlsplit

IMAP_HOST, IMAP_PORT = "imap.gmail.com", 993
# 기다리는 시간 한도. 예전엔 한도가 없어 메일 서버나 보안메일 화면이 멈추면 20분을 기다리다 작업이 통째로 취소됐음 (2027-01-01)
IMAP_WAIT = 60            # 메일 서버가 이만큼(초) 답이 없으면 끊고 다시
PAGE_WAIT = 5000          # 보안메일 화면의 누르기 · 채우기 (밀리초)
SECURE_BUDGET = 600       # 보안메일을 여는 데 쓰는 시간 모두 합쳐(초). 넘으면 나머지는 금액 없이 저장하고 다음 실행이 다시 봄
KST = dt.timezone(dt.timedelta(hours=9))
HEAD_FIELDS = "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID AUTHENTICATION-RESULTS)])"

NTS_LIKE = re.compile(r"국세청|hometax|nts\.go\.kr", re.I)      # 국세청처럼 보이는 메일 (쓰지 않은 것을 셀 때만)
NTS_DOMAINS = ("nts.go.kr", "hometax.go.kr")      # 국세청 · 홈택스
SERVICE_DOMAINS = ("popbill.com",)                # 회사 이름 · 주소로 보내 주는 발행 서비스 (보낸 사람 주소는 회사여도 인증은 서비스 도메인)
AUTH_HOST = "mx.google.com"                       # 메일함이 구글이라 인증 결과는 구글이 맨 위에 적은 것만 믿음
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
            try:
                out.append(part.decode(enc or "utf-8", errors="replace"))
            except LookupError:      # 모르는 글자 방식으로 적힌 메일 하나가 확인 전체를 멈추지 않게
                out.append(part.decode("utf-8", errors="replace"))
        else:
            out.append(part)
    return "".join(out)


def within(domain: str, parents) -> bool:
    return any(domain == p or domain.endswith("." + p) for p in parents)


def from_domain(msg: email.message.Message) -> str:
    """보낸 사람 주소의 도메인 (이름 칸은 보지 않음). 보낸 사람이 없거나 여럿이면 빈 글자."""
    raw = msg.get_all("From") or []
    addrs = [a for _, a in getaddresses([str(raw[0])])] if len(raw) == 1 else []
    return addrs[0].rpartition("@")[2].strip().lower().rstrip(".") if len(addrs) == 1 and addrs[0].count("@") == 1 else ""


def _bare(v: str) -> str:
    """머리글에서 따옴표 안의 글과 (설명)을 지움. 그 안에는 보낸 사람이 지어낸 글이 들어갈 수 있음. 짝이 안 맞으면 빈 글자."""
    out, quoted, depth, skip = [], False, 0, False
    for ch in v:
        if skip:
            skip = False
        elif ch == "\\":
            skip = True
        elif ch == '"':
            quoted = not quoted
        elif quoted:
            pass
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth < 0:
                return ""
        elif not depth:
            out.append(ch)
    return "" if quoted or depth else "".join(out)


def proven_domains(msg: email.message.Message) -> set[str]:
    """메일 서버가 '진짜'라고 확인한 보낸 도메인들 (DKIM · SPF · DMARC 통과). 맨 위의 구글 인증 결과 하나만 봄."""
    heads = msg.get_all("Authentication-Results") or []
    parts = _bare(str(heads[0])).split(";") if heads else []
    if not parts or (parts[0].split() or [""])[0].lower() != AUTH_HOST:
        return set()
    out = set()
    for part in parts[1:]:
        words = part.split()
        want = {"dkim=pass": ("header.d", "header.i"), "spf=pass": ("smtp.mailfrom",), "dmarc=pass": ("header.from",)}.get(words[0].lower() if words else "")
        for w in words[1:] if want else []:
            k, _, v = w.partition("=")
            if k.lower() in want and v:
                out.add(v.rpartition("@")[2].lower().rstrip("."))
    return {d for d in out if "." in d}


def origin(msg: email.message.Message, allowed=()) -> str:
    """어디서 온 메일인지: 'nts'(국세청) · 'etax'(발행 서비스 · 회사) · ''(확인 안 됨, 쓰지 않음).
    allowed(INVOICE_SENDERS)가 있으면 국세청 말고는 그 도메인만."""
    dom, proven = from_domain(msg), proven_domains(msg)
    sure = bool(dom) and any(within(dom, [d]) or within(d, [dom]) for d in proven)
    if sure and within(dom, NTS_DOMAINS):
        return "nts"
    if allowed:
        return "etax" if (sure and within(dom, allowed)) or any(within(d, allowed) for d in proven) else ""
    return "etax" if sure or any(within(d, SERVICE_DOMAINS) for d in proven) else ""


def issuers_from(nts: bool, subject: str) -> list[str]:
    names: list[str] = []
    if nts:
        names += [m.strip() for m in NTS_SUBJECT.findall(" " + subject)]
    names += [m.strip() for m in ETAX_SUBJECT.findall(subject)]
    return [n for n in names if len(n.replace(" ", "")) >= 2]


def is_secure_mail(text: str) -> bool:
    return "idCriPcContents" in text or "보안메일" in text[:3000]


def secure_attachments(msg: email.message.Message) -> list[bytes]:
    """국세청 보안메일 첨부(암호화된 HTML) 원본."""
    out = []
    for part in msg.walk():
        if part.is_multipart():
            continue
        name = (part.get_filename() or "").lower()
        if not (name.endswith((".htm", ".html")) or part.get_content_type() == "text/html"):
            continue
        raw = part.get_payload(decode=True) or b""
        if b"idCriPcContents" in raw:
            out.append(raw)
    return out


def message_texts(msg: email.message.Message) -> list[str]:
    """본문(텍스트·HTML)과 HTML/XML 첨부의 글자들 (암호화된 보안메일은 제외)."""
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
                t = raw.decode(enc)
                if not is_secure_mail(t):
                    texts.append(t)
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


def allowed_request(url: str, own: str) -> bool:
    """보안메일 화면이 불러도 되는 것: 첨부 자신 · 글 안에 든 그림 · 국세청 주소(https)."""
    u = urlsplit(url)
    if u.scheme in ("data", "blob", "about"):
        return True
    if u.scheme == "file":
        return url.partition("#")[0].partition("?")[0] == own
    return u.scheme == "https" and within((u.hostname or "").lower(), NTS_DOMAINS)


class SecureMailReader:
    """국세청 보안메일 첨부를 브라우저로 열어 사업자등록번호로 풀고, 화면 글자를 돌려줌."""

    def __init__(self, biz_no: str):
        self.biz_no = re.sub(r"\D", "", biz_no)
        self.ok = 0
        self.fail: dict[str, int] = {}
        self._pw = self._browser = None
        self.spent = 0.0
        self.blocked = 0          # 막은 접속 수

    def _start(self) -> bool:
        if self._browser:
            return True
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            self._note("Playwright 없음")
            return False
        self._pw = sync_playwright().start()
        # 보안메일은 자바스크립트로 풀어야 읽힘. 대신 국세청 말고는 어디에도 접속하지 못하게 막음 (아래 _guard 와 두 겹)
        self._browser = self._pw.chromium.launch(args=["--host-resolver-rules=MAP * ~NOTFOUND" + "".join(f", EXCLUDE {p}, EXCLUDE *.{p}" for p in NTS_DOMAINS)])
        return True

    def _guard(self, own: str):
        def check(route) -> None:
            if allowed_request(route.request.url, own):
                route.continue_()
            else:
                self.blocked += 1
                route.abort()
        return check

    def _note(self, why: str) -> None:
        self.fail[why] = self.fail.get(why, 0) + 1

    def read(self, html: bytes) -> str | None:
        if len(self.biz_no) != 10:
            return None
        if self.spent >= SECURE_BUDGET:
            self._note("시간이 모자라 다음에")
            return None
        t0 = time.monotonic()
        try:
            return self._read(html) if self._start() else None
        finally:
            self.spent += time.monotonic() - t0

    def _read(self, html: bytes) -> str | None:
        import tempfile
        path = None
        page = context = None
        try:
            with tempfile.NamedTemporaryFile("wb", suffix=".html", delete=False) as f:
                f.write(html)
                path = f.name
            context = self._browser.new_context(viewport={"width": 1280, "height": 1600}, accept_downloads=False, service_workers="block")
            own = Path(path).as_uri()
            context.route("**/*", self._guard(own))
            page = context.new_page()
            page.set_default_timeout(PAGE_WAIT)
            page.on("dialog", lambda d: (self._note("알림창: 비밀번호 오류?"), d.dismiss()))
            page.goto(own, wait_until="load", timeout=60000)
            page.wait_for_timeout(1500)
            box = page.locator("#idPcPwd")
            if not box.count() or not box.first.is_visible():
                box = page.locator("input[type=password]:visible")
            if not box.count():
                self._note("비밀번호 칸 없음")
                return None
            box.first.fill(self.biz_no)
            box.first.press("Enter")
            page.wait_for_timeout(2500)
            text = self._all_text(page)
            if "공급가액" not in text:
                # Enter로 안 열리면 '확인' 버튼 누르기
                for sel in ["text=확인", "img[alt*=확인]", "input[type=button][value*=확인]", "button:has-text('확인')"]:
                    btn = page.locator(sel)
                    for i in range(btn.count()):
                        try:
                            if btn.nth(i).is_visible():
                                btn.nth(i).click()
                                page.wait_for_timeout(2500)
                                break
                        except Exception:
                            continue
                    text = self._all_text(page)
                    if "공급가액" in text:
                        break
            if "공급가액" not in text:
                self._note("열었지만 금액 글자 없음")
                return None
            self.ok += 1
            return text
        except Exception as e:
            self._note("오류 " + type(e).__name__)
            return None
        finally:
            if context:
                try:
                    context.close()
                except Exception:
                    pass
            if path:
                try:
                    os.unlink(path)
                except Exception:
                    pass

    @staticmethod
    def _all_text(page) -> str:
        parts = []
        for fr in page.frames:
            try:
                parts.append(fr.inner_text("body", timeout=3000))
            except Exception:
                pass
        return "\n".join(parts)

    def close(self) -> None:
        try:
            if self._browser:
                self._browser.close()
            if self._pw:
                self._pw.stop()
        except Exception:
            pass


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


def scan(user: str, password: str, days: int, reader: "SecureMailReader | None" = None, allowed=(), skipped: dict | None = None) -> list[dict]:
    """skipped: 제목은 세금계산서인데 보낸 곳이 확인되지 않아 쓰지 않은 메일 수를 까닭별로 적어 줌."""
    since = (dt.date.today() - dt.timedelta(days=days)).strftime("%d-%b-%Y")
    found: dict[str, dict] = {}
    from_nts: set[str] = set()       # 국세청 메일에서 금액까지 읽은 것, 다른 메일의 금액으로 덮지 않음
    if skipped is not None:
        skipped.clear()
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=IMAP_WAIT)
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
                typ, rows = imap.fetch(chunk, HEAD_FIELDS)
                for row in rows or []:
                    if not isinstance(row, tuple):
                        continue
                    msg = email.message_from_bytes(row[1])
                    kind, subject = origin(msg, allowed), decode(msg.get("Subject"))
                    names = issuers_from(kind == "nts", subject)
                    if not kind or not names:
                        if skipped is not None and issuers_from(bool(NTS_LIKE.search(decode(msg.get("From")))), subject):
                            why = "인증 기록 없음" if not msg.get("Authentication-Results") else "보낸 곳 확인 안 됨" if not kind else "국세청 주소가 아님"
                            skipped[why] = skipped.get(why, 0) + 1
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
                                full_msg = email.message_from_bytes(fr[1])
                                amount = parse_amount(message_texts(full_msg))
                                if not amount and reader and kind == "nts":
                                    for att in secure_attachments(full_msg):
                                        text = reader.read(att)
                                        if text:
                                            amount = parse_amount([text])
                                            if amount:
                                                break
                                            reader._note("금액 숫자 못 찾음")
                                break
                    except Exception:
                        amount = None
                    for n in names:
                        item = {"issuer": n, "date": day}
                        if amount and len(names) == 1:
                            item.update(amount)
                        if n + "|" + day in from_nts and kind != "nts":
                            continue
                        found[n + "|" + day] = item
                        if kind == "nts" and item.get("supply"):
                            from_nts.add(n + "|" + day)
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
        sys.exit("SMTP_USER / SMTP_PASS (jiwon@ur-team.com 구글 로그인 정보)가 없습니다.")

    biz_no = os.environ.get("BIZ_NO", "").strip()
    reader = SecureMailReader(biz_no) if biz_no else None
    allowed = tuple(d.strip().lower().lstrip("@") for d in os.environ.get("INVOICE_SENDERS", "").split(",") if "." in d)
    skipped: dict[str, int] = {}
    try:
        days = int(os.environ.get("DAYS", "60") or 60)
        try:
            invoices = scan(user, password, days, reader, allowed, skipped)
        except (OSError, imaplib.IMAP4.abort) as e:      # 연결이 끊기거나 답이 없음: 한 번만 처음부터 다시
            print(f"메일 서버 연결이 끊겨 다시 시도합니다 ({type(e).__name__})")
            invoices = scan(user, password, days, reader, allowed, skipped)
    finally:
        if reader:
            reader.close()
    secure_note = ""
    if reader:
        secure_note = f" · 보안메일 열기 성공 {reader.ok}건"
        if reader.fail:
            secure_note += " / 실패: " + ", ".join(f"{k} {v}건" for k, v in reader.fail.items())
        if reader.blocked:
            secure_note += f" / 막은 바깥 접속 {reader.blocked}번"
    elif not biz_no:
        secure_note = " · (BIZ_NO 미등록: 국세청 보안메일 금액은 읽지 않음)"
    if skipped:
        secure_note += " · ⚠ 세금계산서 제목인데 쓰지 않은 메일: " + ", ".join(f"{k} {v}건" for k, v in skipped.items())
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
           f"보관 중 {res.get('total', 0)}건{secure_note}{daily_note}")
    print(msg)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as f:
            f.write(msg + "\n")


if __name__ == "__main__":
    main()
