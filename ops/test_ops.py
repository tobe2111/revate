"""AI 없이 도는 점검(ops/) 테스트. GitHub · 메일 서버에 접속하지 않음.

실행:  python -m unittest ops/test_ops.py   (저장소 최상위에서)
"""

from __future__ import annotations

import os
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

for _k in [k for k in os.environ if k.startswith("SMTP_")] + ["REPORT_TO", "GH_TOKEN"]:
    os.environ.pop(_k, None)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import common  # noqa: E402
import outreach_health as oh  # noqa: E402
import seo_score  # noqa: E402

SAFE_OK = "[08:37:14] 안전장치: 최근 7일 발송 400통 · 반송 4건(1.0%) · 수신거부 1건(0.2%)"
SUMMARY = ("[08:50:00] 날짜: 2026-12-07 | 오늘 새 업체 목표: 100통 (후속 메일은 별도) | 새 업체 성공: 95통 | 실패: 2통 | "
           "후속 메일(첫 메일 3일 뒤 무응답 업체): 10통 | 건너뜀(메일 서버 없음·부적합 주소): 3곳")


def run(day: str, conclusion: str = "success") -> dict:
    return {"id": day, "created_at": f"2026-12-{day}T23:36:47Z", "status": "completed", "conclusion": conclusion}


class OutreachJudge(unittest.TestCase):
    def test_all_skipped_is_quiet(self):
        r = oh.judge([run("09", "skipped"), run("10", "skipped")], lambda r: [])
        self.assertEqual(r["grade"], "멈춤")

    def test_latest_skipped_is_quiet_even_after_failures(self):
        r = oh.judge([run("08", "failure"), run("10", "skipped")], lambda r: ["sending limit exceeded"])
        self.assertEqual(r["grade"], "멈춤")

    def test_good_week(self):
        r = oh.judge([run("06"), run("07")], lambda r: [SAFE_OK + "\n" + SUMMARY])
        self.assertEqual(r["grade"], "좋음")
        self.assertIn("새 업체 성공 190통", "\n".join(r["lines"]))

    def test_warn_on_bounce_3pct(self):
        log = "안전장치: 최근 7일 발송 400통 · 반송 14건(3.5%) · 수신거부 0건(0.0%)"
        self.assertEqual(oh.judge([run("07")], lambda r: [log])["grade"], "주의")

    def test_warn_on_unsub_half_pct(self):
        log = "안전장치: 최근 7일 발송 400통 · 반송 0건(0.0%) · 수신거부 3건(0.8%)"
        self.assertEqual(oh.judge([run("07")], lambda r: [log])["grade"], "주의")

    def test_danger_on_bounce_over_5pct(self):
        log = "안전장치: 최근 7일 발송 400통 · 반송 24건(6.0%) · 수신거부 0건(0.0%)"
        self.assertEqual(oh.judge([run("07")], lambda r: [log])["grade"], "위험")

    def test_danger_on_failed_run_and_limit(self):
        log = "1번째에서 서버 오류: SMTPDataError (550, b'5.4.5 Daily user sending limit exceeded."
        r = oh.judge([run("07"), run("08", "failure")], lambda r: [log] if r["id"] == "08" else [SUMMARY])
        self.assertEqual(r["grade"], "위험")
        self.assertTrue(any("한도" in x for x in r["reasons"]))

    def test_danger_on_safety_halt(self):
        log = "날짜: 2026-12-07 | 오늘은 발송하지 않았습니다. | | 멈춘 이유: 반송 비율 6.0%"
        self.assertEqual(oh.judge([run("07")], lambda r: [log])["grade"], "위험")

    def test_stop_reason_drops_server_text(self):
        why = "메일 서버 한도/인증 오류로 중단: (550, b'5.4.5 Daily user sending limit https://support.google.com/x"
        self.assertEqual(oh.short(why), "메일 서버 한도/인증 오류로 중단")
        r = oh.judge([run("07")], lambda r: [f"중단 사유: {why}"])
        self.assertFalse(any("http" in x or "b'" in x for x in r["reasons"]))

    def test_regex_matches_send_py_log_lines(self):
        """send.py 의 로그 문구가 바뀌면 이 점검이 조용히 아무것도 못 읽게 되므로 문구를 대조."""
        src = (HERE.parent / "outreach" / "send.py").read_text(encoding="utf-8")
        for frag in ("안전장치: 최근 {SAFETY_WINDOW_DAYS}일 발송 {sent}통 · 반송 {len(bounces)}건({br:.1%}) · 수신거부 {len(unsubs)}건({ur:.1%})",
                     "새 업체 성공: {ok}통", "\\n실패: {fail}통", "중단 사유: ", "오늘은 발송하지 않았습니다", "멈춘 이유", "보고 메일 실패",
                     "후속 메일(첫 메일 {FOLLOWUP_AFTER_DAYS}일 뒤 무응답 업체): {fup_ok}통"):
            self.assertIn(frag, src, frag)
        self.assertIn("BOUNCE_LIMIT = 0.05", src)
        self.assertIn("UNSUB_LIMIT = 0.01", src)


class SeoSummary(unittest.TestCase):
    def test_100_is_ok(self):
        self.assertTrue(seo_score.summarize({"score": 100, "pages": 5, "all": []})["ok"])

    def test_below_100_lists_todo_and_hubs(self):
        rep = {"score": 96, "pages": 5, "all": [1, 2], "counts": {"제목 김": 2},
               "hubs": [{"kw": "3D프린팅", "url": "/3d-printing/", "missing": ["title"], "faq": True, "geo": True, "inLlms": False}],
               "todo": [{"sev": 3, "kind": "제목 김", "url": "/a/", "msg": "제목이 70자"}]}
        r = seo_score.summarize(rep)
        self.assertFalse(r["ok"])
        self.assertIn("96/100", r["text"])
        self.assertIn("llms.txt 없음", r["text"])
        self.assertIn("/a/ · 제목이 70자", r["text"])


class Safety(unittest.TestCase):
    def test_mail_without_settings_fails_run(self):
        with self.assertRaises(SystemExit):
            common.mail("t", "b")

    def test_redirect_does_not_forward_token(self):
        seen = []

        class Resp:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return b"log"

        def fake_urlopen(req, timeout=0):
            seen.append(dict(req.header_items()))
            return Resp()

        import urllib.error
        err = urllib.error.HTTPError("u", 302, "Found", {"Location": "https://blob.example/x"}, None)
        opener = mock.Mock()
        opener.open.side_effect = err
        with mock.patch.object(common.urllib.request, "build_opener", return_value=opener), \
                mock.patch.object(common.urllib.request, "urlopen", side_effect=fake_urlopen), \
                mock.patch.dict(os.environ, {"GITHUB_REPOSITORY": "o/r", "GH_TOKEN": "secret-token"}):
            self.assertEqual(common.gh_raw("actions/jobs/1/logs"), b"log")
        self.assertTrue(seen and not any("secret-token" in str(v) for h in seen for v in h.values()))

    def test_no_secret_or_detail_printed(self):
        for f in ("common.py", "outreach_health.py", "seo_score.py"):
            src = (HERE / f).read_text(encoding="utf-8")
            self.assertNotRegex(src, r"print\([^)]*(pw|SMTP_PASS|GH_TOKEN)", f)
            # 공개 저장소: 로그에는 판정 한 줄만. 사유 · 숫자 목록을 log() 로 남기지 않음
            self.assertNotRegex(src, r"(?<![\w.])log\(f?\"[^\"]*\{[^}]*(reasons|lines|text|body)", f)

    def test_workflow_is_read_only(self):
        wf = (HERE.parent / ".github" / "workflows" / "ops-checks.yml").read_text(encoding="utf-8")
        self.assertIn("contents: read", wf)
        self.assertNotIn("contents: write", wf)
        self.assertNotRegex(wf, r"(?i)anthropic|claude-code|claude_code|wrangler|git push")
        self.assertEqual(len(re.findall(r"python ops/\w+\.py", wf)), 2)


if __name__ == "__main__":
    unittest.main()
