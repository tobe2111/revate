"""소재 성적표: 어떤 모양(사진 · 영상 · 여러 장)이 잘되는지, 영상은 어디서 손님을 놓치는지, 새 소재가 끊기지 않았는지.

- 영상은 두 숫자로 봅니다. 멈춰 본 비율 = 3초 넘게 본 횟수 / 노출, 끝까지 본 비율 = 끝까지(긴 영상은 15초) 본 횟수 / 3초 넘게 본 횟수.
- 좋고 나쁨은 바깥 평균이 아니라 이 계정의 다른 영상과 견줍니다 (업종 · 길이마다 정상값이 크게 달라서). 영상이 3개가 안 되면 숫자만 보여 줍니다.
- 결과가 좋은 소재는 고치라고 하지 않습니다. 광고를 바꾸지 않습니다.
"""

from __future__ import annotations

import datetime as dt
from statistics import median

import diagnose

MIN_IMP = 2000          # 노출이 이보다 적은 영상은 비율을 말하지 않음
MIN_PEERS = 3           # 견줄 영상이 이만큼은 있어야 약점을 말함
WEAK, STRONG = 0.75, 1.25
MIN_RESULTS = 10        # 모양마다 결과가 이만큼은 있어야 무엇이 낫다고 말함
BETTER = 1.25           # 25% 넘게 나아야 '낫다'고 말함
STALE_DAYS = 30         # 이만큼 새 소재가 없으면 할 일로 올림
MAX_ADS = 60

SAY = {
    "hook": ("첫 장면이 약함", "처음 3초 안에 그냥 넘기는 사람이 많습니다. 내용은 두고 첫 장면만 바꿔 보세요. 상품이나 결과를 크게 보여 주며 시작하는 식입니다."),
    "hold": ("중간에 나감", "처음에는 멈춰 보지만 중간에 나갑니다. 길이를 줄이고, 가장 하고 싶은 말을 앞으로 옮겨 보세요."),
    "ask": ("누르지 않음", "다른 영상만큼 보는데 누르지 않습니다. 마지막에 가격 · 혜택 · 할 행동 하나를 또렷하게 넣어 보세요."),
    "good": ("첫 장면이 강함", "다른 영상보다 많이 멈춰 봅니다. 이 첫 장면을 그대로 살려 다음 영상을 만들어 보세요."),
    "ok": ("", ""),
}
KEEP = "결과는 좋으니 이 광고는 그대로 두고, 다음 영상을 만들 때 참고하세요. "


def _num(rows, kind: str = "") -> float:
    """메타가 주는 [{action_type, value}] 에서 값 하나. kind 를 주면 그 종류만."""
    try:
        return sum(float(x.get("value") or 0) for x in rows or [] if not kind or x.get("action_type") == kind)
    except (AttributeError, TypeError, ValueError):
        return 0.0


def shape(creative: dict | None, watched: float = 0) -> str:
    """소재 모양. watched = 3초 넘게 본 비율 (게시물 광고처럼 내용이 비어 오면 이것으로 영상인지 가름)."""
    c = creative or {}
    story = c.get("object_story_spec") or {}
    if c.get("asset_feed_spec"):
        return "자동 조합"
    if story.get("template_data"):
        return "상품 목록"
    if (story.get("link_data") or {}).get("child_attachments"):
        return "여러 장"
    if c.get("object_type") == "VIDEO" or c.get("video_id") or story.get("video_data") or watched > 0.02:
        return "영상"
    if c.get("object_type") == "PHOTO" or story.get("link_data") or story.get("photo_data"):
        return "사진"
    return ""


def build(rep: dict, views: list[dict], made: list[dict], today: dt.date | None = None) -> dict | None:
    """{kind, formats, videos, best, newest, peers}. 볼 것이 없으면 None."""
    kind = diagnose.kind_of(rep)
    view = {str(v.get("ad_id")): v for v in views}
    info = {str(m.get("id")): m for m in made}
    ads = [a for a in rep.get("ads") or [] if a.get("cost")]
    forms: dict[str, dict] = {}
    videos = []
    for a in ads:
        v, m = view.get(str(a["id"])) or {}, info.get(str(a["id"])) or {}
        imp = float(v.get("impressions") or 0)
        v3, thru = _num(v.get("actions"), "video_view"), _num(v.get("video_thruplay_watched_actions"))
        s = shape(m.get("creative"), v3 / imp if imp else 0)
        same = bool(a.get("isLead")) == (kind == "lead")          # 상담 광고와 판매 광고를 섞어 견주지 않음
        if s and same:
            f = forms.setdefault(s, {"name": s, "ads": 0, "cost": 0, "results": 0, "sales": 0})
            f["ads"] += 1
            f["cost"] += a["cost"]
            f["results"] += (a.get("leads") if kind == "lead" else a.get("conv")) or 0
            f["sales"] += a.get("sales") or 0
        if s in ("영상", "자동 조합") and v3 and imp >= MIN_IMP:
            videos.append({"name": a["name"], "adset": a.get("adgroup", ""), "cost": a["cost"], "hook": v3 / imp, "hold": min(1, thru / v3),
                           "ctr": float(v.get("inline_link_clicks") or 0) / imp, "verdict": a.get("verdict", "")})
    if len(videos) >= MIN_PEERS:
        mid = {k: median(x[k] for x in videos) for k in ("hook", "hold", "ctr")}
        for x in videos:
            low = lambda k: mid[k] > 0 and x[k] < mid[k] * WEAK
            x["state"] = "hook" if low("hook") else "hold" if low("hold") else "ask" if low("ctr") else "good" if x["hook"] >= mid["hook"] * STRONG else "ok"
    for x in videos:
        st = x.setdefault("state", "ok")
        keep = st in ("hook", "hold", "ask") and x["verdict"] in ("증액", "유지")
        x["label"], x["note"] = SAY[st][0], (KEEP if keep else "") + SAY[st][1]
        x.update(hook=round(x["hook"], 4), hold=round(x["hold"], 4), ctr=round(x["ctr"], 5))
    rows = sorted(forms.values(), key=lambda f: -f["cost"])
    for f in rows:
        f.update(cost=round(f["cost"]), results=round(f["results"]), sales=round(f["sales"]),
                 cpr=round(f["cost"] / f["results"]) if f["results"] else None, roas=round(f["sales"] / f["cost"], 3) if f["cost"] else 0)
    out = {"kind": kind, "formats": rows, "best": _best(rows, kind), "videos": sorted(videos, key=lambda x: -x["cost"])[:12],
           "peers": len(videos) >= MIN_PEERS, "newest": _newest(ads, info, today or dt.date.today())}
    return out if rows or videos else None


def _best(rows: list[dict], kind: str) -> dict | None:
    """다른 모양보다 뚜렷이 나은 모양 하나."""
    ok = [f for f in rows if f["results"] >= MIN_RESULTS]
    if len(ok) < 2 or kind not in ("lead", "sale"):
        return None
    val = (lambda f: 1 / f["cpr"] if f["cpr"] else 0) if kind == "lead" else (lambda f: f["roas"])
    a, b = sorted(ok, key=val, reverse=True)[:2]
    if val(b) <= 0 or val(a) < val(b) * BETTER:
        return None
    return {"name": a["name"], "than": b["name"], "times": round(val(a) / val(b), 2)}


def _newest(ads: list[dict], info: dict, today: dt.date) -> int | None:
    """돈을 쓰는 소재 중 가장 새것이 만든 지 며칠인지. 하나라도 만든 날을 모르면 말하지 않음."""
    days = []
    for a in ads:
        try:
            days.append((today - dt.date.fromisoformat(str((info.get(str(a["id"])) or {})["created_time"])[:10])).days)
        except (KeyError, ValueError):
            return None
    return max(0, min(days)) if days else None


def todo(c: dict | None) -> list[dict]:
    """진단의 '무엇부터 할지'에 더할 것. 새 소재가 끊긴 것과 뚜렷이 나은 모양."""
    out = []
    if not c:
        return out
    b = c.get("best")
    which = f"{b['name']} 소재로 " if b else ""
    if c.get("newest") is not None and c["newest"] >= STALE_DAYS:
        out.append({"type": "supply", "title": f"새 소재를 넣은 지 {c['newest']}일 됐습니다",
                    "why": "같은 사람에게 같은 광고가 오래 나가면 덜 누르고 비용이 오릅니다.",
                    "how": f"이번 주에 {which}2~3개를 새로 넣어 보세요. 잘되는 광고는 끄지 말고 그 옆에 넣습니다."})
    if b:
        word = "신청 1건이 더 싸게 들어왔습니다" if c["kind"] == "lead" else "광고비당 매출이 더 많았습니다"
        out.append({"type": "format", "title": f"이 계정은 '{b['name']}' 소재가 잘됩니다", "why": f"'{b['than']}'보다 {b['times']:.1f}배로 {word}.",
                    "how": f"다음 소재는 '{b['name']}'부터 만드세요. 소재마다 상품 · 혜택이 달라 생긴 차이일 수도 있으니, 같은 내용을 두 모양으로 만들어 견주면 더 확실합니다."})
    return out
