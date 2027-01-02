"""리포트의 제안을 메타 광고에 실제로 적용 (안전장치 포함).

바꾸는 것은 세 가지뿐입니다.
  - 하루 예산 올리기 · 내리기 (한 번에 20% 이내). 예산이 걸린 곳에서: 광고세트 예산이면 광고세트, 캠페인 예산이면 캠페인
  - 손해 나는 광고세트 끄기
  - 손해 나는 광고(소재) 끄기
새 광고를 만들거나, 타기팅 · 입찰 · 소재를 고치거나, 꺼진 광고를 켜는 일은 하지 않습니다(되돌리기 제외).

적용 방식(고객사가 고름)
  approve  사람이 리포트를 보고 '적용' 버튼(= apply --yes)을 눌러야 바뀜
  auto     매일 리포트 뒤에 자동으로 바뀜 (아래 안전장치는 똑같이 걸림)
  off      제안만, 적용 안 함

안전장치
  - 지금 켜져 있는(ACTIVE) 것만 건드림
  - 최근 COOLDOWN_DAYS 일 안에 바뀐 것은 건너뜀 (메타가 다시 학습 중일 수 있음)
  - 캠페인은 끄지 않음. 캠페인 예산은 안의 광고세트를 이번에 끄거나, 모두 꺼져 있거나, 최근에 바뀌었거나, 학습 중이면 건드리지 않음
  - 메타가 아직 학습 중(LEARNING)인 광고세트의 예산은 건드리지 않음 (바꾸면 학습이 처음부터 다시 시작될 수 있음)
  - 하루 예산은 한 번에 ±20% 이내, 계정 최소 예산 아래로는 안 내림
  - 한 번에 MAX_CHANGES 건까지
  - 예산 올리는 총액은 (내린 금액 + 전체 예산의 NET_UP_MAX) 까지
  - 바꾸기 전 값을 기록해 그대로 되돌릴 수 있음 (undo)
"""

from __future__ import annotations

import datetime as dt

COOLDOWN_DAYS = 3
MAX_CHANGES = 10
STEP_MAX = 0.2
NET_UP_MAX = 0.1
STEP_MIN = 0.05           # 총액 한도에 맞춰 줄인 폭이 이보다 작으면 바꾸지 않음
MODES = ("off", "approve", "auto")
LIVE_FIELDS = "id,name,status,effective_status,daily_budget,lifetime_budget,updated_time"


def _parse_time(s: str) -> dt.datetime | None:
    try:
        return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M:%S%z")
    except (TypeError, ValueError):
        return None


def _round_budget(x: float, currency: str) -> int:
    return int(round(x, -2)) if currency == "KRW" else int(round(x))


def _act(kind, level, item, why, **kw) -> dict:
    return {"kind": kind, "level": level, "id": item["id"], "name": item["name"],
            "campaign": item.get("campaign", ""), "verdict": item.get("verdict", ""), "why": why,
            "before": None, "after": None, "skip": None, **kw}


def _roas(a: dict) -> float:
    """판단에 쓴 실제 ROAS: 꺼진 · 끌 소재를 뺀 값(runRoas)이 있으면 그 값."""
    return a.get("runRoas") or a.get("realRoas", 0)


def build_plan(rep: dict, live: dict, *, currency: str = "KRW", min_budget: int = 0,
               step: float = STEP_MAX, max_changes: int = MAX_CHANGES, now: dt.datetime | None = None,
               cooldown_days: int = COOLDOWN_DAYS) -> list[dict]:
    """rep: analyze() 결과, live: {id: 메타의 현재 객체}. 실제로 바꿀 항목과 건너뛸 항목(이유)을 모두 돌려줌."""
    now = now or dt.datetime.now(dt.timezone.utc)
    step = min(step, STEP_MAX)
    acts: list[dict] = []
    paused_sets = set()

    for a in rep.get("adsets", []):
        v = a.get("verdict")
        if v == "중단 검토":
            acts.append(_act("pause", "adset", a, "실제 이익이 계속 손해라 광고세트를 끔"))
            paused_sets.add(a["id"])
        elif v in ("증액", "감액"):
            sign = 1 if v == "증액" else -1
            acts.append(_act("budget", "adset", a, f"하루 예산 {'+' if sign > 0 else '-'}{round(step * 100)}% "
                                                   f"(실제 ROAS {round(_roas(a) * 100)}%)",
                             sign=sign, roas=_roas(a)))
    for a in rep.get("ads", []):
        if a.get("verdict") == "중단 검토" and a.get("adgroupId") not in paused_sets:
            acts.append(_act("pause", "ad", a, "이 소재가 계속 손해라 끔 (같은 세트의 다른 소재는 그대로)"))

    # 캠페인 예산(CBO · 어드밴티지 캠페인 예산): 광고세트에는 예산이 없으므로 캠페인의 성과로 캠페인 예산을 조절
    kids: dict[str, list[str]] = {}
    for a in rep.get("adsets", []):
        kids.setdefault(str(a.get("campaignId") or ""), []).append(a["id"])
    parent = {k: c for c, ks in kids.items() for k in ks}

    def camp_budget(cid) -> bool:
        return bool(cid and (live.get(cid) or {}).get("daily_budget"))

    for c in rep.get("campaigns", []):
        v = c.get("verdict")
        if v in ("증액", "감액", "중단 검토") and camp_budget(c["id"]):
            sign = 1 if v == "증액" else -1
            acts.append(_act("budget", "campaign", c, f"캠페인 하루 예산 {'+' if sign > 0 else '-'}{round(step * 100)}% "
                                                      f"(실제 ROAS {round(_roas(c) * 100)}%)",
                             sign=sign, roas=_roas(c)))

    for x in acts:
        obj = live.get(x["id"])
        if not obj:
            x["skip"] = "메타에서 찾을 수 없음"
            continue
        if obj.get("effective_status") != "ACTIVE" or obj.get("status") != "ACTIVE":
            x["skip"] = f"지금 켜져 있지 않음({obj.get('effective_status') or obj.get('status')})"
            continue
        t = _parse_time(obj.get("updated_time", ""))
        if t and cooldown_days and now - t < dt.timedelta(days=cooldown_days):
            x["skip"] = f"최근 {cooldown_days}일 안에 바뀜 · 메타가 다시 학습 중일 수 있어 기다림"
            continue
        if x["level"] == "campaign":
            inside = [live[k] for k in kids.get(x["id"], []) if k in live]
            if inside and not any(o.get("effective_status") == "ACTIVE" for o in inside):
                x["skip"] = "안의 광고세트가 모두 꺼져 있어 돈이 나가지 않음, 예산을 바꿀 필요 없음"
                continue
            if any(k in paused_sets and (live.get(k) or {}).get("effective_status") == "ACTIVE" for k in kids.get(x["id"], [])):
                x["skip"] = "안의 손해 나는 광고세트부터 끄고, 그 결과를 본 뒤 예산을 판단"
                continue
            if cooldown_days and any(ct and now - ct < dt.timedelta(days=cooldown_days)
                                     for ct in (_parse_time(o.get("updated_time", "")) for o in inside)):
                x["skip"] = f"안의 광고세트가 최근 {cooldown_days}일 안에 바뀜 · 결과를 기다림"
                continue
            if any((o.get("learning_stage_info") or {}).get("status") == "LEARNING" and o.get("effective_status") == "ACTIVE" for o in inside):
                x["skip"] = "안의 광고세트를 메타가 아직 학습 중이라 예산을 바꾸지 않고 기다림"
                continue
        if x["kind"] == "pause":
            x["before"], x["after"] = {"status": "ACTIVE"}, {"status": "PAUSED"}
            continue
        if (obj.get("learning_stage_info") or {}).get("status") == "LEARNING":
            x["skip"] = "메타가 아직 학습 중이라 예산을 바꾸지 않고 기다림"
            continue
        if not obj.get("daily_budget"):
            x["skip"] = ("예산이 캠페인에 걸려 있어 캠페인 단위로 판단" if camp_budget(parent.get(x["id"]))
                         else "캠페인 예산(CBO) 또는 기간 예산이라 광고세트 하루 예산을 바꿀 수 없음")
            continue
        cur = int(obj["daily_budget"])
        new = _round_budget(cur * (1 + x["sign"] * step), currency)
        # 최소 예산은 광고세트마다 필요하므로, 캠페인 예산은 안에서 켜진 광고세트 수만큼
        n_on = sum(1 for k in kids.get(x["id"], []) if (live.get(k) or {}).get("effective_status") == "ACTIVE") if x["level"] == "campaign" else 1
        if x["sign"] < 0 and new < max(min_budget * max(n_on, 1), 1):
            x["skip"] = "계정 최소 하루 예산보다 낮아짐"
            continue
        if new == cur:
            x["skip"] = "바뀌는 금액이 너무 작음"
            continue
        x["before"], x["after"] = {"daily_budget": cur}, {"daily_budget": new}

    # 예산 올리는 총액 제한: 내린 돈 + 전체 하루 예산의 NET_UP_MAX
    ok = [x for x in acts if not x["skip"]]
    total = sum(int(o.get("daily_budget") or 0) for o in live.values() if o.get("effective_status") == "ACTIVE")
    freed = sum(x["before"]["daily_budget"] - x["after"]["daily_budget"] for x in ok
                if x["kind"] == "budget" and x["sign"] < 0)
    freed += sum(int((live.get(x["id"]) or {}).get("daily_budget") or 0) for x in ok
                 if x["kind"] == "pause" and x["level"] == "adset")
    room = freed + total * NET_UP_MAX
    for x in sorted((x for x in ok if x["kind"] == "budget" and x["sign"] > 0), key=lambda x: -x["roas"]):
        cur = x["before"]["daily_budget"]
        up = x["after"]["daily_budget"] - cur
        if up > room:
            # 광고세트가 한두 개인 계정은 20%가 늘 한도(전체의 10%)를 넘어 영영 못 늘림: 한도에 맞는 만큼만
            unit = 100 if currency == "KRW" else 1
            fit = int((cur + room + 1e-6) // unit * unit)
            if fit - cur >= cur * STEP_MIN:
                x["after"] = {"daily_budget": fit}
                x["why"] = x["why"].replace(f"+{round(step * 100)}%", f"+{round((fit / cur - 1) * 100)}%", 1)
                up = fit - cur
        if up > room:
            x["skip"] = "오늘 올릴 수 있는 예산 총액을 넘음 (줄인 금액 + 전체의 10%까지)"
            x["before"] = x["after"] = None
        else:
            room -= up

    # 한 번에 MAX_CHANGES 건: 손해를 막는 것(끄기 · 감액)부터
    order = {"pause": 0, "budget": 1}
    ok = sorted((x for x in acts if not x["skip"]), key=lambda x: (order[x["kind"]], x.get("sign", 0)))
    for x in ok[max_changes:]:
        x["skip"] = f"한 번에 최대 {max_changes}건 · 다음 실행 때 다시 판단"
        x["before"] = x["after"] = None
    for x in acts:
        x.pop("sign", None)
        x.pop("roas", None)
    return acts


def fit_moves(rep: dict, live: dict) -> None:
    """광고세트끼리 예산을 옮기라는 제안에서, 예산이 캠페인에 걸린 광고세트는 뺌 (사람이 옮길 수 없음). rep 을 직접 고침."""
    cbo = {a["name"] for a in rep.get("adsets", []) if (live.get(a.get("campaignId")) or {}).get("daily_budget")}
    moves = [m for m in rep.get("budgetMoves") or [] if m["from"] not in cbo and m["to"] not in cbo]
    if len(moves) == len(rep.get("budgetMoves") or []):
        return
    rep["budgetMoves"] = moves
    text = " / ".join(f"{m['from']} → {m['to']} 하루 {round(m['perDay']):,}원" for m in moves[:5])
    rep["insights"] = [{**i, "detail": text} if i.get("type") == "budget" else i
                       for i in rep.get("insights") or [] if moves or i.get("type") != "budget"]


def execute(api, plan: list[dict]) -> list[dict]:
    """계획 중 건너뛰지 않은 것만 실제로 바꿈. 되돌리기용 기록(바꾸기 전 값)을 돌려줌."""
    done = []
    for x in plan:
        if x["skip"] or not x["after"]:
            continue
        try:
            if x["kind"] == "pause":
                api.set_status(x["id"], "PAUSED")
            else:
                api.set_daily_budget(x["id"], x["after"]["daily_budget"])
            x["result"] = "적용됨"
            done.append({"id": x["id"], "name": x["name"], "kind": x["kind"], "level": x["level"],
                         "before": x["before"], "after": x["after"]})
        except Exception as e:  # noqa: BLE001, 한 건 실패해도 나머지는 계속
            x["result"] = f"실패: {getattr(e, 'hint', '') or e}"
    return done


def undo(api, log: list[dict]) -> list[str]:
    """execute() 기록대로 되돌림 (끈 것은 다시 켜고, 예산은 이전 값으로)."""
    out = []
    for x in reversed(log):
        try:
            if x["kind"] == "pause":
                api.set_status(x["id"], "ACTIVE")
            else:
                api.set_daily_budget(x["id"], x["before"]["daily_budget"])
            out.append(f"되돌림: {x['name']}")
        except Exception as e:  # noqa: BLE001
            out.append(f"되돌리기 실패: {x['name']} ({getattr(e, 'hint', '') or e})")
    return out


def describe(x: dict) -> str:
    what = {"campaign": "캠페인", "adset": "광고세트", "ad": "소재"}[x["level"]]
    if x["skip"]:
        return f"건너뜀 · {what} '{x['name']}' · {x['skip']}"
    if x["kind"] == "pause":
        return f"끄기 · {what} '{x['name']}' · {x['why']}"
    b, a = x["before"]["daily_budget"], x["after"]["daily_budget"]
    return f"예산 · {what} '{x['name']}' · 하루 {b:,} → {a:,} · {x['why']}"
