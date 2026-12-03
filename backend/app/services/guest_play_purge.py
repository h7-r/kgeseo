"""게스트 플레이 데이터 정기 파기 `guest_play_purge` v0.1 (GUEST-D1 · D3 · D5 · D6 · D13, STEP 20-2C-3C, 12/02).

`app.services.data_retention` 의 일곱째 작업이다(운영 CLI `scripts.purge_retention_data --tasks guest_play_purge`). 설계:
`docs/guest_data_retention_design_v0.1.md` §4 · §6 · §7 · §8 · §9. MySQL 전용 문장(잠금 · 상관 서브쿼리)을 쓴다.

[회차 대상 — 회차별 30일(GUEST-D1 · D4 `<=`)] 아래를 **모두** 만족하는 회차만:
- 순수 게스트 소유: `owner_user_id IS NULL AND owner_anonymous_session_id IS NOT NULL`(회원 · 승계 회차, 레거시 GUEST-D13 제외)
- `last_played_at IS NOT NULL AND last_played_at <= now − 30일`(NULL = 백필 전 → 보호, 같은 게스트의 최근 회차는 자기 값으로 보호)
- 그 게스트가 아직 유효(폐기 안 됨 · 만료 전)하지 않다 — 산술상 늘 참(발급 + 14일 < 30일)이지만 수명 설정이 바뀌어도 이어 할 수 있는
  회차를 지우지 않게 문장마다 다시 본다(`protected_active_guest`).

[배치 = 트랜잭션 하나 · 잠금 순서(승계와 같은 「게스트 → 회차」)]
 1. (잠금 없이) 대상 회차 키를 기본 키 순으로 고른다.
 2. 그 회차들의 게스트 행 `FOR UPDATE`(승계 `_transfer` 의 첫 잠금과 같은 행) — 이후 승계 · 신규 회차(게스트 FOR SHARE)는 기다린다.
 3. 회차 행 `FOR UPDATE` + 대상 조건 재판정(현재 읽기) → 확정 회차. 선정 뒤 활동 · 승계로 조건이 깨진 회차는 여기서 빠진다.
 4. 확정 회차의 `interaction_events` 삭제(FK RESTRICT 라 먼저) → 5. 확정 회차를 기본 키로 삭제(잠근 행이라 조건이 바뀔 수 없다 ·
    건수가 확정 수와 다르면 배치 전체 rollback). `npc_turn_requests` → `npc_turn_response_bodies` 는 FK ON DELETE CASCADE 로 함께
    지워진다(건수는 지우기 전에 센다).
 6. 식별자(이 배치에서 회차를 지운 게스트마다): 그 익명 세션을 가리키는 회차가 **두 열 모두 하나도 없고** 승계 기록이 없고 만료됐으면
    `guest_sessions` 삭제, 이어서 그 게스트 행을 모두 지웠고 회차 참조가 없는 만료 익명 세션 삭제. 남으면 `kept_*`(오류 아님) —
    회원 회차가 참조하는 익명 세션 · 승계 게스트(GUEST-D6) · 다른 회차가 남은 게스트 · 게스트 행 없는 옛 익명 세션은 그대로다.
 7. 배치에 자리가 남으면 **회차 없는 게스트**(GUEST-D3: 발급 + 44일 ≤ now 그리고 만료 + 30일 ≤ now, 승계 기록 · 회차 참조 없음)를
    같은 방식(게스트 FOR UPDATE · 조건 재확인 → 게스트 → 익명 세션)으로 정리한다.
[잠금 범위] DML(DELETE) 안에 다른 표를 읽는 서브쿼리를 두지 않는다 — REPEATABLE-READ 의 DML 서브쿼리는 공유 next-key 잠금을 걸어
앱 요청과 교착할 수 있다(STEP 20-2C-3B 백필에서 재현). 참조 확인은 값 하나로 좁힌 현재 읽기(FOR SHARE), 삭제는 기본 키로만 하고,
FK RESTRICT 가 최종 방어다.
오류면 그 배치 전체가 rollback 된다(회차 · 이벤트 · 식별자 모두). 1205 · 1213 은 새 트랜잭션에서 다시 한다(data_retention 재시도 규칙).

[하지 않는 것] 회원 회차 · 회원 데이터 · `beta_events`(12/31 종료 파기, `guest_session_id` 는 FK 없는 가명 값으로 남는다) ·
`guest_session_transfers`(12/31) · 게스트 행이 없는 옛 익명 세션 · 레거시 회차.

[기록] 표별 건수만(id · 시각 · 이메일 없음).
"""

from datetime import datetime, timedelta

from sqlalchemy import and_, delete, exists, or_, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.anonymous_session import AnonymousSession
from app.models.guest_session import GuestSession, GuestSessionTransfer
from app.models.interaction_event import InteractionEvent
from app.models.npc_turn_idempotency import NpcTurnRequest, NpcTurnResponseBody
from app.models.play_session import PlaySession
from app.services.play_activity import player_event_sql

PLAY_RETENTION = timedelta(days=30)  # 마지막 플레이 30일(PM 승인)
# GUEST-D3: 회차 없는 게스트 — 발급 + 14일(만료) + 30일 = 44일
UNPLAYED_GUEST_RETENTION = timedelta(days=44)

# 결과 · 계획의 표별 건수 이름(출력 순서)
DELETED_KEYS = (
    "play_sessions",
    "interaction_events",
    "npc_turn_requests",
    "npc_turn_response_bodies",
    "guest_sessions",
    "anonymous_sessions",
)
# kept_* = 배치마다 식별자 정리에서 남긴 행 수(오류 아님). 한 게스트의 회차가 여러 배치에 걸치면 배치마다 센다 — 삭제 건수와 달리
# 고유 행 수가 아니다. 후보는 게스트(익명 세션) 순으로 골라 같은 게스트 회차가 한 배치에 모이게 한다(설계 §8).
RESULT_KEYS = (*DELETED_KEYS, "kept_guest_sessions", "kept_anonymous_sessions")
PLAN_KEYS = (
    *DELETED_KEYS,
    "protected_null_last_played",
    # 위의 부분집합 — 백필 기준(생성 · 플레이어 이벤트가 모두 기준 시각 이전)으로는 채워졌어야 하는 NULL. 백필 뒤 0 이어야 한다
    # (0 이 아니면 백필 누락 · 미실행). 나머지(시계 이상으로 백필이 NULL 로 둔 회차)는 정상 보호다(12/02 STEP 20-2C-3E)
    "protected_null_backfill_missing",
    "protected_recent",
    "protected_active_guest",
)


class GuestPurgeMismatch(SQLAlchemyError):
    """잠가 확정한 회차 수와 실제로 지운 회차 수가 다르다 — 배치 전체를 되돌린다(이벤트만 지워지는 일을 막는다)."""


def cutoff(now: datetime) -> datetime:
    return now - PLAY_RETENTION


def _active_guest(owner_anonymous_session_id, now: datetime):
    """그 익명 세션의 게스트가 아직 쓸 수 있는가(폐기 안 됨 · 만료 전)."""
    return exists().where(
        GuestSession.anonymous_session_id == owner_anonymous_session_id,
        GuestSession.revoked_at.is_(None),
        GuestSession.expires_at > now,
    )


def session_target_condition(now: datetime):
    return and_(
        PlaySession.owner_user_id.is_(None),
        PlaySession.owner_anonymous_session_id.is_not(None),
        PlaySession.last_played_at.is_not(None),
        PlaySession.last_played_at <= cutoff(now),
        ~_active_guest(PlaySession.owner_anonymous_session_id, now),
    )


def _referenced_by_session(anonymous_session_id):
    return exists().where(
        or_(
            PlaySession.anonymous_session_id == anonymous_session_id,
            PlaySession.owner_anonymous_session_id == anonymous_session_id,
        )
    )


def _transferred(guest_session_id):
    return exists().where(GuestSessionTransfer.guest_session_id == guest_session_id)


def unplayed_guest_condition(now: datetime):
    """GUEST-D3 — 회차가 없는(처음부터 · 이미 다 지워진) 게스트: 발급 44일 · 만료 30일이 모두 지났다."""
    return and_(
        GuestSession.created_at <= now - UNPLAYED_GUEST_RETENTION,
        GuestSession.expires_at <= cutoff(now),
        ~_transferred(GuestSession.id),
        ~_referenced_by_session(GuestSession.anonymous_session_id),
    )


async def _count(db: AsyncSession, statement) -> int:
    return int(await db.scalar(statement) or 0)


async def _purge_identifiers(
    db: AsyncSession, anonymous_ids: list[str], now: datetime, counts: dict
) -> None:
    """이 배치에서 회차를 지운(또는 고른) 익명 세션의 게스트 · 익명 행 정리. 남는 행은 kept_* 로 센다.

    참조(회차 두 열 · 승계 기록) 확인은 **그 익명 세션 · 게스트 값 하나만 현재 읽기**(`FOR SHARE`, 열마다 그 색인)로 한다 —
    DML 안의 서브쿼리(REPEATABLE-READ 에서 공유 next-key 잠금, OR 조건이면 넓게)로 하지 않는다. 지우기는 기본 키로만 한다.
    신규 회차 · 승계 · 회원 회차의 익명 세션 사용은 모두 그 게스트 행을 먼저 잠가야 하는데(유효한 게스트만), 대상 게스트는 만료됐고
    이 트랜잭션이 그 행을 배타 잠금 중이라 순환이 없다. 그래도 참조가 남아 있으면 FK RESTRICT(회차 → 익명 · 게스트 → 익명 ·
    승계 기록 → 게스트)가 삭제를 거부하고 배치 전체가 rollback 된다(fail closed).
    """
    for anonymous_id in sorted(set(anonymous_ids)):
        # 현재 읽기(FOR SHARE) — 한 익명 세션 값만, 열마다 그 열의 색인으로(OR 로 넓게 훑지 않는다). 스냅숏 뒤 commit 된
        # 참조도 본다. 신규 · 회원 회차 생성은 그 게스트 행 공유 잠금이 먼저라(이 트랜잭션이 배타 잠금 중) 순환이 없다.
        referenced = 0
        for column in (
            PlaySession.anonymous_session_id,
            PlaySession.owner_anonymous_session_id,
        ):
            referenced += len(
                (
                    await db.scalars(
                        select(PlaySession.id)
                        .where(column == anonymous_id)
                        .with_for_update(read=True)
                    )
                ).all()
            )
        guests = (
            await db.execute(
                select(GuestSession.id, GuestSession.expires_at)
                .where(GuestSession.anonymous_session_id == anonymous_id)
                .order_by(GuestSession.id)
                .with_for_update()  # 회차 단계에서 이미 잡은 행 — 회차 없는 게스트 단계에서도 같은 행
            )
        ).all()
        transferred = set(
            (
                await db.scalars(
                    select(GuestSessionTransfer.guest_session_id)
                    .where(
                        GuestSessionTransfer.guest_session_id.in_(
                            [row.id for row in guests]
                        )
                    )
                    .with_for_update(read=True)
                )
            ).all()
        )
        removable = [
            row.id
            for row in guests
            if referenced == 0 and row.expires_at <= now and row.id not in transferred
        ]
        removed = 0
        if removable:
            removed = (
                await db.execute(
                    delete(GuestSession)
                    .where(
                        GuestSession.id.in_(removable), GuestSession.expires_at <= now
                    )
                    .execution_options(synchronize_session=False)
                )
            ).rowcount
        counts["guest_sessions"] += removed
        counts["kept_guest_sessions"] += len(guests) - removed
        present = (
            await db.execute(
                select(AnonymousSession.expires_at)
                .where(AnonymousSession.id == anonymous_id)
                .with_for_update()
            )
        ).scalar_one_or_none()
        if present is None:
            continue
        # 이 트랜잭션에서 게스트 행을 지웠고 · 게스트 행이 하나도 안 남고 · 회차 참조가 없고 · 만료됐을 때만.
        # 게스트 행 없는 옛 익명 세션(이번에 지운 게스트가 없는 것)은 범위 밖(12/31)
        if removed == 0 or removed != len(guests) or referenced or present > now:
            counts["kept_anonymous_sessions"] += 1
            continue
        counts["anonymous_sessions"] += (
            await db.execute(
                delete(AnonymousSession)
                .where(AnonymousSession.id == anonymous_id)
                .execution_options(synchronize_session=False)
            )
        ).rowcount


async def purge_batch(db: AsyncSession, now: datetime, batch_size: int):
    """배치 하나(호출자가 연 트랜잭션 안). (고른 수, 지운 회차 수, 0, 표별 건수) — data_retention 러너 계약 + 건수."""
    counts = dict.fromkeys(RESULT_KEYS, 0)
    keys = (
        await db.execute(
            select(PlaySession.id, PlaySession.owner_anonymous_session_id)
            .where(session_target_condition(now))
            .order_by(PlaySession.owner_anonymous_session_id, PlaySession.id)
            .limit(batch_size)
        )
    ).all()
    picked = len(keys)
    if keys:
        ids = [row.id for row in keys]
        anonymous_ids = sorted({row.owner_anonymous_session_id for row in keys})
        # 2. 게스트 → 3. 회차(승계와 같은 순서). 조건은 잠근 현재 행으로 다시 본다
        await db.execute(
            select(GuestSession.id)
            .where(GuestSession.anonymous_session_id.in_(anonymous_ids))
            .order_by(GuestSession.id)
            .with_for_update()
        )
        confirmed = (
            await db.execute(
                select(PlaySession.id, PlaySession.owner_anonymous_session_id)
                .where(PlaySession.id.in_(ids), session_target_condition(now))
                .order_by(PlaySession.id)
                .with_for_update()
            )
        ).all()
        confirmed_ids = [row.id for row in confirmed]
        if confirmed_ids:
            # CASCADE 로 함께 지워질 행을 지우기 전에 같은 범위로 잠가 센다(현재 읽기 · FOR UPDATE) — 스냅숏 수가 아니라
            # 실제로 지워지는 행 수와 같다. 확정 회차는 배타 잠금 중이라 새 요청 행은 FK 확인(부모 공유 잠금)에서 기다리다 실패한다.
            counts["npc_turn_requests"] = len(
                (
                    await db.scalars(
                        select(NpcTurnRequest.turn_request_id)
                        .where(NpcTurnRequest.play_session_id.in_(confirmed_ids))
                        .with_for_update()
                    )
                ).all()
            )
            counts["npc_turn_response_bodies"] = len(
                (
                    await db.scalars(
                        select(NpcTurnResponseBody.turn_request_id)
                        .where(NpcTurnResponseBody.play_session_id.in_(confirmed_ids))
                        .with_for_update()
                    )
                ).all()
            )
            counts["interaction_events"] = (
                await db.execute(
                    delete(InteractionEvent)
                    .where(InteractionEvent.play_session_id.in_(confirmed_ids))
                    .execution_options(synchronize_session=False)
                )
            ).rowcount
            # 확정 회차는 이 트랜잭션이 배타 잠금 중이라 조건이 바뀔 수 없다 — 기본 키로만 지운다(DML 서브쿼리 잠금 없음)
            deleted = (
                await db.execute(
                    delete(PlaySession)
                    .where(PlaySession.id.in_(confirmed_ids))
                    .execution_options(synchronize_session=False)
                )
            ).rowcount
            if deleted != len(confirmed_ids):
                raise GuestPurgeMismatch("play session delete count mismatch")
            counts["play_sessions"] = deleted
            await _purge_identifiers(
                db,
                [row.owner_anonymous_session_id for row in confirmed],
                now,
                counts,
            )
    # 7. 남은 자리에 회차 없는 게스트(GUEST-D3)
    room = batch_size - picked
    if room > 0:
        guest_keys = (
            await db.execute(
                select(GuestSession.id)
                .where(unplayed_guest_condition(now))
                .order_by(GuestSession.id)
                .limit(room)
            )
        ).all()
        picked += len(guest_keys)
        if guest_keys:
            locked = (
                await db.execute(
                    select(GuestSession.id, GuestSession.anonymous_session_id)
                    .where(
                        GuestSession.id.in_([row.id for row in guest_keys]),
                        unplayed_guest_condition(now),
                    )
                    .order_by(GuestSession.id)
                    .with_for_update()
                )
            ).all()
            await _purge_identifiers(
                db, [row.anonymous_session_id for row in locked], now, counts
            )
    return picked, counts["play_sessions"], 0, counts


# ---------------------------------------------------------------- 계획(dry-run · execute 전 예상) — 읽기만

_T = """(
  {p}.owner_user_id IS NULL AND {p}.owner_anonymous_session_id IS NOT NULL
  AND {p}.last_played_at IS NOT NULL AND {p}.last_played_at <= :cutoff
  AND NOT EXISTS (SELECT 1 FROM guest_sessions ga WHERE ga.anonymous_session_id = {p}.owner_anonymous_session_id
                  AND ga.revoked_at IS NULL AND ga.expires_at > :now))"""


def _t(alias: str) -> str:
    return _T.format(p=alias)


# 회차를 다 지운 뒤 지울 게스트(D) · 회차 없는 게스트(I)
_GUEST_D = f"""(
  g.expires_at <= :now
  AND NOT EXISTS (SELECT 1 FROM guest_session_transfers t WHERE t.guest_session_id = g.id)
  AND EXISTS (SELECT 1 FROM play_sessions p WHERE p.owner_anonymous_session_id = g.anonymous_session_id AND {_t("p")})
  AND NOT EXISTS (SELECT 1 FROM play_sessions q
                  WHERE (q.anonymous_session_id = g.anonymous_session_id OR q.owner_anonymous_session_id = g.anonymous_session_id)
                    AND NOT {_t("q")}))"""
_GUEST_I = """(
  g.created_at <= :issued AND g.expires_at <= :cutoff
  AND NOT EXISTS (SELECT 1 FROM guest_session_transfers t WHERE t.guest_session_id = g.id)
  AND NOT EXISTS (SELECT 1 FROM play_sessions q
                  WHERE q.anonymous_session_id = g.anonymous_session_id OR q.owner_anonymous_session_id = g.anonymous_session_id))"""


def _plan_statements(now: datetime) -> dict:
    params = {
        "now": now,
        "cutoff": cutoff(now),
        "issued": now - UNPLAYED_GUEST_RETENTION,
    }
    target_ids = f"SELECT p.id FROM play_sessions p WHERE {_t('p')}"
    guest = f"({_GUEST_D} OR {_GUEST_I})"
    statements = {
        "play_sessions": f"SELECT COUNT(*) FROM play_sessions p WHERE {_t('p')}",
        "interaction_events": f"SELECT COUNT(*) FROM interaction_events e WHERE e.play_session_id IN ({target_ids})",
        "npc_turn_requests": f"SELECT COUNT(*) FROM npc_turn_requests r WHERE r.play_session_id IN ({target_ids})",
        "npc_turn_response_bodies": f"SELECT COUNT(*) FROM npc_turn_response_bodies b WHERE b.play_session_id IN ({target_ids})",
        "guest_sessions": f"SELECT COUNT(*) FROM guest_sessions g WHERE {guest}",
        # 익명 세션: 지울 게스트의 것 · 만료 · 그 익명 세션의 게스트가 모두 지울 대상 · 남는 회차 참조 없음(D · I 가 이미 확인)
        "anonymous_sessions": f"""
SELECT COUNT(*) FROM anonymous_sessions a
WHERE a.expires_at <= :now
  AND EXISTS (SELECT 1 FROM guest_sessions g WHERE g.anonymous_session_id = a.id AND {guest})
  AND NOT EXISTS (SELECT 1 FROM guest_sessions g WHERE g.anonymous_session_id = a.id AND NOT {guest})""",
        "protected_null_last_played": """
SELECT COUNT(*) FROM play_sessions p
WHERE p.owner_user_id IS NULL AND p.owner_anonymous_session_id IS NOT NULL AND p.last_played_at IS NULL""",
        "protected_null_backfill_missing": f"""
SELECT COUNT(*) FROM play_sessions p
WHERE p.owner_user_id IS NULL AND p.owner_anonymous_session_id IS NOT NULL AND p.last_played_at IS NULL
  AND p.created_at <= :now
  AND NOT EXISTS (SELECT 1 FROM interaction_events f
                  WHERE f.play_session_id = p.id AND {player_event_sql("f")} AND f.created_at > :now)""",
        "protected_recent": """
SELECT COUNT(*) FROM play_sessions p
WHERE p.owner_user_id IS NULL AND p.owner_anonymous_session_id IS NOT NULL AND p.last_played_at > :cutoff""",
        "protected_active_guest": """
SELECT COUNT(*) FROM play_sessions p
WHERE p.owner_user_id IS NULL AND p.owner_anonymous_session_id IS NOT NULL
  AND p.last_played_at IS NOT NULL AND p.last_played_at <= :cutoff
  AND EXISTS (SELECT 1 FROM guest_sessions ga WHERE ga.anonymous_session_id = p.owner_anonymous_session_id
              AND ga.revoked_at IS NULL AND ga.expires_at > :now)""",
    }
    return {
        key: text(sql).bindparams(**{k: v for k, v in params.items() if f":{k}" in sql})
        for key, sql in statements.items()
    }


async def plan_counts(db: AsyncSession, now: datetime) -> tuple[tuple[str, int], ...]:
    """표별 예상 건수 · 보호 건수(호출자가 연 읽기 전용 트랜잭션 안). 실행 때 데이터가 바뀌면 달라질 수 있다."""
    statements = _plan_statements(now)
    counts = []
    for key in PLAN_KEYS:
        counts.append((key, await _count(db, statements[key])))
    return tuple(counts)
