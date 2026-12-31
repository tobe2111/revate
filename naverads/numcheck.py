"""AI 코멘트에 나온 금액·비율이 실제 데이터에 있는 숫자인지 확인합니다.

AI 가 그럴듯한 숫자를 지어내면 고객사에 틀린 정보가 나가므로,
'원' 이 붙은 금액 · '%' 비율 · '번 · 건 · 회 · 명' 이 붙은 개수를 골라 데이터의 숫자와 맞춰 봅니다.
반올림·'약 12만 원' 같은 표현을 감안해 금액은 ±3%, 비율은 ±1.5%p 까지 같은 숫자로 봅니다. 개수는 100 이상만 ±3%, 그 아래는 그대로여야 합니다.
"""

from __future__ import annotations

import re

# '1만 1천 원' 같은 묶음까지. 앞 마디에는 단위가 꼭 있어야 함, 단위 없는 숫자가 이어지면 되돌아보기가 폭발(멈춤)하므로
AMOUNT_RE = re.compile(r"((?:\d[\d,]*(?:\.\d+)?[ \t]*(?:억|천만|백만|만|천)[ \t]*)*\d[\d,]*(?:\.\d+)?[ \t]*(?:억|천만|백만|만|천)?)[ \t]*원")
# 개수: '문의 47건', '클릭 1,200번', '노출 5만 3천 회'. '3번째' · '2회차' 는 순서라 뺌
COUNT_RE = re.compile(r"(?<![\d,.-])((?:\d[\d,]*(?:\.\d+)?[ \t]*(?:억|천만|백만|만|천)[ \t]*){0,3}\d[\d,]*(?:\.\d+)?[ \t]*(?:억|천만|백만|만|천)?)[ \t]*(?:번(?!째|호|길|지)|건(?!강|물|조|축|전)|회(?!차|사|원|복|의|식)|명(?!절|함|품))")
GOAL_RE = re.compile(r"[ \t]*(?:을|를|이|가|은|정도|쯤)?[ \t]*(?:모이|모일|넘|쌓|이상|이하|미만|되면|될|마다|까지|채우|더 )")      # '클릭 30번이 모이면' 같은 기준 · 목표
# '100명 중 5명', '100번 보이면 5번': 개수가 아니라 비율
PER_RE = re.compile(r"(?<![\d,.])(10|100|1,?000)[ \t]*(?:번|명|회|건)[ \t]*(?:중|가운데|당|마다|에|보|누르|눌)[^.\n\d]{0,14}(\d[\d,]*(?:\.\d+)?)[ \t]*(?:번|명|회|건)")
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
    """같은 묶음(한 키워드 · 한 캠페인 · 합계 등) 안의 숫자끼리 나눈 값만 허용, 클릭당 비용(광고비 ÷ 클릭),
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


CLICK, SHOWN = "클릭", "노출"
KIND_KEYS = {"clk": CLICK, "클릭": CLICK, "총클릭": CLICK, "clicks": CLICK, "imp": SHOWN, "노출": SHOWN, "impressions": SHOWN}
NOT_COUNT = re.compile(r"cost|sales|profit|cpl|cpc|cpm|bid|roas|rank|ctr|margin|saving|budget|balance|amount|spend|rate|price|광고비|입찰|비용|매출|이익|금액|예산|순위|률|%|잔액", re.I)
NOUN_RE = re.compile(r"클릭|눌렀|눌린|노출|보였|보여|문의|전화|신청|구매|주문|전환|상담|예약|방문|검색|키워드")


def _counts(data) -> dict:
    """개수로 써도 되는 값을 종류(클릭 · 노출 · 그 밖)별로. 모든 숫자를 한데 모으면 아무 숫자나 하나쯤 맞아 버려 확인이 안 됨.
    칸에 있는 값, 날짜별 목록의 전체 · 최근 7일 · 그 전 7일 합계와 그 차이, 하루 평균만 인정."""
    out: dict = {CLICK: set(), SHOWN: set(), "": set()}
    top = data if isinstance(data, dict) else {}
    span = [top[k] for k in ("기간", "period", "데이터충분도") if isinstance(top.get(k), dict)]
    days = {float(v) for o in span for v in (o.get("days"), o.get("기간일수")) if isinstance(v, (int, float)) and v}

    def add(k, v):
        out[KIND_KEYS.get(k, "")].add(abs(float(v)))

    def walk(o, key=""):
        if isinstance(o, dict):
            for k, v in o.items():
                if isinstance(v, (int, float)) and not isinstance(v, bool):
                    if not NOT_COUNT.search(str(k)):
                        add(k, v)
                        own = o.get("days")            # 지난달처럼 제 일수를 함께 들고 있는 묶음
                        if key in ("합계", "totals") or own:
                            for d in ({own} if isinstance(own, (int, float)) and own else days):
                                add(k, v / d)
                else:
                    walk(v, k)
        elif isinstance(o, (list, tuple)):
            rows = [r for r in o if isinstance(r, dict)]
            for k in {k for r in rows for k in r if not NOT_COUNT.search(str(k))}:
                vals = [float(r[k]) for r in rows if isinstance(r.get(k), (int, float)) and not isinstance(r.get(k), bool)]
                if len(vals) > 1:
                    now, old = sum(vals[-7:]), sum(vals[-14:-7])
                    for v in (sum(vals), now, old, now - old, now / len(vals[-7:]), vals[-1] - vals[-2], sum(vals[-2:]), sum(vals[-3:])):
                        add(k, v)
            for v in o:
                walk(v, key)
        elif isinstance(o, str):
            for m in COUNT_RE.finditer(o):                 # 우리가 쓴 문장 속 개수는 종류를 가리지 않고 인정
                for ks in out.values():
                    ks.add(_amount(m.group(1)))
    walk(data)
    now, old = top.get("totals"), top.get("prevMonth")      # 월간 보고서: 지난달과 몇 번 차이인지
    if isinstance(now, dict) and isinstance(old, dict):
        for k in now.keys() & old.keys():
            if not NOT_COUNT.search(str(k)) and all(isinstance(x[k], (int, float)) for x in (now, old)):
                add(k, now[k] - old[k])
    return out


def _kind(text: str, a: int, b: int) -> str | None:
    """이 개수가 무엇을 센 것인지: 바로 앞 12자 안의 마지막 말, 없으면 바로 뒤. 모르면 None (어느 종류든 맞으면 인정)."""
    before = NOUN_RE.findall(text[max(0, a - 12):a])
    after = NOUN_RE.match(text[b:].lstrip(" \t의이가을를"))
    w = before[-1] if before else after.group(0) if after else ""
    return CLICK if w in ("클릭", "눌렀", "눌린") else SHOWN if w in ("노출", "보였", "보여") else "" if w else None


def unknown_numbers(text: str, data) -> list[str]:
    nums = _numbers(data, [])
    div = _ratios(data)
    amounts = [abs(n) for n in nums] + [abs(n) for n in _derived(nums)] + [d for d in div if d >= 10]
    ratios = []
    for n in nums:
        ratios += [abs(n), abs(n) * 100]              # 3.12 → 312%, 0.25 → 25%
    derived_pct = [d * 100 for d in div if d < 10]    # 나눠서 나온 비율은 더 좁게(±0.5%p), 넓으면 아무 숫자나 맞음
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
    counts, per = _counts(data), []
    for m in PER_RE.finditer(text):
        per.append(m.span())
        v = float(m.group(2).replace(",", "")) / float(m.group(1).replace(",", "")) * 100
        if not any(abs(v - r) <= 0.6 for r in ratios) and not any(abs(v - r) <= 0.6 for r in derived_pct):
            bad.append(m.group(0))
    for m in COUNT_RE.finditer(text):
        v = _amount(m.group(1))
        if v < 5 or GOAL_RE.match(text, m.end()) or any(a <= m.start() < b for a, b in per):      # '한두 번' · '주 2회' 같은 말과 기준값은 넘어감
            continue
        k = _kind(text, m.start(), m.end())
        pool = counts[k] if k is not None else set().union(*counts.values())
        if not any(abs(v - c) <= (c * 0.03 if c >= 100 else 0.5) for c in pool):
            bad.append(m.group(0))
    return bad
