"""업종별 학습 공유 — 새로 들어온 업체도 같은 업종 업체들이 이미 다듬은 판정 기준으로 첫날부터 시작.

업종은 세팅안 칸에 적은 업종(있으면) 또는 업체 이름에서 알아봄. 같은 업종에서 자기 데이터(조치 결과 ·
시뮬레이션)로 기준을 다듬은 업체가 2곳 이상이면 그 기준들의 가운데 값을, 아직 기준이 없는 업체에 씀.
이 기준은 '업종 출발점'일 뿐이라 그 업체의 시뮬레이션 · 조치 결과가 생기면 바로 그것으로 바뀜.
"""

from __future__ import annotations

import re
import statistics

CATEGORIES = [
    ("카페·디저트", r"카페|커피|디저트|베이커리|빵|만화카페|보드게임"),
    ("음식점", r"식당|음식|고기|갈비|횟집|치킨|피자|국밥|레스토랑|한식|중식|일식|분식|술집|주점|원\s*\S*점$"),
    ("골프·스포츠", r"골프|필라테스|헬스|요가|테니스|수영|클라이밍|피티"),
    ("병원·의료", r"병원|의원|치과|한의원|피부과|성형|약국|클리닉"),
    ("법률·전문", r"법무법인|법률|변호사|세무|회계|노무|경매|행정사"),
    ("교육", r"학원|교습|과외|어학|아카데미|교육"),
    ("미용", r"미용|헤어|네일|속눈썹|왁싱|에스테틱|피부관리"),
    ("쇼핑몰", r"몰$|샵$|스토어|쇼핑|패션|의류|화장품|가구"),
]


def category(name: str, business: str = "") -> str:
    text = f"{business} {name}"
    for label, pat in CATEGORIES:
        if re.search(pat, text, re.I):
            return label
    return ""


def own_basis(t: dict | None) -> bool:
    """자기 데이터로 다듬은 기준인지 (업종 출발점은 아님)."""
    b = (t or {}).get("basis") or {}
    # 업종 출발점 · 전체 고객사 합계로 정한 기준은 '자기 데이터'가 아님
    return bool(b) and b.get("source") != "industry" and b.get("scope") != "전체 고객사"


def industry_seeds(configs: dict) -> dict[str, dict]:
    """{고객번호: 업종 출발 기준} — 기준이 아직 없고 같은 업종에 다듬은 업체가 2곳 이상일 때만."""
    def cat(c):
        brief = c.get("setupBrief") if isinstance(c.get("setupBrief"), dict) else {}
        return category(c.get("name", ""), brief.get("business", ""))
    pools: dict[str, list[dict]] = {}
    for c in configs.values():
        t = c.get("tuning") if isinstance(c.get("tuning"), dict) else None
        k = cat(c)
        if k and own_basis(t):
            pools.setdefault(k, []).append(t)
    out = {}
    for cid, c in configs.items():
        t = c.get("tuning") if isinstance(c.get("tuning"), dict) else {}
        k = cat(c)
        if not k or t.get("basis") or len(pools.get(k, [])) < 2:
            continue
        ts = pools[k]
        out[cid] = {key: round(statistics.median(float(x.get(key, d)) for x in ts), 2)
                    for key, d in (("upRatio", 1.3), ("downRatio", 0.7), ("step", 0.2))}
        out[cid]["basis"] = {"source": "industry", "industry": k, "peers": len(ts)}
    return out
