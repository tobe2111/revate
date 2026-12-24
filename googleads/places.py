"""키워드가 없는 캠페인(디맨드젠 · 디스플레이 · 동영상 · 실적 최대화)이 어디에 · 어느 기기로 나갔는지.

검색 광고와 달리 키워드 · 검색어가 없어 리포트가 비기 쉬운 캠페인에, 사람이 보고 판단할 거리를 줍니다.
알림만 만들고 바꾸는 제안은 하지 않습니다.
"""

from __future__ import annotations

NO_KEYWORD = {"DEMAND_GEN", "DISCOVERY", "DISPLAY", "VIDEO", "PERFORMANCE_MAX"}
PLACE_KO = {
    "YOUTUBE": "유튜브", "DISCOVER": "디스커버(구글 앱 첫 화면)", "GMAIL": "Gmail", "MAPS": "구글 지도",
    "CONTENT": "제휴 앱 · 사이트", "GOOGLE_TV": "구글 TV", "SEARCH": "구글 검색", "SEARCH_PARTNERS": "검색 제휴 사이트",
    "GOOGLE_OWNED_CHANNELS": "유튜브 · 디스커버 · Gmail", "MIXED": "여러 곳(구글이 나누지 않음)",
}
DEVICE_KO = {"MOBILE": "휴대폰", "DESKTOP": "PC", "TABLET": "태블릿", "CONNECTED_TV": "TV"}
MIN_COST = 10_000        # 이보다 적게 쓴 캠페인은 나눠 봐도 뜻이 없음
MIN_CLICKS = 1_000       # 클릭은 많은데 문의 · 구매가 0건이라고 말할 최소 클릭
PARTNER_SHARE = 0.5


def _split(rows: list[dict], cid: str, field: str, ko: dict) -> list[dict]:
    mine = [r for r in rows or [] if r.get("campaignId") == cid and r.get("cost", 0) > 0]
    total = sum(r["cost"] for r in mine)
    out = [{"key": r[field], "name": ko.get(r[field], "그 밖"), "cost": round(r["cost"]), "clk": round(r["clk"]),
            "conv": round(r["conv"], 1), "share": round(r["cost"] / total, 3)} for r in mine]
    return sorted(out, key=lambda x: -x["cost"])


def _line(parts: list[dict]) -> str:
    return " · ".join(f"{p['name']} {p['share'] * 100:.0f}% (클릭 {p['clk']:,}번, 한 번에 {p['cost'] / p['clk']:,.0f}원)" if p["clk"]
                      else f"{p['name']} {p['share'] * 100:.0f}% (클릭 없음)" for p in parts[:5] if p["share"] >= 0.01)


def add_places(rep: dict, places: list[dict] | None, devices: list[dict] | None) -> None:
    """리포트에 '어디에 나갔나' 알림과 rep['places'] 를 더함."""
    dead = tag_silent(rep)
    if dead:
        dead_name = "'페이지 조회'" if dead == "페이지 조회" else f"'페이지 조회'({dead})"
        rep["insights"].insert(0, {
            "type": "tag_silent", "title": "홈페이지의 구글 태그가 작동하지 않는 것 같습니다",
            "detail": f"광고 클릭이 {rep['totals']['clk']:,}번인데 {dead_name}조차 최근 30일 0건입니다. 이 상태면 신청이 들어와도 구글은 0건으로 셉니다. "
                      "홈페이지에 태그가 붙어 있는지, 광고를 누르면 도착하는 페이지에도 있는지 먼저 확인해 주세요."})
    out = []
    for c in rep.get("campaigns") or []:
        if c.get("channel") not in NO_KEYWORD or c.get("cost", 0) < MIN_COST:
            continue
        where = _split(places, c["campaignId"], "network", PLACE_KO)
        dev = _split(devices, c["campaignId"], "device", DEVICE_KO)
        if where:
            out.append({"campaignId": c["campaignId"], "name": c["name"], "places": where, "devices": dev})
            text = f"광고비가 쓰인 곳: {_line(where)}."
            if dev:
                text += f" 기기: {_line(dev)}."
            partner = next((p for p in where if p["key"] == "CONTENT"), None)
            if partner and partner["share"] >= PARTNER_SHARE:
                text += " 제휴 앱 · 사이트는 실수로 누른 클릭이 섞이기 쉬우니, 문의로 이어지는지 확인해 주세요."
            rep["insights"].append({"type": "places", "title": f"'{c['name']}' 광고가 나간 곳", "detail": text})
        # 클릭만 늘리는 방식인데 문의 · 구매가 하나도 없음
        if not dead and c.get("bidding") == "TARGET_SPEND" and c.get("clk", 0) >= MIN_CLICKS and not _any_conv(rep):
            rep["insights"].append({
                "type": "click_bidding", "title": f"'{c['name']}' 은 클릭 수만 늘리는 방식입니다",
                "detail": f"클릭 {c['clk']:,}번에 구글이 센 문의 · 구매는 0건입니다. 구글이 문의할 사람보다 잘 누르는 사람에게 보여 주고 있을 수 있습니다. "
                          "실제 들어온 문의가 있었는지 먼저 확인하고, 문의가 구글에 잡히게 한 뒤 입찰 방식을 '전환수 최대화'로 바꾸는 것을 검토해 주세요."})
    if out:
        rep["places"] = out


def add_landing(rep: dict, ads: list[dict] | None) -> None:
    """광고를 누르면 열리는 주소를 광고비가 큰 순서로 rep['landing'] 에 (구매 추적 점검표가 자동으로 열어 봄)."""
    got: dict[str, dict] = {}
    for a in ads or []:
        if a.get("finalUrl"):
            g = got.setdefault(a["finalUrl"], {"url": a["finalUrl"], "cost": 0.0, "clk": 0.0})
            g["cost"] += a.get("cost", 0)
            g["clk"] += a.get("clk", 0)
    top = sorted(got.values(), key=lambda x: (-x["cost"], -x["clk"]))[:3]
    if top:
        rep["landing"] = [{"url": x["url"][:300], "cost": round(x["cost"]), "clk": round(x["clk"])} for x in top]


def tag_silent(rep: dict) -> str:
    """클릭은 많은데 켜 둔 전환이 '페이지 조회'까지 모두 0건이면 그 페이지 조회 전환 이름, 아니면 ''."""
    acts = [a for a in (rep.get("conversionSetup") or {}).get("actions") or [] if a.get("on")]
    views = [a for a in acts if a.get("kind") == "페이지 방문"]
    if not views or (rep.get("totals") or {}).get("clk", 0) < MIN_CLICKS or any(a.get("recent") != 0 for a in acts):
        return ""
    return views[0].get("name") or "페이지 조회"


def _any_conv(rep: dict) -> bool:
    if any(c.get("conv", 0) > 0 or c.get("googleSales", 0) > 0 for c in rep.get("campaigns") or []):
        return True
    acts = (rep.get("conversionSetup") or {}).get("actions") or []
    # 건수를 모르거나 문의 · 구매로 잡힌 것이 있으면 '0건'이라고 말하지 않음
    return not acts or any(a.get("on") and a.get("kind") in ("구매", "문의", "전화", "예약") and a.get("recent") != 0 for a in acts)
