"""메타 적용 효과: 홈페이지에서 사람이 승인해 반영한 변경(예산 · 끄기)이 실제로 도움이 됐는지.

바꾼 대상(광고세트 · 소재) 하나의 성과를 '바꾸기 전 N일' 대 '바꾼 뒤 N일'로 견줍니다.
N = 바꾼 뒤 지난 날수(최대 14일). 7일이 안 됐으면 아직 재지 않습니다. 바꾼 날 자체는 양쪽에서 뺍니다.

- 구매가 잡히는 계정: 실제 이익(매출 × 마진율 - 광고비)의 변화로 판정
- 구매가 안 잡히는 계정: 예산은 클릭 1번당 광고비 변화, 끄기는 아낀 광고비로 판정
- 상담 신청 광고는 신청 1건 가치(per_lead)를 매출로 쳐서 똑같이 판정 (예전엔 신청을 세지 않아 늘리면 늘 '나빠짐'이었음)
- 계정 광고가 3일 넘게 통째로 멈춘 날은 빼고, 광고가 나간 날끼리 견줌 (naverads/idle_days.py)
- 차이가 우연히 날 수 있는 만큼이면 luck 표시: 화면 · 메일은 단정하지 않음. 판정은 그대로 둠.
  (자동 운영이 늘린 예산을 되돌리는 것까지 미루면, 더 써도 안 팔리는 계정이 크게 손해였음)
경쟁 · 계절 · 다른 변경이 섞일 수 있어 참고용입니다.
"""
from __future__ import annotations

import datetime as dt
import sys
from dataclasses import replace
from pathlib import Path

sys.path.append(str(Path(__file__).resolve().parents[1] / "naverads"))
from idle_days import halted_days, share, span  # noqa: E402

MARGIN_LOW, MARGIN_HIGH = 15.0, 60.0      # 마진율을 모를 때 잡아 보는 값 (analyze_meta 와 같음)
MIN_DAYS = 7
MAX_DAYS = 14
MAX_ACTIONS = 30
SAME_PCT = 0.05          # 이익 변화가 바꾸기 전 광고비의 5% 안이면 '비슷'
SAME_MIN = 5_000         # 또는 5천원 안이면 '비슷'
LEAD_OBJECTIVES = {"OUTCOME_LEADS", "LEAD_GENERATION"}      # analyze_meta 와 같음
LUCK_Z = 1.28            # 달라진 것이 없어도 우연히 이만큼 차이 날 확률이 한쪽으로 10%
CPC_PCT = 0.10           # 클릭당 광고비가 10% 넘게 오르내려야 판정


def windows(done_at: str, today: dt.date) -> tuple[str, str, str, str, int] | None:
    """(전 시작, 전 끝, 후 시작, 후 끝, 날수). 한국 날짜 기준, 어제까지."""
    try:
        done = dt.datetime.fromisoformat(str(done_at).replace("Z", "+00:00"))
    except ValueError:
        return None
    if done.tzinfo is None:
        done = done.replace(tzinfo=dt.timezone.utc)
    d = (done + dt.timedelta(hours=9)).date()
    last = today - dt.timedelta(days=1)
    n = min(MAX_DAYS, (last - d).days)
    if n < MIN_DAYS:
        return None
    return ((d - dt.timedelta(days=n)).isoformat(), (d - dt.timedelta(days=1)).isoformat(),
            (d + dt.timedelta(days=1)).isoformat(), (d + dt.timedelta(days=n)).isoformat(), n)


def _profit(w: dict, s) -> float:
    m = s.margin / 100
    return w["sales"] * (1 - s.organic / 100) * (1 - getattr(s, "refund", 0) / 100) * m - w["cost"] * (1.1 if s.vat else 1)


def lucky(gain: float, before: dict, after: dict, s) -> bool:
    """예산을 바꾼 앞뒤 차이가 우연히 날 수 있는 만큼인지. 결과 n건은 우연만으로도 √n 만큼 오르내림."""
    n = before.get("conv", 0) + after.get("conv", 0)
    if n <= 0:
        return False
    each = (before["sales"] + after["sales"]) / n * (1 - s.organic / 100) * (1 - getattr(s, "refund", 0) / 100) * s.margin / 100
    return abs(gain) < LUCK_Z * each * n ** 0.5


def judge(kind: str, before: dict, after: dict, s, profit_mode: bool) -> tuple[float, str]:
    """(gain, 판정). gain: 이익 모드면 이익 변화, 아니면 아낀 광고비(예산은 같은 클릭을 산 값 기준)."""
    if profit_mode:
        band = max(SAME_MIN, before["cost"] * SAME_PCT)

        def at(st):
            g = _profit(after, st) - _profit(before, st)
            return round(g), ("비슷" if abs(g) < band else "좋아짐" if g > 0 else "나빠짐")
        gain, verdict = at(s)
        # 마진율을 확인하지 않았으면 15% 로 봐도 60% 로 봐도 같은 결론일 때만 말함
        if not getattr(s, "margin_confirmed", True) and len({at(replace(s, margin=m))[1] for m in (MARGIN_LOW, MARGIN_HIGH)} | {verdict}) > 1:
            verdict = "판단 보류"
        return gain, verdict
    if kind == "pause":
        saved = before["cost"] - after["cost"]
        return round(saved), ("좋아짐" if saved >= SAME_MIN else "비슷")
    if not before["clk"] or not after["clk"]:
        return 0, "비슷"
    cb, ca = before["cost"] / before["clk"], after["cost"] / after["clk"]
    gain = (cb - ca) * after["clk"]            # 같은 클릭을 예전 단가로 샀을 때보다 아낀 돈
    if abs(ca - cb) < cb * CPC_PCT:
        return round(gain), "비슷"
    return round(gain), ("좋아짐" if ca < cb else "나빠짐")


def measure(api, actions: list[dict], s, profit_mode: bool, today: dt.date, basis: str = "click", blind=(),
            per_lead: float = 0, costs=None) -> tuple[list[dict], dict]:
    """홈페이지 반영 기록(actions)마다 앞뒤 성과를 메타에서 재서 (effects, summary).
    costs(시작, 끝) → {날짜: 계정 광고비}: 광고가 통째로 멈춘 날을 빼고 견주는 데 씀."""
    out = []
    sp = span([w for w in (windows(a.get("doneAt", ""), today) for a in (actions or [])[:MAX_ACTIONS]) if w]) if costs else None
    halted = halted_days(costs(*sp), *sp) if sp else set()
    for a in (actions or [])[:MAX_ACTIONS]:
        w = windows(a.get("doneAt", ""), today)
        obj = str(a.get("objId", ""))
        if not w or not obj.isdigit():
            continue
        if any(b["since"] <= w[3] and w[0] <= b["until"] for b in blind):      # 결과가 잡히지 않던 날이 섞이면 늘 '나빠짐'으로 보임
            continue
        sh = share(halted, w)
        if sh is None:      # 쉰 날을 빼면 견줄 날이 모자람
            continue
        try:
            before = api.object_window(obj, w[0], w[1], basis=basis)
            after = api.object_window(obj, w[2], w[3], basis=basis)
        except Exception:      # noqa: BLE001  한 줄 실패가 리포트 전체를 막지 않게
            continue
        before = {k: v * sh[0] if isinstance(v, (int, float)) else v for k, v in before.items()}
        lead = profit_mode and (any(x.get("objective") in LEAD_OBJECTIVES for x in (before, after))
                                or (not before["sales"] and not after["sales"] and bool(before.get("leads") or after.get("leads"))))
        if lead:
            if per_lead <= 0:       # 신청 1건 가치를 모르면 이익을 말할 수 없음
                continue
            for x in (before, after):
                x["sales"], x["conv"] = x.get("leads", 0) * per_lead, x.get("leads", 0)
        gain, verdict = judge(a.get("kind", ""), before, after, s, profit_mode)
        luck = profit_mode and a.get("kind") == "budget" and verdict in ("좋아짐", "나빠짐") and lucky(gain, before, after, s)
        out.append({"actionId": a.get("id"), "kind": a.get("kind"), "level": a.get("level"), "name": a.get("name", ""),
                    "from": a.get("before"), "to": a.get("after"), "doneAt": a.get("doneAt"), "days": sh[1], **({"halted": sh[2]} if sh[2] else {}),
                    "before": {k: round(v) for k, v in before.items() if k != "objective"}, "after": {k: round(v) for k, v in after.items() if k != "objective"},
                    "gain": gain, "verdict": verdict, **({"lead": True} if lead else {}), **({"luck": True} if luck else {})})
    summary = {"measured": len(out), "better": sum(1 for e in out if e["verdict"] == "좋아짐"),
               "worse": sum(1 for e in out if e["verdict"] == "나빠짐"), "profitGain": sum(e["gain"] for e in out)}
    return out, summary
