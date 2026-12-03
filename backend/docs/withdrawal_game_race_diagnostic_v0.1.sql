-- =====================================================================================================
-- 회원 탈퇴 ↔ 진행 중인 게임 쓰기 경합(SEC-005 / INT-001) — 운영 영향 확인용 읽기 전용 SQL v0.1 (STEP 22-2, 12/03 초안)
--   **실행하지 않았다.** PM 승인 비공개 경로(SSM · CloudShell → mysql)에서만, 한 접속에서 차례로. 공개 Actions 금지.
--   결과는 건수만 낸다 — 회원 id · 회차 id · 이메일 · 입력 원문 · 해시 값은 내지 않는다.
--
-- 판정 근거(격리 MySQL 재현 · 회귀 `tests/test_withdrawal_game_race_mysql.py`, 설계 `docs/withdrawal_game_race_design_v0.1.md`):
--   * 탈퇴는 그 시점 회원 회차의 `submit_answer.answer` · `npc_turn.message_sha256` 을 null 로 바꾼다. 그러므로 탈퇴 회원 회차에 이 값이
--     남아 있으면(Q1) **정책 위반 가능성**으로 보고 원인을 따로 확인한다. 탈퇴 뒤 쓰기(이 경합)가 가장 유력한 원인이지만 **자동 증거는
--     아니다** — 이 null 처리가 배포되기 전에 끝난 탈퇴, 수동 운영 처리, 다른 결함으로도 남을 수 있다. 건수만 보고 사람이 판단한다.
--   * 시각 비교(Q2 · Q3 · Q4)는 순서 B(탈퇴가 먼저 끝남)만 확실히 잡는다. 순서 C(탈퇴 잠금을 기다림)에서는 게임 쪽이 시각을 잠금
--     대기 **전에** 잡아(`created_at` · `transferred_at`) 탈퇴 시각보다 이를 수 있다 — 0 이어도 「없음」의 증명이 아니다. 거꾸로
--     탈퇴 직전의 정상 요청은 걸리지 않는다(Q4 의 「앞 1분」은 후보일 뿐이다).
--   * 경합 창은 「인증 뒤 ~ 게임 commit」 전체다(NPC 계산 · 느린 요청 포함) — 수십 ms 로 가정하지 않는다.
--   * STEP 22 수정 배포 뒤에는 새 경합이 생기지 않는다. 배포 시각 이후 Q1~Q4 가 늘면 다른 원인을 찾는다.
-- =====================================================================================================
SET SESSION TRANSACTION READ ONLY;
SET SESSION MAX_EXECUTION_TIME = 60000;
START TRANSACTION READ ONLY;

-- Q0. 범위 — 탈퇴 회원 수와 그 회원 소유 회차 수
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  COUNT(DISTINCT u.id) AS withdrawn_members,
  COUNT(p.id)          AS sessions_of_withdrawn_members
FROM app_users u
LEFT JOIN play_sessions p ON p.owner_user_id = u.id
WHERE u.deleted_at IS NOT NULL;

-- Q1. 탈퇴 회원 회차에 남은 사용자 입력(시각 무관 — 탈퇴가 지웠어야 할 값). 0 이 아니면 정책 위반 가능성 — 원인 확인 대상
--     (감사 경로 A 원문 답 · B 메시지 해시가 유력하지만 자동 증거는 아니다, 머리말 참조)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  SUM(e.interaction_type = 'submit_answer'
      AND JSON_EXTRACT(e.payload_json, '$.answer') IS NOT NULL
      AND JSON_TYPE(JSON_EXTRACT(e.payload_json, '$.answer')) <> 'NULL')            AS answers_left,
  SUM(e.interaction_type = 'npc_turn'
      AND JSON_EXTRACT(e.payload_json, '$.message_sha256') IS NOT NULL
      AND JSON_TYPE(JSON_EXTRACT(e.payload_json, '$.message_sha256')) <> 'NULL')    AS message_hashes_left
FROM interaction_events e
JOIN play_sessions p ON p.id = e.play_session_id
JOIN app_users u ON u.id = p.owner_user_id
WHERE u.deleted_at IS NOT NULL;

-- Q2. 탈퇴 시각 뒤에 만들어진 이벤트(개인 입력 없는 hint · auto · 이동 · 조사 포함) — 순서 B 만 확실
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  e.interaction_type,
  COUNT(*) AS events_after_withdrawal
FROM interaction_events e
JOIN play_sessions p ON p.id = e.play_session_id
JOIN app_users u ON u.id = p.owner_user_id
WHERE u.deleted_at IS NOT NULL AND e.created_at > u.deleted_at
GROUP BY e.interaction_type;

-- Q3. 탈퇴 시각 뒤에 만들어진 탈퇴 회원 소유 회차(경로 C) — 순서 B 만 확실
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  COUNT(*) AS sessions_created_after_withdrawal
FROM play_sessions p
JOIN app_users u ON u.id = p.owner_user_id
WHERE u.deleted_at IS NOT NULL AND p.created_at > u.deleted_at;

-- Q4. 탈퇴 회원에게 간 승계(경로 D). 탈퇴 시각 뒤 · 앞 1분 안을 나눠 센다(앞쪽은 순서 C 후보 — 사람이 판단)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  SUM(t.transferred_at > u.deleted_at)                                                AS transfers_after_withdrawal,
  SUM(t.transferred_at <= u.deleted_at
      AND t.transferred_at > u.deleted_at - INTERVAL 1 MINUTE)                        AS transfers_within_1min_before
FROM guest_session_transfers t
JOIN app_users u ON u.id = t.app_user_id
WHERE u.deleted_at IS NOT NULL;

ROLLBACK;
