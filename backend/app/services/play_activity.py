"""회차 마지막 플레이 시각(`play_sessions.last_played_at`) 기록(GUEST-D1, 설계 `docs/guest_data_retention_design_v0.1.md` §4 · §5).

- 「처리가 확정된 플레이어 시작 쓰기」만 기록한다: 회차 생성(`play_session.create_play_session`) · 상호작용(`interaction`) ·
  힌트 요청(`hint`) · NPC `player_message`(`npc_turn_service`). 부르는 쪽이 그 쓰기의 이벤트 · 상태와 **같은 트랜잭션**에서
  부르고, 따로 commit 하지 않는다 — rollback 되면 시각도 함께 취소된다.
- 이벤트 `created_at` 과 같은 값을 넘긴다. 그래서 기록값 = 그 회차의 생성 시각 · 플레이어 이벤트(auto 제외) 시각 중 최댓값이고,
  기존 행 백필(GUEST-D2)이 계산하는 값과 정의가 같다.
- 되돌아가지 않는다: 지금 값보다 늦을 때만 바꾼다(NULL 이면 바꾼다). 시각을 잠금 전에 잡은 요청이 잠금을 기다리는 사이
  다른 요청이 더 늦은 시각을 먼저 기록해도 그 값을 덮지 않는다.
"""

from datetime import datetime

from sqlalchemy import or_, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.play_session import PlaySession


def touch_locked_play_session(play_session: PlaySession, now: datetime) -> None:
    """이미 `FOR UPDATE`(+ populate_existing)로 잠가 읽은 회차 행에 쓴다(상호작용 · 힌트). flush 는 그 트랜잭션 commit 이 한다."""
    current = play_session.last_played_at
    if current is None or current < now:
        play_session.last_played_at = now


async def touch_play_session(
    db: AsyncSession, play_session_id: str, now: datetime
) -> None:
    """회차 행을 잠그지 않은 경로(NPC player_message)용 조건부 UPDATE. 이 문장이 회차 행을 배타 잠금한다.

    이벤트 INSERT **전에** 부른다 — INSERT 의 FK 공유 잠금을 먼저 잡은 뒤 배타 잠금으로 올리면 같은 회차의 동시 턴끼리
    교착한다. 조건(`< now`)은 DB 의 현재 값으로 판정하므로 ORM 객체에 남은 옛 값과 무관하다.
    """
    await db.execute(
        update(PlaySession)
        .where(
            PlaySession.id == play_session_id,
            or_(PlaySession.last_played_at.is_(None), PlaySession.last_played_at < now),
        )
        .values(last_played_at=now)
        .execution_options(synchronize_session=False)
    )


# ---------------------------------------------------------------- 기존 이벤트의 「플레이어 활동」 판정(MySQL SQL 조각)
# 백필(GUEST-D2)과 파기 계획의 백필 누락 집계가 같은 정의를 쓴다. NPC auto 턴만 뺀다 — trigger 가 없거나 알 수 없으면
# COALESCE 로 '' 가 되어 auto 가 아니므로 포함한다(보수적, 설계 §5-2).
TRIGGER_SQL = "COALESCE(JSON_UNQUOTE(JSON_EXTRACT({e}.payload_json, '$.trigger')), '')"


def auto_event_sql(alias: str) -> str:
    return f"({alias}.interaction_type = 'npc_turn' AND {TRIGGER_SQL.format(e=alias)} = 'auto')"


def player_event_sql(alias: str) -> str:
    return f"NOT {auto_event_sql(alias)}"
