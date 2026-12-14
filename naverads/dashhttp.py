"""유어팀 홈페이지 연동 요청: 홈페이지가 주소를 옮겨 '새 주소로 가세요'(301 · 302 · 307 · 308)를 돌려주면
같은 요청(방식 · 내용 · 연동 키)을 새 주소로 다시 보냄.

2026-12-14 밤 홈페이지가 새 계정 · 새 주소(app.ur-team.com)로 옮겨 옛 주소가 모든 요청을 301 로 넘겼는데,
파이썬 기본 동작은 301 을 따라가며 POST 를 GET 으로 바꾸고 내용을 버려 'HTTP 405'로 매일 리포트 · 1시간 감지가 멈춤.
연동 키를 엉뚱한 곳에 보내지 않도록, 새 주소가 ur-team.com(하위 주소 포함)일 때만 따라감."""
from __future__ import annotations

import urllib.parse
import urllib.request

TRUSTED = ("ur-team.com",)
MAX_HOPS = 3


def trusted(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return any(host == t or host.endswith("." + t) for t in TRUSTED) and urllib.parse.urlsplit(url).scheme == "https"


class _Keep(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if code not in (301, 302, 307, 308) or not trusted(newurl):
            return None                       # 따라가지 않음 → HTTPError 로 올라감 (원래처럼)
        return urllib.request.Request(newurl, data=req.data, method=req.get_method(),
                                      headers={k: v for k, v in req.header_items() if k.lower() != "host"})


_opener = urllib.request.build_opener(_Keep())
_ORIG = urllib.request.urlopen


def urlopen(req: urllib.request.Request, timeout: float = 60):
    if urllib.request.urlopen is not _ORIG:       # 시험에서 바꿔 끼운 가짜 연결은 그대로 씀
        return urllib.request.urlopen(req, timeout=timeout)
    return _opener.open(req, timeout=timeout)
