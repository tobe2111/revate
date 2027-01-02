"""네이버 검색광고 API 접속 (표준 라이브러리만 사용).

대행사(관리 권한) 계정의 API 키 하나로 관리 중인 모든 광고주 계정을 조회합니다.
  - 내 고객 목록:  GET /customer-links?type=MYCLIENTS   (X-Customer = 대행사 고객번호)
  - 고객 계정 조회: 같은 API 키 + X-Customer = 고객 계정 번호
문서: https://naver.github.io/searchad-apidoc/
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import math
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_URL = "https://api.searchad.naver.com"
STAT_FIELDS = ["impCnt", "clkCnt", "salesAmt", "ccnt", "convAmt", "avgRnk"]


STAT_WAIT_BUDGET = 480.0   # 한 고객에게 보고서 기다림을 최대 8분까지 (그 뒤는 짧게만)


# ───────── 지난날 보고서 보관함 ─────────
# 네이버 보고서는 그날이 지나면 바뀌지 않지만(전환은 며칠 늦게 붙으므로 REPORT_STORE_MIN_AGE 일 지난 날만), 매일 28일치를 다시 신청했음.
# 실행 사이에는 GitHub 캐시로 이어 붙이고, 공개 저장소라 파일은 비밀 값(대시보드 열쇠)으로 암호화해 둠 (포크 PR 이 캐시를 꺼내도 못 읽게).
REPORT_STORE: dict[str, list] = {}
REPORT_STORE_MIN_AGE = 7     # 오늘 기준 이만큼 지난 날의 보고서만 보관 (최근 날은 전환이 더 붙을 수 있음)
REPORT_STORE_KEEP = 75       # 이보다 오래된 날은 버림


def _store_key(cid, tp, day) -> str:
    return f"{cid}|{tp}|{day}"


def _store_cutoff(today=None) -> str:
    import datetime as _dt
    t = today or _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=9))).date()
    return (t - _dt.timedelta(days=REPORT_STORE_MIN_AGE)).isoformat()


def _keystream(key: bytes, nonce: bytes, n: int) -> bytes:
    out, i = bytearray(), 0
    while len(out) < n:
        out += hmac.new(key, nonce + i.to_bytes(8, "big"), hashlib.sha256).digest()
        i += 1
    return bytes(out[:n])


def seal(data: bytes, secret: str, label: str = "report-store") -> bytes:
    """HMAC-SHA256 카운터 방식 암호화 + 위조 확인 꼬리표 (표준 라이브러리만). label: 파일 종류마다 열쇠를 따로 만듦."""
    import os
    k = hashlib.sha256((f"naverads-{label}|" + secret).encode()).digest()
    enc_k, mac_k = k[:16] + b"enc", k[16:] + b"mac"
    nonce = os.urandom(16)
    body = bytes(a ^ b for a, b in zip(data, _keystream(enc_k, nonce, len(data))))
    tag = hmac.new(mac_k, nonce + body, hashlib.sha256).digest()
    return b"NRS1" + nonce + tag + body


def unseal(blob: bytes, secret: str, label: str = "report-store") -> bytes | None:
    if not blob.startswith(b"NRS1") or len(blob) < 52:
        return None
    k = hashlib.sha256((f"naverads-{label}|" + secret).encode()).digest()
    enc_k, mac_k = k[:16] + b"enc", k[16:] + b"mac"
    nonce, tag, body = blob[4:20], blob[20:52], blob[52:]
    if not hmac.compare_digest(tag, hmac.new(mac_k, nonce + body, hashlib.sha256).digest()):
        return None
    return bytes(a ^ b for a, b in zip(body, _keystream(enc_k, nonce, len(body))))


def load_report_store(path: str, secret: str) -> int:
    """보관함 읽기 (없거나 열쇠가 다르면 빈 채로). 읽은 보고서 수."""
    import gzip
    import os
    if not path or not secret or not os.path.exists(path):
        return 0
    try:
        raw = unseal(open(path, "rb").read(), secret)
        data = json.loads(gzip.decompress(raw)) if raw else {}
    except Exception:  # noqa: BLE001, 깨진 보관함은 버리고 새로
        data = {}
    REPORT_STORE.update({k: v for k, v in data.items() if isinstance(v, list)})
    return len(data)


def save_report_store(path: str, secret: str, today=None) -> int:
    import datetime as _dt
    import gzip
    if not path or not secret:
        return 0
    t = today or _dt.datetime.now(_dt.timezone(_dt.timedelta(hours=9))).date()
    oldest = (t - _dt.timedelta(days=REPORT_STORE_KEEP)).isoformat()
    keep = {k: v for k, v in REPORT_STORE.items() if k.rsplit("|", 1)[-1] >= oldest}
    open(path, "wb").write(seal(gzip.compress(json.dumps(keep, ensure_ascii=False, separators=(",", ":")).encode()), secret))
    return len(keep)


def report_poll_s(waited: float) -> float:
    """보고서가 다 됐나 다시 물을 간격: 처음 1분은 5초, 그 뒤 10초."""
    return 5.0 if waited < 60 else 10.0


class NaverAdsError(RuntimeError):
    def __init__(self, status: int, message: str, where: str = ""):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status
        self.where = where          # 'GET /ncc/keywords' 처럼, 번호(계정 · 캠페인 ID)는 가림
        self.code = ""              # 네이버 오류 번호 (본문의 code), 공개 로그에 남겨도 되는 것만
        try:
            c = json.loads(message).get("code")
            self.code = str(c) if isinstance(c, (int, str)) and str(c).isdigit() else ""
        except (ValueError, AttributeError, TypeError):
            pass


_TEXT_KEYS = ("name", "keyword", "campaignTp", "type", "status", "statusReason", "inspectStatus", "relKeyword", "regTm", "editTm",
              "nccCampaignId", "nccAdgroupId", "nccKeywordId", "nccAdId")
_DICT_KEYS = ("ad", "referenceData", "adAttr", "nccQi")


def clean_rows(rows, id_key: str = "", where: str = "") -> list[dict]:
    """네이버가 준 목록에서 못 쓰는 줄(객체가 아님 · 번호 없음)만 빼고, 글자여야 할 칸이 글자가 아니면 바로잡음.
    예전엔 이상한 줄 하나가 그 고객의 리포트 전체를 멈췄음 (2027-01-02, 이상한 응답을 섞은 시험에서 발견).
    쓸 줄이 하나도 안 남으면 '없음'으로 여기지 않고 오류를 내 다시 받게 함 (광고가 없는 계정으로 잘못 보지 않게)."""
    if not rows:
        return []
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict) or (id_key and not (isinstance(r.get(id_key), str) and r[id_key])):
            continue
        fix = {k: "" if r[k] is None or isinstance(r[k], (list, dict, bool)) else str(r[k]) for k in _TEXT_KEYS if k in r and not isinstance(r[k], str)}
        fix.update({k: {} for k in _DICT_KEYS if k in r and not isinstance(r[k], dict)})
        out.append({**r, **fix} if fix else r)
    if not out:
        raise NaverAdsError(502, "응답 모양이 다름", where)
    return out


def mask_path(path: str) -> str:
    """경로 속 번호 · ID 를 가림 (공개 로그용): /ncc/keywords/nkw-a001-01-0000 → /ncc/keywords/:id"""
    return "/".join(":id" if re.search(r"\d", seg) else seg for seg in path.split("/"))


def signature(secret: str, timestamp: str, method: str, uri: str) -> str:
    """X-Signature = base64(HMAC-SHA256(secret, "{timestamp}.{METHOD}.{uri}")), uri 는 물음표 앞 경로만."""
    msg = f"{timestamp}.{method}.{uri}".encode()
    return base64.b64encode(hmac.new(secret.encode(), msg, hashlib.sha256).digest()).decode()


# 네이버 응답을 들어오는 자리에서 한 번 다듬음. 예전엔 이름 칸 하나가 비었거나(null) 목록에 빈 줄이 하나 섞여도
# 그 고객의 아침 리포트가 통째로 안 나왔음 (12-30, 이상한 자료를 섞은 시험에서 발견). 쓰는 곳마다 막지 않고 입구에서 막음.
_TEXT = {"name", "keyword", "status", "statusReason", "inspectStatus", "campaignTp", "adgroupType", "type", "headline", "description", "productName",
         "relKeyword", "compIdx", "final", "text", "regTm", "editTm", "clientLoginId", "clientName", "linkType", "ownerId"}
_DICT = {"ad", "adAttr", "referenceData", "nccQi", "pc", "mobile", "assetData"}      # adExtension · target 은 종류에 따라 목록이기도 해서 뺌
_LIST = {"breakdowns", "assets", "estimate", "estiamte", "keywordList"}
_ROW_ID = {"/ncc/campaigns": "nccCampaignId", "/ncc/adgroups": "nccAdgroupId", "/ncc/keywords": "nccKeywordId", "/ncc/ads": "nccAdId"}


def _tidy(o):
    if isinstance(o, dict):
        out = {}
        for k, v in o.items():
            if v is None or (isinstance(v, float) and not math.isfinite(v)):
                continue                                     # 빈 칸은 '없는 칸'과 같게 (읽는 쪽의 기본값이 쓰임)
            if (k in _DICT and not isinstance(v, dict)) or (k in _LIST and not isinstance(v, list)):
                continue
            if k in _TEXT and not isinstance(v, str):
                if isinstance(v, (dict, list, bool)):
                    continue
                v = str(v)
            out[k] = _tidy(v)
        return out
    if isinstance(o, list):
        rows = [x for x in o if isinstance(x, dict)]
        return [_tidy(x) for x in (rows or o)]                # 줄 목록에 섞인 빈 줄은 뺌
    return o


def tidy(path: str, res):
    """응답 다듬기. 줄 하나가 이상하면 그 줄만 빼고, 목록 자체가 목록이 아니면 (빈 계정으로 잘못 보지 않게) 오류로 냄."""
    key = _ROW_ID.get(path)
    data = res.get("data") if path == "/stats" and isinstance(res, dict) else res
    if (key or path == "/stats") and data and not isinstance(data, list):
        raise NaverAdsError(0, "네이버 응답이 목록 모양이 아님", f"GET {path}")
    res = _tidy(res)
    if key and res:
        seen, rows = set(), []
        for x in res:
            i = x.get(key) if isinstance(x, dict) else None
            if isinstance(i, str) and i and i not in seen:      # 번호 없는 줄 · 두 번 온 줄은 뺌 (두 번 세면 광고비가 두 배)
                seen.add(i)
                rows.append(x)
        return rows
    if path == "/stats":
        rows = res.get("data") if isinstance(res, dict) else res
        ok = [x for x in rows or [] if isinstance(x, dict) and (x.get("id") is None or isinstance(x["id"], str))]
        return {**res, "data": ok} if isinstance(res, dict) else ok
    return res


def _split_rows(row: dict, breakdown: str) -> list[tuple[str, dict]]:
    """통계 한 줄을 (구분값, 숫자 묶음) 목록으로. 네이버 응답 모양이 여럿이라 다 받음:
      (가) breakdowns/breakdown: [{name|key|value|<구분명>: 값, impCnt..}]
      (나) 줄에 구분값 칸이 바로 있음 (예: "hh24": "13", "pcMblTp": "M")"""
    subs = row.get("breakdowns") or row.get("breakdown")
    out = []
    if isinstance(subs, list):
        for sub in subs:
            if not isinstance(sub, dict):
                continue
            key = next((sub[k] for k in ("name", "key", "value", breakdown) if sub.get(k) not in (None, "")), None)
            if key is not None:
                out.append((str(key), sub))
    elif row.get(breakdown) not in (None, ""):
        out.append((str(row[breakdown]), row))
    return out


class NaverAds:
    def __init__(self, api_key: str, secret: str, manager_id: str, *, min_interval: float = 0.12,
                 opener=None):
        self.api_key = api_key
        self.secret = secret
        self.manager_id = str(manager_id)
        self.min_interval = min_interval
        self._last = 0.0
        self._open = opener or urllib.request.urlopen
        self.calls = 0
        self.call_kinds: dict[str, int] = {}    # 주소 첫 마디별 호출 수 (느린 날 어디서 많이 부르는지 보이게)
        self.report_wait_s = 0.0      # 네이버 보고서(stat-reports) 만들어지기를 기다린 시간 합계 (고객마다 run.py 가 0 으로)
        self.report_jobs = 0
        self.report_late = 0          # 기다리다 포기한 보고서 수
        self.bad_stat_ids: set[str] = set()     # 성과 조회를 지원하지 않는 대상 (이 계정 동안 다시 묻지 않음)
        # 고객 한 곳에 쓸 수 있는 시각(초 단위 time.time()). 넘으면 더 부르지 않고 바로 실패,
        # 응답이 없는 계정 하나가 묶음의 3시간을 다 써서 뒤 고객들이 그날 리포트를 못 받는 일을 막음
        self.deadline: float | None = None

    # ───────── 기본 요청 ─────────
    def request(self, method: str, path: str, customer_id: str | None = None,
                params: dict | None = None, body=None, retries: int = 4):
        query = ""
        if params:
            query = "?" + urllib.parse.urlencode(
                {k: (json.dumps(v, separators=(",", ":"), ensure_ascii=False) if isinstance(v, (dict, list)) else v)
                 for k, v in params.items() if v is not None})
        data = json.dumps(body).encode() if body is not None else None
        for attempt in range(retries + 1):
            if self.deadline and time.time() > self.deadline:
                raise NaverAdsError(0, "이 광고 계정에 쓸 시간이 다 됨, 예비 실행이 다시 시도")
            wait = self.min_interval - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            ts = str(int(time.time() * 1000))
            req = urllib.request.Request(BASE_URL + path + query, data=data, method=method, headers={
                "Content-Type": "application/json; charset=UTF-8",
                "X-Timestamp": ts,
                "X-API-KEY": self.api_key,
                "X-Customer": str(customer_id or self.manager_id),
                "X-Signature": signature(self.secret, ts, method, path),
            })
            self._last = time.time()
            self.calls += 1
            kind = path.strip("/").split("/", 1)[0] or "?"
            self.call_kinds[kind] = self.call_kinds.get(kind, 0) + 1
            try:
                with self._open(req, timeout=60) as resp:
                    raw = resp.read().decode("utf-8")
                    return tidy(path, json.loads(raw)) if raw else None
            except urllib.error.HTTPError as e:
                msg = e.read().decode("utf-8", "replace")[:300]
                # 429(호출 과다)·5xx 는 잠깐 쉬고 다시
                if (e.code == 429 or e.code >= 500) and attempt < retries:
                    time.sleep(2 ** attempt + 1 + random.random() * 2)   # 여러 묶음이 같은 키로 돌 때 동시에 다시 부르지 않게
                    continue
                raise NaverAdsError(e.code, msg, f"{method} {mask_path(path)}") from None
            except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
                if attempt < retries:
                    time.sleep(2 ** attempt + 1 + random.random() * 2)   # 여러 묶음이 같은 키로 돌 때 동시에 다시 부르지 않게
                    continue
                raise NaverAdsError(0, str(e)) from None

    def get(self, path, customer_id=None, **params):
        return self.request("GET", path, customer_id, params or None)

    # ───────── 조회 ─────────
    def clients(self) -> list[dict]:
        """대행사가 관리하는 광고주 목록."""
        rows = self.get("/customer-links", type="MYCLIENTS") or []
        out = []
        # 이 키가 어느 네이버 계정(대행사) 것인지, 운영 콘솔에 '연결된 계정: 아이디'로 보여 주려고
        first = next((r for r in rows if isinstance(r, dict)), {})
        self.manager = {"loginId": str(first.get("managerLoginId") or first.get("managerLoginID") or ""),
                        "customerId": str(first.get("managerCustomerId") or ""),
                        "keys": sorted(k for k in first if isinstance(k, str))[:30]}
        for r in rows:
            cid = r.get("clientCustomerId") or r.get("customerId")
            if cid:
                out.append({"id": str(cid), "loginId": r.get("clientLoginId", ""),
                            "name": r.get("clientName") or r.get("name") or r.get("clientLoginId", "")})
        return out

    def campaigns(self, cid: str) -> list[dict]:
        return clean_rows(self.get("/ncc/campaigns", cid), "nccCampaignId", "GET /ncc/campaigns")

    def channels(self, cid: str) -> list[dict]:
        """비즈채널 (광고가 연결된 홈페이지 · 플레이스). 플레이스 채널의 이름이 가게 이름."""
        return clean_rows(self.get("/ncc/channels", cid), where="GET /ncc/channels")

    def adgroups(self, cid: str, campaign_id: str) -> list[dict]:
        return clean_rows(self.get("/ncc/adgroups", cid, nccCampaignId=campaign_id), "nccAdgroupId", "GET /ncc/adgroups")

    def keywords(self, cid: str, adgroup_id: str) -> list[dict]:
        return clean_rows(self.get("/ncc/keywords", cid, nccAdgroupId=adgroup_id), "nccKeywordId", "GET /ncc/keywords")

    def stats(self, cid: str, ids: list[str], since: str, until: str,
              fields: list[str] = STAT_FIELDS, chunk: int = 100) -> dict[str, dict]:
        """여러 대상(id)의 기간 성과. 날짜는 YYYY-MM-DD. {id: {impCnt:..}} 로 돌려줍니다."""
        out: dict[str, dict] = {}
        fields = self._fields(fields)
        ids = self._skip(ids)
        for i in range(0, len(ids), chunk):
            part = ids[i:i + chunk]
            for row in self._stats_rows(cid, part, fields=fields, timeRange={"since": since, "until": until},
                                        timeIncrement="allDays"):
                if isinstance(row.get("id"), str) and row["id"]:
                    out[row["id"]] = row
        return out

    # 성과 조회(/stats)를 지원하지 않는 대상(예: 일부 캠페인 유형)이 하나라도 섞이면 네이버가 요청 전체를 400 으로
    # 거절한다(오류 11001). 그러면 반씩 나눠 다시 물어 그 대상만 빼고(이 계정 동안 기억) 나머지는 계속 조회.
    # 하나씩 물어도 전부 거절되면 대상 문제가 아니라 요청 자체의 문제이므로 원래 오류를 그대로 낸다.
    def _stats_rows(self, cid: str, part: list[str], **params) -> list[dict]:
        def rows_of(res):
            return clean_rows(res.get("data") if isinstance(res, dict) else res, where="GET /stats")
        try:
            return rows_of(self._stats_call(cid, ids=",".join(part), **params) or {})
        except NaverAdsError as e:
            # '지원 안 되는 대상' 오류(11001)일 때만 나눠 물음, 요청 자체가 틀린 400 이면 수백 번 묻지 않고 바로 냄
            if e.status != 400 or e.code not in self.BISECT_CODES:
                raise
            first = e
        rows, bad = [], []
        budget = [self.BISECT_MAX_CALLS]
        bd = str(params.get("breakdown", ""))

        def call(ids_csv):
            if budget[0] <= 0:
                raise first
            budget[0] -= 1
            return rows_of(self._stats_call(cid, ids=ids_csv, **params) or {})

        def split(xs):
            if len(xs) == 1:
                try:
                    rows.extend(call(xs[0]))
                except NaverAdsError as e:
                    if e.status != 400:
                        raise
                    bad.append(xs[0])
                return
            mid = len(xs) // 2
            for half in (xs[:mid], xs[mid:]):
                try:
                    rows.extend(call(",".join(half)))
                except NaverAdsError as e:
                    if e.status != 400:
                        raise
                    split(half)
        split(part)
        if len(bad) == len(part):
            raise first
        self.bad_stat_ids.update((bd, b) for b in bad)       # 같은 종류의 조회(구분 · 기간 성과)에서만 빼고 다시 묻지 않음
        return rows

    BISECT_CODES = ("11001",)
    BISECT_MAX_CALLS = 40

    # 네이버가 /stats 의 시간대(hh24) · 기기(pcMblTp) 나눔을 받지 않는 날이 있음 (12-13 실측: 캠페인이 있는 모든 계정에서 400).
    # 한 계정에서 거절되면 이번 실행의 나머지 계정은 묻지 않고 바로 상세 보고서로 감 (계정마다 나눠 묻기 최대 40번 × 3가지를 아낌).
    # 클래스에 두어 계정끼리 공유, 실행이 새로 시작되면 다시 한 번 물어봄 (네이버가 고치면 저절로 돌아옴)
    unsupported_breakdowns: set[str] = set()

    def _breakdown_call(self, breakdown: str, fn):
        if breakdown in NaverAds.unsupported_breakdowns:
            return {}
        try:
            return fn()
        except NaverAdsError as e:
            if e.status == 400:
                # 거절은 '실패'가 아니라 '이 나눔은 안 받음': 빈 결과를 돌려 상세 보고서로 대신 채우게 함
                # (12-22 실측: 묶음마다 첫 계정이 '부가 분석 실패'로 찍혔지만 상세 보고서로 다 채워졌음, 가짜 실패 줄만 남음)
                NaverAds.unsupported_breakdowns.add(breakdown)
                return {}
            raise

    def _skip(self, ids: list[str], breakdown: str = "") -> list[str]:
        return [i for i in ids if (breakdown, i) not in self.bad_stat_ids]

    # 전환매출(convAmt)은 공식 예제(2019)의 필드 목록에 없어, 거절되면 빼고 다시 부릅니다.
    no_conv_amt = False

    def _fields(self, fields: list[str]) -> list[str]:
        return [f for f in fields if f != "convAmt"] if self.no_conv_amt else list(fields)

    def _stats_call(self, cid: str, **params):
        try:
            return self.get("/stats", cid, **params)
        except NaverAdsError as e:
            if e.status == 400 and "convAmt" in params.get("fields", []) and not self.no_conv_amt:
                self.no_conv_amt = True
                try:
                    return self.get("/stats", cid, **{**params, "fields": self._fields(params["fields"])})
                except NaverAdsError as e2:
                    if e2.status == 400:
                        # 빼고 물어도 거절 → convAmt 탓이 아님 (예: 지원 안 되는 대상). 표시를 되돌리고 원래 오류를 냄
                        self.no_conv_amt = False
                        raise e from None
                    raise
            raise

    def position_bids(self, cid: str, targets: dict[str, int], device: str = "MOBILE",
                      chunk: int = 50) -> dict[str, float]:
        """키워드를 원하는 순위에 올리려면 필요한 예상 입찰가. {키워드ID: 순위} → {키워드ID: 입찰가}.
        공식 예제: POST /estimate/average-position-bid/id  body {device, items:[{key, position}]}"""
        out: dict[str, float] = {}
        items = [{"key": k, "position": int(p)} for k, p in targets.items()]
        for i in range(0, len(items), chunk):
            res = self.request("POST", "/estimate/average-position-bid/id", cid,
                               body={"device": device, "items": items[i:i + chunk]}) or {}
            for e in res.get("estimate", []):
                kid = e.get("nccKeywordId") or e.get("key")
                if kid and to_num(e.get("bid")) > 0:
                    out[kid] = to_num(e.get("bid"))
        return out

    def position_bids_kw(self, cid: str, targets: dict[str, int], device: str = "MOBILE", chunk: int = 50) -> dict[str, float]:
        """아직 등록 안 한 키워드(글자)의 순위별 예상 입찰가. {키워드: 순위} → {키워드: 입찰가}.
        POST /estimate/average-position-bid/keyword (id 판과 같은 모양, key 가 키워드 글자)"""
        out: dict[str, float] = {}
        items = [{"key": k, "position": int(p)} for k, p in targets.items()]
        for i in range(0, len(items), chunk):
            res = self.request("POST", "/estimate/average-position-bid/keyword", cid,
                               body={"device": device, "items": items[i:i + chunk]}) or {}
            for e in res.get("estimate", []):
                k = e.get("keyword") or e.get("key")
                if k and to_num(e.get("bid")) > 0:
                    out[k] = to_num(e.get("bid"))
        return out

    def ad_extensions(self, cid: str, adgroup_id: str) -> list[dict]:
        """광고그룹에 붙은 확장소재(이미지 · 서브링크 · 가격 · 홍보문구 · 전화 등). 읽기만."""
        return clean_rows(self.get("/ncc/ad-extensions", cid, ownerId=adgroup_id), where="GET /ncc/ad-extensions")

    def ads(self, cid: str, adgroup_id: str) -> list[dict]:
        """광고그룹의 소재(문구 광고·쇼핑 상품 광고)."""
        return clean_rows(self.get("/ncc/ads", cid, nccAdgroupId=adgroup_id), "nccAdId", "GET /ncc/ads")

    def stats_breakdown(self, cid: str, ids: list[str], since: str, until: str, breakdown: str,
                        fields: list[str] = STAT_FIELDS, chunk: int = 100) -> dict[str, dict]:
        """기간 성과를 시간대(hh24)·기기(pcMblTp) 등으로 나눠 '모든 id 합계'로 돌려줍니다.
        {구분값: {impCnt, clkCnt, salesAmt, ccnt, convAmt}}.
        응답 모양이 두 가지로 알려져 있어 둘 다 받습니다:
          (가) data 의 각 줄에 breakdowns: [{name/key: 값, impCnt..}]
          (나) data 의 각 줄에 구분값 칸이 바로 있음 (예: "hh24": "13")"""
        out: dict[str, dict] = {}

        def add(key, row):
            if key in (None, ""):
                return
            acc = out.setdefault(str(key), {f: 0.0 for f in fields if f != "avgRnk"})
            for f in acc:
                acc[f] += to_num(row.get(f))

        fields = self._fields(fields)
        ids = self._skip(ids, breakdown)

        def run():
            for i in range(0, len(ids), chunk):
                for row in self._stats_rows(cid, ids[i:i + chunk], fields=fields, timeRange={"since": since, "until": until},
                                            timeIncrement="allDays", breakdown=breakdown):
                    for key, sub in _split_rows(row, breakdown):
                        add(key, sub)
            return out
        return self._breakdown_call(breakdown, run)

    def breakdown_shape(self, cid: str, ids: list[str], since: str, until: str, breakdown: str) -> list[dict]:
        """시간대 · 기기 나눔 응답의 첫 줄을 그대로 (모양 확인용, 부르는 쪽이 키 이름만 남김)."""
        rows = self._stats_rows(cid, ids[:5], fields=self._fields(STAT_FIELDS), timeRange={"since": since, "until": until},
                                timeIncrement="allDays", breakdown=breakdown)
        return rows[:1]

    def prefetch_reports(self, cid: str, specs: dict[str, list[str]], wait: float = 180.0) -> None:
        """여러 종류 보고서를 한꺼번에 등록하고 한 번에 기다림 (종류마다 따로 기다리던 시간을 줄임).
        받은 것은 기억해 두고, 뒤이은 stat_reports 가 그대로 씀."""
        got = self._run_report_jobs(cid, [(tp, d) for tp, days in specs.items() for d in days], wait)
        self._remember_reports(cid, got)

    def mark_reports_empty(self, cid: str, specs: dict[str, list[str]]) -> None:
        """이 날짜들의 보고서는 비어 있다고 기억 (노출이 없던 계정, 등록 · 기다림 없이)."""
        self._remember_reports(cid, {(tp, d): [] for tp, days in specs.items() for d in days})

    def _remember_reports(self, cid, got) -> None:
        cache = self.__dict__.setdefault("_report_cache", {})
        for (tp, day), rows in got.items():
            cache[(cid, tp, day)] = rows

    def stat_reports(self, cid: str, report_tp: str, days: list[str], wait: float = 180.0) -> dict[str, list[list[str]]]:
        """같은 종류 보고서 여러 날짜를 한꺼번에 등록하고(네이버 쪽에서 동시에 만들어짐) 다 받으면 돌려줍니다.
        {날짜: TSV 줄 목록}. 못 받은 날짜는 빠집니다. prefetch_reports 로 미리 받은 날은 다시 부르지 않음."""
        cache = self.__dict__.get("_report_cache", {})
        out = {d: cache[(cid, report_tp, d)] for d in days if (cid, report_tp, d) in cache}
        rest = [d for d in days if d not in out]
        if rest:
            out.update({d: rows for (_, d), rows in self._run_report_jobs(cid, [(report_tp, d) for d in rest], wait).items()})
        return out

    def _run_report_jobs(self, cid: str, wanted: list[tuple[str, str]], wait: float) -> dict[tuple[str, str], list[list[str]]]:
        # 지난날 보고서는 바뀌지 않음, 보관함에 있으면 다시 신청하지 않음 (12-21: 고객 한 곳 보고서 75~106개 중 8분 안에 41~95개를 못 받음)
        hit = {(tp, day): REPORT_STORE[_store_key(cid, tp, day)] for tp, day in wanted if _store_key(cid, tp, day) in REPORT_STORE}
        self.report_hits = getattr(self, "report_hits", 0) + len(hit)
        got = self._run_report_jobs_net(cid, [w for w in wanted if w not in hit], wait) if len(hit) < len(wanted) else {}
        cutoff = _store_cutoff()
        for (tp, day), rows in got.items():
            if day <= cutoff:
                REPORT_STORE[_store_key(cid, tp, day)] = rows
        return {**hit, **got}

    def _run_report_jobs_net(self, cid: str, wanted: list[tuple[str, str]], wait: float) -> dict[tuple[str, str], list[list[str]]]:
        jobs: dict[tuple[str, str], int] = {}
        for tp, day in wanted:
            try:
                job = self.request("POST", "/stat-reports", cid, body={"reportTp": tp, "statDt": day.replace("-", "")})
            except NaverAdsError:
                continue
            if (job or {}).get("reportJobId"):
                jobs[(tp, day)] = job["reportJobId"]
        out: dict[tuple[str, str], list[list[str]]] = {}
        pending = dict(jobs)
        # 한 고객의 보고서 기다림 합계에 상한 (12-19~20: 네이버 보고서가 느려져 묶음 하나가 15분 → 1시간 넘게 걸림).
        # 상한을 넘으면 남은 보고서는 짧게만 기다리고 없으면 그 부가 분석을 건너뜀 (리포트 자체는 나감)
        left = max(20.0, STAT_WAIT_BUDGET - self.report_wait_s)
        wait = min(wait, left)
        t0 = time.time()
        deadline = t0 + wait
        use_list = len(pending) > 3
        while pending and time.time() < deadline:
            # 보고서가 많으면(한 고객 49개) 하나씩 묻지 않고 목록 한 번으로 상태를 봄 (12-20: 고객당 API 800회).
            # 목록이 안 되거나 모양이 다르면 예전처럼 하나씩
            listed = self._report_list(cid) if use_list else None
            if not listed or not any(str(j) in listed for j in pending.values()):
                listed, use_list = None, False      # 목록에 우리 보고서가 안 보이면 이 고객은 하나씩 묻기로
            for day, jid in list(pending.items()):
                info = listed.get(str(jid)) if listed is not None else None
                if info is None or (info.get("status") == "BUILT" and not info.get("downloadUrl")):
                    info = self.get(f"/stat-reports/{jid}", cid) or {}
                status = info.get("status")
                if status == "BUILT":
                    out[day] = self._download(cid, info.get("downloadUrl", ""))
                    pending.pop(day)
                elif status == "NONE":          # 그날 데이터 없음, 정상 (빈 보고서)
                    out[day] = []
                    pending.pop(day)
                elif status not in ("REGIST", "RUNNING", "WAITING"):   # ERROR·AGGREGATING(집계 전)
                    pending.pop(day)
            if pending:
                # 처음 1분은 5초마다, 그 뒤로는 10초마다 (12-20: 보고서가 느린 날 기다리는 보고서마다 5초마다 물어
                # 고객 한 곳에 API 500~800회 · 네이버 '호출 과다'(429)까지 남. 늦게 나오는 날 10초 늦게 아는 것은 상관없음)
                time.sleep(report_poll_s(time.time() - t0))
        self.report_wait_s += time.time() - t0
        self.report_jobs += len(jobs)
        self.report_late += len(pending)
        for jid in jobs.values():
            try:
                self.request("DELETE", f"/stat-reports/{jid}", cid)
            except NaverAdsError:
                pass
        return out

    def _report_list(self, cid: str) -> dict[str, dict] | None:
        """등록된 보고서 목록 {번호: 정보}. 실패하거나 목록 모양이 아니면 None (하나씩 묻기로)."""
        try:
            rows = self.get("/stat-reports", cid)
        except NaverAdsError:
            return None
        if not isinstance(rows, list):
            return None
        out = {str(r.get("reportJobId")): r for r in rows if isinstance(r, dict) and r.get("reportJobId") is not None}
        return out if out or not rows else None

    def _download(self, cid: str, url: str) -> list[list[str]]:
        if not url:
            return []
        ts = str(int(time.time() * 1000))
        req = urllib.request.Request(url, headers={   # 다운로드 서명 경로는 항상 /report-download (공식 예제)
            "X-Timestamp": ts, "X-API-KEY": self.api_key, "X-Customer": str(cid),
            "X-Signature": signature(self.secret, ts, "GET", "/report-download"),
        })
        with self._open(req, timeout=120) as resp:
            text = resp.read().decode("utf-8", "replace")
        return [line.split("\t") for line in text.splitlines() if line.strip()]

    def performance(self, cid: str, keyword_id: str, bids: list[int], device: str = "MOBILE") -> list[dict]:
        """입찰가별 예상 노출·클릭·비용. 공식 예제: POST /estimate/performance/id
        body {device, keywordplus, key, bids} → estimate(예제 모델은 'estiamte' 오타) [{bid, clicks, impressions, cost}]"""
        res = self.request("POST", "/estimate/performance/id", cid,
                           body={"device": device, "keywordplus": False, "key": keyword_id, "bids": bids}) or {}
        rows = res.get("estimate") or res.get("estiamte") or []
        return [{"bid": to_num(r.get("bid")), "clicks": to_num(r.get("clicks")), "cost": to_num(r.get("cost")),
                 "impressions": to_num(r.get("impressions"))} for r in rows if isinstance(r, dict)]

    def stats_breakdown_by_id(self, cid: str, ids: list[str], since: str, until: str, breakdown: str,
                              fields: list[str] = STAT_FIELDS) -> dict[str, dict[str, dict]]:
        """id 마다 따로: {id: {구분값: {필드..}}} (예: 캠페인별 시간대, 예산 소진 확인용)"""
        out: dict[str, dict[str, dict]] = {}
        fields = self._fields(fields)
        ids = self._skip(ids, breakdown)
        if breakdown in NaverAds.unsupported_breakdowns:
            return {}
        for i in range(0, len(ids), 100):
            for row in self._stats_rows(cid, ids[i:i + 100], fields=fields, timeRange={"since": since, "until": until},
                                        timeIncrement="allDays", breakdown=breakdown):
                rid = row.get("id")
                if not rid:
                    continue
                for key, sub in _split_rows(row, breakdown):
                    cur = out.setdefault(rid, {})
                    if key in cur:           # 같은 구분값이 여러 줄로 오면 더함
                        cur[key] = {f: to_num(cur[key].get(f)) + to_num(sub.get(f)) for f in fields}
                    else:
                        cur[key] = sub
        return out

    def stat_report(self, cid: str, report_tp: str, day: str, wait: float = 60.0) -> list[list[str]]:
        """비동기 대용량 보고서(StatReport)를 만들고 받아 TSV 줄 목록으로 돌려줍니다.
        예) EXPKEYWORD = 실제 검색어별 성과. day 는 YYYY-MM-DD. 실패하면 []."""
        # 공식 예제(naver/searchad-apidoc php-sample/stat_report_sample.php): statDt 는 'YYYYMMDD'
        job = self.request("POST", "/stat-reports", cid, body={"reportTp": report_tp, "statDt": day.replace("-", "")})
        job_id = (job or {}).get("reportJobId")
        if not job_id:
            return []
        deadline = time.time() + wait
        url = ""
        while time.time() < deadline:
            info = self.get(f"/stat-reports/{job_id}", cid) or {}
            status = info.get("status")
            if status == "BUILT":
                url = info.get("downloadUrl", "")
                break
            if status not in ("REGIST", "RUNNING", "WAITING"):   # NONE(데이터 없음)·ERROR·AGGREGATING(집계 전)
                break
            time.sleep(5)
        rows: list[list[str]] = []
        if url:
            ts = str(int(time.time() * 1000))
            req = urllib.request.Request(url, headers={   # 다운로드 서명 경로는 항상 /report-download (공식 예제)
                "X-Timestamp": ts, "X-API-KEY": self.api_key, "X-Customer": str(cid),
                "X-Signature": signature(self.secret, ts, "GET", "/report-download"),
            })
            with self._open(req, timeout=120) as resp:
                text = resp.read().decode("utf-8", "replace")
            rows = [line.split("\t") for line in text.splitlines() if line.strip()]
        try:
            self.request("DELETE", f"/stat-reports/{job_id}", cid)
        except NaverAdsError:
            pass
        return rows

    def bizmoney(self, cid: str) -> float | None:
        """비즈머니 잔액(원). 조회가 안 되면 None."""
        try:
            res = self.get("/billing/bizmoney", cid) or {}
        except NaverAdsError:
            return None
        v = res.get("bizmoney") if isinstance(res, dict) else None
        return to_num(v) if is_num(v) else None      # 읽을 수 없는 값을 0원으로 보면 '충전금이 바닥났다'는 거짓 경보가 감 (2027-01-02)

    def related_keywords(self, cid: str, hints: list[str]) -> list[dict]:
        """연관 키워드와 월간 검색수 (힌트는 최대 5개)."""
        hints = [h.replace(" ", "") for h in hints if h][:5]
        if not hints:
            return []
        res = self.get("/keywordstool", cid, hintKeywords=",".join(hints), showDetail=1) or {}
        return clean_rows(res.get("keywordList") if isinstance(res, dict) else res, "relKeyword", "GET /keywordstool")


MAX_REASONABLE = 1e11     # 광고 지표로 나올 수 없는 크기(1,000억)는 잘못 들어온 값으로 봄


def is_num(v) -> bool:
    """숫자로 읽히는 값인지. to_num 은 못 읽은 값도 0으로 돌려주므로, '정말 0'과 '못 읽음'이 다른 뜻일 때 먼저 확인."""
    if isinstance(v, bool) or v is None:
        return False
    try:
        return math.isfinite(float(str(v).replace(",", "").strip()))
    except ValueError:
        return str(v).strip().startswith("<")


def to_num(v) -> float:
    """API 숫자 값 (노출·클릭·비용·전환·매출·순위, 모두 0 이상).
    "< 10" 같은 문자열은 5로, 숫자가 아니거나(NaN·무한대) 음수·터무니없이 큰 값은 0으로 봅니다.
    하나의 이상한 값 때문에 고객사 리포트 전체가 멈추지 않게."""
    if isinstance(v, bool):
        return 0.0
    if isinstance(v, (int, float)):
        x = float(v)
    else:
        s = str(v or "").replace(",", "").strip()
        if s.startswith("<"):
            return 5.0
        try:
            x = float(s)
        except ValueError:
            return 0.0
    if not math.isfinite(x) or x < 0 or x > MAX_REASONABLE:
        return 0.0
    return x
