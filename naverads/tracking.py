"""전환 추적·랜딩페이지 점검.

광고가 연결된 페이지(최종 URL)를 직접 열어 봅니다.
  - 네이버 공통 스크립트(wcslog.js)가 있는지  → 없으면 구매가 광고 성과로 잡히지 않음
  - 스마트스토어·브랜드스토어는 네이버가 자동으로 전환을 잡으므로 통과
  - https, 응답 코드, 열리는 데 걸린 시간, 모바일 화면 설정(viewport)
전환 스크립트는 보통 '주문 완료' 페이지에 있어 첫 페이지만으로는 확인할 수 없습니다.
그래서 계정에 실제 전환 기록이 있는지와 함께 판단합니다.
"""

from __future__ import annotations

import time
import urllib.error
import urllib.parse
import urllib.request

AUTO_HOSTS = ("smartstore.naver.com", "brand.naver.com", "m.smartstore.naver.com", "shopping.naver.com")
MAX_PAGES = 5
SLOW_MS = 3000


def _key(url: str) -> str:
    p = urllib.parse.urlparse(url)
    return f"{p.netloc.lower()}{p.path.rstrip('/')}"


def pick_urls(urls: list[str]) -> list[str]:
    seen, out = set(), []
    for u in urls:
        u = (u or "").strip()
        if not u.startswith(("http://", "https://")):
            continue
        k = _key(u)
        if k in seen:
            continue
        seen.add(k)
        out.append(u)
    return out[:MAX_PAGES]


def check_page(url: str, opener=None, timeout: int = 15) -> dict:
    host = urllib.parse.urlparse(url).netloc.lower()
    res = {"url": url, "https": url.startswith("https://"), "smartstore": host.endswith(AUTO_HOSTS),
           "status": 0, "ms": 0, "wcs": False, "conversion": None, "mobile": False, "notes": []}
    if res["smartstore"]:
        res["wcs"] = True
        res["ok"] = True
        res["notes"].append("스마트스토어 — 네이버가 전환을 자동으로 잡습니다")
        return res
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Mobile Safari/537.36",
        "Accept-Language": "ko-KR,ko;q=0.9"})
    t0 = time.time()
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
            res["status"] = getattr(r, "status", 200) or 200
            html = r.read(1_500_000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        res["status"] = e.code
        html = ""
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        res["notes"].append(f"페이지가 열리지 않음 ({type(e).__name__})")
        html = ""
    res["ms"] = round((time.time() - t0) * 1000)
    low = html.lower()
    res["wcs"] = "wcs.naver.net/wcslog.js" in low or "wcslog.js" in low
    if "wcs.cnv" in low or "_nasa[\"cnv\"]" in low or "_nasa['cnv']" in low:
        res["conversion"] = True
    res["mobile"] = 'name="viewport"' in low or "name='viewport'" in low or "name=viewport" in low
    if res["status"] >= 400:
        res["notes"].append(f"오류 페이지 (응답 {res['status']}) — 광고비만 나가고 손님이 못 들어옵니다")
    if res["status"] and not res["wcs"]:
        res["notes"].append("네이버 공통 스크립트(wcslog.js)가 없음 — 구매가 광고 성과로 잡히지 않습니다")
    if not res["https"]:
        res["notes"].append("https 가 아님 — 브라우저가 '안전하지 않음'으로 표시할 수 있습니다")
    if res["ms"] > SLOW_MS and res["status"]:
        res["notes"].append(f"열리는 데 {res['ms'] / 1000:.1f}초 — 느리면 클릭한 손님이 나갑니다")
    if html and not res["mobile"]:
        res["notes"].append("모바일 화면 설정(viewport)이 없음 — 휴대폰에서 작게 보일 수 있습니다")
    res["ok"] = bool(res["status"]) and res["status"] < 400 and res["wcs"]
    return res


def assess(urls: list[str], has_conversion: bool, opener=None) -> dict:
    pages = [check_page(u, opener) for u in pick_urls(urls)]
    if not pages:
        return {"status": "unknown", "summary": "광고에 연결된 페이지 주소를 찾지 못해 점검하지 못했습니다.", "pages": []}
    broken = [p for p in pages if p["status"] >= 400 or (not p["status"] and not p["smartstore"])]
    no_wcs = [p for p in pages if not p["wcs"] and p not in broken]
    if has_conversion:
        status = "ok"
        summary = "전환 추적이 동작하고 있습니다."
        if no_wcs:
            summary += f" 다만 광고 페이지 {len(no_wcs)}곳에 공통 스크립트가 없어 일부 구매가 빠질 수 있습니다."
    elif no_wcs and len(no_wcs) + len(broken) == len(pages):
        status = "missing"
        summary = "전환 추적이 설치되어 있지 않습니다. 네이버 프리미엄 로그분석 공통 스크립트와 전환 스크립트를 설치해야 어떤 키워드가 돈을 버는지 알 수 있습니다."
    else:
        status = "broken"
        summary = ("공통 스크립트는 있지만 최근 전환이 한 건도 잡히지 않습니다. 주문 완료 페이지의 전환 스크립트가 "
                   "빠졌거나 잘못 설치되었을 가능성이 큽니다.")
    if broken:
        summary += f" 열리지 않거나 오류가 나는 광고 페이지가 {len(broken)}곳 있습니다 — 바로 확인이 필요합니다."
    return {"status": status, "summary": summary, "pages": pages}


PAGE_TEXT_MAX = 3000


def page_text(url: str, opener=None, timeout: int = 15) -> str:
    """페이지에 보이는 글만 (스크립트 · 스타일 · 태그 빼고, 앞 3,000자). AI 가 '키워드와 페이지가 맞는지' 볼 때 씀. 실패하면 ''."""
    import html as _html
    import re
    if not url.startswith(("http://", "https://")):
        return ""
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Mobile Safari/537.36",
        "Accept-Language": "ko-KR,ko;q=0.9"})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
            raw = r.read(1_500_000).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001
        return ""
    raw = re.sub(r"(?is)<(script|style|noscript|svg)[^>]*>.*?</\1>", " ", raw)
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", raw)
    text = re.sub(r"(?s)<[^>]+>", " ", raw)
    text = re.sub(r"\s+", " ", _html.unescape(text)).strip()
    head = f"[제목] {_html.unescape(title.group(1)).strip()} " if title else ""
    return (head + text)[:PAGE_TEXT_MAX]
