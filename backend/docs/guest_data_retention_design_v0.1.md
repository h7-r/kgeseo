# 게스트 플레이 · 소셜 온보딩 정기 파기 설계 v0.1 (12/02 PM 승인 · 운영 조회 · 통계 검증 반영)

- 작성: 세진 · STEP 20-2C-1(초안) → STEP 20-2C-2A(최종 보완, 12/01) → **STEP 20-2C-2C(12/02: PM 승인 · 운영 조회 결과 · 첫 파기 전 통계 반영)**.
- 기준: 작성 `34614f05284e`(#225) → 12/02 `origin/main` = `32ede431`(#226 · #227 · #228 · #229 병합) 대조 — 바뀐 것은 워크플로 · 게임 저장(`me.py`) ·
  FE 종료 화면뿐이고 `play_sessions` · `interaction_events` · `beta_events` 모델 · 마이그레이션 · 이벤트 기록 코드는 그대로다(이 설계 · 통계 정의 영향 없음).
  Worktree `C:\dev\kgeseo-guest-retention-1201` · 브랜치 `feat/SJ-guest-data-retention`(브랜치는 `34614f05` 기준, 구현 전 최신 main 으로 다시 맞춘다).
- 통계 SQL: `backend/docs/guest_retention_statistics_queries_v0.1.sql`(12/02 검증판) — §17.
- 참조(바꾸지 않음): `backend_final_audit_v0.1.md` · `retention_scope_audit_v0.1.md`(RSA) · `backend_security_audit_v0.1.md` · `backend_integrity_audit_v0.1.md` ·
  `data_retention_operations.md` · `retention_lock_safety_design_v0.2.md` · `contracts/account_withdrawal_v0.2.md` · `website/src/data/terms.ts`.
- 표기: **[코드]** 저장소 확인 · **[가설]** 재현 전 · **[제안]** 설계안. 결정 ID 는 **GUEST-D**(서비스 종료 가드의 END-D 와 별개).

### 이번 보완에서 바꾼 것 (초안 대비)

| 항목 | 초안 | 보완 | 사유 |
|---|---|---|---|
| 산정 단위(§4-3) | 게스트 단위 — 회차 하나라도 최근이면 게스트 전체 보류 | **회차 단위로 회차 · 이벤트 파기, 게스트 식별자는 남은 회차가 없을 때** | 게스트 단위는 오래된 회차의 보유를 최대 14일 늘린다 |
| L1 정의(§4-1) | 「플레이어 시작 쓰기」 | **「처리가 확정된(커밋된)」 플레이어 시작 쓰기**로 한정 | 거절된 요청(409 · 404 · 422)은 흔적이 없어 백필로 복원할 수 없다 — 정의와 복원 범위를 일치시킴 |
| 백필(§5) | A+C, 「NULL 보호로 조기 삭제 구조적 불가」 | 이벤트 근거로 **확정 쓰기는 정확히 복원**됨을 확인, NULL 보호의 한계 · 판단 불가 행의 보유 초과를 명시 | 과장 표현 정정 |
| 소셜 온보딩 조건(§10) | 기존 `cleanup_condition` 재사용 | **신규 정기 작업은 `expires_at <= 기준 − 1일` 단독 조건** | 기존 조건은 `consumed_at` 기준도 써서 PM 승인 기준과 다르다 |
| 식별자 정리 시점(§8, 최종 검토) | 회차가 모두 지워진 게스트도 「발급 + 14일 ≤ 기준」 | **마지막 회차를 지우는 같은 트랜잭션에서 식별자도 삭제**(발급 시각 판정은 회차 없는 게스트 · 남은 식별자에만) | 식별자 최대 14일 초과 보유 제거 |
| 상호 배제(§9-4) | 백필 잠금은 결정 사항 | **정기 파기와 같은 실행 잠금 이름**(BE 기술 결정) | 백필 · 파기 동시 실행 방지 |
| 결정 목록(§15) | D1~D12 | **GUEST-D1~D13**, PM 결정 · BE 결정 · 이미 승인 구분 | 요청 |
| PM 요약(§16) | 없음 | 신설 | 요청 |
| **12/02** 결정(§15) | GUEST-D1 · D2 · D3 · D5 · D6 · D13 PM 결정 대기 | D1 · D2 · D3 · D5 · D6 · **D13 모두 PM 승인**(D13 은 레거시 0 건이어도 보호 정책 유지) | PM 승인 |
| **12/02** 운영 규모(§12-1) | 미확인 | 운영 조회 결과 반영 — 배치 · 첫 실행 · 일정 판단 | PM 12/01 실행 |
| **12/02** 운영 순서(§13) | 백필 → dry-run → 타이머 | **0단계: 첫 파기 전 통계 집계 · 결과 보관 확인**, 그 전 실제 DELETE · 타이머 금지 | PM 승인(D5 · 통계 선행) |
| **12/02** 통계(§17) | 없음 | 통계 후보 A/B/C · 검증 결과 · 해석 한계 | STEP 20-2C-2C |
| **12/02 정정**(STEP 20-2C-3A) | D13 「해소」 · 24 회차 / 56 이벤트를 첫 파기 건수로 · 배치 100 · 팀원 게스트 「반영 안 됨」 | D13 **승인 완료 · 레거시 보호 유지** · 24 / 56 은 **12/01 조회 시점 규모**(첫 실제 파기 건수는 백필 뒤 dry-run 으로 확정) · **배치 기본 500 유지** · 팀원 게스트 플레이는 **통계에 포함될 수 있음** | PM 지시 |
| **12/02 정정**(§5-1) | 「NPC 확정 트랜잭션도 회차 행을 `FOR UPDATE`」 | **NPC `player_message` 는 회차 행을 잠그지 않는다**(잠금은 auto 만) → 활동 시각은 조건부 UPDATE 로 기록(§5-4) | 코드 대조 |

---

## 1. PM 승인 정책 (다시 승인 요청하지 않는다)

| 항목 | 결정 |
|---|---|
| 시험운영 종료 | 2026-12-31 유지 · 처리방침 유지 |
| 게스트 플레이 | 「마지막 플레이 30일」 정기 파기 · 운영 반영 목표 **12/10** |
| 운영 반영 | 운영 dry-run 뒤 PM 이 타이머 `--tasks` 에 추가 |
| 베타 분석 기록 | 게스트 정기 파기와 분리 → 12/31 종료 일괄 파기 |
| 소셜 온보딩 대기 행 | **`expires_at` 후 1일 삭제** |
| 설문(Google Forms) | PM 수동 처리 |
| 관리자 감사 기록 | 추가 결정 전까지 기존 `audit_log_purge`(달력 1년) 유지 |
| 만료 `user_sessions` | 이번 범위 밖 |
| **(12/02 추가) 결정 목록** | GUEST-D1(L1 · 회차별 파기 + 식별자 후행) · D2(생성 + 이벤트 최댓값 백필) · D3(발급 + 14일 + 30일) · D5(게스트 행동 기록 회차와 함께 30일 파기 · **통계 선행**) · D6(승계 게스트 12/31) 승인 |
| **(12/02 추가) 첫 파기 선행 조건** | 첫 게스트 파기 전 퍼즐 통계 집계 · 검증 완료 확인 — 그 전 실제 게스트 DELETE · `guest_play_purge` 타이머 활성화 금지(§13 0단계) |
| **(12/02 STEP 20-2C-3C) 통계 선행 조건 충족** | PM 이 운영 통계 집계 · 발표 자료 검토 · 결과 원문 비공개 보관(12/31 까지, 그 뒤 삭제)을 확인 — §13 0단계 **충족**. 발표 PDF · Markdown 의 베타 수집 대상 설명 정정 완료. 12/10 목표 유지 |
| **(12/02) 실제 파기 · 타이머 허용 조건** | 0단계 충족과 별개로, 실제 게스트 파기 실행과 타이머 추가는 **제품 코드 검증 → PR 병합 → 전체 앱 배포 확인 → 백필 → 운영 dry-run → PM 확인** 뒤에만 |

## 2. 처리방침 근거 (`terms.ts`, 저장소 main 기준)

- 제12조 ① 시험운영 기간 우선 적용. ③-3 게스트 이용: 「게스트 세션 식별자, 세션 생성·만료 시각, 플레이 세션 식별자 및 게임 진행 상태·시간 정보」.
- **④-2 「게스트 세션 및 플레이 진행 정보 : 마지막 플레이로부터 30일 또는 2026년 12월 31일 중 먼저」.**
- ④-3 「상호작용 이벤트·시험 분석 원자료 : 2026년 12월 31일까지(분석 목적 조기 달성 시 먼저 파기)」.
- 「마지막 플레이」 정의 없음 — 해석은 GUEST-D1.

## 3. 기존 데이터 생명주기 (상세 RSA §3 · §4 · §6)

| 단계 | 쓰는 행 [코드] |
|---|---|
| 게스트 발급 `POST /anonymous-sessions` | `anonymous_sessions` + `guest_sessions`(만료 = 발급 + 14일, 갱신 없음). **로그인 회원도 유효 게스트 쿠키가 없으면 발급받는다** |
| 회차 생성 | `play_sessions`(게스트: `owner_anonymous_session_id`, 회원: `owner_user_id`. 둘 다 `anonymous_session_id` NOT NULL · RESTRICT) |
| 진행 | `interaction_events`(확정된 요청마다 1행) · `play_sessions.updated_at`(상태가 바뀔 때만) |
| 회원 전환 | 유효 게스트만: 회차 소유자 ← 회원, 게스트 `revoked_at`, `guest_session_transfers` 1행 |
| 삭제 | 없음 |

FK [마이그레이션]: `interaction_events → play_sessions` RESTRICT · `npc_turn_requests → play_sessions` CASCADE(→ `npc_turn_response_bodies` CASCADE) ·
`play_sessions.anonymous_session_id / owner_anonymous_session_id → anonymous_sessions` RESTRICT · `guest_sessions → anonymous_sessions` RESTRICT ·
`guest_session_transfers.guest_session_id → guest_sessions` RESTRICT · `beta_events` FK 없음.

## 4. 마지막 플레이 정의 · 산정 단위

### 4-1. 실제 쓰기 경로 [코드]

| 경로(HTTP 연결됨) | `interaction_events` | L1 포함 [제안] |
|---|---|---|
| 회차 생성 `POST /play-sessions` | 없음(`play_sessions.created_at`) | 예 |
| 상호작용 — input(오답 포함) · inspect · navigate · combine · select · complete | 확정마다 1행(`interaction.py:299-312`) | 예 |
| 힌트 `POST …/hints`(해금 · 이미 해금 모두) | 1행(`hint.py:214`) | 예 |
| NPC `npc_turn` — `payload_json.trigger` 가 `player_message` | 1행(`npc_turn_service.py:334`, `_payload` 에 trigger 저장) | 예 |
| NPC `npc_turn` — `trigger = auto` | 1행 | **아니오**(FE 자동 폴링 1분 간격) |
| 같은 `client_event_id` 재전송(재생) | 없음(rollback) | 아니오 |
| 거절된 요청(409 · 404 · 422 · 501) | 없음(rollback · 검증 실패) | **아니오 — 「확정된 쓰기」만** |
| 조회(이어하기 · 단서 · 번들 · 공개 번들) · 게스트 재사용 · 로그인 · 페이지 | 없음 | 아니오 |
| `POST /beta-events` | `beta_events` | 아니오(분석, 범위 분리) |

- HTTP 에 연결되지 않은 이벤트 기록 서비스: `npc_suggestion_events`(머리말 「서비스만 · HTTP 미연결」), `npc.process_npc_request` — 지금 운영에서 행을 만들지 않는다 [코드].

### 4-2. L1 (권장 · GUEST-D1)

「**처리가 확정된 플레이어 시작 쓰기**」의 최신 시각 = 회차 생성 · 상호작용(모든 action) · 힌트 요청 · NPC `player_message`. 조회 · 자동 요청 · 재생 · 거절 요청은 포함하지 않는다.

### 4-3. 산정 단위 — 게스트 전체 vs 회차별

| 기준 | 내용 | 문제 |
|---|---|---|
| 게스트 전체(초안) | 게스트의 모든 회차 중 최신 L1 이 30일 지나야 게스트 전체 파기 | 회차 1(0일차 마지막 플레이) · 회차 2(13일차)인 게스트는 회차 1 이 **43일째** 지워진다 — 오래된 회차의 보유가 늘어난다. 상한은 게스트 수명 14일(만료 뒤 새 쓰기 불가) |
| **회차별 + 게스트 식별자 후행(권장)** | 회차는 자기 `last_played_at` 기준 30일에 이벤트와 함께 파기. 게스트 · 익명 식별자는 **남은 회차 · 참조가 없고** 게스트 전체 최신 L1(회차 없으면 발급 시각) 30일이 지났을 때 | 회차 데이터는 정확히 30일. 식별자는 마지막 회차와 같은 시점 |

- 회차별 파기 때도 그 게스트는 반드시 만료 상태다: 회차의 마지막 L1 ≥ 게스트 발급 시각이고 발급 + 14일 < 30일 [코드 · 산술].

## 5. 스키마 및 백필

### 5-1. 활동 시각 저장 [제안 — 초안과 같음]

- `play_sessions.last_played_at DATETIME(6) NULL` + 색인 `(owner_anonymous_session_id, last_played_at)`. 상호작용 · 힌트 확정 트랜잭션은 이미 그 회차 행을 `FOR UPDATE` 로 잡고 있어 추가 잠금 없음(`interaction.py:343-352` · `hint.py:131`). **정정(12/02)**: `npc_turn_service.py:318` 의 `FOR UPDATE` 는 **auto 턴에만** 있고 `player_message` 턴은 회차 행을 잠그지 않는다(이벤트 INSERT 의 FK 공유 잠금뿐) — 구현은 §5-4. 회차 생성은 `last_played_at = created_at`.
- **백필은 자동 배포 마이그레이션에 넣지 않는다**(main 병합 = 운영 자동 마이그레이션).

### 5-2. 기존 쓰기 흔적으로 L1 을 복원할 수 있는가 [코드 확인]

- `interaction_events` 는 삭제 경로가 없어 **확정된 요청의 전체 이력**이 남아 있다(탈퇴는 회원 회차의 입력 값만 null — 행은 남김). 게스트 회차는 탈퇴 대상이 아니다.
- HTTP 로 연결된 쓰기 경로는 모두 이벤트 1행을 남기고, `npc_turn` 은 `payload_json.trigger` 로 auto 를 구분할 수 있다.
- 따라서 백필 값 = GREATEST(`created_at`, 그 회차 이벤트 중 `npc_turn`·auto 를 뺀 `created_at` 최댓값) 은 §4-2 정의의 **마지막 확정 쓰기와 같다** [코드 근거 · MySQL 재현 전].

| 백필 값이 실제보다 앞설 수 있는 경우 | 판단 |
|---|---|
| 거절된 요청 · 조회만 한 날 | 정의 밖(§4-2) — 정의 안에서는 앞서지 않는다. **정의 자체를 PM 이 승인해야 한다(GUEST-D1)** |
| `created_at` 은 앱 시계(커밋 직전) | 커밋까지 ms 차이 — 무시할 수준 |
| `payload_json.trigger` 가 없는 옛 `npc_turn` 행 | **운영 0건(12/01 조회)**. 구현은 있으면 player 로 보고 포함(늦어지는 쪽, 보수적) 유지 |
| HTTP 미연결 서비스가 과거 운영에서 쓴 행 | **운영 0건(12/01 조회)** — 구현은 포함(보수적) 유지 |
| 운영 DB 를 직접 고친 이력 · 내부 스크립트 쓰기 | 저장소로 확인 불가 |

- **NULL 보호만으로 모든 조기 삭제가 사라지지 않는다**: NULL 보호는 「백필 전」만 막는다. 백필 값 자체의 정확성(위 표)과 정의 승인이 함께 필요하다.

### 5-3. 신뢰할 수 있는 행 · 판단할 수 없는 행

| 분류 | 행 | 처리 |
|---|---|---|
| 신뢰 | 게스트 소유 회차(`owner_user_id IS NULL AND owner_anonymous_session_id IS NOT NULL`) — 생성 시각 + 이벤트 | 백필(A) → 30일 정기 파기 |
| 신뢰 | 회차 없는 게스트(발급만) — `guest_sessions.created_at` | GUEST-D3 |
| **판단 불가** | 소유자 두 열이 모두 NULL 인 레거시 회차(11/06 소유권 도입 전) — **게스트 · 회원 플레이가 섞여 있어 누구 것인지 모른다** | 정기 파기 제외 → 12/31(C) — **GUEST-D13 PM 승인**. 12/01 운영 조회 0건이지만 **보호 정책은 그대로 유지**한다(구현 · 시험에서 두 소유자 NULL 회차는 고르지 않는다) |
| 판단 불가 | 게스트 행 없는 옛 익명 세션(24시간 발급 시절) | 레거시 회차 처리와 함께 |

### 5-4. 구현(STEP 20-2C-3A, 12/02) — 활동 시각 기록까지

| 항목 | 구현 |
|---|---|
| 마이그레이션 | `4efc37c15f8c`(← `b7e4c2a9d1f3`, 단일 head). `last_played_at DATETIME(6) NULL`(기본값 없음, ALGORITHM 강제 안 함 → 8.0.29+ 기본 INSTANT, 상한이면 재구성) + 색인 `ix_play_sessions_owner_anon_last_played(owner_anonymous_session_id, last_played_at)` 을 `ALGORITHM=INPLACE, LOCK=NONE` 으로(온라인 불가면 잠그지 않고 실패). **기존 행 NULL 그대로 — 추정값 UPDATE 없음.** downgrade 는 색인 · 열 삭제. 기존 단일 열 색인은 유지 |
| 기록 함수 | `app/services/play_activity.py` — 잠근 행용 `touch_locked_play_session`(ORM, 이전 값보다 늦을 때만) · 잠그지 않은 경로용 `touch_play_session`(조건부 UPDATE `last_played_at IS NULL OR last_played_at < :now`). 값 = 그 쓰기의 이벤트 `created_at`(백필 정의와 같음) |
| 갱신 경로 | 회차 생성 `create_play_session`(= `created_at`, 회원 · 게스트 모두) · 상호작용 `process_interaction`(모든 action, 오답 · `already_completed` · 상태 변화 없음 포함 — 이벤트가 남는 확정 요청) · 힌트 `unlock_hint`(새 해금 · `already_unlocked` 다시 보기 — 둘 다 확정 이벤트) · NPC `player_message`(`_process_npc_turn_once`, 이벤트 INSERT 직전) |
| 미갱신 | NPC auto · 같은 `client_event_id` 재전송(세 경로 모두 rollback 후 반환) · 회차 조회 · 단서 · 세션/케이스 번들 · 게스트 발급/재사용 · 승계(소유자 UPDATE 에 이 열 없음) · `beta_events` · 거절 요청(검증 · 409 · 404 · 422 — 기록 전에 예외) · HTTP 미연결 서비스(`npc.process_npc_request` · `npc_suggestion_events.record_suggestion_event`, 호출하는 라우터 없음 — 바꾸지 않음) |
| 트랜잭션 | 모두 그 쓰기의 기존 트랜잭션 · 기존 commit 하나. 추가 commit 없음. 이벤트 저장이 실패하면 시각도 rollback(격리 시험으로 확인) |
| 잠금 | 상호작용 · 힌트: 기존 회차 `FOR UPDATE`(populate_existing) 안에서 ORM 으로 — 새 잠금 없음. **NPC player_message: 기존에는 회차 행을 잠그지 않았다**(§5-1 정정) → 조건부 UPDATE 가 회차 행을 배타 잠금한다. 위치는 승인 · 게시 공유 잠금 다음 · 이벤트 INSERT 전 — auto 턴과 같은 「승인 · 게시 → 세션」 순서, FK 공유 잠금 → 배타 승격 교착을 피한다. 소유권 검사 · 기존 잠금 순서는 바꾸지 않았다 |
| 역행 방지 | 잠근 행은 잠금 읽기 값과 비교, 조건부 UPDATE 는 현재 읽기(잠금)로 판정 — 시각을 먼저 잡고 잠금을 기다린 요청이 더 늦은 값을 덮지 않는다(격리 시험: 두 경로 모두) |
| 알려진 기존 문제 | 같은 회차에 `player_message` 턴을 **동시에** 여럿 보내면 1단계 재전송 조회(`FOR UPDATE` 간격 잠금) 때문에 교착 → 3회 재시도를 다 쓰면 실패한다. **기록 전에도 생긴다**(12/02 격리 측정 1회 60턴: 기록 전 10 · 기록 후 6 실패 — **단일 비교라 개선 · 악화를 판정하지 않는다**). FE 는 한 번에 한 턴만 보낸다. 이번 범위에서 고치지 않는다 — 최종 통합 검증의 후속 항목(§ 미확인) |
| 이번 범위 밖 | 게스트 삭제 · 온보딩 삭제 · 타이머 · 탈퇴 경합(STEP 22) — 백필은 §5-5(STEP 20-2C-3B) |

### 5-5. 백필 CLI(STEP 20-2C-3B, 12/02) — `scripts.backfill_last_played_at`

| 항목 | 구현 |
|---|---|
| 실행 | `python -m scripts.backfill_last_played_at`(dry-run 기본, 읽기 전용 트랜잭션) · `--execute --confirm <DB 이름>` · `--batch-size`(기본 **500**, 1~5000). 시각 · 작업 선택 옵션 없음, 줄임 옵션 거부. 대상 DB 는 앱 설정(`DB_*`) |
| 가드레일(정기 파기 CLI 재사용 — `scripts.purge_retention_data` 를 바꾸지 않고 가져다 씀) | 설정 DB 이름 = 실제 접속 DB = `--confirm` · 기준 시각 = 두 시계 중 이른 쪽 · 시계 차 5분 초과 거부 · **같은 이름의 `GET_LOCK`**(정기 파기와 상호 배제) · 잠금 연결 ID 확인 · 배치 시도마다 `lock_check` · 유실 시 남은 배치 중단 · 해제 실패 처리 · `[LOCK]` · `[CLEANUP]` 줄 · 종료 코드 0/2/3/4 |
| 값 | GUEST-D2: `GREATEST(created_at, 그 회차 이벤트 중 NPC auto 를 뺀 created_at 최댓값)` — 3A 앱 기록과 같은 정의(격리 시험: 실제 API 로 만든 회차의 앱 값을 지우고 백필하면 **같은 값**). `updated_at` 은 쓰지 않는다 |
| 보수적 포함(§5-2 승인 · 운영 0건) | trigger 없음 · 알 수 없는 `npc_turn` = 플레이어로 포함, HTTP 연결 경로 밖 이벤트 유형 = 포함. 각각 `conservative_*` 로 센다 |
| 대상 · 제외 | `last_played_at IS NULL` · 레거시 아님(GUEST-D13 — NULL 유지) · 회원 · 승계 · 게스트 같은 정의. 근거 시각이 기준 시각 뒤(시계 이상)면 NULL 유지. 값이 있는 회차는 대상 아님(재실행 0건). 백필 대상(시각 복원)과 파기 대상(순수 게스트 · 30일)은 별개 |
| 동시성 | 배치마다 ① 키를 잠금 없이 고름 ② 값은 **잠금 없는 일반 SELECT** 로 계산 ③ **`play_sessions` 행만** 바꾸는 조건부 UPDATE(`IS NULL` · 레거시 아님을 현재 읽기로 재판정) ④ commit 뒤 분류 · 앞으로만 보정. 3A 앱은 플레이어 이벤트와 시각을 같은 트랜잭션에서 commit 하므로 ① 뒤 활동은 ③ 에서 빠지고(commit 전이면 행 잠금 대기 뒤 재판정) 스냅숏 값으로 덮지 않는다. 1205 · 1213 은 같은 키로 최대 3번 |
| 설계 변경 사유(시험에서 발견) | 처음엔 값을 UPDATE 안의 서브쿼리로 계산했으나, REPEATABLE-READ 의 DML 서브쿼리가 이벤트 색인에 공유 next-key 잠금을 걸어 **앱 상호작용의 이벤트 INSERT 와 교착 → 사용자 요청 실패**를 격리 시험에서 재현(3/3) → 이벤트 표를 DML 에서 읽지 않게 바꿨다. 지금 백필 배치는 회차 행 기본 키 잠금만 쥔다 |
| 옛 앱 버전 대비 | 배포 중 활동 시각을 쓰지 않는 옛 인스턴스가 이벤트만 남기면 ④ 가 더 늦은 플레이어 이벤트를 찾아 `last_played_at < 새 값` 일 때만 고친다(`corrected_after_update`). **운영 실행은 모든 앱 인스턴스가 3A 로 바뀐 뒤**(배포 완료 확인 후) |
| 출력 | 건수만: dry-run `reviewed · already_set · legacy_protected · kept_null_future · restorable · basis_created_at · basis_event · owner_guest · owner_member · conservative_* · auto_turn_after_value`, execute 는 그 예상값(`expected_*`)과 실제 `updated · batches · reviewed_keys · kept_null · set_concurrently · deleted_concurrently · corrected_after_update · error · reason · retries`. 회차 · 회원 · 익명 id · 시각 값 · payload 없음(시험으로 확인) |
| 시험(격리 3308) | 단위 14 · MySQL 17(3회 반복 통과): dry-run 무변경 · 쓰기/잠금 문장 없음, 근거별 복원, auto 제외, trigger 누락 · 미연결 유형 포함, 힌트 다시 보기 · 상태 변화 없음 포함, 근거 이상 NULL 유지, 기존 값 보존, 선택 뒤 앱 기록 · commit 전 앱 잠금(대기 후 건너뜀), 삭제 · 승계 · 레거시 전환, 배치 경계 5종, 배치 오류 롤백 · 1213 재시도, 같은 잠금 중복 실행(3) · 배치 사이 잠금 유실(4), DB 확인 · 시계 차 실패(2), 앱과 동시 실행(5회) · 옛 앱 이벤트 보정, 앱 값 재현 |

## 6. 소유권 보호 조건 (회차별 기준으로 갱신)

| 경우 | 판정 [코드 열] | 처리 |
|---|---|---|
| 순수 게스트 회차 | `owner_user_id IS NULL AND owner_anonymous_session_id IS NOT NULL` | 자기 `last_played_at` 기준 30일 |
| 승계 · 회원 회차 | `owner_user_id IS NOT NULL` | 보호 |
| 회원 회차가 참조하는 익명 세션 | `EXISTS play_sessions WHERE anonymous_session_id = :anon AND owner_user_id IS NOT NULL` | 익명 행 보존 |
| 승계 기록 있는 게스트 | `EXISTS guest_session_transfers WHERE guest_session_id = :guest` | 게스트 행 보존(GUEST-D6) |
| 여러 회차 게스트 | 회차별로 판정 | 오래된 회차만 먼저 파기, 식별자는 마지막에 |
| 레거시(두 소유자 NULL) | — | 제외(GUEST-D13) |
| `last_played_at` NULL | — | 제외(백필 전 보호) |
| 만료 · 참조 남은 세션 | RESTRICT 참조 | 참조가 사라질 때까지 식별자 보존 |

- `:cutoff = 기준 시각 − 30일`(기준 = 이 PC · DB 시계 중 이른 쪽, 기존 CLI 와 같음). 경계 `<=`(GUEST-D4, BE 결정).

## 7. 테이블별 범위 · 분석 기록

| 테이블 | 30일 정기 파기 | 보호 | 12/31 종료 파기로 | 결정 |
|---|---|---|---|---|
| `play_sessions` | 순수 게스트 회차 | 회원 · 승계 | 레거시 | GUEST-D13 |
| `interaction_events` | 파기 회차의 이벤트 | 회원 회차 | — | **GUEST-D5** |
| `npc_turn_*` | CASCADE | — | — | — |
| `guest_sessions` · `anonymous_sessions` | 참조 · 승계 없는 것 | 참조 · 승계 | 승계 게스트 | GUEST-D6 |
| `guest_session_transfers` | 대상 아님 | 회원 기록 | 예 | GUEST-D6 |
| `beta_events` | 대상 아님(PM 승인) | — | 예 | — |

### `interaction_events` 를 회차와 함께 파기할 때 (GUEST-D5)

- 근거: FK RESTRICT 라 회차를 지우면서 이벤트만 남길 수 없다 — 남기려면 회차 · 익명 행도 남아 30일 파기가 식별자 일부만 지운다. 처리방침 ④-2(진행 정보 30일)와 ④-3(상호작용 이벤트 12/31)이 같은 행에 겹친다.
- 영향 [코드]:
  - 관리자 **게임 통계**(`stats_game`)는 `beta_events` 를 쓴다 → 영향 없음(`admin.py:1217-1242`).
  - 관리자 **접속 통계 · DAU · 게스트 수**는 `play_sessions` 를 센다(`admin.py:576-640` · `:977`) → 과거 기간 게스트 수치가 줄어든다.
  - 베타 퍼즐 통계 초안(PR #117, draft)은 P07 해결을 서버 `complete` 이벤트(`interaction_events`)로 본다 → **첫 정기 파기 전에 집계를 끝내야** 게스트분이 들어간다.
- **PM 승인(12/02)**: 회차와 함께 30일 파기 · 게스트 접속 통계 과거 수치 감소 수용 · **첫 파기 전 통계 집계 선행**(§13 0단계 · §17).

## 8. 삭제 순서 및 트랜잭션 [제안]

작업 `guest_play_purge`. 배치 = **회차 N개**(같은 게스트 회차를 묶어 고른다) = 트랜잭션 하나.

```text
(트랜잭션 밖) 후보 회차 선정 — 잠금 없이 §6 조건, 게스트(익명 id) 순 정렬 · LIMIT
BEGIN
 1. guest_sessions FOR UPDATE WHERE anonymous_session_id IN (:후보 익명 id)   ← 승계와 같은 첫 잠금
 2. play_sessions  FOR UPDATE WHERE id IN (:후보) AND owner_user_id IS NULL
                                AND owner_anonymous_session_id IS NOT NULL
                                AND last_played_at IS NOT NULL AND last_played_at <= :cutoff  ← 잠금 읽기로 재확인
 3. DELETE interaction_events WHERE play_session_id IN (:확정 회차)
 4. DELETE play_sessions WHERE id IN (:확정 회차) AND (2 와 같은 조건)             ← NPC 표 CASCADE
 5. 식별자 정리(이 배치에서 회차를 지운 게스트별): 남은 회차 없음(두 열 모두) · 승계 기록 없음이면
      DELETE guest_sessions … AND NOT EXISTS(transfers)
      DELETE anonymous_sessions … AND NOT EXISTS(play_sessions 두 열) AND NOT EXISTS(guest_sessions)
COMMIT  (오류면 배치 전체 ROLLBACK)
```

- **식별자 판정 근거(최종 검토에서 정정)**: 회차는 `last_played_at` 순서로 기준을 넘으므로, 게스트의 **마지막으로 지워지는 회차가 그 게스트의 최신 L1 을 가진다**. 그 회차가 지워진다는 것은 최신 L1 ≤ `:cutoff` 라는 뜻이라, 같은 트랜잭션에서 남은 회차가 없으면 식별자도 바로 지운다 — 회차 데이터와 식별자가 같은 시점(마지막 플레이 + 30일)에 사라진다. 초안의 「발급 + 14일(만료) ≤ `:cutoff`」 판정은 식별자를 최대 14일 더 남겨 폐기했다.
- **회차가 처음부터 없는 게스트**(발급만, GUEST-D3)와 **회차는 모두 지워졌지만 식별자가 남은 게스트**(이전 실행에서 참조 · 승계 때문에 남았다가 참조가 사라진 경우 등)는 별도 정리 단계에서 「발급 시각 + 14일(만료) ≤ `:cutoff`」 로 지운다. 뒤의 경우 마지막 L1 은 이미 지난 실행의 기준 이전이므로 일찍 지우지 않는다.
- 보호로 남은 식별자 수는 `kept_*` 로 따로 센다(오류 아님).

### 8-1. 구현(STEP 20-2C-3C, 12/02) — `guest_play_purge`(`app/services/guest_play_purge.py`)

| 항목 | 구현 |
|---|---|
| 등록 | `data_retention.TASKS` 일곱째(기존 6종 뒤 · 순서 불변). 운영 timer 의 `--tasks` 는 바꾸지 않았다 — 넣기 전에는 스케줄로 돌지 않는다. 기본 dry-run · `--execute --confirm` · 배치 기본 500 · 시각 확인 · 실행 잠금(같은 이름, 백필과 상호 배제) · 잠금 유실 시 남은 배치 · 작업 중단(`NOT_RUN`) · 종료 코드 그대로 |
| 회차 조건 | 순수 게스트(`owner_user_id IS NULL AND owner_anonymous_session_id IS NOT NULL`) · `last_played_at IS NOT NULL` · `last_played_at <= now − 30일`(GUEST-D4 `<=`, 정확히 30일 포함) · 그 게스트가 유효(폐기 안 됨 · 만료 전)하지 않음. `updated_at` · `created_at` 은 쓰지 않는다 |
| 제외 | NULL(백필 전) · 레거시(GUEST-D13) · 회원 · 승계 회차 · 같은 게스트의 최근 회차(회차별 판정) · 유효 게스트의 회차 |
| 실제 FK(격리 MySQL `information_schema` 확인) | `interaction_events → play_sessions` NO ACTION(= InnoDB RESTRICT) · `npc_turn_requests → play_sessions` CASCADE · `npc_turn_response_bodies → npc_turn_requests` CASCADE(두 열) · `play_sessions.anonymous_session_id / owner_anonymous_session_id → anonymous_sessions` NO ACTION · `guest_sessions → anonymous_sessions` NO ACTION · `guest_session_transfers → guest_sessions` NO ACTION. 그 밖에 이 표들을 가리키는 FK 없음 · 트리거 없음. `beta_events.guest_session_id` 는 FK 없는 값(남는다) |
| 삭제 순서(배치 = 트랜잭션 하나) | 후보 선정(게스트 순 · 잠금 없음) → 게스트 `FOR UPDATE` → 회차 `FOR UPDATE` + 조건 재판정 → NPC 요청 · 본문 수 세기 → `interaction_events` 삭제 → 회차 삭제(기본 키, 확정 수와 다르면 rollback) → 식별자 → 자리가 남으면 회차 없는 게스트(GUEST-D3). 오류면 배치 전체 rollback(CASCADE 포함), 1205 · 1213 은 재시도 |
| 식별자 조건 | 게스트 행: 그 익명 세션을 가리키는 회차가 두 열 모두 0(현재 읽기 `FOR SHARE`, 값 하나 · 열마다 색인) · 승계 기록 없음 · 만료. 익명 행: 이번에 그 게스트 행을 모두 지웠고 · 회차 참조 없음 · 만료. 남긴 것은 `kept_*`(배치마다 셈). 회차 없는 게스트: 발급 + 44일 ≤ now · 만료 + 30일 ≤ now · 승계 기록 · 회차 참조 없음 |
| 잠금 순서 대조 | 승계(게스트 FOR UPDATE → 회차 UPDATE)와 같은 「게스트 → 회차」. 신규 회차(게스트 FOR SHARE → INSERT) · 회원 회차의 익명 세션 사용은 유효 게스트만 — 대상은 만료 게스트이고 이 트랜잭션이 배타 잠금. 상호작용 · 힌트(회차 FOR UPDATE → 이벤트) · NPC player(이벤트 간격 → 회차 배타)와는 대상 회차가 겹치지 않는다(만료 게스트 회차는 인증을 통과하지 못함) — 겹쳐도 파기가 회차 잠금을 기다린 뒤 재판정한다. 탈퇴(요청 게스트 → 회원 → 회원 회차 FOR SHARE → 회원 이벤트)와는 잠그는 행이 다르다. **DML 안에 다른 표 서브쿼리를 두지 않는다**(3B 에서 재현한 공유 next-key 잠금 교착 방지) |
| 출력 | 기존 6종 줄 형식 그대로. 이 작업만 dry-run 에 `expected_<표>=` · `expected_protected_*=`, 결과에 `<표>=` · `kept_*=` 를 덧붙인다. 식별자 · 시각 · 이메일 없음. 식별자만 지운 배치가 확정된 뒤 실패하면 `PARTIAL` |
| 시험(격리 3308) | 단위 7 · MySQL 21(2회 반복): 실제 FK 목록, 경계 직전 · 정확히 · 지남, NULL · 레거시 · 회원 · 승계 · 최근 회차 · 유효 게스트 보호, 마지막 회차 뒤 식별자 정리 · 회원 참조 익명 보호 · 44일 경계 · 승계 기록 게스트 보호, 보호만 있을 때 0, 베타 기록 · 승계 기록 유지, 표별 예상 = 실제, 재실행 0, 배치 경계 5종, 중간 실패 전체 rollback(CASCADE 포함) · 1213 재시도, 선정 뒤 활동 · 승계 · 새 회차 · 회원 참조 · auto 이벤트, 앱이 회차 행을 잡은 동안 대기 뒤 재판정, 실제 API 요청과 동시 실행, 회원 탈퇴와 동시 실행(3회), 백필 · 파기 상호 배제, 잠금 유실 뒤 후속 배치 없음, CLI dry-run 무변경 · execute 가드 · 개인정보 출력 없음 |

## 9. 잠금 · 경합

### 9-1. 잠금 순서 대조 [코드]

| 주체 | 순서 |
|---|---|
| 승계 `guest_session._transfer` | 게스트 `FOR UPDATE` → 회차 UPDATE(소유자 조건) → 승계 기록 INSERT(FK 로 회원 행 공유) |
| 회차 생성(게스트) | 게스트 `FOR SHARE` → 회차 INSERT |
| 탈퇴 | 게스트(요청 쿠키) → 회원 행 → 인증 수단 → 회원 회차 `FOR SHARE` → 이벤트 |
| 상호작용 · 힌트 · NPC | 회차 `FOR UPDATE` → 이벤트 |
| **파기** | 게스트 `FOR UPDATE` → 회차 `FOR UPDATE` → 이벤트 · 회차 · 게스트 · 익명 DELETE |

- 승계와 같은 「게스트 → 회차」 순서. 파기 대상 게스트는 만료라 승계 · 생성이 오지 않는다. 회원 회차는 파기가 잠그지 않는다(조건상 제외).

### 9-2. 트랜잭션 안 재확인

- 2 · 4 단계가 소유자 · 활동 조건을, 5 단계가 참조 · 승계 조건을 **잠금 읽기 · 문장 조건**으로 다시 본다. 선정 뒤 승계 · 활동이 생기면 그 회차 · 게스트는 빠진다.

### 9-3. 「만료 게스트는 쓸 수 없다」 점검 — 초안 §9-1 그대로(모든 쓰기 경로가 유효 게스트 쿠키 필요, 만료 직전 인증된 요청은 활동 갱신 → 2단계 재확인).

### 9-4. 백필 · 정기 파기 상호 배제 (BE 결정)

- 백필 CLI 는 **정기 파기 CLI 와 같은 `GET_LOCK` 이름**을 잡는다 — 둘 중 늦게 온 쪽은 종료 코드 3(겹침, 바꾸지 않음). 배치마다 `lock_check`(#225 계약 그대로).
- 백필 UPDATE 는 `WHERE last_played_at IS NULL` 조건부 → 그 사이 앱이 활동을 기록한 회차는 덮지 않는다. 재실행 시 0건.
- 정기 파기는 `last_played_at IS NULL` 회차를 고르지 않으므로, 백필이 중간에 멈춰도 미백필 회차는 보호된다.

### 9-5. GET_LOCK · #225

- 신규 작업도 배치 시도마다 `lock_check`, 유실 시 남은 배치 · 작업 중단 · 결과 보존 · 종료 코드 4. 잔여 한 배치 위험(D5 승인)은 그대로 — 한 배치가 다표 삭제라 기존보다 크다는 점을 운영 문서에 적는다.

## 10. 소셜 온보딩 파기

| 항목 | 내용 |
|---|---|
| PM 승인 기준 | **`expires_at` 후 1일** |
| 기존 조건 [코드 `social_onboarding_cleanup.py:40-48`] | `expires_at < 기준 − 1일` **또는** (`consumed_at IS NOT NULL` 그리고 `consumed_at < 기준 − 1일`) — 발급 때 부수 삭제(`social_onboarding.py:83-92`)와 같다 |
| 차이 | 소비된 행은 `consumed_at`(≤ `expires_at`, 유효 10분 안에 소비)으로 **최대 10분 먼저** 지워진다. 경계도 `<`. → **PM 기준과 같지 않다** |
| 권장(BE) | 신규 정기 작업 `social_onboarding_purge` 는 **`expires_at <= 기준 − 1일` 단독 조건**(소비 · 미소비 모두). 「후 1일」의 정확히 1일 순간 포함 |
| 기존 부수 삭제 경로 | 그대로 둔다(코드 변경 없음). 차이는 소비 행이 최대 10분 · 경계 1µs 먼저 지워지는 것뿐 — 보유를 늘리지 않는다. 같은 조건으로 맞출지는 구현 때 BE 판단(정책 영향 없음) |
| 실제 삭제 시점 | 매일 04:10 실행 → 만료 후 1일 ~ 2일 사이 |
| 경합 | 가입 완료는 미만료 행만 잠그고 쓴다 — 대상(만료 1일 뒤)과 겹치지 않음. 문장 조건 재확인 |
| 색인 · 출력 | `ix_social_onboarding_pendings_expires_at` 있음. 기본 키만 고르고 이메일 · subject 미조회 |

### 10-1. 구현(STEP 20-2C-3D, 12/02) — `social_onboarding_purge`

| 항목 | 구현 |
|---|---|
| 조건 | `social_onboarding_pendings.expires_at <= now − 1일`(정확히 1일 포함) — 소비 여부와 관계없이 같은 기준(PM 승인). 보존 상수 `data_retention.SOCIAL_ONBOARDING_PENDING_RETENTION`(온보딩 서비스 상수를 가져다 쓰지 않음) |
| 실제 스키마 | FK 없음(가리키는 것도 · 가리켜지는 것도) · 색인 `expires_at` · `consumed_at` · 유일 `token_hash`. 다른 표로 번지지 않는다 |
| 실행 | 인증 3종과 같은 러너 — 기본 키만 잠금 없이 고르고, `DELETE … WHERE id IN (…) AND 조건` 이 그 자리에서 다시 판정(기본 키 잠금만). 배치 = 트랜잭션 하나 · 기본 500 · 1205 · 1213 재시도(`RETRYING_TASKS`) · 다른 오류는 그 배치만 rollback · 재실행 0건. 이메일 · subject · 토큰 해시 미조회 · 미출력, 결과 줄은 기존 단일 표 작업과 같은 형식(표별 건수 없음) |
| 기존 부수 정리와의 관계 | `issue_pending`(새 토큰 발급 때) · 별도 CLI `scripts.cleanup_social_onboarding_pendings` 의 조건(`expires_at < 기준 − 1일` **또는** `consumed_at < 기준 − 1일`)은 **바꾸지 않았다**. 차이: 정확히 1일(신규만 지움) · 소비가 먼저 1일을 넘긴 행(부수 정리만 먼저 지움, 최대 10분). 어느 쪽이 먼저 지워도 다른 쪽은 0건 — 보유를 늘리지 않는다 |
| 경합 | 가입 완료 · 기존 연결은 만료 전 행만 `FOR UPDATE`(→ 대상과 겹치지 않음, 시험: 잠근 채로 파기 · 부수 정리 모두 기다리지 않고 끝남). 탈퇴는 그 회원의 provider · subject 행만 지운다(겹쳐도 두 번 지우지 않음). 발급 때 부수 정리 DELETE 는 OR 조건이라 표를 훑어 진행 중 가입이 잡은 행을 기다릴 수 있다 — **기존 동작**(파기와 무관), 3E 확인 항목 |
| 시험(격리 3308) | 단위 5 · MySQL 10: 유효 · 만료 직후 · 1일 직전 · 정확히 1일 · 지남 · 소비/미소비 같은 기준 · 기존 조건과의 차이(대상 집합), 배치 경계 4종, 다른 표 · 회원 데이터 불변 · 쓰기 문장이 이 표뿐 · 개인정보 열 미조회, 배치 DELETE 실패 rollback · 1213 재시도, 가입 진행 · 기존 정리 · 새 토큰 발급과 동시 실행(3회), CLI dry-run 무변경 · execute 가드 · 출력에 이메일/subject/토큰 해시 없음 · 재실행 0 · 실행 잠금 중복(3) · 잠금 유실(4) |

## 11. 기존 CLI 확장 [제안 — 초안 §11 유지]

**등록된 작업 8종(순서 = `data_retention.TASKS`, 12/02 확정)**: ① `inquiry_ip` ② `audit_log_purge` ③ `inquiry_purge` ④ `login_throttle_purge`
⑤ `password_reset_code_purge` ⑥ `password_reset_verify_throttle_purge` ⑦ `guest_play_purge`(3C) ⑧ `social_onboarding_purge`(3D).
①~⑥ 의 이름 · 순서 · 결과 줄은 그대로다. 운영 timer 의 `--tasks` 는 바꾸지 않았다(①②③ + 운영 반영된 것만).

- `TASKS` 뒤에 `guest_play_purge` · `social_onboarding_purge` 덧붙임(기존 6종 불변), 운영 `--tasks` 고정 유지, 다표 작업은 한 줄에 표별 건수(`play_sessions` · `events` · `guest_sessions` · `anonymous_sessions` · `kept_*`), 1205 · 1213 재시도 최대 3번, `[LOCK]` · `[CLEANUP]` · 종료 코드 그대로, id · 이메일 미출력.
- 백필 CLI `scripts.backfill_last_played_at` — **구현(§5-5)**: dry-run 기본 · `--execute --confirm <DB>` · 같은 실행 잠금 · 회차 PK 배치(기본 500).

## 12. 운영 규모 조회 (PM · 읽기 전용 · 12/01 실행 완료 → 결과 §12-1)

> **PM 전달용 SQL 전문: `backend/docs/guest_retention_ops_queries_v0.1.sql`**(STEP 20-2C-2B, 12/01). 아래 표의 항목을 A(환경) · B(표 크기, 메타데이터) · C(가벼운 집계) · D(행동 기록, 무거움) · E(예상 파기 후보, 무거움 · 백필 전 추정)로 나누고 실행 순서 · 중단 기준을 담았다. 아래 표는 요청 범위의 요약이다.

RSA §12 초안 중 **최소 4개**만 요청한다(조건: `SET SESSION TRANSACTION READ ONLY; START TRANSACTION READ ONLY; … ROLLBACK;`, 문장마다 `MAX_EXECUTION_TIME(60000)`, 건수 · 시각만).

| # | 내용 | 쓰임 |
|---|---|---|
| 1 | RSA Q1 — 회차 소유 구분(member · guest · legacy)별 건수 · 최초 생성 · 최근 갱신 | 대상 규모 · 레거시 규모(GUEST-D13) |
| 2 | RSA Q2 — 소유 구분별 `interaction_events` 건수 | 백필 · 첫 파기 트랜잭션 크기 |
| 3 | RSA Q3 — 게스트 세션 상태(유효 · 만료 · 폐기 · 승계 · 만료 30일 경과 미승계) | 식별자 정리 규모 |
| 4 | RSA Q8 — 온보딩 대기 행 상태별 건수 · 정리 대상(1일) | 첫 실행 규모 |
| + | `SELECT VERSION();` · `information_schema.TABLES` 의 `play_sessions` · `interaction_events` 추정 행 수 | 마이그레이션 계획 |

- RSA Q4(회차별 마지막 쓰기 분포)는 이벤트 표를 전부 묶어 무겁다 — 1 · 2 결과를 본 뒤 필요할 때만.
- 추가 확인 1건: `interaction_events` 에 `npc_suggestion_*` · `npc_nudge_given` · `npc_hint_reshown` 유형 행이 있는지(유형별 건수) — §5-2.

### 운영 MySQL 8.4 마이그레이션 고려

- 열 추가: 끝 열 NULL 허용 `ADD COLUMN` 은 8.0.29+ 에서 기본 `ALGORITHM=INSTANT`(메타데이터만). 표당 INSTANT 변경 횟수 상한(행 버전 64)에 닿았는지 확인 필요 — 닿으면 테이블 재구성.
- 색인 추가: `ALGORITHM=INPLACE, LOCK=NONE`(온라인)이지만 시작 · 끝에 **메타데이터 잠금**이 필요하다 — 긴 트랜잭션이 있으면 배포 마이그레이션이 기다린다. 마이그레이션에 명시 옵션을 적고, 배포 시간은 사용자 적은 때로.
- 격리 시험 MySQL 은 8.0.46 — 8.4 동작 차이는 시험으로 보장되지 않는다(AUD-007).
- 백필은 마이그레이션 밖(별도 CLI).

### 12-1. 운영 조회 결과 (PM 12/01 실행 · 읽기 전용 · 12/02 반영)

| 항목 | 결과 | 판단 |
|---|---|---|
| 환경 | MySQL **8.4.11** · REPEATABLE-READ · UTC | 격리 시험(8.0.46)과 판이 다르다 — 마이그레이션 · SQL 동작은 8.4 에서 따로 확인(§ 미확인) |
| 회차 | `play_sessions` **139**(게스트 24 · 회원 115 · **레거시 0**) | 매우 작음. 레거시 0 — **GUEST-D13(승인) 보호 정책은 유지**(0 건이어도 조건을 빼지 않는다) |
| 행동 기록 | `interaction_events` **1,919**(게스트 회차분 56) | 게스트 회차 24 · 이벤트 56 은 **12/01 조회 시점 규모**다 — 첫 실제 파기 건수가 아니다(그 사이 새 게스트 플레이 · 승계로 바뀐다). **실제 삭제 건수는 백필 뒤 dry-run 으로 확정**한다. 규모상 기본 배치(500)로 분할 없이 끝날 것으로 예상 |
| 게스트 식별자 | `guest_sessions` 94 | 식별자 정리 규모 작음 |
| 온보딩 대기 | 1(PM 기준 정리 대상 1) | 첫 실행 1건 |
| 열 · 색인 추가 | 표가 작아 즉시 끝날 것으로 예상 | INSTANT · INPLACE 동작은 8.4 에서 확인되지 않음(메타데이터 잠금 대기 주의는 그대로) |
| 백필 근거 | 백필 대상 139 회차 · `npc_turn` trigger 누락 0 · HTTP 미연결 이벤트 유형 0 | §5-2 의 「확인 필요」 두 줄 해소 → **D2(A 백필) 근거 충분** |
| 보호 대상 | 회원 회차가 참조하는 익명 65 · 공유 0 · 승계 24(회차 있는 승계 3) | §6 보호 조건 그대로. 승계 회차는 회원 소유라 파기되지 않는다 |
| 힌트 | `unlock_hint` 0 | 서버 힌트 지표 불가 — 원인(미사용 · 화면 안 힌트 · 실패 요청)은 통계 SQL S6 로 가른다(§17) |

- **일정 핵심**(12/01 조회 기준): 그 시점 게스트 회차 24건은 전부 11/09~11/13 생성 → 마지막 플레이 + 30일이 **12/09~12/13**. 12/10 타이머 활성화 시 첫 실행에서 일부가 바로 지워진다.
  게스트분을 포함한 통계는 **첫 게스트 파기 전에** 끝나야 한다(§13 0단계 · §17).
- 배치 크기 D7(**정정 12/02**): **기본값 500 유지**(기존 정기 파기 CLI 와 같은 기본값). 첫 실제 삭제 건수 · 배치 수는 백필 뒤 dry-run 출력으로 확정한다.

## 13. 운영 반영 순서 (승인 정책 범위)

0. **(선행 · PM 승인) 첫 파기 전 통계 집계 확인 — 12/02 PM 확인으로 충족**(§1) — 통계 SQL(§17)을 운영 비공개 경로에서 실행 → BE 가 S0 · S1 · S4 · S6 · S7 점검 → 결과 원문을
   PM 지정 비공개 위치에 보관(12/31 까지, 그 뒤 파기) → PM 이 「집계 · 검증 완료」를 확인한다.
   **이 확인 전에는 실제 게스트 DELETE(`guest_play_purge --execute`) 와 타이머 `--tasks` 의 `guest_play_purge` 추가를 하지 않는다.**
   - 허용: 구현 PR 병합(열 · 색인 · 앱 기록), 백필, 두 작업 **dry-run**(읽기만), 온보딩 정리(`social_onboarding_purge`, 게스트 회차와 무관).
   - 금지: 게스트 회차 · 이벤트 · 식별자를 지우는 모든 실행(수동 `--execute` 포함), `guest_play_purge` 타이머 추가.
   - 늦어질 때: 12/09 첫 30일 도달 전에 통계 확인이 안 되면 `guest_play_purge` 추가를 미룬다(그 사이 게스트 회차가 30일을 넘겨 보관되는 기간은 PM 이 수용 여부 결정 — 처리방침 ④-2 와의 차이를 기록).
1. 구현 PR 병합(= 열 · 색인 마이그레이션, 앱이 새 활동부터 기록 — 아래 「운영 DDL 절차」) → 2. **모든 앱 인스턴스 배포 완료 확인 뒤** 백필 dry-run → 실행(PM, §5-5) → 3. 두 작업 dry-run(PM) → 4. 타이머 `--tasks` 에 `social_onboarding_purge` 추가 →
5. **0단계 확인(충족) 뒤, 그리고 1~3 이 모두 끝나고 `guest_play_purge` 운영 dry-run 결과를 PM 이 확인한 뒤** `guest_play_purge` 추가 → 6. 다음 04:10 결과 확인.
   - 실제 실행 전 확인: 전체 앱 인스턴스가 3A 이후 버전 · 백필 `restorable=0`(재실행) · dry-run 의 `expected_*` · `protected_null_last_played=0`(백필 누락 없음)

### 13-1. 운영 DDL 절차(`4efc37c15f8c`, 운영 MySQL 8.4.11 — 격리 8.0.46 시험으로 보장되지 않음)

마이그레이션은 문장 둘이다: ① `ADD COLUMN last_played_at`(기본 INSTANT) ② `ADD INDEX … ALGORITHM=INPLACE, LOCK=NONE`. MySQL DDL 은 트랜잭션이
아니어서 **① 이 성공하고 ② 가 실패할 수 있다**(이때 `alembic_version` 은 오르지 않는다).

| 단계 | 할 일 |
|---|---|
| 배포 전 | 사용자가 적은 시간. `information_schema.INNODB_TRX` 로 오래 열린 트랜잭션이 없는지 본다 |
| 메타데이터 잠금 | ① · ② 모두 시작 · 끝에 표 메타데이터 잠금이 필요하다. 긴 트랜잭션이 있으면 DDL 이 기다리고, **기다리는 동안 그 뒤의 `play_sessions` 조회 · 쓰기도 막힌다**(앱 지연). `lock_wait_timeout` 기본값은 매우 길다 — 배포 담당은 `SHOW PROCESSLIST` 의 `Waiting for table metadata lock` 을 지켜보고, 오래 걸리면 마이그레이션을 중단하고 원인 트랜잭션을 확인한 뒤 다시 한다 |
| ① 성공 · ② 실패 | 재실행하면 ① 이 「열이 이미 있다」로 실패한다. **열 삭제를 무조건 복구 방법으로 쓰지 않는다** — 먼저 상태를 확인하고 PM · BE 가 정한다(12/02 보완). 확인: ⓐ `alembic current`(= `b7e4c2a9d1f3` 인지) ⓑ `SHOW COLUMNS FROM play_sessions LIKE 'last_played_at'` ⓒ `SHOW INDEX FROM play_sessions WHERE Key_name = 'ix_play_sessions_owner_anon_last_played'` ⓓ **새 앱이 배포됐는지**(배포 기록 · 인스턴스 버전) ⓔ **실제 기록 여부** `SELECT COUNT(*) FROM play_sessions WHERE last_played_at IS NOT NULL`(값은 내지 않는다) |
| 새 앱 미배포 · 기록 0 | 열에 값이 없다 — 선택지 둘: (가) 원인(긴 트랜잭션 · 온라인 DDL 불가)을 없앤 뒤 **같은 색인 DDL 만** 수동 실행 → ⓒ 확인 → `alembic check` 통과 확인 뒤 BE 검토로 버전 기록(README 의 「stamp 로 버전만 올리지 않는다」 예외 — 스키마가 revision 과 정확히 같을 때만, PM 승인), (나) 열을 지우고 마이그레이션 재실행(값이 없으므로 잃는 것 없음). 기본은 (가) |
| 새 앱 배포됨 · 기록 있음 | **열을 지우지 않는다**(앱이 쓰는 열 · 기록된 활동 시각을 잃고 앱 쓰기가 실패한다). (가) 만 — 색인 수동 생성 → `alembic check` → 버전 기록(PM 승인). 색인이 없는 동안에도 앱 기록은 정상이고 백필 · 파기는 표 훑기로 느려질 뿐이다 — 색인 복구 전에는 백필 · 파기를 실행하지 않는다 |
| ② 의 `LOCK=NONE` 거절 | 온라인 색인을 만들 수 없는 상태면 표를 잠그는 대신 실패한다(의도) — 위 복구와 같다 |
| 배포 뒤 | `alembic current` = `4efc37c15f8c` · 위 두 확인 쿼리 · 앱 새 활동의 `last_played_at` 기록 확인 → 백필(§5-5) |

## 14. 시험 계획 (구현 승인 뒤)

| 시험 | 단위 | MySQL |
|---|---|---|
| L1 갱신: 생성 · 모든 상호작용(오답 포함) · 힌트 · NPC player 갱신 / auto · 재생 · 거절 · 조회 · 게스트 재사용 · 베타 미갱신 | ○ | 일부 |
| 백필: 이벤트 최댓값(auto 제외) · 옛 `npc_turn`(trigger 없음) 포함 · `IS NULL` 조건(앱이 먼저 쓴 회차 불변) · dry-run 무쓰기 · 재실행 0건 | ○ | ○ |
| 30일 경계(`<=` · ±1µs) · 회차별 파기(오래된 회차만) · 식별자는 남은 회차 없을 때 | ○ | ○ |
| 보호: 회원 · 승계 회차 · 회원이 참조하는 익명 · 승계 게스트 · 레거시 · NULL | ○ | ○ |
| 원자성: 3~5 단계 오류 주입 시 배치 전체 rollback · NPC CASCADE | 일부 | ○ |
| 경합: 선정 뒤 승계 · 선정 뒤 활동 · 파기 중 상호작용(404) · 백필과 파기 동시 → 한쪽 종료 3 | — | ○ |
| 온보딩: `expires_at` 1일 경계(정확히 1일 포함) · 소비 행도 `expires_at` 기준 · 진행 중 가입 보호 | ○ | ○ |
| GET_LOCK 유실 중단 · 결과 보존 · dry-run 읽기 전용 · 기존 6종 불변 · 출력 민감정보 없음 · 마이그레이션 up/down · check | ○ | ○ |

- 전체 회귀는 최종 코드에서 한 번. 3308 실행기 잠금은 하나라 STEP 21 · 23 시험과 시간을 나눠야 한다.

## 15. 결정 목록 (GUEST-D)

| ID | 결정 대상 | 이미 승인 | 권장안 | 대안 | 사용자 · 운영 영향 | PM 승인 |
|---|---|---|---|---|---|---|
| GUEST-D1 | 「마지막 플레이」 정의 · 산정 단위 | 30일 정기 파기 | **L1(확정된 플레이어 시작 쓰기) · 회차별 파기 + 식별자 후행** | 게스트 단위(최대 14일 늦음) · 조회 포함(조회 경로 쓰기 추가) | 이어보기만 한 날은 활동이 아님 | **승인(12/02)** |
| GUEST-D2 | 기존 회차 백필 근거 | — | **A: 생성 + 이벤트(auto 제외) 최댓값**, 별도 CLI · PM 실행 | B: 게스트 만료 시각(최대 14일 늦음) | 첫 실행 대상 규모 | **승인(12/02)** — 운영 조회로 근거 확인(§12-1) |
| GUEST-D3 | 회차 없는 게스트(발급만) | — | 발급 시각 + 14일(만료) ≤ 기준 − 30일 | 12/31 | 식별자 행만 | **승인(12/02)** |
| GUEST-D4 | 30일 경계 포함 | — | `<=` | `<` | 1µs | 불필요(BE) |
| GUEST-D5 | 게스트 `interaction_events` | 베타 기록 분리 | **회차와 함께 30일 파기** · 첫 파기 전 베타 퍼즐 통계 집계 여부 PM 결정 | 12/31 보존(30일 파기가 무력화) | 게스트 접속 통계 과거 수치 감소 | **승인(12/02)** — 첫 파기 전 통계 집계 선행(§13 0단계 · §17) |
| GUEST-D6 | 승계 게스트 식별자 · `guest_session_transfers` | — | 정기 파기 제외 → 12/31 종료 파기 | — | 회원 데이터 연결 유지 | **승인(12/02)** |
| GUEST-D7 | 배치 크기 | — | **기본값 500 유지**(12/02 정정) · 실제 건수는 백필 뒤 dry-run 으로 확정 | 100 | 트랜잭션 크기 | 불필요(BE) |
| GUEST-D8 | 온보딩 조건 | `expires_at` 후 1일 | 신규 작업 `expires_at <= 기준 − 1일` 단독 | 기존 조건 재사용(소비 행 최대 10분 먼저) | 없음 | 불필요(승인 기준 적용) |
| GUEST-D9 | 만료 `user_sessions` | 범위 밖 | 12/31 설계에서 | — | — | 이번 아님 |
| GUEST-D10 | 백필 · 파기 상호 배제 | — | 같은 `GET_LOCK` 이름 | 별도 잠금 | — | 불필요(BE) |
| GUEST-D11 | 관리자 감사 기록 | 기존 1년 유지 | 그대로 | — | — | 이번 아님 |
| GUEST-D12 | 운영 반영 순서 | dry-run 뒤 타이머 추가 | 백필 → dry-run → 온보딩 먼저 → 게스트 | 동시 | 12/10 | 불필요(운영 순서, PM 실행) |
| **GUEST-D13**(신규) | 소유자 없는 레거시 회차(11/06 이전 · 게스트/회원 구분 불가) | — | 정기 파기 제외 → 12/31 | 30일 기준으로 함께 파기(회원 플레이 기록이 섞여 있어 회원 기록이 12/31 전에 지워짐) | 레거시 행은 30일을 넘겨 보유 | **승인(12/02)** — 운영 레거시 0 건이어도 보호 정책 유지 |

## 16. PM 공유용 요약 (12/02 — 결정 완료 · 남은 요청)

> 12/01 에 요청드린 게스트 파기 결정(마지막 플레이 정의 · 백필 근거 · 발급만 된 게스트 · 행동 기록 파기 · 승계 게스트)은 모두 승인해 주셨고, 주인 없는 옛 회차(GUEST-D13)도 승인해 주신 대로 정기 파기에서 빼고 보호합니다(12/01 조회 0건).
>
> **남은 요청은 하나입니다 — 첫 게스트 파기 전에 퍼즐 통계를 한 번 뽑아 주세요.** 12/01 조회 기준 게스트 회차 24건이 12/09~12/13 사이에 30일이 되어 첫 파기 대상이 되므로(실제 건수는 백필 뒤 dry-run 으로 확정), 그 전에 집계해야 게스트 플레이가 통계에 들어갑니다. SQL 은 `guest_retention_statistics_queries_v0.1.sql` 이고 격리 DB 합성 데이터로 검증했습니다(읽기 전용 · 개인정보 열 미조회 · 건수와 비율만).
>
> 집계 결과를 확인해 주시기 전까지는 게스트 실제 삭제와 게스트 파기 타이머 추가를 하지 않습니다(dry-run · 온보딩 정리는 진행). 발표 추천 지표와 쓰면 안 되는 표현은 §17-4 · §17-6 에 정리했습니다.

## 17. 첫 파기 전 통계 집계 (STEP 20-2C-2C, 12/02)

### 17-1. 대상 · 시점

- SQL: `backend/docs/guest_retention_statistics_queries_v0.1.sql` — S0 · S1(범위 · 저장 키, 운영 점검) · S2 · S3(퍼즐, 공유) · S4(서버 완료 기록 점검) ·
  S5(NPC, 공유) · S6(힌트 · NPC 기록 진단) · S7(베타 기록 유형별 건수) · S8(엔딩 도달, 공유).
- 정의: PR #117(draft) Q1 · Q3 · Q4 와 글자 그대로 같은 정의 · 비공개 규칙. 차이는 내부 계정 제외를 `role='admin' OR is_test=1` 로 한 것뿐.
- 실행 시점: §13 0단계 — 운영 반영 1~4 단계와 병행 가능, **`guest_play_purge` 첫 실제 실행 전**. 파기 뒤 재실행하면 게스트 회차가 빠진 다른 숫자가 나온다.
  `beta_events`(S7 · S8)는 게스트 정기 파기 대상이 아니라 파기 뒤에도 같다.

### 17-2. 검증 결과

| 검증 | 결과 |
|---|---|
| 정적 검사(sqlglot 30.x MySQL 방언, scratchpad 도구) | 문장 25개(SET 7 · SELECT 10 · 트랜잭션 8) 모두 파싱. 쓰기 · DDL · 잠금 · 파일 출력 · 전역 설정 0, 허용 표만 참조, 모든 SELECT 에 `MAX_EXECUTION_TIME`, 최종 출력 열에 식별자 · 원문 열 0, 문자열 사용자 변수와 열 직접 비교 0. 검사기는 일부러 넣은 7종 위반을 모두 잡았다 |
| 초안(12/01) 정적 검사 | 파싱은 통과했으나 `p.case_id = @case_id` 6곳 — 격리 DB 에서 접속 콜레이션을 `utf8mb4_unicode_ci` 로 바꾸자 **1267 Illegal mix of collations 재현** → 리터럴 비교로 수정(같은 조건에서 검증판은 오류 없음 · 결과 동일) |
| 스키마 대조 | 이 worktree 의 `alembic upgrade heads`(head `b7e4c2a9d1f3`) 실제 스키마에서 실행 — 모든 열 존재 · 표 콜레이션 `utf8mb4_0900_ai_ci` |
| 이벤트 코드 대조 | 퍼즐 저장 키(P01 · P03 · P09 = `submit_answer` + 퍼즐 ID, P07 = `complete` + `OBJ_S1_CAVE_BIG_CLAM`) · 판정값(`incorrect` · `correct` · `already_completed`) · `npc_turn` 의 `payload_json.trigger`(`player_message` · `auto`) · `unlock_hint`(`hint_unlocked` · `already_unlocked`) — #117 기준 커밋 이후 `interaction.py` · `interactions.py` 변경 없음 |
| **사건 완주 기록** | 나주 v1 서버 콘텐츠(`build_naju_content_v1.py` build_server)에 `case_completion` 이 없어 **`completed_at` 이 기록되지 않는다**(`interaction.py` `_meets_case_completion` → 항상 거짓). 초안 S5(서버 완주율)는 운영에서 0% 가 나왔을 것 → 서버 지표에서 빼고 점검(S4)만 남김 |
| **힌트 기록** | 초안의 「FE 가 서버 힌트 API 를 부르지 않는다」는 틀림 — 동행 힌트 제안 수락 · [F] 힌트 요청이 `POST …/hints` 를 부른다. 대화 메뉴 힌트는 화면 안 처리(서버 기록 없음), 실패한 힌트 요청도 행 없음 → 운영 `unlock_hint` 0 은 「미사용」으로 단정할 수 없다(S6 로 제안 수 · 수락 수 확인) |
| PR #117 정의 대조 | 초안 차이 4건 수정: 공통 분모(퍼즐 이벤트 회차 → 상호작용 1건 이상 회차) · 건수 비공개 · 여집합 비공개 누락 · 기준 시각 `<=` → `<` · 중앙값 보간 → 가장 가까운 순위 |
| 격리 합성 데이터 시험 | 3308 · MySQL 8.0.46 · `test_migration_kg`. #117 합성 데이터(세션 19 · 이벤트 65 · 승계 1) + 추가 시나리오(NPC 턴 21 · 힌트 3 · 옛 형식 NPC 1 · 관리자 · 기준 시각 뒤 · 기간 전 행, 베타 기록 24). **S2~S8 예상값 7/7 일치**(S2 · S3 = #117 생성기의 독립 예상값, S4~S8 = 손 계산), 2회 반복 동일. `mysql --table` 로 파일 전체 실행 오류 0(파라미터 4줄만 시험값). READ ONLY 트랜잭션 쓰기 거절(1792). 결과 열 55종에 식별자 · 원문 열 0, 결과 값에 합성 UUID · 답안 문자열 0. 끝난 뒤 표 31개 삭제 · 허용 스키마 빈 상태 · 정상 종료. 로그는 격리 실행기 쪽 로컬 보관(저장소 밖) |
| 같은 데이터에서 초안 결과 | 분모 13(검증판 12) · P09 시도 2 · P03 미해결 1 이 그대로 노출 · 완주율 7.1%(서버 완료 기록을 일부러 넣은 시험값 — 운영이면 0%) — 수정 근거 |
| 한계 | **8.0.46 시험은 운영 8.4.11 호환을 보장하지 않는다**(쓰는 기능: CTE · 창 함수 · JSON_EXTRACT/CONTAINS/TYPE · 옵티마이저 힌트 — 모두 8.4 에 있음). 첫 운영 실행은 S0 · S1 만 먼저. EXPLAIN 은 작은 표라 이벤트 표 전체 훑기 — 운영 1,919행에서도 가벼움 |

### 17-3. 통계 후보별 산출 가능 여부

A = 서버 기록으로 산출 가능 · 검증 완료. B = 조건부(베타 기록 기반 · 운영 점검 결과 확인 뒤 · 별도 SQL). C = 이번 기록으로 산출 불가.

| 후보 | 판정 | 근거 · 조건 | 문장 |
|---|---|---|---|
| 퍼즐별 도달(시도) · 해결 비율(공통 분모) | **A** | 네 퍼즐을 나란히 놓을 수 있는 유일한 비율. 「난이도」가 아니라 「어디까지 갔나」 | S2 |
| 퍼즐별 시도 · 해결 회차 수, 회차 해결률(P01 · P03 · P09) | **A** | P07 은 해결 수만(화면 판정이라 시도 = 해결) | S2 |
| 첫 제출 → 정답 경과 시간(중앙값 · p75 · p90) | **A**(퍼즐 안에서만) | 실제 풀이 시간 아님 · 퍼즐 간 비교 금지 · P07 불가 | S3 |
| P09 오답 제출 수 / P01 · P03 판정 횟수 | **A**(퍼즐 안에서만) | P01 · P03 의 incorrect 는 「오답」이 아니라 삽질 · 배치 단계 | S3 |
| NPC 말 걸기 회차 비율 · 턴 수 · 응답 비율 | **A** | `player_message` 만. auto 는 이용 아님 | S5 |
| 참여 회차 수(내부 계정 제외) | **A** | 회차 수 ≠ 사람 수(「처음부터 다시」마다 새 회차) | S1a · S2 분모 |
| 엔딩 도달 회차 비율 | **B** | 베타 기록 켜진 브라우저 · run 단위만. S7 에서 `stage_reached` · `run_state` 건수가 충분할 때 | S8 |
| 힌트 요청 · 정답 열람 | **B** | 베타 기록 `help_event`(phase 별 건수, S7). 회차 · 사람 단위 비율은 별도 SQL 필요(data JSON 미조회 원칙과 함께 정해야 함) | S7 |
| 사람(이용자) 단위 해결률 · 회원/게스트 나눔 | **B** | #117 Q2 정의 · 비공개 규칙이 있으나 이 파일에 넣지 않았다. 게스트 쿠키 = 한 사람 가정, 승계 · 기기 변경 한계, 작은 표본에서 회원/게스트 나눔 칸이 대부분 가려진다 → 발표 비추천 | (#117 Q2) |
| 고유 이용자 수 | **B** | 계정 · 게스트 쿠키 기준 근사. 이벤트 건수로 대신하지 않는다 | — |
| 서버 힌트 사용률(`unlock_hint`) | **C** | 운영 0건 · 원인 미확정(S6 로 진단만) | S6 |
| 서버 사건 완주율 · 시작 → 완주 시간 | **C** | 나주 v1 `completed_at` 미기록 | S4 |
| 실제 풀이 · 플레이 시간(멈춤 제외), 퍼즐 도착 → 첫 제출 시간 | **C** | 서버에 도착 · 멈춤 기록 없음(베타 `active_ms` 는 data JSON — 이번 범위 밖) | — |
| P07 시도 · 오답 · 시간 | **C** | 화면 판정 — 서버는 해결 순간만 안다 | — |

### 17-4. PM 추천 (발표용)

> (12/03) 아래는 **추천 목록**이다 — 전체가 승인된 발표 범위가 아니다. 완료된 보고서의 PM 승인 발표 범위는 §18-1 R07 · 통계 SQL 머리말.

1. **퍼즐별 도달 · 해결 비율**(S2, 같은 분모) — 「몇 %가 어느 퍼즐까지 갔고 풀었나」.
2. **회차 해결률 P01 · P03 · P09**(S2) — 퍼즐을 시작한 회차 중 푼 비율.
3. **첫 제출 → 정답 중앙값**(S3) — 퍼즐마다 따로 한 줄씩, 「첫 시도부터 정답까지 걸린 시간(멈춤 포함)」으로 표기.
4. **NPC 에게 말 건 회차 비율**(S5).
5. (S7 확인 뒤) **엔딩 도달 회차 비율**(S8) — 「베타 기록이 켜진 플레이 회차 기준」 단서와 함께.

비추천: 퍼즐 간 오답 수 · 시간 비교, 서버 완주율, 서버 힌트 사용률, 회원/게스트 나눔, 이벤트 건수를 사람 수처럼 쓰는 표현.

### 17-5. 집계 기준

| 항목 | 기준 |
|---|---|
| 대상 회차 | `case_id='naju-angam-01'` · `content_version=@content_version`(S1a 로 확인, 판 없는 회차 제외) · `@from_utc ≤ created_at < @to_utc` · `created_at < @asof_utc` |
| 기간 방식 | 코호트(회차 생성 시각 기준, #117 §2.3) — 기간 안에 만든 회차는 `@asof_utc` 까지의 이벤트를 모두 본다 |
| 내부 계정 제외 | 소유 회원이 `role='admin'` 또는 `is_test=1` → 제외. 탈퇴 회원은 행 · `role` · `is_test` 가 남아 같은 규칙. 팀원 게스트 플레이는 신뢰할 수 있는 기존 식별 수단(팀원이 직접 확인한 익명 세션 ID 목록 → `@exclude_anon_ids`)이 없으면 **통계에 포함될 수 있다** |
| **승계 회차** | 조회 시점 소유자(회원) 기준으로 **회원 회차로 집계**. 승계 회원이 내부 계정이면 함께 제외. 회원 소유라 게스트 파기 대상이 아니어서 파기 전후 값이 같다. 규모는 S1a `member_transferred` |
| 순수 게스트 회차 | 첫 게스트 파기에서 사라지는 유일한 묶음(12/01 조회 시점 24 회차 — 실제 건수는 백필 뒤 dry-run) — 0단계 집계로만 보존 |
| 분모 | S2 · S5 = 대상 회차 중 상호작용 이벤트 1건 이상(`active_sessions`). 회차 해결률 = 그 퍼즐 시도 회차. S8 = 조작 가능 도달 run |
| 분자 · 중복 제거 | 회차 × 퍼즐에서 정상 시도(incorrect · correct) 1건 이상 = 시도, correct 1건 이상 = 해결(`COUNT(DISTINCT 회차)`). `already_completed` 제외. 재전송은 서버가 새 행을 만들지 않아(`UNIQUE(play_session_id, client_event_id)`) 행 = 서로 다른 동작 |
| 시각 | 서버 수신 시각(UTC). 기기 시각(`client_timestamp`)은 쓰지 않는다 |

### 17-6. 해석 한계 (보고서에 그대로 적는다)

- 이벤트 건수는 고유 이용자 수가 아니다. 회차 수도 사람 수가 아니다(재시작마다 새 회차).
- `submit_answer` 건수는 정답 횟수가 아니다. P01 · P03 의 incorrect 는 「틀린 답」이 아니라 삽질 · 배치 과정이다. 오답은 P09 만.
- `complete` 이벤트(P07 해결)와 사건 완주는 다르다. 서버 사건 완주는 기록되지 않는다(C). 엔딩은 베타 기록 기준(B).
- 첫 제출 → 정답 시간은 실제 풀이 시간이 아니다(도착 · 관찰 시간 없음, 멈춤 포함, 한 번에 맞히면 0초).
- 미해결 회차에는 진행 중 · 포기 · 「처음부터 다시」로 버려진 회차가 섞여 있다.
- NPC auto 는 FE 자동 요청이라 이용이 아니다. `player_message_turns` 는 건수다.
- `unlock_hint` 부재는 미사용 · 화면 안 힌트 · 실패 요청을 구분하지 못한다(S6 제안 수 · 베타 `help_event` 와 함께 본다).
- **팀원이 게스트로 한 플레이는 신뢰할 수 있는 기존 식별 수단이 없으면 통계에 포함될 수 있다**(내부 계정 제외는 회원 소유 회차에만 적용). 서버 미연결 플레이는 반영되지 않는다. 결과는 `@asof_utc` 시점 값이다.

### 17-7. 개인정보 · 재식별

- 읽는 열: 회차 · 이벤트의 유형 · 대상(콘텐츠 ID) · 판정 · 시각, `payload_json.trigger` · `response_json.suggest_hint_puzzle_id`(코드 값), 베타 기록의 유형 · 단계 · run_id(집계 안에서만).
  읽지 않는 것: 이메일 · 닉네임 · 입력 답안 · 메시지 해시 · 상태 JSON · 베타 data JSON.
- 출력: 건수 · 비율 · 초 · 콘텐츠 코드뿐(정적 검사 · 실제 결과 열 점검 모두 0 건 노출).
- 작은 표본: [공유] 문장은 1~4 칸 · 여집합 1~4 · 평균/중앙값 5 미만 · p90 10 미만을 NULL 로 가린다(#117 규칙). 해결 수는 구간으로만(S3).
  [운영] 문장(S0 · S1 · S4 · S6 · S7)은 작은 숫자가 그대로 나와 PM 공유 자료로 옮기지 않는다.
- 남는 위험: 운영 규모가 작아(전체 회차 139) 날짜 · 회원/게스트로 더 나누면 칸이 1~4 로 줄어든다 → 나누지 않는다. 결과 원문은 비공개 보관 · 12/31 뒤 파기.

### 17-8. 전달 · 착수 판단

- **SQL 전달 가능**: 조건 — PM 비공개 경로에서 한 접속으로 실행, S0 · S1 먼저(8.4.11 첫 실행), `@from_utc` · `@to_utc` · (있으면) `@exclude_anon_ids` 만 PM 이 정한다.
- **게스트 정기 파기 구현 착수 가능**: 결정은 모두 승인(D13 포함). 구현 PR 은 §13 0단계와 무관하게 진행할 수 있고, 운영의 실제 게스트 DELETE · 타이머 추가만 0단계 뒤로 묶는다.

## 18. STEP 20-2C-3E 통합 검증 후속 항목(12/02 기록)

1. **`--tasks` 생략 시 신규 작업 포함**: 지금 `--tasks` 없이 `--execute` 하면 8종 전부(⑦ 게스트 · ⑧ 온보딩 포함)가 실제로 돈다(dry-run 은 전부 센다).
   운영 timer 는 `--tasks` 고정이라 영향이 없지만, 수동 실행 실수 방지책(예: 생략 시 거부 · 기본을 기존 6종으로 · 확인 문구)을 검토한다.
2. **`protected_null_last_played` 구분**: 백필 뒤 0 이어야 하는 「백필 누락」과, 정상 보호(백필 범위 밖 · 근거 이상으로 NULL 유지 등)를 구분할 수 있게
   dry-run 집계 · 운영 절차를 보완한다(백필의 `kept_null_future` 와 대조).
3. **운영 DDL 부분 적용**(§13-1): 데이터 보존 · 전체 스키마 검증(`alembic check`) · 예외 복구(색인 수동 생성 · 버전 기록 승인) 절차를 실제 리허설로 확인.
4. **반복 동시성 부하**: 3A 활동 기록 · 3B 백필 · 3C 파기 · 3D 온보딩 파기와 기존 앱 요청(상호작용 · NPC · 승계 · 탈퇴 · 가입)의 잠금 영향을 여러 번 측정.
   3A · 3B 의 단일 비교 결과는 개선 · 악화로 확정하지 않는다. 발급 때 부수 정리의 표 훑기 대기도 함께 본다.
5. **출력 계약**: ⑦ 의 표별 삭제 건수(예상 = 실제) · `kept_*` 의미, ①~⑥ · ⑧ 의 기존 결과 줄 형식이 바뀌지 않았는지 전체 회귀로 확인.

### 18-1. 3E 결과(12/03)

| 항목 | 결과 |
|---|---|
| 1 `--tasks` 생략 | **수정**: ⑦ ⑧ 은 명시 실행 전용(`EXPLICIT_ONLY_TASKS`). `--execute` 에서 생략하면 기존 6종만(`DEFAULT_EXECUTE_TASKS`, main 과 같은 범위) · ⑦ ⑧ 은 `NOT_SELECTED reason=explicit_tasks_required`. dry-run 은 8종 전부. `--tasks` 도움말 문구 정정. 운영 timer(명시 3종)는 영향 없음 |
| 2 NULL 구분 | **수정**: ⑦ 계획에 `protected_null_backfill_missing`(백필 기준으로는 채워졌어야 하는 NULL — 백필 뒤 0 이어야 함) 추가. 판정 SQL 조각(플레이어 이벤트 = NPC auto 제외)은 `app.services.play_activity` 하나로 모아 백필 · 파기 계획이 함께 쓴다 |
| 3 운영 DDL | §13-1 · 운영 문서 §10 에 절차 기록. 운영 8.4.11 DDL 동작은 직접 검증하지 않았다(리허설 미실시 — PM 운영 반영 때) |
| 4 반복 동시성 | 아래 표(5회 반복). 잘못된 삭제 · 대상 잔존 · 활동 시각 불일치 · 백필/파기 오류 0. 요청 실패는 앱만 돌 때도 생기는 기존 교착이며 같은 범위 |
| 5 출력 계약 | ①~⑥ · ⑧ 결과 줄 형식 그대로(⑧ 은 단일 표 형식). ⑦ 만 표별 건수. NPC 종속 행 수는 CASCADE 전에 같은 범위를 `FOR UPDATE` 로 잠가 세도록 고쳐 실제 삭제 수와 같다 |
| 그 밖에 발견 · 수정 | 파기 계획이 백필 모듈을 가져오며 생긴 **순환 가져오기**(모듈을 맨 먼저 가져오면 실패) → 판정 조각을 `play_activity` 로 옮기고, 모듈마다 새 프로세스에서 가져오는 시험 추가 |
| 기존 동작(수정 안 함) | `[CLEANUP]` 실패는 종료 코드를 바꾸지 않는다 — main(#225)의 문서화된 계약(운영 문서 §7, 잠금 설계 v0.2 §302). 백필 CLI 도 같은 계약 |

반복 동시성(격리 8.0.46, 각 5회):

| 측정 | 비교 A | 비교 B |
|---|---|---|
| 같은 회차 NPC 동시 턴 60건 — 실패(재시도) | 활동 기록 없음: 4 · 5 · 2 · 5 · 3(재시도 90~102) | 기록: 8 · 3 · 3 · 6 · 3(재시도 96~105) |
| 다른 회차 동시 요청 100건 — 실패 | 요청만: 5 · 4 · 2 · 0 · 0 | 백필 병행: 8 · 0 · 2 · 0 · 1 / 파기 병행: 4 · 0 · 2 · 2 · 0 |

범위가 겹친다 — 개선 · 악화로 판정하지 않는다. 실패는 모두 기존 재전송 조회(`FOR UPDATE` 간격 잠금) 교착 계열로, 앱만 돌 때도 생긴다.

전체 회귀(12/03, 격리 8.0.46 · 기준 `origin/main` `32ede431`):

| 단계 | 결과 |
|---|---|
| 마이그레이션 | head 하나 `4efc37c15f8c` · upgrade · `alembic check` 통과(downgrade 는 `test_play_activity_mysql` 마이그레이션 시험) |
| MySQL 없는 전체 | 3561 passed · 497 skipped |
| 격리 MySQL 전체 | 수집 4058(중복 · 누락 · 초과 0) — main 4046 passed · 5 skipped · onboarding 6 passed · **1 failed** · 끝난 뒤 남은 표 없음 |
| 실패 분류 | `test_social_onboarding_mysql::test_concurrent_unique_races[email]` — 시험이 무작위 hex 로 만든 닉네임 `N079d8e1488` 에 금칙어 `1488`(extremism)이 들어가 `InvalidNicknameError`. 이 브랜치가 바꾸지 않은 파일(main 과 차이 없음)의 **기존 무작위 시험 불안정**(같은 모양 닉네임 거부율 약 0.02%). 그 파일만 다시 실행해 7/7 통과 — 범위 밖이라 수정하지 않음 |

원 기록 합계: 수집 4058 = 4052 passed(main 4046 + onboarding 6) · 5 skipped · 1 failed(위 무작위 시험). 재실행 7/7 은 별도.

독립 검토 후속(12/03):

| 항목 | 판단 · 조치 |
|---|---|
| R04 백필 보정 쓰기 | **결함 · 수정**: `_correct_forward` 가 회차마다 따로 연 쓰기 트랜잭션 앞에서 실행 잠금을 확인하지 않았다. 보정 쓰기 시도(재시도 포함)마다 `lock_check` → 잃으면 더 쓰지 않음 · 1205/1213 재시도 · commit 한 보정 수를 곧바로 결과에 더해 뒤 보정이 실패해도 남김 · CLI 상태는 채움 또는 보정이 하나라도 commit 됐으면 PARTIAL. `< 새 값` 조건(앞으로만) · 반영 절차는 그대로. 단위 4 · MySQL 2 시험 추가 |
| R01 가득 찬 배치가 모두 빠짐 | 결함 없음: 다시 확인(`FOR UPDATE`)에서 빠진 행은 commit 된 변경 때문이라 다음 배치의 새 스냅숏에서 후보가 아니다 — 같은 행을 다시 고르지 않고, 남은 후보 · 회차 없는 게스트를 처리한 뒤 「고른 수 < 배치 크기」로 끝난다. 회차 없는 게스트 단계도 고르는 조건과 지우는 조건(참조 · 승계 · 만료)이 같아 고른 행은 지워지거나 다음 스냅숏에서 빠진다. 루프는 바꾸지 않고 MySQL 시험 2개로 고정 |
| R02 순수 게스트 회차의 두 익명 열 | 앱에서는 늘 같다: 게스트 생성은 본문 값이 쿠키 주체의 익명 세션과 다르면 404(`owner_for_new_play_session`, 기존 시험 `test_play_session_ownership_mysql`) → `anonymous_session_id = owner_anonymous_session_id`. 승계는 소유자를 회원으로 바꾸고 `owner_anonymous_session_id` 를 NULL 로(순수 게스트가 아니게 됨). 그 밖에 두 열을 쓰는 경로 없음. **DB 제약(CHECK)은 없다** — 수동 SQL 로만 어긋날 수 있다. 어긋난 행이 있다면: 실행은 `owner_anonymous_session_id` 쪽 식별자만 그 배치에서 정리하고(참조 확인은 두 열 모두 · FK RESTRICT 유지) 다른 쪽 익명 세션의 게스트는 회차가 지워진 뒤 회차 없는 게스트(GUEST-D3) 조건을 채울 때 정리된다 — 계획은 그 게스트를 세지 않아 예상보다 실제가 많을 수 있다. 잘못된 삭제는 없다. 새 정책 · 코드 변경 없음 |
| R06 베타 수집 설명 | 통계 SQL 정정: 브라우저 전송(로그인 회원 또는 참여 코드) · 서버 저장(쿠키 계정 일치 또는 계정 없는 기록의 참여 코드 — 형식만 검사) 구분, 운영 집계는 회원 기록만. 참여 코드 형식만 검사는 **기존 보안 우려**로 기록(새 검증 정책 없음) |
| R07 발표 안전장치 | 통계 SQL 머리말: 「결과를 그대로 발표하지 않음」 · §17-4 는 추천 목록일 뿐 · **완료된 보고서의 PM 승인 발표 범위**(P03 해결 59.1% · P07 화면 판정 완료 59.1% · P09 해결률 100% · 첫 정상 제출 → 첫 정답 중앙값 P01 약 40초 · P03 약 85초 · P09 약 41초 · 베타 엔딩 단계 전환율 31.8%) 그대로 · 건수 원값 · 회원/게스트 나눔 · NPC · 힌트 · 가린 값 비공개. 앞으로의 발표 규칙(S3 는 S2 해결 칸이 보일 때만 · 공통 분모 한 번 · 다른 기간과 나란히 내지 않음 · S8 분모 섞지 않음)은 승인 보고서에 소급하지 않는다. 운영 재조회 없음 |

독립 검토 후속 검증(12/03, 최종 코드): 단위 122 passed · 격리 MySQL 대상 22 passed(`test_play_activity_backfill_mysql` 19 · `test_guest_play_purge_mysql` 의 `full_batch_all_ineligible` 2 · `exclude_each_other` 1) · ruff · format · `git diff --check` 통과 · 3308 정상 종료. 위 전체 회귀는 이 후속 수정 전 코드 기준이고 다시 실행하지 않았다(수정 범위는 백필 보정 경로 · CLI 상태 · 시험 · 주석).

## 미확인 · 위험

- 8.4.11: 마이그레이션(INSTANT 상한 · 메타데이터 잠금) · 통계 SQL 모두 격리 8.0.46 시험으로 보장되지 않는다 — 운영 첫 실행 S0 · S1 먼저.
- **후속(최종 통합 검증)**: 3A 의 NPC player_message 회차 행 배타 잠금 · 백필 배치의 회차 행 잠금 · 앞으로의 정기 파기(게스트 → 회차 FOR UPDATE)가
  함께 돌 때의 상호 영향을 실제 부하로 다시 본다. 3A 의 동시 턴 교착 비교(10/60 → 6/60)와 3B 의 동시 요청 비교(백필 없이 7/100 · 함께 11/100)는
  각각 **단일 측정**이라 개선 · 악화를 판정하지 않는다(둘 다 기존 앱 재전송 조회 `FOR UPDATE` 간격 잠금 교착이 바탕).
- 백필 운영 실행은 모든 앱 인스턴스가 3A 로 바뀐 뒤(옛 인스턴스의 이벤트는 commit 뒤 보정으로 잡지만, 보정 뒤에도 옛 인스턴스가 계속 쓰면 다시 놓친다).
- **3C 파기**: 식별자 참조 확인(`FOR SHARE`, 익명 세션 값 하나)의 간격 잠금이 같은 색인 간격에 들어가는 **다른** 게스트의 새 회차 INSERT 를
  배치 commit 까지 잠깐 기다리게 할 수 있다(순환은 없음 — 시험한 동시 상황에서 요청 실패 · 교착 0). 실제 부하에서의 영향은 최종 통합 검증 항목.
- 3C 의 `kept_*` 는 배치마다 센 값이라 고유 행 수가 아니다(삭제 건수는 정확). 파기 뒤 `beta_events.guest_session_id` 는 지워진 게스트를 가리키는
  FK 없는 값으로 남는다(12/31 종료 파기 때 함께 사라짐 — 통계 묶음은 값만 쓰므로 영향 없음).
- 최종 통합 검증 항목(반복 확인): 3A 활동 기록(NPC player 회차 배타 잠금) · 3B 백필 · 3C 파기와 기존 앱 요청의 잠금 영향. 3A · 3B 의 동시 요청 비교는
  단일 측정이라 개선 · 악화로 확정하지 않는다.
  **`4efc37c15f8c` 의 운영 DDL 잠금 · 실행 방식(INSTANT 선택 여부 · INPLACE/LOCK=NONE 수락 · 메타데이터 잠금 대기 시간)은 검증되지 않았다.**
  격리 8.0.46 에서 upgrade · downgrade · `alembic check` 만 확인했다. 배포는 긴 트랜잭션이 없는 시간에.
- **12/09 일정**: 통계 0단계 확인이 12/09 전에 끝나지 않으면 `guest_play_purge` 활성화를 미뤄야 하고, 그 사이 게스트 회차가 30일을 넘겨 보관된다(PM 수용 여부 · 기록).
- 운영 `unlock_hint` 0 · 나주 `completed_at` 미기록 — 힌트 · 완주 지표는 베타 기록 의존(B). 베타 기록이 어느 브라우저에서 켜졌는지(S7 규모)에 따라 B 후보가 C 로 내려갈 수 있다.
- 팀원 게스트 플레이는 신뢰할 수 있는 기존 식별 수단이 없으면 통계에 포함될 수 있다(목록을 받을 때만 제외).
- 3308 실행기 하나를 다른 STEP 과 나눠 써야 한다(이번 시험 뒤 정지 · 빈 상태).
- 12/10: 구현 리뷰 · 운영 dry-run 지연이 곧바로 밀림으로 이어진다.
