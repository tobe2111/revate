"""AI 코멘트에 나온 금액·비율이 실제 데이터에 있는 숫자인지 확인합니다.

AI 가 그럴듯한 숫자를 지어내면 고객사에 틀린 정보가 나가므로,
'원' 이 붙은 금액과 '%' 비율만 골라 데이터의 숫자와 맞춰 봅니다.
반올림·'약 12만 원' 같은 표현을 감안해 금액은 ±3%, 비율은 ±1.5%p 까지 같은 숫자로 봅니다.
"""

from __future__ import annotations

import re

# '1만 1천 원' 같은 묶음까지. 앞 마디에는 단위가 꼭 있어야 함 — 단위 없는 숫자가 이어지면 되돌아보기가 폭발(멈춤)하므로
AMOUNT_RE = re.compile(r"((?:\d[\d,]*(?:\.\d+)?[ \t]*(?:억|천만|백만|만|천)[ \t]*)*\d[\d,]*(?:\.\d+)?[ \t]*(?:억|천만|백만|만|천)?)[ \t]*원")
PART_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(억|천만|백만|만|천)?")
PCT_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*%")
UNIT = {"억": 1e8, "천만": 1e7, "백만": 1e6, "만": 1e4, "천": 1e3, None: 1}


def _numbers(obj, out: list[float]) -> list[float]:
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out.append(float(obj))
    elif isinstance(obj, dict):
        for v in obj.values():
            _numbers(v, out)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            _numbers(v, out)
    elif isinstance(obj, str):
        for m in re.finditer(r"\d[\d,]*(?:\.\d+)?", obj):
            try:
                out.append(float(m.group().replace(",", "")))
            except ValueError:
                pass
    return out


def _derived(nums: list[float]) -> list[float]:
    """데이터 숫자끼리의 차이·합도 허용 (예: '광고비가 3만 원 늘었다')."""
    big = sorted({abs(n) for n in nums if abs(n) >= 1000})[:400]
    extra = []
    for i, a in enumerate(big):
        for b in big[i + 1:i + 40]:
            extra.append(b - a)
            extra.append(a + b)
    return extra


def _amount(span: str) -> float:
    """'1만 1천' → 11000, '148,170' → 148170, '1억 2천만' → 120000000"""
    return sum(float(p.group(1).replace(",", "")) * UNIT[p.group(2)] for p in PART_RE.finditer(span))


def _ratios(data) -> list[float]:
    """같은 묶음(한 키워드 · 한 캠페인 · 합계 등) 안의 숫자끼리 나눈 값만 허용 — 클릭당 비용(광고비 ÷ 클릭),
    클릭률(클릭 ÷ 노출), 하루 평균(합계 ÷ 일수) 같은 것. 서로 다른 묶음끼리 아무렇게나 나누면 지어낸 숫자도 맞게 됨."""
    out: list[float] = []

    def walk(o):
        if isinstance(o, dict):
            vals = [abs(float(v)) for v in o.values() if isinstance(v, (int, float)) and not isinstance(v, bool) and v]
            for a in vals:
                for b in vals:
                    if a != b:
                        out.append(a / b)
            for v in o.values():
                walk(v)
        elif isinstance(o, (list, tuple)):
            for v in o:
                walk(v)
    walk(data)
    return out


def unknown_numbers(text: str, data) -> list[str]:
    nums = _numbers(data, [])
    div = _ratios(data)
    amounts = [abs(n) for n in nums] + [abs(n) for n in _derived(nums)] + [d for d in div if d >= 10]
    ratios = []
    for n in nums:
        ratios += [abs(n), abs(n) * 100]              # 3.12 → 312%, 0.25 → 25%
    derived_pct = [d * 100 for d in div if d < 10]    # 나눠서 나온 비율은 더 좁게(±0.5%p) — 넓으면 아무 숫자나 맞음
    bad = []
    for m in AMOUNT_RE.finditer(text):
        v = _amount(m.group(1))
        if v < 100:                                   # '0원' 같은 표현은 넘어감
            continue
        if not any(abs(v - a) <= max(a * 0.03, 1) for a in amounts):
            bad.append(m.group(0))
    for m in PCT_RE.finditer(text):
        v = float(m.group(1).replace(",", ""))
        if v in (10, 20, 30, 50, 100):                # '20% 낮추기' 같은 권장 폭·부가세 10%
            continue
        if not any(abs(v - r) <= 1.5 for r in ratios) and not any(abs(v - r) <= 0.5 for r in derived_pct):
            bad.append(m.group(0))
    return bad
