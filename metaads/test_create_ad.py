"""광고 만들기 테스트 (실제 메타 접속 없이 가짜 응답으로).

실행:  python -m unittest metaads/test_create_ad.py   (저장소 최상위에서)
"""

from __future__ import annotations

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

import create_ad as ca                                         # noqa: E402
from meta_api import MetaAds, MetaAdsError                    # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 100


class _Resp(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def fake_api(*responses, seen):
    queue = list(responses)

    def op(req, timeout=0):
        assert req.get_header("Authorization", "").startswith("Bearer ")
        body = urllib.parse.parse_qs(req.data.decode()) if req.data else None
        seen.append((req.get_method(), req.full_url.split("?")[0].split("/v27.0/")[-1], body))
        r = queue.pop(0)
        if isinstance(r, tuple):
            raise urllib.error.HTTPError(req.full_url, r[0], "err", {}, io.BytesIO(json.dumps(r[1]).encode()))
        return _Resp(json.dumps(r).encode())
    return MetaAds("t", opener=op, sleep=lambda s: None)


def draft(**kw):
    base = dict(adset="456", page="789", link="https://shop.example.com/a", headline="겨울 할인",
                message="지금 20% 할인", image="x.png")
    base.update(kw)
    return ca.make_draft(**base)


def args(tmp, **kw):
    base = dict(account="123", adset="456", page="789", link="https://shop.example.com/a", headline="겨울 할인",
                message="지금 20% 할인", description="", image=str(tmp / "a.png"), cta="LEARN_MORE", name="",
                yes=False, out=str(tmp / "out"))
    base.update(kw)
    return type("A", (), base)()


class DraftTest(unittest.TestCase):
    def test_ok(self):
        d = draft(cta="shop_now")
        self.assertEqual(d["cta"], "SHOP_NOW")
        self.assertIn("겨울 할인", d["name"])

    def test_rejects_bad_input(self):
        for kw in ({"link": "http://a.com"}, {"adset": "abc"}, {"page": ""}, {"headline": ""},
                   {"headline": "가" * 41}, {"cta": "BUY_NOW_PLEASE"}, {"image": ""}):
            with self.subTest(kw=kw), self.assertRaises(ca.DraftError):
                draft(**kw)

    def test_story_spec(self):
        s = ca.story_spec(draft(description="설명"), "H1")
        self.assertEqual(s["page_id"], "789")
        self.assertEqual(s["link_data"]["image_hash"], "H1")
        self.assertEqual(s["link_data"]["call_to_action"], {"type": "LEARN_MORE", "value": {"link": "https://shop.example.com/a"}})
        self.assertEqual(s["link_data"]["description"], "설명")

    def test_image_checks(self):
        with tempfile.TemporaryDirectory() as t:
            p = Path(t) / "a.png"
            p.write_bytes(PNG)
            self.assertEqual(ca.load_image(str(p))[1], "png")
            p.write_bytes(b"GIF89a....")
            with self.assertRaises(ca.DraftError):
                ca.load_image(str(p))
            p.write_bytes(b"\xff\xd8\xff" + b"0" * (ca.MAX_IMAGE + 1))
            with self.assertRaises(ca.DraftError):
                ca.load_image(str(p))
        with self.assertRaises(ca.DraftError):
            ca.load_image("http://insecure.example.com/a.png")


class CreateTest(unittest.TestCase):
    PAGES = {"data": [{"id": "789", "name": "페이지"}]}
    ADSET = {"id": "456", "account_id": "123", "name": "세트"}

    def run_create(self, *responses, **kw):
        seen = []
        api = fake_api(*responses, seen=seen)
        with tempfile.TemporaryDirectory() as t:
            tmp = Path(t)
            (tmp / "a.png").write_bytes(PNG)
            code = ca.cmd_create(args(tmp, **kw), api=api)
            logs = list((tmp / "out").glob("created-*.json")) if (tmp / "out").exists() else []
            log = json.loads(logs[0].read_text()) if logs else None
        return code, seen, log

    def test_preview_makes_nothing(self):
        code, seen, log = self.run_create(self.PAGES, self.ADSET)
        self.assertEqual(code, 0)
        self.assertTrue(all(m == "GET" for m, _, _ in seen))       # 읽기만
        self.assertIsNone(log)

    def test_create_is_paused(self):
        code, seen, log = self.run_create(
            self.PAGES, self.ADSET, {"images": {"ad.png": {"hash": "H1"}}}, {"id": "CR1"}, {"id": "AD1"}, yes=True)
        self.assertEqual(code, 0)
        posts = [(path, body) for m, path, body in seen if m == "POST"]
        self.assertEqual([p for p, _ in posts], ["act_123/adimages", "act_123/adcreatives", "act_123/ads"])
        spec = json.loads(posts[1][1]["object_story_spec"][0])
        off = json.loads(posts[1][1]["degrees_of_freedom_spec"][0])["creative_features_spec"]["product_extensions"]
        self.assertEqual(off["enroll_status"], "OPT_OUT")      # 메타가 카탈로그 상품을 스스로 붙이지 않게
        self.assertEqual((spec["page_id"], spec["link_data"]["image_hash"]), ("789", "H1"))
        ad = posts[2][1]
        self.assertEqual(ad["status"], ["PAUSED"])                    # 언제나 꺼진 상태
        self.assertEqual(ad["adset_id"], ["456"])
        self.assertEqual(json.loads(ad["creative"][0]), {"creative_id": "CR1"})
        self.assertEqual((log["ad_id"], log["creative_id"]), ("AD1", "CR1"))

    def test_other_page_refused(self):
        code, seen, _ = self.run_create({"data": [{"id": "999"}]}, yes=True)
        self.assertEqual(code, 1)
        self.assertFalse(any(m == "POST" for m, _, _ in seen))

    def test_other_account_adset_refused(self):
        code, seen, _ = self.run_create(self.PAGES, {"id": "456", "account_id": "555"}, yes=True)
        self.assertEqual(code, 1)
        self.assertFalse(any(m == "POST" for m, _, _ in seen))

    def test_partial_failure_logged(self):
        code, _, log = self.run_create(
            self.PAGES, self.ADSET, {"images": {"ad.png": {"hash": "H1"}}}, {"id": "CR1"},
            (400, {"error": {"code": 100, "message": "bad"}}), yes=True)
        self.assertEqual(code, 1)
        self.assertEqual(log["creative_id"], "CR1")
        self.assertNotIn("ad_id", log)

    def test_ci_log_has_no_copy_or_ids(self):
        out = io.StringIO()
        with mock.patch.object(ca, "CI", True), mock.patch("sys.stdout", out):
            code, _, log = self.run_create(
                self.PAGES, self.ADSET, {"images": {"ad.png": {"hash": "H1"}}}, {"id": "CR1"}, {"id": "AD1"}, yes=True)
        self.assertEqual(code, 0)
        self.assertIsNone(log)                                     # 공개 실행에선 파일도 안 남김
        text = out.getvalue()
        for secret in ("겨울 할인", "AD1", "CR1", "789", "shop.example.com"):
            self.assertNotIn(secret, text)

    def test_undo_deletes_ad(self):
        seen = []
        api = fake_api({"success": True}, seen=seen)
        lines = ca.undo(api, {"ad_id": "AD1", "creative_id": "CR1"})
        self.assertEqual(seen[0][:2], ("POST", "AD1"))
        self.assertEqual(seen[0][2]["status"], ["DELETED"])
        self.assertIn("지웠", lines[0])


if __name__ == "__main__":
    unittest.main()
