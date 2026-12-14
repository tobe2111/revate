# 다음 메타 심사: `leads_retrieval` (상담 신청자 이름 · 연락처 가져오기)

첫 심사가 끝난 뒤 **따로** 신청합니다. 쓰는 코드: `metaads/leads.py`, GitHub Actions **메타 상담 신청자 확인**.

## 하는 일

고객사의 잠재고객 양식(상담 신청서) 광고에 들어온 신청자 이름 · 전화번호 · 이메일 · 답을 읽어,
고객사가 빨리 연락할 수 있게 넘겨 줍니다. 신청 **건수**는 지금도 ads_read 로 나오고, 이 권한은 **사람 정보**를 위한 것입니다.

- 쓰는 메타 호출: `act_<계정>/insights`(신청이 들어온 광고 찾기) → `<광고>/leads`(그 광고의 신청자, 기간 필터)
- 공개 저장소라 신청자 정보는 저장소 · 실행 기록 · 결과 파일에 남기지 않습니다. 화면에 보일 때는 가린 값만.
- 받을 곳: **광고주별 구글 시트** (설정은 [LEADS.md](LEADS.md)). 매시간 새 신청자만 한 줄씩 쌓습니다.

메타가 신청자 읽기에 함께 요구하는 권한: `ads_management`, `pages_show_list`, `pages_read_engagement`, `pages_manage_ads`
(첫 심사 + `pages_manage_ads` 심사로 모두 갖춰짐). 토큰 주인은 고객 페이지의 **잠재 고객 액세스**가 있어야 합니다
(페이지 설정 → 고급 메시지 · 잠재 고객 액세스, 또는 비즈니스 설정 → 연동 → 잠재 고객 액세스).

## leads_retrieval 칸에 붙여넣기 (English)

```
UR-TEAM is a Korean advertising agency that runs lead ads for client businesses that shared their ad
accounts and Pages with our business portfolio through Business Manager partner access.

We use leads_retrieval only to read the leads submitted to our clients' own lead ad forms, so that the
client can contact the people who asked for a consultation. For each client ad account, the app finds
the ads that received leads and reads those leads (name, phone number, email and the form answers) for
a recent time window. Every hour, new leads are written to a
private Google Sheet kept for that client, which only UR-TEAM and the client's own staff can open, so
the client can call back the people who asked. Each lead is written once (de-duplicated by lead ID).

Lead data is not stored in our code repository, logs or reports, and it is never used for anything
else: not for our own marketing, not for building audiences, and not shared with third parties.
Leads are kept only as long as the client needs to follow up, and deleted on the client's request.
```

**한국어 (뜻 확인용)**

> 고객사가 맡긴 광고 계정의 상담 신청서 광고에 들어온 신청자(이름 · 전화 · 이메일 · 답)를 읽어, 고객사가
> 연락할 수 있게 광고주별 비공개 구글 시트에 한 줄씩 넣는 데만 씁니다. 저장소 · 기록 · 리포트에 남기지 않고, 다른 용도
> (우리 마케팅, 타깃 만들기, 제3자 제공)로 쓰지 않습니다.

## 개인정보처리방침

신청 전에 `ads.ur-team.com/privacy` 에 아래 항목을 더해야 합니다(초안).

> **메타 상담 신청 광고 신청자 정보** · 고객사가 유어팀에 맡긴 메타(페이스북 · 인스타그램) 상담 신청 광고에
> 신청한 분의 이름 · 연락처 · 신청서 답을, 그 고객사가 연락드릴 수 있도록 고객사별 비공개 구글 시트에 옮깁니다.
> 이 정보는 해당 고객사와 유어팀 담당자만 볼 수 있고, 다른 목적(유어팀 광고, 타깃 만들기, 제3자 제공)에 쓰지 않습니다.
> 고객사와의 계약이 끝나거나 고객사 · 신청하신 분이 요청하면 지웁니다. 문의: jiwon@ur-team.com

## 화면 녹화 순서 (약 90초)

미리 할 것: 페이지에 상담 신청서(양식) 하나, 메타 **리드 광고 테스트 도구**
(developers.facebook.com/tools/lead-ads-testing)로 그 양식에 시험 신청 1건 넣기.
토큰은 위 권한들을 체크해 새로 받습니다.

1. (10초) 자막: "UR-TEAM forwards consultation requests from a client's lead ads to the client."
2. (20초) 리드 광고 테스트 도구에서 시험 신청을 넣는 장면.
3. (20초) GitHub Actions → **메타 상담 신청자 확인** 실행 → "신청자 1명" (공개 기록엔 개수만 나오는 것도 보여 줌).
4. (30초) 광고주 구글 시트에 시험 신청자 이름 · 연락처가 한 줄로 들어온 장면.
5. (10초) 자막: "Lead data is not stored in logs or reports and is used only for the client's follow-up."

## API 호출 기록

심사 화면이 `leads_retrieval` 호출 1회를 요구하면, 위 3번을 한 번 실행하면 쌓입니다.
