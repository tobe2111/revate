"""세금계산서 메일 확인 시험 (메일함 · 브라우저 접속 없음, 회사 이름은 지어낸 것).

실행:  python -m unittest invoices/test_invoices.py   (저장소 최상위에서)
"""
from __future__ import annotations

import email
import sys
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_invoices as C   # noqa: E402

NTS_TITLE, ETAX_TITLE = "받는회사 (가나상사->받는회사)", "[다라상사]에서 전자세금계산서가 발행 되었습니다."


def mail(sender: str, *auth: str, subject: str = NTS_TITLE, body: str = "", secure: bool = False) -> bytes:
    m = EmailMessage()
    m["Subject"] = subject
    m["Date"] = "Mon, 07 Dec 2026 10:00:00 +0900"
    m.set_content(body or "안내")
    if secure:
        m.add_attachment(b"<div id=idCriPcContents></div>", maintype="text", subtype="html", filename="NTS_eTaxInvoice.html")
    head = "".join(f"Authentication-Results: {a}\r\n" for a in auth) + f"From: {sender}\r\n"
    return head.encode() + m.as_bytes()


def ok(domain: str) -> str:
    return (f"mx.google.com;\r\n dkim=pass header.i=@{domain} header.s=s1 header.b=\"ab/c=\";\r\n spf=pass (google.com: domain of a@{domain} "
            f"designates 192.0.2.1 as permitted sender) smtp.mailfrom=a@{domain};\r\n dmarc=pass (p=NONE) header.from={domain}")


def origin(*a, allowed=(), **k) -> str:
    return C.origin(email.message_from_bytes(mail(*a, **k)), allowed)


class OriginTest(unittest.TestCase):
    def test_real_issuers(self):
        self.assertEqual(origin("hometaxadmin@hometax.go.kr", ok("hometax.go.kr")), "nts")
        self.assertEqual(origin('"x" <a@mail.nts.go.kr>', ok("nts.go.kr")), "nts")
        self.assertEqual(origin("bill@dara.example", ok("dara.example")), "etax")
        self.assertEqual(origin("ceo@naver.example", ok("popbill.com")), "etax")         # 발행 서비스가 회사 주소로 보내 줌

    def test_looks_are_not_enough(self):
        fail = "mx.google.com; dkim=none; spf=softfail smtp.mailfrom=a@hometax.go.kr; dmarc=fail header.from=hometax.go.kr"
        self.assertEqual(origin("a@hometax.go.kr", fail), "")
        self.assertEqual(origin("a@hometax.go.kr"), "")                                    # 인증 기록이 없음
        self.assertEqual(origin("a@hometax.go.kr", ok("evil.example")), "")
        self.assertEqual(origin('"a@hometax.go.kr" <b@evil.example>', ok("evil.example")), "etax")     # 이름 칸은 보지 않음: 국세청이 아님
        self.assertEqual(origin("a@hometax.go.kr.evil.example", ok("hometax.go.kr.evil.example")), "etax")
        self.assertEqual(origin("a@fakehometax.go.kr", ok("hometax.go.kr")), "")
        self.assertEqual(origin("a@hometax.go.kr, b@evil.example", ok("evil.example")), "")

    def test_only_the_top_google_result_counts(self):
        self.assertEqual(origin("a@hometax.go.kr", "mx.google.com; dkim=none", ok("hometax.go.kr")), "")       # 아래 것은 보낸 쪽이 써 넣을 수 있음
        self.assertEqual(origin("a@hometax.go.kr", ok("hometax.go.kr").replace("mx.google.com", "mx.evil.example")), "")
        for tricky in ('mx.google.com; spf=pass smtp.mailfrom="x; dmarc=pass header.from=hometax.go.kr"@evil.example',
                       "mx.google.com; spf=fail (x; dmarc=pass header.from=hometax.go.kr) smtp.mailfrom=a@evil.example",
                       'mx.google.com; spf=pass smtp.mailfrom="x; dmarc=pass header.from=hometax.go.kr'):
            self.assertEqual(origin("a@hometax.go.kr", tricky), "")

    def test_allow_list(self):
        self.assertEqual(origin("bill@dara.example", ok("dara.example"), allowed=("popbill.com",)), "")
        self.assertEqual(origin("bill@dara.example", ok("popbill.com"), allowed=("popbill.com",)), "etax")
        self.assertEqual(origin("a@hometax.go.kr", ok("hometax.go.kr"), allowed=("popbill.com",)), "nts")


class RequestTest(unittest.TestCase):
    def test_page_may_only_reach_itself_and_nts(self):
        own = "file:///tmp/a.html"
        for u in (own, own + "#x", "data:image/png;base64,AA", "about:blank", "https://www.nts.go.kr/x.js", "https://hometax.go.kr/"):
            self.assertTrue(C.allowed_request(u, own), u)
        for u in ("file:///etc/passwd", "https://evil.example/?d=1", "http://www.nts.go.kr/x.js", "https://nts.go.kr.evil.example/", "https://nts.go.kr@evil.example/", "ws://evil.example/"):
            self.assertFalse(C.allowed_request(u, own), u)


class ScanTest(unittest.TestCase):
    def run_scan(self, mails: list[bytes], reader=None):
        class Imap:
            def __init__(self, *a, **k): pass
            def login(self, *a): pass
            def logout(self): pass
            def list(self): return "OK", [b'(\\HasNoChildren) "/" "INBOX"']
            def select(self, *a, **k): return "OK", []
            def search(self, *a): return "OK", [b" ".join(str(i + 1).encode() for i in range(len(mails)))]
            def fetch(self, ids, what): return "OK", [(f"{i} (BODY".encode(), mails[int(i) - 1]) for i in str(ids).split(",")]
        skipped: dict = {}
        with mock.patch.object(C.imaplib, "IMAP4_SSL", Imap):
            return C.scan("u", "p", 60, reader, (), skipped), skipped

    def test_forged_mail_is_dropped_and_counted(self):
        good = mail("bill@dara.example", ok("dara.example"), subject=ETAX_TITLE, body="공급가액 10,000 세액 1,000")
        got, skipped = self.run_scan([good, mail("a@hometax.go.kr", "mx.google.com; dkim=fail"), mail('"국세청" <b@evil.example>', ok("evil.example")),
                                      mail("c@dara.example", subject=ETAX_TITLE)])
        self.assertEqual(got, [{"issuer": "다라상사", "date": "2026/12/07", "supply": 10000, "tax": 1000, "total": 11000}])
        self.assertEqual(skipped, {"보낸 곳 확인 안 됨": 1, "국세청 주소가 아님": 1, "인증 기록 없음": 1})

    def test_browser_opens_only_proven_nts_attachments(self):
        class Reader:
            opened = 0
            def read(self, html):
                self.opened += 1
                return "공급가액 20,000 2,000"
            def _note(self, why): pass
        r = Reader()
        self.run_scan([mail("bill@dara.example", ok("dara.example"), subject=ETAX_TITLE, secure=True)], r)
        self.assertEqual(r.opened, 0)
        got, _ = self.run_scan([mail("a@hometax.go.kr", ok("hometax.go.kr"), secure=True),
                                mail("x@evil.example", ok("evil.example"), subject="[가나상사]에서 전자세금계산서", body="공급가액 90,000 9,000")], r)
        self.assertEqual(r.opened, 1)
        self.assertEqual([x["supply"] for x in got], [20000])           # 국세청 금액을 다른 메일이 덮지 못함


if __name__ == "__main__":
    unittest.main()
