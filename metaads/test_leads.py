"""신청자 가져오기 테스트 (실제 메타 접속 없이 가짜 응답으로).

실행:  python -m unittest metaads/test_leads.py   (저장소 최상위에서)
"""

from __future__ import annotations

import datetime as dt
import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
import urllib.parse
from pathlib import Path
from unittest import mock

for _k in [k for k in os.environ if k.startswith(("META_", "GITHUB_"))]:
    os.environ.pop(_k, None)

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import leads as L                                              # noqa: E402
from meta_api import MetaAds                                   # noqa: E402

NOW = dt.datetime(2026, 12, 14, 12, 0, tzinfo=dt.timezone.utc)


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_api(*responses, seen):
    queue = list(responses)

    def op(req, timeout=0):
        assert req.get_header("Authorization", "").startswith("Bearer ")
        u = urllib.parse.urlparse(req.full_url)
        seen.append((req.get_method(), u.path.split("/v26.0/")[-1], urllib.parse.parse_qs(u.query)))
        r = queue.pop(0)
        if isinstance(r, tuple):
            raise urllib.error.HTTPError(req.full_url, r[0], "err", {}, io.BytesIO(json.dumps(r[1]).encode()))
        return _Resp(json.dumps(r).encode())
    return MetaAds("t", opener=op, sleep=lambda s: None)


INSIGHTS = {"data": [
    {"ad_id": "A1", "actions": [{"action_type": "lead", "value": "2"}]},
    {"ad_id": "A2", "actions": [{"action_type": "link_click", "value": "9"}]},     # 신청 없는 광고는 안 엶
]}
LEADS = {"data": [
    {"id": "L1", "created_time": "2026-12-14T09:10:00+0000", "ad_id": "A1", "ad_name": "겨울 상담",
     "field_data": [{"name": "full_name", "values": ["김민수"]}, {"name": "phone_number", "values": ["+821012345678"]},
                    {"name": "email", "values": ["minsu@example.com"]}, {"name": "희망_시간", "values": ["오후"]}]},
    {"id": "L1", "created_time": "2026-12-14T09:10:00+0000", "ad_id": "A1", "field_data": []},   # 같은 신청 두 번
    {"id": "L2", "created_time": "2026-12-14T08:00:00+0000", "ad_id": "A1",
     "field_data": [{"name": "first_name", "values": ["영희"]}, {"name": "last_name", "values": ["이"]}]},
]}


def args(tmp, **kw):
    base = dict(account="123", hours=24, to="", show=False, out=str(tmp))
    base.update(kw)
    return type("A", (), base)()


class NormalizeTest(unittest.TestCase):
    def test_fields(self):
        x = L.normalize(LEADS["data"][0])
        self.assertEqual((x["name"], x["phone"], x["email"]), ("김민수", "+821012345678", "minsu@example.com"))
        self.assertEqual(x["answers"], {"희망_시간": "오후"})
        self.assertEqual(L.normalize(LEADS["data"][2])["name"], "이영희")
        self.assertEqual(L.normalize({"field_data": [{"name": "first_name", "values": ["Jane"]},
                                                     {"name": "last_name", "values": ["Doe"]}]})["name"], "Jane Doe")

    def test_masks(self):
        self.assertEqual(L.mask_name("김민수"), "김*수")
        self.assertEqual(L.mask_name("이영"), "이*")
        self.assertEqual(L.mask_phone("+82 10-1234-5678"), "***-****-5678")
        self.assertEqual(L.mask_email("minsu@example.com"), "m***@example.com")
        line = L.masked(L.normalize(LEADS["data"][0]))
        for secret in ("김민수", "12345678", "minsu@"):
            self.assertNotIn(secret, line)


class FetchTest(unittest.TestCase):
    def test_only_lead_ads_and_since_filter_and_dedupe(self):
        seen = []
        api = fake_api(INSIGHTS, LEADS, seen=seen)
        got = L.fetch(api, "123", NOW - dt.timedelta(hours=24))
        self.assertEqual([x["id"] for x in got], ["L2", "L1"])       # 시간순 · 중복 없음
        self.assertEqual([p for _, p, _ in seen], ["act_123/insights", "A1/leads"])
        flt = json.loads(seen[1][2]["filtering"][0])[0]
        self.assertEqual((flt["field"], flt["operator"]), ("time_created", "GREATER_THAN"))
        self.assertEqual(flt["value"], int((NOW - dt.timedelta(hours=24)).timestamp()))
        self.assertTrue(all(m == "GET" for m, _, _ in seen))           # 읽기만


class PlainCellTest(unittest.TestCase):
    def test_answers_never_become_formulas(self):
        for v in ("=1+1", "+1", "-1", "@a", "\t=1", "\r=1", " =1"):
            self.assertEqual(L.plain_cell(v), "'" + v)
        for v in ("", "김민수", "010-1234-5678", "a=b", "'=1"):
            self.assertEqual(L.plain_cell(v), v)
        row = L.sheet_row({"id": "L1", "created": "2026-12-14T09:10:00+0000", "name": "=A1", "phone": "+821012345678", "email": "@x", "ad": "-광고", "answers": {"=q": "v"}})
        self.assertEqual((row["id"], row["name"], row["phone"], row["email"], row["ad"], row["answers"]),
                         ("L1", "'=A1", "010-1234-5678", "'@x", "'-광고", "'=q: v"))


class RunTest(unittest.TestCase):
    def run_cmd(self, *responses, ci=False, **kw):
        out, seen = io.StringIO(), []
        with tempfile.TemporaryDirectory() as t, mock.patch.object(L, "CI", ci), mock.patch("sys.stdout", out):
            code = L.cmd_leads(args(Path(t), **kw), api=fake_api(*responses, seen=seen), now=NOW)
            files = [p.read_text() for p in Path(t).rglob("*.json")]
        return code, out.getvalue(), files

    def test_default_counts_only(self):
        code, text, files = self.run_cmd(INSIGHTS, LEADS, ci=True, show=True)
        self.assertEqual(code, 0)
        self.assertIn("신청자 2명", text)
        self.assertEqual(files, [])
        for secret in ("김민수", "민수", "5678", "example.com", "이영희"):
            self.assertNotIn(secret, text)                               # 공개 실행 기록에 개인정보 없음

    def test_file_refused_in_ci(self):
        code, text, files = self.run_cmd(INSIGHTS, LEADS, ci=True, to="file")
        self.assertEqual(code, 1)
        self.assertEqual(files, [])

    def test_file_on_own_computer(self):
        code, text, files = self.run_cmd(INSIGHTS, LEADS, to="file", show=True)
        self.assertEqual(code, 0)
        self.assertEqual(len(files), 1)
        self.assertIn("김민수", files[0])
        self.assertIn("김*수", text)                                    # 화면엔 가린 값만
        self.assertNotIn("김민수", text)

    def test_unknown_destination(self):
        code, text, _ = self.run_cmd(to="mail")
        self.assertEqual(code, 1)
        self.assertIn("없습니다", text)

    def test_permission_error_hint(self):
        code, text, _ = self.run_cmd(INSIGHTS, (403, {"error": {"code": 200, "message": "Requires leads_retrieval permission"}}))
        self.assertEqual(code, 1)
        self.assertIn("잠재 고객 액세스", text)


class FormatTest(unittest.TestCase):
    def test_phone_and_time(self):
        self.assertEqual(L.kr_phone("+821012345678"), "010-1234-5678")
        self.assertEqual(L.kr_phone("010 123 4567"), "010-123-4567")
        self.assertEqual(L.kr_phone("+82 2-123-4567"), "02-123-4567")
        self.assertEqual(L.kr_phone("+1 415 555 0100"), "+1 415 555 0100")
        self.assertEqual(L.kst("2026-12-14T09:10:00+0000"), "2026-12-14 18:10")
        row = L.sheet_row(L.normalize(LEADS["data"][0]))
        self.assertEqual((row["phone"], row["answers"]), ("010-1234-5678", "희망_시간: 오후"))


def fake_sheet(*responses, seen):
    queue = list(responses)

    def op(req, timeout=0):
        u = urllib.parse.urlparse(req.full_url)
        q = urllib.parse.parse_qs(u.query)
        seen.append((q["action"][0], q["token"][0], json.loads(req.data) if req.data else None))
        return _Resp(json.dumps(queue.pop(0)).encode())
    return L.Sheet("https://script.google.com/macros/s/x/exec", "tok", opener=op, sleep=lambda s: None)


class SheetTest(unittest.TestCase):
    def run_sheet(self, sheet_responses, meta_responses, account=""):
        out, seen_s, seen_m = io.StringIO(), [], []
        sheet = fake_sheet(*sheet_responses, seen=seen_s)
        with tempfile.TemporaryDirectory() as t, mock.patch.object(L, "CI", True), mock.patch("sys.stdout", out):
            code = L.cmd_leads(args(Path(t), to="sheet", account=account), api=fake_api(*meta_responses, seen=seen_m),
                               now=NOW, sheet=sheet)
        return code, out.getvalue(), seen_s, seen_m

    def test_accounts_from_sheet_and_append(self):
        code, text, seen_s, seen_m = self.run_sheet(
            [{"ok": True, "accounts": ["123", "456"]}, {"ok": True, "added": 2, "skipped": 0}],
            [INSIGHTS, LEADS, {"data": []}])
        self.assertEqual(code, 0)
        self.assertEqual([a for a, _, _ in seen_s], ["accounts", "append"])     # 신청 없는 계정은 시트 안 부름
        body = seen_s[1][2]
        self.assertEqual(body["account"], "123")
        self.assertEqual([x["id"] for x in body["leads"]], ["L2", "L1"])
        self.assertEqual(body["leads"][1]["phone"], "010-1234-5678")
        self.assertEqual([p for _, p, _ in seen_m], ["act_123/insights", "A1/leads", "act_456/insights"])
        self.assertIn("새로 2명", text)
        for secret in ("김민수", "5678", "example.com", "123", "456", "tok"):
            self.assertNotIn(secret, text)                                     # 공개 기록엔 개수만

    def test_sheet_error_reported(self):
        code, text, _, _ = self.run_sheet([{"ok": False, "error": "광고주 탭에 없는 광고 계정"}],
                                          [INSIGHTS, LEADS], account="123")
        self.assertEqual(code, 1)
        self.assertIn("광고주 탭에 없는", text)

    def test_missing_sheet_settings(self):
        out = io.StringIO()
        with tempfile.TemporaryDirectory() as t, mock.patch("sys.stdout", out):
            code = L.cmd_leads(args(Path(t), to="sheet"), api=fake_api(seen=[]), now=NOW)
        self.assertEqual(code, 1)
        self.assertIn("LEADS_SHEET_URL", out.getvalue())


if __name__ == "__main__":
    unittest.main()
