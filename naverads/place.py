"""광고하는 가게의 실제 이름, 그리고 검색어가 '내 가게를 찾는 말'인지.

왜: 표시 이름이 로그인 아이디로만 등록된 한 고객에게, 손님이 그 가게 이름을 검색한 말을 '다른 가게'로 보고 막으라고 권했음 (12-28).
내 이름을 검색한 손님은 이미 올 사람이라, 막을 검색어 후보에 절대 올리지 않음."""
from __future__ import annotations

import html as _html
import re
import urllib.parse
import urllib.request

PLACE_HOSTS = ("map.naver.com", "place.naver.com")
MAX_PLACES = 3
AUTO_NAME = re.compile(r"비즈\s*채널|퀵\s*스타트|#\s*\d+\s*$")      # 네이버가 저절로 붙인 채널 이름 ('퀵스타트_비즈채널#1')은 가게 이름이 아님
GENERIC = ("법무법인", "법률사무소", "세무법인", "주식회사", "유한회사", "네이버", "플레이스")   # 앞에 붙어도 상호가 아닌 말


def place_ids(urls) -> list[str]:
    """광고가 연결된 주소에서 플레이스 번호만."""
    out: list[str] = []
    for u in urls or []:
        p = urllib.parse.urlparse(str(u))
        host = (p.hostname or "").lower()
        if any(host == h or host.endswith("." + h) for h in PLACE_HOSTS):
            m = re.search(r"/(\d{6,12})(?:/|$)", p.path)
            if m and m.group(1) not in out:
                out.append(m.group(1))
    return out[:MAX_PLACES]


def page_name(pid: str, opener=None) -> str:
    """플레이스 화면 제목의 가게 이름. 못 읽으면 ''."""
    req = urllib.request.Request(f"https://m.place.naver.com/place/{pid}/home", headers={
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Mobile Safari/537.36",
        "Accept-Language": "ko-KR,ko;q=0.9"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=10) as r:
            text = r.read(600_000).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001, 이름은 있으면 좋은 것이라 못 읽어도 리포트는 그대로
        return ""
    m = re.search(r'property="og:title"[^>]*content="([^"]+)"', text) or re.search(r'content="([^"]+)"[^>]*property="og:title"', text)
    name = re.sub(r"\s*:\s*네이버.*$", "", _html.unescape(m.group(1))).strip() if m else ""
    return "" if not name or name.startswith("네이버") else name[:60]


def place_names(api, cid: str, urls, opener=None) -> list[str]:
    """이 계정이 광고하는 플레이스 이름들. 네이버 광고의 비즈채널 이름이 먼저, 없으면 플레이스 화면 제목."""
    names: list[str] = []
    try:
        rows = api.channels(cid) if hasattr(api, "channels") else []
    except Exception:  # noqa: BLE001
        rows = []
    for r in rows if isinstance(rows, list) else []:
        if isinstance(r, dict) and "PLACE" in str(r.get("channelTp") or "").upper() and isinstance(r.get("name"), str):
            if not AUTO_NAME.search(r["name"]):
                names.append(r["name"].strip()[:60])
    if not names:
        names = [page_name(pid, opener) for pid in place_ids(urls)]
    return list(dict.fromkeys(n for n in names if len(_flat(n)) >= 2 and not n.isdigit()))[:MAX_PLACES]


def _flat(s) -> str:
    return "".join(ch for ch in str(s or "").lower() if ch.isalnum())


def _words(name: str) -> list[str]:
    ws = [_flat(w) for w in re.split(r"[\s&+/·,()\[\]]+", str(name or ""))]
    return [w for w in ws if w and w not in GENERIC]


def short_name(name: str) -> str:
    """'가나본스테이크&파스타 신정호점' → '가나본스테이크' (손님이 실제로 검색하는 짧은 이름)."""
    ws = _words(name)
    return ws[0] if ws and len(ws[0]) >= 3 else _flat(name)


NOT_NAME = ("홈페이지", "공식", "온라인", "프리미엄", "쇼핑몰", "전문", "무료", "견적", "가맹점")


def site_name(pages, keywords=()) -> str:
    """광고 페이지 제목에 적힌 상호. 등록된 고객 이름과 실제 광고하는 상호가 다른 고객이 있음 (12-28).
    모든 페이지 제목에 함께 나오는 첫 낱말(한글 3자 이상). 여러 키워드에 들어 있는 말은 상호가 아니라 상품 · 지역 이름으로 봄."""
    titles = [str(p.get("title") or "") for p in pages or [] if isinstance(p, dict) and p.get("title") and not p.get("platform")]
    kws = [_flat(k) for k in keywords or []]
    for w in re.split(r"[\s&+/·,()\[\]|｜:»>-]+", titles[0]) if titles else []:
        f = _flat(w)
        if (len(re.findall(r"[가-힣]", f)) >= 3 and f not in GENERIC and not any(f.startswith(x) or f.endswith(x) for x in NOT_NAME)
                and all(f in _flat(t) for t in titles) and sum(f in k for k in kws) < 3):
            return w
    return ""


def is_own(term: str, names) -> bool:
    """검색어가 내 가게 이름을 찾는 말인지. 애매하면 내 가게로 봄 (잘못 막는 쪽이 더 큰 손해)."""
    t = _flat(term)
    if len(t) < 2:
        return False
    for n in names or []:
        full, ws = _flat(n), _words(n)
        if not ws:
            continue
        if full in t or (len(t) >= 4 and t in full):       # '서초가나치과' 고객에게 '가나치과'도 내 이름
            return True
        first = ws[0]
        if (len(first) >= 3 and first in t) or (len(first) == 2 and t.startswith(first)):
            return True
        # 뒤 낱말은 길고 지점 이름이 아닐 때만 ('파스타' · '신정호점' 은 상호가 아님)
        if any(len(w) >= 4 and not w.endswith("점") and w in t for w in ws[1:]):
            return True
    return False
