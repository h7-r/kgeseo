"""기존 회차의 마지막 플레이 시각(`play_sessions.last_played_at`) 백필 v0.1 (GUEST-D2 · STEP 20-2C-3B, 12/02).

운영 CLI `scripts.backfill_last_played_at` 전용. HTTP · 자동 실행은 없다. MySQL 전용 SQL(JSON 함수)이다.
설계: `docs/guest_data_retention_design_v0.1.md` §4 · §5 · §9-4.

[값 — 앱 기록과 같은 정의] 앱(STEP 20-2C-3A, `app.services.play_activity`)은 회차 생성 · 상호작용 · 힌트 요청 ·
NPC player_message 가 확정될 때 그 이벤트 `created_at` 을 기록한다. 그 쓰기 경로는 모두 `interaction_events` 한 행을 남기므로
기존 회차의 값은
    GREATEST(created_at, 그 회차 이벤트 중 「NPC auto 턴」을 뺀 created_at 최댓값)
이고, 이것이 앱이 처음부터 기록했다면 가졌을 값과 같다. `updated_at` 은 쓰지 않는다(상태가 바뀐 때만 갱신 — 오답 · 힌트 다시 보기 ·
NPC 를 놓친다).

[보수적 포함 — 설계 §5-2 승인 기준, 12/01 운영 조회 0건] 지금 코드가 만들지 않는 행도 플레이어 활동으로 넣는다(늦어지는 쪽 = 더 보관):
- `payload_json.trigger` 가 없거나 player_message · auto 가 아닌 `npc_turn` — 옛 형식. auto 로 단정할 근거가 없다.
- HTTP 에 연결된 기록 경로(`CONNECTED_TYPES`)가 아닌 이벤트 유형(옛 · 미연결 서비스 `npc_suggestion_*` 등).
두 경우는 dry-run 에 따로 센다(`conservative_*`).

[대상 · 보호]
- `last_played_at IS NULL` 인 회차만. 이미 값이 있는 회차(앱이 기록)는 건드리지 않는다.
- 소유자 두 열이 모두 NULL 인 레거시 회차(GUEST-D13)는 NULL 로 둔다 — 정기 파기도 고르지 않는다(이중 보호).
- 회원 · 승계 · 게스트 회차는 같은 정의로 채운다(앱이 소유자와 무관하게 기록하는 것과 같다). 파기 범위(순수 게스트만)와 별개다.
- 근거가 기준 시각보다 뒤(시계 이상 — 생성 시각이나 이벤트가 `now` 뒤)인 회차는 NULL 로 둔다(`kept_null_future`).

[배치 · 동시성] 배치 = 회차 기본 키 순 `batch_size` 개.
1. 대상 키를 잠금 없이 고른다(읽기 트랜잭션 하나, 바로 끝낸다).
2. 배치 트랜잭션: (a) 값을 **잠금 없는 일반 SELECT**(일관된 읽기)로 계산하고, (b) **`play_sessions` 행만** 바꾸는 조건부 UPDATE 하나로
   쓴다 — `WHERE id IN … AND last_played_at IS NULL AND 레거시 아님`. 시각 이상(값 > `now`)인 키는 쓰지 않는다.
   - 이벤트 표를 DML 안에서 읽지 않는다: REPEATABLE-READ 의 UPDATE 서브쿼리는 이벤트 색인에 공유 next-key 잠금을 걸고, 앱의 이벤트
     INSERT 와 교착해 **사용자 요청을 실패시켰다**(12/02 격리 시험에서 재현 → 이 방식으로 바꿈). 지금 UPDATE 는 회차 행(기본 키)만 잠근다.
   - 오래된 스냅숏으로 덮지 않는다: InnoDB UPDATE 는 대상 행을 **현재 읽기**(배타 잠금)로 판정한다. 앱(3A)은 플레이어 이벤트와
     `last_played_at` 을 같은 트랜잭션에서 commit 하므로, (a) 뒤에 생긴 활동은 그 행을 NULL 이 아니게 만들어 (b) 의 조건에서 빠지고,
     commit 전이면 행 잠금을 기다린 뒤 최신 값으로 다시 판정한다.
3. 1205 · 1213 이면 같은 키로 새 트랜잭션에서 다시 한다(최대 `BATCH_ATTEMPTS`, 멱등). 다른 오류는 그 배치만 롤백하고 멈춘다.
4. commit 뒤 확인(잠금 없는 읽기): 갱신하지 않은 키를 분류한다 — 없어짐(삭제) · 아직 NULL(시각 이상 · 레거시로 바뀜) · 값 있음(앱이 먼저
   기록). 그리고 갱신한 키에 우리가 쓴 값보다 늦은 플레이어 이벤트가 있으면(활동 시각을 기록하지 않는 **옛 앱 버전**이 배포 중
   이벤트만 남긴 경우) 앞으로만 고친다(`last_played_at < 새 값` 일 때만, `corrected_after_update`). 3A 앱만 돌면 0 이다.
실행 잠금(CLI 의 GET_LOCK, 정기 파기와 같은 이름)은 배치 시도 · 보정 쓰기 시도마다 트랜잭션 전에 `lock_check` 로 확인한다.
잠금을 잃으면 더 쓰지 않는다. 보정도 1205 · 1213 이면 같은 회차로 다시 한다(최대 `BATCH_ATTEMPTS`, `< 새 값` 조건이라 멱등).

[기록] 출력 · 결과는 건수 · 배치 수 · 오류 종류 이름 · 고정 사유 코드뿐 — 회차 · 회원 · 익명 id, 시각 값, payload 는 내지 않는다.
"""

from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy import bindparam, case, or_, text, update
from sqlalchemy.exc import OperationalError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.models.play_session import PlaySession
from app.services import data_retention as retention
from app.services.play_activity import TRIGGER_SQL, auto_event_sql, player_event_sql

DEFAULT_BATCH_SIZE = 500  # GUEST-D7(12/02 정정) — 정기 파기 CLI 와 같은 기본값
BATCH_ATTEMPTS = 3

# HTTP 에 연결된 쓰기 경로가 남기는 interaction_type(상호작용 6종 · 힌트 · NPC 턴). 이 밖의 유형은 보수적으로 포함하고 따로 센다.
CONNECTED_TYPES = (
    "submit_answer",
    "combine_clues",
    "inspect",
    "navigate",
    "select_choice",
    "complete",
    "unlock_hint",
    "npc_turn",
)

# 플레이어 이벤트 판정 SQL 조각은 앱 기록 · 백필 · 파기 계획이 함께 쓰도록 `app.services.play_activity` 에 둔다(정의 하나)
_TRIGGER = TRIGGER_SQL
_is_auto = auto_event_sql
_is_player = player_event_sql


_NOT_LEGACY = (
    "(p.owner_user_id IS NOT NULL OR p.owner_anonymous_session_id IS NOT NULL)"
)
_CONNECTED_LIST = ", ".join(f"'{name}'" for name in CONNECTED_TYPES)

_PLAN_SQL = text(
    f"""
SELECT
  COUNT(*)                                                         AS reviewed,
  COALESCE(SUM(s.lpa_set), 0)                                      AS already_set,
  COALESCE(SUM(NOT s.lpa_set AND s.legacy), 0)                     AS legacy_protected,
  COALESCE(SUM(NOT s.lpa_set AND NOT s.legacy AND s.future), 0)    AS kept_null_future,
  COALESCE(SUM(s.ok), 0)                                           AS restorable,
  COALESCE(SUM(s.ok AND NOT s.by_event), 0)                        AS basis_created_at,
  COALESCE(SUM(s.ok AND s.by_event), 0)                            AS basis_event,
  COALESCE(SUM(s.ok AND s.member), 0)                              AS owner_member,
  COALESCE(SUM(s.ok AND NOT s.member), 0)                          AS owner_guest,
  COALESCE(SUM(s.ok AND s.trigger_unknown), 0)                     AS conservative_npc_trigger_unknown,
  COALESCE(SUM(s.ok AND s.unlisted_type), 0)                       AS conservative_unlisted_type,
  COALESCE(SUM(s.ok AND s.auto_later), 0)                          AS auto_turn_after_value
FROM (
  SELECT
    (p.last_played_at IS NOT NULL)                                     AS lpa_set,
    (NOT {_NOT_LEGACY})                                                AS legacy,
    (p.owner_user_id IS NOT NULL)                                      AS member,
    (p.created_at > :now OR COALESCE(ev.max_player, p.created_at) > :now) AS future,
    (ev.max_player IS NOT NULL AND ev.max_player > p.created_at)       AS by_event,
    COALESCE(ev.trigger_unknown, 0) > 0                                AS trigger_unknown,
    COALESCE(ev.unlisted_type, 0) > 0                                  AS unlisted_type,
    (ev.max_auto IS NOT NULL
     AND ev.max_auto > GREATEST(p.created_at, COALESCE(ev.max_player, p.created_at))) AS auto_later,
    (p.last_played_at IS NULL AND {_NOT_LEGACY}
     AND p.created_at <= :now AND COALESCE(ev.max_player, p.created_at) <= :now) AS ok
  FROM play_sessions p
  LEFT JOIN (
    SELECT e.play_session_id,
           MAX(CASE WHEN {_is_player("e")} THEN e.created_at END)                AS max_player,
           MAX(CASE WHEN {_is_auto("e")} THEN e.created_at END)                  AS max_auto,
           SUM(e.interaction_type = 'npc_turn'
               AND {_TRIGGER.format(e="e")} NOT IN ('player_message', 'auto'))   AS trigger_unknown,
           SUM(e.interaction_type NOT IN ({_CONNECTED_LIST}))                    AS unlisted_type
    FROM interaction_events e
    GROUP BY e.play_session_id
  ) ev ON ev.play_session_id = p.id
) s
"""
)

_SELECT_IDS_SQL = text(
    f"""
SELECT p.id FROM play_sessions p
WHERE p.last_played_at IS NULL AND {_NOT_LEGACY} AND p.id > :cursor
ORDER BY p.id
LIMIT :limit
"""
)

# 잠금 없는 일반 SELECT(일관된 읽기) — 이벤트 표에 잠금을 걸지 않는다
_VALUES_SQL = text(
    f"""
SELECT p.id, p.created_at, p.last_played_at,
       (SELECT MAX(e.created_at) FROM interaction_events e
        WHERE e.play_session_id = p.id AND {_is_player("e")}) AS max_player
FROM play_sessions p
WHERE p.id IN :ids
"""
).bindparams(bindparam("ids", expanding=True))


def _update_statement(values: dict[str, datetime]):
    """회차 행만 바꾼다. 조건은 현재 읽기로 다시 판정된다(NULL · 레거시 아님)."""
    return (
        update(PlaySession)
        .where(
            PlaySession.id.in_(list(values)),
            PlaySession.last_played_at.is_(None),
            or_(
                PlaySession.owner_user_id.is_not(None),
                PlaySession.owner_anonymous_session_id.is_not(None),
            ),
        )
        .values(last_played_at=case(values, value=PlaySession.id))
        .execution_options(synchronize_session=False)
    )


def _forward_statement(play_session_id: str, value: datetime):
    """옛 앱 버전이 남긴 더 늦은 이벤트를 앞으로만 반영한다(앱의 기록 규칙과 같은 `< 새 값`)."""
    return (
        update(PlaySession)
        .where(PlaySession.id == play_session_id, PlaySession.last_played_at < value)
        .values(last_played_at=value)
        .execution_options(synchronize_session=False)
    )


def _value(created_at: datetime, max_player: datetime | None) -> datetime:
    return created_at if max_player is None or max_player < created_at else max_player


_CLASSIFY_SQL = text(
    """
SELECT COUNT(*) AS present, COALESCE(SUM(p.last_played_at IS NULL), 0) AS still_null
FROM play_sessions p WHERE p.id IN :ids
"""
).bindparams(bindparam("ids", expanding=True))


@dataclass(frozen=True)
class BackfillPlan:
    """dry-run 집계(건수만). restorable = 지금 실행하면 채울 회차 수(실행 때 데이터가 바뀌면 달라질 수 있는 예상값)."""

    reviewed: int
    already_set: int
    legacy_protected: int
    kept_null_future: int
    restorable: int
    basis_created_at: int
    basis_event: int
    owner_member: int
    owner_guest: int
    conservative_npc_trigger_unknown: int
    conservative_unlisted_type: int
    auto_turn_after_value: int


@dataclass
class BackfillResult:
    expected: BackfillPlan | None
    updated: int = 0
    batches: int = 0
    reviewed_keys: int = 0
    kept_null: int = 0  # 갱신 시점에 시각 이상 · 레거시로 바뀌어 NULL 로 남은 키
    set_concurrently: int = 0  # 고른 뒤 앱이 먼저 활동을 기록한 키(덮지 않음)
    deleted_concurrently: int = 0  # 고른 뒤 없어진 키
    corrected_after_update: int = (
        0  # 쓴 뒤 더 늦은 플레이어 이벤트가 보여 앞으로 고친 키(옛 앱 버전 대비)
    )
    error_code: str | None = None
    lock_lost: str | None = None
    retries: list[int] = field(default_factory=list)  # 재시도한 MySQL 오류 번호(값만)


def _count(value) -> int:
    return int(value or 0)


async def plan(db: AsyncSession, now: datetime) -> BackfillPlan:
    """읽기 전용 트랜잭션 하나로 센다(이 세션의 첫 문장이어야 한다). 쓰지 않는다."""
    await db.execute(text("SET TRANSACTION READ ONLY"))
    row = (await db.execute(_PLAN_SQL, {"now": now})).mappings().one()
    await db.rollback()
    return BackfillPlan(**{key: _count(value) for key, value in row.items()})


async def _select_ids(sessions, cursor: str, limit: int) -> list[str]:
    async with sessions() as db:
        ids = [
            row[0]
            for row in await db.execute(
                _SELECT_IDS_SQL, {"cursor": cursor, "limit": limit}
            )
        ]
        await db.rollback()
    return ids


async def _update(
    sessions, ids: Sequence[str], now: datetime, lock_check, result
) -> int:
    for attempt in range(1, BATCH_ATTEMPTS + 1):
        if lock_check is not None:
            await lock_check()  # RunLockLost 는 재시도하지 않고 올린다
        try:
            async with sessions() as db, db.begin():
                rows = (await db.execute(_VALUES_SQL, {"ids": list(ids)})).all()
                values = {
                    row.id: _value(row.created_at, row.max_player)
                    for row in rows
                    # 이미 값이 있으면(스냅숏 기준) 쓰지 않는다 · 시각 이상(기준 시각 뒤)은 NULL 로 둔다
                    if row.last_played_at is None
                    and row.created_at <= now
                    and (row.max_player is None or row.max_player <= now)
                }
                if not values:
                    return 0
                return (await db.execute(_update_statement(values))).rowcount
        except OperationalError as error:
            code = retention._mysql_error_code(error)
            if (
                attempt == BATCH_ATTEMPTS
                or code not in retention.RETRYABLE_MYSQL_ERRORS
            ):
                raise
            result.retries.append(code)
    raise AssertionError("unreachable")  # pragma: no cover


async def _classify(sessions, ids: Sequence[str]) -> tuple[int, int]:
    async with sessions() as db:
        row = (await db.execute(_CLASSIFY_SQL, {"ids": list(ids)})).one()
        await db.rollback()
    return _count(row.present), _count(row.still_null)


async def _correct_one(
    sessions, play_session_id: str, value: datetime, lock_check, result
) -> int:
    """보정 쓰기 하나. 시도마다(재시도 포함) 트랜잭션 전에 실행 잠금을 확인한다 — 잠금을 잃으면 RunLockLost 로 더 쓰지 않는다."""
    for attempt in range(1, BATCH_ATTEMPTS + 1):
        if lock_check is not None:
            await lock_check()  # RunLockLost 는 재시도하지 않고 올린다
        try:
            async with sessions() as db, db.begin():
                return (
                    await db.execute(_forward_statement(play_session_id, value))
                ).rowcount
        except OperationalError as error:
            code = retention._mysql_error_code(error)
            if (
                attempt == BATCH_ATTEMPTS
                or code not in retention.RETRYABLE_MYSQL_ERRORS
            ):
                raise
            result.retries.append(code)
    raise AssertionError("unreachable")  # pragma: no cover


async def _correct_forward(
    sessions, ids: Sequence[str], now: datetime, lock_check, result
) -> None:
    """commit 뒤 잠금 없이 다시 읽어, 값보다 늦은 플레이어 이벤트가 있으면 앞으로만 고친다(3A 앱만 돌면 대상 없음).

    보정은 회차마다 따로 commit 한다. commit 한 건수는 곧바로 `result.corrected_after_update` 에 더하므로, 뒤의 보정이
    실패하거나 잠금을 잃어도 이미 commit 한 보정 수가 결과에 남는다(12/03 3E 독립 검토 R04).
    """
    async with sessions() as db:
        rows = (await db.execute(_VALUES_SQL, {"ids": list(ids)})).all()
        await db.rollback()
    stale = {
        row.id: row.max_player
        for row in rows
        if row.last_played_at is not None
        and row.max_player is not None
        and row.last_played_at < row.max_player <= now
    }
    for play_session_id, value in stale.items():
        result.corrected_after_update += await _correct_one(
            sessions, play_session_id, value, lock_check, result
        )


async def run(
    sessions: async_sessionmaker[AsyncSession],
    now: datetime,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    lock_check: retention.LockCheck | None = None,
    expected: BackfillPlan | None = None,
) -> BackfillResult:
    """배치를 대상이 없을 때까지. 오류 · 잠금 유실이면 그때까지 commit 한 건수와 사유를 돌려준다(예외를 밖으로 내지 않는다)."""
    retention.check_batch_size(batch_size)
    result = BackfillResult(expected=expected)
    cursor = ""
    try:
        while True:
            if lock_check is not None:
                await lock_check()
            ids = await _select_ids(sessions, cursor, batch_size)
            if not ids:
                return result
            updated = await _update(sessions, ids, now, lock_check, result)
            result.batches += 1
            result.updated += updated
            result.reviewed_keys += len(ids)
            present, still_null = await _classify(sessions, ids)
            result.deleted_concurrently += len(ids) - present
            result.kept_null += still_null
            result.set_concurrently += max(present - still_null - updated, 0)
            await _correct_forward(sessions, ids, now, lock_check, result)
            cursor = ids[-1]
    except retention.RunLockLost as lost:
        result.lock_lost = lost.reason
        result.error_code = "RunLockLost"
    except SQLAlchemyError as error:
        result.error_code = type(error).__name__
    return result
