"""실행 계획표, 리포트 곳곳에 흩어진 제안을 '할 일 한 줄'로 모아, 기대 효과(원) 큰 순으로 세웁니다.

사람 마케터가 하는 일: "이번 주 이것부터 하세요. 하면 한 달에 얼마가 아껴집니다. 이건 확실하고 저건 아직 데이터가 적습니다."
이 모듈이 그 말을 숫자로 만듭니다. 줄마다
  무엇을(대상 · 값) · 왜(근거 숫자) · 효과(하루 아낄 돈 / 더 남을 돈 / 더 올 클릭) · 확실도 · 누가(자동 운영 / 직접)
를 답니다. 효과는 어림이며 화면 · 메일에 '어림'이라고 씁니다.
id 는 날마다 같은 제안이면 같게 만들어, 홈페이지가 '며칠째 안 한 제안'을 셀 수 있게 합니다.
"""
from __future__ import annotations

import math
import re
from statistics import NormalDist
from alerts import LOW_BALANCE_DAYS, left_label

SEARCH_TERM_DAYS = 7      # 검색어 보고서 기간 (collect.SEARCH_TERM_DAYS 와 같게)
NEW_KW_MAX = 0.3          # 새 키워드는 적은 돈으로 시험하므로, 지금 클릭의 30% 넘게 늘어난다고 말하지 않음 (한 고객: 월 670번인 계정에 '4,059번 더')
TINY_MONTH = 1000         # 한 달 절약이 이보다 작은 제외 키워드 확인 · 시간대 조정 · 입찰가 낮추기는 할 일로 내지 않음 (65원짜리 할 일이 중요한 일을 가림)
NEW_KW_CTR = 0.02         # AI 새 키워드 클릭 어림에 쓰는 클릭률 (collect.AI_KW_EST_CTR 와 같게)
DOWN_KEEP = 0.6           # 입찰가를 낮추면 광고비가 그 비율만큼 그대로 줄지 않음(순위가 조금 내려가며 클릭 단가가 덜 내려감), 보수적으로
SEG_SHARE = 0.08          # 광고비의 8% 이상 쓰는 구간만
SEG_CPC = 1.3             # 평균보다 클릭당 비용이 30% 이상 비싼 구간
BRAND_COMMON = 3000       # 상호의 월 검색수가 이보다 많으면 흔한 말일 수 있다고 알림
PLAN_MAX = 15
EXP_WEIGHT = 1600        # 확장 검색 할 일의 무게: 광고비의 4분의 3쯤이면 세팅(영향 3 = 900점) 위로
BRAND_TOP = 1.5           # optimize.BRAND_TOP 와 같게

NAVER = "네이버 광고시스템 → "
HOW = {
    "auto": "자동 운영이 켜져 있으면 알아서 합니다 (보고서의 '적용' 버튼으로 바로 할 수도 있습니다)",
    "segment": NAVER + "캠페인 → 광고그룹 → 기본 설정 → 'PC/모바일 입찰 가중치' · '요일/시간대' 에서 비율을 바꿉니다",
    "ext": NAVER + "광고그룹 → 확장소재 탭 → 추가 (아래 'AI 확장소재 초안'을 그대로 써도 됩니다)",
    "quality": NAVER + "광고그룹 → 광고 문구에 이 키워드를 넣고, 연결 페이지가 그 상품을 바로 보여 주는지 확인합니다",
    "budget": NAVER + "캠페인 → 하루 예산 수정",
    "manual": "네이버 광고시스템에서 직접 합니다",
}


# 세팅 점검표 영역 → 이 계획표의 할 일 종류 (같은 영역이 이미 구체적인 할 일로 있으면 점검표 줄은 겹치므로 뺌)
SETUP_KIND = {"제외 키워드": "neg", "광고 문구": "copy", "키워드 구조": "quality", "확장소재": "ext", "예산": "budget",
              "시간대": "segment", "기기별 입찰": "segment"}


HALT_SKIP = {"stop", "down", "up", "neg", "add", "budget", "segment"}      # 광고가 나가고 있어야 뜻이 있는 할 일


DEVICE_API = {"PC": "PC", "모바일": "MOBILE"}
WEIGHT_GROUPS = 5         # 가중치 '적용' 버튼을 달 광고그룹 수 (광고비 큰 순)


def weight_targets(items: list[dict], device: str, w: int) -> tuple[list[dict], float]:
    """기기 가중치를 바꿀 광고그룹, 광고비가 큰 순으로. 홈페이지 '적용'이 이 id 로 리포트에 있는 제안인지 확인함.
    w 는 '목표 가중치'(절대값), 이미 그 이하면 홈페이지가 바꾸지 않음 (같은 제안을 다시 눌러 계속 내려가지 않게).
    둘째 값은 이 광고그룹들이 계정 키워드 광고비에서 차지하는 몫 (효과 어림에 씀)."""
    cost: dict[str, list] = {}
    for it in items:
        gid = it.get("adgroupId") or ""
        if gid.startswith("grp-"):
            c = cost.setdefault(gid, [it.get("adgroup", ""), 0.0])
            c[1] += it.get("cost") or 0
    top = sorted(cost.items(), key=lambda kv: -kv[1][1])[:WEIGHT_GROUPS]
    total = sum(c for _, c in cost.values())
    share = sum(c for _, (_, c) in top) / total if total else 0.0
    return [{"op": "device_weight", "id": f"dev:{gid}|{device}|{w}", "label": f"'{name}' 에 적용"} for gid, (name, _) in top], share


def _sig(words) -> str:
    """묶음 할 일(제외 키워드 n개 등)의 id 꼬리, 내용이 바뀌면 새 할 일로 보아 '며칠째 대기'가 이어지지 않게."""
    import hashlib
    return hashlib.sha1("|".join(sorted(str(w) for w in words)).encode()).hexdigest()[:8]


def _conf(clk: float, min_clicks: float) -> str:
    """판단에 쓴 클릭 수로 확실도, 사람 마케터가 '아직 표본이 적다'고 말하는 기준을 숫자로."""
    m = max(min_clicks or 30, 1)
    return "높음" if clk >= m * 3 else "보통" if clk >= m else "낮음"


def _won(v: float) -> str:
    return f"{round(v):,}원"


def _sells(it: dict, days: int) -> dict:
    """낮추려는 광고가 지금 내는 하루 매출. 아끼는 돈만 말하지 않고 '매출도 줄 수 있다'고 함께 말하려고 실음."""
    s = round((it.get("sales") or 0) / days)
    return {"salesDay": s} if s > 0 else {}


def build_plan(report: dict) -> list[dict]:
    mode = report.get("mode")
    days = max((report.get("period") or {}).get("days") or 14, 1)
    st = report.get("settings") or {}
    min_clk = st.get("minClicks") or 30
    step = st.get("step") or 0.2
    step = step / 100 if step > 1 else step
    tot = report.get("totals") or {}
    acct_cpc = (tot.get("cost") or 0) / tot["clk"] if tot.get("clk") else 0
    profit_mode = mode == "profit"
    known = profit_mode and st.get("marginConfirmed") is not False       # 마진율을 받지 않았으면 임시 마진으로 낸 '남은 돈'을 말하지 않음
    out: list[dict] = []

    def add(pid, kind, title, why, how, conf, save=0.0, gain=0.0, clicks=0.0, extra=None):
        row = {"id": pid, "kind": kind, "title": title, "why": why, "how": "auto" if how == "auto" else "manual",
               "howText": HOW.get(how, how), "confidence": conf,
               "saveDay": round(max(save, 0)), "gainDay": round(max(gain, 0)), "clicksDay": round(max(clicks, 0), 1)}
        if extra:
            row.update(extra)
        out.append(row)

    items = [it for it in report.get("items", []) if it.get("level") == "keyword"]
    # 1) 키워드 끄기 · 낮추기 · 올리기
    for it in items:
        v, cost, clk = it.get("verdict"), it.get("cost") or 0, it.get("clk") or 0
        name, grp = it.get("name", ""), it.get("adgroup", "")
        conf = _conf(clk, min_clk)
        bid, sb = it.get("bid") or 0, it.get("suggestedBid") or 0
        where = f"캠페인 '{it.get('campaign', '')}' → 광고그룹 '{grp}' → 키워드 '{name}'"
        if v == "중단 검토":
            why = f"{days}일 광고비 {_won(cost)} · 클릭 {clk:,}번" + (f" · 남은 돈 {_won(it.get('profit') or 0)}" if profit_mode else "")
            add(f"stop:{it.get('id')}", "stop", f"'{name}' ({grp}) 광고 끄기", why + (f", {it['note']}" if it.get("note") else ""),
                "auto", conf, save=0 if profit_mode else cost / days,       # 이익 계정은 '더 남는 돈'만 (아낀 돈과 겹쳐 두 번 세지 않게)
                gain=(-(it.get("profit") or 0)) / days if profit_mode else 0,
                extra={"where": where, "steps": NAVER + where + " → 상태를 OFF 로",
                       "caution": "끄기 전에 마진율이 맞는지 먼저 확인하세요, 마진이 실제보다 낮게 들어가 있으면 이익 나는 키워드도 손해로 보입니다."})
        elif v == "감액" and cost > 0:
            frac = (1 - sb / bid) if bid and 0 < sb < bid else step
            to = f" {bid:,}원 → {sb:,}원" if bid and 0 < sb < bid else f" {round(step * 100)}% 낮추기"
            add(f"down:{it.get('id')}", "down", f"'{name}' ({grp}) 입찰가{to}",
                f"{days}일 광고비 {_won(cost)} · 클릭 {clk:,}번" + (f" · 평균 {it['rank']}위" if it.get("rank") else "")
                + (f", {it['note']}" if it.get("note") else ""),
                "auto", conf, save=cost / days * frac * DOWN_KEEP,
                extra={**_sells(it, days), "where": where, "steps": NAVER + where + f" → 입찰가를{to.replace(' → ', '에서 ').rstrip()}{'으로' if '→' in to else ''} 바꾸기"})
        elif v == "증액" and clk > 0:
            frac = (sb / bid - 1) if bid and sb > bid else step
            to = f" {bid:,}원 → {sb:,}원" if bid and sb > bid else f" {round(step * 100)}% 올리기"
            add(f"up:{it.get('id')}", "up", f"'{name}' ({grp}) 입찰가{to}",
                (f"{days}일 남은 돈 {_won(it.get('profit') or 0)} · " if known else f"{days}일 광고비 {_won(cost)} · 매출 {_won(it.get('sales') or 0)} · " if profit_mode else "") + f"클릭 {clk:,}번"
                + (f", {it['note']}" if it.get("note") else ""),
                "auto", conf, clicks=clk / days * frac,
                gain=(it.get("profit") or 0) / days * frac * 0.5 if known and (it.get("profit") or 0) > 0 else 0,
                extra={"where": where, "steps": NAVER + where + f" → 입찰가를{to.replace(' → ', '에서 ').rstrip()}{'으로' if '→' in to else ''} 바꾸기"})

    # 1-1) 업체명 키워드가 1~2위 밖, 내 이름을 검색한 손님을 경쟁사에 뺏길 수 있음 (싸고 사려는 손님이라 위로)
    for it in sorted((i for i in items if i.get("brand") and (i.get("rank") or 0) > BRAND_TOP
                      and i.get("verdict") != "중단 검토"), key=lambda i: -(i.get("imp") or 0))[:2]:
        same = next((o for o in out if o["id"] == f"up:{it.get('id')}"), None)
        if same:                           # 이미 '올리기'로 나왔으면 그 줄에 이유만 더함
            same["why"] += f" · 업체명 키워드인데 평균 {it.get('rank')}위, 1위를 지키는 게 좋습니다"
            continue
        add(f"brand:{it.get('id')}", "up", f"업체명 키워드 '{it.get('name')}' 1위 지키기 (지금 평균 {it.get('rank')}위)",
            "업체명을 검색한 손님은 이미 사려는 사람입니다. 1~2위 밖이면 경쟁사 광고가 위에 떠 손님을 가져갈 수 있습니다. "
            "업체명 키워드는 경쟁이 적어 보통 싸게 1위를 지킵니다.",
            NAVER + "키워드 → 입찰가를 '순위별 예상 입찰가'의 1위 값으로", "높음",
            clicks=(it.get("clk") or 0) / days * 0.3)
    # 1-2) 쇼핑검색 상품, 광고비가 크고 광고비에 비해 덜 팔리는 상품은 '끄기' 대신 입찰가부터 (주력 상품이면 매출이 크게 빠짐)
    prods = [p for p in report.get("shoppingProducts") or [] if (p.get("cost") or 0) > 0]
    ptot_sales = sum(p.get("sales") or 0 for p in prods) or 0
    for p in sorted((x for x in prods if x.get("verdict") in ("중단 검토", "감액")), key=lambda x: -(x.get("cost") or 0))[:3]:
        cost, sales = p.get("cost") or 0, p.get("sales") or 0
        where = f"캠페인 '{p.get('campaign', '')}' → 광고그룹 '{p.get('adgroup', '')}' → 상품 '{p.get('name', '')[:30]}'"
        share = sales / ptot_sales if ptot_sales else 0
        add(f"shopdown:{p.get('id')}", "down", f"쇼핑 상품 '{p.get('name', '')[:24]}' 입찰가 20~30% 낮추기",
            f"{days}일 광고비 {_won(cost)} → 매출 {_won(sales)}" + (f" (광고비의 {sales / cost:.1f}배)" if cost else ""),
            "auto", _conf(p.get("clk") or 0, min_clk),
            save=cost / days * 0.25 * DOWN_KEEP,
            extra={**_sells(p, days), "where": where, "apply": [{"op": "bid_down", "id": p.get("id"), "label": "입찰가 낮추기"}], "steps": NAVER + where + " → 입찰가를 지금보다 20~30% 낮게 (예: 500원 → 350~400원)",
                   **({"caution": f"끄지는 마세요, 쇼핑 매출의 {share:.0%}를 이 상품이 만듭니다. 2주 뒤 매출 · 광고비를 보고 다시 판단합니다."}
                      if share >= 0.15 else {})})
    for p in sorted((x for x in prods if x.get("verdict") == "증액"), key=lambda x: -(x.get("sales") or 0))[:2]:
        cost, sales = p.get("cost") or 0, p.get("sales") or 0
        where = f"캠페인 '{p.get('campaign', '')}' → 광고그룹 '{p.get('adgroup', '')}' → 상품 '{p.get('name', '')[:30]}'"
        add(f"shopup:{p.get('id')}", "up", f"쇼핑 상품 '{p.get('name', '')[:24]}' 입찰가 10~20% 올리기",
            f"{days}일 광고비 {_won(cost)} → 매출 {_won(sales)}" + (f" (광고비의 {sales / cost:.1f}배, 잘 팔림)" if cost else ""),
            "auto", _conf(p.get("clk") or 0, min_clk),
            clicks=(p.get("clk") or 0) / days * 0.15,
            extra={"where": where, "apply": [{"op": "bid_up", "id": p.get("id"), "label": "입찰가 올리기"}], "steps": NAVER + where + " → 입찰가를 지금보다 10~20% 높게"})
    # 2) 제외 키워드, 한 줄로 묶음
    neg = report.get("negativeKeywords") or []
    if neg:
        cost = sum(n.get("cost") or 0 for n in neg)
        sure = [n for n in neg if n.get("kind") != "ai"]
        add("neg:" + _sig(n["term"] for n in neg), "neg", (f"제외 키워드 {len(neg)}개 등록: " if sure else f"막을 검색어 후보 {len(neg)}개 확인: ") + ", ".join(n["term"] for n in neg[:5]) + (" 등" if len(neg) > 5 else ""),
            f"최근 {SEARCH_TERM_DAYS}일 이 검색어들로 {_won(cost)}이 나갔고 살 사람이 아닐 " + ("가능성이 큽니다" if sure else "수 있습니다. 우리 손님이 찾을 말이 섞여 있으면 빼고 등록하세요")
            + (f" (AI 판단 {len(neg) - len(sure)}개는 사람이 확인)" if len(sure) < len(neg) else ""),
            "auto", "높음" if sure else "보통", save=cost / SEARCH_TERM_DAYS,
            extra={"terms": [n["term"] for n in neg[:20]]})

    # 3) 새 키워드, 실제 검색어(클릭 확인) · AI 제안(검색수 확인)
    pos = report.get("positiveKeywords") or []
    if pos:
        real = [p for p in pos if p.get("source") != "ai"]
        ai = [p for p in pos if p.get("source") == "ai"]
        # 실제 검색어는 이미 확장 검색 등으로 클릭되고 있음, 등록해도 그만큼 '더' 늘지 않음 (한 달 클릭보다 많은 '더'가 나온 적 있음). 순서를 정할 때만 씀
        now = sum((p.get("clk") or 0) / (p.get("costDays") or SEARCH_TERM_DAYS) for p in real)
        clicks = 0 if not ai else min(sum((p.get("monthly") or 0) / 30 * NEW_KW_CTR for p in ai), max(1, (tot.get("clk") or 0) / days * NEW_KW_MAX))
        parts = []
        if real:
            parts.append(f"손님이 실제로 검색해 클릭한 말 {len(real)}개" + (f" (지금 하루 약 {round(now):,}번 클릭)" if now >= 1 else ""))
        if ai:
            parts.append(f"네이버 연관 검색어에서 고른 말 {len(ai)}개 (월 검색 합계 {sum(p.get('monthly') or 0 for p in ai):,}회)")
        add("add:" + _sig(p["term"] for p in pos), "add", f"새 키워드 {len(pos)}개 등록: " + ", ".join(p["term"] for p in pos[:5]) + (" 등" if len(pos) > 5 else ""),
            " · ".join(parts) + ", 키워드로 등록하면 입찰가를 따로 정하고 성과를 따로 봅니다",
            "auto", "보통" if real else "낮음", clicks=clicks,
            extra={"terms": [p["term"] for p in pos[:20]], "nowDay": now})

    ex = report.get("expansion")
    # 막을 말이 그 돈의 절반이 안 되면 '막기'가 아니라 '골라 등록하기' (막을 말은 9%뿐인데 제목은 '엉뚱한 검색어 막기'였음)
    leak = bool(ex) and (ex.get("wasteCost") or 0) * 2 >= max(1, ex.get("cost") or 0)
    if ex:
        add("exp:" + _sig(t["term"] for t in ex.get("terms") or []), "neg" if leak else "add",
            "확장 검색으로 들어오는 엉뚱한 검색어 막기" if leak else "확장 검색으로 들어온 말 골라 키워드로 등록하기", re.sub("나감$", "나갑니다", ex["title"]) + ". "
            # 막을 말은 바로 옆의 '막을 검색어' 할 일이 말하므로, 골라 등록하는 줄에서는 뺌
            + (ex["detail"] if leak else re.sub(r"막을 말 예\) .*?\. (?=많이 들어온 말)| ?엉뚱한 말은 제외 키워드로 막고.*$", "", ex["detail"])),
            NAVER + ("광고그룹 → 기본 설정 → '확장 검색' · 'AI 확장', 먼저 제외 키워드로 막아 보고, 그래도 새면 끕니다" if leak
                     else "광고그룹 → 키워드 추가에서 우리 손님이 찾을 말만 골라 등록"),
            "보통",      # 막을 말의 돈은 '제외 키워드' 할 일에서 이미 셈, 여기서 절약액을 또 말하지 않음
            extra={"weigh": min(1.0, (ex.get("cost") or 0) / SEARCH_TERM_DAYS / max(1, (tot.get("cost") or 0) / days))})
    for r in (report.get("reach") or [])[:5]:
        if any(o["id"] == f"up:{r['id']}" for o in out):
            continue                       # 이미 '올리기'로 나온 키워드는 겹치지 않게
        add(f"reach:{r['id']}", "up", f"'{r['name']}' ({r['adgroup']}) 노출 늘리기, 순위 올리기 · 예산 확인",
            f"월 검색 {r['monthly']:,}회 중 약 {round(r['share'] * 100)}%에만 보임 (평균 {r['rank']}위, 클릭률 {round(r['ctr'] * 100, 1)}%, 그룹 평균 이상)",
            "auto", "보통", clicks=r.get("clicksDay") or 0)
    # 4) 예산
    for b in report.get("budgetShift") or []:
        add(f"shift:{b.get('fromId')}:{b.get('toId')}", "budget", b["title"], b.get("detail", "") + " (총 광고비는 그대로)",
            "budget", "보통")
    for b in report.get("budgetLimited") or []:
        if b.get("once"):          # 하루만 일찍 멈춘 것은 할 일이 아님 (노출 시간을 새로 정했을 수도 있음)
            continue
        more = "늘리기보다" not in str(b.get("detail"))
        add(f"budget:{b.get('campaignId')}", "budget",
            f"'{b['campaign']}' " + ("하루 예산 늘리기" if more else "입찰가 낮춰 하루 예산 오래 쓰기") if b.get("campaign") and b.get("stopHour") else b.get("title", ""),
            (f"예산이 {b['stopHour']}시쯤 바닥납니다. " if b.get("campaign") and b.get("stopHour") else "") + b.get("detail", ""),
            "budget" if more else NAVER + "이 캠페인의 비싼 키워드 입찰가를 낮추고, 엉뚱한 검색어를 제외 키워드로 등록 (하루 예산은 그대로)", "보통")      # 이유는 '늘리지 말라'인데 방법은 '예산 수정'이던 어긋남

    # 5) 시간대 · 기기, 이익 기준 제안은 리포트 인사이트에서, 전환이 없는 계정은 클릭 단가로
    for x in report.get("insights") or []:
        if x.get("type") in ("hour", "device", "weekday"):
            add(f"seg:{x['type']}:{x['title']}", "segment", _segment_title(x["title"]), x.get("detail", ""), "segment", "보통")
    if not profit_mode:
        bd = report.get("breakdown") or {}
        for kind, label in (("device", "기기"), ("hour", "시간대")):
            rows = bd.get(kind) or []
            if kind == "hour" and rows:
                blk: dict[int, list[float]] = {}
                for r in rows:
                    try:
                        b = int(r["key"]) // 4
                    except (TypeError, ValueError):
                        continue
                    if int(r["key"]) in (report.get("offHours") or []):      # 지금은 안 나가는 시간에 가중치를 권하지 않음
                        continue
                    a = blk.setdefault(b, [0.0, 0.0])
                    a[0] += r.get("cost") or 0; a[1] += r.get("clk") or 0
                rows = [{"key": f"{b * 4}~{b * 4 + 3}시", "cost": a[0], "clk": a[1]} for b, a in sorted(blk.items())]
            total, clk_t = sum(r.get("cost") or 0 for r in rows), sum(r.get("clk") or 0 for r in rows)
            if total <= 0 or clk_t <= 0 or len(rows) < 2:
                continue
            avg = total / clk_t
            for r in rows:
                c, k = r.get("cost") or 0, r.get("clk") or 0
                # 클릭 몇 번이 우연히 비쌌던 구간은 뺌 (클릭마다 값의 흔들림은 넉넉히 60%로, 구간이 여럿이면 그만큼 엄하게)
                line = NormalDist().inv_cdf(1 - 0.05 / (2 * len(rows)))
                if k and c / total >= SEG_SHARE and c / k >= avg * SEG_CPC and c / k * math.exp(-line * 0.6 / math.sqrt(k)) >= avg:
                    w = max(70, min(90, round(avg / (c / k) * 100 / 10) * 10))     # 한 번에 30% 넘게 내리지 않음
                    dev = DEVICE_API.get(r["key"]) if kind == "device" else None
                    targets, share = weight_targets(items, dev, w) if dev else ([], 1.0)
                    add(f"cpc:{kind}:{r['key']}", "segment", f"{label} '{r['key']}' 입찰 가중치 {w}% 로 낮추기",
                        f"이 구간 클릭 1번에 {_won(c / k)}, 평균 {_won(avg)}보다 비쌈 ({days}일 광고비 {_won(c)})",
                        "segment", _conf(k, min_clk), save=c / days * (1 - w / 100) * DOWN_KEEP * share,   # 버튼이 닿는 광고그룹 몫만
                        extra={"apply": targets} if targets else None)

    # 6) 광고 문구 · 품질 · 확장소재
    for t in report.get("adTests") or []:
        add(f"ab:{t.get('loserAdId')}", "copy", f"'{t.get('adgroup')}' 덜 눌리는 문구 끄기: '{t.get('loser')}'",
            f"이 문구 클릭률 {round((t.get('loserCtr') or 0) * 100, 2)}%, 더 잘 눌리는 문구 {round((t.get('winnerCtr') or 0) * 100, 2)}%"
            f" (확실도 {round((t.get('confidence') or 0) * 100)}%)", "auto", "높음")
    # 돈 많이 쓰는 것부터 다섯, 나머지는 리포트 표에. 고칠 방법이 같은 키워드는 한 줄로 묶고, 한 달 몇백 원 쓰는 키워드는 내지 않음 (12-25: 같은 문장 다섯 줄 · 77원짜리 할 일)
    offs = {o["id"].split(":", 1)[1] for o in out if o["kind"] == "stop"}
    low = [q for q in report.get("lowQuality") or [] if (q.get("cost") or 0) / days * 30 >= TINY_MONTH and str(q.get("id")) not in offs][:5]
    by_fix: dict[str, list[dict]] = {}
    for q in low:
        by_fix.setdefault(q.get("fix") or "", []).append(q)
    for fix, qs in by_fix.items():
        spent = f"({days}일 광고비 {_won(sum(q.get('cost') or 0 for q in qs))})"
        if len(qs) == 1:
            add(f"qi:{qs[0].get('id')}", "quality", f"'{qs[0].get('name')}' 네이버 품질 점수 올리기 (지금 10점 중 {qs[0].get('qi')}점)", f"{fix} {spent}", "quality", "보통")
        else:
            add("qi:" + _sig(q.get("id") for q in qs), "quality", f"키워드 {len(qs)}개 네이버 품질 점수 올리기: " + ", ".join(f"{q.get('name')} {q.get('qi')}점" for q in qs),
                f"{fix.replace('이 키워드가', '이 키워드들이').replace('이 키워드 내용', '각 키워드 내용')} {spent}", "quality", "보통")
    for x in report.get("structure") or report.get("insights") or []:
        if str(x.get("title", "")).startswith("뜻이 다른 키워드가 섞인"):
            add("split:" + _sig([x["title"]]), "quality", "광고그룹 나누기: " + x["title"], x.get("detail", ""),
                NAVER + "캠페인 → 새 광고그룹 만들기 → 묶음의 키워드를 옮기고, 제목에 그 묶음의 핵심어를 넣은 문구를 새로 씁니다", "보통")
            break
    ext = report.get("extensionIdeas") or []
    if ext:
        add("ext:" + _sig(e["adgroup"] for e in ext), "ext", f"확장소재 붙이기: " + ", ".join(e["adgroup"] for e in ext[:3]) + (" 등" if len(ext) > 3 else ""),
            "확장소재(전화 · 홍보문구 · 서브링크)가 붙으면 광고가 커져 클릭률이 오릅니다", "ext", "보통",
            extra={"apply": [{"op": "add_ext", "id": f"ext:{e['adgroupId']}", "label": f"'{e['adgroup'][:12]}' 홍보문구 등록"}
                             for e in ext if e.get("adgroupId") and e.get("promo")][:3],
                   "steps": NAVER + "광고그룹 → 확장소재 탭 → 추가 → 종류를 고르고 아래 초안을 넣기: "
                            + " / ".join(f"{e['adgroup']} {n}: {e[f][0]}" for e in ext for f, n in (("promo", "홍보문구"), ("titles", "추가제목"), ("extras", "추가설명")) if e.get(f))[:300]})

    # 0) 비즈머니가 곧 바닥남, 광고가 멈추면 다른 할 일이 다 소용없으므로 맨 위
    bal = next((a for a in report.get("alerts") or [] if a.get("type") == "balance"), None)
    if bal and (bal.get("daysLeft") or 0) < LOW_BALANCE_DAYS:      # 경고는 뜨는데 할 일에는 없던 틈 (2~3일치)
        d, gone = bal.get("daysLeft") or 0, bal.get("stoppedDays") or 0
        add("money:bizmoney", "money", f"비즈머니 충전, 잔액 {_won(bal.get('bizmoney') or 0)}" + ("" if gone or d < 0.1 else f", {left_label(d)}"),
            f"충전금이 바닥나 광고가 {gone}일째 나가지 않고 있습니다 (평소 하루 광고비 {_won(bal.get('avgCost') or 0)})" if gone else
            f"하루 평균 광고비 {_won(bal.get('avgCost') or 0)}, " + ("광고가 이미 멈췄거나 곧 멈춥니다" if d < 0.1 else "오늘 안에 광고가 멈출 수 있습니다" if d < 1 else "내일쯤 광고가 멈출 수 있습니다" if d < 2 else f"{int(d)}~{int(d) + 1}일 안에 광고가 멈출 수 있습니다"),
            "manual", "높음", extra={"urgent": True, "where": "네이버 광고시스템 오른쪽 위 '비즈머니'",
                                     "steps": "비즈머니 → 충전하기. '자동 충전'을 켜 두면 잔액이 떨어질 때마다 알아서 채워져 다시 멈추지 않습니다."})

    halt = next((a for a in report.get("alerts") or [] if a.get("type") == "stopped"), None)
    if halt:
        low = halt.get("cause") == "balance"
        add("money:bizmoney" if low else "resume:account", "money" if low else "resume",
            f"비즈머니 충전, 잔액 {_won(halt.get('bizmoney') or 0)}" if low else "광고 다시 켜기", halt["title"], "manual", "높음",
            extra={"urgent": True, "where": "네이버 광고시스템" + (" 오른쪽 위 '비즈머니'" if low else ""), "steps": halt.get("detail", "")})

    # 7) 세팅 점검표의 할 일 (전환 추적 · 예산 없음 등), 돈으로 못 재지만 영향이 큰 것
    have = {o["kind"] for o in out}
    if halt or (bal and bal.get("stoppedDays")):                               # 멈춘 광고의 입찰가 · 예산 · 시간대는 지금 바꿔도 달라질 게 없음, 다시 켜는 것과 세팅만 남김
        out = [o for o in out if o["kind"] not in HALT_SKIP]
        have |= HALT_SKIP
    platform = (report.get("tracking") or {}).get("status") == "platform"
    for r in (report.get("setupPlan") or {}).get("items", []):
        if platform and r.get("area") == "전환 추적":      # 플레이스 · 블로그로 가는 광고: 붙일 수 없는 코드를 '가장 큰 할 일'로 올리지 않음 (12-24, 8곳). 점검표에는 그대로 남음
            continue
        if r.get("status") != "todo" or SETUP_KIND.get(r.get("area")) in have:   # 위에서 이미 구체적인 할 일로 나온 영역은 빼기
            continue
        if report.get("lowQuality") and not low and "품질 점수가 낮은 키워드" in str(r.get("title")):      # 한 달 몇백 원짜리뿐이면 점검표에만
            continue
        if not any(o["title"] == r.get("title") for o in out):
            title, why = _setup_task(r)
            extra = {"impact": r.get("impact", 2)}
            from insights import topic
            bk = report.get("brandKeyword") or {}
            if bk.get("term") and bk.get("adgroupId") and title == "업체명 키워드 등록하기":
                extra["apply"] = [{"op": "add_keyword", "id": f"pos:{bk['adgroupId']}|{bk['term']}", "label": f"'{bk['term']}' 등록"}]
                m = bk.get("monthly") or 0
                why += (f". '{bk['term']}'{topic(bk['term'])[len(bk['term']):]} 네이버에서 한 달에 약 {m:,}번 검색됩니다" if m else "") + (
                    ". 이름이 다른 뜻으로도 쓰이는 흔한 말이면 다른 것을 찾는 사람도 누르니 등록하지 마세요" if m >= BRAND_COMMON else "")
            add(f"setup:{r.get('area')}:{r.get('title')}", "setup", title, why, r.get("action") or "", "높음", extra=extra)

    # 끄라고 한 키워드에 '품질 올리기 · 입찰가 바꾸기 · 노출 늘리기'를 함께 말하지 않음 (서로 어긋나는 지시)
    stopped = {o["id"].split(":", 1)[1] for o in out if o["kind"] == "stop"}
    out = [o for o in out if not (o["kind"] in ("quality", "down", "up") and ":" in o["id"] and o["id"].split(":", 1)[1] in stopped)]

    out = [o for o in out if not ((o["id"].startswith("neg:") or o["kind"] in ("segment", "down")) and 0 < o["saveDay"] * 30 < TINY_MONTH)]
    out = _merge_same(out, report)

    def score(o):
        v = o["gainDay"] + o["saveDay"] + (o["clicksDay"] + o.pop("nowDay", 0)) * acct_cpc * 0.5
        if o.pop("urgent", False):
            return 1e12
        v += o.pop("weigh", 0) * EXP_WEIGHT      # 계정 광고비의 큰 몫이 등록 안 한 말로 나가면 작은 세팅보다 먼저 (예전엔 늘 0점이라 맨 아래)
        if o["kind"] == "setup":                # 돈으로 못 재는 세팅, 전환 추적처럼 영향이 아주 큰 것(5)만 맨 위로
            v += 1e6 if o.get("impact", 2) >= 5 else o.get("impact", 2) * 300
        return v * {"높음": 1.0, "보통": 0.8, "낮음": 0.5}[o["confidence"]]
    out.sort(key=score, reverse=True)
    for o in out:
        o.pop("impact", None)
        o["effect"] = effect_text(o)
    return out[:PLAN_MAX]


# 세팅 점검의 '상태'(무엇이 문제인지)를 할 일(무엇을 하면 되는지)로 바꾸는 표: 점검 제목 → (할 일 제목, 왜)
SETUP_DO = [
    (r"네이버 검수에서 막혀 노출되지 않는 항목 (\d+)개", r"검수에서 막힌 광고 \1개 고쳐서 다시 신청하기", "네이버 검수에서 막혀 지금 손님에게 보이지 않습니다"),
    (r"전환 추적이 없어 .*", "구매 · 문의를 세는 추적 코드 달기", "지금은 구매 · 문의를 세지 못해 어떤 키워드가 돈이 되는지 알 수 없습니다. 클릭 효율로만 판단하고 있습니다"),
    (r"광고 문구가 하나뿐인 광고그룹 (\d+)개", r"광고 문구 하나 더 넣기 (광고그룹 \1개)", "문구가 하나뿐이라 어떤 말이 더 잘 눌리는지 비교할 수 없습니다"),
    (r"확장소재가 한 종류뿐인 광고그룹 (\d+)개", r"확장소재 종류 늘리기 (광고그룹 \1개)", "사진 · 링크 같은 확장소재가 한 종류뿐입니다. 2~3종류를 함께 쓰면 광고가 더 크게 보입니다"),
    (r"확장소재가 하나도 없는 광고그룹 (\d+)개", r"확장소재 붙이기 (광고그룹 \1개)", "사진 · 링크 같은 확장소재가 없어 광고가 작게 보입니다"),
    (r"하루 예산이 없는 캠페인 (\d+)개", r"하루 예산 정하기 (캠페인 \1개)", "하루 한도가 없어 광고비가 갑자기 많이 나갈 수 있습니다"),
    (r"제외 키워드 후보 (\d+)개", r"막을 검색어 확인하기 (\1개)", "살 사람이 아닐 수 있는 검색어로 광고비가 나갔습니다"),
    (r"확실히 덜 눌리는 문구 (\d+)개", r"덜 눌리는 광고 문구 바꾸기 (\1개)", "같은 광고그룹의 다른 문구보다 확실히 덜 눌립니다"),
    (r"네이버 품질 점수가 낮은 키워드 (\d+)개", r"네이버 품질 점수 올리기 (키워드 \1개)", "점수가 낮으면 같은 자리에 나가는 데 돈이 더 듭니다"),
    (r"같은 키워드가 여러 광고그룹에 (\d+)개", r"겹친 키워드 정리하기 (\1개)", "같은 키워드가 여러 광고그룹에 들어 있습니다"),
    (r"뜻이 다른 키워드가 섞인 광고그룹 (\d+)개", r"광고그룹 나누기 (\1개)", "뜻이 다른 키워드가 한 광고그룹에 섞여 문구가 잘 맞지 않습니다"),
    (r"업체명 키워드가 등록돼 있지 않음", "업체명 키워드 등록하기", "우리 이름을 검색한 손님을 다른 업체 광고에 뺏길 수 있습니다"),
    (r"새벽\(0~5시\) 광고비가 (\S+)입니다", "새벽(0~5시) 광고 줄이기", r"새벽 광고비가 전체의 \1입니다"),
    (r"(\S+) 클릭이 (\S+)보다 (\S+)배 비쌉니다", r"\1 입찰가 낮추기", r"\1 클릭이 \2보다 \3배 비쌉니다"),
    (r"(\S+)요일에는 광고가 나가지 않습니다.*", r"\1요일 광고 설정 확인하기", r"최근 \1요일마다 광고비가 0원이었습니다. 일부러 끄신 것이면 그대로 두셔도 됩니다"),
    (r"연락 버튼이 없는 페이지 (\d+)곳", r"광고 페이지에 연락 버튼 달기 (\1곳)", "광고를 누르고 들어온 손님이 연락할 버튼이 없습니다"),
    (r"전화 걸기 버튼이 없는 페이지 (\d+)곳", r"광고 페이지에 전화 걸기 버튼 달기 (\1곳)", "휴대폰 손님이 눌러서 바로 전화할 버튼이 없습니다"),
    (r"광고 키워드 내용이 안 보이는 페이지 (\d+)곳", r"광고 페이지에 키워드 내용 넣기 (\1곳)", "손님이 검색한 내용이 광고 페이지에 보이지 않습니다"),
]


def _merge_same(out: list[dict], report: dict) -> list[dict]:
    """이름만 다르고 같은 일인 줄을 하나로: 할 일이 실제보다 많아 보이지 않게.
    ① 확장 검색의 엉뚱한 말 막기 + 막을 검색어 확인 ② 확장 검색에서 골라 등록 + 새 키워드 등록 ③ 업체명 키워드 등록 + 새 키워드에 업체명이 있음."""
    from insights import topic
    from place import is_own
    neg, new, exp = (next((o for o in out if o["id"].startswith(p)), None) for p in ("neg:", "add:", "exp:"))
    ex, gone = report.get("expansion") or {}, []
    into = exp and (neg if exp["kind"] == "neg" else new)
    if into:
        skip = {*(into.get("terms") or []), *(n["term"] for n in report.get("negativeKeywords") or [])}      # 막을 말을 등록하라고 하지 않게
        more = [t["term"] for t in ex.get("terms") or [] if t["term"] not in skip][:3]
        into["why"] += f". 확장 검색을 켠 광고그룹은 광고비의 {ex.get('share') or 0:.0%}가 등록 안 한 검색어로 나갑니다"
        if into is new and more:
            into["why"] += f". 이 밖에 많이 들어온 말: {', '.join(more)}. 우리 손님이 찾을 말이면 함께 등록하세요"
        elif into is neg:
            into["why"] += ". 막은 뒤에도 계속 새면 광고그룹 설정에서 확장 검색을 끄세요"
        into["weigh"] = exp.get("weigh", 0)
        gone.append(exp["id"])
    names = [n for n in ((report.get("client") or {}).get("name"), *(report.get("placeNames") or []), report.get("siteName")) if n]
    brand = next((o for o in out if o["id"].startswith("setup:") and o["title"] == "업체명 키워드 등록하기"), None)
    own = [t for t in (new or {}).get("terms") or [] if is_own(t, names)]
    if brand and own:
        new["why"] += f". '{own[0]}'{topic(own[0])[len(own[0]):]} 우리 이름을 찾는 말이라 꼭 등록하세요, 비워 두면 다른 업체 광고에 손님을 뺏길 수 있습니다"
        gone.append(brand["id"])
    return [o for o in out if o["id"] not in gone]


def _setup_task(r: dict) -> tuple[str, str]:
    """점검 줄 → (할 일 제목, 왜). '무엇이 문제'만 적힌 제목은 사장님이 무엇을 해야 할지 알기 어려움.
    한 줄에 두 가지가 이어져 있으면 나눠서 바꾸고, 하나라도 모르는 말이면 예전처럼 그대로 보여 줌."""
    area, title = str(r.get("area") or ""), str(r.get("title") or "")
    titles, whys = [], []
    for part in title.split(" · ") if not re.match(r"[가-힣]( · [가-힣])*요일에는", title) else [title.replace(" · ", "·")]:
        for pat, do, why in SETUP_DO:
            m = re.fullmatch(pat, part)
            if m:
                titles.append(m.expand(do))
                whys.append(m.expand(why))
                break
        else:
            return (title if area and area in title else f"{area}, {title}"), ""      # '전환 추적, 전환 추적이 없어 …' 처럼 같은 말을 두 번 하지 않게
    return " · ".join(titles), ". ".join(whys)


def _segment_title(title: str) -> str:
    """'요일: 화요일은 평균보다 효율이 낮음' → '화요일 입찰가 낮추기'."""
    m = re.fullmatch(r"[^:]+: (.+)[은는] 평균보다 (효율이 낮음|잘 됨)", title)
    return f"{m[1]} 입찰가 {'낮추기' if m[2] == '효율이 낮음' else '높이기'}" if m else title


def effect_text(o: dict) -> str:
    """한 달 기준 어림 효과 한 마디."""
    if o.get("gainDay"):
        return f"한 달 약 {_won(o['gainDay'] * 30)} 더 남음 (어림)"
    if o.get("saveDay"):
        return f"한 달 약 {_won(o['saveDay'] * 30)} 절약 (어림)"
    if o.get("clicksDay"):
        return f"한 달 클릭 약 {round(o['clicksDay'] * 30):,}번 더 (어림)"
    return ""
