# 시험운영 종료 일괄 파기 — 설계 · 구현 v0.2 (STEP 23B-3)

- 기준: `origin/main` `13192daf`(PR #232 병합). 구현 전 다시 확인(12/04) — 바뀐 것 없음.
- v0.1(`service_closure_purge_design_v0.1.md`, STEP 23B-2 · 23B-2A 안전 설계)은 그대로 둔다. 이 문서는 PM 승인(12/04)과 운영 환경 사실(23B-2B)을 반영한 구현판이다.
- 구현: `app/services/service_closure.py` · `scripts/purge_service_closure.py` · `tests/test_service_closure.py` ·
  진단 SQL `docs/service_closure_free_text_diagnostic_v0.1.sql`. 마이그레이션 없음(스키마 요구 사항 없음).
- **이 문서(v0.2)가 승인된 설계 · 운영 런북의 기준본이다.** v0.1 은 승인 전 안전 설계의 기록으로만 남긴다(v0.1 과 다르면 v0.2 를 따른다).
- 이 문서는 네 가지를 구분해 적는다: **[개발 검증]** 로컬에서 확인한 것 · **[PM 보고]** 운영에서 PM 이 확인해 알려 준 것 ·
  **[FE 보고]** 프런트엔드가 확인해 알려 준 것(§14) · **[운영 조치]** 앞으로 운영에서 할 일(아직 하지 않음). 이 작업은 운영에 접속하지 않았다.
- PR 승인 · 병합 · 배포는 **운영 데이터 파기 승인이 아니다.** 실제 파기는 §7 전제 조건 · 단계별 PM 승인 뒤에만 한다.

## 1. 승인 정책 (PM 12/04)

| ID | 승인 내용 | 구현 · 절차 반영 |
|---|---|---|
| B-D1 | 회원 · 탈퇴 · 테스트 · 게스트 · 플레이 · 저장 · 인증 · 베타 분석 데이터 전부 삭제. 소유자 없는 레거시 회차 · 관리자 소유 회차 포함. 관리자 계정은 최종 검증까지 보존 | `members` 단계(§4) — 회차는 조건 없이 전부, 계정은 `role <> 'admin'` 전부(탈퇴 익명화 · `is_test` 포함) |
| B-D2 | 남은 문의 · 답변 전부 삭제(종료 시각 이후 접수 포함). 정기 문의 보존 계약은 바꾸지 않음 | `members` 의 `inquiries` 작업이 접수 시각 · 상태 무관 전부. `data_retention.inquiry_purge` 는 그대로 |
| B-D3 | `admin_audit_logs` 는 최종 관리자 단계에서 삭제. 평시 1년 규칙은 그대로 | `admins` 의 마지막 작업. `audit_log_purge` 는 그대로 |
| B-D4 | 콘텐츠 · 공지 · 설정 · 카탈로그 · 거버넌스 기록 보존, 추가 전용 트리거 보존. 자유 기술의 회원 개인정보는 따로 검토 | 보존 표에는 DELETE · UPDATE 를 보내지 않는다. 진단 SQL(§8) |
| B-D5 | 승인된 단계별 절차 · 쓰기 정숙 전제 조건. 종료 파기 직전 수동 스냅숏 없음. 정기 파기 타이머 정지 · 그 서비스 비활성 확인 | 런북(§7) |
| B-D6 | 최종 파기 뒤 API · 로비 영구 정지. Caddy 정적 410 은 별도 운영 타당성 검토 | 런북 §7-6 · 검토 §9(권고만) |
| B-D7 | DB 밖 자료 책임은 런북에 기록. 외부 파일 · 백업 · 클라우드 자원 자동 삭제는 구현하지 않음 | §10 |

## 2. 운영 환경 사실 [PM 보고 12/04 — 이 작업에서 확인하지 않음]

| 항목 | 값 |
|---|---|
| 서버 | EC2 1대(t4g.medium) · RDS MySQL 8.4.11 1대(Multi-AZ 아님) |
| 서비스 | `waegok-api` · `waegok-lobby`. 둘 다 `Restart=always` · `TimeoutStopUSec=90s` · `KillMode=control-group` |
| 타이머 | `waegok-retention-purge.timer`(→ `waegok-retention-purge.service`) |
| DB 계정 | 두 서비스 모두 `waegok_app`. 종료 파기 CLI 도 같은 계정. `waegok.*` 에 DML · DDL 권한 |
| 권한 한계 | `PROCESS` 권한 없음 — `INNODB_TRX` 는 1227. `PROCESSLIST` 는 같은 계정 연결만 보인다 |
| 권한 회수 | 하지 않음(PM 권고: 서비스 정지 + 연결 확인) |
| 프록시 | Caddy → API `127.0.0.1:8000`. Phase B 관리자 검증용 임시 IP 제한은 **제안**(검증된 기능 아님) |
| 로비 명단 | `/srv/waegok/lobby_beta_users.txt` 존재 · 회원 식별자 포함 |
| 동결 | 12/31~1/1 병합 · 배포 동결 제안 — 이 문서는 **최종 확인(Phase D)이 끝날 때까지** 동결 유지로 정한다 |
| 그 밖의 12/04 보고 | #232 병합 `13192daf` 배포 · health 200 · active · head `4efc37c15f8c` · `SERVICE_*` 덮어쓰기 없음 · 메일 제한 해제 · D-확인1 해결 · backfill 139 완료(v0.1 §0) |

[개발 검증 메모] 저장소의 로비(`lobby/package.json`)에는 MySQL 클라이언트 의존성이 없다(colyseus · jose 만). 「로비도 `waegok_app` 사용」은
공용 `EnvironmentFile` 때문일 수 있다. 어느 쪽이든 파기 단계에서는 두 서비스를 모두 정지한다.

## 3. 안전 보장과 한계

| CLI 가 강제(코드 · 단위 시험) | 운영 전제 조건(CLI 가 확인 못 함 — 런북 체크리스트) |
|---|---|
| `--confirm` = 설정 DB = `SELECT DATABASE()` | `waegok-api` · `waegok-lobby` 정지와 프로세스 종료 |
| 앱 · DB 시계 차이 5분 이하, **두 시계 중 이른 쪽**이 기본 종료 시각(2027-01-01 00:00 KST) 이후 | 같은 계정 연결 0 확인(§7-3) |
| 강제 종료 · 앞당김으로는 실행 불가 · 배치마다 DB 시계 재확인 | 타이머 · 그 서비스 비활성, 배포 · 운영 CLI · 직접 DB 쓰기 동결 |
| `--confirm-phase` 문구(members / admins-final) | Phase B 완료 기록 · PM 승인 |
| 공용 잠금 `kgeseo_retention_purge:<db>` 보유 · 작업 전 · 배치 시도마다 · 끝 확인 | 다른 DB 계정(RDS 마스터 등)의 쓰기 없음 |
| 고정 작업 · 표 · 순서, 보존 표 무변경 | 읽기 전용 최종 확인 경로(§7-5) 사용 가능 |
| `admins`: 잠금 뒤 members 대상 전부 0 재확인 | |
| 부모 잠금 · 자식 명시 삭제 · 건수 불일치 시 배치 롤백 · 참조 잔여 시 실패 | |
| 실패 뒤 작업 중단 · 재실행 멱등 · 끝에 남은 대상 · 31표 건수 · 남으면 종료 코드 4 | |

- **공용 잠금은 앱 쓰기를 막지 않는다.** 같은 잠금을 쓰는 것은 정기 파기 · 활동 시각 backfill CLI 뿐이다.
- **건수 불변 · 시각 · 연결 목록은 쓰기 정숙의 증거가 아니다.** 정숙은 쓰기 주체를 멈추고 멈춘 것을 확인해서 얻는다(§7).
- `--confirm-phase` 는 실행자의 확인 문구일 뿐 PM 승인 · 관리자 검증을 인증하지 않는다.
- 남은 위험: 잠금 확인 직후 잠금을 잃으면 그 배치 하나는 끝까지 간다(정기 파기와 같은 받아들인 위험).
  부모 잠금 뒤의 쓰기 주체는 막지만, 정숙이 깨진 상태에서 고르지 않은 새 행이 생기면 끝의 남은 대상 확인(종료 코드 4)으로만 드러난다.

운영 한계(23B-6 최종 정리 — 제품 동작 · 승인 정책 변경 없음):
1. **잠금 보유는 배치 시작 전마다 확인한다 — 커밋까지 계속 감시하지 않는다.** 확인을 통과한 배치는 그 뒤 잠금을 잃어도 커밋할 수 있다.
   잃은 것은 다음 확인(다음 배치 · 재시도 · 끝 확인)에서 드러나고 그 뒤 작업은 하지 않는다(종료 코드 4).
2. **잠금 연결 폐기 = 서버 잠금 해제**: 정상 해제(`RELEASE_LOCK` = 1)를 확인하지 못한 잠금 연결은 풀에 돌려주지 않고 버린다(invalidate).
   [개발 검증] 공용 `_RunLock` 의 MySQL 시험(`tests/test_retention_lock_safety_mysql.py` — 확인 문장 오류 · 획득 직후 오류 두 경우)이
   그 연결이 `PROCESSLIST` 에서 사라지고 다른 연결이 바로 `GET_LOCK` 에 성공함을 확인했다(격리 8.0.46). 폐기 자체가 실패하면 CLI 는
   `[CLEANUP]` 줄로 알리고 「잠금 해제 미확인」이라고 적는다 — 그때는 `IS_USED_LOCK` 으로 확인하기 전까지 재실행하지 않는다.
3. **DB 밖 예외**(코드 결함 등 SQLAlchemy 밖 예외)는 작업별 결과 줄 없이 종료 코드 4 로 끝날 수 있다. 결과 줄이 없다고 「아무것도 안 지움」으로 읽지 않는다.
4. **종료 코드 4 뒤**: 남은 상태를 dry-run(`[TABLES]` · 작업별 건수)으로 보고, 원인을 해소하고, §7-2 · §7-3 운영 전제 조건을 **다시 세운 뒤에만** 같은 명령을 재실행한다.
5. **dry-run 종료 코드 0 은 「점검 성공」이지 실행 승인이 아니다.** `execute_ready` 줄 · PM 승인과 따로 본다.
6. **종료 파기 직전 수동 스냅숏을 만들지 않는다**(B-D5) — 실행 뒤 DB 안에서 되돌릴 수단이 없다.
7. **파괴적 종료가 시작되면(Phase A 실행) 서비스를 다시 열지 않는다**(PM 12/03). Phase B 의 API 시작은 관리자 검증용 제한 시작일 뿐이다.

## 4. CLI 계약 — `python -m scripts.purge_service_closure`

```
--phase {members,admins}        필수
--execute                       없으면 dry-run(읽기 전용)
--confirm <DB 이름>              --execute 때만, 필수
--confirm-phase <문구>           --execute 때만, 필수: members → members · admins → admins-final
--batch-size N                  1~5000, 기본 500
```
줄임 옵션 · 시각 옵션은 받지 않는다.

**dry-run**(언제든, 종료 전 포함): 읽기 전용 트랜잭션으로
`closure_gate=open|not_ended execute_ready=yes|no reasons=not_ended,phase_a_remaining` · 작업별 표 건수(`status=DRY_RUN`) ·
`[TABLES]` 31표 건수 · `changed_total=0` · `[NOTE]`(운영 전제 조건 안내). 잠금을 잡지 않는다. 종료 코드 0 — 「실행 가능」을 뜻하지 않는다.

**execute 순서**: 인자 확인 → DB 이름 · 두 시계 → 종료 시각(아니면 `[REFUSED] reason=not_ended`, 코드 2, 잠금 전) → 잠금 획득 →
(admins) members 대상 재확인(남으면 `[REFUSED] reason=phase_a_remaining` · 잠금 해제 · 코드 2) → 작업 실행 → 남은 대상 · 31표 건수 →
마지막 잠금 확인 · 해제 → 결과 줄.

| 종료 코드 | 경우 | 바뀐 것 |
|---|---|---|
| 0 | dry-run 성공 / 단계의 모든 작업 OK · 남은 대상 0 · 잠금 정상 | 실행이면 그 단계 완료 |
| 2 | 인자 · confirm · 확인 문구 · DB 이름 · 시계 차이 · `not_ended` · `phase_a_remaining` | 없음 |
| 3 | 다른 잠금 보유 실행 중 | 없음 |
| 4 | 잠금 획득 오류 · 작업 FAIL/PARTIAL/NOT_RUN · 잠금 유실 · 해제 실패 · 결과 뒤 오류 · `reason=residual_rows` · dry-run DB 오류 | 앞 배치는 확정됐을 수 있음 |

결과 줄: `step=<작업> status=OK|PARTIAL|FAIL|NOT_RUN batches=N <표>=<건수>... [error=<종류>] [reason=<잠금 사유>]`,
`[REMAINING] <표>=<건수>... step=<작업>`, `[TABLES] <31표>=<건수>`, `[LOCK]` · `[CLEANUP]` · `[FAIL]` · `[OK]`.
이메일 · ID · IP · 본문 · 키 해시 · SQL · 예외 메시지 · 연결 ID 는 나오지 않는다(예외는 종류 이름만).

## 5. 최종 단계 · 표 행렬 (31표)

| 단계 · 작업(순서) | 배치 안 삭제 순서(자식 → 부모) | 조건 |
|---|---|---|
| A1 `play_sessions` | `interaction_events` → `npc_turn_response_bodies` → `npc_turn_requests` → `play_sessions` | 전부(게스트 · 회원 · 레거시 · 관리자 소유) |
| A2 `guest_session_transfers` | `guest_session_transfers` | 전부 |
| A3 `guest_sessions` | `guest_sessions` | 전부 |
| A4 `anonymous_sessions` | `anonymous_sessions` | 전부 |
| A5 `beta_events` | `beta_events` | 전부 |
| A6 `inquiries` | `inquiry_replies` → `inquiries` | 전부(B-D2) |
| A7 `password_reset_verify_throttles` | 같은 표 | 전부 |
| A8 `social_onboarding_pendings` | 같은 표 | 전부 |
| A9 `member_accounts` | `password_reset_codes` → `user_sessions` → `game_play_saves` → `user_characters` → `user_items` → `auth_identities` → `app_users` | `role <> 'admin'` |
| C1 `admin_accounts` | A9 과 같음 | `role = 'admin'` |
| C2 `login_throttles` | 같은 표 | 전부 |
| C3 `admin_audit_logs` | 같은 표 | 전부(B-D3) |
| 보존(B-D4) | `notices` · `admin_settings` · `item_catalog` · `content_reviews` · `npc_approval_reviews` · `npc_approval_targets` · `npc_content_versions` · `npc_publication_states` · `npc_publication_events` · `alembic_version` | 건수만 |

- 삭제 대상 21표 + 보존 10표 = 31표(모델 30 + `alembic_version`). 시험이 모델 메타데이터와 같은지, 단계마다 모든 FK 가 「자식 먼저」인지,
  보존 표가 대상 표를 SET NULL 로만 가리키는지 본다.
- 관리자 행을 지우면 `notices.created_by` · `admin_settings.updated_by` 가 SET NULL 로 비워진다(의도한 동작 — 보존 표에 문장을 보내지 않는다).

## 6. 배치 · 건수 · 실패 · 재개

- **배치 = 트랜잭션 하나**: DB 시계 재확인(`UTC_TIMESTAMP(6) >= 기준`, 아니면 `ClosureNotDue`) → 부모 기본 키 선택(기본 키 순 · 배치 크기) →
  부모 `SELECT … FOR UPDATE`(하나도 못 잠그면 `ClosureConcurrentChange`) → 자식을 잠근 부모 키로 명시 삭제 → 부모 삭제 →
  지운 부모 수 ≠ 잠근 수면 `ClosureMismatch`(배치 롤백).
- **건수**: 표별 `rowcount` 합(커밋한 배치만). FK CASCADE 는 안전망이며 건수 근거가 아니다. 부모를 먼저 잠그므로 다른 트랜잭션이 그 부모에
  자식을 새로 붙일 수 없다(FK 확인이 부모 공유 잠금을 기다린다) — 자식 명시 삭제 뒤 CASCADE 로 세지 않고 지워지는 행이 생기지 않는다.
- **계정 배치 참조 확인**: 잠근 사용자를 가리키는 `play_sessions.owner_user_id` · `inquiries.app_user_id` · `guest_session_transfers.app_user_id` ·
  `inquiry_replies.admin_user_id` 가 하나라도 있으면 `ClosureUnexpectedReference`(SET NULL 로 소유자 없는 기록이 남거나 CASCADE 로 세지 않고 지워지는 것을 막는다).
- **재시도**: MySQL 1205 · 1213 만, 최대 3번(처음 포함), 시도마다 잠금 확인. 되돌린 배치는 세지 않는다.
- **실패**: 작업 하나가 FAIL(커밋 0) · PARTIAL(앞 배치 커밋)이면 뒤 작업은 NOT_RUN. 잠금 유실은 그 작업 PARTIAL/FAIL(`reason=lock_*`) · 뒤 작업 NOT_RUN ·
  재획득 없음. 작업 시작 전에 잃었으면 그 작업부터 NOT_RUN.
- **재개**: 원인을 해소하고 §7 전제 조건을 다시 확인한 뒤 **같은 명령**. 진행 상태를 저장하지 않고 DB 상태만 본다 — 이미 지운 행은 대상이 아니다.
  어느 지점에서 멈춰도 순서가 FK 방향이라 남은 행은 FK 상 유효하다.

## 7. 운영 런북 [운영 조치 — 아직 하지 않음]

### 7-0. 12/31 까지 (PM · BE)
- 배포 · 병합 동결 공지: 12/31 00:00 KST 부터 **Phase D 확인 완료까지**(예정 창을 넘겨도 유지). `deploy-backend.yml` 은 `main` push 로
  자동 실행되어 Alembic DDL 과 재시작을 하므로 `main` 병합 · 수동 실행 금지.
- 운영 CLI 동결: `set_user_role` · `seed_test_account` · `set_test_account` · `import_legacy_notices` · `publish_case_content` · `publication_state` ·
  `record_gate_review` · `cleanup_social_onboarding_pendings` · backfill · 정기 파기 수동 실행. 직접 DB 쓰기(SSM · CloudShell · 다른 계정) 금지.
- 이 CLI 를 포함한 배포가 12/31 전에 끝나 있어야 한다. 배포 뒤 `--phase members` · `--phase admins` dry-run(→ `not_ended`)으로 건수 리허설.
- 자유 기술 진단 SQL(§8) 실행 · 결과(건수만) PM 검토. 이 SQL 의 `SET SESSION TRANSACTION READ ONLY` 는 그 mysql 세션이 끝날 때까지 남는다
  (격리 MySQL 확인) — 진단 전용 세션으로 돌리고 닫는다.
- 종료 파기 직전 **수동 스냅숏을 만들지 않는다**(B-D5).

### 7-1. Q0 — 1/1 00:00 이후, 삭제 전
1. `GET /api/v1/site/status` → `service.phase=ended`, 대표 경로 410 확인(v0.2 shutdown §8).
2. **관리자 접근 재확인**(D-확인1 반복): 운영 관리자 로그인 · 관리자 API 한 번. 실패하면 Phase A 로 가지 않는다.
3. 읽기 전용 확인 경로 확인: SSM 으로 EC2 접속 → `--phase admins` dry-run 이 결과를 내는지(§7-5 와 같은 경로).

### 7-2. 쓰기 주체 정지 (Phase A 전 · Phase C 전 각각)
1. 타이머 · 그 서비스:
   `sudo systemctl disable --now waegok-retention-purge.timer` →
   `systemctl is-active waegok-retention-purge.timer waegok-retention-purge.service` 가 **둘 다** `inactive`.
   서비스가 `active`(실행 중)면 끝날 때까지 기다린 뒤 다시 본다(타이머를 멈춰도 실행 중인 서비스는 끝나지 않는다).
2. API · 로비: `sudo systemctl stop waegok-api waegok-lobby` 후 `sudo systemctl disable waegok-api waegok-lobby`(재부팅 자동 시작 방지 — Phase B 는 수동 시작).
   - `Restart=always` 는 명시적 `stop` 뒤에는 다시 띄우지 않는다. `TimeoutStopUSec=90s`: SIGTERM 뒤 90초 안에 끝나지 않으면 SIGKILL 이다 —
     **모든 요청이 정상 완료됐다고 가정하지 않는다.** 강제 종료된 요청의 커밋 전 트랜잭션은 롤백, 커밋된 것은 남는다(그래서 CLI 가 남은 행을 전부 지운다).
   - 확인: `systemctl is-active waegok-api waegok-lobby` → `inactive` 둘 · `systemctl show -p MainPID waegok-api waegok-lobby` → `MainPID=0` 둘 ·
     `systemctl status` 에 남은 작업 없음(`KillMode=control-group` 이라 cgroup 전체가 끝나야 한다). SIGKILL 여부는
     `journalctl -u waegok-api -u waegok-lobby --since "<정지 시각>"` 에서 시간 초과 줄이 있었는지 **있음/없음만** 기록한다.
3. Caddy: API 가 멈추면 Caddy 경유 요청은 **보통** 바로 502 가 된다 — 그러나 정지만으로 즉시 실패가 보장되지는 않는다(§14-2).
   §9 정적 410 이 우선안이고, 적용 전이면 **바로 오는** 502 · 연결 거부를 받아들인다. Caddy 자체 · EC2 는 멈추지 않는다(멈추면 요청이 응답 없이 걸릴 수 있다).

### 7-3. 같은 계정 연결 확인 (INNODB_TRX 대체)
서비스를 멈춘 **뒤**, CLI 를 시작하기 **전**에 `waegok_app` 으로 접속한 mysql 세션 **하나**에서(다른 운영자 세션은 먼저 닫는다):
```sql
SELECT COUNT(*)                       AS other_connections,
       COALESCE(SUM(COMMAND <> 'Sleep'), 0) AS other_active,
       COALESCE(MAX(TIME), 0)         AS longest_seconds
FROM information_schema.PROCESSLIST
WHERE USER = SUBSTRING_INDEX(CURRENT_USER(), '@', 1)
  AND ID <> CONNECTION_ID();
```
- 기대값 `other_connections = 0`. 자기 연결은 `CONNECTION_ID()` 로 뺀다. CLI 는 아직 돌지 않으므로 CLI 연결과 헷갈리지 않는다.
- 0 이 아니면 **시작하지 않는다**: 남은 운영자 세션 · 멈추지 않은 프로세스 · 다른 호스트의 같은 계정 연결 중 무엇인지 찾아 정리한 뒤 다시 본다.
- CLI **실행 중**에는 이 확인을 쓰지 않는다 — CLI(엔진 풀 · 잠금 연결)와 앱이 같은 계정 · 같은 호스트라 구분할 수 없다. CLI 가 끝난 뒤 다시 돌려 0 을 본다.
- **한계**: 같은 계정만 보인다. 다른 계정(RDS 마스터 등)의 연결 · 쓰기는 이 확인으로 배제되지 않는다 — §7-0 동결(다른 계정 사용 금지)로만 막는다.
  이 결과도 정숙의 보조 증거다(§3).

### 7-4. 단계 실행

| 단계 | 할 일 | API · 로비 | 동결 |
|---|---|---|---|
| A | §7-2 · §7-3 → `--phase members` dry-run → PM 승인 → `--execute --confirm <db> --confirm-phase members` → 코드 0 · `[REMAINING]` 0 확인 → §7-3 재확인 | 정지 | 유지 |
| B | `waegok-api` 만 수동 시작 · Caddy 임시 IP 제한(제안 — §9, 적용 · 확인 방법은 PM) → 관리자 로그인 · 관리자 API 로 회원 데이터가 없는지 확인 → **완료 기록**(항목 · 시각 · 결과) → PM 승인 → API 다시 정지 · §7-2 · §7-3 | 관리자 IP 만 | 유지 |
| C | `--phase admins` dry-run(`execute_ready=yes` 확인) → `--execute --confirm <db> --confirm-phase admins-final` → 코드 0 · `[REMAINING]` 0 | 정지 | 유지 |
| D | §7-5 확인 → PM 기록 → 동결 해제 | 영구 정지(§7-6) | 확인 뒤 해제 |

- 실패(코드 4)면 결과 줄 · `[LOCK]` 줄만 보고 원인을 해소 → §7-2 · §7-3 재확인 → 같은 명령 재실행. 재개 금지(대량 삭제 시작 뒤 서비스 재개 없음, PM 12/03).
- Phase B 는 관리자 세션 · `last_login_at` · `login_throttles` · 감사 기록을 쓴다 — 모두 Phase C 에서 지운다.

### 7-5. Phase D — 읽기 전용 최종 확인
SSM 으로 EC2 접속 → `python -m scripts.purge_service_closure --phase admins`(dry-run) 와 `--phase members`(dry-run).
기대: 모든 작업 대상 0, `[TABLES]` 에서 대상 21표 0 · 보존 10표는 Phase A 전 dry-run 과 같은 건수. 건수만 기록한다(공개 Actions 금지 — SEC-001).

### 7-6. 영구 정지 (B-D6)
`sudo systemctl disable --now waegok-api waegok-lobby` 후 `sudo systemctl mask waegok-api waegok-lobby`(실수 · 재부팅 재기동 방지).
정기 파기 타이머는 비활성 그대로 둔다. Caddy 처리(§9)는 별도 결정. 영구 정지 뒤 최종 운영 확인(§14-3)을 하고 관측 응답 시간을 기록한다.

## 8. 자유 기술 진단 (B-D4) — `docs/service_closure_free_text_diagnostic_v0.1.sql`

- 대상(스키마 확인): `notices.title` · `notices.body` · `admin_settings.value_json` · `content_reviews.reviewer` · `content_reviews.reason` ·
  `npc_approval_reviews.reviewer` · `.actor` · `.reason` · `npc_publication_events.actor` · `.reason`.
- 필드별 행 수만: 비어 있지 않음 · 이메일 꼴 · 비관리자 회원 이메일 포함 · 비관리자 닉네임 포함(3자 이상 / 2자 따로) · 관리자 이메일 · 닉네임 포함(참고).
- READ ONLY 트랜잭션 · ROLLBACK · 실행 시간 제한. **Phase A 전에** 실행(비교 기준 `app_users` 가 필요). 자동 수정 · 삭제 · 트리거 제거 없음.
- 오탐(짧은 · 흔한 닉네임, 대소문자 · 악센트 무시 비교, 직원 이름과 우연히 같음) · 미탐(변형 · 일부 표기, 비회원 개인정보, 실명 · 전화번호,
  탈퇴 회원, 이전 닉네임, JSON 이스케이프)은 SQL 머리말에 적었다. 합성 데이터 검증은 STEP 23B-4.

## 9. Caddy 정적 410 검토 (권고만 — 설정 · 운영 변경 없음)

[개발 검증] 저장소에 Caddyfile 은 없다. 문서상 Caddy 는 같은 EC2 에서 `api.` · `lobby.` HTTPS 를 맡고 `127.0.0.1:8000`(API) ·
`127.0.0.1:2567`(로비)로 넘긴다(`docs/서버세팅/왜곡_서버세팅_동선_1105.md` · `deployment_login_readiness.md`). 실제 설정 · 버전은 확인하지 않았다.

재현해야 하는 지금 계약(PR #232):
- 차단 경로: `410` · 본문 `{"detail":{"code":"service_ended","message":"시험운영이 종료되었습니다."}}` · `Cache-Control: no-store`.
- `GET /api/v1/site/status`: `200` · `{"maintenance":{"on":false,"message":""},"social":{"google":false,"naver":false},"service":{"phase":"ended","ends_at":"2027-01-01T00:00:00+09:00"}}`.
  FE 는 `service.phase` 로 종료 화면을 고른다.
- CORS(FastAPI `CORSMiddleware`): `CORS_ORIGINS` 의 정확한 origin 일 때만 `Access-Control-Allow-Origin: <그 origin>` ·
  `Access-Control-Allow-Credentials: true` · `Vary: Origin` · `Access-Control-Expose-Headers: Retry-After`.
  사전 요청(OPTIONS)은 허용 origin 에 한해 `Allow-Methods: GET, POST, PUT, PATCH, DELETE, OPTIONS` · `Allow-Headers: Content-Type, Accept`.
  `*` 는 쓸 수 없다(자격 증명 포함 요청).

권고:
1. **타당하다.** API 정지 뒤(Phase A 부터) Caddy `api.` 사이트를 정적 응답으로 바꾸면 502 대신 계약된 410 을 줄 수 있다.
   `handle /api/v1/site/status` → 위 200 본문 · 나머지 `/api/*` → 410 본문, 모두 `Content-Type: application/json` · `Cache-Control: no-store`.
   `/api/v1/health` · `/health/ready` 도 410 이 된다 — 외부 상태 감시(CloudWatch 등)를 함께 끄거나 기대값을 바꾼다.
2. **CORS 는 허용 origin 목록을 Caddy 에 그대로 옮긴다**(`header Origin` 정확 일치 matcher → `{http.request.header.Origin}` 반사 + 자격 증명 · Vary).
   목록 밖 origin 에는 CORS 헤더를 붙이지 않는다. OPTIONS 는 같은 matcher 로 204 + 허용 메서드 · 헤더. 지금 FastAPI 의 Origin 403(쓰기 경로) 구분은
   정적 응답에서 재현하지 않아도 된다(410 이 먼저 나와도 계약상 문제 없음 — FE 는 410 만 본다).
3. **Phase B 제한**: 같은 사이트에서 `remote_ip <관리자 IP>` matcher 만 `reverse_proxy 127.0.0.1:8000`, 나머지는 위 정적 응답.
   DNS only(Cloudflare 프록시 없음)라 `remote_ip` 가 실제 주소다. 관리자 웹은 Vercel 에서 내려받고 API 호출만 관리자 PC 에서 나가므로 성립한다.
   **아직 검증된 기능이 아니다** — 적용 전 `caddy validate` · 다른 IP 에서 410 · 관리자 IP 에서 관리자 API 200 을 PM 이 확인한다.
4. 로비(`lobby.`): 영구 정지 뒤 410(HTTP) 또는 연결 거부. FE 는 ended 에서 로비에 접속하지 않으므로 우선순위 낮음.
5. 적용 · 되돌리기는 `caddy reload`(무중단)로 하고, 바꾸기 전 설정 파일 사본을 남긴다(회원 정보 없음).
   FE 확인(12/07, §14)으로 API 가 없어도 종료 화면이 나옴이 보고됐다 — 정적 410 은 **필수 조건이 아니라 우선안**이며, 남은 기준은 「요청이 바로 실패하는가」다.
6. 정적 410 적용 조건(운영 검증 뒤에만 채택): 지금 구조화 응답 계약(위 본문 · `site/status` 200) 그대로 · 허용 origin CORS 와 OPTIONS 처리 정확 ·
   `Cache-Control: no-store` · FastAPI · 로비 · MySQL 어느 것에도 기대지 않음. 하나라도 확인 못 하면 아래 대안으로 간다.
7. 받아들일 수 있는 대안: **즉시** HTTP 502(Caddy → 멈춘 upstream) 또는 연결 거부 — FE 종료 화면이 바로 나올 때에 한한다(§14-3 에서 확인).

## 10. DB 밖 자료 책임 (B-D7 — 자동 삭제 구현 없음)

| 자료 | 담당 | 기한 · 방법 | 비고 |
|---|---|---|---|
| RDS 수동 스냅숏(있으면) | PM | 12/31 까지 삭제 | 종료 파기 직전 새 스냅숏 만들지 않음(B-D5) |
| 데모 DB | PM | 12/31 까지 | |
| Google Forms 설문 응답 | PM | 12/31 까지 | 탈퇴 계약 §8 |
| 비공개 통계 결과 원본 파일 | PM | 12/31 까지 | 게스트 설계 §7 |
| RDS 자동 백업 보존 | BE | 보존 기간(30일) 설정 확인 — 마지막 회원 데이터 백업이 1월 말 전후 만료되는지 | 약관 「삭제 뒤 백업 최대 30일」 |
| 서버 로그(journald) | BE | 보존 30일 설정 확인 | |
| `.env.bak-1204-mailopen` | BE | 영구 정지 뒤 삭제(비밀값 포함 — 내용은 보지 않고 지운다) | |
| `/srv/waegok/lobby_beta_users.txt` 와 사본 | BE | 로비 영구 정지 뒤 삭제. 사본(배포 디렉터리 · 홈 · 백업 폴더) 위치를 찾아 함께 | 회원 식별자 포함 — **파일 내용 · ID 를 기록하지 않는다**(파일 수 · 삭제 여부만) |
| AWS SES · Cloudflare · 기타 | PM | 별도 | |

## 11. 검증

### 11-1. [개발 검증] 12/04 로컬 · 단위만 (MySQL 미기동 · 3308 정지 유지)
- `tests/test_service_closure.py` 73개 통과: 기준 시각(= `INQUIRY_PURGE_AT`) · 31표 = 모델 메타데이터 + `alembic_version` · 대상/보존 분할 ·
  단계별 FK 「자식 먼저」 · 보존 표 FK 는 SET NULL 만 · 배치 runner 문장 순서 · 건수 · 불일치 · 잠금 실패 · DB 시계 · 참조 잔여 · 역할 조건 ·
  단계 실행(실패 뒤 NOT_RUN · PARTIAL · 1205/1213 재시도 · 상한 · 잠금 유실 전/중 · 확인 횟수) · CLI 사용 오류 · DB 이름 · 시계 차이 ·
  종료 전 거부(강제 종료 · 앞당김 · 한쪽 시계만 지남) · dry-run 읽기 전용 · admins 전제 · 잠금(공용 이름 · 바쁨 · 획득 오류 · 마지막 확인 · 해제 실패) ·
  종료 코드 · 남은 대상 · 집계 출력.
- 관련 단위 묶음(종료 파기 + 정기 파기 · 잠금 안정성 · 게스트 · 소셜 온보딩 · backfill · 서비스 종료) 418개 통과. 새 파일 대상 `ruff check` · `ruff format --check` 통과.
- 합성 설정 값(DB_* 가짜)으로만 돌렸다. DB 연결 없음.

### 11-2. [개발 검증] STEP 23B-4 — 격리 MySQL 3308 · 합성 데이터 (12/04)

환경: 격리 인스턴스 MySQL **8.0.46**(운영 RDS 는 8.4.11 — 판 차이는 §12), `127.0.0.1:3308`, 시험 계정(전역 권한 없음) · 허용 스키마만,
러너 preflight 통과(포트 · bind · datadir · 버전 · log_bin off · 문자셋 · mysqlx off · 빈 스키마). 시스템 시계는 바꾸지 않았다 —
DB 시계는 시험 엔진이 세션마다 `SET SESSION timestamp` 로, 앱 시계는 `retention.current_time` 교체로 통제했다(실험으로 `UTC_TIMESTAMP()` 가 따라옴을 확인).
시험 파일: `tests/test_service_closure_mysql.py`(13 함수 · 20 경우).

| 항목 | 확인한 것 |
|---|---|
| B-V01 전체 파기 | 31표 시드(회원 · 탈퇴 · 테스트 · 관리자 2 · 게스트 · 승계 · 레거시 · 관리자 소유 회차 · 상호작용 · NPC 두 표 · 저장 · 캐릭터 · 아이템 · 인증 · 세션 · 기준 시각 전/정각/후 문의 · 답변 · 재설정 · 집계 · 온보딩 · 베타 · 감사 · 보존 10표). 배치 1 · 2 · 3 · 500 각각: 종료 전 dry-run 둘 무변경(31표 행 내용 비교) → members 표별 커밋 건수 정확 · 배치 수 = ⌈부모 수/배치⌉(정확히 나누어떨어지는 경계 포함) · 남은 대상 0 → 관리자 계정 · 인증 · 세션 · 저장 · 캐릭터 · 재설정 코드 · 감사 · 로그인 집계만 남음(남은 부속은 모두 관리자 소유) → 보존 10표 **행 내용** 동일, 차이는 강등 작성자 공지의 `created_by` NULL 뿐 → 트리거 유효(UPDATE · DELETE 1644) → members 재실행 0 · 무변경 → Phase B 쓰기 흉내 → admins 건수 정확 · 대상 21표 0 → 보존 내용 동일(관리자 작성 공지 · 점검 설정의 SET NULL 만) · 트리거 유효 → 두 단계 재실행 0. FK 오류 없음. 출력에 이메일 · 닉네임 · ID · IP · 본문 · SQL 없음 |
| B-V02 실행 관문 | DB 확인 값 틀림 · 단계 문구 없음/틀림(4 경우) · 종료 전 · 경계 1µs 전 · 앱 시계만 지남 · DB 시계만 지남 · 강제 종료 + 앞당김 설정 · 시계 차이 6분 · 회원 대상 남은 admins — 모두 거부 · 31표 무변경 · 잠금 없음. 종료 전 dry-run 무변경. **정확히 기준 시각**(두 시계)은 실행됨. 회원 계정이 없어도 베타 · 익명 세션 · 관리자 소유 회차 · 종료 후 문의 · 온보딩 하나라도 남으면 admins 거부 |
| B-V03 잠금 · 복구 | 다른 연결이 잠금 보유 → 두 단계 3 · 무변경. 종료 파기가 보유 중 → 정기 파기 · backfill 3. 잠금 연결 KILL: 작업 시작 전(다음 작업부터 NOT_RUN) · 배치 사이(PARTIAL 1 · 뒤 NOT_RUN) · 재시도 직전(FAIL · 재시도 안 함) · 마지막 배치 뒤(LOST_AFTER_LAST_BATCH · 코드 4) — 모두 재실행으로 완료. 실제 1205(행 잠금 + `innodb_lock_wait_timeout=1`): 정확히 3번 시도 뒤 FAIL · 앞 작업 커밋 유지 · 뒤 작업 NOT_RUN · 재실행 완료. 주입 1213 한 번: 재시도 · 한 번만 셈. 부모 삭제 직전 주입 실패(배치 1): 그 배치의 자식 삭제까지 통째로 롤백 · 첫 배치만 확정(PARTIAL) · 재실행 완료 |
| B-V04 동시 쓰기 | 종료 파기가 잠금을 쥔 동안 잠금을 모르는 평범한 INSERT 는 **기다리지 않고 성공** → 끝의 남은 대상 확인이 잡아 코드 4(`residual_rows`) → 재실행으로 정리. 잠근 부모 회차에 상호작용 INSERT 는 대기 후 1205(세지 않고 지워지는 자식 없음). 회원 삭제 전 새 회차 · 새 문의가 회원을 가리키면 `ClosureUnexpectedReference` FAIL(회원 0 삭제) → 재실행이 그 행을 앞 작업에서 지우고 완료 |
| B-V05 진단 SQL | 합성 데이터에서 파일 그대로 실행. 필드별 기대 건수 일치: 대문자 이메일도 회원 이메일로 잡힘(`ai_ci`) · 한글 닉네임(5자) 제목 · **JSON 안 한글**(점검 문구) · 2자 닉네임 「하늘」이 일반 문장에서 잡힘(예상 오탐) · 외부 이메일은 꼴만 · 관리자 이메일 · 닉네임은 관리자 열만 · NULL 은 비어 있음으로 · 탈퇴 회원 이름은 안 잡힘. 결과 열은 필드 이름 + 정수뿐. 같은 트랜잭션의 DELETE 는 1792 · 31표 무변경 · 경고 0. `WITH … SELECT /*+ MAX_EXECUTION_TIME(500) */ SLEEP(3)` 가 0.5초 근처에서 중단(1 반환) — 힌트 적용 확인. 잘못된 힌트는 1064 경고로 드러남(대조군) |

결과 기록(원본 실패와 재실행을 나눠 적는다):
1. 첫 실행 — 20 실패. 원인은 시험 하네스: 공용 `upgrade_chain` 이 revision 을 직접 적용해 `alembic_version` 을 만들지 않아 31표 읽기가 1146. 하네스가 운영처럼 head 를 기록하도록 고침(제품 코드 무관).
2. 둘째 실행 — 19 통과 · 1 실패(진단 시험). 원인 둘 다 시험 쪽: `SUM` 결과 형식(Decimal) 판정 오류, 그리고 진단 SQL 의 `SET SESSION TRANSACTION READ ONLY` 가 그 연결의 **뒤 트랜잭션에도 남아** 정리 단계 DROP 이 1792 → 격리 스키마에 31표가 남음 → 러너 `reset` 으로 정리. 시험이 그 연결을 버리도록 고침.
   운영 의미: 진단 SQL 을 돌린 mysql 세션은 끝까지 읽기 전용이다(안전한 쪽). 같은 세션으로 다른 작업을 하지 않는다 — 런북 §7-0 에 반영.
3. 셋째 실행(별도 재실행) — **20 통과**, 끝난 뒤 스키마 비어 있음.
제품 코드(`service_closure.py` · CLI) 결함은 발견되지 않아 바꾸지 않았다.

기존 시험 묶음(같은 격리 인스턴스 · 파일별 자식 프로세스 · 각각 한 번에 통과): 정기 파기 MySQL 44 · 잠금 안정성 MySQL 13 · backfill MySQL 19 ·
게스트 파기 MySQL 23 · 소셜 온보딩 파기 MySQL 10 · 인증 보존 경합 MySQL 31 · 서비스 종료 MySQL 10 통과. 이관 검증(빈 스키마 base→head):
표 31 · 트리거 2(`npc_approval_reviews` 추가 전용) · head `4efc37c15f8c`. 단위 73 통과(MySQL 시험 20 은 변수 없이 건너뜀 확인).
정적 검사(새 파일 대상) `ruff check` · `ruff format --check` 통과. 끝난 뒤 허용 스키마 모두 비어 있음 · 3308 정상 종료. 전체 회귀는 아직 하지 않았다.

## 12. 남은 운영 결정 · 위험

- Phase B 의 Caddy 임시 IP 제한 적용 방법 · 확인 절차(PM) — 현재 검증된 기능 아님.
- 영구 정지 뒤 Caddy 정적 410 적용 여부 · 외부 상태 감시 처리(§9). 즉시 실패 여부는 운영 확인 항목(§14-3).
- 12/31 보유 기한 대 1/1 00:00 KST 실행 기준 시각 — PM 확인 대기(§13-2). **확인 전까지 운영 실행 조건으로 남는다.** 기준 시각은 승인 없이 바꾸지 않는다.
- 동결 기간 공지(12/31 ~ Phase D 완료) · 실행자 · 승인자 지정.
- 로비가 DB 를 쓰는지(PM 보고와 저장소 차이) — 정지 대상이라 절차에는 영향 없음.
- 다른 DB 계정 쓰기는 기술적으로 배제하지 못한다(동결로만).
- 진단 SQL 결과가 0 이 아닐 때의 처리(B-D4 「별도 검토」).
- [STEP 23B-4 남은 한계]
  - 격리 MySQL 은 8.0.46, 운영은 8.4.11 — `SET SESSION timestamp` · 힌트 · 잠금 동작을 운영 판에서 직접 보지 않았다(배포 뒤 기본 시각 전 dry-run 으로 문법만 확인 가능).
  - 1213(교착)은 주입으로만 봤다(실제 교착 재현 안 함). 1205 는 실제로 재현했다.
  - 잠금 유실은 같은 계정의 연결 KILL 로만 재현했다(네트워크 단절 · RDS 재시작은 아님).
  - 동시 쓰기 시험은 CLI 가 정숙을 **보장하지 않음**을 보여 준다: 잠금은 평범한 쓰기를 막지 않고, 남은 대상 확인 · 부모 잠금 · 계정 참조 확인이 일부를 잡을 뿐이다.
    이미 지운 표에 새로 들어온 행은 끝의 남은 대상 확인(코드 4)으로만 드러나고, 같은 실행 안에서는 지워지지 않는다.
  - 진단 SQL 의 오탐 · 미탐은 §8 대로다. 이스케이프된 JSON 문자열 · 실명 · 전화번호는 보지 않는다.

## 13. 최종 검토 (STEP 23B-5, 12/04) [개발 검증]

기준: `origin/main` = `13192daf`(#232 병합 뒤 바뀐 것 없음). 이 가지의 변경은 새 파일 7개뿐(추적 파일 수정 없음 · 마이그레이션 · 트리거 변경 없음 ·
정기 파기 · backfill 코드 무변경).

### 13-1. 읽기 전용 코드 검토 결과
| 항목 | 결과 |
|---|---|
| B-D1~B-D7 | §1 대로 구현 · 절차 반영. B-D5 · B-D6 · B-D7 은 운영 절차(코드 강제 아님) |
| 31표 · 대상 21 · 보존 10 | 상수 · 단위 시험(모델 메타데이터 대조) · MySQL 시험(행 내용 대조)으로 확인 |
| Phase A / C 분리 | 계정 조건 `role <> 'admin'` / `= 'admin'`, admins 는 잠금 뒤 members 대상 전부 0 재확인. 관리자 소유 회차는 A 에서, 관리자 계정 부속은 C 에서 |
| 소유자 열 NULL | 레거시 회차(소유자 둘 다 NULL) · 게스트 회차는 회차 작업이 조건 없이 지운다. 계정 작업은 회차 · 문의 · 이전 기록 · 답변 참조가 남으면 실패 |
| 순서 · 건수 | FK 자식 먼저 · 부모 `FOR UPDATE` 뒤 명시 삭제 · 커밋한 배치만 합산 · 불일치 롤백 |
| 시계 · 관문 | 기본 시각 상수 · 두 시계 중 이른 쪽 · 5분 · 배치마다 DB 시계 · DB 이름 3중 · 단계 문구 |
| 공용 잠금 | 획득 연결 ID 기억 · 작업 전 · 배치 시도마다 · 끝 확인 · 해제 실패 연결 폐기. **확인과 커밋 사이 창**: 배치 시작 전 확인이라 그 직후 잠금을 잃으면 그 배치 하나는 커밋까지 간다(정기 파기와 같은 받아들인 위험) — 잠금은 상호 배제를 「배치 단위로 대체로」 보장할 뿐이다 |
| 재시도 · 실패 · 재개 | 1205 · 1213 최대 3번 · 실패 뒤 작업 중단 · 같은 명령 재실행 |
| 남은 대상 · 종료 코드 | 실행 끝 남은 대상 > 0 이면 4. dry-run 의 0 은 「읽기 성공」이며 `execute_ready` 줄과 따로 읽는다 |
| 출력 | 표 이름 · 건수 · 고정 코드 · 예외 종류 이름만(모든 예외 경로 포함). DB 이름은 나온다(운영 DB 이름 — 비밀 아님). 접속 URL · 비밀번호 · SQL 원문 · 개인 식별자 없음 |
| 관찰(수정 불요) | 실행 뒤 남은 대상 읽기가 DB 오류로 실패하면 잠금 해제 문장을 보내지 않고 잠금 연결을 폐기한다(획득 뒤 해제 확인 전까지 폐기 대상) — 서버가 잠금을 푼다 · 코드 4. 단계 중 SQLAlchemy 밖 예외(코드 결함)는 결과 줄 없이 코드 4 로 끝난다 — 재실행 · dry-run 으로 남은 행을 본다 |

결함 · 수정: 없음(제품 코드 무변경).

### 13-2. 운영 확인이 필요한 점
- **12/31 보유 기한과 1/1 실행 기준 시각**: 약관(`website/src/data/terms.ts`)은 회원 · 분석 · 설문 · 문의를 「2026년 12월 31일까지」 보유한다고 하고,
  종료 공지는 「1월 1일(금) 전체 파기」라고 한다. CLI 는 승인된 기준 시각(2027-01-01 00:00 KST) **이후에만** 실행되므로 DB 삭제는 1월 1일 새벽에
  이루어지고, 그 몇 시간 동안 데이터가 남는다. 기준 시각은 바꾸지 않았다 — 이 차이를 공지 문구와 맞출지 PM 이 확인한다.
- 실행 승인: Phase A 실행 · Phase C 실행 각각 PM 승인(CLI 는 확인 못 함), Phase B 완료 기록, Q0 관리자 접근 재확인.
- 종료 파기 직전 수동 스냅숏을 만들지 않는다(B-D5). RDS 자동 백업은 보존 기간(30일)이 지나야 사라진다 — 만료 확인(BE).
- DB 밖 자료(§10) · 서비스 정지(§7-2 · §7-6) 담당은 그대로. Caddy 정적 410 은 별도 운영 후속. FE 확인은 12/07 에 받았다(§14) — 남은 것은 운영 응답 시간 확인.
- 진단 SQL 은 전용 mysql 세션에서(읽기 전용이 세션 끝까지 남는다). 오탐 · 미탐은 §8.

### 13-3. 전체 회귀
격리 MySQL 3308(8.0.46) · 러너 preflight 통과 · 기준 `13192daf` 위 새 파일 7개. 한 번에 통과(실패 0 — 재실행 없음).

| 항목 | 결과 |
|---|---|
| MySQL 제외 전체 | 3849 통과 · 555 건너뜀(MySQL 전용 · 환경) · 실패 0 |
| Alembic | heads · upgrade · current · check 모두 0 · head `4efc37c15f8c` · 표 31 · 트리거 2 |
| MySQL 포함 전체 회귀 | 수집 4404(= 본 4397 + 온보딩 7, 중복 · 누락 0) → 본 4392 통과 · 5 건너뜀 · 실패 0(46분 56초) · 온보딩 7 통과 · 끝난 뒤 남은 표 없음 |
| 건너뜀 5 | Windows 심볼릭 링크 1 · 비공개 나주 번들 1 · 웹사이트 옛 공지 배열 제거 3 — 이전 회귀와 같은 환경 사유 |
| ruff check | 통과 |
| ruff format --check | 새 파일 4개 통과. 저장소 전체로는 9개가 「다시 포맷」 — 모두 main 에 이미 있는 파일(#232 기준에서도 같은 9개), 범위 밖이라 손대지 않음 |
| pip check · 라이선스 가드 · git diff --check | 통과(새 파일 끝 공백 없음) |
| 호스트 | 회귀 내내 mysqld 유지(중단 0) · 남은 물리 메모리 최저 516MB |
| MySQL 포함 합계 | 수집 4404 · 통과 4399 · 건너뜀 5 · 실패 0 |

검증 요약(12/04): 새 단위 73 통과 · 종료 파기 MySQL 20 통과(깨끗한 재실행 — 앞선 두 실행의 실패와 시험 쪽 수정은 §11-2) ·
기존 MySQL 묶음 150 통과(44 + 13 + 19 + 23 + 10 + 31 + 10). 1205 는 실제 재현, 1213 은 주입. 잠금 유실은 연결 KILL 로 재현.
저장소 전체 `ruff format --check` 는 **통과하지 않는다**(기존 9개 — 기준과 같음, 새 Python 파일 4개는 통과).

## 14. 프런트엔드 종료 화면 확인 · 최종 정지 수용 기준

### 14-1. [FE 보고 12/07 — 백엔드 · 운영에서 확인하지 않음]
- API 가 없어도(연결 실패 · 오류 응답) FE 는 서비스 종료 화면을 표시한다 — §13-2 의 「FE 확인」 대기 항목은 이것으로 닫는다.
- API 요청이 **응답 없이 걸리면** 플레이 화면이 약 8초 동안 비어 있다가 종료 안내를 표시한다.
- FE 요청: 최종 API 정지 뒤 요청은 **바로 실패**해야 한다(연결 거부 · HTTP 502 등). 응답 없이 걸린 채로 두지 않는다.

이 내용은 FE 보고다. 백엔드 · 운영 검증이 아니며 이 작업에서 FE 코드는 보거나 바꾸지 않았다.

### 14-2. 지연 가능성 검토 [개발 검증 — 저장소 문서만]
- 저장소에는 Caddyfile 이 없고, 배포 문서(`deployment_login_readiness.md` · `docs/서버세팅/왜곡_서버세팅_동선_1105.md`)는
  `reverse_proxy 127.0.0.1:8000` 만 적는다. **연결 시간 제한 · upstream 재시도(`lb_try_duration` · `lb_retries`) · 상태 검사 · Caddy 버전은 문서에 없다**
  — 운영 설정을 보지 않고는 즉시 실패를 단정하지 않는다.
- 즉시 실패를 깨뜨릴 수 있는 경우(운영 확인 대상):
  - Caddy 에 재시도 기간 · 상태 검사가 설정돼 있으면 멈춘 upstream 에도 그 기간만큼 기다린 뒤 502 가 날 수 있다.
  - `systemctl stop` 진행 중(최대 `TimeoutStopUSec=90s`)에는 처리 중이던 요청이 끝나지 않고 걸려 있을 수 있다 — 확인은 정지 완료(`MainPID=0`) 뒤에 한다.
  - Caddy 자체 · EC2 를 멈추거나 보안 그룹에서 포트를 막으면(패킷 버림) 연결 거부가 아니라 **응답 없는 대기**가 된다 — 이 방식으로 끄지 않는다.
  - `Restart=always` 로 의도치 않게 다시 뜨면 요청이 실제 API 로 간다 — `mask` 와 재시작 없음 확인(§7-6).
- 정지만으로 즉시 실패가 보장된다고 가정하지 않는다. 실제 응답 시간은 §14-3 에서 관측해 기록한다.

### 14-3. 최종 운영 확인 [운영 조치 — 영구 정지(§7-6) 뒤, 아직 하지 않음]
| 항목 | 기대 · 기록 |
|---|---|
| API · 로비 정지 | `systemctl is-active waegok-api waegok-lobby` → `inactive` 둘 · `MainPID=0` 둘 · `is-enabled` → `masked` |
| 의도치 않은 재시작 없음 | 일정 시간 뒤 다시 봐도 `inactive` · `MainPID=0`, journal 에 정지 뒤 시작 줄 없음(있음/없음만) |
| 외부 API 요청 즉시 응답 | 외부(관리자 PC 등)에서 대표 API 경로 · `site/status` · OPTIONS 사전 요청에 응답 코드 · **응답 시간**(`curl -w '%{http_code} %{time_total}'`) 기록. 기대: 정적 410/200 또는 즉시 502 · 연결 거부. 응답 없는 대기는 불합격 |
| 브라우저 종료 화면 | 실제 브라우저로 홈 · 플레이 화면 → 약 8초 대기 없이 종료 화면이 나오는지, 체감 · 측정 시간 기록 |
| 앱 DB 쓰기 없음 | §7-3 같은 계정 연결 0 · Phase D dry-run 대상 21표 0 유지(확인 전후 건수 같음) |

불합격이면(대기 발생) 원인(Caddy 재시도 · 상태 검사 등)을 찾아 §9 정적 410 또는 즉시 502 로 바꾸는 것을 PM 이 결정한다 — 서비스 재개는 하지 않는다.
