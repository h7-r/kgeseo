-- =====================================================================================================
-- 게스트 정기 파기 — 운영 규모 확인용 읽기 전용 조회 v0.1 (STEP 20-2C-2B, 2026-12-01 세진 작성 · 미실행)
-- 설계: backend/docs/guest_data_retention_design_v0.1.md §12
--
-- 실행 원칙
--   * PM 이 승인된 비공개 경로(SSM 세션 · CloudShell → EC2 의 mysql 클라이언트)에서만 실행한다.
--     공개 GitHub Actions 로 실행하거나 결과를 붙이지 않는다(SEC-001).
--   * SELECT · 메타데이터 조회만. 모든 묶음은 READ ONLY 트랜잭션 안에서 돌리고 ROLLBACK 으로 끝낸다.
--   * 결과는 건수 · 시각 범위 · 유형 이름만이다. id · 이메일 · IP · 토큰 · 입력 값 · NPC 대화(해시 포함)는 고르지 않는다.
--   * 모든 SELECT 에 MAX_EXECUTION_TIME(60000) — 60초를 넘으면 MySQL 이 그 문장을 중단(오류 3024)한다.
--   * 실행 순서 · 중단 기준은 맨 아래 「실행 순서」를 따른다. 무거운 묶음(D · E)은 B 의 표 크기를 보고 결정한다.
--   * 「예상 파기 후보」는 백필 전 추정치다. 확정 파기 대상이 아니다(정의 · 기준은 PM 결정 GUEST-D1 · D2 · D3 · D13 대기).
-- =====================================================================================================


-- ---------------------------------------------------------------- A. 환경 (가벼움)
SET SESSION TRANSACTION READ ONLY;
START TRANSACTION READ ONLY;

-- A1. 서버 버전 · 격리 수준 · 시간대(시각 비교의 전제 확인)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  VERSION()                        AS mysql_version,
  @@transaction_isolation          AS isolation,
  @@global.time_zone               AS global_time_zone,
  @@session.time_zone              AS session_time_zone,
  UTC_TIMESTAMP(6)                 AS db_utc_now;

ROLLBACK;


-- ---------------------------------------------------------------- B. 표 크기 (메타데이터 — 표를 읽지 않음)
START TRANSACTION READ ONLY;

-- B1. 대상 표의 추정 행 수 · 데이터 · 색인 크기(InnoDB TABLE_ROWS 는 추정치)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  TABLE_NAME                                   AS table_name,
  TABLE_ROWS                                   AS est_rows,
  ROUND(DATA_LENGTH  / 1024 / 1024, 1)         AS data_mb,
  ROUND(INDEX_LENGTH / 1024 / 1024, 1)         AS index_mb
FROM information_schema.TABLES
WHERE TABLE_SCHEMA = DATABASE()
  AND TABLE_NAME IN ('play_sessions', 'interaction_events', 'guest_sessions', 'anonymous_sessions',
                     'guest_session_transfers', 'npc_turn_requests', 'social_onboarding_pendings')
ORDER BY TABLE_NAME;

ROLLBACK;


-- ---------------------------------------------------------------- C. 가벼운 집계 (play_sessions · guest_sessions · 온보딩)
-- 기준 시각 하나로 묶음 전체를 판단한다.
SET @ref = UTC_TIMESTAMP(6);
START TRANSACTION READ ONLY;

-- C1. 회차 소유 구분별 건수 · 시각 범위 (member = 회원 · 승계, guest = 순수 게스트, legacy = 소유자 둘 다 NULL)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  CASE WHEN owner_user_id IS NOT NULL THEN 'member'
       WHEN owner_anonymous_session_id IS NOT NULL THEN 'guest'
       ELSE 'legacy' END                       AS owner_kind,
  COUNT(*)                                     AS play_sessions,
  MIN(created_at)                              AS first_created,
  MAX(created_at)                              AS last_created,
  MAX(updated_at)                              AS last_updated,
  SUM(created_at <= @ref - INTERVAL 30 DAY)    AS created_30d_ago_or_more
FROM play_sessions
GROUP BY owner_kind
ORDER BY owner_kind;

-- C2. 게스트 세션 상태별 건수 (승계 기록 = 회원으로 넘어간 게스트, 보호 대상)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  COUNT(*)                                                         AS guest_sessions,
  SUM(g.revoked_at IS NULL AND g.expires_at >  @ref)               AS active,
  SUM(g.revoked_at IS NULL AND g.expires_at <= @ref)               AS expired,
  SUM(g.revoked_at IS NOT NULL)                                    AS revoked,
  SUM(t.id IS NOT NULL)                                            AS transferred,
  SUM(t.id IS NULL AND g.expires_at <= @ref - INTERVAL 30 DAY)     AS expired_30d_not_transferred,
  MIN(g.created_at)                                                AS first_created
FROM guest_sessions g
LEFT JOIN guest_session_transfers t ON t.guest_session_id = g.id;

-- C3. 보호 대상 규모 (회원 회차가 참조하는 익명 세션 · 게스트 회차와 회원 회차가 같은 익명 세션을 쓰는 경우 · 승계 기록)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  (SELECT COUNT(DISTINCT anonymous_session_id)
     FROM play_sessions WHERE owner_user_id IS NOT NULL)                         AS anon_referenced_by_member_plays,
  (SELECT COUNT(DISTINCT p.owner_anonymous_session_id)
     FROM play_sessions p
    WHERE p.owner_user_id IS NULL AND p.owner_anonymous_session_id IS NOT NULL
      AND EXISTS (SELECT 1 FROM play_sessions m
                   WHERE m.anonymous_session_id = p.owner_anonymous_session_id
                     AND m.owner_user_id IS NOT NULL))                           AS guest_anon_shared_with_member_plays,
  (SELECT COUNT(*) FROM guest_session_transfers)                                AS transfers,
  (SELECT COUNT(*) FROM guest_session_transfers WHERE play_session_count > 0)   AS transfers_with_plays,
  (SELECT COUNT(*) FROM anonymous_sessions a
    WHERE NOT EXISTS (SELECT 1 FROM guest_sessions g WHERE g.anonymous_session_id = a.id)) AS anon_without_guest_row;

-- C4. 회차 없는 게스트 중 GUEST-D3 권장 기준(만료 + 30일 = 발급 + 44일) 도달 건수 — 예상치
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  COUNT(*) AS guests_without_plays_expired_30d
FROM guest_sessions g
WHERE g.expires_at <= @ref - INTERVAL 30 DAY
  AND NOT EXISTS (SELECT 1 FROM play_sessions p WHERE p.owner_anonymous_session_id = g.anonymous_session_id)
  AND NOT EXISTS (SELECT 1 FROM play_sessions p WHERE p.anonymous_session_id = g.anonymous_session_id)
  AND NOT EXISTS (SELECT 1 FROM guest_session_transfers t WHERE t.guest_session_id = g.id);

-- C5. 소셜 온보딩 대기 행 상태 · PM 기준(expires_at 후 1일) 대상 · 기존 부수 삭제 조건 대상(비교용)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  COUNT(*)                                                                    AS pendings,
  SUM(consumed_at IS NOT NULL)                                                AS consumed,
  SUM(consumed_at IS NULL AND expires_at <= @ref)                             AS expired_unused,
  SUM(consumed_at IS NULL AND expires_at >  @ref)                             AS live,
  SUM(expires_at <= @ref - INTERVAL 1 DAY)                                    AS pm_rule_targets,
  SUM(expires_at <  @ref - INTERVAL 1 DAY
      OR (consumed_at IS NOT NULL AND consumed_at < @ref - INTERVAL 1 DAY))   AS legacy_cleanup_targets,
  MIN(created_at)                                                             AS oldest_created
FROM social_onboarding_pendings;

ROLLBACK;


-- ---------------------------------------------------------------- D. 행동 기록 집계 (무거움 — interaction_events 전체 훑기)
-- B1 의 interaction_events est_rows 를 보고 실행 여부를 정한다(아래 「실행 순서」).
SET @ref = UTC_TIMESTAMP(6);
START TRANSACTION READ ONLY;

-- D1. 회차 소유 구분별 행동 기록 건수 · 시각 범위
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  CASE WHEN p.owner_user_id IS NOT NULL THEN 'member'
       WHEN p.owner_anonymous_session_id IS NOT NULL THEN 'guest'
       ELSE 'legacy' END                       AS owner_kind,
  COUNT(*)                                     AS events,
  MIN(e.created_at)                            AS first_event,
  MAX(e.created_at)                            AS last_event
FROM interaction_events e
JOIN play_sessions p ON p.id = e.play_session_id
GROUP BY owner_kind
ORDER BY owner_kind;

-- D2. 행동 기록 유형별 건수 · NPC 턴은 trigger 값(auto · player_message · 없음)으로 나눔
--     (백필 근거 확인: 옛 npc_turn 에 trigger 가 없는지, HTTP 미연결 유형(npc_suggestion_* · npc_nudge_given ·
--      npc_hint_reshown)이 과거에 쌓였는지). trigger 외 payload 키는 읽지 않는다.
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  e.interaction_type                                                     AS interaction_type,
  CASE WHEN e.interaction_type = 'npc_turn'
       THEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(e.payload_json, '$.trigger')), '(none)')
       ELSE '-' END                                                      AS npc_trigger,
  COUNT(*)                                                               AS events,
  MIN(e.created_at)                                                      AS first_event,
  MAX(e.created_at)                                                      AS last_event
FROM interaction_events e
GROUP BY interaction_type, npc_trigger
ORDER BY interaction_type, npc_trigger;

ROLLBACK;


-- ---------------------------------------------------------------- E. 예상 파기 후보 (무거움 — 백필 전 추정)
-- GUEST-D1 · D2 권장안(L1 · 회차 생성 + auto 를 뺀 행동 기록의 최신 시각)을 가정한 추정이다. 확정 대상이 아니다.
SET @ref = UTC_TIMESTAMP(6);
START TRANSACTION READ ONLY;

-- E1. 30일 기준을 넘긴 게스트 회차 · 게스트 · 함께 지워질 행동 기록 규모(예상)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  COUNT(*)                                    AS est_candidate_play_sessions,
  COUNT(DISTINCT x.owner_anonymous_session_id) AS est_guests_touched,
  COALESCE(SUM(x.events), 0)                  AS est_candidate_events,
  MIN(x.last_play)                            AS oldest_last_play,
  MAX(x.last_play)                            AS newest_last_play
FROM (
  SELECT p.owner_anonymous_session_id,
         GREATEST(p.created_at, COALESCE(e.last_player_event, p.created_at)) AS last_play,
         COALESCE(e.events, 0)                                               AS events
  FROM play_sessions p
  LEFT JOIN (
    SELECT ie.play_session_id,
           COUNT(*) AS events,
           MAX(CASE WHEN ie.interaction_type = 'npc_turn'
                     AND JSON_UNQUOTE(JSON_EXTRACT(ie.payload_json, '$.trigger')) = 'auto'
                    THEN NULL ELSE ie.created_at END) AS last_player_event
    FROM interaction_events ie
    JOIN play_sessions gp ON gp.id = ie.play_session_id
    WHERE gp.owner_user_id IS NULL AND gp.owner_anonymous_session_id IS NOT NULL
    GROUP BY ie.play_session_id
  ) e ON e.play_session_id = p.id
  WHERE p.owner_user_id IS NULL AND p.owner_anonymous_session_id IS NOT NULL
) x
WHERE x.last_play <= @ref - INTERVAL 30 DAY;

-- E2. 같은 추정의 주 단위 분포(마지막 플레이 주 · 회차 수) — 첫 실행 · 이후 매일 대상 크기 판단용
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  YEARWEEK(x.last_play, 3) AS iso_week,
  COUNT(*)                 AS guest_play_sessions
FROM (
  SELECT GREATEST(p.created_at, COALESCE(e.last_player_event, p.created_at)) AS last_play
  FROM play_sessions p
  LEFT JOIN (
    SELECT ie.play_session_id,
           MAX(CASE WHEN ie.interaction_type = 'npc_turn'
                     AND JSON_UNQUOTE(JSON_EXTRACT(ie.payload_json, '$.trigger')) = 'auto'
                    THEN NULL ELSE ie.created_at END) AS last_player_event
    FROM interaction_events ie
    JOIN play_sessions gp ON gp.id = ie.play_session_id
    WHERE gp.owner_user_id IS NULL AND gp.owner_anonymous_session_id IS NOT NULL
    GROUP BY ie.play_session_id
  ) e ON e.play_session_id = p.id
  WHERE p.owner_user_id IS NULL AND p.owner_anonymous_session_id IS NOT NULL
) x
GROUP BY iso_week
ORDER BY iso_week;

ROLLBACK;


-- =====================================================================================================
-- 실행 순서 · 중단 기준
--   1. A → B (가벼움) 를 먼저 실행해 결과를 전달한다.
--   2. C (play_sessions · guest_sessions · 온보딩 — 작은 표 전제) 실행.
--   3. D · E 는 B1 의 interaction_events est_rows 가 약 500만 이하일 때만, 사용자 적은 시간에 한 문장씩 실행한다.
--      넘으면 D · E 는 실행하지 말고 A · B · C 결과만 전달한다(BE 가 대안 쿼리를 다시 낸다).
--   4. 어떤 문장이든 60초 제한에 걸리면(오류 3024) 다시 시도하지 않고 그 사실만 전달한다.
--   5. 각 묶음은 ROLLBACK 으로 끝낸다(긴 READ ONLY 트랜잭션은 InnoDB 이력 정리를 늦춘다 — 묶음 사이에 트랜잭션을 열어 두지 않는다).
--   6. 결과는 비공개 채널로 BE 에 전달한다(공개 저장소 · PR · Actions 에 붙이지 않는다).
-- =====================================================================================================
