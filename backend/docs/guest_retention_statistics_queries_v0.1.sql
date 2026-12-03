-- =====================================================================================================
-- 나주 베타 퍼즐 · 플레이 통계 — 첫 게스트 파기 전 집계 SQL v0.1 (STEP 20-2C-2C)
--   12/01 초안 → **12/02 검증판**: 정적 검사 · 스키마 / 이벤트 코드 대조 · PR #117 정의 정렬 ·
--   격리 MySQL 8.0.46(3308) 합성 데이터 시험 통과. 운영 MySQL 8.4.11 에서는 아직 실행하지 않았다.
--
-- 왜 지금: 게스트 회차(11/09~11/13 생성 24건)는 마지막 플레이 + 30일인 12/09~12/13 부터 정기 파기 대상이 된다.
--          게스트분을 통계에 넣으려면 **첫 게스트 파기(타이머 활성화) 전에** 이 집계를 끝내고 결과를 보관해야 한다.
--          파기 뒤 다시 실행하면 게스트 회차가 빠져 다른 숫자가 나온다 — 결과에 @asof_utc 를 함께 남긴다.
-- 정의 출처: PR #117(draft) 「베타_퍼즐통계_정의와_운영가이드.md」 · 같은 폴더 SQL 의 Q1 · Q3 · Q4.
--          퍼즐 저장 키 · 정상 시도 · 공통 분모 · 백분위(가장 가까운 순위) · 비공개 규칙을 글자 그대로 따른다.
--          #117 과 다른 점: 내부 계정 제외를 회원 ID 목록 대신 `app_users.role = 'admin' OR is_test = 1`(11/13 신설)로 한다.
--
-- 12/01 초안 대비 바꾼 것(검증 중 발견)
--   1. 공통 분모: 「퍼즐 이벤트가 있는 회차」 → #117 Q4 와 같은 「상호작용 이벤트가 1건 이상인 회차」.
--   2. 비공개: 비율만 가리던 것을 #117 규칙(1~4 칸 · 여집합 1~4 · 5 미만 평균/중앙값 · 10 미만 p90)으로. 건수도 가린다.
--   3. 기준 시각 경계 `<=` → `<`(#117 과 같게). 중앙값은 보간 → 가장 가까운 순위.
--   4. `p.case_id = @case_id` 사용자 변수 비교 → 리터럴 비교(접속 · 표 콜레이션이 다르면 1267 오류, #117 §5).
--   5. 사건 완주(S5 초안): **나주 v1 서버 콘텐츠에 case_completion 이 없어 completed_at 이 기록되지 않는다**
--      (`build_naju_content_v1.py` build_server · `interaction.py` _meets_case_completion) → 서버 지표에서 뺐다.
--      엔딩 도달은 베타 기록(run_state 의 released · dawn)으로만 본다(S7 · S8, 산출 등급 B).
--   6. 힌트: 「FE 가 서버 힌트 API 를 부르지 않는다」는 초안 주석은 틀렸다(12/02 보정 정정 — 경로 설명도 고침).
--      배포판에서 서버 힌트 API(`POST …/hints`, unlock_hint)를 부르는 길은 둘이다:
--        ① [F] 로 연 대화 메뉴의 「힌트를 주세요」 → 「열어 볼까요?」 확인에 「네」 → 정식 힌트(`director.ts` offerOfficialHint →
--           `companionBridge` hintProvider → requestPuzzleHint). 이 보기는 정식 힌트를 열 수 있는 목표에서만 보인다.
--        ② 동행이 먼저 권한 힌트 제안(suggest_hint)에 「네」(acceptOffer).
--      서버 행이 남지 않는 경우: 확인에 「아니요」 · 시간 초과, 실패 요청(잔액 없음 · 409 · 422), 정식 힌트가 없는 목표(고정 안내 문구),
--      초안 넛지 사다리(개발 · 초안 빌드만). 베타 기록 help_event `request:hint` 는 메뉴에서 고른 순간 남으므로 unlock_hint 보다 많을 수 있다.
--   7. (12/02 보정) 비공개 보강: 지표 조합 역산 방지(S2 시도 · 해결 칸 · 비율을 같은 규칙으로, 공통 분모 여집합 포함) · S3 해결 구간은 운영 전용 ·
--      S5 응답 비율 여집합 · S6 는 S5 원값을 담으므로 공유 금지.
--
-- 실행 원칙(운영 규모 조회 파일과 같다)
--   * PM 승인 비공개 경로(SSM · CloudShell → mysql)에서만. 공개 Actions 금지. 한 접속에서 위에서부터 차례로(@변수는 접속마다 따로).
--   * READ ONLY 트랜잭션 · 묶음마다 ROLLBACK · 모든 SELECT 에 MAX_EXECUTION_TIME(60000). SELECT · SET 외 문장을 덧붙이지 않는다.
--   * 결과는 건수 · 비율 · 시간 통계 · 콘텐츠 코드(퍼즐 · Object · 이벤트 유형)만. 회원 id · 익명 id · 회차 id · 이메일 · 닉네임 ·
--     입력 답안(`payload_json.answer`) · 메시지 해시 · 상태 JSON · 베타 data JSON 은 읽거나 내지 않는다(식별자는 집계 안에서만).
--   * [운영] 표시 문장(S0 · S1 · S4 · S6 · S7)은 작은 숫자가 그대로 나온다 — BE 점검용이고 PM 공유 자료로 옮기지 않는다.
--     [공유] 표시 문장(S2 · S3 · S5 · S8)만 발표 후보다. NULL = 「표본 5 미만 또는 역산 방지로 비공개」(0 은 그대로 보인다).
--   * (12/03 독립 검토 R07) **SQL 결과를 그대로 발표하지 않는다.** [공유] 문장의 결과 원문도 발표 자료가 아니며 비공개로 보관한다.
--     설계 §17-4 는 PM **추천** 목록이고, 그 전체가 승인된 발표 범위는 아니다.
--     [완료된 통계 보고서 — PM 승인 발표 범위(12/02 확정, 이 파일은 정의 · 단서 · 반올림 값을 바꾸지 않는다)]
--       - P03 해결 회차 비율(참여 회차 기준): 59.1%
--       - P07 화면 판정 완료 회차 비율(참여 회차 기준): 59.1%
--       - P09 해결률(시도 회차 기준): 100%
--       - 첫 정상 제출 → 첫 정답 중앙값: P01 약 40초 · P03 약 85초 · P09 약 41초(퍼즐마다 따로, 멈춤 포함)
--       - 베타 엔딩 단계 전환율: 31.8%(베타 기록 기준)
--       건수 원값 · 회원/게스트 나눔 · NPC 지표 · 힌트 지표 · 그 밖에 가린 값은 발표하지 않는다.
--     [앞으로의 발표 규칙 — 위 승인 보고서에는 소급하지 않는다] 새 기간 · 새 기준 시각 결과를 발표하려면 PM 이 항목을 새로 승인하고,
--     함께 내보낼 때 아래 역산 규칙(문장 사이 조합)을 지킨다:
--       - S3 는 그 퍼즐의 S2 해결 칸(`solved_sessions`)이 보일 때만 옮긴다. S3 의 p90 은 해결 10 이상일 때만 나오므로, S2 가 미해결
--         1~4 로 해결 칸을 가린 퍼즐에서 S2 시도 수와 함께 보이면 가린 미해결 수를 좁힐 수 있다.
--       - S2 · S5 의 공통 분모(`active_sessions_denominator`)는 같은 값이다 — 한 번만 적고 다른 기간 · 다른 기준 시각 결과와 나란히 내지 않는다
--         (기간 차이로 작은 칸이 드러난다). 회원/게스트 · 날짜로 더 나누지 않는다(§17-7).
--       - S8 은 베타 run 단위라 S2 · S5(서버 회차)와 분모를 섞거나 빼서 새 수치를 만들지 않는다.
--   * 운영 규모(12/01): play_sessions 139 · interaction_events 1,919 — 전체 훑기도 가볍다(격리 시험 EXPLAIN 에서도 작은 표라
--     interaction_events 를 전체 훑기로 골랐다 — 이 규모에서는 문제없고, 8.4 실행 계획은 시험으로 보장되지 않는다).
--   * 첫 실행은 S0 · S1 만 먼저 돌려 오류 · 판 번호 · 저장 키를 확인한 뒤 나머지를 돌린다(8.4.11 첫 실행).
--
-- 파라미터(실행 전에 PM 이 값을 정한다. 시각은 모두 UTC = KST − 9시간)
SET SESSION TRANSACTION READ ONLY;
SET SESSION MAX_EXECUTION_TIME = 60000;
SET @content_version  = 1;                            -- S1 결과로 확인(나주 판 번호)
SET @from_utc         = '2026-11-06 00:00:00.000000'; -- 회차 생성 시작(포함). 베타 당일만 보려면 베타 시작 시각
SET @to_utc           = '2026-12-01 00:00:00.000000'; -- 회차 생성 끝(미포함)
SET @asof_utc         = UTC_TIMESTAMP(6);             -- 조회 기준 시각 — 이 시각 이후 행은 보지 않는다. S0 값을 보고서에 적는다
SET @exclude_anon_ids = '[]';                         -- 선택: 팀원 게스트 anonymous_sessions.id JSON 배열(알 수 있을 때만)
-- 사건은 'naju-angam-01' 리터럴로 고정했다(콜레이션 충돌 방지). 다른 사건이면 모든 문장의 리터럴을 함께 바꾼다.
-- 공통 대상 회차(CTE base, 모든 문장 같은 글자): 사건 · 판 · 생성 기간 · 기준 시각 이전 생성,
--   소유 회원이 관리자(role='admin') 또는 테스트 계정(is_test=1)이면 제외, 제외 목록 익명 세션 제외.
--   회원으로 승계된 게스트 회차는 **조회 시점 소유자(회원)** 기준으로 들어간다 — 그 회원이 내부 계정이면 함께 빠진다.
--   팀원이 게스트로 한 플레이는 목록을 받지 않으면 빠지지 않는다(한계).
-- =====================================================================================================


-- ---------------------------------------------------------------- [운영] S0 · S1. 기준 · 범위 확인(먼저 실행)
START TRANSACTION READ ONLY;

-- S0. 실행 환경 · 기준 시각 · 표 콜레이션(콜레이션이 접속과 달라도 이 파일은 리터럴 비교라 안전하다 — 기록만)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  VERSION() AS mysql_version, @@transaction_read_only AS read_only, @@collation_connection AS collation_connection,
  CAST(@asof_utc AS DATETIME(6)) AS asof_utc, CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
  (SELECT GROUP_CONCAT(CONCAT(t.TABLE_NAME, '=', t.TABLE_COLLATION) ORDER BY t.TABLE_NAME SEPARATOR ' ')
     FROM information_schema.TABLES t
    WHERE t.TABLE_SCHEMA = DATABASE()
      AND t.TABLE_NAME IN ('play_sessions', 'interaction_events', 'app_users', 'beta_events', 'guest_session_transfers')
  ) AS table_collations;

-- S1a. 사건 · 판 · 소유 구분별 회차 수(생성 기간 · 내부 계정 조건 전/후) — 판 번호 · 규모 확인.
--      member_transferred = 게스트로 만든 뒤 로그인 · 가입으로 회원에게 승계된 회차(회원 쪽으로 집계된다).
--      sessions_completed_at = 서버가 사건 완료를 기록한 회차(나주 v1 은 0 이어야 한다 — 완료 조건 미정의).
WITH prm AS (
  SELECT CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
         CAST(@asof_utc AS DATETIME(6)) AS asof_utc
),
s AS (
  SELECT p.case_id, p.content_version,
         CASE WHEN p.owner_user_id IS NOT NULL AND EXISTS (
                     SELECT 1 FROM guest_session_transfers t
                      WHERE t.anonymous_session_id = p.anonymous_session_id AND t.app_user_id = p.owner_user_id
                        AND t.transferred_at >= p.created_at) THEN 'member_transferred'
              WHEN p.owner_user_id IS NOT NULL THEN 'member'
              WHEN p.owner_anonymous_session_id IS NOT NULL THEN 'guest' ELSE 'legacy' END AS owner_kind,
         (p.created_at >= prm.from_utc AND p.created_at < prm.to_utc AND p.created_at < prm.asof_utc) AS in_window,
         (u.id IS NULL OR (u.role <> 'admin' AND u.is_test = 0)) AS not_internal,
         (p.completed_at IS NOT NULL) AS has_completed_at,
         EXISTS (SELECT 1 FROM interaction_events e WHERE e.play_session_id = p.id AND e.created_at < prm.asof_utc) AS is_active
  FROM play_sessions p CROSS JOIN prm
  LEFT JOIN app_users u ON u.id = p.owner_user_id
)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  case_id, content_version, owner_kind,
  COUNT(*)                                   AS sessions_all,
  SUM(in_window)                             AS sessions_in_window,
  SUM(in_window AND not_internal)            AS sessions_in_window_excl_internal,
  SUM(in_window AND not_internal AND is_active) AS active_in_window_excl_internal,
  SUM(has_completed_at)                      AS sessions_completed_at
FROM s
GROUP BY case_id, content_version, owner_kind
ORDER BY case_id, content_version, owner_kind;

-- S1b. 대상 회차(base)에 실제로 쌓인 (유형 · 대상 · 판정) 조합 — 퍼즐 저장 키 확인. 기대: P01 · P03 · P09 submit_answer
--      (incorrect · correct · already_completed), OBJ_S1_CAVE_BIG_CLAM complete(correct · already_completed, incorrect 없음).
WITH prm AS (
  SELECT CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
         CAST(@asof_utc AS DATETIME(6)) AS asof_utc, CAST(COALESCE(@exclude_anon_ids, '[]') AS JSON) AS ex_anons
),
base AS (
  SELECT p.id AS sid
  FROM play_sessions p CROSS JOIN prm
  LEFT JOIN app_users u ON u.id = p.owner_user_id
  WHERE p.case_id = 'naju-angam-01' AND p.content_version = @content_version
    AND p.created_at >= prm.from_utc AND p.created_at < prm.to_utc AND p.created_at < prm.asof_utc
    AND (u.id IS NULL OR (u.role <> 'admin' AND u.is_test = 0))
    AND NOT JSON_CONTAINS(prm.ex_anons, JSON_QUOTE(p.anonymous_session_id))
)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  e.interaction_type, e.target_id, e.result_type,
  COUNT(*) AS events, COUNT(DISTINCT e.play_session_id) AS sessions
FROM base b
JOIN interaction_events e ON e.play_session_id = b.sid
CROSS JOIN prm
WHERE e.created_at < prm.asof_utc
GROUP BY e.interaction_type, e.target_id, e.result_type
ORDER BY e.interaction_type, e.target_id, e.result_type;

ROLLBACK;


-- ---------------------------------------------------------------- [공유] S2 · S3. 퍼즐 통계(#117 Q1 · Q3 · Q4 정의)
-- 퍼즐 저장 키(v1): P01 · P03 · P09 = submit_answer + 퍼즐 ID, P07 = complete + OBJ_S1_CAVE_BIG_CLAM(화면 판정).
-- 정상 시도 = result_type IN ('incorrect','correct'). already_completed(해결 뒤 다시 낸 것)는 모든 시도 · 시간 계산에서 뺀다.
START TRANSACTION READ ONLY;

-- S2. 퍼즐별 도달(시도) · 해결 — 회차 단위.
--   공통 분모 active_sessions = 대상 회차 중 상호작용 이벤트(종류 무관)가 1건 이상인 회차(#117 Q4).
--   *_share_of_active_pct 만 네 퍼즐을 나란히 비교할 수 있다(진행 순서 영향 — 난이도가 아니라 「어디까지 갔나」).
--   session_solve_rate_pct = 해결 / 시도(P01 · P03 · P09 만. P07 은 화면 판정이라 시도 = 해결, 항상 NULL).
--   시도가 0 인 퍼즐은 행이 나오지 않는다(행 없음 = 0).
--   비공개(12/02 보정 보강): 한 칸을 가리면 그 칸을 되살릴 수 있는 다른 칸(비율 · 여집합)도 같은 규칙으로 가린다 — h_att(시도 수 · 시도 비율),
--   h_sol(해결 수 · 해결률 · 해결 비율). 공통 분모(active)는 5 이상이면 보인다.
WITH prm AS (
  SELECT CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
         CAST(@asof_utc AS DATETIME(6)) AS asof_utc, CAST(COALESCE(@exclude_anon_ids, '[]') AS JSON) AS ex_anons
),
base AS (
  SELECT p.id AS sid
  FROM play_sessions p CROSS JOIN prm
  LEFT JOIN app_users u ON u.id = p.owner_user_id
  WHERE p.case_id = 'naju-angam-01' AND p.content_version = @content_version
    AND p.created_at >= prm.from_utc AND p.created_at < prm.to_utc AND p.created_at < prm.asof_utc
    AND (u.id IS NULL OR (u.role <> 'admin' AND u.is_test = 0))
    AND NOT JSON_CONTAINS(prm.ex_anons, JSON_QUOTE(p.anonymous_session_id))
),
graded AS (
  SELECT e.play_session_id AS sid,
         CASE WHEN e.interaction_type = 'complete' THEN 'P07' ELSE e.target_id END AS puzzle,
         e.result_type
  FROM base b
  JOIN interaction_events e ON e.play_session_id = b.sid
  CROSS JOIN prm
  WHERE e.created_at < prm.asof_utc
    AND (   (e.interaction_type = 'submit_answer' AND e.target_id IN ('P01', 'P03', 'P09'))
         OR (e.interaction_type = 'complete'      AND e.target_id = 'OBJ_S1_CAVE_BIG_CLAM'))
    AND e.result_type IN ('incorrect', 'correct')
),
sp AS (SELECT puzzle, sid, MAX(result_type = 'correct') AS solved FROM graded GROUP BY puzzle, sid),
num AS (SELECT puzzle, COUNT(*) AS attempted, SUM(solved) AS solved FROM sp GROUP BY puzzle),
den AS (
  SELECT COUNT(*) AS active
  FROM base b CROSS JOIN prm
  WHERE EXISTS (SELECT 1 FROM interaction_events e WHERE e.play_session_id = b.sid AND e.created_at < prm.asof_utc)
),
f AS (
  SELECT n.puzzle, n.attempted, n.solved, d.active,
         -- 시도 칸: 5 미만 · 공통 분모 여집합(분모 − 시도) 1~4 면 가린다(분모가 보이므로 건수로 역산된다)
         (n.attempted < 5 OR (d.active - n.attempted) BETWEEN 1 AND 4)               AS h_att,
         -- 해결 칸: 시도가 가려졌거나 · 해결 1~4 · 미해결(시도 − 해결) 1~4 · 분모 여집합(분모 − 해결) 1~4 — 해결 수 · 해결률 · 해결 비율을 함께 가린다
         (n.attempted < 5 OR (d.active - n.attempted) BETWEEN 1 AND 4
          OR n.solved BETWEEN 1 AND 4 OR (n.attempted - n.solved) BETWEEN 1 AND 4
          OR (d.active - n.solved) BETWEEN 1 AND 4)                                  AS h_sol
  FROM num n CROSS JOIN den d
)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  f.puzzle,
  CASE WHEN f.active < 5 THEN NULL ELSE f.active END                                  AS active_sessions_denominator,
  CASE WHEN f.h_att THEN NULL ELSE f.attempted END                                    AS sessions_attempted,
  CASE WHEN f.h_sol THEN NULL ELSE f.solved END                                       AS sessions_solved,
  CASE WHEN f.h_sol OR f.puzzle = 'P07' THEN NULL ELSE ROUND(100 * f.solved / f.attempted, 1) END
                                                                                      AS session_solve_rate_pct,
  CASE WHEN f.active < 5 OR f.h_att THEN NULL
       ELSE ROUND(100 * f.attempted / f.active, 1) END                                AS attempted_share_of_active_pct,
  CASE WHEN f.active < 5 OR f.h_sol THEN NULL
       ELSE ROUND(100 * f.solved / f.active, 1) END                                   AS solved_share_of_active_pct
FROM f
ORDER BY f.puzzle;

-- S3. 퍼즐 안에서만 읽는 값(P01 · P03 · P09, 해결 회차) — **퍼즐끼리 비교하지 않는다**(#117 §4).
--   incorrect 의 뜻: P01 = 정답이 아닌 삽질(완벽해도 조개 구멍 수 − 1 이상), P03 = 정답이 아닌 배치(의도한 오답 아님),
--   P09 = 의도한 오답 제출. 「오답 수」로 부르는 것은 P09 뿐이다. submit_answer 건수 ≠ 정답 수.
--   시간 = 첫 정상 제출 → 첫 정답(서버 수신 시각, 초). **실제 풀이 시간이 아니다** — 도착 · 관찰 시간 없음, 멈춤 · 자리 비움 포함,
--   한 번에 맞히면 0초. P09 는 재료를 다 모은 뒤 밀기부터라 짧다. 백분위 = 가장 가까운 순위(값 ≥ ⌈p·n⌉ 번째).
--   비공개: 시도 < 5 면 incorrect_judgements, 해결 < 5 면 평균 · 중앙값 · p75, 해결 < 10 이면 p90.
--   `ops_only_solved_sessions_band`(해결 회차 구간)는 **운영 점검 전용** — S2 가 가린 해결 수를 좁혀 보이므로 발표 자료로 옮기지 않는다.
WITH prm AS (
  SELECT CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
         CAST(@asof_utc AS DATETIME(6)) AS asof_utc, CAST(COALESCE(@exclude_anon_ids, '[]') AS JSON) AS ex_anons
),
base AS (
  SELECT p.id AS sid
  FROM play_sessions p CROSS JOIN prm
  LEFT JOIN app_users u ON u.id = p.owner_user_id
  WHERE p.case_id = 'naju-angam-01' AND p.content_version = @content_version
    AND p.created_at >= prm.from_utc AND p.created_at < prm.to_utc AND p.created_at < prm.asof_utc
    AND (u.id IS NULL OR (u.role <> 'admin' AND u.is_test = 0))
    AND NOT JSON_CONTAINS(prm.ex_anons, JSON_QUOTE(p.anonymous_session_id))
),
sp AS (
  SELECT e.target_id AS puzzle, e.play_session_id AS sid,
         MIN(e.created_at)                                              AS first_at,
         MIN(CASE WHEN e.result_type = 'correct' THEN e.created_at END) AS solved_at,
         SUM(e.result_type = 'incorrect')                               AS inc
  FROM base b
  JOIN interaction_events e ON e.play_session_id = b.sid
  CROSS JOIN prm
  WHERE e.created_at < prm.asof_utc
    AND e.interaction_type = 'submit_answer' AND e.target_id IN ('P01', 'P03', 'P09')
    AND e.result_type IN ('incorrect', 'correct')
  GROUP BY e.target_id, e.play_session_id
),
att AS (SELECT puzzle, COUNT(*) AS attempted, SUM(inc) AS incorrect_judgements FROM sp GROUP BY puzzle),
rk AS (
  SELECT puzzle, inc, TIMESTAMPDIFF(MICROSECOND, first_at, solved_at) / 1000000 AS sec,
         COUNT(*)     OVER (PARTITION BY puzzle)                                                AS n,
         ROW_NUMBER() OVER (PARTITION BY puzzle ORDER BY TIMESTAMPDIFF(MICROSECOND, first_at, solved_at)) AS r_sec,
         ROW_NUMBER() OVER (PARTITION BY puzzle ORDER BY inc)                                   AS r_inc
  FROM sp WHERE solved_at IS NOT NULL
),
pc AS (
  SELECT puzzle, MAX(n) AS n, AVG(sec) AS avg_sec, AVG(inc) AS avg_inc,
         MIN(CASE WHEN r_sec >= CEIL(0.50 * n) THEN sec END) AS p50_sec,
         MIN(CASE WHEN r_sec >= CEIL(0.75 * n) THEN sec END) AS p75_sec,
         MIN(CASE WHEN r_sec >= CEIL(0.90 * n) THEN sec END) AS p90_sec,
         MIN(CASE WHEN r_inc >= CEIL(0.50 * n) THEN inc END) AS p50_inc,
         MIN(CASE WHEN r_inc >= CEIL(0.90 * n) THEN inc END) AS p90_inc
  FROM rk GROUP BY puzzle
)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  a.puzzle,
  CASE a.puzzle WHEN 'P01' THEN 'dig_step' WHEN 'P03' THEN 'placement_step' ELSE 'deliberate_submit' END AS incorrect_meaning,
  CASE WHEN COALESCE(pc.n, 0) < 5 THEN 'lt_5' WHEN pc.n < 10 THEN '5_9' WHEN pc.n < 20 THEN '10_19' ELSE '20_plus' END
                                                                         AS ops_only_solved_sessions_band,
  CASE WHEN a.attempted < 5 THEN NULL ELSE a.incorrect_judgements END    AS incorrect_judgements,
  CASE WHEN COALESCE(pc.n, 0) < 5 THEN NULL ELSE ROUND(pc.avg_inc, 1) END  AS avg_incorrect_solved,
  CASE WHEN COALESCE(pc.n, 0) < 5 THEN NULL ELSE pc.p50_inc END            AS median_incorrect_solved,
  CASE WHEN COALESCE(pc.n, 0) < 10 THEN NULL ELSE pc.p90_inc END           AS p90_incorrect_solved,
  CASE WHEN COALESCE(pc.n, 0) < 5 THEN NULL ELSE ROUND(pc.avg_sec, 1) END  AS avg_sec_first_to_solve,
  CASE WHEN COALESCE(pc.n, 0) < 5 THEN NULL ELSE ROUND(pc.p50_sec, 1) END  AS median_sec_first_to_solve,
  CASE WHEN COALESCE(pc.n, 0) < 5 THEN NULL ELSE ROUND(pc.p75_sec, 1) END  AS p75_sec_first_to_solve,
  CASE WHEN COALESCE(pc.n, 0) < 10 THEN NULL ELSE ROUND(pc.p90_sec, 1) END AS p90_sec_first_to_solve
FROM att a
LEFT JOIN pc ON pc.puzzle = a.puzzle
ORDER BY a.puzzle;

ROLLBACK;


-- ---------------------------------------------------------------- [운영] S4 · [공유] S5 · [운영] S6. 진행 · NPC · 힌트
START TRANSACTION READ ONLY;

-- S4. 서버 사건 완료 기록 점검 — 대상 회차 중 completed_at 이 있는 회차. **나주 v1 은 0 이 정상**(완료 조건 미정의).
--     0 이면 「사건 완주」는 서버로 산출 불가(C) → S8(베타 기록) 사용. 0 이 아니면 BE 가 원인부터 본다.
WITH prm AS (
  SELECT CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
         CAST(@asof_utc AS DATETIME(6)) AS asof_utc, CAST(COALESCE(@exclude_anon_ids, '[]') AS JSON) AS ex_anons
)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  COUNT(*)                                                        AS sessions,
  SUM(p.completed_at IS NOT NULL AND p.completed_at < prm.asof_utc) AS sessions_with_server_completed_at
FROM play_sessions p CROSS JOIN prm
LEFT JOIN app_users u ON u.id = p.owner_user_id
WHERE p.case_id = 'naju-angam-01' AND p.content_version = @content_version
  AND p.created_at >= prm.from_utc AND p.created_at < prm.to_utc AND p.created_at < prm.asof_utc
  AND (u.id IS NULL OR (u.role <> 'admin' AND u.is_test = 0))
  AND NOT JSON_CONTAINS(prm.ex_anons, JSON_QUOTE(p.anonymous_session_id));

-- S5. NPC 말 걸기 — 회차 단위. 분모 = S2 와 같은 active_sessions.
--   「말 건 회차」 = trigger 가 player_message 인 npc_turn 이 1건 이상. auto(FE 자동 요청 · 1분 간격)는 이용으로 세지 않는다.
--   player_message_turns 는 **이벤트 건수**다(사람 수 아님). replied = 대사가 나간 턴(no_reply = 대사 없음).
--   비공개: 말 건 회차 · 여집합 1~4, 말 건 회차 < 5 면 턴 수 · 평균 · 중앙값 · 응답 비율. 응답 비율은 응답 턴 · 무응답 턴이 1~4 여도
--   가린다(턴 수가 보이므로 역산된다, 12/02 보정 보강). S6 의 npc_turn_trigger 값은 이 문장의 원값이라 S5 와 함께 공유하지 않는다.
WITH prm AS (
  SELECT CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
         CAST(@asof_utc AS DATETIME(6)) AS asof_utc, CAST(COALESCE(@exclude_anon_ids, '[]') AS JSON) AS ex_anons
),
base AS (
  SELECT p.id AS sid
  FROM play_sessions p CROSS JOIN prm
  LEFT JOIN app_users u ON u.id = p.owner_user_id
  WHERE p.case_id = 'naju-angam-01' AND p.content_version = @content_version
    AND p.created_at >= prm.from_utc AND p.created_at < prm.to_utc AND p.created_at < prm.asof_utc
    AND (u.id IS NULL OR (u.role <> 'admin' AND u.is_test = 0))
    AND NOT JSON_CONTAINS(prm.ex_anons, JSON_QUOTE(p.anonymous_session_id))
),
den AS (
  SELECT COUNT(*) AS active
  FROM base b CROSS JOIN prm
  WHERE EXISTS (SELECT 1 FROM interaction_events e WHERE e.play_session_id = b.sid AND e.created_at < prm.asof_utc)
),
pm AS (
  SELECT e.play_session_id AS sid, COUNT(*) AS turns, SUM(e.result_type = 'replied') AS replied
  FROM base b
  JOIN interaction_events e ON e.play_session_id = b.sid
  CROSS JOIN prm
  WHERE e.created_at < prm.asof_utc AND e.interaction_type = 'npc_turn'
    AND JSON_UNQUOTE(JSON_EXTRACT(e.payload_json, '$.trigger')) = 'player_message'
  GROUP BY e.play_session_id
),
rk AS (SELECT turns, COUNT(*) OVER () AS n, ROW_NUMBER() OVER (ORDER BY turns) AS r FROM pm),
agg AS (
  SELECT d.active,
         (SELECT COUNT(*) FROM pm)                               AS talking,
         (SELECT COALESCE(SUM(turns), 0) FROM pm)                AS turns,
         (SELECT COALESCE(SUM(replied), 0) FROM pm)              AS replied,
         (SELECT MIN(CASE WHEN r >= CEIL(0.50 * n) THEN turns END) FROM rk) AS p50_turns
  FROM den d
)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  CASE WHEN active < 5 THEN NULL ELSE active END                                            AS active_sessions_denominator,
  CASE WHEN talking BETWEEN 1 AND 4 OR (active - talking) BETWEEN 1 AND 4 THEN NULL ELSE talking END
                                                                                            AS sessions_with_player_message,
  CASE WHEN active < 5 OR talking BETWEEN 1 AND 4 OR (active - talking) BETWEEN 1 AND 4 THEN NULL
       ELSE ROUND(100 * talking / active, 1) END                                            AS talking_share_of_active_pct,
  CASE WHEN talking < 5 THEN NULL ELSE turns END                                            AS player_message_turns,
  CASE WHEN talking < 5 THEN NULL ELSE ROUND(turns / talking, 1) END                        AS avg_turns_per_talking_session,
  CASE WHEN talking < 5 THEN NULL ELSE p50_turns END                                        AS median_turns_per_talking_session,
  CASE WHEN talking < 5 OR replied BETWEEN 1 AND 4 OR (turns - replied) BETWEEN 1 AND 4 THEN NULL
       ELSE ROUND(100 * replied / turns, 1) END                                             AS replied_share_of_turns_pct
FROM agg;

-- S6. 힌트 · NPC 기록 진단(metric, value) — unlock_hint 가 0 일 때 「안 썼다」 인지 「기록되지 않았다」 인지 가른다.
--   hint_offers_*      : 서버가 동행 대사에 힌트 제안(suggest_hint)을 실은 npc_turn 수. 0 이면 제안 자체가 없었다.
--   unlock_hint_*      : 서버 힌트 API 성공 기록(hint_unlocked · already_unlocked). 실패 요청(409 · 422)은 행이 없다.
--   npc_turn_trigger_* : trigger 별 npc_turn 수. other_or_missing 이 0 이 아니면 옛 형식 행(백필 · 통계 해석 확인).
--   [F] 대화 메뉴 「힌트를 주세요」와 동행 제안 수락은 확인에 「네」 하고 성공했을 때만 unlock_hint 로 남는다(머리말 6). 메뉴에서 고른 것
--   자체는 베타 기록 help_event `request:hint`(S7)로 본다. **운영 전용 — 작은 원값(S5 가 가린 값 포함)이 그대로 나온다.**
WITH prm AS (
  SELECT CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
         CAST(@asof_utc AS DATETIME(6)) AS asof_utc, CAST(COALESCE(@exclude_anon_ids, '[]') AS JSON) AS ex_anons
),
base AS (
  SELECT p.id AS sid
  FROM play_sessions p CROSS JOIN prm
  LEFT JOIN app_users u ON u.id = p.owner_user_id
  WHERE p.case_id = 'naju-angam-01' AND p.content_version = @content_version
    AND p.created_at >= prm.from_utc AND p.created_at < prm.to_utc AND p.created_at < prm.asof_utc
    AND (u.id IS NULL OR (u.role <> 'admin' AND u.is_test = 0))
    AND NOT JSON_CONTAINS(prm.ex_anons, JSON_QUOTE(p.anonymous_session_id))
),
ev AS (
  SELECT e.play_session_id AS sid, e.interaction_type, e.result_type,
         CASE WHEN e.interaction_type = 'npc_turn'
              THEN COALESCE(JSON_UNQUOTE(JSON_EXTRACT(e.payload_json, '$.trigger')), '(missing)') END AS trg,
         (e.interaction_type = 'npc_turn'
          AND JSON_TYPE(JSON_EXTRACT(e.response_json, '$.suggest_hint_puzzle_id')) = 'STRING') AS offered
  FROM base b
  JOIN interaction_events e ON e.play_session_id = b.sid
  CROSS JOIN prm
  WHERE e.created_at < prm.asof_utc AND e.interaction_type IN ('npc_turn', 'unlock_hint')
)
SELECT /*+ MAX_EXECUTION_TIME(60000) */ 'hint_offers_events' AS metric, COALESCE(SUM(offered), 0) AS value FROM ev
UNION ALL SELECT 'hint_offers_sessions', COUNT(DISTINCT CASE WHEN offered THEN sid END) FROM ev
UNION ALL SELECT 'unlock_hint_events:hint_unlocked', COALESCE(SUM(interaction_type = 'unlock_hint' AND result_type = 'hint_unlocked'), 0) FROM ev
UNION ALL SELECT 'unlock_hint_events:already_unlocked', COALESCE(SUM(interaction_type = 'unlock_hint' AND result_type = 'already_unlocked'), 0) FROM ev
UNION ALL SELECT 'unlock_hint_sessions', COUNT(DISTINCT CASE WHEN interaction_type = 'unlock_hint' THEN sid END) FROM ev
UNION ALL SELECT 'npc_turn_trigger:player_message', COALESCE(SUM(trg = 'player_message'), 0) FROM ev
UNION ALL SELECT 'npc_turn_trigger:auto', COALESCE(SUM(trg = 'auto'), 0) FROM ev
UNION ALL SELECT 'npc_turn_trigger:other_or_missing', COALESCE(SUM(trg NOT IN ('player_message', 'auto')), 0) FROM ev;

ROLLBACK;


-- ---------------------------------------------------------------- [운영] S7 · [공유] S8. 베타 기록(beta_events) — 산출 등급 B
-- beta_events 는 게스트 정기 파기 대상이 아니다(12/31 종료 파기, PM 승인) — 이 묶음은 첫 파기 뒤에도 같은 값이 나온다.
-- 회원 내부 계정(관리자 · 테스트)은 app_user_id 로 뺀다. 참여 코드만 있는(app_user_id 없음) 기록은 내부 계정을 가릴 수 없다(한계).
-- data JSON 은 읽지 않는다 — 유형(event_type) · 단계(phase, FE 가 정한 코드) · 회차 키(run_id, 집계 안에서만)만 쓴다.
-- 수집 대상(12/03 독립 검토 R06 정정 — 12/02 의 「모든 플레이어 브라우저가 보낸다」는 틀렸다). 브라우저 전송과 서버 저장을 나눠 본다:
--   * 브라우저 전송(`src/beta/betaLog.ts`): 빌드 설정(`VITE_BETA_LOG` 가 off 가 아님)인 동안, **로그인한 회원**이거나 주소 `?pc=` 로 받은
--     **참여 코드가 있는** 브라우저만 보낸다. 둘 다 없으면 쌓인 기록을 버리고 멈춘다(로그인 안 한 게스트 단독은 보내지 않는다).
--   * 서버 저장(`app/api/v1/beta_events.py`): `BETA_EVENTS_ENABLED` 가 켜져 있을 때 ① 기록의 계정(acct)이 지금 로그인 쿠키 계정과 같으면
--     그 회원으로(`app_user_id`), ② 계정 없이 만든 기록에 참여 코드가 있으면 계정 없이(`participant_code`) 저장한다. 그 밖은 `ignored`.
--     한계: 서버는 참여 코드의 **형식**(`^[A-Z0-9-]{4,16}$`)만 본다 — 발급한 코드 목록과 대조하지 않으므로 「유효한 코드」는 형식이 맞는 코드다.
--     이것은 **기존 보안 우려**(로그인 없이 형식만 맞춘 코드로 기록을 넣을 수 있음)로 기록만 한다 — 이 작업에서 새 검증 정책은 만들지 않았다.
--     ②의 행에도 게스트 쿠키가 있으면 `guest_session_id` 가 함께 남는다.
--   * 운영 집계 결과(12/02 완료, PM 확인): 집계에 들어간 기록은 **회원 기록만**이었다(참여 코드만 있는 기록 없음). 다른 기간 · 기준 시각에
--     다시 돌리면 ②가 섞일 수 있다.
--   집계는 받은 시각(`received_at`) 기간 · 내부 회원 제외만 거른다.
-- 서버 회차 ≠ 베타 run: S2 · S5 는 서버 `play_sessions`(서버에 연결돼 만든 회차, 생성 시각 기간)를, S7 · S8 은 브라우저 run_id(서버 회차와
--   1:1 이 아니고, 받은 시각 기간)를 센다. 두 묶음의 분모를 섞어 나누지 않는다.
START TRANSACTION READ ONLY;

-- S7. 유형 · 단계별 건수 — 무엇이 쌓였는지 먼저 본다. runs = 서로 다른 run_id 수(브라우저 회차, 「처음부터 다시」마다 새로).
--     member_principals · guest_principals 는 대략값: 같은 사람이 게스트 → 로그인하면 양쪽에 한 번씩 세어진다.
WITH prm AS (
  SELECT CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
         CAST(@asof_utc AS DATETIME(6)) AS asof_utc
)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  b.event_type, b.phase,
  COUNT(*)                                                         AS events,
  COUNT(DISTINCT b.run_id)                                         AS runs,
  COUNT(DISTINCT b.app_user_id)                                    AS member_principals,
  COUNT(DISTINCT CASE WHEN b.app_user_id IS NULL THEN b.guest_session_id END) AS guest_principals,
  SUM(b.app_user_id IS NULL AND b.guest_session_id IS NULL)        AS events_without_account
FROM beta_events b CROSS JOIN prm
LEFT JOIN app_users u ON u.id = b.app_user_id
WHERE b.received_at >= prm.from_utc AND b.received_at < prm.to_utc AND b.received_at < prm.asof_utc
  AND (u.id IS NULL OR (u.role <> 'admin' AND u.is_test = 0))
GROUP BY b.event_type, b.phase
ORDER BY b.event_type, b.phase;

-- S8. 엔딩 도달 — 회차(run) 단위. 분모 = 나주에서 조작 가능 상태에 도달한 회차(stage_reached · naju_controllable).
--     분자 = 그중 run_state 가 released 또는 dawn(엔딩 단계, 저장에서 되살린 것 제외 — FE origin=live 만 보냄)인 회차.
--     베타 기록이 켜진 브라우저만 들어간다. 「처음부터 다시」는 새 회차라 회차 수가 사람 수보다 많다.
--     **엔딩 도달률 ≠ 서버 완주율**: 서버는 나주 v1 사건 완료를 기록하지 않는다(S4 = 0). 이 값은 「베타 run 중 엔딩 단계에 닿은 비율」로만 쓴다.
WITH prm AS (
  SELECT CAST(@from_utc AS DATETIME(6)) AS from_utc, CAST(@to_utc AS DATETIME(6)) AS to_utc,
         CAST(@asof_utc AS DATETIME(6)) AS asof_utc
),
ev AS (
  SELECT b.run_id, b.event_type, b.phase
  FROM beta_events b CROSS JOIN prm
  LEFT JOIN app_users u ON u.id = b.app_user_id
  WHERE b.received_at >= prm.from_utc AND b.received_at < prm.to_utc AND b.received_at < prm.asof_utc
    AND (u.id IS NULL OR (u.role <> 'admin' AND u.is_test = 0))
    AND b.run_id IS NOT NULL
),
r AS (
  SELECT run_id,
         MAX(event_type = 'stage_reached' AND phase = 'naju_controllable') AS controllable,
         MAX(event_type = 'run_state' AND phase IN ('released', 'dawn'))   AS ending
  FROM ev GROUP BY run_id
),
c AS (SELECT SUM(controllable) AS n, SUM(controllable AND ending) AS k FROM r)
SELECT /*+ MAX_EXECUTION_TIME(60000) */
  CASE WHEN COALESCE(n, 0) < 5 THEN NULL ELSE n END                                         AS controllable_runs,
  CASE WHEN COALESCE(n, 0) < 5 OR k BETWEEN 1 AND 4 OR (n - k) BETWEEN 1 AND 4 THEN NULL ELSE k END AS ending_runs,
  CASE WHEN COALESCE(n, 0) < 5 OR k BETWEEN 1 AND 4 OR (n - k) BETWEEN 1 AND 4 THEN NULL
       ELSE ROUND(100 * k / n, 1) END                                                       AS ending_share_of_controllable_pct
FROM c;

ROLLBACK;

-- =====================================================================================================
-- 실행 순서: S0 → S1(판 번호 · 저장 키 확인, 이상이면 멈춤) → S2 · S3 → S4 · S5 · S6 → S7 · S8.
-- 결과 파일은 비공개 채널로 BE 에 전달 → BE 가 S0 · S1 · S4 · S6 · S7 을 점검한 뒤 머리말의 발표 허용 목록 값만 역산 규칙에 맞춰
-- 발표용 표로 옮긴다(결과 원문을 그대로 발표하지 않는다).
-- 결과 원문은 첫 게스트 파기 뒤 다시 만들 수 없다 — PM 이 정한 비공개 위치에 12/31 까지 보관하고 그 뒤 파기한다.
-- 검증: 격리 MySQL 8.0.46(3308) · PR #117 합성 데이터 + 추가 시나리오 · 예상값 대조 통과(12/02). 8.4.11 실행 미검증.
-- =====================================================================================================
