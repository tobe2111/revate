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
# 네이버 플레이스 · 블로그: 남의(네이버) 화면이라 추적 코드를 붙일 수 없음. '설치하세요 · 전화 버튼이 없어요'라고 하면 틀린 말
PLATFORM_HOSTS = {"플레이스": ("map.naver.com", "place.naver.com", "naver.me"),
                  "블로그": ("blog.naver.com", "post.naver.com", "cafe.naver.com")}
MAX_PAGES = 6
SLOW_MS = 3000


def platform_of(url: str) -> str:
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    return next((name for name, hosts in PLATFORM_HOSTS.items() if any(host == h or host.endswith("." + h) for h in hosts)), "")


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


# 광고를 눌러 들어온 손님이 바로 연락할 수단, 동네 가게 · 서비스업 광고 성과를 가장 크게 가름
CONTACT = {
    "tel": ("href=\"tel:", "href='tel:", "href=tel:"),
    "form": ("<form", "<textarea", "type=\"tel\"", "type='tel'"),
    "kakao": ("pf.kakao.com", "kakao.com/_", "kakaotalk", "channel.io", "happytalk", "tawk.to"),
    "talk": ("talk.naver.com",),
    "booking": ("booking.naver.com",),
}
CONTACT_NAMES = {"tel": "전화 걸기", "form": "문의 신청 칸", "kakao": "카카오톡 · 채팅 상담", "talk": "네이버 톡톡", "booking": "네이버 예약"}
MIN_HTML = 2000           # 이보다 짧으면 화면을 스크립트로 그리는 페이지, 연락 수단이 있어도 못 찾으므로 판단 안 함
KW_MATCH = 0.6            # 키워드 글자쌍(바이그램)이 페이지에 이만큼 있으면 '내용이 맞음'


def _bigrams(t: str) -> set[str]:
    return {t[i:i + 2] for i in range(len(t) - 1)}


def keyword_match(text: str, keyword: str) -> bool:
    """'강남피부과추천' 이 페이지에 그대로 없어도 '강남'·'피부과'가 있으면 맞는 페이지로 봄 (글자쌍이 60% 이상 겹치면)."""
    k = keyword.replace(" ", "").lower()
    if not k:
        return True
    if k in text:
        return True
    b = _bigrams(k)
    return bool(b) and len(b & _bigrams(text)) / len(b) >= KW_MATCH


def page_text(html: str) -> str:
    import re
    t = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html)
    t = re.sub(r"(?s)<[^>]+>", " ", t)
    return re.sub(r"\s+", "", t).lower()


def decode_page(raw: bytes, content_type: str = "") -> str:
    """오래된 한국 홈페이지는 EUC-KR 이라 그대로 읽으면 글자가 깨져 '키워드 내용이 페이지에 없음'으로 잘못 나옴."""
    import re
    m = re.search(r"charset=[\"']?([\w-]+)", str(content_type), re.I) or re.search(r"charset=[\"']?([\w-]+)", raw[:4000].decode("ascii", "ignore"), re.I)
    enc = "cp949" if m and m.group(1).lower() in ("euc-kr", "euckr", "ks_c_5601-1987", "cp949", "ms949") else "utf-8"
    return raw.decode(enc, "replace")


def page_title(html: str) -> str:
    import html as _h
    import re
    m = re.search(r"(?is)<title[^>]*>(.*?)</title>", html)
    return re.sub(r"\s+", " ", _h.unescape(m.group(1))).strip(" :|-")[:80] if m else ""


def place_only() -> dict:
    """플레이스 광고만 하는 계정: 광고에 주소 칸이 없어 '페이지를 못 찾음'으로 나오던 것."""
    return {"status": "platform", "pages": [], "landing": {"checked": 0, "noContact": 0, "noTel": 0, "offTopic": 0},
            "summary": "광고가 네이버 플레이스로 바로 연결됩니다. 네이버 화면이라 추적 코드를 붙일 수 없어, 클릭 효율로만 판단합니다. "
                       "전화 · 예약은 스마트플레이스 통계와 네이버 예약 · 톡톡으로 확인하세요."}


def check_page(url: str, opener=None, timeout: int = 15, keywords: list[str] | None = None) -> dict:
    host = urllib.parse.urlparse(url).netloc.lower()
    res = {"url": url, "https": url.startswith("https://"), "smartstore": host.endswith(AUTO_HOSTS),
           "status": 0, "ms": 0, "wcs": False, "conversion": None, "mobile": False, "notes": []}
    if res["smartstore"]:
        res["wcs"] = True
        res["ok"] = True
        res["notes"].append("스마트스토어, 네이버가 전환을 자동으로 잡습니다")
        return res
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Linux; Android 14) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124 Mobile Safari/537.36",
        "Accept-Language": "ko-KR,ko;q=0.9"})
    t0 = time.time()
    try:
        with (opener or urllib.request.urlopen)(req, timeout=timeout) as r:
            res["status"] = getattr(r, "status", 200) or 200
            html = decode_page(r.read(1_500_000), (getattr(r, "headers", None) or {}).get("Content-Type") or "")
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
        res["notes"].append(f"오류 페이지 (응답 {res['status']}), 광고비만 나가고 손님이 못 들어옵니다")
    if page_title(html) and res["status"] < 400 and not platform_of(url):
        res["title"] = page_title(html)
    if platform_of(url):                    # 화면을 고칠 수 없는 곳: 열리는지만 봄
        res["platform"] = platform_of(url)
        res["ok"] = bool(res["status"]) and res["status"] < 400
        return res
    if res["status"] and not res["wcs"]:
        res["notes"].append("네이버 공통 스크립트(wcslog.js)가 없음, 구매가 광고 성과로 잡히지 않습니다")
    if not res["https"]:
        res["notes"].append("https 가 아님, 브라우저가 '안전하지 않음'으로 표시할 수 있습니다")
    if res["ms"] > SLOW_MS and res["status"]:
        res["notes"].append(f"열리는 데 {res['ms'] / 1000:.1f}초, 느리면 클릭한 손님이 나갑니다")
    if html and not res["mobile"]:
        res["notes"].append("모바일 화면 설정(viewport)이 없음, 휴대폰에서 작게 보일 수 있습니다")
    res["ok"] = bool(res["status"]) and res["status"] < 400 and res["wcs"]
    if html and len(html) >= MIN_HTML and res["status"] < 400:
        res["contact"] = [k for k, needles in CONTACT.items() if any(n in low for n in needles)]
        if not res["contact"]:
            res["notes"].append("전화 걸기 · 문의 신청 · 카톡 상담 버튼을 찾지 못함, 광고로 들어온 손님이 바로 연락할 길이 없습니다")
        elif "tel" not in res["contact"]:
            res["notes"].append("전화 걸기 버튼(tel: 링크)이 없음, 휴대폰 손님은 누르면 바로 전화가 걸리는 버튼이 있어야 문의가 늘어납니다")
        if keywords:
            text = page_text(html)
            res["keywordMatch"] = any(keyword_match(text, k) for k in keywords)
            if not res["keywordMatch"]:
                res["notes"].append(f"광고 키워드({', '.join(keywords[:3])}) 내용이 페이지에 보이지 않음, "
                                    "검색한 손님이 원하는 것을 못 찾고 나가며, 품질 점수도 떨어집니다")
    return res


def assess(urls: list[str], keywords: dict[str, list[str]] | None = None, has_conversion: bool = False, opener=None) -> dict:
    if isinstance(keywords, bool):          # 예전 호출 assess(urls, has_conversion, opener) 도 받음
        if not isinstance(has_conversion, bool):
            opener = has_conversion
        keywords, has_conversion = None, keywords
    pages = [check_page(u, opener, keywords=(keywords or {}).get(u)) for u in pick_urls(urls)]
    if not pages:
        return {"status": "unknown", "summary": "광고에 연결된 페이지 주소를 찾지 못해 점검하지 못했습니다.", "pages": []}
    broken = [p for p in pages if p["status"] >= 400 or (not p["status"] and not p["smartstore"])]
    platform = [p for p in pages if p.get("platform")]
    no_wcs = [p for p in pages if not p["wcs"] and p not in broken and p not in platform]
    if has_conversion:
        status = "ok"
        summary = "전환 추적이 동작하고 있습니다."
        if no_wcs:
            summary += f" 다만 광고 페이지 {len(no_wcs)}곳에 공통 스크립트가 없어 일부 구매가 빠질 수 있습니다."
    elif platform and len(platform) == len(pages):
        status = "platform"
        where = " · ".join(dict.fromkeys(p["platform"] for p in platform))
        summary = (f"광고가 네이버 {where}로 바로 연결됩니다. 네이버 화면이라 추적 코드를 붙일 수 없어, 클릭 효율로만 판단합니다. "
                   "전화 · 예약은 전화번호 확장소재와 네이버 예약 · 톡톡으로 확인하세요.")
    elif no_wcs and len(no_wcs) + len(broken) + len([p for p in platform if p not in broken]) == len(pages):
        status = "missing"
        summary = "전환 추적이 설치되어 있지 않습니다. 네이버 프리미엄 로그분석 공통 스크립트와 전환 스크립트를 설치해야 어떤 키워드가 돈을 버는지 알 수 있습니다."
    else:
        status = "broken"
        summary = ("공통 스크립트는 있지만 최근 전환이 한 건도 잡히지 않습니다. 주문 완료 페이지의 전환 스크립트가 "
                   "빠졌거나 잘못 설치되었을 가능성이 큽니다.")
    if broken:
        summary += f" 열리지 않거나 오류가 나는 광고 페이지가 {len(broken)}곳 있습니다, 바로 확인이 필요합니다."
    no_contact = [p for p in pages if p.get("contact") == []]
    no_tel = [p for p in pages if p.get("contact") and "tel" not in p["contact"]]
    off_topic = [p for p in pages if p.get("keywordMatch") is False]
    landing = {"checked": len(pages) - len(platform), "noContact": len(no_contact), "noTel": len(no_tel), "offTopic": len(off_topic)}
    return {"status": status, "summary": summary, "pages": pages, "landing": landing}
