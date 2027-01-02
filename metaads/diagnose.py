"""전문가 진단: '얼마 썼고 얼마 벌었나' 다음 질문인 '왜 그런가 · 무엇부터 할까'.

보는 것
  1. 비용 원인   구매(신청) 1건 비용 = 노출 단가 ÷ 클릭률 ÷ 구매율. 두 기간을 견줘 셋 중 무엇이 움직였는지
  2. 학습 상태   메타는 광고세트마다 마지막 큰 수정 뒤 일주일에 약 50건의 결과가 있어야 안정됨 (learning_stage_info)
  3. 소재 등급   같은 사람을 두고 겨룬 다른 광고와 견준 품질 · 반응 · 전환 등급 (노출 500 이상만 나옴)
  4. 자리 · 사람 노출 위치, 나이 · 성별마다 어디서 팔렸는지
  5. 소재 수     광고비가 도는 세트에 소재가 하나뿐인지
  6. 누른 뒤    어느 단계에서 빠지는지, 새 소재를 키울지 끌지 (journey.py)
  7. 목표        구매(신청)가 필요한데 '클릭'을 목표로 돌고 있는지

지키는 것
  - 숫자가 적으면 말하지 않음 (우연을 원인이라고 부르지 않게).
  - 자리 · 나이별 평균 비용이 비싸다고 '빼라'고 하지 않음. 메타는 다음 1건이 가장 싼 곳에 돈을 쓰므로 평균만 보고 빼면
    전체 비용이 오히려 오를 수 있음 (메타 도움말 'breakdown effect').
  - 여기서 나온 할 일은 사람이 보고 정하는 것. 자동 적용 목록(plan)에는 들어가지 않음.
"""

from __future__ import annotations

import datetime as dt
import math

import journey

MIN_RESULTS = 10          # 두 기간 모두 결과가 이만큼은 있어야 비용 원인을 말함
MIN_CHANGE = 0.15         # 1건 비용이 이만큼은 바뀌어야 이야기함
LEARN_WEEKLY = 50         # 메타가 안내하는 학습 완료 기준 (마지막 큰 수정 뒤 일주일)
MIN_RANK_IMP = 500        # 이보다 노출이 적으면 메타가 등급을 주지 않음
MIN_SHARE = 0.05          # 광고비의 이만큼도 안 쓰는 것은 할 일로 올리지 않음
SOLO_SHARE = 0.15

PLACE = {"feed": "피드", "facebook_reels": "릴스", "instagram_reels": "릴스", "reels": "릴스", "instagram_stories": "스토리",
         "facebook_stories": "스토리", "story": "스토리", "stories": "스토리", "instagram_explore": "탐색", "explore": "탐색",
         "instagram_explore_grid_home": "탐색 홈", "marketplace": "마켓플레이스", "video_feeds": "동영상 피드", "search": "검색 결과",
         "instagram_search": "검색 결과", "instream_video": "동영상 중간", "facebook_reels_overlay": "릴스 오버레이",
         "right_hand_column": "오른쪽 칸", "an_classic": "외부 앱", "rewarded_video": "보상형 동영상",
         "messenger_inbox": "받은 메시지함", "messenger_stories": "스토리", "instagram_profile_feed": "프로필 피드", "threads_stream": "피드"}
PLATFORM = {"facebook": "페이스북", "instagram": "인스타그램", "audience_network": "외부 앱 · 사이트", "messenger": "메신저", "threads": "스레드"}
GENDER = {"female": "여성", "male": "남성", "unknown": "성별 모름"}


def _results(r: dict, kind: str, basis: str) -> float:
    a, b = ("lead_click", "lead_view") if kind == "lead" else ("conv_click", "conv_view")
    return r.get(a, 0) + (r.get(b, 0) if basis == "all" else 0)


def _sum(rows: list[dict], kind: str, basis: str) -> dict:
    return {"spend": sum(r["spend"] for r in rows), "imp": sum(r["imp"] for r in rows),
            "clk": sum(r["link_clk"] for r in rows), "n": sum(_results(r, kind, basis) for r in rows)}


def cause(now_rows: list[dict], old_rows: list[dict], kind: str = "sale", basis: str = "click", vat: float = 1.1) -> dict | None:
    """1건 비용이 왜 바뀌었는지. 로그로 나눠 세 원인의 몫을 더하면 전체 변화가 됨."""
    a, b = _sum(now_rows, kind, basis), _sum(old_rows, kind, basis)
    if min(a["n"], b["n"]) < MIN_RESULTS or min(a["clk"], b["clk"], a["imp"], b["imp"]) <= 0 or min(a["spend"], b["spend"]) <= 0:
        return None

    def parts(x):
        return {"cpr": x["spend"] / x["n"] * vat, "cpm": x["spend"] / x["imp"] * 1000 * vat, "ctr": x["clk"] / x["imp"], "cvr": x["n"] / x["clk"]}
    p, q = parts(a), parts(b)
    change = p["cpr"] / q["cpr"] - 1
    if abs(change) < MIN_CHANGE:
        return {"kind": kind, "changed": False, "now": _show(p), "before": _show(q), "change": round(change, 3)}
    share = {"cpm": math.log(p["cpm"] / q["cpm"]), "ctr": -math.log(p["ctr"] / q["ctr"]), "cvr": -math.log(p["cvr"] / q["cvr"])}
    sign = 1 if change > 0 else -1
    main = max(share, key=lambda k: share[k] * sign)
    return {"kind": kind, "changed": True, "worse": change > 0, "main": main, "change": round(change, 3), "now": _show(p), "before": _show(q)}


def _show(p: dict) -> dict:
    return {"cpr": round(p["cpr"]), "cpm": round(p["cpm"]), "ctr": round(p["ctr"], 4), "cvr": round(p["cvr"], 4)}


def cause_text(c: dict | None, old_label: str = "그 전 7일") -> dict | None:
    """원인을 사장님 말로. {title, why, how}"""
    if not c or not c.get("changed"):
        return None
    what = "상담 신청 1건" if c["kind"] == "lead" else "구매 1건"
    rate = "신청" if c["kind"] == "lead" else "구매"
    n, b, up = c["now"], c["before"], c["worse"]
    pct = lambda v: f"{v * 100:.2f}%"       # noqa: E731
    title = f"{what} 비용이 {abs(c['change']) * 100:.0f}% {'올랐습니다' if up else '내렸습니다'} ({b['cpr']:,}원 → {n['cpr']:,}원)"
    why = {"cpm": f"가장 큰 원인은 노출 단가입니다. 1,000번 보여 주는 값이 {old_label} {b['cpm']:,}원에서 {n['cpm']:,}원이 됐습니다.",
           "ctr": f"가장 큰 원인은 클릭률입니다. 본 사람 중 누른 비율이 {old_label} {pct(b['ctr'])}에서 {pct(n['ctr'])}가 됐습니다.",
           "cvr": f"가장 큰 원인은 누른 뒤의 {rate}율입니다. 누른 사람 중 {rate}한 비율이 {old_label} {pct(b['cvr'])}에서 {pct(n['cvr'])}가 됐습니다."}[c["main"]]
    how = {"cpm": "경쟁이 세졌거나 보여 줄 사람이 좁아졌을 때 생깁니다. 타깃을 넓히고 노출 위치를 자동으로 두는지 확인해 주세요. 소재를 바꿔도 이 값은 잘 내려가지 않습니다.",
           "ctr": "소재가 덜 끌리고 있습니다. 첫 3초 장면과 첫 문장이 다른 새 소재를 2~3개 넣어 보세요.",
           "cvr": f"광고가 아니라 누른 뒤 화면의 문제일 때가 많습니다. 가격 · 품절 · 페이지 속도 · 결제(신청) 단계를 먼저 확인해 주세요. 최근 며칠 {rate}는 늦게 잡히기도 해서 3~4일 뒤 한 번 더 봅니다."}[c["main"]] if up else \
          {"cpm": "노출이 싸진 덕이라 시장 상황에 따라 다시 오를 수 있습니다. 지금 설정을 유지합니다.",
           "ctr": "소재가 잘 먹히고 있습니다. 같은 메시지로 다른 모양을 하나 더 준비해 두면 지칠 때 바로 바꿀 수 있습니다.",
           "cvr": "누른 뒤 화면이 잘 설득하고 있습니다. 그 사이 바꾼 가격 · 혜택 · 페이지가 있다면 계속 유지해 주세요."}[c["main"]]
    return {"type": "cause", "title": title, "why": why, "how": how}


def learning(rep: dict, states: list[dict], days: int) -> list[dict]:
    """학습이 끝나지 않거나 결과가 모자란 광고세트. states: 메타의 광고세트 목록 (learning_stage_info 포함)."""
    cost = {a["id"]: a for a in rep.get("adsets") or []}
    total = sum(a["cost"] for a in cost.values()) or 1
    out = []
    for s in states:
        a, info = cost.get(str(s.get("id"))), s.get("learning_stage_info") or {}
        if not a or s.get("effective_status") != "ACTIVE" or a["cost"] / total < MIN_SHARE:
            continue
        if s.get("optimization_goal") in NO_SALE_GOALS:      # 클릭 · 반응이 목표인 세트에 '결과를 더 모으라'는 말은 맞지 않음 (goal_todo 가 말함)
            continue
        if info.get("status") not in ("LEARNING", "FAIL") or a.get("verdict") in ("감액", "중단 검토"):     # 손해 나는 세트에 결과를 더 모으라고 하지 않음
            continue
        n = a.get("leads") if a.get("isLead") else a.get("conv")
        need = round(a["cost"] / n * LEARN_WEEKLY / 7, -3) if n and n >= 5 else None
        out.append({"id": a["id"], "name": a["name"], "campaign": a.get("campaign", ""), "status": info["status"], "lead": bool(a.get("isLead")),
                    "perDay": round(a["cost"] / max(days, 1)), "needPerDay": need})
    return out


def learning_todo(rows: list[dict]) -> dict | None:
    lim = [x for x in rows if x["status"] == "FAIL"]
    if not lim:
        return None
    by: dict[str, list[dict]] = {}
    for x in lim:
        by.setdefault(x["campaign"], []).append(x)
    group = max(by.values(), key=len)
    names = ", ".join(x["name"] for x in (group if len(group) > 1 else lim)[:4])
    x = lim[0]
    need = f" '{x['name']}' 세트는 지금 하루 평균 {x['perDay']:,}원을 쓰는데, 50건을 채우려면 하루 {int(x['needPerDay']):,}원쯤 필요합니다{'' if x['needPerDay'] <= x['perDay'] * 2 else '. 예산만 늘려 채우기는 어렵습니다'}." \
        if x["needPerDay"] and x["needPerDay"] > x["perDay"] else ""
    how = ("같은 캠페인 안에서 비슷한 광고세트를 하나로 합치면 예산을 늘리지 않고도 결과가 한곳에 모입니다." if len(group) > 1 else
           "지역과 나이를 넓히거나, 신청서 질문을 줄여 신청이 더 쉽게 들어오게 하는 방법이 있습니다. 지금 신청 1건 비용이 괜찮다면 그대로 두어도 됩니다." if x.get("lead") else
           "타깃을 넓히거나, 구매보다 자주 일어나는 행동(장바구니 담기 등)을 목표로 잡는 방법이 있습니다. 지금 이익이 나고 있다면 그대로 두어도 됩니다.")
    return {"type": "learning", "title": f"결과가 모자라 학습이 끝나지 않는 광고세트 {len(lim)}개",
            "why": f"메타는 광고세트마다 일주일에 약 {LEARN_WEEKLY}건의 결과가 있어야 누구에게 보여 줄지 안정됩니다: {names}.{need}", "how": how}


CLICK_GOALS = {"LINK_CLICKS": "링크 클릭", "LANDING_PAGE_VIEWS": "페이지 방문"}
NO_SALE_GOALS = {*CLICK_GOALS, "POST_ENGAGEMENT", "PAGE_LIKES", "THRUPLAY", "REACH", "IMPRESSIONS", "AD_RECALL_LIFT", "PROFILE_VISIT", "PROFILE_AND_PAGE_ENGAGEMENT"}
ONLY_SHARE = 0.5
MIN_TODO_COST = 30_000    # 이보다 적게 쓴 계정에는 소재 · 목표 이야기를 하지 않음 (원 계정만)
GOAL_SHARE = 0.2


def quiet(rep: dict) -> bool:
    """새 소재 · 학습 이야기를 할 때가 아닌 계정: 광고가 멈춰 있거나(그것부터), 쓴 돈이 너무 적음."""
    cur = (rep.get("account") or {}).get("currency") or "KRW"
    return any(a.get("type") == "stopped" for a in rep.get("alerts") or []) or (cur == "KRW" and rep["totals"].get("cost", MIN_TODO_COST) < MIN_TODO_COST)


def blind_todo(rep: dict, states: list[dict]) -> dict | None:
    """구매도 신청도 세지 않는데 광고비 대부분이 클릭을 목표로 도는 계정: 무엇을 얻었는지 아무도 모름."""
    if rep["totals"].get("sales") or rep.get("leads"):
        return None
    sets = {a["id"]: a for a in rep.get("adsets") or []}
    total = sum(a["cost"] for a in sets.values())
    bad = [sets[str(s.get("id"))] for s in states if s.get("optimization_goal") in CLICK_GOALS and s.get("effective_status") == "ACTIVE" and str(s.get("id")) in sets]
    if total < MIN_TODO_COST or sum(a["cost"] for a in bad) / total < ONLY_SHARE:
        return None
    return {"type": "goal", "title": "구매나 신청이 아니라 방문만 늘리는 광고입니다",
            "why": f"광고비의 {sum(a['cost'] for a in bad) / total * 100:.0f}%가 '잘 누르는 사람'을 찾는 데 쓰였고, 그 뒤에 샀는지 신청했는지는 잡히지 않습니다.",
            "how": "원하는 것이 구매나 상담이라면 홈페이지에 픽셀을 먼저 달고, 목표가 '판매'나 '잠재 고객'인 캠페인을 작은 예산으로 새로 만들어 견줘 보세요. 방문이 목적이라면 그대로 두어도 됩니다."}


def goal_todo(rep: dict, states: list[dict], kind: str) -> dict | None:
    """사는 사람을 찾아야 하는데 '누르는 사람'을 찾으라고 시킨 광고세트. 구매(신청)가 실제로 잡히는 계정에서만 말함."""
    if not (rep["totals"].get("sales") if kind == "sale" else rep.get("leads")):
        return None
    sets = {a["id"]: a for a in rep.get("adsets") or []}
    total = sum(a["cost"] for a in sets.values()) or 1
    bad = [(sets[str(s.get("id"))], CLICK_GOALS[s["optimization_goal"]]) for s in states
           if s.get("optimization_goal") in CLICK_GOALS and s.get("effective_status") == "ACTIVE" and str(s.get("id")) in sets
           and sets[str(s.get("id"))].get("verdict") not in ("증액", "유지")]
    cost = sum(a["cost"] for a, _ in bad)
    if cost / total < GOAL_SHARE:
        return None
    word, subj, to = ("구매", "구매가", "구매로는") if kind == "sale" else ("신청", "신청이", "신청으로는")
    return {"type": "goal", "title": f"{subj} 아니라 클릭을 목표로 도는 광고세트 {len(bad)}개",
            "why": f"광고비의 {cost / total * 100:.0f}%가 여기에 쓰였습니다: " + ", ".join(f"{a['name']} ({g})" for a, g in bad[:4])
                   + f". 메타는 시킨 대로 잘 누르는 사람을 찾기 때문에 클릭은 싸도 {to} 잘 이어지지 않습니다.",
            "how": f"같은 소재로 목표가 '{word}'인 광고세트를 새로 만들어 작은 예산으로 나란히 돌려 보고, {word} 1건 비용이 싼 쪽을 남기세요. 돌고 있는 세트의 목표를 바로 바꾸면 학습이 처음부터 다시 시작됩니다."}


RANK_KEYS = (("conversion", "conversion_rate_ranking"), ("engagement", "engagement_rate_ranking"), ("quality", "quality_ranking"))


def quality(rep: dict, rows: list[dict]) -> list[dict]:
    """평균보다 낮은 등급을 받은 소재 (광고비를 의미 있게 쓴 것만). 여러 등급이 낮으면 돈에 가까운 것부터 봄."""
    ads = {a["id"]: a for a in rep.get("ads") or []}
    total = sum(a["cost"] for a in ads.values()) or 1
    out = []
    for r in rows:
        a = ads.get(str(r.get("ad_id")))
        if not a or float(r.get("impressions") or 0) < MIN_RANK_IMP or a["cost"] / total < MIN_SHARE:
            continue
        low = [k for k, f in RANK_KEYS if str(r.get(f, "")).startswith("BELOW_AVERAGE")]
        if low:
            out.append({"id": a["id"], "name": a["name"], "adset": a.get("adgroup", ""), "low": low, "cost": a["cost"]})
    return sorted(out, key=lambda x: -x["cost"])


RANK_WHAT = {"conversion": ("누른 뒤 사거나 신청하는 비율", "광고에서 한 약속과 누른 뒤 첫 화면이 같은지, 가격 · 혜택이 바로 보이는지 맞춰 주세요."),
             "engagement": ("누르고 반응하는 비율", "첫 장면과 첫 문장을 바꿔 보세요. 상품보다 손님의 고민을 먼저 꺼내는 쪽이 반응이 좋을 때가 많습니다."),
             "quality": ("보는 사람이 느끼는 품질", "글자가 너무 많거나 과장된 표현, 흐린 이미지가 없는지 확인하고 실제 사용 장면으로 바꿔 보세요.")}


def quality_todo(rows: list[dict]) -> dict | None:
    if not rows:
        return None
    x = rows[0]
    what, how = RANK_WHAT[x["low"][0]]
    more = f" 이런 소재가 모두 {len(rows)}개입니다." if len(rows) > 1 else ""
    return {"type": "quality", "title": f"경쟁 광고보다 약한 소재: {x['name']}",
            "why": f"같은 사람에게 보인 다른 광고와 견줘 '{what}' 등급이 평균보다 낮습니다.{more}", "how": how}


def segments(rows: list[dict], kind: str, basis: str, vat: float, label) -> list[dict]:
    """자리 · 사람별 표. 광고비 큰 순 6줄."""
    by: dict[str, dict] = {}
    for r in rows:
        x = by.setdefault(label(r), {"spend": 0.0, "n": 0.0, "clk": 0.0})
        x["spend"] += r["spend"]; x["n"] += _results(r, kind, basis); x["clk"] += r["link_clk"]
    total = sum(x["spend"] for x in by.values())
    if total <= 0:
        return []
    out = [{"name": k, "cost": round(x["spend"] * vat), "share": round(x["spend"] / total, 3), "clk": round(x["clk"]), "results": round(x["n"]),
            "cpr": round(x["spend"] * vat / x["n"]) if x["n"] >= 1 else None} for k, x in by.items() if x["spend"] > 0]
    return sorted(out, key=lambda x: -x["cost"])[:6]


def place_label(r: dict) -> str:
    plat, pos = str(r.get("publisher_platform", "")), str(r.get("platform_position", ""))
    return f"{PLATFORM.get(plat, plat or '기타')} {PLACE.get(pos, pos.replace('_', ' '))}".strip()


def people_label(r: dict) -> str:
    age = str(r.get("age", ""))
    return f"{GENDER.get(str(r.get('gender', '')), '성별 모름')} {age + '세' if age and age.lower() != 'unknown' else '나이 모름'}"


def solo_todo(rep: dict, recent: list[dict]) -> dict | None:
    """광고비가 도는데 소재가 하나뿐인 광고세트: 그 소재가 지치면 바꿀 것이 없음."""
    by: dict[str, list[dict]] = {}
    for r in recent:
        if r["spend"] > 0:
            by.setdefault(r["adset_id"], []).append(r)
    total = sum(r["spend"] for r in recent) or 1
    ok = {a["id"] for a in rep.get("adsets") or [] if a.get("verdict") in ("증액", "유지")}
    solo = [v[0] for k, v in by.items() if len(v) == 1 and k in ok and v[0]["spend"] / total >= SOLO_SHARE]
    if not solo:
        return None
    return {"type": "solo", "title": f"소재가 하나뿐인 광고세트 {len(solo)}개",
            "why": ("잘 되고 있지만 " if rep["totals"].get("sales") or (rep.get("leads") or {}).get("count") else "") + "지금 소재가 지치면 바로 바꿀 것이 없습니다: " + ", ".join(x["adset"] for x in solo[:4]) + ".",
            "how": "지금 소재와 메시지는 같고 모양이 다른 것(영상 · 사진 · 후기)을 2~3개 더 준비해 주세요."}


def segment_note(rows: list[dict]) -> str:
    """가장 많이 팔린 자리(사람) 한 줄. 결과가 모자라면 빈칸."""
    ok = [x for x in rows if x["results"] >= MIN_RESULTS]
    total = sum(x["results"] for x in rows)
    if not ok:
        return ""
    top = max(ok, key=lambda x: x["results"])
    return f"{top['name']}에서 {top['results'] / total * 100:.0f}%가 나왔습니다 (1건 {top['cpr']:,}원)."


def kind_of(rep: dict) -> str:
    """이 계정에서 보는 '결과': 구매가 있으면 구매, 신청만 있으면 신청."""
    return "sale" if rep["totals"].get("sales") else "lead" if rep.get("leads") else "sale"


def rows_of(rows: list[dict], rep: dict, kind: str) -> list[dict]:
    """그 결과를 목표로 한 광고만 (인지도 · 다른 종류 광고비가 섞이면 1건 비용이 틀어짐)."""
    from analyze_meta import LEAD_OBJECTIVES, NON_SALES
    lead_ids = {a["id"] for a in rep.get("ads") or [] if a.get("isLead")}
    out = []
    for r in rows:
        if r.get("objective") in NON_SALES:
            continue
        is_lead = r.get("objective") in LEAD_OBJECTIVES or r.get("ad_id") in lead_ids
        if is_lead == (kind == "lead"):
            out.append(r)
    return out


def segment_rows(raw: list[dict], rep: dict, kind: str) -> list[dict]:
    """캠페인 단위로 받은 자리 · 사람별 줄에서 같은 종류 캠페인만 (소재 번호가 없어 캠페인으로 가름)."""
    lead_camps = {a.get("campaignId") for a in rep.get("ads") or [] if a.get("isLead")} - {None, ""}
    leadish = [r for r in raw if r.get("campaign_id") in lead_camps]
    return leadish if kind == "lead" else rows_of([r for r in raw if r not in leadish], rep, "sale")


def diagnose(rep: dict, recent: list[dict], prior: list[dict], *, states=(), ranks=(), place=(), people=(), daily=(), basis: str = "click", vat: bool = True) -> dict:
    """리포트 → {todo, cause, learning, quality, place, people, placeNote, peopleNote}. 자료가 없는 칸은 빔."""
    f, kind = (1.1 if vat else 1.0), kind_of(rep)
    track = rep.get("tracking") or {}
    suspect, gaps = bool(track.get("suspect")), track.get("gaps") or []
    half = (dt.date.fromisoformat(rep["period"]["until"]) - dt.timedelta(days=13)).isoformat() if gaps else ""
    daily = [r for r in daily if not any(g["since"] <= r.get("date", "") <= g["until"] for g in gaps)]      # 결과가 잡히지 않던 날은 뺌
    c = None if suspect or any(g["until"] >= half for g in gaps) else cause(rows_of(recent, rep, kind), rows_of(prior, rep, kind), kind, basis, f)      # 추적 고장이면 구매율 이야기는 틀림
    learn, qual = learning(rep, list(states), rep["period"]["days"]), quality(rep, list(ranks))
    pl = segments(segment_rows(list(place), rep, kind), kind, basis, f, place_label)
    pe = segments(segment_rows(list(people), rep, kind), kind, basis, f, people_label)
    sale = rows_of(list(daily), rep, "sale")
    flow = journey.funnel(sale) if sale and not suspect else {}
    lead_ids = {a["id"] for a in rep.get("ads") or [] if a.get("isLead")}
    tests = journey.trials(sale + rows_of(list(daily), rep, "lead"), rep["period"]["since"], lead_ids, basis, f) if daily and not suspect else []
    tests = journey.agree(tests, rep.get("ads") or [])
    todo = [x for x in (blind_todo(rep, list(states)), goal_todo(rep, list(states), kind), flow.get("todo"), cause_text(c) if c and c.get("worse") else None, quality_todo(qual), learning_todo(learn), solo_todo(rep, recent)) if x and not quiet(rep)]
    good = cause_text(c) if c and c.get("changed") and not c.get("worse") else None
    return {"kind": kind, "cause": c, "good": good, "todo": todo, "learning": learn, "quality": qual,
            "funnel": flow.get("steps") or [], "trials": tests, "place": pl, "people": pe, "placeNote": segment_note(pl), "peopleNote": segment_note(pe)}
