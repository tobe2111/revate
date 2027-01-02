#!/usr/bin/env python3
"""1시간마다 이상 감지, 아침 리포트까지 기다리면 늦는 일만 봅니다.

  - 오늘 지금까지 광고비가 평소 이 시간까지의 2배 이상 (2만 원 이상일 때)
  - 평소 이 시간이면 클릭이 20번 넘게 났는데 오늘은 0 (광고 멈춤·검수 보류·잔액 소진)
    네이버 성과는 한 시간쯤 늦게 쌓이므로 '한 시간 전까지'의 평소 클릭과 비교 (새벽 1시엔 비교하지 않음),
    시간대(0~23시)를 3개 넘게 못 읽으면 '평소 이 시간'을 알 수 없으므로 급증 · 클릭 0 점검은 건너뜀
  - 비즈머니 잔액이 평소 반나절치 광고비보다 적음

같은 고객·같은 종류의 알림은 하루 한 번만 (WATCH_STATE 파일에 기록, 워크플로가 캐시로 보관).
대표님(REPORT_TO)께 한 통으로 모아 보내고, '높음' 알림은 고객사 메일(발송 켜진 곳)에도 보냅니다.
로그에는 고객 이름·금액을 남기지 않습니다.
"""

from __future__ import annotations

import datetime as dt
import html
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from analyze import won                                      # noqa: E402
from calendar_kr import day_off                              # noqa: E402
from mailer import Mailer, message, stop_url                 # noqa: E402
from naver_api import NaverAds, NaverAdsError, is_num, to_num         # noqa: E402
from run import KST, Dashboard, env, is_managed, log         # noqa: E402
import vault                                                 # noqa: E402
from accounts import dashboard_accounts, load_accounts, nothing_enabled       # noqa: E402



def _base(dash) -> str:
    """고객에게 보이는 링크 주소 (REPORT_LINK_BASE 가 있으면 그것, run.link_base 와 같은 규칙)."""
    import os
    v = (os.environ.get("REPORT_LINK_BASE") or "").strip().rstrip("/")
    return v if v.startswith("https://") else dash.url

SPIKE_RATIO, SPIKE_MIN = 2.0, 20_000
STOP_MIN_CLICKS = 20
STATS_DELAY_HOURS = 1        # 네이버 성과가 쌓이는 데 걸리는 시간, 이만큼 전까지만 '평소 클릭'과 비교
HOLD_CLIENTS = "hold:clients"      # 오늘 기록에 이 표시가 있으면 고객에게는 보내지 않음
MIN_HOURS_READ = 3           # 시간대를 이만큼은 읽어야 '평소 이 시간'을 믿음 (insights 의 시간대 규칙과 같음)


def hour_of(key) -> int | None:
    """시간대 구분값 → 0~23시. 숫자가 아니거나 범위 밖이면 None.
    예전엔 못 읽은 값을 0시로 봐서, 하루 전체 클릭이 '0시 클릭'으로 모여
    새벽 1시마다 '평소 이 시간이면 클릭이 73번'이라는 틀린 긴급 알림이 같은 곳들에 매일 갔음."""
    s = str(key).strip()
    if s.endswith("시"):
        s = s[:-1].strip()
    return int(s) if s.isdigit() and 0 <= int(s) <= 23 else None


def hours_read(hourly: dict[str, dict]) -> int:
    return len({h for h in map(hour_of, hourly) if h is not None})


def typical_until(hourly: dict[str, dict], hour: int, days: int) -> tuple[float, float]:
    """지난 며칠 동안 '0시 ~ hour시 전'까지의 하루 평균 광고비·클릭 (시간대를 못 읽은 줄은 셈하지 않음)."""
    cost = clk = 0.0
    for h, v in hourly.items():
        hh = hour_of(h)
        if hh is not None and hh < hour:
            cost += to_num(v.get("salesAmt"))
            clk += to_num(v.get("clkCnt"))
    return cost / days, clk / days


def load_profiles(pattern: str = "hourly-profile-*.json") -> dict[str, dict]:
    """아침 리포트가 넘겨준 업체별 '평소 시간대별 광고비 · 클릭'(상세 보고서 14일 합)."""
    import glob
    out: dict[str, dict] = {}
    for path in glob.glob(pattern):
        try:
            for cid, v in (vault.read(path, "hourly")[0] or {}).items():      # 묶음을 옮긴 고객은 두 파일에 있을 수 있음, 더 새것으로
                if cid not in out or str(v.get("until", "")) >= str(out[cid].get("until", "")):
                    out[cid] = v
        except (OSError, ValueError, AttributeError):
            pass
    return out


def check_client(api: NaverAds, cid: str, now: dt.datetime, profile: dict | None = None, live: dict | None = None) -> list[dict]:
    """live 를 주면 지금 잔액 · 오늘 광고비를 적어 줌 (콘솔이 '이미 충전한 고객'에게 또 연락하라고 하지 않게)."""
    biz = api.bizmoney(cid)
    if live is not None and biz is not None:
        live["biz"] = round(to_num(biz))
    # 고객이 직접 멈춘 캠페인(PAUSED · userLock)은 빼고 봄, 예전엔 일부러 멈춘 고객에게 '클릭 0' 긴급 메일이 매일 감
    every = [c for c in api.campaigns(cid) if str(c.get("status", "")).upper() != "DELETED"]
    camps = [c["nccCampaignId"] for c in every
             if str(c.get("status", "")).upper() not in ("DELETED", "PAUSED") and not c.get("userLock")]
    if not camps:
        if live is not None:
            live["idle"] = True        # 켜진 캠페인이 하나도 없음 (쉬는 기간이 끝났는데 아직 안 켠 것을 알아보게)
        return []
    profile = usable_profile(profile)
    today = now.date()
    hour = now.hour
    week_since = (today - dt.timedelta(days=7)).isoformat()
    week_until = (today - dt.timedelta(days=1)).isoformat()
    try:
        hourly = api.stats_breakdown(cid, camps, week_since, week_until, "hh24")
    except NaverAdsError:
        hourly = {}
    days = run_days = 7
    off_today, red = False, day_off(today)
    off_hours: set[int] = set()
    # 네이버 /stats 시간대 나눔이 비거나 거절되면(12월 실측: 모든 계정) 아침 리포트가 상세 보고서로 만든 평소 값을 씀.
    # 예전엔 여기서 빈 값을 받아 '광고비 급증' · '클릭 0' 경보가 조용히 꺼져 있었음
    if hours_read(hourly) < MIN_HOURS_READ and profile and profile.get("hour") \
            and str(profile.get("until", "")) >= (today - dt.timedelta(days=4)).isoformat():
        hourly, days = profile["hour"], int(profile.get("days") or 14)
        run_days = int(profile.get("runDays") or days)      # 광고비는 '광고가 나간 날'끼리 비교, 쉬던 광고가 다시 켜진 날은 급증이 아님
        off_week = profile.get("offWeekdays") or []
        off_hours = {h for h in profile.get("off") or [] if isinstance(h, int)}
        off_today = today.weekday() in off_week or bool(red and {5, 6} & set(off_week))      # 늘 쉬는 요일 · 주말에 쉬는 가게의 공휴일 클릭 0 은 사고가 아님
    by_hour = hours_read(hourly) >= MIN_HOURS_READ
    avg_cost, _ = typical_until(hourly, hour, run_days)
    # 클릭 0 은 성과가 늦게 쌓이는 것을 감안해 '한 시간 전까지'의 평소 클릭과 비교 (밤에 광고를 끄는 곳은 그 시간 평소 클릭이 0이라 자연히 빠짐)
    # 며칠 전에 꺼 둔 시간의 옛 클릭 · 광고비는 '평소'가 아님: 아침 광고를 끈 가게에 '오늘 11시까지 클릭 0'이 2주 동안 매일 울리게 됨 (12-30).
    # 급증은 옛 값을 그대로 둠 (빼면 '평소'가 작아져, 다시 켠 날 급증으로 울림)
    still = {h: v for h, v in hourly.items() if hour_of(h) not in off_hours}
    _, avg_clk = typical_until(still, hour - STATS_DELAY_HOURS, days)
    st = api.stats(cid, camps, today.isoformat(), today.isoformat())
    cost = sum(to_num(v.get("salesAmt")) for v in st.values())
    clk = sum(to_num(v.get("clkCnt")) for v in st.values())
    if live is not None:
        live["cost"] = round(cost)
    out = []
    by_day = [c["nccCampaignId"] for c in every]
    spike = by_hour and avg_cost > 0 and cost >= SPIKE_MIN and cost >= avg_cost * SPIKE_RATIO
    if spike and hours_missing(api, cid, by_day, today, sum(to_num(v.get("salesAmt")) for v in hourly.values()) / run_days):
        out += no_usual_alert(api, cid, by_day, today, hour, cost)
    elif spike:
        out.append({"type": "spike", "level": "높음", "title": f"오늘 {hour}시까지 광고비가 평소의 {cost / avg_cost:.1f}배",
                    "detail": f"오늘 지금까지 {won(cost)} (평소 이 시간까지 {won(avg_cost)}). 입찰가·예산 변경을 확인하세요."})
    elif not by_hour and cost >= SPIKE_MIN:
        out += no_usual_alert(api, cid, by_day, today, hour, cost)
    # 노출 시간을 바꾼 지 사흘이 안 되면 '꺼 둔 시간'으로 아직 못 알아봄: 알림은 그대로 두고(진짜 멈춤일 수 있음) 어제도 이때까지 안 나갔다고 알려 줌
    start = (profile or {}).get("lastStart")
    late = isinstance(start, int) and start >= max(1, hour - STATS_DELAY_HOURS) and str((profile or {}).get("until", "")) == week_until
    if by_hour and not off_today and avg_clk >= STOP_MIN_CLICKS and clk == 0 \
            and no_clicks_for_sure(st) and no_clicks_for_sure(api.stats(cid, camps, today.isoformat(), today.isoformat())):      # 한 번 더 물어 확인
        out.append({"type": "stopped", "level": "높음", "title": f"오늘 {hour}시까지 클릭 0",
                    "detail": f"평소 {hour - STATS_DELAY_HOURS}시까지 클릭이 {round(avg_clk)}번 나는데 오늘은 없습니다. "
                              + (f"오늘은 공휴일({red})입니다. 일부러 쉬시는 것이면 그대로 두셔도 됩니다. 아니라면 " if red else "")
                              + (f"어제도 {start}시에야 광고가 나가기 시작했습니다. 노출 시간을 일부러 바꾸신 것이면 정상입니다. 아니라면 " if late else "") +
                              "비즈머니 소진·검수 보류·캠페인 중지를 확인하세요."})
    full_day = sum(to_num(v.get("salesAmt")) for v in still.values()) / run_days      # 예전엔 14일 합도 7로 나눠 잔액 경보가 두 배 일찍 울림
    if biz is not None and full_day > 0 and biz < full_day * 0.5:
        out.append({"type": "balance", "level": "높음", "title": f"비즈머니 {won(biz)}, 오늘 안에 바닥날 수 있음",
                    "detail": f"평소 하루 광고비 {won(full_day)}의 절반도 안 남았습니다. 바로 충전이 필요합니다."})
    return out


def usable_profile(p) -> dict | None:
    """아침 리포트가 넘긴 평소 값에서 모양이 틀린 칸을 뺌 (한 칸 때문에 그 고객의 점검이 통째로 빠지지 않게). 쓸 것이 없으면 None."""
    hour = p.get("hour") if isinstance(p, dict) else None
    hour = {h: v for h, v in hour.items() if isinstance(v, dict) and is_num(v.get("salesAmt")) and is_num(v.get("clkCnt"))} if isinstance(hour, dict) else {}
    if not hour:
        return None
    count = lambda k: int(to_num(p.get(k)))
    days = count("days") or 14
    return {**p, "hour": hour, "days": days, "runDays": count("runDays") or days,
            **{k: [x for x in p[k] if type(x) is int] if isinstance(p.get(k), list) else [] for k in ("off", "offWeekdays")}}


def no_clicks_for_sure(st: dict[str, dict]) -> bool:
    """오늘 클릭이 정말 0인지. 클릭 수를 못 읽은 줄이 있거나 돈이 나갔으면 '0'이라고 하지 않음 (긴급 알림은 고객에게도 감)."""
    return all(is_num(v.get("clkCnt")) and to_num(v["clkCnt"]) == 0 and to_num(v.get("salesAmt")) == 0 for v in st.values())


def spent(api: NaverAds, cid: str, camps: list[str], today: dt.date, a: int, b: int) -> float:
    """a일 전부터 b일 전까지의 광고비."""
    since, until = ((today - dt.timedelta(days=n)).isoformat() for n in (a, b))
    return sum(to_num(v.get("salesAmt")) for v in api.stats(cid, camps, since, until).values())


def ran_days(api: NaverAds, cid: str, camps: list[str], today: dt.date) -> list[float]:
    """지난 7일 중 광고가 나간 날의 하루 광고비."""
    return [c for c in (spent(api, cid, camps, today, n, n) for n in range(1, 8)) if c > 0]


def hours_missing(api: NaverAds, cid: str, camps: list[str], today: dt.date, hourly_day: float) -> bool:
    """급증으로 보일 때만 확인: 시간대별 값을 다 더해도 실제 하루 광고비의 70%가 안 되면, 시간대가 빠져 '평소'가 작게 나온 것.
    이때는 시간대 대신 하루 전체와 견줌 (2027-01-02, 이상한 답을 섞은 시험에서 거짓 급증이 나와 더함). 확인을 못 하면 그대로 알림."""
    try:
        ran = ran_days(api, cid, camps, today)
    except NaverAdsError:
        return False
    return len(ran) >= 2 and hourly_day < sum(ran) / len(ran) * 0.7


def no_usual_alert(api: NaverAds, cid: str, camps: list[str], today: dt.date, hour: int, cost: float) -> list[dict]:
    """'평소 이 시간' 값이 없는 계정(2주 넘게 쉬던 곳 · 아침 값이 안 넘어온 날)에서 오늘 돈이 나갈 때.
    예전엔 견줄 값이 없다고 그냥 넘어가, 쉬던 광고가 모르는 사이에 켜져도 아무 알림이 없었음 (2027-01-02).
    2주 동안 0원이었으면 '다시 나감'(운영사만), 아니면 나간 날의 하루 전체와 견줌: 아직 하루가 안 끝났으니 시간대 비교보다 느슨해 거짓 경보가 적음."""
    if spent(api, cid, camps, today, 14, 1) <= 0:
        return [{"type": "restart", "level": "주의", "title": f"쉬던 광고가 다시 나가고 있습니다 (오늘 {hour}시까지 {won(cost)})",
                 "detail": "지난 2주 동안 광고비가 0원이던 계정입니다. 일부러 다시 켠 것이면 그대로 두시면 됩니다. 아니라면 켜져 있는 캠페인을 확인해 주세요."}]
    ran = ran_days(api, cid, camps, today)
    usual = sum(ran) / len(ran) if ran else 0
    if len(ran) < 2 or cost < usual * SPIKE_RATIO:      # 하루치만 보고 '평소'라고 하지 않음
        return []
    return [{"type": "spike", "level": "높음", "title": f"오늘 {hour}시까지 광고비가 평소 하루치의 {cost / usual:.1f}배",
             "detail": f"오늘 지금까지 {won(cost)} (지난주 광고가 나간 날 하루 평균 {won(usual)}). 입찰가·예산 변경을 확인하세요."}]


def unless_resting(conf: dict, live: dict, alerts: list[dict]) -> list[dict]:
    """운영사가 콘솔에서 '쉬는 중'으로 표시한 고객은 클릭 0 · 잔액 알림을 뺌. 오늘 광고비가 나갔으면 다시 켠 것이라 그대로 알림."""
    if not conf.get("resting") or to_num(live.get("cost")) > 0:
        return alerts
    return [a for a in alerts if a.get("type") not in ("stopped", "balance")]


def rest_plan_alerts(plan: dict | None, now: dt.datetime, live: dict) -> list[dict]:
    """콘솔에 정해 둔 쉬는 기간 {from: 날짜, to: 날짜T시각}: 끌 때 · 켤 때 · 쉬는데 돈이 나갈 때 운영사에게만 알림.
    등급이 '높음'이 아니라서 고객에게는 가지 않음. live = {cost 오늘 광고비, idle 켜진 캠페인 없음}. 둘 다 없으면 못 읽은 것이라 '안 켜졌다'고 하지 않음."""
    try:
        start, back = dt.date.fromisoformat(plan["from"]), dt.datetime.fromisoformat(plan["to"])
    except (TypeError, KeyError, ValueError):
        return []
    t, today, cost, idle = now.replace(tzinfo=None), now.date(), live.get("cost"), bool(live.get("idle"))
    say = lambda kind, title, detail: [{"type": kind, "level": "주의", "title": title, "detail": detail}]
    if today == start - dt.timedelta(days=1) and t.hour >= 17:
        return say("rest_off", "오늘 밤 12시 전에 광고를 꺼 주세요",
                   f"{start.month}월 {start.day}일부터 쉬기로 정해 둔 고객입니다. 지금 켜져 있는 캠페인을 적어 둔 뒤 끄면, 나중에 같은 것만 다시 켤 수 있습니다.")
    if start <= today < back.date():
        return say("rest_leak", "쉬기로 한 날인데 광고비가 나가고 있습니다",
                   "네이버 광고 화면에서 켜져 있는 캠페인이 남았는지 확인해 주세요.") if to_num(cost) > 0 else []
    if today > back.date() + dt.timedelta(days=3) or not (idle or (cost is not None and to_num(cost) <= 0)):
        return []
    when, how = f"{back.month}월 {back.day}일 {back:%H:%M}", "쉬기 전에 켜져 있던 캠페인만 켜고, 충전금이 남았는지 봐 주세요."
    # 점검은 1시간마다, 아침 분석이 도는 8시대는 쉼 → 8시 반 · 9시에 켤 것도 7시 10분에 미리 알림
    if back - dt.timedelta(minutes=120) <= t < back:
        return say("rest_on", f"광고를 다시 켤 때가 되어 갑니다 ({when})", how)
    # 켜자마자는 광고비가 0원일 수 있어, 켜진 캠페인이 있으면 두 시간은 기다림
    if t >= back + dt.timedelta(hours=0 if idle else 2):
        return say("rest_late", f"다시 켜기로 한 때가 지났는데 광고가 나가지 않습니다 ({when})", how)
    return []


def runaway_candidates(watch: list[dict], stats: dict[str, dict]) -> list[dict]:
    """오늘 키워드별 광고비 · 전환, 홈페이지가 '평소 하루치의 3배 넘게 쓰고 전환 0'인지 다시 확인하고 낮춤."""
    out, blind = [], 0
    for w in watch:
        st = stats.get(w["id"]) or {}
        cost, conv = to_num(st.get("salesAmt")), to_num(st.get("ccnt"))
        if cost > 0 and not is_num(st.get("ccnt")):      # 전환을 못 읽은 것을 '전환 0'으로 보고 낮추지 않음
            blind += 1
        elif cost > 0:
            out.append({"id": w["id"], "today": round(cost), "conv": conv})
    if blind:
        log(f"오늘 전환 수를 못 읽어 그대로 둔 키워드 {blind}개")
    return out


def stop_runaway(dash, api: NaverAds, cid: str, now: dt.datetime) -> dict | None:
    """자동 운영 고객: 오늘 돈 새는 키워드(평소 하루치 3배 넘게 · 전환 0)를 그날만 입찰가 20% 낮춤, 다음 날 아침 원래대로."""
    watch = (dash.call("GET", f"/ads/api/clients/{cid}/watch-items") or {}).get("items") or []
    if not watch:
        return None
    today = now.date().isoformat()
    cands = runaway_candidates(watch, api.stats(cid, [w["id"] for w in watch], today, today))
    if not cands:
        return None
    r = dash.call("POST", f"/ads/api/autopilot/{cid}/runaway", {"items": cands}) or {}
    done = r.get("done") or []
    if not done:
        return None
    saved = sum(max(0, int(d.get("today", 0)) - int(d.get("avg", 0))) for d in done)
    return {"type": "runaway", "level": "주의", "title": f"돈 새는 키워드 {len(done)}개 입찰가를 20% 낮춤 (오늘만)",
            "detail": f"오늘 {now:%H}시까지 평소 하루치의 3배 넘게 썼는데 전환이 0인 키워드입니다 (평소보다 더 쓴 돈 약 {won(saved)}). "
                      "내일 아침 자동 운영이 원래 입찰가로 되돌린 뒤 평소대로 판단합니다."}


def site_down(note: str) -> bool:
    """홈페이지가 5xx 또는 연결 실패, 연동 키 문제(401)와 구분."""
    import re
    m = re.search(r"\(HTTP (\d{3})\)", note or "")
    if m:
        return m.group(1).startswith("5")
    return any(f"({k}" in (note or "") for k in ("URLError", "TimeoutError", "ConnectionError", "RemoteDisconnected"))


def alert_site_down(note: str, now) -> None:
    to = os.environ.get("REPORT_TO", "").strip()
    if not to or not os.environ.get("SMTP_USER"):
        log("홈페이지 오류 알림을 보낼 메일 설정이 없음")
        return
    body = (f"{now:%m/%d %H:%M} 광고 점검이 홈페이지(엔진)에 접속하지 못했습니다.\n{note}\n\n"
            "홈페이지 · 광고 콘솔 · 아침 광고 분석이 함께 멈췄을 수 있습니다. "
            "Cloudflare 의 D1 하루 한도(한국 09시에 풀림)나 최근 배포를 확인해 주세요.")
    try:
        mailer = Mailer(env("SMTP_USER"), env("SMTP_PASS"))
        mailer.send(message(to, f"[긴급] 홈페이지 오류, {now:%m/%d %H}시 광고 점검 실패", f"<pre>{html.escape(body)}</pre>", body), [to])
        mailer.close()
        log("운영사에게 홈페이지 오류 알림 보냄")
    except Exception as e:  # noqa: BLE001, 받는 주소가 공개 로그에 찍히지 않게 종류만
        log(f"홈페이지 오류 알림 메일 실패 {type(e).__name__}")


def main() -> None:
    now = dt.datetime.now(KST)
    state_path = Path(os.environ.get("WATCH_STATE", ".watch-state.json"))
    state, how = vault.read(state_path, "watch")
    today = now.date().isoformat()
    sent_today = set(state.get(today, [])) if isinstance(state, dict) else set()
    if how == "plain":
        vault.write(state_path, state, "watch")
    elif how == "bad":
        # 오늘 누구에게 보냈는지 알 수 없음(연동 키를 오늘 바꾼 날 등): 고객에게 같은 메일이 두 번 가지 않게 오늘은 운영사에게만
        sent_today.add(HOLD_CLIENTS)
        log("오늘 보낸 알림 기록을 열지 못함, 오늘은 고객 메일 없이 운영사에게만 알림")

    dash = Dashboard(env("DASHBOARD_URL"), env("DASHBOARD_TOKEN"))
    web, note = dashboard_accounts()
    if note:
        log(note)
    if site_down(note):
        # 홈페이지(엔진) 자체가 오류, 2026-12-06 밤 D1 한도가 바닥나 7시간 넘게 멈췄는데 아무도 몰랐음.
        # 운영사에게 하루 한 번 알리고, '키가 없다'는 엉뚱한 말 대신 원인을 남기고 끝냄.
        if "site_down" not in sent_today:
            alert_site_down(note, now)
            sent_today.add("site_down")
            vault.write(state_path, {today: sorted(sent_today)}, "watch")
        sys.exit("홈페이지가 오류를 내고 있어 이번 점검은 건너뜀 (운영사에게 알림)")
    if nothing_enabled(os.environ, web, note):
        log("AI 관리가 켜진 광고 계정이 없어 점검할 곳이 없습니다")
        return
    try:
        accounts = load_accounts(make=NaverAds, extra=web)
        configs = (dash.sync_clients([{k: c[k] for k in ("id", "name", "loginId")} for c in accounts.clients],
                                     agency=accounts.agency) or {}).get("clients", {})
    except (NaverAdsError, RuntimeError) as e:
        sys.exit(f"고객 목록을 못 가져옴: {type(e).__name__}")
    # 'AI 관리'가 켜진 모든 고객 (예전엔 메일 발송이 켜진 고객만 봐서, 발송을 아무도 안 켜면 아무도 안 봤음)
    targets = {cid: c for cid, c in configs.items() if is_managed(c)}
    log(f"{now:%H}시 점검, 대상 {len(targets)}곳")

    found: list[tuple[str, dict, dict]] = []
    failed = 0
    now_rows: dict[str, dict] = {}
    profiles = load_profiles()
    log(f"평소 시간대 값 (아침 리포트): {sum(1 for c in targets if c in profiles)}곳")
    for n, (cid, conf) in enumerate(targets.items(), 1):
        if conf.get("autopilot"):
            try:                         # 돈 새는 키워드 막기가 실패해도 이 시간의 다른 점검(급증 · 클릭 0 · 잔액)은 계속
                a = stop_runaway(dash, accounts.api_for(cid), cid, now)
                if a:
                    found.append((cid, conf, a))
            except Exception as e:  # noqa: BLE001
                log(f"{n}번째: 돈 새는 키워드 점검 실패 {type(e).__name__}")
        try:
            row = now_rows.setdefault(str(cid), {})
            seen = check_client(accounts.api_for(cid), cid, now, profiles.get(str(cid)), row)
            for a in unless_resting(conf, row, seen) + rest_plan_alerts(conf.get("restPlan"), now, row):
                if f"{cid}:{a['type']}" not in sent_today:
                    found.append((cid, conf, a))
        except Exception as e:  # noqa: BLE001
            failed += 1
            log(f"{n}번째: 점검 실패 {type(e).__name__}")
    send_live(dash, now_rows)
    # 종류별 개수도 남김 (업체 이름 · 금액은 남기지 않음), 밤마다 같은 종류가 반복되면 거짓 경보인지 바로 보이게
    kinds: dict[str, int] = {}
    for _, _, a in found:
        kinds[a.get("type", "기타")] = kinds.get(a.get("type", "기타"), 0) + 1
    KIND = {"spike": "급증", "restart": "쉬다가 다시 나감", "stopped": "클릭 0", "balance": "잔액", "runaway": "돈 새는 키워드", "rest_off": "쉬기 전날", "rest_leak": "쉬는데 나감", "rest_on": "다시 켤 때", "rest_late": "아직 안 켬"}
    log(f"새 알림 {len(found)}건" + (" (" + " · ".join(f"{KIND.get(k, k)} {n}" for k, n in sorted(kinds.items())) + ")" if kinds else ""))

    mail_failed = send_alerts(found, sent_today, dash, now) if found else False

    state = {today: sorted(sent_today)}          # 오늘 것만 보관
    vault.write(state_path, state, "watch")

    problems = []
    if mail_failed:
        problems.append("긴급 알림 메일을 못 보냄 (다음 시간에 다시 보냄)")
    if targets and failed * 2 >= len(targets):   # 절반 넘게 못 봄 = 네이버 연결 · 열쇠 문제일 가능성, 조용히 '성공'으로 끝내지 않음
        problems.append(f"{len(targets)}곳 중 {failed}곳을 점검하지 못함")
    if problems:
        step_note(problems)
        sys.exit("이번 점검에 문제가 있었습니다: " + " / ".join(problems))


def send_live(dash, rows: dict[str, dict]) -> None:
    """지금 잔액 · 오늘 광고비를 홈페이지에 넘김. 실패해도 이 시간의 알림은 그대로 보냄 (기록에는 곳 수만)."""
    rows = {k: x for k, v in rows.items() if (x := {n: v[n] for n in ("biz", "cost") if n in v})}
    if not rows:
        return
    try:
        dash.call("PUT", "/ads/api/live", {"rows": rows})
        log(f"지금 잔액 전달: {len(rows)}곳")
    except Exception as e:  # noqa: BLE001
        log(f"지금 잔액 전달 실패 {type(e).__name__}")


def step_note(lines: list[str]) -> None:
    """GitHub 실행 화면 요약 칸에 남김 (하루 상태 점검 · 사람이 볼 때)."""
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write("".join(f"- {x}\n" for x in lines))


def send_alerts(found: list[tuple[str, dict, dict]], sent_today: set, dash, now) -> bool:
    """대표님께 한 통 + '높음'은 발송 켜진 고객에게. 보낸 것만 '오늘 보냄'(sent_today)에 적음.
    예전엔 보내기 전에 적어서, 메일 서버가 거절하면(2026-12-08 ~ 09) 그 알림이 그날 다시 오지 않고 사라졌음.
    이제 대표님 메일이 실패하면 적지 않아 다음 시간 점검이 다시 보냄. 실패했으면 True."""
    mailer = Mailer(env("SMTP_USER"), env("SMTP_PASS"))
    report_to = env("REPORT_TO", required=False)
    failed = False
    owner_ok = not report_to
    if report_to:
        body = "\n\n".join(f"[{c.get('name') or cid}] {a['title']}\n{a['detail']}\n{_base(dash)}/ads/r/{c.get('token', '')}"
                           for cid, c, a in found)
        try:
            mailer.send(message(report_to, f"[광고 긴급 알림] {now:%m/%d %H}시, {len(found)}건",
                                f"<pre>{html.escape(body)}</pre>", body), [report_to])
            owner_ok = True
        except Exception as e:  # noqa: BLE001, 공개 로그에 받는 주소가 찍히는 오류 내용을 남기지 않게 (종류만)
            failed = True
            log(f"운영사 알림 메일 실패 {type(e).__name__}")
    for cid, c, a in found:
        if a["type"] == "runaway":                # 이미 한 조치를 알리는 것, 다시 찾아지지 않으므로 기록 대상 아님
            continue
        key = f"{cid}:{a['type']}"
        emails = [e.strip() for e in str(c.get("email", "")).replace(";", ",").split(",") if e.strip()]
        if a["level"] == "높음" and emails and c.get("enabled") and not {f"{key}:client", HOLD_CLIENTS} & sent_today:
            text = f"{a['title']}\n\n{a['detail']}\n\n대시보드: <{_base(dash)}/ads/r/{c.get('token', '')}>"
            try:                                  # 고객 메일은 '리포트 · 메일 발송'을 켠 고객에게만, 하루 한 번
                mailer.send(message(", ".join(emails), f"[광고 확인 필요] {c.get('name', '')} 님 · {a['title']}",
                                    f"<p>{html.escape(a['title'])}</p><p>{html.escape(a['detail'])}</p>"
                                    f"<p><a href=\"{html.escape(_base(dash))}/ads/r/{html.escape(c.get('token', ''))}\">대시보드 보기</a></p>",
                                    text, stop_url(f"{_base(dash)}/ads/r/{c.get('token', '')}")), emails)
                sent_today.add(f"{key}:client")
            except Exception as e:  # noqa: BLE001
                failed = True
                log(f"고객 알림 메일 실패 {type(e).__name__}")
        if owner_ok:
            sent_today.add(key)
    mailer.close()
    return failed


if __name__ == "__main__":
    try:
        main()
    except Exception as e:  # noqa: BLE001
        if not os.environ.get("GITHUB_ACTIONS"):
            raise
        sys.exit(vault.public_trace(e))      # 공개 기록에는 오류 종류와 위치만
