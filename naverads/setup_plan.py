"""세팅 점검표, 키워드(파워링크) 광고를 '어떻게 세팅해야 성과가 나는지' 계정마다 영역별로 점검하고 할 일을 순서대로.

매일 리포트에서 이미 계산한 것(판정 · 기기 · 시간대 · 구조 · 확장소재 · 품질지수 · 예산 · 브랜드)을 한 장으로 모으고,
지역 매장(○○점 · 법무법인 등)이면 지역 · 전화 · 영업시간 같은 매장형 항목을 더한다.
status: ok(잘 됨) / todo(고칠 것) / info(참고). auto: 운영사가 '적용'으로 바꿔 줄 수 있는 항목인지.
"""

from __future__ import annotations

import re

from analyze import eff_tracked, eff_why

LOCAL_END = re.compile(r"(점|지점|본점|직영점|매장|카페|식당)$")          # '○○ 이대점' 처럼 끝에 붙는 것
LOCAL_ANY = re.compile(r"(병원|의원|치과|한의원|법무법인|법률사무소|세무사|변호사|학원|센터|헬스|필라테스|미용실|피부과)")
NIGHT_HOURS = {"00", "01", "02", "03", "04", "05"}
NIGHT_SHARE = 0.08          # 새벽 광고비가 이보다 크면 매장형은 일정 조정 권함
DEVICE_CPC_GAP = 1.5        # 한 기기의 클릭 단가가 다른 기기의 이 배수 이상
DEVICE_MIN_SHARE = 0.15     # … 그리고 그 기기 광고비 비중이 이 이상일 때만


def is_local(name: str) -> bool:
    n = re.sub(r"[\s()（）]+$", "", str(name or ""))
    return bool(LOCAL_END.search(n) or LOCAL_ANY.search(n))


def _has(insights: list[dict], *words: str) -> list[dict]:
    return [i for i in insights or [] if any(w in str(i.get("title", "")) for w in words)]


WEEKDAY_NAMES = "월화수목금토일"


HALT_RUN = 7      # 이만큼 이어서 0원이면 요일마다 쉬는 것이 아니라 광고가 멈췄던 것


def off_weekdays(daily: list[dict]) -> list[int]:
    """두 번 넘게 돌아왔는데 매번 광고비 0원인 요일 (0 = 월). 광고가 통째로 멈췄던 동안(한 주 넘게 이어서 0원)은 세지 않음:
    12-28 한 고객이 12일 멈췄다가 금요일에 다시 켰는데 '월 ~ 목요일마다 안 나감'으로 말하고, 그 요일의 '클릭 0' 감시도 꺼졌음.
    partial(최근 이틀)는 전환만 덜 잡힌 날이라 광고비는 그대로 믿음: 빼면 주말 이틀을 쉬는 곳에 '토요일'만 말하게 됨 (12-29)."""
    import datetime as _dt
    from calendar_kr import day_off
    days: list[tuple[int, float, str]] = []
    for d in daily:
        try:
            wd = _dt.date.fromisoformat(str(d.get("date") or "")[:10]).weekday()
        except ValueError:
            continue
        days.append((wd, float(d.get("cost") or 0) or float(d.get("clk") or 0), day_off(d.get("date"))))
    seen: dict[int, list[float]] = {}
    plain: set[int] = set()                  # 공휴일이 아닌데도 쉰 적이 있는 요일. 공휴일에만 쉰 것으로 '금요일마다 안 나감'이라 하지 않게
    i = 0
    while i < len(days):
        j = i
        while j < len(days) and days[j][1] <= 0:
            j += 1
        if j - i < HALT_RUN:
            for wd, _, red in days[i:j]:
                seen.setdefault(wd, []).append(0)
                if not red:
                    plain.add(wd)
        if j < len(days):
            seen.setdefault(days[j][0], []).append(days[j][1])
        i = j + 1
    if not any(c > 0 for v in seen.values() for c in v):
        return []
    return [w for w in sorted(seen) if w in plain and len(seen[w]) >= 2 and all(c <= 0 for c in seen[w])]


def dark_weekdays(daily: list[dict]) -> list[str]:
    """광고가 늘 안 나가는 요일 이름 (다른 요일엔 광고비가 있을 때만)."""
    from alerts import STOP_DAYS, stopped_days
    gap = stopped_days(daily)
    if gap >= STOP_DAYS:                     # 며칠째 멈춘 계정을 '이 요일엔 안 나감'으로 잘못 말하지 않게, 멈추기 전까지만 봄
        daily = daily[:len(daily) - gap]
    dark = [WEEKDAY_NAMES[w] for w in off_weekdays(daily)]
    return dark if len(dark) < 5 else []      # 거의 모든 요일이 0이면 요일 문제가 아니라 계정이 멈춘 것


def setup_plan(report: dict) -> dict:
    # 판단 기간에 광고 데이터가 하나도 없으면 점검표가 모두 '잘 됨'으로 보이던 것, 점검할 것이 없다고 정직하게
    if report.get("itemCount") == 0 and "totals" in report and not (report.get("totals") or {}).get("cost"):
        p = report.get("period") or {}
        return {"local": False, "score": 0, "total": 1, "empty": True, "items": [{
            "area": "광고 데이터", "status": "todo", "impact": 5, "auto": False,
            "title": f"최근 {p.get('days', 28)}일 이 계정에서 광고비 · 클릭이 하나도 잡히지 않았습니다",
            "action": "① 운영 콘솔의 이 고객 광고 계정 번호(CUSTOMER_ID)가 실제로 광고하는 계정과 같은지 ② 그 계정의 캠페인이 켜져 있고 "
                      "비즈머니 잔액이 있는지 ③ 대행사 키라면 이 광고주가 '관리 중인 광고주'로 연결돼 있는지 확인해 주세요."}]}
    ins = report.get("insights") or []
    name = (report.get("client") or {}).get("name", "")
    local = is_local(name)
    profit_mode = report.get("mode") == "profit"
    bd = report.get("breakdown") or {}
    rows: list[dict] = []

    def add(area, status, title, action="", auto=False, impact=2):
        rows.append({"area": area, "status": status, "title": title, "action": action, "auto": auto, "impact": impact})

    # 0) 심사 반려: 등록해 두고도 안 나가는 광고 (있을 때만 보임)
    rv = _has(ins, "네이버 검수에서 막혀")
    if rv:
        add("광고 심사", "todo", rv[0]["title"], rv[0].get("detail", ""), impact=5)

    # 1) 전환 추적, 이게 없으면 '돈 버는 키워드 키우기 · 손해 키워드 줄이기'를 못 함
    li = report.get("leads") or {}
    platform = (report.get("tracking") or {}).get("status") == "platform"
    if profit_mode and not li.get("used"):
        add("전환 추적", "ok", "구매 · 예약이 잡히고 있어 이익 기준으로 판단합니다")
    elif li.get("used"):
        add("전환 추적", "ok", "홈페이지 문의 추적이 돌고 있어 키워드별 문의 수로 판단합니다"
            + (" (문의 1건 가치를 알려 주면 이익까지 계산)" if li.get("implied") else ""))
    elif eff_tracked(report):
        add("전환 추적", "ok", f"구매 · 예약은 잡히고 있습니다. {eff_why(report)} 이익 대신 클릭 효율로 판단합니다")
    elif li.get("installed"):
        add("전환 추적", "todo", "홈페이지 문의 추적 코드는 붙었지만 아직 판단에 쓸 만큼 쌓이지 않았습니다",
            li.get("note") or "", impact=4)
    else:
        add("전환 추적", "todo", "광고가 네이버 플레이스 · 블로그로 바로 가서 문의 수를 못 셉니다 (클릭 효율로만 판단)" if platform
            else "전환 추적이 없어 이익을 못 잽니다 (클릭 효율로만 판단)",
            ("네이버 화면이라 추적 코드는 붙일 수 없습니다. 전화번호 확장소재 · 네이버 예약 · 톡톡을 켜 두고 "
             "거기서 들어온 전화 · 예약 수를 확인하세요. " if platform else
             "매장형: 전화번호 확장소재 + 네이버 예약 · 플레이스 연결로 전화 · 예약을 전환으로 잡으세요. "
             if local else "")
            + ("홈페이지가 따로 있으면 광고 연결 주소를 홈페이지로 바꾸고 추적 코드를 붙이는 방법도 있습니다." if platform else 
               "홈페이지 · 자사몰은 네이버 프리미엄 로그분석 전환 스크립트, 스마트스토어는 광고 계정과 스토어 연결."),
            impact=4 if platform else 5)

    # 2) 하루 예산
    b = _has(ins, "하루 예산이 없는", "예산이 일찍", "예산 소진")
    add("예산", "todo" if b else "ok", b[0]["title"] if b else "하루 예산이 잡혀 있습니다",
        b[0].get("detail", "") if b else "", auto=bool(b), impact=3)

    # 2-1) 광고 페이지, 들어온 손님이 바로 연락할 수 있는지 · 검색한 내용이 보이는지 (사람 마케터가 가장 먼저 보는 것)
    tr = report.get("tracking") or {}
    ld = tr.get("landing") or {}
    if ld.get("checked"):
        bad = [p for p in tr.get("pages") or [] if p.get("contact") == [] or p.get("keywordMatch") is False
               or (p.get("contact") and "tel" not in p["contact"])]
        if bad:
            parts = []
            if ld.get("noContact"):
                parts.append(f"연락 버튼이 없는 페이지 {ld['noContact']}곳")
            if ld.get("noTel"):
                parts.append(f"전화 걸기 버튼이 없는 페이지 {ld['noTel']}곳")
            if ld.get("offTopic"):
                parts.append(f"광고 키워드 내용이 안 보이는 페이지 {ld['offTopic']}곳")
            first = bad[0]
            add("광고 페이지", "todo", " · ".join(parts),
                f"예) {first['url']}, {' / '.join(n for n in first.get('notes', []) if '버튼' in n or '키워드' in n)}. "
                "휴대폰 화면 아래에 늘 보이는 '전화 걸기 · 카톡 상담' 버튼을 붙이고, 첫 화면 제목에 광고 키워드(상품 · 지역)를 넣으세요. "
                "광고비는 그대로 두고 문의만 느는 가장 싼 개선입니다.", impact=5 if ld.get("noContact") else 4)
        else:
            add("광고 페이지", "ok", "광고 페이지에 연락 버튼이 있고 광고 키워드 내용이 보입니다")

    # 2-2) 광고가 아예 안 나가는 요일, 일부러 끈 것인지 모르고 지나가기 쉬움 (예: 주말 0원)
    dark = dark_weekdays(report.get("daily") or [])
    if dark:
        add("광고 요일", "todo", f"{' · '.join(dark)}요일에는 광고가 나가지 않습니다 (기간 내 그 요일 모두 광고비 0원)",
            "일부러 끈 것이 아니라면 네이버 광고시스템 → 캠페인(또는 광고그룹) → 기본 정보 → 수정의 '요일/시간대' 설정과 "
            "하루 예산을 확인하세요. 일부러 껐다면 이 줄은 무시해도 됩니다. 그 요일에 손님이 있는 업종이면 입찰가 가중치를 "
            "낮게(예: 50%) 해서 시험 삼아 켜 보는 방법도 있습니다.", impact=3)

    # 3) 확장소재, 노출 면적 · 클릭률 · 품질지수
    e = _has(ins, "확장소재")
    if local:
        need = "매장형은 전화번호 · 위치(플레이스) · 홍보문구 · 서브링크를 기본으로 붙이세요."
    else:
        need = "파워링크 이미지 · 서브링크 · 가격링크 · 홍보문구를 2~3종 함께 쓰세요."
    if not e and report.get("extPlaceOnly"):
        add("확장소재", "info", "플레이스 광고는 확장소재보다 스마트플레이스 정보가 중요합니다",
            "광고에 보이는 사진 · 메뉴 · 가격 · 예약 · 리뷰는 스마트플레이스에서 가져옵니다. 대표 사진과 메뉴 · 가격이 최신인지 먼저 확인하세요. "
            "음식점은 인기메뉴 · 네이버주문, 미용실 · 네일샵은 뷰티스타일 확장소재를 더 붙일 수 있습니다 "
            "(네이버 광고시스템 → 플레이스 → 광고그룹 → 확장소재).", impact=2)
    else:
        add("확장소재", "todo" if e else "ok", e[0]["title"] if e else "큰 광고그룹에 확장소재가 붙어 있습니다",
            (e[0].get("detail", "") + " " + need).strip() if e else "", auto=bool(e), impact=4)

    # 4) 광고 문구
    a = _has(ins, "문구가 하나뿐", "덜 눌리는 문구")
    add("광고 문구", "todo" if a else "ok", a[0]["title"] if a else "광고그룹마다 비교할 문구가 있습니다",
        a[0].get("detail", "") if a else "", auto=bool(a), impact=3)

    # 5) 키워드 구조, 중복 · 너무 큰 그룹 · 품질지수
    st = _has(ins, "뜻이 다른 키워드가 섞인", "같은 키워드가 여러", "키워드가 너무 많은", "품질 점수가 낮은")
    add("키워드 구조", "todo" if st else "ok", " · ".join(i["title"] for i in st[:2]) if st else "키워드 배치가 깔끔합니다",
        st[0].get("detail", "") if st else "", impact=3)

    # 6) 제외 키워드, 엉뚱한 검색어로 새는 돈
    n = _has(ins, "제외 키워드", "엉뚱한 검색어", "검색어")
    add("제외 키워드", "todo" if n else "ok", n[0]["title"] if n else "새는 검색어가 크지 않습니다",
        n[0].get("detail", "") if n else "", auto=bool(n), impact=3)

    # 6-1) 검색 의도 (전환 추적이 없을 때 AI 가 가늠한 '손님이 될 클릭')
    it = report.get("intent") or {}
    if it.get("scored"):
        share = float(it.get("lowShare") or 0)
        add("검색 의도", "todo" if share >= 0.15 else "ok",
            f"손님이 되기 어려운 검색에 광고비 {share:.0%}" if share >= 0.15 else "광고비 대부분이 손님이 될 만한 검색에 쓰입니다",
            "뜻 · 정보 · 무료 · 채용처럼 사러 오지 않는 검색입니다. 리포트의 '감액' 추천과 제외 키워드로 줄이고, "
            "그 돈을 지역+업종 · 예약 · 가격처럼 의도가 강한 키워드로 옮기세요." if share >= 0.15 else "", auto=share >= 0.15, impact=4)

    # 7) 기기별 입찰 (PC / 모바일)
    dev = {r["key"]: r for r in bd.get("device") or [] if r.get("clk")}
    if len(dev) >= 2:
        tot = sum(r["cost"] for r in dev.values()) or 1
        cpc = {k: r["cost"] / r["clk"] for k, r in dev.items() if r["clk"] and r["cost"] > 0}
        hi = max(cpc, key=cpc.get) if cpc else ""
        lo = min(cpc, key=cpc.get) if cpc else ""
        roas_gap = bool(hi and lo) and profit_mode and dev[hi].get("roas", 0) < dev[lo].get("roas", 0) * 0.7
        if len(cpc) >= 2 and cpc[hi] >= cpc[lo] * DEVICE_CPC_GAP and dev[hi]["cost"] / tot >= DEVICE_MIN_SHARE and (roas_gap or not profit_mode):
            add("기기별 입찰", "todo", f"{hi} 클릭이 {lo}보다 {cpc[hi] / cpc[lo]:.1f}배 비쌉니다",
                f"{hi} 입찰 가중치를 80~90%로 낮추고 2주 뒤 다시 보세요 (클릭당 {round(cpc[hi]):,}원 vs {round(cpc[lo]):,}원).",
                auto=True, impact=2)
        else:
            add("기기별 입찰", "ok", "PC · 모바일 효율 차이가 크지 않습니다")

    # 8) 시간대 (매장형은 영업시간 밖 광고비)
    hours = bd.get("hour") or []
    tot_h = sum(r["cost"] for r in hours) or 0
    night = sum(r["cost"] for r in hours if r["key"] in NIGHT_HOURS)
    if tot_h and local and night / tot_h >= NIGHT_SHARE:
        add("시간대", "todo", f"새벽(0~5시) 광고비가 {night / tot_h:.0%}입니다",
            "매장형은 영업시간 밖 클릭이 전화 · 방문으로 이어지기 어렵습니다. 그 시간 입찰을 낮추거나 끄는 노출 시간 설정을 권합니다.",
            auto=True, impact=2)
    elif tot_h:
        add("시간대", "ok", "시간대별 광고비가 고르게 쓰입니다")

    # 9) 지역 (매장형)
    if local:
        add("지역", "info", "매장형 계정입니다, 노출 지역을 매장 반경(구 · 시 단위)으로 묶었는지 확인하세요",
            "전국 노출이면 방문할 수 없는 지역의 클릭에도 돈이 나갑니다. 네이버 광고 → 광고그룹 → 노출 지역에서 매장 주변 시 · 구만 고르세요.",
            impact=3)

    # 10) 브랜드 키워드
    br = _has(ins, "브랜드", "업체명 키워드")
    if report.get("brandUnknown"):
        add("브랜드 키워드", "info", "업체명을 몰라 업체명 키워드를 점검하지 못했습니다",
            "이 고객의 표시 이름이 네이버 로그인 아이디로 되어 있습니다. 운영 콘솔에서 표시 이름을 실제 상호로 바꾸면 다음 리포트부터 점검합니다.", impact=1)
    else:
        add("브랜드 키워드", "todo" if br else "ok", br[0]["title"] if br else "브랜드 검색이 지켜지고 있습니다",
            br[0].get("detail", "") if br else "", impact=2)

    order = {"todo": 0, "info": 1, "ok": 2}
    rows.sort(key=lambda r: (order[r["status"]], -r["impact"]))
    done = sum(1 for r in rows if r["status"] == "ok")
    graded = sum(1 for r in rows if r["status"] != "info")
    return {"local": local, "score": done, "total": graded, "items": rows}
