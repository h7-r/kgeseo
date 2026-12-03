# 회원 탈퇴 ↔ 진행 중인 게임 쓰기 경합 — 설계 · 검증 v0.1 (STEP 22, 12/03)

감사 SEC-005(보안) · INT-001(무결성)의 후속이다. 회원이 탈퇴하는 순간 이미 인증을 마친 그 회원의 게임 요청이 탈퇴 뒤에 데이터를
남기던 결함을 재현(22-2)하고, 기존 `ensure_member_for_write` 를 다시 써서 막았다(22-3). 검증은 격리 MySQL 3308 에서만 했다(22-4).
운영 DB 는 보지 않았다. 운영 영향 확인 SQL 은 따로 두고 실행하지 않았다(§7).

## 1. 범위

- 대상 경로(회원 주체일 때만): 상호작용(`POST /play-sessions/{id}/interactions` — 입력 · 조사 · 이동 · 선택 · 완료 · 단서 조합 모두),
  힌트(`/hints`, 호환 별칭 `/puzzles/{puzzle_id}/hints`), NPC 턴(`/npc/turns`, `player_message` · `auto`), 회원 회차 생성
  (`POST /play-sessions`), 로그인 뒤 게스트 진행 승계(`auth._establish_login` → `guest_session.transfer_guest_to_user`).
- 그대로인 것: 게스트 요청(확인하지 않는다, §5-2 로 확인), API 응답 계약, FE, 탈퇴 처리 자체(`account_withdrawal`).
- 이미 보호되던 것(이번에 바꾸지 않음): 게임 저장(PR #228) · 캐릭터 · 아이템 · 문의 쓰기(`ensure_member_for_write`), 로그인
  `start_session`(회원 행 배타 잠금 뒤 탈퇴 재확인), 비밀번호 변경 · 찾기, 탈퇴 뒤 새 요청(로그인 세션 행이 지워져 인증 단계에서 401).
- HTTP 에 연결되지 않은 이벤트 쓰기 서비스 두 개(`npc.process_npc_request`, `npc_suggestion_events.record_suggestion_event`)는
  이번 범위 밖이다. HTTP 에 연결할 때 같은 확인을 넣어야 한다(§6).

## 2. 재현(수정 전 main `32ede431`, 12/03 STEP 22-2)

### 2-1. 방법

- 실제 라우터 · 쿠키 주체 · 소유권 · Origin 검사(`real_play_auth`), 실제 `withdraw_member` 를 다른 트랜잭션에서 부른다. 계정 · 답 ·
  메시지는 가상 값(`가상-탈퇴경합-답` 등)이다.
- 멈춤은 sleep 이 아니라 비동기 gate 다 — 라우트의 서비스 호출 앞(인증 뒤), 쓰기 트랜잭션의 `after_flush`(잠금을 다 쥔 채 commit 전),
  탈퇴의 `before_commit`. 모든 대기는 30초 상한.
- 「막혔다」의 근거: 그 문장이 실행 중(cursor execute 가 돌아오지 않음)인 채 상대가 gate 에 서 있는 동안 1초 넘게 남아 있다.
  `performance_schema.data_lock_waits` 는 시험 계정 권한이 없어 읽지 못했다(`unavailable(OperationalError)`).
- 순서: A 게임이 먼저 잠금을 쥠 → 탈퇴 / B 인증 뒤 멈춤 → 탈퇴 commit → 게임 계속 / C 인증 뒤 멈춤 → 탈퇴가 잠금을 쥔 채 commit 전 →
  게임 계속(막힘 확인) → 탈퇴 commit.

### 2-2. 결과 — 18/18 통과(「취약한 동작」을 기대값으로), 결함 확인 12 경우(B · C)

| 경로 | A | B | C |
|---|---|---|---|
| 상호작용 `submit_answer` | 200, 탈퇴가 답을 null 로(정상) | 200, **가상 원문 답이 남음** | 200, **원문 답이 남음** |
| NPC `player_message` | 200, 해시 null(정상) | 200, **`message_sha256` 남음** | 200, **해시 남음** |
| NPC `auto` | 200 | 200, **탈퇴 회원 회차에 새 이벤트** | 같음 |
| 힌트 | 200 | 200, **새 `unlock_hint` 이벤트** | 같음 |
| 회원 회차 생성 | 201 | 201, **탈퇴 회원 소유의 새 회차** | 같음 |
| 게스트 승계 | 200 | 200, **게스트 회차 2개가 탈퇴 회원에게 넘어감, 승계 기록, 게스트 폐기, 게스트 쿠키 지움** | 같음 |

막힌 문장(근거): A 에서 탈퇴는 이벤트 4경로에서 `SELECT interaction_events … FOR UPDATE`, 생성 · 승계에서 `SELECT app_users … FOR UPDATE`
에서 기다렸다. C 에서 게임은 이벤트 4경로에서 `INSERT INTO interaction_events`, 생성에서 `INSERT INTO play_sessions`(회원 FK),
승계에서 `UPDATE play_sessions`(소유 변경)에서 기다렸다 — 그리고 탈퇴가 끝나자 그대로 썼다.

로그(저장소 밖, 격리 3308 하네스의 로그 디렉터리): `file_20261203_113154_test_withdrawal_game_race_mysql.log`(18 passed).
첫 실행 `file_20261203_112421_…`(12 passed · 6 failed)은 시험의 막힘 기대값이 감사 가정(§3-1)을 따라 틀렸던 것이고, 고친 뒤 위 결과다.

## 3. 감사 가정 정정

1. **실제 잠금 대상.** 탈퇴의 회차 공유 잠금 `SELECT play_sessions.id … WHERE owner_user_id = ? FOR SHARE` 는 `owner_user_id` 색인만 읽는
   덮는 색인 읽기라 InnoDB 가 **보조 색인 행 · 간격에만** 공유 잠금을 건다(회차 기본 키 행은 잠그지 않는다). 그래서 게임의 회차
   `FOR UPDATE`(기본 키)와 부딪치지 않는다. 「I4 가 W3 를 기다린다」는 가정은 틀렸다. 수정 전 순서를 정한 것은 탈퇴의 이벤트
   `FOR UPDATE`(play_session_id 색인 범위 next-key)와 게임의 이벤트 INSERT(삽입 의도)였다 — 그마저 기다린 뒤 쓰기를 막지 않았다.
2. **NPC 재전송 기록 행.** `npc_turn_requests` 를 쓰는 저장소(`build_npc_turn_idempotency_store`)는 HTTP 호출처가 없다. 실제 NPC
   요청은 `interaction_events` 한 줄만 쓴다. 감사의 「탈퇴 뒤 재전송 기록 행이 남는다」는 지금 경로에 해당하지 않는다.
   (또 감사 시점 main `32ede431` 의 NPC `player_message` 는 회차 행을 잠그지 않았다 — PR #230(`9ab398a0`)의 활동 UPDATE 가 처음으로
   회차 행을 배타 잠금한다. 그 UPDATE 만으로는 막지 못한다: 탈퇴가 회차 행을 잠그지 않으므로(§3-1) 기다리지 않고 쓴다.)
3. **경합 창의 길이.** 「인증 뒤 ~ 게임 commit」 전체다. NPC 계산(생성 포함) · 느린 요청 · 잠금 대기(C 에서는 `innodb_lock_wait_timeout`
   기본 50초까지)가 모두 들어간다. 수십 ms 로 가정하지 않는다.
4. **시각 비교 진단의 한계.** 게임 쪽은 `created_at` · `transferred_at` 을 잠금 대기 **전에** 잡는다. 그래서 C 순서의 쓰기는 탈퇴 시각
   (`deleted_at`)보다 이른 시각으로 남을 수 있다 — 시각 비교는 B 만 확실히 잡고, 0 건이 「없음」의 증명이 아니다(§7).
5. **로그인 commit 과 HTTP 응답.** 로그인은 `start_session` 이 먼저 commit 하고(`auth._establish_login`), 그 뒤 별도 트랜잭션에서
   승계한 다음에야 응답을 보낸다. 그 사이 탈퇴가 끝나면 응답은 200 이지만 그 세션 쿠키는 이미 지워진 세션이다(다음 요청 401).
   이것은 기존 동작이고 이번에 바꾸지 않았다(§4-3).

## 4. 수정

### 4-1. 원칙

- 기존 `user_session.ensure_member_for_write` 를 그대로 쓴다: `SELECT app_users.deleted_at IS NULL … FOR SHARE` — 잠금 읽기라 요청 앞의
  스냅숏 · ORM 캐시가 아니라 **최신 커밋 값**을 본다. 탈퇴했으면 `WithdrawnAccountError`.
- 회원 주체일 때만 부른다(`play_principal.member_user_id` — 게스트는 None). 쓰기와 **같은 트랜잭션**에서, 그 쓰기의 다른 잠금보다
  **먼저** 부른다. 탈퇴(회원 배타 → 데이터 표) · 로그인(회원 배타 → 세션)과 같은 방향으로 맞췄다. 이것은 확인한 잠금 순서(§4-2)와
  시험한 조합(§5)에 대한 주장이다 — 모든 조합에서 교착이 없다는 증명은 아니다(§6 「잠금 순서의 한계」).
- 탈퇴가 먼저 회원 행을 쥐었으면 게임은 기다렸다가 탈퇴를 보고 아무것도 쓰지 않는다. 게임이 먼저면 탈퇴가 그 commit 을 기다렸다가
  방금 쓴 입력(원문 답 · 메시지 해시)까지 지운다.
- 느린 NPC 계산(생성 · 재계산) 동안에는 회원 잠금을 쥐지 않는다.

### 4-2. 경로별 위치와 최종 잠금 순서

| 경로 | 확인 위치 | 최종 잠금 순서(게임) |
|---|---|---|
| 상호작용 | `interaction.process_interaction` 첫 문장(세션 `FOR UPDATE` 전) | 회원(S) → 회차(X) → [활동 · 상태 UPDATE] → 이벤트 INSERT |
| 힌트 | `hint.unlock_hint` 첫 문장(세션 `FOR UPDATE` 전) | 회원(S) → 회차(X) → [잔액 · 활동 UPDATE] → 이벤트 INSERT |
| NPC `player_message` | `npc_turn_service` 3단계, 마지막 계산 · 재계산 **뒤**, `touch_play_session` · 이벤트 INSERT **전** | 승인 · 게시(S) → 회원(S) → 회차(X, 활동 UPDATE) → 이벤트 INSERT |
| NPC `auto` | 3단계, 승인 · 게시 공유 잠금 뒤 · 회차 `FOR UPDATE` 전 | 승인 · 게시(S) → 회원(S) → 회차(X) → [규칙 계산] → 이벤트 INSERT |
| 회원 회차 생성 | `play_session.create_play_session`, 게시 확인 뒤 · INSERT 전(게스트 확인과 같은 자리) | 게시(S) → 회원(S) → 회차 INSERT(회원 FK S) |
| 게스트 승계 | `guest_session._transfer`, 게스트 `FOR UPDATE` 바로 뒤 · 소유 변경 전 | 게스트(X) → 회원(S) → 회차 소유 UPDATE → 승계 기록 INSERT |

탈퇴: (요청 게스트 X) → 회원(X) → 로그인 수단(X) → 회차 owner 색인(S) → 이벤트 범위(X) → 삭제 · 비식별화 → commit.
로그인 `start_session`: 회원(X, last_login UPDATE + 탈퇴 재확인) → 세션 INSERT → commit, 그 뒤 승계(별도 트랜잭션).

- 승인 · 게시 행은 탈퇴가 잠그지 않으므로 NPC 의 「승인 · 게시 → 회원」 순서는 탈퇴와 엇갈리지 않는다. 승인 · 게시 쓰기는 회원 행을
  배타로 잠그지 않는다.
- NPC `auto` 는 회원 공유 잠금을 쥔 채 규칙 계산(이벤트 다시 읽기 · `decide`)을 한다 — 생성 모델을 부르지 않는 짧은 계산이다.
- 재전송: 상호작용 · 힌트는 확인이 세션 잠금 앞이라 같은 `client_event_id` 재전송도 확인을 지난다(탈퇴했으면 401, 쓰기 없음).
  NPC 재전송(1단계 저장 응답)은 쓰지 않으므로 확인하지 않는다. `IntegrityError` 뒤의 재전송 분기도 쓰지 않는다.
- NPC 교착(1213) 재시도는 한 번의 시도 전체를 되풀이하므로 확인도 다시 한다. `WithdrawnAccountError` 는 재시도하지 않는다.

### 4-3. 응답 · 승계 계약

- 플레이 API: 기존 401 `{"detail": "Play session cookie required."}`(`Cache-Control: no-store`) — 쿠키 주체가 없을 때와 같다
  (`play_principal.play_login_required`). 새 오류 코드는 없다. FE 는 이 401 을 이미 「거절(재시도 없음)」으로 다룬다.
- 승계: 탈퇴했으면 `_transfer` 가 던지고 `tx.begin()` 이 **전체를 되돌린다** — 게스트 회차 · 소유 · 쿠키 그대로, 승계 기록 없음,
  게스트 폐기 없음. `transfer_guest_to_user` 는 이 경우 경고 로그(토큰 · id 없음)만 남기고 쿠키를 지우지 않는다. 로그인 응답 정책은
  그대로(200)다 — 응답의 세션 쿠키가 이미 무효일 수 있다는 기존 가능성(§3-5)을 문서로만 남긴다.

### 4-4. 바꾼 파일

- `app/services/play_principal.py` — `play_login_required()`(기존 401 을 한곳에서), `member_user_id()`.
- `app/services/interaction.py` · `external_interaction.py` · `hint.py` · `npc_turn_service.py` · `play_session.py` · `guest_session.py` — §4-2.
- `app/api/v1/interactions.py` · `hints.py` · `npc.py` — 같은 `require_play_session_owner` 의존성으로 주체를 받아(요청당 한 번 실행)
  `member_user_id` 를 넘기고, `WithdrawnAccountError` 를 401 로. `play_sessions.py` — 생성의 `WithdrawnAccountError` 를 같은 401 로.
- `app/services/user_session.py` — `ensure_member_for_write` 설명만.
- 시험: `tests/conftest.py`(예전 시험의 소유 확인 대역이 게스트 주체를 돌려주게), `tests/test_withdrawal_game_race_mysql.py`,
  `tests/test_withdrawal_game_guard.py`.

## 5. 검증(STEP 22-4, 격리 MySQL 3308)

### 5-1. 경합 18 경우(고정 기대값 — 취약한 동작으로는 통과하지 않는다)

| 경로 | A(게임 먼저) | B(탈퇴 먼저 commit) | C(게임이 탈퇴 잠금 대기) |
|---|---|---|---|
| 상호작용 | 200, 탈퇴가 답 null | 401, 이벤트 없음, 회차 행 그대로 | 401, 같음 |
| NPC player | 200, 탈퇴가 해시 null | 401, 같음 | 401, 같음 |
| NPC auto | 200(탈퇴 전 확정) | 401, 같음 | 401, 같음 |
| 힌트 | 200(탈퇴 전 확정) | 401, 같음(잔액 · 단계 그대로) | 401, 같음 |
| 회원 회차 생성 | 201(탈퇴 전 생성) | 401, 새 회차 없음 | 401, 같음 |
| 게스트 승계 | 200, 탈퇴 전 승계 · 게스트 폐기 · 쿠키 지움 | 200 로그인, 승계 되돌림 · 게스트 회차 · 소유 · 쿠키 그대로 · 게스트로 계속 플레이 200 | 같음 |

- 「회차 행 그대로」= `last_played_at` · `updated_at` · 힌트 잔액 · 도움 수 · `state_json` · 소유자 · 이벤트 수가 모두 요청 전과 같다.
- 막힌 곳(근거): A 는 6경로 모두 탈퇴가 `SELECT app_users … FOR UPDATE` 에서, C 는 6경로 모두 게임이 `SELECT app_users.deleted_at IS NULL …
  FOR SHARE` 에서 기다렸다. A 에서는 다른 접속의 `NOWAIT` 시도로 게임이 회원 행 공유 잠금을 쥐고 있음도 확인했다(배타 실패 · 공유 성공).
- 모든 경우 탈퇴는 끝났고(`deleted_at` 기록, 로그인 세션 0), B · C 승계에서 로그인 응답의 세션 쿠키로 `/me` 는 401 이다(기존 동작).

### 5-2. 추가 확인

- 게스트: 생성 · 상호작용 · 힌트 · NPC player · auto 모두 200/201, 실행한 문장 중 `app_users` 0.
- NPC 계산 중 회원 잠금 없음: `run_player_message_turn`(생성 포함) 호출 시점마다 다른 접속의 `FOR UPDATE NOWAIT` 가 성공하고, 확인 뒤에만
  실패한다 — 재계산 경로(확정 트랜잭션에서 승인 근거가 바뀐 경우)에서도 같다.
- 같은 회원 동시 쓰기: 상호작용이 회원 공유 · 회차 배타 잠금을 쥔 채 멈춘 동안 같은 회원의 새 회차 생성이 끝난다.
- 로그인 겹침: 게임이 먼저면 로그인이 `UPDATE app_users`(last_login)에서, 로그인이 먼저면 게임이 회원 공유 잠금에서 기다렸다가 둘 다 성공(이 두 순서에서 교착 오류 없음).
- 단위: 상호작용 · 힌트가 회원 확인 → 세션 잠금 순서이고, 탈퇴면 세션을 건드리지 않고 되돌린다. 게스트는 확인하지 않는다. NPC 는
  `WithdrawnAccountError` 를 재시도하지 않는다. 승계 실패(탈퇴 · 그 밖)는 쿠키를 지우지 않는다.

### 5-3. 시험 수 · 로그

기준: main `9ab398a0`(PR #230 merge) 위 수정본. 로그는 모두 저장소 밖(격리 3308 하네스의 로그 디렉터리)에 있고 저장소에는 넣지 않는다.

- 경합 회귀 `test_withdrawal_game_race_mysql.py`: **24 passed**(18 경우 + 게스트 1 + NPC 계산 2 + 같은 회원 1 + 로그인 겹침 2) —
  `file_20261203_133257_test_withdrawal_game_race_mysql.log`.
- 기존 MySQL 시험(파일마다 preflight): 소유권 12 · NPC 재전송 22 · NPC 케이스 승인 7 · NPC auto 선택 8 · NPC 제안 기록 3 · 힌트 API 9 ·
  힌트 잔액 10 · FE 연동 계약 7 · 활동 기록(PR #230) 8 · 탈퇴 9 · 게임 저장 탈퇴 경합(PR #228) 1 · 최근 로그인 4 · 게스트 회차 파기(PR #230)
  23 · 활동 백필(PR #230) 19 = **152 passed, 실패 0** — 요약 `step22_focused_summary_20261203.txt`, 개별 로그 `file_20261203_1335*~1348*`.
- MySQL 제외 집중 시험 19 파일: **482 passed** — `unit_20261203_step22_focused_final.log`.
- 정적 검사: ruff check · format, `git diff --check` 통과. 전체 회귀는 §9(STEP 22-5).
- 수정 과정 기록: 같은 회원 동시 쓰기 시험의 첫 형태(두 회차에 상호작용 둘)는 둘째 이벤트 INSERT 가 첫째 commit 을 기다려 실패했다.
  회원 확인을 뺀 채 다시 돌려도 같아 수정과 무관한 기존 동작으로 판정하고(§6), 시험을 회원 행만 보는 형태로 바꿨다.

## 6. 남은 위험 · 관찰

- **잠금 순서의 한계.** 확인한 것은 §4-2 의 순서와 §5 의 조합(탈퇴 × 6경로 × A/B/C, 로그인 × 게임 두 순서, 같은 회원의 상호작용 ×
  회차 생성, 게스트 경로)뿐이다. 그 밖의 조합 — 같은 회원의 여러 경로가 동시에 탈퇴 · 로그인과 셋 이상 겹치는 경우, 관리자 쓰기(게시 ·
  승인 · 회원 관리)와의 겹침, 보존 기한 파기(PR #230)와의 겹침 — 은 코드 읽기로 순환을 찾지 못했을 뿐 시험하지 않았다. 교착이 나면
  InnoDB 가 한쪽을 1213 으로 되돌린다(NPC 는 재시도, 그 밖은 기존과 같은 500 — 쓰기는 남지 않는다).
- **잠금 대기 시간.** 탈퇴 트랜잭션이 길면 겹친 게임 요청은 회원 행에서 기다린다. `innodb_lock_wait_timeout`(기본 50초)을 넘기면 1205
  → 기존과 같은 500 이다(쓰기 없음). 탈퇴는 짧은 트랜잭션이라 실제 위험은 낮다.
- **NPC auto 의 회원 공유 잠금 보유.** 규칙 계산 동안 쥔다. 같은 회원의 로그인 · 탈퇴(배타)는 그동안 기다린다 — 계산이 짧아 받아들였다.
- **이벤트 INSERT 끼리의 대기(수정 전부터).** 같은 회원의 서로 다른 회차라도 한 요청이 `interaction_events` INSERT 뒤 commit 전이면
  다른 회차의 이벤트 INSERT 가 기다리는 경우를 관찰했다(회원 확인을 빼도 같다 — 회원 행과 무관). 잠금 대기일 뿐 결과는 바뀌지 않는다.
  잠금 대상은 `performance_schema` 권한이 없어 확인하지 못했다. 이번 범위 밖, 기록만 한다.
- **HTTP 미연결 이벤트 쓰기.** `npc.process_npc_request` · `npc_suggestion_events.record_suggestion_event` 는 확인이 없다. 연결할 때 같은
  자리(세션 잠금 전)에 `ensure_member_for_write` 를 넣는다.
- **이미 무효인 로그인 쿠키.** 로그인 commit 과 응답 사이에 탈퇴가 끝나면 200 과 무효 쿠키가 간다(기존). FE 는 다음 요청의 401 로 로그아웃
  상태가 된다. 응답 정책을 바꾸려면 별도 결정이 필요하다.
- **운영 과거 데이터.** 수정 전 경합으로 남았을 수 있는 값은 §7 로만 센다. 지우거나 고치는 것은 별도 승인 범위다.

## 7. 운영 영향 확인 SQL(실행하지 않음)

`docs/withdrawal_game_race_diagnostic_v0.1.sql` — 읽기 전용 · 건수만. 승인된 비공개 경로에서만 실행한다.

- Q1(탈퇴 회원 회차에 남은 원문 답 · 메시지 해시)은 시각과 무관한 지표지만 **정책 위반 가능성**일 뿐 탈퇴 뒤 쓰기의 자동 증거가 아니다
  (null 처리 배포 전 탈퇴 · 수동 처리 · 다른 결함으로도 남을 수 있다).
- Q2~Q4(시각 비교)는 순서 B 만 확실히 잡는다(§3-4).

## 8. 최종 검토(STEP 22-5)

- **W-R01 잠금 순서 주장.** 코드 설명 · 이 문서에서 「교착이 생기지 않는다」류의 단정을 「같은 방향으로 맞췄다 + 검증 범위(§5) · 한계(§6)」로
  고쳤다. (`start_session` 설명의 기존 문장은 이번 변경이 아니라 그대로 두었다.)
- **W-R02 시험 전역 대역.** `tests/conftest.py` 의 `legacy_play_auth`(`real_play_auth` 표시가 없는 시험만)는 원래부터
  `current_play_principal` 을 늘 **게스트** 주체로 바꾼다 — 그 시험들에는 처음부터 회원 주체가 없다. 이번에 바뀐 것은
  `require_play_session_owner` 대역이 None 대신 게스트 주체를 돌려주는 것뿐이고(라우트가 주체를 받게 되어 None 이면 `AttributeError`),
  회원 확인을 건너뛰게 되는 회원 시험은 없다. 회원 주체를 쓰는 시험은 모두 `real_play_auth` 표시로 실제 쿠키 주체를 쓴다:
  `test_withdrawal_game_race_mysql` · `test_play_session_ownership_mysql` · `test_account_withdrawal_mysql` · `test_beta_events(_mysql)`
  (베타 이벤트는 자체 주체 대역, 게임 쓰기 경로 아님).
- **W-R03 NPC 재전송.** 재전송 분기(1단계 · `IntegrityError` 뒤)는 저장된 이벤트를 읽어 응답을 다시 만들고 rollback 한다 — INSERT ·
  활동 UPDATE · 그 밖의 쓰기가 없다. 탈퇴 전에 인증을 마친 재전송이 탈퇴 뒤에 오면: `auto` 는 저장된 NPC 응답(승인 대사 · 힌트 제안 —
  게임 콘텐츠, 사용자 입력 아님)을 돌려준다. `player_message` 는 탈퇴가 저장 해시를 null 로 바꿔 요청과 달라지므로 기존 규칙대로 409 다.
  이것은 기존 「읽기」 동작(같은 창의 회차 조회 · 단서 · 묶음 GET 과 같은 성격)이고 쓰기 경합 결함과 다르다 — 근거가 없어 범위를 넓히지
  않았다. 상호작용 · 힌트 재전송은 회원 확인이 세션 잠금 앞이라 탈퇴 뒤에는 401 이다(쓰기 없음, 수정 전에는 200 저장 응답).
- **W-R04 주체 전달.** 회원 id 는 쿠키 주체(`require_play_session_owner` → `current_play_principal`)에서만 나온다 — 상호작용 · 힌트(정식 ·
  별칭) · NPC 라우트가 같은 의존성 결과를 `member_user_id` 로 넘기고, `external_interaction` 은 그대로 `process_interaction` 에 넘긴다(그 앞의
  `_resolve_object_request` 는 잠금 없는 읽기뿐). 생성은 `owner_for_new_play_session(principal)` 의 소유자, 승계는 로그인이 확인한 계정 id.
  운영 호출처는 라우트 하나씩뿐이다(`process_npc_turn` 재시도 → `_process_npc_turn_once`, `transfer_guest_to_user` → `_transfer`).
  `scripts/verify_*.py` 의 `process_interaction` 직접 호출은 로컬 검증 도구(회원 주체 없음)라 기본값 None 그대로다.
- **W-R05 게스트 승계.** 회원 확인은 `async with tx.begin()` 안이라 실패하면 소유 변경 · 게스트 폐기 · 승계 기록이 모두 되돌려진다.
  `WithdrawnAccountError` 만 경고 로그로 따로 다루고, 그 밖의 DB 오류(잠금 대기 초과 등)는 기존 「승계 실패」 오류 로그 분기 그대로다 —
  둘 다 쿠키를 지우지 않는다. `WithdrawnAccountError` 는 `ensure_member_for_write` 만 던진다(회원 행이 없으면 던지지 않고 FK 오류 → 기존 분기).
  §5-1 B · C 에서 회차 행 전체 · 소유 · 게스트 폐기 없음 · 쿠키 · 이어서 게스트 플레이 200 을, 단위 시험에서 세 분기의 쿠키 처리를 확인했다.
- **W-R06 진단 SQL.** `SET SESSION TRANSACTION READ ONLY` + `START TRANSACTION READ ONLY` … `ROLLBACK`, 쓰기 문장 없음. 출력은 건수 ·
  합계와 Q2 의 `interaction_type`(분류 값)뿐 — 회원 id · 회차 id · 이메일 · 답 · 해시 값은 내지 않는다. 한계는 §7 · SQL 머리말. 실행하지 않았다.

## 9. 전체 회귀(STEP 22-5, 12/03)

기준: `9ab398a0` 위 수정본(커밋 전 작업 트리). 격리 3308(127.0.0.1, 8.0.46, 바이너리 로그 꺼짐), 실행 전 preflight 빈 스키마 확인.

| 단계 | 결과 |
|---|---|
| MySQL 제외 전체 | 4102 수집 = **3577 passed · 525 skipped · 0 failed** |
| 이관 | `alembic heads` = `4efc37c15f8c`(head 하나) · `upgrade heads` · `current` · `check` 모두 exit 0, 표 31 · 트리거 2 |
| 전체 회귀 1차(원래 기록) | 수집 4102 = ① 4095 + ② 7(중복 · 누락 0). ① **213 failed · 3877 passed · 5 skipped**, ② 실행 안 됨(러너가 끝난 뒤 DB 에 접속하지 못해 멈춤) |
| 전체 회귀 재실행(별도 기록) | ① **4090 passed · 5 skipped · 0 failed**, ② 온보딩 **7 passed** — 합계 4102 = 4097 passed + 5 skipped, 끝난 뒤 남은 표 없음 |
| 정적 검사 | ruff check · format, `pip check`(깨진 의존성 없음), `git diff --check` 통과. 의존성 변경 없음. 라이선스 검사(저장소 최상위 `tools/license-guard.mjs backend`, STEP 20-2C 와 같은 도구) 통과 — 3D 파일 0개. (22-5 보고 때는 `backend/` 안만 찾아 「해당 없음」으로 잘못 적었고, 22-6 제출 전 같은 도구로 돌려 바로잡았다.) |

건너뜀 5건은 환경 조건(비공개 묶음 경로 · 11/16 에 지운 공지 배열 · 심볼릭 링크)으로 이전 회귀와 같다.

### 9-1. 1차 실패 분석(재실행과 섞지 않는다)

- **212건 — 격리 MySQL 프로세스가 실행 중에 사라졌다.** 마지막 InnoDB 기록 14:28:08(KST). 그때 돌던 시험
  (`test_npc_publication_mysql::test_mysql_invalid_transitions_and_immutable_versions`)이 질의 중 연결을 잃었고(2013 · WinError 64),
  그 뒤 MySQL 시험은 모두 접속 거부(2003)였다. 서버 오류 로그에는 종료 · 충돌 기록이 없고(정상 종료 · SQL SHUTDOWN 은 기록된다),
  Windows 오류 보고 · 이벤트 로그에도 그 시각 기록이 없다. 시험 코드에 서버를 멈추는 동작은 없다. 같은 시간대 호스트 상태: 실제 메모리
  8GB 에 다른 큰 프로그램들이 함께 떠 있었고, 7분 전(14:21) 화면 드라이버 커널 이벤트(LiveKernelEvent 117 · 141)와 스토어 앱 갱신
  실패가 있었다. 재실행 중 30초 간격 기록에서 남은 가상 메모리가 377MB 까지 내려간 시점이 있었다(그때는 서버가 살아 있었다).
  **원인은 확정하지 못했다** — 호스트 메모리 부족이 가장 유력한 후보일 뿐이다. 다시 시작할 때 InnoDB 복구는 오류 없이 끝났고,
  중단된 시험이 남긴 격리 스키마(`test_npc_idem_kg`, 표 28 · 가상 값)는 러너 `reset` 으로 비운 뒤 preflight 를 통과했다.
- **1건 — `test_lobby_ticket_api::test_loadtest_ip_exemption_only_in_test_profile_and_keeps_account_limit`.** 서버가 사라지기 전(진행 42%)
  임시 폴더 파일 `os.replace` 가 `PermissionError [WinError 5]` 였다. 로비 코드 · 시험은 이번 변경과 무관하고(읽기는 `read_text` 로 열고
  닫는다), 같은 날 MySQL 제외 전체와 재실행에서는 통과했다. 다른 프로세스가 막 쓴 파일을 잠깐 열고 있던 것(실시간 검사 등)으로 보이나
  **확정하지 못했다**.
- 재실행은 원인 조치 없이 같은 명령을 다시 돌린 것이다 — 1차 결과를 대체하지 않고 따로 남긴다.

로그(저장소 밖, 격리 3308 하네스 로그 디렉터리): `nonmysql_20261203_135445.log`, 1차 `regression_20261203_135702_main.log` ·
`step22_regression_console_20261203.txt`, 재실행 `regression_20261203_144759_main.log` · `regression_20261203_144759_onboarding.log` ·
`step22_regression_rerun1_console_20261203.txt` · 호스트 기록 `step22_rerun1_host_watch_20261203.txt`.

### 9-2. 경합 근거(따로 보존)

- 수정 전 main `32ede431`: 재현 18/18(취약한 동작 기대값), 결함 확인 12 경우(§2).
- 수정본: 경합 · 확인 시험 24/24(§5-1 · §5-2), 기존 MySQL 집중 152 passed, MySQL 제외 집중 482 passed(§5-3). 전체 회귀 재실행에도 포함되어 통과했다.
- 최종 diff 뒤 바뀐 것은 설명 · 주석뿐이라(§8 W-R01) 추가 동시성 측정은 하지 않았다.
