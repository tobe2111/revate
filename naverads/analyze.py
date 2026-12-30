"""광고 성과 → 실제 이익 계산 + 증액/유지/감액/중단 판정.

ads-dashboard.html 의 판정 기준과 같습니다.
  실제 이익   = 인정 매출 × 마진율 − 광고비
  손익분기 ROAS = 1 ÷ 마진율
  실제 ROAS 가 손익분기의 1.3배 이상 → 증액, 1~1.3배 → 유지, 0.7~1배 → 감액, 그 아래 → 중단 검토
  클릭이 적으면 → 판단 보류
"""

from __future__ import annotations

import math

from dataclasses import dataclass, field, replace

VERDICT_ACTION = {
    "증액": "입찰가·예산 +20% 올리기",
    "유지": "지금처럼 유지",
    "감액": "입찰가 −20% 낮추기",
    "중단 검토": "광고 끄기(OFF) 검토",
    "판단 보류": "데이터가 더 쌓이면 판단",
}
MIN_WORKABLE_CPC = 100     # 클릭당 이익이 이 이상이면 입찰가를 낮춰 살릴 수 있다고 봄 (최소 입찰가 70원)
TARGET_CPC_SHARE = 0.75    # 목표 클릭 단가 = 클릭당 이익의 75% (나머지가 남는 돈)
GROWTH_CPC_SHARE = 0.95    # 매출 성장 목표: 클릭당 이익의 95% 까지 써서 판매량을 늘림 (손익분기 바로 아래 여유)
GROWTH_UP_RATIO = 1.1      # 매출 성장 목표: 손익분기의 1.1배만 넘어도 증액
VERDICT_ORDER = ["중단 검토", "감액", "증액", "유지", "판단 보류"]
BASELINE_MIN, BASELINE_MAX = 100.0, 1500.0   # 기준선 ROAS(%) 로 쓸 수 있는 범위, 홈페이지(ads.js)와 같게
BASELINE_KEEP = 0.6        # 기준선 모드: 기준선의 이 배수 이상이면 '유지' (기준선은 계정 평균이라 절반은 늘 아래에 있음, 평균 근처까지 줄이지 않음)
PROFIT_MIN_CONV = 5      # 이익 기준으로 판단하려면 판단 기간 전환이 이만큼은 있어야 (그 전엔 효율 기준)
PROFIT_MIN_KEYWORDS = 30  # … 클릭이 있는 키워드가 이만큼 넘게 흩어진 계정에서만 (작은 계정 · 쿠팡 · GFA 표는 그대로)
PLACEHOLDER_ORDER_VALUE = 1000   # 전환 1건 평균 금액이 이보다 작으면 실제 매출이 아닌 자리 채우기 값으로 봄
MIN_UP_CONV = 3            # 증액은 전환이 이만큼은 있어야 (큰 주문 한 건으로 몇 주씩 입찰가를 올리지 않게)


@dataclass
class Settings:
    margin: float = 25.0       # 순마진율 %
    organic: float = 0.0       # 광고가 없어도 샀을 구매 비율 %
    min_clicks: int = 30       # 판단에 필요한 최소 클릭
    vat: bool = False          # 광고비에 부가세 10% 더하기
    # 판정 기준 (실행 결과를 보고 고객사별로 자동 조정됨, calibrate.py)
    up_ratio: float = 1.3      # 실제 ROAS 가 손익분기의 이 배수 이상이면 증액
    down_ratio: float = 0.7    # 이 배수 미만이면 중단 검토 (그 사이 1 미만은 감액)
    step: float = 0.2          # 증액·감액 추천 폭
    refund: float = 0.0        # 반품·취소로 사라지는 매출 비율 % (스마트스토어 연결 시 자동)
    target_roas: float = 0.0   # 고객이 원하는 목표 ROAS % (실제 ROAS 기준, 0 = 없음, 손익분기로만 판단)
    margin_confirmed: bool = True   # 고객에게 마진율을 받았는지, 아니면 이익 · 손해 금액을 앞에 내세우지 않음
    lead_value: float = 0.0    # 문의 1건 가치(원), 우리 문의 추적을 쓸 때. 0 = 모름 (문의당 비용으로 키워드끼리 비교)
    conv_basis: str = "purchase"   # all | purchase | purchase_direct (전환 상세 보고서가 있을 때)
    product_margins: dict = field(default_factory=dict)   # 상품명 → 마진 % (마진 계산기에서 가져옴)
    prior_clicks: int = 40     # 통계 보정 세기: 클릭이 이만큼일 때 내 성과와 그룹 평균을 반반 믿음
    experiment: bool = False   # 효과 검증 실험(실험군/대조군) 켜기
    goal: str = "profit"       # profit = 이익 최대 / growth = 매출 성장 (손익분기까지는 키움)
    # 마진율을 모르는 고객: 서비스 시작 전 실제 ROAS(%)를 기준선으로, 그 효율을 '손익분기'처럼 삼아 더 나은 키워드는 키우고 못한 키워드는 줄임.
    # margin 은 기준선에서 거꾸로 낸 값(1/ROAS)이 들어가고, margin_confirmed 는 거짓이라 조금이라도 팔리는 키워드는 끄지 않음
    baseline_roas: float = 0.0
    # 운영사가 직접 적은 업체명 키워드 (None = 상호로 판단, [] = 업체명 보호 안 함)
    brand_terms: list | None = None
    # 지금 새 문구 · 홍보문구를 넣을 수 없는 광고그룹 번호 (홈페이지가 알려 줌: 겨루는 중 · 최근 등록이 안 됨), AI 문구를 쓸 때 뒤로 보냄
    rest_copy: frozenset = frozenset()
    rest_ext: frozenset = frozenset()
    tried_copy: dict = field(default_factory=dict)      # {광고그룹: 전에 겨뤄서 졌거나 반려 · 지운 새 문구 제목들}

    def margin_for(self, item: "Item") -> float:
        if item.level == "product" and self.product_margins:
            name = item.name.replace(" ", "")
            # 이름이 정확히 같은 것 먼저, 그다음 긴 이름부터, '텀블러'(50%)가 '텀블러 세트'(20%) 상품에 붙지 않게
            ordered = sorted(self.product_margins.items(),
                             key=lambda kv: (str(kv[0]).replace(" ", "") != name, -len(str(kv[0]).replace(" ", ""))))
            for k, v in ordered:
                key = str(k).replace(" ", "")
                if key and (key == name or key in name or name in key):
                    try:
                        mv = float(v)
                    except (TypeError, ValueError):
                        continue
                    if 1 <= mv <= 100:
                        return mv
        return self.margin

    def action_text(self, verdict: str) -> str:
        p = round(self.step * 100)
        return {"증액": f"입찰가·예산 +{p}% 올리기", "감액": f"입찰가 −{p}% 낮추기"}.get(verdict, VERDICT_ACTION[verdict])

    @classmethod
    def from_dict(cls, d: dict | None) -> "Settings":
        d = d or {}
        def f2(src, key, default, lo, hi):
            try:
                v = float(src.get(key, default))
                return v if lo <= v <= hi else default
            except (TypeError, ValueError, AttributeError):
                return default

        def f(key, default, conv, lo, hi):
            try:
                v = conv(d.get(key, default))
                return v if lo <= v <= hi else default
            except (TypeError, ValueError):
                return default
        t = d.get("tuning") if isinstance(d.get("tuning"), dict) else {}
        base = f("baselineRoas", 0.0, float, 0, 5000) if d.get("marginUnknown") and d.get("marginConfirmed") is False else 0.0
        if base and not (BASELINE_MIN <= base <= BASELINE_MAX):   # 너무 낮거나(전환이 거의 없던 계정) 너무 높으면(큰 주문 한 건) 기준으로 삼지 않음
            base = 0.0
        out = cls(
            margin=f("margin", 25.0, float, 1, 100),
            organic=f("organic", 0.0, float, 0, 90),
            min_clicks=f("minClicks", 30, int, 1, 100000),
            vat=bool(d.get("vat", False)),
            up_ratio=f2(t, "upRatio", 1.3, 1.05, 2.0),
            down_ratio=f2(t, "downRatio", 0.7, 0.4, 0.95),
            step=f2(t, "step", 0.2, 0.05, 0.3),
            refund=f("refundRate", 0.0, float, 0, 80),
            conv_basis=d.get("convBasis") if d.get("convBasis") in ("all", "purchase", "purchase_direct") else "purchase",
            product_margins=d.get("productMargins") if isinstance(d.get("productMargins"), dict) else {},
            experiment=bool(d.get("experiment", False)),
            goal="growth" if d.get("goal") == "growth" else "profit",
            target_roas=f("targetRoas", 0.0, float, 0, 5000),
            lead_value=f("leadValue", 0.0, float, 0, 100_000_000),
            margin_confirmed=d.get("marginConfirmed", True) is not False,
        )
        bt = d.get("brandTerms")
        if isinstance(bt, list):
            out.brand_terms = [str(x).replace(" ", "").lower() for x in bt if len(str(x).replace(" ", "")) >= 2][:20]
        rg = d.get("restGroups") if isinstance(d.get("restGroups"), dict) else {}
        out.rest_copy, out.rest_ext = (frozenset(str(x) for x in (rg.get(k) if isinstance(rg.get(k), list) else [])) for k in ("copy", "ext"))
        tr = rg.get("tried") if isinstance(rg.get("tried"), dict) else {}
        out.tried_copy = {str(g): [str(x) for x in v if isinstance(x, str) and x.strip()][:30] for g, v in tr.items() if isinstance(v, list)}
        if base:
            out.baseline_roas = base
            out.margin = max(1.0, min(100.0, round(10000 / base, 2)))   # ROAS 300% → 손익분기처럼 볼 효율 = 마진 33.3%
        return out

    @property
    def growth(self) -> bool:
        return self.goal == "growth"

    @property
    def up_line(self) -> float:
        """증액 기준. 매출 성장 목표면 손익분기를 조금만 넘어도 키움 (이익을 남기기보다 판매량을 늘림)."""
        return min(self.up_ratio, GROWTH_UP_RATIO) if self.growth else self.up_ratio

    @property
    def cpc_share(self) -> float:
        """목표 클릭 단가 = 클릭당 이익 × 이 비율. 성장 목표면 남길 몫을 줄이고 더 많이 삼."""
        return GROWTH_CPC_SHARE if self.growth else TARGET_CPC_SHARE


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
    campaign_id: str = ""
    adgroup_id: str = ""
    use_group_bid: bool = False
    suggested_bid: float = 0      # 추천 입찰가 (0 이면 없음)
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
            "campaignId": self.campaign_id, "adgroupId": self.adgroup_id, "useGroupBid": self.use_group_bid,
            "suggestedBid": round(self.suggested_bid),
            **{k: self.extra[k] for k in ("rawRoas", "qi", "maxCpc", "experiment", "intent", "leads", "cpl", "untracked", "brand", "reach", "soldKeep", "marginHeld", "soldBefore", "kwOff", "bidOnly") if self.extra.get(k) is not None},
            "verdict": self.verdict, "action": self.action, "note": self.note,
        }


def evaluate(item: Item, s: Settings) -> Item:
    """광고비(부가세)·인정 매출·이익을 계산하고 판정을 붙입니다. item 을 직접 바꾸고 돌려줍니다."""
    m = s.margin_for(item) / 100
    if s.vat:
        item.cost *= 1.1
    item.real = item.sales * (1 - s.organic / 100) * (1 - s.refund / 100)
    item.gross = item.real * m
    item.profit = item.gross - item.cost
    item.be = 1 / m
    item.real_roas = item.real / item.cost if item.cost > 0 else 0
    item.verdict = judge(item, s)
    item.action = s.action_text(item.verdict)

    item.note = base_note(item, s)
    return item


def base_note(item: Item, s: Settings) -> str:
    """판정에 딸린 기본 메모. 판정이 바뀌면 이걸로 다시 씀 (옛 판정의 메모가 남지 않게)."""
    notes = []
    if item.level == "keyword" and item.rank:
        if item.verdict == "증액" and item.rank > 3:
            notes.append(f"평균 {item.rank:.1f}위 → 순위 올릴 여지")
        if item.verdict == "감액" and item.rank <= 2:
            notes.append(f"평균 {item.rank:.1f}위 → 3~5위로 낮춰도 됨")
    if item.verdict not in ("판단 보류",) and item.clk < s.min_clicks:
        notes.append("클릭이 아직 적어 참고만")
    return " · ".join(notes)


def set_verdict(item: Item, verdict: str, s: Settings, *extra_notes: str) -> None:
    """판정을 바꾸고 할 일·메모를 새 판정에 맞게 다시 씀."""
    item.verdict = verdict
    item.action = s.action_text(verdict)
    item.note = " · ".join(n for n in (base_note(item, s), *extra_notes) if n)


def judge(item: Item, s: Settings) -> str:
    if item.cost <= 0:
        return "판단 보류"
    enough = item.clk >= s.min_clicks
    if item.real <= 0:
        return "중단 검토" if enough else "판단 보류"
    ratio = item.real_roas / item.be
    if not enough and ratio < 1:
        return "판단 보류"
    target = s.target_roas / 100 if s.target_roas else 0
    if ratio >= s.up_line and item.real_roas >= target:
        # 클릭이 판단 기준보다 적거나 구매가 한두 건뿐이면 큰 주문 한 건으로도 ROAS 가 치솟음, 올리지 않고 지켜봄
        few = 0 < item.conv < MIN_UP_CONV
        return "증액" if enough and not few else "유지"
    if ratio >= 1.0:
        # 이익은 나지만 고객이 정한 목표 ROAS 에 못 미치면 조금 낮춰 효율을 목표 쪽으로 (끄지는 않음, 이익이 나는 키워드)
        if target and item.real_roas < target * 0.9 and enough:
            return "감액"
        return "유지"
    if s.baseline_roas and ratio >= BASELINE_KEEP:
        return "유지"
    if ratio >= s.down_ratio:
        return "감액"
    # 매출은 나는데 손익분기 아래, 손익분기는 마진율로 정해지므로, 마진율을 고객에게 받기 전에는 끄라고 하지 않음
    return "중단 검토" if enough and s.margin_confirmed else "감액"


MARGIN_LOW, MARGIN_HIGH = 15.0, 60.0      # 마진율을 모를 때 빠듯하게 · 후하게 잡아 보는 값 (구글 · 메타와 같은 기준)


def margin_guess(s: Settings, mode: str) -> bool:
    """마진율도 '시작 전 성과' 기준선도 없어 임시 마진(기본 25%)으로만 판단하는 이익 기준 계정인가."""
    return mode == "profit" and not s.margin_confirmed and not s.baseline_roas


def margin_proof(items: list[Item], s: Settings) -> int:
    """마진율을 확인하지 않은 계정: 15% 로 잡아도 늘릴 만한 것만 늘리고, 60% 로 잡아도 손해인 것만 줄임.
    나머지는 '유지'로 바꿔 마진율을 받은 뒤 판단 (임시 25% 만 믿고 잘 팔리는 키워드를 낮추라고 하지 않게). 보류한 개수를 돌려줌."""
    down, n = ("감액", "중단 검토"), 0
    for it in items:
        if it.cost <= 0 or it.verdict not in ("증액",) + down:
            continue
        up = it.verdict == "증액"
        again = judge(replace(it, be=100 / (MARGIN_LOW if up else MARGIN_HIGH)), s)
        raw = it.real * (MARGIN_LOW if up else MARGIN_HIGH) / 100 - it.cost      # 보정 전 실제 숫자로도 같은 결론이어야 함 (화면에는 실제 숫자가 보임)
        if up and again == "증액" and raw >= 0:
            continue
        if not up and again in down and raw < 0:
            if it.real > 0:
                it.note = " · ".join(x for x in (it.note, f"마진율을 {MARGIN_HIGH:g}%로 넉넉히 잡아도 손해") if x)
            continue
        it.suggested_bid = 0
        it.extra.pop("optimized", None)
        if again == "판단 보류" and raw < 0:
            set_verdict(it, "판단 보류", s, "클릭이 더 쌓이면 판단")
            continue
        it.extra["marginHeld"] = True
        n += 1
        set_verdict(it, "유지", s, "마진율에 따라 결론이 달라져, 마진율을 넣은 뒤 판단")
    return n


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


def has_conversion_data(items: list[Item]) -> bool:
    """계정 전체에 전환 기록이 한 번이라도 있으면 전환 추적이 켜져 있다고 봅니다."""
    return any(it.conv > 0 or it.sales > 0 for it in items)


# 효율 모드에서도 '클릭 효율 좋은 키워드'는 증액, 홈페이지가 이번 주 줄인 만큼만 늘림(총액 그대로).
# 시뮬레이션(전환 추적 없는 시장 · 120개 · 8주 이익): 증액 없음 245.7만 · −321.0만 → 줄인 만큼만 증액 243.5만 · −245.5만(합계 +73만).
# 한도 없이 늘리면 오히려 나빠짐(235.6만 · −325.5만), 그래서 '줄인 만큼만'
EFF_UP = True
EFF_UP_CTR = 2.0
EFF_DOWN_CPC = 1.5    # 클릭당 비용이 그룹 평균의 이 배수 넘고 클릭률은 평균 아래 → 감액
EFF_POOL_HISTORY = False   # 실험: 클릭이 모자란 키워드는 그 앞 4주 성과까지 합쳐(8주) 판단 (기준은 그대로, 데이터를 더 모음)
                           # "auto" = 클릭이 모자란 키워드가 광고비의 EFF_POOL_SHARE 이상인 계정에서만
EFF_POOL_SHARE = 0.5
EFF_DOWN_MIN_CLICKS = 20   # 효율 모드 '감액'만 클릭 20번부터 (증액 · 유지는 min_clicks 그대로, 시뮬레이션 120개로 채택 2026-12-15, SIMULATION.md)
EFF_GROUP_POOL = 3   # 채택(시뮬레이션 120개, 2026-12-15): 클릭 모자란 키워드를 같은 광고그룹끼리 묶어 판단 (묶음 클릭이 min_clicks 넘고 비싸면 묶음 전체 감액). 값 = 묶음에 넣을 키워드의 최소 클릭
EFF_CTR_RANKADJ = False   # 실험: 효율 판단의 '클릭률이 평균보다 낮다/높다'를 순위를 감안해 (순위가 낮으면 원래 덜 눌림)
EFF_MIN_CLICKS = None   # 효율 모드에서 판단에 필요한 최소 클릭 (None = 고객 설정 min_clicks 그대로, 기본 30)
EFF_TOP_RANK = 1.5    # 평균 순위가 이보다 위(숫자 작음)인데 클릭당 비용이 평균 넘으면 → 감액      # 시뮬레이션(전환 추적 없는 시장 · 120개): 1.5배보다 2배가 두 시장 모두 조금 나음


CURVE_MIN_EXP = 5


def ctr_curve(items: list[Item]) -> tuple[float, float] | None:
    """이 계정의 '순위별 보통 클릭률' = c × 순위^-e. 계정의 키워드 전체로 맞춤 (포아송 최대우도, e 는 0.2~1.6 중에서)."""
    rows = [(it.imp, it.clk, max(1.0, it.rank)) for it in items if it.level == "keyword" and it.imp >= 50 and it.rank]
    first = _fit_ctr(rows)
    if not first:
        return None
    # 한 번 맞춘 뒤 확실히 튀는 키워드(보통의 절반 아래 · 두 배 위)를 빼고 다시 맞춤, 몇 개가 곡선을 끌고 가지 않게
    c, e = first
    keep = [(i, k, r) for i, k, r in rows if 0.5 <= k / max(1e-9, i * c * r ** -e) <= 2 or i * c * r ** -e < CURVE_MIN_EXP]
    return _fit_ctr(keep) or first


def _fit_ctr(rows: list[tuple[float, float, float]]) -> tuple[float, float] | None:
    if len(rows) < 5 or sum(r[1] for r in rows) < 30:
        return None
    best = None
    for e in [x / 10 for x in range(2, 17)]:
        w = sum(i * r ** -e for i, _, r in rows)
        c = sum(k for _, k, _ in rows) / w if w else 0
        if c <= 0:
            continue
        ll = sum(k * math.log(c * r ** -e) - i * c * r ** -e for i, k, r in rows)
        if best is None or ll > best[0]:
            best = (ll, c, e)
    return (best[1], best[2]) if best else None


EFF_REASONS = {      # 효율 기준으로 판단하는 까닭 (리포트 · 메일 · 콘솔이 같은 말을 쓰게 한 곳에)
    "noTracking": "전환 추적이 없어",
    "fewConv": "전환이 아직 적어",
    "noBaseline": "마진율을 모르고 매출이 광고비보다 적어",
    "noValue": "전환에 제대로 된 매출 금액이 없어",
}


def eff_reason(items: list[Item]) -> str:
    """효율 기준인 까닭. 전환이 잡히는데 '전환 추적 없음'이라고 말하지 않게 (12-22 한 고객)."""
    for k in ("noBaseline", "fewConv"):
        if any(it.extra.get(k) for it in items):
            return k
    return "noValue" if has_conversion_data(items) else "noTracking"


EFF_NOTRACK = ("", "noTracking")      # 이 까닭이면(옛 리포트의 빈 값 포함) 정말 전환 추적이 없는 것


def eff_tracked(report: dict) -> bool:
    """효율 기준이지만 전환은 잡히는 리포트인가 (문구에서 '전환 추적 없음'이라고 말하면 안 되는 경우)."""
    return report.get("mode") == "efficiency" and report.get("effReason", "") not in EFF_NOTRACK


def eff_why(report: dict) -> str:
    return EFF_REASONS.get(report.get("effReason") or "noTracking", EFF_REASONS["noTracking"])


def eff_note(items: list[Item]) -> str:
    return EFF_REASONS[eff_reason(items)]


SOLD_KEEP = 1.3          # 팔린 값이 손익분기의 이 배수 이상일 때만 보호 (0 = 끔)
SOLD_MIN_CONV = 1        # 전환이 이만큼은 있어야
SOLD_PRIOR_CLICKS = 40   # 클릭이 적은 키워드의 우연한 한 건을 계정 평균 쪽으로 당기는 세기


def mark_sold(items: list[Item], s: Settings) -> None:
    """효율 기준으로 판단하지만 매출은 잡히는 계정: 값을 하는 키워드를 표시해, 클릭이 비싸다는 이유만으로 입찰가를 내리지 않게 함.
    클릭 1번의 매출(계정 평균 쪽으로 보정) × 마진 이 클릭 1번의 광고비를 넘을 때만. '한 건이라도 팔리면 보호'는 시뮬레이션에서 크게 나빠짐
    (팔려도 손해인 키워드까지 지킴, SIMULATION.md). 마진율을 모르는 계정은 기본 마진율로 어림."""
    kw = [it for it in items if it.level == "keyword"]
    clk = sum(it.clk for it in kw)
    real = lambda it: it.sales * (1 - s.organic / 100) * (1 - s.refund / 100)
    avg = sum(real(it) for it in kw) / clk if clk else 0
    for it in items:
        it.extra.pop("soldKeep", None)
        if not SOLD_KEEP or it.level != "keyword" or it.conv < SOLD_MIN_CONV or it.sales <= 0 or it.cost <= 0 or it.clk <= 0:
            continue
        val = (real(it) + SOLD_PRIOR_CLICKS * avg) / (it.clk + SOLD_PRIOR_CLICKS)
        if val * s.margin_for(it) / 100 >= SOLD_KEEP * it.cost / it.clk:
            it.extra["soldKeep"] = True


def judge_efficiency(items: list[Item], s: Settings) -> None:
    """전환 추적이 없는 계정용. 이익을 알 수 없으므로 '증액·중단'은 내지 않고
    클릭당 비용·클릭률·순위만으로 비싸게 사는 클릭을 찾아 감액을 권합니다."""
    clk = sum(it.clk for it in items)
    imp = sum(it.imp for it in items)
    cost = sum(it.cost for it in items)
    min_clk = min(s.min_clicks, EFF_MIN_CLICKS) if EFF_MIN_CLICKS else s.min_clicks
    # 판단에 쓰는 숫자: 이번 기간, 클릭이 모자라면(실험 칸이 켜졌을 때만) 그 앞 4주를 더함
    kw_cost = sum(it.cost for it in items if it.level == "keyword") or 1
    thin = sum(it.cost for it in items if it.level == "keyword" and it.clk < min_clk) / kw_cost
    pool = EFF_POOL_HISTORY is True or (EFF_POOL_HISTORY == "auto" and thin >= EFF_POOL_SHARE)

    def jv(it):
        c, i, k = it.clk, it.imp, it.cost
        if pool and c < min_clk and it.extra.get("histClk"):
            c, i, k = c + it.extra.get("histClk", 0), i + it.extra.get("histImp", 0), k + it.extra.get("histCost", 0)
        return c, i, k
    J = {id(it): jv(it) for it in items}
    acct_cpc = cost / clk if clk else 0
    acct_ctr = clk / imp if imp else 0
    # 비교 기준: 같은 광고그룹(같은 검색 의도)의 평균. 계정 평균은 싼 브랜드 · 지역 키워드에 끌려 내려가
    # 일반 키워드가 모두 '비싸다'로 보이기 쉬움. 그룹에 판단할 만한 키워드가 3개 · 클릭이 충분히 있을 때만 그룹 기준.
    grp: dict[str, list[Item]] = {}
    for it in items:
        if it.level == "keyword" and it.adgroup_id and J[id(it)][0] >= min_clk:
            grp.setdefault(it.adgroup_id, []).append(it)
    base = {}
    for gid, xs in grp.items():
        gc, gi, gk = sum(J[id(x)][0] for x in xs), sum(J[id(x)][1] for x in xs), sum(J[id(x)][2] for x in xs)
        if len(xs) >= 3 and gc >= min_clk * 3:
            base[gid] = (gk / gc if gc else 0, gc / gi if gi else 0)
    # 실험: 클릭 모자란 키워드 묶음 (광고그룹마다)
    pooled_down: set[int] = set()
    if EFF_GROUP_POOL:
        thin_by: dict[str, list[Item]] = {}
        for it in items:
            c = J[id(it)][0]
            if it.level == "keyword" and it.adgroup_id and it.cost > 0 and EFF_GROUP_POOL <= c < min_clk:
                thin_by.setdefault(it.adgroup_id, []).append(it)
        for gid, xs in thin_by.items():
            pc, pi, pk = sum(J[id(x)][0] for x in xs), sum(J[id(x)][1] for x in xs), sum(J[id(x)][2] for x in xs)
            a_cpc, a_ctr = base.get(gid, (acct_cpc, acct_ctr))
            if len(xs) >= 2 and pc >= min_clk and a_cpc and pk / pc > a_cpc * EFF_DOWN_CPC and pi and pc / pi < a_ctr:
                pooled_down |= {id(x) for x in xs}
    fit = ctr_curve(items) if EFF_CTR_RANKADJ else None
    mark_sold(items, s)
    why = eff_note(items) + " 클릭 값과 클릭률로만 판단"
    for it in items:
        avg_cpc, avg_ctr = base.get(it.adgroup_id, (acct_cpc, acct_ctr))
        jc, ji, jk = J[id(it)]
        cpc = jk / jc if jc else 0
        ctr = jc / ji if ji else 0
        if fit and it.rank and ji:
            # 순위를 감안: 클릭률 대신 '그 순위의 보통 클릭률 대비 몇 배'로, 평균은 1
            ctr, avg_ctr = ctr / (fit[0] * max(1.0, it.rank) ** -fit[1]), 1.0
        it.real = it.gross = it.profit = 0
        it.real_roas = 0
        it.be = 1 / (s.margin / 100)
        notes = []
        it.extra.pop("bidOnly", None)
        thin_down = bool(EFF_DOWN_MIN_CLICKS) and it.cost > 0 and EFF_DOWN_MIN_CLICKS <= jc < min_clk
        if thin_down and avg_cpc and cpc > avg_cpc * EFF_DOWN_CPC and ctr < avg_ctr:
            it.verdict = "감액"
            notes.append(f"클릭 {jc:.0f}번뿐이지만 클릭당 {round(cpc):,}원 (평균 {round(avg_cpc):,}원)인데 클릭률은 평균보다 낮음")
        elif id(it) in pooled_down:
            it.verdict = "감액"
            notes.append("하나씩은 클릭이 적어, 같은 광고그룹의 비슷한 키워드와 묶어 보니 클릭 값은 비싼데 덜 눌림")
        elif it.cost <= 0 or jc < min_clk:
            it.verdict = "판단 보류"
        elif avg_cpc and cpc > avg_cpc * EFF_DOWN_CPC and ctr < avg_ctr:
            it.verdict = "감액"
            notes.append(f"클릭당 {round(cpc):,}원 ({'같은 그룹' if it.adgroup_id in base else '계정'} 평균 {round(avg_cpc):,}원)인데 클릭률은 평균보다 낮음")
        elif it.level == "keyword" and it.rank and it.rank <= EFF_TOP_RANK and avg_cpc and cpc > avg_cpc:
            it.verdict = "감액"
            it.extra["bidOnly"] = True      # 나쁜 키워드가 아니라 자리만 비쌈: 홈페이지가 시험 키워드를 끄지 않고 입찰가만 낮추게
            notes.append(f"평균 {it.rank:.1f}위 유지 비용이 큼 → 2~3위로 낮춰도 됨")
        elif EFF_UP and it.level == "keyword" and avg_ctr and ctr >= avg_ctr * EFF_UP_CTR and cpc <= avg_cpc \
                and (not it.rank or it.rank > 2):
            # 클릭률이 평균의 1.5배 넘고 클릭당 비용은 평균 이하 · 아직 1~2위가 아님 → 더 위로 (홈페이지는 같은 날 줄인 만큼만 늘림)
            it.verdict = "증액"
            notes.append(f"클릭률이 평균의 {ctr / avg_ctr:.1f}배인데 클릭당 비용은 평균 이하, 더 위에 보이면 같은 돈으로 클릭이 늘어날 키워드")
        else:
            it.verdict = "유지"
            if avg_ctr and ctr >= avg_ctr * 1.5 and cpc <= avg_cpc:
                notes.append("클릭 효율 좋음")
        if it.verdict == "감액" and it.extra.get("soldKeep"):
            it.verdict = "유지"
            notes = [f"클릭은 비싸지만 실제로 팔린 키워드(전환 {it.conv:g}건)라 입찰가를 내리지 않음"]
        notes.append(why)
        it.note = " · ".join(notes)
        it.action = s.action_text(it.verdict)


NO_RAISE_ON_LOSS = True   # 이번 기간 실제로 손해인 키워드는 보정값이 좋아도 올리지 않음, 시뮬레이션에서 이익이 조금 줄어도(아래 기록) 실제 광고비 안전을 우선. 예전 실험: 이번 기간 손해면 보정값이 좋아도 증액 안 함, 새 시장에서 이익 −4%/−12% 라 끔 (SIMULATION.md)
HISTORY_WEIGHT = 0.5        # 앞 기간 자료를 이만큼만 믿음 (오래된 자료라)
ZERO_SALES_EVIDENCE = 3.0   # 매출 0 으로 '끄기'를 말하려면 평소 구매율로 기대 구매가 이만큼은 돼야 함


EXPLORE_MIN_CLICKS = 0   # 실험 중: 클릭 이만큼~판단 기준 사이 키워드도 보정 성적이 좋으면 조금 올려 봄 (0 = 끔)
EXPLORE_RATIO = 1.0      # … 보정 ROAS 가 증액 기준의 이 배수 이상일 때
INTENT_PRIOR = False   # 실험 중: 이익 판단의 보정 기준을 '같은 광고그룹' 대신 '검색 의도 점수가 비슷한 키워드'부터 (AI 점수가 있을 때)
INTENT_HOOK = None     # 시뮬레이션 전용: 판단 직전에 키워드마다 의도 점수를 넣음


def intent_band(sc) -> int | None:
    if sc is None:
        return None
    return 0 if sc < 40 else 1 if sc < 70 else 2


def shrink_and_judge(items: list[Item], s: Settings) -> None:
    """통계 보정(경험적 베이즈): 클릭 1번당 인정 매출을 같은 광고그룹(부족하면 캠페인·계정) 평균 쪽으로
    클릭 수에 비례해 당깁니다. 클릭 40번이면 반반, 400번이면 거의 내 숫자.
    판정은 보정된 ROAS 로, 이익(실제 돈)은 보정하지 않은 숫자로 보여줍니다."""
    k = s.prior_clicks

    def pool(key):
        acc: dict[str, list[float]] = {}
        for it in items:
            a = acc.setdefault(key(it), [0.0, 0.0, 0.0])
            a[0] += it.real
            a[1] += it.clk
            a[2] += it.conv
        return acc
    by_group, by_camp = pool(lambda i: (i.campaign, i.adgroup)), pool(lambda i: i.campaign)
    use_band = INTENT_PRIOR and sum(1 for i in items if i.extra.get("intent") is not None) >= 5
    by_band = pool(lambda i: intent_band(i.extra.get("intent"))) if use_band else {}
    by_group_band = pool(lambda i: (i.campaign, i.adgroup, intent_band(i.extra.get("intent")))) if use_band else {}
    acct_real, acct_clk, acct_conv = sum(i.real for i in items), sum(i.clk for i in items), sum(i.conv for i in items)
    for it in items:
        if it.cost <= 0 or it.clk <= 0:
            continue
        b = intent_band(it.extra.get("intent")) if use_band else None
        chain = ([by_group_band[(it.campaign, it.adgroup, b)], by_band[b]] if b is not None else []) \
            + [by_group[(it.campaign, it.adgroup)], by_camp[it.campaign], (acct_real, acct_clk, acct_conv)]
        for real, clk, conv in chain:
            if clk >= 2 * k:
                prior, prior_cvr = real / clk, (conv / clk if conv > 0 else None)   # 구매 건수가 없는 데이터면 모름
                break
        else:
            prior = acct_real / acct_clk if acct_clk else 0
            prior_cvr = acct_conv / acct_clk if acct_clk and acct_conv > 0 else None
        # 바로 앞 기간의 클릭·매출도 반쯤 보탬 (collect.soft_history), 클릭당 매출은 입찰가와 거의 무관
        h_clk = it.extra.get("histClk", 0) * HISTORY_WEIGHT
        h_real = it.extra.get("histSales", 0) * (1 - s.organic / 100) * (1 - s.refund / 100) * HISTORY_WEIGHT
        v_hat = (it.real + h_real + k * prior) / (it.clk + h_clk + k)
        raw = it.real_roas
        it.extra["rawRoas"] = round(raw, 3)
        it.real_roas = v_hat * it.clk / it.cost
        before = it.verdict
        verdict = judge(it, s)
        rescue_note = ""
        if verdict == "중단 검토" and it.real <= 0 and h_real > 0:
            # 이번 기간엔 매출 0 이지만 앞 기간엔 팔렸음 → '매출 0 = 끄기' 대신 보정한 ROAS 로 판단
            # 단, 매출이 갑자기 0 이 된 건 품절 · 랜딩 고장 같은 이상일 수 있어 올리지는 않음 (최대 '유지')
            ratio = it.real_roas / it.be if it.be else 0
            verdict = "유지" if ratio >= 1 else "감액" if ratio >= s.down_ratio else "중단 검토"
            if ratio >= 1:
                rescue_note = "이번 기간 매출 0, 앞 기간엔 팔렸으니 품절 · 랜딩 페이지 · 전환 추적을 먼저 확인"
        extra = [rescue_note] if rescue_note else []
        # 클릭 1번이 벌어오는 이익(보정값). 이게 최소 입찰가로도 남는 수준이면 '끄기'보다 '입찰가 낮추기'가 낫다.
        vpc = v_hat * s.margin_for(it) / 100
        it.extra["vpc"] = vpc
        # 매출 0 이 '우연'일 수 있는지: 평소 구매율이면 지금 클릭 수에서 구매가 몇 건 났어야 하나.
        # 판정은 바꾸지 않음, 시뮬레이션(시장 2종 × 30개)에서 이런 키워드를 '감액'으로 돌리면 이익이 약 1.8% 줄었음
        # (매출 0 키워드를 일찍 끄는 쪽이 평균적으로 이득). 대신 근거가 약하다는 걸 정직하게 적음.
        expected = it.clk * prior_cvr if prior_cvr is not None else None
        if verdict == "중단 검토" and it.real <= 0 and expected is not None and expected < ZERO_SALES_EVIDENCE:
            extra.append(f"평소 구매율이면 클릭 {round(it.clk):,}번에 {expected:.1f}건이 나는 정도라 구매 0 이 우연일 수도 있음"
                         ", 끄기 전 1주 더 지켜보거나 입찰가를 먼저 낮춰도 됨")
        if verdict == "중단 검토" and it.level == "keyword" and vpc >= MIN_WORKABLE_CPC:
            verdict = "감액"
            extra.append(f"끄기보다 입찰가를 낮추는 게 나음 (클릭당 남길 수 있는 돈 약 {round(vpc):,}원)")
        if verdict == "중단 검토" and not s.margin_confirmed and (it.real > 0 or h_real > 0):
            verdict = "감액"
            extra.append("마진율 확인 전이라 끄지 않고 입찰가만 낮춤 (팔리는 키워드)")
        if NO_RAISE_ON_LOSS and verdict == "증액" and it.profit < 0:
            verdict = "유지"
            extra.append("보정하면 좋아 보이지만 이번 기간 실제로는 손해, 올리지 않고 지켜봄")
        if (EXPLORE_MIN_CLICKS and verdict == "유지" and it.level == "keyword" and EXPLORE_MIN_CLICKS <= it.clk < s.min_clicks
                and it.profit > 0 and it.be and it.real_roas / it.be >= s.up_line * EXPLORE_RATIO):
            verdict = "증액"
            extra.append("클릭이 아직 적지만 보정하면 잘 팔리는 쪽, 조금 올려 자료를 빨리 모음")
        if before != verdict and abs(it.real_roas - raw) > 0.05:
            extra.append(f"표본 보정 (실측 {pct(raw)} → 보정 {pct(it.real_roas)})")
        set_verdict(it, verdict, s, *extra)


DRY_CLICKS = 20


def dry_keywords(items: list[Item]) -> tuple[list[Item], float]:
    """클릭은 꽤 받았는데 한 건도 안 팔린 키워드(광고비 큰 순)와, 평소 구매율이면 그중 가장 큰 것이 팔렸어야 할 건수."""
    kws = [it for it in items if it.level == "keyword"]
    cvr = sum(it.conv for it in kws) / max(1, sum(it.clk for it in kws))
    dry = sorted((it for it in kws if it.clk >= DRY_CLICKS and it.conv <= 0), key=lambda it: -it.cost)
    return dry, max((it.clk * cvr for it in dry), default=0.0)


def _memo(fn, *a) -> str:
    """점검 메모용 글. 판단에 쓰지 않으므로 틀려도 판정을 멈추지 않고, 틀렸다는 것만 적음."""
    try:
        return fn(*a)
    except Exception as e:  # noqa: BLE001
        return f"만들기 실패: {type(e).__name__}"


def held_profile(items: list[Item]) -> str:
    """'판단 보류'가 왜 많은지 한 줄로 (공개 실행 기록용: 개수와 비율만, 이름 · 금액 없음).
    클릭 구간마다 키워드 수(광고비 비율), 앞 4주를 합치면 · 광고그룹으로 묶으면 판단할 수 있는 몫."""
    kws = [it for it in items if it.level == "keyword"]
    cost = sum(it.cost for it in kws)
    if not kws or cost <= 0:
        return "광고비를 쓴 키워드 없음"

    def part(xs):
        return f"{len(xs)}개({sum(x.cost for x in xs) / cost * 100:.0f}%)"
    bands = [("클릭 0", 0, 1), ("1~4", 1, 5), ("5~9", 5, 10), ("10~19", 10, 20), ("20~29", 20, 30), ("30+", 30, float("inf"))]
    both = [it for it in kws if it.clk + (it.extra.get("histClk") or 0) >= 30]
    groups: dict[str, list[Item]] = {}
    for it in kws:
        groups.setdefault(it.adgroup_id, []).append(it)
    big = [xs for xs in groups.values() if sum(x.clk for x in xs) >= 30]
    sold = [it for it in kws if it.conv > 0]
    dry, dry_exp = dry_keywords(kws)
    return (" · ".join(f"{n} {part([it for it in kws if lo <= it.clk < hi])}" for n, lo, hi in bands)
            + f" | 8주 합치면 30+ {part(both)} | 클릭 30+ 광고그룹 {len(big)}/{len(groups)}곳({sum(x.cost for xs in big for x in xs) / cost * 100:.0f}%)"
            + f" | 팔린 키워드 {part(sold)} | 클릭 20+ 인데 0건 {part(dry)}, 평소라면 최대 {dry_exp:.1f}건"
            + f" (판정 {' '.join(sorted(it.verdict or '-' for it in dry))})")


def _mid(xs: list[float]) -> float:
    xs = sorted(xs)
    return xs[len(xs) // 2] if xs else 0.0


def public_text(msg: str) -> str:
    """누구나 볼 수 있는 실행 기록용: 고객의 성과를 알 수 있는 숫자(% · 원 · 배 · 순위 · 며칠치 · 클릭 · 노출 · 전환 수)를 # 로 가림.
    개수(업체 · 키워드 · 문구 몇 개)와 걸린 시간은 그대로. 필요한 숫자는 운영사 콘솔에서 봄 (12-26, 사람이 조심하는 대신 코드가 막음)."""
    import re
    num = r"[-+]?[0-9][0-9,]*(?:\.[0-9]+)?"
    msg = re.sub(num + r"(?=\s*(?:%|원|만\s*원|배(?![가-힣])|위(?![가-힣])|일치))", "#", str(msg))
    return re.sub(r"((?:노출|클릭률?|전환|광고비|매출|ROAS|CPC)\s*)" + num + r"(?!\s*(?:개|곳|초|분|주))", r"\1#", msg)


def exposure_profile(items: list[dict]) -> str:
    """노출은 되는데 클릭이 0번인 키워드가 왜 그런지 (순위가 낮아서인지, 노출 자체가 적어서인지). 개수 · 비율만."""
    kws = [x for x in items if isinstance(x, dict) and x.get("level") == "keyword"]
    imp = sum(x.get("imp") or 0 for x in kws) or 1
    zero = [x for x in kws if not x.get("clk")]
    if not zero:
        return "클릭 0번 키워드 없음"
    bands = [("1~9", 1, 10), ("10~49", 10, 50), ("50~199", 50, 200), ("200+", 200, float("inf"))]
    ranks = [x.get("rank") or 0 for x in zero if x.get("rank")]
    hit = [x.get("rank") or 0 for x in kws if x.get("clk") and x.get("rank")]
    return (f"클릭 0번 {len(zero)}개 = 노출의 {sum(x.get('imp') or 0 for x in zero) / imp * 100:.0f}% · 노출 "
            + " · ".join(f"{n} {sum(1 for x in zero if lo <= (x.get('imp') or 0) < hi)}개" for n, lo, hi in bands)
            + f" · 평균 순위 중간값 {_mid(ranks):.1f}위 (클릭 난 키워드 {_mid(hit):.1f}위) · 6위 밖 {sum(1 for r in ranks if r > 6)}개")


def spend_profile(rep: dict) -> str:
    """광고비가 어떤 종류의 광고에 나가고, 자동 운영이 그중 얼마를 다루는지 (비율 · 개수만).
    12-22: 자동 운영은 키워드만 다루는데 쇼핑 상품에 얼마가 나가는지 어디에도 보이지 않았음."""
    items = [x for x in rep.get("items") or [] if isinstance(x, dict)]
    prods = [x for x in rep.get("shoppingProducts") or [] if isinstance(x, dict)]
    tot = float((rep.get("totals") or {}).get("cost") or 0)
    if tot <= 0:
        return "광고비 없음"
    def part(name, xs):
        v: dict[str, int] = {}
        for x in xs:
            v[x.get("verdict") or "?"] = v.get(x.get("verdict") or "?", 0) + 1
        sales = sum(x.get("sales") or 0 for x in xs)
        cost = sum(x.get("cost") or 0 for x in xs)
        return (f"{name} {len(xs)}개 {cost / tot * 100:.0f}% (매출의 {sales / all_sales * 100:.0f}% · 클릭 30+ {sum(1 for x in xs if (x.get('clk') or 0) >= 30)}개 · "
                + " ".join(f"{k} {n}" for k, n in sorted(v.items(), key=lambda t: -t[1])) + ")")
    all_sales = float((rep.get("totals") or {}).get("sales") or 0) or 1.0
    kw = [x for x in items if str(x.get("id", "")).startswith("nkw-")]
    other = [x for x in items if x not in kw]
    return " · ".join(part(n, xs) for n, xs in (("키워드", kw), ("광고그룹", other), ("쇼핑 상품", prods)) if xs) or "항목 없음"


def trial_profile(actions: list[dict], customer_id: str, items: list[dict], today: str, days: int = 28) -> str:
    """자동 운영이 시험 등록한 새 키워드의 성적 (개수 · 비율만). actions: 홈페이지 조치 목록, itemId 는 'pos:광고그룹|검색어'."""
    import datetime as dt
    mine = {}
    for a in actions:
        if str(a.get("customerId")) == str(customer_id) and a.get("action") == "add_keyword" and a.get("applied"):
            gid, _, term = str(a.get("itemId") or "").removeprefix("pos:").partition("|")
            mine[(gid, term.replace(" ", "").lower())] = str(a.get("doneAt") or "")[:10]
    if not mine:
        return "시험 등록한 새 키워드 없음"
    by = {(str(x.get("adgroupId")), str(x.get("name", "")).replace(" ", "").lower()): x
          for x in items if isinstance(x, dict) and x.get("level") == "keyword"}
    cost = sum(x.get("cost") or 0 for x in by.values()) or 1
    got = [by[k] for k in mine if k in by]
    # 등록한 뒤의 날수로 나눔: 28일로 나누면 갓 넣은 키워드가 돈을 거의 안 쓰는 것처럼 보임 (12-25, 1% 로 보였는데 실제 하루 11%)
    live = lambda d: max(1, min(days, (dt.date.fromisoformat(today) - dt.date.fromisoformat(d)).days - 1)) if d else days
    perday = sum((by[k].get("cost") or 0) / live(d) for k, d in mine.items() if k in by)
    old = [k for k, d in mine.items() if d and (dt.date.fromisoformat(today) - dt.date.fromisoformat(d)).days >= 21]
    return (f"등록 {len(mine)}개 (3주 지남 {len(old)}개) · 노출됨 {len(got)}개 · 클릭 남 {sum(1 for x in got if x.get('clk'))}개 · "
            f"팔림 {sum(1 for x in got if x.get('conv'))}개 · 켜져 있던 날 기준 하루 광고비의 {perday / (cost / days) * 100:.0f}% · "
            f"평균 순위 중간값 {_mid([x['rank'] for x in got if x.get('rank')]):.1f}위")


def verdict_summary(items: list[Item], s: Settings, mode: str) -> dict:
    """판정별 합계·손해 중인 광고비·아낄 수 있는 돈. 판정이 나중에 바뀌면(입찰가 최적화 등) 다시 부름."""
    by_verdict = {v: {"count": 0, "cost": 0.0, "profit": 0.0} for v in VERDICT_ORDER}
    for it in items:
        b = by_verdict[it.verdict]
        b["count"] += 1
        b["cost"] += it.cost
        b["profit"] += it.profit
    loss_cost = 0 if mode in ("efficiency", "leads") else sum(it.cost for it in items if it.profit < 0)
    saving = by_verdict["중단 검토"]["cost"] + by_verdict["감액"]["cost"] * s.step
    return {"byVerdict": {k: {"count": v["count"], "cost": round(v["cost"]), "profit": round(v["profit"])}
                          for k, v in by_verdict.items()},
            "lossCost": round(loss_cost), "saving": round(saving)}


# 채택(시뮬레이션, 2026-12-20): 키워드가 잘게 흩어진 계정은 클릭 20번부터 판단. 클릭 30번 기준이면 키워드 대부분이
# 몇 달째 '판단 보류'라 돈 새는 키워드를 못 줄이고 잘 팔리는 키워드를 못 올림. 정답 대비(그대로 두기보다 늘린 이익):
# 흩어진 계정 87→89% · 88→90%, 중간 계정 90→91% · 91→92% (새 시드 64개, 95% 범위 모두 +), 일반 계정 그대로.
# 모든 계정을 20번으로 낮추면 일반 계정(시장 1)이 −24만이라 흩어진 계정에만 (SIMULATION.md)
# 홈페이지(ads.js)의 기준선 조건과 같은 값: BASELINE_MIN_DAYS 14 · BASELINE_MIN_COST 100,000 · BASELINE_MIN_CONV 5 · ROAS 100~1500%
SITE_BASELINE_MIN_COST, SITE_BASELINE_MIN_CONV = 100_000, 5


def baseline_possible(items: list[Item], s: Settings) -> bool:
    """이 기간 숫자로 홈페이지가 '시작 전 매출 효율' 기준선을 잡을 수 있나 (판단 기간은 28일이라 기간 조건은 늘 맞음)."""
    cost = sum(it.cost for it in items)
    conv = sum(it.conv for it in items)
    real = sum(it.sales for it in items) * (1 - s.organic / 100) * (1 - s.refund / 100)
    return (cost >= SITE_BASELINE_MIN_COST and conv >= SITE_BASELINE_MIN_CONV
            and BASELINE_MIN <= real / cost * 100 <= BASELINE_MAX)


LONGTAIL_MIN_CLICKS = 20
LONGTAIL_THIN_SHARE = 0.1    # 광고비의 10% 넘게가 '클릭 30번이 안 되는 키워드'에서 나가는 계정


def longtail_settings(items: list[Item], s: Settings, mode: str) -> Settings:
    """클릭이 적은 키워드가 광고비 대부분을 쓰는 계정이면 판단 최소 클릭을 낮춘 설정 (사장님이 바꾼 값은 그대로)."""
    if not LONGTAIL_MIN_CLICKS or mode != "profit" or s.min_clicks != Settings().min_clicks:
        return s
    cost = sum(it.cost for it in items if it.level == "keyword")
    thin = sum(it.cost for it in items if it.level == "keyword" and it.clk < s.min_clicks)
    if not cost or thin / cost <= LONGTAIL_THIN_SHARE:
        return s
    import dataclasses
    for it in items:
        it.extra["longTail"] = True
    return dataclasses.replace(s, min_clicks=LONGTAIL_MIN_CLICKS)


def analyze(items: list[Item], s: Settings) -> dict:
    """여러 줄을 판정하고 합계·판정별 요약을 만듭니다.
    계정에 전환 기록이 전혀 없으면 '효율 모드'(mode=efficiency)로 판단합니다."""
    tot = Totals()
    # 이익으로 판단하려면 '매출 금액'이 있어야 함. 전환 건수만 있고 금액이 0이면(금액 없는 전환 스크립트 · 네이버가 금액 칸을 안 줌)
    # 모든 키워드의 매출이 0 → 클릭 30번 넘는 키워드가 전부 '중단 검토'가 되어 자동 운영이 계정을 통째로 끌 수 있었음 → 효율 기준으로
    mode = "profit" if any(it.sales > 0 for it in items) else "efficiency"     # 항목이 없으면(광고 데이터 없음) 이익을 말할 근거도 없음
    # 전환 금액이 '자리 채우기' 값(1원 · 1,000원)으로 잡히는 계정, 병원 · 상담형에서 흔함. 이걸로 이익을 계산하면
    # 거의 모든 키워드가 손익분기 아래가 되어 '중단 검토'가 쏟아짐 → 효율 기준으로
    t_sales, t_conv = sum(it.sales for it in items), sum(it.conv for it in items)
    # 전환이 막 잡히기 시작한 계정(한 고객 12-19: 키워드 264개에 전환 몇 건): 몇 건으로 이익을 판단하면 팔린 적 없는 키워드가
    # '중단 검토'로 쏟아지고, 기준선도 없어 자동 운영이 통째로 멈췄음. 전환이 PROFIT_MIN_CONV 건은 쌓일 때까지 효율 기준으로
    n_kw = sum(1 for it in items if it.level == "keyword" and it.clk > 0)
    if mode == "profit" and t_conv < PROFIT_MIN_CONV and n_kw >= PROFIT_MIN_KEYWORDS:
        mode = "efficiency"
        for it in items:
            it.extra["fewConv"] = True
    # 마진율도 매출 기준선도 없는 계정(사장님이 '마진율을 몰라요'를 고름): 이익 판단은 '시작 전 매출 효율'을 손익분기 대신 쓰는데,
    # 매출이 광고비보다 적으면(ROAS 100% 미만, 전환이 막 잡히기 시작한 계정) 그 기준선을 잡을 수 없음. 12-21 한 고객: 전환 5건을 넘어
    # 이익 기준으로 넘어갔지만 기준선이 없어 자동 운영의 입찰가 · 예산 · 새 키워드가 멈춤 → 기준선을 잡을 만큼 팔릴 때까지 효율 기준으로
    # 홈페이지가 기준선을 잡는 조건(ads.js baselineFromReport)과 똑같이 봄, 두 쪽 조건이 어긋나면 한쪽은 '이익으로 판단', 다른 쪽은
    # '기준선이 없어 쉼'이 되어 자동 운영이 멈춤 (12-21 원인). 조건을 바꾸면 BaselineContractTest · ads.js 를 함께 고칠 것
    if mode == "profit" and not s.margin_confirmed and not s.baseline_roas and not baseline_possible(items, s):
            mode = "efficiency"
            for it in items:
                it.extra["noBaseline"] = True
    if mode == "profit" and t_conv >= 3 and t_sales / t_conv < PLACEHOLDER_ORDER_VALUE:
        mode = "efficiency"
        for it in items:
            it.extra["placeholderValue"] = True
    if INTENT_HOOK:
        INTENT_HOOK(items)
    s = longtail_settings(items, s, mode)
    for it in items:
        evaluate(it, s)
    if mode == "efficiency":
        judge_efficiency(items, s)
    else:
        shrink_and_judge(items, s)
    for it in items:
        tot.add(it)
    items.sort(key=lambda it: it.cost, reverse=True)
    return {
        "mode": mode,
        **({"effReason": eff_reason(items)} if mode == "efficiency" else {}),
        "heldProfile": _memo(held_profile, items),
        "totals": tot.to_dict(),
        **verdict_summary(items, s, mode),
        "breakEvenRoas": round(1 / (s.margin / 100), 3),
        "items": items,
    }


MAX_STEP = 0.3      # 입찰가를 한 번에 바꾸는 최대 폭 (홈페이지 자동 운영의 ±30% 와 같게)


def bid_in_range(bid: float, factor: float) -> float:
    """지금 입찰가 × factor 를 10원 단위로. 반올림해도 ±30% 와 최소 70원을 넘지 않음
    (예: 90원 × 1.3 = 117 → 120 은 +33% 라 110 으로)."""
    import math
    lo = max(70, math.ceil(bid * (1 - MAX_STEP) / 10) * 10)
    hi = max(lo, math.floor(bid * (1 + MAX_STEP) / 10) * 10)
    return float(min(hi, max(lo, round(bid * factor / 10) * 10)))


def won(n: float) -> str:
    return f"{round(n):,}원"


def pct(n: float) -> str:
    return f"{round(n * 100):,}%"


def off_keyword_line(result: dict) -> list[str]:
    """광고비 중 등록한 키워드 밖에서 나간 몫 (키워드 표의 합과 광고비가 다른 까닭)."""
    off, cost = result.get("offKeyword") or {}, (result.get("totals") or {}).get("cost") or 0
    if not cost or (off.get("cost") or 0) < cost * 0.1:
        return []
    return [f"이 중 {won(off['cost'])}({pct(off['cost'] / cost)})은 지금 켜 둔 키워드가 아니라, 네이버가 비슷한 말까지 넓혀 보여 준 '확장 검색'이나 지금은 꺼진 키워드 · 광고그룹에서 나갔습니다."]


def now_lines(alerts: list[dict], weekly: dict | None, lines: list[str], days: int = 0,
              rest: dict | None = None, holiday: str = "") -> list[str]:
    """요약 맨 앞에 '지금 어떤 상태인지'. 멈춘 광고는 멈췄다고 먼저 말하고, 나가는 광고는 지난 7일과 견줌 (예전엔 멈춘 광고의 요약에 멈췄다는 말이 없었음)."""
    if days and lines and lines[0].startswith("광고비 "):
        lines = [f"최근 {days}일 {lines[0]}", *lines[1:]]
    halt = next((a for a in alerts or [] if a.get("type") == "stopped" or a.get("stoppedDays")), None)
    if halt:
        keep = [x for x in lines if not x.startswith(("입찰가를 낮출", "끄기를 검토할", "광고비를 늘릴"))]      # 멈춘 광고의 입찰가는 지금 바꿔도 달라질 게 없음
        return [f"{halt['title']}. {halt['detail']}", *(["아래 숫자는 멈추기 전에 나간 광고 기준입니다."] if keep else []), *keep]
    low = next((a for a in alerts or [] if a.get("type") == "balance"), None)
    if low:                                     # 며칠 안에 멈출 광고면 숫자보다 충전이 먼저
        return [f"{low['title']}. " + str(low["detail"]).split(" 가장 많이 변한")[0], *now_lines([], weekly, lines, 0, None, holiday)]
    if rest:
        return [f"{rest['why']}이라 지금은 광고가 {rest['days']}일째 쉬는 중입니다. 쉬는 날이 끝나고 다시 나가면 따로 하실 일은 없습니다.", *lines]
    now, prev = (weekly or {}).get("this") or {}, (weekly or {}).get("prev") or {}
    c1, c0, k1, k0 = now.get("cost") or 0, prev.get("cost") or 0, now.get("clk") or 0, prev.get("clk") or 0
    if k0 < 20 or c0 <= 0:
        return lines
    def diff(a, b, end):
        d = (a - b) / b
        return f"비슷{'하고' if end == '고' else '합니다'}" if abs(d) < 0.1 else f"{abs(d):.0%} {'늘었' if d > 0 else '줄었'}{end}"
    line = (f"최근 7일 클릭은 {k1:,}회로 그 전 7일({k0:,}회)" + ("과 " if abs(k1 - k0) / k0 < 0.1 else "보다 ") + diff(k1, k0, "고")
            + f", 광고비는 {won(c1)}으로 {diff(c1, c0, '습니다')}."
            + (f" 최근 7일에 공휴일({holiday})이 끼어 있어 평소보다 적을 수 있습니다." if holiday and (k1 < k0 * 0.9 or c1 < c0 * 0.9) else ""))
    at = 2 if len(lines) > 1 and lines[1].startswith("이 중 ") else 1
    return [*lines[:at], line, *lines[at:]]


def rule_summary(result: dict, s: Settings, label: str = "항목") -> list[str]:
    lines = _rule_summary(result, s, label)
    return [*lines[:1], *off_keyword_line(result), *lines[1:]]


def _rule_summary(result: dict, s: Settings, label: str = "항목") -> list[str]:
    """AI 를 쓸 수 없을 때도 보낼 수 있는 기본 요약 문장."""
    t = result["totals"]
    items: list[Item] = result["items"]
    if not t["cost"] and not t["clk"]:
        return ["분석 기간에 나간 광고비와 클릭이 없습니다. 광고를 쉬는 중이면 그대로 두셔도 되고, 아니라면 네이버 광고시스템에서 캠페인이 켜져 있는지 확인해 주세요."]
    if result.get("mode") == "efficiency":
        lines = [f"광고비 {won(t['cost'])}, 클릭 {t['clk']:,}회 (클릭당 {won(t['cost'] / t['clk'] if t['clk'] else 0)}).",
                 f"전환 {t['conv']:g}건 · 매출 {won(t['sales'])}이 잡혔지만 {eff_why(result)} 이익 대신 클릭 효율로 판단했습니다. "
                 "광고비보다 값을 하는 키워드는 클릭이 비싸도 입찰가를 내리지 않습니다."] if eff_tracked(result) else [
                 f"광고비 {won(t['cost'])}, 클릭 {t['clk']:,}회 (클릭당 {won(t['cost'] / t['clk'] if t['clk'] else 0)}).",
                 *(["광고가 네이버 플레이스 · 블로그로 바로 연결되어 전화 · 예약 수를 광고에서 셀 수 없습니다. "
                    "스마트플레이스 통계의 전화 · 예약 · 길찾기 수를 함께 보세요."] if (result.get("tracking") or {}).get("status") == "platform" else
                   ["이 계정은 네이버 전환 추적이 설정되어 있지 않아 실제로 남은 돈을 계산할 수 없습니다. "
                    "전환 추적(프리미엄 로그 분석)을 설정하면 키워드별 이익까지 알려드릴 수 있습니다."]),
                 ("그래서" if (result.get("tracking") or {}).get("status") == "platform" else "그 전까지는") + " 클릭당 비용과 클릭률로 '비싸게 사는 클릭'만 찾아드립니다."]
        kw_cost = sum(it.cost for it in items if it.level == "keyword")
        dry, dry_exp = dry_keywords(items)
        share = sum(it.cost for it in dry) / kw_cost if kw_cost else 0
        if eff_tracked(result) and share >= 0.2:
            weak = dry_exp < ZERO_SALES_EVIDENCE
            lines.append(f"광고비의 {pct(share)}를 쓴 키워드 {len(dry)}개({', '.join(it.name for it in dry[:3])})에서 아직 판매가 없습니다. "
                         + (f"평소 구매율이면 많아야 {dry_exp:.1f}건 팔렸을 클릭 수라 우연일 수 있습니다. "
                            "이 검색어로 들어온 손님이 보는 페이지와 가격이 맞는지 먼저 확인해 주세요." if weak else
                            f"평소 구매율이면 {dry_exp:.1f}건은 팔렸어야 할 클릭 수라 입찰가를 낮추거나 끄는 것을 검토해 주세요."))
        down = [it for it in items if it.verdict == "감액"]
        if down:
            lines.append(f"입찰가를 낮출 {label} {len(down)}개 (광고비 {won(sum(i.cost for i in down))}) "
                         f"예) {', '.join(it.name for it in down[:3])}")
        return lines
    ns = result.get("naverShown")
    if ns and abs(ns["sales"] - t["sales"]) > max(1000, t["sales"] * 0.02):
        # 구매만 인정·지연 보정으로 '인정 매출'이 네이버 화면 숫자와 다를 때는 둘 다 보여줌
        lines = [f"광고비 {won(t['cost'])}, 네이버 화면의 전환매출 {won(ns['sales'])} (ROAS {pct(ns['roas'])}) 중 "
                 f"구매로 인정한 매출 {won(t['sales'])} (ROAS {pct(t['roas'])})."]
    else:
        lines = [f"광고비 {won(t['cost'])}, 네이버 표시 전환매출 {won(t['sales'])} (ROAS {pct(t['roas'])})."]
    if s.margin_confirmed:
        lines.append(
            f"마진 {s.margin:g}% 기준 광고로 실제 {'남은' if t['profit'] >= 0 else '손해 본'} 돈은 "
            f"{won(abs(t['profit']))}입니다. (손익분기 ROAS {pct(result['breakEvenRoas'])})"
        )
    elif s.baseline_roas:
        now = t["real"] / t["cost"] * 100 if t.get("cost") else 0
        lines.append(f"마진율 대신 서비스 시작 전 성과(실제 ROAS {s.baseline_roas:,.0f}%)를 기준선으로 판단합니다. "
                     f"지금 실제 ROAS {now:,.0f}%, 기준선보다 {'높습니다' if now >= s.baseline_roas else '낮습니다'}. "
                     "마진율을 알려 주시면 실제로 남는 돈까지 계산합니다.")
    else:
        lines.append("마진율을 아직 받지 않아 실제 이익은 계산 전입니다. 마진율을 넣으면 키워드별 이익까지 계산합니다.")
        held = [it for it in items if it.extra.get("marginHeld")]
        if held:
            lines.append(f"마진율에 따라 결론이 달라지는 {label} {len(held)}개 (광고비 {won(sum(i.cost for i in held))})는 그대로 두었습니다. "
                         f"예) {', '.join(it.name for it in held[:3])}")
    for v, msg in (("중단 검토", "끄기를 검토할"), ("감액", "입찰가를 낮출"), ("증액", "광고비를 늘릴")):
        group = [it for it in items if it.verdict == v]
        if group:
            names = ", ".join(it.name for it in group[:3])
            lines.append(f"{msg} {label} {len(group)}개 (광고비 {won(sum(i.cost for i in group))}) 예) {names}")
    # '아낄 수 있는 돈'은 메일·대시보드가 따로 강조해서 보여주므로 요약에는 넣지 않음 (중복 방지)
    return lines


INTENT_LOW, INTENT_HIGH = 30, 80
# 의도가 약한(30 미만) 키워드는 클릭이 이만큼만 있어도 '판단 보류'를 넘어 감액. 키워드 뜻은 클릭 수와 상관없이 읽히므로.
# 한 고객(키워드 262개 중 259개가 클릭이 모자라 판단 보류)처럼 클릭이 흩어진 계정에서 손을 못 대던 것.
# 시뮬레이션(전환 추적 없는 계정, 키워드 많고 클릭 적은 계정 · 보통 계정 × 관리 안 됨 · 잘 관리됨 × 시장 2 × 40개, AI 점수 잡음 15 · 25 · 35):
#   관리 안 된 클릭 적은 계정 8주 이익 +56만 ~ +79만(모두 95% 범위가 0 위), 새 40개로 다시 +61만 · +69만.
#   잘 관리된 계정 · 보통 계정은 −14만 ~ +11만으로 어느 것도 확실히 나빠지지 않음 (SIMULATION.md)
INTENT_LOW_MIN_CLICKS = 5
INTENT_HIGH_KEEP = 0.5    # 의도가 강한 키워드의 감액은 원래 줄이려던 폭의 이 비율만 (0 이면 감액 취소)


def apply_intent(items: list[Item], scores: dict[str, int], s: Settings) -> dict:
    """전환 추적이 없을 때 AI 검색 의도 점수로 판단을 다듬음 ('가상 전환').
    - 의도가 약한데(30 미만) 클릭이 충분하고 그 그룹 평균만큼 비싸게 사는 키워드 → 감액
    - 의도가 강한(80 이상) 키워드는 클릭 단가가 높다는 이유만으로 감액하지 않음 (손님이 될 사람의 클릭)
    돌려주는 것: 의도가 약한 키워드에 쓴 광고비 비중 등 요약."""
    kw = [it for it in items if it.level == "keyword"]
    total = sum(it.cost for it in kw) or 0
    clk = sum(it.clk for it in kw)
    avg_cpc = total / clk if clk else 0
    low_cost = 0.0
    why = eff_note(items) + " 클릭 값과 검색 의도로 판단"
    for it in kw:
        sc = scores.get(it.name)
        if sc is None:
            continue
        it.extra["intent"] = sc
        if sc < INTENT_LOW:
            low_cost += it.cost
        cpc = it.cost / it.clk if it.clk else 0
        # 의도가 약해도 싸게 사는 클릭이면 그대로, 계정 평균의 80% 이상 값을 치를 때만 감액
        if it.extra.get("soldKeep"):
            continue           # AI 짐작보다 실제 전환이 먼저
        low_ok = it.verdict == "유지" and it.clk >= s.min_clicks
        if it.verdict == "감액" and sc < INTENT_LOW and avg_cpc and cpc >= avg_cpc * 0.8:
            it.extra.pop("bidOnly", None)      # 손님이 될 검색어가 아니면 입찰가만의 문제가 아님
        if INTENT_LOW_MIN_CLICKS and it.verdict == "판단 보류" and it.clk >= INTENT_LOW_MIN_CLICKS:
            low_ok = True
        if low_ok and sc < INTENT_LOW and it.cost > 0 and avg_cpc and cpc >= avg_cpc * 0.8:
            set_verdict(it, "감액", s, "정보만 찾는 검색어로 보여 손님이 될 클릭이 적음 (AI 짐작)", why)
        elif it.verdict == "감액" and sc >= INTENT_HIGH:
            # 예전엔 '유지'로 되돌렸는데, 시뮬레이션(전환 추적 없는 계정 · 2개 시장 × 100개)에서 돈 새는 계정이 그대로 새서 나빠짐.
            # 줄이는 폭을 절반만 남기면 돈 새는 계정 · 잘 관리되던 계정 4곳 모두 지금보다 나음 (AI 점수가 많이 틀려도)
            if it.bid > 0:
                tgt = it.suggested_bid if it.suggested_bid and it.suggested_bid < it.bid else it.bid * 0.8
                nb = max(70, round((it.bid - (it.bid - tgt) * INTENT_HIGH_KEEP) / 10) * 10)
                if nb < it.bid:
                    set_verdict(it, "감액", s, "사거나 찾아올 마음이 큰 검색어라 조금만 낮춤 (AI 짐작)", why)
                    it.suggested_bid = nb
                    it.action = f"입찰가 {round(it.bid):,}원 → {nb:,}원"
                    continue
            set_verdict(it, "유지", s, "사거나 찾아올 마음이 큰 검색어라 비싸도 그대로 둠 (AI 짐작)", why)
    return {"scored": sum(1 for it in kw if "intent" in it.extra), "lowShare": round(low_cost / total, 3) if total else 0,
            "lowCost": round(low_cost)}
