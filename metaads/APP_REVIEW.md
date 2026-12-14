# 메타 앱 심사 준비물 (유어팀 · Marketing API 앱)

비즈니스 인증은 끝났습니다. 아래 순서대로 하면 심사 신청까지 갈 수 있습니다.
심사는 **한 번만** 받으면 되고, 업체가 늘어도 다시 받지 않습니다.

---

## 0. 무엇을 신청하나, "실제로 쓰는 권한만"

메타 심사관은 **신청한 권한을 앱이 실제로 쓰는 장면**을 영상에서 확인합니다.
쓰지 않는 권한을 같이 넣으면 그 이유로 통째로 반려되는 일이 많습니다.

| 권한 | 신청 | 이유 |
|---|---|---|
| `ads_read` (고급 액세스) | ✅ 신청 | 광고 성과(비용·노출·클릭·구매·상담 신청 수)를 읽는 데 씀. 이 도구의 핵심 |
| `ads_management` (고급 액세스) | ✅ 신청 | 제안 적용: 손해 광고세트·소재 끄기, 광고세트 하루 예산 ±20% (`apply.py`). 고객사가 "승인 후 적용" 또는 "자동"을 고른 경우만 |
| `leads_retrieval` | ❌ 지금은 안 함 | 상담 신청 **건수**는 `ads_read`로 나옴. 신청자 이름·연락처를 가져오는 기능이 생기면 그때 추가 심사 |
| `business_management` | ❌ 지금은 안 함 | 업체 계정 연결은 비즈니스 관리자 화면에서 사람이 직접 함 |
| `pages_show_list` | ✅ 신청 (2026-12-14) | 메타 규칙상 `ads_management` 에 필요. 직원이 맡은 페이지 목록으로 고객 광고 계정과 페이지를 짝지음 (`managed_pages`) |
| `pages_read_engagement` | ✅ 신청 (2026-12-14) | 메타 규칙상 `ads_management` 에 필요. 리포트 머리의 "광고하는 페이지: 이름 (팔로워 N명)" 표시 (`page_info`). 게시물·댓글·사람 정보는 안 읽음 |
| `pages_manage_ads` | ❌ 안 함 | 페이지 이름으로 광고를 새로 만들지 않음 |

> 이미 "표준(Standard) 액세스"로 받아 둔 권한은 그대로 두면 됩니다. 지우지 않아도 됩니다.
> 고급 액세스 심사: `ads_read`, `ads_management`, `pages_read_engagement`, `pages_show_list` 네 개 (2026-12-14 대표님 결정).
> `run.py check` 를 돌리면 네 권한 모두 API 호출 기록이 남습니다 (토큰에 네 권한이 다 있어야 함).

---

## 1. 앱 설정 (새 앱 대시보드 기준)

바로가기: https://developers.facebook.com/apps/1133579589512181/settings/basic/
(왼쪽 메뉴에서 찾을 때: **앱 만들기 → 앱 설정 → 기본 설정**. 메뉴가 접혀 있으면 "앱 설정"을 눌러 펼칩니다.)

| 칸 | 넣을 값 |
|---|---|
| 앱 아이콘 | 유어팀 로고 1024×1024 PNG |
| 카테고리 | 비즈니스 및 페이지 |
| 개인정보처리방침 URL | `https://ads.ur-team.com/privacy` |
| 서비스 약관 URL | `https://ads.ur-team.com/terms` |
| 사용자 데이터 삭제 | "데이터 삭제 안내 URL" → `https://ads.ur-team.com/privacy#meta` |
| 연락처 이메일 | 유어팀 대표 메일 |

맨 아래 **변경 내용 저장**.

**라이브 전환**: 비즈니스 유형 앱에는 라이브 스위치가 없습니다(메타 공식 안내). 대신 왼쪽 메뉴
**게시(Publish)** 화면이 있으면 거기서 남은 항목을 확인하고 **게시**를 누릅니다. 없으면 건너뜁니다.

---

## 2. 개인정보처리방침

`ads.ur-team.com/privacy` 8항 "메타(페이스북 · 인스타그램) 광고 성과 데이터"에 넣었습니다
(tobe2111/website#466). `#meta`로 바로 열립니다.

---

## 3. 권한 사용 설명 (심사 신청서 "ads_read" 칸에 붙여넣기)

심사관은 보통 영어로 읽습니다. 영어로 넣는 것을 권합니다.

**English (붙여넣기용)**

```
UR-TEAM is a Korean advertising agency. This app is an internal reporting tool that our
staff run for client businesses who have granted our business portfolio access to their
ad accounts through Meta Business Manager (partner access).

We use ads_read to read ad-level Insights (spend, impressions, reach, frequency, link
clicks, purchases and purchase value with 7-day click / 1-day view attribution, and lead
counts) for those client ad accounts only. The app turns these numbers into a daily
performance report for the client: which ads are profitable, which ads show creative
fatigue (rising frequency and falling CTR), and how budget could be shifted between ad
sets. Depending on the mode each client chooses, staff either apply changes manually in
Ads Manager or approve them in the app (see our ads_management request).

The app does not read any personal information about people who saw or responded to ads.
We need Advanced
Access because the ad accounts belong to our clients' own business portfolios, not to the
business that owns this app.
```

**한국어 (뜻 확인용)**

> 유어팀은 한국 광고 대행사입니다. 이 앱은 직원이 쓰는 내부 보고 도구이며, 고객사가 메타
> 비즈니스 관리자에서 유어팀에게 광고 계정 접근(파트너 권한)을 준 경우에만 씁니다.
> `ads_read`로 그 광고 계정의 광고별 성과(광고비·노출·도달·빈도·링크 클릭·구매 수와 금액·
> 상담 신청 수)를 읽어, 어떤 광고가 남는지, 어떤 광고가 지쳤는지(빈도↑·클릭률↓), 예산을
> 어디로 옮기면 좋은지 보고서로 만듭니다. 적용은 고객사가 고른 방식대로(직접 / 승인 후 / 자동) 합니다.
> 개인정보는 읽지 않습니다. 고객사 소유 계정이라
> 고급 액세스가 필요합니다.

---

### ads_management 칸에 붙여넣기 (English)

```
We use ads_management only to apply the optimization suggestions from our daily report to client ad accounts that were shared with UR-TEAM through Business Manager partner access. Each client chooses one of three modes: suggestions only (no changes), apply after a UR-TEAM staff member approves, or apply automatically.

The app makes only three kinds of changes: pause an ad set that keeps losing money, pause an ad that keeps losing money, and raise or lower an ad set's daily budget by at most 20% per run. It never creates ads, never edits targeting, bids or creatives, and never turns on anything that was off (except to undo its own change).

Safety rules: only ACTIVE objects are touched; objects changed in the last 3 days are skipped; budgets never go below the account minimum; at most 10 changes per run; the total budget increase is capped. Every change is logged with its previous value and can be undone. The screencast shows these calls on a sandbox ad account, followed by the undo.
```

### pages_show_list 칸에 붙여넣기 (English)

```
UR-TEAM staff manage client ad accounts that clients shared with our business portfolio through Business Manager partner access. Many clients also give our staff a task on their Facebook Page so we can run ads for that Page.

We use pages_show_list only to list the Pages that the signed-in UR-TEAM staff member can work on (GET /me/accounts, fields id and name). The app matches this list against the Pages that each client ad account promotes, so the daily report shows which Page the ads run from and whether our staff can access it. We do not change Pages, post content, or read any personal information. The screencast shows the "check" step listing the Pages and the report header that names the Page.
```

### pages_read_engagement 칸에 붙여넣기 (English)

```
We use pages_read_engagement only to read basic metadata of the Page that a client's ads run from: the Page name, follower count and link (GET /{page-id}?fields=id,name,followers_count,fan_count,link). The daily ad report shows this in its header ("Advertising Page: name, followers") so the client and our staff can confirm the report covers the right Page and see its audience size next to ad results.

We do not read posts, comments, messages, or any information about people who follow or interact with the Page, and we do not store anything beyond the Page name and follower count in the report. The screencast shows the report header with the Page name and follower count.
```

---

## 4. 심사용 영상

Claude가 만든 100초 영상(`meta_app_review_screencast.mp4`)을 ads_read 칸과 ads_management 칸에 **둘 다** 올립니다
(성과 읽기 + 실제 적용 장면이 함께 들어 있음). 예전 90초 영상(`ads_read_screencast.mp4`)은 쓰지 않습니다. 내용: 앱 목적과 권한 설명 → 실제
API 연결 확인 화면 → 성과 보고서 스크롤(영어 자막) → 직원이 광고 관리자에서 직접 고친다는 안내.
설명란에 "Sandbox ad accounts return no Insights, so the report in the video uses sample data in
the same format."를 적습니다.

---

## 5. 신청 전 체크리스트

- [ ] 비즈니스 인증 완료 ✅
- [ ] 앱 아이콘·카테고리·개인정보처리방침·약관·데이터 삭제 URL 입력
- [x] 개인정보처리방침에 메타 항목 추가
- [ ] 앱 모드 라이브
- [ ] `ads_read` 고급 액세스 하나만 "심사 요청"
- [ ] 3번 설명 붙여넣기, 4번 영상 올리기
- [ ] 최근 API 호출 기록이 필요하다고 나오면: Actions에서 `check`를 며칠에 걸쳐 여러 번
      실행 (실행할 때마다 호출이 쌓임)

심사는 보통 며칠~2주 걸립니다. 반려되면 사유 문장을 그대로 복사해 Claude에게 주세요.
