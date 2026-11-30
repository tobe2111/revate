"""광고 성과 → 실제 이익 계산 + 증액/유지/감액/중단 판정.

ads-dashboard.html 의 판정 기준과 같습니다.
  실제 이익   = 인정 매출 × 마진율 − 광고비
  손익분기 ROAS = 1 ÷ 마진율
  실제 ROAS 가 손익분기의 1.3배 이상 → 증액, 1~1.3배 → 유지, 0.7~1배 → 감액, 그 아래 → 중단 검토
  클릭이 적으면 → 판단 보류
"""

from __future__ import annotations

from dataclasses import dataclass, field

VERDICT_ACTION = {
    "증액": "입찰가·예산 +20% 올리기",
    "유지": "지금처럼 유지",
    "감액": "입찰가 −20% 낮추기",
    "중단 검토": "광고 끄기(OFF) 검토",
    "판단 보류": "데이터가 더 쌓이면 판단",
}
VERDICT_ORDER = ["중단 검토", "감액", "증액", "유지", "판단 보류"]


@dataclass
class Settings:
    margin: float = 25.0       # 순마진율 %
    organic: float = 0.0       # 광고가 없어도 샀을 구매 비율 %
    min_clicks: int = 30       # 판단에 필요한 최소 클릭
    vat: bool = False          # 광고비에 부가세 10% 더하기

    @classmethod
    def from_dict(cls, d: dict | None) -> "Settings":
        d = d or {}
        def f(key, default, conv, lo, hi):
            try:
                v = conv(d.get(key, default))
                return v if lo <= v <= hi else default
            except (TypeError, ValueError):
                return default
        return cls(
            margin=f("margin", 25.0, float, 1, 100),
            organic=f("organic", 0.0, float, 0, 90),
            min_clicks=f("minClicks", 30, int, 1, 100000),
            vat=bool(d.get("vat", False)),
        )


@dataclass
class Item:
    """한 줄(키워드·광고그룹·캠페인)의 원본 성과."""
    id: str
    name: str
    level: str                 # keyword | adgroup | campaign
    campaign: str = ""
    adgroup: str = ""
    imp: float = 0
    clk: float = 0
    cost: float = 0
    conv: float = 0
    sales: float = 0
    rank: float = 0
    bid: float = 0
    # 계산 결과
    real: float = 0
    gross: float = 0
    profit: float = 0
    real_roas: float = 0
    be: float = 0
    verdict: str = ""
    action: str = ""
    note: str = ""
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "id": self.id, "name": self.name, "level": self.level,
            "campaign": self.campaign, "adgroup": self.adgroup,
            "imp": round(self.imp), "clk": round(self.clk), "cost": round(self.cost),
            "conv": round(self.conv, 1), "sales": round(self.sales), "real": round(self.real),
            "profit": round(self.profit), "realRoas": round(self.real_roas, 3), "be": round(self.be, 3),
            "rank": round(self.rank, 1), "bid": round(self.bid),
            "verdict": self.verdict, "action": self.action, "note": self.note,
        }


def evaluate(item: Item, s: Settings) -> Item:
    """광고비(부가세)·인정 매출·이익을 계산하고 판정을 붙입니다. item 을 직접 바꾸고 돌려줍니다."""
    m = s.margin / 100
    if s.vat:
        item.cost *= 1.1
    item.real = item.sales * (1 - s.organic / 100)
    item.gross = item.real * m
    item.profit = item.gross - item.cost
    item.be = 1 / m
    item.real_roas = item.real / item.cost if item.cost > 0 else 0
    item.verdict = judge(item, s)
    item.action = VERDICT_ACTION[item.verdict]

    notes = []
    if item.level == "keyword" and item.rank:
        if item.verdict == "증액" and item.rank > 3:
            notes.append(f"평균 {item.rank:.1f}위 → 순위 올릴 여지")
        if item.verdict == "감액" and item.rank <= 2:
            notes.append(f"평균 {item.rank:.1f}위 → 3~5위로 낮춰도 됨")
    if item.verdict not in ("판단 보류",) and item.clk < s.min_clicks:
        notes.append("표본 적음")
    item.note = " · ".join(notes)
    return item


def judge(item: Item, s: Settings) -> str:
    if item.cost <= 0:
        return "판단 보류"
    enough = item.clk >= s.min_clicks
    if item.real <= 0:
        return "중단 검토" if enough else "판단 보류"
    ratio = item.real_roas / item.be
    if not enough and ratio < 1:
        return "판단 보류"
    if ratio >= 1.3:
        return "증액"
    if ratio >= 1.0:
        return "유지"
    if ratio >= 0.7:
        return "감액"
    return "중단 검토" if enough else "감액"


@dataclass
class Totals:
    cost: float = 0
    sales: float = 0
    real: float = 0
    profit: float = 0
    imp: float = 0
    clk: float = 0
    conv: float = 0

    def add(self, it: Item) -> None:
        self.cost += it.cost
        self.sales += it.sales
        self.real += it.real
        self.profit += it.profit
        self.imp += it.imp
        self.clk += it.clk
        self.conv += it.conv

    def to_dict(self) -> dict:
        return {
            "cost": round(self.cost), "sales": round(self.sales), "real": round(self.real),
            "profit": round(self.profit), "imp": round(self.imp), "clk": round(self.clk),
            "conv": round(self.conv, 1),
            "roas": round(self.sales / self.cost, 3) if self.cost else 0,
            "realRoas": round(self.real / self.cost, 3) if self.cost else 0,
        }


def analyze(items: list[Item], s: Settings) -> dict:
    """여러 줄을 판정하고 합계·판정별 요약을 만듭니다."""
    tot = Totals()
    for it in items:
        evaluate(it, s)
        tot.add(it)
    by_verdict = {v: {"count": 0, "cost": 0.0, "profit": 0.0} for v in VERDICT_ORDER}
    for it in items:
        b = by_verdict[it.verdict]
        b["count"] += 1
        b["cost"] += it.cost
        b["profit"] += it.profit
    loss_cost = sum(it.cost for it in items if it.profit < 0)
    saving = by_verdict["중단 검토"]["cost"] + by_verdict["감액"]["cost"] * 0.2
    items.sort(key=lambda it: it.cost, reverse=True)
    return {
        "totals": tot.to_dict(),
        "byVerdict": {k: {"count": v["count"], "cost": round(v["cost"]), "profit": round(v["profit"])}
                      for k, v in by_verdict.items()},
        "lossCost": round(loss_cost),
        "saving": round(saving),
        "breakEvenRoas": round(1 / (s.margin / 100), 3),
        "items": items,
    }


def won(n: float) -> str:
    return f"{round(n):,}원"


def pct(n: float) -> str:
    return f"{round(n * 100):,}%"


def rule_summary(result: dict, s: Settings, label: str = "항목") -> list[str]:
    """AI 를 쓸 수 없을 때도 보낼 수 있는 기본 요약 문장."""
    t = result["totals"]
    items: list[Item] = result["items"]
    lines = [f"광고비 {won(t['cost'])}, 네이버 표시 전환매출 {won(t['sales'])} (ROAS {pct(t['roas'])})."]
    lines.append(
        f"마진 {s.margin:g}% 기준 광고로 실제 {'남은' if t['profit'] >= 0 else '손해 본'} 돈은 "
        f"{won(abs(t['profit']))}입니다. (손익분기 ROAS {pct(result['breakEvenRoas'])})"
    )
    for v, msg in (("중단 검토", "끄기를 검토할"), ("감액", "입찰가를 낮출"), ("증액", "광고비를 늘릴")):
        group = [it for it in items if it.verdict == v]
        if group:
            names = ", ".join(it.name for it in group[:3])
            lines.append(f"{msg} {label} {len(group)}개 (광고비 {won(sum(i.cost for i in group))}) 예) {names}")
    if result["saving"] > 0:
        lines.append(f"추천대로 조정하면 같은 기간 기준 광고비 약 {won(result['saving'])}를 아낄 수 있습니다.")
    return lines
