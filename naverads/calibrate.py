"""기준값 자동 조정, 실제로 실행한 조치가 이익을 냈는지 보고 판정 기준을 고객사별로 다듬습니다.

조치 하나의 '성공' = 조치 뒤 하루 평균 이익이 조치 전보다 줄지 않았음
  (감액·끄기: 광고비를 아꼈는데 이익이 그대로거나 늘었으면 성공)
  (증액: 광고비를 더 썼는데 이익이 늘었으면 성공)

조정 규칙 (한 번에 조금씩, 정해진 범위 안에서만)
  감액·끄기 성공률 70%↑ → 더 과감하게: 감액 기준 +0.05 (더 많은 키워드를 감액 추천), 조정폭 +0.05
  감액·끄기 성공률 40%↓ → 더 신중하게: 감액 기준 −0.05, 조정폭 −0.05
  증액 성공률 70%↑     → 증액 기준 −0.1 (조금 덜 좋아도 증액 추천)
  증액 성공률 40%↓     → 증액 기준 +0.1
(2026-12-24 시험에서 이득이 없어 run.AUTO_TUNE 으로 꺼 둠, SIMULATION.md)
범위: 증액 1.1~1.6배 · 감액 0.5~0.85배 · 조정폭 10~30%
고객사 조치가 5건 미만이면 전체 고객사 합계로 판단하고, 전체도 5건 미만이면 그대로 둡니다.
"""

from __future__ import annotations

DEFAULT = {"upRatio": 1.3, "downRatio": 0.7, "step": 0.2}
BOUNDS = {"upRatio": (1.1, 1.6), "downRatio": (0.5, 0.85), "step": (0.1, 0.3)}
MIN_N = 5
CUT_ACTIONS = ("bid_down", "off", "negative")
# 성공률을 셀 때는 입찰가 낮추기만, 손해 키워드를 끄면 그 키워드의 이익은 늘 0 이상이 되어 '성공'으로만 세짐
# (그러면 성공률이 부풀어 기준이 점점 공격적으로 감 · 끈 뒤 다른 키워드로 옮겨 간 매출 손실은 못 봄)
RATE_CUT_ACTIONS = ("bid_down",)
UP_ACTIONS = ("bid_up",)


def _no_sales(a: dict) -> bool:
    """조치 앞뒤 모두 매출이 0 인 항목 (전환 추적 없는 계정 · 안 팔리는 키워드). 이때 이익 = −광고비 라서
    광고비를 줄인 조치는 늘 '성공'으로 세어져 기준이 점점 세게 깎는 쪽으로 가고, '전체 고객사' 합계로 남의 기준까지 밀었음."""
    b, f = a.get("before") or {}, a.get("after") or {}
    return "salesPerDay" in b and "salesPerDay" in f and float(b["salesPerDay"] or 0) <= 0 and float(f["salesPerDay"] or 0) <= 0


def _measured(actions: list[dict]) -> list[dict]:
    return [a for a in actions if a.get("after") and a.get("before")
            and a.get("action") in CUT_ACTIONS + UP_ACTIONS and not _no_sales(a)]


def _success(a: dict) -> bool:
    b, f = a["before"], a["after"]
    return float(f.get("profitPerDay", 0)) >= float(b.get("profitPerDay", 0))


def _rate(actions: list[dict], kinds: tuple[str, ...]) -> tuple[int, float]:
    xs = [a for a in actions if a["action"] in kinds]
    return len(xs), (sum(_success(a) for a in xs) / len(xs) if xs else 0.0)


def _clamp(key: str, v: float) -> float:
    lo, hi = BOUNDS[key]
    return round(min(hi, max(lo, v)), 2)


def tune(current: dict | None, actions: list[dict], pooled: list[dict]) -> dict | None:
    """새 기준 dict (바뀌지 않으면 None). current 는 지금 기준(없으면 기본값)."""
    cur = {**DEFAULT, **{k: v for k, v in (current or {}).items() if k in DEFAULT}}
    mine = _measured(actions)
    src, scope = (mine, "이 고객사") if len(mine) >= MIN_N else (_measured(pooled), "전체 고객사")
    if len(src) < MIN_N:
        return None
    # 같은 근거로 매일 또 조정하지 않도록: 지난 조정 뒤 '새로' 측정된 조치가 5건 쌓였을 때만.
    # (전엔 120일 창 안의 건수를 비교해, 건수가 일정한 고객사는 첫 조정 뒤 영영 다시 조정되지 않았음)
    basis = (current or {}).get("basis") or {}
    last = str(basis.get("lastDoneAt") or "")
    latest = max((str(a.get("doneAt") or "") for a in src), default="")
    if last:
        if sum(1 for a in src if str(a.get("doneAt") or "") > last) < MIN_N:
            return None
    elif basis.get("n") and basis.get("scope") == scope and len(src) < int(basis["n"]) + MIN_N:
        return None             # 예전 형식(날짜 없음) 기준, 같은 범위끼리만 비교
    new = dict(cur)
    n_cut, r_cut = _rate(src, RATE_CUT_ACTIONS)
    n_up, r_up = _rate(src, UP_ACTIONS)
    if n_cut >= MIN_N:
        if r_cut >= 0.7:
            new["downRatio"] = _clamp("downRatio", cur["downRatio"] + 0.05)
            new["step"] = _clamp("step", cur["step"] + 0.05)
        elif r_cut <= 0.4:
            new["downRatio"] = _clamp("downRatio", cur["downRatio"] - 0.05)
            new["step"] = _clamp("step", cur["step"] - 0.05)
    if n_up >= MIN_N:
        if r_up >= 0.7:
            new["upRatio"] = _clamp("upRatio", cur["upRatio"] - 0.1)
        elif r_up <= 0.4:
            new["upRatio"] = _clamp("upRatio", cur["upRatio"] + 0.1)
    if all(abs(new[k] - cur[k]) < 1e-9 for k in DEFAULT):
        return None
    new["basis"] = {"scope": scope, "n": len(src), **({"lastDoneAt": latest} if latest else {}), "cutCount": n_cut, "cutSuccess": round(r_cut, 2),
                    "upCount": n_up, "upSuccess": round(r_up, 2)}
    return new
