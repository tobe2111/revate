"""AI 코멘트에 나온 금액·비율이 실제 데이터에 있는 숫자인지 확인합니다.

AI 가 그럴듯한 숫자를 지어내면 고객사에 틀린 정보가 나가므로,
'원' 이 붙은 금액과 '%' 비율만 골라 데이터의 숫자와 맞춰 봅니다.
반올림·'약 12만 원' 같은 표현을 감안해 금액은 ±3%, 비율은 ±1.5%p 까지 같은 숫자로 봅니다.
"""

from __future__ import annotations

import re

AMOUNT_RE = re.compile(r"(\d[\d,]*(?:\.\d+)?)\s*(억|천만|백만|만|천)?\s*원")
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


def unknown_numbers(text: str, data) -> list[str]:
    nums = _numbers(data, [])
    amounts = [abs(n) for n in nums] + [abs(n) for n in _derived(nums)]
    ratios = []
    for n in nums:
        ratios += [abs(n), abs(n) * 100]              # 3.12 → 312%, 0.25 → 25%
    bad = []
    for m in AMOUNT_RE.finditer(text):
        v = float(m.group(1).replace(",", "")) * UNIT[m.group(2)]
        if v < 100:                                   # '0원' 같은 표현은 넘어감
            continue
        if not any(abs(v - a) <= max(a * 0.03, 1) for a in amounts):
            bad.append(m.group(0))
    for m in PCT_RE.finditer(text):
        v = float(m.group(1).replace(",", ""))
        if v in (10, 20, 30, 50, 100):                # '20% 낮추기' 같은 권장 폭·부가세 10%
            continue
        if not any(abs(v - r) <= 1.5 for r in ratios):
            bad.append(m.group(0))
    return bad
