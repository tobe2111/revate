# 메타 앱 심사 준비물 (유어팀 · Marketing API 앱)

비즈니스 인증은 끝났습니다. 아래 순서대로 하면 심사 신청까지 갈 수 있습니다.
심사는 **한 번만** 받으면 되고, 업체가 늘어도 다시 받지 않습니다.

---

## 0. 무엇을 신청하나 — "실제로 쓰는 권한만"

메타 심사관은 **신청한 권한을 앱이 실제로 쓰는 장면**을 영상에서 확인합니다.
쓰지 않는 권한을 같이 넣으면 그 이유로 통째로 반려되는 일이 많습니다.

| 권한 | 신청 | 이유 |
|---|---|---|
| `ads_read` (고급 액세스) | ✅ 신청 | 광고 성과(비용·노출·클릭·구매·상담 신청 수)를 읽는 데 씀. 이 도구의 핵심 |
| `ads_management` | ❌ 지금은 안 함 | 이 도구는 광고를 **바꾸지 않고 읽기만** 함 |
| `leads_retrieval` | ❌ 지금은 안 함 | 상담 신청 **건수**는 `ads_read`로 나옴. 신청자 이름·연락처를 가져오는 기능이 생기면 그때 추가 심사 |
| `business_management` | ❌ 지금은 안 함 | 업체 계정 연결은 비즈니스 관리자 화면에서 사람이 직접 함 |
| `pages_show_list`, `pages_read_engagement` | ❌ 지금은 안 함 | 페이지 데이터를 쓰지 않음 |

> 이미 "표준(Standard) 액세스"로 받아 둔 권한은 그대로 두면 됩니다. 지우지 않아도 됩니다.
> **고급 액세스 심사는 `ads_read` 하나만** 올리세요.

---

## 1. 앱 기본 설정 (앱 대시보드 → 앱 설정 → 기본 설정)

| 칸 | 넣을 값 |
|---|---|
| 앱 아이콘 | 유어팀 로고 1024×1024 PNG |
| 카테고리 | 비즈니스 및 페이지 (Business and Pages) |
| 개인정보처리방침 URL | `https://ur-team.com/privacy/` |
| 서비스 약관 URL | `https://ur-team.com/terms/` |
| 사용자 데이터 삭제 | "데이터 삭제 안내 URL" 선택 → `https://ur-team.com/privacy/#meta` |
| 연락처 이메일 | 유어팀 대표 메일 |

그다음 화면 맨 위에서 앱 모드를 **라이브(Live)** 로 바꿉니다.

---

## 2. 개인정보처리방침에 넣을 문단

지금 `ur-team.com/privacy/`에는 메타 광고 데이터 이야기가 없습니다.
아래 문단을 새 항목으로 추가하고, 그 항목의 주소 끝에 `#meta` 앵커를 달아 주세요.

```
□ 메타(페이스북 · 인스타그램) 광고 성과 데이터

회사는 광고 운영을 맡긴 고객사가 메타 비즈니스 관리자에서 접근 권한을 준 광고 계정에
한해, 메타 마케팅 API로 광고 성과 데이터를 읽습니다.

· 읽는 항목: 캠페인 · 광고 세트 · 광고 이름, 광고비, 노출수, 도달수, 빈도, 링크 클릭수,
  구매 수와 구매 금액, 상담 신청(잠재 고객) 수
· 읽지 않는 항목: 광고를 본 사람이나 상담을 신청한 사람의 이름 · 연락처 등 개인을
  알아볼 수 있는 정보
· 쓰는 곳: 고객사에 드리는 광고 성과 보고서와 예산 조정 · 소재 교체 제안
· 광고를 바꾸지 않습니다: 읽기 전용이며, 예산이나 광고를 직접 수정하지 않습니다.
· 외부 전달: 보고서의 요약 문장을 만들 때 숫자(광고 이름과 성과 수치)를 Anthropic PBC
  (미국)의 AI 서비스로 보내며, 해당 서비스는 이를 학습에 쓰지 않습니다.
· 보관 기간: 보고서는 만든 뒤 90일 동안 보관하고 지웁니다. 계약이 끝나면 즉시 지웁니다.

데이터 삭제 요청: 고객사는 언제든지 메타 비즈니스 관리자 → 비즈니스 설정 → 파트너에서
유어팀의 접근 권한을 해제하면 그 즉시 데이터 수집이 멈춥니다. 이미 만든 보고서의 삭제는
아래 개인정보 보호책임자 이메일로 "메타 광고 데이터 삭제"라고 요청하시면 7일 안에 지우고
결과를 알려 드립니다.
```

> "Anthropic … 외부 전달" 줄은 AI 요약을 켜 둘 때만 필요합니다. 국외 이전이라 4항
> 위탁 표에도 같은 내용을 한 줄 추가하는 게 맞습니다.
> 보관 기간 90일은 예시입니다. 유어팀 방침에 맞게 바꾸세요.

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
sets. Staff review the report and make any change manually in Ads Manager.

The app is read-only. It does not create, edit, or pause campaigns, and it does not read
any personal information about people who saw or responded to ads. We need Advanced
Access because the ad accounts belong to our clients' own business portfolios, not to the
business that owns this app.
```

**한국어 (뜻 확인용)**

> 유어팀은 한국 광고 대행사입니다. 이 앱은 직원이 쓰는 내부 보고 도구이며, 고객사가 메타
> 비즈니스 관리자에서 유어팀에게 광고 계정 접근(파트너 권한)을 준 경우에만 씁니다.
> `ads_read`로 그 광고 계정의 광고별 성과(광고비·노출·도달·빈도·링크 클릭·구매 수와 금액·
> 상담 신청 수)를 읽어, 어떤 광고가 남는지, 어떤 광고가 지쳤는지(빈도↑·클릭률↓), 예산을
> 어디로 옮기면 좋은지 보고서로 만듭니다. 실제 변경은 직원이 광고 관리자에서 직접 합니다.
> 읽기 전용이며 광고를 만들거나 바꾸지 않고, 개인정보는 읽지 않습니다. 고객사 소유 계정이라
> 고급 액세스가 필요합니다.

---

## 4. 심사용 화면 녹화 순서 (2~3분, 소리 없어도 됨)

녹화 프로그램: 맥은 `Shift+Cmd+5`, 윈도우는 `Win+Alt+R`. 화면에 자막 대신 메모장에 한
줄씩 설명을 띄워 두면 좋습니다(영어).

1. **메타 비즈니스 관리자** → 비즈니스 설정 → 광고 계정 화면을 보여 줌
   (자막: "Client ad account shared with UR-TEAM via partner access")
2. **GitHub → Actions → "메타 광고 AI 리포트 (준비 단계)"** 화면에서 `check` 실행 → 로그에
   "토큰 살아 있음 / 광고 계정 접근 가능 / 성과 데이터 호출 가능"이 뜨는 장면
   (자막: "The tool calls the Insights API with ads_read")
3. 같은 화면에서 `demo` 실행 → 끝나면 Artifacts의 보고서 파일을 내려받아 브라우저로 엶
   (자막: "Report generated from ad Insights")
4. 보고서를 천천히 아래로 스크롤: 맨 위 요약 숫자 → 광고별 판정표 → 소재 피로도 →
   예산 이동 제안
5. **광고 관리자**를 열어 보고서에서 "교체"로 나온 광고를 직원이 직접 끄는 장면
   (자막: "Staff apply the suggestion manually. The app never edits ads.")

> 샌드박스 계정은 성과 숫자가 0이라 3번에서 연습용 숫자(demo)를 씁니다. 설명란에
> "Sandbox ad accounts return no Insights, so the report in the video uses sample data
> in the same format."라고 한 줄 적어 두세요.

---

## 5. 신청 전 체크리스트

- [ ] 비즈니스 인증 완료 ✅
- [ ] 앱 아이콘·카테고리·개인정보처리방침·약관·데이터 삭제 URL 입력
- [ ] 개인정보처리방침에 2번 문단 추가 (홈페이지 반영 후 주소가 열리는지 확인)
- [ ] 앱 모드 라이브
- [ ] `ads_read` 고급 액세스 하나만 "심사 요청"
- [ ] 3번 설명 붙여넣기, 4번 영상 올리기
- [ ] 최근 API 호출 기록이 필요하다고 나오면: Actions에서 `check`를 며칠에 걸쳐 여러 번
      실행 (실행할 때마다 호출이 쌓임)

심사는 보통 며칠~2주 걸립니다. 반려되면 사유 문장을 그대로 복사해 Claude에게 주세요.
