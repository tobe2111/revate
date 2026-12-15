"""하루 한 통 보고 모음(ops/daily_digest.py) 테스트. 메일 서버에 접속하지 않음.

실행:  python -m unittest ops/test_digest.py   (저장소 최상위에서)
"""

from __future__ import annotations

import datetime as dt
import os
import sys
import unittest
from email.message import EmailMessage
from pathlib import Path

for _k in [k for k in os.environ if k.startswith(("SMTP_", "DIGEST_"))] + ["REPORT_TO"]:
    os.environ.pop(_k, None)
sys.path.insert(0, str(Path(__file__).resolve().parent))

import daily_digest as d  # noqa: E402

NOW = dt.datetime(2026, 12, 14, 9, 30, tzinfo=d.KST)


def item(section, subject, urgent=False, hour=8, lines=("요약 한 줄",)):
    return {"uid": b"1", "mid": subject, "section": section, "urgent": urgent, "subject": subject,
            "at": NOW.replace(hour=hour), "lines": list(lines)}


class Classify(unittest.TestCase):
    def test_rules(self):
        self.assertEqual(d.classify("유어딜 <no-reply@urdeal.kr>", "📰 유어딜 일일 다이제스트"), ("유어딜", False))
        self.assertEqual(d.classify("유어팀 광고리포트 <a@b.com>", "[광고 리포트 결과] 12-14"), ("광고 리포트", False))
        self.assertEqual(d.classify("x <a@b.com>", "[광고 자동화 점검] 아침 리포트 안 돎"), ("광고 자동화 고장", True))
        self.assertEqual(d.classify("토스 <noreply@tosspayments.com>", "IP 차단 안내"), ("결제 문제", True))
        self.assertEqual(d.classify("x <a@b.com>", "[광고 긴급 알림] 비즈머니 부족"), ("광고 긴급 알림", True))
        self.assertEqual(d.classify("x <a@b.com>", "[자동발송 보고] 제휴 제안 메일 결과"), ("제휴 제안 메일", False))

    def test_customer_mail_is_ignored(self):
        self.assertIsNone(d.classify("손님 <guest@example.com>", "환불 문의드립니다"))
        self.assertIsNone(d.classify("업체 <boss@shop.kr>", "Re: 제휴 제안"))


class Summary(unittest.TestCase):
    def test_drops_links_greetings_and_rules(self):
        text = "안녕하세요 대표님\n=====\n어제 주문 3건 · 매출 45,000원\n자세히: https://urdeal.kr/admin\n새 가입 2명\n문의 a@b.com"
        self.assertEqual(d.summary_lines(text, "제목"), ["어제 주문 3건 · 매출 45,000원", "새 가입 2명"])

    def test_html_body(self):
        m = EmailMessage()
        m.set_content("<p>광고비 12만원</p><p>클릭 340회</p>", subtype="html")
        self.assertEqual(d.summary_lines(d.body_text(m), ""), ["광고비 12만원", "클릭 340회"])

    def test_long_line_is_cut(self):
        self.assertTrue(d.summary_lines("가" * 300, "")[0].endswith("…"))


class Build(unittest.TestCase):
    def test_one_mail_with_sections_and_urgent_count(self):
        subject, text = d.build([
            item("광고 리포트", "[광고 리포트 결과] 12-14"),
            item("유어딜", "📰 유어딜 일일 다이제스트", hour=7),
            item("광고 자동화 고장", "[광고 자동화 점검] 문제", urgent=True),
        ], NOW)
        self.assertIn("보고 2통", subject)
        self.assertIn("급한 알림 1건", subject)
        self.assertLess(text.index("■ 따로 보내 드린 급한 알림"), text.index("■ 유어딜"))
        self.assertLess(text.index("■ 유어딜"), text.index("■ 광고 리포트"))

    def test_many_ad_alerts_are_shortened(self):
        alerts = [item("광고 긴급 알림", f"[광고 긴급 알림] {h}시", hour=h) for h in range(1, 7)]
        _, text = d.build(alerts, NOW)
        self.assertIn("6번 왔습니다", text)
        self.assertEqual(text.count("▸"), 1)

    def test_empty_day(self):
        _, text = d.build([], NOW)
        self.assertIn("자동 보고가 없습니다", text)


if __name__ == "__main__":
    unittest.main()


class ImapName(unittest.TestCase):
    def test_korean_label_is_modified_utf7(self):
        # RFC 3501 예: 한글은 &...- 로, & 는 &- 로. imaplib 는 ASCII 만 보낼 수 있음
        self.assertEqual(d.imap_name("보고모음"), '"&vPSs4Lqox0w-"')
        self.assertEqual(d.imap_name("A&B"), '"A&-B"')
        d.imap_name(d.ARCHIVE_LABEL).encode("ascii")
