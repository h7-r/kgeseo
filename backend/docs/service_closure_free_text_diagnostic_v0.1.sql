-- =====================================================================================================
-- 종료 파기 — 보존 표 자유 기술의 회원 개인정보 흔적 진단(읽기 전용 · 집계만) v0.1 (STEP 23B-3, 12/04 세진 작성 · 미실행)
-- 설계: backend/docs/service_closure_purge_design_v0.2.md §8 (B-D4 「자유 기술은 따로 검토」)
--
-- 목적
--   보존하는 표(B-D4)의 자유 기술 필드에 회원 이메일 · 닉네임으로 보이는 문자열이 있는지 **건수만** 본다.
--   결과로 자동 수정 · 삭제 · 트리거 제거를 하지 않는다. 건수가 0 이 아니면 PM 이 별도로 판단한다.
--
-- 실행 원칙
--   * **members 단계(Phase A) 실행 전에** 돌린다 — 비교 기준인 `app_users` 가 Phase A 뒤에는 없다.
--   * PM 이 승인된 비공개 경로(SSM 세션 → EC2 의 mysql 클라이언트)에서만. 공개 GitHub Actions 로 실행하거나 결과를 붙이지 않는다(SEC-001).
--   * READ ONLY 트랜잭션 안에서 SELECT 만, ROLLBACK 으로 끝낸다. 결과는 필드 이름과 건수뿐이다 — 이메일 · 닉네임 · 본문 · id 는 고르지 않는다.
--   * 운영 반영 전 합성 데이터로만 검증한다(STEP 23B-4).
--
-- 대상 필드(실제 스키마 확인 12/04)
--   notices.title · notices.body(삭제 표시된 공지 포함) · admin_settings.value_json(점검 안내 문구 등, 문자열로 변환)
--   content_reviews.reviewer · content_reviews.reason
--   npc_approval_reviews.reviewer · npc_approval_reviews.actor · npc_approval_reviews.reason
--   npc_publication_events.actor · npc_publication_events.reason
--   (item_catalog · npc_content_versions · npc_publication_states · npc_approval_targets 는 자유 기술 필드가 없어 제외)
--
-- 열 뜻(모두 「그런 값을 가진 행 수」)
--   rows_total            그 필드의 행 수
--   rows_non_empty        NULL · 빈 문자열이 아닌 행
--   rows_email_pattern    이메일 꼴(`x@y.zz`)이 들어 있는 행 — 회원 여부와 무관
--   rows_member_email     비관리자 · 탈퇴 전 회원의 이메일이 그대로 들어 있는 행
--   rows_member_nick_3    비관리자 · 탈퇴 전 회원의 3글자 이상 닉네임이 들어 있는 행
--   rows_member_nick_2    비관리자 · 탈퇴 전 회원의 2글자 닉네임이 들어 있는 행(오탐 많음 — 따로 센다)
--   rows_admin_identity   관리자 계정의 이메일 또는 2글자 이상 닉네임이 들어 있는 행(직원 기록 — 참고용)
--
-- 한계
--   오탐: 짧거나 흔한 닉네임(예: 일반 단어와 같은 닉네임)은 무관한 본문에도 맞는다. 비교는 `utf8mb4_0900_ai_ci`(대소문자 · 악센트 무시)라
--         표기만 비슷해도 맞는다. 직원 실명 · 공지 문구가 우연히 닉네임과 같을 수 있다.
--   미탐: 띄어쓰기 · 일부만 적은 이메일 · 닉네임 변형, 회원이 아닌 사람의 개인정보, 실명 · 전화번호 · 주소(이 진단은 보지 않는다),
--         탈퇴 회원(이미 익명화되어 원래 값이 없다), 닉네임을 바꾸기 전 이름, JSON 안에서 이스케이프된 문자열.
--   비용: (필드 행 수 × 회원 수) 비교다. 운영 규모(회원 수백 · 공지 수십)에서는 가볍다고 보지만 MAX_EXECUTION_TIME(120000) 을 둔다.
-- =====================================================================================================

SET SESSION TRANSACTION READ ONLY;
START TRANSACTION READ ONLY;

WITH
  fields AS (
    SELECT 'notices.title' AS field, CONVERT(n.title USING utf8mb4) COLLATE utf8mb4_0900_ai_ci AS v FROM notices n
    UNION ALL SELECT 'notices.body', CONVERT(n.body USING utf8mb4) COLLATE utf8mb4_0900_ai_ci FROM notices n
    UNION ALL SELECT 'admin_settings.value_json', CONVERT(CAST(s.value_json AS CHAR) USING utf8mb4) COLLATE utf8mb4_0900_ai_ci FROM admin_settings s
    UNION ALL SELECT 'content_reviews.reviewer', CONVERT(c.reviewer USING utf8mb4) COLLATE utf8mb4_0900_ai_ci FROM content_reviews c
    UNION ALL SELECT 'content_reviews.reason', CONVERT(c.reason USING utf8mb4) COLLATE utf8mb4_0900_ai_ci FROM content_reviews c
    UNION ALL SELECT 'npc_approval_reviews.reviewer', CONVERT(r.reviewer USING utf8mb4) COLLATE utf8mb4_0900_ai_ci FROM npc_approval_reviews r
    UNION ALL SELECT 'npc_approval_reviews.actor', CONVERT(r.actor USING utf8mb4) COLLATE utf8mb4_0900_ai_ci FROM npc_approval_reviews r
    UNION ALL SELECT 'npc_approval_reviews.reason', CONVERT(r.reason USING utf8mb4) COLLATE utf8mb4_0900_ai_ci FROM npc_approval_reviews r
    UNION ALL SELECT 'npc_publication_events.actor', CONVERT(e.actor USING utf8mb4) COLLATE utf8mb4_0900_ai_ci FROM npc_publication_events e
    UNION ALL SELECT 'npc_publication_events.reason', CONVERT(e.reason USING utf8mb4) COLLATE utf8mb4_0900_ai_ci FROM npc_publication_events e
  ),
  people AS (
    SELECT
      CONVERT(u.email USING utf8mb4) COLLATE utf8mb4_0900_ai_ci    AS email,
      CONVERT(u.nickname USING utf8mb4) COLLATE utf8mb4_0900_ai_ci AS nickname,
      CHAR_LENGTH(u.nickname)                                      AS nick_len,
      (u.role = 'admin')                                           AS is_admin
    FROM app_users u
    WHERE u.deleted_at IS NULL
  ),
  flags AS (
    SELECT
      f.field,
      (f.v IS NOT NULL AND f.v <> '') AS non_empty,
      COALESCE(f.v REGEXP '[[:alnum:]._%+-]+@[[:alnum:].-]+\\.[[:alpha:]]{2,}', 0) AS email_pattern,
      EXISTS (SELECT 1 FROM people p WHERE NOT p.is_admin AND p.email <> '' AND LOCATE(p.email, f.v) > 0) AS member_email,
      EXISTS (SELECT 1 FROM people p WHERE NOT p.is_admin AND p.nick_len >= 3 AND LOCATE(p.nickname, f.v) > 0) AS member_nick_3,
      EXISTS (SELECT 1 FROM people p WHERE NOT p.is_admin AND p.nick_len = 2 AND LOCATE(p.nickname, f.v) > 0) AS member_nick_2,
      EXISTS (
        SELECT 1 FROM people p
        WHERE p.is_admin
          AND ((p.email <> '' AND LOCATE(p.email, f.v) > 0) OR (p.nick_len >= 2 AND LOCATE(p.nickname, f.v) > 0))
      ) AS admin_identity
    FROM fields f
  )
SELECT /*+ MAX_EXECUTION_TIME(120000) */
  field,
  COUNT(*)                    AS rows_total,
  SUM(non_empty)              AS rows_non_empty,
  SUM(email_pattern)          AS rows_email_pattern,
  SUM(member_email)           AS rows_member_email,
  SUM(member_nick_3)          AS rows_member_nick_3,
  SUM(member_nick_2)          AS rows_member_nick_2,
  SUM(admin_identity)         AS rows_admin_identity
FROM flags
GROUP BY field
ORDER BY field;

ROLLBACK;
