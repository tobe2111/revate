#!/usr/bin/env python3
"""가상 네이버 검색광고 시장에서 우리 추천을 12주 돌려 보는 시뮬레이션.

정답(키워드마다 실제 구매율·객단가·경쟁 강도·회원가입 비율)을 정해 두고, 시스템에는
네이버가 주는 것과 같은 형태의 데이터만 보여 줍니다(전환은 며칠 늦게 잡히고, 회원가입이 섞이고,
클릭이 적으면 운이 큼). 매주 월요일 아침 추천을 '운영사가 전부 승인했다'고 보고 반영합니다.

비교
  A 그대로     , 아무것도 바꾸지 않음
  B 추천 적용   , 지금 시스템 그대로 (구매 전환만·지연 보정·통계 보정·입찰 최적화)
  C 단순 규칙   , 정확도 장치를 뺀 버전 (모든 전환·지연 보정 없음·통계 보정 없음)
  D 정답 최적   , 정답을 아는 사람이 키워드마다 이익이 가장 큰 입찰가로 둔 경우 (이론상 최대)
실행: python naverads/simulate.py [시드 수]
주의: 시장 모형은 가정입니다. 실제 계정 성과를 보장하지 않습니다. 추천 로직이 '이런 상황에서
      제대로 움직이는지'를 확인하는 도구입니다.
"""

from __future__ import annotations

import datetime as dt
import math
import random
import sys
from dataclasses import dataclass, field
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import collect                                   # noqa: E402
from analyze import Settings                     # noqa: E402
from naver_api import NaverAds                   # noqa: E402

LAG_CURVE = (0.55, 0.25, 0.12, 0.08)             # 구매가 클릭한 날로부터 0·1·2·3일 뒤에 잡히는 비율
MARGIN = 0.25
START = dt.date(2026, 9, 7)                      # 월요일
DAYS = 84
WARMUP = 28                                      # 첫 4주는 데이터 쌓기 (평가에서 제외)


MARKET = {"elasticity": 0.8, "visible_ranks": 10,   # 클릭률 ∝ 순위^-탄력, 이 순위 아래면 노출 1/4
          "estimate_noise": 0.15}                    # 네이버 입찰가별 예상치가 입찰가마다 따로 틀리는 정도


@dataclass
class Kw:
    id: str
    name: str
    group: str
    camp: str
    volume: float          # 하루 검색수
    base_ctr: float        # 1위 클릭률
    p_buy: float           # 클릭당 구매 확률
    aov: float             # 객단가
    q_signup: float        # 클릭당 회원가입(구매 아님) 확률
    comp: float            # 1위에 필요한 입찰가
    bid: float
    paused: bool = False
    log: dict = field(default_factory=dict)      # 날짜 → {imp, clk, cost, rank, buys:[(lag, amount)], signups}

    def rank(self, bid: float) -> float:
        r = bid / self.comp
        return 1.0 if r >= 1 else min(15.0, 1 + (1 - r) * 12)

    def ctr(self, bid: float) -> float:
        return self.base_ctr * (1 / self.rank(bid)) ** MARKET["elasticity"]

    def imp_share(self, bid: float) -> float:
        return 1.0 if self.rank(bid) <= MARKET["visible_ranks"] else 0.25

    def cpc(self, bid: float) -> float:
        r = min(1.0, bid / self.comp)
        return bid * (0.7 + 0.2 * r)

    def exp_clicks(self, bid: float) -> float:
        return self.volume * self.imp_share(bid) * self.ctr(bid)

    def exp_profit(self, bid: float) -> float:
        return self.exp_clicks(bid) * (self.p_buy * self.aov * MARGIN - self.cpc(bid))

    def best_bid(self) -> float:
        grid = [b for b in range(70, 6001, 10)]
        b = max(grid, key=self.exp_profit)
        return b if self.exp_profit(b) > 0 else 0          # 0 = 끄는 게 정답


def make_market(rng: random.Random) -> list[Kw]:
    kws = []
    n = 0
    for c in range(3):
        camp = f"cmp-{c}"
        for g in range(ABLATE.get("groups", 3)):    # 실험용: 광고그룹 수를 늘려 큰 계정 흉내
            grp = f"grp-{c}-{g}"
            for _ in range(rng.randint(ABLATE.get("kw_lo", 3), ABLATE.get("kw_hi", 6))):   # 실험용: 키워드가 많은 계정
                n += 1
                kind = rng.random()
                p_buy = rng.uniform(0.005, 0.06)
                q = rng.uniform(0, 0.02) if kind < 0.8 else rng.uniform(0.03, 0.08)   # 20%는 회원가입이 많은 키워드
                kws.append(Kw(
                    id=f"nkw-{n}", name=f"키워드{n}", group=grp, camp=camp,
                    volume=math.exp(rng.uniform(math.log(ABLATE.get("vol_lo", 80)), math.log(ABLATE.get("vol_hi", 6000)))),   # 실험용: 검색이 적은 키워드가 대부분인 계정
                    base_ctr=rng.uniform(0.02, 0.08), p_buy=p_buy, aov=rng.uniform(20000, 90000),
                    q_signup=q, comp=rng.uniform(300, 2500), bid=rng.choice([300, 500, 700, 1000, 1500]),
                ))
    if ABLATE.get("ctr_buy"):           # 실험용: 잘 눌리는 키워드(연관성 높음)가 구매도 잘 되는 시장 (배수 = (1위 클릭률 / 5%)^값)
        for k in kws:
            k.p_buy *= (k.base_ctr / 0.05) ** ABLATE["ctr_buy"]
    if ABLATE.get("devices"):           # 실험용: PC · 모바일을 나눠 흉내 (기기 입찰 가중치 시험)
        for k in kws:
            r = random.Random(hash(k.id) % 100000 + 7)
            ms = r.uniform(0.6, 0.85)
            k.dev = {"M": {"share": ms, "comp": 1.0, "pbuy": 1.0},
                     "P": {"share": 1 - ms, "comp": r.uniform(*ABLATE.get("pc_comp", (0.7, 1.8))),
                           "pbuy": r.uniform(*ABLATE.get("pc_pbuy", (0.6, 2.0)))}}
    return kws


def season_mult(day: dt.date) -> float:
    """실험용 계절 수요: ABLATE["season"] = 진폭 (예 0.4 → 검색량이 ±40% 로 오르내림, 주기 ABLATE["season_days"] 일)."""
    amp = ABLATE.get("season") or 0
    if not amp:
        return 1.0
    per = ABLATE.get("season_days", 56)
    return 1 + amp * math.sin(2 * math.pi * (day - START).days / per)


def _day_intraday(k: Kw, day: dt.date, rng: random.Random, wk: float) -> dict:
    """하루를 24토막으로, 실험용 '돈 새는 날'(spike_p: 키워드-날마다 확률, 엉뚱한 클릭이 3배 몰리고 구매율 1/10)과
    1시간마다 막기(runaway: {"ratio": 3, "cut": 0.3}), 오늘 광고비가 평소 하루치의 ratio 배를 넘고 오늘 잡힌 구매가 0이면 남은 시간 입찰가를 cut 만큼 낮춤."""
    spike = rng.random() < (ABLATE.get("spike_p") or 0)
    rw = ABLATE.get("runaway")
    past = [k.log[d]["cost"] for d in k.log if (day - d).days <= 28]
    avg = sum(past) / len(past) if past else 0
    bid = k.bid
    imp = clk = signups = 0
    cost = 0.0
    buys = []
    cut_done = False
    for h in range(24):
        share = 1 / 24
        im = max(0, int(rng.gauss(k.volume * wk * season_mult(day) * k.imp_share(bid) * share, math.sqrt(k.volume * share) + 0.5)))
        c_rate = k.ctr(bid) * (3 if spike else 1)
        cl = max(0, int(rng.gauss(im * c_rate, math.sqrt(im * c_rate) + 0.5))) if im else 0
        pb = k.p_buy * (0.1 if spike else 1)
        for _ in range(cl):
            if rng.random() < pb:
                lag = rng.choices(range(len(LAG_CURVE)), LAG_CURVE)[0]
                buys.append((lag, max(1000.0, rng.gauss(k.aov, k.aov * 0.3))))
        signups += sum(1 for _ in range(cl) if rng.random() < k.q_signup)
        imp += im; clk += cl; cost += cl * k.cpc(bid)
        if rw and not cut_done and avg > 0 and cost >= avg * rw.get("ratio", 3) and cost >= rw.get("min", 0) \
                and not any(l == 0 for l, _ in buys):
            bid = max(70, bid * (1 - rw.get("cut", 0.3)))
            cut_done = True
    return {"imp": imp, "clk": clk, "cost": cost, "rank": k.rank(k.bid), "buys": buys, "signups": signups}


def simulate_day(kws: list[Kw], day: dt.date, rng: random.Random) -> None:
    wk = 1.15 if day.weekday() < 5 else 0.8
    for k in kws:
        if k.paused:
            k.log[day] = {"imp": 0, "clk": 0, "cost": 0.0, "rank": 0, "buys": [], "signups": 0}
            continue
        if ABLATE.get("spike_p") or ABLATE.get("runaway") or ABLATE.get("season"):
            k.log[day] = _day_intraday(k, day, rng, wk)
            continue
        if ABLATE.get("devices") and getattr(k, "dev", None):
            k.log[day] = _day_devices(k, day, rng, wk)
            continue
        if ABLATE.get("hours"):
            k.log[day] = _day_hours(k, day, rng, wk)
            continue
        imp = int(rng.gauss(k.volume * wk * k.imp_share(k.bid), math.sqrt(k.volume) + 1))
        imp = max(0, imp)
        clk = sum(1 for _ in range(imp) if rng.random() < k.ctr(k.bid)) if imp < 3000 else \
            max(0, int(rng.gauss(imp * k.ctr(k.bid), math.sqrt(imp * k.ctr(k.bid)) + 1)))
        buys = []
        for _ in range(clk):
            if rng.random() < k.p_buy:
                lag = rng.choices(range(len(LAG_CURVE)), LAG_CURVE)[0]
                buys.append((lag, max(1000.0, rng.gauss(k.aov, k.aov * 0.3))))
        signups = sum(1 for _ in range(clk) if rng.random() < k.q_signup)
        k.log[day] = {"imp": imp, "clk": clk, "cost": clk * k.cpc(k.bid), "rank": k.rank(k.bid),
                      "buys": buys, "signups": signups}


GW: dict = {}      # 실험용: 광고그룹 기기 입찰 가중치 {(그룹, 'P'|'M'): %}
HW: dict = {}      # 실험용: 광고그룹 시간대 입찰 가중치 {(그룹, 4시간 묶음 0~5): %}
HP: dict = {}      # 실험용: 계정의 시간대 모양 {"share": [6], "pbuy": [6], "comp": [6]}
HOUR_SHAPE = [0.03, 0.05, 0.22, 0.27, 0.25, 0.18]     # 0~3시 · 4~7시 · … 검색량 몫(대략)


def make_hours(seed: int) -> None:
    """계정마다 시간대 모양: 검색량 몫 · 구매 확률 배수(hr_pbuy) · 1위 입찰가 배수(hr_comp). 키워드마다 ±hr_kw 만큼 따로 흔들림."""
    r = random.Random(seed * 53 + 11)
    sh = [x * r.uniform(0.7, 1.3) for x in HOUR_SHAPE]
    t = sum(sh)
    HP.clear()
    HP.update({"share": [x / t for x in sh], "pbuy": [r.uniform(*ABLATE.get("hr_pbuy", (0.5, 1.5))) for _ in range(6)],
               "comp": [r.uniform(*ABLATE.get("hr_comp", (0.8, 1.25))) for _ in range(6)]})


def _day_hours(k, day, rng, wk) -> dict:
    """4시간 묶음 6개로 하루를 나눔. 묶음마다 검색량 · 경쟁 · 구매 확률이 다르고, 입찰가 × 그 광고그룹의 시간대 가중치로 경쟁."""
    tot = {"imp": 0, "clk": 0, "cost": 0.0, "buys": [], "signups": 0, "hr": {}}
    kr = random.Random(hash(k.id) % 100000 + 13)
    jit = ABLATE.get("hr_kw", 0.2)
    rk = 0.0
    for b in range(6):
        comp = k.comp * HP["comp"][b]
        bid = k.bid * HW.get((k.group, b), 100) / 100
        r = bid / comp
        rank = 1.0 if r >= 1 else min(15.0, 1 + (1 - r) * 12)
        ctr = k.base_ctr * (1 / rank) ** MARKET["elasticity"]
        share = 1.0 if rank <= MARKET["visible_ranks"] else 0.25
        vol = k.volume * HP["share"][b] * wk * season_mult(day)
        imp = max(0, int(rng.gauss(vol * share, math.sqrt(vol) + 0.5)))
        clk = sum(1 for _ in range(imp) if rng.random() < ctr) if imp < 3000 else max(0, int(rng.gauss(imp * ctr, math.sqrt(imp * ctr) + 1)))
        cpc = bid * (0.7 + 0.2 * min(1.0, r))
        pb = k.p_buy * HP["pbuy"][b] * kr.uniform(1 - jit, 1 + jit)
        bb = []
        for _ in range(clk):
            if rng.random() < pb:
                lag = rng.choices(range(len(LAG_CURVE)), LAG_CURVE)[0]
                bb.append((lag, max(1000.0, rng.gauss(k.aov, k.aov * 0.3))))
        tot["buys"] += bb
        tot["signups"] += sum(1 for _ in range(clk) if rng.random() < k.q_signup)
        tot["imp"] += imp; tot["clk"] += clk; tot["cost"] += clk * cpc; rk += rank * imp
        tot["hr"][b] = {"imp": imp, "clk": clk, "cost": clk * cpc, "buys": bb}
    tot["rank"] = rk / tot["imp"] if tot["imp"] else 0
    return tot


def _day_devices(k, day, rng, wk) -> dict:
    """기기마다 검색량 몫 · 1위 입찰가(경쟁) · 구매 확률이 다름, 입찰가 × 그 광고그룹의 기기 가중치로 경쟁."""
    tot = {"imp": 0, "clk": 0, "cost": 0.0, "buys": [], "signups": 0, "dev": {}}
    rk = 0.0
    for d, p in k.dev.items():
        comp = k.comp * p["comp"]
        bid = k.bid * GW.get((k.group, d), 100) / 100
        r = bid / comp
        rank = 1.0 if r >= 1 else min(15.0, 1 + (1 - r) * 12)
        ctr = k.base_ctr * (1 / rank) ** MARKET["elasticity"]
        share = 1.0 if rank <= MARKET["visible_ranks"] else 0.25
        vol = k.volume * p["share"] * wk
        imp = max(0, int(rng.gauss(vol * share, math.sqrt(vol) + 1)))
        clk = sum(1 for _ in range(imp) if rng.random() < ctr) if imp < 3000 else max(0, int(rng.gauss(imp * ctr, math.sqrt(imp * ctr) + 1)))
        cpc = bid * (0.7 + 0.2 * min(1.0, r))
        for _ in range(clk):
            if rng.random() < k.p_buy * p["pbuy"]:
                lag = rng.choices(range(len(LAG_CURVE)), LAG_CURVE)[0]
                tot["buys"].append((lag, max(1000.0, rng.gauss(k.aov, k.aov * 0.3))))
        tot["signups"] += sum(1 for _ in range(clk) if rng.random() < k.q_signup)
        tot["imp"] += imp; tot["clk"] += clk; tot["cost"] += clk * cpc; rk += rank * imp
        tot["dev"][d] = {"imp": imp, "clk": clk, "cost": clk * cpc}
    tot["rank"] = rk / tot["imp"] if tot["imp"] else 0
    return tot


class SimAPI(NaverAds):
    """네이버 API 와 같은 모양으로 시뮬레이션 데이터를 돌려줌. now 이전에 '잡힌' 전환만 보임."""

    def __init__(self, kws: list[Kw], now: dt.date, rng: random.Random):
        super().__init__("k", "s", "0", min_interval=0)
        self.kws, self.now, self.rng = kws, now, rng

    def campaigns(self, cid):
        return [{"nccCampaignId": c, "name": f"캠페인{c[-1]}", "campaignTp": "WEB_SITE"}
                for c in sorted({k.camp for k in self.kws})]

    def adgroups(self, cid, campaign_id):
        return [{"nccAdgroupId": g, "name": f"그룹{g[-3:]}", "bidAmt": 500}
                for g in sorted({k.group for k in self.kws if k.camp == campaign_id})]

    def keywords(self, cid, adgroup_id):
        return [{"nccKeywordId": k.id, "keyword": k.name, "bidAmt": k.bid, "useGroupBidAmt": False,
                 "userLock": k.paused} for k in self.kws if k.group == adgroup_id and not k.paused]

    def ad_extensions(self, cid, adgroup_id):
        return []                     # 시뮬레이션 시장엔 확장소재가 없음 (점검만 하고 입찰엔 영향 없음)

    def get(self, path, customer_id=None, **params):
        return []                     # 그 밖의 조회는 빈 값, 시뮬레이션이 진짜 네이버로 요청을 보내지 않게

    def ads(self, cid, adgroup_id):
        return []

    def _visible(self, day: dt.date, entry: dict) -> tuple[int, float]:
        seen = [(lag, amt) for lag, amt in entry["buys"] if day + dt.timedelta(days=lag) < self.now]
        return len(seen), sum(a for _, a in seen)

    def _agg(self, ks: list[Kw], since: str, until: str) -> dict:
        s, u = dt.date.fromisoformat(since), dt.date.fromisoformat(until)
        imp = clk = cost = rank_w = conv = sales = 0.0
        for k in ks:
            for day, e in k.log.items():
                if s <= day <= u and day < self.now:
                    n, amt = self._visible(day, e)
                    sig = e["signups"] if day + dt.timedelta(days=1) < self.now else 0
                    imp += e["imp"]; clk += e["clk"]; cost += e["cost"]; rank_w += e["rank"] * e["imp"]
                    conv += n + sig; sales += amt
        if ABLATE.get("no_conv"):        # 실험용: 전환 추적이 없는 계정 (효율 모드로 판단)
            conv = sales = 0.0
        return {"impCnt": imp, "clkCnt": clk, "salesAmt": round(cost), "ccnt": conv, "convAmt": round(sales),
                "avgRnk": rank_w / imp if imp else 0}

    def stats(self, cid, ids, since, until, fields=None, chunk=100):
        out = {}
        for i in ids:
            ks = [k for k in self.kws if i in (k.id, k.group, k.camp)]
            if ks:
                out[i] = {"id": i, **self._agg(ks, since, until)}
        return out

    def stats_breakdown(self, cid, ids, since=None, until=None, breakdown="", *a, **k):
        if breakdown == "hh24" and ABLATE.get("hours"):
            return self._hours(ids, since, until)
        if breakdown != "pcMblTp" or not ABLATE.get("devices"):
            return {}
        s_, u_ = dt.date.fromisoformat(since), dt.date.fromisoformat(until)
        out = {}
        for kw in self.kws:
            if not ({kw.id, kw.group, kw.camp} & set(ids)):
                continue
            for day, e in kw.log.items():
                if s_ <= day <= u_ and day < self.now:
                    for d, v in (e.get("dev") or {}).items():
                        a = out.setdefault(d, {"impCnt": 0, "clkCnt": 0, "salesAmt": 0, "ccnt": 0, "convAmt": 0})
                        a["impCnt"] += v["imp"]; a["clkCnt"] += v["clk"]; a["salesAmt"] += v["cost"]
        return out

    def _hours(self, ids, since, until):
        """시간대별(0~23시) 합계, 4시간 묶음을 네 시간에 똑같이 나눔. 전환은 지금까지 잡힌 것만."""
        s_, u_ = dt.date.fromisoformat(since), dt.date.fromisoformat(until)
        acc = {b: [0.0, 0.0, 0.0, 0.0, 0.0] for b in range(6)}
        for kw in self.kws:
            if not ({kw.id, kw.group, kw.camp} & set(ids)):
                continue
            for day, e in kw.log.items():
                if s_ <= day <= u_ and day < self.now:
                    for b, v in (e.get("hr") or {}).items():
                        seen = [a for lag, a in v["buys"] if day + dt.timedelta(days=lag) < self.now]
                        a = acc[b]
                        a[0] += v["imp"]; a[1] += v["clk"]; a[2] += v["cost"]; a[3] += len(seen); a[4] += sum(seen)
        nc = bool(ABLATE.get("no_conv"))
        return {str(h): {"impCnt": acc[h // 4][0] / 4, "clkCnt": acc[h // 4][1] / 4, "salesAmt": acc[h // 4][2] / 4,
                         "ccnt": 0 if nc else acc[h // 4][3] / 4, "convAmt": 0 if nc else acc[h // 4][4] / 4} for h in range(24)}

    def stats_breakdown_by_id(self, *a, **k):
        return {}

    def stat_reports(self, cid, report_tp, days, wait=180.0):
        if report_tp != "AD_CONVERSION_DETAIL":
            return {d: [] for d in days}
        out = {}
        for ds in days:
            day = dt.date.fromisoformat(ds)
            rows = []
            for k in self.kws:
                e = k.log.get(day)
                if not e or day >= self.now:
                    continue
                n, amt = self._visible(day, e)
                ymd = day.strftime("%Y%m%d")
                if n:
                    rows.append([ymd, "0", k.camp, k.group, k.id, "-", "ch", "1", "M", "1", "1", str(n), str(round(amt))])
                if e["signups"] and day + dt.timedelta(days=1) < self.now:
                    rows.append([ymd, "0", k.camp, k.group, k.id, "-", "ch", "1", "M", "1", "2", str(e["signups"]), "0"])
            out[ds] = rows
        return out

    def position_bids(self, cid, targets, device="MOBILE", chunk=50):
        by = {k.id: k for k in self.kws}
        out = {}
        for kid, pos in targets.items():
            k = by.get(kid)
            if k:   # rank(b) = 1 + (1 - b/comp)*12 의 역함수, 추정 오차 ±15%
                out[kid] = max(70, k.comp * (1 - (pos - 1) / 12)) * self.rng.uniform(0.85, 1.15)
        return out

    def performance(self, cid, keyword_id, bids, device="MOBILE"):
        k = next((x for x in self.kws if x.id == keyword_id), None)
        if not k:
            return []
        e = MARKET["estimate_noise"]                 # 네이버 추정치는 입찰가마다 따로 틀림
        out = []
        for b in bids:
            clicks = k.exp_clicks(b) * 30 * self.rng.uniform(1 - e, 1 + e)
            out.append({"bid": b, "clicks": clicks, "cost": clicks * k.cpc(b) * self.rng.uniform(1 - e / 2, 1 + e / 2),
                        "impressions": k.volume * 30})
        return out

    def bizmoney(self, cid):
        return None

    def related_keywords(self, cid, hints):
        return []


def apply_weights(rep: dict) -> int:
    """실험용: 실행 계획표의 '기기 입찰 가중치 낮추기'를 홈페이지 자동 운영처럼 적용 (낮추는 쪽만, 한 번에 30% 까지, 50% 아래로 안 내림, 14일 쉼)."""
    import re as _re
    n = 0
    day = rep.get("_sim_day")
    last = ABLATE.setdefault("_gwt", {})
    for p in rep.get("plan") or []:
        for a in p.get("apply") or []:
            m = _re.match(r"^dev:(grp-[\w-]+)\|(PC|MOBILE)\|(\d+)$", str(a.get("id", "")))
            if not m or a.get("op") != "device_weight":
                continue
            g, d, w = m.group(1), "P" if m.group(2) == "PC" else "M", int(m.group(3))
            key = (g, d)
            if day and key in last and (day - last[key]).days < ABLATE.get("weight_rest", 14):
                continue
            live = GW.get(key, 100)
            after = max(ABLATE.get("weight_floor", 50), math.ceil(live * 0.7 / 10) * 10, w)   # weight_floor 100 = 올려 둔 비중만 되돌림
            if after < live:
                GW[key] = after
                last[key] = day
                n += 1
    return n


def hour_targets(rep: dict) -> dict[int, float]:
    """실험용 자동 정책: 리포트의 시간대 줄로 4시간 묶음마다 '지금 가중치에 곱할 비율'.
    이익 모드: 평균 실제 ROAS 의 70% 아래 묶음은 ROAS ÷ 평균 (올리기는 hr_up 일 때 평균의 130% 이상 · 손익분기 위 묶음만).
    효율 모드(전환 추적 없음): 클릭당 비용이 평균의 SEG_CPC 배 이상인 묶음은 평균 ÷ 그 묶음 (70~90%), 실행 계획표와 같은 기준."""
    import insights as _ins
    import plan as _plan
    rows = (rep.get("breakdown") or {}).get("hour") or []
    if not rows:
        return {}
    s = Settings.from_dict({"margin": MARGIN * 100})
    blk = _ins.hour_blocks(rows, s)
    total = sum(r["cost"] for r in blk)
    out: dict[int, float] = {}
    if total <= 0:
        return out
    if rep.get("mode") == "efficiency" or ABLATE.get("hr_by_cpc"):
        clk = sum(r["clk"] for r in blk)
        if not clk:
            return out
        avg = total / clk
        for i, r in enumerate(blk):
            if r["clk"] >= ABLATE.get("hr_min_clk", 0) and r["clk"] and r["cost"] / total >= _plan.SEG_SHARE and r["cost"] / r["clk"] >= avg * _plan.SEG_CPC:
                out[i] = max(0.7, min(0.9, avg / (r["cost"] / r["clk"])))
        return out
    avg = sum(r["roas"] * r["cost"] for r in blk) / total
    if avg <= 0:
        return out
    be = 1 / MARGIN
    clk_t = sum(r["clk"] for r in blk) or 1
    cvr = sum(r["conv"] for r in blk) / clk_t
    for i, r in enumerate(blk):
        if r["cost"] / total < _ins.MIN_SHARE or r["conv"] < ABLATE.get("hr_min_conv", 0) \
                or r["clk"] * cvr < ABLATE.get("hr_min_exp", 0):      # 평균만큼 됐다면 나왔을 전환 수
            continue
        if r["roas"] < avg * 0.7:
            out[i] = max(0.5, r["roas"] / avg)
        elif ABLATE.get("hr_up") and r["roas"] >= avg * 1.3 and r["roas"] >= be:
            out[i] = min(1.5, r["roas"] / avg)
    return out


def apply_hours(kws: list[Kw], rep: dict) -> int:
    """실험용: 시간대 가중치 자동 적용 (모든 광고그룹에 같은 비율, 한 번에 ±30% 까지, 50~150%, 묶음마다 hr_rest 일 쉼)."""
    day = rep.get("_sim_day")
    last = ABLATE.setdefault("_hwt", {})
    n = 0
    for b, f in hour_targets(rep).items():
        if day and b in last and (day - last[b]).days < ABLATE.get("hr_rest", 14):
            continue
        changed = False
        for g in sorted({k.group for k in kws}):
            live = HW.get((g, b), 100)
            raw = max(50, live * 0.7, live * f) if f < 1 else min(150, live * 1.3, live * f)
            after = round(raw / 10) * 10
            if after != live:
                HW[(g, b)] = after
                changed = True
        if changed:
            last[b] = day
            n += 1
    return n


def apply_report(kws: list[Kw], rep: dict) -> int:
    by = {k.id: k for k in kws}
    n = apply_weights(rep) if ABLATE.get("auto_weight") else 0
    n += apply_hours(kws, rep) if ABLATE.get("auto_hour") else 0
    items = rep["items"]
    guard = ABLATE.get("guard")          # 홈페이지 자동 운영의 주간 광고비 한도(±비율) 흉내, None 이면 없음
    if guard:
        days = max(1, rep.get("period", {}).get("days", 14))
        base = sum(i["cost"] for i in items) / days
        up_x = ABLATE.get("up_factor", 1.3)
        up = down = 0.0
        kept = []
        for it in sorted(items, key=lambda i: -i["cost"]):
            k = by.get(it["id"])
            if not k:
                continue
            c = it["cost"] / days
            if it["verdict"] == "중단 검토":
                d = -c
            elif it["verdict"] in ("증액", "감액"):
                nb = it.get("suggestedBid") or k.bid * (1.2 if it["verdict"] == "증액" else 0.8)
                d = c * (nb / k.bid - 1) if k.bid else 0
                if d > 0:
                    d = max(d * up_x, 500)
            else:
                kept.append(it)
                continue
            g_up = guard
            if ABLATE.get("season_guard") and ABLATE.get("season"):
                today = rep.get("_sim_day")
                if today:
                    fut = sum(season_mult(today + dt.timedelta(days=i)) for i in range(14)) / 14
                    past = sum(season_mult(today - dt.timedelta(days=i)) for i in range(1, 29)) / 28
                    ch = fut / past - 1
                    sg = ABLATE.get("season_guard")
                    g_up = guard * (1.5 if ch >= 0.2 and sg in (True, "up") else 0.5 if ch <= -0.2 and sg in (True, "down") else 1)
            if d > 0 and up + d > base * g_up:
                continue
            gd = ABLATE.get("guard_down")                 # 줄이는 쪽 한도, 실제 운영과 같이 기본 없음 (숫자를 주면 그 폭)
            if d < 0 and gd is not None and -(down + d) > base * gd:
                continue
            if d > 0:
                up += d
            else:
                down += d
            kept.append(it)
        items = kept
    stop_cap = ABLATE.get("stop_cap")    # 홈페이지 자동 운영: 한 주에 끄는 손해 키워드 수 한도 (None = 없음)
    if stop_cap is not None:
        stops = sorted((i for i in items if i["verdict"] == "중단 검토"), key=lambda i: i.get("profit") or 0)[stop_cap:]
        drop = {id(i) for i in stops}
        items = [i for i in items if id(i) not in drop]
    fb = ABLATE.get("owner_fb")         # 실험용: 사장님 주간 한 줄 응답 '손님이 줄었다' 흉내, 최근 7일 실제 판매가 시작 전보다 이 비율 넘게 줄면 감액 · 끄기를 멈춤
    if fb and rep.get("mode") == "efficiency" and rep.get("_sim_day"):
        today = rep["_sim_day"]
        def buys(a, b):
            if ABLATE.get("owner_fb_profit"):       # 매출 − 광고비(남는 돈)로 답함
                return sum(sum(x for _, x in e["buys"]) * MARGIN - e["cost"] for k in kws for d, e in k.log.items() if a <= d < b)
            return sum(len(e["buys"]) for k in kws for d, e in k.log.items() if a <= d < b)
        st = ABLATE.setdefault("_fb0", {})
        if id(kws) not in st:
            st[id(kws)] = buys(today - dt.timedelta(days=14), today) / 2
        base0, now = st[id(kws)], buys(today - dt.timedelta(days=7), today)
        said = (now < base0 - abs(base0) * fb) if ABLATE.get("owner_fb_profit") else (base0 > 0 and now < base0 * (1 - fb))
        err = ABLATE.get("owner_fb_err")       # 사장님 답이 이 확률로 반대로 나옴
        if err and random.Random(hash((today.toordinal(), len(kws), round(base0)))).random() < err:
            said = not said
        streak = ABLATE.setdefault("_fbn", {"n": 0})
        streak["n"] = streak["n"] + 1 if said else 0
        if streak["n"] >= ABLATE.get("owner_fb_need", 1):
            items = [i for i in items if i["verdict"] not in ("감액", "중단 검토")]
            if ABLATE.get("owner_fb_restore"):         # 줄어든 만큼 되살림: 이번 주 판단과 상관없이 최근 깎인 입찰가를 조금 올림
                for k in kws:
                    k0 = ABLATE.setdefault("_bid0", {}).get(k.id)
                    if k0 and k.bid < k0:
                        k.bid = min(k0, round(k.bid * 1.15 / 10) * 10)
    if fb and ABLATE.get("owner_fb_restore"):
        for k in kws:
            ABLATE.setdefault("_bid0", {}).setdefault(k.id, k.bid)
    floor = ABLATE.get("eff_floor")      # 실험용: 효율 모드 광고비 바닥, 처음 광고비의 이 비율 아래로는 더 줄이지 않음
    if floor and rep.get("mode") == "efficiency":
        days = max(1, rep.get("period", {}).get("days", 14))
        now = sum(i["cost"] for i in rep["items"] if i.get("level") == "keyword") / days
        first = ABLATE.setdefault("_first", {}).setdefault(id(kws), now)
        if now < first * floor:
            items = [i for i in items if i["verdict"] not in ("감액", "중단 검토")]
    step_cap = ABLATE.get("step_cap")    # 홈페이지 자동 운영: 입찰가 한 번에 바꾸는 폭 한도 (예: 0.3 = ±30%)
    if ABLATE.get("net_zero"):
        # 홈페이지 효율 모드 흉내: 늘리는 조치는 같은 날 줄인 만큼만 (광고비 총액이 늘지 않게), 줄이기 먼저, 늘리기는 효율 좋은 순
        days = max(1, rep.get("period", {}).get("days", 14))
        dd = []
        for it in items:
            k = by.get(it["id"])
            if not k or it["verdict"] not in ("증액", "감액"):
                dd.append((it, 0.0)); continue
            nb = it.get("suggestedBid") or k.bid * (1.2 if it["verdict"] == "증액" else 0.8)
            dd.append((it, it["cost"] / days * (nb / k.bid - 1) if k.bid else 0.0))
        room = -sum(d for _, d in dd if d < 0)
        kept = [it for it, d in dd if d <= 0]
        for it, d in sorted(((it, d) for it, d in dd if d > 0), key=lambda x: x[1]):
            if d <= room:
                room -= d; kept.append(it)
        items = kept
    for it in items:
        k = by.get(it["id"])
        if not k:
            continue
        if it["verdict"] == "중단 검토":
            k.paused = True
            n += 1
        elif it["verdict"] in ("증액", "감액") and it.get("suggestedBid"):
            nb = it["suggestedBid"]
            if step_cap:
                nb = min(max(nb, math.ceil(k.bid * (1 - step_cap) / 10) * 10), math.floor(k.bid * (1 + step_cap) / 10) * 10)
            k.bid = max(70, nb)
            n += 1
        elif it["verdict"] in ("증액", "감액"):
            k.bid = max(70, round(k.bid * (1.2 if it["verdict"] == "증액" else 0.8) / 10) * 10)
            n += 1
    return n


def sim_intent(kws, rep, noise, rng):
    """실험용: AI 검색 의도 점수 흉내, 키워드 구매 확률의 순위(0~100) + 잡음(표준편차 noise 점).
    실제 apply_intent 와 같은 규칙: 80 이상은 감액을 '유지'로 되돌리고, 30 미만에 비싸게 사면 감액."""
    import analyze as _an
    by = {k.id: k for k in kws}
    order = sorted(kws, key=lambda k: k.p_buy)
    pct = {k.id: 100 * n / max(1, len(order) - 1) for n, k in enumerate(order)}
    kw = [i for i in rep["items"] if i.get("level") == "keyword" and i["id"] in by]
    cost, clk = sum(i["cost"] for i in kw), sum(i.get("clk", 0) for i in kw)
    avg = cost / clk if clk else 0
    out = []
    for it in rep["items"]:
        k = by.get(it["id"])
        if not k or it.get("level") != "keyword":
            out.append(it); continue
        sc = pct[k.id] + rng.gauss(0, noise)
        cpc = it["cost"] / it["clk"] if it.get("clk") else 0
        if it.get("soldKeep"):
            pass
        elif it["verdict"] == "감액" and sc >= _an.INTENT_HIGH:
            soft = ABLATE.get("intent_soft")    # None: 감액 취소 · 숫자: 줄이는 폭에 이 비율만 남김 (0.5 = 절반만)
            if soft is None:
                it = {**it, "verdict": "유지", "suggestedBid": None}
            else:
                nb = it.get("suggestedBid") or k.bid * 0.8
                it = {**it, "suggestedBid": max(70, round((k.bid - (k.bid - nb) * soft) / 10) * 10)}
        elif it["verdict"] == "유지" and sc >= ABLATE.get("intent_up", 999) and it.get("clk", 0) >= 10 \
                and (not avg or cpc <= avg * ABLATE.get("intent_up_cpc", 99)):
            it = {**it, "verdict": "증액", "suggestedBid": None}      # 실험용: 의도 강한 키워드는 키움 (홈페이지는 줄인 만큼만)
        elif ((it["verdict"] == "유지" and it.get("clk", 0) >= 10)
              or (ABLATE.get("intent_low_hold") and it["verdict"] == "판단 보류" and it.get("clk", 0) >= ABLATE["intent_low_hold"])) \
                and sc < _an.INTENT_LOW and avg and cpc >= avg * 0.8:      # intent_low_hold: 클릭이 적어 보류여도 의도가 약하면 감액 (실험)
            it = {**it, "verdict": "감액", "suggestedBid": None}
        out.append(it)
    return {**rep, "items": out}


def true_profit(kws: list[Kw], since: dt.date) -> dict:
    cost = sales = 0.0
    for k in kws:
        for day, e in k.log.items():
            if day >= since:
                cost += e["cost"]
                sales += sum(a for _, a in e["buys"]) + e.get("hidden", 0)
    return {"cost": cost, "sales": sales, "profit": sales * MARGIN - cost}


def decision_accuracy(kws: list[Kw], rep: dict) -> dict:
    """그날 판정이 정답(지금 입찰가에서 키워드의 기대 이익)과 맞았는지."""
    by = {k.id: k for k in kws}
    stop = up = stop_ok = up_ok = 0
    for it in rep["items"]:
        k = by.get(it["id"])
        if not k:
            continue
        good = k.exp_profit(k.bid) > 0
        if it["verdict"] == "중단 검토":     # 맞음 = 어떤 입찰가로도 이익이 안 나는 키워드
            stop += 1
            stop_ok += k.best_bid() == 0
        elif it["verdict"] == "증액":
            up += 1
            up_ok += good
    return {"stop": stop, "stop_ok": stop_ok, "up": up, "up_ok": up_ok}


ABLATE: dict = {}       # 실험용: {"lag": 0, "shrink": False, "basis": "all", "optimizer": False}


def shaken_day(kws: list[Kw], day: dt.date, i: int, rng: random.Random, seed: int) -> None:
    """실험용 사고 · 출렁임: wobble = 계정 전체 구매율이 주마다 흔들리는 폭 · shock = (시작일, 끝일, 구매율 배수) · blind = (시작일, 끝일) 전환 추적 고장
    (팔리지만 기록이 안 됨. 실제 이익에는 hidden 으로 셈)"""
    mul = 1.0
    if ABLATE.get("wobble"):
        sd = ABLATE["wobble"]
        mul = math.exp(random.Random(seed * 1009 + i // 7).gauss(-sd * sd / 2, sd))
    sh = ABLATE.get("shock")
    if sh and sh[0] <= i < sh[1]:
        mul *= sh[2]
    if mul == 1.0:
        simulate_day(kws, day, rng)
    else:
        old = [k.p_buy for k in kws]
        for k in kws:
            k.p_buy = min(0.9, k.p_buy * mul)
        simulate_day(kws, day, rng)
        for k, p in zip(kws, old):
            k.p_buy = p
    bl = ABLATE.get("blind")
    if bl and bl[0] <= i < bl[1]:
        for k in kws:
            e = k.log[day]
            e["hidden"], e["buys"], e["signups"] = sum(a for _, a in e["buys"]), [], 0


def brake_on(kws: list[Kw], nxt: dt.date, rule: str, last_act) -> str:
    """홈페이지 autoBrake 흉내. rule = "지금" | "증액만" | "폭N" (평소 흔들리는 폭의 N배를 넘을 때) | "전환끊김" (팔리던 계정의 구매가 5일 동안 확실히 끊김), "+증액만" 을 붙이면 늘리는 조치만 쉼.
    돌려주는 값: "" 안 섬 · "all" 새 조치 모두 쉼 · "up" 늘리는 조치만 쉼"""
    if "&" in rule:         # 여러 브레이크를 함께: 하나라도 모두 쉼이면 모두 쉼
        got = [brake_on(kws, nxt, r, last_act) for r in rule.split("&")]
        return "all" if "all" in got else "up" if "up" in got else ""
    if rule == "경고":      # 이미 있는 '최근 7일 전환 0건' 경고(alerts.py), 이 경고가 뜬 날은 자동 운영이 쉼
        def cnt(a, b):
            return sum(sum(1 for lag, _ in k.log[d]["buys"] if lag <= (nxt - d).days - 1) for k in kws for d in k.log if a <= (nxt - d).days <= b)
        return "all" if cnt(1, 7) == 0 and cnt(8, 28) >= 6 else ""
    if last_act is None or (nxt - last_act).days > 14:
        return ""
    def tot(a, b):          # a~b 일 전 하루 이익 · 구매 수 (그때까지 잡힌 것만)
        p = n = 0.0
        for d in range(a, b + 1):
            for k in kws:
                e = k.log.get(nxt - dt.timedelta(days=d))
                if e:
                    got = [x for lag, x in e["buys"] if lag <= d - 1]
                    p += sum(got) * MARGIN - e["cost"]; n += len(got)
        return p / (b - a + 1), n
    kind = "up" if "증액만" in rule else "all"
    if "전환끊김" in rule:
        n1, n0 = tot(3, 7)[1], tot(8, 28)[1] / 21 * 5
        return kind if n0 >= 5 and (n1 - n0) / math.sqrt(n1 + n0 * 5 / 21 + n0 * n0 * 0.09) < -2.5 else ""
    r, b = tot(3, 9)[0], tot(10, 23)[0]
    if "폭" in rule:
        return kind if (b - r) > float(rule.split("폭")[1].split("+")[0]) * ABLATE["_swing"] and (b - r) * 7 >= 30000 else ""
    return kind if b > 0 and r < b * 0.6 and (b - r) * 7 >= 30000 else ""


def tune_step(kws: list[Kw], hist: list[dict], nxt: dt.date, cur: dict | None, win: int = 28) -> dict | None:
    """실험용: 조치 결과로 기준을 다듬는 calibrate.tune 흉내. 조치 전 win 일과 최근 win 일의 하루 이익을 견줌(조치 뒤 win 일이 다 찬 것만)."""
    from calibrate import tune
    by = {k.id: k for k in kws}

    def per_day(k, a, b):
        e = [x for d, x in k.log.items() if a <= d < b]
        cost, sales = sum(x["cost"] for x in e) / win, sum(v for x in e for _, v in x["buys"]) / win
        return {"costPerDay": cost, "salesPerDay": sales, "profitPerDay": sales * MARGIN - cost}
    w = dt.timedelta(days=win)
    acts = [{"action": h["op"], "doneAt": h["day"].isoformat(), "before": per_day(by[h["id"]], h["day"] - w, h["day"]),
             "after": per_day(by[h["id"]], nxt - w, nxt) if nxt - w >= h["day"] else None} for h in hist]
    return tune(cur, acts, acts)


def run(seed: int, mode: str) -> dict:
    for key in ("_first", "_fb0", "_bid0", "_fbn", "_cls", "_nrep", "_base", "_drop", "_gwt", "_hwt"):    # 실험 상태는 계정(시드)마다 새로
        ABLATE.pop(key, None)
    GW.clear()
    HW.clear()
    rng = random.Random(seed)
    kws = make_market(rng)
    if ABLATE.get("hours"):
        make_hours(seed)
        if ABLATE.get("init_hw"):      # 실험용: 처음부터 시간대 가중치를 손으로 정해 둔 계정
            wr = random.Random(seed * 43 + 7)
            for g in sorted({k.group for k in kws}):
                for b in range(6):
                    HW[(g, b)] = wr.choice(ABLATE["init_hw"])
    if ABLATE.get("devices") and ABLATE.get("init_pc"):      # 실험용: 처음부터 PC 가중치를 높여 둔 계정 (흔한 수동 세팅)
        wr = random.Random(seed * 41 + 9)
        for g in sorted({k.group for k in kws}):
            GW[(g, "P")] = wr.choice(ABLATE["init_pc"])
    if ABLATE.get("fair_start"):        # 실험용: 이미 잘 관리된 계정 (입찰가가 최적 근처 ±25% 에서 시작)
        fr = random.Random(seed * 31 + 5)
        for k in kws:
            b = k.best_bid()
            k.bid = max(70, round((b or 70) * fr.uniform(0.8, 1.25) / 10) * 10)
    if mode == "oracle":
        for k in kws:
            b = k.best_bid()
            k.paused, k.bid = (True, k.bid) if b == 0 else (False, b)
    sim_rng = random.Random(seed * 7 + 1)
    acc = {"stop": 0, "stop_ok": 0, "up": 0, "up_ok": 0}
    applied = 0
    saved_lag = collect.LAG_DAYS
    try:
        saved_mode = collect.LAG_MODE
        if mode == "simple":
            collect.LAG_MODE = "none"
        if mode == "ours" and "lag_mode" in ABLATE:
            collect.LAG_MODE = ABLATE["lag_mode"]
        import optimize as _opt
        saved_max = _opt.MAX_BID_OPT
        if mode in ("ours", "simple") and ABLATE.get("optimizer") is False:
            _opt.MAX_BID_OPT = 0
        import analyze as _an
        saved_upc = _an.MIN_UP_CONV
        if mode == "ours" and "min_up_conv" in ABLATE:
            _an.MIN_UP_CONV = ABLATE["min_up_conv"]
        import importlib
        saved_patch = []
        for key, val in (ABLATE.get("patch") or {}).items() if mode == "ours" else ():   # {"analyze.NO_RAISE_ON_LOSS": False}
            mod, attr = key.split(".")
            m = importlib.import_module(mod)
            saved_patch.append((m, attr, getattr(m, attr)))
            setattr(m, attr, val)
        due, last_act, braked = False, None, 0
        hist, tuned, n_tuned = [], None, 0
        for i in range(DAYS):
            day = START + dt.timedelta(days=i)
            shaken_day(kws, day, i, sim_rng, seed)
            nxt = day + dt.timedelta(days=1)
            held = ""
            if nxt.weekday() == 0 and i >= ABLATE.get("start_day", 13):   # start_day: 자동 운영 시작을 늦춘 날 (켠 뒤 지켜보기 기간 흉내)
                due = True
            if due and ABLATE.get("brake"):      # 브레이크가 서면 다음 날 다시 봄 (홈페이지 autoBrake 처럼 날마다)
                held = brake_on(kws, nxt, ABLATE["brake"], last_act)
                braked += bool(held)
            if mode in ("ours", "simple") and due and held != "all":
                due = False
                conf = {"margin": MARGIN * 100, **((ABLATE.get("conf") or {}) if mode == "ours" else {})}
                if mode == "simple" or (mode == "ours" and ABLATE.get("basis") == "all"):
                    conf["convBasis"] = "all"
                if ABLATE.get("tune") and mode == "ours":      # 실험용: 조치 결과로 기준 다듬기 (업체에서는 calibrate.py)
                    new = tune_step(kws, hist, nxt, tuned)
                    if new:
                        tuned, n_tuned = new, n_tuned + 1
                    if tuned:
                        conf["tuning"] = tuned
                s = Settings.from_dict(conf)
                if mode == "simple" or (mode == "ours" and ABLATE.get("shrink") is False):
                    s.prior_clicks = 0
                if ABLATE.get("ip_noise") is not None and mode == "ours":     # 실험용: 이익 판단에 의도 점수 (구매 확률 순위 + 잡음)
                    order = sorted(kws, key=lambda k: k.p_buy)
                    irng = random.Random(seed * 29 + 7)
                    sc_of = {k.id: 100 * n / max(1, len(order) - 1) + irng.gauss(0, ABLATE["ip_noise"]) for n, k in enumerate(order)}
                    def _hook(items, _sc=sc_of):
                        for it in items:
                            if it.level == "keyword" and it.id in _sc:
                                it.extra["intent"] = _sc[it.id]
                    _an.INTENT_HOOK = _hook
                api = SimAPI(kws, nxt, random.Random(seed * 13 + i))
                rep = collect.build_report(api, {"id": "0", "name": "sim"}, s, nxt, use_ai=False)
                if i >= WARMUP - 1:
                    a = decision_accuracy(kws, rep)
                    for key in acc:
                        acc[key] += a[key]
                ad = ABLATE.get("adaptive")      # 실험용: 첫 리포트의 '1위권 광고비 비중'으로 계정마다 세게/약하게 줄일지 고름
                if ad and "resp" in ad and rep.get("mode") == "efficiency" and "_cls" not in ABLATE:
                    # 반응으로 가름: 시작 전 7일 대비 최근 7일, 광고비가 준 만큼 클릭은 덜 줄었나(클릭당 비용이 내려갔나)
                    n_rep = ABLATE["_nrep"] = ABLATE.get("_nrep", 0) + 1
                    def tot(a, b):
                        c = k_ = 0.0
                        for kk in kws:
                            for dd, e in kk.log.items():
                                if a <= dd < b:
                                    c += e["cost"]; k_ += e["clk"]
                        return c, k_
                    if n_rep == 1:
                        ABLATE["_base"] = tot(nxt - dt.timedelta(days=7), nxt)
                    elif n_rep > ad.get("after", 2):
                        c0, k0 = ABLATE["_base"]; c1, k1 = tot(nxt - dt.timedelta(days=7), nxt)
                        cpc0, cpc1 = (c0 / k0 if k0 else 0), (c1 / k1 if k1 else 0)
                        drop = 1 - cpc1 / cpc0 if cpc0 else 0          # 클릭당 비용이 얼마나 내려갔나
                        ABLATE["_drop"] = drop
                        cls = "agg" if drop >= ad["resp"] else "gentle"
                        ABLATE["_cls"] = cls
                        for key, val in (ad.get(cls) or {}).items():
                            if "." in key:
                                mod, attr = key.split(".")
                                m = importlib.import_module(mod)
                                saved_patch.append((m, attr, getattr(m, attr)))
                                setattr(m, attr, val)
                            else:
                                ABLATE[key] = val
                elif ad and "resp" not in ad and rep.get("mode") == "efficiency" and "_cls" not in ABLATE:
                    kwi = [x for x in rep["items"] if x.get("level") == "keyword"]
                    tot = sum(x["cost"] for x in kwi) or 1
                    top = sum(x["cost"] for x in kwi if x.get("rank") and x["rank"] <= 1.5) / tot
                    rk = sum(x["cost"] * (x.get("rank") or 5) for x in kwi) / tot      # 광고비로 무게를 준 평균 순위
                    cls = ("agg" if rk <= ad["rank"] else "gentle") if "rank" in ad else ("agg" if top >= ad["thr"] else "gentle")
                    ABLATE["_cls"] = cls
                    for key, val in (ad.get(cls) or {}).items():
                        if "." in key:
                            mod, attr = key.split(".")
                            m = importlib.import_module(mod)
                            saved_patch.append((m, attr, getattr(m, attr)))
                            setattr(m, attr, val)
                        else:
                            ABLATE[key] = val
                if ABLATE.get("intent_noise") is not None and rep.get("mode") == "efficiency":
                    rep = sim_intent(kws, rep, ABLATE["intent_noise"], random.Random(seed * 17 + 3))
                if i < ABLATE.get("up_start_day", 0):          # 실험용: 이 날 전에는 줄이는 조치만 (늘리는 조치는 지켜보기)
                    rep = {**rep, "items": [it for it in rep["items"] if it["verdict"] != "증액"]}
                if held == "up":                               # 늘리는 조치만 쉼
                    rep = {**rep, "items": [it for it in rep["items"] if it["verdict"] != "증액"]}
                rep["_sim_day"] = nxt
                bids = {k.id: (k.bid, k.paused) for k in kws}
                did = apply_report(kws, rep)
                hist += [{"id": k.id, "day": nxt, "op": "off" if k.paused else "bid_up" if k.bid > bids[k.id][0] else "bid_down"}
                         for k in kws if (k.bid, k.paused) != bids[k.id]]
                applied += did
                last_act = nxt if did else last_act
    finally:
        _an.INTENT_HOOK = None
        collect.LAG_DAYS = saved_lag
        collect.LAG_MODE = saved_mode
        _opt.MAX_BID_OPT = saved_max
        _an.MIN_UP_CONV = saved_upc
        for m, attr, val in saved_patch:
            setattr(m, attr, val)
    res = true_profit(kws, START + dt.timedelta(days=WARMUP))
    res.update(acc)
    res["applied"], res["braked"] = applied, braked
    res["tuned"], res["tuning"] = n_tuned, tuned
    return res


def main_all(seeds: int = 5) -> str:
    out = []
    for name, mk in (("시장 1: 순위가 내려가도 클릭이 덜 줄어드는 시장", {"elasticity": 0.8, "visible_ranks": 10}),
                     ("시장 2: 순위에 민감한 시장 (5위 아래는 거의 안 보임)", {"elasticity": 1.6, "visible_ranks": 5})):
        MARKET.update(mk)
        out.append(f"## {name}\n\n" + main(seeds).replace("# 시뮬레이션 결과", "### 결과"))
    return "\n\n".join(out)


def main(seeds: int = 5) -> str:
    modes = [("baseline", "A 그대로"), ("ours", "B 추천 적용"), ("simple", "C 단순 규칙"), ("oracle", "D 정답 최적")]
    agg = {m: {"profit": 0.0, "cost": 0.0, "sales": 0.0, "stop": 0, "stop_ok": 0, "up": 0, "up_ok": 0, "applied": 0}
           for m, _ in modes}
    per_seed = []
    for seed in range(1, seeds + 1):
        row = {}
        for m, _ in modes:
            r = run(seed, m)
            row[m] = r["profit"]
            for k in agg[m]:
                agg[m][k] += r[k]
        per_seed.append(row)
    n = seeds
    base, best = agg["baseline"]["profit"] / n, agg["oracle"]["profit"] / n
    lines = [f"# 시뮬레이션 결과 (시드 {n}개 평균, 마지막 {DAYS - WARMUP}일 실제 이익 기준)", "",
             "| 경우 | 광고비 | 실제 매출 | 실제 이익 | 그대로 대비 | 정답 최적 대비 |", "|---|---:|---:|---:|---:|---:|"]
    for m, name in modes:
        a = agg[m]
        p = a["profit"] / n
        lines.append(f"| {name} | {a['cost'] / n:,.0f}원 | {a['sales'] / n:,.0f}원 | {p:,.0f}원 | "
                     f"{(p - base):+,.0f}원 | {(p - base) / (best - base) * 100 if best != base else 0:.0f}% |")
    lines += ["", "## 판정 정확도 (4주차 이후 매주 판정 합계)", "",
              "| 경우 | '중단 검토'가 맞은 비율 | '증액'이 맞은 비율 | 적용한 조치 수 |", "|---|---:|---:|---:|"]
    for m, name in modes[1:3]:
        a = agg[m]
        sp = f"{a['stop_ok'] / a['stop'] * 100:.0f}% ({a['stop_ok']}/{a['stop']})" if a["stop"] else "-"
        up = f"{a['up_ok'] / a['up'] * 100:.0f}% ({a['up_ok']}/{a['up']})" if a["up"] else "-"
        lines.append(f"| {name} | {sp} | {up} | {a['applied']} |")
    lines += ["", "## 시드별 실제 이익", "", "| 시드 | " + " | ".join(nm for _, nm in modes) + " |",
              "|---|" + "---:|" * len(modes)]
    for i, row in enumerate(per_seed, 1):
        lines.append(f"| {i} | " + " | ".join(f"{row[m]:,.0f}" for m, _ in modes) + " |")
    return "\n".join(lines)


if __name__ == "__main__":
    print(main_all(int(sys.argv[1]) if len(sys.argv) > 1 else 5))
