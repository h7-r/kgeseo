# 시험운영 종료 일괄 파기 — 안전 설계 v0.1 (STEP 23B-2 · 23B-2A 보정, 초안)

- 기준: `origin/main` `13192daf`(PR #232 병합, 12/04). 이전 기준 `b508a4f7` 대비 바뀐 것은 #232 뿐이다.
- 범위: **설계만**. 구현 · 마이그레이션 · DB 기동 · 운영 접속 · 삭제는 하지 않았다.
- 선행 문서: `service_shutdown_design_v0.2.md` §8(END-D5 순서) · `data_retention_operations.md` · `retention_lock_safety_design_v0.2.md` ·
  `guest_data_retention_design_v0.1.md` §7 · `contracts/account_withdrawal_v0.2.md` §8~§10.
- **B-D1~B-D7 은 모두 PM 미결정이다.** 이 문서는 승인을 가정하지 않는다. 결정에 따라 갈리는 곳은 「기본값(이미 승인된 규칙)」과 「대안」을 함께 적는다.
- 23B-2A 보정(12/04): 결정 번호를 PM 목록에 맞춤(§1) · 정숙 설계를 「API 정지 기반」으로 바꿈(§4) · 관리자 단계 전제 조건 강화(§4-5) ·
  31표 행렬 · 자식 삭제 방식 · 레거시/관리자 소유 회차 · 보존 기록의 개인 필드 · 기본 시각 전 dry-run · 종료 코드 정밀화(§3 · §5 · §6).

## 0. PM 보고 운영 결과 (12/04 — 로컬 검증과 별개, 이 작업에서 운영에 접속하지 않았다)

| 항목 | PM 보고 |
|---|---|
| PR #232 | 병합 · 배포. GitHub 확인 병합 SHA `13192daff977140eb98c68557a28c3469bb2e64c` |
| 운영 상태 | health 200 · `service.phase=active` · Alembic head `4efc37c15f8c` · `SERVICE_*` 환경 변수 덮어쓰기 없음 |
| 메일 | `MAIL_TEST_RECIPIENTS` 제한 해제, 실제 비밀번호 찾기 메일 수신 확인 |
| D-확인1 | **해결** — 비밀번호 재설정 뒤 운영 관리자 이메일 · 비밀번호 로그인 성공. 단 실제 종료 절차 직전에 관리자 접근을 **다시 확인**한다(§4-4 Q0) |
| 활동 시각 backfill | 사전 점검 reviewed 139 · restorable 139 → 실행 updated 139 · batches 1 · kept_null 0 · concurrent 0 · OK → 확인 점검 already_set 139 · restorable 0. 추가 backfill 불필요 |
| 남은 일정 | 12/08 게스트 파기 사전 점검 · 12/09 수동 파기 뒤 타이머 확장(기존 안전 조건 그대로) |

## 1. 결정 대상 (B-D1~B-D7, PM 목록 번호 · 전부 미결정)

| ID | 질문 | 기본값(이미 승인된 규칙 · 결정 전 설계 동작) | 결정이 필요한 이유 |
|---|---|---|---|
| B-D1 | 회원 · 게스트 삭제 범위 | 약관 · 공지 · 탈퇴 계약 §10 · 게스트 설계 §7 의 「12/31 까지」 대상 전부: 회원 계정(탈퇴 익명화 행 · `is_test` 계정 포함) · 게임 저장 · 캐릭터 · 아이템 · 회차(게스트 · 회원 · **레거시(소유자 둘 다 NULL, GUEST-D13)** · **관리자 소유**) · 상호작용 · NPC 턴 · 게스트 · 익명 세션 · 이전 기록 · 베타 분석 · 인증 부속 표 | 탈퇴 · 테스트 계정 · 관리자 소유 회차를 Phase A 에 넣는 것을 명시 확인. 관리자 계정 자체는 Phase C |
| B-D2 | 문의 삭제 | 기존 `inquiry_purge`: 상태 무관, `created_at < 2026-12-31 15:00 UTC` 전부(답변 포함) | 00:00 KST 이후 접수분(진행 중 요청 잔여)은 승인 규칙상 제외 — 공지 「전체 파기」와 어긋남. 남길지 · 지울지 |
| B-D3 | 관리자 감사 로그 | 지우지 않는다 — 1년 보관 유지(WD-09 「종료 뒤에도 같다」) | 관리자 ID · 대상 회원 ID · IP · UA 가 남아 공지와 충돌 |
| B-D4 | 콘텐츠 · 거버넌스 기록 보존 | 보존(비개인 서비스 콘텐츠). 개인 필드는 §5-3 | 직원 이름(`reviewer` · `actor`) · 자유 기술(`reason` · 공지 본문 · 점검 문구). `npc_approval_reviews` 는 트리거로 수정 · 삭제 불가(바꾸려면 마이그레이션) |
| B-D5 | 단계별 절차 · 쓰기 정숙 · 관리자 검증 | §4 권고안(파기 단계마다 API 전부 정지 · Phase B 만 제한 재기동) | API 정지 시간 · 제한 재기동 방식 · DB 권한 회수 여부 · 단계별 실행자 · `login_throttles` 처리 시점 |
| B-D6 | 관리자 파기 뒤 API 최종 정지 | 권고: Phase C 뒤 API 를 다시 띄우지 않는다(종료 안내는 정적 페이지) | 띄우면 로그인 시도가 `login_throttles` 를 계속 쓰고, 관리자가 없어 관리자 API 는 쓸모가 없다 |
| B-D7 | DB 밖 자료 | 미정 | RDS 자동 백업(30일) · 수동 스냅숏 · journald(30일) · Google Forms 설문 · 통계 결과 원본 · 로비 베타 목록 파일 — 담당 · 기한 |

## 2. 안전 불변식

1. **기본 시각 전에는 실행(`--execute`)하지 않는다.** 앱 · DB 시계 **둘 다** `SERVICE_ENDS_AT_DEFAULT`(2027-01-01 00:00 KST) 이후여야 한다.
   `SERVICE_ENDS_AT` 앞당김 · `SERVICE_FORCE_ENDED` 는 근거가 아니다(기본 시각 전 조기 종료는 되돌릴 수 있다 — PM 12/03).
2. **dry-run 이 기본.** 실행은 `--execute --confirm <DB>` 이고 설정 DB · `SELECT DATABASE()` · confirm 이 같아야 한다. 시계 차이 5분 초과면 거부.
3. **고정 허용 목록 · 고정 순서.** 표 이름 · 조건은 코드 상수. 인자로 바꿀 수 없다. 목록 밖 표는 읽기(건수)만 한다.
4. **배치 = 트랜잭션 하나**, PK 기준(기본 500 · 최대 5000), DML 안에서 조건 재확인, 1205 · 1213 만 최대 3회 재시도.
5. **재실행 멱등.** 진행 상태를 파일 · 표에 저장하지 않고 DB 상태로만 판단한다. 이미 0 이면 OK.
6. **출력은 집계만.** 표 이름 · 건수 · 배치 수 · 상태 · 고정 사유 코드. 이메일 · ID · IP · 본문 · SQL 값 · 예외 메시지는 내지 않는다(예외는 종류 이름만).
7. **대량 삭제를 시작하면 재개는 운영상 금지**(PM 12/03). 되돌리기 절차는 두지 않는다.
8. **advisory lock 은 잠금을 아는 CLI 끼리만 막는다.** 지금 이 잠금을 쓰는 것은 `purge_retention_data` · `backfill_last_played_at` 뿐이다.
   앱 요청 · 다른 운영 CLI · 직접 SQL 은 막지 못한다 — 쓰기 정숙은 §4 운영 전제 조건으로 확보한다.

## 3. CLI 구조 (별도 CLI 권장 — 구현하지 않음)

`python -m scripts.purge_service_closure --phase {members,admins} [--execute --confirm <db>] [--confirm-phase <문구>] [--batch-size N]`

정기 파기 CLI 에 넣지 않는 이유: 한 번만 · 단계별 · 되돌릴 수 없음 · 타이머의 `--tasks` 고정 목록과 섞이면 안 된다.

| 재사용 | 출처 |
|---|---|
| `_reference_time`(DB 이름 · 두 시계 · 5분 · 이른 쪽) | `scripts/purge_retention_data.py:189` |
| `_RunLock`(획득 연결 ID 기억 · 배치 전 `check` · `final_check` · 해제 · 해제 실패 연결 폐기) · `LOCK_PREFIX` | 같은 파일 `:220` · `:51` |
| 상태 판정 `OK · PARTIAL · FAIL · NOT_RUN · SKIPPED` · 종료 코드 0 · 2 · 3 · 4 · 정리 실패 줄 | 같은 파일 `:148` · `:368` |
| 문의 파기 조건 · 답변 건수 세기(같은 트랜잭션에서 세고 CASCADE) | `app/services/data_retention.py` `inquiry_purge` |

### 3-1. CLI 가 강제하는 것 · 운영 전제 조건 구분

| CLI 가 강제(코드) | 운영 전제 조건(CLI 가 확인할 수 없음 — 체크리스트) |
|---|---|
| DB 이름 3중 일치 · 두 시계 · 5분 | 모든 API 인스턴스 정지 · 옛 프로세스 종료 |
| 기본 시각 이후(실행 시) | 배포 · 운영 CLI · 직접 DB 쓰기 · 타이머 동결 |
| 공용 잠금 보유 · 배치 전 확인 · 유실 시 중단 | 관련 DB 트랜잭션 완료 · 롤백 확인 |
| 허용 목록 · 순서 · 조건 고정 | Phase B 완료 기록 · PM 승인 |
| `admins`: Phase A 대상 0 · `--confirm-phase` 문구 일치 | 읽기 전용 최종 확인 경로(SSM) 사용 가능 확인 |
| 실행 직전 정숙 **보조 증거** 출력(§4-3) — 판정 근거 아님 | DB 권한 회수(선택, §4-6) |

CLI 는 PM 승인을 인증하지 못한다. `--confirm-phase` 는 실행자의 명시적 확인일 뿐이다.

### 3-2. 기본 시각 전 dry-run
- 허용: 읽기 전용 리허설. 출력 첫 줄에 `closure_gate=not_ended` · `execute_ready=no` 와 막는 사유 코드(`not_ended` · `phase_a_remaining` 등)를 모두 낸다.
- 건수 · 계획 순서는 그대로 보여 준다(배포 뒤 12/22 전후 리허설용). 종료 코드 0(읽기 성공). 「실행 가능」을 뜻하지 않는다.
- 기본 시각 전 `--execute` 는 잠금을 잡기 전에 거부, 종료 코드 2, 아무것도 바꾸지 않음.

### 3-3. 종료 코드 · 상태 (정기 파기 CLI 와 같은 뜻)

| 코드 | 경우 | 바뀐 것 |
|---|---|---|
| 0 | dry-run 읽기 성공 / 실행: 고른 Phase 의 모든 표 OK · 잠금 정상 해제 | 실행이면 그 Phase 완료 |
| 2 | 인자 오류 · confirm 불일치 · DB 이름 · 시계 확인 실패 · `not_ended` · `admins` 전제(Phase A 잔여 · `--confirm-phase` 불일치) 실패 | 없음(잠금 전 거부) |
| 3 | 다른 잠금 보유 CLI 실행 중(`GET_LOCK` = 0) | 없음 |
| 4 | 잠금 획득 오류 · 어떤 표든 `FAIL` · `PARTIAL` · `NOT_RUN` · 잠금 유실 · 해제 실패 · 결과 뒤 예기치 못한 오류 | 앞 표 · 앞 배치는 커밋됐을 수 있음 |

- 표 하나가 `FAIL`(커밋 0) · `PARTIAL`(앞 배치 커밋) 이면 **뒤 표는 시작하지 않고 `NOT_RUN`**(순서 의존 때문 — 건너뛰고 진행하지 않는다).
- 잠금 유실: 그 시점 배치는 시작하지 않음, 진행 중이던 표 `PARTIAL`(커밋분 있으면) 또는 `NOT_RUN`, 남은 표 `NOT_RUN`, 사유 코드(`LOCK_*`), 재획득 없음, 그 연결로 더 보내지 않음.
- 재개: 원인을 해소하고 §4 전제 조건을 다시 확인한 뒤 **같은 명령**을 다시 실행. 남은 행만 지운다. 순서가 참조 방향을 따르므로 어느 지점에서 멈춰도 FK 상 유효하다.
- 실행 끝에 **표별 남은 행**(31표 전부 — 보존 표는 실행 전후 같아야 함)을 출력. Phase 대상 표에 남은 행이 있으면 0 이 아니다.

## 4. 쓰기 정숙 · 배수 (B-D5 권고안 — 미승인)

같은 건수가 60초 유지되거나 재시작을 한 번 했다는 것만으로는 정숙이 **성립하지 않는다**(느린 요청 · 다른 쓰기 경로 · 건수가 변하지 않는 UPDATE).
정숙은 **쓰기 주체를 멈추고 멈춘 것을 확인**해서 얻는다. 건수 · 시각 · 트랜잭션 스냅숏은 보조 증거다.

### 4-1. 사전 동결 (12/31 낮까지 — 운영)
- 배포: `deploy-backend.yml` 은 `main` push(`backend/**` · `lobby/**` · `shared/**`)로 자동 실행되어 Alembic DDL 과 재시작을 한다 → 종료 창 동안 `main` 병합 · 수동 실행 금지.
- 운영 CLI: `set_user_role` · `seed_test_account` · `set_test_account` · `import_legacy_notices` · `publish_case_content` · `publication_state` ·
  `record_gate_review` · `cleanup_social_onboarding_pendings` · backfill · 정기 파기 수동 실행 금지. 직접 DB 쓰기(SSM · CloudShell) 금지.
- 예약 작업: `waegok-retention-purge.timer` 를 `stop` + `disable` 하고, **`waegok-retention-purge.service` 도 inactive** 인지 확인한다
  (타이머를 멈춰도 이미 돌고 있는 서비스는 끝나지 않는다). 12/09 이후 확장된 게스트 파기 포함.

### 4-2. Phase A 전 (1/1 00:00 이후 — 운영)
1. `site/status` = ended · 410 합성 확인(v0.2 §8).
2. **모든 API 인스턴스를 정지**(`systemctl stop waegok-api`, 인스턴스가 여럿이면 전부). `is-active` = inactive 이고 uvicorn 프로세스가 없음을 확인.
   비밀번호 찾기 `BackgroundTasks` 는 같은 프로세스 안이라 함께 끝난다. 종료 안내는 정적 웹사이트(FE)가 맡는다.
3. 옛 연결의 트랜잭션이 끝났는지 확인: 권한이 있으면 `information_schema.INNODB_TRX` · `PROCESSLIST` 에서 앱 계정 연결 · 트랜잭션 0(읽기 전용).
   권한이 없으면 프로세스 종료 확인 + 연결 끊김 뒤 InnoDB 롤백 완료를 기다리는 시간으로 대신하고, 그 사실을 기록한다.
4. 로비(node)는 DB 를 쓰지 않는다 — 정지 여부는 B-D6 과 함께 정한다.

### 4-3. CLI 실행 직전 보조 증거 (CLI 가 출력만)
잠금을 쥔 뒤 · 첫 삭제 전에 허용 목록 표의 `COUNT(*)` · `MAX(PK)` 를 두 번(간격 기본 30초) 읽어 출력하고, 달라졌으면 **거부**(코드 2, 아무것도 바꾸지 않음).
같으면 진행하되 출력은 「보조 증거 — 정숙 판정은 운영 체크리스트」라고 적는다. `INNODB_TRX` 를 읽을 수 있으면 자기 연결 외 활성 트랜잭션 수도 출력하고, 0 이 아니면 거부.

### 4-4. 단계

| 단계 | 내용 | API | 쓰기 주체 |
|---|---|---|---|
| Q0 | 관리자 접근 재확인(D-확인1 반복) · 읽기 전용 확인 경로(SSM) 동작 확인. **실패하면 Phase A 로 가지 않는다** | 가동(종료 상태) | 관리자 로그인 |
| A | §4-2 → `--phase members` dry-run → PM 승인 → 실행 → 남은 행 0 확인 | **정지** | 종료 CLI 만 |
| B | 제한 재기동 → 관리자 검증(로그인 · 관리자 API) → 결과 기록 → API 다시 정지 | 제한 가동(B-D5: 관리자 IP 만 허용 등 방식 결정 필요) | 관리자(세션 · `last_login_at` · 감사 행 · 로그인 시도 행) |
| C | §4-5 전제 확인 → `--phase admins` dry-run → 실행 | **정지** | 종료 CLI 만 |
| D | SSM 읽기 전용 확인(건수만, 공개 Actions 금지 — SEC-001) | 정지(B-D6) | 없음 |

### 4-5. 관리자 단계(Phase C) 전제 조건
Phase A 대상이 0 이라는 것만으로는 부족하다. 다음을 **모두** 만족해야 한다.

| 조건 | 강제 주체 |
|---|---|
| Phase A 대상 표 전부 0(CLI 가 실행 시 다시 센다) | CLI |
| Phase B 완료 기록(검증 항목 · 시각 · 결과)과 PM 승인 | 운영(CLI 는 확인 불가) |
| `--confirm-phase admins-final` 명시 | CLI(문구 일치만) |
| 쓰기 정숙 재확인 — Phase B 제한 기동을 다시 정지, §4-2 2~3 반복 | 운영(+ §4-3 보조 증거) |
| 읽기 전용 최종 확인 경로(SSM) 사용 가능 — Phase C 뒤에는 관리자 로그인이 없다 | 운영 |

### 4-6. 선택적 강화 — DB 권한 회수 (운영 가능 여부 확인 필요)
- Phase A · C 동안 앱 DB 계정의 `INSERT · UPDATE · DELETE` 를 회수하거나 계정을 잠그고(`ACCOUNT LOCK`), 별도 권한 계정으로 CLI 를 실행.
- 장점: 남은 앱 연결 · 잘못 띄운 인스턴스가 쓸 수 없다. 단점: RDS 마스터 권한 필요 · 권한 복구 절차 · Phase B 전 복구 필요 · 실수 위험.
- API 정지가 1차 수단이고 권한 회수는 보조다. 채택 여부는 B-D5.

## 5. 표 행렬 · 삭제 순서

### 5-1. 31표 행렬

| # | 표 | 단계 · 순서 | 참조(FK → 대상 · 동작) | 삭제 방식 | 결정 |
|---|---|---|---|---|---|
| 1 | `interaction_events` | A · 세션 배치 안 1 | → play_sessions NO ACTION | 명시 삭제 | B-D1 |
| 2 | `npc_turn_response_bodies` | A · 세션 배치 안 2 | → npc_turn_requests CASCADE | 명시 삭제 | B-D1 |
| 3 | `npc_turn_requests` | A · 세션 배치 안 3 | → play_sessions CASCADE | 명시 삭제 | B-D1 |
| 4 | `play_sessions` | A · 세션 배치 안 4 | → app_users SET NULL · → anonymous_sessions NO ACTION ×2 | 전부(게스트 · 회원 · 레거시 · 관리자 소유) | B-D1 |
| 5 | `guest_session_transfers` | A2 | → guest_sessions NO ACTION · → app_users CASCADE | 전부 | B-D1 |
| 6 | `guest_sessions` | A3 | → anonymous_sessions NO ACTION | 전부 | B-D1 |
| 7 | `anonymous_sessions` | A4 | 없음(참조받음) | 전부 | B-D1 |
| 8 | `beta_events` | A5 | 없음 | 전부 | B-D1 |
| 9 | `inquiries` | A6 | → app_users SET NULL | 기존 `inquiry_purge` 조건 | B-D2 |
| 10 | `inquiry_replies` | A6(문의와 함께) | → inquiries CASCADE · admin → app_users SET NULL | 같은 트랜잭션에서 세고 CASCADE(기존 동작 유지) | B-D2 |
| 11 | `password_reset_verify_throttles` | A7 | 없음 | 전부 | B-D1 |
| 12 | `social_onboarding_pendings` | A7 | 없음 | 전부 | B-D1 |
| 13 | `password_reset_codes` | A8 · 사용자 배치 안 | → app_users CASCADE | 명시 삭제(비관리자) | B-D1 |
| 14 | `user_sessions` | A8 · 사용자 배치 안 | → app_users CASCADE | 명시 삭제(비관리자) | B-D1 |
| 15 | `game_play_saves` | A8 · 사용자 배치 안 | → app_users CASCADE | 명시 삭제(비관리자) | B-D1 |
| 16 | `user_characters` | A8 · 사용자 배치 안 | → app_users CASCADE | 명시 삭제(비관리자) | B-D1 |
| 17 | `user_items` | A8 · 사용자 배치 안 | → app_users CASCADE · → item_catalog NO ACTION | 명시 삭제(비관리자) | B-D1 |
| 18 | `auth_identities` | A8 · 사용자 배치 안 | → app_users NO ACTION | 명시 삭제(필수) | B-D1 |
| 19 | `app_users` | A8 · 사용자 배치 끝 / C | 없음(참조받음) | `role <> 'admin'`(탈퇴 · 테스트 포함) / C: 관리자 | B-D1 · B-D5 |
| 20 | 13~18 관리자 행 | C1 | 위와 같음 | 명시 삭제(관리자) | B-D5 |
| 21 | `login_throttles` | C2(또는 B-D6 뒤 정기 파기) | 없음 | 전부 | B-D5 · B-D6 |
| 22 | `admin_audit_logs` | C3 — **B-D3 승인 시에만** | 없음 | 전부 / 보존 | B-D3 |
| 23 | `notices` | 보존 | created_by → app_users SET NULL | 건드리지 않음(C 에서 작성자 NULL) | B-D4 |
| 24 | `admin_settings` | 보존 | updated_by → app_users SET NULL | 건드리지 않음 | B-D4 |
| 25 | `item_catalog` | 보존 | 없음 | 건드리지 않음 | B-D4 |
| 26 | `content_reviews` | 보존 | supersedes → 자기 NO ACTION | 건드리지 않음 | B-D4 |
| 27 | `npc_approval_reviews` | 보존 | supersedes → 자기 RESTRICT · 추가 전용 트리거 | 건드릴 수 없음 | B-D4 |
| 28 | `npc_approval_targets` | 보존 | 없음 | 건드리지 않음 | B-D4 |
| 29 | `npc_content_versions` | 보존 | 없음(참조받음) | 건드리지 않음 | B-D4 |
| 30 | `npc_publication_states` · `npc_publication_events` | 보존 | → npc_content_versions RESTRICT | 건드리지 않음 | B-D4 |
| 31 | `alembic_version` | 보존 | 없음 | 건드리지 않음 | — |

(행 20 은 표가 아니라 13~18 의 관리자 몫, 행 30 은 두 표 — 모델 30표 + `alembic_version` = 31표가 모두 들어 있다.)

### 5-2. 자식 삭제 · CASCADE 건수 · 특수 회차
- **명시 삭제가 원칙.** 부모 키 배치 하나를 고르고, 같은 트랜잭션 안에서 자식(FK 깊은 쪽부터) → 부모 순으로 `WHERE 부모키 IN (배치)` 삭제. 표별 `rowcount` 를 그대로 합산한다.
  CASCADE 는 안전망일 뿐 건수 근거가 아니다. 정숙 상태에서는 CASCADE 로 추가 삭제되는 행이 없어야 하며, 실행 뒤 남은 행 0 확인이 최종 근거다.
- **예외 — 문의 답변**: 기존 `inquiry_purge` 동작(같은 트랜잭션에서 답변 수를 센 뒤 문의 삭제 → CASCADE)을 바꾸지 않고 재사용한다.
- 세션 배치(행 1~4)는 회차 단위로 원자적이다 — 상호작용만 지워지고 회차가 남는 중간 상태가 생기지 않는다.
- **레거시 회차**(소유자 둘 다 NULL, `anonymous_session_id` 만 있음 · GUEST-D13): 정기 게스트 파기 대상이 아니라 종료 파기에서 처음 지운다. 조건 없이 전부라서 포함된다.
- **관리자 소유 회차**(`owner_user_id` = 관리자): Phase A 에서 함께 지운다. 사용자보다 먼저 지워야 SET NULL 로 「소유자 없는」 행이 생기지 않는다.
  관리자 검증(Phase B)은 회원 데이터가 없어졌는지를 보는 것이므로 회차가 필요 없다. 관리자 계정 · 저장 · 캐릭터는 Phase C. — B-D1 확인 사항.
- **회원 → 게스트 이전 행**(`guest_session_transfers`): 관리자 쪽 이전 행도 Phase A 에서 전부 지운다(행 5).

### 5-3. 보존 기록에 남는 개인 · 준개인 필드 (B-D3 · B-D4 판단 자료)

| 표 | 필드 | Phase C 뒤 상태 |
|---|---|---|
| `notices` | `title` · `body`(자유 기술 — 직원이 쓴 이름 · 연락처가 있을 수 있음), 삭제 표시(`deleted_at`)된 공지도 행이 남음 | `created_by` NULL |
| `admin_settings` | `value_json` 의 점검 안내 문구(자유 기술) | `updated_by` NULL |
| `content_reviews` | `reviewer`(직원 이름) · `reason`(자유 기술) | 그대로 |
| `npc_approval_reviews` | `reviewer` · `actor`(직원 이름) · `reason` — 트리거로 변경 불가 | 그대로 |
| `npc_publication_events` | `actor`(직원 이름) · `reason` | 그대로 |
| `admin_audit_logs`(B-D3 보존 시) | `admin_user_id` · `target_user_id` · `target_id`(가리키는 행은 없어짐) · `client_ip` · `user_agent` | 그대로 |
| `inquiries`(B-D2 기본값으로 남는 00:00 이후 접수분) | `email` · `title` · `body` · `client_ip` | `app_user_id` NULL |
| `login_throttles`(B-D6 에 따라 남는 경우) | `key_hash`(이메일 · IP 해시) | 정기 파기 1일 |
| 개인 필드 없음 | `item_catalog` · `npc_content_versions` · `npc_publication_states` · `npc_approval_targets` · `alembic_version` | — |

## 6. 시험 계획 (구현 승인 뒤 · 격리 MySQL · 합성 값)

- 단위: 종료 판정(기본 시각 전 · 앞당김 · 강제 종료로 실행 거부, 두 시계 중 하나만 지난 경우 거부) · 기본 시각 전 dry-run 출력(`not_ended` · 코드 0) ·
  허용 목록 고정 · 출력에 개인정보 없음 · 인자 · `--confirm-phase` 검증 · 종료 코드 표(§3-3) 전 경우.
- MySQL: 31표 시드(레거시 · 관리자 소유 회차 · 탈퇴 · 테스트 계정 · 00:00 이후 문의 포함) → Phase A 뒤 대상 0 · SET NULL 잔여 0 · 표별 건수 정확 ·
  보존 표 · 관리자 행 · 00:00 이후 문의(기본값) 불변 · `npc_approval_reviews` 무변경.
- Phase 가드: Phase A 잔여가 있으면 `admins` 코드 2 · 아무것도 안 바뀜. `--confirm-phase` 누락 · 불일치 코드 2.
- 보조 증거: 두 번 읽기 사이에 다른 연결이 행을 넣으면 거부(코드 2, 무변경). (정숙 자체를 증명하는 시험이 아님을 시험 이름에 명시)
- 잠금: 정기 파기 · backfill 과 상호 배제(코드 3), 배치 사이 유실 → `PARTIAL`/`NOT_RUN` · 코드 4, 해제 실패 연결 폐기.
- 실패 · 재개: N 번째 배치 강제 실패 → 그 표 `PARTIAL` · 뒤 표 `NOT_RUN` · 코드 4 → 같은 명령 재실행으로 0 · 코드 0.
- 이후 전체 회귀 → 운영 기본 시각 전 dry-run 결과 PM 검토.

## 7. 일정 (안)

| 날짜 | 일 |
|---|---|
| B-D1~B-D7 회신 뒤 | 이 문서 v0.2 확정 · 구현 착수 |
| ~12/18 | 구현 · 격리 MySQL 시험 · 전체 회귀 · PR |
| 12/22 전후 | 운영 배포 · 기본 시각 전 dry-run(`not_ended` + 건수 리허설) |
| 12/31 | 동결(§4-1) |
| 1/1 | Q0 → A → B → C → D |

## 미확인 · 위험

- 운영 앱 계정에 `INNODB_TRX` · `PROCESSLIST` 조회 권한이 있는지, RDS 에서 권한 회수 · `ACCOUNT LOCK` 를 할 수 있는지 모른다(PM 확인, 읽기 전용).
- `waegok-api` 의 정지 시간 초과(`TimeoutStopSec`) · 인스턴스 수를 확인하지 않았다(운영 unit 파일 · 배치 문서).
- Phase B 제한 재기동 방식(관리자 IP 제한 등)은 현재 코드에 없다 — 운영 방화벽 · 보안 그룹으로 할지, 코드가 필요한지 B-D5 에서 정한다.
- B-D2 기본값(00:00 이후 문의 보존)은 공지 문구와 어긋날 수 있다.
- 로비 베타 목록 파일은 `LOBBY_BETA_LIST_PATH` 설정 시에만 존재 — 운영 설정 여부 미확인(B-D7).
